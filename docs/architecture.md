# Architecture

Couchdogs is built from good parts (ADR 0011). Gamescope drives the TV, our runner starts the apps and our pad daemon owns the pads; Wolf still streams to remote Moonlight devices until our own server replaces it (ADR 0012, see Target and the [design](superpowers/specs/2026-11-14-own-core-design.md)). Closest comparison: LibreELEC (Kodi plus a minimal system, built to be a TV box). It ships as a Docker Compose stack the user runs; fixes are applied inside our containers, never by editing the host (ADR 0004).

## Layers

| Layer | What | Owner |
|---|---|---|
| TV | Gamescope as DRM master on HDMI; the shell and one container per app run inside it as X11 clients; the runner puts one in front; padd feeds the pads into the app in front (ADR 0009, 0013) | **Couchdogs** (Gamescope from Valve, pads with inputtino) |
| Remote streaming | Wolf: Moonlight protocol, sessions, GStreamer encode pipelines, virtual inputs (inputtino), per-session Wayland compositor (gst-wayland-display). Remote devices only; our own server replaces it in M6 (ADR 0012) | Games on Whales, pulled from upstream releases |
| Apps | Our own images on our own base (`stack/images/`): ES-DE with emulators, Plex HTPC | Ours, install methods credited to Wildlife (Games on Whales); our config overlays |
| Shell | Couchdogs home screen, store, pairing screen; on the TV's Gamescope in our Servo kiosk. Remote devices see Wolf UI until our own server shows them the shell (M6) | **Couchdogs** |
| Host integration | Restart policies (the TV comes back by itself), Bluetooth pairing backend, Home Assistant hooks (the runner's control API), memory limits | **Couchdogs** |

## How a frame reaches the TV

```
App (e.g. Dolphin) or the shell, X11 client in its own container
  -> Gamescope in screen-tv (shared /tmp/.X11-unix volume)
  -> KMS/DRM on the GPU's HDMI -> TV
```

No encode, one compositor. Remote clients (phone, handheld) still go through Wolf: the app runs in Wolf's own compositor, Wolf encodes, the device decodes. They do not see the TV's screen until M6.

## Target

```
TV:      Gamescope on HDMI (ADR 0009) -- shell (Servo kiosk) + one container per app
Remote:  our Moonlight server (ADR 0012) -- own headless Gamescope per device, or join the TV
Pads:    one daemon grabs every pad and feeds a virtual pad into the app in front (ADR 0013)
Apps:    recipes started by our runner, with memory caps (ADR 0013)
```

No encode for the TV, one compositor per screen, one app ("Couchdogs") in every Moonlight client. The TV part is built (M5); Wolf and `wolf-config` stay for remote devices until M6. Design and open questions: [own-core design](superpowers/specs/2026-11-14-own-core-design.md).

## The stack (`stack/`)

| Piece | What |
|---|---|
| `compose.yml` | `docker compose up -d` starts the TV (`screen-tv`, `shell`, `runner`, `padd`) and, for remote devices, `wolf-config` and `wolf` (upstream, pinned by digest, 4 GB cap). Profile `build`: the image builds (`*-image`), never started by `up`; runtime services use `pull_policy: never`, so a missing image fails instead of building on the host ([stack/images/README.md](../stack/images/README.md)) |
| `wolf-config/` | One-shot run before Wolf, for remote devices: writes ES-DE into profile `user` of Wolf's `config.toml` (memory cap, ROM, BIOS and overlay mounts), adds a memory cap to Wolf UI (`WOLF_UI_MEM_LIMIT`), and removes the shell entry older versions wrote into the Moonlight profile; everything else stays as Wolf wrote it. Needed because Wolf's config has no includes and app mounts need host paths |
| `rom-aliases` | Maps ROM folder names from other schemes (RomM, Batocera, full names) to ES-DE system names; each folder is mounted read-only under its ES-DE name, never renamed |
| `overlays/` | `cont-init/50-couchdogs.sh` runs as root inside the app container before the app starts (upstream images source `/etc/cont-init.d/*.sh`) and sets only our keys in Dolphin's config, plus per-game files in `GameSettings/`. `es-de/startup-app.sh` replaces the image's launch script (ADR 0005). `cont-init/40-couchdogs-udev.sh` prepares `/run/udev` for padd (below) |
| `shell/` | The home screen (ADR 0010): `kiosk/` is our Servo browser (Rust), built by compose's `shell-image` service into `couchdogs-shell:local`. `server.py` (Python standard library) serves `web/` on 127.0.0.1 inside the `shell` container and passes the page's calls to the runner (`POST /api/home` puts the shell back in front without stopping anything). The page works with a pad or a TV remote, and its bottom line shows the pad button and remote key for each action: arrows move, A / OK plays or resumes, Start / Menu opens Options (Play or Resume, Stop when running), B / Back closes a card. Starting shows a card (icon, name, sliding bar) until the runner says the app is `shown`, polling every 500 ms, with an error card after 60 s; Back on it goes Home and leaves the app running. While an app is in front the pads go to that app, so on a pad the Home button (Guide) is the way back. A stopping tile fades with a spinning ring until the app is gone. A launch that needs room asks in the same kind of card. `screen-entry.sh` starts both and restarts the kiosk when it exits |
| `screen/entry.sh` | The `screen-tv` service (image `couchdogs-screen:local`): starts PipeWire, WirePlumber and pipewire-pulse as root in `/run/couchdogs` (volume `couchdogs-tv-run`, open to uid 1000 in the app containers), sets the default sink to `SOUND_CARD`'s HDMI (or `SCREEN_AUDIO_SINK`), then runs Gamescope as DRM master on the connected output of `DRI_CARD` (or `TV_KMS_CONNECTOR_NAME`). The shell and the apps are X11 clients in their own containers through the `couchdogs-tv-x11` volume; Gamescope's Xwayland admits only root, so its child runs `xhost +si:localuser:#1000` for the apps (refused, SDL falls back to an offscreen window: sound, no picture) |
| `runner/` | The runner (ADR 0013): starts one container per app from `recipes/*.yaml` (own images, memory cap, household folders from `<NAME>_DIR` in `.env`, extra privileges only through a recipe's `security` block), keeps every app it starts within `COUCHDOGS_MEM_BUDGET` (a launch that does not fit offers to stop the oldest app), and puts the shell or an app in front through Gamescope's X11 root properties. Its API is below |
| `padd/` | The pad daemon (ADR 0013, M5). Grabs every real pad (Bluetooth LE pads sit on uhid and count; uinput devices and Wolf's "Wolf ..." pads for remote clients do not), reads it with python-evdev with the pad's layout from SDL_GameControllerDB (`sdlmap.py`, ADR 0014; a pad not in it is read as xpad) and feeds one inputtino virtual Xbox pad per player into the app container in front (`router.py`; Guide goes Home through the runner). The virtual pad keeps Wolf's name and ids, so emulator mappings made for Wolf keep working. Pads appear in the app the way Wolf does it (`hotplug.py`, ported from Wolf): `mknod` the node, write the udev hwdb file and send the uevent with Wolf's `fake-udev`, which padd copies into the `couchdogs-tools` volume. Plugging runs on its own thread, never on a pad's reader: it is several `docker exec` calls, slow while an app starts, and a blocked reader lost whole presses (Guide included); padd logs how long each plug took, and every Guide press: the raw key down/up and any events the kernel dropped, then what the router made of it (held time and outcome: home, tap passed to the app, or already home), so a "Home did nothing" report can be matched against `docker logs -t`. Every player's pad is plugged as soon as a container comes to the front, and a newly connected pad's at once, so pads are in before the first press; such a pad starts at rest (a button held from the app left behind must not arrive pressed) and the first event still plugs a missing one. Pads die with padd, so on stop (SIGTERM) padd sends every container the "remove" for its pads, and before reusing a node name still in a container it sends that name's "remove" first: gilrs (the shell) ignores an "add" for a name whose dead pad it never saw go, which left the shell without a pad after a padd restart. Sending the uevent needs `NET_ADMIN` in the receiving container, so the shell and every app get it (each in its own bridge network namespace, as Wolf does). `overlays/cont-init/40-couchdogs-udev.sh` prepares `/run/udev` in every app so libudev listens. The runner tells padd which container is in front (`POST /front`, `/forget` on port 8990) at start, on every switch and again every second, so a restarted padd routes again within a second; when that name now belongs to a recreated or restarted container (Docker Id or start time changed), padd forgets its old pads and plugs them in again |
| `server/` | Our own Moonlight server (ADR 0012, M6a in progress): C++ built on Wolf's MIT protocol library vendored in `third_party/wolf/` (its `ORIGIN` has the commit, the copied paths and what we changed; `compat/` is the one logger interface Wolf's RTSP parser needs), packaged by compose's `server-image` service into `couchdogs-server:local`. Its `Dockerfile` has `build`, `test` and `runtime` (Debian trixie, pinned by digest) stages; `test.sh` builds the `test` stage with the capped buildx builder and runs ctest there. Its state directory holds `cert.pem`, `key.pem` (0600), `uniqueid`, `hostname` and `clients.json`; `import_wolf.py` seeds it once from Wolf's `config.toml` and `cert.pem`, so already-paired devices need no new PIN. `src/http.{hpp,cpp}` serves the Moonlight endpoints on `BASE_PORT` (plain: serverinfo before pairing, pairing, the PIN) and `BASE_PORT - 5` (TLS: serverinfo, applist with the single app `Couchdogs`, launch, resume, cancel, the app icon), accepting a device only when its certificate is one in `clients.json`; `POST /pin` answers only on the loopback address (M6b moves it into the shell), and the app icon is our brand mark (`stack/brand`) baked into the binary at build time. Launch, resume and cancel go through `Sessions` (Task 8), so nothing here starts a screen. `src/rtsp.{hpp,cpp}` serves RTSP on `BASE_PORT + 21` and matches every request to its device by the connecting client's address, never by anything the request names; SETUP advertises video `BASE_PORT + 111`, audio `+211` and control `+10` and hands the client its launch's 16-byte ping payload (video and audio) and ENet connect data (control), so the stream layer can recognise the device by more than its address, and ANNOUNCE becomes one `StreamConfig` (codec, size, fps, bitrate, FEC, colour, audio) for that device, refusing AV1. `src/packetizer.{hpp,cpp}` splits an encoded frame (or an Opus packet) into the RTP packets, Reed-Solomon FEC and AES-encrypted audio a Moonlight client expects, keeping Wolf's bytes without its GStreamer elements, so the stream layer (Tasks 6 to 8) only has to encode, write to the socket and keep time. The entry point is a placeholder until Tasks 5 to 10 of the M6a plan land |
| `../couchdogs setup` | Detects the TV's GPU, render node, HDMI sound card and resolution from `/sys`; writes `stack/.env`. A rewrite keeps the data folders and choices from the old `.env` (only the settings `.env.example` lists) |

### Runner API

Internal, for the shell and padd on the compose network (port 8980, not published, no token): `GET /home` (apps for the page: each with `running`, `front` (the runner put it in front) and `shown` (also focused by Gamescope, as of the last 1 s pass: its window is really on screen)), `POST /home` (shell in front), `POST /launch {app_id, confirm_stop?}` (answers `started`, `front`, or `needs_stop` with the apps that would have to stop for memory), `POST /stop {app_id}`. Control, for Home Assistant (port 8960 inside, published on `TV_CONTROL_PORT`, only when `TV_CONTROL_TOKEN` has at least 16 characters, `Authorization: Bearer <token>`): `GET /status`, `POST /restart` (restarts `screen-tv`), `POST /home`, `POST /stop-front`. It took over the old TV supervisor's control (ADR 0006); the URL and token stayed the same.

Things that are easy to get wrong:

- **Config reload.** Wolf reads `config.toml` only at start, and a second `up` does not restart a running Wolf. After `wolf-config` changes the file (new ROM folder, new `.env`), run `docker compose stop wolf && docker compose up -d`. On a fresh install Wolf writes its default config on first start, so the ES-DE entry appears after the second `up`.
- **Why a start hook for app fixes.** Mounting our config files read-only would stop the app saving its own settings (Dolphin writes its config on exit), and derived images would need rebuilding on every upstream release. The hook runs before the app starts, so it never races the app's own writes, and it sets only our keys.
- **Restarting one TV service.** Name it (`docker compose restart screen-tv`): a plain `docker compose stop` or `restart` also stops Wolf, which drops every remote device mid-game.
- **Moving an existing Wolf install.** Point `COUCHDOGS_DATA` at the existing folder so pairing and saves stay. `wolf-config` backs up `config.toml` as `config.toml.before-couchdogs-<date>` before its first change.

## Components we own (planned)

1. **Shell app**: controller-driven home screen + store + pairing UI (shown by our Servo kiosk, ADR 0010). Home screen built in M3 (`stack/shell/`); store and pairing to come.
2. **Store catalogue**: a list of available app definitions (our own images, see `stack/images/`) with our config overlays (memory limits, compositor choice, controller mappings).
3. **Unbreakable TV**: Gamescope, the shell, the runner and padd restart by themselves (`restart: unless-stopped`); the runner brings the shell back when the app in front exits and serves the Home Assistant control (ADR 0013). This replaced the TV supervisor of M2 (ADR 0006).
4. **App config overlays**: per-app defaults (Dolphin, pad mappings). Applied before the app starts, because these apps rewrite their config on exit. Built for ES-DE in M0 (`stack/overlays/`).
5. **Host profile**: memory limits (in the stack), OOM policy and VM startup (documented in `docs/host-setup.md`, not applied).

## Known constraints

- One AMD GPU on the host, shared with other services that use it for video decode and transcoding (details in `AGENTS.local.md`).
- Wolf containers must be able to reach `/dev/dri`, `/dev/input`, `/dev/uinput`; controllers connect over Bluetooth to the host.
- Wolf has a known runaway-memory path when a client resumes into a session with torn-down pipelines; every container gets a memory cap.
