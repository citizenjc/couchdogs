# M8: Couchdogs launcher that opens straight into Couchdogs

Date: 2026-11-21. Status: approved by the owner 2026-11-21 ("ok" to the launcher design). ADR 0039.

## Intent

Owner: "the idea is having a client that can still connect to moonlight but by default connect directly to couchdogs, since its menu is the real controlling hub." A computer or handheld should open straight into its Couchdogs home, where Join, the store and Settings already live. Plain Sunshine and Wolf hosts stay reachable through Moonlight as usual. The project is for everyone, so Windows is in. The client "needs a way to find and set hosts"; owner: "we control the launcher and the server, we can find the host", and Moonlight's own window showing briefly "is not a real issue as long as it connects directly".

## Goals

1. Opening the launcher on a laptop, desktop or handheld starts the Couchdogs stream of the saved server with nothing to click.
2. Couchdogs servers on the LAN are found by themselves; an address can still be typed.
3. First run pairs through Moonlight with the PIN approved on any Couchdogs home or the LAN page, as today.
4. Windows, macOS and Linux builds, made in CI, linked from the LAN page.
5. Usable with a pad, a keyboard or a mouse (the handheld has only a pad).

## Non-goals

- Changing Moonlight. Stock Moonlight is installed separately and never modified or bundled.
- Changing pairing (owner: "other methods already allow pairing").
- Android and iOS launchers. Android: Moonlight Android's long-press "Create shortcut" on the Couchdogs app; iOS: stock Moonlight, which now finds the server.
- Code signing and notarisation (first-open warning; the README says how to get past it).
- Moonlight's stream settings (resolution, bitrate): they stay in Moonlight; the launcher has "Open Moonlight" for them.

## Anti-goals

- A launcher that stops Moonlight from reaching other hosts, or changes Moonlight's settings.
- Anything that needs the user to know an IP address when the server is on the same LAN.

## Approaches

1. **Launcher around stock Moonlight (picked by the owner).** Our own small app; Moonlight's command line does pairing and streaming. No fork. Cost: two installs, Moonlight's window flashes around a stream.
2. **Patch moonlight-qt with "Open on start".** One app, no flash, but a GPL fork rebased on every Moonlight release. Turned down by the owner.
3. **Per-OS script.** No host finding, no Windows. Dropped.

## Design

### Server

- mDNS announce: done (`961456a`, live).
- `/serverinfo` (plain HTTP, answered before pairing) gets one extra element `<Couchdogs>1</Couchdogs>` (the launcher protocol version). Moonlight ignores elements it does not know.

### Launcher flow

1. **Find Moonlight.** Known install paths per OS (Windows `Program Files\Moonlight Game Streaming\Moonlight.exe`, macOS `/Applications/Moonlight.app`, Linux the Flatpak `com.moonlight_stream.Moonlight`, then `moonlight` on PATH). Not found: a screen "Install Moonlight first" with the moonlight-stream.org link and "Choose Moonlight..." to pick it by hand.
2. **No saved server: pick one.** Browse `_nvstream._tcp`, ask each host's `/serverinfo`, list only those with `<Couchdogs>` by their name. "Add by address" takes a host or IP (same check). One found and nothing saved: still shown, never picked silently.
3. **Pair if needed.** Paired is checked with `moonlight list <server>` (exit status). Not paired: the launcher makes a 4-digit PIN, shows "Enter 1234 on your Couchdogs home" and runs `moonlight pair <server> --pin 1234` until it ends. Fail: the reason and Try again.
4. **Saved and paired: connect.** "Opening Couchdogs on <name>" for 3 s (B, Esc or a click cancels), then `moonlight stream <server> Couchdogs`. The saved address is refreshed from mDNS when the server's address changed.
5. **After the stream.** The launcher window comes back: Reconnect (default), Change server, Open Moonlight (other hosts, settings), Quit. It never reconnects by itself, so a stream that fails at once cannot loop.

Saved state: one small JSON file in the user's config folder (server name, address, Moonlight path). Nothing else.

### Tech (my call)

Python 3.12 with PySide6 (Qt Quick, LGPL, dynamically linked) for the window, python-zeroconf (LGPL) for mDNS, PySDL2 with its SDL2 binaries (zlib) for the pad, mapped to the same actions as arrows/Enter/Esc. PyInstaller builds per OS in a GitHub workflow on `launcher-v*` tags: Windows zip, macOS app in a dmg, Linux AppImage. The handheld adds the AppImage to Steam. Credits in the README.

### LAN page

A "Get the app" section: computers and handhelds get the launcher link (`LAUNCHER_RELEASES_URL`, default the repo's latest release) plus Moonlight's download page; phones get Moonlight from the app store and the Android shortcut tip.

## What changes where

- `stack/server`: `<Couchdogs>` in serverinfo.
- `client/launcher/` (new): the app, its tests, PyInstaller spec, README.
- `.github/workflows/launcher.yml` (new).
- `stack/web`: "Get the app".
- Docs: ADR 0039, README (credits, getting the app), architecture, roadmap M8.

## Left to the builder

- Window layout and wording beyond the copy above.
- How `moonlight list` reports "not paired" on each OS (exit status or output), and the Flatpak invocation details.

## Checks that need the owner

- Laptop (macOS): first run finds the server, pairs with the PIN on the TV, then opens straight into the Couchdogs home on every start; Open Moonlight still reaches the host list.
- Handheld (Linux AppImage in Steam): same, pad only.
- A Windows machine, if one is around.
