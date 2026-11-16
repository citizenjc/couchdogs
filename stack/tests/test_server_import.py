"""Importing Wolf's server cert and paired clients into Couchdogs' own state.

The import is the one chance to keep already-paired devices paired when Wolf
leaves the stack (ADR 0012), so these tests pin what it takes from Wolf's
`config.toml` and what it must never touch again.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

STACK = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(STACK / "server"))

import import_wolf

UUID = "5d0f16c9-2f5e-4a44-9f66-2f4c0a3b7a11"


def _make_cert(dir_path: Path, cn: str) -> str:
    """A throwaway self-signed client cert (and key) as a PEM string."""
    dir_path.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(dir_path / "key.pem"),
            "-out",
            str(dir_path / "cert.pem"),
            "-days",
            "1",
            "-subj",
            f"/CN={cn}",
        ],
        check=True,
        capture_output=True,
    )
    return (dir_path / "cert.pem").read_text()


def _wolf_dir(tmp_path: Path, client_pems: list[str], hostname: str = "Wolf") -> Path:
    """A Wolf config dir: server cert and key plus a config.toml with pairings.

    Wolf's own config has no name for a paired client, only the cert, which is
    why the import has to invent one.
    """
    wolf = tmp_path / "wolf"
    _make_cert(wolf, "wolf-server")
    config = [f'uuid = "{UUID}"', f'hostname = "{hostname}"', ""]
    for index, pem in enumerate(client_pems, start=1):
        config += [
            "[[paired_clients]]",
            f"client_cert = {json.dumps(pem)}",
            f'app_state_folder = "folder-{index}"',
            "",
        ]
    (wolf / "config.toml").write_text("\n".join(config))
    return wolf


@pytest.fixture(scope="module")
def client_pems(tmp_path_factory) -> list[str]:
    base = tmp_path_factory.mktemp("certs")
    return [_make_cert(base / "tv", "tv"), _make_cert(base / "phone", "phone")]


def test_import_copies_cert_and_clients(tmp_path, client_pems):
    wolf = _wolf_dir(tmp_path, client_pems)
    state = tmp_path / "state"

    written = import_wolf.import_wolf(wolf, state)

    assert "uniqueid" in written and "clients.json" in written
    # The server identity must survive the move, or every device sees a new host.
    assert (state / "cert.pem").read_text() == (wolf / "cert.pem").read_text()
    assert (state / "key.pem").read_text() == (wolf / "key.pem").read_text()
    assert (state / "uniqueid").read_text().strip() == UUID
    # Wolf's own default name is not carried over: the devices would keep
    # listing the server as "Wolf" (seen with the owner's handheld).
    assert (state / "hostname").read_text().strip() == "Couchdogs"
    # The private key identifies this server: only its owner may read it.
    assert (state / "key.pem").stat().st_mode & 0o777 == 0o600

    clients = json.loads((state / "clients.json").read_text())
    assert [c["cert"] for c in clients] == client_pems
    # Wolf stores no client name, so the import numbers them in order.
    assert [c["name"] for c in clients] == ["Device 1", "Device 2"]


def test_import_keeps_a_name_the_owner_chose(tmp_path, client_pems):
    wolf = _wolf_dir(tmp_path, client_pems, hostname="Living room")
    state = tmp_path / "state"

    import_wolf.import_wolf(wolf, state)

    assert (state / "hostname").read_text().strip() == "Living room"


def test_import_never_overwrites(tmp_path, client_pems):
    wolf = _wolf_dir(tmp_path, client_pems)
    state = tmp_path / "state"
    state.mkdir()
    (state / "cert.pem").write_text("our own cert\n")
    (state / "key.pem").write_text("our own key\n")
    (state / "uniqueid").write_text("our-own-id\n")
    (state / "clients.json").write_text("[]\n")

    written = import_wolf.import_wolf(wolf, state)

    assert written == []
    assert (state / "cert.pem").read_text() == "our own cert\n"
    assert (state / "key.pem").read_text() == "our own key\n"
    assert (state / "uniqueid").read_text() == "our-own-id\n"
    assert (state / "clients.json").read_text() == "[]\n"
    assert not (state / "hostname").exists()


def test_import_without_wolf_is_noop(tmp_path):
    wolf = tmp_path / "wolf"
    wolf.mkdir()
    state = tmp_path / "state"

    written = import_wolf.import_wolf(wolf, state)

    assert written == []
    assert not state.exists()


def test_import_writes_empty_pairing_list(tmp_path):
    wolf = _wolf_dir(tmp_path, [])
    state = tmp_path / "state"

    import_wolf.import_wolf(wolf, state)

    assert json.loads((state / "clients.json").read_text()) == []


def test_main_reads_env(tmp_path, client_pems):
    wolf = _wolf_dir(tmp_path, client_pems[:1])
    state = tmp_path / "state"
    env = {**os.environ, "WOLF_CFG_DIR": str(wolf), "STATE_DIR": str(state)}

    result = subprocess.run(
        [sys.executable, str(STACK / "server" / "import_wolf.py")],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )

    assert (state / "cert.pem").is_file()
    assert "clients.json" in result.stdout


@pytest.mark.parametrize("missing", ["cert.pem", "key.pem"])
def test_import_refuses_half_an_identity(tmp_path, client_pems, missing):
    """A cert without its key cannot stream; importing the cert would also mark
    the failed import as done, so nothing may be written."""
    wolf = _wolf_dir(tmp_path, client_pems[:1])
    (wolf / missing).unlink()
    state = tmp_path / "state"

    with pytest.raises(import_wolf.WolfImportError) as error:
        import_wolf.import_wolf(wolf, state)

    assert missing in str(error.value)
    assert not state.exists()


def test_import_interrupted_is_retried_and_completes(
    tmp_path, client_pems, monkeypatch
):
    wolf = _wolf_dir(tmp_path, client_pems)
    state = tmp_path / "state"

    real_write = import_wolf._write
    calls = {"count": 0}

    def flaky_write(path, data, mode):
        calls["count"] += 1
        if calls["count"] == 3:  # after cert.pem and key.pem, before the move
            raise OSError("disk full")
        real_write(path, data, mode)

    monkeypatch.setattr(import_wolf, "_write", flaky_write)
    with pytest.raises(OSError):
        import_wolf.import_wolf(wolf, state)
    monkeypatch.setattr(import_wolf, "_write", real_write)

    # No marker: the next run must try again, and then finish.
    assert not (state / "cert.pem").exists()
    written = import_wolf.import_wolf(wolf, state)

    assert {"cert.pem", "key.pem", "uniqueid", "hostname", "clients.json"} <= set(
        written
    )
    assert (state / "cert.pem").read_text() == (wolf / "cert.pem").read_text()
    assert (state / "key.pem").stat().st_mode & 0o777 == 0o600
    assert len(json.loads((state / "clients.json").read_text())) == 2
    # The staging directory is gone, not left behind for the operator to clean.
    assert sorted(entry.name for entry in state.iterdir()) == [
        "cert.pem",
        "clients.json",
        "hostname",
        "key.pem",
        "uniqueid",
    ]


def test_main_fails_on_half_an_identity(tmp_path, client_pems):
    wolf = _wolf_dir(tmp_path, client_pems[:1])
    (wolf / "key.pem").unlink()
    state = tmp_path / "state"
    env = {**os.environ, "WOLF_CFG_DIR": str(wolf), "STATE_DIR": str(state)}

    result = subprocess.run(
        [sys.executable, str(STACK / "server" / "import_wolf.py")],
        check=False,
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert "key.pem" in result.stderr
    assert not state.exists()
