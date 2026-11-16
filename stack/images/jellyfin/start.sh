#!/bin/bash
# Starts Jellyfin Desktop (flatpak, system install) in TV mode as an X11
# client of the screen container's Gamescope (DISPLAY comes from the runner).
set -euo pipefail

if [[ -z ${DISPLAY:-} ]]; then
    echo "couchdogs: DISPLAY is not set, Jellyfin needs the screen's X server" >&2
    exit 1
fi

# flatpak finds the app's desktop data through the system exports.
export XDG_DATA_DIRS=/var/lib/flatpak/exports/share:/usr/local/share:/usr/share
# --device=input: the Flathub build only asks for the GPU, so the pad's
# /dev/input node would not be in its sandbox (jellyfin-desktop issue #237).
# --platform xcb: the screen has an X server only.
exec flatpak run --branch=stable --arch=x86_64 --device=input org.jellyfin.JellyfinDesktop \
    --tv --fullscreen --platform xcb "$@"
