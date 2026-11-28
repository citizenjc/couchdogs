"""couchdogs-notice (ADR 0045): the third-party notice every published image
writes at build time. Run against a temporary root, with fake rpm, flatpak and
python3 on a PATH that holds nothing else, so the host's own packages never
leak in."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "images" / "base" / "couchdogs-notice"
TOOLS = ("awk", "sort", "sed", "grep", "mktemp", "mkdir", "mv", "chmod", "rm", "cat", "head")

RPM = """#!/bin/sh
[ "$1" = -qa ] || exit 1
if [ $# -eq 1 ]; then echo glibc; exit 0; fi
printf 'retroarch\\t1.22.2-1.fc45\\tGPL-3.0-or-later\\tretroarch-1.22.2-1.fc45.src.rpm\\n'
printf 'glibc\\t2.42-4.fc45\\tLGPL-2.1-or-later\\tglibc-2.42-4.fc45.src.rpm\\n'
"""

FLATPAK = """#!/bin/sh
case "$1 $2" in
  "list --system") printf 'org.jellyfin.JellyfinDesktop/x86_64/stable\\ted6aba6d\\n' ;;
  "info --system") echo "      License: GPL-2.0-only" ;;
esac
"""

DOLPHIN = """- name: Dolphin
  version: 2609a
  licence: GPL-2.0-or-later
  source: https://github.com/dolphin-emu/dolphin/archive/refs/tags/2609a.tar.gz
  path: /opt/dolphin
  licence_file: /opt/dolphin/LICENSE
"""

GAMESCOPE_RPM = """#!/bin/sh
[ "$1" = -qa ] || exit 1
if [ $# -eq 1 ]; then echo gamescope; exit 0; fi
printf 'gamescope\\t3.16.29-1.fc45.couchdogs3\\tBSD-2-Clause\\tgamescope-3.16.29-1.fc45.couchdogs3.src.rpm\\n'
"""

GAMESCOPE = """- name: Gamescope
  version: 3.16.29
  licence: BSD-2-Clause
  source: https://kojipkgs.fedoraproject.org/packages/gamescope/3.16.29/1.fc45/src/gamescope-3.16.29-1.fc45.src.rpm
  licence_file: /usr/share/licenses/couchdogs/gamescope-LICENSE
"""


@pytest.fixture
def env(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in TOOLS:
        os.symlink(shutil.which(tool), bin_dir / tool)
    root = tmp_path / "root"
    (root / "usr/share/licenses/couchdogs").mkdir(parents=True)
    return {"bin": bin_dir, "root": root}


def fake(env, name, body):
    p = env["bin"] / name
    p.write_text(body)
    p.chmod(0o755)


def run(env, declared=None):
    if declared is not None:
        (env["root"] / "usr/share/licenses/couchdogs/third-party.yaml").write_text(declared)
    return subprocess.run(["/bin/bash", str(SCRIPT)], capture_output=True, text=True,
                          env={"PATH": str(env["bin"]), "ROOT": str(env["root"])})


def notice(env):
    return (env["root"] / "usr/share/licenses/couchdogs/THIRD-PARTY.md").read_text()


def test_packages_link_their_exact_source_rpm_on_koji(env):
    fake(env, "rpm", RPM)
    r = run(env)
    assert r.returncode == 0, r.stderr
    text = notice(env)
    assert "| retroarch | 1.22.2-1.fc45 | GPL-3.0-or-later | https://kojipkgs.fedoraproject.org/packages/retroarch/1.22.2/1.fc45/src/retroarch-1.22.2-1.fc45.src.rpm |" in text
    assert text.index("| glibc |") < text.index("| retroarch |")


def test_declared_components_are_listed(env):
    (env["root"] / "opt/dolphin").mkdir(parents=True)
    (env["root"] / "opt/dolphin/LICENSE").write_text("GPL")
    r = run(env, DOLPHIN)
    assert r.returncode == 0, r.stderr
    assert "| Dolphin | 2609a | GPL-2.0-or-later | https://github.com/dolphin-emu/dolphin/archive/refs/tags/2609a.tar.gz | `/opt/dolphin/LICENSE` |" in notice(env)


def test_a_declared_component_replaces_its_package_row(env):
    # Our Gamescope is rebuilt from Fedora's source with our patches, so the
    # installed RPM's Koji link is not its source: the declared row stands in.
    fake(env, "rpm", GAMESCOPE_RPM)
    (env["root"] / "usr/share/licenses/couchdogs/gamescope-LICENSE").write_text("BSD")
    r = run(env, GAMESCOPE)
    assert r.returncode == 0, r.stderr
    text = notice(env)
    assert "| Gamescope | 3.16.29 | BSD-2-Clause |" in text
    assert "| gamescope |" not in text


def test_an_undeclared_opt_folder_fails_the_build(env):
    (env["root"] / "opt/pcsx2").mkdir(parents=True)
    r = run(env)
    assert r.returncode == 1
    assert "/opt/pcsx2 is not declared in third-party.yaml" in r.stderr
    assert not (env["root"] / "usr/share/licenses/couchdogs/THIRD-PARTY.md").exists()


def test_a_missing_licence_file_fails_the_build(env):
    (env["root"] / "opt/dolphin").mkdir(parents=True)
    r = run(env, DOLPHIN)
    assert r.returncode == 1
    assert "Dolphin: licence file /opt/dolphin/LICENSE is not in the image" in r.stderr


def test_an_entry_without_a_source_fails_the_build(env):
    (env["root"] / "opt/dolphin").mkdir(parents=True)
    (env["root"] / "opt/dolphin/LICENSE").write_text("GPL")
    r = run(env, DOLPHIN.replace("  source: https://github.com/dolphin-emu/dolphin/archive/refs/tags/2609a.tar.gz\n", ""))
    assert r.returncode == 1
    assert "third-party.yaml: Dolphin has no source" in r.stderr


def test_flatpaks_name_their_commit_licence_and_manifest(env):
    fake(env, "flatpak", FLATPAK)
    r = run(env)
    assert r.returncode == 0, r.stderr
    assert "| org.jellyfin.JellyfinDesktop/x86_64/stable | ed6aba6d | GPL-2.0-only | https://github.com/flathub/org.jellyfin.JellyfinDesktop |" in notice(env)


def test_python_packages_are_listed_when_python_is_there(env):
    fake(env, "python3", "#!/bin/sh\ncat > /dev/null\necho '| faster-whisper | 1.2.1 | MIT | https://pypi.org/project/faster-whisper/1.2.1/ |'\n")
    r = run(env)
    assert r.returncode == 0, r.stderr
    assert "faster-whisper" in notice(env)
