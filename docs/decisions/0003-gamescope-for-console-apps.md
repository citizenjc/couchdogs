# 0003: Gamescope instead of sway for console apps

- Status: Proposed (needs a test on the prototype)
- Date: 2026-11-12

## Context

Wildlife app images run inside a compositor chosen by env var: `RUN_SWAY` (sway, a tiling desktop window manager), `RUN_GAMESCOPE` (Gamescope, the compositor SteamOS uses), or none (Wayland-native apps only). The ES-DE image uses sway. Sway's default is to tile windows, so an emulator that is not fullscreen lands in a pane beside ES-DE. Dolphin requests to leave fullscreen while starting a game, after any sway `for_window` rule has fired; window rules and Dolphin settings were needed to fight this (three incidents). Sway also has upstream bugs (wolf#519, gst-wayland-display#77).

Gamescope shows one app full screen, runs XWayland itself (X11 emulators work), and is built for exactly this use. One upstream user moved all apps to Gamescope (wolf#528).

## Decision (proposed)

Run console apps (ES-DE and the emulators it launches, Steam Big Picture, media apps) under Gamescope. Keep sway only for desktop-style apps if any are offered.

## To verify

- ES-DE launches an emulator, the emulator is shown full screen, input reaches it, and exiting returns to ES-DE.
- No regression in frame pacing or audio.
- Works on the reference AMD GPU (Polaris generation).

If verified, propose upstream that console images default to Gamescope.
