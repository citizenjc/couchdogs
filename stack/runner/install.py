"""The installer: builds an app's image on the host for the Store.

"Installed" means the recipe's image is in Docker, so installing is one
build and updating is the same build with a new source label. Builds run one
at a time in a thread, because a build is heavy on a home server and the
household is watching the TV on the same box.

The builder is ours and capped: a `docker-container` buildx builder with its
own memory limit (INSTALL_MEM, default 4g) and low CPU shares. A builder
that is not there is made on first use; its cache is why the second build of
an app is quick.

A docker-container builder cannot see the host's local images, so the base
goes out as an OCI layout in the runner's state volume and the app takes it
as a named build context (`couchdogs-base:local`). The base is rebuilt only
when its folder changed, which `base-oci.source` records.

A failed build leaves the previous image tagged and launchable: `--load`
moves the tag only when the build succeeded. The last lines of the log stay
for the shell's Details, until the next request for that app.
"""
import os
import re
import subprocess
import sys
import threading
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

import catalogue
from recipes import Recipe

DEFAULT_IMAGES_DIR = "/couchdogs/images"
DEFAULT_DOCKER_ROOT_MOUNT = "/couchdogs/docker-root"
DEFAULT_STATE_DIR = "/state"
DEFAULT_INSTALL_MEM = "4g"
DEFAULT_DOCKER_CONFIG = "docker"  # under STATE_DIR
BUILDER = "couchdogs-installer"
CPU_SHARES = "256"
BASE_CONTEXT = "couchdogs-base:local"
SOURCE_LABEL = "couchdogs.source"
GB = 1024**3
# Room to install into: the app needs its size and Docker needs the rest for
# the build and the layer it loads, or a full disk breaks more than the store.
RESERVE = 5 * GB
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
    """A build step failed; the log lines are what the shell shows."""

    def __init__(self, reason: str, error: str):
        super().__init__(reason)
        self.reason = reason
        self.error = error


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
                 start: Callable[[Callable[[], None]], None] | None = None):
        self.images_dir = Path(env.get("IMAGES_DIR") or DEFAULT_IMAGES_DIR)
        self.docker_root = env.get("DOCKER_ROOT_MOUNT") or DEFAULT_DOCKER_ROOT_MOUNT
        self.install_mem = env.get("INSTALL_MEM") or DEFAULT_INSTALL_MEM
        self.state_dir = Path(env.get("STATE_DIR") or DEFAULT_STATE_DIR)
        self.base_oci = self.state_dir / "base-oci"
        self.base_source = self.state_dir / "base-oci.source"
        self.docker_config = env.get("DOCKER_CONFIG") or str(self.state_dir / DEFAULT_DOCKER_CONFIG)
        self.docker = docker
        self.run = run or self._subprocess_run
        self.statvfs = statvfs
        self._start = start or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self._lock = threading.Lock()
        self._queue: list[Recipe] = []
        self._entries: dict[str, _Entry] = {}
        # One worker at a time. A flag rather than the thread's life: a test
        # starts the worker synchronously, when is_alive() would say nothing.
        self._working = False

    def request(self, recipe: Recipe) -> None:
        """Queue a build, or raise InstallError with the status to answer.

        Pressing Install twice (or on two screens at once) queues one build.
        """
        store = recipe.store
        if store is None or store.build is None:
            raise InstallError(f"{recipe.id}: the recipe has no build folder to install",
                               RECIPE_CODE)
        error = catalogue.check_build(self.images_dir, recipe)
        if error is not None:
            raise InstallError(error, RECIPE_CODE)
        if self._queued(recipe.id):
            # A second press is not an error, and it must not fail the disk
            # check either. It still kicks: a worker whose thread failed to
            # start left the queue behind.
            self._kick()
            return
        stat = self.statvfs(self.docker_root)
        free = stat.f_bavail * stat.f_frsize
        if free < store.size + RESERVE:
            raise InstallError(
                f"not enough disk space: {recipe.title} needs about "
                f"{_whole_gb_up(store.size)} GB, {_whole_gb_down(free)} GB free",
                DISK_CODE)
        with self._lock:
            # Asked again under the lock: two screens can press at once.
            if not self._queued_locked(recipe.id):
                self._entries[recipe.id] = _Entry("waiting")
                self._queue.append(recipe)
        self._kick()

    def _queued(self, app_id: str) -> bool:
        with self._lock:
            return self._queued_locked(app_id)

    def _queued_locked(self, app_id: str) -> bool:
        # A failure waits for the next request to clear it; a waiting or
        # building app already has its build.
        entry = self._entries.get(app_id)
        return entry is not None and entry.state != "failed"

    def status(self, recipe: Recipe) -> tuple[str, dict | None, str | None]:
        """The store state of one app, its progress and why it failed."""
        with self._lock:
            entry = self._entries.get(recipe.id)
            if entry is not None and entry.state == "failed":
                return "failed", None, entry.error
            if entry is not None:
                return entry.state, entry.progress, None
        store = recipe.store
        image = self.docker.image_inspect(recipe.image)
        if image is None:
            return "install", None, None
        # A digest-pinned image has no folder of ours to compare with.
        if store is None or store.build is None:
            return "installed", None, None
        labels = (image.get("Config") or {}).get("Labels") or {}
        source = catalogue.source_hash(self.images_dir, store.build)
        return ("installed" if labels.get(SOURCE_LABEL) == source else "update"), None, None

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
                recipe = self._queue.pop(0)
                self._entries[recipe.id] = _Entry("installing")
            log(f"{recipe.id}: install started")
            try:
                self._install(recipe)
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

    def _progress(self, app_id: str, progress: dict):
        with self._lock:
            entry = self._entries.get(app_id)
            if entry is not None and entry.state == "installing":
                entry.progress = progress

    def _install(self, recipe: Recipe):
        # request() refused a recipe without a build folder, so this is set.
        build = recipe.store.build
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
        # The probe is not part of the build: its output must not fill the log
        # the shell shows when the build itself fails.
        probed = self.run(["docker", "buildx", "inspect", BUILDER], lambda line: None)
        base_lines = reader("base")
        if probed != 0:
            created = self.run(["docker", "buildx", "create", "--name", BUILDER,
                                "--driver", "docker-container",
                                "--driver-opt", f"memory={self.install_mem}",
                                "--driver-opt", f"cpu-shares={CPU_SHARES}"], base_lines)
            if created != 0:
                self._fail("building the installer's builder", created, lines)
        source = catalogue.base_hash(self.images_dir)
        if not self._base_is_current(source):
            self.state_dir.mkdir(parents=True, exist_ok=True)
            code = self.run(["docker", "buildx", "build", "--builder", BUILDER,
                             "--progress", "plain",
                             "--output", f"type=oci,dest={self.base_oci},tar=false",
                             str(self.images_dir / catalogue.BASE)], base_lines)
            if code != 0:
                self._fail("building the base image", code, lines)
            # Only a good build makes the hash true, or a broken base would
            # never be built again.
            self.base_source.write_text(source + "\n")

        self._progress(recipe.id, {"stage": "app", "step": 0, "steps": 0, "line": ""})
        app_source = catalogue.source_hash(self.images_dir, build)
        code = self.run(["docker", "buildx", "build", "--builder", BUILDER,
                         "--progress", "plain", "--load",
                         "-t", recipe.image,
                         "--label", f"{SOURCE_LABEL}={app_source}",
                         "--build-context", f"{BASE_CONTEXT}=oci-layout://{self.base_oci}",
                         str(self.images_dir / build)], reader("app"))
        if code != 0:
            self._fail(f"building {recipe.title}", code, lines)

    def _base_is_current(self, source: str) -> bool:
        # The hash file alone is not enough: the layout itself can be gone
        # (a new state volume, a cleanup) and the app build would fail on it.
        if not self.base_oci.is_dir() or not self.base_source.is_file():
            return False
        return self.base_source.read_text().strip() == source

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
