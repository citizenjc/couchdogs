# Upstream: the Games on Whales ecosystem

Everything here is MIT licensed. Snapshot as of 2026-11-12. Since ADR 0011 these are parts we pick from on merit, not a base we layer on; Wolf leaves the stack when our own server replaces it (ADR 0012), and its protocol code comes with us, credited.

| Repo | What it is | Notes |
|---|---|---|
| [wolf](https://github.com/games-on-whales/wolf) | Moonlight streaming server, runs apps in containers | ~2.3k stars, active. Lead maintainer ABeltramo (~812 commits; next contributor ~41). About 20 outside contributors merged PRs in the last 6 months, so contributions are accepted, but review capacity is mostly one person |
| [gst-wayland-display](https://github.com/games-on-whales/gst-wayland-display) | Micro Wayland compositor as a GStreamer source (Smithay based) | Where direct HDMI output would live |
| [inputtino](https://github.com/games-on-whales/inputtino) | Virtual mouse, keyboard, joypads | |
| [gow](https://github.com/games-on-whales/gow) + [Wildlife docs](https://games-on-whales.github.io/wildlife/) | App images: Plex HTPC, Kodi, Emby, YouTube, Firefox, Steam, ES-DE, RetroArch, Lutris, Heroic, Pegasus, Prism Launcher, Xfce | Credited reference for how our own images install apps (`stack/images/`); not pulled |
| wolf-ui | The current in-session launcher | What our shell replaces for the TV |
| wolf-den | Web UI for managing Wolf | Check overlap with our store before building |
| fenrir | Multi-instance Wolf on Kubernetes | Out of scope; also why the name Fenrir was not an option |

## Gaps we hit, with evidence

1. **Sway as the default compositor for console apps.** Sway is a tiling desktop WM: its default is to split the screen into panes. Emulators (Dolphin) leave fullscreen while starting a game and sway tiles them next to ES-DE. We hit this three times. Upstream sway issues: wolf#519 (refresh rate 0, vsync capped), gst-wayland-display#77 (NVIDIA abort). Wolf already supports Gamescope (`RUN_GAMESCOPE`), a console compositor that shows one app full screen and ships XWayland; one user moved all apps to it (wolf#528). We moved ES-DE to Gamescope in M1 (ADR 0003); the ES-DE image's launch script needed a fix for it (ADR 0005, draft in `upstream-drafts/`).
2. **No local display output.** Wolf only streams; no upstream issue or branch about HDMI output (searched 2026-11-13). Wolf's API already lets a caller run its own consumer pipeline, so we show the TV's game without a Wolf change (ADR 0008). gst-wayland-display renders every frame into one DMA-BUF, which a display sink would tear on (draft in `upstream-drafts/`).
3. **No HDR.** Open feature requests wolf#222, gst-wayland-display#5.
4. **Launcher built for a server, not a TV.** Wolf UI can quit itself and leave the HDMI client dead; it shows every supported app up front; no controller pairing screen.
5. **Robustness.**
   - Resuming a client into a session whose pipelines were torn down logs `invalid unclassed pointer in cast to 'GstInterPipeIListener'` and memory runs away (15 GB in under 10 minutes on our host, froze the VM). Orphaned audio sources (`pulsesrc`) keep running from old sessions.
   - No memory limits by default on Wolf or app containers.
   - Keyboard layout bugs (wolf#553, wolf#334).

## What goes upstream vs stays here

| Upstream (after owner approval) | Couchdogs |
|---|---|
| Bug report + repro for the resume/pipeline memory runaway | Shell: home screen, store, pairing |
| Gamescope as the recommended compositor for console apps (docs or defaults) | Unbreakable TV session (supervisor) |
| A buffer ring for gst-wayland-display's DMA-BUF output (drafted) | TV client and its direct HDMI path (ADR 0008), Home Assistant hooks |
| Small fixes found along the way (ES-DE launch script under Gamescope, drafted) | Product name, curation, defaults |

Rule: no issue, PR or comment goes to any games-on-whales repo without the owner's explicit OK.
