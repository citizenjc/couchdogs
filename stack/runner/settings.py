"""The household's runner settings, kept in a small JSON file (M6c3).

One setting so far: `shared_control`, who may act on a screen that several
devices share. `everyone` means every member; `starter` means only the device
that opened the screen (the TV, for its own). The file lives on the
`runner-state` volume so a restart keeps the choice.

A missing, unreadable or junk file, or a value we do not know, is never a
reason to stop the runner: it logs one line and acts as `everyone`, the
default.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

SHARED_CONTROL = ("everyone", "starter")
DEFAULT_SHARED_CONTROL = "everyone"


def _log(message: str):
    # Own copy of runner.log's format: this module imports nothing from the runner.
    print(f"runner: settings: {message}", file=sys.stderr, flush=True)


class Settings:
    def __init__(self, path):
        self.path = Path(path)

    @property
    def shared_control(self) -> str:
        """Read every time: a hand edit of the file is picked up, and the file
        is a few bytes."""
        try:
            raw = self.path.read_text()
        except FileNotFoundError:
            return DEFAULT_SHARED_CONTROL
        except OSError as e:
            _log(f"cannot read {self.path}: {e}; using {DEFAULT_SHARED_CONTROL}")
            return DEFAULT_SHARED_CONTROL
        try:
            value = json.loads(raw).get("shared_control")
        except (ValueError, AttributeError):
            _log(f"{self.path} is not a JSON object; using {DEFAULT_SHARED_CONTROL}")
            return DEFAULT_SHARED_CONTROL
        if value not in SHARED_CONTROL:
            _log(f"unknown shared_control {value!r}; using {DEFAULT_SHARED_CONTROL}")
            return DEFAULT_SHARED_CONTROL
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
