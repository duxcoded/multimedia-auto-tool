# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Download, formerly Multimedia Auto Tool (onedir, windowed).

Build (scripts/build.ps1 does this, with work/dist paths on a local drive):
    pyinstaller installer/mat.spec --noconfirm --clean --workpath <local>/work --distpath <local>/dist

Output: <distpath>/MultimediaAutoTool/MultimediaAutoTool.exe + _internal/
    _internal/resources/{i18n,styles,icons}   <- src/mat/resources  (paths.resource_root())
    _internal/resources/ytdlp_plugins/...      yt-dlp plugins as .py source files (data, not app modules):
                                               the external yt-dlp.exe loads them with --plugin-dirs
Engines are NOT bundled here. Setup.exe installs them straight into
%LOCALAPPDATA%/MultimediaAutoTool/bin (the only copy; installer/setup.iss); the portable zip ships them in
<exe dir>/engines, used in place (engines.portable_engines_dir()). Third-party licenses go to <app>/licenses
(scripts/gen_notices.py), not into this bundle. Prerelease VERSION (1.1.0-rc.1) -> FileVersion 1.1.0.0,
ProductVersion keeps the full string.

Size control: every PySide6 module that the source tree does not import is excluded (the list is
computed by scanning src/mat for "PySide6.QtXxx"), plus a few DLLs/plugins a Widgets app never loads.
"""

import os
import re
import runpy
import sys
from pathlib import Path

from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - SPECPATH is injected by PyInstaller
SRC = ROOT / "src"
PKG = SRC / "mat"
APP_NAME = "Download"  # display name (file properties, Task Manager)
EXE_NAME = "MultimediaAutoTool"  # exe and folder name: shortcuts, pins and Setup depend on it, never change
ICON = PKG / "resources" / "icons" / "app.ico"

# --- version: VERSION file -> src/mat/_version.py (bundled as mat._version) -------------------
runpy.run_path(str(ROOT / "scripts" / "gen_version.py"), run_name="__gen__")["main"]([])
VERSION = (ROOT / "VERSION").read_text("utf-8").strip()
_nums = [int(x) for x in re.match(r"(\d+)\.(\d+)\.(\d+)", VERSION).groups()]
FILEVERS = tuple(_nums + [0])  # 1.0.0 -> (1, 0, 0, 0)
FILEVERS_STR = ".".join(map(str, FILEVERS))

version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=FILEVERS, prodvers=FILEVERS, mask=0x3F, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
    kids=[
        StringFileInfo([
            StringTable("040904B0", [
                StringStruct("CompanyName", "dunx"),
                StringStruct("FileDescription", APP_NAME),
                StringStruct("FileVersion", FILEVERS_STR),
                StringStruct("InternalName", EXE_NAME),
                StringStruct("LegalCopyright", "© 2026 dunx"),
                StringStruct("OriginalFilename", EXE_NAME + ".exe"),
                StringStruct("ProductName", APP_NAME),
                StringStruct("ProductVersion", VERSION),
            ])
        ]),
        VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
    ],
)
os.makedirs(workpath, exist_ok=True)  # noqa: F821 - injected by PyInstaller
VERSION_FILE = os.path.join(workpath, "file_version_info.txt")  # noqa: F821
Path(VERSION_FILE).write_text(str(version_info), "utf-8")

# --- Qt modules: keep what the code imports, exclude the rest -------------------------------
import PySide6  # noqa: E402

_used = {"QtCore", "QtGui", "QtWidgets", "QtSvg"}  # QtSvg: SVG icons (theme.tinted_icon)
for py in PKG.rglob("*.py"):
    _used.update(re.findall(r"PySide6\.(Qt\w+)", py.read_text("utf-8", errors="ignore")))
_qt_excludes = sorted(f"PySide6.{m}" for m in PySide6.__all__ if m not in _used)
print(f"[mat.spec] Qt modules kept: {sorted(_used)}")

EXCLUDES = _qt_excludes + [
    "tkinter", "_tkinter", "turtle", "pydoc_data", "lib2to3", "idlelib", "test",
    "pytest", "_pytest", "pluggy", "iniconfig", "pygments", "PyInstaller", "setuptools", "pip",
]

# DLLs / plugins a QtWidgets app never loads: software OpenGL, PDF image plugin, the virtual keyboard
# input context (it drags in Qt Quick/QML DLLs) and the OpenSSL TLS backend. QNetworkAccessManager
# (thumbnails over HTTPS) uses the native Windows "schannel" backend, which is kept.
_DROP_NAMES = {
    "opengl32sw.dll", "d3dcompiler_47.dll", "qpdf.dll", "qtvirtualkeyboardplugin.dll",
    "qopensslbackend.dll", "qcertonlybackend.dll", "libssl-3-x64.dll", "libcrypto-3-x64.dll",
}
_DROP_PREFIXES = ("qt6qml", "qt6quick", "qt6virtualkeyboard", "qt6pdf", "qt6webengine", "qt63d")
_DROP_DIRS = ("qml", "qmltooling", "networkinformation", "position", "sensors", "multimedia", "sqldrivers", "webview", "renderers")


def _keep(entry) -> bool:
    dest = entry[0].replace("\\", "/").lower()
    parts = dest.split("/")
    # bytecode caches left in src/mat/resources (e.g. ytdlp_plugins after a run from source)
    if parts[0] == "resources" and ("__pycache__" in parts or parts[-1].endswith(".pyc")):
        return False
    if parts[-1] in _DROP_NAMES or parts[-1].startswith(_DROP_PREFIXES):
        return False
    if "pyside6" in parts and any(d in parts for d in _DROP_DIRS):
        return False
    # Qt translations: the app has its own i18n; keep only English / Vietnamese Qt catalogs
    if "translations" in parts and parts[-1].endswith(".qm") and not re.search(r"_(en|vi)\.qm$", parts[-1]):
        return False
    # Qt DLLs of excluded modules sometimes come in through plugins
    m = re.match(r"qt6(\w+?)\.dll$", parts[-1])
    if m and f"PySide6.Qt{m.group(1)}".lower() in {e.lower() for e in _qt_excludes}:
        return False
    return True


# --- every module of the package --------------------------------------------------------------
# ui/backend.py loads mat.core.downloader / converter / updater with importlib (optional backends),
# which PyInstaller's static analysis cannot see. List the whole package from the file system.
# src/mat/resources is data: its .py files (yt-dlp plugins) are run by yt-dlp.exe, not imported by the app.
def _package_modules() -> list[str]:
    mods = []
    for py in sorted(PKG.rglob("*.py")):
        rel = py.relative_to(SRC).with_suffix("")
        if "__pycache__" in rel.parts or rel.name == "__main__" or rel.parts[:2] == ("mat", "resources"):
            continue
        parts = rel.parts[:-1] if rel.name == "__init__" else rel.parts
        mods.append(".".join(parts))
    return mods


HIDDEN_IMPORTS = sorted(set(_package_modules()) | {"mat._version"})
print(f"[mat.spec] {len(HIDDEN_IMPORTS)} package modules: {', '.join(HIDDEN_IMPORTS)}")

block_cipher = None

a = Analysis(  # noqa: F821
    [str(PKG / "__main__.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=[(str(PKG / "resources"), "resources")],
    hiddenimports=HIDDEN_IMPORTS,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=0,
)

_before = len(a.binaries) + len(a.datas)
a.binaries = [b for b in a.binaries if _keep(b)]
a.datas = [d for d in a.datas if _keep(d)]
print(f"[mat.spec] dropped {_before - len(a.binaries) - len(a.datas)} unneeded binaries/datas")

pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=EXE_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # UPX-packed exes trigger far more antivirus false positives
    console=False,
    disable_windowed_traceback=False,
    icon=str(ICON),
    version=VERSION_FILE,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=EXE_NAME,
)
