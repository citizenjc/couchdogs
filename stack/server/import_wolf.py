#!/usr/bin/env python3
"""Bring Wolf's server identity and paired clients into Couchdogs' state dir.

One time only, before Wolf leaves the stack (ADR 0012): the devices already
paired with Wolf must keep working without a new PIN. Wolf keeps its server
certificate and key as `cert.pem` / `key.pem` next to `config.toml`; the pairings
live in that file as `[[paired_clients]]` entries holding the client certificate.

Usage (the import runs once; an existing `cert.pem` in STATE_DIR means it is done):

    WOLF_CFG_DIR=/path/to/wolf STATE_DIR=/path/to/state python3 import_wolf.py

The import is all or nothing. Every file is written to a staging directory first
and only then moved into place, with `cert.pem` last: a run that is killed or
runs out of disk space leaves no `cert.pem`, so the next run tries again instead
of reporting "already imported" with half an identity and no pairings.

Standard library only: this is baked into the server image, and `tomllib` reads
Wolf's TOML without pulling a dependency in.
"""

import json
import os
import shutil
import sys
import tempfile
import tomllib
from pathlib import Path

# What Moonlight shows as the host name when Wolf's config has none or only
# Wolf's own default: devices would otherwise keep listing the server as "Wolf".
DEFAULT_HOSTNAME = "Couchdogs"
WOLF_DEFAULT_HOSTNAME = "Wolf"

# Wolf's half of the identity. A config without both is never imported: a cert
# alone cannot stream, and importing it would mark the failed import as done.
WOLF_IDENTITY_FILES = ("cert.pem", "key.pem")

# The marker that says the import is complete. Must be moved into place last.
DONE_MARKER = "cert.pem"


class WolfImportError(RuntimeError):
    """Wolf's config dir cannot be imported as it is."""


def _write(path: Path, data: bytes, mode: int) -> None:
    """Write the whole file and force its mode, raced by nobody but safe against umask."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.fchmod(fd, mode)  # 0600 for the key must not depend on the umask
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
    finally:
        os.close(fd)


def import_wolf(wolf_cfg_dir: Path, state_dir: Path) -> list[str]:
    """Copy Wolf's cert, key, uuid, hostname and pairings into `state_dir`.

    Returns the names written, or `[]` when Wolf has no config or `state_dir`
    already has a `cert.pem` (the import is done; later runs must never replace a
    server identity clients have already paired with). Raises `WolfImportError`
    and writes nothing when Wolf has a config but not a full cert and key.
    """
    wolf_cfg_dir = Path(wolf_cfg_dir)
    state_dir = Path(state_dir)
    config_file = wolf_cfg_dir / "config.toml"

    if not config_file.is_file():
        return []
    if (state_dir / DONE_MARKER).exists():
        return []

    with config_file.open("rb") as handle:
        config = tomllib.load(handle)

    missing = [
        name for name in WOLF_IDENTITY_FILES if not (wolf_cfg_dir / name).is_file()
    ]
    if missing:
        raise WolfImportError(
            f"{config_file} exists but {', '.join(missing)} is missing; "
            "refusing to import half an identity"
        )

    # name -> (content, mode). The key is the server's secret; the cert and the
    # other files identify it, and the whole state dir is only readable by the
    # server, so keep it closed too.
    files: dict[str, tuple[bytes, int]] = {}
    for name in WOLF_IDENTITY_FILES:
        files[name] = ((wolf_cfg_dir / name).read_bytes(), 0o600)

    if "uuid" in config:
        files["uniqueid"] = ((str(config["uuid"]) + "\n").encode(), 0o644)

    hostname = config.get("hostname") or DEFAULT_HOSTNAME
    if hostname == WOLF_DEFAULT_HOSTNAME:
        hostname = DEFAULT_HOSTNAME
    files["hostname"] = ((str(hostname) + "\n").encode(), 0o644)

    clients = []
    for index, entry in enumerate(config.get("paired_clients", []), start=1):
        pem = entry.get("client_cert")
        if not pem:
            continue
        # Wolf's PairedClient has no name field; number them so the shell can
        # show something friendlier than a certificate.
        clients.append({"name": f"Device {index}", "cert": pem})
    files["clients.json"] = ((json.dumps(clients, indent=2) + "\n").encode(), 0o600)

    state_dir.mkdir(parents=True, exist_ok=True)
    # Staging inside the state dir: same filesystem as the targets, so the moves
    # are renames, and a crashed run leaves the staging dir here for `ls`, never
    # a `cert.pem` that would count as done.
    staging = Path(tempfile.mkdtemp(prefix=".import-", dir=state_dir))
    try:
        for name, (data, mode) in files.items():
            _write(staging / name, data, mode)
        # `cert.pem` last: it is the done marker, so every earlier file is
        # already in place before a later run can decide the import is complete.
        for name in sorted(files, key=lambda name: name == DONE_MARKER):
            os.replace(staging / name, state_dir / name)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    return list(files)


def main(env: dict[str, str]) -> int:
    wolf_cfg_dir = env.get("WOLF_CFG_DIR")
    state_dir = env.get("STATE_DIR")
    if not wolf_cfg_dir or not state_dir:
        print("import_wolf: set WOLF_CFG_DIR and STATE_DIR", file=sys.stderr)
        return 2

    try:
        written = import_wolf(Path(wolf_cfg_dir), Path(state_dir))
    except WolfImportError as error:
        print(f"import_wolf: {error}", file=sys.stderr)
        return 1

    if not written:
        print(f"import_wolf: nothing to import from {wolf_cfg_dir}")
    else:
        print(f"import_wolf: wrote {', '.join(written)} in {state_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main(os.environ))
