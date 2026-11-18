"""stack/runner/household.py: the rotating sign-in code and the wizard state (ADR 0031).

No password and no words any more: six digits made from a key in the file and
the minute, and only while a screen (or `./couchdogs code` on the host) shows a
code. The clock is one the test moves, so a minute costs nothing.
"""
import json
import os
import stat
import threading

import pytest

import household
from household import Household

NOW = 1_700_000_000  # an epoch second; the minute is NOW // 60
# The same key in every test that needs today's codes twice: random keys would
# make a "this is not that code" check a one in a million guess.
KEY = bytes(range(32))


class Clock:
    """A clock a test can move: h.clock.now += 60 is a minute later."""

    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


def make(tmp_path, now=NOW):
    return Household(tmp_path / "state" / "household.json", clock=Clock(now))


def test_no_file_means_no_code_and_no_wizard_done(tmp_path):
    h = make(tmp_path)
    assert h.wizard_done is False
    assert h.shown() is False
    # A right code still does nothing while no screen shows one.
    code = h.code()
    assert h.check(code) is False
    assert h.login(code) is None
    assert h.session_ok("1.2.3") is False


def test_the_code_matches_the_rfc_6238_sha256_vectors(tmp_path):
    # RFC 6238's appendix B with its SHA-256 seed: the counters are T/30 there,
    # and the answers are the published eight digit values, whose last six are
    # what a six digit code is. Computed from the RFC, not from this code.
    vectors = ((1, "46119246"), (37037036, "68084774"), (37037037, "67062674"),
               (41152263, "91819424"), (66666666, "90698825"), (666666666, "77737706"))
    key = b"12345678901234567890123456789012"
    for counter, eight in vectors:
        assert household._code(key, counter) == eight[-6:]


def test_the_code_is_six_digits_from_the_minute_and_the_key_is_kept(tmp_path):
    h = make(tmp_path)
    code = h.code()
    assert len(code) == 6 and set(code) <= set("0123456789")
    assert h.code() == code  # the same minute, the same code
    h.clock.now += 60
    assert h.code() != code  # a new minute is a new code
    data = json.loads(h.path.read_text())
    assert len(bytes.fromhex(data["code_key"])) == 32
    assert code not in h.path.read_text()  # made, never stored
    # Another reader of the same file (a restarted runner, the host command)
    # makes the same code: the key is kept, not remade.
    assert make(tmp_path).code(now=NOW + 60) == h.code()


def test_this_minute_or_the_last_but_never_older(tmp_path):
    h = make(tmp_path)
    h.path.parent.mkdir(parents=True)
    h.path.write_text(json.dumps({"code_key": KEY.hex(), "secret": "ab" * 32}))
    h.show(household.CODE_HOST_SECONDS)
    now = NOW - NOW % 60 + 30  # half way into a minute
    this_minute = h.code(now=now)
    before = h.code(now=now - 60)
    older = h.code(now=now - 120)
    assert older not in (this_minute, before)
    assert h.check(this_minute, now=now) is True
    assert h.check(before, now=now) is True  # typed as the minute turned
    assert h.check(older, now=now) is False  # two minutes old is dead
    assert h.check("", now=now) is False
    assert h.check(None, now=now) is False
    assert h.check(123456, now=now) is False


def test_spaces_and_dashes_are_ignored(tmp_path):
    h = make(tmp_path)
    code = h.show()
    assert h.check(code) is True
    assert h.check(code[:3] + " " + code[3:]) is True  # read off the TV
    assert h.check(" " + code[:2] + "-" + code[2:4] + " " + code[4:] + " ") is True
    assert h.check(code[:3] + "\t" + code[3:]) is True
    other = code[:-1] + str((int(code[-1]) + 1) % 10)
    assert h.check(other) is False
    assert h.check(code[:2]) is False


def test_a_code_works_only_while_a_screen_shows_one(tmp_path):
    h = make(tmp_path)
    code = h.code()
    assert h.shown() is False
    assert h.check(code) is False
    assert h.login(code) is None
    # A home asks for the code: its card is up, so the window is open 90 s.
    assert h.show() == code
    assert h.shown() is True
    assert h.check(code) is True
    h.clock.now += 89
    assert h.shown() is True
    h.clock.now += 2
    assert h.shown() is False
    assert h.check(h.code()) is False
    # The card asks again every five seconds, so its window stays open; once it
    # closes (or the home goes away) the code it last showed is dead.
    h.show()
    h.clock.now += 85
    assert h.check(h.code()) is True
    h.clock.now += 6
    assert h.check(h.code()) is False


def test_the_window_is_in_the_file_so_the_host_command_opens_it(tmp_path):
    # ./couchdogs code is its own process in the runner container, reading and
    # writing the same file: the runner's own check must see its window.
    h = make(tmp_path)
    code = h.show(household.CODE_HOST_SECONDS)
    assert household.CODE_HOST_SECONDS == 120
    assert h.check(code) is True
    h.clock.now += 119
    assert h.shown() is True
    h.clock.now += 2
    assert h.shown() is False


def test_a_home_asking_does_not_cut_the_host_commands_window_short(tmp_path):
    h = make(tmp_path)
    h.show(household.CODE_HOST_SECONDS)
    h.clock.now += 10
    h.show()  # a card's 90 s would end at 100 s; the command promised 120
    h.clock.now += 105
    assert h.shown() is True
    h.clock.now += 6
    assert h.shown() is False


def test_a_clock_set_back_closes_the_window(tmp_path):
    # A window written before the clock went back an hour would otherwise stay
    # open for an hour and a half.
    h = make(tmp_path)
    code = h.show()
    h.clock.now -= 3600
    assert h.shown() is False
    assert h.check(code) is False
    assert h.show()  # the next card opens it again, at the new time
    assert h.shown() is True


def test_writes_hold_a_file_lock_against_the_host_command(tmp_path):
    # ./couchdogs code is another process: a thread lock cannot stop it writing
    # back the secret a sign-out has just replaced. Every write waits for the
    # lock file the command holds while it reads and writes.
    import fcntl
    h = make(tmp_path)
    h.show()
    before = json.loads(h.path.read_text())["secret"]
    fd = os.open(h.path.with_name("household.json.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    t = threading.Thread(target=h.sign_out)
    try:
        t.start()
        t.join(0.3)
        assert t.is_alive()  # waiting for the other process
        assert json.loads(h.path.read_text())["secret"] == before
    finally:
        os.close(fd)
    t.join(5)
    assert not t.is_alive()
    assert json.loads(h.path.read_text())["secret"] != before


def test_expires_in_counts_the_minute_down(tmp_path):
    h = make(tmp_path, now=NOW - NOW % 60)
    assert h.expires_in() == 60
    h.clock.now += 15
    assert h.expires_in() == 45
    h.clock.now += 44
    assert h.expires_in() == 1  # never 0: the bar has something to draw
    h.clock.now += 1
    assert h.expires_in() == 60
    # Rounded up: a card that asks again after that long sees the next minute.
    h.clock.now += 15.5
    assert h.expires_in() == 45


def test_file_is_0600_and_holds_the_key_not_the_code(tmp_path):
    h = make(tmp_path)
    code = h.show()
    p = h.path
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    raw = p.read_text()
    data = json.loads(raw)
    assert set(data) == {"code_key", "shown_until", "secret", "wizard_done"}
    assert len(bytes.fromhex(data["code_key"])) == 32
    assert len(bytes.fromhex(data["secret"])) == 32
    assert data["wizard_done"] is False
    assert code not in raw
    # no temp left; the lock file is empty and stays (ADR 0031)
    assert sorted(f.name for f in p.parent.iterdir()) == [p.name, p.name + ".lock"]


def test_login_gives_a_token_and_sign_out_ends_every_session(tmp_path):
    h = make(tmp_path)
    code = h.show()
    wrong = "000000" if code != "000000" else "111111"
    assert h.login(wrong) is None
    token = h.login(code)
    expiry, rnd, mac = token.split(".")
    assert int(expiry) > NOW + 29 * 86400
    assert len(rnd) == 16 and len(mac) == 64
    assert h.session_ok(token) is True
    assert h.session_ok(None) is False
    assert h.session_ok("") is False
    # One sign-in per card opening: the code that signed in is spent, so the
    # same digits in a second browser are refused.
    assert h.shown() is False
    assert h.login(code) is None
    # X on the card: a new secret, so every browser's token stops. The card is
    # still a way in, since it asks again and shows the next code.
    h.sign_out()
    assert h.session_ok(token) is False
    assert h.session_ok(h.login(h.show())) is True


def test_a_login_spends_the_code_and_records_when(tmp_path):
    # The card reads last_login: a newer value than the one it opened with
    # closes it, since the code it shows no longer signs anyone in.
    h = make(tmp_path)
    assert h.last_login() == 0.0  # nothing has signed in yet
    code = h.show()
    assert h.last_login() == 0.0
    assert h.login(code) is not None
    assert h.last_login() == NOW
    assert h.shown() is False
    # A second card opening shows a code that works, and a second sign-in moves
    # the time again, so every home's card closes.
    h.clock.now += 60
    code = h.show()
    assert h.login(code) is not None
    assert h.last_login() == NOW + 60
    # A wrong code changes nothing.
    h.show()
    assert h.login("000000" if h.code() != "000000" else "111111") is None
    assert h.last_login() == NOW + 60


def test_a_junk_last_login_reads_as_never(tmp_path):
    h = make(tmp_path)
    h.path.parent.mkdir(parents=True)
    for junk in ("soon", None, True, [1]):
        h.path.write_text(json.dumps({"code_key": KEY.hex(), "secret": "ab" * 32,
                                     "last_login": junk}))
        assert h.last_login() == 0.0


def test_a_poll_after_a_login_does_not_reopen_its_window(tmp_path):
    # The card asks every few seconds and one ask lands after a browser signed
    # in: it sends the sign-in it knew of, so the runner leaves the window shut
    # rather than re-arming digits the card is about to stop showing.
    h = make(tmp_path)
    code = h.show()
    assert h.login(code) is not None
    assert h.show(seen=0) == code  # the card's last ask
    assert h.shown() is False
    assert h.check(code) is False
    # A card opened after the sign-in knows that login and opens a window again.
    assert h.show(seen=h.last_login())
    assert h.shown() is True


def test_tampered_and_expired_tokens_refused(tmp_path):
    h = make(tmp_path)
    token = h.login(h.show())
    expiry, rnd, mac = token.split(".")
    assert h.session_ok(f"{int(expiry) + 1}.{rnd}.{mac}") is False
    assert h.session_ok(f"{expiry}.{rnd}.{'0' * 64}") is False
    assert h.session_ok(f"{expiry}.{rnd}") is False
    assert h.session_ok(f"x.{rnd}.{mac}") is False
    h.clock.now += 31 * 86400
    assert h.session_ok(token) is False


def test_an_old_password_entry_is_ignored_and_dropped_on_write(tmp_path):
    # ADR 0031: a household.json written before the code is not read, and the
    # next write has no password in it.
    h = make(tmp_path)
    h.path.parent.mkdir(parents=True)
    h.path.write_text(json.dumps({"password": {"salt": "aa", "hash": "bb", "n": 2 ** 14,
                                               "r": 8, "p": 1, "norm": "nospace"},
                                  "secret": "ab" * 32}))
    assert h.wizard_done is False
    code = h.show()
    assert "password" not in json.loads(h.path.read_text())
    assert h.check(code) is True
    h.finish_wizard()
    assert "password" not in json.loads(h.path.read_text())
    assert h.wizard_done is True


def test_a_malformed_key_or_secret_is_replaced_not_trusted(tmp_path):
    h = make(tmp_path)
    h.path.parent.mkdir(parents=True)
    h.path.write_text(json.dumps({"code_key": 5, "secret": "not hex", "wizard_done": "x"}))
    assert h.wizard_done is False
    code = h.show()
    data = json.loads(h.path.read_text())
    assert len(bytes.fromhex(data["code_key"])) == 32
    assert len(bytes.fromhex(data["secret"])) == 32
    assert h.check(code) is True


@pytest.mark.parametrize("content", [b"", b"not json", b"\xff\xfe", b"[1, 2]"])
def test_junk_or_unreadable_file_acts_as_empty_and_logs_once(tmp_path, capsys, content):
    h = make(tmp_path)
    h.path.parent.mkdir(parents=True)
    h.path.write_bytes(content)
    for _ in range(2):
        assert h.wizard_done is False
        assert h.shown() is False
        assert h.check("123456") is False
        assert h.session_ok("1.2.3") is False
    err = capsys.readouterr().err
    lines = [l for l in err.splitlines() if l.startswith("runner: household:")]
    assert len(lines) == 1
    # Junk is replaced by a good write, never a crash.
    code = h.show()
    assert h.check(code)


def test_unreadable_path_acts_as_empty(tmp_path, capsys):
    h = make(tmp_path)
    h.path.mkdir(parents=True)  # a directory where the file should be
    assert h.wizard_done is False
    assert h.shown() is False
    assert h.check("123456") is False
    assert capsys.readouterr().err.count("runner: household:") == 1


def test_log_never_holds_the_code_the_key_or_a_token(tmp_path, capsys):
    h = make(tmp_path)
    code = h.show()
    token = h.login(code)
    h.check("000000" if code != "000000" else "111111")
    h.login("111111")
    err = capsys.readouterr().err
    data = json.loads(h.path.read_text())
    for secret in (code, token, data["code_key"], data["secret"]):
        assert secret not in err


def test_finish_wizard_persists_and_keeps_the_key(tmp_path):
    h = make(tmp_path)
    code = h.show()
    token = h.login(code)
    h.finish_wizard()
    again = make(tmp_path)
    assert again.wizard_done is True
    assert again.code() == code
    assert again.session_ok(token)
    assert stat.S_IMODE(os.stat(again.path).st_mode) == 0o600
    # A sign-out later does not reset the wizard.
    again.sign_out()
    assert again.wizard_done is True


def test_concurrent_writes_lose_nothing(tmp_path):
    # show, sign_out and finish_wizard each read, change one key and write back:
    # the lock keeps one from writing back another's old copy.
    for i in range(10):
        h = make(tmp_path / str(i))
        threads = [threading.Thread(target=h.show) for _ in range(4)]
        threads += [threading.Thread(target=h.sign_out), threading.Thread(target=h.finish_wizard)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        data = json.loads(h.path.read_text())
        assert h.wizard_done is True and h.shown() is True
        assert set(data) == {"code_key", "shown_until", "secret", "wizard_done"}
        assert len(bytes.fromhex(data["code_key"])) == 32
