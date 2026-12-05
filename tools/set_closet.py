#!/usr/bin/env python3
"""Teach Peephole what the CLOSET looks like (= the door is open).

Run on the Pi with the door CLOSED:  python3 tools/set_closet.py
  1. it looks at the hallway (door closed) for comparison,
  2. you OPEN the door during the countdown and hold it open ~3 s,
  3. it saves the closet's color fingerprint and prints how well
     "closet" and "hallway" can be told apart.
Pauses the Peephole service (it holds the camera) and restarts it.
"""

import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import faces  # noqa: E402
import letin  # noqa: E402

running = subprocess.run(["systemctl", "--user", "is-active", "--quiet", "peephole"]).returncode == 0
if running:
    subprocess.run(["systemctl", "--user", "stop", "peephole"], check=True)
try:
    from picamera2 import Picamera2
    picam2 = Picamera2()
    picam2.configure(picam2.create_preview_configuration(main={"size": (1296, 972)}))
    picam2.start()
    time.sleep(2.0)

    def grab():
        return faces.upright_bgr(picam2.capture_array("main"))

    hallway = [grab() for _ in range(3)]
    print("hallway (door closed) captured.")
    for s in range(8, 0, -1):
        print(f"OPEN THE DOOR NOW and hold it open... capturing in {s}", flush=True)
        time.sleep(1)
    closet = []
    for _ in range(6):
        closet.append(grab())
        time.sleep(0.5)
    for s in range(10, 0, -1):
        print(f"closet captured - CLOSE THE DOOR now... checking the hallway in {s}",
              flush=True)
        time.sleep(1)
    closed_again = grab()
    picam2.stop()
    picam2.close()

    detector = letin.ClosetDetector()
    detector.save_reference(closet)
    h = [detector.score(i) for i in hallway + [closed_again]]
    c = [detector.score(i) for i in closet]
    print(f"\ncloset fingerprint saved ({letin.CLOSET_FILE})")
    print(f"similarity to the closet picture (1.0 = same colors):")
    print(f"  closet frames : {min(c):.2f} - {max(c):.2f}")
    print(f"  hallway frames: {min(h):.2f} - {max(h):.2f}")
    print(f"  threshold now : {letin.CLOSET_MATCH:.2f}  "
          + ("OK: closet above, hallway below" if min(c) > letin.CLOSET_MATCH > max(h)
             else "-> adjust CLOSET_MATCH in src/letin.py to sit between the two"))
finally:
    if running:
        subprocess.run(["systemctl", "--user", "start", "peephole"], check=True)
        print("peephole service started again")
