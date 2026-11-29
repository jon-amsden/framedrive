"""The bus map: where the buses on your routes are, and when the next ones
reach your stops. Fetches a transit agency's timetable (GTFS) and live feeds
(GTFS-realtime), keeps what it needs in the data folder, and hands the web
page a freshly drawn picture.

Off until FRAMEDRIVE_BUS_STOPS and the agency's three addresses are set.
"""

import json
import math
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import transit

DATA = Path(os.environ.get("FRAMEDRIVE_DATA") or "/var/lib/framedrive") / "buses"
STOPS = [s for s in re.split(r"[\s,]+", os.environ.get("FRAMEDRIVE_BUS_STOPS") or "") if s]
HOME = [float(v) for v in re.split(r"[\s,]+", (os.environ.get("FRAMEDRIVE_BUS_HOME") or "").strip()) if v]
WIDTH_KM = float(os.environ.get("FRAMEDRIVE_BUS_WIDTH_KM") or 8)
THEME = (os.environ.get("FRAMEDRIVE_BUS_THEME") or "dark").strip().lower()
# The transit agency's timetable (a GTFS zip) and live feeds (GTFS-realtime).
GTFS_URL = (os.environ.get("FRAMEDRIVE_BUS_GTFS") or "").strip()
VEHICLES_URL = (os.environ.get("FRAMEDRIVE_BUS_VEHICLES") or "").strip()
ARRIVALS_URL = (os.environ.get("FRAMEDRIVE_BUS_ARRIVALS") or "").strip()
# Where to ask for the streets (OpenStreetMap, through an Overpass server); "off" for a map without them.
STREETS_URL = (os.environ.get("FRAMEDRIVE_BUS_STREETS") or "https://overpass-api.de/api/interpreter").strip()

ENABLED = bool(STOPS and GTFS_URL and VEHICLES_URL and ARRIVALS_URL)
TIMETABLE_DAYS = 7  # fetch the timetable again when it is this old
FEED_QUIET = 180  # seconds without fresh bus data before the picture says so
FRESH_FOR = 15  # seconds one drawn picture is handed out before the feeds are asked again
SIZES = ((1920, 1080), (3840, 2160))


class BusError(Exception):
    """Why there is no bus map, in words for the page."""


def log(message):
    print(f"buses: {message}", flush=True)


def fetch(url, timeout=20, data=None):
    request = urllib.request.Request(url, data=data, headers={"User-Agent": "FrameDrive"})
    with urllib.request.urlopen(request, timeout=timeout) as reply:
        return reply.read()


def clock(when):
    return time.strftime("%-I:%M %p", time.localtime(when)).lower()


class Buses:
    def __init__(self):
        self.lock = threading.Lock()
        self.network = None
        self.place = None
        self.streets = None
        self.streets_tried = 0
        self.refetch = False
        self.bases = {}  # picture size -> (view, the map without buses)
        self.drawn = {}  # picture size -> (when, JPEG bytes)
        self.fresh_at = 0  # when bus data last arrived

    # --- the parts that rarely change

    def _timetable(self):
        zip_path = DATA / "gtfs.zip"
        age = time.time() - zip_path.stat().st_mtime if zip_path.exists() else None
        if age is None or age > TIMETABLE_DAYS * 86400 or (self.refetch and age > 86400):
            try:
                tmp = DATA / "gtfs.zip.tmp"
                tmp.write_bytes(fetch(GTFS_URL, timeout=120))
                os.replace(tmp, zip_path)
                self.network = None
                log("timetable fetched")
            except OSError as exc:
                if age is None:
                    raise BusError(f"Could not fetch the bus timetable ({exc})") from exc
                log(f"timetable not refreshed ({exc}); using the one from {age / 86400:.0f} days ago")
            self.refetch = False
        if self.network is None:
            self.network = transit.load_network(str(zip_path), str(DATA / "network.json"), STOPS)
            self.bases, self.place = {}, None
        if not self.network["my_stops"]:
            raise BusError("None of the stops in FRAMEDRIVE_BUS_STOPS are in the timetable")
        if self.place is None:
            stops = [self.network["stops"][s] for s in self.network["my_stops"]]
            self.place = tuple(HOME[:2]) if len(HOME) >= 2 else (
                sum(s[1] for s in stops) / len(stops), sum(s[2] for s in stops) / len(stops))

    def _streets(self, view):
        """The streets under the map, asked for once and kept. The box asked
        for is rounded out to a twentieth of a degree (about 5 km), so the
        request does not say where on the map home is. Asking can take a
        minute, so it happens in the background: the map is drawn without
        streets until they are here."""
        south, west, north, east = view.bounds()
        box = [math.floor(south * 20) / 20, math.floor(west * 20) / 20,
               math.ceil(north * 20) / 20, math.ceil(east * 20) / 20]
        kept = DATA / "streets.json"
        try:
            saved = json.loads(kept.read_text())
            if transit.covers(saved.get("box"), box):
                return saved["streets"]
        except (OSError, ValueError, KeyError):
            pass
        if STREETS_URL.lower() == "off" or (self.streets_tried and time.monotonic() - self.streets_tried < 3600):
            return None  # switched off, asking now, or asked within the last hour without luck
        self.streets_tried = time.monotonic()

        def ask():
            try:
                query = urllib.parse.urlencode({"data": transit.street_query(*box)}).encode()
                streets = transit.read_streets(fetch(STREETS_URL, timeout=150, data=query))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                log(f"streets not fetched ({exc}); the map is drawn without them for now")
                return
            tmp = kept.with_suffix(".tmp")
            tmp.write_text(json.dumps({"box": box, "streets": streets}))
            os.replace(tmp, kept)
            log(f"streets fetched ({len(streets)} roads)")
            with self.lock:
                self.streets, self.bases, self.drawn = streets, {}, {}

        threading.Thread(target=ask, daemon=True, name="streets").start()
        return None

    def _base(self, size):
        self._timetable()
        view = transit.View(self.place[0], self.place[1], WIDTH_KM, size, shift=(0.14, 0.0))
        if self.streets is None:
            self.streets = self._streets(view)
            if self.streets:
                self.bases = {}
        if size not in self.bases:
            key = json.dumps([transit.MAP_VERSION, self.network["key"], self.place, WIDTH_KM, size, THEME,
                              bool(self.streets)])
            transit.use_theme(THEME)
            base_file = DATA / f"base-{size[0]}x{size[1]}.png"
            key_file = base_file.with_suffix(".key")
            if base_file.exists() and key_file.exists() and key_file.read_text() == key:
                base = transit.Image.open(base_file).convert("RGB")
            else:
                credit = "  ·  ".join(part for part in (
                    f"Bus data: {self.network['agency']}" if self.network.get("agency") else "",
                    "Streets © OpenStreetMap contributors" if self.streets else "") if part)
                base = transit.base_map(self.network, view, "home" if len(HOME) >= 2 else "", self.streets, credit)
                base.save(base_file)
                key_file.write_text(key)
                log(f"map drawn at {size[0]}x{size[1]}")
            self.bases[size] = (view, base)
        return self.bases[size]

    # --- the picture

    def picture(self, size=SIZES[0]):
        """The map as it is now, as JPEG bytes. Raises BusError if there is none to show."""
        if not ENABLED:
            raise BusError("The bus map is not set up yet")
        if size not in SIZES and transit.screen_size(*size, base=size[0]) != size:
            size = SIZES[0]
        with self.lock:
            drawn = self.drawn.get(size)
            if drawn and time.monotonic() - drawn[0] < FRESH_FOR:
                return drawn[1]
            DATA.mkdir(parents=True, exist_ok=True)
            view, base = self._base(size)
            try:
                stamp, vehicles = transit.read_vehicles(fetch(VEHICLES_URL))
                _, arrivals = transit.read_arrivals(fetch(ARRIVALS_URL))
            except (OSError, ValueError, IndexError, transit.struct.error) as exc:
                log(f"feed: {exc}")
                stamp, vehicles, arrivals = 0, [], {}
            now = time.time()
            if stamp and now - stamp < FEED_QUIET:
                self.fresh_at = stamp
                unknown = sum(1 for bus in vehicles if bus.get("trip") not in self.network["trips"])
                if vehicles and unknown > len(vehicles) / 2:
                    self.refetch = True  # the timetable has changed under us
                image, _ = transit.draw_frame(base, self.network, view, vehicles, arrivals, stamp)
            else:
                # Say so, rather than leave old buses on the map.
                note = f"no bus data since {clock(self.fresh_at)}" if self.fresh_at else "no bus data"
                image, _ = transit.draw_frame(base, self.network, view, [], {}, now, note=note)
            data = transit.jpeg(image)
            self.drawn[size] = (time.monotonic(), data)
            return data


BUSES = Buses()
