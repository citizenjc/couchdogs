import socket

from couchdogs_launcher import discovery

# A Couchdogs /serverinfo body: the marker element plus what the probe reads.
COUCHDOGS_INFO = """<?xml version="1.0" encoding="UTF-8"?>
<root status_code="200" uniqueid="0123456789ABCDEF" https_port="47984">
  <hostname>Living room</hostname>
  <PairStatus>0</PairStatus>
  <Couchdogs>1</Couchdogs>
</root>
"""

# A plain Sunshine /serverinfo body: same shape, no marker.
SUNSHINE_INFO = """<?xml version="1.0" encoding="UTF-8"?>
<root status_code="200" uniqueid="0123456789ABCDEF" https_port="47984">
  <hostname>Sunshine host</hostname>
  <PairStatus>0</PairStatus>
</root>
"""


def test_is_couchdogs_true():
    assert discovery.is_couchdogs(COUCHDOGS_INFO) is True


def test_is_couchdogs_false_for_sunshine():
    assert discovery.is_couchdogs(SUNSHINE_INFO) is False


def test_is_couchdogs_false_for_garbage():
    assert discovery.is_couchdogs("not xml at all") is False


def test_is_couchdogs_false_for_wrong_marker_value():
    assert discovery.is_couchdogs(COUCHDOGS_INFO.replace("<Couchdogs>1</Couchdogs>", "<Couchdogs>2</Couchdogs>")) is False


def test_probe_finds_a_couchdogs_host():
    server = discovery.probe("192.0.2.10", fetch=lambda url: COUCHDOGS_INFO)
    assert server == discovery.Server(name="Living room", address="192.0.2.10", port=47989)


def test_probe_url_shape():
    asked = []

    def fetch(url):
        asked.append(url)
        return COUCHDOGS_INFO

    discovery.probe("192.0.2.10", fetch=fetch)
    assert asked == ["http://192.0.2.10:47989/serverinfo?uniqueid=0123456789ABCDEF"]


def test_probe_skips_a_sunshine_host():
    assert discovery.probe("192.0.2.11", fetch=lambda url: SUNSHINE_INFO) is None


def test_probe_timeout_is_not_a_server():
    def fetch(url):
        raise socket.timeout("timed out")

    assert discovery.probe("192.0.2.12", fetch=fetch) is None


def test_probe_refused_is_not_a_server():
    def fetch(url):
        raise OSError("connection refused")

    assert discovery.probe("192.0.2.13", fetch=fetch) is None


def test_refresh_address_picks_up_a_dhcp_change():
    saved = discovery.Server("Living room", "192.0.2.10", 47989)
    found = [discovery.Server("Other host", "192.0.2.99", 47989), discovery.Server("Living room", "192.0.2.55", 47989)]
    assert discovery.refresh_address(saved, found) == discovery.Server("Living room", "192.0.2.55", 47989)


def test_refresh_address_keeps_saved_when_not_found():
    saved = discovery.Server("Living room", "192.0.2.10", 47989)
    found = [discovery.Server("Other host", "192.0.2.99", 47989)]
    assert discovery.refresh_address(saved, found) == saved


def test_refresh_address_keeps_saved_on_empty_browse():
    saved = discovery.Server("Living room", "192.0.2.10", 47989)
    assert discovery.refresh_address(saved, []) == saved
