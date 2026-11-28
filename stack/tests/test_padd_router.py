import pytest
from router import HOME, A, B, X, PadState, Router

PAD1 = "/dev/input/event20"
PAD2 = "/dev/input/event21"


class FakePad:
    def __init__(self, container, player):
        self.container = container
        self.player = player
        self.states = []
        self.closed = False

    def set(self, state):
        self.states.append(state)

    def nodes(self):
        return [f"/dev/input/fake-{self.container}-{self.player}"]

    def close(self):
        self.closed = True

    @property
    def last(self):
        return self.states[-1]


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class Rig:
    """Plug jobs run inline by default, so most tests read as if plugging
    were synchronous; hold = True queues them for run_plugs() (races)."""

    def __init__(self):
        self.made = []
        self.injected = []
        self.removed = []
        self.home = []
        self.errors = []
        self.jobs = []
        self.hold = False
        self.clock = Clock()
        self.router = Router(self.make_pad, self.inject, self.remove, self.home.append,
                             clock=self.clock, spawn=self.spawn, on_error=self.errors.append)

    def spawn(self, job):
        if self.hold:
            self.jobs.append(job)
        else:
            job()

    def run_plugs(self):
        jobs, self.jobs = self.jobs, []
        for job in jobs:
            job()

    def make_pad(self, container, player):
        pad = FakePad(container, player)
        self.made.append(pad)
        return pad

    def inject(self, container, pad):
        self.injected.append((container, pad))

    def remove(self, container, pad):
        self.removed.append((container, pad))

    def pad(self, container, player=1):
        found = [p for p in self.made if p.container == container and p.player == player]
        assert len(found) == 1, found
        return found[0]


@pytest.fixture
def rig():
    rig = Rig()
    rig.router.set_front("tv", "couchdogs-tv-shell", "short")
    return rig


def test_players_numbered_in_order_and_reused(rig):
    r = rig.router
    assert r.real_added(PAD1) == 1
    assert r.real_added(PAD2) == 2
    r.real_removed(PAD1)
    assert r.real_added("/dev/input/event22") == 1


def test_a_seventeenth_player_shares_the_last_number_and_is_logged(rig):
    # The runner has 16 player slots; padd must never post a 17th, or every
    # home's indicator would be dropped with it (review finding 2).
    r = rig.router
    overflow = []
    r.on_overflow = overflow.append
    for i in range(1, 17):
        assert r.real_added(f"/dev/input/event{20 + i}") == i
    assert r.real_added("/dev/input/event99") == 16
    assert overflow == ["tv"]
    assert max(player for _, _, player in r.players()) == 16
    # A remote's own number past the cap is clamped and logged too.
    dev = "d0123456789ab"
    overflow.clear()
    assert r.real_added("remote:d0123456789ab:0", screen=dev, player=20) == 16
    assert overflow == [dev]


def test_input_goes_only_to_front(rig):
    r = rig.router
    r.real_added(PAD1)
    r.update(PAD1, PadState(buttons=A))
    r.update(PAD1, PadState())
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=B))
    shell = rig.pad("couchdogs-tv-shell")
    esde = rig.pad("couchdogs-app-es-de")
    assert PadState(buttons=B) not in shell.states
    assert esde.states == [PadState(), PadState(buttons=B)]  # plugged at rest on set_front


def test_each_player_gets_own_pad(rig):
    r = rig.router
    r.real_added(PAD1)
    r.real_added(PAD2)
    r.update(PAD1, PadState(buttons=A))
    r.update(PAD2, PadState(buttons=B))
    assert rig.pad("couchdogs-tv-shell", 1).states == [PadState(), PadState(buttons=A)]
    assert rig.pad("couchdogs-tv-shell", 2).states == [PadState(), PadState(buttons=B)]


def test_switch_releases_previous_pad(rig):
    r = rig.router
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=A, ls=(20000, -3000), rt=255))
    r.set_front("tv", "couchdogs-tv-shell", "short")
    assert rig.pad("couchdogs-app-es-de").last == PadState()


def test_guide_while_holding_releases_app(rig):
    r = rig.router
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=A, ls=(32767, 0)))
    r.update(PAD1, PadState(buttons=A | HOME, ls=(32767, 0)))
    rig.clock.now += 0.2
    r.update(PAD1, PadState(buttons=A, ls=(32767, 0)))
    assert rig.home == ["tv"]
    # The runner answers Home by moving the front to the shell.
    r.set_front("tv", "couchdogs-tv-shell", "short")
    assert rig.pad("couchdogs-app-es-de").last == PadState()


def test_unplug_releases(rig):
    r = rig.router
    r.real_added(PAD1)
    r.update(PAD1, PadState(buttons=A, rs=(0, 32767)))
    r.real_removed(PAD1)
    assert rig.pad("couchdogs-tv-shell").last == PadState()
    r.update(PAD1, PadState(buttons=B))  # late event from a gone pad: dropped
    assert rig.pad("couchdogs-tv-shell").last == PadState()


def test_short_guide_goes_home_not_to_app(rig):
    r = rig.router
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 0.3
    r.update(PAD1, PadState())
    assert rig.home == ["tv"]
    assert all(not s.buttons & HOME for s in rig.pad("couchdogs-app-es-de").states)


def test_short_guide_released_late_still_goes_home(rig):
    # TV check: Home "only after a few tries". A press released between
    # SHORT_PRESS and LONG_HOLD used to do nothing at all.
    r = rig.router
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 0.7
    r.update(PAD1, PadState())
    assert rig.home == ["tv"]


def test_short_gesture_hold_also_goes_home_once(rig):
    r = rig.router
    r.real_added(PAD1)
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 1.0
    r.tick()
    assert rig.home == ["tv"]
    rig.clock.now += 0.5
    r.update(PAD1, PadState())
    r.tick()
    assert rig.home == ["tv"]


def test_long_gesture_passes_short_guide(rig):
    r = rig.router
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-plex", "long")
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 0.2
    r.update(PAD1, PadState())
    plex = rig.pad("couchdogs-app-plex")
    assert rig.home == []
    assert any(s.buttons & HOME for s in plex.states)
    rig.clock.now += 0.1
    r.tick()
    assert plex.last == PadState()

    plex.states.clear()
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 1.0
    r.tick()  # no new event while the button is held still
    assert rig.home == ["tv"]
    rig.clock.now += 0.3
    r.update(PAD1, PadState())
    assert rig.home == ["tv"]
    assert all(not s.buttons & HOME for s in plex.states)


def test_long_hold_detected_on_next_event_without_tick(rig):
    r = rig.router
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-plex", "long")
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 1.2
    r.update(PAD1, PadState(buttons=HOME, ls=(100, 0)))
    assert rig.home == ["tv"]


def test_pad_injected_once_per_container(rig):
    r = rig.router
    r.real_added(PAD1)
    for _ in range(3):
        r.update(PAD1, PadState(buttons=A))
        r.update(PAD1, PadState())
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=A))
    r.set_front("tv", "couchdogs-tv-shell", "short")
    r.update(PAD1, PadState(buttons=A))
    containers = [c for c, _ in rig.injected]
    assert containers == ["couchdogs-tv-shell", "couchdogs-app-es-de"]
    assert len(rig.made) == 2


def test_replugged_player_reuses_its_pad(rig):
    r = rig.router
    r.real_added(PAD1)
    r.update(PAD1, PadState(buttons=A))
    r.real_removed(PAD1)
    r.real_added(PAD2)
    r.update(PAD2, PadState(buttons=B))
    assert len(rig.made) == 1
    assert rig.pad("couchdogs-tv-shell").last == PadState(buttons=B)


def test_forget_closes_pads(rig):
    r = rig.router
    r.real_added(PAD1)
    r.real_added(PAD2)
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=A))
    r.update(PAD2, PadState(buttons=A))
    r.set_front("tv", "couchdogs-tv-shell", "short")
    r.forget("couchdogs-app-es-de")
    esde = [p for p in rig.made if p.container == "couchdogs-app-es-de"]
    assert len(esde) == 2 and all(p.closed for p in esde)
    assert sorted(p.player for _, p in rig.removed) == [1, 2]
    # Coming back later makes fresh pads, one per player.
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=B))
    assert len([p for p in rig.made if p.container == "couchdogs-app-es-de"]) == 4


def test_go_home_called_outside_lock(rig):
    r = rig.router
    seen = []

    def go_home(screen):
        # Must not deadlock: the runner answers Home with set_front.
        seen.append(r._lock.acquire(blocking=False))
        r._lock.release()

    r.go_home = go_home
    r.real_added(PAD1)
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 0.1
    r.update(PAD1, PadState())
    assert seen == [True]


def test_no_front_drops_input():
    rig = Rig()
    rig.router.real_added(PAD1)
    rig.router.update(PAD1, PadState(buttons=A))
    assert rig.made == []


def test_guide_goes_home_when_inject_fails(rig):
    r = rig.router

    def broken_inject(container, pad):
        raise OSError("container gone")

    rig.router.inject = broken_inject
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 0.2
    r.update(PAD1, PadState())
    assert rig.home == ["tv"]
    assert rig.errors and "container gone" in rig.errors[0]
    assert rig.made and all(p.closed for p in rig.made)


def test_guide_goes_home_while_plug_pending(rig):
    # TV check: Guide during ES-DE's startup was lost while the reader
    # waited on docker exec. A whole press must go Home before the pad is in.
    r = rig.router
    rig.hold = True
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.real_added(PAD1)
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 0.1
    r.update(PAD1, PadState())
    assert rig.home == ["tv"]
    assert len(rig.jobs) == 1  # one plug, not one per event
    rig.run_plugs()
    esde = rig.pad("couchdogs-app-es-de")
    assert all(not s.buttons & HOME for s in esde.states)


def test_latest_state_delivered_when_plug_finishes(rig):
    r = rig.router
    rig.hold = True
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=A))
    r.update(PAD1, PadState(buttons=A | B, ls=(1000, 0)))
    assert rig.made == []  # nothing made on the reader's thread
    rig.run_plugs()
    assert rig.pad("couchdogs-app-es-de").states == [PadState(buttons=A | B, ls=(1000, 0))]
    r.update(PAD1, PadState())
    assert rig.pad("couchdogs-app-es-de").last == PadState()


def test_plug_finishing_after_front_moved_sends_nothing(rig):
    r = rig.router
    rig.hold = True
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=A))
    r.set_front("tv", "couchdogs-tv-shell", "short")
    rig.run_plugs()
    esde = rig.pad("couchdogs-app-es-de")
    assert esde.states == [] and not esde.closed
    # Back in front: the stored pad is used, not plugged again.
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=B))
    rig.run_plugs()
    assert esde.states == [PadState(buttons=B)]
    assert [c for c, _ in rig.injected].count("couchdogs-app-es-de") == 1


def test_forget_during_plug_closes_the_pad(rig):
    r = rig.router
    rig.hold = True
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=A))
    r.forget("couchdogs-app-es-de")
    rig.run_plugs()
    esde = rig.pad("couchdogs-app-es-de")
    assert esde.closed and esde.states == []
    assert [(c, p) for c, p in rig.removed] == [("couchdogs-app-es-de", esde)]
    # A fresh plug later is not mistaken for the stale one.
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=B))
    rig.run_plugs()
    fresh = [p for p in rig.made if p.container == "couchdogs-app-es-de" and not p.closed]
    assert len(fresh) == 1 and fresh[0].states == [PadState(buttons=B)]


def test_forget_then_new_plug_while_old_in_flight(rig):
    r = rig.router
    rig.hold = True
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=A))
    old_job = rig.jobs.pop()
    r.forget("couchdogs-app-es-de")
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=B))
    rig.run_plugs()  # the new plug finishes first
    old_job()
    live = [p for p in rig.made if not p.closed and p.container == "couchdogs-app-es-de"]
    assert len(live) == 1 and live[0].states == [PadState(buttons=B)]
    assert len(rig.removed) == 1 and rig.removed[0][1].closed


def test_plug_reports_how_long_it_took(rig):
    r = rig.router
    plugged = []
    r.on_plugged = lambda player, container, took: plugged.append((player, container, took))

    def slow_inject(container, pad):
        rig.clock.now += 0.4
        rig.inject(container, pad)

    r.inject = slow_inject
    r.real_added(PAD1)
    r.update(PAD1, PadState(buttons=A))
    assert plugged == [(1, "couchdogs-tv-shell", pytest.approx(0.4))]


def test_failed_plug_retried_by_next_event(rig):
    r = rig.router
    fails = [OSError("not yet")]

    def flaky_make(container, player):
        if fails:
            raise fails.pop()
        return rig.make_pad(container, player)

    r.real_added(PAD1)
    r.make_pad = flaky_make
    r.set_front("tv", "couchdogs-app-es-de", "short")  # the pre-plug fails
    assert rig.errors == ["player 1 into couchdogs-app-es-de: not yet"]
    assert [p.container for p in rig.made] == ["couchdogs-tv-shell"]
    r.update(PAD1, PadState(buttons=B))
    assert rig.pad("couchdogs-app-es-de").states == [PadState(buttons=B)]


def test_may_plug_false_skips_plugging(rig):
    r = rig.router
    r.may_plug = lambda container: False
    r.real_added(PAD1)
    r.update(PAD1, PadState(buttons=A))
    assert rig.made == []
    r.may_plug = lambda container: True
    r.update(PAD1, PadState(buttons=A))
    assert len(rig.made) == 1


def test_unplug_while_plug_pending_leaves_pad_at_rest(rig):
    r = rig.router
    rig.hold = True
    r.real_added(PAD1)
    r.update(PAD1, PadState(buttons=A))
    r.real_removed(PAD1)
    rig.run_plugs()
    assert rig.pad("couchdogs-tv-shell").states == [PadState()]


def test_update_does_not_hold_lock_during_plug(rig):
    r = rig.router
    seen = []

    def make_pad(container, player):
        seen.append(r._lock.acquire(blocking=False))
        r._lock.release()
        return rig.make_pad(container, player)

    r.make_pad = make_pad
    r.real_added(PAD1)
    r.update(PAD1, PadState(buttons=A))
    assert seen == [True]


def test_forget_closes_every_pad_when_remove_fails(rig):
    r = rig.router
    r.real_added(PAD1)
    r.real_added(PAD2)
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=A))
    r.update(PAD2, PadState(buttons=A))
    r.set_front("tv", "couchdogs-tv-shell", "short")

    def broken_remove(container, pad):
        raise OSError("container gone")

    r.remove = broken_remove
    with pytest.raises(OSError):
        r.forget("couchdogs-app-es-de")
    esde = [p for p in rig.made if p.container == "couchdogs-app-es-de"]
    assert len(esde) == 2 and all(p.closed for p in esde)


def test_long_gesture_tap_lasts_a_few_frames(rig):
    r = rig.router
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-plex", "long")
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 0.2
    r.update(PAD1, PadState())
    plex = rig.pad("couchdogs-app-plex")
    assert plex.last.buttons & HOME
    rig.clock.now += 0.01
    r.update(PAD1, PadState(buttons=A))  # other input keeps the tap down
    assert plex.last == PadState(buttons=A | HOME)
    r.tick()
    assert plex.last.buttons & HOME
    rig.clock.now += 0.05
    r.tick()
    assert plex.last == PadState(buttons=A)
    r.tick()
    assert plex.last == PadState(buttons=A)


# -- pre-plug: pads go in when a container comes to the front --

def test_set_front_plugs_every_player(rig):
    r = rig.router
    r.real_added(PAD1)
    r.real_added(PAD2)
    r.set_front("tv", "couchdogs-app-es-de", "short")
    esde = sorted(p.player for p in rig.made if p.container == "couchdogs-app-es-de")
    assert esde == [1, 2]


def test_repeated_set_front_does_not_plug_twice(rig):
    r = rig.router
    rig.hold = True
    r.real_added(PAD1)
    rig.run_plugs()
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.set_front("tv", "couchdogs-app-es-de", "short")  # runner's reconcile, plug still pending
    assert len(rig.jobs) == 1
    rig.run_plugs()
    r.set_front("tv", "couchdogs-app-es-de", "short")  # and once the pad is in
    assert rig.jobs == []
    assert len([p for p in rig.made if p.container == "couchdogs-app-es-de"]) == 1


def test_real_added_with_front_plugs_at_once(rig):
    r = rig.router
    r.real_added(PAD1)
    assert rig.pad("couchdogs-tv-shell").states == [PadState()]
    assert [c for c, _ in rig.injected] == ["couchdogs-tv-shell"]


def test_real_added_without_front_plugs_nothing():
    rig = Rig()
    rig.router.real_added(PAD1)
    assert rig.made == []


def test_set_front_retries_once_may_plug_allows(rig):
    r = rig.router
    r.real_added(PAD1)
    r.may_plug = lambda container: container != "couchdogs-app-es-de"
    r.set_front("tv", "couchdogs-app-es-de", "short")
    assert [p.container for p in rig.made] == ["couchdogs-tv-shell"]
    r.may_plug = lambda container: True
    r.set_front("tv", "couchdogs-app-es-de", "short")  # the runner's next /front
    assert rig.pad("couchdogs-app-es-de").states == [PadState()]


def test_pre_plugged_pad_starts_at_rest_then_gets_input(rig):
    r = rig.router
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "short")
    esde = rig.pad("couchdogs-app-es-de")
    assert esde.states == [PadState()]
    r.update(PAD1, PadState(buttons=A, ls=(500, 0)))
    assert esde.states == [PadState(), PadState(buttons=A, ls=(500, 0))]
    assert len([p for p in rig.made if p.container == "couchdogs-app-es-de"]) == 1


def test_button_held_across_set_front_arrives_released(rig):
    # A held from the shell (the press that launched the app) must not
    # arrive pressed in the app that just came to front.
    r = rig.router
    r.real_added(PAD1)
    r.update(PAD1, PadState(buttons=A))
    r.set_front("tv", "couchdogs-app-es-de", "short")
    esde = rig.pad("couchdogs-app-es-de")
    assert esde.states == [PadState()]
    r.tick()
    assert esde.states == [PadState()]
    r.update(PAD1, PadState())
    assert esde.states == [PadState(), PadState()]


def test_event_during_pre_plug_sends_latest_state(rig):
    r = rig.router
    rig.hold = True
    r.real_added(PAD1)
    rig.run_plugs()
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=B))  # pre-plug still pending
    rig.run_plugs()
    assert rig.pad("couchdogs-app-es-de").states == [PadState(buttons=B)]


def test_shutdown_unplugs_every_container_and_plugs_no_more(rig):
    # padd stopping kills its virtual pads; an app that never hears "remove"
    # (gilrs) keeps the dead pad and ignores a later pad on the same node name.
    r = rig.router
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.shutdown()
    assert sorted(c for c, _ in rig.removed) == ["couchdogs-app-es-de", "couchdogs-tv-shell"]
    assert all(p.closed for p in rig.made)
    made = len(rig.made)
    r.set_front("tv", "couchdogs-tv-shell", "short")
    r.update(PAD1, PadState(buttons=A))
    r.real_added(PAD2)
    assert len(rig.made) == made


def test_shutdown_unplugs_the_rest_when_one_remove_fails(rig):
    r = rig.router
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "short")

    def remove(container, pad):
        rig.removed.append((container, pad))
        if container == "couchdogs-app-es-de":
            raise RuntimeError("exec failed")
    r.remove = remove
    with pytest.raises(RuntimeError):
        r.shutdown()
    assert sorted(c for c, _ in rig.removed) == ["couchdogs-app-es-de", "couchdogs-tv-shell"]
    assert all(p.closed for p in rig.made)


def test_guide_presses_are_logged_with_time_and_outcome(rig):
    # TV reports "Home inconsistent": the log shows what padd saw of each press.
    r = rig.router
    said = []
    r.on_guide = lambda player, message: said.append((player, message))
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 0.25
    r.update(PAD1, PadState())
    assert said == [(1, "guide down"), (1, "guide up after 250 ms: home")]

    said.clear()
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 1.0
    r.tick()
    rig.clock.now += 0.2
    r.update(PAD1, PadState())
    assert said == [(1, "guide down"), (1, "guide held 1000 ms: home"),
                    (1, "guide up after 1200 ms: already went home")]


def test_guide_tap_passed_to_app_is_logged(rig):
    r = rig.router
    said = []
    r.on_guide = lambda player, message: said.append(message)
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-plex", "long")
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 0.1
    r.update(PAD1, PadState())
    assert said == ["guide down", "guide up after 100 ms: tap passed to couchdogs-app-plex"]


def test_guide_without_a_screen_is_logged():
    bare = Rig()  # the runner has not named a front yet
    r = bare.router
    said = []
    r.on_guide = lambda player, message: said.append(message)
    r.real_added(PAD1)
    r.update(PAD1, PadState(buttons=HOME))
    bare.clock.now += 0.1
    r.update(PAD1, PadState())
    assert said[-1] == "guide up after 100 ms: no screen yet, nothing to go home to"


# -- one front per screen (M6a Task 9) --

def test_fronts_are_per_screen(rig):
    # A device's screen switching apps must not release the TV's pads: the
    # runner serves one screen per device, and each has its own front.
    r = rig.router
    r.set_front("dabc", "couchdogs-dabc-shell", "short")
    r.real_added(PAD1)
    r.update(PAD1, PadState(buttons=A))
    r.set_front("dabc", f"couchdogs-dabc-app", "short")
    assert rig.pad("couchdogs-tv-shell").last == PadState(buttons=A)


def test_remote_real_belongs_to_its_screen(rig):
    # real_added with a screen and Moonlight's pad number: the pad is plugged
    # into that screen only, and a Guide press goes Home on that screen.
    r = rig.router
    r.set_front("dabc", "couchdogs-dabc-shell", "short")
    assert r.real_added("remote:dabc:0", screen="dabc", player=1) == 1
    r.update("remote:dabc:0", PadState(buttons=A))
    assert rig.pad("couchdogs-dabc-shell").last == PadState(buttons=A)
    r.update("remote:dabc:0", PadState(buttons=HOME))
    rig.clock.now += 0.2
    r.update("remote:dabc:0", PadState())
    assert rig.home == ["dabc"]
    assert all(p.container != "couchdogs-tv-shell" for p in rig.made)


def test_forget_of_one_screen_keeps_the_other(rig):
    r = rig.router
    r.set_front("dabc", "couchdogs-dabc-shell", "short")
    r.real_added("remote:dabc:0", screen="dabc", player=1)
    r.update("remote:dabc:0", PadState(buttons=A))
    r.real_added(PAD1)
    r.update(PAD1, PadState(buttons=B))

    r.forget("couchdogs-dabc-shell")

    assert rig.pad("couchdogs-tv-shell").last == PadState(buttons=B)
    assert r.screen_for("couchdogs-dabc-shell") is None
    assert r.screen_for("couchdogs-tv-shell") == "tv"
    # The pad of the forgotten screen goes nowhere now.
    r.update("remote:dabc:0", PadState(buttons=X))
    assert all(p.container != "couchdogs-dabc-shell" or p.closed for p in rig.made)


def test_remote_leave_keeps_tv_press(rig):
    # Review fix: player numbers are per screen, so a remote pad (remote:dabc:0 is
    # player 1) shares its number with the TV's first pad. A device leaving used to
    # reset the TV's pending press, which then arrived released in the TV's app.
    r = rig.router
    r.set_front("dabc", "couchdogs-dabc-shell", "short")
    rig.hold = True                        # plugs queued: the TV pad is still being made
    r.real_added(PAD1)
    r.update(PAD1, PadState(buttons=A))    # A goes down while the plug is pending
    r.real_added("remote:dabc:0", screen="dabc", player=1)
    r.real_removed("remote:dabc:0")        # the device left before the TV's plug finished
    rig.run_plugs()

    assert rig.pad("couchdogs-tv-shell").last == PadState(buttons=A)


# -- one shared pad (Chromium apps, ADR 0026) --

def test_one_pad_app_gets_a_single_pad_fed_by_every_player(rig):
    # Chromium keys pads by sysfs path up to "input", which is the same for
    # every uinput pad: it reads only the last one plugged. So such an app
    # gets one pad, and every pad on the screen drives it.
    r = rig.router
    r.real_added(PAD1)
    r.real_added(PAD2)
    r.set_front("tv", "couchdogs-tv-vacuumtube", "short", pads="one")
    assert [p.player for p in rig.made if p.container == "couchdogs-tv-vacuumtube"] == [1]
    r.update(PAD2, PadState(buttons=A))
    r.update(PAD2, PadState())
    r.update(PAD1, PadState(buttons=B))
    shared = rig.pad("couchdogs-tv-vacuumtube", 1)
    assert shared.states == [PadState(), PadState(buttons=A), PadState(), PadState(buttons=B)]
    assert [p.player for p in rig.made if p.container == "couchdogs-tv-vacuumtube"] == [1]


def test_one_pad_keeps_player_numbers_for_other_apps(rig):
    r = rig.router
    r.real_added(PAD1)
    assert r.real_added(PAD2) == 2
    r.set_front("tv", "couchdogs-tv-vacuumtube", "short", pads="one")
    r.set_front("tv", "couchdogs-tv-es-de", "short")
    r.update(PAD2, PadState(buttons=A))
    assert rig.pad("couchdogs-tv-es-de", 2).last == PadState(buttons=A)


def test_one_pad_guest_moving_in_drives_the_shared_pad(rig):
    # The real case: the TV joins a device showing YouTube; the TV pad and the
    # device's pad both land on the device's screen.
    r = rig.router
    dev = "d9c68b515d77b"
    r.set_front(dev, f"couchdogs-{dev}-vacuumtube", "short", pads="one")
    r.real_added("remote:d9c68b515d77b:0", screen=dev, player=1)
    r.real_added(PAD1)
    r.set_joins({"tv": dev})
    r.update(PAD1, PadState(buttons=A))
    r.update("remote:d9c68b515d77b:0", PadState(buttons=B))
    made = [p for p in rig.made if p.container == f"couchdogs-{dev}-vacuumtube"]
    assert [p.player for p in made] == [1]
    assert made[0].states[-2:] == [PadState(buttons=A), PadState(buttons=B)]


def test_one_pad_rumble_goes_to_the_pad_used_last(rig):
    r = rig.router
    r.real_added(PAD1)
    r.real_added(PAD2)
    r.set_front("tv", "couchdogs-tv-vacuumtube", "short", pads="one")
    r.update(PAD2, PadState(buttons=A))
    assert r.owner("couchdogs-tv-vacuumtube", 1) == PAD2
    r.update(PAD1, PadState(buttons=A))
    assert r.owner("couchdogs-tv-vacuumtube", 1) == PAD1


def test_one_pad_release_on_switch(rig):
    r = rig.router
    r.real_added(PAD1)
    r.real_added(PAD2)
    r.set_front("tv", "couchdogs-tv-vacuumtube", "short", pads="one")
    r.update(PAD2, PadState(buttons=A))
    r.set_front("tv", "couchdogs-tv-shell", "short")
    assert rig.pad("couchdogs-tv-vacuumtube", 1).last == PadState()


def test_unknown_pads_mode_is_refused(rig):
    with pytest.raises(ValueError):
        rig.router.set_front("tv", "c", "short", pads="two")


# -- Back held alone = Home on a remote device (no Guide reaches us) --

DEV = "d9c68b515d77b"
DPAD = "remote:d9c68b515d77b:0"
BACK = 0x0020
LB = 0x0100
X = 0x4000


def device(rig, app="shell"):
    r = rig.router
    r.set_front(DEV, f"couchdogs-{DEV}-{app}", "short")
    r.real_added(DPAD, screen=DEV, player=1)
    return r


def test_device_back_held_goes_home_and_app_never_sees_it(rig):
    # A handheld on SteamOS keeps its Steam button for itself; YouTube takes
    # every button for something, so a lone Back is held back from the app.
    r = device(rig, "vacuumtube")
    r.update(DPAD, PadState(buttons=X))
    r.update(DPAD, PadState())
    r.update(DPAD, PadState(buttons=BACK))
    rig.clock.now += 0.5
    r.tick()
    assert rig.home == []
    rig.clock.now += 0.5
    r.tick()
    assert rig.home == [DEV]
    rig.clock.now += 1.0
    r.tick()
    r.update(DPAD, PadState())
    assert rig.home == [DEV]
    pad = rig.pad(f"couchdogs-{DEV}-vacuumtube")
    assert all(not st.buttons & BACK for st in pad.states)


def test_device_back_tap_reaches_app_as_a_tap(rig):
    r = device(rig, "vacuumtube")
    r.update(DPAD, PadState(buttons=X))
    r.update(DPAD, PadState())
    pad = rig.pad(f"couchdogs-{DEV}-vacuumtube")
    r.update(DPAD, PadState(buttons=BACK))
    assert pad.last.buttons & BACK == 0
    rig.clock.now += 0.3
    r.update(DPAD, PadState())
    assert pad.last == PadState(buttons=BACK)
    rig.clock.now += 0.1
    r.tick()
    assert pad.last == PadState()
    assert rig.home == []


def test_device_back_with_another_button_goes_on_at_once(rig):
    # Back as a modifier (RetroArch hotkeys, Dolphin's Back+LB): no wait.
    r = device(rig, "es-de")
    r.update(DPAD, PadState(buttons=X))
    r.update(DPAD, PadState())
    pad = rig.pad(f"couchdogs-{DEV}-es-de")
    r.update(DPAD, PadState(buttons=BACK))
    r.update(DPAD, PadState(buttons=BACK | LB))
    assert pad.last == PadState(buttons=BACK | LB)
    rig.clock.now += 2.0
    r.tick()
    r.update(DPAD, PadState(buttons=BACK))
    assert pad.last == PadState(buttons=BACK)
    assert rig.home == []
    r.update(DPAD, PadState())
    rig.clock.now += 0.1
    r.tick()
    assert pad.last == PadState()


def test_device_back_down_while_others_held_is_not_held_back(rig):
    r = device(rig, "es-de")
    r.update(DPAD, PadState(buttons=LB))
    pad = rig.pad(f"couchdogs-{DEV}-es-de")
    r.update(DPAD, PadState(buttons=LB | BACK))
    assert pad.last == PadState(buttons=LB | BACK)
    r.update(DPAD, PadState(buttons=BACK))
    rig.clock.now += 2.0
    r.tick()
    assert rig.home == []


def test_device_back_while_joined_leaves_to_its_own_screen(rig):
    r = rig.router
    r.set_front(DEV, f"couchdogs-{DEV}-shell", "short")
    r.set_front("tv", "couchdogs-tv-vacuumtube", "short", pads="one")
    r.real_added(DPAD, screen=DEV, player=1)
    r.set_joins({DEV: "tv"})
    r.update(DPAD, PadState(buttons=BACK))
    rig.clock.now += 1.0
    r.update(DPAD, PadState(buttons=BACK))
    assert rig.home == [DEV]


def test_tv_pad_back_held_goes_home_too(rig):
    # One gesture on every home: the TV's pads have Guide, and a lone Back
    # held 1 s goes Home there as well, held back from the app the same way.
    r = rig.router
    r.set_front("tv", "couchdogs-tv-vacuumtube", "short")
    r.real_added(PAD1)
    r.update(PAD1, PadState(buttons=BACK))
    rig.clock.now += 0.5
    r.tick()
    assert rig.home == []
    rig.clock.now += 0.5
    r.tick()
    assert rig.home == ["tv"]
    r.update(PAD1, PadState())
    assert all(not st.buttons & BACK for st in rig.pad("couchdogs-tv-vacuumtube").states)


def test_tv_pad_back_with_another_button_goes_on_at_once(rig):
    # Dolphin's Back+Start (stop) and Back+LB on the TV stay as they were.
    r = rig.router
    r.set_front("tv", "couchdogs-tv-es-de", "short")
    r.real_added(PAD1)
    pad = rig.pad("couchdogs-tv-es-de")
    r.update(PAD1, PadState(buttons=BACK))
    r.update(PAD1, PadState(buttons=BACK | LB))
    assert pad.last == PadState(buttons=BACK | LB)
    rig.clock.now += 2.0
    r.tick()
    assert rig.home == []


def test_device_back_home_then_fresh_hold_goes_home_again(rig):
    r = device(rig)
    r.update(DPAD, PadState(buttons=BACK))
    rig.clock.now += 1.0
    r.tick()
    r.update(DPAD, PadState(buttons=BACK | X))  # still masked: Home went
    r.update(DPAD, PadState())
    assert rig.home == [DEV]
    r.update(DPAD, PadState(buttons=BACK))
    rig.clock.now += 1.0
    r.tick()
    assert rig.home == [DEV, DEV]


# -- a hold's progress (ADR 0033) -------------------------------------------

def test_a_long_guide_hold_shows_progress_once_and_takes_it_away(rig):
    # A "long" front can be let go early as a tap, so its hold has a bar to
    # fill; a "short" one has nothing to cancel (see below).
    r = rig.router
    holds = []
    r.on_hold = lambda player, screen, label, down: holds.append((player, screen, label, down))
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "long")
    r.update(PAD1, PadState(buttons=HOME))
    assert holds == []  # the press itself is not a hold: no flash on a tap
    rig.clock.now += 0.2
    r.tick()
    assert holds == [(1, "tv", "Home", True)]
    rig.clock.now += 0.4
    r.tick()
    assert len(holds) == 1  # one start message, not one per tick
    r.update(PAD1, PadState())
    assert holds[-1] == (1, "tv", "Home", False)
    assert rig.home == []  # let go before the second: the app gets its tap


def test_a_short_guide_hold_shows_no_progress(rig):
    # "short" goes Home on release at any length, so a bar could only ever be
    # left half full, which would say the release cancels Home (ADR 0033).
    r = rig.router
    holds = []
    r.on_hold = lambda player, screen, label, down: holds.append(down)
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 0.2
    r.tick()
    assert holds == []
    rig.clock.now += 0.8
    r.tick()  # Home goes at the second, still with no bar
    r.update(PAD1, PadState())
    assert holds == []
    assert rig.home == ["tv"]


def test_a_tap_never_shows_progress(rig):
    r = rig.router
    holds = []
    r.on_hold = lambda player, screen, label, down: holds.append(label)
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "long")
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 0.1  # shorter than HOLD_NOTICE
    r.update(PAD1, PadState())
    assert holds == []


def test_the_action_takes_the_progress_away_before_it_happens(rig):
    r = rig.router
    holds = []
    r.on_hold = lambda player, screen, label, down: holds.append((label, down))
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "long")
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 0.2
    r.tick()  # the progress shows
    rig.clock.now += 0.8
    r.tick()  # Home goes now
    assert rig.home == ["tv"]
    assert holds == [("Home", True), ("Home", False)]
    r.update(PAD1, PadState())
    assert holds == [("Home", True), ("Home", False)]  # no second cancel


def test_a_hold_while_joined_says_leave(rig):
    r = rig.router
    holds = []
    r.on_hold = lambda player, screen, label, down: holds.append((player, screen, label, down))
    device = "d0123456789ab"
    r.set_joins({device: "tv"})
    r.real_added(PAD1, screen=device)
    # The pad plays on the TV now, so the TV's front asks for the gesture.
    r.set_front("tv", "couchdogs-app-es-de", "long")
    r.set_front(device, "couchdogs-app-es-de", "long")
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 0.2
    r.tick()
    # The press leaves the joined screen: the progress says so, and it belongs
    # to the device's own screen (its stream shows the other one).
    assert holds == [(1, device, "Leave", True)]
    r.update(PAD1, PadState())
    assert holds[-1] == (1, device, "Leave", False)


def test_a_lone_back_hold_shows_progress_on_a_device(rig):
    # A lone Back is held back like a "long" Guide, so it keeps its bar even
    # though this front asked for "short".
    r = rig.router
    holds = []
    r.on_hold = lambda player, screen, label, down: holds.append((screen, label, down))
    device = "d0123456789ab"
    r.real_added(PAD1, screen=device)
    r.set_front(device, "couchdogs-app-es-de", "short")
    r.update(PAD1, PadState(buttons=BACK))
    rig.clock.now += 0.2
    r.tick()
    assert holds == [(device, "Home", True)]
    r.update(PAD1, PadState())
    assert holds[-1] == (device, "Home", False)


def test_an_unplugged_pad_takes_its_progress_away(rig):
    r = rig.router
    holds = []
    r.on_hold = lambda player, screen, label, down: holds.append(down)
    r.real_added(PAD1)
    r.set_front("tv", "couchdogs-app-es-de", "long")
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 0.2
    r.tick()
    r.real_removed(PAD1)
    assert holds == [True, False]


def test_a_join_ending_mid_hold_cancels_where_the_progress_started(rig):
    # The start went to the guest's stream as "Leave"; the cancel must reach
    # the same drawer, not the device's own screen, or the stream's meter is
    # left to run out on its own.
    r = rig.router
    holds = []
    r.on_hold = lambda player, screen, label, down: holds.append((screen, label, down))
    device = "d0123456789ab"
    r.set_joins({device: "tv"})
    r.real_added(PAD1, screen=device)
    r.set_front("tv", "couchdogs-app-es-de", "long")
    r.set_front(device, "couchdogs-app-es-de", "long")
    r.update(PAD1, PadState(buttons=HOME))
    rig.clock.now += 0.2
    r.tick()
    r.set_joins({})  # the join ends while Guide is still down
    assert holds == [(device, "Leave", True), (device, "Leave", False)]


def test_no_progress_on_a_screen_already_at_its_own_home(rig):
    # Home from the home page changes nothing, so a pill saying "Home" would
    # promise an action that never shows.
    r = rig.router
    holds = []
    r.on_hold = lambda player, screen, label, down: holds.append((screen, label, down))
    device = "d0123456789ab"
    r.real_added(PAD1, screen=device)
    r.set_front(device, f"couchdogs-{device}-shell", "short")
    r.update(PAD1, PadState(buttons=BACK))
    rig.clock.now += 0.2
    r.tick()
    r.key_hold(device, "hold_start")
    assert holds == []
    r.key_hold(device, "hold_cancel")
    r.update(PAD1, PadState())
    assert holds == []


def test_a_joined_screen_at_its_own_home_still_shows_leave(rig):
    r = rig.router
    holds = []
    r.on_hold = lambda player, screen, label, down: holds.append((screen, label, down))
    device = "d0123456789ab"
    r.set_front(device, f"couchdogs-{device}-shell", "short")
    r.set_joins({device: "tv"})
    r.key_hold(device, "hold_start")
    assert holds == [(device, "Leave", True)]


# -- a keyboard's lone Escape (ADR 0033, amended) ---------------------------

def test_a_keyboard_hold_shows_the_pill_a_lone_back_shows(rig):
    # The server holds the key back and says when the hold starts; padd decides
    # what the pill says and where it goes, as for a pad.
    r = rig.router
    holds = []
    r.on_hold = lambda player, screen, label, down: holds.append((player, screen, label, down))
    device = "d0123456789ab"
    r.set_front(device, "couchdogs-app-es-de", "short")

    r.key_hold(device, "hold_start")
    r.key_hold(device, "hold_start")  # a repeat is no second pill
    assert holds == [(None, device, "Home", True)]

    r.key_hold(device, "hold_cancel")
    assert holds == [(None, device, "Home", True), (None, device, "Home", False)]


def test_a_keyboard_hold_completes_home_on_the_device_s_own_screen(rig):
    r = rig.router
    holds = []
    r.on_hold = lambda player, screen, label, down: holds.append((screen, label, down))
    device = "d0123456789ab"
    r.set_front(device, "couchdogs-app-es-de", "short")

    r.key_hold(device, "hold_start")
    r.key_hold(device, "hold_home")
    assert rig.home == [device]
    # Home takes the progress away itself, once.
    assert holds == [(device, "Home", True), (device, "Home", False)]
    r.key_hold(device, "hold_home")
    assert rig.home == [device, device]
    assert len(holds) == 2  # nothing was showing, so no second cancel


def test_a_keyboard_hold_while_joined_says_leave(rig):
    # Its pads leave the joined screen, so its Escape does too: the pill says
    # "Leave" and the stream showing that screen animates it (padd/Notices).
    r = rig.router
    holds = []
    r.on_hold = lambda player, screen, label, down: holds.append((screen, label, down))
    device = "d0123456789ab"
    r.set_front(device, "couchdogs-app-es-de", "short")
    r.set_joins({device: "tv"})

    r.key_hold(device, "hold_start")
    r.key_hold(device, "hold_home")
    assert holds == [(device, "Leave", True), (device, "Leave", False)]
    assert rig.home == [device]


def test_a_keyboard_hold_without_a_screen_goes_nowhere(rig):
    # The runner has not named the screen yet: no Home to go to, and the next
    # press still can.
    r = rig.router
    r.key_hold("d0123456789ab", "hold_home")
    assert rig.home == []


def test_a_keyboard_hold_let_go_early_is_no_home(rig):
    r = rig.router
    device = "d0123456789ab"
    r.set_front(device, "couchdogs-app-es-de", "short")
    r.key_hold(device, "hold_start")
    r.key_hold(device, "hold_cancel")
    assert rig.home == []
