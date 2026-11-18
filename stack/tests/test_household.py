import hashlib
import json
import os
import stat
import time
from pathlib import Path

import pytest

import household
from household import Household

WORDS = Path(household.__file__).parent / "words.txt"


def make(tmp_path):
    return Household(tmp_path / "state" / "household.json")


def test_no_file_means_no_password_and_no_wizard_done(tmp_path):
    h = make(tmp_path)
    assert h.password_set is False
    assert h.wizard_done is False
    assert h.check("anything at all") is False
    assert h.login("anything at all") is None
    assert h.session_ok("1.2.3") is False


def test_set_and_check_password_case_and_space_insensitive(tmp_path):
    h = make(tmp_path)
    h.set_password("acid acorn acre")
    assert h.password_set is True
    assert h.check("Acid Acorn Acre ") is True
    # Phone keyboards: no spaces, double spaces, a capital at the start.
    assert h.check("acidacornacre") is True
    assert h.check("Acid  acorn   acre") is True
    assert h.check("acid acorn acr") is False
    assert h.check(None) is False
    assert h.check(12345678) is False


def test_too_short_and_too_long_passwords_refused(tmp_path):
    h = make(tmp_path)
    for bad in ("short", "   1234567   ", "x" * 129, None, 12345678):
        with pytest.raises(ValueError):
            h.set_password(bad)
    assert h.password_set is False
    h.set_password("x" * 128)
    h.set_password("  12345678  ")
    assert h.check("12345678")


def test_file_is_0600_and_holds_no_password_text(tmp_path):
    h = make(tmp_path)
    h.set_password("acid acorn acre")
    p = h.path
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    raw = p.read_text()
    assert "acid" not in raw and "acorn" not in raw
    data = json.loads(raw)
    assert set(data["password"]) == {"salt", "hash", "n", "r", "p", "norm"}
    assert (data["password"]["n"], data["password"]["r"], data["password"]["p"]) == (16384, 8, 1)
    assert len(bytes.fromhex(data["password"]["salt"])) == 16
    assert len(bytes.fromhex(data["secret"])) == 32
    assert data["wizard_done"] is False
    assert [f.name for f in p.parent.iterdir()] == [p.name]  # no temp left


def test_login_gives_token_that_session_ok_accepts(tmp_path):
    h = make(tmp_path)
    h.set_password("acid acorn acre")
    assert h.login("wrong password") is None
    token = h.login("ACID acorn acre")
    expiry, rnd, mac = token.split(".")
    assert int(expiry) > time.time() + 29 * 86400
    assert len(rnd) == 16 and len(mac) == 64
    assert h.session_ok(token) is True
    assert h.session_ok(None) is False
    assert h.session_ok("") is False


def test_tampered_expired_and_old_secret_tokens_refused(tmp_path, monkeypatch):
    h = make(tmp_path)
    h.set_password("acid acorn acre")
    token = h.login("acid acorn acre")
    expiry, rnd, mac = token.split(".")
    assert h.session_ok(f"{int(expiry) + 1}.{rnd}.{mac}") is False
    assert h.session_ok(f"{expiry}.{rnd}.{'0' * 64}") is False
    assert h.session_ok(f"{expiry}.{rnd}") is False
    assert h.session_ok(f"x.{rnd}.{mac}") is False
    # Expired: the clock moves past the expiry.
    real = time.time()
    monkeypatch.setattr(time, "time", lambda: real + 31 * 86400)
    assert h.session_ok(token) is False
    monkeypatch.undo()
    assert h.session_ok(token) is True
    # A new password makes a new secret: every old session ends.
    h.set_password("another long password")
    assert h.session_ok(token) is False
    assert h.session_ok(h.login("another long password")) is True


def test_suggest_gives_three_different_listed_words(tmp_path):
    h = make(tmp_path)
    listed = set(WORDS.read_text().split("\n"))
    for _ in range(50):
        words = h.suggest()
        assert len(words) == 3 and len(set(words)) == 3
        assert set(words) <= listed


def test_words_file_is_the_eff_short_list():
    raw = WORDS.read_bytes()
    assert len(raw.decode().splitlines()) == 1296
    assert hashlib.sha256(raw).hexdigest() == (
        "36ecca49e4fa20ca84b176c32f2e9c82f98f446585190e75f9879a95c08247bf")


@pytest.mark.parametrize("content", [b"", b"not json", b"\xff\xfe", b"[1, 2]",
                                     b'{"password": 5, "secret": 7, "wizard_done": "x"}'])
def test_junk_or_unreadable_file_acts_as_empty_and_logs_once(tmp_path, capsys, content):
    h = make(tmp_path)
    h.path.parent.mkdir(parents=True)
    h.path.write_bytes(content)
    for _ in range(2):
        assert h.password_set is False
        assert h.wizard_done is False
        assert h.check("whatever it is") is False
        assert h.session_ok("1.2.3") is False
    err = capsys.readouterr().err
    lines = [l for l in err.splitlines() if l.startswith("runner: household:")]
    assert len(lines) == 1
    # Junk is replaced by a good write, never a crash.
    h.set_password("a fine password")
    assert h.check("a fine password")


def test_unreadable_path_acts_as_empty(tmp_path, capsys):
    h = make(tmp_path)
    h.path.mkdir(parents=True)  # a directory where the file should be
    assert h.password_set is False
    assert h.wizard_done is False
    assert h.suggest()
    assert capsys.readouterr().err.count("runner: household:") == 1


def test_log_never_holds_secrets(tmp_path, capsys):
    h = make(tmp_path)
    h.set_password("acid acorn acre")
    h.login("acid acorn acre")
    h.check("nope")
    assert "acid" not in capsys.readouterr().err


def test_finish_wizard_persists_and_keeps_password(tmp_path):
    h = make(tmp_path)
    h.finish_wizard()
    assert h.wizard_done is True
    assert h.password_set is False
    h.set_password("acid acorn acre")
    token = h.login("acid acorn acre")
    h.finish_wizard()
    again = make(tmp_path)
    assert again.wizard_done is True
    assert again.check("acid acorn acre")
    assert again.session_ok(token)
    assert stat.S_IMODE(os.stat(again.path).st_mode) == 0o600
    # Setting a password later does not reset the wizard.
    again.set_password("another long password")
    assert again.wizard_done is True


def test_concurrent_writes_lose_nothing(tmp_path):
    # set_password and finish_wizard each read, change one key and write: the
    # lock keeps one from writing back the other's old copy.
    import threading
    for i in range(10):
        h = make(tmp_path / str(i))
        threads = [threading.Thread(target=h.set_password, args=("acid acorn acre",)),
                   threading.Thread(target=h.finish_wizard)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert h.password_set is True and h.wizard_done is True


def test_at_most_two_scrypt_runs_at_once(tmp_path, monkeypatch):
    # Final review C1: each check costs 16 MiB; parallel logins must not add up
    # past the runner's memory cap.
    import threading
    import time
    h = household.Household(tmp_path / "household.json")
    h.set_password("acid acorn acre")
    real = household.hashlib.scrypt
    state = {"now": 0, "most": 0}
    guard = threading.Lock()

    def slow(*a, **kw):
        with guard:
            state["now"] += 1
            state["most"] = max(state["most"], state["now"])
        time.sleep(0.05)
        with guard:
            state["now"] -= 1
        return real(*a, **kw)

    monkeypatch.setattr(household.hashlib, "scrypt", slow)
    threads = [threading.Thread(target=h.check, args=("wrong words here",)) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert state["most"] == 2


def test_a_password_hashed_before_norm_keeps_its_old_rule(tmp_path):
    import household
    h = make(tmp_path)
    h.path.parent.mkdir(parents=True, exist_ok=True)
    salt = b"s" * 16
    digest = household._scrypt("acid acorn acre", salt, **household.SCRYPT).hex()
    h.path.write_text(json.dumps({"password": {"salt": salt.hex(), "hash": digest,
                                               **household.SCRYPT}, "secret": "ab" * 32}))
    assert h.check(" Acid Acorn Acre") is True
    assert h.check("acidacornacre") is False  # the spaces were part of that hash
    h.path.write_text(json.dumps({"password": {"salt": salt.hex(), "hash": digest,
                                               **household.SCRYPT, "norm": "other"}}))
    assert h.password_set is False  # an unknown rule is a malformed entry
