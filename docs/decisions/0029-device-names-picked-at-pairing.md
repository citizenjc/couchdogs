# 0029: Device names are picked at pairing, renamed in Settings

Status: Proposed (2026-11-17, owner asked for names; "identify it from device metadata")

## Context

A paired device shows as "Device at <ip>" in Join, toasts and the PIN card when the router gives it no DNS name (the handheld today). Moonlight sends no useful metadata at pairing: `devicename` is a fixed string, the User-Agent names only the HTTP library, and the screen size arrives only with the first launch. A phone and a handheld can send the same launch size, so size alone cannot name a device. The owner also asked for a Settings place for the TV's own options ("the TV has options per app. We need couchdogs settings"), and the device list belongs there, not in an app's Options menu.

## Decision

The PIN card asks "What is it?" with Handheld, Phone, Tablet, Laptop and PC, picked with the pad (default the request's DNS name if there is one, else Handheld). The server stores the pick as the client's `name` in `clients.json`; a name already in use gets a number ("Handheld 2"). The pair socket gains `devices` (list paired devices: id, name), `rename` (id, name, the same five kinds) and `forget` (remove the pairing; a stream already running is not cut). The TV's Settings page lists the devices under "Devices", with Rename and Forget. The runner reads the name from the server at each launch, so Join lists and toasts follow a rename on the device's next connect.

Not chosen: guessing the kind from the launch size (wrong for a handheld at 1080p, and unknown at pairing); free text on the TV (typing with a pad); naming from the Moonlight client string (it is the same on every client).

## Consequences

Pairing gains one pick. Devices paired before this keep their stored name until renamed, and a pairing imported from Wolf keeps its name. Names are user content shown on the TV, never logged with certificates. A rename reaches the device at its next connect: the runner makes that screen again then, unless an app runs on it (that screen would lose its display), so such a screen keeps the old name until its apps close and it stops. Renaming or forgetting from the LAN page is a later change; the pair socket is the one path today.
