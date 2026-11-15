"""wolf-config and Wolf's Moonlight profile: what remote devices see first."""
import json
from pathlib import Path

import tomlkit

from render import MOONLIGHT_PROFILE_ID, PROFILE_ID, cap_memory, main, remove_app
from test_render import FIXTURE, setup_main_env

# The entry wolf-config wrote before 2026-11-14, when Wolf started the shell
# for the TV (ADR 0007, superseded).
OLD_SHELL_ENTRY = """
    [[profiles.apps]]
    icon_png_path = 'https://games-on-whales.github.io/wildlife/apps/firefox/assets/icon.png'
    title = 'Couchdogs'

        [profiles.apps.runner]
        image = 'couchdogs-shell:local'
        mounts = [ '/opt/couchdogs/stack/overlays/shell/startup-app.sh:/opt/gow/startup-app.sh:ro' ]
        name = 'CouchdogsShell'
        type = 'docker'
"""


def with_old_shell(text: str) -> str:
    # The Moonlight profile is the first one in the fixture, right before profile 'user'.
    at = text.index("[[profiles]]\nid = 'user'")
    return text[:at] + OLD_SHELL_ENTRY.lstrip("\n") + "\n" + text[at:]


def profile_titles(text, profile_id):
    doc = tomlkit.parse(text)
    return [a["title"] for p in doc["profiles"] if p["id"] == profile_id for a in p.get("apps", [])]


def test_fixture_with_old_shell_parses():
    assert profile_titles(with_old_shell(FIXTURE), MOONLIGHT_PROFILE_ID) == ["Wolf UI", "Couchdogs"]


def test_old_shell_entry_removed():
    # The shell no longer runs as a Wolf app; left in place, a remote device
    # could start it with mounts of files that are gone.
    out = remove_app(with_old_shell(FIXTURE), MOONLIGHT_PROFILE_ID, "Couchdogs", "CouchdogsShell")
    assert profile_titles(out, MOONLIGHT_PROFILE_ID) == ["Wolf UI"]
    assert profile_titles(out, PROFILE_ID) == profile_titles(FIXTURE, PROFILE_ID)
    assert "# A user comment that must survive." in out


def test_remove_leaves_apps_we_did_not_write():
    # Same title, another runner: the owner's own app, not ours.
    text = with_old_shell(FIXTURE).replace("name = 'CouchdogsShell'", "name = 'MyShell'")
    assert remove_app(text, MOONLIGHT_PROFILE_ID, "Couchdogs", "CouchdogsShell") == text
    assert remove_app(FIXTURE, MOONLIGHT_PROFILE_ID, "Couchdogs", "CouchdogsShell") == FIXTURE


def test_main_removes_old_shell_and_writes_no_new_one(tmp_path: Path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text(with_old_shell(FIXTURE))
    setup_main_env(monkeypatch, tmp_path, cfg)
    assert main([]) == 0
    text = cfg.read_text()
    assert profile_titles(text, MOONLIGHT_PROFILE_ID) == ["Wolf UI"]
    assert "EmulationStation" in profile_titles(text, PROFILE_ID)
    assert "CouchdogsShell" not in text


def wolf_ui_host(text):
    doc = tomlkit.parse(text)
    profile = next(p for p in doc["profiles"] if p["id"] == MOONLIGHT_PROFILE_ID)
    app = next(a for a in profile["apps"] if a["title"] == "Wolf UI")
    return json.loads(app["runner"]["base_create_json"])["HostConfig"]


def test_wolf_ui_gets_memory_cap():
    # Wolf's own entry: only the cap is added, the rest stays as Wolf wrote it.
    out = cap_memory(FIXTURE, MOONLIGHT_PROFILE_ID, "Wolf UI", 1024 ** 3)
    host = wolf_ui_host(out)
    assert host["Memory"] == host["MemorySwap"] == 1024 ** 3
    assert host["IpcMode"] == "host" and host["Privileged"] is False
    assert cap_memory(out, MOONLIGHT_PROFILE_ID, "Wolf UI", 1024 ** 3) == out
    assert profile_titles(out, PROFILE_ID) == profile_titles(FIXTURE, PROFILE_ID)


def test_wolf_ui_cap_skipped_when_missing():
    # No Wolf UI (removed by hand) or no base_create_json: nothing to cap.
    text = FIXTURE.replace("title = 'Wolf UI'", "title = 'Something else'")
    assert cap_memory(text, MOONLIGHT_PROFILE_ID, "Wolf UI", 1024 ** 3) == text


def test_main_caps_wolf_ui(tmp_path: Path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text(FIXTURE)
    setup_main_env(monkeypatch, tmp_path, cfg)
    monkeypatch.setenv("WOLF_UI_MEM_LIMIT", "512m")
    assert main([]) == 0
    assert wolf_ui_host(cfg.read_text())["Memory"] == 512 * 1024 ** 2
