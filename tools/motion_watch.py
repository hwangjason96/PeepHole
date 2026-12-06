#!/usr/bin/env python3
"""Record the camera-motion numbers (src/motion.py) for every frame.

Run on the Pi:  python3 tools/motion_watch.py [seconds] [output.txt]
Do the things you want measured while it runs (walk past, open the door,
cover the lens). Frames are taken ~3 per second, like Peephole does.
Columns: time, dx (sideways slide), response (how sure), brightness,
detail, sharpness, coverage (difference from the empty hallway), closet score,
change (share of the picture changed since the previous frame).
Pauses the Peephole service (it holds the camera) and restarts it.
"""

import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import faces   # noqa: E402
import letin   # noqa: E402
import motion  # noqa: E402
import presence  # noqa: E402

seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 120
closet = letin.ClosetDetector()
meter = presence.PresenceMeter()

running = subprocess.run(["systemctl", "--user", "is-active", "--quiet", "peephole"]).returncode == 0
if running:
    subprocess.run(["systemctl", "--user", "stop", "peephole"], check=True)
try:
    from picamera2 import Picamera2
    picam2 = Picamera2()
    picam2.configure(picam2.create_preview_configuration(main={"size": (1296, 972)}))
    picam2.start()
    time.sleep(1.0)
    print(f"recording for {seconds:.0f} s", flush=True)
    print("   time     dx     dy  resp  bright detail  sharp  cover closet change", flush=True)
    begin = time.monotonic()
    previous = None
    while time.monotonic() - begin < seconds:
        started = time.monotonic()
        image = faces.upright_bgr(picam2.capture_array("main"))
        m, previous = motion.measure(image, previous)
        score = closet.score(image) if closet.ready else float("nan")
        cover = meter.coverage(image) if meter.ready else float("nan")
        print(f"{started - begin:7.2f} {m.dx:6.1f} {m.dy:6.1f} {m.response:5.2f} "
              f"{m.brightness:7.1f} {m.detail:6.1f} {m.sharpness:6.1f} {cover:6.2f} {score:6.2f} "
              f"{m.change if m.change is not None else float('nan'):6.3f}",
              flush=True)
        time.sleep(max(0.0, 0.33 - (time.monotonic() - started)))
    picam2.stop()
    picam2.close()
finally:
    if running:
        subprocess.run(["systemctl", "--user", "start", "peephole"], check=True)
        print("peephole service started again", flush=True)
