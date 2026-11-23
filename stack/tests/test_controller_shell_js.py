"""stack/shell/web/shell.js: the TV's "No controller" panel and wizard page.

Same method as test_wizard_shell_js.py: the page runs in Node with a stub
document, its own functions are asked directly, and `fetch` is scripted.
"""
import json
import shutil
import subprocess

import pytest

from conftest import STACK

SHELL_JS = STACK / "shell" / "web" / "shell.js"

HARNESS = r"""
const fs = require("fs");
const vm = require("vm");

const els = new Map();
function elm(id) {
  if (!els.has(id)) {
    els.set(id, {
      id, textContent: "", className: "", hidden: false, kids: [], dataset: {},
      style: { setProperty() {} }, offsetWidth: 0,
      append(...kids) { this.kids.push(...kids); },
      replaceChildren(...kids) { this.kids = kids; },
      querySelectorAll() { return []; },
      remove() {},
    });
  }
  return els.get(id);
}
function node() {
  return { className: "", textContent: "", kids: [], dataset: {}, style: {},
           append(...kids) { this.kids.push(...kids); },
           replaceChildren(...kids) { this.kids = kids; }, remove() {}, onclick: null };
}
function textOf(n) {
  if (n == null) return "";
  if (typeof n === "string") return n;
  return (n.textContent || "") + (n.kids || []).map(textOf).join(" ");
}

const timeouts = [];
let household = { status: 404, body: {} };
let homeReply = null;
function reply(status, body) { return Promise.resolve({ ok: status === 200, status, json: async () => body }); }
function fakeFetch(path) {
  if (path === "/api/household") return reply(household.status, household.body);
  if (path === "/api/home" && homeReply) return reply(homeReply.status, homeReply.body);
  return new Promise(() => {}); // /api/home never answers: tests drive update()
}

const sandbox = {
  console,
  document: {
    getElementById: elm,
    documentElement: { style: { setProperty() {} } },
    addEventListener() {},
    createElement: (tag) => { const n = node(); n.tag = tag; return n; },
    createTextNode: (text) => ({ text }),
    querySelectorAll: () => [],
  },
  navigator: { getGamepads: () => [] },
  requestAnimationFrame() {},
  setInterval() { return 0; },
  setTimeout(fn) { timeouts.push(fn); return 0; },
  clearTimeout() {},
  performance: { now: (() => { let t = 100000; return () => (t += 1000); })() },
  fetch: fakeFetch,
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
const run = (code) => vm.runInContext(code, sandbox);
const tick = () => new Promise((r) => setImmediate(r));
const out = {};

function panel() {
  const box = elm("controller");
  return { hidden: box.hidden, words: textOf(box).replace(/\s+/g, " ").trim() };
}
function view() { return JSON.parse(run("JSON.stringify(wizardView())")); }
function home(controller, tv) {
  return `update({ apps: [], join: [], watchers: [], tv: ${tv !== false},
                  controller: ${JSON.stringify(controller)} })`;
}

(async () => {
  // The TV's home with no controller: looking, then pairing, then off.
  run(home({ state: "looking", name: null })); out.looking = panel();
  run(home({ state: "pairing", name: "Pad" })); out.pairing = panel();
  run(home({ state: "off", name: null })); out.off = panel();

  // A controller arrives: the panel says Connected for 2 s, then goes. No
  // timer is left for a device home to draw it. (A paired pad asleep never
  // reaches here: the runner keeps controller null for it.)
  run(home(null)); out.connected = panel();
  timeouts.splice(0).forEach((fn) => fn());
  out.gone = panel();
  // A device's home has no field, and a stray one is ignored.
  run(`update({ apps: [], join: [], tv: false, controller: { state: "looking", name: null } })`);
  out.deviceHome = panel();

  // A card is never covered: a joiner may use the Settings Bluetooth card to
  // pair a remote, and the panel must stay out of its way.
  run(home({ state: "looking", name: null }));
  run('open({ kind: "menu", title: "A card", items: [{ label: "Close", run: () => {} }], sel: 0 })');
  out.withCard = panel();
  run("close()");
  out.afterCard = panel();

  // The Store page keeps the home poll alive: its panel still follows a
  // pairing instead of freezing on the words it had when the page opened.
  run("polling = false; store = { apps: [], row: 0, col: 0, storeError: '' }");
  run(home({ state: "looking", name: null }));
  homeReply = { status: 200, body: { apps: [], join: [], watchers: [], tv: true, controller: null } };
  timeouts.length = 0;
  run("refresh()"); await tick(); await tick();
  out.storeConnected = panel();
  // The poll the refresh queued must not run later with the old answer and
  // overwrite the next scenario's state.
  homeReply = null;
  timeouts.splice(0).forEach((fn) => fn());
  out.storeGone = panel();
  run("store = null");

  // The wizard starts at the controller page when the TV had none before it
  // opened, shows the same words, and OK on it skips it.
  run("wizard = null; wizardDecided = false; wizardChecking = false; controller = null; " +
      "controllerSkipped = false; shared.tv = false");
  run(home({ state: "looking", name: null }));
  household = { status: 200, body: { wizard: true, watch: [], play: [] } };
  run("checkWizard()"); await tick(); await tick();
  out.wizStart = view();
  run('wizardInput("ok")');
  out.wizSkipped = view();

  // A wizard that opened before the home poll knew: the controller page is
  // taken as soon as it does, and the page advances by itself once a controller
  // arrives (after the same Connected), not back to it from the next page.
  run("wizard = null; wizardDecided = false; wizardChecking = false; controller = null; " +
      "controllerSkipped = false; shared.tv = false");
  run(`update({ apps: [], join: [], tv: false })`);
  run("checkWizard()"); await tick(); await tick();
  out.lateBefore = view();
  run(home({ state: "looking", name: null }));
  out.lateAfter = view();
  run(home(null));
  out.autoConnected = panel(); // hidden: the wizard's page is the panel
  out.autoConnectedPage = view();
  timeouts.splice(0).forEach((fn) => fn());
  out.autoAdvanced = view();
  run('wizardInput("ok")'); out.afterOk = view().page;
  run('wizardInput("back")'); out.afterBack = view().page;
  // Once a controller arrived the page is done: if the count drops to zero
  // again, Back from the next page must not land on it.
  run(home({ state: "looking", name: null }));
  run('wizardInput("back")'); out.backWithAgain = view().page;

  process.stdout.write(JSON.stringify(out));
})();
"""


@pytest.fixture(scope="module")
def seen():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    run = subprocess.run([node, "-e", HARNESS, str(SHELL_JS)],
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


LOOKING = ("No controller Put a controller, remote or keyboard in pairing mode. "
           "Couchdogs pairs it by itself.")
OFF = "No controller Plug in a controller or keyboard by USB."


def test_the_panel_says_the_words_for_each_state(seen):
    assert seen["looking"] == {"hidden": False, "words": LOOKING}
    assert seen["pairing"] == {"hidden": False, "words": "Pairing Pad..."}
    assert seen["off"] == {"hidden": False, "words": OFF}


def test_a_controller_arriving_says_connected_for_two_seconds_then_goes(seen):
    assert seen["connected"] == {"hidden": False, "words": "Connected"}
    assert seen["gone"] == {"hidden": True, "words": ""}


def test_a_device_home_never_shows_the_panel(seen):
    assert seen["deviceHome"] == {"hidden": True, "words": ""}


def test_an_open_card_is_never_covered_by_the_panel(seen):
    # A joiner uses the Settings Bluetooth card to pair a remote: the panel must
    # not sit over its list.
    assert seen["withCard"] == {"hidden": True, "words": ""}
    assert seen["afterCard"] == {"hidden": False, "words": LOOKING}


def test_the_store_page_still_follows_the_controller(seen):
    assert seen["storeConnected"] == {"hidden": False, "words": "Connected"}
    assert seen["storeGone"] == {"hidden": True, "words": ""}


def test_the_wizard_starts_at_controller_when_needed_and_ok_skips_it(seen):
    start = seen["wizStart"]
    assert start["page"] == "controller"
    assert start["title"] == "No controller"
    assert start["text"] == ("Put a controller, remote or keyboard in pairing mode. "
                             "Couchdogs pairs it by itself.")
    assert start["hints"] == [["ok", "Skip"]]
    assert seen["wizSkipped"]["page"] == "welcome"


def test_a_late_home_moves_the_wizard_to_the_controller_page(seen):
    assert seen["lateBefore"]["page"] == "welcome"
    assert seen["lateAfter"]["page"] == "controller"


def test_the_wizard_page_advances_by_itself_once_a_controller_arrives(seen):
    assert seen["autoConnected"]["hidden"] is True  # the page is the panel now
    assert seen["autoConnectedPage"]["page"] == "controller"
    assert seen["autoConnectedPage"]["title"] == "Connected"
    assert seen["autoAdvanced"]["page"] == "welcome"


def test_back_from_the_next_page_skips_the_controller_page(seen):
    assert seen["afterOk"] == "watch"
    assert seen["afterBack"] == "welcome"


def test_a_controller_come_and_gone_does_not_bring_the_page_back(seen):
    # The Connected timer moved the wizard on, so the page is done even if the
    # count drops to zero again (a USB pad replugged, a pad forgotten).
    assert seen["backWithAgain"] == "welcome"
