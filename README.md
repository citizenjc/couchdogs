<p align="center"><img src="brand/couchdogs-logo.svg" alt="Couchdogs" width="420"></p>

<p align="center"><b>The box under your TV, on the server you already have. Every other screen in the house gets the same home.</b></p>

<p align="center"><img src="docs/images/home.png" alt="The Couchdogs home screen: EmulationStation, Steam, Plex and YouTube, with a controller hint bar" width="860"></p>

Couchdogs turns a Linux home server with a GPU into a living-room console that replaces a TV box (Nvidia Shield, Fire TV). Wire the GPU to the TV over HDMI and it is the box under the TV: a home screen, your apps, your games, a controller. Open the Couchdogs client (or stock Moonlight) on a phone, a handheld or a laptop and you get a home of your own on that screen, or join the one on the TV. Leave a game for hours, come back from another screen, resume. Apps keep running like apps on an OS, not like a stream that ends when you disconnect.

The name says both halves: the **couch** (it is a TV box first) and the **dogs** (a pack: many apps, many screens, one home).

> **Status: early, private.** It runs one household's TV every day. Version 0.1.0 is the first release; see the [roadmap](docs/roadmap.md) for what is done and what is not checked yet.

## What it does

- **A TV box with no keyboard.** Turn on the TV, pick up a controller or remote, you are home. Every screen works with a pad; a remote's number pad types letters, and a remote with a mic types what you say into the search box.
- **Every screen in the house.** Phones, tablets, laptops, handhelds and other TV boxes get their own Couchdogs home over Moonlight, with touch, mouse and keyboard, or join the screen someone else is using. No TV attached? It runs as a household server for those screens alone.
- **Your apps, from a store.** Install EmulationStation, Plex, Jellyfin, YouTube (VacuumTube) or Steam Big Picture once from the built-in store; then they live on the home screen. Apps come from a signed store repo, so anyone can add one.
- **Hard to break.** No action on the TV leaves it dead: quitting an app goes home, a pad that drops reconnects, every app has a memory limit so the server's other services keep running.
- **Your data in plain folders.** One install folder holds settings, saves and pairings; back up `data/` and you have everything. ROMs, media and games stay where they are.

<table>
<tr>
<td><img src="docs/images/store-card.png" alt="The store, with an app's card open"></td>
<td><img src="docs/images/settings.png" alt="Settings"></td>
</tr>
<tr>
<td align="center">The store</td>
<td align="center">Settings</td>
</tr>
</table>

## Get started

You need a Linux machine with Docker Compose and a GPU (AMD, Intel or NVIDIA). A TV on that GPU is optional.

```
curl -fsSL https://raw.githubusercontent.com/citizenjc/couchdogs/main/install.sh | DRY=0 bash -s -- ~/couchdogs
cd ~/couchdogs && docker compose up -d
```

Setup finds the GPU, the TV and its sound, and asks where your data and library go. Then pair your devices: the TV shows a "Pair <name>?" card, you type the PIN with the pad. The full guide, with the install folder, building from a clone, remotes and moving from Wolf, is in [docs/install.md](docs/install.md). Recommended host settings: [docs/host-setup.md](docs/host-setup.md).

On other screens, install the [Couchdogs client](client/README.md) (Windows, macOS, Linux, Android): it finds the server on the LAN and opens straight into its home.

## How it is built

Couchdogs is built from good parts, each credited: [Gamescope](https://github.com/ValveSoftware/gamescope) drives the TV, [Servo](https://servo.org/) shows the home screen, our own Moonlight server is built on [Wolf](https://github.com/games-on-whales/wolf)'s protocol code, [inputtino](https://github.com/games-on-whales/inputtino) makes the virtual pads, and the [Games on Whales](https://games-on-whales.github.io/) Wildlife images are the recipes for installing each app on our own base image. The [architecture](docs/architecture.md) shows how they fit.

## Contributing

Couchdogs welcomes help: code, testing on hardware we do not have (other GPUs, TVs, remotes, surround sound), and new apps for the store. Start with [CONTRIBUTING.md](CONTRIBUTING.md). An app is a recipe in the [store repo](https://github.com/citizenjc/couchdogs-store) (private for now), not a change here.

## Support the project

If Couchdogs replaced a box under your TV, you can sponsor it with [GitHub Sponsors](https://github.com/sponsors/citizenjc). Couchdogs stands on Games on Whales, Moonlight, Gamescope and Servo: supporting them helps too.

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
| [docs/install.md](docs/install.md) | Installing, the install folder, first start, remotes, moving from Wolf |
| [docs/host-setup.md](docs/host-setup.md) | Host settings we recommend but never apply |
| [docs/architecture.md](docs/architecture.md) | Layers, data flow, what is ours vs upstream |
| [docs/roadmap.md](docs/roadmap.md) | Goals, milestones and open questions |
| [docs/upstream.md](docs/upstream.md) | The Games on Whales ecosystem, known gaps with evidence, what we send upstream |
| [docs/releasing.md](docs/releasing.md) | Cutting a release |
| [docs/decisions/](docs/decisions/) | Decisions (ADRs) |
| [CONTRIBUTING.md](CONTRIBUTING.md) | How to help |
| [AGENTS.md](AGENTS.md) | How to work in this repo (people and AI agents) |

The same docs become a website ([mkdocs.yml](mkdocs.yml), ADR 0044) once the repo is public.
