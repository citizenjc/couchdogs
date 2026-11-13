# M1: Gamescope for ES-DE (design)

Status: approved by the owner 2026-11-13. Folded into the docs and deleted when M1 is done.

## Why

Under sway, emulators opened in a pane next to ES-DE (sway tiles; Dolphin leaves fullscreen while starting a game). Window rules and a Dolphin special case did not fully fix it. Gamescope shows one app full screen and is what a console needs (ADR 0003). The M1 spike on the host verified it: GameCube full screen, Back+Start returns to ES-DE, launch faster than sway.

GameCube games also ran below full speed. The spike measured why: on OpenGL, Dolphin's video thread was the bottleneck. Vulkan, dual core and background shader compilation fixed most of it. FIFA Street 2 hits Dolphin's "FIFO is overflowed by GatherPipe" error in dual core (a known dual-core timing bug, mostly EA games), so it runs single core with EFB access skipped; that was verified as nearly full speed.

## Goals

- ES-DE and every emulator it starts run under Gamescope, full screen, with no window rules and no Dolphin fullscreen setting.
- Dolphin defaults that run GameCube games at full speed on the reference box.
- Save state from the pad, since ES-DE starts Dolphin with no menu.

Non-goals: other apps (Wolf UI, Kodi, ...) stay as upstream ships them. PCSX2 and Cemu configs (roadmap open question 6).

## Approaches for the upstream launch bug

The image's `/opt/gow/startup-app.sh` passes ES-DE's command as one quoted string. Sway word-splits it; Gamescope tries to exec a file with that whole name and ES-DE never starts.

1. **Our own copy of `startup-app.sh` (picked by the owner).** Gamescope is our choice, not Wolf's default, so the launch is ours to own. The file is 7 lines; ours is the same without the quotes, mounted read-only over the image's. It still calls upstream's `launcher`, so Gamescope's setup stays upstream code. A test compares it with a saved copy of upstream's file so drift is visible.
2. A sed in the start hook that rewrites the line. Rejected: silently edits upstream code and breaks if the line is reworded.
3. Wait for an upstream fix. Rejected: blocks M1. A fix is drafted in `docs/upstream-drafts/` anyway; posting needs the owner's OK.

Replacing an upstream file is patching upstream, so it gets ADR 0005.

## Design

- `stack/wolf-config/apps/es-de.toml`: `RUN_GAMESCOPE=1` instead of `RUN_SWAY=1`.
- `stack/overlays/es-de/startup-app.sh` (executable; the image runs it with `exec`), mounted by `render.py` at `/opt/gow/startup-app.sh:ro`.
- Remove `overlays/sway/`, the sway block in `50-couchdogs.sh`, and `[Display] Fullscreen = False` from the Dolphin overlay.
- Dolphin overlay:
  - `Dolphin.ini`: `[Core] CPUThread = True`, `GFXBackend = Vulkan`.
  - `GFX.ini` (new): `[Settings] ShaderCompilationMode = 2` (background shader compile, removes first-use freezes), `InternalResolution = 2` (1280x1056; GPU headroom allows it).
  - `Hotkeys.ini`: Back+Start stop (unchanged), Back+RT save slot 1, Back+LT load slot 1, Toggle Fullscreen cleared (Gamescope does not need it; Back+RB is the Wii Home button).
  - `GameSettings/GFYE69.ini` (FIFA Street 2): `CPUThread = False`, `EFBAccessEnable = False`. The hook merges `overlays/dolphin-emu/GameSettings/*.ini` into `~/.local/share/dolphin-emu/GameSettings/`.
- Docs: ADR 0003 Accepted with what was verified; ADR 0005; architecture (frame path, overlays row); upstream.md gap 1; roadmap M1; upstream draft; `AGENTS.local.md`.

## Rollout and check (the owner at the TV)

New archive of the repo on the host, the spike's sed removed, `docker compose stop wolf && docker compose up -d`. Check: ES-DE starts; a GameCube game opens full screen; Back+RT / Back+LT save and load; Back+Start returns to ES-DE; FIFA Street 2 near full speed; a second GameCube game at 100% with the defaults.

## Left to the builder

Test layout, exact comments, wording of the docs.
