#!/usr/bin/env python3
"""Hardware check: the USB microphone, with the SAME numbers Peephole uses.

Run on the Pi:  python3 tools/mic_check.py [seconds]
Talk, clap or knock while it runs; the bar should jump. Nothing is saved.

Each line shows the loudest 30 ms piece of the last 0.25 s in dBFS:
0 = loudest possible, about -50 = quiet room, about -30 to -15 = talking.
At the end it prints the loudest sound and whether it would count as a
"very loud noise" for the abnormal-activity check (alerts.LOUD_DB).

(If Peephole is in the middle of a visit it holds the mic; then try again.)
"""

import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import alerts  # noqa: E402
import sound   # noqa: E402

seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 10
mic = sound.Mic()
if not mic.available:
    sys.exit("USB microphone not found (arecord -l)")
print(f"listening for {seconds:.0f} s on {mic.device} - talk, clap or knock!")
mic.start("check")
begin = time.monotonic()
try:
    while time.monotonic() - begin < seconds:
        time.sleep(0.25)
        db = mic.loudest(time.monotonic() - 0.55, time.monotonic() - 0.3)
        bar = "#" * max(0, int((db + 60) / 1.5))     # -60 dB = empty, 0 dB = full
        mark = "  <- VERY LOUD" if db >= alerts.LOUD_DB else ""
        print(f"{db:6.1f} dBFS |{bar}{mark}", flush=True)
    time.sleep(0.4)                                  # last piece arrives
finally:
    mic.stop("check")
loudest = mic.loudest(begin)
talk = mic.speech_seconds(begin, time.monotonic())
print(f"\nloudest: {loudest:.1f} dBFS   speech heard: {talk:.1f} s")
print(f"very loud (>= {alerts.LOUD_DB:.0f} dBFS)? {'YES' if loudest >= alerts.LOUD_DB else 'no'}")
