#!/bin/bash
# Couchdogs base entrypoint (/usr/local/bin/couchdogs-entry).
#
# The model is Wildlife's base image entrypoint (Games on Whales, MIT,
# github.com/games-on-whales/gow images/base/build-fedora/overlay/entrypoint.sh
# at c6f3f3d): as root, source every /etc/cont-init.d/*.sh in order, then run
# the app as the unprivileged user. Rewritten for our base: the user is baked
# into the image (uid/gid 1000), setpriv (util-linux) instead of gosu, and the
# command is exec'd as given instead of through `bash -c`.
#
# COUCHDOGS_RUN_AS=root keeps root (the screen image: Gamescope is DRM
# master). DRY=1 prints what it would source and run (test hook).
set -euo pipefail

hooks=${COUCHDOGS_CONT_INIT:-/etc/cont-init.d}
dry=${DRY:-0}

if (($# == 0)); then
    echo "couchdogs-entry: no command to run" >&2
    exit 64
fi

# Started as another user (docker run --user): no hooks, no drop, as Wildlife.
if [[ "$dry" != 1 && "$(id -u)" != 0 ]]; then
    exec "$@"
fi

# Sourced so a hook can export variables for the app, as in Wildlife's model.
# From a function with no arguments of its own: a hook that reads $1 (the
# overlay hook does) must not see the app's command line.
source_hook() {
    # shellcheck source=/dev/null
    source "$1"
}

for hook in "$hooks"/*.sh; do
    [[ -f "$hook" ]] || continue
    if [[ "$dry" == 1 ]]; then
        echo "source $hook"
    else
        echo "couchdogs-entry: $hook" >&2
        source_hook "$hook"
    fi
done

if [[ "${COUCHDOGS_RUN_AS:-retro}" == root ]]; then
    run=("$@")
else
    # 1000 matches the runner (stack/runner/spec.py) and the profile folders'
    # owner on the host. --init-groups picks up the device groups the
    # 20-couchdogs-devices.sh hook just added.
    # COUCHDOGS_HOME is a test hook; apps always get /home/retro.
    home=${COUCHDOGS_HOME:-/home/retro}
    # Docker creates a missing bind-mount source (a new app's profile folder)
    # as root:root, and the app could not write its own HOME. Only the folder
    # itself, never recursive: an existing profile holds the user's saves.
    if [[ -d "$home" && "$(stat -c %u "$home")" == 0 ]]; then
        if [[ "$dry" == 1 ]]; then
            echo "chown 1000:1000 $home"
        else
            chown 1000:1000 "$home"
        fi
    fi
    export HOME=/home/retro USER=retro LOGNAME=retro
    run=(setpriv --reuid=1000 --regid=1000 --init-groups -- "$@")
fi

if [[ "$dry" == 1 ]]; then
    echo "exec ${run[*]}"
    exit 0
fi
exec "${run[@]}"
