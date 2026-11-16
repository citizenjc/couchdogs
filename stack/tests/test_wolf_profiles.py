"""`./couchdogs import-wolf`: Wolf's pairings and shared app profiles into DATA_DIR."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

STACK = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(STACK / "server"))

import wolf_profiles

SCRIPT = STACK / "server" / "wolf_profiles.py"
PEM_BEGIN = "-----BEGIN"
CLIENT_ID_NUMBER = "8822670507854672296"


def snapshot(root: Path) -> list:
    return sorted(
        (str(p.relative_to(root)), p.is_symlink(), p.stat().st_mode if not p.is_symlink() else 0)
        for p in [root, *root.rglob("*")]
    )


@pytest.fixture
def wolf(tmp_path):
    w = tmp_path / "wolf"
    (w / "cfg").mkdir(parents=True)
    (w / "cfg/cert.pem").write_text(PEM_BEGIN + " CERTIFICATE-----\nSERVERCERT\n")
    (w / "cfg/key.pem").write_text(PEM_BEGIN + " PRIVATE KEY-----\nSERVERKEY\n")
    (w / "cfg/config.toml").write_text(
        'uuid = "5d0f16c9-2f5e-4a44-9f66-2f4c0a3b7a11"\n'
        f'[[paired_clients]]\nclient_id = "{CLIENT_ID_NUMBER}"\nclient_cert = "{PEM_BEGIN} CERTIFICATE-----\\nCLIENTONE"\n'
        '[[paired_clients]]\nclient_cert = "CLIENTTWO"\n'
    )
    user = w / "profile-data/user"
    for name in ("WolfES-DE", "WolfSteam", "WolfFirefox"):
        (user / name).mkdir(parents=True)
        (user / name / "file.txt").write_text(name * 10)
    (user / "WolfES-DE/sub").mkdir()
    (user / "WolfES-DE/sub/data.bin").write_bytes(b"x" * 1000)
    (w / "profile-data/other/WolfES-DE").mkdir(parents=True)
    (w / "profile-data/other/WolfES-DE/f").write_text("x")
    (w / "0c1d2e3f-uuid/Some App").mkdir(parents=True)
    (w / "0c1d2e3f-uuid/Some App/f").write_text("x")
    return w


@pytest.fixture
def data(tmp_path):
    d = tmp_path / "data"
    (d / "apps").mkdir(parents=True)
    (d / "server").mkdir(mode=0o700)
    (d / "runner").mkdir()
    return d


def kinds(steps):
    return sorted((s.kind, s.source.name) for s in steps)


def test_plan_maps_known_profiles(wolf, data):
    steps = wolf_profiles.plan(wolf, data)
    copies = {s.source.name: s for s in steps if s.kind == "copy"}
    assert set(copies) == {"WolfES-DE", "WolfSteam"}
    assert copies["WolfES-DE"].target == data / "apps/es-de"
    assert copies["WolfSteam"].target == data / "apps/steam"
    assert copies["WolfES-DE"].files == 2
    assert copies["WolfES-DE"].bytes == len("WolfES-DE" * 10) + 1000
    assert wolf_profiles.PROFILE_MAP == {"WolfES-DE": "es-de", "WolfSteam": "steam"}


def test_other_profiles_listed(wolf, data):
    steps = wolf_profiles.plan(wolf, data)
    no_app = {(s.source.parent.name, s.source.name): s.reason for s in steps if s.kind == "no-app"}
    assert ("user", "WolfFirefox") in no_app
    assert ("other", "WolfES-DE") in no_app
    assert ("0c1d2e3f-uuid", "Some App") not in no_app
    names = [s.source.name for s in steps if s.kind == "no-app"]
    assert "0c1d2e3f-uuid" in names  # the top-level folder, named once
    assert all(s.target is None for s in steps if s.kind == "no-app")


def test_dry_run_writes_nothing(wolf, data):
    before = snapshot(data)
    steps = wolf_profiles.run(wolf_profiles.plan(wolf, data), dry=True)
    assert snapshot(data) == before
    assert any(s.kind == "copy" for s in steps)


def test_copy_keeps_modes_and_symlinks(wolf, data):
    prof = wolf / "profile-data/user/WolfES-DE"
    secret = prof / "secret.cfg"
    secret.write_text("s")
    secret.chmod(0o600)
    (prof / "link").symlink_to("file.txt")
    (prof / "dangling").symlink_to("/nonexistent/x")
    wolf_profiles.run(wolf_profiles.plan(wolf, data), dry=False)
    out = data / "apps/es-de"
    assert (out / "secret.cfg").stat().st_mode & 0o777 == 0o600
    assert (out / "link").is_symlink() and os.readlink(out / "link") == "file.txt"
    assert (out / "dangling").is_symlink()
    assert (out / "sub/data.bin").read_bytes() == b"x" * 1000


def test_counts_match(wolf, data):
    steps = wolf_profiles.plan(wolf, data)
    done = wolf_profiles.run(steps, dry=False)
    for before, after in zip(steps, done):
        assert (before.kind, before.files, before.bytes) == (after.kind, after.files, after.bytes)
    src = wolf / "profile-data/user/WolfES-DE"
    assert wolf_profiles.count(data / "apps/es-de") == wolf_profiles.count(src)


def test_nonempty_target_skipped(wolf, data):
    (data / "apps/steam").mkdir()
    (data / "apps/steam/mine.txt").write_text("keep")
    steps = wolf_profiles.run(wolf_profiles.plan(wolf, data), dry=False)
    assert ("skip-target", "WolfSteam") in kinds(steps)
    assert (data / "apps/steam/mine.txt").read_text() == "keep"
    assert not (data / "apps/steam/file.txt").exists()


def test_second_run_copies_nothing(wolf, data):
    wolf_profiles.run(wolf_profiles.plan(wolf, data), dry=False)
    again = wolf_profiles.plan(wolf, data)
    assert not [s for s in again if s.kind == "copy"]
    assert {s.kind for s in again if s.kind in ("copy", "skip-target")} == {"skip-target"}
    assert [s for s in again if s.kind == "pairing"][0].reason
    r = cli(wolf, data, dry="0")
    assert r.returncode == 0, r.stderr


def cli(wolf, data, dry="1", **env):
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(wolf), str(data)],
        capture_output=True, text=True, env={**os.environ, "DRY": dry, **env}, timeout=30,
    )


def test_pairing_imported_for_real_and_dry_reports_only(wolf, data):
    r = cli(wolf, data)
    assert r.returncode == 0, r.stderr
    assert "pairing: would import cert, key, 2 devices" in r.stdout
    assert not (data / "server/cert.pem").exists()
    r = cli(wolf, data, dry="0")
    assert "pairing: imported cert, key, 2 devices" in r.stdout
    assert (data / "server/cert.pem").exists()


def test_pairing_skipped_when_state_exists(wolf, data):
    (data / "server/cert.pem").write_text("mine")
    r = cli(wolf, data)
    assert "pairing: skipped, server/ already has state" in r.stdout


def test_output_has_no_secrets(wolf, data):
    for dry in ("1", "0"):
        r = cli(wolf, data, dry=dry)
        text = r.stdout + r.stderr
        assert PEM_BEGIN not in text
        for secret in ("SERVERKEY", "SERVERCERT", "CLIENTONE", "CLIENTTWO", CLIENT_ID_NUMBER):
            assert secret not in text


def test_output_lines(wolf, data):
    out = cli(wolf, data).stdout
    assert "copy  profile-data/user/WolfES-DE -> apps/es-de  2 files, " in out
    assert "not copied, no Couchdogs app: WolfFirefox" in out
    assert "per-device app state, not copied: 0c1d2e3f-uuid" in out


def test_failed_copy_leaves_no_app_folder_and_rerun_names_the_leftover(wolf, data, monkeypatch):
    real = wolf_profiles.count
    calls = []

    def boom(root):  # fail the post-copy check, after files were written
        calls.append(root)
        if len(calls) == 3:  # plan counted two folders
            raise OSError("disk full")
        return real(root)

    monkeypatch.setattr(wolf_profiles, "count", boom)
    with pytest.raises(OSError):
        wolf_profiles.run(wolf_profiles.plan(wolf, data), dry=False)
    monkeypatch.undo()
    assert not (data / "apps/es-de").exists()
    assert (data / "apps/.es-de.importing").exists()  # kept, never deleted by us
    r = cli(wolf, data, dry="0")
    assert r.returncode == 0, r.stderr
    assert "skip  apps/.es-de.importing left by an earlier failed run, remove it by hand and run again" in r.stdout
    assert "has files" not in r.stdout.split("es-de")[0]
    assert not (data / "apps/es-de").exists()


def test_import_makes_the_server_folder_private(wolf, tmp_path):
    data = tmp_path / "fresh"
    (data / "apps").mkdir(parents=True)
    wolf_profiles.run(wolf_profiles.plan(wolf, data), dry=False)
    assert (data / "server").stat().st_mode & 0o777 == 0o700
    assert (data / "server/cert.pem").exists()


def test_pairing_skip_with_wolf_devices_says_how_to_import_them(wolf, data):
    # A server that started before import-wolf made its own identity: the
    # Wolf devices would need a new PIN. Say how to recover, never do it.
    (data / "server/cert.pem").write_text("mine")
    r = cli(wolf, data, dry="0")
    assert r.returncode == 0, r.stderr
    assert "pairing: skipped, server/ already has state" in r.stdout
    assert ("Wolf has 2 paired devices. To import them: docker compose stop server, "
            "move server/ in DATA_DIR aside by hand, run ./couchdogs import-wolf again") in r.stdout
    assert (data / "server/cert.pem").read_text() == "mine"


def test_pairing_skip_without_wolf_devices_says_nothing_more(wolf, data):
    (wolf / "cfg/config.toml").write_text('uuid = "x"\n')
    (data / "server/cert.pem").write_text("mine")
    r = cli(wolf, data)
    assert "pairing: skipped, server/ already has state" in r.stdout
    assert "move server/" not in r.stdout


@pytest.fixture
def steam_games(wolf):
    steam = wolf / "profile-data/user/WolfSteam/.local/share/Steam"
    (steam / "steamapps/common/Game").mkdir(parents=True)
    (steam / "steamapps/common/Game/game.bin").write_bytes(b"g" * 5000)
    (steam / "config").mkdir()
    (steam / "config/config.vdf").write_text("cfg")
    return steam


def test_steam_games_are_not_copied_or_counted(wolf, data, steam_games):
    step = [s for s in wolf_profiles.plan(wolf, data) if s.source.name == "WolfSteam"][0]
    assert (step.files, step.bytes) == (2, len("WolfSteam" * 10) + 3)
    r = cli(wolf, data, dry="0", WOLF_HOST_DIR="/srv/wolf")
    assert r.returncode == 0, r.stderr
    home = data / "apps/steam/.local/share/Steam"
    assert (home / "config/config.vdf").read_text() == "cfg"
    assert not (home / "steamapps").exists()
    assert (steam_games / "steamapps/common/Game/game.bin").exists()
    assert ("steam games not copied: set GAMES_DIR=/srv/wolf/profile-data/user/WolfSteam/"
            ".local/share/Steam/steamapps in .env, or move them into LIBRARY_DIR/games") in r.stdout


def test_no_steam_games_no_games_line(wolf, data):
    assert "steam games" not in cli(wolf, data).stdout


def test_target_with_only_empty_folders_is_replaced(wolf, data):
    (data / "apps/steam/.config/empty").mkdir(parents=True)
    r = cli(wolf, data, dry="0")
    assert r.returncode == 0, r.stderr
    assert (data / "apps/steam/file.txt").exists()
    assert not (data / "apps/steam/.config").exists()


def test_a_file_that_appears_in_an_empty_target_is_never_removed(wolf, data, monkeypatch):
    (data / "apps/steam/sub").mkdir(parents=True)
    steps = wolf_profiles.plan(wolf, data)
    (data / "apps/steam/sub/new.txt").write_text("keep")  # after the plan
    with pytest.raises(OSError):
        wolf_profiles.run(steps, dry=False)
    assert (data / "apps/steam/sub/new.txt").read_text() == "keep"


def test_each_step_is_printed_when_it_is_done(wolf, data):
    (data / "apps/steam").write_text("not a folder")  # the steam copy fails last
    r = cli(wolf, data, dry="0")
    assert r.returncode == 1
    assert "pairing: imported cert, key, 2 devices" in r.stdout
    assert "copy  profile-data/user/WolfES-DE -> apps/es-de  2 files, " in r.stdout
    assert (data / "apps/es-de/file.txt").exists()


def test_crash_dumps_are_not_copied_or_counted(wolf, data):
    # An app that crashed leaves core files in its home (the kernel's default
    # core_pattern); on the owner's host one was 65 GB apparent (sparse).
    esde = wolf / "profile-data/user/WolfES-DE"
    (esde / "core").write_bytes(b"c" * 300)
    (esde / "core.263").write_bytes(b"c" * 700)
    (esde / "sub/core.1").write_bytes(b"k" * 5)  # not at the top: an app's own file
    (esde / "cores").mkdir()  # RetroArch-style folder name, kept
    (esde / "cores/n64.so").write_bytes(b"s" * 7)
    step = [s for s in wolf_profiles.plan(wolf, data) if s.kind == "copy" and s.source.name == "WolfES-DE"][0]
    assert (step.files, step.bytes) == (4, len("WolfES-DE" * 10) + 1000 + 5 + 7)
    r = cli(wolf, data, dry="0", WOLF_HOST_DIR="/srv/wolf")
    assert r.returncode == 0, r.stderr
    home = data / "apps/es-de"
    assert not (home / "core").exists() and not (home / "core.263").exists()
    assert (home / "sub/core.1").read_bytes() == b"k" * 5
    assert (home / "cores/n64.so").exists()
    assert (esde / "core.263").exists()
    assert ("crash dumps not copied: 2 core files (1.0 KB) in "
            "/srv/wolf/profile-data/user/WolfES-DE") in r.stdout


def test_no_crash_dumps_no_line(wolf, data):
    assert "crash dumps" not in cli(wolf, data).stdout


def test_sockets_and_pipes_are_not_copied_or_counted(wolf, data, monkeypatch):
    # A Steam profile keeps steam.pipe (a FIFO) and ibus sockets: they cannot
    # be copied and mean nothing once the app is gone.
    import socket
    steam = wolf / "profile-data/user/WolfSteam"
    (steam / ".steam").mkdir()
    os.mkfifo(steam / ".steam/steam.pipe")
    (steam / ".cache").mkdir()
    sock = socket.socket(socket.AF_UNIX)
    monkeypatch.chdir(steam / ".cache")  # a full tmp path is too long for AF_UNIX
    sock.bind("dbus-x")
    try:
        step = [s for s in wolf_profiles.plan(wolf, data) if s.kind == "copy" and s.source.name == "WolfSteam"][0]
        assert (step.files, step.bytes) == (1, len("WolfSteam" * 10))
        r = cli(wolf, data, dry="0")
        assert r.returncode == 0, r.stderr
        home = data / "apps/steam"
        assert (home / "file.txt").exists()
        assert (home / ".steam").is_dir() and not os.path.lexists(home / ".steam/steam.pipe")
        assert not os.path.lexists(home / ".cache/dbus-x")
    finally:
        sock.close()
