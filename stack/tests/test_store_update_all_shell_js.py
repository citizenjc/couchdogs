"""stack/shell/web/shell.js: "Update all" on the Store page.

When two or more apps have an update, an update app's card offers one
"Update all (N)" item. The runner queues installs one at a time, so the page
posts them one by one and stops at the first refusal, naming that app.
"""
import json
import shutil
import subprocess

import pytest

from test_store_shell_js import HARNESS, SHELL_JS

PROBE = r"""
sandbox.process = process;
const probe = `
  (async () => {
    const out = {};
    const app = (id, state) => ({ id, title: id.toUpperCase(), kind: "play", state,
      about: "About " + id, size: 1024 ** 3, uses: [], progress: null, error: null });
    const installPosts = () => posts.filter(([path]) => path === "/api/store/install");
    let posts = [];
    api = async (path, body) => { posts.push([path, body]); return {}; };

    // Two updates: one item on any update app's card, on top of its own Update.
    store = { apps: [app("a", "update"), app("b", "update"), app("c", "install")],
              row: 0, col: 0, storeError: "" };
    drawn = "";
    renderStore();
    focusStoreApp("a");
    card = null;
    storePlay();
    out.items = card.items.map((item) => item.label);

    // It queues each one, in the catalogue's order.
    card.items.find((item) => item.label === "Update all (2)").run();
    await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
    out.posts = installPosts();

    // One update only: the item is not offered (only the app's own Update).
    store.apps = [app("a", "update"), app("c", "install")];
    focusStoreApp("a");
    card = null;
    storePlay();
    out.one = card.items.map((item) => item.label);

    // The first refusal stops the queue, names that app and sends no more.
    posts = [];
    let failed = null;
    fail = (title, e) => { failed = [title, e.message]; };
    api = async (path, body) => {
      posts.push([path, body]);
      if (body.app_id === "a") throw new Error("no room");
      return {};
    };
    store.apps = [app("a", "update"), app("b", "update")];
    focusStoreApp("a");
    card = null;
    storePlay();
    card.items.find((item) => item.label === "Update all (2)").run();
    await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
    out.refused = { posts: installPosts(), failed };
    return out;
  })()
`;
vm.runInContext(probe, sandbox).then((out) => process.stdout.write(JSON.stringify(out)));
"""


@pytest.fixture(scope="module")
def page():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    harness = HARNESS[:HARNESS.index("const probe")] + PROBE
    run = subprocess.run([node, "-e", harness, str(SHELL_JS)],
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_two_updates_offer_one_update_all_item(page):
    assert page["items"] == ["Update", "Update all (2)", "Uninstall", "Close"]
    assert page["one"] == ["Update", "Uninstall", "Close"]


def test_update_all_queues_each_app(page):
    assert page["posts"] == [
        ["/api/store/install", {"app_id": "a"}],
        ["/api/store/install", {"app_id": "b"}],
    ]


def test_update_all_stops_at_the_first_refusal(page):
    refused = page["refused"]
    assert refused["posts"] == [["/api/store/install", {"app_id": "a"}]]
    assert refused["failed"] == ["Cannot update A", "no room"]
