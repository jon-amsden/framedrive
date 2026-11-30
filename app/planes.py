"""The planes map: every aircraft in the sky around home, drawn on FrameDrive's
own map, with the ones coming this way listed nearest first.

Positions are the planes' own ADS-B broadcasts, gathered by volunteer
receivers and served free by adsb.lol (adsb.fi if that fails), or read from a
receiver of your own. Which airline, aircraft and route each one is comes from
adsbdb.com, looked up by the plane's code and callsign and kept.

Privacy: the feed is asked for a circle around the place rounded to a tenth
of a degree (about ten kilometres); the roads and airports under the map for
a box rounded out to half a degree. The lookups name only the plane.
"""

import json
import math
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw

import traffic
import transit

DATA = Path(os.environ.get("FRAMEDRIVE_DATA") or "/var/lib/framedrive") / "planes"
PLACE = [float(v) for v in re.split(
    r"[\s,]+", (os.environ.get("FRAMEDRIVE_WEATHER_PLACE") or "").strip()) if v]
HOME = [float(v) for v in re.split(r"[\s,]+", (os.environ.get("FRAMEDRIVE_BUS_HOME") or "").strip()) if v]
NAME = (os.environ.get("FRAMEDRIVE_WEATHER_NAME") or "").strip()
WIDTH_KM = float(os.environ.get("FRAMEDRIVE_PLANES_WIDTH_KM") or 90)
# Where the planes come from: empty for the free public feeds; a feed's address with {lat}, {lon}
# and {nm} (nautical miles) in it; the address of your own receiver's aircraft.json; or "off".
SETTING = (os.environ.get("FRAMEDRIVE_PLANES") or "").strip()
PUBLIC = ("https://api.adsb.lol/v2/point/{lat}/{lon}/{nm}",
          "https://opendata.adsb.fi/api/v2/lat/{lat}/lon/{lon}/dist/{nm}")
FEEDS = () if SETTING.lower() == "off" else (SETTING,) if SETTING else PUBLIC
LOOKUP = "https://api.adsbdb.com/v0/"
STREETS_URL = (os.environ.get("FRAMEDRIVE_BUS_STREETS") or "https://overpass-api.de/api/interpreter").strip()

ENABLED = bool(FEEDS) and len(PLACE) >= 2
SIZE = (1920, 1080)
FRESH_FOR = 10  # seconds one drawn map is handed out before the feed is asked again
GONE_AFTER = 60  # seconds without a position before a plane is left off
TRAIL = 600  # seconds of each plane's own positions drawn behind it
LISTED = 7
TOWARDS = 45  # degrees either side of straight at home that count as coming this way
LOOKUPS_EACH_TIME = 6
CREDIT = "Planes: ADS-B via adsb.lol  ·  Routes: adsbdb.com"


class PlaneError(Exception):
    """Why there is no planes map, in words for the page."""


def log(message):
    print(f"planes: {message}", flush=True)


def fetch(url, timeout=20, data=None):
    request = urllib.request.Request(url, data=data, headers={"User-Agent": "FrameDrive"})
    with urllib.request.urlopen(request, timeout=timeout) as reply:
        return reply.read()


def km_between(a, b):
    """Great-circle distance in km between two (lat, lon)."""
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12742 * math.asin(min(1.0, math.sqrt(h)))


def bearing(a, b):
    """Degrees clockwise from north, from a to b."""
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    y = math.sin(lo2 - lo1) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1)
    return math.degrees(math.atan2(y, x)) % 360


def plain(text):
    """Without accents: the map's typeface has none ("Montreal", not "Montr?al")."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def clock(when):
    return time.strftime("%-I:%M %p", time.localtime(when)).lower()


# A plane seen from above, nose up, one unit from the middle to the nose.
SHAPE = ((0, -1), (0.13, -0.78), (0.13, -0.28), (0.95, 0.12), (0.95, 0.3), (0.13, 0.12), (0.1, 0.6),
         (0.38, 0.78), (0.38, 0.92), (0, 0.84))
SHAPE = SHAPE + tuple((-x, y) for x, y in reversed(SHAPE[1:-1]))


def plane_shape(x, y, r, track):
    turn = math.radians(track or 0)
    c, s = math.cos(turn), math.sin(turn)
    return [(x + (px * c - py * s) * r, y + (px * s + py * c) * r) for px, py in SHAPE]


class Planes:
    def __init__(self):
        self.lock = threading.Lock()
        self.home = tuple(HOME[:2]) if len(HOME) >= 2 else None
        self.ground = None  # roads, runways and airports under the map
        self.tried = 0
        self.bases = {}  # size -> (view, the map without planes)
        self.drawn = {}  # size -> (when, JPEG bytes)
        self.trails = {}  # plane code -> [(time, lat, lon), ...]
        self.known = {}  # "code/callsign" -> what adsbdb says, or None if nothing
        self.asking = set()
        self.fresh_at = 0
        self.problem = ""
        self.water = None
        self._load_known()

    # --- where home is

    def _home(self):
        """FRAMEDRIVE_BUS_HOME, else the middle of the bus stops, else the weather place."""
        if self.home is None:
            traffic.TRAFFIC._home()
            self.home = traffic.TRAFFIC.home or (PLACE[0], PLACE[1])
        return self.home

    # --- the map underneath

    def _water(self):
        if self.water is None:
            self.water = traffic.TRAFFIC.lakes()
        return self.water

    def _ground(self, view):
        """Main roads, runways and named airports, asked for once and kept."""
        if self.ground is not None:
            return self.ground
        south, west, north, east = view.bounds()
        box = [math.floor(south * 2) / 2, math.floor(west * 2) / 2, math.ceil(north * 2) / 2, math.ceil(east * 2) / 2]
        kept = DATA / "ground.json"
        try:
            saved = json.loads(kept.read_text())
            if transit.covers(saved.get("box"), box):
                self.ground = saved
                return saved
        except (OSError, ValueError, KeyError):
            pass
        if STREETS_URL.lower() == "off" or (self.tried and time.monotonic() - self.tried < 900):
            return None
        self.tried = time.monotonic()
        area = "({:.2f},{:.2f},{:.2f},{:.2f})".format(*box)
        query = (f'[out:json][timeout:120];(way["highway"~"^(motorway|trunk|primary)$"]{area};'
                 f'way["aeroway"="runway"]{area};);out geom;'
                 f'nwr["aeroway"="aerodrome"]["iata"]{area};out center;')

        def ask():
            try:
                reply = fetch(STREETS_URL, timeout=170, data=urllib.parse.urlencode({"data": query}).encode())
                elements = json.loads(reply).get("elements", [])
            except (OSError, ValueError) as exc:
                log(f"roads and airports not fetched ({exc}); trying again later")
                self.tried = time.monotonic() - 780  # in two minutes, not fifteen
                return
            runways = [[[p["lat"], p["lon"]] for p in e.get("geometry", [])] for e in elements
                       if e.get("tags", {}).get("aeroway") == "runway"]
            airports = []
            for e in elements:
                tags = e.get("tags", {})
                where = e.get("center") or ({"lat": e["lat"], "lon": e["lon"]} if "lat" in e else None)
                if tags.get("aeroway") == "aerodrome" and where:
                    airports.append([where["lat"], where["lon"], tags["iata"]])
            ground = {"box": box, "streets": transit.read_streets(reply), "runways": runways, "airports": airports}
            DATA.mkdir(parents=True, exist_ok=True)
            tmp = kept.with_suffix(".tmp")
            tmp.write_text(json.dumps(ground))
            os.replace(tmp, kept)
            log(f"roads and airports fetched ({len(ground['streets'])} roads, {len(airports)} airports)")
            with self.lock:
                self.ground, self.bases, self.drawn = ground, {}, {}

        threading.Thread(target=ask, daemon=True, name="planes-ground").start()
        return None

    def _base(self, size):
        if size in self.bases:
            return self.bases[size]
        home = self._home()
        view = transit.View(home[0], home[1], WIDTH_KM, size, shift=(0.14, 0.0))
        ground = self._ground(view)
        transit.use_theme("dark")
        u = view.w / 3840
        credit = CREDIT + ("  ·  Roads © OpenStreetMap contributors" if ground else "")
        image = transit.plain_map(view, ground and ground["streets"], credit, ((3, 7),), None, self._water())
        if ground:
            transit._ink_layer(image, view, [[view.xy(lat, lon) for lat, lon in way] for way in ground["runways"]],
                               16 * u, transit.LABEL)
            draw = ImageDraw.Draw(image)
            for lat, lon, code in ground["airports"]:
                x, y = view.xy(lat, lon)
                if view.inside(x, y, -40 * u):
                    draw.text((x, y + 70 * u), code, font=transit.font(46 * u), fill=transit.LABEL, anchor="ma",
                              stroke_width=max(1, int(5 * u)), stroke_fill=transit.PAPER)
        draw = ImageDraw.Draw(image)
        x, y = view.xy(*home)
        r = 26 * u
        draw.ellipse((x - r, y - r, x + r, y + r), outline=transit.INK, width=int(6 * u))
        draw.ellipse((x - r / 3, y - r / 3, x + r / 3, y + r / 3), fill=transit.INK)
        draw.text((x, y + r + 10 * u), "home" if len(HOME) >= 2 else NAME, font=transit.font(44 * u),
                  fill=transit.INK, anchor="ma", stroke_width=max(1, int(5 * u)), stroke_fill=transit.PAPER)
        if ground:
            self.bases[size] = (view, image)
        return view, image

    # --- the planes

    def _feed(self, view):
        """[(plane, ...)] from the first feed that answers, and the time of its data."""
        lat, lon = round(PLACE[0], 1), round(PLACE[1], 1)
        south, west, north, east = view.bounds()
        reach = max(km_between((lat, lon), corner) for corner in ((south, west), (north, east), (south, east), (north, west)))
        nm = min(250, math.ceil(reach / 1.852) + 5)
        problems = []
        for feed in FEEDS:
            try:
                reply = json.loads(fetch(feed.format(lat=lat, lon=lon, nm=nm), timeout=12))
            except (OSError, ValueError) as exc:
                problems.append(f"{urllib.parse.urlsplit(feed).hostname}: {exc}")
                continue
            planes = reply.get("ac") if "ac" in reply else reply.get("aircraft")
            if not isinstance(planes, list):
                problems.append(f"{urllib.parse.urlsplit(feed).hostname}: no aircraft list")
                continue
            now = reply.get("now") or time.time()
            self.problem = ""
            return planes, now / 1000 if now > 1e11 else now  # the public feeds count milliseconds
        self.problem = "Could not reach the plane feed"
        log("; ".join(problems))
        return None, 0

    def _flying(self, planes, now):
        home = self._home()
        out = []
        for p in planes:
            if not isinstance(p, dict) or "lat" not in p or "lon" not in p:
                continue
            if p.get("seen_pos", 0) > GONE_AFTER or p.get("alt_baro") == "ground":
                continue
            where = (p["lat"], p["lon"])
            far = km_between(home, where)
            track = p.get("track")
            towards = track is not None and far > 1.5 and abs((track - bearing(where, home) + 180) % 360 - 180) <= TOWARDS
            out.append({"code": p.get("hex", "").lower(), "callsign": (p.get("flight") or "").strip(),
                        "type": p.get("t") or "", "lat": p["lat"], "lon": p["lon"], "track": track,
                        "feet": p.get("alt_baro") if isinstance(p.get("alt_baro"), (int, float)) else None,
                        "rate": p.get("baro_rate", p.get("geom_rate")), "far": far, "towards": towards,
                        "when": now - p.get("seen_pos", 0)})
        return out

    def _remember(self, flying, now):
        for p in flying:
            trail = self.trails.setdefault(p["code"], [])
            if not trail or trail[-1][0] < p["when"]:
                trail.append((p["when"], p["lat"], p["lon"]))
        for code in list(self.trails):
            self.trails[code] = [spot for spot in self.trails[code] if now - spot[0] < TRAIL]
            if not self.trails[code]:
                del self.trails[code]

    # --- who each plane is

    def _load_known(self):
        try:
            self.known = json.loads((DATA / "known.json").read_text())
        except (OSError, ValueError):
            self.known = {}

    def _look_up(self, wanted):
        """Ask adsbdb about planes not yet known, in the background; kept for later maps."""
        wanted = [p for p in wanted if p["code"] and f"{p['code']}/{p['callsign']}" not in self.known
                  and f"{p['code']}/{p['callsign']}" not in self.asking][:LOOKUPS_EACH_TIME]
        if not wanted:
            return
        self.asking.update(f"{p['code']}/{p['callsign']}" for p in wanted)

        def ask():
            for p in wanted:
                key = f"{p['code']}/{p['callsign']}"
                found = {}
                try:
                    query = f"?callsign={urllib.parse.quote(p['callsign'])}" if p["callsign"] else ""
                    reply = json.loads(fetch(f"{LOOKUP}aircraft/{p['code']}{query}", timeout=10)).get("response")
                    if not isinstance(reply, dict) and p["callsign"]:  # the aircraft is unknown; its flight may not be
                        reply = json.loads(fetch(f"{LOOKUP}callsign/{urllib.parse.quote(p['callsign'])}",
                                                 timeout=10)).get("response")
                    if isinstance(reply, dict):
                        found = self._read_lookup(reply)
                except urllib.error.HTTPError as exc:
                    if exc.code != 404:
                        log(f"lookup {key}: {exc}")
                        self.asking.discard(key)
                        continue
                except (OSError, ValueError) as exc:
                    log(f"lookup {key}: {exc}")
                    self.asking.discard(key)
                    continue
                with self.lock:
                    self.known[key] = found
                    self.asking.discard(key)
                    self.drawn = {}
            with self.lock:
                if len(self.known) > 5000:
                    self.known = dict(list(self.known.items())[-3000:])
                text = json.dumps(self.known)
            tmp = DATA / "known.tmp"
            tmp.write_text(text)
            os.replace(tmp, DATA / "known.json")

        threading.Thread(target=ask, daemon=True, name="planes-lookup").start()

    @staticmethod
    def _read_lookup(reply):
        found = {}
        aircraft = reply.get("aircraft") or {}
        if aircraft.get("manufacturer") or aircraft.get("type"):
            found["aircraft"] = " ".join(part for part in (aircraft.get("manufacturer"), aircraft.get("type")) if part)
        if aircraft.get("registered_owner"):
            found["owner"] = plain(aircraft["registered_owner"])
        route = reply.get("flightroute") or {}
        ends = [route.get(end) or {} for end in ("origin", "destination")]
        if all(end.get("latitude") is not None for end in ends):
            found["route"] = [[end["latitude"], end["longitude"], plain(end.get("municipality") or end.get("name") or "?"),
                               end.get("iata_code") or end.get("icao_code") or ""] for end in ends]
        if (route.get("airline") or {}).get("name"):
            found["owner"] = plain(route["airline"]["name"])
        return found

    def _route(self, p, known):
        """The route on file for the flight, if the plane is where that route would take it.
        Callsigns get reused, and a route that does not pass anywhere near is not this flight's."""
        route = known.get("route")
        if not route:
            return None
        start, end = (route[0][0], route[0][1]), (route[1][0], route[1][1])
        here = (p["lat"], p["lon"])
        if km_between(start, here) + km_between(here, end) > 1.25 * km_between(start, end) + 150:
            return None
        return route

    # --- the picture

    def _draw(self, base, view, flying, stamp, note):
        u = view.w / 3840
        image = base.copy()
        ink, soft, paper = transit.INK, transit.SOFT, transit.PAPER
        shown = [p for p in flying if view.inside(*view.xy(p["lat"], p["lon"]), 60 * u)]
        for towards in (False, True):
            lines = []
            for p in shown:
                if p["towards"] == towards:
                    trail = self.trails.get(p["code"], [])
                    if len(trail) > 1:
                        lines.append([view.xy(lat, lon) for _, lat, lon in trail])
            transit._ink_layer(image, view, lines, 5 * u, transit.MAJOR if towards else transit.FAINT)
        draw = ImageDraw.Draw(image)
        name_font, small = transit.font(40 * u), transit.font(34 * u)
        under = self._panel(image, view, shown, stamp, note, measure=True)
        for p in sorted(shown, key=lambda p: (p["towards"], -p["far"])):  # the nearest coming this way on top
            x, y = view.xy(p["lat"], p["lon"])
            if x < under[2] + 70 * u and y < under[3] + 70 * u:
                continue  # behind the list, which names it
            colour = ink if p["towards"] else soft
            outline = plane_shape(x, y, 58 * u, p["track"])
            transit._ink_layer(image, view, [outline + outline[:1]], 10 * u, paper)  # a dark edge, to stand off the roads
            draw.polygon(outline, fill=colour)
            name = p["callsign"] or p["type"] or "?"
            height = f"{p['feet']:,} ft" if p["feet"] is not None else ""
            width = max(draw.textlength(name, font=name_font), draw.textlength(height, font=small))
            tx = x + 70 * u if x + 90 * u + width < view.w else x - 70 * u - width
            y = min(max(y, 60 * u), view.h - 110 * u)  # labels clear of the edge and the credit
            draw.rectangle((tx - 8 * u, y - 44 * u, tx + width + 8 * u, y + (40 if height else 8) * u), fill=paper)
            draw.text((tx, y - 22 * u), name, font=name_font, fill=colour, anchor="lm")
            if height:
                draw.text((tx, y + 18 * u), height, font=small, fill=soft, anchor="lm")
        self._panel(image, view, shown, stamp, note)
        return image

    def _panel(self, image, view, shown, stamp, note, measure=False):
        """Nearest first: the planes coming this way, then the rest, in the bus map's manner."""
        u = view.w / 3840
        ink, soft, paper, faint = transit.INK, transit.SOFT, transit.PAPER, transit.FAINT
        listed = sorted(shown, key=lambda p: (not p["towards"], p["far"]))[:LISTED]
        coming = [p for p in listed if p["towards"]]
        rest = listed[len(coming):]
        pad, line = 56 * u, 124 * u
        title_font, head_font, small = transit.font(92 * u), transit.font(56 * u), transit.font(42 * u)
        row_font = transit.font(50 * u)
        groups = [(head, rows) for head, rows in (("Coming this way", coming), ("Moving away", rest)) if rows]
        more = len(shown) - len(listed)
        width = 1560 * u
        height = (pad * 2 + 130 * u + sum(line * 1.3 + line * len(rows) for _, rows in groups)
                  + (line if not shown else 0) + (60 * u if more > 0 else 0))
        x0, y0 = 70 * u, 70 * u
        if measure:
            return x0, y0, x0 + width, y0 + height
        panel = Image.new("RGB", (int(width), int(height)), paper)
        image.paste(Image.blend(image.crop((int(x0), int(y0), int(x0) + panel.width, int(y0) + panel.height)), panel, 0.93),
                    (int(x0), int(y0)))
        draw = ImageDraw.Draw(image)
        draw.rectangle((x0, y0, x0 + width, y0 + height), outline=ink, width=int(4 * u))
        y = y0 + pad
        draw.text((x0 + pad, y), "Planes", font=title_font, fill=ink)
        draw.text((x0 + width - pad, y + 40 * u), note or f"as of {clock(stamp)}", font=small, fill=soft, anchor="ra")
        y += 130 * u
        if not shown:
            draw.text((x0 + pad, y + 40 * u), "None in the sky on this map just now", font=row_font, fill=soft, anchor="lm")
        left, right = x0 + pad + 100 * u, x0 + width - pad

        def fit(text, face, room):
            if draw.textlength(text, font=face) <= room:
                return text
            while text and draw.textlength(text.rstrip(" ,") + "…", font=face) > room:
                text = text[:-1]
            return text.rstrip(" ,") + "…"

        for head, rows in groups:
            y += line * 0.3
            draw.text((x0 + pad, y), head, font=head_font, fill=ink)
            draw.line((x0 + pad, y + line * 0.62, right, y + line * 0.62), fill=faint, width=int(3 * u))
            y += line
            for p in rows:
                colour = ink if p["towards"] else soft
                draw.polygon(plane_shape(x0 + pad + 36 * u, y + 36 * u, 40 * u, p["track"]), fill=colour)
                known = self.known.get(f"{p['code']}/{p['callsign']}") or {}
                route = self._route(p, known)
                far = f"{p['far']:.0f} km"
                draw.text((right, y + 10 * u), far, font=row_font, fill=ink, anchor="rm")
                room = right - left - draw.textlength(far, font=row_font) - 30 * u
                first = "  ".join(part for part in (
                    p["callsign"] or p["type"] or "Unnamed",
                    f"{route[0][2]} to {route[1][2]}" if route else "") if part)
                draw.text((left, y + 10 * u), fit(plain(first), row_font, room), font=row_font, fill=ink, anchor="lm")
                climb = ""
                if p["feet"] is not None:
                    climb = f"{p['feet']:,} ft"
                    if isinstance(p["rate"], (int, float)) and abs(p["rate"]) >= 300:
                        climb += ", descending" if p["rate"] < 0 else ", climbing"
                second = "  ·  ".join(part for part in (known.get("owner", ""), known.get("aircraft") or p["type"], climb)
                                      if part)
                draw.text((left, y + 68 * u), fit(plain(second), small, right - left), font=small, fill=soft, anchor="lm")
                y += line
        if more > 0:
            draw.text((x0 + pad, y + 20 * u), f"and {more} more on this map", font=small, fill=soft, anchor="lm")

    def picture(self, size=SIZE):
        """The planes map as it is now, as JPEG bytes, at a size from transit.screen_size."""
        if not ENABLED:
            raise PlaneError("The planes map needs the weather place to be set" if FEEDS
                             else "The planes map is turned off (FRAMEDRIVE_PLANES=off)")
        if transit.screen_size(*size) != size:
            size = SIZE
        with self.lock:
            drawn = self.drawn.get(size)
            if drawn and time.monotonic() - drawn[0] < FRESH_FOR:
                return drawn[1]
            DATA.mkdir(parents=True, exist_ok=True)
            view, base = self._base(size)
            planes, stamp = self._feed(view)
            now = time.time()
            if planes is not None:
                self.fresh_at = stamp
                flying = self._flying(planes, stamp)
                self._remember(flying, stamp)
                in_view = sorted((p for p in flying if view.inside(*view.xy(p["lat"], p["lon"]))),
                                 key=lambda p: (not p["towards"], p["far"]))
                self._look_up(in_view[:LISTED])
                image = self._draw(base, view, flying, stamp, "")
            else:
                note = f"no plane data since {clock(self.fresh_at)}" if self.fresh_at else "no plane data"
                image = self._draw(base, view, [], now, note)
            data = transit.jpeg(image)
            self.drawn[size] = (time.monotonic(), data)
            return data

    def state(self):
        return {"on": ENABLED, "problem": self.problem, "waiting": self.ground is None and bool(self.tried)}


PLANES = Planes()
