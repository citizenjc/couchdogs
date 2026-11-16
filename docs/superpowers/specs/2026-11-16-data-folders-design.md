# Install folder, prebuilt images and data folders (design)

Status: approved by the owner 2026-11-16 ("let's go with all we discussed").

## Why

The owner wants Couchdogs' folders to be coherent and easy to set up and map, "a bit like hms-docker and other apps do on my host": one folder for what the apps write (one subfolder per app), one root for the household's library with fixed subfolder names. Today the layout is mixed:

- App profiles and saves live under `COUCHDOGS_DATA/profile-data/user/<home>` (Wolf's old layout; the default path ends in `data/wolf`; ES-DE's home is still called `WolfES-DE`).
- The library is three unrelated settings: `ROMS_DIR`, `BIOS_DIR`, `MEDIA_DIR`. Steam games go inside Steam's profile.
- Pairing (`couchdogs-server` volume) and the household password plus runner settings (`couchdogs-runner-state` volume) are Docker volumes, so a backup of the data folder misses them.

## Install (owner approved 2026-11-16)

Owner: "most of the apps I run are a folder in internal/containers and a custom docker compose"; not keen on `/opt/couchdogs`. The model is Immich's and Paperless-ngx's: the install is a folder the user chooses, holding the compose file and its data.

- **Install folder** (anywhere): `compose.yml`, `.env`, the `couchdogs` script, `data/`, `library/`. `cd` there and `docker compose up -d`.
- **Install script, optional:** `curl ... | bash` downloads `compose.yml`, `.env.example` and `couchdogs` into the current folder (or a folder named on the command line) and runs `./couchdogs setup`. By hand it is the same downloads plus setup. No fixed path, never `/opt`.
- **Prebuilt images** (owner's pick over building on the box): published to GitHub's container registry by CI, tagged per release; the install compose pulls them (`pull_policy` back to the default), updates are `docker compose pull && docker compose up -d`. This also settles the Store's "registry or host builds" question for the base images; Store apps follow in their own design.
- **A clone keeps working:** the repo keeps a developer compose that builds the images locally from `stack/`, which stays the source folder; the user-facing compose and the developer one share one service definition (builder decides how: an override file or `include`).
- **The owner's host:** today's `internal/containers/couchdogs/` (a `git archive`) becomes the install folder in the one-time copy below.
- The file is `compose.yml`, the Compose spec's current default name; `docker-compose.yml` is still read for old setups, so a user may rename it.

## Goals

- **One data folder** (`DATA_DIR`) holds everything Couchdogs writes that must survive: back it up and you have everything.
- **One library root** (`LIBRARY_DIR`) with fixed subfolders, so a new install answers two questions.
- **Any library subfolder can live elsewhere** (owner's words: "people are able to set, for their library, specific folders if they already have them somewhere (or they symlink, up to them)"). Both ways work: a `<NAME>_DIR` line in `.env`, or a symlink inside `LIBRARY_DIR`.
- The owner's host moves to the new layout without re-pairing a device or losing a save.

## Non-goals

- Moving the owner's ROM, BIOS or media files. They stay where they are, through override lines.
- Runtime sockets (`couchdogs-tv-x11`, `-tv-run`, `-screens`, `-padd`, `-pair`, `-tools`) stay Docker volumes: they hold nothing to back up.
- The Store's build cache stays in Docker (it is a cache).
- A folder picker on the TV or the LAN page (later, if wanted).

## Anti-goals

- A second, old layout kept as a fallback (owner rule: no Wolf fallback; rollback is the host backup).
- Setup writing into the household's library without saying so, or deleting anything there.

## Approaches considered

1. **Two roots** (picked by the owner): `DATA_DIR` for what Couchdogs writes, `LIBRARY_DIR` for the household's files, per-subfolder overrides.
2. One root for everything (hms-docker's single mount path). Simplest to explain, but most libraries already live on shared storage and would have to move or be linked.
3. Keep the separate settings and only tidy them (drop `wolf`, move volumes into the data folder). Least work, still one question per folder and no single "your stuff" place.

## The layout

Both folders sit in the install folder, next to the compose file, by default (owner: "the project lives in its own folder and both folders are inside it next to a docker compose"):

```
<install folder>/
  compose.yml  .env  couchdogs
  data/        DATA_DIR default
  library/     LIBRARY_DIR default
```

Either can point elsewhere in `.env` (a big library usually lives on shared storage), and each library subfolder can point elsewhere on its own.


```
DATA_DIR/
  apps/<app id>/        the app's home (profile, saves, settings); was profile-data/user/<home>
  server/               cert.pem, key.pem (0600), uniqueid, hostname, clients.json; was volume couchdogs-server
  runner/               settings.json, household.json; was volume couchdogs-runner-state
LIBRARY_DIR/
  roms/                 one subfolder per system (rom-aliases decide the ES-DE name, as today)
  bios/
  media/                films, shows, music (optional)
  games/                Steam's library folder (read-write)
```

- `<app id>` is the recipe's `id` (`es-de`, `plex`, `jellyfin`, `steam`, `vacuumtube`). The recipe `home:` field goes away (my call: one name per app, the one the Store and the runner already use).
- `server/` is 0700 (it holds the key); `apps/<id>/` is owned by the app user (uid 1000), as the profile folders are today.

## Settings

- `.env` gets `DATA_DIR` and `LIBRARY_DIR`. `COUCHDOGS_DATA` goes away.
- `ROMS_DIR`, `BIOS_DIR`, `MEDIA_DIR`, `GAMES_DIR` become optional overrides. Unset means `LIBRARY_DIR/<name>`. One rule for every household folder: the runner's `folder_path` falls back to `LIBRARY_DIR/<folder>`; compose's own uses (the runner's read-only `/roms` listing mount) use `${ROMS_DIR:-${LIBRARY_DIR}/roms}`.
- A missing library subfolder means "not there" (an `optional` mount is skipped; a required one gives today's clear error naming the setting), never a silent empty mount.
- Symlinks: a library subfolder that is a symlink works, because Docker resolves a bind source on the host. Symlinks inside `roms/` per system (pointing outside the library) do not resolve inside a container; the runner binds the link's target instead (it can read the link from its listing mount). My call, so "symlink, up to them" works at both levels.
- Moving from Wolf (a fresh install that had Wolf): `WOLF_DIR` (optional) points at Wolf's old data folder; the server imports its cert and pairings into `DATA_DIR/server` once, as `import_wolf.py` does today from `COUCHDOGS_DATA/cfg`.

## Setup (`./couchdogs setup`)

- Asks two folders, each defaulting to the folder beside the compose file: "Couchdogs data folder" (`./data`) and "Library folder" (`./library`), written to `.env` as absolute paths. Enter accepts the default.
- For each library subfolder it prints where it points and whether it exists, e.g. `roms -> /srv/library/roms (missing)`; with the user's OK it creates the missing ones (empty), never touching existing ones. An override set in the environment or kept from `.env` is shown as `(set by ROMS_DIR)`.
- Keeps `DATA_DIR`, `LIBRARY_DIR` and any override on a rewrite, as it keeps `COUCHDOGS_DATA` today.

## Moving an existing install (the owner's host)

Not shipped (owner, 2026-11-16: "I wouldn't ship it, unless it can be used for current wolf users"). Only the owner's host has the old layout, so the move is a one-off rollout script outside the repo (DRY by default, backups, the owner's OK), which:

1. Copies (never moves) `COUCHDOGS_DATA/profile-data/user/<old home>` to `DATA_DIR/apps/<id>/` (old `home:` names are the mapping), keeping owners and modes.
2. Copies `settings.json` and `household.json` from the `couchdogs-runner-state` volume to `DATA_DIR/runner`, and the `couchdogs-server` volume to `DATA_DIR/server`.
3. Writes the new `.env` (`DATA_DIR`, `LIBRARY_DIR`, the ROM and BIOS folders as override lines), backing up the old one.
4. Prints file and byte counts per folder, source and copy, before the stack restarts.

The old folders and volumes stay as the rollback.

**Wolf users** (owner: Wolf "does have 2.3k stars so there might be some people interested in a direct migration path"): `./couchdogs import-wolf <wolf data folder>` is shipped. DRY by default (`DRY=0` acts), copies only, never moves or deletes, refuses while an app runs:

1. Pairings and identity: the server's existing `import_wolf.py` logic (cert, key, paired clients from `config.toml`) into `DATA_DIR/server`, skipped when `server/` already has state.
2. App profiles for apps both have: Wolf's `profile-data/user/<Wolf app>` to `DATA_DIR/apps/<id>/` through one mapping table (ES-DE: `WolfES-DE`; Steam: Wolf's Steam profile folder name, the builder checks it in Wolf's source). A target that already has files is skipped and named, never merged.
3. Every other Wolf profile is listed as "not copied, no Couchdogs app".
4. Counts per folder (files, bytes), source and copy.

The owner's host uses it for the profiles (its `COUCHDOGS_DATA` is a Wolf data folder); only the two volumes (runner settings and household password, and the server state already imported from Wolf) need the one-off script. So `import-wolf` runs on real Wolf data before it ships.

## Calls made after the builder check (mine, correct me)

- **Docker's client config stays out of the data folder.** `/state/docker` (`DOCKER_CONFIG`, the buildx client state) moves to its own volume `couchdogs-runner-docker`; it is a cache, not data. the host move copies only `settings.json` and `household.json` into `DATA_DIR/runner`.
- **Setup always writes absolute paths** to `.env`, because the runner builds Docker binds from those strings. `DATA_DIR/server` and `DATA_DIR/runner` replace the `couchdogs-server` and `couchdogs-runner-state` volumes as plain bind mounts.
- **Docker never creates our folders** (it would make them root-owned). Setup creates `DATA_DIR/{apps,server,runner}` and missing library subfolders; the runner creates `apps/<id>/` owned by uid 1000 before an app's first start; `server/` is 0700, owned by the user the server runs as. A container that starts with its folder missing exits with a message naming the folder.
- **Wolf import:** `WOLF_DIR` is optional; compose mounts `${WOLF_DIR:-./wolf-none}/cfg` read-only (an empty folder when unset), and `import_wolf.py` keeps skipping once its done-marker exists in `server/`, so the owner's migrated host never re-imports. The host's new `.env` leaves `WOLF_DIR` unset.
- **`_home_in_use` and `home:` go**, with their Wolf-path tests (no Wolf fallback).
- **Steam games:** Steam is not on the owner's host yet, so nothing to move; `games` is an optional mount, as `media` already is for Plex and Jellyfin.

## What the builder decides

- Where the volume copy runs (a throwaway container mounting the volume and `DATA_DIR`).
- Test layout, names of helpers, the exact setup wording.
- How docs move (architecture rows, host-setup, README "Moving from Wolf", `.env.example`); an ADR records the layout as Proposed.
