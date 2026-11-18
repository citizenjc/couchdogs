#!/usr/bin/env bash
# Sets up a Couchdogs install folder: compose.yml, compose.nvidia.yml,
# compose.no-tv.yml, .env.example and the couchdogs script, then runs `./couchdogs setup` there. The images are pulled
# from ghcr.io/citizenjc by `docker compose up`, so nothing is built.
#
#   curl -fsSL https://raw.githubusercontent.com/citizenjc/couchdogs/main/install.sh | DRY=0 bash -s -- <folder>
#
# DRY=1 (default) prints the plan and writes nothing; DRY=0 installs.
# COUCHDOGS_REF picks the branch or tag to download (default main). A release
# tag (v1.2.0) also pins the images: setup gets IMAGE_TAG=1.2.0.
# COUCHDOGS_SOURCE=<dir> copies from a local checkout instead of the network
# (used by the test). COUCHDOGS_SETUP overrides the setup command and
# COUCHDOGS_TTY the terminal setup reads from (default /dev/tty); both are
# test hooks.
#
# Note: while the repository and its packages are private, the raw.githubusercontent.com
# downloads and the ghcr.io image pulls fail; both work once they are public.
set -euo pipefail

DRY=${DRY:-1}
REF=${COUCHDOGS_REF:-main}
BASE_URL=https://raw.githubusercontent.com/citizenjc/couchdogs/$REF
folder=${1:-.}
SETUP=${COUCHDOGS_SETUP:-./couchdogs setup}
TTY=${COUCHDOGS_TTY:-/dev/tty}

# source path in the repo -> file name in the install folder. compose.yml is
# last: it is what marks a folder as installed, so it only appears once the
# other files are in place. compose.nvidia.yml is always fetched: setup adds it
# to COMPOSE_FILE when it finds an NVIDIA card (ADR 0023), and
# compose.no-tv.yml when it finds no TV (ADR 0032).
files=(couchdogs:couchdogs stack/.env.example:.env.example
    stack/compose.nvidia.yml:compose.nvidia.yml stack/compose.no-tv.yml:compose.no-tv.yml
    stack/compose.yml:compose.yml)

# Never replace an existing install: compose.yml may be edited and .env holds
# the owner's settings.
if [[ -e "$folder/compose.yml" ]]; then
    echo "install.sh: $folder/compose.yml already exists; this folder is already an install (update by hand)" >&2
    exit 1
fi

say() { printf '%s\n' "$*"; }

if [[ "$DRY" != 0 ]]; then
    say "DRY run (DRY=0 installs). Plan for folder: $folder"
    for f in "${files[@]}"; do
        say "  fetch ${COUCHDOGS_SOURCE:-$BASE_URL}/${f%%:*} -> $folder/${f##*:}"
    done
    say "  chmod +x $folder/couchdogs"
    say "  then run in $folder: $SETUP"
    exit 0
fi

mkdir -p "$folder"
# Staging inside the target folder, so the final move is a rename and a failed
# download leaves nothing behind but this folder.
stage=$(mktemp -d "$folder/.install-XXXXXX")
trap 'rm -rf "$stage"' EXIT
for f in "${files[@]}"; do
    src=${f%%:*}
    if [[ -n "${COUCHDOGS_SOURCE:-}" ]]; then
        cp "$COUCHDOGS_SOURCE/$src" "$stage/${f##*:}"
    else
        curl -fsSL --max-time 60 -o "$stage/${f##*:}" "$BASE_URL/$src"
    fi
done
chmod +x "$stage/couchdogs"
for f in "${files[@]}"; do mv "$stage/${f##*:}" "$folder/${f##*:}"; done
# exec below replaces the shell and would skip the trap, so clean up now.
rm -rf "$stage"
trap - EXIT

# A release tag installs that release's images, not latest.
if [[ "$REF" =~ ^v[0-9] ]]; then export IMAGE_TAG=${REF#v}; fi

cd "$folder"
# Under `curl | bash` stdin is the script itself, so setup's questions need
# the terminal.
if [[ -t 0 ]]; then
    # shellcheck disable=SC2086 # the setup command is meant to be word-split
    exec $SETUP
elif { : <"$TTY"; } 2>/dev/null; then
    # shellcheck disable=SC2086
    exec $SETUP <"$TTY"
fi
say "Files are in place in $folder, but there is no terminal to ask setup's questions."
# The release pin above lives only in this shell, so the hint carries it.
say "Run ${IMAGE_TAG:+IMAGE_TAG=$IMAGE_TAG }./couchdogs setup in $folder."
