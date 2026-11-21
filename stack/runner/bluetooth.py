"""Bluetooth through the host's BlueZ (ADR 0038 part 2).

The host's bluetoothd owns the adapter and the kernel makes the input nodes, so
a paired pad or remote reaches padd like any other device. The runner only
talks to bluetoothd over the host's system D-Bus socket (mounted read-only at
/run/host-dbus): it lists, pairs and forgets devices for the Settings page, and
with no Bluetooth pad, remote or keyboard connected it pairs the first one it
finds in pairing mode by itself, so a fresh box can be reached with nothing but
the device in hand.

Auto-pair must not take a neighbour's device: it runs only while nothing of the
kind is connected, only for devices that say they are a pad, a remote or a
keyboard and that are discoverable now (a device in range that is not in
pairing mode does not answer an inquiry), each device tried once per ten
minutes, and every pairing shows a toast on the TV.

No pairing agent: BlueZ then pairs as NoInputNoOutput (Just Works), which is
what pads and remotes use. A keyboard that wants a typed passkey cannot pair
this way; it says so in the card.

The D-Bus client is jeepney (pure Python, MIT): the bus is a socket and a wire
format, and nothing here needs more.
"""

import re
import threading
import time

ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
BLUEZ = "org.bluez"
# HID over classic Bluetooth and HID over GATT (BLE).
INPUT_UUIDS = {"00001124-0000-1000-8000-00805f9b34fb", "00001812-0000-1000-8000-00805f9b34fb"}
ICON_KINDS = {"input-gaming": "pad", "input-keyboard": "keyboard", "input-mouse": "mouse",
              "input-tablet": "tablet"}
# What auto-pair takes: never a mouse or a tablet, never a phone or a speaker.
AUTO_KINDS = ("pad", "remote", "keyboard", "input")
# What counts as "something to drive the home with" being connected.
DRIVE_KINDS = ("pad", "remote", "keyboard", "input")
ADDRESS = re.compile(r"^[0-9A-F]{2}(?::[0-9A-F]{2}){5}$")
SCAN_SECONDS = 60.0  # the page asks again while its card is open
AUTO_RETRY_SECONDS = 600.0
PAIR_TIMEOUT = 60.0
CONNECT_TIMEOUT = 20.0
RECONNECT_SECONDS = 30.0
NAME_MAX = 40


def log(msg: str) -> None:
    print(f"bluetooth: {msg}", flush=True)


class BusError(Exception):
    """A D-Bus call failed. `name` is the D-Bus error name, when there is one."""

    def __init__(self, text: str, name: str = ""):
        super().__init__(text)
        self.name = name


class JeepneyBus:
    """One connection to the system bus. Blocking; callers hold their own lock."""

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

    def managed(self) -> dict:
        return self.call("/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")[0]

    def set(self, path: str, interface: str, name: str, signature: str, value) -> None:
        self.call(path, "org.freedesktop.DBus.Properties", "Set", "ssv",
                  (interface, name, (signature, value)))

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


def clean_name(name) -> str:
    if not isinstance(name, str):
        return ""
    return "".join(c for c in name if c.isprintable()).strip()[:NAME_MAX]


def kind_of(props: dict) -> str | None:
    """pad, remote, keyboard, mouse, tablet, input (some other HID device), or
    None for anything that is not an input device (a phone, a speaker)."""
    icon = _value(props, "Icon", "")
    if icon in ICON_KINDS:
        return ICON_KINDS[icon]
    # A classic remote: major class peripheral (5), minor "remote control" (3).
    klass = _value(props, "Class", 0) or 0
    if isinstance(klass, int) and (klass >> 8) & 0x1F == 0x05 and (klass >> 2) & 0x0F == 0x03:
        return "remote"
    # A BLE remote: appearance category 6 (0x0180..0x01bf), "remote control".
    appearance = _value(props, "Appearance", 0) or 0
    if isinstance(appearance, int) and 0x0180 <= appearance <= 0x01BF:
        return "remote"
    uuids = {str(u).lower() for u in (_value(props, "UUIDs", []) or [])}
    if uuids & INPUT_UUIDS:
        return "input"
    return None


def parse(objects: dict) -> tuple[str | None, bool, list[dict]]:
    """(adapter path, discovering, devices) from GetManagedObjects. The first
    powered adapter, else the first one; devices on that adapter only."""
    adapters = sorted((path, ifaces[ADAPTER]) for path, ifaces in objects.items() if ADAPTER in ifaces)
    if not adapters:
        return None, False, []
    path, props = next(((p, a) for p, a in adapters if _value(a, "Powered", False)), adapters[0])
    devices = []
    for dev_path, ifaces in objects.items():
        props = ifaces.get(DEVICE)
        if props is None or _value(props, "Adapter") != path:
            continue
        address = str(_value(props, "Address", "")).upper()
        if not ADDRESS.match(address):
            continue
        rssi = _value(props, "RSSI")
        devices.append({
            "path": dev_path, "address": address,
            "name": clean_name(_value(props, "Alias")) or clean_name(_value(props, "Name")),
            "has_name": bool(clean_name(_value(props, "Name"))),
            "kind": kind_of(props),
            "paired": bool(_value(props, "Paired", False)),
            "connected": bool(_value(props, "Connected", False)),
            "near": isinstance(rssi, int),
            "rssi": rssi if isinstance(rssi, int) else -999,
        })
    return path, bool(_value(props_of(objects, path), "Discovering", False)), devices


def props_of(objects: dict, path: str) -> dict:
    return objects.get(path, {}).get(ADAPTER, {})


class Bluetooth:
    """The household's Bluetooth: one per runner, shared by every home."""

    def __init__(self, notify=None, bus_factory=JeepneyBus, clock=time.monotonic,
                 start=None, auto: bool = True):
        self.notify = notify or (lambda text: None)
        self.bus_factory = bus_factory
        self.clock = clock
        self.auto = auto
        # Pair jobs run on their own thread and their own connection: a Pair
        # takes up to a minute and must not hold the page's list.
        self.start = start or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self.lock = threading.Lock()
        self.bus = None
        self.bus_failed_at = None
        self.adapter = None
        self.devices: list[dict] = []
        self.discovering = False
        self.scanning_by_us = False
        self.scan_until = 0.0
        self.jobs: dict[str, str] = {}  # address -> "pairing" or the last failure
        self.tried: dict[str, float] = {}  # auto-pair attempts, by address
        self.problem = ""

    # --- the loop ------------------------------------------------------------

    def tick(self) -> None:
        """One pass: read BlueZ, keep discovery on while someone wants it, and
        auto-pair. Called every couple of seconds; never raises."""
        with self.lock:
            if not self._connect():
                return
            try:
                adapter, discovering, devices = parse(self.bus.managed())
            except BusError as e:
                self._drop(str(e))
                return
            self.adapter, self.discovering, self.devices = adapter, discovering, devices
            if adapter is None:
                self.problem = "no Bluetooth adapter"
                return
            self.problem = ""
            want = self.clock() < self.scan_until or self._auto_wanted()
            if want and not self.scanning_by_us:
                self._discovery(True)
            elif not want and self.scanning_by_us:
                self._discovery(False)
            if self._auto_wanted():
                self._auto_pair()

    def forever(self, stop: threading.Event, every: float = 2.0) -> None:
        while not stop.wait(every):
            try:
                self.tick()
            except Exception as e:  # the loop must outlive a surprise
                log(f"pass failed: {e.__class__.__name__}: {e}")

    def _connect(self) -> bool:
        if self.bus is not None:
            return True
        if self.bus_failed_at is not None and self.clock() - self.bus_failed_at < RECONNECT_SECONDS:
            return False
        try:
            self.bus = self.bus_factory()
        except BusError as e:
            if self.bus_failed_at is None:
                log(f"not available: {e}")
            self.bus_failed_at = self.clock()
            self.problem = "no Bluetooth on this machine"
            return False
        self.bus_failed_at = None
        return True

    def _drop(self, why: str) -> None:
        """The connection broke (bluetoothd restarted): our discovery went with
        it, so start over on the next pass."""
        log(f"lost the bus: {why}")
        if self.bus is not None:
            self.bus.close()
        self.bus = None
        self.scanning_by_us = False
        self.bus_failed_at = self.clock()
        self.problem = "no Bluetooth on this machine"

    def _discovery(self, on: bool) -> None:
        try:
            if on:
                # Classic and BLE: pads are often classic, remotes often BLE.
                self.bus.call(self.adapter, ADAPTER, "SetDiscoveryFilter", "a{sv}",
                              ({"Transport": ("s", "auto")},))
                self.bus.call(self.adapter, ADAPTER, "StartDiscovery")
            else:
                self.bus.call(self.adapter, ADAPTER, "StopDiscovery")
        except BusError as e:
            # InProgress / NotReady: someone else's discovery, or the adapter
            # is still powering up. Ours is per connection, so try again.
            if e.name not in ("org.bluez.Error.InProgress", "org.bluez.Error.Failed"):
                log(f"{'start' if on else 'stop'} discovery: {e}")
            if on:
                return
        self.scanning_by_us = on
        # The snapshot was read before this call: the page asks right after.
        self.discovering = on

    def _auto_wanted(self) -> bool:
        if not self.auto:
            return False
        return not any(d["connected"] and d["kind"] in DRIVE_KINDS for d in self.devices)

    def _auto_pair(self) -> None:
        if any(state == "pairing" for state in self.jobs.values()):
            return
        now = self.clock()
        found = [d for d in self.devices
                 if not d["paired"] and d["near"] and d["has_name"] and d["kind"] in AUTO_KINDS
                 and now - self.tried.get(d["address"], -AUTO_RETRY_SECONDS - 1) > AUTO_RETRY_SECONDS]
        if not found:
            return
        device = max(found, key=lambda d: d["rssi"])
        self.tried[device["address"]] = now
        log(f"auto-pairing a {device['kind']} nearby")
        self._start_pair(device)

    # --- pairing -------------------------------------------------------------

    def _start_pair(self, device: dict) -> None:
        self.jobs[device["address"]] = "pairing"
        self.start(lambda: self._pair_job(device))

    def _pair_job(self, device: dict) -> None:
        address, name = device["address"], device["name"] or "a device"
        try:
            bus = self.bus_factory()
        except BusError as e:
            return self._pair_done(address, name, f"Bluetooth is not reachable ({e})")
        try:
            try:
                bus.call(device["path"], DEVICE, "Pair", timeout=PAIR_TIMEOUT)
            except BusError as e:
                if e.name != "org.bluez.Error.AlreadyExists":
                    return self._pair_done(address, name, _pair_words(e))
            # Trusted: it may connect again by itself, from its own button.
            try:
                bus.set(device["path"], DEVICE, "Trusted", "b", True)
            except BusError as e:
                log(f"trust failed: {e}")
            try:
                bus.call(device["path"], DEVICE, "Connect", timeout=CONNECT_TIMEOUT)
            except BusError as e:
                # A pad usually connects itself right after pairing; a failed
                # Connect here is not a failed pairing.
                log(f"connect after pairing: {e}")
            self._pair_done(address, name, None)
        finally:
            bus.close()

    def _pair_done(self, address: str, name: str, failure: str | None) -> None:
        with self.lock:
            if failure is None:
                self.jobs.pop(address, None)
            else:
                self.jobs[address] = failure
        if failure is None:
            log("paired a device")
            self.notify(f"Paired {name}")
        else:
            log(f"pairing failed: {failure}")
            self.notify(f"Could not pair {name}")

    # --- the page --------------------------------------------------------------

    def view(self) -> dict:
        """What the Settings card shows: paired devices, then input devices in
        pairing mode nearby (named ones only: an address means nothing on a TV)."""
        with self.lock:
            available = self.bus is not None and self.adapter is not None
            listed = [d for d in self.devices
                      if d["paired"] or (d["near"] and d["has_name"] and d["kind"] in AUTO_KINDS)]
            listed.sort(key=lambda d: (not d["connected"], not d["paired"], -d["rssi"], d["name"]))
            return {
                "available": available,
                "problem": self.problem or None,
                "scanning": self.scanning_by_us and self.discovering,
                "devices": [{"address": d["address"], "name": d["name"] or d["address"],
                             "kind": d["kind"], "paired": d["paired"], "connected": d["connected"],
                             "state": self.jobs.get(d["address"])} for d in listed],
            }

    def scan(self) -> dict:
        """The card is open: look for devices for the next minute."""
        with self.lock:
            self.scan_until = self.clock() + SCAN_SECONDS
        self.tick()
        return self.view()

    def pair(self, address) -> dict:
        with self.lock:
            device = self._known(address)
            if device["paired"]:
                raise ValueError("already paired")
            if self.jobs.get(device["address"]) != "pairing":
                self._start_pair(device)
        return self.view()

    def forget(self, address) -> dict:
        with self.lock:
            device = self._known(address)
            if self.bus is None or self.adapter is None:
                raise LookupError("Bluetooth is not reachable")
            try:
                self.bus.call(self.adapter, ADAPTER, "RemoveDevice", "o", (device["path"],))
            except BusError as e:
                raise LookupError(f"could not forget it ({e.name or e})") from None
            self.jobs.pop(device["address"], None)
            # Forgotten on purpose: auto-pair must not take it straight back.
            self.tried[device["address"]] = self.clock()
        self.tick()
        return self.view()

    def _known(self, address) -> dict:
        if not isinstance(address, str) or not ADDRESS.match(address.upper()):
            raise ValueError('expected {"address": "AA:BB:CC:DD:EE:FF"}')
        for device in self.devices:
            if device["address"] == address.upper():
                return device
        raise ValueError("no such device")


def _pair_words(e: BusError) -> str:
    """BlueZ's error, in words for the couch."""
    return {
        "org.bluez.Error.AuthenticationFailed": "it wants a code typed on it",
        "org.bluez.Error.AuthenticationRejected": "it refused",
        "org.bluez.Error.AuthenticationCanceled": "it was cancelled",
        "org.bluez.Error.AuthenticationTimeout": "it did not answer in time",
        "org.bluez.Error.ConnectionAttemptFailed": "it went out of reach",
        "org.bluez.Error.InProgress": "it is already pairing",
        "timeout": "it did not answer in time",
    }.get(e.name, "it did not pair")
