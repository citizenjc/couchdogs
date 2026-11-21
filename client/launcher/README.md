# Couchdogs launcher

A small Couchdogs launcher for Windows, macOS and Linux. It finds the Couchdogs server on your LAN, pairs through Moonlight the first time, and from then on opens straight into your Couchdogs home: the stream starts with nothing to click. It works with a gamepad alone (d-pad and left stick move, A accepts, B goes back), a keyboard or a mouse.

It never changes Moonlight. Plain Sunshine and Wolf hosts stay reachable through Moonlight itself, and Moonlight's stream settings (resolution, bitrate) stay in Moonlight: the launcher's "Open Moonlight" button gets you there.

## You need Moonlight

The launcher drives [stock Moonlight](https://moonlight-stream.org)'s command line (`list`, `pair`, `stream`) as a child process and does not bundle it. Install Moonlight first; the launcher finds it, and "Choose Moonlight..." lets you point at it by hand if it lives somewhere unusual.

## Getting it

CI builds it on every `launcher-v*` tag; the packages are attached to that tag's release (Windows zip, macOS dmg for Apple silicon Macs, Linux AppImage). The Linux AppImage is the one to add to Steam on a handheld. To build from source instead:

```
cd client/launcher
python -m pip install . pyinstaller
python -m PyInstaller launcher.spec --noconfirm
```

The app icon (`icons/`) is rendered from `brand/couchdogs-icon.svg`.

## First open

The builds are unsigned, so each OS warns once. Windows SmartScreen: "More info", then "Run anyway". macOS Gatekeeper: open Couchdogs.app once, then System Settings, Privacy & Security, "Open Anyway" (on macOS 14 and older, Control-click it and choose Open also works); or run `xattr -d com.apple.quarantine /Applications/Couchdogs.app` once. Linux: `chmod +x Couchdogs-linux-x86_64.AppImage`.

The launcher remembers its server in `couchdogs-launcher.json` in its config folder (Windows `%LOCALAPPDATA%\couchdogs-launcher\couchdogs-launcher`, macOS `~/Library/Application Support/couchdogs-launcher`, Linux `~/.config/couchdogs-launcher`): the server's name and address and the Moonlight to run. Nothing else is stored. If the server's address changes, the launcher finds it again by name over mDNS. Pairing opens Moonlight's own pair window with the same PIN the launcher shows; the launcher then asks Moonlight whether it worked.

## Development

Logic (`moonlight.py`, `discovery.py`, `state.py`, `flow.py`) is plain Python with no Qt or SDL import, tested with pytest; `app.py` (PySide6 Qt Quick) and `pad.py` (SDL) sit on top.

```
cd client/launcher
uv run --no-project --with pytest --with zeroconf --with platformdirs python -m pytest -q
```

## Credits and licences

The launcher follows this repository's licence (open question 5 in the roadmap). Each library keeps its own:

| Part | From | Licence |
|---|---|---|
| The window (Qt Quick) | [PySide6](https://www.qt.io/qt-for-python) | LGPL-3.0, dynamically linked |
| Finding servers over mDNS | [python-zeroconf](https://github.com/python-zeroconf/python-zeroconf) | LGPL-2.1 |
| Reading gamepads | [PySDL2](https://github.com/py-sdl/py-sdl2) | zlib |
| The SDL2 libraries PySDL2 loads | [pysdl2-dll](https://github.com/py-sdl/py-sdl2-dll) | MIT, bundling SDL2 (zlib) |
| The packaged build | [PyInstaller](https://pyinstaller.org) | GPL-2.0 with a bootloader exception, used unmodified as a build tool |
| The Linux package | [appimagetool](https://github.com/AppImage/appimagetool) 1.9.1 and the [type2-runtime](https://github.com/AppImage/type2-runtime) it embeds | MIT |
