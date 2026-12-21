"""User settings: a flat dataclass persisted as JSON in :func:`mat.core.paths.settings_file`.

Design rules
* Loading never raises: a missing, corrupt or partially-wrong file yields defaults for the
  broken fields and a warning in the log (``mat.settings``).
* Unknown keys are ignored (forward compatibility), wrong types fall back to the default.
* Saving is atomic and thread-safe: a module lock serialises writers, each write goes to a
  unique ``settings.json.<pid>.<uuid>.tmp`` and is moved with ``os.replace`` (retried while
  Windows / antivirus / cloud sync briefly holds the target).
* No Qt dependency - testable with plain pytest.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from mat.core import paths

log = logging.getLogger("mat.settings")

LANGUAGES = ("auto", "en", "vi")
THEMES = ("auto", "light", "dark")
DEFAULT_FILENAME_TEMPLATE = "%(title).80s [%(id)s].%(ext)s"


@dataclass
class Settings:
    """All persisted user preferences. Keep every field JSON-serialisable."""

    # general
    language: str = "auto"  # auto | en | vi
    theme: str = "auto"  # auto | light | dark
    check_updates_on_start: bool = True
    last_update_check: str = ""  # ISO timestamp, "" = never

    # download page
    output_dir: str = ""  # "" -> paths.default_output_dir()
    filename_template: str = DEFAULT_FILENAME_TEMPLATE
    max_parallel_downloads: int = 2
    download_mode: str = "video"  # video | audio
    download_quality: str = "best"  # best | 2160 | 1440 | 1080 | 720 | 480 | 360
    download_container: str = "mp4"  # mp4 | mkv | webm
    audio_format: str = "mp3"  # mp3 | m4a | flac | wav | opus
    download_playlist: bool = False
    download_subtitles: bool = False
    subtitle_langs: str = "vi,en"
    embed_thumbnail: bool = False
    prefer_h264: bool = False  # video mode: MP4 with H.264 + AAC-LC, converted after the download if needed
    cookies_file: str = ""
    rate_limit: str = ""  # yt-dlp syntax e.g. "5M", "" = unlimited

    # convert page
    convert_output_dir: str = ""  # "" -> same folder as source
    max_parallel_converts: int = 1
    hw_accel: bool = True
    hw_caps_cache: dict[str, Any] = field(default_factory=dict)  # filled by core.hwaccel
    last_video_preset: str = "mp4_h264"
    last_audio_preset: str = "mp3_320"
    convert_quality: int = 50  # Convert quality slider 0..100 (= converter.DEFAULT_QUALITY -> preset default CRF)

    # merge page (output folder, quality and HW encoders are shared with the convert page)
    merge_mode: str = "music"  # music | join_video | join_audio | mux
    merge_music_mix: bool = True  # True: mix with the video's sound, False: replace it
    merge_orig_volume: int = 100  # percent 0..200
    merge_music_volume: int = 40  # percent 0..200
    merge_music_length: str = "video"  # video | music | shorter
    merge_music_loop: bool = True
    merge_fade_out: int = 2  # seconds 0..10, 0 = off
    merge_fade_in: int = 0  # seconds 0..10, 0 = off
    merge_transition: str = "none"  # none | fade | fadeblack | slideleft
    merge_transition_ms: int = 1000  # 500..2000
    merge_frame: str = "first"  # first | largest | 2160 | 1080 | 720
    merge_fps: str = "first"  # first | 24 | 30 | 60
    merge_video_format: str = "mp4_h264"  # mp4_h264 | mp4_h265 | mkv | keep
    merge_crossfade: int = 0  # seconds 0..10, 0 = butt joint
    merge_gap: int = 0  # seconds 0..10
    merge_loudnorm: bool = False
    merge_audio_format: str = "auto"  # auto | keep | mp3_320 | aac_256 | flac | wav | alac | opus_160 | vorbis
    merge_sample_rate: str = "keep"  # keep | 44100 | 48000 | 96000 | 192000
    merge_bit_depth: str = "keep"  # keep | 16 | 24 | 32
    merge_mux_length: str = "video"  # video | shorter
    merge_share_mp4: bool = False

    # window
    window_geometry: str = ""  # base64(QMainWindow.saveGeometry())
    window_maximized: bool = False

    # ---- helpers --------------------------------------------------------------

    def effective_output_dir(self) -> Path:
        return Path(self.output_dir) if self.output_dir else paths.default_output_dir()

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Settings":
        """Build from a dict, tolerating unknown keys and wrong types."""
        kwargs: dict[str, Any] = {}
        defaults = cls()
        for f in fields(cls):
            if f.name not in data:
                continue
            value = data[f.name]
            default = getattr(defaults, f.name)
            if _type_ok(value, default):
                kwargs[f.name] = value
            else:
                log.warning("settings: %s has wrong type %s, using default", f.name, type(value).__name__)
        s = cls(**kwargs)
        s._validate()
        return s

    def _validate(self) -> None:
        if self.language not in LANGUAGES:
            log.warning("settings: unknown language %r, using auto", self.language)
            self.language = "auto"
        if self.theme not in THEMES:
            log.warning("settings: unknown theme %r, using auto", self.theme)
            self.theme = "auto"
        self.max_parallel_downloads = max(1, min(8, self.max_parallel_downloads))
        self.max_parallel_converts = max(1, min(8, self.max_parallel_converts))
        self.convert_quality = max(0, min(100, self.convert_quality))
        if not self.filename_template.strip():
            self.filename_template = DEFAULT_FILENAME_TEMPLATE
        self._validate_merge()

    def _validate_merge(self) -> None:
        """Out-of-range numbers are clamped, unknown choices fall back to the default."""
        defaults = Settings.__dataclass_fields__
        for name, allowed in _MERGE_CHOICES.items():
            if getattr(self, name) not in allowed:
                log.warning("settings: unknown %s %r, using default", name, getattr(self, name))
                setattr(self, name, defaults[name].default)
        for name, (lo, hi) in _MERGE_RANGES.items():
            setattr(self, name, max(lo, min(hi, getattr(self, name))))


_MERGE_CHOICES: dict[str, tuple[str, ...]] = {
    "merge_mode": ("music", "join_video", "join_audio", "mux"),
    "merge_music_length": ("video", "music", "shorter"),
    "merge_transition": ("none", "fade", "fadeblack", "slideleft"),
    "merge_frame": ("first", "largest", "2160", "1080", "720"),
    "merge_fps": ("first", "24", "30", "60"),
    "merge_video_format": ("mp4_h264", "mp4_h265", "mkv", "keep"),
    "merge_audio_format": ("auto", "keep", "mp3_320", "aac_256", "flac", "wav", "alac", "opus_160", "vorbis"),
    "merge_sample_rate": ("keep", "44100", "48000", "96000", "192000"),
    "merge_bit_depth": ("keep", "16", "24", "32"),
    "merge_mux_length": ("video", "shorter"),
}
_MERGE_RANGES: dict[str, tuple[int, int]] = {
    "merge_orig_volume": (0, 200),
    "merge_music_volume": (0, 200),
    "merge_fade_out": (0, 10),
    "merge_fade_in": (0, 10),
    "merge_transition_ms": (500, 2000),
    "merge_crossfade": (0, 10),
    "merge_gap": (0, 10),
}


def _type_ok(value: Any, default: Any) -> bool:
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, int):
        return isinstance(value, int) and not isinstance(value, bool)
    if isinstance(default, str):
        return isinstance(value, str)
    if isinstance(default, dict):
        return isinstance(value, dict)
    if isinstance(default, list):
        return isinstance(value, list)
    return True


def load(path: Path | None = None) -> Settings:
    """Read settings from *path* (default: :func:`paths.settings_file`). Never raises."""
    path = path or paths.settings_file()
    if not path.exists():
        log.info("settings: %s not found, using defaults", path)
        return Settings()
    try:
        raw = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("settings: cannot parse %s (%s), using defaults", path, exc)
        _backup_corrupt(path)
        return Settings()
    if not isinstance(raw, dict):
        log.warning("settings: %s is not a JSON object, using defaults", path)
        _backup_corrupt(path)
        return Settings()
    return Settings.from_dict(raw)


_save_lock = threading.Lock()
REPLACE_ATTEMPTS = 10
REPLACE_DELAY = 0.05  # seconds, doubled up to 0.5 s


def save(settings: Settings, path: Path | None = None) -> bool:
    """Atomically write *settings* to *path*. Returns False (and logs) on failure. Thread-safe."""
    path = path or paths.settings_file()
    with _save_lock:
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(settings.to_dict(), indent=2, ensure_ascii=False) + "\n", "utf-8")
            _replace_with_retry(tmp, path)
            return True
        except OSError as exc:
            log.error("settings: cannot write %s: %s", path, exc)
            try:
                tmp.unlink()
            except OSError:
                pass
            return False


def _replace_with_retry(src: Path, dst: Path) -> None:
    """``os.replace`` retried on PermissionError (target briefly locked by another reader)."""
    delay = REPLACE_DELAY
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.5)


def _backup_corrupt(path: Path) -> None:
    try:
        backup = path.with_suffix(".json.corrupt")
        os.replace(path, backup)
        log.warning("settings: moved corrupt file to %s", backup)
    except OSError:
        pass


# ---- process-wide instance ---------------------------------------------------

_current: Settings | None = None


def current() -> Settings:
    """The settings object shared by the running app (loaded lazily)."""
    global _current
    if _current is None:
        _current = load()
    return _current


def set_current(settings: Settings) -> None:
    """Replace the shared instance (used by app start-up and tests)."""
    global _current
    _current = settings


def save_current() -> bool:
    return save(current())
