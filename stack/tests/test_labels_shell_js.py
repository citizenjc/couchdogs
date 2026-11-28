"""stack/shell/web/shell.js: button labels follow the controller family (ADR 0046).

Couchdogs maps pads by position, so the bottom face button is always OK and the
right one Back; only the printed names change with the pad. Automatic follows
the lowest-numbered pad on the screen, and Settings > Controls (ADR 0046
amendment) holds the choice that overrides a pad reporting the wrong maker. There is no DOM here, so the page runs in
Node with the Join test's harness.
"""
import json
import shutil
import subprocess

import pytest

from test_join_shell_js import HARNESS, SHELL_JS

PROBE = r"""
const probe = `
  (() => {
    const out = {};
    const home = (extra) => ({ apps: [{ id: "es-de", title: "EmulationStation", running: false }],
                               errors: [], join: [], tv: true, joinable: true,
                               settings: { group_by_kind: false, clock: "24h" },
                               about: { version: "v0.3.0", web: { port: 8970, address: null } },
                               ...extra });
    // The bottom bar's chips: each hint's key parts, then its words. A glyph is
    // its icon file, so the test can name it. Every key state is visited, so
    // all five chip kinds (OK, Back, cancel, alt, menu) are seen.
    const hintRows = () => {
      hinted = "";
      hints();
      return document.getElementById("hints").kids.map((hint) => [
        hint.kids[0].kids.filter((k) => k.className !== "or").map((k) => k.src
          ? "icon:" + k.src.split("/").pop()
          : k.className === "menu" ? "menu" : k.text),
        hint.kids[1].textContent,
      ]);
    };
    const allHints = () => {
      const rows = hintRows();                       // OK and Options (menu)
      open({ kind: "start" }); rows.push(...hintRows()); close();  // Cancel
      open({ kind: "code" }); rows.push(...hintRows()); close();   // Close and alt
      return rows;
    };
    const gestures = () => { openControls(); const g = card.gestures.slice(); close(); return g; };

    // No pad: Automatic is Xbox, the old look.
    update(home({ inputs: [] }));
    prefs.buttonLabels = "auto";
    out.nopad = { family: padFamily(), hints: allHints() };

    // The household's pick wins over the pads in its hands.
    prefs.buttonLabels = "playstation";
    out.playstation = { family: padFamily(), hints: allHints(), gestures: gestures() };
    prefs.buttonLabels = "nintendo";
    out.nintendo = { family: padFamily(), hints: allHints(), gestures: gestures() };
    prefs.buttonLabels = "xbox";
    out.xbox = { family: padFamily(), hints: allHints(), gestures: gestures() };
    prefs.buttonLabels = "auto";

    // Automatic takes the lowest-numbered pad on this screen; a keyboard or
    // remote in the same list has no number and is ignored.
    update(home({ inputs: [
      { kind: "keyboard", player: null, battery: null, charging: false },
      { kind: "pad", player: 3, battery: null, charging: false, family: "playstation" },
      { kind: "pad", player: 1, battery: null, charging: false, family: "nintendo" },
    ] }));
    out.autoLowest = { family: padFamily(), hints: hintRows() };
    // A pad from an older padd has no family: Xbox.
    update(home({ inputs: [{ kind: "pad", player: 2, battery: null, charging: false }] }));
    out.autoOld = padFamily();

    // Settings: Household has one Controls row (the old Button labels row is
    // gone), its value is the family in use, and choosing a chip inside posts
    // that family. The choice starts on the one in use.
    update(home({ settings: { group_by_kind: false, clock: "24h", button_labels: "auto" } }));
    openSettings();
    const row = (key) => settingsRows().findIndex((r) => r.key === key);
    out.controlsRow = settingsRows().find((r) => r.key === "controls");
    out.controlsValue = settingsRows()[row("controls")].value;
    out.labelsRow = settingsRows().find((r) => r.key === "labels") || null;
    settingsPage.row = row("controls");
    settingsPlay();
    out.opened = { kind: card.kind, pick: card.pick, sel: card.sel,
                   chips: card.chips.map((chip) => chip.textContent) };
    calls.length = 0;
    const posts = [];
    for (const index of [1, 2, 3, 0]) {
      card.sel = index;
      lastPress = { action: "", at: 0 };
      input("ok");
      posts.push(calls.filter(([path]) => path === "/api/settings").map(([, body]) => body).pop());
    }
    out.cycle = posts;
    out.values = ["auto", "xbox", "playstation", "nintendo"]
      .map((label) => BUTTON_LABEL_NAMES[label]);
    closeSettings();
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


def test_no_pad_is_automatic_xbox(page):
    assert page["nopad"] == {"family": "xbox", "hints": [
        [["A", "OK"], "Open"], [["menu"], "Options"], [["Guide", "Back"], "Cancel"],
        [["A", "OK"], "Close"], [["X"], "Sign out every browser"], [["B", "Back"], "Close"]]}
    # The App's own letters are not a pad: only the pad chips change.
    assert page["autoOld"] == "xbox"


def test_playstation_uses_its_glyphs_and_its_names(page):
    assert page["playstation"]["family"] == "playstation"
    assert page["playstation"]["hints"] == [
        [["icon:ps-cross.svg", "OK"], "Open"], [["Options"], "Options"],
        [["PS", "Back"], "Cancel"], [["icon:ps-cross.svg", "OK"], "Close"],
        [["icon:ps-square.svg"], "Sign out every browser"],
        [["icon:ps-circle.svg", "Back"], "Close"]]
    gestures = page["playstation"]["gestures"]
    assert gestures[0][0] == ["PS"] and "same as PS" in gestures[1][1]
    assert gestures[3][0] == ["@ps-cross", "@ps-circle"]
    assert gestures[4][0] == ["Options"]


def test_nintendo_uses_the_printed_letters_and_its_marks(page):
    # The Switch Pro's bottom face button is printed B (OK) and the right one A
    # (Back); Home and minus/plus sit where Guide/View do on Xbox.
    assert page["nintendo"]["family"] == "nintendo"
    assert page["nintendo"]["hints"] == [
        [["B", "OK"], "Open"], [["icon:pad-plus.svg"], "Options"], [["Home", "Back"], "Cancel"],
        [["B", "OK"], "Close"], [["Y"], "Sign out every browser"], [["A", "Back"], "Close"]]
    gestures = page["nintendo"]["gestures"]
    assert gestures[0][0] == ["Home"] and "same as Home" in gestures[1][1]
    assert gestures[1][0] == ["@pad-minus"] and gestures[3][0] == ["B", "A"]
    assert gestures[4][0] == ["@pad-plus"]


def test_xbox_keeps_the_old_labels_with_the_current_names(page):
    assert page["xbox"]["family"] == "xbox"
    assert page["xbox"]["hints"] == page["nopad"]["hints"]
    assert page["xbox"]["gestures"][1][0] == ["View"]
    assert page["xbox"]["gestures"][4][0] == ["Menu"]


def test_automatic_picks_the_lowest_numbered_pad(page):
    assert page["autoLowest"]["family"] == "nintendo"
    assert page["autoLowest"]["hints"] == [[["B", "OK"], "Open"], [["icon:pad-plus.svg"], "Options"]]


def test_controls_holds_the_button_labels_choice(page):
    # The owner expected to change the scheme in Controls, so the separate
    # Button labels row is gone and the choice is the first thing in Controls.
    assert page["labelsRow"] is None
    # Its value is the label in use, not the pick's name: Automatic with no
    # pad is Xbox, which is what the row says (the old row said Automatic).
    assert page["controlsRow"] == {"key": "controls", "label": "Controls",
                                   "value": "Xbox", "more": True}
    assert page["controlsValue"] == "Xbox"
    assert page["opened"] == {"kind": "controls", "pick": 0, "sel": 0,
                              "chips": ["Automatic", "Xbox", "PlayStation", "Nintendo"]}
    assert page["cycle"] == [{"button_labels": "xbox"}, {"button_labels": "playstation"},
                             {"button_labels": "nintendo"}, {"button_labels": "auto"}]
    assert page["values"] == ["Automatic", "Xbox", "PlayStation", "Nintendo"]
