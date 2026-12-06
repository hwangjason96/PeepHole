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
  the picture differs from the empty hallway; no face needed): a Telegram
  photo alert.
- **"Almost" a match**: Telegram asks *"Is this X?"* with Yes/No buttons.
  Yes adds that photo to X's faces.
- **Let in**: the door opens (the camera sees the brown closet), a face is
  in front of the closet, and the mic hears speech. That counts as one
  let-in. After **10 let-ins** Telegram asks *"Add as familiar?"*, and you
  reply with a name.
- **Abnormal outside activity**: a Telegram photo alert, *"⚠️ Abnormal
  outside activity detected"*, when these happen together within 10 s (see below).
- **Door opened**: every opening is logged with who was at the door just
  before. A Telegram photo alert only when that was an unfamiliar face (see below).
- **Camera covered or blacked out**: a Telegram alert, always (familiar or
  not), when the camera can't see for 3+ seconds (see below).

### Abnormal outside activity

| Signal | Threshold |
|---|---|
| Motion outside | outside PIR active in the last 10 s |
| A very loud noise | loudest 30 ms of sound at **-8 dBFS** or more (quiet room about -48; soft knock -20 to -25; strong knock -11 to -13) |
| Picture far from normal | **50%** or more of the picture different from the empty hallway (normal visits: 10-37%) |
| **Who** | an **unfamiliar face** is in view (or a "Maybe X?" face: not confidently familiar), **or** the view is **covered by something that isn't a face** (a hand, a body, an object) |

So a familiar face filling the view (you at your own door) never counts, but a
stranger showing up later in the same visit still does. The message says
which one it was.

It also doesn't alert:
- for **15 s after your door was open** (the closet was in view). This covers
  you leaving and slamming the door. The time is remembered across visits,
  because the door opens before the outside visit starts.
- more than **once per visit**.

A very hard knock right at the door can reach the threshold (one test hit
-3 dBFS), so the message says *"A hard knock can also cause this."*

### Door opened

The noise alert only catches *loud* scenes. This one notices every door
opening, loud or quiet, and records who was at the door just before.

**How it knows the door moved:** the camera is mounted on the door, so when
the door swings, the camera turns with it and the **whole picture slides
sideways** at once. A person walking past only changes part of the picture.
`src/motion.py` compares each frame with the one before (`cv2.phaseCorrelate`)
and measures the slide and how sure it is. Door = **2+ frames within 4 s
sliding 8+ px with confidence 0.5+**. Measured: door swings slid 9-20 px
(confidence 0.5-0.8); walking past slid at most 7.5 px (confidence ~0).
A door held open still counts through the closet check.

(The first version used only the closet colours. A walk-through keeps the
door open for 1-2 s with your body in the way, so the closet score only reached
0.30-0.63, too close to a person in the hallway at 0.26-0.28.)

Who was at the door (outside) just before it opened:

| Seen outside since the door's last opening (max 60 s) | Logged as | Telegram? |
|---|---|---|
| A **familiar face** | `a familiar face was at the door just before` | no |
| **Only** unfamiliar (or "Maybe X?") faces | `an UNFAMILIAR face was at the door just before` | **yes**, with that face |
| Nobody (e.g. you leaving: the camera faces out) | `nobody was seen at the door before` | no |

Details:
- Faces count only if seen **since the door last opened**. Your face from
  when you came home doesn't vouch for whoever opens it next.
- A familiar face wins: if you were seen, your bad-angle frames (live test:
  your own face scored 0.29-0.37 while moving fast through the door, a second
  after a good 0.5) don't trigger an alert.
- Letting a guest in still sends a message: you're inside, so the camera
  (facing out) only sees them.
- Door detection catches most openings, sometimes only at the end of the
  swing (the fast part blurs). Every notable slide is logged
  (`slide +12.3 px (sure 0.56, ...)`) so a miss can be checked later. A lower
  threshold was tested on recordings: someone turning around close to the
  camera then looked like a door swing, so it stays at 8 px / 0.5.

Why it doesn't say "opened from inside / outside": the first version tried,
using the inside motion sensor and the sonar. But the door swings inward
toward them, so they fire on every opening, including someone coming in from
outside (live test: 0 of 2 right).

### Empty hallway: dark and bright, and light changes

"Someone in view" means 10%+ of the picture differs from the **empty
hallway**. Light changes that too: on Dec 6 sunrise made the empty hallway
39% "different" from the night picture. That sent a false 2-minute alert
and kept the camera and face AI running for 15 minutes (Pi at 65 °C instead
of 50 °C). Two fixes:

- **Two empty-hallway pictures, dark and bright.** The difference is measured
  against the closer one. A new empty picture replaces the one it looks most
  like, so the morning doesn't overwrite the night picture.
- **Light creeps in; people walk in.** Frame to frame, a person standing
  still looks exactly like a light change (live test, face turned away: most
  frames changed 0.000, and a "still for 30 s" rule re-learned the person
  after 37 s). The difference is how it arrived: walking in changed 20% of
  the picture in one frame; light never jumps like that. So, while the
  picture differs from the hallway with no face and almost nothing changes
  frame to frame (under 0.5%):

  | Since the view was last clear | Re-learn the hallway after |
  |---|---|
  | nothing moved in (5%+ in one frame) | **30 s**: a light change, so no false alert |
  | something moved in | **5 min** perfectly still (the 2-minute alert has gone out by then; this only turns the camera off sooner than the 15-min limit) |

  The log says `light change, re-learned the bright hallway picture`.

### Camera covered or blacked out

Always alerts (familiar or not). Covered = **sharpness under 8** or
**brightness under 20**, lasting **3+ seconds**. Then it re-arms after 10 s
of clear view. The photo is the last clear view before it was covered.

Why sharpness: a hand or sleeve ON the lens is far out of focus. Measured
sharpness: hand/sleeve 2-5, hallway 50-84, you standing very close 29-100,
quick-movement blur 6.7+ for single frames (hence the 3 seconds). Brightness
didn't help for a hand: light leaks around it and the camera brightens itself.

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
                   (dark + bright pictures)
  alerts.py        the 2-minute unfamiliar timer, abnormal-activity check,
                   door-opened log, door swing, covered camera, light change
  sound.py         the shared microphone (loudness + speech numbers)
  motion.py        camera measurements: door slide, sharpness, brightness,
                   change since the last frame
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
| `~/.local/share/peephole/background_dark.png`, `background_bright.png` | the empty hallway, at night and in daylight (`background.png`: the old single one, read once) |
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
python3 tools/motion_watch.py [seconds]      # slide, sharpness, brightness, change per frame
python3 tools/closet_watch.py [seconds]      # closet score per frame
```

**Setup** (run once, or again if something changes)

```bash
python3 tools/enroll.py                      # rebuild the gallery from faces/
python3 tools/enroll_camera.py <Name> 30 8   # add door-camera photos of someone
python3 tools/set_background.py              # nobody in front of the door (once by day, once at night)
python3 tools/set_closet.py                  # door closed, open it on the countdown
python3 tools/telegram_setup.py              # find your chat ID, send a test
python3 tools/crime_check.py [--example]     # see the crime data now
```

**Offline tests** (no hardware needed)

```bash
python3 tools/test_logic.py      # Rule 2 timing
python3 tools/test_alerts.py     # 2-minute timer, abnormal activity, door opened,
                                 # door swing, covered camera, light change,
                                 # dark/bright hallway pictures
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
