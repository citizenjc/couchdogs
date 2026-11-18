"""The household's password and first-run wizard state (M7c).

The runner holds this because it is the one place both the TV shell and the LAN
web page can ask: one source of truth for "has the wizard been finished" and
"what is the household password", reachable only on the bridge and loopback,
never published to the LAN itself (the web service is the LAN face).

The file is JSON in the `DATA_DIR/runner` folder, mode 0600:
`{"password": {"salt", "hash", "n", "r", "p", "norm"}, "secret", "wizard_done"}`.
The password is stored only as an scrypt hash. `secret` signs session tokens;
a new password makes a new secret, so every session of the old one ends.

A missing, unreadable or junk file is never a reason to stop the runner or the
TV home: it logs one line per distinct bad content and acts as "no password,
wizard not done".
"""
import hashlib
import hmac
import json
import os
import secrets
import sys
import tempfile
import threading
import time
from pathlib import Path

MIN_LEN, MAX_LEN = 8, 128
SESSION_SECONDS = 30 * 86400
# scrypt cost kept in the file so a later change does not lock out old hashes.
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}
WORDS_PATH = Path(__file__).resolve().parent / "words.txt"
# Each scrypt run holds 16 MiB and hashlib lets them run in parallel. Logins
# come from the LAN, so without a bound a burst of them would push the runner
# past its memory cap and Docker would kill it (and the TV's home with it).
SCRYPT_SLOTS = threading.BoundedSemaphore(2)


def _log(message: str):
    # Own copy of runner.log's format: this module imports nothing from the runner.
    # Never pass a password, hash, salt, secret or token here.
    print(f"runner: household: {message}", file=sys.stderr, flush=True)


# How a typed password is made comparable. "nospace" (every password set from
# now on): case and every space ignored, so "acid acorn acre", "acidacornacre"
# and a phone keyboard's double space or capital all match. An entry without
# "norm" was hashed before that and keeps its old rule (ends trimmed, case
# ignored), or it would never match again.
NORM = "nospace"


def _normal(password: str, norm=None) -> str:
    if norm == NORM:
        return "".join(password.split()).lower()
    return password.strip().lower()


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int, norm=None) -> bytes:
    # maxmem: OpenSSL's default limit (32 MB) is just under n=2**14, r=8 plus overhead
    # on some builds, so say what we need (16 MiB for the table, with headroom).
    with SCRYPT_SLOTS:
        return hashlib.scrypt(_normal(password, norm).encode(), salt=salt, n=n, r=r, p=p,
                              dklen=32, maxmem=64 * 1024 * 1024)


class Household:
    def __init__(self, path, words_path=WORDS_PATH):
        self.path = Path(path)
        self.words_path = Path(words_path)
        # The last bad content logged: state is read on every home poll, so one
        # bad file must cost one log line, not one per second.
        self._logged = None
        # The API server is threaded: two writes that each read the file, change
        # one key and write it back would lose one of the changes.
        self._lock = threading.Lock()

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

    def _password(self):
        """(salt, hash, n, r, p, norm) from the file, or None when none is set or the
        entry is malformed."""
        entry = self._read().get("password")
        if not isinstance(entry, dict):
            if entry is not None:  # null is "none set yet"; anything else is junk
                self._bad(("entry", repr(entry)), "password entry is malformed")
            return None
        try:
            salt = bytes.fromhex(entry["salt"])
            digest = bytes.fromhex(entry["hash"])
            n, r, p = (entry[k] for k in ("n", "r", "p"))
            if not all(type(v) is int and v > 0 for v in (n, r, p)):
                raise ValueError("bad scrypt cost")
            norm = entry.get("norm")
            if norm not in (None, NORM):
                raise ValueError("unknown norm")
        except (KeyError, TypeError, ValueError):
            self._bad(("entry", repr(sorted(entry))), "password entry is malformed")
            return None
        self._logged = None  # a good entry again: a later bad one is news
        return salt, digest, n, r, p, norm

    def _secret(self):
        try:
            secret = bytes.fromhex(self._read().get("secret"))
        except (TypeError, ValueError):
            return None
        return secret or None

    @property
    def password_set(self) -> bool:
        return self._password() is not None

    @property
    def wizard_done(self) -> bool:
        return self._read().get("wizard_done") is True

    # -- words ------------------------------------------------------------

    def suggest(self) -> list:
        """Three different words from the list, for the password we offer."""
        words = self.words_path.read_text().split()
        chosen = []
        while len(chosen) < 3:
            w = secrets.choice(words)
            if w not in chosen:
                chosen.append(w)
        return chosen

    # -- passwords and sessions ------------------------------------------

    def check(self, password) -> bool:
        if not isinstance(password, str):
            return False
        stored = self._password()
        if stored is None:
            return False
        salt, digest, n, r, p, norm = stored
        try:
            got = _scrypt(password, salt, n, r, p, norm)
        except (ValueError, MemoryError):
            return False
        return hmac.compare_digest(got, digest)

    def _sign(self, secret: bytes, expiry: str, rnd: str) -> str:
        return hmac.new(secret, f"{expiry}.{rnd}".encode(), hashlib.sha256).hexdigest()

    def login(self, password):
        if not self.check(password):
            return None
        secret = self._secret()
        if secret is None:
            return None
        expiry = str(int(time.time()) + SESSION_SECONDS)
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
        if secret is None or not self.password_set:
            return False
        if not hmac.compare_digest(mac, self._sign(secret, expiry, rnd)):
            return False
        try:
            return int(expiry) > time.time()
        except ValueError:
            return False

    # -- writing ----------------------------------------------------------

    def set_password(self, password) -> None:
        if not isinstance(password, str) or not MIN_LEN <= len(_normal(password, NORM)) <= MAX_LEN:
            raise ValueError(f"password must be {MIN_LEN} to {MAX_LEN} characters")
        salt = secrets.token_bytes(16)
        digest = _scrypt(password, salt, **SCRYPT, norm=NORM).hex()  # slow: before the lock
        with self._lock:
            data = self._read()
            data["password"] = {"salt": salt.hex(), "hash": digest, **SCRYPT, "norm": NORM}
            data["secret"] = secrets.token_hex(32)  # ends every old session
            self._write(data)

    def finish_wizard(self) -> None:
        with self._lock:
            data = self._read()
            data["wizard_done"] = True
            self._write(data)

    def _write(self, data: dict) -> None:
        self._logged = None
        data.setdefault("password", None)
        data.setdefault("secret", secrets.token_hex(32))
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


def _fail(message: str):
    print(f"couchdogs: {message}", file=sys.stderr)
    sys.exit(1)


def _cli_set(state_dir: str) -> int:
    """`./couchdogs password`: set the password from a host shell, into the very
    file the runner reads (STATE_DIR/household.json)."""
    household = Household(Path(state_dir) / "household.json")
    had_one = household.password_set
    if sys.stdin.isatty():
        import getpass
        typed = getpass.getpass("New household password (empty: make three words): ")
        if typed and getpass.getpass("Again: ") != typed:
            _fail("the two passwords differ; nothing changed")
    else:
        typed = sys.stdin.readline().rstrip("\r\n")
    words = None
    if not typed.strip():
        words = " ".join(household.suggest())
        typed = words
    try:
        household.set_password(typed)
    except ValueError as e:
        _fail(f"{e}; nothing changed")
    if words:
        print(f"Household password: {words}")
    else:
        print("Household password set.")
    if had_one:
        print("Signed-in phones must sign in again.")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] != ["set"]:
        print("usage: household.py set", file=sys.stderr)
        sys.exit(2)
    # The runner's own default (install.DEFAULT_STATE_DIR); this module imports
    # nothing from the runner.
    sys.exit(_cli_set(os.environ.get("STATE_DIR") or "/state"))
