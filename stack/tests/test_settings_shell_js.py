"""stack/shell/web/shell.js: the Settings page and the device names (ADR 0029).

The TV's own options left the app's Options menu for one Settings tile, the
last on every home: the paired devices (rename with the five kinds, forget with
a confirm), the join setting, the household password, grouping, the clock and
About. The PIN card also asks what the device is. There is no DOM here, so the
page is run in Node with the harness the Join test uses (the suite already
needs node for `node --check`).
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
    const at = (tile, cls) => {
      const found = (tile.kids || []).find((k) => k.className === cls);
      return found ? found.textContent : null;
    };
    const kids = () => document.getElementById("apps").kids;
    const labels = () => card ? card.items.map((i) => i.label) : null;
    const rowsNow = () => kids().slice(1)
      .map((k) => [k.kids[0].textContent, k.kids[1] ? k.kids[1].textContent : ""]);

    // A TV home with everything the runner sends (ADR 0029).
    update({ apps: [{ id: "es-de", title: "EmulationStation", running: false }], errors: [], join: [],
             tv: true, joinable: true, settings: { group_by_kind: false, clock: "24h" },
             about: { version: "v0.3.0", web: { port: 8970, address: null } } });

    const tile = apps[apps.length - 1];
    out.tile = { id: tile.id, title: tile.title, icon: tile.icon, name: at(tile, "name") };
    play(tile);
    out.page = { name: pageView().title, icon: pageView().icon, rows: rowsNow() };

    // The household's values walk round: A on a row changes it (the runner
    // answers the TV's home, which carries them back).
    const rowOf = (key) => settingsRows().findIndex((r) => r.key === key);
    calls.length = 0;
    settingsPage.row = rowOf("group");
    settingsPlay();
    settingsPage.row = rowOf("clock");
    settingsPlay();
    out.posts = calls.filter(([path]) => path === "/api/settings").map(([, body]) => body);

    // About is read only: the version and where the household page is.
    settingsPage.row = rowOf("about");
    settingsPlay();
    out.about = { title: card.title, text: card.text, items: labels() };
    close();
    shared.about = { version: "v0.3.0", web: { port: 8970, address: "http://media.lan" } };
    openAbout();
    out.aboutUrl = card.text;
    close();

    // Devices: the list, then one device's card, then the rename kinds and the
    // forget confirm.
    pairedDevices = [{ id: "d0123456789ab", name: "Handheld" }, { id: "d000000000001", name: "Phone" }];
    render();
    out.pairedRows = rowsNow();
    settingsPage.row = rowOf("devices");
    settingsPlay();
    out.devices = { title: card.title, items: labels() };
    card.items[0].run();
    out.device = { title: card.title, items: labels() };
    card.items[0].run();
    out.rename = { title: card.title, items: labels() };
    card.items[0].run();                     // Handheld: the first kind
    out.renamePost = calls.filter(([path]) => path === "/api/devices/rename").map(([, body]) => body);
    deviceCard(pairedDevices[1]);
    card.items[1].run();                     // Forget
    out.forget = { title: card.title, text: card.text, items: labels(), sel: card.sel };
    card.items[0].run();
    out.forgetPost = calls.filter(([path]) => path === "/api/devices/forget").map(([, body]) => body);
    close();

    // A device that is the only one, and none at all.
    pairedDevices = [{ id: "d0123456789ab", name: "Handheld" }];
    openDevices();
    out.oneDevice = labels();
    pairedDevices = [];
    openDevices();
    out.noDevices = labels();
    close();
    pairedDevices = null;
    openDevices();
    out.loading = labels();
    close();
    closeSettings();

    // The PIN card asks what the device is (ADR 0029): five kinds when the
    // router gave it no name, and its own name first when it did.
    openPair({ id: "a1b2c3d4", name: "Device at 10.0.0.2" });
    out.pair = { title: card.title, kinds: card.kinds, kind: card.kind, sel: card.sel };
    pairInput("right"); pairInput("right"); pairInput("right"); pairInput("right");
    out.pairSel = card.sel;
    pairInput("up");
    out.pairUp = card.kinds[card.kind];
    pairInput("down");
    out.pairDown = card.kinds[card.kind];
    card.digits = [1, 2, 3, 4];
    sendPin();
    out.pinPost = calls.filter(([path]) => path === "/api/pair").map(([, body]) => body);

    openPair({ id: "deadbeef", name: "handheld" });
    out.named = card.kinds;
    card.digits = [4, 3, 2, 1];
    sendPin();
    out.namedPost = calls.filter(([path]) => path === "/api/pair").map(([, body]) => body)[1];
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


def test_the_settings_tile_is_the_last_one_on_every_home(page):
    assert page["tile"]["id"] == "settings"
    assert page["tile"]["title"] == "Settings"
    assert page["tile"]["icon"] == "icons/settings.svg"
    # The header says where we are, on its navy icon copy.
    assert page["page"]["name"] == "Settings"
    assert page["page"]["icon"] == "icons/header-settings.svg"


def test_the_page_has_the_rows_the_owner_asked_for(page):
    assert page["page"]["rows"] == [
        ["Devices", ""],  # the count is the server's, and it has not answered yet
        ["Others can join this screen", "On"],
        ["Household password", ""],
        ["Group apps by kind", "Off"],
        ["Clock", "24-hour"],
        ["About", "v0.3.0"],
    ]


def test_the_devices_row_says_how_many_have_paired(page):
    assert page["pairedRows"][0] == ["Devices", "2 paired"]


def test_the_household_values_are_posted_from_the_page(page):
    assert page["posts"] == [{"group_by_kind": True}, {"clock": "12h"}]


def test_about_is_read_only_and_names_the_household_page(page):
    assert page["about"]["title"] == "About"
    assert page["about"]["text"] == "Version v0.3.0\nLAN page: this machine's address, port 8970"
    assert page["about"]["items"] == ["OK"]
    # WEB_URL, when the household set one, is the address it can be opened at.
    assert page["aboutUrl"] == "Version v0.3.0\nLAN page: http://media.lan:8970"


def test_a_device_card_offers_rename_and_forget(page):
    assert page["devices"] == {"title": "Devices", "items": ["Handheld", "Phone", "Close"]}
    assert page["device"] == {"title": "Handheld", "items": ["Rename", "Forget", "Close"]}


def test_rename_offers_the_five_kinds_and_posts_the_pick(page):
    assert page["rename"]["title"] == "What is Handheld?"
    assert page["rename"]["items"] == ["Handheld", "Phone", "Tablet", "Laptop", "PC", "Close"]
    assert page["renamePost"] == [{"id": "d0123456789ab", "name": "Handheld"}]


def test_forget_asks_first_and_starts_on_keep(page):
    assert page["forget"] == {"title": "Forget Phone?", "text": "It must pair again.",
                              "items": ["Forget", "Keep"], "sel": 1}
    assert page["forgetPost"] == [{"id": "d000000000001"}]


def test_the_devices_card_says_when_there_is_nothing_to_show(page):
    assert page["oneDevice"] == ["Handheld", "Close"]
    assert page["noDevices"] == ["No devices have paired yet", "Close"]
    assert page["loading"] == ["Loading...", "Close"]


def test_the_pin_card_asks_what_the_device_is(page):
    # No router name: Handheld first, then the rest; the digits come first.
    assert page["pair"]["title"] == "Pair Device at 10.0.0.2?"
    assert page["pair"]["kinds"] == ["Handheld", "Phone", "Tablet", "Laptop", "PC"]
    assert page["pair"]["sel"] == 0
    # Left/Right walks past the fourth digit onto the kinds row, and Up/Down
    # walks the kinds there.
    assert page["pairSel"] == 4
    assert page["pairUp"] == "Phone"
    assert page["pairDown"] == "Handheld"
    assert page["pinPost"] == [{"id": "a1b2c3d4", "pin": "1234", "name": "Handheld"}]


def test_a_device_the_router_named_keeps_that_name_first(page):
    # Its own name is the first chip, so nobody has to pick anything: sending
    # it back stores the same name the server would have used.
    assert page["named"][0] == "handheld"
    assert page["namedPost"] == {"id": "deadbeef", "pin": "4321", "name": "handheld"}
