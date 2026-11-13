#!/bin/bash
set -e
# Couchdogs shell (ADR 0007), mounted over the Firefox image's
# /opt/gow/startup-app.sh: start the backend, then Firefox in kiosk mode on
# its page, inside Gamescope.
# shellcheck disable=SC1091 # both files exist only inside the image
source /opt/gow/bash-lib/utils.sh
# shellcheck disable=SC1091
source /opt/gow/launch-comp.sh

gow_log "Starting the Couchdogs shell backend"
python3 /couchdogs/shell/server.py &

# Wolf gives the app its own Wayland socket. Gamescope needs it, but a
# Wayland Firefox would also find it and draw there directly, outside
# Gamescope; without it Firefox uses Gamescope's X11 display.
launcher env -u WAYLAND_DISPLAY MOZ_ENABLE_WAYLAND=0 /usr/bin/firefox --kiosk http://127.0.0.1:8970/
