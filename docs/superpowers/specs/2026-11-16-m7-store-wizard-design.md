# M7: store, first-run wizard and LAN page, design

Status: Proposed, 2026-11-16. Written overnight on the owner's "continue milestones, autonomously until tomorrow morning"; every choice below not quoted from the owner is marked **(my call)**.

## Why

The owner's goal: "the go-to tool for a living-room server on HDMI plus devices around the home", "set once and use everywhere". Today an app exists on the TV only if someone built its image by hand on the host (`stack/images/README.md`). A household that cloned Couchdogs cannot add Plex or YouTube from the couch, and a host without a TV has no way in except a shell. M7 closes that: apps are added and removed from the TV, a first start asks what the household uses, and a phone or laptop on the LAN can do the same behind a household password (owner, 2026-11-16: pairing "should still support ways to pair without a TV screen").

## Goals

1. **Store:** the TV's shell lists the catalogue (tested recipes), installs an app with progress, updates it when its pinned version changes, and removes it. Home shows installed apps only.
2. **Catalogue:** ES-DE and Plex HTPC (today), then Jellyfin Desktop, YouTube through VacuumTube, Steam Big Picture, each on our own base image.
3. **First-run wizard:** on a fresh install the TV asks what the household watches and plays, installs that, and shows the household password.
4. **LAN page:** a plain web page (phone, laptop) behind the household password: pair a Moonlight device, the store, the wizard, change the password.
5. **NVIDIA:** apps, screens, the viewer and the server get the NVIDIA GPU when the host has one (untested, no NVIDIA card here).

## Non-goals

- A public image registry. Images are built on the host from the pinned Dockerfiles in this repo. Publishing prebuilt images would mean redistributing Plex and Steam (proprietary) and is an outward action; it is a question for the owner, not M7.
- Third-party catalogues or recipes from the internet. Recipes come with Couchdogs.
- Bluetooth pad pairing from the shell (M3 step 3): still open, not in M7.
- Choosing household folders (ROMs, media) from the TV: they are host paths, set by `./couchdogs setup` in `.env`. The store says when an app needs a folder that is not set.

## Anti-goals

- An install that can freeze the host: every build is memory-capped and low priority, one at a time, and refuses when the disk is nearly full (the host also runs the household's other services).
- An app that appears installed but cannot start (image without its recipe, or the reverse).
- Removing user data: removing an app removes its image only, never its profile folder, saves or household folders.

## Approaches considered (install)

1. **The runner builds through Docker's classic builder API** (`POST /build?version=1`, `memory` and `memswap` per step). Tested on the host 2026-11-16: works, the 512 MB cap reached the build step. But our Dockerfiles use BuildKit syntax (heredocs, `COPY --chmod`), the classic builder is deprecated, and it cannot see the base through an OCI layout. Would mean rewriting every Dockerfile for a builder on its way out.
2. **The runner drives BuildKit with the buildx CLI and its own capped `docker-container` builder** (the path `stack/images/README.md` already documents and the host has used since M5). Dockerfiles stay as they are; the base goes to an OCI layout in the runner's state volume and the app takes it as a named context. Costs the docker CLI and buildx in the runner image.
3. **Pull prebuilt images from a registry.** Fastest install, but needs publishing (owner's call) and is not allowed for Plex and Steam.

**Chosen: 2 (my call).** It keeps the proven build path and the Dockerfiles; 1 would trade a rewrite for a deprecated builder; 3 is blocked on the owner and on licences. A recipe whose image is pinned by digest from a registry is still installed by a pull (no catalogue entry does this today).

## Design

### Catalogue and "installed"

- The catalogue is `stack/recipes/*.yaml`, as now. **(my call)** A recipe gains a `store` block: `about` (one line), `kind` (`watch` or `play`), `size` (approximate disk use after install, for the free-space check) and, for our own images, `build` (the folder under `stack/images/`).
- **(my call) Installed = the recipe's image is present.** No separate install list that can drift. The owner's host already has ES-DE and Plex built, so they show as installed with no migration step.
- **Update:** each build labels the image `couchdogs.source=<hash>`, a SHA-256 over the build folder's files and the base's. The store shows "Update" when the repo's hash differs from the image's label (a Couchdogs update that changed a pin). An image without the label (built by hand before M7) shows "Installed", with Update offered.
- Remove: refuse while the app runs anywhere; then remove the image only.

### Install

- The runner runs one install at a time (a queue; the shell shows "waiting" for the rest). Steps: free-space check, base (built into an OCI layout under the runner's state volume when missing or out of date), the app with `--build-context couchdogs-base:local=oci-layout://...`, `--load`, tag `couchdogs-<id>:local`.
- **(my call) Builder:** `couchdogs-installer`, a `docker-container` buildx builder the runner creates on first use, with `--driver-opt memory=<INSTALL_MEM>,memory-swap=<INSTALL_MEM>,cpu-shares=256` (default `INSTALL_MEM=4g`, in `.env`; equal swap, so the builder never pushes the host into swap). Its BuildKit cache is what makes the next build fast, and it is trimmed to `INSTALL_CACHE` (default `10g`) after every install. The buildx client config lives in the runner's state volume (`DOCKER_CONFIG=/state/docker`).
- **Progress:** `--progress plain`; the runner reads `#N [i/n]` lines and reports `{"app", "stage": "base"|"app", "step", "steps", "line"}`. The shell shows a bar and the current step's short text.
- **(my call) Disk:** the runner reads free space on Docker's data root (mounted read-only into the runner; the runner already holds the Docker socket, so this adds no power) and refuses when free space is below twice the recipe's `size` plus 5 GB: a build holds its own copy of the app and the image it loads at once, on the one filesystem the check measures.
- A failed build keeps the old image (the tag only moves on success) and the last 30 log lines for the shell's "Details". A successful update removes the image the tag had before, which `--load` left untagged, so updates do not pile images up on the host's disk.
- A runner restart during an install ends it; the store shows it as not installed (or the old version) and offers it again.

### Store page (TV shell)

- **(my call)** A "Store" tile at the end of the home row opens a page with two rows, Watch and Play. Each card: icon, title, about line, state (Install / Installed / Update / Installing 40% / Waiting / Failed), size. A on a card does the obvious action; Options offers Remove on a card whose image is here (`installed`, `update`, or `failed` after a failed update, with a confirm card: "Remove <app>? Its settings and saves stay."). A card with no image (`install`) or a build in flight (`waiting`, `installing`) offers no Options.
- A device screen shows the store too (same page). Installing from a device is allowed; it is the household's server.

### First-run wizard

- **(my call)** The wizard shows when the runner's state has no `wizard_done` flag and no app is installed. A host updated from an earlier Couchdogs has ES-DE and Plex, so it never sees the wizard (the household password can still be set from Options).
- Pages, pad only:
  1. "Welcome to Couchdogs. Pick what this TV is for."
  2. Watch: Plex, Jellyfin, YouTube (toggle each).
  3. Play: Retro games (ES-DE), Steam (toggle each). Games without a ROM folder in `.env` say so ("Set a games folder with ./couchdogs setup first"), still installable.
  4. Household password: three common words, made by the runner from a fixed word list (about 2,000 words, 33 bits; "Other words" makes new ones). Shown large; also the address of the LAN page.
  5. Install: the queue starts, the wizard ends at home with the installs in progress.
- **(my call) Why words, not typed:** a pad has no keyboard; words are easy to read off a TV and type on a phone. The password can be changed on the LAN page.

### LAN page

- **(my call)** A new compose service `web`: the shell backend's plain HTML idea, but for touch and mouse, from the runner's image (Python stdlib) with a different command, no Docker socket. It talks to the runner's internal API and to the server's pair socket, like the shell. Port `WEB_PORT` (default 8970; 8990 is padd) on the LAN.
- Login with the household password. Stored as a scrypt hash in the runner's state (`household.json`, mode 0600): the runner is the one source of truth, and the page asks it to check logins and sessions. A session is a random token in an `HttpOnly`, `SameSite=Strict` cookie, valid 30 days. Five failed logins from one address lock that address for a minute.
- Pages: Pair (devices waiting, PIN box; the same pair socket the TV and `./couchdogs pair` use), Store (same states and actions as the TV), Wizard (when not done), Password.
- No password yet (a host without a TV, wizard never run): the page says to run `./couchdogs password` on the host, which sets it. **(my call)** No first-come "set a password" form: anyone on the LAN would win that race.
- **(my call) Plain HTTP.** A self-signed certificate makes every phone warn, and the page sits on the household LAN like the Moonlight pairing itself. Documented as a known limit.

### NVIDIA

- `./couchdogs setup` detects the TV GPU's vendor (PCI vendor `0x10de`) and writes `GPU_VENDOR=nvidia` and `COMPOSE_FILE=compose.yml:compose.nvidia.yml` to `.env`. The override gives `screen-tv` and `server` the GPU through `deploy.resources.reservations.devices` (driver nvidia, all capabilities).
- The runner adds a `DeviceRequests` entry (driver `nvidia`, count all, capabilities gpu, graphics, video, display, utility) and `NVIDIA_DRIVER_CAPABILITIES=all` to every app, device screen and viewer when `GPU_VENDOR=nvidia`. Encoder choice is already in the server (ADR 0015).
- Marked untested in the docs until someone runs it on NVIDIA.

## Steps (each ends on the TV or, where noted, on the host)

1. **M7a Store:** recipe `store` blocks, runner install/update/remove with progress and caps, the store page on every screen, Home shows installed apps only. Checked on the host by installing a test recipe (throwaway) and on the TV by reinstalling Plex.
2. **M7b New apps:** Jellyfin Desktop, VacuumTube, Steam Big Picture, each an image on our base plus a recipe, each first tried in a throwaway headless screen on the host. Steam last: whether `-gamepadui` behaves under a Gamescope it did not start is an open test.
3. **M7c Wizard and LAN page:** wizard, household password, `web` service, `./couchdogs password`.
4. **M7d NVIDIA:** setup detection, compose override, runner device requests. Untested.

## Open for the owner

1. A public registry for the open-source app images (faster installs), and whether Plex and Steam stay build-on-host.
2. The LAN page over plain HTTP (above).
3. Whether a device screen may install and remove apps, or only the TV and the LAN page.
