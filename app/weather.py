"""The weather screen's forecast: now, the next hours, the next days, and any
official weather alert for the place.

Asks Open-Meteo (open-meteo.com, no account or key) for the place in
FRAMEDRIVE_WEATHER_PLACE. Only a rounded position is ever sent: one decimal of
latitude and longitude, about ten kilometres, which names a city and not a
street. Off until that setting is made.

Alerts come from Environment and Climate Change Canada's public service, asked
for a box several hundred kilometres across; which of them cover the place is
worked out here. Outside Canada there are simply none.
"""

import calendar
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

PLACE = [float(v) for v in re.split(r"[\s,]+", (os.environ.get("FRAMEDRIVE_WEATHER_PLACE") or "").strip()) if v]
NAME = (os.environ.get("FRAMEDRIVE_WEATHER_NAME") or "").strip()
URL = (os.environ.get("FRAMEDRIVE_WEATHER_URL") or "https://api.open-meteo.com/v1/forecast").strip()
ENABLED = len(PLACE) >= 2
ALERTS_URL = (os.environ.get("FRAMEDRIVE_ALERTS_URL")
              or "https://api.weather.gc.ca/collections/weather-alerts/items").strip()
ALERTS_EVERY = 5 * 60  # seconds between looks for alerts
FRESH_FOR = 15 * 60  # seconds a forecast is kept before asking again
RETRY_AFTER = 60  # seconds before asking again after a failure

# WMO weather codes, as Open-Meteo reports them: (words, picture)
CODES = {
    0: ("Clear", "clear"), 1: ("Mostly clear", "clear"), 2: ("Partly cloudy", "partly"), 3: ("Cloudy", "cloud"),
    45: ("Fog", "fog"), 48: ("Freezing fog", "fog"),
    51: ("Light drizzle", "drizzle"), 53: ("Drizzle", "drizzle"), 55: ("Heavy drizzle", "drizzle"),
    56: ("Freezing drizzle", "sleet"), 57: ("Freezing drizzle", "sleet"),
    61: ("Light rain", "rain"), 63: ("Rain", "rain"), 65: ("Heavy rain", "rain"),
    66: ("Freezing rain", "sleet"), 67: ("Freezing rain", "sleet"),
    71: ("Light snow", "snow"), 73: ("Snow", "snow"), 75: ("Heavy snow", "snow"), 77: ("Snow grains", "snow"),
    80: ("Light showers", "rain"), 81: ("Showers", "rain"), 82: ("Heavy showers", "rain"),
    85: ("Snow showers", "snow"), 86: ("Heavy snow showers", "snow"),
    95: ("Thunderstorm", "storm"), 96: ("Thunderstorm with hail", "storm"), 99: ("Thunderstorm with hail", "storm"),
}
COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


class WeatherError(Exception):
    """Why there is no forecast, in words for the page."""


def describe(code, is_day=1):
    words, picture = CODES.get(code, ("", "cloud"))
    if picture in ("clear", "partly") and not is_day:
        picture += "-night"
    return words, picture


def _shape(raw):
    """Open-Meteo's answer, cut down to what the page shows."""
    now, hourly, daily = raw["current"], raw["hourly"], raw["daily"]
    words, picture = describe(now.get("weather_code"), now.get("is_day", 1))
    hours = []
    for i, when in enumerate(hourly["time"][:24]):
        _, icon = describe(hourly["weather_code"][i], hourly["is_day"][i])
        hours.append({"time": when, "temp": hourly["temperature_2m"][i], "picture": icon,
                      "chance": hourly["precipitation_probability"][i], "cloud": hourly["cloud_cover"][i]})
    days = []
    for i, when in enumerate(daily["time"]):
        text, icon = describe(daily["weather_code"][i])
        days.append({"date": when, "words": text, "picture": icon,
                     "high": daily["temperature_2m_max"][i], "low": daily["temperature_2m_min"][i],
                     "chance": daily["precipitation_probability_max"][i],
                     "rain": daily["precipitation_sum"][i], "snow": daily["snowfall_sum"][i],
                     "sunrise": daily["sunrise"][i], "sunset": daily["sunset"][i]})
    return {
        "name": NAME, "time": now["time"], "words": words, "picture": picture,
        "temp": now["temperature_2m"], "feels": now["apparent_temperature"],
        "wind": now["wind_speed_10m"], "gusts": now["wind_gusts_10m"],
        "wind_from": COMPASS[int((now["wind_direction_10m"] + 22.5) // 45) % 8],
        "humidity": now["relative_humidity_2m"],
        "hours": hours, "days": days, "offset": raw.get("utc_offset_seconds", 0),
        "credit": "Weather data by Open-Meteo.com",
    }


_lock = threading.Lock()
_kept = {"at": 0.0, "tried": 0.0, "forecast": None}


def forecast():
    """The forecast as a dict for the page. Raises WeatherError if there is none."""
    if not ENABLED:
        raise WeatherError("The weather screen is not set up yet")
    with _lock:
        now = time.monotonic()
        if _kept["forecast"] and now - _kept["at"] < FRESH_FOR:
            return _kept["forecast"]
        if _kept["tried"] and now - _kept["tried"] < RETRY_AFTER:
            if _kept["forecast"]:
                return _kept["forecast"]
            raise WeatherError("The forecast service did not answer")
        _kept["tried"] = now
        query = urllib.parse.urlencode({
            "latitude": round(PLACE[0], 1), "longitude": round(PLACE[1], 1),  # a city, not a street
            "current": "temperature_2m,apparent_temperature,weather_code,is_day,wind_speed_10m,"
                       "wind_gusts_10m,wind_direction_10m,relative_humidity_2m",
            "hourly": "temperature_2m,precipitation_probability,weather_code,is_day,cloud_cover",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,"
                     "precipitation_sum,snowfall_sum,sunrise,sunset",
            "timezone": "auto", "forecast_days": 7, "forecast_hours": 24,
        })
        try:
            request = urllib.request.Request(f"{URL}?{query}", headers={"User-Agent": "FrameDrive"})
            with urllib.request.urlopen(request, timeout=20) as reply:
                shaped = _shape(json.load(reply))
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            print(f"weather: {exc}", flush=True)
            if _kept["forecast"]:
                return _kept["forecast"]  # carries its own time, which the page shows
            raise WeatherError("The forecast service did not answer") from exc
        _kept["forecast"], _kept["at"] = shaped, now
        return shaped


def cloud_at(seconds):
    """The forecast's cloud cover, in percent, for the hour holding this moment; None past its 24 hours."""
    try:
        kept = forecast()
    except WeatherError:
        return None
    hour = time.strftime("%Y-%m-%dT%H:00", time.gmtime(seconds + kept.get("offset", 0)))
    return next((h.get("cloud") for h in kept["hours"] if h["time"] == hour), None)


# --- Official alerts ------------------------------------------------------------

RANK = {"warning": 0, "watch": 1, "advisory": 2, "statement": 3}
_alerts = {"list": [], "at": 0.0, "started": False}


def _inside(lon, lat, geometry):
    """Is the point inside a GeoJSON Polygon or MultiPolygon? (Outer rings only.)"""
    polygons = {"Polygon": [geometry["coordinates"]], "MultiPolygon": geometry["coordinates"]}.get(
        geometry.get("type"), [])
    for polygon in polygons:
        ring, inside = polygon[0], False
        for (x1, y1, *_), (x2, y2, *_) in zip(ring, ring[1:] + ring[:1]):
            if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
                inside = not inside
        if inside:
            return True
    return False


def _seconds(stamp):
    try:
        return calendar.timegm(time.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return None


def _fetch_alerts():
    lat, lon = round(PLACE[0]), round(PLACE[1])  # a box around the nearest whole degree: a region, not a town
    query = urllib.parse.urlencode({"f": "json", "limit": 500, "bbox": f"{lon - 4},{lat - 2},{lon + 4},{lat + 2}"})
    request = urllib.request.Request(f"{ALERTS_URL}?{query}", headers={"User-Agent": "FrameDrive"})
    with urllib.request.urlopen(request, timeout=30) as reply:
        features = json.load(reply).get("features", [])
    now, found = time.time(), {}
    for feature in features:
        props = feature.get("properties") or {}
        if not feature.get("geometry") or not _inside(PLACE[1], PLACE[0], feature["geometry"]):
            continue
        ends = _seconds(props.get("event_end_datetime")) or _seconds(props.get("expiration_datetime"))
        expires = _seconds(props.get("expiration_datetime"))
        if "ended" in (props.get("status_en") or "").lower() or (expires and expires < now):
            continue
        name = (props.get("alert_name_en") or "weather alert").strip()
        found[(props.get("alert_code"), props.get("feature_id"))] = {
            "name": name[:1].upper() + name[1:], "kind": props.get("alert_type") or "",
            "colour": (props.get("risk_colour_en") or "").lower(), "area": props.get("feature_name_en") or "",
            "text": (props.get("alert_text_en") or "").strip(), "ends": ends,
            "issued": _seconds(props.get("publication_datetime")),
        }
    return sorted(found.values(), key=lambda a: (RANK.get(a["kind"], 9), a["name"]))


def _watch_alerts():
    while True:
        try:
            _alerts["list"], _alerts["at"] = _fetch_alerts(), time.time()
        except (OSError, ValueError, KeyError, TypeError, IndexError, ZeroDivisionError) as exc:
            print(f"weather: alerts: {exc}", flush=True)
            if time.time() - _alerts["at"] > 3600:
                _alerts["list"] = []  # too old to keep showing
        time.sleep(ALERTS_EVERY)


def start():
    """Begin looking for alerts in the background (the page must never wait for them)."""
    if ENABLED and ALERTS_URL.lower() != "off" and not _alerts["started"]:
        _alerts["started"] = True
        threading.Thread(target=_watch_alerts, daemon=True, name="alerts").start()


def alerts():
    """The alerts in force for the place, most serious first. May be empty."""
    return _alerts["list"]
