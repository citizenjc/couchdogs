"""stack/shell/web/shell.js: "Watching your screen" and Stop sharing (M6c).

A screen's own home can now stop a watcher, so nobody walks to the other screen
to end a watch: the Join page gets a second section under the screens, A on an
entry opens a card ("<name> is watching this screen.", Stop sharing first), and
the Stop sharing posts /api/unshare and redraws from the answer.

There is no DOM here either (see test_join_shell_js.py): the page runs in Node
with a stub document and its own functions are asked directly. /api/unshare
answers with a home state, so this harness settles that one call and waits a
microtask for it; every poll still never answers.
"""
import json
import os
import shutil
import subprocess

import pytest

from conftest import STACK

SHELL_JS = STACK / "shell" / "web" / "shell.js"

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
  calls: [],      // what the page asked the runner for
  answers: {},    // paths that answer; every other poll never does
  document: {
    getElementById: stub,
    documentElement: { style: { setProperty() {} } },
    addEventListener() {},
    createElement: node,
    createTextNode: (text) => ({ text }),
    querySelectorAll: () => [],
  },
  navigator: { getGamepads: () => [] },
  performance: { now: () => 0 },
  requestAnimationFrame() {},
  setInterval() { return 0; },
  setTimeout() { return 0; },
  clearTimeout() {},
  fetch: (path, opts) => {
    sandbox.calls.push([path, opts && opts.body ? JSON.parse(opts.body) : null]);
    if (!(path in sandbox.answers)) return { then() {} };  // a poll: no answer yet
    return Promise.resolve({ ok: true, json: () => Promise.resolve(sandbox.answers[path]) });
  },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);

const HELPERS = `
  const kids = () => document.getElementById("apps").kids;
  const grids = () => kids().filter((k) => k.className === "ggrid");
  const tiles = () => grids().flatMap((g) => g.kids);
  const headings = () => kids().filter((k) => k.className === "srow").map((h) => h.textContent);
  const view = (tile) => ({ icon: (tile.kids[0] || {}).src,
                            badge: (tile.kids.find((k) => k.className === "badge") || {}).textContent || null,
                            name: (tile.kids.find((k) => k.className === "name") || {}).textContent });
  const hintList = () => { hinted = ""; hints(); return JSON.parse(hinted).map(([k, l]) => k + ":" + l); };
  const TV = { screen: "tv", title: "The TV", front_title: "Plex", away_minutes: null };
  const PHONE = { screen: "d00000000beef", title: "Phone", front_title: null, away_minutes: 0 };
  const WATCHER = { screen: "d000000000a11", title: "Handheld" };
  const home = (over) => ({ apps: [{ id: "es-de", title: "EmulationStation", running: false }],
                            errors: [], join: [TV, PHONE], watchers: [WATCHER], ...over });
`;

const FIRST = `
  (() => {
    ${HELPERS}
    const out = {};
    update(home({}));
    out.tile = { ids: apps.map((a) => a.id),
                 badge: apps.find((a) => a.id === "join").badge };

    openJoin();
    out.page = { headings: headings(), tiles: tiles().map(view) };

    joinInput("down");                       // the watchers' row
    out.down = [joinPage.row, joinPage.col];
    joinInput("down");                       // no row below: stays
    joinInput("right");                      // one watcher: stays
    out.stopped = [joinPage.row, joinPage.col];
    joinInput("up");
    out.up = [joinPage.row, joinPage.col];
    joinInput("right");
    out.right = [joinPage.row, joinPage.col];

    joinInput("down");
    joinPlay();
    out.card = { title: card.title, text: card.text, items: card.items.map((i) => i.label), sel: card.sel };
    pick();                                   // Stop sharing (the first item)
    // The answer arrives a microtask later (the second probe reads it): the
    // card itself is closed at once, so no stale card sits over the page.
    out.after = { card, page: joinPage };
    out.posts = calls.filter(([p]) => p === "/api/unshare").map(([, body]) => body);
    return out;
  })()
`;

const SECOND = `
  (() => {
    ${HELPERS}
    const out = {};
    // From the answer: the watcher is gone from the page and from the badge.
    out.watchers = watchers.map((w) => w.screen);
    out.tileAfter = (apps.find((a) => a.id === "join") || {}).badge;
    // The answer redrew the page: no watchers left, the screens still there.
    out.headings = headings();
    out.names = tiles().map((t) => view(t).name);
    // A watcher that leaves while its card is open closes it on the next poll.
    update(home({}));
    joinPage.row = 1;
    joinPage.col = 0;
    joinPlay();
    out.open = card && card.watcher;
    update(home({ watchers: [] }));
    out.left = card;
    out.polls = hintList();
    // Nothing to join and nobody watching: no Join tile at all.
    update(home({ join: [], watchers: [] }));
    out.none = apps.map((a) => a.id);
    return out;
  })()
`;

sandbox.answers["/api/unshare"] = JSON.parse(process.env.UNSHARE_ANSWER);
const first = vm.runInContext(FIRST, sandbox);
new Promise((done) => setImmediate(done)).then(() => {
  const second = vm.runInContext(SECOND, sandbox);
  process.stdout.write(JSON.stringify({ ...first, ...second }));
});
"""


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    # What the runner answers a Stop sharing: this screen's home, that watcher
    # gone. Written here so the test reads what the page does with it.
    env = dict(os.environ)
    env["UNSHARE_ANSWER"] = json.dumps({
        "apps": [{"id": "es-de", "title": "EmulationStation", "running": False}], "errors": [],
        "join": [{"screen": "tv", "title": "The TV", "front_title": "Plex", "away_minutes": None},
                 {"screen": "d00000000beef", "title": "Phone", "front_title": None, "away_minutes": 0}],
        "watchers": [], "joinable": True, "settings": {"group_by_kind": False, "clock": "24h"},
    })
    env["TMPDIR"] = str(tmp_path_factory.mktemp("tmp"))
    run = subprocess.run([node, "-e", HARNESS, str(SHELL_JS)],
                         capture_output=True, text=True, timeout=120, env=env)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_the_join_tile_counts_the_screens_and_who_watches(page):
    # It shows for a watcher alone too, so a screen nobody can join still says
    # somebody is watching (see the last test).
    assert page["tile"] == {"ids": ["es-de", "join", "store", "settings"], "badge": 3}


def test_the_page_has_a_section_for_who_watches_this_screen(page):
    assert page["page"]["headings"] == ["Screens", "Watching your screen"]
    assert [t["name"] for t in page["page"]["tiles"]] == ["The TV", "Phone", "Handheld"]
    assert page["page"]["tiles"][0]["icon"] == "icons/join-tv.svg"
    assert page["page"]["tiles"][2]["icon"] == "icons/join-handheld.svg"
    # A watcher is only who it is: no chip saying what plays there.
    assert page["page"]["tiles"][2]["badge"] is None


def test_the_pad_moves_between_the_two_sections(page):
    assert page["down"] == [1, 0]     # Down leaves the screens for the watchers
    assert page["stopped"] == [1, 0]  # a line and a section wide: it stays
    assert page["up"] == [0, 0]
    assert page["right"] == [0, 1]


def test_a_on_a_watcher_offers_stop_sharing_first(page):
    assert page["card"] == {"title": "Handheld", "text": "Handheld is watching this screen.",
                            "items": ["Stop sharing", "Close"], "sel": 0}


def test_stop_sharing_posts_and_redraws_from_the_answer(page):
    assert page["posts"] == [{"screen": "d000000000a11"}]
    assert page["after"]["card"] is None        # the card is closed
    assert page["watchers"] == []               # from the runner's answer
    assert page["tileAfter"] == 2               # the badge lost the watcher
    assert page["headings"] == ["Screens"]
    assert page["names"] == ["The TV", "Phone"]


def test_a_watcher_that_leaves_closes_its_card_on_the_next_poll(page):
    assert page["open"] == "d000000000a11"
    assert page["left"] is None
    # The page is still the Join page, with the screens: no stray card.
    assert page["polls"] == ["ok:Open", "back:Home"]


def test_a_home_nobody_joins_and_nobody_watches_has_no_join_tile(page):
    assert page["none"] == ["es-de", "store", "settings"]
