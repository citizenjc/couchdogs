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

The runner registers BlueZ's default pairing agent, NoInputNoOutput (Just
Works, what pads and remotes use). Without any agent a pad came out Paired but
not Bonded: no link key stored, so bluetoothd refused its HID channel
("Rejected connection from !bonded device", ClassicBondedOnly) and the pad did
nothing. The agent says yes only to the device a pair job is pairing (and to
services of devices already paired), and only to bluetoothd; a keyboard that
wants a typed passkey is refused and says so in the card. A pairing that still
ends without a bond is undone, and a classic HID device left paired without a
bond (before this agent) is forgotten so auto-pair can take it again.

The D-Bus client is jeepney (pure Python, MIT): the bus is a socket and a wire
format, and nothing here needs more.
"""

import re
import threading
import time

ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
BATTERY = "org.bluez.Battery1"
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
# A name that is only the address (BlueZ's Alias falls back to it, dashes or
# colons): never shown on a page, where it means nothing.
ADDRESS_TEXT = re.compile(r"^[0-9A-F]{2}(?:[:\-][0-9A-F]{2}){5}$", re.IGNORECASE)
SCAN_SECONDS = 60.0  # the page asks again while its card is open
AUTO_RETRY_SECONDS = 600.0
PAIR_TIMEOUT = 60.0
CONNECT_TIMEOUT = 20.0
# Dropping a link is quick; a long wait would hold the lock (and every
# other Bluetooth call) for nothing.
DISCONNECT_TIMEOUT = 5.0
RECONNECT_SECONDS = 30.0
NAME_MAX = 40
HID_UUID = "00001124-0000-1000-8000-00805f9b34fb"  # classic HID: needs a bond
UNBONDED_GRACE_SECONDS = 10.0  # a pairing in flight sets Bonded a moment later
AGENT_PATH = "/couchdogs/agent"
AGENT_IFACE = "org.bluez.Agent1"
REJECTED = "org.bluez.Error.Rejected"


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
        percent = _value(ifaces.get(BATTERY, {}), "Percentage")
        devices.append({
            "path": dev_path, "address": address,
            "name": clean_name(_value(props, "Alias")) or clean_name(_value(props, "Name")),
            "has_name": bool(clean_name(_value(props, "Name"))),
            "kind": kind_of(props),
            "paired": bool(_value(props, "Paired", False)),
            # Older BlueZ has no Bonded: take a paired device as bonded there.
            "bonded": bool(_value(props, "Bonded", _value(props, "Paired", False))),
            "classic_hid": HID_UUID in {str(u).lower() for u in (_value(props, "UUIDs", []) or [])},
            "connected": bool(_value(props, "Connected", False)),
            "near": isinstance(rssi, int),
            "rssi": rssi if isinstance(rssi, int) else -999,
            # BlueZ's battery plugin (GATT battery service, or HFP/AVRCP
            # reports): a second source for a pad whose kernel driver gives
            # Linux none (home polish 4).
            "battery": min(max(percent, 0), 100) if isinstance(percent, int) else None,
        })
    return path, bool(_value(props_of(objects, path), "Discovering", False)), devices


def props_of(objects: dict, path: str) -> dict:
    return objects.get(path, {}).get(ADAPTER, {})


def props_of_device(objects: dict, path: str) -> dict:
    return objects.get(path, {}).get(DEVICE, {})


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
        # What the TV's home reads: a snapshot of the fields it needs, under a
        # lock of its own. A tick's D-Bus call can take 10 s and must never hold
        # up /home (the shell gives up after 10 s and says "Cannot load the
        # apps"). Until the first tick (or failed connect) nothing is known yet,
        # and the home must say nothing rather than flash "No controller".
        self.view_lock = threading.Lock()
        self.known = False
        self._home_state: tuple[bool, str, str | None] = (True, "", None)
        self._batteries: dict[str, int] = {}  # connected address -> percent
        self.bus = None
        self.bus_failed_at = None
        self.adapter = None
        self.devices: list[dict] = []
        self.discovering = False
        self.scanning_by_us = False
        self.scan_until = 0.0
        self.jobs: dict[str, str] = {}  # address -> "pairing" or the last failure
        self.tried: dict[str, float] = {}  # auto-pair attempts, by address
        self._skips_said: tuple[str, ...] = ()  # the last skip reasons logged
        self.unbonded: dict[str, float] = {}  # paired without a bond, first seen
        self.problem = ""

    # --- the loop ------------------------------------------------------------

    def tick(self) -> None:
        """One pass: read BlueZ, keep discovery on while someone wants it, and
        auto-pair. Called every couple of seconds; never raises."""
        with self.lock:
            if not self._connect():
                self.known = True  # no bus: the home says "off", not nothing
                self._set_home()
                return
            try:
                adapter, discovering, devices = parse(self.bus.managed())
            except BusError as e:
                self._drop(str(e))
                self.known = True
                self._set_home()
                return
            self.adapter, self.discovering, self.devices = adapter, discovering, devices
            self.known = True
            if adapter is None:
                self.problem = "no Bluetooth adapter"
                self._set_home()
                return
            self.problem = ""
            self._forget_unbonded()
            want = self.clock() < self.scan_until or self._auto_wanted()
            if want and not self.scanning_by_us:
                self._discovery(True)
            elif not want and self.scanning_by_us:
                self._discovery(False)
            if self._auto_wanted():
                self._auto_pair()
            self._set_home()

    def _home_now(self) -> tuple[bool, str, str | None]:
        """(the host has an input paired, state, name), with the caller holding
        self.lock. The snapshot the TV's home reads."""
        if not self.known:
            return True, "", None
        if any(d["paired"] and d["kind"] in DRIVE_KINDS for d in self.devices):
            return True, "", None
        for address, state in self.jobs.items():
            if state == "pairing":
                name = next((d["name"] for d in self.devices
                             if d["address"] == address and d["name"]), None)
                return False, "pairing", name
        if not self.auto or self.bus is None or self.adapter is None:
            return False, "off", None
        return False, "looking", None

    def _set_home(self) -> None:
        """Publish what the home reads. The caller holds self.lock."""
        state = self._home_now()
        batteries = {d["address"]: d["battery"] for d in self.devices
                     if d["connected"] and d["battery"] is not None}
        with self.view_lock:
            self._home_state = state
            self._batteries = batteries

    def batteries(self) -> dict[str, int]:
        """{address: percent} for connected devices BlueZ has a battery for.
        Read by every home's input indicator: never waits for a tick."""
        with self.view_lock:
            return dict(self._batteries)

    def forever(self, stop: threading.Event, every: float = 2.0) -> None:
        if self.bus_factory is JeepneyBus:
            agent = Agent(self)
            threading.Thread(target=agent.forever, args=(stop,), daemon=True,
                             name="bluetooth-agent").start()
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

    def _forget_unbonded(self) -> None:
        """A classic HID device paired without a bond can never send input
        (bluetoothd rejects it), and it looks paired, so nothing pairs it
        again. Forget it, once it has been like that for a few seconds."""
        now = self.clock()
        seen = set()
        for d in self.devices:
            if not (d["paired"] and not d["bonded"] and d["classic_hid"]):
                continue
            if self.jobs.get(d["address"]) == "pairing":
                continue
            seen.add(d["address"])
            first = self.unbonded.setdefault(d["address"], now)
            if now - first < UNBONDED_GRACE_SECONDS:
                continue
            try:
                self.bus.call(self.adapter, ADAPTER, "RemoveDevice", "o", (d["path"],))
                log(f"forgot a {d['kind'] or 'device'} paired without a bond: pair it again")
            except BusError as e:
                log(f"forget unbonded: {e}")
            seen.discard(d["address"])
        self.unbonded = {a: t for a, t in self.unbonded.items() if a in seen}

    def allows(self, path: str, service: bool = False) -> bool:
        """The agent's question: may this device pair (or, with `service`, use
        a service)? Only one a pair job is pairing; a service also for a
        device already paired."""
        with self.lock:
            for d in self.devices:
                if d["path"] != path:
                    continue
                if self.jobs.get(d["address"]) == "pairing":
                    return True
                return service and d["paired"]
        return False

    def controller_state(self) -> tuple[bool, str, str | None]:
        """(the host has an input paired, state, name) for the TV's home (ADR
        0038 amendment), from the last published snapshot.

        An input counts when it is paired over Bluetooth, connected or not: a
        paired pad that went to sleep is normal, and pressing it wakes it, so
        the home must not say "No controller" then. Until the first tick has
        read BlueZ (or a connect has failed) nothing is known, and this says
        the host has one: the home stays quiet rather than flashing the panel
        on every runner restart. state is "pairing" with the device's name
        while a pair job runs, "off" when there is no bus or adapter or
        auto-pair is turned off (the words then say to plug one in by USB),
        else "looking"."""
        with self.view_lock:
            return self._home_state

    def _auto_wanted(self) -> bool:
        if not self.auto:
            return False
        return not any(d["connected"] and d["kind"] in DRIVE_KINDS for d in self.devices)

    def _auto_pair(self) -> None:
        now = self.clock()
        busy = any(state == "pairing" for state in self.jobs.values())
        self._say_skips(now, busy)
        if busy:
            return
        found = [d for d in self.devices
                 if not d["paired"] and d["near"] and d["has_name"] and d["kind"] in AUTO_KINDS
                 and now - self.tried.get(d["address"], -AUTO_RETRY_SECONDS - 1) > AUTO_RETRY_SECONDS]
        if not found:
            return
        device = max(found, key=lambda d: d["rssi"])
        self.tried[device["address"]] = now
        log(f"auto-pairing a {device['kind']} nearby")
        self._start_pair(device)

    def _say_skips(self, now: float, busy: bool) -> None:
        """Log why a nearby unpaired input is not being paired, once per change
        of reason (owner: auto-pair "took ages"). Kinds and counts only: no
        names or addresses in the log."""
        reasons = []
        for d in sorted(self.devices, key=lambda d: d["address"]):
            if d["paired"] or not d["near"] or d["kind"] not in AUTO_KINDS:
                continue
            tried = self.tried.get(d["address"])
            if busy:
                reasons.append(f"a {d['kind']}: another pairing is running")
            elif not d["has_name"]:
                reasons.append(f"a {d['kind']}: no name yet")
            elif tried is not None and now - tried <= AUTO_RETRY_SECONDS:
                left = int(AUTO_RETRY_SECONDS - (now - tried))
                reasons.append(f"a {d['kind']}: tried before, next try in {max(1, -(-left // 60))} min")
        # The retry minutes count down: compare without them, so the line
        # comes once per new reason, not once a minute.
        key = tuple(r.split(", next try")[0] for r in reasons)
        if key != self._skips_said:
            self._skips_said = key
            if reasons:
                log("auto-pair skipping " + "; ".join(reasons))

    # --- pairing -------------------------------------------------------------

    def _start_pair(self, device: dict) -> None:
        self.jobs[device["address"]] = "pairing"
        self._set_home()  # the home says "Pairing <name>..." at once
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
            if not self._bonded(bus, device["path"]):
                # Paired but no key kept: it would never send input. Undo it so
                # the card and auto-pair see it unpaired, not paired and dead.
                try:
                    bus.call(device["path"].rsplit("/", 1)[0], ADAPTER, "RemoveDevice", "o", (device["path"],))
                except BusError as e:
                    log(f"undo unbonded pairing: {e}")
                return self._pair_done(address, name, "it did not keep the pairing")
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

    @staticmethod
    def _bonded(bus, path: str) -> bool:
        try:
            props = props_of_device(bus.managed(), path)
        except BusError as e:
            log(f"bond check: {e}")
            return True  # unknown: keep it, the tick's check catches a dud
        if not props:
            return True
        return bool(_value(props, "Bonded", _value(props, "Paired", False)))

    def _pair_done(self, address: str, name: str, failure: str | None) -> None:
        with self.lock:
            if failure is None:
                self.jobs.pop(address, None)
            else:
                self.jobs[address] = failure
            self._set_home()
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
                "devices": [{"address": d["address"],
                             "name": d["name"] if d["name"] and not ADDRESS_TEXT.match(d["name"]) else None,
                             "kind": d["kind"], "paired": d["paired"], "connected": d["connected"],
                             "battery": d["battery"] if d["connected"] else None,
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

    def disconnect(self, address) -> dict:
        """Drop a paired device's link, keeping the pairing (it reconnects on
        its next press)."""
        with self.lock:
            device = self._known(address)
            if not device["connected"]:
                raise ValueError("not connected")
            if self.bus is None:
                raise LookupError("Bluetooth is not reachable")
            try:
                self.bus.call(device["path"], DEVICE, "Disconnect", timeout=DISCONNECT_TIMEOUT)
            except BusError as e:
                raise LookupError(f"could not disconnect it ({e.name or e})") from None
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


# --- pairing agent -------------------------------------------------------------

def agent_answer(member: str, path: str | None, from_bluez: bool, allows) -> str | None:
    """What the agent replies to a call from the bus: None for a plain yes,
    else the D-Bus error name. `allows(path, service=False)` is
    Bluetooth.allows. Pure, so the rules are tested without a bus."""
    if not from_bluez:
        return REJECTED  # only bluetoothd may ask
    if member in ("Release", "Cancel", "DisplayPasskey", "DisplayPinCode"):
        return None
    if member in ("RequestConfirmation", "RequestAuthorization"):
        return None if path and allows(path) else REJECTED
    if member == "AuthorizeService":
        return None if path and allows(path, service=True) else REJECTED
    if member in ("RequestPinCode", "RequestPasskey"):
        return REJECTED  # nothing to type it with: a keyboard that wants one fails
    return "org.freedesktop.DBus.Error.UnknownMethod"


class Agent:
    """BlueZ's default pairing agent, on its own connection and thread: the
    runner's other connection uses blocking calls that drop any message that
    is not their reply, so calls to the agent would be lost there."""

    def __init__(self, bluetooth: Bluetooth):
        self.bluetooth = bluetooth
        self.owner = None  # bluetoothd's unique bus name
        self.registered = False

    def forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self._serve(stop)
            except Exception as e:  # no bus, bus gone: try again later
                if self.registered:
                    log(f"agent lost: {e.__class__.__name__}: {e}")
                self.registered = False
            stop.wait(RECONNECT_SECONDS)

    def _serve(self, stop: threading.Event) -> None:
        from jeepney import MatchRule, MessageType, HeaderFields
        from jeepney.bus_messages import message_bus
        from jeepney.io.blocking import open_dbus_connection
        conn = open_dbus_connection(bus="SYSTEM")
        try:
            rule = MatchRule(type="signal", sender="org.freedesktop.DBus",
                             interface="org.freedesktop.DBus", member="NameOwnerChanged")
            rule.add_arg_condition(0, BLUEZ)
            conn.send_and_get_reply(message_bus.AddMatch(rule), timeout=5)
            self._register(conn)
            while not stop.is_set():
                try:
                    msg = conn.receive(timeout=1.0)
                except TimeoutError:
                    continue
                h = msg.header
                if h.message_type == MessageType.signal:
                    if h.fields.get(HeaderFields.member) == "NameOwnerChanged":
                        new_owner = msg.body[2] if len(msg.body) > 2 else ""
                        self.registered = False
                        if new_owner:  # bluetoothd came back: it forgot us
                            self._register(conn)
                    continue
                if h.message_type == MessageType.method_call:
                    self._answer(conn, msg)
        finally:
            conn.close()

    def _register(self, conn) -> None:
        from jeepney import DBusAddress, new_method_call
        from jeepney.bus_messages import message_bus
        from jeepney.wrappers import DBusErrorResponse
        try:
            self.owner = conn.send_and_get_reply(message_bus.GetNameOwner(BLUEZ), timeout=5).body[0]
        except Exception:
            self.owner = None
            return  # no bluetoothd yet: NameOwnerChanged registers us later
        manager = DBusAddress("/org/bluez", bus_name=BLUEZ, interface="org.bluez.AgentManager1")
        for method, sig, body in (("RegisterAgent", "os", (AGENT_PATH, "NoInputNoOutput")),
                                  ("RequestDefaultAgent", "o", (AGENT_PATH,))):
            reply = conn.send_and_get_reply(new_method_call(manager, method, sig, body), timeout=5)
            try:
                from jeepney.wrappers import unwrap_msg
                unwrap_msg(reply)
            except DBusErrorResponse as e:
                if e.name != "org.bluez.Error.AlreadyExists":
                    log(f"agent {method}: {e.name}")
                    return
        self.registered = True
        log("pairing agent registered")

    def _answer(self, conn, msg) -> None:
        from jeepney import HeaderFields, new_error, new_method_return
        f = msg.header.fields
        member = f.get(HeaderFields.member, "")
        if f.get(HeaderFields.path) != AGENT_PATH:
            conn.send(new_error(msg, "org.freedesktop.DBus.Error.UnknownObject"))
            return
        path = msg.body[0] if msg.body and isinstance(msg.body[0], str) else None
        from_bluez = self.owner is not None and f.get(HeaderFields.sender) == self.owner
        error = agent_answer(member, path, from_bluez, self.bluetooth.allows)
        if member in ("RequestConfirmation", "RequestAuthorization", "AuthorizeService"):
            log(f"agent {member}: {'yes' if error is None else 'no'}")
        conn.send(new_method_return(msg) if error is None else new_error(msg, error))
