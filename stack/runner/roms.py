"""Match a ROM library's top-level folders to ES-DE system names.

Folder names come from whatever manages the library (RomM, Batocera, by
hand) and Couchdogs never renames user files, so each folder is mounted
under the ES-DE name it matches in `rom-aliases`.
"""
import shlex
from pathlib import Path


def parse_aliases(text: str) -> dict[str, list[str]]:
    aliases: dict[str, list[str]] = {}
    for line in text.splitlines():
        words = shlex.split(line, comments=True)
        if words:
            aliases[words[0]] = words[1:]
    return aliases


def list_folders(root: Path) -> list[str]:
    return sorted(p.name for p in Path(root).iterdir() if p.is_dir() or p.is_symlink())


def match_folders(
    folders: list[str], aliases: dict[str, list[str]]
) -> tuple[dict[str, str], list[str]]:
    by_name = {name.lower(): name for name in aliases}
    by_alias: dict[str, str] = {}
    for name, names in aliases.items():
        for alias in names:
            by_alias.setdefault(alias.lower(), name)

    # Exact ES-DE names first, so they win over alias matches in any order.
    exact = [f for f in folders if f.lower() in by_name]
    rest = [f for f in folders if f.lower() not in by_name]
    mounts: dict[str, str] = {}
    log: list[str] = []
    for folder in exact + rest:
        system = by_name.get(folder.lower()) or by_alias.get(folder.lower())
        if system is None:
            log.append(f"roms: {folder}: unmatched, not mounted (add it to rom-aliases)")
        elif system in mounts:
            log.append(f"roms: {folder}: skipped, {system} already uses {mounts[system]}")
        else:
            mounts[system] = folder
    return mounts, log
