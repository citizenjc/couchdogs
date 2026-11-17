#!/usr/bin/python3
"""couchdogs-overlay: a message drawn over whatever the screen shows (ADR 0019).

    couchdogs-overlay toast  <text> <seconds>
    couchdogs-overlay prompt <text> <seconds>
    couchdogs-overlay clear

The runner calls this through `docker exec` in the screen container, so the
call must return at once: toast and prompt start a detached child that draws
and exits after the seconds. One overlay per screen: a new one replaces the
old, found through a pid file. The window takes no input. `prompt` has no
caller since ADR 0027 (kept for later; nothing answers it today).

Window recipe (found in the ADR's spike): a normal full-screen window, depth 32
RGBA visual, tagged STEAM_OVERLAY = 1 after realize. Gamescope then draws it
over the app and leaves focus on the app. An override-redirect popup was not
drawn at all, so do not "simplify" to one.

GTK is imported only inside show(), so the argument and pid-file logic can be
tested where GTK is not installed.
"""
import fcntl
import math
import os
import select
import signal
import subprocess
import sys
from pathlib import Path

MAX_SECONDS = 60
READY_WAIT = 3.0  # seconds to wait for the window to report in


def pid_path() -> Path:
    # `docker exec` does not see the XDG_RUNTIME_DIR the screen entrypoint
    # exports for Gamescope, so fall back to the screen's run directory
    # (the tv-run volume, /run/couchdogs).
    return Path(os.environ.get("XDG_RUNTIME_DIR") or "/run/couchdogs") / "couchdogs-overlay.pid"


def log_path() -> Path:
    return pid_path().with_name("couchdogs-overlay.log")


def open_log() -> int:
    """The child's stderr: a file next to the pid file, truncated per call, so
    a GTK failure before the window shows (the one place the runner only sees
    "exited 1") can be read with `docker exec <screen> cat
    /run/couchdogs/couchdogs-overlay.log` instead of needing a rebuild."""
    return os.open(log_path(), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)


def usage() -> None:
    print(__doc__.split("\n\n")[1].rstrip(), file=sys.stderr)
    sys.exit(2)


def parse(argv: list[str]):
    """-> ("clear",) or (kind, text, seconds); exits 2 on anything else."""
    if argv[:1] == ["clear"] and len(argv) == 1:
        return ("clear",)
    if len(argv) == 3 and argv[0] in ("toast", "prompt") and argv[1]:
        try:
            seconds = float(argv[2])
        except ValueError:
            usage()
        # `0 < s` is false for nan; inf fails the upper bound.
        if 0 < seconds <= MAX_SECONDS:
            return (argv[0], argv[1], seconds)
    usage()


def is_overlay(pid: int) -> bool:
    # The pid file can outlive the overlay and the pid be given to another
    # process; we run as root, so only signal what is still one of ours.
    try:
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False
    return b"couchdogs-overlay" in cmd


def stop_current() -> None:
    path = pid_path()
    try:
        pid = int(path.read_text().strip())
    except (OSError, ValueError):
        return
    if is_overlay(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def lock_path() -> Path:
    return pid_path().with_name("couchdogs-overlay.lock")


_lock_fd = -1


def detach(kind: str, text: str, seconds: float) -> int:
    """Start show() in a child with no parent to wait for; return its pid.

    Double fork plus setsid, and the child's stdin/out point at /dev/null and
    its stderr at the log file (open_log): the runner's `docker exec` returns
    only when the process has exited AND every holder of its stdout/stderr
    streams has closed them, and a file is not one of those streams. The child tells us over
    a pipe once its window is up; no word within READY_WAIT seconds, or the
    pipe closing empty (it died), raises RuntimeError."""
    r, w = os.pipe()
    try:
        log_fd = open_log()
    except OSError:
        log_fd = os.open(os.devnull, os.O_WRONLY)  # no log is no reason to skip the toast
    if os.fork() == 0:  # first child
        os.setsid()
        if os.fork() == 0:  # the window
            os.close(r)
            if _lock_fd >= 0:
                os.close(_lock_fd)  # the call's lock must not outlive the call
            devnull = os.open(os.devnull, os.O_RDWR)
            for fd in (0, 1):
                os.dup2(devnull, fd)
            os.dup2(log_fd, 2)
            os.close(devnull)
            os.close(log_fd)
            code = 1

            def ready():
                os.write(w, f"{os.getpid()}\n".encode())
                os.close(w)

            try:
                show(kind, text, seconds, ready)
                code = 0
            finally:
                os._exit(code)
        os._exit(0)
    os.close(w)
    os.close(log_fd)
    os.wait()  # the first child, gone at once
    with os.fdopen(r) as f:
        if not select.select([f], [], [], READY_WAIT)[0]:
            raise RuntimeError("the overlay window did not come up in time")
        line = f.readline()
    if not line.strip():
        raise RuntimeError("the overlay window failed to start (is DISPLAY right?)")
    return int(line)


def main(argv: list[str]) -> None:
    global _lock_fd
    cmd = parse(argv)
    # `docker exec` brings neither of these; the screen's X server is :0.
    os.environ.setdefault("DISPLAY", ":0")
    os.environ.setdefault("GDK_BACKEND", "x11")
    path = pid_path()
    # One call at a time: a toast and a prompt arriving together must not both
    # read the same old pid and each open a window.
    _lock_fd = os.open(lock_path(), os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(_lock_fd, fcntl.LOCK_EX)
    try:
        stop_current()
        if cmd[0] == "clear":
            path.unlink(missing_ok=True)
            return
        try:
            pid = detach(*cmd)
        except RuntimeError as e:
            path.unlink(missing_ok=True)  # it named the window we just stopped
            print(f"couchdogs-overlay: {e}", file=sys.stderr)
            sys.exit(1)
        # Temp file + rename: a second call must never read half a pid.
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(f"{pid}\n")
        tmp.replace(path)
    finally:
        os.close(_lock_fd)
        _lock_fd = -1


def show(kind: str, text: str, seconds: float, ready=lambda: None) -> None:
    """Draw the box until the time is up or SIGTERM arrives (runs in the child).

    ready() is called once the main loop runs with the window shown."""
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk

    win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
    win.set_title("couchdogs-overlay")
    win.set_decorated(False)
    win.set_accept_focus(False)  # focus stays on the app
    visual = win.get_screen().get_rgba_visual()
    if visual is not None:
        win.set_visual(visual)
    win.set_app_paintable(True)
    win.fullscreen()

    def draw(widget, cr):
        import cairo
        w, h = widget.get_allocated_width(), widget.get_allocated_height()
        cr.set_operator(cairo.OPERATOR_CLEAR)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        draw_box(cr, w, h, kind, text)
        return False

    win.connect("draw", draw)

    def tag(_widget):
        # Gamescope draws windows tagged STEAM_OVERLAY above the app. The tag
        # goes on after realize, when the window has its XID.
        xid = win.get_window().get_xid()
        subprocess.run(["xprop", "-id", str(xid), "-f", "STEAM_OVERLAY", "32c",
                        "-set", "STEAM_OVERLAY", "1"], check=False)

    win.connect("realize", tag)
    GLib.timeout_add(int(seconds * 1000), lambda: Gtk.main_quit() or False)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: Gtk.main_quit() or False)
    win.show_all()
    GLib.idle_add(lambda: ready() or False)
    Gtk.main()
    # Remove our own pid file entry (not a successor's).
    try:
        if int(pid_path().read_text().strip()) == os.getpid():
            pid_path().unlink()
    except (OSError, ValueError):
        pass


def rounded(cr, x, y, w, h, r):
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def draw_box(cr, w, h, kind, text):
    """Charcoal box at 90% opacity, warm white text, bottom right (the shell's look)."""
    scale = h / 1080
    pad, size = 28 * scale, 34 * scale
    cr.select_font_face("sans")
    cr.set_font_size(size)
    text_w = cr.text_extents(text).width
    chip_h = 40 * scale
    box_w = max(text_w + 2 * pad, 360 * scale)
    box_h = size + 2 * pad + (chip_h + 16 * scale if kind == "prompt" else 0)
    margin = 48 * scale
    x, y = w - box_w - margin, h - box_h - margin
    rounded(cr, x, y, box_w, box_h, 18 * scale)
    cr.set_source_rgba(0.13, 0.13, 0.14, 0.90)  # charcoal
    cr.fill()
    cr.set_source_rgb(0.957, 0.937, 0.902)  # #f4efe6
    cr.move_to(x + pad, y + pad + size * 0.8)
    cr.show_text(text)
    if kind == "prompt":
        cx, cy = x + pad, y + pad + size + 16 * scale
        cr.set_font_size(26 * scale)
        for key, label in (("A", "Yes"), ("B", "No")):
            cr.set_font_size(26 * scale)
            chip_w = cr.text_extents(f"{key} {label}").width + 36 * scale
            rounded(cr, cx, cy, chip_w, chip_h, chip_h / 2)
            cr.set_source_rgba(0.957, 0.937, 0.902, 0.18)
            cr.fill()
            cr.set_source_rgb(0.957, 0.937, 0.902)
            cr.move_to(cx + 18 * scale, cy + chip_h * 0.7)
            cr.show_text(f"{key} {label}")
            cx += chip_w + 16 * scale


if __name__ == "__main__":
    main(sys.argv[1:])
