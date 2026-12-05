#!/usr/bin/env python3
"""Hardware check: take one photo with Picamera2 and print how bright it is.

Run on the Pi:  python3 tools/camera_check.py [output.jpg]

Only one program can have the camera open, and the Peephole service keeps
it open. This script pauses the service, takes the photo, and starts the
service again (even if something goes wrong).
"""

import subprocess
import sys
import time

out = sys.argv[1] if len(sys.argv) > 1 else "/home/homesec/Pictures/camera_check.jpg"


def service(action: str) -> None:
    subprocess.run(["systemctl", "--user", action, "peephole"], check=True)


was_running = subprocess.run(["systemctl", "--user", "is-active", "--quiet", "peephole"]).returncode == 0
if was_running:
    print("pausing the peephole service (it holds the camera)...")
    service("stop")

try:
    from picamera2 import Picamera2

    picam2 = Picamera2()
    picam2.configure(picam2.create_still_configuration())
    picam2.start()
    time.sleep(1.5)                    # let exposure and colors settle
    metadata = picam2.capture_file(out)
    picam2.close()

    lux = metadata.get("Lux", 0)
    print(f"saved {out}")
    print(f"  light level : {lux:.1f} lux  ", end="")
    print("(very dark - lens covered?)" if lux < 1 else "(ok)")
    print(f"  exposure    : {metadata.get('ExposureTime', 0) / 1000:.1f} ms")
    print(f"  gain        : {metadata.get('AnalogueGain', 0):.1f}")
finally:
    if was_running:
        service("start")
        print("peephole service started again")
