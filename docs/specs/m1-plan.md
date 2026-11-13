# M1 Gamescope Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** ES-DE and its emulators run under Gamescope with Dolphin defaults that run GameCube at full speed.

**Architecture:** Wolf app entry switches to `RUN_GAMESCOPE=1`; our own `startup-app.sh` is mounted over the image's (fixes the quoted command); the start hook drops sway and gains Dolphin per-game files.

**Tech Stack:** bash hook, Python (render.py, tomlkit), pytest.

**Spec:** `docs/specs/m1-gamescope.md`

## Global Constraints

- Shell: bash, `set -euo pipefail` where executed, shellcheck-clean. No em dashes in docs.
- No host details in tracked files (grep in `AGENTS.local.md`).
- Tests: `PYTHONDONTWRITEBYTECODE=1 TMPDIR=/home/paseo/.tmp uv run --no-project --with pytest --with tomlkit --with pyyaml pytest stack/tests -q -p no:cacheprovider`
- Commits without Claude attribution.

## Review Focus

1. Our `startup-app.sh` must be executable in git (the image `exec`s it); a non-executable mount means ES-DE never starts.
2. An existing user `Hotkeys.ini` with `Toggle Fullscreen = Back & Shoulder L` must end with that key cleared, not kept.
3. GameSettings merge must create the directory owned by the app user and leave other games' files alone.
4. An install that still has `~/.config/sway/custom-cfg` from M0: harmless under Gamescope; not deleted (user data rule).
5. Upstream changing `startup-app.sh`: the drift test must fail loudly.

---

### Task 1: Own startup script and Gamescope entry

**Files:** Create `stack/overlays/es-de/startup-app.sh` (mode 755), `stack/tests/fixtures/upstream-startup-app.sh`, `stack/tests/test_startup_app.py`. Modify `stack/wolf-config/apps/es-de.toml`, `stack/wolf-config/render.py`, `stack/tests/test_render.py`.

- [ ] Tests: `test_startup_app.py::test_matches_upstream_without_quotes` (ours == fixture with the launcher argument's quotes removed), `::test_executable` (mode has user x bit), `::test_bash_syntax` (`bash -n`). `test_render.py::test_mounts_own_startup_script` (`/opt/gow/startup-app.sh:ro` mount from `{stack}/overlays/es-de/startup-app.sh`), `::test_runs_gamescope` (env has `RUN_GAMESCOPE=1`, no `RUN_SWAY`).
- [ ] Run, expect FAIL. Implement. Run, expect PASS. Commit.

### Task 2: Hook and overlays: drop sway, Dolphin defaults, per-game files

**Files:** Modify `stack/overlays/cont-init/50-couchdogs.sh`, `stack/overlays/dolphin-emu/{Dolphin,Hotkeys}.ini`; create `stack/overlays/dolphin-emu/GFX.ini`, `stack/overlays/dolphin-emu/GameSettings/GFYE69.ini`; delete `stack/overlays/sway/`; modify `stack/tests/test_hook.py`.

- [ ] Tests: replace `test_sway_custom_cfg_written` with `test_no_sway_cfg` (no `.config/sway` created); `test_hotkeys_clear_fullscreen` (existing file with the old toggle ends with `General/Toggle Fullscreen = ` and has `Save State/Save State Slot 1 = \`Back\` & \`Trigger R\``); `test_game_settings_merged` (creates `.local/share/dolphin-emu/GameSettings/GFYE69.ini` with `CPUThread = False` and `EFBAccessEnable = False`, keeps an existing `GALE01.ini` untouched, owner is PUID); `test_gfx_defaults` (`InternalResolution = 2`, `ShaderCompilationMode = 2`); update the key count in `test_sets_keys_keeps_others`.
- [ ] Run, expect FAIL. Implement. Run, expect PASS. Commit.

### Task 3: Docs

**Files:** `docs/decisions/0003-*.md` (Accepted, verified results), `docs/decisions/0005-own-es-de-startup-script.md`, `docs/architecture.md`, `docs/upstream.md`, `docs/upstream-drafts/gow-startup-app-quoting.md`, `docs/roadmap.md`, `README.md` status, `AGENTS.local.md`.

- [ ] Write, run host-detail grep (expect no matches), commit.

### Task 4: Rollout on the host and TV check (owner)

- [ ] Archive to the host copy (backup old copy), remove spike state, `docker compose stop wolf && docker compose up -d`, verify the rendered entry and the mounted script, then the owner's TV checks from the spec.
