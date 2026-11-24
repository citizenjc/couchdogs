"""stack/shell/web/shell.js: the header's eye says who watches this screen.

While another screen watches this one, the header's `#with` slot shows an eye
and the count. A click or tap opens the Join page on its "Watching your
screen" row, where Stop sharing is. A pad never lands on it (the Join tile is
the pad's way there), and a card stays modal: the eye does nothing under one.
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
    const slot = () => document.getElementById("with");
    const look = () => ({ cls: slot().className,
                          kids: slot().kids.map((k) => k.src || k.textContent),
                          clickable: typeof slot().onclick === "function" });
    const TV = { screen: "tv", title: "The TV", front_title: null, away_minutes: null };
    const home = (over) => ({ apps: [{ id: "es-de", title: "EmulationStation", running: false }],
                              errors: [], join: [TV], joinable: true,
                              settings: { group_by_kind: false, clock: "24h" }, ...over });

    update(home({ watchers: [{ screen: "d1", title: "Handheld" }, { screen: "d2", title: "Phone" }] }));
    out.watched = look();

    card = { kind: "message", title: "x", items: [] };   // a card is modal
    slot().onclick();
    out.underCard = joinPage === null || joinPage === undefined;
    card = null;

    slot().onclick();
    const groups = joinGroups();
    out.opened = { row: joinPage.row, col: joinPage.col, kind: groups[joinPage.row].kind };

    update(home({ watchers: [] }));
    out.alone = look();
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


def test_the_header_shows_an_eye_and_the_count(page):
    assert page["watched"] == {"cls": "watched", "kids": ["icons/header-eye.svg", "2"], "clickable": True}


def test_the_eye_does_nothing_under_a_card(page):
    assert page["underCard"] is True


def test_the_eye_opens_the_join_page_on_who_watches(page):
    assert page["opened"] == {"row": 1, "col": 0, "kind": "watchers"}


def test_nobody_watching_leaves_the_slot_empty(page):
    assert page["alone"] == {"cls": "", "kids": [], "clickable": False}
