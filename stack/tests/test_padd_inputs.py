"""padd tells the runner which inputs play where (POST /inputs, ADR 0038).

The TV's home says when nothing can drive it only while padd holds nothing and
nothing is paired; every home draws its controller indicator from `screens`. A
change goes at once, the same body again every 30 s (a restarted runner keeps
none), and a failure is logged once per streak.
"""
import padd
from router import Router


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def make(sent, clock=None, reply=True):
    clock = clock or Clock()

    def post(url, body):
        sent.append((url, body))
        return reply if isinstance(reply, bool) else reply.pop(0)

    return padd.Inputs("http://runner:8980/", post=post, clock=clock), clock


PAD1 = {"kind": "pad", "player": 1, "battery": 60, "charging": False}


def test_a_first_body_goes_at_once_then_a_change_and_back():
    sent = []
    inputs, clock = make(sent)
    inputs.update(0, 0)
    assert sent == [("http://runner:8980/inputs", {"pads": 0, "keys": 0, "screens": {}})]
    clock.now += 29
    inputs.update(0, 0)  # no change, not 30 s yet
    assert len(sent) == 1
    inputs.update(1, 0, {"tv": [PAD1]})  # a pad: at once, so the home shows it
    assert sent[-1][1] == {"pads": 1, "keys": 0, "screens": {"tv": [PAD1]}}
    clock.now += 10
    inputs.update(1, 0, {"tv": [PAD1]})  # the same, and the change was 10 s ago
    assert len(sent) == 2
    clock.now += padd.INPUTS_REPEAT
    inputs.update(1, 0, {"tv": [PAD1]})  # the same again after 30 s
    assert len(sent) == 3
    inputs.update(1, 0, {"tv": [dict(PAD1, battery=40)]})  # a battery change is a change
    assert len(sent) == 4


def test_a_refused_post_is_retried_on_the_next_pass():
    # Compose starts padd and the runner together: the first post can land
    # before the runner listens. It is not "sent" until the runner took it.
    sent = []
    inputs, clock = make(sent, reply=[False, True])
    inputs.update(0, 0)
    assert len(sent) == 1
    clock.now += padd.INPUTS_EVERY
    inputs.update(0, 0)
    assert len(sent) == 2  # the same body, retried at once
    clock.now += 29
    inputs.update(0, 0)  # the success is what starts the 30 s clock
    assert len(sent) == 2


def test_a_failure_is_logged_once_per_streak(capsys):
    sent = []
    inputs, clock = make(sent, reply=False)
    inputs.update(0, 0)
    inputs.update(1, 0)
    inputs.update(2, 0)
    out = capsys.readouterr().err
    assert out.count("inputs:") == 1
    assert len(sent) == 3


def test_a_post_that_raises_never_ends_the_loop():
    def post(url, body):
        raise OSError("runner gone")

    inputs = padd.Inputs("http://runner:8980", post=post, clock=Clock())
    inputs.update(0, 0)  # no exception escapes
    inputs.update(0, 0)


class FakeRouter:
    def __init__(self, players, target="tv"):
        self._players = players
        self.target = target

    def players(self):
        return self._players

    def input_screen(self, home):
        assert home == "tv"
        return self.target


def test_screen_inputs_groups_pads_by_the_screen_they_play_on():
    router = FakeRouter([
        ("/dev/input/event20", "tv", 2),
        ("remote:dabc:0", "tv", 1),  # a device that joined the TV plays there
        ("remote:dbbb:0", "dbbb", 1),
    ])
    batteries = {"remote:dabc:0": (55, True)}
    families = {"remote:dabc:0": "playstation"}
    got = padd.screen_inputs(router, lambda path: batteries.get(path, (None, False)), [],
                             pad_family=lambda path: families.get(path, "xbox"))
    assert got == {
        "tv": [{"kind": "pad", "player": 1, "battery": 55, "charging": True,
                "family": "playstation"},
               {"kind": "pad", "player": 2, "battery": None, "charging": False,
                "family": "xbox"}],
        "dbbb": [{"kind": "pad", "player": 1, "battery": None, "charging": False,
                  "family": "xbox"}],
    }


def test_pad_families_follow_the_maker():
    # ADR 0046: Sony and Nintendo name the letters on their pads; everything
    # else, and an id the kernel does not give, reads as Xbox.
    assert padd.pad_family(0x054C) == "playstation"
    assert padd.pad_family(0x057E) == "nintendo"
    assert padd.pad_family(0x045E) == "xbox"  # Microsoft
    assert padd.pad_family(None) == "xbox"


def test_a_remote_pad_keeps_the_family_moonlight_named():
    class _Router:
        def real_added(self, *args, **kwargs):
            pass

        def real_removed(self, *args):
            pass

    remote = padd.Remote(_Router())
    remote.remote_message({"op": "arrive", "device": "dabc", "pad": 0, "family": "nintendo"})
    assert remote.family("remote:dabc:0") == "nintendo"
    # A server from before ADR 0046 sends no family: Xbox, the old look.
    remote.remote_message({"op": "arrive", "device": "dabc", "pad": 1})
    assert remote.family("remote:dabc:1") == "xbox"
    # A leave forgets it, so a reconnect cannot keep a stale label.
    remote.remote_message({"op": "leave", "device": "dabc", "pad": 0})
    assert remote.family("remote:dabc:0") == "xbox"


def test_a_host_pad_s_bluetooth_address_goes_along_when_known():
    router = FakeRouter([("/dev/input/event20", "tv", 1), ("/dev/input/event21", "tv", 2)])
    addresses = {"/dev/input/event20": "AA:BB:CC:DD:EE:01"}
    got = padd.screen_inputs(router, lambda path: (None, False), [], addresses.get)
    assert got == {"tv": [
        {"kind": "pad", "player": 1, "battery": None, "charging": False, "family": "xbox",
         "address": "AA:BB:CC:DD:EE:01"},
        {"kind": "pad", "player": 2, "battery": None, "charging": False, "family": "xbox"}]}


def test_host_keyboards_and_remotes_go_where_the_tv_types():
    router = FakeRouter([], target="dabc")  # a TV pad joined the device dabc
    got = padd.screen_inputs(router, lambda path: (None, False), ["keyboard", "remote"])
    assert got == {"dabc": [
        {"kind": "keyboard", "player": None, "battery": None, "charging": False},
        {"kind": "remote", "player": None, "battery": None, "charging": False}]}


def test_router_players_lists_where_each_real_pad_plays():
    made = []
    router = Router(lambda c, p: made.append((c, p)) or _Pad(), lambda c, p: None,
                    lambda c, p: None, lambda s: None, spawn=lambda job: job())
    router.set_front("tv", "couchdogs-tv-shell", "short")
    router.real_added("/dev/input/event20")
    assert router.players() == [("/dev/input/event20", "tv", 1)]


class _Pad:
    def set(self, state):
        pass

    def nodes(self):
        return []

    def close(self):
        pass


def _supply(root, node, name, capacity=None, status=None):
    folder = root / "class/input" / node / "device/device/power_supply" / name
    folder.mkdir(parents=True)
    if capacity is not None:
        (folder / "capacity").write_text(f"{capacity}\n")
    if status is not None:
        (folder / "status").write_text(f"{status}\n")


def test_host_pad_battery_comes_from_the_kernel(tmp_path):
    pads = padd.Pads(Router(lambda c, p: _Pad(), lambda c, p: None, lambda c, p: None,
                            lambda s: None, spawn=lambda job: job()),
                     sysfs=str(tmp_path), list_nodes=lambda: [])
    assert pads.battery("/dev/input/event7") == (None, False)  # no power_supply
    _supply(tmp_path, "event7", "hid-aa-battery", capacity=80, status="Charging")
    assert pads.battery("/dev/input/event7") == (80, True)
    _supply(tmp_path, "event8", "hid-bb-battery", capacity=140, status="Discharging")
    assert pads.battery("/dev/input/event8") == (100, False)
    _supply(tmp_path, "event9", "hid-cc-battery")  # no capacity file: unknown
    assert pads.battery("/dev/input/event9") == (None, False)


def test_host_pad_address_is_its_hid_uniq_when_that_is_a_mac(tmp_path):
    pads = padd.Pads(Router(lambda c, p: _Pad(), lambda c, p: None, lambda c, p: None,
                            lambda s: None, spawn=lambda job: job()),
                     sysfs=str(tmp_path), list_nodes=lambda: [])
    assert pads.address("/dev/input/event7") is None  # no uniq file
    for node, uniq in (("event7", "aa:bb:cc:dd:ee:01\n"), ("event8", "\n"), ("event9", "SN-1234")):
        folder = tmp_path / "class/input" / node / "device"
        folder.mkdir(parents=True)
        (folder / "uniq").write_text(uniq)
    assert pads.address("/dev/input/event7") == "AA:BB:CC:DD:EE:01"
    assert pads.address("/dev/input/event8") is None  # a wired pad: empty
    assert pads.address("/dev/input/event9") is None  # a serial, not an address
