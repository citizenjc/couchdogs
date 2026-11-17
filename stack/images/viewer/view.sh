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

# "On <device>" in the top left corner while the TV shows another screen,
# as a device that joined the TV sees "On the TV": without it the room
# could not tell the TV from the handheld's screen. Drawn into the picture,
# not as a Gamescope overlay, which has one slot that toasts and the touch
# cursor need. The name is the owner's (Settings): gst-launch parses its
# arguments as one string and textoverlay reads Pango markup, so quotes,
# backslashes and markup characters are dropped, not escaped.
label=()
name=$(printf '%s' "${WATCH_NAME:-}" | tr -d '\\"<>&')
if [[ -n "$name" ]]; then
    # About 2.4% of the picture's height: 25 px text at 1080p.
    size=$(( height * 24 / 1000 ))
    label=(! textoverlay "text=On $name" valignment=top halignment=left
           xpad=$(( height / 60 )) ypad=$(( height / 60 )) shaded-background=true
           "font-desc=DejaVu Sans Bold ${size}px")
fi

export PIPEWIRE_REMOTE=$WATCH_PIPEWIRE
# Two leaky buffers on the picture: a late frame is dropped, never queued
# behind (the TV should show now, not a growing backlog).
#
# qos=false: Gamescope stamps every frame with the same timestamp. A video sink
# sends QoS upstream after a frame ("late up to time T"), and videoconvert and
# videoscale then drop every later frame, since all carry that same T: the TV
# froze on the second frame while the device moved on. sync=false already
# draws each frame as it comes, so QoS has nothing to add.
exec gst-launch-1.0 -q \
    pipewiresrc target-object=gamescope always-copy=true \
    ! queue max-size-buffers=2 leaky=downstream \
    ! videoconvert ! videoscale add-borders=true \
    ! "video/x-raw,width=$width,height=$height,pixel-aspect-ratio=1/1" \
    "${label[@]}" \
    ! ximagesink sync=false qos=false \
    pipewiresrc target-object=couchdogs "stream-properties=props,stream.capture.sink=true" \
    ! queue ! audioconvert ! audioresample ! pulsesink
