# M5 One Compositor on the TV Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The TV runs one Gamescope of ours with the Servo shell as its home, apps (ES-DE and Plex HTPC, on our own base image) started from recipes by our runner, and every pad routed by our pad daemon, with Guide always going Home; switchable back to the Wolf stack with one `.env` line.

**Architecture:** Four compose services in a `screen` profile: `screen-tv` (Gamescope `-e` DRM + PipeWire), `shell` (backend + kiosk as an X11 client of the screen), `runner` (Python on the Docker API: recipes, containers, memory budget, focus via X11 root properties, Home Assistant control) and `padd` (grabs real pads, one inputtino Xbox pad per player per app container, hot-plugged into the front app the way Wolf does). The existing `tv` service moves to a `tv` profile; `COMPOSE_PROFILES` in `.env` picks one. Wolf and `wolf-config` stay and keep serving remote devices.

**Tech Stack:** Python 3 stdlib (runner, shell backend), python-evdev + inputtino Python bindings (padd), bash entry scripts, Docker Engine API over the unix socket, our own base image (pinned Fedora; Gamescope 3.16, PipeWire and Mesa from its packages), pytest.

**Spec:** `docs/superpowers/specs/2026-11-14-own-core-design.md` (sections 1 to 4 and 6, milestone M5, Open 1). ADR 0013 (Accepted) is binding.

## Global Constraints

- Owner's goals, for every judgement call: "the go-to tool for a living-room server on HDMI plus devices around the home", "set once and use everywhere", built from good parts, credit what we copy.
- Every container Couchdogs starts has a memory limit (`mem_limit` + `memswap_limit` in compose; `Memory` = `MemorySwap` from the recipe in the runner).
- Recipes never hold host paths: mounts name a household folder (`roms`, `bios`, `media`, ...) resolved from `.env` as `<NAME>_DIR` (`roms` -> `ROMS_DIR`, existing keys stay valid).
- Own base image (owner, 2026-11-14: "it was supposed to be our own base"): every app image and the screen image are built `FROM couchdogs-base:local` (`stack/images/base/`, Task 8). Wildlife Dockerfiles are credited reference for how to install an app, never a runtime image. No Kodi, anywhere.
- A recipe's image is either pinned by digest (`@sha256:`) or one of our own builds (`couchdogs-<name>:local`, built from `stack/images/<name>/`); the runner refuses anything else. Our Dockerfiles pin their `FROM` by digest and download apps by version with a sha256 check.
- The runner never removes volumes or user data; it stops apps with a 15 s grace (apps write config on exit) and removes only the container.
- Shell scripts: bash, `set -euo pipefail` (sourced hooks excepted, see `stack/overlays/cont-init/50-couchdogs.sh`), shellcheck-clean: `uv run --no-project -q --with shellcheck-py shellcheck <file>`.
- Code copied from Wolf/inputtino keeps its MIT header plus origin and commit (Wolf `dfbcda0`, inputtino `d28ec79`); add both to README credits.
- Shell window appid 769 (baselayer); app appids from 1000 up; screen sets nothing until the runner sets `GAMESCOPECTRL_BASELAYER_APPID`; Gamescope needs `WLR_LIBINPUT_NO_DEVICES=1`, `LIBSEAT_BACKEND=noop`, `R600_DEBUG=nodcc`, `--cap-add SYS_NICE`, `/run/udev` read-only, no `/dev/input`.
- Virtual pad identity unchanged from Wolf: name `Wolf X-Box One (virtual) pad`, vendor `0x045E`, product `0x02EA`, version `0x0408` (inputtino's `DEFAULT_XBOX_ONE_JOYPAD_DEF`), so existing Dolphin and Wii mappings keep working (spec Open 6).
- No host details in tracked files; run the host-detail grep from `AGENTS.local.md` before every push. Docs move with code (`docs/architecture.md`, `docs/roadmap.md`, `README.md`, `stack/.env.example`).
- Host work: every command bounded with `timeout`, scripts `DRY=1` by default, backups before edits, never `docker compose build shell-image` on the host (use the capped builder `couchdogs-builder` via `~/.tmp/couchdogs/kiosk-image.sh`).
- Test command for every task: `uv run --no-project --with pytest --with pyyaml --with tomlkit pytest -q stack/tests` (124 passing before this plan).

## Review Focus

1. **The app in front exits by itself** (ES-DE "Quit", a crash, OOM kill at its cap): the TV must come back to the shell within a few seconds, never stay black. Test: Task 4 `test_front_app_exit_returns_home`.
2. **Wolf starts the same app for the handheld** on the same profile folder while the TV runs it (two ES-DE on one config overwrite each other's saves): the runner refuses the second start with a readable message; it cannot stop Wolf's copy. Test: Task 4 `test_refuses_home_in_use_by_wolf`.
3. **Guide pressed while buttons are held, or a pad unplugged mid-game:** the app left behind must not keep a held button or a pushed stick. Test: Task 6 `test_switch_releases_previous_pad` and `test_unplug_releases`.
4. **Runner or screen container restarts while an app runs:** the runner rebuilds its state from container labels and sets the baselayer again; apps whose display died are cleaned up and the shell comes back. Test: Task 4 `test_recovers_from_labels` and Task 3 `test_reapplies_baselayer`.
5. **An app larger than the whole memory budget, or a recipe that is broken** (no digest, unknown folder): a clear message on the shell, nothing else stopped, other recipes still listed. Tests: Task 4 `test_app_over_budget_alone`, Task 1 `test_bad_recipe_is_skipped`.

---

### Task 1: Recipes

**Files:**
- Create: `stack/runner/recipes.py`, `stack/recipes/es-de.yaml`, `stack/recipes/plex.yaml`
- Test: `stack/tests/test_recipes.py`

**Interfaces:**
- Produces: `@dataclass(frozen=True) Mount(folder: str, target: str, read_only: bool = True, systems: bool = False)`; `@dataclass(frozen=True) Recipe(id: str, title: str, icon: str, image: str, command: list[str], env: dict[str, str], mem_limit: int, devices: list[str], mounts: list[Mount], home: str | None, copies: str, home_gesture: str, overlay: bool)`; `parse_recipe(text: str, source: str) -> Recipe` (raises `RecipeError`); `load_recipes(directory: Path) -> tuple[dict[str, Recipe], list[str]]` (recipes by id, error lines for skipped files); `folder_path(folder: str, env: Mapping[str, str]) -> str` (raises `RecipeError`).
- `devices` values are names, not paths: `gpu` (render node), `sound` (`/dev/snd`). `home` names a profile folder under `${COUCHDOGS_DATA}/profile-data/user/` (Wolf's layout, so the owner's ES-DE saves stay). `copies` is `one` (default) or `many`; `home_gesture` is `short` (default) or `long`. `mem_limit` parsed with `render.parse_size`.

- [ ] **Step 1: Write the failing tests**

```python
def test_es_de_recipe_loads():
    recipes, errors = recipes_mod.load_recipes(STACK / "recipes")
    assert errors == []
    es = recipes["es-de"]
    assert es.image == "couchdogs-es-de:local" and es.copies == "one" and es.home == "WolfES-DE"
    assert es.mem_limit == 6 * 1024**3 and "gpu" in es.devices
    assert any(m.folder == "roms" and m.systems for m in es.mounts)

def test_folder_path_from_env():
    assert recipes_mod.folder_path("roms", {"ROMS_DIR": "/x/roms/"}) == "/x/roms"
    with pytest.raises(recipes_mod.RecipeError, match="MEDIA_DIR"):
        recipes_mod.folder_path("media", {})

@pytest.mark.parametrize("bad, msg", [
    ("image: ghcr.io/x/y:edge", "digest"),
    ("image: ghcr.io/games-on-whales/kodi:edge", "digest"),
    ("mounts: [{folder: /mnt/roms, target: /ROMs}]", "folder name"),
    ("copies: two", "copies"),
    ("mem_limit: lots", "mem_limit"),
])
def test_rejects(bad, msg): ...  # valid base recipe text with `bad` overriding one key -> RecipeError matching msg

def test_bad_recipe_is_skipped(tmp_path):
    # one good file, one without a digest -> good one loads, errors names the bad file
    ...
```

- [ ] **Step 2: Run `pytest -q stack/tests/test_recipes.py`.** Expected: FAIL, `ModuleNotFoundError: recipes`.
- [ ] **Step 3: Implement `stack/runner/recipes.py`** with PyYAML (`yaml.safe_load`); import `parse_size` from `stack/wolf-config/render.py` (already on `sys.path` in tests; the runner image copies `wolf-config/render.py` and `roms.py` beside it). Folder names match `^[a-z][a-z0-9_]*$`.
- [ ] **Step 4: Write the two recipes.** `es-de.yaml`: `image: couchdogs-es-de:local`, `home: WolfES-DE`, `mem_limit: 6g`, devices `[gpu, sound]`, mounts `bios -> /bios`, `roms -> /ROMs (systems: true)`, `overlay: true`. `plex.yaml` (Plex HTPC, the media app; Kodi is out): `image: couchdogs-plex:local`, `home: CouchdogsPlex`, `mem_limit: 2g`, devices `[gpu, sound]`, `copies: many`, mount `media -> /media` with `optional: true` (add `optional: bool = False` to `Mount`; skipped when `MEDIA_DIR` is unset).
- [ ] **Step 5: Run the suite.** Expected: PASS.
- [ ] **Step 6: Commit** `feat(runner): recipes with household folders` (recipes, module, tests).

### Task 2: Docker client and container spec

**Files:**
- Create: `stack/runner/dockerapi.py`, `stack/runner/spec.py`
- Test: `stack/tests/test_dockerapi.py`, `stack/tests/test_spec.py`

**Interfaces:**
- Consumes: `Recipe`, `Mount`, `folder_path` (Task 1); `roms.match_folders`, `roms.list_folders`, `roms.parse_aliases` (existing, `stack/wolf-config/roms.py`).
- Produces: `class Docker(socket: str = "/var/run/docker.sock")` with `list(labels: dict[str, str]) -> list[dict]` (all states), `inspect(name: str) -> dict | None`, `create(name: str, body: dict) -> str`, `start(name: str)`, `stop(name: str, timeout: int = 15)`, `remove(name: str)` (never `v=1`), `exec(name: str, cmd: list[str], user: str = "root") -> tuple[int, str]`, `pull(image: str)`; errors raise `DockerError(status: int, message: str)`.
- Produces: `container_spec(recipe: Recipe, screen: str, appid: int, env: Mapping[str, str]) -> tuple[str, dict]` returning the container name `couchdogs-<screen>-<recipe.id>` and the create body.
- Labels on every app container: `couchdogs.screen=<screen>`, `couchdogs.app=<recipe.id>`, `couchdogs.appid=<appid>`, `couchdogs.started=<unix time>`.

- [ ] **Step 1: Write failing tests.** `test_dockerapi.py` runs a fake Docker API on a unix socket in `tmp_path` (same pattern as the fake Wolf in `test_shell_server.py`) and asserts: `create` POSTs `/containers/create?name=...`; `remove` sends `DELETE /containers/<n>` with no `v=` parameter; a 404 on `inspect` returns `None`; a 500 raises `DockerError` carrying the daemon's `message`; `exec` creates then starts the exec and returns its exit code. `test_spec.py` asserts for the ES-DE recipe with `ROMS_DIR`, `BIOS_DIR`, `COUCHDOGS_DATA`, `RENDER_NODE=/dev/dri/renderD128` set:

```python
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
```

Plus `test_spec_rom_systems` (ROM subfolders mapped like `render.build_entry`: `<ROMS_DIR>/<folder>:/ROMs/<system>:ro`, using a `tmp_path` ROM tree and `stack/rom-aliases`) and `test_spec_overlay_mounts` (the cont-init hook, `/couchdogs/overlay`, the ES-DE `startup-app.sh` and the new udev hook from Task 7 under `COUCHDOGS_DIR`).
- [ ] **Step 2: Run them.** Expected: FAIL, modules missing.
- [ ] **Step 3: Implement `dockerapi.py`** on `http.client` over `AF_UNIX` (reuse the `_UnixConnection` idea from `stack/shell/server.py`), API version prefix `/v1.43`, 30 s timeout (create/pull 600 s).
- [ ] **Step 4: Implement `spec.py`.** Env always set: `DISPLAY=:0`, `XDG_RUNTIME_DIR=/run/couchdogs`, `PULSE_SERVER=unix:/run/couchdogs/pulse/native`, `PUID=1000`, `PGID=1000`, `UNAME=retro`, `COUCHDOGS_APPID`, then the recipe env. Mounts (Docker `Mounts`, type volume): `couchdogs-<screen>-x11:/tmp/.X11-unix`, `couchdogs-<screen>-run:/run/couchdogs`, `couchdogs-tools:/opt/couchdogs-tools:ro`. `HostConfig.IpcMode: host` (as Wolf runs apps, so Xwayland's shared memory works), `Tmpfs: {"/run/udev": "mode=755"}`, default bridge network. `Cmd` only when `recipe.command` is non-empty.
- [ ] **Step 5: Run the suite.** Expected: PASS.
- [ ] **Step 6: Commit** `feat(runner): Docker client and container spec from recipes`.

### Task 3: Focus on the screen

**Files:**
- Create: `stack/runner/focus.py`
- Test: `stack/tests/test_focus.py`

**Interfaces:**
- Produces: `@dataclass Window(id: str, machine: str, appid: int | None)`; `SHELL_APPID = 769`; `assign(windows: list[Window], hosts: dict[str, int], starting: int | None) -> dict[str, int]` (pure: which untagged windows get which appid); `class Screen(display: str = ":0", run=subprocess.run)` with `windows() -> list[Window]`, `tag(window_id: str, appid: int)`, `baselayer() -> int | None`, `set_baselayer(appid: int)`, `ready() -> bool` (X socket answers), `focused() -> int | None` (`GAMESCOPE_FOCUSED_APP`).
- `Screen` shells out to `xwininfo -root -children` (top-level ids), `xprop -id W WM_CLIENT_MACHINE STEAM_GAME`, `xprop -id W -f STEAM_GAME 32c -set STEAM_GAME N`, `xprop -root -f GAMESCOPECTRL_BASELAYER_APPID 32co -set GAMESCOPECTRL_BASELAYER_APPID N` (exact forms proven in the focus spike), each with `timeout=5` and `env` without `WAYLAND_DISPLAY`.

- [ ] **Step 1: Write failing tests.**

```python
def test_assign_by_machine():
    w = [focus.Window("0x1", "couchdogs-tv-shell", None), focus.Window("0x2", "couchdogs-tv-es-de", None)]
    assert focus.assign(w, {"couchdogs-tv-shell": 769, "couchdogs-tv-es-de": 1000}, None) == {"0x1": 769, "0x2": 1000}

def test_assign_unknown_machine_goes_to_the_starting_app():
    assert focus.assign([focus.Window("0x3", "", None)], {}, 1001) == {"0x3": 1001}

def test_assign_leaves_tagged_and_ambiguous_alone():
    w = [focus.Window("0x4", "", 1000), focus.Window("0x5", "", None)]
    assert focus.assign(w, {}, None) == {}

def test_screen_parses_xprop():  # fake `run` returning recorded xwininfo/xprop output
    ...  # windows() == [Window("0x400001", "couchdogs-tv-shell", 769), Window("0x600002", "", None)]

def test_reapplies_baselayer():  # fake run: root property missing -> baselayer() is None
    ...
```

- [ ] **Step 2: Run them.** Expected: FAIL, module missing.
- [ ] **Step 3: Implement `focus.py`.** WM_CLIENT_MACHINE is the X11 client's hostname, and the runner sets each container's hostname to its name, so the machine identifies the container; the "starting app" fallback covers clients that do not set it. Write that reason as the module docstring.
- [ ] **Step 4: Run the suite.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(runner): window tagging and baselayer on the screen`.

### Task 4: Runner core

**Files:**
- Create: `stack/runner/runner.py`
- Test: `stack/tests/test_runner.py`

**Interfaces:**
- Consumes: `load_recipes` (1), `Docker`, `container_spec` (2), `Screen`, `assign`, `SHELL_APPID` (3).
- Produces: `class RunnerError(Exception)`; `class Runner(env: Mapping[str, str], docker: Docker, screen: Screen, padd: PaddClient, clock=time.time)` with:
  - `state() -> dict`: `{"apps": [{"id", "title", "icon", "running": bool, "front": bool}, ...], "errors": [recipe error lines]}`; no side effects (the page polls it).
  - `go_home() -> dict`: brings the shell to the front (baselayer 769, `padd.front("tv", "couchdogs-tv-shell", "short")`), returns `state()`.
  - `launch(app_id: str, confirm_stop: bool = False) -> dict`: running -> bring to front; not running -> budget check, then create+start, `{"started": app_id}`; budget short and not confirmed -> `{"needs_stop": [ids, oldest first]}` without changing anything; confirmed -> stop those, then start.
  - `stop(app_id: str) -> dict` (then `padd.forget(container)`); `front() -> str | None`; `reconcile()` (one pass of the 1 s loop: rebuild state from labels, tag new windows, enforce the baselayer, drop exited containers, go Home if the front app is gone).
- `class PaddClient(url: str)` with `front(screen: str, container: str, gesture: str)` and `forget(container: str)`; errors are logged, never raised (the TV must still switch if padd is down).
- Budget: `COUCHDOGS_MEM_BUDGET` (bytes via `parse_size`, default `8g`); a running app counts its recipe `mem_limit`. Appids: next free from 1000 among running containers' `couchdogs.appid` labels. `assign` gets hosts = each app container's hostname -> its appid, plus `couchdogs-tv-shell` -> 769.

- [ ] **Step 1: Write failing tests** with a `FakeDocker` (dict of containers with labels and state) and a `FakeScreen` (windows list, baselayer value):

```python
def test_launch_starts_and_fronts(r):        # create+start called once; baselayer == 1000; padd told container
def test_launch_running_only_fronts(r):      # second launch: no create; baselayer back to 1000
def test_go_home_sets_shell_baselayer(r):    # baselayer 769; padd.front("tv", "couchdogs-tv-shell", "short")
def test_state_has_no_side_effects(r):       # app in front, state() twice -> baselayer still 1000
def test_front_app_exit_returns_home(r):     # container state -> "exited"; reconcile(); baselayer 769; container removed
def test_needs_stop_when_over_budget(r):     # budget 8g, ES-DE 6g running, Plex 4g -> {"needs_stop": ["es-de"]}, nothing stopped
def test_confirmed_stop_then_start(r):       # confirm_stop=True -> stop("couchdogs-tv-es-de", 15), then create plex
def test_app_over_budget_alone(r):           # recipe 10g, budget 8g -> RunnerError("needs 10 GB, budget is 8 GB")
def test_refuses_home_in_use_by_wolf(r):     # a running non-couchdogs container binds .../profile-data/user/WolfES-DE
                                             # -> RunnerError mentioning "already running on another device"
def test_copies_one_never_second_container(r)
def test_recovers_from_labels(r):            # new Runner over existing labelled containers -> front/appids restored
def test_stop_never_removes_volumes(r):      # FakeDocker records remove() calls; none with volumes
```

- [ ] **Step 2: Run them.** Expected: FAIL, module missing.
- [ ] **Step 3: Implement `runner.py`.** Pull the image only when `inspect` of the image fails (one `pull`, then create). A launch holds a lock so two presses cannot start two copies. `starting` (for `assign`) is the appid launched in the last 60 s.
- [ ] **Step 4: Run the suite.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(runner): start, front, home and stop apps within a memory budget`.

### Task 5: Runner HTTP API, Home Assistant control, shell backend switch

**Files:**
- Create: `stack/runner/api.py`
- Modify: `stack/shell/server.py` (add a runner backend beside the Wolf one), `stack/shell/web/shell.js` (needs_stop prompt, errors line)
- Test: `stack/tests/test_runner_api.py`, `stack/tests/test_shell_server.py`

**Interfaces:**
- Consumes: `Runner` (4).
- Produces: internal API on `0.0.0.0:8980` inside the compose network (not published): `GET /home` (`state()`), `POST /launch {"app_id", "confirm_stop"?}`, `POST /stop {"app_id"}`, `POST /home` (`go_home()`). Control API (ADR 0006 semantics, same token rules and 401 behaviour as `stack/tv/supervisor.py:serve_control`, `TV_CONTROL_TOKEN` at least 16 chars, published on `TV_CONTROL_PORT`): `GET /status` -> `{"front", "apps_running", "screen": "up|down"}`, `POST /restart` (restart `couchdogs-screen-tv-1`, 202), `POST /home`, `POST /stop-front`.
- `server.py`: `RunnerShell(env)` with the same `home()` (maps to `GET /home`), `launch(app_id)`, `stop(app_id)` as `Shell`, chosen when `SHELL_BACKEND=runner` (`RUNNER_URL`, default `http://runner:8980`); `launch` passes `confirm_stop` from the page body.

- [ ] **Step 1: Write failing tests:** control with no token -> not listening; wrong token -> 401 and the log line has no token; `POST /restart` calls `docker.restart`; `/launch` maps `RunnerError` to 400 `{"error": msg}`; `RunnerShell.launch("2")` POSTs `/launch` and returns `needs_stop` unchanged; `SHELL_BACKEND` unset keeps the Wolf `Shell` (existing tests still pass).
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement** `api.py` (`ThreadingHTTPServer`, a reconcile thread calling `runner.reconcile()` every 1 s, `main()` reading env) and the backend switch. Add `restart(name)` to `Docker`. Page: on `needs_stop`, show "Close <titles> to make room? A yes, B no" and resend with `confirm_stop: true` on A.
- [ ] **Step 4: Run the suite.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(runner): HTTP API, Home Assistant control, shell talks to the runner`.

### Task 6: padd routing logic

**Files:**
- Create: `stack/padd/router.py`
- Test: `stack/tests/test_padd_router.py`

**Interfaces:**
- Produces: `@dataclass PadState(buttons: int = 0, lt: int = 0, rt: int = 0, ls: tuple[int, int] = (0, 0), rs: tuple[int, int] = (0, 0))`; `class Router(make_pad, inject, remove, go_home, clock=time.monotonic)` where `make_pad(container: str, player: int) -> VirtualPad`, `inject(container: str, pad: VirtualPad)`, `remove(container: str, pad: VirtualPad)`, `go_home(screen: str)`; methods `set_front(screen: str, container: str, gesture: str)`, `real_added(path: str) -> int` (player number), `real_removed(path: str)`, `update(path: str, state: PadState)`.
- `VirtualPad` protocol (Task 7 implements it on inputtino): `set(state: PadState)`, `nodes() -> list[str]`, `close()`.
- Rules: one virtual pad per (player, container), made and injected the first time that player's input goes to that container; on `set_front` every pad of the previous container gets `PadState()` (all released) before routing moves; Guide (`HOME` bit) short press (< 0.5 s, released) with gesture `short`, or held >= 1 s with gesture `long`, calls `go_home` and is not passed to the app; with gesture `long` a short Guide press is passed through. Players numbered from 1 in connection order, numbers reused after unplug. When a container goes away (`set_front` to another and the runner later says it stopped: `forget(container)`), its pads are closed.

- [ ] **Step 1: Write failing tests** with fake pads that record every `set`:

```python
def test_input_goes_only_to_front()
def test_switch_releases_previous_pad():   # A held in es-de, set_front(shell) -> es-de pad's last state == PadState()
def test_unplug_releases()                 # real_removed while A held -> front pad's last state == PadState()
def test_short_guide_goes_home_not_to_app()
def test_long_gesture_passes_short_guide()  # gesture "long": short tap reaches the app; 1 s hold goes home
def test_pad_injected_once_per_container()
def test_forget_closes_pads()
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement `router.py`** (pure logic, no devices; a lock around state since evdev readers run per pad thread).
- [ ] **Step 4: Run the suite.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(padd): route each player to the app in front, Guide goes Home`.

### Task 7: padd devices, hot-plug, image

**Files:**
- Create: `stack/padd/padd.py`, `stack/padd/hotplug.py`, `stack/padd/Dockerfile`, `stack/overlays/cont-init/40-couchdogs-udev.sh`
- Test: `stack/tests/test_padd_hotplug.py`, `stack/tests/test_padd_evdev.py`

**Interfaces:**
- Consumes: `Router`, `PadState`, `VirtualPad` (6); runner calls `POST /front {"screen", "container", "gesture"}` and `POST /forget {"container"}` on padd (`0.0.0.0:8990` in the compose network).
- Produces: `udev_events(node: str, major: int, minor: int, syspath: str, action: str) -> list[dict[str, str]]` and `hwdb_entry(...) -> str` ported from Wolf `src/core/src/platforms/linux/uinput/joypad.cpp` and `src/moonlight-server/runners/docker.cpp` (MIT, Wolf `dfbcda0`, header credit); `plug_cmd(event: dict) -> str` and `unplug_cmd(event: dict) -> str` producing exactly Wolf's shell forms (`mkdir -p /dev/input && mknod {DEVNAME} c {MAJOR} {MINOR} && chmod 777 {DEVNAME} && /opt/couchdogs-tools/fake-udev -m {b64}`, and `... -m {b64} && rm {DEVNAME}`); `read_state(device) -> PadState` mapping the Linux gamepad codes (`BTN_SOUTH/EAST/NORTH/WEST`, `BTN_TL/TR`, `BTN_SELECT/START/MODE`, `BTN_THUMBL/R`, `ABS_X/Y/RX/RY`, triggers from `ABS_Z/RZ` or `ABS_BRAKE/GAS`, d-pad from `ABS_HAT0X/Y`) scaled by each axis's `absinfo` to inputtino's ranges.
- Real pad discovery: poll `/dev/input/event*` every 1 s; take a device when it has `BTN_SOUTH` and its `/sys/class/input/eventN/device` path is not under `/devices/virtual/` (skips our own and Wolf's uinput pads); `grab()` it (EVIOCGRAB).

- [ ] **Step 1: Write failing tests:** `plug_cmd` for `/dev/input/event21`, 13, 85 equals Wolf's string with the base64 of `ACTION=add\0DEVNAME=...` in Wolf's key order; `udev_events` contains `ID_INPUT_JOYSTICK=1` and `SUBSYSTEM=input`; `read_state` with a fake device (`absinfo` 0..255 triggers, -32768..32767 sticks, hat -1/1) gives the expected `PadState`; a virtual sysfs path is skipped.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement** `hotplug.py`, `padd.py` (`XBoxOneJoypad()` from the inputtino bindings with its default definition; rumble callback forwards to the real pad with `EV_FF` when the device supports it, otherwise ignored), and `40-couchdogs-udev.sh` (sourced cont-init hook: `mkdir -p /run/udev/data && touch /run/udev/control && chmod -R 777 /run/udev`, so libudev in the app sees fake-udev's events, as Wolf's `udev` folder does).
- [ ] **Step 4: Write `stack/padd/Dockerfile`:** stage 1 copies `/usr/bin/fake-udev` (check the path with `docker run --rm --entrypoint sh <wolf digest> -c 'command -v fake-udev'`) from the pinned Wolf image; stage 2 pinned `python:3.13-slim` digest, builds inputtino's Python bindings from git `d28ec79` (`pip wheel ./bindings/python`, needs `cmake g++ libevdev-dev`), installs `evdev`; on start `padd.py` copies fake-udev into the `couchdogs-tools` volume.
- [ ] **Step 5: Run the suite.** Expected: PASS. Then on the dev machine (no `/dev/uinput` in the Paseo container: skip, say so in the ledger) or the host in Task 10: `XBoxOneJoypad().nodes()` lists one `/dev/input/eventN`.
- [ ] **Step 6: Commit** `feat(padd): grab real pads, inputtino virtual pads, Wolf-style hot-plug`.

### Task 8: Own base image, screen image, app images

**Files:**
- Create: `stack/images/base/Dockerfile`, `stack/images/base/entrypoint.sh`, `stack/images/screen/Dockerfile`, `stack/images/es-de/Dockerfile`, `stack/images/es-de/start.sh`, `stack/images/plex/Dockerfile`, `stack/images/plex/start.sh`, `stack/images/README.md` (build order, what each holds, credits)
- Modify: `stack/compose.yml` (image-only build services like `shell-image`: `base-image`, `screen-image`, `es-de-image`, `plex-image`, each `mem_limit: 64m`), `README.md` credits
- Test: `stack/tests/test_images.py`

**Interfaces:**
- Consumes: recipe image names from Task 1 (`couchdogs-es-de:local`, `couchdogs-plex:local`); `stack/overlays/cont-init/*.sh` hooks (ADR 0005) and the udev hook from Task 7, run by the base entrypoint.
- Produces: `couchdogs-base:local`: Fedora pinned by digest (the release of the pinned Firefox image, whose Gamescope 3.16 passed on the TV; read it with `cat /etc/fedora-release` in that image), user `retro` uid/gid 1000 home `/home/retro`, Mesa (GL, EGL, Vulkan, VA; NVIDIA userspace comes from the NVIDIA container toolkit at run time, not the image), `pipewire-libs` + `pulseaudio-libs` + `alsa-plugins-pulseaudio`, X11 client libs, `/usr/local/bin/couchdogs-entry` as `ENTRYPOINT`: as root, source every `/etc/cont-init.d/*.sh` in order, then drop to `retro` (`setpriv --reuid=1000 --regid=1000 --init-groups`) and exec `CMD`. The entrypoint model is Wildlife's base (MIT, credit in the file header and `stack/images/README.md`), rewritten for Fedora, no gosu.
- `couchdogs-screen:local`: base + `gamescope pipewire wireplumber pipewire-pulseaudio pipewire-alsa xprop xwininfo`; runs as root (DRM master), no drop.
- `couchdogs-es-de:local`: base + ES-DE AppImage (version pinned, sha256 checked, extracted with `--appimage-extract` because AppImages fail under Gamescope, see `AGENTS.local.md` lesson) + the emulators the owner's profile uses: take the list from the Wildlife ES-DE Dockerfile at a pinned commit and keep those with a config folder in the profile (`Dolphin`, `PCSX2`, `Cemu`, RetroArch cores); each pinned by version. `start.sh` execs ES-DE with `--no-splash` as an X11 client of `DISPLAY`.
- The shell keeps `couchdogs-shell:local` (Firefox image base) in M5: the `tv` profile, our rollback, runs it through Wolf. It moves onto the own base when the `tv` profile goes (M6).
- `couchdogs-plex:local`: base + `flatpak` + `flatpak install --system flathub tv.plex.PlexHTPC` at a pinned commit (`flatpak update --commit=`), `chmod u+s /usr/bin/bwrap` (Wildlife's method, credited); `start.sh` runs `flatpak run tv.plex.PlexHTPC` full screen (`--tv`).

- [ ] **Step 1: Write failing tests** in `test_images.py` (static checks, no Docker): every `FROM` in `stack/images/*/Dockerfile` is `couchdogs-base:local` except the base, whose `FROM` has `@sha256:`; no `games-on-whales` or `kodi` string in `stack/images/` or `stack/recipes/` except in comments that credit; each recipe image `couchdogs-<x>:local` has a `stack/images/<x>/Dockerfile`; every download (`curl`/`wget` line) is followed by a `sha256sum -c`; `entrypoint.sh` with `DRY=1` and a fake `cont-init.d` in `tmp_path` prints the hooks in order and then `setpriv --reuid=1000`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement** the Dockerfiles and scripts; shellcheck the scripts. Build locally only what the Paseo container can (it has no Docker daemon: say so in the ledger); real builds happen on the host in Task 10 with the capped builder.
- [ ] **Step 4: Run the suite.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(images): own base image, screen, ES-DE and Plex HTPC images`.

### Task 9: Screen, shell service, compose profiles, setup, docs

**Files:**
- Create: `stack/screen/entry.sh`, `stack/shell/screen-entry.sh`, `stack/runner/Dockerfile`
- Modify: `stack/shell/kiosk/Dockerfile` (final stage: `xprop xwininfo xdotool` only; PipeWire lives in the screen image), `stack/compose.yml`, `stack/.env.example`, `couchdogs` (setup writes `COMPOSE_PROFILES=tv`, `COUCHDOGS_MEM_BUDGET`), `docs/architecture.md`, `docs/roadmap.md`, `README.md` (credits: inputtino, Wolf's hot-plug code)
- Test: `stack/tests/test_compose.py`, `stack/tests/test_screen_entry.py`, `stack/tests/test_setup.py`

**Interfaces:**
- Consumes: everything above. Volumes: `couchdogs-tv-x11`, `couchdogs-tv-run`, `couchdogs-tools` (fixed names via `name:` so the runner's Docker mounts find them).
- `screen-tv` (`couchdogs-screen:local` from Task 8, profile `screen`, `mem_limit: 1g`, `ipc: host`, `cap_add: [SYS_NICE]`, devices `DRI_CARD`, `RENDER_NODE`, `/dev/snd`, `/run/udev:ro`, `restart: unless-stopped`, `init: true`): `entry.sh` starts `pipewire`, `wireplumber`, `pipewire-pulse` with `XDG_RUNTIME_DIR=/run/couchdogs` (socket dir mode 0777: apps run as uid 1000 in other containers), sets the default sink to the HDMI sink of `SOUND_CARD` (or `SCREEN_AUDIO_SINK` if set), then `exec gamescope --backend drm -O "$connector" -e -W/-H/-w/-h from TV_RESOLUTION -r "$TV_FPS" -- sleep infinity`; connector name from `/sys/class/drm/<card>-*/status == connected` (card from `DRI_CARD`), `TV_KMS_CONNECTOR_NAME` overrides. `DRY=1` prints the commands instead (test hook).
- `shell` (`couchdogs-shell:local`, profile `screen`, `mem_limit: ${SHELL_MEM_LIMIT:-2g}`, hostname `couchdogs-tv-shell`, `ipc: host`, render node only, `device_cgroup_rules: ["c 13:* rmw"]` and `couchdogs-tools` so padd can hot-plug the shell's own virtual pad, `tmpfs: /run/udev`): `screen-entry.sh` runs the udev hook, `server.py` with `SHELL_BACKEND=runner`, waits for `/tmp/.X11-unix/X0`, then the kiosk loop from `stack/overlays/shell/startup-app.sh` with `DISPLAY=:0` and no `WAYLAND_DISPLAY`.
- `runner` (`stack/runner/Dockerfile`: pinned `python:3.13-slim` + `x11-utils xdotool` + PyYAML, copies `runner/`, `wolf-config/render.py`, `wolf-config/roms.py`; profile `screen`, `mem_limit: 256m`, docker socket, `couchdogs-tv-x11`, `${COUCHDOGS_DIR}/recipes` read-only, `ROMS_DIR` read-only at `/roms` for listing, ports `${TV_CONTROL_PORT:-8960}:8960`). `padd` (profile `screen`, `mem_limit: 256m`, `/dev/input` bind, `/dev/uinput`, `device_cgroup_rules: ["c 13:* rmw"]`, docker socket, `couchdogs-tools`). `tv` gets `profiles: [tv]`; `wolf`, `wolf-config`, `shell-image` get none (always on).

- [ ] **Step 1: Write failing tests:** `test_compose`: every service has `mem_limit == memswap_limit`; `tv` only in profile `tv`; `screen-tv`, `shell`, `runner`, `padd` only in `screen`; no service in both. `test_screen_entry` (`DRY=1`, fake sysfs in `tmp_path` with `card1-DP-1` disconnected and `card1-HDMI-A-2` connected, `DRI_CARD=/dev/dri/card1`, `TV_RESOLUTION=1920x1080`): output contains `gamescope --backend drm -O HDMI-A-2 -e -W 1920 -H 1080 -w 1920 -h 1080 -r 60`, and `WLR_LIBINPUT_NO_DEVICES=1`. `test_setup`: written `.env` has `COMPOSE_PROFILES=tv`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement** the files above; shellcheck every new script.
- [ ] **Step 4: Docs.** `docs/architecture.md`: the screen stack and the profile switch (switch: set `COMPOSE_PROFILES=screen` or `tv`, then stop the running side by name (`docker compose stop tv`, or `docker compose stop screen-tv shell runner padd`; a profile-wide stop also stops Wolf) and `docker compose up -d`). `docs/roadmap.md` M5 status. `stack/.env.example`: `COMPOSE_PROFILES`, `COUCHDOGS_MEM_BUDGET`, `MEDIA_DIR`, `SCREEN_AUDIO_SINK`, `TV_KMS_CONNECTOR_NAME`, each with a one-line comment.
- [ ] **Step 5: Run the suite and the host-detail grep.** Expected: PASS, grep prints nothing.
- [ ] **Step 6: Commit** `feat: screen-tv, shell, runner and padd as a compose profile` and push.

### Task 10: Roll out and verify on the TV

**Files:**
- Create (outside the repo): `~/.tmp/couchdogs/m5-rollout.sh` (DRY=1 default), `~/.tmp/couchdogs/m5-check.sh`
- Modify: `AGENTS.local.md`, `local/tv-checks.md`, `docs/roadmap.md`

- [ ] **Step 1: Host prep (no TV change):** back up `stack/.env` (`.env.before-m5`); add `COMPOSE_PROFILES=tv` (without it the new archive would start no TV service at all); roll out the archive (`couchdogs.before-m5` backup, `.couchdogs-commit`); build `couchdogs-base`, `couchdogs-screen`, `couchdogs-es-de`, `couchdogs-plex` and `couchdogs-shell` with the capped builder (`couchdogs-builder`, in that order); `docker compose --profile screen build runner padd`. Expected: `docker compose ps` unchanged, TV still on the Servo shell over Wolf.
- [ ] **Step 2: Switch:** `COMPOSE_PROFILES=screen`, stop `tv`, `up -d`. Expected within 60 s: shell on the TV, `GAMESCOPE_FOCUSED_APP` 769, `docker stats` caps visible.
- [ ] **Step 3: Checks on the TV (owner watches):** pad moves the shell; A on EmulationStation starts ES-DE in front; a GameCube game with the pad (Dolphin mapping unchanged); Guide goes Home with ES-DE still running; A on EmulationStation brings it back where it was; Plex HTPC starts, plays a video with sound on the TV; ES-DE "Quit" returns to the shell; pad unplug/replug mid-game. Record memory (screen, shell, runner, padd, each app) and Gamescope startup CPU (`top -H` for spec Open 4).
- [ ] **Step 4: Also check from the host:** handheld connects to Wolf and gets its own Wolf UI while the TV runs the screen (Wolf unaffected); with the handheld running ES-DE, the TV's EmulationStation shows the refusal message.
- [ ] **Step 5: Record** results in `AGENTS.local.md` (what passed, what did not, rollback line: `COMPOSE_PROFILES=tv`, stop the screen services, `up -d`), add untested items to `local/tv-checks.md`, update `docs/roadmap.md` (no host details), commit and push after the grep.
