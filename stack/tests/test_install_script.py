import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "install.sh"


def run(folder, dry="0", **extra):
    env = {
        "PATH": os.environ["PATH"],
        "COUCHDOGS_SOURCE": str(REPO),
        "COUCHDOGS_SETUP": "touch setup-ran",
        "DRY": dry,
        **extra,
    }
    return subprocess.run(
        ["bash", str(SCRIPT), str(folder)], env=env, capture_output=True, text=True, timeout=60
    )


def test_installs_files_and_runs_setup(tmp_path):
    out = tmp_path / "install"
    r = run(out)
    assert r.returncode == 0, r.stderr
    assert (out / "compose.yml").is_file()
    assert (out / ".env.example").is_file()
    assert os.access(out / "couchdogs", os.X_OK)
    assert (out / "setup-ran").exists()


def test_second_run_refuses_and_names_compose(tmp_path):
    out = tmp_path / "install"
    assert run(out).returncode == 0
    r = run(out)
    assert r.returncode != 0
    assert "compose.yml" in r.stderr + r.stdout


def test_dry_run_writes_nothing(tmp_path):
    out = tmp_path / "install"
    r = run(out, dry="1")
    assert r.returncode == 0, r.stderr
    assert not out.exists() or not any(out.iterdir())
    assert "compose.yml" in r.stdout
