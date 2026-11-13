import os
import subprocess

import tomlkit

from conftest import STACK

OURS = STACK / "overlays/es-de/startup-app.sh"
# Exact copy of /opt/gow/startup-app.sh from this image. es-de.toml pins the
# same digest, so bumping the image fails test_image_matches_fixture until
# this copy is refreshed and the change carried into ours.
UPSTREAM_IMAGE = "ghcr.io/games-on-whales/es-de@sha256:c9cb739c4115844bedd0fd29b624a10069bf1e6152306131c0a549d4622fef12"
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


def test_image_matches_fixture():
    entry = tomlkit.parse((STACK / "wolf-config/apps/es-de.toml").read_text())
    assert entry["runner"]["image"] == UPSTREAM_IMAGE
