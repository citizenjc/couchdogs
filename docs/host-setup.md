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

## Container monitors

Wolf starts one container per app session (`Wolf<App>_<id>`) and removes it when the session ends. A monitor that alerts on stopped containers should ignore those and auto-removed containers, or it raises "container down" on every session.

## A Home Assistant button for the TV

The TV can be restarted on request (ADR 0006). In profile `tv` the TV container serves this; in profile `screen` the runner does, on the same port and with the same token (at least 16 characters there; ADR 0013). Set `TV_CONTROL_TOKEN` in `stack/.env` to a long random value (`openssl rand -hex 24`), then `docker compose up -d`. In Home Assistant's `configuration.yaml`, with the token in `secrets.yaml`:

```yaml
rest_command:
  couchdogs_tv_restart:
    url: http://<docker host>:8960/restart
    method: POST
    headers:
      Authorization: !secret couchdogs_tv_auth   # "Bearer <token>"
```

Call `rest_command.couchdogs_tv_restart` from a button or script. `GET /status` with the same header returns the state. The runner also takes `POST /home` (home screen in front) and `POST /stop-front` (stop the app in front); [docs/architecture.md](architecture.md) lists its API. The port is open to the LAN, guarded only by the token.
