# Install

About 15 minutes on a server that already runs Docker.

## What you need

- **A Linux server with a GPU** and Docker with Docker Compose. AMD is tested; Intel and NVIDIA should work but have not been tried yet ([NVIDIA notes](host-setup.md#nvidia-gpus)).
- **A TV on that GPU** (HDMI or DisplayPort), if you want the box under the TV. Without one, Couchdogs still gives every phone, laptop and handheld its own home screen.
- **Your library** somewhere on the server: ROMs, BIOS files, media, Steam games. All optional.

## 1. Download and set up

Pick a folder for the install (here `~/couchdogs`) and run:

```bash
curl -fsSL https://raw.githubusercontent.com/citizenjc/couchdogs/main/install.sh | DRY=0 bash -s -- ~/couchdogs
```

Leave out `DRY=0` to see what it would do first. To install a release instead of the latest build, add `COUCHDOGS_REF=v0.1.0` before `bash`.

The script downloads five small files into the folder and starts `./couchdogs setup`, which:

1. Finds your GPU, its HDMI sound and the TV's resolution.
2. Asks where to keep Couchdogs' data and where your library is (see [Your data](data.md)).
3. Writes the settings to `.env` and creates the folders.

No TV connected? Setup says "No TV found" and offers to set up without one. You can connect a TV later and run `./couchdogs setup` again.

## 2. Start it

```bash
cd ~/couchdogs
docker compose up -d
```

The home screen comes up on the TV within a minute. The first time, a short wizard asks what you want to watch and play, and installs those apps from the [store](using.md#the-store).

## 3. Add your devices

- **Phones, tablets, laptops, handhelds:** install the [Couchdogs app](get-the-app.md) and pair it.
- **Controllers, remotes, keyboards:** pair them in **Settings > Bluetooth** on the TV, or plug them into the server. See [Controllers and remotes](using.md#controllers-and-remotes).

## Update

```bash
cd ~/couchdogs
docker compose pull && docker compose up -d --remove-orphans
```

Your apps, saves and pairings are kept. Settings > Help & about shows the version you are on.

## Install by hand

If you would rather not pipe a script into bash, download these files from the repository into your install folder, then run `chmod +x couchdogs` and `./couchdogs setup`:

- `stack/compose.yml`, `stack/compose.nvidia.yml`, `stack/compose.no-tv.yml`, `stack/.env.example`
- `couchdogs`

Building the images yourself from a clone is covered in [Development](development.md#run-from-a-clone).

## Next

- [Recommended server settings](host-setup.md): a few host settings that make a bad night less bad.
- [Moving from Wolf](moving-from-wolf.md), if you ran Wolf before.
