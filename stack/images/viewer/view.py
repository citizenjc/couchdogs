#!/usr/bin/python3
"""Runs the viewer's pipeline (view.sh builds it) and times its status pill.

gst-launch cannot change a running pipeline, and the "On <device>" pill has to:
the words for MARKER_WORDS seconds, then the join ring alone, as the "On the TV"
pill a device sees (ADR 0033, stack/server/src/marker.hpp). view.sh puts both
in the pipeline as gdkpixbufoverlay elements named `pill` and `glyph`, the ring
at alpha 0; this crossfades their alpha in the words' last FADE_MS, in the
server's steps, leaves the ring alone, then fades the ring down to the share
the server's stream rests it at (DIM_ALPHA, DIM_AFTER_MS after it appeared).
Without them (no device name) it only runs the pipeline.

The words' seconds count from when Gamescope puts the viewer in front
(GAMESCOPE_FOCUSED_APP is the runner's COUCHDOGS_APPID), not from start: the
window maps only with the watched screen's first frame and the runner tags it
in its 1 s pass, so the TV showed the viewer 2 to 10 s after a join and the
words had mostly or wholly run out unseen (2026-11-21).

    view.py <words-seconds> <gst-launch arguments...>
"""
import os
import re
import signal
import subprocess
import sys

# marker.hpp's kMarkerFade and kMarkerFadeSteps (pill.FADE_MS, pill.FADE_STEPS).
FADE_MS = 320
FADE_STEPS = 8
# ... and the ring's rest: marker.hpp's kMarkerDimAfter and kMarkerDimOpacity
# (pill.DIM_AFTER_MS, pill.DIM_SHARE), in the same steps.
DIM_AFTER_MS = 10000
DIM_ALPHA = 0.4
# How often to ask whether the viewer is in front, and when to give up and
# start the words anyway (a TV that never says still ends them).
FOCUS_POLL_MS = 100
FOCUS_GIVE_UP_MS = 20000


def focused_app(xprop_out: str) -> int | None:
    """The appid in `xprop -root GAMESCOPE_FOCUSED_APP` output, None if unset."""
    m = re.search(r"GAMESCOPE_FOCUSED_APP\(CARDINAL\) = (\d+)", xprop_out)
    return int(m.group(1)) if m else None


def in_front(appid: int) -> bool:
    try:
        done = subprocess.run(["xprop", "-root", "GAMESCOPE_FOCUSED_APP"],
                              capture_output=True, text=True, timeout=1)
    except (OSError, subprocess.SubprocessError):
        return False
    return focused_app(done.stdout) == appid


def fade_alphas(steps: int = FADE_STEPS) -> list[tuple[float, float]]:
    """The (pill, glyph) alpha per crossfade step, then the glyph alone: the
    server's shares, step k at (k + 1) / (steps + 1) of the way to the ring."""
    shares = [(k + 1) / (steps + 1) for k in range(steps)]
    return [(1.0 - share, share) for share in shares] + [(0.0, 1.0)]


def dim_alphas(steps: int = FADE_STEPS) -> list[float]:
    """The ring's alpha per step of its fade down, then the resting alpha: the
    server's shares, step k at (k + 1) / (steps + 1) of the way to DIM_ALPHA."""
    shares = [(k + 1) / (steps + 1) for k in range(steps)]
    return [1.0 - (1.0 - DIM_ALPHA) * share for share in shares] + [DIM_ALPHA]


def main(argv: list[str]) -> int:
    import gi

    gi.require_version("Gst", "1.0")
    from gi.repository import GLib, Gst

    words = float(argv[1])
    Gst.init(None)
    pipeline = Gst.parse_launchv(argv[2:])
    loop = GLib.MainLoop()
    code = 0

    def on_message(_bus, msg):
        nonlocal code
        if msg.type == Gst.MessageType.ERROR:
            err, debug = msg.parse_error()
            print(f"view: {err.message} ({debug})", file=sys.stderr)
            code = 1
            loop.quit()
        elif msg.type == Gst.MessageType.EOS:
            loop.quit()

    bus = pipeline.get_bus()
    bus.add_signal_watch()
    bus.connect("message", on_message)

    alphas = fade_alphas()
    dims = dim_alphas()

    def fade_step():
        # One step per tick (FADE_MS / FADE_STEPS); False ends the timer after
        # the glyph alone. Nothing changes once it is in.
        pill, glyph = pipeline.get_by_name("pill"), pipeline.get_by_name("glyph")
        if not (pill and glyph):
            return False
        pill_alpha, glyph_alpha = alphas.pop(0)
        pill.set_property("alpha", pill_alpha)
        glyph.set_property("alpha", glyph_alpha)
        return bool(alphas)

    def fade_start():
        if fade_step():
            GLib.timeout_add(FADE_MS // FADE_STEPS, fade_step)
        return False

    def dim_step():
        # The crossfade's shape again, one step per tick, until the ring rests
        # dimmed; a still picture then asks nothing more of the TV.
        glyph = pipeline.get_by_name("glyph")
        if not glyph:
            return False
        glyph.set_property("alpha", dims.pop(0))
        return bool(dims)

    def dim_start():
        if dim_step():
            GLib.timeout_add(FADE_MS // FADE_STEPS, dim_step)
        return False

    def marker_start():
        GLib.timeout_add(max(0, int(words * 1000) - FADE_MS), fade_start)
        # The ring appears where the words end; the server's stream lets it
        # rest DIM_AFTER_MS from there and then fades it down.
        GLib.timeout_add(max(0, int(words * 1000) + DIM_AFTER_MS), dim_start)

    appid = int(os.environ.get("COUCHDOGS_APPID") or 0)
    waited = 0

    def wait_front():
        nonlocal waited
        waited += FOCUS_POLL_MS
        if in_front(appid) or waited >= FOCUS_GIVE_UP_MS:
            marker_start()
            return False
        return True

    if pipeline.get_by_name("pill") is not None:  # no marker: nothing to time
        if appid:
            GLib.timeout_add(FOCUS_POLL_MS, wait_front)
        else:
            marker_start()
    for sig in (signal.SIGTERM, signal.SIGINT):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, lambda: (loop.quit(), False)[1])
    if pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
        print("view: the pipeline would not start", file=sys.stderr)
        return 1
    loop.run()
    pipeline.set_state(Gst.State.NULL)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
