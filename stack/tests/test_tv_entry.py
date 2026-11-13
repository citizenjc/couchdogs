import os
import subprocess
from pathlib import Path

from conftest import STACK

ENTRY = STACK / "tv/entry.sh"


def run(env: dict, tmp_path: Path) -> str:
    # Output to a file, not a pipe: the input-sync loop holds stdout until the
    # entry's process is reaped, which a pipe reader would wait on forever.
    out = tmp_path / "out"
    with out.open("w") as f:
        subprocess.run(["bash", str(ENTRY)], env=env, check=True, timeout=10, stdout=f, stderr=f)
    return out.read_text()


def test_quit_then_stream(tmp_path: Path):
    log = tmp_path / "calls"
    fake = tmp_path / "moonlight"
    fake.write_text(f'#!/bin/bash\necho "$*" >> {log}\n')
    fake.chmod(0o755)
    (tmp_path / "input").mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "MOONLIGHT": str(fake),
        "SLEEP": "0", "WOLF_WAIT": "0",
        "SYS_INPUT": str(tmp_path / "input"),
        "DEV_INPUT": str(tmp_path / "dev-input"),
    }
    run(env, tmp_path)
    assert log.read_text().splitlines() == [
        "quit 127.0.0.1",
        "stream 127.0.0.1 Wolf UI --resolution 1920x1080 --fps 60 --performance-overlay",
    ]


def test_quit_failure_tolerated(tmp_path: Path):
    log = tmp_path / "calls"
    fake = tmp_path / "moonlight"
    fake.write_text(f'#!/bin/bash\necho "$*" >> {log}\n[ "$1" = quit ] && exit 3\nexit 0\n')
    fake.chmod(0o755)
    (tmp_path / "input").mkdir()
    env = {
        "PATH": os.environ["PATH"], "MOONLIGHT": str(fake), "SLEEP": "0", "WOLF_WAIT": "0",
        "SYS_INPUT": str(tmp_path / "input"), "DEV_INPUT": str(tmp_path / "dev-input"),
        "TV_APP": "EmulationStation", "TV_RESOLUTION": "3840x2160", "TV_FPS": "30",
    }
    assert "quit: no session" in run(env, tmp_path)
    assert log.read_text().splitlines()[-1] == (
        "stream 127.0.0.1 EmulationStation --resolution 3840x2160 --fps 30 --performance-overlay"
    )
