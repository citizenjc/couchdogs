"""A small read-only OCI registry client for the store (ADR 0030).

Only what the store needs: a bearer token for one repository's pulls, a
manifest by tag or digest, and a blob by digest. Standard library only, like
dockerapi.py, because the runner image carries no registry client.

The login follows the registry's own challenge: a request goes out bare, and
a 401 with `WWW-Authenticate: Bearer realm=...` is answered by a token from
that realm (Basic with the PAT when there is one, anonymous otherwise), then
one retry. A registry that takes anonymous reads (plain `registry:2`) never
asks, so it never gets a token; GHCR asks even for a public package and
gives an anonymous token. A realm on another host is refused: the PAT may
only ever go to the registry's own host.

The digest of a manifest is always computed from the bytes this client read,
and a blob's bytes are always hashed before they are returned: a store is
only trusted when what was verified and what is used are the same bytes. The
token is never written into a URL, an exception or a log line here.

Plain http is only for a loopback host, where the host's end-to-end check
runs a throwaway `registry:2`. A real host always uses https, and there is no
setting that changes that, so a PAT cannot be read off the wire.

A registry may redirect a blob to a signed URL on another host (GHCR does).
That redirect must go without the token: some storage refuses a request with
two forms of authentication, and sending our PAT to a second host would leak
it.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 30  # s per request; a store fetch must never hang the shell
BLOB_LIMIT = 64 * 1024 * 1024
MANIFEST_LIMIT = 4 * 1024 * 1024
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
# The index is an OCI artifact (oras sets artifactType on an image manifest);
# the older artifact manifest type is accepted so an oras that still writes
# one works. Anything else is not the store.
MANIFEST_TYPES = ("application/vnd.oci.image.manifest.v1+json",
                  "application/vnd.oci.artifact.manifest.v1+json")
ACCEPT = ", ".join(MANIFEST_TYPES)
# The only hosts that may be reached over plain http: the host e2e check's
# throwaway registry on loopback. A real registry host is never in here, so a
# PAT cannot travel unencrypted to one.
LOOPBACK_RE = re.compile(r"^(?:127\.0\.0\.1|localhost)(?::\d+)?$")
CHALLENGE_RE = re.compile(r'(\w+)="([^"]*)"')


def plain_http(host: str) -> bool:
    """Whether this host is the loopback case that may speak plain http."""
    return bool(LOOPBACK_RE.match(host))


class RegistryError(Exception):
    """A registry or token refused or could not be read, with a short reason.

    The text never holds the token: it goes in a header, never in a URL, and
    nothing here logs.
    """


class RefusedError(RegistryError):
    """The registry said no (401 or 403) even after its login challenge.

    Its own class so the store can tell "this store wants a token" from an
    unreachable registry: an anonymous pull of a private store ends here.
    """


def _refused(status: int, text: str) -> RegistryError:
    return (RefusedError if status in (401, 403) else RegistryError)(text)


class DigestError(RegistryError):
    """The bytes do not hash to the digest that named them.

    Its own class because it means something different from an unreachable
    registry: what arrived is not what the store signed, so it is refused as
    a failed check, not retried as a network problem.
    """


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            old = urllib.parse.urlsplit(req.full_url)
            target = urllib.parse.urlsplit(newurl)
            if (old.scheme, old.netloc) != (target.scheme, target.netloc):
                new.remove_header("Authorization")
        return new


def _default_opener():
    return urllib.request.build_opener(_Redirects()).open


def _basic(token: str) -> str:
    # GHCR takes any username with a classic PAT as the password.
    return "Basic " + base64.b64encode(f"couchdogs:{token}".encode()).decode()


def _header(headers, name: str) -> str:
    if headers is None:
        return ""
    for key in (name, name.lower(), name.title()):
        try:
            value = headers.get(key)
        except AttributeError:
            return ""
        if value:
            return str(value)
    return ""


class Registry:
    def __init__(self, host: str, repo: str, token: str | None = None, opener=None):
        self.host = host
        self.repo = repo
        self.token = token or None
        self.opener = opener or _default_opener()
        self.base = f"{'http' if plain_http(host) else 'https'}://{host}"
        self._bearer: str | None = None

    def _open(self, url: str, headers: dict[str, str]):
        request = urllib.request.Request(url, headers=headers)
        try:
            return self.opener(request, timeout=TIMEOUT)
        except urllib.error.HTTPError as e:
            if e.code == 401:
                # urllib raises on a 401, but it is the login challenge: hand
                # it back as a response so _get can read WWW-Authenticate.
                return e
            e.close()
            raise _refused(e.code, f"registry answered {e.code}") from None
        except (urllib.error.URLError, OSError) as e:
            raise RegistryError(f"registry not reachable ({e.__class__.__name__})") from None

    def _json(self, url: str, headers: dict[str, str], what: str) -> dict:
        response = self._open(url, headers)
        try:
            if getattr(response, "status", 200) != 200:
                raise _refused(response.status,
                               f"registry answered {response.status} for the {what}")
            raw = response.read()
        finally:
            _close(response)
        try:
            data = json.loads(raw)
        except ValueError:
            raise RegistryError(f"the {what} is not JSON") from None
        if not isinstance(data, dict):
            raise RegistryError(f"the {what} is not an object")
        return data

    def _challenge_token(self, challenge: str) -> str:
        """The token a 401's WWW-Authenticate challenge asks for.

        The realm must be on the registry's own scheme and host: the PAT is
        our GitHub credential, and a registry that pointed the login
        elsewhere would be asking us to hand it over.
        """
        scheme, _, params = challenge.strip().partition(" ")
        if scheme.lower() != "bearer":
            raise RegistryError("the registry asked for a login that is not a bearer token")
        fields = dict(CHALLENGE_RE.findall(params))
        realm = fields.get("realm")
        if not realm:
            raise RegistryError("the registry's login challenge has no realm")
        target = urllib.parse.urlsplit(realm)
        ours = urllib.parse.urlsplit(self.base)
        if (target.scheme, target.netloc) != (ours.scheme, ours.netloc):
            raise RegistryError(
                f"the registry's token realm is {target.netloc or realm}, not its own host")
        query = urllib.parse.parse_qsl(target.query)
        query.append(("service", fields.get("service") or self.host))
        query.append(("scope", fields.get("scope") or f"repository:{self.repo}:pull"))
        url = urllib.parse.urlunsplit((target.scheme, target.netloc, target.path,
                                       urllib.parse.urlencode(query), ""))
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = _basic(self.token)
        data = self._json(url, headers, "token")
        bearer = data.get("token") or data.get("access_token")
        if not isinstance(bearer, str) or not bearer:
            raise RegistryError("the token endpoint gave no token")
        self._bearer = bearer
        return bearer

    def _get(self, path: str, headers: dict[str, str]):
        """One GET, answering the registry's login challenge once if asked.

        A cached token is sent with the next request, so the challenge costs
        one extra round trip per process, not per call.
        """
        url = self.base + path
        headers = dict(headers)
        if self._bearer and "Authorization" not in headers:
            headers["Authorization"] = f"Bearer {self._bearer}"
        response = self._open(url, headers)
        status = getattr(response, "status", 200)
        if status == 200:
            return response
        if status != 401:
            _close(response)
            raise _refused(status, f"registry answered {status}")
        challenge = _header(getattr(response, "headers", None), "WWW-Authenticate")
        _close(response)
        bearer = self._challenge_token(challenge)
        headers["Authorization"] = f"Bearer {bearer}"
        response = self._open(url, headers)
        status = getattr(response, "status", 200)
        if status != 200:
            _close(response)
            raise _refused(status, f"registry answered {status}")
        return response

    def manifest(self, ref: str) -> tuple[str, bytes, str]:
        """(digest, bytes, media type) for a tag or a digest.

        A digest ref must match the bytes the registry sent, or the address
        and the content would disagree, which is exactly what a moved tag or
        a switch would look like.
        """
        url = (f"/v2/{self.repo}/manifests/"
               f"{urllib.parse.quote(ref, safe=':@')}")
        response = self._get(url, {"Accept": ACCEPT})
        try:
            # One byte past the cap is enough to know it is over it.
            raw = response.read(MANIFEST_LIMIT + 1)
            header_media = _header(getattr(response, "headers", None), "Content-Type")
        finally:
            _close(response)
        if len(raw) > MANIFEST_LIMIT:
            raise RegistryError(f"the manifest is over the {MANIFEST_LIMIT} byte cap")
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        if DIGEST_RE.match(ref) and ref != digest:
            raise DigestError(f"the manifest bytes hash to {digest}, not the {ref} asked for")
        media = (header_media.split(";", 1)[0].strip() or _media_in(raw))
        if media not in MANIFEST_TYPES:
            raise RegistryError(f"the manifest is {media or 'untyped'}, not an OCI manifest")
        return digest, raw, media

    def blob(self, digest: str, max_bytes: int = BLOB_LIMIT) -> bytes:
        """A blob's bytes, capped and hashed against its digest."""
        if not DIGEST_RE.match(digest):
            raise RegistryError(f"{digest!r} is not a sha256 digest")
        url = f"/v2/{self.repo}/blobs/{digest}"
        response = self._get(url, {})
        try:
            # A declared size over the cap is refused before reading it: the
            # store's own layers are small, and the runner's volume is not big.
            declared = _header(getattr(response, "headers", None), "Content-Length")
            if declared.isdigit() and int(declared) > max_bytes:
                raise RegistryError(f"the blob is {declared} bytes, over the {max_bytes} cap")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise RegistryError(f"the blob is over the {max_bytes} cap")
                chunks.append(chunk)
        except (OSError, urllib.error.URLError) as e:
            raise RegistryError(f"reading the blob failed ({e.__class__.__name__})") from None
        finally:
            _close(response)
        data = b"".join(chunks)
        found = "sha256:" + hashlib.sha256(data).hexdigest()
        if found != digest:
            raise DigestError(f"the blob bytes hash to {found}, not the {digest} asked for")
        return data


def _media_in(raw: bytes) -> str:
    """A manifest's own mediaType, for a registry that sent no Content-Type."""
    try:
        data = json.loads(raw)
    except ValueError:
        return ""
    media = data.get("mediaType") if isinstance(data, dict) else None
    return media if isinstance(media, str) else ""


def _close(response) -> None:
    close = getattr(response, "close", None)
    if close is not None:
        close()
