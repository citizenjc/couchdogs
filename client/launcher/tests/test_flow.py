from couchdogs_launcher.discovery import Server
from couchdogs_launcher.flow import Flow

LIVING_ROOM = Server("Living room", "192.0.2.10", 47989)
SAVED = {"server_name": "Living room", "address": "192.0.2.10", "moonlight": ["moonlight"]}


def test_start_without_moonlight():
    flow = Flow()
    assert flow.start(SAVED, None) is None
    assert flow.state == "no_moonlight"


def test_start_with_saved_server_goes_to_countdown():
    flow = Flow()
    flow.start(SAVED, ["moonlight"])
    assert flow.state == "countdown"
    assert flow.server == LIVING_ROOM


def test_start_without_saved_server_goes_to_picking():
    flow = Flow()
    flow.start({}, ["moonlight"])
    assert flow.state == "picking"
    assert flow.servers == []


def test_servers_found_in_picking():
    flow = Flow()
    flow.start({}, ["moonlight"])
    assert flow.servers_found([LIVING_ROOM]) is None
    assert flow.servers == [LIVING_ROOM]


def test_servers_found_refreshes_a_changed_address():
    # Review focus: DHCP gave the saved server a new address; mDNS found it
    # again by name and the flow keeps the fresh address instead of failing.
    flow = Flow()
    flow.start(SAVED, ["moonlight"])
    moved = Server("Living room", "192.0.2.55", 47989)
    flow.servers_found([Server("Other", "192.0.2.99", 47989), moved])
    assert flow.server == moved


def test_servers_found_keeps_saved_when_not_on_the_lan():
    flow = Flow()
    flow.start(SAVED, ["moonlight"])
    flow.servers_found([])
    assert flow.server == LIVING_ROOM


def test_pick_then_paired_goes_to_countdown():
    flow = Flow()
    flow.start({}, ["moonlight"])
    assert flow.pick(LIVING_ROOM) is None
    assert flow.paired(True) is None
    assert flow.state == "countdown"
    assert flow.server == LIVING_ROOM


def test_pick_unpaired_runs_pair():
    flow = Flow()
    flow.start({}, ["moonlight"])
    flow.pick(LIVING_ROOM)
    command = flow.paired(False)
    assert flow.state == "pairing"
    assert command == ("pair", flow.pin)
    assert len(flow.pin) == 4 and flow.pin.isdigit()


def test_pair_success_goes_to_countdown():
    flow = Flow()
    flow.start({}, ["moonlight"])
    flow.pick(LIVING_ROOM)
    flow.paired(False)
    assert flow.paired(True) is None
    assert flow.state == "countdown"
    assert flow.server == LIVING_ROOM


def test_pair_failure_goes_to_error_with_reason():
    flow = Flow()
    flow.start({}, ["moonlight"])
    flow.pick(LIVING_ROOM)
    flow.paired(False)
    assert flow.paired(False, "Error transferring") is None
    assert flow.state == "error"
    assert flow.reason == "Error transferring"


def test_try_again_restarts_the_pair():
    flow = Flow()
    flow.start({}, ["moonlight"])
    flow.pick(LIVING_ROOM)
    flow.paired(False)
    flow.paired(False, "Error transferring")
    assert flow.pick(LIVING_ROOM) is None
    command = flow.paired(False)
    assert flow.state == "pairing"
    assert command == ("pair", flow.pin)
    assert len(flow.pin) == 4 and flow.pin.isdigit()  # a new attempt PIN


def test_countdown_done_runs_stream():
    flow = Flow()
    flow.start(SAVED, ["moonlight"])
    assert flow.countdown_done() == ("stream",)
    assert flow.state == "streaming"


def test_cancel_during_countdown_goes_to_after_stream():
    flow = Flow()
    flow.start(SAVED, ["moonlight"])
    assert flow.cancel() is None
    assert flow.state == "after_stream"
    # nothing schedules a stream after a cancel
    assert flow.countdown_done() is None


def test_cancel_during_pairing_backs_out_to_picking():
    flow = Flow()
    flow.start({}, ["moonlight"])
    flow.pick(LIVING_ROOM)
    flow.paired(False)
    assert flow.cancel() is None
    assert flow.state == "picking"


def test_stream_ended_any_code_goes_to_after_stream():
    flow = Flow()
    flow.start(SAVED, ["moonlight"])
    flow.countdown_done()
    for code in (0, 1, -15, 255):
        ended = Flow()
        ended.start(SAVED, ["moonlight"])
        ended.countdown_done()
        assert ended.stream_ended(code) is None
        assert ended.state == "after_stream"


def test_nothing_reconnects_after_the_stream():
    # Review focus: a stream that fails at once comes back to the window and
    # never starts a loop; only reconnect() schedules anything again.
    flow = Flow()
    flow.start(SAVED, ["moonlight"])
    flow.countdown_done()
    flow.stream_ended(1)
    assert flow.countdown_done() is None
    assert flow.state == "after_stream"
    assert flow.reconnect() is None
    assert flow.state == "countdown"
    assert flow.countdown_done() == ("stream",)


def test_stream_ended_ignored_outside_streaming():
    flow = Flow()
    flow.start({}, ["moonlight"])
    assert flow.stream_ended(0) is None
    assert flow.state == "picking"


def test_reconnect_only_from_after_stream():
    flow = Flow()
    flow.start(SAVED, ["moonlight"])
    assert flow.reconnect() is None
    assert flow.state == "countdown"


def test_change_server_only_from_after_stream():
    flow = Flow()
    flow.start(SAVED, ["moonlight"])
    assert flow.change_server() is None
    assert flow.state == "countdown"
    flow.countdown_done()
    flow.stream_ended(0)
    assert flow.change_server() is None
    assert flow.state == "picking"


def test_paired_ok_in_countdown_is_ignored():
    # The startup pairing check confirming what the countdown already
    # assumed must not restart or reorder anything.
    flow = Flow()
    flow.start(SAVED, ["moonlight"])
    assert flow.paired(True) is None
    assert flow.state == "countdown"
