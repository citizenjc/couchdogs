import hashlib
import io
import json
import shutil
import stat
import subprocess
import tarfile
import threading
import time
from pathlib import Path

import pytest

import oci
import storeindex

INDEX = "ghcr.io/acme/couchdogs-store-index"
TOKEN = "s3cret-pat"
SERIAL = 7
PULL_IMAGE = "ghcr.io/acme/couchdogs-app-jellyfin@sha256:" + "a" * 64


def tarball(files: dict[str, bytes] | None = None,
            links: list[tuple[str, str, str]] | None = None,
            special: list[tuple[str, bytes]] | None = None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in sorted((files or {}).items()):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
        for name, target, kind in (links or []):
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE if kind == "sym" else tarfile.LNKTYPE
            info.linkname = target
            tar.addfile(info)
        for name, kind in (special or []):
            info = tarfile.TarInfo(name)
            info.type = kind
            tar.addfile(info)
    return buf.getvalue()


class FakeRegistry:
    """The parts of oci.Registry the store uses, over in-memory blobs."""

    def __init__(self, raw: bytes, blobs: dict[str, bytes]):
        self.raw = raw
        self.blobs = blobs
        self.refs: list[str] = []
        self.blob_refs: list[str] = []
        self.fail_manifest: Exception | None = None

    def manifest(self, ref):
        self.refs.append(ref)
        if self.fail_manifest is not None:
            raise self.fail_manifest
        return "sha256:" + hashlib.sha256(self.raw).hexdigest(), self.raw, oci.MANIFEST_TYPES[0]

    def blob(self, digest, max_bytes=oci.BLOB_LIMIT):
        self.blob_refs.append(digest)
        data = self.blobs[digest]
        found = "sha256:" + hashlib.sha256(data).hexdigest()
        if found != digest:
            raise oci.DigestError(f"the blob bytes hash to {found}")
        return data


class FakeRun:
    def __init__(self, code: int = 0, raises: Exception | None = None):
        self.code = code
        self.raises = raises
        self.calls: list[dict] = []

    def __call__(self, argv, env=None, capture_output=True, text=True, timeout=None):
        folder = Path(env["DOCKER_CONFIG"])
        self.calls.append({
            "argv": list(argv),
            "env": dict(env),
            "timeout": timeout,
            "folder": folder,
            # Read at call time: after the call the folder is gone.
            "config": (folder / "config.json").read_text(),
            "config_mode": stat.S_IMODE((folder / "config.json").stat().st_mode),
            "dir_mode": stat.S_IMODE(folder.stat().st_mode),
        })
        if self.raises is not None:
            raise self.raises
        return subprocess.CompletedProcess(argv, self.code)


def pull_app(app_id: str = "jellyfin", image: str = PULL_IMAGE, **over) -> dict:
    recipe = {"id": app_id, "title": "Jellyfin", "image": image, "mem_limit": "2g",
              "store": {"about": "Your films", "kind": "watch", "size": "2g"}}
    entry = {"id": app_id, "recipe": recipe, "icon": "logo.svg", "redistribute": True,
             "source": "b" * 64, "image": image, "size": 1234}
    entry.update(over)
    return entry


def built_app(app_id: str = "plex", **over) -> dict:
    recipe = {"id": app_id, "title": "Plex", "image": f"couchdogs-{app_id}:local",
              "mem_limit": "2g",
              "store": {"about": "Your films", "kind": "watch", "size": "2g",
                        "build": app_id, "redistribute": False}}
    entry = {"id": app_id, "recipe": recipe, "icon": "logo.svg", "redistribute": False,
             "source": "b" * 64, "image": None, "size": None}
    entry.update(over)
    return entry


def artifact(apps: list[dict], serial: int = SERIAL, icons: bytes | None = None,
             builds: dict[str, bytes] | None = None, version=1,
             artifact_type: str = storeindex.INDEX_TYPE):
    """A fake registry serving one index artifact; (registry, titles by name)."""
    blobs: dict[str, bytes] = {}
    titles: dict[str, str] = {}
    descs = []

    def add(title: str, data: bytes):
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        blobs[digest] = data
        titles[title] = digest
        descs.append({"mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                      "digest": digest, "size": len(data),
                      "annotations": {storeindex.TITLE: title}})

    index = {"version": version, "serial": serial, "base_ref": "0" * 40, "apps": apps}
    add("index.json", json.dumps(index).encode())
    add(storeindex.ICONS, icons if icons is not None else tarball({"jellyfin/logo.svg": b"<svg/>"}))
    for app_id, data in (builds or {}).items():
        add(f"build-{app_id}.tar.gz", data)
    manifest = {"schemaVersion": 2, "mediaType": oci.MANIFEST_TYPES[0],
                "artifactType": artifact_type, "layers": descs}
    return FakeRegistry(json.dumps(manifest).encode(), blobs), titles


def make(tmp_path: Path, registry, run=None, clock=None, extra=None,
         token: str | None = TOKEN):
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    if token is not None:
        (state / "store-token").write_text(token + "\n")
    env = {"STATE_DIR": str(state), "STORE_INDEX": INDEX}
    env.update(extra or {})
    kwargs = {"run": run or FakeRun(), "registry": lambda host, repo, token: registry}
    if clock is not None:
        kwargs["now"] = clock
    return storeindex.StoreIndex(env, **kwargs)


def good(tmp_path: Path, run=None, **artifact_over):
    """A store that has already refreshed one good index."""
    apps = [pull_app(), built_app()]
    registry, titles = artifact(apps,
                                icons=tarball({"jellyfin/logo.svg": b"<svg/>"}),
                                builds={"plex": tarball({"plex/Dockerfile": b"FROM couchdogs-base:local\n"})},
                                **artifact_over)
    store = make(tmp_path, registry, run=run)
    assert store.refresh(force=True) is None
    return store, registry, titles


def test_refresh_caches_the_index_icons_and_build_folder(tmp_path):
    store, _, _ = good(tmp_path)
    cache = store.state_dir / "store"
    assert (cache / "serial").read_text().strip() == str(SERIAL)
    assert json.loads((cache / "index.json").read_text())["serial"] == SERIAL
    assert (cache / "icons" / "jellyfin" / "logo.svg").read_bytes() == b"<svg/>"
    assert (cache / "build" / "plex" / "Dockerfile").read_bytes() == b"FROM couchdogs-base:local\n"
    assert not list(store.state_dir.glob("store.*"))

    recipes, errors, icons, builds, error = store.load()
    assert set(recipes) == {"jellyfin", "plex"}
    assert recipes["jellyfin"].store.kind == "watch"
    assert errors == [] and error is None
    assert icons["jellyfin"] == cache / "icons" / "jellyfin" / "logo.svg"
    assert builds["plex"] == cache / "build" / "plex"
    assert set(builds) == {"plex"} and set(icons) == {"jellyfin", "plex"}
    assert (store.state_dir / "store-serial").read_text().strip() == str(SERIAL)
    assert not list(store.state_dir.glob("store-serial.*"))


def test_verify_covers_the_digest_of_the_bytes_just_read(tmp_path):
    # The tag is used once; the digest verified is the digest whose bytes
    # become the cache, so a tag that moves cannot slip a second index in.
    registry, _ = artifact([pull_app()])
    run = FakeRun()
    store = make(tmp_path, registry, run=run)
    store.refresh(force=True)
    expected = "sha256:" + hashlib.sha256(registry.raw).hexdigest()
    assert registry.refs == [storeindex.INDEX_TAG]
    (call,) = run.calls
    assert call["argv"] == ["cosign", "verify", "--key", "/app/store.pub",
                            "--insecure-ignore-tlog=true",
                            f"{INDEX}@{expected}"]
    assert call["timeout"] == storeindex.VERIFY_TIMEOUT
    assert call["config_mode"] == 0o600 and call["dir_mode"] == 0o700
    assert not call["folder"].exists()


@pytest.mark.parametrize("prefix", ["127.0.0.1:5000", "localhost:5000"])
def test_a_loopback_registry_image_is_allowed_for_the_e2e_check(tmp_path, prefix):
    # The host check runs a throwaway registry:2 on loopback; its images are
    # digest pinned and signature checked by verify() like any other.
    image = f"{prefix}/acme/couchdogs-app-jellyfin@sha256:" + "a" * 64
    registry, _ = artifact([pull_app(image=image)])
    store = make(tmp_path, registry)
    assert store.refresh(force=True) is None
    assert store.load()[0]["jellyfin"].image == image


def test_verify_allows_http_only_for_a_loopback_registry():
    loopback = FakeRun()
    storeindex.verify("127.0.0.1:5000/acme/x@sha256:" + "0" * 64, TOKEN, run=loopback)
    assert "--allow-http-registry" in loopback.calls[0]["argv"]
    real = FakeRun()
    storeindex.verify(f"{INDEX}@sha256:{'0' * 64}", TOKEN, run=real)
    assert "--allow-http-registry" not in real.calls[0]["argv"]


def test_a_bad_blob_digest_is_a_failed_check_and_keeps_the_cache(tmp_path):
    store, registry, titles = good(tmp_path)
    before = (store.state_dir / "store" / "index.json").read_bytes()
    registry.blobs[titles[storeindex.ICONS]] = b"tampered bytes"
    assert store.refresh(force=True) == storeindex.SIGNATURE
    assert (store.state_dir / "store" / "index.json").read_bytes() == before
    assert (store.state_dir / "store" / "serial").read_text().strip() == str(SERIAL)
    assert not list(store.state_dir.glob("store.*"))


def test_a_lower_serial_is_refused_and_logged(tmp_path, capsys):
    store, _, _ = good(tmp_path)
    registry, _ = artifact([pull_app()], serial=SERIAL - 1)
    store.registry = lambda host, repo, token: registry
    assert store.refresh(force=True) == storeindex.SIGNATURE
    assert (store.state_dir / "store" / "serial").read_text().strip() == str(SERIAL)
    assert "lower" in capsys.readouterr().err


def test_rollback_protection_survives_a_deleted_cache(tmp_path):
    # store-serial is the high-water mark precisely so that removing the
    # cache cannot make an older signed index acceptable again.
    store, _, _ = good(tmp_path)
    assert (store.state_dir / "store-serial").read_text().strip() == str(SERIAL)
    shutil.rmtree(store.state_dir / "store")
    older, _ = artifact([pull_app()], serial=SERIAL - 1)
    store.registry = lambda host, repo, token: older
    assert store.refresh(force=True) == storeindex.SIGNATURE
    assert not (store.state_dir / "store").exists()
    newer, _ = artifact([pull_app()], serial=SERIAL + 1)
    store.registry = lambda host, repo, token: newer
    assert store.refresh(force=True) is None
    assert (store.state_dir / "store-serial").read_text().strip() == str(SERIAL + 1)


@pytest.mark.parametrize("member", ["dotdot", "absolute", "symlink", "hardlink", "fifo", "device"])
def test_a_hostile_icon_layer_is_refused_and_nothing_lands(tmp_path, member):
    escaped = str(tmp_path / "escaped")
    bad = {
        "dotdot": tarball({"../escaped": b"x"}),
        "absolute": tarball({escaped: b"x"}),
        "symlink": tarball({}, links=[("jellyfin/logo.svg", "/etc/passwd", "sym")]),
        "hardlink": tarball({"jellyfin/a": b"x"}, links=[("jellyfin/b", "jellyfin/a", "hard")]),
        "fifo": tarball({}, special=[("jellyfin/fifo", tarfile.FIFOTYPE)]),
        "device": tarball({}, special=[("jellyfin/dev", tarfile.CHRTYPE)]),
    }[member]
    registry, _ = artifact([pull_app()], icons=bad)
    store = make(tmp_path, registry)
    assert store.refresh(force=True) == storeindex.SIGNATURE
    assert not (store.state_dir / "store").exists()
    assert not list(store.state_dir.glob("store.*"))
    assert not Path(escaped).exists()


def test_a_hostile_build_layer_is_refused(tmp_path):
    registry, _ = artifact([built_app()],
                           builds={"plex": tarball({"plex/../escaped": b"x"})})
    store = make(tmp_path, registry)
    assert store.refresh(force=True) == storeindex.SIGNATURE
    assert not (store.state_dir / "store").exists()
    assert not (tmp_path / "escaped").exists()


def test_a_layer_over_the_size_cap_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(storeindex, "MAX_EXTRACT", 4)
    registry, _ = artifact([pull_app()], icons=tarball({"jellyfin/logo.svg": b"<svg/>"}))
    store = make(tmp_path, registry)
    assert store.refresh(force=True) == storeindex.SIGNATURE
    assert not (store.state_dir / "store").exists()


@pytest.mark.parametrize("case", [
    "version", "serial_text", "pinned_image", "foreign_registry", "built_with_image",
    "no_build_layer", "recipe_id", "unknown_build", "artifact_type", "no_icons", "icon_path"])
def test_an_index_that_breaks_the_rules_is_refused(tmp_path, case):
    apps = [pull_app()]
    builds, icons = {}, tarball({"jellyfin/logo.svg": b"<svg/>"})
    kwargs = {}
    if case == "version":
        kwargs["version"] = 2
    elif case == "serial_text":
        kwargs["serial"] = "7"
    elif case == "pinned_image":
        apps[0]["image"] = "ghcr.io/acme/couchdogs-app-jellyfin:latest"
        apps[0]["recipe"]["image"] = apps[0]["image"]
    elif case == "foreign_registry":
        apps[0]["image"] = "example.com/acme/couchdogs-app-jellyfin@sha256:" + "a" * 64
        apps[0]["recipe"]["image"] = apps[0]["image"]
    elif case == "built_with_image":
        apps[0]["redistribute"] = False
        apps[0]["size"] = None
        builds = {"jellyfin": tarball({"jellyfin/Dockerfile": b"FROM x\n"})}
    elif case == "no_build_layer":
        apps[0]["redistribute"] = False
        apps[0]["image"] = apps[0]["size"] = None
    elif case == "recipe_id":
        apps[0]["id"] = "plex"
    elif case == "unknown_build":
        builds = {"sonarr": tarball({"sonarr/Dockerfile": b"FROM x\n"})}
    elif case == "artifact_type":
        kwargs["artifact_type"] = "application/vnd.example.other"
    elif case == "no_icons":
        icons = None
    elif case == "icon_path":
        apps[0]["icon"] = "../logo.svg"
    registry, titles = artifact(apps, icons=icons, builds=builds, **kwargs)
    if case == "no_icons":
        # Drop the icons layer from the manifest, not just its bytes.
        raw = json.loads(registry.raw)
        raw["layers"] = [l for l in raw["layers"]
                         if l["annotations"][storeindex.TITLE] != storeindex.ICONS]
        registry.raw = json.dumps(raw).encode()
    store = make(tmp_path, registry)
    assert store.refresh(force=True) == storeindex.SIGNATURE
    assert not (store.state_dir / "store").exists()
    assert not list(store.state_dir.glob("store.*"))


def anonymous(registry, tokens):
    """A registry factory that records the token each fetch logged in with."""
    def factory(host, repo, token):
        tokens.append(token)
        return registry
    return factory


@pytest.mark.parametrize("token", [None, ""])
def test_no_token_fetches_the_public_store_anonymously(tmp_path, token):
    # The store's packages are public: no token file (or an empty one) is
    # an anonymous fetch, verified exactly like one with a token.
    registry, _ = artifact([pull_app()])
    store = make(tmp_path, registry, token=token)
    tokens = []
    store.registry = anonymous(registry, tokens)
    assert store.refresh(force=True) is None
    assert tokens == [None]
    assert len(store.run.calls) == 1
    assert "jellyfin" in store.entries()


def test_a_private_store_refusing_an_anonymous_fetch_asks_for_a_token(tmp_path):
    registry, _ = artifact([pull_app()])
    registry.fail_manifest = oci.RefusedError("registry answered 401")
    assert make(tmp_path, registry, token=None).refresh(force=True) == storeindex.TOKEN_ERROR
    # With a token the same refusal is not a token problem the household can
    # fix by typing one: it is the store being out of reach.
    registry.fail_manifest = oci.RefusedError("registry answered 403")
    assert make(tmp_path / "t", registry).refresh(force=True) == storeindex.UNREACHABLE


def test_a_token_saved_after_a_failed_fetch_is_used_at_once(tmp_path):
    # A private store refused the anonymous fetch and the owner then runs
    # ./couchdogs store-token: the next look must fetch, not wait out the
    # ten-minute retry.
    clock = [1000.0]
    registry, _ = artifact([pull_app()])
    refusing, _ = artifact([pull_app()])
    refusing.fail_manifest = oci.RefusedError("registry answered 401")
    store = make(tmp_path, registry, token=None, clock=lambda: clock[0])
    store.registry = lambda host, repo, token: registry if token else refusing
    assert store.refresh(force=True) == storeindex.TOKEN_ERROR
    clock[0] += storeindex.RETRY_SECONDS + 1
    assert store.refresh() == storeindex.TOKEN_ERROR  # second miss: ten minutes now
    clock[0] += 1
    assert store.refresh() == storeindex.TOKEN_ERROR  # not due, no token
    store.token_path.write_text("t0ken\n")
    assert store.refresh() is None
    assert len(registry.refs) == 1


def test_a_network_error_is_the_last_list(tmp_path, capsys):
    registry, _ = artifact([pull_app()])
    registry.fail_manifest = oci.RegistryError("registry not reachable (URLError)")
    store = make(tmp_path, registry)
    assert store.refresh(force=True) == storeindex.UNREACHABLE
    assert "not reachable" in capsys.readouterr().err
    assert not (store.state_dir / "store").exists()


def test_the_token_stays_out_of_argv_env_and_logs(tmp_path, capsys):
    store, _, _ = good(tmp_path)
    (call,) = store.run.calls
    assert TOKEN not in " ".join(call["argv"])
    assert all(TOKEN not in value for key, value in call["env"].items()
               if key != "DOCKER_CONFIG")
    assert TOKEN not in capsys.readouterr().err
    # It does reach cosign, in the temporary config only.
    import base64
    auth = json.loads(call["config"])["auths"]["ghcr.io"]["auth"]
    assert base64.b64decode(auth) == f"couchdogs:{TOKEN}".encode()


def test_the_config_folder_is_removed_after_a_failed_verify(tmp_path):
    registry, _ = artifact([pull_app()])
    run = FakeRun(code=1)
    store = make(tmp_path, registry, run=run)
    assert store.refresh(force=True) == storeindex.SIGNATURE
    (call,) = run.calls
    assert not call["folder"].exists()
    assert not (store.state_dir / "store").exists()


def test_a_verify_that_could_not_reach_the_registry_is_the_network_line(tmp_path):
    registry, _ = artifact([pull_app()])
    run = FakeRun(raises=subprocess.TimeoutExpired("cosign", 120))
    store = make(tmp_path, registry, run=run)
    assert store.refresh(force=True) == storeindex.UNREACHABLE
    assert store.refresh(force=True) == storeindex.UNREACHABLE  # nothing cached


def test_verify_never_puts_the_token_in_its_error():
    run = FakeRun(code=1)
    with pytest.raises(storeindex.VerifyError) as caught:
        storeindex.verify(f"{INDEX}@sha256:{'0' * 64}", TOKEN, run=run)
    assert str(caught.value) == storeindex.SIGNATURE
    assert TOKEN not in str(caught.value)


def test_refresh_runs_once_per_ten_minutes_unless_forced(tmp_path):
    clock = [1000.0]
    registry, _ = artifact([pull_app()])
    store = make(tmp_path, registry, clock=lambda: clock[0])
    assert store.refresh(force=True) is None
    calls = len(registry.refs)
    clock[0] += storeindex.REFRESH_SECONDS - 1
    store.refresh()
    assert len(registry.refs) == calls
    clock[0] += 2
    store.refresh()
    assert len(registry.refs) == calls + 1
    store.refresh(force=True)
    assert len(registry.refs) == calls + 2


def test_a_failed_refresh_keeps_the_last_list(tmp_path):
    store, _, _ = good(tmp_path)
    registry, _ = artifact([pull_app()])
    registry.fail_manifest = oci.RegistryError("registry answered 401")
    store.registry = lambda host, repo, token: registry
    assert store.refresh(force=True) == storeindex.UNREACHABLE
    recipes, errors, icons, builds, error = store.load()
    assert set(recipes) == {"jellyfin", "plex"} and errors == []
    assert error == storeindex.UNREACHABLE


def test_a_staging_folder_is_its_own_and_nothing_is_left_behind(tmp_path):
    store = make(tmp_path, None)
    registry, _ = artifact([pull_app()])
    store.registry = lambda host, repo, token: registry
    assert store.refresh(force=True) is None
    # The cache is the only store.* folder left: the staging folder was
    # renamed into place, not copied over a fixed store.new.
    assert [p.name for p in store.state_dir.glob("store.*")] == []
    assert (store.state_dir / "store" / "serial").exists()


def test_pubkey_comes_from_the_environment(tmp_path):
    registry, _ = artifact([pull_app()])
    run = FakeRun()
    store = make(tmp_path, registry, run=run, extra={"STORE_PUBKEY": "/keys/store.pub"})
    store.refresh(force=True)
    assert run.calls[0]["argv"][3] == "/keys/store.pub"


def test_load_without_a_cache_is_empty(tmp_path):
    store = make(tmp_path, None, token=None)
    recipes, errors, icons, builds, error = store.load()
    assert recipes == {} and icons == {} and builds == {}
    assert errors == [] and error is None


def test_a_missing_index_setting_fetches_nothing(tmp_path):
    store = make(tmp_path, None, extra={"STORE_INDEX": ""})
    store.registry = lambda *a: (_ for _ in ()).throw(AssertionError("fetched without an index"))
    assert store.refresh(force=True) == storeindex.NOT_SETUP
    # No last list exists: saying one is being kept would be a lie.
    assert "last list" not in store.offline_error()


def test_entries_gives_the_source_and_the_image_per_app(tmp_path):
    store, _, _ = good(tmp_path)
    entries = store.entries()
    assert set(entries) == {"jellyfin", "plex"}
    assert entries["jellyfin"]["source"] == "b" * 64
    assert entries["jellyfin"]["image"] == PULL_IMAGE
    assert entries["plex"]["image"] is None


def test_save_token_is_one_private_line_and_leaves_nothing_behind(tmp_path):
    path = storeindex.save_token(tmp_path / "state", "abc123\n")
    assert path == tmp_path / "state" / "store-token"
    assert path.read_text() == "abc123\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert list((tmp_path / "state").glob(".store-token.*")) == []


@pytest.mark.parametrize("token", ["", "   ", "two words", "tab\there"])
def test_save_token_refuses_a_token_that_is_not_one_word(tmp_path, token):
    with pytest.raises(ValueError, match="one line"):
        storeindex.save_token(tmp_path / "state", token)
    assert not (tmp_path / "state" / "store-token").exists()


def test_the_token_cli_reads_stdin_writes_600_and_never_echoes(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr("sys.stdin", io.StringIO("pat-from-stdin\nignored after\n"))
    assert storeindex.main(["token"]) == 0
    path = tmp_path / "state" / "store-token"
    assert path.read_text() == "pat-from-stdin\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    out, err = capsys.readouterr()
    assert "pat-from-stdin" not in out + err
    assert str(path) in out


def test_the_token_cli_with_no_token_says_so(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr("sys.stdin", io.StringIO("\n"))
    assert storeindex.main(["token"]) == 1
    assert not (tmp_path / "state" / "store-token").exists()
    assert "store-token:" in capsys.readouterr().err


def test_the_token_cli_usage_is_stdin_only(capsys):
    assert storeindex.main([]) == 2
    assert "stdin" in capsys.readouterr().err


class BlockingRegistry(FakeRegistry):
    """A registry whose manifest call waits until the test lets it go."""

    def __init__(self, raw, blobs):
        super().__init__(raw, blobs)
        self.started = threading.Event()
        self.release = threading.Event()
        self.manifest_calls = 0

    def manifest(self, ref):
        self.manifest_calls += 1
        self.started.set()
        assert self.release.wait(10), "the test never let the fetch go"
        return super().manifest(ref)


def test_a_second_ask_never_starts_a_second_fetch_at_once(tmp_path):
    registry, _ = artifact([pull_app()])
    blocking = BlockingRegistry(registry.raw, registry.blobs)
    store = make(tmp_path, blocking)
    assert store.start_refresh(force=True) is True
    assert blocking.started.wait(5)
    # A page asking now gets the cache at once; the fetch in flight is not
    # duplicated, and nothing here waits for the network.
    began = time.monotonic()
    assert store.start_refresh(force=True) is False
    assert store.refresh(force=True) is None
    assert time.monotonic() - began < 2
    assert blocking.manifest_calls == 1
    blocking.release.set()
    deadline = time.monotonic() + 10
    while store._lock.locked() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not store._lock.locked()
    assert blocking.manifest_calls == 1
    assert (store.state_dir / "store" / "index.json").is_file()


def test_start_refresh_skips_a_fetch_that_is_not_due(tmp_path):
    clock = [1000.0]
    registry, _ = artifact([pull_app()])
    store = make(tmp_path, registry, clock=lambda: clock[0])
    assert store.refresh(force=True) is None
    assert store.start_refresh() is False
    assert len(registry.refs) == 1
    clock[0] += storeindex.REFRESH_SECONDS + 1
    assert store.start_refresh() is True
    deadline = time.monotonic() + 5
    while (len(registry.refs) < 2 and time.monotonic() < deadline):
        time.sleep(0.01)
    assert len(registry.refs) == 2


# --- The store contract and the fetch's own failures (review) -----------------

def test_a_build_layer_outside_its_app_is_refused(tmp_path):
    registry, _ = artifact([built_app()],
                           builds={"plex": tarball({"steam/Dockerfile": b"FROM x\n"})})
    store = make(tmp_path, registry)
    assert store.refresh(force=True) == storeindex.SIGNATURE
    assert not (store.state_dir / "store").exists()


def test_an_icon_layer_outside_the_index_ids_is_refused(tmp_path):
    registry, _ = artifact([pull_app()], icons=tarball({"other/logo.svg": b"<svg/>"}))
    store = make(tmp_path, registry)
    assert store.refresh(force=True) == storeindex.SIGNATURE
    assert not (store.state_dir / "store").exists()


def test_a_manifest_that_is_json_but_not_an_object_is_refused_cleanly(tmp_path, capsys):
    registry, _ = artifact([pull_app()])
    registry.raw = b"[]"  # a list: `.get` would raise and kill the thread
    store = make(tmp_path, registry)
    assert store.refresh(force=True) == storeindex.SIGNATURE
    assert "not an object" in capsys.readouterr().err
    assert not (store.state_dir / "store").exists()


def test_an_unexpected_failure_is_logged_and_recorded_not_raised(tmp_path, monkeypatch, capsys):
    registry, _ = artifact([pull_app()])
    store = make(tmp_path, registry)

    def broken(token):
        raise RuntimeError("a bug in the fetch")
    monkeypatch.setattr(store, "_fetch", broken)
    assert store.refresh(force=True) == storeindex.SIGNATURE
    assert "unexpectedly" in capsys.readouterr().err


def test_a_failed_fetch_is_retried_in_a_minute_then_waits_ten(tmp_path):
    clock = [1000.0]
    registry, _ = artifact([pull_app()])
    registry.fail_manifest = oci.RegistryError("registry answered 500")
    store = make(tmp_path, registry, clock=lambda: clock[0])
    assert store.refresh() == storeindex.UNREACHABLE
    clock[0] += storeindex.RETRY_SECONDS - 1
    assert store.refresh() == storeindex.UNREACHABLE  # not due yet
    assert len(registry.refs) == 1
    clock[0] += 2
    assert store.refresh() == storeindex.UNREACHABLE  # the quick retry
    assert len(registry.refs) == 2
    # That failed too: back to the normal ten minutes.
    clock[0] += storeindex.RETRY_SECONDS + 1
    assert store.refresh() == storeindex.UNREACHABLE
    assert len(registry.refs) == 2
    clock[0] += storeindex.REFRESH_SECONDS
    assert store.refresh() == storeindex.UNREACHABLE
    assert len(registry.refs) == 3


def test_a_good_fetch_after_a_failure_clears_the_backoff(tmp_path):
    clock = [1000.0]
    registry, _ = artifact([pull_app()])
    registry.fail_manifest = oci.RegistryError("registry answered 500")
    store = make(tmp_path, registry, clock=lambda: clock[0])
    assert store.refresh() == storeindex.UNREACHABLE
    registry.fail_manifest = None
    clock[0] += storeindex.RETRY_SECONDS + 1
    assert store.refresh() is None
    clock[0] += storeindex.RETRY_SECONDS + 1
    assert store.refresh() is None  # a good fetch waits the normal ten minutes
    assert len(registry.refs) == 2


def test_the_token_cli_reads_without_echo_on_a_terminal(tmp_path, monkeypatch, capsys):
    # A terminal would echo a pasted token; getpass reads it without echo.
    monkeypatch.setenv("STATE_DIR", str(tmp_path / "state"))

    class Tty(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr("sys.stdin", Tty(""))
    prompts = []
    monkeypatch.setattr("getpass.getpass",
                        lambda prompt="": prompts.append(prompt) or "typed-at-a-tty")
    assert storeindex.main(["token"]) == 0
    assert prompts == ["Store token: "]
    assert (tmp_path / "state" / "store-token").read_text() == "typed-at-a-tty\n"
    assert "typed-at-a-tty" not in capsys.readouterr().out
