"""How the Pi is doing: its temperature, how busy it is, its memory, its Wi-Fi
signal, and whether it has had to slow itself down. Every figure is read from the Pi's own
sensors and counters; nothing here is estimated.

A reading is taken every ten seconds and kept in memory for a day. One line a
minute is also written to the data folder and kept for a week, so the graphs
survive a restart of the page.
"""

import os
import threading
import time
from collections import deque
from pathlib import Path

DATA = Path(os.environ.get("FRAMEDRIVE_DATA") or "/var/lib/framedrive")
LOG = DATA / "health.csv"
EVERY = 10  # seconds between readings
KEEP_FINE = 24 * 3600 // EVERY  # readings kept in memory
KEEP_DAYS = 7  # days of one-a-minute lines kept on the SD card
POINTS = 300  # the most points handed to a graph

TEMPERATURE = Path("/sys/class/thermal/thermal_zone0/temp")
CLOCK = Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq")
THROTTLED = Path("/sys/devices/platform/soc/soc:firmware/get_throttled")
# What the firmware's flags mean: (bit for "now", bit for "at some point since it started")
FLAGS = {"low_voltage": (0, 16), "clock_capped": (1, 17), "throttled": (2, 18), "warm": (3, 19)}


def _number(path, scale=1.0):
    try:
        return int(path.read_text().strip(), 0) / scale
    except (OSError, ValueError):
        return None


def _busy():
    """(time the processors spent working, all of their time), counted since boot."""
    try:
        fields = [int(v) for v in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]]
    except (OSError, ValueError, IndexError):
        return None
    idle = fields[3] + (fields[4] if len(fields) > 4 else 0)
    return sum(fields) - idle, sum(fields)


def _memory():
    """(MB in use, MB in all, MB of swap in use, MB of swap in all), or None."""
    values = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            name, _, rest = line.partition(":")
            if name in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
                values[name] = int(rest.split()[0]) / 1024
    except (OSError, ValueError, IndexError):
        return None
    if "MemTotal" not in values or "MemAvailable" not in values:
        return None
    swap_total = values.get("SwapTotal", 0)
    return (values["MemTotal"] - values["MemAvailable"], values["MemTotal"],
            swap_total - values.get("SwapFree", swap_total), swap_total)


def _server():
    """MB this page's own server holds, in memory and in swap together, or None."""
    try:
        status = Path("/proc/self/status").read_text()
        return sum(int(line.split()[1]) for line in status.splitlines()
                   if line.startswith(("VmRSS:", "VmSwap:"))) / 1024
    except (OSError, ValueError, IndexError):
        return None


def _signal():
    """(interface, Wi-Fi signal in dBm) as the Wi-Fi driver reports it now, or None
    when there is no Wi-Fi connection (or the Pi is on a cable)."""
    try:
        lines = Path("/proc/net/wireless").read_text().splitlines()[2:]
    except OSError:
        return None
    for line in lines:
        name, _, rest = line.partition(":")
        fields = rest.split()
        try:
            level = float(fields[2].rstrip("."))
        except (IndexError, ValueError):
            continue
        if -110 < level < 0:  # 0 or less than -110 means the driver has no reading
            return name.strip(), level
    return None


def flags():
    """What the Pi itself reports about its power supply and heat. Each entry is
    {"now": ..., "since_start": ...}; a value is None where the Pi does not say."""
    try:
        raw = int(THROTTLED.read_text().strip(), 16)
        return {name: {"now": bool(raw >> now & 1), "since_start": bool(raw >> ever & 1)}
                for name, (now, ever) in FLAGS.items()}
    except (OSError, ValueError):
        pass
    # Without that file, the kernel's voltage monitor still says whether the supply is sagging now.
    for name in Path("/sys/class/hwmon").glob("hwmon*/name"):
        try:
            if name.read_text().strip() == "rpi_volt":
                low = int(name.with_name("in0_lcrit_alarm").read_text().strip())
                return {"low_voltage": {"now": bool(low), "since_start": None}}
        except (OSError, ValueError):
            continue
    return None


class Health:
    def __init__(self):
        self.lock = threading.Lock()
        self.fine = deque(maxlen=KEEP_FINE)  # (when, temperature, busy %, memory %, clock MHz, Wi-Fi dBm, swap %)
        self.minutes = []  # the same, one a minute, as far back as KEEP_DAYS
        self.started = False

    def start(self):
        if self.started:
            return
        self.started = True
        self._load()
        threading.Thread(target=self._watch, daemon=True, name="health").start()

    def _load(self):
        cutoff = time.time() - KEEP_DAYS * 86400
        rows = []
        try:
            text = LOG.read_bytes().decode("utf-8", "replace")
        except OSError:
            text = ""
        # A power cut mid-write can leave zero bytes or half a line: skip only that line.
        for line in text.replace("\0", "").splitlines():
            parts = line.split(",")
            try:
                # Older lines are shorter: 5 fields before Wi-Fi was read, 6 before swap was.
                if len(parts) in (5, 6, 7) and float(parts[0]) >= cutoff:
                    rows.append(tuple(float(p) if p else None for p in parts + [""] * (7 - len(parts))))
            except ValueError:
                continue
        rows.sort()
        self.minutes = rows
        try:  # drop what is older than a week
            tmp = LOG.with_suffix(".tmp")
            tmp.write_text("".join(self._line(r) for r in rows))
            os.replace(tmp, LOG)
        except OSError:
            pass

    @staticmethod
    def _line(row):
        return ",".join("" if v is None else f"{v:.1f}" for v in row) + "\n"

    def _watch(self):
        last, pending = _busy(), []
        while True:
            time.sleep(EVERY)
            now = _busy()
            busy = None
            if now and last and now[1] > last[1]:
                busy = 100.0 * (now[0] - last[0]) / (now[1] - last[1])
            last = now
            memory = _memory()
            signal = _signal()
            row = (time.time(), _number(TEMPERATURE, 1000.0), busy,
                   100.0 * memory[0] / memory[1] if memory else None, _number(CLOCK, 1000.0),
                   signal[1] if signal else None,
                   100.0 * memory[2] / memory[3] if memory and memory[3] else None)
            pending.append(row)
            with self.lock:
                self.fine.append(row)
            if len(pending) * EVERY >= 60:
                def mean(i):
                    values = [r[i] for r in pending if r[i] is not None]
                    return sum(values) / len(values) if values else None
                minute = (pending[-1][0], mean(1), mean(2), mean(3), mean(4), mean(5), mean(6))
                pending = []
                with self.lock:
                    self.minutes.append(minute)
                    cutoff = minute[0] - KEEP_DAYS * 86400
                    if self.minutes and self.minutes[0][0] < cutoff - 3600:
                        self.minutes = [r for r in self.minutes if r[0] >= cutoff]
                try:
                    with LOG.open("a") as f:
                        f.write(self._line(minute))
                except OSError:
                    pass

    def report(self, hours):
        """What the page shows: the latest reading and the readings of the last `hours`."""
        hours = min(max(float(hours), 0.25), KEEP_DAYS * 24)
        now = time.time()
        since = now - hours * 3600
        with self.lock:
            fine = [r for r in self.fine if r[0] >= since]
            # Before the page last restarted there are only the one-a-minute lines.
            first_fine = self.fine[0][0] if self.fine else now
            coarse = [r for r in self.minutes if since <= r[0] < first_fine]
            latest = self.fine[-1] if self.fine else None
        rows = coarse + fine
        step = max(EVERY, hours * 3600 / POINTS)
        points, bucket, edge = [], [], None
        for row in rows:
            if edge is None:
                edge = row[0] + step
            if row[0] >= edge:
                points.append(bucket)
                bucket, edge = [], row[0] + step
            bucket.append(row)
        if bucket:
            points.append(bucket)

        def mean(group, i):
            values = [r[i] for r in group if r[i] is not None]
            return round(sum(values) / len(values), 1) if values else None

        def series(i):
            return [mean(group, i) for group in points]

        def summary(i):
            values = [r[i] for r in rows if r[i] is not None]
            if not values:
                return None
            return {"low": round(min(values), 1), "high": round(max(values), 1),
                    "mean": round(sum(values) / len(values), 1)}

        memory = _memory()
        signal = _signal()
        server = _server()
        uptime = None
        try:
            uptime = float(Path("/proc/uptime").read_text().split()[0])
        except (OSError, ValueError, IndexError):
            pass
        return {
            "hours": hours, "from": since, "to": now, "every": step,
            "now": None if not latest else {
                "at": latest[0], "temperature": latest[1], "busy": latest[2],
                "memory": latest[3], "clock": latest[4], "signal": latest[5], "swap": latest[6]},
            "wifi": signal[0] if signal else None,
            "memory_mb": None if not memory else {"used": round(memory[0]), "total": round(memory[1]),
                                                  "swap_used": round(memory[2]), "swap_total": round(memory[3])},
            "server_mb": None if server is None else round(server),
            "processors": os.cpu_count(),
            "uptime": uptime,
            "flags": flags(),
            "time": [round(group[-1][0]) for group in points],
            "temperature": series(1), "busy": series(2), "memory": series(3), "clock": series(4),
            "signal": series(5), "swap": series(6),
            "summary": {"temperature": summary(1), "busy": summary(2), "memory": summary(3),
                        "signal": summary(5), "swap": summary(6)},
        }


HEALTH = Health()
