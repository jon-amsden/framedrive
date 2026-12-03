"""Home: the point the maps call home (the bus map, the flights map, each
place's map). Chosen on the Settings screen by moving a map until its cross is
on the house, and kept in home.json in the data folder; until then,
FRAMEDRIVE_BUS_HOME. It is never sent anywhere.

The screens read it when FrameDrive starts, so saving a new home restarts it.
"""

import json
import os
import re
from pathlib import Path

DATA = Path(os.environ.get("FRAMEDRIVE_DATA") or "/var/lib/framedrive")
FILE = DATA / "home.json"
SIZE = (1600, 900)  # the map drawn for choosing; the page shows the middle of it


def _from_settings():
    text = (os.environ.get("FRAMEDRIVE_BUS_HOME") or "").strip()
    found = [float(v) for v in re.split(r"[\s,]+", text) if v][:2]
    return found if len(found) == 2 else None


def get():
    """[lat, lon] of home, or None if it was never set."""
    try:
        saved = json.loads(FILE.read_text())
        spot = [float(saved["lat"]), float(saved["lon"])]
        if -90 <= spot[0] <= 90 and -180 <= spot[1] <= 180:
            return spot
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return _from_settings()


def save(lat, lon):
    lat, lon = float(lat), float(lon)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("That is not a place on Earth")
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"lat": round(lat, 6), "lon": round(lon, 6)}))
    os.replace(tmp, FILE)


_maps = {}


def draw_map(lat, lon, km):
    """JPEG of the streets around a point, km wide, in the bus map's look, with no marks:
    the page puts its cross in the middle. Streets come from the Traffic screen's saved maps."""
    import places
    import transit
    lat, lon = round(float(lat), 5), round(float(lon), 5)
    km = min(max(float(km), 0.5), 64.0)
    key = (lat, lon, km)
    if key in _maps:
        return _maps[key]
    view = transit.View(lat, lon, km, SIZE)
    south, west, north, east = view.bounds()
    streets = None
    for which in ("closer", "city", "region"):  # the most detailed that covers the whole map
        held = places._saved_streets(which)
        if held and transit.covers(held[0], [south, west, north, east]):
            streets = held[1]
            break
    if streets is None:  # partly outside every saved map: the widest one that has streets here
        for which in ("closer", "city", "region"):
            held = places._saved_streets(which)
            if held and held[1] and held[0][0] < north and held[0][2] > south and held[0][1] < east and held[0][3] > west:
                streets = held[1]
                break
    transit.use_theme("dark")
    widths = ((1, 3), (2, 7), (3, 11)) if km <= 16 else ((2, 6), (3, 10))
    picture = transit.jpeg(transit.plain_map(view, streets, "Streets © OpenStreetMap contributors" if streets else "",
                                             widths), quality=82)
    if len(_maps) > 12:
        _maps.clear()
    _maps[key] = picture
    return picture
