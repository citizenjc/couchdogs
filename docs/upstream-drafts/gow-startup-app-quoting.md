# Draft: ES-DE does not start with RUN_GAMESCOPE=1

Target: games-on-whales/gow, ES-DE image. Not posted; needs the owner's OK (AGENTS.md rule 6).

---

**Title:** es-de: startup-app.sh quotes the command, so ES-DE does not start under Gamescope

With `RUN_GAMESCOPE=1`, ES-DE never appears. `/opt/gow/startup-app.sh` ends with:

```bash
launcher "/Applications/esde.AppImage --appimage-extract-and-run --no-update-check"
```

`launcher` (in `launch-comp.sh`) runs `gamescope ... -- "$@"`, so Gamescope gets one argument and tries to execute a file named `/Applications/esde.AppImage --appimage-extract-and-run --no-update-check`. Under sway the string is split again by the sway config, which is why the default works.

Fix: drop the quotes.

```bash
launcher /Applications/esde.AppImage --appimage-extract-and-run --no-update-check
```

Tested with the image pinned in `stack/wolf-config/apps/es-de.toml` on an AMD GPU: ES-DE starts under Gamescope, launches Dolphin full screen, Not yet checked with `RUN_SWAY=1`; do that before posting.
