import os
import subprocess

from conftest import STACK

OURS = STACK / "overlays/es-de/startup-app.sh"
# Saved from ghcr.io/games-on-whales/es-de:fedora (sha256:c9cb739c...). If the
# image's file changes, refresh this copy and carry the change into ours.
UPSTREAM = STACK / "tests/fixtures/upstream-startup-app.sh"
QUOTED = '"/Applications/esde.AppImage --appimage-extract-and-run --no-update-check"'


def test_matches_upstream_without_quotes():
    upstream = UPSTREAM.read_text()
    assert QUOTED in upstream
    # Our comment lines aside, ours is upstream's file with the quotes removed.
    code = "".join(l for l in OURS.read_text().splitlines(True) if not l.startswith("# "))
    assert code == upstream.replace(QUOTED, QUOTED.strip('"'))


def test_executable():
    # The image runs it with exec, so a non-executable mount stops ES-DE.
    assert os.stat(OURS).st_mode & 0o100


def test_bash_syntax():
    subprocess.run(["bash", "-n", str(OURS)], check=True)
