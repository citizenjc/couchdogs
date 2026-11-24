"""stack/shell/web/shell.js: a frozen app's tile says "Paused" (ADR 0037).

The runner freezes an app nobody can see but keeps it running, so the home
must not say "Running" for it: the badge is the only place the household sees
the difference, and pressing it opens the app where it was.
"""
import json
import shutil
import subprocess

import pytest

from test_store_shell_js import HARNESS, SHELL_JS

PROBE = r"""
const probe = `
  (() => {
    const out = {};
    const badge = (tile) => {
      const found = (tile.kids || []).find((k) => k.className === "badge");
      return found ? found.textContent : null;
    };
    apps = [{ id: "tube", title: "YouTube", running: true, paused: true },
            { id: "plex", title: "Plex", running: true },
            { id: "es-de", title: "EmulationStation", running: false }];
    focus = 0;
    drawn = "";
    renderHome();
    out.badges = document.getElementById("apps").kids.map(badge);
    // The poll redraws when only the frozen state changed.
    apps[1].paused = true;
    renderHome();
    out.afterWake = document.getElementById("apps").kids.map(badge);
    // An app running on another screen says where (ADR 0027), by that
    // screen's name, and is redrawn when the name arrives.
    apps = [{ id: "tube", title: "YouTube", running: false, on: "tv" },
            { id: "plex", title: "Plex", running: false, on: "d0123456789ab" }];
    shared.names = {};
    renderHome();
    out.onBefore = document.getElementById("apps").kids.map(badge);
    shared.names = { tv: "the TV", d0123456789ab: "Laptop" };
    renderHome();
    out.onAfter = document.getElementById("apps").kids.map(badge);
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


def test_a_frozen_app_says_paused_and_a_running_one_running(page):
    assert page["badges"] == ["Paused", "Running", None]


def test_the_tile_is_redrawn_when_the_app_freezes(page):
    assert page["afterWake"] == ["Paused", "Paused", None]


def test_an_app_on_another_screen_says_where(page):
    assert page["onBefore"] == ["On the TV", "On another screen"]
    assert page["onAfter"] == ["On the TV", "On Laptop"]
