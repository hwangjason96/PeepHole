#!/usr/bin/env python3
"""Take the "empty hallway" picture for the presence check, right now.

Run on the Pi when NOBODY is in front of the door camera:
  python3 tools/set_background.py
Run it once in daylight and once at night (lamp): Peephole keeps a dark and a
bright picture, and a new one replaces the one it looks most like.
(Peephole also updates them by itself.)
Pauses the Peephole service (it holds the camera) and restarts it.
"""

import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import faces     # noqa: E402
import presence  # noqa: E402

running = subprocess.run(["systemctl", "--user", "is-active", "--quiet", "peephole"]).returncode == 0
if running:
    subprocess.run(["systemctl", "--user", "stop", "peephole"], check=True)
try:
    from picamera2 import Picamera2
    picam2 = Picamera2()
    picam2.configure(picam2.create_preview_configuration(main={"size": (1296, 972)}))
    picam2.start()
    time.sleep(2.0)                          # let exposure settle
    image = faces.upright_bgr(picam2.capture_array("main"))
    picam2.stop()
    picam2.close()
    engine = faces.FaceEngine()
    if [f for f in engine.detect(image) if faces.face_size(f) >= faces.MIN_FACE_PX]:
        sys.exit("a face is in view: run this again when the hallway is empty")
    meter = presence.PresenceMeter()
    slot = meter.set_background(image)
    print(f"empty-hallway picture saved as the {slot} one ({presence.BACKGROUND_FILES[slot]})")
finally:
    if running:
        subprocess.run(["systemctl", "--user", "start", "peephole"], check=True)
        print("peephole service started again")
