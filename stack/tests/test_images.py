"""Static checks on our own images (stack/images/, no Docker needed)."""
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from conftest import STACK

IMAGES = STACK / "images"
DOCKERFILES = sorted(IMAGES.glob("*/Dockerfile"))
ENTRY = IMAGES / "base/entrypoint.sh"
DEVICES_HOOK = IMAGES / "base/20-couchdogs-devices.sh"
COMPOSE = yaml.safe_load((STACK / "compose.build.yml").read_text())
DIGEST_RE = re.compile(r"@sha256:[0-9a-f]{64}$")


def from_lines(dockerfile: Path) -> list[str]:
    return [line.split()[1] for line in dockerfile.read_text().splitlines()
            if line.strip().upper().startswith("FROM ")]


def is_comment(line: str) -> bool:
    return line.lstrip().startswith("#")


def test_images_exist():
    assert {p.parent.name for p in DOCKERFILES} >= {
        "base", "screen", "es-de", "plex", "viewer", "vacuumtube", "jellyfin", "steam"}


def test_every_image_is_built_on_our_base():
    for dockerfile in DOCKERFILES:
        froms = from_lines(dockerfile)
        assert froms, dockerfile
        if dockerfile.parent.name == "base":
            assert all(DIGEST_RE.search(f) for f in froms), froms
        else:
            assert froms == ["couchdogs-base:local"], (dockerfile, froms)


def test_no_upstream_runtime_images_and_no_kodi():
    # Wildlife (Games on Whales) is credited reference, never a runtime image.
    # Credits live in comments (and in Markdown credit lines naming the licence).
    files = [p for d in (IMAGES, STACK / "recipes") for p in d.rglob("*") if p.is_file()]
    assert files
    for path in files:
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if not re.search(r"games-on-whales|kodi", line, re.I):
                continue
            if path.suffix == ".md":
                assert "kodi" not in line.lower() and "MIT" in line, f"{path}:{n}: {line}"
            else:
                assert is_comment(line) and "kodi" not in line.lower(), f"{path}:{n}: {line}"


def test_every_local_recipe_image_has_a_dockerfile():
    for recipe in sorted((STACK / "recipes").glob("*.yaml")):
        image = yaml.safe_load(recipe.read_text())["image"]
        m = re.fullmatch(r"couchdogs-([a-z0-9-]+):local", image)
        if m:
            assert (IMAGES / m.group(1) / "Dockerfile").is_file(), image


def test_every_download_is_checked():
    # A download line (curl/wget) must be followed by `sha256sum -c` with a
    # real hash before the next download or the end of the file.
    files = DOCKERFILES + sorted(IMAGES.glob("*/*.sh"))
    downloads = 0
    for path in files:
        lines = [line for line in path.read_text().splitlines() if not is_comment(line)]
        for i, line in enumerate(lines):
            if not re.search(r"\b(curl|wget)\b", line):
                continue
            downloads += 1
            nxt = next((later for later in lines[i + 1:]
                        if re.search(r"\b(curl|wget)\b|sha256sum -c", later)), "")
            assert "sha256sum -c" in nxt, f"{path}: {line.strip()}"
            assert re.search(r"\b[0-9a-f]{64}\b", nxt), f"{path}: no hash in {nxt.strip()}"
    assert downloads >= 6  # ES-DE, Dolphin, PCSX2, Cemu, VacuumTube, Steam


def test_build_services_in_compose():
    for name in ("base", "screen", "es-de", "plex", "viewer"):
        svc = COMPOSE["services"][f"{name}-image"]
        assert svc["build"]["context"] == f"./images/{name}", name
        assert svc["image"] == f"couchdogs-{name}:local", name
        assert svc["restart"] == "no", name
        assert svc["profiles"] == ["build"], name
        assert svc["mem_limit"] == svc["memswap_limit"] == "64m", name
        if name != "base":
            # Compose builds the base first and hands it over by name, so the
            # FROM works with any builder (a docker-container builder cannot
            # see local images).
            assert svc["build"]["additional_contexts"] == {"couchdogs-base:local": "service:base-image"}


def run_entry(tmp_path: Path, *cmd: str, **env: str) -> str:
    out = subprocess.run(
        ["bash", str(ENTRY), *cmd],
        env={"PATH": os.environ["PATH"], "DRY": "1",
             "COUCHDOGS_CONT_INIT": str(tmp_path / "cont-init.d"), **env},
        capture_output=True, text=True, check=True, timeout=10,
    )
    return out.stdout


@pytest.fixture
def hooks(tmp_path: Path) -> Path:
    d = tmp_path / "cont-init.d"
    d.mkdir()
    for name in ("50-couchdogs.sh", "20-couchdogs-devices.sh", "40-couchdogs-udev.sh", "notes.txt"):
        (d / name).write_text("echo should not run in DRY\n")
    return d


def test_entry_sources_hooks_in_order_then_drops(tmp_path: Path, hooks: Path):
    out = run_entry(tmp_path, "/usr/local/bin/couchdogs-start", "--flag").splitlines()
    assert out == [
        f"source {hooks}/20-couchdogs-devices.sh",
        f"source {hooks}/40-couchdogs-udev.sh",
        f"source {hooks}/50-couchdogs.sh",
        "exec setpriv --reuid=1000 --regid=1000 --init-groups -- /usr/local/bin/couchdogs-start --flag",
    ]


def test_entry_root_mode_keeps_root(tmp_path: Path, hooks: Path):
    # The screen is DRM master: hooks still run, no drop.
    out = run_entry(tmp_path, "gamescope", COUCHDOGS_RUN_AS="root").splitlines()
    assert out[-1] == "exec gamescope"
    assert len(out) == 4


def test_entry_without_hooks(tmp_path: Path):
    out = run_entry(tmp_path, "true").splitlines()
    assert out == ["exec setpriv --reuid=1000 --regid=1000 --init-groups -- true"]


def test_entry_really_sources_hooks(tmp_path: Path, hooks: Path):
    # Not DRY, and not root here: like Wildlife's entrypoint, a container
    # started as a non-root user skips the hooks and runs the command as is.
    out = subprocess.run(
        ["bash", str(ENTRY), "echo", "ran"],
        env={"PATH": os.environ["PATH"], "COUCHDOGS_CONT_INIT": str(hooks)},
        capture_output=True, text=True, check=True, timeout=10,
    )
    if os.getuid() != 0:
        assert out.stdout == "ran\n"


def stub(bindir: Path, name: str, body: str = "") -> None:
    f = bindir / name
    f.write_text(f'#!/bin/bash\necho "{name} $*" >> "$CALLS"\n{body}\n')
    f.chmod(0o755)


def test_devices_hook_adds_retro_to_device_groups(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    gid = os.getgid()
    # getent knows no group for our gid, so the hook names one.
    stub(bindir, "getent", "exit 2")
    stub(bindir, "groupadd")
    stub(bindir, "usermod")
    devs = tmp_path / "dev"
    devs.mkdir()
    for name in ("renderD128", "card1", "controlC1"):
        (devs / name).touch()
    env = {
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "CALLS": str(calls),
        "COUCHDOGS_DEVICES": f"{devs}/renderD* {devs}/card* {devs}/controlC* {devs}/missing*",
    }
    out = subprocess.run(["bash", "-c", f"source '{DEVICES_HOOK}'; echo after"],
                         env=env, capture_output=True, text=True, check=True, timeout=10)
    assert out.stdout.endswith("after\n")
    log = calls.read_text().splitlines()
    if gid == 0:
        assert not any(line.startswith(("groupadd", "usermod")) for line in log)
        return
    assert log.count(f"groupadd -g {gid} couchdogs-gid-{gid}") == 1
    assert log[-1] == f"usermod -aG couchdogs-gid-{gid} retro"


def test_devices_hook_failure_does_not_stop_the_app(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub(bindir, "getent", "exit 2")
    stub(bindir, "groupadd", "exit 9")
    stub(bindir, "usermod")
    (tmp_path / "renderD128").touch()
    env = {
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "CALLS": str(tmp_path / "calls"),
        "COUCHDOGS_DEVICES": str(tmp_path / "renderD128"),
    }
    out = subprocess.run(["bash", "-c", f"set -euo pipefail; source '{DEVICES_HOOK}'; echo after"],
                         env=env, capture_output=True, text=True, check=True, timeout=10)
    assert out.stdout.endswith("after\n")
    if os.getgid() != 0:
        assert "couchdogs:" in out.stderr


def test_entry_gives_a_root_owned_home_to_retro(tmp_path: Path):
    # Final review I1: Docker creates a missing bind-mount source (a new
    # profile folder) as root:root, and the app (uid 1000) then cannot write
    # its HOME. /usr stands in for such a folder: root-owned on any machine.
    out = run_entry(tmp_path, "true", COUCHDOGS_HOME="/usr").splitlines()
    assert out == ["chown 1000:1000 /usr",
                   "exec setpriv --reuid=1000 --regid=1000 --init-groups -- true"]


def test_entry_leaves_a_user_owned_home_alone(tmp_path: Path):
    home = tmp_path / "home"
    home.mkdir()
    if os.getuid() == 0:
        os.chown(home, 1000, 1000)
    out = run_entry(tmp_path, "true", COUCHDOGS_HOME=str(home)).splitlines()
    assert out == ["exec setpriv --reuid=1000 --regid=1000 --init-groups -- true"]
    # No home at all (an app without a profile folder): nothing to do.
    out = run_entry(tmp_path, "true", COUCHDOGS_HOME=str(tmp_path / "missing")).splitlines()
    assert out == ["exec setpriv --reuid=1000 --regid=1000 --init-groups -- true"]


def test_entry_root_mode_never_chowns(tmp_path: Path):
    out = run_entry(tmp_path, "gamescope", COUCHDOGS_RUN_AS="root", COUCHDOGS_HOME="/usr").splitlines()
    assert out == ["exec gamescope"]


def test_screen_image_has_what_the_runner_execs_in_it():
    # The runner decides a device screen is ready by running `pw-cli ls Node`
    # inside it (screens.py NODE); Fedora ships pw-cli in pipewire-utils, not
    # in pipewire. Without it every /screens waits 30 s and answers 503.
    import screens
    assert screens.NODE[0] == "pw-cli"
    text = (IMAGES / "screen" / "Dockerfile").read_text()
    assert "pipewire-utils" in text.split()


def test_screen_image_installs_the_overlay():
    # The runner execs `couchdogs-overlay` in the screen container (ADR 0019).
    text = (IMAGES / "screen" / "Dockerfile").read_text()
    assert "gtk3" in text.split() and "python3-gobject" in text.split()
    assert "overlay.py /usr/local/bin/couchdogs-overlay" in text
    assert (IMAGES / "screen" / "overlay.py").is_file()


def test_steam_runs_in_a_nested_gamescope_pinned_like_the_screen():
    # Big Picture tags its windows 769 (the shell's appid) and sets Gamescope's
    # focus atoms itself; in its own Gamescope that stays inside (ADR 0021).
    pin = re.compile(r"gamescope-\d[\w.]*")
    steam = (IMAGES / "steam" / "Dockerfile").read_text()
    screen = (IMAGES / "screen" / "Dockerfile").read_text()
    assert pin.findall(steam) and set(pin.findall(steam)) == set(pin.findall(screen))
    assert "setcap -r /usr/bin/gamescope" in steam
    start = (IMAGES / "steam" / "start.sh").read_text()
    assert "XDG_RUNTIME_DIR=$runtime" in start
    # A stop asks Steam to shut down first (an update is not cut off).
    assert "trap shut_down TERM" in start and "./steam.sh -shutdown" in start


def test_files_baked_in():
    # Nothing is bound from the repo at run time (COUCHDOGS_DIR is gone): each
    # file is copied into the image that runs it.
    base = (IMAGES / "base" / "Dockerfile").read_text()
    assert re.search(r"COPY .*40-couchdogs-udev\.sh /etc/cont-init\.d/40-couchdogs-udev\.sh", base)
    screen = (IMAGES / "screen" / "Dockerfile").read_text()
    assert re.search(r"COPY .*entry\.sh /usr/local/bin/couchdogs-screen", screen)
    es = (IMAGES / "es-de" / "Dockerfile").read_text()
    assert "COPY --chmod=644 overlay/50-couchdogs.sh /etc/cont-init.d/50-couchdogs.sh" in es
    assert "overlay/dolphin-emu/ /couchdogs/overlay/dolphin-emu/" in es
    runner = (STACK / "runner" / "Dockerfile").read_text()
    for folder in ("recipes", "images", "web", "shell"):
        assert re.search(rf"^COPY {folder} /couchdogs/{folder}$", runner, re.M), folder
    kiosk = (STACK / "shell/kiosk/Dockerfile").read_text()
    for src in ("server.py", "screen-entry.sh", "web/"):
        assert re.search(rf"^COPY (--chmod=\d+ )?{re.escape(src)} /couchdogs/shell/", kiosk, re.M), src
    assert "COPY --from=hooks --chmod=644 40-couchdogs-udev.sh /etc/cont-init.d/" in kiosk


def test_screen_image_drops_the_udev_hook():
    # The screen binds the host's /run/udev read-only; the base's hook would
    # try to chmod it. The viewer has no such bind (apps get a tmpfs).
    text = (IMAGES / "screen" / "Dockerfile").read_text()
    assert "RUN rm /etc/cont-init.d/40-couchdogs-udev.sh" in text
