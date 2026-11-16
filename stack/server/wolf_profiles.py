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

Output never carries a key, a certificate or a client id.

    DRY=1 (default) python3 wolf_profiles.py <wolf dir> <data dir>
    DRY=0 python3 wolf_profiles.py <wolf dir> <data dir>
"""

import os
import shutil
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


def count(root: Path) -> tuple[int, int]:
    """(files, bytes) under root; a symlink counts as a file, not followed."""
    files = size = 0
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            files += 1
            st = os.lstat(os.path.join(dirpath, name))
            if not os.path.islink(os.path.join(dirpath, name)):
                size += st.st_size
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
        steps.append(Step("pairing", cfg, state, 0, 0, "server/ already has state"))
    elif not (cfg / "config.toml").is_file():
        steps.append(Step("pairing", cfg, state, 0, 0, "no cfg/config.toml in the Wolf folder"))
    else:
        steps.append(Step("pairing", cfg, state, _paired_count(cfg / "config.toml"), 0))

    for profile in _subdirs(wolf_dir / "profile-data"):
        for folder in _subdirs(profile):
            if profile.name == MAPPED_PROFILE and folder.name in PROFILE_MAP:
                target = data_dir / "apps" / PROFILE_MAP[folder.name]
                files, size = count(folder)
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


def _copy_tree(src: Path, dst: Path) -> None:
    created = not dst.exists()
    # copytree(copy2) keeps modes and times; symlinks=True copies links as links
    # (a dangling or absolute link must not be followed out of the profile).
    shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True)
    # Owners are not kept by copytree. Directories last, so their own mode and
    # times are not disturbed by the entries made inside them.
    dirs = []
    for dirpath, dirnames, filenames in os.walk(src):
        rel = Path(dirpath).relative_to(src)
        for name in filenames + [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]:
            _copy_owner_and_mode(Path(dirpath) / name, dst / rel / name)
        dirs.append(rel)
    for rel in reversed(dirs):
        if rel == Path(".") and not created:
            continue  # an existing target folder keeps the owner the runner gave it
        _copy_owner_and_mode(src / rel, dst / rel)


def run(steps: list[Step], dry: bool) -> list[Step]:
    """Do the steps (or only report them when `dry`); returns them with copy counts."""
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
            os.rename(staging, step.target)
            step = replace(step, files=files, bytes=size)
        done.append(step)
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
        done = run(steps, dry)
    except (WolfImportError, RuntimeError, OSError) as error:
        print(f"wolf_profiles: {error}", file=sys.stderr)
        return 1
    for step in done:
        print(describe(step, wolf_dir, data_dir, dry))
    if dry:
        print("DRY=1: nothing copied. Run with DRY=0 to copy.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv, os.environ))
