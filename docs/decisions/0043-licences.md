# 0043: GPL-3.0-or-later for Couchdogs, MIT for the store

- Status: Accepted (owner, 2026-11-28)
- Date: 2026-11-28

## Context

The repo had no licence, so nothing in it could be reused. Couchdogs is built on open parts (Wolf and inputtino MIT, Gamescope BSD, Servo MPL-2.0, Moonlight GPLv3, zlib, OFL fonts) and the owner wants it to stay fully open and to invite contributions, here and in the store repo.

## Decision

This repo is GPL-3.0-or-later (`LICENSE`): anyone who ships a changed Couchdogs publishes its source, every part above is compatible, and the client is GPLv3 already because Moonlight is. Copied third-party code keeps its own licence (`NOTICE`). The store repo is MIT, like the Wildlife recipes it builds on, so a recipe fix goes back to Games on Whales with no licence step. There is no CLA: contributors keep their copyright, so the project can never be relicensed closed. AGPL was turned down: its network clause adds little to a household server and puts some contributors off.

## Consequences

Source files need no per-file header; the root `LICENSE` covers them. A part that is not GPL-3.0-compatible cannot be copied in, only run beside it as its own program (as the apps are).
