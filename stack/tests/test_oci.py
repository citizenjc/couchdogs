import base64
import hashlib
import io
import json
import urllib.error
import urllib.request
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
CHALLENGE = (f'Bearer realm="https://{HOST}/token",service="{HOST}",'
             f'scope="repository:{REPO}:pull"')
TOKEN_BODY = json.dumps({"token": "bearer-1"}).encode()
MANIFEST_PATH = f"/v2/{REPO}/manifests/latest"
BLOB_PATH = f"/v2/{REPO}/blobs/{BLOB_DIGEST}"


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
    """A urllib opener over routes: path -> (status, body, headers) or a list
    of those, taken in order (the last one repeats)."""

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
        if isinstance(route, list):
            route = route.pop(0) if len(route) > 1 else route[0]
        if isinstance(route, Exception):
            raise route
        return Response(*route)


def challenged(**over):
    """GHCR's flow: a 401 with a challenge, then the answer."""
    routes = {
        "/token": (200, TOKEN_BODY, {}),
        MANIFEST_PATH: [(401, b"{}", {"WWW-Authenticate": CHALLENGE}),
                        (200, MANIFEST, {"Content-Type": oci.MANIFEST_TYPES[0]})],
        BLOB_PATH: [(401, b"{}", {"WWW-Authenticate": CHALLENGE}),
                    (200, BLOB, {"Content-Length": str(len(BLOB))})],
    }
    routes.update(over)
    return routes


def test_a_401_challenge_gets_a_token_then_the_manifest():
    opener = Fake(challenged())
    digest, raw, media = oci.Registry(HOST, REPO, TOKEN, opener=opener).manifest("latest")

    assert [call["path"] for call in opener.calls] == [MANIFEST_PATH, "/token", MANIFEST_PATH]
    token_call = opener.calls[1]
    assert parse_qs(token_call["query"]) == {"service": [HOST],
                                             "scope": [f"repository:{REPO}:pull"]}
    assert token_call["headers"]["Authorization"].startswith("Basic ")
    # GHCR accepts any username; the PAT is the password.
    assert base64.b64decode(token_call["headers"]["Authorization"].split()[1]) == f"couchdogs:{TOKEN}".encode()
    assert opener.calls[2]["headers"]["Authorization"] == "Bearer bearer-1"
    assert digest == MANIFEST_DIGEST and raw == MANIFEST and media == oci.MANIFEST_TYPES[0]


def test_a_registry_that_answers_without_a_challenge_gets_no_token():
    # plain registry:2, and the public store later: no 401, no login.
    opener = Fake({MANIFEST_PATH: (200, MANIFEST, {"Content-Type": oci.MANIFEST_TYPES[0]})})
    oci.Registry(HOST, REPO, TOKEN, opener=opener).manifest("latest")
    assert [call["path"] for call in opener.calls] == [MANIFEST_PATH]
    assert "Authorization" not in opener.calls[0]["headers"]


def test_the_token_is_reused_for_the_next_request():
    opener = Fake(challenged(**{BLOB_PATH: (200, BLOB, {"Content-Length": str(len(BLOB))})}))
    registry = oci.Registry(HOST, REPO, TOKEN, opener=opener)
    registry.manifest("latest")
    registry.blob(BLOB_DIGEST)
    assert [call["path"] for call in opener.calls] == [
        MANIFEST_PATH, "/token", MANIFEST_PATH, BLOB_PATH]
    assert opener.calls[-1]["headers"]["Authorization"] == "Bearer bearer-1"


def test_the_token_travels_only_to_the_registry_and_never_in_a_url():
    opener = Fake(challenged())
    oci.Registry(HOST, REPO, TOKEN, opener=opener).manifest("latest")
    for call in opener.calls:
        assert TOKEN not in call["url"] and TOKEN not in call["query"]
        auth = call["headers"].get("Authorization", "")
        if TOKEN in auth:
            # Only the Basic login to the registry's own realm carries it.
            assert call["path"] == "/token"


@pytest.mark.parametrize("realm", [
    "https://evil.example/token",  # another host
    "http://ghcr.io/token",  # another scheme, same host
])
def test_a_login_realm_on_another_host_is_refused(realm):
    challenge = f'Bearer realm="{realm}",service="{HOST}",scope="repository:{REPO}:pull"'
    opener = Fake({MANIFEST_PATH: (401, b"{}", {"WWW-Authenticate": challenge})})
    with pytest.raises(oci.RegistryError, match="realm"):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).manifest("latest")
    # The PAT went nowhere: no login request at all.
    assert [call["path"] for call in opener.calls] == [MANIFEST_PATH]


def test_a_challenge_that_is_not_bearer_is_refused():
    opener = Fake({MANIFEST_PATH: (401, b"{}", {"WWW-Authenticate": 'Basic realm="x"'})})
    with pytest.raises(oci.RegistryError, match="not a bearer token"):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).manifest("latest")


def test_one_retry_only_then_the_error():
    opener = Fake({
        "/token": (200, TOKEN_BODY, {}),
        MANIFEST_PATH: (401, b"{}", {"WWW-Authenticate": CHALLENGE}),
    })
    with pytest.raises(oci.RegistryError, match="401"):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).manifest("latest")
    assert [call["path"] for call in opener.calls] == [MANIFEST_PATH, "/token", MANIFEST_PATH]


@pytest.mark.parametrize("routes", [
    {"/token": (403, b"{}", {}), MANIFEST_PATH: (401, b"{}", {"WWW-Authenticate": CHALLENGE})},
    {"/token": (200, TOKEN_BODY, {}), MANIFEST_PATH: (401, b"{}", {"WWW-Authenticate": CHALLENGE})},
    {MANIFEST_PATH: (403, b"{}", {})},
])
def test_a_registry_that_says_no_is_a_refusal(routes):
    # How a private store answers an anonymous pull: the store tells this
    # apart from a registry that is down, to ask for a token.
    with pytest.raises(oci.RefusedError):
        oci.Registry(HOST, REPO, opener=Fake(routes)).manifest("latest")


def test_a_server_error_is_not_a_refusal():
    with pytest.raises(oci.RegistryError) as e:
        oci.Registry(HOST, REPO, opener=Fake({MANIFEST_PATH: (500, b"", {})})).manifest("latest")
    assert not isinstance(e.value, oci.RefusedError)


def test_anonymous_login_when_there_is_no_pat():
    opener = Fake(challenged())
    oci.Registry(HOST, REPO, opener=opener).manifest("latest")
    assert "Authorization" not in opener.calls[1]["headers"]
    assert opener.calls[2]["headers"]["Authorization"] == "Bearer bearer-1"


def test_every_request_carries_a_timeout():
    opener = Fake(challenged())
    registry = oci.Registry(HOST, REPO, TOKEN, opener=opener)
    registry.manifest("latest")
    registry.blob(BLOB_DIGEST)
    assert all(call["timeout"] == oci.TIMEOUT for call in opener.calls)


def test_a_loopback_registry_is_plain_http_and_everything_else_https():
    opener = Fake({MANIFEST_PATH: (200, MANIFEST, {"Content-Type": oci.MANIFEST_TYPES[0]})})
    oci.Registry("127.0.0.1:5000", REPO, opener=opener).manifest("latest")
    assert opener.calls[0]["url"].startswith("http://127.0.0.1:5000/")
    assert oci.plain_http("localhost:5000") and oci.plain_http("127.0.0.1:5000")
    assert not oci.plain_http(HOST) and not oci.plain_http("127.0.0.1.example.com")


def test_a_real_host_is_never_plain_http():
    opener = Fake({MANIFEST_PATH: (200, MANIFEST, {"Content-Type": oci.MANIFEST_TYPES[0]})})
    oci.Registry(HOST, REPO, opener=opener).manifest("latest")
    assert opener.calls[0]["url"].startswith(f"https://{HOST}/")


def test_manifest_by_digest_must_match_its_bytes():
    # A moved tag or a switched blob would show up exactly here.
    digest_path = f"/v2/{REPO}/manifests/{MANIFEST_DIGEST}"
    other_path = f"/v2/{REPO}/manifests/sha256:{'0' * 64}"
    opener = Fake({
        digest_path: (200, MANIFEST, {"Content-Type": oci.MANIFEST_TYPES[0]}),
        other_path: (200, MANIFEST, {"Content-Type": oci.MANIFEST_TYPES[0]}),
    })
    registry = oci.Registry(HOST, REPO, TOKEN, opener=opener)
    assert registry.manifest(MANIFEST_DIGEST)[0] == MANIFEST_DIGEST
    with pytest.raises(oci.DigestError) as caught:
        registry.manifest("sha256:" + "0" * 64)
    assert "0" * 64 in str(caught.value)


def test_a_manifest_that_is_not_an_oci_manifest_is_refused():
    opener = Fake({MANIFEST_PATH: (
        200, MANIFEST, {"Content-Type": "application/vnd.docker.distribution.manifest.v2+json"})})
    with pytest.raises(oci.RegistryError, match="not an OCI manifest"):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).manifest("latest")


def test_a_manifest_without_a_content_type_uses_its_own_media_type():
    opener = Fake({MANIFEST_PATH: (200, MANIFEST, {})})
    assert oci.Registry(HOST, REPO, TOKEN, opener=opener).manifest("latest")[2] == oci.MANIFEST_TYPES[0]


def test_blob_is_hashed_before_it_is_returned():
    opener = Fake({BLOB_PATH: (200, BLOB + b" tampered", {})})
    with pytest.raises(oci.DigestError):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).blob(BLOB_DIGEST)


def test_a_blob_over_the_cap_is_refused():
    opener = Fake({BLOB_PATH: (200, BLOB, {})})
    # The cap counts the bytes read, not only a declared size.
    with pytest.raises(oci.RegistryError, match="cap"):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).blob(BLOB_DIGEST, max_bytes=4)
    with pytest.raises(oci.RegistryError, match="cap"):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).blob(BLOB_DIGEST, max_bytes=len(BLOB) - 1)


def test_a_declared_size_over_the_cap_is_refused_before_reading():
    opener = Fake({BLOB_PATH: (200, b"", {"Content-Length": "999999999"})})
    with pytest.raises(oci.RegistryError, match="cap"):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).blob(BLOB_DIGEST)


def test_an_unreachable_registry_is_a_short_error():
    opener = Fake({MANIFEST_PATH: urllib.error.URLError("down")})
    with pytest.raises(oci.RegistryError, match="not reachable"):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).manifest("latest")


def test_a_token_endpoint_without_a_token_is_refused():
    opener = Fake(challenged(**{"/token": (200, b"{}", {})}))
    with pytest.raises(oci.RegistryError, match="gave no token"):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).manifest("latest")


def test_a_blob_digest_that_is_not_sha256_is_refused():
    opener = Fake(challenged())
    with pytest.raises(oci.RegistryError, match="not a sha256 digest"):
        oci.Registry(HOST, REPO, TOKEN, opener=opener).blob("latest")
    assert opener.calls == []


def test_a_redirect_to_another_host_drops_the_token():
    # GHCR sends a blob to a signed CDN URL; the PAT must not travel there.
    handler = oci._Redirects()
    request = urllib.request.Request(f"https://{HOST}/v2/x/blobs/sha256:" + "0" * 64,
                                     headers={"Authorization": "Bearer bearer-1"})
    moved = handler.redirect_request(request, None, 302, "Found", {},
                                     "https://pkg-containers.example.com/signed")
    assert moved is not None and "Authorization" not in moved.headers
    same = handler.redirect_request(request, None, 302, "Found", {},
                                    f"https://{HOST}/v2/x/blobs/sha256:" + "0" * 64)
    assert same is not None and same.headers["Authorization"] == "Bearer bearer-1"


def test_a_real_http_server_401_challenge_reaches_the_login():
    # The fake opener above returns 401s as responses; real urllib raises
    # HTTPError on a 401, so this runs the default opener against a real
    # server on loopback to keep the challenge path honest.
    import http.server
    import threading

    manifest = json.dumps({"mediaType": oci.MANIFEST_TYPES[0], "layers": []}).encode()
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            port = self.server.server_address[1]
            seen.append((self.path, self.headers.get("Authorization")))
            if self.path.startswith("/token"):
                body = json.dumps({"token": "bearer-1"}).encode()
                self.send_response(200)
            elif self.headers.get("Authorization") == "Bearer bearer-1":
                body = manifest
                self.send_response(200)
                self.send_header("Content-Type", oci.MANIFEST_TYPES[0])
            else:
                body = b"{}"
                self.send_response(401)
                self.send_header("WWW-Authenticate",
                                 f'Bearer realm="http://127.0.0.1:{port}/token",service="t"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        registry = oci.Registry(f"127.0.0.1:{server.server_address[1]}", "store/index", "pat")
        digest, raw, _ = registry.manifest("latest")
    finally:
        server.shutdown()
        server.server_close()
    assert raw == manifest
    assert digest == "sha256:" + hashlib.sha256(manifest).hexdigest()
    assert [path.split("?")[0] for path, _ in seen] == [
        "/v2/store/index/manifests/latest", "/token", "/v2/store/index/manifests/latest"]


def test_a_manifest_over_the_cap_is_refused_after_reading_one_byte_past_it():
    huge = json.dumps({"mediaType": oci.MANIFEST_TYPES[0], "padding": "a" * oci.MANIFEST_LIMIT}).encode()
    opener = Fake({MANIFEST_PATH: (200, huge, {"Content-Type": oci.MANIFEST_TYPES[0]})})
    with pytest.raises(oci.RegistryError, match="cap"):
        oci.Registry(HOST, REPO, opener=opener).manifest("latest")
