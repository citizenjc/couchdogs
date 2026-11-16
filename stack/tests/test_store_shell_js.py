"""stack/shell/web/shell.js: which cards offer Options > Uninstall (M7a).

The store page and the home's Options are the TV's only ways to take an app
off the box, so the cards that offer Options > Uninstall are worth a test. There is no DOM here, so
the page is run in Node with a stub document and its own functions are asked
directly (the suite already needs node for `node --check`).
"""
import json
import shutil
import subprocess

import pytest

from conftest import STACK

SHELL_JS = STACK / "shell" / "web" / "shell.js"

# Loads shell.js in a context with just enough document for it to run, then
# asks hints() and storeOptions() about one card of each state.
HARNESS = r"""
const fs = require("fs");
const vm = require("vm");

const stubs = new Map();
function stub(id) {
  if (!stubs.has(id)) {
    stubs.set(id, {
      id, textContent: "", className: "", kids: [], offsetWidth: 0,
      style: { setProperty() {} },
      append(...kids) { this.kids.push(...kids); },
      replaceChildren(...kids) { this.kids = kids; },
      querySelectorAll() { return []; },
      remove() {},
    });
  }
  return stubs.get(id);
}
function node() {
  return { className: "", textContent: "", append() {}, remove() {}, onclick: null };
}

const sandbox = {
  console,
  document: {
    getElementById: stub,
    documentElement: { style: { setProperty() {} } },
    addEventListener() {},
    createElement: node,
    createTextNode: (text) => ({ text }),
    querySelectorAll: () => [],
  },
  navigator: { getGamepads: () => [] },
  requestAnimationFrame() {},
  setInterval() { return 0; },
  setTimeout() { return 0; },
  clearTimeout() {},
  // The page polls on load; nothing in this test needs an answer.
  fetch: () => new Promise(() => {}),
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);

const probe = `
  (() => {
    const out = {};
    for (const state of ["install", "waiting", "installing", "update", "failed", "installed"]) {
      const app = { id: "x", title: "X", kind: "play", state, about: "About X", size: 6 * 1024 ** 3,
                    progress: { stage: "app", step: 2, steps: 5, line: "building" }, error: "one\\nlast line" };
      store = { apps: [app], row: 0, col: 0 };
      focusStoreApp("x");
      card = null;
      hinted = "";
      hints();
      const hintList = JSON.parse(hinted);
      card = null;
      storeOptions();
      const options = card && card.items ? card.items.map((item) => item.label) : null;
      const optionsSel = card ? card.sel : null;
      card = null;
      storePlay();
      out[state] = {
        hints: hintList.map(([key, label]) => key + ":" + label),
        items: options,
        sel: optionsSel,
        chip: chipText(app),
        page: pageView().title,
        detail: card && { title: card.title, text: card.text, meta: card.meta,
                          items: card.items.map((item) => item.label), sel: card.sel },
      };
    }
    const home = (running) => {
      shared = {};
      card = null;
      options({ id: "x", title: "X", running });
      return card ? card.items.map((item) => item.label) : null;
    };
    out.home = { idle: home(false), running: home(true) };
    store = null;
    out.home.page = pageView().title;
    card = null;
    options({ id: "x", title: "X", running: false });
    card.items.find((item) => item.label === "Uninstall").run();
    out.home.ask = { title: card.title, items: card.items.map((item) => item.label), sel: card.sel };
    return out;
  })()
`;
process.stdout.write(JSON.stringify(vm.runInContext(probe, sandbox)));
"""


@pytest.fixture(scope="module")
def offered(tmp_path_factory):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    run = subprocess.run([node, "-e", HARNESS, str(SHELL_JS)],
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


@pytest.mark.parametrize("state", ["installed", "update", "failed"])
def test_a_card_whose_image_is_here_offers_uninstall(offered, state):
    card = offered[state]
    # Options > Uninstall asks first, and starts on Keep.
    assert card["items"] == ["Uninstall", "Keep"]
    assert card["sel"] == 1
    assert "menu:Options" in card["hints"]


@pytest.mark.parametrize("state", ["install", "waiting", "installing"])
def test_a_card_that_has_no_image_to_remove_offers_no_options(offered, state):
    # install: nothing here. waiting/installing: a build is in flight, and the
    # runner refuses a Remove while it runs.
    assert offered[state]["items"] is None
    assert "menu:Options" not in offered[state]["hints"]


@pytest.mark.parametrize("state", ["install", "waiting", "installing", "update", "failed", "installed"])
def test_a_on_any_store_tile_opens_its_details_never_installs(offered, state):
    # One click never installs: A opens a card, the action is picked there.
    assert offered[state]["hints"][0] == "ok:Details"
    detail = offered[state]["detail"]
    assert detail["title"] == "X"
    assert detail["text"] == "About X"
    assert detail["meta"].startswith("about 6 GB")


@pytest.mark.parametrize("state,items,sel", [
    ("install", ["Install", "Close"], 0),
    ("update", ["Update", "Uninstall", "Close"], 0),
    ("failed", ["Retry", "Uninstall", "Close"], 0),
    ("installed", ["Uninstall", "Close"], 1),
    ("waiting", ["Close"], 0),
    ("installing", ["Close"], 0),
])
def test_the_details_card_offers_what_the_state_allows(offered, state, items, sel):
    assert offered[state]["detail"]["items"] == items
    assert offered[state]["detail"]["sel"] == sel


@pytest.mark.parametrize("state,chip", [
    ("install", ""), ("installed", "Installed"), ("update", "Update"),
    ("waiting", "Waiting"), ("installing", "40%"), ("failed", "Failed"),
])
def test_a_store_tile_has_a_chip_only_when_it_needs_a_look(offered, state, chip):
    # Installed says so (Running's colour); not installed has no chip.
    assert offered[state]["chip"] == chip


def test_the_details_card_shows_progress_and_the_last_log_line(offered):
    assert offered["installing"]["detail"]["meta"] == "about 6 GB · Installing 40% (building)"
    assert offered["failed"]["detail"]["meta"] == "about 6 GB · Failed: last line"


def test_home_options_offer_uninstall_on_an_app_that_is_not_running(offered):
    assert offered["home"]["idle"] == ["Open", "Uninstall"]
    # A running app has to be stopped first (the runner refuses anyway).
    assert offered["home"]["running"] == ["Resume", "Stop"]


def test_uninstall_from_home_asks_first_and_starts_on_keep(offered):
    ask = offered["home"]["ask"]
    assert ask["title"] == "Uninstall X?"
    assert ask["items"] == ["Uninstall", "Keep"]
    assert ask["sel"] == 1


def test_the_header_names_the_page(offered):
    assert offered["install"]["page"] == "Store"
    assert offered["home"]["page"] == "Home"


def test_an_installed_chip_has_the_running_colour():
    # No per-state background for "installed": it keeps the default badge colour.
    css = (SHELL_JS.parent / "shell.css").read_text()
    assert ".tile.installed .badge" not in css
    assert "installed::after" not in css
