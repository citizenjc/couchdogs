"use strict";
// The household page. Plain DOM, no framework. The password goes only in a
// request body; the session lives in an HttpOnly cookie this script cannot
// read, so nothing secret is kept in the page, its URL or localStorage.

const $ = (id) => document.getElementById(id);
let signedIn = false;
let timer = null;
let wizardDue = false;
let wizardBuilt = false;

function say(text, ok) {
  const m = $("message");
  m.textContent = text || "";
  m.className = ok ? "ok" : "";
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
    // The password changed elsewhere, or the session ended.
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

function show(state) {
  $("nopassword").hidden = state !== "nopassword";
  $("signin").hidden = state !== "signin";
  $("app").hidden = state !== "app";
  $("logout").hidden = state !== "app";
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
  if (!me.password_set) return show("nopassword");
  if (!me.signed_in) {
    show("signin");
    $("password").focus();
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
  try {
    const store = await api("GET", "/api/store");
    drawStore(store.apps, store.store_error);
  } catch (e) {
    say(e.message);
    drawStore([], "");
  }
}

// What a device may be (ADR 0029), the same five kinds the TV's PIN card
// offers: a device named "Phone" beats "Device at 192.0.2.20" on the TV.
const DEVICE_KINDS = ["Handheld", "Phone", "Tablet", "Laptop", "PC"];

function drawPair(pending) {
  const list = $("pair-list");
  // Keep a half-typed PIN: rebuild only when the set of devices changed.
  const key = pending.map((p) => p.id + ":" + (p.name || "")).join("|");
  $("pair-empty").hidden = pending.length > 0;
  if (list.dataset.key === key) return;
  list.dataset.key = key;
  list.replaceChildren();
  for (const p of pending) {
    const li = el("li");
    const who = el("span", p.name || "A device");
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
    li.append(who, pick, pin, send);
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
    const forget = el("button", "Forget");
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
    li.append(el("span", d.name), pick, rename, forget);
    list.appendChild(li);
  }
}

const STATE_WORDS = { install: "Install", installed: "Installed", update: "Update", waiting: "Waiting",
                      installing: "Installing", failed: "Failed" };

function drawStore(apps, storeError) {
  // "Store needs a token", "Store signature check failed", "Store not
  // reachable, showing the last list" or "Store not set up": the runner's own
  // words, one line.
  const note = $("store-note");
  note.textContent = storeError || "";
  note.hidden = !storeError;
  for (const kind of ["watch", "play"]) {
    const list = $("store-" + kind);
    list.replaceChildren();
    for (const app of apps.filter((a) => a.kind === kind)) {
      const li = el("li");
      const what = el("span", app.title);
      let detail = STATE_WORDS[app.state] || app.state;
      if (app.state === "installing" && typeof app.progress === "number") detail += " " + Math.round(app.progress * 100) + "%";
      if (app.state === "failed" && app.error) detail += ": " + app.error;
      what.appendChild(el("small", detail));
      // What the app can reach, from the recipe (ADR 0030).
      if (app.uses && app.uses.length) what.appendChild(el("small", app.uses.join(" \u00b7 ")));
      li.appendChild(what);
      const act = (label, fn, cls) => {
        const b = el("button", label, cls);
        b.onclick = fn;
        li.appendChild(b);
      };
      if (["install", "update", "failed"].includes(app.state)) {
        act(app.state === "update" ? "Update" : app.state === "failed" ? "Retry" : "Install", () => install(app));
      }
      if (["installed", "update", "failed"].includes(app.state)) {
        act("Remove", () => remove(app), "quiet");
      }
      list.appendChild(li);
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
    await api("POST", "/api/login", { password: $("password").value });
    $("password").value = "";
    say("");
    await start();
  } catch (e) { say(e.message); }
};

$("logout").onclick = async () => {
  try { await api("POST", "/api/logout", {}); } catch (e) { /* the cookie is cleared or the page reloads */ }
  signedIn = false;
  await start();
};

$("change").onsubmit = async (ev) => {
  ev.preventDefault();
  const a = $("new1").value;
  if (a !== $("new2").value) return say("The two passwords differ.");
  try {
    await api("POST", "/api/password", { password: a });
    $("new1").value = "";
    $("new2").value = "";
    say("Password changed. Other devices must sign in again.", true);
  } catch (e) { say(e.message); }
};

$("words").onclick = async () => {
  try {
    const words = (await api("POST", "/api/household/words", {})).words;
    // Shown in the boxes so the person sees what they would set.
    $("new1").type = $("new2").type = "text";
    $("new1").value = $("new2").value = words.join(" ");
    say("Write these down, then press Change password.", true);
  } catch (e) { say(e.message); }
};

start();
