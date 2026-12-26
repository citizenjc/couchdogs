# Couchdogs images

Every image Couchdogs runs an app in is built on our own base. An install pulls the stack's images (base, screen, viewer, shell, runner, padd, server) from `ghcr.io/citizenjc/couchdogs-<x>`, published on `v*` tags by `.github/workflows/images.yml`. App images (ES-DE, Plex, YouTube, Jellyfin, Steam) are not built here any more: their folders, recipes and icons live in the private [store repo](https://github.com/citizenjc/couchdogs-store), whose CI builds and signs them (ADR 0030). The runner pulls those by digest, except Plex and Steam, whose images the store builds on the host from the folder the signed index carries: an install builds with the host's default buildx builder and takes the base as the local image `couchdogs-installer-base:local` (ADR 0020's amendment), so the capped builder and the OCI layout below are only for building these images by hand. The `:local` tags below are what a clone builds (`IMAGE_PREFIX=`, `IMAGE_TAG=local`, `COMPOSE_FILE=compose.yml:compose.build.yml`). Upstream images are reference for how to install an app, never something we pull and run.

| Image | Directory | Holds |
|---|---|---|
| `couchdogs-base:local` | `base/` | Fedora 45 (pinned by digest), Mesa GL/EGL/Vulkan/VA drivers (held at Fedora's release version, reason in the Dockerfile), the GLVND and Vulkan loaders, PipeWire/PulseAudio client libraries, user `retro` (uid 1000), the entrypoint |
| `couchdogs-screen:local` | `screen/` | Gamescope, PipeWire with WirePlumber, `pactl`, `xprop`/`xwininfo`, GTK3 and `couchdogs-overlay` (the status pill over a running app, ADR 0033, drawing from `pill.py`); runs as root with `HOME=/root` (it drives the TV); `entry.sh` is baked in as `/usr/local/bin/couchdogs-screen`, the command of compose's `screen-tv` and of the runner's device screens |
| `couchdogs-viewer:local` | `viewer/` (context `stack/`) | GStreamer with PipeWire's plugin and `view.sh`, which shows a device screen on the TV (ADR 0018) with the same status pill a device on the TV sees (`server/brand/make_marker.py`, drawing from `images/screen/pill.py`); the runner starts it |

## Entrypoint

`couchdogs-entry` sources every `/etc/cont-init.d/*.sh` as root, in name order, then drops to `retro` with `setpriv` and runs the command. Before the drop it gives `/home/retro` to `retro` when it is root-owned (Docker creates a missing profile folder as root), the folder only, never its contents. The base ships `20-couchdogs-devices.sh` (adds `retro` to the groups that own the GPU, sound and input nodes) and `40-couchdogs-udev.sh` (makes `/run/udev` so padd's pads reach the app), so every app has both; an app image in the store repo adds its own hooks from there. Nothing is bound from the repo at run time: hooks and entry scripts are baked into the images, and an app's settings come from `DATA_DIR/apps/<app id>` (`/home/retro`). `COUCHDOGS_RUN_AS=root` skips the drop (the screen image sets it). `DRY=1` prints what it would do.

NVIDIA: the userspace driver comes from the NVIDIA container toolkit at run time and is not baked in; the base only carries the loaders it plugs into.

## Building

Build order: base first, then the others in any order. Every version and download is pinned, so a rebuild gives the same image.

On the host, build with the capped buildx builder (`couchdogs-builder`, created with `docker buildx create --name couchdogs-builder --driver docker-container --driver-opt memory=7g`), never with the default builder. The shell image's first build compiles Servo (up to 7 GB RAM); keep the builder, its cache makes later builds fast. A docker-container builder cannot see local images, so the base goes out as an OCI layout and the other images take it as a named build context:

```bash
cd stack/images
out=$HOME/.cache/couchdogs/base-oci
docker buildx build --builder couchdogs-builder -t couchdogs-base:local \
    --output type=oci,dest="$out",tar=false base
docker buildx build --builder couchdogs-builder --load -t couchdogs-base:local base
docker buildx build --builder couchdogs-builder --load -t couchdogs-screen:local \
    --build-context couchdogs-base:local=oci-layout://"$out":local screen
# The viewer builds from stack/: it copies the server's marker script, the pill's art module and the shell's font.
docker buildx build --builder couchdogs-builder --load -t couchdogs-viewer:local \
    --build-context couchdogs-base:local=oci-layout://"$out":local -f viewer/Dockerfile ..
```

The second base build comes from the builder's cache; it loads the base into Docker so `docker run couchdogs-base:local` works for checks.

Compose does the same through `additional_contexts` (`service:base-image`): `docker compose -f compose.yml -f compose.build.yml --profile build build base-image screen-image viewer-image` (set `BUILDX_BUILDER=couchdogs-builder` first).

### The stack's own images

The build services live in `stack/compose.build.yml`, not in `compose.yml` (an install pulls prebuilt images and never builds). Every build service sits in the compose profile `build`, which `up` never starts, and tags `couchdogs-<x>:local`. A clone sets `IMAGE_PREFIX=`, `IMAGE_TAG=local` and `COMPOSE_FILE=compose.yml:compose.build.yml` in `.env` (see `.env.example`) so the runtime services find those tags. The other images, with the same builder:

```bash
cd stack
b="docker buildx build --builder couchdogs-builder --load"
$b -t couchdogs-runner:local -f runner/Dockerfile --label org.opencontainers.image.revision="$(git rev-parse HEAD)" --build-context hooks=images/base .
$b -t couchdogs-padd:local -f padd/Dockerfile --build-context hooks=images/base .
$b -t couchdogs-server:local --build-context hooks=images/base server
$b -t couchdogs-shell:local -f shell/kiosk/Dockerfile --build-context hooks=images/base shell
```

The runner and padd copy files from several `stack/` folders, so their context is `stack/` itself; `stack/.dockerignore` sends only what their Dockerfiles copy (never app profiles or saves). The runner image carries the base image folder (a `redistribute: false` app builds on it), the household page (`web`) and the shell's code; the recipes, app folders and icons come from the store repo's signed index. The shell builds from `stack/shell` (backend, page and Servo kiosk in one image) and takes the udev hook from `stack/images/base` as the named context `hooks`. The server builds from its own folder (`stack/server`, C++ with Wolf's vendored protocol library); its `test` stage runs the C++ tests through `stack/server/test.sh`. The runner, padd, server and shell are not built on `couchdogs-base`, so they take the third-party notice tool from that same `hooks` context (ADR 0045). After updating Couchdogs, rebuild the images whose folders changed, then `docker compose up -d --remove-orphans` (it stops containers of removed services, such as Wolf and the old `tv` client).

## Credits

- Base entrypoint and device groups: modelled on the Wildlife base image (Games on Whales, MIT, github.com/games-on-whales/gow `images/base` at `c6f3f3d`).
- Gamescope (BSD-2-Clause, from Valve) drives the TV, rebuilt from Fedora's source package with one crash patch (`screen/gamescope/`, ADR 0035); GStreamer shows a device screen on it. The store repo carries the credits for each app's install method and icon, as they were here (Wildlife app images, Games on Whales, MIT; the apps keep their own licences).
