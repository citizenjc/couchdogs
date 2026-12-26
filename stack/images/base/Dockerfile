# syntax=docker/dockerfile:1
# Couchdogs base image (couchdogs-base:local): every app image and the screen
# image are built on it (stack/images/README.md).
#
# Fedora 45: the release of the Wildlife Firefox image our shell runs on,
# whose Gamescope passed on the TV. Pinned by digest (the multi-arch index of
# registry.fedoraproject.org/fedora:45, same digest on quay.io/fedora/fedora);
# updating it is a deliberate one-line change.
#
# The entrypoint model and the device-group hook follow Wildlife's base image
# (Games on Whales, MIT, github.com/games-on-whales/gow images/base at
# c6f3f3d), rewritten for Fedora without gosu.
FROM registry.fedoraproject.org/fedora:45@sha256:39f697f9b73c464b15200cc4bdd541440724a4c7b9b4322df337a9d6e6f51f91

# Graphics: Mesa for GL, EGL, Vulkan and VA (VA drivers are in
# mesa-dri-drivers on Fedora 45) through the GLVND and Vulkan loaders. NVIDIA
# userspace is not baked in: the NVIDIA container toolkit injects it at run
# time, and these loaders are what it plugs into.
# Sound: apps play through the screen's PipeWire as a PulseAudio client
# (PULSE_SERVER from the runner); alsa-plugins-pulseaudio makes ALSA's default
# device that server too.
# util-linux gives setpriv (the drop to retro), shadow-utils the group tools
# the device hook uses.
#
# Mesa comes only from Fedora's release repo (26.2.3 on Fedora 45), here and in
# every image built on this one, 32-bit packages included. Mesa 26.3 turned on
# DRM format modifiers for older AMD cards (GFX6 to GFX8, such as Polaris): a
# screen on 26.3.2 misread the pictures of apps on 26.2 (jagged output and
# amdgpu GPU faults), and Steam's nested Gamescope did not start (2026-12-25).
# The check makes a build fail rather than pick up another version quietly.
# To move it, look at Home and every app on an AMD card of that age first.
RUN mkdir -p /etc/dnf/repos.override.d \
    && printf '[updates]\nexcludepkgs=mesa-*\n' > /etc/dnf/repos.override.d/50-couchdogs-mesa.repo \
    && dnf -y install \
        util-linux shadow-utils procps-ng findutils ca-certificates \
        mesa-dri-drivers mesa-vulkan-drivers mesa-libGL mesa-libEGL mesa-libgbm \
        libglvnd-glx libglvnd-egl vulkan-loader libva \
        pipewire-libs pulseaudio-libs alsa-plugins-pulseaudio \
        libX11 libXext libXrandr libXcursor libXi libXinerama libxkbcommon-x11 \
        dejavu-sans-fonts \
    && dnf clean all \
    && [ "$(rpm -qa --qf '%{VERSION}-%{RELEASE}\n' 'mesa-*' | sort -u)" = 26.2.3-1.fc45 ]

# The app user. Fixed ids: the runner and the profile folders on the host use
# 1000, and setpriv needs the passwd entry for --init-groups.
RUN groupadd -g 1000 retro \
    && useradd -m -u 1000 -g 1000 -d /home/retro -s /bin/bash retro

ENV HOME=/home/retro
COPY --chmod=755 entrypoint.sh /usr/local/bin/couchdogs-entry
COPY --chmod=644 20-couchdogs-devices.sh /etc/cont-init.d/20-couchdogs-devices.sh
# Every app: padd hot-plugs virtual pads into it, and libudev in the app only
# sees fake-udev's events once this hook has made /run/udev.
COPY --chmod=644 40-couchdogs-udev.sh /etc/cont-init.d/40-couchdogs-udev.sh
# The third-party notice (ADR 0045). Every image built on this one runs it again
# as its own last step, so its notice lists what that image added.
COPY --chmod=755 couchdogs-notice /usr/local/bin/couchdogs-notice
RUN couchdogs-notice
WORKDIR /home/retro
ENTRYPOINT ["/usr/local/bin/couchdogs-entry"]
CMD ["bash"]
