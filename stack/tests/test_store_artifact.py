"""The runner against a real store artifact (review B1, B2).

The files under fixtures/store-artifact are what the store repo's CI pushed
(its README names the commit and the command), so this is the shape the runner
has to accept: a published app's recipe keeps `couchdogs-<id>:local` as its
launch image while the index entry carries the digest-pinned image to pull,
and a `redistribute: false` app has its build folder in a layer whose members
start with `<id>/`.

The pull apps and the built ones are told apart by the index entry, never by
the recipe's `store.build`, which CI copies as written.
"""
import hashlib
import json
import subprocess
import tarfile
from pathlib import Path

import pytest

import catalogue
import install
import oci
import runner as runner_mod
import storeindex
from conftest import STACK

ARTIFACT = STACK / "tests" / "fixtures" / "store-artifact"
IMAGES = STACK / "images"
INDEX_IMAGE = "ghcr.io/citizenjc/couchdogs-store-index"
PULLED = {"es-de", "jellyfin", "vacuumtube"}
BUILT = {"plex", "steam"}


class Registry:
    """A registry serving the fixture artifact: the manifest and its blobs."""

    def __init__(self, layers: dict[str, bytes]):
        self.blobs = {}
        descs = []
        for title, data in layers.items():
            digest = "sha256:" + hashlib.sha256(data).hexdigest()
            self.blobs[digest] = data
            descs.append({"mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                          "digest": digest, "size": len(data),
                          "annotations": {storeindex.TITLE: title}})
        self.raw = json.dumps({"schemaVersion": 2, "mediaType": oci.MANIFEST_TYPES[0],
                               "artifactType": storeindex.INDEX_TYPE,
                               "layers": descs}).encode()
        self.refs = []

    def manifest(self, ref):
        self.refs.append(ref)
        return "sha256:" + hashlib.sha256(self.raw).hexdigest(), self.raw, oci.MANIFEST_TYPES[0]

    def blob(self, digest, max_bytes=oci.BLOB_LIMIT):
        return self.blobs[digest]


def layers_of_the_fixture() -> dict[str, bytes]:
    files = {p.name: p.read_bytes() for p in ARTIFACT.iterdir() if p.suffix in (".json", ".gz")}
    index = json.loads(files["index.json"])
    for entry in index["apps"]:
        # Every built app has its layer, every pull app does not.
        assert (f"build-{entry['id']}.tar.gz" in files) == (not entry["redistribute"])
    return files


def fetched(tmp_path):
    """The fixture artifact fetched into a real cache, as a runner would."""
    layers = layers_of_the_fixture()
    registry = Registry(layers)
    state = tmp_path / "state"
    state.mkdir(parents=True)
    (state / "store-token").write_text("a-token\n")

    def cosign(argv, env=None, capture_output=True, text=True, timeout=None):
        return subprocess.CompletedProcess(argv, 0)

    store = storeindex.StoreIndex({"STATE_DIR": str(state), "STORE_INDEX": INDEX_IMAGE},
                                  run=cosign, registry=lambda *a: registry)
    assert store.refresh(force=True) is None
    return store


class Docker:
    """Only what Runner.store() and Installer.status() ask a daemon."""

    def __init__(self, labels: dict[str, str]):
        self.labels = labels

    def list(self, labels):
        return []

    def image_inspect(self, image):
        if image not in self.labels:
            return None
        return {"Id": image, "Config": {"Labels": {install.SOURCE_LABEL: self.labels[image]}}}


class Screen:
    def baselayer(self):
        return None

    def ready(self):
        return True

    def windows(self):
        return []


class Padd:
    def front(self, *a):
        pass


def runner_on(store, labels):
    env = {"STATE_DIR": str(store.state_dir), "IMAGES_DIR": str(IMAGES),
           "STORE_INDEX": INDEX_IMAGE, "COUCHDOGS_MEM_BUDGET": "8g"}
    docker = Docker(labels)
    installer = install.Installer(env, docker, store=store, run=lambda argv, on_line: 0,
                                  statvfs=lambda path: _Free(), start=lambda fn: None)
    return runner_mod.Runner(env, docker, Screen(), Padd(), installer=installer, store=store)


class _Free:
    f_bavail = 100 * 1024**2
    f_frsize = 1024


def store_apps(store):
    recipes, errors, _icons, builds, error = store.load()
    entries = store.entries()
    assert errors == [] and error is None
    return {rid: install.StoreApp(recipe, source=entries[rid]["source"],
                                  build_folder=builds.get(rid),
                                  pull_ref=entries[rid]["image"] or "")
            for rid, recipe in recipes.items()}


def test_the_fixture_is_the_shape_the_store_publishes():
    index = json.loads((ARTIFACT / "index.json").read_text())
    assert {a["id"] for a in index["apps"]} == PULLED | BUILT
    assert index["version"] == 1 and isinstance(index["serial"], int)
    for entry in index["apps"]:
        # CI copies the recipe as written: the launch name and the build
        # folder stay, even for a published app.
        assert entry["recipe"]["image"] == f"couchdogs-{entry['id']}:local"
        assert entry["recipe"]["store"]["build"] == entry["id"]
        if entry["id"] in PULLED:
            assert entry["redistribute"] is True
            assert entry["image"].startswith(f"ghcr.io/citizenjc/couchdogs-app-{entry['id']}@sha256:")
        else:
            assert entry["redistribute"] is False
            assert entry["image"] is None and entry["size"] is None


def test_the_cache_holds_the_build_folders_as_the_runner_expects(tmp_path):
    store = fetched(tmp_path)
    apps = store_apps(store)
    assert set(apps) == PULLED | BUILT
    for rid in PULLED:
        assert install._is_pull(apps[rid])
        assert apps[rid].pull_ref.startswith("ghcr.io/citizenjc/")
        assert apps[rid].build_folder is None
    for rid in BUILT:
        assert not install._is_pull(apps[rid])
        assert apps[rid].pull_ref == ""
        # <id>/... in the layer, so the cache folder is build/<id>/.
        assert (store.store / "build" / rid / "Dockerfile").is_file()
        assert apps[rid].build_folder == store.store / "build" / rid
    for rid in apps:
        assert (store.store / "icons" / rid / f"{rid}.{'png' if rid in ('plex', 'steam') else 'svg'}").is_file()


def test_ready_and_install_paths_follow_the_index(tmp_path):
    store = fetched(tmp_path)
    apps = store_apps(store)
    runner = runner_on(store, {})
    for rid, app in apps.items():
        # Nothing is missing: a pull has its digest and source, a build its
        # folder with a Dockerfile (review B1: no "build folder es-de is
        # missing" for a published app).
        assert runner.installer.ready(app) is None, rid


@pytest.mark.parametrize("rid", sorted(PULLED | BUILT))
def test_todays_sources_show_every_app_as_installed(tmp_path, rid):
    store = fetched(tmp_path)
    apps = store_apps(store)
    # The host's images carry today's source labels: the five app images the
    # owner has (Plex, Steam and YouTube built here, the rest pulled).
    labels = {app.recipe.image: app.source for app in apps.values()}
    runner = runner_on(store, labels)
    listed = {a["id"]: a for a in runner.store()["apps"]}
    assert listed[rid]["state"] == "installed"
    assert listed[rid]["error"] is None


def test_a_new_digest_is_an_update_and_the_app_stays_on_home(tmp_path):
    store = fetched(tmp_path)
    apps = store_apps(store)
    labels = {app.recipe.image: app.source for app in apps.values()}
    labels["couchdogs-jellyfin:local"] = "0" * 64  # the image from before the index moved
    runner = runner_on(store, labels)
    listed = {a["id"]: a for a in runner.store()["apps"]}
    assert listed["jellyfin"]["state"] == "update"
    # The launch image is unchanged, so the app is still on the home; its
    # update is offered by the Store.
    assert "jellyfin" in {a["id"] for a in runner.state()["apps"]}
