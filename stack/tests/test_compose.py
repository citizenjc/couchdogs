import re

import yaml

from conftest import STACK

COMPOSE_TEXT = (STACK / "compose.yml").read_text()
COMPOSE = yaml.safe_load(COMPOSE_TEXT)
ENV_EXAMPLE = (STACK / ".env.example").read_text()


def test_every_service_has_memory_limit():
    for name, svc in COMPOSE["services"].items():
        assert "mem_limit" in svc, name
        assert svc["memswap_limit"] == svc["mem_limit"], name


def test_wolf_pinned_by_digest():
    assert re.fullmatch(r"ghcr\.io/games-on-whales/wolf@sha256:[0-9a-f]{64}", COMPOSE["services"]["wolf"]["image"])


def test_env_example_lists_all_vars():
    used = set(re.findall(r"\$\{([A-Z_]+)", COMPOSE_TEXT))
    listed = set(re.findall(r"^([A-Z_]+)=", ENV_EXAMPLE, re.M))
    assert used <= listed, used - listed


def test_tv_never_killed_fast():
    tv = COMPOSE["services"]["tv"]
    assert tv["stop_grace_period"] == "15s"
    assert tv["restart"] == "unless-stopped"
    # The supervisor is PID 1 otherwise and would not reap orphans.
    assert tv["init"] is True


def test_wolf_container_name_kept():
    # Wolf finds its own container to translate /etc/wolf to the host path;
    # the prototype ran it as "wolf", keep that.
    assert COMPOSE["services"]["wolf"]["container_name"] == "wolf"


def test_renderer_gets_app_memory_limits():
    env = COMPOSE["services"]["wolf-config"]["environment"]
    assert env["APP_MEM_LIMIT"] == "${APP_MEM_LIMIT:-6g}"
    assert env["SHELL_MEM_LIMIT"] == "${SHELL_MEM_LIMIT:-2g}"
    assert env["WOLF_UI_MEM_LIMIT"] == "${WOLF_UI_MEM_LIMIT:-1g}"


def test_wolf_runtime_dir_shared_with_tv():
    # Direct mode (ADR 0008): the TV reaches Wolf's API socket and the frame
    # sockets through the same named volume.
    assert "wolf-run:/run/user/wolf:rw" in COMPOSE["services"]["wolf"]["volumes"]
    assert "wolf-run:/run/wolf:rw" in COMPOSE["services"]["tv"]["volumes"]
    assert "wolf-run" in COMPOSE["volumes"]
    assert COMPOSE["services"]["tv"]["environment"]["TV_MODE"] == "${TV_MODE:-moonlight}"


def test_shell_image_built_by_compose():
    # Wolf starts the shell from this local tag; it pulls only images it cannot find.
    svc = COMPOSE["services"]["shell-image"]
    assert svc["build"] == "./shell/kiosk"
    assert svc["image"] == "couchdogs-shell:local"
    assert svc["restart"] == "no"
    assert svc["profiles"] == ["build"]
    env = COMPOSE["services"]["wolf-config"]["environment"]
    assert env["SHELL_ENGINE"] == "${SHELL_ENGINE:-servo}"


# --- Profiles: the TV path (tv) or the screen stack (screen), never both ------

SERVICES = COMPOSE["services"]
SCREEN_SERVICES = {"screen-tv", "shell", "runner", "padd"}
BUILD_SERVICES = {"shell-image", "base-image", "screen-image", "es-de-image", "plex-image",
                  "runner-image", "padd-image", "tv-image", "wolf-config-image"}


def profiles(name: str) -> list[str]:
    return SERVICES[name].get("profiles", [])


def test_tv_only_in_tv_profile():
    assert profiles("tv") == ["tv"]


def test_screen_services_only_in_screen_profile():
    for name in SCREEN_SERVICES:
        assert profiles(name) == ["screen"], name


def test_no_service_in_both_profiles():
    for name in SERVICES:
        assert not {"tv", "screen"} <= set(profiles(name)), name


def test_wolf_always_on():
    for name in ("wolf", "wolf-config"):
        assert profiles(name) == [], name


def test_image_builds_only_in_build_profile():
    # The host builds images only with a capped buildx builder; `up -d` must
    # never build. COMPOSE_PROFILES never names `build`.
    built = {name for name, svc in SERVICES.items() if "build" in svc}
    assert built == BUILD_SERVICES
    for name in BUILD_SERVICES:
        assert profiles(name) == ["build"], name


def test_runtime_services_never_build_or_pull_our_images():
    for name, svc in SERVICES.items():
        if name in BUILD_SERVICES:
            continue
        assert "build" not in svc, name
        if "@sha256:" not in svc["image"]:
            # A missing local image fails loudly instead of building or pulling.
            assert svc["pull_policy"] == "never", name
            assert svc["image"] in {SERVICES[b]["image"] for b in BUILD_SERVICES}, name


def test_existing_local_image_names_kept():
    # The names compose gave the tv and wolf-config builds before, so an
    # existing install keeps its images.
    assert SERVICES["tv"]["image"] == SERVICES["tv-image"]["image"] == "couchdogs-tv"
    assert SERVICES["wolf-config"]["image"] == SERVICES["wolf-config-image"]["image"] == "couchdogs-wolf-config"


def test_screen_volumes_have_fixed_names():
    # The runner mounts them into app containers by these names (spec.py).
    names = {v["name"] for v in COMPOSE["volumes"].values() if v and "name" in v}
    assert {"couchdogs-tv-x11", "couchdogs-tv-run", "couchdogs-tools"} <= names


def volume_targets(name: str) -> dict[str, str]:
    """Container path -> source for one service's volumes (short syntax)."""
    out = {}
    for v in SERVICES[name].get("volumes", []):
        src, dst = v.split(":")[:2]
        out[dst] = src
    return out


def volume_name(key: str) -> str:
    return COMPOSE["volumes"][key]["name"]


def test_screen_tv():
    svc = SERVICES["screen-tv"]
    assert svc["image"] == "couchdogs-screen:local"
    assert svc["mem_limit"] == "1g"
    assert svc["ipc"] == "host" and svc["cap_add"] == ["SYS_NICE"]
    assert svc["restart"] == "unless-stopped" and svc["init"] is True
    assert svc["devices"] == ["${DRI_CARD:?run ./couchdogs setup}", "${RENDER_NODE:?run ./couchdogs setup}", "/dev/snd"]
    assert "/run/udev:/run/udev:ro" in svc["volumes"]
    assert not any(v.startswith("/dev/input") for v in svc["volumes"])
    vols = volume_targets("screen-tv")
    assert volume_name(vols["/tmp/.X11-unix"]) == "couchdogs-tv-x11"
    assert volume_name(vols["/run/couchdogs"]) == "couchdogs-tv-run"


def test_screen_container_name_is_what_the_runner_restarts():
    import api
    assert api.SCREEN_CONTAINER == f"{COMPOSE['name']}-screen-tv-1"
    assert "container_name" not in SERVICES["screen-tv"]


def test_shell_on_the_screen():
    import runner
    svc = SERVICES["shell"]
    assert svc["image"] == "couchdogs-shell:local"
    assert svc["mem_limit"] == "${SHELL_MEM_LIMIT:-2g}"
    # The runner tags the shell's windows by hostname, padd execs into it by name.
    assert svc["hostname"] == svc["container_name"] == f"couchdogs-{runner.SCREEN}-shell"
    assert svc["ipc"] == "host"
    assert svc["devices"] == ["${RENDER_NODE:?run ./couchdogs setup}"]
    assert svc["device_cgroup_rules"] == ["c 13:* rmw"]
    assert svc["tmpfs"] == ["/run/udev"]
    assert svc["environment"]["SHELL_BACKEND"] == "runner"
    vols = volume_targets("shell")
    assert volume_name(vols["/opt/couchdogs-tools"]) == "couchdogs-tools"
    assert volume_name(vols["/tmp/.X11-unix"]) == "couchdogs-tv-x11"


def test_runner():
    svc = SERVICES["runner"]
    assert svc["image"] == "couchdogs-runner:local" and svc["mem_limit"] == "256m"
    # Published on the host's TV_CONTROL_PORT, but always 8960 inside.
    assert svc["ports"] == ["${TV_CONTROL_PORT:-8960}:8960"]
    assert svc["environment"]["TV_CONTROL_PORT"] == "8960"
    assert "/var/run/docker.sock:/var/run/docker.sock" in svc["volumes"]
    assert "${COUCHDOGS_DIR:?run ./couchdogs setup}/recipes:/couchdogs/recipes:ro" in svc["volumes"]
    assert "${ROMS_DIR:?run ./couchdogs setup}:/roms:ro" in svc["volumes"]
    assert volume_name(volume_targets("runner")["/tmp/.X11-unix"]) == "couchdogs-tv-x11"
    # Every <NAME>_DIR household folder in .env reaches the runner.
    assert svc["env_file"] == [".env"]


def test_padd():
    svc = SERVICES["padd"]
    assert svc["image"] == "couchdogs-padd:local" and svc["mem_limit"] == "256m"
    assert "/dev/input:/dev/input" in svc["volumes"]
    assert svc["devices"] == ["/dev/uinput"]
    assert svc["device_cgroup_rules"] == ["c 13:* rmw"]
    assert "/var/run/docker.sock:/var/run/docker.sock" in svc["volumes"]
    assert volume_name(volume_targets("padd")["/opt/couchdogs-tools"]) == "couchdogs-tools"


def test_runner_and_padd_images_build_from_stack():
    for name in ("runner", "padd"):
        build = SERVICES[f"{name}-image"]["build"]
        assert build == {"context": ".", "dockerfile": f"{name}/Dockerfile"}, name
    # stack/ can hold Wolf's data and saves (./data): the context sends only
    # what the two Dockerfiles copy.
    rules = [l for l in (STACK / ".dockerignore").read_text().splitlines() if l and not l.startswith("#")]
    assert rules[0] == "*"
    assert "!rom-aliases" in rules and "!runner/*.py" in rules and "!padd/*.py" in rules


def test_screen_tv_render_node_guarded():
    assert SERVICES["screen-tv"]["devices"][1] == "${RENDER_NODE:?run ./couchdogs setup}"


def test_tv_render_node_is_guarded():
    # Final review: an unset RENDER_NODE gave the tv service an empty device
    # line instead of the setup hint the other services give.
    assert SERVICES["tv"]["devices"][1] == "${RENDER_NODE:?run ./couchdogs setup}"
