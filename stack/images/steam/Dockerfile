# syntax=docker/dockerfile:1
# Couchdogs Steam image (couchdogs-steam:local): Steam in Big Picture mode.
# Proprietary: this image is built on the host and never published; it holds
# only Valve's launcher, and Steam downloads its client into the profile
# folder on first start (~/.local/share/Steam).
#
# Method after Wildlife's Steam image (Games on Whales, MIT,
# github.com/games-on-whales/gow apps/steam/build-fedora at c6f3f3d): unpack
# Valve's bootstrap ourselves and run its steam.sh, not a distribution
# wrapper. Unlike Wildlife, bwrap stays unprivileged (as for Plex): the recipe
# gives the container what pressure-vessel's bwrap needs.
FROM couchdogs-base:local

# What Steam needs from the system, 64- and 32-bit: the Requires of RPM
# Fusion's steam-1.0.0.87-4.fc45 package, minus the desktop parts a pad-only
# screen has no use for (zenity, polkit, xdg-desktop-portal,
# firewalld, steam-devices' udev rules: padd makes the pads). dbus-daemon for
# dbus-run-session, pciutils because Steam reads the GPU with lspci, xprop
# for keep-big-picture.
RUN dnf -y install \
        bash tar xz bzip2-libs fontconfig glibc.i686 libatomic libcap libnsl \
        NetworkManager-libnm NetworkManager-libnm.i686 SDL3 SDL3.i686 \
        bzip2-libs.i686 fontconfig.i686 libICE libICE.i686 libXext.i686 \
        libXinerama.i686 libXtst libXtst.i686 libatomic.i686 libdrm.i686 \
        libglvnd-glx.i686 libnsl.i686 libva.i686 libvdpau libvdpau.i686 \
        mesa-dri-drivers.i686 mesa-libEGL.i686 mesa-libGL.i686 \
        mesa-vulkan-drivers.i686 nss nss.i686 openal-soft openal-soft.i686 \
        pipewire-libs.i686 pulseaudio-libs.i686 vulkan-loader.i686 \
        dbus-daemon pciutils xprop \
    && dnf clean all

# Valve's launcher 1.0.0.87 (repo.steampowered.com keeps versioned names);
# only its bootstrap is kept. Hash computed from the download.
RUN <<'EOF2'
#!/bin/bash
set -euo pipefail
work=$(mktemp -d)
cd "$work"
curl -fsSL --retry 5 -o steam.tar.gz https://repo.steampowered.com/steam/archive/stable/steam_1.0.0.87.tar.gz
echo "649375d2f9377f8009aaf3e2ff09978041eb9114897d9c5a3886f1d82e27ba1f  steam.tar.gz" | sha256sum -c -
tar xzf steam.tar.gz
install -Dm644 steam-launcher/bootstraplinux_ubuntu12_32.tar.xz /opt/steam/bootstraplinux_ubuntu12_32.tar.xz
install -Dm644 steam-launcher/COPYING /opt/steam/COPYING
cd /
rm -rf "$work"
EOF2

# Steam runs inside its own nested Gamescope, as on a Steam Deck: in Big
# Picture mode it tags its windows with appid 769 and drives Gamescope's
# focus atoms itself, which would fight the runner on the screen's Gamescope.
# The screen then sees one window from this container. Same pinned version as
# the screen image. Its file capability (cap_sys_nice, for realtime priority)
# is dropped: exec of a file-capability binary fails without that cap, and
# the container gets none; Gamescope then only warns.
RUN dnf -y install gamescope-3.16.29-1.fc45 \
    && dnf clean all \
    && setcap -r /usr/bin/gamescope

COPY --chmod=755 start.sh /usr/local/bin/couchdogs-start
COPY --chmod=755 keep-big-picture /usr/local/bin/keep-big-picture
COPY --chmod=755 steam-session /usr/local/bin/couchdogs-steam-session
CMD ["/usr/local/bin/couchdogs-start"]
