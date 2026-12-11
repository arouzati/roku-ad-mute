# roku-ad-mute

Automatically mutes a Roku TV during HBO Max ad breaks and unmutes when the show comes back.

One Python file, standard library only. It runs on a computer on the same Wi-Fi as the TV and talks to the TV over Roku's local network API (ECP).

## How it works

HBO Max stitches ads into the episode's own stream, so the player's clock and duration never change during a break. What does change is the audio: the TV reports the bitrate of the audio segment it is fetching, and the show keeps (nearly) one audio bitrate for the whole episode while ads arrive at a different one.

The script polls `http://<tv>:8060/query/media-player` once a second and:

1. learns the show's audio bitrate (the value seen for the most seconds, after 90 seconds of playback),
2. sends a mute keypress when the current audio is more than 10% away from it,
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
| `--app hulu` | Act in apps whose name contains this text (default `max`) |
| `--learn 90` | Seconds of steady audio before trusting it as the show |
| `--mute-delay 2` / `--unmute-delay 2` | Shift the mute or unmute later by this many seconds |
| `--verbose` | Print a line every second |

Every run appends to `roku_ad_log.txt` next to the script, which is the thing to look at when detection misbehaves.

## Limits

- **Tested on one setup:** a Roku TV running HBO Max, across a handful of ad breaks. Other apps need a `--dry-run` through an ad break to see whether their ads show up as a different audio bitrate at all.
- **Mute is a toggle.** Roku has no separate "mute on" command, so pressing mute yourself during a break puts the script out of sync; press it once more to fix it.
- **Start it during the show, not during ads.** Launched mid-break, it can learn the ads' audio as the show's.
- **An ad encoded like the show is invisible** to this method, and a show whose audio matches the ads' will never trigger a mute.
- Timing follows the TV's audio fetches, so a mute or unmute can land a few seconds early or late.
