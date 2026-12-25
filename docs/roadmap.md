# Roadmap

What Couchdogs is for, where it stands, and what is next. How it got here, milestone by milestone, is in [milestones.md](milestones.md).

## Goals

1. **TV-box experience on HDMI.** Turn on the TV, pick up the controller, you are on the home screen. Nothing on screen should ever require a keyboard.
2. **Same session everywhere.** Any Moonlight client sees the same home screen and can join or resume the running session.
3. **Your apps, not every app.** The home screen shows only what you installed. A store lists what is available (Plex, Jellyfin, YouTube, Spotify, Steam, ES-DE, ...); pick once to install, then it lives on the home screen.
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

## Where it stands (0.1.0)

Runs one household's TV every day: the home screen on the TV, a home on every paired device, joining screens, the signed store with five apps, the first-run wizard, remotes and voice typing, and the Couchdogs app for Windows, macOS, Linux and Android.

## Next

- **More apps in the store.** Spotify joined in [store PR #2](https://github.com/citizenjc/couchdogs-store/pull/2); requests go through the store's [app request form](https://github.com/citizenjc/couchdogs-store/issues/new?template=app-request.yml).
- **Emulator settings from the couch.** ES-DE starts emulators without their settings window, so per-game emulator settings need SSH today. Options: good defaults per emulator, a hotkey that opens the emulator's own settings, or a settings page in the shell.
- **Tests in CI.** The test suite runs locally only; pull requests here get no automatic check yet.
- **Short freezes in Plex.** Playback stopped for a quarter to two thirds of a second, several times an hour, each time with "Audio device underrun detected" in Plex's log. Not the disk or the network: plenty of video was loaded ahead. Likely cause, not proven: too little sound kept ready, made worse by a busy CPU. With larger buffers there were no underruns in 51 minutes (15 in 38 minutes before), but on a stereo stream. [Store PR #36](https://github.com/citizenjc/couchdogs-store/pull/36) adds them for everyone; a long 5.1 film on a busy host without underruns would confirm it. Priority for all apps: [ADR 0055](decisions/0055-cpu-weight-for-what-is-on-screen.md).
- **Trademark check** of the name with the USPTO and EUIPO (ADR 0002).

## Needs a tester

Built, but never run on the hardware it needs:

- **NVIDIA GPUs** (ADR 0023): run `stack/server/test.sh` and a stream on an NVIDIA host.
- **An install without a TV** (ADR 0032).
- **Remotes** (ADR 0038): a real Bluetooth remote with a number pad and a mic.
- **Other Moonlight clients** (iPhone, iPad, Apple TV) picking Couchdogs from the server's app list.
- **A Windows server through WSL2** (devices only): parked on branch `wsl2`, no ADR yet (encode works, Gamescope crashes at capture).

## Open questions

- How does Plex through Couchdogs compare with a Shield (HDR, audio passthrough)?
