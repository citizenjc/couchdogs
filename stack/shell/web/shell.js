"use strict";
// A drag from a touchscreen or mouse (ADR 0028) must not select text or drag
// tiles; the CSS says so too, this covers engines that ignore user-select.
// Clicks still fire: only the default (selection, drag) is cancelled.
for (const kind of ["selectstart", "dragstart", "mousedown"]) {
  document.addEventListener(kind, (e) => e.preventDefault());
}
// Couchdogs home screen, for a game pad today and a TV remote later, so
// every action has a pad button and a remote key (shown together in the
// hints at the bottom):
//   move      D-pad / left stick / arrows
//   OK        A / Enter (remote OK)          play or resume the focused app
//   Options   Start / ContextMenu (remote Menu, "m" for testing)
//   Back      B / Escape / Backspace (remote Back)
// Options opens a small menu over the focused app: Open or Resume, and Stop
// when it runs or Uninstall when it does not. A stop is two deliberate steps (Options, then Stop), so it
// needs no second confirmation. When the runner must close other apps to
// make room (memory budget), it asks first in the same kind of card.
// Every home's options live on the Settings page (ADR 0029), the last tile on
// every home: paired devices (rename, forget), "Others can join this screen",
// the sign-in code, grouping the apps by kind, the clock, and About.
// Every home has all of them: a household may have no TV.
// Starting shows a card until the runner says the app's window is really on
// screen ("shown"), then the app covers the page.
// A device that asks the server to pair gets a PIN card: the four digits are
// typed with the pad (Up/Down wheel a digit, Left/Right move, A sends), because
// the TV has no keyboard. The card also asks what the device is (Handheld,
// Phone, Tablet, Laptop, PC), so the household sees a name it understands
// instead of "Device at 192.0.2.20" (ADR 0029). The card never covers another
// card: the PIN is asked on the home screen, and an app in front is not
// interrupted.
// First run (M7c): on a box with no apps the page opens a wizard before the
// home, five pages by pad (A next or toggle, B back): welcome, Watch, Play,
// phone or laptop, then Install. The Settings page shows the sign-in code
// (ADR 0031) on every home. The wizard opens on whichever home
// is first while it is due, the TV's or a device's (a household may have no
// TV), and closes on the others' next poll once one finishes it. Any refusal
// from /api/household (the runner down, an older runner) means no wizard.
// An app runs once per household: a launch refused because it
// runs on another screen opens a card offering only to join it.
// Joining (ADR 0025): every home has one "Join" tile beside the Store, shown
// while there is a screen to join or someone watching this screen, and A opens
// a page in the Store's tiles: the TV first, then the other devices, each with
// what runs there and, for a device that disconnected, how long ago. A second
// section, "Watching your screen", lists who watches this screen (M6c); A on
// one of them offers "Stop sharing", so nobody walks to the other screen to
// end a watch. A on a screen opens its card.

const COLS = 6;
// Household values from the runner (ADR 0029), read from every home: whether
// the home and the Store group their apps by kind (Watch, then Play) and which
// clock the header shows. Recipes keep their kind either way.
let prefs = { groupByKind: false, clock: "24h", voiceLanguages: [], voiceRemote: false,
              buttonLabels: "auto" };
// The Whisper codes the voice service takes and their names, in the same order
// as the runner's settings.py. None picked means any language (Task 6).
const VOICE_LANGUAGES = [
  ["en", "English"], ["pt", "Português"], ["es", "Español"], ["fr", "Français"],
  ["de", "Deutsch"], ["it", "Italiano"], ["nl", "Nederlands"], ["pl", "Polski"],
  ["uk", "Українська"], ["ru", "Русский"], ["tr", "Türkçe"], ["ar", "العربية"],
  ["hi", "हिन्दी"], ["zh", "中文"], ["ja", "日本語"], ["ko", "한국어"],
  ["sv", "Svenska"], ["da", "Dansk"], ["no", "Norsk"], ["fi", "Suomi"],
];
const MAX_VOICE_LANGUAGES = 5;
const KIND_GROUPS = [["watch", "Watch"], ["play", "Play"]];
const POLL_MS = 3000;
const STORE_MS = 1000; // the store's own poll: progress moves every second
const FAST_MS = 500; // while a start card waits or a stop runs
const START_MS = 60000; // after the launch answer: no window by then is an error
const ASK_MS = 15000; // no answer to "close ... to make room?" cancels
const PAIR_GUARD_MS = 600; // see openPair: the A that opened a tile must not send 0000
const AXIS = 0.6;
const REPEAT_MS = [400, 120]; // first repeat, then every

let apps = [];
let focus = 0;
let card = null; // the open card: {kind: "menu" | "start" | "wait" | "message" | "pair", ...}
let launching = false; // a launch request is out (it can take minutes: pulls)
const stopping = new Set(); // app ids with a stop request out
const ignoredPairs = new Set(); // pair ids the player closed (Back), until they leave the list
let drawn = ""; // what the tiles show, so polling only redraws on a change
let hinted = "";
let hintedFamily = ""; // the family the last drawn hints used (ADR 0046)
// The open store page (M7a): {apps: null until the first poll, row, col,
// storeError: the household's line when the last fetch failed}. It is a page
// of its own, not a card, so the pad moves between its two rows.
let store = null;
let storeTimer;
let storePolling = false;
// The first-run wizard (M7c), or null. wizardDecided turns true once the runner
// says there is none (it never comes back: the runner remembers it is done).
let wizard = null;
let wizardDecided = false;
let wizardChecking = false;
const WIZARD_PAGES = ["welcome", "watch", "play", "phone", "install"];

// The wizard's page list as this screen needs it (ADR 0038 amendment): the TV
// gets the controller page first while it has no controller, a device never.
// A page is chosen by name, not number, because the list differs per screen and
// shrinks when a controller arrives.
function wizardPages() {
  return shared.tv && controller && !controllerSkipped ? ["controller", ...WIZARD_PAGES] : WIZARD_PAGES;
}
function wizardPage() { return wizard.page; }
const GAMES_NOTE = "Games come from the games folder set with ./couchdogs setup.";
// The last tile on every home; it is not an app, it opens the store page.
const STORE_TILE = { id: "store", store: true, icon: "icons/store.svg", title: "Store",
                     running: false, paused: false, front: false, shown: false };
// The very last tile on every home (ADR 0029): it is not an app, it opens the
// Settings page, where every home's options live.
const SETTINGS_TILE = { id: "settings", settingsPage: true, icon: "icons/settings.svg",
                        title: "Settings", running: false, paused: false, front: false, shown: false };
// What a device may be, picked on the PIN card and when renaming one (ADR 0029).
const DEVICE_KINDS = ["Handheld", "Phone", "Tablet", "Laptop", "PC"];
// A screen's icon on the Join page. A device's name is its kind from the PIN
// card ("Laptop", or "Laptop 2" when that is taken), so the name picks the
// icon; a name that is not a kind (its DNS name, a rename) gets the neutral
// one.
function screenIcon(screen, title) {
  if (screen === "tv") return "icons/join-tv.svg";
  const m = /^(handheld|phone|tablet|laptop|pc)(?: \d+)?$/i.exec(String(title || "").trim());
  return m ? `icons/join-${m[1].toLowerCase()}.svg` : "icons/join-device.svg";
}
// The one Join tile on every home (ADR 0025), just before the Store and only
// while there is a screen to join or someone watching this screen; it is not
// an app, it opens the Join page.
const JOIN_TILE = { id: "join", joinPage: true, icon: "icons/join.svg", title: "Join",
                    running: false, paused: false, front: false, shown: false };
// The screens this home can join, from the last GET /api/home. One tile for
// all of them: a tile per screen filled the home once two screens were up.
let joinList = [];
// Who watches this screen (M6c), from the last GET /api/home: the TV while it
// shows this screen, and every device that joined it. The same one tile and
// page, a section below the screens.
let watchers = [];
// The open Join page (ADR 0025): {row, col}, row 0 the screens to join and row
// 1 who watches this screen. A page of its own, like the Store's, and it is
// drawn from the home poll: no endpoint of its own.
let joinPage = null;
// The open Settings page (ADR 0029): {row}. Like the Store and Join pages, it
// is drawn from the home poll; the devices are its own GET /api/devices.
let settingsPage = null;
let pairedDevices = null; // null until /api/devices answers
// What the last GET /api/home said about joining and the household (the
// runner's other answers do not carry it): this screen's setting, whether this
// is the TV, the names of the screens offered, and the TV's About.
let shared = { joinable: null, tv: false, names: {}, about: null };
// What the TV says when nothing can drive it (ADR 0038 amendment): the home's
// "controller" object, or {state: "connected"} for the 2 s after it turns null.
// null: nothing to show. It feeds the wizard's controller page and the
// header's dim pad (drawInputs).
let controller = null;
let controllerTimer = null;
let controllerSkipped = false; // OK on the wizard's controller page
// The inputs playing on this screen now, from the home's "inputs" (padd via
// the runner): [{kind, player, battery, charging}]. Drawn by drawInputs.
let inputs = [];

const $ = (id) => document.getElementById(id);
document.documentElement.style.setProperty("--cols", COLS);

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

// An app icon that failed to load (the runner restarting, the store index not
// fetched yet) is asked for again on a later draw: Servo keeps a failed image
// for the life of the kiosk and never asks for the same URL twice. At most
// once per ICON_RETRY_MS per icon, and only while one has failed.
const ICON_RETRY_MS = 30000;
const iconFailed = new Set();
function iconRetryKey() {
  return iconFailed.size ? Math.floor(Date.now() / ICON_RETRY_MS) : 0;
}
function appIcon(url, cls) {
  const img = el("img", cls);
  img.src = iconFailed.has(url) ? url + "?retry=" + iconRetryKey() : url;
  img.alt = "";
  img.onload = () => iconFailed.delete(url);
  img.onerror = () => { iconFailed.add(url); img.remove(); }; // the name still shows
  return img;
}

// Short notes (a failed poll, "no apps"), gone after a while.
// Every message is a centred card (message() below): nothing is drawn between
// the cards and the bottom bar. A card already open is not replaced by a later
// message unless it is one of these errors.
function fail(title, e, app) { message(title, e.message, app); }

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  const r = await fetch(path, opts);
  const data = await r.json();
  if (!r.ok) {
    const err = new Error(data.error || r.status);
    if (data.busy) err.busy = data.busy; // the launch refusal the busy card draws
    throw err;
  }
  return data;
}

function byId(id) { return apps.find((a) => a.id === id); }

// One short note on the screen's status pill (ADR 0033). The runner draws it
// over whatever shows, in the same pill a join or a hold uses, so the page does
// not keep a card open for something nobody has to answer. A notice that does
// not reach the runner is dropped: it is a courtesy, never a refusal.
function toast(text, seconds = 4) {
  api("/api/notify", { text, seconds }).catch(() => {});
}

// A remote device's home also lists the screens it can join (ADR 0025: the TV
// and the other devices). They are one tile and one page, not a tile each.
// Remember what the runner said about joining. Names are text only (textContent).
function noteShared(home) {
  const names = { tv: "the TV" };
  for (const j of home.join) names[j.screen] = j.screen === "tv" ? "the TV" : j.title;
  shared = { joinable: typeof home.joinable === "boolean" ? home.joinable : null, tv: home.tv === true,
             names, about: shared.about, name: typeof home.name === "string" ? home.name : "",
             device: typeof home.device === "string" ? home.device : "", // this device's id
             household: Boolean(home.settings), // a runner from before ADR 0029 has none
             picture: home.tv === true && home.picture ? home.picture : null }; // the TV's (ADR 0034)
  const next = home.tv === true && home.controller && typeof home.controller === "object"
    ? home.controller : null;
  inputs = Array.isArray(home.inputs) ? home.inputs.filter((i) => i && typeof i === "object") : [];
  noteController(next);
}

// Everything a GET /home answer says about joining and the controller, taken
// on every home poll: the store page keeps this poll alive too, so its panel
// must still follow a pairing instead of freezing.
function noteHome(home) {
  joinList = home.join;
  watchers = Array.isArray(home.watchers) ? home.watchers : [];
  noteShared(home);
}

// The TV's "No controller" state (ADR 0038 amendment). Turning null after it
// showed means a controller just paired or was plugged in: the wizard's page
// says "Connected" for 2 s, then moves on. A paired pad that went to sleep is no change here (the runner
// keeps controller null while it has one), so it never comes back on a normal
// disconnect.
function noteController(next) {
  if (next) {
    if (controllerTimer) { clearTimeout(controllerTimer); controllerTimer = null; }
    controller = next;
    // The wizard opened before the first home poll knew the TV had none: start
    // it at the controller page now, while it is still on its first page.
    if (wizard && !wizard.controllerSeen && !controllerSkipped && wizardPage() === "welcome") {
      wizard.controllerSeen = true;
      wizard.page = "controller";
      wizard.row = 0;
    }
    return;
  }
  if (!controller || controller.state === "connected") return;
  controller = { state: "connected", name: null };
  if (controllerTimer) clearTimeout(controllerTimer);
  controllerTimer = setTimeout(() => {
    controllerTimer = null;
    controller = null;
    // A wizard waiting on it moves on by itself (the page is the panel then).
    if (wizard && wizardPage() === "controller") {
      controllerSkipped = true; // done once a controller arrived: no going back
      wizardGo("welcome");
      return;
    }
    render();
  }, 2000);
}

const CONTROLLER_WORDS = {
  looking: { title: "No controller",
             text: "Put a controller, remote or keyboard in pairing mode. Couchdogs pairs it by itself." },
  off: { title: "No controller", text: "Plug in a controller or keyboard by USB." },
};

function controllerWords(state) {
  if (state.state === "connected") return { title: "Connected", text: "" };
  if (state.state === "pairing") return { title: "Pairing " + (state.name || "a device") + "...", text: "" };
  return CONTROLLER_WORDS[state.state] || CONTROLLER_WORDS.looking;
}

// The header's words beside the dim pad while the TV has nothing to drive it.
function inputsWords(state) {
  if (state.state === "pairing") return "Pairing " + (state.name || "a device") + "\u2026";
  if (state.state === "off") return "Plug in a controller";
  if (state.state === "connected") return "";
  return "Pair a controller";
}

const INPUT_KINDS = ["pad", "remote", "keyboard", "mouse"];

// A battery as 4 bars, amber at one: the header's inputs and the Bluetooth card.
function batteryEl(percent) {
  const bars = batteryBars(percent);
  const battery = el("span", "battery" + (bars === 1 ? " low" : ""));
  for (let b = 1; b <= 4; b++) battery.append(el("span", b <= bars ? "cell on" : "cell"));
  return battery;
}

// 0 to 100 as 1 to 4 bars: an empty battery still shows one (amber) bar.
function batteryBars(percent) {
  return Math.min(4, Math.max(1, Math.ceil(percent / 25)));
}

// The inputs playing on this screen now, top right beside the clock: one glyph
// per input, a pad with its player number and, where it reports one, its
// battery as 4 bars (amber at one, a bolt while charging). The TV with nothing
// to drive it shows a dim pad and what auto-pair is doing instead (ADR 0038
// amendment). It is part of the header: never an input target, never over a
// card, and the same on every page.
function drawInputs() {
  const box = $("inputs");
  if (!box) return;
  const kids = [];
  for (const i of inputs) {
    const kind = INPUT_KINDS.includes(i.kind) ? i.kind : "pad";
    const item = el("span", "input " + kind);
    const glyph = el("img", "glyph");
    glyph.src = "icons/input-" + kind + ".svg";
    glyph.alt = kind;
    item.append(glyph);
    if (Number.isInteger(i.player)) item.append(el("span", "player", String(i.player)));
    if (Number.isInteger(i.battery)) {
      item.append(batteryEl(i.battery));
      if (i.charging === true) {
        const bolt = el("img", "bolt");
        bolt.src = "icons/input-bolt.svg";
        bolt.alt = "charging";
        item.append(bolt);
      }
    }
    kids.push(item);
  }
  if (!kids.length && controller && shared.tv) {
    const item = el("span", "input pad none");
    const glyph = el("img", "glyph");
    glyph.src = "icons/input-pad.svg";
    glyph.alt = "pad";
    item.append(glyph);
    const words = inputsWords(controller);
    if (words) item.append(el("span", "words", words));
    kids.push(item);
  }
  box.replaceChildren(...kids);
  box.hidden = !kids.length; // an empty slot would still take the header's gap
}

// The household values every home carries (ADR 0029): the page groups its apps
// and draws its clock from them, on whichever screen it runs.
function noteHousehold(home) {
  if (home.settings) {
    const clock = home.settings.clock === "12h" ? "12h" : "24h";
    const changed = clock !== prefs.clock;
    prefs.groupByKind = home.settings.group_by_kind === true;
    prefs.clock = clock;
    // Unknown codes are dropped: the row never shows a language this page does
    // not offer, and an older runner without the field reads as any language.
    const languages = Array.isArray(home.settings.voice_languages)
      ? home.settings.voice_languages.filter((code) => VOICE_LANGUAGES.some(([c]) => c === code))
      : [];
    prefs.voiceLanguages = languages;
    prefs.voiceRemote = home.settings.voice_remote === true;
    // A runner from before ADR 0046 has no field: Automatic (Xbox until a pad
    // says otherwise), which is the old look.
    prefs.buttonLabels = BUTTON_LABELS.includes(home.settings.button_labels)
      ? home.settings.button_labels : "auto";
    // The card shows the household's list, so another home's change reaches it
    // too; otherwise the next toggle there would post a stale list back.
    if (card && card.kind === "languages"
        && JSON.stringify(card.picked) !== JSON.stringify(languages)) {
      card.picked = languages.slice();
      drawLanguages();
    }
    // The Controls card shows the same household pick, so another home's
    // change reaches it too (its legend follows the family in use).
    if (card && card.kind === "controls") {
      const pick = Math.max(0, BUTTON_LABELS.indexOf(prefs.buttonLabels));
      if (card.pick !== pick) {
        card.pick = pick;
        card.sel = pick;
        drawControls();
      }
    }
    if (changed) tick(); // at once, not up to a tick later
  }
  if (home.about) shared.about = home.about; // this install's, on every home
}

// --- Tiles -----------------------------------------------------------------

function render() {
  if (wizard) renderWizard();
  else if (store) renderStore();
  else if (joinPage) renderJoin();
  else if (settingsPage) renderSettings();
  else renderHome();
  drawPage();
  drawWatchers();
  drawInputs();
  keepInView();
}

// Who watches this screen, in the header (home polish): an eye and the count.
// A click or tap opens the Join page on its "Watching your screen" row, where
// Stop sharing is. Never a pad target: a pad gets there through the Join tile,
// so the header stays out of the pad's focus.
function drawWatchers() {
  const slot = $("with");
  if (!slot) return;
  if (!watchers.length || wizard) {
    slot.replaceChildren();
    slot.hidden = true; // as drawInputs: no gap for an empty slot
    slot.className = "";
    slot.onclick = null;
    return;
  }
  const eye = el("img", "glyph");
  eye.src = "icons/header-eye.svg";
  eye.alt = "watching";
  slot.replaceChildren(eye, el("span", "count", String(watchers.length)));
  slot.className = "watched";
  slot.hidden = false;
  slot.onclick = openWatchers;
}

function openWatchers() {
  if (wizard || card || !watchers.length) return; // a card is modal
  closeStore();
  closeSettings();
  openJoin();
  const row = joinGroups().findIndex((g) => g.kind === "watchers");
  if (row < 0) return;
  joinPage.row = row;
  joinPage.col = 0;
  render();
}

// The page we are on, inside the logo's white block: its icon (navy header
// copies, the tile icons are drawn for navy tiles) and name.
function pageView() {
  if (wizard) return { icon: "", title: "Setup" };
  if (store) return { icon: "icons/header-store.svg", title: "Store" };
  if (joinPage) return { icon: "icons/header-join.svg", title: "Join" };
  if (settingsPage) return { icon: "icons/header-settings.svg", title: "Settings" };
  return { icon: "icons/header-home.svg", title: "Home" };
}

// A page change (and each setup step) comes in with a short fade and rise.
// The swap is on an attribute because the render functions reset #apps'
// class on every poll; two names with the same keyframes restart it each time.
// One-shot: nothing moves once the page is in.
let pageEntered = "";
function enterPage() {
  const key = pageView().title + (wizard ? "/" + wizard.page : "");
  if (key === pageEntered) return;
  const first = pageEntered === "";
  pageEntered = key;
  if (first) return;
  for (const id of ["apps", "page"]) {
    const node = $(id);
    if (!node.dataset) continue; // the tests' stub document
    node.dataset.enter = node.dataset.enter === "a" ? "b" : "a";
  }
}

let pageDrawn = "";
function drawPage() {
  enterPage();
  const view = pageView();
  const key = JSON.stringify(view);
  if (key === pageDrawn) return;
  pageDrawn = key;
  const kids = [];
  if (view.icon) {
    const img = el("img");
    img.src = view.icon;
    img.alt = "";
    img.onerror = () => img.remove();
    kids.push(img);
  }
  kids.push(el("span", "", view.title));
  $("page").replaceChildren(...kids);
}

// The page is exactly one screen tall and the grid scrolls inside its own
// box, so the bottom bar never leaves the screen (the Store's two rows
// pushed it off). There is no scroll bar: the focus moves the grid.
// scrollFor gives the grid's new scrollTop for a focused element from `top`
// to `bottom` (the grid's own coordinates) in a box `view` tall that is
// scrolled to `scroll`; it moves only as far as needed.
function scrollFor(top, bottom, scroll, view) {
  if (top < scroll) return Math.max(top, 0);
  if (bottom > scroll + view) return Math.max(bottom - view, 0);
  return scroll;
}

function keepInView() {
  const box = $("apps");
  if (!box.querySelector) return; // the tests' stub document
  const focused = box.querySelector(".focus");
  if (!focused) { box.scrollTop = 0; return; }
  // Room for the focus ring and the 5% zoom of a focused tile.
  const pad = window.innerHeight * 0.03;
  let top = focused.offsetTop - pad;
  if (focused === box.querySelector(".tile, .wrow")) {
    top = 0; // the first card shows everything above it (title, heading)
  } else {
    // A tile on the first line under a Store heading brings the heading along.
    const heads = [...box.querySelectorAll("h2.srow")].filter((h) => h.offsetTop < focused.offsetTop);
    const head = heads[heads.length - 1];
    if (head && focused.offsetTop - (head.offsetTop + head.offsetHeight) < focused.offsetHeight / 2) {
      top = head.offsetTop - pad;
    }
  }
  box.scrollTop = scrollFor(top, focused.offsetTop + focused.offsetHeight + pad,
                            box.scrollTop, box.clientHeight);
}

// --- Tile groups (the household's grouping) ---------------------------------

// A page's tiles as groups of {title, items}. Off: one untitled group, the
// list as it came. On: Watch, then Play, then the tiles without a kind (the
// Store, Join and Settings tiles) untitled at the end; an empty group is left
// out. The switch is the household's (ADR 0029).
function kindGroups(list) {
  if (!prefs.groupByKind) return [{ title: "", items: list }];
  const known = KIND_GROUPS.map(([kind]) => kind);
  const groups = KIND_GROUPS.map(([kind, title]) => ({ title, items: list.filter((a) => a.kind === kind) }));
  groups.push({ title: "", items: list.filter((a) => !known.includes(a.kind)) });
  return groups.filter((g) => g.items.length);
}

// [group, index] of one tile, or null.
function placeOf(groups, item) {
  for (let r = 0; r < groups.length; r += 1) {
    const i = groups[r].items.indexOf(item);
    if (i >= 0) return [r, i];
  }
  return null;
}

// One step on a page of groups, each starting on a new line of COLS tiles.
// Left/Right walk the group in reading order, so the end of a line continues
// on the next one (owner: with a second line, Right from the last tile did
// nothing). Up/Down move a line within a group; Down onto a shorter last line
// lands on its last tile rather than refusing (it did, from every tile with
// nothing right under it). Past a group's first or last line they go to the
// nearest line of the next group, keeping the column where that line is long
// enough. Null: nowhere to go.
function gridStep(groups, row, col, dx, dy) {
  const items = (groups[row] || { items: [] }).items;
  if (dx) {
    const c = col + dx;
    if (c < 0 || c >= items.length) return null;
    return [row, c];
  }
  if (!dy) return null;
  const c = col + dy * COLS;
  if (c >= 0 && c < items.length) return [row, c];
  const lastLine = Math.floor((items.length - 1) / COLS);
  if (dy > 0 && lastLine > Math.floor(col / COLS)) return [row, items.length - 1];
  const r = row + dy;
  if (r < 0 || r >= groups.length) return null;
  const next = groups[r].items;
  const line = dy > 0 ? 0 : Math.floor((next.length - 1) / COLS) * COLS;
  return [r, Math.min(line + (col % COLS), next.length - 1)];
}

// A page's groups as elements. Off: the tiles straight in the page's grid.
// On: each group is a grid of its own under its heading (the untitled last
// one has none), so every group starts on a new line, which navigation
// assumes. Full-width headings inside one shared grid made Servo draw tiles
// on top of each other. tileOf(item, r, i) makes one tile.
function groupKids(groups, tileOf) {
  if (!prefs.groupByKind) {
    return groups.flatMap((group, r) => group.items.map((item, i) => tileOf(item, r, i)));
  }
  return groups.flatMap((group, r) => {
    const grid = el("div", "ggrid");
    grid.append(...group.items.map((item, i) => tileOf(item, r, i)));
    return group.title ? [el("h2", "srow", group.title), grid] : [grid];
  });
}

function renderHome() {
  const key = JSON.stringify([apps, focus, [...stopping], iconRetryKey(), prefs.groupByKind, shared.names]);
  if (key !== drawn) {
    drawn = key;
    $("apps").className = prefs.groupByKind ? "grouped" : "";
    $("apps").replaceChildren(...groupKids(kindGroups(apps), (app) => homeTile(app, apps.indexOf(app))));
    if (apps.length && !apps.some((a) => !a.store && !a.joinPage)) {
      $("apps").append(el("p", "empty", "No apps here yet: add them from the Store."));
    }
  }
  hints();
}

function homeTile(app, i) {
  const tile = el("div", "tile" + (i === focus ? " focus" : "") + (stopping.has(app.id) ? " stopping" : ""));
  if (app.icon) tile.append(appIcon(app.icon));
  if (stopping.has(app.id)) {
    tile.append(el("span", "badge", "Stopping"), el("span", "ring"));
  } else if (app.running) {
    // A frozen app (nobody watching its screen, ADR 0037) is still running: it
    // opens where it was, after a resumed start.
    tile.append(el("span", "badge", app.paused ? "Paused" : "Running"));
  } else if (app.on) {
    // One copy per app (ADR 0027): it runs on another screen, and A offers
    // Join / Close there.
    tile.append(el("span", "badge", "On " + screenName(app.on)));
  } else if (app.badge) {
    tile.append(el("span", "badge", String(app.badge))); // screens to join
  }
  tile.append(el("span", "name", app.title));
  tile.onclick = () => { focus = i; render(); play(app); };
  return tile;
}

// --- Hints -----------------------------------------------------------------

// A key chip: pad button and remote key side by side ("menu" draws the
// three-line glyph both carry).
// While an app starts the pads already go to it (padd follows the front),
// so on a pad only Guide reaches Home; B and Back work from a remote.
// The pad labels follow the family of the pad in use (ADR 0046): Couchdogs
// maps buttons by position, so only the printed letters change. A name that
// starts with "@" is a small line glyph in icons/ (Servo draws SVGs as <img>,
// never inline). The remote's own key comes second and never changes.
// The menu chip names the button as each family prints it, like Settings >
// Controls and the manual (ADR 0046): Xbox draws its menu glyph, PlayStation
// says Options, Nintendo draws plus. Only the remote's "Menu" key is generic,
// and it follows the pad chip.
const KEYS_BY_FAMILY = {
  xbox: { ok: ["A", "OK"], back: ["B", "Back"], menu: ["menu"],
          cancel: ["Guide", "Back"], alt: ["X"] },
  playstation: { ok: ["@ps-cross", "OK"], back: ["@ps-circle", "Back"], menu: ["Options"],
                 cancel: ["PS", "Back"], alt: ["@ps-square"] },
  nintendo: { ok: ["B", "OK"], back: ["A", "Back"], menu: ["@pad-plus"],
              cancel: ["Home", "Back"], alt: ["Y"] },
};
const PAD_FAMILIES = ["xbox", "playstation", "nintendo"];
const BUTTON_LABELS = ["auto", "xbox", "playstation", "nintendo"];
const BUTTON_LABEL_NAMES = { auto: "Automatic", xbox: "Xbox",
                             playstation: "PlayStation", nintendo: "Nintendo" };

// The family whose labels this screen shows: the household's pick, or
// Automatic's lowest-numbered pad in this screen's inputs (no pad: Xbox).
function padFamily() {
  if (prefs.buttonLabels !== "auto" && PAD_FAMILIES.includes(prefs.buttonLabels)) {
    return prefs.buttonLabels;
  }
  const pads = inputs.filter((i) => i && i.kind === "pad" && typeof i.player === "number");
  pads.sort((a, b) => a.player - b.player);
  const family = pads.length ? pads[0].family : "xbox";
  return PAD_FAMILIES.includes(family) ? family : "xbox";
}

function keyChip(name) {
  if (typeof name === "string" && name.startsWith("@")) {
    const img = el("img", "glyph");
    img.src = "icons/" + name.slice(1) + ".svg";
    img.alt = "";
    return img;
  }
  return name === "menu" ? el("span", "menu") : document.createTextNode(name);
}

function hints() {
  const KEYS = KEYS_BY_FAMILY[padFamily()];
  let list = [];
  if (card && card.kind === "menu") list = [["ok", "Select"], ["back", card.back ? "Back" : "Close"]];
  else if (card && card.kind === "start") list = [["cancel", "Cancel"]];
  else if (card && card.kind === "message") list = [["ok", "OK"]];
  else if (card && card.kind === "controls") list = [["ok", "Choose"], ["back", "Close"]];
  else if (card && card.kind === "pair") list = [["ok", "Send"], ["back", "Close"]];
  else if (card && card.kind === "languages") list = [["ok", "Toggle"], ["back", "Close"]];
  else if (card && card.kind === "code") {
    list = [["ok", "Close"], ["alt", "Sign out every browser"], ["back", "Close"]];
  }
  else if (wizard) list = wizardView().hints;
  else if (store) {
    const app = storeCard();
    if (app) list = [["ok", "Details"]];
    if (app && canRemove(app)) list.push(["menu", "Options"]);
    list.push(["back", "Home"]);
  } else if (joinPage) list = [["ok", "Open"], ["back", "Home"]];
  else if (settingsPage) {
    const row = settingsRows()[settingsPage.row];
    list = [["ok", row && row.more ? "Open" : "Change"], ["back", "Home"]];
  }
  else {
    const app = apps[focus];
    if (app && (app.store || app.joinPage || app.settingsPage)) list = [["ok", "Open"]];
    else if (app && !stopping.has(app.id)) list = [["ok", app.running ? "Resume" : "Open"], ["menu", "Options"]];
  }
  const key = JSON.stringify(list);
  const family = padFamily();
  if (key === hinted && family === hintedFamily) return;
  hinted = key;
  hintedFamily = family;
  $("hints").replaceChildren(...list.map(([k, label]) => {
    const chip = el("span", "key");
    KEYS[k].forEach((name, i) => {
      if (i) chip.append(el("span", "or"));
      chip.append(keyChip(name));
    });
    const hint = el("span", "hint");
    hint.append(chip, el("span", "", label));
    // A tap or click on a hint is that key (ADR 0028: touch and mouse users
    // have no pad); "cancel" is Back's job on the start card.
    hint.onclick = () => input(k === "cancel" ? "back" : k);
    return hint;
  }));
}

// --- Cards -----------------------------------------------------------------

function open(next) {
  if (card && card.timer) clearTimeout(card.timer);
  const box = $("card");
  if (!next) {
    card = null;
    // Let the card fade out before its content goes: a node removed in the same
    // frame cannot animate (ADR 0033: cards in and out, nothing else moves).
    $("overlay").className = "closing";
    setTimeout(() => {
      if (card === null) {
        $("overlay").className = "";
        box.replaceChildren();
      }
    }, 160);
    hints();
    return;
  }
  card = next;
  const parts = [];
  if (card.app && card.app.icon) {
    parts.push(appIcon(card.app.icon, "icon" + (card.kind === "start" ? "" : " small")));
  }
  if (card.what) parts.push(el("p", "what", card.what));
  parts.push(el("h2", "", card.title));
  if (card.text) parts.push(el("p", "text", card.text));
  if (card.bt) {
    // "Searching…" while the runner scans; btDraw keeps it current.
    const line = el("p", "meta", "");
    line.id = "btline";
    parts.push(line);
  }
  if (card.meta) parts.push(el("p", "meta", card.meta));
  // What the app can reach, read from the recipe (ADR 0030). Beside the rest,
  // not under it: Plex's and Jellyfin's five lines (two of them about the
  // sandbox) stacked under the about line made a card taller than the TV.
  let side = null;
  if (card.uses && card.uses.length) {
    side = el("div", "uses");
    side.append(el("p", "what", "This app can use"));
    card.uses.forEach((line) => side.append(el("p", "use", line)));
  }
  // The store's own line (no token, not reachable): shown on its cards too.
  if (card.note) parts.push(el("p", "note", card.note));
  if (card.kind === "code") {
    // The code big enough to read from the couch, the QR that signs a browser in
    // without typing, where to type it, and the minute running out.
    const code = el("p", "code", codeText(card.code));
    code.id = "code";
    const qr = el("img", "qr");
    qr.id = "codeqr";
    qr.alt = "";
    qr.hidden = true; // shown once an answer carries the page's address
    const line = el("p", "text", codeLine(card));
    line.id = "codetext";
    const bar = el("div", "bar thin");
    const fill = el("span");
    fill.id = "codebar";
    fill.style.width = codeBarPct(card) + "%";
    bar.append(fill);
    parts.push(code, qr, line, bar);
  }
  if (card.kind === "controls") {
    // The button labels first (ADR 0046): the same four picks the household
    // row used to cycle, as chips like the PIN card's, focused when it opens.
    // A pick redraws the legend below in that family's names straight away.
    parts.push(el("p", "what", "Button labels"));
    const chips = el("div", "kinds");
    card.chips = [];
    BUTTON_LABELS.forEach((code, i) => {
      const chip = el("span", controlsChipClass(i), BUTTON_LABEL_NAMES[code]);
      chip.onclick = () => { card.sel = i; chooseControls(i); };
      card.chips.push(chip);
      chips.append(chip);
    });
    parts.push(chips);
    // One line per gesture: the keys as the bottom bar's chips, then what
    // they do, so it reads as a legend and not as settings.
    const list = el("div", "gestures");
    card.gestureBox = list;
    list.append(...gestureRows(card.gestures));
    parts.push(list);
    if (card.after) parts.push(el("p", "text", card.after));
  }
  if (card.kind === "start") {
    const bar = el("div", "bar");
    bar.append(el("span"));
    parts.push(bar);
  }
  if (card.kind === "pair") {
    const digits = el("div", "digits");
    card.digits.forEach((digit, i) => {
      const box = el("span", "digit" + (card.sel === i ? " sel" : ""), String(digit));
      box.onclick = () => { card.sel = i; drawPair(); };
      digits.append(box);
    });
    parts.push(digits);
    // ADR 0029: what the device is. The five kinds (or the router's name when it
    // has one) as chips, the picked one filled: Right past the last digit reaches
    // the row, Left/Right walk it, Up goes back to the digits.
    parts.push(el("p", "what", "What is it?"));
    const kinds = el("div", "kinds" + (card.sel === card.digits.length ? " focus" : ""));
    card.kinds.forEach((kind, i) => {
      const chip = el("span", "kind" + (i === card.pick ? " on" : ""), kind);
      chip.onclick = () => { card.pick = i; card.sel = card.digits.length; drawPair(); };
      kinds.append(chip);
    });
    parts.push(kinds);
  }
  if (card.kind === "languages") {
    // One chip per language, the picked ones filled; the focused chip rings so
    // the pad's arrows are visible on the TV.
    const chips = el("div", "kinds languages");
    VOICE_LANGUAGES.forEach(([code, name], i) => {
      const chip = el("span", "kind" + (card.picked.includes(code) ? " on" : "")
        + (card.sel === i ? " sel" : ""), name);
      chip.onclick = () => { card.sel = i; toggleLanguage(i); };
      chips.append(chip);
    });
    parts.push(chips);
  }
  if (card.items) {
    const list = el("div", "items");
    list.id = "items";
    parts.push(list);
  }
  box.className = side ? "wide" : "";
  if (side) {
    const main = el("div", "main");
    main.append(...parts);
    box.replaceChildren(main, side);
  } else {
    box.replaceChildren(...parts);
  }
  if (card.items) drawItems();
  // Re-adding the class restarts the fade, also when one card replaces another.
  $("overlay").className = "";
  void $("overlay").offsetWidth;
  $("overlay").className = "open";
  hints();
}
// Also called when an item's label changes while the menu stays open.
// A head (a section's name, like the Bluetooth card's Connected) is a row that
// takes no focus; a row with a glyph draws it before its label, and a battery
// after it as the header's bars.
function itemClass(item, i) {
  if (item.head) return "item head";
  return "item" + (item.glyph ? " glyphed" : "") + (i === card.sel ? " sel" : "");
}
function drawItems() {
  $("items").replaceChildren(...card.items.map((item, i) => {
    if (item.head) return el("div", itemClass(item, i), item.label);
    if (!item.glyph) {
      const row = el("div", itemClass(item, i), item.label);
      if (item.note) row.append(el("small", "", item.note));
      row.onclick = () => { card.sel = i; pick(); };
      return row;
    }
    const row = el("div", itemClass(item, i));
    const glyph = el("img", "glyph");
    glyph.src = item.glyph;
    glyph.alt = "";
    const words = el("span", "words", item.label);
    if (item.note) words.append(el("small", "", item.note));
    row.append(glyph, words);
    if (Number.isInteger(item.battery)) row.append(batteryEl(item.battery));
    row.onclick = () => { card.sel = i; pick(); };
    return row;
  }));
}
// The next row up or down that takes focus, or -1 past either end.
function nextItem(from, step) {
  for (let i = from + step; i >= 0 && i < card.items.length; i += step) {
    if (!card.items[i].head) return i;
  }
  return -1;
}
function close() { open(null); }

function message(title, text, app) {
  open({ kind: "message", app, title, text, items: [{ label: "OK", run: () => {} }], sel: 0 });
}

function pick() {
  const item = card.items[card.sel];
  if (item.keep) return item.run();
  close();
  item.run();
}

function cardInput(action) {
  if (card.kind === "start") {
    if (action === "back") cancelStart();
    return;
  }
  if (card.kind === "pair") return pairInput(action);
  if (card.kind === "code") return codeInput(action);
  if (card.kind === "languages") return languagesInput(action);
  if (card.kind === "controls") return controlsInput(action);
  if (action === "up" || action === "down") {
    const sel = nextItem(card.sel, action === "up" ? -1 : 1);
    if (sel >= 0) {
      card.sel = sel;
      // In place: redrawing the card would replay its opening animation.
      document.querySelectorAll("#card .item").forEach((row, i) => { row.className = itemClass(card.items[i], i); });
    }
  } else if (action === "ok") {
    pick();
  } else if (action === "back" || action === "menu") {
    // A card opened from another card (a Bluetooth device from the list) goes
    // back to it, like its own Close; the others just close.
    const back = card.back;
    close();
    if (back) back();
  }
}

// --- The store page (M7a) ---------------------------------------------------

// The runner's catalogue is sorted Watch then Play, then by title; the page
// groups it like the home, when the household asked for groups (store.row is
// the group; ADR 0029).
function storeRows() {
  return kindGroups((store && store.apps) || []);
}

function storeCard() {
  const row = (storeRows()[store.row] || { items: [] }).items;
  return row[store.col] || null;
}

// The recipe gives bytes; the couch reads "about 6 GB".
function sizeText(bytes) {
  const gb = bytes / 1024 ** 3;
  return "about " + String(Math.round(gb * 10) / 10) + " GB";
}

// The percent is the step within the current stage (0 before the first step).
function progressPct(app) {
  const p = app.progress;
  return p && p.steps ? Math.round(100 * p.step / p.steps) : 0;
}

// The tile's chip, only for what needs a look.
function chipText(app) {
  if (app.state === "installing") return progressPct(app) + "%";
  // An installed app says so in the Running colour; one that is not has nothing.
  const labels = { install: "", installed: "Installed", update: "Update", waiting: "Waiting", failed: "Failed" };
  return app.state in labels ? labels[app.state] : app.state;
}

// The details card's state line. The base stage runs once for every app, so
// "preparing" says more there than a build line would.
function stateText(app) {
  if (app.state === "installing") {
    const p = app.progress;
    if (!p || !p.steps) return "Installing";
    return "Installing " + progressPct(app) + "% (" + (p.stage === "base" ? "preparing" : (p.line || "building")) + ")";
  }
  if (app.state === "failed") return "Failed" + (noteText(app) ? ": " + noteText(app) : "");
  const labels = { install: "Not installed", installed: "Installed", update: "Update ready", waiting: "Waiting" };
  return app.state in labels ? labels[app.state] : app.state;
}

// A failed entry carries the last 30 build log lines; the card shows only the
// last, since the full text is for the log, not the TV.
function noteText(app) {
  if (app.state !== "failed" || !app.error) return "";
  const lines = app.error.split("\n").filter((line) => line.trim());
  return lines.length ? lines[lines.length - 1].trim() : "";
}

function renderStore() {
  const rows = storeRows();
  const key = JSON.stringify([store.apps, store.row, store.col, store.storeError, iconRetryKey(), prefs.groupByKind]);
  if (key !== drawn) {
    drawn = key;
    $("apps").className = "store" + (prefs.groupByKind ? " grouped" : "");
    const kids = groupKids(rows, (app, r, i) => {
      // The home's tile (icon, name) with one chip in the home's badge place;
      // the about line, size and actions are on the card A opens.
      const tile = el("div", "tile " + app.state + (r === store.row && i === store.col ? " focus" : ""));
      if (app.icon) tile.append(appIcon(app.icon));
      const chip = chipText(app);
      if (chip) tile.append(el("span", "badge", chip));
      tile.append(el("span", "name", app.title));
      if (app.state === "installing") {
        const bar = el("span", "progress");
        bar.style.setProperty("--done", progressPct(app) + "%");
        tile.append(bar);
      }
      // A click is the page's own testing path (the TV has no mouse).
      tile.onclick = () => { store.row = r; store.col = i; render(); storePlay(); };
      return tile;
    });
    if (store.apps && !store.apps.length && !store.storeError) {
      kids.push(el("p", "empty", "Nothing in the Store yet."));
    }
    // "Store needs a token", "Store signature check failed", "Store not
    // reachable, showing the last list" or "Store not set up": the runner's
    // own words.
    if (store.storeError) kids.push(el("p", "empty", store.storeError));
    $("apps").replaceChildren(...kids);
  }
  hints();
}

// Keep the focus on the same card when the catalogue changes under it: an
// app that installs moves from Install to Installed, and a card before the
// focused one may appear or leave the row.
function focusStoreApp(id) {
  const rows = storeRows();
  for (let r = 0; r < rows.length; r += 1) {
    const i = rows[r].items.findIndex((a) => a.id === id);
    if (i >= 0) {
      store.row = r;
      store.col = i;
      return true;
    }
  }
  return false;
}

function clampStore() {
  const rows = storeRows();
  if (!rows[store.row] || !rows[store.row].items.length) {
    const filled = rows.findIndex((row) => row.items.length);
    store.row = filled >= 0 ? filled : 0;
    store.col = 0;
  }
  const row = (rows[store.row] || { items: [] }).items;
  store.col = Math.min(store.col, Math.max(row.length - 1, 0));
}

function openStore() {
  if (store) return;
  store = { apps: null, row: 0, col: 0, storeError: "" };
  drawn = "";
  hinted = "";
  render();
  // The home poll keeps running while this page is open (see refresh): a
  // device waiting to pair raises its PIN card here too, and it gives up
  // after 2 minutes, so browsing the store must not hide it.
  refreshSoon();
  storePoll();
}

function closeStore() {
  if (!store) return;
  store = null;
  clearTimeout(storeTimer);
  drawn = "";
  hinted = "";
  render(); // the home from the last poll; refreshSoon brings it up to date
  refreshSoon();
}

// One poll a second while the page is open, none after B: the store's progress
// is the only thing here that moves, and the runner's queue is the authority.
async function storePoll() {
  clearTimeout(storeTimer);
  if (!store || storePolling) return;
  storePolling = true;
  try {
    const data = await api("/api/store");
    if (!store) return;
    const focused = (storeCard() || {}).id;
    store.apps = data.apps || [];
    store.storeError = data.store_error || "";
    // Keep the focus on the same app id, not the same row and column.
    if (!focused || !focusStoreApp(focused)) clampStore();
    render();
  } catch (e) {
    // Shown once, not every second while the runner is away.
    if (store && !(card && card.kind === "message")) fail("Cannot load the Store", e);
  } finally {
    storePolling = false;
    if (store) storeTimer = setTimeout(storePoll, STORE_MS);
  }
}

// A on a store tile opens its card, in the same shape as every other menu:
// icon, name, about line, then size and state, then what the state allows.
// Installing is a deliberate second A, never the click that opened the card.
function storePlay() {
  const app = storeCard();
  if (!app) return;
  const items = [];
  const build = { install: "Install", update: "Update", failed: "Retry" }[app.state];
  if (build) items.push({ label: build, run: () => installApp(app) });
  // Two or more updates: one press queues every one. The runner already runs
  // installs one at a time, so the page posts them in order and stops at the
  // first refusal (which names that app), rather than a card per app.
  const pending = storeUpdates();
  if (app.state === "update" && pending.length > 1) {
    items.push({ label: "Update all (" + pending.length + ")", run: updateAll });
  }
  if (canRemove(app)) items.push({ label: "Uninstall", run: () => askUninstall(app) });
  items.push({ label: "Close", run: () => {} });
  open({
    kind: "menu", app, title: app.title, text: app.about,
    meta: sizeText(app.size) + " · " + stateText(app), items,
    uses: app.uses, note: store && store.storeError,
    // Installed: Close first, so A twice never starts an uninstall.
    sel: build ? 0 : items.length - 1,
  });
}

function installApp(app) {
  api("/api/store/install", { app_id: app.id }).then(() => {
    storePoll(); // the card shows Waiting, then Installing
  }, (e) => fail("Cannot install " + app.title, e, app));
}

// Every app the Store offers an update for, in the catalogue's order.
function storeUpdates() {
  return ((store && store.apps) || []).filter((app) => app.state === "update");
}

// Queue every pending update, one request after another (the runner runs
// installs one at a time anyway). The first refusal stops the queue and names
// that app: the ones already queued still install.
function updateAll() {
  const queue = storeUpdates();
  const next = () => {
    const app = queue.shift();
    if (!app) {
      if (store) storePoll(); // the tiles show Waiting, then Installing
      else refreshSoon();
      return;
    }
    api("/api/store/install", { app_id: app.id }).then(next,
      (e) => fail("Cannot update " + app.title, e, app));
  };
  next();
}

function removeApp(app) {
  api("/api/store/remove", { app_id: app.id }).then(() => {
    if (store) storePoll();
    else refreshSoon(); // the tile leaves the home on the next poll
  }, (e) => fail("Cannot uninstall " + app.title, e, app));
}

// Options on a card whose image is here - installed, or here from another
// source (update), or the old image a failed build left (failed) - asks before
// uninstalling: the image goes, the household's folders and saves stay (the
// runner removes nothing else). An app with no image (install) has nothing to
// remove, and one that is waiting or installing has a build the runner will
// not undercut. The selection starts on Keep, so a stray A after Options keeps
// the app (a reinstall is a long build); Up then A deliberately uninstalls it.
// The home's Options offer the same card for an app that is not running.
const REMOVABLE = ["installed", "update", "failed"];
function canRemove(app) { return REMOVABLE.includes(app.state); }

function askUninstall(app) {
  open({
    kind: "menu", app, title: "Uninstall " + app.title + "?", text: "Its settings and saves stay.",
    items: [{ label: "Uninstall", run: () => removeApp(app) }, { label: "Keep", run: () => {} }],
    sel: 1,
  });
}

function storeOptions() {
  const app = storeCard();
  if (!app || !canRemove(app)) return;
  askUninstall(app);
}

function storeInput(action) {
  if (action === "back") return closeStore();
  const rows = storeRows();
  if (!rows.some((row) => row.items.length)) return;
  if (action === "ok") return storePlay();
  if (action === "menu") return storeOptions();
  const step = { left: [-1, 0], right: [1, 0], up: [0, -1], down: [0, 1] }[action];
  const next = step && gridStep(rows, store.row, store.col, step[0], step[1]);
  if (!next) return;
  [store.row, store.col] = next;
  render();
}

// --- The Join page (ADR 0025) ------------------------------------------------

// "Left N min ago": a device that disconnected keeps its screen running with
// the game in it, and its row says for how long (0 is "just now").
function awayText(minutes) {
  return minutes >= 1 ? "Left " + minutes + " min ago" : "Left just now";
}

// The Store's own look: the TV first, then the devices, each with what runs
// there. It is drawn from the home poll, so a screen that stops or a device
// that leaves is gone from it on the next one.
// The page's two sections (M6c): the screens this home can join, and who
// watches this screen. Each is a grid of its own under its heading, as a
// grouped home is: two full-width headings in one shared grid drew tiles over
// each other on Servo. An empty section is left out; the page closes when both
// are empty.
function joinGroups() {
  const groups = [];
  if (joinList.length) groups.push({ title: "Screens", kind: "screens", items: joinList });
  if (watchers.length) groups.push({ title: "Watching your screen", kind: "watchers", items: watchers });
  return groups;
}

// One tile of either section: a screen's icon (the TV's or a device's), its
// name as text (never markup) and, for a screen to join, what plays there.
function joinTile(j, group, r, i) {
  const tile = el("div", "tile" + (r === joinPage.row && i === joinPage.col ? " focus" : ""));
  const img = el("img");
  img.src = screenIcon(j.screen, j.title);
  img.alt = "";
  img.onerror = () => img.remove(); // the name still shows
  tile.append(img);
  if (group.kind === "screens") {
    tile.append(el("span", "badge", j.front_title || "Home"));
    tile.append(el("span", "name", j.title));
    if (j.away_minutes !== null && j.away_minutes !== undefined) {
      tile.append(el("span", "away", awayText(j.away_minutes)));
    }
  } else {
    tile.append(el("span", "name", j.title));
  }
  // A click is the page's own testing path (the TV has no mouse).
  tile.onclick = () => { joinPage.row = r; joinPage.col = i; render(); joinPlay(); };
  return tile;
}

function renderJoin() {
  const key = JSON.stringify([joinList, watchers, joinPage.row, joinPage.col]);
  if (key !== drawn) {
    drawn = key;
    $("apps").className = "store joinpage";
    const kids = [];
    joinGroups().forEach((group, r) => {
      kids.push(el("h2", "srow", group.title));
      const grid = el("div", "ggrid");
      grid.append(...group.items.map((j, i) => joinTile(j, group, r, i)));
      kids.push(grid);
    });
    $("apps").replaceChildren(...kids);
  }
  hints();
}

function openJoin() {
  if (joinPage) return;
  joinPage = { row: 0, col: 0 };
  drawn = "";
  hinted = "";
  render();
  refreshSoon();
}

function closeJoin() {
  if (!joinPage) return;
  joinPage = null;
  drawn = "";
  hinted = "";
  render(); // the home from the last poll; refreshSoon brings it up to date
  refreshSoon();
}

// The entry the focus is on, and its section, or null.
function joinFocused() {
  const group = joinPage && joinGroups()[joinPage.row];
  return group ? { group, entry: group.items[joinPage.col] } : null;
}

// A on a screen opens its card, in the same shape as the Store's: the screen's
// name, what runs there, then what may be done (joining is the first item, so
// a stray A never joins by accident).
function joinPlay() {
  const focused = joinFocused();
  if (!focused || !focused.entry) return;
  if (focused.group.kind === "watchers") return watcherCard(focused.entry);
  const j = focused.entry;
  let meta = j.front_title ? "Playing " + j.front_title : "On its home";
  if (j.away_minutes !== null && j.away_minutes !== undefined) meta += " · " + awayText(j.away_minutes);
  const items = [{ label: "Join " + j.title, run: () => join(j.screen) }];
  items.push({ label: "Close", run: () => {} });
  open({ kind: "menu", title: j.title, meta, items, sel: 0 });
}

// A on a watcher: stop sharing is the first item, so a stray A after the one
// that opened the card would stop a watch without reading it. `watcher` is
// what the next home poll checks: a watcher that left closes the card.
function watcherCard(w) {
  open({
    kind: "menu", watcher: w.screen, title: w.title,
    text: w.title + " is watching this screen.",
    items: [{ label: "Stop sharing", run: () => unshare(w.screen) },
            { label: "Close", run: () => {} }],
    sel: 0,
  });
}

// The runner switches that watcher back to its own screen (its pads too): this
// page redraws from its answer, so nothing here guesses what happened. The
// card closed on the pick: a card open by the time the answer comes is another
// one (a broken recipe, a pairing) and stays.
let unsharing = false;
function unshare(screen) {
  if (unsharing) return;
  unsharing = true;
  api("/api/unshare", { screen }).then((home) => {
    unsharing = false;
    update(home);
  }, (e) => {
    unsharing = false;
    fail("Cannot stop sharing", e);
  });
}

function joinInput(action) {
  if (action === "back") return closeJoin();
  const groups = joinGroups();
  if (!groups.length) return;
  if (action === "ok") return joinPlay();
  const step = { left: [-1, 0], right: [1, 0], up: [0, -1], down: [0, 1] }[action];
  if (!step) return;
  const next = gridStep(groups, joinPage.row, joinPage.col, ...step);
  if (next) {
    [joinPage.row, joinPage.col] = next;
    render();
  }
}

// --- The Settings page (ADR 0029) --------------------------------------------

// Every home's options live here, not in an app's Options menu: the last tile on
// every home opens this page, rows in labelled sections in the wizard's own
// shape. Every home shows its own row ("Others can join this screen"), the
// household's grouping, clock, button labels and sign-in code (a paired device
// is the household's too; the runner toasts a device's change on the TV), the
// paired devices, Controls and About. A household may have no TV, so none of
// these wait for one; a device's home also names the device.
// A language's name from its Whisper code, or the code itself for a runner
// that sends one this page does not offer (the row must still say something).
function languageName(code) {
  const found = VOICE_LANGUAGES.find(([c]) => c === code);
  return found ? found[1] : code;
}

// The row's value: the picked languages by name, or "Any language" for none.
function languageNames(codes) {
  if (!Array.isArray(codes) || !codes.length) return "Any language";
  return codes.map(languageName).join(", ");
}

// The page's sections in the owner's order, split into two columns so the whole
// page fits without scrolling (a new row would otherwise run it off the TV):
// Connect and This screen on the left, Household and Help on the right. A
// section with no rows (a device has no Bluetooth, an old runner no household)
// draws no heading.
const SETTINGS_SECTIONS = [
  { title: "Connect", col: 0, keys: ["devices", "bluetooth", "code"] },
  { title: "This screen", col: 0, keys: ["name", "picture", "join"] },
  { title: "Household", col: 1, keys: ["clock", "group", "controls", "voice"] },
  { title: "Help", col: 1, keys: ["about"] },
];

function settingsSectionOf(key) {
  return SETTINGS_SECTIONS.find((section) => section.keys.includes(key)) || null;
}

function settingsRows() {
  const onOff = (on) => (on ? "On" : "Off");
  const buckets = { connect: [], screen: [], household: [], help: [] };
  if (!shared.tv && shared.name) buckets.screen.push({ key: "name", label: "This device", value: shared.name });
  // In the owner's order: connecting things, then this screen, then the
  // household's preferences, then help. A runner from before ADR 0029 has no
  // household rows, so none of those.
  if (shared.household) {
    const paired = pairedDevices === null ? "" : pairedDevices.length + " paired";
    buckets.connect.push({ key: "devices", label: "Devices", value: paired, more: true });
  }
  // The host's Bluetooth (ADR 0038): only on the TV's home, the one screen
  // with the adapter beside it; a device screen has no Bluetooth of its own.
  if (shared.tv) buckets.connect.push({ key: "bluetooth", label: "Bluetooth", value: "", more: true });
  if (shared.household) buckets.connect.push({ key: "code", label: "Sign-in code", value: "", more: true });
  // The TV's own (ADR 0034): a device's size is its client's. Only once the
  // TV's screen has said what it runs and what the TV shows.
  if (shared.picture && (shared.picture.size || shared.picture.sizes.length)) {
    buckets.screen.push({ key: "picture", label: "Resolution", value: sizeName(shared.picture.size) });
  }
  if (typeof shared.joinable === "boolean") {
    buckets.screen.push({ key: "join", label: "Others can join this screen", value: onOff(shared.joinable) });
  }
  if (shared.household) {
    buckets.household.push({ key: "clock", label: "Clock", value: prefs.clock === "12h" ? "12-hour" : "24-hour" });
    buckets.household.push({ key: "group", label: "Group apps by kind", value: onOff(prefs.groupByKind) });
  }
  // Every home, whether or not it has a household: the gestures and the
  // button labels are the same on every screen (ADR 0033, 0046). Controls
  // takes the slot Button labels had, since it is where the choice lives now.
  buckets.household.push({ key: "controls", label: "Controls",
                           value: BUTTON_LABEL_NAMES[padFamily()], more: true });
  if (shared.household) {
    // Only once the household has a remote with a mic (the voice service told
    // the runner): without one the row would explain a feature nobody can use.
    // A pick made before stays visible, so it can still be changed.
    if (prefs.voiceRemote || prefs.voiceLanguages.length) {
      buckets.household.push({ key: "voice", label: "Voice search", value: languageNames(prefs.voiceLanguages),
                               more: true });
    }
  }
  // Help only explains now: About names the build and nothing else is left.
  buckets.help.push({ key: "about", label: "About",
                      value: shared.household ? (shared.about || {}).version || "" : "",
                      more: true });
  return [...buckets.connect, ...buckets.screen, ...buckets.household, ...buckets.help];
}

// The page's rows grouped as sections in each column, top to bottom, with each
// row's index in settingsRows(). Up and Down walk this order (headings are not
// rows), and Left and Right use it to find the other column's nearest row.
function settingsColumns() {
  const cols = [[], []];
  let section = null;
  settingsRows().forEach((row, i) => {
    const def = settingsSectionOf(row.key);
    if (!def) return;
    if (!section || section.title !== def.title || section.col !== def.col) {
      section = { title: def.title, col: def.col, rows: [] };
      cols[def.col].push(section);
    }
    section.rows.push(i);
  });
  return cols;
}

// How far down the page each row sits, in row-heights: a heading takes two and
// each row one. Both columns start at the same top, so this is what "nearest in
// height" means for Left and Right, whatever rows each column has.
const SETTINGS_HEAD = 2;
function settingsHeights(cols) {
  const heights = [];
  cols.forEach((sections) => {
    let y = 0;
    sections.forEach((section) => {
      y += SETTINGS_HEAD;
      section.rows.forEach((i) => { heights[i] = y; y += 1; });
    });
  });
  return heights;
}

function renderSettings() {
  const rows = settingsRows();
  const cols = settingsColumns();
  const key = JSON.stringify([rows, settingsPage.row]);
  if (key !== drawn) {
    drawn = key;
    $("apps").className = "settings";
    const boxes = [el("div", "scol"), el("div", "scol")];
    const filled = [false, false];
    cols.forEach((sections, c) => {
      sections.forEach((section) => {
        const box = el("section", "ssect");
        box.append(el("h2", "srow", section.title));
        const list = el("div", "srows");
        section.rows.forEach((i) => {
          const row = rows[i];
          const line = el("div", "wrow" + (i === settingsPage.row ? " focus" : ""));
          line.append(el("span", "wname", row.label));
          if (row.value) line.append(el("span", "wabout", row.value));
          // A row that opens a card shows a chevron; one that changes a value
          // shows only the value.
          if (row.more) line.append(el("span", "wmore"));
          // A click is the page's own testing path (the TV has no mouse).
          line.onclick = () => { settingsPage.row = i; render(); settingsPlay(); };
          list.append(line);
        });
        box.append(list);
        boxes[c].append(box);
        filled[c] = true;
      });
    });
    const shown = boxes.filter((box, c) => filled[c]);
    if (shown.length === 1) shown[0].className = "scol wide";
    $("apps").replaceChildren(...shown);
  }
  hints();
}

function openSettings() {
  if (settingsPage) return;
  settingsPage = { row: 0 };
  drawn = "";
  hinted = "";
  render();
  refreshSoon(); // the home poll keeps the rows true (joining, the household)
  loadDevices();
}

function closeSettings() {
  if (!settingsPage) return;
  settingsPage = null;
  drawn = "";
  hinted = "";
  render(); // the home from the last poll; refreshSoon brings it up to date
  refreshSoon();
}

function settingsInput(action) {
  if (action === "back") return closeSettings();
  const rows = settingsRows();
  if (!rows.length) return;
  if (action === "ok") return settingsPlay();
  const cols = settingsColumns();
  const heights = settingsHeights(cols);
  const col = cols.findIndex((sections) => sections.some((s) => s.rows.includes(settingsPage.row)));
  if (col < 0) return;
  if (action === "up" || action === "down") {
    // Within this column only, across its sections: never a heading, never the
    // other column, and no wrap.
    const list = cols[col].flatMap((s) => s.rows);
    const next = list[list.indexOf(settingsPage.row) + (action === "up" ? -1 : 1)];
    if (next === undefined) return;
    settingsPage.row = next;
    return render();
  }
  if (action !== "left" && action !== "right") return;
  // The other column's row nearest the same height; nothing when that column
  // has no rows or there is no column that way.
  const other = cols[col + (action === "right" ? 1 : -1)];
  if (!other) return;
  const targets = other.flatMap((s) => s.rows);
  if (!targets.length) return;
  const y = heights[settingsPage.row];
  let best = targets[0];
  targets.forEach((i) => {
    if (Math.abs(heights[i] - y) < Math.abs(heights[best] - y)) best = i;
  });
  settingsPage.row = best;
  render();
}

function settingsPlay() {
  const row = settingsRows()[settingsPage.row];
  if (!row) return;
  // The card opens from the answer, never from a list this page may not have
  // yet (a press right after opening Settings showed "Loading..." for ever).
  if (row.key === "devices") return loadDevices(true);
  if (row.key === "join") return setJoinable(!shared.joinable);
  if (row.key === "controls") return openControls();
  if (row.key === "about") return openAbout();
  if (row.key === "bluetooth") return openBluetooth();
  if (row.key === "code") return openCode();
  if (row.key === "group") return setHousehold({ group_by_kind: !prefs.groupByKind }, "Cannot change it");
  if (row.key === "clock") return setHousehold({ clock: prefs.clock === "12h" ? "24h" : "12h" }, "Cannot change it");
  if (row.key === "voice") return openVoiceLanguages();
  if (row.key === "picture") return askPictureSize();
  if (row.key === "name") return message(shared.name, "Rename it in Devices, just below.");
}

// "Others can join this screen" (ADR 0027): off ends the joins there (the runner).
function setJoinable(next) {
  api("/api/settings", { joinable: next }).then(() => {
    shared.joinable = next;
    if (settingsPage) render();
  }, (e) => fail("Cannot change it", e));
}

// The household's own values: the runner answers this screen's home, which
// carries them back, so the page and the runner never disagree.
function setHousehold(body, what) {
  api("/api/settings", body).then(update, (e) => fail(what, e));
}

// Settings > Voice search (remote voice typing): the codes the voice service
// listens for, a chip each, none picked meaning any language. A pick posts the
// whole list like the clock does and the row reads the names back.
function openVoiceLanguages() {
  const picked = (prefs.voiceLanguages || []).filter((code) =>
    VOICE_LANGUAGES.some(([c]) => c === code));
  open({
    kind: "languages", title: "Voice search",
    text: "Press the mic on your remote and say what to look for; the words are typed "
      + "into the search box. If a search comes out in the wrong language, pick the "
      + "languages you speak.",
    picked, sel: 0,
  });
}

function drawLanguages() {
  document.querySelectorAll("#card .kind").forEach((chip, i) => {
    const code = VOICE_LANGUAGES[i] ? VOICE_LANGUAGES[i][0] : null;
    chip.className = "kind" + (card.picked.includes(code) ? " on" : "")
      + (card.sel === i ? " sel" : "");
  });
}

function toggleLanguage(index) {
  const pair = VOICE_LANGUAGES[index];
  if (!pair) return;
  const code = pair[0];
  // Build from the household's list, not the card's copy: a poll may have
  // changed it while the card was open, and this POST must not undo that.
  const before = (prefs.voiceLanguages || []).slice();
  const chosen = new Set(before);
  if (chosen.has(code)) chosen.delete(code);
  else if (chosen.size < MAX_VOICE_LANGUAGES) chosen.add(code);
  else return toast("Up to 5 languages"); // the runner's own limit, said aloud
  // Keep the list in the card's order, whatever order they were picked in.
  const next = VOICE_LANGUAGES.map(([c]) => c).filter((c) => chosen.has(c));
  card.picked = next;
  prefs.voiceLanguages = next;
  drawLanguages();
  api("/api/settings", { voice_languages: next }).then(update, (e) => {
    if (card && card.kind === "languages") {
      card.picked = before;
      drawLanguages();
    }
    prefs.voiceLanguages = before;
    fail("Cannot change the voice languages", e);
  });
}

function languagesInput(action) {
  if (action === "back" || action === "menu") return close();
  if (action === "ok") return toggleLanguage(card.sel);
  // The chips sit in a grid, so every arrow walks the list: a TV remote that
  // only sends one direction still reaches them all.
  const step = { left: -1, up: -1, right: 1, down: 1 }[action];
  if (!step) return;
  const sel = card.sel + step;
  if (sel < 0 || sel >= VOICE_LANGUAGES.length) return;
  card.sel = sel;
  drawLanguages();
}

// Settings > Resolution (ADR 0034): the sizes the TV's screen said this TV
// shows. A new one restarts the TV's screen, so the card says what happens; the
// selection starts on the size it runs, so a stray A changes nothing.
const SIZE_NAMES = { "1920x1080": "1080p", "2560x1440": "1440p", "3840x2160": "4K" };
function sizeName(size) { return SIZE_NAMES[size] || size || ""; }

function askPictureSize() {
  const picture = shared.picture;
  if (!picture.sizes.length) return message("Resolution", "This TV lists no other resolution.");
  const items = picture.sizes.map((size) => ({
    label: sizeName(size) + (size === picture.size ? " (now)" : ""),
    run: size === picture.size ? () => {}
      : () => setHousehold({ picture_size: size }, "Cannot change the resolution"),
  }));
  const now = picture.sizes.indexOf(picture.size);
  open({
    kind: "menu", title: "Resolution",
    text: "The TV goes dark for a few seconds, and an open app starts again.",
    items, sel: now < 0 ? 0 : now,
  });
}

// WEB_URL is a full URL and .env.example gives it with its port
// (http://couch.lan:8970), so it is shown as it is and the port is appended
// only when it has none: never "…:8970:8970".
function webAddress(web) {
  if (!web.address) return web.port ? "this machine's address, port " + web.port : "";
  if (!web.port || /:\d+(\/|$)/.test(web.address)) return web.address;
  return web.address + ":" + web.port;
}

// The version, the household page's address and the image revision when the
// runner sends one, for About: none on a runner from before ADR 0029, which
// sends no `about`.
function aboutLines() {
  const about = shared.about;
  if (!about) return [];
  const address = webAddress(about.web || {});
  return [about.version ? "Version " + about.version : "Version unknown",
          address && "LAN page: " + address,
          about.revision && "Image revision " + about.revision].filter(Boolean);
}

// --- The paired devices (ADR 0029) -------------------------------------------

// Fetched when the page opens and every time the Devices row is pressed, so a
// device that paired (or was renamed elsewhere) always shows as it is now.
// `reopen` opens the card from this answer; a reload replaces a stale list.
function loadDevices(reopen = false) {
  api("/api/devices").then((answer) => {
    pairedDevices = Array.isArray(answer.devices) ? answer.devices : [];
    if (settingsPage) render();
    // From the answer only where the press that asked for it still matters:
    // B may have left Settings while the request was out.
    if (reopen && settingsPage && !card) openDevices();
  }, (e) => {
    // Inside the card, not stacked over another one: nothing else is open when
    // this is the Devices row that failed.
    if (settingsPage && !card) message("Cannot load the devices", e.message);
  });
}

function openDevices() {
  const items = [];
  if (pairedDevices === null) items.push({ label: "Loading...", run: () => {} });
  else if (!pairedDevices.length) items.push({ label: "No devices have paired yet", run: () => {} });
  // Every paired device is the household's, so a device's own list has itself
  // in it too (owner: "says one is paired, the laptop"): it comes first and
  // says so.
  const own = (device) => Boolean(shared.device) && device.id === shared.device;
  const listed = (pairedDevices || []).slice().sort((a, b) => own(b) - own(a));
  for (const device of listed) {
    items.push({ label: device.name, note: own(device) ? "This device" : "Rename or forget it",
                 run: () => deviceCard(device) });
  }
  items.push({ label: "Close", run: () => {} });
  open({ kind: "menu", title: "Devices", items, sel: 0 });
}

function deviceCard(device) {
  open({
    kind: "menu", title: device.name, text: "Rename it, or forget it. Forgetting means it must pair again.",
    items: [
      { label: "Rename", run: () => renameCard(device) },
      { label: "Forget", run: () => forgetCard(device) },
      { label: "Close", run: () => {} },
    ],
    sel: 0,
  });
}

// The same five kinds as the PIN card: a name read from the couch, not typed
// with a pad.
function renameCard(device) {
  open({
    kind: "menu", title: "What is " + device.name + "?", text: "Pick what it is.",
    items: [...DEVICE_KINDS.map((kind) => ({ label: kind, run: () => renameDevice(device, kind) })),
            { label: "Close", run: () => {} }],
    sel: 0,
  });
}

// Forget asks first, and starts on Keep: a device that has to pair again is a
// person walking to the TV with their phone.
function forgetCard(device) {
  open({
    kind: "menu", title: "Forget " + device.name + "?", text: "It must pair again.",
    items: [{ label: "Forget", run: () => forgetDevice(device) }, { label: "Keep", run: () => {} }],
    sel: 1,
  });
}

function renameDevice(device, name) {
  api("/api/devices/rename", { id: device.id, name }).then(() => loadDevices(true),
    (e) => fail("Cannot rename " + device.name, e));
}

function forgetDevice(device) {
  api("/api/devices/forget", { id: device.id }).then(() => loadDevices(true),
    (e) => fail("Cannot forget " + device.name, e));
}

// --- Bluetooth (ADR 0038) ------------------------------------------------------

// The card, on the TV's home only, lists what is connected, what is paired but
// asleep, and the pads, remotes and keyboards in pairing mode nearby: each as
// its glyph, its name and (when BlueZ has one) its battery. It asks the runner
// to look while it is open (a scan lasts a minute, so it asks again every
// 30 s) and reads the list every 2 s, keeping the selection on the same device
// as rows come and go. A on a nearby device pairs it; A on a paired one opens
// Disconnect / Forget / Close.
const BT_POLL_MS = 2000;
const BT_SCAN_MS = 30000;
const BT_KINDS = { pad: "Controller", remote: "Remote", keyboard: "Keyboard", mouse: "Mouse",
                   tablet: "Tablet", input: "Input device" };
// The header's input glyphs; a tablet points like a mouse, anything else reads
// as a controller.
const BT_GLYPHS = { pad: "pad", remote: "remote", keyboard: "keyboard", mouse: "mouse", tablet: "mouse" };

function openBluetooth() {
  api("/api/bluetooth", { op: "scan" }).then((answer) => {
    if (!settingsPage || card) return; // B left while the request was out
    open({ kind: "menu", bt: { scanned: Date.now() }, title: "Bluetooth",
           text: "Hold your controller's pair button until its light blinks.",
           items: [], sel: 0 });
    btDraw(answer);
  }, (e) => { if (settingsPage && !card) message("Cannot reach Bluetooth", e.message); });
}

function btNote(device) {
  if (device.state === "pairing") return "Pairing…";
  if (!device.paired && device.state) return "Could not pair: " + device.state + ". A to try again";
  return BT_KINDS[device.kind] || "Device";
}

// A device's word on the card: its name, or the kind when BlueZ has none (an
// address is never shown as text, ADR 0038).
function btName(device) {
  return device.name || BT_KINDS[device.kind] || "Device";
}

function btRow(device) {
  return {
    label: btName(device), note: btNote(device), address: device.address,
    glyph: "icons/input-" + (BT_GLYPHS[device.kind] || "pad") + ".svg",
    battery: Number.isInteger(device.battery) ? device.battery : null,
    keep: !device.paired,
    run: device.paired ? () => btDeviceCard(device)
      : () => api("/api/bluetooth", { op: "pair", address: device.address })
        .then(btDraw, (e) => fail("Cannot pair " + btName(device), e)),
  };
}

function btDraw(answer) {
  if (!card || !card.bt) return;
  const was = (card.items[card.sel] || {}).address;
  const items = [];
  if (!answer.available) {
    items.push({ label: answer.problem || "No Bluetooth on this machine", run: () => {} });
  } else {
    const devices = answer.devices || [];
    const sections = [["Connected", devices.filter((d) => d.paired && d.connected)],
                      ["Paired", devices.filter((d) => d.paired && !d.connected)],
                      ["Nearby", devices.filter((d) => !d.paired)]];
    for (const [head, list] of sections) {
      if (!list.length) continue;
      items.push({ label: head, head: true });
      for (const device of list) items.push(btRow(device));
    }
    if (!devices.length) items.push({ label: "Looking for devices…", run: () => {}, keep: true });
  }
  items.push({ label: "Close", run: () => {} });
  card.items = items;
  const again = items.findIndex((item) => was && item.address === was);
  if (again >= 0) card.sel = again;
  else {
    card.sel = Math.min(card.sel, items.length - 1);
    if (items[card.sel].head) card.sel = nextItem(card.sel, 1);
  }
  const line = $("btline");
  if (line) line.textContent = answer.available && answer.scanning ? "Searching…" : "";
  drawItems();
  clearTimeout(card.timer);
  card.timer = setTimeout(btPoll, BT_POLL_MS);
}

function btPoll() {
  if (!card || !card.bt) return;
  const mine = card;
  const scan = Date.now() - mine.bt.scanned >= BT_SCAN_MS;
  if (scan) mine.bt.scanned = Date.now();
  api("/api/bluetooth", scan ? { op: "scan" } : undefined).then(
    (answer) => { if (card === mine) btDraw(answer); },
    () => { if (card === mine) mine.timer = setTimeout(btPoll, BT_POLL_MS); });
}

// A paired device: Disconnect (only while connected; the pairing stays and it
// comes back from its own button), Forget (asks first), Close (back to the list).
function btDeviceCard(device) {
  const items = [];
  if (device.connected) {
    items.push({ label: "Disconnect", run: () => api("/api/bluetooth", { op: "disconnect", address: device.address })
      .then(() => openBluetooth(), (e) => {
        // The card can be stale: the device already left, or was forgotten.
        // The list then says the truth; only a real failure gets a card.
        if (/not connected|no such device/.test(e.message || "")) openBluetooth();
        else fail("Cannot disconnect " + btName(device), e);
      }) });
  }
  items.push({ label: "Forget", run: () => btForgetCard(device) });
  items.push({ label: "Close", run: () => openBluetooth() });
  open({ kind: "menu", title: btName(device), text: BT_KINDS[device.kind] || "Device", items, sel: 0,
         back: openBluetooth });
}

// Forget asks first, with Keep first and focused.
function btForgetCard(device) {
  open({
    kind: "menu", title: "Forget " + btName(device) + "?",
    text: "It must pair again, from its own pairing button.",
    items: [{ label: "Keep", run: () => openBluetooth() },
            { label: "Forget", run: () => api("/api/bluetooth", { op: "forget", address: device.address })
                .then(() => openBluetooth(), (e) => fail("Cannot forget " + btName(device), e)) }],
    sel: 0, back: openBluetooth,
  });
}

// --- First run: the wizard (M7c) ---------------------------------------------

// The page's content as data, so what each page says is one thing to read (and
// to test): title, text, rows (a toggle list), a note, and the hints.
function wizardView() {
  const page = wizard.page;
  const view = { page, title: "", text: "", rows: [], note: "",
                 hints: [["ok", "Next"]] };
  if (page === "controller") {
    // The same words as the home's panel (ADR 0038 amendment); it moves on by
    // itself when a controller arrives, and OK skips it for a joiner's pad.
    const words = controllerWords(controller || { state: "looking" });
    view.title = words.title;
    view.text = words.text;
    view.hints = [["ok", "Skip"]];
  } else if (page === "welcome") {
    view.title = "Welcome to Couchdogs";
    // The first home may be a device's (a household with no TV).
    view.text = "Pick what Couchdogs is for.";
  } else if (page === "watch" || page === "play") {
    const cards = wizard[page];
    view.title = page === "watch" ? "Watch" : "Play";
    view.text = page === "watch" ? "What will you watch here?" : "What will you play here?";
    view.rows = cards.map((c) => ({ id: c.id, label: c.title, about: c.about, size: sizeText(c.size),
                                    on: wizard.picks.has(c.id) }));
    view.rows.push({ label: "Next", next: true });
    if (!cards.length) view.text = wizard.storeError || "Nothing to pick here yet.";
    if (page === "play") view.note = wizard.storeError || GAMES_NOTE;
    const row = view.rows[wizard.row];
    view.hints = [["ok", row && row.next ? "Next" : row && row.on ? "Remove" : "Pick"], ["back", "Back"]];
  } else if (page === "phone") {
    // ADR 0031: the page's address and where the code is. Nothing to write
    // down and nothing to remember; the code is on every home's Settings.
    view.title = "Phone or laptop";
    view.text = "Open " + (wizard.webUrl || "the Couchdogs page")
      + " on a phone or laptop on this network, then type the sign-in code from Settings on any Couchdogs screen.";
    view.hints = [["ok", "Next"], ["back", "Back"]];
  } else {
    const picked = wizardPicks();
    view.title = "Ready to install";
    view.text = picked.length ? "Installing: " + picked.map((c) => c.title).join(", ")
      : "Nothing picked. The Store has everything later.";
    view.hints = [["ok", wizard.busy ? "Starting..." : "Start"], ["back", "Back"]];
  }
  return view;
}

function wizardPicks() {
  return wizard.watch.concat(wizard.play).filter((c) => wizard.picks.has(c.id));
}

function renderWizard() {
  const view = wizardView();
  const key = JSON.stringify([view, wizard.row]);
  if (key !== drawn) {
    drawn = key;
    $("apps").className = "wizard";
    const kids = [el("h2", "wtitle", view.title), el("p", "wtext", view.text)];
    view.rows.forEach((row, i) => {
      const line = el("div", "wrow" + (i === wizard.row ? " focus" : "") + (row.on ? " on" : ""));
      if (row.next) {
        line.append(el("span", "wname", row.label));
      } else {
        line.append(el("span", "wbox", row.on ? "X" : ""), el("span", "wname", row.label),
                    el("span", "wabout", row.about + " (" + row.size + ")"));
      }
      line.onclick = () => { wizard.row = i; wizardInput("ok"); };
      kids.push(line);
    });
    if (view.note) kids.push(el("p", "wnote", view.note));
    $("apps").replaceChildren(...kids);
  }
  hints();
}

// A poll of /api/household decides. It runs until the runner has said "no
// wizard" once; a refusal or a network error is not a decision.
//
// An open wizard keeps asking too: it may have opened before the runner had a
// verified store list (no token yet, the first fetch still running), which
// looks like a box with no apps. When the list comes, the wizard takes its
// cards and line; when it shows apps are here after all, the wizard closes.
async function checkWizard() {
  if (wizardDecided || wizardChecking || store || (wizard && wizard.busy)) return;
  wizardChecking = true;
  try {
    const data = await api("/api/household");
    if (data.wizard !== true) {
      if (wizard && !wizard.busy) return wizardDone(false);
      wizardDecided = true;
      return;
    }
    if (store) return;
    if (wizard) return wizardTakeLists(data);
    controllerSkipped = false;
    const startController = Boolean(shared.tv && controller);
    wizard = {
      // The TV starts on the controller page while it has none (ADR 0038).
      page: startController ? "controller" : "welcome",
      row: 0, picks: new Set(), busy: false, controllerSeen: startController,
      watch: data.watch || [], play: data.play || [],
      webUrl: data.web_url || "",
      // With an empty store the wizard says why (no token, unreachable).
      storeError: data.store_error || "",
    };
    drawn = "";
    hinted = "";
    render();
  } catch (e) {
    // Keep the normal home.
  } finally {
    wizardChecking = false;
  }
}

// A later household poll's cards and store line, when they changed: picks of
// apps no longer offered are dropped, and the page redraws.
function wizardTakeLists(data) {
  const watch = data.watch || [];
  const play = data.play || [];
  const storeError = data.store_error || "";
  if (JSON.stringify([watch, play, storeError]) ===
      JSON.stringify([wizard.watch, wizard.play, wizard.storeError])) return;
  wizard.watch = watch;
  wizard.play = play;
  wizard.storeError = storeError;
  const offered = new Set([...watch, ...play].map((a) => a.id));
  for (const id of [...wizard.picks]) if (!offered.has(id)) wizard.picks.delete(id);
  wizard.row = 0;
  drawn = "";
  hinted = "";
  render();
}

function wizardGo(page) {
  if (wizardPages().indexOf(page) < 0) return;
  wizard.page = page;
  wizard.row = 0;
  drawn = "";
  hinted = "";
  render();
}

// The page `by` steps from the current one, or nothing at the ends. By name:
// the list differs per screen and loses the controller page once one arrives.
function wizardStep(by) {
  const pages = wizardPages();
  const name = pages[pages.indexOf(wizard.page) + by];
  if (name) wizardGo(name);
}

function wizardInput(action) {
  const page = wizard.page;
  if (wizard.busy) return;
  if (action === "back") {
    if (wizard.page !== wizardPages()[0]) wizardStep(-1);
    return;
  }
  if (page === "controller") {
    if (action === "ok") {
      controllerSkipped = true; // a joiner's pad: move on
      wizardGo("welcome");
    }
  } else if (page === "welcome") {
    if (action === "ok") wizardStep(1);
  } else if (page === "watch" || page === "play") {
    const cards = wizard[page];
    if (action === "up" || action === "down") {
      const row = wizard.row + (action === "up" ? -1 : 1);
      if (row >= 0 && row <= cards.length) { wizard.row = row; render(); }
    } else if (action === "ok") {
      if (wizard.row >= cards.length) return wizardStep(1);
      const id = cards[wizard.row].id;
      if (!wizard.picks.delete(id)) wizard.picks.add(id);
      render();
    }
  } else if (page === "phone") {
    if (action === "ok") wizardGo("install");
  } else if (action === "ok") {
    wizardStart();
  }
}

// Zero picks is allowed: it finishes the wizard and goes home. 409 means the
// runner already finished it (another screen did), which is also done.
function wizardStart() {
  wizard.busy = true;
  render();
  const apps = wizardPicks().map((c) => c.id);
  const picked = apps.length;
  api("/api/household/wizard", { apps })
    .then(() => wizardDone(picked), (e) => {
      if (wizard) { wizard.busy = false; render(); }
      if (/already done/.test(e.message)) return wizardDone(false);
      fail("Cannot finish", e);
    });
}

// With picks the Store opens, where the installs show their progress.
function wizardDone(installing) {
  wizard = null;
  wizardDecided = true;
  drawn = "";
  hinted = "";
  if (installing) return openStore();
  render();
  refreshSoon();
}

// Settings > Controls (ADR 0033, 0046): the button labels at the top, the
// gestures as a legend below, for the person who never had them told. The
// choice posts button_labels like the household row used to, and the legend is
// redrawn at once in the family picked. Every home gets the same list and it
// names no device kinds: a pad is a pad, on the TV too. Leaving a joined screen
// is what Home does there, so it sits on the Home row, not in a note under the
// legend. Esc is a keyboard's. About is its own row and card.
const GESTURES_BY_FAMILY = {
  xbox: { home: ["Guide"], select: ["View"], okback: ["A", "B"], start: ["Menu"], word: "Guide" },
  playstation: { home: ["PS"], select: ["Create"], okback: ["@ps-cross", "@ps-circle"],
                 start: ["Options"], word: "PS" },
  nintendo: { home: ["Home"], select: ["@pad-minus"], okback: ["B", "A"],
              start: ["@pad-plus"], word: "Home" },
};
function gesturesNow() {
  const g = GESTURES_BY_FAMILY[padFamily()];
  return [
    [g.home, "Hold for Home, or to leave a screen you joined"],
    [g.select, "Hold alone 1 s, the same as " + g.word],
    [["Esc"], "Hold alone 1 s on a keyboard, the same as " + g.word],
    [g.okback, "Open, back"],
    [g.start, "Options"],
  ];
}
function gestureRows(gestures) {
  const rows = [];
  gestures.forEach(([keys, words]) => {
    const chips = el("span", "gkeys");
    keys.forEach((name) => {
      const chip = el("span", "key");
      chip.append(keyChip(name));
      chips.append(chip);
    });
    rows.push(chips, el("span", "gwords", words));
  });
  return rows;
}
// The chips' look: the chosen family filled, the focused one ringed.
function controlsChipClass(i) {
  return "kind" + (i === card.pick ? " on" : "") + (i === card.sel ? " sel" : "");
}
function drawControls() {
  if (!card || card.kind !== "controls") return;
  card.gestures = gesturesNow();
  if (card.chips) card.chips.forEach((chip, i) => { chip.className = controlsChipClass(i); });
  if (card.gestureBox) card.gestureBox.replaceChildren(...gestureRows(card.gestures));
}
// A pick changes the household's button_labels and the legend in the same
// breath; a refusal puts both back and says so.
function chooseControls(index) {
  const code = BUTTON_LABELS[index];
  if (!code) return;
  const before = prefs.buttonLabels;
  card.pick = index;
  prefs.buttonLabels = code;
  drawControls();
  api("/api/settings", { button_labels: code }).then(update, (e) => {
    if (card && card.kind === "controls") {
      card.pick = Math.max(0, BUTTON_LABELS.indexOf(before));
      prefs.buttonLabels = before;
      drawControls();
    }
    fail("Cannot change the button labels", e);
  });
}
function controlsInput(action) {
  if (action === "back" || action === "menu") return close();
  if (action === "ok") return chooseControls(card.sel);
  // The chips sit in a row, but every arrow walks it: a TV remote that only
  // sends one direction still reaches them all.
  const step = { left: -1, up: -1, right: 1, down: 1 }[action];
  if (!step) return;
  const sel = card.sel + step;
  if (sel < 0 || sel >= BUTTON_LABELS.length) return;
  card.sel = sel;
  drawControls();
}
function openControls() {
  const pick = Math.max(0, BUTTON_LABELS.indexOf(prefs.buttonLabels));
  open({ kind: "controls", title: "Controls", gestures: gesturesNow(),
         pick, sel: pick });
}

// Settings > About: the version this install runs, the LAN page's address and
// the image revision when the runner knows it. A plain OK card, like errors.
function openAbout() {
  open({ kind: "message", title: "About", text: aboutLines().join("\n"),
         items: [{ label: "OK", run: () => {} }], sel: 0 });
}

// --- Settings > Sign-in code (ADR 0031) --------------------------------------

// The code is six digits made from a key in the household file and the minute:
// nothing to remember, and a new one every minute. A code only works while a
// screen shows one, so the card asks again every few seconds while it is up
// (that is what keeps the window open) and draws the minute running out.
const CODE_MS = 5000;
const CODE_MINUTE = 60; // s a code lives
const SIGNED_OUT_MS = 4000; // how long "Every browser must sign in again." stays
let codeToken = 0;

function openCode() {
  open({ kind: "code", title: "Sign-in code", code: null, expiresIn: CODE_MINUTE,
         address: "", signedOut: false,
         // The last sign-in the card has seen: null until its first answer, so
         // a sign-in from before it opened is not news (ADR 0031).
         lastLogin: null,
         // The URL the QR was drawn for: it is redrawn only when the code or the
         // address changes, not on every poll.
         qrUrl: "" });
  codeFetch();
}

// Read from the couch: "123 456", the way a person says it out loud.
function codeText(code) {
  return code ? code.slice(0, 3) + " " + code.slice(3) : "Loading the code...";
}

function codeLine(state) {
  if (state.signedOut) return "Every browser must sign in again.";
  return state.address
    ? "Scan it, or type it on " + codeAddress(state) + "."
    : "Type it on the Couchdogs page on this network.";
}

// Where the page answers: WEB_URL as the runner sends it, with the household
// page's port when it has none (webAddress, which About shows too; the router
// may not be able to reach it, so the port comes from the home poll).
function codeAddress(state) {
  if (!state.address) return "";
  return webAddress({ address: state.address, port: ((shared.about || {}).web || {}).port });
}

// The page's address with the code in the fragment (never the query, which
// would reach the web service's logs): a browser that opens it signs in at once.
function codeUrl(state) {
  const address = codeAddress(state);
  if (!address || !state.code) return "";
  return address.replace(/\/+$/, "") + "/#code=" + state.code;
}

// A QR code of `text` as an SVG data URL, dark on white, four modules of quiet
// zone on every side (the standard's minimum) and no bigger than it has to be:
// shell.css sizes it. null when there is no library (the card then shows the
// digits alone).
function qrImage(text) {
  if (!text || typeof qrcodegen === "undefined") return null;
  const qr = qrcodegen.QrCode.encodeText(text, qrcodegen.QrCode.Ecc.MEDIUM);
  const border = 4;
  const size = qr.size + border * 2;
  let path = "";
  for (let y = 0; y < qr.size; y += 1) {
    for (let x = 0; x < qr.size; x += 1) {
      if (qr.getModule(x, y)) path += "M" + (x + border) + " " + (y + border) + "h1v1h-1z";
    }
  }
  const svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' + size + " " + size +
    '" shape-rendering="crispEdges"><rect width="' + size + '" height="' + size +
    '" fill="#fff"/><path d="' + path + '" fill="#000"/></svg>';
  return "data:image/svg+xml," + encodeURIComponent(svg);
}

function codeBarPct(state) {
  const left = typeof state.expiresIn === "number" ? state.expiresIn : CODE_MINUTE;
  return Math.max(0, Math.min(100, (100 * left) / CODE_MINUTE));
}

// In place, like the PIN card's digits: redrawing the card would replay its
// opening animation every five seconds.
function drawCode() {
  const code = $("code");
  if (code) code.textContent = codeText(card.code);
  const qr = $("codeqr");
  const url = codeUrl(card);
  if (qr && url !== card.qrUrl) {
    card.qrUrl = url;
    // No library (or nothing to draw) leaves the digits alone, never a broken
    // image: an <img> with src "null" draws its broken-image box.
    const image = url ? qrImage(url) : null;
    if (image) qr.src = image;
    qr.hidden = !image;
  }
  const line = $("codetext");
  if (line) line.textContent = codeLine(card);
  const bar = $("codebar");
  if (bar) bar.style.width = codeBarPct(card) + "%";
}

function codeFetch() {
  const token = (codeToken += 1);
  // What this card last saw of the last sign-in: the runner keeps a window shut
  // for a poll that lands after one, and a null here opens a new one.
  api("/api/household/code", { last_login: card.lastLogin }).then((answer) => {
    if (!card || card.kind !== "code" || token !== codeToken) return;
    const login = typeof answer.last_login === "number" ? answer.last_login : 0;
    // A newer sign-in than the one the card opened with means a browser used
    // its code, so the code is spent: the card closes and says so instead of
    // showing digits nothing accepts any more.
    if (card.lastLogin !== null && login > card.lastLogin) {
      codeToken += 1; // this card's poll is over
      // The pill says so (ADR 0033): this is news, not a question, so no card
      // is left open on a home nobody is looking at.
      close();
      toast("Signed in from a browser");
      return;
    }
    card.lastLogin = login;
    card.code = answer.code;
    card.expiresIn = typeof answer.expires_in === "number" ? answer.expires_in : CODE_MINUTE;
    card.address = answer.address || "";
    drawCode();
    // Every few seconds, and as the minute ends, so the new code shows at once.
    clearTimeout(card.timer);
    card.timer = setTimeout(codeFetch, Math.min(CODE_MS, card.expiresIn * 1000));
  }, (e) => {
    // A card closed meanwhile asked for nothing: no message over the home.
    if (token === codeToken && card && card.kind === "code") fail("Cannot get the code", e);
  });
}

function codeInput(action) {
  if (action === "alt") return signOutEverything();
  if (action === "ok" || action === "back" || action === "menu") close();
}

// X: every browser signs in again (the card says so, so nothing more is asked).
// The runner makes a new signing secret; the card is still a way in, since it
// keeps showing a code.
function signOutEverything() {
  api("/api/household/signout", {}).then(() => {
    if (!card || card.kind !== "code") return;
    card.signedOut = true;
    drawCode();
    setTimeout(() => {
      if (!card || card.kind !== "code" || !card.signedOut) return;
      card.signedOut = false;
      drawCode();
    }, SIGNED_OUT_MS);
  }, (e) => fail("Cannot sign out", e));
}

// --- The PIN card ----------------------------------------------------------

// In place, like the menu's selection: redrawing the card replays its opening
// animation on every press. The last column is the kinds row (ADR 0029), so a
// finger on Left/Right walks from the fourth digit to "What is it?".
function drawPair() {
  const onKinds = card.sel === card.digits.length;
  document.querySelectorAll("#card .digit").forEach((box, i) => {
    box.textContent = String(card.digits[i]);
    box.className = "digit" + (card.sel === i ? " sel" : "");
  });
  document.querySelectorAll("#card .kind").forEach((chip, i) => {
    chip.className = "kind" + (i === card.pick ? " on" : "");
  });
  document.querySelectorAll("#card .kinds").forEach((row) => {
    row.className = "kinds" + (onKinds ? " focus" : "");
  });
}

function openPair(device) {
  // The router's name for it when there is one (any other name is the server's
  // "Device at <address>"): then the pick starts as that, and a person can say
  // it is a phone instead (ADR 0029).
  const known = device.name && !device.name.startsWith("Device at ") ? device.name : "";
  open({
    kind: "pair", id: device.id, name: device.name,
    title: "Pair " + device.name + "?", text: "Type the PIN shown on the device",
    digits: [0, 0, 0, 0], sel: 0,
    // `kinds` are the picks and `pick` the one chosen: never `kind`, which is
    // the card's own type everywhere else (a duplicate key in this object
    // literal would make the whole card unreadable as a PIN card).
    kinds: known ? [known, ...DEVICE_KINDS] : [...DEVICE_KINDS], pick: 0,
    // When the card appeared. The same A press that opened an app behind it can
    // arrive just after, and it would send the four zeros the card opens with
    // (a PIN that is certainly wrong); pairInput ignores A for a moment.
    openedAt: performance.now(),
  });
}

function pairInput(action) {
  const last = card.digits.length; // the kinds row
  if (card.sel === last) {
    // The kinds sit side by side as chips, so Left/Right walk them; Up (or
    // Left past the first) goes back to the digits. Up/Down once walked them
    // like a digit's wheel, which moved the pick sideways on an Up press.
    if (action === "right" && card.pick < card.kinds.length - 1) card.pick += 1;
    else if (action === "left" && card.pick > 0) card.pick -= 1;
    else if (action === "up" || action === "left") card.sel = last - 1;
    if (["up", "down", "left", "right"].includes(action)) {
      drawPair();
      return;
    }
  }
  if (action === "up" || action === "down") {
    // A wheel: up adds one, down takes one, both wrap around.
    const step = action === "up" ? 1 : -1;
    card.digits[card.sel] = (card.digits[card.sel] + step + 10) % 10;
    drawPair();
  } else if (action === "left" || action === "right") {
    const sel = card.sel + (action === "left" ? -1 : 1);
    if (sel >= 0 && sel <= last) {
      card.sel = sel;
      drawPair();
    }
  } else if (action === "ok") {
    // The press may have been meant for the tile under the card (see openPair).
    if (performance.now() - card.openedAt < PAIR_GUARD_MS) return;
    sendPin();
  } else if (action === "back" || action === "menu") {
    ignorePair(card.id);
    close();
  }
}

// Back hides the card for that device until it stops waiting (a device that
// asks again is shown again): the household may be busy with the TV.
function ignorePair(id) { ignoredPairs.add(id); }

function sendPin() {
  const { id, name } = card;
  const pin = card.digits.join("");
  const pick = card.kinds[card.pick];
  ignorePair(id);
  close();
  api("/api/pair", { id, pin, name: pick }).then(() => {
    // The server says the PIN reached the waiting device, not that pairing
    // worked: a wrong PIN fails on the device (Moonlight shows it there), so
    // there is nothing to say here.
  }, (e) => {
    // The PIN never reached it (a stale card, or the server refused): let the card
    // come back while that device still waits, so the household can try again,
    // instead of the device being hidden until it leaves the list.
    ignoredPairs.delete(id);
    fail("PIN not sent to " + name, e);
  });
}

// The poll's pairing list is what keeps the card true: a device that gives up
// (Moonlight cancel) leaves it, and then its card closes.
function syncPairing(pending) {
  const ids = new Set(pending.map((p) => p.id));
  for (const id of ignoredPairs) if (!ids.has(id)) ignoredPairs.delete(id);
  if (card) {
    if (card.kind === "pair" && !ids.has(card.id)) close();
    return; // another card is open (a start, a question): not interrupted
  }
  const next = pending.find((p) => !ignoredPairs.has(p.id));
  if (next) openPair(next);
}

// --- Actions ---------------------------------------------------------------

// Options on an app, and nothing else: the household's options moved to the
// Settings page (ADR 0029), so an app's menu is the app's own. With no app
// focused there is nothing to offer, and no empty menu.
function options(app) {
  if (app && (app.store || app.joinPage || app.settingsPage)) return; // these tiles have no menu of their own
  if (app && stopping.has(app.id)) return;
  const items = [];
  if (app) {
    items.push({ label: app.running ? "Resume" : "Open", run: () => play(app) });
    if (app.running) items.push({ label: "Stop", note: "Unsaved progress is lost", run: () => stop(app) });
    else items.push({ label: "Uninstall", run: () => askUninstall(app) });
  }
  if (!items.length) return;
  open({ kind: "menu", app, title: app.title, items, sel: 0 });
}

function screenName(screen) {
  return shared.names[screen] || (screen === "tv" ? "the TV" : "another screen");
}

// The start card waits for the runner's "shown": the window really in
// front, which can take many seconds after the launch answer.
let cancelled = null; // app id whose start card was cancelled while the launch was out
function play(app, confirm = false) {
  // The tile dips under the press before its card opens (ADR 0033): a transform
  // and opacity, so Servo has nothing expensive to draw. The tile may not be
  // there (a pad's press after a poll redrew the grid), which is fine.
  const pressed = document.querySelectorAll("#apps .tile")[focus];
  if (pressed) {
    pressed.classList.add("pressed");
    setTimeout(() => pressed.classList.remove("pressed"), 140);
  }
  if (app && app.store) return openStore();
  if (app && app.joinPage) return openJoin();
  if (app && app.settingsPage) return openSettings();
  if (!app || launching || stopping.has(app.id)) return;
  launching = true;
  cancelled = null;
  open({ kind: "start", app, what: app.running ? "Opening" : "Starting", title: app.title, since: null });
  const body = { app_id: app.id };
  if (confirm) body.confirm_stop = true;
  api("/api/launch", body).then((r) => {
    launching = false;
    if (r.needs_stop && r.needs_stop.length) {
      if (cancelled !== app.id) askRoom(app, r.needs_stop, r.stop_on || {});
      return;
    }
    // Back was pressed while the launch was out: the launch has just put
    // the app in front, so send the shell back in front again.
    if (cancelled === app.id) { home(); return; }
    if (card && card.kind === "start" && card.app.id === app.id) {
      card.since = Date.now();
      refreshSoon();
    }
  }, (e) => {
    launching = false;
    if (e.busy && card && card.kind === "start" && cancelled !== app.id) return askBusy(app, e.busy);
    if (card && card.kind === "start") message(app.title + " could not start", e.message, app);
    else fail(app.title + " could not start", e, app);
  });
}

// The stream switches to the joined screen within a second (the server asks
// the runner), so there is no card: this page is about to leave the picture.
let joining = false;
function join(screen) {
  if (joining) return;
  joining = true;
  api("/api/join", { screen }).then(() => {
    joining = false;
    closeJoin(); // the home again; Home on the pad leaves the join
  }, (e) => {
    joining = false;
    fail("Cannot join " + screenName(screen), e);
  });
}

// The app runs on another screen: say where, and offer to join it when that
// screen takes joins (ADR 0027: one copy per app, no "open here").
function askBusy(app, busy) {
  const name = screenName(busy.screen);
  const items = [];
  if (busy.join) items.push({ label: "Join " + name, run: () => join(busy.screen) });
  items.push({ label: "Close", run: () => {} });
  open({
    kind: "menu", app, what: "Already running", title: (busy.title || app.title) + " is open on " + name,
    text: items.length > 1 ? "Join it to play there, or close it there first." : "Close it there first.", items, sel: 0,
  });
}

function cancelStart() {
  cancelled = card.app.id;
  close();
  home();
}
function home() {
  api("/api/home", {}).catch((e) => fail("Cannot go Home", e));
}

function stop(app) {
  if (stopping.has(app.id)) return;
  stopping.add(app.id);
  render();
  refreshSoon();
  api("/api/stop", { app_id: app.id }).then((home) => {
    stopping.delete(app.id);
    update(home);
  }, (e) => {
    stopping.delete(app.id);
    render();
    message(app.title + " did not stop", e.message, app);
  });
}

// "Close X on the TV and Y to make room?" from the runner. The runner may
// close apps on any screen (one budget for the box), so each title names
// where it runs unless that is this screen.
function titles(ids, where = {}) {
  const names = ids.map((id) => {
    const title = (byId(id) || { title: id }).title;
    const on = where[id];
    return on && on !== "this screen" ? title + " on " + on : title;
  });
  return names.length > 1 ? names.slice(0, -1).join(", ") + " and " + names[names.length - 1] : names[0];
}
function askRoom(app, ids, where) {
  open({
    kind: "menu", app, title: "Make room for " + app.title + "?",
    text: titles(ids, where) + (ids.length > 1 ? " have" : " has") + " to close first. Unsaved progress there is lost.",
    items: [{ label: "Close and play", run: () => play(app, true) }, { label: "Cancel", run: () => {} }],
    sel: 0, timer: setTimeout(() => { if (card && card.kind === "menu") close(); }, ASK_MS),
  });
}

function move(dx, dy) {
  if (!apps.length) return;
  // focus stays an index into apps; the groups only decide where a step lands.
  const groups = kindGroups(apps);
  const at = placeOf(groups, apps[focus]);
  const next = at && gridStep(groups, at[0], at[1], dx, dy);
  if (!next) return;
  focus = apps.indexOf(groups[next[0]].items[next[1]]);
  render();
}

// On the TV one A press on a running app reached the runner as two launches
// about 30 ms apart (shell log), so the page saw it twice. Doubled, Options
// would open and close at once: the same button within BOUNCE_MS is one press.
const BOUNCE_MS = 150;
let lastPress = { action: "", at: 0 };
function input(action) {
  const now = performance.now();
  if (["ok", "back", "menu", "alt"].includes(action)) {
    if (action === lastPress.action && now - lastPress.at < BOUNCE_MS) return;
    lastPress = { action, at: now };
  }
  if (card) return cardInput(action);
  if (wizard) return wizardInput(action);
  if (store) return storeInput(action);
  if (joinPage) return joinInput(action);
  if (settingsPage) return settingsInput(action);
  const moves = { left: [-1, 0], right: [1, 0], up: [0, -1], down: [0, 1] };
  if (moves[action]) move(...moves[action]);
  else if (action === "ok") play(apps[focus]);
  else if (action === "menu") options(apps[focus]);
}

// --- Polling ---------------------------------------------------------------

function update(home) {
  // Keep focus on the same app when the list changes.
  const current = apps[focus] && apps[focus].id;
  // The Join page keeps its focus on the same screen (or watcher), not on the
  // same row and column.
  const focusedAt = joinPage && joinFocused();
  const onScreen = focusedAt && focusedAt.entry ? focusedAt.entry.screen : null;
  const onKind = focusedAt ? focusedAt.group.kind : null;
  // Only /api/home GET carries the join lists; the runner's other answers keep
  // the tile that is already there.
  if (Array.isArray(home.join)) {
    noteHome(home);
  }
  noteHousehold(home);
  // The one tile counts both: screens to join and screens watching this one.
  const joinBadge = joinList.length + watchers.length;
  const joinTile = joinBadge ? [{ ...JOIN_TILE, badge: joinBadge }] : [];
  apps = home.apps.concat(joinTile, [STORE_TILE, SETTINGS_TILE]);
  const again = apps.findIndex((a) => a.id === current);
  focus = again >= 0 ? again : Math.min(focus, Math.max(apps.length - 1, 0));
  for (const id of stopping) if (!(byId(id) || {}).running) stopping.delete(id);
  // An entry that left takes its place with it: keep the focus in the section
  // and on the same entry while it is still there (A must never act on the
  // tile that took its place).
  const groups = joinPage ? joinGroups() : [];
  if (groups.length) {
    const row = groups.findIndex((g) => g.kind === onKind);
    if (row < 0) {
      joinPage.row = 0;
      joinPage.col = Math.min(joinPage.col, groups[0].items.length - 1);
    } else {
      const same = groups[row].items.findIndex((j) => j.screen === onScreen);
      joinPage.row = row;
      joinPage.col = same >= 0 ? same : Math.min(joinPage.col, groups[row].items.length - 1);
    }
  }
  // A watcher that left while its card was open: the card has nothing to offer.
  if (card && card.watcher && !watchers.some((w) => w.screen === card.watcher)) close();
  // A page whose lists emptied (the screen stopped, the device left, the last
  // watcher stopped) has nothing left to show.
  if (joinPage && !groups.length) closeJoin();
  else render();
  // Broken recipes and similar: each one a card once, when no other card is
  // open; other apps still work.
  const fresh = (home.errors || []).filter((text) => !errorsSeen.has(text));
  if (fresh.length && !card) {
    fresh.forEach((text) => errorsSeen.add(text));
    message("Something needs fixing", fresh.join("\n"));
  }
  // Only /api/home GET carries the list; the runner's own answers have none.
  if (home.pairing) syncPairing(home.pairing);
  watchStart();
}

function watchStart() {
  if (!card || card.kind !== "start" || card.since === null) return;
  const app = byId(card.app.id);
  if (!app || !app.running) {
    message(card.app.title + " closed", "It stopped before it showed up.", card.app);
  } else if (app.shown || !app.front) {
    // Shown: the app covers the page now. Not in front: Home (Guide) or
    // another app since, nothing left to wait for.
    close();
  } else if (Date.now() - card.since > START_MS) {
    message(app.title + " did not show up", "It is still running. Try again, or stop it from Options.", app);
  }
}

const errorsSeen = new Set();
let homeDown = false;
let pollTimer;
let polling = false;
async function refresh() {
  clearTimeout(pollTimer);
  if (polling) return;
  polling = true;
  checkWizard();
  try {
    const home = await api("/api/home");
    // The store page is drawn by its own poll. This one keeps running while
    // it is open only for the pairing card: a device waits 2 minutes for its
    // PIN, and someone browsing the store must not make it expire unseen.
    if (store) {
      if (home.pairing) syncPairing(home.pairing);
      // The store page has no home under it to redraw, but the panel still
      // follows a pairing: take the facts, and the next store poll draws.
      if (Array.isArray(home.join)) noteHome(home);
      drawWatchers();
      drawInputs();
    } else {
      update(home);
    }
    // The runner is back (a restart takes a few seconds): its card goes too.
    if (homeDown && card && card.homeDown) close();
    homeDown = false;
  } catch (e) {
    // One card when the apps stop loading, not one per poll.
    if (!store && !homeDown && !card) {
      fail("Cannot load the apps", e);
      card.homeDown = true;
    }
    homeDown = true;
  } finally {
    polling = false;
    const fast = (card && card.kind === "start") || stopping.size;
    pollTimer = setTimeout(refresh, fast ? FAST_MS : POLL_MS);
  }
}
function refreshSoon() {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(refresh, 0);
}

// --- Input -----------------------------------------------------------------

document.addEventListener("keydown", (e) => {
  const keys = {
    ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ArrowDown: "down",
    Enter: "ok", " ": "ok", Escape: "back", Backspace: "back", BrowserBack: "back", GoBack: "back",
    ContextMenu: "menu", m: "menu", x: "alt",
  };
  if (keys[e.key]) { e.preventDefault(); input(keys[e.key]); }
});

// Gamepad: standard mapping (0 A, 1 B, 9 Start, 12-15 D-pad). padd feeds
// the shell a virtual Xbox pad, so this is the same for every real pad.
// While an app is in front its pads go to the app, not here: Guide (Home)
// is what gets back to this page then.
const held = {};
function pressed(name, down, now, onPress, repeat) {
  const h = held[name];
  if (!down) { delete held[name]; return; }
  if (!h) { held[name] = { next: now + REPEAT_MS[0] }; onPress(); return; }
  if (repeat && now >= h.next) { h.next = now + REPEAT_MS[1]; onPress(); }
}
// All pads are read as one: Servo 0.8 gives every pad the index 0, so held
// buttons kept per pad.index let one pad's release clear another's press in
// the same poll, and the press fired again every frame (one tap ran across a
// whole row once the shell held a second pad).
function poll(now) {
  const any = { l: false, r: false, u: false, d: false, a: false, b: false, x: false, m: false };
  for (const pad of navigator.getGamepads ? navigator.getGamepads() : []) {
    if (!pad) continue;
    const b = (i) => pad.buttons[i] && pad.buttons[i].pressed;
    const ax = pad.axes[0] || 0, ay = pad.axes[1] || 0;
    any.l ||= b(14) || ax < -AXIS;
    any.r ||= b(15) || ax > AXIS;
    any.u ||= b(12) || ay < -AXIS;
    any.d ||= b(13) || ay > AXIS;
    any.a ||= b(0);
    any.b ||= b(1);
    any.x ||= b(2);
    any.m ||= b(9);
  }
  pressed("l", any.l, now, () => input("left"), true);
  pressed("r", any.r, now, () => input("right"), true);
  pressed("u", any.u, now, () => input("up"), true);
  pressed("d", any.d, now, () => input("down"), true);
  pressed("a", any.a, now, () => input("ok"), false);
  pressed("b", any.b, now, () => input("back"), false);
  pressed("x", any.x, now, () => input("alt"), false);
  pressed("m", any.m, now, () => input("menu"), false);
  requestAnimationFrame(poll);
}
requestAnimationFrame(poll);

function tick() {
  // The household's clock (ADR 0029): 24h by default, 12h when it was picked.
  // hourCycle, not the hour12 flag: some engines draw midnight as "24:00"
  // when it is false, and h23 cannot.
  $("clock").textContent = new Date().toLocaleTimeString([], {
    hour: "2-digit", minute: "2-digit", hourCycle: prefs.clock === "12h" ? "h12" : "h23",
  });
}
tick();
setInterval(tick, 10000);
refresh();
