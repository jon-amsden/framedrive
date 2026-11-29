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

import csv
import html
import io
import json
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from pathlib import Path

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
    "iiif.micr.io",  # the Rijksmuseum's image server
    "cdn.esahubble.org",
    "cdn.esawebb.org",
    "cdn.eso.org",
    "media.getty.edu",
    "api.nga.gov",  # the National Gallery of Art's image server
    "ids.si.edu",  # the Smithsonian's, which redirects to their storage below
    "smithsonian-open-access.s3-us-west-2.amazonaws.com",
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


def commons_category(*names):
    """A feed of the pictures in any of these Commons categories, newest first."""
    def feed(page):
        return commons_search(
            f'incategory:"{"|".join(names)}"', page, sort="create_timestamp_desc"
        )
    return feed


def commons_potd(page):
    """Pictures of the day. Commons files them by year, and a new year starts empty."""
    year = time.gmtime().tm_year
    recent = commons_category(f"Pictures of the day ({year})", f"Pictures of the day ({year - 1})")
    return recent(page)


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


# --- Rijksmuseum -------------------------------------------------------------

RIJKS_SEARCH = "https://data.rijksmuseum.nl/search/collection"
RIJKS_OBJECT = "https://id.rijksmuseum.nl"
RIJKS_IMAGE = re.compile(r"^https://iiif\.micr\.io/[A-Za-z0-9]{3,12}$")
RIJKS_MAX_PIXELS = 20_250_000  # the most their image server hands out in one piece
ENGLISH = "http://vocab.getty.edu/aat/300388277"


def several(value):
    """A field of a museum record as a list of entries: the records hold one
    entry bare and several as a list."""
    return [entry for entry in (value if isinstance(value, list) else [value])
            if isinstance(entry, dict)]


def in_english(entries):
    """The English text among a record's translations, or failing that the first."""
    entries = [entry for entry in several(entries) if entry.get("content")]
    english = [
        entry for entry in entries
        if any(language.get("id") == ENGLISH for language in several(entry.get("language")))
    ]
    return str((english or entries or [{}])[0].get("content", ""))


def rijks_summary(raw):
    """The few facts FrameDrive needs from a museum record, which runs to 50-150 kB."""
    record = json.loads(raw)
    record = record if isinstance(record, dict) else {}
    image = licence = page = ""
    for about in several(record.get("subject_of")):
        for carrier in several(about.get("digitally_carried_by")):
            for point in several(carrier.get("access_point")):
                address = str(point.get("id", ""))
                if RIJKS_IMAGE.match(address.split("/full/")[0]):
                    image = address.split("/full/")[0]
                    terms = several(carrier.get("referred_to_by")) or [{}]
                    licence = str(terms[0].get("_label", ""))
                elif address.startswith("https://www.rijksmuseum.nl/"):
                    page = address
    made = (several(record.get("produced_by")) or [{}])[0]
    makers = several(made.get("referred_to_by")) or [
        note for part in several(made.get("part")) for note in several(part.get("referred_to_by"))
    ]
    # "painter: Jan Mijtens (signed by artist)" -> "Jan Mijtens"
    maker = re.sub(r"^[a-z ]+:\s*|\s*\([^)]*\)\s*$", "", in_english(makers))
    names = [name for name in several(record.get("identified_by")) if name.get("type") == "Name"]
    when = (several(made.get("timespan")) or [{}])[0]
    return {
        "image": image, "license": licence, "page": page, "creator": maker,
        "title": in_english(names), "date": in_english(when.get("identified_by")),
    }


def rijks_object(object_id):
    """A work's summary with the size of the picture on offer, or None without one."""
    try:
        work = get_json(f"{RIJKS_OBJECT}/{object_id}", parse=rijks_summary)
        if not work["image"]:
            return None
        size = get_json(f"{work['image']}/info.json")
    except SourceError:
        return None
    width, height = size.get("width") or 0, size.get("height") or 0
    limit = size.get("maxArea") or RIJKS_MAX_PIXELS
    if width * height > limit:
        scale = (limit / (width * height)) ** 0.5
        width, height = int(width * scale), int(height * scale)
    return {**work, "width": width, "height": height}


def rijks_ids(params, upto):
    """The first `upto` work ids matching a search, and how many match in all.

    Results come a hundred at a time, each page naming the next one.
    """
    url, ids, total = f"{RIJKS_SEARCH}?{urllib.parse.urlencode(params)}", [], 0
    while url and len(ids) < upto:
        data = get_json(url)
        total = (data.get("partOf") or {}).get("totalItems") or 0
        ids += [entry["id"].rsplit("/", 1)[-1] for entry in data.get("orderedItems") or []]
        url = (data.get("next") or {}).get("id", "")
        if not url.startswith(RIJKS_SEARCH):
            break
    return ids, total


def rijks_page(searches, page):
    """One gallery page from several searches laid end to end."""
    start, end = (page - 1) * PAGE_SIZE, page * PAGE_SIZE
    ids, total = [], 0
    for params in searches:
        if total > end:
            break  # the page is full, and there is known to be more
        found, count = rijks_ids({**params, "imageAvailable": "true"}, max(end - total, 1))
        ids += [None] * (total - len(ids)) + found
        total += count
    chosen = list(dict.fromkeys(i for i in ids[start:end] if i and ID_PATTERNS["rijks"].match(i)))
    with ThreadPoolExecutor(max_workers=8) as pool:
        works = list(pool.map(rijks_object, chosen))
    items = [
        item(
            "rijks", object_id, work["title"], creator=work["creator"], date=work["date"],
            thumb=f"{work['image']}/full/400,/0/default.jpg",
            preview=f"{work['image']}/full/1280,/0/default.jpg",
            width=work["width"], height=work["height"],
            license=work["license"], page=work["page"],
        )
        for object_id, work in zip(chosen, works) if work
    ]
    return items, end < total


def rijks_search(query, page):
    # There is no search across everything, so look for the words as an
    # artist's name first and then in titles.
    return rijks_page([{"creator": query}, {"title": query}], page)


def rijks_paintings(page):
    return rijks_page([{"type": "painting"}], page)


def rijks_resolve(item_id):
    work = rijks_object(item_id)
    if not work:
        raise SourceError("The Rijksmuseum does not offer a download for that work")
    return {
        "url": f"{work['image']}/full/max/0/default.jpg",
        "title": work["title"], "creator": work["creator"],
    }


# --- Hubble, Webb and the European Southern Observatory ------------------------

# The three archives run the same software, which has no search API: each page
# of results carries its pictures as a list inside a script.
TELESCOPES = {
    "hubble": {
        "site": "https://esahubble.org/images", "paging": "page",
        "files": "https://cdn.esahubble.org/archives/images", "credit": "ESA/Hubble",
    },
    "webb": {
        "site": "https://esawebb.org/images", "paging": "page",
        "files": "https://cdn.esawebb.org/archives/images", "credit": "ESA/Webb",
    },
    "eso": {
        "site": "https://www.eso.org/public/images", "paging": "list",
        "files": "https://cdn.eso.org/images", "credit": "ESO",
    },
}
TELESCOPE_ENTRY = re.compile(
    r"\{\s*id: '([^']*)',\s*title: '([^']*)',\s*width: (\d+),\s*height: (\d+),"
)
TELESCOPE_SLIDE = re.compile(r'/wallpaper2/([\w-]+)\.jpg"[^>]*?\salt="([^"]*)"')
# Their full-size JPEGs go up to several hundred megabytes. Past this many
# pixels, take the 4000-pixel-wide copy instead.
TELESCOPE_FULL_PIXELS = 60_000_000
TELESCOPE_SMALLER_WIDTH = 4000
TELESCOPE_MIN_EDGE = 1600


def js_text(value):
    """Undo the \\uXXXX escapes of a string written into a script."""
    return re.sub(r"\\u([0-9A-Fa-f]{4})", lambda found: chr(int(found.group(1), 16)), value)


def telescope_size(width, height):
    """(take_full_size, width, height) of the copy FrameDrive downloads."""
    if not width or not height:
        return False, 0, 0
    if width * height <= TELESCOPE_FULL_PIXELS or width <= TELESCOPE_SMALLER_WIDTH:
        return True, width, height
    return False, TELESCOPE_SMALLER_WIDTH, round(height * TELESCOPE_SMALLER_WIDTH / width)


def telescope_item(source, image_id, title, width=0, height=0):
    width, height = int(width), int(height)
    if not ID_PATTERNS[source].match(image_id) or 0 < max(width, height) < TELESCOPE_MIN_EDGE:
        return None  # too small to look good on a 4K panel
    scope = TELESCOPES[source]
    _, width, height = telescope_size(width, height)
    return item(
        source, image_id, title, creator=scope["credit"],
        thumb=f"{scope['files']}/thumb300y/{image_id}.jpg",
        preview=f"{scope['files']}/screen/{image_id}.jpg",
        width=width, height=height, license="CC BY 4.0",
        page=f"{scope['site']}/{image_id}/",
    )


def telescope_listing(raw):
    """(pictures, more) from a page of results."""
    text = raw.decode()
    shown = re.search(r"Showing \d+ to (\d+) of (\d+)", text)
    more = bool(shown) and int(shown.group(1)) < int(shown.group(2))
    return TELESCOPE_ENTRY.findall(text), more


def telescope_page(source, path, page, query=None):
    """One page (of fifty) from a search or a category of an archive."""
    scope = TELESCOPES[source]
    entries, more = get_json(
        f"{scope['site']}/{path}{scope['paging']}/{page}/",
        {"search": query} if query else None, parse=telescope_listing,
    )
    items = [
        telescope_item(source, image_id, js_text(title), width, height)
        for image_id, title, width, height in entries
    ]
    return [found for found in items if found], more


def telescope_category(source, name):
    return lambda page: telescope_page(source, f"archive/category/{name}/", page)


def telescope_top100(source):
    """The hundred pictures each archive's visitors rate highest, all on one page."""
    def feed(page):
        found = get_json(
            f"{TELESCOPES[source]['site']}/archive/top100/",
            # Each picture appears twice, so collect them by id.
            parse=lambda raw: dict(TELESCOPE_SLIDE.findall(raw.decode())),
        )
        items = [telescope_item(source, image_id, title) for image_id, title in found.items()]
        items = [entry for entry in items if entry]
        start = (page - 1) * PAGE_SIZE
        return items[start:start + PAGE_SIZE], start + PAGE_SIZE < len(items)
    return feed


def telescope_details(raw):
    """(title, width, height) from a picture's own page."""
    text = raw.decode()
    title = re.search(r'<meta property="og:title" content="([^"]*)"', text)
    size = re.search(r"Size:</td>\s*<td>(\d+) x (\d+) px", text)
    width, height = map(int, size.groups()) if size else (0, 0)
    return clean(title.group(1)) if title else "", width, height


def telescope_resolve(source):
    def resolve(item_id):
        scope = TELESCOPES[source]
        title, width, height = get_json(f"{scope['site']}/{item_id}/", parse=telescope_details)
        full, _, _ = telescope_size(width, height)
        copies = [f"{scope['files']}/{name}/{item_id}.jpg" for name in ("large", "publicationjpg")]
        if not full:
            copies.reverse()  # older pictures have only the full-size copy
        return {
            "url": copies[0], "fallback": copies[1],
            "title": title or item_id, "creator": scope["credit"],
        }
    return resolve


def telescope(source, name, note):
    return {
        "name": name, "note": note,
        "search": lambda query, page: telescope_page(source, "", page, query),
        "resolve": telescope_resolve(source),
        "feeds": {
            "top100": ("Top 100", telescope_top100(source)),
            "nebulae": ("Nebulae", telescope_category(source, "nebulae")),
            "galaxies": ("Galaxies", telescope_category(source, "galaxies")),
        },
    }


# --- Image servers that size pictures on request (IIIF) -------------------------

# Past this many pixels a full-size picture is more than the Pi wants to
# download and convert, so ask the server for a smaller copy instead.
IIIF_FULL_PIXELS = 90_000_000


def iiif_size(width, height):
    """(region size for the address, width, height) of the copy to download."""
    if not width or not height or width * height <= IIIF_FULL_PIXELS:
        return "max", width, height
    scale = (IIIF_FULL_PIXELS / (width * height)) ** 0.5
    width, height = int(width * scale), int(height * scale)
    return f"{width},", width, height


# --- J. Paul Getty Museum -------------------------------------------------------

# The search behind the museum's own collection pages. Getty publishes no
# other keyword search; each work's picture is described by a IIIF manifest.
GETTY_SEARCH = "https://www.getty.edu/art/collection/api/search"
GETTY_MANIFEST = "https://media.getty.edu/iiif/manifest/3"
GETTY_IMAGE = re.compile(r"^https://media\.getty\.edu/iiif/image/[0-9a-f-]{36}$")
GETTY_UUID = re.compile(r"/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")
CC0 = "creativecommons.org/publicdomain/zero/"


def iiif_text(value):
    """The English (or first) text of a IIIF language map."""
    if isinstance(value, dict):
        value = value.get("en") or next(iter(value.values()), "")
    return clean(value, 200)


def getty_manifest(manifest_id):
    """What FrameDrive needs from a work's manifest, or None if there is no
    open-content picture."""
    try:
        data = get_json(f"{GETTY_MANIFEST}/{manifest_id}")
    except SourceError:
        return None
    if CC0 not in str(data.get("rights") or ""):
        return None
    try:
        body = data["items"][0]["items"][0]["items"][0]["body"]
        service = body["service"][0]["id"]
    except (KeyError, IndexError, TypeError):
        return None
    if not GETTY_IMAGE.match(service):
        return None
    meta = {iiif_text(m.get("label")): iiif_text(m.get("value")) for m in data.get("metadata") or []}
    return {
        "image": service, "title": iiif_text(data.get("label")),
        # "Vincent van Gogh (Dutch, 1853 - 1890)" -> "Vincent van Gogh"
        "creator": re.sub(r"\s*\(.*\)$", "", meta.get("Artist/Maker", "")),
        "width": int(body.get("width") or 0), "height": int(body.get("height") or 0),
        "page": next((h.get("id") for h in data.get("homepage") or []), ""),
    }


def getty_search(query, page):
    start = (page - 1) * PAGE_SIZE
    data = get_json(GETTY_SEARCH, {
        "q": query, "open_content": "true", "images": "true", "size": PAGE_SIZE, "from": start,
    })
    found = []
    for art in data.get("data") or []:
        manifest = (art.get("manifest") or {})
        uuid = GETTY_UUID.search(str(manifest.get("url") or ""))
        if uuid and CC0 in str(manifest.get("license") or ""):
            found.append((uuid.group(1), art))
    # The search gives no picture sizes, so each work's manifest is a second request.
    with ThreadPoolExecutor(max_workers=8) as pool:
        works = list(pool.map(getty_manifest, [manifest_id for manifest_id, _ in found]))
    items = []
    for (manifest_id, art), work in zip(found, works):
        if not work:
            continue
        _, width, height = iiif_size(work["width"], work["height"])
        items.append(item(
            "getty", manifest_id, work["title"] or art.get("primary_name"),
            creator=work["creator"], date=art.get("date_created"),
            thumb=f"{work['image']}/full/!400,400/0/default.jpg",
            preview=f"{work['image']}/full/!1280,1280/0/default.jpg",
            width=width, height=height, license="CC0", page=work["page"],
        ))
    return items, start + PAGE_SIZE < (data.get("total") or 0)


def getty_resolve(item_id):
    work = getty_manifest(item_id)
    if not work:
        raise SourceError("The Getty does not offer a download for that work")
    size, _, _ = iiif_size(work["width"], work["height"])
    return {
        "url": f"{work['image']}/full/{size}/0/default.jpg",
        "fallback": f"{work['image']}/full/{TARGET_WIDTH},/0/default.jpg",
        "title": work["title"], "creator": work["creator"],
    }


# --- National Gallery of Art, Washington ----------------------------------------

# The gallery has no search API that answers scripts (its website sits behind a
# browser check), but it publishes its whole catalogue as CSV files on GitHub.
# The Pi downloads them (about 175 MB) and keeps a small index of the
# open-access pictures, rebuilt once a month.
NGA_CSV = "https://raw.githubusercontent.com/NationalGalleryOfArt/opendata/main/data"
NGA_IIIF = "https://api.nga.gov/iiif"
NGA_INDEX = Path(os.environ.get("FRAMEDRIVE_DATA") or "/var/lib/framedrive") / "nga" / "index.json"
NGA_REFRESH_SECONDS = 30 * 24 * 3600
NGA_LONG_EDGE = 4096  # their server hands out no bigger, whatever the original's size
NGA_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_nga = {"works": None, "by_id": {}, "loaded": 0.0, "building": False, "problem": ""}
_nga_lock = threading.Lock()


def folded(text):
    """Lower case without accents, for matching typed words ("Cezanne" finds Cézanne)."""
    text = unicodedata.normalize("NFKD", str(text or "").casefold())
    return "".join(c for c in text if not unicodedata.combining(c))


def nga_rows(name):
    """Stream the rows of one of the catalogue's CSV files."""
    request = urllib.request.Request(f"{NGA_CSV}/{name}", headers=HEADERS)
    response = urllib.request.urlopen(request, timeout=60)
    return response, csv.DictReader(io.TextIOWrapper(response, encoding="utf-8", newline=""))


def nga_build():
    """Download the catalogue and write the index. Runs in its own thread."""
    try:
        csv.field_size_limit(16 * 1024 * 1024)  # some provenance texts are long
        images = {}
        response, rows = nga_rows("published_images.csv")
        with response:
            for row in rows:
                if (
                    row.get("openaccess") == "1" and row.get("viewtype") == "primary"
                    and not row.get("maxpixels")  # a size cap marks a restricted picture
                    and NGA_UUID.match(row.get("uuid") or "")
                ):
                    key = row.get("depictstmsobjectid") or ""
                    seq = int(row.get("sequence") or 0)
                    if key and (key not in images or seq < images[key][0]):
                        images[key] = (seq, row["uuid"], int(row.get("width") or 0),
                                       int(row.get("height") or 0))
        works = []
        response, rows = nga_rows("objects.csv")
        with response:
            for row in rows:
                found = images.get(row.get("objectid") or "")
                if found and found[2] and found[3]:
                    works.append([
                        int(row["objectid"]), found[1], found[2], found[3],
                        clean(row.get("title"), 200), clean(row.get("attribution"), 120),
                        clean(row.get("displaydate"), 40), clean(row.get("classification"), 40),
                    ])
        if not works:
            raise SourceError("The catalogue had no open-access pictures in it")
        # Paintings first, then the largest pictures.
        works.sort(key=lambda w: (w[7] != "Painting", -w[2] * w[3]))
        NGA_INDEX.parent.mkdir(parents=True, exist_ok=True)
        partial = NGA_INDEX.with_suffix(".part")
        partial.write_text(json.dumps(works, ensure_ascii=False))
        partial.replace(NGA_INDEX)
        with _nga_lock:
            _nga.update(works=None, problem="")  # load the new index on next use
    except (OSError, ValueError, KeyError, csv.Error, SourceError) as exc:
        with _nga_lock:
            _nga["problem"] = str(exc) or exc.__class__.__name__
    finally:
        with _nga_lock:
            _nga["building"] = False


def nga_works():
    """The index as a list, starting a rebuild when it is missing or a month old."""
    with _nga_lock:
        try:
            modified = NGA_INDEX.stat().st_mtime
        except OSError:
            modified = 0
        stale = time.time() - modified > NGA_REFRESH_SECONDS
        if stale and not _nga["building"]:
            _nga["building"] = True
            threading.Thread(target=nga_build, name="nga-index", daemon=True).start()
        if modified and (_nga["works"] is None or _nga["loaded"] != modified):
            try:
                works = json.loads(NGA_INDEX.read_text())
                _nga.update(
                    works=[w + [folded(f"{w[4]} {w[5]}")] for w in works],
                    by_id={w[0]: w for w in works}, loaded=modified,
                )
            except (OSError, ValueError):
                _nga["works"] = None
        if _nga["works"] is not None:
            return _nga["works"]
        if _nga["building"]:
            raise SourceError(
                "Fetching the National Gallery's catalogue for the first time (about 175 MB). "
                "Try again in a few minutes."
            )
        raise SourceError(f"The National Gallery's catalogue could not be fetched: {_nga['problem']}")


def nga_size(width, height):
    """The size of the copy the gallery's server will hand out."""
    scale = min(1, NGA_LONG_EDGE / max(width, height, 1))
    return round(width * scale), round(height * scale)


def nga_item(work):
    object_id, uuid, width, height, title, creator, date, _ = work[:8]
    width, height = nga_size(width, height)
    return item(
        "nga", object_id, title, creator=creator, date=date,
        thumb=f"{NGA_IIIF}/{uuid}/full/!400,400/0/default.jpg",
        preview=f"{NGA_IIIF}/{uuid}/full/!1280,1280/0/default.jpg",
        width=width, height=height, license="CC0",
        page=f"https://www.nga.gov/collection/art-object-page.{object_id}.html",
    )


def nga_page(works, page):
    start = (page - 1) * PAGE_SIZE
    return [nga_item(w) for w in works[start:start + PAGE_SIZE]], start + PAGE_SIZE < len(works)


def nga_search(query, page):
    words = folded(query).split()
    return nga_page([w for w in nga_works() if all(word in w[8] for word in words)], page)


def nga_paintings(page):
    return nga_page([w for w in nga_works() if w[7] == "Painting"], page)


def nga_resolve(item_id):
    nga_works()
    work = _nga["by_id"].get(int(item_id))
    if not work:
        raise SourceError("The National Gallery does not offer a download for that work")
    return {
        "url": f"{NGA_IIIF}/{work[1]}/full/!{NGA_LONG_EDGE},{NGA_LONG_EDGE}/0/default.jpg",
        "title": work[4], "creator": work[5],
    }


# --- Smithsonian Open Access ------------------------------------------------------

SI_API = "https://api.si.edu/openaccess/api/v1.0"
# A free key from https://api.data.gov/signup/. Without one, the shared demo
# key allows only a handful of requests an hour.
SI_KEY = (os.environ.get("FRAMEDRIVE_SMITHSONIAN_KEY") or "").strip() or "DEMO_KEY"
# The art museums, so a search is not mostly specimens and archive folders:
# American Art, Cooper Hewitt (design), the Freer and Sackler (Asian art), the
# Hirshhorn, the Portrait Gallery and African Art.
SI_ART = "SAAM OR CHNDM OR FSG OR HMSG OR NPG OR NMAfA"
SI_IDS = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


def si_get(path, params):
    try:
        return get_json(f"{SI_API}/{path}", {**params, "api_key": SI_KEY})
    except SourceError as exc:
        if "(429)" in str(exc) or "(403)" in str(exc):
            raise SourceError(
                "The Smithsonian's request limit is used up. A free key in "
                "FRAMEDRIVE_SMITHSONIAN_KEY raises it."
                if SI_KEY == "DEMO_KEY" else "The Smithsonian refused FrameDrive's key"
            ) from exc
        raise


def si_picture(record):
    """(ids id, download url, width, height) of a record's first CC0 picture."""
    media = (((record.get("content") or {}).get("descriptiveNonRepeating") or {})
             .get("online_media") or {}).get("media") or []
    for entry in media:
        ids = str(entry.get("idsId") or "")
        if entry.get("type") != "Images" or (entry.get("usage") or {}).get("access") != "CC0":
            continue
        if not SI_IDS.match(ids):
            continue
        full = next((r for r in entry.get("resources") or []
                     if r.get("label") == "High-resolution JPEG" and r.get("url")), None)
        if full:
            return ids, full["url"], int(full.get("width") or 0), int(full.get("height") or 0)
        return ids, f"https://ids.si.edu/ids/download?id={ids}", int(entry.get("width") or 0), \
            int(entry.get("height") or 0)
    return None


def si_freetext(record, field):
    entries = ((record.get("content") or {}).get("freetext") or {}).get(field) or []
    return entries[0].get("content", "") if entries and isinstance(entries[0], dict) else ""


def si_search(query, page):
    start = (page - 1) * PAGE_SIZE
    data = si_get("search", {
        "q": f'({query}) AND online_media_type:"Images" AND media_usage:"CC0" '
             f"AND unit_code:({SI_ART})",
        "rows": PAGE_SIZE, "start": start,
    }).get("response") or {}
    items = []
    for record in data.get("rows") or []:
        picture = si_picture(record)
        record_id = str(record.get("url") or "")
        if not picture or not ID_PATTERNS["smithsonian"].match(record_id):
            continue
        ids, _, width, height = picture
        described = (record.get("content") or {}).get("descriptiveNonRepeating") or {}
        # "Katsushika Hokusai, 1760 – 1849" -> "Katsushika Hokusai"
        creator = re.sub(r",\s*(born|died|active|ca\.|c\.)?\s*\d.*$", "",
                         si_freetext(record, "name"))
        items.append(item(
            "smithsonian", record_id, record.get("title"),
            creator=creator, date=si_freetext(record, "date"),
            thumb=f"https://ids.si.edu/ids/deliveryService?id={ids}&max=400",
            preview=f"https://ids.si.edu/ids/deliveryService?id={ids}&max=1280",
            width=width, height=height, license="CC0",
            page=described.get("record_link") or "",
        ))
    return items, start + PAGE_SIZE < (data.get("rowCount") or 0)


def si_resolve(item_id):
    record = si_get(f"content/{item_id}", {}).get("response") or {}
    picture = si_picture(record)
    if not picture:
        raise SourceError("The Smithsonian does not offer a download for that work")
    ids, url, _, _ = picture
    creator = re.sub(r",\s*(born|died|active|ca\.|c\.)?\s*\d.*$", "", si_freetext(record, "name"))
    return {
        "url": url,
        "fallback": f"https://ids.si.edu/ids/deliveryService?id={ids}&max={TARGET_WIDTH}",
        "title": record.get("title"), "creator": creator,
    }


# --- Registry ----------------------------------------------------------------

SOURCES = {
    "commons": {
        "name": "Wikimedia Commons",
        "note": "The pictures behind Wikipedia: paintings, photographs, maps, space.",
        "search": commons_search, "resolve": commons_resolve,
        "feeds": {
            "featured": (
                "Featured pictures", commons_category("Featured pictures on Wikimedia Commons"),
            ),
            "widescreen": (
                "Widescreen backgrounds",
                commons_category("Commons featured widescreen desktop backgrounds"),
            ),
            "potd": ("Picture of the day", commons_potd),
            "landscapes": ("Landscapes", commons_category("Featured pictures of landscapes")),
        },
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
    "hubble": telescope(
        "hubble", "Hubble", "The Hubble Space Telescope's pictures, from ESA's archive.",
    ),
    "webb": telescope(
        "webb", "Webb", "The James Webb Space Telescope's pictures, from ESA's archive.",
    ),
    "eso": telescope(
        "eso", "ESO",
        "The European Southern Observatory: deep sky, and its telescopes under Chilean skies.",
    ),
    "rijks": {
        "name": "Rijksmuseum",
        "note": "Dutch masters and much else. Searches artists' names, then titles.",
        "search": rijks_search, "resolve": rijks_resolve,
        "feeds": {"paintings": ("Paintings", rijks_paintings)},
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
    "getty": {
        "name": "Getty Museum",
        "note": "Open-content (CC0) works from the J. Paul Getty Museum, at full size.",
        "search": getty_search, "resolve": getty_resolve,
    },
    "nga": {
        "name": "National Gallery of Art",
        "note": "Open-access works from the National Gallery in Washington.",
        "search": nga_search, "resolve": nga_resolve,
        "feeds": {"paintings": ("Paintings", nga_paintings)},
    },
    "smithsonian": {
        "name": "Smithsonian",
        "note": "CC0 works from the Smithsonian's art museums: American art, Asian art, design.",
        "search": si_search, "resolve": si_resolve,
    },
}

NASA_LIBRARY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._~-]{0,149}$")

ID_PATTERNS = {
    "commons": re.compile(r"^\d{1,12}$"),
    "nasa": re.compile(r"^(iotd:)?[A-Za-z0-9][A-Za-z0-9._~-]{0,149}$"),
    "hubble": re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$"),
    "webb": re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$"),
    "eso": re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$"),
    "rijks": re.compile(r"^\d{1,12}$"),
    "aic": re.compile(r"^\d{1,12}$"),
    "met": re.compile(r"^\d{1,12}$"),
    "cleveland": re.compile(r"^\d{1,12}$"),
    "archive": re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$"),
    "getty": re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"),
    "nga": re.compile(r"^\d{1,12}$"),
    "smithsonian": re.compile(r"^edanmdm:[A-Za-z0-9_.-]{1,120}$"),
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


# --- Suggestions while typing --------------------------------------------------

DUCKDUCKGO_SUGGEST = "https://duckduckgo.com/ac/"
WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
SUGGEST_LIMIT = 6
# Completions that are about shopping, films or the news, not pictures.
SUGGEST_NOISE = re.compile(
    r"\b(near me|login|log in|trailer|movie|streaming|cast|review|reviews|meaning|price|prices|"
    r"for sale|buy|rugs?|malls?|tickets|hours|reddit|amazon|etsy|ebay|youtube|tiktok|clip ?art|free|"
    r"png|svg|coloring|colouring|tattoo|minecraft|lego|game|lyrics|song|wiki|wikipedia|"
    r"for kids|how to|what is|vs|news|fire|death|dies|died|arrested|score|scores|stock|weather|"
    r"music|songs?|movies?|films?|recipes?|nails|outfits?|dress|dresses|chat ?gpt|chrome|"
    r"19\d\d|20\d\d)\b",
    re.I,
)


def suggest(prefix):
    """Ways to finish a search, the way a search engine would offer them
    ("christmas ill" -> "christmas illustration"). Wikipedia titles stand in
    if the search engine does not answer."""
    try:
        data = get_json(DUCKDUCKGO_SUGGEST, {"q": prefix, "type": "list"})
        found = data[1] if isinstance(data, list) and len(data) > 1 else []
    except SourceError:
        data = get_json(WIKIPEDIA_API, {
            "action": "opensearch", "search": prefix, "limit": SUGGEST_LIMIT * 2,
            "namespace": 0, "format": "json",
        })
        found = data[1] if isinstance(data, list) and len(data) > 1 else []
        found = [t for t in found if isinstance(t, str) and not t.endswith("(disambiguation)")]
    seen, words = set(), []
    for phrase in found:
        if not isinstance(phrase, str) or SUGGEST_NOISE.search(phrase) or phrase.startswith("List of"):
            continue
        phrase = clean(re.sub(r"\s*\([^)]*\)$", "", phrase), 60)  # "Hokum (film)" -> "Hokum"
        if phrase and phrase.lower() not in seen and phrase.lower() != prefix.lower():
            seen.add(phrase.lower())
            words.append(phrase)
    return words[:SUGGEST_LIMIT]
