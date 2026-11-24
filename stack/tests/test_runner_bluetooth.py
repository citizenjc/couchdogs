"""The household's Bluetooth through the host's BlueZ (ADR 0038 part 2), against
a fake bus: listing, discovery, auto-pair rules, pairing and forgetting, and
the runner API's /bluetooth paths."""

import pytest

import api
import bluetooth as bt
from test_runner_api import FakeRunner, FakeScreens, request, serve

ADAPTER = "/org/bluez/hci0"
PAD = "AA:BB:CC:DD:EE:01"
REMOTE = "AA:BB:CC:DD:EE:02"
PHONE = "AA:BB:CC:DD:EE:03"
MOUSE = "AA:BB:CC:DD:EE:04"


def v(sig, value):
    return (sig, value)


def device(address, name=None, icon=None, paired=False, connected=False, rssi=-60,
           klass=None, appearance=None, uuids=None, bonded=None):
    props = {"Address": v("s", address), "Adapter": v("o", ADAPTER),
             "Alias": v("s", name or address.replace(":", "-")),
             "Paired": v("b", paired), "Connected": v("b", connected),
             "Bonded": v("b", paired if bonded is None else bonded)}
    if name:
        props["Name"] = v("s", name)
    if icon:
        props["Icon"] = v("s", icon)
    if rssi is not None:
        props["RSSI"] = v("n", rssi)
    if klass is not None:
        props["Class"] = v("u", klass)
    if appearance is not None:
        props["Appearance"] = v("q", appearance)
    if uuids is not None:
        props["UUIDs"] = v("as", uuids)
    return props


class FakeBus:
    """A BlueZ that answers GetManagedObjects from `objects` and records calls.
    Shared by every connection the code opens, like the real bus."""

    def __init__(self):
        self.objects = {ADAPTER: {bt.ADAPTER: {"Powered": v("b", True), "Discovering": v("b", False)}}}
        self.calls = []
        self.fail = {}  # method -> BusError
        self.closed = 0
        self.no_bond = False  # Pair leaves Paired but no link key, like no agent

    def add(self, address, **kw):
        path = f"{ADAPTER}/dev_{address.replace(':', '_')}"
        self.objects[path] = {bt.DEVICE: device(address, **kw)}
        return path

    def managed(self):
        if "GetManagedObjects" in self.fail:
            raise self.fail["GetManagedObjects"]
        return self.objects

    def call(self, path, interface, method, signature="", body=(), timeout=5.0):
        self.calls.append((path, method, body))
        if method in self.fail:
            raise self.fail[method]
        adapter = self.objects[ADAPTER][bt.ADAPTER]
        if method == "StartDiscovery":
            adapter["Discovering"] = v("b", True)
        elif method == "StopDiscovery":
            adapter["Discovering"] = v("b", False)
        elif method == "Pair":
            self.objects[path][bt.DEVICE]["Paired"] = v("b", True)
            self.objects[path][bt.DEVICE]["Bonded"] = v("b", not self.no_bond)
        elif method == "Connect":
            self.objects[path][bt.DEVICE]["Connected"] = v("b", True)
        elif method == "Disconnect":
            self.objects[path][bt.DEVICE]["Connected"] = v("b", False)
        elif method == "RemoveDevice":
            del self.objects[body[0]]
        return ()

    def set(self, path, interface, name, signature, value):
        self.calls.append((path, "Set", (name, value)))

    def close(self):
        self.closed += 1

    def methods(self):
        return [m for _, m, _ in self.calls]


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def bus():
    return FakeBus()


@pytest.fixture
def clock():
    return Clock()


def make(bus, clock, **kw):
    toasts = []
    jobs = []
    blue = bt.Bluetooth(notify=toasts.append, bus_factory=lambda: bus, clock=clock,
                        start=jobs.append, **kw)
    blue.toasts, blue.jobs_run = toasts, jobs
    return blue


def run_jobs(blue):
    while blue.jobs_run:
        blue.jobs_run.pop(0)()


def test_kinds():
    assert bt.kind_of(device(PAD, icon="input-gaming")) == "pad"
    assert bt.kind_of(device(PAD, icon="input-keyboard")) == "keyboard"
    assert bt.kind_of(device(PAD, icon="input-mouse")) == "mouse"
    # Classic peripheral, minor "remote control".
    assert bt.kind_of(device(PAD, klass=0x00050C)) == "remote"
    assert bt.kind_of(device(PAD, appearance=0x0180)) == "remote"
    assert bt.kind_of(device(PAD, uuids=["00001812-0000-1000-8000-00805F9B34FB"])) == "input"
    assert bt.kind_of(device(PAD, icon="phone", klass=0x5A020C)) is None


def test_names_are_cleaned():
    assert bt.clean_name("Pad\x00\x1b[31m" + "x" * 80) == ("Pad[31m" + "x" * 80)[:bt.NAME_MAX]
    assert bt.clean_name(None) == ""


def test_auto_pairs_the_nearest_input_device_when_nothing_is_connected(bus, clock):
    far = bus.add(PAD, name="Far pad", icon="input-gaming", rssi=-80)
    near = bus.add(REMOTE, name="Remote", klass=0x00050C, rssi=-40)
    bus.add(PHONE, name="Phone", icon="phone", rssi=-30)
    bus.add(MOUSE, name="Mouse", icon="input-mouse", rssi=-20)
    blue = make(bus, clock)
    blue.tick()
    assert "StartDiscovery" in bus.methods()
    assert len(blue.jobs_run) == 1
    run_jobs(blue)
    assert (near, "Pair", ()) in bus.calls
    assert (near, "Set", ("Trusted", True)) in bus.calls
    assert (near, "Connect", ()) in bus.calls
    assert not any(c[0] == far and c[1] == "Pair" for c in bus.calls)
    assert blue.toasts == ["Paired Remote"]
    # Now something drives the home: discovery stops, no more auto-pair.
    blue.tick()
    assert bus.methods()[-1] == "StopDiscovery"
    assert blue.jobs_run == []


def test_no_auto_pair_while_a_pad_is_connected(bus, clock):
    bus.add(PAD, name="Pad", icon="input-gaming", paired=True, connected=True)
    bus.add(REMOTE, name="Remote", klass=0x00050C)
    blue = make(bus, clock)
    blue.tick()
    assert blue.jobs_run == []
    assert "StartDiscovery" not in bus.methods()


def test_no_auto_pair_for_unnamed_or_out_of_range_or_when_off(bus, clock):
    bus.add(PAD, icon="input-gaming")  # no Name: only an address
    bus.add(REMOTE, name="Remote", klass=0x00050C, rssi=None)  # cached, not answering now
    blue = make(bus, clock)
    blue.tick()
    assert blue.jobs_run == []
    bus.add(REMOTE, name="Remote", klass=0x00050C)
    off = make(bus, clock, auto=False)
    off.tick()
    assert off.jobs_run == []
    assert "StartDiscovery" in bus.methods()  # the first one's auto discovery


def test_a_failed_auto_pair_waits_ten_minutes(bus, clock):
    bus.add(PAD, name="Pad", icon="input-gaming")
    bus.fail["Pair"] = bt.BusError("x", "org.bluez.Error.AuthenticationFailed")
    blue = make(bus, clock)
    blue.tick()
    run_jobs(blue)
    assert blue.toasts == ["Could not pair Pad"]
    assert blue.view()["devices"][0]["state"] == "it wants a code typed on it"
    clock.now += 60
    blue.tick()
    assert blue.jobs_run == []
    clock.now += bt.AUTO_RETRY_SECONDS
    blue.tick()
    assert len(blue.jobs_run) == 1


def test_scan_keeps_discovery_on_for_a_minute_then_stops(bus, clock):
    bus.add(PAD, name="Pad", icon="input-gaming", paired=True, connected=True)
    blue = make(bus, clock)
    view = blue.scan()
    assert view["scanning"] is True
    assert bus.methods().count("StartDiscovery") == 1
    clock.now += 30
    blue.tick()
    assert bus.methods().count("StartDiscovery") == 1
    clock.now += bt.SCAN_SECONDS
    blue.tick()
    assert bus.methods()[-1] == "StopDiscovery"


def test_view_lists_paired_and_nearby_input_devices_only(bus, clock):
    bus.add(PAD, name="Pad", icon="input-gaming", paired=True, connected=True, rssi=None)
    bus.add(REMOTE, name="Remote", klass=0x00050C)
    bus.add(PHONE, name="Phone", icon="phone")
    bus.add(MOUSE, icon="input-keyboard")  # unnamed: not listed
    blue = make(bus, clock, auto=False)
    blue.tick()
    view = blue.view()
    assert view["available"] is True
    assert [(d["name"], d["kind"], d["paired"], d["connected"]) for d in view["devices"]] == [
        ("Pad", "pad", True, True), ("Remote", "remote", False, False)]


def test_a_device_with_no_name_is_sent_as_null_not_its_address(bus, clock):
    # BlueZ's Alias falls back to the address (dashes): a page must never show
    # that as the device's name (ADR 0038).
    bus.add(PAD, icon="input-gaming", paired=True, connected=True, rssi=None)
    blue = make(bus, clock, auto=False)
    blue.tick()
    assert blue.view()["devices"][0]["name"] is None


def test_pair_from_the_page(bus, clock):
    path = bus.add(REMOTE, name="Remote", klass=0x00050C)
    blue = make(bus, clock, auto=False)
    blue.tick()
    view = blue.pair(REMOTE.lower())
    assert view["devices"][0]["state"] == "pairing"
    blue.pair(REMOTE)  # a second press while it pairs starts nothing new
    assert len(blue.jobs_run) == 1
    run_jobs(blue)
    assert (path, "Pair", ()) in bus.calls
    assert blue.toasts == ["Paired Remote"]
    blue.tick()
    with pytest.raises(ValueError):
        blue.pair(REMOTE)  # already paired


def test_pair_tolerates_already_exists_and_a_failed_connect(bus, clock):
    path = bus.add(REMOTE, name="Remote", klass=0x00050C)
    bus.fail["Pair"] = bt.BusError("x", "org.bluez.Error.AlreadyExists")
    bus.fail["Connect"] = bt.BusError("x", "org.bluez.Error.Failed")
    blue = make(bus, clock, auto=False)
    blue.tick()
    # AlreadyExists: it got paired (and bonded) since the list was read.
    bus.objects[path][bt.DEVICE].update(Paired=v("b", True), Bonded=v("b", True))
    blue.pair(REMOTE)
    run_jobs(blue)
    assert (path, "Set", ("Trusted", True)) in bus.calls
    assert blue.toasts == ["Paired Remote"]
    assert blue.jobs == {}


def test_bad_or_unknown_addresses_are_refused(bus, clock):
    blue = make(bus, clock)
    blue.tick()
    for address in (None, "", "nope", "AA:BB:CC:DD:EE", "../../x", PAD):
        with pytest.raises(ValueError):
            blue.pair(address)
        with pytest.raises(ValueError):
            blue.forget(address)


def test_forget_removes_and_is_not_auto_paired_back(bus, clock):
    path = bus.add(PAD, name="Pad", icon="input-gaming", paired=True)
    blue = make(bus, clock)
    blue.tick()
    view = blue.forget(PAD)
    assert (ADAPTER, "RemoveDevice", (path,)) in bus.calls
    assert view["devices"] == []
    # The pad is still in pairing mode nearby: auto-pair leaves it alone.
    bus.add(PAD, name="Pad", icon="input-gaming")
    blue.tick()
    assert blue.jobs_run == []


def test_battery_from_bluez_for_connected_devices(bus, clock):
    path = bus.add(PAD, name="Pad", icon="input-gaming", paired=True, connected=True, rssi=None)
    bus.objects[path][bt.BATTERY] = {"Percentage": v("y", 64)}
    asleep = bus.add(MOUSE, name="Mouse", icon="input-mouse", paired=True, rssi=None)
    bus.objects[asleep][bt.BATTERY] = {"Percentage": v("y", 30)}
    bus.add(REMOTE, name="Remote", icon="input-gaming", paired=True, connected=True, rssi=None)
    blue = make(bus, clock, auto=False)
    assert blue.batteries() == {}  # nothing known before the first tick
    blue.tick()
    assert blue.batteries() == {PAD: 64}
    batteries = {d["name"]: d["battery"] for d in blue.view()["devices"]}
    assert batteries == {"Pad": 64, "Remote": None, "Mouse": None}


def test_disconnect_keeps_the_pairing(bus, clock):
    path = bus.add(PAD, name="Pad", icon="input-gaming", paired=True, connected=True, rssi=None)
    blue = make(bus, clock, auto=False)
    blue.tick()
    view = blue.disconnect(PAD)
    assert (path, "Disconnect", ()) in bus.calls
    assert [(d["paired"], d["connected"]) for d in view["devices"]] == [(True, False)]
    with pytest.raises(ValueError):
        blue.disconnect(PAD)  # not connected any more
    bus.objects[path][bt.DEVICE]["Connected"] = v("b", True)
    blue.tick()
    bus.fail["Disconnect"] = bt.BusError("x", "org.bluez.Error.Failed")
    with pytest.raises(LookupError):
        blue.disconnect(PAD)


def test_forget_refused_by_bluez(bus, clock):
    bus.add(PAD, name="Pad", icon="input-gaming", paired=True)
    bus.fail["RemoveDevice"] = bt.BusError("x", "org.bluez.Error.DoesNotExist")
    blue = make(bus, clock)
    blue.tick()
    with pytest.raises(LookupError):
        blue.forget(PAD)


def test_no_bus_is_not_available_and_retries_later(clock):
    tries = []

    def factory():
        tries.append(1)
        raise bt.BusError("no system bus (FileNotFoundError)")

    blue = bt.Bluetooth(bus_factory=factory, clock=clock, start=lambda fn: None)
    blue.tick()
    blue.tick()
    assert len(tries) == 1
    view = blue.view()
    assert view["available"] is False and view["problem"] == "no Bluetooth on this machine"
    clock.now += bt.RECONNECT_SECONDS + 1
    blue.tick()
    assert len(tries) == 2


def test_no_adapter(bus, clock):
    del bus.objects[ADAPTER]
    blue = make(bus, clock)
    blue.tick()
    assert blue.view() == {"available": False, "problem": "no Bluetooth adapter",
                           "scanning": False, "devices": []}


# --- what the TV home says about a controller (ADR 0038 amendment) -----------


def test_controller_state_looking_when_nothing_is_connected(bus, clock):
    blue = make(bus, clock)
    blue.tick()
    assert blue.controller_state() == (False, "looking", None)


def test_controller_state_says_nothing_until_the_first_tick(bus, clock):
    # A runner restart must not flash "No controller" before BlueZ was read.
    blue = make(bus, clock)
    assert blue.controller_state() == (True, "", None)
    blue.tick()
    assert blue.controller_state() == (False, "looking", None)


def test_controller_state_ends_off_when_the_bus_never_came(clock):
    def factory():
        raise bt.BusError("no system bus (FileNotFoundError)")

    blue = bt.Bluetooth(bus_factory=factory, clock=clock, start=lambda fn: None)
    assert blue.controller_state() == (True, "", None)
    blue.tick()
    assert blue.controller_state() == (False, "off", None)


def test_the_home_state_never_waits_for_a_tick(bus, clock):
    # A tick's D-Bus calls can hold self.lock for 10 s; /home must not queue
    # behind them (the shell gives up after 10 s).
    blue = make(bus, clock)
    blue.tick()
    with blue.lock:
        assert blue.controller_state() == (False, "looking", None)


def test_controller_state_pairing_names_the_device(bus, clock):
    bus.add(PAD, name="Pad", icon="input-gaming")
    blue = make(bus, clock)
    blue.tick()  # auto-pair starts a job
    assert blue.jobs.get(PAD) == "pairing"
    assert blue.controller_state() == (False, "pairing", "Pad")


def test_controller_state_off_without_an_adapter(bus, clock):
    del bus.objects[ADAPTER]
    blue = make(bus, clock)
    blue.tick()
    assert blue.controller_state() == (False, "off", None)


def test_controller_state_off_with_auto_pair_turned_off(bus, clock):
    blue = make(bus, clock, auto=False)
    blue.tick()
    assert blue.controller_state() == (False, "off", None)


def test_controller_state_says_an_input_is_paired_even_asleep(bus, clock):
    # A paired pad that went to sleep is normal: pressing it wakes it, so it
    # must not bring the "No controller" panel back.
    bus.add(PAD, name="Pad", icon="input-gaming", paired=True, connected=False)
    blue = make(bus, clock)
    blue.tick()
    assert blue.controller_state() == (True, "", None)
    bus.objects[f"{ADAPTER}/dev_{PAD.replace(':', '_')}"][bt.DEVICE]["Connected"] = v("b", True)
    blue.tick()
    assert blue.controller_state() == (True, "", None)


def test_a_lost_bus_starts_over(bus, clock):
    bus.add(PAD, name="Pad", icon="input-gaming", paired=True, connected=True)
    blue = make(bus, clock)
    blue.scan()
    assert blue.scanning_by_us
    bus.fail["GetManagedObjects"] = bt.BusError("gone", "gone")
    blue.tick()
    assert blue.bus is None and not blue.scanning_by_us and bus.closed == 1
    del bus.fail["GetManagedObjects"]
    clock.now += bt.RECONNECT_SECONDS + 1
    blue.tick()
    assert blue.scanning_by_us
    assert bus.methods().count("StartDiscovery") == 2


# --- the API ----------------------------------------------------------------


@pytest.fixture
def api_url(bus, clock):
    fake = FakeRunner()
    blue = make(bus, clock, auto=False)
    bus.add(REMOTE, name="Remote", klass=0x00050C)
    srv = api.make_api(fake, "127.0.0.1", 0, FakeScreens(fake), blue)
    yield serve(srv), blue
    srv.shutdown()
    srv.server_close()


def test_api_lists_scans_pairs_and_forgets(api_url, bus):
    url, blue = api_url
    blue.tick()
    code, body = request(url + "/bluetooth")
    assert code == 200 and body["devices"][0]["name"] == "Remote"
    code, body = request(url + "/screens/d0123456789ab/bluetooth", "POST", {"op": "scan"})
    assert code == 200 and body["scanning"] is True
    code, body = request(url + "/bluetooth", "POST", {"op": "pair", "address": REMOTE})
    assert code == 200 and body["devices"][0]["state"] == "pairing"
    run_jobs(blue)
    blue.tick()
    assert body_of(request(url + "/bluetooth"))["devices"][0]["connected"] is True
    code, body = request(url + "/bluetooth", "POST", {"op": "disconnect", "address": REMOTE})
    assert code == 200 and body["devices"][0]["connected"] is False
    code, body = request(url + "/bluetooth", "POST", {"op": "forget", "address": REMOTE})
    assert code == 200 and body["devices"] == []


def body_of(reply):
    code, body = reply
    assert code == 200
    return body


def test_api_errors(api_url, bus):
    url, blue = api_url
    blue.tick()
    assert request(url + "/bluetooth", "POST", {"op": "dance"})[0] == 400
    assert request(url + "/bluetooth", "POST", {"op": "pair", "address": "x"})[0] == 400
    bus.add(PAD, name="Pad", icon="input-gaming", paired=True)
    blue.tick()
    bus.fail["RemoveDevice"] = bt.BusError("x", "org.bluez.Error.Failed")
    assert request(url + "/bluetooth", "POST", {"op": "forget", "address": PAD})[0] == 409


def test_api_without_bluetooth():
    fake = FakeRunner()
    srv = api.make_api(fake, "127.0.0.1", 0, FakeScreens(fake))
    url = serve(srv)
    try:
        code, body = request(url + "/bluetooth")
        assert code == 200 and body["available"] is False
    finally:
        srv.shutdown()
        srv.server_close()


HID = ["00001124-0000-1000-8000-00805f9b34fb"]


def test_a_pairing_without_a_bond_is_undone(bus, clock):
    path = bus.add(PAD, name="Pad", icon="input-gaming", uuids=HID)
    bus.no_bond = True
    blue = make(bus, clock)
    blue.tick()
    run_jobs(blue)
    assert (ADAPTER, "RemoveDevice", (path,)) in bus.calls
    assert "Connect" not in bus.methods()
    assert path not in bus.objects
    assert blue.jobs[PAD] == "it did not keep the pairing"


def test_a_bonded_pairing_connects(bus, clock):
    path = bus.add(PAD, name="Pad", icon="input-gaming", uuids=HID)
    blue = make(bus, clock)
    blue.tick()
    run_jobs(blue)
    assert "RemoveDevice" not in bus.methods()
    assert (path, "Connect", ()) in bus.calls


def test_a_paired_unbonded_hid_device_is_forgotten_after_a_grace(bus, clock):
    path = bus.add(PAD, name="Pad", icon="input-gaming", paired=True, bonded=False, uuids=HID)
    blue = make(bus, clock, auto=False)
    blue.tick()
    assert "RemoveDevice" not in bus.methods()
    clock.now += bt.UNBONDED_GRACE_SECONDS + 1
    blue.tick()
    assert (ADAPTER, "RemoveDevice", (path,)) in bus.calls


def test_unbonded_heal_spares_bonded_non_hid_and_pairing_devices(bus, clock):
    bus.add(PAD, name="Pad", icon="input-gaming", paired=True, uuids=HID)  # bonded
    bus.add(PHONE, name="Phone", icon="phone", paired=True, bonded=False)  # not HID
    bus.add(REMOTE, name="Remote", klass=0x00050C, paired=True, bonded=False, uuids=HID)
    blue = make(bus, clock, auto=False)
    blue.jobs[REMOTE] = "pairing"
    blue.tick()
    clock.now += bt.UNBONDED_GRACE_SECONDS + 1
    blue.tick()
    assert "RemoveDevice" not in bus.methods()


def test_older_bluez_without_bonded_counts_paired_as_bonded():
    objects = {ADAPTER: {bt.ADAPTER: {"Powered": v("b", True)}},
               ADAPTER + "/dev_X": {bt.DEVICE: {k: val for k, val in device(PAD, paired=True).items()
                                                if k != "Bonded"}}}
    _, _, devices = bt.parse(objects)
    assert devices[0]["bonded"] is True


def test_agent_says_yes_only_to_bluez_for_the_device_being_paired(bus, clock):
    pad = bus.add(PAD, name="Pad", icon="input-gaming")
    other = bus.add(PHONE, name="Phone", icon="phone")
    paired = bus.add(REMOTE, name="Remote", klass=0x00050C, paired=True)
    blue = make(bus, clock, auto=False)
    blue.tick()
    blue.jobs[PAD] = "pairing"
    ok = bt.agent_answer
    assert ok("RequestConfirmation", pad, True, blue.allows) is None
    assert ok("RequestAuthorization", pad, True, blue.allows) is None
    assert ok("RequestConfirmation", pad, False, blue.allows) == bt.REJECTED
    assert ok("RequestConfirmation", other, True, blue.allows) == bt.REJECTED
    assert ok("RequestAuthorization", paired, True, blue.allows) == bt.REJECTED
    assert ok("AuthorizeService", paired, True, blue.allows) is None
    assert ok("AuthorizeService", other, True, blue.allows) == bt.REJECTED
    assert ok("RequestPinCode", pad, True, blue.allows) == bt.REJECTED
    assert ok("RequestPasskey", pad, True, blue.allows) == bt.REJECTED
    assert ok("Release", None, True, blue.allows) is None
    assert ok("Cancel", None, True, blue.allows) is None
    assert ok("Bogus", None, True, blue.allows) == "org.freedesktop.DBus.Error.UnknownMethod"


def test_auto_pair_says_why_it_skips_once_per_reason(bus, clock, capsys):
    # Owner: auto-pair "took ages". The log says why, with no name or address.
    path = bus.add(PAD, icon="input-gaming")  # no Name yet
    blue = make(bus, clock)
    blue.tick()
    blue.tick()
    err = capsys.readouterr().out
    assert err.count("auto-pair skipping a pad: no name yet") == 1
    assert PAD not in err
    bus.objects[path] = {bt.DEVICE: device(PAD, name="Pad", icon="input-gaming")}
    bus.fail["Pair"] = bt.BusError("x", "org.bluez.Error.AuthenticationFailed")
    blue.tick()
    run_jobs(blue)
    clock.now += 60
    blue.tick()
    clock.now += 60
    blue.tick()  # the minutes counted down: the same reason, no new line
    err = capsys.readouterr().out
    assert err.count("auto-pair skipping a pad: tried before, next try in 9 min") == 1
    assert "next try in 8 min" not in err and "Pad" not in err.split("auto-pair skipping")[-1]
