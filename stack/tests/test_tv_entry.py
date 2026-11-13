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


def test_hands_over_to_supervisor(tmp_path: Path):
    # Session handling (quit, stream, restart) lives in supervisor.py, tested there.
    fake = tmp_path / "supervisor"
    fake.write_text('#!/bin/bash\necho "supervisor started"\n')
    fake.chmod(0o755)
    (tmp_path / "input").mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "SUPERVISOR": str(fake),
        "SYS_INPUT": str(tmp_path / "input"),
        "DEV_INPUT": str(tmp_path / "dev-input"),
    }
    assert "supervisor started" in run(env, tmp_path)
