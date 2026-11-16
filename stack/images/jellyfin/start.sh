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
# QTWEBENGINE_DISABLE_SANDBOX: in a Flatpak, Qt WebEngine starts its renderers
# through the Flatpak portal over the session bus; neither exists here, and
# Chromium then stops itself at start (exit 133, tried on the host). The
# container and Flatpak's own bwrap stay the boundary.
exec flatpak run --branch=stable --arch=x86_64 --device=input \
    --env=QTWEBENGINE_DISABLE_SANDBOX=1 org.jellyfin.JellyfinDesktop \
    --tv --fullscreen --platform xcb "$@"
