# Your data

Couchdogs keeps two folders, both chosen during setup.

```
~/couchdogs/
  data/          everything Couchdogs keeps
    apps/        each app's settings and saves
    server/      pairings: certificate, key, paired devices
    runner/      household settings, the sign-in code's key, the store cache
  library/       yours; apps mostly only read it
    roms/  bios/  media/  games/
```

## Back up

Back up `data/` and you have every pairing, setting and save. Everything else (the images, the store's cache) downloads again.

## Your library

| Folder | What goes in it | Used by |
|---|---|---|
| `roms/` | One folder per system (`snes`, `psx`, ...) | EmulationStation |
| `bios/` | BIOS files the emulators need | EmulationStation |
| `media/` | Films, shows, music | Plex and Jellyfin (optional: they stream from their own servers) |
| `games/` | Steam's game library | Steam |

A system folder inside `roms/` can be a link to somewhere else; Couchdogs follows it.

## Move a folder

Set the folder in `.env` in the install folder, then run `docker compose up -d`:

- `DATA_DIR` and `LIBRARY_DIR` move the two main folders.
- `ROMS_DIR`, `BIOS_DIR`, `MEDIA_DIR` and `GAMES_DIR` move one library folder each, for example to a NAS share.

Or leave a link in the old place. Every setting is described in [`.env.example`](https://github.com/citizenjc/couchdogs/blob/main/stack/.env.example).

## If a folder is missing

Setup creates your folders. After that, Couchdogs never creates them itself:

- A missing **optional** folder (media, games) is skipped and the app starts without it.
- A missing **required** folder (BIOS, for EmulationStation) stops the app with a message naming the setting.
- If your library is on a network share, make sure the share is mounted before Couchdogs starts, or the apps see empty folders.
