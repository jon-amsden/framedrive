#!/usr/bin/env python3
"""FrameDrive web UI.

The page shown on the TV screen (over HDMI, steered by the TV's remote) and to
any browser on the network: the picture library, the collections to add
pictures from, the bus map and the weather. Pictures in the library are put
on the TV for Art Mode over the TV's network service (tvart.py); this process
runs as an unprivileged user.

Every picture is kept twice:

  masters/   the picture as it arrived (upright, sRGB, capped in size)
  photos/    what the TV gets: rendered from the master at exactly the
             display's resolution, so they fill the screen without a mat

"Framing" (which part of the master shows, and how far it is zoomed) can be
changed at any time; the photo is simply rendered again from its master.
"""

import hashlib
import hmac
import io
import json
import math
import os
import re
import shutil
import socket
import tempfile
import threading
import time
import unicodedata
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_from_directory
from PIL import Image, ImageOps

import albums
import buses
import ecobee
import health
import home
import places
import planes
import radar
import sky
import sources
import traffic
import transit
import tvart
import videos
import weather

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIC = True
except Exception:
    HEIC = False

MIB = 1024 * 1024


def parse_display(text):
    match = re.fullmatch(r"\s*(\d{3,5})\s*[xX×]\s*(\d{3,5})\s*", text or "")
    return (int(match[1]), int(match[2])) if match else (3840, 2160)


DATA = Path(os.environ.get("FRAMEDRIVE_DATA") or "/var/lib/framedrive")
PORT = int(os.environ.get("FRAMEDRIVE_PORT") or 80)
PASSWORD = os.environ.get("FRAMEDRIVE_PASSWORD") or ""
# The panel's resolution. Every photo sent to the TV is exactly this size.
DISPLAY_W, DISPLAY_H = parse_display(os.environ.get("FRAMEDRIVE_DISPLAY"))
DISPLAY_ASPECT = DISPLAY_W / DISPLAY_H

PHOTOS = DATA / "photos"
THUMBS = DATA / "thumbs"
MASTERS = DATA / "masters"
PREVIEWS = DATA / "previews"
META = DATA / "meta"
TMP = DATA / "tmp"
POWER_REQUEST = DATA / "power-request"

MIN_FREE_BYTES = 200 * MIB

# Masters keep some resolution in reserve so a zoomed-in crop is still sharp.
MASTER_EDGE = max(DISPLAY_W, DISPLAY_H) * 3 // 2
PREVIEW_EDGE = 1600  # what the framing editor shows in the browser
THUMB_EDGE = 480
MAX_ZOOM = 8.0

NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}\.jpg$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

Image.MAX_IMAGE_PIXELS = 150_000_000
# Memory is the scarce thing on a 1 GB Pi: a decoded picture takes 3 bytes per
# pixel. JPEGs can be decoded at a half, quarter or eighth of their size, and
# above FULL_DECODE_PIXELS they are, even if that leaves less detail in reserve
# for zooming in. Other formats must be loaded whole, so they are capped.
FULL_DECODE_PIXELS = 40_000_000
MAX_UNSCALED_PIXELS = 60_000_000

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 200 * MIB

# Decoding a phone photo takes ~150 MB. One at a time keeps a 1 GB Pi comfortable.
PROCESS_LOCK = threading.Lock()

STATIC = Path(__file__).resolve().parent / "static"


def static_version():
    """Changes whenever the page's files do, so browsers never mix old and new."""
    seen = hashlib.sha1()
    for path in sorted(STATIC.iterdir()):
        if path.is_file():
            seen.update(path.name.encode() + path.read_bytes())
    return seen.hexdigest()[:10]


VERSION = static_version()


class BadImage(Exception):
    pass


class DriveFull(Exception):
    pass


# --- Pictures ----------------------------------------------------------------


def to_srgb(im):
    """Flatten transparency and convert wide-gamut (e.g. iPhone P3) pixels to sRGB."""
    if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
        rgba = im.convert("RGBA")
        flat = Image.new("RGB", rgba.size, (0, 0, 0))
        flat.paste(rgba, mask=rgba.getchannel("A"))
        flat.info["icc_profile"] = im.info.get("icc_profile")
        im = flat
    icc = im.info.get("icc_profile")
    if icc and im.mode in ("RGB", "CMYK", "L"):
        try:
            from PIL import ImageCms

            src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            srgb = ImageCms.createProfile("sRGB")
            if im.mode == "RGB":
                ImageCms.profileToProfile(im, src, srgb, inPlace=True)  # no second copy
            else:
                im = ImageCms.profileToProfile(im, src, srgb, outputMode="RGB")
        except Exception:
            pass  # unreadable profile: keep the pixels as they are
    return im if im.mode == "RGB" else im.convert("RGB")


def load_master(stream, filename=""):
    """Read an incoming picture as an upright sRGB image no larger than MASTER_EDGE."""
    try:
        with Image.open(stream) as src:
            if src.format == "JPEG":
                # Ask the decoder for the smallest version that is still at least
                # `edge` on its long side.
                big = src.width * src.height > FULL_DECODE_PIXELS
                edge = max(DISPLAY_W, DISPLAY_H) if big else MASTER_EDGE
                scale = edge / max(src.size)
                src.draft("RGB", (int(src.width * scale), int(src.height * scale)))
            elif src.width * src.height > MAX_UNSCALED_PIXELS:
                raise BadImage("That picture is too large for this Pi to convert")
            # Shrink before anything else, so every later step works on less.
            src.thumbnail((MASTER_EDGE, MASTER_EDGE), Image.LANCZOS)  # only ever shrinks
            im = to_srgb(ImageOps.exif_transpose(src))
    except BadImage:
        raise
    except Exception as exc:
        if not HEIC and filename.lower().endswith((".heic", ".heif")):
            raise BadImage(
                "HEIC photos are not supported on this Pi. Export as JPEG first."
            ) from exc
        raise BadImage("Could not read this file as an image") from exc
    if min(im.size) < 16:
        raise BadImage("That picture is too small to use")
    return im


def encode(im, quality):
    # Baseline (not progressive) JPEG: the format Samsung TVs read most reliably.
    out = io.BytesIO()
    im.save(out, "JPEG", quality=quality, progressive=False)
    return out.getvalue()


def shrunk(im, edge, quality):
    small = im.copy()
    small.thumbnail((edge, edge))
    return encode(small, quality)


# --- Framing -----------------------------------------------------------------
#
# A frame says which part of the master the display shows:
#   zoom   1.0 = the picture just covers the screen ("fill"). Smaller values
#          zoom out until the whole picture is visible, with background colour
#          on two sides; larger values zoom in.
#   cx, cy the point of the picture (0..1) at the centre of the screen
#   bg     background colour for any part of the screen the picture leaves bare
# The browser's framing editor uses the same arithmetic (see app.js).


def view_size(aspect, zoom):
    """Width and height of the visible window, as fractions of the picture."""
    return (
        min(1.0, DISPLAY_ASPECT / aspect) / zoom,
        min(1.0, aspect / DISPLAY_ASPECT) / zoom,
    )


def number(value, default):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) else default


def normalize_frame(raw, size):
    raw = raw if isinstance(raw, dict) else {}
    aspect = size[0] / size[1]
    whole = min(DISPLAY_ASPECT / aspect, aspect / DISPLAY_ASPECT)  # zoom showing everything
    zoom = whole if raw.get("mode") == "fit" else number(raw.get("zoom"), 1.0)
    zoom = min(max(zoom, whole), MAX_ZOOM)
    view_w, view_h = view_size(aspect, zoom)

    def centre(value, view):
        # An axis the picture does not cover is always centred.
        if view >= 1:
            return 0.5
        return min(max(number(value, 0.5), view / 2), 1 - view / 2)

    bg = raw.get("bg")
    return {
        "cx": centre(raw.get("cx"), view_w),
        "cy": centre(raw.get("cy"), view_h),
        "zoom": zoom,
        "bg": bg if isinstance(bg, str) and COLOR_RE.match(bg) else "#000000",
    }


def render(im, frame):
    """The master as the display will show it: exactly DISPLAY_W x DISPLAY_H."""
    width, height = im.size
    view_w, view_h = view_size(width / height, frame["zoom"])
    x0, y0 = frame["cx"] - view_w / 2, frame["cy"] - view_h / 2
    left, right = max(0.0, x0), min(1.0, x0 + view_w)
    top, bottom = max(0.0, y0), min(1.0, y0 + view_h)

    dx0 = round((left - x0) / view_w * DISPLAY_W)
    dx1 = max(dx0 + 1, round((right - x0) / view_w * DISPLAY_W))
    dy0 = round((top - y0) / view_h * DISPLAY_H)
    dy1 = max(dy0 + 1, round((bottom - y0) / view_h * DISPLAY_H))

    # Crop and resample in one step, straight from the master's pixels.
    piece = im.resize(
        (dx1 - dx0, dy1 - dy0),
        Image.LANCZOS,
        box=(left * width, top * height, right * width, bottom * height),
    )
    if piece.size == (DISPLAY_W, DISPLAY_H):
        return piece
    canvas = Image.new("RGB", (DISPLAY_W, DISPLAY_H), frame["bg"])
    canvas.paste(piece, (dx0, dy0))
    return canvas


# --- Library -----------------------------------------------------------------


def atomic_write(path, data):
    """Write via a temp file so the sync helper never sees a half-written photo."""
    fd, tmp = tempfile.mkstemp(dir=TMP)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def remove(path):
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


def library():
    items = []
    with os.scandir(PHOTOS) as entries:
        for entry in entries:
            if NAME_RE.match(entry.name) and entry.is_file(follow_symlinks=False):
                st = entry.stat(follow_symlinks=False)
                items.append({"name": entry.name, "size": st.st_size, "mtime": st.st_mtime})
    items.sort(key=lambda p: (-p["mtime"], p["name"]))
    return items


def read_meta(name):
    """Framing and master of a photo, or None for one copied in by hand."""
    try:
        meta = json.loads((META / f"{name}.json").read_text())
    except (OSError, ValueError):
        return None
    master = meta.get("master") if isinstance(meta, dict) else None
    if not isinstance(master, str) or not NAME_RE.match(master) or not (MASTERS / master).is_file():
        return None
    return meta


def enough_room(incoming):
    """Is there SD card space for `incoming` more bytes?"""
    return shutil.disk_usage(DATA).free - incoming > MIN_FREE_BYTES


def label_stem(label):
    ascii_label = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode()
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", ascii_label).strip("-")[:60].strip("-")
    return stem or "photo"


def digest(data):
    return hashlib.sha1(data).hexdigest()[:8]


def write_photo(im, stem, frame, master_name, master_bytes=None, replacing=None):
    """Render `im` with `frame` and store it. Returns (name, was_already_there).

    The name contains a hash of the rendered pixels, so a re-framed photo gets a
    new name and the TV gets it as a different picture.
    """
    shown = render(im, frame)
    data = encode(shown, 90)
    name = f"{stem}-{digest(data)}.jpg"
    duplicate = (PHOTOS / name).exists()
    if not enough_room(len(data) + len(master_bytes or b"")):
        raise DriveFull("The Pi's SD card is full. Delete some photos first.")

    if master_bytes is not None and not (MASTERS / master_name).exists():
        atomic_write(MASTERS / master_name, master_bytes)
        atomic_write(PREVIEWS / master_name, shrunk(im, PREVIEW_EDGE, 82))
    atomic_write(PHOTOS / name, data)
    atomic_write(THUMBS / name, shrunk(shown, THUMB_EDGE, 80))
    meta = {"master": master_name, "width": im.width, "height": im.height, **frame}
    atomic_write(META / f"{name}.json", json.dumps(meta).encode())
    return name, duplicate


def add_picture(im, label, raw_frame):
    """Add a newly arrived picture to the library."""
    stem = label_stem(label)
    master_bytes = encode(im, 92)
    master_name = f"{stem}-{digest(master_bytes)}.jpg"
    frame = normalize_frame(raw_frame, im.size)
    return write_photo(im, stem, frame, master_name, master_bytes)


def delete_photo(name):
    albums.forget([name])
    meta = read_meta(name)
    removed = remove(PHOTOS / name)
    remove(THUMBS / name)
    remove(META / f"{name}.json")
    if meta:
        master = meta["master"]
        still_used = any(
            (read_meta(path.name[: -len(".json")]) or {}).get("master") == master
            for path in META.glob("*.json")
        )
        if not still_used:
            remove(MASTERS / master)
            remove(PREVIEWS / master)
    return removed


# --- Web ---------------------------------------------------------------------


def from_this_pi():
    """Is the request from the Pi itself, i.e. the page on the TV screen?"""
    return request.remote_addr in ("127.0.0.1", "::1")


@app.before_request
def guard():
    # The TV screen cannot type a password, and whoever holds the remote is in
    # the room anyway.
    if PASSWORD and not from_this_pi():
        auth = request.authorization
        supplied = (auth.password or "") if auth else ""
        if not hmac.compare_digest(supplied.encode(), PASSWORD.encode()):
            return Response(
                "Password required",
                401,
                {"WWW-Authenticate": 'Basic realm="FrameDrive", charset="UTF-8"'},
            )
    # Browsers cannot send this header cross-site without a CORS preflight, which
    # we never approve, so another web page cannot delete or push photos for you.
    # (A sent thermostat reading must be JSON from one known address instead.)
    if (request.method not in ("GET", "HEAD") and request.path != "/api/thermostat"
            and request.headers.get("X-FrameDrive") != "1"):
        return jsonify(error="Missing X-FrameDrive header"), 403
    return None


@app.errorhandler(413)
def too_large(_):
    return jsonify(error="That file is too large (200 MB limit)"), 413


@app.errorhandler(BadImage)
def bad_image(exc):
    return jsonify(error=str(exc)), 415


@app.errorhandler(DriveFull)
def drive_full(exc):
    return jsonify(error=str(exc)), 507


@app.errorhandler(albums.AlbumError)
def album_error(exc):
    return jsonify(error=str(exc)), 400


@app.errorhandler(sources.SourceError)
def source_error(exc):
    return jsonify(error=str(exc)), 502


@app.after_request
def tell_the_tv(response):
    """Anything that changes the library is a reason to look at the TV now."""
    if (request.method == "POST" and response.status_code < 400
            and not request.path.startswith(("/api/tv/", "/api/thermostat", "/api/videos"))):
        tvart.TELEVISION.kick()
    return response


@app.get("/")
def index():
    page = (STATIC / "index.html").read_text().replace("{{v}}", VERSION)
    return Response(page, mimetype="text/html", headers={"Cache-Control": "no-cache"})


_address = {"at": 0.0, "value": None}


def address():
    """Where other devices on the network find this page, to show on the TV."""
    if time.time() - _address["at"] > 60:
        suffix = "" if PORT == 80 else f":{PORT}"
        ip = ""
        try:
            # Picks the outgoing network interface; nothing is actually sent.
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(("192.0.2.1", 9))
                ip = probe.getsockname()[0]
        except OSError:
            pass
        name = socket.gethostname().split(".")[0]
        _address["value"] = {
            "name": f"http://{name}.local{suffix}" if name else "",
            "ip": f"http://{ip}{suffix}" if ip and not ip.startswith("127.") else "",
        }
        _address["at"] = time.time()
    return _address["value"]


@app.get("/api/state")
def state():
    photos = library()
    try:
        collections = albums.snapshot()
    except albums.AlbumError as exc:
        collections = {"collections": [], "on_tv": None, "error": str(exc)}
    wanted = albums.wanted()
    for p in photos:
        p["on_tv"] = tvart.TELEVISION.photo_state(p["name"], p["size"], wanted)
    return jsonify(
        photos=photos,
        collections=collections,
        used=sum(p["size"] for p in photos),
        free=max(0, shutil.disk_usage(DATA).free - MIN_FREE_BYTES),
        tv=tvart.TELEVISION.summary(),
        buses=buses.ENABLED,
        weather=weather.ENABLED,
        thermostat=ecobee.ENABLED,
        videos=videos.ENABLED,
        traffic=traffic.TRAFFIC.state(),
        planes=planes.PLANES.state(),
        alerts=[{"name": a["name"], "colour": a["colour"]} for a in weather.alerts()],
        heic=HEIC,
        display={"width": DISPLAY_W, "height": DISPLAY_H},
        version=VERSION,
        address=address(),
        screen=screen(),
    )


REST_MINUTES = float(os.environ.get("FRAMEDRIVE_REST_MINUTES") or 10)  # 0: never


def screen():
    """For the TV's copy of the page: whether the TV is showing the Pi (None if
    unknown), and how long untouched before the page rests and stops fetching."""
    try:
        showing = json.loads(tvart.REMOTE_STATE.read_text())["showing"] is True
    except (OSError, ValueError, KeyError, TypeError):
        showing = None
    return {"showing": showing, "rest_minutes": REST_MINUTES}


def frame_from_form(text):
    try:
        return json.loads(text) if text else {}
    except ValueError:
        return {}


@app.post("/api/upload")
def upload():
    upload_file = request.files.get("file")
    if upload_file is None or not upload_file.filename:
        return jsonify(error="No file was sent"), 400
    with PROCESS_LOCK:
        im = load_master(upload_file.stream, upload_file.filename)
        name, duplicate = add_picture(
            im, Path(upload_file.filename).stem, frame_from_form(request.form.get("frame"))
        )
    albums.add_new(name, request.form.get("collection"))
    return jsonify(name=name, duplicate=duplicate)


@app.get("/api/photo/<name>/frame")
def get_frame(name):
    """What the framing editor needs to show a photo."""
    if not NAME_RE.match(name) or not (PHOTOS / name).is_file():
        return jsonify(error="Not found"), 404
    meta = read_meta(name)
    if meta:
        return jsonify(
            image=f"/preview/{meta['master']}",
            width=meta.get("width", 0),
            height=meta.get("height", 0),
            frame=normalize_frame(meta, (meta.get("width") or 1, meta.get("height") or 1)),
        )
    # Copied in by hand: the photo is its own master and has no framing yet.
    try:
        with Image.open(PHOTOS / name) as im:
            width, height = im.size
    except Exception:
        return jsonify(error="Unreadable photo"), 404
    return jsonify(image=f"/photo/{name}", width=width, height=height, frame=None)


@app.post("/api/photo/<name>/frame")
def set_frame(name):
    """Render a photo again from its master with new framing."""
    if not NAME_RE.match(name) or not (PHOTOS / name).is_file():
        return jsonify(error="Not found"), 404
    raw_frame = (request.get_json(silent=True) or {}).get("frame")
    with PROCESS_LOCK:
        meta = read_meta(name)
        master_name = meta["master"] if meta else name
        master_bytes = None if meta else (PHOTOS / name).read_bytes()
        try:
            with Image.open(MASTERS / master_name if meta else PHOTOS / name) as src:
                src.load()
                im = src if src.mode == "RGB" else src.convert("RGB")
        except Exception as exc:
            raise BadImage("This photo can no longer be read") from exc
        stem = re.sub(r"-[0-9a-f]{8}$", "", name[: -len(".jpg")])
        new_name, _ = write_photo(
            im, stem, normalize_frame(raw_frame, im.size), master_name, master_bytes, replacing=name
        )
        if new_name != name:
            albums.renamed(name, new_name)
            remove(PHOTOS / name)
            remove(THUMBS / name)
            remove(META / f"{name}.json")
    return jsonify(name=new_name)


@app.post("/api/delete")
def delete():
    names = (request.get_json(silent=True) or {}).get("names")
    if not isinstance(names, list) or not all(
        isinstance(n, str) and NAME_RE.match(n) for n in names
    ):
        return jsonify(error="Expected a list of photo names"), 400
    with PROCESS_LOCK:
        removed = sum(delete_photo(name) for name in names)
    tvart.TELEVISION.kick()
    return jsonify(removed=removed)


@app.post("/api/collections")
def collections_change():
    """Make, rename, delete or fill a collection, or put one on the TV."""
    body = request.get_json(silent=True) or {}
    action, cid = body.get("do"), body.get("id")
    names = body.get("names") or []
    if not isinstance(names, list) or not all(isinstance(n, str) and NAME_RE.match(n) for n in names):
        return jsonify(error="Expected a list of photo names"), 400
    if action == "create":
        cid = albums.create(body.get("name"))
    elif not isinstance(cid, str):
        return jsonify(error="Which collection?"), 400
    elif action == "rename":
        albums.rename(cid, body.get("name"))
    elif action == "delete":
        albums.delete(cid)
    elif action == "tv":
        albums.put_on_tv(cid)
    elif action == "add":
        albums.change(cid, add=names)
    elif action == "remove":
        albums.change(cid, remove=names)
    else:
        return jsonify(error="Unknown change"), 400
    tvart.TELEVISION.kick()
    return jsonify(id=cid, collections=albums.snapshot())


@app.post("/api/sync")
def sync():
    """Look at the TV now, rather than at the next regular look."""
    tvart.TELEVISION.kick()
    return jsonify(ok=True)


# --- The TV's own pictures -----------------------------------------------------

TV_ID_RE = re.compile(r"^MY_F\d{1,6}$")


@app.errorhandler(tvart.TVError)
def tv_error(exc):
    return jsonify(error=f"The TV did not answer: {exc}"), 502


@app.errorhandler(OSError)
def unreachable(exc):
    if request.path.startswith(("/api/tv/", "/tv-thumb/")):
        return jsonify(error="Can't reach the TV. Is it on?"), 502
    raise exc


@app.get("/api/tv/pictures")
def tv_pictures():
    """Everything in My Photos on the TV, and which one Art Mode has chosen."""
    rows = tvart.TELEVISION.contents(fresh=request.args.get("fresh") == "1")
    return jsonify(pictures=rows, showing=tvart.TELEVISION.summary()["showing"])


@app.get("/tv-thumb/<content_id>.jpg")
def tv_thumb(content_id):
    data = tvart.TELEVISION.thumbnail(content_id) if TV_ID_RE.match(content_id) else None
    if not data:
        return jsonify(error="Not found"), 404
    return Response(data, mimetype="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


def tv_ids():
    body = request.get_json(silent=True) or {}
    ids = body.get("ids")
    if isinstance(body.get("name"), str) and NAME_RE.match(body["name"]):
        mine = tvart.TELEVISION.content_id(body["name"])
        ids = [mine] if mine else []
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and TV_ID_RE.match(i) for i in ids):
        return None
    return ids


@app.post("/api/tv/show")
def tv_show():
    """Make Art Mode show a picture the TV holds."""
    ids = tv_ids()
    if not ids:
        return jsonify(error="That picture is not on the TV"), 400
    tvart.TELEVISION.show(ids[0])
    return jsonify(ok=True)


@app.post("/api/tv/delete")
def tv_delete():
    """Remove pictures from the TV. A library photo removed this way stays in
    the library but leaves the collection on the TV, so it is not sent again."""
    ids = tv_ids()
    if not ids:
        return jsonify(error="Expected pictures that are on the TV"), 400
    names = {row["id"]: row["name"] for row in tvart.TELEVISION.contents() if row["name"]}
    albums.take_off_tv([names[i] for i in ids if names.get(i)])
    tvart.TELEVISION.delete(ids)
    return jsonify(removed=len(ids))


@app.get("/buses.jpg")
def bus_map():
    """The bus map as it is now, drawn for the screen that asks."""
    size = buses.SIZES[1] if request.args.get("size") == "4k" else (
        transit.screen_size(request.args.get("w"), request.args.get("h")) or buses.SIZES[0])
    try:
        picture = buses.BUSES.picture(size)
    except buses.BusError as exc:
        return jsonify(error=str(exc)), 503
    return Response(picture, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/weather")
def weather_now():
    try:
        return jsonify({**weather.forecast(), "alerts": weather.alerts(), "radar": radar.ENABLED})
    except weather.WeatherError as exc:
        return jsonify(error=str(exc)), 503


@app.get("/api/sky")
def sky_now():
    """What can be seen at a moment (now, or ?at= seconds), and the space station's passes."""
    try:
        at = float(request.args["at"]) if request.args.get("at") else None
    except ValueError:
        at = None
    try:
        report = sky.SKY.report(at)
    except sky.SkyError as exc:
        return jsonify(error=str(exc)), 503
    report["cloud"] = weather.cloud_at(report["at"])
    return jsonify(report)


@app.get("/api/thermostat")
def thermostat_now():
    try:
        return jsonify(ecobee.THERMOSTAT.report())
    except ecobee.ThermostatError as exc:
        return jsonify(error=str(exc)), 503


@app.post("/api/thermostat")
def thermostat_sent():
    # The connection's own address: no proxy is in front, so no header about it is believed.
    if not ecobee.PUSH_FROM or request.remote_addr != ecobee.PUSH_FROM:
        return jsonify(error="Readings are not accepted from this address"), 403
    # Another web page cannot send this type without a CORS preflight, which we never approve.
    if not request.is_json:
        return jsonify(error="Send the reading as application/json"), 400
    if (request.content_length or 0) > ecobee.PUSH_BYTES:
        return jsonify(error="Not a reading: too long"), 400
    try:
        reading = ecobee.parse_push(request.get_data())
    except ValueError as exc:
        return jsonify(error=f"Not a reading: {exc}"), 400
    ecobee.THERMOSTAT.push(reading)
    return jsonify(ok=True)


@app.errorhandler(radar.RadarError)
def radar_error(exc):
    return jsonify(error=str(exc)), 503


@app.get("/api/radar")
def radar_listing():
    """The times of the radar frames to loop, and where the place is on the map."""
    return jsonify(radar.RADAR.listing(request.args.get("kind", "rain")))


@app.get("/radar/base.png")
def radar_base():
    return Response(radar.RADAR.base(), mimetype="image/png", headers={"Cache-Control": "private, max-age=86400"})


@app.get("/radar/frame.png")
def radar_frame():
    data = radar.RADAR.frame(request.args.get("kind", "rain"), request.args.get("t", ""))
    return Response(data, mimetype="image/png", headers={"Cache-Control": "private, max-age=3600"})


@app.get("/radar/legend.png")
def radar_legend():
    data = radar.RADAR.legend(request.args.get("kind", "rain"))
    return Response(data, mimetype="image/png", headers={"Cache-Control": "private, max-age=86400"})


@app.get("/traffic.jpg")
def traffic_map():
    """The traffic map at one of its three scales, as it is now."""
    try:
        picture = traffic.TRAFFIC.picture(request.args.get("view", "city"),
                                          transit.screen_size(request.args.get("w"), request.args.get("h")) or traffic.SIZE)
    except traffic.TrafficError as exc:
        return jsonify(error=str(exc)), 503
    return Response(picture, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/planes.jpg")
def planes_map():
    """The planes around home, as they are now."""
    try:
        picture = planes.PLANES.picture(transit.screen_size(request.args.get("w"), request.args.get("h")) or planes.SIZE)
    except planes.PlaneError as exc:
        return jsonify(error=str(exc)), 503
    return Response(picture, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/places")
def places_board():
    """Your places, and whether each is open by the Pi's clock."""
    return jsonify(places=places.board(), google=places.google_state())


@app.post("/api/places")
def places_save():
    wanted = (request.get_json(silent=True) or {}).get("places")
    if not isinstance(wanted, list) or not all(isinstance(p, dict) for p in wanted):
        return jsonify(error="Expected a list of places"), 400
    places.save(wanted)
    return jsonify(places=places.board(), google=places.google_state())


@app.post("/api/places/search")
def places_search():
    """Places that match words typed on the Places screen, to choose one to add."""
    return jsonify(found=places.search((request.get_json(silent=True) or {}).get("q")))


@app.post("/api/places/add")
def places_add():
    body = request.get_json(silent=True) or {}
    places.add(body.get("name"), body.get("address"))
    return jsonify(places=places.board(), google=places.google_state())


@app.post("/api/places/remove")
def places_remove():
    body = request.get_json(silent=True) or {}
    places.remove(str(body.get("name") or ""), str(body.get("find") or ""))
    return jsonify(places=places.board(), google=places.google_state())


@app.post("/api/places/refresh")
def places_refresh():
    body = request.get_json(silent=True) or {}
    places.refresh(str(body.get("name") or ""), str(body.get("find") or ""))
    return jsonify(places=places.board(), google=places.google_state())


@app.get("/api/home")
def home_get():
    """Home, as the maps use it, or null if it was never set."""
    spot = home.get()
    fallback = [float(v) for v in re.split(r"[\s,]+", (os.environ.get("FRAMEDRIVE_WEATHER_PLACE") or "").strip()) if v][:2]
    return jsonify(home=spot, start=spot or (fallback if len(fallback) == 2 else None))


@app.get("/api/home/map.jpg")
def home_map():
    """Streets around a point, for moving the map onto home on the Settings screen."""
    try:
        picture = home.draw_map(request.args["lat"], request.args["lon"], request.args.get("km", 4))
    except (KeyError, ValueError):
        return jsonify(error="Expected lat, lon and km"), 400
    return Response(picture, mimetype="image/jpeg", headers={"Cache-Control": "max-age=3600"})


@app.post("/api/home")
def home_save():
    """Keep a new home, then restart so every screen uses it (systemd starts FrameDrive again)."""
    body = request.get_json(silent=True) or {}
    try:
        home.save(body.get("lat"), body.get("lon"))
    except (TypeError, ValueError) as exc:
        return jsonify(error=str(exc) or "Expected lat and lon"), 400
    threading.Timer(1.0, lambda: os._exit(3)).start()  # after this answer has gone out
    return jsonify(home=home.get(), restarting=True)


@app.get("/api/places/map.jpg")
def places_map():
    """A little map of home and one place, for the place's box."""
    picture = places.draw_map(request.args.get("name", ""), request.args.get("find", ""))
    return Response(picture, mimetype="image/jpeg", headers={"Cache-Control": "max-age=3600"})


@app.errorhandler(places.PlaceError)
def place_refused(exc):
    return jsonify(error=str(exc)), 400


@app.get("/api/videos")
def videos_home():
    """The video library's channels, and the videos stopped part way through."""
    return jsonify(videos.channels())


@app.get("/api/videos/<int:channel_id>")
def videos_channel(channel_id):
    """One channel: its videos in the order a parent chose, and its playlists."""
    return jsonify(videos.channel_videos(channel_id))


@app.post("/api/videos/<int:channel_id>/<video_id>/stopped")
def videos_stopped(channel_id, video_id):
    """Where a video was stopped (or reached the end), to carry on from there."""
    body = request.get_json(silent=True) or {}
    try:
        videos.stopped_at(channel_id, video_id, body.get("at", 0), body.get("length", 0))
    except (TypeError, ValueError):
        return jsonify(error="Expected at and length in seconds"), 400
    return jsonify(ok=True)


@app.post("/api/videos/<int:channel_id>/<video_id>/watched")
def videos_watched(channel_id, video_id):
    """Tell the library a video was watched to the end (or is to be watched again)."""
    videos.set_watched(channel_id, video_id, (request.get_json(silent=True) or {}).get("watched", True) is not False)
    return jsonify(ok=True)


@app.post("/api/videos/playing")
def videos_playing():
    """The TV's copy of the page says a video is playing: someone is watching,
    so the TV does not go back to Art Mode for want of a press of the remote."""
    if from_this_pi():
        tvart.TELEVISION.playing()
    return jsonify(ok=True)


@app.get("/videos/<kind>/<video_id>.<ext>")
def videos_file(kind, video_id, ext):
    """A video or its picture, passed on from the library as it arrives."""
    if (kind, ext) not in (("file", "mp4"), ("picture", "jpg")):
        return jsonify(error="Not found"), 404
    status, headers, chunks = videos.stream(kind, video_id, request.headers.get("Range"))
    headers["Cache-Control"] = "max-age=86400" if kind == "picture" else "no-store"
    return Response(chunks, status=status, headers=headers, direct_passthrough=True)


@app.errorhandler(videos.VideoError)
def video_refused(exc):
    return jsonify(error=str(exc)), 502


@app.get("/api/health")
def pi_health():
    """The Pi's own readings, now and over the last hours."""
    try:
        hours = float(request.args.get("hours", 1))
    except ValueError:
        hours = 1
    return jsonify(health.HEALTH.report(hours))


@app.get("/api/tv")
def tv_now():
    """What the TV is doing (off, Art Mode, the Pi's page, watching), for Home Assistant."""
    return jsonify(tvart.TELEVISION.now())


@app.post("/api/power")
def power():
    """Ask the root helper to shut the Pi down or restart it."""
    action = (request.get_json(silent=True) or {}).get("action")
    if action not in ("poweroff", "reboot"):
        return jsonify(error="Unknown action"), 400
    atomic_write(POWER_REQUEST, action.encode())
    return jsonify(ok=True)


@app.get("/photo/<name>")
def photo(name):
    if not NAME_RE.match(name):
        return jsonify(error="Not found"), 404
    return send_from_directory(PHOTOS, name, max_age=31536000)


def derived(folder, source_folder, name, edge, quality):
    """Serve a shrunken copy, making it first if it is missing."""
    if not NAME_RE.match(name):
        return jsonify(error="Not found"), 404
    if not (folder / name).exists() and (source_folder / name).is_file():
        with PROCESS_LOCK:
            try:
                with Image.open(source_folder / name) as im:
                    im.draft("RGB", (edge, edge))
                    atomic_write(folder / name, shrunk(im.convert("RGB"), edge, quality))
            except Exception:
                return jsonify(error="Unreadable photo"), 404
    return send_from_directory(folder, name, max_age=31536000)


@app.get("/thumb/<name>")
def thumb(name):
    return derived(THUMBS, PHOTOS, name, THUMB_EDGE, 80)


@app.get("/preview/<name>")
def preview(name):
    return derived(PREVIEWS, MASTERS, name, PREVIEW_EDGE, 82)


# --- Explore -----------------------------------------------------------------


@app.get("/api/explore/sources")
def explore_sources():
    return jsonify(
        sources=[
            {
                "id": key, "name": source["name"], "note": source["note"],
                "feeds": [
                    {"id": feed_id, "name": feed[0]}
                    for feed_id, feed in source.get("feeds", {}).items()
                ],
            }
            for key, source in sources.SOURCES.items()
        ]
    )


def page_number():
    page = request.args.get("page", "1")
    return min(int(page), 40) if page.isdigit() and int(page) > 0 else 1


@app.get("/api/explore/search")
def explore_search():
    query = " ".join(request.args.get("q", "").split())[:200]
    if not query:
        return jsonify(items=[], more=False)
    items, more = sources.search(request.args.get("source", ""), query, page_number())
    return jsonify(items=items, more=bool(more))


@app.get("/api/explore/suggest")
def explore_suggest():
    """Ways to finish what has been typed, for the on-screen keyboard."""
    prefix = " ".join(request.args.get("q", "").split())[:60]
    if len(prefix) < 2:
        return jsonify(words=[])
    try:
        return jsonify(words=sources.suggest(prefix))
    except sources.SourceError:
        return jsonify(words=[])  # suggestions are a nicety: no error to show


@app.get("/api/explore/feed")
def explore_feed():
    """A stream of pictures to browse without searching."""
    items, more = sources.feed(
        request.args.get("source", ""), request.args.get("feed", ""), page_number()
    )
    return jsonify(items=items, more=bool(more))


@app.get("/api/explore/aic-preview/<image_id>/<int:width>")
def explore_aic_preview(image_id, width):
    body, content_type = sources.aic_preview(image_id, width)
    return Response(body, mimetype=content_type, headers={"Cache-Control": "max-age=604800"})


@app.get("/api/explore/readable")
def explore_readable():
    """A copy of a collection's preview served from the Pi. Browsers will not
    let a page read the colours of a picture from another site, and the
    eyedropper needs to. The address is checked against DOWNLOAD_HOSTS."""
    body, content_type = sources.fetch_small(str(request.args.get("url", "")))
    return Response(body, mimetype=content_type, headers={"Cache-Control": "max-age=604800"})


@app.post("/api/explore/import")
def explore_import():
    """Download a picture from one of the open collections into the library."""
    body = request.get_json(silent=True) or {}
    found = sources.resolve(str(body.get("source", "")), str(body.get("id", "")))
    # Some collections offer a smaller copy for when the original is more than
    # the Pi can download or convert.
    urls = [url for url in (found["url"], found.get("fallback")) if url]
    for attempt, url in enumerate(urls):
        with tempfile.TemporaryFile(dir=TMP) as downloaded:
            try:
                sources.download(url, downloaded)
                downloaded.seek(0)
                with PROCESS_LOCK:
                    im = load_master(downloaded)
                    label = " ".join(filter(None, [found.get("creator"), found.get("title")]))
                    name, duplicate = add_picture(im, label, body.get("frame"))
                break
            except (sources.SourceError, BadImage):
                if attempt == len(urls) - 1:
                    raise
    wanted = body.get("collections")
    wanted = [str(c) for c in wanted] if isinstance(wanted, list) else body.get("collection")
    albums.add_new(name, wanted)
    return jsonify(name=name, duplicate=duplicate)


def main():
    for folder in (PHOTOS, THUMBS, MASTERS, PREVIEWS, META, TMP):
        folder.mkdir(parents=True, exist_ok=True)
    for stale in TMP.iterdir():  # leftovers from a power cut mid-upload
        if stale.is_file():
            stale.unlink()
    tvart.TELEVISION.start()
    health.HEALTH.start()
    weather.start()
    sky.SKY.start()
    ecobee.THERMOSTAT.start()
    places.start()
    try:
        from waitress import serve
    except ImportError:
        app.run(host="0.0.0.0", port=PORT, threaded=True)
    else:
        serve(app, host="0.0.0.0", port=PORT, threads=8, max_request_body_size=200 * MIB)


if __name__ == "__main__":
    main()
