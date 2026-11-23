"""stack/shell/web/shell.js: the Bluetooth card in Settings (ADR 0038 part 2).

The row opens a card that asks the runner to look, lists paired devices and
the pads, remotes and keyboards in pairing mode, pairs with A and forgets after
a confirm. The harness's fetch never answers, so the probe hands the card the
runner's answers itself (btDraw), as the poll would.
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
    const kids = () => document.getElementById("apps").kids;
    const rowsNow = () => kids().slice(1).map((k) => k.kids[0].textContent);
    const labels = () => card ? card.items.map((i) => i.label) : null;
    const notes = () => card ? card.items.map((i) => i.note || "") : null;
    const posts = () => calls.filter(([path]) => path === "/api/bluetooth").map(([, body]) => body);
    const HOME = { apps: [], errors: [], join: [], tv: true, joinable: true,
                   settings: { group_by_kind: false, clock: "24h" },
                   about: { version: "v0.3.0", web: { port: 8970, address: null } } };

    update(HOME);
    openSettings();
    out.rows = rowsNow();
    const rowOf = (key) => settingsRows().findIndex((r) => r.key === key);

    // A on the row asks the runner to look; the card opens from its answer.
    calls.length = 0;
    settingsPage.row = rowOf("bluetooth");
    settingsPlay();
    out.ask = { card: card, posts: posts() };

    open({ kind: "menu", bt: { scanned: Date.now() }, title: "Bluetooth", text: "", items: [], sel: 0 });
    btDraw({ available: true, scanning: true, devices: [] });
    out.empty = labels();

    const PAD = { address: "AA:BB:CC:DD:EE:01", name: "Pad", kind: "pad", paired: true, connected: true, state: null };
    const REMOTE = { address: "AA:BB:CC:DD:EE:02", name: "Remote", kind: "remote", paired: false, connected: false, state: null };
    const KEYS = { address: "AA:BB:CC:DD:EE:03", name: "Keys", kind: "keyboard", paired: false, connected: false,
                   state: "it wants a code typed on it" };
    btDraw({ available: true, scanning: true, devices: [PAD, REMOTE, KEYS] });
    out.list = { labels: labels(), notes: notes() };

    // The selection follows the device when rows come and go.
    card.sel = 1;
    btDraw({ available: true, scanning: true, devices: [REMOTE, KEYS] });
    out.kept = card.items[card.sel].label;

    // A on an unpaired device pairs it; the card stays open.
    calls.length = 0;
    card.items[card.sel].run();
    out.pair = { posts: posts(), title: card.title };
    btDraw({ available: true, scanning: true, devices: [Object.assign({}, REMOTE, { state: "pairing" })] });
    out.pairing = notes()[0];

    // A on a paired device asks first, starting on Keep.
    btDraw({ available: true, scanning: true, devices: [PAD] });
    card.items[0].run();
    out.forget = { title: card.title, labels: labels(), sel: card.sel };
    calls.length = 0;
    card.items[0].run();
    out.forgetPosts = posts();

    // A device BlueZ has no name for shows the kind, never its address.
    open({ kind: "menu", bt: { scanned: Date.now() }, title: "Bluetooth", text: "", items: [], sel: 0 });
    btDraw({ available: true, scanning: true, devices: [Object.assign({}, PAD, { name: null })] });
    out.nameless = labels();

    // No adapter: the runner's words, and Close.
    close();
    open({ kind: "menu", bt: { scanned: Date.now() }, title: "Bluetooth", text: "", items: [], sel: 0 });
    btDraw({ available: false, problem: "no Bluetooth on this machine", scanning: false, devices: [] });
    out.none = labels();
    close();
    closeSettings();

    // A runner from before ADR 0029 has no household rows: no Bluetooth row.
    update({ apps: [], errors: [], join: [] });
    openSettings();
    out.oldRows = rowsNow();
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


def test_settings_has_a_bluetooth_row_after_controls(page):
    rows = page["rows"]
    assert "Bluetooth" in rows
    assert rows.index("Bluetooth") == rows.index("Controls") + 1
    assert "Bluetooth" not in page["oldRows"]


def test_the_row_asks_the_runner_to_look_before_the_card_opens(page):
    assert page["ask"]["card"] is None
    assert page["ask"]["posts"] == [{"op": "scan"}]


def test_the_card_lists_devices_with_what_a_does(page):
    assert page["empty"] == ["Looking for devices...", "Close"]
    assert page["list"]["labels"] == ["Pad", "Remote", "Keys", "Close"]
    assert page["list"]["notes"][:3] == [
        "Controller, connected. A to forget",
        "Remote. A to pair",
        "Could not pair: it wants a code typed on it. A to try again",
    ]


def test_the_selection_stays_on_the_same_device(page):
    assert page["kept"] == "Remote"


def test_a_device_without_a_name_shows_its_kind_not_its_address(page):
    assert page["nameless"] == ["Controller", "Close"]


def test_a_pairs_and_the_card_stays(page):
    assert page["pair"]["posts"] == [{"op": "pair", "address": "AA:BB:CC:DD:EE:02"}]
    assert page["pair"]["title"] == "Bluetooth"
    assert page["pairing"] == "Remote, pairing..."


def test_forget_asks_first_and_starts_on_keep(page):
    assert page["forget"]["title"] == "Forget Pad?"
    assert page["forget"]["labels"] == ["Forget", "Keep"]
    assert page["forget"]["sel"] == 1
    assert page["forgetPosts"] == [{"op": "forget", "address": "AA:BB:CC:DD:EE:01"}]


def test_no_adapter_says_so(page):
    assert page["none"] == ["no Bluetooth on this machine", "Close"]
