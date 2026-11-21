"""stack/shell/web/shell.js: the one Join tile and the Join page (ADR 0025).

A home used to carry one "Join <name>" tile per screen (the TV's filled up as
soon as two screens were up). Now every home has one Join tile beside the
Store, shown while there is something to join, and A opens a page in the
Store's tiles: the TV first, then the other devices, each with what runs there
and how long its owner has been away. There is no DOM here, so the page is run
in Node with a stub document and its own functions are asked directly (the
suite already needs node for `node --check`).
"""
import json
import shutil
import subprocess

import pytest

from conftest import STACK

SHELL_JS = STACK / "shell" / "web" / "shell.js"

# Loads shell.js in a context with just enough document for it to run, then
# walks the home, the page and a card. fetch records its calls and never
# answers: the page polls on load, and nothing here waits for an answer.
HARNESS = r"""
const fs = require("fs");
const vm = require("vm");

const stubs = new Map();
function stub(id) {
  if (!stubs.has(id)) {
    stubs.set(id, {
      id, textContent: "", className: "", kids: [], offsetWidth: 0,
      style: { setProperty() {} },
      append(...kids) { this.kids.push(...kids); },
      replaceChildren(...kids) { this.kids = kids; },
      querySelectorAll() { return []; },
      remove() {},
    });
  }
  return stubs.get(id);
}
function node() {
  return { className: "", textContent: "", kids: [], style: {},
           append(...kids) { this.kids.push(...kids); }, remove() {}, onclick: null };
}

const sandbox = {
  console,
  calls: [], // what the page asked the runner for
  document: {
    getElementById: stub,
    documentElement: { style: { setProperty() {} } },
    addEventListener() {},
    createElement: node,
    createTextNode: (text) => ({ text }),
    querySelectorAll: () => [],
  },
  navigator: { getGamepads: () => [] },
  // The PIN card guards its first A press with this clock.
  performance: { now: () => 0 },
  requestAnimationFrame() {},
  setInterval() { return 0; },
  setTimeout() { return 0; },
  clearTimeout() {},
  // A thenable that never settles: api() records the call and waits for ever.
  fetch: (path, opts) => {
    sandbox.calls.push([path, opts && opts.body ? JSON.parse(opts.body) : null]);
    return { then() {} };
  },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);

const probe = `
  (() => {
    const out = {};
    const at = (tile, cls) => {
      const found = (tile.kids || []).find((k) => k.className === cls);
      return found ? found.textContent : null;
    };
    const view = (tile) => ({ icon: (tile.kids[0] || {}).src, badge: at(tile, "badge"),
                              name: at(tile, "name"), away: at(tile, "away") });
    const kids = () => document.getElementById("apps").kids;
    // The Join page draws each section as its own grid under its heading (M6c),
    // so its tiles are one level down.
    const grids = () => kids().filter((k) => k.className === "ggrid");
    const tiles = () => grids().flatMap((g) => g.kids);
    const headings = () => kids().filter((k) => k.className === "srow").map((h) => h.textContent);
    const hintList = () => { hinted = ""; hints(); return JSON.parse(hinted).map(([k, l]) => k + ":" + l); };

    const home = (join) => ({ apps: [{ id: "es-de", title: "EmulationStation", running: false }],
                              errors: [], join });
    const TV = { screen: "tv", title: "The TV", front_title: "Plex", away_minutes: null };
    const PHONE = { screen: "d00000000beef", title: "Phone", front_title: null, away_minutes: 0 };
    const CLOCK = { screen: "d000000000a11", title: "Alarm clock", front_title: null, away_minutes: 42 };
    const all = [TV, PHONE, CLOCK];

    update(home(all));
    focus = apps.findIndex((a) => a.id === "join");
    out.home = {
      ids: apps.map((a) => a.id),
      tiles: kids().map(view),           // the apps, one Join tile, the Store
      hints: hintList(),
    };
    const jt = apps.find((a) => a.id === "join");
    out.home.joinTile = { badge: jt.badge, icon: jt.icon, title: jt.title };

    openJoin();
    out.page = { heading: headings()[0], tiles: tiles().map(view), hints: hintList(),
                 name: pageView().title };

    joinPlay();
    out.card = { title: card.title, meta: card.meta, items: card.items.map((i) => i.label), sel: card.sel };
    close();

    joinPage.col = 1;
    joinPlay();
    out.phone = { title: card.title, meta: card.meta, items: card.items.map((i) => i.label) };
    close();

    joinInput("right");
    out.moved = joinPage.col;
    joinInput("right");
    joinInput("right");                 // past the last screen: stays
    out.stopped = joinPage.col;
    joinInput("left");
    out.back_left = joinPage.col;
    joinInput("back");
    out.closed = joinPage;

    // The page follows the home poll: a screen that stops or a device that
    // leaves has to leave the row, and the focus stays on a row that is there.
    openJoin();
    joinPage.col = 2;
    update(home(all.slice(0, 2)));
    out.shorter = { col: joinPage.col, names: joinList.map((j) => j.title) };
    // A screen that comes in ahead of the focused one must not move the focus
    // to another screen (A would then open the wrong one).
    joinPage.col = 1;                   // Phone
    update(home([TV, CLOCK, PHONE]));
    out.followed = joinList[joinPage.col].title;
    update(home([]));
    out.emptied = joinPage;
    out.emptiedIds = apps.map((a) => a.id);

    join(TV.screen);
    out.posts = calls.filter(([path]) => path === "/api/join").map(([, body]) => body);
    out.away = [awayText(0), awayText(1), awayText(59)];

    // ADR 0029: the household's own options moved to the Settings page, so an
    // app's Options menu holds the app's own items only (and with no app there
    // is no menu at all).
    const menu = () => card ? card.items.map((i) => [i.label, i.note || null]) : null;
    update({ ...home(all), joinable: true, tv: true,
             settings: { group_by_kind: false, clock: "24h" },
             about: { version: "v0.3.0", web: { port: 8970, address: null } } });
    options(null);
    out.appOptions = menu();
    calls.length = 0;

    // The Settings page: the last tile, one column of rows.
    openSettings();
    const rowsNow = () => document.getElementById("apps").kids.slice(1)
      .map((k) => [k.kids[0].textContent, k.kids[1] ? k.kids[1].textContent : ""]);
    out.settings = { name: pageView().title, rows: rowsNow(), hints: hintList(),
                     lastTile: apps[apps.length - 1].id };
    settingsPage.row = 1;                 // Others can join this screen
    settingsPlay();
    out.toggled = calls.filter(([path]) => path === "/api/settings").map(([, body]) => body);
    close();

    // Every home carries the household's values: the page follows them.
    update({ ...home(all), joinable: false, tv: true, settings: { group_by_kind: true, clock: "12h" } });
    out.grouped = prefs.groupByKind;
    out.clock = prefs.clock;

    // A device's shell: its own row and the household's values (ADR 0029).
    closeSettings();
    update({ ...home(all), joinable: true, tv: false, settings: { group_by_kind: false, clock: "24h" } });
    openSettings();
    out.deviceSettings = { rows: rowsNow() };
    closeSettings();
    update(home(all));                   // an old runner: no joinable, no rows
    openSettings();
    out.oldRunner = { rows: rowsNow() };
    closeSettings();

    // Already running on another screen: Join or Close, never Open here.
    const es = apps.find((a) => a.id === "es-de");
    askBusy(es, { screen: "tv", title: "Plex", join: true, own: false });
    out.busy = { title: card.title, text: card.text, items: card.items.map((i) => i.label) };
    close();
    askBusy(es, { screen: "tv", title: "Plex", join: false, own: false });
    out.busyClosed = { text: card.text, items: card.items.map((i) => i.label) };
    close();
    // The room card names where each app runs.
    askRoom(es, ["es-de", "plex"], { "es-de": "this screen", plex: "the TV" });
    out.room = card.text;
    close();

    // ADR 0033 amendment: a Leave that ended a join to a screen with an app in
    // front leaves a note, and this home opens one card about it. fresh is a
    // page arriving at that note; without it, the same note is only a poll.
    const note = { screen: "tv", app_id: "plex", title: "Plex", screen_name: "The TV" };
    const fresh = (left) => { card = null; leftShown = null; update({ ...home(all), left }); };
    const leftPosts = (path) => calls.filter(([p]) => p === path).map(([, b]) => b);
    const items = () => card && card.items.map((i) => i.label);
    fresh(note);
    out.left = { title: card.title, text: card.text, items: items() };
    // A poll carrying the same note must not reopen the card it just closed.
    close();
    update({ ...home(all), left: note });
    out.leftAgain = card;
    // B only dismisses: the runner is told, and nothing moves on that screen.
    calls.length = 0;
    fresh(note);
    cardInput("back");
    out.leftDismissed = { card, posts: leftPosts("/api/left") };
    // Close it: that app, on that screen, and only as the note names it.
    calls.length = 0;
    fresh(note);
    card.sel = 0;
    pick();
    out.leftClose = leftPosts("/api/left");
    // Join again: the same join the Join page makes.
    calls.length = 0;
    fresh(note);
    joining = false;                // the harness's fetch never settles
    card.sel = 1;
    pick();
    out.leftJoin = leftPosts("/api/join");
    // Answered (or the app stopped): the home has no note and no card.
    fresh(null);
    out.leftGone = card;
    // The TV's own home carries the same card (every home is equal); its
    // screen is a device, so the sentence uses that device's name.
    fresh({ screen: "d00000000beef", app_id: "tube", title: "YouTube", screen_name: "Laptop" });
    out.leftTv = card.title;
    close();
    return out;
  })()
`;
process.stdout.write(JSON.stringify(vm.runInContext(probe, sandbox)));
"""


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    run = subprocess.run([node, "-e", HARNESS, str(SHELL_JS)],
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_a_home_has_one_join_tile_and_no_tile_per_screen(page):
    # One tile for every screen, just before the Store, which is before Settings
    # (the last tile on every home, ADR 0029): not one tile per screen.
    assert page["home"]["ids"] == ["es-de", "join", "store", "settings"]
    assert page["home"]["joinTile"]["title"] == "Join"
    assert page["home"]["joinTile"]["icon"] == "icons/join.svg"


def test_the_join_tile_says_how_many_screens_there_are(page):
    assert page["home"]["joinTile"]["badge"] == 3
    assert page["home"]["hints"] == ["ok:Open"]


def test_a_on_the_join_tile_opens_the_page_in_the_stores_tiles(page):
    assert page["page"]["heading"] == "Screens"
    assert page["page"]["name"] == "Join"  # the header says where we are
    assert [t["name"] for t in page["page"]["tiles"]] == ["The TV", "Phone", "Alarm clock"]
    assert page["page"]["tiles"][0]["icon"] == "icons/join-tv.svg"
    assert page["page"]["tiles"][1]["icon"] == "icons/join-device.svg"
    # B goes home again, like the Store.
    assert page["page"]["hints"] == ["ok:Open", "back:Home"]


def test_each_row_says_what_runs_there_and_how_long_its_owner_has_been_away(page):
    tiles = page["page"]["tiles"]
    assert tiles[0]["badge"] == "Plex"      # the app in front on the TV
    assert tiles[1]["badge"] == "Home"      # nothing in front
    assert tiles[0]["away"] is None         # the TV is always there
    assert tiles[1]["away"] == "Left just now"
    assert tiles[2]["away"] == "Left 42 min ago"
    assert page["away"] == ["Left just now", "Left 1 min ago", "Left 59 min ago"]


def test_a_on_a_screen_offers_joining_it_and_close_only(page):
    # ADR 0027: no Home on / Quit on items; the screen's own user decides.
    assert page["card"]["title"] == "The TV"
    assert page["card"]["meta"] == "Playing Plex"
    assert page["card"]["items"] == ["Join The TV", "Close"]
    # Nothing in front: no Quit, and the home says so, with the time away.
    assert page["phone"]["meta"] == "On its home · Left just now"
    assert page["phone"]["items"] == ["Join Phone", "Close"]


def test_the_pad_moves_along_the_row_and_b_goes_home(page):
    assert page["moved"] == 2
    assert page["stopped"] == 2      # past the last screen: stays there
    assert page["back_left"] == 1
    assert page["closed"] is None


def test_a_page_whose_list_empties_closes(page):
    # A screen that leaves takes its row, and the focus, with it.
    assert page["shorter"] == {"col": 1, "names": ["The TV", "Phone"]}
    assert page["emptied"] is None
    # And the home is a home with no Join tile any more.
    assert page["emptiedIds"] == ["es-de", "store", "settings"]


def test_the_focus_stays_on_the_same_screen_when_the_row_changes(page):
    assert page["followed"] == "Phone"


def test_join_posts_the_screen_to_the_runner(page):
    assert page["posts"] == [{"screen": "tv"}]


def test_options_hold_only_the_apps_own_items(page):
    # ADR 0029: the join setting and the sign-in code moved to Settings, so with
    # no app focused there is nothing to offer, and no empty menu.
    assert page["appOptions"] is None


def test_the_settings_page_holds_the_households_options(page):
    assert page["settings"]["name"] == "Settings"  # the header says where we are
    assert page["settings"]["lastTile"] == "settings"  # after Store and Join
    assert page["settings"]["rows"] == [
        ["Devices", ""],  # no answer yet: the count is the server's
        ["Others can join this screen", "On"],
        ["Controls", ""],  # every home, ADR 0033: explains, no value to switch
        ["Bluetooth", ""],  # the household's adapter, ADR 0038
        ["Sign-in code", ""],
        ["Group apps by kind", "Off"],
        ["Clock", "24-hour"],
        ["About", "v0.3.0"],
    ]
    # The first row opens a card, so its hint says Open, not Change.
    assert page["settings"]["hints"] == ["ok:Open", "back:Home"]


def test_the_join_setting_is_toggled_from_the_settings_page(page):
    assert page["toggled"] == [{"joinable": False}]


def test_the_household_values_arrive_on_any_home(page):
    assert page["grouped"] is True and page["clock"] == "12h"


def test_a_device_shell_gets_its_own_row_and_the_households(page):
    # A paired device is the household's too (ADR 0029 as amended), and a
    # household may have no TV: the devices and the sign-in code are on every home.
    assert [row[0] for row in page["deviceSettings"]["rows"]] == [
        "Devices", "Others can join this screen", "Controls", "Bluetooth", "Sign-in code", "Group apps by kind",
        "Clock", "About"]


def test_an_older_runner_leaves_the_page_with_no_rows(page):
    # A runner from before ADR 0029 sends no joinable and no settings: the page
    # shows what it has and nothing it would have to ask for, never an error.
    # Controls needs no answer at all (ADR 0033): the gestures are the page's.
    assert page["oldRunner"]["rows"] == [["Controls", ""]]


def test_an_app_running_elsewhere_offers_join_and_close_only(page):
    assert page["busy"] == {"title": "Plex is open on the TV",
                            "text": "Join it to play there, or close it there first.",
                            "items": ["Join the TV", "Close"]}
    assert page["busyClosed"] == {"text": "Close it there first.", "items": ["Close"]}


def test_the_room_card_says_where_each_app_runs(page):
    assert page["room"] == ("EmulationStation and plex on the TV have to close first. "
                            "Unsaved progress there is lost.")


def test_leaving_an_app_behind_opens_one_card(page):
    # ADR 0033 amendment: the owner's "what if I'm on another screen and want
    # to leave an app?" is answered by the one centred card, not a new page.
    assert page["left"] == {"title": "Plex is still running on the TV",
                            "text": "Close it there, or join it again.",
                            "items": ["Close it", "Join again"]}


def test_a_poll_does_not_reopen_the_card(page):
    assert page["leftAgain"] is None


def test_b_dismisses_the_card_and_tells_the_runner(page):
    # B leaves the other screen alone: only the runner's note is answered.
    assert page["leftDismissed"]["card"] is None
    assert page["leftDismissed"]["posts"] == [{}]


def test_close_it_asks_the_runner_for_that_app(page):
    # The runner stops it, and only an app its own note names (screens.left).
    assert page["leftClose"] == [{"app_id": "plex"}]


def test_join_again_joins_that_screen(page):
    assert page["leftJoin"] == [{"screen": "tv"}]


def test_a_home_with_no_note_leaves_no_card(page):
    assert page["leftGone"] is None


def test_the_tvs_card_names_the_device_it_left(page):
    # Every home is equal: the TV's Home off a device screen gets the same card,
    # and the sentence names that device ("on Laptop", not "on <id>").
    assert page["leftTv"] == "YouTube is still running on Laptop"
