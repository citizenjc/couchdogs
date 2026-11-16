#!/usr/bin/env python3
"""Bring a Wolf install's pairings and shared app profiles into Couchdogs' DATA_DIR.

`./couchdogs import-wolf <wolf data folder>` runs this inside the server image
(Wolf's folder at /wolf read-only, DATA_DIR at /data). It only copies: nothing in
Wolf's folder is moved or deleted, and a Couchdogs folder that already has files
is skipped and named, never merged.

What it takes from Wolf (dfbcda0 layout):
  - cfg/: server identity and paired clients, through import_wolf.py, into
    DATA_DIR/server (skipped once that folder has state).
  - profile-data/user/<runner name>: Wolf UI's lobby apps keep their state at
    profile-data/<profile id>/<runner name>; only the `user` profile (Wolf UI's
    default) is mapped, to DATA_DIR/apps/<id> through PROFILE_MAP.
Everything else (other profiles, Moonlight direct-launch folders named after a
client uuid) is listed as not copied.

Steam's installed games (WolfSteam's steamapps) are not copied: they can be
hundreds of GB and belong in the library. The script names the folder for
GAMES_DIR, as the host sees it (WOLF_HOST_DIR, set by ./couchdogs).

Crash dumps (core, core.<pid>) at the top of a profile are not copied either:
an app that crashed leaves them in its home, and one can be tens of GB
(sparse, but a copy writes it out). They are named so a person can delete them.

Sockets and named pipes (Steam's steam.pipe, ibus sockets) are not copied:
they cannot be, and mean nothing once the app is stopped.

Output never carries a key, a certificate or a client id. Each step is
printed when it is done, so a failure later still shows what was copied.

    DRY=1 (default) python3 wolf_profiles.py <wolf dir> <data dir>
    DRY=0 python3 wolf_profiles.py <wolf dir> <data dir>
"""

import os
import re
import shutil
import stat
import sys
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from import_wolf import DONE_MARKER, WolfImportError, import_wolf

# Wolf's runner names in its default config -> Couchdogs app ids.
PROFILE_MAP = {"WolfES-DE": "es-de", "WolfSteam": "steam"}
MAPPED_PROFILE = "user"
# Wolf's own folders under its data dir; any other top-level folder with
# subfolders is Moonlight direct-launch state (<client uuid>/<app title>).
WOLF_OWN = ("cfg", "profile-data")
# Inside a profile folder: installed games, left where they are (see above).
NOT_COPIED = {"WolfSteam": Path(".local/share/Steam/steamapps")}
# The kernel's default core_pattern, at the top of a profile (the app's home).
CRASH_DUMP = re.compile(r"core(\.\d+)?")


@dataclass(frozen=True)
class Step:
    kind: Literal["pairing", "copy", "skip-target", "no-app"]
    source: Path
    target: Path | None
    files: int
    bytes: int
    # pairing: why it is skipped (empty when it will import; `files` is then the
    # device count). no-app: why the folder is not copied.
    reason: str = ""


def staging_for(target: Path) -> Path:
    """Where a copy is made before it takes the app folder's name (same
    filesystem, so the last step is one rename). A half copy therefore never
    looks like a finished one to the next run."""
    return target.parent / f".{target.name}.importing"


def is_special(path: str) -> bool:
    """A socket, pipe or device node: never copied."""
    mode = os.lstat(path).st_mode
    return not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode))


def count(root: Path) -> tuple[int, int]:
    """(files, bytes) under root; a symlink counts as a file, not followed.
    Sockets and pipes are not counted (they are not copied)."""
    files = size = 0
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            path = os.path.join(dirpath, name)
            st = os.lstat(path)
            if stat.S_ISREG(st.st_mode):
                files, size = files + 1, size + st.st_size
            elif stat.S_ISLNK(st.st_mode):
                files += 1
    return files, size


def crash_dumps(folder: Path) -> list[Path]:
    """Core files at the top of a profile; a folder or link of that name is kept."""
    return sorted(p for p in folder.iterdir()
                  if CRASH_DUMP.fullmatch(p.name) and p.is_file() and not p.is_symlink())


def count_profile(folder: Path) -> tuple[int, int]:
    """count() without the parts of a profile that are not copied (NOT_COPIED,
    crash dumps)."""
    files, size = count(folder)
    for dump in crash_dumps(folder):
        files, size = files - 1, size - dump.lstat().st_size
    skipped = NOT_COPIED.get(folder.name)
    if skipped is not None and (folder / skipped).is_dir() and not (folder / skipped).is_symlink():
        less_files, less_size = count(folder / skipped)
        files, size = files - less_files, size - less_size
    return files, size


def has_files(root: Path) -> bool:
    return root.is_dir() and any(f for _d, _s, f in os.walk(root))


def _subdirs(path: Path) -> list[Path]:
    if not path.is_dir():
        return []
    return sorted(p for p in path.iterdir() if p.is_dir() and not p.is_symlink())


def _paired_count(config: Path) -> int:
    with config.open("rb") as handle:
        entries = tomllib.load(handle).get("paired_clients", [])
    return sum(1 for e in entries if e.get("client_cert"))


def plan(wolf_dir: Path, data_dir: Path) -> list[Step]:
    wolf_dir, data_dir = Path(wolf_dir), Path(data_dir)
    steps: list[Step] = []

    cfg = wolf_dir / "cfg"
    state = data_dir / "server"
    if (state / DONE_MARKER).exists():
        # files: Wolf's paired devices, so the output can say how to get them.
        paired = _paired_count(cfg / "config.toml") if (cfg / "config.toml").is_file() else 0
        steps.append(Step("pairing", cfg, state, paired, 0, "server/ already has state"))
    elif not (cfg / "config.toml").is_file():
        steps.append(Step("pairing", cfg, state, 0, 0, "no cfg/config.toml in the Wolf folder"))
    else:
        steps.append(Step("pairing", cfg, state, _paired_count(cfg / "config.toml"), 0))

    for profile in _subdirs(wolf_dir / "profile-data"):
        for folder in _subdirs(profile):
            if profile.name == MAPPED_PROFILE and folder.name in PROFILE_MAP:
                target = data_dir / "apps" / PROFILE_MAP[folder.name]
                files, size = count_profile(folder)
                if staging_for(target).exists():
                    # Never deleted by us: a person looks at it first.
                    steps.append(Step("skip-target", folder, target, files, size, "left by an earlier failed run"))
                else:
                    kind = "skip-target" if has_files(target) else "copy"
                    steps.append(Step(kind, folder, target, files, size))
            elif profile.name == MAPPED_PROFILE:
                steps.append(Step("no-app", folder, None, 0, 0, "no Couchdogs app"))
            else:
                steps.append(Step("no-app", folder, None, 0, 0, f"only profile {MAPPED_PROFILE} is mapped"))

    for top in _subdirs(wolf_dir):
        if top.name not in WOLF_OWN and _subdirs(top):
            steps.append(Step("no-app", top, None, 0, 0, "per-device app state"))
    return steps


def _copy_owner_and_mode(src: Path, dst: Path) -> None:
    st = os.lstat(src)
    try:
        os.lchown(dst, st.st_uid, st.st_gid)
    except PermissionError:
        pass  # not root: the copy keeps the caller's owner
    if not src.is_symlink():
        shutil.copystat(src, dst)  # after chown, which clears setuid bits


def _ignore_for(src: Path):
    """copytree's ignore: leaves out the profile's NOT_COPIED folder, its
    crash dumps, and sockets and pipes anywhere."""
    skipped = NOT_COPIED.get(src.name)
    dumps = {p.name for p in crash_dumps(src)}

    def ignore(dirpath: str, names: list[str]) -> list[str]:
        left_out = [n for n in names if is_special(os.path.join(dirpath, n))]
        if Path(dirpath) == src:
            left_out += [n for n in names if n in dumps]
        if skipped is not None and Path(dirpath) == src / skipped.parent and skipped.name in names:
            left_out.append(skipped.name)
        return left_out
    return ignore


def _copy_tree(src: Path, dst: Path) -> None:
    created = not dst.exists()
    ignore = _ignore_for(src)
    # copytree(copy2) keeps modes and times; symlinks=True copies links as links
    # (a dangling or absolute link must not be followed out of the profile).
    shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True, ignore=ignore)
    # Owners are not kept by copytree. Directories last, so their own mode and
    # times are not disturbed by the entries made inside them.
    dirs = []
    for dirpath, dirnames, filenames in os.walk(src):
        left_out = set(ignore(dirpath, dirnames + filenames))
        dirnames[:] = [d for d in dirnames if d not in left_out]
        filenames = [f for f in filenames if f not in left_out]
        rel = Path(dirpath).relative_to(src)
        for name in filenames + [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]:
            _copy_owner_and_mode(Path(dirpath) / name, dst / rel / name)
        dirs.append(rel)
    for rel in reversed(dirs):
        if rel == Path(".") and not created:
            continue  # an existing target folder keeps the owner the runner gave it
        _copy_owner_and_mode(src / rel, dst / rel)


def _remove_empty_tree(target: Path) -> None:
    """Remove a folder that holds only empty folders (planned as empty).

    rmdir never deletes a file: if one appeared since the plan, this stops
    with OSError and the file stays. Without it, the rename below fails with
    ENOTEMPTY on a folder an app's first start left with empty subfolders.
    """
    for dirpath, _dirs, _files in os.walk(target, topdown=False):
        os.rmdir(dirpath)


def run(steps: list[Step], dry: bool, on_done=None) -> list[Step]:
    """Do the steps (or only report them when `dry`); returns them with copy
    counts. `on_done(step)` is called as each one finishes."""
    done = []
    for step in steps:
        if step.kind == "pairing":
            if not dry and not step.reason:
                # The server folder is private (the key): make it 0700 here,
                # import_wolf would create it with the umask's mode.
                step.target.mkdir(mode=0o700, parents=True, exist_ok=True)
                step.target.chmod(0o700)
                import_wolf(step.source, step.target)
        elif step.kind == "copy" and not dry:
            staging = staging_for(step.target)
            _copy_tree(step.source, staging)
            files, size = count(staging)
            if (files, size) != (step.files, step.bytes):
                raise RuntimeError(
                    f"{staging}: copy has {files} files, {size} bytes, "
                    f"source has {step.files} files, {step.bytes} bytes"
                )
            # An empty target folder (made by the runner) is replaced by rename.
            if step.target.is_dir() and not step.target.is_symlink():
                _remove_empty_tree(step.target)
            os.rename(staging, step.target)
            step = replace(step, files=files, bytes=size)
        done.append(step)
        if on_done is not None:
            on_done(step)
    return done


def human(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1000 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1000
    raise AssertionError


def describe(step: Step, wolf_dir: Path, data_dir: Path, dry: bool) -> str:
    def rel(path: Path, base: Path) -> str:
        return str(path.relative_to(base))

    if step.kind == "pairing":
        if step.reason and step.files:
            # Never done for them: server/ holds this install's own pairings.
            return (f"pairing: skipped, {step.reason}\n"
                    f"  Wolf has {step.files} paired devices. To import them: docker compose stop server, "
                    "move server/ in DATA_DIR aside by hand, run ./couchdogs import-wolf again")
        if step.reason:
            return f"pairing: skipped, {step.reason}"
        verb = "would import" if dry else "imported"
        return f"pairing: {verb} cert, key, {step.files} devices"
    if step.kind == "no-app":
        if step.reason == "per-device app state":
            return f"{step.reason}, not copied: {step.source.name}"
        # A folder under a profile is named by its runner name; the profile is
        # in the reason when it is not the mapped one.
        return f"not copied, {step.reason}: {step.source.name}"
    src, dst = rel(step.source, wolf_dir), rel(step.target, data_dir)
    if step.kind == "skip-target" and step.reason:
        return f"skip  {rel(staging_for(step.target), data_dir)} {step.reason}, remove it by hand and run again"
    if step.kind == "skip-target":
        return f"skip  {dst} has files, not merged"
    return f"copy  {src} -> {dst}  {step.files} files, {human(step.bytes)}"


def main(argv: list[str], env: dict[str, str]) -> int:
    if len(argv) != 3:
        print("usage: wolf_profiles.py <wolf dir> <data dir>", file=sys.stderr)
        return 2
    wolf_dir, data_dir = Path(argv[1]), Path(argv[2])
    dry = env.get("DRY", "1") != "0"
    if not wolf_dir.is_dir():
        print(f"wolf_profiles: {wolf_dir} is not a folder", file=sys.stderr)
        return 1
    steps = plan(wolf_dir, data_dir)
    try:
        done = run(steps, dry, on_done=lambda step: print(describe(step, wolf_dir, data_dir, dry), flush=True))
    except (WolfImportError, RuntimeError, OSError) as error:
        print(f"wolf_profiles: {error}", file=sys.stderr)
        return 1
    host_dir = env.get("WOLF_HOST_DIR") or str(wolf_dir)
    for step in done:
        dumps = crash_dumps(step.source) if step.kind == "copy" else []
        if dumps:
            where = f"{host_dir.rstrip('/')}/{step.source.relative_to(wolf_dir)}"
            size = sum(d.lstat().st_size for d in dumps)
            print(f"crash dumps not copied: {len(dumps)} core files ({human(size)}) in {where}")
        skipped = NOT_COPIED.get(step.source.name)
        if step.kind in ("copy", "skip-target") and skipped and (step.source / skipped).is_dir():
            games = f"{host_dir.rstrip('/')}/{step.source.relative_to(wolf_dir)}/{skipped}"
            print(f"steam games not copied: set GAMES_DIR={games} in .env, "
                  "or move them into LIBRARY_DIR/games")
    if dry:
        print("DRY=1: nothing copied. Run with DRY=0 to copy.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv, os.environ))
