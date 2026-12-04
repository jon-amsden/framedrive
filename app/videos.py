"""Videos: the household's own video library, watched on the TV like YouTube.

The videos live on another machine, in a library app that downloads and keeps
them (channels of videos in an order a parent chose, each one checked by a
parent before it can be seen). That app offers a small read-only "player"
service for screens like this one, at FRAMEDRIVE_VIDEOS, which answers:

    GET  <base>/channels                          the channels to show
    GET  <base>/channels/<id>                     one channel: its videos in order, its playlists
    GET  <base>/file/<video>.mp4                  a video (ranges, so it can be scrubbed)
    GET  <base>/picture/<video>.jpg               its picture
    POST <base>/channels/<id>/videos/<video>/watched   {"watched": true|false}

It lists only what a parent has allowed on the TV, and serves nothing else.
This module passes those through to the page (which cannot reach the library
itself: the TV's copy is on this Pi, and a phone may not trust the library's
certificate), and keeps, on this Pi, where each video was stopped, so it can
carry on from there.

FRAMEDRIVE_VIDEOS_CA names the certificate authority the library's https
address is signed by, when that is not one the Pi already trusts.
"""

import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = (os.environ.get("FRAMEDRIVE_VIDEOS") or "").strip().rstrip("/")
CA = (os.environ.get("FRAMEDRIVE_VIDEOS_CA") or "").strip()
ENABLED = bool(BASE)

DATA = Path(os.environ.get("FRAMEDRIVE_DATA") or "/var/lib/framedrive")
FILE = DATA / "videos.json"  # where each video was stopped
KEEP_PLACES = 300  # stopping places remembered, newest kept
TIMEOUT = 15  # seconds to wait for the library
CHUNK = 256 * 1024  # bytes passed on at a time while a video streams

VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_lock = threading.Lock()
_cache = {}  # path -> (fetched at, reply), for the lists only
CACHE_SECONDS = 20


class VideoError(Exception):
    """The library could not be reached, or said no; the message is for the screen."""


def _context():
    context = ssl.create_default_context()
    if CA:
        try:
            context.load_verify_locations(cafile=CA)
        except (OSError, ssl.SSLError) as exc:
            raise VideoError(f"Cannot read the library's certificate ({CA}): {exc}") from exc
    return context


def _open(path, method="GET", body=None, headers=None):
    if not ENABLED:
        raise VideoError("No video library is set up (FRAMEDRIVE_VIDEOS).")
    request = urllib.request.Request(
        BASE + path, method=method, data=body,
        headers={"User-Agent": "FrameDrive", **(headers or {})})
    try:
        return urllib.request.urlopen(request, timeout=TIMEOUT, context=_context())
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise VideoError("That is not in the video library any more.") from exc
        raise VideoError(f"The video library answered {exc.code}.") from exc
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise VideoError(f"Cannot reach the video library: {reason}") from exc


def _json(path):
    now = time.time()
    with _lock:
        hit = _cache.get(path)
    if hit and now - hit[0] < CACHE_SECONDS:
        return hit[1]
    with _open(path) as response:
        try:
            reply = json.loads(response.read())
        except ValueError as exc:
            raise VideoError("The video library sent something unreadable.") from exc
    with _lock:
        _cache[path] = (now, reply)
    return reply


def _forget_lists():
    with _lock:
        _cache.clear()


def check_id(video_id):
    if not VIDEO_ID.match(video_id or ""):
        raise VideoError("Not a video.")
    return video_id


# --------------------------------------------------------------------------- stopping places

def _places():
    try:
        places = json.loads(FILE.read_text())
        return places if isinstance(places, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_places(places):
    newest = sorted(places.items(), key=lambda kv: kv[1].get("when", 0), reverse=True)[:KEEP_PLACES]
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(newest)))
    tmp.replace(FILE)


def stopped_at(channel_id, video_id, seconds, length):
    """Remember where a video was stopped. Near its end counts as finished:
    the place is forgotten (it starts from the top next time)."""
    check_id(video_id)
    seconds = max(0.0, float(seconds))
    length = max(0.0, float(length or 0))
    with _lock:
        places = _places()
        if length and length - seconds < min(20.0, length * 0.1):  # the credits, or near enough
            places.pop(video_id, None)
        elif seconds >= 5:
            places[video_id] = {"at": round(seconds, 1), "length": round(length, 1),
                                "channel": int(channel_id), "when": time.time()}
        _save_places(places)


# --------------------------------------------------------------------------- what the page asks for

def _video(v, channel_id, places):
    place = places.get(v["id"], {})
    return {
        "id": v["id"], "title": v.get("title") or "", "duration": v.get("duration") or 0,
        "from": v.get("channel") or "", "watched": bool(v.get("watched")),
        "channel": channel_id, "at": place.get("at", 0),
    }


def channels():
    """The home screen: the channels, and the videos stopped part way through."""
    reply = _json("/channels")
    places = _places()
    shown = []
    for c in reply.get("channels", []):
        shown.append({
            "id": int(c["id"]), "name": c.get("name") or "", "videos": c.get("videos", 0),
            "unwatched": c.get("unwatched", 0), "picture": c.get("picture_video"),
        })
    # Carry on watching: newest stopped first, only those still in a shown channel.
    known = {c["id"] for c in shown}
    going = sorted(((vid, p) for vid, p in places.items() if p.get("channel") in known),
                   key=lambda kv: kv[1].get("when", 0), reverse=True)[:8]
    carry_on = []
    for vid, place in going:
        try:
            channel = channel_videos(place["channel"])
        except VideoError:
            continue
        found = next((v for v in channel["videos"] if v["id"] == vid), None)
        if found:
            carry_on.append({**found, "channel_name": channel["name"]})
    return {"channels": shown, "carry_on": carry_on}


def channel_videos(channel_id):
    reply = _json(f"/channels/{int(channel_id)}")
    places = _places()
    videos = [_video(v, int(channel_id), places) for v in reply.get("videos", [])]
    ids = {v["id"] for v in videos}
    playlists = [{"id": p["id"], "name": p.get("name") or "",
                  "videos": [v for v in p.get("videos", []) if v in ids]}
                 for p in reply.get("playlists", [])]
    return {"id": int(channel_id), "name": reply.get("name") or "", "videos": videos,
            "playlists": [p for p in playlists if p["videos"]]}


def set_watched(channel_id, video_id, watched=True):
    check_id(video_id)
    body = json.dumps({"watched": bool(watched)}).encode()
    with _open(f"/channels/{int(channel_id)}/videos/{video_id}/watched", "POST", body,
               {"Content-Type": "application/json"}) as response:
        response.read()
    _forget_lists()


def stream(kind, video_id, range_header=None):
    """Open a video ("file") or its picture ("picture") at the library, passing
    the page's Range on. Returns (status, headers, chunks)."""
    check_id(video_id)
    path = f"/file/{video_id}.mp4" if kind == "file" else f"/picture/{urllib.parse.quote(video_id)}.jpg"
    response = _open(path, headers={"Range": range_header} if range_header else None)
    headers = {name: response.headers[name]
               for name in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges",
                            "Last-Modified", "ETag")
               if response.headers.get(name)}

    def chunks():
        try:
            while True:
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                yield chunk
        finally:
            response.close()

    return response.status, headers, chunks()
