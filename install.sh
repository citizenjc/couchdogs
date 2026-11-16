#!/usr/bin/env bash
# Sets up a Couchdogs install folder: compose.yml, .env.example and the
# couchdogs script, then runs `./couchdogs setup` there. The images are pulled
# from ghcr.io/citizenjc by `docker compose up`, so nothing is built.
#
#   curl -fsSL https://raw.githubusercontent.com/citizenjc/couchdogs/main/install.sh | DRY=0 bash -s -- <folder>
#
# DRY=1 (default) prints the plan and writes nothing; DRY=0 installs.
# COUCHDOGS_REF picks the branch or tag to download (default main).
# COUCHDOGS_SOURCE=<dir> copies from a local checkout instead of the network
# (used by the test). COUCHDOGS_SETUP overrides the setup command (a test
# hook; default `./couchdogs setup`).
#
# Note: while the repository and its packages are private, the raw.githubusercontent.com
# downloads and the ghcr.io image pulls fail; both work once they are public.
set -euo pipefail

DRY=${DRY:-1}
REF=${COUCHDOGS_REF:-main}
BASE_URL=https://raw.githubusercontent.com/citizenjc/couchdogs/$REF
folder=${1:-.}
SETUP=${COUCHDOGS_SETUP:-./couchdogs setup}

# source path in the repo -> file name in the install folder
files=(stack/compose.yml:compose.yml stack/.env.example:.env.example couchdogs:couchdogs)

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
for f in "${files[@]}"; do
    src=${f%%:*}
    dst=$folder/${f##*:}
    if [[ -n "${COUCHDOGS_SOURCE:-}" ]]; then
        cp "$COUCHDOGS_SOURCE/$src" "$dst"
    else
        # Download to a temp name first so a failed fetch leaves no half file.
        curl -fsSL --max-time 60 -o "$dst.part" "$BASE_URL/$src"
        mv "$dst.part" "$dst"
    fi
done
chmod +x "$folder/couchdogs"

cd "$folder"
# shellcheck disable=SC2086 # the setup command is meant to be word-split
exec $SETUP
