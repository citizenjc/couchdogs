#!/bin/bash
# Starts VacuumTube as an X11 client of the screen container's Gamescope
# (DISPLAY comes from the runner). Its settings and the YouTube sign-in live
# in ~/.config/VacuumTube, on the profile folder.
set -euo pipefail

if [[ -z ${DISPLAY:-} ]]; then
    echo "couchdogs: DISPLAY is not set, VacuumTube needs the screen's X server" >&2
    exit 1
fi

# --no-sandbox: Chromium's sandbox needs user namespaces or a setuid helper,
# and the app container has neither (Docker's default seccomp profile). The
# container is the boundary then: YouTube's page runs as retro in a container
# with only the profile folder, the GPU and the sound socket.
# --fullscreen is forced, so leaving full screen is not remembered.
exec /opt/vacuumtube/vacuumtube --fullscreen --no-sandbox "$@"
