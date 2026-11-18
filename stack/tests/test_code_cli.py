"""`household.py code` (what `./couchdogs code` runs in the runner container):
it prints the code a phone types, opens the two minute window, and never prints
the key or the secret."""
import json
import os
import subprocess
import sys
import time

from conftest import STACK
from household import Household

SCRIPT = STACK / "runner" / "household.py"


def run(state, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *(args or ("code",))], capture_output=True,
        text=True, env={**os.environ, "STATE_DIR": str(state)}, timeout=60,
    )


def code_of(stdout):
    return [l for l in stdout.splitlines() if l.startswith("Sign-in code: ")][0].removeprefix(
        "Sign-in code: ")


def test_code_prints_a_code_a_phone_can_sign_in_with(tmp_path):
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    code = code_of(r.stdout)
    assert len(code) == 6 and set(code) <= set("0123456789")
    assert "about 2 minutes" in r.stdout
    # The same file the runner reads: the window is open, so the code works, and
    # a session comes back.
    h = Household(tmp_path / "household.json")
    assert h.shown() is True
    assert h.check(code) is True
    assert h.session_ok(h.login(code)) is True


def test_the_host_window_is_two_minutes(tmp_path):
    before = time.time()
    run(tmp_path)
    data = json.loads((tmp_path / "household.json").read_text())
    assert before + 119 <= data["shown_until"] <= time.time() + 121


def test_the_key_is_kept_between_runs(tmp_path):
    # A new key each run would make each printed code dead at once.
    run(tmp_path)
    key = json.loads((tmp_path / "household.json").read_text())["code_key"]
    run(tmp_path)
    assert json.loads((tmp_path / "household.json").read_text())["code_key"] == key


def test_the_host_command_code_works_once(tmp_path):
    # ./couchdogs code opens the same window a card does, and a sign-in spends it
    # (ADR 0031): printed once, used once.
    r = run(tmp_path)
    code = code_of(r.stdout)
    h = Household(tmp_path / "household.json")
    assert h.login(code) is not None
    assert h.shown() is False
    assert h.login(code) is None


def test_it_works_with_no_household_file_yet(tmp_path):
    # A household with no screen may never have opened the wizard.
    r = run(tmp_path / "state")
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "state" / "household.json").exists()


def test_nothing_but_the_code_is_printed(tmp_path):
    r = run(tmp_path)
    data = json.loads((tmp_path / "household.json").read_text())
    out = r.stdout + r.stderr
    assert data["code_key"] not in out
    assert data["secret"] not in out


def test_other_arguments_give_usage(tmp_path):
    for args in (("show",), ("set",), ("--",)):
        r = run(tmp_path, *args)
        assert r.returncode == 2 and "usage" in r.stderr, args
    assert not (tmp_path / "household.json").exists()
