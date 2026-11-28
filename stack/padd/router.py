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
- "short": Guide never reaches the app; any press goes Home on release, or
  when a hold reaches 1 s. No progress shows: nothing can be let go early.
- "long" (apps that use Guide themselves): a hold reaching 1 s goes Home; a
  shorter press is held back and passed through as a tap on release, so the
  app never sees the start of a press that turns out to be Home. The tap
  stays down for TAP_HOLD: apps that poll buttons once per frame miss a
  press and release sent back to back. This one fills a progress bar.
A hold is noticed on the next event of that pad or on tick(), whichever
comes first, and the tap is let go by tick(); padd calls tick() every
~20 ms so a still pad works.

Every pad also goes Home with Back held alone for LONG_HOLD: a handheld on
SteamOS keeps its Steam button, so its Guide never arrives, and the household
expects the same hold on the TV's pads (one gesture on every home). A combo is
no good there: Moonlight takes a held Start for its mouse mode, and
every button that reaches the app does something in it (YouTube: Back and
Start are volume, LB and RB skip videos). So Back alone is held back like a
"long" Guide: let go before LONG_HOLD, it reaches the app as a tap of
TAP_HOLD; another button while it is down sends it on at once (Back as a
modifier, as RetroArch's hotkeys use it), and a Back that goes down with
other buttons already held is never held back.

A device's keyboard gets the same hold (ADR 0033, amended): a laptop has no
pad at all. The server holds a lone Escape back from the app and, because it
is the one that has to swallow the release after Home, tells padd when the
hold starts showing, is let go, or completes (key_hold() below). padd does the
rest exactly as for a lone Back: the pill, "Home" or "Leave", and the device's
own screen.

Guide is the escape hatch, so it must work exactly when the app in front is
broken: the Home decision is taken on every event, whether or not the app's
pad exists yet, and a pad that cannot be injected does not swallow it.

Why pads are plugged off the reader thread: plugging a pad into an app is
several docker execs (about 60 ms each on an idle host, far more while an
app is starting and loading the CPU). update() runs on the pad's reader
thread, and padd reads the pad's current state at each SYN_REPORT, so a
reader blocked on Docker lost every press that began and ended meanwhile
(TV check: Guide pressed during ES-DE's startup never went Home). So
update() only marks the pad pending and spawn()s the plug; make_pad() and
inject() run without the lock, and the finished pad gets the player's
latest state if its app is still in front. Events for a pending pad go
nowhere else.

One front per screen: the runner serves a screen per device (the TV, and one
for every remote Moonlight device), so set_front() keeps a front for each
screen name and a pad only ever reaches its own screen's front. A physical pad
belongs to screen "tv"; a remote pad (a real keyed remote:<device>:<pad>) to
that device's screen. Guide goes Home on the pad's screen, and a screen whose
front has not been named yet holds its pads' state, as the TV's did.

When pads are plugged: as soon as a container comes to the front (and when
a pad connects while one is in front), every player's pad is plugged for
it, so the pads are in before the first press instead of costing that press
the plug's docker execs. The first event for a player with no pad yet
still plugs it, as a fallback. The runner repeats /front every second, so
a plug that failed (an app still starting) is tried again then, once
may_plug allows; a repeat finds the pads made or pending and does nothing.
A pad plugged this way starts at rest, not with the player's latest state:
a button still held from the app left behind (A that launched the app, say)
would otherwise arrive pressed in the new app, and its release would read
as a press there. It gets real state from the player's next event; an
event that arrives while the plug is pending makes the finished pad get
the latest state, as a plug started by an event does.

Joining (M6c, ADR 0025): a remote device can join the TV or another device's
screen. The runner owns who joined what and sends the whole map (set_joins)
on every change and every second. A joined device's pads move to the screen it
joined as extra players: each takes the lowest player number free there, so
that screen's own pad 1 keeps its number, and back on its own screen it is
Moonlight's number again. A move lets go of the pad in the app left behind
and plugs one at rest in the new screen's front. Guide (or a device's
lone Back held) on a joined pad goes Home on the pad's own screen, the device's: only that device leaves (the
runner then clears its join), the game on the joined screen goes on. Rumble
follows the real pad (owner()), not the screen of the container that rumbles.

The TV can show a device's screen too (M6c step 2): the map's "tv" entry
names that device, and the TV's pads play there as its guests, the same way
(the device's own pads keep their numbers). A device that joined the TV
follows one level further, to the device the TV shows; a device that joined
another device stops there, since that screen only ever shows its own apps.
The TV's front is then the viewer (VIEWER), which never gets a pad: it only
shows a picture. Guide on a TV pad still goes Home on the TV, which ends the
watching.
"""
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Protocol

SCREEN_TV = "tv"  # the screen the TV's physical pads belong to
PADS_MODES = ("all", "one")  # /front "pads": a pad per player, or one shared (ADR 0026)
DEVICE_RE = re.compile(r"^d[0-9a-f]{12}$")  # a remote device's screen (runner's screens.py)
VIEWER = "couchdogs-tv-watch"  # the runner's viewer of a device screen (viewer.py)
# The most players a screen has. The runner draws at most this many and drops
# anything above; a 17th pad shares the last number rather than blanking every
# home's indicator.
MAX_PLAYERS = 16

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

LONG_HOLD = 1.0    # s: a Guide hold this long goes Home with either gesture
HOLD_NOTICE = 0.15  # s: a hold this long shows its progress (ADR 0033). Short
                    # enough to feel immediate, long enough that a plain tap
                    # never flashes a pill it was not going to do.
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
    player: int                       # its player number on `screen`
    screen: str                       # the screen it plays on now
    home: str = ""                    # the screen it arrived on (Guide goes Home there)
    own_player: int = 0               # its player number on `home`
    guide_since: float | None = None  # Guide went down at; None when up
    guide_used: bool = False          # this press already went Home
    tap_until: float | None = None    # a passed-through tap is down until
    tap_bits: int = 0                 # the buttons of that tap (HOME or BACK)
    back_since: float | None = None   # a lone Back, held back, went down at
    back_used: bool = False           # this Back press already went Home
    back_open: bool = False           # this Back press goes to the app as it is
    hold_shown: tuple[str, str] | None = None  # (screen, label) its hold's progress shows on (ADR 0033)
    sent: PadState = PadState()       # last state sent to the front app


@dataclass(eq=False)
class _Plug:
    """A plug in flight; its identity is the token forget() invalidates."""
    at_rest: bool  # finished pad starts released; False once an event came in


class Router:
    def __init__(self, make_pad: Callable[[str, int], VirtualPad],
                 inject: Callable[[str, VirtualPad], None],
                 remove: Callable[[str, VirtualPad], None],
                 go_home: Callable[[str], None], clock=time.monotonic,
                 spawn: Callable[[Callable[[], None]], None] | None = None,
                 on_error: Callable[[str], None] = lambda message: None,
                 may_plug: Callable[[str], bool] = lambda container: True,
                 on_plugged: Callable[[int, str, float], None] = lambda player, container, took: None,
                 on_guide: Callable[[int, str], None] = lambda player, message: None,
                 on_hold: Callable[[int | None, str, str, bool], None] = lambda player, screen, label, down: None,
                 on_overflow: Callable[[str], None] = lambda screen: None):
        """spawn runs a plug job (default: a daemon thread). on_error gets a
        failed plug's message. may_plug(container) False skips plugging for
        now (padd's backoff after a failure); a later event or set_front
        tries again.
        on_plugged(player, container, seconds) after a plug that went in,
        so the logs show how long plugging takes under a starting app.
        on_guide(player, message) on every Guide press and release, with how
        long it was held and what it did, to match "Home did nothing" reports
        against what the pad sent. Called under the lock: keep it cheap.
        on_hold(player, screen, label, down) when a Guide, lone Back or keyboard
        Escape hold starts showing its progress and when it ends (ADR 0033):
        `screen` is the pad's own, `player` is None for a keyboard (it has no
        pad), `label` "Home", or "Leave" while that screen is joined to another.
        Called under the lock too: padd queues it for a worker."""
        self.make_pad = make_pad
        self.inject = inject
        self.remove = remove
        self.go_home = go_home
        self.clock = clock
        self.spawn = spawn or _thread
        self.on_error = on_error
        self.may_plug = may_plug
        self.on_plugged = on_plugged
        self.on_guide = on_guide
        self.on_hold = on_hold
        self.on_overflow = on_overflow
        self._lock = threading.Lock()
        self._reals: dict[str, _Real] = {}
        self._pads: dict[tuple[int, str], VirtualPad] = {}
        # (player, container) being plugged -> that plug's token. forget()
        # drops the entry, so a plug that finishes later knows it is stale.
        self._plugging: dict[tuple[int, str], _Plug] = {}
        self._latest: dict[tuple[int, str], PadState] = {}  # per (player, container), for a pad still being plugged
        # One front per screen (the TV and one per remote device), the gesture
        # that screen's runner asked for, and the screens ever named. A screen
        # stays known once its front goes, so a Guide press after an app exits
        # still goes Home there, as the TV's did before the fronts split.
        self._fronts: dict[str, str] = {}
        self._gestures: dict[str, str] = {}
        # Screens whose front takes one shared pad (pads="one", ADR 0026), and
        # the real pad that drove it last there (rumble goes back to it).
        self._one_pad: set[str] = set()
        self._last_used: dict[str, str] = {}
        self._screens: set[str] = set()
        # container -> its screen, kept after the front moves so a plug that
        # finishes late still knows where its pad belongs (see screen_for).
        self._container_screens: dict[str, str] = {}
        self._joins: dict[str, str] = {}  # device screen -> the screen it joined
        # A device's keyboard hold, by device: the label its pill shows while it
        # does (ADR 0033, amended). No pad and no clock: the server has the key.
        self._key_holds: dict[str, str] = {}
        self._closed = False  # shutdown() ran: no new pads

    # -- runner side --

    def set_front(self, screen: str, container: str, gesture: str, pads: str = "all"):
        """pads "one": the container gets a single pad that every pad on the
        screen drives, last event wins (ADR 0026). Chromium-based apps need
        it: Chromium tells pads apart by their sysfs path up to "input",
        which is /sys/devices/virtual/ for every uinput pad, so it reads only
        the pad plugged last and the others are dead there."""
        if pads not in PADS_MODES:
            raise ValueError(f"pads: expected one of {', '.join(PADS_MODES)}, got {pads!r}")
        with self._lock:
            if self._fronts.get(screen) != container:
                self._release(self._fronts.get(screen))
                for real in self._reals.values():
                    if real.screen == screen:
                        real.tap_until = None  # a Guide tap belongs to the app left behind
            self._fronts[screen] = container
            self._gestures[screen] = gesture
            if pads == "one":
                self._one_pad.add(screen)
            else:
                self._one_pad.discard(screen)
            self._screens.add(screen)
            self._container_screens[container] = screen
            jobs = [self._plug_job(slot, container, at_rest=True)
                    for slot in sorted({self._slot(screen, p) for p in self._players_on(screen)})]
        self._spawn_all(jobs)

    def screen_for(self, container: str) -> str | None:
        """The screen whose front is (or was, until it was forgotten)
        `container`, or None. padd asks when a virtual pad rumbles: a remote
        pad's rumble goes back to its device, not to a local pad that happens to
        have the same player number."""
        with self._lock:
            return self._container_screens.get(container)

    def set_joins(self, joins: dict[str, str]):
        """The runner's whole join map: a device -> "tv" or another device (it
        joined that screen), "tv" -> a device (the TV shows it). Pads of a
        screen in the map move to where it points; pads of one no longer in it
        go back to their own screen. Any other entry is ignored (a screen or
        target that is neither the TV nor a device, joining yourself), and so
        is the TV/device cycle (the runner refuses those): those screens stay
        home. The same map again changes nothing."""
        with self._lock:
            kept = {}
            for screen, target in joins.items():
                if screen == SCREEN_TV:
                    if _is_device(target):
                        kept[screen] = target
                elif _is_device(screen) and (_is_device(target) or target == SCREEN_TV):
                    kept[screen] = target
            watched = kept.get(SCREEN_TV)
            if watched is not None and kept.get(watched) == SCREEN_TV:
                del kept[SCREEN_TV], kept[watched]
            self._joins = kept
            # Pads going back home move first: their numbers are theirs, so a
            # guest moving in after them gets a free one.
            reals = sorted(self._reals.values(),
                           key=lambda r: self._target(r.home) != r.home)
            jobs = [job for real in reals for job in self._move(real, self._target(real.home))]
        self._spawn_all(jobs)

    def owner(self, container: str, player: int) -> str | None:
        """The real pad (its path or remote key) that plays `player` in
        `container`'s screen now, or None. A rumble goes to that pad: a
        joined device's pad rumbles in the device's hands, not on a TV pad
        that happens to share the player number."""
        with self._lock:
            screen = self._container_screens.get(container)
            if screen in self._one_pad:
                last = self._reals.get(self._last_used.get(screen, ""))
                if last is not None and last.screen == screen:
                    return self._last_used[screen]
            for path, real in self._reals.items():
                if real.screen == screen and real.player == player:
                    return path
            return None

    def forget(self, container: str):
        """The container stopped: its virtual pads go. remove() and close()
        run outside the lock (they touch devices and the container)."""
        with self._lock:
            gone = [(key, pad) for key, pad in self._pads.items() if key[1] == container]
            for key, _ in gone:
                del self._pads[key]
            for key in [k for k in self._plugging if k[1] == container]:
                del self._plugging[key]  # its plug job removes and closes the pad it made
            # The screen keeps its gesture (and stays known), but has no front: a
            # Guide press still goes Home there, and the pads that come back are
            # plugged when the runner names the next front.
            for screen, front in list(self._fronts.items()):
                if front == container:
                    del self._fronts[screen]
            self._container_screens.pop(container, None)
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

    def shutdown(self):
        """padd is stopping: its virtual pads die with it, so every container
        is told they are gone (forget). An app that never hears "remove"
        keeps the dead pad, and gilrs then ignores the next pad that gets
        the same node name. No pads are made after this."""
        with self._lock:
            self._closed = True
            containers = sorted({c for _, c in self._pads} | {c for _, c in self._plugging})
        first_error = None
        for container in containers:
            try:
                self.forget(container)
            except Exception as e:  # noqa: BLE001  the other containers still get theirs
                first_error = first_error or e
        if first_error is not None:
            raise first_error

    # -- device side --

    def real_added(self, path: str, screen: str = SCREEN_TV, player: int | None = None) -> int:
        """Registers a real pad and returns its player number. A physical pad
        gets the lowest number free on its screen; a remote pad arrives with
        Moonlight's own number (its pad index + 1), so a client's players keep
        the pads its Moonlight gave them."""
        with self._lock:
            known = self._reals.get(path)
            if known is not None:
                return known.player
            own = player if player is not None else self._free_home_player(screen)
            if not 1 <= own <= MAX_PLAYERS:
                # A remote's own number (Moonlight's pad index + 1) past the
                # cap: share the last player rather than post one the runner
                # drops.
                self.on_overflow(screen)
                own = min(max(own, 1), MAX_PLAYERS)
            # A guest (a joined device's pad) holding that number makes way: a
            # screen's own pad that slept and woke up is its old player again.
            guest = next((r for r in self._reals.values()
                          if r.screen == screen and r.home != screen and r.player == own), None)
            real = _Real(own, screen, home=screen, own_player=own)
            self._reals[path] = real
            jobs = [self._renumber(guest)] if guest is not None else []
            # A pad of a device that already joined a screen goes straight there.
            target = self._target(screen)
            if target != screen:
                real.screen, real.player = target, self._free_player(target)
            front = self._fronts.get(real.screen)
            jobs.append(self._plug_job(self._slot(real.screen, real.player), front, at_rest=True)
                        if front is not None else None)
        self._spawn_all(jobs)
        return own

    def players(self) -> list[tuple[str, str, int]]:
        """(real, screen, player) for every real pad: where each plays now and
        as whom, for the controller indicator (padd's POST /inputs)."""
        with self._lock:
            return [(path, real.screen, real.player) for path, real in self._reals.items()]

    def real_removed(self, path: str):
        with self._lock:
            real = self._reals.pop(path, None)
            if real is None:
                return
            self._end_hold(real)  # unplugged mid-hold: the pill goes now
            # A pad still being plugged starts released. Only this screen's pads:
            # player numbers repeat per screen (a remote pad 1 and the TV's pad 1),
            # so a device leaving must not reset a press pending for the TV.
            slot = self._slot(real.screen, real.player)
            for key in [k for k in self._latest
                        if k[0] == slot
                        and self._container_screens.get(k[1]) == real.screen]:
                self._latest[key] = PadState()
            front = self._fronts.get(real.screen)
            pad = self._pads.get((slot, front)) if front is not None else None
            if pad is not None:
                pad.set(PadState())

    def update(self, path: str, state: PadState):
        with self._lock:
            real = self._reals.get(path)
            if real is None:  # late event from an unplugged pad
                return
            home, plug = self._route(real, state)
        if plug is not None:
            self.spawn(plug)
        if home is not None:
            self.go_home(home)

    def tick(self):
        """Notices Guide held still for LONG_HOLD (no events while still) and
        lets go of a passed-through Guide tap once TAP_HOLD is over."""
        homes = []
        with self._lock:
            for real in self._reals.values():
                for check in (self._held_long, self._back_held):
                    held, screen = check(real)
                    if held:
                        homes.append(screen)
                # No events while a button is still: the pill's progress still
                # has to start after HOLD_NOTICE (ADR 0033).
                self._notify_hold(real)
                if real.tap_until is not None and self.clock() >= real.tap_until:
                    real.tap_until = None
                    real.sent = replace(real.sent, buttons=real.sent.buttons & ~real.tap_bits)
                    front = self._fronts.get(real.screen)
                    if front is not None:
                        key = (self._slot(real.screen, real.player), front)
                        self._latest[key] = real.sent
                        # Only an existing pad: after a switch the old app was
                        # already released, and the new one never saw the tap.
                        pad = self._pads.get(key)
                        if pad is not None:
                            pad.set(real.sent)
        for screen in homes:
            self.go_home(screen)

    def key_hold(self, device: str, action: str):
        """A streamed device's lone Escape on its keyboard (ADR 0033, amended).

        The server holds the key back from the app and knows when the hold
        completes, because it is the one that has to swallow the release, so it
        says what happened: "hold_start" (the pill shows, as for a lone Back),
        "hold_cancel" (it was let go early, so the app gets its tap) and
        "hold_home" (it completed). Home and Leave are decided here, all the
        same, and Home goes to the device's own screen, which ends a join: a
        keyboard leaves exactly as a pad does."""
        home = None
        with self._lock:
            if action == "hold_start":
                self._show_key_hold(device)
            elif action in ("hold_cancel", "hold_home"):
                self._end_key_hold(device)
                if action == "hold_home" and device in self._screens:
                    home = device
        if home is not None:
            self.go_home(home)

    def input_screen(self, home: str) -> str:
        """The screen keys and pointer moves from `home` go to: the one a pad
        of `home` plays on (peripherals.py, ADR 0038)."""
        with self._lock:
            return self._target(home)

    def typing_on(self, screen: str) -> bool:
        """Whether an app is in front on `screen`, so a remote's digits type
        letters there (peripherals.py's multi-tap): not on a home (the
        screen's shell), not on the TV's viewer, not before a front is known."""
        with self._lock:
            front = self._fronts.get(screen)
        return front is not None and front != VIEWER and not front.endswith("-shell")

    # -- under the lock --

    def _slot(self, screen: str, player: int) -> int:
        """The virtual pad `player` drives on `screen`: its own, or the one
        shared pad of a pads="one" front."""
        return 1 if screen in self._one_pad else player

    def _players_on(self, screen: str) -> list[int]:
        return sorted({r.player for r in self._reals.values() if r.screen == screen})

    def _free_number(self, taken: set[int], screen: str) -> int:
        """The lowest free player number at most MAX_PLAYERS, or the last one.

        A screen with more than MAX_PLAYERS pads shares its last number, as a
        pads="one" app shares one pad: the alternative is a number the runner
        drops, which used to blank the whole screen's indicator.
        """
        for n in range(1, MAX_PLAYERS + 1):
            if n not in taken:
                return n
        self.on_overflow(screen)
        return MAX_PLAYERS

    def _free_player(self, screen: str) -> int:
        taken = {r.player for r in self._reals.values() if r.screen == screen}
        return self._free_number(taken, screen)

    def _free_home_player(self, screen: str) -> int:
        """The lowest number no pad of this screen's own holds: guests do not
        count, they move (see _renumber). A pad of its own playing elsewhere
        (the TV showing a device) still holds its number for when it comes
        back."""
        taken = {r.own_player for r in self._reals.values() if r.home == screen}
        return self._free_number(taken, screen)

    def _renumber(self, guest: _Real) -> Callable[[], None] | None:
        """Gives a guest the lowest number free on its screen (the one it held
        is wanted by the screen's own pad): its old pad is let go of, the new
        number gets one at rest. Returns the plug job."""
        front = self._fronts.get(guest.screen)
        if front is not None:
            key = (self._slot(guest.screen, guest.player), front)
            self._latest[key] = PadState()
            pad = self._pads.get(key)
            if pad is not None:
                pad.set(PadState())
        guest.tap_until = None
        guest.sent = PadState()
        guest.player = self._free_number(
            {r.player for r in self._reals.values()
             if r is not guest and r.screen == guest.screen}, guest.screen)
        return (self._plug_job(self._slot(guest.screen, guest.player), front, at_rest=True)
                if front is not None else None)

    def _target(self, home: str) -> str:
        """The screen a pad that arrived on `home` plays on: the one it joined,
        and one hop further when that is the TV (a device on the TV plays on
        the device the TV shows). A device that joined another device stops
        there, even if that device joined someone else: its screen shows its
        own apps, and its owner is the one looking at the TV."""
        target = self._joins.get(home, home)
        if target == SCREEN_TV and home != SCREEN_TV:
            return self._joins.get(SCREEN_TV, target)
        return target

    def _move(self, real: _Real, target: str) -> list[Callable[[], None] | None]:
        """Moves `real` to `target`'s screen: the pad left behind is let go of,
        and the new screen's front gets one at rest. Returns the plug jobs."""
        if real.screen == target:
            return []
        self._end_hold(real)  # a hold belongs to the screen it started on
        old_front = self._fronts.get(real.screen)
        if old_front is not None:
            key = (self._slot(real.screen, real.player), old_front)
            self._latest[key] = PadState()
            pad = self._pads.get(key)
            if pad is not None:
                pad.set(PadState())
        real.tap_until = None  # a Guide tap belongs to the app left behind
        real.sent = PadState()
        jobs = []
        if target == real.home:
            # A guest that took this number while the pad was away makes way,
            # as when a pad wakes up (real_added).
            guest = next((r for r in self._reals.values()
                          if r is not real and r.screen == target and r.home != target
                          and r.player == real.own_player), None)
            real.screen, real.player = target, real.own_player
            if guest is not None:
                jobs.append(self._renumber(guest))
        else:
            real.screen, real.player = target, self._free_player(target)
        front = self._fronts.get(target)
        jobs.append(self._plug_job(self._slot(target, real.player), front, at_rest=True)
                    if front is not None else None)
        return jobs

    def _home_for(self, real: _Real) -> str | None:
        """The screen to send Home to, or None while the runner has not named one
        (nothing to go home to yet; a later event or tick still can). A joined
        pad's Home is its own screen's: only that device leaves the TV."""
        return real.home if real.home in self._screens else None

    def _held_long(self, real: _Real) -> tuple[bool, str | None]:
        """Whether this is the hold that completes a Guide press, and the screen
        to send Home to."""
        if (real.guide_since is None or real.guide_used
                or self.clock() - real.guide_since < LONG_HOLD):
            return False, None
        home = self._home_for(real)
        if home is None:
            return False, None
        real.guide_used = True
        self._end_hold(real)
        self.on_guide(real.player, f"guide held {self._held_ms(real)} ms: home")
        return True, home

    def _back_held(self, real: _Real) -> tuple[bool, str | None]:
        """Whether a pad's lone Back just reached LONG_HOLD, and the
        screen to send Home to (the device's own, as for Guide)."""
        if (real.back_since is None or real.back_used
                or self.clock() - real.back_since < LONG_HOLD):
            return False, None
        home = self._home_for(real)
        if home is None:
            return False, None
        real.back_used = True
        self._end_hold(real)
        held = round((self.clock() - real.back_since) * 1000)
        self.on_guide(real.player, f"back held {held} ms: home")
        return True, home

    def _route_back(self, real: _Real, state: PadState) -> tuple[int, str | None]:
        """A pad's Back: the buttons to hide from the app now, and the
        screen to send Home to if this event completed the hold."""
        others = state.buttons & ~(BACK | HOME)
        if not state.buttons & BACK:
            if real.back_since is not None and not real.back_used:
                # Let go before LONG_HOLD: the app gets the press as a tap.
                real.tap_until, real.tap_bits = self.clock() + TAP_HOLD, BACK
            self._end_hold(real)
            real.back_since, real.back_used, real.back_open = None, False, False
            return 0, None
        if real.back_open:
            return 0, None
        if real.back_since is None and not real.back_used:
            if others:
                real.back_open = True  # down with other buttons: theirs
                return 0, None
            real.back_since = self.clock()
            self._notify_hold(real)
        if real.back_used:
            return BACK, None  # Home went: the rest of this press is not Back
        if others:
            # Another button joined: Back is a modifier, it goes on now.
            self._end_hold(real)
            real.back_since, real.back_open = None, True
            return 0, None
        held, screen = self._back_held(real)
        return BACK, screen if held else None

    def _held_ms(self, real: _Real) -> int:
        return round((self.clock() - real.guide_since) * 1000)

    def _hold_label(self, screen: str) -> str:
        """What the hold's progress says: "Leave" while that screen is joined to
        another one (its pads go Home to its own screen, so the press leaves the
        joined screen), "Home" otherwise (ADR 0033)."""
        return "Leave" if screen in self._joins else "Home"

    def _at_own_home(self, screen: str) -> bool:
        """Whether `screen` shows its own shell and watches no other screen: a
        Home from there changes nothing, so no pill promises one."""
        front = self._fronts.get(screen)
        return screen not in self._joins and front is not None and front.endswith("-shell")

    def _notify_hold(self, real: _Real):
        """Shows the hold's progress once it is long enough to be a hold, not a
        tap. Called under the lock; the callback only queues."""
        if real.hold_shown is not None or real.guide_used or real.back_used:
            return
        since = real.guide_since if real.guide_since is not None else real.back_since
        if since is None or self.clock() - since < HOLD_NOTICE:
            return
        # A "short" Guide goes Home on release however early it is let go, so a
        # bar could only ever be left half full, which would say the release
        # cancels Home. A lone Back is held back like a "long" Guide, so it
        # keeps its bar whatever gesture the front asked for (ADR 0033).
        if real.guide_since is not None and self._gestures.get(real.screen, "short") == "short":
            return
        home = self._home_for(real)
        if home is None or self._at_own_home(home):
            return
        # Remembered, so the cancel reaches the drawer that shows it even if
        # the join map changes before the release.
        real.hold_shown = (home, self._hold_label(home))
        self.on_hold(real.player, *real.hold_shown, True)

    def _end_hold(self, real: _Real):
        """Takes the hold's progress away (a release, a cancel, the action, an
        unplug), if it was showing."""
        if real.hold_shown is None:
            return
        shown, real.hold_shown = real.hold_shown, None
        self.on_hold(real.player, *shown, False)

    def _show_key_hold(self, device: str):
        """Shows a keyboard hold's progress: the pill a lone Back shows, saying
        "Leave" while that device is watching another screen."""
        if device in self._key_holds or self._at_own_home(device):
            return
        label = self._hold_label(device)
        self._key_holds[device] = label
        self.on_hold(None, device, label, True)

    def _end_key_hold(self, device: str):
        """Takes a keyboard hold's progress away, if it was showing (a lost
        cancel would also end at the pill's own end)."""
        label = self._key_holds.pop(device, None)
        if label is not None:
            self.on_hold(None, device, label, False)

    def _route(self, real: _Real, state: PadState) -> tuple[str | None, Callable[[], None] | None]:
        """Sends state to the front app's pad. Returns the screen to send
        Home (if this event completed a Home gesture) and the plug job to
        spawn when the front app has no pad for this player yet."""
        app_state = _without_home(state)
        home = None
        gesture = self._gestures.get(real.screen, "short")
        if state.buttons & HOME:
            if real.guide_since is None:
                real.guide_since, real.guide_used = self.clock(), False
                self.on_guide(real.player, "guide down")
            held, screen = self._held_long(real)
            if held:
                home = screen
            else:
                self._notify_hold(real)
        elif real.guide_since is not None:
            self._end_hold(real)
            held = self.clock() - real.guide_since
            outcome = "already went home"
            if not real.guide_used:
                if held >= LONG_HOLD or gesture == "short":
                    home = self._home_for(real)
                    outcome = "home" if home is not None else "no screen yet, nothing to go home to"
                elif gesture == "long":
                    real.tap_until, real.tap_bits = self.clock() + TAP_HOLD, HOME
                    outcome = f"tap passed to {self._fronts.get(real.screen)}"
            self.on_guide(real.player, f"guide up after {self._held_ms(real)} ms: {outcome}")
            real.guide_since, real.guide_used = None, False
        hide, screen = self._route_back(real, state)
        if screen is not None:
            home = screen
        app_state = replace(app_state, buttons=app_state.buttons & ~hide)
        if real.tap_until is not None:
            app_state = replace(app_state, buttons=app_state.buttons | real.tap_bits)
        front = self._fronts.get(real.screen)
        if front is None:
            return home, None
        real.sent = app_state
        key = (self._slot(real.screen, real.player), front)
        self._latest[key] = app_state
        if real.screen in self._one_pad:
            self._last_used[real.screen] = next(p for p, r in self._reals.items() if r is real)
        pad = self._pads.get(key)
        if pad is not None:
            pad.set(app_state)
            return home, None
        pending = self._plugging.get(key)
        if pending is not None:
            pending.at_rest = False  # this event is real state for the new app
            return home, None
        return home, self._plug_job(key[0], front, at_rest=False)

    def _plug_job(self, player: int, container: str, at_rest: bool) -> Callable[[], None] | None:
        """Marks (player, container) pending and returns the job that plugs
        it, or None when its pad exists, is already being plugged, or
        may_plug says not now. Cheap, so set_front can ask every second.
        at_rest: the finished pad starts released instead of with the
        player's latest state (plugs not started by an event)."""
        key = (player, container)
        if (self._closed or container == VIEWER or key in self._pads or key in self._plugging
                or not self.may_plug(container)):
            return None
        token = _Plug(at_rest)
        self._plugging[key] = token
        return lambda: self._plug(key, token)

    def _spawn_all(self, jobs: list[Callable[[], None] | None]):
        """Outside the lock: an inline spawn (tests) runs the job, which
        takes the lock itself."""
        for job in jobs:
            if job is not None:
                self.spawn(job)

    # -- plug job, on its own thread --

    def _plug(self, key: tuple[int, str], token: "_Plug"):
        """Makes and injects the pad without the lock, then stores it, or
        takes it out again if forget() ran meanwhile."""
        player, container = key
        started = self.clock()
        try:
            pad = self.make_pad(container, player)
        except Exception as e:  # noqa: BLE001
            self._plug_failed(key, token, f"player {player} into {container}: {e}")
            return
        try:
            self.inject(container, pad)
        except Exception as e:  # noqa: BLE001
            _close_quietly(pad)
            self._plug_failed(key, token, f"player {player} into {container}: {e}")
            return
        with self._lock:
            current = self._plugging.get(key) is token
            if current:
                del self._plugging[key]
                self._pads[key] = pad
                # Only the app in front gets input: a pad plugged for an app
                # that lost the front meanwhile stays at rest until it is back.
                screen = self._container_screens.get(container)
                if screen is not None and self._fronts.get(screen) == container:
                    pad.set(PadState() if token.at_rest
                            else self._latest.get(key, PadState()))
        if current:
            self.on_plugged(player, container, self.clock() - started)
        else:  # forgotten while plugging: the container is gone or going
            try:
                self.remove(container, pad)
            except Exception as e:  # noqa: BLE001
                self.on_error(f"player {player} out of {container}: {e}")
            _close_quietly(pad)

    def _plug_failed(self, key: tuple[int, str], token: "_Plug", message: str):
        with self._lock:
            if self._plugging.get(key) is token:
                del self._plugging[key]  # a later event tries again
        self.on_error(message)

    def _release(self, container: str | None):
        if container is None:
            return
        for (_, owner), pad in self._pads.items():
            if owner == container:
                pad.set(PadState())


def _is_device(screen) -> bool:
    return isinstance(screen, str) and DEVICE_RE.fullmatch(screen) is not None


def _thread(job: Callable[[], None]):
    threading.Thread(target=job, name="plug", daemon=True).start()


def _close_quietly(pad: VirtualPad):
    try:
        pad.close()
    except Exception:  # noqa: BLE001  the plug's own error is the one to report
        pass


def _without_home(state: PadState) -> PadState:
    return replace(state, buttons=state.buttons & ~HOME)
