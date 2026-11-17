# 0020: The store builds app images with the buildx CLI and a capped builder

Status: Proposed (my call, 2026-11-16); partly superseded by ADR 0030 (apps come from a signed store repo; this builder stays for apps that may not be published)

## Context

M7's store installs an app from the TV, so the runner has to make the app's image on the host. Options: Docker's classic builder API (`POST /build`, per-step memory caps; tested on the host and the cap held, but our Dockerfiles use BuildKit syntax, the classic builder is deprecated and it cannot read the base from an OCI layout); the buildx CLI with a capped `docker-container` builder (the path `stack/images/README.md` already documents and the host has used since M5); pulling prebuilt images from a registry (fastest, but needs publishing, and Plex and Steam may not be redistributed).

## Decision

The runner image carries the Debian `docker-cli` and `docker-buildx` packages and drives its own builder, `couchdogs-installer` (`memory=INSTALL_MEM`, default 4g, `memory-swap` equal to it so the builder never pushes the host into swap, `cpu-shares=256`), one install at a time. The base is built to an OCI layout in the runner's state volume and each app takes it as the named context `couchdogs-base:local`; the base is exported into a fresh folder and renamed into place, so an old base's blobs are not kept. An image is labelled `couchdogs.source=<hash of its build folder and the base>`; a label that differs from the repo's hash offers Update. Installed means the image is present; Remove deletes the image only, and is offered whenever the image is (`installed`, `update`, `failed`). A build is refused when Docker's disk has less than twice the app's size plus 5 GB free, because the build holds its own copy and the loaded image at once.

## Consequences

Dockerfiles stay as they are and the builder's cache makes the next build fast. The runner image grows by the docker CLI and buildx, and its memory cap goes to 384 MB because the buildx client streams the loaded image through itself. The runner already holds the Docker socket, so this adds no power; it gets read-only mounts of the images folder and Docker's data root (for the free-space check). Nothing accumulates on the host's Docker disk, which every other service shares: a successful update removes the image the tag left behind, the builder's cache is pruned to `INSTALL_CACHE` (default 10g) after every install, and a rebuild of the base swaps in a fresh layout. A runner restart ends a running install. A registry stays open for the owner.
