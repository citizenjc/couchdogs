# Moving from Wolf

If you ran [Wolf](https://github.com/games-on-whales/wolf) before, you can keep its paired devices and its ES-DE and Steam profiles. Both steps only copy; Wolf's folder is never changed.

**Do both before the first `docker compose up`.** A Couchdogs server that starts without Wolf's identity makes its own, and your devices would then need a new PIN.

## 1. Keep your paired devices

In `.env`, set `WOLF_DIR` to Wolf's data folder. On its first start the server imports Wolf's certificate, key and pairings, once. It never replaces an identity that devices have already paired with.

## 2. Copy your app profiles

```bash
./couchdogs import-wolf <Wolf data folder>
```

This is a dry run: it lists what it would copy, skip and leave behind. Run it again with `DRY=0` to copy. It copies Wolf UI's `user` profile: ES-DE to `data/apps/es-de` and Steam to `data/apps/steam`.

What it does not copy:

- **Steam games** (`steamapps`). The output names the folder; set it as `GAMES_DIR` in `.env`, or move the games into `library/games`.
- **Crash dumps** (`core` files, which can be tens of GB). The output names them so you can delete them.
- **An app folder that already has files.** It never merges or deletes.

It refuses to run while an app is open. If a copy fails, remove the leftover `data/apps/.<id>.importing` folder and run it again.

## Troubleshooting

**ES-DE says "emulator not found".** Profiles from Wolf's image can point at that image's emulators. Couchdogs sets that file aside when ES-DE starts (as `es_find_rules.xml.before-couchdogs`), so ES-DE finds the emulators Couchdogs ships.

**Pairing was skipped.** If the server already made its own identity while Wolf had paired devices, the output says so. Stop the server (`docker compose stop server`), move `data/server/` aside yourself, and run `import-wolf` again.
