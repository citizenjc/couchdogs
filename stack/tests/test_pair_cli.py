"""`./couchdogs pair`'s client (stack/server/pair_cli.py) against a fake pair
socket that speaks the server's line-JSON protocol (pair_socket.hpp)."""

import io
import json
import socket
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from conftest import STACK

sys.path.insert(0, str(STACK / "server"))

import pair_cli


class FakePairSocket:
    """Answers like the server: list the waiting devices, take a PIN by id."""

    def __init__(self, path: Path, pending: list[dict], paired: list[dict] | None = None):
        self.pending = pending
        # The devices that already paired (ADR 0029's `devices`, `rename`,
        # `forget`), which the TV's Settings > Devices page reads too.
        self.paired = paired if paired is not None else []
        self.requests: list[dict] = []
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(str(path))
        self.sock.listen()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                data = b""
                while not data.endswith(b"\n"):
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                request = json.loads(data)
                self.requests.append(request)
                if request["op"] == "list":
                    answer = {"pending": self.pending}
                elif request["op"] == "devices":
                    answer = {"devices": list(self.paired)}
                elif request["op"] in ("rename", "forget"):
                    known = [d for d in self.paired if d["id"] == request["id"]]
                    if not known:
                        answer = {"error": "no such device"}
                    elif request["op"] == "rename":
                        known[0]["name"] = request["name"]
                        answer = {"ok": True}
                    else:
                        self.paired.remove(known[0])
                        answer = {"ok": True}
                elif not any(d["id"] == request["id"] for d in self.pending):
                    answer = {"error": "no longer waiting"}
                elif len(request["pin"]) != 4 or not request["pin"].isdigit():
                    answer = {"error": "the PIN must be 4 digits"}
                else:
                    answer = {"ok": True}
                conn.sendall(json.dumps(answer).encode() + b"\n")

    def close(self):
        self.sock.close()


HANDHELD = {"id": "a1b2c3d4", "name": "Device at 10.0.0.7", "address": "10.0.0.7", "waiting_s": 12}
PHONE = {"id": "0f0f0f0f", "name": "phone", "address": "10.0.0.9", "waiting_s": 3}


@pytest.fixture
def server(monkeypatch):
    # AF_UNIX paths are capped near 108 bytes: pytest's tmp_path can be longer.
    directory = Path(tempfile.mkdtemp(prefix="pair"))
    monkeypatch.setattr(pair_cli, "SOCKET_DIR", str(directory))
    fakes = []

    def start(pending, paired=None):
        fake = FakePairSocket(directory / "pair.sock", pending, paired)
        fakes.append(fake)
        return fake

    yield start
    for fake in fakes:
        fake.close()


class Tty(io.StringIO):
    def isatty(self):
        return True


def run(args, stdin=None):
    out = io.StringIO()
    code = pair_cli.main(["pair", *args], stdin=stdin or io.StringIO(), out=out)
    return code, out.getvalue()


def test_lists_nothing_waiting(server):
    server([])
    code, out = run([])
    assert code == 0
    assert "no device is waiting" in out


def test_lists_waiting_devices_with_ids(server):
    server([HANDHELD, PHONE])
    code, out = run([])
    assert code == 0
    assert "a1b2c3d4" in out and "Device at 10.0.0.7" in out
    assert "0f0f0f0f" in out and "pair ID PIN" in out


def test_pin_alone_goes_to_the_one_waiting_device(server):
    fake = server([HANDHELD])
    code, out = run(["1234"])
    assert code == 0
    assert fake.requests[-1] == {"op": "pin", "id": "a1b2c3d4", "pin": "1234"}
    assert "paired" in out


def test_pin_alone_with_two_waiting_is_refused(server, capsys):
    fake = server([HANDHELD, PHONE])
    code, _ = run(["1234"])
    assert code == 1
    # Never guess which device a PIN is for: that was M6b's PIN swap bug.
    assert all(r["op"] == "list" for r in fake.requests)
    assert "pair ID PIN" in capsys.readouterr().err


def test_id_and_pin(server):
    fake = server([HANDHELD, PHONE])
    code, _ = run(["0f0f0f0f", "4321"])
    assert code == 0
    assert fake.requests[-1] == {"op": "pin", "id": "0f0f0f0f", "pin": "4321"}


def test_refused_pin_shows_the_server_text(server, capsys):
    server([HANDHELD])
    code, _ = run(["a1b2c3d4", "12"])
    assert code == 1
    assert "the PIN must be 4 digits" in capsys.readouterr().err


def test_asks_for_the_pin_on_a_terminal(server):
    fake = server([HANDHELD])
    code, out = run([], stdin=Tty("5678\n"))
    assert code == 0
    assert fake.requests[-1] == {"op": "pin", "id": "a1b2c3d4", "pin": "5678"}
    # The PIN is a secret for the length of the pairing: never echoed back.
    assert "5678" not in out


def test_no_server(server, capsys):
    code, _ = run([])
    assert code == 1
    assert "pair socket" in capsys.readouterr().err


def test_too_many_arguments():
    code, _ = run(["a", "b", "c"])
    assert code == 2


def test_a_name_travels_with_the_pin(server):
    # ADR 0029: a host with no TV names the device here, where the TV's PIN card
    # would ask what it is. The server cleans and numbers it.
    fake = server([HANDHELD])
    code, _ = run(["--name", "Handheld", "a1b2c3d4", "1234"])
    assert code == 0
    assert fake.requests[-1] == {"op": "pin", "id": "a1b2c3d4", "pin": "1234",
                                 "name": "Handheld"}


def test_a_name_with_the_prompt_on_a_terminal(server):
    fake = server([PHONE])
    code, _ = run(["--name", "Phone"], stdin=Tty("5678\n"))
    assert code == 0
    assert fake.requests[-1] == {"op": "pin", "id": "0f0f0f0f", "pin": "5678",
                                 "name": "Phone"}


def test_a_name_without_a_value_is_bad_usage():
    code, _ = run(["a1b2c3d4", "1234", "--name"])
    assert code == 2


# --- devices, rename and forget (ADR 0029) -----------------------------------

HANDHELD_PAIRED = {"id": "d0123456789ab", "name": "Handheld"}
PHONE_PAIRED = {"id": "d000000000001", "name": "Phone"}


def test_devices_lists_what_has_paired(server):
    fake = server([], [HANDHELD_PAIRED, PHONE_PAIRED])
    code, out = run(["devices"])
    assert code == 0
    assert "d0123456789ab  Handheld" in out and "d000000000001  Phone" in out
    assert fake.requests == [{"op": "devices"}]


def test_devices_says_when_nothing_has_paired(server):
    fake = server([], [])
    code, out = run(["devices"])
    assert code == 0
    assert "no device has paired yet" in out
    assert fake.requests == [{"op": "devices"}]


def test_rename_sends_the_name(server):
    fake = server([], [HANDHELD_PAIRED])
    code, out = run(["rename", "d0123456789ab", "Phone"])
    assert code == 0
    assert fake.requests[-1] == {"op": "rename", "id": "d0123456789ab", "name": "Phone"}
    assert "renamed" in out
    assert fake.paired[0]["name"] == "Phone"


def test_a_rename_the_server_refuses_says_so(server, capsys):
    server([], [])
    code, _ = run(["rename", "d0123456789ab", "Phone"])
    assert code == 1
    assert "no such device" in capsys.readouterr().err


def test_forget_asks_first_and_a_no_forgets_nothing(server):
    fake = server([], [PHONE_PAIRED])
    code, out = run(["forget", "d000000000001"], stdin=Tty("n\n"))
    assert code == 0
    assert "nothing forgotten" in out
    # Only the question reached the socket, if anything: no forget at all.
    assert all(request["op"] != "forget" for request in fake.requests)
    assert fake.paired == [PHONE_PAIRED]


def test_forget_yes_does_it(server):
    fake = server([], [PHONE_PAIRED])
    code, out = run(["forget", "d000000000001"], stdin=Tty("y\n"))
    assert code == 0
    assert fake.requests[-1] == {"op": "forget", "id": "d000000000001"}
    assert "forgotten" in out
    assert fake.paired == []


def test_forget_with_yes_does_not_ask(server):
    fake = server([], [PHONE_PAIRED])
    code, out = run(["forget", "d000000000001", "--yes"])
    assert code == 0
    assert "Forget" not in out
    assert fake.paired == []


@pytest.mark.parametrize("args", [["rename"], ["rename", "d1"], ["forget"],
                                  ["devices", "extra"], ["forget", "d1", "d2"]])
def test_the_new_commands_refuse_bad_usage(server, args):
    fake = server([], [HANDHELD_PAIRED])
    code, _ = run(args)
    assert code == 2
    assert fake.requests == []
