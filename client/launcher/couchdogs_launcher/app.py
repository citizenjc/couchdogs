"""The launcher window: PySide6 Qt Quick on top of the pure flow.

app.py owns everything with side effects: it browses mDNS, runs Moonlight as
a child process (QProcess), saves the state file and translates pad actions
into Qt key events. Decisions live in flow.py, which is tested without Qt.
"""

import os
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Property, QProcess, QUrl, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication, QKeyEvent
from PySide6.QtQml import QQmlApplicationEngine

from . import discovery, moonlight, state
from .flow import Flow

# A stream of the Couchdogs home app, straight into the couch.
_APP = "Couchdogs"
# 3 s before connecting, cancelled by B, Esc or a click.
_COUNTDOWN_MS = 3000

_PAD_KEYS = {
    "up": Qt.Key.Key_Up,
    "down": Qt.Key.Key_Down,
    "left": Qt.Key.Key_Left,
    "right": Qt.Key.Key_Right,
    "accept": Qt.Key.Key_Return,
    "back": Qt.Key.Key_Escape,
}


def _system() -> str:
    if os.name == "nt":
        return "windows"
    if sys.platform == "darwin":
        return "darwin"
    return "linux"


_LOOKING = "Looking for Couchdogs on your network..."
_NONE_FOUND = "No Couchdogs found yet. Add one by address, or check that it is running."
_NOT_PAIRED = "Moonlight is still not paired with it. Check that the PIN was approved, then try again."
# How often the server list is asked again while it is on screen: a server
# that boots after the launcher, or Wi-Fi that comes up late, still shows up
# for a pad-only handheld that has no other way to search again.
_REBROWSE_MS = 5000


class Launcher(QObject):
    # What QML reads.
    stateChanged = Signal()
    serversChanged = Signal()
    pinChanged = Signal()
    messageChanged = Signal()
    windowVisibleChanged = Signal()
    # Results posted back from background threads.
    _serversFound = Signal(list)
    _probeFound = Signal(object)
    _resolved = Signal(int, list, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.flow = Flow()
        self._servers: list[discovery.Server] = []
        self._message = ""
        self._moonlight: list[str] | None = None
        self._window = None
        self._window_visible = True
        self._browsing = False
        # The flow state the window last showed; side effects run when it
        # changes (see _handle).
        self._shown: str | None = None
        # Bumped on every state change, so a background answer that arrives
        # after the user moved on (a cancelled countdown) is dropped.
        self._generation = 0
        # The countdown streams when both its 3 s are over and the server is
        # known to be ready (address refreshed, pairing checked).
        self._ready = False
        self._expired = False
        # Moonlight runs as a child process; the launcher keeps exactly one
        # live child at a time.
        self._child: QProcess | None = None
        self._countdown = QTimer(self)
        self._countdown.setSingleShot(True)
        self._countdown.setInterval(_COUNTDOWN_MS)
        self._countdown.timeout.connect(self._countdown_done)
        self._rebrowse = QTimer(self)
        self._rebrowse.setSingleShot(True)
        self._rebrowse.setInterval(_REBROWSE_MS)
        self._rebrowse.timeout.connect(self._browse)
        self._pad = None
        self._pad_timer = QTimer(self)
        self._pad_timer.setInterval(50)
        self._pad_timer.timeout.connect(self._poll_pad)
        self._serversFound.connect(self._on_servers_found)
        self._probeFound.connect(self._on_probe_found)
        self._resolved.connect(self._on_resolved)

    # --- properties exposed to QML ---

    @Property(str, notify=stateChanged)
    def state(self):
        return self.flow.state or ""

    @Property(str, notify=stateChanged)
    def serverName(self):
        return self.flow.server.name if self.flow.server else ""

    @Property(str, notify=pinChanged)
    def pin(self):
        return self.flow.pin

    @Property(str, notify=stateChanged)
    def reason(self):
        return self.flow.reason

    @Property(str, notify=messageChanged)
    def message(self):
        return self._message

    @Property("QVariantList", notify=serversChanged)
    def serverNames(self):
        return [server.name for server in self._servers]

    @Property(bool, notify=windowVisibleChanged)
    def windowVisible(self):
        return self._window_visible

    # --- startup and shutdown ---

    def start(self, window):
        """After the QML window exists: find Moonlight, load the saved
        server, hand the first decisions to the flow."""
        self._window = window
        try:
            from . import pad

            self._pad = pad.Pad(self._pad_action)
            self._pad_timer.start()
        except Exception as error:
            # No SDL (or no pads): the window still works with a keyboard
            # and a mouse; say so instead of failing to open at all.
            print(f"[launcher] pad unavailable: {error}", file=sys.stderr)

        saved = state.load(state.default_path())
        moonlight_argv = None
        if saved.get("moonlight") and os.path.exists(saved["moonlight"][0]):
            # A hand-picked or previously found Moonlight, also after an
            # update moved it somewhere find_moonlight does not know.
            moonlight_argv = saved["moonlight"]
        if moonlight_argv is None:
            moonlight_argv = moonlight.find_moonlight(_system())
        self._moonlight = moonlight_argv
        self._handle(self.flow.start(saved, moonlight_argv))

    def shutdown(self):
        # Quit (or the window closed) while a pair window or a check runs:
        # stop it rather than leave Moonlight running behind the launcher.
        self._stop_child()
        if self._pad is not None:
            self._pad_timer.stop()
            self._pad.close()
            self._pad = None

    # --- slots QML calls ---

    @Slot(int)
    def pickServer(self, index):
        # One pairing check at a time: a second pick while one runs would
        # answer for the wrong server.
        if self._child is not None or not (0 <= index < len(self._servers)):
            return
        if self.flow.pick(self._servers[index]) is None and self.flow.state == "picking":
            self._check_pairing()

    @Slot(str)
    def addByAddress(self, text):
        address = text.strip()
        if not address or self.flow.state != "picking" or self._child is not None:
            return
        self._set_message(f"Asking {address}...")
        threading.Thread(target=self._probe_address, args=(address,), daemon=True).start()

    @Slot(str)
    def moonlightPicked(self, path):
        if self.flow.state != "no_moonlight":
            return
        url = QUrl(path)
        local = moonlight.from_picked(url.toLocalFile() if url.isLocalFile() else path)
        if not (local and os.path.exists(local)):
            self._set_message("That file does not exist.")
            return
        self._moonlight = [local]
        self._handle(self.flow.start(state.load(state.default_path()), self._moonlight))

    @Slot()
    def back(self):
        # B or Esc: stop the countdown, or back out of pairing (the pair
        # window is closed when the screen changes, see _handle).
        self._handle(self.flow.cancel())

    @Slot()
    def reconnect(self):
        self._handle(self.flow.reconnect())

    @Slot()
    def changeServer(self):
        self._handle(self.flow.change_server())

    @Slot()
    def openMoonlight(self):
        # Stock Moonlight, unmodified: other hosts and stream settings live
        # there, not in the launcher.
        if self._moonlight:
            QProcess.startDetached(self._moonlight[0], self._moonlight[1:])

    @Slot()
    def retry(self):
        # "Try again" after a failed pair: re-check the same server, which
        # hands out a fresh PIN when it is still unpaired.
        if self.flow.state == "error" and self.flow.selected is not None:
            self._handle(self.flow.pick(self.flow.selected))
            self._check_pairing()

    @Slot()
    def quitApp(self):
        QGuiApplication.quit()

    # --- the server list ---

    def _browse(self):
        if self._browsing or self.flow.state != "picking":
            return
        self._browsing = True
        if not self._servers and self._message == "":
            self._set_message(_LOOKING)

        def work():
            try:
                servers = discovery.browse()
            except Exception as error:
                print(f"[launcher] browse failed: {error}", file=sys.stderr)
                servers = []
            self._serversFound.emit(servers)

        threading.Thread(target=work, daemon=True).start()

    def _on_servers_found(self, servers):
        self._browsing = False
        if self.flow.state != "picking":
            return
        if servers != self._servers:
            # Only on a real change: a new model moves the highlight, and a
            # pad user pressing A right then would pick the wrong server.
            self._servers = servers
            self.serversChanged.emit()
        self.flow.servers_found(servers)
        if self._message in ("", _LOOKING, _NONE_FOUND):
            self._set_message("" if servers else _NONE_FOUND)
        self._rebrowse.start()

    def _probe_address(self, address):
        self._probeFound.emit(discovery.probe(address))

    def _on_probe_found(self, server):
        if self.flow.state != "picking" or self._child is not None:
            return
        if server is None:
            self._set_message("No Couchdogs server answered at that address.")
            return
        self.flow.pick(server)
        self._check_pairing()

    # --- pairing ---

    def _check_pairing(self):
        target = self.flow.selected
        if target is None or self._moonlight is None:
            return
        self._set_message(f"Checking {target.name}...")
        self._start_moonlight(moonlight.list_cmd(self._moonlight, target.address), self._on_pick_check)

    def _on_pick_check(self, code):
        if self.flow.state != "picking":
            return
        self._set_message("")
        self._handle(self.flow.paired(moonlight.list_says_paired(code)))

    def _run_pair(self, pin):
        target = self.flow.selected
        if target is None:
            return
        self._start_moonlight(moonlight.pair_cmd(self._moonlight, target.address, pin), self._on_pair_exit)

    def _on_pair_exit(self, _code):
        # `pair` exits 0 whatever happened (moonlight.pair_cmd), so `list`
        # says whether it worked.
        if self.flow.state != "pairing" or self.flow.selected is None:
            return
        self._start_moonlight(moonlight.list_cmd(self._moonlight, self.flow.selected.address), self._on_pair_check)

    def _on_pair_check(self, code):
        if self.flow.state != "pairing":
            return
        ok = moonlight.list_says_paired(code)
        self._handle(self.flow.paired(ok, "" if ok else _NOT_PAIRED))

    # --- the countdown ---

    def _begin_countdown(self):
        """Count 3 s and, meanwhile, make sure the stream goes to the right
        place: the saved address answers as the saved server, or mDNS finds
        it again by name (a DHCP change), and Moonlight is still paired."""
        self._ready = False
        self._expired = False
        self._countdown.start()
        saved = self.flow.server
        generation = self._generation

        def work():
            server = discovery.probe(saved.address, saved.port)
            if server is not None and server.name == saved.name:
                found = [server]
            else:
                try:
                    found = discovery.browse()
                except Exception as error:
                    print(f"[launcher] browse failed: {error}", file=sys.stderr)
                    found = []
            reachable = any(s.name == saved.name for s in found)
            self._resolved.emit(generation, found, reachable)

        threading.Thread(target=work, daemon=True).start()

    def _on_resolved(self, generation, found, reachable):
        if generation != self._generation or self.flow.state != "countdown":
            return
        self.flow.servers_found(found)
        self._save_state()
        self.stateChanged.emit()
        if not reachable:
            # Off, or not on this network: no pairing check (Moonlight's
            # `list` would search for 30 s and then read as "not paired").
            # Moonlight tries and says why; its exit brings back Reconnect.
            self._set_ready()
            return
        self._start_moonlight(moonlight.list_cmd(self._moonlight, self.flow.server.address), self._on_countdown_check)

    def _on_countdown_check(self, code):
        if self.flow.state != "countdown":
            return
        if moonlight.list_says_paired(code):
            self._set_ready()
        else:
            # Unpaired since the last run (removed on the server): pair
            # again instead of streaming into Moonlight's error.
            self._handle(self.flow.paired(False))

    def _set_ready(self):
        self._ready = True
        if self._expired:
            self._handle(self.flow.countdown_done())

    def _countdown_done(self):
        if not self._ready:
            # Still checking: stream as soon as the check says so.
            self._expired = True
            return
        self._handle(self.flow.countdown_done())

    # --- Moonlight as a child process ---

    def _start_moonlight(self, argv, on_exit):
        """Start Moonlight with `argv`; `on_exit(code)` runs once when it
        ends, with -1 for a crash. A child stopped by _stop_child never
        reports."""
        self._stop_child()
        process = QProcess(self)
        # Moonlight's output (its log, the app list) goes where the
        # launcher's goes: nothing here reads it, and a pipe nobody reads
        # would grow over a long stream.
        process.setProcessChannelMode(QProcess.ProcessChannelMode.ForwardedChannels)

        def finished(code, status):
            process.deleteLater()
            if self._child is not process:
                return
            self._child = None
            # Qt's exit code is only meaningful for a normal exit.
            on_exit(code if status == QProcess.ExitStatus.NormalExit else -1)

        def errored(error):
            # FailedToStart never emits finished. Moonlight was found at
            # startup, so it was removed or moved since: say so with the
            # "Install Moonlight first" screen, never a hidden window waiting
            # on a stream that did not start.
            if error != QProcess.ProcessError.FailedToStart or self._child is not process:
                return
            process.deleteLater()
            self._child = None
            print(f"[launcher] could not start {argv[0]}: {process.errorString()}", file=sys.stderr)
            self._moonlight = None
            self._handle(self.flow.start({}, None))

        process.finished.connect(finished)
        process.errorOccurred.connect(errored)
        self._child = process
        process.start(argv[0], argv[1:])

    def _stop_child(self):
        process, self._child = self._child, None
        if process is not None:
            # No longer self._child, so its finished is ignored.
            process.kill()

    def _run_stream(self):
        target = self.flow.server
        if target is None:
            return
        self._start_moonlight(moonlight.stream_cmd(self._moonlight, target.address, _APP), self._on_stream_exit)

    def _on_stream_exit(self, code):
        self._handle(self.flow.stream_ended(code))

    # --- the flow drives; this is the single dispatch point ---

    def _handle(self, command):
        now = self.flow.state
        if now != self._shown:
            before, self._shown = self._shown, now
            self._generation += 1
            # A child belongs to the screen that started it: leaving the
            # screen (B on the PIN screen, a cancelled countdown) stops it, so
            # a pair window left open cannot answer into a later screen.
            self._stop_child()
            if before == "countdown":
                self._countdown.stop()
            if before == "picking":
                self._rebrowse.stop()
            # Hidden only while Moonlight streams; any way out of streaming
            # (its exit, a failed start) shows the window again.
            self._set_window_visible(now != "streaming")
            if now == "countdown":
                self._save_state()
                self._begin_countdown()
            elif now == "picking":
                self._set_message("")
                self._browse()
        self.stateChanged.emit()
        self.pinChanged.emit()
        print(f"[launcher] state: {self.flow.state}", file=sys.stderr)
        # After the screen changed, so the PIN is on screen before Moonlight's
        # pair starts.
        if command is not None:
            kind = command[0]
            if kind == "pair":
                self._run_pair(command[1])
            elif kind == "stream":
                self._run_stream()

    def _save_state(self):
        server = self.flow.server
        if server is None or self._moonlight is None:
            return
        state.save(
            state.default_path(),
            {"server_name": server.name, "address": server.address, "moonlight": self._moonlight},
        )

    # --- pad to keys ---

    def _pad_action(self, action):
        # The pad is arrows / Enter / Esc: one navigation code path shared
        # with the keyboard, so every action is reachable by all three. While
        # Moonlight streams the pad is the game's, not the hidden window's.
        if self._window is None or self.flow.state == "streaming":
            return
        key = _PAD_KEYS.get(action)
        if key is None:
            return
        QCoreApplication.postEvent(self._window, QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))

    def _poll_pad(self):
        if self._pad is not None:
            self._pad.poll()

    # --- small helpers ---

    def _set_message(self, text):
        if self._message != text:
            self._message = text
            self.messageChanged.emit()

    def _set_window_visible(self, visible):
        if self._window_visible != visible:
            self._window_visible = visible
            self.windowVisibleChanged.emit()


def main() -> int:
    app = QGuiApplication(sys.argv)
    app.setApplicationName(_APP)
    engine = QQmlApplicationEngine()
    launcher = Launcher()
    engine.rootContext().setContextProperty("launcher", launcher)
    qml = Path(__file__).parent / "ui" / "Main.qml"
    engine.load(QUrl.fromLocalFile(str(qml)))
    if not engine.rootObjects():
        print("[launcher] could not load the window", file=sys.stderr)
        return 1
    app.aboutToQuit.connect(launcher.shutdown)
    launcher.start(engine.rootObjects()[0])
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
