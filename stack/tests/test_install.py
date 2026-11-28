import json
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import catalogue
import install
import recipes
import storeindex

GB = 1024**3
BASE = Path("/couchdogs/images")


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class FakeDocker:
    """Images by name; the labels are what image_inspect would return.

    ids is what the daemon calls each image (`Id`), which is how an update
    finds the image the tag had before its build.
    """

    def __init__(self, images=None, ids=None):
        self.images = dict(images or {})  # image -> labels
        self.ids = dict(ids or {})  # image -> id
        self.removed = []
        self.pulled = []  # (image, auth)
        self.tagged = []  # (image, repo_tag)
        self.events = [{"status": "Pulling fs layer", "id": "layer-1"},
                       {"status": "Pull complete", "id": "layer-1"}]
        self.pull_labels = {}  # what the pulled image's labels are
        self.pull_id = "sha256:pulled"
        self.pull_error = None

    def pull(self, image, auth=None, on_event=None):
        self.pulled.append((image, auth))
        for event in self.events:
            if on_event is not None:
                on_event(event)
        if self.pull_error is not None:
            raise self.pull_error
        self.images.setdefault(image, dict(self.pull_labels))
        self.ids.setdefault(image, self.pull_id)

    def tag(self, image, repo_tag):
        self.tagged.append((image, repo_tag))
        self.ids[repo_tag] = self.ids.get(image, "sha256:tagged")
        self.images[repo_tag] = dict(self.images.get(image, {}))

    def image_inspect(self, image):
        if image not in self.images:
            return None
        return {"Id": self.ids.get(image), "Config": {"Labels": dict(self.images[image])}}

    def loaded(self, image, image_id="sha256:new"):
        """What a good `buildx build -t image` leaves behind."""
        self.images.setdefault(image, {})
        self.ids[image] = image_id

    def remove_image(self, image):
        self.removed.append(image)
        if image in self.images:
            self.images.pop(image)
            self.ids.pop(image, None)
            return
        # Removed by id: the tag that pointed at it loses its image.
        for tag, image_id in list(self.ids.items()):
            if image_id == image:
                self.ids.pop(tag)
                self.images.pop(tag, None)


class Run:
    """Records argv and replays the lines set for each command.

    A later build of the same folder can answer differently; the first reply
    wins, so a test says what happens the first time. A good base build leaves
    its image behind, labelled with the hash it was given, the way the docker
    driver moves the tag and writes the label only on success; on_success says
    what else a command that worked changes.
    """

    def __init__(self, replies=None, on_success=None):
        self.calls = []
        self.replies = dict(replies or {})
        # No old builder unless a test says so: the probe answers 1, as buildx
        # does for a name it does not know.
        self.replies.setdefault(("inspect", install.OLD_BUILDER), (1, []))
        self.on_success = dict(on_success or {})
        self.docker = None  # set by bed(), so a base build can leave its image

    def __call__(self, argv, on_line):
        self.calls.append(list(argv))
        key = run_key(argv)
        code, lines = self.replies.get(key, (0, []))
        for line in lines:
            on_line(line)
        if code == 0:
            if key == ("build", "base"):
                self.base_built(argv)
            if key in self.on_success:
                self.on_success[key]()
        return code

    def base_built(self, argv):
        """The docker driver's effect: the tag now names this labelled image."""
        if self.docker is None:
            return
        tag = argv[argv.index("-t") + 1]
        label = argv[argv.index("--label") + 1]
        key, value = label.split("=", 1)
        self.docker.images[tag] = {key: value}
        # A new hash is a new image: its id follows the label.
        self.docker.ids[tag] = f"sha256:base-{value[:12]}"

    def built(self, name):
        return [argv for argv in self.calls if argv[2] == "build" and Path(argv[-1]).name == name]

    def ran(self, *argv):
        return any(call == list(argv) for call in self.calls)


def run_key(argv):
    """(buildx subcommand, last argument's basename), e.g. ("build", "es-de")."""
    return argv[2], Path(argv[-1]).name


class Stat:
    """os.statvfs with a free space in bytes."""

    def __init__(self, free):
        self.f_bavail = free
        self.f_frsize = 1


def recipe(app="es-de", title="EmulationStation", size="6g"):
    return recipes.parse_recipe(
        f"""\
id: {app}
title: {title}
image: couchdogs-{app}:local
mem_limit: 1g
store: {{about: "x", kind: play, size: {size}, build: {app}}}
""",
        f"{app}.yaml")


def bed(tmp_path, replies=None, run=None, present=None, ids=None, start=None, free=100 * GB,
        env=None, statvfs=None, store=None):
    """An installer on a small images folder, with a fake docker and run."""
    images = tmp_path / "images"
    write(images / "base" / "Dockerfile", "FROM fedora\n")
    write(images / "es-de" / "Dockerfile", "FROM couchdogs-base:local\n")
    write(images / "plex" / "Dockerfile", "FROM couchdogs-base:local\n")
    docker = FakeDocker(present, ids)
    run = run or Run(replies)
    if isinstance(run, Run):
        run.docker = docker
    values = {"IMAGES_DIR": str(images), "STATE_DIR": str(tmp_path / "state"), "CACHE_DIR": str(tmp_path / "state"),
              "DOCKER_ROOT_MOUNT": str(tmp_path / "docker-root")}
    values.update(env or {})
    return SimpleNamespace(
        inst=install.Installer(values, docker, run=run,
                               statvfs=statvfs or (lambda path: Stat(free)),
                               start=start or (lambda fn: fn()),
                               store=store),
        images=images,
        state=tmp_path / "state",
        docker=docker,
        run=run,
    )


def base_current(b, source=None):
    """What a good base build leaves: the local base image with its hash label."""
    b.docker.images[install.BASE_IMAGE] = {
        install.SOURCE_LABEL: source or catalogue.base_hash(b.images)}
    b.docker.ids[install.BASE_IMAGE] = "sha256:base"
    return b


def test_parse_progress_reads_step_steps_and_its_text():
    assert install.parse_progress("#7 [3/9] RUN dnf install -y x") == (3, 9, "RUN dnf install -y x")
    assert install.parse_progress("#12 [stage-1 2/5] COPY a b") == (2, 5, "COPY a b")


def test_parse_progress_ignores_other_lines():
    assert install.parse_progress("#7 DONE 1.2s") is None
    assert install.parse_progress("#12 [app internal] load build definition") is None
    assert install.parse_progress("") is None


def test_parse_progress_ignores_the_docker_drivers_export_lines():
    # The docker driver reports its export as steps without a count: they must
    # neither move the bar nor end it.
    for line in ("#16 exporting to image", "#16 exporting layers",
                 "#16 writing image sha256:9f2",
                 "#16 naming to docker.io/library/couchdogs-es-de:local"):
        assert install.parse_progress(line) is None


def test_first_install_builds_the_base_then_the_app_with_the_default_builder(tmp_path):
    # The default builder (the docker driver) writes straight into Docker's
    # image store, so nothing is exported and loaded again (ADR 0020's
    # amendment); the base is a local image it can see.
    run = Run({("build", "base"): (0, []), ("build", "es-de"): (0, [])})
    b = bed(tmp_path, run=run)
    b.inst.request(recipe("es-de"))
    source = catalogue.source_hash(b.images, "es-de")
    base_source = catalogue.base_hash(b.images)
    assert run.calls == [
        # The old capped builder is probed once, and is not there.
        ["docker", "buildx", "inspect", install.OLD_BUILDER],
        ["docker", "buildx", "build", "--builder", "default", "--progress", "plain",
         "-t", install.BASE_IMAGE, "--label", f"couchdogs.source={base_source}",
         str(b.images / "base")],
        ["docker", "buildx", "build", "--builder", "default", "--progress", "plain",
         "-t", "couchdogs-es-de:local", "--label", f"couchdogs.source={source}",
         "--build-context",
         f"couchdogs-base:local=docker-image://{install.BASE_IMAGE}",
         str(b.images / "es-de")],
        # The cache is trimmed after every install: it shares the host's
        # Docker disk with every other service.
        ["docker", "buildx", "prune", "--builder", "default", "--force",
         "--all", "--keep-storage", "10g"],
    ]
    for argv in run.calls:
        assert argv[0] == "docker"
    # No --load and no --output anywhere: the docker driver moves the tag.
    assert not [a for argv in run.calls for a in argv if a in ("--load", "--output")]


def test_the_base_image_is_labelled_with_its_hash(tmp_path):
    b = bed(tmp_path)
    b.inst.request(recipe("es-de"))
    assert b.docker.images[install.BASE_IMAGE] == {
        install.SOURCE_LABEL: catalogue.base_hash(b.images)}


def test_a_current_base_is_not_built_again(tmp_path):
    b = bed(tmp_path)
    base_current(b)
    b.inst.request(recipe("es-de"))
    assert b.run.built("base") == []
    assert len(b.run.built("es-de")) == 1


def test_a_base_image_whose_label_differs_is_built_again(tmp_path):
    b = bed(tmp_path)
    base_current(b, source="0" * 64)
    b.inst.request(recipe("es-de"))
    assert len(b.run.built("base")) == 1
    # And the new label is the current hash, so the next install keeps it.
    assert b.docker.images[install.BASE_IMAGE][install.SOURCE_LABEL] == \
        catalogue.base_hash(b.images)


def test_a_rebuilt_base_removes_the_base_it_replaced(tmp_path):
    # The old base keeps its couchdogs.source label once untagged, so the
    # household's nightly prune of unlabelled images would never take it.
    b = bed(tmp_path)
    base_current(b, source="0" * 64)
    b.inst.request(recipe("es-de"))
    assert "sha256:base" in b.docker.removed
    assert b.inst.status(recipe("es-de"))[0] != "failed"


def test_a_failed_base_build_removes_nothing(tmp_path):
    b = bed(tmp_path, replies={("build", "base"): (1, ["boom"])})
    base_current(b, source="0" * 64)
    b.inst.request(recipe("es-de"))
    assert b.docker.removed == []


def test_a_base_image_without_the_label_is_built_again(tmp_path):
    # A base built before the label existed, or by hand: no label, so nothing
    # says it is the base the app Dockerfiles need.
    b = bed(tmp_path, present={install.BASE_IMAGE: {}})
    b.inst.request(recipe("es-de"))
    assert len(b.run.built("base")) == 1


def test_a_failed_base_build_leaves_the_old_base_tag_untouched(tmp_path):
    # Docker's driver moves a tag only on success, so the old base image (and
    # its label) is still there when the base build fails.
    b = bed(tmp_path, replies={("build", "base"): (1, ["no space left on device"])})
    base_current(b, source="0" * 64)
    b.inst.request(recipe("es-de"))
    assert b.inst.status(recipe("es-de"))[0] == "failed"
    assert b.docker.images[install.BASE_IMAGE] == {install.SOURCE_LABEL: "0" * 64}
    assert not b.run.built("es-de")
    # The failure's own lines are what the card shows.
    assert "no space left on device" in b.inst.status(recipe("es-de"))[2]


def test_the_old_builder_is_removed_once_and_its_failure_is_ignored(tmp_path):
    # A docker-container builder keeps several GB of cache no install will
    # ever use again: the first install gives it back.
    b = bed(tmp_path, replies={("inspect", install.OLD_BUILDER): (0, []),
                               ("rm", install.OLD_BUILDER): (1, ["cannot remove"])})
    b.inst.request(recipe("es-de"))
    assert b.inst.status(recipe("es-de"))[0] != "failed"
    assert len(b.run.built("es-de")) == 1
    # Once per runner, not once per install.
    b.inst.request(recipe("es-de"))
    assert b.run.calls.count(["docker", "buildx", "inspect", install.OLD_BUILDER]) == 1
    assert b.run.calls.count(["docker", "buildx", "rm", install.OLD_BUILDER]) == 1


def test_no_old_builder_means_nothing_to_remove(tmp_path):
    b = bed(tmp_path)
    b.inst.request(recipe("es-de"))
    assert not b.run.ran("docker", "buildx", "rm", install.OLD_BUILDER)


def test_the_old_base_oci_folders_go_on_the_first_install(tmp_path):
    # The capped builder could only see the base as an OCI layout on disk;
    # nothing reads those folders now, and they are several GB.
    b = bed(tmp_path)
    (b.state / "base-oci" / "blobs").mkdir(parents=True)
    (b.state / "base-oci.new").mkdir()
    (b.state / "base-oci.source").write_text("0" * 64 + "\n")
    b.inst.request(recipe("es-de"))
    assert not (b.state / "base-oci").exists()
    assert not (b.state / "base-oci.new").exists()
    assert not (b.state / "base-oci.source").exists()
    assert b.inst.status(recipe("es-de"))[0] != "failed"


def test_the_old_builder_cleanup_is_not_in_the_error_log(tmp_path):
    b = bed(tmp_path, replies={("inspect", install.OLD_BUILDER): (0, ["inspect noise"]),
                               ("rm", install.OLD_BUILDER): (1, ["rm noise"]),
                               ("build", "es-de"): (1, ["the real failure"])})
    b.inst.request(recipe("es-de"))
    assert b.inst.status(recipe("es-de"))[2] == "the real failure"


def test_status_walks_from_install_to_waiting_to_installing(tmp_path):
    seen = {}
    es = recipe("es-de")
    plex = recipe("plex", title="Plex")

    def run(argv, on_line):
        if run_key(argv) == ("build", "es-de"):
            on_line("#8 [3/9] RUN dnf install -y x")
            seen["es"] = seen["inst"].status(es)
            seen["plex"] = seen["inst"].status(plex)
        return 0

    # The starter only records the worker, so both requests queue first.
    b = bed(tmp_path, run=run, start=lambda fn: seen.update(work=fn))
    seen["inst"] = b.inst
    assert b.inst.status(es) == ("install", None, None)
    b.inst.request(es)
    b.inst.request(plex)
    assert b.inst.status(es)[0] == "waiting"
    assert b.inst.status(plex)[0] == "waiting"
    assert b.inst.busy("es-de") and b.inst.busy("plex")

    seen["work"]()
    assert seen["es"] == ("installing", {"stage": "app", "step": 3, "steps": 9,
                                          "line": "RUN dnf install -y x"}, None)
    assert seen["plex"] == ("waiting", None, None)
    assert not b.inst.busy("es-de") and not b.inst.busy("plex")


def test_progress_before_the_first_step_line(tmp_path):
    seen = {}

    def run(argv, on_line):
        if run_key(argv) == ("build", "es-de"):
            seen["app"] = seen["inst"].status(recipe("es-de"))
        return 0

    b = bed(tmp_path, run=run)
    seen["inst"] = b.inst
    b.inst.request(recipe("es-de"))
    stage, progress, error = seen["app"]
    assert (stage, error) == ("installing", None)
    assert progress["stage"] == "app" and progress["step"] == 0
    assert progress["steps"] == 0 and progress["line"] == ""


def test_installed_and_update_follow_the_source_label(tmp_path):
    b = bed(tmp_path)
    es = recipe("es-de")
    source = catalogue.source_hash(b.images, "es-de")
    assert b.inst.status(es)[0] == "install"
    b.docker.images["couchdogs-es-de:local"] = {"couchdogs.source": source}
    assert b.inst.status(es) == ("installed", None, None)
    b.docker.images["couchdogs-es-de:local"] = {"couchdogs.source": "1" * 64}
    assert b.inst.status(es)[0] == "update"
    # Built before M7, so no label: installed, but offered as an update.
    b.docker.images["couchdogs-es-de:local"] = {}
    assert b.inst.status(es)[0] == "update"


def test_a_digest_recipe_without_a_build_is_installed_by_presence(tmp_path):
    b = bed(tmp_path)
    plex = recipes.parse_recipe("""\
id: plex
title: Plex
image: ghcr.io/x/plex@sha256:%s
mem_limit: 1g
store: {about: "x", kind: watch, size: 1g}
""" % ("b" * 64), "plex.yaml")
    assert b.inst.status(plex)[0] == "install"
    b.docker.images[plex.image] = {}
    assert b.inst.status(plex)[0] == "installed"


def test_a_second_request_while_queued_adds_nothing(tmp_path):
    queued = []
    b = bed(tmp_path, start=queued.append)
    b.inst.request(recipe("es-de"))
    b.inst.request(recipe("es-de"))
    assert len(queued) == 1
    queued[0]()
    assert len(b.run.built("es-de")) == 1


def test_a_build_needs_one_copy_and_the_reserve(tmp_path):
    # ADR 0020: the docker driver writes layers straight into the image store,
    # so a build needs one copy of the app (6 GB) plus the 5 GB reserve, not
    # the two copies a docker-container builder needed. Measured 2026-11-28.
    assert install.BUILD_COPIES == 1 and install.PULL_COPIES == 1
    assert install.RESERVE == 5 * GB
    b = bed(tmp_path, free=7 * GB)
    with pytest.raises(install.InstallError) as e:
        b.inst.request(recipe("es-de"))
    assert str(e.value) == "not enough disk space: EmulationStation needs about 11 GB, 7 GB free"
    assert e.value.code == 507
    assert b.run.calls == []


def test_the_reserve_alone_is_not_enough(tmp_path):
    # 10 GB free: one copy of the 6 GB app would fit, the 5 GB reserve on top
    # of it does not.
    b = bed(tmp_path, free=10 * GB)
    with pytest.raises(install.InstallError) as e:
        b.inst.request(recipe("es-de"))
    assert "needs about 11 GB, 10 GB free" in str(e.value)
    assert b.run.calls == []


def test_enough_disk_space_lets_the_install_run(tmp_path):
    b = bed(tmp_path, free=11 * GB)
    b.inst.request(recipe("es-de"))
    assert len(b.run.built("es-de")) == 1


def test_a_recipe_without_a_store_block_is_refused(tmp_path):
    b = bed(tmp_path)
    plain = recipes.parse_recipe("""\
id: plex
title: Plex
image: couchdogs-plex:local
mem_limit: 1g
""", "plex.yaml")
    with pytest.raises(install.InstallError) as e:
        b.inst.request(plain)
    assert e.value.code == 400
    assert b.run.calls == []


# --- Pull apps (ADR 0030, Task 4) -------------------------------------------

# The index's digest ref, and the launch name the recipe keeps (ADR 0030: the
# store's CI copies the recipe as written).
PULL_IMAGE = "ghcr.io/acme/couchdogs-app-jellyfin@sha256:" + "a" * 64
LOCAL_IMAGE = "couchdogs-jellyfin:local"
SOURCE = "c" * 64
TOKEN = "s3cret-pat"


def pull_recipe(size="1g"):
    return recipes.parse_recipe(f"""\
id: jellyfin
title: Jellyfin
image: {LOCAL_IMAGE}
mem_limit: 1g
store: {{about: "Your films", kind: watch, size: {size}}}
""", "jellyfin.yaml")


def pull_app(source=SOURCE, pull_ref=PULL_IMAGE):
    """The StoreApp the runner builds from an index entry: the digest ref the
    pull uses, and the launch image the recipe names."""
    return install.StoreApp(pull_recipe(), source=source, pull_ref=pull_ref)


class Cosign:
    """A fake cosign: records its argv and answers with one exit code."""

    def __init__(self, code=0):
        self.calls = []
        self.code = code

    def __call__(self, argv, env=None, capture_output=True, text=True, timeout=None):
        self.calls.append(list(argv))
        return subprocess.CompletedProcess(argv, self.code)


def pulled(tmp_path, cosign=None, token=TOKEN, free=100 * GB, labels=None, **kw):
    """An installer with a store token, a fake cosign and a pulling daemon."""
    cosign = cosign or Cosign()
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    if token is not None:
        (state / "store-token").write_text(token + "\n")
    store = storeindex.StoreIndex({"STATE_DIR": str(state)}, run=cosign)
    b = bed(tmp_path, store=store, free=free, **kw)
    b.cosign = cosign
    if labels is not None:
        b.docker.pull_labels = labels
    return b


def test_a_pull_verifies_then_pulls_by_digest_and_tags(tmp_path):
    b = pulled(tmp_path, labels={install.SOURCE_LABEL: SOURCE})
    b.inst.request(pull_app())
    # Verified first, and against the digest-pinned ref, not a tag.
    (call,) = b.cosign.calls
    assert call == ["cosign", "verify", "--key", "/app/store.pub",
                    "--insecure-ignore-tlog=true", PULL_IMAGE]
    # Pulled with the store's login, then our tag, and the app is installed.
    assert b.docker.pulled == [(PULL_IMAGE, {"username": "couchdogs",
                                             "password": TOKEN,
                                             "serveraddress": "ghcr.io"})]
    assert b.docker.tagged == [(PULL_IMAGE, "couchdogs-jellyfin:local")]
    assert b.inst.status(pull_app())[0] == "installed"


def pull_with(tmp_path, events):
    """Install by pull, recording the progress after each of these events."""
    b = pulled(tmp_path, labels={install.SOURCE_LABEL: SOURCE})
    seen = []
    real = b.docker.pull

    def pull(image, auth=None, on_event=None):
        for event in events:
            on_event(event)
            seen.append(b.inst.status(pull_app()))
        real(image, auth, on_event)

    b.docker.pull = pull
    b.inst.request(pull_app())
    return seen


def bar(seen):
    return [(p["step"], p["steps"]) for _, p, _ in seen]


def test_the_pull_progress_waits_for_every_layers_size(tmp_path):
    seen = pull_with(tmp_path, [
        {"status": "Pulling fs layer", "id": "small"},
        {"status": "Pulling fs layer", "id": "big"},
        {"status": "Downloading", "id": "small", "progressDetail": {"current": 50, "total": 100}},
    ])
    assert seen[-1][:2] == ("installing", {"stage": "pull", "step": 0, "steps": 0,
                                           "line": "Downloading"})


def test_the_pull_progress_moves_with_the_bytes_of_a_big_layer(tmp_path):
    # Plex's shape: a small layer done at once, then one big layer that used
    # to leave the bar at 50% for minutes.
    seen = pull_with(tmp_path, [
        {"status": "Pulling fs layer", "id": "small"},
        {"status": "Pulling fs layer", "id": "big"},
        {"status": "Downloading", "id": "small", "progressDetail": {"current": 10, "total": 10}},
        {"status": "Downloading", "id": "big", "progressDetail": {"current": 0, "total": 990}},
        {"status": "Pull complete", "id": "small"},
        {"status": "Downloading", "id": "big", "progressDetail": {"current": 495, "total": 990}},
        {"status": "Download complete", "id": "big"},
        {"status": "Extracting", "id": "big", "progressDetail": {"current": 495, "total": 990}},
        {"status": "Pull complete", "id": "big"},
    ])
    steps = bar(seen)
    assert steps[:3] == [(0, 0), (0, 0), (0, 0)]  # the big layer's size not known yet
    assert steps[3:] == [(5, 1000), (10, 1000), (257, 1000), (505, 1000), (752, 1000), (1000, 1000)]
    assert [s for s, _ in steps] == sorted(s for s, _ in steps)


def test_a_layer_already_here_counts_as_done(tmp_path):
    seen = pull_with(tmp_path, [
        {"status": "Already exists", "id": "base"},
        {"status": "Downloading", "id": "app", "progressDetail": {"current": 25, "total": 100}},
    ])
    assert bar(seen) == [(0, 0), (125, 1000)]


def test_a_failed_signature_pulls_nothing_and_keeps_the_old_tag(tmp_path):
    b = pulled(tmp_path, cosign=Cosign(code=1))
    b.docker.images["couchdogs-jellyfin:local"] = {}
    b.docker.ids["couchdogs-jellyfin:local"] = "sha256:old"
    b.inst.request(pull_app())
    assert b.inst.status(pull_app()) == (
        "failed", None, storeindex.SIGNATURE)
    assert b.docker.pulled == [] and b.docker.tagged == []
    assert "couchdogs-jellyfin:local" in b.docker.images


def test_a_label_mismatch_removes_the_pulled_image_and_keeps_the_old_tag(tmp_path):
    b = pulled(tmp_path, labels={install.SOURCE_LABEL: "d" * 64})
    b.docker.images["couchdogs-jellyfin:local"] = {}
    b.docker.ids["couchdogs-jellyfin:local"] = "sha256:old"
    b.inst.request(pull_app())
    assert b.inst.status(pull_app())[2] == install.STORE_MISMATCH
    assert b.docker.removed == [PULL_IMAGE]
    assert b.docker.tagged == []
    assert "couchdogs-jellyfin:local" in b.docker.images


def test_a_failed_pull_keeps_the_old_tag(tmp_path):
    b = pulled(tmp_path)
    b.docker.pull_error = install.DockerError(500, "pull x: manifest unknown")
    b.docker.images["couchdogs-jellyfin:local"] = {}
    b.docker.ids["couchdogs-jellyfin:local"] = "sha256:old"
    b.inst.request(pull_app())
    state, _, error = b.inst.status(pull_app())
    assert state == "failed" and "manifest unknown" in error
    assert b.docker.tagged == []
    assert "couchdogs-jellyfin:local" in b.docker.images


def test_a_pull_without_the_index_source_is_refused(tmp_path):
    b = pulled(tmp_path, labels={install.SOURCE_LABEL: SOURCE})
    with pytest.raises(install.InstallError) as e:
        b.inst.request(pull_app(source=""))
    assert e.value.code == 400
    assert "did not say" in str(e.value)
    assert b.docker.pulled == [] and b.cosign.calls == []


def test_a_pull_without_a_token_is_anonymous_and_still_verified(tmp_path):
    # The store's packages are public: no token, no login, the same check.
    b = pulled(tmp_path, token=None, labels={install.SOURCE_LABEL: SOURCE})
    b.inst.request(pull_app())
    assert len(b.cosign.calls) == 1 and b.cosign.calls[0][-1] == PULL_IMAGE
    assert b.docker.pulled == [(PULL_IMAGE, None)]
    assert b.inst.status(pull_app())[0] == "installed"


def test_a_pull_app_is_an_update_when_its_source_differs(tmp_path):
    b = pulled(tmp_path)
    b.docker.images[LOCAL_IMAGE] = {install.SOURCE_LABEL: "d" * 64}
    assert b.inst.status(pull_app())[0] == "update"
    b.docker.images[LOCAL_IMAGE] = {install.SOURCE_LABEL: SOURCE}
    assert b.inst.status(pull_app())[0] == "installed"
    # No index entry: nothing to compare, as before Task 5.
    assert b.inst.status(pull_recipe())[0] == "installed"


def test_the_store_token_is_only_in_the_registry_auth(tmp_path, capsys):
    b = pulled(tmp_path, labels={install.SOURCE_LABEL: SOURCE})
    seen = []
    real = b.docker.pull

    def pull(image, auth=None, on_event=None):
        on_event({"status": "Extracting", "id": "layer-1"})
        seen.append(b.inst.status(pull_app()))
        real(image, auth, on_event)

    b.docker.pull = pull
    b.inst.request(pull_app())
    image, auth = b.docker.pulled[0]
    assert auth["password"] == TOKEN
    # The login is the auth payload only: not the card, not the log, not
    # cosign's argv.
    assert TOKEN not in json.dumps(seen)
    assert all(TOKEN not in arg for argv in b.cosign.calls for arg in argv)
    assert TOKEN not in capsys.readouterr().err


def test_a_pull_needs_one_copy_of_the_app_and_the_reserve(tmp_path):
    # 1 GB app, 5 GB free: one copy plus the reserve is 6 GB.
    b = pulled(tmp_path, free=5 * GB)
    with pytest.raises(install.InstallError) as e:
        b.inst.request(pull_app())
    assert str(e.value) == "not enough disk space: Jellyfin needs about 6 GB, 5 GB free"
    assert e.value.code == 507
    assert b.docker.pulled == []


def test_a_queued_pull_and_a_queued_build_run_one_at_a_time(tmp_path):
    order, inside = [], threading.Lock()

    def enter(name):
        assert inside.acquire(blocking=False), f"two installs at once: {name}"
        order.append(name)

    def run(argv, on_line):
        if run_key(argv)[0] == "build":
            enter(run_key(argv)[1])
            try:
                time.sleep(0.01)
            finally:
                inside.release()
        return 0

    queued = []
    b = pulled(tmp_path, run=run, start=queued.append,
               labels={install.SOURCE_LABEL: SOURCE})

    def pull(image, auth=None, on_event=None):
        enter("pull")
        try:
            b.docker.images[image] = {install.SOURCE_LABEL: SOURCE}
            b.docker.ids[image] = "sha256:pulled"
        finally:
            inside.release()

    b.docker.pull = pull
    b.inst.request(pull_app())
    b.inst.request(recipe("es-de"))
    assert len(queued) == 1
    queued[0]()
    assert order == ["pull", "base", "es-de"]


def test_a_store_build_uses_the_cached_folder_and_our_hash(tmp_path):
    # redistribute: false: the folder comes from the signed index's cache, the
    # base still from stack/images/, and the label is computed here.
    b = bed(tmp_path)
    cached = tmp_path / "state" / "store" / "build" / "plex"
    write(cached / "Dockerfile", "FROM couchdogs-base:local\n")
    b.inst.request(install.StoreApp(recipe("plex", title="Plex"), build_folder=cached))
    expected = catalogue.hash_folders([("base", b.images / "base"), ("plex", cached)])
    build, = b.run.built("plex")
    assert build[-1] == str(cached)
    assert f"couchdogs.source={expected}" in build
    assert f"couchdogs-base:local=docker-image://{install.BASE_IMAGE}" in build


def test_a_missing_build_folder_is_refused_with_the_catalogue_text(tmp_path):
    b = bed(tmp_path)
    gone = recipe("gone")
    with pytest.raises(install.InstallError) as e:
        b.inst.request(gone)
    assert e.value.code == 400
    assert str(e.value) == catalogue.check_build(b.images, gone)
    assert b.run.calls == []


def test_a_failed_app_build_keeps_the_last_thirty_lines(tmp_path):
    lines = [f"line {i}" for i in range(40)]
    b = bed(tmp_path, replies={("build", "base"): (0, []),
                                    ("build", "es-de"): (1, lines)})
    b.inst.request(recipe("es-de"))
    state, progress, error = b.inst.status(recipe("es-de"))
    assert (state, progress) == ("failed", None)
    assert error == "\n".join(lines[-30:])
    assert error.splitlines()[0] == "line 10"
    assert not b.inst.busy("es-de")


def test_a_failed_base_build_skips_the_app(tmp_path):
    b = bed(tmp_path, replies={("build", "base"): (1, ["no space left on device"])})
    b.inst.request(recipe("es-de"))
    assert [Path(argv[-1]).name for argv in b.run.calls if argv[2] == "build"] == ["base"]
    assert not b.run.built("es-de")
    assert b.inst.status(recipe("es-de"))[0] == "failed"


def test_a_second_request_clears_a_failure(tmp_path):
    b = bed(tmp_path, replies={("build", "es-de"): (1, ["boom"])})
    b.inst.request(recipe("es-de"))
    assert b.inst.status(recipe("es-de"))[0] == "failed"
    # The image is there all the same (the old one): still failed, until asked.
    b.docker.images["couchdogs-es-de:local"] = {}
    assert b.inst.status(recipe("es-de"))[0] == "failed"
    b.run.replies[("build", "es-de")] = (0, [])
    b.inst.request(recipe("es-de"))
    assert b.inst.status(recipe("es-de"))[0] != "failed"


# --- The image an update leaves behind (I1a) --------------------------------

def previous(tmp_path, replies=None):
    """An installer whose tag already points at an image from an older build."""
    return bed(tmp_path, present={"couchdogs-es-de:local": {}},
               ids={"couchdogs-es-de:local": "sha256:old"},
               replies={("build", "base"): (0, []), **(replies or {})})


def test_an_update_removes_the_image_the_tag_had_before(tmp_path):
    # The build moves the tag, so the old image loses its only name and nothing
    # in the store would ever reclaim it: the host's disk is shared.
    holder = {}
    run = Run({("build", "base"): (0, []),
               ("build", "es-de"): (0, [])},
              on_success={("build", "es-de"): lambda: holder["b"].docker.loaded(
                  "couchdogs-es-de:local")})
    holder["b"] = b = bed(tmp_path, present={"couchdogs-es-de:local": {}},
                          ids={"couchdogs-es-de:local": "sha256:old"}, run=run)
    b.inst.request(recipe("es-de"))
    assert b.docker.removed == ["sha256:old"]
    # By id, and the new image keeps its tag.
    assert "couchdogs-es-de:local" in b.docker.images
    assert b.docker.ids["couchdogs-es-de:local"] == "sha256:new"
    assert b.inst.status(recipe("es-de"))[0] == "update"


def test_an_unchanged_rebuild_keeps_its_image(tmp_path):
    # Same id before and after (nothing in the folder changed): that image is
    # the one the tag points at now, so removing it would leave nothing.
    b = previous(tmp_path, replies={("build", "es-de"): (0, [])})
    b.run.replies[("build", "es-de")] = (0, [])
    b.inst.request(recipe("es-de"))
    assert b.docker.removed == []
    assert "couchdogs-es-de:local" in b.docker.images


def test_a_failed_update_keeps_the_old_image(tmp_path):
    b = previous(tmp_path, replies={("build", "es-de"): (1, ["boom"])})
    b.inst.request(recipe("es-de"))
    assert b.inst.status(recipe("es-de"))[0] == "failed"
    assert b.docker.removed == []
    # Still launchable: the failed build must not take the working app away.
    assert "couchdogs-es-de:local" in b.docker.images


@pytest.mark.parametrize("status", [409, 404])
def test_a_previous_image_docker_will_not_drop_is_kept(tmp_path, status, capsys):
    # 409: a stopping container still holds it. 404: someone else removed it.
    # Neither may fail an install that just succeeded.
    holder = {}
    run = Run({("build", "base"): (0, []),
               ("build", "es-de"): (0, [])},
              on_success={("build", "es-de"): lambda: holder["b"].docker.loaded(
                  "couchdogs-es-de:local")})
    holder["b"] = b = bed(tmp_path, present={"couchdogs-es-de:local": {}},
                          ids={"couchdogs-es-de:local": "sha256:old"}, run=run)

    def refuse(image):
        raise install.DockerError(status, "cannot remove the image")

    b.docker.remove_image = refuse
    b.inst.request(recipe("es-de"))
    assert b.inst.status(recipe("es-de"))[0] != "failed"
    assert "sha256:old" in capsys.readouterr().err


def test_builds_run_one_at_a_time_and_in_order(tmp_path):
    order = []
    lock = threading.Lock()
    inside = threading.Lock()

    holder = {}

    def run(argv, on_line):
        sub, name = run_key(argv)
        if sub != "build":
            return 0
        if not inside.acquire(blocking=False):
            raise AssertionError(f"two builds at once: {name}")
        try:
            with lock:
                order.append(name)
            if name == "base":
                # What the docker driver leaves: the labelled base image, so
                # the second install does not build the base again.
                b = holder["b"]
                b.docker.images[install.BASE_IMAGE] = {
                    install.SOURCE_LABEL: catalogue.base_hash(b.images)}
            time.sleep(0.01)
        finally:
            inside.release()
        return 0

    b = holder["b"] = bed(tmp_path, run=run,
                          start=lambda fn: threading.Thread(target=fn, daemon=True).start())
    b.inst.request(recipe("es-de"))
    b.inst.request(recipe("plex", title="Plex"))
    deadline = time.time() + 10
    while b.inst.busy("es-de") or b.inst.busy("plex"):
        assert time.time() < deadline, "the worker never finished"
        time.sleep(0.01)
    assert order == ["base", "es-de", "plex"]


def test_paths_come_from_the_environment_with_defaults():
    inst = install.Installer({}, FakeDocker())
    assert inst.images_dir == BASE
    assert inst.docker_config == "/cache/docker"
    assert inst.cache_dir == Path("/cache")
    assert inst.install_cache == "10g"


def test_a_second_press_is_quiet_without_disk_space(tmp_path):
    # Pressing Install again is not an error, so it must not raise the disk
    # refusal the first press would have got.
    space = {"free": 100 * GB}
    queued = []
    b = bed(tmp_path, start=queued.append, statvfs=lambda path: Stat(space["free"]))
    b.inst.request(recipe("es-de"))
    space["free"] = 1 * GB
    b.inst.request(recipe("es-de"))
    assert len(queued) == 1


def test_a_starter_that_raises_does_not_stick_the_queue(tmp_path):
    starts = []

    def flaky(fn):
        starts.append(fn)
        if len(starts) == 1:
            raise RuntimeError("no threads today")
        fn()

    b = bed(tmp_path, start=flaky)
    with pytest.raises(RuntimeError):
        b.inst.request(recipe("es-de"))
    # The next press starts the worker again instead of waiting for ever.
    b.inst.request(recipe("es-de"))
    assert len(b.run.built("es-de")) == 1
    assert not b.inst.busy("es-de")


def test_the_old_builder_probe_is_not_in_the_error_log(tmp_path):
    b = bed(tmp_path, replies={("inspect", install.OLD_BUILDER): (0, ["inspect noise"]),
                               ("build", "es-de"): (1, ["the real failure"])})
    b.inst.request(recipe("es-de"))
    _, _, error = b.inst.status(recipe("es-de"))
    assert error == "the real failure"


def test_the_builder_cache_is_trimmed_after_a_failed_build(tmp_path):
    # BuildKit's own GC is generous on a big disk; every install, good or bad,
    # leaves the cache no bigger than INSTALL_CACHE (I1c).
    b = bed(tmp_path, replies={("build", "es-de"): (1, ["boom"])})
    b.inst.request(recipe("es-de"))
    assert b.run.calls[-1] == ["docker", "buildx", "prune", "--builder", "default",
                               "--force", "--all", "--keep-storage", "10g"]
    assert b.inst.status(recipe("es-de"))[0] == "failed"


def test_the_cache_room_follows_install_cache(tmp_path):
    b = bed(tmp_path, env={"INSTALL_CACHE": "2g"})
    b.inst.request(recipe("es-de"))
    assert b.run.calls[-1][-1] == "2g"


def test_a_failed_prune_does_not_fail_the_install(tmp_path):
    b = bed(tmp_path, replies={("prune", "10g"): (1, ["cannot prune"])})
    b.inst.request(recipe("es-de"))
    assert b.inst.status(recipe("es-de"))[0] != "failed"
    assert len(b.run.built("es-de")) == 1


def test_the_prune_is_not_part_of_the_failure_log(tmp_path):
    # Only an app's own build lines belong in the card's Details.
    b = bed(tmp_path, replies={("build", "es-de"): (1, ["the real failure"]),
                               ("prune", "10g"): (1, ["prune noise"])})
    b.inst.request(recipe("es-de"))
    assert b.inst.status(recipe("es-de"))[2] == "the real failure"


def real(tmp_path):
    return install.Installer({"STATE_DIR": str(tmp_path / "state"), "CACHE_DIR": str(tmp_path / "state")}, FakeDocker())


def test_the_real_run_streams_lines_and_returns_the_code(tmp_path):
    lines = []
    code = real(tmp_path).run(["sh", "-c", "printf '#7 [3/9] RUN x\\nhello\\n'"], lines.append)
    assert (code, lines) == (0, ["#7 [3/9] RUN x", "hello"])


def test_the_real_run_returns_the_failure_code(tmp_path):
    code = real(tmp_path).run(["sh", "-c", "printf 'boom\\n'; exit 2"], lambda line: None)
    assert code == 2


def test_the_real_run_kills_a_build_that_overruns(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "BUILD_TIMEOUT", 0.3)
    lines = []
    began = time.monotonic()
    code = real(tmp_path).run(["sh", "-c", "exec sleep 30"], lines.append)
    assert code != 0
    # The kill, not the sleep, ends it.
    assert time.monotonic() - began < 5
    assert lines == ["killed after 0.3 s"]


def test_the_real_run_survives_undecodable_output(tmp_path, monkeypatch):
    # A short timeout fails the test instead of hanging it if the reader dies.
    monkeypatch.setattr(install, "BUILD_TIMEOUT", 10)
    lines = []
    code = real(tmp_path).run(["sh", "-c", "printf 'ok\\n\\377\\nlast\\n'"], lines.append)
    assert code == 0
    assert lines[0] == "ok" and lines[-1] == "last"
    assert "\ufffd" in lines[1]


def test_the_real_run_keeps_reading_when_the_callback_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "BUILD_TIMEOUT", 10)
    seen = []

    def on_line(line):
        seen.append(line)
        raise RuntimeError("a bug in the reader's callback")

    code = real(tmp_path).run(["sh", "-c", "printf 'a\\nb\\nc\\n'"], on_line)
    assert code == 0
    assert seen == ["a", "b", "c"]


def test_the_real_run_gives_the_child_its_own_docker_config(tmp_path):
    state = tmp_path / "state"
    inst = install.Installer({"STATE_DIR": str(state), "CACHE_DIR": str(state)}, FakeDocker())
    lines = []
    inst.run(["sh", "-c", "printf %s \"$DOCKER_CONFIG\""], lines.append)
    assert lines == [str(state / "docker")]
    assert (state / "docker").is_dir()


def test_the_cache_dir_holds_dockers_client_state():
    inst = install.Installer({"CACHE_DIR": "/c", "STATE_DIR": "/s"}, FakeDocker())
    assert inst.cache_dir == Path("/c")
    assert inst.docker_config == "/c/docker"


def test_a_cached_build_app_is_installed_when_its_label_is_the_local_hash(tmp_path):
    # The store's state for a redistribute: false app compares the image's
    # label with the runner's own hash of the base and the cached folder, not
    # with anything the index claims.
    b = bed(tmp_path)
    cached = tmp_path / "state" / "store" / "build" / "plex"
    write(cached / "Dockerfile", "FROM couchdogs-base:local\n")
    plex = install.StoreApp(recipe("plex", title="Plex"), source="c" * 64,
                            build_folder=cached)
    label = catalogue.hash_folders([("base", b.images / "base"), ("plex", cached)])
    b.docker.images["couchdogs-plex:local"] = {install.SOURCE_LABEL: label}
    assert b.inst.status(plex)[0] == "installed"
    # A different index source changes nothing: the runner hashes the files.
    b.docker.images["couchdogs-plex:local"] = {install.SOURCE_LABEL: "0" * 64}
    assert b.inst.status(plex)[0] == "update"
