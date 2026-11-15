"""Write Couchdogs' ES-DE entry into Wolf's config.toml.

Runs as a one-shot service before Wolf starts. Wolf only serves remote
Moonlight devices now (the TV runs on Gamescope, ADR 0009) until our own
server replaces it (ADR 0012). Wolf's config has no includes or env
substitution, and app mounts need absolute host paths (Wolf starts app
containers through the Docker socket), so values from .env are written in.
One app is written: 'EmulationStation' in the profile with id 'user'. Wolf UI
in the Moonlight profile only gets a memory cap, and the Couchdogs shell entry
older versions wrote there is removed. tomlkit keeps the rest of the file as
Wolf wrote it.
"""
import copy
import json
import os
import re
import shutil
import sys
from datetime import date
from pathlib import Path
from typing import Mapping

import tomlkit
from tomlkit.items import Table

from roms import list_folders, match_folders, parse_aliases

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "apps/es-de.toml"
CONFIG_VERSION = 7  # the Wolf config format this was written against
PROFILE_ID = "user"
MOONLIGHT_PROFILE_ID = "moonlight-profile-id"  # what Moonlight clients see first
# The shell as a Wolf app, written by versions before 2026-11-14 (ADR 0007).
OLD_SHELL = ("Couchdogs", "CouchdogsShell")  # title, runner name


class ConfigError(Exception):
    pass


def parse_size(value: str) -> int:
    m = re.fullmatch(r"(\d+)([kmg]?)b?", value.strip().lower())
    if not m:
        raise ConfigError(f"APP_MEM_LIMIT: cannot read size {value!r} (use e.g. 6g)")
    return int(m.group(1)) * 1024 ** "_kmg".index(m.group(2) or "_")


def lit(value: str):
    # Single-quoted like the rest of Wolf's file, unless the value needs escaping.
    return tomlkit.string(value, literal="'" not in value)


def str_array(values: list[str], multiline: bool = False):
    arr = tomlkit.array()
    for v in values:
        arr.append(lit(v))
    return arr.multiline(multiline)


def build_entry(env: Mapping[str, str], rom_mounts: dict[str, str]) -> Table:
    """The ES-DE app for profile 'user'."""
    stack = env["COUCHDOGS_DIR"].rstrip("/")
    roms = env["ROMS_DIR"].rstrip("/")
    mounts = [f"{env['BIOS_DIR'].rstrip('/')}:/bios:ro"]
    mounts += [f"{roms}/{folder}:/ROMs/{name}:ro" for name, folder in sorted(rom_mounts.items())]
    mounts += [
        f"{stack}/overlays/cont-init/50-couchdogs.sh:/etc/cont-init.d/50-couchdogs.sh:ro",
        f"{stack}/overlays:/couchdogs/overlay:ro",
        # Our launch script: upstream's quotes the command, which Gamescope cannot run (ADR 0005).
        f"{stack}/overlays/es-de/startup-app.sh:/opt/gow/startup-app.sh:ro",
    ]
    if env.get("ESDE_APPIMAGE"):
        mounts.append(f"{env['ESDE_APPIMAGE']}:/Applications/esde.AppImage:ro")
    return _render(TEMPLATE, parse_size(env.get("APP_MEM_LIMIT") or "6g"), mounts)


def _render(template: Path, mem: int, mounts: list[str]) -> Table:
    tpl = tomlkit.parse(template.read_text()).unwrap()
    create = json.loads(tpl["runner"]["base_create_json"])
    # Equal Memory and MemorySwap: the app gets no swap on top of its cap.
    create["HostConfig"]["Memory"] = mem
    create["HostConfig"]["MemorySwap"] = mem

    runner = tomlkit.table()
    for key, value in tpl["runner"].items():
        if key == "base_create_json":
            runner.add(key, tomlkit.string(json.dumps(create, indent=2) + "\n", literal=True, multiline=True))
        elif key == "mounts":
            runner.add(key, str_array(mounts, multiline=True))
        elif isinstance(value, list):
            runner.add(key, str_array(value))
        else:
            runner.add(key, lit(value) if isinstance(value, str) else value)
    runner.add(tomlkit.nl())

    entry = tomlkit.table()
    for key, value in tpl.items():
        if key != "runner":
            entry.add(key, lit(value) if isinstance(value, str) else value)
    entry.add(tomlkit.nl())
    entry.add("runner", runner)
    # Match the indentation Wolf uses for profile apps.
    entry.indent(4)
    runner.indent(8)
    return entry


def apply_entry(config_text: str, entry: Table, profile_id: str = PROFILE_ID) -> str:
    doc = tomlkit.parse(config_text)
    version = doc.get("config_version")
    if version != CONFIG_VERSION:
        raise ConfigError(
            f"config_version is {version}, Couchdogs knows {CONFIG_VERSION}; not touching the file"
        )
    profiles = [p for p in doc.get("profiles", []) if p.get("id") == profile_id]
    if len(profiles) != 1:
        raise ConfigError(f"expected one profile with id '{profile_id}', found {len(profiles)}")
    profile = profiles[0]
    if "apps" not in profile:
        profile.append("apps", tomlkit.aot())
    apps = profile["apps"]
    title = entry["title"]
    found = [i for i, app in enumerate(apps) if app.get("title") == title]
    if len(found) > 1:
        raise ConfigError(f"'{title}' appears {len(found)} times in profile '{profile_id}'; fix by hand")
    new = copy.deepcopy(entry)
    if found:
        apps[found[0]] = new
    else:
        apps.append(new)
    return tomlkit.dumps(doc)


def cap_memory(config_text: str, profile_id: str, title: str, mem: int) -> str:
    """Add a memory cap to an app Couchdogs does not own (Wolf UI).

    Only Memory and MemorySwap change; the rest of the entry stays as Wolf
    wrote it. An app that is missing or has no base_create_json is left alone.
    """
    doc = tomlkit.parse(config_text)
    apps = [a for p in doc.get("profiles", []) if p.get("id") == profile_id
            for a in p.get("apps", []) if a.get("title") == title]
    runner = apps[0].get("runner", {}) if len(apps) == 1 else {}
    if "base_create_json" not in runner:
        return config_text
    create = json.loads(runner["base_create_json"])
    host = create.setdefault("HostConfig", {})
    if host.get("Memory") == mem and host.get("MemorySwap") == mem:
        return config_text
    host["Memory"] = mem
    host["MemorySwap"] = mem
    runner["base_create_json"] = tomlkit.string(json.dumps(create, indent=2) + "\n", literal=True, multiline=True)
    return tomlkit.dumps(doc)


def remove_app(config_text: str, profile_id: str, title: str, runner_name: str) -> str:
    """Remove an app Couchdogs wrote earlier and no longer wants in Wolf.

    Only an entry with both this title and this runner name goes, so an app
    the owner added under the same title stays.
    """
    doc = tomlkit.parse(config_text)
    changed = False
    for profile in doc.get("profiles", []):
        if profile.get("id") != profile_id or "apps" not in profile:
            continue
        apps = profile["apps"]
        for i in reversed(range(len(apps))):
            if apps[i].get("title") == title and apps[i].get("runner", {}).get("name") == runner_name:
                del apps[i]
                changed = True
    return tomlkit.dumps(doc) if changed else config_text


def main(argv: list[str]) -> int:
    env = os.environ
    cfg = Path(env.get("CONFIG", "/etc/wolf/cfg/config.toml"))
    missing = [k for k in ("ROMS_DIR", "BIOS_DIR", "COUCHDOGS_DIR") if not env.get(k)]
    if missing:
        print(f"wolf-config: error: missing in .env: {' '.join(missing)}", file=sys.stderr)
        return 1
    if not cfg.exists():
        print("wolf-config: config.toml not found; Wolf will create it, run up again: docker compose stop wolf && docker compose up -d")
        return 0

    aliases = parse_aliases(Path(env.get("ALIASES", "/couchdogs/rom-aliases")).read_text())
    rom_mounts, log = match_folders(list_folders(Path(env.get("ROMS_LIST_DIR", "/roms"))), aliases)
    for line in log:
        print(f"wolf-config: {line}")
    print(f"wolf-config: {len(rom_mounts)} ROM folders mounted")

    text = cfg.read_text()
    try:
        new = apply_entry(text, build_entry(env, rom_mounts))
        # The shell runs on the TV's Gamescope now; a remote device must not start
        # the old Wolf app, whose mounts name files that are gone.
        new = remove_app(new, MOONLIGHT_PROFILE_ID, *OLD_SHELL)
        # Wolf starts Wolf UI without a cap; every container on the shared host needs one.
        new = cap_memory(new, MOONLIGHT_PROFILE_ID, "Wolf UI", parse_size(env.get("WOLF_UI_MEM_LIMIT") or "1g"))
    except ConfigError as e:
        print(f"wolf-config: error: {e}", file=sys.stderr)
        return 1
    if new == text:
        print("wolf-config: config.toml unchanged")
        return 0

    backup = cfg.with_name(f"{cfg.name}.before-couchdogs-{date.today():%Y%m%d}")
    if not backup.exists():  # keep the first backup of the day: it is the pre-Couchdogs state
        shutil.copy2(cfg, backup)
    tmp = cfg.with_name(cfg.name + ".couchdogs-tmp")
    tmp.write_text(new)
    shutil.copymode(cfg, tmp)
    os.replace(tmp, cfg)
    print(f"wolf-config: updated EmulationStation (backup {backup.name})")
    # Wolf reads config.toml only at start, and compose does not restart a
    # running Wolf when this one-shot runs again.
    print("wolf-config: if Wolf was already running, load it with: docker compose stop wolf && docker compose up -d")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
