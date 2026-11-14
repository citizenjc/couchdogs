# syntax=docker/dockerfile:1
# Couchdogs shell image (ADR 0010): the pinned Firefox app image (Gamescope,
# Xwayland, Wolf's launch scripts) plus our Servo kiosk. Building on the same
# base keeps the Firefox fallback one setting away and links the kiosk against
# the libraries it runs with.
#
# The first build compiles Servo: it needs about 5 GB of disk and up to 7 GB of
# RAM with 3 jobs. Lower CARGO_BUILD_JOBS on a smaller host.
ARG BASE=ghcr.io/games-on-whales/firefox@sha256:cec072be8ebe65ebe24e552dcbc5905c6df4c47dbff08b7c9af42a5cdc785a86

FROM ${BASE} AS build
ARG CARGO_BUILD_JOBS=3
ARG RUST_VERSION=1.99.1
# Servo's Fedora build deps (its python/servo/platform/linux list), plus
# systemd-devel for libudev (gilrs, the gamepad library).
RUN dnf -q -y install libtool gcc-c++ libXi-devel freetype-devel libunwind-devel mesa-libGL-devel \
      mesa-libEGL-devel glib2-devel libX11-devel libXrandr-devel gperf fontconfig-devel expat-devel \
      cmake libXcursor-devel libXmu-devel dbus-devel ncurses-devel harfbuzz-devel clang clang-libs \
      llvm python3-devel libjpeg-turbo-devel libxkbcommon-devel systemd-devel perl git \
    && dnf clean all
ENV RUSTUP_HOME=/opt/rustup CARGO_HOME=/opt/cargo PATH=/opt/cargo/bin:$PATH
RUN curl -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal \
      --default-toolchain ${RUST_VERSION} --no-modify-path
WORKDIR /src
COPY Cargo.toml Cargo.lock ./
COPY src ./src
# Cache mounts keep the crates and Servo's compiled objects between builds,
# so a change to main.rs rebuilds in seconds.
RUN --mount=type=cache,target=/opt/cargo/registry \
    --mount=type=cache,target=/src/target \
    nice -n 15 cargo build --release --locked -j ${CARGO_BUILD_JOBS} \
    && cp target/release/couchdogs-kiosk /usr/local/bin/

FROM ${BASE}
# X11 tools to check the shell's windows on the screen (M5) from inside
# (`docker exec`); the runner sets focus from its own container. Sound goes
# to the screen's PipeWire, so no audio packages here.
RUN dnf -q -y install xprop xwininfo xdotool && dnf clean all
COPY --from=build /usr/local/bin/couchdogs-kiosk /usr/local/bin/couchdogs-kiosk
