#!/usr/bin/env python3
"""Test DoorLogic with made-up timelines (no sensors needed).

Run on the Pi:  python3 tools/test_logic.py
Each timeline is a list of (seconds, near?) segments, fed in 0.25 s steps,
about how often the real sonar gives a reading. (0.25 is exact in binary,
unlike 0.2, so the time math has no rounding surprises.)
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import peephole  # noqa: E402
from peephole import DoorLogic  # noqa: E402

STEP = 0.25


def run(segments):
    """Returns (time screen turned on, time it turned off) lists."""
    logic, step, was_on = DoorLogic(), 0, False
    ons, offs = [], []
    for seconds, near in segments:
        for _ in range(round(seconds / STEP)):
            t = step * STEP
            on = logic.update(t, near)
            if on and not was_on:
                ons.append(round(t, 1))
            if was_on and not on:
                offs.append(round(t, 1))
            was_on = on
            step += 1
    return ons, offs


NEAR, FAR = True, False
# confirm, name, timeline, expected on-times, expected off-times
cases = [
    # --- NEAR_CONFIRM_S = 0: screen on at the first near reading ---
    (0, "walk across the beam (0.5 s): brief on, off 10 s later",
     [(2, FAR), (0.5, NEAR), (12, FAR)], [2.0], [12.5]),
    (0, "walk past, then come back and stand",
     [(3, FAR), (5, NEAR), (12, FAR)], [3.0], [18.0]),
    (0, "stand, then leave: off 10 s later",
     [(3, NEAR), (12, FAR)], [0.0], [13.0]),
    (0, "short far blip while on: stays on",
     [(3, NEAR), (0.5, FAR), (3, NEAR), (12, FAR)], [0.0], [16.5]),
    (0, "leave and come back within 10 s: stays on",
     [(3, NEAR), (6, FAR), (3, NEAR), (12, FAR)], [0.0], [22.0]),
    # --- NEAR_CONFIRM_S = 1.0: must be near for 1 s first ---
    (1.0, "walk across the beam (0.5 s near): never on",
     [(2, FAR), (0.5, NEAR), (5, FAR)], [], []),
    (1.0, "walk past, then come back and stand",
     [(3, FAR), (5, NEAR), (12, FAR)], [4.0], [18.0]),
    (1.0, "near, blip, near (each < 1 s): never on",
     [(0.75, NEAR), (0.25, FAR), (0.75, NEAR), (3, FAR)], [], []),
]

print(f"OFF_DELAY_S={peephole.OFF_DELAY_S}  (live setting: NEAR_CONFIRM_S={peephole.NEAR_CONFIRM_S})\n")
live_confirm = peephole.NEAR_CONFIRM_S
failed = 0
for confirm, name, timeline, want_on, want_off in cases:
    peephole.NEAR_CONFIRM_S = confirm   # DoorLogic reads this setting each time
    ons, offs = run(timeline)
    ok = (ons, offs) == (want_on, want_off)
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  [confirm={confirm}] {name}")
    if not ok:
        print(f"      on at {ons} (expected {want_on}), off at {offs} (expected {want_off})")
peephole.NEAR_CONFIRM_S = live_confirm
print(f"\n{len(cases) - failed}/{len(cases)} passed")
sys.exit(1 if failed else 0)
