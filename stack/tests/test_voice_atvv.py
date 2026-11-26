from atvv import Voice

FRAME = bytes([0x77] * 64 + [0xF7] * 64)
QUIET = bytes(128)

AUDIO_START = b"\x04\xff\x02\x01"


def heard_of(actions):
    return next(a[2] for a in actions if a[0] == "heard")


def take_with_speech_then_quiet(v, remote="r1", start=0.0):
    """Press, start audio, speak 30 frames, then feed quiet until the take ends.

    Loud frames leave the endpoint's running mean high, so plenty of quiet
    frames are needed before the level reads as silence and 1.2 s pass.
    """
    v.control(remote, b"\x08", start)
    v.control(remote, AUDIO_START, start)
    t = start
    for _ in range(30):
        t += 0.01
        assert v.audio(remote, FRAME, t) == []
    for _ in range(600):
        t += 0.01
        actions = v.audio(remote, QUIET, t)
        if actions:
            return actions
    raise AssertionError("take did not end on silence")


def test_press_opens_the_mic():
    v = Voice(lambda: True)
    assert v.control("r1", b"\x08", 0) == [("write", "r1", b"\x0c\x00"),
                                           ("pill", "listening")]


def test_unavailable_sends_no_mic_open():
    assert Voice(lambda: False).control("r1", b"\x08", 0) == [("pill", "unavailable")]


def test_second_remote_is_busy():
    v = Voice(lambda: True)
    v.control("r1", b"\x08", 0)
    assert v.control("r2", b"\x08", 1) == [("pill", "busy")]


def test_audio_outside_a_take_is_ignored():
    v = Voice(lambda: True)
    assert v.audio("r1", FRAME, 0) == []
    v.control("r1", b"\x08", 0)
    assert v.audio("r1", FRAME, 0.1) == [] and v.audio("r1", b"\x01", 0.1) == []


def test_audio_stop_while_opening_gives_up():
    v = Voice(lambda: True)
    v.control("r1", b"\x08", 0)
    assert v.control("r1", b"\x00\x08", 0.1) == [("write", "r1", b"\x0d"),
                                                ("clear",)]
    assert not v.busy


def test_silence_after_speech_closes_and_hands_over():
    v = Voice(lambda: True)
    acts = take_with_speech_then_quiet(v)
    assert ("write", "r1", b"\x0d") in acts and ("pill", "writing") in acts
    assert any(a[0] == "heard" and len(a[2]) > 0 for a in acts) and v.busy


def test_second_press_stops_and_keeps_the_words():
    v = Voice(lambda: True)
    v.control("r1", b"\x08", 0)
    v.control("r1", AUDIO_START, 0)
    for i in range(30):
        assert v.audio("r1", FRAME, 0.01 * (i + 1)) == []
    acts = v.control("r1", b"\x08", 0.5)
    assert ("write", "r1", b"\x0d") in acts and len(heard_of(acts)) > 0
    assert v.busy


def test_ten_seconds_caps_a_take():
    v = Voice(lambda: True)
    v.control("r1", b"\x08", 0)
    v.control("r1", AUDIO_START, 0)
    for i in range(30):
        assert v.audio("r1", FRAME, 0.01 * (i + 1)) == []
    acts = v.tick(10.01)
    assert ("write", "r1", b"\x0d") in acts and len(heard_of(acts)) > 0
    assert v.busy


def test_audio_past_ten_seconds_ends_the_take():
    v = Voice(lambda: True)
    v.control("r1", b"\x08", 0)
    v.control("r1", AUDIO_START, 0)
    for i in range(30):
        assert v.audio("r1", FRAME, 0.01 * (i + 1)) == []
    acts = v.audio("r1", QUIET, 10.01)
    assert ("write", "r1", b"\x0d") in acts and len(heard_of(acts)) > 0
    assert v.busy


def test_remote_audio_stop_ends_the_take():
    v = Voice(lambda: True)
    v.control("r1", b"\x08", 0)
    v.control("r1", AUDIO_START, 0)
    for i in range(30):
        assert v.audio("r1", FRAME, 0.01 * (i + 1)) == []
    acts = v.control("r1", b"\x00\x08", 0.5)
    assert ("write", "r1", b"\x0d") in acts and len(heard_of(acts)) > 0
    assert v.busy


def test_take_without_speech_is_nothing():
    v = Voice(lambda: True)
    v.control("r1", b"\x08", 0)
    v.control("r1", AUDIO_START, 0)
    for i in range(600):
        assert v.audio("r1", QUIET, 0.01 * (i + 1)) == []
    acts = v.tick(10.01)
    assert ("write", "r1", b"\x0d") in acts and ("pill", "nothing") in acts
    assert not any(a[0] == "heard" for a in acts)
    assert not v.busy


def test_mic_open_error_is_unavailable():
    v = Voice(lambda: True)
    v.control("r1", b"\x08", 0)
    assert v.control("r1", b"\x0c\x01\x0f", 0.1) == [("pill", "unavailable")]
    assert not v.busy


def test_no_audio_start_within_3_s_gives_up():
    v = Voice(lambda: True)
    v.control("r1", b"\x08", 0)
    assert v.tick(3.1) == [("write", "r1", b"\x0d"), ("pill", "unavailable")]
    assert not v.busy


def test_gone_while_listening_frees_the_lock():
    v = Voice(lambda: True)
    v.control("r1", b"\x08", 0)
    v.control("r1", AUDIO_START, 0)
    assert v.gone("r1") == [("clear",)]
    assert not v.busy
    assert v.control("r2", b"\x08", 1) == [("write", "r2", b"\x0c\x00"),
                                           ("pill", "listening")]


def test_gone_while_writing_keeps_the_lock():
    v = Voice(lambda: True)
    take_with_speech_then_quiet(v)
    assert v.busy
    # The service still types this take's words, so the lock must stay until
    # finished(); otherwise a new take would catch the old words.
    assert v.gone("r1") == [] and v.busy
    assert v.control("r2", b"\x08", 2) == [("pill", "busy")]
    assert v.finished() == []
    assert not v.busy
    assert v.control("r2", b"\x08", 3) == [("write", "r2", b"\x0c\x00"),
                                           ("pill", "listening")]


def test_finished_frees_the_lock():
    v = Voice(lambda: True)
    take_with_speech_then_quiet(v)
    assert v.busy
    assert v.finished() == []
    assert not v.busy
    assert v.control("r2", b"\x08", 5) == [("write", "r2", b"\x0c\x00"),
                                           ("pill", "listening")]


def test_a_press_on_the_writing_remote_is_ignored():
    v = Voice(lambda: True)
    take_with_speech_then_quiet(v)
    assert v.control("r1", b"\x08", 3.0) == []
    assert v.busy
    assert v.control("r2", b"\x08", 3.1) == [("pill", "busy")]


def test_take_ended_reports_unavailable_busy_and_no_speech_once():
    missing = Voice(lambda: False)
    missing.control("r1", b"\x08", 0)
    assert missing.take_ended() == ("error", 0.0)
    assert missing.take_ended() is None

    busy = Voice(lambda: True)
    busy.control("r1", b"\x08", 0)
    busy.control("r2", b"\x08", 1)
    assert busy.take_ended() == ("busy", 0.0)

    quiet = Voice(lambda: True)
    quiet.control("r1", b"\x08", 0)
    quiet.control("r1", AUDIO_START, 0)
    for i in range(600):
        quiet.audio("r1", QUIET, 0.01 * (i + 1))
    quiet.tick(10.01)
    assert quiet.take_ended() == ("nothing", 9.6)


def test_take_ended_reports_opening_errors_and_a_gone_remote():
    timeout = Voice(lambda: True)
    timeout.control("r1", b"\x08", 0)
    timeout.tick(3.1)
    outcome, seconds = timeout.take_ended()
    assert outcome == "opening timeout" and 3.0 < seconds <= 3.1

    refused = Voice(lambda: True)
    refused.control("r1", b"\x08", 0)
    refused.control("r1", b"\x0c\x01\x0f", 0.2)
    assert refused.take_ended() == ("mic open error", 0.2)

    gave_up = Voice(lambda: True)
    gave_up.control("r1", b"\x08", 0)
    gave_up.control("r1", b"\x00\x08", 0.3)
    assert gave_up.take_ended() == ("remote gone", 0.3)

    gone = Voice(lambda: True)
    gone.control("r1", b"\x08", 0)
    gone.control("r1", AUDIO_START, 0)
    for i in range(30):
        gone.audio("r1", FRAME, 0.01 * (i + 1))
    gone.gone("r1")
    outcome, seconds = gone.take_ended()
    assert outcome == "remote gone" and 0 < seconds <= 0.5


def test_adpcm_restarts_at_every_audio_start():
    v = Voice(lambda: True)
    first = heard_of(take_with_speech_then_quiet(v, start=0))
    v.finished()
    second = heard_of(take_with_speech_then_quiet(v, start=5))
    assert list(first) == list(second)


def test_padd_press_opens_the_mic_like_start_search():
    v = Voice(lambda: True)
    assert v.press("r1", 0) == [("write", "r1", b"\x0c\x00"), ("pill", "listening")]


def test_key_and_start_search_from_one_press_count_once():
    # A remote that sends both the HID key and START_SEARCH must not end its
    # own take with the second copy.
    v = Voice(lambda: True)
    v.press("r1", 0)
    assert v.control("r1", b"\x08", 0.2) == []
    assert v.busy


def test_a_second_press_after_the_gap_still_ends_the_take():
    v = Voice(lambda: True)
    v.press("r1", 0)
    v.control("r1", b"\x04\xff\x02\x01", 0.1)
    acts = v.press("r1", 1.5)
    assert acts[0] == ("write", "r1", b"\x0d")
