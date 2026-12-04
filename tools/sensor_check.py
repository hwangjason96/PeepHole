#!/usr/bin/env python3
"""Hardware check: print the motion sensors and the sonar distance live.

Run on the Pi:  python3 tools/sensor_check.py [seconds]
Pins are the ones in README.md.
"""

import sys
import time

from gpiozero import DigitalInputDevice, DistanceSensor

PIR_INSIDE = 27
PIR_OUTSIDE = 22
SONAR_TRIG = 23
SONAR_ECHO = 24

seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 20

# PIR sensors drive their output HIGH on motion, so no pull-up resistor.
inside = DigitalInputDevice(PIR_INSIDE, pull_up=False)
outside = DigitalInputDevice(PIR_OUTSIDE, pull_up=False)
sonar = DistanceSensor(echo=SONAR_ECHO, trigger=SONAR_TRIG, max_distance=3)

print(f"watching for {seconds:.0f}s  (inside=GPIO{PIR_INSIDE}, outside=GPIO{PIR_OUTSIDE}, "
      f"sonar trig=GPIO{SONAR_TRIG} echo=GPIO{SONAR_ECHO})")
end = time.monotonic() + seconds
seen = {"inside": 0, "outside": 0}
distances = []
while time.monotonic() < end:
    d = sonar.distance * 100  # metres -> cm; 300 means "nothing within 3 m"
    distances.append(d)
    seen["inside"] += inside.value
    seen["outside"] += outside.value
    print(f"inside={'MOTION' if inside.value else '-':6}  "
          f"outside={'MOTION' if outside.value else '-':6}  distance={d:6.1f} cm", flush=True)
    time.sleep(0.5)

print("\nsummary:")
print(f"  inside PIR HIGH in {seen['inside']}/{len(distances)} samples")
print(f"  outside PIR HIGH in {seen['outside']}/{len(distances)} samples")
print(f"  distance min/max: {min(distances):.1f} / {max(distances):.1f} cm")
