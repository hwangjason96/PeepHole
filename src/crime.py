"""Crime near home, from NYPD CompStat 2.0 (https://compstat.nypdonline.org).

CompStat publishes the 7 major felonies once a week (Mon-Sun), each mapped
to the nearest intersection. Its website loads them from an UNDOCUMENTED
JSON API, which this module calls the same way the website does. Because
nobody promised that API will stay the same, every failure is handled:
we keep the last good data and try again later.

Privacy: your home coordinates never leave the Pi. We download the whole
city's incidents and subway stations, and filter by distance locally.
"""

import json
import logging
import math
import os
import re
import threading
import time
from datetime import datetime, timedelta

import requests

log = logging.getLogger("peephole.crime")

# ---- Settings -------------------------------------------------------------
RADIUS_MILES = 1.0
MAX_SHOWN = 3                  # show the newest 3, then "+N more"
REFRESH_HOURS = 12             # CompStat changes weekly; twice a day is plenty
RETRY_MINUTES = 30             # after a failed download, try again this soon
STATIONS_REFRESH_DAYS = 30     # the subway station list hardly ever changes
CACHE_DIR = os.path.expanduser("~/.cache/peephole")
# ---------------------------------------------------------------------------

COMPSTAT_URL = ("https://compstat.nypdonline.org/api/reports/"
                "7d9951ab-45d8-41af-bcc7-10e2f1874de0/data")   # "Incident Map"
# Display name -> the ID CompStat uses (found by watching the website's requests)
CRIME_IDS = {
    "Murder": "Murder",
    "Rape": "Rape",
    "Robbery": "Robbery",
    "Felony assault": "Fel. Assault",
    "Burglary": "Burglary",
    "Grand larceny": "Gr. Larceny",
    "Car theft": "G.L.A.",
}
STATIONS_URL = ("https://data.ny.gov/resource/39hk-dx4f.json?$limit=2000"
                "&$select=stop_name,daytime_routes,gtfs_latitude,gtfs_longitude")
HEADERS = {"User-Agent": "Peephole home door camera (personal project)"}


# ---- Geometry ---------------------------------------------------------------
def miles_between(lat1, lon1, lat2, lon2) -> float:
    """Distance over the Earth's surface (the haversine formula)."""
    r = 3958.8  # Earth's radius in miles
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def compass(lat1, lon1, lat2, lon2) -> str:
    """Direction from point 1 to point 2, as N, NE, E, ..."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    degrees = (math.degrees(math.atan2(x, y)) + 360) % 360
    return ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][round(degrees / 45) % 8]


# ---- Parsing CompStat's answer ----------------------------------------------
def parse_incident(item: dict, crime: str):
    """One map point -> dict, or None if it can't be understood.

    item["value"] is "lat,lon"; item["tooltipHtml"] is the popup the website
    shows, e.g. <h5>Robbery</h5> ... <span>CAR JACKING</span> ... <span>11/29/26 6AM</span>.
    Long descriptions are cut off ("GRAND BY CREDIT .."), but the full text is
    then in a title="..." attribute, so we prefer that."""
    try:
        lat, lon = (float(x) for x in item["value"].split(","))
        html = item.get("tooltipHtml") or ""
        spans = re.findall(r'<span(?:\s+title="([^"]*)")?[^>]*>([^<]*)</span>', html)
        texts = [(title or text).strip() for title, text in spans]
        detail, when_text = texts[0], texts[-1]
        when = datetime.strptime(when_text, "%m/%d/%y %I%p")
    except (KeyError, ValueError, IndexError, TypeError, AttributeError):
        return None
    return {"crime": crime, "detail": detail, "when": when.isoformat(),
            "lat": lat, "lon": lon}


# ---- Downloading -------------------------------------------------------------
def download_week() -> list:
    """All mapped major felonies in the city for the latest CompStat week.
    Raises on any failure, so we never cache a half-finished download."""
    incidents = []
    for crime, record_id in CRIME_IDS.items():
        filters = [{"key": "PRECINCTKey", "values": ["Citywide"]},
                   {"key": "BOROKey", "values": ["Citywide"]},
                   {"key": "RECORDID", "values": [f"WTD_COMPLAINTS_{record_id}"]}]
        reply = requests.post(COMPSTAT_URL, json=filters, headers=HEADERS, timeout=60)
        reply.raise_for_status()
        items = reply.json()
        if not isinstance(items, list):
            raise ValueError(f"unexpected answer for {crime}")
        parsed = [parse_incident(i, crime) for i in items if i.get("metric") == 1]
        incidents += [p for p in parsed if p]
        time.sleep(1)  # be polite: one request at a time
    if not incidents:
        raise ValueError("CompStat returned no incidents at all (API changed?)")
    return incidents


def download_stations() -> list:
    reply = requests.get(STATIONS_URL, headers=HEADERS, timeout=60)
    reply.raise_for_status()
    stations = []
    for s in reply.json():
        try:
            stations.append({"name": s["stop_name"], "routes": s.get("daytime_routes", ""),
                             "lat": float(s["gtfs_latitude"]), "lon": float(s["gtfs_longitude"])})
        except (KeyError, ValueError):
            continue
    if len(stations) < 100:
        raise ValueError("station list looks wrong")
    return stations


# ---- Turning incidents into lines for the screen --------------------------------
def nearest_station(lat, lon, stations):
    if not stations:
        return None
    return min(stations, key=lambda s: miles_between(lat, lon, s["lat"], s["lon"]))


def nearby(incidents, home_lat, home_lon, stations):
    """Incidents within RADIUS_MILES of home, newest first, with distance,
    direction and nearest subway station added."""
    result = []
    for inc in incidents:
        miles = miles_between(home_lat, home_lon, inc["lat"], inc["lon"])
        if miles > RADIUS_MILES:
            continue
        station = nearest_station(inc["lat"], inc["lon"], stations)
        result.append({**inc, "miles": miles,
                       "direction": compass(home_lat, home_lon, inc["lat"], inc["lon"]),
                       "station": station})
    return sorted(result, key=lambda i: i["when"], reverse=True)


def week_label(incidents) -> str:
    """'11/23-11/29' for the CompStat week (Monday to Sunday) of the data."""
    if not incidents:
        return "last week"
    newest = max(datetime.fromisoformat(i["when"]) for i in incidents)
    monday = newest - timedelta(days=newest.weekday())
    sunday = monday + timedelta(days=6)
    return f"{monday:%-m/%-d}-{sunday:%-m/%-d}"


def describe(inc) -> str:
    when = datetime.fromisoformat(inc["when"])
    hour = when.strftime("%-I %p").lower()
    detail = inc["detail"].capitalize().replace(",", ", ").replace("  ", " ")
    where = f"{inc['miles']:.1f} mi {inc['direction']}"
    station = inc.get("station")
    if station:
        where += f", near {station['name']} ({station['routes']})"
    return f"{inc['crime']}: {detail}\n{when:%a %-m/%-d} {hour} · {where}"


def summary_lines(incidents, home_lat, home_lon, stations) -> list:
    """What the screen shows: a title, then up to MAX_SHOWN incidents."""
    close = nearby(incidents, home_lat, home_lon, stations)
    title = f"Major crimes within {RADIUS_MILES:g} mi · week of {week_label(incidents)}"
    if not close:
        return [title, "None reported nearby."]
    lines = [title] + [describe(i) for i in close[:MAX_SHOWN]]
    if len(close) > MAX_SHOWN:
        lines.append(f"+{len(close) - MAX_SHOWN} more")
    return lines


# ---- The background worker ------------------------------------------------------
class CrimeWatch:
    """Keeps a fresh copy of nearby crime data, downloading in the background.

    lines() is instant: it only reads the cached copy. So a walk-up never
    waits for the internet."""

    def __init__(self, home_lat: float, home_lon: float):
        self.home = (home_lat, home_lon)
        self._lock = threading.Lock()
        os.makedirs(CACHE_DIR, exist_ok=True)
        self._incidents, self._fetched_at = self._load("crime.json", "incidents")
        self._stations, self._stations_at = self._load("stations.json", "stations")

    # cache files: {"saved_at": <unix time>, "<key>": [...]}
    def _load(self, name, key):
        try:
            with open(os.path.join(CACHE_DIR, name)) as f:
                data = json.load(f)
            return data[key], data["saved_at"]
        except (OSError, ValueError, KeyError):
            return [], 0

    def _save(self, name, key, value):
        path = os.path.join(CACHE_DIR, name)
        with open(path + ".tmp", "w") as f:
            json.dump({"saved_at": time.time(), key: value}, f)
        os.replace(path + ".tmp", path)  # all-or-nothing: never a half-written file

    def refresh_if_due(self) -> bool:
        """Download what's out of date. Returns False if something failed."""
        ok = True
        if time.time() - self._stations_at > STATIONS_REFRESH_DAYS * 86400:
            try:
                stations = download_stations()
                self._save("stations.json", "stations", stations)
                with self._lock:
                    self._stations, self._stations_at = stations, time.time()
                log.info("subway stations updated (%d)", len(stations))
            except Exception as e:
                ok = False
                log.warning("could not update subway stations: %s", type(e).__name__)
        if time.time() - self._fetched_at > REFRESH_HOURS * 3600:
            try:
                incidents = download_week()
                self._save("crime.json", "incidents", incidents)
                with self._lock:
                    self._incidents, self._fetched_at = incidents, time.time()
                near = len(nearby(incidents, *self.home, []))
                log.info("crime data updated: week of %s, %d citywide, %d within %g mi",
                         week_label(incidents), len(incidents), near, RADIUS_MILES)
            except Exception as e:
                ok = False
                log.warning("could not update crime data (%s); keeping the last copy",
                            type(e).__name__)
        return ok

    def run_forever(self) -> None:
        """Background thread: refresh when due; retry sooner after a failure."""
        while True:
            ok = self.refresh_if_due()
            time.sleep(600 if ok else RETRY_MINUTES * 60)

    def lines(self) -> list:
        with self._lock:
            incidents, stations = self._incidents, self._stations
        if not incidents:
            return ["Crime data not downloaded yet."]
        return summary_lines(incidents, *self.home, stations)
