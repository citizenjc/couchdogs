import struct
import sys

import pytest

from conftest import STACK

sys.path.insert(0, str(STACK / "tv"))
import padbridge as pb  # noqa: E402

HEADER = struct.Struct("<HHIi")


def test_arrival_packet_layout():
    pkt = pb.arrival_packet(2)
    ptype, plen, size, itype = HEADER.unpack_from(pkt)
    assert ptype == 0x0206
    assert itype == 0x55000004
    assert plen == len(pkt) - 4  # Moonlight counts everything after packet_type and packet_len
    number, kind, caps, flags = struct.unpack_from("<BBBI", pkt, HEADER.size)
    # Always an Xbox pad: the emulator mappings are made for Wolf's virtual Xbox pad.
    assert (number, kind, caps) == (2, 0x01, 0x01 | 0x02)
    assert flags & 0x1000 and flags & 0x0400


def test_multi_packet_layout():
    state = pb.PadState(buttons=0x1000 | 0x200000, lt=255, rt=1, lx=-32768, ly=100, rx=32767, ry=-5)
    pkt = pb.multi_packet(1, 0b11, state)
    _, plen, _, itype = HEADER.unpack_from(pkt)
    assert itype == 0x0C and plen == len(pkt) - 4
    f = struct.unpack_from("<hhhhHBBhhhhhhh", pkt, HEADER.size)
    _, number, mask, _, low, lt, rt, lx, ly, rx, ry, _, high, _ = f
    assert (number, mask) == (1, 0b11)
    # Wolf rebuilds the flags as button_flags | buttonFlags2 << 16.
    assert low | (high << 16) == 0x1000 | 0x200000
    assert (lt, rt, lx, ly, rx, ry) == (255, 1, -32768, 100, 32767, -5)


def test_state_from_sdl_maps_buttons():
    pressed = {pb.SDL_A, pb.SDL_BACK, pb.SDL_GUIDE, pb.SDL_DPAD_UP, pb.SDL_RIGHTSHOULDER, pb.SDL_MISC1}
    state = pb.state_from_sdl(lambda b: b in pressed, lambda a: 0)
    assert state.buttons == 0x1000 | 0x0020 | 0x0400 | 0x0001 | 0x0200 | 0x200000


def test_state_from_sdl_flips_y_and_scales_triggers():
    axes = {pb.SDL_LEFTX: -32768, pb.SDL_LEFTY: -32768, pb.SDL_RIGHTY: 32767,
            pb.SDL_TRIGGERLEFT: 32767, pb.SDL_TRIGGERRIGHT: 0}
    state = pb.state_from_sdl(lambda b: False, lambda a: axes.get(a, 0))
    assert state.lx == -32768
    # SDL's Y grows downwards, Moonlight's upwards; -(-32768) does not fit a short.
    assert state.ly == 32767
    assert state.ry == -32767
    assert (state.lt, state.rt) == (255, 0)


def test_slots_reuse_lowest_free():
    slots = pb.Slots()
    assert [slots.take(i) for i in (10, 11, 12)] == [0, 1, 2]
    assert slots.mask == 0b111
    assert slots.release(11) == 1
    assert slots.mask == 0b101
    assert slots.take(13) == 1
    assert slots.release(99) is None


def test_slots_full():
    slots = pb.Slots()
    for i in range(pb.MAX_PADS):
        slots.take(i)
    assert slots.take(100) is None


class FakeWolf:
    def __init__(self, fail=False):
        self.sent: list[bytes] = []
        self.fail = fail

    def __call__(self, session: str, packet: bytes) -> None:
        assert session == "42"
        if self.fail:
            raise pb.BridgeError("gone")
        self.sent.append(packet)


def kinds(sent):
    return [HEADER.unpack_from(p)[3] for p in sent]


def test_bridge_arrival_state_and_removal():
    wolf = FakeWolf()
    bridge = pb.Bridge("42", wolf)
    bridge.added(7)
    bridge.update(7, pb.PadState(buttons=0x1000))
    bridge.update(7, pb.PadState(buttons=0x1000))  # unchanged: nothing sent
    bridge.removed(7)
    assert kinds(wolf.sent) == [0x55000004, 0x0C, 0x0C]
    assert struct.unpack_from("<hhhhH", wolf.sent[1], HEADER.size)[2:5:2] == (1, 0x1000)
    last = struct.unpack_from("<hhhhH", wolf.sent[-1], HEADER.size)
    assert last[1] == 0 and last[2] == 0  # removal: the pad's bit is cleared


def test_bridge_ignores_unknown_pad():
    wolf = FakeWolf()
    bridge = pb.Bridge("42", wolf)
    bridge.update(3, pb.PadState(buttons=1))
    bridge.removed(3)
    assert wolf.sent == []


def test_bridge_error_propagates():
    bridge = pb.Bridge("42", FakeWolf(fail=True))
    with pytest.raises(pb.BridgeError):
        bridge.added(1)
