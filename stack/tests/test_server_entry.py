"""stack/server/entry.sh: Wolf's identity imported once, then the server runs.

The container must start for a new user who never ran Wolf (no config to
import), must not die when Wolf's config cannot be read (pairing by PIN still
works), and must hand `selftest-encode` and friends straight to the binary.
"""

import os
import subprocess
from pathlib import Path

from conftest import STACK

ENTRY = STACK / "server/entry.sh"
DOCKERFILE = (STACK / "server/Dockerfile").read_text()


def _stub(bin_dir: Path, name: str, body: str) -> None:
    path = bin_dir / name
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(0o755)


def run(tmp_path: Path, *args: str, wolf_cfg: Path | None = None, import_exit: int = 0) -> tuple[
        subprocess.CompletedProcess, list[str]]:
    """Run entry.sh with logging stubs for the binary and the import."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    _stub(bin_dir, "couchdogs-server", f'echo "server $*" >> {log}\n')
    _stub(bin_dir, "python3",
          f'echo "import WOLF_CFG_DIR=$WOLF_CFG_DIR STATE_DIR=$STATE_DIR $*" >> {log}\n'
          f'exit {import_exit}\n')
    (tmp_path / "state").mkdir(exist_ok=True)
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STATE_DIR": str(tmp_path / "state"),
        "WOLF_CFG_DIR": str(wolf_cfg or tmp_path / "no-wolf"),
        "IMPORT_PY": str(tmp_path / "import_wolf.py"),
    }
    result = subprocess.run(["bash", str(ENTRY), *args], env=env,
                            capture_output=True, text=True, timeout=10)
    calls = log.read_text().splitlines() if log.exists() else []
    return result, calls


def test_starts_the_server_when_there_is_no_wolf(tmp_path):
    result, calls = run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert calls == ["server serve"]


def test_imports_wolf_before_the_server(tmp_path):
    cfg = tmp_path / "wolf"
    cfg.mkdir()
    (cfg / "config.toml").write_text("")
    result, calls = run(tmp_path, wolf_cfg=cfg)
    assert result.returncode == 0, result.stderr
    assert [c.split()[0] for c in calls] == ["import", "server"]
    # The import is told where Wolf's folder and our state dir are.
    assert f"WOLF_CFG_DIR={cfg}" in calls[0]
    assert f"STATE_DIR={tmp_path / 'state'}" in calls[0]
    assert calls[0].endswith(str(tmp_path / "import_wolf.py"))


def test_a_failed_import_still_starts_the_server(tmp_path):
    cfg = tmp_path / "wolf"
    cfg.mkdir()
    (cfg / "config.toml").write_text("")
    result, calls = run(tmp_path, wolf_cfg=cfg, import_exit=1)
    assert result.returncode == 0, result.stderr
    assert calls[-1] == "server serve"
    assert "Wolf import failed" in result.stderr


def test_arguments_go_straight_to_the_binary(tmp_path):
    # selftest-encode is the one command a machine with a GPU can check: no
    # import, no `serve`.
    cfg = tmp_path / "wolf"
    cfg.mkdir()
    (cfg / "config.toml").write_text("")
    result, calls = run(tmp_path, "selftest-encode", "hevc", "1920x1080", "60", "10", wolf_cfg=cfg)
    assert result.returncode == 0, result.stderr
    assert calls == ["server selftest-encode hevc 1920x1080 60 10"]


def test_image_runs_the_entry_script():
    copies = [l for l in DOCKERFILE.splitlines() if l.startswith("COPY entry.sh")]
    assert copies == ["COPY entry.sh /usr/local/bin/couchdogs-server-entry"]
    assert 'COPY import_wolf.py /usr/local/lib/couchdogs/import_wolf.py' in DOCKERFILE
    assert 'ENTRYPOINT ["/usr/local/bin/couchdogs-server-entry"]' in DOCKERFILE


def test_missing_state_dir_exits(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir, "couchdogs-server", "exit 0\n")
    missing = tmp_path / "nope"
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "STATE_DIR": str(missing)}
    r = subprocess.run(["bash", str(ENTRY)], env=env, capture_output=True, text=True, timeout=20)
    assert r.returncode == 1
    assert f"couchdogs-server: {missing} is missing; run ./couchdogs setup" in r.stderr


def test_state_dir_made_private(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir, "couchdogs-server", "exit 0\n")
    state = tmp_path / "state"
    state.mkdir()
    state.chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "STATE_DIR": str(state),
           "WOLF_CFG_DIR": str(tmp_path / "no-wolf")}
    r = subprocess.run(["bash", str(ENTRY)], env=env, capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stderr
    assert (state.stat().st_mode & 0o777) == 0o700
