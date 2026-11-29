"""Weather radar for the Weather screen: Environment and Climate Change
Canada's composite, a frame every six minutes, over a map of the region.

The region is wide on purpose: a box some 600 by 400 km, centred on the
weather place rounded to a whole degree. That is all that is ever asked for,
so the requests say which part of the country, not which town.

The map underneath is drawn here from Natural Earth's public-domain outlines
(land, lakes, borders, cities), fetched once.
"""

import calendar
import io
import json
import math
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw

import transit
import weather

DATA = Path(os.environ.get("FRAMEDRIVE_DATA") or "/var/lib/framedrive") / "radar"
GEOMET = (os.environ.get("FRAMEDRIVE_RADAR_URL") or "https://geo.weather.gc.ca/geomet").strip()
OUTLINES = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/"
ENABLED = weather.ENABLED and GEOMET.lower() != "off"

HALF_LAT, HALF_LON = 1.75, 4.0  # degrees either side of the centre
WIDTH = 1600  # pixels across
FRAMES = 12  # how many six-minute frames to loop: a little over an hour
LAYERS = {"rain": "RADAR_1KM_RRAI", "snow": "RADAR_1KM_RSNO"}
TIMES_FRESH = 120  # seconds the list of frame times is reused
CREDIT = "Radar: Environment and Climate Change Canada · Map: Natural Earth"

EARTH = 6378137.0
# One look for every map: the bus map's colours. Water is the one thing that map has no word for.
_LOOK = transit.THEMES["dark"]
LAND, BORDER, TOWN, NAME = _LOOK["PAPER"], _LOOK["MAJOR"], _LOOK["LABEL"], _LOOK["LABEL"]
WATER = transit.WATER


class RadarError(Exception):
    """Why there is no radar, in words for the page."""


def fetch(url, timeout=30):
    request = urllib.request.Request(url, headers={"User-Agent": "FrameDrive"})
    with urllib.request.urlopen(request, timeout=timeout) as reply:
        return reply.read()


def mercator(lat, lon):
    return EARTH * math.radians(lon), EARTH * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


class Radar:
    def __init__(self):
        self.lock = threading.Lock()
        lat, lon = (round(weather.PLACE[0]), round(weather.PLACE[1])) if weather.ENABLED else (0, 0)
        self.south, self.north = lat - HALF_LAT, lat + HALF_LAT
        self.west, self.east = lon - HALF_LON, lon + HALF_LON
        self.x0, self.y0 = mercator(self.south, self.west)
        self.x1, self.y1 = mercator(self.north, self.east)
        self.size = (WIDTH, round(WIDTH * (self.y1 - self.y0) / (self.x1 - self.x0)))
        self.times = (0.0, {})  # when asked, {layer: [time, ...]}
        self.frames = {}  # (layer, time) -> PNG bytes
        self.legends = {}

    def xy(self, lat, lon):
        x, y = mercator(lat, lon)
        return ((x - self.x0) / (self.x1 - self.x0) * self.size[0],
                (self.y1 - y) / (self.y1 - self.y0) * self.size[1])

    # --- the map underneath

    def _outline(self, name):
        kept = DATA / f"{name}.geojson"
        if not kept.exists():
            tmp = kept.with_suffix(".tmp")
            tmp.write_bytes(fetch(OUTLINES + f"{name}.geojson", timeout=120))
            os.replace(tmp, kept)
        return json.loads(kept.read_text())["features"]

    def _rings(self, geometry):
        """The rings or lines of a GeoJSON geometry that come near the box, as pixel points."""
        kind, coords = geometry["type"], geometry["coordinates"]
        parts = {"Polygon": [coords], "MultiPolygon": coords, "LineString": [[coords]],
                 "MultiLineString": [[c] for c in coords]}.get(kind, [])
        for part in parts:
            for ring in part:
                if any(self.west - 2 < lon < self.east + 2 and self.south - 2 < lat < self.north + 2
                       for lon, lat, *_ in ring):
                    yield [self.xy(max(min(lat, 85), -85), lon) for lon, lat, *_ in ring]

    def base(self):
        """The map without any weather, as PNG bytes. Drawn once and kept."""
        kept = DATA / f"base3-{self.south}-{self.west}-{WIDTH}.png"
        try:
            return kept.read_bytes()
        except OSError:
            pass
        with self.lock:
            DATA.mkdir(parents=True, exist_ok=True)
            try:
                land = self._outline("ne_50m_land")
                lakes = self._outline("ne_10m_lakes")
                borders = self._outline("ne_50m_admin_1_states_provinces_lines") + \
                    self._outline("ne_50m_admin_0_boundary_lines_land")
                places = self._outline("ne_10m_populated_places_simple")
            except (OSError, ValueError, KeyError) as exc:
                raise RadarError(f"Could not fetch the map outlines ({exc})") from exc
            scale = 2  # drawn at twice the size and shrunk, for smooth edges
            w, h = self.size[0] * scale, self.size[1] * scale
            image = Image.new("RGB", (w, h), WATER)
            draw = ImageDraw.Draw(image)

            def big(points):
                return [(x * scale, y * scale) for x, y in points]

            for feature in land:
                for ring in self._rings(feature["geometry"]):
                    draw.polygon(big(ring), fill=LAND)
            for feature in lakes:
                for ring in self._rings(feature["geometry"]):
                    if len(ring) > 2:
                        draw.polygon(big(ring), fill=WATER)
            for feature in borders:
                for line in self._rings(feature["geometry"]):
                    draw.line(big(line), fill=BORDER, width=2 * scale)
            image = image.resize(self.size, Image.LANCZOS)
            draw = ImageDraw.Draw(image)
            face = transit.font(24)
            towns = []
            for feature in places:
                props = feature["properties"]
                lon, lat = feature["geometry"]["coordinates"][:2]
                if self.west < lon < self.east and self.south < lat < self.north and (props.get("pop_max") or 0) >= 100000:
                    towns.append((-(props.get("pop_max") or 0), props.get("name") or "", lat, lon))
            placed = [self.xy(weather.PLACE[0], weather.PLACE[1])]  # the page writes the place's own name there
            for _, name, lat, lon in sorted(towns)[:22]:
                x, y = self.xy(lat, lon)
                if any(abs(x - px) < 120 and abs(y - py) < 26 for px, py in placed):
                    continue
                placed.append((x, y))
                draw.ellipse((x - 4, y - 4, x + 4, y + 4), fill=TOWN)
                left = x > self.size[0] - 160
                draw.text((x - 10 if left else x + 10, y), name, font=face, fill=NAME, anchor="rm" if left else "lm",
                          stroke_width=3, stroke_fill=LAND)
            out = io.BytesIO()
            image.save(out, "PNG")
            tmp = kept.with_suffix(".tmp")
            tmp.write_bytes(out.getvalue())
            os.replace(tmp, kept)
            print("radar: map drawn", flush=True)
            return out.getvalue()

    # --- the weather on top

    def _times(self, layer):
        at, known = self.times
        if layer in known and time.monotonic() - at < TIMES_FRESH:
            return known[layer]
        query = urllib.parse.urlencode({"SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetCapabilities",
                                        "LAYER": layer})
        try:
            text = fetch(f"{GEOMET}?{query}").decode("utf-8", "replace")
            span = re.search(r'<Dimension[^>]*name="time"[^>]*>\s*([^<\s]+)\s*</Dimension>', text)[1]
            first, last, step = span.split("/")
            minutes = int(re.fullmatch(r"PT(\d+)M", step)[1])
            end = time.strptime(last, "%Y-%m-%dT%H:%M:%SZ")
        except (OSError, ValueError, TypeError, IndexError) as exc:
            raise RadarError("Environment Canada's radar did not answer") from exc
        end_at = calendar.timegm(end)
        times = [time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(end_at - i * minutes * 60))
                 for i in range(FRAMES - 1, -1, -1)]
        times = [t for t in times if t >= first]
        self.times = (time.monotonic(), {**known, layer: times})
        return times

    def listing(self, kind):
        """What the page needs to play the loop."""
        if not ENABLED:
            raise RadarError("The radar needs the weather place to be set")
        layer = LAYERS.get(kind, LAYERS["rain"])
        with self.lock:
            times = self._times(layer)
        x, y = self.xy(weather.PLACE[0], weather.PLACE[1])
        return {"kind": kind if kind in LAYERS else "rain", "times": times,
                "width": self.size[0], "height": self.size[1],
                "place": [x / self.size[0], y / self.size[1]], "name": weather.NAME, "credit": CREDIT}

    def frame(self, kind, when):
        """One radar frame as a see-through PNG the size of the map."""
        layer = LAYERS.get(kind, LAYERS["rain"])
        with self.lock:
            if when not in self._times(layer):
                raise RadarError("No such radar frame")
            kept = self.frames.get((layer, when))
        if kept:
            return kept
        query = urllib.parse.urlencode({
            "SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetMap", "LAYERS": layer, "CRS": "EPSG:3857",
            "BBOX": f"{self.x0:.0f},{self.y0:.0f},{self.x1:.0f},{self.y1:.0f}",
            "WIDTH": self.size[0], "HEIGHT": self.size[1], "FORMAT": "image/png", "TRANSPARENT": "TRUE", "TIME": when})
        try:
            data = fetch(f"{GEOMET}?{query}")
        except OSError as exc:
            raise RadarError("Environment Canada's radar did not answer") from exc
        if not data.startswith(b"\x89PNG"):
            raise RadarError("Environment Canada's radar sent no picture")
        with self.lock:
            self.frames[(layer, when)] = data
            wanted = {(l, t) for l, ts in self.times[1].items() for t in ts}
            for key in [k for k in self.frames if k not in wanted]:
                del self.frames[key]
        return data

    def legend(self, kind):
        layer = LAYERS.get(kind, LAYERS["rain"])
        if layer not in self.legends:
            query = urllib.parse.urlencode({"SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetLegendGraphic",
                                            "LAYER": layer, "FORMAT": "image/png", "SLD_VERSION": "1.1.0"})
            try:
                self.legends[layer] = fetch(f"{GEOMET}?{query}")
            except OSError as exc:
                raise RadarError("Environment Canada's radar did not answer") from exc
        return self.legends[layer]


RADAR = Radar()
