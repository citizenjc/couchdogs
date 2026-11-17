import json
import sys
from pathlib import Path

import yaml

STACK = Path(__file__).resolve().parent.parent
REPO = STACK.parent
sys.path.insert(0, str(STACK / "runner"))
sys.path.insert(0, str(STACK / "padd"))


import pytest  # noqa: E402


def store_app(rid: str, text: str, source: str | None = None) -> dict:
    """One app entry of a store index, from a recipe's YAML text."""
    data = yaml.safe_load(text)
    store = data.get("store") or {}
    return {"id": rid, "recipe": data, "icon": f"{rid}.svg",
            "redistribute": store.get("redistribute", True),
            "source": source or "0" * 64,
            "image": data.get("image"), "size": None}


def write_store(env: dict, recipes: dict[str, str],
                sources: dict[str, str] | None = None) -> None:
    """A store cache a Runner can read, without a signed index.

    refresh() is what makes a real cache; these tests write the same files,
    because the signature is storeindex's own test's business (ADR 0030).
    """
    apps = [store_app(rid, text, (sources or {}).get(rid)) for rid, text in recipes.items()]
    _write_index(Path(env["STATE_DIR"]), apps)


def add_recipe(env: dict, rid: str, text: str, source: str | None = None) -> None:
    """Add or replace one recipe in the test's store cache."""
    state = Path(env["STATE_DIR"])
    path = state / "store" / "index.json"
    apps = []
    if path.is_file():
        apps = [a for a in json.loads(path.read_text())["apps"] if a["id"] != rid]
    apps.append(store_app(rid, text, source))
    _write_index(state, apps)


def _write_index(state: Path, apps: list[dict]) -> None:
    (state / "store").mkdir(parents=True, exist_ok=True)
    (state / "store" / "index.json").write_text(
        json.dumps({"version": 1, "serial": 7, "apps": apps}))


@pytest.fixture(autouse=True)
def _runner_apps_dir(tmp_path_factory, monkeypatch):
    """The runner's /couchdogs/apps in a tmp dir, and no real chown (tests are
    not root): a launch makes the app's home there."""
    import runner

    apps = tmp_path_factory.mktemp("apps")
    monkeypatch.setattr(runner, "APPS_DIR", str(apps))
    monkeypatch.setattr(runner.os, "chown", lambda path, uid, gid: None)