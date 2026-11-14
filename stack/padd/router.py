"""padd's routing: every real pad feeds one virtual pad per player, and only
the app in front gets them. Pure logic, no devices: padd's evdev readers
call update() from one thread per real pad, the runner calls set_front() and
forget() over HTTP, hence the lock.

Why releases matter: an app that loses the front (Guide pressed while A or a
stick is held, the runner switching apps) or a pad unplugged mid-game would
otherwise keep the last state forever, a held button or a pushed stick in an
app nobody is looking at. So every switch and every unplug first sends an
all-released PadState to the pads left behind.

Guide (HOME bit) belongs to Couchdogs, per the front app's gesture:
- "short": Guide never reaches the app; a press released within 0.5 s, or a
  hold reaching 1 s, goes Home.
- "long" (apps that use Guide themselves): a hold reaching 1 s goes Home; a
  shorter press is held back and passed through as a tap on release, so the
  app never sees the start of a press that turns out to be Home. The tap
  stays down for TAP_HOLD: apps that poll buttons once per frame miss a
  press and release sent back to back.
A hold is noticed on the next event of that pad or on tick(), whichever
comes first, and the tap is let go by tick(); padd calls tick() every
~20 ms so a still pad works.

Guide is the escape hatch, so it must work exactly when the app in front is
broken: the Home decision is taken before the app's pad is made, and a pad
that cannot be injected does not swallow it.
"""
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Protocol

# PadState.buttons bits: inputtino's Joypad::CONTROLLER_BTN (input.hpp, and the
# Python bindings' ControllerButton) at inputtino d28ec79, so padd passes
# buttons to inputtino unchanged.
DPAD_UP = 0x0001
DPAD_DOWN = 0x0002
DPAD_LEFT = 0x0004
DPAD_RIGHT = 0x0008
START = 0x0010
BACK = 0x0020
LEFT_STICK = 0x0040
RIGHT_STICK = 0x0080
LEFT_BUTTON = 0x0100
RIGHT_BUTTON = 0x0200
HOME = 0x0400
A = 0x1000
B = 0x2000
X = 0x4000
Y = 0x8000

SHORT_PRESS = 0.5  # s: gesture "short", a Guide release before this goes Home
LONG_HOLD = 1.0    # s: a Guide hold this long goes Home with either gesture
TAP_HOLD = 0.05    # s: gesture "long", how long a passed-through tap stays down


@dataclass(frozen=True)
class PadState:
    buttons: int = 0
    lt: int = 0
    rt: int = 0
    ls: tuple[int, int] = (0, 0)
    rs: tuple[int, int] = (0, 0)


class VirtualPad(Protocol):
    def set(self, state: PadState) -> None: ...
    def nodes(self) -> list[str]: ...
    def close(self) -> None: ...


@dataclass
class _Real:
    player: int
    guide_since: float | None = None  # Guide went down at; None when up
    guide_used: bool = False          # this press already went Home
    tap_until: float | None = None    # a passed-through Guide tap is down until
    sent: PadState = PadState()       # last state sent to the front app


class Router:
    def __init__(self, make_pad: Callable[[str, int], VirtualPad],
                 inject: Callable[[str, VirtualPad], None],
                 remove: Callable[[str, VirtualPad], None],
                 go_home: Callable[[str], None], clock=time.monotonic):
        self.make_pad = make_pad
        self.inject = inject
        self.remove = remove
        self.go_home = go_home
        self.clock = clock
        self._lock = threading.Lock()
        self._reals: dict[str, _Real] = {}
        self._pads: dict[tuple[int, str], VirtualPad] = {}
        self._screen: str | None = None
        self._front: str | None = None
        self._gesture = "short"

    # -- runner side --

    def set_front(self, screen: str, container: str, gesture: str):
        with self._lock:
            if container != self._front:
                self._release(self._front)
                for real in self._reals.values():
                    real.tap_until = None  # a Guide tap belongs to the app left behind
            self._screen, self._front, self._gesture = screen, container, gesture

    def forget(self, container: str):
        """The container stopped: its virtual pads go. remove() and close()
        run outside the lock (they touch devices and the container)."""
        with self._lock:
            gone = [(key, pad) for key, pad in self._pads.items() if key[1] == container]
            for key, _ in gone:
                del self._pads[key]
            if self._front == container:
                self._front = None
        # Every pad is closed even if one remove fails: they are already
        # out of _pads, so a skipped one would leak its device.
        first_error = None
        for _, pad in gone:
            try:
                self.remove(container, pad)
            except Exception as e:  # noqa: BLE001
                first_error = first_error or e
            try:
                pad.close()
            except Exception as e:  # noqa: BLE001
                first_error = first_error or e
        if first_error is not None:
            raise first_error

    # -- device side --

    def real_added(self, path: str) -> int:
        with self._lock:
            if path in self._reals:
                return self._reals[path].player
            taken = {r.player for r in self._reals.values()}
            player = next(n for n in range(1, len(taken) + 2) if n not in taken)
            self._reals[path] = _Real(player)
            return player

    def real_removed(self, path: str):
        with self._lock:
            real = self._reals.pop(path, None)
            if real is not None and self._front is not None:
                pad = self._pads.get((real.player, self._front))
                if pad is not None:
                    pad.set(PadState())

    def update(self, path: str, state: PadState):
        with self._lock:
            real = self._reals.get(path)
            if real is None:  # late event from an unplugged pad
                return
            home, error = self._route(real, state)
        if home is not None:
            self.go_home(home)
        if error is not None:
            raise error

    def tick(self):
        """Notices Guide held still for LONG_HOLD (no events while still) and
        lets go of a passed-through Guide tap once TAP_HOLD is over."""
        homes = []
        with self._lock:
            for real in self._reals.values():
                if self._held_long(real):
                    homes.append(self._screen)
                if real.tap_until is not None and self.clock() >= real.tap_until:
                    real.tap_until = None
                    real.sent = _without_home(real.sent)
                    # Only an existing pad: after a switch the old app was
                    # already released, and the new one never saw the tap.
                    pad = self._pads.get((real.player, self._front))
                    if pad is not None:
                        pad.set(real.sent)
        for screen in homes:
            self.go_home(screen)

    # -- under the lock --

    def _held_long(self, real: _Real) -> bool:
        if (real.guide_since is not None and not real.guide_used
                and self._screen is not None
                and self.clock() - real.guide_since >= LONG_HOLD):
            real.guide_used = True
            return True
        return False

    def _route(self, real: _Real, state: PadState) -> tuple[str | None, Exception | None]:
        """Sends state to the front app's pad. Returns the screen to send
        Home (if this event completed a Home gesture) and the error from
        making the pad, which the caller raises after going Home."""
        app_state = _without_home(state)
        home = None
        if state.buttons & HOME:
            if real.guide_since is None:
                real.guide_since, real.guide_used = self.clock(), False
            if self._held_long(real):
                home = self._screen
        elif real.guide_since is not None:
            held = self.clock() - real.guide_since
            if not real.guide_used:
                if held >= LONG_HOLD or (self._gesture == "short" and held < SHORT_PRESS):
                    home = self._screen
                elif self._gesture == "long":
                    real.tap_until = self.clock() + TAP_HOLD
            real.guide_since, real.guide_used = None, False
        if real.tap_until is not None:
            app_state = replace(app_state, buttons=app_state.buttons | HOME)
        try:
            pad = self._pad(real.player)
        except Exception as e:  # noqa: BLE001
            return home, e
        if pad is not None:
            real.sent = app_state
            pad.set(app_state)
        return home, None

    def _pad(self, player: int) -> VirtualPad | None:
        """The front app's pad for this player, made and injected on first use."""
        if self._front is None:
            return None
        key = (player, self._front)
        pad = self._pads.get(key)
        if pad is None:
            pad = self.make_pad(self._front, player)
            try:
                self.inject(self._front, pad)
            except Exception:
                pad.close()
                raise
            self._pads[key] = pad
        return pad

    def _release(self, container: str | None):
        if container is None:
            return
        for (_, owner), pad in self._pads.items():
            if owner == container:
                pad.set(PadState())


def _without_home(state: PadState) -> PadState:
    return replace(state, buttons=state.buttons & ~HOME)
