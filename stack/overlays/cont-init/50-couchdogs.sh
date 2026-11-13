#!/bin/bash
# Couchdogs overlay hook for Games on Whales app images.
#
# The image's /entrypoint.sh sources every /etc/cont-init.d/*.sh as root
# before the app starts, so the app cannot rewrite its config under us (Dolphin
# writes its config on exit). For each overlay file we set only the keys it
# lists; the user's other settings stay.
#
# Sourced, not executed: an `exit` or `set -e` here would hit the upstream
# entrypoint. So the sourced part only runs this file again as its own bash
# process, and a failure never stops the app from starting.
if [[ "${1:-}" != --run ]]; then
    bash "${BASH_SOURCE[0]}" --run || echo "couchdogs: overlay hook failed (exit $?), starting without it" >&2
    # shellcheck disable=SC2317  # exit is reached only when run instead of sourced
    return 0 2>/dev/null || exit 0
fi

set -euo pipefail

overlay=${COUCHDOGS_OVERLAY:-/couchdogs/overlay}
home=${COUCHDOGS_HOME:-/home/${UNAME:-retro}}
owner="${PUID:-1000}:${PGID:-1000}"

if [[ ! -d "$overlay" ]]; then
    echo "couchdogs: no overlay at $overlay, nothing to do"
    exit 0
fi

# Print $2 (an ini file, may be missing) with every key from $1 set.
# Keys keep their place; missing keys go at the end of their section,
# missing sections at the end of the file. Lines starting with # or ; in
# the overlay are comments.
merge_ini() {
    awk '
        function trim(s) { gsub(/^[ \t]+|[ \t]+$/, "", s); return s }
        function flush(sec,   i, k) {
            for (i = 1; i <= nkeys[sec]; i++) {
                k = keys[sec, i]
                if (!done[sec, k]) { print k " = " val[sec, k]; done[sec, k] = 1 }
            }
        }
        FNR == NR {
            if ($0 ~ /^[ \t]*[#;]/ || $0 ~ /^[ \t]*$/) next
            if ($0 ~ /^\[.*\]/) { sec = trim($0); if (!(sec in seen)) { seen[sec] = 1; order[++nsec] = sec }; next }
            eq = index($0, "="); if (!eq) next
            k = trim(substr($0, 1, eq - 1))
            keys[sec, ++nkeys[sec]] = k
            val[sec, k] = trim(substr($0, eq + 1))
            next
        }
        /^\[.*\]/ { flush(cur); cur = trim($0); visited[cur] = 1; print; next }
        {
            eq = index($0, "=")
            if (eq && $0 !~ /^[ \t]*[#;]/) {
                k = trim(substr($0, 1, eq - 1))
                if ((cur, k) in val) { print k " = " val[cur, k]; done[cur, k] = 1; next }
            }
            print
        }
        END {
            flush(cur)
            for (i = 1; i <= nsec; i++) if (!(order[i] in visited)) { print order[i]; flush(order[i]) }
        }
    ' "$1" "${2:-/dev/null}"
}

# Write stdin to $1 only if it changed; new files get the app user as owner.
install_if_changed() {
    local dest=$1 tmp
    tmp=$(mktemp)
    cat > "$tmp"
    if [[ -f "$dest" ]] && cmp -s "$tmp" "$dest"; then
        rm -f "$tmp"
        return 1
    fi
    # Write in place so an existing file keeps its owner and mode.
    local is_new=0
    [[ -f "$dest" ]] || is_new=1
    cat "$tmp" > "$dest"
    if ((is_new)); then chown "$owner" "$dest"; fi
    rm -f "$tmp"
}

ensure_dir() {
    mkdir -p "$1"
    chown "$owner" "$home/.config" "$1"
}

if [[ -d "$overlay/dolphin-emu" ]]; then
    dest_dir="$home/.config/dolphin-emu"
    ensure_dir "$dest_dir"
    for src in "$overlay"/dolphin-emu/*.ini; do
        name=${src##*/}
        dest="$dest_dir/$name"
        n=$(grep -cE '^[^#;[].*=' "$src" || true)
        existing=$dest
        [[ -f "$dest" ]] || existing=/dev/null
        if merge_ini "$src" "$existing" | install_if_changed "$dest"; then
            echo "couchdogs: $name: set $n keys"
        else
            echo "couchdogs: $name: already set ($n keys)"
        fi
    done
fi

# Until M1 (Gamescope): sway rules that keep emulators fullscreen. The image's
# generated sway config includes ~/.config/sway/custom-cfg.
if [[ -f "$overlay/sway/custom-cfg" ]]; then
    ensure_dir "$home/.config/sway"
    if install_if_changed "$home/.config/sway/custom-cfg" < "$overlay/sway/custom-cfg"; then
        echo "couchdogs: sway/custom-cfg: written"
    fi
fi
