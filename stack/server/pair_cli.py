#!/usr/bin/env python3
"""Pair a Moonlight device without the TV: `./couchdogs pair` runs this inside
the server container, where the pair socket is (M6b, pair_socket.hpp).

    pair_cli.py              list the devices waiting for a PIN; with exactly one
                             waiting and a terminal, ask for its PIN
    pair_cli.py PIN          send PIN to the one waiting device
    pair_cli.py ID PIN       send PIN to the device waiting under ID
    pair_cli.py --name NAME ID PIN
                             the same, and store NAME as the device's name
                             (ADR 0029: the PIN card on a TV asks what the device
                             is; a host with no TV names it here instead)
    pair_cli.py devices      list the devices that have paired (id, name)
    pair_cli.py rename ID NAME
                             rename one: any text, cleaned and cut to 32 bytes,
                             and numbered ("Phone 2") when another device has it
    pair_cli.py forget ID [--yes]
                             forget one, so it must pair again; asks first unless
                             --yes is given

The PIN is never printed or logged. Exit 0 when the request was answered (or
the list was shown), 1 when the server refused, 2 on bad usage.
"""

from __future__ import annotations

import json
import os
import socket
import sys
from pathlib import Path

SOCKET_DIR = os.environ.get("PAIR_SOCKET_DIR", "/run/couchdogs-pair")
TIMEOUT_S = 5


class PairError(Exception):
    """The server could not be reached or refused the request; the text is shown."""


def ask(request: dict, socket_path: Path) -> dict:
    """One line of JSON to the pair socket, one line back (the whole protocol)."""
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(TIMEOUT_S)
            conn.connect(str(socket_path))
            conn.sendall(json.dumps(request).encode() + b"\n")
            data = b""
            while not data.endswith(b"\n"):
                chunk = conn.recv(4096)
                if not chunk:
                    break
                data += chunk
    except OSError as error:
        raise PairError(f"cannot reach the server's pair socket ({error.strerror or error})") from None
    try:
        answer = json.loads(data)
    except ValueError:
        raise PairError("the server sent no answer") from None
    if not isinstance(answer, dict):
        raise PairError("the server sent no answer")
    return answer


def waiting(socket_path: Path) -> list[dict]:
    answer = ask({"op": "list"}, socket_path)
    if "error" in answer:
        raise PairError(str(answer["error"]))
    return list(answer.get("pending", []))


def describe(device: dict) -> str:
    return f"{device.get('id', '?')}  {device.get('name', '?')} ({device.get('address', '?')}), waiting {device.get('waiting_s', 0)} s"


def paired_devices(socket_path: Path) -> list[dict]:
    answer = ask({"op": "devices"}, socket_path)
    if "error" in answer:
        raise PairError(str(answer["error"]))
    return list(answer.get("devices", []))


def rename(socket_path: Path, device_id: str, name: str) -> None:
    answer = ask({"op": "rename", "id": device_id, "name": name}, socket_path)
    if answer.get("ok") is not True:
        raise PairError(str(answer.get("error", "the server refused the name")))


def forget(socket_path: Path, device_id: str) -> None:
    answer = ask({"op": "forget", "id": device_id}, socket_path)
    if answer.get("ok") is not True:
        raise PairError(str(answer.get("error", "the server refused")))


def describe_paired(device: dict) -> str:
    return f"{device.get('id', '?')}  {device.get('name', '?')}"


def send_pin(socket_path: Path, device_id: str, pin: str, name: str | None = None) -> None:
    request = {"op": "pin", "id": device_id, "pin": pin}
    if name:
        # The server cleans it (32 characters, unique) like the PIN card's pick.
        request["name"] = name
    answer = ask(request, socket_path)
    if answer.get("ok") is not True:
        raise PairError(str(answer.get("error", "the server refused the PIN")))


def run_command(socket_path: Path, args: list[str], yes: bool, stdin, out) -> int:
    """`devices`, `rename` and `forget`: what a host with no TV has instead of the
    TV's Settings > Devices page (ADR 0029)."""
    command = args[0]
    if command == "devices":
        if len(args) != 1:
            print("usage: pair devices", file=sys.stderr)
            return 2
        devices = paired_devices(socket_path)
        if not devices:
            print("no device has paired yet", file=out)
            return 0
        print("paired devices:", file=out)
        for device in devices:
            print("  " + describe_paired(device), file=out)
        return 0
    if command == "rename":
        if len(args) != 3:
            print("usage: pair rename ID NAME", file=sys.stderr)
            return 2
        rename(socket_path, args[1], args[2])
        print("renamed", file=out)
        return 0
    if len(args) != 2:
        print("usage: pair forget ID [--yes]", file=sys.stderr)
        return 2
    if not yes:
        out.write(f"Forget {args[1]}? It must pair again. [y/N] ")
        out.flush()
        if stdin.readline().strip().lower() not in ("y", "yes"):
            print("nothing forgotten", file=out)
            return 0
    forget(socket_path, args[1])
    print("forgotten", file=out)
    return 0


def main(argv: list[str], stdin=sys.stdin, out=sys.stdout) -> int:
    socket_path = Path(SOCKET_DIR) / "pair.sock"
    args = argv[1:]
    name = None
    yes = False
    # --name and --yes may sit anywhere: a shell on the host types them first or
    # last. The flags are read before the subcommand so `forget ID --yes` works.
    while "--name" in args:
        at = args.index("--name")
        if at + 1 >= len(args):
            print("usage: pair [--name NAME] [ID] [PIN]", file=sys.stderr)
            return 2
        name = args[at + 1]
        del args[at : at + 2]
    while "--yes" in args:
        args.remove("--yes")
        yes = True
    try:
        if args and args[0] in ("devices", "rename", "forget"):
            return run_command(socket_path, args, yes=yes, stdin=stdin, out=out)
        if len(args) > 2:
            print("usage: pair [--name NAME] [ID] [PIN]", file=sys.stderr)
            return 2
        if len(args) == 2:
            send_pin(socket_path, args[0], args[1], name)
            print("paired", file=out)
            return 0

        devices = waiting(socket_path)
        if len(args) == 1:
            if len(devices) != 1:
                raise PairError(
                    f"{len(devices)} devices are waiting; name one: pair ID PIN"
                    + "".join("\n  " + describe(d) for d in devices)
                )
            send_pin(socket_path, devices[0]["id"], args[0], name)
            print(f"paired {devices[0].get('name', 'the device')}", file=out)
            return 0

        if not devices:
            print("no device is waiting to pair (add this host in Moonlight first)", file=out)
            return 0
        print("waiting to pair:", file=out)
        for device in devices:
            print("  " + describe(device), file=out)
        if len(devices) == 1 and stdin.isatty():
            out.write("PIN shown on the device (empty to skip): ")
            out.flush()
            pin = stdin.readline().strip()
            if pin:
                send_pin(socket_path, devices[0]["id"], pin, name)
                print(f"paired {devices[0].get('name', 'the device')}", file=out)
        elif len(devices) == 1:
            print("send its PIN with: pair PIN", file=out)
        else:
            print("send a PIN with: pair ID PIN", file=out)
        return 0
    except PairError as error:
        print(f"pair: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
