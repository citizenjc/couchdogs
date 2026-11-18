"""The household's sign-in code and first-run wizard state (M7c, ADR 0031).

The runner holds this because it is the one place both the TV shell and the LAN
web page can ask: one source of truth for "has the wizard been finished" and
"what is the code a phone or laptop types", reachable only on the bridge and
loopback, never published to the LAN itself (the web service is the LAN face).

The file is JSON in the `DATA_DIR/runner` folder, mode 0600:
`{"code_key", "shown_until", "last_login", "secret", "wizard_done"}`. There
is nothing to memorise and nothing to choose: the code is six digits made from
`code_key` and the current minute (TOTP style), the code of the minute before
works too, and a code only works while a screen shows one (`shown_until`, a
unix time) or `./couchdogs code` on the host printed it. A right code is used
up by the login it signs in: the window closes and `last_login` (a unix time)
moves, which is how a home's card knows to close itself. `secret` signs session
tokens; a sign-out writes a new one, so every session ends.

`shown_until` is in the file rather than in the runner's memory because
`./couchdogs code` runs as its own process in the runner container: it opens
the window the runner's own process then checks. Two processes write the file,
so every read-change-write holds a lock on `household.json.lock` (flock), not
only a thread lock: without it the command could write back the secret a
sign-out had just replaced, and every browser would be signed in again.

A missing, unreadable or junk file is never a reason to stop the runner or the
TV home: it logs one line per distinct bad content and acts as "wizard not
done, nothing shown".
"""
import contextlib
import fcntl
import hashlib
import hmac
import json
import math
import os
import secrets
import sys
import tempfile
import threading
import time
from pathlib import Path

SESSION_SECONDS = 30 * 86400
# Six digits from the key and the minute: the code a person types.
CODE_DIGITS = 6
CODE_PERIOD = 60  # s: the code changes on the minute
# A home showing the card asks for the code every few seconds, so its window
# stays open while someone walks to the phone with it.
CODE_SHOWN_SECONDS = 90
# `./couchdogs code` on the host, for a household with no screen at all: the ADR
# promises about two minutes.
CODE_HOST_SECONDS = 120
# The key and the session signing secret are 32 bytes, as hex in the file.
KEY_BYTES = 32


def _log(message: str):
    # Own copy of runner.log's format: this module imports nothing from the runner.
    # Never pass a code, key, secret or token here.
    print(f"runner: household: {message}", file=sys.stderr, flush=True)


def _hex(value, size: int):
    """The bytes of a hex string from the file, or None when it is missing or
    the wrong size."""
    if not isinstance(value, str):
        return None
    try:
        data = bytes.fromhex(value)
    except ValueError:
        return None
    return data if len(data) == size else None


def _number(value) -> bool:
    """A number from the file or a request: JSON has one boolean that Python
    reads as an int."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _last_login(data: dict) -> float:
    """When a browser last signed in, from a file's content; 0 for none."""
    value = data.get("last_login")
    return float(value) if _number(value) else 0.0


def _window_open(data: dict, now: float) -> bool:
    """Whether the window in `data` is open at `now`.

    A window further ahead than any show() opens means the clock went back
    since it was written: closed, not open for that long.
    """
    until = data.get("shown_until")
    if isinstance(until, bool) or not isinstance(until, (int, float)):
        return False
    left = float(until) - now
    return 0 < left <= CODE_HOST_SECONDS


def _matches(key: bytes, typed: str, now: float) -> bool:
    """The current minute's code or the one before it: a code typed as the
    minute turns is not refused."""
    minute = int(now // CODE_PERIOD)
    return any(hmac.compare_digest(typed, _code(key, m)) for m in (minute, minute - 1))


def _typed(code):
    """What was typed as just its digits, or None when it is not six digits.

    Spaces and dashes are ignored: a person reading "123 456" off the TV types
    it with the space, and a phone's keyboard may insert one.
    """
    if not isinstance(code, str):
        return None
    typed = "".join(code.split()).replace("-", "")
    if not typed or not set(typed) <= set("0123456789"):
        return None
    return typed


def _code(key: bytes, counter: int) -> str:
    """The code for one minute counter: HMAC-SHA256 over the counter, cut down
    the way RFC 4226 says (the same recipe TOTP uses).

    Six digits, zero padded: "012345", not "12345".
    """
    mac = hmac.new(key, counter.to_bytes(8, "big"), hashlib.sha256).digest()
    offset = mac[-1] & 0x0F
    value = int.from_bytes(mac[offset:offset + 4], "big") & 0x7FFFFFFF
    return f"{value % 10 ** CODE_DIGITS:0{CODE_DIGITS}d}"


class Household:
    def __init__(self, path, clock=time.time):
        self.path = Path(path)
        # The last bad content logged: state is read on every home poll, so one
        # bad file must cost one log line, not one per second.
        self._logged = None
        # The API server is threaded: two writes that each read the file, change
        # one key and write it back would lose one of the changes. _locked()
        # adds a file lock for the other process (./couchdogs code).
        self._lock = threading.Lock()
        # Epoch seconds, not monotonic: shown_until is kept in the file where
        # another process (./couchdogs code) writes it too.
        self.clock = clock

    @contextlib.contextmanager
    def _locked(self):
        """Hold the file for one read-change-write, against this process's
        threads and against ./couchdogs code in its own process."""
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path.with_name(self.path.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)  # also lets go of the flock

    # -- reading ----------------------------------------------------------

    def _read(self) -> dict:
        """The file's content as a dict, or {} for missing or bad content."""
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return {}
        except OSError as e:
            self._bad(("os", str(e)), f"cannot read {self.path}: {e}")
            return {}
        try:
            # Decoding is inside the junk handling: one stray byte must not
            # break the TV's home.
            data = json.loads(raw.decode())
        except ValueError:
            data = None
        if not isinstance(data, dict):
            self._bad(("junk", raw), f"{self.path} is not a JSON object")
            return {}
        return data

    def _bad(self, key, message: str):
        if key != self._logged:
            self._logged = key
            _log(f"{message}; acting as empty")

    def _secret(self):
        return _hex(self._read().get("secret"), KEY_BYTES)

    def _code_key(self) -> bytes:
        """The key the code is made from: made and kept on first need."""
        key = _hex(self._read().get("code_key"), KEY_BYTES)
        if key is not None:
            return key
        with self._locked():
            data = self._read()
            key = _hex(data.get("code_key"), KEY_BYTES)
            if key is None:
                key = secrets.token_bytes(KEY_BYTES)
                data["code_key"] = key.hex()
                self._write(data)
            return key

    @property
    def wizard_done(self) -> bool:
        return self._read().get("wizard_done") is True

    def _shown_until(self) -> float:
        until = self._read().get("shown_until")
        return float(until) if _number(until) else 0.0

    # -- the code ---------------------------------------------------------

    def code(self, now=None) -> str:
        """This minute's code."""
        now = self.clock() if now is None else now
        return _code(self._code_key(), int(now // CODE_PERIOD))

    def expires_in(self, now=None) -> int:
        """Whole seconds left in this minute, rounded up, so a card that asks
        again after that long gets the next minute's code."""
        now = self.clock() if now is None else now
        return max(1, math.ceil(CODE_PERIOD - now % CODE_PERIOD))

    def shown(self) -> bool:
        """Whether a screen (or ./couchdogs code) is showing a code right now."""
        return _window_open(self._read(), self.clock())

    def last_login(self) -> float:
        """When a browser last signed in (unix time), or 0 when none has.

        A card renders this from its first answer and closes itself when a
        later answer carries a newer one: its code has been used up.
        """
        return _last_login(self._read())

    def show(self, seconds: float = CODE_SHOWN_SECONDS, now=None, seen=None) -> str:
        """Open the window a typed code works in, and answer this minute's code.

        Called when a home asks for the code (its card is up) and by the host
        command: the same window, a different length. A window already open
        for longer (the host command's) is not cut short.

        `seen` is the last sign-in the caller knew of. A card asks every few
        seconds and one of those asks lands after a browser signed in: with a
        newer sign-in in the file than the one it knew, that ask is the card's
        last and it does not reopen the window the login closed. One sign-in
        per card opening, not one per poll.
        """
        now = self.clock() if now is None else now
        with self._locked():
            data = self._read()
            if not (_number(seen) and _last_login(data) > seen):
                until = now + seconds
                old = data.get("shown_until")
                if (_number(old) and until < old <= now + CODE_HOST_SECONDS):
                    until = old
                data["shown_until"] = until
            self._write(data)  # also makes the key on the first need
        return _code(_hex(data["code_key"], KEY_BYTES), int(now // CODE_PERIOD))

    def check(self, code, now=None) -> bool:
        """Whether a typed code is right now.

        The current minute's code or the one before it (a code typed as the
        minute turns is not refused), and only while one is being shown: with
        no screen showing a code there is nothing to guess.
        """
        typed = _typed(code)
        if typed is None:
            return False
        now = self.clock() if now is None else now
        data = self._read()
        key = _hex(data.get("code_key"), KEY_BYTES)
        return key is not None and _window_open(data, now) and _matches(key, typed, now)

    # -- sessions ---------------------------------------------------------

    def _sign(self, secret: bytes, expiry: str, rnd: str) -> str:
        return hmac.new(secret, f"{expiry}.{rnd}".encode(), hashlib.sha256).hexdigest()

    def login(self, code):
        """A session token for a right code, or None.

        A right code is used up by the sign-in it lets in: the window closes and
        `last_login` moves. One sign-in per card opening, so a code left on the
        screen cannot sign in a second browser; the card reads the new time and
        closes itself. The check and the write hold the file lock together, so
        two tries at once cannot both spend the same code.
        """
        typed = _typed(code)
        if typed is None:
            return None
        with self._locked():
            data = self._read()
            now = self.clock()
            key = _hex(data.get("code_key"), KEY_BYTES)
            secret = _hex(data.get("secret"), KEY_BYTES)
            if (key is None or secret is None
                    or not _window_open(data, now) or not _matches(key, typed, now)):
                return None
            data["last_login"] = now
            data["shown_until"] = now
            self._write(data)
        expiry = str(int(now) + SESSION_SECONDS)
        rnd = secrets.token_hex(8)
        return f"{expiry}.{rnd}.{self._sign(secret, expiry, rnd)}"

    def session_ok(self, token) -> bool:
        if not isinstance(token, str):
            return False
        parts = token.split(".")
        if len(parts) != 3:
            return False
        expiry, rnd, mac = parts
        secret = self._secret()
        if secret is None:
            return False
        if not hmac.compare_digest(mac, self._sign(secret, expiry, rnd)):
            return False
        try:
            return int(expiry) > self.clock()
        except ValueError:
            return False

    def sign_out(self) -> None:
        """End every session: a new signing secret, so every old token fails."""
        with self._locked():
            data = self._read()
            data["secret"] = secrets.token_hex(KEY_BYTES)
            self._write(data)

    # -- writing ----------------------------------------------------------

    def finish_wizard(self) -> None:
        with self._locked():
            data = self._read()
            data["wizard_done"] = True
            self._write(data)

    def _write(self, data: dict) -> None:
        self._logged = None
        # A password from a file written before ADR 0031 is never read and never
        # written again: every change to the file passes here.
        data.pop("password", None)
        if _hex(data.get("code_key"), KEY_BYTES) is None:
            data["code_key"] = secrets.token_bytes(KEY_BYTES).hex()
        if _hex(data.get("secret"), KEY_BYTES) is None:
            data["secret"] = secrets.token_hex(KEY_BYTES)
        data.setdefault("wizard_done", False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Temp file in the same folder, then rename: a crash leaves the old file
        # or the new one, never half of one. mkstemp makes it 0600 already; the
        # chmod keeps that true whatever the umask or a future change says.
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".household-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def _cli_code(state_dir: str) -> int:
    """`./couchdogs code`: the way in for a household with no screen at all.

    Runs in the runner container, into the very file the runner reads, and
    opens the same window a screen's card opens (longer: two minutes, as the
    ADR says, so it can be read out and typed).
    """
    household = Household(Path(state_dir) / "household.json")
    code = household.show(CODE_HOST_SECONDS)
    print(f"Sign-in code: {code}")
    print("Valid for about 2 minutes.")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] != ["code"]:
        print("usage: household.py code", file=sys.stderr)
        sys.exit(2)
    # The runner's own default (install.DEFAULT_STATE_DIR); this module imports
    # nothing from the runner.
    sys.exit(_cli_code(os.environ.get("STATE_DIR") or "/state"))
