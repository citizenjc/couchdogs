"""stack/shell/web/shell.js: the header's inputs indicator and the wizard's controller page.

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

// The header's inputs, one entry per drawn input.
function indicator() {
  return elm("inputs").kids.map((item) => {
    const find = (cls) => item.kids.find((k) => (k.className || "").split(" ").includes(cls));
    const battery = find("battery");
    const words = find("words");
    const player = find("player");
    return {
      cls: item.className, glyph: find("glyph").src,
      player: player ? player.textContent : null,
      bars: battery ? battery.kids.filter((k) => k.className === "cell on").length : null,
      low: battery ? battery.className.includes("low") : null,
      bolt: Boolean(find("bolt")),
      words: words ? words.textContent : null,
    };
  });
}
function view() { return JSON.parse(run("JSON.stringify(wizardView())")); }
function home(controller, tv) {
  return `update({ apps: [], join: [], watchers: [], tv: ${tv !== false},
                  controller: ${JSON.stringify(controller)} })`;
}

(async () => {
  // The TV's home with no controller: a dim pad and what auto-pair does.
  run(home({ state: "looking", name: null })); out.looking = indicator();
  run(home({ state: "pairing", name: "Pad" })); out.pairing = indicator();
  run(home({ state: "off", name: null })); out.off = indicator();

  // A controller arrives: the dim pad loses its words for the 2 s, then goes.
  run(home(null)); out.connected = indicator();
  timeouts.splice(0).forEach((fn) => fn());
  out.gone = indicator();

  // The inputs playing here: glyphs, player numbers, batteries.
  run(`update({ apps: [], join: [], watchers: [], tv: true, controller: null, inputs: [
        { kind: "pad", player: 1, battery: 80, charging: false },
        { kind: "pad", player: 2, battery: 10, charging: true },
        { kind: "pad", player: 3, battery: null, charging: false },
        { kind: "remote", player: null, battery: 0, charging: false },
        { kind: "keyboard", player: null, battery: null, charging: false },
        { kind: "toaster", player: null, battery: null, charging: false },
        null ] })`);
  out.inputs = indicator();

  // A device's home shows its own inputs and never the TV's dim pad.
  run(`update({ apps: [], join: [], tv: false, controller: { state: "looking", name: null } })`);
  out.deviceEmpty = indicator();
  run(`update({ apps: [], join: [], tv: false, inputs: [{ kind: "pad", player: 1 }] })`);
  out.devicePad = indicator();

  // An open card leaves the header alone.
  run(home({ state: "looking", name: null }));
  run('open({ kind: "menu", title: "A card", items: [{ label: "Close", run: () => {} }], sel: 0 })');
  out.withCard = indicator();
  run("close()");

  // The Store page keeps the home poll alive: the header still follows a
  // pairing instead of freezing on what it showed when the page opened.
  run("polling = false; store = { apps: [], row: 0, col: 0, storeError: '' }");
  run(home({ state: "looking", name: null }));
  homeReply = { status: 200, body: { apps: [], join: [], watchers: [], tv: true, controller: null,
                                     inputs: [{ kind: "pad", player: 1, battery: null, charging: false }] } };
  timeouts.length = 0;
  run("refresh()"); await tick(); await tick();
  out.storePad = indicator();
  // The poll the refresh queued must not run later with the old answer and
  // overwrite the next scenario's state.
  homeReply = null;
  timeouts.splice(0).forEach((fn) => fn());
  run("store = null; inputs = []");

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


def dim(words):
    return [{"cls": "input pad none", "glyph": "icons/input-pad.svg", "player": None, "bars": None,
             "low": None, "bolt": False, "words": words}]


def item(kind, player=None, bars=None, low=None, bolt=False):
    return {"cls": "input " + kind, "glyph": f"icons/input-{kind}.svg", "player": player,
            "bars": bars, "low": low, "bolt": bolt, "words": None}


def test_the_tv_with_nothing_shows_a_dim_pad_and_what_auto_pair_does(seen):
    assert seen["looking"] == dim("Pair a controller")
    assert seen["pairing"] == dim("Pairing Pad\u2026")
    assert seen["off"] == dim("Plug in a controller")


def test_a_controller_arriving_drops_the_words_then_the_dim_pad(seen):
    assert seen["connected"] == dim(None)
    assert seen["gone"] == []


def test_each_input_gets_its_glyph_player_and_battery(seen):
    assert seen["inputs"] == [
        item("pad", "1", bars=4, low=False),
        item("pad", "2", bars=1, low=True, bolt=True),
        item("pad", "3"),
        item("remote", bars=1, low=True),  # an empty battery still shows one bar
        item("keyboard"),
        item("pad"),  # an unknown kind draws as a pad
    ]


def test_a_device_home_shows_its_own_inputs_never_the_dim_pad(seen):
    assert seen["deviceEmpty"] == []
    assert seen["devicePad"] == [item("pad", "1")]


def test_an_open_card_leaves_the_header_alone(seen):
    assert seen["withCard"] == dim("Pair a controller")


def test_the_store_page_still_follows_the_inputs(seen):
    assert seen["storePad"] == [item("pad", "1")]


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
