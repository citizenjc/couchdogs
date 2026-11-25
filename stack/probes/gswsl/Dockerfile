# Couchdogs WSL2 spike: Mesa's dozen (Vulkan on D3D12) + Gamescope 3.16.20
# patched to run without a DRM node or DMA-BUF (shm frames only).
# Ubuntu 26.04: its Mesa 26.0 + ffmpeg 8.0 is the one base where the D3D12
# VA-API H.264 encoder works under WSL2.
FROM ubuntu:26.04 AS build
ENV DEBIAN_FRONTEND=noninteractive
RUN sed -i 's/^Types: deb$/Types: deb deb-src/' /etc/apt/sources.list.d/ubuntu.sources \
 && apt-get update -qq \
 && apt-get build-dep -y -qq mesa gamescope >/dev/null \
 && apt-get install -y -qq git meson ninja-build cmake glslang-tools directx-headers-dev \
      libseat-dev libxcb-composite0-dev libxcb-icccm4-dev libxcb-res0-dev libxcb-ewmh-dev \
      libxcb-errors-dev hwdata libluajit-5.1-dev libdecor-0-dev libeis-dev \
      libpipewire-0.3-dev libcap-dev xwayland dpkg-dev >/dev/null
# Dozen: built from the same Mesa source Ubuntu ships, Vulkan driver only.
WORKDIR /src
RUN apt-get source -qq mesa >/dev/null 2>&1 && mv mesa-*/ mesa \
 && cd mesa && meson setup b --prefix=/opt/dzn --libdir=lib -Dbuildtype=debugoptimized \
      -Dvulkan-drivers=microsoft-experimental -Dgallium-drivers= \
      -Dplatforms=x11,wayland -Dopengl=false -Dgles1=disabled -Dgles2=disabled \
      -Degl=disabled -Dglx=disabled -Dgbm=disabled -Dllvm=disabled \
      -Dvideo-codecs= -Dvulkan-layers= -Dtools= \
 && ninja -C b install
COPY gamescope-wsl.patch /src/
RUN git clone -q --depth 1 --branch 3.16.20 --recurse-submodules --shallow-submodules \
      https://github.com/ValveSoftware/gamescope.git gamescope \
 && cd gamescope && git apply /src/gamescope-wsl.patch \
 && meson setup b --prefix=/opt/gs -Dbuildtype=debugoptimized \
      -Denable_openvr_support=false -Dbenchmark=disabled -Davif_screenshots=disabled \
      -Dsdl2_backend=disabled -Dpipewire=enabled -Ddrm_backend=enabled \
      --force-fallback-for=wlroots,libliftoff,vkroots -Dwlroots:werror=false -Dlibliftoff:werror=false \
 && ninja -C b install

FROM ubuntu:26.04
ENV DEBIAN_FRONTEND=noninteractive
# Ubuntu's own gamescope package brings every runtime library; ours replaces
# its binary through PATH.
RUN apt-get update -qq && apt-get install -y -qq gamescope mesa-utils mesa-vulkan-drivers \
      vulkan-tools pipewire gstreamer1.0-pipewire gstreamer1.0-tools \
      gstreamer1.0-plugins-base xwayland procps wireplumber gdb >/dev/null && rm -rf /var/lib/apt/lists/*
COPY --from=build /opt/dzn /opt/dzn
COPY --from=build /opt/gs /opt/gs
COPY gswsl-test /usr/local/bin/gswsl-test
ENV PATH=/opt/gs/bin:/usr/local/bin:/usr/bin:/bin:/usr/games
