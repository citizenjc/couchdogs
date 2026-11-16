import os
import subprocess
from pathlib import Path

import pytest

from conftest import STACK

HOOK = STACK / "images/es-de/overlay/50-couchdogs.sh"


def run_hook(home: Path, overlay: Path = STACK / "images/es-de/overlay", path: str | None = None) -> str:
    env = {
        "PATH": path or os.environ["PATH"],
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
    assert "couchdogs: Dolphin.ini: set 6 keys" in log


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


def test_no_sway_cfg(home: Path):
    # Gamescope needs no window rules (M1).
    run_hook(home)
    assert not (home / ".config/sway").exists()


def test_dolphin_defaults(home: Path):
    run_hook(home)
    core = dolphin(home, "Dolphin.ini").read_text()
    assert "CPUThread = True" in core and "GFXBackend = Vulkan" in core
    assert "Fullscreen" not in core
    gfx = dolphin(home, "GFX.ini").read_text()
    assert "InternalResolution = 2" in gfx and "ShaderCompilationMode = 2" in gfx


def test_hotkeys_clear_fullscreen(home: Path):
    f = dolphin(home, "Hotkeys.ini")
    f.parent.mkdir(parents=True)
    f.write_text("[Hotkeys]\nGeneral/Toggle Fullscreen = `Back` & `Shoulder L`\n")
    run_hook(home)
    lines = f.read_text().splitlines()
    assert "General/Toggle Fullscreen = " in lines
    assert "Save State/Save State Slot 1 = `Back` & `Trigger R`" in lines
    assert "Load State/Load State Slot 1 = `Back` & `Trigger L`" in lines


def test_game_settings_merged(home: Path):
    gs = home / ".local/share/dolphin-emu/GameSettings"
    gs.mkdir(parents=True)
    (gs / "GALE01.ini").write_text("[Core]\nCPUThread = True\n")
    log = run_hook(home)
    fifa = (gs / "GFYE69.ini").read_text()
    assert "CPUThread = False" in fifa and "EFBAccessEnable = False" in fifa
    assert (gs / "GALE01.ini").read_text() == "[Core]\nCPUThread = True\n"
    assert (gs / "GFYE69.ini").stat().st_uid == os.getuid()
    assert "couchdogs: GameSettings/GFYE69.ini: set 2 keys" in log


def test_game_settings_dirs_created(home: Path):
    run_hook(home)
    assert (home / ".local/share/dolphin-emu/GameSettings/GFYE69.ini").is_file()
    assert (home / ".local/share/dolphin-emu").stat().st_uid == os.getuid()


def test_created_dirs_chowned(home: Path, tmp_path: Path):
    # Tests run as the PUID user, so a real chown proves nothing: log the calls.
    bin_dir, log = tmp_path / "bin", tmp_path / "chown.log"
    bin_dir.mkdir()
    (bin_dir / "chown").write_text(f'#!/bin/bash\necho "$@" >> {log}\n')
    (bin_dir / "chown").chmod(0o755)
    run_hook(home, path=f"{bin_dir}:{os.environ['PATH']}")
    chowned = {Path(a) for line in log.read_text().splitlines() for a in line.split()[1:] if a.startswith("/")}
    for d in [".config", ".config/dolphin-emu", ".local", ".local/share",
              ".local/share/dolphin-emu", ".local/share/dolphin-emu/GameSettings",
              ".local/share/dolphin-emu/GameSettings/GFYE69.ini"]:
        assert home / d in chowned, d
    assert home not in chowned


WOLF_RULES = """<?xml version="1.0"?>
<!-- Wolf ES-DE image ships standalone emulators in /Applications/*-emu.AppImage -->
<ruleList>
    <emulator name="DOLPHIN"><rule type="staticpath"><entry>/Applications/dolphin-emu.AppImage</entry></rule></emulator>
    <emulator name="PCSX2"><rule type="staticpath"><entry>/Applications/pcsx2-emu.AppImage</entry></rule></emulator>
</ruleList>
"""


def find_rules(home: Path) -> Path:
    return home / "ES-DE/custom_systems/es_find_rules.xml"


def test_wolf_find_rules_set_aside(home: Path):
    f = find_rules(home)
    f.parent.mkdir(parents=True)
    f.write_text(WOLF_RULES)
    log = run_hook(home)
    assert not f.exists()
    assert (f.parent / "es_find_rules.xml.before-couchdogs").read_text() == WOLF_RULES
    assert "es_find_rules.xml points only at Wolf's /Applications" in log
    assert run_hook(home).count("es_find_rules") == 0


def test_mixed_find_rules_kept(home: Path):
    f = find_rules(home)
    f.parent.mkdir(parents=True)
    mixed = WOLF_RULES.replace("/Applications/pcsx2-emu.AppImage", "/opt/my/pcsx2")
    f.write_text(mixed)
    log = run_hook(home)
    assert f.read_text() == mixed
    assert "/Applications/dolphin-emu.AppImage" in log and "missing" in log
