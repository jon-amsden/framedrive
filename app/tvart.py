"""The TV's own pictures, as the web page manages them.

Art Mode shows only pictures the TV has stored. This keeps the TV's store in
step with the library on the Pi, over the TV's network service (frametv.py):
a picture added to the library is loaded onto the TV, one deleted from the
library is deleted from the TV, one cropped again is replaced. It can also
list everything in the TV's My Photos, show a picture, and delete any of them.
Photos an older, USB version put on the TV are found there by their previews.

FRAMEDRIVE_TV_WHITE (for example 217,192,160) is the colour pure white is sent
to the TV as: every colour is scaled by it on the way, so pictures are dimmer
and warmer on the TV than in the library, which is left as it is. A TV's white
is bluer than paper under warm room light and looks lit from behind; this makes
it read as a print. Each picture on the TV remembers the white it was sent
with, and changing the setting sends them all again.

A worker thread does the talking, so the page never waits on the TV. If the
TV is off, the changes wait until it is on.

Nothing is ever loaded unless the TV numbers the new picture above every
picture it already holds: a TV has been seen to hand a new picture the number
of an existing one, which was then gone. If that happens here, loading stops.

It also puts the TV back into Art Mode when it has shown the Pi's page for
FRAMEDRIVE_IDLE_MINUTES (5) with no press of the remote and no video playing. framedrive-remote,
which hears the remote and the TV's input changes, keeps the facts for that in
REMOTE_STATE.
"""

import json
import os
import re
import threading
import time
from pathlib import Path

import albums
from frametv import MY_PHOTOS, ArtChannel, TVError, tv_power_state

DATA = Path(os.environ.get("FRAMEDRIVE_DATA") or "/var/lib/framedrive")
ADDRESS = (os.environ.get("FRAMEDRIVE_TV_ADDRESS") or "").strip()
PHOTOS = DATA / "photos"
STATE_FILE = DATA / "tv.json"
THUMBS = DATA / "tv-thumbs"
EARLIER_LIST = DATA / "earlier-on-tv.list"  # written once by the installer: photos an older version put on the TV
HIGHEST_NUMBER = 9900  # stop before the TV's four-digit picture numbers run out: what happens there is unknown
LOOK_EVERY = 20  # seconds between looks at whether the TV is on
LIST_FRESH = 20  # seconds the TV's list of pictures is reused
REMOTE_STATE = Path("/run/framedrive-remote/state")
# Matching a TV picture to a library photo by their previews: the mean
# difference (0-255) of 32 x 18 colour versions. The same picture measured
# 0.1-0.6 on one TV, the next nearest at least 14.
MATCH_CLOSE = 3.0  # at most this far to be the same picture
MATCH_APART = 10.0  # and the next nearest at least this much further
MATCH_NONE = 10.0  # nothing nearer than this: the photo is not on the TV


def _minutes(value, default):
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return default


def _white(value):
    """FRAMEDRIVE_TV_WHITE as three numbers 0-255, or None for unchanged."""
    parts = re.findall(r"\d+", value or "")
    if len(parts) != 3 or all(int(p) >= 255 for p in parts):
        return None
    return tuple(min(255, int(p)) for p in parts)


WHITE = _white(os.environ.get("FRAMEDRIVE_TV_WHITE"))
LOOK = ",".join(map(str, WHITE)) if WHITE else ""  # remembered with each picture sent

IDLE_MINUTES = _minutes(os.environ.get("FRAMEDRIVE_IDLE_MINUTES"), 5.0)  # 0: never


def number(content_id):
    digits = re.sub(r"\D", "", content_id or "")
    return int(digits) if digits else 0


class TV:
    def __init__(self):
        self.lock = threading.Lock()  # guards self.state and the small facts below
        self.talking = threading.Lock()  # one conversation with the TV at a time
        self.wake = threading.Event()
        self.state = {"on_tv": {}, "earlier": {}, "top": 0}
        self.power = "unknown"
        self.looked = None  # when power was last read (Unix time)
        self.art_mode = False
        self.showing = ""
        self.busy = ""  # what the worker is doing, for the page
        self.problem = ""  # why the last attempt stopped
        self.halted = ""  # set when the TV's numbering surprised us: nothing more is loaded
        self.waiting = 0
        self.listed = (0.0, [])
        self.started = False
        self.match_key = None  # what the last matching looked at, so it is not repeated
        self.played = 0.0  # when the page last said a video was playing (Unix time)
        self.prints = {}  # library photo -> (size, fingerprint)

    # --- what is remembered between runs

    def _read(self):
        try:
            saved = json.loads(STATE_FILE.read_text())
            if isinstance(saved, dict):
                self.state.update({k: saved[k] for k in ("on_tv", "earlier", "top") if k in saved})
                return
        except (OSError, ValueError):
            pass
        # First run. Photos an older, USB-drive version of FrameDrive put on
        # the TV are there already, but which TV picture each one is, is not
        # known: leave them be rather than load them a second time.
        try:
            for line in EARLIER_LIST.read_text().splitlines():
                name, _, size = line.partition("\t")
                if name and size.isdigit():
                    self.state["earlier"][name] = int(size)
        except OSError:
            pass
        self._save()

    def _save(self):
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state))
        os.replace(tmp, STATE_FILE)

    # --- for the page

    def start(self):
        if self.started:
            return
        self.started = True
        self._read()
        if ADDRESS:
            threading.Thread(target=self._work, daemon=True, name="tv").start()
            if IDLE_MINUTES:
                threading.Thread(target=self._idle, daemon=True, name="tv-idle").start()

    def kick(self):
        """The library changed: look at the TV now rather than later."""
        self.wake.set()

    def playing(self):
        """A video is playing on the Pi's page: as good as a press of the remote."""
        self.played = time.time()

    def photo_state(self, name, size, wanted=None):
        """Where a library photo stands: "yes" (on the TV), "earlier" (put
        there by the older USB version), "waiting" (to be sent), "leaving"
        (to be taken off) or "off" (not in the collection on the TV).
        `wanted` is albums.wanted(); None counts every photo as wanted."""
        belongs = wanted is None or name in wanted
        with self.lock:
            mine = self.state["on_tv"].get(name)
            if mine and mine["size"] == size:
                return "yes" if belongs else "leaving"
            if self.state["earlier"].get(name) == size:
                return "earlier"
        return "waiting" if belongs else "off"

    def content_id(self, name):
        with self.lock:
            mine = self.state["on_tv"].get(name)
            return mine["id"] if mine else None

    def summary(self):
        with self.lock:
            if not ADDRESS:
                state, message = "unset", "No TV set up"
            elif self.halted:
                state, message = "halted", self.halted
            elif self.busy:
                state, message = "busy", self.busy
            elif self.power != "on":
                state = "off"
                message = "Can't reach the TV" if self.power == "unreachable" else "TV is off"
            elif self.problem:
                state, message = "error", self.problem
            else:
                state, message = "ok", "TV is on"
            return {"state": state, "message": message, "waiting": self.waiting,
                    "art_mode": self.art_mode, "showing": self.showing,
                    # every picture sent takes a new number; sending stops at HIGHEST_NUMBER
                    "numbers_left": max(0, HIGHEST_NUMBER - (self.state.get("top") or 0))}

    def now(self):
        """What the TV is doing, for other computers (GET /api/tv), as of the last look
        (every LOOK_EVERY seconds). mode: off, art (Art Mode), pi (this Pi's page on
        screen), watching (anything else: apps, inputs, broadcast) or unknown."""
        try:
            pi_page = json.loads(REMOTE_STATE.read_text())["showing"] is True
        except (OSError, ValueError, KeyError, TypeError):
            pi_page = False
        with self.lock:
            power, art, looked = self.power, self.art_mode, self.looked
            names = {v["id"]: k for k, v in self.state.get("on_tv", {}).items()}
            picture = names.get(self.showing)
        if not ADDRESS or power == "unknown":
            mode = "unknown"
        elif power != "on":
            mode = "off"
        elif pi_page:
            mode = "pi"
        else:
            mode = "art" if art else "watching"
        if mode != "art":
            picture = None
        title = re.sub(r"-[0-9a-f]{8}\.\w+$", "", picture).replace("-", " ") if picture else None
        return {"mode": mode, "on": mode in ("art", "pi", "watching"), "art_mode": mode == "art",
                "picture": picture, "title": title, "looked": looked}

    # --- talking to the TV

    def _channel(self):
        if not ADDRESS:
            raise TVError("No TV is set up")
        return ArtChannel(ADDRESS)

    def contents(self, fresh=False):
        """Everything in the TV's My Photos, newest first:
        [{"id", "from", "date", "width", "height", "name"}], name being the
        library photo it is, when this Pi loaded it."""
        with self.lock:
            at, rows = self.listed
            if rows and not fresh and time.monotonic() - at < LIST_FRESH:
                return rows
        with self.talking, self._channel() as tv:
            raw = tv.photos()
            current = tv.current().get("content_id", "")
        with self.lock:
            names = {v["id"]: k for k, v in self.state["on_tv"].items()}
            rows = [{"id": r["content_id"], "from": r.get("content_type", ""), "date": r.get("image_date", ""),
                     "width": r.get("width"), "height": r.get("height"), "name": names.get(r["content_id"])}
                    for r in raw if isinstance(r, dict) and r.get("category_id") == MY_PHOTOS
                    and str(r.get("content_id", "")).startswith("MY_F")]
            rows.sort(key=lambda r: -number(r["id"]))
            self.listed = (time.monotonic(), rows)
            self.showing = current
            if rows:
                self.state["top"] = max(self.state.get("top") or 0, number(rows[0]["id"]))
        return rows

    def thumbnail(self, content_id):
        """A small preview of a picture on the TV, as JPEG bytes, or None."""
        if not re.fullmatch(r"MY_F\d{1,6}", content_id or ""):
            return None
        kept = THUMBS / f"{content_id}.jpg"
        try:
            return kept.read_bytes()
        except OSError:
            pass
        # Fetch this one and a few of its neighbours in the list in one go.
        ids = [r["id"] for r in self.contents()]
        if content_id not in ids:
            return None
        start = ids.index(content_id)
        wanted = [c for c in ids[start:start + 12] if not (THUMBS / f"{c}.jpg").exists()]
        THUMBS.mkdir(parents=True, exist_ok=True)
        with self.talking, self._channel() as tv:
            found = tv.thumbnails(wanted)
        for found_id, data in found.items():
            tmp = THUMBS / f"{found_id}.tmp"
            tmp.write_bytes(data)
            os.replace(tmp, THUMBS / f"{found_id}.jpg")
        return found.get(content_id)

    def show(self, content_id):
        with self.talking, self._channel() as tv:
            tv.show(content_id)
        with self.lock:
            self.showing = content_id

    def delete(self, content_ids):
        """Remove pictures from the TV, whoever put them there."""
        with self.talking, self._channel() as tv:
            tv.delete(content_ids)
        gone = set(content_ids)
        with self.lock:
            self.state["on_tv"] = {k: v for k, v in self.state["on_tv"].items() if v["id"] not in gone}
            self._save()
            self.listed = (0.0, [])
        for content_id in gone:
            (THUMBS / f"{content_id}.jpg").unlink(missing_ok=True)

    # --- keeping the TV in step with the library

    def _plan(self):
        photos = {}
        with os.scandir(PHOTOS) as entries:
            for entry in entries:
                if entry.name.endswith(".jpg") and entry.is_file(follow_symlinks=False):
                    photos[entry.name] = entry.stat(follow_symlinks=False).st_size
        with self.lock:
            on_tv, earlier = self.state["on_tv"], self.state["earlier"]
            # A photo deleted here that the older version put on the TV cannot be found there: forget it.
            for name in [n for n in earlier if n not in photos]:
                del earlier[name]
        # Only the pictures of the collection on the TV belong there. If that cannot be
        # told, take nothing off and send nothing new.
        wanted = albums.wanted()
        if wanted is None:
            with self.lock:
                self.waiting = 0
            return photos, [], {}
        with self.lock:
            target = {n: s for n, s in photos.items() if n in wanted}
            remove = {name: v["id"] for name, v in on_tv.items()
                      if target.get(name) != v["size"] or v.get("look", "") != LOOK}
            add = [name for name, size in target.items()
                   if earlier.get(name) != size and (name not in on_tv or on_tv[name]["size"] != size
                                                     or on_tv[name].get("look", "") != LOOK)]
            self.waiting = len(add) + len(remove)
        return photos, add, remove

    def _reconcile(self):
        photos, add, remove = self._plan()
        try:
            power = tv_power_state(ADDRESS, timeout=3) or "unknown"
        except (OSError, ValueError):
            power = "unreachable"
        with self.lock:
            self.power, self.looked = power, time.time()
        if power != "on":
            return
        if not add and not remove:
            with self.talking, self._channel() as tv:
                art, showing = tv.art_mode(), tv.current().get("content_id", "")
            with self.lock:
                self.art_mode, self.showing, self.problem = art, showing, ""
            self._match_earlier()
            return
        if self.halted:
            return
        with self.talking, self._channel() as tv:
            held = {r["content_id"] for r in tv.photos()
                    if isinstance(r, dict) and r.get("category_id") == MY_PHOTOS}
            with self.lock:
                self.state["top"] = max([self.state.get("top") or 0] + [number(c) for c in held])
            if remove:
                with self.lock:
                    self.busy = "Removing pictures from the TV"
                there = [c for c in remove.values() if c in held]
                if there:
                    tv.delete(there)
                with self.lock:
                    for name in remove:
                        self.state["on_tv"].pop(name, None)
                    self._save()
                for content_id in remove.values():
                    (THUMBS / f"{content_id}.jpg").unlink(missing_ok=True)
        # One picture per conversation, so the page can get a word in between.
        for done, name in enumerate(sorted(add)):
            with self.lock:
                self.busy = f"Sending picture {done + 1} of {len(add)} to the TV"
                top = self.state["top"]
            if top >= HIGHEST_NUMBER:
                raise _Halt(f"The TV's picture numbers are nearly used up (at {top}), so nothing more is sent")
            try:
                original = (PHOTOS / name).read_bytes()
                data = _for_tv(original)
            except OSError:
                continue  # deleted in the meantime
            with self.talking, self._channel() as tv:
                new = tv.load(data)
            if number(new) <= top:
                raise _Halt(f"The TV gave a new picture the number {number(new)}, not above {top}. It may "
                            "have replaced one of your pictures, so nothing more is sent. Restart to try again.")
            with self.lock:
                self.state["top"] = number(new)
                self.state["on_tv"][name] = {"id": new, "size": len(original), "look": LOOK}
                self._save()
                self.waiting = max(0, self.waiting - 1)
                self.listed = (0.0, [])
        with self.lock:
            self.listed = (0.0, [])
            self.problem = ""
        self._plan()

    def _work(self):
        while True:
            try:
                self._reconcile()
            except _Halt as exc:
                with self.lock:
                    self.halted = str(exc)
                print(f"tv: HALTED: {exc}", flush=True)
            except (TVError, OSError, ValueError, KeyError) as exc:
                with self.lock:
                    self.problem = f"The TV did not take it ({exc}). Trying again shortly."
                print(f"tv: {exc!r}", flush=True)
            finally:
                with self.lock:
                    self.busy = ""
            self.wake.wait(timeout=LOOK_EVERY)
            self.wake.clear()


    def _idle(self):
        """Back to Art Mode after IDLE_MINUTES of the Pi's page on screen untouched."""
        done = 0.0  # the moment of the last switch: nothing before it counts again
        while True:
            time.sleep(LOOK_EVERY)
            try:
                remote = json.loads(REMOTE_STATE.read_text())
                showing = remote["showing"] is True
                touched = max(float(remote["since"]), float(remote["pressed"]), self.played)
            except (OSError, ValueError, KeyError, TypeError):
                continue  # no remote service (no screen on HDMI): nothing to time
            if not showing or touched <= done or time.time() - touched < IDLE_MINUTES * 60:
                continue
            try:
                if tv_power_state(ADDRESS) != "on":
                    continue
                with self.talking, self._channel() as tv:
                    if tv.art_mode():
                        done = time.time()  # someone already went there
                        continue
                    tv.to_art_mode()
                done = time.time()
                with self.lock:
                    self.art_mode = True
                print(f"tv: page untouched for {IDLE_MINUTES:g} min; switched the TV to Art Mode", flush=True)
            except (TVError, OSError, ValueError) as exc:
                print(f"tv: could not switch to Art Mode: {exc!r}", flush=True)


    # --- finding the pictures an older version put on the TV

    def _match_earlier(self):
        """Work out which TV picture each photo the older USB version put on
        the TV is, by comparing previews. A photo found is then the TV's like
        any other (shown, replaced and deleted there). One clearly not on the
        TV any more is sent again. Anything less than clear is left alone."""
        with self.lock:
            earlier = dict(self.state["earlier"])
            claimed = {v["id"] for v in self.state["on_tv"].values()}
        if not earlier:
            return
        unclaimed = [r["id"] for r in self.contents() if r["id"] not in claimed]
        key = (tuple(sorted(earlier.items())), tuple(unclaimed))
        if key == self.match_key:
            return
        self.match_key = key
        missing = [c for c in unclaimed if not (THUMBS / f"{c}.jpg").exists()]
        THUMBS.mkdir(parents=True, exist_ok=True)
        for start in range(0, len(missing), 12):
            with self.talking, self._channel() as tv:
                found = tv.thumbnails(missing[start:start + 12])
            for found_id, data in found.items():
                tmp = THUMBS / f"{found_id}.tmp"
                tmp.write_bytes(data)
                os.replace(tmp, THUMBS / f"{found_id}.jpg")
        theirs = {}
        for content_id in unclaimed:
            try:
                theirs[content_id] = _fingerprint(THUMBS / f"{content_id}.jpg")
            except (OSError, ValueError):
                pass
        every_preview = len(theirs) == len(unclaimed)
        found, gone = {}, []
        for name, size in earlier.items():
            try:
                mine = self._print_of(name, size)
            except (OSError, ValueError):
                continue
            ranked = sorted((_difference(mine, p), c) for c, p in theirs.items())
            nearest = ranked[0][0] if ranked else None
            if nearest is not None and nearest <= MATCH_CLOSE and (
                    len(ranked) == 1 or ranked[1][0] - nearest >= MATCH_APART):
                found.setdefault(ranked[0][1], []).append(name)
            elif every_preview and (nearest is None or nearest > MATCH_NONE):
                gone.append(name)
        with self.lock:
            matched = 0
            for content_id, names in found.items():
                if len(names) != 1:
                    continue  # two photos alike: which is which can't be told
                name = names[0]
                if self.state["earlier"].get(name) == earlier[name]:
                    self.state["on_tv"][name] = {"id": content_id, "size": earlier[name]}
                    del self.state["earlier"][name]
                    matched += 1
            for name in gone:
                if self.state["earlier"].get(name) == earlier[name]:
                    del self.state["earlier"][name]  # the next look sends it
            if matched or gone:
                self._save()
                self.listed = (0.0, [])
        if matched or gone:
            print(f"tv: found {matched} earlier photos on the TV; {len(gone)} not there, to send again; "
                  f"{len(earlier) - matched - len(gone)} unclear", flush=True)
            self.wake.set()

    def _print_of(self, name, size):
        kept = self.prints.get(name)
        if not kept or kept[0] != size:
            kept = self.prints[name] = (size, _fingerprint(PHOTOS / name))
        return kept[1]


def _for_tv(data):
    """A library photo's bytes as they go to the TV: scaled by WHITE."""
    if not WHITE:
        return data
    import io
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as image:
            keep = {k: image.info[k] for k in ("icc_profile", "exif") if image.info.get(k)}
            rgb = image.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise OSError(f"could not read the photo: {exc}") from None
    table = [round(i * w / 255) for w in WHITE for i in range(256)]
    out = io.BytesIO()
    rgb.point(table).save(out, "JPEG", quality=95, **keep)
    return out.getvalue()


def _fingerprint(path):
    """A picture shrunk to 32 x 18 colours, for telling pictures apart."""
    from PIL import Image
    with Image.open(path) as image:
        image.draft("RGB", (480, 270))  # a JPEG decodes small, far faster
        return image.convert("RGB").resize((32, 18), Image.BOX).tobytes()


def _difference(a, b):
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


class _Halt(Exception):
    pass


TELEVISION = TV()
