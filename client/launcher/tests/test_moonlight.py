import os
import subprocess

from couchdogs_launcher import moonlight


def fake_exists(paths):
    """An `exists` that only knows the given paths."""
    return lambda path: path in paths


def test_find_moonlight_windows(monkeypatch):
    monkeypatch.setenv("PROGRAMFILES", "C:\\Program Files")
    # os.path.join, so the test passes on POSIX (CI matrix) and on Windows.
    exe = os.path.join("C:\\Program Files", "Moonlight Game Streaming", "Moonlight.exe")
    assert moonlight.find_moonlight("windows", exists=fake_exists({exe})) == [exe]


def test_find_moonlight_windows_not_installed(monkeypatch):
    monkeypatch.setenv("PROGRAMFILES", "C:\\Program Files")
    assert moonlight.find_moonlight("windows", exists=fake_exists(set())) is None


def test_find_moonlight_macos_prefers_applications():
    exe = "/Applications/Moonlight.app/Contents/MacOS/Moonlight"
    assert moonlight.find_moonlight("darwin", exists=fake_exists({exe})) == [exe]


def test_find_moonlight_macos_user_applications(monkeypatch):
    monkeypatch.setenv("HOME", "/Users/me")
    exe = "/Users/me/Applications/Moonlight.app/Contents/MacOS/Moonlight"
    assert moonlight.find_moonlight("darwin", exists=fake_exists({exe})) == [exe]


def test_find_moonlight_linux_flatpak():
    assert moonlight.find_moonlight("linux", exists=fake_exists(set()), which=lambda _n: None, flatpak_has=lambda: True) == [
        "flatpak",
        "run",
        "com.moonlight_stream.Moonlight",
    ]


def test_find_moonlight_linux_on_path():
    assert moonlight.find_moonlight("linux", exists=fake_exists(set()), which=lambda name: f"/usr/bin/{name}" if name == "moonlight" else None, flatpak_has=lambda: False) == ["moonlight"]


def test_find_moonlight_linux_not_installed():
    assert moonlight.find_moonlight("linux", exists=fake_exists(set()), which=lambda _n: None, flatpak_has=lambda: False) is None


def test_list_pair_stream_argv():
    mo = ["flatpak", "run", "com.moonlight_stream.Moonlight"]
    assert moonlight.list_cmd(mo, "192.0.2.10") == mo + ["list", "192.0.2.10"]
    assert moonlight.pair_cmd(mo, "192.0.2.10", "1234") == mo + ["pair", "192.0.2.10", "--pin", "1234"]
    assert moonlight.stream_cmd(mo, "192.0.2.10") == mo + ["stream", "192.0.2.10", "Couchdogs"]


def test_is_paired_exit_zero_means_paired():
    def run(cmd, **kwargs):
        assert cmd[-2:] == ["list", "192.0.2.10"]
        return subprocess.CompletedProcess(cmd, 0, stdout="Couchdogs\n", stderr="")

    assert moonlight.is_paired(["moonlight"], "192.0.2.10", run=run) is True


def test_is_paired_not_paired_fails():
    # Pinned from moonlight-qt src/app/cli/listapps.cpp: a host that is not
    # paired makes `list` exit non-zero with "has not been paired" on stderr.
    def run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd,
            -1,
            stdout="",
            stderr="Computer Living room has not been paired. Please open Moonlight to pair before retrieving games list.\n",
        )

    assert moonlight.is_paired(["moonlight"], "192.0.2.10", run=run) is False


def test_is_paired_unreachable_host_fails():
    def run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, -1, stdout="", stderr="Failed to connect to 192.0.2.99\n")

    assert moonlight.is_paired(["moonlight"], "192.0.2.99", run=run) is False


def test_list_exit_statuses_from_listapps_cpp():
    # moonlight-qt app/cli/listapps.cpp: 0 apps listed, 1 paired but the app
    # list failed, -1 not paired (255 on Linux and macOS, -1 on Windows).
    assert moonlight.list_says_paired(0) is True
    assert moonlight.list_says_paired(1) is True
    assert moonlight.list_says_paired(255) is False
    assert moonlight.list_says_paired(-1) is False


def test_find_moonlight_windows_without_programfiles(monkeypatch):
    # The fallback is the absolute C:\Program Files, not the drive-relative
    # C:Program Files.
    monkeypatch.delenv("PROGRAMFILES", raising=False)
    exe = os.path.join("C:\\Program Files", "Moonlight Game Streaming", "Moonlight.exe")
    assert moonlight.find_moonlight("windows", exists=fake_exists({exe})) == [exe]


def test_from_picked_opens_a_macos_bundle(tmp_path):
    bundle = tmp_path / "Moonlight.app"
    bundle.mkdir()
    assert moonlight.from_picked(str(bundle)) == str(bundle / "Contents" / "MacOS" / "Moonlight")
    exe = tmp_path / "Moonlight.exe"
    assert moonlight.from_picked(str(exe)) == str(exe)


def test_new_pin_is_four_digits():
    pin = moonlight.new_pin()
    assert isinstance(pin, str)
    assert len(pin) == 4
    assert pin.isdigit()
