import hashlib
import io
import json
from urllib.parse import parse_qs, urlsplit

import pytest

import oci

HOST = "ghcr.io"
REPO = "acme/couchdogs-store-index"
TOKEN = "s3cret-pat"
MANIFEST = json.dumps({"schemaVersion": 2, "mediaType": oci.MANIFEST_TYPES[0],
                       "artifactType": "application/vnd.couchdogs.store.index.v1",
                       "layers": []}).encode()
MANIFEST_DIGEST = "sha256:" + hashlib.sha256(MANIFEST).hexdigest()
BLOB = b"index bytes"
BLOB_DIGEST = "sha256:" + hashlib.sha256(BLOB).hexdigest()


class Response:
    def __init__(self, status, body, headers=None):
        self.status = status
        self._body = io.BytesIO(body)
        self.headers = headers or {}

    def read(self, size=-1):
        return self._body.read(size)

    def close(self):
        pass


class Fake:
    """A urllib opener over a dict of routes: path -> (status, body, headers)."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, request, timeout=None):
        url = urlsplit(request.full_url)
        self.calls.append({"url": request.full_url, "path": url.path, "query": url.query,
                           "headers": dict(request.headers), "timeout": timeout})
        route = self.routes.get(url.path)
        if route is None:
            raise AssertionError(f"no route for {url.path}")
        if isinstance(route, Exception):
            raise route
        return Response(*route)


def routes(over=None):
    base = {
        "/token": (200, json.dumps({"token": "bearer-1"}).encode(), {}),
        f"/v2/{REPO}/manifests/latest": (200, MANIFEST, {"Content-Type": oci.MANIFEST_TYPES[0]}),
        f"/v2/{REPO}/blobs/{BLOB_DIGEST}": (200, BLOB, {"Content-Length": str(len(BLOB))}),
    }
    base.update(over or {})
    return base


def test_token_exchange_then_manifest_with_bearer():
    opener = Fake(routes())
    registry = oci.Registry(HOST, REPO, TOKEN, opener=opener)
    digest, raw, media = registry.manifest("latest")

    token_call, manifest_call = opener.calls
    query = parse_qs(token_call["query"])
    assert token_call["path"] == "/token"
    assert query == {"service": [HOST], "scope": [f"repository:{REPO}:pull"]}
    assert token_call["headers"]["Authorization"].startswith("Basic ")
    assert token_call["headers"]["Authorization"] != TOKEN
    # GHCR accepts any username; the PAT is the password.
    import base64
    assert base64.b64decode(token_call["headers"]["Authorization"].split()[1]) == f"couchdogs:{TOKEN}".encode()
    assert manifest_call["headers"]["Authorization"] == "Bearer bearer-1"
    assert digest == MANIFEST_DIGEST and raw == MANIFEST and media == oci.MANIFEST_TYPES[0]


def test_anonymous_when_there_is_no_token():
    opener = Fake(routes())
    oci.Registry(HOST, REPO, opener=opener).manifest("latest")
    assert "Authorization" not in opener.calls[0]["headers"]
    assert opener.calls[1]["headers"]["Authorization"] == "Bearer bearer-1"


def test_every_request_carries_a_timeout():
    opener = Fake(routes())
    registry = oci.Registry(HOST, REPO, TOKEN, opener=opener)
    registry.manifest("latest")
    registry.blob(BLOB_DIGEST)
    assert [call["timeout"] for call in opener.calls] == [oci.TIMEOUT] * 3


def test_manifest_by_digest_must_match_its_bytes():
    # A moved tag or a switched blob would show up exactly here.
    opener = Fake(routes({
        f"/v2/{REPO}/manifests/{MANIFEST_DIGEST}": (
            200, MANIFEST, {"Content-Type": oci.MANIFEST_TYPES[0]}),
        f"/v2/{REPO}/manifests/sha256:{'0' * 64}": (
            200, MANIFEST, {"Content-Type": oci.MANIFEST_TYPES[0]}),
    }))
    registry = oci.Registry(HOST, REPO, TOKEN, opener=opener)
    assert registry.manifest(MANIFEST_DIGEST)[0] == MANIFEST_DIGEST
    with pytest.raises(oci.DigestError) as caught:
        registry.manifest("sha256:" + "0" * 64)
    assert "0" * 64 in str(caught.value)


def test_a_manifest_that_is_not_an_oci_manifest_is_refused():
    opener = Fake(routes({f"/v2/{REPO}/manifests/latest": (
        200, MANIFEST, {"Content-Type": "application/vnd.docker.distribution.manifest.v2+json"})}))
    with pytest.raises(oci.RegistryError, match="not an OCI manifest"):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).manifest("latest")


def test_a_manifest_without_a_content_type_uses_its_own_media_type():
    opener = Fake(routes({f"/v2/{REPO}/manifests/latest": (200, MANIFEST, {})}))
    assert oci.Registry(HOST, REPO, TOKEN, opener=opener).manifest("latest")[2] == oci.MANIFEST_TYPES[0]


def test_blob_is_hashed_before_it_is_returned():
    opener = Fake({
        "/token": (200, json.dumps({"token": "bearer-1"}).encode(), {}),
        f"/v2/{REPO}/blobs/{BLOB_DIGEST}": (200, BLOB + b" tampered", {}),
    })
    with pytest.raises(oci.DigestError):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).blob(BLOB_DIGEST)


def test_a_blob_over_the_cap_is_refused():
    opener = Fake({
        "/token": (200, json.dumps({"token": "bearer-1"}).encode(), {}),
        f"/v2/{REPO}/blobs/{BLOB_DIGEST}": (200, BLOB, {}),
    })
    # The cap counts the bytes read, not only a declared size.
    with pytest.raises(oci.RegistryError, match="cap"):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).blob(BLOB_DIGEST, max_bytes=4)
    with pytest.raises(oci.RegistryError, match="cap"):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).blob(BLOB_DIGEST, max_bytes=len(BLOB) - 1)


def test_a_declared_size_over_the_cap_is_refused_before_reading():
    opener = Fake({
        "/token": (200, json.dumps({"token": "bearer-1"}).encode(), {}),
        f"/v2/{REPO}/blobs/{BLOB_DIGEST}": (200, b"", {"Content-Length": "999999999"}),
    })
    with pytest.raises(oci.RegistryError, match="cap"):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).blob(BLOB_DIGEST)


def test_a_401_is_a_short_registry_error():
    opener = Fake(routes({f"/v2/{REPO}/manifests/latest": (401, b"{}", {})}))
    with pytest.raises(oci.RegistryError, match="401") as caught:
        oci.Registry(HOST, REPO, TOKEN, opener=opener).manifest("latest")
    # A reason a human can read, and never the PAT.
    assert TOKEN not in str(caught.value)


def test_an_unreachable_registry_is_a_short_error():
    import urllib.error

    opener = Fake(routes({f"/v2/{REPO}/manifests/latest": urllib.error.URLError("down")}))
    with pytest.raises(oci.RegistryError, match="not reachable"):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).manifest("latest")


def test_a_token_endpoint_without_a_token_is_refused():
    opener = Fake(routes({"/token": (200, b"{}", {})}))
    with pytest.raises(oci.RegistryError, match="gave no token"):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).manifest("latest")


def test_a_blob_digest_that_is_not_sha256_is_refused():
    opener = Fake(routes())
    with pytest.raises(oci.RegistryError, match="not a sha256 digest"):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).blob("latest")
    assert opener.calls == []


def test_a_redirect_to_another_host_drops_the_token():
    # GHCR sends a blob to a signed CDN URL; the PAT must not travel there.
    import urllib.request

    handler = oci._Redirects()
    request = urllib.request.Request(f"https://{HOST}/v2/x/blobs/sha256:" + "0" * 64,
                                     headers={"Authorization": "Bearer bearer-1"})
    moved = handler.redirect_request(request, None, 302, "Found", {},
                                     "https://pkg-containers.example.com/signed")
    assert moved is not None and "Authorization" not in moved.headers
    same = handler.redirect_request(request, None, 302, "Found", {},
                                    f"https://{HOST}/v2/x/blobs/sha256:" + "0" * 64)
    assert same is not None and same.headers["Authorization"] == "Bearer bearer-1"
