#!/usr/bin/env bash
# Couchdogs' server container entry: bring Wolf's identity and pairings across
# once, then run the server (M6a, ADR 0012).
#
# The import is best effort. A new user never ran Wolf, so there is no config to
# import; a Wolf config the import cannot read (half a cert and key, a TOML it
# does not understand) must not keep the server down either, because the server
# makes its own identity and devices pair by PIN. The import writes cert.pem
# last and skips when one exists, so a failed or killed run is retried on the
# next start and a server identity devices have paired with is never replaced.
#
# With arguments the binary is run as given (no import), which keeps
# `selftest-encode` reachable without `--entrypoint`:
#     docker run --rm ... couchdogs-server:local selftest-encode hevc 1920x1080 60 10
set -euo pipefail

# On PATH (the image installs it in /usr/local/bin), so a test can put a stub
# in front of it.
# Overridable so the tests can point at fixtures; the image uses these values.
wolf_cfg=${WOLF_CFG_DIR:-/wolf-cfg}
import_py=${IMPORT_PY:-/usr/local/lib/couchdogs/import_wolf.py}

if [[ $# -gt 0 ]]; then
    exec couchdogs-server "$@"
fi

# The state folder is a bind from DATA_DIR/server, made by ./couchdogs setup.
# Docker would create a missing bind source as root-owned, so a missing folder
# means setup was skipped: say so rather than pair into the wrong place.
state_dir=${STATE_DIR:-/var/lib/couchdogs-server}
if [[ ! -d "$state_dir" ]]; then
    echo "couchdogs-server: $state_dir is missing; run ./couchdogs setup" >&2
    exit 1
fi
chmod 0700 "$state_dir"

if [[ -f "$wolf_cfg/config.toml" ]]; then
    if ! WOLF_CFG_DIR="$wolf_cfg" STATE_DIR="$state_dir" \
        python3 "$import_py"; then
        echo "couchdogs-server: Wolf import failed, starting anyway (devices pair by PIN)" >&2
    fi
fi

exec couchdogs-server serve
