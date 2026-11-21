# PyInstaller spec: one-folder build named Couchdogs on every OS (macOS wraps
# it in a Couchdogs.app bundle around the same folder). The launcher drives
# stock Moonlight as a child process, so nothing of Moonlight is bundled here,
# only the launcher's own code and its libraries.
import sys
from pathlib import Path

datas = [("couchdogs_launcher/ui", "couchdogs_launcher/ui")]
# PySDL2 loads the SDL2 libraries through ctypes from the sdl2dll package's
# own dll folder (the pysdl2-dll distribution, import name sdl2dll), which
# PyInstaller's import tracking cannot follow; ship the folder whole so the
# pad reader works when frozen. sdl2dll finds it relative to its __file__,
# which in a frozen build points inside the bundle.
sdl_dlls = Path(__import__("sdl2dll").__file__).parent / "dll"
if sdl_dlls.exists():
    datas.append((str(sdl_dlls), "sdl2dll/dll"))

# Windows wants .ico, macOS .icns, Linux the plain png; all three are rendered
# from brand/couchdogs-icon.svg.
icon = {
    "win32": "icons/couchdogs.ico",
    "darwin": "icons/couchdogs.icns",
}.get(sys.platform, "icons/couchdogs.png")

a = Analysis(
    ["couchdogs_launcher/__main__.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=["sdl2dll"],
    hookspath=None,
    hooksconfig={},
    runtime_hooks=None,
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Couchdogs",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=icon,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Couchdogs",
)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="Couchdogs.app",
        icon=icon,
        bundle_identifier="org.couchdogs.launcher",
        info_plist={"CFBundleShortVersionString": "0.1.0"},
    )
