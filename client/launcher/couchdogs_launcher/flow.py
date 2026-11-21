"""The launcher's connect flow, as a pure state machine.

No Qt, no subprocess: every event method returns the next Moonlight command
to run (``("pair", pin)``, ``("stream",)``) or None, and app.py runs it. That
keeps the whole flow testable without a window.

States and how they are reached:

    no_moonlight  start(): Moonlight not installed or its path gone
    picking       start(): no saved server; or "Change server"; or B on a
                  later screen backs out to the server list
    pairing       a server is picked and not paired: run ``pair --pin``
    countdown     saved and paired (or just paired): "Opening Couchdogs on
                  <name>", 3 s, cancellable
    streaming     the countdown finished: run ``stream``
    after_stream  the stream ended, any exit code: Reconnect / Change server
                  / Open Moonlight / Quit. Nothing runs by itself here, so a
                  stream that fails at once cannot loop.
    error         a pair attempt failed: the reason and Try again.

app.py checks pairing itself (Moonlight's ``list``, read with
``moonlight.list_says_paired``) and reports through ``paired(ok, reason)``:
for a picked server, for the saved one during the countdown, and after the
pair command (whose own exit status says nothing, so ``list`` is asked again).
"""

from . import discovery, moonlight
from .discovery import Server


class Flow:
    def __init__(self) -> None:
        self.state: str | None = None
        # The server being connected to (saved on start, chosen on pick) and
        # the last one the user picked (for Try again).
        self.server: Server | None = None
        self.selected: Server | None = None
        self.servers: list[Server] = []
        self.pin: str = ""
        self.reason: str = ""

    def start(self, saved: dict, moonlight_argv: list[str] | None) -> tuple | None:
        self.state = None
        self.server = None
        self.selected = None
        self.servers = []
        self.pin = ""
        self.reason = ""
        if moonlight_argv is None:
            self.state = "no_moonlight"
            return None
        if saved:
            self.server = Server(name=saved["server_name"], address=saved["address"], port=47989)
            # app.py is expected to confirm pairing during the countdown
            # window; an unpaired server is reported with paired(False).
            self.state = "countdown"
            return None
        self.state = "picking"
        return None

    def servers_found(self, servers: list[Server]) -> tuple | None:
        if self.state == "picking":
            self.servers = servers
            return None
        if self.state == "countdown" and self.server is not None:
            # The saved server's address can have changed (DHCP); mDNS found
            # it again by name, so keep the fresh address instead of failing.
            self.server = discovery.refresh_address(self.server, servers)
            return None
        return None

    def pick(self, server: Server) -> tuple | None:
        if self.state == "picking":
            self.selected = server
            return None
        if self.state == "error":
            # "Try again" restarts from the same server: back to the pairing
            # check, which will hand out a fresh PIN if it fails again.
            self.selected = server
            self.reason = ""
            self.state = "picking"
            return None
        return None

    def paired(self, ok: bool, reason: str = "") -> tuple | None:
        if self.state == "picking" and self.selected is not None:
            if ok:
                self.server = self.selected
                self.state = "countdown"
                return None
            self.pin = moonlight.new_pin()
            self.state = "pairing"
            return ("pair", self.pin)
        if self.state == "countdown" and not ok:
            # The startup pairing check found the saved server unpaired:
            # stop counting down and pair first.
            self.selected = self.server
            self.pin = moonlight.new_pin()
            self.state = "pairing"
            return ("pair", self.pin)
        if self.state == "pairing":
            if ok:
                self.server = self.selected
                self.state = "countdown"
                return None
            self.reason = reason
            self.state = "error"
            return None
        return None

    def countdown_done(self) -> tuple | None:
        if self.state == "countdown":
            self.state = "streaming"
            return ("stream",)
        return None

    def cancel(self) -> tuple | None:
        if self.state == "countdown":
            # B, Esc or a click during the countdown: stop, do not connect.
            self.state = "after_stream"
            return None
        if self.state in ("pairing", "error"):
            # B backs out of pairing to the server list.
            self.state = "picking"
            return None
        return None

    def stream_ended(self, code: int) -> tuple | None:
        # Any exit code, success or failure: back to the window with
        # Reconnect. Never reconnect here; a stream that fails at once
        # must not loop.
        if self.state == "streaming":
            self.state = "after_stream"
            return None
        return None

    def reconnect(self) -> tuple | None:
        if self.state == "after_stream":
            self.state = "countdown"
            return None
        return None

    def change_server(self) -> tuple | None:
        if self.state == "after_stream":
            self.state = "picking"
            return None
        return None
