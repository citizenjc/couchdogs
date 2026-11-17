"""stack/shell/web/shell.js: the household's grouping, on the home and the Store.

Off by default (see test_store_rows_shell_js); this runs the page with it on
(the household's "Group apps by kind", ADR 0029), so both pages group alike:
Watch, then Play, each under its heading, then the Store, Join and Settings
tiles on a line of their own. Up/Down cross from one group to the next, keeping
the column where the next line is long enough.
"""
import json
import shutil
import subprocess

import pytest

from test_store_shell_js import HARNESS, SHELL_JS

PROBE = r"""
const probe = `
  (() => {
    prefs.groupByKind = true;
    const out = { on: prefs.groupByKind };
    // A group grid shows as "|" followed by its tiles.
    const names = () => document.getElementById("apps").kids
      .flatMap((k) => k.className === "ggrid" ? ["|", ...k.kids.map((t) => t.className)]
        : [k.className === "srow" ? "#" + k.textContent : k.className]);

    // The Store: 5 to watch, 4 to play (fewer than COLS each, one line each).
    const list = [];
    for (let i = 0; i < 9; i++) list.push({ id: "s" + i, title: "S" + i, kind: i < 5 ? "watch" : "play", state: "install" });
    store = { apps: list, row: 0, col: 0 };
    drawn = "";
    renderStore();
    out.storeHeads = names().filter((n) => n.startsWith("#"));
    const at = () => [store.row, store.col, storeCard().id];
    store.col = 4; storeInput("down"); out.downClamped = at();
    storeInput("down"); out.downAtEnd = at();
    store.col = 2; storeInput("up"); out.upSameCol = at();
    storeInput("up"); out.upAtTop = at();

    // The home: apps in the runner's order, Store and Join tiles last.
    apps = [{ id: "plex", title: "Plex", kind: "watch" }, { id: "es-de", title: "ES-DE", kind: "play" },
            { id: "yt", title: "YouTube", kind: "watch" }, { id: "store", title: "Store", store: true },
            { id: "join", title: "Join", join: true }];
    focus = 0;
    drawn = "";
    renderHome();
    out.home = names().map((n) => n.startsWith("tile") ? "tile" : n);
    out.homeClass = document.getElementById("apps").className;
    // The household switch alone redraws (nothing else changed).
    prefs.groupByKind = false; renderHome();
    out.offHome = names().map((n) => n.startsWith("tile") ? "tile" : n);
    prefs.groupByKind = true; renderHome();
    const id = () => apps[focus].id;
    move(1, 0); out.right = id();
    move(0, 1); out.downToPlay = id();
    move(0, 1); out.downToStore = id();
    move(1, 0); out.rightToJoin = id();
    move(0, -1); out.upFromJoin = id();
    move(0, -1); out.upToWatch = id();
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
    run = subprocess.run([node, "-e", harness, str(SHELL_JS)], capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_the_store_groups_under_watch_and_play(page):
    assert page["on"] is True
    assert page["storeHeads"] == ["#Watch", "#Play"]


def test_store_down_and_up_cross_groups(page):
    # From the 5th Watch tile down: Play has 4, so the last one.
    assert page["downClamped"] == [1, 3, "s8"]
    assert page["downAtEnd"] == [1, 3, "s8"]
    # Up keeps the column, then stops at the top.
    assert page["upSameCol"] == [0, 2, "s2"]
    assert page["upAtTop"] == [0, 2, "s2"]


def test_the_home_groups_with_the_same_switch(page):
    assert page["home"] == ["#Watch", "|", "tile", "tile", "#Play", "|", "tile", "|", "tile", "tile"]
    assert page["homeClass"] == "grouped"


def test_home_moves_follow_the_groups_not_the_list_order(page):
    # focus is an index into apps (runner order: plex, es-de, yt, ...), but
    # Right from Plex is YouTube, the next Watch tile.
    assert page["right"] == "yt"
    assert page["downToPlay"] == "es-de"
    assert page["downToStore"] == "store"
    assert page["rightToJoin"] == "join"
    assert page["upFromJoin"] == "es-de"
    assert page["upToWatch"] == "plex"


def test_turning_the_switch_redraws_the_home(page):
    assert page["offHome"] == ["tile"] * 5
