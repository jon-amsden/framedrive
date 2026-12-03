"""Places: your favourite shops and cafés, and whether each is open right now.

The hours are the ones you enter, in plain words ("Mon-Fri 7am-5pm; Sat-Sun
8am-4pm"); the Pi works out open or closed from its own clock. Each place
also carries a link that opens a web search for it, where the search engine
shows what this cannot: how busy it is at the moment.

With a Google key (FRAMEDRIVE_GOOGLE_KEY) the hours come from Google's Places
service instead, once a day for each place, including holiday hours for the
week ahead, along with the address Google has for it. Typed hours are then the
fallback. Google bills per lookup beyond a free monthly allowance, so the
lookups are counted and stop short of it.
"""

import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import home

DATA = Path(os.environ.get("FRAMEDRIVE_DATA") or "/var/lib/framedrive")
FILE = DATA / "places.json"
# Words added to each place's name when searching for it, e.g. the name of your town.
NEAR = (os.environ.get("FRAMEDRIVE_PLACES_NEAR") or os.environ.get("FRAMEDRIVE_WEATHER_NAME") or "").strip()
SEARCH = (os.environ.get("FRAMEDRIVE_PLACES_SEARCH") or "https://www.google.com/search?q=").strip()
MAX_PLACES = 24

GOOGLE_KEY = (os.environ.get("FRAMEDRIVE_GOOGLE_KEY") or "").strip()
GOOGLE_FILE = DATA / "places-google.json"
GOOGLE_API = "https://places.googleapis.com/v1/places"
GOOGLE_EVERY = 24 * 3600  # seconds between looks at one place's hours
GOOGLE_KEEP = 3 * 86400  # seconds Google's hours are trusted without a fresh look
GOOGLE_MONTHLY = 900  # lookups of hours a month: Google's free allowance for them is 1,000
GOOGLE_SEARCHES = 300  # searches typed on the Places screen a month (Google bills them separately)
# Home, to search near it: the weather's place ("lat, lon"), rounded as the weather does
# before it is sent anywhere.
HOME = [round(float(v), 1) for v in re.split(r"[\s,]+", (os.environ.get("FRAMEDRIVE_WEATHER_PLACE") or "").strip()) if v][:2]
# Home on a place's map: the one chosen on the Settings screen (else FRAMEDRIVE_BUS_HOME),
# else the weather's place. Never sent anywhere.
MAP_HOME = home.get() or [float(v) for v in re.split(
    r"[\s,]+", (os.environ.get("FRAMEDRIVE_WEATHER_PLACE") or "").strip()) if v][:2]

DAYS = ("mo", "tu", "we", "th", "fr", "sa", "su")
DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
TOKEN = re.compile(
    r"(?P<all>24\s*/\s*7|every\s*day|daily)"
    r"|(?P<shut>closed|off)"
    r"|(?P<day>mon|tue|wed|thu|fri|sat|sun|mo|tu|we|th|fr|sa|su)[a-z]*"
    r"|(?P<time>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<half>am|pm|a\.m\.|p\.m\.)?"
    r"|(?P<dash>-|to\b|until\b|till\b)"
    r"|(?P<sep>[;\n])"
)
_lock = threading.Lock()
_round_lock = threading.Lock()  # one round of Google lookups at a time


class PlaceError(Exception):
    """Why a search or an addition was refused, in words for the page."""


def _minutes(hour, minute, half):
    if half == "pm" and hour < 12:
        hour += 12
    elif half == "am" and hour == 12:
        hour = 0
    return hour * 60 + minute


def parse_hours(text):
    """{weekday 0-6: [(opens, closes), ...]} in minutes from midnight, a close
    past midnight being more than 1440. None if nothing could be read."""
    text = (text or "").lower().replace("–", "-").replace("—", "-").replace("noon", "12pm").replace("midnight", "12am")
    week, days, times, span_from, pending, found = {}, [], [], None, None, False

    def close_rule():
        nonlocal days, times, pending, span_from
        if days and (times or pending == "shut"):
            for day in days:
                week[day] = list(times)
        days, times, pending, span_from = [], [], None, None

    after_dash = False
    for match in TOKEN.finditer(text):
        if match["all"]:
            if times or pending:
                close_rule()
            if "24" in match["all"]:
                close_rule()
                for day in range(7):
                    week[day] = [(0, 1440)]
                found = True
            else:
                days = list(range(7))
        elif match["day"]:
            if times or pending == "shut":
                close_rule()
            day = DAYS.index(match["day"][:2])
            if after_dash and days:
                first = days[-1]
                days += [(first + i) % 7 for i in range(1, (day - first) % 7 + 1)]
            else:
                days.append(day)
        elif match["shut"]:
            pending, times = "shut", []
            found = True
        elif match["time"]:
            hour, minute = int(match["time"]), int(match["minute"] or 0)
            half = (match["half"] or "").replace(".", "")
            if hour > 24 or minute > 59:
                after_dash = False
                continue
            if after_dash and span_from is not None:
                start_hour, start_minute, start_half = span_from
                if half and not start_half and hour <= 12 and start_hour <= 12:
                    # "5-11pm" is the evening; "7-5pm" and "11-2pm" start in the morning
                    start_half = half if start_hour < hour or (half == "am" and hour == 12) else "am"
                opens = _minutes(start_hour, start_minute, start_half)
                closes = _minutes(hour, minute, half)
                if closes <= opens and not half and not start_half and hour < 12:
                    closes += 720  # "7-5": five in the afternoon
                if closes <= opens:
                    closes += 1440  # past midnight
                if not days:
                    days = list(range(7))
                times.append((opens, closes))
                span_from, found = None, True
            else:
                span_from = (hour, minute, half)
        elif match["sep"]:
            close_rule()
        after_dash = bool(match["dash"])
    close_rule()
    return week if found and week else None


def clock(minutes):
    minutes %= 1440
    hour, minute = divmod(minutes, 60)
    return f"{hour % 12 or 12}{f':{minute:02d}' if minute else ''} {'am' if hour < 12 else 'pm'}"


def status(week, now=None):
    """(open?, a line saying until when or from when, today's hours in words)."""
    if week is None:
        return None, "Hours not entered", ""
    t = time.localtime(now)
    day, minute = t.tm_wday, t.tm_hour * 60 + t.tm_min
    today = " and ".join(f"{clock(a)} – {clock(b)}" for a, b in week.get(day, [])) or "Closed today"
    for start, end in week.get((day - 1) % 7, []):  # still open from last night
        if end > 1440 and minute < end - 1440:
            return True, f"Open · closes {clock(end)}", today
    for start, end in week.get(day, []):
        if start <= minute < end:
            return True, ("Open all day" if (start, end) == (0, 1440) else f"Open · closes {clock(end)}"), today
    for ahead in range(8):
        for start, end in sorted(week.get((day + ahead) % 7, [])):
            if ahead or start > minute:
                when = "" if ahead == 0 else "tomorrow " if ahead == 1 else f"{DAY_NAMES[(day + ahead) % 7]} "
                return False, f"Closed · opens {when}{clock(start)}", today
    return False, "Closed", today


def load():
    try:
        saved = json.loads(FILE.read_text())
        return [p for p in saved if isinstance(p, dict) and p.get("name")][:MAX_PLACES]
    except (OSError, ValueError):
        return []


def save(places):
    """Keep the list. Each entry: name, hours (words), optionally find (other
    search words, or a whole address to open) and checked (when the hours were last right)."""
    cleaned = []
    for place in places[:MAX_PLACES]:
        name = str(place.get("name") or "").strip()[:80]
        if not name:
            continue
        cleaned.append({"name": name, "hours": str(place.get("hours") or "").strip()[:300],
                        "find": str(place.get("find") or "").strip()[:300],
                        "checked": str(place.get("checked") or "").strip()[:40]})
    with _lock:
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cleaned, indent=1))
        os.replace(tmp, FILE)
    return cleaned


def search(query):
    """Places that match what was typed, near home: [{name, address}]. Without a
    Google key there is nothing to search, so the words themselves are the one answer."""
    query = " ".join(str(query or "").split())[:120]
    if not query:
        raise PlaceError("Type a place to search for")
    if not GOOGLE_KEY:
        return [{"name": query, "address": ""}]
    month = time.strftime("%Y-%m")
    if _google["month"] != month:
        _google["month"], _google["calls"], _google["searches"] = month, 0, 0
    if _google.get("searches", 0) >= GOOGLE_SEARCHES:
        raise PlaceError(f"This month's {GOOGLE_SEARCHES} searches are used. Type the place in on a phone or computer.")
    _google["searches"] = _google.get("searches", 0) + 1
    body = {"textQuery": query, "pageSize": 6}
    if len(HOME) == 2:
        body["locationBias"] = {"circle": {"center": {"latitude": HOME[0], "longitude": HOME[1]}, "radius": 30000.0}}
    elif NEAR:
        body["textQuery"] = f"{query} {NEAR}"
    try:
        found = _ask_google(f"{GOOGLE_API}:searchText", "places.displayName,places.formattedAddress", body)
    except urllib.error.HTTPError as exc:
        raise PlaceError(f"Google did not accept the search (error {exc.code})") from exc
    except (OSError, ValueError) as exc:
        raise PlaceError("Could not reach Google to search") from exc
    results = []
    for place in found.get("places") or []:
        name = ((place.get("displayName") or {}).get("text") or "").strip()
        if name:
            results.append({"name": name, "address": (place.get("formattedAddress") or "").strip()})
    return results


def add(name, address=""):
    """Add a place found by a search. Its hours come from Google if there is a
    key; otherwise they are typed in later on a phone or computer."""
    name = " ".join(str(name or "").split())[:80]
    address = " ".join(str(address or "").split())[:200]
    if not name:
        raise PlaceError("A place needs a name")
    current = load()
    if len(current) >= MAX_PLACES:
        raise PlaceError(f"There can be at most {MAX_PLACES} places")
    # The address goes into the search words, so the right branch is found.
    find = f"{name}, {address}" if address else ""
    if any(p["name"].lower() == name.lower() and (p.get("find") or "").lower() == find.lower() for p in current):
        raise PlaceError(f"{name} is already in your places")
    save(current + [{"name": name, "hours": "", "find": find, "checked": ""}])
    # Its hours now, so the page shows them straight away.
    if GOOGLE_KEY and _google["started"]:
        _google_pass()


def remove(name, find=""):
    """Take a place off the list (the one with this name and these search words)."""
    current = load()
    kept = [p for p in current if not (p["name"] == name and (p.get("find") or "") == (find or ""))]
    if len(kept) == len(current):
        raise PlaceError(f"{name} is not in your places")
    save(kept)


def refresh(name, find=""):
    """Ask Google again for one place's hours, now."""
    place = next((p for p in load() if p["name"] == name and (p.get("find") or "") == (find or "")), None)
    if place is None:
        raise PlaceError(f"{name} is not in your places")
    key = _google_key(place)
    if not GOOGLE_KEY or key.startswith(("http://", "https://")):
        raise PlaceError("These hours are the ones typed in: there is nothing to ask")
    if _google["calls"] >= GOOGLE_MONTHLY:
        raise PlaceError(f"This month's {GOOGLE_MONTHLY} free lookups are used")
    entry = _google["places"].setdefault(key, {})
    entry["at"] = 0
    if not entry.get("id"):
        entry["searched"] = 0
    _google_pass()
    if not entry.get("id"):
        raise PlaceError("Google could not find this place")


def link(place):
    find = place.get("find") or ""
    if find.startswith(("http://", "https://")):
        return find
    return SEARCH + urllib.parse.quote_plus(find or f"{place['name']} {NEAR}".strip())


# --- Hours from Google, when there is a key ------------------------------------

_google = {"month": "", "calls": 0, "searches": 0, "places": {}, "problem": "", "started": False}


def _ask_google(url, mask, body=None):
    request = urllib.request.Request(
        url, data=None if body is None else json.dumps(body).encode(),
        headers={"X-Goog-Api-Key": GOOGLE_KEY, "X-Goog-FieldMask": mask, "Content-Type": "application/json",
                 "User-Agent": "FrameDrive"})
    with urllib.request.urlopen(request, timeout=20) as reply:
        return json.load(reply)


def week_from_google(hours):
    """Google's opening hours as {weekday 0-6 (Monday first): [(opens, closes)]}.
    Google counts days from Sunday; a place that never closes has one period with no close."""
    if not isinstance(hours, dict):
        return None
    week = {day: [] for day in range(7)}
    for period in hours.get("periods") or []:
        opens, closes = period.get("open"), period.get("close")
        if not opens:
            continue
        if not closes:
            return {day: [(0, 1440)] for day in range(7)}
        start = opens.get("hour", 0) * 60 + opens.get("minute", 0)
        end = closes.get("hour", 0) * 60 + closes.get("minute", 0)
        end += 1440 * ((closes.get("day", 0) - opens.get("day", 0)) % 7)
        if end > start:
            week[(opens.get("day", 0) - 1) % 7].append((start, end))
    return week


def _google_key(place):
    return place.get("find") or f"{place['name']} {NEAR}".strip()


def _google_round():
    """Look up what is due: each place's id once (free), its hours once a day."""
    month = time.strftime("%Y-%m")
    if _google["month"] != month:
        _google["month"], _google["calls"], _google["searches"] = month, 0, 0
    for place in load():
        key = _google_key(place)
        if key.startswith(("http://", "https://")):
            continue
        entry = _google["places"].setdefault(key, {})
        now = time.time()
        if not entry.get("id") and now - entry.get("searched", 0) > GOOGLE_EVERY:
            entry["searched"] = now
            found = _ask_google(f"{GOOGLE_API}:searchText", "places.id", {"textQuery": key}).get("places") or []
            entry["id"] = found[0]["id"] if found else ""
        if entry.get("id") and now - entry.get("at", 0) > GOOGLE_EVERY:
            if _google["calls"] >= GOOGLE_MONTHLY:
                _google["problem"] = f"This month's {GOOGLE_MONTHLY} free lookups are used; using the hours already held"
                continue
            _google["calls"] += 1
            details = _ask_google(f"{GOOGLE_API}/{entry['id']}",
                                  "displayName,formattedAddress,location,nationalPhoneNumber,regularOpeningHours,currentOpeningHours")
            entry.update(at=now, address=details.get("formattedAddress", ""), phone=details.get("nationalPhoneNumber", ""),
                         location=[(details.get("location") or {}).get(k) for k in ("latitude", "longitude")],
                         name=(details.get("displayName") or {}).get("text", ""),
                         current=details.get("currentOpeningHours"), regular=details.get("regularOpeningHours"))
    _google["problem"] = _google["problem"] if _google["calls"] >= GOOGLE_MONTHLY else ""


def _google_pass():
    """One round of lookups, with what went wrong kept for the page, then saved."""
    with _round_lock:
        try:
            _google_round()
        except urllib.error.HTTPError as exc:
            try:
                why = json.load(exc)["error"]["message"]
            except (ValueError, KeyError, TypeError):
                why = str(exc)
            _google["problem"] = f"Google did not accept the request: {why}"
            print(f"places: {_google['problem']}", flush=True)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            _google["problem"] = f"Could not reach Google ({exc})"
            print(f"places: {_google['problem']}", flush=True)
        try:
            tmp = GOOGLE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps({k: _google.get(k, 0) for k in ("month", "calls", "searches", "places")}))
            os.replace(tmp, GOOGLE_FILE)
        except OSError:
            pass


def _google_watch():
    try:
        saved = json.loads(GOOGLE_FILE.read_text())
        _google.update({k: saved[k] for k in ("month", "calls", "searches", "places") if k in saved})
    except (OSError, ValueError):
        pass
    while True:
        _google_pass()
        time.sleep(600)


def start():
    """Begin fetching hours from Google in the background, if there is a key."""
    if GOOGLE_KEY and not _google["started"]:
        _google["started"] = True
        threading.Thread(target=_google_watch, daemon=True, name="places").start()


def google_state():
    """For the page: whether Google is in use, and what is wrong if anything."""
    return {"on": bool(GOOGLE_KEY), "problem": _google["problem"], "lookups": _google["calls"]}


def board(now=None):
    """What the page shows for each place."""
    rows = []
    for place in load():
        week = parse_hours(place.get("hours"))
        checked, where = place.get("checked", ""), ""
        held = _google["places"].get(_google_key(place)) if GOOGLE_KEY else None
        if held and held.get("at") and time.time() - held["at"] < GOOGLE_KEEP:
            from_google = week_from_google(held.get("current") or held.get("regular"))
            where = ", ".join(part.strip() for part in (held.get("address") or "").split(",")[:2])
            if from_google is not None:
                week = from_google
                checked = time.strftime("%b %-d", time.localtime(held["at"])) + " (Google)"
        is_open, line, today = status(week, now)
        if week is None and place.get("hours"):
            line = "Hours not understood"
        days = [[DAY_NAMES[d], " and ".join(f"{clock(a)} – {clock(b)}" for a, b in week.get(d, [])) or "Closed"]
                for d in range(7)] if week is not None else []
        rows.append({**place, "open": is_open, "line": line, "today": today, "link": link(place),
                     "checked": checked, "where": where, "week": days,
                     "address": (held or {}).get("address", "") if where else "",
                     "phone": (held or {}).get("phone", "") if where else "",
                     "has_map": bool(_location(held) and len(MAP_HOME) == 2),
                     # Changes when home or the place moves, so a browser never shows an old map.
                     "map_version": f"{MAP_HOME[0]:.5f},{MAP_HOME[1]:.5f},{_location(held)}" if len(MAP_HOME) == 2 else "",
                     "km": _km(_location(held)) if where else None,
                     "can_refresh": bool(GOOGLE_KEY) and not _google_key(place).startswith(("http://", "https://"))})
    return rows


# --- A little map: home and the place, in the look of the bus map ---------------

def _location(held):
    spot = (held or {}).get("location")
    return spot if isinstance(spot, list) and len(spot) == 2 and None not in spot else None


def _km(spot):
    """How far the place is from home in a straight line, in km (one decimal)."""
    if not spot or len(MAP_HOME) != 2:
        return None
    dy = (spot[0] - MAP_HOME[0]) * 110.57
    dx = (spot[1] - MAP_HOME[1]) * 111.32 * math.cos(math.radians(MAP_HOME[0]))
    return round(math.hypot(dx, dy), 1)


_maps = {}  # (place key, size) -> JPEG bytes; small, and a place does not move
_streets = {}  # which -> the box its saved streets cover


def _saved_streets(which):
    """(box, streets) the Traffic screen already fetched and kept: no new downloads for
    this. Loaded into the Traffic screen's own store, so the Pi holds one copy."""
    if which not in _streets:
        try:
            import traffic
            box = json.loads((DATA / "traffic" / f"streets-{which}.json").read_text())["box"]
            if traffic.TRAFFIC.streets.get(which) is None:
                saved = json.loads((DATA / "traffic" / f"streets-{which}.json").read_text())
                with traffic.TRAFFIC.lock:
                    traffic.TRAFFIC.streets.setdefault(which, saved["streets"])
            _streets[which] = box
        except (OSError, ValueError, KeyError, ImportError):
            return None
    import traffic
    return _streets[which], traffic.TRAFFIC.streets.get(which)


def draw_map(name, find="", size=(1280, 640)):
    """JPEG of home and the place, framed to show both, streets in the bus map's look."""
    place = next((p for p in load() if p["name"] == name and (p.get("find") or "") == (find or "")), None)
    if place is None:
        raise PlaceError(f"{name} is not in your places")
    spot = _location(_google["places"].get(_google_key(place)))
    if not spot or len(MAP_HOME) != 2:
        raise PlaceError("There is no map for this place: its position is not known")
    key = (_google_key(place), size)
    if key in _maps:
        return _maps[key]
    import transit
    from PIL import ImageDraw
    home = MAP_HOME
    middle = ((home[0] + spot[0]) / 2, (home[1] + spot[1]) / 2)
    kx = 111.32 * math.cos(math.radians(middle[0]))
    across = abs(home[1] - spot[1]) * kx
    down = abs(home[0] - spot[0]) * 110.57
    # Room around both marks, and never closer in than a couple of kilometres.
    width_km = max(across * 1.5, down * 1.6 * size[0] / size[1], 2.0)
    view = transit.View(middle[0], middle[1], width_km, size)
    south, west, north, east = view.bounds()
    streets = None
    for which in ("closer", "city", "region"):  # the most detailed that covers the whole map
        held = _saved_streets(which)
        if held and transit.covers(held[0], [south, west, north, east]):
            streets = held[1]
            break
    transit.use_theme("dark")
    widths = ((1, 3), (2, 7), (3, 11)) if width_km < 25 else ((2, 6), (3, 10))
    image = transit.plain_map(view, streets, "Streets © OpenStreetMap contributors" if streets else "", widths)
    draw = ImageDraw.Draw(image)
    u = view.w / 3840 * 2.2  # marks and words read at the size the box shows the map
    # Home, as the bus map marks it: a ring with a dot.
    x, y = view.xy(*home)
    r = 26 * u
    draw.ellipse((x - r, y - r, x + r, y + r), outline=transit.INK, width=max(2, int(6 * u)))
    draw.ellipse((x - r / 3, y - r / 3, x + r / 3, y + r / 3), fill=transit.INK)
    draw.text((x, y + r + 10 * u), "Home", font=transit.font(44 * u), fill=transit.INK, anchor="ma",
              stroke_width=max(1, int(5 * u)), stroke_fill=transit.PAPER)
    # The place: a filled mark in one of the route colours, with its name.
    colour = transit.ROUTE_INKS[1]
    x, y = view.xy(*spot)
    r = 22 * u
    draw.ellipse((x - r, y - r, x + r, y + r), fill=colour, outline=transit.PAPER, width=max(2, int(4 * u)))
    draw.text((x, y - r - 10 * u), place["name"], font=transit.font(44 * u), fill=transit.INK, anchor="md",
              stroke_width=max(1, int(5 * u)), stroke_fill=transit.PAPER)
    picture = transit.jpeg(image)
    if len(_maps) > 30:
        _maps.clear()
    _maps[key] = picture
    return picture
