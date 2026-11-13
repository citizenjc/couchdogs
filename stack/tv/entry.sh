#!/bin/bash
# Couchdogs TV client entry: end any old Wolf session, then start a fresh
# stream to the TV.
#
# Never resume an old session: resuming triggered Wolf's memory runaway.
# Stopping this container only disconnects; the session stays in Wolf until
# the next start quits it (M2's supervisor will own sessions).
set -euo pipefail

MOONLIGHT=${MOONLIGHT:-moonlight}
WOLF_HOST=${WOLF_HOST:-127.0.0.1}
TV_APP=${TV_APP:-Wolf UI}
TV_RESOLUTION=${TV_RESOLUTION:-1920x1080}
TV_FPS=${TV_FPS:-60}
SOUND_CARD=${SOUND_CARD:-0}
SLEEP=${SLEEP:-5}
WOLF_WAIT=${WOLF_WAIT:-60}
SYS_INPUT=${SYS_INPUT:-/sys/class/input}
DEV_INPUT=${DEV_INPUT:-/dev/input}

# Moonlight sees ONLY Bluetooth input devices (bus 0005). Wolf's virtual pads
# (bus 0003, same host) never get a node here, so Moonlight cannot loop them
# back into Wolf. Nodes are made by hand because hotplugged pads do not appear
# in a container's /dev on their own.
sync_nodes() {
    local d f n ma mi
    for d in "$SYS_INPUT"/event*; do
        [[ -e "$d" ]] || continue
        n=${d##*/}
        [[ "$(cat "$d/device/id/bustype" 2>/dev/null)" == 0005 ]] || continue
        [[ -e "$DEV_INPUT/$n" ]] && continue
        IFS=: read -r ma mi < "$d/dev" || continue
        mknod -m 660 "$DEV_INPUT/$n" c "$ma" "$mi" && echo "input: + $n $(cat "$d/device/name")" || true
    done
    for f in "$DEV_INPUT"/event*; do
        [[ -e "$f" ]] || continue
        n=${f##*/}
        [[ "$(cat "$SYS_INPUT/$n/device/id/bustype" 2>/dev/null)" == 0005 ]] && continue
        rm -f -- "$f" && echo "input: - $n"
    done
}

# HDMI audio: ALSA starts with every IEC958 (HDMI) switch muted and nothing
# restores it.
for i in 0 1 2 3 4 5; do
    amixer -q -c "$SOUND_CARD" sset "IEC958,$i" on 2>/dev/null || true
done

mkdir -p "$DEV_INPUT"
sync_nodes
# $$ stays this script's PID after exec, so the loop ends with Moonlight.
( while kill -0 $$ 2>/dev/null; do sleep 1; sync_nodes; done ) &

# Compose starts us right after Wolf's container, before Wolf listens.
for ((i = 0; i < WOLF_WAIT; i++)); do
    (exec 3<>"/dev/tcp/$WOLF_HOST/47989") 2>/dev/null && break
    sleep 1
done

if timeout 40 "$MOONLIGHT" quit "$WOLF_HOST"; then
    echo "quit: old session ended"
else
    echo "quit: no session"
fi
sleep "$SLEEP"  # let Wolf tear the old session down before the new one

exec "$MOONLIGHT" stream "$WOLF_HOST" "$TV_APP" \
    --resolution "$TV_RESOLUTION" --fps "$TV_FPS" --performance-overlay
