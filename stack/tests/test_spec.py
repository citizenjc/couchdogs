import shutil
from pathlib import Path

import pytest

import recipes as recipes_mod
import spec
from conftest import STACK

# The store repo's recipes, copied at the move (Task 2): the container spec is
# still worth testing against real recipes (ADR 0030).
FIXTURES = STACK / "tests" / "fixtures" / "recipes"


@pytest.fixture
def recipes():
    loaded, errors = recipes_mod.load_recipes(FIXTURES)
    assert errors == []
    return loaded


def lib(body) -> list[str]:
    """The library binds (HostConfig.Mounts of type bind) as source:target:mode."""
    return [f"{m['Source']}:{m['Target']}:{'ro' if m['ReadOnly'] else 'rw'}"
            for m in body["HostConfig"]["Mounts"] if m["Type"] == "bind"]


@pytest.fixture
def env(tmp_path: Path):
    # The runner's read-only view of LIBRARY_DIR (compose mounts it at /library).
    view = tmp_path / "library"
    roms = view / "roms"
    for folder in ("gamecube", "Sony PlayStation 2", "unknown-thing"):
        (roms / folder).mkdir(parents=True)
    (roms / "readme.txt").write_text("not a folder")
    for folder in ("bios", "media", "games"):
        (view / folder).mkdir()
    return {
        "ROMS_DIR": "/srv/library/roms",
        "BIOS_DIR": "/srv/library/bios/",
        "DATA_DIR": "/data",
        "RENDER_NODE": "/dev/dri/renderD128",
        "ROMS_LIST_DIR": str(roms),
        "LIBRARY_LIST_DIR": str(view),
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
    assert "/data/apps/es-de:/home/retro:rw" in hc["Binds"]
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
    assert "/srv/library/bios:/bios:ro" in lib(body)
    assert [m for m in hc["Mounts"] if m["Type"] == "volume"] == [
        {"Type": "volume", "Source": "couchdogs-tv-x11", "Target": "/tmp/.X11-unix", "ReadOnly": False},
        {"Type": "volume", "Source": "couchdogs-tv-run", "Target": "/run/couchdogs", "ReadOnly": False},
        {"Type": "volume", "Source": "couchdogs-tools", "Target": "/opt/couchdogs-tools", "ReadOnly": True},
    ]


def test_spec_rom_systems(recipes, env):
    _, body = spec.container_spec(recipes["es-de"], "tv", 1000, env)
    roms = [b for b in lib(body) if ":/ROMs" in b]
    # Folder names kept, mounted under the ES-DE name.
    assert roms == [
        "/srv/library/roms/gamecube:/ROMs/gc:ro",
        "/srv/library/roms/Sony PlayStation 2:/ROMs/ps2:ro",
    ]


def test_spec_binds_nothing_from_the_stack(recipes, env):
    # The cont-init hooks and the ES-DE overlay are baked into the images, so
    # an install folder needs no copy of the repo.
    assert "COUCHDOGS_DIR" not in env
    for recipe in recipes.values():
        _, body = spec.container_spec(recipe, "tv", 1000, env)
        for bind in body["HostConfig"]["Binds"] + lib(body):
            assert "overlays" not in bind and "cont-init" not in bind, bind
            assert "/couchdogs/overlay" not in bind and "startup-app.sh" not in bind, bind


def test_spec_optional_folder_unset_is_skipped(recipes, env):
    _, body = spec.container_spec(recipes["plex"], "tv", 1000, env)
    assert not any(":/media" in b for b in lib(body))
    _, body = spec.container_spec(recipes["plex"], "tv", 1000, dict(env, MEDIA_DIR="/srv/media"))
    assert "/srv/media:/media:ro" in lib(body)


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
    assert hc["Binds"] == ["/data/apps/demo:/home/retro:rw"]
    assert lib(body) == ["/srv/saves:/saves:rw"]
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


def test_app_home_under_data_dir(recipes, env):
    for rid in recipes:
        _, body = spec.container_spec(recipes[rid], "tv", 1000, env)
        assert f"/data/apps/{rid}:/home/retro:rw" in body["HostConfig"]["Binds"]
    assert spec.app_home("plex", {"DATA_DIR": "/srv/my data/"}) == "/srv/my data/apps/plex"
    del env["DATA_DIR"]
    with pytest.raises(recipes_mod.RecipeError, match="DATA_DIR"):
        spec.container_spec(recipes["es-de"], "tv", 1000, env)


def test_library_dir_with_a_space_survives_into_the_binds(recipes, env):
    env = dict(env, LIBRARY_DIR="/srv/my library")
    del env["ROMS_DIR"], env["BIOS_DIR"]
    _, body = spec.container_spec(recipes["es-de"], "tv", 1000, env)
    binds = lib(body)
    assert "/srv/my library/bios:/bios:ro" in binds
    assert "/srv/my library/roms/gamecube:/ROMs/gc:ro" in binds


def test_old_style_env_without_library_dir(recipes, env):
    # ROMS_DIR and BIOS_DIR set, LIBRARY_DIR not: what can resolve does, the
    # optional media mount has neither setting and is skipped, not an error.
    assert "LIBRARY_DIR" not in env
    _, body = spec.container_spec(recipes["plex"], "tv", 1000, env)
    assert not any(":/media" in b for b in lib(body))
    _, body = spec.container_spec(recipes["es-de"], "tv", 1000, env)
    assert "/srv/library/bios:/bios:ro" in lib(body)
    # A required folder with neither setting names both.
    del env["BIOS_DIR"]
    with pytest.raises(recipes_mod.RecipeError, match="BIOS_DIR or LIBRARY_DIR"):
        spec.container_spec(recipes["es-de"], "tv", 1000, env)


def test_optional_mount_skipped_without_library(recipes, env):
    _, body = spec.container_spec(recipes["plex"], "tv", 1000, env)
    assert not any(":/media" in b for b in lib(body))
    _, body = spec.container_spec(recipes["plex"], "tv", 1000, dict(env, LIBRARY_DIR="/lib"))
    assert "/lib/media:/media:ro" in lib(body)


def test_steam_games_mount(recipes, env):
    steam = "/home/retro/.local/share/Steam/steamapps"
    _, body = spec.container_spec(recipes["steam"], "tv", 1000, dict(env, LIBRARY_DIR="/lib"))
    assert f"/lib/games:{steam}:rw" in lib(body)
    _, body = spec.container_spec(recipes["steam"], "tv", 1000, dict(env, GAMES_DIR="/g", LIBRARY_DIR="/lib"))
    assert f"/g:{steam}:rw" in lib(body)
    _, body = spec.container_spec(recipes["steam"], "tv", 1000, env)
    assert not any(steam in b for b in lib(body))


def test_symlinked_system_binds_target(recipes, env, tmp_path, capsys):
    # /roms stand-in (ROMS_LIST_DIR) for the host folder /srv/library/roms.
    roms = Path(env["ROMS_LIST_DIR"])
    (roms / "gamecube").rmdir()
    (roms / "real-ps2").mkdir()
    (roms / "Sony PlayStation 2").rmdir()
    # Relative, inside the roms folder: resolved against the link's host folder.
    (roms / "gamecube").symlink_to("real-ps2")
    # Absolute, outside the library: bound as it is.
    (roms / "Sony PlayStation 2").symlink_to("/mnt/elsewhere/ps2")
    # Relative, outside: ../shared/n64 from /srv/library/roms is /srv/library/shared/n64.
    (roms / "Nintendo 64").symlink_to("../shared/n64")
    # Dangling, inside: skipped with one log line.
    (roms / "unknown-thing").rmdir()
    (roms / "psx").symlink_to("not-there")
    _, body = spec.container_spec(recipes["es-de"], "tv", 1000, env)
    roms_binds = [b for b in lib(body) if ":/ROMs" in b]
    assert "/srv/library/roms/real-ps2:/ROMs/gc:ro" in roms_binds
    assert "/mnt/elsewhere/ps2:/ROMs/ps2:ro" in roms_binds
    assert "/srv/library/shared/n64:/ROMs/n64:ro" in roms_binds
    assert not any("not-there" in b for b in lib(body))
    err = [l for l in capsys.readouterr().err.splitlines() if "psx" in l]
    assert err == ["runner: roms: psx: skipped, link target missing"]


# --- Final review: Docker never makes a folder in the household's library -------

def test_library_folders_are_bind_mounts_never_binds(recipes, env):
    # A Binds string makes a missing source (root-owned, inside the library);
    # a Mounts bind is refused instead. Only the app's home, which the runner
    # makes itself, stays a Binds entry.
    env = dict(env, LIBRARY_DIR="/lib", MEDIA_DIR="/srv/media")
    for rid, recipe in recipes.items():
        _, body = spec.container_spec(recipe, "tv", 1000, env)
        assert body["HostConfig"]["Binds"] == [f"/data/apps/{rid}:/home/retro:rw"], rid
        for m in body["HostConfig"]["Mounts"]:
            assert set(m) <= {"Type", "Source", "Target", "ReadOnly", "VolumeOptions"}, m
            assert m["Type"] in ("bind", "volume"), m
    _, body = spec.container_spec(recipes["steam"], "tv", 1000, env)
    assert {"Type": "bind", "Source": "/lib/games", "Target": "/home/retro/.local/share/Steam/steamapps",
            "ReadOnly": False} in body["HostConfig"]["Mounts"]


def test_missing_optional_library_folder_is_skipped_with_one_line(recipes, env, capsys):
    (Path(env["LIBRARY_LIST_DIR"]) / "media").rmdir()
    _, body = spec.container_spec(recipes["plex"], "tv", 1000, dict(env, LIBRARY_DIR="/lib"))
    assert not any(":/media" in b for b in lib(body))
    err = capsys.readouterr().err.splitlines()
    assert err == ["runner: plex: media: /lib/media does not exist, not mounted"]


def test_missing_required_library_folder_names_the_setting(recipes, env):
    (Path(env["LIBRARY_LIST_DIR"]) / "bios").rmdir()
    env = dict(env, LIBRARY_DIR="/lib")
    del env["BIOS_DIR"]
    with pytest.raises(recipes_mod.RecipeError, match=r"/lib/bios does not exist.*BIOS_DIR"):
        spec.container_spec(recipes["es-de"], "tv", 1000, env)


def test_symlinked_library_folder_the_runner_cannot_follow_is_passed_on(recipes, env):
    # LIBRARY_DIR/games -> a disk outside the library: the runner's view has a
    # dangling link, Docker follows it on the host (and refuses if it is missing).
    view = Path(env["LIBRARY_LIST_DIR"])
    (view / "games").rmdir()
    (view / "games").symlink_to("/mnt/elsewhere/games")
    _, body = spec.container_spec(recipes["steam"], "tv", 1000, dict(env, LIBRARY_DIR="/lib"))
    assert "/lib/games:/home/retro/.local/share/Steam/steamapps:rw" in lib(body)


def test_override_is_not_checked_by_the_runner(recipes, env):
    # The runner cannot see a GAMES_DIR outside the library: Docker checks it.
    _, body = spec.container_spec(recipes["steam"], "tv", 1000,
                                  dict(env, LIBRARY_DIR="/lib", GAMES_DIR="/nowhere/games"))
    assert "/nowhere/games:/home/retro/.local/share/Steam/steamapps:rw" in lib(body)


def test_roms_always_listed_through_the_roms_view(recipes, env, tmp_path):
    # LIBRARY_DIR/roms is a host symlink to a share outside the library (the
    # README allows it): in the runner's /library view it dangles, but
    # Docker followed it for the /roms view, which holds the systems.
    view = Path(env["LIBRARY_LIST_DIR"])
    roms_view = tmp_path / "roms-view"
    shutil.move(str(view / "roms"), roms_view)
    (view / "roms").symlink_to("/mnt/share/roms")
    env = dict(env, LIBRARY_DIR="/lib", ROMS_LIST_DIR=str(roms_view))
    del env["ROMS_DIR"]
    _, body = spec.container_spec(recipes["es-de"], "tv", 1000, env)
    assert "/lib/roms/gamecube:/ROMs/gc:ro" in lib(body)



def test_refused_system_link_is_dropped(recipes, env):
    roms = Path(env["ROMS_LIST_DIR"])
    (roms / "Sony PlayStation 2").rmdir()
    (roms / "Sony PlayStation 2").symlink_to("/mnt/elsewhere/ps2")
    _, body = spec.container_spec(recipes["es-de"], "tv", 1000, env)
    assert spec.drop_missing_bind(recipes["es-de"], body, env, "/mnt/elsewhere/ps2") == "roms/ps2"
    assert "/mnt/elsewhere/ps2:/ROMs/ps2:ro" not in lib(body)
    assert "/srv/library/roms/gamecube:/ROMs/gc:ro" in lib(body)


def test_refused_optional_folder_is_dropped(recipes, env):
    env = dict(env, MEDIA_DIR="/srv/media")
    _, body = spec.container_spec(recipes["plex"], "tv", 1000, env)
    assert spec.drop_missing_bind(recipes["plex"], body, env, "/srv/media") == "media"
    assert lib(body) == []


def test_refused_required_override_names_the_setting(recipes, env):
    _, body = spec.container_spec(recipes["es-de"], "tv", 1000, env)
    with pytest.raises(recipes_mod.RecipeError, match="BIOS_DIR is /srv/library/bios, which does not exist"):
        spec.drop_missing_bind(recipes["es-de"], body, env, "/srv/library/bios")


def test_refused_source_that_is_no_library_mount_is_not_ours(recipes, env):
    _, body = spec.container_spec(recipes["es-de"], "tv", 1000, env)
    before = list(body["HostConfig"]["Mounts"])
    assert spec.drop_missing_bind(recipes["es-de"], body, env, "/data/apps/es-de") is None
    assert body["HostConfig"]["Mounts"] == before


@pytest.mark.parametrize("message,source", [
    ('invalid mount config for type "bind": bind source path does not exist: /mnt/x/ps2', "/mnt/x/ps2"),
    ('invalid mount config for type "bind": bind source path does not exist: /srv/my roms/a b',
     "/srv/my roms/a b"),
    ("error gathering device information", None),
])
def test_missing_bind_source_from_the_daemon_message(message, source):
    assert spec.missing_bind_source(message) == source
