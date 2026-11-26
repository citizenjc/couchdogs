"""The host's Bluetooth LE side of voice typing: ATVV over BlueZ.

The remote's mic is a GATT service (Google's Android TV Voice protocol, ATVV).
BlueZ owns the adapter and the GATT objects, so this module only talks to
bluetoothd over the host's system D-Bus socket (mounted read-only at
/run/host-dbus, as the runner's Bluetooth does): it finds connected devices
that carry the service, subscribes to the audio and control characteristics,
writes GET_CAPS on the command characteristic once per connection, and hands
the bytes to the ATVV state machine. It never decodes or logs audio.

The D-Bus client is jeepney (pure Python, MIT), the same part the runner uses.
Calls and signals use two connections: the signal connection has to sit in
`receive` while the call connection waits for a reply, and a blocking
connection drops messages that are not its own reply.
"""

import threading
import time

from atvv import AUDIO, CONTROL, GET_CAPS, SERVICE, TX

BLUEZ = "org.bluez"
DEVICE = "org.bluez.Device1"
GATT_SERVICE = "org.bluez.GattService1"
CHARACTERISTIC = "org.bluez.GattCharacteristic1"
CHARACTERISTIC_IFACE = CHARACTERISTIC
OM = "org.freedesktop.DBus.ObjectManager"
PROPERTIES = "org.freedesktop.DBus.Properties"

CHARACTERISTICS = {TX: "tx", AUDIO: "audio", CONTROL: "control"}
SCAN_SECONDS = 2.0
RECONNECT_SECONDS = 30.0
NOTIFY_ERRORS = ("org.bluez.Error.InProgress", "org.bluez.Error.AlreadyExists")


class BusError(Exception):
    """A D-Bus call failed. `name` is the D-Bus error name, when there is one."""

    def __init__(self, text: str, name: str = ""):
        super().__init__(text)
        self.name = name


class JeepneyBus:
    """One blocking connection to the system bus; callers hold their own lock."""

    def __init__(self):
        from jeepney.io.blocking import open_dbus_connection
        try:
            self.conn = open_dbus_connection(bus="SYSTEM")
        except Exception as e:  # no socket, refused, auth
            raise BusError(f"no system bus ({e.__class__.__name__})") from None

    def call(self, path: str, interface: str, method: str, signature: str = "",
             body: tuple = (), timeout: float = 5.0):
        from jeepney import DBusAddress, new_method_call
        from jeepney.wrappers import DBusErrorResponse
        address = DBusAddress(path, bus_name=BLUEZ, interface=interface)
        try:
            reply = self.conn.send_and_get_reply(new_method_call(address, method, signature, body),
                                                 timeout=timeout)
        except DBusErrorResponse as e:
            raise BusError(f"{e.name}: {e.data[0] if e.data else ''}".strip(), e.name) from None
        except TimeoutError:
            raise BusError(f"{method} timed out", "timeout") from None
        except Exception as e:  # the socket went away
            raise BusError(f"{method} failed ({e.__class__.__name__})", "gone") from None
        return reply.body

    def add_match(self, rule) -> None:
        from jeepney.bus_messages import message_bus
        self.conn.send_and_get_reply(message_bus.AddMatch(rule), timeout=5.0)

    def receive(self, timeout: float):
        return self.conn.receive(timeout=timeout)

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass


def _value(props: dict, key: str, default=None):
    """A property's value: jeepney gives a variant as (signature, value)."""
    item = props.get(key)
    if isinstance(item, tuple) and len(item) == 2:
        return item[1]
    return default if item is None else item


def _device_of(path: str, objects: dict) -> str | None:
    """The Device1 path a GATT service or characteristic hangs under."""
    while path and path != "/":
        if DEVICE in objects.get(path, {}):
            return path
        path = path.rsplit("/", 1)[0]
    return None


def _gatt(objects: dict, path: str, interface: str) -> dict:
    return objects.get(path, {}).get(interface, {})


def chars_for(objects: dict) -> dict[str, dict[str, tuple[str, dict]]]:
    """{device path: {kind: (characteristic path, properties)}} for every
    connected device whose service has all three ATVV characteristics."""
    devices = {path: ifaces[DEVICE] for path, ifaces in objects.items() if DEVICE in ifaces}
    services = {path for path, ifaces in objects.items() if GATT_SERVICE in ifaces}
    found: dict[str, dict[str, tuple[str, dict]]] = {}
    for service_path in services:
        service = _gatt(objects, service_path, GATT_SERVICE)
        if str(_value(service, "UUID", "")).lower() != SERVICE.lower():
            continue
        device = _device_of(service_path, objects)
        if device is None or not _value(devices[device], "Connected", False):
            continue
        chars: dict[str, tuple[str, dict]] = {}
        for char_path, ifaces in objects.items():
            props = ifaces.get(CHARACTERISTIC)
            if props is None or _value(props, "Service") != service_path:
                continue
            kind = CHARACTERISTICS.get(str(_value(props, "UUID", "")).lower())
            if kind is not None:
                chars[kind] = (char_path, props)
        if {"tx", "audio", "control"} <= set(chars):
            found[device] = chars
    return found


class Bluez:
    """Finds ATVV remotes and feeds their bytes to the callbacks.

    `write(remote, data)` writes on that remote's TX characteristic; the
    callbacks receive control and audio bytes, and `gone` when its link or
    service disappears. The service's D-Bus calls may run from any thread, so
    `write` and the connection setup share a lock.
    """

    def __init__(self, on_control, on_audio, on_gone, log):
        self._on_control = on_control
        self._on_audio = on_audio
        self._on_gone = on_gone
        self._log = log
        self._lock = threading.Lock()
        self._call = None
        self._signal = None
        self._ready: set[str] = set()
        self._tx: dict[str, str] = {}
        self._chars: dict[str, tuple[str, str]] = {}  # char path -> (remote, kind)

    # --- the thread -------------------------------------------------------------

    def forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self._serve(stop)
            except Exception as e:  # no bus, bluetoothd gone: try again
                self._log(f"bluetooth: {e.__class__.__name__}: {e}")
            self._drop()
            stop.wait(RECONNECT_SECONDS)

    def _serve(self, stop: threading.Event) -> None:
        from jeepney import MatchRule
        self._call = JeepneyBus()
        self._signal = JeepneyBus()
        for rule in (
            MatchRule(type="signal", sender=BLUEZ, interface=PROPERTIES,
                      member="PropertiesChanged", path_namespace="/org/bluez"),
            MatchRule(type="signal", sender=BLUEZ, interface=OM,
                      member="InterfacesRemoved", path="/"),
        ):
            self._signal.add_match(rule)
        next_scan = 0.0
        while not stop.is_set():
            now = time.monotonic()
            if now >= next_scan:
                self._refresh()
                next_scan = now + SCAN_SECONDS
            try:
                message = self._signal.receive(timeout=0.2)
            except TimeoutError:
                continue
            self._handle(message)

    def _drop(self) -> None:
        """The bus went: every subscription went with it, and a session whose
        remote we lost must end rather than keep the one-at-a-time lock."""
        with self._lock:
            gone = list(self._ready)
            self._ready.clear()
            self._tx.clear()
            self._chars.clear()
        for remote in gone:
            self._gone(remote)
        for bus in (self._call, self._signal):
            if bus is not None:
                bus.close()
        self._call = self._signal = None

    # --- BlueZ ------------------------------------------------------------------

    def _refresh(self) -> None:
        objects = self._call.call("/", OM, "GetManagedObjects")[0]
        found = chars_for(objects)
        new_tx = {remote: chars["tx"][0] for remote, chars in found.items()}
        new_chars = {}
        for remote, chars in found.items():
            for kind, (path, _props) in chars.items():
                new_chars[path] = (remote, kind)
        old_ready = set()
        with self._lock:
            old_ready = self._ready & set(found)
            self._tx = new_tx
            self._chars = new_chars
        for remote in self._ready - set(found):
            # It disconnected (or left BlueZ): its session must end.
            with self._lock:
                self._ready.discard(remote)
            self._gone(remote)
        for remote in found:
            if remote in old_ready:
                continue
            if self._start(remote, found[remote]):
                with self._lock:
                    self._ready.add(remote)

    def _start(self, remote: str, chars: dict) -> bool:
        """Subscribe and ask for the capabilities once. False means a call
        failed: the next scan tries again rather than leaving the remote
        marked ready with no notifications."""
        ok = True
        for kind in ("audio", "control"):
            path = chars[kind][0]
            try:
                self._call.call(path, CHARACTERISTIC, "StartNotify")
            except BusError as e:
                if e.name not in NOTIFY_ERRORS:
                    self._log(f"bluetooth: notify {kind} failed ({e.name or e})")
                    ok = False
        tx = chars["tx"][0]
        try:
            self._call.call(tx, CHARACTERISTIC, "WriteValue", "aya{sv}",
                            (GET_CAPS, {"type": ("s", "command")}))
        except BusError as e:
            self._log(f"bluetooth: GET_CAPS failed ({e.name or e})")
            ok = False
        return ok

    def write(self, remote: str, data: bytes) -> None:
        """Write on that remote's TX characteristic: MIC_OPEN, MIC_CLOSE or
        GET_CAPS. A remote BlueZ already dropped is simply skipped."""
        with self._lock:
            path = self._tx.get(remote)
        if path is None:
            return
        with self._lock:
            self._call.call(path, CHARACTERISTIC, "WriteValue", "aya{sv}",
                            (bytes(data), {"type": ("s", "command")}))

    def _handle(self, message) -> None:
        from jeepney import HeaderFields, MessageType
        if message.header.message_type != MessageType.signal:
            return
        fields = message.header.fields
        member = fields.get(HeaderFields.member, "")
        path = fields.get(HeaderFields.path, "")
        if member == "PropertiesChanged":
            interface = message.body[0] if message.body else ""
            changed = message.body[1] if len(message.body) > 1 else {}
            if interface == DEVICE:
                if path in self._ready and "Connected" in changed and not _value(changed, "Connected", True):
                    with self._lock:
                        self._ready.discard(path)
                    self._gone(path)
            elif interface == CHARACTERISTIC and "Value" in changed:
                with self._lock:
                    known = self._chars.get(path)
                if known is None:
                    return
                remote, kind = known
                data = _value(changed, "Value", b"")
                if not isinstance(data, bytes):
                    return
                try:
                    if kind == "control":
                        self._on_control(remote, data)
                    elif kind == "audio":
                        self._on_audio(remote, data)
                except Exception as e:  # the session must not end the bus thread
                    self._log(f"bluetooth: {kind} failed ({e.__class__.__name__})")
        elif member == "InterfacesRemoved":
            removed = message.body[0] if message.body else ""
            interfaces = message.body[1] if len(message.body) > 1 else ()
            if DEVICE in interfaces and removed in self._ready:
                with self._lock:
                    self._ready.discard(removed)
                self._gone(removed)
            elif GATT_SERVICE in interfaces or CHARACTERISTIC in interfaces:
                with self._lock:
                    self._chars.pop(removed, None)

    def _gone(self, remote: str) -> None:
        try:
            self._on_gone(remote)
        except Exception as e:  # never end the bus thread
            self._log(f"bluetooth: gone failed ({e.__class__.__name__})")
