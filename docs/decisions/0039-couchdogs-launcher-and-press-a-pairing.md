# 0039: Couchdogs launcher around stock Moonlight, press A to pair

Status: Proposed (2026-11-21, owner picked "1 first")

## Context

Owner: a client "that can still connect to moonlight but by default connect directly to couchdogs, since its menu is the real controlling hub". The roadmap's M8 planned a Moonlight fork for no-PIN pairing and join-before-connect. Join already lives in every Couchdogs home, so the open needs are opening straight into Couchdogs and pairing without typing a PIN with a pad. Stock moonlight-qt already has `list`, `pair <host> --pin NNNN` and `stream <host> "<app>"` on its command line.

## Decision

A small launcher per platform (Linux sh + `.desktop`, macOS `.app`), downloaded from the LAN page with the host baked in, drives stock Moonlight: paired means stream the Couchdogs app; not paired means pick a PIN, send it to the server as a pair hint on the HTTP port, then `moonlight pair --pin`. A request with a hint from the same IP within 60 s shows on every home, the LAN page and `./couchdogs pair` as "Pair <kind> at <address>?" with A to approve; the server finishes pairing with the stored PIN. Requests without a hint keep the typed PIN. Design: `docs/superpowers/specs/2026-11-21-m8-couchdogs-launcher-design.md`.

Not chosen: patching moonlight-qt (we would build, sign and ship a desktop app and track upstream), patching moonlight-qt and Moonlight Android (twice that; iOS still out). Revisit if Moonlight's own windows bother the owner in daily use.

## Consequences

No Moonlight code copied or forked. Android and iOS keep the typed PIN (Android gets Moonlight's own home-screen shortcut). Approving is weaker than typing a PIN: anyone on the LAN can raise a card, and the PIN crosses the LAN in plain HTTP, so pairing relies on a person approving the right card (name and address shown) and on the household LAN, the same trust as the LAN page (0022, 0031). The server never logs or shows the PIN.
