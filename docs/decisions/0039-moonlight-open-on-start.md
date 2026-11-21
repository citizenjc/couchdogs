# 0039: Moonlight with "Open on start", and the server announces itself

Status: Proposed (2026-11-21; replaces the same-day launcher and press-A pairing draft)

## Context

Owner: a client "that can still connect to moonlight but by default connect directly to couchdogs, since its menu is the real controlling hub". Couchdogs is for everyone, so Windows counts. Pairing stays as it is (PIN card on any home, LAN page, `./couchdogs pair`). Hosts must be found on the LAN: our server never announced itself (Wolf did, with mdns_cpp; that part was not carried over). Stock moonlight-qt 6.2.0 already has per-app "Direct Launch"; it lacks opening a host by itself at start.

## Decision

1. The server announces `_nvstream._tcp` over mDNS like Wolf, with the Games on Whales fork of mdns_cpp (MIT, pinned). Every stock Moonlight then lists the host.
2. A small moonlight-qt patch adds an "Open on start" switch per host (one host at most). At start Moonlight opens that host once it is online and paired; with Direct Launch on the Couchdogs app the stream starts at once. Not found: the normal host list. The patch is generic (any host), so it can be offered upstream with the owner's OK.
3. CI builds the patched Moonlight from a pinned tag for Windows, macOS and Linux; the LAN page links the builds. Design: `docs/superpowers/specs/2026-11-21-m8-moonlight-open-on-start-design.md`.

Not chosen: a launcher script around stock Moonlight (host baked in at download, no host finding, Moonlight's own windows still show); also patching Moonlight Android (double upkeep; iOS still out).

## Consequences

We ship a GPL-3.0 desktop app, unsigned (first-open warning on Windows and macOS), and rebase one patch per Moonlight release. Android and iOS use stock Moonlight, which now finds the host by itself.
