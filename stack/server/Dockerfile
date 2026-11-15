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
# libpipewire-0.3-dev carries the spa headers the capture needs.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential cmake ninja-build git ca-certificates pkg-config \
        libssl-dev libboost-dev libpipewire-0.3-dev catch2 \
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
RUN cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release \
    && cmake --build build

# The C++ test suite. No network: the tests use fixtures, never a socket.
FROM build AS test
RUN --network=none ctest --test-dir build --output-on-failure

FROM ${BASE} AS runtime
# Runtime libraries only: OpenSSL for the crypto code, Mesa's VA drivers for the
# encoder (Task 7), libpipewire for the capture (Task 6), python3 for the Wolf
# import that runs beside the server (Task 2). libavcodec joins this list with
# Task 7.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libssl3t64 libpipewire-0.3-0 mesa-va-drivers python3 ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /src/build/couchdogs-server /usr/local/bin/couchdogs-server
ENTRYPOINT ["/usr/local/bin/couchdogs-server"]
