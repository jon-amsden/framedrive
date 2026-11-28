"use strict";

const $ = (id) => document.getElementById(id);
// The copy of this page on the TV screen is opened with ?tv and is driven by
// the remote: arrows move a highlight, OK presses it, Back steps out.
const tv = "tv" in document.documentElement.dataset;
const selected = new Set();
let state = null;
let renderedKey = "";
let pollTimer = null;
let uploading = false;
let display = { width: 3840, height: 2160 };
let currentView = "library";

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
// Questions and messages (the browser's own pop-ups cannot be used on the TV)
// ---------------------------------------------------------------------------

function ask(question, yes, { danger = false, cancel = "Cancel" } = {}) {
  return new Promise((resolve) => {
    const dialog = $("ask");
    $("ask-text").textContent = question;
    $("ask-yes").textContent = yes;
    $("ask-yes").className = danger ? "danger" : "primary";
    $("ask-no").textContent = cancel;
    $("ask-no").hidden = !cancel;
    dialog.returnValue = "";
    dialog.onclose = () => resolve(dialog.returnValue === "yes");
    dialog.showModal();
    (cancel ? $("ask-no") : $("ask-yes")).focus();
  });
}
const tell = (message) => ask(message, "OK", { cancel: "" });
$("ask-yes").addEventListener("click", () => $("ask").close("yes"));
$("ask-no").addEventListener("click", () => $("ask").close("no"));

// ---------------------------------------------------------------------------
// Status and library
// ---------------------------------------------------------------------------

const TV_LABELS = {
  connected: ["TV is reading the drive", "good"],
  asleep: ["Plugged in, TV is asleep", ""],
  unplugged: ["USB not plugged into the TV", "bad"],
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
  const show = (tone, text) => {
    banner.className = `banner ${tone}`;
    $("banner-text").textContent = text;
    $("banner-done").hidden = tone !== "done";
    banner.hidden = false;
  };
  push.hidden = true;
  push.disabled = uploading;

  // With automatic saving on, the instructions for doing it by hand step aside.
  $("import-auto").hidden = !state.auto_import;
  $("import-manual").hidden = Boolean(state.auto_import);

  if (sync.state === "syncing") {
    show("busy", sync.step === "import"
      ? "The Pi is pressing the TV's buttons to save the new photos. Leave the TV's remote alone until it has finished."
      : "Updating the drive. The TV will see the USB drive unplug and plug back in.");
    return;
  }

  const changes = [];
  if (add) changes.push(`${plural(add, "photo")} to add`);
  if (remove) changes.push(`${plural(remove, "photo")} to remove`);

  if (sync.state === "error") {
    show("error", `Last update failed: ${sync.message}`);
    push.hidden = false;
    push.textContent = "Try again";
  } else if (changes.length) {
    show("", `Not on the TV's drive yet: ${changes.join(", ")}.`);
    push.hidden = false;
    push.textContent = "Push to TV";
  } else if (
    // Just pushed: say what to do next, once, until it is dismissed.
    sync.state === "ok" && sync.at && state.photos.length &&
    Date.now() / 1000 - sync.at < 1800 && recall("sync-seen") !== String(sync.at)
  ) {
    // The TV cannot tell what it has saved before, so the drive keeps the photos
    // added by this push apart from the rest.
    const folder = sync.folder || "New photos";
    const byHand = `On the TV's USB screen, open the folder “${folder}” and save what is in it. The other folders hold photos from earlier pushes, so skip them to avoid saving a photo twice.`;
    if (sync.new === 0) {
      show("done", "The drive is up to date. This push added no photos, so there is nothing new to save on the TV.");
    } else if (sync.new > 0 && sync.imported === "sent" && typeof sync.saved === "number") {
      // The Pi asked the TV what it holds now, so this is what happened, not a hope.
      let text = sync.saved >= sync.new
        ? `The TV saved the ${plural(sync.new, "new photo")} into Art Mode`
        : `The TV saved ${sync.saved} of the ${plural(sync.new, "new photo")} into Art Mode`;
      text += sync.saved > 0 && sync.mats >= sync.saved ? ", with no mat." : ".";
      if (sync.saved < sync.new) text += ` Save the rest by hand from the folder “${folder}” on the TV's USB screen.`;
      // Seen on a TV whose My Photos stayed the same size however much was added.
      if (sync.removed > 0) text += ` But ${plural(sync.removed, "photo")} the TV held before ${sync.removed === 1 ? "is" : "are"} no longer in its My Photos: it seems to have made room by dropping ${sync.removed === 1 ? "it" : "them"}.`;
      show("done", text);
    } else if (sync.new > 0 && sync.imported === "sent") {
      // The Pi pressed the buttons but cannot see the screen, so it does not know the outcome.
      show("done", `The Pi pressed the TV's buttons to save ${plural(sync.new, "new photo")} into Art Mode. Look for ${sync.new === 1 ? "it" : "them"} in My Photos on the TV. If ${sync.new === 1 ? "it is" : "they are"} not there, save by hand from the folder “${folder}” on the TV's USB screen.`);
    } else if (sync.new > 0 && sync.imported) {
      // The photos stay "new", so pushing again has another go at saving them.
      show("done", `${plural(sync.new, "new photo")} on the drive, but the Pi could not save ${sync.new === 1 ? "it" : "them"} on the TV: ${sync.imported}. Turn the TV on and try again, or do it by hand: ${byHand}`);
      push.hidden = false;
      push.textContent = "Try again";
    } else if (sync.new > 0) {
      show("done", `${plural(sync.new, "new photo")} on the drive. ${byHand}`);
    } else {
      show("done", "The drive is up to date. On the TV, open the USB drive and save the new photos.");
    }
  } else {
    banner.hidden = true;
  }
}

$("banner-done").addEventListener("click", () => {
  remember("sync-seen", String(state.sync.at));
  renderStatus();
});

function renderGrid() {
  // Rebuild only when the list itself changed, so polling doesn't cause flicker.
  const key = state.photos.map((p) => `${p.name}:${p.on_tv ? 1 : 0}`).join("|");
  if (key !== renderedKey) {
    renderedKey = key;
    const names = new Set(state.photos.map((p) => p.name));
    for (const name of [...selected]) if (!names.has(name)) selected.delete(name);
    // If the highlight is on a photo, keep it on the photo in the same place.
    const focusedAt = [...$("grid").children].findIndex((tile) => tile.contains(document.activeElement));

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
        box.className = "pointer-only"; // on the TV, Delete is inside the photo's own screen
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
    if (focusedAt >= 0) {
      const tiles = $("grid").children;
      const next = tiles[Math.min(focusedAt, tiles.length - 1)];
      if (next) focusOn(next.querySelector(".open"));
      else focusFallback();
    }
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

function renderAddress() {
  const { name, ip } = state.address || {};
  const best = name || ip;
  for (const clause of document.querySelectorAll(".address-clause")) {
    clause.textContent = best ? ` at ${best.replace("http://", "")}` : "";
  }
  $("address-card").hidden = !tv || !best;
  if (!best) return;
  const other = document.createElement("small");
  other.textContent = name && ip ? `or ${ip}` : "";
  $("address").replaceChildren(best, other);
}

async function refresh() {
  clearTimeout(pollTimer);
  try {
    state = await api("/api/state");
    reloadIfUpdated();
    if (state.display.width !== display.width || state.display.height !== display.height || !refresh.sized) {
      refresh.sized = true;
      display = state.display;
      document.documentElement.style.setProperty("--dw", display.width);
      document.documentElement.style.setProperty("--dh", display.height);
    }
    renderStatus();
    renderGrid();
    renderAddress();
    if (poweringDown === "reboot" && Date.now() - poweredAt > 15000) {
      poweringDown = ""; // it answered again after a restart
      $("power-note").textContent = "The Pi has restarted.";
      setPowerButtons(false);
    }
    if (tv && !refresh.focused) {
      refresh.focused = true;
      focusFallback(); // the remote needs somewhere to start
    } else if (tv) {
      focusFallback.ifLost(); // e.g. the button the highlight was on has gone
    }
  } catch (error) {
    $("tv").textContent = poweringDown === "poweroff" ? "Pi is off" : "Can't reach the Pi";
    $("tv").className = "pill bad";
  }
  const busy = state && state.sync.state === "syncing";
  pollTimer = setTimeout(refresh, busy ? 1500 : 5000);
}

// The TV's copy of the page stays open for weeks. After an update to FrameDrive,
// load the new page (once per version, and never in the middle of something).
function reloadIfUpdated() {
  const mine = document.documentElement.dataset.v;
  if (!tv || !mine || !state.version || state.version === mine) return;
  if ($("viewer").open || $("ask").open) return;
  try {
    if (sessionStorage.getItem("reloaded") === state.version) return;
    sessionStorage.setItem("reloaded", state.version);
  } catch (error) {
    return;
  }
  location.reload();
}

// Shutting down or restarting the Pi. Cutting the power instead risks damaging
// the SD card, because the Pi may be in the middle of writing to it.
let poweringDown = "";
let poweredAt = 0;
function setPowerButtons(disabled) {
  $("restart").disabled = disabled;
  $("shutdown").disabled = disabled;
}
async function power(action, question, yes, afterwards) {
  if (!(await ask(question, yes))) return;
  try {
    await postJson("/api/power", { action });
  } catch (error) {
    tell(error.message);
    return;
  }
  poweringDown = action;
  poweredAt = Date.now();
  focusOn($("tab-settings")); // the buttons are about to be disabled
  setPowerButtons(true);
  $("power-note").textContent = afterwards;
}
$("restart").addEventListener("click", () => power(
  "reboot",
  "Restart the Pi? This page will be unavailable for about a minute, and the TV will see the USB drive unplug and come back.",
  "Restart",
  tv ? "Restarting. This screen will come back by itself in about a minute."
     : "Restarting. This page will reconnect by itself in about a minute."
));
$("shutdown").addEventListener("click", () => power(
  "poweroff",
  "Shut down the Pi? To turn it on again you will need to unplug its power and plug it back in.",
  "Shut down",
  "Shutting down. Wait until the green light has stayed off for ten seconds before unplugging. To turn the Pi on again, unplug the power and plug it back in."
));

// How new pictures are framed until you adjust them: "fill" or "fit".
let framingDefault = recall("framing") === "fit" ? "fit" : "fill";
function paintFramingDefault() {
  for (const option of $("framing").children) {
    option.setAttribute("aria-checked", String(option.dataset.value === framingDefault));
  }
}
for (const option of $("framing").children) {
  option.addEventListener("click", () => {
    framingDefault = option.dataset.value;
    remember("framing", framingDefault);
    paintFramingDefault();
  });
}
paintFramingDefault();
const defaultFrame = () => ({ mode: framingDefault });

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
  focusFallback(); // the button is about to disappear
  $("push").disabled = true;
  try {
    await api("/api/sync", { method: "POST" });
  } catch (error) {
    tell(error.message);
  }
  refresh();
});

async function deletePhotos(names) {
  if (!(await ask(`Delete ${plural(names.length, "photo")} from the Pi?`, "Delete", { danger: true }))) return false;
  try {
    await postJson("/api/delete", { names });
  } catch (error) {
    tell(error.message);
    return false;
  }
  for (const name of names) selected.delete(name);
  refresh();
  return true;
}

$("delete").addEventListener("click", () => deletePhotos([...selected]));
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

const VIEWS = ["library", "explore", "settings"];

function showView(name) {
  currentView = name;
  for (const view of VIEWS) {
    $(`view-${view}`).hidden = view !== name;
    $(`tab-${view}`).setAttribute("aria-selected", String(view === name));
  }
  hideKeys();
  history.replaceState(null, "", name === "library" ? location.pathname + location.search : `#${name}`);
  if (name === "explore") startExplore();
}
for (const view of VIEWS) $(`tab-${view}`).addEventListener("click", () => showView(view));

// ---------------------------------------------------------------------------
// Framing editor
//
// The stage has the TV's proportions. The picture sits inside it and can be
// moved and zoomed; what shows in the stage is what the TV will show.
//   zoom 1   = the picture just covers the screen
//   zoom < 1 = zoomed out, down to the whole picture with background beside it
//   cx, cy   = the point of the picture (0..1) at the centre of the screen
// The Pi renders the photo with the same arithmetic (framedrive_web.py).
// ---------------------------------------------------------------------------

const ZOOM_MAX = 5;
const SWATCHES = ["#000000", "#ffffff", "#2a2a2a", "#8c8c8c", "#e9e4d8", "#1f2a36"];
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
  for (const swatch of $("swatches").children) {
    swatch.setAttribute("aria-checked", String(swatch.dataset.value === frame.bg.toLowerCase()));
  }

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
  } else if (tv) {
    note.textContent = "To choose what the TV shows, go up to the picture and press OK. Zoom with − and +.";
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

// With keys or a remote: OK on the picture starts moving it, the arrows move
// it, and OK or Back stops. (Otherwise the arrows could never leave the picture.)
let moving = false;
function setMoving(on) {
  moving = on;
  $("stage").classList.toggle("moving", on);
  paintStageHint();
}
function paintStageHint() {
  const stage = $("stage");
  const ok = tv ? "OK" : "Enter";
  const focused = document.activeElement === stage && (tv || stage.matches(":focus-visible"));
  $("stage-hint").textContent =
    !focused ? "" : moving ? `Arrows move the picture · ${ok} when done` : `Press ${ok} to move the picture`;
}
$("stage").addEventListener("focus", paintStageHint);
$("stage").addEventListener("blur", () => setMoving(false));
$("stage").addEventListener("keydown", (event) => {
  if (event.key === "+" || event.key === "=") zoomBy(1.1);
  else if (event.key === "-") zoomBy(1 / 1.1);
  else return;
  event.preventDefault();
});

$("zoom").addEventListener("input", () => {
  frame.zoom = wholeZoom() * Math.exp(($("zoom").value / 1000) * Math.log(ZOOM_MAX / wholeZoom()));
  paintFrame();
});
$("zoom-in").addEventListener("click", () => zoomBy(1.15));
$("zoom-out").addEventListener("click", () => zoomBy(1 / 1.15));
$("frame-fill").addEventListener("click", () => setFraming("fill"));
$("frame-fit").addEventListener("click", () => setFraming("fit"));
$("bg").addEventListener("input", () => {
  frame.bg = $("bg").value;
  paintFrame();
});
$("swatches").replaceChildren(
  ...SWATCHES.map((colour) => {
    const swatch = document.createElement("button");
    swatch.type = "button";
    swatch.setAttribute("role", "radio");
    swatch.setAttribute("aria-label", `Background ${colour}`);
    swatch.dataset.value = colour;
    swatch.style.setProperty("--swatch", colour);
    swatch.addEventListener("click", () => {
      frame.bg = colour;
      paintFrame();
    });
    return swatch;
  })
);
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
  $("viewer-delete").hidden = true;
  $("viewer").showModal();
  showPicture(
    item.thumb, item.preview,
    item.width && item.height ? item.width / item.height : 0,
    defaultFrame()
  );
  paintViewer();
  focusViewer();
}

async function openLibraryPhoto(name) {
  let info;
  try {
    info = await api(`/api/photo/${name}/frame`);
  } catch (error) {
    tell(error.message);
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
  $("viewer-delete").hidden = false;
  $("viewer").showModal();
  showPicture(info.image, null, info.width / info.height, info.frame || { mode: "fill" });
  paintViewer();
  focusViewer();
}

// Start on the main button, so that OK, OK adds a picture.
function focusViewer() {
  focusOn($("viewer-add").disabled ? $("viewer-close") : $("viewer-add"));
}

function paintViewer() {
  const add = $("viewer-add");
  const status = $("viewer-status");
  status.className = "note";
  if (viewer.mode === "library") {
    add.textContent = viewer.saving ? "Saving…" : "Save";
    add.disabled = viewer.saving;
    $("viewer-delete").disabled = viewer.saving;
    status.textContent = viewer.saving ? "Rendering the photo on the Pi…" : viewer.problem;
    if (viewer.problem && !viewer.saving) status.className = "note problem";
  } else if (viewer.mode === "explore") {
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
  // A button that has just been disabled cannot keep the highlight.
  if ($("viewer").open && $("viewer").contains(document.activeElement) && document.activeElement.disabled) {
    focusOn($("viewer-close"));
  }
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
  if (viewer.mode === "library") {
    saveLibraryPhoto();
  } else if (viewer.mode === "explore") {
    addPicture(viewer.item, currentFrame());
    // On the TV, carry on browsing straight away; the tile shows how it went.
    if (tv) $("viewer").close();
  }
});
$("viewer-delete").addEventListener("click", async () => {
  const name = viewer.name;
  if ((await deletePhotos([name])) && viewer.name === name) $("viewer").close();
});
$("viewer-close").addEventListener("click", () => $("viewer").close());
$("viewer").addEventListener("click", (event) => {
  if (event.target === $("viewer")) $("viewer").close(); // click on the backdrop
});
$("viewer").addEventListener("close", () => {
  viewer.mode = null;
  viewer.session += 1;
  pointers.clear();
  setMoving(false);
  $("stage-img").removeAttribute("src");
  frame.aspect = 0;
  if (tv) setTimeout(focusFallback.ifLost, 0);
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
  feedsShown: "", // the collection whose feeds are on screen
  focusResults: false, // move the highlight to the first result when it arrives
  status: new Map(), // "source:id" -> "adding" | "added" | error text
};
const itemKey = (item) => `${item.source}:${item.id}`;

function chip(text, onClick) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = text;
  button.addEventListener("click", onClick);
  return button;
}

async function startExplore() {
  if (explore.started) return;
  explore.started = true;

  $("suggestion-chips").replaceChildren(
    ...SUGGESTIONS.map((text) => chip(text, () => {
      $("q").value = text;
      explore.focusResults = tv;
      runSearch();
    }))
  );

  try {
    explore.sources = (await api("/api/explore/sources")).sources;
  } catch (error) {
    explore.started = false;
    exploreMessage(`Could not load the list of collections: ${error.message}`);
    return;
  }
  if (!explore.sources.some((s) => s.id === explore.source)) explore.source = explore.sources[0].id;
  $("sources").replaceChildren(
    ...explore.sources.map((source) => {
      const button = chip(source.name, () => {
        explore.source = source.id;
        remember("source", source.id);
        if (explore.mode === "search") loadResults(); // same words, other collection
        else browseOrIdle();
      });
      button.setAttribute("role", "radio");
      button.dataset.id = source.id;
      return button;
    })
  );
  browseOrIdle();
}

const currentSource = () => explore.sources.find((s) => s.id === explore.source);

// With nothing typed in the search box, show one of the collection's feeds
// if it has any, so there is something to look at straight away.
function browseOrIdle() {
  const feeds = currentSource().feeds;
  if (!feeds.length) {
    explore.request += 1;
    Object.assign(explore, { mode: "idle", query: "", items: [], more: false, loading: false });
    $("results").replaceChildren();
    $("more").hidden = true;
    exploreMessage("");
    paintSources();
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
  hideKeys();
  if (!query) {
    browseOrIdle();
    return;
  }
  Object.assign(explore, { mode: "search", query });
  loadResults();
}

// Marks the chosen collection and feed. The chips themselves are only built
// when they change, so the remote's highlight stays where it is.
function paintSources() {
  const current = currentSource();
  for (const button of $("sources").children) {
    button.setAttribute("aria-checked", String(button.dataset.id === explore.source));
  }
  $("source-note").textContent = current.note;
  $("feeds-row").hidden = current.feeds.length === 0;
  if (explore.feedsShown !== explore.source) {
    explore.feedsShown = explore.source;
    $("feeds").replaceChildren(
      ...current.feeds.map((feed) => {
        const button = chip(feed.name, () => showFeed(feed.id));
        button.setAttribute("role", "radio");
        button.dataset.id = feed.id;
        return button;
      })
    );
  }
  for (const button of $("feeds").children) {
    button.setAttribute("aria-checked", String(explore.mode === "feed" && explore.feed === button.dataset.id));
  }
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
    paintSources();
  }
  explore.loading = true;
  if ($("more") === document.activeElement) {
    // "More results" is about to go: rest on the last picture, next to the new ones.
    const frames = $("results").querySelectorAll(".result:not([hidden]) .frame");
    if (frames.length) focusOn(frames[frames.length - 1]);
  }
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
  if (explore.focusResults) {
    explore.focusResults = false;
    const first = $("results").querySelector(".result:not([hidden]) .frame");
    if (first) focusOn(first);
  }
}

function isPortrait(item) {
  return item.width > 0 && item.height > 0 && item.width <= item.height;
}

let landscapeOnly = recall("landscape") === "1";
function applyLandscapeFilter() {
  $("landscape").setAttribute("aria-checked", String(landscapeOnly));
  let shown = 0;
  for (const tile of $("results").children) {
    tile.hidden = landscapeOnly && tile.dataset.portrait === "1";
    if (!tile.hidden) shown += 1;
  }
  $("more").hidden = !explore.more || explore.loading;
  if (explore.loading || explore.mode === "idle") return;
  if ($("explore-message").textContent.startsWith("Could not load")) return;
  if (!explore.items.length) {
    exploreMessage(explore.mode === "feed" ? "This feed is empty at the moment." : "Nothing found. Try other words or another collection.");
  } else if (!shown) {
    exploreMessage("Only portrait pictures so far. Turn off Landscape only, or load more.");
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
  const badge = document.createElement("div");
  badge.className = "badge tv-only";
  const problem = document.createElement("div");
  problem.className = "problem";
  text.append(title, by, badge, problem);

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
  tile.querySelector(".badge").textContent =
    status === "adding" ? "Adding…" : status === "added" ? "✓ In My photos" : "";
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
  explore.focusResults = tv;
  runSearch();
});
$("more").addEventListener("click", () => loadResults(true));
$("landscape").addEventListener("click", () => {
  landscapeOnly = !landscapeOnly;
  remember("landscape", landscapeOnly ? "1" : "0");
  applyLandscapeFilter();
});
applyLandscapeFilter();

// The on-screen keyboard: on the TV, OK on the search box opens it.
const KEY_ROWS = ["1234567890", "qwertyuiop", "asdfghjkl'", "zxcvbnm-"];
function buildKeys() {
  const key = (label, action, className = "") => {
    const button = chip(label, action);
    button.className = className;
    return button;
  };
  const type = (text) => () => {
    $("q").value += text;
  };
  const keys = [];
  for (const row of KEY_ROWS) for (const letter of row) keys.push(key(letter, type(letter)));
  keys.push(
    key("⌫", () => { $("q").value = $("q").value.slice(0, -1); }, "wide"),
    key("Space", type(" "), "wider"),
    key("Clear", () => { $("q").value = ""; }, "wide"),
    key("Search", () => { explore.focusResults = true; runSearch(); }, "wider primary")
  );
  $("keys").replaceChildren(...keys);
}
function showKeys() {
  if (!$("keys").children.length) buildKeys();
  $("keys").hidden = false;
  focusOn($("keys").children[10]); // "q"
}
function hideKeys() {
  if ($("keys").hidden) return;
  const inside = $("keys").contains(document.activeElement);
  $("keys").hidden = true;
  if (inside) focusOn($("q"));
}

// ---------------------------------------------------------------------------
// Getting around with arrow keys: the TV remote, or a keyboard
//
// An arrow moves the highlight to the nearest control in that direction.
// On the TV this is the only way to get around. On a computer it only takes
// over once you are already moving with the keyboard, so arrows still scroll.
// ---------------------------------------------------------------------------

const header = document.querySelector(".top");
const DIRECTIONS = { ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ArrowDown: "down" };
const BACK_KEYS = new Set(["Escape", "BrowserBack", "GoBack"]);

function focusOn(element) {
  if (!element) return;
  element.focus({ preventScroll: true });
  if (element.closest("dialog")) {
    element.scrollIntoView({ block: "nearest", inline: "nearest" });
    return;
  }
  // The highlight is the only way to scroll with a remote. On the header, or on
  // the first row of controls below it, there is nothing further up to stop at,
  // so show the page from its very top: otherwise the text above that row could
  // never be scrolled back into view.
  if (header.contains(element) || $("banner").contains(element) || inFirstRow(element)) {
    window.scrollTo(0, 0);
    if (element.getBoundingClientRect().bottom <= window.innerHeight) return;
  }
  element.scrollIntoView({ block: "nearest", inline: "nearest" });
}

function inFirstRow(element) {
  const view = element.closest("main");
  if (!view) return false;
  const top = element.getBoundingClientRect().top;
  return !controls(view).some((other) => other.getBoundingClientRect().bottom <= top + 1);
}

// Where the highlight goes when what it was on has gone.
function focusFallback() {
  const dialog = openDialog();
  if (dialog) {
    focusOn(controls(dialog)[0]);
    return;
  }
  const first = controls($(`view-${currentView}`))[0];
  focusOn(currentView === "library" && first ? first : $(`tab-${currentView}`));
}
focusFallback.ifLost = () => {
  const active = document.activeElement;
  if (!active || active === document.body || !active.getClientRects().length) focusFallback();
};

const openDialog = () => ($("ask").open ? $("ask") : $("viewer").open ? $("viewer") : null);

function controls(root) {
  return [...root.querySelectorAll('button, a[href], input, [tabindex="0"]')].filter(
    (element) => !element.disabled && element.getClientRects().length > 0
  );
}

// A control's box in page coordinates. The header sticks to the top of the
// window, but for finding the way it counts as being at the top of the page.
function box(element, inDialog) {
  const r = element.getBoundingClientRect();
  const dy = inDialog ? 0 : header.contains(element) ? -header.getBoundingClientRect().top : window.scrollY;
  const dx = inDialog ? 0 : window.scrollX;
  return { left: r.left + dx, right: r.right + dx, top: r.top + dy, bottom: r.bottom + dy };
}

function moveFocus(direction) {
  const dialog = openDialog();
  const root = dialog || document.body;
  const from = document.activeElement;
  if (!from || from === document.body || !root.contains(from) || !from.getClientRects().length) {
    focusFallback();
    return;
  }
  const a = box(from, dialog);
  const horizontal = direction === "left" || direction === "right";
  // While the on-screen keyboard is open, stay within it and the search row.
  const pen = [$("keys"), $("search-form")];
  const penned = !$("keys").hidden && pen.some((area) => area.contains(from));
  let best = null;
  let bestScore = Infinity;
  for (const element of controls(root)) {
    if (element === from) continue;
    if (penned && !pen.some((area) => area.contains(element))) continue;
    const b = box(element, dialog);
    const cx = (b.left + b.right) / 2;
    const cy = (b.top + b.bottom) / 2;
    let ahead; // how far away it is in the direction of travel
    if (direction === "left") ahead = cx <= a.left + 1 ? Math.max(0, a.left - b.right) : -1;
    else if (direction === "right") ahead = cx >= a.right - 1 ? Math.max(0, b.left - a.right) : -1;
    else if (direction === "up") ahead = cy <= a.top + 1 ? Math.max(0, a.top - b.bottom) : -1;
    else ahead = cy >= a.bottom - 1 ? Math.max(0, b.top - a.bottom) : -1;
    if (ahead < 0) continue;
    // How far it is off to the side: zero if it lines up with where we are.
    const aside = horizontal
      ? Math.max(0, b.top - a.bottom, a.top - b.bottom)
      : Math.max(0, b.left - a.right, a.left - b.right);
    if (horizontal && aside > 0) continue; // sideways never jumps to another row
    const drift = horizontal
      ? Math.abs(cy - (a.top + a.bottom) / 2)
      : Math.abs(cx - (a.left + a.right) / 2);
    const score = ahead + aside * 2 + drift * 0.05;
    if (score < bestScore) {
      best = element;
      bestScore = score;
    }
  }
  if (best) focusOn(best);
}

// Back: step out of whatever is open, then up to the tabs, then to My photos.
function goBack() {
  if ($("ask").open) {
    $("ask").close("no");
  } else if ($("viewer").open) {
    if (moving) setMoving(false);
    else $("viewer").close();
  } else if (!$("keys").hidden) {
    hideKeys();
    focusOn($("q"));
  } else if (!tv) {
    return false;
  } else if (!header.contains(document.activeElement)) {
    window.scrollTo(0, 0);
    focusOn($(`tab-${currentView}`));
  } else if (currentView !== "library") {
    showView("library");
    focusOn($("tab-library"));
  }
  return true;
}

document.addEventListener("keydown", (event) => {
  if (event.altKey || event.ctrlKey || event.metaKey) return;
  const active = document.activeElement;
  const typing = active && active.matches('input[type="search"]');

  if (BACK_KEYS.has(event.key) || (tv && event.key === "Backspace" && !typing)) {
    if (goBack()) event.preventDefault();
    return;
  }

  const direction = DIRECTIONS[event.key];
  if (direction) {
    if (moving && active === $("stage")) {
      const step = $("stage").getBoundingClientRect().width * 0.04;
      const by = { left: [step, 0], right: [-step, 0], up: [0, step], down: [0, -step] }[direction];
      panBy(...by);
      event.preventDefault();
      return;
    }
    const steering = tv || (active && active !== document.body && active.matches(":focus-visible"));
    if (!steering) return;
    const sideways = direction === "left" || direction === "right";
    if (sideways && typing && !tv) return; // moves the text cursor
    if (active && active.matches('input[type="range"]') && sideways) return;
    if (active && active.matches('input[type="color"]')) return;
    event.preventDefault();
    moveFocus(direction);
    return;
  }

  if (event.key === "Enter") {
    if (active === $("stage")) {
      setMoving(!moving);
      event.preventDefault();
    } else if (active && active.matches('input[type="checkbox"]')) {
      active.click();
      event.preventDefault();
    } else if (tv && typing && $("keys").hidden) {
      showKeys();
      event.preventDefault();
    }
  }
}, true);

const startView = location.hash.slice(1);
if (VIEWS.includes(startView) && startView !== "library") showView(startView);
refresh();
