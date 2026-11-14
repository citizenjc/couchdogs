"use strict";
// Couchdogs home screen. Moves with the D-pad, left stick or arrow keys.
// A / Enter starts or rejoins the focused app, X / Delete twice stops it.
// When the runner needs to close other apps to make room (memory budget), it
// asks first: A / Enter says yes, B / Escape or no answer cancels.

const COLS = 6;
const POLL_MS = 3000;
const AXIS = 0.6;
const REPEAT_MS = [400, 120]; // first repeat, then every
const CONFIRM_MS = 4000; // window for the second X that confirms a stop
const ASK_MS = 10000; // no answer to "close ... to make room?" cancels

let apps = [];
let focus = 0;
let busy = false;
let shown = ""; // what is on screen, so polling only redraws on a change
let wasBehind = false; // an app was in front at the last refresh

const $ = (id) => document.getElementById(id);
document.documentElement.style.setProperty("--cols", COLS);

// Messages stay long enough to read from the couch, then clear.
let sayTimer;
function say(text, keep = false) {
  $("status").textContent = text;
  clearTimeout(sayTimer);
  if (!keep) sayTimer = setTimeout(() => { $("status").textContent = ""; }, 8000);
}

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  const r = await fetch(path, opts);
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || r.status);
  return data;
}

function render() {
  const key = JSON.stringify([apps, focus]);
  if (key === shown) return;
  shown = key;
  const main = $("apps");
  main.replaceChildren(...apps.map((app, i) => {
    const tile = document.createElement("div");
    tile.className = "tile" + (i === focus ? " focus" : "");
    if (app.icon) {
      const img = document.createElement("img");
      img.src = app.icon;
      img.alt = "";
      img.onerror = () => img.remove();  // the name still shows
      tile.append(img);
    }
    if (app.running) {
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.textContent = "Running";
      tile.append(badge);
    }
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = app.title;
    tile.append(name);
    tile.onclick = () => { focus = i; render(); launch(); };
    return tile;
  }));
}

async function refresh() {
  try {
    const home = await api("/api/home");
    // Keep focus on the same app when the list changes.
    const current = apps[focus] && apps[focus].id;
    apps = home.apps;
    const again = apps.findIndex((a) => a.id === current);
    focus = again >= 0 ? again : Math.min(focus, Math.max(apps.length - 1, 0));
    render();
    // "X is starting." is old news once X is in front, and so is anything
    // said before the page went behind it: clear it while an app is in front
    // and again when the page comes back (timers may not run while behind).
    const behind = apps.some((a) => a.front);
    if ((behind || wasBehind) && !asking) say("", true);
    wasBehind = behind;
    // Broken recipes and similar: shown until fixed, other apps still work.
    $("errors").textContent = (home.errors || []).join("; ");
    if (!apps.length && !asking) say("No apps here yet.", true);
  } catch (e) {
    cancel(); // the error replaces the question: A must not answer it unseen
    say("Cannot load the apps: " + e.message);
  }
}

// "Close X and Y to make room?" from the runner, waiting for A or B.
let asking = null; // {app, timer}
function titles(ids) {
  const names = ids.map((id) => (apps.find((a) => a.id === id) || { title: id }).title);
  return names.length > 1 ? names.slice(0, -1).join(", ") + " and " + names[names.length - 1] : names[0];
}
function ask(app, ids) {
  asking = { app, timer: setTimeout(() => cancel(), ASK_MS) };
  say("Close " + titles(ids) + " to make room? A yes, B no", true);
}
function cancel() {
  if (!asking) return false;
  clearTimeout(asking.timer);
  asking = null;
  say("");
  return true;
}

async function act(kind, app = apps[focus], confirm = false) {
  if (!app || busy) return;
  busy = true;
  say((kind === "launch" ? (app.running ? "Joining " : "Starting ") : "Stopping ") + app.title + "...", true);
  try {
    const body = { app_id: app.id };
    if (confirm) body.confirm_stop = true;
    const r = await api("/api/" + kind, body);
    if (r.needs_stop && r.needs_stop.length) ask(app, r.needs_stop);
    else say(app.title + (kind === "stop" ? " stopped." : " is starting."));
  } catch (e) {
    say(e.message);
  } finally {
    busy = false;
    refresh();
  }
}
function launch() {
  if (asking) {
    const app = asking.app;
    cancel();
    act("launch", app, true);
    return;
  }
  act("launch");
}
function back() { cancel(); }

// Stopping ends the game for everyone in it, unsaved progress included, so
// it takes a second press on the same app.
let armed = null; // {id, until}
function stop() {
  if (cancel()) return;
  const app = apps[focus];
  if (!app || busy) return;
  const now = Date.now();
  if (armed && armed.id === app.id && now < armed.until) {
    armed = null;
    act("stop");
    return;
  }
  armed = { id: app.id, until: now + CONFIRM_MS };
  say("Press X again to stop " + app.title + ".");
}

function move(dx, dy) {
  cancel(); // moving on is a no
  if (!apps.length) return;
  const next = focus + dx + dy * COLS;
  if (next < 0 || next >= apps.length) return;
  if (dx && Math.floor(next / COLS) !== Math.floor(focus / COLS)) return;
  focus = next;
  render();
}

document.addEventListener("keydown", (e) => {
  const keys = {
    ArrowLeft: () => move(-1, 0), ArrowRight: () => move(1, 0),
    ArrowUp: () => move(0, -1), ArrowDown: () => move(0, 1),
    Enter: launch, " ": launch, Delete: stop, x: stop, Escape: back, Backspace: back,
  };
  if (keys[e.key]) { e.preventDefault(); keys[e.key](); }
});

// Gamepad: standard mapping (0 A, 1 B, 2 X, 12-15 D-pad). Inside Wolf the client's
// pad shows up as a virtual Xbox pad.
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
    pressed(pad.index + "l", b(14) || ax < -AXIS, now, () => move(-1, 0), true);
    pressed(pad.index + "r", b(15) || ax > AXIS, now, () => move(1, 0), true);
    pressed(pad.index + "u", b(12) || ay < -AXIS, now, () => move(0, -1), true);
    pressed(pad.index + "d", b(13) || ay > AXIS, now, () => move(0, 1), true);
    pressed(pad.index + "a", b(0), now, launch, false);
    pressed(pad.index + "b", b(1), now, back, false);
    pressed(pad.index + "x", b(2), now, stop, false);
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
setInterval(refresh, POLL_MS);
