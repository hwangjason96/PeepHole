#!/usr/bin/env python3
"""Offline tests for the unfamiliar alert and the abnormal-activity check
(src/alerts.py) and the presence measure (src/presence.py). No camera, no internet.

Run:  python3 tools/test_alerts.py
"""

import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import alerts    # noqa: E402
import presence  # noqa: E402

failed = 0


def check(name, got, want):
    global failed
    ok = got == want
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n      got {got!r}, want {want!r}"))


def run(segments, alert_after=300, gap=20, step=1):
    """segments: (seconds, present, familiar). Returns alert times."""
    t, fired = 0, []
    tracker = alerts.LingerTracker(alert_after, gap)
    for seconds, present, familiar in segments:
        for _ in range(int(seconds / step)):
            if tracker.update(t, present, familiar):
                fired.append(t)
            t += step
    return fired


P, A = True, False   # present / absent
check("stranger stays 6 min -> alert at 5:00", run([(360, P, False)]), [300])
check("stranger leaves after 4 min -> no alert", run([(240, P, False), (300, A, False)]), [])
check("short absences (15 s) don't reset",
      run([(200, P, False), (15, A, False), (100, P, False)]), [300])
check("long absence (60 s) resets the timer",
      run([(200, P, False), (60, A, False), (299, P, False), (2, P, False)]), [560])
check("familiar seen -> never alert", run([(10, P, True), (600, P, False)]), [])
check("familiar seen late still cancels", run([(299, P, False), (1, P, True), (300, P, False)]), [])
check("only ONE alert per visit", run([(900, P, False)]), [300])

# --- presence measure on synthetic pictures (gray 0-255)
bg = np.full((128, 96), 120, np.uint8)                   # empty hallway
person = bg.copy(); person[30:110, 30:70] = 40            # dark shape ~26% of picture
check("empty hallway -> ~0% covered", round(presence.coverage_between(bg, bg), 2), 0.0)
cov = presence.coverage_between(person, bg)
check("person shape -> about 26% covered", round(cov, 2), 0.26)
check("26% counts as present", cov >= presence.PRESENT_COVERAGE, True)
brighter = np.clip(bg.astype(int) + 40, 0, 255).astype(np.uint8)   # camera exposure change
check("whole picture brighter (exposure) -> not 'covered'",
      round(presence.coverage_between(brighter, bg), 2), 0.0)

# --- abnormal outside activity: noise + motion + big change, together
def crisis(events, until=60):
    """events: {second: [what happened]}  ->  seconds when it fired.
    'motion', 'loud', 'door' (door open), or a coverage number like 0.6."""
    d = alerts.CrisisDetector(window_s=10, door_quiet_s=15, big_coverage=0.5)
    motion_at = loud_at = door_at = None
    fired = []
    for t in range(until):
        happened = events.get(t, [])
        motion_at = t if "motion" in happened else motion_at
        loud_at = t if "loud" in happened else loud_at
        cov = next((x for x in happened if isinstance(x, float)), 0.1)
        door = "door" in happened
        door_at = t if door else door_at
        if "new visit" in happened:
            d.reset()
        zone = next((z for z in ("familiar", "ask", "unfamiliar") if z in happened), None)
        if d.update(t, motion_at, loud_at, None if door else cov, door_at, zone):
            fired.append(t)
    return fired

check("all three together -> alert", crisis({5: ["motion", "loud", 0.7]}), [5])
check("all three within 10 s -> alert when the last arrives",
      crisis({2: ["motion"], 6: [0.6], 9: ["loud"]}), [9])
check("loud but picture normal (a knock while someone stands there) -> nothing",
      crisis({5: ["motion", "loud", 0.3]}), [])
check("big change but quiet -> nothing", crisis({5: ["motion", 0.8]}), [])
check("noise and change 20 s apart -> nothing", crisis({5: ["motion", "loud"], 25: ["motion", 0.8]}), [])
check("no outside motion recently -> nothing", crisis({5: ["motion"], 30: ["loud", 0.8]}), [])
check("only ONE alert per visit",
      crisis({5: ["motion", "loud", 0.7], 30: ["motion", "loud", 0.7]}), [5])
check("right after YOUR door was open (slam on the way out) -> nothing",
      crisis({3: ["door"], 8: ["motion", "loud", 0.7]}), [])
check("YOUR face filling the view + loud -> nothing",
      crisis({2: ["motion"], 5: ["loud", 0.7, "familiar"]}), [])
check("unfamiliar face + big change + loud -> alert",
      crisis({2: ["motion"], 5: ["loud", 0.7, "unfamiliar"]}), [5])
check("'Maybe X?' face counts as not familiar -> alert",
      crisis({2: ["motion"], 5: ["loud", 0.7, "ask"]}), [5])
check("unfamiliar face, then view covered + loud -> alert",
      crisis({2: ["motion", "unfamiliar"], 6: ["loud", 0.8]}), [6])
check("you seen earlier, then a stranger -> alert (not cancelled anymore)",
      crisis({2: ["motion", "familiar"], 20: ["motion", "loud", 0.7, "unfamiliar"]}), [20])
check("familiar face, small, and loud (you knocking) -> nothing",
      crisis({2: ["motion"], 5: ["loud", 0.2, "familiar"]}), [])
check("YOU LEAVING: door opens, THEN the outside visit starts, slam -> nothing",
      crisis({2: ["door"], 3: ["door"], 5: ["new visit", "motion"], 7: ["loud", 0.8]}), [])
check("door open long ago -> counts again",
      crisis({3: ["door"], 30: ["motion", "loud", 0.7]}), [30])

# --- door opened: who was at the door just before? (alert only for a stranger)
def entry(events, until=120):
    """events: {second: [...]}: 'door' (door moving or open),
    'familiar' / 'unfamiliar' / 'ask' (a face outside).
    Returns [(second, decision)] for each door opening."""
    w = alerts.EntryWatcher(face_before_s=60, door_closed_s=10)
    out = []
    for t in range(until):
        happened = events.get(t, [])
        zone = next((z for z in ("familiar", "ask", "unfamiliar") if z in happened), None)
        got = w.frame(t, "door" in happened, None if "door" in happened else zone)
        if got:
            out.append((t, got))
    return out

check("you leave (camera faces out, nobody there) -> no face, no alert",
      entry({18: ["door"], 19: ["door"]}), [(18, "no face")])
check("you come home: your face, then it opens -> familiar",
      entry({5: ["familiar"], 12: ["door"]}), [(12, "familiar")])
check("STRANGER at the door, then it opens -> unfamiliar face (alert)",
      entry({5: ["unfamiliar"], 12: ["door"]}), [(12, "unfamiliar face")])
check("'Maybe X?' face -> counts as unfamiliar", entry({5: ["ask"], 12: ["door"]}),
      [(12, "unfamiliar face")])
check("you let a guest in (stranger outside) -> unfamiliar face (alert, as chosen)",
      entry({5: ["unfamiliar"], 16: ["door"]}), [(16, "unfamiliar face")])
check("you, then YOUR face at a bad angle (recorded 0.29) -> familiar, no alert",
      entry({4: ["familiar"], 7: ["unfamiliar"], 8: ["ask"], 12: ["door"]}), [(12, "familiar")])
check("you and a stranger together -> familiar (you're there)",
      entry({4: ["unfamiliar"], 6: ["familiar"], 12: ["door"]}), [(12, "familiar")])
check("face long ago (90 s) -> doesn't count", entry({2: ["unfamiliar"], 92: ["door"]}),
      [(92, "no face")])
check("door open/closing for a while -> ONE decision",
      entry({5: ["unfamiliar"], 12: ["door"], 13: ["door"], 18: ["door"], 25: ["door"]}),
      [(12, "unfamiliar face")])
check("you came in, then a STRANGER opens it 40 s later -> your old face doesn't count",
      entry({5: ["familiar"], 12: ["door"], 40: ["unfamiliar"], 50: ["door"]}),
      [(12, "familiar"), (50, "unfamiliar face")])
check("stranger seen BEFORE your last opening -> doesn't count for the next one",
      entry({5: ["unfamiliar"], 12: ["door"], 40: ["door"]}),
      [(12, "unfamiliar face"), (40, "no face")])

# --- door swing and covered camera (numbers from tools/motion_watch.py recordings)
import motion  # noqa: E402


def M(dx=0.0, resp=1.0, bright=147.0, sharp=90.0):
    return motion.Motion(dx, 0.0, resp, bright, 40.0, sharp)


def swings(frames, step=0.33):
    d, out = alerts.DoorSwing(), []
    for i, m in enumerate(frames):
        out.append(d.update(i * step, m))
    return out

leave = [M(7.0, .87), M(20.3, .60), M(29.1, .18), M(23.5, .17), M(-13.5, .14),
         M(3.6, .35), M(-4.3, .59), M(-10.9, .71), M(-13.4, .50)]
check("you leaving (recorded) -> door moved", any(swings(leave)), True)
come_in = [M(10.7, .80), M(17.2, .63), M(-43.8, .10)]
check("you coming in (recorded) -> door moved", any(swings(come_in)), True)
walking = [M(4.6, .04), M(-7.5, -.01), M(5.4, .01), M(6.2, .68), M(3.5, .80)]
check("you walking past (recorded) -> NOT the door", any(swings(walking)), False)
check("one sliding frame alone -> NOT the door", any(swings([M(12, .7), M(0), M(0)])), False)
check("two slides 6 s apart -> NOT one swing",
      any(swings([M(12, .7)] + [M()] * 17 + [M(12, .7)])), False)


def covers(frames, step=0.33):
    w, out = alerts.CoverWatcher(), []
    for i, m in enumerate(frames):
        if w.update(i * step, m):
            out.append(round(i * step, 1))
    return out

hand = [M(sharp=x, bright=130) for x in (3.1, 2.6, 3.3, 3.5, 2.4, 2.9, 2.4, 3.4, 3.2, 2.4, 2.4, 3.0)]
check("hand on the lens 4 s (recorded) -> ONE alert at 3 s (the 11th frame)", covers(hand), [3.3])
sleeve = [M(sharp=x, bright=b) for x, b in ((3.6, 102), (3.7, 148), (2.1, 204), (3.7, 155),
                                             (3.1, 118), (4.4, 121), (2.8, 124), (3.0, 117),
                                             (4.6, 121), (3.0, 122), (2.8, 123), (3.4, 124),
                                             (3.1, 125), (4.4, 123))]
check("sleeve over the lens (recorded, brightness all over) -> alert", len(covers(sleeve)), 1)
blips = [M(sharp=x) for x in (95, 6.7, 90, 11.7, 24, 21, 14.9, 93)]
check("quick movement blur (recorded blips) -> nothing", covers(blips), [])
close = [M(sharp=x) for x in (29.3, 36.6, 29.3, 38.3, 41.4, 35.7, 35.7, 44.0)]
check("you standing very close (recorded) -> nothing", covers(close), [])
dark = [M(sharp=60, bright=8)] * 12
check("camera goes black -> alert", covers(dark), [3.3])
check("covered, uncovered 2 s, covered again -> still ONE alert",
      len(covers(hand + [M()] * 6 + hand)), 1)
check("covered, clear 15 s, covered again -> a second alert",
      len(covers(hand + [M()] * 45 + hand)), 2)

# --- still scene: the light changed, nobody moves -> re-learn the hallway
def still(frames, step=0.33):
    """frames: (present, face, change). Returns times it says "re-learn"."""
    s, out = alerts.StillScene(), []
    for i, (p, f, c) in enumerate(frames):
        if out:
            p = False                      # re-learned: the view now looks empty
        if s.update(i * step, p, f, c):
            out.append(round(i * step))
    return out

light = [(True, False, 0.0)] * 200           # sunrise: "different", but frozen
check("light change, nothing moves -> re-learn once at 30 s", still(light), [30])
sway = [(True, False, 0.0 if i % 9 else 0.02) for i in range(200)]
check("a person standing still but swaying -> never", still(sway), [])
# Live test (Dec 6): walked in (20% change in a frame), then stood still,
# face away, ~70 s at 0.000-0.006 change. The first rule re-learned at 46 s.
walk_in = [(True, False, c) for c in (0.023, 0.209, 0.203, 0.156, 0.028, 0.071)]
stand = [(True, False, 0.0)] * 220                       # ~73 s
check("you: walked in, stood still 73 s (live test) -> NOT re-learned",
      still(walk_in + stand), [])
check("walked in, perfectly still for 5+ min -> re-learned only then",
      still(walk_in + [(True, False, 0.0)] * 950), [302])
check("walked in, left (view clear), then the light changed -> 30 s again",
      still(walk_in + [(False, False, 0.0)] * 5 + [(True, False, 0.0)] * 200), [34])
check("still, but a face in view -> never",
      still([(True, True, 0.0)] * 200), [])
check("view clear -> never", still([(False, False, 0.0)] * 200), [])
check("a face at 20 s restarts the count -> re-learn at 50 s",
      still([(True, False, 0.0)] * 60 + [(True, True, 0.0)] + [(True, False, 0.0)] * 140), [50])
check("first frame (no previous) doesn't count, rest still -> 30 s",
      still([(True, False, None)] + [(True, False, 0.0)] * 100), [30])

# --- two empty-hallway pictures: dark and bright
import tempfile  # noqa: E402

def scene(level, block=None):
    """A fake hallway: a gradient at some light level, maybe with a shadow block."""
    img = np.tile(np.linspace(40, 200, 96, dtype=np.float32), (128, 1)) * level
    if block is not None:
        img[20:80, block:block + 30] *= 0.3
    gray = np.clip(img, 0, 255).astype(np.uint8)
    import cv2
    return cv2.cvtColor(cv2.resize(gray, (480, 640)), cv2.COLOR_GRAY2BGR)

with tempfile.TemporaryDirectory() as d:
    files = {"dark": os.path.join(d, "dark.png"), "bright": os.path.join(d, "bright.png")}
    meter = presence.PresenceMeter(files, old_file=None)
    night, day = scene(0.5, block=10), scene(1.0, block=60)   # shadows in different places
    check("no pictures yet -> coverage None", meter.coverage(day), None)
    meter.set_background(night)
    check("only the night picture: the day view looks 'different'", meter.coverage(day) > 0.1, True)
    check("second picture (day) is stored as the bright one", meter.set_background(day), "bright")
    check("then the day view is empty", meter.coverage(day) < 0.02, True)
    check("and the night view is still empty too", meter.coverage(night) < 0.02, True)
    check("a new night picture replaces the DARK one", meter.set_background(scene(0.5, block=12)), "dark")
    check("the day picture survived", meter.coverage(day) < 0.02, True)
    again = presence.PresenceMeter(files, old_file=None)
    check("both pictures load again after a restart", sorted(again.backgrounds), ["bright", "dark"])

print(f"\n{'all passed' if not failed else f'{failed} FAILED'}")
sys.exit(1 if failed else 0)
