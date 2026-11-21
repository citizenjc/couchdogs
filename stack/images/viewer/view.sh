#!/bin/bash
# Couchdogs viewer (ADR 0018): shows a device screen's picture and sound on the
# TV. The runner starts it on the TV's screen like an app, with the device
# screen's PipeWire socket mounted read-only at WATCH_PIPEWIRE. Nothing is
# encoded: both screens are on this machine, so raw frames are read and drawn.
#
# The picture is letterboxed to the TV's X root size: drawn at the device's
# own size, the spike showed it offset and cropped. Gamescope then shows the
# window full screen. Sound comes from the device screen's sink monitor
# ("couchdogs", stack/images/screen/entry.sh) and plays on the TV's PulseAudio.
#
# gst-launch does not exit when the device screen stops (the host check saw it
# still running 30 s later): the runner brings the TV home when the watched
# screen's container is gone (Screens.reconcile). If gst-launch does exit, the
# container ends and the runner's Home-when-the-front-is-gone covers it too.
set -euo pipefail

if [[ -z "${WATCH_PIPEWIRE:-}" ]]; then
    echo "view: WATCH_PIPEWIRE is not set (the device screen's PipeWire socket)" >&2
    exit 64
fi
# Seconds to wait for the TV's X server (the runner starts us on a running
# screen, so this is only Xwayland letting a new client in).
wait=${VIEW_WAIT:-10}

size=""
for ((try = 0; try < wait * 2; try++)); do
    size=$(xwininfo -root 2> /dev/null \
        | awk '/^ *Width:/ {w = $2} /^ *Height:/ {h = $2} END {if (w && h) print w "x" h}' || true)
    [[ -z "$size" ]] || break
    sleep 0.5
done
if [[ -z "$size" ]]; then
    echo "view: no X root on ${DISPLAY:-?} after ${wait} s" >&2
    exit 69
fi
width=${size%x*}
height=${size#*x}
echo "view: showing $WATCH_PIPEWIRE at ${width}x${height}" >&2

# "On <device>" while the TV shows another screen: the same status pill a device
# that joined the TV sees (ADR 0033, stack/server/src/marker.hpp), drawn by the
# same script (stack/server/brand/make_marker.py) from the same art module
# (stack/images/screen/pill.py) with the handheld glyph and the device's name:
# the pill for $words_seconds s (three, kMarkerWords), then the join ring alone
# in the logo block's place like the server's (the PNGs are drawn from the
# frame's top left), which view.py fades down to the share the server's stream
# rests it at. The watched screen's own notices
# ("The TV joined") never reach this picture (ADR 0036). The server blends its pill into a device's stream; the
# viewer has no server in its path, so it overlays the PNGs here and view.py
# swaps them.
marker=${VIEW_MARKER:-/usr/local/lib/couchdogs/make_marker.py}
run=${VIEW_RUN:-/usr/local/lib/couchdogs/view.py}
font=${VIEW_FONT:-/usr/local/share/couchdogs/Quicksand-Bold.ttf}
words_seconds=3
label=()
keepalive=()
if [[ -n "${WATCH_NAME:-}" ]]; then
    art=$(mktemp -d)
    if python3 "$marker" --words "On $WATCH_NAME" --glyph handheld --height "$height" \
            --font "$font" --out "$art" >&2; then
        label=(! gdkpixbufoverlay name=pill "location=$art/pill.png"
               ! gdkpixbufoverlay name=glyph "location=$art/glyph.png" alpha=0)
        # Gamescope sends a frame only when the screen changes, and an overlay's
        # new alpha shows only on the next frame through it: on a still screen
        # (a home left alone) the words would never fade and the ring never dim.
        # pipewiresrc resends the last frame after this many ms without one, the
        # tick of view.py's steps (FADE_MS / FADE_STEPS), so each step is drawn.
        keepalive=(keepalive-time=40)
    else
        echo "view: no marker art, showing the picture without it" >&2
    fi
fi

export PIPEWIRE_REMOTE=$WATCH_PIPEWIRE
# Two leaky buffers on the picture: a late frame is dropped, never queued
# behind (the TV should show now, not a growing backlog).
#
# do-timestamp=true: Gamescope stamps every frame with the same timestamp, and
# any element that reads timestamps then drops all frames after the first or
# second (the TV froze on the device's first picture twice: once from the
# sink's QoS, once from a textoverlay label). Stamping each frame with the
# time it was read gives them rising timestamps. qos=false stays: sync=false
# draws each frame as it comes, so QoS has nothing to add.
exec "$run" "$words_seconds" \
    pipewiresrc target-object=gamescope always-copy=true do-timestamp=true "${keepalive[@]}" \
    ! queue max-size-buffers=2 leaky=downstream \
    ! videoconvert ! videoscale add-borders=true \
    ! "video/x-raw,width=$width,height=$height,pixel-aspect-ratio=1/1" \
    "${label[@]}" \
    ! ximagesink sync=false qos=false \
    pipewiresrc target-object=couchdogs "stream-properties=props,stream.capture.sink=true" \
    ! queue ! audioconvert ! audioresample ! pulsesink
