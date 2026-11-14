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
    env = COMPOSE["services"]["wolf-config"]["environment"]
    assert env["SHELL_ENGINE"] == "${SHELL_ENGINE:-servo}"
