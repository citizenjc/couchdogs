from pathlib import Path

import pytest

import recipes as recipes_mod
import spec
from conftest import STACK


@pytest.fixture
def recipes():
    loaded, errors = recipes_mod.load_recipes(STACK / "recipes")
    assert errors == []
    return loaded


@pytest.fixture
def env(tmp_path: Path):
    roms = tmp_path / "roms"
    for folder in ("gamecube", "Sony PlayStation 2", "unknown-thing"):
        (roms / folder).mkdir(parents=True)
    (roms / "readme.txt").write_text("not a folder")
    return {
        "ROMS_DIR": "/srv/library/roms",
        "BIOS_DIR": "/srv/library/bios/",
        "COUCHDOGS_DATA": "/srv/couchdogs/data",
        "COUCHDOGS_DIR": "/srv/couchdogs/stack",
        "RENDER_NODE": "/dev/dri/renderD128",
        "ROMS_LIST_DIR": str(roms),
        "ALIASES": str(STACK / "rom-aliases"),
    }


def test_spec_es_de(recipes, env):
    es = recipes["es-de"]
    name, body = spec.container_spec(es, "tv", 1000, env)
    assert name == "couchdogs-tv-es-de"
    hc = body["HostConfig"]
    assert hc["Memory"] == hc["MemorySwap"] == 6 * 1024**3
    assert {"PathOnHost": "/dev/dri/renderD128", "PathInContainer": "/dev/dri/renderD128",
            "CgroupPermissions": "rwm"} in hc["Devices"]
    assert "c 13:* rmw" in hc["DeviceCgroupRules"]
    assert f"{env['COUCHDOGS_DATA']}/profile-data/user/WolfES-DE:/home/retro:rw" in hc["Binds"]
    assert "DISPLAY=:0" in body["Env"] and "PULSE_SERVER=unix:/run/couchdogs/pulse/native" in body["Env"]
    assert body["Labels"]["couchdogs.appid"] == "1000" and body["Hostname"] == "couchdogs-tv-es-de"
    assert not any(e.startswith(("RUN_SWAY", "RUN_GAMESCOPE")) for e in body["Env"])


def test_spec_basics(recipes, env):
    _, body = spec.container_spec(recipes["es-de"], "tv", 1001, env)
    assert body["Image"] == "couchdogs-es-de:local"
    assert "Cmd" not in body  # the image's own start.sh
    assert body["Labels"]["couchdogs.screen"] == "tv" and body["Labels"]["couchdogs.app"] == "es-de"
    assert int(body["Labels"]["couchdogs.started"]) > 0
    assert body["Env"][:7] == [
        "DISPLAY=:0", "XDG_RUNTIME_DIR=/run/couchdogs", "PULSE_SERVER=unix:/run/couchdogs/pulse/native",
        "PUID=1000", "PGID=1000", "UNAME=retro", "COUCHDOGS_APPID=1001",
    ]
    hc = body["HostConfig"]
    assert hc["IpcMode"] == "host" and hc["Tmpfs"] == {"/run/udev": "mode=755"}
    assert hc["NetworkMode"] == "bridge"
    assert {"PathOnHost": "/dev/snd", "PathInContainer": "/dev/snd", "CgroupPermissions": "rwm"} in hc["Devices"]
    assert "/srv/library/bios:/bios:ro" in hc["Binds"]
    assert hc["Mounts"] == [
        {"Type": "volume", "Source": "couchdogs-tv-x11", "Target": "/tmp/.X11-unix", "ReadOnly": False},
        {"Type": "volume", "Source": "couchdogs-tv-run", "Target": "/run/couchdogs", "ReadOnly": False},
        {"Type": "volume", "Source": "couchdogs-tools", "Target": "/opt/couchdogs-tools", "ReadOnly": True},
    ]


def test_spec_rom_systems(recipes, env):
    _, body = spec.container_spec(recipes["es-de"], "tv", 1000, env)
    roms = [b for b in body["HostConfig"]["Binds"] if ":/ROMs" in b]
    # Folder names kept, mounted under the ES-DE name.
    assert roms == [
        "/srv/library/roms/gamecube:/ROMs/gc:ro",
        "/srv/library/roms/Sony PlayStation 2:/ROMs/ps2:ro",
    ]


def test_spec_overlay_mounts(recipes, env):
    _, body = spec.container_spec(recipes["es-de"], "tv", 1000, env)
    binds = body["HostConfig"]["Binds"]
    stack = env["COUCHDOGS_DIR"]
    assert f"{stack}/overlays/cont-init/50-couchdogs.sh:/etc/cont-init.d/50-couchdogs.sh:ro" in binds
    assert f"{stack}/overlays:/couchdogs/overlay:ro" in binds
    assert f"{stack}/overlays/cont-init/40-couchdogs-udev.sh:/etc/cont-init.d/40-couchdogs-udev.sh:ro" in binds
    # Our images ship their own start.sh; Wolf's ES-DE launcher is not for them.
    assert not any("startup-app.sh" in b for b in binds)


def test_spec_without_overlay_still_gets_udev_hook(recipes, env):
    # padd hot-plugs pads into every app, so every app needs the udev hook.
    _, body = spec.container_spec(recipes["plex"], "tv", 1000, env)
    binds = body["HostConfig"]["Binds"]
    assert any(b.endswith(":/etc/cont-init.d/40-couchdogs-udev.sh:ro") for b in binds)
    assert not any("/couchdogs/overlay" in b or "50-couchdogs.sh" in b for b in binds)


def test_spec_optional_folder_unset_is_skipped(recipes, env):
    _, body = spec.container_spec(recipes["plex"], "tv", 1000, env)
    assert not any(":/media" in b for b in body["HostConfig"]["Binds"])
    _, body = spec.container_spec(recipes["plex"], "tv", 1000, dict(env, MEDIA_DIR="/srv/media"))
    assert "/srv/media:/media:ro" in body["HostConfig"]["Binds"]


def test_spec_missing_folder_raises(recipes, env):
    del env["BIOS_DIR"]
    with pytest.raises(recipes_mod.RecipeError, match="BIOS_DIR"):
        spec.container_spec(recipes["es-de"], "tv", 1000, env)


def test_spec_gpu_needs_render_node(recipes, env):
    del env["RENDER_NODE"]
    with pytest.raises(recipes_mod.RecipeError, match="RENDER_NODE"):
        spec.container_spec(recipes["es-de"], "tv", 1000, env)


def test_spec_command_and_env(env):
    r = recipes_mod.parse_recipe(
        "id: demo\ntitle: Demo\nimage: couchdogs-demo:local\nmem_limit: 1g\n"
        "command: [demo, --tv]\nenv: {DEMO: '1'}\nmounts: [{folder: saves, target: /saves, read_only: false}]\n",
        "demo.yaml")
    _, body = spec.container_spec(r, "tv", 1002, dict(env, SAVES_DIR="/srv/saves"))
    assert body["Cmd"] == ["demo", "--tv"]
    assert body["Env"][-1] == "DEMO=1"
    hc = body["HostConfig"]
    assert hc["Binds"] == ["/srv/saves:/saves:rw", f"{env['COUCHDOGS_DIR']}/overlays/cont-init/"
                           "40-couchdogs-udev.sh:/etc/cont-init.d/40-couchdogs-udev.sh:ro"]
    assert hc["Devices"] == []


def test_spec_security_passed_through(recipes, env):
    _, body = spec.container_spec(recipes["plex"], "tv", 1000, env)
    hc = body["HostConfig"]
    assert hc["CapAdd"] == ["NET_ADMIN"]
    assert hc["SecurityOpt"] == ["seccomp=unconfined", "apparmor=unconfined"]
    # systempaths=unconfined is a docker CLI option; the API takes it as
    # empty masked and read-only path lists.
    assert hc["MaskedPaths"] == [] and hc["ReadonlyPaths"] == []
    _, body = spec.container_spec(recipes["es-de"], "tv", 1000, env)
    hc = body["HostConfig"]
    assert hc["CapAdd"] == ["NET_ADMIN"]
    assert "SecurityOpt" not in hc and "MaskedPaths" not in hc and "ReadonlyPaths" not in hc


def test_spec_every_app_can_receive_pads(recipes, env):
    # padd's fake-udev sends the "add" uevent on the app's netlink socket,
    # which needs NET_ADMIN in the app's own (bridge) network namespace.
    for r in recipes.values():
        _, body = spec.container_spec(r, "tv", 1000, env)
        hc = body["HostConfig"]
        assert "NET_ADMIN" in hc["CapAdd"]
        assert hc["NetworkMode"] == "bridge"


def test_spec_every_app_has_an_init(recipes, env):
    # As PID 1 an app that installs no SIGTERM handler (Plex's bwrap) ignores
    # the stop signal, and every stop waited the full grace period.
    for r in recipes.values():
        _, body = spec.container_spec(r, "tv", 1000, env)
        assert body["HostConfig"]["Init"] is True


def test_spec_recipe_env_cannot_override_system_env(env):
    # Final review: the app must find the screen's X server, runtime dir and
    # sound; a recipe setting these would cut it off. System values win.
    r = recipes_mod.parse_recipe(
        "id: demo\ntitle: Demo\nimage: couchdogs-demo:local\nmem_limit: 1g\n"
        "env: {DISPLAY: ':9', XDG_RUNTIME_DIR: /tmp/x, PULSE_SERVER: tcp:x, PUID: '0', DEMO: '1'}\n",
        "demo.yaml")
    _, body = spec.container_spec(r, "tv", 1002, env)
    keys = [e.split("=", 1)[0] for e in body["Env"]]
    assert len(keys) == len(set(keys))
    assert "DISPLAY=:0" in body["Env"] and "DISPLAY=:9" not in body["Env"]
    assert f"XDG_RUNTIME_DIR={spec.RUN_DIR}" in body["Env"]
    assert f"PULSE_SERVER=unix:{spec.RUN_DIR}/pulse/native" in body["Env"]
    assert "PUID=0" not in body["Env"]
    assert body["Env"][-1] == "DEMO=1"


# --- NVIDIA (ADR 0023) -----------------------------------------------------------

NVIDIA_REQUEST = [{"Driver": "nvidia", "Count": -1,
                   "Capabilities": [["gpu", "graphics", "display", "video", "compute", "utility"]]}]


@pytest.mark.parametrize("value", ["nvidia", "NVIDIA", "  Nvidia "])
def test_gpu_requests_for_nvidia(value):
    assert spec.gpu_requests({"GPU_VENDOR": value}) == NVIDIA_REQUEST


@pytest.mark.parametrize("env", [{}, {"GPU_VENDOR": ""}, {"GPU_VENDOR": "amd"},
                                 {"GPU_VENDOR": "intel"}, {"GPU_VENDOR": "other"}])
def test_gpu_requests_empty_otherwise(env):
    assert spec.gpu_requests(env) == []


def test_spec_nvidia_gpu_app_gets_the_toolkit_request(recipes, env):
    _, body = spec.container_spec(recipes["es-de"], "tv", 1000, dict(env, GPU_VENDOR="nvidia"))
    assert body["HostConfig"]["DeviceRequests"] == NVIDIA_REQUEST
    # The DRI render node stays beside it.
    assert {"PathOnHost": "/dev/dri/renderD128", "PathInContainer": "/dev/dri/renderD128",
            "CgroupPermissions": "rwm"} in body["HostConfig"]["Devices"]


@pytest.mark.parametrize("vendor", [None, "", "amd", "intel"])
def test_spec_other_vendors_have_no_device_requests_key(recipes, env, vendor):
    env = dict(env) if vendor is None else dict(env, GPU_VENDOR=vendor)
    _, body = spec.container_spec(recipes["es-de"], "tv", 1000, env)
    assert "DeviceRequests" not in body["HostConfig"]


def test_spec_nvidia_app_without_gpu_never_gets_the_request(env):
    r = recipes_mod.parse_recipe(
        "id: demo\ntitle: Demo\nimage: couchdogs-demo:local\nmem_limit: 1g\ndevices: [sound]\n", "demo.yaml")
    _, body = spec.container_spec(r, "tv", 1002, dict(env, GPU_VENDOR="nvidia"))
    assert "DeviceRequests" not in body["HostConfig"]
