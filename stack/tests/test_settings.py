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


# --- the household values (ADR 0029) -----------------------------------------

def test_the_household_values_start_at_their_defaults(tmp_path):
    s = Settings(tmp_path / "settings.json")
    assert s.group_by_kind() is False
    assert s.clock() == "24h"
    assert s.button_labels() == "auto"


def test_the_button_labels_round_trip_and_refuse_unknown_families(tmp_path):
    path = tmp_path / "settings.json"
    s = Settings(path)
    s.set_button_labels("playstation")
    assert Settings(path).button_labels() == "playstation"
    assert json.loads(path.read_text()) == {"button_labels": "playstation"}
    with pytest.raises(ValueError):
        s.set_button_labels("atari")
    assert s.button_labels() == "playstation"


def test_the_household_values_round_trip(tmp_path):
    path = tmp_path / "settings.json"
    s = Settings(path)
    s.set_group_by_kind(True)
    s.set_clock("12h")
    assert Settings(path).group_by_kind() is True
    assert Settings(path).clock() == "12h"
    assert json.loads(path.read_text()) == {"group_by_kind": True, "clock": "12h"}
    s.set_group_by_kind(False)
    assert json.loads(path.read_text())["group_by_kind"] is False


def test_the_settings_share_one_file(tmp_path):
    path = tmp_path / "settings.json"
    s = Settings(path)
    s.set_joinable("tv", False)
    s.set_clock("12h")
    s.set_group_by_kind(True)
    data = json.loads(path.read_text())
    assert data == {"no_join": ["tv"], "clock": "12h", "group_by_kind": True}


@pytest.mark.parametrize("text,name,getter,default", [
    ('{"group_by_kind": "yes"}', "group_by_kind", "group_by_kind", False),
    ('{"group_by_kind": 1}', "group_by_kind", "group_by_kind", False),
    ('{"clock": "13h"}', "clock", "clock", "24h"),
    ('{"clock": 12}', "clock", "clock", "24h"),
    ('{"button_labels": "atari"}', "button_labels", "button_labels", "auto"),
    ('{"button_labels": 1}', "button_labels", "button_labels", "auto"),
])
def test_a_bad_household_value_falls_back_and_logs_once(tmp_path, capsys, text, name, getter, default):
    path = tmp_path / "settings.json"
    path.write_text(text)
    s = Settings(path)
    for _ in range(5):
        assert getattr(s, getter)() == default
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and name in err
    # A good value again, then the same bad one: that is news again.
    assert s._bad_values.get(name) is not None


@pytest.mark.parametrize("value", ["yes", 1, 0, None])
def test_a_group_by_kind_that_is_not_a_bool_is_refused(tmp_path, value):
    s = Settings(tmp_path / "settings.json")
    with pytest.raises(ValueError):
        s.set_group_by_kind(value)
    assert s.group_by_kind() is False


@pytest.mark.parametrize("value", ["13h", "", "24", None, 24])
def test_a_clock_that_is_not_24h_or_12h_is_refused(tmp_path, value):
    path = tmp_path / "settings.json"
    s = Settings(path)
    s.set_clock("12h")
    with pytest.raises(ValueError):
        s.set_clock(value)
    assert s.clock() == "12h"


def test_two_writers_do_not_lose_each_others_change(tmp_path):
    """The runner's API is threaded: the TV's clock and a device's join setting
    are two requests into one file (ADR 0029 review M3)."""
    import threading

    path = tmp_path / "settings.json"
    s = Settings(path)
    screens = [f"d{i:012x}" for i in range(24)]
    barrier = threading.Barrier(len(screens) + 1)

    def off(screen):
        barrier.wait()
        s.set_joinable(screen, False)

    threads = [threading.Thread(target=off, args=(screen,)) for screen in screens]
    for thread in threads:
        thread.start()
    barrier.wait()
    s.set_clock("12h")
    s.set_group_by_kind(True)
    for thread in threads:
        thread.join()

    data = json.loads(path.read_text())
    assert data["no_join"] == sorted(screens)
    assert data["clock"] == "12h" and data["group_by_kind"] is True


def test_the_controls_hint_is_remembered_once_per_screen(tmp_path):
    # ADR 0033: one hint per screen, ever, across a runner restart.
    path = tmp_path / "settings.json"
    s = Settings(path)
    assert s.hinted("tv") is False and s.hinted("d0123456789ab") is False
    s.set_hinted("tv")
    s.set_hinted("tv")  # twice changes nothing
    assert Settings(path).hinted("tv") is True
    assert Settings(path).hinted("d0123456789ab") is False
    assert json.loads(path.read_text()) == {"hinted": ["tv"]}
    # A junk list is not a reason to re-show every hint: only strings count.
    path.write_text('{"hinted": ["tv", 7]}')
    assert Settings(path).hinted("tv") is True and Settings(path).hinted("7") is False


def test_the_picture_size_is_unset_until_picked(tmp_path):
    s = Settings(tmp_path / "settings.json")
    assert s.picture_size() is None
    s.set_picture_size("3840x2160")
    assert Settings(tmp_path / "settings.json").picture_size() == "3840x2160"


@pytest.mark.parametrize("value", ["1280x720", "4k", 2160, None, True])
def test_a_picture_size_that_is_not_offered_is_refused(tmp_path, value):
    s = Settings(tmp_path / "settings.json")
    with pytest.raises(ValueError):
        s.set_picture_size(value)
    assert s.picture_size() is None


def test_a_bad_picture_size_in_the_file_falls_back_and_logs_once(tmp_path, capsys):
    path = tmp_path / "settings.json"
    path.write_text('{"picture_size": "8000x8000"}')
    s = Settings(path)
    assert s.picture_size() is None and s.picture_size() is None
    assert capsys.readouterr().err.count("picture_size") == 1


# --- the voice languages (remote voice typing) -------------------------------

def test_voice_languages_default_empty_and_round_trip(tmp_path):
    path = tmp_path / "settings.json"
    s = Settings(path)
    assert s.voice_languages() == []
    s.set_voice_languages(["en", "pt"])
    assert Settings(path).voice_languages() == ["en", "pt"]
    # The code's own order is kept, as the page picked it.
    assert json.loads(path.read_text()) == {"voice_languages": ["en", "pt"]}
    for bad in (["xx"], ["en", "en"], "en", ["en"] * 6):
        with pytest.raises(ValueError):
            s.set_voice_languages(bad)
    assert s.voice_languages() == ["en", "pt"]


def test_voice_remote_is_false_until_set_and_then_stays(tmp_path):
    path = tmp_path / "settings.json"
    s = Settings(path)
    assert s.voice_remote() is False
    s.set_voice_remote()
    s.set_voice_remote()
    assert Settings(path).voice_remote() is True
    assert json.loads(path.read_text()) == {"voice_remote": True}
    path.write_text('{"voice_remote": "yes"}')
    assert s.voice_remote() is False


def test_a_bad_voice_languages_value_falls_back_and_logs_once(tmp_path, capsys):
    path = tmp_path / "settings.json"
    path.write_text('{"voice_languages": ["xx"]}')
    s = Settings(path)
    assert s.voice_languages() == [] and s.voice_languages() == []
    assert capsys.readouterr().err.count("voice_languages") == 1
