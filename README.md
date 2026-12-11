# roku-ad-mute

Automatically mutes a Roku TV during ad breaks on HBO Max and Hulu, and unmutes when the show comes back.

One Python file, standard library only. It runs on a computer on the same Wi-Fi as the TV and talks to the TV over Roku's local network API (ECP).

## How it works

These apps stitch ads into the episode's own stream, so the player's clock and duration never change during a break. What does change is the audio: the TV reports the bitrate of the audio segment it is fetching. The show holds one exact value for minutes at a time, while each ad arrives with its own and holds it for 15 to 60 seconds.

The script polls `http://<tv>:8060/query/media-player` once a second and:

1. learns the show's audio bitrate (the exact value with the longest unbroken run, once one has lasted 90 seconds),
2. sends a mute keypress when the current audio is more than 0.3% away from it,
3. sends another when the audio returns to the show's bitrate.

If a "mute" would last longer than 5 minutes, it assumes a new title with different audio has started, unmutes, and relearns.

## Setup

On the TV: **Settings > System > Advanced system settings > Control by mobile apps > Network access > Enabled**.

On the computer: Python 3.8 or newer. Nothing to install.

## Usage

Start the show, then:

```
python3 roku_ad_mute.py
```

Leave the computer awake while you watch. Ctrl-C quits, and unmutes first if the script was the one that muted.

| Option | What it does |
| --- | --- |
| `--dry-run` | Print what it sees and would do, without touching mute |
| `--ip 10.0.0.50` | Skip auto-discovery and use this TV address |
| `--app hulu` | Only act in apps whose name contains this text (default: any app) |
| `--tolerance 0.3` | Percent the audio bitrate may differ and still count as the show |
| `--learn 90` | Seconds one audio bitrate must run unbroken to count as the show |
| `--mute-delay 2` / `--unmute-delay 2` | Shift the mute or unmute later by this many seconds |
| `--verbose` | Print a line every second |

Every run appends to `roku_ad_log.txt` next to the script, which is the thing to look at when detection misbehaves.

## What it works on

Checked on one Roku TV in December 2026:

| App | Result |
| --- | --- |
| HBO Max | Works. Show audio around 258 kbps, ads around 128 kbps. |
| Hulu | Detected in recordings: show at 258.3 kbps, ads at 256.1 kbps. That gap is under 1%, which is why the tolerance is so tight. Not yet run live. |
| Netflix | Does not work. Netflix reports only play state and clock position, and both look the same during ads. |
| Prime Video | Untested (the account used has no ads). It reports no audio bitrate, so it is unlikely to work. |

Other apps need a `--dry-run` through an ad break to see whether their ads show up as a different audio bitrate at all.

## Limits

- **Mute is a toggle.** Roku has no separate "mute on" command, so pressing mute yourself during a break puts the script out of sync; press it once more to fix it.
- **It needs 90 unbroken seconds of the show** before it will act, so ads in the first minute and a half after starting it are not muted.
- **An ad encoded like the show is invisible** to this method, as is a single ad (or a run of identical ones) lasting longer than the show has yet played unbroken.
- Timing follows the TV's audio fetches, so a mute or unmute can land a few seconds early or late.
