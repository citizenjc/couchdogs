"""stack/shell/web/shell.js: which store cards offer Options > Remove (M7a).

The store page is the TV's only way to take an app off the box, so the set of
states that offer Options > Remove is worth a test. There is no DOM here, so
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
      store = { apps: [{ id: "x", title: "X", kind: "play", state }], row: 1, col: 0 };
      card = null;
      hinted = "";
      hints();
      const hintList = JSON.parse(hinted);
      card = null;
      storeOptions();
      out[state] = {
        hints: hintList.map(([key, label]) => key + ":" + label),
        items: card && card.items ? card.items.map((item) => item.label) : null,
        sel: card ? card.sel : null,
      };
    }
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
def test_a_card_whose_image_is_here_offers_remove(offered, state):
    card = offered[state]
    # Options > Remove asks first, and starts on Keep.
    assert card["items"] == ["Remove", "Keep"]
    assert card["sel"] == 1
    assert "menu:Options" in card["hints"]


@pytest.mark.parametrize("state", ["install", "waiting", "installing"])
def test_a_card_that_has_no_image_to_remove_offers_no_options(offered, state):
    # install: nothing here. waiting/installing: a build is in flight, and the
    # runner refuses a Remove while it runs.
    assert offered[state]["items"] is None
    assert "menu:Options" not in offered[state]["hints"]


def test_update_and_failed_still_offer_their_own_action(offered):
    # A has to stay Update/Retry on those cards; Options is the extra.
    assert "ok:Update" in offered["update"]["hints"]
    assert "ok:Retry" in offered["failed"]["hints"]
