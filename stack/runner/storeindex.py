"""The store's index: fetch it, verify it, cache it, read it (ADR 0030).

The runner reads its apps from a cache that only a verified index can write.
Every failure (no network, a bad signature, an index that does not
validate, a hostile layer, a lower serial) leaves the cache exactly as it
was, and the household sees one of three fixed lines. There is no unverified
fallback: an empty cache means an empty store.

The artifact is one OCI index (`index.json`, `icons.tar.gz`, and a
`build-<id>.tar.gz` for apps whose image may not be published). Its layers
are named by the `org.opencontainers.image.title` annotation, which is what
`oras push` sets from the file name. The cache is built in `store.new` and
renamed into `store` in one step, so a half-written index is never visible.

The store's packages are public, so no token is needed: the index and the
images are pulled anonymously and the signature check is the same either way.
A token is only for a private store (a fork's): a `read:packages` PAT in
`store-token` beside the cache. It reaches the registry in a header and
cosign in a temporary DOCKER_CONFIG folder; it is never in argv, an
environment value or a log line.
"""
from __future__ import annotations

import base64
import getpass
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Mapping

import oci
import recipes

DEFAULT_STATE_DIR = "/state"
DEFAULT_PUBKEY = "/app/store.pub"
# ghcr.io/<owner>/couchdogs-store-index; compose sets it once the owner's repo
# exists (Task 8), so no owner name lives in this repo.
DEFAULT_INDEX = ""
INDEX_TAG = "latest"
INDEX_VERSION = 1
INDEX_TYPE = "application/vnd.couchdogs.store.index.v1"
TITLE = "org.opencontainers.image.title"
ICONS = "icons.tar.gz"
BUILD_RE = re.compile(r"^build-([a-z][a-z0-9-]*)\.tar\.gz$")
# A pull app's image is pinned by digest. It comes from the store repo's CI
# on ghcr.io; the host's end-to-end check also pins a throwaway registry on
# loopback, and only verify() ever accepts those (plain http there, signed by
# the test key). Any other registry is refused.
IMAGE_RE = re.compile(
    r"^(?:ghcr\.io/[a-z0-9][a-z0-9._/-]*"
    r"|(?:127\.0\.0\.1|localhost)(?::\d+)?/[a-z0-9][a-z0-9._/-]*)"
    r"@sha256:[0-9a-f]{64}$")
SOURCE_RE = re.compile(r"^[0-9a-f]{64}$")
REFRESH_SECONDS = 600
# A failed fetch gets one quick retry, then waits the normal ten minutes: a
# registry blip must not need someone to open the Store page.
RETRY_SECONDS = 60
VERIFY_TIMEOUT = 120  # s; cosign calls the registry a few times
# The store's own files: an index that asks for more than this is broken or
# hostile, and the runner's volume is shared with everything else.
MAX_EXTRACT = 512 * 1024 * 1024
MAX_MEMBERS = 20000

TOKEN_ERROR = "Store needs a token: run ./couchdogs store-token on the host"
UNREACHABLE = "Store not reachable, showing the last list"
SIGNATURE = "Store signature check failed"
# No index was ever configured: there is no last list to show, so saying one
# is being kept would be a lie.
NOT_SETUP = "Store not set up"


def log(message: str):
    print(f"store: {message}", file=sys.stderr, flush=True)


class VerifyError(Exception):
    """cosign refused, timed out or is not there, with the household text."""

    def __init__(self, text: str):
        super().__init__(text)
        self.text = text


class StoreError(Exception):
    """The index itself is not what the store's own rules allow."""


def verify(ref: str, token: str | None, run: Callable = subprocess.run,
           pubkey: str = DEFAULT_PUBKEY, config_root: str | None = None) -> None:
    """cosign verify a `host/repo@sha256:<digest>`, with the PAT if there is one.

    cosign reads the registry login from DOCKER_CONFIG, so the token goes in
    a 0600 config.json inside a 0700 folder of its own, removed in a finally:
    it is never an argument, and a failure cannot leave it on disk.
    """
    folder = Path(tempfile.mkdtemp(prefix="couchdogs-store-", dir=config_root))
    try:
        os.chmod(folder, 0o700)  # mkdtemp's mode, said out loud
        host = ref.split("/", 1)[0]
        auths = {}
        if token:
            auth = base64.b64encode(f"couchdogs:{token}".encode()).decode()
            auths[host] = {"auth": auth}
        config = folder / "config.json"
        fd = os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"auths": auths}, f)
        env = dict(os.environ, DOCKER_CONFIG=str(folder))
        argv = ["cosign", "verify", "--key", pubkey, "--insecure-ignore-tlog=true"]
        if oci.plain_http(host):
            # cosign speaks plain http only when told to, and only a loopback
            # registry (the host's e2e check) is ever plain: a real host stays
            # https, so this flag never reaches ghcr.io.
            argv.append("--allow-http-registry")
        argv.append(ref)
        try:
            result = run(argv, env=env, capture_output=True, text=True,
                         timeout=VERIFY_TIMEOUT)
        except (subprocess.TimeoutExpired, OSError):
            # cosign could not even reach the registry: that is the network's
            # answer, not a signature that failed.
            raise VerifyError(UNREACHABLE) from None
        if result.returncode != 0:
            raise VerifyError(SIGNATURE)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _layers(manifest: dict) -> dict[str, dict]:
    """Layer descriptors by their title annotation (the file name)."""
    if not isinstance(manifest, dict):
        raise StoreError("the manifest is not an object")
    layers = manifest.get("layers")
    if not isinstance(layers, list) or not layers:
        raise StoreError("the artifact has no layers")
    found: dict[str, dict] = {}
    for layer in layers:
        if not isinstance(layer, dict):
            raise StoreError("a layer is not an object")
        digest = layer.get("digest")
        size = layer.get("size")
        title = (layer.get("annotations") or {}).get(TITLE)
        if not isinstance(digest, str) or not oci.DIGEST_RE.match(digest):
            raise StoreError("a layer has no sha256 digest")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise StoreError(f"layer {title or digest!r} has no size")
        if not isinstance(title, str) or not title or "/" in title or title in (".", ".."):
            raise StoreError(f"layer {digest} has no usable title annotation")
        if title in found:
            raise StoreError(f"two layers are named {title!r}")
        found[title] = layer
    return found


def _app(app, seen: set[str], layers: dict[str, dict]) -> None:
    """The parts of one index entry the runner relies on."""
    if not isinstance(app, dict):
        raise StoreError("an app entry is not an object")
    app_id = app.get("id")
    if not isinstance(app_id, str) or not recipes.ID_RE.match(app_id):
        raise StoreError(f"app id {app_id!r} is not a store id")
    if app_id in seen:
        raise StoreError(f"app {app_id!r} is listed twice")
    seen.add(app_id)
    try:
        recipe = recipes._parse(app.get("recipe"))
    except recipes.RecipeError as e:
        raise StoreError(f"{app_id}: {e}") from None
    if recipe.id != app_id:
        raise StoreError(f"{app_id}: the recipe's id is {recipe.id!r}")
    icon = app.get("icon")
    if not isinstance(icon, str) or not icon or "/" in icon or "\\" in icon or icon in (".", ".."):
        raise StoreError(f"{app_id}: icon {icon!r} is not a file name")
    source = app.get("source")
    if not isinstance(source, str) or not SOURCE_RE.match(source):
        raise StoreError(f"{app_id}: source {source!r} is not a sha256 hex digest")
    if not isinstance(app.get("redistribute"), bool):
        raise StoreError(f"{app_id}: redistribute is not true or false")
    image, size = app.get("image"), app.get("size")
    if app["redistribute"]:
        if not isinstance(image, str) or not IMAGE_RE.match(image):
            raise StoreError(f"{app_id}: image {image!r} is not a digest-pinned ghcr.io image")
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise StoreError(f"{app_id}: size {size!r} is not a byte count")
    else:
        if image is not None or size is not None:
            raise StoreError(f"{app_id}: a built app has no image and no size")
        if f"build-{app_id}.tar.gz" not in layers:
            raise StoreError(f"{app_id}: the artifact has no build-{app_id}.tar.gz layer")


def _validate(index, layers: dict[str, dict]) -> list[dict]:
    if not isinstance(index, dict):
        raise StoreError("index.json is not an object")
    if index.get("version") != INDEX_VERSION:
        raise StoreError(f"index version {index.get('version')!r}, not {INDEX_VERSION}")
    serial = index.get("serial")
    if not isinstance(serial, int) or isinstance(serial, bool):
        raise StoreError(f"index serial {serial!r} is not a whole number")
    apps = index.get("apps")
    if not isinstance(apps, list):
        raise StoreError("index apps is not a list")
    seen: set[str] = set()
    for app in apps:
        _app(app, seen, layers)
    # Every build folder must belong to a listed app: a layer nothing reads
    # would only widen what a hostile artifact can make us extract.
    known = {f"build-{app['id']}.tar.gz" for app in apps if not app["redistribute"]}
    for title in layers:
        if BUILD_RE.match(title) and title not in known:
            raise StoreError(f"layer {title!r} belongs to no listed app")
    if ICONS not in layers:
        raise StoreError(f"the artifact has no {ICONS} layer")
    return apps


def _safe_extract(data: bytes, dest: Path, top: set[str]) -> int:
    """Unpack a layer, refusing anything that could land outside `dest`.

    Every member must start with one of `top` (an app id): the store's layers
    are `<id>/...`, and a member outside them is a layer that is not what its
    title says. The stream is read once, with the caps counted as it goes.
    """
    total = 0
    count = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar:
            count += 1
            if count > MAX_MEMBERS:
                raise StoreError(f"a layer holds over the {MAX_MEMBERS} member cap")
            name = member.name
            parts = Path(name).parts
            if (not parts or name.startswith("/") or Path(name).is_absolute()
                    or ".." in parts):
                raise StoreError(f"layer member {name!r} is outside the folder")
            if parts[0] not in top:
                raise StoreError(f"layer member {name!r} is outside its app's folder")
            if member.issym() or member.islnk():
                raise StoreError(f"layer member {name!r} is a link")
            if not (member.isdir() or member.isfile()):
                raise StoreError(f"layer member {name!r} is not a file or folder")
            total += member.size
            if total > MAX_EXTRACT:
                raise StoreError(f"a layer unpacks to over the {MAX_EXTRACT} cap")
            target = dest.joinpath(*parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(member)
            if source is None:
                raise StoreError(f"layer member {name!r} cannot be read")
            try:
                with open(target, "wb") as out:
                    shutil.copyfileobj(source, out, 1024 * 1024)
            finally:
                source.close()
    return total


class StoreIndex:
    def __init__(self, env: Mapping[str, str], run: Callable = subprocess.run,
                 registry: Callable | None = None, now: Callable[[], float] = time.monotonic,
                 config_root: str | None = None):
        self.state_dir = Path(env.get("STATE_DIR") or DEFAULT_STATE_DIR)
        self.store = self.state_dir / "store"
        self.store_old = self.state_dir / "store.old"
        self.serial_path = self.store / "serial"
        # The highest serial ever accepted, kept beside the cache so deleting
        # the cache cannot reopen the door to an older signed index. A cache
        # alone is not enough for rollback protection.
        self.high_serial_path = self.state_dir / "store-serial"
        self.token_path = self.state_dir / "store-token"
        self.pubkey = env.get("STORE_PUBKEY") or DEFAULT_PUBKEY
        self.index_image = (env.get("STORE_INDEX") or DEFAULT_INDEX).strip().strip("/")
        self.host, _, self.repo = self.index_image.partition("/")
        self.run = run
        self.registry = registry or (lambda host, repo, token: oci.Registry(host, repo, token))
        self.now = now
        self.config_root = config_root
        # One fetch at a time: the startup one, a Store page's and a retry can
        # all ask at once, and two would download and swap the same index.
        self._lock = threading.Lock()
        self._last_attempt: float | None = None
        self._next_attempt: float | None = None
        self._retrying = False
        self._error: str | None = None

    def token(self) -> str | None:
        try:
            token = self.token_path.read_text().strip()
        except (OSError, UnicodeDecodeError):
            return None
        return token or None

    def cached_serial(self) -> int:
        try:
            return int(self.serial_path.read_text().strip())
        except (OSError, ValueError):
            return 0

    def accepted_serial(self) -> int:
        """The highest serial accepted so far, cache or high-water file."""
        values = [self.cached_serial()]
        try:
            values.append(int(self.high_serial_path.read_text().strip()))
        except (OSError, ValueError):
            pass
        return max(values)

    def _remember_serial(self, serial: int) -> None:
        """Record the accepted serial in one atomic write.

        A temp file with a name of its own, then rename: two refreshes racing
        would still leave one whole serial, never half of one.
        """
        fd, temp = tempfile.mkstemp(prefix="store-serial.", dir=self.state_dir)
        try:
            with os.fdopen(fd, "w") as f:
                f.write(f"{serial}\n")
            os.replace(temp, self.high_serial_path)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise

    def _cached_apps(self) -> list:
        """The cached index's app entries, or an empty list when there is none."""
        try:
            index = json.loads((self.store / "index.json").read_text())
        except (OSError, ValueError):
            return []
        apps = index.get("apps") if isinstance(index, dict) else None
        return apps if isinstance(apps, list) else []

    def entries(self) -> dict[str, dict]:
        """The index's own entry per app id (source, size, image), from the cache.

        The runner needs the source to check a pulled image and to tell an
        installed app from one whose index moved on; load() gives the parts a
        recipe makes of the entry.
        """
        return {app["id"]: app for app in self._cached_apps()
                if isinstance(app, dict) and isinstance(app.get("id"), str)}

    def load(self) -> tuple[dict[str, recipes.Recipe], list[str], dict[str, Path],
                            dict[str, Path], str | None]:
        """Recipes, error lines, icon paths and build folders from the cache."""
        found: dict[str, recipes.Recipe] = {}
        errors: list[str] = []
        icons: dict[str, Path] = {}
        builds: dict[str, Path] = {}
        apps = self._cached_apps()
        if not apps:
            return found, errors, icons, builds, self._error
        for app in apps:
            # The cache was written by refresh(), so a broken entry means the
            # disk changed under us: skip that app, never the whole store.
            if not isinstance(app, dict) or not isinstance(app.get("id"), str):
                continue
            app_id = app["id"]
            try:
                recipe = recipes._parse(app.get("recipe"))
            except recipes.RecipeError as e:
                errors.append(f"{app_id}: {e}")
                continue
            if recipe.id != app_id:
                errors.append(f"{app_id}: the recipe's id is {recipe.id!r}")
                continue
            found[app_id] = recipe
            icon = app.get("icon")
            if isinstance(icon, str) and icon and "/" not in icon and icon != "..":
                icons[app_id] = self.store / "icons" / app_id / icon
            if app.get("redistribute") is False:
                builds[app_id] = self.store / "build" / app_id
        return found, errors, icons, builds, self._error

    def error(self) -> str | None:
        return self._error

    def offline_error(self) -> str | None:
        """The line for a fetch that cannot even start (no index).

        Local and cheap, so a page can say it at once instead of waiting for
        the background fetch to reach the same conclusion.
        """
        if not self.repo:
            return NOT_SETUP
        return None

    def refresh(self, force: bool = False) -> str | None:
        """Fetch and swap in a verified index; the household text or None.

        At most once per REFRESH_SECONDS unless forced, and never waits: a
        fetch already running (the startup one included) means this call
        answers at once with what the cache says. A request path asks
        start_refresh() instead, so even a free slot never blocks it.
        """
        now = self.now()
        if not self._due(now, force):
            return self._error
        if not self._lock.acquire(blocking=False):
            return self._error  # one is in flight: the cache is what we have
        try:
            self._last_attempt = now
            self._refresh()
        finally:
            self._retry_soon(now)
            self._lock.release()
        return self._error

    def _due(self, now: float, force: bool) -> bool:
        if force:
            return True
        # A token saved after a private store refused us (./couchdogs
        # store-token) is used at once: the retry loop sees it within seconds
        # instead of ten minutes.
        if self._error == TOKEN_ERROR and self.token() is not None:
            return True
        if self._next_attempt is not None:
            return now >= self._next_attempt
        return self._last_attempt is None or now - self._last_attempt >= REFRESH_SECONDS

    def _retry_soon(self, now: float) -> None:
        """After a failure: one retry in a minute, then the normal ten."""
        if self._error is None:
            self._retrying = False
            self._next_attempt = None
            return
        self._next_attempt = now + (REFRESH_SECONDS if self._retrying else RETRY_SECONDS)
        self._retrying = True

    def start_refresh(self, force: bool = False) -> bool:
        """Start a due fetch on its own daemon thread; never blocks the caller.

        The TV must never wait on the internet: a Store page draws the cache
        now and asks here, and the runner's start uses this too. One fetch at
        a time, because refresh() takes the same lock.
        """
        if not self._due(self.now(), force):
            return False
        if self._lock.locked():
            return False
        threading.Thread(target=self.refresh, args=(force,), daemon=True,
                         name="store-refresh").start()
        return True

    def retry_forever(self, stop: threading.Event, every: float = 15.0) -> None:
        """Keep the store fresh by itself: due after ten minutes, or a minute
        after a failed fetch. Nobody has to open the Store for a retry."""
        while not stop.wait(every):
            if self._lock.locked() or not self._due(self.now(), False):
                continue
            try:
                self.refresh()
            except Exception as e:  # noqa: BLE001  the loop must never end
                log(f"store: a retry failed ({e.__class__.__name__})")

    def _refresh(self) -> None:
        token = self.token()
        if not self.repo:
            self._error = NOT_SETUP
            log("STORE_INDEX is not set, so there is no index to fetch")
            return
        try:
            self._fetch(token)
        except VerifyError as e:
            self._error = e.text
            log("the index did not verify" if e.text == SIGNATURE
                else "cosign could not reach the registry")
        except oci.DigestError as e:
            self._error = SIGNATURE
            log(f"refused the index: {e}")
        except StoreError as e:
            self._error = SIGNATURE
            log(f"refused the index: {e}")
        except oci.RefusedError as e:
            # A public store never refuses an anonymous pull; a private one
            # does, and then the line that helps is the one about the token.
            self._error = TOKEN_ERROR if token is None else UNREACHABLE
            log(f"the registry refused the index: {e}"
                + ("; a private store needs ./couchdogs store-token" if token is None else ""))
        except oci.RegistryError as e:
            self._error = UNREACHABLE
            log(f"could not fetch the index: {e}")
        except (OSError, ValueError) as e:
            self._error = SIGNATURE
            log(f"the cache could not be written or read ({e.__class__.__name__})")
        except Exception as e:  # noqa: BLE001  a bug must not leave the store silent
            self._error = SIGNATURE
            log(f"the store fetch failed unexpectedly ({e.__class__.__name__})")
        else:
            self._error = None

    def _blob(self, registry, layer: dict) -> bytes:
        data = registry.blob(layer["digest"])
        if len(data) != layer["size"]:
            raise StoreError(f"layer {layer['digest']} is {len(data)} bytes, "
                             f"not the {layer['size']} the manifest says")
        return data

    def _fetch(self, token: str | None) -> None:
        registry = self.registry(self.host, self.repo, token)
        digest, raw, _media = registry.manifest(INDEX_TAG)
        # Verify the digest of the bytes just read. The tag is never used
        # again: a tag that moves between fetch and verify would otherwise
        # let a signature cover one index and the runner read another.
        verify(f"{self.host}/{self.repo}@{digest}", token, run=self.run,
               pubkey=self.pubkey, config_root=self.config_root)
        try:
            manifest = json.loads(raw)
        except ValueError:
            raise StoreError("the manifest is not JSON") from None
        if not isinstance(manifest, dict):
            raise StoreError("the manifest is not an object")
        if manifest.get("artifactType") != INDEX_TYPE:
            raise StoreError(f"the artifact type is {manifest.get('artifactType')!r}, not the store index")
        layers = _layers(manifest)
        if "index.json" not in layers:
            raise StoreError("the artifact has no index.json layer")
        index_raw = self._blob(registry, layers["index.json"])
        try:
            index = json.loads(index_raw)
        except ValueError:
            raise StoreError("index.json is not JSON") from None
        apps = _validate(index, layers)
        serial = self.accepted_serial()
        if index["serial"] < serial:
            raise StoreError(f"serial {index['serial']} is lower than the cached {serial}")
        icons = self._blob(registry, layers[ICONS])
        builds = {app["id"]: self._blob(registry, layers[f"build-{app['id']}.tar.gz"])
                  for app in apps if not app["redistribute"]}

        # From here on the cache is written, but only in a staging folder of
        # its own: the swap at the end is the single step the household sees,
        # and a second fetch (there cannot be one: the lock) or a crash cannot
        # find half of an older one there.
        stage = self._stage()
        try:
            # Layers are <id>/... (the store's own contract): an icon or a
            # build folder outside an app of this index is refused, not laid
            # down loosely.
            _safe_extract(icons, stage / "icons", top={app["id"] for app in apps})
            for app_id, data in builds.items():
                _safe_extract(data, stage / "build", top={app_id})
            for app in apps:
                if not app["redistribute"]:
                    folder = stage / "build" / app["id"]
                    if not folder.is_dir():
                        raise StoreError(f"{app['id']}: the build layer has no folder")
            (stage / "index.json").write_bytes(index_raw)
            (stage / "serial").write_text(f"{index['serial']}\n")
        except BaseException:
            shutil.rmtree(stage, ignore_errors=True)
            raise
        self._swap(stage)
        try:
            self._remember_serial(index["serial"])
        except OSError as e:
            # The new index is in place, so the store keeps working; the
            # cache's own serial still guards until the next accepted index.
            log(f"could not record the serial ({e.__class__.__name__})")

    def _stage(self) -> Path:
        """A staging folder beside the cache, with a name of its own."""
        self.state_dir.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix="store.", dir=self.state_dir))

    def _swap(self, stage: Path) -> None:
        """The staging folder becomes store, with the old one dropped after."""
        if self.store_old.exists():
            shutil.rmtree(self.store_old)
        if self.store.exists():
            self.store.rename(self.store_old)
        try:
            stage.rename(self.store)
        except OSError:
            # Put the last good index back rather than leave an empty store.
            if self.store_old.exists() and not self.store.exists():
                self.store_old.rename(self.store)
            raise
        shutil.rmtree(self.store_old, ignore_errors=True)


def save_token(state_dir: Path, token: str) -> Path:
    """Write the store token, 0600, one line, atomically; never echo it.

    It is read from stdin by `./couchdogs store-token`, never from an
    argument, so it stays out of a shell history and a process list.
    """
    token = token.strip()
    if not token or any(c.isspace() for c in token):
        raise ValueError("the token must be one line without spaces")
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".store-token.", dir=state_dir)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(token + "\n")
        os.chmod(temp, 0o600)  # mkstemp's mode, said out loud
        os.replace(temp, state_dir / "store-token")
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    return state_dir / "store-token"


def main(argv: list[str] | None = None) -> int:
    """`python /app/storeindex.py token`, run inside the runner container."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args != ["token"]:
        print("usage: storeindex.py token   (the token is read from stdin)", file=sys.stderr)
        return 2
    if sys.stdin.isatty():
        # Typed at a terminal: getpass reads without echoing it.
        token = getpass.getpass("Store token: ")
    else:
        # Piped in (or `-T`): one line only, so a stray paste after the
        # newline is not part of the token.
        token = sys.stdin.readline()
    try:
        path = save_token(Path(os.environ.get("STATE_DIR") or DEFAULT_STATE_DIR), token)
    except (OSError, ValueError) as e:
        print(f"store-token: {e}", file=sys.stderr)
        return 1
    print(f"store-token: saved to {path}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
