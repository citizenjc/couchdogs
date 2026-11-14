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

Status: built 2026-11-13 (ADR 0006), waiting for the TV check: quit Wolf UI on the TV, restart Wolf, reboot the host, and the Home Assistant button; each should end with a stream back on the TV.

## M3: Shell v1

Controller-driven home screen with installed apps only, store backed by the Wildlife catalogue, pairing screen for Bluetooth pads. Replaces Wolf UI for the TV and every Moonlight client. A web page in a Wolf app (ADR 0007), shown by our own Servo kiosk (ADR 0010), in three steps:

1. Home screen: the apps of profile `user`, start or rejoin one, stop it.
2. Store: add apps from the Wildlife catalogue through `wolf-config` (Wolf's own add-app API loses video until a restart).
3. Pairing: Bluetooth pads through the host's BlueZ.

Status: step 1 built 2026-11-13, installed next to Wolf UI as app "Couchdogs". The TV still opens Wolf UI until the shell is checked on a screen (`TV_APP=Couchdogs` switches it). Since 2026-11-14 the TV opens the shell; the Servo kiosk replaces Firefox once checked on the TV (`SHELL_ENGINE`).

## M4: Direct HDMI output

Show the TV's game straight on HDMI instead of encoding and decoding it on the same machine. Measure picture quality, latency and GPU load against the current path. Then HDR.

Status: approach chosen 2026-11-13 (ADR 0008, Proposed): the TV container takes frames from Wolf over a socket and draws them itself; no Wolf code change. Upstream draft for gst-wayland-display ready, not posted. A test session on the host carried 1080p60 frames to another process with no drops (TV untouched). Built 2026-11-13: `TV_MODE=direct` in the TV container (session, receiver, pad bridge), off by default. On the host without the TV: Wolf's API created a virtual pad from bridge packets, and a direct-mode container with test sinks received Wolf UI at 60 fps. Next: the TV itself, which needs the owner. Audio passthrough is out of reach (apps output PCM).

## M5: One compositor on the TV

Gamescope drives HDMI itself and hosts the shell and apps; remote clients get its PipeWire stream (ADR 0009). Part of the own-base work.

Status: spike 2026-11-14: Gamescope's DRM backend in a container showed a test app and ES-DE on the TV at 1080p60, about 12% of one core. Open: a CPU spin in Gamescope's first 15 to 20 s, pads, the PipeWire path for remote clients, the design.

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
