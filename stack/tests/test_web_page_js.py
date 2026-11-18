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
    events.push(["post", path, JSON.parse(opts.body || "null")]);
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
  if (path === "/api/store") return reply(200, { apps: storeApps });
  return reply(404, {});
}

const sandbox = {
  console, URLSearchParams, fetch: fakeFetch, location, history,
  document: {
    getElementById: elm, createElement: node, querySelectorAll: () => [],
  },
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
