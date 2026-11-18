import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "install.sh"


def make_tty(tmp_path):
    """A stand-in terminal: a readable file with the answers setup would read."""
    tty = tmp_path / "fake-tty"
    tty.write_text("from-the-terminal\n")
    return tty


def stub(tmp_path):
    """A setup command that records its stdin and IMAGE_TAG in the install folder."""
    path = tmp_path / "stub-setup.sh"
    path.write_text('#!/usr/bin/env bash\ncat > setup-stdin\necho "tag=${IMAGE_TAG-}" > setup-env\n')
    path.chmod(0o755)
    return path


def run(folder, tmp_path, dry="0", tty=True, source=REPO, setup=None, stdin="pipe-script-text\n", **extra):
    env = {
        "PATH": os.environ["PATH"],
        "COUCHDOGS_SOURCE": str(source),
        # Records what setup saw on stdin and in its environment.
        "COUCHDOGS_SETUP": setup or str(stub(tmp_path)),
        "COUCHDOGS_TTY": str(make_tty(tmp_path)) if tty else str(tmp_path / "no-such-tty"),
        "DRY": dry,
        **extra,
    }
    return subprocess.run(
        ["bash", str(SCRIPT), str(folder)], env=env, input=stdin, capture_output=True,
        text=True, timeout=60, start_new_session=True,
    )


def test_installs_files_and_setup_reads_the_terminal(tmp_path):
    out = tmp_path / "install"
    r = run(out, tmp_path)
    assert r.returncode == 0, r.stderr
    assert (out / "compose.yml").is_file()
    assert (out / ".env.example").is_file()
    assert os.access(out / "couchdogs", os.X_OK)
    # Under curl | bash stdin is the script; setup must get the terminal.
    assert (out / "setup-stdin").read_text() == "from-the-terminal\n"
    assert list(out.glob(".install-*")) == []


def test_no_terminal_prints_next_step_and_does_not_run_setup(tmp_path):
    out = tmp_path / "install"
    r = run(out, tmp_path, tty=False)
    assert r.returncode == 0, r.stderr
    assert (out / "compose.yml").is_file()
    assert not (out / "setup-stdin").exists()
    assert "./couchdogs setup" in r.stdout and str(out) in r.stdout


def test_second_run_refuses_and_names_compose(tmp_path):
    out = tmp_path / "install"
    assert run(out, tmp_path).returncode == 0
    r = run(out, tmp_path)
    assert r.returncode != 0
    assert "compose.yml" in r.stderr + r.stdout


def test_dry_run_writes_nothing(tmp_path):
    out = tmp_path / "install"
    r = run(out, tmp_path, dry="1")
    assert r.returncode == 0, r.stderr
    assert not out.exists() or not any(out.iterdir())
    assert "compose.yml" in r.stdout


def test_failed_download_leaves_no_compose_and_rerun_works(tmp_path):
    src = tmp_path / "src"
    (src / "stack").mkdir(parents=True)
    (src / "stack/compose.yml").write_text("services: {}\n")
    (src / "stack/.env.example").write_text("X=1\n")  # no couchdogs script
    out = tmp_path / "install"
    r = run(out, tmp_path, source=src)
    assert r.returncode != 0
    assert not (out / "compose.yml").exists()
    assert list(out.glob(".install-*")) == []
    assert run(out, tmp_path).returncode == 0
    assert (out / "compose.yml").is_file()


def test_release_ref_pins_image_tag(tmp_path):
    out = tmp_path / "install"
    r = run(out, tmp_path, COUCHDOGS_REF="v1.2.0")
    assert r.returncode == 0, r.stderr
    assert (out / "setup-env").read_text().strip() == "tag=1.2.0"


def test_main_ref_leaves_image_tag_alone(tmp_path):
    out = tmp_path / "install"
    assert run(out, tmp_path).returncode == 0
    assert (out / "setup-env").read_text().strip() == "tag="


def test_nvidia_compose_file_lands_in_the_folder(tmp_path):
    # Setup writes COMPOSE_FILE=compose.yml:compose.nvidia.yml on NVIDIA, so an
    # install folder without the file could not start.
    out = tmp_path / "install"
    r = run(out, tmp_path)
    assert r.returncode == 0, r.stderr
    assert (out / "compose.nvidia.yml").read_text() == (REPO / "stack/compose.nvidia.yml").read_text()


def test_no_tv_compose_file_lands_in_the_folder(tmp_path):
    # Setup writes compose.no-tv.yml into COMPOSE_FILE on a host with no TV
    # (ADR 0032), so an install folder without the file could not start.
    out = tmp_path / "install"
    r = run(out, tmp_path)
    assert r.returncode == 0, r.stderr
    assert (out / "compose.no-tv.yml").read_text() == (REPO / "stack/compose.no-tv.yml").read_text()


def test_no_terminal_with_a_release_ref_names_the_image_tag(tmp_path):
    out = tmp_path / "install"
    r = run(out, tmp_path, tty=False, COUCHDOGS_REF="v1.2.0")
    assert r.returncode == 0, r.stderr
    assert "IMAGE_TAG=1.2.0 ./couchdogs setup" in r.stdout


def test_no_terminal_without_a_release_ref_has_no_image_tag(tmp_path):
    out = tmp_path / "install"
    r = run(out, tmp_path, tty=False)
    assert r.returncode == 0, r.stderr
    assert "IMAGE_TAG" not in r.stdout
