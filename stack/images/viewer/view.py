#!/usr/bin/python3
"""Runs the viewer's pipeline (view.sh builds it) and times its join ring.

gst-launch cannot change a running pipeline, and the ring has to: nothing for
the quiet seconds, while the watched screen's own toast says the TV joined,
then the ring fading in during their last FADE_MS, as a device that joined
another screen sees it (ADR 0033, stack/server/src/marker.hpp). view.sh puts it
in the pipeline as a gdkpixbufoverlay named `glyph` at alpha 0. Without it (no
art) this only runs the pipeline.

    view.py <quiet-seconds> <gst-launch arguments...>
"""
import signal
import sys

# marker.hpp's kMarkerFade and kMarkerFadeSteps (pill.FADE_MS, pill.FADE_STEPS).
FADE_MS = 320
FADE_STEPS = 8


def fade_alphas(steps: int = FADE_STEPS) -> list[float]:
    """The ring's alpha per fade step, then whole: the server's shares, step k
    at (k + 1) / (steps + 1) of the way in."""
    return [(k + 1) / (steps + 1) for k in range(steps)] + [1.0]


def main(argv: list[str]) -> int:
    import gi

    gi.require_version("Gst", "1.0")
    from gi.repository import GLib, Gst

    quiet = float(argv[1])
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

    def fade_step():
        # One step per tick (FADE_MS / FADE_STEPS); False ends the timer once
        # the ring is whole. Nothing changes after that.
        ring = pipeline.get_by_name("glyph")
        if not ring:
            return False
        ring.set_property("alpha", alphas.pop(0))
        return bool(alphas)

    def fade_start():
        if fade_step():
            GLib.timeout_add(FADE_MS // FADE_STEPS, fade_step)
        return False

    GLib.timeout_add(max(0, int(quiet * 1000) - FADE_MS), fade_start)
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
