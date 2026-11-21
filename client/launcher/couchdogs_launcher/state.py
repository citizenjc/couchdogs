"""The launcher's saved state: one small JSON file.

Keys: `server_name`, `address`, `moonlight` (the argv prefix that starts
Moonlight). Nothing else is stored, and anything else in the file is dropped
on the next save.
"""

import json
import os
import tempfile
from pathlib import Path


def default_path() -> Path:
    from platformdirs import user_config_dir

    return Path(user_config_dir("couchdogs-launcher")) / "couchdogs-launcher.json"


def load(path) -> dict:
    """The saved state, or {} when there is none: a missing file, invalid
    JSON, or wrong types all read as "no saved server" (a corrupt or partial
    file is rewritten on the next save, not repaired)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    name = data.get("server_name")
    address = data.get("address")
    moonlight = data.get("moonlight")
    # Empty values count as missing: an empty address would be streamed to,
    # an empty argv would have no program to start.
    if not (
        isinstance(name, str)
        and name
        and isinstance(address, str)
        and address
        and isinstance(moonlight, list)
        and moonlight
        and all(isinstance(part, str) and part for part in moonlight)
    ):
        return {}
    return {"server_name": name, "address": address, "moonlight": moonlight}


def save(path, data: dict) -> None:
    """Write the state file atomically: a crash mid-write leaves the old
    file, never a half-written one that the next start would parse."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=target.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=2)
            file.write("\n")
        os.replace(tmp, target)
    except BaseException:
        os.unlink(tmp)
        raise
