"""stack/shell/web/shell.js: the first-run wizard and the sign-in code card (M7c, ADR 0031).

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
  // style: the sign-in code card sets the countdown bar's width in place.
  return { className: "", textContent: "", style: {}, append() {}, remove() {}, onclick: null };
}

const posts = [];
let household = { status: 404, body: {} }; // the page's own first poll must not decide
let wizardReply = { status: 200, body: {} };
let homeReply = null; // null: /api/home never answers
const CODE = "123456";
let codeAddress = "http://box:8970";
const timeouts = []; // what setTimeout queued, so a test can let 5 s pass
function reply(status, body) { return Promise.resolve({ ok: status === 200, status, json: async () => body }); }
function fakeFetch(path, opts) {
  if (opts && opts.body) posts.push([path, JSON.parse(opts.body)]);
  if (path === "/api/household") return reply(household.status, household.body);
  if (path === "/api/household/code") return reply(200, { code: CODE, expires_in: 45, address: codeAddress });
  if (path === "/api/household/signout") return reply(200, {});
  if (path === "/api/household/wizard") return reply(wizardReply.status, wizardReply.body);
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
  setTimeout(fn) { timeouts.push(fn); return 0; },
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

  household = { status: 200, body: { wizard: true, web_port: 8970, ...CARDS } };
  run("checkWizard()"); await tick(); await tick();
  const pages = [];
  const view = () => JSON.parse(run("JSON.stringify(wizardView())"));
  const press = async (a) => { run(`input(${JSON.stringify(a)})`); await tick(); await tick(); };
  pages.push(view());
  await press("ok"); pages.push(view());                   // watch
  await press("ok"); await press("down"); await press("down");
  pages.push(view());                                      // plex on, row on Next
  await press("ok"); pages.push(view());                   // play
  await press("ok"); await press("down"); await press("ok"); pages.push(view()); // es-de on, to phone
  out.phoneText = view().text;
  await press("ok"); pages.push(view());                   // install
  await press("back"); out.backToPhone = view().page;
  await press("ok");
  await press("ok");                                       // Start
  out.pages = pages;
  out.posts = posts.slice();
  out.afterStart = { wizard: run("wizard"), decided: run("wizardDecided"), store: run("store !== null") };
  run("closeStore()");  // the next scenarios start from Home

  // An empty store with no token: the wizard says why instead of nothing.
  run("wizardDecided = false");
  household = { status: 200, body: { wizard: true, web_port: 8970,
                                     store_error: "Store needs a token: run ./couchdogs store-token on the host",
                                     watch: [], play: [] } };
  run("checkWizard()"); await tick(); await tick();
  await press("ok"); out.emptyWatch = view();
  await press("ok"); out.emptyPlay = view();

  // A web_url on the phone page, and zero picks.
  posts.length = 0;
  run("wizardDecided = false");
  run("wizard = null");
  household = { status: 200, body: { wizard: true, web_port: 8970,
                                     web_url: "http://box:8970", watch: [], play: [] } };
  run("checkWizard()"); await tick(); await tick();
  for (let i = 0; i < 3; i += 1) await press("ok");
  out.setView = view();
  await press("ok"); await press("ok");
  out.setPosts = posts.slice();

  // Another home finished the wizard meanwhile: 409 "already done" is done,
  // not an error card over the home.
  posts.length = 0;
  run("wizardDecided = false");
  run("wizard = null");
  household = { status: 200, body: { wizard: true, web_port: 8970, watch: [], play: [] } };
  run("checkWizard()"); await tick(); await tick();
  for (let i = 0; i < 4; i += 1) await press("ok");         // to the install page
  wizardReply = { status: 409, body: { error: "the wizard is already done" } };
  await press("ok"); await tick(); await tick();            // Start
  out.doneElsewhere = { card: run("card && card.title"), wizard: run("wizard !== null"),
                        decided: run("wizardDecided") };
  wizardReply = { status: 200, body: {} };

  // wizard:false decides for good.
  run("wizardDecided = false");
  household = { status: 200, body: { wizard: false, web_port: 8970, watch: [], play: [] } };
  run("checkWizard()"); await tick(); await tick();
  out.doneDecided = run("wizardDecided");
  out.doneWizard = run("wizard");

  // Opened before the store list was verified (no token yet): a later poll
  // brings the cards and drops the line, and one that says "no wizard" (apps
  // are here after all) closes it.
  run("wizardDecided = false; wizard = null");
  household = { status: 200, body: { wizard: true, web_port: 8970,
                                     store_error: "Store needs a token: run ./couchdogs store-token on the host",
                                     watch: [], play: [] } };
  run("checkWizard()"); await tick(); await tick();
  await press("ok"); out.lateBefore = view();
  household = { status: 200, body: { wizard: true, web_port: 8970, ...CARDS } };
  run("checkWizard()"); await tick(); await tick();
  out.lateAfter = view();
  household = { status: 200, body: { wizard: false, web_port: 8970, watch: [], play: [] } };
  run("checkWizard()"); await tick(); await tick();
  out.lateClosed = { wizard: run("wizard"), decided: run("wizardDecided") };

  // The Settings page's Sign-in code row (ADR 0031): the code big, where to type
  // it, the minute running out, and a poll every 5 s that keeps the window a
  // typed code works in open.
  posts.length = 0;
  timeouts.length = 0;
  run("shared.tv = true; shared.household = true; shared.joinable = true; settingsPage = { row: 2 }; settingsPlay();");
  out.settingLabels = run("settingsRows().map((r) => r.label)");
  await tick(); await tick();
  const at = (id, prop) => run("document.getElementById(" + JSON.stringify(id) + ")." + prop);
  const textOf = (id) => at(id, "textContent");
  const widthOf = (id) => at(id, "style.width");
  out.codeCard = { kind: run("card.kind"), title: run("card.title"),
                   code: textOf("code"), line: textOf("codetext"), bar: widthOf("codebar"),
                   hints: run("JSON.parse(hinted)") };
  out.codePosts = posts.filter((p) => p[0] === "/api/household/code").length;
  timeouts.splice(0).forEach((fn) => fn());                 // 5 s later: the poll again
  await tick(); await tick();
  out.codePostsAfterPoll = posts.filter((p) => p[0] === "/api/household/code").length;

  // No WEB_URL: the card names the page instead of an address.
  codeAddress = null;
  run("close(); openCode()");
  await tick(); await tick();
  out.codeNoAddress = textOf("codetext");

  // X: every browser signs in again, and the card says so (it asks nothing).
  posts.length = 0;
  await press("alt");
  await tick(); await tick();
  out.signoutPost = posts.filter((p) => p[0] === "/api/household/signout");
  out.signedOutLine = textOf("codetext");
  run("close()");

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
    assert names == ["welcome", "watch", "watch", "play", "phone", "install"]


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


def test_the_phone_page_says_where_to_type_the_code(seen):
    # ADR 0031: the page's address and where the code is. No words, no X, and no
    # device types: any screen shows the same code.
    page = seen["pages"][4]
    assert page["page"] == "phone"
    assert page["title"] == "Phone or laptop"
    assert "sign-in code from Settings on any Couchdogs screen" in page["text"]
    assert page["hints"] == [["ok", "Next"], ["back", "Back"]]
    assert "words" not in page and "address" not in page
    assert "words" not in seen["phoneText"]


def test_install_lists_the_picks_and_back_returns_to_the_phone_page(seen):
    assert seen["pages"][5]["text"] == "Installing: Plex, EmulationStation"
    assert seen["backToPhone"] == "phone"


def test_start_posts_the_picks_only_and_opens_the_store(seen):
    assert seen["posts"] == [["/api/household/wizard", {"apps": ["plex", "es-de"]}]]
    # With picks the Store opens, where the installs show their progress.
    assert seen["afterStart"] == {"wizard": None, "decided": True, "store": True}


def test_zero_picks_finish_and_the_phone_page_names_web_url(seen):
    assert seen["setView"]["page"] == "phone"
    assert "http://box:8970" in seen["setView"]["text"]
    # Nothing picked is allowed.
    assert seen["setPosts"] == [["/api/household/wizard", {"apps": []}]]


def test_no_wizard_is_decided_for_good(seen):
    assert seen["doneDecided"] is True and seen["doneWizard"] is None


def test_settings_holds_the_sign_in_code_and_its_card(seen):
    assert "Sign-in code" in seen["settingLabels"]
    assert "Household password" not in seen["settingLabels"]
    card = seen["codeCard"]
    assert card["kind"] == "code" and card["title"] == "Sign-in code"
    assert card["code"] == "123 456"  # spaced the way it is said out loud
    assert card["line"] == "Type it on http://box:8970 from a phone or laptop on this network."
    assert card["bar"] == "75%"  # 45 s of the minute left
    assert card["hints"] == [["ok", "Close"], ["alt", "Sign out every browser"], ["back", "Close"]]


def test_the_card_polls_while_it_is_up_so_the_code_stays_typable(seen):
    # Asking for the code is what opens the window a typed one works in; the
    # card asks again every 5 s while it is open.
    assert seen["codePosts"] >= 1
    assert seen["codePostsAfterPoll"] == seen["codePosts"] + 1


def test_the_card_says_the_page_when_no_address_is_known(seen):
    assert seen["codeNoAddress"] == ("Type it on the Couchdogs page from a phone or laptop "
                                     "on this network.")


def test_x_signs_out_every_browser_and_the_card_says_so(seen):
    assert seen["signoutPost"] == [["/api/household/signout", {}]]
    assert seen["signedOutLine"] == "Every browser must sign in again."


def test_no_em_dashes_in_the_page():
    for name in ("shell.js", "shell.css"):
        assert chr(0x2014) not in (STACK / "shell" / "web" / name).read_text()


def test_a_wizard_finished_elsewhere_is_done_not_an_error(seen):
    assert seen["doneElsewhere"] == {"card": None, "wizard": False, "decided": True}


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
