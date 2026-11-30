"""App recipes: what the runner needs to start one app on a screen.

A recipe is one app entry of the store's signed index; the runner reads it
from the verified cache and nowhere else (ADR 0030). It never holds a host
path: mounts name a household folder (`roms`, `bios`, `media`, ...) whose
path comes from `.env` as `<NAME>_DIR`, or else `LIBRARY_DIR/<name>`, so one
recipe works for every household's storage layout ("set once and use
everywhere"). An app's own home is not in a recipe: it is
`DATA_DIR/apps/<id>` (spec.app_home).

A broken recipe is skipped with an error line, never fatal: the shell still
lists the other apps and shows why one is missing.
"""
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

import yaml

from sizes import ConfigError, parse_size

FOLDER_RE = re.compile(r"^[a-z][a-z0-9_]*$")
# App ids the runner uses itself (viewer.py's VIEWER_APP).
RESERVED_IDS = {"watch"}
ID_RE = re.compile(r"^[a-z][a-z0-9-]*$")
# Our own builds (stack/images/<name>/); anything from a registry must be
# pinned by digest so an upstream push cannot change what runs on the TV.
LOCAL_IMAGE_RE = re.compile(r"^couchdogs-[a-z0-9][a-z0-9-]*:local$")
DEVICES = ("gpu", "sound")  # render node, /dev/snd
COPIES = ("one", "many")
HOME_GESTURES = ("short", "long")
# "one": padd gives the app one pad that every pad on its screen drives.
# Chromium-based apps need it (ADR 0026): they read only the uinput pad
# plugged last, so a second player's pad would be dead there.
PADS = ("all", "one")
# Store rows: what the app is for, and a rough disk size for the free-space check.
STORE_KINDS = ("watch", "play")
# A one-finger swipe scrolls the page (watch apps) or drags (games).
TOUCH_MODES = ("scroll", "drag")
KEYS = {"id", "title", "icon", "image", "command", "env", "mem_limit", "devices",
        "mounts", "copies", "home_gesture", "pads", "security", "store", "touch"}
MOUNT_KEYS = {"folder", "target", "read_only", "systems", "optional"}
STORE_KEYS = {"about", "kind", "size", "build", "redistribute"}
SECURITY_KEYS = {"cap_add", "security_opt", "why"}
# Docker capability names without the CAP_ prefix; ALL is as good as privileged.
CAP_RE = re.compile(r"^(?!CAP_)(?!ALL$)[A-Z][A-Z_]*$")
# Only switching Docker's default profiles off: a custom seccomp or AppArmor
# profile or an SELinux label would name something on the host.
# systempaths=unconfined unmasks /proc and /sys paths, so a sandbox's own
# /proc mount is allowed (unprivileged bwrap needs it).
SECURITY_OPTS = ("seccomp=unconfined", "apparmor=unconfined", "systempaths=unconfined",
                 "label=disable", "no-new-privileges")


class RecipeError(Exception):
    pass


@dataclass(frozen=True)
class Mount:
    folder: str
    target: str
    read_only: bool = True
    systems: bool = False  # map each subfolder to its ES-DE system name (rom-aliases)
    optional: bool = False  # skipped when neither <FOLDER>_DIR nor LIBRARY_DIR is set


@dataclass(frozen=True)
class Store:
    about: str  # one line, shown on the store card
    kind: str  # a STORE_KINDS row
    size: int  # approximate disk use after install: the free-space check, and the card until installed
    build: str | None = None  # folder under stack/images/, for our own images
    # False: the app's licence may not allow publishing its image, so the
    # store builds it on the host instead of pulling it (ADR 0030).
    redistribute: bool = True


@dataclass(frozen=True)
class Recipe:
    id: str
    title: str
    icon: str
    image: str
    command: list[str]
    env: dict[str, str]
    mem_limit: int
    devices: list[str]
    mounts: list[Mount]
    copies: str
    home_gesture: str
    # Extra privileges the app needs (Docker CapAdd / SecurityOpt), e.g. a
    # Flatpak sandbox. Empty for most apps.
    cap_add: list[str] = field(default_factory=list)
    security_opt: list[str] = field(default_factory=list)
    # Why the app needs them, in plain words: the store's details card shows
    # it, and the store repo refuses a loosened sandbox without one.
    security_why: str = ""
    store: Store | None = None
    pads: str = "all"
    touch: str = "drag"


def _str(data: dict, key: str, default: str | None = None) -> str:
    value = data.get(key, default)
    if not isinstance(value, str) or (default is None and not value):
        raise RecipeError(f"{key}: expected text, got {value!r}")
    return value


def _bool(data: dict, key: str, default: bool) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise RecipeError(f"{key}: expected true or false, got {value!r}")
    return value


def _choice(data: dict, key: str, choices: tuple[str, ...]) -> str:
    value = data.get(key, choices[0])
    if value not in choices:
        raise RecipeError(f"{key}: expected one of {', '.join(choices)}, got {value!r}")
    return value


def _image(data: dict) -> str:
    image = _str(data, "image")
    if "@sha256:" not in image and not LOCAL_IMAGE_RE.match(image):
        raise RecipeError(
            f"image: {image!r} must be pinned by digest (name@sha256:...) "
            "or be one of ours (couchdogs-<name>:local)"
        )
    return image


def _size(data: dict, key: str) -> int:
    value = data.get(key)
    try:
        size = parse_size(str(value)) if value is not None else None
    except ConfigError:
        size = None
    if not size:
        raise RecipeError(f"{key}: cannot read size {value!r} (use e.g. 2g)")
    return size


def _build(store: dict, image: str) -> str | None:
    """The build folder, which must be the name in couchdogs-<name>:local.

    A digest-pinned image from a registry is pulled, so it has no folder here;
    a name that does not match the image would build one app and run another.
    """
    build = store.get("build")
    if build is None:
        return None
    match = LOCAL_IMAGE_RE.match(image)
    name = match.group(0)[len("couchdogs-"):-len(":local")] if match else None
    if build != name:
        raise RecipeError(
            f"build: {build!r} must be the folder of the image, couchdogs-<build>:local "
            f"(the image is {image!r})"
        )
    return build


def _store(data: dict, image: str) -> Store | None:
    store = data.get("store")
    if store is None:
        return None
    if not isinstance(store, dict):
        raise RecipeError(f"store: expected {{about, kind, size, build}}, got {store!r}")
    unknown = set(store) - STORE_KEYS
    if unknown:
        raise RecipeError(f"store: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
    try:
        return Store(
            about=_str(store, "about"),
            kind=_choice(store, "kind", STORE_KINDS),
            size=_size(store, "size"),
            build=_build(store, image),
            redistribute=_bool(store, "redistribute", True),
        )
    # One prefix for every store error: the failing line names its field.
    except RecipeError as e:
        raise RecipeError(f"store: {e}") from None


def _mount(item) -> Mount:
    if not isinstance(item, dict):
        raise RecipeError(f"mounts: expected {{folder, target}}, got {item!r}")
    unknown = set(item) - MOUNT_KEYS
    if unknown:
        raise RecipeError(f"mounts: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
    folder = item.get("folder")
    if not isinstance(folder, str) or not FOLDER_RE.match(folder):
        raise RecipeError(
            f"mounts: {folder!r} is not a folder name like 'roms' "
            "(recipes never hold host paths; the path comes from .env)"
        )
    target = item.get("target")
    if not isinstance(target, str) or not target.startswith("/"):
        raise RecipeError(f"mounts: target for {folder!r} must be an absolute path, got {target!r}")
    return Mount(
        folder=folder,
        target=target,
        read_only=_bool(item, "read_only", True),
        systems=_bool(item, "systems", False),
        optional=_bool(item, "optional", False),
    )


def _security(data: dict) -> tuple[list[str], list[str], str]:
    security = data.get("security", {})
    if not isinstance(security, dict):
        raise RecipeError(f"security: expected {{cap_add, security_opt, why}}, got {security!r}")
    unknown = set(security) - SECURITY_KEYS
    if unknown:
        raise RecipeError(f"security: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
    caps = security.get("cap_add", [])
    if not isinstance(caps, list) or not all(isinstance(c, str) and CAP_RE.match(c) for c in caps):
        raise RecipeError(f"security: cap_add: expected capability names like SYS_ADMIN (not ALL), got {caps!r}")
    opts = security.get("security_opt", [])
    if not isinstance(opts, list) or any(o not in SECURITY_OPTS for o in opts):
        raise RecipeError(f"security: security_opt: expected names from {', '.join(SECURITY_OPTS)}, got {opts!r}")
    why = security.get("why", "")
    if not isinstance(why, str):
        raise RecipeError(f"security: why: expected text, got {why!r}")
    return list(caps), list(opts), why.strip()


# Options that only tighten the sandbox need no reason.
TIGHTENING_OPTS = ("no-new-privileges",)


def policy_errors(recipe: Recipe) -> list[str]:
    """What the store repo refuses in a recipe the parser accepts.

    A recipe that loosens Docker's sandbox (a capability, a profile off) must
    say why, so a reviewer and the household can judge it (ADR 0030).
    """
    loosened = recipe.cap_add or [o for o in recipe.security_opt if o not in TIGHTENING_OPTS]
    if loosened and not recipe.security_why:
        return [f"{recipe.id}: security loosens the sandbox ({', '.join(loosened)}) without a why line"]
    return []


def uses(recipe: Recipe) -> list[str]:
    """What the app can reach, in plain lines for the store's details card.

    Read from the recipe alone (ADR 0030): the household folders it mounts,
    the devices it gets, and any loosened sandbox with the recipe's own why.
    The app's own home folder is always its own and is not worth a line.
    """
    lines = []
    for mount in recipe.mounts:
        lines.append(f"Your {mount.folder} folder" +
                     (" (read only)" if mount.read_only else " (read and write)"))
    if "gpu" in recipe.devices:
        lines.append("Your graphics card")
    if "sound" in recipe.devices:
        lines.append("Your sound output")
    if recipe.cap_add:
        lines.append(f"Extra privileges: {', '.join(recipe.cap_add)}")
    loosened = [o for o in recipe.security_opt if o not in TIGHTENING_OPTS]
    if loosened:
        lines.append(f"Docker's sandbox relaxed: {', '.join(loosened)}")
    if recipe.security_why and (recipe.cap_add or loosened):
        lines.append(f"Why: {recipe.security_why}")
    return lines


def _parse(data) -> Recipe:
    if not isinstance(data, dict):
        raise RecipeError("expected a mapping of recipe keys")
    unknown = set(data) - KEYS
    if unknown:
        raise RecipeError(f"unknown key(s) {', '.join(sorted(map(str, unknown)))}")

    rid = _str(data, "id")
    if not ID_RE.match(rid):
        raise RecipeError(f"id: {rid!r} must be lowercase letters, digits and '-'")
    if rid in RESERVED_IDS:
        raise RecipeError(f"id: {rid!r} is reserved (the TV's viewer of a device screen)")

    command = data.get("command", [])
    if not isinstance(command, list) or not all(isinstance(c, str) for c in command):
        raise RecipeError(f"command: expected a list of text, got {command!r}")

    env = data.get("env", {})
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        raise RecipeError(f"env: expected text keys and text values (quote numbers), got {env!r}")

    mem_limit = _size(data, "mem_limit")

    devices = data.get("devices", [])
    if not isinstance(devices, list) or any(d not in DEVICES for d in devices):
        raise RecipeError(f"devices: expected names from {', '.join(DEVICES)}, got {devices!r}")

    mounts = data.get("mounts", [])
    if not isinstance(mounts, list):
        raise RecipeError(f"mounts: expected a list, got {mounts!r}")

    cap_add, security_opt, security_why = _security(data)
    image = _image(data)
    store = _store(data, image)

    # Watch apps scroll one-finger: Chromium does not scroll on a mouse drag,
    # so a swipe has to be wheel notches there. Games want the drag.
    if "touch" in data:
        touch = _choice(data, "touch", TOUCH_MODES)
    elif store is not None and store.kind == "watch":
        touch = "scroll"
    else:
        touch = "drag"

    return Recipe(
        id=rid,
        title=_str(data, "title"),
        icon=_str(data, "icon", ""),
        image=image,
        command=list(command),
        env=dict(env),
        mem_limit=mem_limit,
        devices=list(devices),
        mounts=[_mount(m) for m in mounts],
        copies=_choice(data, "copies", COPIES),
        home_gesture=_choice(data, "home_gesture", HOME_GESTURES),
        cap_add=cap_add,
        security_opt=security_opt,
        security_why=security_why,
        store=store,
        pads=_choice(data, "pads", PADS),
        touch=touch,
    )


def parse_recipe(text: str, source: str) -> Recipe:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise RecipeError(f"{source}: not valid YAML ({e})") from None
    try:
        return _parse(data)
    except RecipeError as e:
        raise RecipeError(f"{source}: {e}") from None


def load_recipes(directory: Path) -> tuple[dict[str, Recipe], list[str]]:
    """Recipes by id, and one error line per skipped file."""
    recipes: dict[str, Recipe] = {}
    errors: list[str] = []
    for path in sorted(Path(directory).glob("*.yaml")):
        try:
            recipe = parse_recipe(path.read_text(), path.name)
        # Any failure in one file only skips that file: the shell must still
        # list the other apps.
        except Exception as e:  # noqa: BLE001
            errors.append(str(e) if isinstance(e, RecipeError) else f"{path.name}: {e!r}")
            continue
        if recipe.id in recipes:
            errors.append(f"{path.name}: id {recipe.id!r} is already used by another recipe")
            continue
        recipes[recipe.id] = recipe
    return recipes, errors


def folder_path(folder: str, env: Mapping[str, str]) -> str:
    """Host path of a household folder: $<FOLDER>_DIR, else $LIBRARY_DIR/<folder>."""
    if not FOLDER_RE.match(folder):
        raise RecipeError(f"{folder!r} is not a household folder name")
    key = f"{folder.upper()}_DIR"
    path = env.get(key, "").rstrip("/")
    if path:
        return path
    library = env.get("LIBRARY_DIR", "").rstrip("/")
    if not library:
        raise RecipeError(f"folder {folder!r}: set {key} or LIBRARY_DIR in .env")
    return f"{library}/{folder}"
