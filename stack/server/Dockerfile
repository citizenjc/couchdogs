# syntax=docker/dockerfile:1
# Couchdogs' Moonlight server image (M6a, ADR 0012 and 0015): our own streaming
# server, built from Wolf's MIT protocol library (third_party/wolf/ORIGIN) with
# GStreamer removed and libavcodec encoding instead.
#
# Stages: `build` (toolchain and Wolf's pinned dependencies), `test` (ctest,
# offline), `runtime` (the binary and the runtime libraries it needs, nothing
# else). Debian trixie, the same release the host runs: libavcodec 7.1,
# libpipewire 0.3, OpenSSL 3, Boost 1.83.
#
# Pinned by digest (the multi-arch index of library/debian:trixie-slim);
# updating it is a deliberate one-line change.
ARG BASE=debian:trixie-slim@sha256:a72b4433de1cf7d6bae0c4cee74d0547f58601a643b3375f070c51600d63b6b2

FROM ${BASE} AS build
# build-essential brings gcc 14, make and binutils; catch2 is Debian's 3.x, so
# CMake finds it instead of fetching the upstream tag (both are supported);
# libpipewire-0.3-dev carries the spa headers the capture needs, and pipewire-bin
# is where trixie ships /usr/share/pipewire/client.conf, the one file the runtime
# stage copies out of here (the library package does not carry it). The three
# libav*-dev packages are libavcodec (the VAAPI and Opus encoders), libavfilter
# (hwupload,scale_vaapi) and libavutil (frames, the VAAPI device); Task 7 links
# them through pkg-config.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential cmake ninja-build git ca-certificates pkg-config \
        libssl-dev libboost-dev libpipewire-0.3-dev pipewire-bin catch2 \
        libavcodec-dev libavfilter-dev libavutil-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
# Wolf's pinned dependencies (immer, nanors, range-v3, cpp-peglib) are fetched at
# configure time; the cache keeps them between builds.
COPY CMakeLists.txt ./
COPY cmake ./cmake
COPY compat ./compat
COPY third_party ./third_party
COPY src ./src
COPY tests ./tests
# The app icon is baked into the binary at configure time (CMakeLists.txt), so
# the runtime image needs no asset file.
COPY brand ./brand
# Each compile takes about 1 GB, and Ninja runs one per CPU, so a host whose
# memory is shared with other services can see the OOM killer stop cc1plus.
# `--build-arg JOBS=3` caps them; empty keeps Ninja's own count.
ARG JOBS=
RUN cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release \
    && cmake --build build ${JOBS:+-j "$JOBS"}

# The C++ test suite. No network: the tests use fixtures, never a socket.
FROM build AS test
RUN --network=none ctest --test-dir build --output-on-failure

FROM ${BASE} AS runtime
# Runtime libraries only: OpenSSL for the crypto code, Mesa's VA drivers for the
# encoder (Task 7), python3 for the Wolf import that runs beside the server
# (Task 2), and what a PipeWire *client* needs (Task 6), which is more than the
# library:
#   - libpipewire-0.3-modules carries the modules client.conf loads
#     (protocol-native, client-node, client-device, adapter, metadata,
#     session-manager). A missing one makes pw_context_new fail, so every capture
#     would throw on the first launch.
#   - libspa-0.2-modules brings the spa plugins the same startup needs: support
#     (the loop), audioconvert and videoconvert (the streams' format pods).
#     Without it pw_stream_connect fails with EINVAL.
# libavcodec61, libavfilter10 and libavutil59 are the encoder and its filter graph
# (Task 7); Debian's build enables the VAAPI encoders and the libopus encoder, so
# those come with libavcodec61 and its own dependency on libopus0.
# This image runs no PipeWire daemon and no session manager: the screen container
# has those.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libssl3t64 libpipewire-0.3-0t64 libpipewire-0.3-modules libspa-0.2-modules \
        mesa-va-drivers python3 ca-certificates \
        libavcodec61 libavfilter10 libavutil59 \
    && rm -rf /var/lib/apt/lists/*
# The client configuration: pw_context_new loads client.conf and returns ENOENT
# without it. It lives in pipewire-bin, which would also bring tools this image
# never runs, so the build stage installs that package and this copies the single
# file to the path the library looks in.
COPY --from=build /usr/share/pipewire/client.conf /usr/share/pipewire/client.conf
COPY --from=build /src/build/couchdogs-server /usr/local/bin/couchdogs-server
# The Wolf import (Task 2) and the entry that runs it before the server: the
# import reads /wolf-cfg, a read-only mount of Wolf's folder, and skips when a
# cert.pem already exists. Its own path is fixed here, not on Python's default,
# because the runtime image installs no other Python package.
COPY import_wolf.py /usr/local/lib/couchdogs/import_wolf.py
# `./couchdogs pair` runs this here, where the pair socket is.
COPY pair_cli.py /usr/local/lib/couchdogs/pair_cli.py
# `./couchdogs import-wolf` runs this here (it imports import_wolf.py beside it).
COPY wolf_profiles.py /usr/local/lib/couchdogs/wolf_profiles.py
COPY entry.sh /usr/local/bin/couchdogs-server-entry
# The third-party notice (ADR 0045). This image is Debian, not built on
# couchdogs-base, so it takes the one tool through the `hooks` named context
# (stack/images/base). Wolf's licence is the vendored one; mdns.h carries its
# own Unlicense text.
COPY --from=hooks --chmod=755 couchdogs-notice /usr/local/bin/couchdogs-notice
COPY --chmod=644 third-party.yaml /usr/share/licenses/couchdogs/third-party.yaml
COPY --chmod=644 third_party/wolf/LICENSE /usr/share/licenses/couchdogs/wolf-LICENSE
ADD --checksum=sha256:e4ea21d627178f6b5501a608aceccd0cd6ac4e9f20922d42c0de140468479405 https://raw.githubusercontent.com/mjansson/mdns/a569c4759bd47e0f2a7bfc4d4c19620445782806/mdns.h /usr/share/licenses/couchdogs/mdns.h
RUN couchdogs-notice
ENTRYPOINT ["/usr/local/bin/couchdogs-server-entry"]
