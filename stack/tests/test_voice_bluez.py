"""BlueZ parsing and signal routing with fakes: no D-Bus, no jeepney."""
from types import SimpleNamespace

import bluez
from bluez import Bluez

DEVICE_PATH = "/org/bluez/hci0/dev_AA"
SERVICE_PATH = DEVICE_PATH + "/services/service0001"
TX_PATH = SERVICE_PATH + "/char0002"
AUDIO_PATH = SERVICE_PATH + "/char0003"
CONTROL_PATH = SERVICE_PATH + "/char0004"


def objects(connected=True):
    return {
        DEVICE_PATH: {bluez.DEVICE: {"Address": ("s", "AA"), "Connected": ("b", connected)}},
        SERVICE_PATH: {bluez.GATT_SERVICE: {"UUID": ("s", bluez.SERVICE)}},
        TX_PATH: {bluez.CHARACTERISTIC: {"Service": ("o", SERVICE_PATH), "UUID": ("s", bluez.TX)}},
        AUDIO_PATH: {bluez.CHARACTERISTIC: {"Service": ("o", SERVICE_PATH), "UUID": ("s", bluez.AUDIO)}},
        CONTROL_PATH: {bluez.CHARACTERISTIC: {"Service": ("o", SERVICE_PATH), "UUID": ("s", bluez.CONTROL)}},
    }


def signal(member, path, body):
    return SimpleNamespace(
        header=SimpleNamespace(message_type=bluez.SIGNAL,
                               fields={bluez.FIELD_PATH: path, bluez.FIELD_MEMBER: member}),
        body=body)


def make(gone=None, control=None, audio=None, logs=None):
    return Bluez(control or (lambda remote, data: None),
                 audio or (lambda remote, data: None),
                 gone or (lambda remote: None),
                 (logs if logs is not None else []).append)


def test_value_reads_jeepney_variants_and_plain_values():
    assert bluez._value({"UUID": ("s", bluez.SERVICE)}, "UUID") == bluez.SERVICE
    assert bluez._value({"Connected": True}, "Connected") is True
    assert bluez._value({}, "Missing", "default") == "default"


def test_chars_for_finds_only_a_complete_connected_service():
    found = bluez.chars_for(objects())
    assert set(found) == {DEVICE_PATH}
    assert found[DEVICE_PATH]["tx"][0] == TX_PATH
    assert found[DEVICE_PATH]["audio"][0] == AUDIO_PATH
    assert found[DEVICE_PATH]["control"][0] == CONTROL_PATH

    assert bluez.chars_for(objects(connected=False)) == {}
    incomplete = objects()
    del incomplete[CONTROL_PATH]
    assert bluez.chars_for(incomplete) == {}


def test_connected_false_leads_to_gone_and_clears_the_remote():
    gone = []
    service = make(gone=gone.append)
    service._ready.add(DEVICE_PATH)
    service._tx[DEVICE_PATH] = TX_PATH
    service._chars[TX_PATH] = (DEVICE_PATH, "tx")

    service._handle(signal("PropertiesChanged", DEVICE_PATH,
                           [bluez.DEVICE, {"Connected": ("b", False)}, []]))

    assert gone == [DEVICE_PATH]
    assert DEVICE_PATH not in service._ready
    assert DEVICE_PATH not in service._tx
    assert TX_PATH not in service._chars


def test_interfaces_removed_body_is_a_path_and_a_list():
    gone = []
    service = make(gone=gone.append)
    service._ready.add(DEVICE_PATH)

    service._handle(signal("InterfacesRemoved", "/",
                           [DEVICE_PATH, [bluez.DEVICE, bluez.PROPERTIES]]))

    assert gone == [DEVICE_PATH]
    assert DEVICE_PATH not in service._ready


def test_value_changes_route_audio_and_control_and_ignore_unknown_paths():
    got = []
    service = make(control=lambda remote, data: got.append(("control", remote, data)),
                   audio=lambda remote, data: got.append(("audio", remote, data)))
    service._chars[AUDIO_PATH] = (DEVICE_PATH, "audio")
    service._chars[CONTROL_PATH] = (DEVICE_PATH, "control")

    service._handle(signal("PropertiesChanged", AUDIO_PATH,
                           [bluez.CHARACTERISTIC, {"Value": ("ay", b"\x01\x02")}, []]))
    service._handle(signal("PropertiesChanged", CONTROL_PATH,
                           [bluez.CHARACTERISTIC, {"Value": ("ay", b"\x08")}, []]))
    service._handle(signal("PropertiesChanged", "/org/bluez/hci0/dev_BB/unknown",
                           [bluez.CHARACTERISTIC, {"Value": ("ay", b"\x03")}, []]))
    service._handle(SimpleNamespace(header=SimpleNamespace(message_type=2, fields={}), body=[]))

    assert got == [("audio", DEVICE_PATH, b"\x01\x02"),
                   ("control", DEVICE_PATH, b"\x08")]


class FakeCall:
    """The methods _refresh and _start use, recording every call."""

    def __init__(self, managed, notify_ok=False):
        self.managed = managed
        self.notify_ok = notify_ok
        self.calls = []

    def call(self, path, interface, method, signature="", body=(), timeout=5.0):
        self.calls.append((path, interface, method, signature, body))
        if method == "GetManagedObjects":
            return (self.managed,)
        if method == "StartNotify":
            if not self.notify_ok:
                raise bluez.BusError("not now", "org.bluez.Error.Failed")
            return ()
        if method == "WriteValue":
            return ()
        raise AssertionError(f"unexpected call {method}")


class ScanTimeout:
    def call(self, *_args, **_kwargs):
        raise bluez.BusError("slow scan", "timeout")


class Stop:
    """Records a wait instead of sleeping; setting it lets _loop return."""

    def __init__(self):
        self.stopped = False
        self.waits = []

    def is_set(self):
        return self.stopped

    def wait(self, seconds):
        self.waits.append(seconds)
        self.stopped = True


class FakeSignal:
    def __init__(self, message, stop):
        self.message = message
        self.stop = stop

    def receive(self, timeout):
        self.stop.stopped = True  # one message, then the loop ends
        return self.message


def test_a_failed_scan_keeps_receiving_signals():
    got = []
    service = make(audio=lambda remote, data: got.append((remote, data)))
    service._chars[AUDIO_PATH] = (DEVICE_PATH, "audio")
    service._call = ScanTimeout()
    stop = Stop()
    service._signal = FakeSignal(
        signal("PropertiesChanged", AUDIO_PATH,
               [bluez.CHARACTERISTIC, {"Value": ("ay", b"\x01")}, []]), stop)

    service._loop(stop)

    assert got == [(DEVICE_PATH, b"\x01")]
    assert stop.waits == []  # a failed scan must not stop the signal reader


def test_get_caps_goes_once_per_connection_when_notify_keeps_failing():
    logs = []
    service = make(logs=logs)
    service._call = FakeCall(objects())

    service._refresh()
    service._refresh()

    caps = [call for call in service._call.calls
            if call[2] == "WriteValue" and call[4][0] == bluez.GET_CAPS]
    assert len(caps) == 1
    assert DEVICE_PATH not in service._ready
    assert sum(call[2] == "StartNotify" for call in service._call.calls) == 4


def test_a_never_ready_remote_gets_get_caps_again_after_it_disappears():
    service = make()
    service._call = FakeCall(objects())

    service._refresh()  # StartNotify keeps failing, GET_CAPS went through
    assert DEVICE_PATH not in service._ready
    service._call.managed = {}  # the remote left before it was ever ready
    service._refresh()
    service._call.managed = objects()  # it came back on the same bus
    service._refresh()

    caps = [call for call in service._call.calls
            if call[2] == "WriteValue" and call[4][0] == bluez.GET_CAPS]
    assert len(caps) == 2


def test_an_unknown_value_asks_for_an_immediate_scan():
    service = make()
    service._handle(signal("PropertiesChanged", "/org/bluez/hci0/dev_BB/unknown",
                           [bluez.CHARACTERISTIC, {"Value": ("ay", b"\x01")}, []]))
    assert service._scan_now


def test_connected_true_asks_for_a_scan_before_the_first_value(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(bluez.time, "monotonic", lambda: clock[0])
    got = []
    service = make(audio=lambda remote, data: got.append((remote, data)))
    call = FakeCall({})  # the initial scan still sees the old, empty link
    service._call = call
    stop = Stop()
    connected = signal("PropertiesChanged", DEVICE_PATH,
                       [bluez.DEVICE, {"Connected": ("b", True)}, []])
    value = signal("PropertiesChanged", AUDIO_PATH,
                   [bluez.CHARACTERISTIC, {"Value": ("ay", b"\x07")}, []])

    class Signal:
        def __init__(self):
            self.seen = 0

        def receive(self, timeout):
            clock[0] += 0.5
            self.seen += 1
            if self.seen == 1:
                call.managed = objects()  # the remote has just reconnected
                return connected
            if self.seen == 2:
                return value
            stop.stopped = True
            raise TimeoutError

    service._signal = Signal()
    service._loop(stop)

    assert got == [(DEVICE_PATH, b"\x07")]


def test_remote_ready_and_gone_are_logged_by_object_path():
    logs = []
    service = make(logs=logs)
    service._call = FakeCall(objects(), notify_ok=True)

    service._refresh()
    service._handle(signal("PropertiesChanged", DEVICE_PATH,
                           [bluez.DEVICE, {"Connected": ("b", False)}, []]))

    assert any(f"remote ready: {DEVICE_PATH}" in line for line in logs)
    assert any(f"remote gone: {DEVICE_PATH}" in line for line in logs)


def test_on_ready_is_told_once_per_connection():
    # The runner learns from it that the household has a mic remote.
    ready = []
    service = Bluez(lambda *a: None, lambda *a: None, lambda *a: None,
                    lambda m: None, ready.append)
    service._call = FakeCall(objects(), notify_ok=True)

    service._refresh()
    service._refresh()

    assert ready == [DEVICE_PATH]


def test_a_failing_notify_is_logged_once_per_remote():
    logs = []
    service = make(logs=logs)
    service._call = FakeCall(objects())  # StartNotify always fails

    service._refresh()
    service._refresh()

    assert sum("notify failed" in line for line in logs) == 1


def test_remote_for_maps_a_bluetooth_address_to_its_ready_remote():
    b = Bluez(lambda *a: None, lambda *a: None, lambda *a: None, lambda m: None)
    remote = "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF"
    b._ready = {remote}
    assert b.remote_for("aa:bb:cc:dd:ee:ff") == remote
    assert b.remote_for("11:22:33:44:55:66") is None
    assert b.remote_for("") == remote  # padd saw no address: the one remote
    b._ready = {remote, "/org/bluez/hci0/dev_11_22_33_44_55_66"}
    assert b.remote_for("") is None


def test_a_real_jeepney_signal_reaches_the_session():
    # The fakes once shared a wrong SIGNAL constant with the code, so every
    # real signal was dropped on the host while the tests passed.
    from jeepney import DBusAddress, new_signal
    from jeepney.low_level import Parser

    seen = []
    b = Bluez(lambda remote, data: seen.append((remote, data)), lambda *a: None,
              lambda *a: None, lambda m: None)
    b._chars = {CONTROL_PATH: (DEVICE_PATH, "control")}
    message = new_signal(DBusAddress(CONTROL_PATH, interface=bluez.PROPERTIES),
                         "PropertiesChanged", "sa{sv}as",
                         (bluez.CHARACTERISTIC, {"Value": ("ay", b"\x04\xff\x02\x01")}, []))
    parser = Parser()
    parser.add_data(message.serialise(serial=1))
    b._handle(parser.get_next_message())
    assert seen == [(DEVICE_PATH, b"\x04\xff\x02\x01")]
