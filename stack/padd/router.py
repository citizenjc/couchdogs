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
  app never sees the start of a press that turns out to be Home.
A hold is noticed on the next event of that pad or on tick(), whichever
comes first; padd calls tick() a few times a second so a still pad works.
"""
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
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
        for _, pad in gone:
            try:
                self.remove(container, pad)
            finally:
                pad.close()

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
            home = self._route(real, state)
        if home is not None:
            self.go_home(home)

    def tick(self):
        """Notices Guide held still for LONG_HOLD (no events while still)."""
        homes = []
        with self._lock:
            for real in self._reals.values():
                if self._held_long(real):
                    homes.append(self._screen)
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

    def _route(self, real: _Real, state: PadState) -> str | None:
        """Sends state to the front app's pad; returns the screen to send
        Home, if this event completed a Home gesture."""
        app_state = PadState(state.buttons & ~HOME, state.lt, state.rt, state.ls, state.rs)
        home = None
        tap = False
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
                    tap = True
            real.guide_since, real.guide_used = None, False
        pad = self._pad(real.player)
        if pad is not None:
            if tap:
                pad.set(PadState(app_state.buttons | HOME, app_state.lt, app_state.rt,
                                 app_state.ls, app_state.rs))
            pad.set(app_state)
        return home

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
