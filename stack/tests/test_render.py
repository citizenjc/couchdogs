import json
import re
from datetime import date
from pathlib import Path

import pytest
import tomlkit

from conftest import REPO, STACK
from render import ConfigError, apply_entry, build_entry, main

FIXTURE = (STACK / "tests/fixtures/config.toml").read_text()
ENV = {
    "ROMS_DIR": "/srv/roms",
    "BIOS_DIR": "/srv/bios",
    "COUCHDOGS_DIR": "/opt/couchdogs/stack",
    "APP_MEM_LIMIT": "6g",
}
ROMS = {"gc": "ngc", "snes": "snes"}
ES_DE_BLOCK = re.compile(
    r"    \[\[profiles\.apps\]\]\n(?:    \w+ = [^\n]*\n)*?    title = 'EmulationStation'\n.*?(?=    \[\[profiles\.apps\]\]|\Z)",
    re.S,
)


def entry():
    return build_entry(ENV, ROMS)


def user_apps(text):
    doc = tomlkit.parse(text)
    profile = next(p for p in doc["profiles"] if p["id"] == "user")
    return profile["apps"]


def titles(text):
    return [a["title"] for a in user_apps(text)]


def es_de(text):
    return next(a for a in user_apps(text) if a["title"] == "EmulationStation")


def test_adds_entry_when_missing():
    without = ES_DE_BLOCK.sub("", FIXTURE)
    assert "EmulationStation" not in without
    out = apply_entry(without, entry())
    assert titles(out).count("EmulationStation") == 1
    doc = tomlkit.parse(out)
    other = next(p for p in doc["profiles"] if p["id"] != "user")
    assert [a["title"] for a in other["apps"]] == ["Wolf UI"]


def test_replaces_existing_entry():
    out = apply_entry(FIXTURE, entry())
    assert titles(out) == ["Firefox", "EmulationStation", "Kodi"]
    mounts = list(es_de(out)["runner"]["mounts"])
    assert "/old/roms/snes:/ROMs/snes:ro" not in mounts
    assert "/srv/roms/ngc:/ROMs/gc:ro" in mounts
    assert "/srv/roms/snes:/ROMs/snes:ro" in mounts
    assert "/srv/bios:/bios:ro" in mounts
    assert (
        "/opt/couchdogs/stack/overlays/cont-init/50-couchdogs.sh:/etc/cont-init.d/50-couchdogs.sh:ro"
        in mounts
    )
    assert "/opt/couchdogs/stack/overlays:/couchdogs/overlay:ro" in mounts
    assert not any("esde.AppImage" in m for m in mounts)


def test_appimage_mount_when_set():
    e = build_entry({**ENV, "ESDE_APPIMAGE": "/srv/apps/esde.AppImage"}, ROMS)
    mounts = list(es_de(apply_entry(FIXTURE, e))["runner"]["mounts"])
    assert "/srv/apps/esde.AppImage:/Applications/esde.AppImage:ro" in mounts


def test_rest_of_file_unchanged():
    out = apply_entry(FIXTURE, entry())
    assert ES_DE_BLOCK.sub("", out) == ES_DE_BLOCK.sub("", FIXTURE)


def test_idempotent():
    once = apply_entry(FIXTURE, entry())
    assert apply_entry(once, entry()) == once


def test_refuses_other_version():
    with pytest.raises(ConfigError):
        apply_entry(FIXTURE.replace("config_version = 7", "config_version = 6"), entry())


def test_refuses_duplicate_title(tmp_path: Path, monkeypatch):
    dup = FIXTURE.replace("title = 'Kodi'", "title = 'EmulationStation'")
    with pytest.raises(ConfigError):
        apply_entry(dup, entry())
    cfg = tmp_path / "config.toml"
    cfg.write_text(dup)
    setup_main_env(monkeypatch, tmp_path, cfg)
    assert main([]) != 0
    assert cfg.read_text() == dup
    assert list(tmp_path.glob("config.toml.before-*")) == []


def test_memory_limit_bytes():
    out = apply_entry(FIXTURE, entry())
    host = json.loads(es_de(out)["runner"]["base_create_json"])["HostConfig"]
    assert host["Memory"] == 6442450944
    assert host["MemorySwap"] == 6442450944
    assert host["CapAdd"] == ["NET_RAW", "MKNOD", "NET_ADMIN"]


def setup_main_env(monkeypatch, tmp_path, cfg):
    roms = tmp_path / "roms"
    (roms / "ngc").mkdir(parents=True, exist_ok=True)
    (roms / "mystuff").mkdir(exist_ok=True)
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("CONFIG", str(cfg))
    monkeypatch.setenv("ALIASES", str(STACK / "rom-aliases"))
    monkeypatch.setenv("ROMS_LIST_DIR", str(roms))


def test_main_backup_only_on_change(tmp_path: Path, monkeypatch, capsys):
    cfg = tmp_path / "config.toml"
    cfg.write_text(FIXTURE)
    setup_main_env(monkeypatch, tmp_path, cfg)
    assert main([]) == 0
    backup = tmp_path / f"config.toml.before-couchdogs-{date.today():%Y%m%d}"
    assert backup.read_text() == FIXTURE
    assert "/srv/roms/ngc:/ROMs/gc:ro" in cfg.read_text()
    assert "mystuff" in capsys.readouterr().out
    backup.unlink()
    assert main([]) == 0
    assert list(tmp_path.glob("config.toml.before-*")) == []


def test_main_missing_config_is_noop(tmp_path: Path, monkeypatch, capsys):
    cfg = tmp_path / "config.toml"
    setup_main_env(monkeypatch, tmp_path, cfg)
    assert main([]) == 0
    assert not cfg.exists()
    assert "config.toml not found; Wolf will create it, run up again" in capsys.readouterr().out


REAL = REPO / "local/prototype/wolf/etc/cfg/config.toml"


@pytest.mark.skipif(not REAL.exists(), reason="local prototype config not present")
def test_real_config_if_present():
    text = REAL.read_text()
    out = apply_entry(text, entry())
    before, after = tomlkit.parse(text), tomlkit.parse(out)
    assert len(after["paired_clients"]) == len(before["paired_clients"])
    assert titles(out) == titles(text)
    assert ES_DE_BLOCK.sub("", out) == ES_DE_BLOCK.sub("", text)


def test_main_says_how_to_load_changes(tmp_path: Path, monkeypatch, capsys):
    cfg = tmp_path / "config.toml"
    cfg.write_text(FIXTURE)
    setup_main_env(monkeypatch, tmp_path, cfg)
    assert main([]) == 0
    assert "docker compose stop wolf && docker compose up -d" in capsys.readouterr().out
    cfg.unlink()
    assert main([]) == 0
    assert "docker compose stop wolf && docker compose up -d" in capsys.readouterr().out


def test_mounts_own_startup_script():
    mounts = list(es_de(apply_entry(FIXTURE, entry()))["runner"]["mounts"])
    assert "/opt/couchdogs/stack/overlays/es-de/startup-app.sh:/opt/gow/startup-app.sh:ro" in mounts


def test_runs_gamescope():
    env = list(es_de(apply_entry(FIXTURE, entry()))["runner"]["env"])
    assert "RUN_GAMESCOPE=1" in env
    assert not any(e.startswith("RUN_SWAY") for e in env)
