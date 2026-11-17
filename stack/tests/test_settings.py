"""stack/runner/settings.py: the household's runner settings file (ADR 0027)."""
import json

import pytest

from settings import Settings


def test_every_screen_takes_joins_by_default(tmp_path):
    s = Settings(tmp_path / "settings.json")
    assert s.joinable("tv") is True and s.joinable("d0123456789ab") is True


def test_round_trip_and_atomic_write(tmp_path):
    path = tmp_path / "state" / "settings.json"
    s = Settings(path)
    s.set_joinable("tv", False)
    s.set_joinable("dbeef", False)
    assert Settings(path).joinable("tv") is False
    assert json.loads(path.read_text()) == {"no_join": ["dbeef", "tv"]}
    s.set_joinable("tv", True)
    s.set_joinable("tv", True)  # twice changes nothing
    assert json.loads(path.read_text()) == {"no_join": ["dbeef"]}
    # The temp file is renamed over it, none left behind.
    assert [p.name for p in path.parent.iterdir()] == ["settings.json"]


def test_the_old_shared_control_key_is_ignored_and_kept(tmp_path):
    # Written before ADR 0027: never a reason to refuse joins, and not lost.
    path = tmp_path / "settings.json"
    path.write_text('{"shared_control": "ask"}')
    s = Settings(path)
    assert s.joinable("tv") is True
    s.set_joinable("tv", False)
    assert json.loads(path.read_text()) == {"shared_control": "ask", "no_join": ["tv"]}


@pytest.mark.parametrize("text", ["not json", "[1]", ""])
def test_junk_file_takes_joins_and_is_logged(tmp_path, capsys, text):
    path = tmp_path / "settings.json"
    path.write_text(text)
    assert Settings(path).joinable("tv") is True
    assert capsys.readouterr().err.count("\n") == 1


@pytest.mark.parametrize("text", ['{"no_join": "tv"}', '{"no_join": [3, null]}', "{}"])
def test_a_bad_no_join_value_takes_joins(tmp_path, text):
    path = tmp_path / "settings.json"
    path.write_text(text)
    assert Settings(path).joinable("tv") is True


def test_non_utf8_bytes_take_joins_and_log_once(tmp_path, capsys):
    path = tmp_path / "settings.json"
    path.write_bytes(b'\xff\xfe{"no_join": ["tv"]}')
    s = Settings(path)
    assert s.joinable("tv") is True
    assert s.joinable("tv") is True  # polled again: still one line
    assert capsys.readouterr().err.count("\n") == 1


def test_unreadable_file_takes_joins(tmp_path, capsys):
    path = tmp_path / "settings.json"
    path.mkdir()  # reading a directory fails
    assert Settings(path).joinable("tv") is True
    assert "settings" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["no", None, 1, 0, ["tv"]])
def test_a_value_that_is_not_a_bool_is_refused_and_changes_nothing(tmp_path, value):
    path = tmp_path / "settings.json"
    s = Settings(path)
    s.set_joinable("tv", False)
    with pytest.raises(ValueError):
        s.set_joinable("tv", value)
    assert s.joinable("tv") is False


def test_a_bad_file_logs_once_per_content_not_per_read(tmp_path, capsys):
    path = tmp_path / "settings.json"
    s = Settings(path)
    path.write_text("junk")
    for _ in range(5):
        assert s.joinable("tv") is True
    assert capsys.readouterr().err.count("\n") == 1
    path.write_text("[2]")
    s.joinable("tv")
    s.joinable("tv")
    assert capsys.readouterr().err.count("\n") == 1
