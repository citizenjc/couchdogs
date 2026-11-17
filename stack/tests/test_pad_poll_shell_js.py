"""stack/shell/web/shell.js: one press is one move, with any number of pads.

Servo 0.8 gives every pad in navigator.getGamepads() the index 0. The page
used to remember held buttons per pad.index, so with two pads one pad's "not
pressed" cleared the other's press in the same poll and the press fired again
on every frame: one tap ran across the whole row (seen on the handheld once its
shell held a pad left from an earlier session). The page now reads all pads as
one. Run in Node with a stub document, like the other shell.js tests.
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
function stub(id) {
  return { id, textContent: "", className: "", kids: [], offsetWidth: 0, style: { setProperty() {} },
           append() {}, replaceChildren() {}, querySelectorAll() { return []; }, remove() {} };
}
let pads = [];
const sandbox = {
  console,
  document: {
    getElementById: stub,
    documentElement: { style: { setProperty() {} } },
    addEventListener() {},
    createElement: (tag) => ({ tag, kids: [], append() {}, remove() {} }),
    createTextNode: (text) => ({ text }),
    querySelectorAll: () => [],
  },
  navigator: { getGamepads: () => pads },
  requestAnimationFrame() {},
  setInterval() { return 0; },
  setTimeout() { return 0; },
  clearTimeout() {},
  fetch: () => new Promise(() => {}),
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
const moves = [];
sandbox.input = (action) => moves.push(action);
// A Servo pad: index 0 whatever its slot, standard buttons, sticks at rest.
function pad(pressedButton) {
  const buttons = Array.from({ length: 17 }, (_, i) => ({ pressed: i === pressedButton }));
  return { index: 0, buttons, axes: [0, 0, 0, 0] };
}
// Frames every 16 ms from `t`; `press(t)` says which pad list the page sees.
function run(from, ms, list) {
  for (let t = from; t < from + ms; t += 16) { pads = list(t); sandbox.poll(t); }
  return from + ms;
}
const out = {};
let t = 1000;
// Two pads, the second taps Right for 100 ms.
moves.length = 0;
t = run(t, 100, () => [pad(-1), pad(15)]);
t = run(t, 300, () => [pad(-1), pad(-1)]);
out.tapSecondOfTwo = moves.slice();
// Three pads, the first taps Left.
moves.length = 0;
t = run(t, 100, () => [pad(14), pad(-1), pad(-1)]);
t = run(t, 300, () => [pad(-1), pad(-1), pad(-1)]);
out.tapFirstOfThree = moves.slice();
// Two pads hold A together: one press, A does not repeat.
moves.length = 0;
t = run(t, 1000, () => [pad(0), pad(0)]);
t = run(t, 300, () => [pad(-1), pad(-1)]);
out.bothHoldA = moves.slice();
// Held Right still repeats: first at 400 ms, then every 120 ms.
moves.length = 0;
t = run(t, 1000, () => [pad(-1), pad(15)]);
t = run(t, 300, () => [pad(-1), pad(-1)]);
out.holdRight = moves.length;
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def page():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    run = subprocess.run([node, "-e", HARNESS, str(SHELL_JS)],
                         capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout.strip().splitlines()[-1])


def test_a_tap_on_the_second_pad_moves_once(page):
    assert page["tapSecondOfTwo"] == ["right"]


def test_a_tap_on_the_first_of_three_pads_moves_once(page):
    assert page["tapFirstOfThree"] == ["left"]


def test_two_pads_holding_a_press_it_once(page):
    assert page["bothHoldA"] == ["ok"]


def test_a_held_direction_still_repeats(page):
    # 1 s held: the press, then repeats at 400, 520, 640, 760, 880 ms.
    assert page["holdRight"] == 6
