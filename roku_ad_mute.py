#!/usr/bin/env python3
"""Mute a Roku TV during HBO Max ad breaks, using Roku's local network API (ECP).

  python3 roku_ad_mute.py                    # auto-mute
  python3 roku_ad_mute.py --dry-run          # watch and report, never touches mute
  python3 roku_ad_mute.py --ip 192.168.1.50  # skip auto-discovery

Standard library only. Run it on a computer on the same Wi-Fi as the TV.
Ctrl-C quits (and unmutes first if the script was the one that muted).

How it spots an ad: HBO Max stitches ads into the episode, so the clock and
duration never change. But the TV reports the bitrate of the audio it is
fetching, and the show keeps one audio bitrate for the whole episode while
ads arrive with different ones. The script learns the show's audio bitrate
(the one seen most), then mutes whenever the current audio is more than
10% away from it.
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

    def __init__(self, app="max", learn=90, max_ad=300):
        self.app = app.lower()
        self.learn = learn      # seconds of one audio bitrate before trusting it as "the show"
        self.max_ad = max_ad    # an "ad break" longer than this is really a new show
        self.muted = False      # True while we want the TV muted
        self._reset()

    def _reset(self):
        self.counts = []        # [audio bitrate, seconds seen while playing] per group
        self.audio = None       # most recent audio-segment bitrate
        self.ad_run = 0         # consecutive seconds spent in "AD"

    def _set(self, want):
        if want == self.muted:
            return None
        self.muted = want
        return "mute" if want else "unmute"

    def step(self, s):
        """Returns (label, action); action is 'mute', 'unmute' or None."""
        if self.app not in s["app"].lower():
            self._reset()
            return "other app", self._set(False)

        if s["state"] != "play":
            return s["state"], None

        if s["seg_type"] == "audio" and s["bitrate"]:
            self.audio = s["bitrate"]
        if self.audio is None:
            return "learning", None

        # Group near-identical bitrates: the show's audio drifts slightly between
        # segments of an episode (258322 vs 258366), while ads sit far away (~128k).
        cur = next((g for g in self.counts if self._near(g[0], self.audio)), None)
        if cur is None:
            cur = [self.audio, 0]
            self.counts.append(cur)
        cur[1] += 1
        show, seen = max(self.counts, key=lambda g: g[1])
        if seen < self.learn:
            return f"learning ({seen}/{self.learn}s)", None

        if not self._near(show, self.audio):
            self.ad_run += 1
            if self.ad_run > self.max_ad:
                # Far too long for an ad break: this must be a new title whose audio
                # differs from the last one. Adopt it as the show.
                cur[1] = seen + 1
                self.ad_run = 0
                return "show (re-learned)", self._set(False)
            return "AD", self._set(True)
        self.ad_run = 0
        return "show", self._set(False)

    @staticmethod
    def _near(a, b, tol=0.10):
        try:
            a, b = int(a), int(b)
        except ValueError:
            return a == b
        return abs(a - b) <= tol * max(a, b)


def fmt(ms):
    if ms is None:
        return "  --:--"
    s = ms // 1000
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def main():
    ap = argparse.ArgumentParser(description="Mute a Roku TV during HBO Max ad breaks.")
    ap.add_argument("--ip", help="Roku IP address (auto-discovered if omitted)")
    ap.add_argument("--app", default="max", help='only act in apps whose name contains this (default "max")')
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

    det = Detector(a.app, a.learn)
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
