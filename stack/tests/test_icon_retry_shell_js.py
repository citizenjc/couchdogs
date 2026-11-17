"""stack/shell/web/shell.js: a failed app icon is asked for again.

Servo keeps a failed image for the life of the kiosk and never asks for the
same URL again, so after a runner restart the handheld kept showing tiles
without icons. The page retries a failed icon under a new URL, at most once per
ICON_RETRY_MS, and redraws for it. Run in Node with a stub document, like the
other shell.js tests.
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
    const icon = () => $("apps").kids[0].kids.find((k) => k.tag === "img");
    apps = [{ id: "steam", title: "Steam", icon: "/api/store/icon/steam" }];
    focus = 0; drawn = "";
    renderHome();
    const first = icon();
    out.first = first.src;
    first.onerror();
    renderHome();
    out.retry = icon().src;
    out.redrawn = icon() !== first;
    const second = icon();
    second.onerror();
    renderHome();
    out.sameWindow = icon() === second || !icon();
    tick(ICON_RETRY_MS);
    renderHome();
    out.later = icon().src;
    icon().onload();
    renderHome();
    out.loaded = icon().src;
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


def test_a_failed_icon_is_redrawn_under_a_new_url(seen):
    assert seen["first"] == "/api/store/icon/steam"
    assert seen["redrawn"]
    assert seen["retry"].startswith("/api/store/icon/steam?retry=")


def test_a_second_failure_waits_for_the_next_window(seen):
    # No redraw (and no request) until ICON_RETRY_MS has passed.
    assert seen["sameWindow"]
    assert seen["later"] != seen["retry"]
    assert seen["later"].startswith("/api/store/icon/steam?retry=")


def test_a_loaded_icon_goes_back_to_its_plain_url(seen):
    # Not a cache hit for the browser, but no retry token for ever after.
    assert seen["loaded"] == "/api/store/icon/steam"
