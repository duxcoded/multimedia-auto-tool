"""Detect usable hardware video encoders (NVENC / Intel QSV / AMD AMF).

``ffmpeg -encoders`` only says what the *build* supports. A build can list ``h264_nvenc`` on a
machine without an NVIDIA GPU, so every candidate is verified by encoding one black frame
(:func:`test_encoder`). The result is cached in ``settings.hw_caps_cache`` keyed by the ffmpeg
version (:func:`cached`, :func:`detect_and_cache`).
"""

from __future__ import annotations

import logging
import re
import subprocess
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from PySide6.QtCore import QObject, Signal

from mat.core import engines, errors

if TYPE_CHECKING:  # pragma: no cover
    from mat.core.settings import Settings

log = logging.getLogger("mat.hwaccel")

Codec = Literal["h264", "hevc", "av1"]
VENDORS: tuple[str, ...] = ("nvenc", "qsv", "amf")  # priority order
CODECS: tuple[str, ...] = ("h264", "hevc", "av1")
CANDIDATES: tuple[str, ...] = tuple(f"{c}_{v}" for v in VENDORS for c in CODECS)
TEST_TIMEOUT = 10.0

_ENCODER_LINE = re.compile(r"^\s*([VAS][F.][S.][X.][B.][D.])\s+(\S+)")


@dataclass(frozen=True)
class HwCaps:
    h264_nvenc: bool = False
    hevc_nvenc: bool = False
    av1_nvenc: bool = False
    h264_qsv: bool = False
    hevc_qsv: bool = False
    av1_qsv: bool = False
    h264_amf: bool = False
    hevc_amf: bool = False
    av1_amf: bool = False
    ffmpeg_version: str = ""  # invalidates the cache when ffmpeg changes
    detected_at: str = ""  # ISO 8601

    def encoder_for(self, codec: Codec) -> str | None:
        """Best working HW encoder for *codec* (nvenc > qsv > amf) or ``None``."""
        for vendor in VENDORS:
            name = f"{codec}_{vendor}"
            if getattr(self, name, False):
                return name
        return None

    def any(self) -> bool:
        return any(getattr(self, n) for n in CANDIDATES)

    def encoders(self) -> list[str]:
        """Names of all working encoders, priority order."""
        return [n for n in CANDIDATES if getattr(self, n)]

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "HwCaps":
        names = {f.name: f.type for f in fields(cls)}
        kwargs = {}
        for k, v in (d or {}).items():
            if k not in names:
                continue
            if k in CANDIDATES:
                kwargs[k] = bool(v)
            elif isinstance(v, str):
                kwargs[k] = v
        return cls(**kwargs)


def parse_encoders(output: str) -> set[str]:
    """Pure. Parse ``ffmpeg -encoders`` output into a set of encoder names."""
    names: set[str] = set()
    started = False
    for line in output.splitlines():
        if not started:
            if line.strip().startswith("------"):
                started = True
            continue
        m = _ENCODER_LINE.match(line)
        if m:
            names.add(m.group(2))
    return names


def list_encoders(ffmpeg: Path) -> set[str]:
    """``ffmpeg -hide_banner -encoders`` -> set of encoder names (empty on error)."""
    from mat.core.downloader import run_engine

    try:
        res = run_engine([str(ffmpeg), "-hide_banner", "-encoders"], timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        log.warning("hwaccel: cannot list encoders", exc_info=True)
        return set()
    return parse_encoders(res.stdout.decode("utf-8", "replace"))


def test_args(ffmpeg: Path, encoder: str) -> list[str]:
    """Pure. One-frame test encode command."""
    return [
        str(ffmpeg), "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.1",
        "-frames:v", "1", "-c:v", encoder, "-f", "null", "-",
    ]


def test_encoder(ffmpeg: Path, encoder: str, timeout: float = 20.0) -> bool:
    """Encode one black frame with *encoder*; exit code 0 = usable."""
    from mat.core.downloader import run_engine

    try:
        res = run_engine(test_args(ffmpeg, encoder), timeout=timeout)  # stdout/stderr = PIPE
    except (OSError, subprocess.TimeoutExpired):
        log.info("hwaccel: %s test timed out / failed to start", encoder)
        return False
    ok = res.returncode == 0
    if not ok:
        # ffmpeg's stderr ("Error while opening encoder ...") is captured, never shown on the console;
        # it is expected on machines without that GPU, so keep it at DEBUG.
        log.info("hwaccel: %s not available (exit %s)", encoder, res.returncode)
        log.debug("hwaccel: %s stderr: %s", encoder, res.stderr.decode("utf-8", "replace").strip()[:300])
    return ok


def detect(ffmpeg: Path | None = None, timeout: float = TEST_TIMEOUT) -> HwCaps:
    """Blocking. Test every HW encoder that the ffmpeg build lists (in parallel)."""
    ffmpeg = ffmpeg or engines.find("ffmpeg")
    if ffmpeg is None:
        return HwCaps()
    listed = list_encoders(ffmpeg)
    todo = [n for n in CANDIDATES if n in listed]
    results: dict[str, bool] = {}
    if todo:
        with ThreadPoolExecutor(max_workers=min(4, len(todo))) as pool:
            for name, ok in zip(todo, pool.map(lambda n: test_encoder(ffmpeg, n, timeout), todo)):
                results[name] = ok
    caps = HwCaps(
        **results,
        ffmpeg_version=engines.version("ffmpeg", ffmpeg) or "",
        detected_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    log.info("hwaccel: listed=%s working=%s", todo, caps.encoders())
    return caps


def cached(settings: "Settings") -> HwCaps | None:
    """Cached caps from ``settings.hw_caps_cache``; ``None`` if absent or ffmpeg changed."""
    data = settings.hw_caps_cache or {}
    if not data:
        return None
    caps = HwCaps.from_dict(data)
    current = engines.version("ffmpeg") or ""
    if not caps.ffmpeg_version or caps.ffmpeg_version != current:
        return None
    return caps


def store_caps(settings: "Settings", caps: HwCaps) -> bool:
    """Put *caps* in ``settings.hw_caps_cache`` and save. **Call on the GUI thread** (the thread
    that owns the shared Settings object), e.g. from the slot connected to
    ``HwDetectWorker.finished``."""
    from mat.core import settings as settings_mod

    settings.hw_caps_cache = caps.to_dict()
    return settings_mod.save(settings)


def detect_and_cache(settings: "Settings") -> HwCaps:
    """Blocking :func:`detect` + :func:`store_caps`. For scripts / the GUI thread only - a worker
    thread must not mutate the shared Settings (use :class:`HwDetectWorker` instead)."""
    caps = detect()
    store_caps(settings, caps)
    return caps


class HwDetectWorker(QObject):
    """Return cached caps or run :func:`detect` in a QThread. **Never writes settings**: the UI
    slot receiving ``finished`` calls :func:`store_caps` on the GUI thread if it wants to cache."""

    finished = Signal(object)  # HwCaps
    failed = Signal(str, str)

    def __init__(self, settings: "Settings | None" = None, force: bool = False, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._force = force

    def run(self) -> None:
        from mat.core import settings as settings_mod

        try:
            s = self._settings or settings_mod.current()
            caps = None if self._force else cached(s)  # read-only
            if caps is None:
                caps = detect()
        except Exception:  # noqa: BLE001
            log.exception("hw detection crashed")
            self.failed.emit(errors.GENERIC, traceback.format_exc())
        else:
            self.finished.emit(caps)
