# 0001: Build on Wolf as a layer, not a hard fork

- Status: Superseded by ADR 0011 (2026-11-14)
- Date: 2026-11-12

## Context

The prototype needed many changes around Wolf: window manager rules, emulator config, controller fixes, a TV client, memory limits. The owner considered forking Wolf, contributing to it, or building from scratch on its principles. The owner wants to keep receiving Wolf's improvements and keep Moonlight streaming to every device.

## Decision

Couchdogs consumes Wolf, gst-wayland-display, inputtino and the Wildlife app images from upstream unmodified. Couchdogs owns the shell (home screen, store, pairing), the TV output, host integration and defaults. Generic fixes go upstream. The only planned change to upstream internals, direct HDMI output, is proposed upstream first; if it is not accepted, it is kept as a small patch set rebased on each Wolf release.

## Consequences

- Wolf updates stay a pull, not a merge.
- Our work is mostly configuration, a shell app and host services, which is small enough for one owner to maintain.
- We depend on upstream's pace for core bugs (review capacity is mostly one maintainer), so we keep workarounds (memory caps, clean session quit) until fixes land.
