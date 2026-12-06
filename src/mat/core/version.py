"""Application version and release date.

Single source of truth is the repo-root ``VERSION`` and ``RELEASE_DATE`` files.
At build time ``scripts/gen_version.py`` writes ``mat/_version.py`` so the frozen
app does not need those files; from source we fall back to reading them.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

log = logging.getLogger("mat.version")

_FALLBACK_VERSION = "0.0.0"
_FALLBACK_DATE = "1970-01-01"


@dataclass(frozen=True)
class VersionInfo:
    """Version metadata plus where it was read from (``"module"`` or ``"files"``)."""

    version: str
    release_date: str
    source: str


def _repo_root() -> Path:
    # src/mat/core/version.py -> repo root is three levels up from "mat"
    return Path(__file__).resolve().parents[3]


def _read_file(path: Path, fallback: str) -> str:
    try:
        text = path.read_text("utf-8").strip()
        return text or fallback
    except OSError:
        log.warning("cannot read %s; using fallback %r", path, fallback)
        return fallback


@lru_cache(maxsize=1)
def version_info() -> VersionInfo:
    """Return version info, preferring the generated ``mat._version`` module."""
    try:
        from mat import _version  # type: ignore[attr-defined]

        return VersionInfo(_version.__version__, _version.__release_date__, "module")
    except ImportError:
        pass
    root = _repo_root()
    return VersionInfo(
        _read_file(root / "VERSION", _FALLBACK_VERSION),
        _read_file(root / "RELEASE_DATE", _FALLBACK_DATE),
        "files",
    )


def app_version() -> str:
    """SemVer string, e.g. ``"1.0.0"``."""
    return version_info().version


def release_date() -> str:
    """ISO date string, e.g. ``"2026-12-03"``."""
    return version_info().release_date
