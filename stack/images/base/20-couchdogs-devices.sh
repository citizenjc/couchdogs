#!/bin/bash
# Couchdogs: let the app user open the devices the container was given.
#
# Device nodes keep the host's owner and mode (render node 660 root:render,
# sound root:audio), and the host's group ids mean nothing in the image. So,
# as Wildlife's ensure-groups does (Games on Whales, MIT, gow c6f3f3d), add
# retro to a group with each device's gid, naming the gid when the image
# has no group for it. The entrypoint's `setpriv --init-groups` then gives
# the app those groups. Root-owned (gid 0) devices are skipped: retro never
# joins the root group. Pads padd plugs in later are mode 777 already.
#
# Sourced by couchdogs-entry as root, so no `set -e` or `exit` here, and a
# subshell keeps our variables out of the entrypoint's shell (`exit 1` leaves
# only the subshell; set -e does not apply left of `||`). A failure means
# the app may start without the GPU or sound, so it is logged, not fatal.
(
    groups=()
    # Word splitting is the point: a list of globs (tests override it).
    # shellcheck disable=SC2086
    for dev in ${COUCHDOGS_DEVICES:-/dev/dri/* /dev/snd/* /dev/nvidia* /dev/input/*}; do
        [[ -e "$dev" ]] || continue
        gid=$(stat -c %g "$dev")
        [[ "$gid" != 0 ]] || continue
        name=$(getent group "$gid" | cut -d: -f1) || true
        if [[ -z "$name" ]]; then
            name=couchdogs-gid-$gid
            [[ " ${groups[*]} " == *" $name "* ]] || groupadd -g "$gid" "$name" || exit 1
        fi
        [[ " ${groups[*]} " == *" $name "* ]] || groups+=("$name")
    done
    if ((${#groups[@]})); then
        usermod -aG "$(IFS=,; echo "${groups[*]}")" retro || exit 1
    fi
) || echo "couchdogs: could not add retro to the device groups, the app may lack GPU or sound" >&2
