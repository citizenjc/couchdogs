"""stack/shell/web/shell.js: the Bluetooth card in Settings (ADR 0038 part 2).

The TV's row opens a card that asks the runner to look and lists devices in
sections (Connected, Paired, Nearby; the heads take no focus), each with its
kind glyph and battery. A pairs a nearby device; on a paired one it opens
Disconnect / Forget / Close, and Forget asks first with Keep focused. The
harness's fetch never answers, so the probe hands the card the runner's
answers itself (btDraw), as the poll would.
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
    const rowsNow = () => {
      const out = [];
      const walk = (n) => {
        if ((n.className || "").startsWith("wrow")) out.push(n.kids[0].textContent);
        else (n.kids || []).forEach(walk);
      };
      kids().forEach(walk);
      return out;
    };
    const labels = () => card ? card.items.map((i) => i.label) : null;
    const notes = () => card ? card.items.map((i) => i.note || "") : null;
    const posts = () => calls.filter(([path]) => path === "/api/bluetooth").map(([, body]) => body);
    const HOME = { apps: [], errors: [], join: [], tv: true, joinable: true,
                   settings: { group_by_kind: false, clock: "24h" },
                   about: { version: "v0.3.0", web: { port: 8970, address: null } } };
    const fresh = () => {
      close();
      open({ kind: "menu", bt: { scanned: Date.now() }, title: "Bluetooth", text: "", items: [], sel: 0 });
    };

    update(HOME);
    openSettings();
    out.rows = rowsNow();
    const rowOf = (key) => settingsRows().findIndex((r) => r.key === key);

    // A on the row asks the runner to look; the card opens from its answer.
    calls.length = 0;
    settingsPage.row = rowOf("bluetooth");
    settingsPlay();
    out.ask = { card: card, posts: posts() };

    fresh();
    btDraw({ available: true, scanning: true, devices: [] });
    out.empty = labels();
    out.searching = document.getElementById("btline").textContent;
    btDraw({ available: true, scanning: false, devices: [] });
    out.idle = document.getElementById("btline").textContent;

    const PAD = { address: "AA:BB:CC:DD:EE:01", name: "Pad", kind: "pad", paired: true, connected: true,
                  battery: 80, state: null };
    const ASLEEP = { address: "AA:BB:CC:DD:EE:04", name: "Old pad", kind: "pad", paired: true, connected: false,
                     battery: null, state: null };
    const REMOTE = { address: "AA:BB:CC:DD:EE:02", name: "Remote", kind: "remote", paired: false, connected: false,
                     state: null };
    const KEYS = { address: "AA:BB:CC:DD:EE:03", name: "Keys", kind: "keyboard", paired: false, connected: false,
                   state: "it wants a code typed on it" };
    btDraw({ available: true, scanning: true, devices: [PAD, ASLEEP, REMOTE, KEYS] });
    out.list = { labels: labels(), notes: notes(), heads: card.items.map((i) => !!i.head),
                 glyphs: card.items.map((i) => i.glyph || null),
                 batteries: card.items.map((i) => i.battery === undefined ? null : i.battery),
                 sel: card.sel };

    // Up and down skip the section heads; up from the first device stays.
    card.sel = 1;
    cardInput("down");
    out.down = card.items[card.sel].label;
    cardInput("down");
    out.down2 = card.items[card.sel].label;
    card.sel = 1;
    cardInput("up");
    out.up = card.sel;

    // The selection follows the device when rows come and go.
    card.sel = labels().indexOf("Remote");
    btDraw({ available: true, scanning: true, devices: [REMOTE, KEYS] });
    out.kept = card.items[card.sel].label;

    // A on a nearby device pairs it; the card stays open.
    calls.length = 0;
    card.items[card.sel].run();
    out.pair = { posts: posts(), title: card.title };
    btDraw({ available: true, scanning: true, devices: [Object.assign({}, REMOTE, { state: "pairing" })] });
    out.pairing = notes()[1];

    // A on a connected device: Disconnect, Forget, Close.
    fresh();
    btDraw({ available: true, scanning: true, devices: [PAD] });
    card.items[1].run();
    out.device = { title: card.title, labels: labels(), sel: card.sel };
    calls.length = 0;
    card.items[0].run();
    out.disconnectPosts = posts();
    // Forget asks first, starting on Keep.
    btDeviceCard(PAD);
    card.items[1].run();
    out.forget = { title: card.title, labels: labels(), sel: card.sel };
    calls.length = 0;
    card.items[1].run();
    out.forgetPosts = posts();

    // B on a device card, or on its Forget question, goes back to the list
    // (it asks the runner again), never out of Bluetooth.
    btDeviceCard(PAD);
    hinted = ""; hints(); out.deviceHint = JSON.parse(hinted);
    calls.length = 0;
    cardInput("back");
    out.backDevice = { card: card, posts: posts(), settings: !!settingsPage };
    btForgetCard(PAD);
    calls.length = 0;
    cardInput("back");
    out.backForget = { card: card, posts: posts() };
    // The list itself still closes on B.
    fresh();
    hinted = ""; hints(); out.listHint = JSON.parse(hinted);
    cardInput("back");
    out.backList = card;

    // A paired device that is not connected has nothing to disconnect.
    btDeviceCard(ASLEEP);
    out.asleep = labels();

    // A device BlueZ has no name for shows the kind, never its address.
    fresh();
    btDraw({ available: true, scanning: true, devices: [Object.assign({}, PAD, { name: null })] });
    out.nameless = labels();

    // No adapter: the runner's words, and Close.
    fresh();
    btDraw({ available: false, problem: "no Bluetooth on this machine", scanning: false, devices: [] });
    out.none = labels();
    close();
    closeSettings();

    // A device's home has no Bluetooth of its own: no row.
    update(Object.assign({}, HOME, { tv: false }));
    openSettings();
    out.deviceRows = rowsNow();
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


def test_the_tv_has_a_bluetooth_row_after_devices(page):
    # Connecting things first, together (the owner's order).
    rows = page["rows"]
    assert rows.index("Bluetooth") == rows.index("Devices") + 1


def test_a_device_home_and_an_old_runner_have_no_bluetooth_row(page):
    assert "Bluetooth" not in page["deviceRows"]
    assert "Bluetooth" not in page["oldRows"]


def test_the_row_asks_the_runner_to_look_before_the_card_opens(page):
    assert page["ask"]["card"] is None
    assert page["ask"]["posts"] == [{"op": "scan"}]


def test_the_card_line_says_searching_while_a_scan_runs(page):
    assert page["empty"] == ["Looking for devices…", "Close"]
    assert page["searching"] == "Searching…"
    assert page["idle"] == ""


def test_devices_come_in_sections_with_glyph_and_battery(page):
    listed = page["list"]
    assert listed["labels"] == ["Connected", "Pad", "Paired", "Old pad", "Nearby", "Remote", "Keys", "Close"]
    assert listed["heads"] == [True, False, True, False, True, False, False, False]
    assert listed["notes"][1] == "Controller"
    assert listed["notes"][5] == "Remote"
    assert listed["notes"][6] == "Could not pair: it wants a code typed on it. A to try again"
    assert listed["glyphs"][1] == "icons/input-pad.svg"
    assert listed["glyphs"][5] == "icons/input-remote.svg"
    assert listed["glyphs"][6] == "icons/input-keyboard.svg"
    assert listed["batteries"][1] == 80
    assert listed["batteries"][3] is None
    assert listed["sel"] == 1  # never on a head


def test_up_and_down_skip_the_heads(page):
    assert page["down"] == "Old pad"
    assert page["down2"] == "Remote"
    assert page["up"] == 1


def test_the_selection_stays_on_the_same_device(page):
    assert page["kept"] == "Remote"


def test_a_pairs_a_nearby_device_and_the_card_stays(page):
    assert page["pair"]["posts"] == [{"op": "pair", "address": "AA:BB:CC:DD:EE:02"}]
    assert page["pair"]["title"] == "Bluetooth"
    assert page["pairing"] == "Pairing…"


def test_a_on_a_connected_device_offers_disconnect_forget_close(page):
    assert page["device"] == {"title": "Pad", "labels": ["Disconnect", "Forget", "Close"], "sel": 0}
    assert page["disconnectPosts"] == [{"op": "disconnect", "address": "AA:BB:CC:DD:EE:01"}]
    assert page["asleep"] == ["Forget", "Close"]


def test_forget_asks_first_and_starts_on_keep(page):
    assert page["forget"]["title"] == "Forget Pad?"
    assert page["forget"]["labels"] == ["Keep", "Forget"]
    assert page["forget"]["sel"] == 0
    assert page["forgetPosts"] == [{"op": "forget", "address": "AA:BB:CC:DD:EE:01"}]


def test_a_device_without_a_name_shows_its_kind_not_its_address(page):
    assert page["nameless"] == ["Connected", "Controller", "Close"]


def test_no_adapter_says_so(page):
    assert page["none"] == ["no Bluetooth on this machine", "Close"]


def test_b_on_a_device_card_goes_back_to_the_list(page):
    assert page["backDevice"] == {"card": None, "posts": [{"op": "scan"}], "settings": True}
    assert page["backForget"] == {"card": None, "posts": [{"op": "scan"}]}
    assert page["deviceHint"] == [["ok", "Select"], ["back", "Back"]]
    assert page["backList"] is None
    assert page["listHint"] == [["ok", "Select"], ["back", "Close"]]
