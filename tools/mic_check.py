#!/usr/bin/env python3
"""Hardware check: record from the USB microphone and show a live loudness bar.

Run on the Pi:  python3 tools/mic_check.py [seconds]
Talk or clap while it runs; the bar should jump. Nothing is saved.

Levels are in dBFS: 0 = loudest possible, about -50 = quiet room,
about -30 to -15 = someone talking nearby.
"""

import array
import math
import subprocess
import sys

DEVICE = "plughw:2,0"      # card 2 = "USB PnP Sound Device" (see: arecord -l)
RATE = 16000
seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 10
chunk = RATE // 4          # 0.25 s per bar

# arecord writes raw 16-bit samples to its output; we read them as they come.
rec = subprocess.Popen(["arecord", "-D", DEVICE, "-f", "S16_LE", "-r", str(RATE),
                        "-c", "1", "-t", "raw", "-q", "-d", str(math.ceil(seconds))],
                       stdout=subprocess.PIPE)
loudest = -100.0
print(f"listening for {seconds:.0f} s on {DEVICE} - talk or clap!")
while True:
    data = rec.stdout.read(chunk * 2)       # 2 bytes per sample
    if len(data) < 2:
        break
    samples = array.array("h", data)
    rms = math.sqrt(sum(x * x for x in samples) / len(samples))
    db = 20 * math.log10(max(rms, 1) / 32768)
    loudest = max(loudest, db)
    bar = "#" * max(0, int((db + 60) / 1.5))  # -60 dB = empty, 0 dB = full
    print(f"{db:6.1f} dBFS |{bar}", flush=True)
rec.wait()
print(f"\nloudest: {loudest:.1f} dBFS  ->  ",
      "heard sound" if loudest > -35 else "only quiet background (talk closer/louder?)")
