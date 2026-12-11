#!/usr/bin/env python3
"""Mute a Roku TV during ad breaks (HBO Max, Hulu), using Roku's local network API (ECP).

  python3 roku_ad_mute.py                    # auto-mute
  python3 roku_ad_mute.py --dry-run          # watch and report, never touches mute
  python3 roku_ad_mute.py --ip 192.168.1.50  # skip auto-discovery

Standard library only. Run it on a computer on the same Wi-Fi as the TV.
Ctrl-C quits (and unmutes first if the script was the one that muted).

How it spots an ad: these apps stitch ads into the episode, so the clock and
duration never change. But the TV reports the bitrate of the audio it is
fetching, and the show keeps (nearly) one audio bitrate for the whole episode
while each ad arrives with its own. The script learns the show's audio
bitrate (the exact value with the longest unbroken run, at least 90 seconds),
then mutes whenever the current audio is more than 0.3% away from it. Apps that report no audio details (Netflix) are
never muted.
"""
import argparse
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET


def discover(timeout=4.0):
    """Find a Roku on the local network via SSDP. Returns its IP or None."""
    msg = (
        "M-SEARCH * HTTP/1.1\r\n"
        "Host: 239.255.255.250:1900\r\n"
        'Man: "ssdp:discover"\r\n'
        "ST: roku:ecp\r\n"
        "MX: 2\r\n\r\n"
    ).encode()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(msg, ("239.255.255.250", 1900))
        data, _ = sock.recvfrom(2048)
    except OSError:
        return None
    finally:
        sock.close()
    m = re.search(rb"(?i)location:\s*http://([\d.]+):8060", data)
    return m.group(1).decode() if m else None


def _ms(text):
    m = re.match(r"\s*(\d+)", text or "")
    return int(m.group(1)) if m else None


def parse(xml_text):
    root = ET.fromstring(xml_text)
    plugin = root.find("plugin")
    seg = root.find("stream_segment")
    return {
        "state": root.get("state", "none"),
        "app": plugin.get("name", "") if plugin is not None else "",
        "position": _ms(root.findtext("position")),
        "duration": _ms(root.findtext("duration")),
        "bitrate": seg.get("bitrate", "") if seg is not None else "",
        "seg_type": seg.get("segment_type", "") if seg is not None else "",
    }


def fetch(ip):
    with urllib.request.urlopen(f"http://{ip}:8060/query/media-player", timeout=3) as r:
        return parse(r.read().decode("utf-8", "replace"))


def press(ip, key):
    req = urllib.request.Request(f"http://{ip}:8060/keypress/{key}", data=b"", method="POST")
    urllib.request.urlopen(req, timeout=3).close()


class Detector:
    """Turns a stream of player samples into 'mute' / 'unmute' decisions."""

    def __init__(self, app="", learn=90, max_ad=300, tol=0.003):
        self.app = app.lower()
        self.tol = tol          # how far (as a fraction) audio may drift and still be the show
        self.cur_app = None
        self.learn = learn      # seconds one audio bitrate must run unbroken to count as the show
        self.max_ad = max_ad    # an "ad break" longer than this is really a new show
        self.muted = False      # True while we want the TV muted
        self._reset()

    def _reset(self):
        self.audio = None       # most recent audio-segment bitrate
        self.run = 0            # seconds the current exact audio bitrate has played unbroken
        self.show = None        # audio bitrate believed to be the show's
        self.show_run = 0       # the longest unbroken run seen, which is what earned it that
        self.ad_run = 0         # consecutive seconds spent in "AD"

    def _set(self, want):
        if want == self.muted:
            return None
        self.muted = want
        return "mute" if want else "unmute"

    def _near(self, a, b):
        try:
            a, b = int(a), int(b)
        except ValueError:
            return a == b
        return abs(a - b) <= self.tol * max(a, b)

    def step(self, s):
        """Returns (label, action); action is 'mute', 'unmute' or None."""
        if self.app not in s["app"].lower():
            self._reset()
            return "other app", self._set(False)
        if s["app"] != self.cur_app:            # switched apps: what we learned no longer applies
            self.cur_app = s["app"]
            self._reset()
            if self.muted:
                return "new app", self._set(False)

        if s["state"] != "play":
            return s["state"], None

        if s["seg_type"] == "audio" and s["bitrate"]:
            if s["bitrate"] != self.audio:
                self.run = 0
            self.audio = s["bitrate"]
        if self.audio is None:
            return "learning", None

        # The show holds one exact audio bitrate for minutes at a time; each ad holds
        # its own for 15-60 seconds. So the show is whichever exact value has had the
        # longest unbroken run. (Total time seen is a worse test: it is fooled by
        # starting during ads or by fast-forwarding through the show.)
        self.run += 1
        if self.run > self.show_run:
            self.show, self.show_run = self.audio, self.run
        if self.show_run < self.learn:
            return f"learning ({self.show_run}/{self.learn}s)", None

        # Within a title the show's bitrate drifts by under 0.1% (HBO Max: 258322,
        # 258366, 258504) while ads sit further off (HBO Max ~128k; Hulu ~256.1k
        # against a 258.3k show), hence a tolerance rather than an exact match.
        if not self._near(self.show, self.audio):
            self.ad_run += 1
            if self.ad_run > self.max_ad:
                # Far too long for an ad break: a new title with different audio.
                self.show, self.ad_run = self.audio, 0
                return "show (re-learned)", self._set(False)
            return "AD", self._set(True)
        self.ad_run = 0
        return "show", self._set(False)


def fmt(ms):
    if ms is None:
        return "  --:--"
    s = ms // 1000
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def main():
    ap = argparse.ArgumentParser(description="Mute a Roku TV during ad breaks (HBO Max, Hulu).")
    ap.add_argument("--ip", help="Roku IP address (auto-discovered if omitted)")
    ap.add_argument("--app", default="", help='only act in apps whose name contains this, e.g. "hulu" (default: any app)')
    ap.add_argument("--tolerance", type=float, default=0.3,
                    help="percent the audio bitrate may differ and still count as the show (default 0.3)")
    ap.add_argument("--dry-run", action="store_true", help="print what it sees/would do; never press mute")
    ap.add_argument("--learn", type=int, default=90, help="seconds of steady audio before trusting it as the show")
    ap.add_argument("--mute-delay", type=float, default=0, help="wait this many seconds before muting")
    ap.add_argument("--unmute-delay", type=float, default=0, help="wait this many seconds before unmuting")
    ap.add_argument("--verbose", action="store_true", help="print a line every second")
    a = ap.parse_args()

    ip = a.ip or discover()
    if not ip:
        sys.exit("Couldn't find a Roku on this network. Pass --ip (TV: Settings > Network > About).")

    log = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "roku_ad_log.txt"), "a")

    def out(line, show=True):
        if show:
            print(line, flush=True)
        log.write(line + "\n")
        log.flush()

    out(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')}  Roku at {ip}  |  "
        f"{'DRY RUN - not touching mute' if a.dry_run else 'auto-mute ON'}  |  Ctrl-C to quit")

    det = Detector(a.app, a.learn, tol=a.tolerance / 100)
    tv_muted = False        # True only while a mute WE sent is in effect
    pending = None          # (due_time, action)
    down = False
    last_label = None
    try:
        while True:
            try:
                s = fetch(ip)
                down = False
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    sys.exit("The TV refused the request. On the TV: Settings > System > Advanced system "
                             "settings > Control by mobile apps > Network access > Enabled.")
                raise
            except (OSError, ET.ParseError) as e:
                if not down:
                    out(f"can't reach the TV ({e}); retrying...")
                down = True
                time.sleep(3)
                continue

            now = time.monotonic()
            label, action = det.step(s)
            if action:
                if pending and pending[1] != action:
                    pending = None      # changed its mind before acting: cancel
                else:
                    pending = (now + (a.mute_delay if action == "mute" else a.unmute_delay), action)

            did = ""
            if pending and now >= pending[0]:
                act, pending = pending[1], None
                if (act == "mute") != tv_muted:
                    if not a.dry_run:
                        press(ip, "VolumeMute")
                    tv_muted = act == "mute"
                    did = f"  <-- {'would ' if a.dry_run else ''}{act.upper()}"

            kind = label.split(" ")[0]
            line = (f"{time.strftime('%H:%M:%S')}  {s['app'][:12]:12}  {s['state']:7}  pos {fmt(s['position'])}  "
                    f"{s['seg_type'][:5]:5} {s['bitrate']:>8}  {label}{did}")
            out(line, show=a.verbose or a.dry_run or bool(did) or kind != last_label)
            last_label = kind
            time.sleep(1.0)
    except KeyboardInterrupt:
        if tv_muted and not a.dry_run:
            press(ip, "VolumeMute")
            print("\nunmuted, bye")


if __name__ == "__main__":
    main()
