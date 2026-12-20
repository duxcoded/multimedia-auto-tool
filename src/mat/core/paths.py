r"""Every filesystem location the app uses, in one place.

Layout (Windows):
    %LOCALAPPDATA%\MultimediaAutoTool\bin     engines (yt-dlp, ffmpeg, ffprobe, deno) - updatable
    %LOCALAPPDATA%\MultimediaAutoTool\logs    app.log (rotating)
    %APPDATA%\MultimediaAutoTool\settings.json
    %USERPROFILE%\Videos\Multimedia Auto Tool  default output dir

Environment overrides (for tests / portable mode):
    MAT_DATA_DIR    replaces %LOCALAPPDATA%\MultimediaAutoTool
    MAT_CONFIG_DIR  replaces %APPDATA%\MultimediaAutoTool
    MAT_BIN_DIR     replaces <data>\bin

Resources (i18n, styles, icons, bundled engines) are read through :func:`resource`,
which works both from source and inside a PyInstaller bundle (``sys._MEIPASS``).
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

log = logging.getLogger("mat.paths")

APP_NAME = "Download"  # display name only (also app.name in i18n, installer/mat.spec and setup.iss)
# Identifiers from before the app was renamed. Installed copies, user data and updates depend on them: never change.
APP_ID = "MultimediaAutoTool"  # data and settings folders
OUTPUT_FOLDER = "Multimedia Auto Tool"  # default download folder inside Videos
ORG_NAME = "dunx"


def is_frozen() -> bool:
    """True when running from a PyInstaller bundle."""
    return getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS")


def repo_root() -> Path:
    """Repository root when running from source (``src/mat/core/paths.py`` -> 3 up)."""
    return Path(__file__).resolve().parents[3]


def _env_path(var: str) -> Path | None:
    value = os.environ.get(var)
    return Path(value).expanduser() if value else None


def _known_folder(var: str, fallback: Path) -> Path:
    value = os.environ.get(var)
    return Path(value) if value else fallback


# ---- writable locations ------------------------------------------------------

def data_dir() -> Path:
    """``%LOCALAPPDATA%\\MultimediaAutoTool`` (engines, logs)."""
    override = _env_path("MAT_DATA_DIR")
    if override:
        return override
    return _known_folder("LOCALAPPDATA", Path.home() / "AppData" / "Local") / APP_ID


def bin_dir() -> Path:
    """Directory holding the engine executables."""
    return _env_path("MAT_BIN_DIR") or data_dir() / "bin"


def logs_dir() -> Path:
    return data_dir() / "logs"


def log_file() -> Path:
    return logs_dir() / "app.log"


def config_dir() -> Path:
    """``%APPDATA%\\MultimediaAutoTool`` (settings)."""
    override = _env_path("MAT_CONFIG_DIR")
    if override:
        return override
    return _known_folder("APPDATA", Path.home() / "AppData" / "Roaming") / APP_ID


def settings_file() -> Path:
    return config_dir() / "settings.json"


def default_output_dir() -> Path:
    """``%USERPROFILE%\\Videos\\Multimedia Auto Tool``."""
    return Path.home() / "Videos" / OUTPUT_FOLDER


def temp_dir() -> Path:
    """Scratch space for downloads of updates / engine archives."""
    return data_dir() / "tmp"


def ensure_dirs() -> None:
    """Create every writable directory the app relies on (idempotent)."""
    for p in (data_dir(), bin_dir(), logs_dir(), config_dir(), temp_dir()):
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            log.error("cannot create %s: %s", p, exc)


# ---- read-only resources -----------------------------------------------------

def resource_root() -> Path:
    """Folder that contains ``i18n/``, ``styles/``, ``icons/`` (and ``engines/`` when bundled)."""
    if is_frozen():
        return Path(sys._MEIPASS) / "resources"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parents[1] / "resources"


def resource(relpath: str | os.PathLike[str]) -> Path:
    """Absolute path of a resource, e.g. ``resource("i18n/en.json")``.

    The path is returned even if it does not exist; callers decide how to handle that.
    """
    return resource_root() / Path(relpath)


def dev_engines_dir() -> Path | None:
    """``<repo>/build/engines`` when running from source and it exists, else ``None``.

    Lets developers run ``python -m mat`` without copying engines into ``%LOCALAPPDATA%``.
    Never used when frozen.
    """
    if is_frozen():
        return None
    candidate = repo_root() / "build" / "engines"
    return candidate if candidate.is_dir() else None
