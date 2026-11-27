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
connection drops messages that are not its own reply. One lock serialises
every use of each connection. The maps the signal handler reads have a lock of
their own, so a D-Bus call never makes a signal wait and the other way round.
"""

import threading
import time

from atvv import AUDIO, CONTROL, GET_CAPS, SERVICE, TX

BLUEZ = "org.bluez"
DEVICE = "org.bluez.Device1"
GATT_SERVICE = "org.bluez.GattService1"
CHARACTERISTIC = "org.bluez.GattCharacteristic1"
OM = "org.freedesktop.DBus.ObjectManager"
PROPERTIES = "org.freedesktop.DBus.Properties"

CHARACTERISTICS = {TX: "tx", AUDIO: "audio", CONTROL: "control"}
SCAN_SECONDS = 2.0
FIRST_WAIT = 2.0
MAX_WAIT = 30.0
NOTIFY_ERRORS = ("org.bluez.Error.InProgress", "org.bluez.Error.AlreadyExists")
# D-Bus codes, kept as numbers so the pure signal handling needs no jeepney
# import: message type 4 is a signal (1 is a method call), and header fields 1
# and 3 are path and member. jeepney's HeaderFields compare equal to these
# ints, but its MessageType is a plain Enum that never does, hence `.value`.
SIGNAL = 4
FIELD_PATH = 1
FIELD_MEMBER = 3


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
    service disappears. `_call_lock` serialises the one blocking call
    connection; `_maps_lock` only covers the routing tables, so signal handling
    never waits for a D-Bus call and a call never waits for a signal.
    """

    def __init__(self, on_control, on_audio, on_gone, log, on_ready=None):
        self._on_control = on_control
        # Told each time a remote becomes ready, so the runner learns that the
        # household has a mic remote. Optional: tests leave it out.
        self._on_ready = on_ready
        self._on_audio = on_audio
        self._on_gone = on_gone
        self._log = log
        self._call_lock = threading.Lock()
        self._maps_lock = threading.Lock()
        self._call = None
        self._signal = None
        self._ready: set[str] = set()
        self._tx: dict[str, str] = {}
        self._chars: dict[str, tuple[str, str]] = {}  # char path -> (remote, kind)
        self._caps_sent: set[str] = set()  # GET_CAPS went on this connection
        self._notify_failed: set[str] = set()  # said already, once per remote
        self._scan_now = False  # a connection or an unknown Value asks for one

    # --- the thread -------------------------------------------------------------

    def forever(self, stop: threading.Event) -> None:
        """Keep a connection up. A first connect that fails waits 2 s, growing
        to 30 s; a connection that last worked also starts again after 2 s, so
        a bluetoothd restart does not leave the remote deaf for half a minute."""
        wait = FIRST_WAIT
        while not stop.is_set():
            try:
                self._connect()
            except Exception as e:  # no bus, refused, auth: try again shortly
                self._log(f"bluetooth: {e.__class__.__name__}: {e}")
                stop.wait(wait)
                wait = min(wait * 2, MAX_WAIT)
                continue
            wait = FIRST_WAIT
            try:
                self._loop(stop)
            except Exception as e:  # the socket went: rebuild both connections
                self._log(f"bluetooth: {e.__class__.__name__}: {e}")
            self._drop()
            if not stop.is_set():
                stop.wait(FIRST_WAIT)

    def _connect(self) -> None:
        from jeepney import MatchRule
        call = JeepneyBus()
        signal = None
        try:
            signal = JeepneyBus()
            self._call, self._signal = call, signal
            for rule in (
                MatchRule(type="signal", sender=BLUEZ, interface=PROPERTIES,
                          member="PropertiesChanged", path_namespace="/org/bluez"),
                MatchRule(type="signal", sender=BLUEZ, interface=OM,
                          member="InterfacesRemoved", path="/"),
            ):
                signal.add_match(rule)
        except Exception:
            for bus in (call, signal):
                if bus is not None:
                    bus.close()
            self._call = self._signal = None
            raise

    def _loop(self, stop: threading.Event) -> None:
        next_scan = 0.0
        scan_wait = FIRST_WAIT
        while not stop.is_set():
            now = time.monotonic()
            if now >= next_scan or self._scan_now:
                self._scan_now = False
                try:
                    self._refresh()
                except BusError as e:
                    if e.name == "gone":
                        raise  # the connection really went
                    # One slow scan must not drop every live session: retry in
                    # place, backing off from 2 s to 30 s. Only the scan is put
                    # off: the signal reader keeps draining audio and control,
                    # or a failed scan during a live take would stall it.
                    self._log(f"bluetooth: scan failed ({e.name or e})")
                    next_scan = time.monotonic() + scan_wait
                    scan_wait = min(scan_wait * 2, MAX_WAIT)
                    continue
                scan_wait = FIRST_WAIT
                next_scan = now + SCAN_SECONDS
            try:
                message = self._signal.receive(timeout=0.2)
            except TimeoutError:
                continue
            self._handle(message)

    def _drop(self) -> None:
        """The bus went: every subscription went with it, and a session whose
        remote we lost must end rather than keep the one-at-a-time lock."""
        with self._call_lock:
            with self._maps_lock:
                gone = list(self._ready)
                self._ready.clear()
                self._tx.clear()
                self._chars.clear()
                self._caps_sent.clear()
                self._notify_failed.clear()
                self._scan_now = False
            call, signal = self._call, self._signal
            self._call = self._signal = None
            for bus in (call, signal):
                if bus is not None:
                    bus.close()
        for remote in gone:
            self._gone(remote)

    # --- BlueZ ------------------------------------------------------------------

    def _refresh(self) -> None:
        with self._call_lock:
            if self._call is None:
                return
            objects = self._call.call("/", OM, "GetManagedObjects")[0]
        found = chars_for(objects)
        new_tx = {remote: chars["tx"][0] for remote, chars in found.items()}
        new_chars = {}
        for remote, chars in found.items():
            for kind, (path, _props) in chars.items():
                new_chars[path] = (remote, kind)
        with self._maps_lock:
            old_ready = self._ready & set(found)
            gone = self._ready - set(found)
            self._ready &= set(found)
            # A remote that left without ever becoming ready must get GET_CAPS
            # again on its next connection; _gone only sees ready remotes.
            self._caps_sent &= set(found)
            self._tx = new_tx
            self._chars = new_chars
        for remote in gone:
            # It disconnected (or left BlueZ): its session must end.
            self._gone(remote)
        for remote, chars in found.items():
            if remote in old_ready:
                continue
            if self._start(remote, chars):
                with self._maps_lock:
                    self._ready.add(remote)
                self._log(f"bluetooth: remote ready: {remote}")
                if self._on_ready is not None:
                    self._on_ready(remote)

    def _start(self, remote: str, chars: dict) -> bool:
        """Subscribe and ask for the capabilities once per connection. False
        means a call failed: the next scan retries, but GET_CAPS is not sent
        again just because StartNotify has to be tried again."""
        with self._call_lock:
            if self._call is None:
                return False
            ok = True
            failure = ""
            for kind in ("audio", "control"):
                path = chars[kind][0]
                try:
                    self._call.call(path, CHARACTERISTIC, "StartNotify")
                except BusError as e:
                    if e.name not in NOTIFY_ERRORS:
                        failure = failure or f"{kind} ({e.name or e})"
                        ok = False
            with self._maps_lock:
                if failure:
                    say = remote not in self._notify_failed
                    self._notify_failed.add(remote)
                else:
                    say = False
                    self._notify_failed.discard(remote)
            if failure and say:
                # Once per remote until it succeeds or goes, not every scan.
                self._log(f"bluetooth: notify failed: {failure}")
            with self._maps_lock:
                caps_sent = remote in self._caps_sent
            if not caps_sent:
                tx = chars["tx"][0]
                try:
                    self._call.call(tx, CHARACTERISTIC, "WriteValue", "aya{sv}",
                                    (GET_CAPS, {"type": ("s", "command")}))
                    with self._maps_lock:
                        self._caps_sent.add(remote)
                except BusError as e:
                    self._log(f"bluetooth: GET_CAPS failed ({e.name or e})")
                    ok = False
            return ok

    def remote_for(self, address: str) -> str | None:
        """The ready remote with this Bluetooth address (padd's mic key names
        its node's uniq), or the only ready remote when padd has none."""
        with self._maps_lock:
            ready = sorted(self._ready)
        if not address:
            return ready[0] if len(ready) == 1 else None
        leaf = "dev_" + address.strip().upper().replace(":", "_")
        return next((remote for remote in ready if remote.rsplit("/", 1)[-1] == leaf), None)

    def write(self, remote: str, data: bytes) -> None:
        """Write on that remote's TX characteristic: MIC_OPEN, MIC_CLOSE or
        GET_CAPS. A remote BlueZ already dropped is simply skipped."""
        with self._maps_lock:
            path = self._tx.get(remote)
        if path is None:
            return
        with self._call_lock:
            if self._call is None:
                return
            self._call.call(path, CHARACTERISTIC, "WriteValue", "aya{sv}",
                            (bytes(data), {"type": ("s", "command")}))

    def _handle(self, message) -> None:
        if getattr(message.header.message_type, "value", message.header.message_type) != SIGNAL:
            return
        fields = message.header.fields
        member = fields.get(FIELD_MEMBER, "")
        path = fields.get(FIELD_PATH, "")
        if member == "PropertiesChanged":
            interface = message.body[0] if message.body else ""
            changed = message.body[1] if len(message.body) > 1 else {}
            if interface == DEVICE:
                with self._maps_lock:
                    gone = (path in self._ready and "Connected" in changed
                            and not _value(changed, "Connected", True))
                    appeared = ("Connected" in changed
                                and bool(_value(changed, "Connected", False)))
                if gone:
                    self._gone(path)
                elif appeared:
                    # BLE remotes wake on the key press and reconnect; their
                    # GATT paths were dropped with the old link, so scan now
                    # or the first START_SEARCH lands with no characteristic
                    # mapping and is lost.
                    self._scan_now = True
            elif interface == CHARACTERISTIC and "Value" in changed:
                with self._maps_lock:
                    known = self._chars.get(path)
                if known is None:
                    # A new connection can beat the scan to its first value.
                    self._scan_now = True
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
            if DEVICE in interfaces:
                with self._maps_lock:
                    gone = removed in self._ready
                if gone:
                    self._gone(removed)
            elif GATT_SERVICE in interfaces or CHARACTERISTIC in interfaces:
                with self._maps_lock:
                    self._chars.pop(removed, None)

    def _gone(self, remote: str) -> None:
        with self._maps_lock:
            self._ready.discard(remote)
            self._tx.pop(remote, None)
            self._chars = {path: known for path, known in self._chars.items()
                           if known[0] != remote}
            self._caps_sent.discard(remote)
            self._notify_failed.discard(remote)
        self._log(f"bluetooth: remote gone: {remote}")
        try:
            self._on_gone(remote)
        except Exception as e:  # never end the bus thread
            self._log(f"bluetooth: gone failed ({e.__class__.__name__})")
