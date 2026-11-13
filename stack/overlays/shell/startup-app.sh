#!/bin/bash
set -e
# Couchdogs shell (ADR 0007), mounted over the Firefox image's
# /opt/gow/startup-app.sh: Firefox in kiosk mode on the backend's page
# (started by cont-init.sh), inside Gamescope.
# shellcheck disable=SC1091 # both files exist only inside the image
source /opt/gow/bash-lib/utils.sh
# shellcheck disable=SC1091
source /opt/gow/launch-comp.sh

# Wait up to 10 s for the backend, or Firefox opens on an error page.
for _ in $(seq 50); do
  (exec 3<>/dev/tcp/127.0.0.1/8970) 2>/dev/null && break
  sleep 0.2
done

# HOME is Wolf's kept state folder and every container gets a new hostname,
# so a lock left by a crash looks like Firefox running on another machine and
# opens a dialog a controller cannot close. Only one Firefox runs here.
rm -f "$HOME"/.mozilla/firefox/*/lock "$HOME"/.mozilla/firefox/*/.parentlock

gow_log "Launching the Couchdogs shell"
# Wolf gives the app its own Wayland socket. Gamescope needs it, but a
# Wayland Firefox would also find it and draw there directly, outside
# Gamescope; without it Firefox uses Gamescope's X11 display.
launcher env -u WAYLAND_DISPLAY MOZ_ENABLE_WAYLAND=0 /usr/bin/firefox --kiosk http://127.0.0.1:8970/
