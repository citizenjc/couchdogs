# FAQ and troubleshooting

## Before you install

**Do I need a TV?**
No. With a TV on the server's GPU it is the box under the TV. Without one, every phone, laptop and handheld still gets its own home screen.

**Which GPUs work?**
AMD is tested every day. Intel and NVIDIA should work but have not been tried yet ([NVIDIA notes](host-setup.md#nvidia-gpus)).

**Can the server run Windows or macOS?**
Not yet. The server needs Linux. The [app](get-the-app.md) runs on Windows, macOS, Linux and Android.

**Can I keep using Moonlight?**
Yes. The Couchdogs app installs beside it, and stock Moonlight can still connect to Couchdogs.

**Netflix, Disney+, Prime Video?**
Not in the store. On Linux these play only in a browser, mostly at reduced quality.

**What does it cost?**
Nothing. Couchdogs is free software ([GPL-3.0-or-later](https://github.com/citizenjc/couchdogs/blob/main/LICENSE)). If it is useful to you, you can [sponsor it](https://github.com/sponsors/citizenjc).

**Does this website count visits?**
Yes, with [GoatCounter](https://www.goatcounter.com/): a count of page views, where visitors came from, and screen size. No cookies, no personal data, nothing shared with advertisers. Couchdogs itself, on your server, tracks nothing.

## Everyday use

**How do I get back home?**
Hold Guide (PS on a PlayStation pad, Home on a Nintendo pad). On pads without one, hold the button beside it (View, Create, minus) for a second; on a keyboard, Esc. A phone with no controller can tap the menu badge at the top left of an app and pick **Home** or **Close <app>**. See [Controls](using.md#controls).

**How do I close an app?**
Highlight its tile on the home screen, press Menu (Options on a PlayStation pad), pick **Stop**.

**Where are my saves?**
In `data/apps/<app>/` in the install folder. [Back up `data/`](data.md#back-up) and you have them all.

**How do I update?**
`docker compose pull && docker compose up -d --remove-orphans` in the install folder ([Update](install.md#update)).

## Something is wrong

**My device cannot find the server.**
Check both are on the same network. Some routers block the discovery messages devices use to find each other; turning off "IGMP snooping" on the router usually fixes it. Or add the server by its address in the app.

**The app warns that it is not safe to open.**
The desktop builds are not signed yet. [Get the app](get-the-app.md#first-open) shows how to open it on each system.

**The store says "Store not set up".**
`STORE_INDEX` in `.env` is empty. Run `./couchdogs setup` again, or set it to `ghcr.io/citizenjc/couchdogs-store-index`, then `docker compose up -d`.

**The store says "Store signature check failed".**
The store's index is not signed with the key Couchdogs expects, so nothing from it is installed. With the official store this should not happen: [open an issue](https://github.com/citizenjc/couchdogs/issues).

**The store says "Store needs a token".**
Only for a private store, such as a fork's. Run `./couchdogs store-token` and give it a GitHub token with only `read:packages`.

**An app will not start and names a folder.**
A library folder it needs is missing, often a network share that was not mounted yet. See [If a folder is missing](data.md#if-a-folder-is-missing).

**EmulationStation says "emulator not found".**
Usually a profile copied from Wolf. See [Moving from Wolf](moving-from-wolf.md#troubleshooting).

**Something else.**
[Open an issue](https://github.com/citizenjc/couchdogs/issues) with what you did, what you expected and what happened. Logs help: `docker compose logs --tail 200` in the install folder.
