#!/bin/bash
# Starts Steam in Big Picture mode in its own nested Gamescope, itself an X11
# client of the screen container's Gamescope (DISPLAY comes from the runner;
# ADR 0021). After Wildlife's steam.sh (Games
# on Whales, MIT, github.com/games-on-whales/gow apps/steam/build-fedora at
# c6f3f3d).
set -euo pipefail

if [[ -z ${DISPLAY:-} ]]; then
    echo "couchdogs: DISPLAY is not set, Steam needs the screen's X server" >&2
    exit 1
fi

steam_dir=$HOME/.local/share/Steam
# First start: Valve's bootstrap, which then downloads the client itself and
# keeps it up to date. Everything lives on the profile folder.
if [[ ! -f $steam_dir/steam.sh ]]; then
    mkdir -p "$steam_dir"
    tar xJf /opt/steam/bootstraplinux_ubuntu12_32.tar.xz -C "$steam_dir"
fi
# Steam looks for itself through ~/.steam/steam. Only a link or nothing is
# replaced: a real folder there is someone's data.
mkdir -p "$HOME/.steam"
if [[ -L $HOME/.steam/steam || ! -e $HOME/.steam/steam ]]; then
    ln -sfn "$steam_dir" "$HOME/.steam/steam"
fi

# Steam's scripts ask questions with zenity or xterm, which a pad cannot
# answer; with this desktop name they only log them (bin_steam.sh).
export XDG_CURRENT_DESKTOP=gamescope
cd "$steam_dir"

# The nested Gamescope gets a private runtime folder: the shared one holds the
# screen's own gamescope-0 socket, which Steam would otherwise find. Sound
# still goes to the screen (PULSE_SERVER comes from the runner).
runtime=$(mktemp -d /tmp/couchdogs-steam-XXXXXX)
chmod 700 "$runtime"
export XDG_RUNTIME_DIR=$runtime
# -e: Steam integration (Steam sets the focus atoms of this Gamescope). 1080p
# inside; the screen's Gamescope scales the window to the TV.
# steam.sh restarts itself when the client asks (exit code 42, an update).
# couchdogs-steam-session also starts keep-big-picture on the nested display,
# which reopens Big Picture when someone leaves it for the desktop client.
gamescope --backend sdl -e -f -W 1920 -H 1080 -w 1920 -h 1080 -- \
    dbus-run-session -- couchdogs-steam-session -gamepadui "$@" &
gamescope_pid=$!
# A stop (the runner allows 15 s) asks Steam to shut down, so a self-update,
# a download or a cloud sync is not cut off when Gamescope goes; Steam's exit
# then ends Gamescope. Only if Steam cannot be asked is Gamescope stopped.
# shellcheck disable=SC2329 # called by the trap below
shut_down() {
    timeout 10 ./steam.sh -shutdown > /dev/null 2>&1 || kill -TERM "$gamescope_pid" 2> /dev/null || true
}
trap shut_down TERM INT
status=0
wait "$gamescope_pid" || status=$?
# A trapped signal ends the first wait early; wait for Gamescope itself.
if kill -0 "$gamescope_pid" 2> /dev/null; then
    status=0
    wait "$gamescope_pid" || status=$?
fi
exit "$status"
