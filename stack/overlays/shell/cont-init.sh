#!/bin/bash
# Couchdogs shell backend (ADR 0007). Sourced as root by the image's
# entrypoint, before it drops to the normal user for startup-app.sh: Wolf's
# API socket is root-only. The backend listens on 127.0.0.1 only and is the
# one process in the container that talks to Wolf.
gow_log "[couchdogs] starting the shell backend"
python3 /couchdogs/shell/server.py &
