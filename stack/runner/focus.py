"""Which window is in front on a screen: X11 properties on Gamescope's Xwayland.

Gamescope in embedded mode (-e) shows the windows whose STEAM_GAME matches
the root property GAMESCOPECTRL_BASELAYER_APPID, the way Steam drives it on a
Steam Deck. The shell window gets SHELL_APPID, apps get appids from 1000 up.
Nothing is shown until the baselayer is set, so the runner sets it again
whenever the screen comes back.

Which container owns a window: WM_CLIENT_MACHINE is the X11 client's
hostname, and the runner sets each container's hostname to its container
name (`couchdogs-<screen>-<id>`, the shell is `couchdogs-tv-shell`), so the
machine identifies the container. Some clients do not set WM_CLIENT_MACHINE;
their windows go to the app that is starting, the only one that can be
opening new windows the runner has not tagged yet.

Every command is bounded (TIMEOUT) and runs without WAYLAND_DISPLAY, so the
X11 tools talk to Xwayland on DISPLAY. The xprop forms are the ones proven
on the TV in the M5 focus spike.
"""
import os
import re
import subprocess
from dataclasses import dataclass

SHELL_APPID = 769
TIMEOUT = 5

# A child line of `xwininfo -root -children`: indented, starts with the id.
CHILD_RE = re.compile(r"^\s+(0x[0-9a-fA-F]+)\s")
# `NAME(TYPE) = value` or `NAME:  not found.`
PROP_RE = re.compile(r"^([A-Za-z0-9_]+)\([A-Za-z0-9_]+\) = (.*)$")


@dataclass(frozen=True)
class Window:
    id: str
    machine: str
    appid: int | None


def assign(windows: list[Window], hosts: dict[str, int], starting: int | None) -> dict[str, int]:
    """Appids for untagged windows: by machine, else the starting app, else none.

    Tagged windows are left alone. An untagged window from an unknown machine
    with no app starting stays untagged: guessing could put the wrong app in
    front.
    """
    out = {}
    for w in windows:
        if w.appid is not None:
            continue
        if w.machine in hosts:
            out[w.id] = hosts[w.machine]
        elif starting is not None:
            out[w.id] = starting
    return out


def _props(text: str) -> dict[str, str]:
    props = {}
    for line in text.splitlines():
        m = PROP_RE.match(line.strip())
        if m:
            props[m.group(1)] = m.group(2).strip()
    return props


def _cardinal(value: str | None) -> int | None:
    # Empty (`NAME(CARDINAL) = `) before Gamescope has focused anything.
    first = (value or "").split(",")[0].strip()
    return int(first) if first.isdigit() else None


def _string(value: str | None) -> str:
    value = value or ""
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1]
    return value


class Screen:
    def __init__(self, display: str = ":0", run=subprocess.run):
        self.display = display
        self.run = run

    def _x(self, *argv: str) -> str | None:
        """Output of one X11 tool call, or None if it failed or the screen is down."""
        env = {k: v for k, v in os.environ.items() if k != "WAYLAND_DISPLAY"}
        env["DISPLAY"] = self.display
        try:
            done = self.run(list(argv), capture_output=True, text=True, timeout=TIMEOUT, env=env)
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout if done.returncode == 0 else None

    def _root(self, name: str) -> int | None:
        out = self._x("xprop", "-root", name)
        return None if out is None else _cardinal(_props(out).get(name))

    def ready(self) -> bool:
        """True when the screen's X server answers."""
        return self._x("xwininfo", "-root") is not None

    def windows(self) -> list[Window]:
        """Top-level windows with their machine and appid ("" / None if unset)."""
        out = self._x("xwininfo", "-root", "-children")
        if out is None:
            return []
        result = []
        for line in out.splitlines():
            m = CHILD_RE.match(line)
            if not m:
                continue
            props = self._x("xprop", "-id", m.group(1), "WM_CLIENT_MACHINE", "STEAM_GAME")
            if props is None:  # closed since xwininfo listed it
                continue
            p = _props(props)
            result.append(Window(m.group(1), _string(p.get("WM_CLIENT_MACHINE")),
                                 _cardinal(p.get("STEAM_GAME"))))
        return result

    def tag(self, window_id: str, appid: int) -> bool:
        return self._x("xprop", "-id", window_id, "-f", "STEAM_GAME", "32c",
                       "-set", "STEAM_GAME", str(appid)) is not None

    def baselayer(self) -> int | None:
        return self._root("GAMESCOPECTRL_BASELAYER_APPID")

    def baselayer_unset(self) -> bool:
        """True only when the screen answered and has no baselayer (a fresh
        Gamescope); False when xprop failed, which says nothing."""
        out = self._x("xprop", "-root", "GAMESCOPECTRL_BASELAYER_APPID")
        return out is not None and _cardinal(_props(out).get("GAMESCOPECTRL_BASELAYER_APPID")) is None

    def set_baselayer(self, appid: int) -> bool:
        return self._x("xprop", "-root", "-f", "GAMESCOPECTRL_BASELAYER_APPID", "32co",
                       "-set", "GAMESCOPECTRL_BASELAYER_APPID", str(appid)) is not None

    def focused(self) -> int | None:
        """The appid Gamescope has in front (GAMESCOPE_FOCUSED_APP), None if none."""
        return self._root("GAMESCOPE_FOCUSED_APP")

    def describe(self) -> str:
        """One log line on what Gamescope sees: its focus properties, then every
        top-level window with machine, appid and map state."""
        out = self._x("xprop", "-root", "GAMESCOPE_FOCUSABLE_APPS", "GAMESCOPE_FOCUSABLE_WINDOWS",
                      "GAMESCOPE_FOCUSED_WINDOW", "GAMESCOPECTRL_BASELAYER_APPID")
        parts = [" ".join(f"{k}={v}" for k, v in _props(out).items())] if out else ["root unreadable"]
        for w in self.windows():
            info = self._x("xwininfo", "-id", w.id) or ""
            m = re.search(r"Map State: (\w+)", info)
            parts.append(f"{w.id} {w.machine or '-'} {w.appid} {m.group(1) if m else '?'}")
        return "; ".join(parts)
