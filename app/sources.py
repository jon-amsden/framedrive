"""Open image collections that FrameDrive can search and import from.

Every source exposes the same operations:

  search(query, page) -> (items, more)   items are dicts for the gallery
  resolve(item_id)    -> dict            where to download the picture from
  feeds (optional)                       named streams to browse without searching

The browser never hands this code a URL. It sends a source name and an item
id, and the download address is looked up again from the collection's own API,
then checked against DOWNLOAD_HOSTS. That keeps the Pi from being talked into
fetching arbitrary addresses on your network.
"""

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime

PAGE_SIZE = 24
MAX_DOWNLOAD_BYTES = 80 * 1024 * 1024
TARGET_WIDTH = 3840

HEADERS = {
    "User-Agent": "FrameDrive/1.0 (home photo frame manager)",
    # The Art Institute of Chicago asks API clients to identify themselves this way.
    "AIC-User-Agent": "FrameDrive (home photo frame manager)",
    "Accept": "application/json, image/*;q=0.9, */*;q=0.5",
}

DOWNLOAD_HOSTS = {
    "upload.wikimedia.org",
    "thumb.wikimedia.org",
    "www.artic.edu",
    "images.metmuseum.org",
    "openaccess-cdn.clevelandart.org",
    "archive.org",
    "images-assets.nasa.gov",
    "www.nasa.gov",
}
DOWNLOAD_HOST_SUFFIXES = (".archive.org",)  # archive.org redirects to storage nodes

MAX_API_BYTES = 8 * 1024 * 1024
CACHE_SECONDS = 600
CACHE_ENTRIES = 300
_cache = {}


class SourceError(Exception):
    """A problem worth showing to the person using the web page."""


def get_json(url, params=None, parse=json.loads):
    """Fetch and parse a collection's API response, remembering it for a while."""
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    hit = _cache.get(url)
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    host = urllib.parse.urlsplit(url).hostname
    try:
        request = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(request, timeout=20) as response:
            data = parse(response.read(MAX_API_BYTES))
    except urllib.error.HTTPError as exc:
        raise SourceError(f"{host} answered with an error ({exc.code})") from exc
    except (OSError, ValueError) as exc:  # includes malformed JSON and XML
        raise SourceError(f"Could not reach {host}") from exc
    if len(_cache) >= CACHE_ENTRIES:
        _cache.clear()
    _cache[url] = (time.monotonic(), data)
    return data


def check_download_url(url):
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not (
        host in DOWNLOAD_HOSTS or host.endswith(DOWNLOAD_HOST_SUFFIXES)
    ):
        raise SourceError("That picture is hosted somewhere FrameDrive does not download from")


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_download_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_downloader = urllib.request.build_opener(_CheckedRedirects)


def download(url, out):
    """Stream a picture into the open file `out`, refusing anything oversized."""
    check_download_url(url)
    too_big = SourceError("That picture is too large to download to the Pi")
    try:
        request = urllib.request.Request(url, headers=HEADERS)
        with _downloader.open(request, timeout=60) as response:
            if int(response.headers.get("Content-Length") or 0) > MAX_DOWNLOAD_BYTES:
                raise too_big
            total = 0
            while chunk := response.read(256 * 1024):
                total += len(chunk)
                if total > MAX_DOWNLOAD_BYTES:
                    raise too_big
                out.write(chunk)
    except urllib.error.HTTPError as exc:
        raise SourceError(f"The picture could not be downloaded (error {exc.code})") from exc
    except OSError as exc:
        raise SourceError("The download was interrupted") from exc


def fetch_small(url, limit=3 * 1024 * 1024):
    """Fetch a thumbnail-sized picture into memory. Returns (bytes, content_type)."""
    check_download_url(url)
    try:
        request = urllib.request.Request(url, headers=HEADERS)
        with _downloader.open(request, timeout=20) as response:
            body = response.read(limit + 1)
            content_type = response.headers.get_content_type()
    except (OSError, ValueError) as exc:
        raise SourceError("The preview could not be loaded") from exc
    if len(body) > limit or not content_type.startswith("image/"):
        raise SourceError("The preview could not be loaded")
    return body, content_type


def clean(value, limit=140):
    """Plain text from the HTML-ish strings collection APIs return."""
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    value = str(value or "")
    value = re.sub(r"<(div|span)[^>]*display:\s*none[^>]*>.*?</\1>", "", value, flags=re.S | re.I)
    value = html.unescape(re.sub(r"<[^>]+>", " ", value))
    value = re.sub(r"\s+", " ", value).strip()
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def item(source, item_id, title, **fields):
    return {
        "source": source,
        "id": str(item_id),
        "title": clean(title) or "Untitled",
        "creator": clean(fields.get("creator"), 80),
        "date": clean(fields.get("date"), 40),
        "thumb": fields.get("thumb") or "",
        "preview": fields.get("preview") or fields.get("thumb") or "",
        "width": int(fields.get("width") or 0),
        "height": int(fields.get("height") or 0),
        "license": clean(fields.get("license"), 40),
        "page": fields.get("page") or "",
    }


# --- Wikimedia Commons -------------------------------------------------------

COMMONS_API = "https://commons.wikimedia.org/w/api.php"


def commons_date(value):
    """Commons dates are free text ("First publication: between 1826 and 1833")."""
    text = clean(value, 200)
    year = re.search(r"\b(1\d{3}|20\d{2})\b", text)
    return year.group(1) if year else text


def commons_choice(info):
    """Which file to fetch for a Commons picture: (use_original, width, height).

    The original gives the sharpest crops, but some are hundreds of megabytes,
    so those fall back to Commons' own 3840-pixel-wide rendering.
    """
    width, height = info.get("width") or 0, info.get("height") or 0
    pixels, mime = width * height, info.get("mime")
    manageable = (mime == "image/jpeg" and pixels <= 120_000_000) or (
        mime in ("image/png", "image/webp") and pixels <= 50_000_000
    )
    if width <= TARGET_WIDTH or (manageable and (info.get("size") or 0) <= MAX_DOWNLOAD_BYTES):
        return True, width, height
    return False, TARGET_WIDTH, round(height * TARGET_WIDTH / width)


def commons_search(query, page, sort="relevance"):
    data = get_json(COMMONS_API, {
        "action": "query", "format": "json", "formatversion": 2,
        "generator": "search", "gsrnamespace": 6,
        # Photos and scans only, and nothing too small to look good on a 4K panel.
        "gsrsearch": f"{query} filetype:bitmap filew:>1999", "gsrsort": sort,
        "gsrlimit": PAGE_SIZE, "gsroffset": (page - 1) * PAGE_SIZE,
        "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 500,
        "iiextmetadatafilter": "Artist|LicenseShortName|DateTimeOriginal",
    })
    pages = sorted(data.get("query", {}).get("pages", []), key=lambda p: p.get("index", 0))
    items = []
    for entry in pages:
        info = (entry.get("imageinfo") or [{}])[0]
        thumb = info.get("thumburl")
        if not thumb:
            continue
        meta = {k: v.get("value") for k, v in (info.get("extmetadata") or {}).items()}
        title = re.sub(r"\.\w{2,5}$", "", entry["title"].removeprefix("File:")).replace("_", " ")
        _, width, height = commons_choice(info)
        items.append(item(
            "commons", entry["pageid"], title,
            creator=meta.get("Artist"), date=commons_date(meta.get("DateTimeOriginal")),
            thumb=thumb, preview=thumb.replace("/500px-", "/1280px-"),
            width=width, height=height,
            license=meta.get("LicenseShortName"),
            page=f"https://commons.wikimedia.org/?curid={entry['pageid']}",
        ))
    return items, "continue" in data


def commons_featured(page):
    """Pictures the Commons community has voted its best, newest first."""
    return commons_search(
        'incategory:"Featured pictures on Wikimedia Commons"', page, sort="create_timestamp_desc"
    )


def commons_resolve(item_id):
    data = get_json(COMMONS_API, {
        "action": "query", "format": "json", "formatversion": 2, "pageids": item_id,
        "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": TARGET_WIDTH,
        "iiextmetadatafilter": "Artist",
    })
    entry = (data.get("query", {}).get("pages") or [{}])[0]
    info = (entry.get("imageinfo") or [{}])[0]
    if not info.get("url"):
        raise SourceError("Wikimedia Commons no longer has that picture")
    use_original, _, _ = commons_choice(info)
    url = info["url"] if use_original else info["thumburl"]
    artist = (info.get("extmetadata") or {}).get("Artist", {}).get("value")
    title = re.sub(r"\.\w{2,5}$", "", entry["title"].removeprefix("File:"))
    return {"url": url, "title": title, "creator": clean(artist, 40)}


# --- Art Institute of Chicago ------------------------------------------------

AIC_API = "https://api.artic.edu/api/v1/artworks"
AIC_IIIF = "https://www.artic.edu/iiif/2"
AIC_FIELDS = "id,title,artist_title,date_display,image_id,thumbnail,is_public_domain"
AIC_MAX_WIDTH = 3000  # the largest size their image server hands out
AIC_IMAGE_ID = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
AIC_PREVIEW_WIDTHS = (400, 843)


def aic_preview(image_id, width):
    """Their image server refuses to be embedded in other sites' pages, so the
    Pi fetches previews and the web page loads them from the Pi instead."""
    if not AIC_IMAGE_ID.match(image_id) or width not in AIC_PREVIEW_WIDTHS:
        raise SourceError("Unknown preview")
    return fetch_small(f"{AIC_IIIF}/{image_id}/full/{width},/0/default.jpg")


def aic_search(query, page):
    data = get_json(f"{AIC_API}/search", {
        "q": query, "query[term][is_public_domain]": "true",
        "fields": AIC_FIELDS, "limit": PAGE_SIZE, "page": page,
    })
    items = []
    for art in data.get("data", []):
        image = art.get("image_id")
        if not image:
            continue
        size = art.get("thumbnail") or {}
        width, height = size.get("width") or 0, size.get("height") or 0
        if width > AIC_MAX_WIDTH:
            width, height = AIC_MAX_WIDTH, round(height * AIC_MAX_WIDTH / width)
        items.append(item(
            "aic", art["id"], art.get("title"),
            creator=art.get("artist_title"), date=art.get("date_display"),
            thumb=f"/api/explore/aic-preview/{image}/400",
            preview=f"/api/explore/aic-preview/{image}/843",
            width=width, height=height, license="Public domain",
            page=f"https://www.artic.edu/artworks/{art['id']}",
        ))
    paging = data.get("pagination", {})
    return items, paging.get("current_page", 1) < min(paging.get("total_pages", 1), 40)


def aic_resolve(item_id):
    art = get_json(f"{AIC_API}/{item_id}", {"fields": AIC_FIELDS}).get("data") or {}
    image = art.get("image_id")
    if not image or not art.get("is_public_domain"):
        raise SourceError("The Art Institute does not offer a download for that work")
    original = (art.get("thumbnail") or {}).get("width") or AIC_MAX_WIDTH
    width = min(AIC_MAX_WIDTH, original)
    return {
        "url": f"{AIC_IIIF}/{image}/full/{width},/0/default.jpg",
        "title": art.get("title"), "creator": art.get("artist_title"),
    }


# --- The Metropolitan Museum of Art ------------------------------------------

MET_API = "https://collectionapi.metmuseum.org/public/collection"


def met_object(object_id):
    try:
        return get_json(f"{MET_API}/v1/objects/{object_id}")
    except SourceError:
        return None


def met_search(query, page):
    offset = (page - 1) * PAGE_SIZE
    data = get_json(f"{MET_API}/v1.1/search", {
        "q": query, "hasImages": "true", "isPublicDomain": "true",
        "limit": PAGE_SIZE, "offset": offset,
    })
    ids = data.get("objectIDs") or []
    # Search returns ids only, so each work is a second request.
    with ThreadPoolExecutor(max_workers=8) as pool:
        works = list(pool.map(met_object, ids))
    items = []
    for work in works:
        if not work or not work.get("primaryImage"):
            continue
        items.append(item(
            "met", work["objectID"], work.get("title"),
            creator=work.get("artistDisplayName"), date=work.get("objectDate"),
            thumb=work.get("primaryImageSmall") or work["primaryImage"],
            license="Public domain", page=work.get("objectURL"),
        ))
    return items, offset + len(ids) < data.get("total", 0)


def met_resolve(item_id):
    work = met_object(item_id)
    if not work or not work.get("primaryImage"):
        raise SourceError("The Met does not offer a download for that work")
    return {
        "url": work["primaryImage"],
        "title": work.get("title"), "creator": work.get("artistDisplayName"),
    }


# --- Cleveland Museum of Art -------------------------------------------------

CMA_API = "https://openaccess-api.clevelandart.org/api/artworks/"


def cma_creator(art):
    creators = art.get("creators") or []
    # "Claude Monet (French, 1840–1926)" -> "Claude Monet"
    return re.sub(r"\s*\(.*\)$", "", creators[0].get("description", "")) if creators else ""


def cma_search(query, page):
    skip = (page - 1) * PAGE_SIZE
    data = get_json(CMA_API, {
        "q": query, "cc0": 1, "has_image": 1, "limit": PAGE_SIZE, "skip": skip,
    })
    items = []
    for art in data.get("data", []):
        images = art.get("images") or {}
        web, large = images.get("web") or {}, images.get("print") or {}
        if not web.get("url") or not large.get("url"):
            continue
        items.append(item(
            "cleveland", art["id"], art.get("title"),
            creator=cma_creator(art), date=art.get("creation_date"),
            thumb=web["url"], width=large.get("width"), height=large.get("height"),
            license="CC0", page=art.get("url"),
        ))
    return items, skip + PAGE_SIZE < data.get("info", {}).get("total", 0)


def cma_resolve(item_id):
    art = get_json(f"{CMA_API}{item_id}").get("data") or {}
    url = ((art.get("images") or {}).get("print") or {}).get("url")
    if not url:
        raise SourceError("The Cleveland Museum does not offer a download for that work")
    return {"url": url, "title": art.get("title"), "creator": cma_creator(art)}


# --- Internet Archive --------------------------------------------------------

IA_IMAGE_TYPES = (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp")


def ia_search(query, page):
    data = get_json("https://archive.org/advancedsearch.php", [
        ("q", f"({query}) AND mediatype:image"),
        ("fl[]", "identifier"), ("fl[]", "title"), ("fl[]", "creator"), ("fl[]", "year"),
        ("rows", PAGE_SIZE), ("page", page), ("output", "json"),
    ]).get("response", {})
    items = []
    for doc in data.get("docs", []):
        identifier = doc.get("identifier")
        if not identifier or not ID_PATTERNS["archive"].match(identifier):
            continue
        items.append(item(
            "archive", identifier, doc.get("title") or identifier,
            creator=doc.get("creator"), date=doc.get("year"),
            thumb=f"https://archive.org/services/img/{identifier}",
            page=f"https://archive.org/details/{identifier}",
        ))
    return items, page * PAGE_SIZE < data.get("numFound", 0)


def ia_resolve(item_id):
    data = get_json(f"https://archive.org/metadata/{item_id}")
    candidates = []
    for entry in data.get("files", []):
        name = entry.get("name", "")
        size = int(entry.get("size") or 0)
        if (
            name.lower().endswith(IA_IMAGE_TYPES)
            and not name.lower().endswith(("_thumb.jpg", "__ia_thumb.jpg"))
            and 0 < size <= MAX_DOWNLOAD_BYTES
        ):
            # Prefer what was actually uploaded over derived copies, then the biggest.
            candidates.append((entry.get("source") == "original", size, name))
    if not candidates:
        raise SourceError("That Internet Archive item has no picture FrameDrive can use")
    name = max(candidates)[2]
    meta = data.get("metadata", {})
    return {
        "url": f"https://archive.org/download/{item_id}/{urllib.parse.quote(name)}",
        "title": clean(meta.get("title")) or item_id, "creator": clean(meta.get("creator"), 40),
    }


# --- NASA --------------------------------------------------------------------

NASA_API = "https://images-api.nasa.gov"
NASA_ASSETS = "https://images-assets.nasa.gov"
NASA_IOTD = "https://www.nasa.gov/feeds/iotd-feed/"
NASA_IMAGE_TYPES = (".jpg", ".jpeg", ".png")
NASA_MIN_EDGE = 1600


def https(url):
    return re.sub(r"^http://", "https://", url or "")


def nasa_item(entry):
    """A gallery item from an entry of the NASA Image and Video Library."""
    data = (entry.get("data") or [{}])[0]
    nasa_id = data.get("nasa_id") or ""
    if data.get("media_type") != "image" or not NASA_LIBRARY_ID.match(nasa_id):
        return None
    links = [link for link in entry.get("links") or [] if link.get("href")]
    if not links:
        return None
    by_rel = {link.get("rel"): link for link in links}
    thumb = by_rel.get("preview", links[0])
    full = by_rel.get("canonical", {})
    if 0 < max(full.get("width") or 0, full.get("height") or 0) < NASA_MIN_EDGE:
        return None  # too small to look good on a 4K panel
    # For the viewer, the largest ready-made copy that is still quick to load.
    middling = [link for link in links if 640 < (link.get("width") or 0) <= 1600]
    preview = max(middling, key=lambda link: link["width"], default=thumb)
    return item(
        "nasa", nasa_id, data.get("title"),
        creator=data.get("photographer") or data.get("secondary_creator") or data.get("center"),
        date=(data.get("date_created") or "")[:10],
        thumb=https(thumb["href"]), preview=https(preview["href"]),
        width=full.get("width"), height=full.get("height"), license="NASA",
        page=f"https://images.nasa.gov/details/{urllib.parse.quote(nasa_id)}",
    )


def nasa_search(query, page):
    # Much of the library is low resolution and gets filtered out, so ask for
    # more per page than the gallery shows from other collections.
    data = get_json(f"{NASA_API}/search", {
        "q": query, "media_type": "image", "page": page, "page_size": PAGE_SIZE * 3,
    }).get("collection", {})
    items = [found for found in map(nasa_item, data.get("items", [])) if found]
    return items, any(link.get("rel") == "next" for link in data.get("links", []))


def nasa_listing(name):
    """The library's own "popular" and "recent" lists (100 entries each)."""
    def feed(page):
        entries = get_json(f"{NASA_ASSETS}/{name}.json").get("collection", {}).get("items", [])
        items = [found for found in map(nasa_item, entries) if found]
        start = (page - 1) * PAGE_SIZE
        return items[start:start + PAGE_SIZE], start + PAGE_SIZE < len(items)
    return feed


def nasa_sized(url, width):
    """A smaller ready-made copy of a full-size NASA picture."""
    host = urllib.parse.urlsplit(url).hostname
    if host == "www.nasa.gov":  # nasa.gov resizes on request
        return f"{url.split('?')[0]}?w={width}"
    name = "thumb" if width <= 640 else "medium" if width <= 1600 else "large"
    return re.sub(r"~orig\.\w+$", f"~{name}.jpg", url)


def iotd_entries():
    root = get_json(NASA_IOTD, parse=ElementTree.fromstring)
    entries = []
    for node in root.findall("./channel/item"):
        enclosure = node.find("enclosure")
        slug = (node.findtext("link") or "").rstrip("/").rsplit("/", 1)[-1]
        url = https(enclosure.get("url")) if enclosure is not None else ""
        if not url or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._~-]{0,140}", slug):
            continue
        try:
            date = parsedate_to_datetime(node.findtext("pubDate") or "").date().isoformat()
        except (TypeError, ValueError):
            date = ""
        entries.append({
            "id": f"iotd:{slug}", "title": node.findtext("title"), "url": url, "date": date,
            "page": node.findtext("link"), "kind": enclosure.get("type"),
            "bytes": int(enclosure.get("length") or 0),
        })
    return entries


def nasa_iotd(page):
    """NASA's Image of the Day: one picture picked by their editors each weekday."""
    entries = iotd_entries()
    start = (page - 1) * PAGE_SIZE
    items = [
        item(
            "nasa", entry["id"], entry["title"], date=entry["date"],
            thumb=nasa_sized(entry["url"], 640), preview=nasa_sized(entry["url"], 1280),
            license="NASA", page=entry["page"],
        )
        for entry in entries[start:start + PAGE_SIZE]
    ]
    return items, start + PAGE_SIZE < len(entries)


def nasa_resolve(item_id):
    if item_id.startswith("iotd:"):
        entry = next((e for e in iotd_entries() if e["id"] == item_id), None)
        if not entry:
            raise SourceError("That picture has dropped out of the Image of the Day feed")
        smaller = nasa_sized(entry["url"], TARGET_WIDTH)
        # Some originals are enormous PNGs; take NASA's 4K-wide copy of those.
        fits = entry["kind"] == "image/jpeg" and 0 < entry["bytes"] <= MAX_DOWNLOAD_BYTES
        return {
            "url": entry["url"] if fits else smaller, "fallback": smaller if fits else None,
            "title": entry["title"], "creator": "NASA",
        }

    files = get_json(f"{NASA_API}/asset/{urllib.parse.quote(item_id)}")
    hrefs = [https(f.get("href")) for f in files.get("collection", {}).get("items", [])]
    def copy(name):
        return next(
            (h for h in hrefs if f"~{name}." in h and h.lower().endswith(NASA_IMAGE_TYPES)), None
        )
    choices = [url for url in (copy("orig"), copy("large"), copy("medium")) if url]
    if not choices:
        raise SourceError("NASA does not offer a download for that picture")
    info = get_json(f"{NASA_API}/search", {"nasa_id": item_id}).get("collection", {}).get("items", [])
    data = (info[0].get("data") or [{}])[0] if info else {}
    return {
        "url": choices[0], "fallback": choices[1] if len(choices) > 1 else None,
        "title": data.get("title") or item_id, "creator": "NASA",
    }


# --- Registry ----------------------------------------------------------------

SOURCES = {
    "commons": {
        "name": "Wikimedia Commons",
        "note": "The pictures behind Wikipedia: paintings, photographs, maps, space.",
        "search": commons_search, "resolve": commons_resolve,
        "feeds": {"featured": ("Featured pictures", commons_featured)},
    },
    "nasa": {
        "name": "NASA",
        "note": "Space, Earth and spaceflight photographs from NASA's image library.",
        "search": nasa_search, "resolve": nasa_resolve,
        "feeds": {
            "iotd": ("Image of the Day", nasa_iotd),
            "popular": ("Most popular", nasa_listing("popular")),
            "recent": ("Newest", nasa_listing("recent")),
        },
    },
    "aic": {
        "name": "Art Institute of Chicago",
        "note": "Public-domain works from the museum's collection.",
        "search": aic_search, "resolve": aic_resolve,
    },
    "met": {
        "name": "The Met",
        "note": "Public-domain works from the Metropolitan Museum of Art.",
        "search": met_search, "resolve": met_resolve,
    },
    "cleveland": {
        "name": "Cleveland Museum of Art",
        "note": "Open-access (CC0) works from the museum's collection.",
        "search": cma_search, "resolve": cma_resolve,
    },
    "archive": {
        "name": "Internet Archive",
        "note": "A very mixed bag of scans and photographs; quality varies.",
        "search": ia_search, "resolve": ia_resolve,
    },
}

NASA_LIBRARY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._~-]{0,149}$")

ID_PATTERNS = {
    "commons": re.compile(r"^\d{1,12}$"),
    "nasa": re.compile(r"^(iotd:)?[A-Za-z0-9][A-Za-z0-9._~-]{0,149}$"),
    "aic": re.compile(r"^\d{1,12}$"),
    "met": re.compile(r"^\d{1,12}$"),
    "cleveland": re.compile(r"^\d{1,12}$"),
    "archive": re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$"),
}


def search(source, query, page):
    if source not in SOURCES:
        raise SourceError("Unknown source")
    return SOURCES[source]["search"](query, page)


def feed(source, feed_id, page):
    feeds = SOURCES.get(source, {}).get("feeds", {})
    if feed_id not in feeds:
        raise SourceError("Unknown feed")
    return feeds[feed_id][1](page)


def resolve(source, item_id):
    if source not in SOURCES or not ID_PATTERNS[source].match(str(item_id)):
        raise SourceError("Unknown picture")
    return SOURCES[source]["resolve"](str(item_id))
