"""Collections: named groups of library pictures, one of which is on the TV.

The library holds every picture; a collection is a list of some of them, and a
picture can be in any number of collections. Exactly one collection is on the
TV at a time: tvart.py keeps the TV's My Photos holding its pictures and no
others, so putting another collection on the TV swaps them over, and taking a
picture out of the collection on the TV takes it off the TV but keeps it here.

Kept in collections.json in the data folder. The first time, one collection is
made of every picture there is, and put on the TV: that is what the TV held.
"""

import json
import os
import secrets
import threading
from pathlib import Path

DATA = Path(os.environ.get("FRAMEDRIVE_DATA") or "/var/lib/framedrive")
FILE = DATA / "collections.json"
PHOTOS = DATA / "photos"
LONGEST_NAME = 40
MOST = 50  # collections


class AlbumError(Exception):
    """Why a change to the collections was refused, in words for the page."""


_lock = threading.Lock()
_state = None  # {"collections": [{"id", "name", "photos": [...]}], "on_tv": id}


def _library():
    try:
        with os.scandir(PHOTOS) as entries:
            return sorted(e.name for e in entries if e.name.endswith(".jpg") and e.is_file(follow_symlinks=False))
    except FileNotFoundError:
        return []


def _valid(saved):
    if not isinstance(saved, dict) or not isinstance(saved.get("collections"), list):
        return False
    ids = set()
    for c in saved["collections"]:
        if not (isinstance(c, dict) and isinstance(c.get("id"), str) and isinstance(c.get("name"), str)
                and isinstance(c.get("photos"), list) and all(isinstance(p, str) for p in c["photos"])):
            return False
        ids.add(c["id"])
    return saved.get("on_tv") in ids


def _loaded():
    """The collections (lock held), read once, or made the first time."""
    global _state
    if _state is None:
        try:
            saved = json.loads(FILE.read_text())
        except FileNotFoundError:
            saved = None
        except (OSError, ValueError):
            saved = False
        if saved is None:
            first = {"id": _new_id(), "name": "Collection 1", "photos": _library()}
            _state = {"collections": [first], "on_tv": first["id"]}
            _save()
        elif _valid(saved):
            _state = saved
        else:
            # Never guess at a damaged file: the TV would be changed to match the guess.
            raise AlbumError("collections.json in the data folder cannot be read")
    return _state


def _save():
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(_state))
    os.replace(tmp, FILE)


def _new_id():
    return secrets.token_hex(4)


def _find(state, cid):
    for c in state["collections"]:
        if c["id"] == cid:
            return c
    raise AlbumError("There is no such collection")


def _clean_name(name, state, cid=None):
    if not isinstance(name, str) or not name.strip():
        raise AlbumError("A collection needs a name")
    name = " ".join(name.split())[:LONGEST_NAME]
    if any(c["name"].lower() == name.lower() and c["id"] != cid for c in state["collections"]):
        raise AlbumError(f"There is already a collection called {name}")
    return name


# --- for the page and the TV

def snapshot():
    """What the page shows: every collection with its pictures, and which is on the TV."""
    with _lock:
        state = _loaded()
        return json.loads(json.dumps(state))


def wanted():
    """The names of the pictures that belong on the TV; None if that cannot be told
    (then the TV is left as it is)."""
    try:
        with _lock:
            state = _loaded()
            return set(_find(state, state["on_tv"])["photos"])
    except AlbumError:
        return None


# --- changes from the page

def create(name=None):
    with _lock:
        state = _loaded()
        if len(state["collections"]) >= MOST:
            raise AlbumError(f"There can be at most {MOST} collections")
        if not name:
            taken = {c["name"].lower() for c in state["collections"]}
            n = len(state["collections"]) + 1
            while f"collection {n}" in taken:
                n += 1
            name = f"Collection {n}"
        c = {"id": _new_id(), "name": _clean_name(name, state), "photos": []}
        state["collections"].append(c)
        _save()
        return c["id"]


def rename(cid, name):
    with _lock:
        state = _loaded()
        c = _find(state, cid)
        c["name"] = _clean_name(name, state, cid)
        _save()


def delete(cid):
    with _lock:
        state = _loaded()
        c = _find(state, cid)
        if state["on_tv"] == cid:
            raise AlbumError("This collection is on the TV. Put another one on the TV first.")
        state["collections"].remove(c)
        _save()


def put_on_tv(cid):
    with _lock:
        state = _loaded()
        _find(state, cid)
        state["on_tv"] = cid
        _save()


def change(cid, add=(), remove=()):
    """Put pictures in a collection, or take them out (they stay in the library)."""
    library = set(_library())
    with _lock:
        state = _loaded()
        c = _find(state, cid)
        gone = set(remove)
        kept = [p for p in c["photos"] if p not in gone]
        have = set(kept)
        kept += [p for p in add if p in library and p not in have and not have.add(p)]
        c["photos"] = kept
        _save()


def add_new(name, cids=None):
    """A picture just added to the library goes into the collections named (one
    id or a list), or, if none of them is left, the one on the TV, so it is sent there as before."""
    if isinstance(cids, str):
        cids = [cids]
    with _lock:
        state = _loaded()
        into = []
        for cid in cids or []:
            try:
                into.append(_find(state, cid))
            except AlbumError:
                pass
        if not into:
            into = [_find(state, state["on_tv"])]
        changed = False
        for c in into:
            if name not in c["photos"]:
                c["photos"].append(name)
                changed = True
        if changed:
            _save()


def renamed(old, new):
    """A picture was cropped again, and so has a new name."""
    if old == new:
        return
    with _lock:
        state = _loaded()
        for c in state["collections"]:
            c["photos"] = [new if p == old else p for p in c["photos"]]
            if c["photos"].count(new) > 1:
                c["photos"] = list(dict.fromkeys(c["photos"]))
        _save()


def forget(names):
    """Pictures deleted from the library leave every collection."""
    gone = set(names)
    with _lock:
        state = _loaded()
        for c in state["collections"]:
            c["photos"] = [p for p in c["photos"] if p not in gone]
        _save()


def take_off_tv(names):
    """Out of the collection on the TV (and so off the TV), but kept in the library."""
    gone = set(names)
    with _lock:
        state = _loaded()
        c = _find(state, state["on_tv"])
        c["photos"] = [p for p in c["photos"] if p not in gone]
        _save()
