#!/bin/bash
# Starts ES-DE as an X11 client of the screen container's Gamescope (DISPLAY
# comes from the runner). The base entrypoint has already run the hooks and
# dropped to retro. No splash and no update check: the image pins the version.
set -euo pipefail

if [[ -z ${DISPLAY:-} ]]; then
    echo "couchdogs: DISPLAY is not set, ES-DE needs the screen's X server" >&2
    exit 1
fi

exec /opt/es-de/AppRun --no-splash --no-update-check "$@"
