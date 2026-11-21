# M8: Couchdogs launcher (stock Moonlight, press A to pair)

Date: 2026-11-21. Status: design, waiting for the owner's approval. ADR 0039.

## Intent

Owner: "the idea is having a client that can still connect to moonlight but by default connect directly to couchdogs, since its menu is the real controlling hub." A device should open straight into its Couchdogs home, where Join, the store and Settings already live. The same device keeps reaching plain Sunshine and Wolf hosts through Moonlight as usual. Pairing should not need typing four digits with a pad.

The roadmap's M8 said "Moonlight fork". The owner picked the launcher first (option 1 of 3): stock Moonlight driven from outside, a fork only if Moonlight's own windows bother them in daily use.

## Goals

1. One icon per device ("Couchdogs") that starts a stream of the Couchdogs app on this household's host, with no host list and no app grid.
2. First run on an unpaired device pairs it with a single A press on any Couchdogs home (or the LAN page, or `./couchdogs pair` with no TV), no digits typed.
3. Plain Moonlight on the same device is untouched: other hosts, the normal PIN pairing, and Couchdogs added by hand all keep working.

## Non-goals

- A Moonlight fork (option 2 or 3). Revisit only on the owner's word.
- iOS: no command line and no shortcuts in Moonlight iOS; it keeps the typed PIN and the normal host list.
- Android one-press pairing: Moonlight Android has no command line, so the launcher cannot hand it a PIN. Android gets a home-screen shortcut made inside Moonlight (long-press the Couchdogs app) and the typed PIN, documented only.
- Windows launcher: no Windows device in the household. Cheap to add later (same flow as the macOS script).
- Finding the host by mDNS: the launcher carries the host's address from the LAN page download.

## Anti-goals

- A pairing anyone on the LAN can finish without someone at a Couchdogs home pressing A.
- Logging or showing the PIN anywhere (server, shell, web, launcher output).
- Breaking the typed-PIN path for stock Moonlight clients.

## Approaches

1. **Launcher around stock Moonlight (picked).** Uses moonlight-qt's own command line, verified in its `app/cli/commandlineparser.cpp`: `list <host>`, `pair <host> --pin NNNN` (4 digits), `stream <host> "<app>"`. All new code is ours (server, shell, web, a small script per platform). Cost: Moonlight's own windows still show while connecting and on errors; no Android or iOS one-press pairing.
2. **Patch moonlight-qt.** Same behaviour built in, starts in Couchdogs when found. Cost: we build, sign and ship a desktop app and track upstream.
3. **Patch moonlight-qt and Moonlight Android.** Adds the phone. Twice the fork upkeep; iOS still out.

## Design

### Press-A pairing ("pair hint")

Moonlight's pairing needs a PIN that the client picks and the server is told out of band. The launcher picks the PIN itself and tells the server first:

1. The launcher picks a random 4-digit PIN.
2. It sends a pair hint to the server's plain HTTP port (the port Moonlight already uses, 47989 by default): the PIN and a kind guess (one of ADR 0029's five kinds). Couchdogs-only path, unknown to Moonlight and Sunshine. Kind guess (my call): macOS says Laptop; Linux says Handheld when `/etc/os-release` names SteamOS or a SteamOS-like distro, else PC. The hint carries no free-text name: ADR 0029 stores the picked kind as the name and numbers it ("Handheld 2"), and Settings renames.
3. The server keeps the hint for 60 s, keyed by the sender's IP. One hint per IP, the newest wins. Never logged with the PIN.
4. The launcher runs `moonlight pair <host> --pin <PIN>`. Moonlight's phase 1 arrives from the same IP; the server ties the pending request to the hint (`hinted`).
5. Every home's PIN card shows a hinted request as "Pair <kind> at <address>?" with the kind picker from ADR 0029 preset to the hint's kind (changeable as today) and the chips A Pair / B No, no digit boxes. A sends a new pair-socket op `approve` (id, name); the server finishes pairing with the stored PIN as if it had been typed.
6. The LAN page and `./couchdogs pair` show the same request with an approve action (y/N on the command line), so a household with no TV pairs too.

A request with no hint looks exactly as today (digit boxes). A hint with no request expires silently. A stale hint never applies to a request from another IP.

Trust: today pairing needs someone to type the device's PIN at a home. Now it needs someone to press A at a home on a card that names the device and shows its address. Someone else on the LAN could send a hint and a pair request too, but it pairs only if a person approves that card. The PIN crosses the LAN in plain HTTP, so a LAN eavesdropper who is also an active man in the middle could pair in the device's place; the same household LAN trust as the LAN page (ADR 0022, ADR 0031). ADR 0039 records this.

### The launcher

One flow, written per platform:

1. `moonlight list <host>`: works means paired, go to 4.
2. Not paired: pick the PIN, send the hint, run `moonlight pair <host> --pin <PIN>`. Moonlight shows its own "enter this PIN on the host" message; the home shows the A card.
3. Pairing failed (B, timeout): stop with Moonlight's own error.
4. `moonlight stream <host> "Couchdogs"`. Quitting the stream (Moonlight's own quit or a device Home path) ends the launcher.

Host unreachable: `list` fails differently from "not paired"; the launcher says "Couchdogs is not reachable at <address>" with the platform's dialog where one exists and exits.

Platforms:

- **Linux (handheld, desktop):** a POSIX sh script plus a `.desktop` file. Finds `moonlight` on PATH or the Flathub app (`flatpak run com.moonlight_stream.Moonlight`). On a SteamOS-like handheld it is added to Steam as a non-Steam game so it shows in Game Mode; the README says how.
- **macOS:** a zipped `Couchdogs.app` bundle whose executable is the same sh flow, calling `/Applications/Moonlight.app/Contents/MacOS/Moonlight`. Unsigned: first open with right-click, Open (README says so).
- **Android, iOS:** no launcher (see non-goals).

### Getting the launcher

The LAN page (signed in, ADR 0031) gets a "Get the Couchdogs app" section with the Linux and macOS downloads. Sign-in stays (my call): a handheld's desktop mode has a browser, and the six-digit code is typed there like on a laptop. The web service writes the host and the server's HTTP port into the script at download time: the first name in `WEB_HOSTS` if set, else `HOST_ADDRESS` (already known to the runner since the QR rollout). If the host's address changes, download again; the README says so. Moonlight keys hosts by the server's unique id from serverinfo, so a host added by hand under a name and the launcher's address merge into one entry and one pairing (check this against the real binary). No secrets go into the download: the hint carries no household credential.

### What changes where

- `stack/server`: pair-hint endpoint on the HTTP port; `Pending` gains the hint (PIN, suggested name, kind); `approve` op on the pair socket; `list` answers carry `hinted`. ctest.
- `stack/shell`: the PIN card's hinted variant (no digit boxes, A Pair / B No, kind preset).
- `stack/web`: approve on the LAN page's pairing form; the launcher downloads, generated from templates.
- `stack/couchdogs` CLI: `pair` approves hinted requests.
- `stack/launcher/` (new): the sh flow, `.desktop`, macOS bundle template. Credits Moonlight's command line in the README; no Moonlight code copied.
- Docs: ADR 0039, README "Pair a device" step, architecture pairing row, roadmap M8 line.

## Left to the builder

- Hint transport details (POST body or query, response codes), as long as the PIN is never logged and the endpoint answers nothing about pairings.
- How the launcher tells "not paired" from "unreachable" from moonlight-qt's `list` output and exit code (check against the real binary).
- The macOS bundle layout and the PIN's random source on each platform.
- Test shape: server ctest for hint matching (same IP, expiry, newest wins, other IP ignored, approve without hint refused), pytest for shell, web and CLI, a shellcheck run on the scripts.

## Checks that need the owner

- Handheld: add the launcher to Steam, first run pairs with one A press on the TV, second run opens straight into the home.
- Mac: same, and Moonlight still reaches a non-Couchdogs host if one exists.
