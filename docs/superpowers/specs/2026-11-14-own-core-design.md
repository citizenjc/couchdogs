# Couchdogs core: built from good parts

- Date: 2026-11-14
- Status: approved direction (owner, 2026-11-14); this document turns it into a design. Calls marked **(my call)** were made while writing and are open to change.
- Replaces: the "distribution of Wolf" model (ADR 0001) and the TV-through-Wolf path (ADR 0008).

## Why

The owner's goal: "be the go-to tool for a living-room server on HDMI plus devices around the home", "set once and use everywhere", for media and gaming alike. Rewriting is fine "as long as it is built from good parts"; Wolf is not assumed to be "it", parts of it can be, and inspirations get credit.

What the first year of building on Wolf showed:

1. **Two compositors on the TV.** Each app's Gamescope runs nested inside Wolf's per-session compositor, which composites again, then a consumer copies the picture to HDMI. One Gamescope on HDMI did the same job at about 12% of a core against 53% for Wolf direct mode (ADR 0009 spike).
2. **Wolf's session model is where we crashed.** The handheld OOM (empty `rtsp_fake_ip` matched another client), the `stoul` crash, and `sessions/stop ""` killing the process all came from sessions, lobbies and resume, which a TV box needs in a different shape.
3. **Too many UIs.** Wolf UI, Firefox, Test ball and our shell all show up in Moonlight's app list. The owner wants one UI.
4. **The good parts are separable.** Wolf's Moonlight protocol library, its RTP payloaders and its pairing and control code are MIT and split cleanly from its session model. The Wildlife app images are MIT and run an app directly when no compositor is requested.

## Goals

1. Turn on the TV, pick up a pad, land on the Couchdogs home screen. Nothing ever needs a keyboard or SSH.
2. One place for media and gaming: Plex or Jellyfin, YouTube, ES-DE, Steam (Big Picture, which also covers emulators inside Steam). Kodi is out.
3. Every screen in the house: a Moonlight device sees one app, "Couchdogs", and from there either **joins another screen** (the TV, or a screen another device started: same picture, same game, its pad becomes another player) or gets **its own screen** (its own shell and apps). Joining works both ways: the TV can join a game the handheld started.
4. Home shows installed apps only; a store lists tested recipes; a first-run wizard asks what the household uses and installs that.
5. One app in front at a time, the Home button always returns to the shell, and every container has a memory limit (the host runs other services the house depends on).
6. On the TV: no encode, so HDR and audio passthrough become possible where the GPU and TV allow (to be tested, see "Open").

## Non-goals

- Writing the apps (Plex, emulators) or our own video encoder; we package upstream apps on our own base image and encode with libavcodec (ADR 0015).
- Multi-host or Kubernetes.
- A general desktop.

## Anti-goals (a failure even if it works)

- A pile of host hacks only the author can maintain.
- Code copied without credit or against its licence.
- A rewrite that never reaches the TV: every milestone ends with something on the owner's TV, and the current stack keeps running until its replacement has passed on the TV.

## Approaches considered

| Approach | Trade-off | Verdict |
|---|---|---|
| **A. Own core from good parts** (Gamescope on HDMI, own Moonlight server built from Wolf's MIT code, own runner, own pad daemon) | Most code to own, but every part fits a TV box; no session model we fight | **Picked (owner: "Yes our own from wolf parts")** |
| B. Keep Wolf whole for remote screens, Gamescope only on the TV; Wolf streams the TV through one app with `start_virtual_compositor=false` | Quicker to a first remote stream, no Wolf code change; Wolf UI, its app list, lobbies and the session model stay, and its no-compositor path replaces uinput devices with Wayland ones bound to no display | Runner-up; usable as a stopgap while A's server is built |
| C. Moonshine (Rust Moonlight server) | Lean, but encodes with Vulkan video only (RDNA2 and up, not this GPU) and does not support two clients in one session | Ruled out |
| D. Sunshine or Apollo | One shared desktop for every client, GPLv3, open crash report on this GPU family (Sunshine #5316) | Ruled out |

## Design

```
TV:      [screen tv]  Gamescope --backend drm -e on HDMI + PipeWire
            ├─ shell   (our Servo kiosk, baselayer, appid 769)
            └─ app     (one container per app on our own base image, e.g. ES-DE, Plex)
Remote:  [server]     own Moonlight server (Wolf's protocol lib + payloaders)
            ├─ "own screen": [screen <device>] Gamescope --backend headless + shell + apps
            └─ "join a screen": encode that screen's PipeWire stream
TV joins:  a viewer in [screen tv] shows a remote screen's PipeWire stream
            (local frames, no encode)
Pads:    [padd]       grabs every real pad and every remote pad,
                      feeds virtual pads (inputtino) into the app in front
Apps:    [runner]     starts/stops containers with memory caps from recipes
```

### 1. Screens (Gamescope)

- A **screen** is one Gamescope plus one PipeWire daemon (with its PulseAudio server), in one container we own. The TV screen uses `--backend drm` on the TV's connector; a remote device's own screen uses `--backend headless` at that device's resolution.
- `-e` (embedded mode) on every screen: it is the only mode where an outside program picks the window in front (`GAMESCOPECTRL_BASELAYER_APPID`), the way Steam does on a Steam Deck. The shell window is appid 769 (baselayer), each app gets its own appid.
- Apps reach the screen through a shared runtime dir volume (Wayland socket, `/tmp/.X11-unix`, PipeWire and Pulse sockets), all running as the same UID as the screen.
- **(my call)** Gamescope comes from the Fedora packages of our own base image (the same Fedora release as the pinned Firefox image the TV tests used: 3.16.x, which has the no-modifier fix this GPU needs), `R600_DEBUG=nodcc` kept, `/dev/input` not given to Gamescope (pads go through padd, keyboards are not used).
- TV audio: PipeWire's ALSA sink on the TV's HDMI device. Passthrough needs the app to open the HDMI device directly, which is an open test.
- Proven: Gamescope DRM on the TV at 1080p60 (ADR 0009 spike), Servo kiosk under Gamescope (ADR 0010), focus switching across containers (Open 1). Not proven: the startup spin.

### 2. Shell

- The existing shell (ADR 0007's backend and page, ADR 0010's Servo kiosk) runs once per screen.
- The backend stops talking to Wolf's socket and talks to the runner and padd instead (start app, bring to front, home, list installed recipes).
- New pages: store, first-run wizard, pairing (Moonlight PIN typed with the pad; Bluetooth pads), and on a remote screen a "Join the TV" tile.
- **(my call)** The same pages are reachable from a phone browser on the LAN later (pairing and the wizard from a phone), because they are plain HTML served by the backend. Not in the first milestone.

### 3. Apps: recipes and the runner

- A **recipe** is a small file: image (pinned digest), how to launch (command, env, the app runs straight into our screen as an X11 client), memory limit, devices, mounts (named household folders such as `roms` or `media`, mapped to host paths in `.env`; recipes never hold host paths), pad rules, and the config overlay hook we already use (`cont-init`, ADR 0005).
- First catalogue: ES-DE, Steam Big Picture (`-gamepadui`), Plex HTPC, Jellyfin Desktop, YouTube through VacuumTube. Every app image is built on **our own base image** (owner, 2026-11-14: "it was supposed to be our own base"): pinned Fedora, user `retro` 1000, a `cont-init` entrypoint that drops privileges, Mesa, PipeWire/Pulse and X11 client libraries. The Wildlife Dockerfiles are the reference for how each app is installed (Plex HTPC through Flathub, ES-DE AppImage) and are credited; their images are not used at runtime.
- The **runner** is ours (Wolf's runner is compiled into Wolf and tied to its event bus): a small service on the Docker API that creates, starts, waits, stops and removes app containers with `Memory`/`MemorySwap`, binds and device rules from the recipe, joins them to a screen, and reports state. It never removes volumes or user data.
- **(my call)** Python, like `wolf-config` and the shell backend, with tests in `stack/tests/`. One app per screen in front; an app keeps running in the background when the user goes Home, until stopped from the shell or its memory is needed.
- (Superseded by ADR 0027: one copy per app, Join only, one "Others can join this screen" setting.) **Join or own copy (owner, 2026-11-14: one copy is fine for now; give a choice where possible).** An app runs on the screen of the device that started it, TV or not. Opening an app that already runs on another screen asks: "Join <that screen>" or "Start my own". Each recipe says whether a second copy is safe (`copies: many`, for example a browser or Jellyfin) or not (`copies: one`, the default). Apps like Dolphin and ES-DE rewrite their config on exit, so two copies on one profile would overwrite each other's settings and saves; they offer only "Join" until a recipe gives the second copy its own profile (shared ROMs, separate config and saves).
- **The TV joining a remote screen** (the handheld started the game, the TV opens it): the TV shows that screen through a small viewer app in the TV's Gamescope that reads the screen's PipeWire stream (same machine, so no encode). Built in M6c step 2 as a GStreamer pipeline (ADR 0018), letterboxed to the TV's size. The picture keeps the starting device's resolution; **(my call)** the runner raises a headless screen to the TV's resolution when the TV joins, if Gamescope allows it without restarting the app (to be tested). A running app cannot move between Gamescopes, so "move it to the TV" would mean stop and restart (with a save state where the recipe supports one); later, not in M6.
- **(my call) Memory budget.** `.env` gets one total for everything Couchdogs starts (default: what the host can spare, set by `setup`). Before starting an app the runner checks the budget and stops background apps, oldest first, after asking on screen. A remote device's own screen stays 30 minutes after it disconnects, then stops with its apps.

### 4. Pads: padd

- One small daemon owns input for every screen. It grabs each real pad (`EVIOCGRAB`), creates one virtual Xbox pad per player with inputtino (MIT) and puts that pad's device node only into the container of the app in front (as Wolf does). Remote players' pads arrive from the server and become players the same way.
- What this buys: the Home button (Guide) always goes back to the shell; apps in the background (Dolphin reads input when not focused) see nothing; emulator mappings always see the same pad name; TV and remote players in one game are handled alike.
- The shell itself gets a virtual pad too, so its Gamepad API works without real pads in its container.
- **(my call) Home gesture per recipe.** Default: a short Guide press goes Home. Apps that use Guide themselves (Steam Big Picture) set a long Guide press in their recipe. Existing combos inside apps (Back+Start in Dolphin) keep working because padd passes everything else through.
- (Superseded by ADR 0027: one copy per app, Join only, one "Others can join this screen" setting.) **Shared screens (owner, 2026-11-14: give options).** A screen with joined devices has one picture, so one thing is in front for everyone. Always true: Guide on a joined device takes only that device back to its own home (it leaves the shared screen, the game goes on). What the others may do on the shared screen is a household setting in the shell:
  1. **Everyone controls** (default, owner 2026-11-14): any player can open Home on the shared screen and quit its app. Nobody gets stuck, which matters when the handheld started the game and the TV joined.
  2. **The starter controls:** only the device that started the screen can go Home or quit; joined devices are players. If the starter disconnects, control passes to the device that joined first.
  3. **Ask the starter:** a joined device's Home or quit shows a prompt on the starter's screen.
  The screen shows who joined. No approval prompt to join at first.
  How M6c step 3 builds this (who is starter, member and controller, the ask prompt, the setting's place in the TV's Options, the busy card): [plan, Design notes](../plans/2026-11-16-m6c3-shared-screens.md).
- **(my call)** C++ or Python with inputtino's Python bindings: Python first if the bindings cover joypads and rumble, C++ otherwise. Bluetooth pairing stays BlueZ on the host, driven from the shell (M3 step 3).

### 5. Remote: our Moonlight server

- Built from Wolf's MIT code, credited in the file headers and `NOTICE`: the `moonlight-protocol` library (pairing crypto, RTSP, FEC), the `rtpmoonlightpay` video and audio payloaders (ported from GStreamer buffers to plain buffers, ADR 0015), and the HTTP(S) pairing/serverinfo/launch and control (ENet) code, adapted to our model.
- **(my call)** C++ (C++20/23, CMake) so those parts are reused, not ported; one binary in its own container with a memory cap. If adapting the server code turns out heavier than writing those endpoints fresh around the protocol library, write them fresh; the protocol library is the part that must not be rewritten.
- One app in the list: "Couchdogs". Launching it opens the device's own screen (headless Gamescope + shell). "Join the TV" in that shell switches the stream's source to the TV screen's PipeWire node and makes the device's pad a TV player through padd.
- Encode (ADR 0015): `libpipewire` reads the screen's Gamescope node (system-memory copy, this GPU has no DRM format modifiers; DMA-BUF where the GPU allows), libavcodec encodes HEVC first, H.264 when the client asks, then the payloaders. Several clients on one screen are several readers of the node. Audio: the screen's PipeWire monitor into libavcodec Opus.
- Pairing: PIN typed with the pad on the TV shell (no keyboard); paired certs stored in our own state. No session resume: a reconnect gets a fresh stream of the same screen, which never went away (that is the "behaves like apps on an OS" goal, without Wolf's resume path that ran away with memory).
- **(my call) Carry pairings over.** The server imports Wolf's server certificate and paired clients from Wolf's config, so the TV-side switch to our server needs no new PIN on any device.
- **(my call) Code layout.** Wolf's files are copied into `server/third_party/wolf/` at a pinned commit with its licence; our changes are commits on top, and generic fixes are still offered upstream (with the owner's OK, AGENTS.md rule 6).
- **GPUs (owner, 2026-11-14: NVIDIA is the most common GPU, so not "later").** AMD, Intel and NVIDIA from the first encoder: `setup` picks the libavcodec encoder from the GPU (`*_vaapi` for AMD and Intel, `*_nvenc` for NVIDIA), and the NVIDIA path needs the NVIDIA container toolkit and `nvidia-drm.modeset=1` for Gamescope on the TV. Only the owner's AMD card is tested; NVIDIA stays marked untested until someone runs it.
- Client: stock Moonlight first. A Moonlight fork (no-PIN pairing, choosing "join the TV" before connecting) comes later and must still reach plain Sunshine and Wolf hosts.

### 6. The stack and the transition

- Compose services: `screen-tv`, `shell` (per screen), `runner`, `padd`, `server`; apps are started by the runner, not compose. Every one has `mem_limit`.
- Home Assistant: the runner keeps an HTTP control equivalent to the TV supervisor's (ADR 0006): restart the TV screen, go Home, stop the app in front; token from `.env`.
- Wolf, `wolf-config`, the TV container's direct mode and Moonlight mode stay in the stack until each replacement has passed on the TV, then go. During the transition the TV runs either the old stack or the new screen, chosen in `.env` (one line back, as with `SHELL_ENGINE`).

## Milestones

Each ends on the owner's TV.

1. **M5 One compositor on the TV:** `screen-tv` + shell + runner + padd, ES-DE and one media app; Home button; Wolf still serves remote devices, but cannot show the TV's screen, so a device cannot join the TV's game until M6 (owner accepted the gap, 2026-11-14; no stopgap). Starts with the focus test below.
2. **M6 Own server:** pairing from the TV shell, own screen per device, joining any screen (TV to handheld and back) with the shared-screen setting. Wolf leaves the stack.
3. **M7 Store and wizard:** catalogue recipes, install with progress, first-run wizard.
4. **M8 Moonlight fork.**

## Open (needs the host and the TV)

1. **Focus across containers: passed on the TV 2026-11-14** for the basic case. Gamescope `-e` on HDMI in one container, the Servo shell and an app (glxgears) in two others, sharing only the X11 socket dir; the runner side set `STEAM_GAME` on each window with `xprop` from outside, and `GAMESCOPECTRL_BASELAYER_APPID` switched shell, app and back (screenshots and `GAMESCOPE_FOCUSED_APP` agree; the app ran at 60 fps). Learned: nothing is shown until the baselayer is set, so the runner sets it when the screen starts; Gamescope needs `WLR_LIBINPUT_NO_DEVICES=1` without `/dev/input`. Memory: screen 123 MB, shell 63 MB, app 20 MB. Still open: Steam `-gamepadui` (does it take over the baselayer?), the ES-DE AppImage, audio through the screen's PipeWire.
2. **Capture cost: measured 2026-11-15** (TV untouched). Gamescope publishes its picture as a PipeWire node (`gamescope`) on the TV and on a headless screen; `pipewiresrc` (Debian trixie, GStreamer 1.26) read a headless 1080p screen running glxgears at a steady 60 fps, about 16% of a core for the screen and 12% for the reader. The hardware encodes 1080p60 H.264: ffmpeg's `h264_vaapi` held a steady 63 fps in real time (about 84 fps unthrottled), `hevc_vaapi` about twice that. GStreamer's H.264 encoders are the bottleneck: `vah264enc` and the older `vaapih264enc` both stop at about 32 fps at 1080p whatever the settings or queues (Wolf's own pipeline the same, so remote H.264 from Wolf tops out there too). HEVC through GStreamer is fine: `vah265enc` holds 60 fps at 1080p from a BGRx source with `vapostproc` or `videoconvert` into NV12 (52 to 57 fps in the first full `pipewiresrc` run, to be rechecked). **Owner, 2026-11-15: prefer HEVC, and one library: libavcodec for both codecs (ADR 0015).** The full encode used about 8% of a core and 85 MB. A static screen sends almost no frames (Gamescope sends on change), so the server must repeat the last frame for clients that expect a steady rate. Still open: whether the TV drops frames while its own node is encoded under load.
3. **HDR and passthrough with Plex** on this GPU and TV. Reported broken for this GPU family with Gamescope HDR; SDR is the default until tested.
4. Gamescope's 15 to 20 s startup spin (likely shader precompile with no pipeline cache): confirm with `top -H`.
5. **TV viewer of a remote screen:** latency and CPU of a PipeWire viewer inside the TV's Gamescope, and whether a headless Gamescope can change resolution with an app running.
6. Every pad mapping made for Wolf's virtual pad (Dolphin, Wii) must still work with padd's virtual pad; keep the same name and layout to avoid redoing them.

## Credit

Wolf, inputtino, gst-wayland-display and the Wildlife images (Games on Whales, MIT); Gamescope (Valve, BSD-2); Servo (MPL-2.0); the `-e` and appid 769 contract as used by gamescope-session and OpenGamepadUI (protocol only, no code); Moonshine for showing Gamescope behind a Moonlight server.
