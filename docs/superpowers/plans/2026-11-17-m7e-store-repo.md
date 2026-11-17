# M7 step e: the store from a signed companion repo, Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Apps (recipes, image folders, icons) live in a private repo `couchdogs-store`; its CI builds, pushes and signs each app image and a signed index; the runner installs by verified pull, and builds on the host only apps marked `redistribute: false` (Plex, Steam) from build folders carried in the signed index.

**Owner's words:** "PRs reviewed and merged, CI builds, Couchdogs pulls"; moving the existing apps to that repo approved; "keep it private for now". Product goal: "set once and use everywhere".

**Architecture:** ADR 0030. Couchdogs keeps the base image, the recipe parser and the runner. The store repo vendors the base folder and the parser at a pinned Couchdogs commit, so CI checks recipes with the runner's own rules and computes the same `couchdogs.source` label the runner compares. The index is one OCI artifact (`index.json` + icons + `redistribute: false` build folders); the runner fetches it with a small stdlib registry client, verifies it with cosign, caches it in `DATA_DIR/runner/store/`, and reads recipes from that cache only.

**Tech Stack:** Python 3 stdlib + PyYAML (runner, CI scripts), cosign (verify in the runner, sign in CI), oras (CI push of the index), GitHub Actions, GHCR.

## Global Constraints

- Store repo layout: `apps/<id>/recipe.yaml`, `apps/<id>/image/` (Dockerfile + files, what `stack/images/<id>/` holds today), `apps/<id>/<icon file>` (recipe `icon:` is that file's name), `apps/<id>/tests/` (optional, pytest), `vendor/` (`base/`, `recipes.py`, `sizes.py`, `catalogue.py`, `SOURCES` with one `sha256  path` line per file), `BASE_REF` (the Couchdogs commit `vendor/` came from), `ci/`, `.github/workflows/build.yml`.
- Image names: `ghcr.io/<owner>/couchdogs-app-<id>` (the `-app-` keeps them apart from the core images `couchdogs-<name>`). Index: `ghcr.io/<owner>/couchdogs-store-index`, tag `latest`, artifact type `application/vnd.couchdogs.store.index.v1`.
- `index.json`: `{"version": 1, "serial": <int, GitHub run number>, "base_ref": "<commit>", "apps": [{"id", "recipe": {<parsed recipe YAML>}, "icon": "<file>", "redistribute": true|false, "source": "<hex sha256>", "image": "ghcr.io/...@sha256:<64 hex>" | null, "size": <bytes> | null}]}`. `image` and `size` are null exactly when `redistribute` is false; then the build folder is the artifact layer `build-<id>.tar.gz`. Icons are layer `icons.tar.gz` (`<id>/<file>`).
- Source label: `couchdogs.source` = `catalogue.hash_folders([("base", base_dir), (id, image_dir)])`, the existing scheme (`<name>/<rel>\0<bytes>\0`, sorted). CI labels every pushed image with it; the runner compares it with the index's `source` (pull apps) or with its own hash of its base + the cached build folder (`redistribute: false`).
- Signing: cosign key pair, CI secrets `COSIGN_PRIVATE_KEY`, `COSIGN_PASSWORD`. Cosign v3.1.4 (`cosign-linux-amd64` sha256 `424e2c97d0b45fd7a6b608a87f090f35633f4c23ece5f092d48bba11aaf4bbfa`), pinned in both places. Checked offline 2026-11-17 with `sign-blob`/`verify-blob`: v3 refuses `--tlog-upload=false`; no transparency log means a signing config with no services, made by `cosign signing-config create --out none.json` (gives `{"mediaType":"application/vnd.dev.sigstore.signingconfig.v0.2+json","rekorTlogConfig":{},"tsaConfig":{}}`), then `cosign sign --yes --key <key> --signing-config none.json <ref@digest>`; verify is `cosign verify --key store.pub --insecure-ignore-tlog=true <ref@digest>` (prints a warning, exits 0; a tampered payload exits non-zero). Task 3's host test (2026-11-17, registry:2, oras 1.3.6) found the image form: v3 stores the signature under the referrers tag fallback `sha256-<hex>` in the same repository (registry:2 has no referrers API), so a `read:packages` token reads it; signed, unsigned, other-key, lower-serial, `..` member and deleted-cache cases all behaved as specified.
- Policy (CI lint, also `recipes.policy_errors(recipe) -> list[str]` in Couchdogs): `security` entries require `security.why` (text); recipes never name the Docker socket, host network or host PID (the parser already has no keys for them; the lint fails on any unknown key, as the parser does).
- Token: `DATA_DIR/runner/store-token`, mode 600, one line; `./couchdogs store-token` reads it from stdin (never an argument), writes it atomically. Never logged, never in an API body, never in argv. Registry auth goes to the Engine API as `X-Registry-Auth` and to cosign through a temporary `DOCKER_CONFIG` folder (0700, file 0600) removed in a `finally`.
- Runner store cache: `DATA_DIR/runner/store/` holding `index.json`, `serial`, `icons/<id>/<file>`, `build/<id>/` (extracted only from a verified artifact, members checked: no absolute paths, no `..`, no links out, regular files and folders only). A new index is written to `store.new/` and renamed into place.
- Refresh: at runner start and when a Store page asks, at most once per 10 min; a fetch runs on its own thread and no request waits for it, one at a time; a failed fetch is retried after 1 min and then every 10; an index with a lower serial than `serial` is refused and logged; a failed fetch keeps the cache.
- Errors the household sees (exact): `Store signature check failed`, `Store needs a token: run ./couchdogs store-token on the host`, `Store not reachable, showing the last list` (network, cosign, or a missing image), `Store not set up` (no `STORE_INDEX`; no last list exists, so the other text would lie).
- Disk rule: a pull needs size + 5 GiB free (one copy); a build keeps 2 x size + 5 GiB (ADR 0020).
- No unverified fallback anywhere. No Wolf. Every container keeps a memory limit. Bash shellcheck-clean. Docs move with code. No em dashes.
- Full suite: `cd stack && TMPDIR=/home/paseo/.tmp timeout 900 uv run --no-project --with pytest --with pyyaml python -m pytest -q tests`.

## Review Focus

- A tag moved between fetch and verify: the runner verifies and then uses the digest it fetched, never the tag again (Task 3).
- A blob whose bytes do not match its digest, a tar member with `..` or a symlink, an index with a lower serial: refused, cache untouched (Task 3).
- The token never reaches a log line, argv, an API body or a file outside `store-token` and the temporary config (Tasks 3, 4, 5).
- The host's installed images (Plex, Steam built here, YouTube built here) show `installed`, not `update`, when the store repo's files equal today's (Tasks 1, 6).
- A failed verify or pull leaves the old image tagged and launchable (Task 4).

---

### Task 1: Couchdogs: shared hashing, `redistribute`, `security.why`, policy

**Files:** `stack/runner/catalogue.py`, `stack/runner/recipes.py`, `stack/tests/test_catalogue.py`, `stack/tests/test_recipes.py`.

- [ ] Tests first: `hash_folders([("base", a), ("plex", b)])` equals today's `source_hash(images_dir, "plex")` for the same files (the host's labels must stay valid); `store.redistribute` defaults true, false parses, anything else is a `RecipeError`; `security.why` is text; `policy_errors` names a recipe with `security` and no `why`.
- [ ] Implement; `source_hash` and `base_hash` become thin wrappers over `hash_folders`. Add `why:` lines to plex, steam and jellyfin from their existing comments; `redistribute: false` to plex and steam.
- [ ] Full suite green. Commit `recipes: redistribute and a why for loosened sandboxes, hashing by named folders, so a store repo can check and label apps the runner's way`.

### Task 2: The store repo, built locally (not pushed)

**Where:** `~/.tmp/couchdogs/store-repo/` (git init, branch `main`). Nothing leaves this machine until the owner's repo exists (Task 8).

- [ ] `ci/sync-vendor.sh <couchdogs checkout> <commit>`: copies `stack/images/base`, `stack/runner/{recipes,sizes,catalogue}.py` into `vendor/`, writes `SOURCES` and `BASE_REF`. `ci/check_vendor.py` fails when a `vendor/` file differs from `SOURCES`.
- [ ] Move the five apps from Couchdogs at Task 1's commit: `stack/recipes/<id>.yaml` -> `apps/<id>/recipe.yaml` (`icon:` becomes the file name), `stack/images/<id>/` -> `apps/<id>/image/`, `stack/shell/web/icons/<id>.*` -> `apps/<id>/`, `stack/tests/test_steam_keep_bp.py` and the ES-DE parts of `test_hook.py` -> `apps/<id>/tests/`. Commit message names the Couchdogs commit (credit and origin, ADR 0011).
- [ ] `ci/lint.py`: parses every recipe with `vendor/recipes.py`, runs `policy_errors`, checks the folder name equals `id` and the icon exists. Tests in `ci/tests/` (bad key, missing why, wrong folder).
- [ ] `ci/index.py`: given the built digests and sizes (JSON from the workflow), the previous index (or none) and the tree, writes `index.json`, `icons.tar.gz`, `build-<id>.tar.gz` (sorted members, mtime 0, uid/gid 0, so equal trees give equal bytes). Apps whose `source` equals the previous index's keep its `image` and `size` (no rebuild). Tests.
- [ ] `.github/workflows/build.yml` (actions pinned by sha, as `images.yml`): on push to main and on PRs (PRs lint, test and build without pushing). Jobs: `check` (check_vendor, lint, pytest) -> `plan` (fetch previous index with oras, list apps whose source changed) -> `build` matrix (base from `vendor/base` as named context `couchdogs-base:local`, label `couchdogs.source`, push by digest, `cosign sign --key`, record digest and `docker image inspect` size) -> `index` (index.py, `oras push` with the artifact type, `cosign sign` the index manifest digest). `permissions: packages: write` only where pushing.
- [ ] README: what the repo is, how to add an app (PR with recipe, image folder, icon, a `why` for any loosened sandbox), credits carried over from Couchdogs' README for these apps.

### Task 3: Runner: registry client, verify, index cache

**Files:** create `stack/runner/oci.py`, `stack/runner/storeindex.py`, `stack/runner/store.pub` (placeholder until Task 8; tests use their own key); modify `stack/runner/Dockerfile` (cosign, pinned sha256); tests `test_oci.py`, `test_storeindex.py`.

- [ ] `oci.Registry(host, repo, token)`: bearer token from `https://<host>/token?service=<host>&scope=repository:<repo>:pull` (Basic with the PAT; anonymous when no token, for a public repo later), `manifest(ref) -> (digest, bytes)` (digest computed from the bytes; must equal the registry's when `ref` is a digest), `blob(digest) -> bytes` (sha256 checked, size cap 64 MiB). urllib only, timeouts on every call. Tests with a fake HTTP opener: digest mismatch, 401, cap.
- [ ] `storeindex.verify(ref_with_digest, token)`: runs `cosign verify --key store.pub ...` with the temporary `DOCKER_CONFIG`; any non-zero exit is "Store signature check failed". Test: argv contains no token, the config folder is gone after success and after failure.
- [ ] `storeindex.refresh()`: manifest by tag, verify by digest, fetch `index.json` and the layers named in that manifest, validate (`version` 1, each recipe through `recipes._parse`, `image` digest-pinned for pull apps, serial not lower), safe-extract, swap into the cache. `load()` gives recipes, icons and build folders from the cache. Tests cover every Review Focus item for this task.
- [ ] Host check before Task 8, no TV impact: `~/.tmp/couchdogs/store/st-e2e.sh` (DRY=1 default) starts a throwaway `registry:2` on 127.0.0.1 (capped), signs a test index and image with a throwaway key, runs the runner image's `storeindex.refresh` and a pull against it. Removes everything after.

### Task 4: Runner: install by pull, build from the cached folder

**Files:** `stack/runner/install.py`, `stack/runner/dockerapi.py` (`pull(image, auth)` streaming progress), `stack/runner/catalogue.py` (callers), tests.

- [ ] Pull apps: disk rule size + 5 GiB; verify the image digest with cosign, pull `repo@sha256` through the Engine API with `X-Registry-Auth`, check the pulled image's label equals the index `source`, tag `couchdogs-<id>:local`, drop the previous image (ADR 0020 rule). Progress: `{"stage": "pull", "step": layers done, "steps": layers}`.
- [ ] `redistribute: false` apps: today's buildx path with the build folder from the cache instead of `IMAGES_DIR/<id>`; base still from `IMAGES_DIR/base`.
- [ ] States unchanged (`install`, `installed`, `update`, `waiting`, `installing`, `failed`). Tests: verify failure keeps the old image, label mismatch fails, a queued pull and a queued build run one at a time.

### Task 5: Runner API, shell, LAN page, CLI

- [ ] Runner loads recipes from `storeindex.load()` only (`RECIPES_DIR` gone); `GET /store` entries gain `uses` (plain lines from the recipe, ADR 0030's table, `why` text for loosened sandboxes) and `store_error` (one of the three exact texts, or null); `GET /store/icon/<id>` serves the cached icon (content type from the extension). Home tiles use it.
- [ ] Shell and LAN page: details card "This app can use" list; the store shows `store_error` as a card line; icons from the new path.
- [ ] `./couchdogs store-token` (stdin, 600, atomic) with a test in `test_setup.py`'s style; `docs/host-setup.md` gets the step.
- [ ] Wizard (M7c) reads the same catalogue; with an empty store it says "Store needs a token" instead of listing nothing.

### Task 6: Remove apps from Couchdogs

- [ ] Delete `stack/recipes/`, `stack/images/{es-de,jellyfin,plex,steam,vacuumtube}`, the app icons, their `compose.build.yml` entries, the moved tests; tests that used real recipes use fixtures under `stack/tests/fixtures/`. Runner Dockerfile stops copying `recipes`; keeps `images` (base, screen, viewer).
- [ ] Docs in the same commit: `architecture.md`, `roadmap.md` (M7e status), `stack/images/README.md`, ADR 0020's note, README credits pointing at the store repo.
- [ ] Full suite green, host-detail grep clean.

### Task 7: Review

- [ ] Opus review of Couchdogs `main..m7e` and of the store repo against this plan, the Review Focus and ADR 0030; fix, re-run the suite.

### Task 8: Owner steps, first CI run, rollout (needs the owner)

1. Owner: create the private repo `couchdogs-store` on GitHub (empty).
2. Owner, on their own machine: `cosign generate-key-pair`; `gh secret set COSIGN_PRIVATE_KEY -R <owner>/couchdogs-store < cosign.key`; `gh secret set COSIGN_PASSWORD -R <owner>/couchdogs-store`; send `cosign.pub` (public) for `stack/runner/store.pub`. The private key never passes through Claude.
3. Owner: a classic token with only `read:packages`; on the host `./couchdogs store-token` and paste it.
4. Claude: push the store repo, watch the first run, check `cosign verify` on one image and the index from the Paseo container with the public key.
5. Claude: roll out runner + web + TV shell with the usual script (build with `couchdogs-builder`, rollback tags `:before-store`, refuses while an app runs); check Plex, Steam and YouTube stay `installed`, then one pull install of an app not on the host (Jellyfin). Record in `AGENTS.local.md`; TV-only checks in `local/tv-checks.md`.
