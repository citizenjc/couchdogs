"use strict";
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
// Starting shows a card until the runner says the app's window is really on
// screen ("shown"), then the app covers the page.
// A device that asks the server to pair gets a PIN card: the four digits are
// typed with the pad (Up/Down wheel a digit, Left/Right move, A sends), because
// the TV has no keyboard. The card never covers another card: the PIN is asked
// on the home screen, and an app in front is not interrupted.
// Shared screens (M6c step 3): the TV's Options also hold "Shared screens: ..."
// (A cycles who may go Home or quit on a screen several devices share); the
// First run (M7c): on a box with no apps the page opens a wizard before the
// home, five pages by pad (A next or toggle, B back, X other words): welcome,
// Watch, Play, the household password, then Install. Options also holds
// "Household password" to change it later. Any refusal from /api/household
// (a device's shell, the runner down, an older runner) means no wizard.
// header names the devices that joined the TV; the Join page's card has
// "Home on ..." and "Quit ... on ..."; a launch refused because the app
// runs on another screen opens a card offering to join it or start a copy.
// Joining (ADR 0025): every home has one "Join" tile beside the Store, only
// while there is a screen to join, and A opens a page in the Store's tiles:
// the TV first, then the other devices, each with what runs there and, for a
// device that disconnected, how long ago. A on a screen opens its card.

const COLS = 6;
// Tiles grouped by what an app is for (Watch, then Play), on the home and in
// the Store alike, each group under its heading. Off while there are only a
// handful of apps: one switch for every page, so it can become a household
// setting later. Recipes keep their kind either way.
const GROUP_BY_KIND = false;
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
// The open store page (M7a): {apps: null until the first poll, row, col}. It is
// a page of its own, not a card, so the pad moves between its two rows.
let store = null;
let storeTimer;
let storePolling = false;
// The first-run wizard (M7c), or null. wizardDecided turns true once the runner
// says there is none (it never comes back: the runner remembers it is done).
let wizard = null;
let wizardDecided = false;
let wizardChecking = false;
const WIZARD_PAGES = ["welcome", "watch", "play", "password", "install"];
const GAMES_NOTE = "Games come from the games folder set with ./couchdogs setup.";
// The last tile on every home; it is not an app, it opens the store page.
const STORE_TILE = { id: "store", store: true, icon: "icons/store.svg", title: "Store",
                     running: false, front: false, shown: false };
// The one Join tile on every home (ADR 0025), just before the Store and only
// while there is a screen to join; it is not an app, it opens the Join page.
const JOIN_TILE = { id: "join", joinPage: true, icon: "icons/join-device.svg", title: "Join",
                    running: false, front: false, shown: false };
// The screens this home can join, from the last GET /api/home. One tile for
// all of them: a tile per screen filled the home once two screens were up.
let joinList = [];
// The open Join page (ADR 0025): {col}. A page of its own, like the Store's,
// and it is drawn from the home poll: no endpoint of its own.
let joinPage = null;
// What the last GET /api/home said about shared screens (the runner's other
// answers do not carry it): who joined, the setting, the member's own request.
let shared = { members: [], setting: null, ask: null, joined: null, names: {} };
const CONTROL = [
  ["everyone", "Everyone", "Anyone can go Home or quit on a shared screen"],
  ["starter", "The starter", "Only the device that opened the screen"],
  ["ask", "Ask the starter", "Others ask, the starter answers with A or B"],
];

const $ = (id) => document.getElementById(id);
document.documentElement.style.setProperty("--cols", COLS);

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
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

// A remote device's home also lists the screens it can join (ADR 0025: the TV
// and the other devices). They are one tile and one page, not a tile each.
// Remember what the runner said about shared screens, and draw the header's
// "With: ..." and the member's ask line. Names are text only (textContent).
function noteShared(home) {
  const names = { tv: "the TV" };
  for (const j of home.join) names[j.screen] = j.screen === "tv" ? "the TV" : j.title;
  shared = {
    members: home.members || [], setting: home.shared_control || null,
    ask: home.ask || null, joined: home.joined || null, names,
  };
  const who = shared.members.map((m) => m.title).join(", ");
  $("with").textContent = who ? "With: " + who : "";
  showAsk(shared.ask);
}

// "Quit" or "Home" on a screen someone else started: while the starter is
// asked, a waiting card (B closes it, the question stays with the starter);
// a no is an OK card; a yes needs no card, the screen changes.
let askSeen = "";
function showAsk(ask) {
  const key = ask ? JSON.stringify([ask.screen, ask.action, ask.state]) : "";
  if (key === askSeen) return;
  if (card && card.kind === "wait") close();
  // Another card open: keep the news for a later poll, once it is closed.
  if (ask && card) return;
  askSeen = key;
  if (!ask) return;
  const starter = screenName(ask.screen);
  const what = ask.action === "quit" ? "quit" : "go Home";
  if (ask.state === "waiting") {
    open({ kind: "wait", what: "Waiting for " + starter, title: "Asked " + starter + " to " + what });
  } else if (ask.state === "refused") {
    message(starter[0].toUpperCase() + starter.slice(1) + " said no", "");
  }
}

// --- Tiles -----------------------------------------------------------------

function render() {
  if (wizard) renderWizard();
  else if (store) renderStore();
  else if (joinPage) renderJoin();
  else renderHome();
  drawPage();
  keepInView();
}

// The page we are on, inside the logo's white block: its icon (navy header
// copies, the tile icons are drawn for navy tiles) and name.
function pageView() {
  if (wizard) return { icon: "", title: "Setup" };
  if (store) return { icon: "icons/header-store.svg", title: "Store" };
  if (joinPage) return { icon: "icons/header-join.svg", title: "Join" };
  return { icon: "icons/header-home.svg", title: "Home" };
}

let pageDrawn = "";
function drawPage() {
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
  box.scrollTop = scrollFor(top, focused.offsetTop + focused.offsetHeight + pad, box.scrollTop, box.clientHeight);
}

// --- Tile groups (GROUP_BY_KIND) --------------------------------------------

// A page's tiles as groups of {title, items}. Off: one untitled group, the
// list as it came. On: Watch, then Play, then the tiles without a kind (the
// Store and Join tiles) untitled at the end; an empty group is left out.
function kindGroups(list) {
  if (!GROUP_BY_KIND) return [{ title: "", items: list }];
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
// Left/Right stay on a line (the end does not wrap); Up/Down move a line
// within a group, then to the nearest line of the next group, keeping the
// column where that line is long enough. Null: nowhere to go.
function gridStep(groups, row, col, dx, dy) {
  const items = (groups[row] || { items: [] }).items;
  if (dx) {
    const c = col + dx;
    if (c < 0 || c >= items.length || Math.floor(c / COLS) !== Math.floor(col / COLS)) return null;
    return [row, c];
  }
  if (!dy) return null;
  const c = col + dy * COLS;
  if (c >= 0 && c < items.length) return [row, c];
  const r = row + dy;
  if (r < 0 || r >= groups.length) return null;
  const next = groups[r].items;
  const line = dy > 0 ? 0 : Math.floor((next.length - 1) / COLS) * COLS;
  return [r, Math.min(line + (col % COLS), next.length - 1)];
}

// What goes before a group's tiles: its heading, or for the untitled last
// group a full-width break so it starts on a new line (navigation assumes it).
function groupHead(group, r) {
  if (!GROUP_BY_KIND) return [];
  if (group.title) return [el("h2", "srow", group.title)];
  return r ? [el("div", "gbreak")] : [];
}

function renderHome() {
  const key = JSON.stringify([apps, focus, [...stopping]]);
  if (key !== drawn) {
    drawn = key;
    $("apps").className = "";
    const kids = [];
    kindGroups(apps).forEach((group, r) => {
      kids.push(...groupHead(group, r));
      kids.push(...group.items.map((app) => homeTile(app, apps.indexOf(app))));
    });
    $("apps").replaceChildren(...kids);
    if (apps.length && !apps.some((a) => !a.store && !a.joinPage)) {
      $("apps").append(el("p", "empty", "No apps here yet: add them from the Store."));
    }
  }
  hints();
}

function homeTile(app, i) {
  const tile = el("div", "tile" + (i === focus ? " focus" : "") + (stopping.has(app.id) ? " stopping" : ""));
  if (app.icon) {
    const img = el("img");
    img.src = app.icon;
    img.alt = "";
    img.onerror = () => img.remove(); // the name still shows
    tile.append(img);
  }
  if (stopping.has(app.id)) {
    tile.append(el("span", "badge", "Stopping"), el("span", "ring"));
  } else if (app.running) {
    tile.append(el("span", "badge", "Running"));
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
const KEYS = { ok: ["A", "OK"], back: ["B", "Back"], menu: ["menu"], cancel: ["Guide", "Back"], alt: ["X"] };
function hints() {
  let list = [];
  if (card && card.kind === "menu") list = [["ok", "Select"], ["back", "Close"]];
  else if (card && card.kind === "start") list = [["cancel", "Cancel"]];
  else if (card && card.kind === "wait") list = [["back", "Close"]];
  else if (card && card.kind === "message") list = [["ok", "OK"]];
  else if (card && card.kind === "pair") list = [["ok", "Send"], ["back", "Close"]];
  else if (card && card.kind === "password") {
    list = card.saved ? [["ok", "OK"]] : [["ok", "Use these"], ["alt", "Other words"], ["back", "Close"]];
  }
  else if (wizard) list = wizardView().hints;
  else if (store) {
    const app = storeCard();
    if (app) list = [["ok", "Details"]];
    if (app && canRemove(app)) list.push(["menu", "Options"]);
    list.push(["back", "Home"]);
  } else if (joinPage) list = [["ok", "Open"], ["back", "Home"]];
  else {
    const app = apps[focus];
    if (app && (app.store || app.joinPage)) list = [["ok", "Open"]];
    else if (app && !stopping.has(app.id)) list = [["ok", app.running ? "Resume" : "Open"], ["menu", "Options"]];
  }
  const key = JSON.stringify(list);
  if (key === hinted) return;
  hinted = key;
  $("hints").replaceChildren(...list.map(([k, label]) => {
    const chip = el("span", "key");
    KEYS[k].forEach((name, i) => {
      if (i) chip.append(el("span", "or"));
      chip.append(name === "menu" ? el("span", "menu") : document.createTextNode(name));
    });
    const hint = el("span", "hint");
    hint.append(chip, el("span", "", label));
    return hint;
  }));
}

// --- Cards -----------------------------------------------------------------

function open(next) {
  if (card && card.timer) clearTimeout(card.timer);
  card = next;
  const box = $("card");
  if (!card) {
    $("overlay").className = "";
    box.replaceChildren();
    hints();
    return;
  }
  const parts = [];
  if (card.app && card.app.icon) {
    const img = el("img", "icon" + (card.kind === "start" ? "" : " small"));
    img.src = card.app.icon;
    img.alt = "";
    img.onerror = () => img.remove();
    parts.push(img);
  }
  if (card.what) parts.push(el("p", "what", card.what));
  parts.push(el("h2", "", card.title));
  if (card.text) parts.push(el("p", "text", card.text));
  if (card.meta) parts.push(el("p", "meta", card.meta));
  if (card.kind === "password") {
    const words = el("p", "words", wordsText(card.words));
    words.id = "words";
    parts.push(words);
  }
  if (card.kind === "start" || card.kind === "wait") {
    const bar = el("div", "bar");
    bar.append(el("span"));
    parts.push(bar);
  }
  if (card.kind === "pair") {
    const digits = el("div", "digits");
    card.digits.forEach((digit, i) => {
      const box = el("span", "digit" + (i === card.sel ? " sel" : ""), String(digit));
      box.onclick = () => { card.sel = i; drawDigits(); };
      digits.append(box);
    });
    parts.push(digits);
  }
  if (card.items) {
    const list = el("div", "items");
    list.id = "items";
    parts.push(list);
  }
  box.replaceChildren(...parts);
  if (card.items) drawItems();
  // Re-adding the class restarts the fade, also when one card replaces another.
  $("overlay").className = "";
  void $("overlay").offsetWidth;
  $("overlay").className = "open";
  hints();
}
// Also called when an item's label changes while the menu stays open.
function drawItems() {
  $("items").replaceChildren(...card.items.map((item, i) => {
    const row = el("div", "item" + (i === card.sel ? " sel" : ""), item.label);
    if (item.note) row.append(el("small", "", item.note));
    row.onclick = () => { card.sel = i; pick(); };
    return row;
  }));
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
  if (card.kind === "wait") {
    if (action === "back" || action === "menu") close();
    return;
  }
  if (card.kind === "pair") return pairInput(action);
  if (card.kind === "password") return passwordInput(action);
  if (action === "up" || action === "down") {
    const sel = card.sel + (action === "up" ? -1 : 1);
    if (sel >= 0 && sel < card.items.length) {
      card.sel = sel;
      // In place: redrawing the card would replay its opening animation.
      document.querySelectorAll("#card .item").forEach((row, i) => { row.className = "item" + (i === sel ? " sel" : ""); });
    }
  } else if (action === "ok") {
    pick();
  } else if (action === "back" || action === "menu") {
    close();
  }
}

// --- The store page (M7a) ---------------------------------------------------

// The runner's catalogue is sorted Watch then Play, then by title; the page
// groups it with GROUP_BY_KIND like the home (store.row is the group).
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
  // Installed or not needs no words: an installed tile carries a small check
  // (CSS, from the tile's state class), one that is not has nothing.
  const labels = { install: "", installed: "", update: "Update", waiting: "Waiting", failed: "Failed" };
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
  const key = JSON.stringify([store.apps, store.row, store.col]);
  if (key !== drawn) {
    drawn = key;
    $("apps").className = "store";
    const kids = [];
    rows.forEach((group, r) => {
      kids.push(...groupHead(group, r));
      group.items.forEach((app, i) => {
        // The home's tile (icon, name) with one chip in the home's badge place;
        // the about line, size and actions are on the card A opens.
        const tile = el("div", "tile " + app.state + (r === store.row && i === store.col ? " focus" : ""));
        if (app.icon) {
          const img = el("img");
          img.src = app.icon;
          img.alt = "";
          img.onerror = () => img.remove(); // the name still shows
          tile.append(img);
        }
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
        kids.push(tile);
      });
    });
    if (store.apps && !store.apps.length) kids.push(el("p", "empty", "Nothing in the Store yet."));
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
  store = { apps: null, row: 0, col: 0 };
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
  if (canRemove(app)) items.push({ label: "Uninstall", run: () => askUninstall(app) });
  items.push({ label: "Close", run: () => {} });
  open({
    kind: "menu", app, title: app.title, text: app.about,
    meta: sizeText(app.size) + " · " + stateText(app), items,
    // Installed: Close first, so A twice never starts an uninstall.
    sel: build ? 0 : items.length - 1,
  });
}

function installApp(app) {
  api("/api/store/install", { app_id: app.id }).then(() => {
    storePoll(); // the card shows Waiting, then Installing
  }, (e) => fail("Cannot install " + app.title, e, app));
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

// The Store's own look, in one row: the TV first, then the devices, each with
// what runs there. It is drawn from the home poll, so a screen that stops or a
// device that leaves is gone from it on the next one.
function renderJoin() {
  const key = JSON.stringify([joinList, joinPage.col]);
  if (key !== drawn) {
    drawn = key;
    $("apps").className = "store";
    const kids = [el("h2", "srow", "Screens")];
    joinList.forEach((j, i) => {
      const tile = el("div", "tile" + (i === joinPage.col ? " focus" : ""));
      const img = el("img");
      img.src = j.screen === "tv" ? "icons/join-tv.svg" : "icons/join-device.svg";
      img.alt = "";
      img.onerror = () => img.remove(); // the name still shows
      tile.append(img);
      tile.append(el("span", "badge", j.front_title || "Home"));
      tile.append(el("span", "name", j.title)); // a name as text, never markup
      if (j.away_minutes !== null && j.away_minutes !== undefined) {
        tile.append(el("span", "away", awayText(j.away_minutes)));
      }
      // A click is the page's own testing path (the TV has no mouse).
      tile.onclick = () => { joinPage.col = i; render(); joinPlay(); };
      kids.push(tile);
    });
    $("apps").replaceChildren(...kids);
  }
  hints();
}

function openJoin() {
  if (joinPage) return;
  joinPage = { col: 0 };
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

// A on a screen opens its card, in the same shape as the Store's: the screen's
// name, what runs there, then what may be done (joining is the first item, so
// a stray A never joins by accident).
function joinPlay() {
  const j = joinList[joinPage.col];
  if (!j) return;
  let meta = j.front_title ? "Playing " + j.front_title : "On its home";
  if (j.away_minutes !== null && j.away_minutes !== undefined) meta += " · " + awayText(j.away_minutes);
  const items = [{ label: "Join " + j.title, run: () => join(j.screen) }];
  items.push(...joinedItems(j.screen, j.front_title));
  items.push({ label: "Close", run: () => {} });
  open({ kind: "menu", title: j.title, meta, items, sel: 0 });
}

function joinInput(action) {
  if (action === "back") return closeJoin();
  if (!joinList.length) return;
  if (action === "ok") return joinPlay();
  const steps = { left: [-1, 0], right: [1, 0], up: [0, -1], down: [0, 1] };
  if (!steps[action]) return;
  const next = gridStep([{ title: "", items: joinList }], 0, joinPage.col, ...steps[action]);
  if (next) {
    joinPage.col = next[1];
    render();
  }
}

// --- First run: the wizard and the household password (M7c) -------------------

function wordsText(words) { return words ? words.join(" ") : "Loading the words..."; }

// The page's content as data, so what each page says is one thing to read (and
// to test): title, text, rows (a toggle list), the words and address, a note,
// and the hints.
function wizardView() {
  const page = WIZARD_PAGES[wizard.page];
  const view = { page, title: "", text: "", rows: [], words: null, address: "", note: "",
                 hints: [["ok", "Next"]] };
  if (page === "welcome") {
    view.title = "Welcome to Couchdogs";
    view.text = "Pick what this TV is for.";
  } else if (page === "watch" || page === "play") {
    const cards = wizard[page];
    view.title = page === "watch" ? "Watch" : "Play";
    view.text = page === "watch" ? "What will you watch here?" : "What will you play here?";
    view.rows = cards.map((c) => ({ id: c.id, label: c.title, about: c.about, size: sizeText(c.size),
                                    on: wizard.picks.has(c.id) }));
    view.rows.push({ label: "Next", next: true });
    if (!cards.length) view.text = "Nothing to pick here yet.";
    if (page === "play") view.note = GAMES_NOTE;
    const row = view.rows[wizard.row];
    view.hints = [["ok", row && row.next ? "Next" : row && row.on ? "Remove" : "Pick"], ["back", "Back"]];
  } else if (page === "password") {
    view.title = "Household password";
    if (wizard.passwordSet) {
      view.text = "A household password is set";
    } else {
      view.text = "These words sign in a phone or laptop:";
      view.words = wordsText(wizard.words);
      view.address = wizard.webUrl ? wizard.webUrl
        : "On a phone or laptop: this machine's address, port " + wizard.webPort;
    }
    view.hints = wizard.passwordSet ? [["ok", "Next"], ["back", "Back"]]
      : [["ok", "Next"], ["alt", "Other words"], ["back", "Back"]];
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
    if (view.words !== null) kids.push(el("p", "wwords", view.words), el("p", "waddress", view.address));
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
async function checkWizard() {
  if (wizard || wizardDecided || wizardChecking || store) return;
  wizardChecking = true;
  try {
    const data = await api("/api/household");
    if (data.wizard !== true) { wizardDecided = true; return; }
    if (wizard || store) return;
    wizard = {
      page: 0, row: 0, picks: new Set(), words: null, busy: false, wordsToken: 0,
      watch: data.watch || [], play: data.play || [], passwordSet: data.password_set === true,
      webPort: data.web_port, webUrl: data.web_url || "",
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

function wizardFetchWords() {
  const token = (wizard.wordsToken += 1);
  wizard.words = null;
  render();
  api("/api/household/words", {}).then((r) => {
    if (!wizard || token !== wizard.wordsToken) return;
    wizard.words = r.words;
    render();
  }, (e) => { if (wizard && token === wizard.wordsToken) fail("Cannot get words", e); });
}

function wizardGo(page) {
  wizard.page = page;
  wizard.row = 0;
  if (WIZARD_PAGES[page] === "password" && !wizard.passwordSet && !wizard.words) wizardFetchWords();
  render();
}

function wizardInput(action) {
  const page = WIZARD_PAGES[wizard.page];
  if (wizard.busy) return;
  if (action === "back") {
    if (wizard.page > 0) wizardGo(wizard.page - 1);
    return;
  }
  if (page === "welcome") {
    if (action === "ok") wizardGo(1);
  } else if (page === "watch" || page === "play") {
    const cards = wizard[page];
    if (action === "up" || action === "down") {
      const row = wizard.row + (action === "up" ? -1 : 1);
      if (row >= 0 && row <= cards.length) { wizard.row = row; render(); }
    } else if (action === "ok") {
      if (wizard.row >= cards.length) return wizardGo(wizard.page + 1);
      const id = cards[wizard.row].id;
      if (!wizard.picks.delete(id)) wizard.picks.add(id);
      render();
    }
  } else if (page === "password") {
    if (action === "alt" && !wizard.passwordSet) wizardFetchWords();
    else if (action === "ok") {
      if (wizard.passwordSet || wizard.words) wizardGo(4);
      else wizardFetchWords(); // the words never came: ask again
    }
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
  const password = wizard.passwordSet ? null : wizard.words.join(" ");
  const picked = apps.length;
  api("/api/household/wizard", { apps, password })
    .then(() => wizardDone(picked), (e) => {
      if (wizard) { wizard.busy = false; render(); }
      if (/already done/.test(e.message)) return wizardDone(false);
      fail("Cannot finish", e);
      wizardRecheckPassword();
    });
}

// After a refusal the password may have been set meanwhile (./couchdogs
// password, or another screen): ask again, so the words on screen are never
// ones the runner did not keep.
function wizardRecheckPassword() {
  api("/api/household").then((data) => {
    if (!wizard || data.password_set !== true || wizard.passwordSet) return;
    wizard.passwordSet = true;
    wizard.words = null;
    render();
  }, () => {});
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

// Options > Household password: three new words, A saves them, X draws others.
let passwordToken = 0;
function openPassword() {
  open({ kind: "password", title: "Household password",
         text: "These words sign in a phone or laptop", words: null, saved: false });
  passwordFetch();
}

function passwordFetch() {
  const token = (passwordToken += 1);
  card.words = null;
  if ($("words")) $("words").textContent = wordsText(null);
  api("/api/household/words", {}).then((r) => {
    if (!card || card.kind !== "password" || token !== passwordToken) return;
    card.words = r.words;
    $("words").textContent = wordsText(r.words);
  }, (e) => { if (token === passwordToken) fail("Cannot get words", e); });
}

function passwordInput(action) {
  if (card.saved) {
    if (action === "ok" || action === "back" || action === "menu") close();
    return;
  }
  if (action === "alt") passwordFetch();
  else if (action === "back" || action === "menu") close();
  else if (action === "ok" && card.words) {
    const password = card.words.join(" ");
    api("/api/household/password", { password }).then(() => {
      if (!card || card.kind !== "password") return;
      card.saved = true;
      card.title = "Saved";
      card.text = "Saved. Signed-in phones must sign in again.";
      open(card);
    }, (e) => fail("Cannot save it", e));
  }
}

// --- The PIN card ----------------------------------------------------------

// In place, like the menu's selection: redrawing the card replays its opening
// animation on every press.
function drawDigits() {
  document.querySelectorAll("#card .digit").forEach((box, i) => {
    box.textContent = String(card.digits[i]);
    box.className = "digit" + (i === card.sel ? " sel" : "");
  });
}

function openPair(device) {
  open({
    kind: "pair", id: device.id, name: device.name,
    title: "Pair " + device.name + "?", text: "Type the PIN shown on the device",
    digits: [0, 0, 0, 0], sel: 0,
    // When the card appeared. The same A press that opened an app behind it can
    // arrive just after, and it would send the four zeros the card opens with
    // (a PIN that is certainly wrong); pairInput ignores A for a moment.
    openedAt: performance.now(),
  });
}

function pairInput(action) {
  if (action === "up" || action === "down") {
    // A wheel: up adds one, down takes one, both wrap around 0 to 9.
    card.digits[card.sel] = (card.digits[card.sel] + (action === "up" ? 1 : 9)) % 10;
    drawDigits();
  } else if (action === "left" || action === "right") {
    const sel = card.sel + (action === "left" ? -1 : 1);
    if (sel >= 0 && sel < card.digits.length) {
      card.sel = sel;
      drawDigits();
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
  ignorePair(id);
  close();
  api("/api/pair", { id, pin }).then(() => {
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

function options(app) {
  if (app && (app.store || app.joinPage)) return; // these tiles have no menu of their own
  if (app && stopping.has(app.id)) return;
  const items = [];
  if (app) {
    items.push({ label: app.running ? "Resume" : "Open", run: () => play(app) });
    if (app.running) items.push({ label: "Stop", note: "Unsaved progress is lost", run: () => stop(app) });
    else items.push({ label: "Uninstall", run: () => askUninstall(app) });
  }
  // The household's setting lives on the TV's menus only (its home has the value).
  if (shared.setting) items.push(controlItem());
  if (shared.setting) items.push({ label: "Household password", run: openPassword });
  if (!items.length) return;
  open({ kind: "menu", app, title: app ? app.title : "Options", items, sel: 0 });
}

// "Shared screens: Everyone": A cycles and the menu stays open, so the value
// can be read and changed again.
function controlItem() {
  const at = () => Math.max(CONTROL.findIndex(([v]) => v === shared.setting), 0);
  const item = {
    keep: true,
    label: "Shared screens: " + CONTROL[at()][1], note: CONTROL[at()][2],
    run: () => {
      const next = CONTROL[(at() + 1) % CONTROL.length];
      api("/api/settings", { shared_control: next[0] }).then(() => {
        shared.setting = next[0];
        item.label = "Shared screens: " + next[1];
        item.note = next[2];
        if (card && card.items && card.items.includes(item)) drawItems();
      }, (e) => fail("Cannot change it", e));
    },
  };
  return item;
}

// Home and Quit on a screen this home offers to join, joined or not. The
// runner decides who may: 403 names who can, 202 means the starter was asked.
function joinedItems(screen, frontTitle) {
  const name = screenName(screen);
  const items = [{ label: "Home on " + name, run: () => sharedAction(screen, "home") }];
  if (frontTitle) {
    items.push({
      label: "Quit " + frontTitle + " on " + name,
      note: "Unsaved progress is lost", // the same note as the own Stop
      run: () => sharedAction(screen, "quit"),
    });
  }
  return items;
}

function sharedAction(screen, action) {
  api("/api/shared", { screen, action }).then((r) => {
    // r.asked: the next poll carries the ask, which opens the waiting card.
    refreshSoon();
  }, (e) => fail("Cannot do that on " + screenName(screen), e));
}

function screenName(screen) {
  return shared.names[screen] || (screen === "tv" ? "the TV" : "the starter");
}

// The start card waits for the runner's "shown": the window really in
// front, which can take many seconds after the launch answer.
let cancelled = null; // app id whose start card was cancelled while the launch was out
function play(app, confirm = false, own = false) {
  if (app && app.store) return openStore();
  if (app && app.joinPage) return openJoin();
  if (!app || launching || stopping.has(app.id)) return;
  launching = true;
  cancelled = null;
  open({ kind: "start", app, what: app.running ? "Opening" : "Starting", title: app.title, since: null });
  const body = { app_id: app.id };
  if (confirm) body.confirm_stop = true;
  if (own) body.own = true;
  api("/api/launch", body).then((r) => {
    launching = false;
    if (r.needs_stop && r.needs_stop.length) {
      if (cancelled !== app.id) askRoom(app, r.needs_stop);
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

// The app runs on another screen: say where, and offer what exists (the runner
// sets `join` and `own`; Close is always there).
function askBusy(app, busy) {
  const name = screenName(busy.screen);
  const items = [];
  if (busy.join) items.push({ label: "Join " + name, run: () => join(busy.screen) });
  if (busy.own) items.push({ label: "Start my own", note: "A second copy, separate from " + name, run: () => play(app, false, true) });
  items.push({ label: "Close", run: () => {} });
  open({
    kind: "menu", app, what: "Already running", title: (busy.title || app.title) + " is open on " + name,
    text: items.length > 1 ? "Join it or start your own." : "Close it there first.", items, sel: 0,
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

// "Close X and Y to make room?" from the runner.
function titles(ids) {
  const names = ids.map((id) => (byId(id) || { title: id }).title);
  return names.length > 1 ? names.slice(0, -1).join(", ") + " and " + names[names.length - 1] : names[0];
}
function askRoom(app, ids) {
  open({
    kind: "menu", app, title: "Make room for " + app.title + "?",
    text: titles(ids) + (ids.length > 1 ? " have" : " has") + " to close first. Unsaved progress there is lost.",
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
  const moves = { left: [-1, 0], right: [1, 0], up: [0, -1], down: [0, 1] };
  if (moves[action]) move(...moves[action]);
  else if (action === "ok") play(apps[focus]);
  else if (action === "menu") options(apps[focus]);
}

// --- Polling ---------------------------------------------------------------

function update(home) {
  // Keep focus on the same app when the list changes.
  const current = apps[focus] && apps[focus].id;
  // The Join page keeps its focus on the same screen, not the same column.
  const onScreen = joinPage && joinList[joinPage.col] && joinList[joinPage.col].screen;
  // Only /api/home GET carries the join list; the runner's other answers keep
  // the tile that is already there.
  if (Array.isArray(home.join)) {
    joinList = home.join;
    noteShared(home);
  }
  const joinTile = joinList.length ? [{ ...JOIN_TILE, badge: joinList.length }] : [];
  apps = home.apps.concat(joinTile, [STORE_TILE]);
  const again = apps.findIndex((a) => a.id === current);
  focus = again >= 0 ? again : Math.min(focus, Math.max(apps.length - 1, 0));
  for (const id of stopping) if (!(byId(id) || {}).running) stopping.delete(id);
  // A screen that left takes its column with it: keep the focus in the row.
  if (joinPage && joinList.length) {
    const same = joinList.findIndex((j) => j.screen === onScreen);
    joinPage.col = same >= 0 ? same : Math.min(joinPage.col, joinList.length - 1);
  }
  // A page whose list emptied (the screen stopped, or the device left) has
  // nothing left to show.
  if (joinPage && !joinList.length) closeJoin();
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
    } else {
      update(home);
    }
    homeDown = false;
  } catch (e) {
    // One card when the apps stop loading, not one per poll.
    if (!store && !homeDown && !card) fail("Cannot load the apps", e);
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
function poll(now) {
  for (const pad of navigator.getGamepads ? navigator.getGamepads() : []) {
    if (!pad) continue;
    const b = (i) => pad.buttons[i] && pad.buttons[i].pressed;
    const ax = pad.axes[0] || 0, ay = pad.axes[1] || 0;
    pressed(pad.index + "l", b(14) || ax < -AXIS, now, () => input("left"), true);
    pressed(pad.index + "r", b(15) || ax > AXIS, now, () => input("right"), true);
    pressed(pad.index + "u", b(12) || ay < -AXIS, now, () => input("up"), true);
    pressed(pad.index + "d", b(13) || ay > AXIS, now, () => input("down"), true);
    pressed(pad.index + "a", b(0), now, () => input("ok"), false);
    pressed(pad.index + "b", b(1), now, () => input("back"), false);
    pressed(pad.index + "x", b(2), now, () => input("alt"), false);
    pressed(pad.index + "m", b(9), now, () => input("menu"), false);
  }
  requestAnimationFrame(poll);
}
requestAnimationFrame(poll);

function tick() {
  $("clock").textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}
tick();
setInterval(tick, 10000);
refresh();
