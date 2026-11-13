# M0 design: the prototype as a stack

- Status: Draft (builder check done)
- Date: 2026-11-13
- Roadmap: M0. Decision: ADR 0004.

This spec lives until M0 is done; then the lasting parts move into `docs/architecture.md` and this file is deleted.

## Intent

Today the TV works because of hand edits on one host. M0 turns those into a Compose stack in this repo, so the same TV setup comes back from `docker compose up` on a clean Docker host, and the owner's box runs from the repo instead of from hand edits. Nothing outside the stack's own folders is edited (ADR 0004).

## Sources

The builder works from the prototype: the inventory in `AGENTS.local.md` and the copied host files in `local/prototype/` (gitignored; real paths and keys stay there). Every value marked "prototype" below comes from those files.

## Goals

1. `docker compose up` starts Wolf (with a memory cap) and the TV client, which streams to the TV over HDMI.
2. The ES-DE app ships with Couchdogs' fixes: Dolphin pad, Wiimote and hotkey mappings, quit without dialog, background input, DSP thread.
3. Host-specific values (GPU nodes, sound card, folders, ROM layout) come from `.env` and gitignored local files, never from tracked files.
4. The owner's box moves to the stack keeping its pairing (Wolf and Moonlight), saves and ES-DE data.

## Non-goals

- Gamescope (M1), session supervisor and autostart (M2), the shell and store (M3), direct HDMI (M4).
- Publishing images to a registry (before going public).
- Owning Wolf's apps other than ES-DE. Wolf's own defaults (Wolf UI, Firefox, Steam, ...) stay as Wolf wrote them.

## Anti-goals

- Editing anything on the host outside the stack's data folders.
- Breaking existing pairing: the TV or the handheld having to pair again.
- Overwriting user changes the stack does not own (other Wolf apps, Dolphin settings we do not set, ES-DE settings).
- Any container without a memory limit.

## Approaches considered (for applying app fixes)

1. **Hook script at container start (picked).** Upstream app images run every `/etc/cont-init.d/*.sh` as root before the app starts. We mount a Couchdogs script plus our overlay files into the app container; the script sets our keys in the app's config. The app is not running yet, so its rewrite-on-exit cannot race us, and users' other settings survive.
2. Mount our config files read-only over the app's. Rejected: the app cannot save its own settings, and Dolphin writes its config on exit.
3. Build derived images (`FROM es-de` plus our files). Rejected for now: one more image per app to rebuild on every upstream release, for files that only need setting at start.

## Layout

```
stack/
  compose.yml
  .env.example            # every variable, with comments; real .env is gitignored
  tv/                     # TV client image (from the prototype's moonlight-tv)
    Dockerfile
    entry.sh
  wolf-config/            # one-shot service that writes Couchdogs' app entries into Wolf's config
    Dockerfile
    render.py
    apps/es-de.toml       # app entry template
  rom-aliases             # ES-DE system name -> names other schemes use
  overlays/
    cont-init/50-couchdogs.sh
    sway/custom-cfg       # until M1
    dolphin-emu/          # only the keys we set, not whole files
      Dolphin.ini
      GCPadNew.ini
      WiimoteNew.ini
      Hotkeys.ini
docs/host-setup.md        # recommended host setup (earlyoom, VM startup), documented, not applied
```

## Services

1. **wolf-config** (one-shot, runs before `wolf`). Reads Wolf's `config.toml` and adds or replaces the apps Couchdogs owns, matched by title (`EmulationStation` for now), inside the profile with id `user` only. That is the profile Wolf UI shows to every Moonlight client and whose data folder holds the ES-DE saves (`profile-data/user/WolfES-DE`); other profiles are never touched. If the title appears more than once in that profile, it stops with an error and changes nothing. It refuses any `config_version` other than 7 (the version it was written against). Everything else (paired clients, profiles, other apps, gstreamer settings) is kept byte for byte where possible (format-preserving TOML library). If `config.toml` does not exist yet, it does nothing and Wolf creates its default on first start; the entries get added on the next `up`. Backs up the file as `config.toml.before-couchdogs-<date>` before writing, only when content changes. Memory limit like every service.
   - Why a service at all: Wolf's config has no includes or env substitution, and its app mounts need absolute host paths (Wolf starts app containers through the Docker socket), so paths from `.env` must be written into the file.
2. **wolf**: upstream image `ghcr.io/games-on-whales/wolf`, pinned by digest to the build the prototype runs today (updating Wolf becomes a deliberate one-line change), the prototype's compose service with the 4 GB cap, render node from `.env`, `depends_on: wolf-config` (completed successfully).
3. **tv**: our image built from `stack/tv/`. Its entry does what `tv-start.sh` did: `moonlight quit` the old session, then a fresh `stream` (never resume: resuming triggered Wolf's memory runaway). Only Bluetooth input devices get nodes inside (prototype `entry.sh`), HIDAPI disabled, HDMI audio unmuted on the configured sound card. `stop_grace_period: 15s` (never kill a live client: that orphans Wolf pipelines). `restart: "no"` until M2's supervisor. Depends on `wolf`.
   - Stopping is a disconnect, as in the prototype: on SIGTERM Moonlight exits and the Wolf session keeps running; the next start quits it before streaming. Known conflict with "same session everywhere" (starting the TV ends a game the handheld is playing); M2 owns that, M0 keeps prototype behaviour.

## The ES-DE app entry

Rendered from `apps/es-de.toml` with values from `.env`:

- Starts from the prototype's entry (capabilities, cgroup rules, env, `type`, `name = 'WolfES-DE'`) so no field is lost, then applies the changes below.
- Image `ghcr.io/games-on-whales/es-de:fedora`, `RUN_SWAY=1` (Gamescope comes in M1).
- Memory limit in `base_create_json` (`HostConfig.Memory` and `MemorySwap`), from `APP_MEM_LIMIT` (default 6g).
- Mounts: BIOS folder read-only; ROMs read-only; the overlay folder and the cont-init script read-only; optional ES-DE AppImage override (`ESDE_APPIMAGE`, the prototype uses 3.5.0).
- ROMs: the renderer lists the top-level folders of `ROMS_DIR` and mounts each one read-only at `/ROMs/<es-de-name>`, using `stack/rom-aliases` (committed). Each line is an ES-DE system name followed by the names other schemes use for it (RomM, Batocera, full names; quoted when they contain spaces). Matching is case-insensitive. A folder already named as the ES-DE system wins; otherwise the first alias match. Two folders for one system: the ES-DE-named one is used, the other is logged as skipped. Unmatched folders are logged, not mounted. The table is seeded from the documented ES-DE, RomM and Batocera lists; a comment at the top says which schemes were tested on a real library (RomM, through the owner's). Users can add lines to it.
  - Why mount per folder instead of the whole `ROMS_DIR`: folder names come from whatever manages the library (RomM, Batocera, by hand), and Couchdogs never renames user files.
  - The renderer runs on every `up`, so a new folder in the library appears after the next `up`.

## The overlay hook

`50-couchdogs.sh` runs as root before ES-DE starts. For each file in the overlay's `dolphin-emu/`, it sets every key listed there in the user's matching Dolphin config file (creating the file or section if missing), leaving all other keys alone, and keeps file ownership as the container user. It logs one line per file. Keys set:

- `Dolphin.ini`: `[Interface] ConfirmStop = False`, `[Input] BackgroundInput = True`, `[DSP] DSPThread = True`, `[Core] SIDevice0 = 6`.
- `GCPadNew.ini` (`[GCPad1]`), `WiimoteNew.ini` (`[Wiimote1]`), `Hotkeys.ini`: the prototype's mappings, bound to `SDL/0/Xbox One S Controller` (the virtual pad Wolf exposes for an Xbox-style controller).

Carried over until M1 (M0 still runs sway, so dropping them would make Dolphin worse than today): `[Display] Fullscreen = False`, and the sway rules from the prototype's `custom-cfg`, which the hook writes to `~/.config/sway/custom-cfg` (the upstream sway config includes it). M1 deletes both.

Not carried over: analytics ID and Wii MAC (per-install values).

## Configuration (`.env`)

`COUCHDOGS_DATA` (Wolf's `/etc/wolf` folder), `TV_DATA` (Moonlight pairing), `RENDER_NODE`, `DRI_CARD`, `SOUND_CARD`, `TV_APP` (default `Wolf UI`), `TV_RESOLUTION`, `TV_FPS`, `ROMS_DIR`, `BIOS_DIR`, `APP_MEM_LIMIT`, `ESDE_APPIMAGE` (optional).

## Moving the owner's box over

Point `COUCHDOGS_DATA` and `TV_DATA` at the existing folders, so pairing and saves stay. Then: back up `config.toml`; stop the hand-made `moonlight-tv` gracefully and the old Wolf compose project; `docker compose up` the stack; check TV, handheld join, a Dolphin game. Each step needs the owner's OK at the time. Rollback: `docker compose down`, restore `config.toml`, start the old compose project and `tv-start.sh` again (left in place until M0 is verified).

## Verification

- Renderer: tests against a copy of the real `config.toml` (in `local/`, never committed): our entry added or replaced, everything else unchanged, idempotent on a second run.
- Overlay hook: tests on sample Dolphin files: our keys set, other keys untouched, idempotent.
- `docker compose config` on the host validates the stack with the owner's `.env`.
- On the real TV: picture and sound, controller connected mid-stream stays connected, Dolphin pad works, Back+Start quits to ES-DE, handheld joins the same session.

## Left to the builder

TOML library choice, script language for the hook (bash or Python, whatever the image has), exact variable names, test framework.
