#!/bin/bash
# Starts Plex HTPC (flatpak, system install) in TV mode as an X11 client of
# the screen container's Gamescope. Method after Wildlife's Plex image (Games
# on Whales, MIT, github.com/games-on-whales/gow apps/plex at c6f3f3d).
set -euo pipefail

if [[ -z ${DISPLAY:-} ]]; then
    echo "couchdogs: DISPLAY is not set, Plex needs the screen's X server" >&2
    exit 1
fi

# flatpak finds the app's desktop data through the system exports.
export XDG_DATA_DIRS=/var/lib/flatpak/exports/share:/usr/local/share:/usr/share
exec flatpak run --branch=stable --arch=x86_64 tv.plex.PlexHTPC --tv "$@"
