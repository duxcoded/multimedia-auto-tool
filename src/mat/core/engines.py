r"""Locate the external engines (yt-dlp, ffmpeg, ffprobe, deno) and read their versions.

Search order for ``<name>.exe``:
1. :func:`paths.bin_dir` (``%LOCALAPPDATA%\MultimediaAutoTool\bin`` or ``MAT_BIN_DIR``)
2. ``<repo>/build/engines`` - **only when running from source** (developer convenience)

Every subprocess in this package must use :func:`popen_kwargs` so no console window flashes.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mat.core import paths

log = logging.getLogger("mat.engines")

ENGINES: tuple[str, ...] = ("yt-dlp", "ffmpeg", "ffprobe", "deno")
"""Canonical engine names; the executable is always ``<name>.exe``."""

VERSION_TIMEOUT = 15.0

_VERSION_ARGS: dict[str, list[str]] = {
    "yt-dlp": ["--version"],
    "ffmpeg": ["-version"],
    "ffprobe": ["-version"],
    "deno": ["--version"],
}

_FFMPEG_VERSION = re.compile(r"^ff\w+ version (\S+)", re.IGNORECASE)
_DENO_VERSION = re.compile(r"^deno (\S+)", re.IGNORECASE)

_version_cache: dict[tuple[Path, float], str | None] = {}


@dataclass(frozen=True)
class EngineInfo:
    """Where an engine lives and which version it reports (``None`` = not found / unreadable)."""

    name: str
    path: Path | None
    version: str | None

    @property
    def available(self) -> bool:
        return self.path is not None


def popen_kwargs() -> dict[str, Any]:
    """Keyword arguments for ``subprocess.Popen/run`` that hide the console window on Windows."""
    kw: dict[str, Any] = {}
    if sys.platform == "win32":
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = subprocess.SW_HIDE
        kw["startupinfo"] = si
    return kw


def exe_name(name: str) -> str:
    return f"{name}.exe" if sys.platform == "win32" else name


def search_dirs() -> list[Path]:
    """Directories searched for engines, in priority order."""
    dirs = [paths.bin_dir()]
    dev = paths.dev_engines_dir()
    if dev is not None and dev not in dirs:
        dirs.append(dev)
    return dirs


def find(name: str) -> Path | None:
    """Absolute path of ``<name>.exe`` or ``None``."""
    if name not in ENGINES:
        raise ValueError(f"unknown engine {name!r}")
    for d in search_dirs():
        p = d / exe_name(name)
        if p.is_file():
            return p
    return None


def require(name: str) -> Path:
    """Like :func:`find` but raises :class:`EngineMissingError`."""
    p = find(name)
    if p is None:
        raise EngineMissingError(name)
    return p


class EngineMissingError(RuntimeError):
    def __init__(self, name: str) -> None:
        super().__init__(f"engine not found: {name}")
        self.name = name


def missing() -> list[str]:
    """Names of engines that cannot be found."""
    return [n for n in ENGINES if find(n) is None]


def version(name: str, path: Path | None = None, use_cache: bool = True) -> str | None:
    """Run ``<exe> --version`` (or ``-version``) and return a short version string."""
    path = path or find(name)
    if path is None:
        return None
    try:
        key = (path, path.stat().st_mtime)
    except OSError:
        return None
    if use_cache and key in _version_cache:
        return _version_cache[key]
    result = _read_version(name, path)
    _version_cache[key] = result
    return result


def _read_version(name: str, path: Path) -> str | None:
    try:
        proc = subprocess.run(
            [str(path), *_VERSION_ARGS[name]],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=VERSION_TIMEOUT,
            **popen_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("engines: cannot run %s: %s", path, exc)
        return None
    out = (proc.stdout or "") + (proc.stderr or "")
    return parse_version_output(name, out)


def parse_version_output(name: str, output: str) -> str | None:
    """Pure parser for the text printed by ``<engine> --version`` (unit-tested)."""
    first = next((ln.strip() for ln in output.splitlines() if ln.strip()), "")
    if not first:
        return None
    if name == "yt-dlp":
        return first.split()[0]
    if name in ("ffmpeg", "ffprobe"):
        m = _FFMPEG_VERSION.match(first)
        return m.group(1) if m else first
    if name == "deno":
        m = _DENO_VERSION.match(first)
        return m.group(1) if m else first
    return first


def info(name: str) -> EngineInfo:
    p = find(name)
    return EngineInfo(name, p, version(name, p) if p else None)


def status() -> dict[str, EngineInfo]:
    """``{name: EngineInfo}`` for every engine."""
    return {n: info(n) for n in ENGINES}


def invalidate_cache() -> None:
    """Forget cached versions (call after an engine update)."""
    _version_cache.clear()


def bootstrap_from_bundle(force: bool = False) -> list[str]:
    """Copy engines shipped inside the installer (``resource("engines")``) into ``bin_dir``.

    Only engines that are missing in ``bin_dir`` are copied unless *force*. Returns the
    names copied. Safe to call on every start-up; a portable build without bundled engines
    simply returns ``[]``.
    """
    src_dir = paths.resource("engines")
    if not src_dir.is_dir():
        return []
    dst_dir = paths.bin_dir()
    try:
        dst_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        log.error("engines: cannot create %s: %s", dst_dir, exc)
        return []
    copied: list[str] = []
    for name in ENGINES:
        src = src_dir / exe_name(name)
        dst = dst_dir / exe_name(name)
        if not src.is_file() or (dst.is_file() and not force):
            continue
        try:
            shutil.copy2(src, dst)
            copied.append(name)
            log.info("engines: bootstrapped %s -> %s", name, dst)
        except OSError as exc:
            log.error("engines: cannot copy %s: %s", src, exc)
    if copied:
        invalidate_cache()
    return copied
