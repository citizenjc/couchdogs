"""Deciding when a speaker has finished, from a take's audio.

The remote's mic streams 16 kHz int16 samples (after IMA ADPCM decoding). A
take ends once speech has been heard and then ``SILENCE_S`` seconds pass with
no speech. Noise and a DC offset are not speech, so each 256-sample window is
measured after subtracting a running mean: an exponential average of window
means with a time constant of about half a second. The running mean is seeded
from the first window's own mean, so a constant offset starts centred instead
of reading as a jump away from zero. Speech is ``SPEECH_WINDOWS`` loud windows
in a row (48 ms): the remote's stream can open with one full-scale click,
which on the first TV takes counted as speech in a silent take.

The detector is pure Python; a ten-second take is only 625 windows.
"""

from collections.abc import Sequence

SPEECH_RMS = 600
SPEECH_WINDOWS = 3
SILENCE_S = 1.2
WINDOW = 256
MEAN_S = 0.5


class Endpoint:
    """Stateful end-of-take detector; one instance per take."""

    def __init__(self, rate: int = 16000) -> None:
        self.rate = rate
        self.heard = False
        self._done = False
        self._samples = 0
        self._carry: list[int] = []
        self._mean: float | None = None
        self._silence = 0
        self._loud = 0  # loud windows in a row
        # Weight of one new window in the running mean, about MEAN_S long.
        self._alpha = WINDOW / (MEAN_S * rate)

    @property
    def seconds(self) -> float:
        return self._samples / self.rate

    def feed(self, samples: Sequence[int]) -> bool:
        """Add samples; True once the take should end on silence."""
        self._samples += len(samples)
        if self._done:
            return True
        self._carry.extend(samples)
        while len(self._carry) >= WINDOW:
            window = self._carry[:WINDOW]
            del self._carry[:WINDOW]
            self._window(window)
            if self._done:
                return True
        return False

    def _window(self, window: list[int]) -> None:
        window_mean = sum(window) / WINDOW
        if self._mean is None:
            self._mean = window_mean
        centre = self._mean
        energy = sum((sample - centre) ** 2 for sample in window)
        rms = (energy / WINDOW) ** 0.5
        self._mean += self._alpha * (window_mean - self._mean)
        self._loud = self._loud + 1 if rms > SPEECH_RMS else 0
        if self._loud >= SPEECH_WINDOWS:
            self.heard = True
        if self._loud:
            self._silence = 0
        elif self.heard:
            self._silence += WINDOW
            if self._silence >= SILENCE_S * self.rate:
                self._done = True
