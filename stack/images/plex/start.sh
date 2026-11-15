#!/bin/bash
# Starts Plex HTPC (flatpak, system install) as an X11 client of
# the screen container's Gamescope. Method after Wildlife's Plex image (Games
# on Whales, MIT, github.com/games-on-whales/gow apps/plex at c6f3f3d).
set -euo pipefail

if [[ -z ${DISPLAY:-} ]]; then
    echo "couchdogs: DISPLAY is not set, Plex needs the screen's X server" >&2
    exit 1
fi

# flatpak finds the app's desktop data through the system exports.
export XDG_DATA_DIRS=/var/lib/flatpak/exports/share:/usr/local/share:/usr/share
# No --tv: Plex HTPC 1.70 does not know it ("Unknown option 'tv'") and then
# hangs before its first window (tried on the host, every start). HTPC is the
# TV interface and opens full screen without it.
exec flatpak run --branch=stable --arch=x86_64 tv.plex.PlexHTPC "$@"
