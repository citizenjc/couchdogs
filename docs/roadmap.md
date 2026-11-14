# Roadmap

Rough order. Each milestone ends with something the owner can use on the TV.

## M0: The prototype as a stack

Turn the hand-made prototype (inventory in `AGENTS.local.md`) into a compose stack in this repo (ADR 0004): Wolf with a memory cap, the TV client image, app overlays, a `.env.example`. Recommended host setup (OOM killer, VM startup) is documented, not applied. Done when the owner's TV runs from `docker compose up` with the existing pairing and saves.

Status: done 2026-11-13. The owner's TV runs from the stack with its old pairing and saves; checked on the TV: picture, sound, a controller reconnecting mid-stream, a GameCube game with the pad, Back+Start back to ES-DE, the handheld joining the same session.

## M1: Console compositor

Switch console apps (ES-DE first) from sway to Gamescope (ADR 0003). Done when emulators always open full screen with no window rules and no Dolphin special case. Also look at GameCube games running below full speed (seen on the owner's box since the prototype; game speed, not stream stutter).

Status: done 2026-11-13. Checked on the TV: GameCube games full screen, smooth, save state from the pad. Open: short breaks now and then (cause not yet known: emulation or stream), and the load-state hotkey is not yet checked. ES-DE runs under Gamescope with our own launch script (ADR 0005). GameCube speed came from Dolphin settings: the overlay now sets dual core, Vulkan, background shader compile and 2x resolution, plus per-game files for games that need single core (FIFA Street 2). Save and load state are on the pad (Back+RT, Back+LT).

## M2: Unbreakable TV session

Session supervisor: autostart the TV client, recover from any app quitting, clean session quit before restart. Home Assistant button to restart the TV session. Done when no TV action needs SSH.

Status: built 2026-11-13 (ADR 0006) and checked on the host (Wolf restart, an outside quit, a TV restart each ended with a new stream). Removed 2026-11-14 with the rest of the Wolf-driven TV path (owner: Wolf is being replaced, not kept as a fallback); in M5 restart policies and the runner keep the TV up, and the runner serves the Home Assistant button.

## M3: Shell v1

Controller-driven home screen with installed apps only, store backed by the Wildlife catalogue, pairing screen for Bluetooth pads. Replaces Wolf UI for the TV and every Moonlight client. A web page shown by our own Servo kiosk (ADR 0010), in three steps:

1. Home screen: the apps of profile `user`, start or rejoin one, stop it.
2. Store: add apps from the Wildlife catalogue through `wolf-config` (Wolf's own add-app API loses video until a restart).
3. Pairing: Bluetooth pads through the host's BlueZ.

Status: step 1 built 2026-11-13 as a Wolf app next to Wolf UI (ADR 0007); since 2026-11-14 the TV opens it in our Servo kiosk (checked on the TV: full screen, pad, launch and return, "feeling snappy"). With M5 the shell runs on the TV's Gamescope and asks our runner for apps; the Wolf app and the Firefox fallback left the stack (owner, 2026-11-14). Remote devices get the shell with our own server (M6).

## M4: Direct HDMI output

Show the TV's game straight on HDMI instead of encoding and decoding it on the same machine. Measure picture quality, latency and GPU load against the current path. Then HDR.

Status: on the owner's TV since 2026-11-14 (`TV_MODE=direct`); owner: same feel as Moonlight, much crisper. Superseded by Gamescope on the TV (ADR 0009, M5) and removed from the stack 2026-11-14 (owner: no fallback to Wolf); the code is in git history. History: approach chosen 2026-11-13: the TV container takes frames from Wolf over a socket and draws them itself; no Wolf code change. Upstream draft for gst-wayland-display ready, not posted. A test session on the host carried 1080p60 frames to another process with no drops (TV untouched). Built 2026-11-13: `TV_MODE=direct` in the TV container (session, receiver, pad bridge), off by default. On the host without the TV: Wolf's API created a virtual pad from bridge packets, and a direct-mode container with test sinks received Wolf UI at 60 fps. Next: the TV itself, which needs the owner. Audio passthrough is out of reach (apps output PCM).

## M5: One compositor on the TV

Gamescope drives HDMI and hosts the shell and apps (ADR 0009); our runner starts apps from recipes and one pad daemon owns the pads (ADR 0013). ES-DE and one media app first; the Home button always returns to the shell. Wolf keeps serving remote devices, but no device can join the TV's game until M6 (accepted by the owner). Design: [own-core design](superpowers/specs/2026-11-14-own-core-design.md).

Status: spike 2026-11-14: Gamescope's DRM backend in a container showed a test app and ES-DE on the TV at 1080p60, about 12% of one core. Focus test passed on the TV 2026-11-14: shell and an app in separate containers on one Gamescope, switched from outside (see the design's Open 1). Built 2026-11-14 (`screen-tv`, `shell`, `runner`, `padd`); nothing of it has run yet. The same day the old Wolf-driven TV path (the `tv` service, Moonlight and direct mode, the shell as a Wolf app) left the stack: owner, "we are replacing wolf (by building with parts of it but not its entirety), not leaving it as a fallback". `docker compose up -d` starts this one TV path; going back means restoring the host's backup of the previous stack. Next: build the images on the host and the TV check (picture, sound, pads, launch and Home, Plex's sandbox). Open: a CPU spin in Gamescope's first 15 to 20 s.

## M6: Own Moonlight server

Our server from Wolf's parts (ADR 0012): pairing PIN typed with the pad on the TV, its own screen per device, joining any screen with a second player (the TV can join a game the handheld started). Wolf's pairings are imported. Wolf leaves the stack.

## M7: Store and first-run wizard

Catalogue of tested recipes (ES-DE, Steam Big Picture, Plex HTPC, Jellyfin Desktop, YouTube through VacuumTube), install with progress and memory caps, a wizard on first start that asks what the household uses. Replaces M3 steps 2 and 3.

Gap carried from M5, due here: NVIDIA GPUs are not wired. Apps and the screen get only the render node (no Docker `DeviceRequests`, no `/dev/nvidia*`), so only AMD and Intel GPUs work today.

## M8: Moonlight fork

No-PIN pairing and "join the TV" before connecting; still reaches plain Sunshine and Wolf hosts.

## Before going public

- Register couchdogs.com (and possibly .dev/.app); check the name in USPTO and EUIPO (ADR 0002).
- Pick a license (open question 5).
- Grep tracked files and history for host details (see AGENTS.md rule 5).

## Open questions

1. Does wolf-den already do part of the store (adding apps to Wolf's config)? Reuse before building.
2. ~~Gamescope with ES-DE launching emulators as child processes~~: yes, verified in M1.
3. How does Plex HTPC look through the current encode/decode path vs a Shield (HDR, audio passthrough)?
4. ~~Shell tech~~: our Servo kiosk (ADR 0010).
5. License for Couchdogs itself (upstream is MIT; MIT keeps it simple).
6. Emulator settings with a controller only. ES-DE starts emulators without their settings window (Dolphin with `-b`), so settings such as Dolphin's dual core cannot be changed from the couch; today they need SSH and a config edit while the emulator is closed. Options: ship good defaults per emulator in the overlays, a controller hotkey that opens the emulator's own settings, or a settings page in the shell (M3).
