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

    def __init__(self, managed):
        self.managed = managed
        self.calls = []

    def call(self, path, interface, method, signature="", body=(), timeout=5.0):
        self.calls.append((path, interface, method, signature, body))
        if method == "GetManagedObjects":
            return (self.managed,)
        if method == "StartNotify":
            raise bluez.BusError("not now", "org.bluez.Error.Failed")
        if method == "WriteValue":
            return ()
        raise AssertionError(f"unexpected call {method}")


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
