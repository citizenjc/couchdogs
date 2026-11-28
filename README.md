# Couchdogs

A living-room console that replaces a TV box (Nvidia Shield, Fire TV) and stays reachable from every other screen in the house.

Plug it into the TV over HDMI and it is the box under your TV: a home screen, your apps, your games, a controller. Open Moonlight on a phone, a handheld or a laptop and you get the same home screen and the same running session. Leave a game for hours, come back from another screen, resume. It behaves like apps running on an OS, not like a stream that ends when you disconnect.

The name says both halves: the **couch** (it is a TV box first) and the **dogs** (a pack: many apps, many screens, one home).

Couchdogs is built from good parts, each credited: [Gamescope](https://github.com/ValveSoftware/gamescope) drives the TV, [Servo](https://servo.org/) shows the home screen, and the [Games on Whales](https://games-on-whales.github.io/) project gives the Moonlight protocol code from [Wolf](https://github.com/games-on-whales/wolf), the virtual pads ([inputtino](https://github.com/games-on-whales/inputtino)) and, through its Wildlife images, the recipes for installing each app on our own base image (they live in the [store repo](https://github.com/citizenjc/couchdogs-store), private for now, ADR 0030). Remote devices reach our own Moonlight server, built on Wolf's protocol code (M6, [design](docs/superpowers/specs/2026-11-14-own-core-design.md), ADR 0011, 0012).

> Status: private, early. The owner's TV runs from the Compose stack in `stack/` (M5): Gamescope drives HDMI, our home screen runs in our own Servo browser, and our runner and pad daemon start apps (ES-DE, Plex) and own the pads. Remote devices get a screen of their own from our own Moonlight server (M6) and can join each other's screens, with touch, mouse and keyboard; apps come from a signed store repo (M7, ADR 0030); an install can run with no TV (ADR 0032). Wolf is gone from the stack. See [docs/roadmap.md](docs/roadmap.md).

## Who it is for

First user: the owner, on a home server with an AMD GPU wired to the TV, shared with other services (camera recording, media server). Later: anyone with a home server wired to a TV who wants a TV box that every other screen in the house can reach.

## Goals

1. **TV-box experience on HDMI.** Turn on the TV, pick up the controller, you are on the home screen. Nothing on screen should ever require a keyboard.
2. **Same session everywhere.** Any Moonlight client sees the same home screen and can join or resume the running session.
3. **Your apps, not every app.** The home screen shows only what you installed. A store lists what is available (Plex, Jellyfin, YouTube, Steam, ES-DE, ...); pick once to install, then it lives on the home screen.
4. **Controller-first.** A pairing screen for Bluetooth controllers; controllers that connect mid-session just work.
5. **Unbreakable session.** No button on the TV leaves the box in a dead state (in the prototype, quitting Wolf UI on the TV left HDMI dead).
6. **Console defaults.** One app full screen at a time; memory limits so one runaway app cannot freeze the host.
7. **Direct HDMI output.** When the GPU has the TV attached, show frames directly instead of encode then decode on the same machine (better picture, less GPU load, a path to HDR and audio passthrough).

## Non-goals

- Writing our own video encoder or the apps' own code; we use libavcodec and upstream apps, installed the way the Wildlife images do.
- Multi-host or Kubernetes deployments (Games on Whales' Fenrir covers that).
- A general desktop. Couchdogs is a console.

## Anti-goals (a failure even if it technically works)

- A pile of host hacks only the author can maintain. Everything must be reproducible from this repo.
- Code copied without credit or against its licence.
- A rewrite that never reaches the TV: each replacement is checked on the TV before it ships (rollback is the host's backup, not a second path kept in the stack).
- Needing SSH to recover from a normal TV action (quitting an app, a controller disconnecting).
- Freezing the host's other services because a game misbehaved.

## Try it

Needs a Linux host with Docker Compose and a GPU. With a TV on that GPU over HDMI or DisplayPort (AMD, Intel or NVIDIA; NVIDIA needs the NVIDIA Container Toolkit, see [docs/host-setup.md](docs/host-setup.md)) it is the box under the TV. With no TV it is a household that every Moonlight client reaches: `./couchdogs setup` finds no output, says so, and sets the install up without one (ADR 0032).

### Install folder

An install is one folder anywhere, holding `compose.yml`, `.env`, `couchdogs`, `data/` and `library/`. Images come from ghcr.io (`ghcr.io/citizenjc/couchdogs-<x>:latest`); nothing is built.

```
curl -fsSL https://raw.githubusercontent.com/citizenjc/couchdogs/main/install.sh | DRY=0 bash -s -- ~/couchdogs
```

Without `DRY=0` it only prints the plan. It downloads `compose.yml`, `compose.nvidia.yml`, `compose.no-tv.yml`, `.env.example` and `couchdogs` into the folder and runs `./couchdogs setup`. `COUCHDOGS_REF=v1.2.0` takes a release: its images are pinned (`IMAGE_TAG=1.2.0`). By hand: save those five files (`stack/compose.yml`, `stack/compose.nvidia.yml`, `stack/compose.no-tv.yml`, `stack/.env.example`, `couchdogs`), `chmod +x couchdogs`, run `./couchdogs setup`. The script and the pulls need the repository and its packages to be public; CI publishes the images when a `v*` tag is pushed ([docs/releasing.md](docs/releasing.md)). Then `docker compose up -d` in the folder (moving from Wolf? set `WOLF_DIR` and run `import-wolf` first, see [Moving from Wolf](#moving-from-wolf)). Update with `docker compose pull && docker compose up -d --remove-orphans` (it stops containers of services that no longer exist, such as an older install's Wolf). An install made before `TV` existed keeps its TV on update with nothing to do; to set one up without a TV, save `compose.no-tv.yml` beside `compose.yml` first, then run setup.

`./couchdogs setup` finds the GPU, its HDMI sound and the TV's resolution, asks for two folders, writes `.env` and creates the folders. On a TV above 1080p it measures the encoder at the TV's size once and picks that size or 1080p; Settings > Resolution on the TV changes it later. With no output connected it says "No TV found", asks once, writes `TV=off` and picks the GPU by its render node instead: device screens and the encoder need a GPU, not a TV, and the TV's own settings (`TV_RESOLUTION`, `TV_FPS`, `TV_KMS_CONNECTOR_NAME`, `SOUND_CARD`) keep their defaults so turning a TV on later is setup again.

```
<install folder>/
  compose.yml  compose.nvidia.yml  compose.no-tv.yml  .env  couchdogs
  data/                  DATA_DIR: everything Couchdogs keeps
    apps/<app id>/       each app's settings and saves (es-de, plex, jellyfin, steam, vacuumtube)
    server/              pairing: certificate, key, paired devices (mode 0700)
    runner/              the sign-in code's key, household settings, the verified store
  library/               LIBRARY_DIR: yours, mostly read-only for the apps
    roms/  bios/  media/  games/
```

Back up `DATA_DIR` and you have every pairing, setting and save. Move any folder with `DATA_DIR`, `LIBRARY_DIR` or a per-folder override (`ROMS_DIR`, `BIOS_DIR`, `MEDIA_DIR`, `GAMES_DIR`), or leave a symlink in its place. A symlinked per-system folder inside `roms` is mounted by its target. Docker never creates these folders for an app (it would make them root-owned): setup makes them (run as root, it gives a `games` folder it creates to uid 1000, the app user, so Steam can install there), and a container whose folder is missing stops with a message naming it. Apps get library folders as Docker mounts that refuse a missing folder: a missing optional one (media, games) is left out with a log line, a missing required one (BIOS for ES-DE) stops the launch naming the setting, and a ROM system whose link points nowhere is left out so the other systems still play. The runner's own read-only views (`LIBRARY_DIR` and its `roms`) are plain Docker binds, so if the library share is not mounted when the stack starts they can appear as empty folders; mount the share first. Every variable is in [stack/.env.example](stack/.env.example). Rebuildable state (Docker's client config, the store's base-image cache) is in the volume `couchdogs-runner-cache`, not in `DATA_DIR`.

### From a clone

1. `git clone` this repo on the host.
2. `./couchdogs setup` (writes `stack/.env`, data and library default to `stack/data` and `stack/library`).
3. Build the images with a capped buildx builder ([stack/images/README.md](stack/images/README.md)) and set `IMAGE_PREFIX=`, `IMAGE_TAG=local` and `COMPOSE_FILE=compose.yml:compose.build.yml` in `stack/.env` so `up` finds them. `up` never builds: a missing image stops it with an error. After updating, rebuild the images whose folders changed.
4. `cd stack && docker compose up -d --remove-orphans`.

### After the first start

1. With a TV, Gamescope takes it and the home screen comes up on it; our server answers remote Moonlight devices ([docs/architecture.md](docs/architecture.md)). With no TV (`TV=off`) those two services are not in the stack at all: every home is a remote device's own, and the first device that connects meets the first-run wizard.
2. Pair a remote Moonlight device (phone, handheld): add the host in Moonlight. The TV's home screen shows a "Pair <name>?" card; type the PIN the device shows with the pad (Up/Down change a digit, Left/Right move, A sends). Without a TV, run `./couchdogs pair` on the host: it lists the devices waiting and asks for the PIN (or `./couchdogs pair 1234`, or `./couchdogs pair ID 1234` when several wait).
3. Sign in to the LAN page (pairing and the store from a phone or laptop) with a six-digit code: open Settings on any Couchdogs screen and pick Sign-in code, or with no screen at all run `./couchdogs code` on the host. The code changes every minute and only works while a screen (or that command) shows one. The page is at `http://<host address>:8970` (`WEB_PORT` in `.env`) and uses plain HTTP on the LAN (ADR 0022, ADR 0031).
4. A phone, tablet, laptop, handheld or TV box opens straight into its Couchdogs home with the [Couchdogs client](client/README.md) (Windows, macOS, Linux, Android): it finds this machine on the LAN, pairs with the PIN the TV shows, and connects by itself on every start. One install per device; stock Moonlight from [moonlight-stream.org](https://moonlight-stream.org) keeps working beside it and reaches other hosts. The LAN page's Get the app card links the client's builds.
5. A remote, keyboard or mouse: pair it in Settings, Bluetooth (with nothing connected yet, a remote or pad in pairing mode pairs by itself within a few seconds), or plug it into the host. Its keys reach the app in front, its volume keys change the box's sound, and a number pad types letters by multi-tap (ADR 0038). A phone can type into any screen from the LAN page's Type box. With a remote that has a mic button, open an app's search box, press the mic, and speak: the words are typed into it. Settings > Voice languages picks what it listens for.

### Remotes

There is no HDMI-CEC: the TV's own power, volume and input come from a remote that learns the TV's IR codes. A BOXPUT BPR3S (Bluetooth, with a number pad) is the suggested remote: its Power, Volume and Input keys send IR, the rest goes over Bluetooth. IR learning copies NEC remotes reliably; Samsung and LG are known to work only on those four keys, and other brands are not confirmed, so check that learning works within the return window. The cheapest option, an MX3 air mouse, needs a 2.4 GHz USB dongle (no Bluetooth) and is built less well.

### Moving from Wolf

Wolf itself is not part of the stack. Two steps, both optional and both copy only. Do both before the first `docker compose up`: a server that starts without `WOLF_DIR` makes its own identity, and Wolf's devices would need a new PIN.

- Pairings: set `WOLF_DIR` in `.env` to Wolf's data folder. On its first start the server imports Wolf's certificate, key and pairings from its `cfg/` folder, once, so devices paired with Wolf keep working without a new PIN; it never replaces an identity devices have already paired with.
- App profiles (ES-DE and Steam settings and saves from Wolf UI's `user` profile): `./couchdogs import-wolf <Wolf data folder>`. It is a dry run that lists what it would copy, skip and leave behind (other profiles are listed as not copied); add `DRY=0` to copy `WolfES-DE` to `data/apps/es-de` and `WolfSteam` to `data/apps/steam`. It never merges or deletes: an app folder that already has files is skipped, a copy goes through `data/apps/.<id>.importing` (left behind if it fails; remove it and run again), and it refuses while an app is running. An app folder that holds only empty folders (an app's first start) is replaced. Steam's installed games (`steamapps`) are not copied: the output names the folder to set as `GAMES_DIR`, or move them into `LIBRARY_DIR/games`. Crash dumps (`core`, `core.<pid>`) at the top of a profile are not copied either (one can be tens of GB); the output names them so you can delete them. Sockets and named pipes (Steam's `steam.pipe`) are skipped. If the server already has state while Wolf has paired devices, pairing is skipped and the output says how to import them: `docker compose stop server`, move `server/` in `DATA_DIR` aside by hand, run `import-wolf` again (it never moves or deletes it itself).

An ES-DE profile from Wolf's image may carry custom find rules pointing at that image's `/Applications/*.AppImage` emulators; ES-DE then reports "emulator not found". The ES-DE hook sets such a file aside (`es_find_rules.xml.before-couchdogs`) so ES-DE finds the emulators our image ships.

Recommended host settings are in [docs/host-setup.md](docs/host-setup.md).

## Credits

Code copied or ported into this repo keeps its licence and says where it came from in its header. [NOTICE](NOTICE) lists every third-party part that ships here.

| Part | From | Licence |
|---|---|---|
| `stack/padd/hotplug.py` (udev events, hwdb entry, plug and unplug commands) | [Wolf](https://github.com/games-on-whales/wolf) `dfbcda0`, Games on Whales | MIT |
| `stack/server/third_party/wolf/` (the Moonlight protocol library our own server is built on: crypto, protocol, RTSP parser, `nanors` FEC wrapper) | [Wolf](https://github.com/games-on-whales/wolf) `src/moonlight-protocol` `dfbcda0`, Games on Whales | MIT |
| `fake-udev` (copied from the pinned Wolf image into `padd`) | [Wolf](https://github.com/games-on-whales/wolf), Games on Whales | MIT |
| `stack/server/src/http.{hpp,cpp}` (Wolf's Moonlight HTTP(S) endpoints: the four-phase pairing, serverinfo, launch, resume, cancel, app icon) | [Wolf](https://github.com/games-on-whales/wolf) `src/moonlight-server/rest` `dfbcda0`, Games on Whales | MIT |
| `stack/server/src/rtsp.{hpp,cpp}` (Wolf's RTSP server: OPTIONS, DESCRIBE, SETUP, ANNOUNCE, PLAY, and the StreamConfig an ANNOUNCE negotiates) | [Wolf](https://github.com/games-on-whales/wolf) `src/moonlight-server/rtsp` `dfbcda0`, Games on Whales | MIT |
| `stack/server/src/packetizer.{hpp,cpp}` (Wolf's Moonlight packetizer: RTP packet layout, video frame splitting, Reed-Solomon FEC, AES-encrypted audio, without GStreamer) | [Wolf](https://github.com/games-on-whales/wolf) `src/moonlight-server/gst-plugin` `dfbcda0`, Games on Whales | MIT |
| `stack/server/src/stream.{hpp,cpp}` (Wolf's RTP ping socket and its paced video send, on our capture and packetizer) | [Wolf](https://github.com/games-on-whales/wolf) `src/moonlight-server/rtp`, `src/moonlight-server/streaming` `dfbcda0`, Games on Whales | MIT |
| `stack/server/src/control.{hpp,cpp}` (Wolf's ENet control channel: the encrypted input stream, IDR requests and the termination packet, with the pads handed to padd) | [Wolf](https://github.com/games-on-whales/wolf) `src/moonlight-server/control` `dfbcda0`, Games on Whales | MIT |
| mDNS packet code under the server's own LAN announcer (fetched at build time by `stack/server/CMakeLists.txt`, unmodified; ADR 0041) | [mdns.h](https://github.com/mjansson/mdns) `a569c47`, Mattias Jansson | Unlicense |
| Virtual pads in `padd` (Python bindings built from source) | [inputtino](https://github.com/games-on-whales/inputtino) `d28ec79`, Games on Whales | MIT |
| Quicksand Bold, the home screen's font and the letters of the status pill (its PNGs are drawn from it, `stack/server/brand/`, art in `stack/images/screen/pill.py`) | [Quicksand](https://github.com/andrew-paglinawan/QuicksandFamily), The Quicksand Project Authors (`stack/shell/web/brand/OFL.txt`) | SIL OFL 1.1 |
| Reading real pads in `padd` | [python-evdev](https://github.com/gvalkov/python-evdev) | BSD |
| Which button is which on each pad, in `padd` (`stack/padd/sdlmap.py` reads it, ADR 0014) | [SDL_GameControllerDB](https://github.com/mdqinc/SDL_GameControllerDB) `9d63598`, SDL community | zlib |
| The host's system D-Bus in the runner's Bluetooth and the voice service's BlueZ | [jeepney](https://gitlab.com/takluyver/jeepney) `0.9.0`, Thomas Kluyver | MIT |
| Speech-to-text in the `voice` service (`stack/voice/stt.py`) | [faster-whisper](https://github.com/SYSTRAN/faster-whisper) `1.2.1`, SYSTRAN | MIT |
| The speech model baked into the `voice` image | [Whisper](https://github.com/openai/whisper) `base` weights, OpenAI (published as [Systran/faster-whisper-base](https://huggingface.co/Systran/faster-whisper-base) `ebe41f7`) | MIT |
| The inference engine under faster-whisper | [CTranslate2](https://github.com/OpenNMT/CTranslate2), OpenNMT | MIT |
| The remote's voice protocol (ATVV, in `stack/voice/atvv.py`) | Google's Android TV Voice protocol, spoken here from the wire, not copied | protocol: Google's; code: ours |
| Base image entrypoint and device groups (`stack/images/base/`) | Wildlife base image ([gow](https://github.com/games-on-whales/gow) `c6f3f3d`), Games on Whales | MIT |
| App icons on the home screen (the store repo's `apps/<id>/`, served from the signed index) | Each app's own icon: ES-DE's from its AppImage ([ES-DE](https://es-de.org), MIT), Plex's from the Plex HTPC Flatpak (Plex trademark, shown only to open Plex), VacuumTube's from its app ([VacuumTube](https://github.com/shy1132/VacuumTube), MIT), Jellyfin's from Jellyfin Desktop ([jellyfin-desktop](https://github.com/jellyfin/jellyfin-desktop), GPL-2.0), Steam's from Valve's launcher (Valve trademark, shown only to open Steam) | as the app |
| The Store icon (`stack/shell/web/icons/store.svg`) | **Couchdogs**' own line drawing, the style of every feature icon | ours |
| `stack/shell/web/qrcodegen.js` (the sign-in card's QR code, ADR 0031) | [QR Code generator](https://github.com/nayuki/QR-Code-generator) v1.8.0 `720f62b`, Project Nayuki | MIT |
| How the ES-DE, emulator, Plex HTPC, Jellyfin and Steam images install their apps (the store repo's `apps/<id>/image/`, moved out of `stack/images/` by ADR 0030) | Wildlife app images ([gow](https://github.com/games-on-whales/gow) `c6f3f3d`), Games on Whales | MIT |
| The Couchdogs client for desktop (`client/moonlight-qt/`: a patch series, our icons from `brand/`) | [moonlight-qt](https://github.com/moonlight-stream/moonlight-qt) (pinned in `client/moonlight-qt/UPSTREAM`), the Moonlight Game Streaming Project | GPLv3 |
| The Couchdogs client for Android (`client/moonlight-android/`: a patch series, our icons from `brand/`) | [moonlight-android](https://github.com/moonlight-stream/moonlight-android) (pinned in `client/moonlight-android/UPSTREAM`), the Moonlight Game Streaming Project | GPLv3 |

## Licence

Couchdogs is free software under the [GNU GPL v3.0 or later](LICENSE) (ADR 0043). Code copied in from other projects keeps its own licence ([NOTICE](NOTICE)); the store repo is MIT.

## Docs

| Path | What |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Layers, data flow, what is ours vs upstream |
| [docs/upstream.md](docs/upstream.md) | The Games on Whales ecosystem, known gaps with evidence, what we send upstream |
| [docs/host-setup.md](docs/host-setup.md) | Host settings we recommend but never apply |
| [docs/roadmap.md](docs/roadmap.md) | Milestones and open questions |
| [docs/decisions/](docs/decisions/) | Decisions (ADRs) |
| [AGENTS.md](AGENTS.md) | How to work in this repo (people and AI agents) |
