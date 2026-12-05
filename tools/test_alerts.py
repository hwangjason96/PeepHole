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
        if d.update(t, motion_at, loud_at, None if door else cov, door_at, "familiar" in happened):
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
check("familiar face seen (you) -> nothing",
      crisis({2: ["motion", "familiar"], 5: ["loud", 0.7]}), [])
check("unfamiliar/no face -> alert", crisis({2: ["motion"], 5: ["loud", 0.7]}), [5])
check("YOU LEAVING: door opens, THEN the outside visit starts, slam -> nothing",
      crisis({2: ["door"], 3: ["door"], 5: ["new visit", "motion"], 7: ["loud", 0.8]}), [])
check("door open long ago -> counts again",
      crisis({3: ["door"], 30: ["motion", "loud", 0.7]}), [30])

print(f"\n{'all passed' if not failed else f'{failed} FAILED'}")
sys.exit(1 if failed else 0)
