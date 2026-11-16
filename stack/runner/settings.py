"""The household's runner settings, kept in a small JSON file (M6c3).

One setting so far: `shared_control`, who may act on a screen that several
devices share. `everyone` means every member; `starter` means only the device
that opened the screen (the TV, for its own); `ask` lets a member request control
and the starter answer (the behaviour is the shell's and the runner's, this file
only stores it). The file lives in the
`DATA_DIR/runner` folder so a restart keeps the choice.

A missing, unreadable or junk file, or a value we do not know, is never a
reason to stop the runner: it logs one line and acts as `everyone`, the
default.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

SHARED_CONTROL = ("everyone", "starter", "ask")
DEFAULT_SHARED_CONTROL = "everyone"


def _log(message: str):
    # Own copy of runner.log's format: this module imports nothing from the runner.
    print(f"runner: settings: {message}", file=sys.stderr, flush=True)


class Settings:
    def __init__(self, path):
        self.path = Path(path)
        # The last bad content logged: the value is read on every home poll, so
        # one bad file must cost one log line, not one per second.
        self._logged = None

    def _bad(self, key, message: str) -> str:
        if key != self._logged:
            self._logged = key
            _log(f"{message}; using {DEFAULT_SHARED_CONTROL}")
        return DEFAULT_SHARED_CONTROL

    @property
    def shared_control(self) -> str:
        """Read every time: a hand edit of the file is picked up, and the file
        is a few bytes."""
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return DEFAULT_SHARED_CONTROL
        except OSError as e:
            return self._bad(("os", str(e)), f"cannot read {self.path}: {e}")
        raw = data  # bytes: junk may not be text at all
        try:
            # Decoding is inside the junk handling: UnicodeDecodeError is a
            # ValueError, and one stray byte must not break the TV's home.
            value = json.loads(data.decode()).get("shared_control")
        except (ValueError, AttributeError):
            return self._bad(("junk", raw), f"{self.path} is not a JSON object")
        if value not in SHARED_CONTROL:
            return self._bad(("value", raw), f"unknown shared_control {value!r}")
        self._logged = None  # a good file again: a later bad one is news
        return value

    def set_shared_control(self, value) -> None:
        if value not in SHARED_CONTROL:  # also a non-string, a list...
            raise ValueError(f"shared_control must be one of {', '.join(SHARED_CONTROL)}")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Temp file in the same folder, then rename: a crash leaves the old file
        # or the new one, never half of one.
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".settings-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump({"shared_control": value}, f)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
