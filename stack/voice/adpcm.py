"""IMA ADPCM decoding for the ATVV remote's microphone.

The remote streams 16 kHz mono IMA ADPCM, two samples per byte, high nibble
first, in frames of 128 bytes (about 62 a second). The predictor and the step
index start at 0 when the stream's AUDIO_START arrives and carry across frames
until the next one. Decoded samples are signed 16-bit.
"""

from array import array

STEP = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31,
    34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143,
    157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544,
    598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707,
    1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871,
    5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
)

INDEX = (-1, -1, -1, -1, 2, 4, 6, 8)


class ImaAdpcm:
    """Stateful decoder; one instance per audio stream."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.predictor = 0
        self.step_index = 0

    def decode(self, data: bytes) -> array:
        out = array("h")
        predictor = self.predictor
        step_index = self.step_index
        for byte in data:
            for nibble in (byte >> 4, byte & 0x0F):
                step = STEP[step_index]
                diff = step >> 3
                if nibble & 1:
                    diff += step >> 2
                if nibble & 2:
                    diff += step >> 1
                if nibble & 4:
                    diff += step
                if nibble & 8:
                    predictor -= diff
                else:
                    predictor += diff
                if predictor > 32767:
                    predictor = 32767
                elif predictor < -32768:
                    predictor = -32768
                step_index += INDEX[nibble & 7]
                if step_index < 0:
                    step_index = 0
                elif step_index > 88:
                    step_index = 88
                out.append(predictor)
        self.predictor = predictor
        self.step_index = step_index
        return out
