"""The installer: pulls a signed image, or builds one on the host.

"Installed" means the recipe's image is in Docker. A store app whose image
is published is pulled by digest only after cosign verified it and its
`couchdogs.source` label matched the signed index, then tagged
`couchdogs-<id>:local`; an app whose licence keeps its image off the registry
(`redistribute: false`) is built here from the folder the index carried
(ADR 0030). Installs run one at a time in a thread: a build is heavy on a
home server and the household is watching the TV on the same box.

Builds go through the host's own builder (`buildx --builder default`, the
docker driver, ADR 0020's 2026-11-21 amendment). Its layers land straight in
Docker's image store, where a docker-container builder had to pack the whole
image into a tarball that Docker then unpacked again: 138 s of a 169 s Plex
install. That driver cannot cap one build's memory, so a build is left to the
host's own limits; it still runs one at a time.

The default builder sees the host's local images, so the base is an ordinary
local image, `couchdogs-installer-base:local`, labelled `couchdogs.source`
with the base folder's hash. That label is what says the base is current, and
it is also what keeps the household's nightly prune of unlabelled images from
deleting it. The app takes it as the named context `couchdogs-base:local`.
After every install, good or bad, the builder's cache is trimmed to
INSTALL_CACHE default 10g: BuildKit's own GC is generous on a big disk, and
that disk is shared with every other service on the host. The first install
also removes what the old capped builder left behind, once, best effort.

A failed build leaves the previous image tagged and launchable: docker's
driver moves the tag only when the build succeeded. A successful update
removes the image the tag had before, which would otherwise stay as an
untagged image on the host's disk for ever; Docker refusing it (a container
still holds it) is logged and ignored. A rebuilt base removes the base it
replaced the same way. The last lines of the log stay for the shell's
Details, until the next request for that app.
"""
import os
import re
import shutil
import subprocess
import sys
import threading
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

import catalogue
import storeindex
from dockerapi import DockerError
from recipes import Recipe

DEFAULT_IMAGES_DIR = "/couchdogs/images"
DEFAULT_DOCKER_ROOT_MOUNT = "/couchdogs/docker-root"
DEFAULT_STATE_DIR = "/state"
DEFAULT_INSTALL_CACHE = "10g"
DEFAULT_CACHE_DIR = "/cache"  # the runner-cache volume: rebuildable state
DEFAULT_DOCKER_CONFIG = "docker"  # under CACHE_DIR
# The host's own builder. The docker driver writes straight into Docker's
# image store, so an install neither packs the image into a tarball nor
# unpacks it again (ADR 0020's amendment); any other driver pays that twice.
DEFAULT_BUILDER = "default"
# The base as a local image: the default builder sees the host's images, so
# the app's FROM resolves with no registry and no OCI layout on disk.
BASE_IMAGE = "couchdogs-installer-base:local"
# The capped builder this replaced. Its cache is several GB on the host's
# disk, which a docker-container builder cannot give back by itself.
OLD_BUILDER = "couchdogs-installer"
# What that builder's OCI layout left in the cache volume: the base, the
# half-swapped copy and the hash file. Nothing reads them any more.
OLD_CACHE_ENTRIES = ("base-oci", "base-oci.new", "base-oci.source")
BASE_CONTEXT = "couchdogs-base:local"  # the name the app Dockerfiles say in FROM
SOURCE_LABEL = "couchdogs.source"
GB = 1024**3
# Room to install into: with the host's default builder (the docker driver)
# the build's layers go straight into Docker's image store, so a build needs
# about one copy of the app; the reserve is what the rest of the disk needs on
# top, or a full disk breaks more than the store. Measured on the real host,
# 2026-11-28: updating Plex (3.4 GB) peaked about 1.5 GB above the starting
# disk use, not a second copy. A docker-container builder would still need
# two (its snapshots plus the loaded image), which is why this follows the
# builder in ADR 0020's amendment.
RESERVE = 5 * GB
BUILD_COPIES = 1
# A pull keeps one copy of the app: nothing is built on the host.
PULL_COPIES = 1
BUILD_TIMEOUT = 3600  # s per build; a stuck build must not hold the queue for ever
KEEP_LINES = 30
# HTTP status for the install endpoint (Task 3): the household sees the text.
DISK_CODE = 507
RECIPE_CODE = 400
# "#7 [3/9] RUN dnf install -y x", or "#12 [stage-1 2/5] COPY a b" for a
# named stage. Everything else buildx prints (DONE, CACHED, errors) has no
# step count and is only log.
PROGRESS_RE = re.compile(r"^#\d+ \[(?:\S+ )?(\d+)/(\d+)\] ?(.*)$")


def log(message: str):
    print(f"installer: {message}", file=sys.stderr, flush=True)


class InstallError(Exception):
    """A request the shell must refuse, with the HTTP status to answer with."""

    def __init__(self, message: str, code: int = RECIPE_CODE):
        super().__init__(message)
        self.message = message
        self.code = code


class _Failed(Exception):
    """An install step failed; `error` is the line the shell's card shows."""

    def __init__(self, reason: str, error: str):
        super().__init__(reason)
        self.reason = reason
        self.error = error


# A pulled image whose label is not the index's source is not the image the
# store signed off on: refused and removed, never tagged.
STORE_MISMATCH = "Store image does not match the index"


@dataclass(frozen=True)
class StoreApp:
    """A recipe plus what only the signed index knows about it (Task 5).

    `source` is the index's `couchdogs.source`: the label an installed image
    must carry. `pull_ref` is the index's digest-pinned image for an app the
    store publishes; the recipe's own `image` stays the launch name
    (`couchdogs-<id>:local`) and the pull is tagged with it. `build_folder`
    is where the index's build layer was extracted for a `redistribute: false`
    app. A plain Recipe still works for today's callers and means the
    recipe's own folder under IMAGES_DIR.
    """
    recipe: Recipe
    source: str = ""
    build_folder: Path | None = None
    pull_ref: str = ""


def _as_app(app: StoreApp | Recipe) -> StoreApp:
    return app if isinstance(app, StoreApp) else StoreApp(app)


def _is_pull(app: StoreApp) -> bool:
    """Whether the store installs this app by pulling its image.

    The index decides, not the recipe: a published app's recipe still names
    its launch image (`couchdogs-<id>:local`) and its `store.build` folder is
    only the name CI used. `redistribute: true` with an image means a pull.
    """
    return bool(app.pull_ref)


@dataclass
class _Entry:
    # waiting and installing are in flight; failed waits for the next request.
    state: str
    progress: dict | None = None
    error: str | None = None


def parse_progress(line: str) -> tuple[int, int, str] | None:
    """The step, the step count and the text of buildx's progress line."""
    match = PROGRESS_RE.match(line)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), match.group(3).strip()


def _whole_gb_up(size: int) -> int:
    return -(-size // GB)


def _whole_gb_down(size: int) -> int:
    return size // GB


class Installer:
    def __init__(self, env: Mapping[str, str], docker,
                 run: Callable[[list[str], Callable[[str], None]], int] | None = None,
                 statvfs=os.statvfs,
                 start: Callable[[Callable[[], None]], None] | None = None,
                 store: "storeindex.StoreIndex | None" = None):
        self.images_dir = Path(env.get("IMAGES_DIR") or DEFAULT_IMAGES_DIR)
        self.docker_root = env.get("DOCKER_ROOT_MOUNT") or DEFAULT_DOCKER_ROOT_MOUNT
        self.install_cache = env.get("INSTALL_CACHE") or DEFAULT_INSTALL_CACHE
        self.state_dir = Path(env.get("STATE_DIR") or DEFAULT_STATE_DIR)
        # Docker's client state is rebuildable, so it lives in the cache
        # volume, not in the household's data folder.
        self.cache_dir = Path(env.get("CACHE_DIR") or DEFAULT_CACHE_DIR)
        self.docker_config = env.get("DOCKER_CONFIG") or str(self.cache_dir / DEFAULT_DOCKER_CONFIG)
        self.docker = docker
        # The store's token, public key and cosign runner: a pull checks the
        # signature and the label before anything is tagged. Constructing it
        # touches no disk and no network, so a build-only runner pays nothing.
        self.store = store or storeindex.StoreIndex(env)
        self.run = run or self._subprocess_run
        self.statvfs = statvfs
        self._start = start or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self._lock = threading.Lock()
        self._queue: list[StoreApp] = []
        self._entries: dict[str, _Entry] = {}
        # Each installed image's real size (Docker's Size), noted by status()
        # from the inspect it already does, so the store shows it for free.
        self._sizes: dict[str, int] = {}
        # One worker at a time. A flag rather than the thread's life: a test
        # starts the worker synchronously, when is_alive() would say nothing.
        self._working = False
        # The old builder's cleanup runs once per runner, not once per install.
        self._cleaned_old_world = False

    def check(self, apps: list[StoreApp | Recipe]) -> None:
        """Raise the InstallError that request() would raise for any of these,
        with the disk check summed over the ones not yet queued. Nothing is
        queued: the wizard asks this before it changes anything.
        """
        need = 0
        titles = []
        for app in map(_as_app, apps):
            if self._install_ok(app):
                need += self._copies(app) * app.recipe.store.size
                titles.append(app.recipe.title)
        if need:
            self._disk_ok(need + RESERVE, " and ".join(titles))

    def _copies(self, app: StoreApp) -> int:
        # The docker driver writes a build's layers straight into the image
        # store (ADR 0020's amendment), so a build needs one copy, measured on
        # 2026-11-28; a pull keeps only the image too.
        return PULL_COPIES if _is_pull(app) else BUILD_COPIES

    def _check_build(self, app: StoreApp) -> str | None:
        store = app.recipe.store
        folder = (Path(app.build_folder) if app.build_folder is not None
                  else self.images_dir / store.build)
        return catalogue.check_folder(folder, app.recipe)

    def ready(self, app: StoreApp) -> str | None:
        """Why this app cannot be installed now, or None when it can.

        The store shows this as the failed card's line before anyone presses
        Install; request() raises the same text.
        """
        recipe = app.recipe
        store = recipe.store
        if store is None:
            return f"{recipe.id}: the recipe has no store block to install"
        if _is_pull(app):
            if not app.source:
                return f"{recipe.id}: the store did not say which image to expect"
            return None
        if store.build is None:
            return f"{recipe.id}: the recipe has no build folder to install"
        return self._check_build(app)

    def _install_ok(self, app: StoreApp) -> bool:
        """Raise when the app cannot be installed; False when it is queued."""
        problem = self.ready(app)
        if problem is not None:
            raise InstallError(problem, RECIPE_CODE)
        return not self._queued(app.recipe.id)

    def _disk_ok(self, need: int, title: str) -> None:
        stat = self.statvfs(self.docker_root)
        free = stat.f_bavail * stat.f_frsize
        if free < need:
            raise InstallError(
                f"not enough disk space: {title} needs about "
                f"{_whole_gb_up(need)} GB, {_whole_gb_down(free)} GB free",
                DISK_CODE)

    def request(self, app: StoreApp | Recipe) -> None:
        """Queue an install, or raise InstallError with the status to answer.

        Pressing Install twice (or on two screens at once) queues one install.
        """
        app = _as_app(app)
        recipe = app.recipe
        if not self._install_ok(app):
            # A second press is not an error, and it must not fail the disk
            # check either. It still kicks: a worker whose thread failed to
            # start left the queue behind.
            self._kick()
            return
        self._disk_ok(self._copies(app) * recipe.store.size + RESERVE, recipe.title)
        with self._lock:
            # Asked again under the lock: two screens can press at once.
            if not self._queued_locked(recipe.id):
                self._entries[recipe.id] = _Entry("waiting")
                self._queue.append(app)
        self._kick()

    def _queued(self, app_id: str) -> bool:
        with self._lock:
            return self._queued_locked(app_id)

    def _queued_locked(self, app_id: str) -> bool:
        # A failure waits for the next request to clear it; a waiting or
        # building app already has its build.
        entry = self._entries.get(app_id)
        return entry is not None and entry.state != "failed"

    def status(self, app: StoreApp | Recipe) -> tuple[str, dict | None, str | None]:
        """The store state of one app, its progress and why it failed."""
        app = _as_app(app)
        recipe = app.recipe
        with self._lock:
            entry = self._entries.get(recipe.id)
            if entry is not None and entry.state == "failed":
                return "failed", None, entry.error
            if entry is not None:
                return entry.state, entry.progress, None
        store = recipe.store
        image = self.docker.image_inspect(recipe.image)
        with self._lock:
            if image is not None and isinstance(image.get("Size"), int) and image["Size"] > 0:
                self._sizes[recipe.id] = image["Size"]
            else:
                self._sizes.pop(recipe.id, None)
        if image is None:
            return "install", None, None
        labels = (image.get("Config") or {}).get("Labels") or {}
        if store is None:
            return "installed", None, None
        if app.pull_ref:
            # A pulled app: the index's source is what CI stamped on the image
            # under couchdogs-<id>:local, so a new index entry offers an update.
            if not app.source:
                return "installed", None, None
            expected = app.source
        elif store.build is not None:
            expected = self._build_source(app.build_folder, store.build)
        else:
            # A digest-pinned recipe with no index entry: nothing to compare.
            return "installed", None, None
        return ("installed" if labels.get(SOURCE_LABEL) == expected else "update"), None, None

    def _build_source(self, build_folder: Path | None, build: str) -> str:
        """The label an app's build should have, computed here, not trusted."""
        if build_folder is None:
            return catalogue.source_hash(self.images_dir, build)
        # The store CI's scheme: the folder's name, not its path, so the cache
        # folder hashes as the app's folder did when CI built the image.
        return catalogue.hash_folders([(catalogue.BASE, self.images_dir / catalogue.BASE),
                                       (build, Path(build_folder))])

    def measured_size(self, app_id: str) -> int | None:
        """The image's size in bytes as of the last status() call, or None
        when it was not installed then (or Docker gave no size)."""
        with self._lock:
            return self._sizes.get(app_id)

    def busy(self, app_id: str) -> bool:
        """Queued or building: an app being installed cannot be removed."""
        with self._lock:
            entry = self._entries.get(app_id)
            return entry is not None and entry.state in ("waiting", "installing")

    def _kick(self):
        # Under the lock, so two requests cannot start two workers.
        with self._lock:
            if self._working or not self._queue:
                return
            self._working = True
        try:
            self._start(self._work)
        except Exception:
            # The flag would keep every later request from trying again.
            with self._lock:
                self._working = False
            raise

    def _work(self):
        while True:
            with self._lock:
                if not self._queue:
                    self._working = False
                    return
                app = self._queue.pop(0)
                recipe = app.recipe
                self._entries[recipe.id] = _Entry("installing")
            log(f"{recipe.id}: install started")
            try:
                self._install(app)
            except _Failed as e:
                with self._lock:
                    self._entries[recipe.id] = _Entry("failed", error=e.error)
                log(f"{recipe.id}: install failed: {e.reason}")
            # Anything else is a bug here; the queue must still move on.
            except Exception as e:  # noqa: BLE001
                with self._lock:
                    self._entries[recipe.id] = _Entry("failed", error=repr(e))
                log(f"{recipe.id}: install failed: {e!r}")
            else:
                with self._lock:
                    self._entries.pop(recipe.id, None)
                log(f"{recipe.id}: install finished")
            finally:
                # After every install, good or bad: a failed build can leave a
                # cache as big as a good one.
                self._prune()

    def _progress(self, app_id: str, progress: dict):
        with self._lock:
            entry = self._entries.get(app_id)
            if entry is not None and entry.state == "installing":
                entry.progress = progress

    def _install(self, app: StoreApp):
        # The two shapes of a store app: an image pulled by digest, or a build
        # from a folder the signed index carried (redistribute: false).
        if _is_pull(app):
            self._pull(app)
        else:
            self._build(app)

    def _build(self, app: StoreApp):
        recipe = app.recipe
        # request() refused a recipe without a build folder, so this is set.
        build = recipe.store.build
        folder = (Path(app.build_folder) if app.build_folder is not None
                  else self.images_dir / build)
        lines: deque[str] = deque(maxlen=KEEP_LINES)

        def reader(stage: str):
            def on_line(line: str):
                lines.append(line)
                progress = parse_progress(line)
                if progress is not None:
                    step, steps, text = progress
                    self._progress(recipe.id, {"stage": stage, "step": step,
                                               "steps": steps, "line": text})
            return on_line

        # Before buildx prints its first step line the stage is known but not
        # its length: the shell shows the stage name with an empty bar.
        self._progress(recipe.id, {"stage": "base", "step": 0, "steps": 0, "line": ""})
        # The old builder and its cache are not part of this build: their output
        # must not fill the log the shell shows when the build itself fails.
        self._forget_old_builder()
        source = catalogue.base_hash(self.images_dir)
        if not self._base_is_current(source):
            self._build_base(source, reader("base"), lines)

        self._progress(recipe.id, {"stage": "app", "step": 0, "steps": 0, "line": ""})
        # The image the tag points at before this build: after a good build the
        # tag moved, and nothing else would ever reclaim the old image.
        before = self._image_id(recipe.image)
        app_source = self._build_source(app.build_folder, build)
        code = self.run(["docker", "buildx", "build", "--builder", DEFAULT_BUILDER,
                         "--progress", "plain",
                         "-t", recipe.image,
                         "--label", f"{SOURCE_LABEL}={app_source}",
                         "--build-context", f"{BASE_CONTEXT}=docker-image://{BASE_IMAGE}",
                         str(folder)], reader("app"))
        if code != 0:
            self._fail(f"building {recipe.title}", code, lines)
        self._drop_previous(recipe.id, recipe.image, before)

    def _pull(self, app: StoreApp):
        """Verify, pull by digest, check the label, then tag (ADR 0030).

        Every step before the tag can fail without taking the app away: the
        old couchdogs-<id>:local is only replaced after the image has been
        verified, pulled and matched to the index's source.
        """
        recipe = app.recipe
        pull = app.pull_ref  # the digest the index names, never the recipe's name
        local = recipe.image  # couchdogs-<id>:local, what a launch starts
        token = self.store.token()  # None for the public store: pulled anonymously
        self._progress(recipe.id, {"stage": "pull", "step": 0, "steps": 0, "line": ""})
        try:
            storeindex.verify(pull, token, run=self.store.run, pubkey=self.store.pubkey)
        except storeindex.VerifyError as e:
            # Nothing is pulled and the old tag stays: no unverified fallback.
            raise _Failed("checking the image's signature", e.text) from None
        try:
            self.docker.pull(pull, auth=self._auth(pull, token) if token else None,
                             on_event=self._pull_progress(recipe.id))
        except DockerError as e:
            raise _Failed("pulling the image", str(e)) from None
        image = self.docker.image_inspect(pull)
        labels = ((image or {}).get("Config") or {}).get("Labels") or {}
        if labels.get(SOURCE_LABEL) != app.source:
            self._discard(recipe.id, pull)
            raise _Failed("checking the image against the index", STORE_MISMATCH)
        before = self._image_id(local)
        try:
            self.docker.tag(pull, local)
        except DockerError as e:
            self._discard(recipe.id, pull)
            raise _Failed("tagging the pulled image", str(e)) from None
        # The tag moved, so the image it named before has no name left and
        # nothing else would reclaim it (ADR 0020's rule for a build).
        self._drop_previous(recipe.id, local, before)

    def _pull_progress(self, app_id: str) -> Callable[[dict], None]:
        """The daemon's layer events as the card's bar, in bytes.

        Counting finished layers left the bar still for minutes: an app image
        is a few small layers and one of gigabytes (Plex: 2.4 GB of 3.4), so
        the small ones jumped it to 70% and the big one then downloaded and
        unpacked with nothing moving. Each layer's bytes now count twice, once
        downloaded and once unpacked, out of every layer's size. A layer's size
        is known only once its download starts, so the bar stays at 0 until
        every layer named so far has one or is already done; from then on the
        whole is fixed and the bar only goes forward. `step` and `steps` are
        per mille, the same shape a build reports, so the shell is unchanged.
        """
        seen: set[str] = set()
        done: set[str] = set()  # nothing left to count (pulled, or already here)
        fetched: set[str] = set()  # downloaded, not yet unpacked
        total: dict[str, int] = {}
        down: dict[str, int] = {}
        unpacked: dict[str, int] = {}

        def on_event(event: dict):
            layer, status = event.get("id"), event.get("status") or ""
            if isinstance(layer, str) and layer:
                seen.add(layer)
                detail = event.get("progressDetail") or {}
                size, current = detail.get("total"), detail.get("current")
                if isinstance(size, int) and size > 0:
                    total.setdefault(layer, size)
                if status == "Downloading" and isinstance(current, int):
                    down[layer] = current
                elif status == "Download complete":
                    fetched.add(layer)
                elif status == "Extracting" and isinstance(current, int):
                    fetched.add(layer)
                    unpacked[layer] = current
                elif status in ("Pull complete", "Already exists"):
                    done.add(layer)
            step = steps = 0
            if seen and all(l in done or l in fetched or l in total for l in seen):
                whole = sum(total.values())
                if whole:
                    moved = 0
                    for l, size in total.items():
                        if l in done:
                            moved += 2 * size
                        else:
                            got = size if l in fetched else min(down.get(l, 0), size)
                            moved += got + min(unpacked.get(l, 0), size)
                    step, steps = 1000 * moved // (2 * whole), 1000
            self._progress(app_id, {"stage": "pull", "step": step,
                                    "steps": steps, "line": status})

        return on_event

    @staticmethod
    def _auth(image: str, token: str) -> dict:
        """The Engine API login for a pulled image; any username works."""
        return {"username": "couchdogs", "password": token,
                "serveraddress": image.split("/", 1)[0]}

    def _discard(self, app_id: str, image: str):
        """Remove an image the store refused, so it does not sit on the disk.

        Never the image the app's tag already points at: an install that was
        refused must leave the working app launchable.
        """
        current = self._image_id(f"couchdogs-{app_id}:local")
        if current is not None and current == self._image_id(image):
            log(f"{app_id}: the refused image is the installed one; keeping it")
            return
        try:
            self.docker.remove_image(image)
            log(f"{app_id}: removed the refused image")
        except DockerError as e:
            log(f"{app_id}: keeping the refused image: {e}")

    def _build_base(self, source: str, on_line: Callable[[str], None], lines: deque[str]):
        """Build the base as a local image labelled with its folder's hash.

        The label goes on the same build that moves the tag, and Docker's
        driver moves a tag only when the build worked: a failed base build
        leaves the previous base image, and its label, exactly as they were.
        A good one removes the base it replaced: that image keeps its label,
        so the household's nightly prune of unlabelled images would keep it,
        untagged, for ever, one more copy on every base pin bump.
        """
        before = self._image_id(BASE_IMAGE)
        code = self.run(["docker", "buildx", "build", "--builder", DEFAULT_BUILDER,
                         "--progress", "plain",
                         "-t", BASE_IMAGE,
                         "--label", f"{SOURCE_LABEL}={source}",
                         str(self.images_dir / catalogue.BASE)], on_line)
        if code != 0:
            self._fail("building the base image", code, lines)
        self._drop_previous("base", BASE_IMAGE, before)

    def _image_id(self, image: str) -> str | None:
        """The local image's id, or None when it is not here (or unreadable)."""
        try:
            found = self.docker.image_inspect(image)
        except DockerError as e:
            # A daemon hiccup must not fail a build that has not started; the
            # old image then simply stays, and the next build tries again.
            log(f"{image}: cannot read the image before the build: {e}")
            return None
        return (found or {}).get("Id")

    def _drop_previous(self, app_id: str, image: str, before: str | None):
        """Remove the image the tag pointed at before a good build (I1a).

        An update moves the tag to the new image, so the old one loses
        its only name and no Remove on the TV could ever reach it. Docker
        refusing it (409: a container still holds it, 404: gone already) is
        logged and ignored: a build that worked must not fail on the cleanup.
        """
        if not before:
            return
        after = self._image_id(image)
        if after is None or after == before:
            # The build produced the same image (nothing changed) or the tag is
            # gone: either way there is nothing left over to remove.
            return
        try:
            self.docker.remove_image(before)
            log(f"{app_id}: removed the previous image {before}")
        except DockerError as e:
            log(f"{app_id}: keeping the previous image {before}: {e}")

    def _prune(self):
        """Trim the default builder's cache to INSTALL_CACHE (I1c).

        BuildKit's own GC is generous on a large disk, so the cache could hold
        tens of GB that the household's other services need. A prune that
        fails is logged and ignored: the install is already done. `--all`
        because without it BuildKit prunes only dangling records and the
        RUN/COPY layer cache, the bulk, would stay whatever the cap.
        """
        argv = ["docker", "buildx", "prune", "--builder", DEFAULT_BUILDER, "--force",
                "--all", "--keep-storage", self.install_cache]
        try:
            # Its output is not the build's: it must not reach the card.
            code = self.run(argv, lambda line: None)
        except Exception as e:  # noqa: BLE001
            log(f"trimming the builder's cache failed: {e!r}")
            return
        if code != 0:
            log(f"trimming the builder's cache: buildx exited {code}")

    def _base_is_current(self, source: str) -> bool:
        """Whether the base image is here and labelled with this hash.

        The label is the whole answer: it is written by the same build that
        moves the tag, and Docker's driver moves a tag only on success. A
        daemon hiccup is "not current" and builds the base again, which is far
        cheaper than an app build failing on a base that is not there.
        """
        try:
            image = self.docker.image_inspect(BASE_IMAGE)
        except DockerError as e:
            log(f"{BASE_IMAGE}: cannot read the base image: {e}")
            return False
        labels = ((image or {}).get("Config") or {}).get("Labels") or {}
        return labels.get(SOURCE_LABEL) == source

    def _forget_old_builder(self):
        """Remove what the capped builder left behind, once, best effort.

        A docker-container builder keeps a cache of its own (several GB on the
        host's disk) that nothing would ever reclaim once no install uses it,
        and the base's OCI layout is dead weight now too. Nothing here may
        fail an install, and no line of it belongs in the card's log, the same
        rule the prune follows.
        """
        if self._cleaned_old_world:
            return
        self._cleaned_old_world = True
        try:
            # Its exit code, not its output: a missing builder is the normal case.
            if self.run(["docker", "buildx", "inspect", OLD_BUILDER], lambda line: None) == 0:
                code = self.run(["docker", "buildx", "rm", OLD_BUILDER], lambda line: None)
                log(f"removed the old {OLD_BUILDER} builder" if code == 0 else
                    f"keeping the old {OLD_BUILDER} builder: buildx exited {code}")
            for name in OLD_CACHE_ENTRIES:
                self._remove_cache_entry(self.cache_dir / name)
        except Exception as e:  # noqa: BLE001
            log(f"cleaning up after the old builder failed: {e!r}")

    @staticmethod
    def _remove_cache_entry(path: Path):
        """Delete an old base OCI layout or its hash file, if it is still there."""
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
            log(f"removed the old {path.name} folder from the cache")
        elif path.exists():
            try:
                path.unlink()
                log(f"removed the old {path.name} file from the cache")
            except OSError as e:
                log(f"keeping the old {path}: {e}")

    def _fail(self, what: str, code: int, lines: deque[str]):
        reason = f"{what} failed with exit code {code}"
        raise _Failed(reason, "\n".join(lines) or reason)

    def _subprocess_run(self, argv: list[str], on_line: Callable[[str], None]) -> int:
        """Run buildx, one line at a time, and kill it after BUILD_TIMEOUT.

        Its own DOCKER_CONFIG keeps the builder's client state in the runner's
        state volume: the runner image's root is not written to.
        """
        config = Path(self.docker_config)
        config.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["DOCKER_CONFIG"] = str(config)
        # errors="replace": one undecodable byte in a build's output must not
        # end the reader, or buildx blocks on a full pipe until the kill.
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace",
                                bufsize=1, env=env)

        def tell(line: str):
            # Same reason: a callback that raises would stop the drain.
            try:
                on_line(line)
            except Exception:  # noqa: BLE001
                pass

        def read():
            for line in proc.stdout:
                tell(line.rstrip("\n"))

        # The reader is a thread so a build that stops printing cannot hold
        # the wait past the timeout.
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        try:
            try:
                # Per build, so a stuck step cannot hold the queue for ever.
                return proc.wait(timeout=BUILD_TIMEOUT)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                tell(f"killed after {BUILD_TIMEOUT} s")
                return -1
        finally:
            # The reader ends at end of output. Closing here also frees the fd
            # on the timeout path, where the pipe can still be open.
            reader.join(timeout=5)
            if proc.stdout is not None:
                proc.stdout.close()
