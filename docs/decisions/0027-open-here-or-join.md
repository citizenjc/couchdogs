# 0027: Open here or join, nothing else

Status: Proposed (owner's direction, 2026-11-17)

## Context

M6c and ADR 0025 grew many sharing options: a household "Shared screens" setting (everyone / the starter / ask the starter, with a prompt the starter answers), "Home on" and "Quit on" items on Join cards, and `copies: one` on every recipe, so opening an app that runs elsewhere offered only the join. The owner: too many options; a person should either join another device or use their own, with at most one per-device setting. All apps should work the same way.

An average home server has 4 to 8 cores, 16 to 32 GB of RAM shared with other services, and one GPU. A remote device's screen and encoder cost about 250 MB, a video app 0.3 to 1 GB, an emulator or Steam 2 to 4 GB and most of the GPU. The real limit is what runs on the box, not who may do what.

## Decision

1. Open always means on this device's screen, for every app. If the app already runs on another screen, one card offers "Open here" (focused) or "Join <screen>".
2. When the box has no room, the runner's memory budget asks the person opening the app before it stops anything, and the card names the screen the app runs on ("Close Steam on the TV?"). Nothing stops silently.
3. The Join page, Home back to your own screen, and the header on another screen stay as in ADR 0025.
4. One per-device setting, "Others can join this screen" (default on), replaces the Shared screens setting. A screen with it off is missing from other devices' Join pages.
5. Removed: the Shared screens setting and its prompt, and the "Home on" and "Quit on" card items.

## Consequences

Two copies of one app count twice against the budget. Saves and settings stay per household (`DATA_DIR/apps/<id>`), so they follow a person between devices; with two copies open, the one that quits last writes its settings. Each recipe moves to `copies: many` only after a two-copy test on the host (Plex and Steam share one home folder; Steam allows a game on one client per account).

Kept for "multi everything" later, so nothing is destructive: `copies` stays a recipe field (`one` remains a guard for an app that fails its two-copy test: the card then offers only Join); the runner's per-screen launch, budget and join code stay unchanged; settings.py ignores the old `shared_control` key instead of failing; the commit before the cut is tagged `pre-0027` so the removed options can come back by revert.
