from pathlib import Path

from conftest import STACK
from roms import list_folders, match_folders, parse_aliases

REAL = parse_aliases((STACK / "rom-aliases").read_text())


def test_parse_aliases_quoted():
    text = '# comment\n\ngc ngc gamecube "Nintendo GameCube"\n'
    assert parse_aliases(text) == {"gc": ["ngc", "gamecube", "Nintendo GameCube"]}


def test_exact_name_wins():
    mounts, log = match_folders(["gc", "ngc"], {"gc": ["ngc"]})
    assert mounts == {"gc": "gc"}
    assert any("ngc" in line and "skipped" in line for line in log)


def test_alias_case_insensitive():
    mounts, _ = match_folders(["NGC"], {"gc": ["ngc"]})
    assert mounts == {"gc": "NGC"}


def test_unmatched_logged():
    mounts, log = match_folders(["mystuff"], {"gc": ["ngc"]})
    assert mounts == {}
    assert any("mystuff" in line and "unmatched" in line for line in log)


def test_owner_romm_names():
    folders = ["3ds", "dc", "ngc", "sega32", "sms", "turbografx-cd", "psx", "snes"]
    mounts, log = match_folders(folders, REAL)
    assert mounts == {
        "n3ds": "3ds", "dreamcast": "dc", "gc": "ngc", "sega32x": "sega32",
        "mastersystem": "sms", "tg-cd": "turbografx-cd", "psx": "psx", "snes": "snes",
    }
    assert log == []


def test_only_directories_considered(tmp_path: Path):
    (tmp_path / "snes").mkdir()
    (tmp_path / "empty").mkdir()
    (tmp_path / ".DS_Store").write_text("x")
    (tmp_path / "x.zip").write_text("x")
    assert list_folders(tmp_path) == ["empty", "snes"]
