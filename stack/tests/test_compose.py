import json
import os
import re
import shutil
import subprocess

import pytest
import yaml

from conftest import STACK

COMPOSE_TEXT = (STACK / "compose.yml").read_text()
COMPOSE = yaml.safe_load(COMPOSE_TEXT)
ENV_EXAMPLE = (STACK / ".env.example").read_text()


def test_every_service_has_memory_limit():
    for name, svc in COMPOSE["services"].items():
        assert "mem_limit" in svc, name
        assert svc["memswap_limit"] == svc["mem_limit"], name


def test_env_example_lists_the_store_vars():
    for name in ("INSTALL_CACHE", "DOCKER_ROOT"):
        assert re.search(rf"^{name}=.", ENV_EXAMPLE, re.M), name


def test_env_example_lists_all_vars():
    used = set(re.findall(r"\$\{([A-Z_]+)", COMPOSE_TEXT))
    # A value that must stay unset by default (IMAGE_PREFIX) is listed commented out.
    listed = set(re.findall(r"^(?:# )?([A-Z_]+)=", ENV_EXAMPLE, re.M))
    assert used <= listed, used - listed



def test_web_gets_the_settings_web_py_reads():
    # web.py reads these from its own environment: without them a page opened
    # by name answers 421 and the Get the app link ignores the override.
    env = COMPOSE["services"]["web"]["environment"]
    for name in ("WEB_URL", "WEB_HOSTS", "CLIENT_RELEASES_URL"):
        assert name in env, name

BUILD = yaml.safe_load((STACK / "compose.build.yml").read_text())
BUILD_SERVICES_BY_NAME = BUILD["services"]
PREFIXED = "${IMAGE_PREFIX-ghcr.io/citizenjc/}couchdogs-"


def test_shell_image_built_by_compose():
    svc = BUILD_SERVICES_BY_NAME["shell-image"]
    assert svc["build"] == {"context": "./shell", "dockerfile": "kiosk/Dockerfile",
                            "additional_contexts": {"hooks": "./images/base"}}
    assert svc["image"] == "couchdogs-shell:local"
    assert svc["restart"] == "no"
    assert svc["profiles"] == ["build"]


def test_runtime_images_follow_prefix_and_tag():
    assert "viewer" in COMPOSE["services"]
    for name, svc in COMPOSE["services"].items():
        if "image" not in svc:
            continue
        assert svc["image"].startswith(PREFIXED), name
        assert svc["image"].endswith(":${IMAGE_TAG:-latest}"), name
        assert "build" not in svc and svc.get("pull_policy") != "never", name


def test_build_services_in_build_file():
    assert set(BUILD_SERVICES_BY_NAME) == BUILD_SERVICES
    for name, svc in BUILD_SERVICES_BY_NAME.items():
        assert svc["profiles"] == ["build"], name
        assert svc["image"] == f"couchdogs-{name.removesuffix('-image')}:local", name


# --- One TV path: plain `up` starts everything but the builds -----------------

SERVICES = {**COMPOSE["services"], **BUILD["services"]}
# Our own server replaced Wolf (ADR 0012): a plain `up` starts it with the TV.
RUNTIME_SERVICES = {"screen-tv", "shell", "runner", "padd", "server", "web", "viewer", "voice"}
# The services that need the TV or a host remote (ADR 0032, 0042):
# compose.no-tv.yml, which setup adds to COMPOSE_FILE when no output is
# connected, leaves them out.
TV_SERVICES = {"screen-tv", "shell", "voice"}
NO_TV = yaml.safe_load((STACK / "compose.no-tv.yml").read_text())
# App images are built and signed by the store repo's CI (ADR 0030); Couchdogs
# builds its own base, screen, viewer and the stack's services.
BUILD_SERVICES = {"shell-image", "base-image", "screen-image", "viewer-image",
                  "runner-image", "padd-image", "server-image"}


def profiles(name: str) -> list[str]:
    return SERVICES[name].get("profiles", [])


def depends(name: str) -> list[str]:
    return [d if isinstance(d, str) else next(iter(d)) for d in SERVICES[name].get("depends_on", [])]


def test_services_are_the_runtime_and_the_builds():
    # Owner, 2026-11-14: the old Wolf-driven TV path (Moonlight or direct
    # mode) is gone, not a fallback.
    assert set(SERVICES) == RUNTIME_SERVICES | BUILD_SERVICES


def test_runtime_services_in_no_profile():
    # `docker compose up -d` starts them all, so an install made before TV
    # existed (no COMPOSE_FILE, no COMPOSE_PROFILES in .env) keeps its TV on
    # update (ADR 0032).
    for name in RUNTIME_SERVICES:
        assert profiles(name) == [], name


def test_the_no_tv_file_only_puts_the_tv_services_in_a_profile():
    # ADR 0032: with no TV, `up` leaves Gamescope and the TV's shell out.
    assert NO_TV["services"] == {name: {"profiles": ["tv"]} for name in TV_SERVICES}


def test_nothing_outside_the_tv_services_depends_on_one():
    # A profile left off must not leave a dangling dependency (compose refuses
    # to start the dependent service, or errors). Only the TV's own shell may
    # depend on the TV's screen.
    for name in SERVICES:
        if name in TV_SERVICES:
            continue
        assert not (set(depends(name)) & TV_SERVICES), name
    assert depends("shell") == ["screen-tv", "runner"]


def test_nothing_uses_the_old_tv_path():
    for gone in ("COMPOSE_PROFILES", "TV_MODE", "TV_APP", "TV_CLIENT_ID", "TV_KMS_CONNECTOR=",
                 "TV_DATA", "TV_VIDEO_SINK", "TV_AUDIO_SINK", "SHELL_ENGINE", "wolf-run"):
        assert gone not in COMPOSE_TEXT, gone
        assert gone not in ENV_EXAMPLE, gone


def test_image_builds_only_in_build_profile():
    # The host builds images only with a capped buildx builder; `up -d` must
    # never build. COMPOSE_PROFILES never names `build`.
    built = {name for name, svc in SERVICES.items() if "build" in svc}
    assert built == BUILD_SERVICES
    for name in BUILD_SERVICES:
        assert profiles(name) == ["build"], name


def test_runtime_services_never_build_and_match_a_build_tag():
    # Each runtime image is one the build file produces, under the prefix and tag.
    built = {svc["image"].removeprefix("couchdogs-").removesuffix(":local") for svc in BUILD["services"].values()}
    for name in RUNTIME_SERVICES:
        svc = SERVICES[name]
        assert "build" not in svc, name
        short = re.match(r"\$\{IMAGE_PREFIX-[^}]*\}couchdogs-([a-z-]+):", svc["image"]).group(1)
        assert short in built, name


def test_screen_volumes_have_fixed_names():
    # The runner mounts them into app containers by these names (spec.py).
    names = {v["name"] for v in COMPOSE["volumes"].values() if v and "name" in v}
    assert {"couchdogs-tv-x11", "couchdogs-tv-run", "couchdogs-tools"} <= names


def volume_targets(name: str) -> dict[str, str]:
    """Container path -> source for one service's volumes (short or long syntax)."""
    out = {}
    for v in SERVICES[name].get("volumes", []):
        if isinstance(v, dict):
            out[v["target"]] = v["source"]
            continue
        # A source can be ${VAR:-default}, whose ":-" is not a separator.
        src, dst = re.match(r"((?:\$\{[^}]*\}|[^:$])+):([^:]+)", v).groups()
        out[dst] = src
    return out


def volume_name(key: str) -> str:
    return COMPOSE["volumes"][key]["name"]


def test_screen_tv():
    svc = SERVICES["screen-tv"]
    assert svc["image"] == "${IMAGE_PREFIX-ghcr.io/citizenjc/}couchdogs-screen:${IMAGE_TAG:-latest}"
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
    assert svc["image"] == "${IMAGE_PREFIX-ghcr.io/citizenjc/}couchdogs-shell:${IMAGE_TAG:-latest}"
    assert svc["mem_limit"] == "${SHELL_MEM_LIMIT:-2g}"
    # The runner tags the shell's windows by hostname, padd execs into it by name.
    assert svc["hostname"] == svc["container_name"] == f"couchdogs-{runner.SCREEN}-shell"
    assert svc["ipc"] == "host"
    assert svc["devices"] == ["${RENDER_NODE:?run ./couchdogs setup}"]
    assert svc["device_cgroup_rules"] == ["c 13:* rmw"]
    assert svc["tmpfs"] == ["/run/udev"]
    # padd's fake-udev needs NET_ADMIN in the shell's own network namespace.
    assert svc["cap_add"] == ["NET_ADMIN"]
    assert "network_mode" not in svc
    assert svc["environment"]["RUNNER_URL"] == "http://runner:8980"
    vols = volume_targets("shell")
    assert volume_name(vols["/opt/couchdogs-tools"]) == "couchdogs-tools"
    assert volume_name(vols["/tmp/.X11-unix"]) == "couchdogs-tv-x11"


def test_runner():
    svc = SERVICES["runner"]
    # 384m: the buildx client streams a loaded image through itself, so the
    # runner needs room for a build's traffic beside its own work.
    assert svc["image"] == "${IMAGE_PREFIX-ghcr.io/citizenjc/}couchdogs-runner:${IMAGE_TAG:-latest}" and svc["mem_limit"] == "384m"
    # Published on the host's TV_CONTROL_PORT, but always 8960 inside.
    assert svc["ports"] == ["${TV_CONTROL_PORT:-8960}:8960", "127.0.0.1:${RUNNER_HOST_PORT:-8980}:8980"]
    assert svc["environment"]["TV_CONTROL_PORT"] == "8960"
    assert "/var/run/docker.sock:/var/run/docker.sock" in svc["volumes"]
    assert volume_name(volume_targets("runner")["/tmp/.X11-unix"]) == "couchdogs-tv-x11"
    # Every <NAME>_DIR household folder in .env reaches the runner.
    assert svc["env_file"] == [".env"]


def test_runner_builds_app_images():
    # The store's install (install.py) runs buildx inside the runner, so the
    # runner needs the CLI, the image folders and a read-only view of Docker's
    # disk for the free-space check (ADR 0020).
    svc = SERVICES["runner"]
    vols = volume_targets("runner")
    # The image folders are baked into the runner image, not mounted.
    assert "/couchdogs/images" not in vols
    assert vols["/couchdogs/docker-root"] == "${DOCKER_ROOT:-/var/lib/docker}"
    # Read-only on both: the installer only reads them.
    assert "${DOCKER_ROOT:-/var/lib/docker}:/couchdogs/docker-root:ro" in svc["volumes"]
    env = svc["environment"]
    assert env["IMAGES_DIR"] == "/couchdogs/images"
    assert env["DOCKER_ROOT_MOUNT"] == "/couchdogs/docker-root"
    assert env["DOCKER_CONFIG"] == "/cache/docker"
    assert env["CACHE_DIR"] == "/cache"
    # Room the builder's cache may take, trimmed after every install (I1c).
    assert env["INSTALL_CACHE"] == "${INSTALL_CACHE:-10g}"


def test_runner_image_has_buildx():
    # Debian trixie's names: docker-cli, docker-buildx (a CLI plugin in the
    # default plugin dir, so `docker buildx` works with no extra setup).
    text = (STACK / "runner" / "Dockerfile").read_text()
    install = [line for line in text.splitlines() if "apt-get install" in line]
    assert len(install) == 1, install
    assert "docker-cli" in install[0] and "docker-buildx" in install[0]


def test_padd():
    svc = SERVICES["padd"]
    assert svc["image"] == "${IMAGE_PREFIX-ghcr.io/citizenjc/}couchdogs-padd:${IMAGE_TAG:-latest}" and svc["mem_limit"] == "256m"
    assert "/dev/input:/dev/input" in svc["volumes"]
    assert svc["devices"] == ["/dev/uinput"]
    assert svc["device_cgroup_rules"] == ["c 13:* rmw"]
    assert "/var/run/docker.sock:/var/run/docker.sock" in svc["volumes"]
    assert volume_name(volume_targets("padd")["/opt/couchdogs-tools"]) == "couchdogs-tools"
    # Voice runs from padd's image; padd tells the TV when it is down.
    assert svc["environment"]["VOICE_URL"] == "http://voice:8995"


def test_voice():
    # The voice service (ADR 0042) runs from the padd image as its own
    # container: a model crash or its RAM never takes padd's keys down.
    svc = SERVICES["voice"]
    assert svc["image"] == "${IMAGE_PREFIX-ghcr.io/citizenjc/}couchdogs-padd:${IMAGE_TAG:-latest}"
    assert svc["entrypoint"] == ["python", "/app/voice.py"]
    assert svc["mem_limit"] == svc["memswap_limit"] == "1g"
    assert svc["init"] is True and svc["restart"] == "unless-stopped"
    assert "build" not in svc
    assert "/run/dbus:/run/host-dbus:ro" in svc["volumes"]
    env = svc["environment"]
    assert env["DBUS_SYSTEM_BUS_ADDRESS"] == "unix:path=/run/host-dbus/system_bus_socket"
    assert env["RUNNER_URL"] == "http://runner:8980"
    assert env["PADD_URL"] == "http://padd:8990"


def test_runner_and_padd_images_build_from_stack():
    for name in ("runner", "padd"):
        build = dict(SERVICES[f"{name}-image"]["build"])
        labels = build.pop("labels", {})
        assert build == {"context": ".", "dockerfile": f"{name}/Dockerfile",
                         "additional_contexts": {"hooks": "./images/base"}}, name
    # Settings shows the runner's commit as the version of a built install.
    assert labels == {} and SERVICES["runner-image"]["build"]["labels"] == {
        "org.opencontainers.image.revision": "${COUCHDOGS_REVISION:-}"}
    # stack/ can hold Wolf's data and saves (./data): the context sends only
    # what the two Dockerfiles copy.
    rules = [l for l in (STACK / ".dockerignore").read_text().splitlines() if l and not l.startswith("#")]
    assert rules[0] == "*"
    # Recipes and app icons come from the store's signed index now (ADR
    # 0030), so the context no longer carries them.
    for rule in ("!rom-aliases", "!runner/*.py", "!padd/*.py",
                 "!images", "!web", "!shell"):
        assert rule in rules, rule
    assert "!recipes" not in rules


def test_screen_tv_render_node_guarded():
    assert SERVICES["screen-tv"]["devices"][1] == "${RENDER_NODE:?run ./couchdogs setup}"


# --- Our own server (M6a) ------------------------------------


def test_server_has_mem_limit_and_host_network():
    svc = SERVICES["server"]
    assert svc["image"] == "${IMAGE_PREFIX-ghcr.io/citizenjc/}couchdogs-server:${IMAGE_TAG:-latest}"
    # Wolf's ports are on the host, and Moonlight clients must find the server
    # where they found Wolf: no port mapping to get wrong.
    assert svc["network_mode"] == "host"
    assert svc["mem_limit"] == svc["memswap_limit"] == "512m"
    assert svc["init"] is True
    assert svc["restart"] == "unless-stopped"
    assert svc["devices"] == ["${RENDER_NODE:?run ./couchdogs setup}"]
    env = svc["environment"]
    assert env["BASE_PORT"] == "${SERVER_BASE_PORT:-47989}"
    assert env["STATE_DIR"] == "/var/lib/couchdogs-server"
    assert env["RENDER_NODE"] == "${RENDER_NODE:?run ./couchdogs setup}"
    assert env["PADD_SOCKET_DIR"] == "/run/couchdogs-padd"
    vols = volume_targets("server")
    assert volume_name(vols["/run/couchdogs-screens"]) == "couchdogs-screens"
    assert volume_name(vols["/run/couchdogs-padd"]) == "couchdogs-padd"
    # Wolf's folder read-only: the import reads config.toml, cert.pem and key.pem.
    assert "${WOLF_DIR:-./wolf-none}/cfg:/wolf-cfg:ro" in svc["volumes"]


def test_wolf_left_the_stack():
    # Our server took Wolf's ports and its pairings; no Wolf path is kept
    # beside it (rollback is the host backup, not a profile).
    assert not {"wolf", "wolf-config", "wolf-config-image"} & set(SERVICES)
    assert "games-on-whales/wolf" not in COMPOSE_TEXT


def data_bind(service: str, target: str) -> dict:
    (entry,) = [v for v in SERVICES[service]["volumes"] if isinstance(v, dict) and v["target"] == target]
    return entry


def test_state_lives_in_data_dir():
    data = "${DATA_DIR:?run ./couchdogs setup}"
    assert data_bind("server", "/var/lib/couchdogs-server")["source"] == f"{data}/server"
    assert data_bind("runner", "/state")["source"] == f"{data}/runner"
    assert data_bind("runner", "/couchdogs/apps")["source"] == f"{data}/apps"
    runner = SERVICES["runner"]["volumes"]
    assert "runner-cache:/cache" in runner
    assert "server-state" not in COMPOSE["volumes"] and "runner-state" not in COMPOSE["volumes"]
    assert volume_name("runner-cache") == "couchdogs-runner-cache"
    assert SERVICES["runner"]["environment"]["CACHE_DIR"] == "/cache"
    assert "COUCHDOGS_DATA" not in COMPOSE_TEXT
    assert "COUCHDOGS_DATA" not in (STACK / ".env.example").read_text()


def test_pair_socket_only_in_server_and_shell():
    # The shell is on the compose bridge and the server takes a PIN only from its
    # own loopback, so the PIN path is a socket in a volume the two share. Every
    # other container stays off it: the volume is what keeps the PIN off the LAN
    # (M6b). The household page (M7c) is the one LAN-facing exception, and it
    # sends a PIN only for a signed-in household member.
    assert SERVICES["server"]["environment"]["PAIR_SOCKET_DIR"] == "/run/couchdogs-pair"
    mounted = {name for name in SERVICES if "/run/couchdogs-pair" in volume_targets(name)}
    assert mounted == {"server", "shell", "web"}
    for name in mounted:
        assert volume_name(volume_targets(name)["/run/couchdogs-pair"]) == "couchdogs-pair"
    assert volume_name("pair-sock") == "couchdogs-pair"
    # Device shells get it from the runner by that name (a household may have no
    # TV, so every home pairs, ADR 0029); the name must stay in step.
    assert "PAIR_VOLUME = \"couchdogs-pair\"" in (STACK / "runner" / "spec.py").read_text()


def test_runner_internal_api_on_loopback_only():
    # The server runs on the host network, where the name `runner` does not
    # resolve, so the runner's internal API (no token) is published on the
    # host's loopback: reachable by the server, invisible to the LAN.
    assert SERVICES["server"]["environment"]["RUNNER_URL"] == "http://127.0.0.1:${RUNNER_HOST_PORT:-8980}"
    published = [p for svc in SERVICES.values() for p in svc.get("ports", []) if p.endswith(":8980")]
    assert published == ["127.0.0.1:${RUNNER_HOST_PORT:-8980}:8980"]
    assert "${TV_CONTROL_PORT:-8960}:8960" in SERVICES["runner"]["ports"]


# --- The household LAN page (M7c) ------------------------------------------------

def test_no_service_binds_repo_files():
    # Prebuilt images: every file a container needs from the repo is baked into
    # its image, so an install folder holds no clone.
    for name, svc in SERVICES.items():
        for vol in svc.get("volumes", []):
            assert not str(vol).startswith("./"), (name, vol)
            assert "COUCHDOGS_DIR" not in str(vol), (name, vol)
    assert "COUCHDOGS_DIR" not in ENV_EXAMPLE
    assert "COUCHDOGS_DIR" not in COMPOSE_TEXT


def test_web_service_is_small_and_has_no_docker_socket():
    web = SERVICES["web"]
    assert web["image"] == "${IMAGE_PREFIX-ghcr.io/citizenjc/}couchdogs-runner:${IMAGE_TAG:-latest}"
    assert web["entrypoint"] == ["python", "/couchdogs/web/web.py"]
    assert web["init"] is True and web["restart"] == "unless-stopped"
    assert web["mem_limit"] == "128m" and web["memswap_limit"] == "128m"
    assert web["ports"] == ["${WEB_PORT:-8970}:8970"]
    assert web["environment"]["RUNNER_URL"] == "http://runner:8980"
    assert web["depends_on"] == ["runner"]
    assert set(web["volumes"]) == {"pair-sock:/run/couchdogs-pair"}
    assert "docker.sock" not in json.dumps(web)


def test_runner_reports_the_web_address():
    env = SERVICES["runner"]["environment"]
    assert env["WEB_PORT"] == "${WEB_PORT:-8970}" and env["WEB_URL"] == "${WEB_URL:-}"
    assert env["HOST_ADDRESS"] == "${HOST_ADDRESS:-}"


# --- NVIDIA (ADR 0023) -----------------------------------------------------------

NVIDIA_OVERRIDE = yaml.safe_load((STACK / "compose.nvidia.yml").read_text())
NVIDIA_CAPABILITIES = ["gpu", "graphics", "display", "video", "compute", "utility"]


def test_server_passes_gpu_vendor():
    # The server picks NVENC from it; the runner reads all of .env already.
    assert SERVICES["server"]["environment"]["GPU_VENDOR"] == "${GPU_VENDOR:-}"
    assert SERVICES["runner"]["env_file"] == [".env"]


def test_nvidia_override_names_the_three_gpu_services():
    assert set(NVIDIA_OVERRIDE["services"]) == {"server", "screen-tv", "shell"}
    for name, svc in NVIDIA_OVERRIDE["services"].items():
        assert set(svc) == {"deploy"}, name
        devices = svc["deploy"]["resources"]["reservations"]["devices"]
        assert devices == [{"driver": "nvidia", "count": "all", "capabilities": NVIDIA_CAPABILITIES}], name


def test_nvidia_override_keeps_the_dri_nodes_of_the_base_file():
    # Gamescope still opens the DRM card, so the override must not replace them.
    for name in NVIDIA_OVERRIDE["services"]:
        assert "devices" in SERVICES[name], name
        assert "devices" not in NVIDIA_OVERRIDE["services"][name], name


# --- Final review: Docker never creates our folders, the runner sees the library ----

def test_data_dir_binds_never_create_the_host_folder():
    # Short syntax makes a missing source (root-owned), so the "folder missing"
    # guards in entry.sh and the runner would never fire.
    for service, target in (("server", "/var/lib/couchdogs-server"), ("runner", "/state"),
                            ("runner", "/couchdogs/apps")):
        entry = data_bind(service, target)
        assert entry["type"] == "bind", (service, target)
        assert entry["bind"] == {"create_host_path": False}, (service, target)


def test_env_example_leaves_folders_to_setup():
    # Copied as .env, live placeholder paths would be kept by setup.
    assert not re.search(r"^(DATA_DIR|LIBRARY_DIR)=", ENV_EXAMPLE, re.M)
    assert re.search(r"^# DATA_DIR=", ENV_EXAMPLE, re.M)
    assert re.search(r"^# LIBRARY_DIR=", ENV_EXAMPLE, re.M)


def test_clone_runtime_folders_are_ignored():
    # A clone's library (ROMs) must never reach a public repo.
    ignored = (STACK.parent / ".gitignore").read_text().splitlines()
    for line in ("stack/library/", "stack/wolf-none/", "stack/library-none/"):
        assert line in ignored, line


def test_compose_config_keeps_data_binds_from_creating_folders(tmp_path):
    import shutil
    import subprocess
    from pathlib import Path
    import os
    # A standalone compose binary (COUCHDOGS_COMPOSE, else docker-compose on PATH).
    found = os.environ.get("COUCHDOGS_COMPOSE") or shutil.which("docker-compose")
    if not found:
        import pytest
        pytest.skip("no standalone docker-compose")
    compose = Path(found)
    shutil.copy(STACK / "compose.yml", tmp_path / "compose.yml")
    (tmp_path / ".env").write_text(
        "DATA_DIR=/srv/d\nLIBRARY_DIR=/srv/l\nDRI_CARD=/dev/dri/card0\nRENDER_NODE=/dev/dri/renderD128\n")
    out = subprocess.run([str(compose), "config", "--format", "json"], cwd=tmp_path, capture_output=True,
                         text=True, timeout=60, env={"PATH": "/usr/bin:/bin"})
    assert out.returncode == 0, out.stderr
    services = json.loads(out.stdout)["services"]
    binds = {(name, v["target"]): v for name, svc in services.items() for v in svc.get("volumes", [])}
    for key, source in ((("server", "/var/lib/couchdogs-server"), "/srv/d/server"),
                        (("runner", "/state"), "/srv/d/runner"), (("runner", "/couchdogs/apps"), "/srv/d/apps")):
        assert binds[key]["source"] == source
        assert not (binds[key].get("bind") or {}).get("create_host_path"), key
    assert binds[("runner", "/library")]["source"] == "/srv/l"
    assert binds[("runner", "/roms")]["source"] == "/srv/l/roms"


def test_runner_sees_the_library_read_only():
    # The runner checks a library folder exists before an app gets it, so
    # Docker never makes one inside the household's library.
    svc = SERVICES["runner"]
    assert "${LIBRARY_DIR:-./library-none}:/library:ro" in svc["volumes"]
    # ROMs are always listed through /roms: Docker follows a host symlink at
    # LIBRARY_DIR/roms, which would dangle inside /library.
    assert "${ROMS_DIR:-${LIBRARY_DIR:-./library-none}/roms}:/roms:ro" in svc["volumes"]
    assert not any("LIBRARY_DIR:-}/roms" in str(v) for v in svc["volumes"])
    assert svc["environment"]["LIBRARY_LIST_DIR"] == "/library"
    assert svc["environment"]["ROMS_LIST_DIR"] == "/roms"


def test_runner_reads_the_store_index_from_env():
    # ADR 0030: the signed index's image; empty until the owner's repo exists,
    # so the store says it cannot reach anything instead of inventing a repo.
    assert SERVICES["runner"]["environment"]["STORE_INDEX"] == "${STORE_INDEX:-}"
    assert "RECIPES_DIR" not in SERVICES["runner"]["environment"]


# --- An install without a TV (ADR 0032) --------------------------------------

def started(no_tv: bool) -> set[str]:
    """The runtime services `docker compose up` starts with no profile on, with
    or without compose.no-tv.yml merged over compose.yml."""
    merged = {name: dict(svc) for name, svc in COMPOSE["services"].items()}
    if no_tv:
        for name, extra in NO_TV["services"].items():
            merged[name] = {**merged[name], "profiles": merged[name].get("profiles", []) + extra["profiles"]}
    return {name for name, svc in merged.items() if not svc.get("profiles")}


@pytest.mark.parametrize("no_tv,expected", [
    (False, RUNTIME_SERVICES),
    (True, RUNTIME_SERVICES - TV_SERVICES),
])
def test_the_no_tv_file_only_decides_the_two_tv_services(no_tv, expected):
    up = started(no_tv)
    assert up == expected
    # No dangling dependency either way: everything a started service depends
    # on is started too (compose refuses or silently skips otherwise).
    for name in up:
        assert set(depends(name)) <= up, name


def compose_config(tmp_path, compose_file: str) -> dict:
    """`docker compose config` of a copy of the compose files, as `up` reads
    them with this COMPOSE_FILE.

    Needs a standalone compose binary; skipped where there is none."""
    found = os.environ.get("COUCHDOGS_COMPOSE") or shutil.which("docker-compose")
    if not found:
        pytest.skip("no standalone docker-compose")
    folder = tmp_path / "stack"
    folder.mkdir(parents=True)
    for name in ("compose.yml", "compose.no-tv.yml"):
        shutil.copy(STACK / name, folder / name)
    (folder / ".env").write_text(
        "DATA_DIR=/srv/d\nLIBRARY_DIR=/srv/l\nDRI_CARD=/dev/dri/card0\nRENDER_NODE=/dev/dri/renderD128\n"
        f"COMPOSE_FILE={compose_file}\n")
    out = subprocess.run([found, "config", "--format", "json"], cwd=folder, capture_output=True,
                         text=True, timeout=60, env={"PATH": "/usr/bin:/bin"})
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)["services"]


def test_compose_config_with_and_without_the_no_tv_file(tmp_path):
    # The real parser: the override leaves both TV services out and still configures.
    assert set(compose_config(tmp_path / "notv", "compose.yml:compose.no-tv.yml")) == RUNTIME_SERVICES - TV_SERVICES
    assert set(compose_config(tmp_path / "tv", "compose.yml")) == RUNTIME_SERVICES
