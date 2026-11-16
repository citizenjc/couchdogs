# syntax=docker/dockerfile:1
# Couchdogs ES-DE image (couchdogs-es-de:local): EmulationStation Desktop
# Edition and the emulators the owner's profile uses (Dolphin, PCSX2, Cemu,
# RetroArch; RetroArch's cores live in the profile, ~/.config/retroarch).
#
# Install methods follow Wildlife's ES-DE and base-emu images (Games on
# Whales, MIT, github.com/games-on-whales/gow apps/es-de and images/base-emu
# at c6f3f3d), with every version pinned and every download checked. The
# AppImages are extracted at build time: an AppImage run under Gamescope
# failed with "cannot execute binary file", and extracted needs no FUSE.
FROM couchdogs-base:local

# RetroArch from Fedora, as Wildlife does (release-repo build, so the pin
# keeps working after updates). The rest are libraries the emulator AppImages
# expect from the system, Wildlife's base-emu list without RPM Fusion.
RUN dnf -y install \
        retroarch-1.22.0-24.fc45 \
        dbus-libs mesa-libGLU gtk3 SDL2 libaio libusb1 \
    && dnf clean all

# Each AppImage lands in /opt/<name>, with a wrapper on PATH under the name
# ES-DE's find rules look for (es_find_rules.xml, systempath), so ES-DE finds
# the emulators without custom rules. Dolphin is Fedora's too, but 2503a: the
# owner's saves and states come from a newer one, so the AppImage Wildlife
# uses. Hashes: computed from the downloads (GitLab publishes none for ES-DE)
# and, for the GitHub ones, equal to the digests GitHub lists.
RUN <<'EOF'
#!/bin/bash
set -euo pipefail
work=$(mktemp -d)
cd "$work"

# install_appimage FILE NAME COMMAND: extract FILE to /opt/NAME, put COMMAND on PATH.
install_appimage() {
    local file=$1 name=$2 command=$3 dirs
    chmod +x "$file"
    mkdir "x-$name"
    (cd "x-$name" && "../$file" --appimage-extract >/dev/null)
    # squashfs-root, or AppDir with a squashfs-root symlink (newer runtimes).
    mapfile -t dirs < <(find "x-$name" -mindepth 1 -maxdepth 1 -type d)
    [[ ${#dirs[@]} == 1 && -x "${dirs[0]}/AppRun" ]]
    mv "${dirs[0]}" "/opt/$name"
    chmod -R a+rX "/opt/$name"
    printf '#!/bin/sh\nexec /opt/%s/AppRun "$@"\n' "$name" > "/usr/local/bin/$command"
    chmod 755 "/usr/local/bin/$command"
    rm -rf "x-$name" "$file"
}

# ES-DE 3.5.0, ES-DE_x64.AppImage (not the SteamDeck build), as Wildlife picks it.
curl -fsSL --retry 5 -o es-de.AppImage https://gitlab.com/es-de/emulationstation-de/-/package_files/357718352/download
echo "abc2999a12385f85775bd3f986fa891c76b69df3791f7c12e4c783cf3c3630f5  es-de.AppImage" | sha256sum -c -
install_appimage es-de.AppImage es-de es-de

# Dolphin 2609a, pkgforge-dev's AppImage build (Wildlife's source).
curl -fsSL --retry 5 -o dolphin.AppImage "https://github.com/pkgforge-dev/Dolphin-emu-AppImage/releases/download/2609a%402026-11-01_1793557796/Dolphin_Emulator-2609a-anylinux-x86_64.AppImage"
echo "b1bb772cb5aeb26f44e005377201ea2f21ac4323c04d570a184763abb950b4e9  dolphin.AppImage" | sha256sum -c -
install_appimage dolphin.AppImage dolphin-emu dolphin-emu

# PCSX2 2.8.2, the latest stable release (Wildlife takes /latest).
curl -fsSL --retry 5 -o pcsx2.AppImage https://github.com/PCSX2/pcsx2/releases/download/v2.8.2/pcsx2-v2.8.2-linux-appimage-x64-Qt.AppImage
echo "0c46bb6a88aa2782b10853a7b07cf3387ba99cbef2b966372cd2315b8571abea  pcsx2.AppImage" | sha256sum -c -
install_appimage pcsx2.AppImage pcsx2 pcsx2-qt

# Cemu 2.6, the version and hash Wildlife pins.
curl -fsSL --retry 5 -o cemu.AppImage https://github.com/cemu-project/Cemu/releases/download/v2.6/Cemu-2.6-x86_64.AppImage
echo "0c20c4aeb800bb13d9bab9474ef45a6f8fcde6402cad9b32ac2a1bbd03186313  cemu.AppImage" | sha256sum -c -
install_appimage cemu.AppImage cemu cemu

cd /
rm -rf "$work"
EOF

# Our cont-init hook and the Dolphin config it merges (ADR 0005), baked in so
# an install needs no copy of the repo.
COPY --chmod=644 overlay/50-couchdogs.sh /etc/cont-init.d/50-couchdogs.sh
COPY overlay/dolphin-emu/ /couchdogs/overlay/dolphin-emu/
COPY --chmod=755 start.sh /usr/local/bin/couchdogs-start
CMD ["/usr/local/bin/couchdogs-start"]
