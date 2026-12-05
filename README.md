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
- **Unfamiliar person at the door for 5 minutes** (measured by how much of
  the picture they cover): a Telegram photo alert.
- **"Almost" a match**: Telegram asks *"Is this X?"* with Yes/No buttons.
  Yes adds that photo to X's faces.
- **Let in**: the door opens (the camera sees the brown closet), a face is
  in front of the closet, and the mic hears speech. That counts as one
  let-in. After **10 let-ins** Telegram asks *"Add as familiar?"*, and you
  reply with a name.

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
| USB microphone ("USB PnP Sound Device") | any USB port |

## How it runs

The program is a **systemd user service**: it starts at boot and restarts if it crashes.

```bash
systemctl --user status peephole       # is it running?
journalctl --user -u peephole -f       # live log
systemctl --user restart peephole      # after changing code
```

The service file is `systemd/peephole.service`, linked into `~/.config/systemd/user/`.

## Files

```
src/
  peephole.py      main program: sensors, Rule 1 / Rule 2, screen, camera, visits
  faces.py         face detection (YuNet) + recognition (SFace), the gallery
  presence.py      "how much of the picture is covered" vs the empty hallway
  alerts.py        the 5-minute unfamiliar timer
  letin.py         let-in signals: closet, speech, pending visitors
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

Audio is never saved: the mic is only used to measure seconds of speech.

## Tools

All run on the Pi from `~/Desktop/PeepHole`. The ones that use the camera
pause the service and start it again afterwards.

**Hardware checks**

```bash
python3 tools/sensor_check.py [seconds]      # PIRs + distance, live
python3 tools/camera_check.py [out.jpg]      # take one picture
python3 tools/mic_check.py [seconds]         # talk or clap: the bar jumps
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
python3 tools/test_alerts.py     # 5-minute timer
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
systemctl --user set-environment PEEPHOLE_ALERT_AFTER_S=30       # alert after 30 s instead of 5 min
systemctl --user set-environment PEEPHOLE_LETINS_TO_FAMILIAR=1   # ask after 1 let-in instead of 10
systemctl --user restart peephole
```

Undo with `systemctl --user unset-environment <NAME>` and restart again.

Other settings (distance, delays, face thresholds) are at the top of each file
in `src/`, in a `Settings` block.
