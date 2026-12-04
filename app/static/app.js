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
// Whether a screen should keep fetching: open, and the page not resting.
const live = (view) => currentView === view && resting.size === 0;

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

const TV_TONES = { ok: "good", busy: "", off: "", unset: "bad", error: "bad", halted: "bad" };

function renderStatus() {
  const link = state.tv;
  const short = { ok: link.art_mode ? "TV is in Art Mode" : "TV is on", busy: "Sending to the TV",
                  error: "TV problem", halted: "Stopped sending" }[link.state] || link.message;
  $("tv").textContent = short;
  $("tv").className = `pill ${TV_TONES[link.state] || ""}`;
  $("usage").textContent = `${plural(state.photos.length, "photo")} · ${megabytes(state.used)}`;

  const banner = $("banner");
  const show = (tone, text) => {
    banner.className = `banner ${tone}`;
    $("banner-text").textContent = text;
    banner.hidden = false;
  };
  $("banner-done").hidden = true;
  if (link.state === "halted" || link.state === "error") {
    show("error", link.message);
  } else if (link.state === "busy") {
    show("busy", `${link.message}.`);
  } else if (link.state === "unset") {
    show("", "No TV is set up yet, so pictures stay on the Pi. Put the TV's network address in FRAMEDRIVE_TV_ADDRESS in /etc/framedrive.conf.");
  } else if (link.waiting && link.state === "off") {
    show("", `${plural(link.waiting, "change")} waiting for the TV: they are sent when it is turned on.`);
  } else {
    banner.hidden = true;
  }
}

function renderGrid() {
  renderAlbums();
  renderInto();
  const photos = shownPhotos();
  // Rebuild only when the list itself changed, so polling doesn't cause flicker.
  const chosen = chosenName();
  const key = `${albumView}|${chosen}|` + photos.map((p) => `${p.name}:${p.on_tv}`).join("|");
  if (key !== renderedKey) {
    renderedKey = key;
    const names = new Set(state.photos.map((p) => p.name));
    for (const name of [...selected]) if (!names.has(name)) selected.delete(name);
    // If the highlight is on a photo, keep it on the photo in the same place.
    const focusedAt = [...$("grid").children].findIndex((tile) => tile.contains(document.activeElement));

    $("grid").replaceChildren(
      ...photos.map((photo) => {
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
        const word = { waiting: "waiting for the TV", leaving: "leaving the TV" }[photo.on_tv];
        if (word) {
          const tag = document.createElement("span");
          tag.className = "tag";
          tag.textContent = word;
          tile.append(tag);
        } else if (photo.name === chosen) {
          tile.append(chosenTag());
        } else if (photo.on_tv === "off" && albumView === "all") {
          // In All, the ones not in the collection on the TV are marked
          tile.classList.add("off-tv");
          const tag = document.createElement("span");
          tag.className = "tag off";
          tag.textContent = "not on the TV";
          tile.append(tag);
        }
        return tile;
      })
    );
    $("empty").hidden = state.photos.length > 0;
    $("album-empty").hidden = !state.photos.length || photos.length > 0;
    $("grid-hint").hidden = photos.length === 0;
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
  const looking = albumById(albumView);
  $("take-out").hidden = !looking;
  $("take-out").textContent = looking ? `Take out of ${looking.name}` : "";
  const options = albumList().filter((a) => a.id !== albumView);
  const key = options.map((a) => a.id + a.name).join("|");
  if ($("add-to").dataset.key !== key) {
    $("add-to").dataset.key = key;
    $("add-to").replaceChildren(...options.map((a) => new Option(`To ${a.name}`, a.id)));
  }
  $("add-to").hidden = $("add-to-go").hidden = options.length === 0;
}

// ---------------------------------------------------------------------------
// Collections: named groups of pictures; one is on the TV, and can be swapped
// ---------------------------------------------------------------------------

let albumView = recall("album") || "all";
let albumsKey = "";
const albumList = () => (state && state.collections && state.collections.collections) || [];
const albumById = (id) => albumList().find((a) => a.id === id) || null;
const albumOnTv = () => albumById(state.collections.on_tv);

function shownPhotos() {
  const looking = albumById(albumView);
  if (!looking) return state.photos;
  const members = new Set(looking.photos);
  return state.photos.filter((p) => members.has(p.name));
}

// Where a picture added now goes: the collection looked at, or else the one on the TV.
const addingTo = () => (albumById(albumView) ? albumView : "");

function lookAt(id) {
  albumView = albumById(id) ? id : "all";
  remember("album", albumView);
  // Explore then adds to the collection looked at (from All, to the one on
  // the TV) until others are chosen in its Add to row.
  exploreInto = [];
  remember("into", "[]");
  selected.clear();
  renderGrid();
}

function renderAlbums() {
  if (albumView !== "all" && !albumById(albumView)) albumView = "all"; // deleted elsewhere
  const onTvId = state.collections.on_tv;
  const key = JSON.stringify([albumView, onTvId, state.photos.length,
    albumList().map((a) => [a.id, a.name, a.photos.length])]);
  if (key === albumsKey) return;
  albumsKey = key;
  const focusedAt = [...$("album-chips").children].indexOf(document.activeElement);
  const chip = (id, name, count, onTv) => {
    const button = document.createElement("button");
    button.type = "button";
    button.setAttribute("role", "radio");
    button.setAttribute("aria-checked", String(id === albumView));
    button.textContent = `${name} · ${count}`;
    if (onTv) {
      const mark = document.createElement("span");
      mark.className = "on-tv";
      mark.textContent = "on the TV";
      button.append(mark);
    }
    button.addEventListener("click", () => lookAt(id));
    return button;
  };
  $("album-chips").replaceChildren(
    chip("all", "All", state.photos.length, false),
    ...albumList().map((a) => chip(a.id, a.name, a.photos.length, a.id === onTvId)));
  if (focusedAt >= 0) focusOn($("album-chips").children[Math.min(focusedAt, $("album-chips").children.length - 1)]);

  const looking = albumById(albumView);
  $("album-bar").hidden = !looking;
  if (state.collections.error) {
    $("album-bar").hidden = false;
    $("album-status").textContent = state.collections.error;
    for (const id of ["album-tv", "album-rename", "album-delete"]) $(id).hidden = true;
    $("album-new").hidden = true;
    return;
  }
  $("album-new").hidden = false;
  if (!looking) return;
  const onTv = looking.id === onTvId;
  $("album-status").textContent = onTv
    ? "This collection is on the TV. Pictures taken out of it leave the TV but stay here."
    : "Not on the TV.";
  $("album-tv").hidden = onTv;
  $("album-rename").hidden = false;
  $("album-delete").hidden = onTv;
  if (document.activeElement && document.activeElement.hidden) focusFallback();
}

async function changeAlbums(change) {
  try {
    const reply = await postJson("/api/collections", change);
    state.collections = reply.collections;
    albumsKey = "";
    renderGrid();
    if (viewer.mode) paintViewerAlbums();
    refresh();
    return reply;
  } catch (error) {
    tell(error.message);
    return null;
  }
}

// A collection's name (or a place to search for), typed in a box; on the TV
// with the on-screen keyboard, which suggests words as it does searches.
function askName(current, heading, { go = "Save", max = 40, ideas = nameIdeas, web = true } = {}) {
  return new Promise((resolve) => {
    const dialog = $("namer");
    keyboard.go = go;
    keyboard.ideas = ideas;
    keyboard.web = web;
    $("namer-label").textContent = heading;
    $("namer-ok").textContent = go === "Save" ? "OK" : go;
    $("namer-input").maxLength = max;
    $("namer-input").value = current || "";
    dialog.returnValue = "";
    dialog.onclose = () => {
      hideKeys(true);
      resolve(dialog.returnValue === "ok" ? $("namer-input").value.trim() : "");
    };
    dialog.showModal();
    if (tv) {
      showKeys($("namer-input"));
    } else {
      $("namer-input").focus();
      $("namer-input").select();
    }
  });
}
function nameChosen() {
  if ($("namer-input").value.trim()) $("namer").close("ok");
}
$("namer-form").addEventListener("submit", (event) => {
  event.preventDefault();
  nameChosen();
});
$("namer-cancel").addEventListener("click", () => $("namer").close(""));

$("album-new").addEventListener("click", async () => {
  const name = await askName("", "Name of the new collection");
  if (!name) return;
  const reply = await changeAlbums({ do: "create", name });
  if (reply) {
    lookAt(reply.id);
    focusOn([...$("album-chips").children].find((b) => b.getAttribute("aria-checked") === "true"));
  }
});
$("album-rename").addEventListener("click", async () => {
  const looking = albumById(albumView);
  const name = looking && (await askName(looking.name, "New name of the collection"));
  if (name && name !== looking.name) changeAlbums({ do: "rename", id: looking.id, name });
});
$("album-delete").addEventListener("click", async () => {
  const looking = albumById(albumView);
  if (!looking) return;
  const yes = await ask(`Delete the collection ${looking.name}? Its pictures stay in All.`, "Delete", { danger: true });
  if (yes && (await changeAlbums({ do: "delete", id: looking.id }))) lookAt("all");
});
$("album-tv").addEventListener("click", async () => {
  const looking = albumById(albumView);
  if (!looking) return;
  const members = new Set(looking.photos);
  const sending = state.photos.filter((p) => members.has(p.name) && p.on_tv !== "yes" && p.on_tv !== "earlier").length;
  const leaving = state.photos.filter((p) => !members.has(p.name) && (p.on_tv === "yes" || p.on_tv === "leaving")).length;
  const left = state.tv.numbers_left;
  let question = `Put ${looking.name} on the TV?`;
  if (sending || leaving) {
    const parts = [];
    if (sending) parts.push(`${plural(sending, "picture")} sent to it`);
    if (leaving) parts.push(`${plural(leaving, "picture")} taken off`);
    question += ` That means ${parts.join(" and ")}`;
    // about 3 s to send one, measured; taking off is quick
    question += sending > 20 ? `, about ${Math.ceil(sending * 3 / 60)} minutes.` : ".";
  }
  if (sending && left != null) {
    question += ` Every picture sent uses up one of the TV's picture numbers: ${left} are left.`;
    if (sending > left) question += " That is not enough for them all: sending stops when they run out.";
  }
  if (await ask(question, "Put on the TV")) changeAlbums({ do: "tv", id: looking.id });
});

$("add-to-go").addEventListener("click", async () => {
  const id = $("add-to").value;
  const target = albumById(id);
  if (!target) return;
  if (await changeAlbums({ do: "add", id, names: [...selected] })) {
    $("selected-count").textContent = `Added to ${target.name}`;
  }
});
$("take-out").addEventListener("click", async () => {
  const looking = albumById(albumView);
  if (!looking) return;
  if (await changeAlbums({ do: "remove", id: looking.id, names: [...selected] })) {
    selected.clear();
    renderSelection();
  }
});

// Explore adds pictures to the collections chosen in its "Add to" row (one
// or more); until some are chosen, the one looked at in My art, or else the one on the TV.
let exploreInto = (() => {
  try {
    const saved = JSON.parse(recall("into") || "[]");
    return Array.isArray(saved) ? saved : [];
  } catch (error) {
    return []; // an older page kept one id here, not a list
  }
})();
let intoKey = "";
function intoAlbums() {
  if (!state || !state.collections) return [];
  const chosen = exploreInto.map(albumById).filter(Boolean);
  if (chosen.length) return chosen;
  const fallback = albumById(addingTo()) || albumOnTv();
  return fallback ? [fallback] : [];
}
const albumLabel = (a) => (a.id === state.collections.on_tv ? `${a.name} (on the TV)` : a.name);
// "Collection 1", "Collection 1 and Kitchen", "3 collections"
function namesOf(list) {
  if (list.length > 2) return `${list.length} collections`;
  return list.map((a) => a.name).join(" and ");
}

// One button per collection, pressed for each one pictures will be added to.
function intoChips() {
  const into = new Set(intoAlbums().map((a) => a.id));
  return albumList().map((a) => {
    const button = chip(albumLabel(a), () => chooseInto(a.id));
    button.setAttribute("aria-pressed", String(into.has(a.id)));
    return button;
  });
}

// Pressing a collection adds it to the choice, or takes it out; the last one stays.
function chooseInto(id) {
  const ids = intoAlbums().map((a) => a.id);
  const next = ids.includes(id) ? ids.filter((x) => x !== id) : [...ids, id];
  if (!next.length) return;
  exploreInto = next;
  remember("into", JSON.stringify(next));
  intoKey = "";
  renderInto();
  if (viewer.mode === "explore") {
    paintViewerAlbums();
    paintViewer();
  }
  for (const tile of $("results").children) {
    const item = explore.items.find((i) => itemKey(i) === tile.dataset.key);
    if (item) paintStatus(tile, item);
  }
}

function renderInto() {
  const into = intoAlbums();
  $("into-row").hidden = !into.length || !!state.collections.error;
  if ($("into-row").hidden) return;
  const key = JSON.stringify([into.map((a) => a.id), state.collections.on_tv, albumList().map((a) => [a.id, a.name])]);
  if (key === intoKey) return;
  intoKey = key;
  const focusedAt = [...$("into-chips").children].indexOf(document.activeElement);
  $("into-chips").replaceChildren(...intoChips());
  if (focusedAt >= 0) focusOn($("into-chips").children[Math.min(focusedAt, $("into-chips").children.length - 1)]);
}

// In a picture's own screen: which collections it is in, one button each.
// A picture from Explore not yet added shows instead where it will go.
function paintViewerAlbums() {
  const box = $("viewer-albums");
  const name = viewer.mode === "library" ? viewer.name
    : viewer.mode === "explore" ? explore.saved.get(itemKey(viewer.item)) : null;
  const choosing = viewer.mode === "explore" && !name;
  box.hidden = !viewer.mode || !albumList().length || (choosing && !!state.collections.error);
  if (box.hidden) return;
  const focusedAt = [...$("viewer-album-chips").children].indexOf(document.activeElement);
  $("viewer-albums-label").textContent = choosing ? "Add to" : "In collections";
  if (choosing) {
    $("viewer-album-chips").replaceChildren(...intoChips());
    if (focusedAt >= 0) focusOn($("viewer-album-chips").children[focusedAt]);
    return;
  }
  const onTvId = state.collections.on_tv;
  $("viewer-album-chips").replaceChildren(...albumList().map((a) => {
    const button = document.createElement("button");
    button.type = "button";
    const inIt = a.photos.includes(name);
    button.setAttribute("aria-pressed", String(inIt));
    button.textContent = a.id === onTvId ? `${a.name} (on the TV)` : a.name;
    button.addEventListener("click", () =>
      changeAlbums({ do: inIt ? "remove" : "add", id: a.id, names: [name] }));
    return button;
  }));
  if (focusedAt >= 0) focusOn($("viewer-album-chips").children[focusedAt]);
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
    $("tab-videos").hidden = !state.videos;
    restIfUnseen();
    // A weather alert in force shows on the Weather tab, whichever screen is open.
    const alert = (state.alerts || [])[0];
    $("tab-weather").dataset.alert = alert ? (alert.colour || "yellow") : "";
    $("tab-weather").title = alert ? alert.name : "";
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
  const busy = state && state.tv.state === "busy";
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
  "Restart the Pi? This page will be unavailable for about a minute.",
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
    form.append("collection", addingTo());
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
  if (document.hidden) setResting("hidden", true);
  else {
    setResting("hidden", false);
    refresh();
  }
});

// ---------------------------------------------------------------------------
// Resting: the TV's copy of the page stops every screen's fetching while the
// TV shows something else, or after a while with no press of the remote, and
// carries on where it was at the next press. Any page also rests while hidden.
// ---------------------------------------------------------------------------

const resting = new Set(); // why: "hidden", "unseen" (TV on another input), "untouched"
let lastPress = Date.now();
let wasShowing = null;

function setResting(why, on) {
  const before = resting.size > 0;
  if (on) resting.add(why);
  else resting.delete(why);
  const now = resting.size > 0;
  $("rest").hidden = !now || !tv || resting.has("hidden");
  if (now === before) return;
  if (now) stopScreens();
  else showView(currentView); // fetches the open screen afresh
}

function stopScreens() {
  showBuses(false);
  showWeather(false);
  showPi(false);
  showTraffic(false);
  showPlanes(false);
  showSky(false);
  showPlaces(false);
  showVideos(false);
}

function restIfUnseen() {
  if (!tv || !state.screen) return;
  const { showing, rest_minutes: minutes } = state.screen;
  // Switching to the Pi's input counts as a press: the page wakes for it.
  if (showing === true && wasShowing === false) lastPress = Date.now();
  wasShowing = showing;
  setResting("unseen", showing === false);
  setResting("untouched", minutes > 0 && Date.now() - lastPress > minutes * 60000);
}

// A press means someone is looking, whatever CEC said: wake for it.
function wakeForPress() {
  lastPress = Date.now();
  if (!resting.has("untouched") && !resting.has("unseen")) return false;
  setResting("unseen", false);
  setResting("untouched", false);
  return true;
}
// The press that wakes the page only wakes it; it does not also move or open.
window.addEventListener("keydown", (event) => {
  if (!wakeForPress()) return;
  event.preventDefault();
  event.stopImmediatePropagation();
}, true);
window.addEventListener("pointerdown", wakeForPress, true);

// ---------------------------------------------------------------------------
// Tabs
// ---------------------------------------------------------------------------

const VIEWS = ["library", "explore", "videos", "buses", "weather", "traffic", "planes", "sky", "places", "pi", "settings"];
// Your pictures and Explore are two halves of the one Art tab.
const ART = ["library", "explore"];
const tabFor = (view) => $(ART.includes(view) ? "tab-art" : `tab-${view}`);
let artPane = "library";

function showView(name) {
  currentView = name;
  document.body.dataset.view = name; // the screens to look at have the page to themselves
  if (ART.includes(name)) artPane = name;
  for (const view of VIEWS) $(`view-${view}`).hidden = view !== name;
  for (const tab of document.querySelectorAll(".tabs button")) {
    tab.setAttribute("aria-selected", String(tab === tabFor(name)));
  }
  $("tab-art").setAttribute("aria-controls", `view-${artPane}`);
  hideKeys();
  history.replaceState(null, "", name === "library" ? location.pathname + location.search : `#${name}`);
  if (name === "explore") startExplore();
  if (name === "library") loadOnTv();
  showBuses(name === "buses");
  showWeather(name === "weather");
  showPi(name === "pi");
  showTraffic(name === "traffic");
  showPlanes(name === "planes");
  showSky(name === "sky");
  showPlaces(name === "places");
  showVideos(name === "videos");
  if (name === "settings") startHome();
}
for (const view of VIEWS) if (!ART.includes(view)) $(`tab-${view}`).addEventListener("click", () => showView(view));
$("tab-art").addEventListener("click", () => showView(artPane));
for (const button of document.querySelectorAll(".art-switch button")) {
  button.addEventListener("click", () => {
    const pane = button.dataset.pane;
    showView(pane);
    // Keep the highlight on the switch, now in the other half.
    focusOn(document.querySelector(`#view-${pane} .art-switch [data-pane="${pane}"]`));
  });
}

// ---------------------------------------------------------------------------
// Pictures on the TV that this Pi did not put there (from a phone, say), shown
// under your own. Also says which picture Art Mode has chosen.
// ---------------------------------------------------------------------------

const onTv = { pictures: [], showing: "", open: null };
const TV_SOURCES = { usb: "from a USB drive", mobile: "sent over the network" };

async function loadOnTv(fresh = false) {
  try {
    const reply = await api(`/api/tv/pictures${fresh ? "?fresh=1" : ""}`);
    onTv.pictures = reply.pictures;
    onTv.showing = reply.showing;
  } catch (error) {
    onTv.pictures = []; // the TV is off or out of reach: the status in the corner says so
    onTv.showing = "";
  }
  if (state) renderGrid();
  const others = onTv.pictures.filter((picture) => !picture.name);
  $("elsewhere").hidden = !others.length;
  const focusedAt = [...$("elsewhere-grid").children].findIndex((tile) => tile.contains(document.activeElement));
  $("elsewhere-grid").replaceChildren(...others.map((picture) => {
    const tile = document.createElement("div");
    tile.className = "tile";
    const open = document.createElement("button");
    open.type = "button";
    open.className = "open";
    open.setAttribute("aria-label", `Picture ${picture.id} on the TV`);
    const img = document.createElement("img");
    img.src = `/tv-thumb/${picture.id}.jpg`;
    img.loading = "lazy";
    img.alt = "";
    open.append(img);
    open.addEventListener("click", () => openTvPicture(picture));
    tile.append(open);
    if (picture.id === onTv.showing) tile.append(chosenTag());
    return tile;
  }));
  if (focusedAt >= 0) {
    const tiles = $("elsewhere-grid").children;
    const next = tiles[Math.min(focusedAt, tiles.length - 1)];
    if (next) focusOn(next.querySelector(".open"));
    else focusFallback();
  }
}

function chosenTag() {
  const tag = document.createElement("span");
  tag.className = "tag";
  tag.textContent = "chosen in Art Mode";
  return tag;
}

// The library photo Art Mode has chosen, if it is one of ours.
function chosenName() {
  const row = onTv.pictures.find((picture) => picture.id === onTv.showing);
  return (row && row.name) || "";
}

function openTvPicture(picture) {
  onTv.open = picture;
  $("tvpic-img").src = `/tv-thumb/${picture.id}.jpg`;
  const source = picture.name ? "added here" : TV_SOURCES[picture.from] || "";
  $("tvpic-title").textContent = [`${picture.width} × ${picture.height}`, source].filter(Boolean).join(" · ");
  $("tvpic-status").textContent = "";
  $("tvpic-status").className = "note";
  $("tvpic").showModal();
  focusOn($("tvpic-show"));
}

async function tvPictureAction(path, doing, done) {
  const status = $("tvpic-status");
  status.className = "note";
  status.textContent = doing;
  try {
    await postJson(path, { ids: [onTv.open.id] });
  } catch (error) {
    status.className = "note problem";
    status.textContent = error.message;
    return false;
  }
  status.textContent = done;
  return true;
}
$("tvpic-show").addEventListener("click", async () => {
  if (await tvPictureAction("/api/tv/show", "Asking the TV…", "Chosen. Art Mode shows it.")) {
    onTv.showing = onTv.open.id;
    loadOnTv();
  }
});
$("tvpic-delete").addEventListener("click", async () => {
  const yes = await ask(
    "Remove this picture from the TV? There is no copy of it on the Pi.",
    "Remove", { danger: true });
  if (!yes) return;
  if (await tvPictureAction("/api/tv/delete", "Removing…", "Removed.")) {
    $("tvpic").close();
    loadOnTv(true);
    refresh();
  }
});
$("tvpic-close").addEventListener("click", () => $("tvpic").close());
$("tvpic").addEventListener("click", (event) => {
  if (event.target === $("tvpic")) $("tvpic").close();
});

// ---------------------------------------------------------------------------
// Buses: a map the Pi draws, fetched again while this screen is showing
// ---------------------------------------------------------------------------

const BUS_EVERY = 20000;
let busTimer = null;

async function loadBusMap() {
  clearTimeout(busTimer);
  if (currentView !== "buses") return;
  const message = $("bus-message");
  const map = $("bus-map");
  try {
    const reply = await fetch(`/buses.jpg?t=${Date.now()}${mapShape(map)}`);
    if (!reply.ok) {
      const problem = await reply.json().catch(() => ({}));
      throw new Error(problem.error || "The bus map could not be drawn.");
    }
    const picture = URL.createObjectURL(await reply.blob());
    const old = map.src;
    map.src = picture;
    if (old.startsWith("blob:")) URL.revokeObjectURL(old);
    map.hidden = false;
    message.hidden = true;
    fitMap(map);
  } catch (error) {
    if (map.hidden) {
      // Nothing to show yet. A map already on screen stays: it carries its own time.
      message.textContent = error.message === "Failed to fetch" ? "Can't reach the Pi." : error.message;
      message.hidden = false;
    }
  }
  if (live("buses")) busTimer = setTimeout(loadBusMap, BUS_EVERY);
}

function showBuses(on) {
  clearTimeout(busTimer);
  if (!on) return;
  if ($("bus-map").hidden) {
    $("bus-message").textContent = "Drawing the map…";
    $("bus-message").hidden = false;
  }
  loadBusMap();
}

// On the TV a map fills the space under the header: ask for a picture of that
// shape, so it meets the same edge on every side. Elsewhere it is 16:9.
function mapShape(map) {
  if (!tv) return "";
  const box = map.parentElement;
  return box.clientWidth && box.clientHeight ? `&w=${box.clientWidth}&h=${box.clientHeight}` : "";
}

// Elsewhere, fit the whole map between the tabs and the bottom of the window.
function fitMap(map) {
  if (!tv) map.style.maxHeight = `${Math.max(200, window.innerHeight - map.getBoundingClientRect().top - 16)}px`;
}

// ---------------------------------------------------------------------------
// Weather
// ---------------------------------------------------------------------------

const WEATHER_EVERY = 5 * 60000;
let weatherTimer = null;

// Small line drawings, one per kind of weather the forecast names.
const SKY = {
  sun: '<circle cx="24" cy="24" r="9"/><path d="M24 4v6M24 38v6M4 24h6M38 24h6M9.9 9.9l4.2 4.2M33.9 33.9l4.2 4.2M9.9 38.1l4.2-4.2M33.9 14.1l4.2-4.2"/>',
  moon: '<path d="M33 30.5A14 14 0 0 1 17.500 15a14 14 0 1 0 15.500 15.500z"/>',
  cloud: '<path d="M14 36h20a8 8 0 0 0 1.200-15.900A11 11 0 0 0 14.300 17 9.500 9.500 0 0 0 14 36z"/>',
  smallSun: '<circle cx="15" cy="15" r="6"/><path d="M15 3v4M3 15h4M6.500 6.500l2.800 2.800M23.500 6.500l-2.800 2.800"/>',
  smallMoon: '<path d="M21 17a8 8 0 0 1-9-9 8 8 0 1 0 9 9z"/>',
  lowCloud: '<path d="M16 30h18a7 7 0 0 0 1-13.900A9.500 9.500 0 0 0 16.500 14 8 8 0 0 0 16 30z"/>',
};
const DROPS = {
  rain: '<path d="M17 36l-2 6M25 36l-2 6M33 36l-2 6"/>',
  drizzle: '<path d="M19 36l-1 3M29 36l-1 3"/>',
  snow: '<path d="M17 38h.01M25 41h.01M33 38h.01M21 44h.01M29 44h.01" stroke-width="3.500"/>',
  sleet: '<path d="M18 36l-2 6M32 36l-2 6M25 41h.01" /><path d="M25 41h.01" stroke-width="3.500"/>',
  storm: '<path d="M26 33l-5 7h6l-3 6"/>',
  fog: '<path d="M10 36h28M14 42h20"/>',
};
function sky(picture) {
  let inside;
  if (picture === "clear") inside = SKY.sun;
  else if (picture === "clear-night") inside = SKY.moon;
  else if (picture === "partly") inside = SKY.smallSun + SKY.lowCloud;
  else if (picture === "partly-night") inside = SKY.smallMoon + SKY.lowCloud;
  else if (picture === "cloud") inside = SKY.cloud;
  else inside = SKY.lowCloud + (DROPS[picture] || "");
  return `<svg class="sky" viewBox="0 0 48 48" aria-hidden="true">${inside}</svg>`;
}

const degrees = (value) => `${Math.round(value)}°`;
function hourLabel(iso) {
  const hour = Number(iso.slice(11, 13));
  return `${hour % 12 || 12} ${hour < 12 ? "am" : "pm"}`;
}
function clockLabel(iso) {
  const hour = Number(iso.slice(11, 13));
  return `${hour % 12 || 12}:${iso.slice(14, 16)} ${hour < 12 ? "am" : "pm"}`;
}
function dayLabel(iso, index) {
  if (index === 0) return "Today";
  const [year, month, day] = iso.split("-").map(Number);
  return new Date(year, month - 1, day).toLocaleDateString("en", { weekday: "short" });
}

const ALERT_KINDS = { warning: "Warning", watch: "Watch", advisory: "Advisory", statement: "Statement" };
function untilLabel(seconds) {
  if (!seconds) return "";
  const when = new Date(seconds * 1000);
  const clock = when.toLocaleTimeString("en", { hour: "numeric", minute: "2-digit" }).toLowerCase();
  const sameDay = when.toDateString() === new Date().toDateString();
  return ` · until ${sameDay ? clock : `${when.toLocaleDateString("en", { weekday: "short" })} ${clock}`}`;
}

function paintAlerts(alerts) {
  $("alerts").hidden = !alerts.length;
  $("alerts").replaceChildren(...alerts.map((alert) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `alert ${["yellow", "orange", "red"].includes(alert.colour) ? alert.colour : "yellow"}`;
    const name = document.createElement("b");
    name.textContent = alert.name;
    const where = document.createElement("span");
    where.textContent = `${alert.area}${untilLabel(alert.ends)}`;
    button.append(name, where);
    button.addEventListener("click", () => tell(`${alert.name}\n${alert.area}\n\n${alert.text}`));
    return button;
  }));
}

function paintWeather(w) {
  const today = w.days[0] || {};
  $("weather-now").innerHTML = `
      ${sky(w.picture)}
      <div class="temp">${degrees(w.temp)}</div>
      <div class="summary">
        <h2>${w.words}</h2>
        <p>Feels like ${degrees(w.feels)} · Wind ${w.wind_from} ${Math.round(w.wind)} km/h, gusts ${Math.round(w.gusts)}</p>
        <p>High ${degrees(today.high)}, low ${degrees(today.low)} · Humidity ${w.humidity}%</p>
        <p>Sunrise ${clockLabel(today.sunrise)}, sunset ${clockLabel(today.sunset)}</p>
        <p class="place"><b></b> · as of ${clockLabel(w.time)}</p>
      </div>`;
  $("weather-now").querySelector(".place b").textContent = w.name;
  $("weather-hours").innerHTML = w.hours.filter((_, i) => i % 3 === 0).slice(0, 8).map((h) => `
    <li><span class="when">${hourLabel(h.time)}</span>${sky(h.picture)}<b>${degrees(h.temp)}</b>
      <span class="chance">${h.chance >= 20 ? `${h.chance}%` : ""}</span></li>`).join("");
  $("weather-days").innerHTML = w.days.map((d, i) => `
    <li><span class="when">${dayLabel(d.date, i)}</span>${sky(d.picture)}
      <span class="temps"><b>${degrees(d.high)}</b> <span class="low">${degrees(d.low)}</span></span>
      <span class="words">${d.words}</span>
      <span class="chance">${d.chance >= 20 ? `${d.chance}%` : ""}</span></li>`).join("");
  paintAlerts(w.alerts || []);
  $("weather-credit").textContent = w.credit;
  if (w.radar) showRadar(w.temp < 1 ? "snow" : "rain");
}

// The radar: a map with the last hour of rain or snow played over it, again and again.
const radar = { kind: "", times: [], ready: new Map(), index: 0, timer: null, listed: 0, credit: "" };

function radarStep() {
  clearTimeout(radar.timer);
  if (!live("weather")) return;
  const shown = radar.times.filter((t) => radar.ready.has(t));
  if (shown.length) {
    radar.index = (radar.index + 1) % shown.length;
    const time = shown[radar.index];
    $("radar-frame").src = radar.ready.get(time).src;
    $("radar-clock").textContent = new Date(time).toLocaleTimeString("en", { hour: "numeric", minute: "2-digit" }).toLowerCase();
  }
  const last = radar.index === shown.length - 1;
  radar.timer = setTimeout(radarStep, last ? 2500 : 450);
}

async function showRadar(kind) {
  const box = $("radar");
  if (radar.kind === kind && Date.now() - radar.listed < 180000) {
    if (!radar.timer) radarStep();
    return;
  }
  let listing;
  try {
    listing = await api(`/api/radar?kind=${kind}`);
  } catch (error) {
    $("radar-message").textContent = error.message;
    $("radar-message").hidden = false;
    box.hidden = false;
    return;
  }
  $("radar-message").hidden = true;
  box.hidden = false;
  box.style.aspectRatio = `${listing.width} / ${listing.height}`;
  if (radar.kind !== kind) {
    radar.ready.clear();
    $("radar-base").src = "/radar/base.png";
    $("radar-legend").src = `/radar/legend.png?kind=${kind}`;
  }
  radar.kind = kind;
  radar.listed = Date.now();
  radar.times = listing.times;
  radar.credit = listing.credit;
  $("radar-place").style.left = `${listing.place[0] * 100}%`;
  $("radar-place").style.top = `${listing.place[1] * 100}%`;
  $("radar-place").querySelector("b").textContent = listing.name;
  $("weather-credit").textContent = `${$("weather-credit").textContent.split(" · Radar")[0]} · ${listing.credit}`;
  for (const time of [...radar.ready.keys()]) if (!listing.times.includes(time)) radar.ready.delete(time);
  for (const time of listing.times) {
    if (radar.ready.has(time)) continue;
    const frame = new Image();
    frame.onload = () => radar.ready.set(time, frame);
    frame.src = `/radar/frame.png?kind=${kind}&t=${encodeURIComponent(time)}`;
  }
  if (!radar.timer) radarStep();
}

async function loadWeather() {
  clearTimeout(weatherTimer);
  if (!live("weather")) return;
  try {
    paintWeather(await api("/api/weather"));
    $("weather").hidden = false;
    $("weather-message").hidden = true;
  } catch (error) {
    if ($("weather").hidden) {
      $("weather-message").textContent = error.message;
      $("weather-message").hidden = false;
    }
  }
  if (live("weather")) weatherTimer = setTimeout(loadWeather, WEATHER_EVERY);
}

// Inside, from the thermostat: only what it reports, as another computer sends it to the Pi.
const INDOOR_EVERY = 30000;
let indoorTimer = null;

function minutesLabel(minutes) {
  if (minutes < 60) return `${minutes} min`;
  return `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, "0")} min`;
}

function paintIndoor(t) {
  const deg = (v) => (v == null ? "–" : `${Number(v).toFixed(1)}°`);
  const whole = (v) => (v == null ? "–" : `${Math.round(v)}°`);
  const safe = (text) => {
    const span = document.createElement("span");
    span.textContent = text;
    return span.innerHTML;
  };
  let setting;
  if (t.mode === "off") setting = "Heating and cooling off";
  else if (t.mode === "auto") setting = `Heat to ${whole(t.heat_at)}, cool above ${whole(t.cool_at)}`;
  else if (t.mode) setting = `${t.mode === "cool" ? "Cool" : "Heat"} to ${whole(t.target)}`;
  else setting = t.target == null ? "Setting unknown" : `Set to ${whole(t.target)}`;
  if (t.comfort) setting += ` · ${safe(t.comfort)}`;
  const running = { heating: "Heating now", cooling: "Cooling now" }[t.state];
  const lines = [`<b class="label">Inside</b>`, `<b class="inside">${deg(t.temp)}</b>`,
    `<span>${setting}</span>`,
    running ? `<b class="running">${running}</b>` : `<span>${t.state ? "Idle" : "Heating or not: unknown"}${t.humidity != null ? ` · Humidity ${Math.round(t.humidity)}%` : ""}</span>`];
  if (running && t.humidity != null) lines.push(`<span>Humidity ${Math.round(t.humidity)}%</span>`);
  for (const room of t.rooms) {
    const span = document.createElement("span");
    span.textContent = `${room.name} ${deg(room.temp)}${room.occupied ? ", someone there" : ""}${room.battery_low ? ", battery low" : ""}`;
    lines.push(span.outerHTML);
  }
  const used = [];
  if (t.today.heating_min || t.mode === "heat" || t.mode === "auto") used.push(`Heat on ${minutesLabel(t.today.heating_min)}`);
  if (t.today.cooling_min || t.mode === "cool") used.push(`Cooling on ${minutesLabel(t.today.cooling_min)}`);
  if (used.length) {
    lines.push(`<span>${used.join(", ")} today</span>`);
    // Only what the Pi saw: it may have been off or offline for part of the day.
    const sinceMidnight = (Date.now() - new Date().setHours(0, 0, 0, 0)) / 60000;
    if (t.today.watched_min != null && t.today.watched_min < sinceMidnight - 15) {
      lines.push(`<span>(counted over ${minutesLabel(t.today.watched_min)} the Pi was watching)</span>`);
    }
  }
  $("indoor").innerHTML = lines.join("");
  // ecobee's own note; its all-clear ("no pending alerts or reminders") is left out.
  if (t.message && !/no pending alerts/i.test(t.message)) {
    const note = document.createElement("p");
    note.className = "note";
    note.textContent = t.message;
    $("indoor").append(note);
  }
  $("indoor").hidden = false;
}

async function loadIndoor() {
  clearTimeout(indoorTimer);
  if (!live("weather")) return;
  if (!state) {  // the page's settings have not arrived yet
    indoorTimer = setTimeout(loadIndoor, 1000);
    return;
  }
  if (!state.thermostat) return;
  try {
    paintIndoor(await api("/api/thermostat"));
  } catch (error) {
    $("indoor").innerHTML = `<b class="label">Inside</b><span></span>`;
    $("indoor").querySelector("span").textContent = error.message;
    $("indoor").hidden = false;
  }
  if (live("weather")) indoorTimer = setTimeout(loadIndoor, INDOOR_EVERY);
}

function showWeather(on) {
  clearTimeout(weatherTimer);
  clearTimeout(indoorTimer);
  clearTimeout(radar.timer);
  radar.timer = null;
  if (on) {
    loadWeather();
    loadIndoor();
  }
}

// ---------------------------------------------------------------------------
// Traffic: our own map with the roads coloured by speed, at three scales
// ---------------------------------------------------------------------------

const TRAFFIC_EVERY = 120000;
let trafficTimer = null;
let trafficView = ["region", "city", "closer"].includes(recall("traffic-view")) ? recall("traffic-view") : "city";

async function loadTraffic() {
  clearTimeout(trafficTimer);
  if (currentView !== "traffic") return;
  const message = $("traffic-message");
  const map = $("traffic-map");
  const about = (state && state.traffic) || {};
  const closures = about.closures || {};
  const notes = [about.problem
    || (about.key === false ? "Roads only: the traffic colours need a TomTom key (FRAMEDRIVE_TOMTOM_KEY)."
      : "Green is moving freely; yellow, orange and red are slower.")];
  if (closures.on) notes.push(closures.problem || "Pale lines and marks are road closures.");
  $("traffic-note").textContent = notes.join(" ");
  try {
    const reply = await fetch(`/traffic.jpg?view=${trafficView}&t=${Date.now()}${mapShape(map)}`);
    if (!reply.ok) {
      const problem = await reply.json().catch(() => ({}));
      throw new Error(problem.error || "The traffic map could not be drawn.");
    }
    const picture = URL.createObjectURL(await reply.blob());
    const old = map.src;
    map.src = picture;
    if (old.startsWith("blob:")) URL.revokeObjectURL(old);
    map.hidden = false;
    message.hidden = true;
    fitMap(map);
  } catch (error) {
    if (map.hidden) {
      message.textContent = error.message === "Failed to fetch" ? "Can't reach the Pi." : error.message;
      message.hidden = false;
    }
  }
  // Streets are fetched in the background the first time: look again soon until they are in.
  const waiting = about.waiting && about.waiting.length;
  if (live("traffic")) trafficTimer = setTimeout(loadTraffic, waiting ? 8000 : TRAFFIC_EVERY);
}

function showTraffic(on) {
  clearTimeout(trafficTimer);
  if (!on) return;
  for (const button of $("traffic-zoom").querySelectorAll("button")) {
    button.setAttribute("aria-checked", String(button.dataset.view === trafficView));
  }
  if ($("traffic-map").hidden) {
    $("traffic-message").textContent = "Drawing the map…";
    $("traffic-message").hidden = false;
  }
  loadTraffic();
}
for (const button of $("traffic-zoom").querySelectorAll("button")) {
  button.addEventListener("click", () => {
    trafficView = button.dataset.view;
    remember("traffic-view", trafficView);
    showTraffic(true);
  });
}

// ---------------------------------------------------------------------------
// Planes: the aircraft around home, on our own map, fetched again while showing
// ---------------------------------------------------------------------------

const PLANES_EVERY = 12000;
let planesTimer = null;

async function loadPlanes() {
  clearTimeout(planesTimer);
  if (currentView !== "planes") return;
  const message = $("planes-message");
  const map = $("planes-map");
  try {
    const reply = await fetch(`/planes.jpg?t=${Date.now()}${mapShape(map)}`);
    if (!reply.ok) {
      const problem = await reply.json().catch(() => ({}));
      throw new Error(problem.error || "The planes map could not be drawn.");
    }
    const picture = URL.createObjectURL(await reply.blob());
    const old = map.src;
    map.src = picture;
    if (old.startsWith("blob:")) URL.revokeObjectURL(old);
    map.hidden = false;
    message.hidden = true;
    fitMap(map);
  } catch (error) {
    if (map.hidden) {
      message.textContent = error.message === "Failed to fetch" ? "Can't reach the Pi." : error.message;
      message.hidden = false;
    }
  }
  if (live("planes")) planesTimer = setTimeout(loadPlanes, PLANES_EVERY);
}

function showPlanes(on) {
  clearTimeout(planesTimer);
  if (!on) return;
  if ($("planes-map").hidden) {
    $("planes-message").textContent = "Drawing the map…";
    $("planes-message").hidden = false;
  }
  loadPlanes();
}

// ---------------------------------------------------------------------------
// Sky: what can be seen from here, now or at another hour, and the space
// station's passes. Everything is worked out on the Pi; this draws it.
// ---------------------------------------------------------------------------

const SKY_EVERY = 60000;
// The bus map's colours (transit.THEMES dark), so every map in the app looks alike.
const SKY_INK = {
  paper: "rgb(22,24,28)", ink: "rgb(236,232,222)", soft: "rgb(150,147,140)", faint: "rgb(60,63,70)",
  street: "rgb(62,66,75)", major: "rgb(112,116,128)", label: "rgb(184,180,170)",
  blue: "rgb(92,160,220)", red: "rgb(226,112,98)", green: "rgb(118,192,132)", purple: "rgb(190,146,214)",
};
const skyState = { at: null, pass: null, report: null, timer: null };

const skyClock = (seconds) =>
  new Date(seconds * 1000).toLocaleTimeString("en", { hour: "numeric", minute: "2-digit" }).toLowerCase();
function skyDay(seconds) {
  const when = new Date(seconds * 1000);
  const days = Math.round((new Date(when).setHours(0, 0, 0, 0) - new Date().setHours(0, 0, 0, 0)) / 86400000);
  if (days === 0) return "Today";
  if (days === 1) return "Tomorrow";
  if (days === -1) return "Yesterday";
  return when.toLocaleDateString("en", { weekday: "long" });
}
const skyCompass = (az) =>
  ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"][Math.round(az / 22.5) % 16];
function skyWhere(alt, az) {
  if (alt >= 80) return "overhead";
  const height = alt < 20 ? "low in the " : alt >= 55 ? "high in the " : "in the ";
  return `${height}${skyCompass(az)}, ${Math.round(alt)}° up`;
}

// Looking straight up: north at the top, east on the left; the edge is the horizon.
function skyPoint(alt, az) {
  const r = (100 * (90 - Math.max(alt, 0))) / 90;
  const a = (az * Math.PI) / 180;
  return [-r * Math.sin(a), -r * Math.cos(a)];
}
const skyRound = (v) => Math.round(v * 10) / 10;

function svgEl(name, attrs, text) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  if (text !== undefined) el.textContent = text;
  return el;
}

// The Moon as it looks: the lit part on the right while it grows, on the left as it shrinks.
function moonShape(x, y, r, angle) {
  const g = svgEl("g", {});
  g.append(svgEl("circle", { cx: x, cy: y, r, fill: SKY_INK.faint }));
  const lit = (1 - Math.cos((angle * Math.PI) / 180)) / 2;
  const waxing = angle < 180;
  const side = waxing ? 1 : 0; // which half is lit
  const bulge = Math.abs(1 - 2 * lit) * r;
  const sweep = lit > 0.5 ? side : 1 - side;
  g.append(svgEl("path", {
    d: `M${x},${y - r} A${r},${r} 0 0 ${side} ${x},${y + r} A${bulge},${r} 0 0 ${sweep} ${x},${y - r}Z`,
    fill: SKY_INK.ink,
  }));
  return g;
}

function paintSkyChart(report) {
  const svg = $("sky-chart");
  const parts = [];
  parts.push(svgEl("circle", { cx: 0, cy: 0, r: 100, fill: SKY_INK.paper, stroke: SKY_INK.major, "stroke-width": 0.6 }));
  for (const alt of [30, 60]) {
    parts.push(svgEl("circle", { cx: 0, cy: 0, r: (100 * (90 - alt)) / 90, fill: "none", stroke: SKY_INK.faint, "stroke-width": 0.4 }));
  }
  for (const [letter, az, size] of [["N", 0, 9], ["E", 90, 9], ["S", 180, 9], ["W", 270, 9],
    ["NE", 45, 5.5], ["SE", 135, 5.5], ["SW", 225, 5.5], ["NW", 315, 5.5]]) {
    const [x, y] = skyPoint(-10, az);
    parts.push(svgEl("text", { x: skyRound(x), y: skyRound(y), "font-size": size, fill: SKY_INK.label,
      "text-anchor": "middle", "dominant-baseline": "central" }, letter));
  }
  const byName = new Map(report.objects.map((o) => [o.name, o]));
  // Shapes first, under the stars.
  for (const line of Object.values(report.shapes)) {
    for (let i = 1; i < line.length; i++) {
      const a = byName.get(line[i - 1]);
      const b = byName.get(line[i]);
      if (!a || !b || a.alt < 0 || b.alt < 0) continue;
      const [x1, y1] = skyPoint(a.alt, a.az);
      const [x2, y2] = skyPoint(b.alt, b.az);
      parts.push(svgEl("line", { x1: skyRound(x1), y1: skyRound(y1), x2: skyRound(x2), y2: skyRound(y2),
        stroke: SKY_INK.street, "stroke-width": 0.6 }));
    }
  }
  const labels = [];
  for (const o of report.objects) {
    if (o.alt < 0) continue;
    const [x, y] = skyPoint(o.alt, o.az);
    const colour = o.seen ? SKY_INK.ink : SKY_INK.major;
    if (o.kind === "star") {
      parts.push(svgEl("circle", { cx: skyRound(x), cy: skyRound(y), r: skyRound(Math.max(0.5, 2.1 - 0.42 * o.mag)), fill: colour }));
      if (o.mag < 1.6) labels.push([x, y + 4.8, o.name, SKY_INK.label, 4.6, 10 + o.mag]);
    } else if (o.kind === "cluster") {
      parts.push(svgEl("circle", { cx: skyRound(x), cy: skyRound(y), r: 2.2, fill: "none", stroke: colour,
        "stroke-width": 0.5, "stroke-dasharray": "0.9 0.9" }));
      labels.push([x, y + 5.5, o.name, SKY_INK.soft, 4, 5]);
    } else if (o.kind === "planet") {
      parts.push(svgEl("rect", { x: skyRound(x - 1.9), y: skyRound(y - 1.9), width: 3.8, height: 3.8,
        fill: o.seen ? SKY_INK.red : "none", stroke: SKY_INK.red, "stroke-width": 0.5 }));
      labels.push([x, y + 6, o.name, SKY_INK.red, 5.2, 1]);
    } else if (o.kind === "moon") {
      parts.push(moonShape(skyRound(x), skyRound(y), 4.5, report.moon.angle));
      labels.push([x, y + 9, "Moon", SKY_INK.ink, 5.2, 0]);
    }
  }
  // The station: the chosen pass's path, and where it is at this moment if it is up.
  const pass = skyState.pass;
  if (pass) {
    const points = pass.track.map(([alt, az]) => skyPoint(alt, az).map(skyRound).join(",")).join(" ");
    parts.push(svgEl("polyline", { points, fill: "none", stroke: SKY_INK.blue, "stroke-width": 1.2 }));
    const [sx, sy] = skyPoint(pass.start.alt, pass.start.az);
    const [ex, ey] = skyPoint(pass.end.alt, pass.end.az);
    parts.push(svgEl("circle", { cx: skyRound(sx), cy: skyRound(sy), r: 1.6, fill: SKY_INK.blue }));
    labels.push([sx, sy - 4, skyClock(pass.start.t), SKY_INK.blue, 5, 0]);
    // An arrowhead where it disappears, pointing the way it goes.
    const [px, py] = skyPoint(...pass.track[Math.max(0, pass.track.length - 2)]);
    const angle = Math.atan2(ey - py, ex - px);
    const tip = (d, turn) => `${skyRound(ex - d * Math.cos(angle + turn))},${skyRound(ey - d * Math.sin(angle + turn))}`;
    parts.push(svgEl("polygon", { points: `${skyRound(ex)},${skyRound(ey)} ${tip(4, 0.45)} ${tip(4, -0.45)}`, fill: SKY_INK.blue }));
  }
  const iss = report.iss || {};
  if (iss.alt > 0) {
    const [x, y] = skyPoint(iss.alt, iss.az);
    parts.push(svgEl("rect", { x: skyRound(x - 2), y: skyRound(y - 2), width: 4, height: 4,
      fill: iss.seen ? SKY_INK.blue : "none", stroke: SKY_INK.blue, "stroke-width": 0.6 }));
    labels.push([x, y - 4.5, "Space station", SKY_INK.blue, 4.6, 0]);
  }
  // Most important first; a label that would sit on one already placed is left off.
  const placed = [];
  for (const [x, y, text, fill, size] of labels.sort((a, b) => a[5] - b[5])) {
    const half = (text.length * size * 0.55) / 2;
    if (placed.some((p) => Math.abs(p.x - x) < p.half + half && Math.abs(p.y - y) < (p.size + size) / 2)) continue;
    placed.push({ x, y, half, size });
    parts.push(svgEl("text", { x: skyRound(x), y: skyRound(y), "font-size": size, fill, "text-anchor": "middle",
      "dominant-baseline": "central", stroke: SKY_INK.paper, "stroke-width": 1.2, "paint-order": "stroke" }, text));
  }
  svg.replaceChildren(...parts);
}

// The things worth looking for at this moment, brightest and easiest first.
function skyHighlights(report) {
  const out = [];
  const seen = report.objects.filter((o) => o.seen);
  const moon = seen.find((o) => o.kind === "moon");
  if (moon) out.push({ name: "Moon", where: skyWhere(moon.alt, moon.az), what: `${report.moon.phase}, ${report.moon.lit}% lit` });
  for (const o of seen.filter((o) => o.kind === "planet").sort((a, b) => a.mag - b.mag)) {
    out.push({ name: o.name, where: skyWhere(o.alt, o.az), what: `Planet, in ${o.where}`, planet: true });
  }
  const byName = new Map(report.objects.map((o) => [o.name, o]));
  for (const [name, line] of Object.entries(report.shapes)) {
    const stars = [...new Set(line.filter(Boolean))].map((s) => byName.get(s));
    if (name === "Gemini" || !stars.every((s) => s && s.seen)) continue;
    const alt = stars.reduce((sum, s) => sum + s.alt, 0) / stars.length;
    const x = stars.reduce((sum, s) => sum + Math.sin((s.az * Math.PI) / 180), 0);
    const y = stars.reduce((sum, s) => sum + Math.cos((s.az * Math.PI) / 180), 0);
    const az = ((Math.atan2(x, y) * 180) / Math.PI + 360) % 360;
    out.push({ name, where: skyWhere(alt, az), what: "Star pattern, lines on the chart" });
  }
  for (const o of seen.filter((o) => o.kind === "star" && o.mag < 1.0).sort((a, b) => a.mag - b.mag)) {
    out.push({ name: o.name, where: skyWhere(o.alt, o.az), what: `Bright star, in ${o.where}` });
  }
  for (const o of seen.filter((o) => o.kind === "cluster")) {
    out.push({ name: o.name, where: skyWhere(o.alt, o.az),
      what: `${o.how === "binoculars" ? "Binoculars: " : ""}${o.words}` });
  }
  return out;
}

function paintSky(report) {
  skyState.report = report;
  const now = skyState.at === null;
  const at = report.at;
  $("sky-title").textContent = now ? `Now, ${skyClock(at)}` : `${skyDay(at)}, ${skyClock(at)}`;
  for (const button of $("sky-when").querySelectorAll("button")) {
    if (button.dataset.step === "now") button.setAttribute("aria-pressed", String(now && !skyState.pass));
  }
  const n = report.night;
  const bits = [report.state];
  if (report.cloud !== null && report.cloud !== undefined) {
    bits.push(report.cloud >= 80 ? `Cloudy (${report.cloud}%): little will show`
      : report.cloud >= 40 ? `Some cloud (${report.cloud}%)` : `Mostly clear (${report.cloud}% cloud)`);
  }
  if (n.dark && n.light) bits.push(`Dark from ${skyClock(n.dark)} to ${skyClock(n.light)}`);
  const m = report.moon;
  const moonTimes = [m.rise && `rises ${skyClock(m.rise)}`, m.set && `sets ${skyClock(m.set)}`].filter(Boolean).join(", ");
  bits.push(`Moon ${m.phase.toLowerCase()}, ${m.lit}% lit${moonTimes ? `, ${moonTimes}` : ""}`);
  $("sky-summary").textContent = bits.join(" · ");

  const list = skyHighlights(report);
  $("sky-list").replaceChildren(...list.slice(0, tv ? 6 : 15).map((item) => {
    const li = document.createElement("li");
    if (item.planet) li.className = "planet";
    const name = document.createElement("b");
    name.textContent = item.name;
    const where = document.createElement("span");
    where.textContent = item.where;
    const what = document.createElement("small");
    what.textContent = item.what;
    li.append(name, where, what);
    return li;
  }));
  if (!list.length) {
    const li = document.createElement("li");
    li.className = "nothing";
    li.textContent = report.sun > -0.8
      ? `It is daytime. ${n.dark ? `The sky is dark enough from ${skyClock(n.dark)}.` : ""}`
      : "Nothing bright enough is up from here at this hour.";
    $("sky-list").append(li);
  }
  paintPasses(report.iss || {});
  $("sky-credit").textContent = report.credit + (report.cloud !== null && report.cloud !== undefined ? " · cloud: Open-Meteo" : "");
  paintSkyChart(report);
}

function paintPasses(iss) {
  const box = $("sky-passes");
  const focusedAt = [...box.children].indexOf(document.activeElement);
  if (iss.problem || !iss.passes) {
    const p = document.createElement("p");
    p.className = "note";
    p.textContent = iss.problem || "";
    box.replaceChildren(p);
    return;
  }
  if (!iss.passes.length) {
    const p = document.createElement("p");
    p.className = "note";
    p.textContent = "None in the next five days: it passes over in daylight, or in the Earth's shadow.";
    box.replaceChildren(p);
    return;
  }
  box.replaceChildren(...iss.passes.map((pass) => {
    const button = document.createElement("button");
    button.type = "button";
    button.setAttribute("aria-pressed", String(skyState.pass && skyState.pass.top.t === pass.top.t));
    const top = document.createElement("div");
    const when = document.createElement("b");
    when.textContent = `${skyDay(pass.start.t)} ${skyClock(pass.start.t)}`;
    const how = document.createElement("small");
    how.textContent = ` · ${Math.round(pass.minutes)} min${pass.top.alt >= 50 ? " · high and bright"
      : pass.top.alt < 25 ? " · low" : ""}`;
    top.append(when, how);
    const path = document.createElement("span");
    path.textContent = `${pass.start.dir} → ${Math.round(pass.top.alt)}° up in the ${pass.top.dir} → `
      + (pass.shadow ? `fades out ${pass.end.dir}` : pass.end.dir);
    button.append(top, path);
    button.addEventListener("click", () => {
      skyState.pass = pass;
      skyState.at = pass.top.t;
      loadSky();
    });
    return button;
  }));
  if (focusedAt >= 0 && box.children[focusedAt]) focusOn(box.children[focusedAt]);
}

async function loadSky() {
  clearTimeout(skyState.timer);
  if (currentView !== "sky") return;
  try {
    const report = await api(`/api/sky${skyState.at === null ? "" : `?at=${Math.round(skyState.at)}`}`);
    if (currentView !== "sky") return;
    paintSky(report);
    $("sky").hidden = false;
    $("sky-message").hidden = true;
  } catch (error) {
    if ($("sky").hidden) {
      $("sky-message").textContent = error.message === "Failed to fetch" ? "Can't reach the Pi." : error.message;
      $("sky-message").hidden = false;
    }
  }
  if (live("sky")) skyState.timer = setTimeout(loadSky, skyState.at === null ? SKY_EVERY : 10 * SKY_EVERY);
}

function showSky(on) {
  clearTimeout(skyState.timer);
  if (!on) return;
  if ($("sky").hidden) {
    $("sky-message").textContent = "Working out the sky…";
    $("sky-message").hidden = false;
  }
  loadSky();
}

for (const button of $("sky-when").querySelectorAll("button")) {
  button.addEventListener("click", () => {
    const step = button.dataset.step;
    const shown = skyState.report ? skyState.report.at : Date.now() / 1000;
    skyState.pass = null;
    if (step === "now") {
      skyState.at = null;
    } else if (step === "dark") {
      const night = skyState.report && skyState.report.night;
      const dark = night && night.dark;
      // The first whole hour after it gets dark tonight; if it already is, the next whole hour.
      const target = dark && dark > Date.now() / 1000 ? dark : Date.now() / 1000;
      skyState.at = Math.ceil(target / 3600) * 3600;
    } else {
      // Steps land on whole hours: from 7:42, Later is 8:00.
      const hour = 3600;
      const base = Number(step) > 0 ? Math.floor(shown / hour) * hour : Math.ceil(shown / hour) * hour;
      skyState.at = base + Number(step) * hour;
      if (Math.abs(skyState.at - Date.now() / 1000) < 60) skyState.at = null;
    }
    loadSky();
  });
}

// ---------------------------------------------------------------------------
// Places: open or closed by their hours (Google's, or the ones typed in); OK
// opens a place's box: its week, address and phone, and what can be done with it
// ---------------------------------------------------------------------------

const PLACES_EVERY = 60000;
let placesTimer = null;
let placesEdited = false;

function paintPlaces(list) {
  $("places-note").textContent = list.length ? "" : "No places yet.";
  const focusedAt = [...$("places-grid").children].indexOf(document.activeElement);
  // Open ones first, then closed, then those whose hours are not known; by name within each.
  const rank = (place) => (place.open === true ? 0 : place.open === false ? 1 : 2);
  const shown = [...list].sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name));
  $("places-grid").replaceChildren(...shown.map((place) => {
    const card = document.createElement("button");
    card.type = "button";
    card.className = `place ${place.open === true ? "open" : place.open === false ? "shut" : "unknown"}`;
    // The name, open or closed, then today's hours; the rest is in its box.
    const name = document.createElement("b");
    name.textContent = place.name;
    const line = document.createElement("span");
    line.className = "line";
    line.textContent = place.line;
    card.append(name, line);
    if (place.today) {
      const today = document.createElement("small");
      today.textContent = `Today ${place.today}`;
      card.append(today);
    }
    card.dataset.key = placeKey(place);
    card.addEventListener("click", () => openPlace(place));
    return card;
  }));
  if (focusedAt >= 0 && $("places-grid").children[focusedAt]) focusOn($("places-grid").children[focusedAt]);
  if (!placesEdited) {
    $("places-text").value = list.map((p) => [p.name, p.hours, p.find].filter((part, i) => part || i < 2).join(" | ")
      .replace(/ \| $/, " |")).join("\n");
  }
}

async function loadPlaces() {
  clearTimeout(placesTimer);
  if (currentView !== "places") return;
  try {
    const reply = await api("/api/places");
    paintPlaces(reply.places);
    if (reply.google.problem) $("places-status").textContent = reply.google.problem;
  } catch (error) {
    $("places-note").textContent = error.message;
  }
  if (live("places")) placesTimer = setTimeout(loadPlaces, PLACES_EVERY);
}

function showPlaces(on) {
  clearTimeout(placesTimer);
  if (on) loadPlaces();
}
$("places-text").addEventListener("input", () => { placesEdited = true; });

// Adding a place: type what to look for (on the TV with the on-screen
// keyboard), then choose one of the places found near home.
function pickPlace(query, found) {
  return new Promise((resolve) => {
    const dialog = $("place-pick");
    $("place-pick-title").textContent = found.length ? `Places found for “${query}”:` : `Nothing found for “${query}”.`;
    $("place-pick-list").replaceChildren(...found.map((place) => {
      const button = document.createElement("button");
      button.type = "button";
      const name = document.createElement("b");
      name.textContent = place.name;
      button.append(name);
      if (place.address) {
        const address = document.createElement("small");
        address.textContent = place.address;
        button.append(address);
      }
      button.addEventListener("click", () => {
        dialog.choice = place;
        dialog.close("pick");
      });
      return button;
    }));
    dialog.returnValue = "";
    dialog.choice = null;
    dialog.onclose = () => resolve(dialog.returnValue === "again" ? "again" : dialog.choice);
    dialog.showModal();
    focusOn($("place-pick-list").firstElementChild || $("place-pick-again"));
  });
}
$("place-pick-again").addEventListener("click", () => $("place-pick").close("again"));
$("place-pick-cancel").addEventListener("click", () => $("place-pick").close(""));

async function addPlace(words = "") {
  const query = await askName(words, "Search for a place", { go: "Search", max: 80, ideas: () => [], web: false });
  if (!query) {
    focusOn($("places-add"));
    return;
  }
  let found;
  try {
    found = (await postJson("/api/places/search", { q: query })).found;
  } catch (error) {
    await tell(error.message);
    focusOn($("places-add"));
    return;
  }
  const choice = await pickPlace(query, found);
  if (choice === "again") return addPlace(query);
  if (!choice) {
    focusOn($("places-add"));
    return;
  }
  try {
    const reply = await postJson("/api/places/add", choice);
    placesEdited = false;
    paintPlaces(reply.places);
    // The new one, wherever it sorted to.
    const at = [...$("places-grid").children].find((card) => card.querySelector("b").textContent === choice.name);
    if (at) at.click(); // its box, with the hours just found
    focusOn(at || $("places-add"));
  } catch (error) {
    await tell(error.message);
    focusOn($("places-add"));
  }
}
$("places-add").addEventListener("click", () => addPlace());

// A place's own box: its week, and what can be done with it.
const placeKey = (place) => `${place.name}|${place.find || ""}`;
const placeOpts = { place: null, busy: false };
function openPlace(place) {
  placeOpts.place = place;
  $("place-opts-status").textContent = "";
  paintPlaceOpts();
  $("place-opts").showModal();
  focusOn(place.can_refresh ? $("place-opts-refresh") : $("place-opts-close"));
}
function paintPlaceOpts() {
  const place = placeOpts.place;
  $("place-opts-name").textContent = place.name;
  $("place-opts-where").textContent = place.address || place.where || "";
  $("place-opts-where").hidden = !$("place-opts-where").textContent;
  $("place-opts-phone").textContent = place.phone || "";
  $("place-opts-phone").hidden = !place.phone;
  $("place-opts-line").textContent = place.line;
  const today = (new Date().getDay() + 6) % 7; // Monday first, as the Pi sends them
  $("place-opts-week").replaceChildren(...(place.week || []).map(([day, hours], i) => {
    const row = document.createElement("tr");
    if (i === today) row.className = "today";
    for (const text of [day, hours]) {
      const cell = document.createElement("td");
      cell.textContent = text;
      row.append(cell);
    }
    return row;
  }));
  // The map: home and the place; asked for only when the place changes.
  const mapUrl = place.has_map
    ? `/api/places/map.jpg?${new URLSearchParams({ name: place.name, find: place.find || "", v: place.map_version || "" })}` : "";
  $("place-opts").classList.toggle("wide", !!mapUrl);
  $("place-opts-figure").hidden = !mapUrl;
  if (mapUrl && $("place-opts-map").getAttribute("src") !== mapUrl) $("place-opts-map").src = mapUrl;
  if (!mapUrl) $("place-opts-map").removeAttribute("src");
  $("place-opts-map").alt = mapUrl ? `Map of home and ${place.name}` : "";
  $("place-opts-km").textContent = place.km != null ? `${place.km} km from home in a straight line` : "";
  $("place-opts-checked").textContent = place.checked ? `Hours checked ${place.checked}` : "";
  $("place-opts-checked").hidden = !place.checked;
  $("place-opts-refresh").hidden = !place.can_refresh;
  $("place-opts-refresh").disabled = placeOpts.busy;
  $("place-opts-refresh").textContent = placeOpts.busy ? "Asking Google…" : "Refresh hours";
  $("place-opts-remove").disabled = placeOpts.busy;
}
async function placeChange(path) {
  const place = placeOpts.place;
  const reply = await postJson(path, { name: place.name, find: place.find || "" });
  placesEdited = false;
  paintPlaces(reply.places);
  return reply.places.find((p) => placeKey(p) === placeKey(place)) || null;
}
$("place-opts-refresh").addEventListener("click", async () => {
  placeOpts.busy = true;
  paintPlaceOpts();
  try {
    const fresh = await placeChange("/api/places/refresh");
    if (fresh) placeOpts.place = fresh;
    $("place-opts-status").textContent = "Hours checked just now.";
  } catch (error) {
    $("place-opts-status").textContent = error.message;
  }
  placeOpts.busy = false;
  if ($("place-opts").open) {
    paintPlaceOpts();
    focusOn($("place-opts-refresh"));
  }
});
$("place-opts-web").addEventListener("click", () => {
  const link = placeOpts.place.link;
  // On the TV there is one window: go there, and the remote's Return comes back.
  if (tv) location.href = link;
  else window.open(link, "_blank", "noopener");
});
$("place-opts-remove").addEventListener("click", async () => {
  const place = placeOpts.place;
  $("place-opts").close();
  if (!(await ask(`Remove ${place.name} from your places?`, "Remove", { danger: true }))) {
    openPlace(place);
    return;
  }
  placeOpts.place = place;
  try {
    await placeChange("/api/places/remove");
    focusOn($("places-grid").firstElementChild || $("places-add"));
  } catch (error) {
    await tell(error.message);
  }
});
$("place-opts-close").addEventListener("click", () => $("place-opts").close());
$("place-opts").addEventListener("close", () => {
  const card = placeOpts.place && [...$("places-grid").children].find((c) => c.dataset.key === placeKey(placeOpts.place));
  if (card && !$("ask").open) focusOn(card);
});
$("places-save").addEventListener("click", async () => {
  const today = new Date().toLocaleDateString("en", { month: "short", day: "numeric", year: "numeric" });
  const list = $("places-text").value.split("\n").map((row) => row.split("|").map((part) => part.trim()))
    .filter((parts) => parts[0])
    .map(([name, hours = "", find = ""]) => ({ name, hours, find, checked: hours ? today : "" }));
  try {
    placesEdited = false;
    paintPlaces((await postJson("/api/places", { places: list })).places);
    $("places-status").textContent = "Saved.";
  } catch (error) {
    $("places-status").textContent = error.message;
  }
});

// ---------------------------------------------------------------------------
// Pi: what the Pi's own sensors say, now and over the last hours
// ---------------------------------------------------------------------------

const PI_EVERY = 10000;
const SLOWS_AT = 80; // °C: where a Raspberry Pi begins to slow itself down
let piTimer = null;
let piHours = 1;
let piReport = null;

const SVG = "http://www.w3.org/2000/svg";
function svg(name, attributes = {}, text = "") {
  const node = document.createElementNS(SVG, name);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  if (text) node.textContent = text;
  return node;
}

function timeLabel(seconds, hours) {
  const when = new Date(seconds * 1000);
  const clock = when.toLocaleTimeString("en", { hour: "numeric", minute: "2-digit" }).toLowerCase();
  return hours > 24 ? `${when.toLocaleDateString("en", { weekday: "short" })} ${clock}` : clock;
}

// One line over time. `chart` = { times, values, from, to, low, high, unit, every, limit, limitLabel,
// second }; `second` = { values, label } adds a quieter dashed line on the same scale.
function drawChart(box, chart) {
  const width = Math.max(320, box.clientWidth);
  const height = Math.max(180, Math.round(Math.min(width * 0.26, window.innerHeight * 0.26)));
  const pad = { left: chart.unit.length > 2 ? 78 : 56,
    right: (chart.unit.length > 2 ? 96 : 76) + (chart.second ? 44 : 0), top: 14, bottom: 30 };
  const x = (t) => pad.left + ((t - chart.from) / (chart.to - chart.from)) * (width - pad.left - pad.right);
  const y = (v) => pad.top + (1 - (v - chart.low) / (chart.high - chart.low)) * (height - pad.top - pad.bottom);
  const root = svg("svg", { viewBox: `0 0 ${width} ${height}`, width, height, role: "img" });

  // Quiet scaffolding: a few level lines with their values, and the times along the bottom.
  const steps = 4;
  for (let i = 0; i <= steps; i += 1) {
    const value = chart.low + ((chart.high - chart.low) * i) / steps;
    root.append(svg("line", { class: "grid", x1: pad.left, x2: width - pad.right, y1: y(value), y2: y(value) }));
    root.append(svg("text", { class: "tick", x: pad.left - 10, y: y(value) + 5, "text-anchor": "end" },
      `${Math.round(value)}${chart.unit}`));
  }
  const marks = Math.max(2, Math.min(5, Math.floor((width - pad.left - pad.right) / 110)));
  for (let i = 0; i <= marks; i += 1) {
    const t = chart.from + ((chart.to - chart.from) * i) / marks;
    root.append(svg("text", { class: "tick", x: x(t), y: height - 8,
      "text-anchor": i === 0 ? "start" : i === marks ? "end" : "middle" }, timeLabel(t, piHours)));
  }
  if (chart.limit !== undefined) {
    root.append(svg("line", { class: "limit", x1: pad.left, x2: width - pad.right, y1: y(chart.limit), y2: y(chart.limit) }));
    root.append(svg("text", { class: "tick", x: pad.left + 8, y: y(chart.limit) - 7 }, chart.limitLabel));
  }

  // Each line is broken where there are no readings (the Pi was off).
  const clampY = (v) => y(Math.min(Math.max(v, chart.low), chart.high));
  const lastIndex = (values) => {
    for (let i = values.length - 1; i >= 0; i -= 1) if (values[i] !== null && values[i] !== undefined) return i;
    return -1;
  };
  const trace = (values, cls) => {
    let path = "";
    let last = null;
    let pen = false;
    chart.times.forEach((t, i) => {
      const value = values[i];
      if (value === null || value === undefined) { pen = false; return; }
      if (last !== null && t - last > chart.every * 3) pen = false;
      path += `${pen ? "L" : "M"}${x(t).toFixed(1)} ${clampY(value).toFixed(1)}`;
      pen = true;
      last = t;
    });
    if (path) root.append(svg("path", { class: cls, d: path }));
  };
  const second = chart.second;
  if (second) trace(second.values, "line second");
  trace(chart.values, "line");
  const end = lastIndex(chart.values);
  const mainY = end >= 0 ? clampY(chart.values[end]) : null;
  if (second) {
    const tail = lastIndex(second.values);
    if (tail >= 0) {
      const sx = x(chart.times[tail]);
      let sy = clampY(second.values[tail]);
      // Keep its label clear of the main line's label.
      if (mainY !== null && Math.abs(sy - mainY) < 20) sy = sy > mainY ? mainY + 20 : mainY - 20;
      root.append(svg("text", { class: "value second", x: sx + 12, y: sy + 6 },
        `${Math.round(second.values[tail])}${chart.unit} ${second.label}`));
    }
  }
  if (end >= 0) {
    const ex = x(chart.times[end]);
    root.append(svg("circle", { class: "dot", cx: ex, cy: mainY, r: 5 }));
    root.append(svg("text", { class: "value", x: ex + 12, y: mainY + 6 }, `${Math.round(chart.values[end])}${chart.unit}`));
  }

  // With a pointer: a hairline that follows it, and the reading there.
  const hair = svg("line", { class: "hair", y1: pad.top, y2: height - pad.bottom, visibility: "hidden" });
  const spot = svg("circle", { class: "dot", r: 5, visibility: "hidden" });
  root.append(hair, spot);
  const tip = document.createElement("div");
  tip.className = "chart-tip";
  tip.hidden = true;
  const readable = chart.times.map((t, i) => [t, chart.values[i], second ? second.values[i] : null])
    .filter(([, v]) => v !== null && v !== undefined);
  root.addEventListener("pointermove", (event) => {
    if (!readable.length) return;
    const bounds = root.getBoundingClientRect();
    const at = chart.from + ((event.clientX - bounds.left - pad.left) / (width - pad.left - pad.right)) * (chart.to - chart.from);
    const [t, value, other] = readable.reduce((best, point) => (Math.abs(point[0] - at) < Math.abs(best[0] - at) ? point : best));
    hair.setAttribute("x1", x(t));
    hair.setAttribute("x2", x(t));
    hair.setAttribute("visibility", "visible");
    spot.setAttribute("cx", x(t));
    spot.setAttribute("cy", y(Math.min(Math.max(value, chart.low), chart.high)));
    spot.setAttribute("visibility", "visible");
    const strong = document.createElement("b");
    strong.textContent = `${value.toFixed(1)}${chart.unit}`;
    const extra = second && other !== null && other !== undefined ? ` · ${other.toFixed(0)}${chart.unit} ${second.label}` : "";
    tip.replaceChildren(strong, `${extra} ${timeLabel(t, piHours)}`);
    tip.hidden = false;
    tip.style.left = `${Math.min(x(t) + 12, width - 170)}px`;
    tip.style.top = `${pad.top}px`;
  });
  root.addEventListener("pointerleave", () => {
    hair.setAttribute("visibility", "hidden");
    spot.setAttribute("visibility", "hidden");
    tip.hidden = true;
  });
  box.replaceChildren(root, tip);
}

function tile(label, value, detail = "", tone = "", before = null, unit = "") {
  const node = document.createElement("div");
  node.className = `tile-stat ${tone}`;
  const name = document.createElement("span");
  name.textContent = label;
  const figure = document.createElement("b");
  figure.textContent = value;
  if (before) figure.prepend(before);
  if (unit) {
    const small = document.createElement("small");
    small.className = "unit";
    small.textContent = unit;
    figure.append(small);
  }
  const more = document.createElement("small");
  more.textContent = detail;
  node.append(name, figure, more);
  return node;
}

function duration(seconds) {
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  return hours < 48 ? `${hours} h ${minutes % 60} min` : `${Math.floor(hours / 24)} days`;
}

function range(summary, unit) {
  return summary ? `Lowest ${summary.low}${unit}, average ${summary.mean}${unit}, highest ${summary.high}${unit} in this time.` : "";
}

// How a Wi-Fi signal is usually described, by its strength in dBm: [at least, bars, words].
const SIGNAL_GRADES = [[-55, 4, "excellent"], [-67, 3, "good"], [-75, 2, "fair"], [-85, 1, "weak"], [-Infinity, 0, "very weak"]];
const signalGrade = (dbm) => SIGNAL_GRADES.find(([least]) => dbm >= least);

// Four square bars, as many lit as the signal earns.
function signalBars(lit) {
  const bars = document.createElement("span");
  bars.className = "bars";
  bars.setAttribute("aria-hidden", "true");
  for (let i = 1; i <= 4; i += 1) {
    const bar = document.createElement("i");
    bar.style.height = `${25 * i}%`;
    if (i <= lit) bar.className = "lit";
    bars.append(bar);
  }
  return bars;
}

// "532 of 905 MB in use · swap 220 MB · page server 250 MB", as far as the Pi says.
function memoryDetail(r) {
  const parts = [];
  const m = r.memory_mb;
  if (m) {
    parts.push(`${m.used} of ${m.total} MB in use`);
    if (m.swap_total) parts.push(`swap ${m.swap_used} MB`);
  }
  if (r.server_mb !== null && r.server_mb !== undefined) parts.push(`page server ${r.server_mb} MB`);
  return parts.join(" · ");
}

function paintPi() {
  const r = piReport;
  const now = r.now || {};
  const has = (value) => value !== null && value !== undefined;
  const flags = r.flags;
  const tiles = [
    has(now.temperature)
      ? tile("Temperature", `${now.temperature.toFixed(0)}°C`, `slows itself down at ${SLOWS_AT}°C`)
      : tile("Temperature", "—", "this computer reports none"),
    tile("Processor", has(now.busy) ? `${now.busy.toFixed(0)}%` : "—",
      `busy, across ${r.processors} cores${has(now.clock) ? ` · ${(now.clock / 1000).toFixed(1)} GHz` : ""}`),
    tile("Memory", has(now.memory) ? `${now.memory.toFixed(0)}%` : "—", memoryDetail(r)),
  ];
  if (flags && flags.throttled) {
    const heat = flags.throttled.now || flags.warm.now ? ["Slowed down now", "too warm", "bad"]
      : flags.throttled.since_start || flags.warm.since_start ? ["Has slowed down", "for heat, since it started", "bad"]
      : ["Never slowed", "for heat, since it started", "good"];
    tiles.push(tile("Heat", ...heat));
  }
  if (flags && flags.low_voltage) {
    const low = flags.low_voltage;
    const power = low.now ? ["Too low now", "the power supply is sagging", "bad"]
      : low.since_start ? ["Has sagged", "since it started", "bad"]
      : low.since_start === false ? ["Steady", "since it started", "good"]
      : ["Steady", "right now", "good"];
    tiles.push(tile("Power supply", ...power));
  }
  if (has(now.signal)) {
    const [, lit, words] = signalGrade(now.signal);
    tiles.push(tile("Wi-Fi", now.signal.toFixed(0), words, lit >= 3 ? "" : lit >= 2 ? "fair" : "weak",
      signalBars(lit), "dBm"));
  } else {
    tiles.push(tile("Wi-Fi", "—", r.wifi === null ? "not connected" : ""));
  }
  if (has(r.uptime)) tiles.push(tile("Running for", duration(r.uptime), ""));
  $("pi-tiles").replaceChildren(...tiles);

  const frame = { times: r.time, from: r.from, to: r.to, every: r.every };
  const temps = r.temperature.filter(has);
  if (temps.length) {
    drawChart($("pi-temp"), { ...frame, values: r.temperature, unit: "°",
      low: Math.min(30, Math.floor(Math.min(...temps) / 10) * 10), high: 90,
      limit: SLOWS_AT, limitLabel: `slows itself down at ${SLOWS_AT}°C` });
    $("pi-temp-note").textContent = range(r.summary.temperature, "°C");
  } else {
    $("pi-temp").replaceChildren();
    $("pi-temp-note").textContent = "No temperature readings in this time.";
  }
  if (r.busy.some(has)) {
    drawChart($("pi-busy"), { ...frame, values: r.busy, unit: "%", low: 0, high: 100 });
    $("pi-busy-note").textContent = range(r.summary.busy, "%");
  } else {
    $("pi-busy").replaceChildren();
    $("pi-busy-note").textContent = "No readings in this time yet.";
  }
  if (r.memory.some(has)) {
    const swap = r.swap || [];
    drawChart($("pi-memory"), { ...frame, values: r.memory, unit: "%", low: 0, high: 100,
      second: swap.some(has) ? { values: swap, label: "swap" } : undefined });
    const notes = [range(r.summary.memory, "%")];
    if (r.summary.swap) notes.push(`Swap, dashed: highest ${r.summary.swap.high}%.`);
    $("pi-memory-note").textContent = notes.join(" ");
  } else {
    $("pi-memory").replaceChildren();
    $("pi-memory-note").textContent = "No readings in this time yet.";
  }
  const signals = (r.signal || []).filter(has);
  if (signals.length) {
    drawChart($("pi-signal"), { ...frame, values: r.signal, unit: " dBm",
      low: Math.min(-90, Math.floor(Math.min(...signals) / 10) * 10), high: -30,
      limit: -75, limitLabel: "below this, weak" });
    $("pi-signal-note").textContent = range(r.summary.signal, " dBm");
  } else {
    $("pi-signal").replaceChildren();
    $("pi-signal-note").textContent = "No Wi-Fi readings in this time.";
  }
}

async function loadPi() {
  clearTimeout(piTimer);
  if (currentView !== "pi") return;
  try {
    piReport = await api(`/api/health?hours=${piHours}`);
    paintPi();
    $("pi-message").textContent = "A reading is taken every 10 seconds. Gaps in a line are times the Pi was off.";
  } catch (error) {
    $("pi-message").textContent = error.message;
  }
  if (live("pi")) piTimer = setTimeout(loadPi, PI_EVERY);
}

function showPi(on) {
  clearTimeout(piTimer);
  if (on) loadPi();
}
for (const button of $("pi-range").children) {
  button.addEventListener("click", () => {
    piHours = Number(button.dataset.hours);
    for (const other of $("pi-range").children) other.setAttribute("aria-checked", String(other === button));
    loadPi();
  });
}
window.addEventListener("resize", () => { if (currentView === "pi" && piReport) paintPi(); });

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
  if (picker.on) {
    pickAt(event.clientX, event.clientY, true);
    return;
  }
  $("stage").setPointerCapture(event.pointerId);
  pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
  $("stage").classList.add("dragging");
});
$("stage").addEventListener("pointermove", (event) => {
  if (picker.on) {
    if (event.pointerType === "mouse") pickAt(event.clientX, event.clientY, false);
    return;
  }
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
  if (picker.on) return; // the eyedropper's own hint stays
  $("stage-hint").textContent =
    !focused ? "" : moving ? `Arrows move the picture · ${ok} when done` : `Press ${ok} to move the picture`;
}
$("stage").addEventListener("focus", paintStageHint);
$("stage").addEventListener("blur", () => {
  setMoving(false);
  if (picker.keys) setPicking(false);
});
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

// The eyedropper: press it, then click or tap the picture to use that colour
// as the background. With a mouse the background follows the pointer until
// you click. With a remote (or keys) a cross appears on the picture: the
// arrows move it, the background follows it, OK takes the colour and Back
// leaves the colour as it was. Pictures from other sites are read through the
// Pi, because browsers will not let a page read the colours of another site's picture.
const picker = { on: false, keys: false, x: 0.5, y: 0.5, session: -1, pixels: null, loading: null };

function setPicking(on, withKeys = false) {
  const wasKeys = picker.keys;
  picker.on = on;
  picker.keys = on && withKeys;
  $("eyedropper").setAttribute("aria-pressed", String(on));
  $("stage").classList.toggle("picking", on);
  $("stage").style.background = frame.bg; // drop any colour that was only being previewed
  $("pick-cross").hidden = !picker.keys;
  if (picker.keys) {
    // Start in the middle of the part of the picture that shows.
    const [left, top, right, bottom] = crossBounds();
    picker.x = (left + right) / 2;
    picker.y = (top + bottom) / 2;
    placeCross();
    focusOn($("stage"));
  }
  $("stage-hint").textContent = !on ? ""
    : picker.keys ? `Arrows move the cross · ${tv ? "OK" : "Enter"} takes the colour · Back cancels`
    : "Click or tap the picture to pick its colour";
  if (!on) paintStageHint();
  if (on) readablePixels().then(() => { if (picker.keys) previewCross(); }).catch(() => {});
  if (!on && wasKeys && $("viewer").open && document.activeElement === $("stage")) focusOn($("eyedropper"));
}

// Where the cross can go, as fractions of the stage: the picture, where it shows.
function crossBounds() {
  const stage = $("stage").getBoundingClientRect();
  const img = $("stage-img").getBoundingClientRect();
  const f = (v, from, size) => clamp((v - from) / size, 0, 1);
  return [f(img.left, stage.left, stage.width), f(img.top, stage.top, stage.height),
    f(img.right, stage.left, stage.width), f(img.bottom, stage.top, stage.height)];
}
function crossPoint() {
  const stage = $("stage").getBoundingClientRect();
  return [stage.left + picker.x * stage.width, stage.top + picker.y * stage.height];
}
function placeCross() {
  $("pick-cross").style.left = `${picker.x * 100}%`;
  $("pick-cross").style.top = `${picker.y * 100}%`;
}
function previewCross() {
  pickAt(...crossPoint(), false);
}
function moveCross(direction) {
  const stage = $("stage").getBoundingClientRect();
  const step = 0.025; // of the stage's width; the same distance up and down
  const [dx, dy] = { left: [-1, 0], right: [1, 0], up: [0, -1], down: [0, 1] }[direction];
  const [left, top, right, bottom] = crossBounds();
  picker.x = clamp(picker.x + dx * step, left, right);
  picker.y = clamp(picker.y + dy * step * (stage.width / stage.height), top, bottom);
  placeCross();
  previewCross();
}

function readablePixels() {
  const img = $("stage-img");
  const src = img.currentSrc || img.src;
  if (picker.session === viewer.session && picker.src === src && picker.loading) return picker.loading;
  picker.session = viewer.session;
  picker.src = src;
  picker.pixels = null;
  const url = new URL(src, location.href);
  const readable = url.origin === location.origin
    ? url.href
    : `/api/explore/readable?url=${encodeURIComponent(url.href)}`;
  const session = viewer.session;
  picker.loading = new Promise((resolve, reject) => {
    const copy = new Image();
    copy.onload = () => {
      const scale = Math.min(1, 800 / Math.max(copy.naturalWidth, copy.naturalHeight));
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(copy.naturalWidth * scale));
      canvas.height = Math.max(1, Math.round(copy.naturalHeight * scale));
      const context = canvas.getContext("2d", { willReadFrequently: true });
      context.drawImage(copy, 0, 0, canvas.width, canvas.height);
      if (session === picker.session) picker.pixels = context;
      resolve(context);
    };
    copy.onerror = () => reject(new Error("The colours of this picture could not be read."));
    copy.src = readable;
  });
  picker.loading.catch(() => {
    if (session === picker.session) picker.loading = null; // try again next time
  });
  return picker.loading;
}

function colourAt(context, clientX, clientY) {
  const box = $("stage-img").getBoundingClientRect();
  const u = (clientX - box.left) / box.width;
  const v = (clientY - box.top) / box.height;
  if (!(u >= 0 && u <= 1 && v >= 0 && v <= 1)) return null; // on the background, not the picture
  const { width, height } = context.canvas;
  // Average a few pixels so one speck of noise does not decide the colour.
  const r = 2;
  const x = clamp(Math.floor(u * width) - r, 0, Math.max(0, width - 2 * r - 1));
  const y = clamp(Math.floor(v * height) - r, 0, Math.max(0, height - 2 * r - 1));
  const w = Math.min(2 * r + 1, width);
  const h = Math.min(2 * r + 1, height);
  const data = context.getImageData(x, y, w, h).data;
  const sum = [0, 0, 0];
  for (let i = 0; i < data.length; i += 4) {
    sum[0] += data[i];
    sum[1] += data[i + 1];
    sum[2] += data[i + 2];
  }
  const count = data.length / 4;
  return "#" + sum.map((s) => Math.round(s / count).toString(16).padStart(2, "0")).join("");
}

async function pickAt(clientX, clientY, commit) {
  let context = picker.session === viewer.session ? picker.pixels : null;
  if (!context) {
    if (!commit) return; // still loading; the preview can wait
    try {
      context = await readablePixels();
    } catch (error) {
      setPicking(false);
      $("frame-note").className = "note warn";
      $("frame-note").textContent = error.message;
      return;
    }
  }
  if (!picker.on) return;
  const colour = colourAt(context, clientX, clientY);
  if (!colour) return;
  if (commit) {
    frame.bg = colour;
    setPicking(false);
    paintFrame();
  } else {
    $("stage").style.background = colour;
  }
}

// A click from a remote or keyboard has no pointer position (detail 0).
$("eyedropper").addEventListener("click", (event) =>
  setPicking(!picker.on && Boolean(frame.aspect), tv || event.detail === 0));
$("stage").addEventListener("pointerleave", () => {
  if (picker.on) $("stage").style.background = frame.bg;
});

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
  paintViewerAlbums();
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
  const mine = state.photos.find((p) => p.name === name);
  $("viewer-show").hidden = !(mine && mine.on_tv === "yes");
  paintViewerAlbums();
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
    const into = intoAlbums();
    add.textContent = progress === "adding" ? "Adding…" : progress === "added" ? "Added"
      : failed ? "Try again" : into.length ? `Add to ${namesOf(into)}` : "Add to my art";
    add.disabled = progress === "adding" || progress === "added";
    if (failed) status.className = "note problem";
    status.textContent =
      progress === "adding" ? "Downloading and converting on the Pi…"
      : progress === "added" ? addedWhere(viewer.item)
      : failed ? progress : "";
  }
  // A button that has just been disabled cannot keep the highlight.
  if ($("viewer").open && $("viewer").contains(document.activeElement) && document.activeElement.disabled) {
    focusOn($("viewer-close"));
  }
}

const addedTo = (item) => (explore.into.get(itemKey(item)) || []).map(albumById).filter(Boolean);
function addedWhere(item) {
  const into = addedTo(item);
  if (!into.length) return "In My art.";
  const onTv = into.find((a) => a.id === state.collections.on_tv);
  if (onTv) return into.length === 1
    ? `In ${onTv.name}, which is on the TV: it is sent there by itself.`
    : `In ${namesOf(into)}. ${onTv.name} is on the TV, so it is sent there by itself.`;
  return into.length === 1
    ? `In ${into[0].name}. That collection is not on the TV.`
    : `In ${namesOf(into)}. None of them is on the TV.`;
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
$("viewer-show").addEventListener("click", async () => {
  const status = $("viewer-status");
  status.className = "note";
  status.textContent = "Asking the TV…";
  try {
    await postJson("/api/tv/show", { name: viewer.name });
    status.textContent = state.tv.art_mode ? "Art Mode is showing it now." : "Chosen. Art Mode will show it.";
  } catch (error) {
    status.className = "note problem";
    status.textContent = error.message;
  }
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
  setPicking(false);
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
  into: new Map(), // "source:id" -> the collection it was added to
  saved: new Map(), // "source:id" -> its name in the library, once added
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
  rememberSearch(query);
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
  const sent = addedTo(item);
  const into = sent.length ? sent : intoAlbums();
  add.setAttribute("aria-label", `${add.textContent}${into.length ? ` to ${namesOf(into)}` : ""}: ${item.title}`);
  tile.querySelector(".badge").textContent =
    status === "adding" ? "Adding…" : status === "added" ? `✓ In ${into.length ? namesOf(into) : "My art"}` : "";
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
  const collections = intoAlbums().map((a) => a.id);
  explore.into.set(itemKey(item), collections);
  setStatus(item, "adding");
  importQueue = importQueue.then(async () => {
    try {
      const saved = await postJson("/api/explore/import", { source: item.source, id: item.id, frame: framing, collections });
      explore.saved.set(itemKey(item), saved.name);
      await refresh(); // so the picture's collections are known before they are shown
      setStatus(item, "added");
      if (viewer.mode === "explore" && itemKey(viewer.item) === itemKey(item)) paintViewerAlbums();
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

// The on-screen keyboard: on the TV, OK on the search box (or a collection's
// name box) opens it. It types into the box it was opened for.
const KEY_ROWS = ["1234567890", "qwertyuiop", "asdfghjkl'", "zxcvbnm-"];
const keyboard = { input: $("q"), home: [$("keyboard").parentNode, $("keyboard").nextSibling], go: "Save", ideas: () => [] };
const naming = () => keyboard.input === $("namer-input");
function buildKeys() {
  const key = (label, action, className = "") => {
    const button = chip(label, action);
    button.className = className;
    return button;
  };
  const type = (text) => () => typed(keyboard.input.value + text);
  const keys = [];
  for (const row of KEY_ROWS) for (const letter of row) keys.push(key(letter, type(letter)));
  keys.push(
    key("⌫", () => typed(keyboard.input.value.slice(0, -1)), "wide"),
    key("Space", type(" "), "wider"),
    key("Clear", () => typed(""), "wide"),
    key("Search", () => {
      if (naming()) return nameChosen();
      explore.focusResults = true;
      runSearch();
    }, "wider primary go")
  );
  $("keys").replaceChildren(...keys);
  // A fixed number of places for suggestions, so the keyboard never changes
  // size and the highlight is never left on a word that has gone.
  const slots = [document.createElement("p")];
  slots[0].className = "heading";
  for (let i = 0; i < WORD_SLOTS; i++) {
    const button = chip("", () => {
      if (naming()) {
        // A name is taken, then can still be changed: the highlight goes to Save.
        typed(button.textContent);
        focusOn($("keys").querySelector(".go"));
        return;
      }
      $("q").value = button.textContent;
      explore.focusResults = true;
      runSearch();
    });
    slots.push(button);
  }
  $("key-words").replaceChildren(...slots);
}
function showKeys(input = $("q")) {
  if (!$("keys").children.length) buildKeys();
  keyboard.input = input;
  // Under the box it types into: the search row, or inside the name box.
  if (naming()) $("namer-input").after($("keyboard"));
  else keyboard.home[0].insertBefore($("keyboard"), keyboard.home[1]);
  $("keys").querySelector(".go").textContent = naming() ? keyboard.go : "Search";
  words.shown = [];
  $("keyboard").hidden = false;
  showWords();
  focusOn($("keys").children[10]); // "q"
}
// `away`: the name box is closing, so the keyboard goes back under the search row.
function hideKeys(away = false) {
  const input = keyboard.input;
  if (naming() && away) {
    $("keyboard").hidden = true;
    keyboard.home[0].insertBefore($("keyboard"), keyboard.home[1]);
    keyboard.input = $("q");
    return;
  }
  if ($("keyboard").hidden) return;
  const inside = $("keyboard").contains(document.activeElement);
  $("keyboard").hidden = true;
  if (inside) focusOn(input);
}

// Suggestions beside the keys: earlier searches and the starter ideas that
// match what has been typed, then completions from DuckDuckGo (or Wikipedia).
const WORD_SLOTS = 6;
const words = { timer: 0, request: 0, shown: [], cache: new Map() };

$("q").addEventListener("input", () => { if (!$("keyboard").hidden) showWords(); });
$("namer-input").addEventListener("input", () => { if (!$("keyboard").hidden) showWords(); });

function typed(value) {
  keyboard.input.value = value.slice(0, Number(keyboard.input.maxLength) > 0 ? keyboard.input.maxLength : undefined);
  showWords();
}

// Names to start from, for a collection: rooms, seasons, kinds of picture.
const NAME_IDEAS = ["Living room", "Kitchen", "Bedroom", "Hallway", "Spring", "Summer", "Autumn", "Winter",
  "Christmas", "Holidays", "Family", "Travel", "Landscapes", "Portraits", "Black and white", "Abstract",
  "Botanical", "Maps", "Space", "Animals", "Sea", "Mountains", "Cities", "Old masters", "Impressionists",
  "Japanese prints", "Photographs", "Favourites"];
// The ideas, and your own searches, that are not already a collection's name.
function nameIdeas() {
  const taken = new Set(albumList().map((a) => a.name.toLowerCase()));
  const seen = new Set();
  return [...NAME_IDEAS, ...pastSearches()].filter((phrase) => {
    const low = phrase.toLowerCase();
    if (taken.has(low) || seen.has(low)) return false;
    seen.add(low);
    return true;
  });
}

function pastSearches() {
  try {
    const list = JSON.parse(recall("past-searches") || "[]");
    return Array.isArray(list) ? list.filter((text) => typeof text === "string") : [];
  } catch (error) {
    return [];
  }
}
function rememberSearch(query) {
  const list = [query, ...pastSearches().filter((text) => text.toLowerCase() !== query.toLowerCase())];
  remember("past-searches", JSON.stringify(list.slice(0, 20)));
}

function paintWords(heading, list, stale = false) {
  const [title, ...slots] = $("key-words").children;
  $("key-words").classList.toggle("stale", stale);
  title.textContent = list.length ? heading : "";
  slots.forEach((button, i) => {
    if (button.textContent !== (list[i] || "")) button.textContent = list[i] || "";
    button.disabled = !list[i];
  });
  words.shown = list.slice(0, WORD_SLOTS);
  // A suggestion that has just gone blank cannot keep the highlight.
  if ($("key-words").contains(document.activeElement) && document.activeElement.disabled) {
    focusOn(slots.filter((button) => !button.disabled).pop() || $("keys").children[9]);
  }
}

// Whether a suggestion still fits what has been typed: it begins with it, or
// one of its words does ("van g" fits "Vincent van Gogh").
const fits = (phrase, text) => ` ${phrase.toLowerCase()}`.includes(` ${text}`);

// Adds new suggestions after the ones already showing, which keep their places,
// so the list does not jump about while typing.
function merged(kept, more) {
  const list = [...kept];
  const have = new Set(list.map((phrase) => phrase.toLowerCase()));
  for (const phrase of more) {
    if (!have.has(phrase.toLowerCase())) {
      have.add(phrase.toLowerCase());
      list.push(phrase);
    }
  }
  return list.slice(0, WORD_SLOTS);
}

function showWords() {
  if (!$("key-words").children.length) return;
  clearTimeout(words.timer);
  const request = ++words.request;
  const text = keyboard.input.value.trim().toLowerCase().replace(/\s+/g, " ");
  if (!text && naming()) {
    paintWords("Ideas", keyboard.ideas());
    return;
  }
  if (!text) {
    const past = pastSearches();
    paintWords(past.length ? "Recent searches" : "Try one of these", past.length ? past : SUGGESTIONS);
    return;
  }
  const near = (naming() ? keyboard.ideas() : [...pastSearches(), ...SUGGESTIONS]).filter((phrase) => fits(phrase, text));
  // Keep whatever still fits; it is replaced only when better is known.
  const kept = words.shown.filter((phrase) => fits(phrase, text));
  const cached = words.cache.get(text);
  if (cached) {
    paintWords("Suggestions", merged(near, cached));
    return;
  }
  if (near.length || kept.length || text.length < 3) {
    paintWords("Suggestions", merged(near, kept));
  } else {
    // Nothing fits yet: leave the last list, dimmed, until the answer comes,
    // rather than emptying it for a moment.
    paintWords("Suggestions", words.shown, true);
  }
  if (text.length < 3 || (naming() && !keyboard.web)) return;
  // Wait for a pause in typing before asking.
  words.timer = setTimeout(async () => {
    let found;
    try {
      found = (await api(`/api/explore/suggest?q=${encodeURIComponent(text)}`)).words;
    } catch (error) {
      return; // suggestions are a nicety: keep what is there
    }
    if (words.cache.size > 200) words.cache.clear();
    words.cache.set(text, found);
    if (request !== words.request || $("keyboard").hidden) return; // typing has moved on, or stopped
    // Your own searches first, then what still shows, then the new ones.
    const still = words.shown.filter((phrase) => fits(phrase, text) && found.includes(phrase));
    paintWords("Suggestions", merged(merged(near, still), found));
  }, 200);
}

// ---------------------------------------------------------------------------
// Home, on the Settings screen: move the map until the cross is on the house.
// The Pi draws a map twice as wide and high as the box; the page slides it
// under the cross, and asks for a new one when the cross nears its edge.
// ---------------------------------------------------------------------------

const HOME_ZOOMS = [1, 2, 4, 8, 16, 32]; // km across the drawn map; the box shows half of it
const homePick = { at: null, saved: null, km: 4, img: null, want: "", moving: false, started: false };
const round5 = (v) => Math.round(v * 1e5) / 1e5;

async function startHome() {
  if (homePick.started) {
    placeHomeMap();
    return;
  }
  homePick.started = true;
  try {
    const reply = await api("/api/home");
    homePick.saved = reply.home;
    homePick.at = reply.start ? { lat: reply.start[0], lon: reply.start[1] } : null;
  } catch (error) {
    homePick.started = false;
    $("home-note").textContent = error.message;
    return;
  }
  if (!homePick.at) {
    $("home-note").textContent = "There is no place to start the map from: set FRAMEDRIVE_WEATHER_PLACE first.";
    return;
  }
  paintHomeNote();
  loadHomeMap();
}

function paintHomeNote(text) {
  const saved = homePick.saved;
  const same = saved && homePick.at && Math.abs(saved[0] - homePick.at.lat) < 1e-5 && Math.abs(saved[1] - homePick.at.lon) < 1e-5;
  $("home-note").textContent = text || (!saved ? "No home has been saved yet." : same ? "The cross is on the saved home." : "");
  $("home-back").hidden = !saved || same;
}

// Where the picture goes so that the point under the cross is homePick.at.
function placeHomeMap() {
  const box = $("home-map");
  const img = homePick.img;
  const W = box.clientWidth;
  const H = box.clientHeight;
  if (!img || !W) return;
  const ppk = (2 * W) / homePick.km; // pixels on the page per km
  const width = img.km * ppk;
  const height = (width * 9) / 16;
  const kx = 111.32 * Math.cos((img.lat * Math.PI) / 180);
  const dx = (homePick.at.lon - img.lon) * kx * ppk;
  const dy = (homePick.at.lat - img.lat) * 110.57 * ppk;
  const el = $("home-img");
  el.style.width = `${width}px`;
  el.style.height = `${height}px`;
  el.style.transform = `translate(${W / 2 - width / 2 - dx}px, ${H / 2 - height / 2 + dy}px)`;
  // Near the edge of the picture, or at another scale: ask for one centred here.
  if (img.km !== homePick.km || Math.abs(dx) > W / 4 || Math.abs(dy) > H / 4) loadHomeMap();
}

function loadHomeMap() {
  const want = { lat: round5(homePick.at.lat), lon: round5(homePick.at.lon), km: homePick.km };
  const url = `/api/home/map.jpg?${new URLSearchParams(want)}`;
  if (homePick.want) {
    homePick.pending = true; // one at a time: the Pi takes a second or so to draw each
    return;
  }
  homePick.want = url;
  const picture = new Image();
  const done = () => {
    homePick.want = "";
    if (homePick.pending) {
      homePick.pending = false;
      placeHomeMap();
    }
  };
  picture.onload = () => {
    $("home-img").src = url;
    homePick.img = want;
    done();
    placeHomeMap();
  };
  picture.onerror = () => {
    paintHomeNote("The map could not be drawn.");
    done();
  };
  picture.src = url;
}

function panHome(px, py) {
  // The map follows the hand: dragging it right brings what is west under the cross.
  const W = $("home-map").clientWidth;
  const ppk = (2 * W) / homePick.km;
  const kx = 111.32 * Math.cos((homePick.at.lat * Math.PI) / 180);
  homePick.at = { lat: homePick.at.lat + py / ppk / 110.57, lon: homePick.at.lon - px / ppk / kx };
  placeHomeMap();
  paintHomeNote();
}

function zoomHome(step) {
  const i = clamp(HOME_ZOOMS.indexOf(homePick.km) + step, 0, HOME_ZOOMS.length - 1);
  homePick.km = HOME_ZOOMS[i];
  $("home-in").disabled = i === 0;
  $("home-out").disabled = i === HOME_ZOOMS.length - 1;
  placeHomeMap();
}

function setHomeMoving(on) {
  homePick.moving = on;
  $("home-map").classList.toggle("moving", on);
  paintHomeHint();
}
function paintHomeHint() {
  const map = $("home-map");
  const ok = tv ? "OK" : "Enter";
  const focused = document.activeElement === map && (tv || map.matches(":focus-visible"));
  $("home-hint").textContent = !focused ? ""
    : homePick.moving ? `Arrows move the map · ${ok} when done` : `Press ${ok} to move the map`;
}
$("home-map").addEventListener("focus", paintHomeHint);
$("home-map").addEventListener("blur", () => setHomeMoving(false));
$("home-map").addEventListener("keydown", (event) => {
  if (event.key === "+" || event.key === "=") zoomHome(-1);
  else if (event.key === "-") zoomHome(1);
  else return;
  event.preventDefault();
});

const homeDrag = { id: null, x: 0, y: 0 };
$("home-map").addEventListener("pointerdown", (event) => {
  if (!homePick.at) return;
  homeDrag.id = event.pointerId;
  homeDrag.x = event.clientX;
  homeDrag.y = event.clientY;
  $("home-map").setPointerCapture(event.pointerId);
  $("home-map").classList.add("dragging");
});
$("home-map").addEventListener("pointermove", (event) => {
  if (event.pointerId !== homeDrag.id) return;
  panHome(event.clientX - homeDrag.x, event.clientY - homeDrag.y);
  homeDrag.x = event.clientX;
  homeDrag.y = event.clientY;
});
for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
  $("home-map").addEventListener(type, () => {
    homeDrag.id = null;
    $("home-map").classList.remove("dragging");
  });
}
$("home-map").addEventListener("wheel", (event) => {
  if (!homePick.at) return;
  event.preventDefault();
  zoomHome(event.deltaY > 0 ? 1 : -1);
}, { passive: false });
$("home-in").addEventListener("click", () => zoomHome(-1));
$("home-out").addEventListener("click", () => zoomHome(1));
$("home-back").addEventListener("click", () => {
  if (!homePick.saved) return;
  homePick.at = { lat: homePick.saved[0], lon: homePick.saved[1] };
  placeHomeMap();
  paintHomeNote();
});
$("home-save").addEventListener("click", async () => {
  if (!homePick.at) return;
  const spot = { lat: round5(homePick.at.lat), lon: round5(homePick.at.lon) };
  if (!(await ask("Save this as home? FrameDrive restarts to use it, which takes about 20 seconds.", "Save"))) {
    focusOn($("home-save"));
    return;
  }
  try {
    const reply = await postJson("/api/home", spot);
    homePick.saved = reply.home;
    paintHomeNote("Saved. FrameDrive is restarting to use it…");
    // It goes away for a few seconds; say so once it answers again.
    await new Promise((resolve) => setTimeout(resolve, 4000));
    for (let tries = 0; tries < 30; tries++) {
      try {
        await api("/api/home");
        paintHomeNote("Saved, and FrameDrive has restarted: the maps now use this home.");
        break;
      } catch (error) {
        await new Promise((resolve) => setTimeout(resolve, 2000));
      }
    }
  } catch (error) {
    paintHomeNote(error.message);
  }
  focusOn($("home-save"));
});
new ResizeObserver(placeHomeMap).observe($("home-map"));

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
  focusOn(currentView === "library" && first ? first : tabFor(currentView));
}
focusFallback.ifLost = () => {
  const active = document.activeElement;
  if (!active || active === document.body || !active.getClientRects().length) focusFallback();
};

// The dialog the remote steers in: the one on top when two are open.
const DIALOGS = ["ask", "namer", "tvpic", "place-pick", "place-opts", "viewer"];
const openDialog = () => DIALOGS.map($).find((dialog) => dialog.open) || null;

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
  // Scrolled down past the highlight (there was nothing to stop at down there):
  // Up scrolls back towards it before it moves anywhere.
  if (!dialog && direction === "up" && window.scrollY > 0 && !header.contains(from)
      && from.getBoundingClientRect().bottom < header.getBoundingClientRect().bottom) {
    window.scrollBy({ top: -window.innerHeight * 0.6, behavior: "smooth" });
    return;
  }
  // While the on-screen keyboard is open, stay within it and the search row.
  const pen = [$("keyboard"), $("search-form")];
  const penned = !$("keyboard").hidden && !naming() && pen.some((area) => area.contains(from));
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
  if (best) {
    focusOn(best);
  } else if (!dialog && !horizontal) {
    // Nothing more to stop at that way, but there may be more page to see: scroll it.
    window.scrollBy({ top: (direction === "down" ? 1 : -1) * window.innerHeight * 0.6, behavior: "smooth" });
  }
}

// Back: step out of whatever is open, then up to the tabs, then to My art.
function goBack() {
  if ($("ask").open) {
    $("ask").close("no");
  } else if ($("namer").open) {
    // Back from the keys goes to the name box first, then closes it.
    if (!$("keyboard").hidden && $("keyboard").contains(document.activeElement)) hideKeys();
    else $("namer").close("");
  } else if ($("tvpic").open) {
    $("tvpic").close();
  } else if ($("place-pick").open) {
    $("place-pick").close("");
  } else if ($("viewer").open) {
    if (picker.on) setPicking(false);
    else if (moving) setMoving(false);
    else $("viewer").close();
  } else if ($("place-opts").open) {
    $("place-opts").close();
  } else if (homePick.moving && document.activeElement === $("home-map")) {
    setHomeMoving(false);
  } else if (!$("keyboard").hidden) {
    hideKeys();
    focusOn(keyboard.input);
  } else if (!tv) {
    return false;
  } else if (currentView === "videos" && videoView.channel && !header.contains(document.activeElement)) {
    loadVideoHome({ focus: true });
  } else if (!header.contains(document.activeElement)) {
    window.scrollTo(0, 0);
    focusOn(tabFor(currentView));
  } else if (currentView !== "library") {
    showView("library");
    focusOn($("tab-art"));
  }
  return true;
}

document.addEventListener("keydown", (event) => {
  if (event.altKey || event.ctrlKey || event.metaKey) return;
  const active = document.activeElement;
  const typing = active && active.matches('input[type="search"], input[type="text"]');

  if (BACK_KEYS.has(event.key) || (tv && event.key === "Backspace" && !typing)) {
    if (goBack()) event.preventDefault();
    return;
  }

  const direction = DIRECTIONS[event.key];
  if (homePick.moving && active === $("home-map") && direction) {
    const step = $("home-map").clientWidth * 0.06;
    const [px, py] = { left: [step, 0], right: [-step, 0], up: [0, step], down: [0, -step] }[direction];
    panHome(px, py);
    event.preventDefault();
    return;
  }
  if (picker.keys && active === $("stage") && (direction || event.key === "Enter")) {
    if (direction) moveCross(direction);
    else pickAt(...crossPoint(), true);
    event.preventDefault();
    return;
  }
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
    if (active === $("home-map")) {
      setHomeMoving(!homePick.moving);
      event.preventDefault();
    } else if (active === $("stage")) {
      setMoving(!moving);
      event.preventDefault();
    } else if (active && active.matches('input[type="checkbox"]')) {
      active.click();
      event.preventDefault();
    } else if (tv && typing && $("keyboard").hidden) {
      showKeys(active);
      event.preventDefault();
    }
  }
}, true);

// ---------------------------------------------------------------------------
// Videos: the household's video library, like YouTube without the rest of
// YouTube. Channels, then a channel's videos in the order a parent chose (or
// one of its playlists), then the video full-screen. On the TV the remote
// drives the player: OK pauses, left and right skip ten seconds, Back stops.
// Where a video was stopped is kept on the Pi, so it carries on from there.
// ---------------------------------------------------------------------------

const videoView = { channel: null, list: "all", home: null };
const player = { video: null, list: [], open: false, saved: 0, beat: 0, barTimer: null, nextTimer: null, ended: false };

function clockTime(seconds) {
  const s = Math.max(0, Math.floor(seconds || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const pad = (n) => String(n).padStart(2, "0");
  return h ? `${h}:${pad(m)}:${pad(s % 60)}` : `${m}:${pad(s % 60)}`;
}

const pictureOf = (id) => `/videos/picture/${encodeURIComponent(id)}.jpg`;

function videoTile(video, { showFrom = false } = {}) {
  const tile = document.createElement("button");
  tile.type = "button";
  tile.className = "video-tile";
  tile.dataset.id = video.id;
  const pic = document.createElement("span");
  pic.className = "video-pic";
  const img = document.createElement("img");
  img.alt = "";
  img.loading = "lazy";
  img.src = pictureOf(video.id);
  img.addEventListener("error", () => img.remove(), { once: true });
  pic.append(img);
  if (video.duration) {
    const length = document.createElement("span");
    length.className = "video-length";
    length.textContent = clockTime(video.duration);
    pic.append(length);
  }
  if (video.at && video.duration) {
    const bar = document.createElement("span");
    bar.className = "video-progress";
    bar.style.setProperty("--done", `${Math.min(100, (100 * video.at) / video.duration)}%`);
    pic.append(bar);
  }
  if (video.watched && !video.at) tile.classList.add("watched");
  const title = document.createElement("b");
  title.textContent = video.title;
  const under = document.createElement("small");
  under.textContent = [showFrom && video.channel_name, video.watched && !video.at ? "Watched" : ""]
    .filter(Boolean).join(" · ");
  tile.append(pic, title, under);
  return tile;
}

function videosMessage(text) {
  $("videos-message").textContent = text || "";
  $("videos-message").hidden = !text;
}

async function loadVideoHome({ focus = false } = {}) {
  videoView.channel = null;
  $("videos-channel").hidden = true;
  $("videos-home").hidden = false;
  try {
    const home = await api("/api/videos");
    if (currentView !== "videos" || videoView.channel) return;
    videoView.home = home;
    videosMessage(home.channels.length ? "" : "No channels on the TV yet. A parent adds them in the library app.");
    $("videos-carry").hidden = !home.carry_on.length;
    $("videos-carry-grid").replaceChildren(...home.carry_on.map((video) => {
      const tile = videoTile(video, { showFrom: true });
      tile.addEventListener("click", async () => {
        try {
          const channel = await api(`/api/videos/${video.channel}`);
          playVideo(channel.videos.find((v) => v.id === video.id) || video, channel.videos, channel.name);
        } catch (error) {
          videosMessage(error.message);
        }
      });
      return tile;
    }));
    $("videos-channels").replaceChildren(...home.channels.map((channel) => {
      const card = document.createElement("button");
      card.type = "button";
      card.className = "channel-card";
      card.dataset.id = channel.id;
      const pic = document.createElement("span");
      pic.className = "video-pic";
      if (channel.picture) {
        const img = document.createElement("img");
        img.alt = "";
        img.src = pictureOf(channel.picture);
        img.addEventListener("error", () => img.remove(), { once: true });
        pic.append(img);
      }
      const name = document.createElement("b");
      name.textContent = channel.name;
      const line = document.createElement("small");
      line.textContent = [plural(channel.videos, "video"), channel.unwatched ? `${channel.unwatched} not watched yet` : ""]
        .filter(Boolean).join(" · ");
      card.append(pic, name, line);
      card.addEventListener("click", () => openChannel(channel.id));
      return card;
    }));
    if (focus && tv) focusOn($("videos-carry-grid").firstElementChild || $("videos-channels").firstElementChild);
    else if (tv) focusFallback.ifLost();
  } catch (error) {
    videosMessage(error.message);
  }
}

async function openChannel(id, { list = "all", focusId = null } = {}) {
  videoView.channel = { id, name: "", videos: [], playlists: [] };
  videoView.list = list;
  $("videos-home").hidden = true;
  $("videos-channel").hidden = false;
  $("videos-grid").replaceChildren();
  $("videos-lists").replaceChildren();
  $("videos-channel-name").textContent = "";
  $("videos-count").textContent = "";
  try {
    const channel = await api(`/api/videos/${id}`);
    if (!videoView.channel || videoView.channel.id !== id) return;
    videoView.channel = channel;
    videosMessage("");
    $("videos-channel-name").textContent = channel.name;
    paintChannel(focusId);
  } catch (error) {
    videosMessage(error.message);
    if (tv) focusOn($("videos-back"));
  }
}

function channelList() {
  const channel = videoView.channel;
  const playlist = channel.playlists.find((p) => String(p.id) === String(videoView.list));
  if (!playlist) return channel.videos;
  const byId = new Map(channel.videos.map((v) => [v.id, v]));
  return playlist.videos.map((id) => byId.get(id)).filter(Boolean);
}

function paintChannel(focusId = null) {
  const channel = videoView.channel;
  const chip = (value, label) => {
    const button = document.createElement("button");
    button.type = "button";
    button.setAttribute("role", "radio");
    button.setAttribute("aria-checked", String(String(value) === String(videoView.list)));
    button.textContent = label;
    button.addEventListener("click", () => {
      videoView.list = value;
      paintChannel();
      focusOn([...$("videos-lists").children].find((b) => b.getAttribute("aria-checked") === "true"));
    });
    return button;
  };
  $("videos-lists").hidden = !channel.playlists.length;
  $("videos-lists").replaceChildren(
    chip("all", "All videos"),
    ...channel.playlists.map((p) => chip(p.id, `${p.name} · ${p.videos.length}`)),
  );
  const list = channelList();
  const left = list.filter((v) => !v.watched).length;
  $("videos-count").textContent = `${plural(list.length, "video")}${left && left < list.length ? `, ${left} not watched yet` : ""}`;
  $("videos-grid").replaceChildren(...list.map((video) => {
    const tile = videoTile(video);
    tile.addEventListener("click", () => playVideo(video, list, channel.name));
    return tile;
  }));
  if (!list.length) videosMessage("Nothing in this channel is ready to watch yet.");
  if (focusId !== false && tv) {
    // Back on the one just watched, else the first not watched yet: where you would carry on.
    const tiles = [...$("videos-grid").children];
    const target = (focusId && tiles.find((t) => t.dataset.id === focusId))
      || tiles.find((t, i) => !list[i].watched || list[i].at) || tiles[0];
    if (target) focusOn(target);
  }
}

function showVideos(on) {
  if (!on) {
    if (player.open) pausePlayer();
    return;
  }
  if (player.open) return;
  if (videoView.channel) openChannel(videoView.channel.id, { list: videoView.list });
  else loadVideoHome();
}

$("videos-back").addEventListener("click", () => loadVideoHome({ focus: true }));

// --- the player

function postStopped() {
  const { video } = player;
  const v = $("player-video");
  if (!video || !v.duration) return;
  player.saved = Date.now();
  video.at = v.currentTime;
  postJson(`/api/videos/${video.channel}/${encodeURIComponent(video.id)}/stopped`, {
    at: v.currentTime, length: v.duration,
  }).catch(() => {});
}

function showBar(stay = false) {
  $("player").classList.add("bar");
  clearTimeout(player.barTimer);
  if (!stay && !$("player-video").paused) {
    player.barTimer = setTimeout(() => $("player").classList.remove("bar"), 4000);
  }
}

function paintBar() {
  const v = $("player-video");
  $("player-time").textContent = clockTime(v.currentTime);
  $("player-length").textContent = v.duration ? clockTime(v.duration) : "";
  $("player-done").style.width = v.duration ? `${(100 * v.currentTime) / v.duration}%` : "0";
}

function playVideo(video, list, channelName) {
  clearTimeout(player.nextTimer);
  player.video = video;
  player.list = list;
  player.channelName = channelName;
  player.ended = false;
  player.open = true;
  const v = $("player-video");
  v.controls = !tv;
  $("player").hidden = false;
  $("player-next").hidden = true;
  $("player-problem").hidden = true;
  $("player-paused").hidden = true;
  $("player-name").textContent = video.title;
  $("player-from").textContent = [channelName, video.from && video.from !== channelName ? video.from : ""]
    .filter(Boolean).join(" · ");
  document.body.classList.add("watching");
  v.poster = pictureOf(video.id);
  v.src = `/videos/file/${encodeURIComponent(video.id)}.mp4`;
  const start = video.at && (!video.duration || video.duration - video.at >= Math.min(20, video.duration * 0.1)) ? video.at : 0;
  v.addEventListener("loadedmetadata", () => { if (start) v.currentTime = start; }, { once: true });
  v.play().catch(() => {}); // a phone may want a tap first: its own controls are there
  showBar();
  paintBar();
}

function pausePlayer() {
  const v = $("player-video");
  if (!v.paused) v.pause();
}

function togglePause() {
  const v = $("player-video");
  if (v.paused) v.play().catch(() => {});
  else v.pause();
}

function skip(seconds) {
  const v = $("player-video");
  if (!v.duration) return;
  v.currentTime = clamp(v.currentTime + seconds, 0, Math.max(0, v.duration - 0.5));
  paintBar();
  showBar();
}

function closePlayer() {
  if (!player.open) return;
  const v = $("player-video");
  if (!player.ended) postStopped();
  clearTimeout(player.nextTimer);
  clearTimeout(player.barTimer);
  v.pause();
  v.removeAttribute("src");
  v.load(); // lets go of the stream
  player.open = false;
  $("player").hidden = true;
  $("player").classList.remove("bar");
  document.body.classList.remove("watching");
  const was = player.video;
  player.video = null;
  // Back where the video was chosen, on it, with what was watched brought up to date.
  if (videoView.channel && currentView === "videos") openChannel(videoView.channel.id, { list: videoView.list, focusId: was && was.id });
  else if (currentView === "videos") loadVideoHome({ focus: true });
}

function upNext() {
  const at = player.list.findIndex((v) => v.id === player.video.id);
  return at >= 0 ? player.list[at + 1] || null : null;
}

function offerNext() {
  const next = upNext();
  $("player-next").hidden = false;
  $("player").classList.add("bar");
  if (!next) {
    $("player-next-name").textContent = "That was the last one.";
    $("player-count").textContent = "";
    $("player-next-go").hidden = true;
    focusOn($("player-next-stop"));
    return;
  }
  $("player-next-go").hidden = false;
  $("player-next-name").textContent = next.title;
  focusOn($("player-next-go"));
  let left = 10;
  const count = () => {
    $("player-count").textContent = `in ${left}`;
    if (left-- <= 0) playVideo(next, player.list, player.channelName);
    else player.nextTimer = setTimeout(count, 1000);
  };
  count();
}

$("player-next-go").addEventListener("click", () => {
  const next = upNext();
  if (next) playVideo(next, player.list, player.channelName);
});
$("player-next-stop").addEventListener("click", closePlayer);
$("player-close").addEventListener("click", closePlayer);

{
  const v = $("player-video");
  v.addEventListener("timeupdate", () => {
    paintBar();
    if (!player.open || v.paused) return;
    lastPress = Date.now(); // watching counts as being looked at: the page does not rest
    if (Date.now() - player.saved > 15000) postStopped();
    if (tv && Date.now() - player.beat > 60000) {
      player.beat = Date.now();
      postJson("/api/videos/playing", {}).catch(() => {});
    }
  });
  v.addEventListener("play", () => { $("player-paused").hidden = true; showBar(); });
  v.addEventListener("pause", () => {
    if (!player.open || player.ended) return;
    $("player-paused").hidden = false;
    showBar(true);
    postStopped();
  });
  v.addEventListener("ended", () => {
    const { video } = player;
    player.ended = true;
    $("player-paused").hidden = true;
    postJson(`/api/videos/${video.channel}/${encodeURIComponent(video.id)}/stopped`, { at: v.duration, length: v.duration }).catch(() => {});
    postJson(`/api/videos/${video.channel}/${encodeURIComponent(video.id)}/watched`, { watched: true }).catch(() => {});
    video.watched = true;
    video.at = 0;
    offerNext();
  });
  v.addEventListener("error", () => {
    if (!player.open || !v.getAttribute("src")) return;
    $("player-problem").textContent = "This video would not play. Back goes to the channel.";
    $("player-problem").hidden = false;
    showBar(true);
  });
}

// The remote, while a video is on: before the rest of the page sees the press.
window.addEventListener("keydown", (event) => {
  if (!player.open || event.altKey || event.ctrlKey || event.metaKey) return;
  const back = BACK_KEYS.has(event.key) || (tv && event.key === "Backspace");
  if (!$("player-next").hidden) {
    // Up next: the two buttons, and Back. OK presses the highlighted button as usual.
    if (back) closePlayer();
    else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      clearTimeout(player.nextTimer);
      $("player-count").textContent = "";
      const go = $("player-next-go");
      focusOn(event.key === "ArrowLeft" && !go.hidden ? go : $("player-next-stop"));
    } else return; // OK is the highlighted button's own click
    event.preventDefault();
    event.stopImmediatePropagation();
    return;
  }
  if (!tv && !back) return; // a phone or computer uses the video's own controls
  if (back) closePlayer();
  else if (event.key === "Enter" || event.key === " " || event.key === "MediaPlayPause") { togglePause(); showBar(); }
  else if (event.key === "MediaPlay") $("player-video").play().catch(() => {});
  else if (event.key === "MediaPause") pausePlayer();
  else if (event.key === "MediaStop") closePlayer();
  else if (event.key === "ArrowLeft" || event.key === "MediaRewind") skip(-10);
  else if (event.key === "ArrowRight" || event.key === "MediaFastForward") skip(10);
  else if (event.key === "ArrowUp" || event.key === "ArrowDown") showBar();
  else return;
  event.preventDefault();
  event.stopImmediatePropagation();
}, true);
$("player").addEventListener("pointermove", () => showBar());

// The time, in the corner of every screen on the TV.
function tick() {
  const now = new Date().toLocaleTimeString("en", { hour: "numeric", minute: "2-digit" }).toLowerCase();
  $("clock").textContent = now;
  $("rest-clock").textContent = now;
  setTimeout(tick, 60000 - (Date.now() % 60000) + 50);
}
if (tv) tick();

const startView = location.hash.slice(1);
if (VIEWS.includes(startView) && startView !== "library") showView(startView);
else loadOnTv();
refresh();
