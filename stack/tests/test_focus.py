import subprocess

import focus

# Recorded from the focus spike on the TV (xwininfo, xprop on Gamescope's Xwayland).
XWININFO = """
xwininfo: Window id: 0x3a3 (the root window) (has no name)

  Root window id: 0x3a3 (the root window) (has no name)
  Parent window id: 0x0 (none)
     2 children:
     0x400001 "Couchdogs": ("couchdogs-kiosk" "couchdogs-kiosk")  1920x1080+0+0  +0+0
     0x600002 (has no name): ()  1x1+-1+-1  +-1+-1
"""
PROPS = {
    "0x400001": 'WM_CLIENT_MACHINE(STRING) = "couchdogs-tv-shell"\nSTEAM_GAME(CARDINAL) = 769\n',
    "0x600002": "WM_CLIENT_MACHINE:  not found.\nSTEAM_GAME:  not found.\n",
}


class FakeRun:
    """Answers like xwininfo/xprop and records every call."""

    def __init__(self, root=None, fail=()):
        self.calls = []
        self.root = root or {}  # root property name -> xprop output line
        self.fail = set(fail)  # window ids whose xprop exits non-zero

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        out, code = "", 0
        if argv[0] == "xwininfo":
            out = XWININFO
        elif argv[:2] == ["xprop", "-id"] and "-set" not in argv:
            if argv[2] in self.fail or argv[2] not in PROPS:
                out, code = "", 1
            else:
                out = PROPS[argv[2]]
        elif argv[:2] == ["xprop", "-root"] and "-set" in argv:
            self.root[argv[-2]] = f"{argv[-2]}(CARDINAL) = {argv[-1]}"
        elif argv[:2] == ["xprop", "-root"]:
            out = "\n".join(self.root.get(n, f"{n}:  not found.") for n in argv[2:]) + "\n"
        return subprocess.CompletedProcess(argv, code, out, "")


def test_assign_by_machine():
    w = [focus.Window("0x1", "couchdogs-tv-shell", None), focus.Window("0x2", "couchdogs-tv-es-de", None)]
    assert focus.assign(w, {"couchdogs-tv-shell": 769, "couchdogs-tv-es-de": 1000}, None) == {"0x1": 769, "0x2": 1000}


def test_assign_unknown_machine_goes_to_the_starting_app():
    assert focus.assign([focus.Window("0x3", "", None)], {}, 1001) == {"0x3": 1001}


def test_assign_leaves_tagged_and_ambiguous_alone():
    w = [focus.Window("0x4", "", 1000), focus.Window("0x5", "", None)]
    assert focus.assign(w, {}, None) == {}


def test_assign_known_machine_wins_over_starting_app():
    w = [focus.Window("0x6", "couchdogs-tv-shell", None)]
    assert focus.assign(w, {"couchdogs-tv-shell": 769}, 1001) == {"0x6": 769}


def test_screen_parses_xprop():
    run = FakeRun()
    assert focus.Screen(run=run).windows() == [
        focus.Window("0x400001", "couchdogs-tv-shell", 769),
        focus.Window("0x600002", "", None),
    ]
    assert run.calls[1][0] == ["xprop", "-id", "0x400001", "WM_CLIENT_MACHINE", "STEAM_GAME"]


def test_screen_skips_windows_that_vanish():
    # A window can close between xwininfo and xprop; that is not an error.
    assert focus.Screen(run=FakeRun(fail={"0x600002"})).windows() == [
        focus.Window("0x400001", "couchdogs-tv-shell", 769)]


def test_commands_are_bounded_and_skip_wayland(monkeypatch):
    monkeypatch.setenv("WAYLAND_DISPLAY", "gamescope-0")
    run = FakeRun()
    screen = focus.Screen(display=":1", run=run)
    screen.windows()
    screen.tag("0x400001", 1000)
    screen.set_baselayer(769)
    for _, kw in run.calls:
        assert kw["timeout"] == 5
        assert kw["env"]["DISPLAY"] == ":1"
        assert "WAYLAND_DISPLAY" not in kw["env"]


def test_tag_uses_the_spike_form():
    run = FakeRun()
    assert focus.Screen(run=run).tag("0x400001", 1000) is True
    assert run.calls[-1][0] == ["xprop", "-id", "0x400001", "-f", "STEAM_GAME", "32c",
                                "-set", "STEAM_GAME", "1000"]


def test_reapplies_baselayer():
    # A fresh screen (container restarted) has no baselayer and shows nothing
    # until the runner sets it again.
    run = FakeRun()
    screen = focus.Screen(run=run)
    assert screen.baselayer() is None
    assert screen.baselayer_unset() is True
    assert screen.set_baselayer(focus.SHELL_APPID) is True
    assert run.calls[-1][0] == ["xprop", "-root", "-f", "GAMESCOPECTRL_BASELAYER_APPID", "32co",
                                "-set", "GAMESCOPECTRL_BASELAYER_APPID", "769"]
    assert screen.baselayer() == 769
    assert screen.baselayer_unset() is False


def test_focused_app():
    # Before anything is focused Gamescope prints the property with no value.
    run = FakeRun(root={"GAMESCOPE_FOCUSED_APP": "GAMESCOPE_FOCUSED_APP(CARDINAL) = "})
    assert focus.Screen(run=run).focused() is None
    run.root["GAMESCOPE_FOCUSED_APP"] = "GAMESCOPE_FOCUSED_APP(CARDINAL) = 1000"
    assert focus.Screen(run=run).focused() == 1000


def test_screen_down_is_not_fatal():
    def down(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 5)

    screen = focus.Screen(run=down)
    assert screen.ready() is False
    assert screen.windows() == []
    assert screen.baselayer() is None
    assert screen.baselayer_unset() is False  # no answer is not "unset"
    assert screen.focused() is None
    assert screen.tag("0x1", 1000) is False
    assert screen.set_baselayer(769) is False


def test_ready_when_x_answers():
    assert focus.Screen(run=FakeRun()).ready() is True
    no_x = lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "unable to open display")  # noqa: E731
    assert focus.Screen(run=no_x).ready() is False
