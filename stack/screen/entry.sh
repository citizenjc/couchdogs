#!/bin/bash
# Couchdogs screen (compose `screen-tv`, ADR 0009): PipeWire for every app on
# this screen, then Gamescope as DRM master of the TV output. Apps and the
# shell are X11 clients in other containers (shared /tmp/.X11-unix volume);
# the runner sets which one is in front through Gamescope's root properties.
#
# DRY=1 prints the commands instead of running them (tests). SYSFS_ROOT
# replaces /sys there.
set -euo pipefail

DRY=${DRY:-0}
SYS=${SYSFS_ROOT:-/sys}
RUN_DIR=/run/couchdogs

run() {
    if [ "$DRY" = 1 ]; then echo "$*"; else "$@"; fi
}

# Respawn a sound daemon if it dies; Gamescope (PID 1's child) keeps the
# container up, so nothing else would start it again.
keep() {
    if [ "$DRY" = 1 ]; then echo "$* &"; return; fi
    ( while true; do "$@" || true; echo "couchdogs-screen: $1 exited, restarting" >&2; sleep 1; done ) &
}

if [[ ! ${TV_RESOLUTION:-1920x1080} =~ ^([0-9]+)x([0-9]+)$ ]]; then
    echo "couchdogs-screen: TV_RESOLUTION must look like 1920x1080, got '${TV_RESOLUTION}'" >&2
    exit 1
fi
width=${BASH_REMATCH[1]}
height=${BASH_REMATCH[2]}
fps=${TV_FPS:-60}

# The connected output of our card. Gamescope alone takes the first connector,
# plugged in or not (the same trap as kmssink in ADR 0008).
card=$(basename "${DRI_CARD:-/dev/dri/card0}")
connector=${TV_KMS_CONNECTOR_NAME:-}
if [ -z "$connector" ]; then
    for status in "$SYS/class/drm/$card"-*/status; do
        [ -f "$status" ] || continue
        if [ "$(cat "$status")" = connected ]; then
            dir=$(basename "$(dirname "$status")")
            connector=${dir#"$card"-}
            break
        fi
    done
fi
output=()
if [ -n "$connector" ]; then
    output=(-O "$connector")
else
    echo "couchdogs-screen: no connected output on $card, letting Gamescope pick" >&2
fi

# The default sink: the HDMI audio of the TV's GPU. PipeWire names ALSA sinks
# after the PCI slot of the sound card, e.g. alsa_output.pci-0000_01_00.1.hdmi-stereo.
sink=${SCREEN_AUDIO_SINK:-}
if [ -z "$sink" ]; then
    slot=$(basename "$(readlink -f "$SYS/class/sound/card${SOUND_CARD:-0}/device" || true)")
    # PCI slot 0000:01:00.1 -> pci-0000_01_00.1 (PipeWire keeps the dot).
    match="alsa_output.pci-${slot//:/_}.*"
else
    match=$sink
fi

# Root runs the daemons; apps run as uid 1000 in other containers and
# connect through the shared volume, so the dir and sockets are open to all.
run mkdir -p "$RUN_DIR"
run chmod 1777 "$RUN_DIR"
export XDG_RUNTIME_DIR=$RUN_DIR
if [ "$DRY" != 1 ]; then
    rm -f /tmp/.X*-lock /tmp/.X11-unix/X*
fi
keep pipewire
keep wireplumber
keep pipewire-pulse

set_sink() {
    # Up to 15 s for the sockets and the ALSA sinks to appear.
    for _ in $(seq 75); do
        [ -S "$RUN_DIR/pulse/native" ] && [ -S "$RUN_DIR/pipewire-0" ] && break
        sleep 0.2
    done
    chmod 0777 "$RUN_DIR/pulse/native" "$RUN_DIR/pipewire-0" || true
    for _ in $(seq 75); do
        name=$(pactl list short sinks 2>/dev/null | awk '{print $2}' | while read -r s; do
            # shellcheck disable=SC2053 # $match is a glob on purpose
            if [[ $s == $match ]]; then echo "$s"; break; fi
        done)
        if [ -n "$name" ]; then
            pactl set-default-sink "$name" && echo "couchdogs-screen: default sink $name"
            return
        fi
        sleep 0.2
    done
    echo "couchdogs-screen: no sink matching $match, keeping PipeWire's choice" >&2
}

if [ "$DRY" = 1 ]; then
    echo "chmod 0777 $RUN_DIR/pulse/native $RUN_DIR/pipewire-0"
    echo "default sink: $match"
else
    set_sink &
fi

# WLR_LIBINPUT_NO_DEVICES: no /dev/input here (padd owns the pads), and
# Gamescope aborts with /run/udev mounted but no input devices without it.
# LIBSEAT_BACKEND=noop: no seat manager in a container. R600_DEBUG=nodcc
# (AMD display compression off) is kept from the setup that passed on the TV.
# `sleep infinity` keeps Gamescope up with no app of its own.
run exec env WLR_LIBINPUT_NO_DEVICES=1 LIBSEAT_BACKEND=noop R600_DEBUG=nodcc XDG_RUNTIME_DIR="$RUN_DIR" \
    gamescope --backend drm "${output[@]}" -e -W "$width" -H "$height" -w "$width" -h "$height" -r "$fps" -- sleep infinity
