"""stack/shell/web/shell.js: the Settings page and the device names (ADR 0029).

The TV's own options left the app's Options menu for one Settings tile, the
last on every home: the paired devices (rename with the five kinds, forget with
a confirm), the join setting, the sign-in code, grouping, the clock and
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
    // The page draws two columns of labelled sections, so its rows are two
    // levels down (column > section > rows) and read top to bottom.
    const rowsNow = () => {
      const out = [];
      const walk = (n) => {
        if ((n.className || "").startsWith("wrow")) {
          out.push([n.kids[0].textContent, n.kids[1] ? n.kids[1].textContent : ""]);
        } else (n.kids || []).forEach(walk);
      };
      kids().forEach(walk);
      return out;
    };
    const headingsNow = () => {
      const out = [];
      const walk = (n) => {
        if (n.className === "srow") out.push(n.textContent);
        else (n.kids || []).forEach(walk);
      };
      kids().forEach(walk);
      return out;
    };
    const columnsNow = () => kids().map((col) => (col.kids || []).map((sec) => sec.kids[0].textContent));

    // A TV home with everything the runner sends (ADR 0029).
    update({ apps: [{ id: "es-de", title: "EmulationStation", running: false }], errors: [], join: [],
             tv: true, joinable: true, settings: { group_by_kind: false, clock: "24h" },
             about: { version: "v0.3.0", web: { port: 8970, address: null } } });
    // No remote with a mic yet: Voice search would explain nothing usable.
    out.voiceHidden = !settingsRows().some((r) => r.key === "voice");

    // The clock is redrawn when the household changes it, not up to a tick
    // later (a tick is 10 s).
    let ticks = 0;
    const drawTick = tick;
    tick = () => { ticks += 1; drawTick(); };
    update({ apps: [{ id: "es-de", title: "EmulationStation", running: false }], errors: [], join: [],
             tv: true, joinable: true, settings: { group_by_kind: false, clock: "12h" },
             about: { version: "v0.3.0", web: { port: 8970, address: null } } });
    out.clockTicks = ticks;
    tick = drawTick;
    update({ apps: [{ id: "es-de", title: "EmulationStation", running: false }], errors: [], join: [],
             tv: true, joinable: true,
             settings: { group_by_kind: false, clock: "24h", voice_remote: true },
             about: { version: "v0.3.0", web: { port: 8970, address: null } } });

    // A page change restarts the enter animation on the page and its header
    // name; a poll that redraws the same page does not.
    document.getElementById("apps").dataset = {};
    document.getElementById("page").dataset = {};
    const enter = () => [document.getElementById("apps").dataset.enter,
                         document.getElementById("page").dataset.enter];
    out.enter = { home: enter() };
    const tile = apps[apps.length - 1];
    out.tile = { id: tile.id, title: tile.title, icon: tile.icon, name: at(tile, "name") };
    play(tile);
    out.page = { name: pageView().title, icon: pageView().icon, rows: rowsNow() };
    out.sections = { headings: headingsNow(), columns: columnsNow() };
    out.enter.settings = enter();
    render();
    out.enter.again = enter();
    closeSettings();
    out.enter.back = enter();
    openSettings(); // the rest of the probe works on the Settings page

    // Up/Down walk a column across its sections, skipping headings, and stop at
    // its ends; Left/Right change columns, landing on the row nearest the same
    // height, and stop at the outer edges. No column wraps round.
    const rowOf = (key) => settingsRows().findIndex((r) => r.key === key);
    const keyNow = () => settingsRows()[settingsPage.row].key;
    const move = (action) => { settingsInput(action); return keyNow(); };
    settingsPage.row = rowOf("devices");
    out.moves = {
      down: [move("down"), move("down"), move("down")],     // Bluetooth, Sign-in code, This screen's row
      downEnd: move("down"),                                // nothing below the column
      up: [move("up"), move("up"), move("up"), move("up")], // back up, then nothing above
      right: move("right"),                                 // Devices -> Clock, the nearest height
      rightEnd: move("right"),                              // already the right column: stays
      left: move("left"),                                   // Clock -> Devices
    };
    settingsPage.row = rowOf("join");
    const joinRight = move("right");                        // the bottom of one column to the other's
    settingsPage.row = rowOf("about");
    const helpLeft = move("left");
    settingsPage.row = rowOf("code");
    const codeRight = move("right");
    out.moves.deep = { joinRight, helpLeft, codeRight };

    // The household's values walk round: A on a row changes it (the runner
    // answers the TV's home, which carries them back).
    calls.length = 0;
    settingsPage.row = rowOf("group");
    settingsPlay();
    settingsPage.row = rowOf("clock");
    settingsPlay();
    out.posts = calls.filter(([path]) => path === "/api/settings").map(([, body]) => body);

    // Voice search (remote voice typing): a card of toggle chips, one per
    // code; none reads "Any language", and picking two posts their codes.
    settingsPage.row = rowOf("voice");
    settingsPlay();
    out.voice = { title: card.title, kind: card.kind, value: settingsRows()[rowOf("voice")].value,
                  text: card.text };
    calls.length = 0;
    card.sel = 0;                       // English
    lastPress = { action: "", at: 0 };  // the harness clock never moves
    input("ok");
    card.sel = 1;                       // Português
    lastPress = { action: "", at: 0 };
    input("ok");
    out.voicePicked = {
      picked: card.picked.slice(),
      posts: calls.filter(([path]) => path === "/api/settings").map(([, body]) => body),
      value: settingsRows()[rowOf("voice")].value,
    };
    input("back");
    out.voiceClosed = card;

    // Up to five: a sixth chip press says so and changes nothing.
    openVoiceLanguages();
    const five = ["en", "pt", "es", "fr", "de"];
    card.picked = five.slice();
    prefs.voiceLanguages = five.slice();
    calls.length = 0;
    card.sel = 5;                        // Italiano, past the five picked
    lastPress = { action: "", at: 0 };
    input("ok");
    out.voiceLimit = {
      kind: card.kind,
      picked: card.picked.slice(),
      posts: calls.filter(([path]) => path === "/api/settings").length,
      notices: calls.filter(([path]) => path === "/api/notify").map(([, body]) => body),
    };
    input("back");

    // While the card is open, another home changes the list: the card follows
    // the poll, so the next pick builds on the runner's list, not a stale one.
    settingsPage.row = rowOf("voice");
    settingsPlay();
    update({ apps: [{ id: "es-de", title: "EmulationStation", running: false }], errors: [], join: [],
             tv: true, joinable: true,
             settings: { group_by_kind: false, clock: "24h", voice_languages: ["fr"],
                         voice_remote: true },
             about: shared.about });
    card.sel = 0;                        // English, beside the polled Français
    calls.length = 0;
    lastPress = { action: "", at: 0 };
    input("ok");
    out.voiceStale = {
      picked: card.picked.slice(),
      posted: calls.filter(([path]) => path === "/api/settings").map(([, body]) => body)[0] || null,
    };
    input("back");

    // Controls (ADR 0033, 0046): the button labels first, then the gestures in
    // plain words, on every home, and no device kinds in them. About is its
    // own row and card, now Help's only one.
    settingsPage.row = rowOf("controls");
    settingsPlay();
    out.controls = { title: card.title, kind: card.kind, gestures: card.gestures,
                     hint: hinted, pick: card.pick, sel: card.sel,
                     chips: card.chips.map((chip) => chip.textContent) };
    // Picking PlayStation posts the family and redraws the legend at once, in
    // its glyphs, without waiting for the runner's answer.
    calls.length = 0;
    lastPress = { action: "", at: 0 };
    card.sel = BUTTON_LABELS.indexOf("playstation");
    input("ok");
    out.controlsPick = {
      pick: card.pick, sel: card.sel,
      gestures: card.gestures,
      box: card.gestureBox.kids.filter((k) => k.className === "gkeys")
        .map((k) => k.kids.map((chip) => chip.kids.map((g) => g.text || g.src || "").join(""))),
      posts: calls.filter(([path]) => path === "/api/settings").map(([, body]) => body),
    };
    close();
    lastPress = { action: "", at: 0 };  // an OK press opened the card's choice
    shared.about = { version: "v0.3.0", revision: "de3998f",
                     web: { port: 8970, address: "http://media.lan" } };
    openAbout();
    out.about = { title: card.title, kind: card.kind, text: card.text, items: labels(),
                  hint: hinted };
    close();
    // WEB_URL is a full URL with its port (.env.example), so the port is not
    // appended a second time.
    shared.about = { version: "v0.3.0", web: { port: 8970, address: "http://media.lan:8970" } };
    openAbout();
    out.aboutFullUrl = card.text;
    close();

    // Devices: the row asks for the list first, and the card opens from that
    // answer (never a card stuck on "Loading..." for ever).
    pairedDevices = null;
    card = null;
    calls.length = 0;
    settingsPage.row = rowOf("devices");
    settingsPlay();
    out.devicesAsk = { card: card, calls: calls.map(([path]) => path) };

    pairedDevices = [{ id: "d0123456789ab", name: "Handheld" }, { id: "d000000000001", name: "Phone" }];
    render();
    out.pairedRows = rowsNow();
    openDevices();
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

    // The PIN card, driven with the pad (the card's type must survive the
    // picks: a duplicate object key once made it undrawable and undrivable).
    card = null;
    openPair({ id: "a1b2c3d4", name: "Device at 10.0.0.2" });
    const cardKids = document.getElementById("card").kids;
    const withClass = (cls) => cardKids.find((k) => (k.className || "").startsWith(cls));
    hinted = "";
    hints();
    out.pairCard = {
      kind: card.kind,
      title: card.title,
      digits: withClass("digits") ? withClass("digits").kids.length : 0,
      kinds: withClass("kinds") ? withClass("kinds").kids.length : 0,
      hints: JSON.parse(hinted).map(([k, l]) => k + ":" + l),
    };
    card.openedAt = -10000;                // the guard covers the opening moment only
    input("up");                           // first digit 0 -> 1
    input("right"); input("right"); input("right"); input("right");  // onto the kinds row
    input("right");                        // Handheld -> Phone: the chips sit side by side
    input("down");                         // nothing below the row: the pick stays
    out.pairPad = { digits: card.digits.join(""), sel: card.sel, pick: card.kinds[card.pick] };
    input("up");                           // back to the fourth digit
    out.pairUp = { sel: card.sel, digits: card.digits.join(""), pick: card.kinds[card.pick] };
    input("right"); input("left"); input("left");  // onto the row, back to Handheld, out again
    out.pairLeft = { sel: card.sel, pick: card.kinds[card.pick] };
    input("right"); input("right");        // Phone again for the send
    calls.length = 0;
    input("ok");                           // A sends the PIN and the pick
    out.pinPost = calls.filter(([path]) => path === "/api/pair").map(([, body]) => body);

    // A device the router named keeps that name in the first chip.
    openPair({ id: "deadbeef", name: "handheld" });
    out.named = card.kinds;
    card.digits = [4, 3, 2, 1];
    card.openedAt = -10000;
    lastPress = { action: "", at: 0 };      // the harness clock never moves: no bounce
    input("ok");
    out.namedPost = calls.filter(([path]) => path === "/api/pair").map(([, body]) => body)[1];

    // A device's home (the handheld): its name, its own row, the household's
    // grouping and clock, the devices, the sign-in code and About: a household
    // may have no TV, so nothing waits for one.
    close();
    closeSettings();
    update({ apps: [{ id: "es-de", title: "EmulationStation", running: false }], errors: [], join: [],
             joinable: true, name: "Handheld", device: "d000000000001",
             settings: { group_by_kind: false, clock: "24h" },
             about: { version: "v0.3.0", web: { port: 8970, address: null } } });
    play(apps[apps.length - 1]);
    out.deviceRows = rowsNow();
    calls.length = 0;
    settingsPage.row = rowOf("clock");
    settingsPlay();
    out.devicePosts = calls.filter(([path]) => path === "/api/settings").map(([, body]) => body);
    settingsPage.row = rowOf("devices");
    settingsPlay();
    out.deviceDevicesCalls = calls.filter(([path]) => path === "/api/devices").length;
    settingsPage.row = rowOf("name");
    settingsPlay();
    out.deviceName = { title: card.title, text: card.text };
    // Its own entry in the household's list comes first and says so.
    close();
    pairedDevices = [{ id: "d0123456789ab", name: "TV remote" }, { id: "d000000000001", name: "Handheld" }];
    openDevices();
    out.ownDevices = card.items.map((item) => [item.label, item.note || ""]);
    close();
    closeSettings();

    // Resolution (ADR 0034): the TV's row, with the sizes its screen said the
    // TV shows; the card starts on the size it runs, which posts nothing.
    const tvHome = (picture) => update({
      apps: [{ id: "es-de", title: "EmulationStation", running: false }], errors: [], join: [],
      tv: true, joinable: true, settings: { group_by_kind: false, clock: "24h" },
      about: { version: "v0.3.0", web: { port: 8970, address: null } }, picture });
    tvHome({ size: "3840x2160", sizes: ["1920x1080", "3840x2160"] });
    play(apps[apps.length - 1]);
    out.pictureRows = rowsNow();
    settingsPage.row = rowOf("picture");
    settingsPlay();
    out.picture = { title: card.title, text: card.text, items: labels(), sel: card.sel };
    calls.length = 0;
    card.items[card.sel].run();
    card.items[0].run();
    out.picturePosts = calls.filter(([path]) => path === "/api/settings").map(([, body]) => body);
    close();
    closeSettings();
    // A screen from before ADR 0034 says nothing: no row.
    tvHome(undefined);
    play(apps[apps.length - 1]);
    out.noPictureRows = rowsNow().map(([label]) => label);
    closeSettings();
    // A device home never has the row, even if a runner sent the field.
    update({ apps: [], errors: [], join: [], joinable: true, name: "Handheld",
             settings: { group_by_kind: false, clock: "24h" },
             about: { version: "v0.3.0", web: { port: 8970, address: null } },
             picture: { size: "1920x1080", sizes: ["1920x1080"] } });
    play(apps[apps.length - 1]);
    out.devicePictureRows = rowsNow().map(([label]) => label);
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


def test_controls_explains_the_gestures(page):
    controls = page["controls"]
    assert controls["title"] == "Controls"
    assert controls["kind"] == "controls"  # a legend of key chips, not a text block
    keys = {key for chips, _ in controls["gestures"] for key in chips}
    assert {"Guide", "View", "Esc", "A", "B", "Menu"} <= keys
    # Leaving a joined screen is a gesture row like the rest (the owner: a note
    # under the legend read as disjointed), and no About text sits below it now.
    words = " ".join(w for _, w in controls["gestures"])
    assert "1 s" in words and "Home" in words and "joined" in words
    assert "Version" not in words and "LAN page" not in words
    # All homes are equal: the same gestures everywhere, so neither a device kind
    # nor the TV is named (ADR 0029, 0032, 0033).
    for word in ("handheld", "phone", "tablet", "laptop", "PC", "TV"):
        assert word not in words
    assert controls["pick"] == 0 and controls["sel"] == 0  # focus starts on the choice
    assert controls["chips"] == ["Automatic", "Xbox", "PlayStation", "Nintendo"]
    assert '"ok","Choose"' in controls["hint"] and '"back","Close"' in controls["hint"]


def test_picking_a_family_in_controls_posts_it_and_redraws_the_legend(page):
    # ADR 0046: the choice lives inside Controls now. Picking PlayStation
    # posts the same button_labels the old household row did and the legend
    # below is redrawn in PlayStation's names without waiting for the answer.
    pick = page["controlsPick"]
    assert pick["posts"] == [{"button_labels": "playstation"}]
    assert pick["pick"] == 2  # PlayStation's place in the four picks
    assert pick["gestures"][3][0] == ["@ps-cross", "@ps-circle"]
    assert pick["gestures"][1][0] == ["Create"]
    # What the card drew: the glyph icons and the printed names, not Xbox's.
    assert pick["box"][3] == ["icons/ps-cross.svg", "icons/ps-circle.svg"]
    assert pick["box"][4] == ["Options"]


def test_a_page_change_comes_in_once_and_a_redraw_does_not(page):
    # The first page drawn does not animate; each change swaps the keyframes'
    # name so the animation restarts; a redraw of the same page leaves it.
    assert page["enter"]["home"] == [None, None]
    assert page["enter"]["settings"] == ["a", "a"]
    assert page["enter"]["again"] == ["a", "a"]
    assert page["enter"]["back"] == ["b", "b"]


def test_the_page_has_the_rows_the_owner_asked_for(page):
    assert page["page"]["rows"] == [
        ["Devices", ""],  # the count is the server's, and it has not answered yet
        ["Bluetooth", ""],
        ["Sign-in code", ""],
        ["Others can join this screen", "On"],
        ["Clock", "24-hour"],
        ["Group apps by kind", "Off"],
        ["Controls", "Xbox"],
        ["Voice search", "Any language"],
        ["About", "v0.3.0"],
    ]


def test_the_page_is_sections_in_the_owners_order(page):
    # The rows sit in labelled sections, each heading like the home's group
    # headings, in two columns so the page fits one screen (ADR 0029).
    assert page["sections"]["headings"] == ["Connect", "This screen", "Household", "Help"]
    assert page["sections"]["columns"] == [["Connect", "This screen"], ["Household", "Help"]]


def test_the_pad_walks_a_column_and_changes_columns_by_height(page):
    moves = page["moves"]
    # Down and Up cross a section (never a heading) and stop at the column's ends.
    assert moves["down"] == ["bluetooth", "code", "join"]
    assert moves["downEnd"] == "join"
    assert moves["up"] == ["code", "bluetooth", "devices", "devices"]
    # Left and Right land on the other column's nearest row, and the outer edges
    # do not wrap round.
    assert moves["right"] == "clock"
    assert moves["rightEnd"] == "clock"
    assert moves["left"] == "devices"
    assert moves["deep"] == {"joinRight": "about", "helpLeft": "join",
                             "codeRight": "controls"}


def test_a_device_home_has_the_household_rows_and_its_own_name(page):
    # The owner: "handheld settings on couchdogs home is still nearly empty!?"
    # No Bluetooth row: a device screen has no Bluetooth of its own.
    assert page["deviceRows"] == [
        ["Devices", ""],
        ["Sign-in code", ""],
        ["This device", "Handheld"],
        ["Others can join this screen", "On"],
        ["Clock", "24-hour"],
        ["Group apps by kind", "Off"],
        ["Controls", "Xbox"],
        ["About", "v0.3.0"],
    ]
    assert page["devicePosts"] == [{"clock": "12h"}]
    # Every home's shell has the pair socket: Devices asks for the list.
    assert page["deviceDevicesCalls"] == 1
    assert page["deviceName"] == {"title": "Handheld", "text": "Rename it in Devices, just below."}


def test_a_device_s_own_entry_comes_first_and_says_so(page):
    # The owner: the laptop's list "says one is paired, the laptop".
    assert page["ownDevices"] == [
        ["Handheld", "This device"], ["TV remote", "Rename or forget it"], ["Close", ""]]


def test_the_devices_row_says_how_many_have_paired(page):
    assert page["pairedRows"][0] == ["Devices", "2 paired"]


def test_the_household_values_are_posted_from_the_page(page):
    assert page["posts"] == [{"group_by_kind": True}, {"clock": "12h"}]


def test_voice_search_waits_for_a_remote_with_a_mic(page):
    # The owner: the row "assumes everyone knows what it's for, and that they
    # have a way to input voice". The homes after the probe's voice part carry
    # no voice_remote either, so their row lists above leave it out too.
    assert page["voiceHidden"] is True


def test_the_voice_search_card_posts_the_codes_and_reads_their_names(page):
    # A card of toggle chips, one per language; none picked reads "Any language",
    # and two picks post both codes and read back as their names.
    assert page["voice"] == {"title": "Voice search", "kind": "languages",
                             "value": "Any language",
                             "text": "Press the mic on your remote and say what to look for; "
                                     "the words are typed into the search box. If a search "
                                     "comes out in the wrong language, pick the languages "
                                     "you speak."}
    assert page["voicePicked"]["picked"] == ["en", "pt"]
    assert page["voicePicked"]["posts"][-1] == {"voice_languages": ["en", "pt"]}
    assert page["voicePicked"]["value"] == "English, Português"
    assert page["voiceClosed"] is None  # B/Back closes the card


def test_a_sixth_voice_language_says_the_limit_and_changes_nothing(page):
    # Owner-facing: a press that the runner would refuse is not silent, or a
    # dead remote and the limit look the same.
    limit = page["voiceLimit"]
    assert limit["kind"] == "languages"
    assert limit["picked"] == ["en", "pt", "es", "fr", "de"]
    assert limit["posts"] == 0
    assert limit["notices"] == [{"text": "Up to 5 languages", "seconds": 4}]


def test_the_voice_card_follows_a_household_change_while_open(page):
    # A poll from another home's change updates the card's picks, so the next
    # toggle posts the runner's list plus the pick, not a stale list that would
    # overwrite that change.
    assert page["voiceStale"]["picked"] == ["en", "fr"]
    assert page["voiceStale"]["posted"] == {"voice_languages": ["en", "fr"]}


def test_the_clock_redraws_as_soon_as_the_household_changes_it(page):
    assert page["clockTicks"] == 1


def test_the_clock_uses_hour_cycle_and_redraws_at_once():
    # h23 cannot draw midnight as "24:00", and the household's pick shows
    # without waiting for the next tick.
    source = (SHELL_JS.parent / "shell.js").read_text()
    assert 'hourCycle: prefs.clock === "12h" ? "h12" : "h23"' in source
    assert "hour12:" not in source


def test_about_names_the_version_the_household_page_and_the_image_revision(page):
    # The owner: Controls and About are separate rows again. About is a plain
    # OK card with the version, the LAN page address and, when the runner
    # knows it, the image revision.
    about = page["about"]
    assert about["title"] == "About" and about["kind"] == "message"
    assert about["text"] == "Version v0.3.0\nLAN page: http://media.lan:8970\nImage revision de3998f"
    assert about["items"] == ["OK"]
    # WEB_URL, when the household set one, is the address it can be opened at.
    assert page["aboutFullUrl"] == "Version v0.3.0\nLAN page: http://media.lan:8970"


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


def test_the_pin_card_draws_its_digits_and_kinds(page):
    # The card is a PIN card: its `kind` is still "pair" after the picks were
    # added (a duplicate object key once replaced it with a number, so the card
    # drew nothing and the pad could not drive it).
    assert page["pairCard"]["kind"] == "pair"
    assert page["pairCard"]["title"] == "Pair Device at 10.0.0.2?"
    assert page["pairCard"]["digits"] == 4
    assert page["pairCard"]["kinds"] == 5          # Handheld, Phone, Tablet, Laptop, PC
    assert page["pairCard"]["hints"] == ["ok:Send", "back:Close"]


def test_the_pad_drives_the_pin_and_the_pick(page):
    # Up wheels the first digit, Right walks past the fourth digit onto the
    # kinds row, Left/Right walk the kinds (drawn side by side), A sends both.
    assert page["pairPad"] == {"digits": "1000", "sel": 4, "pick": "Phone"}
    # Up leaves the row for the digits without touching a digit or the pick,
    # and Left past the first chip does the same.
    assert page["pairUp"] == {"sel": 3, "digits": "1000", "pick": "Phone"}
    assert page["pairLeft"] == {"sel": 3, "pick": "Handheld"}
    assert page["pinPost"] == [{"id": "a1b2c3d4", "pin": "1000", "name": "Phone"}]


def test_a_device_the_router_named_keeps_that_name_first(page):
    # Its own name is the first chip, so nobody has to pick anything: sending
    # it back stores the same name the server would have used.
    assert page["named"][0] == "handheld"
    assert page["namedPost"] == {"id": "deadbeef", "pin": "4321", "name": "handheld"}


def test_the_devices_row_asks_for_the_list_before_it_opens_a_card(page):
    # A press right after opening Settings must not show "Loading..." for ever:
    # the card opens from the answer, and a reload replaces a stale list.
    assert page["devicesAsk"] == {"card": None, "calls": ["/api/devices"]}


def test_about_never_appends_the_port_twice(page):
    assert page["aboutFullUrl"].endswith("Version v0.3.0\nLAN page: http://media.lan:8970")


def test_the_tv_has_a_picture_size_row_with_the_sizes_it_shows(page):
    assert ["Resolution", "4K"] in page["pictureRows"]
    assert page["picture"]["title"] == "Resolution"
    assert "goes dark" in page["picture"]["text"]
    assert page["picture"]["items"] == ["1080p", "4K (now)"]
    assert page["picture"]["sel"] == 1


def test_only_a_new_picture_size_is_posted(page):
    assert page["picturePosts"] == [{"picture_size": "1920x1080"}]


def test_no_picture_row_without_the_screen_s_word_or_on_a_device(page):
    assert "Resolution" not in page["noPictureRows"]
    assert "Resolution" not in page["devicePictureRows"]
