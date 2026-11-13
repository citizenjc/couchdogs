# Architecture

Couchdogs is a distribution of Wolf: upstream parts, assembled and configured for a TV box, plus a small set of our own components. Closest comparison: LibreELEC (Kodi plus a minimal system, built to be a TV box). It ships as a Docker Compose stack the user runs; fixes are applied inside our containers, never by editing the host (ADR 0004).

## Layers

| Layer | What | Owner |
|---|---|---|
| Streaming engine | Wolf: Moonlight protocol, sessions, GStreamer encode pipelines, virtual inputs (inputtino), per-session Wayland compositor (gst-wayland-display) | Games on Whales, pulled from upstream releases |
| Apps | Wildlife images: Plex HTPC, Kodi, YouTube, Firefox, Steam, ES-DE, RetroArch, ... | Games on Whales, pulled from upstream; our config overlays |
| Shell | Couchdogs home screen, store, pairing screen; runs as a Wolf app (like Wolf UI today) so every Moonlight client sees it | **Couchdogs** |
| TV output | Today: a Moonlight client container on the same host driving HDMI. Target: direct HDMI output from the compositor | **Couchdogs** (direct output proposed upstream) |
| Host integration | Session supervisor (keeps the TV session alive), Bluetooth pairing backend, Home Assistant hooks, memory limits | **Couchdogs** |

## How a frame reaches the TV today (prototype)

```
App (e.g. Dolphin, X11)
  -> sway + XWayland inside the app container
  -> gst-wayland-display (Wolf's per-session Wayland compositor)
  -> Wolf GStreamer pipeline: encode H.264/HEVC on the GPU
  -> network (loopback)
  -> moonlight-qt container on the same host: decode on the same GPU
  -> KMS/DRM on the GPU's HDMI -> TV
```

Encode then decode on one GPU costs picture quality and GPU time (shared with the host's other services), and loses HDR and audio passthrough. Remote clients (phone, handheld) use the same path minus the last two steps on their own hardware.

## Target

```
App -> app compositor (Gamescope, see ADR 0003)
    -> gst-wayland-display
       |-> direct output to KMS/DRM on the TV (no encode)      [local screen]
       '-> Wolf encode pipeline -> Moonlight clients           [every other screen]
```

The direct-output branch is the only piece that touches Wolf internals. It is proposed upstream first as an opt-in output; if not accepted, it lives as a small patch set rebased on each Wolf release (ADR 0001).

## Components we own (planned)

1. **Shell app**: controller-driven home screen + store + pairing UI. Runs as a Wolf app container. Talks to Wolf's API to list, install (add to config) and launch apps.
2. **Store catalogue**: a list of available app definitions (mostly Wildlife images) with our config overlays (memory limits, compositor choice, controller mappings).
3. **Session supervisor**: host-side service that keeps the TV session alive, quits sessions cleanly before restarting the TV client (never kill a live client: that orphans Wolf pipelines), and restarts the TV client if it dies.
4. **App config overlays**: per-app defaults that today are hand edits (Dolphin, ES-DE, pad mappings). Applied only while the app is not running, because these apps rewrite their config on exit.
5. **Host profile**: memory limits, OOM policy, controller device access, documented and reproducible.

## Known constraints

- One AMD GPU on the host, shared with other services that use it for video decode and transcoding (details in `AGENTS.local.md`).
- Wolf containers must be able to reach `/dev/dri`, `/dev/input`, `/dev/uinput`; controllers connect over Bluetooth to the host.
- SDL's HIDAPI backend cannot open `/dev/hidraw` inside our TV client container; it must be disabled (`SDL_JOYSTICK_HIDAPI=0`) or controllers drop when connected mid-stream.
- Wolf has a known runaway-memory path when a client resumes into a session with torn-down pipelines; every Wolf-related container gets a memory cap.
