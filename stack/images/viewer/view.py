#!/usr/bin/python3
"""Runs the viewer's pipeline (view.sh builds it) and times its status pill.

gst-launch cannot change a running pipeline, and the "On <device>" pill has to:
the words for MARKER_WORDS seconds, then the join ring alone, as the "On the TV"
pill a device sees (ADR 0033, stack/server/src/marker.hpp). view.sh puts both
in the pipeline as gdkpixbufoverlay elements named `pill` and `glyph`, the ring
at alpha 0; this swaps their alpha once the words have been up long enough.
Without them (no device name) it only runs the pipeline.

    view.py <words-seconds> <gst-launch arguments...>
"""
import signal
import sys

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst


def main(argv: list[str]) -> int:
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

    def words_done():
        pill, glyph = pipeline.get_by_name("pill"), pipeline.get_by_name("glyph")
        if pill and glyph:
            pill.set_property("alpha", 0.0)
            glyph.set_property("alpha", 1.0)
        return False

    GLib.timeout_add(int(words * 1000), words_done)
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
