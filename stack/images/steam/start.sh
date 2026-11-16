#!/bin/bash
# Starts Steam in Big Picture mode as an X11 client of the screen container's
# Gamescope (DISPLAY comes from the runner). After Wildlife's steam.sh (Games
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
# steam.sh restarts itself when the client asks (exit code 42, an update).
exec dbus-run-session -- ./steam.sh -gamepadui "$@"
