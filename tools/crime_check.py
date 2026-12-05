#!/usr/bin/env python3
"""Live check: download CompStat data and print what the screen would show.

Run on the Pi:
  python3 tools/crime_check.py            # around your home (from secrets.env)
  python3 tools/crime_check.py --example  # around Times Square instead

Your home coordinates are read from ~/.config/peephole/secrets.env and are
never printed.
"""

import logging
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import crime  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(message)s")

if "--example" in sys.argv:
    lat, lon, where = 40.7580, -73.9855, "Times Square (example)"
else:
    secrets = {}
    path = os.path.expanduser("~/.config/peephole/secrets.env")
    if os.path.exists(path):
        for line in open(path):
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.strip().split("=", 1)
                secrets[key] = value
    try:
        lat, lon, where = float(secrets["HOME_LAT"]), float(secrets["HOME_LON"]), "home"
    except (KeyError, ValueError):
        sys.exit("HOME_LAT / HOME_LON missing or invalid in secrets.env (or use --example)")

watch = crime.CrimeWatch(lat, lon)
print("downloading if the cache is old (takes ~10 s)...")
ok = watch.refresh_if_due()
print(f"\n--- what the screen would show, around {where} ---")
for line in watch.lines():
    print(line)
sys.exit(0 if ok else 1)
