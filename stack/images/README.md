# Couchdogs images

Every image Couchdogs runs an app in is built on our own base. Upstream images are reference for how to install an app, never something we pull and run.

| Image | Directory | Holds |
|---|---|---|
| `couchdogs-base:local` | `base/` | Fedora 45 (pinned by digest), Mesa GL/EGL/Vulkan/VA drivers, the GLVND and Vulkan loaders, PipeWire/PulseAudio client libraries, user `retro` (uid 1000), the entrypoint |
| `couchdogs-screen:local` | `screen/` | Gamescope, PipeWire with WirePlumber, `xprop`/`xwininfo`; runs as root (it drives the TV) |
| `couchdogs-es-de:local` | `es-de/` | ES-DE 3.5.0, Dolphin 2609a, PCSX2 2.8.2, Cemu 2.6 (AppImages, extracted), RetroArch from Fedora |
| `couchdogs-plex:local` | `plex/` | Plex HTPC from Flathub, app and runtime pinned to a commit |

## Entrypoint

`couchdogs-entry` sources every `/etc/cont-init.d/*.sh` as root, in name order, then drops to `retro` with `setpriv` and runs the command. The base ships `20-couchdogs-devices.sh` (adds `retro` to the groups that own the GPU, sound and input nodes); the runner binds `40-couchdogs-udev.sh` and `50-couchdogs.sh` (`stack/runner/spec.py`). `COUCHDOGS_RUN_AS=root` skips the drop (the screen image sets it). `DRY=1` prints what it would do.

NVIDIA: the userspace driver comes from the NVIDIA container toolkit at run time and is not baked in; the base only carries the loaders it plugs into.

## Building

Build order: base first, then the others in any order. Every version and download is pinned, so a rebuild gives the same image; updating an app is a deliberate edit of its pin.

On the host, build with the capped buildx builder (`couchdogs-builder`, see the `shell-image` comment in `stack/compose.yml`), never `docker compose build` with the default builder. A docker-container builder cannot see local images, so the base goes out as an OCI layout and the other images take it as a named build context:

```bash
cd stack/images
out=$HOME/.cache/couchdogs/base-oci
docker buildx build --builder couchdogs-builder -t couchdogs-base:local \
    --output type=oci,dest="$out",tar=false base
docker buildx build --builder couchdogs-builder --load -t couchdogs-base:local base
for app in screen es-de plex; do
    docker buildx build --builder couchdogs-builder --load -t "couchdogs-$app:local" \
        --build-context couchdogs-base:local=oci-layout://"$out":local "$app"
done
```

The second base build comes from the builder's cache; it loads the base into Docker so `docker run couchdogs-base:local` works for checks.

Compose does the same through `additional_contexts` (`service:base-image`): `docker compose build base-image screen-image es-de-image plex-image` (set `BUILDX_BUILDER=couchdogs-builder` first).

## Credits

- Base entrypoint and device groups: modelled on the Wildlife base image (Games on Whales, MIT, github.com/games-on-whales/gow `images/base` at `c6f3f3d`).
- ES-DE, emulator and Plex install methods: after the Wildlife app images (Games on Whales, MIT, github.com/games-on-whales/gow `apps/es-de`, `images/base-emu`, `apps/plex` at `c6f3f3d`).
- The apps themselves keep their own licences: ES-DE (MIT), Dolphin (GPL-2.0+), PCSX2 (GPL-3.0+), Cemu (MPL-2.0), RetroArch (GPL-3.0), Gamescope (BSD-2-Clause), Plex HTPC (proprietary, from Flathub).
