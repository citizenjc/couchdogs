"""The household's runner settings, kept in a small JSON file.

One setting so far (ADR 0027): which screens refuse joins. Every screen ("tv"
or a device id) takes joins unless its home turned "Others can join this
screen" off; the file keeps the screens that did, as `no_join`. The file lives
in the `DATA_DIR/runner` folder so a restart keeps the choice.

A missing, unreadable or junk file is never a reason to stop the runner: it
logs one line and every screen takes joins, the default. Keys we do not know
(`shared_control`, from before ADR 0027) are ignored and kept.
"""
import json
import os
import sys
import tempfile
from pathlib import Path


def _log(message: str):
    # Own copy of runner.log's format: this module imports nothing from the runner.
    print(f"runner: settings: {message}", file=sys.stderr, flush=True)


class Settings:
    def __init__(self, path):
        self.path = Path(path)
        # The last bad content logged: the file is read on every home poll, so
        # one bad file must cost one log line, not one per second.
        self._logged = None

    def _bad(self, key, message: str) -> dict:
        if key != self._logged:
            self._logged = key
            _log(f"{message}; every screen takes joins")
        return {}

    def _read(self) -> dict:
        """The file's object, or {} when it is missing or bad. Read every time:
        a hand edit is picked up, and the file is a few bytes."""
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return {}
        except OSError as e:
            return self._bad(("os", str(e)), f"cannot read {self.path}: {e}")
        try:
            # Decoding is inside the junk handling: UnicodeDecodeError is a
            # ValueError, and one stray byte must not break a home.
            value = json.loads(data.decode())
        except ValueError:
            return self._bad(("junk", data), f"{self.path} is not JSON")
        if not isinstance(value, dict):
            return self._bad(("junk", data), f"{self.path} is not a JSON object")
        self._logged = None  # a good file again: a later bad one is news
        return value

    def _no_join(self, data: dict) -> set[str]:
        raw = data.get("no_join")
        return {s for s in raw if isinstance(s, str)} if isinstance(raw, list) else set()

    def joinable(self, screen: str) -> bool:
        """Whether others may join `screen` ("tv" or a device id)."""
        return screen not in self._no_join(self._read())

    def set_joinable(self, screen: str, on) -> None:
        if not isinstance(on, bool):
            raise ValueError("joinable must be true or false")
        data = self._read()
        no_join = self._no_join(data)
        if on:
            no_join.discard(screen)
        else:
            no_join.add(screen)
        data["no_join"] = sorted(no_join)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Temp file in the same folder, then rename: a crash leaves the old file
        # or the new one, never half of one.
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".settings-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
