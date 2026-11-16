"""`household.py set` (what `./couchdogs password` runs in the runner container):
it writes the same file the runner reads, and never prints a typed password."""
import json
import os
import subprocess
import sys

from conftest import STACK
from household import Household

SCRIPT = STACK / "runner" / "household.py"


def run(state, stdin, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *(args or ("set",))], input=stdin, capture_output=True,
        text=True, env={**os.environ, "STATE_DIR": str(state)}, timeout=60,
    )


def test_set_from_stdin_is_accepted_by_check_and_not_printed(tmp_path):
    r = run(tmp_path, "correct horse battery\n")
    assert r.returncode == 0, r.stderr
    assert "correct" not in r.stdout + r.stderr
    assert Household(tmp_path / "household.json").check("correct horse battery")
    assert "Signed-in" not in r.stdout


def test_second_set_tells_phones_to_sign_in_again_and_ends_sessions(tmp_path):
    run(tmp_path, "first password here\n")
    h = Household(tmp_path / "household.json")
    token = h.login("first password here")
    r = run(tmp_path, "second password here\n")
    assert "Signed-in phones must sign in again." in r.stdout
    assert not h.session_ok(token)


def test_empty_makes_three_words_and_prints_them(tmp_path):
    r = run(tmp_path, "\n")
    assert r.returncode == 0, r.stderr
    line = [l for l in r.stdout.splitlines() if l.startswith("Household password: ")][0]
    words = line.removeprefix("Household password: ")
    assert len(words.split()) == 3
    assert Household(tmp_path / "household.json").check(words)


def test_too_short_stores_nothing(tmp_path):
    r = run(tmp_path, "short\n")
    assert r.returncode == 1
    assert r.stderr.count("\n") == 1 and "8" in r.stderr
    assert not (tmp_path / "household.json").exists()


def test_too_long_keeps_the_old_one(tmp_path):
    run(tmp_path, "first password here\n")
    r = run(tmp_path, "x" * 200 + "\n")
    assert r.returncode == 1 and r.stderr.count("\n") == 1
    assert Household(tmp_path / "household.json").check("first password here")


def test_other_arguments_give_usage(tmp_path):
    for args in (("show",), ("set", "x"), ()):
        r = run(tmp_path, "", *(args or ("--",)))
        assert r.returncode == 2 and "usage" in r.stderr
    assert not (tmp_path / "household.json").exists()
