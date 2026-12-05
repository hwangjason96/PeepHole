#!/usr/bin/env python3
"""Offline tests for src/letin.py: speech detection, closet colors, and the
pending-visitor store. No camera, mic or internet. Uses a temporary folder.

Run:  python3 tools/test_letin.py
"""

import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import letin  # noqa: E402
import sound  # noqa: E402

failed = 0


def check(name, got, want):
    global failed
    ok = got == want
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n      got {got!r}, want {want!r}"))


# --- speech: synthetic sounds (16 kHz, 30 s like the real window)
rate, rng = 16000, np.random.default_rng(1)
t = np.arange(30 * rate) / rate
room = rng.normal(0, 30, t.size)                               # quiet room hiss
voice = np.zeros_like(t)
for start in (5, 9, 14):                                       # three 1.5 s "phrases"
    seg = (t >= start) & (t < start + 1.5)
    voice[seg] = 3000 * np.sin(2 * np.pi * 220 * t[seg]) * np.sin(2 * np.pi * 900 * t[seg])
hum = 3000 * np.sin(2 * np.pi * 60 * t)                        # loud mains hum (not voice)
as16 = lambda x: np.clip(x, -32768, 32767).astype(np.int16)
check("quiet room: no speech", sound.speech_seconds(as16(room)) < 0.3, True)
s = sound.speech_seconds(as16(room + voice))
check(f"three phrases: ~4.5 s of speech (got {s:.1f})", 3.5 < s < 5.0, True)
check("loud 60 Hz hum is NOT speech", sound.speech_seconds(as16(room + hum)) < 0.3, True)

# --- closet colors: brown closet vs pink hallway
import cv2  # noqa: E402
brown = np.full((400, 300, 3), (40, 70, 120), np.uint8)       # B, G, R
pink = np.full((400, 300, 3), (200, 160, 230), np.uint8)
person = brown.copy(); person[100:350, 90:210] = (60, 60, 60)  # someone in front
with tempfile.TemporaryDirectory() as tmp:
    d = letin.ClosetDetector(os.path.join(tmp, "closet.npy"))
    d.save_reference([brown])
    check("closet matches itself", d.score(brown) > 0.95, True)
    check("pink hallway is not the closet", d.is_closet(pink), False)
    check("closet with a person in front still counts", d.is_closet(person), True)

# --- pending visitors: counting let-ins and promoting
def unit(v):
    v = np.asarray(v, np.float32)
    return v / np.linalg.norm(v)
crop = np.full((200, 160, 3), 128, np.uint8)
a = unit(rng.normal(size=128))
b = unit(rng.normal(size=128))                                 # a different person
with tempfile.TemporaryDirectory() as tmp:
    store = letin.PendingVisitors(os.path.join(tmp, "pending"))
    counts = [store.record_letin(unit(a + rng.normal(0, 0.05, 128)), crop) for _ in range(10)]
    check("same visitor 10 times -> one entry, counts 1..10",
          (len({pid for pid, _ in counts}), [n for _, n in counts]), (1, list(range(1, 11))))
    pid_b, n_b = store.record_letin(b, crop)
    check("a different face gets its own entry", (pid_b != counts[0][0], n_b), (True, 1))
    moved = store.promote(counts[0][0], os.path.join(tmp, "faces"), "Friend")
    check("promote moves 10 photos into faces/Friend",
          (len(moved), all("/faces/Friend/" in m for m in moved)), (10, True))
    check("promoted visitor is no longer pending", store.match(a)[0] == counts[0][0], False)

print(f"\n{'all passed' if not failed else f'{failed} FAILED'}")
sys.exit(1 if failed else 0)
