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
    # Setup refuses to write TV=off without it: compose would then fail.
    shutil.copy(REPO / "stack/compose.no-tv.yml", r / "stack/compose.no-tv.yml")
    return r


def run(repo: Path, sysroot: Path, stdin: str = "", cwd=None, **env) -> subprocess.CompletedProcess:
    base = {
        "PATH": os.environ["PATH"],
        "SYSFS_ROOT": str(sysroot),
    }
    return subprocess.run(
        [str(repo / "couchdogs"), "setup"], input=stdin, text=True, capture_output=True,
        env={**base, **env}, timeout=20, cwd=cwd,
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
    assert "COUCHDOGS_DIR" not in env


def two_gpus(tmp_path):
    return make_sys(
        tmp_path / "sys",
        gpus=(("card1", "renderD129", GPU, "HDMI-A-1", "connected"),
              ("card2", "renderD130", "0000:02:00", "DP-2", "connected")),
        sound=((1, GPU + ".1"), (2, "0000:02:00.1")),
    )


def test_two_connected_gpus_asks(repo, tmp_path):
    sysroot = two_gpus(tmp_path)
    r = run(repo, sysroot, stdin="2\n\n\ny\n")
    assert r.returncode == 0, r.stderr
    env = read_env(repo)
    assert env["DRI_CARD"] == "/dev/dri/card2"
    assert env["RENDER_NODE"] == "/dev/dri/renderD130"
    assert env["SOUND_CARD"] == "2"
    (repo / "stack/.env").unlink()
    r = run(repo, sysroot, ASSUME_YES="1")
    assert r.returncode != 0
    assert "several GPUs" in r.stdout + r.stderr


def no_output_sys(tmp_path, name="sys"):
    """One GPU with nothing connected: no TV, but a render node."""
    return make_sys(tmp_path / name, virtual=False,
                    gpus=(("card1", "renderD129", GPU, "HDMI-A-2", "disconnected"),))


def test_no_connected_output_sets_up_without_a_tv(repo, tmp_path):
    # ADR 0032: a household that only streams to phones and handhelds needs no
    # TV, but it still needs a GPU: device screens and the encoder use its
    # render node.
    r = run(repo, no_output_sys(tmp_path), ASSUME_YES="1")
    assert r.returncode == 0, r.stderr
    env = read_env(repo)
    assert env["TV"] == "off"
    assert env["DRI_CARD"] == "/dev/dri/card1"
    assert env["RENDER_NODE"] == "/dev/dri/renderD129"
    # The override that leaves screen-tv and the TV's shell out.
    assert env["COMPOSE_FILE"] == "compose.yml:compose.no-tv.yml"
    assert "COMPOSE_PROFILES" not in env
    assert "No TV found: setting up without one" in r.stdout
    # The TV's own settings keep their defaults, so turning a TV on later is
    # setup again and nothing else.
    assert env["TV_RESOLUTION"] == "1920x1080"
    assert env["TV_FPS"] == "60"
    assert env["TV_KMS_CONNECTOR_NAME"] == ""
    assert env["SOUND_CARD"] == "0"


def test_setting_up_without_a_tv_can_be_refused(repo, tmp_path):
    r = run(repo, no_output_sys(tmp_path), stdin="n\n")
    assert r.returncode != 0
    assert not (repo / "stack/.env").exists()


def test_no_output_and_no_render_node_fails(repo, tmp_path):
    sysroot = no_output_sys(tmp_path)
    (sysroot / "class/drm/renderD129").rename(sysroot / "class/drm/nothing-here")
    r = run(repo, sysroot, ASSUME_YES="1")
    assert r.returncode == 1
    assert "no GPU with a render node" in r.stderr
    assert not (repo / "stack/.env").exists()


def test_several_gpus_without_a_tv_asks(repo, tmp_path):
    # card0 (virtual) and card1, neither with an output: two render nodes to
    # pick from, and no TV output to tell them apart.
    sysroot = make_sys(tmp_path / "sys",
                       gpus=(("card1", "renderD129", GPU, "HDMI-A-2", "disconnected"),))
    r = run(repo, sysroot, stdin="\n2\n\n\ny\n")
    assert r.returncode == 0, r.stderr
    env = read_env(repo)
    assert env["TV"] == "off"
    assert env["DRI_CARD"] == "/dev/dri/card1"
    assert env["RENDER_NODE"] == "/dev/dri/renderD129"
    (repo / "stack/.env").unlink()
    r = run(repo, sysroot, ASSUME_YES="1")
    assert r.returncode != 0
    assert "several GPUs" in r.stdout + r.stderr


def test_a_connected_output_sets_tv_on_and_no_override(repo, tmp_path):
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1")
    assert r.returncode == 0, r.stderr
    env = read_env(repo)
    assert env["TV"] == "on"
    # The TV's two services have no profile in compose.yml: nothing to add.
    assert "COMPOSE_FILE" not in env and "COMPOSE_PROFILES" not in env
    assert "TV output: card1 HDMI-A-2" in r.stdout


def test_an_env_from_before_tv_keeps_its_tv(repo, tmp_path):
    # The owner's install: an .env with no TV key and no COMPOSE_FILE. A
    # rewrite with the TV on adds TV=on and still no override.
    (repo / "stack/.env").write_text(f"DATA_DIR={tmp_path}/d\nLIBRARY_DIR={tmp_path}/l\nSOUND_CARD=1\n")
    assert run(repo, make_sys(tmp_path / "sys"), stdin="rewrite\ny\n").returncode == 0
    env = read_env(repo)
    assert env["TV"] == "on" and "COMPOSE_FILE" not in env


def test_the_no_tv_file_follows_the_outputs_and_keeps_other_files(repo, tmp_path):
    (repo / "stack/.env").write_text("COMPOSE_FILE=compose.yml:compose.build.yml\n")
    sysroot = no_output_sys(tmp_path, "sys-notv")
    # No TV: "Set up without a TV?", the two folders, "rewrite", "write".
    assert run(repo, sysroot, stdin="\n\n\nrewrite\ny\n").returncode == 0
    env = read_env(repo)
    assert env["COMPOSE_FILE"] == "compose.yml:compose.build.yml:compose.no-tv.yml" and env["TV"] == "off"
    # A TV connected later: the override goes, the clone's build file stays.
    assert run(repo, make_sys(tmp_path / "sys"), stdin="rewrite\ny\n").returncode == 0
    env = read_env(repo)
    assert env["COMPOSE_FILE"] == "compose.yml:compose.build.yml" and env["TV"] == "on"


def test_no_tv_without_the_override_file_fails(repo, tmp_path):
    # An install folder from before ADR 0032: compose would fail on every
    # command with COMPOSE_FILE naming a missing file, so setup says what to save.
    (repo / "stack/compose.no-tv.yml").unlink()
    r = run(repo, no_output_sys(tmp_path), ASSUME_YES="1")
    assert r.returncode == 1
    assert "compose.no-tv.yml" in r.stderr
    assert not (repo / "stack/.env").exists()


def test_existing_env_not_overwritten(repo, tmp_path):
    sysroot = make_sys(tmp_path / "sys")
    (repo / "stack/.env").write_text("MINE=1\n")
    r = run(repo, sysroot, stdin="no\n")
    assert r.returncode != 0
    assert (repo / "stack/.env").read_text() == "MINE=1\n"
    r = run(repo, sysroot, ASSUME_YES="1")
    assert (repo / "stack/.env").read_text() == "MINE=1\n"
    r = run(repo, sysroot, stdin="\n\nrewrite\ny\n")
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
        f"DATA_DIR={tmp_path}/wolf\nLIBRARY_DIR={tmp_path}/lib\nTV_RESOLUTION=1920x1080\nDRI_CARD=/dev/dri/card9\n"
    )
    original = (repo / "stack/.env").read_text()
    assert run(repo, sysroot, stdin="rewrite\ny\n").returncode == 0
    env = read_env(repo)
    assert env["DATA_DIR"] == f"{tmp_path}/wolf"
    assert env["DATA_DIR"] == f"{tmp_path}/wolf"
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
    r = run(repo, sysroot, stdin="\n\nrewrite\ny\n")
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
    assert "MEDIA_DIR" not in env


# Settings of the old Wolf-driven TV path (removed 2026-11-14): one TV path,
# nothing to pick.
OLD_TV_PATH = ("COMPOSE_PROFILES", "TV_DATA", "TV_APP", "TV_MODE", "TV_CLIENT_ID", "TV_KMS_CONNECTOR",
               "TV_VIDEO_SINK", "TV_AUDIO_SINK", "SHELL_ENGINE")


def test_rewrite_drops_the_old_tv_path(repo, tmp_path):
    (repo / "stack/.env").write_text(
        "COMPOSE_PROFILES=screen\nTV_MODE=direct\nTV_APP=Couchdogs\nTV_CLIENT_ID=123\nTV_KMS_CONNECTOR=94\n"
        "TV_DATA=/srv/tv\nSHELL_ENGINE=servo\nTV_KMS_CONNECTOR_NAME=HDMI-A-1\n"
        "COUCHDOGS_MEM_BUDGET=12g\nMEDIA_DIR=/srv/media\n")
    assert run(repo, make_sys(tmp_path / "sys"), stdin="\n\nrewrite\ny\n").returncode == 0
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


def test_code_prints_the_sign_in_code_from_the_runner_container(repo, tmp_path):
    # ADR 0031: the code's key lives in the runner's file, so the host command
    # runs there, the way the password command did, and needs no terminal.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.args"
    (bin_dir / "docker").write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" > {log}\n')
    (bin_dir / "docker").chmod(0o755)
    r = subprocess.run(
        [str(repo / "couchdogs"), "code"], capture_output=True, text=True,
        stdin=subprocess.DEVNULL, env={"PATH": f"{bin_dir}:{os.environ['PATH']}"}, timeout=20,
    )
    assert r.returncode == 0, r.stderr
    assert log.read_text().splitlines() == [
        "compose", "-f", str(repo / "stack/compose.yml"), "exec", "-T", "runner",
        "python", "/app/household.py", "code",
    ]


def test_usage_names_code_and_no_password(repo):
    r = subprocess.run([str(repo / "couchdogs")], capture_output=True, text=True)
    assert "./couchdogs code" in r.stderr
    assert "password" not in r.stderr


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


# --- data and library folders (install-folders plan, task 5) -------------------------

def test_defaults_beside_compose(repo, tmp_path):
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1")
    assert r.returncode == 0, r.stderr
    env = read_env(repo)
    assert env["DATA_DIR"] == str(repo / "stack/data")
    assert env["LIBRARY_DIR"] == str(repo / "stack/library")
    assert not {"ROMS_DIR", "BIOS_DIR", "MEDIA_DIR", "GAMES_DIR", "COUCHDOGS_DATA"} & set(env)
    for sub in ("apps", "server", "runner"):
        assert (repo / "stack/data" / sub).is_dir()
    for sub in ("roms", "bios", "media", "games"):
        assert (repo / "stack/library" / sub).is_dir()
    assert (repo / "stack/data/server").stat().st_mode & 0o777 == 0o700
    assert "roms -> " + str(repo / "stack/library/roms") + " (missing)" in r.stdout


def test_install_folder_layout(tmp_path):
    inst = tmp_path / "install"
    inst.mkdir()
    shutil.copy(REPO / "couchdogs", inst / "couchdogs")
    (inst / "compose.yml").write_text("services: {}\n")
    r = run(inst, make_sys(tmp_path / "sys"), ASSUME_YES="1")
    assert r.returncode == 0, r.stderr
    env = dict(l.split("=", 1) for l in (inst / ".env").read_text().splitlines() if l and l[0] != "#")
    assert env["DATA_DIR"] == str(inst / "data")
    assert not (inst / "stack").exists()
    assert "wrote .env" in r.stdout
    assert "next: docker compose pull && docker compose up -d" in r.stdout


def test_clone_next_step_points_at_images_readme(repo, tmp_path):
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1")
    assert "stack/images/README.md" in r.stdout
    assert "pull_policy" not in r.stdout


def test_questions_ask_both_folders(repo, tmp_path):
    data, lib = tmp_path / "d", tmp_path / "l"
    r = run(repo, make_sys(tmp_path / "sys"), stdin=f"{data}\n{lib}\ny\nn\n")
    assert r.returncode == 0, r.stderr
    assert "data folder: " + str(data) in r.stdout
    env = read_env(repo)
    assert env["DATA_DIR"] == str(data) and env["LIBRARY_DIR"] == str(lib)
    assert (data / "server").is_dir()
    assert not lib.exists()  # said n to creating the library folders


def test_relative_answer_becomes_absolute(repo, tmp_path):
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1", DATA_DIR="rel/data", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert read_env(repo)["DATA_DIR"] == str(tmp_path / "rel/data")


def test_override_kept_and_shown(repo, tmp_path):
    (repo / "stack/.env").write_text(f"ROMS_DIR=/srv/r\nDATA_DIR={tmp_path / 'd'}\nLIBRARY_DIR={tmp_path / 'lib'}\n")
    r = run(repo, make_sys(tmp_path / "sys"), stdin="rewrite\ny\nn\n", DRY="0")
    assert r.returncode == 0, r.stderr
    env = read_env(repo)
    assert env["ROMS_DIR"] == "/srv/r" and env["DATA_DIR"] == str(tmp_path / "d")
    assert "roms -> /srv/r (missing) (set by ROMS_DIR)" in r.stdout or "roms -> /srv/r (found) (set by ROMS_DIR)" in r.stdout


def test_rerun_keeps_existing_data_dir(repo, tmp_path):
    sysroot = make_sys(tmp_path / "sys")
    assert run(repo, sysroot, ASSUME_YES="1", DATA_DIR=str(tmp_path / "mine")).returncode == 0
    r = run(repo, sysroot, stdin="rewrite\ny\n")
    assert r.returncode == 0, r.stderr
    assert read_env(repo)["DATA_DIR"] == str(tmp_path / "mine")


def test_path_with_space(repo, tmp_path):
    lib = tmp_path / "my library"
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1", LIBRARY_DIR=str(lib))
    assert r.returncode == 0, r.stderr
    assert f"LIBRARY_DIR={lib}\n" in (repo / "stack/.env").read_text()
    assert (lib / "roms").is_dir() and (lib / "games").is_dir()


def test_space_path_reads_back_through_compose(repo, tmp_path):
    import shutil as sh
    # A standalone compose binary (COUCHDOGS_COMPOSE, else docker-compose on PATH).
    found = os.environ.get("COUCHDOGS_COMPOSE") or sh.which("docker-compose")
    if not found:
        pytest.skip("no standalone docker-compose")
    compose = Path(found)
    lib = tmp_path / "my library"
    data = tmp_path / "my data"
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1", LIBRARY_DIR=str(lib), DATA_DIR=str(data))
    assert r.returncode == 0, r.stderr
    for f in ("compose.yml",):
        sh.copy(REPO / "stack" / f, repo / "stack" / f)
    out = subprocess.run([str(compose), "-f", str(repo / "stack/compose.yml"), "config"], capture_output=True,
                         text=True, cwd=repo / "stack", env={"PATH": os.environ["PATH"]}, timeout=60)
    assert out.returncode == 0, out.stderr
    assert f"source: {lib}\n" in out.stdout  # the runner's read-only /library view
    assert f"source: {data}/apps" in out.stdout


def test_existing_library_untouched(repo, tmp_path):
    lib = tmp_path / "lib"
    (lib / "roms").mkdir(parents=True)
    f = lib / "roms/game.iso"
    f.write_text("x")
    os.utime(lib / "roms", (1000, 1000))
    os.utime(f, (1000, 1000))
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1", LIBRARY_DIR=str(lib))
    assert r.returncode == 0, r.stderr
    assert f.read_text() == "x"
    assert (lib / "roms").stat().st_mtime == 1000 and f.stat().st_mtime == 1000
    assert "roms -> " + str(lib / "roms") + " (found)" in r.stdout
    assert (lib / "bios").is_dir()


def test_dry_run_creates_no_folder(repo, tmp_path):
    r = run(repo, make_sys(tmp_path / "sys"), DRY="1", ASSUME_YES="1")
    assert r.returncode == 0, r.stderr
    assert not (repo / "stack/data").exists() and not (repo / "stack/library").exists()


def test_image_lines_and_build_compose_file_kept(repo, tmp_path):
    (repo / "stack/.env").write_text(
        "IMAGE_PREFIX=\nIMAGE_TAG=local\nCOMPOSE_FILE=compose.yml:compose.build.yml\nWOLF_DIR=/srv/wolf\n"
        "COUCHDOGS_DATA=/old\n")
    r = run(repo, make_sys(tmp_path / "sys"), stdin="\n\nrewrite\ny\nn\n")
    assert r.returncode == 0, r.stderr
    text = (repo / "stack/.env").read_text()
    assert "\nIMAGE_PREFIX=\n" in text
    env = read_env(repo)
    assert env["IMAGE_TAG"] == "local" and env["WOLF_DIR"] == "/srv/wolf"
    assert env["COMPOSE_FILE"] == "compose.yml:compose.build.yml"
    assert "COUCHDOGS_DATA" not in env


def test_nvidia_merges_with_build_compose_file(repo, tmp_path):
    sysroot = make_sys(tmp_path / "sys")
    set_vendor(sysroot, "0x10de")
    set_modeset(sysroot, "Y")
    (repo / "stack/.env").write_text("COMPOSE_FILE=compose.yml:compose.build.yml\n")
    r = run(repo, sysroot, stdin="\n\nrewrite\ny\nn\n")
    assert r.returncode == 0, r.stderr
    assert read_env(repo)["COMPOSE_FILE"] == "compose.yml:compose.build.yml:compose.nvidia.yml"
    set_vendor(sysroot, "0x1002")
    r = run(repo, sysroot, stdin="rewrite\ny\nn\n")
    assert read_env(repo)["COMPOSE_FILE"] == "compose.yml:compose.build.yml"


def fake_docker(tmp_path, ps_output, log):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "docker").write_text(
        f'#!/bin/bash\nprintf "%s\\n" "$@" >> {log}\n[[ "$1" == ps ]] && echo "{ps_output}"\nexit 0\n'
    )
    (bin_dir / "docker").chmod(0o755)
    return bin_dir


def import_wolf(repo, tmp_path, bin_dir, **env):
    return subprocess.run(
        [str(repo / "couchdogs"), "import-wolf", str(tmp_path / "wolfdir")], capture_output=True,
        text=True, stdin=subprocess.DEVNULL, timeout=20,
        env={"PATH": f"{bin_dir}:{os.environ['PATH']}", **env},
    )


def test_import_wolf_refuses_while_app_runs(repo, tmp_path):
    (tmp_path / "wolfdir").mkdir()
    (repo / "stack/.env").write_text(f"DATA_DIR={tmp_path}/data\n")
    log = tmp_path / "docker.args"
    r = import_wolf(repo, tmp_path, fake_docker(tmp_path, "abc123", log))
    assert r.returncode != 0
    assert "app is running" in r.stderr
    assert "run" not in log.read_text().splitlines()


def test_import_wolf_needs_setup_first(repo, tmp_path):
    (tmp_path / "wolfdir").mkdir()
    r = import_wolf(repo, tmp_path, fake_docker(tmp_path, "", tmp_path / "log"))
    assert r.returncode != 0 and "run ./couchdogs setup first" in r.stderr


@pytest.mark.parametrize("env_lines,image", [
    ("", "ghcr.io/citizenjc/couchdogs-server:latest"),
    ("IMAGE_PREFIX=\nIMAGE_TAG=local\n", "couchdogs-server:local"),
    ("IMAGE_PREFIX=reg/\nIMAGE_TAG=\n", "reg/couchdogs-server:latest"),
])
def test_import_wolf_runs_dry_in_the_server_image(repo, tmp_path, env_lines, image):
    (tmp_path / "wolfdir").mkdir()
    (repo / "stack/.env").write_text(f"DATA_DIR={tmp_path}/data\n{env_lines}")
    log = tmp_path / "docker.args"
    r = import_wolf(repo, tmp_path, fake_docker(tmp_path, "", log))
    assert r.returncode == 0, r.stderr
    args = log.read_text().splitlines()
    assert args[args.index("run"):] == [
        "run", "--rm", "--memory", "256m", "-e", "DRY=1", "-e", f"WOLF_HOST_DIR={tmp_path}/wolfdir",
        "-v", f"{tmp_path}/wolfdir:/wolf:ro",
        "-v", f"{tmp_path}/data:/data:ro",
        "--entrypoint", "python3", image, "/usr/local/lib/couchdogs/wolf_profiles.py", "/wolf", "/data",
    ]
    log.unlink()
    r = import_wolf(repo, tmp_path, fake_docker(tmp_path, "", log), DRY="0")
    assert "DRY=0" in log.read_text() and f"{tmp_path}/data:/data\n" in log.read_text()


def test_image_tag_from_environment_is_written(repo, tmp_path):
    # install.sh passes IMAGE_TAG so a pinned release installs its own images.
    r = run(repo, make_sys(tmp_path / "sys"), DRY="0", ASSUME_YES="1", IMAGE_TAG="1.2.0")
    assert r.returncode == 0, r.stderr
    assert read_env(repo)["IMAGE_TAG"] == "1.2.0"


def test_env_file_image_tag_wins_over_environment(repo, tmp_path):
    (repo / "stack/.env").write_text("IMAGE_TAG=local\n")
    r = run(repo, make_sys(tmp_path / "sys"), stdin="\n\nrewrite\ny\nn\n", IMAGE_TAG="1.2.0")
    assert r.returncode == 0, r.stderr
    assert read_env(repo)["IMAGE_TAG"] == "local"


# --- Final review: quoted values, unsafe folder names, library owner ---------------

@pytest.mark.parametrize("quote", ['"', "'"])
def test_quoted_data_dir_survives_a_rerun(repo, tmp_path, quote):
    # Compose reads DATA_DIR="/srv/data" as /srv/data; setup must too, or a
    # rerun writes <cwd>/"/srv/data", a new empty server/ and every device re-pairs.
    data, lib = tmp_path / "mine", tmp_path / "lib"
    (repo / "stack/.env").write_text(f"DATA_DIR={quote}{data}{quote}\nLIBRARY_DIR={quote}{lib}{quote}\n")
    r = run(repo, make_sys(tmp_path / "sys"), stdin="rewrite\ny\nn\n", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    env = read_env(repo)
    assert env["DATA_DIR"] == str(data) and env["LIBRARY_DIR"] == str(lib)
    assert (data / "server").is_dir()


@pytest.mark.parametrize("value", ["/srv/$USER/data", "/srv/`id`/data", "/srv/da\"ta", "/srv/data # mine"])
def test_unsafe_folder_value_is_refused(repo, tmp_path, value):
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1", DATA_DIR=value)
    assert r.returncode != 0
    assert "DATA_DIR" in r.stderr and "cannot" in r.stderr
    assert not (repo / "stack/.env").exists()


def test_unsafe_kept_value_is_refused_and_env_kept(repo, tmp_path):
    (repo / "stack/.env").write_text("DATA_DIR=/srv/data # mine\n")
    r = run(repo, make_sys(tmp_path / "sys"), stdin="rewrite\ny\nn\n")
    assert r.returncode != 0 and "DATA_DIR" in r.stderr
    assert (repo / "stack/.env").read_text() == "DATA_DIR=/srv/data # mine\n"


def fake_root(tmp_path):
    """`id -u` says 0 and chown only records: setup run as root, without root."""
    bin_dir = tmp_path / "rootbin"
    bin_dir.mkdir()
    (bin_dir / "id").write_text('#!/bin/bash\n[[ "$1" == -u ]] && { echo 0; exit 0; }\nexec /usr/bin/id "$@"\n')
    (bin_dir / "chown").write_text(f'#!/bin/bash\nprintf "%s\\n" "$*" >> {tmp_path / "chown.log"}\n')
    for f in ("id", "chown"):
        (bin_dir / f).chmod(0o755)
    return bin_dir


def test_root_setup_gives_new_games_folder_to_the_app_user(repo, tmp_path):
    lib = tmp_path / "lib"
    (lib / "roms").mkdir(parents=True)
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1", LIBRARY_DIR=str(lib),
            PATH=f"{fake_root(tmp_path)}:{os.environ['PATH']}")
    assert r.returncode == 0, r.stderr
    # Steam writes its games there as uid 1000; the other folders are read-only for apps.
    assert (tmp_path / "chown.log").read_text().splitlines() == [f"1000:1000 {lib}/games"]


def test_root_setup_never_chowns_an_existing_games_folder(repo, tmp_path):
    lib = tmp_path / "lib"
    (lib / "games").mkdir(parents=True)
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1", LIBRARY_DIR=str(lib),
            PATH=f"{fake_root(tmp_path)}:{os.environ['PATH']}")
    assert r.returncode == 0, r.stderr
    assert not (tmp_path / "chown.log").exists()


def test_setup_not_root_chowns_nothing(repo, tmp_path):
    lib = tmp_path / "lib"
    bin_dir = fake_root(tmp_path)
    (bin_dir / "id").unlink()
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1", LIBRARY_DIR=str(lib),
            PATH=f"{bin_dir}:{os.environ['PATH']}")
    assert r.returncode == 0, r.stderr
    assert (lib / "games").is_dir()
    assert not (tmp_path / "chown.log").exists()


def test_store_token_runs_the_stdin_client_in_the_runner_container(repo, tmp_path):
    # ADR 0030: the token is typed, so it is read from stdin inside the runner
    # (600, one line) and never appears as an argument.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.args"
    (bin_dir / "docker").write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" > {log}\n')
    (bin_dir / "docker").chmod(0o755)
    r = subprocess.run(
        [str(repo / "couchdogs"), "store-token"], capture_output=True, text=True,
        input="ghp_example\n", env={"PATH": f"{bin_dir}:{os.environ['PATH']}"}, timeout=20,
    )
    assert r.returncode == 0, r.stderr
    assert log.read_text().splitlines() == [
        "compose", "-f", str(repo / "stack/compose.yml"), "exec", "-T", "runner",
        "python", "/app/storeindex.py", "token",
    ]
    assert "ghp_example" not in log.read_text()


def test_usage_names_store_token(repo):
    r = subprocess.run([str(repo / "couchdogs")], capture_output=True, text=True)
    assert "store-token" in r.stderr


# --- The TV's picture size (ADR 0034) ----------------------------------------

def four_k_tv(tmp_path, modes="3840x2160\n2560x1440\n1920x1080\n1280x720\n"):
    sysroot = make_sys(tmp_path / "sys")
    (sysroot / "class/drm/card1-HDMI-A-2/modes").write_text(modes)
    return sysroot


def encoder_docker(tmp_path, log, fps="61.3", image_there=True, run_ok=True):
    # A stub docker: `image inspect` answers by image_there, `run` prints the
    # selftest's last line, everything is logged.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "docker").write_text(
        "#!/bin/bash\n"
        f'printf "%s\\n" "$@" >> {log}\n'
        f'[[ "$1" == image ]] && exit {0 if image_there else 1}\n'
        f'[[ "$1" == pull ]] && exit 1\n'
        f'[[ "$1" == run ]] && {{ echo "encoded 300 frames"; echo "fps={fps}"; exit {0 if run_ok else 1}; }}\n'
        "exit 0\n"
    )
    (bin_dir / "docker").chmod(0o755)
    return f"{bin_dir}:{os.environ['PATH']}"


def test_a_4k_tv_whose_encoder_keeps_up_runs_at_4k(repo, tmp_path):
    log = tmp_path / "docker.args"
    r = run(repo, four_k_tv(tmp_path), ASSUME_YES="1", PATH=encoder_docker(tmp_path, log))
    assert r.returncode == 0, r.stderr
    assert read_env(repo)["TV_RESOLUTION"] == "3840x2160"
    assert "61 fps at 3840x2160" in r.stderr
    args = log.read_text().splitlines()
    run_args = args[args.index("run"):]
    assert run_args[:4] == ["run", "--rm", "--memory", "512m"]
    assert "--gpus" not in run_args
    assert run_args[run_args.index("--entrypoint"):] == [
        "--entrypoint", "couchdogs-server", "ghcr.io/citizenjc/couchdogs-server:latest",
        "selftest-encode", "hevc", "3840x2160", "60", "5", "/dev/dri/renderD129"]


def test_a_slow_encoder_puts_the_tv_at_1080p(repo, tmp_path):
    r = run(repo, four_k_tv(tmp_path), ASSUME_YES="1",
            PATH=encoder_docker(tmp_path, tmp_path / "log", fps="31.0"))
    assert r.returncode == 0, r.stderr
    assert read_env(repo)["TV_RESOLUTION"] == "1920x1080"
    assert "Settings > Picture size" in r.stderr


@pytest.mark.parametrize("stub", [dict(image_there=False), dict(run_ok=False), dict(fps="")])
def test_no_measure_puts_the_tv_at_1080p(repo, tmp_path, stub):
    # A missing image that cannot be pulled, a failed run, no fps line.
    r = run(repo, four_k_tv(tmp_path), ASSUME_YES="1",
            PATH=encoder_docker(tmp_path, tmp_path / "log", **stub))
    assert r.returncode == 0, r.stderr
    assert read_env(repo)["TV_RESOLUTION"] == "1920x1080"
    assert "could not measure the encoder" in r.stderr


def test_a_4k_tv_without_a_1080p_mode_keeps_its_mode(repo, tmp_path):
    log = tmp_path / "docker.args"
    r = run(repo, four_k_tv(tmp_path, modes="3840x2160\n"), ASSUME_YES="1", PATH=encoder_docker(tmp_path, log))
    assert r.returncode == 0, r.stderr
    assert read_env(repo)["TV_RESOLUTION"] == "3840x2160"
    assert not log.exists()


def test_a_kept_tv_resolution_is_never_measured(repo, tmp_path):
    log = tmp_path / "docker.args"
    (repo / "stack/.env").write_text("TV_RESOLUTION=2560x1440\n")
    r = run(repo, four_k_tv(tmp_path), stdin="\n\nrewrite\ny\nn\n", PATH=encoder_docker(tmp_path, log))
    assert r.returncode == 0, r.stderr
    assert read_env(repo)["TV_RESOLUTION"] == "2560x1440"
    assert not log.exists()


def test_a_dry_run_does_not_measure(repo, tmp_path):
    log = tmp_path / "docker.args"
    r = run(repo, four_k_tv(tmp_path), DRY="1", PATH=encoder_docker(tmp_path, log))
    assert r.returncode == 0, r.stderr
    assert "TV_RESOLUTION=3840x2160" in r.stdout and "not measuring" in r.stderr
    assert not log.exists()


def test_a_1080p_tv_is_never_measured(repo, tmp_path):
    log = tmp_path / "docker.args"
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1", PATH=encoder_docker(tmp_path, log))
    assert r.returncode == 0, r.stderr
    assert read_env(repo)["TV_RESOLUTION"] == "1920x1080"
    assert not log.exists()


def stub_ip(bin_dir: Path, output: str) -> str:
    # `ip route get` stands in for the host's routing table.
    bin_dir.mkdir()
    ip = bin_dir / "ip"
    ip.write_text("#!/bin/sh\nprintf '%s\\n' " + repr(output) + "\n")
    ip.chmod(0o755)
    return f"{bin_dir}:{os.environ['PATH']}"


def test_the_host_address_is_detected_every_run(repo, tmp_path):
    # Without it the screens could not show the household page's address or QR
    # (the runner sits on a Docker bridge). Detected, never kept: a new lease
    # is picked up by running setup again.
    path = stub_ip(tmp_path / "bin", "1.1.1.1 via 10.0.0.1 dev eth0 src 10.0.0.5 uid 0")
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1", PATH=path)
    assert r.returncode == 0, r.stderr
    assert read_env(repo)["HOST_ADDRESS"] == "10.0.0.5"
    path = stub_ip(tmp_path / "bin2", "1.1.1.1 via 10.0.0.1 dev eth0 src 10.0.0.9 uid 0")
    r = run(repo, make_sys(tmp_path / "sys2"), stdin="rewrite\ny\n", PATH=path)
    assert r.returncode == 0, r.stderr
    assert read_env(repo)["HOST_ADDRESS"] == "10.0.0.9"


def test_no_route_leaves_the_host_address_empty(repo, tmp_path):
    path = stub_ip(tmp_path / "bin", "RTNETLINK answers: Network is unreachable")
    r = run(repo, make_sys(tmp_path / "sys"), ASSUME_YES="1", PATH=path)
    assert r.returncode == 0, r.stderr
    assert read_env(repo)["HOST_ADDRESS"] == ""
