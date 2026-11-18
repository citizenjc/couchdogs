"""stack/shell/web/shell.js: the first-run wizard and the password card (M7c).

Same method as test_store_shell_js.py: the page runs in Node with a stub
document, its own functions are asked directly, and `fetch` is a script that
answers the runner's routes and records what the page posts.
"""
import json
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
  return { className: "", textContent: "", append() {}, remove() {}, onclick: null };
}

const posts = [];
let household = { status: 404, body: {} }; // the page's own first poll must not decide
let wordsCall = 0;
let wizardReply = { status: 200, body: {} };
let homeReply = null; // null: /api/home never answers
function reply(status, body) { return Promise.resolve({ ok: status === 200, status, json: async () => body }); }
function fakeFetch(path, opts) {
  if (opts && opts.body) posts.push([path, JSON.parse(opts.body)]);
  if (path === "/api/household") return reply(household.status, household.body);
  if (path === "/api/household/words") { wordsCall += 1; return reply(200, { words: ["w" + wordsCall, "x" + wordsCall, "y" + wordsCall] }); }
  if (path === "/api/household/wizard") return reply(wizardReply.status, wizardReply.body);
  if (path === "/api/household/password") return reply(200, {});
  if (path === "/api/home" && homeReply) return reply(homeReply.status, homeReply.body);
  return new Promise(() => {}); // /api/home never answers: nothing else matters here
}

const sandbox = {
  console,
  document: {
    getElementById: stub,
    documentElement: { style: { setProperty() {} } },
    addEventListener() {},
    createElement: node,
    createTextNode: (text) => ({ text }),
    querySelectorAll: () => [],
  },
  navigator: { getGamepads: () => [] },
  requestAnimationFrame() {},
  setInterval() { return 0; },
  setTimeout() { return 0; },
  clearTimeout() {},
  // Each call is a second later, so the page's double-press guard never merges two presses.
  performance: { now: (() => { let t = 100000; return () => (t += 1000); })() },
  fetch: fakeFetch,
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
const run = (code) => vm.runInContext(code, sandbox);
const tick = () => new Promise((r) => setImmediate(r));
const out = {};

const CARDS = {
  watch: [{ id: "plex", title: "Plex", icon: "i", about: "Your library", size: 2147483648 },
          { id: "jellyfin", title: "Jellyfin", icon: "i", about: "Media", size: 1073741824 }],
  play: [{ id: "es-de", title: "EmulationStation", icon: "i", about: "Retro games", size: 6442450944 }],
};

(async () => {
  // A refusal means the normal home: no wizard.
  household = { status: 404, body: { error: "no such screen" } };
  run("checkWizard()"); await tick(); await tick();
  out.refusedWizard = run("wizard");
  out.refusedDecided = run("wizardDecided");

  household = { status: 200, body: { password_set: false, wizard: true, web_port: 8970, ...CARDS } };
  run("checkWizard()"); await tick(); await tick();
  const pages = [];
  const view = () => JSON.parse(run("JSON.stringify(wizardView())"));
  const press = async (a) => { run(`input(${JSON.stringify(a)})`); await tick(); await tick(); };
  pages.push(view());
  await press("ok"); pages.push(view());                   // watch
  await press("ok"); await press("down"); await press("down");
  pages.push(view());                                      // plex on, row on Next
  await press("ok"); pages.push(view());                   // play
  await press("ok"); await press("down"); await press("ok"); pages.push(view()); // es-de on, to password
  out.words1 = view().words;
  await press("alt"); out.words2 = view().words;
  out.addressNoUrl = view().address;
  await press("ok"); pages.push(view());                   // install
  await press("back"); out.backToPassword = view().page;
  await press("ok");
  await press("ok");                                       // Start
  out.pages = pages;
  out.posts = posts.filter((p) => p[0] !== "/api/household/words");
  out.afterStart = { wizard: run("wizard"), decided: run("wizardDecided"), store: run("store !== null") };
  run("closeStore()");  // the next scenarios start from Home

  // An empty store with no token: the wizard says why instead of nothing.
  run("wizardDecided = false");
  household = { status: 200, body: { password_set: true, wizard: true, web_port: 8970,
                                     store_error: "Store needs a token: run ./couchdogs store-token on the host",
                                     watch: [], play: [] } };
  run("checkWizard()"); await tick(); await tick();
  await press("ok"); out.emptyWatch = view();
  await press("ok"); out.emptyPlay = view();

  // Password already set, a web_url, and zero picks.
  posts.length = 0;
  run("wizardDecided = false");
  run("wizard = null");
  household = { status: 200, body: { password_set: true, wizard: true, web_port: 8970,
                                     web_url: "http://box:8970", watch: [], play: [] } };
  run("checkWizard()"); await tick(); await tick();
  for (let i = 0; i < 3; i += 1) await press("ok");
  out.setView = view();
  await press("ok"); await press("ok");
  out.setPosts = posts.slice();

  // Final review I1: the CLI set a password while the TV showed words. The
  // runner refuses (409); the page reads the household again and stops
  // showing words that were never stored.
  posts.length = 0;
  run("wizardDecided = false");
  household = { status: 200, body: { password_set: false, wizard: true, web_port: 8970, watch: [], play: [] } };
  run("checkWizard()"); await tick(); await tick();
  for (let i = 0; i < 3; i += 1) await press("ok");          // to the password page, words shown
  out.raceWordsShown = view().words;
  await press("ok");                                       // install page
  wizardReply = { status: 409, body: { error: "a household password is already set" } };
  household = { status: 200, body: { password_set: true, wizard: true, web_port: 8970, watch: [], play: [] } };
  await press("ok"); await tick(); await tick();           // Start: refused
  out.raceAfter = { open: run("wizard !== null"), passwordSet: run("wizard.passwordSet") };
  out.raceCard = run("card && [card.kind, card.title]");
  await press("ok");                                       // closes the error card
  await press("back");
  out.raceView = view();
  wizardReply = { status: 200, body: {} };
  await press("ok"); await press("ok");                    // Start again
  out.racePosts = posts.filter((p) => p[0] === "/api/household/wizard");

  // wizard:false decides for good.
  run("wizardDecided = false");
  household = { status: 200, body: { password_set: true, wizard: false, web_port: 8970, watch: [], play: [] } };
  run("checkWizard()"); await tick(); await tick();
  out.doneDecided = run("wizardDecided");
  out.doneWizard = run("wizard");

  // Opened before the store list was verified (no token yet): a later poll
  // brings the cards and drops the line, and one that says "no wizard" (apps
  // are here after all) closes it.
  run("wizardDecided = false; wizard = null");
  household = { status: 200, body: { password_set: true, wizard: true, web_port: 8970,
                                     store_error: "Store needs a token: run ./couchdogs store-token on the host",
                                     watch: [], play: [] } };
  run("checkWizard()"); await tick(); await tick();
  await press("ok"); out.lateBefore = view();
  household = { status: 200, body: { password_set: true, wizard: true, web_port: 8970, ...CARDS } };
  run("checkWizard()"); await tick(); await tick();
  out.lateAfter = view();
  household = { status: 200, body: { password_set: true, wizard: false, web_port: 8970, watch: [], play: [] } };
  run("checkWizard()"); await tick(); await tick();
  out.lateClosed = { wizard: run("wizard"), decided: run("wizardDecided") };

  // The Settings page's Household password row (ADR 0029: the TV's own options
  // moved there from the app's Options menu).
  posts.length = 0;
  run("shared.tv = true; shared.household = true; shared.joinable = true; settingsPage = { row: 2 }; settingsPlay();");
  out.settingLabels = run("settingsRows().map((r) => r.label)");
  await tick(); await tick();
  out.cardKind = run("card && card.kind");
  const w1 = run("card.words.join(' ')");
  await press("alt"); const w2 = run("card.words.join(' ')");
  out.changedWords = w1 !== w2;
  out.hintsBefore = run("JSON.parse(hinted)");
  await press("ok");
  out.passwordPosts = posts.filter((p) => p[0] === "/api/household/password");
  out.savedText = run("card.text");
  out.expected = w2;
  out.hintsAfter = run("JSON.parse(hinted)");

  // The runner restarting (a few seconds) raises "Cannot load the apps" once;
  // the first home that loads again takes that card away, but not another card.
  run("close(); wizard = null; wizardDecided = true; store = null; polling = false");
  homeReply = { status: 500, body: { error: "runner is not reachable (URLError)" } };
  run("refresh()"); await tick(); await tick();
  out.downCard = run("card && card.title");
  homeReply = { status: 200, body: { apps: [] } };
  run("refresh()"); await tick(); await tick();
  out.backCard = run("card && card.title");
  homeReply = { status: 500, body: { error: "runner is not reachable (URLError)" } };
  run("refresh()"); await tick(); await tick();
  run("message('Other', 'kept')");
  homeReply = { status: 200, body: { apps: [] } };
  run("refresh()"); await tick(); await tick();
  out.otherCard = run("card && card.title");
  process.stdout.write(JSON.stringify(out));
})();
"""


@pytest.fixture(scope="module")
def seen():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    run = subprocess.run([node, "-e", HARNESS, str(SHELL_JS)],
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_a_refused_household_poll_means_the_normal_home(seen):
    assert seen["refusedWizard"] is None
    assert seen["refusedDecided"] is False  # not a decision: it asks again


def test_five_pages_in_the_specs_order(seen):
    names = [p["page"] for p in seen["pages"]]
    assert names == ["welcome", "watch", "watch", "play", "password", "install"]


def test_welcome_copy(seen):
    first = seen["pages"][0]
    assert first["title"] == "Welcome to Couchdogs"
    assert first["text"] == "Pick what Couchdogs is for."


def test_watch_rows_toggle_and_end_with_next(seen):
    watch = seen["pages"][2]
    assert [r["label"] for r in watch["rows"]] == ["Plex", "Jellyfin", "Next"]
    assert [r.get("on") for r in watch["rows"][:2]] == [True, False]
    assert watch["hints"][0] == ["ok", "Next"]  # focus is on the Next row


def test_play_page_has_the_games_folder_note(seen):
    play = seen["pages"][3]
    assert play["note"] == "Games come from the games folder set with ./couchdogs setup."
    assert "es-de" == play["rows"][0]["id"]


def test_password_page_shows_words_address_and_other_words(seen):
    assert seen["words1"] != seen["words2"] and len(seen["words2"].split()) == 3
    assert seen["addressNoUrl"] == "On a phone or laptop: this machine's address, port 8970"
    page = seen["pages"][4]
    assert ["alt", "Other words"] in page["hints"]


def test_install_lists_the_picks_and_back_returns_to_the_password(seen):
    assert seen["pages"][5]["text"] == "Installing: Plex, EmulationStation"
    assert seen["backToPassword"] == "password"


def test_start_posts_picks_in_order_with_the_words_and_opens_the_store(seen):
    assert len(seen["posts"]) == 1
    path, body = seen["posts"][0]
    assert path == "/api/household/wizard"
    assert body["apps"] == ["plex", "es-de"]
    assert body["password"] == seen["words2"]
    # With picks the Store opens, where the installs show their progress.
    assert seen["afterStart"] == {"wizard": None, "decided": True, "store": True}


def test_a_password_already_set_sends_null_and_shows_web_url_page(seen):
    assert seen["setView"]["text"] == "A household password is set"
    assert seen["setView"]["words"] is None
    # Nothing picked is allowed.
    assert seen["setPosts"] == [["/api/household/wizard", {"apps": [], "password": None}]]


def test_no_wizard_is_decided_for_good(seen):
    assert seen["doneDecided"] is True and seen["doneWizard"] is None


def test_settings_holds_household_password_and_the_card_saves(seen):
    assert "Household password" in seen["settingLabels"]
    assert seen["cardKind"] == "password"
    assert seen["changedWords"] is True
    assert ["alt", "Other words"] in seen["hintsBefore"]
    assert seen["passwordPosts"] == [["/api/household/password", {"password": seen["expected"]}]]
    assert seen["savedText"] == "Saved. Signed-in phones must sign in again."
    assert seen["hintsAfter"] == [["ok", "OK"]]


def test_no_em_dashes_in_the_page():
    for name in ("shell.js", "shell.css"):
        assert chr(0x2014) not in (STACK / "shell" / "web" / name).read_text()


def test_a_password_set_meanwhile_is_read_again_after_a_refused_start(seen):
    assert seen["raceWordsShown"]
    assert seen["raceAfter"] == {"open": True, "passwordSet": True}
    assert seen["raceCard"] == ["message", "Cannot finish"]
    assert seen["raceView"]["text"] == "A household password is set" and seen["raceView"]["words"] is None
    first, second = seen["racePosts"]
    assert first[1]["password"] == seen["raceWordsShown"]
    assert second == ["/api/household/wizard", {"apps": [], "password": None}]


def test_an_empty_store_says_it_needs_a_token(seen):
    # ADR 0030: no token means no catalogue; the wizard says so instead of
    # drawing two pages with nothing to pick.
    line = "Store needs a token: run ./couchdogs store-token on the host"
    assert seen["emptyWatch"]["text"] == line
    assert seen["emptyPlay"]["text"] == line
    assert seen["emptyPlay"]["note"] == line


def test_an_open_wizard_takes_the_store_list_when_it_comes(seen):
    assert "token" in seen["lateBefore"]["text"]
    assert "token" not in json.dumps(seen["lateAfter"])
    assert "Plex" in json.dumps(seen["lateAfter"])


def test_an_open_wizard_closes_when_the_runner_says_apps_are_here(seen):
    assert seen["lateClosed"] == {"wizard": None, "decided": True}


def test_the_runner_down_card_goes_when_the_runner_is_back(seen):
    assert seen["downCard"] == "Cannot load the apps"
    assert seen["backCard"] is None
    assert seen["otherCard"] == "Other"
