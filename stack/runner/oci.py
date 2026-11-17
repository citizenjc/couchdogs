"""A small read-only OCI registry client for the store (ADR 0030).

Only what the store needs: a bearer token for one repository's pulls, a
manifest by tag or digest, and a blob by digest. Standard library only, like
dockerapi.py, because the runner image carries no registry client.

The digest of a manifest is always computed from the bytes this client read,
and a blob's bytes are always hashed before they are returned: a store is
only trusted when what was verified and what is used are the same bytes. The
token is never written into a URL, an exception or a log line here.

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


class RegistryError(Exception):
    """A registry or token refused or could not be read, with a short reason.

    The text never holds the token: it goes in a header, never in a URL, and
    nothing here logs.
    """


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
        self._bearer: str | None = None

    def _open(self, url: str, headers: dict[str, str]):
        request = urllib.request.Request(url, headers=headers)
        try:
            return self.opener(request, timeout=TIMEOUT)
        except urllib.error.HTTPError as e:
            e.close()
            raise RegistryError(f"registry answered {e.code}") from None
        except (urllib.error.URLError, OSError) as e:
            raise RegistryError(f"registry not reachable ({e.__class__.__name__})") from None

    def _json(self, url: str, headers: dict[str, str], what: str) -> dict:
        response = self._open(url, headers)
        try:
            if getattr(response, "status", 200) != 200:
                raise RegistryError(f"registry answered {response.status} for the {what}")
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

    def _bearer_token(self) -> str:
        """The pull token for this repository, asking once and caching it.

        Anonymous (no PAT) is allowed: the store may become public later.
        """
        if self._bearer is None:
            query = urllib.parse.urlencode(
                {"service": self.host, "scope": f"repository:{self.repo}:pull"})
            headers = {"Accept": "application/json"}
            if self.token:
                headers["Authorization"] = _basic(self.token)
            data = self._json(f"https://{self.host}/token?{query}", headers, "token")
            bearer = data.get("token") or data.get("access_token")
            if not isinstance(bearer, str) or not bearer:
                raise RegistryError("the token endpoint gave no token")
            self._bearer = bearer
        return self._bearer

    def manifest(self, ref: str) -> tuple[str, bytes, str]:
        """(digest, bytes, media type) for a tag or a digest.

        A digest ref must match the bytes the registry sent, or the address
        and the content would disagree, which is exactly what a moved tag or
        a switch would look like.
        """
        bearer = self._bearer_token()
        url = (f"https://{self.host}/v2/{self.repo}/manifests/"
               f"{urllib.parse.quote(ref, safe=':@')}")
        response = self._open(url, {"Authorization": f"Bearer {bearer}", "Accept": ACCEPT})
        try:
            if getattr(response, "status", 200) != 200:
                raise RegistryError(f"registry answered {response.status} for the manifest")
            raw = response.read()
            header_media = _header(getattr(response, "headers", None), "Content-Type")
        finally:
            _close(response)
        if len(raw) > MANIFEST_LIMIT:
            raise RegistryError(f"the manifest is {len(raw)} bytes, over the {MANIFEST_LIMIT} cap")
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
        bearer = self._bearer_token()
        url = f"https://{self.host}/v2/{self.repo}/blobs/{digest}"
        response = self._open(url, {"Authorization": f"Bearer {bearer}"})
        try:
            if getattr(response, "status", 200) != 200:
                raise RegistryError(f"registry answered {response.status} for the blob")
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
