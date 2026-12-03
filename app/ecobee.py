"""The thermostat panel: what the house's thermostat reports, as another
computer in the house (such as a Home Assistant server) sends it here.

That computer reads the thermostat and POSTs each reading to /api/thermostat
(see parse_push for what it holds), about once a minute and whenever something
changes. Only the address in FRAMEDRIVE_THERMOSTAT_FROM may send them; the Pi
never asks that computer, or the thermostat, for anything.

Every figure shown is one the thermostat itself reports. The minutes of heating
or cooling today are counted here from its own "heating now"/"cooling now"
state, as the readings arrive; they are not modelled from temperatures.
"""

import json
import os
import threading
import time
from pathlib import Path


DATA = Path(os.environ.get("FRAMEDRIVE_DATA") or "/var/lib/framedrive")
LOG = DATA / "thermostat.csv"
PUSH_FROM = (os.environ.get("FRAMEDRIVE_THERMOSTAT_FROM") or "").strip()  # who may send readings
ENABLED = bool(PUSH_FROM)
TICK = 30  # seconds between looks at the clock, for the minute lines
KEEP_DAYS = 7  # days of one-a-minute lines kept on the SD card
FRESH = 10 * 60  # seconds after which a reading is no longer the current one
PUSH_GAP = 3 * 60  # longest gap between sent readings (about one a minute) still counted as watched
PUSH_BYTES = 16 * 1024  # a sent reading is far smaller

STATES = ("idle", "heating", "cooling")
MODES = ("off", "heat", "cool", "auto")


class ThermostatError(Exception):
    """Why there is no reading, in words for the page."""


def _number(value, low, high):
    if value is None:
        return None
    # (not a bool, and the comparison also refuses NaN)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError
    return value


def _word(value, allowed):
    if value is not None and (not isinstance(value, str) or value not in allowed):
        raise ValueError
    return value


def _text(value, longest):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > longest:
        raise ValueError
    return value.strip() or None


def _flag(value):
    if value is not None and not isinstance(value, bool):
        raise ValueError
    return value


def parse_push(body):
    """A reading another computer sent (JSON bytes), as the page gets it; ValueError if it is not one."""
    if len(body) > PUSH_BYTES:
        raise ValueError("too long")
    try:
        sent = json.loads(body)
    except RecursionError:
        raise ValueError("not JSON") from None
    if not isinstance(sent, dict):
        raise ValueError("not an object")

    def field(name, check, *args):
        try:
            return check(sent.get(name), *args)
        except ValueError:
            raise ValueError(f"bad {name}") from None

    def room_list(value):
        if value is None:
            return []
        if not isinstance(value, list) or len(value) > 20 or not all(isinstance(r, dict) for r in value):
            raise ValueError
        return [{"name": _text(r.get("name"), 60) or "Sensor",
                 "temp": _number(r.get("temp"), -60, 150),
                 "occupied": _flag(r.get("occupied")),
                 "battery_low": bool(_flag(r.get("battery_low")))} for r in value]

    reading = {
        "temp": field("temp", _number, -60, 150), "target": field("target", _number, -60, 150),
        "heat_at": field("heat_at", _number, -60, 150), "cool_at": field("cool_at", _number, -60, 150),
        "humidity": field("humidity", _number, 0, 100),
        "state": field("state", _word, STATES), "mode": field("mode", _word, MODES),
        "units": field("units", _word, ("C", "F")),
        "comfort": field("comfort", _text, 60), "message": field("message", _text, 500),
        "occupied": field("occupied", _flag), "rooms": field("rooms", room_list),
    }
    # An empty one says nothing about the house, and would stop the Pi asking for itself.
    if reading["temp"] is None and reading["state"] is None:
        raise ValueError("neither temp nor state")
    return {"at": time.time(), **reading}


def _midnight(when):
    t = time.localtime(when)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


class Thermostat:
    def __init__(self):
        self.lock = threading.Lock()
        self.reading = None  # the latest reading, as the page gets it
        self.error = "No reading of the thermostat has arrived yet."
        self.minutes = []  # (when, heating s, cooling s, s the thermostat was being read) one a minute, a week back
        self.pending = [0.0, 0.0, 0.0]  # heating, cooling and watched seconds of the minute under way
        self.last = None  # (when, state) of the reading before
        self.started = False

    def start(self):
        if self.started or not ENABLED:
            return
        self.started = True
        self._load()
        threading.Thread(target=self._watch, daemon=True, name="thermostat").start()

    def _load(self):
        cutoff = time.time() - KEEP_DAYS * 86400
        rows, kept = [], []
        try:
            text = LOG.read_bytes().decode("utf-8", "replace")
        except OSError:
            text = ""
        # A power cut while a line was being written can leave a run of zero bytes or half
        # a line: skip just that line, so the rest of the day still counts.
        for line in text.replace("\0", "").splitlines():
            parts = line.split(",")
            try:
                when, heat, cool = float(parts[0]), float(parts[4]), float(parts[5])
                # Lines from before the seventh column: a minute with a temperature was watched.
                watched = float(parts[6]) if len(parts) == 7 else (60.0 if parts[1] else 0.0)
            except (ValueError, IndexError):
                continue
            if len(parts) in (6, 7) and when >= cutoff:
                rows.append((when, heat, cool, watched))
                kept.append(line + "\n")
        try:
            tmp = LOG.with_suffix(".tmp")
            tmp.write_text("".join(kept))
            os.replace(tmp, LOG)
        except OSError:
            pass
        rows.sort()  # a Pi that started before its clock was set can write lines out of order
        self.minutes = rows

    def push(self, reading):
        """A reading sent here (from parse_push): it is the current one now."""
        with self.lock:
            self.reading, self.error = reading, None
            self._count(reading["at"], reading["state"], PUSH_GAP)

    def _count(self, now, state, longest):
        """Count the time since the last reading, spent in the state that one gave (lock held)."""
        if state and self.last and now - self.last[0] <= longest:
            self.pending[2] += now - self.last[0]
            if self.last[1] == "heating":
                self.pending[0] += now - self.last[0]
            elif self.last[1] == "cooling":
                self.pending[1] += now - self.last[0]
        self.last = (now, state) if state else None

    def _watch(self):
        minute_edge = None
        while True:
            now = time.time()
            with self.lock:
                if self.reading and now - self.reading["at"] > FRESH:
                    self.reading = self.last = None
                    self.error = "No reading of the thermostat has arrived lately."
            # A line a minute of the time spent heating or cooling.
            if minute_edge is None:
                minute_edge = now + 60
            if now >= minute_edge:
                with self.lock:
                    pending, self.pending = self.pending, [0.0, 0.0, 0.0]
                    r = self.reading or {}
                    self.minutes.append((now, *pending))
                    cutoff = now - KEEP_DAYS * 86400
                    if self.minutes[0][0] < cutoff - 3600:
                        self.minutes = [m for m in self.minutes if m[0] >= cutoff]
                line = ",".join([f"{now:.0f}", *("" if r.get(k) is None else f"{r[k]:.1f}"
                                                  for k in ("temp", "target", "humidity")),
                                 f"{pending[0]:.0f}", f"{pending[1]:.0f}", f"{pending[2]:.0f}"]) + "\n"
                try:
                    with LOG.open("a") as f:
                        f.write(line)
                except OSError:
                    pass
                minute_edge = now + 60
            time.sleep(TICK)

    def report(self):
        with self.lock:
            reading, error, minutes = self.reading, self.error, list(self.minutes)
        if reading and time.time() - reading["at"] > FRESH:
            reading = None
            error = error or "No reading of the thermostat has arrived lately."
        if not reading:
            raise ThermostatError(error or "No reading from the thermostat yet.")
        midnight = _midnight(time.time())
        today = [m for m in minutes if m[0] >= midnight]
        # Counting can only cover the time the Pi was watching; say from when.
        since = today[0][0] - 60 if today else time.time()
        return {**reading,
                "today": {"heating_min": round(sum(m[1] for m in today) / 60),
                          "cooling_min": round(sum(m[2] for m in today) / 60),
                          # How much of the day that count covers: the Pi may have been off or offline.
                          "watched_min": round(sum(m[3] for m in today) / 60),
                          "since": None if since <= midnight + 15 * 60 else since},
                "error": error}


THERMOSTAT = Thermostat()
