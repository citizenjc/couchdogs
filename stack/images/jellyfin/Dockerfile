# syntax=docker/dockerfile:1
# Couchdogs Jellyfin image (couchdogs-jellyfin:local): Jellyfin Desktop
# (github.com/jellyfin/jellyfin-desktop, GPL-2.0) from Flathub, the Linux
# build the project ships. Same method as our Plex image (after Wildlife's,
# Games on Whales, MIT, github.com/games-on-whales/gow at c6f3f3d): system
# flatpak, unprivileged bwrap, the app and its runtime pinned to Flathub
# commits.
FROM couchdogs-base:local

# Fedora's version string really is "1.19.0^really1.18.4" (a rollback build).
RUN dnf -y install "flatpak-1.19.0^really1.18.4-1.fc45" \
    && dnf clean all

# Commits read from https://dl.flathub.org/repo/refs/heads/ on 2026-11-16:
# app/org.jellyfin.JellyfinDesktop/x86_64/stable (2.1.0-pre1, the only 2.x
# Flathub has) and runtime/org.kde.Platform/x86_64/6.11. Flathub signs its
# commits with GPG, so the commit pin is the content check. Update both
# together.
ARG JELLYFIN_COMMIT=ed6aba6d876d47f92fbe3215d5d894f0db080c191ff0a21117ae637f4173b8ed
ARG KDE_COMMIT=fb23e178d082b117df7924f9a84710992ec233ebc007385feb85d349c4c81415
RUN <<'EOF2'
#!/bin/bash
set -euo pipefail
flatpak remote-add --system --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak install --system -y --noninteractive flathub org.jellyfin.JellyfinDesktop//stable
flatpak update --system -y --noninteractive --commit="$JELLYFIN_COMMIT" org.jellyfin.JellyfinDesktop//stable
flatpak update --system -y --noninteractive --commit="$KDE_COMMIT" org.kde.Platform//6.11
[[ $(flatpak info --system --show-commit org.jellyfin.JellyfinDesktop//stable) == "$JELLYFIN_COMMIT" ]]
[[ $(flatpak info --system --show-commit org.kde.Platform//6.11) == "$KDE_COMMIT" ]]
EOF2

COPY --chmod=755 start.sh /usr/local/bin/couchdogs-start
CMD ["/usr/local/bin/couchdogs-start"]
