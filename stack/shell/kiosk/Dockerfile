# syntax=docker/dockerfile:1
# Couchdogs shell image (ADR 0010): our Servo kiosk, built and run on the
# pinned Wildlife Firefox app image (Fedora, Mesa, X11 libraries), so the
# kiosk links against the libraries it runs with. Firefox itself is not used.
#
# Build context is stack/shell (it also holds the backend and page the image
# runs); the udev hook comes from the named context `hooks` (stack/images/base):
# `docker build -f kiosk/Dockerfile --build-context hooks=../images/base shell/`.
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
COPY kiosk/Cargo.toml kiosk/Cargo.lock ./
COPY kiosk/src ./src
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
# The backend, page and launcher, and the udev hook that makes /run/udev for
# padd's pad (screen-entry.sh sources it).
COPY --chmod=644 server.py /couchdogs/shell/server.py
COPY --chmod=755 screen-entry.sh /couchdogs/shell/screen-entry.sh
COPY web/ /couchdogs/shell/web/
COPY --from=hooks --chmod=644 40-couchdogs-udev.sh /etc/cont-init.d/40-couchdogs-udev.sh
# The third-party notice (ADR 0045). This image is not built on couchdogs-base,
# so it takes the one tool through the same `hooks` named context as the udev
# hook (stack/images/base). Servo is compiled from crates, declared as itself
# with the MPL-2.0 text (the crate list is a follow-up).
COPY --from=hooks --chmod=755 couchdogs-notice /usr/local/bin/couchdogs-notice
COPY --chmod=644 kiosk/third-party.yaml /usr/share/licenses/couchdogs/third-party.yaml
ADD --checksum=sha256:fab3dd6bdab226f1c08630b1dd917e11fcb4ec5e1e020e2c16f83a0a13863e85 https://www.mozilla.org/media/MPL/2.0/index.815ca599c9df.txt /usr/share/licenses/couchdogs/MPL-2.0.txt
# /opt/gow is the Wildlife image's own folder, declared with GOW's MIT text.
ADD --checksum=sha256:7ca5caa979e9a8f15b46c6b48682dcdd3c68854740f7001d12ee0eda1b3c544a https://raw.githubusercontent.com/games-on-whales/gow/c6f3f3df9b89ddce5d283e9c73f5d4e6c95b3dfe/LICENSE /usr/share/licenses/couchdogs/gow-LICENSE
RUN couchdogs-notice
