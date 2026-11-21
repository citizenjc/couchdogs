"""Finding and driving stock Moonlight.

The launcher never bundles or configures Moonlight: it builds the argv for
Moonlight's own command line and runs it as a child process. Argument shapes
follow moonlight-qt's CLI parsers (src/app/cli/commandlineparser.cpp):

    moonlight list <host>
    moonlight pair <host> --pin <pin>
    moonlight stream <host> <app>
"""

import os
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
        program_files = os.environ.get("PROGRAMFILES", os.path.join("C:", "Program Files"))
        candidate = os.path.join(program_files, "Moonlight Game Streaming", "Moonlight.exe")
        return [candidate] if exists(candidate) else None
    if system == "darwin":
        for base in ("/Applications", os.path.expanduser("~/Applications")):
            candidate = os.path.join(base, "Moonlight.app", "Contents", "MacOS", "Moonlight")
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
    return mo + ["pair", address, "--pin", pin]


def stream_cmd(mo: list[str], address: str, app: str = "Couchdogs") -> list[str]:
    return mo + ["stream", address, app]


def is_paired(mo: list[str], address: str, run=subprocess.run) -> bool:
    """Whether Moonlight is paired with the host at `address`, from `list`.

    Moonlight reports "not paired" as a failing exit status with "has not been
    paired" on stderr (moonlight-qt src/app/cli/listapps.cpp: it exits -1 in
    the PS_PAIRED else-branch), and a paired host as exit 0. A host that
    cannot be reached fails the same way, so both read as "not paired" here;
    the discovery side is what tells an unreachable host from a missing one.
    """
    result = run(
        list_cmd(mo, address),
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0


def new_pin() -> str:
    """A 4-digit pairing PIN from the system CSPRNG: what both the launcher
    and the Couchdogs home expect."""
    return f"{secrets.randbelow(10000):04d}"
