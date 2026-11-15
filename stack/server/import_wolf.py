#!/usr/bin/env python3
"""Bring Wolf's server identity and paired clients into Couchdogs' state dir.

One time only, before Wolf leaves the stack (ADR 0012): the devices already
paired with Wolf must keep working without a new PIN. Wolf keeps its server
certificate and key as `cert.pem` / `key.pem` next to `config.toml`; the pairings
live in that file as `[[paired_clients]]` entries holding the client certificate.

Usage (the import runs once; an existing `cert.pem` in STATE_DIR means it is done):

    WOLF_CFG_DIR=/path/to/wolf STATE_DIR=/path/to/state python3 import_wolf.py

Standard library only: this is baked into the server image, and `tomllib` reads
Wolf's TOML without pulling a dependency in.
"""

import json
import os
import sys
import tomllib
from pathlib import Path

# What Moonlight shows as the host name when Wolf's config has none (Wolf's own
# default is "Wolf", which the import copies when it is there).
DEFAULT_HOSTNAME = "Couchdogs"


def _write(path: Path, data: bytes, mode: int) -> None:
    """Write a file and force its mode, raced by nobody but safe against umask."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.fchmod(fd, mode)  # 0600 for the key must not depend on the umask
        os.write(fd, data)
    finally:
        os.close(fd)


def import_wolf(wolf_cfg_dir: Path, state_dir: Path) -> list[str]:
    """Copy Wolf's cert, key, uuid, hostname and pairings into `state_dir`.

    Does nothing (and returns `[]`) when Wolf has no config or when `state_dir`
    already has a `cert.pem`: the first import wins, later ones must never
    replace a server identity clients have already paired with.
    """
    wolf_cfg_dir = Path(wolf_cfg_dir)
    state_dir = Path(state_dir)
    config_file = wolf_cfg_dir / "config.toml"

    if not config_file.is_file():
        return []
    if (state_dir / "cert.pem").exists():
        return []

    with config_file.open("rb") as handle:
        config = tomllib.load(handle)

    state_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []

    for name in ("cert.pem", "key.pem"):
        source = wolf_cfg_dir / name
        if not source.is_file():
            continue
        # The key is the server's secret; the cert and the rest identify it, but
        # the whole state dir is only readable by the server, so keep it closed.
        _write(state_dir / name, source.read_bytes(), 0o600)
        written.append(name)

    if "uuid" in config:
        _write(state_dir / "uniqueid", (str(config["uuid"]) + "\n").encode(), 0o644)
        written.append("uniqueid")

    hostname = config.get("hostname") or DEFAULT_HOSTNAME
    _write(state_dir / "hostname", (str(hostname) + "\n").encode(), 0o644)
    written.append("hostname")

    clients = []
    for index, entry in enumerate(config.get("paired_clients", []), start=1):
        pem = entry.get("client_cert")
        if not pem:
            continue
        # Wolf's PairedClient has no name field; number them so the shell can
        # show something friendlier than a certificate.
        clients.append({"name": f"Device {index}", "cert": pem})
    _write(
        state_dir / "clients.json",
        (json.dumps(clients, indent=2) + "\n").encode(),
        0o600,
    )
    written.append("clients.json")

    return written


def main(env: dict[str, str]) -> int:
    wolf_cfg_dir = env.get("WOLF_CFG_DIR")
    state_dir = env.get("STATE_DIR")
    if not wolf_cfg_dir or not state_dir:
        print("import_wolf: set WOLF_CFG_DIR and STATE_DIR", file=sys.stderr)
        return 2

    written = import_wolf(Path(wolf_cfg_dir), Path(state_dir))
    if not written:
        print(f"import_wolf: nothing to import from {wolf_cfg_dir}")
    else:
        print(f"import_wolf: wrote {', '.join(written)} in {state_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main(os.environ))
