"use strict";

const $ = (id) => document.getElementById(id);
const selected = new Set();
let state = null;
let renderedKey = "";
let pollTimer = null;
let uploading = false;
let display = { width: 3840, height: 2160 };

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "X-FrameDrive": "1", ...(options.headers || {}) },
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error || `Request failed (${response.status})`);
  return body;
}

function postJson(path, data) {
  return api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

function remember(key, value) {
  try { localStorage.setItem(key, value); } catch (error) { /* private window */ }
}
function recall(key) {
  try { return localStorage.getItem(key); } catch (error) { return null; }
}

function megabytes(bytes) {
  const mb = bytes / 1048576;
  return mb >= 1000 ? `${(mb / 1024).toFixed(1)} GB` : `${Math.round(mb)} MB`;
}

function plural(n, word) {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

const clamp = (value, low, high) => Math.min(Math.max(value, low), high);

// ---------------------------------------------------------------------------
// Status and library
// ---------------------------------------------------------------------------

const TV_LABELS = {
  connected: ["TV is reading the drive", "good"],
  asleep: ["Plugged in, TV is asleep", ""],
  unplugged: ["Not plugged into the TV", "bad"],
  detached: ["Drive is switched off", "bad"],
  unavailable: ["USB drive mode unavailable", "bad"],
};

function renderStatus() {
  const [label, tone] = TV_LABELS[state.tv] || [state.tv, ""];
  $("tv").textContent = label;
  $("tv").className = `pill ${tone}`;
  $("usage").textContent =
    `${plural(state.photos.length, "photo")} · ${megabytes(state.used)} of ${megabytes(state.limit)}`;

  const banner = $("banner");
  const push = $("push");
  const { add, remove } = state.pending;
  const sync = state.sync;
  banner.className = "banner";
  push.hidden = true;

  if (sync.state === "syncing") {
    banner.hidden = false;
    banner.classList.add("busy");
    $("banner-text").textContent =
      "Updating the drive. The TV will see the USB drive unplug and plug back in.";
    return;
  }

  const changes = [];
  if (add) changes.push(`${plural(add, "photo")} to add`);
  if (remove) changes.push(`${plural(remove, "photo")} to remove`);
  const pendingText = changes.length ? `Not on the TV's drive yet: ${changes.join(", ")}.` : "";

  if (sync.state === "error") {
    banner.hidden = false;
    banner.classList.add("error");
    $("banner-text").textContent = `Last update failed: ${sync.message}`;
    push.hidden = false;
    push.textContent = "Try again";
  } else if (pendingText) {
    banner.hidden = false;
    $("banner-text").textContent = pendingText;
    push.hidden = false;
    push.textContent = "Push to TV";
  } else {
    banner.hidden = true;
  }
  push.disabled = uploading;
}

function renderGrid() {
  // Rebuild only when the list itself changed, so polling doesn't cause flicker.
  const key = state.photos.map((p) => `${p.name}:${p.on_tv ? 1 : 0}`).join("|");
  if (key !== renderedKey) {
    renderedKey = key;
    const names = new Set(state.photos.map((p) => p.name));
    for (const name of [...selected]) if (!names.has(name)) selected.delete(name);

    $("grid").replaceChildren(
      ...state.photos.map((photo) => {
        const tile = document.createElement("div");
        tile.className = "tile";
        tile.dataset.name = photo.name;

        const open = document.createElement("button");
        open.type = "button";
        open.className = "open";
        open.setAttribute("aria-label", `Adjust the crop of ${photo.name}`);
        const img = document.createElement("img");
        img.src = `/thumb/${photo.name}`;
        img.loading = "lazy";
        img.alt = "";
        open.append(img);
        open.addEventListener("click", () => openLibraryPhoto(photo.name));

        const box = document.createElement("input");
        box.type = "checkbox";
        box.setAttribute("aria-label", `Select ${photo.name}`);
        box.checked = selected.has(photo.name);
        box.addEventListener("change", () => {
          if (box.checked) selected.add(photo.name);
          else selected.delete(photo.name);
          renderSelection();
        });

        tile.append(open, box);
        if (!photo.on_tv) {
          const tag = document.createElement("span");
          tag.className = "tag";
          tag.textContent = "not pushed";
          tile.append(tag);
        }
        return tile;
      })
    );
    $("empty").hidden = state.photos.length > 0;
    $("grid-hint").hidden = state.photos.length === 0;
  }
  renderSelection();
}

function renderSelection() {
  for (const tile of $("grid").children) {
    const on = selected.has(tile.dataset.name);
    tile.classList.toggle("selected", on);
    tile.querySelector("input").checked = on;
  }
  $("selection").hidden = selected.size === 0;
  $("selected-count").textContent = `${selected.size} selected`;
}

async function refresh() {
  clearTimeout(pollTimer);
  try {
    state = await api("/api/state");
    if (state.display.width !== display.width || state.display.height !== display.height || !refresh.sized) {
      refresh.sized = true;
      display = state.display;
      document.documentElement.style.setProperty("--dw", display.width);
      document.documentElement.style.setProperty("--dh", display.height);
    }
    renderStatus();
    renderGrid();
    if (poweringDown === "reboot" && Date.now() - poweredAt > 15000) {
      poweringDown = ""; // it answered again after a restart
      $("power-note").textContent = "The Pi has restarted.";
      setPowerButtons(false);
    }
  } catch (error) {
    $("tv").textContent = poweringDown === "poweroff" ? "Pi is off" : "Can't reach the Pi";
    $("tv").className = "pill bad";
  }
  const busy = state && state.sync.state === "syncing";
  pollTimer = setTimeout(refresh, busy ? 1500 : 5000);
}

// Shutting down or restarting the Pi. Cutting the power instead risks damaging
// the SD card, because the Pi may be in the middle of writing to it.
let poweringDown = "";
let poweredAt = 0;
function setPowerButtons(disabled) {
  $("restart").disabled = disabled;
  $("shutdown").disabled = disabled;
}
async function power(action, question, afterwards) {
  if (!confirm(question)) return;
  try {
    await postJson("/api/power", { action });
  } catch (error) {
    alert(error.message);
    return;
  }
  poweringDown = action;
  poweredAt = Date.now();
  setPowerButtons(true);
  $("power-note").textContent = afterwards;
}
$("restart").addEventListener("click", () => power(
  "reboot",
  "Restart the Pi? The page will be unavailable for about a minute, and the TV will see the USB drive unplug and come back.",
  "Restarting. This page will reconnect by itself in about a minute."
));
$("shutdown").addEventListener("click", () => power(
  "poweroff",
  "Shut down the Pi? To turn it on again you will need to unplug its power and plug it back in.",
  "Shutting down. Wait until the green light has stayed off for ten seconds before unplugging. To turn the Pi on again, unplug the power and plug it back in."
));

// How new pictures are framed until you adjust them: "fill" or "fit".
$("framing").value = recall("framing") === "fit" ? "fit" : "fill";
$("framing").addEventListener("change", () => remember("framing", $("framing").value));
const defaultFrame = () => ({ mode: $("framing").value });

async function uploadFiles(fileList) {
  const files = [...fileList];
  if (!files.length || uploading) return;
  uploading = true;
  const errors = $("upload-errors");
  errors.replaceChildren();
  $("uploads").hidden = false;
  let failed = 0;

  for (const [i, file] of files.entries()) {
    $("upload-progress").textContent = `Adding ${i + 1} of ${files.length}: ${file.name}`;
    const form = new FormData();
    form.append("file", file);
    form.append("frame", JSON.stringify(defaultFrame()));
    try {
      await api("/api/upload", { method: "POST", body: form });
    } catch (error) {
      failed += 1;
      const item = document.createElement("li");
      item.textContent = `${file.name}: ${error.message}`;
      errors.append(item);
    }
    if (i % 3 === 2) refresh();
  }

  uploading = false;
  $("upload-progress").textContent = failed
    ? `Added ${files.length - failed} of ${files.length}. These were skipped:`
    : `Added ${plural(files.length, "photo")}.`;
  if (!failed) setTimeout(() => { if (!uploading) $("uploads").hidden = true; }, 4000);
  refresh();
}

$("files").addEventListener("change", (event) => {
  uploadFiles(event.target.files);
  event.target.value = "";
});

$("push").addEventListener("click", async () => {
  $("push").disabled = true;
  try {
    await api("/api/sync", { method: "POST" });
  } catch (error) {
    alert(error.message);
  }
  refresh();
});

$("delete").addEventListener("click", async () => {
  if (!confirm(`Delete ${plural(selected.size, "photo")} from the Pi?`)) return;
  try {
    await postJson("/api/delete", { names: [...selected] });
    selected.clear();
  } catch (error) {
    alert(error.message);
  }
  refresh();
});

$("clear").addEventListener("click", () => {
  selected.clear();
  renderSelection();
});

// Drag and drop anywhere on the page.
let dragDepth = 0;
const hasFiles = (event) => [...(event.dataTransfer?.types || [])].includes("Files");
window.addEventListener("dragenter", (event) => {
  if (!hasFiles(event)) return;
  dragDepth += 1;
  $("drop").hidden = false;
});
window.addEventListener("dragleave", (event) => {
  if (!hasFiles(event)) return;
  dragDepth = Math.max(0, dragDepth - 1);
  if (!dragDepth) $("drop").hidden = true;
});
window.addEventListener("dragover", (event) => {
  if (hasFiles(event)) event.preventDefault();
});
window.addEventListener("drop", (event) => {
  if (!hasFiles(event)) return;
  event.preventDefault();
  dragDepth = 0;
  $("drop").hidden = true;
  uploadFiles(event.dataTransfer.files);
});

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) refresh();
});

// ---------------------------------------------------------------------------
// Tabs
// ---------------------------------------------------------------------------

function showView(name) {
  for (const view of ["library", "explore"]) {
    $(`view-${view}`).hidden = view !== name;
    $(`tab-${view}`).setAttribute("aria-selected", String(view === name));
  }
  history.replaceState(null, "", name === "explore" ? "#explore" : location.pathname);
  if (name === "explore") startExplore();
}
$("tab-library").addEventListener("click", () => showView("library"));
$("tab-explore").addEventListener("click", () => showView("explore"));

// ---------------------------------------------------------------------------
// Framing editor
//
// The stage has the TV's proportions. The picture sits inside it and can be
// dragged and zoomed; what shows in the stage is what the TV will show.
//   zoom 1   = the picture just covers the screen
//   zoom < 1 = zoomed out, down to the whole picture with background beside it
//   cx, cy   = the point of the picture (0..1) at the centre of the screen
// The Pi renders the photo with the same arithmetic (framedrive_web.py).
// ---------------------------------------------------------------------------

const ZOOM_MAX = 5;
const frame = { aspect: 0, cx: 0.5, cy: 0.5, zoom: 1, bg: "#000000", sourceWidth: 0 };
const displayAspect = () => display.width / display.height;
const wholeZoom = () => Math.min(displayAspect() / frame.aspect, frame.aspect / displayAspect());

function viewSize() {
  return {
    vw: Math.min(1, displayAspect() / frame.aspect) / frame.zoom,
    vh: Math.min(1, frame.aspect / displayAspect()) / frame.zoom,
  };
}

function setFraming(mode) {
  frame.zoom = mode === "fit" ? wholeZoom() : 1;
  frame.cx = 0.5;
  frame.cy = 0.5;
  paintFrame();
}

function paintFrame() {
  const img = $("stage-img");
  if (!frame.aspect) {
    img.hidden = true;
    return;
  }
  frame.zoom = clamp(frame.zoom, wholeZoom(), ZOOM_MAX);
  const { vw, vh } = viewSize();
  // An axis the picture does not cover stays centred; otherwise no gap may show.
  frame.cx = vw >= 1 ? 0.5 : clamp(frame.cx, vw / 2, 1 - vw / 2);
  frame.cy = vh >= 1 ? 0.5 : clamp(frame.cy, vh / 2, 1 - vh / 2);

  const stage = $("stage").getBoundingClientRect();
  const shownW = stage.width / vw;
  const shownH = stage.height / vh;
  img.hidden = false;
  img.style.width = `${shownW}px`;
  img.style.height = `${shownH}px`;
  img.style.left = `${-(frame.cx - vw / 2) * shownW}px`;
  img.style.top = `${-(frame.cy - vh / 2) * shownH}px`;
  $("stage").style.background = frame.bg;
  $("bg").value = frame.bg;

  const span = Math.log(ZOOM_MAX / wholeZoom());
  $("zoom").value = span > 0 ? Math.round((Math.log(frame.zoom / wholeZoom()) / span) * 1000) : 0;

  const note = $("frame-note");
  const bars = vw > 1.001 || vh > 1.001;
  const usedPixels = Math.round(Math.min(vw, 1) * frame.sourceWidth);
  const screenPixels = display.width * Math.min(1, 1 / vw);
  note.className = "note";
  if (frame.sourceWidth && usedPixels < screenPixels * 0.6) {
    note.className = "note warn";
    note.textContent =
      `This part of the picture is only ${usedPixels} pixels wide, so it will look soft on the TV.`;
  } else if (bars) {
    note.textContent = "The picture does not cover the screen; the rest is the background colour.";
  } else {
    note.textContent = "Drag the picture to choose what the TV shows. Scroll, pinch or use the slider to zoom.";
  }
}

const currentFrame = () => ({ cx: frame.cx, cy: frame.cy, zoom: frame.zoom, bg: frame.bg });

function zoomBy(factor) {
  frame.zoom *= factor;
  paintFrame();
}

function panBy(dxPixels, dyPixels) {
  const stage = $("stage").getBoundingClientRect();
  const { vw, vh } = viewSize();
  frame.cx -= (dxPixels * vw) / stage.width;
  frame.cy -= (dyPixels * vh) / stage.height;
  paintFrame();
}

const pointers = new Map();
const pinchDistance = () => {
  const [a, b] = [...pointers.values()];
  return Math.hypot(a.x - b.x, a.y - b.y);
};
$("stage").addEventListener("pointerdown", (event) => {
  $("stage").setPointerCapture(event.pointerId);
  pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
  $("stage").classList.add("dragging");
});
$("stage").addEventListener("pointermove", (event) => {
  const last = pointers.get(event.pointerId);
  if (!last || !frame.aspect) return;
  const before = pointers.size === 2 ? pinchDistance() : 0;
  pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
  if (pointers.size === 1) {
    panBy(event.clientX - last.x, event.clientY - last.y);
  } else if (pointers.size === 2 && before > 0) {
    zoomBy(pinchDistance() / before);
  }
});
for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
  $("stage").addEventListener(type, (event) => {
    pointers.delete(event.pointerId);
    if (!pointers.size) $("stage").classList.remove("dragging");
  });
}
$("stage").addEventListener("wheel", (event) => {
  if (!frame.aspect) return;
  event.preventDefault();
  zoomBy(Math.exp(-event.deltaY * 0.0015));
}, { passive: false });
$("stage").addEventListener("keydown", (event) => {
  const step = 24;
  const moves = { ArrowLeft: [step, 0], ArrowRight: [-step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] };
  if (moves[event.key]) panBy(...moves[event.key]);
  else if (event.key === "+" || event.key === "=") zoomBy(1.1);
  else if (event.key === "-") zoomBy(1 / 1.1);
  else return;
  event.preventDefault();
});
$("zoom").addEventListener("input", () => {
  frame.zoom = wholeZoom() * Math.exp(($("zoom").value / 1000) * Math.log(ZOOM_MAX / wholeZoom()));
  paintFrame();
});
$("frame-fill").addEventListener("click", () => setFraming("fill"));
$("frame-fit").addEventListener("click", () => setFraming("fit"));
$("bg").addEventListener("input", () => {
  frame.bg = $("bg").value;
  paintFrame();
});
new ResizeObserver(paintFrame).observe($("stage"));

// ---------------------------------------------------------------------------
// The picture dialog: frames a picture from Explore before adding it, or
// re-frames one that is already in the library.
// ---------------------------------------------------------------------------

const viewer = { mode: null, item: null, name: null, session: 0, saving: false, problem: "" };

function showPicture(url, sharperUrl, knownAspect, initialFrame) {
  const session = ++viewer.session;
  const img = $("stage-img");
  frame.aspect = knownAspect || 0;
  frame.bg = (initialFrame && initialFrame.bg) || "#000000";
  const place = () => {
    if (initialFrame && initialFrame.zoom) Object.assign(frame, initialFrame);
    else setFraming((initialFrame && initialFrame.mode) || "fill");
    paintFrame();
  };
  if (frame.aspect) place();
  img.referrerPolicy = "no-referrer";
  img.onload = () => {
    if (session !== viewer.session || frame.aspect) return;
    frame.aspect = img.naturalWidth / img.naturalHeight; // size was not known in advance
    place();
  };
  img.src = url;
  if (sharperUrl && sharperUrl !== url) {
    const sharper = new Image();
    sharper.referrerPolicy = "no-referrer";
    sharper.onload = () => {
      if (session === viewer.session) img.src = sharperUrl; // same picture, more detail
    };
    sharper.src = sharperUrl;
  }
  paintFrame();
}

function openViewer(item) {
  Object.assign(viewer, { mode: "explore", item, name: null, saving: false, problem: "" });
  frame.sourceWidth = item.width || 0;
  const source = explore.sources.find((s) => s.id === item.source);
  const size = item.width && item.height ? `${item.width} × ${item.height} px` : "";
  $("viewer-title").textContent = item.title;
  $("viewer-meta").textContent = [byline(item), size, item.license].filter(Boolean).join(" · ");
  $("viewer-link").href = item.page || "#";
  $("viewer-link").hidden = !item.page;
  $("viewer-link").textContent = source ? `View on ${source.name}` : "View source";
  $("viewer").showModal();
  showPicture(
    item.thumb, item.preview,
    item.width && item.height ? item.width / item.height : 0,
    defaultFrame()
  );
  paintViewer();
}

async function openLibraryPhoto(name) {
  let info;
  try {
    info = await api(`/api/photo/${name}/frame`);
  } catch (error) {
    alert(error.message);
    return;
  }
  Object.assign(viewer, { mode: "library", item: null, name, saving: false, problem: "" });
  frame.sourceWidth = info.width || 0;
  $("viewer-title").textContent = name.replace(/-[0-9a-f]{8}\.jpg$/, "").replace(/-/g, " ");
  $("viewer-meta").textContent =
    `Original: ${info.width} × ${info.height} px · On the TV: ${display.width} × ${display.height} px`;
  $("viewer-link").href = `/photo/${name}`;
  $("viewer-link").hidden = false;
  $("viewer-link").textContent = "Open what the TV gets";
  $("viewer").showModal();
  showPicture(info.image, null, info.width / info.height, info.frame || { mode: "fill" });
  paintViewer();
}

function paintViewer() {
  const add = $("viewer-add");
  const status = $("viewer-status");
  status.className = "note";
  if (viewer.mode === "library") {
    add.textContent = viewer.saving ? "Saving…" : "Save";
    add.disabled = viewer.saving;
    status.textContent = viewer.saving ? "Rendering the photo on the Pi…" : viewer.problem;
    if (viewer.problem && !viewer.saving) status.className = "note problem";
    return;
  }
  if (viewer.mode !== "explore") return;
  const progress = explore.status.get(itemKey(viewer.item));
  const failed = progress && progress !== "adding" && progress !== "added";
  add.textContent = progress === "adding" ? "Adding…" : progress === "added" ? "Added" : failed ? "Try again" : "Add to my photos";
  add.disabled = progress === "adding" || progress === "added";
  if (failed) status.className = "note problem";
  status.textContent =
    progress === "adding" ? "Downloading and converting on the Pi…"
    : progress === "added" ? "In My photos. Press Push to TV when you are ready."
    : failed ? progress : "";
}

async function saveLibraryPhoto() {
  const name = viewer.name;
  viewer.saving = true;
  viewer.problem = "";
  paintViewer();
  try {
    const saved = await postJson(`/api/photo/${name}/frame`, { frame: currentFrame() });
    if (selected.delete(name)) selected.add(saved.name);
    if (viewer.name === name) $("viewer").close();
    refresh();
  } catch (error) {
    viewer.problem = error.message;
  }
  viewer.saving = false;
  if (viewer.mode === "library") paintViewer();
}

$("viewer-add").addEventListener("click", () => {
  if (viewer.mode === "library") saveLibraryPhoto();
  else if (viewer.mode === "explore") addPicture(viewer.item, currentFrame());
});
$("viewer-close").addEventListener("click", () => $("viewer").close());
$("viewer").addEventListener("click", (event) => {
  if (event.target === $("viewer")) $("viewer").close(); // click on the backdrop
});
$("viewer").addEventListener("close", () => {
  viewer.mode = null;
  viewer.session += 1;
  pointers.clear();
  $("stage-img").removeAttribute("src");
  frame.aspect = 0;
});

// ---------------------------------------------------------------------------
// Explore: search open collections and add pictures to the library
// ---------------------------------------------------------------------------

const SUGGESTIONS = [
  "Hokusai", "Monet water lilies", "Van Gogh", "Turner seascape", "Hiroshige",
  "botanical illustration", "Audubon birds", "antique map", "Hubble nebula", "Vermeer",
];

const explore = {
  started: false,
  sources: [],
  source: recall("source") || "commons",
  mode: "idle", // "idle" | "search" | "feed"
  feed: "",
  query: "",
  page: 0,
  items: [],
  more: false,
  loading: false,
  request: 0,
  status: new Map(), // "source:id" -> "adding" | "added" | error text
};
const itemKey = (item) => `${item.source}:${item.id}`;

async function startExplore() {
  if (explore.started) return;
  explore.started = true;

  $("suggestion-chips").replaceChildren(
    ...SUGGESTIONS.map((text) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.textContent = text;
      chip.addEventListener("click", () => {
        $("q").value = text;
        runSearch();
      });
      return chip;
    })
  );

  try {
    explore.sources = (await api("/api/explore/sources")).sources;
  } catch (error) {
    explore.started = false;
    exploreMessage(`Could not load the list of collections: ${error.message}`);
    return;
  }
  if (!explore.sources.some((s) => s.id === explore.source)) explore.source = explore.sources[0].id;
  renderSources();
  browseOrIdle();
}

const currentSource = () => explore.sources.find((s) => s.id === explore.source);

// With nothing typed in the search box, show one of the collection's feeds
// if it has any, so there is something to look at straight away.
function browseOrIdle() {
  const feeds = currentSource().feeds;
  if (!feeds.length) {
    explore.request += 1;
    Object.assign(explore, { mode: "idle", query: "", items: [], more: false });
    $("results").replaceChildren();
    $("more").hidden = true;
    exploreMessage("");
    renderSources();
    return;
  }
  const remembered = recall(`feed:${explore.source}`);
  showFeed(feeds.some((f) => f.id === remembered) ? remembered : feeds[0].id);
}

function showFeed(feedId) {
  Object.assign(explore, { mode: "feed", feed: feedId, query: "" });
  remember(`feed:${explore.source}`, feedId);
  $("q").value = "";
  loadResults();
}

function runSearch() {
  const query = $("q").value.trim();
  if (!query) {
    browseOrIdle();
    return;
  }
  Object.assign(explore, { mode: "search", query });
  loadResults();
}

function renderSources() {
  $("sources").replaceChildren(
    ...explore.sources.map((source) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.setAttribute("role", "radio");
      chip.setAttribute("aria-checked", String(source.id === explore.source));
      chip.textContent = source.name;
      chip.addEventListener("click", () => {
        explore.source = source.id;
        remember("source", source.id);
        if (explore.mode === "search") loadResults(); // same words, other collection
        else browseOrIdle();
      });
      return chip;
    })
  );
  const current = currentSource();
  $("source-note").textContent = current.note;
  $("feeds-row").hidden = current.feeds.length === 0;
  $("feeds").replaceChildren(
    ...current.feeds.map((feed) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.setAttribute("role", "radio");
      chip.setAttribute("aria-checked", String(explore.mode === "feed" && explore.feed === feed.id));
      chip.textContent = feed.name;
      chip.addEventListener("click", () => showFeed(feed.id));
      return chip;
    })
  );
  $("suggestions").hidden = explore.mode !== "idle";
}

function exploreMessage(text) {
  $("explore-message").textContent = text;
  $("explore-message").hidden = !text;
}

// Loads the current search or feed: its first page, or the next one.
async function loadResults(nextPage = false) {
  const request = ++explore.request; // a newer request makes older answers irrelevant
  if (!nextPage) {
    explore.page = 0;
    explore.items = [];
    explore.more = false;
    $("results").replaceChildren();
    renderSources();
  }
  explore.loading = true;
  $("more").hidden = true;
  exploreMessage(nextPage ? "" : explore.mode === "feed" ? "Loading…" : "Searching…");

  try {
    const params = new URLSearchParams({ source: explore.source, page: explore.page + 1 });
    if (explore.mode === "feed") params.set("feed", explore.feed);
    else params.set("q", explore.query);
    const found = await api(`/api/explore/${explore.mode === "feed" ? "feed" : "search"}?${params}`);
    if (request !== explore.request) return;
    explore.page += 1;
    explore.more = found.more;
    const known = new Set(explore.items.map(itemKey));
    const fresh = found.items.filter((item) => !known.has(itemKey(item)));
    explore.items.push(...fresh);
    $("results").append(...fresh.map(resultTile));
    exploreMessage("");
  } catch (error) {
    if (request !== explore.request) return;
    exploreMessage(`Could not load pictures: ${error.message}`);
  }
  explore.loading = false;
  applyLandscapeFilter();
}

function isPortrait(item) {
  return item.width > 0 && item.height > 0 && item.width <= item.height;
}

function applyLandscapeFilter() {
  const only = $("landscape").checked;
  let shown = 0;
  for (const tile of $("results").children) {
    tile.hidden = only && tile.dataset.portrait === "1";
    if (!tile.hidden) shown += 1;
  }
  $("more").hidden = !explore.more || explore.loading;
  if (explore.loading || explore.mode === "idle") return;
  if ($("explore-message").textContent.startsWith("Could not load")) return;
  if (!explore.items.length) {
    exploreMessage(explore.mode === "feed" ? "This feed is empty at the moment." : "Nothing found. Try other words or another collection.");
  } else if (!shown) {
    exploreMessage("Only portrait pictures so far. Untick Landscape only, or load more.");
  } else {
    exploreMessage("");
  }
}

function byline(item) {
  return [item.creator, item.date].filter(Boolean).join(" · ");
}

function resultTile(item) {
  const tile = document.createElement("figure");
  tile.className = "result";
  tile.dataset.key = itemKey(item);
  tile.dataset.portrait = isPortrait(item) ? "1" : "0";

  const picture = document.createElement("button");
  picture.type = "button";
  picture.className = "frame";
  picture.setAttribute("aria-label", `Look at and crop ${item.title}`);
  const img = document.createElement("img");
  img.src = item.thumb;
  img.alt = "";
  img.loading = "lazy";
  img.referrerPolicy = "no-referrer";
  picture.append(img);
  picture.addEventListener("click", () => openViewer(item));

  const caption = document.createElement("figcaption");
  const text = document.createElement("div");
  text.className = "text";
  const title = document.createElement("div");
  title.className = "title";
  title.textContent = item.title;
  const by = document.createElement("div");
  by.className = "by";
  by.textContent = byline(item);
  const problem = document.createElement("div");
  problem.className = "problem";
  text.append(title, by, problem);

  const add = document.createElement("button");
  add.type = "button";
  add.className = "add";
  add.addEventListener("click", () => addPicture(item, defaultFrame()));
  caption.append(text, add);

  tile.append(picture, caption);
  paintStatus(tile, item);
  return tile;
}

function paintStatus(tile, item) {
  const status = explore.status.get(itemKey(item));
  const add = tile.querySelector(".add");
  const failed = status && status !== "adding" && status !== "added";
  add.textContent = status === "adding" ? "Adding…" : status === "added" ? "Added" : failed ? "Retry" : "Add";
  add.disabled = status === "adding" || status === "added";
  add.classList.toggle("done", status === "added");
  add.setAttribute("aria-label", `${add.textContent}: ${item.title}`);
  tile.querySelector(".problem").textContent = failed ? status : "";
}

function setStatus(item, status) {
  explore.status.set(itemKey(item), status);
  for (const tile of $("results").children) {
    if (tile.dataset.key === itemKey(item)) paintStatus(tile, item);
  }
  if (viewer.mode === "explore" && itemKey(viewer.item) === itemKey(item)) paintViewer();
}

// One download at a time: the Pi converts each picture and has little memory.
let importQueue = Promise.resolve();
function addPicture(item, framing) {
  const current = explore.status.get(itemKey(item));
  if (current === "adding" || current === "added") return;
  setStatus(item, "adding");
  importQueue = importQueue.then(async () => {
    try {
      await postJson("/api/explore/import", { source: item.source, id: item.id, frame: framing });
      setStatus(item, "added");
      refresh();
    } catch (error) {
      setStatus(item, error.message);
    }
  });
}

$("search-form").addEventListener("submit", (event) => {
  event.preventDefault();
  runSearch();
});
$("more").addEventListener("click", () => loadResults(true));
$("landscape").checked = recall("landscape") === "1";
$("landscape").addEventListener("change", () => {
  remember("landscape", $("landscape").checked ? "1" : "0");
  applyLandscapeFilter();
});

if (location.hash === "#explore") showView("explore");
refresh();
