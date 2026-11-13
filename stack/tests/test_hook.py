import os
import subprocess
from pathlib import Path

import pytest

from conftest import STACK

HOOK = STACK / "overlays/cont-init/50-couchdogs.sh"


def run_hook(home: Path, overlay: Path = STACK / "overlays") -> str:
    env = {
        "PATH": os.environ["PATH"],
        "COUCHDOGS_OVERLAY": str(overlay),
        "COUCHDOGS_HOME": str(home),
        "PUID": str(os.getuid()),
        "PGID": str(os.getgid()),
    }
    out = subprocess.run(
        ["bash", "-c", f"source '{HOOK}'; echo after"],
        env=env, capture_output=True, text=True, check=True,
    )
    return out.stdout + out.stderr


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "home"


def dolphin(home: Path, name: str) -> Path:
    return home / ".config/dolphin-emu" / name


def test_sets_keys_keeps_others(home: Path):
    f = dolphin(home, "Dolphin.ini")
    f.parent.mkdir(parents=True)
    f.write_text("[Analytics]\nID = x\n[Interface]\nConfirmStop = True\nTheme = Clean\n")
    log = run_hook(home)
    text = f.read_text()
    assert "ConfirmStop = False" in text
    assert "ConfirmStop = True" not in text
    assert "ID = x" in text and "Theme = Clean" in text
    assert "couchdogs: Dolphin.ini: set 5 keys" in log


def test_creates_missing_file(home: Path):
    run_hook(home)
    f = dolphin(home, "GCPadNew.ini")
    text = f.read_text()
    assert text.startswith("[GCPad1]\n")
    assert "Device = SDL/0/Xbox One S Controller" in text
    assert "Main Stick/Up = `Left Y+`" in text
    assert f.stat().st_uid == os.getuid()


def test_adds_missing_section(home: Path):
    f = dolphin(home, "Dolphin.ini")
    f.parent.mkdir(parents=True)
    f.write_text("[Interface]\nConfirmStop = True\n")
    run_hook(home)
    lines = f.read_text().splitlines()
    assert lines[:2] == ["[Interface]", "ConfirmStop = False"]
    assert "[DSP]" in lines
    assert lines[lines.index("[DSP]") + 1] == "DSPThread = True"


def test_key_in_wrong_section_untouched(home: Path):
    f = dolphin(home, "Dolphin.ini")
    f.parent.mkdir(parents=True)
    f.write_text("[Other]\nConfirmStop = True\n")
    run_hook(home)
    text = f.read_text()
    assert text.startswith("[Other]\nConfirmStop = True\n")
    assert "[Interface]\nConfirmStop = False\n" in text


def test_idempotent(home: Path):
    run_hook(home)
    first = {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    run_hook(home)
    assert {p: p.read_bytes() for p in home.rglob("*") if p.is_file()} == first


def test_sourcing_does_not_exit_caller(home: Path, tmp_path: Path):
    log = run_hook(home, overlay=tmp_path / "missing")
    assert log.rstrip().endswith("after")
    assert "couchdogs:" in log


def test_sway_custom_cfg_written(home: Path):
    run_hook(home)
    cfg = (home / ".config/sway/custom-cfg").read_text()
    assert "for_window [all] fullscreen enable" in cfg
    assert "removed in M1" in cfg
