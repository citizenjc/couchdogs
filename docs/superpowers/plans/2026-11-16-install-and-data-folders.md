# Install folder, prebuilt images and data folders Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Couchdogs installs into any folder holding `compose.yml`, `.env`, `couchdogs`, `data/` and `library/`, runs on images pulled from GitHub's registry, and keeps everything it writes under one `DATA_DIR`.

**Architecture:** Every file a container used to bind from the repo on the host (`COUCHDOGS_DIR`) is baked into the image that runs it, so an install folder needs no clone. Runtime services name `${IMAGE_PREFIX}couchdogs-<x>:${IMAGE_TAG}` (registry by default, `couchdogs-<x>:local` for a clone); the image builds move to `compose.build.yml`. The runner mounts `DATA_DIR/apps` and `DATA_DIR/runner`, the server `DATA_DIR/server`; library folders resolve as `<NAME>_DIR` or `LIBRARY_DIR/<name>`.

**Tech Stack:** Docker Compose v2 (nested `${A:-${B}/x}` interpolation), Python 3.13 stdlib + PyYAML (runner), bash (`couchdogs`, `install.sh`), GitHub Actions + `docker/build-push-action`, pytest in `stack/tests`.

**Spec:** `docs/superpowers/specs/2026-11-16-data-folders-design.md`

## Global Constraints

- Layout: `DATA_DIR/apps/<app id>/`, `DATA_DIR/server/` (0700), `DATA_DIR/runner/` (`settings.json`, `household.json`); `LIBRARY_DIR/{roms,bios,media,games}`.
- Defaults `./data` and `./library` beside the compose file; setup writes them to `.env` as absolute paths.
- Overrides: `ROMS_DIR`, `BIOS_DIR`, `MEDIA_DIR`, `GAMES_DIR`; unset means `LIBRARY_DIR/<name>`. `COUCHDOGS_DATA` and `COUCHDOGS_DIR` go away.
- App ids: `es-de`, `plex`, `jellyfin`, `steam`, `vacuumtube`. Recipe `home:` and runner `_home_in_use` go, with their Wolf-path tests (no Wolf fallback).
- `/state/docker` (DOCKER_CONFIG) is not data: it moves to volume `couchdogs-runner-cache`. Runtime socket volumes (`tv-x11`, `tv-run`, `screens`, `padd-sock`, `pair-sock`, `tools`) stay volumes.
- Docker never creates our folders. Setup creates `DATA_DIR/{apps,server,runner}` and missing library subfolders (with OK); the runner creates `apps/<id>` owned 1000:1000; a container whose folder is missing exits with a message naming it.
- `WOLF_DIR` optional; compose mounts `${WOLF_DIR:-./wolf-none}/cfg` read-only at `/wolf-cfg`; the existing done-marker (`cert.pem`) stops a re-import.
- `./couchdogs import-wolf <wolf data folder>`: DRY by default (`DRY=0` acts), copies only, refuses while an app runs, skips a non-empty target and names it, lists other Wolf profiles as "not copied, no Couchdogs app", prints files and bytes per folder (source and copy). Mapping: `WolfES-DE` -> `es-de`, `WolfSteam` -> `steam` (Wolf's default config names, checked in its source).
- Registry: `ghcr.io/citizenjc/couchdogs-<x>`, tagged `<version>` and `latest` per release tag `v*`.
- Every container keeps a memory limit. Shell: bash, `set -euo pipefail`, shellcheck clean (`uv run --no-project -q --with shellcheck-py shellcheck`). No em dashes in docs. No host details in tracked files. Never log a key, cert, PIN or password.
- Commits: no Claude attribution lines. Docs move in the same commit as the code they describe.

## Calls this plan makes (beyond the spec; mine, Proposed)

- **Files baked into images, `COUCHDOGS_DIR` removed.** Prebuilt images mean no repo on the host, yet today the runner, screens, shell, web and every app bind files from `$COUCHDOGS_DIR`. Each file moves into the image that runs it (Task 1). A clone rebuilds an image to change one of them.
- **Image names** come from two settings: `IMAGE_PREFIX` (default `ghcr.io/citizenjc/`, empty in a clone) and `IMAGE_TAG` (default `latest`, `local` in a clone). Store apps (`es-de`, `plex`, `jellyfin`, `steam`, `vacuumtube`) keep building on the host as `couchdogs-<id>:local` (their own design later).
- **Published images:** base, screen, viewer, shell, runner, padd, server. es-de's overlay moves into the es-de image.
- **Steam games:** `games` mounts optional, read-write, at `/home/retro/.local/share/Steam/steamapps` (Steam's default library), so games land there with no Steam setting.
- **ADR 0024** records the layout and these calls as Proposed.

## Review Focus

1. A library path with a space (`/srv/my library`): setup quotes nothing into `.env` wrongly and binds still work. Test in Task 5 (setup writes the path verbatim; compose reads it) and Task 3 (spec bind string carries the space).
2. `LIBRARY_DIR` unset and `ROMS_DIR` set (an old-style `.env`): the runner resolves every folder it can and an optional mount with neither set is skipped, not an error. Test in Task 3.
3. A `roms/<system>` symlink that is relative (`../../elsewhere/psx`) or dangling: relative resolves against the link's folder on the host; dangling is skipped with one log line. Test in Task 3.
4. `import-wolf` run twice: the second run copies nothing, names every skipped target, and exits 0. Test in Task 6.
5. Setup rerun on an install that already has `DATA_DIR` with pairing: it keeps the value (never re-defaults to `./data`). Test in Task 5.

---

### Task 1: Bake stack files into images, drop COUCHDOGS_DIR

**Files:**
- Move: `stack/screen/entry.sh` -> `stack/images/screen/entry.sh`; `stack/overlays/cont-init/40-couchdogs-udev.sh` -> `stack/images/base/40-couchdogs-udev.sh`; `stack/overlays/cont-init/50-couchdogs.sh` and `stack/overlays/dolphin-emu/` -> `stack/images/es-de/overlay/`
- Modify: `stack/images/{base,screen,es-de}/Dockerfile`, `stack/shell/kiosk/Dockerfile` (context becomes `./shell`), `stack/runner/Dockerfile`, `stack/runner/spec.py:127-138`, `stack/runner/screens.py:885-1020`, `stack/runner/recipes.py` (drop `overlay`), `stack/recipes/es-de.yaml`, `stack/compose.yml` (shell, screen-tv, web, runner volumes), `stack/.env.example`, `stack/images/README.md`
- Test: `stack/tests/test_spec.py`, `test_runner_screens.py`, `test_compose.py`, `test_images.py`, `test_hook.py`, `test_screen_entry.py`

**Interfaces:**
- Produces: in-image paths `/usr/local/bin/couchdogs-screen` (screen), `/couchdogs/shell` + `/etc/cont-init.d/40-couchdogs-udev.sh` (shell), `/etc/cont-init.d/40-couchdogs-udev.sh` (base, so every app), `/etc/cont-init.d/50-couchdogs.sh` + `/couchdogs/overlay` (es-de), `/couchdogs/{recipes,images,rom-aliases,web,shell}` (runner). `container_spec` and the screen/shell create bodies carry no bind from the stack folder.

- [ ] **Step 1: Write failing tests**
  - `test_spec.py::test_spec_binds_nothing_from_the_stack`: `container_spec` for every recipe with an env lacking `COUCHDOGS_DIR` returns, no `Binds` entry contains `overlays` or `cont-init`.
  - `test_runner_screens.py::test_screen_and_shell_bodies_have_no_stack_binds`: the device screen and shell create bodies need no `COUCHDOGS_DIR` and bind no `entry.sh` / `shell`.
  - `test_compose.py::test_no_service_binds_repo_files`: no service volume starts with `./` or contains `COUCHDOGS_DIR`; `COUCHDOGS_DIR` absent from `.env.example`.
  - `test_images.py::test_files_baked_in`: base Dockerfile COPYs `40-couchdogs-udev.sh` to `/etc/cont-init.d/`; screen COPYs `entry.sh` to `/usr/local/bin/couchdogs-screen`; es-de COPYs `overlay/`; runner COPYs `recipes`, `images`, `web`, `shell`; shell kiosk COPYs the web code and the udev hook.
  - `test_recipes.py`: a recipe with `overlay:` is rejected as an unknown key.
- [ ] **Step 2: Run** `cd stack && uv run --no-project -q --with pytest --with pyyaml pytest tests -q -x -k "stack_binds or repo_files or baked_in or overlay"`. Expected: FAIL.
- [ ] **Step 3: Implement.** `git mv` the files; update Dockerfile COPYs (shell build context `./shell`, dockerfile `kiosk/Dockerfile`, the udev hook reached through an `additional_contexts` entry `hooks: ./images/base`); delete the binds and `_stack()`; update `test_hook.py` / `test_screen_entry.py` paths. Point compose's shell, screen-tv, web and runner at baked paths (runner env `RECIPES_DIR=/couchdogs/recipes`, `IMAGES_DIR=/couchdogs/images` unchanged). Update `stack/images/README.md` build commands.
- [ ] **Step 4: Run the whole suite** `cd stack && uv run --no-project -q --with pytest --with pyyaml pytest tests -q`. Expected: all pass (the known `test_web` parallel-tries flake may need a rerun alone).
- [ ] **Step 5: Commit** `Bake stack files into images: an install needs no clone`.

### Task 2: Image names from IMAGE_PREFIX/IMAGE_TAG, builds in compose.build.yml

**Files:**
- Create: `stack/compose.build.yml` (the `*-image` services, moved), `stack/runner/images.py`
- Modify: `stack/compose.yml`, `stack/compose.nvidia.yml` if it names images, `stack/runner/screens.py:59-60`, `stack/runner/viewer.py:14`, `stack/runner/install.py:53`, `stack/.env.example`, `stack/images/README.md`
- Test: `stack/tests/test_compose.py`, new `stack/tests/test_image_names.py`

**Interfaces:**
- Produces: `images.core_image(name: str, env: Mapping[str, str]) -> str` = `f"{env.get('IMAGE_PREFIX', 'ghcr.io/citizenjc/')}couchdogs-{name}:{env.get('IMAGE_TAG') or 'latest'}"` (prefix: unset means default, empty means local). Used for `screen`, `shell`, `viewer`; `install.py`'s base context becomes `core_image("base", env)`.
- Compose runtime services: `image: ${IMAGE_PREFIX-ghcr.io/citizenjc/}couchdogs-<x>:${IMAGE_TAG:-latest}`, no `pull_policy` (default). A `viewer` service holds the viewer image so `docker compose pull` fetches it: `entrypoint: ["true"]`, `restart: "no"`, 64m cap. compose.build.yml tags `couchdogs-<x>:local`.

- [ ] **Step 1: Write failing tests**
  - `test_image_names.py`: `core_image("screen", {})` == `"ghcr.io/citizenjc/couchdogs-screen:latest"`; `{"IMAGE_PREFIX": "", "IMAGE_TAG": "local"}` gives `"couchdogs-screen:local"`; `{"IMAGE_TAG": "1.2.0"}` gives `"ghcr.io/citizenjc/couchdogs-screen:1.2.0"`.
  - `test_compose.py::test_runtime_images_follow_prefix_and_tag`: every service in compose.yml with an `image` uses `${IMAGE_PREFIX-ghcr.io/citizenjc/}couchdogs-` and `${IMAGE_TAG:-latest}`; none has `build` or `pull_policy: never`; `viewer` exists. `test_build_services_in_build_file`: compose.build.yml has every former `*-image` service with `profiles: [build]` and a `:local` tag. Move the existing `test_shell_image_built_by_compose` to read compose.build.yml.
- [ ] **Step 2: Run** the two test files. Expected: FAIL.
- [ ] **Step 3: Implement** the module, compose edits and runner call sites (screens, viewer, install take `env`). `.env.example` documents both values and the clone values (`IMAGE_PREFIX=` and `IMAGE_TAG=local`, `COMPOSE_FILE=compose.yml:compose.build.yml`).
- [ ] **Step 4: Run the whole suite.** Expected: pass.
- [ ] **Step 5: Commit** `Name images by prefix and tag; builds move to compose.build.yml`.

### Task 3: Runner data folders and library resolution

**Files:**
- Modify: `stack/runner/recipes.py:24,35,81,258-277,315-323`, `stack/runner/spec.py:100-130`, `stack/runner/runner.py:558-568,626-632`, every `stack/recipes/*.yaml` (drop `home:`; steam gets the `games` mount)
- Test: `stack/tests/test_recipes.py`, `test_spec.py`, `test_runner.py`

**Interfaces:**
- Produces: `folder_path(folder, env) -> str` returns `env[<NAME>_DIR]` or `env["LIBRARY_DIR"]/<folder>`, `RecipeError` naming both settings when neither is set. `spec.app_home(app_id: str, env) -> str` = `<DATA_DIR>/apps/<app_id>` (host path; `RecipeError` "set DATA_DIR" when unset). `Runner._ensure_home(app_id: str) -> None` creates `/couchdogs/apps/<app_id>` (the runner's mount of `DATA_DIR/apps`) owned 1000:1000 mode 0755 when missing, before the create.
- Every recipe binds `app_home(id)` at `/home/retro` rw. Steam: `{folder: games, target: /home/retro/.local/share/Steam/steamapps, optional: true}`.
- Per-system symlinks: `_system_binds` binds `os.path.realpath` of a symlinked `roms/<folder>` as seen through `/roms` (the listing mount), mapped back to a host path when the target is inside the roms folder, or the link's absolute target (relative targets resolved against the link's host folder) when outside; a dangling link is skipped with one `runner:` log line.

- [ ] **Step 1: Write failing tests**
  - `test_recipes.py::test_folder_falls_back_to_library`: `folder_path("roms", {"LIBRARY_DIR": "/lib"})` == `"/lib/roms"`; override wins: `{"LIBRARY_DIR": "/lib", "ROMS_DIR": "/r"}` -> `"/r"`; neither -> RecipeError mentioning `ROMS_DIR` and `LIBRARY_DIR`; `"/srv/my library"` keeps the space. `test_home_key_rejected`: `home:` is an unknown key.
  - `test_spec.py::test_app_home_under_data_dir`: es-de spec binds `/data/apps/es-de:/home/retro:rw` with `DATA_DIR=/data`; no `DATA_DIR` -> RecipeError naming it. `test_optional_mount_skipped_without_library`: plex with no `MEDIA_DIR` and no `LIBRARY_DIR` has no `/media` bind. `test_steam_games_mount`. `test_symlinked_system_binds_target` (relative, absolute and dangling cases, using a tmp `/roms` stand-in).
  - `test_runner.py::test_launch_creates_app_home`: launching an app whose folder is missing creates it with uid/gid 1000 (monkeypatch `os.chown`, assert the call) and mode 0755; existing folder untouched. Delete the `_home_in_use` tests.
- [ ] **Step 2: Run** those files. Expected: FAIL.
- [ ] **Step 3: Implement.** Remove `home`, `HOME_RE`, `_home_in_use` and its call; update the comments at `recipes.py:24` and `steam.yaml` (games now in `LIBRARY_DIR/games`).
- [ ] **Step 4: Run the whole suite.** Expected: pass.
- [ ] **Step 5: Commit** `Runner: app homes in DATA_DIR/apps, library folders under LIBRARY_DIR`.

### Task 4: Compose state binds and server/runner state folders

**Files:**
- Modify: `stack/compose.yml` (server 158-176, runner 247-300, volumes 349-375), `stack/server/entry.sh`, `stack/runner/install.py:47-131`, `stack/runner/settings.py:8`, `stack/runner/household.py:8`, `stack/.env.example`, `docs/architecture.md`
- Test: `stack/tests/test_compose.py`, `test_server_entry.py`, `test_install.py`

**Interfaces:**
- Consumes: Task 3's runner mount path `/couchdogs/apps`.
- Produces: server binds `${DATA_DIR:?run ./couchdogs setup}/server:/var/lib/couchdogs-server` and `${WOLF_DIR:-./wolf-none}/cfg:/wolf-cfg:ro`. Runner binds `${DATA_DIR:?...}/runner:/state`, `${DATA_DIR:?...}/apps:/couchdogs/apps`, `${ROMS_DIR:-${LIBRARY_DIR:?run ./couchdogs setup}/roms}:/roms:ro`, volume `runner-cache` (name `couchdogs-runner-cache`) at `/cache`; env `DOCKER_CONFIG=/cache/docker`, `CACHE_DIR=/cache`. `install.py` puts `base-oci` and `base-oci.source` under `CACHE_DIR` (default `/cache`). Volumes `server-state` and `runner-state` removed from compose.
- `entry.sh`: exits 1 with `couchdogs-server: <dir> is missing; run ./couchdogs setup` when `STATE_DIR` does not exist, then `chmod 0700` it. The runner exits with a message naming `DATA_DIR/runner` or `DATA_DIR/apps` when either mount point is not a directory.

- [ ] **Step 1: Write failing tests**
  - `test_compose.py::test_state_lives_in_data_dir`: the binds above exist verbatim; no `server-state`/`runner-state`; `COUCHDOGS_DATA` absent from compose and `.env.example`; `runner-cache` named `couchdogs-runner-cache`.
  - `test_server_entry.py::test_missing_state_dir_exits`: entry with `STATE_DIR` pointing at a missing tmp path exits 1 and prints the folder; `test_state_dir_made_private`: an existing 0755 dir ends 0700.
  - `test_install.py::test_base_oci_under_cache_dir`.
- [ ] **Step 2: Run** those files. Expected: FAIL.
- [ ] **Step 3: Implement**, plus the docstrings in settings.py/household.py and the architecture rows for the volumes.
- [ ] **Step 4: Run the whole suite** and `docker compose -f stack/compose.yml config -q` with a throwaway env (`DATA_DIR=/x LIBRARY_DIR=/y RENDER_NODE=/dev/null DRI_CARD=/dev/null SOUND_CARD=0`). Expected: pass, config prints nothing.
- [ ] **Step 5: Commit** `State in DATA_DIR: pairing and runner settings are plain folders`.

### Task 5: Setup writes DATA_DIR and LIBRARY_DIR

**Files:**
- Modify: `couchdogs` (whole `setup`, header comment, `pair`, `password`), `stack/.env.example`
- Test: `stack/tests/test_setup.py`, `test_pair_cli.py`, `test_password_cli.py`

**Interfaces:**
- The script finds its compose folder: `HERE=<script dir>`; `COMPOSE_DIR=$HERE` when `$HERE/compose.yml` exists, else `$HERE/stack` (a clone). `ENV_FILE=$COMPOSE_DIR/.env`. `pair`/`password` use `-f $COMPOSE_DIR/compose.yml`.
- Asks "Couchdogs data folder [<COMPOSE_DIR>/data]: " and "Library folder [<COMPOSE_DIR>/library]: " (env `DATA_DIR`/`LIBRARY_DIR` or a kept `.env` value skip the question; `ASSUME_YES=1` takes defaults). Paths made absolute without requiring them to exist yet.
- Prints one line per library folder: `roms -> <path> (missing)` / `(found)`, plus ` (set by ROMS_DIR)` for an override from the environment or the kept `.env`. Override lines are written only when set.
- After the write OK: creates `DATA_DIR/{apps,server,runner}` (server 0700) and, after "Create the missing library folders? [y/N]" (yes under ASSUME_YES), the missing library subfolders. Never touches existing folders. Next-step line: `next: docker compose pull && docker compose up -d` (a clone: the images README).
- Writes no `COUCHDOGS_DIR`, `COUCHDOGS_DATA`; keeps `IMAGE_PREFIX`, `IMAGE_TAG`, `WOLF_DIR`, `COMPOSE_FILE` lines when present (the NVIDIA line merges with an existing `compose.build.yml` entry).

- [ ] **Step 1: Write failing tests** in `test_setup.py` (existing fake-sysfs harness):
  - `test_defaults_beside_compose`: no answers, `ASSUME_YES=1` -> `.env` has `DATA_DIR=<tmp>/stack/data`, `LIBRARY_DIR=<tmp>/stack/library`, no `ROMS_DIR`, no `COUCHDOGS_DATA`; folders `data/{apps,server,runner}` and `library/{roms,bios,media,games}` exist; `server` mode 0700.
  - `test_install_folder_layout`: script copied beside a `compose.yml` (no `stack/`) writes `.env` there.
  - `test_override_kept_and_shown`: existing `.env` with `ROMS_DIR=/srv/r` and `DATA_DIR=/srv/d` -> rewrite keeps both, output has `roms -> /srv/r` and `(set by ROMS_DIR)`.
  - `test_path_with_space`: `LIBRARY_DIR="<tmp>/my library"` written verbatim, folders created there.
  - `test_existing_library_untouched`: a pre-existing `roms/` with a file keeps it and its mtime.
  - `DRY=1` creates no folder.
  - Update the old ROM/BIOS-question tests (they go).
- [ ] **Step 2: Run** `test_setup.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** Shellcheck clean.
- [ ] **Step 4: Run the whole suite and shellcheck** `uv run --no-project -q --with shellcheck-py shellcheck couchdogs`. Expected: pass, no output.
- [ ] **Step 5: Commit** `Setup asks two folders: data and library`.

### Task 6: `./couchdogs import-wolf`

**Files:**
- Create: `stack/server/wolf_profiles.py`, `stack/tests/test_wolf_profiles.py`
- Modify: `stack/server/Dockerfile` (COPY it beside `import_wolf.py`), `couchdogs` (`import-wolf` subcommand, usage), `stack/tests/test_setup.py` (subcommand wiring)

**Interfaces:**
- Consumes: `import_wolf.import_wolf(wolf_cfg_dir, state_dir) -> list[str]` (unchanged).
- Produces: `wolf_profiles.PROFILE_MAP = {"WolfES-DE": "es-de", "WolfSteam": "steam"}`; `plan(wolf_dir: Path, data_dir: Path) -> list[Step]` with `Step(kind: Literal["pairing", "copy", "skip-target", "no-app"], source: Path, target: Path | None, files: int, bytes: int)`; `run(steps, dry: bool) -> list[Step]` copying with `shutil.copytree(symlinks=True)` then `os.chown`/`copystat` per entry so owners and modes survive; returns steps with copy counts. CLI `python3 wolf_profiles.py <wolf> <data>` with env `DRY` (default 1) prints one line per step: `copy  profile-data/user/WolfES-DE -> apps/es-de  1234 files, 5.6 GB` (copy counts after a real run), `skip  apps/steam has files, not merged`, `not copied, no Couchdogs app: WolfFirefox`, `pairing: imported cert, key, 2 devices` or `pairing: skipped, server/ already has state`. Never prints a key, cert or client id.
- `./couchdogs import-wolf <dir>`: refuses when `docker ps --filter label=couchdogs.app -q` is non-empty; runs `docker run --rm --memory 256m -e DRY=$DRY -v <dir>:/wolf:ro -v $DATA_DIR:/data <server image> python3 /usr/local/lib/couchdogs/wolf_profiles.py /wolf /data` (server image from `.env` via Task 2's naming rule); DRY=1 default.

- [ ] **Step 1: Write failing tests** in `test_wolf_profiles.py` (tmp trees; a Wolf fixture with `cfg/config.toml`, `cert.pem`, `key.pem`, `profile-data/user/{WolfES-DE,WolfSteam,WolfFirefox}`):
  - `test_plan_maps_known_profiles`, `test_other_profiles_listed`, `test_dry_run_writes_nothing` (data dir tree identical after),
  - `test_copy_keeps_modes_and_symlinks` (a 0600 file and a symlink inside a profile survive), `test_counts_match` (files/bytes of source == copy),
  - `test_nonempty_target_skipped`, `test_second_run_copies_nothing` (Review Focus 4: all steps `skip-target` or pairing skipped, exit 0),
  - `test_pairing_skipped_when_state_exists`, `test_output_has_no_secrets` (no PEM header, no client cert text in stdout).
  - `test_setup.py::test_import_wolf_refuses_while_app_runs` with a fake `docker` on PATH.
- [ ] **Step 2: Run** them. Expected: FAIL (module missing).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the whole suite and shellcheck.** Expected: pass.
- [ ] **Step 5: Commit** `import-wolf: bring a Wolf install's pairings and shared app profiles over`.

### Task 7: CI publishes images; install script

**Files:**
- Create: `.github/workflows/images.yml`, `install.sh`, `stack/tests/test_install_script.py`, `stack/tests/test_workflow.py`

**Interfaces:**
- Workflow: on push of tags `v*` (and `workflow_dispatch` building without push). Job `base` builds `stack/images/base` and pushes `ghcr.io/citizenjc/couchdogs-base:{version,latest}`; job `images` (needs base, matrix screen, viewer, shell, runner, padd, server) builds each with the same contexts as compose.build.yml, `build-contexts: couchdogs-base:local=docker-image://ghcr.io/citizenjc/couchdogs-base:<version>` for screen and viewer; `permissions: packages: write`; actions pinned by full commit SHA; `docker/metadata-action` turns `v1.2.3` into `1.2.3` and `latest`.
- `install.sh [folder]`: `set -euo pipefail`, `DRY=1` default prints the plan; downloads `stack/compose.yml`, `stack/.env.example` and `couchdogs` from `https://raw.githubusercontent.com/citizenjc/couchdogs/${COUCHDOGS_REF:-main}/` into the folder (default `.`), refuses to overwrite an existing `compose.yml`, `chmod +x couchdogs`, then `exec ./couchdogs setup`. `COUCHDOGS_SOURCE=<dir>` reads from a local tree instead of the network (for the test).

- [ ] **Step 1: Write failing tests**
  - `test_install_script.py`: with `COUCHDOGS_SOURCE=<repo>` and `DRY=0`, a tmp folder ends with `compose.yml`, `.env.example`, executable `couchdogs`, and setup ran (stub `couchdogs setup` through `COUCHDOGS_SETUP=true`); a second run into the same folder exits non-zero naming `compose.yml`; `DRY=1` writes nothing.
  - `test_workflow.py`: workflow yaml has every image in the matrix, `packages: write`, every `uses:` pinned to a 40-hex SHA, screen and viewer get the base build context.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.** Check with `uv run --no-project -q --with shellcheck-py shellcheck install.sh` and `docker run --rm -v "$PWD":/repo -w /repo rhysd/actionlint:latest` if Docker is available here (else note it as not run).
- [ ] **Step 4: Run the whole suite.** Expected: pass.
- [ ] **Step 5: Commit** `CI publishes images to ghcr.io; install.sh sets up a folder`. The first release tag is pushed only with the owner's OK (it publishes).

### Task 8: Docs and ADR

**Files:**
- Create: `docs/decisions/0024-install-folder-and-data-folders.md` (Proposed, "(my call)" on the calls above)
- Modify: `README.md` (install: script or by hand; layout tree; "Moving from Wolf": `WOLF_DIR` or `import-wolf`; remove COUCHDOGS_DATA at line 54), `docs/architecture.md` (state rows, baked files, image names), `docs/host-setup.md`, `docs/roadmap.md`, `stack/images/README.md`
- Test: `stack/tests/test_docs.py` if one exists, else the host grep below

- [ ] **Step 1:** `git grep -nE "COUCHDOGS_DATA|COUCHDOGS_DIR|profile-data|runner-state|couchdogs-server\b" -- docs README.md stack ':!docs/superpowers' ':!docs/decisions'`. Expected before: hits; after: only historical mentions that say "was".
- [ ] **Step 2:** Write the ADR (about 15 lines: context, decision, consequences) and update the docs.
- [ ] **Step 3:** Run the host grep from `AGENTS.local.md`. Expected: no output. No em dashes: `git grep -n "—" -- docs README.md` shows nothing new.
- [ ] **Step 4: Commit** `Docs: install folder, data and library folders (ADR 0024)`.

## Not in this plan

- The owner's host move (one-off rollout script outside the repo, owner's OK): copies the `couchdogs-runner-state` files and `couchdogs-server` volume into `DATA_DIR`, runs `import-wolf` for the profiles, writes the new `.env` with ROM/BIOS overrides. Written after this branch merges.
- Store apps from the registry (their own design).
