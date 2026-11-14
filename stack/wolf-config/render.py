"""Write Couchdogs' app entries into Wolf's config.toml.

Runs as a one-shot service before Wolf starts. Wolf's config has no includes
or env substitution, and app mounts need absolute host paths (Wolf starts app
containers through the Docker socket), so values from .env are written in.
Two apps are written: 'EmulationStation' in the profile with id 'user'
and the Couchdogs shell ('Couchdogs') in Wolf's Moonlight profile, next to
Wolf UI. Wolf UI itself only gets a memory cap. tomlkit keeps the rest of the
file as Wolf wrote it.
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
SHELL_TEMPLATE = HERE / "apps/shell.toml"
CONFIG_VERSION = 7  # the Wolf config format this was written against
PROFILE_ID = "user"
MOONLIGHT_PROFILE_ID = "moonlight-profile-id"  # what Moonlight clients see first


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


SHELL_IMAGES = {
    # Our Servo embedder (ADR 0010), built by compose's shell-image service on the Firefox base.
    "servo": "couchdogs-shell:local",
    "firefox": None,  # the pinned image in apps/shell.toml
}


def build_shell_entry(env: Mapping[str, str]) -> Table:
    """The Couchdogs shell app for the Moonlight profile (ADR 0010)."""
    engine = env.get("SHELL_ENGINE") or "servo"
    if engine not in SHELL_IMAGES:
        raise ConfigError(f"SHELL_ENGINE: {engine!r} is not one of {', '.join(SHELL_IMAGES)}")
    stack = env["COUCHDOGS_DIR"].rstrip("/")
    mounts = [
        # Wolf replaces any mount ending in wolf.sock with its API socket.
        "/var/run/wolf/wolf.sock:/var/run/wolf/wolf.sock",
        f"{stack}/shell:/couchdogs/shell:ro",
        f"{stack}/overlays/shell/startup-app.sh:/opt/gow/startup-app.sh:ro",
        # Wolf's socket is root-only, so the backend starts from cont-init (as root).
        f"{stack}/overlays/shell/cont-init.sh:/etc/cont-init.d/60-couchdogs-shell.sh:ro",
    ]
    if engine == "firefox":
        mounts.insert(3, f"{stack}/overlays/shell/policies.json:/etc/firefox/policies/policies.json:ro")
    return _render(SHELL_TEMPLATE, parse_size(env.get("SHELL_MEM_LIMIT") or "2g"), mounts,
                   image=SHELL_IMAGES[engine], extra_env=[f"COUCHDOGS_SHELL_ENGINE={engine}"])


def _render(template: Path, mem: int, mounts: list[str],
            image: str | None = None, extra_env: list[str] | None = None) -> Table:
    tpl = tomlkit.parse(template.read_text()).unwrap()
    if image:
        tpl["runner"]["image"] = image
    if extra_env:
        tpl["runner"]["env"] = tpl["runner"]["env"] + extra_env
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
        new = apply_entry(new, build_shell_entry(env), MOONLIGHT_PROFILE_ID)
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
    print(f"wolf-config: updated EmulationStation and the Couchdogs shell (backup {backup.name})")
    # Wolf reads config.toml only at start, and compose does not restart a
    # running Wolf when this one-shot runs again.
    print("wolf-config: if Wolf was already running, load it with: docker compose stop wolf && docker compose up -d")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
