# M8: Moonlight that opens straight into Couchdogs

Date: 2026-11-21. Status: design, waiting for the owner's approval. ADR 0039.

## Intent

Owner: "the idea is having a client that can still connect to moonlight but by default connect directly to couchdogs, since its menu is the real controlling hub." A device should open straight into its Couchdogs home, where Join, the store and Settings already live, and still reach plain Sunshine and Wolf hosts as usual. The project is for everyone, so Windows is in. The launcher or client "needs a way to find and set hosts".

## Goals

1. Starting Moonlight on a laptop, desktop or handheld opens the Couchdogs home of the chosen host with no host list and no app grid in between.
2. Every other host stays one step away: Moonlight's host list works as today.
3. Hosts are found by themselves on the LAN (mDNS), and can still be added by address.
4. Windows, macOS and Linux builds, made in CI.

## Non-goals

- Changing pairing. The existing paths stay: the PIN card on any home, the LAN page, `./couchdogs pair` (owner: "other methods already allow pairing").
- Android and iOS clients. Android keeps stock Moonlight with mDNS discovery and Moonlight's own home-screen shortcut (long-press the Couchdogs app); iOS keeps stock Moonlight.
- Code signing and notarisation. Unsigned builds show a first-open warning on Windows and macOS; the README says how to get past it.

## Anti-goals

- A client that only works with Couchdogs, or that changes how Moonlight behaves for anyone who never turns the switch on.
- A fork that drifts: the change must stay small enough to rebase on each Moonlight release, and generic enough to offer upstream (with the owner's OK).

## Approaches

1. **Launcher around stock Moonlight** (`moonlight stream <host> "Couchdogs"`). No Moonlight code, but no Windows script planned, the host is baked in at download, and Moonlight's own windows still show. Dropped: the owner wants host finding and Windows, and press-A pairing (its main reason) is no longer wanted.
2. **Patch moonlight-qt (picked).** One small patch: an "Open on start" switch per host. Built in CI for Windows, macOS and Linux. Cost: we build and ship a desktop app and rebase the patch on each Moonlight release.
3. **Patch moonlight-qt and Moonlight Android.** Twice the upkeep; iOS still out. Revisit if the phone matters.

## Design

### Server: announce on the LAN (ships first, independent of the client)

Our server never announced itself: Wolf did, through mdns_cpp, and that part was not carried over. The server now announces `_nvstream._tcp` with its name ("Couchdogs") and HTTP port, like Wolf, with the Games on Whales fork of mdns_cpp (MIT, pinned). Stock Moonlight on every platform (Android and iOS included) then lists the host by itself. This alone fixes "it never announces itself".

### Client: "Open on start" per host

Stock moonlight-qt 6.2.0 already has per-app "Direct Launch" ("Launch this app immediately when the host is selected, bypassing the app selection grid"). The missing piece is selecting the host by itself. The patch adds:

1. A host menu item "Open on start" (a checkbox, at most one host; turning it on for one turns it off for the others). Stored with the host in Moonlight's own settings.
2. On start, Moonlight opens that host's app view as soon as the host is online and paired. With Direct Launch on the Couchdogs app, the stream starts at once.
3. When the host is not found within a short wait, the normal host list stays, with a line saying the host was not found. Leaving the stream returns to the host list, not straight back in.
4. Holding a key or button at start (my call: Shift or the pad's B) skips the auto-open for that run.

On Couchdogs hosts the patch also turns Direct Launch on for the "Couchdogs" app the first time "Open on start" is set (my call: the server has only that one app, so the grid is never useful). Nothing in the patch names Couchdogs otherwise; it works for any Sunshine or Wolf host.

### Finding and setting hosts

- Found: mDNS (above), shown in the host list as today.
- Set by hand: Moonlight's own "Add PC" with the address; the README's "Get the app" step says so.
- First run with no "Open on start" host: the host list. After pairing a Couchdogs host, Moonlight asks once "Open Couchdogs every time Moonlight starts?" (my call; a plain Yes/No, same switch).

### Builds

A repo folder `client/moonlight-qt/` holds the patch, the pinned Moonlight tag (6.2.0) and a CI workflow that checks out that tag, applies the patch and runs Moonlight's own build scripts: Windows installer and portable zip, macOS dmg, Linux AppImage (Flatpak later if wanted). Moonlight is GPL-3.0: the builds are GPL-3.0, the release page links the pinned tag and the patch, and the README credits it. The LAN page's "Get the app" section links the latest release per platform.

## What changes where

- `stack/server`: mDNS announce (done, being tested).
- `client/moonlight-qt/` (new): patch, pin, README section, CI workflow.
- `stack/web`: "Get the app" links on the LAN page.
- Docs: ADR 0039, README credits (mdns_cpp, Moonlight), architecture server row, roadmap M8.

## Left to the builder

- Where in Moonlight the patch hooks in (host settings storage, the start-up path in `PcView.qml`, the wait for the host).
- The wait length and the skip key.
- CI runners and Moonlight's per-platform build scripts.
- Tests: Moonlight has no unit tests for its views; the check is a CI build on all three platforms plus a manual run.

## Checks that need the owner

- Any Moonlight lists "Couchdogs" with nothing typed (after the server rollout).
- Laptop (macOS): the patched build opens straight into the Couchdogs home; leaving shows the host list; a second host is still reachable.
- Handheld (Linux AppImage, added to Steam): same.
- A Windows machine, if one is around.
