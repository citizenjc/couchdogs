import math

from endpoint import Endpoint

RATE = 16000


def tone(seconds: float, amp: int) -> list[int]:
    return [int(amp * math.sin(2 * math.pi * 440 * i / RATE))
            for i in range(int(seconds * RATE))]


def quiet(seconds: float) -> list[int]:
    return [0] * int(seconds * RATE)


def offset(seconds: float, dc: int) -> list[int]:
    return [dc] * int(seconds * RATE)


def test_speech_then_silence_ends_after_1_2_s():
    e = Endpoint()
    assert not e.feed(tone(0.5, 4000))
    assert not e.feed(quiet(1.1))
    assert e.feed(quiet(0.2)) and e.heard


def test_no_speech_never_done_as_heard():
    e = Endpoint()
    assert not e.feed(quiet(5)) and not e.heard


def test_pause_shorter_than_1_2_s_keeps_listening():
    e = Endpoint()
    e.feed(tone(0.5, 4000))
    e.feed(quiet(0.8))
    assert not e.feed(tone(0.3, 4000)) and not e.feed(quiet(0.8))


def test_dc_offset_is_not_speech():
    e = Endpoint()
    assert not e.feed(offset(2, 3000)) and not e.heard


def test_seconds_counts_samples():
    e = Endpoint()
    e.feed(quiet(0.5))
    assert abs(e.seconds - 0.5) < 0.02


def test_one_click_is_not_speech():
    # The stream can open with a single full-scale window; a silent take
    # must not end as "heard".
    e = Endpoint()
    click = [32767] * 128 + [-32768] * 128
    assert not e.feed(quiet(0.1) + click + quiet(3)) and not e.heard
