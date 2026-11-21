# 0037: An app nobody can see is frozen, not left running

- Status: Proposed (owner's ruling, 2026-11-21: "I don't mind freezing pausing downloads, better than having to keep track of which ones freeze")
- Date: 2026-11-21

## Context

An app left behind the home keeps running: YouTube played on in the background, downloads went on, and nothing on the screen said so. Stopping it would lose the app's own state and cost a cold start; leaving it running costs memory, CPU, sound and bandwidth nobody asked for.

## Decision

The runner freezes every app container that is not in front on its screen and whose screen nobody is looking at: no stream shows that screen, no device joined it, the TV does not view it. Every app, Steam included: no per-recipe exceptions. It does so 10 s after the app went behind, so Home and straight back costs nothing.

Freezing is Docker pause (the cgroup freezer, through `dockerapi.py`). The app is unfrozen before anything needs it: before it comes to front, before a device joins its screen or the TV views it, before it is stopped (Docker refuses stop and remove on a frozen container) and before padd plugs a pad into it (its `docker exec` is refused too). A runner restart reads the frozen state from Docker and unfreezes where needed. Each freeze and unfreeze is one log line, and the home's tile badge says "Paused".

## Consequences

Downloads and playback pause until wake. Memory, pads and network sessions stay, so waking is not a restart; a connection the app held may need to reconnect. Frozen apps still count against `COUCHDOGS_MEM_BUDGET`.
