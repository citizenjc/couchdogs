"use strict";
// The household page. Plain DOM, no framework. The sign-in code goes only in a
// request body; the session lives in an HttpOnly cookie this script cannot
// read, so nothing secret is kept in the page, its URL or the browser's storage.

const $ = (id) => document.getElementById(id);
let signedIn = false;
let timer = null;
let wizardDue = false;
let wizardBuilt = false;
let saidTimer = null;

// One line over the page, like a toast: it never moves what is below it. A good
// word goes away by itself; a problem stays until the next one replaces it.
function say(text, ok) {
  const m = $("message");
  m.textContent = text || "";
  m.className = (ok ? "ok " : "") + (text ? "show" : "");
  clearTimeout(saidTimer);
  saidTimer = null;
  if (text && ok) saidTimer = setTimeout(() => { m.className = ""; }, 4000);
}

async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = {};
  try { data = await res.json(); } catch (e) { /* no body */ }
  if (res.status === 401 && path !== "/api/login" && signedIn) {
    // Signed out elsewhere, or the session ended.
    await start();
    throw new Error("Please sign in again.");
  }
  if (!res.ok) throw new Error(data.error || "Something went wrong (" + res.status + ").");
  return data;
}

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

function button(label, run, cls) {
  const b = el("button", label, cls);
  b.onclick = run;
  return b;
}

function show(state) {
  $("signin").hidden = state !== "signin";
  $("app").hidden = state !== "app";
  $("logout").hidden = state !== "app";
}

// A screen's card carries the code in its QR's fragment (#code=123456), so
// scanning it signs in without typing. The fragment is taken out of the address
// whenever it is there, signed in or not (a browser already signed in must not
// keep a code in its address bar or history), before any request, and kept
// nowhere. "" when the address holds no usable code.
function takeScannedCode() {
  const params = new URLSearchParams((location.hash || "").slice(1));
  if (!params.has("code")) return "";
  history.replaceState(null, "", location.pathname + location.search);
  const code = params.get("code") || "";
  return /^\d{1,9}$/.test(code) ? code : "";
}

// A code that fails shows the form with the reason.
async function signInWith(code) {
  try {
    await api("POST", "/api/login", { code });
    say("Signed in.", true);
    return true;
  } catch (e) {
    say(e.message);
    return false;
  }
}

async function start() {
  clearInterval(timer);
  timer = null;
  let me;
  try {
    me = await api("GET", "/api/me");
  } catch (e) {
    show("none");
    return say(e.message);
  }
  signedIn = me.signed_in;
  wizardDue = me.wizard;
  const scanned = takeScannedCode();
  // Signed in already: the code is not spent, so the screen keeps its card.
  if (scanned && me.signed_in) say("Already signed in.", true);
  if (!me.signed_in) {
    if (scanned && await signInWith(scanned)) return start();
    show("signin");
    $("code").focus();
    return;
  }
  show("app");
  $("wizard").hidden = !wizardDue;
  if (wizardDue) await buildWizard();
  refresh();
  timer = setInterval(refresh, 2000);
}

async function refresh() {
  if (!signedIn) return;
  try { drawPair((await api("GET", "/api/pair")).pending); } catch (e) { drawPair([]); }
  try { drawDevices((await api("GET", "/api/devices")).devices); } catch (e) { drawDevices([]); }
  try { drawTyping((await api("GET", "/api/typing")).screens); } catch (e) { drawTyping([]); }
  try { await drawBluetooth(); } catch (e) { say(e.message); }
  try {
    const store = await api("GET", "/api/store");
    drawStore(store.apps, store.store_error);
  } catch (e) {
    say(e.message);
    drawStore([], "");
  }
}

// Typing into a screen (ADR 0038). The pick is kept while that screen stays
// open; the list redraws only when it changed, so an open picker is not reset
// under the finger.
let typingDrawn = "";
const TYPE_KEYS = [["escape", "Back"], ["left", "\u2190"], ["up", "\u2191"], ["down", "\u2193"],
                   ["right", "\u2192"], ["backspace", "\u232b"], ["enter", "Enter"]];

function drawTyping(screens) {
  $("typing").hidden = !screens.length;
  const key = JSON.stringify(screens);
  if (key === typingDrawn) return;
  typingDrawn = key;
  const pick = $("type-screen");
  const was = pick.value;
  pick.replaceChildren(...screens.map((s) => {
    const o = el("option", s.title);
    o.value = s.screen;
    return o;
  }));
  if (screens.some((s) => s.screen === was)) pick.value = was;
  // One screen needs no picker.
  pick.hidden = $("type-screen-label").hidden = screens.length < 2;
}

async function typeInto(what) {
  const screen = $("type-screen").value;
  if (!screen) return false;
  try {
    await api("POST", "/api/type", Object.assign({ screen }, what));
    return true;
  } catch (e) {
    say(e.message);
    return false;
  }
}

$("type-form").onsubmit = async (ev) => {
  ev.preventDefault();
  const text = $("type-text").value;
  if (!text) return;
  if (await typeInto({ text })) $("type-text").value = "";
};

$("type-keys").replaceChildren(...TYPE_KEYS.map(([key, label]) =>
  button(label, () => typeInto({ key }), "quiet")));

// Bluetooth (ADR 0038 amendment): the same list the TV's Settings card shows,
// so a phone can pair a remote that auto-pair skipped. The list is read every
// 2 s; a scan (which lasts a minute) is asked for every 30 s while this page is
// open. An address is the request's key only: never shown as text.
const BT_SCAN_MS = 30000;
const BT_KINDS = { pad: "Controller", remote: "Remote", keyboard: "Keyboard", mouse: "Mouse",
                   tablet: "Tablet", input: "Input device" };
let btScanned = 0;
let btDrawn = "";

function btState(device) {
  const kind = BT_KINDS[device.kind] || "Device";
  if (device.state === "pairing") return kind + ", pairing...";
  if (device.paired) return kind + (device.connected ? ", connected" : ", paired");
  if (device.state) return "Could not pair: " + device.state + ". Try again";
  return kind;
}

// A device's word: its name, or the kind when BlueZ has none. An address is
// never shown as text (ADR 0038).
function btName(device) {
  return device.name || BT_KINDS[device.kind] || "Device";
}

async function drawBluetooth() {
  if (!signedIn) return;
  // A hidden tab must not keep discovery on: a scan lasts a minute, and an
  // always-open page would keep the TV's adapter inquiring for ever, which
  // costs a connected pad latency and dropouts. It reads nothing either.
  if (typeof document !== "undefined" && document.hidden) return;
  const scan = Date.now() - btScanned >= BT_SCAN_MS;
  if (scan) btScanned = Date.now();
  let answer;
  try {
    answer = scan ? await api("POST", "/api/bluetooth", { op: "scan" })
      : await api("GET", "/api/bluetooth");
  } catch (e) {
    say(e.message);
    return;
  }
  const problem = answer.available ? "" : (answer.problem || "No Bluetooth on this machine");
  const note = $("bluetooth-note");
  note.textContent = problem;
  note.hidden = !problem;
  const devices = answer.devices || [];
  // Rebuild only when the list changed: a button pressed here keeps its focus,
  // and the 2 s poll does not redraw the list under a thumb.
  const key = JSON.stringify([problem, devices.map((d) =>
    [d.name, d.kind, d.paired, d.connected, d.state])]);
  if (key === btDrawn) return;
  btDrawn = key;
  const list = $("bluetooth-list");
  list.replaceChildren();
  if (!devices.length) {
    const li = el("li");
    li.appendChild(el("span", "Looking for devices...", "who"));
    list.appendChild(li);
    return;
  }
  for (const device of devices) {
    const li = el("li");
    const who = el("span", btName(device), "who");
    who.appendChild(el("small", btState(device)));
    const controls = el("div", undefined, "controls");
    if (device.state !== "pairing") {
      if (device.paired && device.connected) {
        // The pairing stays; it comes back from its own button.
        controls.appendChild(button("Disconnect", () => btDisconnect(device), "quiet"));
      }
      controls.appendChild(device.paired
        ? button("Forget", () => btForget(device), "quiet")
        : button("Pair", () => btPair(device)));
    }
    li.append(who, controls);
    list.appendChild(li);
  }
}

async function btPair(device) {
  try {
    await api("POST", "/api/bluetooth", { op: "pair", address: device.address });
    say("Pairing " + btName(device) + "...", true);
    btDrawn = "";
    await drawBluetooth();
  } catch (e) { say(e.message); }
}

async function btDisconnect(device) {
  try {
    await api("POST", "/api/bluetooth", { op: "disconnect", address: device.address });
    say("Disconnected.", true);
    btDrawn = "";
    await drawBluetooth();
  } catch (e) { say(e.message); }
}

async function btForget(device) {
  if (!confirm("Forget " + btName(device) + "? It must pair again.")) return;
  try {
    await api("POST", "/api/bluetooth", { op: "forget", address: device.address });
    say("Forgotten.", true);
    btDrawn = "";
    await drawBluetooth();
  } catch (e) { say(e.message); }
}

// What a device may be (ADR 0029), the same five kinds the TV's PIN card
// offers: a device named "Phone" beats "Device at 192.0.2.20" on the TV.
const DEVICE_KINDS = ["Handheld", "Phone", "Tablet", "Laptop", "PC"];

function drawPair(pending) {
  const list = $("pair-list");
  // A waiting device is the urgent thing: its card is the first on the page
  // while one waits, and the quiet hint in Devices steps aside meanwhile.
  $("pairing").hidden = pending.length === 0;
  $("pair-hint").hidden = pending.length > 0;
  // Keep a half-typed PIN: rebuild only when the set of devices changed.
  const key = pending.map((p) => p.id + ":" + (p.name || "")).join("|");
  if (list.dataset.key === key) return;
  list.dataset.key = key;
  list.replaceChildren();
  for (const p of pending) {
    const li = el("li");
    const who = el("span", p.name || "A device", "who");
    who.appendChild(el("small", p.address));
    const pin = el("input", undefined, "pin");
    pin.type = "text";
    pin.inputMode = "numeric";
    pin.maxLength = 4;
    pin.placeholder = "PIN";
    pin.autocomplete = "off";
    // The router's name for it when the server sent one ("Device at <ip>" means
    // it has none): the first option is then that name, and picking a kind
    // replaces it.
    const pick = el("select", undefined, "kind");
    const named = p.name && !p.name.startsWith("Device at ");
    for (const kind of named ? [p.name, ...DEVICE_KINDS] : DEVICE_KINDS) {
      pick.appendChild(el("option", kind));
    }
    const send = el("button", "Send");
    send.onclick = async () => {
      send.disabled = true;
      try {
        await api("POST", "/api/pair", { id: p.id, pin: pin.value, name: pick.value });
        say("PIN sent.", true);
      } catch (e) { say(e.message); }
      send.disabled = false;
    };
    const controls = el("div", undefined, "controls");
    controls.append(pick, pin, send);
    li.append(who, controls);
    list.appendChild(li);
  }
}

// The paired devices (ADR 0029): rename to one of the five kinds, or forget.
// A household may have no TV, so this page has to do what the TV's Settings do.
function drawDevices(devices) {
  const list = $("devices-list");
  // Keep an open pick: rebuild only when the list changed.
  const key = devices.map((d) => d.id + ":" + d.name).join("|");
  $("devices-empty").hidden = devices.length > 0;
  if (list.dataset.key === key) return;
  list.dataset.key = key;
  list.replaceChildren();
  for (const d of devices) {
    const li = el("li");
    const pick = el("select", undefined, "kind");
    for (const kind of DEVICE_KINDS.includes(d.name) ? DEVICE_KINDS : [d.name, ...DEVICE_KINDS]) {
      pick.appendChild(el("option", kind));
    }
    pick.value = d.name;
    const rename = el("button", "Rename");
    rename.onclick = async () => {
      rename.disabled = true;
      try {
        await api("POST", "/api/devices/rename", { id: d.id, name: pick.value });
        say("Renamed. It shows at the device's next connect.", true);
        refresh();
      } catch (e) { say(e.message); }
      rename.disabled = false;
    };
    const forget = el("button", "Forget", "quiet");
    forget.onclick = async () => {
      if (!confirm("Forget " + d.name + "? It must pair again.")) return;
      forget.disabled = true;
      try {
        await api("POST", "/api/devices/forget", { id: d.id });
        say("Forgotten.", true);
        refresh();
      } catch (e) { say(e.message); }
      forget.disabled = false;
    };
    const controls = el("div", undefined, "controls");
    controls.append(pick, rename, forget);
    li.append(el("span", d.name, "who"), controls);
    list.appendChild(li);
  }
}

const STATE_WORDS = { install: "Not installed", installed: "Installed", update: "Update available",
                      waiting: "Waiting", installing: "Installing", failed: "Failed" };
// The chip's colour: what is here is good, what is working is busy, what broke
// is bad, and anything else is plain.
const CHIP_CLASS = { installed: " on", installing: " busy", waiting: " busy", failed: " bad" };

function chipText(app) {
  let word = STATE_WORDS[app.state] || app.state;
  if (app.state === "installing" && typeof app.progress === "number") {
    word += " " + Math.round(app.progress * 100) + "%";
  }
  return word;
}

// The store as tiles: the app's icon, its name, what it can reach, its state as
// a chip and, when there is something to do, the buttons on the tile. One tile
// per app keeps the same page readable at desk width and on a phone.
function drawStore(apps, storeError) {
  // "Store needs a token", "Store signature check failed", "Store not
  // reachable, showing the last list" or "Store not set up": the runner's own
  // words, one line.
  const note = $("store-note");
  note.textContent = storeError || "";
  note.hidden = !storeError;
  for (const kind of ["watch", "play"]) {
    const box = $("store-" + kind);
    const shown = apps.filter((a) => a.kind === kind);
    // Rebuild only when something changed: the poll runs every 2 s, and a new
    // <img> fetches its icon again (they are served no-store) and blinks, and a
    // new button loses the pointer and the keyboard focus.
    const key = JSON.stringify(shown);
    if (box.dataset.key === key) continue;
    box.dataset.key = key;
    box.replaceChildren();
    for (const app of shown) {
      const tile = el("article", undefined, "tile");
      const icon = el("img", undefined, "icon");
      icon.src = "/api/store/icon/" + encodeURIComponent(app.id);
      icon.alt = "";
      icon.loading = "lazy";
      // No icon in the store cache is no reason to lose the app: the name stays.
      icon.onerror = () => icon.remove();
      tile.appendChild(icon);
      const text = el("div", undefined, "app-text");
      text.appendChild(el("span", app.title, "title"));
      // What the app can reach, from the recipe (ADR 0030).
      if (app.uses && app.uses.length) text.appendChild(el("small", app.uses.join(" \u00b7 ")));
      if (app.state === "failed" && app.error) text.appendChild(el("small", app.error));
      tile.appendChild(text);
      tile.appendChild(el("span", chipText(app), "chip" + (CHIP_CLASS[app.state] || "")));
      const actions = el("div", undefined, "actions");
      if (["install", "update", "failed"].includes(app.state)) {
        actions.appendChild(button(
          app.state === "update" ? "Update" : app.state === "failed" ? "Retry" : "Install",
          () => install(app)));
      }
      if (["installed", "update", "failed"].includes(app.state)) {
        actions.appendChild(button("Remove", () => remove(app), "quiet"));
      }
      if (actions.childNodes.length) tile.appendChild(actions);
      box.appendChild(tile);
    }
  }
}

async function install(app) {
  try { await api("POST", "/api/store/install", { app_id: app.id }); say(app.title + ": queued.", true); refresh(); }
  catch (e) { say(e.message); }
}

async function remove(app) {
  if (!confirm("Remove " + app.title + "? Its settings and saves stay.")) return;
  try { await api("POST", "/api/store/remove", { app_id: app.id }); say(app.title + " removed.", true); refresh(); }
  catch (e) { say(e.message); }
}

async function buildWizard() {
  if (wizardBuilt) return;
  const house = await api("GET", "/api/household");
  const box = $("wizard-cards");
  box.replaceChildren();
  // An empty store says why (no token, not reachable) instead of listing
  // nothing.
  const note = $("wizard-note");
  note.textContent = house.store_error || "";
  note.hidden = !house.store_error;
  for (const [heading, cards] of [["Watch", house.watch || []], ["Play", house.play || []]]) {
    box.appendChild(el("h3", heading));
    for (const c of cards) {
      const label = el("label", undefined, "card");
      const check = el("input");
      check.type = "checkbox";
      check.value = c.id;
      const text = el("span", c.title);
      text.appendChild(el("small", c.about || ""));
      label.append(check, text);
      box.appendChild(label);
    }
  }
  wizardBuilt = true;
}

$("wizard-start").onclick = async () => {
  const apps = [...document.querySelectorAll("#wizard-cards input:checked")].map((i) => i.value);
  try {
    await api("POST", "/api/household/wizard", { apps });
    say(apps.length ? "Installing your picks." : "All set.", true);
    wizardBuilt = false;
    await start();
  } catch (e) { say(e.message); }
};

$("login").onsubmit = async (ev) => {
  ev.preventDefault();
  try {
    await api("POST", "/api/login", { code: $("code").value });
    $("code").value = "";
    say("Signed in.", true);
    await start();
  } catch (e) { say(e.message); }
};

$("logout").onclick = async () => {
  try { await api("POST", "/api/logout", {}); } catch (e) { /* the cookie is cleared or the page reloads */ }
  signedIn = false;
  await start();
};

// Every browser, not only this one: the runner makes a new signing secret, so
// every session token stops working and this page shows the sign-in form again.
$("signout").onclick = async () => {
  if (!confirm("Sign out every browser? Everyone must sign in again with a code from a screen.")) return;
  try {
    await api("POST", "/api/signout", {});
    signedIn = false;
    say("Every browser is signed out.", true);
    await start();
  } catch (e) { say(e.message); }
};

start();

// A scan while this page is already open in the tab changes only the fragment,
// which reloads nothing: take the code from there too.
if (typeof window !== "undefined") {
  window.addEventListener("hashchange", () => { if (location.hash.includes("code=")) start(); });
}

// Back from a hidden tab: look at once (a scan), instead of waiting for the
// 30 s clock that ran while nothing should have been looking.
if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) { btScanned = 0; drawBluetooth(); }
  });
}
