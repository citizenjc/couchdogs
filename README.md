# Couchdogs

A living-room console that replaces a TV box (Nvidia Shield, Fire TV) and stays reachable from every other screen in the house.

Plug it into the TV over HDMI and it is the box under your TV: a home screen, your apps, your games, a controller. Open Moonlight on a phone, a handheld or a laptop and you get the same home screen and the same running session. Leave a game for hours, come back from another screen, resume. It behaves like apps running on an OS, not like a stream that ends when you disconnect.

The name says both halves: the **couch** (it is a TV box first) and the **dogs** (a pack: many apps, many screens, one home).

Couchdogs is built on [Wolf](https://github.com/games-on-whales/wolf) and the wider [Games on Whales](https://games-on-whales.github.io/) ecosystem. Wolf does the hard part (streaming, encoding, virtual inputs, app containers); Couchdogs finishes it for one specific use: the box under your TV. Full credit to the Games on Whales project.

> Status: private, early. M0 done: the first home server's TV runs from the Compose stack in `stack/`. M1 done: ES-DE under Gamescope, GameCube at full speed. Next: M2 (unbreakable TV session).

## Who it is for

First user: the owner, on a home server with an AMD GPU wired to the TV, shared with other services (camera recording, media server). Later: anyone running Wolf at home who wants a TV box rather than a streaming server.

## Goals

1. **TV-box experience on HDMI.** Turn on the TV, pick up the controller, you are on the home screen. Nothing on screen should ever require a keyboard.
2. **Same session everywhere.** Any Moonlight client sees the same home screen and can join or resume the running session.
3. **Your apps, not every app.** The home screen shows only what you installed. A store lists what is available (Plex, Kodi, YouTube, Steam, ES-DE, ...); pick once to install, then it lives on the home screen.
4. **Controller-first.** A pairing screen for Bluetooth controllers; controllers that connect mid-session just work.
5. **Unbreakable session.** No button on the TV leaves the box in a dead state (today, quitting Wolf UI on the TV leaves HDMI dead).
6. **Console defaults.** One app full screen at a time; memory limits so one runaway app cannot freeze the host.
7. **Direct HDMI output.** When the GPU has the TV attached, show frames directly instead of encode then decode on the same machine (better picture, less GPU load, a path to HDR and audio passthrough).

## Non-goals

- Rewriting Wolf's streaming, encoding, input or container engine.
- Building the apps themselves (Plex, Kodi, emulators come from the Games on Whales Wildlife images or upstream projects).
- Multi-host or Kubernetes deployments (Games on Whales' Fenrir covers that).
- A general desktop. Couchdogs is a console.

## Anti-goals (a failure even if it technically works)

- A pile of host hacks only the author can maintain. Everything must be reproducible from this repo.
- Drifting away from upstream Wolf so updates stop being possible.
- Needing SSH to recover from a normal TV action (quitting an app, a controller disconnecting).
- Freezing the host's other services because a game misbehaved.

## Try it

Needs a Linux host with Docker Compose and a GPU wired to the TV over HDMI or DisplayPort.

1. `git clone` this repo on the host.
2. `./couchdogs setup` (finds the GPU, its HDMI sound and the TV's resolution; asks for your ROM and BIOS folders; writes `stack/.env`).
3. `cd stack && docker compose up -d`. Wolf creates its config on the first start, so run `docker compose stop wolf && docker compose up -d` once more to add the ES-DE entry. Do the same after adding ROM folders or changing `.env`. After updating Couchdogs itself, add `--build` (`docker compose up -d --build`): `wolf-config` and `tv` are built locally.
4. Pair a Moonlight client: open Wolf's pairing page (see the Wolf docs).

Recommended host settings are in [docs/host-setup.md](docs/host-setup.md).

## Docs

| Path | What |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Layers, data flow, what is ours vs upstream |
| [docs/upstream.md](docs/upstream.md) | The Games on Whales ecosystem, known gaps with evidence, what we send upstream |
| [docs/host-setup.md](docs/host-setup.md) | Host settings we recommend but never apply |
| [docs/roadmap.md](docs/roadmap.md) | Milestones and open questions |
| [docs/decisions/](docs/decisions/) | Decisions (ADRs) |
| [AGENTS.md](AGENTS.md) | How to work in this repo (people and AI agents) |
