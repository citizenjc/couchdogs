# Couchdogs TV client: Moonlight PC "embedded" build (no desktop needed), drawing
# full screen on the KMS output wired to the TV. Started by stack/compose.yml.
# TV_MODE=direct (ADR 0008) skips Moonlight: GStreamer draws Wolf's raw
# frames and the pad bridge feeds Wolf's input API.
FROM debian:trixie
ARG MOONLIGHT_TAG=v6.2.0
ARG JOBS=4
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates git build-essential pkg-config \
      qt6-base-dev qt6-base-dev-tools qt6-declarative-dev libqt6svg6-dev qt6-wayland qt6-qpa-plugins \
      qml6-module-qtquick-controls qml6-module-qtquick-templates qml6-module-qtquick-layouts \
      qml6-module-qtqml-workerscript qml6-module-qtquick-window qml6-module-qtquick \
      libegl1-mesa-dev libgl1-mesa-dev libopus-dev libsdl2-dev libsdl2-ttf-dev libssl-dev \
      libavcodec-dev libavformat-dev libswscale-dev libva-dev libvdpau-dev libxkbcommon-dev \
      wayland-protocols libdrm-dev mesa-va-drivers libgl1-mesa-dri vainfo alsa-utils python3 \
      gstreamer1.0-tools gstreamer1.0-plugins-base gstreamer1.0-plugins-bad gstreamer1.0-alsa \
 && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --branch "$MOONLIGHT_TAG" --recurse-submodules --shallow-submodules \
      https://github.com/moonlight-stream/moonlight-qt.git /src \
 && cd /src && qmake6 "CONFIG+=embedded" moonlight-qt.pro \
 && make -j"$JOBS" release && make install \
 && command -v moonlight
ENV HOME=/data QT_QPA_PLATFORM=eglfs QT_QPA_EGLFS_INTEGRATION=eglfs_kms \
    QT_QPA_EGLFS_KMS_CONFIG=/data/kms.json SDL_VIDEODRIVER=kmsdrm
COPY entry.sh /entry.sh
COPY --chmod=755 supervisor.py padbridge.py /
COPY direct.py wolfapi.py /
ENTRYPOINT ["/bin/bash", "/entry.sh"]
