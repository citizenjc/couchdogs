"""stack/shell/web/shell.js: the grid scrolls so the bottom bar stays on screen.

The Store's two rows were taller than the space above the bar and pushed it
off the TV. The page is now one screen tall and keepInView() scrolls the grid
to the focused tile. Run in Node with a stub document, like the Store tests.
"""
import json
import shutil
import subprocess

import pytest

from conftest import STACK

SHELL_JS = STACK / "shell" / "web" / "shell.js"
SHELL_CSS = STACK / "shell" / "web" / "shell.css"

# A grid 600 px tall: a heading (top 0, 40 tall), tiles of 300 px on lines at
# 50 and 380, a second heading at 710 and its tiles at 760. Pad is 3% of 1000.
HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const el = (cls, top, height) => ({ className: cls, offsetTop: top, offsetHeight: height,
  classList: { contains: (c) => cls.split(" ").includes(c) } });
const head1 = el("srow", 0, 40), head2 = el("srow", 710, 40);
const tiles = [el("tile", 50, 300), el("tile", 380, 300), el("tile", 760, 300)];
const box = {
  id: "apps", textContent: "", className: "", scrollTop: 0, clientHeight: 600,
  style: { setProperty() {} }, append() {}, replaceChildren() {},
  focused: null,
  querySelector(sel) { return sel === ".focus" ? this.focused : tiles[0]; },
  querySelectorAll(sel) { return sel === "h2.srow" ? [head1, head2] : []; },
};
const stubs = new Map([["apps", box]]);
function stub(id) {
  if (!stubs.has(id)) stubs.set(id, { id, textContent: "", className: "", style: { setProperty() {} },
    append() {}, replaceChildren() {}, querySelectorAll() { return []; }, remove() {} });
  return stubs.get(id);
}
const sandbox = {
  console, window: { innerHeight: 1000 },
  document: { getElementById: stub, documentElement: { style: { setProperty() {} } },
    addEventListener() {}, createElement: () => ({ append() {} }), querySelectorAll: () => [] },
  navigator: { getGamepads: () => [] },
  requestAnimationFrame() {}, setInterval() { return 0; }, setTimeout() { return 0; }, clearTimeout() {},
  fetch: () => new Promise(() => {}),
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
const out = {};
const at = (i, from) => { box.scrollTop = from; box.focused = tiles[i]; vm.runInContext("keepInView()", sandbox); return box.scrollTop; };
out.first = at(0, 200);
out.second_line_down = at(1, 0);
out.second_line_stays = at(1, 110);
out.under_second_heading = at(2, 110);
out.back_up = at(1, 490);
box.focused = null; box.scrollTop = 300; vm.runInContext("keepInView()", sandbox); out.none = box.scrollTop;
process.stdout.write(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def scrolled():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    run = subprocess.run([node, "-e", HARNESS, str(SHELL_JS)], capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_the_first_tile_scrolls_to_the_very_top(scrolled):
    assert scrolled["first"] == 0


def test_a_tile_below_the_view_scrolls_just_enough_to_show_it(scrolled):
    # bottom 380 + 300 + pad 30 = 710, minus the 600 tall box
    assert scrolled["second_line_down"] == 110


def test_a_tile_already_in_view_does_not_move_the_grid(scrolled):
    assert scrolled["second_line_stays"] == 110


def test_a_first_line_tile_brings_its_heading_along(scrolled):
    # the tile's bottom 760 + 300 + 30 = 1090 needs 490; the heading at 710 is then in view
    assert scrolled["under_second_heading"] == 490


def test_going_back_up_shows_the_tile_with_its_pad(scrolled):
    assert scrolled["back_up"] == 350


def test_no_focus_goes_back_to_the_top(scrolled):
    assert scrolled["none"] == 0


def test_the_page_is_one_screen_and_only_the_grid_scrolls():
    css = SHELL_CSS.read_text()
    body = css[css.index("body { margin: 0;"):].split("}", 1)[0]
    assert "height: 100vh" in body and "min-height: 100vh" not in body and "overflow: hidden" in body
    main = css[css.index("main {"):].split("}", 1)[0]
    assert "min-height: 0" in main and "overflow: hidden" in main and "position: relative" in main
