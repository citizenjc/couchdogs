#!/bin/bash
set -e
# Couchdogs shell (ADR 0010), mounted over the image's /opt/gow/startup-app.sh:
# our Servo kiosk (or Firefox, SHELL_ENGINE=firefox) on the backend's page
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

gow_log "Launching the Couchdogs shell (${COUCHDOGS_SHELL_ENGINE:-servo})"
# Wolf gives the app its own Wayland socket. Gamescope needs it, but a
# Wayland client would also find it and draw there directly, outside
# Gamescope; without it the shell uses Gamescope's X11 display.
if [ "${COUCHDOGS_SHELL_ENGINE:-servo}" = firefox ]; then
  # HOME is Wolf's kept state folder and every container gets a new hostname,
  # so a lock left by a crash looks like Firefox running on another machine and
  # opens a dialog a controller cannot close. Only one Firefox runs here.
  rm -f "$HOME"/.mozilla/firefox/*/lock "$HOME"/.mozilla/firefox/*/.parentlock
  launcher env -u WAYLAND_DISPLAY MOZ_ENABLE_WAYLAND=0 /usr/bin/firefox --kiosk http://127.0.0.1:8970/
else
  # The kiosk exits 2 when the page's content process crashes; start it again.
  # Exit 0 means the window was closed on purpose, which ends the app.
  # shellcheck disable=SC2016 # expanded by the inner bash
  launcher env -u WAYLAND_DISPLAY bash -c 'until couchdogs-kiosk http://127.0.0.1:8970/; do sleep 1; done'
fi
