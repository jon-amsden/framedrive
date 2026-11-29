"""Road closures, for the traffic map: which roads the city says are closed
or narrowed, now and soon.

The lists come from the layers named in FRAMEDRIVE_CLOSURES: the addresses of
ArcGIS layers a city or region publishes its closures on, separated by spaces.
Each is read by these field names: STREET_NAME, STREET_FROM, STREET_TO,
DATE_FROM, DATE_TO, STATUS, CLOSURE_TYPE, REASON.

Privacy: each layer is asked for its whole list, so the publisher learns
nothing about where you are.
"""

import json
import math
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

LAYERS = [u.rstrip("/") for u in re.split(r"[\s,]+", (os.environ.get("FRAMEDRIVE_CLOSURES") or "").strip())
          if u.lower().startswith(("https://", "http://"))]
CREDIT = (os.environ.get("FRAMEDRIVE_CLOSURES_CREDIT") or "").strip()
ENABLED = bool(LAYERS)
FRESH_FOR = 600  # seconds one answer is used before the layers are asked again
QUERY = {"where": "1=1", "outFields": "*", "outSR": "4326", "geometryPrecision": "5", "f": "json"}

# What a layer's STATUS means for someone driving. Anything else that is not "no closure" counts as closed.
KINDS = {"closed": "closed", "partially closed": "partly", "lane reduced": "narrowed",
         "lane reduction": "narrowed", "lanes reduced": "narrowed"}
NOT_ROADS = ("sidewalk", "boulevard", "trail", "path", "parking")
WORDS = {"closed": "Closed", "partly": "Partly closed", "narrowed": "Lanes reduced"}


def log(message):
    print(f"closures: {message}", flush=True)


def _text(value):
    """A field as plain words: no road numbers in brackets, no doubled spaces."""
    return re.sub(r"\s+", " ", re.sub(r"\(\d+\)", "", str(value or ""))).strip()


def _when(value):
    """(seconds since 1970, whether it is a date with no time of day) from a layer's date."""
    if not isinstance(value, (int, float)) or value <= 0:
        return None, False
    seconds = value / 1000
    return seconds, seconds % 86400 == 0  # midnight to the second, in UTC: a bare date


def day_of(seconds, bare):
    """The calendar day (year, day of year) a layer's date falls on, here."""
    t = time.gmtime(seconds) if bare else time.localtime(seconds)
    return t.tm_year, t.tm_yday


def day_words(seconds, bare):
    t = time.gmtime(seconds) if bare else time.localtime(seconds)
    return time.strftime("%b %-d", t)


def read_layer(reply):
    """The road closures in one layer's answer, as a list of dicts."""
    answer = json.loads(reply)
    if "error" in answer:
        raise ValueError(str(answer["error"].get("message") or answer["error"])[:120])
    found = []
    for feature in answer.get("features") or ():
        fields = {str(k).upper(): v for k, v in (feature.get("attributes") or {}).items()}
        status = _text(fields.get("STATUS")).lower()
        kind = _text(fields.get("CLOSURE_TYPE")).lower()
        if status == "no closure" or any(word in kind for word in NOT_ROADS):
            continue
        paths = [[(lat, lon) for lon, lat, *_ in path] for path in (feature.get("geometry") or {}).get("paths") or ()]
        paths = [p for p in paths if len(p) > 1]
        street = _text(fields.get("STREET_NAME"))
        if not paths or not street:
            continue
        starts, starts_bare = _when(fields.get("DATE_FROM"))
        ends, ends_bare = _when(fields.get("DATE_TO"))
        found.append({
            "street": street, "from": _text(fields.get("STREET_FROM")), "to": _text(fields.get("STREET_TO")),
            "kind": KINDS.get(status, "closed"), "reason": _text(fields.get("REASON")),
            "starts": starts, "starts_bare": starts_bare, "ends": ends, "ends_bare": ends_bare,
            "paths": paths, "middle": _middle(paths),
        })
    return found


def _middle(paths):
    """The point half way along the longest of a closure's lines."""
    def length(path):
        return sum(math.dist(a, b) for a, b in zip(path, path[1:]))

    path = max(paths, key=length)
    half, walked = length(path) / 2, 0.0
    for a, b in zip(path, path[1:]):
        step = math.dist(a, b)
        if step and walked + step >= half:
            f = (half - walked) / step
            return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f
        walked += step
    return path[0]


def where_words(closure):
    """"Woolwich St, Exmoor St to Bridle Trail"."""
    if closure["from"] and closure["to"]:
        return f"{closure['street']}, {closure['from']} to {closure['to']}"
    if closure["from"] or closure["to"]:
        return f"{closure['street']} at {closure['from'] or closure['to']}"
    return closure["street"]


def when_words(closure, now):
    """"Closed until Dec 31", or "Closed from Dec 2" for one that has not begun."""
    words = WORDS[closure["kind"]]
    if coming(closure, now):
        return f"{words} from {day_words(closure['starts'], closure['starts_bare'])}"
    if closure["ends"]:
        return f"{words} until {day_words(closure['ends'], closure['ends_bare'])}"
    return words


def coming(closure, now):
    """Whether a closure has yet to begin (it starts on a later day than today)."""
    return bool(closure["starts"]) and day_of(closure["starts"], closure["starts_bare"]) > day_of(now, False)


def over(closure, now):
    """Whether a closure's last day has passed, though its layer still lists it."""
    return bool(closure["ends"]) and day_of(closure["ends"], closure["ends_bare"]) < day_of(now, False)


class Closures:
    def __init__(self):
        self.lock = threading.Lock()
        self.held = None  # (when, list)
        self.problem = ""

    def _ask(self, layer):
        url = f"{layer}/query?{urllib.parse.urlencode(QUERY)}"
        request = urllib.request.Request(url, headers={"User-Agent": "FrameDrive"})
        with urllib.request.urlopen(request, timeout=15) as reply:
            return read_layer(reply.read())

    def current(self):
        """Every closure the layers list whose last day has not passed; [] when none or off."""
        if not ENABLED:
            return []
        with self.lock:
            if self.held and time.monotonic() - self.held[0] < FRESH_FOR:
                return self.held[1]

            def one(layer):
                try:
                    return self._ask(layer)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    log(f"{urllib.parse.urlsplit(layer).netloc} did not answer ({exc})")
                    return None

            with ThreadPoolExecutor(max_workers=4) as pool:
                answers = list(pool.map(one, LAYERS))
            failed = sum(1 for a in answers if a is None)
            if failed and self.held and failed == len(LAYERS):
                self.problem = "Could not reach the road closure lists"
                self.held = (time.monotonic() - FRESH_FOR + 120, self.held[1])  # keep the old list; ask again in two minutes
                return self.held[1]
            self.problem = ("Could not reach the road closure lists" if failed == len(LAYERS)
                            else "One of the road closure lists did not answer" if failed else "")
            now, seen, closures = time.time(), set(), []
            for closure in (c for answer in answers if answer for c in answer):
                key = (closure["street"].lower(), closure["from"].lower(), closure["to"].lower(), closure["ends"])
                if key in seen or over(closure, now):
                    continue
                seen.add(key)
                closures.append(closure)
            # When some lists failed, look again in two minutes instead of ten.
            self.held = (time.monotonic() - (FRESH_FOR - 120 if failed else 0), closures)
            return closures

    def state(self):
        held = self.held[1] if self.held else []
        now = time.time()
        return {"on": ENABLED, "problem": self.problem,
                "now": sum(1 for c in held if not coming(c, now)), "coming": sum(1 for c in held if coming(c, now))}


CLOSURES = Closures()
