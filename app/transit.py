"""A picture of where the buses are: a printed-looking map of a transit
network around one point, with the live position of every bus on the routes
that call at the stops that matter, and the next arrivals at those stops.

Reads a GTFS zip (routes, shapes, stops, timetable) and GTFS-realtime feeds
(vehicle positions, trip updates). Draws with Pillow. Used by framedrive-live.
"""
import csv
import io
import json
import math
import os
import struct
import time
import zipfile

from PIL import Image, ImageDraw, ImageFont

THEMES = {
    # Dark is the default: large light areas glare on a TV in Art Mode.
    "dark": {
        "PAPER": (22, 24, 28), "INK": (236, 232, 222), "SOFT": (150, 147, 140), "FAINT": (60, 63, 70),
        "STREET": (62, 66, 75), "MAJOR": (112, 116, 128), "LABEL": (184, 180, 170),
        "ROUTE_INKS": ((92, 160, 220), (226, 112, 98), (118, 192, 132), (190, 146, 214)),
    },
    "light": {
        "PAPER": (239, 232, 214), "INK": (43, 42, 40), "SOFT": (120, 112, 98), "FAINT": (196, 187, 166),
        "STREET": (222, 214, 195), "MAJOR": (190, 181, 160), "LABEL": (128, 120, 104),
        "ROUTE_INKS": ((31, 78, 121), (166, 61, 47), (62, 110, 72), (120, 72, 130)),
    },
}


def use_theme(name):
    """Choose the colours every later drawing uses: "dark" or "light"."""
    globals().update(THEMES.get(name, THEMES["dark"]))


use_theme("dark")


def font(size):
    """Pillow's built-in typeface, so the picture looks the same on every machine."""
    return ImageFont.load_default(int(size))


# --- GTFS-realtime: just enough of the protobuf wire format -------------------

def fields(data):
    """Yield (field number, value) for one protobuf message."""
    i, n = 0, len(data)

    def varint():
        nonlocal i
        value = shift = 0
        while True:
            b = data[i]
            i += 1
            value |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                return value

    while i < n:
        key = varint()
        number, kind = key >> 3, key & 7
        if kind == 0:
            value = varint()
        elif kind == 1:
            value = data[i:i + 8]
            i += 8
        elif kind == 2:
            size = varint()
            value = data[i:i + size]
            i += size
        elif kind == 5:
            value = data[i:i + 4]
            i += 4
        else:
            raise ValueError(f"unsupported wire type {kind}")
        yield number, value


def _trip(data):
    out = {}
    for n, v in fields(data):
        if n == 1:
            out["trip"] = v.decode()
        elif n == 5:
            out["route"] = v.decode()
    return out


def read_vehicles(feed):
    """(when the feed was made, [{"trip", "route", "lat", "lon", "time", "id"}])."""
    stamp, out = 0, []
    for number, value in fields(feed):
        if number == 1:
            for n, v in fields(value):
                if n == 3:
                    stamp = v
        elif number == 2:
            for n, v in fields(value):
                if n != 4:
                    continue
                bus = {}
                for vn, vv in fields(v):
                    if vn == 1:
                        bus.update(_trip(vv))
                    elif vn == 2:
                        for pn, pv in fields(vv):
                            if pn == 1:
                                bus["lat"] = struct.unpack("<f", pv)[0]
                            elif pn == 2:
                                bus["lon"] = struct.unpack("<f", pv)[0]
                    elif vn == 5:
                        bus["time"] = vv
                    elif vn == 8:
                        for dn, dv in fields(vv):
                            if dn == 1:
                                bus["id"] = dv.decode()
                if "lat" in bus and "lon" in bus:
                    out.append(bus)
    return stamp, out


def read_arrivals(feed):
    """(when the feed was made, {trip id: {stop id: predicted time}})."""
    stamp, out = 0, {}
    for number, value in fields(feed):
        if number == 1:
            for n, v in fields(value):
                if n == 3:
                    stamp = v
        elif number == 2:
            for n, v in fields(value):
                if n != 3:
                    continue
                trip, stops = None, {}
                for un, uv in fields(v):
                    if un == 1:
                        trip = _trip(uv).get("trip")
                    elif un == 2:
                        stop, when = None, None
                        for sn, sv in fields(uv):
                            if sn == 4:
                                stop = sv.decode()
                            elif sn in (2, 3):  # arrival, departure
                                for en, ev in fields(sv):
                                    if en == 2 and (when is None or sn == 2):
                                        when = ev
                        if stop and when:
                            stops[stop] = when
                if trip:
                    out[trip] = stops
    return stamp, out


# --- The network: read once from the GTFS zip, kept as JSON --------------------

def load_network(zip_path, cache_path, my_stops):
    """Everything the picture needs from the timetable. `my_stops` = stop ids, in
    the order to list them; the routes that call there are the ones followed."""
    stat = os.stat(zip_path)
    key = [2, stat.st_size, int(stat.st_mtime), list(my_stops)]
    try:
        with open(cache_path) as f:
            cached = json.load(f)
        if cached.get("key") == key:
            return cached
    except (OSError, ValueError):
        pass
    z = zipfile.ZipFile(zip_path)

    def rows(name):
        return csv.DictReader(io.TextIOWrapper(z.open(name), "utf-8-sig"))

    routes = {r["route_id"]: {"name": r["route_short_name"], "long": r["route_long_name"]}
              for r in rows("routes.txt")}
    try:
        agency = next(rows("agency.txt")).get("agency_name", "")
    except (KeyError, StopIteration):
        agency = ""
    trips, shape_routes = {}, {}
    for t in rows("trips.txt"):
        trips[t["trip_id"]] = [t["route_id"], t["direction_id"], t["trip_headsign"], t["shape_id"]]
        shape_routes.setdefault(t["shape_id"], set()).add(t["route_id"])
    shapes = {}
    for s in rows("shapes.txt"):
        shapes.setdefault(s["shape_id"], []).append(
            (int(s["shape_pt_sequence"]), round(float(s["shape_pt_lat"]), 6), round(float(s["shape_pt_lon"]), 6)))
    shapes = {k: [[lat, lon] for _, lat, lon in sorted(v)] for k, v in shapes.items()}
    stops = {s["stop_id"]: [s["stop_name"], float(s["stop_lat"]), float(s["stop_lon"])] for s in rows("stops.txt")}
    route_stops = {}  # "route/direction" -> {stop id: how many trips call there}
    for st in rows("stop_times.txt"):
        trip = trips.get(st["trip_id"])
        if trip:
            calls = route_stops.setdefault(f"{trip[0]}/{trip[1]}", {})
            calls[st["stop_id"]] = calls.get(st["stop_id"], 0) + 1
    my_stops = [s for s in my_stops if s in stops]
    serving = {s: sorted(k for k, calls in route_stops.items() if calls.get(s, 0) >= 3) for s in my_stops}
    tracked = sorted({k.split("/")[0] for keys in serving.values() for k in keys})
    route_stops = {k: v for k, v in route_stops.items() if k.split("/")[0] in tracked}
    network = {
        "key": key, "agency": agency, "routes": routes, "tracked": tracked, "trips": trips, "shapes": shapes,
        "shape_routes": {k: sorted(v) for k, v in shape_routes.items()},
        "stops": {k: v for k, v in stops.items() if k in my_stops or any(k in calls for calls in route_stops.values())},
        "route_stops": route_stops, "my_stops": my_stops, "serving": serving,
    }
    tmp = cache_path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(network, f)
    os.replace(tmp, cache_path)
    return network


# --- Streets: from OpenStreetMap, through an Overpass server ----------------------

STREET_RANKS = {
    "motorway": 3, "trunk": 3, "primary": 3, "secondary": 2, "tertiary": 2,
    "motorway_link": 1, "trunk_link": 1, "primary_link": 1, "secondary_link": 1, "tertiary_link": 1,
    "unclassified": 1, "residential": 1, "living_street": 1,
}
SHORT = {"Avenue": "Ave", "Street": "St", "Road": "Rd", "Drive": "Dr", "Boulevard": "Blvd", "Crescent": "Cres",
         "Court": "Ct", "Place": "Pl", "Parkway": "Pkwy", "Highway": "Hwy", "Expressway": "Expy", "Trail": "Trl"}
COMPASS = {"North": "N", "South": "S", "East": "E", "West": "W"}


def street_query(south, west, north, east, least=1):
    """The Overpass request for the roads in a box: all of them, or with
    `least` 2 or 3 only the bigger ones."""
    kinds = "|".join(kind for kind, rank in STREET_RANKS.items() if rank >= least and (least == 1 or "_link" not in kind))
    return (f'[out:json][timeout:90];way["highway"~"^({kinds})$"]'
            f"({south:.2f},{west:.2f},{north:.2f},{east:.2f});out geom;")


def read_streets(reply):
    """[[rank 1-3, name, [[lat, lon], ...]], ...] from an Overpass reply."""
    out = []
    for way in json.loads(reply).get("elements", []):
        tags = way.get("tags", {})
        rank = STREET_RANKS.get(tags.get("highway"))
        points = [[round(p["lat"], 6), round(p["lon"], 6)] for p in way.get("geometry", [])]
        if rank and len(points) > 1:
            name = tags.get("name", "")
            if tags.get("highway") in ("motorway", "trunk") and tags.get("ref"):
                name = tags["ref"].split(";")[0].strip()  # "401", not the name nobody uses
            words = name.split()
            if len(words) > 1 and words[-1] in COMPASS:
                words[-1] = COMPASS[words[-1]]
            out.append([rank, " ".join(SHORT.get(w, w) for w in words), points])
    return out


# --- Drawing ---------------------------------------------------------------------

class View:
    """Where on the picture a place on the ground falls."""

    def __init__(self, lat, lon, width_km, size, shift=(0.0, 0.0)):
        self.lat, self.lon = lat, lon
        self.w, self.h = size
        self.scale = self.w / width_km  # pixels per km
        self.kx = math.cos(math.radians(lat)) * 111.32
        self.cx = self.w * (0.5 + shift[0])
        self.cy = self.h * (0.5 + shift[1])

    def xy(self, lat, lon):
        return (self.cx + (lon - self.lon) * self.kx * self.scale,
                self.cy - (lat - self.lat) * 110.57 * self.scale)

    def inside(self, x, y, margin=0):
        return -margin <= x <= self.w + margin and -margin <= y <= self.h + margin

    def bounds(self):
        """(south, west, north, east) of the ground the picture covers."""
        west = self.lon - self.cx / self.scale / self.kx
        east = self.lon + (self.w - self.cx) / self.scale / self.kx
        north = self.lat + self.cy / self.scale / 110.57
        south = self.lat - (self.h - self.cy) / self.scale / 110.57
        return south, west, north, east


class MercatorView:
    """The same, in the projection web maps use, so that map tiles from
    elsewhere land exactly on top. Defined by the zoom level and the web-map
    pixel at the picture's top left corner."""

    def __init__(self, zoom, left, top, size, magnify=1.0):
        self.zoom, self.left, self.top, self.magnify = zoom, left, top, magnify
        self.w, self.h = size
        self.cx, self.cy = self.w / 2, self.h / 2
        self.lat, self.lon = self.where(self.cx, self.cy)
        self.scale = 256 * 2 ** zoom * magnify / (40075.017 * math.cos(math.radians(self.lat)))  # pixels per km

    def _world(self, lat, lon):
        n = 256 * 2 ** self.zoom
        lat = max(min(lat, 85.0), -85.0)
        return (lon + 180) / 360 * n, (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n

    def xy(self, lat, lon):
        x, y = self._world(lat, lon)
        return (x - self.left) * self.magnify, (y - self.top) * self.magnify

    def where(self, x, y):
        n = 256 * 2 ** self.zoom
        wx, wy = self.left + x / self.magnify, self.top + y / self.magnify
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * wy / n)))), wx / n * 360 - 180

    def inside(self, x, y, margin=0):
        return -margin <= x <= self.w + margin and -margin <= y <= self.h + margin

    def bounds(self):
        north, west = self.where(0, 0)
        south, east = self.where(self.w, self.h)
        return south, west, north, east


WATER = (13, 15, 19)  # lakes and sea, on the maps wide enough to have any


def plain_map(view, streets, credit="", widths=((1, 3), (2, 7), (3, 11)), mark=None, water=()):
    """A map of streets alone, in the look of the bus map: for the screens that
    draw something else on top. `mark` = (lat, lon, words) for a place to point
    out; `water` = outlines of lakes, each a list of (lat, lon)."""
    u = view.w / 3840
    image = Image.new("RGB", (view.w, view.h), PAPER)
    grain = Image.effect_noise((view.w // 2, view.h // 2), 9).resize((view.w, view.h), Image.BILINEAR)
    image = Image.blend(image, Image.merge("RGB", (grain, grain, grain)), 0.06)
    if water:
        lakes = ImageDraw.Draw(image)
        for outline in water:
            points = [view.xy(lat, lon) for lat, lon in outline]
            if len(points) > 2 and any(view.inside(x, y, 400) for x, y in points):
                lakes.polygon(points, fill=WATER)
    for rank, width in widths:
        lines = []
        for street_rank, _, points in streets or ():
            if street_rank == rank:
                line = [view.xy(lat, lon) for lat, lon in points]
                if any(view.inside(x, y, 100) for x, y in line):
                    lines.append(line)
        _ink_layer(image, view, lines, width * u, STREET if rank == 1 else MAJOR)
    if streets:
        _street_names(image, view, streets, (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    if mark:
        x, y = view.xy(mark[0], mark[1])
        r = 15 * u
        draw.ellipse((x - r, y - r, x + r, y + r), fill=INK, outline=PAPER, width=max(1, int(3 * u)))
        if mark[2]:
            draw.text((x + r + 12 * u, y), mark[2], font=font(44 * u), fill=INK, anchor="lm",
                      stroke_width=max(1, int(5 * u)), stroke_fill=PAPER)
    if credit:
        draw.text((view.w - 30 * u, view.h - 24 * u), credit, font=font(26 * u), fill=SOFT, anchor="rs")
    return image


def _ink_layer(image, view, lines, width, colour):
    """Draw smooth lines: on a mask at twice the size, shrunk, then inked through."""
    mask = Image.new("L", (view.w * 2, view.h * 2), 0)
    draw = ImageDraw.Draw(mask)
    for line in lines:
        pts = [(x * 2, y * 2) for x, y in line]
        if len(pts) > 1:
            draw.line(pts, fill=255, width=int(width * 2), joint="curve")
    mask = mask.resize((view.w, view.h), Image.BOX)
    image.paste(colour, (0, 0), mask)


def _street_names(image, view, streets, keep_clear):
    """Write each main road's name along it, here and there."""
    u = view.w / 3840
    face = font(38 * u)
    draw = ImageDraw.Draw(image)
    step, apart, same_apart = 90 * u, 300 * u, 1500 * u
    placed = []  # (x, y, name)
    by_name = {}
    for rank, name, points in streets:
        if rank >= 2 and name:
            by_name.setdefault(name, []).append(points)
    for name in sorted(by_name, key=lambda n: -sum(len(p) for p in by_name[n])):
        width = draw.textlength(name, font=face)
        for points in by_name[name]:
            line = [view.xy(lat, lon) for lat, lon in points]
            walked = 0.0
            for (x1, y1), (x2, y2) in zip(line, line[1:]):
                length = math.hypot(x2 - x1, y2 - y1)
                walked += length
                if walked < step or length < 1:
                    continue
                walked = 0.0
                # beside the road, on its upper side, so the name does not sit on a bus route's colour
                nx, ny = (y2 - y1) / length, -(x2 - x1) / length
                if ny > 0:
                    nx, ny = -nx, -ny
                x, y = (x1 + x2) / 2 + nx * 34 * u, (y1 + y2) / 2 + ny * 34 * u
                if not (width <= x <= view.w - width and 60 * u <= y <= view.h - 60 * u):
                    continue
                if keep_clear[0] - width / 2 <= x <= keep_clear[2] + width / 2 and keep_clear[1] <= y <= keep_clear[3]:
                    continue
                if any(math.hypot(x - px, y - py) < (same_apart if other == name else apart)
                       for px, py, other in placed):
                    continue
                angle = -math.degrees(math.atan2(y2 - y1, x2 - x1))
                if angle > 90:
                    angle -= 180
                elif angle <= -90:
                    angle += 180
                pad = int(8 * u)
                label = Image.new("RGBA", (int(width) + 2 * pad, int(58 * u)), (0, 0, 0, 0))
                ImageDraw.Draw(label).text((label.width / 2, label.height / 2), name, font=face, fill=LABEL + (255,),
                                           anchor="mm", stroke_width=max(1, int(5 * u)), stroke_fill=PAPER + (255,))
                label = label.rotate(angle, expand=True, resample=Image.BICUBIC)
                image.paste(label, (int(x - label.width / 2), int(y - label.height / 2)), label)
                placed.append((x, y, name))


MAP_VERSION = 2  # raise when the map is drawn differently, so kept copies are redrawn


def _side_by_side(network, view):
    """The followed routes as lines on the picture, {route: [line, ...]}, with
    routes that share a street moved apart so each one shows, as on a transit
    map. Routes count as sharing where they run within about 30 m of each other
    in the same direction (or its opposite)."""
    u = view.w / 3840
    tracked = sorted(network["tracked"], key=lambda r: _route_order(network, r))
    cell = max(6.0, 0.03 * view.scale)  # pixels for 30 m
    spacing = 15 * u
    shape_direction = {trip[3]: trip[1] for trip in network["trips"].values()}
    dense = []  # (the routes on this path, [(x, y, tx, ty), ...]) with a point at least every `cell`
    here = {}  # grid cell -> {route: (tx, ty, is direction 0)}
    for shape_id, points in network["shapes"].items():
        routes = [r for r in network["shape_routes"].get(shape_id, ()) if r in tracked]
        if not routes:
            continue
        line = [view.xy(lat, lon) for lat, lon in points]
        if not any(view.inside(x, y, 200) for x, y in line):
            continue
        path = []
        for (x1, y1), (x2, y2) in zip(line, line[1:]):
            length = math.hypot(x2 - x1, y2 - y1)
            if length < 0.01:
                continue
            tx, ty = (x2 - x1) / length, (y2 - y1) / length
            pieces = max(1, int(length / cell) + 1)
            for i in range(pieces):
                path.append((x1 + (x2 - x1) * i / pieces, y1 + (y2 - y1) * i / pieces, tx, ty))
        if not path:
            continue
        path.append((line[-1][0], line[-1][1], path[-1][2], path[-1][3]))
        forward = shape_direction.get(shape_id) == "0"
        for x, y, tx, ty in path:
            spot = here.setdefault((int(x // cell), int(y // cell)), {})
            for route in routes:
                if route not in spot or (forward and not spot[route][2]):
                    spot[route] = (tx, ty, forward)
        dense.append((routes, path))
    lines = {route: [] for route in tracked}
    for routes, path in dense:
        moved = {route: [] for route in routes}
        for x, y, tx, ty in path:
            cx, cy = int(x // cell), int(y // cell)
            near = {}  # route -> its direction here, for routes running alongside
            for gx in (cx - 1, cx, cx + 1):
                for gy in (cy - 1, cy, cy + 1):
                    for route, (rx, ry, forward) in here.get((gx, gy), {}).items():
                        if abs(rx * tx + ry * ty) > 0.8 and (route not in near or (forward and not near[route][2])):
                            near[route] = (rx, ry, forward)
            together = [r for r in tracked if r in near]
            for route in routes:
                if len(together) < 2 or route not in together:
                    moved[route].append((x, y))
                    continue
                lead_x, lead_y, _ = near[together[0]]  # everyone steps aside from the first route's direction
                k = (together.index(route) - (len(together) - 1) / 2) * spacing
                moved[route].append((x - lead_y * k, y + lead_x * k))
        for route in routes:
            lines[route].append(moved[route])
    return lines


def route_colours(network):
    names = sorted(network["tracked"], key=lambda r: _route_order(network, r))
    return {rid: ROUTE_INKS[i % len(ROUTE_INKS)] for i, rid in enumerate(names)}


def base_map(network, view, home_label="", streets=None, credit=""):
    """The part that never changes: paper, the streets (or, without them, the
    other bus routes), the routes followed, the stops, home."""
    u = view.w / 3840
    image = Image.new("RGB", (view.w, view.h), PAPER)
    grain = Image.effect_noise((view.w // 2, view.h // 2), 9).resize((view.w, view.h), Image.BILINEAR)
    image = Image.blend(image, Image.merge("RGB", (grain, grain, grain)), 0.06)
    colours = route_colours(network)
    tracked = set(network["tracked"])
    faint = []
    for shape_id, points in network["shapes"].items():
        if tracked & set(network["shape_routes"].get(shape_id, ())):
            continue
        line = [view.xy(lat, lon) for lat, lon in points]
        if any(view.inside(x, y, 200) for x, y in line):
            faint.append(line)
    bold = _side_by_side(network, view)
    if streets:
        for rank, width, colour in ((1, 3, STREET), (2, 7, MAJOR), (3, 11, MAJOR)):
            lines = []
            for street_rank, _, points in streets:
                if street_rank == rank:
                    line = [view.xy(lat, lon) for lat, lon in points]
                    if any(view.inside(x, y, 100) for x, y in line):
                        lines.append(line)
            _ink_layer(image, view, lines, width * u, colour)
    else:
        _ink_layer(image, view, faint, 5 * u, FAINT)
    for rid, lines in bold.items():
        _ink_layer(image, view, lines, 12 * u, colours[rid])
    if streets:
        _street_names(image, view, streets, (0, 0, 1680 * u, 1900 * u))
    draw = ImageDraw.Draw(image)
    if credit:
        draw.text((view.w - 30 * u, view.h - 24 * u), credit, font=font(26 * u), fill=SOFT, anchor="rs")
    seen = set()
    for calls in network["route_stops"].values():
        for stop_id in calls:
            if stop_id in seen or stop_id not in network["stops"]:
                continue
            seen.add(stop_id)
            _, lat, lon = network["stops"][stop_id]
            x, y = view.xy(lat, lon)
            r = 7 * u
            draw.ellipse((x - r, y - r, x + r, y + r), fill=PAPER, outline=INK, width=max(1, int(2 * u)))
    for stop_id in network["my_stops"]:
        _, lat, lon = network["stops"][stop_id]
        x, y = view.xy(lat, lon)
        r = 15 * u
        draw.ellipse((x - r, y - r, x + r, y + r), fill=INK, outline=PAPER, width=max(1, int(3 * u)))
    if home_label:
        x, y = view.xy(view.lat, view.lon)
        r = 26 * u
        draw.ellipse((x - r, y - r, x + r, y + r), outline=INK, width=int(6 * u))
        draw.ellipse((x - r / 3, y - r / 3, x + r / 3, y + r / 3), fill=INK)
        draw.text((x, y + r + 10 * u), home_label, font=font(44 * u), fill=INK, anchor="ma")
    return image


def _route_order(network, route):
    name = network["routes"][route]["name"]
    return (len(name), name)


def _heading(network, view, bus):
    """Unit vector of travel on the picture, from the trip's path. None if unknown."""
    trip = network["trips"].get(bus.get("trip"))
    points = network["shapes"].get(trip[3]) if trip else None
    if not points or len(points) < 2:
        return None
    bx, by = view.xy(bus["lat"], bus["lon"])
    line = [view.xy(lat, lon) for lat, lon in points]
    best = None
    for (x1, y1), (x2, y2) in zip(line, line[1:]):
        dx, dy = x2 - x1, y2 - y1
        length2 = dx * dx + dy * dy
        if not length2:
            continue
        t = max(0.0, min(1.0, ((bx - x1) * dx + (by - y1) * dy) / length2))
        d = math.hypot(bx - (x1 + t * dx), by - (y1 + t * dy))
        if best is None or d < best[0]:
            best = (d, dx, dy, math.sqrt(length2))
    if not best or best[0] > 0.15 * view.scale:  # further than 150 m off its path
        return None
    return best[1] / best[3], best[2] / best[3]


def _minutes(seconds):
    m = int(seconds // 60)
    return "now" if m <= 0 else f"{m} min"


def draw_frame(base, network, view, vehicles, arrivals, now, stale_after=180, note=""):
    """The base map with the buses and the next arrivals as of `now` (the time
    the bus feed was made). `note` replaces the clock, to say what is wrong."""
    u = view.w / 3840
    image = base.copy()
    draw = ImageDraw.Draw(image)
    colours = route_colours(network)
    tracked = set(network["tracked"])
    number_font, label_font = font(40 * u), font(40 * u)
    shown = 0
    for bus in sorted(vehicles, key=lambda b: b.get("route") in tracked):
        x, y = view.xy(bus["lat"], bus["lon"])
        if not view.inside(x, y):
            continue
        if now - bus.get("time", now) > stale_after:
            continue
        route = bus.get("route")
        if route not in tracked:
            r = 11 * u
            draw.ellipse((x - r, y - r, x + r, y + r), fill=SOFT)
            continue
        shown += 1
        colour = colours[route]
        r = 40 * u
        heading = _heading(network, view, bus)
        if heading:
            hx, hy = heading
            tip = (x + hx * r * 1.75, y + hy * r * 1.75)
            left = (x - hy * r * 0.8 + hx * r * 0.5, y + hx * r * 0.8 + hy * r * 0.5)
            right = (x + hy * r * 0.8 + hx * r * 0.5, y - hx * r * 0.8 + hy * r * 0.5)
            draw.polygon((tip, left, right), fill=colour)
        draw.ellipse((x - r, y - r, x + r, y + r), fill=colour, outline=PAPER, width=int(5 * u))
        draw.text((x, y), network["routes"][route]["name"], font=number_font, fill=PAPER, anchor="mm")
        trip = network["trips"].get(bus.get("trip"))
        if trip:
            text = "to " + trip[2]
            width = draw.textlength(text, font=label_font)
            tx = x + r + 18 * u if x + r + 30 * u + width < view.w else x - r - 18 * u - width
            box = (tx - 8 * u, y - 28 * u, tx + width + 8 * u, y + 28 * u)
            draw.rectangle(box, fill=PAPER)
            draw.text((tx, y), text, font=label_font, fill=INK, anchor="lm")

    # The panel: the next buses at my stops, stops of one name under one heading
    pad, line = 56 * u, 78 * u
    title_font, head_font, small = font(92 * u), font(56 * u), font(42 * u)
    row_font, time_font, badge_font = font(50 * u), font(52 * u), font(40 * u)
    usual = {}  # "route/direction" -> the usual destination
    for trip in network["trips"].values():
        counts = usual.setdefault(f"{trip[0]}/{trip[1]}", {})
        counts[trip[2]] = counts.get(trip[2], 0) + 1
    groups = {}
    for stop_id in network["my_stops"]:
        groups.setdefault(network["stops"][stop_id][0], []).append(stop_id)
    rows = []
    for name, stop_ids in groups.items():
        rows.append(("head", None, name))
        found = []
        for stop_id in stop_ids:
            for key in network["serving"][stop_id]:
                route, direction = key.split("/")
                times = sorted(calls[stop_id] for trip_id, calls in arrivals.items()
                               if stop_id in calls and calls[stop_id] >= now - 30
                               and network["trips"].get(trip_id, [None, None])[:2] == [route, direction])
                counts = usual.get(key, {})
                headsign = max(counts, key=counts.get) if counts else "?"
                found.append((_route_order(network, route), direction, route, headsign, times))
        for _, _, route, headsign, times in sorted(found):
            when = "  ·  ".join(_minutes(t - now) for t in times[:3]) or "none reported"
            rows.append(("row", route, f"to {headsign}", when))
    width = 1560 * u
    height = pad * 2 + 130 * u + sum(line * 1.3 if r[0] == "head" else line for r in rows) + 10 * u
    x0, y0 = 70 * u, 70 * u
    panel = Image.new("RGB", (int(width), int(height)), PAPER)
    image.paste(Image.blend(image.crop((int(x0), int(y0), int(x0) + panel.width, int(y0) + panel.height)), panel, 0.93),
                (int(x0), int(y0)))
    draw = ImageDraw.Draw(image)
    draw.rectangle((x0, y0, x0 + width, y0 + height), outline=INK, width=int(4 * u))
    y = y0 + pad
    draw.text((x0 + pad, y), "Buses", font=title_font, fill=INK)
    clock = time.strftime("%-I:%M %p", time.localtime(now)).lower()
    draw.text((x0 + width - pad, y + 40 * u), note or f"as of {clock}", font=small, fill=SOFT, anchor="ra")
    y += 130 * u
    for row in rows:
        if row[0] == "head":
            y += line * 0.3
            draw.text((x0 + pad, y), row[2], font=head_font, fill=INK)
            draw.line((x0 + pad, y + line * 0.92, x0 + width - pad, y + line * 0.92), fill=FAINT, width=int(3 * u))
            y += line
        else:
            badge = network["routes"][row[1]]["name"]
            draw.rectangle((x0 + pad, y + 4 * u, x0 + pad + 118 * u, y + 62 * u), fill=colours[row[1]])
            draw.text((x0 + pad + 59 * u, y + 33 * u), badge, font=badge_font, fill=PAPER, anchor="mm")
            draw.text((x0 + pad + 146 * u, y + 33 * u), row[2], font=row_font, fill=INK, anchor="lm")
            draw.text((x0 + width - pad, y + 33 * u), row[3], font=time_font, fill=INK, anchor="rm")
            y += line
    return image, shown


def draw_poster(base, view, lines):
    """The picture to choose on the TV to start the live one."""
    u = view.w / 3840
    image = base.copy()
    width, height = 1560 * u, (190 + 78 * len(lines)) * u + 112 * u
    x0, y0, pad = 70 * u, 70 * u, 56 * u
    panel = Image.new("RGB", (int(width), int(height)), PAPER)
    image.paste(Image.blend(image.crop((int(x0), int(y0), int(x0) + panel.width, int(y0) + panel.height)), panel, 0.93),
                (int(x0), int(y0)))
    draw = ImageDraw.Draw(image)
    draw.rectangle((x0, y0, x0 + width, y0 + height), outline=INK, width=int(4 * u))
    draw.text((x0 + pad, y0 + pad), "Buses", font=font(92 * u), fill=INK)
    y = y0 + pad + 150 * u
    for text in lines:
        draw.text((x0 + pad, y), text, font=font(50 * u), fill=INK)
        y += 78 * u
    return image


def screen_size(width, height, base=1920):
    """The picture size for a screen space of width x height: base pixels wide, as tall as that
    space's shape asks, between a wide strip (2.4 to 1) and the TV's own 16:9. None if not given."""
    try:
        width, height = float(width), float(height)
    except (TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    tall = min(max(base * height / width, base / 2.4), base * 9 / 16)
    return base, int(round(tall / 2)) * 2


def covers(outer, inner):
    """Whether a (south, west, north, east) box holds another: streets fetched once serve any map inside."""
    return (isinstance(outer, list) and len(outer) == 4 and outer[0] <= inner[0] and outer[1] <= inner[1]
            and outer[2] >= inner[2] and outer[3] >= inner[3])


def jpeg(image, quality=88):
    out = io.BytesIO()
    image.save(out, "JPEG", quality=quality)
    return out.getvalue()
