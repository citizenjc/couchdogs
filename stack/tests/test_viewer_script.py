"""stack/images/viewer/view.sh with fake xwininfo and gst-launch-1.0 (ADR 0018)."""
import os
import subprocess
from pathlib import Path

import pytest

from conftest import STACK

VIEW = STACK / "images/viewer/view.sh"

ROOT_1080 = """xwininfo: Window id: 0x2b5 (the root window) (has no name)
  Absolute upper-left X:  0
  Width: 1920
  Height: 1080
"""


@pytest.fixture
def bin_dir(tmp_path: Path) -> Path:
    d = tmp_path / "bin"
    d.mkdir()
    # gst-launch prints how it was started, so a test reads the pipeline.
    (d / "gst-launch-1.0").write_text(
        '#!/bin/bash\necho "PIPEWIRE_REMOTE=$PIPEWIRE_REMOTE"\nprintf "%s\\n" "$@"\n')
    (d / "gst-launch-1.0").chmod(0o755)
    return d


def fake_root(bin_dir: Path, text: str | None):
    script = f"#!/bin/bash\ncat <<'X'\n{text}X\n" if text is not None else "#!/bin/bash\nexit 1\n"
    (bin_dir / "xwininfo").write_text(script)
    (bin_dir / "xwininfo").chmod(0o755)


def run(bin_dir: Path, **env: str) -> subprocess.CompletedProcess:
    base = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "WATCH_PIPEWIRE": "/run/watch/pipewire-0",
            "VIEW_WAIT": "1"}
    return subprocess.run(["bash", str(VIEW)], env={**base, **env},
                          capture_output=True, text=True, timeout=10)


def test_pipeline_scales_to_the_tv_root(bin_dir):
    fake_root(bin_dir, ROOT_1080)
    r = run(bin_dir)
    assert r.returncode == 0, r.stderr
    args = r.stdout.splitlines()
    assert args[0] == "PIPEWIRE_REMOTE=/run/watch/pipewire-0"
    assert "add-borders=true" in args
    assert "video/x-raw,width=1920,height=1080,pixel-aspect-ratio=1/1" in args
    assert "ximagesink" in args and "sync=false" in args
    # Gamescope gives every frame the same timestamp: sink QoS would make
    # videoconvert drop all frames after the second (the frozen TV).
    assert "qos=false" in args
    # ...and any element reading timestamps drops the repeats (textoverlay froze
    # the TV the same way): frames are stamped when read.
    assert "do-timestamp=true" in args
    # The device's picture and its sound, as in the spike.
    assert args.count("pipewiresrc") == 2
    assert "target-object=gamescope" in args and "target-object=couchdogs" in args
    assert "stream-properties=props,stream.capture.sink=true" in args
    assert "pulsesink" in args


def test_no_root_size_gives_up_without_starting_gst(bin_dir):
    fake_root(bin_dir, None)
    r = run(bin_dir)
    assert r.returncode != 0
    assert "PIPEWIRE_REMOTE" not in r.stdout
    assert "no X root" in r.stderr


def test_needs_the_watched_socket(bin_dir):
    fake_root(bin_dir, ROOT_1080)
    r = run(bin_dir, WATCH_PIPEWIRE="")
    assert r.returncode != 0
    assert "WATCH_PIPEWIRE" in r.stderr


def test_the_tv_says_whose_screen_it_shows(bin_dir):
    fake_root(bin_dir, ROOT_1080)
    r = run(bin_dir, WATCH_NAME="João's handheld")
    assert r.returncode == 0, r.stderr
    args = r.stdout.splitlines()
    # Drawn after the scale, so it sits in the TV picture's corner at TV size.
    assert args.index("textoverlay") > args.index("video/x-raw,width=1920,height=1080,pixel-aspect-ratio=1/1")
    assert args.index("textoverlay") < args.index("ximagesink")
    assert "text=On João's handheld" in args
    # The real size: textoverlay's auto-resize tripled it at 1080p.
    assert "font-desc=DejaVu Sans Bold 30px" in args
    assert "auto-resize=false" in args
    assert "valignment=bottom" in args and "halignment=right" in args


def test_a_name_cannot_break_the_pipeline_or_the_markup(bin_dir):
    fake_root(bin_dir, ROOT_1080)
    r = run(bin_dir, WATCH_NAME='Phone "x" <b>&\\')
    assert r.returncode == 0, r.stderr
    assert "text=On Phone x b" in r.stdout.splitlines()


def test_no_name_no_label(bin_dir):
    fake_root(bin_dir, ROOT_1080)
    r = run(bin_dir)
    assert r.returncode == 0, r.stderr
    assert "textoverlay" not in r.stdout.splitlines()
