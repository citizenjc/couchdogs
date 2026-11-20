"""stack/images/screen/entry.sh (compose `screen-tv`) in DRY mode, on a fake /sys."""
import os
import subprocess
from pathlib import Path

import pytest

from conftest import STACK

ENTRY = STACK / "images/screen/entry.sh"
SHELL_ENTRY = STACK / "shell/screen-entry.sh"


@pytest.fixture
def sysfs(tmp_path: Path) -> Path:
    root = tmp_path / "sys"
    drm = root / "class/drm"
    for name, status in (("card0-Virtual-1", "connected"), ("card1-DP-1", "disconnected"),
                         ("card1-HDMI-A-2", "connected"), ("card1-Writeback-1", "unknown")):
        (drm / name).mkdir(parents=True)
        (drm / name / "status").write_text(status + "\n")
    hda = root / "devices/pci0000:00/0000:01:00.1"
    hda.mkdir(parents=True)
    (root / "class/sound/card1").mkdir(parents=True)
    (root / "class/sound/card1/device").symlink_to(hda)
    return root


def run(sysfs: Path, **env: str) -> subprocess.CompletedProcess:
    base = {"PATH": os.environ["PATH"], "DRY": "1", "SYSFS_ROOT": str(sysfs),
            "DRI_CARD": "/dev/dri/card1", "TV_RESOLUTION": "1920x1080", "SOUND_CARD": "1"}
    return subprocess.run(["bash", str(ENTRY)], env={**base, **env},
                          capture_output=True, text=True, timeout=10)


def test_gamescope_on_the_connected_output(sysfs):
    r = run(sysfs)
    assert r.returncode == 0, r.stderr
    assert "gamescope --backend drm -O HDMI-A-2 -e -W 1920 -H 1080 -w 1920 -h 1080 -r 60 -C 3000 -- " in r.stdout
    last = r.stdout.splitlines()[-1]
    assert last.startswith("exec ")
    for var in ("WLR_LIBINPUT_NO_DEVICES=1", "LIBSEAT_BACKEND=noop", "R600_DEBUG=nodcc",
                "XDG_RUNTIME_DIR=/run/couchdogs"):
        assert var in last, var


def test_apps_user_may_use_the_screen(sysfs):
    # Gamescope's Xwayland lets in only its own user (root). Apps run as
    # uid 1000 (runner spec.UID); without this ES-DE was refused and SDL fell
    # back to an offscreen window: sound and pad, nothing on the TV.
    import spec
    last = run(sysfs).stdout.splitlines()[-1]
    child = last.split(" -- ", 1)[1]
    assert f"xhost +si:localuser:#{spec.UID}" in child


def test_child_marks_the_window_manager_ready_first(sysfs):
    # Gamescope starts its child only after its window manager redirects
    # windows; clients wait for this mark, not the socket, or an early window
    # crashes Xwayland on its first flip. The mark goes before anything that
    # may block, and a screen start removes the last run's mark.
    out = run(sysfs).stdout.splitlines()
    child = out[-1].split(" -- ", 1)[1]
    assert child.split("; ")[1] == "touch /tmp/.X11-unix/couchdogs-wm-ready"


def test_the_input_daemon_runs_in_gamescopes_session(sysfs):
    # couchdogs-input needs Gamescope's DISPLAY (ADR 0028), so it is started in
    # the child, and its respawn loop is what keeps the session up as
    # `sleep infinity` used to. A daemon that cannot start doubles its wait up to
    # 60 s instead of logging two lines a second for ever (the review's M6).
    child = run(sysfs).stdout.splitlines()[-1].split(" -- ", 1)[1]
    assert "while true; do" in child
    assert "couchdogs-input || true;" in child
    assert 'if [ "$ran" -ge 5 ]; then wait=1; fi' in child
    assert "wait=$(( wait * 2 ))" in child
    assert 'if [ "$wait" -gt 60 ]; then wait=60; fi' in child
    assert 'sleep "$wait";' in child
    assert child.rstrip("'\"").endswith("done")


def test_sound_daemons_before_gamescope(sysfs):
    out = run(sysfs).stdout.splitlines()
    starts = [line for line in out if line.endswith(" &")]
    assert starts == ["pipewire &", "wireplumber &", "pipewire-pulse &"]
    assert out.index("pipewire &") < len(out) - 1


def test_runtime_dir_open_to_apps(sysfs):
    # Apps run as uid 1000 in other containers and connect to root's sockets.
    out = run(sysfs).stdout
    assert "chmod 1777 /run/couchdogs" in out
    assert "chmod 0777 /run/couchdogs/pulse/native /run/couchdogs/pipewire-0" in out


def test_default_sink_is_the_sound_cards_hdmi(sysfs):
    assert "default sink: alsa_output.pci-0000_01_00.1.*" in run(sysfs).stdout
    out = run(sysfs, SCREEN_AUDIO_SINK="alsa_output.usb-dac.analog-stereo").stdout
    assert "default sink: alsa_output.usb-dac.analog-stereo" in out


def test_connector_override_and_fps(sysfs):
    r = run(sysfs, TV_KMS_CONNECTOR_NAME="DP-1", TV_FPS="50", TV_RESOLUTION="3840x2160")
    assert "gamescope --backend drm -O DP-1 -e -W 3840 -H 2160 -w 3840 -h 2160 -r 50" in r.stdout


def test_no_connected_output_lets_gamescope_pick(sysfs):
    (sysfs / "class/drm/card1-HDMI-A-2/status").write_text("disconnected\n")
    r = run(sysfs)
    assert r.returncode == 0, r.stderr
    assert "gamescope --backend drm -e -W 1920" in r.stdout
    assert "no connected output on card1" in r.stderr


def test_bad_resolution_fails(sysfs):
    r = run(sysfs, TV_RESOLUTION="big")
    assert r.returncode != 0
    assert "TV_RESOLUTION" in r.stderr


def test_shell_entry_syntax():
    subprocess.run(["bash", "-n", str(SHELL_ENTRY)], check=True, timeout=10)
    text = SHELL_ENTRY.read_text()
    assert "python3 /couchdogs/shell/server.py" in text and "/tmp/.X11-unix/X0" in text
    # The kiosk exits 2 when the page crashes: started again, not left dead.
    assert "couchdogs-kiosk http://127.0.0.1:8970/ ||" in text
    assert "unset WAYLAND_DISPLAY" in text and "DISPLAY=:0" in text


def test_pulse_dir_open_to_apps(sysfs):
    # pipewire-pulse creates $XDG_RUNTIME_DIR/pulse with mkdir(0700) as root
    # (module-protocol-pulse/utils.c); apps as uid 1000 cannot reach the
    # socket inside until the dir can be entered.
    out = run(sysfs).stdout
    assert "chmod 0755 /run/couchdogs/pulse" in out


def test_daemons_start_with_open_umask(sysfs):
    # A respawned daemon makes fresh sockets; umask 000 keeps them open.
    out = run(sysfs).stdout.splitlines()
    assert "umask 000" in out
    assert out.index("umask 000") < out.index("pipewire &")


def test_permissions_reapplied_after_respawns(sysfs):
    # Fixed once, a daemon restart would lock the apps out until the
    # container restarts; the watcher keeps dir and sockets open.
    lines = [l for l in run(sysfs).stdout.splitlines() if l.startswith("every 2 s: ")]
    assert lines == ["every 2 s: chmod 0755 /run/couchdogs/pulse; "
                     "chmod 0777 /run/couchdogs/pulse/native /run/couchdogs/pipewire-0"]


def test_headless_mode_command(sysfs):
    # A device screen (M6a): no DRM output, no sound card, one null sink as
    # the default. Gamescope's headless backend needs the render node only.
    r = run(sysfs, SCREEN_BACKEND="headless", SCREEN_RESOLUTION="1280x720", SCREEN_FPS="60")
    assert r.returncode == 0, r.stderr
    assert "gamescope --backend headless -W 1280 -H 720 -r 60 -e -C 3000" in r.stdout
    assert " --backend drm" not in r.stdout
    assert "pactl load-module module-null-sink sink_name=couchdogs" in r.stdout
    assert "default sink: couchdogs" in r.stdout


def test_headless_needs_no_card_or_sound(tmp_path):
    # No /sys entry at all: a headless screen must not probe DRM or ALSA.
    r = run(tmp_path / "empty", SCREEN_BACKEND="headless",
            SCREEN_RESOLUTION="1280x720", SCREEN_FPS="60")
    assert r.returncode == 0, r.stderr
    assert "connected output" not in r.stderr


# --- Settings > Picture size (ADR 0034) ---------------------------------------

def _tv_modes(sysfs: Path, *modes: str) -> None:
    (sysfs / "class/drm/card1-HDMI-A-2/modes").write_text("".join(m + "\n" for m in modes))


def test_the_screen_reports_its_size_and_the_tv_s_modes(sysfs, tmp_path):
    # A size repeated once per refresh rate is listed once, best first.
    _tv_modes(sysfs, "3840x2160", "3840x2160", "2560x1440", "1920x1080", "1920x1080")
    r = run(sysfs, SCREEN_RUN_DIR=str(tmp_path / "run"))
    assert r.returncode == 0, r.stderr
    assert "tv-size: 1920x1080" in r.stdout
    assert "tv-modes: 3840x2160 2560x1440 1920x1080 " in r.stdout


def test_a_picked_size_wins_over_tv_resolution(sysfs, tmp_path):
    _tv_modes(sysfs, "3840x2160", "1920x1080")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "picture-size").write_text("3840x2160\n")
    r = run(sysfs, SCREEN_RUN_DIR=str(run_dir))
    assert r.returncode == 0, r.stderr
    assert "-W 3840 -H 2160 -w 3840 -h 2160" in r.stdout
    assert "tv-size: 3840x2160" in r.stdout


@pytest.mark.parametrize("picked, why", [("2560x1440", "does not offer"), ("huge", "not like")])
def test_a_picked_size_the_tv_cannot_show_is_ignored(sysfs, tmp_path, picked, why):
    # Another TV on the same output, or a hand-edited file: the screen still
    # comes up, at TV_RESOLUTION.
    _tv_modes(sysfs, "3840x2160", "1920x1080")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "picture-size").write_text(picked + "\n")
    r = run(sysfs, SCREEN_RUN_DIR=str(run_dir))
    assert r.returncode == 0, r.stderr
    assert "-W 1920 -H 1080" in r.stdout
    assert why in r.stderr


def test_a_device_screen_ignores_the_tv_s_picture_size(sysfs, tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "picture-size").write_text("3840x2160\n")
    r = run(sysfs, SCREEN_RUN_DIR=str(run_dir), SCREEN_BACKEND="headless",
            SCREEN_RESOLUTION="1280x720")
    assert r.returncode == 0, r.stderr
    assert "-W 1280 -H 720" in r.stdout
    assert "tv-size" not in r.stdout
