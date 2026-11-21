import json

from couchdogs_launcher import state

SAVED = {"server_name": "Living room", "address": "192.0.2.10", "moonlight": ["moonlight"]}


def test_load_missing_file_is_no_saved_server(tmp_path):
    assert state.load(tmp_path / "couchdogs-launcher.json") == {}


def test_load_corrupt_file_is_no_saved_server(tmp_path):
    path = tmp_path / "couchdogs-launcher.json"
    path.write_text("{not json", encoding="utf-8")
    assert state.load(path) == {}


def test_load_empty_file_is_no_saved_server(tmp_path):
    path = tmp_path / "couchdogs-launcher.json"
    path.write_text("", encoding="utf-8")
    assert state.load(path) == {}


def test_load_partial_file_is_no_saved_server(tmp_path):
    # A half-written or hand-edited file without all three keys reads as
    # "no saved server" rather than crashing the launcher.
    path = tmp_path / "couchdogs-launcher.json"
    path.write_text(json.dumps({"server_name": "Living room"}), encoding="utf-8")
    assert state.load(path) == {}


def test_load_wrong_types_is_no_saved_server(tmp_path):
    path = tmp_path / "couchdogs-launcher.json"
    path.write_text(json.dumps({"server_name": 5, "address": "192.0.2.10", "moonlight": ["moonlight"]}), encoding="utf-8")
    assert state.load(path) == {}
    path.write_text(json.dumps({"server_name": "n", "address": "a", "moonlight": "moonlight"}), encoding="utf-8")
    assert state.load(path) == {}
    path.write_text(json.dumps(["not", "a", "dict"]), encoding="utf-8")
    assert state.load(path) == {}


def test_load_empty_values_is_no_saved_server(tmp_path):
    path = tmp_path / "couchdogs-launcher.json"
    for data in (
        {"server_name": "", "address": "192.0.2.10", "moonlight": ["moonlight"]},
        {"server_name": "n", "address": "", "moonlight": ["moonlight"]},
        {"server_name": "n", "address": "a", "moonlight": []},
        {"server_name": "n", "address": "a", "moonlight": [""]},
    ):
        path.write_text(json.dumps(data), encoding="utf-8")
        assert state.load(path) == {}


def test_load_round_trip(tmp_path):
    path = tmp_path / "couchdogs-launcher.json"
    state.save(path, SAVED)
    assert state.load(path) == SAVED


def test_load_drops_extra_keys(tmp_path):
    path = tmp_path / "couchdogs-launcher.json"
    path.write_text(json.dumps({**SAVED, "last_seen": "anything"}), encoding="utf-8")
    assert state.load(path) == SAVED


def test_save_rewrites_a_corrupt_file(tmp_path):
    path = tmp_path / "couchdogs-launcher.json"
    path.write_text("{not json", encoding="utf-8")
    state.save(path, SAVED)
    assert state.load(path) == SAVED


def test_save_is_atomic_replace(tmp_path):
    # The old file survives a failing write: mkstemp + replace, never a
    # truncated file the next start would have to survive.
    path = tmp_path / "couchdogs-launcher.json"
    state.save(path, SAVED)
    try:
        state.save(path, {"unserializable": object()})
    except TypeError:
        pass
    assert state.load(path) == SAVED
    # and no .tmp leftovers beside it
    assert list(tmp_path.iterdir()) == [path]


def test_default_path_is_in_the_user_config_dir():
    path = state.default_path()
    assert path.name == "couchdogs-launcher.json"
    assert "couchdogs-launcher" in str(path.parent)
