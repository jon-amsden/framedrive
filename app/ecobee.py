"""The thermostat panel: what an ecobee thermostat (or any HomeKit thermostat)
reports about the house, read straight from it over the home network.

The Pi talks to the thermostat the way an iPhone's Home app does, as a HomeKit
controller. Pairing is done once and leaves a small file of keys in the data
folder (thermostat-pairing.json, never in the repository); after that nothing
leaves the house and no account is used. See the README for pairing.

Or another computer in the house reads the thermostat and sends what it says
here (FRAMEDRIVE_THERMOSTAT_FROM, its address; POST /api/thermostat). While
readings are arriving the Pi does not ask the thermostat itself.

Every figure shown is one the thermostat itself reports. The minutes of heating
or cooling today are counted here from its own "heating now"/"cooling now"
state, read every POLL seconds or sent here; they are not modelled from temperatures.
"""

import json
import os
import socket
import struct
import threading
import time
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import serialization

DATA = Path(os.environ.get("FRAMEDRIVE_DATA") or "/var/lib/framedrive")
PAIRING = DATA / "thermostat-pairing.json"
LOG = DATA / "thermostat.csv"
PUSH_FROM = (os.environ.get("FRAMEDRIVE_THERMOSTAT_FROM") or "").strip()  # who may send readings
ENABLED = PAIRING.exists() or bool(PUSH_FROM)
POLL = 30  # seconds between readings
KEEP_DAYS = 7  # days of one-a-minute lines kept on the SD card
TIMEOUT = 8
FRESH = 10 * 60  # seconds after which a reading is no longer the current one
PUSH_GAP = 3 * 60  # longest gap between sent readings (about one a minute) still counted as watched
PUSH_BYTES = 16 * 1024  # a sent reading is far smaller

# HomeKit's short type numbers (the full ones end in -0000-1000-8000-0026BB765291)
T_THERMOSTAT, T_TEMP_SENSOR, T_OCCUPANCY, T_HUMIDITY_SENSOR, T_AIR = 0x4A, 0x8A, 0x86, 0x82, 0x8D
T_INFO, T_NAME = 0x3E, 0x23
C_CUR_STATE, C_TARGET_MODE, C_CUR_TEMP, C_TARGET_TEMP = 0x0F, 0x33, 0x11, 0x35
C_HUMIDITY, C_UNITS, C_COOL_AT, C_HEAT_AT = 0x10, 0x36, 0x0D, 0x12
C_OCCUPIED, C_AIR_QUALITY, C_VOC = 0x71, 0x95, 0xC8
STATES = {0: "idle", 1: "heating", 2: "cooling"}
MODES = {0: "off", 1: "heat", 2: "cool", 3: "auto"}
AIR_WORDS = {0: None, 1: "Excellent", 2: "Good", 3: "Fair", 4: "Inferior", 5: "Poor"}


class ThermostatError(Exception):
    """Why there is no reading, in words for the page."""


def _short(uuid):
    """'0000004A-0000-1000-8000-0026BB765291' or '4A' -> 0x4A; vendor types -> None."""
    head = uuid.split("-")[0]
    if "-" in uuid and not uuid.upper().endswith("0026BB765291"):
        return None
    try:
        return int(head, 16)
    except ValueError:
        return None


# ---------------------------------------------------------------- TLV8 and keys

def _tlv(*items):
    out = bytearray()
    for kind, value in items:
        value = bytes(value)
        if not value:
            out += bytes([kind, 0])
        for i in range(0, len(value), 255):
            chunk = value[i:i + 255]
            out += bytes([kind, len(chunk)]) + chunk
    return bytes(out)


def _untlv(data):
    out, i, last = {}, 0, None
    while i + 2 <= len(data):
        kind, size = data[i], data[i + 1]
        value = data[i + 2:i + 2 + size]
        out[kind] = out[kind] + value if kind == last and kind in out else value
        last, i = kind, i + 2 + size
    return out


def _hkdf(key, salt, info):
    return HKDF(algorithm=hashes.SHA512(), length=32, salt=salt, info=info).derive(key)


def _raw(public):
    return public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


# ---------------------------------------------------------------- finding it

def _mdns_query(name, qtype=12):
    head = struct.pack(">HHHHHH", 0, 0, 1, 0, 0, 0)
    labels = b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0"
    return head + labels + struct.pack(">HH", qtype, 1)


def _read_name(data, i):
    labels, jumped, end = [], False, i
    while True:
        size = data[i]
        if size & 0xC0 == 0xC0:
            if not jumped:
                end = i + 2
            i, jumped = ((size & 0x3F) << 8) | data[i + 1], True
            continue
        if size == 0:
            return ".".join(labels), (end if jumped else i + 1)
        labels.append(data[i + 1:i + 1 + size].decode("utf-8", "replace"))
        i += 1 + size


def _records(data):
    """Every answer and additional record of an mDNS reply: (type, owner, rdata offset, length)."""
    count = sum(struct.unpack(">HHH", data[6:12]))
    i = 12
    for _ in range(struct.unpack(">H", data[4:6])[0]):
        _, i = _read_name(data, i)
        i += 4
    for _ in range(count):
        owner, i = _read_name(data, i)
        kind, _, _, size = struct.unpack(">HHIH", data[i:i + 10])
        yield kind, owner, i + 10, size
        i += 10 + size


def find(pairing_id, hint=None, wait=3.0):
    """(address, port) of the HomeKit device with this pairing ID, asked for by
    mDNS on the local network (and directly at `hint`, the last known address)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(0.5)
    query = _mdns_query("_hap._tcp.local")
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        for _ in range(2):
            sock.sendto(query, ("224.0.0.251", 5353))
            if hint:
                sock.sendto(query, (hint, 5353))
        deadline = time.time() + wait
        while time.time() < deadline:
            try:
                data, (address, _) = sock.recvfrom(9000)
            except socket.timeout:
                continue
            port, ident = None, None
            try:
                for kind, _, at, size in _records(data):
                    if kind == 33:  # SRV
                        port = struct.unpack(">H", data[at + 4:at + 6])[0]
                    elif kind == 16:  # TXT
                        j = at
                        while j < at + size:
                            entry = data[j + 1:j + 1 + data[j]].decode("utf-8", "replace")
                            if entry.lower().startswith("id="):
                                ident = entry[3:]
                            j += 1 + data[j]
            except (IndexError, struct.error):
                continue
            if port and ident and ident.upper() == pairing_id.upper():
                return address, port
    finally:
        sock.close()
    return None


# ---------------------------------------------------------------- the session

class Session:
    """One verified, encrypted HomeKit connection."""

    def __init__(self, pairing, address, port):
        self.pairing = pairing
        self.sock = socket.create_connection((address, port), TIMEOUT)
        self.sock.settimeout(TIMEOUT)
        self.buffer = b""
        self.send_key = self.recv_key = None
        self.send_count = self.recv_count = 0
        self._verify()

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    # plain HTTP, used only for pair-verify
    def _plain_post(self, path, body):
        head = (f"POST {path} HTTP/1.1\r\nHost: thermostat\r\n"
                f"Content-Type: application/pairing+tlv8\r\nContent-Length: {len(body)}\r\n\r\n")
        self.sock.sendall(head.encode() + body)
        return self._response(self._plain_bytes)

    def _plain_bytes(self):
        data = self.sock.recv(4096)
        if not data:
            raise ThermostatError("The thermostat closed the connection.")
        return data

    def _verify(self):
        p = self.pairing
        mine = X25519PrivateKey.generate()
        mine_pub = _raw(mine.public_key())
        reply = _untlv(self._plain_post("/pair-verify", _tlv((6, b"\x01"), (3, mine_pub)))[1])
        if 7 in reply:
            raise ThermostatError("The thermostat refused the Pi (pairing step 2).")
        theirs = reply[3]
        shared = mine.exchange(X25519PublicKey.from_public_bytes(theirs))
        key = _hkdf(shared, b"Pair-Verify-Encrypt-Salt", b"Pair-Verify-Encrypt-Info")
        inner = _untlv(ChaCha20Poly1305(key).decrypt(b"\0\0\0\0PV-Msg02", reply[5], None))
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(p["AccessoryLTPK"])).verify(
            inner[10], theirs + inner[1] + mine_pub)  # raises if it is not the paired thermostat
        me = p["iOSPairingId"].encode()
        signature = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(p["iOSDeviceLTSK"])).sign(
            mine_pub + me + theirs)
        sealed = ChaCha20Poly1305(key).encrypt(b"\0\0\0\0PV-Msg03", _tlv((1, me), (10, signature)), None)
        reply = _untlv(self._plain_post("/pair-verify", _tlv((6, b"\x03"), (5, sealed)))[1])
        if 7 in reply:
            raise ThermostatError("The thermostat refused the Pi. It may need pairing again.")
        self.send_key = ChaCha20Poly1305(_hkdf(shared, b"Control-Salt", b"Control-Write-Encryption-Key"))
        self.recv_key = ChaCha20Poly1305(_hkdf(shared, b"Control-Salt", b"Control-Read-Encryption-Key"))

    # encrypted frames
    def _send(self, data):
        out = bytearray()
        for i in range(0, len(data), 1024):
            chunk = data[i:i + 1024]
            size = struct.pack("<H", len(chunk))
            nonce = b"\0\0\0\0" + struct.pack("<Q", self.send_count)
            self.send_count += 1
            out += size + self.send_key.encrypt(nonce, chunk, size)
        self.sock.sendall(out)

    def _exact(self, n):
        while len(self.buffer) < n:
            data = self.sock.recv(4096)
            if not data:
                raise ThermostatError("The thermostat closed the connection.")
            self.buffer += data
        out, self.buffer = self.buffer[:n], self.buffer[n:]
        return out

    def _frame(self):
        size = self._exact(2)
        sealed = self._exact(struct.unpack("<H", size)[0] + 16)
        nonce = b"\0\0\0\0" + struct.pack("<Q", self.recv_count)
        self.recv_count += 1
        return self.recv_key.decrypt(nonce, sealed, size)

    @staticmethod
    def _response(more):
        data = b""
        while b"\r\n\r\n" not in data:
            data += more()
        head, body = data.split(b"\r\n\r\n", 1)
        lines = head.decode("latin-1").split("\r\n")
        # Pushed notifications start "EVENT/1.0 200 OK"; they are marked with status -1.
        status = -1 if lines[0].startswith("EVENT") else int(lines[0].split()[1])
        fields = {k.strip().lower(): v.strip() for k, _, v in (l.partition(":") for l in lines[1:])}
        if "content-length" in fields:
            size = int(fields["content-length"])
            while len(body) < size:
                body += more()
            return status, body[:size]
        if fields.get("transfer-encoding", "").lower() == "chunked":
            out = b""
            while True:
                while b"\r\n" not in body:
                    body += more()
                line, body = body.split(b"\r\n", 1)
                size = int(line.split(b";")[0], 16)
                while len(body) < size + 2:
                    body += more()
                if size == 0:
                    return status, out
                out, body = out + body[:size], body[size + 2:]
        return status, body

    def request(self, method, path, body=None):
        head = f"{method} {path} HTTP/1.1\r\nHost: thermostat\r\n"
        if body is not None:
            head += f"Content-Type: application/hap+json\r\nContent-Length: {len(body)}\r\n"
        self._send(head.encode() + b"\r\n" + (body or b""))
        while True:
            status, data = self._response(self._frame)
            if status != -1:
                return status, json.loads(data) if data else None

    def get(self, path):
        status, data = self.request("GET", path)
        if status not in (200, 207):
            raise ThermostatError(f"The thermostat answered {status}.")
        return data

    def put(self, path, value):
        status, data = self.request("PUT", path, json.dumps(value).encode())
        if status not in (200, 204, 207):
            raise ThermostatError(f"The thermostat answered {status}.")
        return data


# ---------------------------------------------------------------- the readings

def load_pairing():
    """The keys from pairing. Also takes the file aiohomekit's own tools write,
    which keeps each pairing under a name of its own."""
    data = json.loads(PAIRING.read_text())
    if "AccessoryLTPK" not in data:
        data = next(v for v in data.values() if isinstance(v, dict) and "AccessoryLTPK" in v)
    return data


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
    """A reading another computer sent (JSON bytes), as _read makes them; ValueError if it is not one."""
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
        "state": field("state", _word, STATES.values()), "mode": field("mode", _word, MODES.values()),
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
        self.error = "Waiting for the thermostat's first reading."
        self.minutes = []  # (when, heating s, cooling s, s the thermostat was being read) one a minute, a week back
        self.pending = [0.0, 0.0, 0.0]  # heating, cooling and watched seconds of the minute under way
        self.last = None  # (when, state) of the reading before
        self.pushed_at = 0.0  # when a reading was last sent here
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

    # Which characteristic is which: worked out from the thermostat's own list.
    @staticmethod
    def _map(accessories):
        wanted = {"thermostat": {}, "rooms": [], "occupied": None}
        for acc in accessories["accessories"]:
            aid, name, room = acc["aid"], None, {}
            for service in acc["services"]:
                kind = _short(service["type"])
                for ch in service["characteristics"]:
                    ref, ckind = f"{aid}.{ch['iid']}", _short(ch["type"])
                    if kind == T_INFO and ckind == T_NAME:
                        name = ch.get("value")
                    elif kind == T_THERMOSTAT:
                        if ckind is not None:
                            wanted["thermostat"][ckind] = ref
                        elif ch["type"].upper().startswith("B7DDB9A3"):
                            wanted["thermostat"]["comfort"] = ref
                        elif ch["type"].upper().startswith("1B1515F2"):
                            wanted["thermostat"]["message"] = ref
                    elif kind == T_HUMIDITY_SENSOR and ckind == C_HUMIDITY:
                        wanted["thermostat"].setdefault(C_HUMIDITY, ref)
                    elif kind == T_TEMP_SENSOR and ckind == C_CUR_TEMP:
                        room["temp"] = ref
                    elif kind == T_OCCUPANCY and ckind == C_OCCUPIED:
                        room["occupied"] = ref
                    elif kind == 0x96 and ckind == 0x79:  # battery service, "battery low"
                        room["battery_low"] = ref
            if wanted["thermostat"] and aid == accessories["accessories"][0]["aid"] and "temp" not in room:
                wanted["occupied"] = room.get("occupied")
            elif room.get("temp"):
                wanted["rooms"].append({"name": name or "Sensor", **room})
        return wanted

    def _read(self, session, wanted):
        refs = [r for r in wanted["thermostat"].values()] + [wanted["occupied"]]
        for room in wanted["rooms"]:
            refs += [room.get("temp"), room.get("occupied"), room.get("battery_low")]
        refs = [r for r in refs if r]
        got = session.get("/characteristics?id=" + ",".join(refs))
        values = {f"{c['aid']}.{c['iid']}": c.get("value") for c in got["characteristics"]}
        t = {k: values.get(v) for k, v in wanted["thermostat"].items()}
        return {
            "at": time.time(),
            "temp": t.get(C_CUR_TEMP), "target": t.get(C_TARGET_TEMP),
            "heat_at": t.get(C_HEAT_AT), "cool_at": t.get(C_COOL_AT),
            "humidity": t.get(C_HUMIDITY),
            "state": STATES.get(t.get(C_CUR_STATE)), "mode": MODES.get(t.get(C_TARGET_MODE)),
            "units": "F" if t.get(C_UNITS) == 1 else "C",
            # ecobee's own comfort setting; only the three it always has are named
            "comfort": {0: "Home", 1: "Sleep", 2: "Away"}.get(t.get("comfort")),
            "message": (t.get("message") or "").strip() or None,
            "occupied": None if not wanted["occupied"] else bool(values.get(wanted["occupied"])),
            "rooms": [{
                "name": r["name"],
                "temp": values.get(r["temp"]),
                "occupied": None if not r.get("occupied") else bool(values.get(r["occupied"])),
                "battery_low": bool(values.get(r["battery_low"])) if r.get("battery_low") else False,
            } for r in wanted["rooms"]],
        }

    def push(self, reading):
        """A reading sent here (from parse_push): it is the current one now."""
        with self.lock:
            self.reading, self.error = reading, None
            self.pushed_at = reading["at"]
            self._count(reading["at"], reading["state"], PUSH_GAP)

    def _being_sent(self):
        return time.time() - self.pushed_at <= FRESH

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
        session = wanted = None
        address = port = None
        minute_edge = None
        while True:
            with self.lock:
                asking = not self._being_sent() and PAIRING.exists()
            if not asking:
                if session:
                    session.close()
                session = None
                with self.lock:
                    if not self._being_sent():
                        self.reading = self.last = None
                        if self.pushed_at:
                            self.error = "No reading of the thermostat has arrived lately."
            else:
                try:
                    if session is None:
                        pairing = load_pairing()
                        address = address or pairing.get("AccessoryIP")
                        port = port or pairing.get("AccessoryPort")
                        try:
                            session = Session(pairing, address, port)
                        except (OSError, ThermostatError):
                            found = find(pairing["AccessoryPairingID"], hint=address)
                            if not found:
                                raise ThermostatError("Cannot find the thermostat on the network.")
                            address, port = found
                            session = Session(pairing, address, port)
                        wanted = self._map(session.get("/accessories"))
                    reading = self._read(session, wanted)
                    with self.lock:
                        if not self._being_sent():  # (one may have arrived in the meantime)
                            self.reading, self.error = reading, None
                            self._count(time.time(), reading["state"] or "unknown", 3 * POLL)
                except Exception as exc:  # any failure: say so, start a new connection next time
                    if session:
                        session.close()
                    session = None
                    with self.lock:
                        if not self._being_sent():
                            self.error = str(exc) if isinstance(exc, ThermostatError) else \
                                f"Could not read the thermostat ({exc.__class__.__name__})."
                            self.last = None
                            if self.reading and time.time() - self.reading["at"] > FRESH:
                                self.reading = None

            # A line a minute of the time spent heating or cooling.
            now = time.time()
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
            time.sleep(POLL)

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
