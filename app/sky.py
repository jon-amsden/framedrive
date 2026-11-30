"""The sky screen: what can be seen from here at a given time, and when the
International Space Station passes over where it can be seen.

Everything is worked out on the Pi with Skyfield from the place in
FRAMEDRIVE_WEATHER_PLACE, which is never sent anywhere for this. Two things are
fetched: once, NASA JPL's DE421 table of where the Sun, Moon and planets are
(17 MB, good from 1900 to 2050), and twice a day the station's current orbit
from CelesTrak, which is the same for everyone who asks.

What counts as "can be seen" is judged for a city sky, where only the
brightest few hundred stars get through: an object must be bright enough, high
enough above the haze near the horizon, and the Sun far enough below it.
"""

import datetime
import math
import os
import re
import threading
import time
import urllib.request
from pathlib import Path

DATA = Path(os.environ.get("FRAMEDRIVE_DATA") or "/var/lib/framedrive") / "sky"
PLACE = [float(v) for v in re.split(r"[\s,]+", (os.environ.get("FRAMEDRIVE_WEATHER_PLACE") or "").strip()) if v]
NAME = (os.environ.get("FRAMEDRIVE_WEATHER_NAME") or "").strip()
ORBIT_URL = (os.environ.get("FRAMEDRIVE_ISS_URL")
             or "https://celestrak.org/NORAD/elements/gp.php?CATNR=25544&FORMAT=TLE").strip()
ORBIT_EVERY = 12 * 3600  # seconds between fetches of the station's orbit
ORBIT_STALE = 7 * 86400  # an orbit older than this puts passes minutes out: stop showing them
PASS_DAYS = 5
PASS_LOWEST = 10  # degrees: lower than this, buildings and haze hide it
PASSES_FRESH = 20 * 60  # seconds the list of passes is kept

try:
    import numpy
    from skyfield import almanac
    from skyfield.api import EarthSatellite, Loader, Star, wgs84, load_constellation_map, load_constellation_names
    from skyfield.magnitudelib import planetary_magnitude
except ImportError:  # python3-skyfield is not installed
    almanac = None

ENABLED = len(PLACE) >= 2 and almanac is not None

COMPASS = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")

# The brightest stars, and a few fainter ones that complete a shape people know.
# Name, right ascension (hours) and declination (degrees) for J2000, magnitude.
STARS = (
    ("Sirius", 6.7525, -16.7161, -1.46), ("Arcturus", 14.2610, 19.1824, -0.05), ("Vega", 18.6156, 38.7837, 0.03),
    ("Capella", 5.2782, 45.9980, 0.08), ("Rigel", 5.2423, -8.2016, 0.13), ("Procyon", 7.6550, 5.2250, 0.34),
    ("Betelgeuse", 5.9195, 7.4071, 0.50), ("Altair", 19.8464, 8.8683, 0.76), ("Aldebaran", 4.5987, 16.5093, 0.86),
    ("Antares", 16.4901, -26.4320, 0.96), ("Spica", 13.4199, -11.1613, 0.97), ("Pollux", 7.7553, 28.0262, 1.14),
    ("Fomalhaut", 22.9608, -29.6222, 1.16), ("Deneb", 20.6905, 45.2803, 1.25), ("Regulus", 10.1395, 11.9672, 1.35),
    ("Adhara", 6.9771, -28.9721, 1.50), ("Castor", 7.5767, 31.8883, 1.58), ("Shaula", 17.5601, -37.1038, 1.62),
    ("Bellatrix", 5.4189, 6.3497, 1.64), ("Elnath", 5.4382, 28.6074, 1.65), ("Alnilam", 5.6036, -1.2019, 1.69),
    ("Alnitak", 5.6793, -1.9426, 1.77), ("Alioth", 12.9005, 55.9598, 1.77), ("Dubhe", 11.0621, 61.7510, 1.79),
    ("Mirfak", 3.4054, 49.8612, 1.79), ("Wezen", 7.1399, -26.3932, 1.83), ("Alkaid", 13.7923, 49.3133, 1.86),
    ("Menkalinan", 5.9921, 44.9474, 1.90), ("Alhena", 6.6285, 16.3993, 1.93), ("Polaris", 2.5303, 89.2641, 1.98),
    ("Mirzam", 6.3783, -17.9559, 1.98), ("Alphard", 9.4598, -8.6586, 1.98), ("Hamal", 2.1196, 23.4624, 2.00),
    ("Nunki", 18.9211, -26.2967, 2.05), ("Mirach", 1.1622, 35.6206, 2.05), ("Alpheratz", 0.1398, 29.0904, 2.06),
    ("Kochab", 14.8451, 74.1555, 2.08), ("Rasalhague", 17.5822, 12.5600, 2.08), ("Saiph", 5.7959, -9.6696, 2.09),
    ("Algol", 3.1361, 40.9556, 2.12), ("Almach", 2.0650, 42.3297, 2.10), ("Denebola", 11.8177, 14.5721, 2.13),
    ("Mintaka", 5.5334, -0.2991, 2.23), ("Mizar", 13.3988, 54.9254, 2.23), ("Sadr", 20.3705, 40.2567, 2.23),
    ("Schedar", 0.6751, 56.5373, 2.24), ("Caph", 0.1530, 59.1498, 2.28), ("Merak", 11.0307, 56.3824, 2.37),
    ("Enif", 21.7364, 9.8750, 2.39), ("Scheat", 23.0629, 28.0828, 2.42), ("Phecda", 11.8972, 53.6948, 2.44),
    ("Navi", 0.9451, 60.7167, 2.15), ("Markab", 23.0793, 15.2053, 2.48), ("Aljanah", 20.7702, 33.9703, 2.48),
    ("Ruchbah", 1.4302, 60.2353, 2.68), ("Algenib", 0.2206, 15.1836, 2.83), ("Fawaris", 19.7496, 45.1308, 2.87),
    ("Albireo", 19.5120, 27.9597, 3.05), ("Megrez", 12.2571, 57.0326, 3.31), ("Segin", 1.9066, 63.6701, 3.37),
)

# Lines between stars, to draw shapes that are easy to find in a bright sky.
SHAPES = {
    "Big Dipper": ("Dubhe", "Merak", "Phecda", "Megrez", "Dubhe", None, "Megrez", "Alioth", "Mizar", "Alkaid"),
    "Orion": ("Betelgeuse", "Bellatrix", "Mintaka", "Rigel", "Saiph", "Alnitak", "Betelgeuse", None,
              "Alnitak", "Alnilam", "Mintaka"),
    "Cassiopeia": ("Caph", "Schedar", "Navi", "Ruchbah", "Segin"),
    "Northern Cross": ("Deneb", "Sadr", "Albireo", None, "Aljanah", "Sadr", "Fawaris"),
    "Great Square": ("Alpheratz", "Scheat", "Markab", "Algenib", "Alpheratz"),
    "Summer Triangle": ("Vega", "Deneb", "Altair", "Vega"),
    "Gemini": ("Castor", "Pollux"),
}

# Things that look better in binoculars, or as a smudge by eye, that get through a city sky.
CLUSTERS = (
    ("Pleiades", 3.7833, 24.1167, 1.6, "eye", "a tiny misty dipper; binoculars show dozens of stars"),
    ("Orion Nebula", 5.5881, -5.3911, 4.0, "binoculars", "a glowing cloud below Orion's belt"),
    ("Andromeda Galaxy", 0.7123, 41.2692, 3.4, "binoculars", "an oval smudge, 2.5 million light years away"),
    ("Beehive Cluster", 8.6700, 19.6667, 3.7, "binoculars", "a swarm of faint stars"),
    ("Double Cluster", 2.3333, 57.1333, 3.7, "binoculars", "two star clusters side by side"),
)

PLANETS = (("Mercury", "mercury"), ("Venus", "venus"), ("Mars", "mars"),
           ("Jupiter", "jupiter barycenter"), ("Saturn", "saturn barycenter"))


class SkyError(Exception):
    """Why there is no sky report, in words for the page."""


def compass(azimuth):
    return COMPASS[int((azimuth + 11.25) // 22.5) % 16]


def seen_from_city(magnitude, altitude, sun):
    """Can it be picked out from a city at this height, with the Sun this far down?"""
    if magnitude < -1.5:
        need_sun, lowest = -3, 5  # Venus, Jupiter, Sirius: out as soon as the Sun is down
    elif magnitude < 0.5:
        need_sun, lowest = -6, 8
    elif magnitude < 1.5:
        need_sun, lowest = -8, 12
    elif magnitude < 3.0:
        need_sun, lowest = -10, 18
    else:
        need_sun, lowest = -12, 25
    return sun <= need_sun and altitude >= lowest


def moon_phase_name(angle):
    """Skyfield's phase angle: 0 new, 90 first quarter, 180 full, 270 last quarter."""
    names = ("New moon", "Waxing crescent", "First quarter", "Waxing gibbous",
             "Full moon", "Waning gibbous", "Last quarter", "Waning crescent")
    return names[int((angle + 22.5) // 45) % 8]


class Sky:
    def __init__(self):
        self.lock = threading.Lock()
        self.eph = None
        self.problem = ""
        self.orbit = None  # (EarthSatellite, epoch seconds)
        self.orbit_tried = 0.0
        self.passes = {"at": 0.0, "list": [], "orbit": None}
        self.started = False

    # --- Setting up ---------------------------------------------------------

    def start(self):
        if not ENABLED or self.started:
            return
        self.started = True
        threading.Thread(target=self._prepare, daemon=True, name="sky").start()

    def _prepare(self):
        DATA.mkdir(parents=True, exist_ok=True)
        load = Loader(str(DATA), verbose=False)
        self.ts = load.timescale()  # built into Skyfield, nothing to fetch
        while self.eph is None:
            try:
                self.eph = load("de421.bsp")
                self.problem = ""
            except Exception as exc:  # network trouble, or a half-written file
                print(f"sky: planet table: {exc}", flush=True)
                self.problem = "Could not fetch the table of where the planets are; trying again"
                (DATA / "de421.bsp").unlink(missing_ok=True)
                time.sleep(300)
        names = dict(load_constellation_names())
        where = load_constellation_map()
        self.constellation = lambda position: names.get(where(position), "")
        self.here = wgs84.latlon(PLACE[0], PLACE[1])
        self.observer = self.eph["earth"] + self.here
        self.stars = [(name, Star(ra_hours=ra, dec_degrees=dec), mag) for name, ra, dec, mag in STARS]
        self.clusters = [(name, Star(ra_hours=ra, dec_degrees=dec), mag, how, words)
                         for name, ra, dec, mag, how, words in CLUSTERS]
        while True:
            self._fetch_orbit()
            time.sleep(600)

    def _fetch_orbit(self):
        path = DATA / "iss.tle"
        if self.orbit is None and path.exists():
            self._read_orbit(path.read_text())
        if self.orbit and time.time() - self.orbit[1] < ORBIT_EVERY:
            return
        if time.time() - self.orbit_tried < 3600:
            return
        self.orbit_tried = time.time()
        try:
            request = urllib.request.Request(ORBIT_URL, headers={"User-Agent": "FrameDrive"})
            with urllib.request.urlopen(request, timeout=30) as reply:
                text = reply.read(4096).decode("ascii", "replace")
            if self._read_orbit(text):
                path.write_text(text)
        except OSError as exc:
            print(f"sky: station orbit: {exc}", flush=True)

    def _read_orbit(self, text):
        lines = [line.rstrip() for line in text.splitlines() if line.strip()]
        ones = [i for i, line in enumerate(lines) if line.startswith("1 ")]
        if not ones or ones[0] + 1 >= len(lines) or not lines[ones[0] + 1].startswith("2 "):
            return False
        i = ones[0]
        satellite = EarthSatellite(lines[i], lines[i + 1], lines[i - 1] if i else "ISS", self.ts)
        epoch = satellite.epoch.utc_datetime().timestamp()
        with self.lock:
            self.orbit = (satellite, epoch)
        return True

    def ready(self):
        if not ENABLED:
            if len(PLACE) < 2:
                raise SkyError("The sky screen uses the weather's place, which is not set up yet")
            raise SkyError("The sky screen needs python3-skyfield on the Pi")
        if self.eph is None:
            raise SkyError(self.problem or "Getting the table of where the planets are; this takes a minute the first time")

    # --- Working it out -----------------------------------------------------

    def _altaz(self, t, target):
        apparent = self.observer.at(t).observe(target).apparent()
        alt, az, _ = apparent.altaz()
        return apparent, float(alt.degrees), float(az.degrees)

    def _night(self, at):
        """Sunset, dark, end of dark and sunrise for the night around this time."""
        # A day from 8 in the morning by the Sun at this longitude, whatever the Pi's time zone:
        # by day that is the night to come, after midnight the night still going on.
        shift = PLACE[1] / 15 * 3600
        start = ((at + shift) // 86400) * 86400 + 8 * 3600 - shift
        if start > at:
            start -= 86400
        start = datetime.datetime.fromtimestamp(start, datetime.timezone.utc)
        t0, t1 = self.ts.from_datetime(start), self.ts.from_datetime(start + datetime.timedelta(days=1))
        times, codes = almanac.find_discrete(t0, t1, almanac.dark_twilight_day(self.eph, self.here))
        night = {}
        before = int(almanac.dark_twilight_day(self.eph, self.here)(t0))
        for t, code in zip(times, codes):
            seconds, code = t.utc_datetime().timestamp(), int(code)
            if code < before:  # getting darker
                if code == 3:
                    night["sunset"] = seconds
                elif code == 1:
                    night["dark"] = seconds  # nautical twilight over: as dark as a city gets
            else:
                if code == 2:
                    night["light"] = seconds
                elif code == 4:
                    night["sunrise"] = seconds
            before = code
        return night

    def _moon_times(self, t):
        out = {}
        start, end = t - 0.5, t + 1
        for key, finder in (("rise", almanac.find_risings), ("set", almanac.find_settings)):
            times, real = finder(self.observer, self.eph["moon"], start, end)
            later = [x.utc_datetime().timestamp() for x, ok in zip(times, real) if ok and x.tt >= t.tt]
            out[key] = later[0] if later else None
        return out

    def report(self, at=None):
        self.ready()
        now = time.time()
        at = float(at) if at else now
        if abs(at - now) > 400 * 86400:
            raise SkyError("Choose a time within a year of now")
        t = self.ts.from_datetime(datetime.datetime.fromtimestamp(at, datetime.timezone.utc))
        _, sun, _ = self._altaz(t, self.eph["sun"])
        objects = []

        moon_apparent, moon_alt, moon_az = self._altaz(t, self.eph["moon"])
        phase = almanac.moon_phase(self.eph, t).degrees
        moon = {"name": "Moon", "kind": "moon", "alt": round(moon_alt, 1), "az": round(moon_az, 1),
                "phase": moon_phase_name(phase), "angle": round(float(phase), 1),
                "lit": round(100 * float(almanac.fraction_illuminated(self.eph, "moon", t))),
                "where": self.constellation(moon_apparent), "seen": moon_alt >= 3,
                **self._moon_times(t)}
        objects.append(moon)

        for name, key in PLANETS:
            apparent, alt, az = self._altaz(t, self.eph[key])
            mag = float(planetary_magnitude(apparent))
            if name == "Mercury" and mag > 1:
                mag_seen = 9  # faint Mercury sits in the twilight glow: not worth looking for
            else:
                mag_seen = mag
            objects.append({"name": name, "kind": "planet", "alt": round(alt, 1), "az": round(az, 1),
                            "mag": round(mag, 1), "where": self.constellation(apparent),
                            "seen": seen_from_city(mag_seen, alt, sun)})

        for name, star, mag in self.stars:
            apparent, alt, az = self._altaz(t, star)
            if alt < -2:
                continue
            objects.append({"name": name, "kind": "star", "alt": round(alt, 1), "az": round(az, 1), "mag": mag,
                            "where": self.constellation(apparent), "seen": seen_from_city(mag, alt, sun)})

        for name, star, mag, how, words in self.clusters:
            apparent, alt, az = self._altaz(t, star)
            if alt < 0:
                continue
            objects.append({"name": name, "kind": "cluster", "alt": round(alt, 1), "az": round(az, 1), "mag": mag,
                            "how": how, "words": words, "where": self.constellation(apparent),
                            # binoculars cut through the city glow, but not the haze near the horizon
                            "seen": sun <= -10 and alt >= 25})

        state = ("Daytime" if sun > -0.833 else "Twilight" if sun > -6 else "Getting dark" if sun > -12
                 else "As dark as it gets in a city")
        return {
            "name": NAME, "at": at, "now": now, "sun": round(sun, 1), "state": state,
            "night": self._night(at), "moon": moon, "objects": objects, "shapes": SHAPES,
            "iss": self.station(t, sun),
            "credit": "Worked out on the Pi with Skyfield · NASA JPL DE421 · orbit from CelesTrak",
        }

    # --- The space station --------------------------------------------------

    def station(self, t, sun):
        with self.lock:
            orbit = self.orbit
        if not orbit:
            return {"problem": "Fetching the space station's orbit"}
        satellite, epoch = orbit
        age = (time.time() - epoch) / 86400
        if age * 86400 > ORBIT_STALE:
            return {"problem": f"The station's orbit is {age:.0f} days old, too old to say when it passes"}
        alt, az, _ = (satellite - self.here).at(t).altaz()
        sunlit = bool(satellite.at(t).is_sunlit(self.eph))
        return {"alt": round(float(alt.degrees), 1), "az": round(float(az.degrees), 1), "sunlit": sunlit,
                "seen": bool(alt.degrees >= PASS_LOWEST and sunlit and sun <= -4),
                "passes": self.upcoming(orbit), "orbit_days": round(age, 1)}

    def upcoming(self, orbit):
        """Passes over the next few days that can be seen: the station lit by the
        Sun, high enough, while the sky here is dark enough to show it."""
        with self.lock:
            kept = self.passes
            if kept["orbit"] is orbit and time.time() - kept["at"] < PASSES_FRESH:
                return kept["list"]
        satellite = orbit[0]
        relative = satellite - self.here
        t0 = self.ts.now()
        t1 = t0 + PASS_DAYS
        times, events = satellite.find_events(self.here, t0, t1, altitude_degrees=PASS_LOWEST)
        found = []
        rise = None
        for when, event in zip(times, events):
            if event == 0:
                rise = when
            elif event == 2 and rise is not None:
                found.append((rise, when))
                rise = None
        out = []
        for rise, end in found:
            span = (end.tt - rise.tt) * 86400
            steps = max(2, int(span // 5) + 1)
            moments = self.ts.tt_jd(numpy.linspace(rise.tt, end.tt, steps))
            alt, az, _ = relative.at(moments).altaz()
            lit = satellite.at(moments).is_sunlit(self.eph)
            sun_alt = self.observer.at(moments).observe(self.eph["sun"]).apparent().altaz()[0].degrees
            seen = lit & (sun_alt <= -4) & (alt.degrees >= PASS_LOWEST)
            if not seen.any():
                continue
            index = numpy.nonzero(seen)[0]
            first, last = int(index[0]), int(index[-1])
            top = first + int(numpy.argmax(alt.degrees[first:last + 1]))
            stamp = lambda i: moments[i].utc_datetime().timestamp()
            point = lambda i: {"t": round(stamp(i)), "alt": round(float(alt.degrees[i]), 1),
                               "az": round(float(az.degrees[i]), 1), "dir": compass(float(az.degrees[i]))}
            out.append({
                "start": point(first), "top": point(top), "end": point(last),
                "minutes": round((stamp(last) - stamp(first)) / 60, 1),
                # it vanishes partway across the sky when it runs into the Earth's shadow
                "shadow": bool(last < steps - 1 and not lit[last + 1] and alt.degrees[last] > PASS_LOWEST + 2),
                "track": [[round(float(alt.degrees[i]), 1), round(float(az.degrees[i]), 1)]
                          for i in range(first, last + 1, 2)] + [[round(float(alt.degrees[last]), 1),
                                                                   round(float(az.degrees[last]), 1)]],
            })
        with self.lock:
            self.passes = {"at": time.time(), "list": out, "orbit": orbit}
        return out


SKY = Sky()
