# Development

For working on Couchdogs itself. Start with [Contributing](contributing.md) and [Architecture](architecture.md).

## Run from a clone

1. `git clone https://github.com/citizenjc/couchdogs` on the server.
2. `./couchdogs setup`. It writes `stack/.env`; data and library default to `stack/data` and `stack/library`.
3. Build the images with a capped buildx builder ([stack/images/README.md](https://github.com/citizenjc/couchdogs/blob/main/stack/images/README.md)).
4. In `stack/.env`, set `IMAGE_PREFIX=`, `IMAGE_TAG=local` and `COMPOSE_FILE=compose.yml:compose.build.yml`, so Compose uses your images.
5. `cd stack && docker compose up -d --remove-orphans`.

`up` never builds: a missing image stops it with an error. After pulling changes, rebuild the images whose folders changed.

## Tests

```bash
uv run --no-project --with pytest --with pyyaml --with tomlkit --with numpy --with jeepney pytest -q stack/tests
```

CI runs these on every pull request that touches `stack/`, `install.sh` or `couchdogs` (and on `main`), through [tests.yml](../.github/workflows/tests.yml): the server's `test` stage (`ctest`), the Python suite and shellcheck on the tracked shell scripts. Every pull request, whatever it touches, also runs [leaks.yml](../.github/workflows/leaks.yml): a scan of tracked files for private addresses and host paths. The client builds separately, on its own tags.

## Run your own store

The store is a [separate repository](https://github.com/citizenjc/couchdogs-store) whose CI builds and signs each app image and one signed index. A fork can run its own:

- **Index:** set `STORE_INDEX` in `.env` to your index image. Empty means no store.
- **Key:** put your store's `cosign.pub` in `stack/runner/store.pub` (and in the store repo's `ci/store.pub`), then rebuild the runner. A key that does not match makes the Store say "Store signature check failed" and stay empty.
- **Private registry:** if your registry refuses anonymous pulls, `./couchdogs store-token` saves a GitHub token with only `read:packages` in `data/runner/store-token`. Type it at the prompt; never put it on the command line or in `.env`. The runner picks it up within seconds.

The runner fetches the index at start and then every ten minutes, keeps the last good list when a fetch fails, and refuses an index older than the last one it accepted.

## The client app

The Couchdogs app is Moonlight plus a small patch series. Building it, its CI and its signing are in [client/README.md](https://github.com/citizenjc/couchdogs/blob/main/client/README.md).

## More

- [Architecture](architecture.md): the layers and what each container does.
- [Decisions](decisions/index.md): why things are the way they are, one record per choice.
- [Roadmap](roadmap.md), [Releasing](releasing.md), [Upstream](upstream.md).
