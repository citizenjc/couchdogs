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
home=${home%/}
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

# mkdir -p, with every directory from $home down to $1 owned by the app user
# (the hook runs as root, so a created .local or .config would be root's).
ensure_dir() {
    local d=$1 dirs=()
    mkdir -p "$d"
    while [[ "$d" == "$home"/* ]]; do
        dirs+=("$d")
        d=${d%/*}
    done
    if ((${#dirs[@]})); then chown -h "$owner" "${dirs[@]}"; fi  # -h: never follow a symlinked dir as root
}

# Merge every $1/*.ini into the directory $2. $3 prefixes the log name.
merge_dir() {
    local src_dir=$1 dest_dir=$2 label=${3:-} src name dest existing n
    ensure_dir "$dest_dir"
    for src in "$src_dir"/*.ini; do
        [[ -f "$src" ]] || continue
        name=${src##*/}
        dest="$dest_dir/$name"
        n=$(grep -cE '^[^#;[].*=' "$src" || true)
        existing=$dest
        [[ -f "$dest" ]] || existing=/dev/null
        if merge_ini "$src" "$existing" | install_if_changed "$dest"; then
            echo "couchdogs: $label$name: set $n keys"
        else
            echo "couchdogs: $label$name: already set ($n keys)"
        fi
    done
}

if [[ -d "$overlay/dolphin-emu" ]]; then
    merge_dir "$overlay/dolphin-emu" "$home/.config/dolphin-emu"
fi

# Per-game settings (GameSettings/<game id>.ini), for games that need to
# differ from the defaults above. Other games' files are left alone.
if [[ -d "$overlay/dolphin-emu/GameSettings" ]]; then
    merge_dir "$overlay/dolphin-emu/GameSettings" "$home/.local/share/dolphin-emu/GameSettings" GameSettings/
fi

# A profile carried over from Wolf's ES-DE can hold custom find rules that
# point at that image's /Applications/*-emu.AppImage. ES-DE then takes those
# instead of its own rules, and every emulator it names is "not found". When
# every rule is such a missing path, set the file aside so ES-DE's own rules
# find our emulators on PATH; with any other rule in it, keep it and say which.
rules="$home/ES-DE/custom_systems/es_find_rules.xml"
if [[ -f "$rules" ]]; then
    mapfile -t entries < <(sed -nE 's#.*<entry>([^<]*)</entry>.*#\1#p' "$rules")
    stale=()
    for e in "${entries[@]}"; do
        [[ "$e" == /Applications/* && ! -e "$e" ]] && stale+=("$e")
    done
    if ((${#stale[@]})) && ((${#stale[@]} == ${#entries[@]})) && [[ ! -e "$rules.before-couchdogs" ]]; then
        mv "$rules" "$rules.before-couchdogs"
        echo "couchdogs: es_find_rules.xml points only at Wolf's /Applications, set aside as es_find_rules.xml.before-couchdogs"
    elif ((${#stale[@]})); then
        echo "couchdogs: es_find_rules.xml names missing emulators: ${stale[*]}" >&2
    fi
fi
