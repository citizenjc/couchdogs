# Architecture

Couchdogs is built from good parts (ADR 0011). Today it runs on Wolf with our own shell and TV path; the own core in the [design](superpowers/specs/2026-11-14-own-core-design.md) replaces Wolf step by step (see Target). Closest comparison: LibreELEC (Kodi plus a minimal system, built to be a TV box). It ships as a Docker Compose stack the user runs; fixes are applied inside our containers, never by editing the host (ADR 0004).

## Layers

| Layer | What | Owner |
|---|---|---|
| Streaming engine | Wolf: Moonlight protocol, sessions, GStreamer encode pipelines, virtual inputs (inputtino), per-session Wayland compositor (gst-wayland-display) | Games on Whales, pulled from upstream releases |
| Apps | Our own images on our own base (`stack/images/`): ES-DE with emulators, Plex HTPC | Ours, install methods credited to Wildlife (Games on Whales); our config overlays |
| Shell | Couchdogs home screen, store, pairing screen; runs as a Wolf app (like Wolf UI today) so every Moonlight client sees it | **Couchdogs** |
| TV output | Today: a Moonlight client container on the same host driving HDMI. Target: direct HDMI output from the compositor | **Couchdogs** (direct output proposed upstream) |
| Host integration | Session supervisor (keeps the TV session alive), Bluetooth pairing backend, Home Assistant hooks, memory limits | **Couchdogs** |

## How a frame reaches the TV today

```
App (e.g. Dolphin, X11)
  -> Gamescope + XWayland inside the ES-DE container (ADR 0003; other apps keep upstream's sway)
  -> gst-wayland-display (Wolf's per-session Wayland compositor)
  -> Wolf GStreamer pipeline: encode H.264/HEVC on the GPU
  -> network (loopback)
  -> moonlight-qt container on the same host: decode on the same GPU
  -> KMS/DRM on the GPU's HDMI -> TV
```

Encode then decode on one GPU costs picture quality and GPU time (shared with the host's other services), and loses HDR and audio passthrough. Remote clients (phone, handheld) use the same path minus the last two steps on their own hardware.

## Target

```
TV:      Gamescope on HDMI (ADR 0009) -- shell (Servo kiosk) + one container per app
Remote:  our Moonlight server (ADR 0012) -- own headless Gamescope per device, or join the TV
Pads:    one daemon grabs every pad and feeds a virtual pad into the app in front (ADR 0013)
Apps:    recipes started by our runner, with memory caps (ADR 0013)
```

No encode for the TV, one compositor per screen, one app ("Couchdogs") in every Moonlight client. Wolf, `wolf-config` and the TV container stay until each replacement has passed on the TV. Design and open questions: [own-core design](superpowers/specs/2026-11-14-own-core-design.md).

## The stack (`stack/`)

| Piece | What |
|---|---|
| `compose.yml` | Always on: `wolf-config`, `wolf` (upstream, pinned by digest, 4 GB cap). Profile `tv`: `tv`. Profile `screen` (M5): `screen-tv`, `shell`, `runner`, `padd`. Profile `build`: the image builds (`*-image`), never started by `up`; runtime services use `pull_policy: never`, so a missing image fails instead of building on the host ([stack/images/README.md](../stack/images/README.md)). `COMPOSE_PROFILES` in `.env` picks `tv` or `screen` (see below) |
| `wolf-config/` | One-shot run before Wolf: writes two entries into Wolf's `config.toml`, ES-DE in profile `user` (memory cap, ROM, BIOS and overlay mounts) and the shell in the Moonlight profile next to Wolf UI, and adds a memory cap to Wolf UI itself (`WOLF_UI_MEM_LIMIT`); everything else stays as Wolf wrote it. Needed because Wolf's config has no includes and app mounts need host paths |
| `rom-aliases` | Maps ROM folder names from other schemes (RomM, Batocera, full names) to ES-DE system names; each folder is mounted read-only under its ES-DE name, never renamed |
| `overlays/` | `cont-init/50-couchdogs.sh` runs as root inside the app container before the app starts (upstream images source `/etc/cont-init.d/*.sh`) and sets only our keys in Dolphin's config, plus per-game files in `GameSettings/`. `es-de/startup-app.sh` replaces the image's launch script (ADR 0005). `shell/` holds the shell's launch script (kiosk or Firefox, `SHELL_ENGINE`), its root start hook and Firefox policies |
| `shell/` | The home screen (ADR 0007, 0010): `kiosk/` is our Servo browser (Rust), built by compose's `shell-image` service into `couchdogs-shell:local` on the Firefox image so `SHELL_ENGINE=firefox` falls back to Firefox. `server.py` (Python standard library) serves `web/` on 127.0.0.1 inside the shell's app container and is the only part that talks to Wolf's API socket. It starts apps the way Wolf UI does: a lobby per app, shared and kept when everyone leaves, joined by this Moonlight session |
| `tv/` | Moonlight embedded build on KMS. `supervisor.py` keeps a stream on the TV: quit the old Wolf session, stream, start again when the stream ends or Moonlight sits on an error dialog; optional HTTP control for Home Assistant (ADR 0006). `TV_MODE=direct` (ADR 0008, on the owner's TV since 2026-11-14; Gamescope replaces it in M5) replaces Moonlight: `direct.py` opens a Wolf session through the API (socket shared in the `wolf-run` volume), `gst-launch` draws its raw frames with `kmssink` and plays audio on ALSA, `padbridge.py` sends the pads to Wolf. Only Bluetooth input devices get nodes inside |
| `screen/entry.sh` | The `screen-tv` service (image `couchdogs-screen:local`, profile `screen`): starts PipeWire, WirePlumber and pipewire-pulse as root in `/run/couchdogs` (volume `couchdogs-tv-run`, open to uid 1000 in the app containers), sets the default sink to `SOUND_CARD`'s HDMI (or `SCREEN_AUDIO_SINK`), then runs Gamescope as DRM master on the connected output of `DRI_CARD` (or `TV_KMS_CONNECTOR_NAME`). The shell and the apps are X11 clients in their own containers through the `couchdogs-tv-x11` volume |
| `runner/` | The runner (ADR 0013, profile `screen`): starts one container per app from `recipes/*.yaml` (own images, memory cap, household folders from `<NAME>_DIR` in `.env`, extra privileges only through a recipe's `security` block), keeps every app it starts within `COUCHDOGS_MEM_BUDGET` (a launch that does not fit offers to stop the oldest app), and puts the shell or an app in front through Gamescope's X11 root properties. Its API is below |
| `padd/` | The pad daemon (ADR 0013, M5, profile `screen`). Grabs every real pad (Bluetooth LE pads sit on uhid and count; uinput devices and Wolf's "Wolf ..." pads for remote clients do not), reads it with python-evdev and feeds one inputtino virtual Xbox pad per player into the app container in front (`router.py`; Guide goes Home through the runner). The virtual pad keeps Wolf's name and ids, so emulator mappings made for Wolf keep working. Pads appear in the app the way Wolf does it (`hotplug.py`, ported from Wolf): `mknod` the node, write the udev hwdb file and send the uevent with Wolf's `fake-udev`, which padd copies into the `couchdogs-tools` volume. `overlays/cont-init/40-couchdogs-udev.sh` prepares `/run/udev` in every app so libudev listens. The runner tells padd which container is in front (`POST /front`, `/forget` on port 8990) at start, on every switch and again every second, so a restarted padd routes again within a second; when that name now belongs to a recreated or restarted container (Docker Id or start time changed), padd forgets its old pads and plugs them in again |
| `../couchdogs setup` | Detects the TV's GPU, render node, HDMI sound card and resolution from `/sys`; writes `stack/.env`. A rewrite keeps the data folders and TV choices from the old `.env` |

### The screen profile (M5)

`COMPOSE_PROFILES=screen` in `.env` makes Gamescope drive the TV instead of the Moonlight client; `tv` goes back. Switch: edit `COMPOSE_PROFILES`, stop the side that was running by name, then `docker compose up -d`. To `screen`: `docker compose stop tv`. Back to `tv`: `docker compose stop screen-tv shell runner padd`. Name the services: a plain `stop` (or one with `--profile`) also stops Wolf, which drops every remote device mid-game. Wolf keeps serving remote devices in both.

Runner API. Internal, for the shell and padd on the compose network (port 8980, not published, no token): `GET /home` (apps for the page), `POST /home` (shell in front), `POST /launch {app_id, confirm_stop?}` (answers `started`, `front`, or `needs_stop` with the apps that would have to stop for memory), `POST /stop {app_id}`. Control, for Home Assistant (port 8960 inside, published on `TV_CONTROL_PORT`, only when `TV_CONTROL_TOKEN` has at least 16 characters, `Authorization: Bearer <token>`): `GET /status`, `POST /restart` (restarts `screen-tv`), `POST /home`, `POST /stop-front`. In the screen profile this replaces the TV supervisor's control (ADR 0006 semantics); the URL and token stay the same.

Things that are easy to get wrong:

- **Config reload.** Wolf reads `config.toml` only at start, and a second `up` does not restart a running Wolf. After `wolf-config` changes the file (new ROM folder, new `.env`), run `docker compose stop wolf && docker compose up -d`. On a fresh install Wolf writes its default config on first start, so the ES-DE entry appears after the second `up`.
- **Why a start hook for app fixes.** Mounting our config files read-only would stop the app saving its own settings (Dolphin writes its config on exit), and derived images would need rebuilding on every upstream release. The hook runs before the app starts, so it never races the app's own writes, and it sets only our keys.
- **Stopping the TV client is a disconnect.** Moonlight exits and the Wolf session keeps running; the next start quits that session before streaming (resuming triggered Wolf's memory runaway). Side effect: starting the TV ends a game the handheld is playing. The M2 supervisor owns that.
- **Shell and Wolf's socket.** The socket is root-only and has no authentication, so the backend runs as root (started from the image's root start hook) and passes on only titles, icons and running state; Wolf's session list holds the stream keys.
- **Moving an existing Wolf install.** Point `COUCHDOGS_DATA` and `TV_DATA` at the existing folders so pairing and saves stay. `wolf-config` backs up `config.toml` as `config.toml.before-couchdogs-<date>` before its first change.

## Components we own (planned)

1. **Shell app**: controller-driven home screen + store + pairing UI (ADR 0007, shown by our Servo kiosk, ADR 0010). Home screen built in M3 (`stack/shell/`); store and pairing to come.
2. **Store catalogue**: a list of available app definitions (our own images, see `stack/images/`) with our config overlays (memory limits, compositor choice, controller mappings).
3. **Session supervisor**: inside the TV container (ADR 0006, profile `tv`); keeps the TV session alive, quits sessions cleanly before each new stream (never resume), and restarts the stream when it ends. Shows the game straight on HDMI from a Wolf session of its own (ADR 0008, M4). In profile `screen` the runner serves its Home Assistant control (ADR 0013).
4. **App config overlays**: per-app defaults (Dolphin, pad mappings). Applied before the app starts, because these apps rewrite their config on exit. Built for ES-DE in M0 (`stack/overlays/`).
5. **Host profile**: memory limits (in the stack), OOM policy and VM startup (documented in `docs/host-setup.md`, not applied).

## Known constraints

- One AMD GPU on the host, shared with other services that use it for video decode and transcoding (details in `AGENTS.local.md`).
- Wolf containers must be able to reach `/dev/dri`, `/dev/input`, `/dev/uinput`; controllers connect over Bluetooth to the host.
- SDL's HIDAPI backend cannot open `/dev/hidraw` inside our TV client container; it must be disabled (`SDL_JOYSTICK_HIDAPI=0`) or controllers drop when connected mid-stream.
- Wolf has a known runaway-memory path when a client resumes into a session with torn-down pipelines; every Wolf-related container gets a memory cap.
