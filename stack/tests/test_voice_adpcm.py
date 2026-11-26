from adpcm import ImaAdpcm


def test_first_nibbles_from_rest():
    assert list(ImaAdpcm().decode(bytes([0x77]))) == [11, 41]
    assert list(ImaAdpcm().decode(bytes([0x70]))) == [11, 13]


def test_sign_bit_goes_down():
    """The sign bit lowers the first sample; the second nibble's own sign then
    decides, so the predictor steps back up. Matches CPython's audioop and the
    standard IMA ADPCM reference, where the plan's -13 was a hand-slip."""
    assert list(ImaAdpcm().decode(bytes([0xF0]))) == [-11, -9]


def test_state_carries_across_frames():
    one = ImaAdpcm()
    whole = list(one.decode(bytes([0x77, 0x77])))
    two = ImaAdpcm()
    split = list(two.decode(bytes([0x77]))) + list(two.decode(bytes([0x77])))
    assert whole == split


def test_reset_starts_again():
    d = ImaAdpcm()
    d.decode(bytes([0x77] * 10))
    d.reset()
    assert list(d.decode(bytes([0x70]))) == [11, 13]


def test_clamps_to_int16():
    out = ImaAdpcm().decode(bytes([0x77] * 200))
    assert max(out) == 32767


def test_128_byte_frame_is_256_samples():
    assert len(ImaAdpcm().decode(bytes(128))) == 256
