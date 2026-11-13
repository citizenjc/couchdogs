# M0 Implementation Plan: the prototype as a stack

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The owner's TV setup runs from `./couchdogs setup` + `docker compose up` in this repo, with Couchdogs' fixes applied inside containers and nothing on the host edited.

**Architecture:** A Compose stack in `stack/`: a one-shot `wolf-config` service (Python) writes the ES-DE app entry into Wolf's `config.toml`; upstream Wolf, pinned by digest; our TV client image. Dolphin and sway fixes are applied by a bash hook mounted into the ES-DE container's `/etc/cont-init.d/`. A bash helper detects GPU, sound and resolution from `/sys` and writes `stack/.env`.

**Tech Stack:** bash (shellcheck-clean), Python 3.12 + `tomlkit`, pytest (all tests, including bash scripts via `subprocess`), Docker Compose v2 (host has v5.7.1).

**Spec:** `docs/specs/m0-stack.md` (approved). Both files are deleted when M0 is done; lasting parts move to `docs/architecture.md`.

## Global Constraints

- No host details in tracked files (AGENTS.md rule 5). Test fixtures are synthetic. Real files live in `local/prototype/` (gitignored); tests that use them skip when absent.
- Every container has a memory limit: `wolf` 4g (mem and memswap), `wolf-config` 128m, `tv` 1g, ES-DE app `APP_MEM_LIMIT` (default `6g`).
- Bash: `set -euo pipefail`, shellcheck-clean (`uv run --no-project --with shellcheck-py shellcheck <file>`).
- Wolf image: `ghcr.io/games-on-whales/wolf@sha256:47ce7a0b67ee6645d2c6fefd8fdda7fee49a00e327c39597a04e84a0cd052910` (the `stable` digest on the owner's host, 2026-11-13).
- ES-DE image: `ghcr.io/games-on-whales/es-de:fedora`; runs `/etc/cont-init.d/*.sh` as root before the app; env `UNAME=retro`, `HOME=/home/retro`, `PUID=1000`, `PGID=1000`.
- Owned app: title `EmulationStation`, container name `WolfES-DE`, in the profile with `id = 'user'` only. `config_version` must be 7.
- Run tests: `uv run --no-project --with pytest --with tomlkit --with pyyaml pytest stack/tests -q`.
- Any action on the real host follows AGENTS.md "Working on the real host": bounded, read-only unless the owner OKs that step.

## Review Focus

1. Real `config.toml` with multi-line strings, comments and `[[paired_clients]]` certs: everything outside our entry must be byte-identical after rendering (Task 2: `test_rest_of_file_unchanged`).
2. ROM library with extra junk at top level (`.DS_Store`, a zip file, an empty folder): files are ignored, only folders count, empty folders still mount (Task 1: `test_only_directories_considered`).
3. Dolphin config file that does not exist yet (first launch): hook creates it, owned by 1000:1000 (Task 3: `test_creates_missing_file`).
4. Host where a virtual display reports `connected`: helper must not pick it (Task 6: `test_skips_virtual_connector`).
5. `.env` already exists when `./couchdogs setup` runs: never overwritten silently (Task 6: `test_existing_env_not_overwritten`).

---

### Task 1: ROM alias table and matcher

**Files:**
- Create: `stack/rom-aliases`
- Create: `stack/wolf-config/roms.py`
- Test: `stack/tests/test_roms.py`

**Interfaces:**
- Produces: `parse_aliases(text: str) -> dict[str, list[str]]` (ES-DE name -> aliases, order kept); `match_folders(folders: list[str], aliases: dict[str, list[str]]) -> tuple[dict[str, str], list[str]]` returning (`{es_de_name: folder}`, log lines for skipped and unmatched folders); `list_folders(root: Path) -> list[str]` (sorted top-level directory names, files ignored).

- [ ] **Step 1: Write failing tests**
  - `test_parse_aliases_quoted`: line `gc ngc gamecube "Nintendo GameCube"` -> `{"gc": ["ngc", "gamecube", "Nintendo GameCube"]}`; `#` comments and blank lines ignored.
  - `test_exact_name_wins`: folders `["gc", "ngc"]` -> `{"gc": "gc"}`, log contains `ngc` and `skipped`.
  - `test_alias_case_insensitive`: folders `["NGC"]` -> `{"gc": "NGC"}`.
  - `test_unmatched_logged`: folders `["mystuff"]` -> `{}`, log contains `mystuff` and `unmatched`.
  - `test_owner_romm_names`: folders `["3ds","dc","ngc","sega32","sms","turbografx-cd","psx","snes"]` with the real `stack/rom-aliases` -> `n3ds, dreamcast, gc, sega32x, mastersystem, tg-cd, psx, snes` respectively.
  - `test_only_directories_considered`: tmp root with dirs `snes`, `empty` and files `.DS_Store`, `x.zip` -> `list_folders` returns `["empty", "snes"]`.
- [ ] **Step 2: Run, expect FAIL** (`ModuleNotFoundError: roms`). Tests import from `stack/wolf-config` via `sys.path` insert in `stack/tests/conftest.py`.
- [ ] **Step 3: Write `stack/rom-aliases`**: header comment with format and "tested: RomM (owner's library); seeded from documented ES-DE, RomM and Batocera names". One line per ES-DE system the owner's library or the common consoles need (at least every ES-DE target in the prototype mounts: `n3ds arcade dreamcast fds gamegear gb gba gbc genesis n64 nds nes gc ps2 psp psx saturn sega32x segacd mastersystem snes tg16 tg-cd wii wiiu`, plus `megadrive`). Use `shlex.split` for parsing.
- [ ] **Step 4: Implement `roms.py`**, run tests, expect PASS.
- [ ] **Step 5: Commit** `stack: ROM alias table and folder matcher`.

### Task 2: Wolf config renderer

**Files:**
- Create: `stack/wolf-config/render.py`, `stack/wolf-config/apps/es-de.toml`, `stack/wolf-config/Dockerfile`
- Create: `stack/tests/fixtures/config.toml` (synthetic: `config_version = 7`, a `[gstreamer.video]` table with a `'''` multi-line string, two `[[paired_clients]]` with fake certs, profile `moonlight-profile-id` with `Wolf UI`, profile `user` with `Firefox` and an old `EmulationStation` entry, comments)
- Test: `stack/tests/test_render.py`

**Interfaces:**
- Consumes: `roms.list_folders`, `roms.parse_aliases`, `roms.match_folders`.
- Produces: `class ConfigError(Exception)`; `build_entry(env: Mapping[str, str], rom_mounts: dict[str, str]) -> tomlkit.items.Table`; `apply_entry(config_text: str, entry) -> str`; `main(argv) -> int` reading env `CONFIG` (default `/etc/wolf/cfg/config.toml`), `ROMS_DIR`, `BIOS_DIR`, `COUCHDOGS_DIR` (host path of `stack/`), `APP_MEM_LIMIT`, `ESDE_APPIMAGE`, `ALIASES` (default `/couchdogs/rom-aliases`), `ROMS_LIST_DIR` (container path where `ROMS_DIR` is mounted for listing, default `/roms`).

`apps/es-de.toml` starts from the prototype's entry (capabilities `NET_RAW MKNOD NET_ADMIN`, cgroup rules `c 13:* rmw`, `c 244:* rmw`, `IpcMode host`, env `RUN_SWAY=1`, `MOZ_ENABLE_WAYLAND=1`, `GOW_REQUIRED_DEVICES=/dev/input/* /dev/dri/* /dev/nvidia*`, icon URL, `name = 'WolfES-DE'`, `type = 'docker'`), with placeholders filled by `build_entry`:
- `HostConfig.Memory` and `HostConfig.MemorySwap` = `APP_MEM_LIMIT` in bytes (`6g` -> 6442450944).
- Mounts, all host paths: `{BIOS_DIR}:/bios:ro`; per ROM match `{ROMS_DIR}/{folder}:/ROMs/{es_de_name}:ro`; `{COUCHDOGS_DIR}/overlays/cont-init/50-couchdogs.sh:/etc/cont-init.d/50-couchdogs.sh:ro`; `{COUCHDOGS_DIR}/overlays:/couchdogs/overlay:ro`; if `ESDE_APPIMAGE` set, `{ESDE_APPIMAGE}:/Applications/esde.AppImage:ro`.

- [ ] **Step 1: Write failing tests**
  - `test_adds_entry_when_missing` (fixture with ES-DE removed): one `EmulationStation` in profile `user`, none elsewhere.
  - `test_replaces_existing_entry`: old entry's mounts gone, new mounts present, `Firefox` still there and before it.
  - `test_rest_of_file_unchanged`: text before the `user` profile and the `paired_clients` blocks identical to fixture.
  - `test_idempotent`: `apply_entry(apply_entry(x, e), e) == apply_entry(x, e)`.
  - `test_refuses_other_version`: `config_version = 6` -> `ConfigError`.
  - `test_refuses_duplicate_title`: two `EmulationStation` in `user` -> `ConfigError`, nothing written by `main`.
  - `test_memory_limit_bytes`: `APP_MEM_LIMIT=6g` -> `Memory` 6442450944 in `base_create_json`.
  - `test_main_backup_only_on_change`: tmp config; first run creates `config.toml.before-couchdogs-<YYYYMMDD>`; second run creates no new backup and returns 0.
  - `test_main_missing_config_is_noop`: no file -> returns 0, prints `config.toml not found; Wolf will create it, run up again`.
  - `test_real_config_if_present` (skip unless `local/prototype/wolf/etc/cfg/config.toml` exists): renders, re-parses, `paired_clients` count unchanged.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** `base_create_json` is a JSON string inside TOML: parse with `json`, set Memory fields, dump with `indent=2`, store as a `tomlkit` multi-line literal string. Find the `user` profile via `doc["profiles"]`, replace the matching item in its `apps` array in place (keeps position) or append.
- [ ] **Step 4: Dockerfile**: `FROM python:3.12-slim`, `pip install --no-cache-dir tomlkit==<latest 0.13.x>`, copy `render.py roms.py apps/`, `ENTRYPOINT ["python", "/app/render.py"]`.
- [ ] **Step 5: Run tests, expect PASS. Commit** `stack: wolf-config renderer for the ES-DE entry`.

### Task 3: Overlay hook and overlay files

**Files:**
- Create: `stack/overlays/cont-init/50-couchdogs.sh`
- Create: `stack/overlays/dolphin-emu/{Dolphin.ini,GCPadNew.ini,WiimoteNew.ini,Hotkeys.ini}`, `stack/overlays/sway/custom-cfg`
- Test: `stack/tests/test_hook.py`

**Interfaces:**
- Produces: hook reads `COUCHDOGS_OVERLAY` (default `/couchdogs/overlay`) and `COUCHDOGS_HOME` (default `/home/${UNAME:-retro}`); sets keys into `$COUCHDOGS_HOME/.config/dolphin-emu/<same file>`; copies `sway/custom-cfg` to `$COUCHDOGS_HOME/.config/sway/custom-cfg`; chowns what it writes to `${PUID:-1000}:${PGID:-1000}`; logs `couchdogs: <file>: set N keys`. Note: upstream sources (not executes) cont-init scripts, so the hook must not `exit` and must not leave `set -e` changes behind: wrap the body in a function run in a subshell `( ... )`.

Overlay contents (from the prototype, spec "The overlay hook"):
- `Dolphin.ini`: `[Interface] ConfirmStop = False`, `[Input] BackgroundInput = True`, `[DSP] DSPThread = True`, `[Core] SIDevice0 = 6`, `[Display] Fullscreen = False`. No `[Analytics]`, no `WirelessMac`.
- `GCPadNew.ini` `[GCPad1]`, `WiimoteNew.ini` `[Wiimote1]` (with Nunchuk keys), `Hotkeys.ini` `[Hotkeys]`: copy key/value lines from `local/prototype/.../dolphin-emu/` for those sections only.
- `sway/custom-cfg`: the prototype's two `for_window` rules with their comments, plus a line `# Couchdogs: removed in M1 (Gamescope)`.

- [ ] **Step 1: Write failing tests** (run the hook with `bash -c 'source hook'` against tmp dirs, `PUID`/`PGID` = current uid/gid):
  - `test_sets_keys_keeps_others`: existing `Dolphin.ini` with `[Analytics] ID = x` and `[Interface] ConfirmStop = True` -> `ConfirmStop = False`, `ID = x` kept.
  - `test_creates_missing_file`: no `GCPadNew.ini` -> created with `[GCPad1]` and `Device = SDL/0/Xbox One S Controller`.
  - `test_adds_missing_section`.
  - `test_idempotent`: second run leaves files byte-identical.
  - `test_sourcing_does_not_exit_caller`: `bash -c 'source hook; echo after'` prints `after` even when overlay dir is missing (hook logs and returns).
  - `test_sway_custom_cfg_written`.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** the hook in bash with an `awk` key setter (`set_ini_key file section key value`); keys with `/` and spaces in names (e.g. `Main Stick/Up`) must work.
- [ ] **Step 4: Tests PASS, shellcheck clean. Commit** `stack: ES-DE overlay hook with Dolphin and sway fixes`.

### Task 4: TV client image

**Files:**
- Create: `stack/tv/Dockerfile` (prototype's, unchanged except a comment header), `stack/tv/entry.sh`
- Test: `stack/tests/test_tv_entry.py`

**Interfaces:**
- Produces: `entry.sh` env: `WOLF_HOST` (default `127.0.0.1`), `TV_APP` (default `Wolf UI`), `TV_RESOLUTION` (default `1920x1080`), `TV_FPS` (default `60`), `SOUND_CARD` (ALSA index, default `1`), `MOONLIGHT` (default `moonlight`, overridable for tests).

`entry.sh` = prototype `entry.sh` (Bluetooth-only input nodes, HDMI unmute on `-c "$SOUND_CARD"`) plus the old `tv-start.sh` order: `timeout 40 "$MOONLIGHT" quit "$WOLF_HOST"` (failure tolerated, logs `quit: no session`), `sleep 5`, then `exec "$MOONLIGHT" stream "$WOLF_HOST" "$TV_APP" --resolution "$TV_RESOLUTION" --fps "$TV_FPS" --performance-overlay`. Comment why: never resume (Wolf memory runaway), quit first.

- [ ] **Step 1: Failing test** `test_quit_then_stream`: fake `MOONLIGHT` script logging its args; run entry with `SLEEP=0` override and no `/sys` input devices -> log shows `quit 127.0.0.1` then `stream 127.0.0.1 Wolf UI --resolution 1920x1080 --fps 60 --performance-overlay`. Entry must tolerate `amixer` and `mknod` missing or failing (test environment) without exiting.
- [ ] **Step 2: Run, expect FAIL. Step 3: implement. Step 4: PASS + shellcheck.**
- [ ] **Step 5: Commit** `stack: TV client image and entry`.

### Task 5: Compose stack

**Files:**
- Create: `stack/compose.yml`, `stack/.env.example`
- Modify: `.gitignore` (add `stack/.env`, `stack/.env.before-setup-*`, `stack/data/`)
- Test: `stack/tests/test_compose.py`

**Interfaces:**
- Consumes: Tasks 2 to 4 images and paths; `.env` variables from spec "Configuration": `COUCHDOGS_DATA` (default `./data/wolf`), `TV_DATA` (default `./data/tv`), `RENDER_NODE`, `DRI_CARD`, `SOUND_CARD`, `TV_APP`, `TV_RESOLUTION`, `TV_FPS`, `ROMS_DIR`, `BIOS_DIR`, `APP_MEM_LIMIT`, `ESDE_APPIMAGE`, plus `COUCHDOGS_DIR` (absolute path of `stack/`, written by setup).

Services:
- `wolf-config`: build `./wolf-config`; mounts `${COUCHDOGS_DATA}:/etc/wolf:rw`, `./rom-aliases:/couchdogs/rom-aliases:ro`, `${ROMS_DIR}:/roms:ro`; env passes the variables above; `mem_limit: 128m`; `restart: "no"`.
- `wolf`: pinned image; prototype service (host network, `/etc/wolf` from `${COUCHDOGS_DATA}`, docker socket, `/dev`, `/run/udev`, devices `/dev/dri /dev/uinput /dev/uhid`, cgroup `c 13:* rmw`), `WOLF_RENDER_NODE: ${RENDER_NODE}`, `mem_limit`/`memswap_limit: 4g`, `restart: unless-stopped`, `depends_on: wolf-config: condition: service_completed_successfully`.
- `tv`: build `./tv`; host network; devices `${DRI_CARD}`, `${RENDER_NODE}`, `/dev/snd`; cgroup `c 13:* rmw`; env `SDL_JOYSTICK_DISABLE_UDEV=1`, `SDL_JOYSTICK_HIDAPI=0`, TV vars; volume `${TV_DATA}:/data`; `stop_grace_period: 15s`; `restart: "no"`; `mem_limit: 1g`; `depends_on: [wolf]`.
- Comments carry the why from the spec (pinning, HIDAPI, never kill a live client, Bluetooth-only input).

- [ ] **Step 1: Failing test** `test_every_service_has_memory_limit` and `test_wolf_pinned_by_digest` (parse YAML with `yaml.safe_load`; add `--with pyyaml` to the test command), `test_env_example_lists_all_vars` (every `${VAR}` in compose appears in `.env.example`).
- [ ] **Step 2 to 4: implement, PASS.** If docker is available locally, also `docker compose --env-file .env.example config -q`.
- [ ] **Step 5: Commit** `stack: compose file and env template`.

### Task 6: First-run helper `./couchdogs setup`

**Files:**
- Create: `couchdogs` (repo root, executable)
- Test: `stack/tests/test_setup.py`, fake trees under `stack/tests/fixtures/sys-*`

**Interfaces:**
- Produces: `./couchdogs setup` with env overrides `SYSFS_ROOT` (default `/sys`), `PROCFS_ROOT` (default `/proc`), `DEV_ROOT` (default `/dev`), and answers from env `ROMS_DIR`, `BIOS_DIR`, `ASSUME_YES=1` for non-interactive tests. `./couchdogs` with no args or unknown args prints usage and exits 2.

Detection (spec "First-run helper", plus host facts):
- Connectors: `$SYSFS_ROOT/class/drm/card*-*/status` = `connected`, only names containing `HDMI`, `DP` or `DVI` (a Proxmox `Virtual-1` connector also reports `connected`).
- Card -> render node: the `renderD*` whose `device` symlink resolves to the same PCI path as the card's `device`.
- Sound: ALSA card whose `$SYSFS_ROOT/class/sound/cardN/device` is on the same PCI slot as the GPU (same `domain:bus:device`, any function; GPU is `.0`, HDMI audio is usually `.1`).
- Resolution: first line of the connector's `modes`. FPS 60.
- `COUCHDOGS_DIR`: absolute path of the repo's `stack/`.

- [ ] **Step 1: Failing tests** with fake trees:
  - `test_skips_virtual_connector`: `card0-Virtual-1` connected, `card1-HDMI-A-2` connected -> `.env` has `DRI_CARD=/dev/dri/card1`, `RENDER_NODE=/dev/dri/renderD129`, `SOUND_CARD=1`, `TV_RESOLUTION=1920x1080`.
  - `test_two_connected_gpus_asks`: without `ASSUME_YES`, stdin choice `2` picks the second; with `ASSUME_YES=1` and two GPUs, exits non-zero with `several GPUs`.
  - `test_no_connected_gpu_fails`: clear message, exit 1, no `.env`.
  - `test_missing_roms_dir_fails`.
  - `test_existing_env_not_overwritten`: existing `.env` unchanged unless the user answers `rewrite`, then backup `.env.before-setup-<YYYYMMDD>` exists.
  - `test_shows_values_before_writing`: stdout lists every key before `wrote stack/.env`.
  - `test_dry_run_writes_nothing`: `DRY=1 ./couchdogs setup` prints the values and `DRY=1: not writing stack/.env`, exits 0, no `.env` created (Task 8 Step 3 runs this on the host).
- [ ] **Step 2: FAIL. Step 3: implement. Step 4: PASS + shellcheck.**
- [ ] **Step 5: Commit** `couchdogs setup: detect GPU, HDMI sound and resolution`.

### Task 7: Docs

**Files:**
- Create: `docs/host-setup.md` (recommended host setup: earlyoom with the prototype's arguments and why; VM startup order and why; HA container monitor note; all generic, values without host names)
- Modify: `README.md` (a "Try it" section: clone, `./couchdogs setup`, `cd stack && docker compose up -d`), `docs/architecture.md` (components list: wolf-config, overlay hook, setup helper), `docs/roadmap.md` (M0 status), `AGENTS.md` only if a rule changed.

- [ ] **Step 1:** write; add a "Host-detail grep patterns" list to `AGENTS.local.md` (IPs, VM id, host paths, GPU model, service names; the patterns are themselves host details, so they stay private); `git grep -nE` tracked files for them: expect none.
- [ ] **Step 2: Commit** `docs: host setup and how to run the stack`.

### Task 8: Check on the owner's host (read-only, then owner-approved)

Runs through Proxmox guest exec as in `AGENTS.local.md`. Every state-changing step asks the owner first.

- [ ] **Step 1 (read-only):** confirm the running Wolf container's image is the pinned digest: `docker image inspect -f '{{.Id}}' <pinned ref>` equals the running container's `.Image`. If not, stop and report.
- [ ] **Step 2 (owner OK: writes a folder on the host):** copy the repo to the host at the path recorded in `AGENTS.local.md` (add it there).
- [ ] **Step 3 (read-only):** `./couchdogs setup` in a print-only mode (`DRY=1`, prints values, writes nothing): expect `card1`, `renderD129`, sound card 1, `1920x1080`.
- [ ] **Step 4 (owner OK):** write `.env` pointing `COUCHDOGS_DATA` and `TV_DATA` at the existing folders; `docker compose config -q` passes; `docker compose build` (CPU and RAM while building: owner picks the time).
- [ ] **Step 5 (owner OK):** run `wolf-config` alone against a copy of `config.toml` in a scratch folder; diff against the live file; owner reviews the diff.

Note: Step 3 needs a `DRY=1` print-only mode in Task 6 (`test_dry_run_writes_nothing`).

### Task 9: Move the owner's box over (owner OK at every step)

- [ ] **Step 1:** back up `config.toml` as `config.toml.before-m0`.
- [ ] **Step 2:** `docker stop -t 15 moonlight-tv`, then stop the old Wolf compose project.
- [ ] **Step 3:** `docker compose up -d` in the stack.
- [ ] **Step 4:** owner checks on the TV: picture and sound; controller connected mid-stream stays; Dolphin game with pad; Back+Start back to ES-DE; handheld joins.
- [ ] **Step 5 (only if all pass):** update `AGENTS.local.md` (prototype now runs from the stack; old files kept as rollback). Rollback if any fail: `docker compose down`, restore `config.toml.before-m0`, start old Wolf project and `tv-start.sh`.
- [ ] **Step 6:** fold the lasting parts of the spec into `docs/architecture.md`, delete `docs/specs/`, mark M0 done in the roadmap. Commit.
