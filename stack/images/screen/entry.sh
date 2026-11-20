#!/bin/bash
# Couchdogs screen (compose `screen-tv`, ADR 0009): PipeWire for every app on
# this screen, then Gamescope as DRM master of the TV output. Apps and the
# shell are X11 clients in other containers (shared /tmp/.X11-unix volume);
# the runner sets which one is in front through Gamescope's root properties.
#
# SCREEN_BACKEND=headless is the same screen for a remote device (M6a): no
# card, no output and no sound card, so Gamescope draws offscreen and the
# sound goes to a null sink the server captures. The runner starts it.
#
# The TV's picture size (ADR 0034) is TV_RESOLUTION unless Settings > Picture
# size picked one: the runner writes it to picture-size in the run directory
# (the tv-run volume, so it outlives this container). This script writes back
# what it used (tv-size) and what the TV offers (tv-modes) for that row.
#
# DRY=1 prints the commands instead of running them (tests). SYSFS_ROOT
# replaces /sys there, SCREEN_RUN_DIR the run directory.
set -euo pipefail

DRY=${DRY:-0}
SYS=${SYSFS_ROOT:-/sys}
RUN_DIR=${SCREEN_RUN_DIR:-/run/couchdogs}
backend=${SCREEN_BACKEND:-drm}
if [ "$backend" != drm ] && [ "$backend" != headless ]; then
    echo "couchdogs-screen: SCREEN_BACKEND must be drm or headless, got '$backend'" >&2
    exit 1
fi

run() {
    if [ "$DRY" = 1 ]; then echo "$*"; else "$@"; fi
}

# Respawn a sound daemon if it dies; Gamescope (PID 1's child) keeps the
# container up, so nothing else would start it again. Runs after `umask 000`
# (below), so the sockets a respawned daemon binds are open to all.
keep() {
    if [ "$DRY" = 1 ]; then echo "$* &"; return; fi
    ( while true; do "$@" || true; echo "couchdogs-screen: $1 exited, restarting" >&2; sleep 1; done ) &
}

# Apps run as uid 1000 in other containers. pipewire-pulse makes pulse/ with
# mkdir(0700) as root (module-protocol-pulse/utils.c; umask cannot widen
# that), so open the dir and both sockets, and again after every respawn.
OPEN_PERMS="chmod 0755 $RUN_DIR/pulse; chmod 0777 $RUN_DIR/pulse/native $RUN_DIR/pipewire-0"
open_perms() {
    if [ "$DRY" = 1 ]; then echo "every 2 s: $OPEN_PERMS"; return; fi
    while true; do
        [ -d "$RUN_DIR/pulse" ] && chmod 0755 "$RUN_DIR/pulse" 2>/dev/null || true
        for sock in "$RUN_DIR/pulse/native" "$RUN_DIR/pipewire-0"; do
            [ -S "$sock" ] && chmod 0777 "$sock" 2>/dev/null || true
        done
        sleep 2
    done &
}

# The connected output of our card. Gamescope alone takes the first connector,
# plugged in or not (the same trap as kmssink in ADR 0008). A headless screen
# has no card: nothing to probe.
output=()
if [ "$backend" = drm ]; then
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
    if [ -n "$connector" ]; then
        output=(-O "$connector")
    else
        echo "couchdogs-screen: no connected output on $card, letting Gamescope pick" >&2
    fi
fi

if [ "$backend" = headless ]; then
    # A device screen's size comes from the client, not from the TV's mode.
    resolution=${SCREEN_RESOLUTION:-1280x720}
    res_var=SCREEN_RESOLUTION
    fps=${SCREEN_FPS:-60}
else
    resolution=${TV_RESOLUTION:-1920x1080}
    res_var=TV_RESOLUTION
    fps=${TV_FPS:-60}
    # The sizes the TV takes, one per line, as the kernel lists them (best
    # first, a size repeated once per refresh rate). Empty when the output is
    # unknown: then any picked size is tried.
    modes=""
    if [ -n "${connector:-}" ]; then
        modes=$(awk '!seen[$0]++' "$SYS/class/drm/$card-$connector/modes" 2>/dev/null || true)
    fi
    picked=$(head -n 1 "$RUN_DIR/picture-size" 2>/dev/null || true)
    if [ -n "$picked" ]; then
        if [[ ! $picked =~ ^[0-9]+x[0-9]+$ ]]; then
            echo "couchdogs-screen: ignoring picture-size '$picked': not like 1920x1080" >&2
        elif [ -n "$modes" ] && ! grep -qxF "$picked" <<<"$modes"; then
            # Another TV on the same output: keep a size this one shows.
            echo "couchdogs-screen: ignoring picture-size $picked: the TV does not offer it" >&2
        else
            resolution=$picked
            res_var="Settings > Picture size"
        fi
    fi
fi
if [[ ! $resolution =~ ^([0-9]+)x([0-9]+)$ ]]; then
    echo "couchdogs-screen: $res_var must look like 1920x1080, got '$resolution'" >&2
    exit 1
fi
width=${BASH_REMATCH[1]}
height=${BASH_REMATCH[2]}

# The default sink: the HDMI audio of the TV's GPU. PipeWire names ALSA sinks
# after the PCI slot of the sound card, e.g. alsa_output.pci-0000_01_00.1.hdmi-stereo.
# A headless screen has no sound card; its null sink below is `couchdogs`.
if [ "$backend" = headless ]; then
    match=couchdogs
else
    sink=${SCREEN_AUDIO_SINK:-}
    if [ -z "$sink" ]; then
        slot=$(basename "$(readlink -f "$SYS/class/sound/card${SOUND_CARD:-0}/device" || true)")
        # PCI slot 0000:01:00.1 -> pci-0000_01_00.1 (PipeWire keeps the dot).
        match="alsa_output.pci-${slot//:/_}.*"
    else
        match=$sink
    fi
fi

# Root runs the daemons; apps connect through the shared volume.
run mkdir -p "$RUN_DIR"
run chmod 1777 "$RUN_DIR"
if [ "$backend" = drm ]; then
    # For Settings > Picture size (the runner reads both through tv-run).
    if [ "$DRY" = 1 ]; then
        echo "tv-size: $resolution"
        echo "tv-modes: $(tr '\n' ' ' <<<"$modes")"
    else
        printf '%s\n' "$resolution" > "$RUN_DIR/tv-size"
        printf '%s\n' "$modes" > "$RUN_DIR/tv-modes"
    fi
fi
export XDG_RUNTIME_DIR=$RUN_DIR
if [ "$DRY" != 1 ]; then
    rm -f /tmp/.X*-lock /tmp/.X11-unix/X* /tmp/.X11-unix/couchdogs-wm-ready
fi
run umask 000
keep pipewire
keep wireplumber
keep pipewire-pulse
open_perms

set_sink() {
    # Up to 15 s for the sockets and the ALSA sinks to appear.
    for _ in $(seq 75); do
        [ -S "$RUN_DIR/pulse/native" ] && [ -S "$RUN_DIR/pipewire-0" ] && break
        sleep 0.2
    done
    if [ "$backend" = headless ]; then
        # No sound card here: the server captures this sink's monitor.
        pactl load-module module-null-sink sink_name=couchdogs \
            || echo "couchdogs-screen: could not add the null sink couchdogs" >&2
    fi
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
    # What the daemons do once they are up, for the tests to read.
    if [ "$backend" = headless ]; then
        echo "pactl load-module module-null-sink sink_name=couchdogs"
    fi
    echo "default sink: $match"
else
    set_sink &
fi

# WLR_LIBINPUT_NO_DEVICES: no /dev/input here (padd owns the pads), and
# Gamescope aborts with /run/udev mounted but no input devices without it.
# LIBSEAT_BACKEND=noop: no seat manager in a container. R600_DEBUG=nodcc
# (AMD display compression off) is kept from the setup that passed on the TV.
# Gamescope's child (DISPLAY set to its Xwayland) lets the apps' user in:
# Xwayland admits only its own user (root, the shell), and an app refused
# there (uid 1000, runner spec.UID) gets an offscreen SDL window instead of
# failing.
#
# couchdogs-input (ADR 0028) is that child's other half: a device's touch,
# mouse and keys become XTest events in this screen's Xwayland, and only a
# process inside Gamescope's session has that DISPLAY. Its respawn loop keeps
# the session (and so the screen container) up when the daemon dies, which is
# also what `sleep infinity` did; a screen without the daemon still draws, it
# only loses touch, mouse and keys. A daemon that cannot start (a missing libXtst,
# an unbindable socket) would log two lines a second for the life of the screen,
# so a run shorter than 5 s doubles the wait, up to 60 s; a longer run resets it.
#
# couchdogs-overlay (ADR 0033) is the status pill's drawer, started beside it:
# it needs the same DISPLAY, binds the screen's pill socket (the runner sends
# notices to it, so no process starts per toast) and unmaps its window when
# nothing shows, so Gamescope has no idle animation to draw. It has its own
# respawn loop with the same doubling wait: a screen without it still draws, it
# only loses the pill.
#
# A headless device screen has no output to select and no window to size to
# it: Gamescope's headless backend takes the output size from -W/-H (the
# client's resolution) and -e still makes it show the baselayer's window.
#
# couchdogs-wm-ready: Gamescope makes the X socket before its window manager
# redirects windows, and starts its child only after that. A client that maps
# a window in between (the shell's kiosk, which waited only for the socket)
# leaves Xwayland with a surface that has no damage tracking, and its first
# flip aborts Xwayland (docs/upstream-drafts/xwayland-present-flip-null-damage.md).
# So the child marks the screen ready and clients wait for the mark.
#
# -C 3000: Gamescope draws its pointer into the picture and the capture on both
# backends and leaves it there; a touch or a trackpad move brings it up, and
# 3 s still hides it again, so a pad-driven screen is not left with an arrow.
if [ "$backend" = drm ]; then
    gamescope_args=(--backend drm "${output[@]}" -e -W "$width" -H "$height"
                    -w "$width" -h "$height" -r "$fps" -C 3000)
else
    gamescope_args=(--backend headless -W "$width" -H "$height" -r "$fps" -e -C 3000)
fi
# Doubling starts at 1 s: a daemon that dies at once is retried ever less often,
# and a run of 5 s or more starts again at 1 s. Single quotes so the loop's own
# $ signs and quotes reach the child shell as they are.
# shellcheck disable=SC2016 # single quotes on purpose (above)
child='xhost +si:localuser:#1000; touch /tmp/.X11-unix/couchdogs-wm-ready; ( pwait=1; while true; do started=$(date +%s); couchdogs-overlay daemon || true; ran=$(( $(date +%s) - started )); if [ "$ran" -ge 5 ]; then pwait=1; fi; echo "couchdogs-overlay exited after ${ran}s, restarting in ${pwait}s" >&2; sleep "$pwait"; if [ "$ran" -lt 5 ]; then pwait=$(( pwait * 2 )); if [ "$pwait" -gt 60 ]; then pwait=60; fi; fi; done ) & wait=1; while true; do started=$(date +%s); couchdogs-input || true; ran=$(( $(date +%s) - started )); if [ "$ran" -ge 5 ]; then wait=1; fi; echo "couchdogs-input exited after ${ran}s, restarting in ${wait}s" >&2; sleep "$wait"; if [ "$ran" -lt 5 ]; then wait=$(( wait * 2 )); if [ "$wait" -gt 60 ]; then wait=60; fi; fi; done'
run exec env WLR_LIBINPUT_NO_DEVICES=1 LIBSEAT_BACKEND=noop R600_DEBUG=nodcc XDG_RUNTIME_DIR="$RUN_DIR" \
    gamescope "${gamescope_args[@]}" \
    -- sh -c "$child"
