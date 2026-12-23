"""In-process fakes that follow the core contracts in ``project-docs/01-architecture.md``.

* :class:`FakeDownloadQueue` / :class:`FakeConvertQueue` / :class:`FakeMergeQueue` - same signals and methods as the real
  queues; jobs never start on their own: tests drive them with ``start / progress / status /
  finish / fail`` which emit the job signals exactly like a running job would.
* :class:`FakeUpdater` - module-like object with ``check_app_update``, ``download_and_install_app``,
  ``check_engine_updates``, ``engine_update_available``, ``update_engine`` (progress callbacks
  fire synchronously inside the worker thread, like the real one).
* :class:`FakeBackend` - plugs all of it into :mod:`mat.ui.backend`; ``missing=`` simulates
  modules that are not built yet.
"""

from __future__ import annotations

import dataclasses

import threading
import types
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal

from mat.ui.backend import Backend

# ---------------------------------------------------------------------------- downloader


@dataclass(frozen=True)
class DownloadOptions:
    url: str
    mode: str = "video"
    quality: str = "best"
    container: str = "mp4"
    audio_format: str = "mp3"
    playlist: bool = False
    subtitles: bool = False
    subtitle_langs: str = "vi,en"
    embed_thumbnail: bool = False
    prefer_h264: bool = False
    cookies_file: str = ""
    output_dir: Path = field(default_factory=lambda: Path.home() / "Videos" / "Multimedia Auto Tool")
    filename_template: str = "%(title).80s [%(id)s].%(ext)s"
    rate_limit: str = ""


@dataclass(frozen=True)
class MediaInfo:
    url: str
    title: str
    uploader: str
    duration: float | None
    thumbnail_url: str | None
    formats: list = field(default_factory=list)
    is_playlist: bool = False
    entries: int = 1
    available_heights: tuple[int, ...] = ()
    raw: dict = field(default_factory=dict)


def make_media_info(url: str = "https://www.youtube.com/watch?v=dQw4w9WgXcQ", **kw: Any) -> MediaInfo:
    values: dict[str, Any] = {
        "url": url,
        "title": "Big Buck Bunny 4K - Blender Open Movie",
        "uploader": "Blender Studio",
        "duration": 634.0,
        "thumbnail_url": None,
        "available_heights": (2160, 1440, 1080, 720, 480, 360),
    }
    values.update(kw)
    return MediaInfo(**values)


class DownloadError(RuntimeError):
    def __init__(self, key: str, raw_log: str = "", **params: Any) -> None:
        super().__init__(key)
        self.key = key
        self.raw_log = raw_log
        self.params = params


# ---------------------------------------------------------------------------- converter


@dataclass(frozen=True)
class ConvertOptions:
    input_path: Path
    output_dir: Path | None = None
    kind: str = "video"
    preset: str = "mp4_h264"
    resolution: str = "keep"
    fps: str = "keep"
    crf: int | None = None
    hw_accel: bool = True
    trim_start: float | None = None
    trim_end: float | None = None
    sample_rate: str = "keep"
    bit_depth: str = "keep"
    loudnorm: bool = False
    audio_bitrate: str | None = None


@dataclass(frozen=True)
class StreamInfo:
    index: int
    kind: str
    codec: str
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    sample_rate: int | None = None
    channels: int | None = None
    bit_depth: int | None = None
    bitrate: int | None = None
    language: str | None = None
    attached_pic: bool = False
    profile: str = ""
    pix_fmt: str = ""
    codec_tag: str = ""
    duration: float | None = None
    rotation: int = 0  # merge fast path, display frame
    sar: str = ""
    color_transfer: str = ""


@dataclass(frozen=True)
class FileInfo:
    path: Path
    duration: float | None
    size: int
    format_name: str
    bitrate: int | None
    streams: list[StreamInfo]
    start_time: float = 0.0

    @property
    def video(self) -> StreamInfo | None:
        return next((s for s in self.streams if s.kind == "video" and not s.attached_pic), None)

    @property
    def audio(self) -> StreamInfo | None:
        return next((s for s in self.streams if s.kind == "audio"), None)

    @property
    def has_video(self) -> bool:
        return self.video is not None

    @property
    def width(self) -> int | None:
        return self.video.width if self.video else None

    @property
    def height(self) -> int | None:
        return self.video.height if self.video else None

    @property
    def sample_rate(self) -> int | None:
        return self.audio.sample_rate if self.audio else None

    @property
    def bit_depth(self) -> int | None:
        return self.audio.bit_depth if self.audio else None

    @property
    def codec(self) -> str:
        s = self.video or self.audio
        return s.codec if s else ""

    @property
    def is_lossy_audio(self) -> bool:
        return bool(self.audio and self.audio.codec in {"mp3", "aac", "opus", "vorbis"})


def make_file_info(path: str | Path) -> FileInfo:
    """Plausible FileInfo derived from the file name (``.mp3`` = lossy 44.1 kHz, ``.flac`` = 24/96...)."""
    p = Path(path)
    ext = p.suffix.lower()
    if ext in (".mp3", ".m4a", ".aac", ".opus", ".ogg"):
        codec = {".mp3": "mp3", ".m4a": "aac", ".aac": "aac", ".opus": "opus", ".ogg": "vorbis"}[ext]
        streams = [StreamInfo(0, "audio", codec, sample_rate=44100, channels=2, bitrate=320000)]
        return FileInfo(p, 245.3, 9_830_400, ext[1:], 320000, streams)
    if ext in (".flac", ".wav", ".aiff"):
        codec = {".flac": "flac", ".wav": "pcm_s24le", ".aiff": "pcm_s24be"}[ext]
        streams = [StreamInfo(0, "audio", codec, sample_rate=96000, channels=2, bit_depth=24)]
        return FileInfo(p, 312.0, 112_400_000, ext[1:], 4_600_000, streams)
    streams = [
        StreamInfo(0, "video", "h264", width=3840, height=2160, fps=29.97),
        StreamInfo(1, "audio", "aac", sample_rate=48000, channels=2, bitrate=192000),
    ]
    return FileInfo(p, 634.0, 1_288_490_188, "mov,mp4", 16_000_000, streams)


AUDIO_EXTS = {".mp3", ".m4a", ".flac", ".wav", ".opus", ".ogg", ".aac", ".wma", ".aiff"}


def make_info(path: str | Path, *, duration: float = 10.0, video: tuple | None | str = "auto",
              audio: tuple | None | str = "auto", size: int = 25_000_000, **video_kw: Any) -> Any:
    """A REAL ``converter.FileInfo`` with exactly the streams a merge test needs (the real
    ``merger.plan_merge`` reads it).

    ``video=(codec, width, height, fps)``, ``None`` (no picture) or ``"auto"`` (H.264 1080p30 unless the
    extension is an audio one); ``audio=(codec, sample_rate, channels[, bit_depth])`` or ``None``;
    ``video_kw`` go to the video StreamInfo (``rotation``, ``pix_fmt``, ``color_transfer``...).
    """
    from mat.core.converter import FileInfo as RealFileInfo
    from mat.core.converter import StreamInfo as RealStreamInfo

    ext = Path(path).suffix.lower()
    if video == "auto":
        video = None if ext in AUDIO_EXTS else ("h264", 1920, 1080, 30.0)
    if audio == "auto":
        audio = {".mp3": ("mp3", 44100, 2), ".flac": ("flac", 44100, 2, 16), ".wav": ("pcm_s16le", 44100, 2, 16),
                 ".opus": ("opus", 48000, 2), ".webm": ("opus", 48000, 2)}.get(ext, ("aac", 48000, 2))
    streams: list[Any] = []
    if video is not None:
        codec, w, h, fps = video
        streams.append(RealStreamInfo(len(streams), "video", codec, w, h, fps, None, None, None, None, None,
                                      duration=duration, pix_fmt=video_kw.pop("pix_fmt", "yuv420p"),
                                      sar=video_kw.pop("sar", "1:1"), profile=video_kw.pop("profile", "High"),
                                      **video_kw))
    if audio is not None:
        codec, sr, ch, *rest = audio
        streams.append(RealStreamInfo(len(streams), "audio", codec, None, None, None, sr, ch,
                                      rest[0] if rest else None, None, None, duration=duration))
    fmt = {".webm": "matroska,webm", ".mkv": "matroska,webm", ".mp3": "mp3", ".flac": "flac",
           ".wav": "wav"}.get(Path(path).suffix.lower(), "mov,mp4,m4a,3gp,3g2,mj2")
    return RealFileInfo(Path(path), duration, size, fmt, None, streams)


class ConvertError(DownloadError):
    pass


# ---------------------------------------------------------------------------- jobs & queues


class FakeJob(QObject):
    progress = Signal(float, str, str)
    status_changed = Signal(str)
    finished = Signal(str)
    failed = Signal(str, str)
    cancelled = Signal()
    log_line = Signal(str)

    def __init__(self, job_id: str, options: Any, title: str = "") -> None:
        super().__init__()
        self.job_id = job_id
        self.options = options
        self.title = title
        self.error_params: dict[str, Any] = {}
        self.conversion_failed = False
        self.used_encoder: str | None = None  # ConvertJob only
        self.state = "queued"

    def run(self) -> None:  # the fake never runs by itself
        pass

    def cancel(self) -> None:
        if self.state in ("queued", "running"):
            self.state = "cancelled"
            self.cancelled.emit()


class _FakeQueue(QObject):
    job_added = Signal(str, object)
    job_started = Signal(str)
    job_finished = Signal(str, str)
    queue_idle = Signal()

    def __init__(self, max_parallel: int = 2, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.max_parallel = max_parallel
        self.job_map: dict[str, FakeJob] = {}  # core exposes jobs() (a method), drivers use this dict
        self.added: list[Any] = []
        self.added_info: list[Any] = []
        self.cancelled_ids: list[str] = []
        self.removed: list[str] = []
        self.caps: Any = None

    # ---- contract -------------------------------------------------------------------
    def add(self, options: Any, info: Any = None) -> str:
        job_id = uuid.uuid4().hex
        job = FakeJob(job_id, options)
        self.job_map[job_id] = job
        self.added.append(options)
        self.added_info.append(info)
        self.job_added.emit(job_id, job)
        return job_id

    def cancel(self, job_id: str) -> None:
        job = self.job_map.get(job_id)
        if job is not None and job.state in ("queued", "running"):
            self.cancelled_ids.append(job_id)
            job.cancel()
            self.job_finished.emit(job_id, "cancelled")

    def cancel_all(self) -> None:
        for job_id in list(self.job_map):
            self.cancel(job_id)

    def retry(self, job_id: str) -> str:
        return self.add(self.job_map[job_id].options)

    def remove(self, job_id: str) -> None:
        job = self.job_map.get(job_id)
        if job is not None and job.state == "running":
            raise RuntimeError("running")
        self.job_map.pop(job_id, None)
        self.removed.append(job_id)

    def job(self, job_id: str) -> FakeJob | None:
        return self.job_map.get(job_id)

    def is_busy(self) -> bool:
        return any(j.state in ("queued", "running") for j in self.job_map.values())

    def jobs(self) -> list[FakeJob]:
        return list(self.job_map.values())

    def running_count(self) -> int:
        return sum(1 for j in self.job_map.values() if j.state == "running")

    def shutdown(self, timeout_ms: int = 10000) -> None:  # noqa: ARG002
        self.shutdown_called = True
        self.cancel_all()

    # ---- drivers for tests -------------------------------------------------------------
    def last_id(self) -> str:
        return list(self.job_map)[-1]

    def start(self, job_id: str) -> None:
        self.job_map[job_id].state = "running"
        self.job_started.emit(job_id)

    def emit_progress(self, job_id: str, pct: float, speed: str = "", eta: str = "") -> None:
        self.job_map[job_id].progress.emit(pct, speed, eta)

    def emit_status(self, job_id: str, key: str) -> None:
        self.job_map[job_id].status_changed.emit(key)

    def finish(self, job_id: str, out_path: str) -> None:
        job = self.job_map[job_id]
        job.state = "done"
        job.finished.emit(out_path)
        self.job_finished.emit(job_id, "done")

    def fail(self, job_id: str, key: str, raw: str = "", **params: Any) -> None:
        job = self.job_map[job_id]
        job.state = "failed"
        job.error_params = params
        job.failed.emit(key, raw)
        self.job_finished.emit(job_id, "failed")


class FakeDownloadQueue(_FakeQueue):
    pass


class FakeConvertQueue(_FakeQueue):
    def __init__(self, max_parallel: int = 1, parent: QObject | None = None) -> None:
        super().__init__(max_parallel, parent)


class FakeMergeQueue(_FakeQueue):
    """``MergeQueue.add(options, infos=None)``; jobs carry a title like ``MergeJob.title``."""

    def __init__(self, max_parallel: int = 1, parent: QObject | None = None) -> None:
        super().__init__(max_parallel, parent)

    def add(self, options: Any, infos: Any = None) -> str:  # type: ignore[override]
        job_id = uuid.uuid4().hex
        first = options.inputs[0].path if options.inputs else Path("merged")
        job = FakeJob(job_id, options, title=options.output_name or f"{Path(first).stem} - merged")
        job.infos = infos  # type: ignore[attr-defined]
        self.job_map[job_id] = job
        self.added.append(options)
        self.added_info.append(infos)
        self.job_added.emit(job_id, job)
        return job_id

    def retry(self, job_id: str) -> str:
        job = self.job_map[job_id]
        return self.add(job.options, getattr(job, "infos", None))




# ---------------------------------------------------------------------------- hwaccel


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
    ffmpeg_version: str = ""
    detected_at: str = ""

    def encoder_for(self, codec: str) -> str | None:
        for vendor in ("nvenc", "qsv", "amf"):
            if getattr(self, f"{codec}_{vendor}", False):
                return f"{codec}_{vendor}"
        return None

    def any(self) -> bool:
        return any(self.encoder_for(c) for c in ("h264", "hevc", "av1"))

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


# ---------------------------------------------------------------------------- updater


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    tag: str
    name: str
    body: str
    published_at: str
    asset_name: str
    asset_url: str
    asset_size: int
    sha256_url: str | None = None
    sha256: str | None = None
    html_url: str = ""


class UpdateError(RuntimeError):
    def __init__(self, key: str, raw_log: str = "", params: dict[str, Any] | None = None) -> None:
        super().__init__(key)
        self.key = key
        self.raw_log = raw_log
        self.params: dict[str, Any] = dict(params or {})


class FakeUpdater:
    """Module-like updater. Configure ``release``, ``engine_result``, ``fail_check`` before use."""

    UpdateError = UpdateError
    ReleaseInfo = ReleaseInfo

    def __init__(self) -> None:
        self.release: ReleaseInfo | None = None
        self.fail_check: str | None = None  # i18n key to raise from check_app_update
        self.fail_params: dict[str, Any] = {}  # UpdateError.params for fail_check / fail_engine_check
        self.fail_engine_check: str | None = None  # i18n key to raise from check_engine_updates
        self.engine_result: dict[str, tuple[str | None, str]] = {
            "yt-dlp": ("2026.11.20", "2026.12.06"),
            "ffmpeg": ("20261205", "20261205"),
            "deno": ("2.9.8", "2.9.8"),
        }
        self.installed: list[str] = []
        self.calls: list[str] = []
        self.portable = False
        self.portable_raise = False
        self.KEY_PORTABLE = "update.portable_hint"
        self.block = threading.Event()  # set() by default -> never blocks
        self.block.set()
        self.engine_block = threading.Event()  # same, for check_engine_updates / update_engine
        self.engine_block.set()
        self.cleanup_versions: list[str | None] = []

    @staticmethod
    def sample_release(version: str = "1.1.0") -> ReleaseInfo:
        return ReleaseInfo(
            version=version, tag=f"v{version}", name=f"Multimedia Auto Tool {version}",
            body="### What's new\n- Faster YouTube analysis\n- Hi-Res badge on the Convert page\n- Bug fixes",
            published_at="2026-12-20T08:00:00Z", asset_name=f"Multimedia-Auto-Tool-Setup-{version}.exe",
            asset_url="https://example.invalid/setup.exe", asset_size=95_000_000,
        )

    def check_app_update(self, current: str | None = None) -> ReleaseInfo | None:
        self.calls.append("check_app_update")
        self.block.wait(10)
        if self.fail_check:
            raise UpdateError(self.fail_check, "fake failure", self.fail_params)
        return self.release

    def download_and_install_app(self, info: ReleaseInfo, progress_cb: Any = None, cancel: Any = None,
                                 *, status_cb: Any = None, launch: bool = True) -> Path:
        self.calls.append("download_and_install_app")
        if self.portable_raise:  # what the core does in a portable copy
            raise UpdateError("update.portable_hint", self.release_page_url(info))
        if status_cb:
            status_cb("update.downloading")
        for i in range(1, 5):
            if cancel is not None and cancel.is_set():
                raise UpdateError("error.cancelled", "cancelled")
            if progress_cb:
                progress_cb(i * 25, 100)
        if status_cb:
            status_cb("update.verifying")
        return Path("setup.exe")

    def check_engine_updates(self) -> dict[str, tuple[str | None, str]]:
        self.calls.append("check_engine_updates")
        self.engine_block.wait(10)
        if self.fail_engine_check:
            raise UpdateError(self.fail_engine_check, "fake failure", self.fail_params)
        return dict(self.engine_result)

    @staticmethod
    def engine_update_available(name: str, current: str | None, latest: str | None, *, force: bool = False) -> bool:
        """Like the core: ffmpeg (YYYYMMDD builds) only counts when >= 30 days older, unless ``force``."""
        if not current:
            return True
        if not latest or latest == current:
            return False
        if name == "ffmpeg" and not force and current.isdigit() and latest.isdigit():
            import datetime as _d

            age = _d.date.fromisoformat(f"{latest[:4]}-{latest[4:6]}-{latest[6:8]}") - _d.date.fromisoformat(
                f"{current[:4]}-{current[4:6]}-{current[6:8]}")
            return age.days >= 30
        return True

    def updates_available(self, result: dict[str, tuple[str | None, str]], *, force: bool = False) -> list[str]:
        return [n for n, (c, latest) in result.items() if self.engine_update_available(n, c, latest, force=force)]

    def is_portable(self) -> bool:
        return self.portable

    def cleanup_temp(self, current_version: str | None = None) -> None:
        self.calls.append("cleanup_temp")
        self.cleanup_versions.append(current_version)

    @staticmethod
    def release_page_url(info: ReleaseInfo | None = None) -> str:
        url = getattr(info, "html_url", "") or ""
        return url if url.startswith("https://") else "https://github.com/duxcoded/multimedia-auto-tool/releases/latest"

    def update_engine(self, name: str, progress_cb: Any = None, cancel: Any = None, is_busy: Any = None) -> str:
        self.calls.append(f"update_engine:{name}")
        if is_busy is not None and is_busy():
            raise UpdateError("update.engines_busy", "busy")
        self.engine_block.wait(10)
        if cancel is not None and cancel.is_set():
            raise UpdateError("error.cancelled", "cancelled")
        if progress_cb:
            progress_cb(50, 100)
            progress_cb(100, 100)
        latest = self.engine_result[name][1]
        self.engine_result[name] = (latest, latest)
        self.installed.append(name)
        return latest


# ---------------------------------------------------------------------------- backend


class FakeBackend(Backend):
    """Backend whose modules are fakes. ``missing`` lists modules that behave as not built."""

    def __init__(self, missing: tuple[str, ...] = (), probe_delay: float = 0.0) -> None:
        super().__init__()
        self.missing = set(missing)
        self.updater = FakeUpdater()
        self.caps = HwCaps(h264_nvenc=True, hevc_nvenc=True, av1_nvenc=True, ffmpeg_version="fake")
        self.cached_caps: HwCaps | None = None  # what hwaccel.cached() returns (None = must detect)
        self.hw_detections = 0
        self.media: dict[str, MediaInfo] = {}
        self.probe_error: str | None = None
        self.probe_delay = probe_delay
        self.versions: dict[str, str | None] = {
            "yt-dlp": "2026.11.20", "ffmpeg": "N-129547-gf9808ae2ce-20261205", "ffprobe": "N-129547-gf9808ae2ce-20261205",
            "deno": "2.9.8",
        }
        self.engines_missing_list: list[str] = []
        self.probed_files: list[str] = []
        self.probed_tails: list[bool] = []  # probe_file(tail=...), only the Merge page asks for it
        self.file_infos: dict[str, FileInfo] = {}  # file name -> what probe_file returns (merge tests)
        self.thumb_png: bytes | None = None  # what frame_thumbnail returns (None = placeholder icon)
        self.thumb_requests: list[tuple[str, float]] = []
        self._fake_modules = self._build_modules()

    def _build_modules(self) -> dict[str, Any]:
        backend = self

        def probe(url: str, playlist: bool = False, cookies_file: str = "", timeout: float = 60.0) -> MediaInfo:
            if backend.probe_delay:
                threading.Event().wait(backend.probe_delay)
            if backend.probe_error:
                raise DownloadError(backend.probe_error, "ERROR: fake probe failure")
            return backend.media.get(url) or make_media_info(url)

        def probe_file(path: Path, timeout: float = 30.0) -> FileInfo:
            backend.probed_files.append(str(path))
            if Path(path).suffix.lower() == ".txt":
                raise ConvertError("error.probe_failed", "Invalid data", name=Path(path).name)
            return make_file_info(path)

        def crf_for_quality(preset: str, q: int) -> int:
            return round(28 - 10 * q / 100)

        def probe_media(path: Path, timeout: float = 30.0, tail: bool = False) -> FileInfo:
            if backend.probe_delay:
                threading.Event().wait(backend.probe_delay)
            backend.probed_files.append(str(path))
            backend.probed_tails.append(tail)
            known = backend.file_infos.get(Path(path).name)
            if known is not None:
                return known
            if Path(path).suffix.lower() == ".txt":
                raise ConvertError("error.probe_failed", "Invalid data", name=Path(path).name)
            return make_file_info(path)

        downloader = types.SimpleNamespace(DownloadOptions=DownloadOptions, DownloadQueue=FakeDownloadQueue,
                                           probe=probe, DownloadError=DownloadError)
        converter = types.SimpleNamespace(ConvertOptions=ConvertOptions, ConvertQueue=FakeConvertQueue,
                                          probe_file=probe_media, crf_for_quality=crf_for_quality, FileInfo=FileInfo)
        from mat.core import merger as real_merger

        # the real pure part (plan_merge, merged_output_path...) with a queue that runs nothing
        merger = types.SimpleNamespace(**{n: getattr(real_merger, n) for n in dir(real_merger)
                                          if not n.startswith("__")})
        merger.MergeQueue = FakeMergeQueue
        def detect(*_a: Any, **_kw: Any) -> HwCaps:
            backend.hw_detections += 1
            return backend.caps

        hwaccel = types.SimpleNamespace(HwCaps=HwCaps, cached=lambda _s: backend.cached_caps, detect=detect)
        return {"downloader": downloader, "converter": converter, "merger": merger, "hwaccel": hwaccel,
                "updater": self.updater}

    def module(self, name: str) -> Any | None:
        if name in self.missing:
            return None
        return self._fake_modules.get(name)

    def engines_missing(self) -> list[str]:
        return list(self.engines_missing_list)

    def engine_version(self, name: str) -> str | None:
        return self.versions.get(name)

    def invalidate_engines(self) -> None:
        pass

    def frame_thumbnail(self, path: Any, at: float = 0.0, width: int = 160, timeout: float = 15.0) -> bytes | None:
        self.thumb_requests.append((str(path), at))
        return self.thumb_png
