#!/usr/bin/env python3
"""Watch the closet score live: is the door-open check seeing the door open?

Run on the Pi:  python3 tools/closet_watch.py [seconds]
Walk out / in through the door while it runs. Each line is one camera frame:
time, closet score (1.0 = looks exactly like the closet picture), and a bar.
The threshold (letin.CLOSET_MATCH) is marked with |.
Pauses the Peephole service (it holds the camera) and restarts it.
"""

import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import faces  # noqa: E402
import letin  # noqa: E402

seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 60
detector = letin.ClosetDetector()
if not detector.ready:
    sys.exit("no closet picture yet: run tools/set_closet.py")

running = subprocess.run(["systemctl", "--user", "is-active", "--quiet", "peephole"]).returncode == 0
if running:
    subprocess.run(["systemctl", "--user", "stop", "peephole"], check=True)
try:
    from picamera2 import Picamera2
    picam2 = Picamera2()
    picam2.configure(picam2.create_preview_configuration(main={"size": (1296, 972)}))
    picam2.start()
    time.sleep(1.0)
    print(f"watching for {seconds:.0f} s - walk through the door now", flush=True)
    mark = int(letin.CLOSET_MATCH * 40)
    begin = time.monotonic()
    peak = -1.0
    while time.monotonic() - begin < seconds:
        score = detector.score(faces.upright_bgr(picam2.capture_array("main")))
        peak = max(peak, score)
        n = max(0, int(score * 40))
        bar = "".join("#" if i < n else ("|" if i == mark else " ") for i in range(41))
        print(f"{time.monotonic() - begin:5.1f}s  {score:5.2f} {bar}"
              + ("  DOOR OPEN" if score >= letin.CLOSET_MATCH else ""), flush=True)
        time.sleep(0.1)
    picam2.stop()
    picam2.close()
    print(f"\nhighest closet score: {peak:.2f} (threshold {letin.CLOSET_MATCH:.2f})")
finally:
    if running:
        subprocess.run(["systemctl", "--user", "start", "peephole"], check=True)
        print("peephole service started again")
