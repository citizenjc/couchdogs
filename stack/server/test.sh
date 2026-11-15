#!/usr/bin/env bash
# Builds stack/server's Dockerfile `test` stage with the capped buildx builder
# and runs the C++ test suite inside it (ctest, offline). This is the authority
# for the server's tests; it runs on the host, never in the workspace.
#
# For a fast local loop there is a scripted pixi toolchain outside the repo (its
# path is in AGENTS.local.md).
set -euo pipefail
cd "$(dirname "$0")"
exec docker buildx build --builder couchdogs-builder --progress plain --target test .
