"""Finding and driving stock Moonlight.

The launcher never bundles or configures Moonlight: it builds the argv for
Moonlight's own command line and runs it as a child process. Argument shapes
follow moonlight-qt's CLI parsers (src/app/cli/commandlineparser.cpp):

    moonlight list <host>
    moonlight pair <host> --pin <pin>
    moonlight stream <host> <app>
"""

import os
import posixpath
import secrets
import shutil
import subprocess


def _flatpak_installed(app: str = "com.moonlight_stream.Moonlight") -> bool:
    """Whether the Moonlight Flatpak is installed. `flatpak info` exits 0
    only for an installed app, so that is the check."""
    if shutil.which("flatpak") is None:
        return False
    result = subprocess.run(["flatpak", "info", app], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    return result.returncode == 0


def find_moonlight(
    system: str,
    exists=os.path.exists,
    which=shutil.which,
    flatpak_has=_flatpak_installed,
) -> list[str] | None:
    """The argv prefix that starts Moonlight, or None when it is not
    installed. A returned argv is the caller's saved `moonlight` state; it is
    re-checked with `exists(mo[0])` before use, so an update that moved or
    removed it falls back to the "Install Moonlight first" screen."""
    if system == "windows":
        # The fallback keeps the backslash: os.path.join("C:", ...) would be the
        # drive-relative "C:Program Files".
        program_files = os.environ.get("PROGRAMFILES", "C:\\Program Files")
        candidate = os.path.join(program_files, "Moonlight Game Streaming", "Moonlight.exe")
        return [candidate] if exists(candidate) else None
    if system == "darwin":
        # posixpath: macOS paths, so the tests give the same answer on any OS.
        for base in ("/Applications", posixpath.expanduser("~/Applications")):
            candidate = posixpath.join(base, "Moonlight.app", "Contents", "MacOS", "Moonlight")
            if exists(candidate):
                return [candidate]
        return None
    if system == "linux":
        # The Flatpak first: most distros get Moonlight that way, and it is
        # the one install path a PATH lookup cannot find.
        if flatpak_has():
            return ["flatpak", "run", "com.moonlight_stream.Moonlight"]
        if which("moonlight") is not None:
            return ["moonlight"]
        return None
    return None


def list_cmd(mo: list[str], address: str) -> list[str]:
    return mo + ["list", address]


def pair_cmd(mo: list[str], address: str, pin: str) -> list[str]:
    """`pair` opens Moonlight's own pairing window and exits 0 whether the
    pairing worked or not (moonlight-qt app/gui/CliPair.qml quits with 0 when
    its success or error dialog closes), so its exit status says nothing:
    the caller asks `list` afterwards."""
    return mo + ["pair", address, "--pin", pin]


def stream_cmd(mo: list[str], address: str, app: str = "Couchdogs") -> list[str]:
    return mo + ["stream", address, app]


def list_says_paired(code: int) -> bool:
    """Whether a `list` exit status means the host is paired.

    From moonlight-qt app/cli/listapps.cpp: exit 0 is paired with the app list
    printed; exit 1 is paired but the app list request threw; a host that is
    not paired exits -1 ("has not been paired" on stderr, translated, so only
    the status is used), as does a host that cannot be reached within its
    30 s search. -1 reads as 255 on Linux and macOS and as -1 on Windows.
    The caller only asks hosts that just answered /serverinfo, so -1 means
    "not paired" in practice.
    """
    return code in (0, 1)


def is_paired(mo: list[str], address: str, run=subprocess.run) -> bool:
    """Whether Moonlight is paired with the host at `address`, from `list`
    (see list_says_paired)."""
    result = run(
        list_cmd(mo, address),
        capture_output=True,
        text=True,
        check=False,
    )
    return list_says_paired(result.returncode)


def from_picked(path: str) -> str:
    """The executable inside a hand-picked Moonlight. On macOS the file dialog
    returns the Moonlight.app bundle, a folder that cannot be started."""
    if path.endswith(".app") and os.path.isdir(path):
        return os.path.join(path, "Contents", "MacOS", "Moonlight")
    return path


def new_pin() -> str:
    """A 4-digit pairing PIN from the system CSPRNG: what both the launcher
    and the Couchdogs home expect."""
    return f"{secrets.randbelow(10000):04d}"
