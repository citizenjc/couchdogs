"""stack/shell/web/shell.js: a tap or click on a bottom hint is that key.

Touch and mouse users (ADR 0028) have no pad, so the hints at the bottom
("A Open", "menu Options", "B Back", ...) act like the key they show. The bar
sits above the card overlay, so this also works while a card is open. Run in
Node with a stub document, like the other shell.js tests.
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
function node(tag) {
  return { tag, className: "", textContent: "", kids: [], append(...k) { this.kids.push(...k); },
           remove() {}, onclick: null };
}
let clock = 1000000;
const sandbox = {
  console,
  Date: class extends Date { static now() { return clock; } },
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
  fetch: () => new Promise(() => {}),
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
sandbox.tick = (ms) => { clock += ms; };
const out = vm.runInContext(`
  (() => {
    const out = {};
    const pressed = [];
    const real = input;
    input = (a) => { pressed.push(a); };
    const labels = () => $("hints").kids.map((h) => h.kids[1].textContent);
    const click = (label) => $("hints").kids.find((h) => h.kids[1].textContent === label).onclick();
    apps = [{ id: "steam", title: "Steam" }];
    focus = 0; hinted = "";
    hints();
    out.home = labels();
    click("Open"); click("Options");
    card = { kind: "start", app: apps[0] }; hinted = "";
    hints();
    click("Cancel");
    card = { kind: "menu", items: [], sel: 0 }; hinted = "";
    hints();
    out.menu = labels();
    click("Close");
    out.pressed = pressed;
    input = real;
    return out;
  })()
`, sandbox);
process.stdout.write(JSON.stringify(out));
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


def test_each_hint_is_its_key(seen):
    assert seen["home"] == ["Open", "Options"]
    assert seen["menu"] == ["Select", "Close"]
    # Open = ok, Options = menu, the start card's Cancel = back, Close = back.
    assert seen["pressed"] == ["ok", "menu", "back", "back"]
