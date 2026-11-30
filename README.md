<p align="center"><img src="brand/couchdogs-logo.svg" alt="Couchdogs" width="440"></p>

<h3 align="center">A living-room console for your home server.<br>The box under your TV, and a home on every screen in the house.</h3>

<br>

Couchdogs turns a Linux machine with a GPU into the thing under your TV: turn the TV on, pick up a controller or a remote, and you are on a home screen with your games, Plex, YouTube and the rest. The same machine gives every phone, tablet, laptop and handheld in the house a home of its own over Moonlight, and any screen can join another one. Apps keep running when you walk away: start a game on the TV, pick it up later on the handheld.

<p align="center"><img src="docs/images/home.png" alt="The Couchdogs home screen: EmulationStation, Plex, RTP Play, Spotify, Steam, YouTube and YouTube Music, then Join, Store and Settings" width="860"></p>

> **Status: early.** Couchdogs runs one household's TV every day and 0.1.0 is its first release. Some hardware has never been tried (see [What you need](#what-you-need)); the [roadmap](docs/roadmap.md) lists what is done and what is not.

## What you can do with it

- **Use it like a TV box.** The TV wakes to the home screen. Everything works with a controller or a remote: no keyboard, no mouse, no desktop. A remote's number pad types letters, and a remote with a mic types what you say into a search box.
- **Give every screen a home.** Open the Couchdogs app on a phone, laptop or handheld and you get your own home screen, running on the server, with touch, mouse and keyboard. Each screen runs its own apps at the same time. Pairing is a PIN typed on the TV, and the Moonlight app you may already have connects too.
- **Join another screen.** Pick Join to see what the TV and every device are playing, then join one: you see its picture, hear its sound, and your controller becomes another player there. Watch the TV's Plex from the bedroom, or join a friend's game on the handheld. The TV can join a device too.

  <p align="center"><img src="docs/images/join.png" alt="The Join page: the TV playing Plex, a handheld in EmulationStation, a laptop on its home screen" width="760"></p>

- **Come back where you left off.** Apps are programs running on the server, not a stream that ends when you disconnect. Close the laptop, come back hours later from any screen, resume.
- **Install apps from the store.** It starts with EmulationStation (with emulators), Plex, Jellyfin, YouTube, Spotify and Steam Big Picture. The home screen shows only what you installed. Apps are recipes in a signed [store repo](https://github.com/citizenjc/couchdogs-store), so the list grows as people add them. Missing one? [Ask for it](https://github.com/citizenjc/couchdogs-store/issues/new?template=app-request.yml).

- **Run it from your phone.** A page on your home network pairs devices, installs apps and types into any screen, behind a six-digit code the TV shows.
- **Quit anything without fear.** Quitting an app takes you home, a controller that drops reconnects, and every app has a memory limit, so a crashing game cannot take down the server or the other services on it.

<table>
<tr>
<td width="33%"><img src="docs/images/es-de.png" alt="EmulationStation open full screen on the TV"></td>
<td width="33%"><img src="docs/images/store-card.png" alt="The store, with an app's card open"></td>
<td width="33%"><img src="docs/images/settings.png" alt="Settings"></td>
</tr>
<tr>
<td align="center">An app on the TV</td>
<td align="center">The store</td>
<td align="center">Settings</td>
</tr>
</table>

## What you need

| | |
|---|---|
| **Server** | Linux with Docker Compose and a GPU. AMD is tested; Intel and NVIDIA should work but are not tried yet. It can share the machine with your other services. |
| **A TV (optional)** | Wired to that GPU (HDMI or DisplayPort), with no streaming in between. Without one, Couchdogs serves your other screens only (built, not yet tried on a real install). |
| **Other screens** | The [Couchdogs app](docs/get-the-app.md) for Windows, macOS, Linux and Android. Other Moonlight apps (iPhone, iPad, Apple TV) should connect too; not tried yet. |
| **Controllers and remotes** | Bluetooth and USB controllers, remotes, keyboards and mice. A phone can type into any screen. |

## Get started

```
curl -fsSL https://raw.githubusercontent.com/citizenjc/couchdogs/main/install.sh | DRY=0 bash -s -- ~/couchdogs
cd ~/couchdogs && docker compose up -d
```

Setup finds the GPU and the TV, and asks where your data and your library (ROMs, media, games) go. Everything Couchdogs keeps stays in one folder: back it up and you have it all.

Step by step: [Install](docs/install.md), then [Get the app](docs/get-the-app.md). Questions: [FAQ](docs/faq.md).

## Built on open source

[Gamescope](https://github.com/ValveSoftware/gamescope) drives the TV and every screen, [Servo](https://servo.org/) draws the home screen, [Moonlight](https://moonlight-stream.org) is the app on your devices, and the [Games on Whales](https://games-on-whales.github.io/) project supplies the streaming protocol code from [Wolf](https://github.com/games-on-whales/wolf), the virtual controllers ([inputtino](https://github.com/games-on-whales/inputtino)) and the app recipes the store builds on. Every part is credited [below](#credits); [docs/architecture.md](docs/architecture.md) shows how they fit.

## Contributing

Help is welcome: code, docs, testing on hardware we do not have (Intel and NVIDIA GPUs, other TVs, remotes, surround sound), and new apps for the store. Start with [CONTRIBUTING.md](CONTRIBUTING.md). A new app is a recipe in the [store repo](https://github.com/citizenjc/couchdogs-store), not a change here.

## Support the project

If Couchdogs replaced the box under your TV, you can support it on [GitHub Sponsors](https://github.com/sponsors/citizenjc). The projects it is built on deserve support too.

## Credits

Code copied or ported into this repo keeps its licence and says where it came from in its header. [NOTICE](NOTICE) lists every third-party part that ships here. The images we publish carry a generated list of what each one bundles, with its licence and source, at `/usr/share/licenses/couchdogs/THIRD-PARTY.md` (ADR 0045).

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
| mDNS packet code under the server's own LAN announcer (fetched at build time by `stack/server/CMakeLists.txt`, unmodified) | [mdns.h](https://github.com/mjansson/mdns) `a569c47`, Mattias Jansson | Unlicense |
| Virtual pads in `padd` (Python bindings built from source) | [inputtino](https://github.com/games-on-whales/inputtino) `d28ec79`, Games on Whales | MIT |
| Quicksand Bold, the home screen's font and the letters of the status pill (its PNGs are drawn from it, `stack/server/brand/`, art in `stack/images/screen/pill.py`) | [Quicksand](https://github.com/andrew-paglinawan/QuicksandFamily), The Quicksand Project Authors (`stack/shell/web/brand/OFL.txt`) | SIL OFL 1.1 |
| Reading real pads in `padd` | [python-evdev](https://github.com/gvalkov/python-evdev) | BSD |
| Which button is which on each pad, in `padd` (`stack/padd/sdlmap.py` reads it) | [SDL_GameControllerDB](https://github.com/mdqinc/SDL_GameControllerDB) `9d63598`, SDL community | zlib |
| The host's system D-Bus in the runner's Bluetooth and the voice service's BlueZ | [jeepney](https://gitlab.com/takluyver/jeepney) `0.9.0`, Thomas Kluyver | MIT |
| Speech-to-text in the `voice` service (`stack/voice/stt.py`) | [faster-whisper](https://github.com/SYSTRAN/faster-whisper) `1.2.1`, SYSTRAN | MIT |
| The speech model baked into the `voice` image | [Whisper](https://github.com/openai/whisper) `base` weights, OpenAI (published as [Systran/faster-whisper-base](https://huggingface.co/Systran/faster-whisper-base) `ebe41f7`) | MIT |
| The inference engine under faster-whisper | [CTranslate2](https://github.com/OpenNMT/CTranslate2), OpenNMT | MIT |
| The remote's voice protocol (ATVV, in `stack/voice/atvv.py`) | Google's Android TV Voice protocol, spoken here from the wire, not copied | protocol: Google's; code: ours |
| Base image entrypoint and device groups (`stack/images/base/`) | Wildlife base image ([gow](https://github.com/games-on-whales/gow) `c6f3f3d`), Games on Whales | MIT |
| App icons on the home screen (the store repo's `apps/<id>/`, served from the signed index) | Each app's own icon: ES-DE's from its AppImage ([ES-DE](https://es-de.org), MIT), Plex's from the Plex HTPC Flatpak (shown only to open Plex; Plex and the Plex logo are trademarks of Plex, Inc.), YouTube's, YouTube Music's and RTP Play's drawn for Couchdogs (a TV with a play mark or a music note, not YouTube's or RTP's logo), Jellyfin's from Jellyfin Desktop ([jellyfin-desktop](https://github.com/jellyfin/jellyfin-desktop), GPL-2.0), Steam's from Valve's launcher (Valve trademark, shown only to open Steam), Spotify's from its Flathub package ([com.spotify.Client](https://github.com/flathub/com.spotify.Client) `a3afae1`, Spotify trademark, shown only to open Spotify) | as the app |
| `stack/shell/web/qrcodegen.js` (the sign-in card's QR code) | [QR Code generator](https://github.com/nayuki/QR-Code-generator) v1.8.0 `720f62b`, Project Nayuki | MIT |
| How the ES-DE, emulator, Plex HTPC, Jellyfin and Steam images install their apps (the store repo's `apps/<id>/image/`, moved there from `stack/images/`) | Wildlife app images ([gow](https://github.com/games-on-whales/gow) `c6f3f3d`), Games on Whales | MIT |
| The Couchdogs client for desktop (`client/moonlight-qt/`: a patch series, our icons from `brand/`) | [moonlight-qt](https://github.com/moonlight-stream/moonlight-qt) (pinned in `client/moonlight-qt/UPSTREAM`), the Moonlight Game Streaming Project | GPLv3 |
| The Couchdogs client for Android (`client/moonlight-android/`: a patch series, our icons from `brand/`) | [moonlight-android](https://github.com/moonlight-stream/moonlight-android) (pinned in `client/moonlight-android/UPSTREAM`), the Moonlight Game Streaming Project | GPLv3 |

## Licence

Couchdogs is free software under the [GNU GPL v3.0 or later](LICENSE). Code copied in from other projects keeps its own licence ([NOTICE](NOTICE)); the store repo is MIT.

## Docs

The guide is at [couchdogs.com](https://couchdogs.com/):

| Using it | |
|---|---|
| [Install](docs/install.md) | What you need, install, update |
| [Get the app](docs/get-the-app.md) | The app for phones, laptops and handhelds, and pairing |
| [Using Couchdogs](docs/using.md) | Controls, the store, joining screens, remotes, settings |
| [Your data](docs/data.md) | Your folders, backups, moving the library |
| [FAQ and troubleshooting](docs/faq.md) | Common questions and fixes |
| [Recommended server settings](docs/host-setup.md) | Host settings we recommend but never apply |

| Working on it | |
|---|---|
| [CONTRIBUTING.md](CONTRIBUTING.md) and [Development](docs/development.md) | How to help, run from a clone, tests |
| [docs/architecture.md](docs/architecture.md) | How the pieces fit |
| [docs/decisions/](docs/decisions/) | Why things are the way they are, one record per decision |
| [docs/roadmap.md](docs/roadmap.md) | What is done and what is next |
| [AGENTS.md](AGENTS.md) | How to work in this repo (people and AI agents) |
