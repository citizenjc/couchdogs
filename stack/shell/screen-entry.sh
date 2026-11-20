#!/bin/bash
# Couchdogs shell on the screen (compose `shell`, M5): the backend with the
# runner behind it, and the Servo kiosk as an X11 client of the screen's
# Gamescope (shared /tmp/.X11-unix volume).
set -euo pipefail

# Prepare /run/udev so padd can hot-plug this container's own virtual pad.
# shellcheck disable=SC1090 # mounted by compose
source "${UDEV_HOOK:-/etc/cont-init.d/40-couchdogs-udev.sh}"

# The backend (127.0.0.1:8970) asks the runner for apps; restart it if it dies.
(
    while true; do
        python3 /couchdogs/shell/server.py || true
        echo "couchdogs-shell: backend exited, restarting" >&2
        sleep 1
    done
) &

# The socket alone is not enough: Gamescope's window manager is up only once
# the screen's mark is there (see couchdogs-screen), and a window mapped
# before that crashes Xwayland on its first frame. The mark comes about a
# second after the socket; a screen from an image before the mark never makes
# one, so after 10 s the kiosk starts anyway.
wait_for_screen() {
    until [ -S /tmp/.X11-unix/X0 ]; do sleep 0.5; done
    for _ in $(seq 100); do
        [ -e /tmp/.X11-unix/couchdogs-wm-ready ] && return
        sleep 0.1
    done
    echo "couchdogs-shell: no window manager mark after 10 s, starting anyway" >&2
}

wait_for_screen
# Up to 10 s for the backend, or the kiosk opens on an error page (it
# reloads once the backend answers, but this saves the flash).
for _ in $(seq 50); do
    (exec 3<>/dev/tcp/127.0.0.1/8970) 2>/dev/null && break
    sleep 0.2
done

# X11 only: a Wayland client would draw outside Gamescope.
export DISPLAY=:0
unset WAYLAND_DISPLAY
# The kiosk exits 2 when the page crashes and fails when the screen restarts;
# start it again once the screen is back. Exit 0 (window closed on purpose)
# also restarts: on the TV the shell is always there.
while true; do
    couchdogs-kiosk http://127.0.0.1:8970/ || echo "couchdogs-shell: kiosk exited ($?), restarting" >&2
    sleep 1
    wait_for_screen
done
