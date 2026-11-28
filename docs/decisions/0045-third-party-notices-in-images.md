# 0045: Every published image says what it bundles, and where its source is

- Status: Accepted (owner, 2026-11-28)
- Date: 2026-11-28

## Context

The store and this repo publish images anyone can pull. Besides our own code they bundle other programs: Fedora or Debian packages in every image, ES-DE with Dolphin, PCSX2, Cemu and RetroArch, Flathub apps and runtimes (Jellyfin), VacuumTube with Electron, Gamescope, Servo, FFmpeg. Publishing GPL programs (Dolphin, PCSX2, RetroArch, much of Fedora) needs their licence text and access to the matching source; MPL and MIT need their notices. Today the images carry whatever licence files the packages happen to install, and nothing lists the rest. Images built on the household's own server and never published (Plex, Steam) are not distributed by us.

## Decision

1. **A notice inside every published image**, at `/usr/share/licenses/couchdogs/THIRD-PARTY.md`, written at build time by one tool in the base image (`couchdogs-notice`), so it can never drift from what was installed:
   - every Fedora package (`rpm -qa`: name, version, licence, and its source RPM on Fedora's Koji, which keeps every build) or Debian package (`dpkg`: name, version, `copyright` file, source on snapshot.debian.org);
   - every Flatpak app and runtime (id, commit, licence, and Flathub's matching `.Sources` extension where Flathub publishes one);
   - every other component, declared beside the Dockerfile in `third-party.yaml` (name, version, licence, exact source URL, path of its licence text in the image). The tool fails the build if a declared licence text is missing, or if a folder in `/opt` (where AppImages and tarballs go) is not declared.
2. **CI checks it**: a published build fails if the notice is missing or a `third-party.yaml` entry has no source URL.
3. **Sources we host ourselves** for the components in `third-party.yaml` that are GPL: on publish, CI downloads each one's exact source archive and attaches it to a release named after the image digest, the way client releases carry their source. Package and Flathub sources are linked, not copied: Koji, snapshot.debian.org and Flathub keep them permanently.

Turned down: links to upstream only (the weakest reading of the GPL for binaries we publish); mirroring every package's source (gigabytes per image for sources that already have permanent homes).

## Consequences

The base image changes, so every image is rebuilt once and every household is offered an update for each installed app. The store repo re-records its source hashes (`ci/tests/app_sources.json`). Adding a component means adding a line to `third-party.yaml`; one installed into `/opt` and forgotten fails the build.
