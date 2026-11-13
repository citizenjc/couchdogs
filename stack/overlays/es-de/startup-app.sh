#!/bin/bash
set -e
# Couchdogs' copy of the image's /opt/gow/startup-app.sh (ADR 0005), mounted
# over it. Upstream passes the ES-DE command as one quoted string: sway splits
# it, but Gamescope tries to run a file with that whole name and ES-DE never
# starts. The only change is the missing quotes; launcher() stays upstream's.
# shellcheck disable=SC1091 # both files exist only inside the image
source /opt/gow/bash-lib/utils.sh
# shellcheck disable=SC1091
source /opt/gow/launch-comp.sh

gow_log "Launching EmulationStation-Desktop Edition"
launcher /Applications/esde.AppImage --appimage-extract-and-run --no-update-check
