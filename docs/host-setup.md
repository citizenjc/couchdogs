# Recommended host setup

Couchdogs never changes the host (ADR 0004). These are settings we recommend you apply yourself, with the reason for each. The stack runs without them; they make a bad night less bad.

## Kill runaway apps before the host freezes

Emulators and browsers can eat all memory faster than the kernel's OOM killer reacts, and on a shared host that freezes everything else too. Every Couchdogs container has a memory cap, but a userspace OOM killer is a second line. With `earlyoom` (Debian: `apt install earlyoom`), in `/etc/default/earlyoom`:

```
EARLYOOM_ARGS="-m 8 -s 15 -r 3600 --prefer ^(firefox|couchdogs-kiosk|dolphin-emu|chdman|es-de|ES-DE)$ --avoid ^(dockerd|containerd|containerd-shim|sshd|qemu-ga|systemd|systemd-journal|init)$"
```

Acts when free RAM is under 8 % and free swap under 15 %, kills game and browser processes first, and never the container runtime, SSH or init.

## If Docker runs in a VM

- Start the VM first and give it time to stop (Proxmox: `startup: order=1,down=60`), so a host reboot does not hang on a frozen VM.
- Pass the GPU wired to the TV through to the VM; `./couchdogs setup` finds it.

## NVIDIA GPUs

Untested on real NVIDIA hardware so far (ADR 0023). On a host whose TV card is NVIDIA's:

- Install NVIDIA's proprietary driver (nouveau has no encoder). FFmpeg's NVENC refuses a driver older than the NVENC API its headers were built for; which driver the server image's FFmpeg needs is not checked yet. From driver 560 the next step is usually on by default.
- Set the kernel parameter `nvidia-drm.modeset=1`, so Gamescope can drive the TV output over DRM. `./couchdogs setup` warns when `/sys/module/nvidia_drm/parameters/modeset` is not `Y`.
- Install the NVIDIA Container Toolkit and register it with Docker (`nvidia-ctk runtime configure --runtime=docker`). Containers get the host's matching driver libraries from it, so none are baked into our images. Setup cannot check this.
- `./couchdogs setup` writes `GPU_VENDOR=nvidia` and `COMPOSE_FILE=compose.yml:compose.nvidia.yml` to `stack/.env`; nothing else to set. With several NVIDIA cards every container sees all of them and NVENC uses the first, which may not be the TV's card.

The server converts colour on the CPU (a part of a core per 1080p60 stream) and hands NV12 to NVENC.

## Container monitors

Wolf starts one container per app session (`Wolf<App>_<id>`) and removes it when the session ends. A monitor that alerts on stopped containers should ignore those and auto-removed containers, or it raises "container down" on every session.

## A Home Assistant button for the TV

The TV can be restarted on request; the runner serves this (ADR 0013), with a token of at least 16 characters. Set `TV_CONTROL_TOKEN` in `stack/.env` to a long random value (`openssl rand -hex 24`), then `docker compose up -d`. In Home Assistant's `configuration.yaml`, with the token in `secrets.yaml`:

```yaml
rest_command:
  couchdogs_tv_restart:
    url: http://<docker host>:8960/restart
    method: POST
    headers:
      Authorization: !secret couchdogs_tv_auth   # "Bearer <token>"
```

Call `rest_command.couchdogs_tv_restart` from a button or script. `GET /status` with the same header returns the state. The runner also takes `POST /home` (home screen in front) and `POST /stop-front` (stop the app in front); [docs/architecture.md](architecture.md) lists its API. The port is open to the LAN, guarded only by the token.
