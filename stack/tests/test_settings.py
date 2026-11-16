"""stack/runner/settings.py: the household's runner settings file (M6c3)."""
import json

import pytest

from settings import Settings


def test_default_is_everyone(tmp_path):
    assert Settings(tmp_path / "settings.json").shared_control == "everyone"


def test_round_trip_and_atomic_write(tmp_path):
    path = tmp_path / "state" / "settings.json"
    s = Settings(path)
    s.set_shared_control("starter")
    assert Settings(path).shared_control == "starter"
    assert json.loads(path.read_text()) == {"shared_control": "starter"}
    # The temp file is renamed over it, none left behind.
    assert [p.name for p in path.parent.iterdir()] == ["settings.json"]


@pytest.mark.parametrize("text", ["not json", "[1]", "{}", '{"shared_control": "nobody"}',
                                  '{"shared_control": 3}', ""])
def test_junk_file_or_unknown_value_is_everyone_and_logged(tmp_path, capsys, text):
    path = tmp_path / "settings.json"
    path.write_text(text)
    assert Settings(path).shared_control == "everyone"
    assert capsys.readouterr().err.count("\n") == 1


def test_non_utf8_bytes_are_everyone_and_logged(tmp_path, capsys):
    path = tmp_path / "settings.json"
    path.write_bytes(b'\xff\xfe{"shared_control": "ask"}')
    s = Settings(path)
    assert s.shared_control == "everyone"
    assert s.shared_control == "everyone"  # polled again: still one line
    assert capsys.readouterr().err.count("\n") == 1


def test_unreadable_file_is_everyone(tmp_path, capsys):
    path = tmp_path / "settings.json"
    path.mkdir()  # reading a directory fails
    assert Settings(path).shared_control == "everyone"
    assert "settings" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["nobody", None, 1, ["everyone"], ""])
def test_bad_value_is_refused_and_changes_nothing(tmp_path, value):
    path = tmp_path / "settings.json"
    s = Settings(path)
    s.set_shared_control("starter")
    with pytest.raises(ValueError):
        s.set_shared_control(value)
    assert s.shared_control == "starter"


def test_every_value_is_storable(tmp_path):
    s = Settings(tmp_path / "settings.json")
    for value in ("everyone", "starter", "ask"):
        s.set_shared_control(value)
        assert Settings(tmp_path / "settings.json").shared_control == value


def test_a_bad_file_logs_once_per_content_not_per_read(tmp_path, capsys):
    path = tmp_path / "settings.json"
    s = Settings(path)
    path.write_text("junk")
    for _ in range(5):
        assert s.shared_control == "everyone"
    assert capsys.readouterr().err.count("\n") == 1
    path.write_text('{"shared_control": "nobody"}')
    s.shared_control
    s.shared_control
    assert capsys.readouterr().err.count("\n") == 1
