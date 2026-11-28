"""stack/web/static/web.js: signing in by scanning a screen's QR code (ADR 0031).

A card's QR carries the page's address with the code in the fragment, so a
phone's scan opens the page and it signs in at once, without typing. The rule
this test pins down: the code is taken out of the address before the request,
sent once in a body, and kept nowhere.

Same method as test_wizard_shell_js.py: the page runs in Node with a stub
document, and `fetch` is a script that answers the page's routes and records
what it asked for.
"""
import json
import shutil
import subprocess

import pytest

from conftest import STACK

WEB_JS = STACK / "web" / "static" / "web.js"

HARNESS = r"""
const fs = require("fs");
const vm = require("vm");

const els = new Map();
function elm(id) {
  if (!els.has(id)) {
    els.set(id, {
      id, textContent: "", className: "", hidden: false, value: "", dataset: {}, kids: [],
      style: {}, focus() {},
      append(...kids) { this.kids.push(...kids); },
      appendChild(kid) { this.kids.push(kid); },
      replaceChildren(...kids) { this.kids = kids; },
      remove() {},
    });
  }
  return els.get(id);
}
function node() {
  return { className: "", textContent: "", kids: [], dataset: {}, style: {},
           get childNodes() { return this.kids; },
           append(...kids) { this.kids.push(...kids); },
           appendChild(kid) { this.kids.push(kid); },
           replaceChildren(...kids) { this.kids = kids; }, remove() {}, onclick: null };
}
// All the words a built element shows, so a test can check text without the
// tree's shape.
function textOf(n) {
  if (n == null) return "";
  if (typeof n === "string") return n;
  return (n.textContent || "") + (n.kids || []).map(textOf).join(" ");
}

const events = [];
let me = false;
let loginOk = true;
let storeApps = [];
const location = { hash: "", pathname: "/", search: "" };
// As a browser does: the new address has no fragment, so a second start() of
// the page finds none.
const history = { replaceState(state, title, url) { events.push(["url", url]); location.hash = ""; } };
function reply(status, body) { return Promise.resolve({ ok: status === 200, status, json: async () => body }); }
function fakeFetch(path, opts) {
  if (opts && opts.method === "POST") {
    // The Bluetooth section's scan post is its own poll; it does not belong to
    // the sign-in stream these tests read.
    if (path !== "/api/bluetooth") events.push(["post", path, JSON.parse(opts.body || "null")]);
    if (path === "/api/bluetooth") return Bluetooth.fetch(path, opts);
    if (path === "/api/login") {
      if (!loginOk) return reply(401, { error: "wrong sign-in code" });
      me = true;
      return reply(200, {});
    }
    return reply(200, {});
  }
  if (path === "/api/me") return reply(200, { signed_in: me, wizard: false });
  if (path === "/api/pair") return reply(200, { pending: [] });
  if (path === "/api/devices") return reply(200, { devices: [] });
  if (path === "/api/bluetooth") return Bluetooth.fetch(path, opts);
  if (path === "/api/store") return reply(200, { apps: storeApps });
  return reply(404, {});
}
// The Bluetooth section (ADR 0038): a list scripted per test, and every call it
// makes recorded, so a test can see the 30 s scan and the pair and forget posts.
const Bluetooth = {
  devices: [], problem: null, calls: [],
  fetch(path, opts) {
    const body = opts && opts.body ? JSON.parse(opts.body) : null;
    this.calls.push([path, body]);
    if (body && (body.op === "scan" || body.op === "pair" || body.op === "disconnect"
        || body.op === "forget")) {
      return reply(200, { available: true, problem: null, scanning: false, devices: this.devices });
    }
    return reply(200, { available: !this.problem, problem: this.problem, scanning: false,
                        devices: this.devices });
  },
};

const doc = {
  getElementById: elm, createElement: node, querySelectorAll: () => [], hidden: false,
};
const sandbox = {
  console, URLSearchParams, fetch: fakeFetch, location, history,
  document: doc,
  setInterval() { return 0; },
  clearInterval() {},
  setTimeout() { return 0; },
  clearTimeout() {},
  confirm() { return true; },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
const run = (code) => vm.runInContext(code, sandbox);
const tick = () => new Promise((r) => setImmediate(r));
const out = {};

(async () => {
  // A phone scanned the card: the page opens with the code in the fragment.
  location.hash = "#code=123456";
  await tick(); await tick(); await tick();
  out.scan = {
    events: events.slice(),
    url: location.hash,
    signin: elm("signin").hidden, app: elm("app").hidden,
    message: elm("message").textContent, messageClass: elm("message").className,
  };

  // A code that no longer works: the form, with the reason.
  events.length = 0;
  me = false;
  loginOk = false;
  location.hash = "#code=654321";
  run("start()");
  await tick(); await tick(); await tick();
  out.refused = {
    events: events.slice(), url: location.hash,
    signin: elm("signin").hidden, app: elm("app").hidden,
    message: elm("message").textContent,
  };

  // Nothing to sign in with: no fragment, no request.
  events.length = 0;
  location.hash = "#code=soon";
  run("start()");
  await tick(); await tick(); await tick();
  out.noCode = { events: events.slice(), signin: elm("signin").hidden };

  // Already signed in, a scan again: nothing to post, but the code still
  // leaves the address.
  events.length = 0;
  me = true;
  location.hash = "#code=111222";
  run("start()");
  await tick(); await tick(); await tick();
  out.again = { events: events.slice(), message: elm("message").textContent };

  // The store poll every 2 s: the same apps keep the same tiles (their icons
  // are not fetched again), a change redraws them.
  storeApps = [{ id: "es-de", title: "ES-DE", kind: "play", state: "installed" }];
  run("refresh()");
  await tick(); await tick(); await tick();
  const first = elm("store-play").kids[0];
  run("refresh()");
  await tick(); await tick(); await tick();
  const same = elm("store-play").kids[0] === first;
  storeApps = [{ id: "es-de", title: "ES-DE", kind: "play", state: "update" }];
  run("refresh()");
  await tick(); await tick(); await tick();
  out.store = { same, redrawn: elm("store-play").kids[0] !== first,
                tiles: elm("store-play").kids.length };

  // The Bluetooth section (ADR 0038): a scan first, then the list. Pair and
  // Forget send the address as the request's key; the page never shows one.
  Bluetooth.calls.length = 0;
  Bluetooth.devices = [
    { address: "AA:BB:CC:DD:EE:01", name: "Pad", kind: "pad", paired: false, connected: false, state: null },
    { address: "AA:BB:CC:DD:EE:02", name: "Remote", kind: "remote", paired: true, connected: true, state: null },
  ];
  run("btDrawn = ''; btScanned = 0; drawBluetooth()");
  await tick(); await tick();
  const listKids = () => elm("bluetooth-list").kids.map(textOf);
  out.bluetooth = { calls: Bluetooth.calls.slice(), rows: listKids(),
                    note: elm("bluetooth-note").textContent };
  Bluetooth.calls.length = 0;
  run('btPair({ address: "AA:BB:CC:DD:EE:01", name: "Pad" })');
  await tick(); await tick();
  run('btForget({ address: "AA:BB:CC:DD:EE:02", name: "Remote" })');
  await tick(); await tick();
  out.bluetoothOps = Bluetooth.calls.filter((c) => c[1] && c[1].op)
    .map((c) => [c[0], c[1]]);
  Bluetooth.calls.length = 0;
  run('btDisconnect({ address: "AA:BB:CC:DD:EE:02", name: "Remote" })');
  await tick(); await tick();
  out.bluetoothDisconnect = Bluetooth.calls.filter((c) => c[1] && c[1].op)
    .map((c) => [c[0], c[1]]);
  // No adapter: the runner's problem line instead of a list.
  Bluetooth.problem = "no Bluetooth adapter";
  Bluetooth.devices = [];
  run("btDrawn = ''; drawBluetooth()");
  await tick(); await tick();
  out.bluetoothProblem = { note: elm("bluetooth-note").textContent,
                           hidden: elm("bluetooth-note").hidden };

  // A hidden tab asks for nothing: no scan, no GET, so discovery stops.
  Bluetooth.calls.length = 0;
  doc.hidden = true;
  run("btScanned = 0; drawBluetooth()");
  await tick(); await tick();
  out.bluetoothHidden = Bluetooth.calls.slice();
  doc.hidden = false;

  process.stdout.write(JSON.stringify(out));
})();
"""


@pytest.fixture(scope="module")
def seen():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    run = subprocess.run([node, "-e", HARNESS, str(WEB_JS)],
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_a_scanned_code_signs_in_without_typing(seen):
    scan = seen["scan"]
    post = [e for e in scan["events"] if e[0] == "post"]
    assert post == [["post", "/api/login", {"code": "123456"}]]
    # Signed in: the app, and a word that says so.
    assert scan["signin"] is True and scan["app"] is False
    assert scan["message"] == "Signed in."


def test_the_code_leaves_the_address_before_the_request(seen):
    # The fragment never reaches the web service, and the page keeps the code
    # nowhere: the address is cleaned first, then one body goes out.
    events = seen["scan"]["events"]
    url_at = [i for i, e in enumerate(events) if e[0] == "url"]
    post_at = [i for i, e in enumerate(events) if e[0] == "post"]
    assert url_at and post_at and url_at[0] < post_at[0]
    assert events[url_at[0]][1] == "/"
    assert all("123456" not in str(e) for e in events if e[0] == "url")


def test_a_spent_code_shows_the_form_with_the_reason(seen):
    refused = seen["refused"]
    assert refused["signin"] is False and refused["app"] is True
    assert refused["message"] == "wrong sign-in code"
    # Tried once, and out of the address first, whatever the answer.
    urls = [e[1] for e in refused["events"] if e[0] == "url"]
    assert urls == ["/"]
    assert [e for e in refused["events"] if e[0] == "post"] == [
        ["post", "/api/login", {"code": "654321"}]]


def test_no_fragment_asks_for_nothing(seen):
    assert seen["noCode"]["events"] == [] or all(
        e[0] != "post" for e in seen["noCode"]["events"])
    assert seen["noCode"]["signin"] is False


def test_the_page_keeps_no_secret_anywhere():
    script = WEB_JS.read_text()
    assert "localStorage" not in script
    assert "sessionStorage" not in script


def test_a_scan_when_signed_in_still_cleans_the_address(seen):
    again = seen["again"]
    assert [e for e in again["events"] if e[0] == "post"] == []
    assert [e[1] for e in again["events"] if e[0] == "url"] == ["/"]
    assert again["message"] == "Already signed in."


def test_the_store_poll_keeps_tiles_that_did_not_change(seen):
    # A rebuilt tile fetches its icon again (no-store) and loses the focus.
    assert seen["store"] == {"same": True, "redrawn": True, "tiles": 1}


def test_the_bluetooth_section_scans_then_lists_name_kind_and_state(seen):
    bt = seen["bluetooth"]
    # The first look asks for a scan (a minute of looking), then reads the list.
    assert bt["calls"][0] == ["/api/bluetooth", {"op": "scan"}]
    assert bt["note"] == ""
    assert "Pad" in bt["rows"][0] and "Controller" in bt["rows"][0]
    assert "Remote" in bt["rows"][1] and "connected" in bt["rows"][1]
    # A paired, connected device can be disconnected; an unpaired one cannot.
    assert "Disconnect" in bt["rows"][1]
    assert "Disconnect" not in bt["rows"][0]
    # An address is the request's key, never text on the page.
    assert all("AA:BB" not in row for row in bt["rows"])


def test_bluetooth_pair_and_forget_send_the_address_only_in_the_body(seen):
    assert seen["bluetoothOps"] == [
        ["/api/bluetooth", {"op": "pair", "address": "AA:BB:CC:DD:EE:01"}],
        ["/api/bluetooth", {"op": "forget", "address": "AA:BB:CC:DD:EE:02"}],
    ]


def test_bluetooth_disconnect_sends_the_op_and_address(seen):
    # The phone page offers what the TV's card does (review finding 5).
    assert seen["bluetoothDisconnect"] == [
        ["/api/bluetooth", {"op": "disconnect", "address": "AA:BB:CC:DD:EE:02"}],
    ]


def test_an_unavailable_adapter_shows_the_runners_problem(seen):
    assert seen["bluetoothProblem"] == {"note": "no Bluetooth adapter", "hidden": False}


def test_a_hidden_tab_asks_for_nothing(seen):
    # A scan lasts a minute: a tab left open would keep the TV's adapter
    # inquiring for ever, which costs a connected pad latency and dropouts.
    assert seen["bluetoothHidden"] == []
