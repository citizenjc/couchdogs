# Couchdogs images

Every image Couchdogs runs an app in is built on our own base. An install pulls the stack's images (base, screen, viewer, shell, runner, padd, server) from `ghcr.io/citizenjc/couchdogs-<x>`, published on `v*` tags by `.github/workflows/images.yml`; app images (ES-DE, Plex, YouTube, Jellyfin, Steam) are built on the host by the Store. The `:local` tags below are what a clone builds and what the Store builds for apps (`IMAGE_PREFIX=`, `IMAGE_TAG=local`, `COMPOSE_FILE=compose.yml:compose.build.yml`). Upstream images are reference for how to install an app, never something we pull and run.

| Image | Directory | Holds |
|---|---|---|
| `couchdogs-base:local` | `base/` | Fedora 45 (pinned by digest), Mesa GL/EGL/Vulkan/VA drivers, the GLVND and Vulkan loaders, PipeWire/PulseAudio client libraries, user `retro` (uid 1000), the entrypoint |
| `couchdogs-screen:local` | `screen/` | Gamescope, PipeWire with WirePlumber, `pactl`, `xprop`/`xwininfo`, GTK3 and `couchdogs-overlay` (messages over a running app, ADR 0019); runs as root with `HOME=/root` (it drives the TV); `entry.sh` is baked in as `/usr/local/bin/couchdogs-screen`, the command of compose's `screen-tv` and of the runner's device screens |
| `couchdogs-es-de:local` | `es-de/` | ES-DE 3.5.0, Dolphin 2609a, PCSX2 2.8.2, Cemu 2.6 (AppImages, extracted), RetroArch from Fedora; our cont-init hook (`overlay/50-couchdogs.sh`) and the Dolphin config it merges (`overlay/dolphin-emu/`, in the image at `/couchdogs/overlay`) |
| `couchdogs-plex:local` | `plex/` | Plex HTPC from Flathub, app and runtime pinned to a commit |
| `couchdogs-vacuumtube:local` | `vacuumtube/` | VacuumTube 2.1.0 (YouTube's TV interface in Electron), release tarball pinned by hash |
| `couchdogs-jellyfin:local` | `jellyfin/` | Jellyfin Desktop from Flathub, app and KDE runtime pinned to a commit |
| `couchdogs-steam:local` | `steam/` | Steam's 32- and 64-bit libraries, Gamescope at the screen's version (Steam runs nested in it, ADR 0021) and Valve's launcher 1.0.0.87 (pinned by hash); the client itself downloads into the profile on first start. Never published: Valve's terms allow no redistribution |
| `couchdogs-viewer:local` | `viewer/` | GStreamer with PipeWire's plugin and `view.sh`, which shows a device screen on the TV (ADR 0018); the runner starts it |

## Entrypoint

`couchdogs-entry` sources every `/etc/cont-init.d/*.sh` as root, in name order, then drops to `retro` with `setpriv` and runs the command. Before the drop it gives `/home/retro` to `retro` when it is root-owned (Docker creates a missing profile folder as root), the folder only, never its contents. The base ships `20-couchdogs-devices.sh` (adds `retro` to the groups that own the GPU, sound and input nodes) and `40-couchdogs-udev.sh` (makes `/run/udev` so padd's pads reach the app), so every app has both; the ES-DE image adds `50-couchdogs.sh`. Nothing is bound from the repo at run time: hooks and entry scripts are baked into the images, and an app's settings come from `DATA_DIR/apps/<app id>` (`/home/retro`). `COUCHDOGS_RUN_AS=root` skips the drop (the screen image sets it). `DRY=1` prints what it would do.

NVIDIA: the userspace driver comes from the NVIDIA container toolkit at run time and is not baked in; the base only carries the loaders it plugs into.

## Building

Apps with a `store` block in their recipe (ES-DE, Plex, YouTube, Jellyfin, Steam) are built by the Store on the TV: the runner runs the same buildx steps with its own builder `couchdogs-installer` and labels the image with a hash of its folder and the base, so a changed pin shows Update (ADR 0020). The commands below stay for the stack's own images and for building by hand.

Build order: base first, then the others in any order. Every version and download is pinned, so a rebuild gives the same image; updating an app is a deliberate edit of its pin. One exception: the Steam client updates itself inside its profile, as it does everywhere (only its launcher is pinned; ADR 0021).

On the host, build with the capped buildx builder (`couchdogs-builder`, created with `docker buildx create --name couchdogs-builder --driver docker-container --driver-opt memory=7g`), never with the default builder. The shell image's first build compiles Servo (up to 7 GB RAM); keep the builder, its cache makes later builds fast. A docker-container builder cannot see local images, so the base goes out as an OCI layout and the other images take it as a named build context:

```bash
cd stack/images
out=$HOME/.cache/couchdogs/base-oci
docker buildx build --builder couchdogs-builder -t couchdogs-base:local \
    --output type=oci,dest="$out",tar=false base
docker buildx build --builder couchdogs-builder --load -t couchdogs-base:local base
for app in screen es-de plex viewer; do
    docker buildx build --builder couchdogs-builder --load -t "couchdogs-$app:local" \
        --build-context couchdogs-base:local=oci-layout://"$out":local "$app"
done
```

The second base build comes from the builder's cache; it loads the base into Docker so `docker run couchdogs-base:local` works for checks.

Compose does the same through `additional_contexts` (`service:base-image`): `docker compose -f compose.yml -f compose.build.yml --profile build build base-image screen-image es-de-image plex-image viewer-image` (set `BUILDX_BUILDER=couchdogs-builder` first).

### The stack's own images

The build services live in `stack/compose.build.yml`, not in `compose.yml` (an install pulls prebuilt images and never builds). Every build service sits in the compose profile `build`, which `up` never starts, and tags `couchdogs-<x>:local`. A clone sets `IMAGE_PREFIX=`, `IMAGE_TAG=local` and `COMPOSE_FILE=compose.yml:compose.build.yml` in `.env` (see `.env.example`) so the runtime services find those tags. The other images, with the same builder:

```bash
cd stack
b="docker buildx build --builder couchdogs-builder --load"
$b -t couchdogs-runner:local -f runner/Dockerfile .
$b -t couchdogs-padd:local -f padd/Dockerfile .
$b -t couchdogs-server:local server
$b -t couchdogs-shell:local -f shell/kiosk/Dockerfile --build-context hooks=images/base shell
```

The runner and padd copy files from several `stack/` folders, so their context is `stack/` itself; `stack/.dockerignore` sends only what their Dockerfiles copy (never app profiles or saves). The runner image carries the recipes, the app image folders the store builds from, the household page (`web`) and the shell's code. The shell builds from `stack/shell` (backend, page and Servo kiosk in one image) and takes the udev hook from `stack/images/base` as the named context `hooks`. The server builds from its own folder (`stack/server`, C++ with Wolf's vendored protocol library); its `test` stage runs the C++ tests through `stack/server/test.sh`. After updating Couchdogs, rebuild the images whose folders changed, then `docker compose up -d --remove-orphans` (it stops containers of removed services, such as Wolf and the old `tv` client).

## Credits

- Base entrypoint and device groups: modelled on the Wildlife base image (Games on Whales, MIT, github.com/games-on-whales/gow `images/base` at `c6f3f3d`).
- ES-DE, emulator and Plex install methods: after the Wildlife app images (Games on Whales, MIT, github.com/games-on-whales/gow `apps/es-de`, `images/base-emu`, `apps/plex` at `c6f3f3d`). Jellyfin follows the Plex method; Steam's after `apps/steam` at the same commit.
- The apps themselves keep their own licences: ES-DE (MIT), Dolphin (GPL-2.0+), PCSX2 (GPL-3.0+), Cemu (MPL-2.0), RetroArch (GPL-3.0), Gamescope (BSD-2-Clause), Plex HTPC (proprietary, from Flathub), VacuumTube (MIT), Jellyfin Desktop (GPL-2.0), Steam (proprietary, Valve; downloaded by its own launcher).
