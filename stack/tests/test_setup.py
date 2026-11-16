import os
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest

from conftest import REPO

GPU = "0000:01:00"


def make_sys(root: Path, gpus=(("card1", "renderD129", GPU, "HDMI-A-2", "connected"),), virtual=True, sound=((1, GPU + ".1"),)):
    devices = root / "devices"
    drm = root / "class/drm"
    drm.mkdir(parents=True)
    if virtual:
        add_card(root, "card0", "renderD128", "virtio0", "Virtual-1", "connected", "1024x768\n")
    for card, render, pci, conn, status in gpus:
        add_card(root, card, render, pci + ".0", conn, status, "1920x1080\n1280x720\n")
        add_card_connector(root, card, "DP-1", "disconnected", "")
    snd = root / "class/sound"
    snd.mkdir(parents=True)
    for idx, pci in sound:
        dev = devices / pci
        dev.mkdir(parents=True, exist_ok=True)
        (snd / f"card{idx}").mkdir()
        (snd / f"card{idx}/device").symlink_to(dev)
    return root


def add_card(root, card, render, pci, conn, status, modes):
    dev = root / "devices" / pci
    dev.mkdir(parents=True, exist_ok=True)
    for name in (card, render):
        (root / "class/drm" / name).mkdir()
        (root / "class/drm" / name / "device").symlink_to(dev)
    add_card_connector(root, card, conn, status, modes)


def add_card_connector(root, card, conn, status, modes):
    c = root / "class/drm" / f"{card}-{conn}"
    c.mkdir()
    (c / "status").write_text(status + "\n")
    (c / "modes").write_text(modes)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    (r / "stack").mkdir(parents=True)
    shutil.copy(REPO / "couchdogs", r / "couchdogs")
    for d in ("roms", "bios"):
        (tmp_path / d).mkdir()
    return r


def run(repo: Path, sysroot: Path, stdin: str = "", **env) -> subprocess.CompletedProcess:
    base = {
        "PATH": os.environ["PATH"],
        "SYSFS_ROOT": str(sysroot),
        "ROMS_DIR": str(repo.parent / "roms"),
        "BIOS_DIR": str(repo.parent / "bios"),
    }
    return subprocess.run(
        [str(repo / "couchdogs"), "setup"], input=stdin, text=True, capture_output=True,
        env={**base, **env}, timeout=20,
    )


def read_env(repo: Path) -> dict[str, str]:
    lines = (repo / "stack/.env").read_text().splitlines()
    return dict(l.split("=", 1) for l in lines if l and not l.startswith("#"))


def test_skips_virtual_connector(repo, tmp_path):
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1")
    assert r.returncode == 0, r.stderr
    env = read_env(repo)
    assert env["DRI_CARD"] == "/dev/dri/card1"
    assert env["RENDER_NODE"] == "/dev/dri/renderD129"
    assert env["SOUND_CARD"] == "1"
    assert env["TV_RESOLUTION"] == "1920x1080"
    assert env["TV_FPS"] == "60"
    assert env["COUCHDOGS_DIR"] == str(repo / "stack")
    assert env["COUCHDOGS_DATA"] == str(repo / "stack/data/wolf")
    assert env["ROMS_DIR"] == str(tmp_path / "roms")


def two_gpus(tmp_path):
    return make_sys(
        tmp_path / "sys",
        gpus=(("card1", "renderD129", GPU, "HDMI-A-1", "connected"),
              ("card2", "renderD130", "0000:02:00", "DP-2", "connected")),
        sound=((1, GPU + ".1"), (2, "0000:02:00.1")),
    )


def test_two_connected_gpus_asks(repo, tmp_path):
    sysroot = two_gpus(tmp_path)
    r = run(repo, sysroot, stdin="2\ny\n")
    assert r.returncode == 0, r.stderr
    env = read_env(repo)
    assert env["DRI_CARD"] == "/dev/dri/card2"
    assert env["RENDER_NODE"] == "/dev/dri/renderD130"
    assert env["SOUND_CARD"] == "2"
    (repo / "stack/.env").unlink()
    r = run(repo, sysroot, ASSUME_YES="1")
    assert r.returncode != 0
    assert "several GPUs" in r.stdout + r.stderr


def test_no_connected_gpu_fails(repo, tmp_path):
    sysroot = make_sys(tmp_path / "sys", gpus=(("card1", "renderD129", GPU, "HDMI-A-2", "disconnected"),))
    r = run(repo, sysroot, ASSUME_YES="1")
    assert r.returncode == 1
    assert "no GPU with a connected HDMI or DisplayPort output" in r.stderr
    assert not (repo / "stack/.env").exists()


def test_missing_roms_dir_fails(repo, tmp_path):
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1", ROMS_DIR=str(tmp_path / "nope"))
    assert r.returncode == 1
    assert "nope" in r.stderr
    assert not (repo / "stack/.env").exists()


def test_existing_env_not_overwritten(repo, tmp_path):
    sysroot = make_sys(tmp_path / "sys")
    (repo / "stack/.env").write_text("MINE=1\n")
    r = run(repo, sysroot, stdin="no\n")
    assert r.returncode != 0
    assert (repo / "stack/.env").read_text() == "MINE=1\n"
    r = run(repo, sysroot, ASSUME_YES="1")
    assert (repo / "stack/.env").read_text() == "MINE=1\n"
    r = run(repo, sysroot, stdin="rewrite\ny\n")
    assert r.returncode == 0, r.stderr
    backup = repo / f"stack/.env.before-setup-{date.today():%Y%m%d}"
    assert backup.read_text() == "MINE=1\n"
    assert read_env(repo)["DRI_CARD"] == "/dev/dri/card1"


def test_shows_values_before_writing(repo, tmp_path):
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1")
    out = r.stdout
    written = out.index("wrote stack/.env")
    for key in read_env(repo):
        assert -1 < out.find(key + "=") < written, key


def test_dry_run_writes_nothing(repo, tmp_path):
    r = run(repo, make_sys(tmp_path / "sys"), DRY="1")
    assert r.returncode == 0, r.stderr
    assert "RENDER_NODE=/dev/dri/renderD129" in r.stdout
    assert "DRY=1: not writing stack/.env" in r.stdout
    assert not (repo / "stack/.env").exists()


def test_usage(repo):
    r = subprocess.run([str(repo / "couchdogs")], capture_output=True, text=True)
    assert r.returncode == 2
    assert "setup" in r.stderr


def test_rewrite_keeps_data_folders_and_backups(repo, tmp_path):
    sysroot = make_sys(tmp_path / "sys")
    (repo / "stack/.env").write_text(
        "COUCHDOGS_DATA=/srv/wolf\nTV_RESOLUTION=1920x1080\nDRI_CARD=/dev/dri/card9\n"
    )
    original = (repo / "stack/.env").read_text()
    assert run(repo, sysroot, stdin="rewrite\ny\n").returncode == 0
    env = read_env(repo)
    assert env["COUCHDOGS_DATA"] == "/srv/wolf"
    assert env["TV_RESOLUTION"] == "1920x1080"
    assert env["DRI_CARD"] == "/dev/dri/card1"
    assert run(repo, sysroot, stdin="rewrite\ny\n").returncode == 0
    backups = sorted((repo / "stack").glob(".env.before-setup-*"))
    assert len(backups) == 2
    assert original in [b.read_text() for b in backups]


def test_sound_on_other_device_warns(repo, tmp_path):
    # Intel iGPU: HDMI audio is on the chipset's audio controller, not the GPU's slot.
    sysroot = make_sys(tmp_path / "sys", sound=((0, "0000:00:1f.3"),))
    r = run(repo, sysroot, ASSUME_YES="1")
    assert r.returncode == 0, r.stderr
    assert read_env(repo)["SOUND_CARD"] == "0"
    assert "/proc/asound/cards" in r.stderr


def test_rewrite_keeps_control_token_without_printing_it(repo, tmp_path):
    sysroot = make_sys(tmp_path / "sys")
    token = "a1b2c3d4" * 6
    (repo / "stack/.env").write_text(f"TV_CONTROL_TOKEN={token}\nTV_CONTROL_PORT=9000\n")
    r = run(repo, sysroot, stdin="rewrite\ny\n")
    assert r.returncode == 0, r.stderr
    env = read_env(repo)
    assert env["TV_CONTROL_TOKEN"] == token
    assert env["TV_CONTROL_PORT"] == "9000"
    assert token not in r.stdout + r.stderr
    assert "TV_CONTROL_TOKEN=(set, not shown)" in r.stdout
    assert (repo / "stack/.env").stat().st_mode & 0o077 == 0  # holds the token


def test_control_off_by_default(repo, tmp_path):
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1")
    assert r.returncode == 0, r.stderr
    env = read_env(repo)
    assert env["TV_CONTROL_TOKEN"] == ""
    assert env["TV_CONTROL_PORT"] == "8960"


def test_writes_every_setting_in_env_example(repo, tmp_path):
    import re
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1")
    assert r.returncode == 0, r.stderr
    example = (REPO / "stack/.env.example").read_text()
    assert set(re.findall(r"^([A-Z_]+)=", example, re.M)) <= set(read_env(repo)), "setup misses a setting"


def test_new_install_defaults(repo, tmp_path):
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1")
    assert r.returncode == 0, r.stderr
    env = read_env(repo)
    assert env["COUCHDOGS_MEM_BUDGET"] == "8g"
    assert env["MEDIA_DIR"] == ""


# Settings of the old Wolf-driven TV path (removed 2026-11-14): one TV path,
# nothing to pick.
OLD_TV_PATH = ("COMPOSE_PROFILES", "TV_DATA", "TV_APP", "TV_MODE", "TV_CLIENT_ID", "TV_KMS_CONNECTOR",
               "TV_VIDEO_SINK", "TV_AUDIO_SINK", "SHELL_ENGINE")


def test_rewrite_drops_the_old_tv_path(repo, tmp_path):
    (repo / "stack/.env").write_text(
        "COMPOSE_PROFILES=screen\nTV_MODE=direct\nTV_APP=Couchdogs\nTV_CLIENT_ID=123\nTV_KMS_CONNECTOR=94\n"
        "TV_DATA=/srv/tv\nSHELL_ENGINE=servo\nTV_KMS_CONNECTOR_NAME=HDMI-A-1\n"
        "COUCHDOGS_MEM_BUDGET=12g\nMEDIA_DIR=/srv/media\n")
    assert run(repo, make_sys(tmp_path / "sys"), stdin="rewrite\ny\n").returncode == 0
    env = read_env(repo)
    for key in OLD_TV_PATH:
        assert key not in env, key
    assert env["TV_KMS_CONNECTOR_NAME"] == "HDMI-A-1"
    assert env["COUCHDOGS_MEM_BUDGET"] == "12g"
    assert env["MEDIA_DIR"] == "/srv/media"


def test_pair_runs_the_client_in_the_server_container(repo, tmp_path):
    # A stub docker on PATH records what the tool runs; no Docker needed.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.args"
    (bin_dir / "docker").write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" > {log}\n')
    (bin_dir / "docker").chmod(0o755)
    r = subprocess.run(
        [str(repo / "couchdogs"), "pair", "a1b2c3d4", "1234"], capture_output=True, text=True,
        stdin=subprocess.DEVNULL, env={"PATH": f"{bin_dir}:{os.environ['PATH']}"}, timeout=20,
    )
    assert r.returncode == 0, r.stderr
    assert log.read_text().splitlines() == [
        "compose", "-f", str(repo / "stack/compose.yml"), "exec", "-T", "server",
        "python3", "/usr/local/lib/couchdogs/pair_cli.py", "a1b2c3d4", "1234",
    ]


def test_usage_names_pair(repo):
    r = subprocess.run([str(repo / "couchdogs")], capture_output=True, text=True)
    assert "pair" in r.stderr


def test_password_runs_household_set_in_the_runner_container(repo, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.args"
    (bin_dir / "docker").write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" > {log}\n')
    (bin_dir / "docker").chmod(0o755)
    r = subprocess.run(
        [str(repo / "couchdogs"), "password"], capture_output=True, text=True,
        stdin=subprocess.DEVNULL, env={"PATH": f"{bin_dir}:{os.environ['PATH']}"}, timeout=20,
    )
    assert r.returncode == 0, r.stderr
    assert log.read_text().splitlines() == [
        "compose", "-f", str(repo / "stack/compose.yml"), "exec", "-T", "runner",
        "python", "/app/household.py", "set",
    ]


def test_usage_names_password(repo):
    r = subprocess.run([str(repo / "couchdogs")], capture_output=True, text=True)
    assert "password" in r.stderr


# --- GPU vendor (ADR 0023) ---------------------------------------------------------

def set_vendor(sysroot: Path, vendor: str, pci: str = GPU + ".0"):
    (sysroot / "devices" / pci / "vendor").write_text(vendor + "\n")


def set_modeset(sysroot: Path, value: str):
    param = sysroot / "module/nvidia_drm/parameters"
    param.mkdir(parents=True)
    (param / "modeset").write_text(value + "\n")


@pytest.mark.parametrize("vendor,name", [("0x1002", "amd"), ("0x8086", "intel"), ("0x10DE", "nvidia"),
                                         ("0x10de", "nvidia"), ("0x1234", "other")])
def test_gpu_vendor_is_detected_from_the_card(repo, tmp_path, vendor, name):
    sysroot = make_sys(tmp_path / "sys")
    set_vendor(sysroot, vendor)
    set_modeset(sysroot, "Y")
    r = run(repo, sysroot, ASSUME_YES="1")
    assert r.returncode == 0, r.stderr
    assert read_env(repo)["GPU_VENDOR"] == name


def test_gpu_vendor_without_a_vendor_file_is_other(repo, tmp_path):
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1")
    assert r.returncode == 0, r.stderr
    assert read_env(repo)["GPU_VENDOR"] == "other"


def test_amd_has_no_compose_file_and_no_nvidia_notes(repo, tmp_path):
    sysroot = make_sys(tmp_path / "sys")
    set_vendor(sysroot, "0x1002")
    r = run(repo, sysroot, ASSUME_YES="1")
    assert r.returncode == 0, r.stderr
    env = read_env(repo)
    assert env["GPU_VENDOR"] == "amd"
    assert "COMPOSE_FILE" not in env
    assert "Container Toolkit" not in r.stderr and "modeset" not in r.stderr


def test_nvidia_with_modeset_writes_compose_file_and_names_the_toolkit(repo, tmp_path):
    sysroot = make_sys(tmp_path / "sys")
    set_vendor(sysroot, "0x10de")
    set_modeset(sysroot, "Y")
    r = run(repo, sysroot, ASSUME_YES="1")
    assert r.returncode == 0, r.stderr
    env = read_env(repo)
    assert env["GPU_VENDOR"] == "nvidia"
    assert env["COMPOSE_FILE"] == "compose.yml:compose.nvidia.yml"
    assert "NVIDIA Container Toolkit" in r.stderr
    assert "modeset" not in r.stderr


@pytest.mark.parametrize("value", [None, "N"])
def test_nvidia_without_modeset_warns(repo, tmp_path, value):
    sysroot = make_sys(tmp_path / "sys")
    set_vendor(sysroot, "0x10de")
    if value is not None:
        set_modeset(sysroot, value)
    r = run(repo, sysroot, ASSUME_YES="1")
    assert r.returncode == 0, r.stderr
    assert "nvidia-drm.modeset=1" in r.stderr
    assert "NVIDIA Container Toolkit" in r.stderr
    assert read_env(repo)["COMPOSE_FILE"] == "compose.yml:compose.nvidia.yml"


def test_gpu_vendor_is_detected_again_on_a_rewrite(repo, tmp_path):
    sysroot = make_sys(tmp_path / "sys")
    set_vendor(sysroot, "0x10de")
    set_modeset(sysroot, "Y")
    assert run(repo, sysroot, ASSUME_YES="1").returncode == 0
    set_vendor(sysroot, "0x1002")
    r = run(repo, sysroot, stdin="rewrite\ny\n")
    assert r.returncode == 0, r.stderr
    env = read_env(repo)
    assert env["GPU_VENDOR"] == "amd" and "COMPOSE_FILE" not in env
