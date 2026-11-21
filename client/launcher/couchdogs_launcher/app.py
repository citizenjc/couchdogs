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

    def __init__(self, parent=None):
        super().__init__(parent)
        self.flow = Flow()
        self._servers: list[discovery.Server] = []
        self._message = ""
        self._moonlight: list[str] | None = None
        self._window = None
        self._window_visible = True
        self._browsing = False
        # Moonlight runs as a child process; the launcher keeps exactly one
        # live child at a time.
        self._child: QProcess | None = None
        self._countdown = QTimer(self)
        self._countdown.setSingleShot(True)
        self._countdown.setInterval(_COUNTDOWN_MS)
        self._countdown.timeout.connect(self._countdown_done)
        self._pad = None
        self._pad_timer = QTimer(self)
        self._pad_timer.setInterval(50)
        self._pad_timer.timeout.connect(self._poll_pad)
        self._serversFound.connect(self._on_servers_found)
        self._probeFound.connect(self._on_probe_found)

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

    # --- startup ---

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
        if self.flow.state == "picking":
            self._browse()
        if self.flow.state == "countdown":
            self._start_countdown()
            self._refresh_saved()

    # --- slots QML calls ---

    @Slot(int)
    def pickServer(self, index):
        if not (0 <= index < len(self._servers)):
            return
        if self.flow.pick(self._servers[index]) is None and self.flow.state == "picking":
            self._set_message("")
            self._check_pairing()

    @Slot(str)
    def addByAddress(self, text):
        address = text.strip()
        if not address or self.flow.state != "picking":
            return
        self._set_message(f"Asking {address}...")
        threading.Thread(target=self._probe_address, args=(address,), daemon=True).start()

    @Slot(str)
    def moonlightPicked(self, path):
        url = QUrl(path)
        local = url.toLocalFile() if url.isLocalFile() else path
        if not (local and os.path.exists(local)):
            self._set_message("That file does not exist.")
            return
        self._moonlight = [local]
        saved = state.load(state.default_path())
        self._handle(self.flow.start(saved, self._moonlight))
        if self.flow.state == "countdown":
            self._start_countdown()
            self._refresh_saved()
        if self.flow.state == "picking":
            self._browse()

    @Slot()
    def back(self):
        # B or Esc: stop the countdown, or back out of pairing.
        if self.flow.state == "countdown":
            self._countdown.stop()
        self._handle(self.flow.cancel())

    @Slot()
    def reconnect(self):
        self._handle(self.flow.reconnect())
        if self.flow.state == "countdown":
            self._start_countdown()
            # The address can have changed since the last stream.
            self._browse()

    @Slot()
    def changeServer(self):
        self._handle(self.flow.change_server())
        if self.flow.state == "picking":
            self._browse()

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
            self._set_message("")
            self._check_pairing()

    @Slot()
    def quitApp(self):
        QGuiApplication.quit()

    # --- background work ---

    def _browse(self):
        if self._browsing:
            return
        self._browsing = True
        if self.flow.state == "picking":
            self._set_message("Looking for Couchdogs on your network...")

        def work():
            try:
                servers = discovery.browse()
            except Exception as error:
                print(f"[launcher] browse failed: {error}", file=sys.stderr)
                servers = []
            self._serversFound.emit(servers)

        threading.Thread(target=work, daemon=True).start()

    def _probe_address(self, address):
        self._probeFound.emit(discovery.probe(address))

    def _on_servers_found(self, servers):
        self._browsing = False
        self._servers = servers
        self.serversChanged.emit()
        self._handle(self.flow.servers_found(servers))
        if self.flow.state == "picking":
            if servers:
                self._set_message("")
            else:
                self._set_message("No Couchdogs found yet. Add one by address, or check that it is running.")

    def _on_probe_found(self, server):
        if server is None:
            self._set_message("No Couchdogs server answered at that address.")
            return
        if self.flow.state != "picking":
            return
        self._set_message("")
        self.flow.pick(server)
        self._check_pairing()

    def _refresh_saved(self):
        # mDNS: the saved server's address can have changed since the last
        # run (DHCP); the flow keeps the fresh one when it announces again.
        self._browse()

    def _check_pairing(self):
        target = self.flow.selected or self.flow.server
        if target is None or self._moonlight is None:
            return
        argv = moonlight.list_cmd(self._moonlight, target.address)
        self._child = self._start_moonlight(argv, self._on_pair_check_exit)

    def _on_pair_check_exit(self, code, _status):
        self._handle(self.flow.paired(code == 0))
        self._save_state()

    # --- Moonlight as a child process ---

    def _start_moonlight(self, argv, on_exit) -> QProcess:
        process = QProcess(self)
        process.finished.connect(on_exit)
        process.start(argv[0], argv[1:])
        return process

    def _run_pair(self, pin):
        target = self.flow.selected or self.flow.server
        if target is None:
            return
        argv = moonlight.pair_cmd(self._moonlight, target.address, pin)
        process = QProcess(self)

        def on_exit(code, _status):
            reason = bytes(process.readAllStandardError()).decode("utf-8", "replace").strip()
            self._handle(self.flow.paired(code == 0, reason))
            self._save_state()

        process.finished.connect(on_exit)
        process.start(argv[0], argv[1:])
        self._child = process

    def _run_stream(self):
        target = self.flow.server
        if target is None:
            return
        argv = moonlight.stream_cmd(self._moonlight, target.address, _APP)
        self._set_window_visible(False)
        self._child = self._start_moonlight(argv, self._on_stream_exit)

    def _on_stream_exit(self, code, _status):
        self._set_window_visible(True)
        self._handle(self.flow.stream_ended(code))

    # --- the flow drives; this is the single dispatch point ---

    def _handle(self, command):
        if command is not None:
            kind = command[0]
            if kind == "pair":
                self._run_pair(command[1])
            elif kind == "stream":
                self._run_stream()
        self.stateChanged.emit()
        self.pinChanged.emit()
        print(f"[launcher] state: {self.flow.state}", file=sys.stderr)
        if self.flow.state == "countdown":
            self._save_state()

    def _countdown_done(self):
        self._handle(self.flow.countdown_done())

    def _start_countdown(self):
        self._countdown.start()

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
        # with the keyboard, so every action is reachable by all three.
        if self._window is None:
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
    launcher.start(engine.rootObjects()[0])
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
