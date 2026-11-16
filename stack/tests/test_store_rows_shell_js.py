"""stack/shell/web/shell.js: the Store is one grid like the home.

The Watch/Play split (rows under headings) is kept behind STORE_BY_KIND and off
while the Store has only a handful of apps; recipes keep their kind. Off, the
pad must still reach every tile: Up/Down move a line (COLS tiles) within the
one row, Left/Right stay on their line.
"""
import json
import shutil
import subprocess

import pytest

from test_store_shell_js import HARNESS, SHELL_JS

PROBE = r"""
const probe = `
  (() => {
    const apps = [];
    for (let i = 0; i < 9; i++) {
      apps.push({ id: "a" + i, title: "A" + i, kind: i % 2 ? "play" : "watch", state: "install" });
    }
    store = { apps, row: 0, col: 0 };
    drawn = "";
    renderStore();
    const kids = document.getElementById("apps").kids;
    const at = () => [store.row, store.col];
    const out = { byKind: STORE_BY_KIND, rows: storeRows().length,
                  heads: kids.filter((k) => k.className === "srow").length,
                  tiles: kids.filter((k) => k.className.startsWith("tile")).length, cols: COLS };
    storeInput("down"); out.down = at();
    storeInput("down"); out.downAgain = at();
    storeInput("left"); out.left = at();
    storeInput("right"); out.right = at();
    storeInput("up"); out.up = at();
    store.col = COLS - 1; storeInput("right"); out.rightAtEnd = at();
    return out;
  })()
`;
process.stdout.write(JSON.stringify(vm.runInContext(probe, sandbox)));
"""


@pytest.fixture(scope="module")
def page():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    harness = HARNESS[:HARNESS.index("const probe")] + PROBE
    run = subprocess.run([node, "-e", harness, str(SHELL_JS)],
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_store_shows_one_row_without_headings(page):
    assert page["byKind"] is False
    assert page["rows"] == 1
    assert page["heads"] == 0
    assert page["tiles"] == 9


def test_up_down_move_a_line_within_the_row(page):
    cols = page["cols"]
    assert page["down"] == [0, cols]
    # The next line down would be past the last tile: stay put.
    assert page["downAgain"] == [0, cols]
    # Left at the start of a line stays: lines do not wrap.
    assert page["left"] == [0, cols]
    assert page["right"] == [0, cols + 1]
    assert page["up"] == [0, 1]


def test_right_does_not_wrap_to_the_next_line(page):
    cols = page["cols"]
    assert page["rightAtEnd"] == [0, cols - 1]
