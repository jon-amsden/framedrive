"""The traffic map: how fast the roads are moving, drawn on FrameDrive's own
map at three scales.

The roads are OpenStreetMap's, drawn like the bus map. The traffic is
TomTom's: see-through tiles coloured by speed against free flow, laid on top.
Needs FRAMEDRIVE_TOMTOM_KEY; without one the maps are drawn with no traffic.
Road closures from closures.py, if any lists are set, are drawn over both.

Privacy: the tiles asked for are always the same two blocks around the place
rounded to a tenth of a degree, one covering the region and one the city, so
they name a city and nothing closer. The closest view is cut out of the city
block here, around the middle of your bus stops if there are any.
"""

import io
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

import closures
import transit

DATA = Path(os.environ.get("FRAMEDRIVE_DATA") or "/var/lib/framedrive") / "traffic"
KEY = (os.environ.get("FRAMEDRIVE_TOMTOM_KEY") or "").strip()
PLACE = [round(float(v), 1) for v in re.split(
    r"[\s,]+", (os.environ.get("FRAMEDRIVE_TRAFFIC_PLACE") or os.environ.get("FRAMEDRIVE_WEATHER_PLACE") or "").strip()) if v]
NAME = (os.environ.get("FRAMEDRIVE_WEATHER_NAME") or "").strip()
STOPS = [s for s in re.split(r"[\s,]+", os.environ.get("FRAMEDRIVE_BUS_STOPS") or "") if s]
STREETS_URL = (os.environ.get("FRAMEDRIVE_BUS_STREETS") or "https://overpass-api.de/api/interpreter").strip()
TILES = "https://api.tomtom.com/traffic/map/4/tile/flow/relative0-dark/{z}/{x}/{y}.png?key={key}&tileSize=512"
ENABLED = len(PLACE) >= 2
SIZE = (1920, 1080)
FRESH_FOR = 120  # seconds one drawn map is handed out before the traffic is fetched again
CREDIT_ROADS, CREDIT_TRAFFIC = "Streets © OpenStreetMap contributors", "Traffic © TomTom"

# Each view: the web-map zoom of its block of 512-pixel tiles, how many tiles across and down,
# which roads to draw (least rank), and how wide each rank is drawn.
BLOCKS = {
    "region": {"zoom": 9, "across": 4, "down": 3, "least": 3, "widths": ((3, 9),)},
    "city": {"zoom": 12, "across": 8, "down": 5, "least": 2, "widths": ((2, 6), (3, 10))},
}
VIEWS = ("region", "city", "closer")
LISTED = 5  # how many closures the panel names, nearest first


class TrafficError(Exception):
    """Why there is no traffic map, in words for the page."""


def log(message):
    print(f"traffic: {message}", flush=True)


def fetch(url, timeout=25, data=None):
    request = urllib.request.Request(url, data=data, headers={"User-Agent": "FrameDrive"})
    with urllib.request.urlopen(request, timeout=timeout) as reply:
        return reply.read()


def tile_of(lat, lon, zoom):
    n = 2 ** zoom
    return (lon + 180) / 360 * n, (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n


class Traffic:
    def __init__(self):
        self.lock = threading.Lock()
        self.bases = {}  # (view, size) -> (MercatorView, map without traffic, block name, crop)
        self.drawn = {}  # (view, size) -> (when, JPEG bytes)
        self.overlays = {}  # block -> (when, RGBA picture of the whole block)
        self.streets = {}
        self.tried = {}
        self.home = None
        self.problem = ""

    # --- where things are

    def _block(self, name):
        """(zoom, first tile x, first tile y, tiles across, tiles down) for a block centred on the place."""
        block = BLOCKS[name]
        x, y = tile_of(PLACE[0], PLACE[1], block["zoom"])
        return (block["zoom"], round(x - block["across"] / 2), round(y - block["down"] / 2),
                block["across"], block["down"])

    def _frame(self, view, size):
        """(block name, MercatorView of the finished picture, the crop of the block's overlay it shows)."""
        name = "region" if view == "region" else "city"
        zoom, x0, y0, across, down = self._block(name)
        # A block's picture is its tiles at 512 pixels each: as a web map, that is zoom + 1.
        full_w, full_h = across * 512, down * 512
        want_h = full_w * size[1] / size[0]
        if view == "closer":
            w, h = size
            cx, cy = full_w / 2, full_h / 2
            if self.home:
                hx, hy = tile_of(self.home[0], self.home[1], zoom)
                cx, cy = (hx - x0) * 512, (hy - y0) * 512
            left = min(max(cx - w / 2, 0), full_w - w)
            top = min(max(cy - h / 2, 0), full_h - h)
            crop, magnify = (left, top, left + w, top + h), 1.0
        else:
            top = (full_h - want_h) / 2
            crop, magnify = (0, top, full_w, top + want_h), size[0] / full_w
        frame = transit.MercatorView(zoom + 1, x0 * 512 + crop[0], y0 * 512 + crop[1], size, magnify)
        return name, frame, tuple(int(v) for v in crop)

    # --- the map underneath

    def _roads(self, view, frame):
        least = 1 if view == "closer" else BLOCKS[view]["least"]
        south, west, north, east = frame.bounds()
        grain = 20 if view != "region" else 2  # round the box out, to a twentieth or half a degree
        box = [math.floor(south * grain) / grain, math.floor(west * grain) / grain,
               math.ceil(north * grain) / grain, math.ceil(east * grain) / grain]
        if view in self.streets:
            return self.streets[view]
        kept = DATA / f"streets-{view}.json"
        try:
            saved = json.loads(kept.read_text())
            if transit.covers(saved.get("box"), box) and saved.get("least") == least:
                self.streets[view] = saved["streets"]
                return saved["streets"]
        except (OSError, ValueError, KeyError):
            pass
        if STREETS_URL.lower() == "off" or time.monotonic() - self.tried.get(view, -9999) < 900:
            return None
        self.tried[view] = time.monotonic()

        def ask():
            try:
                with _asking:
                    query = urllib.parse.urlencode({"data": transit.street_query(*box, least=least)}).encode()
                    streets = transit.read_streets(fetch(STREETS_URL, timeout=170, data=query))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                log(f"streets for the {view} view not fetched ({exc}); trying again later")
                self.tried[view] = time.monotonic() - 780  # in two minutes, not fifteen
                return
            tmp = kept.with_suffix(".tmp")
            tmp.write_text(json.dumps({"box": box, "least": least, "streets": streets}))
            os.replace(tmp, kept)
            log(f"streets for the {view} view fetched ({len(streets)} roads)")
            with self.lock:
                self.streets[view] = streets
                for kept_map in (self.bases, self.drawn):
                    for key in [key for key in kept_map if key[0] == view]:
                        del kept_map[key]

        threading.Thread(target=ask, daemon=True, name=f"streets-{view}").start()
        return None

    def _home(self):
        """The middle of the bus stops, if the bus map has worked them out; else the place."""
        if self.home is None and STOPS:
            try:
                network = json.loads((DATA.parent / "buses" / "network.json").read_text())
                stops = [network["stops"][s] for s in network["my_stops"]]
                self.home = (sum(s[1] for s in stops) / len(stops), sum(s[2] for s in stops) / len(stops))
            except (OSError, ValueError, KeyError, ZeroDivisionError):
                pass
        return self.home

    def _lakes(self):
        """Outlines of the big lakes, for the widest map (Natural Earth, public domain; kept by the radar)."""
        kept = DATA.parent / "radar" / "ne_10m_lakes.geojson"
        try:
            if not kept.exists():
                kept.parent.mkdir(parents=True, exist_ok=True)
                tmp = kept.with_suffix(".tmp")
                tmp.write_bytes(fetch("https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/"
                                      "geojson/ne_10m_lakes.geojson", timeout=120))
                os.replace(tmp, kept)
            outlines = []
            for feature in json.loads(kept.read_text())["features"]:
                geometry = feature["geometry"]
                parts = {"Polygon": [geometry["coordinates"]], "MultiPolygon": geometry["coordinates"]}.get(
                    geometry["type"], [])
                for part in parts:
                    ring = part[0]
                    if any(abs(lat - PLACE[0]) < 4 and abs(lon - PLACE[1]) < 6 for lon, lat, *_ in ring):
                        outlines.append([(lat, lon) for lon, lat, *_ in ring])
            return outlines
        except (OSError, ValueError, KeyError) as exc:
            log(f"lake outlines not available ({exc})")
            return ()

    def _base(self, view, size):
        if (view, size) in self.bases:
            return self.bases[(view, size)]
        self._home()
        name, frame, crop = self._frame(view, size)
        streets = self._roads(view, frame)
        transit.use_theme("dark")
        widths = ((1, 3), (2, 7), (3, 11)) if view == "closer" else BLOCKS[view]["widths"]
        credit = "  ·  ".join(part for part in (closures.CREDIT if closures.ENABLED else "", CREDIT_TRAFFIC if KEY else "",
                                                CREDIT_ROADS if streets else "") if part)
        mark = (PLACE[0], PLACE[1], NAME) if view == "region" else None  # on the widest map, say where the city is
        base = transit.plain_map(frame, streets, credit, widths, mark, self._lakes() if view == "region" else ())
        if streets:
            self.bases[(view, size)] = (frame, base, name, crop)
        return frame, base, name, crop

    # --- the traffic on top

    def _overlay(self, name):
        """The whole block's traffic as one see-through picture, fetched afresh when stale."""
        held = self.overlays.get(name)
        if held and time.monotonic() - held[0] < FRESH_FOR:
            return held[1]
        zoom, x0, y0, across, down = self._block(name)
        spots = [(i, j) for i in range(across) for j in range(down)]

        def one(spot):
            i, j = spot
            return spot, fetch(TILES.format(z=zoom, x=x0 + i, y=y0 + j, key=KEY), timeout=20)

        picture = Image.new("RGBA", (across * 512, down * 512), (0, 0, 0, 0))
        try:
            with ThreadPoolExecutor(max_workers=6) as pool:
                for (i, j), data in pool.map(one, spots):
                    picture.paste(Image.open(io.BytesIO(data)).convert("RGBA").resize((512, 512)), (i * 512, j * 512))
        except urllib.error.HTTPError as exc:
            self.problem = ("TomTom did not accept the key" if exc.code in (401, 403)
                            else f"TomTom answered with error {exc.code}")
            log(self.problem)
            return held[1] if held else None
        except (OSError, ValueError) as exc:
            self.problem = "Could not reach TomTom"
            log(f"{self.problem} ({exc})")
            return held[1] if held else None
        self.problem = ""
        self.overlays[name] = (time.monotonic(), picture)
        return picture

    # --- the closures on top

    def _closures(self, image, view, frame, listed):
        """Draw the road closures on a finished map: a pale line along each road closed or
        narrowed now, a mark at the middle of each one in view, and a panel naming the nearest
        few closed roads. Closures yet to begin get a grey mark and no line. The widest map
        shows only the roads closed now, with no panel: it has no room for more."""
        transit.use_theme("dark")
        ink, soft, paper = transit.INK, transit.SOFT, transit.PAPER
        u = frame.w / 3840
        now = time.time()
        home = self.home or PLACE

        def far(closure):
            lat, lon = closure["middle"]
            return math.hypot((lat - home[0]) * 110.57, (lon - home[1]) * 111.32 * math.cos(math.radians(home[0])))

        seen = []  # (closure, x, y, yet to begin): closed roads before narrowed ones, each nearest first
        for closure in sorted(listed, key=lambda c: (c["kind"] == "narrowed", far(c))):
            x, y = frame.xy(*closure["middle"])
            later = closures.coming(closure, now)
            if frame.inside(x, y) and (view != "region" or (closure["kind"] != "narrowed" and not later)):
                seen.append((closure, x, y, later))
        if not seen:
            return
        wide = {"region": 8, "city": 12, "closer": 16}[view] * u
        lines = {True: [], False: []}  # narrowed or not
        for closure, _, _, later in seen:
            if not later:
                lines[closure["kind"] == "narrowed"] += [[frame.xy(lat, lon) for lat, lon in path]
                                                        for path in closure["paths"]]
        if lines[True] or lines[False]:
            transit._ink_layer(image, frame, lines[True] + lines[False], wide + 10 * u, paper)
        for narrowed, width in ((False, wide), (True, wide * 0.4)):
            if lines[narrowed]:
                transit._ink_layer(image, frame, lines[narrowed], width, ink)

        shut = [entry for entry in seen if entry[0]["kind"] != "narrowed"]
        named = shut[:LISTED] if view != "region" else []
        draw = ImageDraw.Draw(image)

        def mark(x, y, r, closure, later, number=None):
            solid = closure["kind"] != "narrowed" and not later
            colour = soft if later else ink
            draw.ellipse((x - r, y - r, x + r, y + r), fill=colour if solid else paper,
                         outline=paper if solid else colour, width=max(2, int(5 * u)))
            if number:
                draw.text((x, y), str(number), font=transit.font(r * 1.15), fill=paper if solid else colour, anchor="mm")

        for number, (closure, x, y, later) in reversed(list(enumerate(seen, 1))):  # the nearest on top
            if number <= len(named):
                mark(x, y, (32 if view == "closer" else 28) * u, closure, later, number)
            else:
                mark(x, y, 13 * u, closure, later)
        if not named:
            return

        # The panel, in the bus map's manner
        pad, line = 56 * u, 124 * u
        title_font, small, row_font = transit.font(92 * u), transit.font(42 * u), transit.font(50 * u)
        more = " and ".join(part for part in (
            f"{len(shut) - len(named)} more closed" if len(shut) > len(named) else "",
            f"{len(seen) - len(shut)} with lanes reduced" if len(seen) > len(shut) else "") if part)
        width, height = 1560 * u, pad * 2 + 130 * u + line * len(named) + (56 * u if more else 0) - 24 * u
        # In the corner where it hides the fewest numbered marks, then the fewest plain ones.
        # (Never the bottom right, where the credit is.)
        edge, gap = 70 * u, 40 * u
        corners = ((edge, edge), (edge, frame.h - edge - height), (frame.w - edge - width, edge))

        def hidden(corner):
            under = [place < len(named) for place, (_, x, y, _) in enumerate(seen)
                     if corner[0] - gap < x < corner[0] + width + gap and corner[1] - gap < y < corner[1] + height + gap]
            return sum(under), len(under)

        x0, y0 = min(corners, key=hidden)
        panel = Image.new("RGB", (int(width), int(height)), paper)
        image.paste(Image.blend(image.crop((int(x0), int(y0), int(x0) + panel.width, int(y0) + panel.height)), panel, 0.93),
                    (int(x0), int(y0)))
        draw = ImageDraw.Draw(image)
        draw.rectangle((x0, y0, x0 + width, y0 + height), outline=ink, width=int(4 * u))
        y = y0 + pad
        draw.text((x0 + pad, y), "Road closures", font=title_font, fill=ink)
        draw.text((x0 + width - pad, y + 40 * u), "nearest first", font=small, fill=soft, anchor="ra")
        y += 130 * u
        left = x0 + pad + 100 * u
        room = x0 + width - pad - left

        def fit(text, face):
            if draw.textlength(text, font=face) <= room:
                return text
            while text and draw.textlength(text.rstrip(" ,") + "…", font=face) > room:
                text = text[:-1]
            return text.rstrip(" ,") + "…"

        for number, (closure, _, _, later) in enumerate(named, 1):
            mark(x0 + pad + 36 * u, y + 36 * u, 36 * u, closure, later, number)
            reason = closure["reason"] if closure["reason"].lower() not in ("", "other") else ""
            when = closures.when_words(closure, now) + (f"  ·  {reason}" if reason else "")
            draw.text((left, y + 10 * u), fit(closures.where_words(closure), row_font), font=row_font, fill=ink, anchor="lm")
            draw.text((left, y + 68 * u), fit(when, small), font=small, fill=soft, anchor="lm")
            y += line
        if more:
            draw.text((x0 + pad, y + 8 * u), f"and {more} on this map", font=small, fill=soft, anchor="lm")

    def picture(self, view, size=SIZE):
        """The traffic map for a view as JPEG bytes, at a size from transit.screen_size."""
        if not ENABLED:
            raise TrafficError("The traffic map needs the weather place to be set")
        if view not in VIEWS:
            view = "city"
        if transit.screen_size(*size) != size:
            size = SIZE
        with self.lock:
            drawn = self.drawn.get((view, size))
            if drawn and time.monotonic() - drawn[0] < FRESH_FOR:
                return drawn[1]
            DATA.mkdir(parents=True, exist_ok=True)
            frame, base, name, crop = self._base(view, size)
            image = base
            if KEY:
                overlay = self._overlay(name)
                if overlay is not None:
                    layer = overlay.crop(crop).resize(size, Image.LANCZOS)
                    # TomTom draws hairlines; fatten them so they read from across a room.
                    layer = layer.filter(ImageFilter.MaxFilter(3 if view == "closer" else 5))
                    image = base.copy()
                    image.paste(layer, (0, 0), layer)
            listed = closures.CLOSURES.current()
            if listed:
                if image is base:
                    image = base.copy()
                self._closures(image, view, frame, listed)
            data = transit.jpeg(image)
            if (view, size) in self.bases:  # a map still waiting for its streets is not worth keeping
                self.drawn[(view, size)] = (time.monotonic(), data)
            return data

    def state(self):
        return {"on": ENABLED, "key": bool(KEY), "problem": self.problem, "closures": closures.CLOSURES.state(),
                "waiting": [v for v in VIEWS if v not in self.streets and v in self.tried]}


_asking = threading.Lock()  # one question to the street server at a time: it turns away a crowd


TRAFFIC = Traffic()
