"""Finding Couchdogs servers on the LAN.

mDNS finds every Moonlight host (Couchdogs announces `_nvstream._tcp.local.`
like Wolf, `stack/server/src/main.cpp`), but only hosts whose `/serverinfo`
carries the Couchdogs marker are Couchdogs servers. The probe is a plain HTTP
GET answered before pairing, so no certificate is needed.
"""

import http.client
import socket
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass

# Moonlight's client id in the serverinfo query. Moonlight itself sends a
# per-install id; ours is a constant because the server answers it the same
# way it answers any other unknown client.
_UNIQUEID = "0123456789ABCDEF"
# A real /serverinfo is about 2 KiB; anything on the LAN answering with more
# is not a Couchdogs server and is not read into memory whole.
_MAX_BODY = 64 * 1024


@dataclass(frozen=True)
class Server:
    name: str
    address: str
    port: int


def _parse(xml_text: str) -> ET.Element | None:
    try:
        return ET.fromstring(xml_text)
    except ET.ParseError:
        return None


def is_couchdogs(xml_text: str) -> bool:
    """True when a /serverinfo body carries our marker element. Plain
    Sunshine and Wolf hosts do not have it, so they are never listed."""
    root = _parse(xml_text)
    if root is None:
        return False
    marker = root.find("Couchdogs")
    return marker is not None and marker.text == "1"


def _fetch(url: str) -> str:
    import urllib.request

    # 2 s: the server is on the LAN; anything slower is not usable for
    # streaming anyway, and a slow ask must not stall the server list.
    with urllib.request.urlopen(url, timeout=2.0) as response:
        return response.read(_MAX_BODY).decode("utf-8", "replace")


def probe(address: str, port: int = 47989, fetch=_fetch) -> Server | None:
    """Ask a host's /serverinfo; a Server when it is a Couchdogs host, None
    when it is not, or cannot be asked."""
    url = f"http://{address}:{port}/serverinfo?uniqueid={_UNIQUEID}"
    try:
        body = fetch(url)
    except (OSError, http.client.HTTPException, ValueError):
        # URLError, connection refused, timeout (OSError); a broken HTTP
        # answer (HTTPException); a typed address that makes no URL, like
        # "my box" (InvalidURL is an HTTPException, others ValueError): all
        # are "not a Couchdogs host we can use", not a crash.
        return None
    if not is_couchdogs(body):
        return None
    root = _parse(body)
    assert root is not None  # is_couchdogs already parsed it
    hostname = root.findtext("hostname") or address
    return Server(name=hostname, address=address, port=port)


def browse(seconds: float = 3.0) -> list[Server]:
    """Every Couchdogs server on the LAN, sorted by name. Browses the
    Moonlight service over mDNS, probes each host found, and keeps only the
    Couchdogs ones."""
    from zeroconf import ServiceBrowser, Zeroconf

    # Written by the browser's thread, read here only after cancel() joined it.
    hosts: dict[str, tuple[str, int]] = {}

    class Listener:
        def add_service(self, zc, type_, name):
            info = zc.get_service_info(type_, name)
            if info is not None and info.addresses:
                # The announced port is the HTTP one /serverinfo answers on.
                hosts[name] = (socket.inet_ntoa(info.addresses[0]), info.port or 47989)

        def update_service(self, zc, type_, name):
            pass

        def remove_service(self, zc, type_, name):
            pass

    zc = Zeroconf()
    try:
        browser = ServiceBrowser(zc, "_nvstream._tcp.local.", Listener())
        try:
            time.sleep(seconds)
        finally:
            # zc.close() alone leaves the browser's thread waiting on its
            # queue forever; cancel() stops and joins it, one per browse.
            browser.cancel()
    finally:
        zc.close()

    servers = [s for s in (probe(a, p) for a, p in sorted(set(hosts.values()))) if s is not None]
    return sorted(servers, key=lambda s: s.name)


def refresh_address(saved: Server, found: list[Server]) -> Server:
    """The saved server, with its address refreshed from mDNS when the
    server's address changed (DHCP). Without this a DHCP change would read
    as "server not found" although it announced itself again by name."""
    for server in found:
        if server.name == saved.name:
            return server
    return saved
