"""keep-big-picture (stack/images/steam/): brings Steam back to Big Picture.

A fake xprop answers with the windows a test picks; a fake steam.sh records
the URL it was asked to open.
"""
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEEPER = ROOT / "images" / "steam" / "keep-big-picture"

XPROP = """#!/bin/bash
if [[ $1 == -root ]]; then
    echo "GAMESCOPE_FOCUSABLE_WINDOWS(CARDINAL) = 4194306, 769, 100, 4194310, 769, 100"
    exit 0
fi
case $2 in
    4194306) echo "WM_NAME(STRING) = \\"$(cat "$NAMES_DIR/first")\\"" ;;
    4194310) echo "WM_NAME(UTF8_STRING) = \\"$(cat "$NAMES_DIR/second")\\"" ;;
esac
"""


def run(tmp_path: Path, first: str, second: str, seconds: float) -> list[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "xprop").write_text(XPROP)
    (bin_dir / "xprop").chmod(0o755)
    names = tmp_path / "names"
    names.mkdir()
    (names / "first").write_text(first)
    (names / "second").write_text(second)
    steam_dir = tmp_path / "home" / ".local" / "share" / "Steam"
    steam_dir.mkdir(parents=True)
    calls = tmp_path / "calls"
    (steam_dir / "steam.sh").write_text(f'#!/bin/bash\necho "$1" >> {calls}\n')
    (steam_dir / "steam.sh").chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", HOME=str(tmp_path / "home"),
               NAMES_DIR=str(names), KEEP_BP_INTERVAL="0.1")
    try:
        subprocess.run(["bash", str(KEEPER), ":1"], env=env, timeout=seconds,
                       capture_output=True, check=False)
    except subprocess.TimeoutExpired:
        pass
    return calls.read_text().split() if calls.exists() else []


def test_desktop_window_reopens_big_picture(tmp_path):
    calls = run(tmp_path, "Steam", "Valve Hardware Survey", 1.0)
    assert calls and set(calls) == {"steam://open/bigpicture"}


def test_big_picture_is_left_alone(tmp_path):
    assert run(tmp_path, "Steam Big Picture Mode", "Steam", 1.0) == []


def test_a_game_window_is_left_alone(tmp_path):
    assert run(tmp_path, "FIFA", "Steam Big Picture Mode", 1.0) == []


def test_one_look_is_not_enough(tmp_path):
    # Two looks in a row are needed; at 0.1 s a run of 0.15 s sees one.
    assert run(tmp_path, "Steam", "x", 0.15) == []
