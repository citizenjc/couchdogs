import pytest

import recipes as recipes_mod
from conftest import STACK

# The store repo's recipes, copied at the move (Task 2): parser and policy
# tests still need real recipes, and Couchdogs no longer ships any (ADR 0030).
FIXTURES = STACK / "tests" / "fixtures" / "recipes"

BASE = """\
id: demo
title: Demo
image: couchdogs-demo:local
mem_limit: 1g
"""


def with_key(line: str) -> str:
    """BASE with one top-level key replaced (or added) by `line`."""
    key = line.split(":", 1)[0]
    kept = [l for l in BASE.splitlines() if not l.startswith(key + ":")]
    return "\n".join(kept + [line]) + "\n"


def test_es_de_recipe_loads():
    recipes, errors = recipes_mod.load_recipes(FIXTURES)
    assert errors == []
    es = recipes["es-de"]
    assert es.image == "couchdogs-es-de:local" and es.copies == "one"
    assert es.mem_limit == 6 * 1024**3 and "gpu" in es.devices
    assert any(m.folder == "roms" and m.systems for m in es.mounts)


def test_plex_recipe_loads():
    recipes, _ = recipes_mod.load_recipes(FIXTURES)
    plex = recipes["plex"]
    assert plex.image == "couchdogs-plex:local" and plex.copies == "one"
    assert plex.mem_limit == 2 * 1024**3
    assert plex.mounts == [recipes_mod.Mount("media", "/media", optional=True)]


def test_defaults():
    r = recipes_mod.parse_recipe(BASE, "demo.yaml")
    assert r == recipes_mod.Recipe(
        id="demo", title="Demo", icon="", image="couchdogs-demo:local", command=[],
        env={}, mem_limit=1024**3, devices=[], mounts=[], copies="one",
        home_gesture="short",
    )


def test_digest_image_accepted():
    image = "ghcr.io/x/y@sha256:" + "a" * 64
    assert recipes_mod.parse_recipe(with_key(f"image: {image}"), "x").image == image


def test_folder_path_from_env():
    assert recipes_mod.folder_path("roms", {"ROMS_DIR": "/x/roms/"}) == "/x/roms"
    with pytest.raises(recipes_mod.RecipeError, match="MEDIA_DIR"):
        recipes_mod.folder_path("media", {})
    with pytest.raises(recipes_mod.RecipeError, match="MEDIA_DIR"):
        recipes_mod.folder_path("media", {"MEDIA_DIR": ""})


def test_folder_falls_back_to_library():
    assert recipes_mod.folder_path("roms", {"LIBRARY_DIR": "/lib"}) == "/lib/roms"
    assert recipes_mod.folder_path("roms", {"LIBRARY_DIR": "/lib/"}) == "/lib/roms"
    # The override wins; an empty override counts as unset.
    assert recipes_mod.folder_path("roms", {"LIBRARY_DIR": "/lib", "ROMS_DIR": "/r"}) == "/r"
    assert recipes_mod.folder_path("roms", {"LIBRARY_DIR": "/lib", "ROMS_DIR": ""}) == "/lib/roms"
    with pytest.raises(recipes_mod.RecipeError) as e:
        recipes_mod.folder_path("roms", {})
    assert "ROMS_DIR" in str(e.value) and "LIBRARY_DIR" in str(e.value)
    # A space survives (the bind string is built from this).
    assert recipes_mod.folder_path("roms", {"LIBRARY_DIR": "/srv/my library"}) == "/srv/my library/roms"


@pytest.mark.parametrize("bad, msg", [
    ("image: ghcr.io/x/y:edge", "digest"),
    ("image: ghcr.io/games-on-whales/kodi:edge", "digest"),
    ("image: couchdogs-x:latest", "digest"),
    ("mounts: [{folder: /mnt/roms, target: /ROMs}]", "folder name"),
    ("mounts: [{folder: roms, target: ROMs}]", "target"),
    ("mounts: [{folder: roms}]", "target"),
    ("mounts: [{folder: roms, target: /x, 1: a, b: c}]", "unknown key"),
    ("copies: two", "copies"),
    ("home_gesture: double", "home_gesture"),
    ("pads: two", "pads"),
    ("mem_limit: lots", "mem_limit"),
    ("devices: [/dev/dri/renderD128]", "devices"),
    # The app home is DATA_DIR/apps/<id> now; the key is gone.
    ("home: CouchdogsPlex", "home"),
    ("id: Bad Id", "id"),
    # The TV's viewer of a device screen runs as app "watch" (M6c step 2).
    ("id: watch", "reserved"),
    ("command: echo hi", "command"),
    ("env: {A: 1}", "env"),
    # The overlay is baked into the ES-DE image now; the key is gone.
    ("overlay: true", "overlay"),
    ("colour: red", "colour"),
])
def test_rejects(bad, msg):
    with pytest.raises(recipes_mod.RecipeError, match=msg):
        recipes_mod.parse_recipe(with_key(bad), "demo.yaml")


@pytest.mark.parametrize("text", ["", "- a\n- b\n", "id: [unclosed\n"])
def test_rejects_not_a_mapping(text):
    with pytest.raises(recipes_mod.RecipeError):
        recipes_mod.parse_recipe(text, "demo.yaml")


def test_missing_title():
    with pytest.raises(recipes_mod.RecipeError, match="title"):
        recipes_mod.parse_recipe(BASE.replace("title: Demo\n", ""), "demo.yaml")


def test_bad_recipe_is_skipped(tmp_path):
    (tmp_path / "good.yaml").write_text(BASE)
    (tmp_path / "bad.yaml").write_text(with_key("image: ghcr.io/x/y:edge").replace("demo", "bad"))
    (tmp_path / "notes.txt").write_text("not a recipe")
    recipes, errors = recipes_mod.load_recipes(tmp_path)
    assert list(recipes) == ["demo"]
    assert len(errors) == 1 and "bad.yaml" in errors[0] and "digest" in errors[0]


def test_duplicate_id_is_skipped(tmp_path):
    (tmp_path / "a.yaml").write_text(BASE)
    (tmp_path / "b.yaml").write_text(BASE.replace("Demo", "Other"))
    recipes, errors = recipes_mod.load_recipes(tmp_path)
    assert recipes["demo"].title == "Demo"
    assert len(errors) == 1 and "b.yaml" in errors[0] and "demo" in errors[0]


def test_unexpected_failure_skips_only_that_file(tmp_path, monkeypatch):
    (tmp_path / "a.yaml").write_text(BASE)
    (tmp_path / "b.yaml").write_text(BASE.replace("demo", "boom"))
    real = recipes_mod.parse_recipe

    def flaky(text, source):
        if source == "b.yaml":
            raise TypeError("unexpected")
        return real(text, source)

    monkeypatch.setattr(recipes_mod, "parse_recipe", flaky)
    recipes, errors = recipes_mod.load_recipes(tmp_path)
    assert list(recipes) == ["demo"]
    assert len(errors) == 1 and "b.yaml" in errors[0] and "unexpected" in errors[0]


def test_security_field():
    r = recipes_mod.parse_recipe(
        with_key("security: {cap_add: [SYS_ADMIN], security_opt: [seccomp=unconfined, apparmor=unconfined]}"),
        "demo.yaml")
    assert r.cap_add == ["SYS_ADMIN"]
    assert r.security_opt == ["seccomp=unconfined", "apparmor=unconfined"]
    r = recipes_mod.parse_recipe(BASE, "demo.yaml")
    assert r.cap_add == [] and r.security_opt == []
    r = recipes_mod.parse_recipe(with_key("security: {security_opt: [systempaths=unconfined]}"), "demo.yaml")
    assert r.security_opt == ["systempaths=unconfined"]


@pytest.mark.parametrize("bad, msg", [
    ("security: [SYS_ADMIN]", "security"),
    ("security: {privileged: true}", "unknown key"),
    ("security: {cap_add: SYS_ADMIN}", "cap_add"),
    ("security: {cap_add: [ALL]}", "ALL"),
    ("security: {cap_add: [sys_admin]}", "cap_add"),
    ("security: {cap_add: [CAP_SYS_ADMIN]}", "cap_add"),
    # A seccomp or AppArmor profile would be a host file: only 'unconfined'.
    ("security: {security_opt: [seccomp=/etc/profile.json]}", "security_opt"),
    ("security: {security_opt: [label=user:x]}", "security_opt"),
])
def test_security_rejects(bad, msg):
    with pytest.raises(recipes_mod.RecipeError, match=msg):
        recipes_mod.parse_recipe(with_key(bad), "demo.yaml")


def test_plex_sandbox_needs_namespaces():
    # Flatpak's unprivileged bwrap (Fedora's refuses setuid): user namespaces
    # and its own /proc mount; tried on the host, SYS_ADMIN is not needed.
    plex = recipes_mod.load_recipes(FIXTURES)[0]["plex"]
    assert plex.cap_add == []
    assert plex.security_opt == ["seccomp=unconfined", "apparmor=unconfined", "systempaths=unconfined"]


def test_every_fixture_recipe_names_an_icon_file():
    # The store repo keeps an app's icon beside its recipe and the index names
    # it by file name; the runner serves it from the verified cache (ADR 0030).
    for path in sorted(FIXTURES.glob("*.yaml")):
        r = recipes_mod.parse_recipe(path.read_text(), path.name)
        assert r.icon and "/" not in r.icon, path.name


def test_store_block():
    r = recipes_mod.parse_recipe(
        with_key("image: couchdogs-es-de:local")
        + 'store: {about: "Retro games", kind: play, size: 6g, build: es-de}\n',
        "demo.yaml")
    assert r.store == recipes_mod.Store("Retro games", "play", 6 * 1024**3, "es-de")


def test_no_store_block():
    assert recipes_mod.parse_recipe(BASE, "demo.yaml").store is None


def test_touch_defaults_from_the_store_kind():
    watch = with_key('store: {about: "x", kind: watch, size: 1g}')
    assert recipes_mod.parse_recipe(watch, "demo.yaml").touch == "scroll"
    play = with_key('store: {about: "x", kind: play, size: 1g}')
    assert recipes_mod.parse_recipe(play, "demo.yaml").touch == "drag"
    assert recipes_mod.parse_recipe(BASE, "demo.yaml").touch == "drag"


def test_touch_can_be_set():
    text = with_key('store: {about: "x", kind: watch, size: 1g}') + "touch: drag\n"
    assert recipes_mod.parse_recipe(text, "demo.yaml").touch == "drag"


def test_touch_rejects_other_values():
    text = with_key('store: {about: "x", kind: watch, size: 1g}') + "touch: swipe\n"
    with pytest.raises(recipes_mod.RecipeError, match="touch"):
        recipes_mod.parse_recipe(text, "demo.yaml")


def test_store_without_build_is_allowed():
    # A registry image pinned by digest is pulled, not built. No catalogue
    # entry does this today, but the parser must not invent a build folder.
    image = "ghcr.io/x/y@sha256:" + "a" * 64
    r = recipes_mod.parse_recipe(
        with_key(f"image: {image}") + 'store: {about: "x", kind: watch, size: 1g}\n',
        "demo.yaml")
    assert r.store.build is None


def test_store_build_must_match_the_image():
    with pytest.raises(recipes_mod.RecipeError, match="build"):
        recipes_mod.parse_recipe(
            with_key("image: couchdogs-plex:local")
            + 'store: {about: "x", kind: play, size: 6g, build: es-de}\n',
            "demo.yaml")


def test_store_build_needs_our_own_image():
    image = "ghcr.io/x/y@sha256:" + "a" * 64
    with pytest.raises(recipes_mod.RecipeError, match="build"):
        recipes_mod.parse_recipe(
            with_key(f"image: {image}")
            + 'store: {about: "x", kind: play, size: 6g, build: es-de}\n',
            "demo.yaml")


@pytest.mark.parametrize("store, msg", [
    ('store: {about: "x", kind: games, size: 6g}', "kind"),
    ('store: {about: "x", kind: play, size: lots}', "size"),
    ('store: {about: "x", kind: play, foo: 1}', "unknown key"),
    ('store: {kind: play, size: 6g}', "about"),
    ("store: [play]", "store"),
])
def test_store_rejects(store, msg):
    with pytest.raises(recipes_mod.RecipeError, match=msg):
        recipes_mod.parse_recipe(with_key(store), "demo.yaml")


def test_shipped_stores():
    recipes, errors = recipes_mod.load_recipes(FIXTURES)
    assert errors == []
    assert recipes["es-de"].store == recipes_mod.Store(
        "Retro games from your ROM folder, with the emulators", "play", 6 * 1024**3, "es-de")
    assert recipes["plex"].store == recipes_mod.Store(
        "Plex HTPC: your Plex server's films, shows and music", "watch", 3 * 1024**3, "plex", redistribute=False)
    assert recipes["vacuumtube"].store == recipes_mod.Store(
        "YouTube's TV app, with controller support", "watch", 2 * 1024**3, "vacuumtube")
    assert recipes["jellyfin"].store == recipes_mod.Store(
        "Jellyfin: your Jellyfin server's films, shows and music", "watch", 4 * 1024**3, "jellyfin")
    assert recipes["steam"].store == recipes_mod.Store(
        "Steam in Big Picture mode; games install into your library's games folder", "play", 3 * 1024**3, "steam",
        redistribute=False)


def test_new_app_recipes():
    recipes, errors = recipes_mod.load_recipes(FIXTURES)
    assert errors == []
    for rid in ("vacuumtube", "jellyfin", "steam"):
        r = recipes[rid]
        assert r.image == f"couchdogs-{rid}:local" and r.copies == "one"
    # Steam uses Guide for its own menu: only a hold goes Home.
    assert recipes["steam"].home_gesture == "long"
    # Chromium reads only the last uinput pad plugged (ADR 0026).
    assert recipes["vacuumtube"].pads == "one"
    assert recipes["steam"].pads == recipes["jellyfin"].pads == "all"
    assert recipes["vacuumtube"].security_opt == []
    sandbox = ["seccomp=unconfined", "apparmor=unconfined", "systempaths=unconfined"]
    assert recipes["jellyfin"].security_opt == recipes["steam"].security_opt == sandbox


def test_store_redistribute():
    store = 'store: {about: "x", kind: play, size: 1g%s}\n'
    r = recipes_mod.parse_recipe(with_key(store % ""), "demo.yaml")
    assert r.store.redistribute is True
    r = recipes_mod.parse_recipe(with_key(store % ", redistribute: false"), "demo.yaml")
    assert r.store.redistribute is False
    with pytest.raises(recipes_mod.RecipeError, match="redistribute"):
        recipes_mod.parse_recipe(with_key(store % ", redistribute: maybe"), "demo.yaml")


def test_security_why():
    r = recipes_mod.parse_recipe(
        with_key('security: {security_opt: [seccomp=unconfined], why: "bwrap needs namespaces"}'),
        "demo.yaml")
    assert r.security_why == "bwrap needs namespaces"
    assert recipes_mod.parse_recipe(BASE, "demo.yaml").security_why == ""
    with pytest.raises(recipes_mod.RecipeError, match="why"):
        recipes_mod.parse_recipe(with_key("security: {why: [x]}"), "demo.yaml")


@pytest.mark.parametrize("security, errors", [
    ("", 0),
    ("security: {security_opt: [no-new-privileges]}", 0),
    ("security: {security_opt: [seccomp=unconfined]}", 1),
    ("security: {cap_add: [SYS_NICE]}", 1),
    ('security: {cap_add: [SYS_NICE], why: "realtime audio"}', 0),
])
def test_policy_errors_ask_why_a_sandbox_is_loosened(security, errors):
    r = recipes_mod.parse_recipe(with_key(security) if security else BASE, "demo.yaml")
    found = recipes_mod.policy_errors(r)
    assert len(found) == errors
    assert all("why" in e and "demo" in e for e in found)


def test_shipped_recipes_pass_the_store_policy():
    for path in sorted((FIXTURES).glob("*.yaml")):
        r = recipes_mod.parse_recipe(path.read_text(), path.name)
        assert recipes_mod.policy_errors(r) == [], path.name


def test_plex_and_steam_are_not_redistributed():
    loaded = recipes_mod.load_recipes(FIXTURES)[0]
    assert {i for i, r in loaded.items() if not r.store.redistribute} == {"plex", "steam"}


# --- What the store card says an app can use (ADR 0030) -----------------------

def test_uses_lists_folders_devices_and_the_why():
    text = BASE + """\
mounts:
  - {folder: media, target: /media, optional: true}
  - {folder: games, target: /games, read_only: false}
devices: [gpu, sound]
security: {security_opt: [seccomp=unconfined], why: "its sandbox needs user namespaces"}
"""
    r = recipes_mod.parse_recipe(text, "demo.yaml")
    assert recipes_mod.uses(r) == [
        "Your media folder (read only)",
        "Your games folder (read and write)",
        "Your graphics card",
        "Your sound output",
        "Docker's sandbox relaxed: seccomp=unconfined",
        "Why: its sandbox needs user namespaces",
    ]


def test_uses_caps_are_their_own_line_with_the_why():
    r = recipes_mod.parse_recipe(
        BASE + 'security: {cap_add: [SYS_NICE], why: "realtime audio"}\n', "demo.yaml")
    assert recipes_mod.uses(r) == ["Extra privileges: SYS_NICE", "Why: realtime audio"]


def test_uses_is_empty_for_an_app_that_only_gets_its_own_home():
    assert recipes_mod.uses(recipes_mod.parse_recipe(BASE, "demo.yaml")) == []


def test_a_tightening_option_is_not_a_relaxed_sandbox():
    # no-new-privileges makes the sandbox stricter: no line, no why needed.
    r = recipes_mod.parse_recipe(
        BASE + "security: {security_opt: [no-new-privileges]}\n", "demo.yaml")
    assert recipes_mod.uses(r) == []
