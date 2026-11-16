import sys
from pathlib import Path

STACK = Path(__file__).resolve().parent.parent
REPO = STACK.parent
sys.path.insert(0, str(STACK / "runner"))
sys.path.insert(0, str(STACK / "padd"))


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _runner_apps_dir(tmp_path_factory, monkeypatch):
    """The runner's /couchdogs/apps in a tmp dir, and no real chown (tests are
    not root): a launch makes the app's home there."""
    import runner

    apps = tmp_path_factory.mktemp("apps")
    monkeypatch.setattr(runner, "APPS_DIR", str(apps))
    monkeypatch.setattr(runner.os, "chown", lambda path, uid, gid: None)
