# Peephole

A door camera on a Raspberry Pi 5 for a door with no peephole. The camera is
mounted on the door, looking out into the hallway; a touch screen inside shows
the outside view.

**The camera and screen are never on by default.** Only the sensors turn them
on, to save power and keep the Pi cool.

## What it does

| Rule | When | What happens |
|---|---|---|
| **Rule 1** (outside) | Motion outside (GPIO 22) | Camera turns on (screen stays off) and checks faces |
| **Rule 2** (inside) | Motion inside (GPIO 27) **and** someone under ~100 cm (sonar) | Screen + camera turn on and show the hallway; off 10 s after you leave |

While the camera is on for Rule 1:

- **Familiar face**: nothing happens.
- **Unfamiliar person at the door for 2 minutes** (measured by how much of
  the picture they cover): a Telegram photo alert.
- **"Almost" a match**: Telegram asks *"Is this X?"* with Yes/No buttons.
  Yes adds that photo to X's faces.
- **Let in**: the door opens (the camera sees the brown closet), a face is
  in front of the closet, and the mic hears speech. That counts as one
  let-in. After **10 let-ins** Telegram asks *"Add as familiar?"*, and you
  reply with a name.
- **Abnormal outside activity**: a Telegram photo alert, *"⚠️ Abnormal
  outside activity detected"*, when all three happen within 10 s (see below).

### Abnormal outside activity

| Signal | Threshold |
|---|---|
| Motion outside | outside PIR active in the last 10 s |
| A very loud noise | loudest 30 ms of sound at **-8 dBFS** or more (quiet room about -48; soft knock -20 to -25; strong knock -11 to -13) |
| Picture far from normal | **50%** or more of the picture different from the empty hallway (normal visits: 10-37%) |

It doesn't alert:
- if a **familiar face** is seen during the visit (no face seen still alerts:
  someone may hide their face or cover the camera),
- for **15 s after your door was open** (the closet was in view). This covers
  you leaving and slamming the door. The time is remembered across visits,
  because the door opens before the outside visit starts.
- more than **once per visit**.

A very hard knock right at the door can reach the threshold (one test hit
-3 dBFS), so the message says *"A hard knock can also cause this."*

Also:

- **Crime nearby**: when the screen is on, its side bars list recent NYPD
  CompStat incidents within 1 mile ("near <subway station>").
- **Heartbeat**: Healthchecks.io messages you if the Pi stops checking in
  (power cut, crash).
- Remote access over **Tailscale** (`ssh PeepHole`).

## Hardware and pins

| Part | Connection |
|---|---|
| Indoor PIR motion sensor | **GPIO 27** |
| Outdoor PIR motion sensor | **GPIO 22** |
| HC-SR04 distance sensor, Trig | **GPIO 23** |
| HC-SR04 distance sensor, Echo | **GPIO 24** (through a voltage divider: Echo is 5 V, the Pi is 3.3 V) |
| Camera (OV5647) | CSI port, mounted sideways (the software rotates it) |
| Raspberry Pi Touch Display 2 | DSI (`DSI-2`) |
| USB microphone ("USB PnP Sound Device") | any USB port; on only during outside visits and for 30 s after the door opens |

## How it runs

The program is a **systemd user service**: it starts at boot and restarts if it crashes.

```bash
systemctl --user status peephole       # is it running?
journalctl --user-unit peephole -f      # live log
systemctl --user restart peephole      # after changing code
```

The service file is `systemd/peephole.service`, linked into `~/.config/systemd/user/`.

## Files

```
src/
  peephole.py      main program: sensors, Rule 1 / Rule 2, screen, camera, visits
  faces.py         face detection (YuNet) + recognition (SFace), the gallery
  presence.py      "how much of the picture is covered" vs the empty hallway
  alerts.py        the 2-minute unfamiliar timer + abnormal-activity check
  sound.py         the shared microphone (loudness + speech numbers)
  letin.py         let-in signals: closet, pending visitors
  desk.py          Telegram questions and your answers
  telegram_bot.py  small Telegram Bot API client
  crime.py         NYPD CompStat incidents near home
systemd/
  peephole.service
tools/             checks, tests and setup (below)
```

### Private data (on the Pi only, never in git)

| Where | What |
|---|---|
| `~/.config/peephole/secrets.env` | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `HEALTHCHECK_URL`, `HOME_LAT`, `HOME_LON` |
| `~/.local/share/peephole/models/` | face models (YuNet, SFace) |
| `~/.local/share/peephole/faces/<Name>/` | photos of familiar people |
| `~/.local/share/peephole/gallery.npz` | face "fingerprints" built from those photos |
| `~/.local/share/peephole/background.png` | the empty hallway |
| `~/.local/share/peephole/closet_hist.npy` | the closet's colors (= door open) |
| `~/.local/share/peephole/pending/` | unfamiliar visitors who were let in, with a count |

Audio is never saved. Every 30 ms of sound is turned into two numbers
(loudness, and how voice-like it is) and the sound itself is thrown away.

**Only one program can record from the mic at a time** ("Device or resource
busy"), so `src/sound.py` has one shared `Mic`. The let-in check and the
abnormal-activity check both read from it, with `mic.start(name)` /
`mic.stop(name)`, the same way the camera is shared.

## Tools

All run on the Pi from `~/Desktop/PeepHole`. The ones that use the camera
pause the service and start it again afterwards.

**Hardware checks**

```bash
python3 tools/sensor_check.py [seconds]      # PIRs + distance, live
python3 tools/camera_check.py [out.jpg]      # take one picture
python3 tools/mic_check.py [seconds]         # talk, clap or knock: shows dBFS + "VERY LOUD"
DISPLAY=:0 QT_QPA_PLATFORM=xcb python3 tools/screen_check.py [cycles]
```

**Setup** (run once, or again if something changes)

```bash
python3 tools/enroll.py                      # rebuild the gallery from faces/
python3 tools/enroll_camera.py <Name> 30 8   # add door-camera photos of someone
python3 tools/set_background.py              # nobody in front of the door
python3 tools/set_closet.py                  # door closed, open it on the countdown
python3 tools/telegram_setup.py              # find your chat ID, send a test
python3 tools/crime_check.py [--example]     # see the crime data now
```

**Offline tests** (no hardware needed)

```bash
python3 tools/test_logic.py      # Rule 2 timing
python3 tools/test_alerts.py     # 2-minute timer, abnormal activity (incl. you leaving)
python3 tools/test_letin.py      # speech, closet, let-in counting
python3 tools/test_crime.py      # crime parsing and distances
```

## Adding a familiar person

1. Put their photos in `~/.local/share/peephole/faces/<Name>/` (jpg/png, one
   face each), then run `python3 tools/enroll.py` and restart the service.
2. Better still: `python3 tools/enroll_camera.py <Name>` while they stand in
   front of the door camera. Photos from the real camera match best.
3. Or let them in 10 times and answer "Add as familiar" on Telegram.

## Settings for testing

Some numbers can be changed without editing code:

```bash
systemctl --user set-environment PEEPHOLE_ALERT_AFTER_S=30       # alert after 30 s instead of 2 min
systemctl --user set-environment PEEPHOLE_LETINS_TO_FAMILIAR=1   # ask after 1 let-in instead of 10
systemctl --user set-environment PEEPHOLE_LOUD_DB=-15            # a strong knock counts as "very loud"
systemctl --user set-environment PEEPHOLE_BIG_COVERAGE=0.3       # 30% changed counts as "far from normal"
systemctl --user restart peephole
```

Undo with `systemctl --user unset-environment <NAME>` and restart again.

Other settings (distance, delays, face thresholds) are at the top of each file
in `src/`, in a `Settings` block.
