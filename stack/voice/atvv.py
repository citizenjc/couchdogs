"""The ATVV session: one remote's mic take, one remote at a time.

ATT (Android TV) remotes speak the ATVV protocol over BLE. A mic press arrives
either as START_SEARCH on the control characteristic or, on remotes that only
send the HID mic key (KEY_VOICECOMMAND), as padd's `press`; we answer with
MIC_OPEN and the remote streams IMA ADPCM until it sends AUDIO_STOP, a second
press arrives, or the take times out. A remote that sends both counts once:
presses from one remote within ``_PRESS_GAP_S`` of the last are the same press.
The decoded samples go to the endpoint, which decides when 1.2 s of silence
after speech has passed.

This module is pure logic: callers feed control/audio bytes and a monotonic
time, and act on the returned actions. It owns no bus, no HTTP, no model. The
one-remote lock lives here because two sessions would fight over the pill and
the target screen.

The lock released on ``gone`` only before the take's words are handed over.
Once the state is ``writing`` the service is still transcribing or typing, so
a disconnect must not free the lock: a new take could otherwise start and the
old words would be typed into it. Only ``finished()`` frees it then.
"""

from array import array
from collections.abc import Callable

from adpcm import ImaAdpcm
from endpoint import Endpoint

SERVICE = "ab5e0001-5a21-4f05-bc7d-af01f617b664"
TX = "ab5e0002-5a21-4f05-bc7d-af01f617b664"
AUDIO = "ab5e0003-5a21-4f05-bc7d-af01f617b664"
CONTROL = "ab5e0004-5a21-4f05-bc7d-af01f617b664"

GET_CAPS = b"\x0a\x01\x00\x00\x03\x07"
MIC_OPEN = b"\x0c\x00"
MIC_CLOSE = b"\x0d"

_START_SEARCH = 0x08
_AUDIO_START = 0x04
_AUDIO_STOP = 0x00
_MIC_OPEN_ERROR = 0x0C
_OPEN_S = 3.0
_TAKE_S = 10.0
_PRESS_GAP_S = 0.5


class Voice:
    """One ATVV session and the one-at-a-time lock; returns actions."""

    def __init__(self, available: Callable[[], bool]) -> None:
        self._available = available
        self._remote: str | None = None
        self._state: str | None = None
        self._opened = 0.0
        self._audio_started = 0.0
        self._adpcm: ImaAdpcm | None = None
        self._endpoint: Endpoint | None = None
        self._samples: array | None = None
        self._ended: tuple[str, float] | None = None
        self._pressed: dict[str, float] = {}  # remote -> its last press

    @property
    def busy(self) -> bool:
        return self._state is not None

    def take_ended(self) -> tuple[str, float] | None:
        """The last session that ended without a take to transcribe: its
        outcome and seconds, once. A heard take is logged by the service after
        it is typed, so this is None for that path."""
        ended, self._ended = self._ended, None
        return ended

    def press(self, remote: str, now: float) -> list[tuple]:
        """The remote's mic key, seen by padd as KEY_VOICECOMMAND."""
        return self._press(remote, now)

    def control(self, remote: str, data: bytes, now: float) -> list[tuple]:
        if not data:
            return []
        op = data[0]
        if op == _START_SEARCH:
            return self._press(remote, now)
        if op == _AUDIO_START:
            return self._audio_start(remote, now)
        if op == _AUDIO_STOP:
            return self._audio_stop(remote, now)
        if op == _MIC_OPEN_ERROR and len(data) > 1 and data[1] == 0x01:
            return self._mic_open_error(remote, now)
        return []

    def audio(self, remote: str, data: bytes, now: float) -> list[tuple]:
        if remote != self._remote or self._state != "listening" or not data:
            return []
        assert self._adpcm is not None and self._endpoint is not None
        assert self._samples is not None
        samples = self._adpcm.decode(data)
        self._samples.extend(samples)
        if self._endpoint.feed(samples) or now - self._audio_started >= _TAKE_S:
            return self._finish_take()
        return []

    def tick(self, now: float) -> list[tuple]:
        if self._state == "opening" and now - self._opened >= _OPEN_S:
            # The remote gives up waiting for MIC_OPEN shortly after 3 s, so
            # stop it rather than leave a session that will stream nothing.
            remote = self._remote
            self._ended = ("opening timeout", now - self._opened)
            self._idle()
            return [("write", remote, MIC_CLOSE), ("pill", "unavailable")]
        if self._state == "listening" and now - self._audio_started >= _TAKE_S:
            return self._finish_take()
        return []

    def gone(self, remote: str) -> list[tuple]:
        if remote != self._remote:
            return []
        if self._state in ("opening", "listening"):
            seconds = self._endpoint.seconds if self._state == "listening" and self._endpoint else 0.0
            self._ended = ("remote gone", seconds)
            self._idle()
            return [("clear",)]
        # While writing, finished() releases the lock (see the module docstring).
        return []

    def finished(self) -> list[tuple]:
        if self._state == "writing":
            self._idle()
        return []

    def _press(self, remote: str, now: float) -> list[tuple]:
        last = self._pressed.get(remote)
        if last is not None and now - last < _PRESS_GAP_S:
            return []
        self._pressed[remote] = now
        if self._state is None:
            if not self._available():
                self._ended = ("error", 0.0)
                return [("pill", "unavailable")]
            self._remote = remote
            self._state = "opening"
            self._opened = now
            return [("write", remote, MIC_OPEN), ("pill", "listening")]
        if self._state == "listening" and remote == self._remote:
            return self._finish_take()
        if remote == self._remote and self._state in ("opening", "writing"):
            # A repeat press on the remote already opening a mic, or whose
            # words are being written, is not "someone else talking": ignore
            # it rather than replace its own pill.
            return []
        self._ended = ("busy", 0.0)
        return [("pill", "busy")]

    def _audio_start(self, remote: str, now: float) -> list[tuple]:
        if remote != self._remote or self._state != "opening":
            return []
        self._adpcm = ImaAdpcm()
        self._endpoint = Endpoint()
        self._samples = array("h")
        self._audio_started = now
        self._state = "listening"
        return []

    def _audio_stop(self, remote: str, now: float) -> list[tuple]:
        if remote != self._remote:
            return []
        if self._state == "opening":
            # AUDIO_STOP before AUDIO_START means the remote gave up, not that
            # voice is unavailable; clear it like a disconnect at that stage.
            self._ended = ("remote gone", now - self._opened)
            self._idle()
            return [("write", remote, MIC_CLOSE), ("clear",)]
        if self._state == "listening":
            return self._finish_take()
        return []

    def _mic_open_error(self, remote: str, now: float) -> list[tuple]:
        if remote == self._remote and self._state == "opening":
            self._ended = ("mic open error", now - self._opened)
            self._idle()
            return [("pill", "unavailable")]
        return []

    def _finish_take(self) -> list[tuple]:
        remote = self._remote
        samples = self._samples
        heard = self._endpoint is not None and self._endpoint.heard
        actions = [("write", remote, MIC_CLOSE)]
        if heard and samples:
            # The action carries the only reference to the take now; keeping
            # no audio past this point is the service's rule for us too.
            actions.append(("pill", "writing"))
            actions.append(("heard", remote, samples))
            self._adpcm = None
            self._endpoint = None
            self._samples = None
            self._state = "writing"
        else:
            seconds = self._endpoint.seconds if self._endpoint is not None else 0.0
            self._ended = ("nothing", seconds)
            actions.append(("pill", "nothing"))
            self._idle()
        return actions

    def _idle(self) -> None:
        self._remote = None
        self._state = None
        self._opened = 0.0
        self._audio_started = 0.0
        self._adpcm = None
        self._endpoint = None
        self._samples = None
