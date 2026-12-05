#!/usr/bin/env python3
"""Offline tests for src/crime.py (no internet, no hardware).

Run:  python3 tools/test_crime.py
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import crime  # noqa: E402

failed = 0


def check(name, got, want):
    global failed
    ok = got == want
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n      got {got!r}, want {want!r}"))


# Two real-looking CompStat map points (copied from the live API, shortened)
ROBBERY = {"metric": 1, "value": "40.7600000,-73.9850000",
           "tooltipHtml": '<h5 style="x">Robbery</h5></div><div> <div class="text-left">'
                          '<span>CAR JACKING</span></div><div><span>11/29/26 6AM</span></div>'}
LARCENY = {"metric": 1, "value": "40.8657999,-73.9200000",
           "tooltipHtml": '<h5>Gr. Larceny</h5><div class="text-left"><span title="GRAND BY CREDIT '
                          'CARD ACCT COMPROMISE-EXISTING ACCT">GRAND BY CREDIT ..</span></div>'
                          '<div><span>11/23/26 2PM</span></div>'}

# --- parsing
r = crime.parse_incident(ROBBERY, "Robbery")
check("parse: detail", r["detail"], "CAR JACKING")
check("parse: time", r["when"], "2026-11-29T06:00:00")
check("parse: location", (r["lat"], r["lon"]), (40.76, -73.985))
g = crime.parse_incident(LARCENY, "Grand larceny")
check("parse: uses full title when text is cut off", g["detail"],
      "GRAND BY CREDIT CARD ACCT COMPROMISE-EXISTING ACCT")
check("parse: garbage -> None", crime.parse_incident({"value": "nope"}, "X"), None)

# --- geometry (Times Square -> Grand Central is about 0.6 mi, to the southeast)
ts, gc = (40.7580, -73.9855), (40.7527, -73.9772)
check("distance TS->GC ~0.57 mi", round(crime.miles_between(*ts, *gc), 2), 0.57)
check("direction TS->GC", crime.compass(*ts, *gc), "SE")
check("direction north", crime.compass(40.0, -74.0, 40.1, -74.0), "N")
check("direction west", crime.compass(40.0, -74.0, 40.0, -74.1), "W")

# --- filtering + formatting, with Times Square as "home"
stations = [{"name": "Times Sq-42 St", "routes": "N Q R W", "lat": 40.7553, "lon": -73.9868},
            {"name": "Dyckman St", "routes": "A", "lat": 40.8656, "lon": -73.9274}]
incidents = [r, g]     # robbery is 0.15 mi away, larceny ~7.7 mi away
close = crime.nearby(incidents, *ts, stations)
check("only incidents within 1 mile", [i["crime"] for i in close], ["Robbery"])
check("nearest station attached", close[0]["station"]["name"], "Times Sq-42 St")
check("week label (Mon-Sun)", crime.week_label(incidents), "11/23-11/29")
lines = crime.summary_lines(incidents, *ts, stations)
check("title line", lines[0], "Major crimes within 1 mi · week of 11/23-11/29")
check("incident line", lines[1],
      "Robbery: Car jacking\nSun 11/29 6 am · 0.1 mi N, near Times Sq-42 St (N Q R W)")
check("nothing nearby", crime.summary_lines([g], *ts, stations)[1], "None reported nearby.")

many = [dict(r, when=f"2026-11-2{d}T10:00:00") for d in range(3, 10)]  # 7 robberies
lines = crime.summary_lines(many, *ts, stations)
check("max 3 shown + count", (len(lines), lines[-1]), (5, "+4 more"))
check("newest first", lines[1].split("\n")[1][:9], "Sun 11/29")

print(f"\n{'all passed' if not failed else f'{failed} FAILED'}")
sys.exit(1 if failed else 0)
