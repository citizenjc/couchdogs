# Recommended server settings

Couchdogs never changes your server's own settings. These are a few we recommend applying yourself. Couchdogs runs without them; they make a bad night less bad.

## Stop runaway apps before the server freezes

An emulator or browser can eat memory faster than Linux reacts, and on a shared server that freezes everything else too. Every Couchdogs app already has a memory limit; `earlyoom` is a second safety net.

1. Install it: `sudo apt install earlyoom` (Debian and Ubuntu).
2. In `/etc/default/earlyoom`, set:

   ```
   EARLYOOM_ARGS="-m 8 -s 15 -r 3600 --prefer ^(firefox|chdman)$ --avoid ^(dockerd|containerd|containerd-shim|sshd|qemu-ga|systemd|systemd-journal|init|plex-bin|QtWebEngineProc|vacuumtube|electron|spotify|steam|steamwebhelper|es-de|ES-DE|dolphin-emu|pcsx2-qt|Cemu|retroarch|jellyfin-deskto)$"
   ```

3. `sudo systemctl restart earlyoom`

It steps in when free memory drops under 8 % and free swap under 15 %. It prefers Firefox and chdman, and never Docker, SSH, the system itself or the Couchdogs app processes listed below.

### Keep the TV apps from being killed first

Chromium and QtWebEngine children inside the Couchdogs apps (the renderer, GPU and network processes of VacuumTube, YouTube Music, RTP Play, Spotify, Plex and Jellyfin) set their own `oom_score_adj` to 300. A user-space OOM killer such as earlyoom trusts that value, so when memory pressure comes from something else it kills an app's browser helper first and the TV app closes or goes black.

The `--avoid` list above exempts the apps' process names, which Linux cuts to 15 bytes: Plex (`plex-bin`, `QtWebEngineProc`), Jellyfin (`jellyfin-deskto`, `QtWebEngineProc`), VacuumTube and YouTube Music (`vacuumtube`), RTP Play (`electron`), Spotify (`spotify`), Steam (`steam`, `steamwebhelper`), ES-DE and its emulators (`es-de`, `ES-DE`, `dolphin-emu`, `pcsx2-qt`, `Cemu`, `retroarch`). dopeIPTV runs as `python`, which is too generic to match by name. Keep the app names out of `--prefer` for the same reason.

## If Docker runs in a VM

- **Pass the GPU that drives the TV through to the VM.** `./couchdogs setup` finds it there.
- **Start the VM first, and give it time to shut down** (on Proxmox: `startup: order=1,down=60`), so rebooting the host never hangs on a stuck VM.

## NVIDIA GPUs

Not yet tried on real NVIDIA hardware. What should be needed:

1. NVIDIA's own driver, not nouveau (nouveau has no video encoder).
2. The kernel parameter `nvidia-drm.modeset=1`, so the TV output can be driven directly. From driver 560 it is usually on already; setup warns if it is off.
3. The [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/), registered with Docker: `sudo nvidia-ctk runtime configure --runtime=docker`. Setup cannot check this one.

Setup detects the card and writes the rest to `.env`. With several NVIDIA cards, video encoding uses the first one, which may not be the TV's.

If you try it, [tell us how it went](https://github.com/citizenjc/couchdogs/issues).

## Without a TV

Nothing extra is needed: setup notices there is no TV and sets up without one. The server can live in a cupboard, and every phone, laptop and handheld gets its own home.

Two things work differently:

- A controller plugged into the server does nothing, since there is no TV screen to play on. Pair controllers with your devices instead.
- There is no TV to restart, so the [Home Assistant button](#a-home-assistant-button-for-the-tv) is not available.

## Container monitors

Couchdogs starts a container for each open app and each device's screen (`couchdogs-<screen>-<app>`, `couchdogs-screen-<device>`), and stops them when they close. If a monitoring tool alerts on stopped containers, tell it to ignore those names, or it warns every time someone closes an app.

## A Home Assistant button for the TV

You can restart the TV's Couchdogs from Home Assistant, for when something gets stuck.

1. In `.env`, set `TV_CONTROL_TOKEN` to a long random value (`openssl rand -hex 24`), then run `docker compose up -d`.
2. In Home Assistant's `secrets.yaml`, add `couchdogs_tv_auth: "Bearer <your token>"`.
3. In `configuration.yaml`:

   ```yaml
   rest_command:
     couchdogs_tv_restart:
       url: http://<server address>:8960/restart
       method: POST
       headers:
         Authorization: !secret couchdogs_tv_auth
   ```

4. Call `rest_command.couchdogs_tv_restart` from a button or a script.

The same address also takes `POST /home` (go to the home screen) and `POST /stop-front` (stop the app on screen), and `GET /status` reports the state. Anyone on your network with the token can use it, so keep the token secret.
