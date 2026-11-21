"""stack/images/viewer/view.sh with fake xwininfo, marker script and pipeline runner (ADR 0018)."""
import os
import subprocess
import sys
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
    # The pipeline runner (view.py) prints how it was started, so a test reads
    # the pipeline.
    (d / "view-run").write_text(
        '#!/bin/bash\necho "PIPEWIRE_REMOTE=$PIPEWIRE_REMOTE"\nprintf "%s\\n" "$@"\n')
    (d / "view-run").chmod(0o755)
    # python3 stands in for the marker script: it logs its arguments and writes
    # the two PNGs into --out (FAIL_MARKER=1 makes it fail).
    (d / "python3").write_text(
        '#!/bin/bash\necho "marker: $*" >&2\n[[ -z "${FAIL_MARKER:-}" ]] || exit 1\n'
        'while [[ $# -gt 0 ]]; do [[ $1 == --out ]] && out=$2; shift; done\n'
        'touch "$out/pill.png" "$out/glyph.png"\n')
    (d / "python3").chmod(0o755)
    return d


def fake_root(bin_dir: Path, text: str | None):
    script = f"#!/bin/bash\ncat <<'X'\n{text}X\n" if text is not None else "#!/bin/bash\nexit 1\n"
    (bin_dir / "xwininfo").write_text(script)
    (bin_dir / "xwininfo").chmod(0o755)


def run(bin_dir: Path, **env: str) -> subprocess.CompletedProcess:
    base = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "WATCH_PIPEWIRE": "/run/watch/pipewire-0",
            "VIEW_WAIT": "1", "VIEW_RUN": str(bin_dir / "view-run"), "VIEW_MARKER": "/m/make_marker.py",
            "VIEW_FONT": "/f/Quicksand-Bold.ttf"}
    return subprocess.run(["bash", str(VIEW)], env={**base, **env},
                          capture_output=True, text=True, timeout=10)


def test_pipeline_scales_to_the_tv_root(bin_dir):
    fake_root(bin_dir, ROOT_1080)
    r = run(bin_dir)
    assert r.returncode == 0, r.stderr
    args = r.stdout.splitlines()
    assert args[0] == "PIPEWIRE_REMOTE=/run/watch/pipewire-0"
    # The runner's first argument is how long the marker's words stay up.
    assert args[1] == "3"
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
    # The same marker a device on the TV sees, from the same script: the
    # handheld glyph and the device's name, drawn for the TV's height.
    assert ("marker: /m/make_marker.py --words On João's handheld --glyph handheld "
            "--height 1080 --font /f/Quicksand-Bold.ttf --out ") in r.stderr
    caps = args.index("video/x-raw,width=1920,height=1080,pixel-aspect-ratio=1/1")
    # Drawn after the scale, so it sits in the TV picture's corner at TV size,
    # the pill first and the glyph hidden until view.py swaps them.
    assert args.count("gdkpixbufoverlay") == 2
    assert caps < args.index("name=pill") < args.index("name=glyph") < args.index("ximagesink")
    assert any(a.startswith("location=") and a.endswith("/pill.png") for a in args)
    assert any(a.startswith("location=") and a.endswith("/glyph.png") for a in args)
    assert "alpha=0" in args
    # The art is drawn from the screen's corner (the logo block's place), so
    # no offsets.
    assert not any(a.startswith("offset-") for a in args)
    # No text element any more: textoverlay was the giant label and a freeze.
    assert "textoverlay" not in args
    # Gamescope sends no frame while the screen is still, and the overlays'
    # alpha shows only on a frame: the picture's source resends its last one
    # at view.py's step tick, so the words fade and the ring dims on a still
    # home too (the server's pacer does the same for a device's stream).
    video = args.index("target-object=gamescope")
    assert "keepalive-time=40" in args[video:args.index("!", video)]
    assert args.count("keepalive-time=40") == 1


def test_the_viewer_s_keepalive_is_its_step_tick():
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(STACK / "images/viewer"))
    try:
        import view
    finally:
        del sys.path[:1]
    assert f"keepalive-time={view.FADE_MS // view.FADE_STEPS}" in VIEW.read_text()


def test_marker_scales_with_the_tv(bin_dir):
    fake_root(bin_dir, ROOT_1080.replace("1920", "1280").replace("1080", "720"))
    r = run(bin_dir, WATCH_NAME="Phone")
    assert r.returncode == 0, r.stderr
    assert "--height 720" in r.stderr
    assert not any(a.startswith("offset-") for a in r.stdout.splitlines())


def test_no_marker_art_still_shows_the_picture(bin_dir):
    fake_root(bin_dir, ROOT_1080)
    r = run(bin_dir, WATCH_NAME="Phone", FAIL_MARKER="1")
    assert r.returncode == 0, r.stderr
    assert "no marker art" in r.stderr
    args = r.stdout.splitlines()
    assert "gdkpixbufoverlay" not in args and "ximagesink" in args


def test_no_name_no_label(bin_dir):
    fake_root(bin_dir, ROOT_1080)
    r = run(bin_dir)
    assert r.returncode == 0, r.stderr
    assert "gdkpixbufoverlay" not in r.stdout.splitlines()
    assert "marker:" not in r.stderr
    # Nothing to fade, so a still screen is not drawn again and again.
    assert not any(a.startswith("keepalive-time") for a in r.stdout.splitlines())


def test_the_marker_script_draws_the_viewers_pill(tmp_path):
    # The real script, as the viewer runs it: one pill and one glyph, drawn
    # from the screen's corner and scaled to the TV's height (the logo block
    # ends 108 px down at 1080p, 72 at 720p).
    image = pytest.importorskip("PIL.Image")
    script = STACK / "server/brand/make_marker.py"
    font = STACK / "shell/web/brand/Quicksand-Bold.ttf"
    r = subprocess.run([sys.executable, str(script), "--words", "On Phone", "--glyph", "handheld",
                        "--height", "720", "--font", str(font), "--out", str(tmp_path)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    pill = image.open(tmp_path / "pill.png")
    glyph = image.open(tmp_path / "glyph.png")
    assert pill.size[1] == 72 and glyph.size == (55, 59)
    assert pill.size[0] > pill.size[1] * 3


def test_the_viewer_crossfades_the_words_into_the_ring_like_the_stream():
    # The same steps as the server's marker (pill.FADE_MS, pill.FADE_STEPS), so
    # the TV's pill and a device's fade alike; view.py imports gi only in main.
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(STACK / "images/screen"))
    sys.path.insert(0, str(STACK / "images/viewer"))
    try:
        import pill
        import view
    finally:
        del sys.path[:2]
    assert (view.FADE_MS, view.FADE_STEPS) == (pill.FADE_MS, pill.FADE_STEPS)
    alphas = view.fade_alphas()
    assert len(alphas) == pill.FADE_STEPS + 1
    assert alphas[-1] == (0.0, 1.0)
    pills = [a for a, _ in alphas]
    assert pills == sorted(pills, reverse=True) and 0 < pills[0] < 1
    assert all(abs(a + b - 1.0) < 1e-9 for a, b in alphas)


def test_the_viewer_dims_the_ring_like_the_stream():
    # Owner, 2026-11-21: the ring is smaller and fades down after a while. The
    # viewer takes the same wait, share and steps as marker.hpp (pill's), so the
    # TV's ring and a device's rest alike; view.py imports gi only in main.
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(STACK / "images/screen"))
    sys.path.insert(0, str(STACK / "images/viewer"))
    try:
        import pill
        import view
    finally:
        del sys.path[:2]
    assert (view.DIM_AFTER_MS, view.DIM_ALPHA) == (pill.DIM_AFTER_MS, pill.DIM_SHARE)
    assert round(255 * view.DIM_ALPHA) == pill.layout()["dim_opacity"]
    dims = view.dim_alphas()
    assert len(dims) == pill.FADE_STEPS + 1
    assert dims[-1] == pill.DIM_SHARE
    assert dims == sorted(dims, reverse=True) and all(view.DIM_ALPHA <= a <= 1.0 for a in dims)


def test_the_words_wait_for_the_viewer_to_be_in_front():
    # Owner, 2026-11-21: "the notification saying where we joined is not showing
    # up on tv". The TV showed the viewer 2 to 10 s after a join, and the words'
    # three seconds had counted from the viewer's start. They now count from
    # GAMESCOPE_FOCUSED_APP being the viewer's appid (view.py imports gi only in main).
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(STACK / "images/viewer"))
    try:
        import view
    finally:
        del sys.path[:1]
    assert view.focused_app("GAMESCOPE_FOCUSED_APP(CARDINAL) = 1000\n") == 1000
    assert view.focused_app("GAMESCOPE_FOCUSED_APP:  not found.\n") is None
    assert view.focused_app("") is None
    src = (STACK / "images/viewer/view.py").read_text()
    assert '"COUCHDOGS_APPID"' in src and "wait_front" in src
    assert "xprop-" in (STACK / "images/viewer/Dockerfile").read_text()
