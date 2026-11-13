import json
from pathlib import Path

import tomlkit

from conftest import STACK
from render import MOONLIGHT_PROFILE_ID, PROFILE_ID, apply_entry, build_shell_entry, main
from test_render import ENV, FIXTURE, setup_main_env


def shell_entry(**env):
    return build_shell_entry({**ENV, **env})


def profile_titles(text, profile_id):
    doc = tomlkit.parse(text)
    return [a["title"] for p in doc["profiles"] if p["id"] == profile_id for a in p["apps"]]


def shell_app(text):
    doc = tomlkit.parse(text)
    profile = next(p for p in doc["profiles"] if p["id"] == MOONLIGHT_PROFILE_ID)
    return next(a for a in profile["apps"] if a["title"] == "Couchdogs")


def test_shell_goes_next_to_wolf_ui():
    out = apply_entry(FIXTURE, shell_entry(), MOONLIGHT_PROFILE_ID)
    assert profile_titles(out, MOONLIGHT_PROFILE_ID) == ["Wolf UI", "Couchdogs"]
    assert profile_titles(out, PROFILE_ID) == profile_titles(FIXTURE, PROFILE_ID)
    assert apply_entry(out, shell_entry(), MOONLIGHT_PROFILE_ID) == out


def test_shell_runner():
    runner = shell_app(apply_entry(FIXTURE, shell_entry(), MOONLIGHT_PROFILE_ID))["runner"]
    assert runner["image"].startswith("ghcr.io/games-on-whales/firefox@sha256:")
    assert "RUN_GAMESCOPE=1" in runner["env"]
    assert "WOLF_SOCKET_PATH=/var/run/wolf/wolf.sock" in runner["env"]
    mounts = list(runner["mounts"])
    # Wolf swaps any mount ending in wolf.sock for its real API socket.
    assert "/var/run/wolf/wolf.sock:/var/run/wolf/wolf.sock" in mounts
    assert "/opt/couchdogs/stack/shell:/couchdogs/shell:ro" in mounts
    assert "/opt/couchdogs/stack/overlays/shell/startup-app.sh:/opt/gow/startup-app.sh:ro" in mounts
    assert "/opt/couchdogs/stack/overlays/shell/policies.json:/etc/firefox/policies/policies.json:ro" in mounts
    # Wolf's socket is root-only: the backend starts as root from cont-init,
    # before the image drops to its normal user for the launch script.
    assert "/opt/couchdogs/stack/overlays/shell/cont-init.sh:/etc/cont-init.d/60-couchdogs-shell.sh:ro" in mounts


def test_shell_memory_limit():
    def host(entry):
        out = apply_entry(FIXTURE, entry, MOONLIGHT_PROFILE_ID)
        return json.loads(shell_app(out)["runner"]["base_create_json"])["HostConfig"]
    assert host(shell_entry())["Memory"] == 2 * 1024 ** 3
    h = host(shell_entry(SHELL_MEM_LIMIT="1500m"))
    assert h["Memory"] == h["MemorySwap"] == 1500 * 1024 ** 2


def test_main_writes_both_entries(tmp_path: Path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text(FIXTURE)
    setup_main_env(monkeypatch, tmp_path, cfg)
    assert main([]) == 0
    text = cfg.read_text()
    assert "Couchdogs" in profile_titles(text, MOONLIGHT_PROFILE_ID)
    assert "/srv/roms/ngc:/ROMs/gc:ro" in text


def test_overlay_files_exist():
    for path in ("overlays/shell/startup-app.sh", "overlays/shell/policies.json", "overlays/shell/cont-init.sh",
                 "shell/server.py", "shell/web/index.html"):
        assert (STACK / path).is_file(), path
    json.loads((STACK / "overlays/shell/policies.json").read_text())


def test_shell_launch_script_forces_x11_under_gamescope():
    # Wolf hands the app its own Wayland socket; a Wayland Firefox would draw
    # there directly instead of inside Gamescope.
    text = (STACK / "overlays/shell/startup-app.sh").read_text()
    assert "env -u WAYLAND_DISPLAY MOZ_ENABLE_WAYLAND=0" in text
    assert "--kiosk" in text


def test_backend_started_before_firefox():
    init = (STACK / "overlays/shell/cont-init.sh").read_text()
    assert "python3 /couchdogs/shell/server.py" in init
    launch = (STACK / "overlays/shell/startup-app.sh").read_text()
    assert "server.py" not in launch
    assert "/dev/tcp/127.0.0.1/8970" in launch  # waits for the backend


def test_launch_clears_stale_firefox_lock():
    # HOME is Wolf's kept state folder and each container has a new hostname:
    # a lock left by a crash would show a dialog a controller cannot close.
    launch = (STACK / "overlays/shell/startup-app.sh").read_text()
    assert ".parentlock" in launch and "/lock" in launch
