"""Convert video/audio with the external ``ffmpeg.exe`` (spec 4.2, contract 01-architecture §4).

Layers
* **Pure**: :data:`PRESETS`, :func:`build_ffmpeg_args`, :func:`output_path_for`,
  :func:`parse_ffmpeg_progress`, :func:`crf_for_quality`, :func:`parse_file_info`,
  :func:`upsample_warning`, :func:`effective_duration`.
* **Blocking** (worker threads only): :func:`probe_file`.
* **Qt**: :class:`ProbeFileWorker`, :class:`ConvertJob`, :class:`ConvertQueue`.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import threading
import time
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Literal

from PySide6.QtCore import QObject, Signal

from mat.core import engines, errors
from mat.core.downloader import (
    JobBase,
    JobQueueBase,
    _remove_with_retry,
    format_eta,
    run_engine,
)
from mat.core.errors import MatError
from mat.core.hwaccel import HwCaps

log = logging.getLogger("mat.converter")

Kind = Literal["video", "audio"]
VideoPreset = Literal["mp4_h264", "mp4_h265", "mkv", "webm_vp9", "av1", "gif", "audio_only"]
AudioPreset = Literal["mp3_320", "aac_256", "flac", "wav", "alac", "opus_160", "vorbis"]
Resolution = Literal["keep", "2160", "1440", "1080", "720", "480"]
Fps = Literal["keep", "24", "30", "60"]
SampleRate = Literal["keep", "44100", "48000", "96000", "192000"]
BitDepth = Literal["keep", "16", "24", "32"]

LOSSY_AUDIO_CODECS: frozenset[str] = frozenset(
    {"mp3", "mp3float", "aac", "aac_latm", "opus", "vorbis", "wmav1", "wmav2", "ac3", "eac3", "mp2", "amr_nb", "amr_wb"}
)
LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11"
PROBE_TIMEOUT = 30.0
TAIL_TIMEOUT = 10.0
COUNT_TIMEOUT = 120.0  # reads the whole file: one hour of sound takes about a second, a slow network drive longer
_GUESSED = b"Estimating duration from bitrate"  # ffprobe warning


class ConvertError(MatError):
    """``key`` = i18n ``error.*``; ``params`` fill its placeholders."""

    def __init__(self, key: str, raw_log: str = "", **params: Any) -> None:
        super().__init__(key, raw_log, **params)


# =============================================================================
# Presets
# =============================================================================


@dataclass(frozen=True)
class Preset:
    id: str
    kind: Kind
    ext: str
    vcodec: str | None  # ffmpeg encoder; None = no video
    acodec: str | None  # ffmpeg encoder; None = no audio
    default_crf: int | None
    extra_args: tuple[str, ...]
    i18n_key: str
    hw_codec: str | None = None  # "h264" | "hevc" | "av1" -> eligible for HW encoders
    audio_bitrate: str | None = None
    lossless: bool = False


def _p(id: str, kind: Kind, ext: str, vcodec: str | None, acodec: str | None, crf: int | None,
       extra: tuple[str, ...] = (), hw: str | None = None, abr: str | None = None, lossless: bool = False) -> Preset:
    return Preset(id, kind, ext, vcodec, acodec, crf, extra, f"convert.preset.{id}", hw, abr, lossless)


PRESETS: dict[str, Preset] = {
    p.id: p
    for p in (
        # ---- video
        _p("mp4_h264", "video", "mp4", "libx264", "aac", 23, ("-preset", "medium", "-pix_fmt", "yuv420p"), "h264", "192k"),
        _p("mp4_h265", "video", "mp4", "libx265", "aac", 22, ("-preset", "medium", "-pix_fmt", "yuv420p"), "hevc", "192k"),
        _p("mkv", "video", "mkv", "libx264", "aac", 23, ("-preset", "medium", "-pix_fmt", "yuv420p"), "h264", "192k"),
        _p("webm_vp9", "video", "webm", "libvpx-vp9", "libopus", 30,
           ("-b:v", "0", "-row-mt", "1", "-deadline", "good", "-cpu-used", "4", "-pix_fmt", "yuv420p"), None, "128k"),
        _p("av1", "video", "mp4", "libsvtav1", "aac", 30, ("-preset", "8", "-pix_fmt", "yuv420p"), "av1", "192k"),
        _p("gif", "video", "gif", "gif", None, None, ("-loop", "0")),
        _p("audio_only", "video", "m4a", None, "aac", None, (), None, "256k"),
        # ---- audio
        _p("mp3_320", "audio", "mp3", None, "libmp3lame", None, ("-id3v2_version", "3"), None, "320k"),
        _p("aac_256", "audio", "m4a", None, "aac", None, (), None, "256k"),
        _p("flac", "audio", "flac", None, "flac", None, ("-compression_level", "8"), lossless=True),
        _p("wav", "audio", "wav", None, "pcm_s16le", None, (), lossless=True),
        _p("alac", "audio", "m4a", None, "alac", None, (), lossless=True),
        _p("opus_160", "audio", "opus", None, "libopus", None, (), None, "160k"),
        _p("vorbis", "audio", "ogg", None, "libvorbis", None, ("-q:a", "6")),
    )
}
VIDEO_PRESETS: tuple[str, ...] = tuple(k for k, p in PRESETS.items() if p.kind == "video")
AUDIO_PRESETS: tuple[str, ...] = tuple(k for k, p in PRESETS.items() if p.kind == "audio")

# slider quality 0..100 -> CRF range (best, worst) per software encoder.
# Each range is centred on the preset's default CRF, so DEFAULT_QUALITY gives the default.
DEFAULT_QUALITY = 50  # = settings.Settings.convert_quality default
_CRF_RANGES: dict[str, tuple[int, int]] = {
    "libx264": (18, 28),
    "libx265": (18, 26),
    "libvpx-vp9": (24, 36),
    "libsvtav1": (22, 38),
}


def crf_for_quality(preset: str, quality_0_100: int) -> int:
    """Pure. Slider 0..100 (100 = best) -> CRF for the preset's encoder."""
    p = PRESETS.get(preset)
    lo, hi = _CRF_RANGES.get(p.vcodec if p and p.vcodec else "libx264", (18, 28))
    q = max(0, min(100, int(quality_0_100)))
    return round(hi - (hi - lo) * q / 100)


# =============================================================================
# File info
# =============================================================================


@dataclass(frozen=True)
class StreamInfo:
    index: int
    kind: Literal["video", "audio", "subtitle", "data"]
    codec: str
    width: int | None
    height: int | None
    fps: float | None
    sample_rate: int | None
    channels: int | None
    bit_depth: int | None  # bits_per_raw_sample or derived from sample_fmt
    bitrate: int | None
    language: str | None
    attached_pic: bool = False
    profile: str = ""  # ffprobe "profile", e.g. "High", "LC", "HE-AAC"; "" = unknown
    pix_fmt: str = ""  # video only, e.g. "yuv420p10le"
    codec_tag: str = ""  # container tag, e.g. "avc1"
    duration: float | None = None  # seconds; None = the container does not say
    rotation: int = 0  # video only: display rotation 0 / 90 / 180 / 270 (Display Matrix or "rotate" tag)
    sar: str = ""  # video only: sample aspect ratio "1:1" ("0:1" is reported as "1:1"); "" = unknown
    color_transfer: str = ""  # video only, e.g. "bt709", "smpte2084" (PQ), "arib-std-b67" (HLG)
    time_base: str = ""  # unit of the timestamps, e.g. "1/15360"; "" = unknown
    extradata: str = ""  # hash of the codec header (SPS/PPS, AudioSpecificConfig...); "" = the stream has none
    start: float = 0.0  # seconds: when the stream starts (sound may start later than the picture, or the other way round)
    hidden: float = 0.0  # seconds in front of the start that are in the file but not played (MP4 edit list: a clip
    # whose start was cut without re-encoding; about 0.02 s of AAC padding is normal)
    hidden_end: float = 0.0  # MP4 only: seconds behind the end that are in the file but not played (0 = none or unknown)
    overrun: bool = False  # MP4 picture only: a picture starts at or after the end of the file (see probe_tail_args)
    channel_layout: str = ""  # audio only, e.g. "stereo", "5.1"; "" = unknown


@dataclass(frozen=True)
class FileInfo:
    path: Path
    duration: float | None
    size: int
    format_name: str
    bitrate: int | None
    streams: list[StreamInfo]
    start_time: float = 0.0  # seconds; Matroska's duration counts from 0, not from here
    counted: bool = False  # sound file that does not store its length: the duration is that of its packets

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
        return bool(self.audio and self.audio.codec in LOSSY_AUDIO_CODECS)


_SAMPLE_FMT_BITS = {"u8": 8, "u8p": 8, "s16": 16, "s16p": 16, "s32": 32, "s32p": 32, "s64": 64, "s64p": 64}


def _to_int(v: Any) -> int | None:
    try:
        i = int(v)
        return i if i > 0 else None
    except (TypeError, ValueError):
        return None


def _to_float(v: Any) -> float | None:
    try:
        f = float(v)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def _clock(v: Any) -> float | None:
    """``"00:01:02.500000000"`` (Matroska ``DURATION`` tag) -> 62.5."""
    try:
        h, m, s = str(v).split(":")
        return _to_float(int(h) * 3600 + int(m) * 60 + float(s))
    except ValueError:
        return None


def _stream_duration(s: dict) -> float | None:
    """Length of one stream. Matroska's ``DURATION`` tag is where it ends, so a late start is taken off."""
    end = _clock((s.get("tags") or {}).get("DURATION"))
    return _to_float(s.get("duration")) or (_to_float(end - (_to_float(s.get("start_time")) or 0.0)) if end else None)


def _negative(v: Any) -> float:
    """``"-1.200000"`` -> 1.2; anything else -> 0."""
    try:
        return max(0.0, -float(v))
    except (TypeError, ValueError):
        return 0.0


def _hidden_end(s: dict, before: float) -> float:
    """MP4 stream: how much longer the stored frames are than the part an edit list plays.

    ``nb_frames`` and ``avg_frame_rate`` describe the stored frames, ``duration`` the played part. For sound only
    AAC-LC has a known frame length (HE-AAC has a longer one: there the result is too low, never too high)."""
    frames, played = _to_int(s.get("nb_frames")), _to_float(s.get("duration"))
    rate = Fraction(0)
    if s.get("codec_type") == "video":
        with contextlib.suppress(ValueError, ZeroDivisionError):
            rate = Fraction(str(s.get("avg_frame_rate")))
    elif s.get("codec_name") == "aac" and str(s.get("profile")).startswith(("LC", "HE-AAC")):  # LD, ELD: shorter
        rate = Fraction(_to_int(s.get("sample_rate")) or 0, 1024)
    if frames is None or played is None or rate <= 0:
        return 0.0
    return max(0.0, float(frames / rate) - played - before)


def _rate(v: Any) -> float | None:
    if not v or v in ("0/0", "N/A"):
        return None
    try:
        num, _, den = str(v).partition("/")
        f = float(num) / float(den or 1)
        return round(f, 3) if f > 0 else None
    except (ValueError, ZeroDivisionError):
        return None


def _rotation(s: dict) -> int:
    """Display rotation of a video stream, normalised to 0/90/180/270.

    ffprobe reports the Display Matrix as ``side_data_list[].rotation`` (e.g. ``-90``); older muxers
    use a ``rotate`` tag instead. Either way only the multiple of 90 matters for the frame size."""
    raw: Any = None
    for side in s.get("side_data_list") or []:
        if isinstance(side, dict) and side.get("rotation") is not None:
            raw = side.get("rotation")
            break
    if raw is None:
        raw = (s.get("tags") or {}).get("rotate")
    try:
        deg = round(float(raw) / 90) * 90 % 360
    except (TypeError, ValueError):
        return 0
    return int(deg)


def _sar(v: Any) -> str:
    text = str(v or "").strip()
    if not text or text in ("N/A", "0:0"):
        return ""
    return "1:1" if text == "0:1" else text


def parse_file_info(data: dict, path: Path) -> FileInfo:
    """Pure. ``ffprobe -show_format -show_streams -of json`` -> :class:`FileInfo`."""
    fmt = data.get("format") or {}
    streams: list[StreamInfo] = []
    hidden: dict[int, float] = {}
    for p in data.get("packets") or []:
        if "D" in str(p.get("flags", "")):  # "discard": decoded, never shown
            at = int(p.get("stream_index", -1))
            hidden[at] = max(hidden.get(at, 0.0), _negative(p.get("pts_time")))
    for s in data.get("streams") or []:
        ctype = s.get("codec_type")
        kind = ctype if ctype in ("video", "audio", "subtitle") else "data"
        is_video = kind == "video"
        index = int(s.get("index", len(streams)))
        before = hidden.get(index, 0.0)
        bit_depth = _to_int(s.get("bits_per_raw_sample"))
        if kind == "audio" and bit_depth is None:
            bit_depth = _SAMPLE_FMT_BITS.get(str(s.get("sample_fmt", "")))
            if bit_depth is None:
                bit_depth = _to_int(s.get("bits_per_sample"))
        streams.append(
            StreamInfo(
                index=index,
                kind=kind,  # type: ignore[arg-type]
                codec=str(s.get("codec_name") or ""),
                width=_to_int(s.get("width")),
                height=_to_int(s.get("height")),
                fps=_rate(s.get("avg_frame_rate")) or _rate(s.get("r_frame_rate")) if kind == "video" else None,
                sample_rate=_to_int(s.get("sample_rate")),
                channels=_to_int(s.get("channels")),
                bit_depth=bit_depth if kind == "audio" else _to_int(s.get("bits_per_raw_sample")),
                bitrate=_to_int(s.get("bit_rate")),
                language=(s.get("tags") or {}).get("language"),
                attached_pic=bool((s.get("disposition") or {}).get("attached_pic")),
                profile=str(s.get("profile") or ""),
                pix_fmt=str(s.get("pix_fmt") or "") if kind == "video" else "",
                codec_tag=str(s.get("codec_tag_string") or ""),
                duration=_stream_duration(s),
                rotation=_rotation(s) if is_video else 0,
                sar=_sar(s.get("sample_aspect_ratio")) if is_video else "",
                color_transfer=str(s.get("color_transfer") or "") if is_video else "",
                time_base=str(s.get("time_base") or ""),
                extradata=str(s.get("extradata_hash") or ""),
                start=_to_float(s.get("start_time")) or 0.0,
                hidden=before,
                hidden_end=_hidden_end(s, before) if "mov" in str(fmt.get("format_name")) else 0.0,
                channel_layout=str(s.get("channel_layout") or "") if kind == "audio" else "",
            )
        )
    duration = _to_float(fmt.get("duration"))
    if duration is None:
        duration = max((_to_float(s.get("duration")) or 0 for s in data.get("streams") or []), default=0) or None
    return FileInfo(
        path=path,
        duration=duration,
        size=_to_int(fmt.get("size")) or 0,
        format_name=str(fmt.get("format_name") or ""),
        bitrate=_to_int(fmt.get("bit_rate")),
        streams=streams,
        start_time=_to_float(fmt.get("start_time")) or 0.0,
    )


def probe_args(path: Path) -> list[str]:
    """ffprobe command for *path*; raises :class:`ConvertError` if the file or ffprobe is missing."""
    path = Path(path)
    if not path.is_file():
        raise ConvertError(errors.FILE_NOT_FOUND, str(path), path=str(path))
    ffprobe = engines.find("ffprobe")
    if ffprobe is None:
        raise ConvertError(errors.ENGINE_MISSING, "ffprobe not found", name="ffprobe")
    # "warning": ffprobe says so when it only guesses the length (count_length)
    return [str(ffprobe), "-v", "warning", "-show_format", "-show_streams", "-show_data_hash", "sha256",
            # the first packets only: enough to see frames hidden in front of the start (StreamInfo.hidden)
            "-show_packets", "-read_intervals", "%+#32", "-show_entries", "packet=stream_index,pts_time,flags",
            "-of", "json", str(path)]


def probe_file(path: Path, timeout: float = PROBE_TIMEOUT, tail: bool = False) -> FileInfo:
    """Blocking ffprobe; call from a worker thread. Raises :class:`ConvertError`.

    *tail*: for joining, which needs exact lengths. Also look at the end of an MP4 / MOV (:func:`probe_tail_args`),
    and count a length that ffprobe can only guess (:func:`count_length`), which reads the whole file. Converting needs
    the length for the progress bar only: a guess will do."""
    path = Path(path)

    def run(args: list[str], timeout: float) -> bytes:
        return run_engine(args, timeout).stdout

    args = probe_args(path)
    try:
        res = run_engine(args, timeout)
    except subprocess.TimeoutExpired as exc:
        raise ConvertError(errors.TIMEOUT, f"ffprobe timed out after {timeout:.0f}s") from exc
    except OSError as exc:
        raise ConvertError(errors.ENGINE_MISSING, str(exc), name="ffprobe") from exc
    info = parse_probe_output(res.returncode, res.stdout, res.stderr, path)
    if tail and _GUESSED in res.stderr:
        info = count_length(info, run)
    if tail and (args := probe_tail_args(info)):
        try:
            info = parse_probe_tail(info, run(args, min(timeout, TAIL_TIMEOUT)))
        except (subprocess.TimeoutExpired, OSError) as exc:  # only a detail: the file itself is readable
            log.warning("end of %s not checked: %r", path.name, exc)
    return info


def count_length(info: FileInfo, run: Callable[[list[str], float], bytes]) -> FileInfo:
    """*info* with the real length of a sound file that does not store it (bare ``.aac``, ``.ac3``, ``.mp3`` without
    a Xing header). ffprobe takes the size divided by the bit rate of the first frames, which can be off by a
    third in both directions: a join then has silence between the songs, or a song loses its end.

    *run*: ``(args, timeout) -> stdout``. :class:`ConvertError` without a result, after :data:`COUNT_TIMEOUT` at most."""
    ffprobe = engines.find("ffprobe")
    if ffprobe is None or info.audio is None or info.has_video:
        return info
    problem: Exception | None = None
    deadline = time.monotonic() + COUNT_TIMEOUT
    try:
        # only the last packet; ffprobe still reads the whole file to find it. E-AC-3 has no times there: list them all
        for part in (["-read_intervals", "1000000%+#1000000"], []):
            out = run([str(ffprobe), "-v", "error", "-select_streams", str(info.audio.index), *part, "-show_entries",
                       "packet=pts_time,duration_time", "-of", "csv=p=0", str(info.path)], max(0.1, deadline - time.monotonic()))
            end = parse_packet_end(out)
            if end is not None and end > info.start_time:
                length = end - info.start_time
                streams = [replace(s, duration=length) if s is info.audio else s for s in info.streams]
                return replace(info, duration=length, streams=streams, counted=True)
    except (subprocess.TimeoutExpired, OSError) as exc:
        problem = exc
    key = errors.TIMEOUT if isinstance(problem, subprocess.TimeoutExpired) else errors.PROBE_FAILED
    raise ConvertError(key, f"length of {info.path.name} not found: {problem!r}", name=info.path.name) from problem


def parse_packet_end(stdout: bytes) -> float | None:
    """Pure. Where the last packet of ``pts_time,duration_time`` lines ends, in seconds."""
    for line in reversed(stdout.splitlines()):
        with contextlib.suppress(ValueError):  # "N/A,N/A", an empty line
            at, length = line.decode("ascii", "replace").strip().strip(",").split(",")[:2]
            return float(at) + float(length)
    return None


def probe_tail_args(info: FileInfo) -> list[str]:
    """ffprobe command that reads the last pictures of an MP4 / MOV; ``[]`` for other files.

    ``ffmpeg -t 1.33 -c copy`` stops in decoding order. With B-frames the last picture of such a clip belongs
    further back, pictures between are missing, and the length in the file only counts the pictures. Nothing in the
    header tells: only the time of the last pictures does."""
    ffprobe = engines.find("ffprobe")
    if ffprobe is None or info.video is None or "mov" not in info.format_name:
        return []
    # from the last key frame on. Without an end ("1000000%") ffprobe stops at random, one time in ten at once
    return [str(ffprobe), "-v", "error", "-select_streams", str(info.video.index),
            "-read_intervals", "1000000%+#1000000",
            "-show_entries", "packet=pts_time", "-of", "json", str(info.path)]


def parse_probe_tail(info: FileInfo, stdout: bytes) -> FileInfo:
    """Pure. *info* with :attr:`StreamInfo.overrun` of the picture; unchanged if ffprobe gave nothing useful.

    The end is that of the whole file, because that is where the next file starts in a join."""
    video = info.video
    try:
        packets = json.loads(stdout.decode("utf-8", "replace"))["packets"]
        last = max(float(p["pts_time"]) for p in packets if "pts_time" in p)
    except (ValueError, KeyError, TypeError):
        return info
    if video is None or info.duration is None or last < info.start_time + info.duration - 0.1 / (video.fps or 30.0):
        return info
    return replace(info, streams=[replace(s, overrun=True) if s is video else s for s in info.streams])


def parse_probe_output(returncode: int, stdout: bytes, stderr: bytes, path: Path) -> FileInfo:
    """ffprobe result -> :class:`FileInfo` or :class:`ConvertError` ``error.probe_failed``."""
    out = stdout.decode("utf-8", "replace")
    err = stderr.decode("utf-8", "replace")
    if returncode != 0:
        raise ConvertError(errors.PROBE_FAILED, err or out, name=path.name)
    try:
        data = json.loads(out)
    except ValueError as exc:
        raise ConvertError(errors.PROBE_FAILED, out + err, name=path.name) from exc
    info = parse_file_info(data, path)
    if not info.streams:
        raise ConvertError(errors.PROBE_FAILED, out + err, name=path.name)
    return info


class ProbeFileWorker(QObject):
    finished = Signal(object)  # FileInfo
    failed = Signal(str, str)

    def __init__(self, path: Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.path = Path(path)
        self.error_params: dict[str, Any] = {}

    def run(self) -> None:
        try:
            info = probe_file(self.path)
        except MatError as exc:
            self.error_params = exc.params
            self.failed.emit(exc.key, exc.raw_log)
        except Exception as exc:  # noqa: BLE001
            log.exception("probe_file crashed")
            self.failed.emit(errors.GENERIC, repr(exc))
        else:
            self.finished.emit(info)


# =============================================================================
# Options + pure command builder
# =============================================================================


@dataclass(frozen=True)
class ConvertOptions:
    input_path: Path
    output_dir: Path | None = None  # None -> same folder as source
    kind: Kind = "video"
    preset: str = "mp4_h264"  # VideoPreset / AudioPreset id (== i18n convert.preset.<id>)
    resolution: Resolution = "keep"
    fps: Fps = "keep"
    crf: int | None = None  # None -> preset default; UI slider -> crf_for_quality()
    hw_accel: bool = True
    trim_start: float | None = None  # seconds
    trim_end: float | None = None
    sample_rate: SampleRate = "keep"
    bit_depth: BitDepth = "keep"  # wav / flac / alac only
    loudnorm: bool = False  # -af loudnorm=I=-16:TP=-1.5:LRA=11
    audio_bitrate: str | None = None  # override, e.g. "192k"


def _fmt_time(seconds: float) -> str:
    return f"{seconds:.3f}".rstrip("0").rstrip(".") if seconds % 1 else str(int(seconds))


def effective_duration(opts: ConvertOptions, info: FileInfo | None) -> float | None:
    """Pure. Output duration in seconds taking trim into account (``None`` if unknown)."""
    total = info.duration if info else None
    start = opts.trim_start or 0.0
    end = opts.trim_end if opts.trim_end is not None else total
    if end is None:
        return None
    if total is not None:
        end = min(end, total)
    d = end - start
    return d if d > 0 else None


def _target_bits(opts: ConvertOptions, info: FileInfo | None) -> int | None:
    if opts.bit_depth != "keep":
        return int(opts.bit_depth)
    return None


def hw_quality_value(encoder: str, crf: int) -> int:
    """Pure. Convert a CRF (x264/x265 0..51 scale, AV1 presets 0..63 scale) to *encoder*'s knob.

    * ``*_nvenc -cq``: 0..51 (h264/hevc) / 0..63 (av1) - same scales as CRF, used as-is.
    * ``h264/hevc_qsv -global_quality`` (ICQ): 1..51 - as-is.
    * ``av1_qsv -global_quality`` (ICQ): 1..51 while AV1 CRF is 0..63 -> ``round(crf*51/63)``.
    * ``h264/hevc_amf -qp_*``: -1..51 - as-is.  ``av1_amf -qp_*``: -1..255 -> ``round(crf*255/63)``.
    """
    if encoder == "av1_amf":
        return max(0, min(255, round(crf * 255 / 63)))
    if encoder == "av1_qsv":
        return max(1, min(51, round(crf * 51 / 63)))
    if encoder.endswith("_qsv"):
        return max(1, min(51, crf))
    if encoder == "av1_nvenc":
        return max(0, min(63, crf))
    return max(0, min(51, crf))


def _hw_quality_args(encoder: str, crf: int) -> list[str]:
    """Map CRF to each vendor's constant-quality knob."""
    q = str(hw_quality_value(encoder, crf))
    if encoder.endswith("_nvenc"):
        return ["-preset", "p5", "-rc", "vbr", "-cq", q, "-b:v", "0"]
    if encoder.endswith("_qsv"):
        # ":v": -global_quality is a generic AVCodecContext option - unscoped, the native aac encoder
        # takes it too and switches to quality-VBR (~80 kbit/s instead of -b:a 192k).
        return ["-preset", "medium", "-global_quality:v", q]
    if encoder.endswith("_amf"):
        args = ["-quality", "balanced", "-rc", "cqp", "-qp_i", q, "-qp_p", q]
        if not encoder.startswith("av1"):
            args += ["-qp_b", q]
        return args
    return []


def scale_filter(target: int, flags: str = "") -> str:
    """Pure. Scale so the **short side** equals *target* (landscape: height, portrait: width),
    keeping aspect ratio with an even long side. Quotes protect the commas inside the filtergraph."""
    f = f":flags={flags}" if flags else ""
    return f"scale='if(gt(iw,ih),-2,{target})':'if(gt(iw,ih),{target},-2)'{f}"


def select_encoder(opts: ConvertOptions, caps: HwCaps | None) -> tuple[str | None, bool]:
    """Pure. (video encoder, is_hw) for *opts*."""
    preset = PRESETS[opts.preset]
    if preset.vcodec is None:
        return None, False
    if opts.hw_accel and caps is not None and preset.hw_codec:
        hw = caps.encoder_for(preset.hw_codec)  # type: ignore[arg-type]
        if hw:
            return hw, True
    return preset.vcodec, False


def build_ffmpeg_args(opts: ConvertOptions, info: FileInfo | None, caps: HwCaps | None, *, ffmpeg: Path,
                      output_path: Path) -> list[str]:
    """Pure. Full ffmpeg command (``args[0]`` = ffmpeg). See contract 01-architecture §4."""
    preset = PRESETS.get(opts.preset)
    if preset is None:
        raise ValueError(f"unknown preset {opts.preset!r}")
    args: list[str] = [str(ffmpeg), "-hide_banner", "-nostdin", "-nostats", "-progress", "pipe:1", "-y"]

    # ---- input (+ input seeking)
    if opts.trim_start:
        args += ["-ss", _fmt_time(opts.trim_start)]
    if opts.trim_end is not None:
        args += ["-to", _fmt_time(opts.trim_end)]
    args += ["-i", str(opts.input_path)]

    has_audio = info is None or info.audio is not None
    has_video = info is None or info.has_video
    vencoder, is_hw = select_encoder(opts, None if not has_video else caps)
    make_video = preset.vcodec is not None and has_video

    # ---- stream mapping
    if preset.id == "gif":
        args += ["-an", "-sn", "-dn"]  # the -filter_complex output is the only (auto-mapped) stream
    elif make_video:
        args += ["-map", "0:V:0"]  # capital V: real video, never an attached cover picture
        if preset.acodec:
            args += ["-map", "0:a?"]
        args += ["-sn", "-dn"]
    else:
        args += ["-map", "0:a:0" if info is not None and has_audio else "0:a:0?", "-vn", "-sn", "-dn"]

    # ---- video
    if preset.id == "gif":
        fps = min(int(opts.fps), 15) if opts.fps != "keep" else 12
        short_side = min(info.width or 0, info.height or 0) if info is not None and info.has_video else 0
        if opts.resolution != "keep":
            h = int(opts.resolution)
        elif short_side > 480:
            h = 480
        else:
            h = None
        chain = f"fps={fps}" + ("," + scale_filter(h, "lanczos") if h else "")
        args += [
            "-filter_complex",
            f"[0:V:0]{chain},split[s0][s1];[s0]palettegen=stats_mode=diff[p];[s1][p]paletteuse=dither=bayer:bayer_scale=5",
        ]
        args += list(preset.extra_args)
    elif make_video:
        vf: list[str] = []
        if opts.resolution != "keep":
            vf.append(scale_filter(int(opts.resolution)))
        if opts.fps != "keep":
            vf.append(f"fps={int(opts.fps)}")
        if vf:
            args += ["-vf", ",".join(vf)]
        crf = opts.crf if opts.crf is not None else preset.default_crf
        assert vencoder is not None
        args += ["-c:v", vencoder]
        if is_hw:
            args += _hw_quality_args(vencoder, int(crf or 23))
            args += ["-pix_fmt", "nv12" if vencoder.endswith("_qsv") else "yuv420p"]
        else:
            if vencoder == "libvpx-vp9":
                args += ["-crf", str(crf)]
            elif crf is not None:
                args += ["-crf", str(crf)]
            args += list(preset.extra_args)
        if preset.hw_codec == "hevc" and preset.ext == "mp4":
            args += ["-tag:v", "hvc1"]

    # ---- audio
    if preset.acodec and has_audio and preset.id != "gif":
        args += _audio_args(opts, info, preset)

    # ---- container
    args += ["-map_metadata", "0"]
    if preset.ext in ("mp4", "m4a", "mov"):
        args += ["-movflags", "+faststart"]
    args.append(str(output_path))
    return args


def _audio_args(opts: ConvertOptions, info: FileInfo | None, preset: Preset) -> list[str]:
    args: list[str] = []
    acodec = preset.acodec or "aac"
    bits = _target_bits(opts, info)
    src_bits = info.bit_depth if info else None
    sample_fmt: list[str] = []

    if preset.id == "wav":
        b = bits or (src_bits if src_bits in (16, 24, 32) and not (info and info.is_lossy_audio) else 16)
        acodec = {16: "pcm_s16le", 24: "pcm_s24le", 32: "pcm_s32le"}.get(b, "pcm_s16le")
    elif preset.id in ("flac", "alac") and bits is None and info is not None and info.is_lossy_audio:
        # "keep" on a lossy source: 16-bit is already more than the source carries
        sample_fmt = ["-sample_fmt", "s16" if preset.id == "flac" else "s16p"]
    elif preset.id == "flac" and bits:
        if bits == 16:
            sample_fmt = ["-sample_fmt", "s16"]
        elif bits == 24:
            sample_fmt = ["-sample_fmt", "s32", "-bits_per_raw_sample", "24"]
        else:
            sample_fmt = ["-sample_fmt", "s32", "-strict", "experimental"]
    elif preset.id == "alac" and bits:
        if bits == 16:
            sample_fmt = ["-sample_fmt", "s16p"]
        else:
            sample_fmt = ["-sample_fmt", "s32p", "-bits_per_raw_sample", "24"]  # ALAC max is 24-bit

    args += ["-c:a", acodec]
    args += sample_fmt
    abr = opts.audio_bitrate or preset.audio_bitrate
    if abr and not preset.lossless and acodec not in ("libvorbis",):
        args += ["-b:a", abr]
    elif abr and acodec == "libvorbis" and opts.audio_bitrate:
        args += ["-b:a", abr]
    if preset.kind == "audio" or preset.id == "audio_only":
        args += list(preset.extra_args)

    # sample rate: loudnorm resamples to 192 kHz unless -ar is given, and lossy encoders have limits
    src_sr = info.sample_rate if info and info.sample_rate else None
    sr: int | None = int(opts.sample_rate) if opts.sample_rate != "keep" else None
    if sr is None:
        limit = _MAX_RATE.get(acodec)
        if opts.loudnorm or acodec == "libopus" or (src_sr and limit and src_sr > limit):
            sr = src_sr or 48000
    if sr:
        args += ["-ar", str(fit_sample_rate(acodec, sr))]
    if opts.loudnorm:
        args += ["-af", LOUDNORM]
    return args


_MAX_RATE: dict[str, int] = {"aac": 96000, "libmp3lame": 48000, "libopus": 48000}
_OPUS_RATES = (8000, 12000, 16000, 24000, 48000)


def fit_sample_rate(acodec: str, rate: int) -> int:
    """Pure. Highest legal rate for *acodec* not above *rate*, staying in the same family
    (88.2/176.4 kHz -> 44.1 kHz, 96/192 kHz -> 48 kHz). Opus -> 48 kHz family only."""
    if acodec == "libopus":
        return rate if rate in _OPUS_RATES else 48000
    limit = _MAX_RATE.get(acodec)
    if limit is None or rate <= limit:
        return rate
    return 44100 if rate % 11025 == 0 else 48000


def upsample_warning(opts: ConvertOptions, info: FileInfo | None) -> tuple[str, dict[str, str]] | None:
    """Pure. ``("convert.warn_upsample", {"codec": ...})`` when a lossy source is upsampled
    (higher sample rate or > 16-bit) - informational only, never blocks."""
    if info is None or not info.is_lossy_audio or info.audio is None:
        return None
    raises_rate = (
        opts.sample_rate != "keep" and info.sample_rate is not None and int(opts.sample_rate) > info.sample_rate
    )
    raises_bits = opts.bit_depth != "keep" and int(opts.bit_depth) > 16
    if raises_rate or raises_bits:
        return "convert.warn_upsample", {"codec": info.audio.codec}
    return None


def output_path_for(input_path: Path, output_dir: Path | None, ext: str,
                    exists: Callable[[Path], bool] = Path.exists) -> Path:
    """Pure (``exists`` injectable). ``<stem>.<ext>``; if taken -> ``<stem> (1).<ext>``, ``(2)``..."""
    input_path = Path(input_path)
    folder = Path(output_dir) if output_dir else input_path.parent
    ext = ext.lstrip(".")
    candidate = folder / f"{input_path.stem}.{ext}"
    n = 1
    while exists(candidate) or candidate == input_path:
        candidate = folder / f"{input_path.stem} ({n}).{ext}"
        n += 1
    return candidate


# =============================================================================
# Progress
# =============================================================================


def _out_time_seconds(block: dict[str, str]) -> float | None:
    for key in ("out_time_us", "out_time_ms"):  # out_time_ms is microseconds too (ffmpeg quirk)
        v = block.get(key, "").strip()
        if v and v != "N/A":
            try:
                us = int(v)
                return us / 1_000_000 if us >= 0 else None
            except ValueError:
                pass
    t = block.get("out_time", "").strip()
    if t and t != "N/A":
        try:
            h, m, s = t.split(":")
            return int(h) * 3600 + int(m) * 60 + float(s)
        except ValueError:
            return None
    return None


def parse_ffmpeg_progress(block: dict[str, str], duration: float | None) -> tuple[float, str, str]:
    """Pure. One ``-progress`` block -> (pct 0..100, speed "1.8x", eta "00:12")."""
    t = _out_time_seconds(block)
    speed_raw = block.get("speed", "").strip()
    speed_val: float | None = None
    if speed_raw and speed_raw != "N/A":
        try:
            speed_val = float(speed_raw.rstrip("x"))
        except ValueError:
            speed_val = None
    speed = f"{speed_val:.2f}x".replace(".00x", "x") if speed_val else ""
    if block.get("progress") == "end":
        return 100.0, speed, format_eta(0)
    if t is None or not duration:
        return 0.0, speed, ""
    pct = max(0.0, min(100.0, t * 100.0 / duration))
    eta = format_eta((duration - t) / speed_val) if speed_val and speed_val > 0 else ""
    return pct, speed, eta


# =============================================================================
# Job + queue
# =============================================================================

_reserved_lock = threading.Lock()
_reserved: set[str] = set()


def _reserve_output(opts: ConvertOptions, ext: str) -> Path:
    """Pick a free output path and reserve it so parallel jobs never collide."""
    with _reserved_lock:
        path = output_path_for(
            opts.input_path, opts.output_dir, ext,
            exists=lambda p: p.exists() or str(p).lower() in _reserved,
        )
        _reserved.add(str(path).lower())
        return path


PARTIAL_MARK = ".mat-part"


def partial_path_for(final: Path) -> Path:
    """Pure. ``<stem>.mat-part.<ext>`` next to *final* (keeps the extension so ffmpeg picks the muxer)."""
    final = Path(final)
    return final.with_name(f"{final.stem}{PARTIAL_MARK}{final.suffix}")


def _release_output(path: Path | None) -> None:
    if path is not None:
        with _reserved_lock:
            _reserved.discard(str(path).lower())


def probe_in_job(job: JobBase, path: Path, tail: bool = False, count: bool = False) -> FileInfo | None:
    """ffprobe as *job*'s child process, so ``job.cancel()`` kills it. ``None`` = cancelled.

    *tail*: as for :func:`probe_file`; *count*: only its second part, the length."""
    def run(args: list[str], timeout: float) -> tuple[int, bytes, bytes]:
        proc = job._start_process(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            out, err = proc.communicate(timeout)
        finally:
            job._end_process()
        return proc.proc.returncode, out, err

    try:
        result = run(probe_args(path), PROBE_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise ConvertError(errors.TIMEOUT, f"ffprobe timed out after {PROBE_TIMEOUT:.0f}s") from exc
    if job.is_cancelled:
        return None
    info = parse_probe_output(*result, path)
    if (tail or count) and _GUESSED in result[2]:
        try:
            info = count_length(info, lambda args, timeout: run(args, timeout)[1])
        except ConvertError:
            if job.is_cancelled:  # no result because ffprobe was stopped
                return None
            raise
    if tail and (args := probe_tail_args(info)):
        try:
            info = parse_probe_tail(info, run(args, TAIL_TIMEOUT)[1])
        except (subprocess.TimeoutExpired, OSError) as exc:
            job._emit_log(f"end of {path.name} not checked: {exc!r}")
    return None if job.is_cancelled else info


def run_ffmpeg_in_job(job: JobBase, args: list[str], duration: float | None,
                      on_progress: Callable[[float, str, str], None], interval: float = 0.2) -> int:
    """Run ffmpeg (``-progress pipe:1``) as *job*'s child process and return its exit code.

    stderr goes to the job log; *on_progress* gets ``(pct, speed, eta)``, pct never going backwards.
    """
    proc = job._start_process(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.proc.stderr is not None and proc.proc.stdout is not None

    def pump_stderr(stream: Any) -> None:
        for raw in iter(stream.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line:
                job._emit_log(line)

    t = threading.Thread(target=pump_stderr, args=(proc.proc.stderr,), daemon=True, name="ffmpeg-stderr")
    t.start()
    block: dict[str, str] = {}
    last = 0.0
    best_pct = 0.0
    try:
        for raw in iter(proc.proc.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            key, sep, value = line.partition("=")
            if not sep:
                continue
            block[key] = value
            if key == "progress":
                now = time.monotonic()
                if value == "end" or now - last >= interval:
                    last = now
                    pct, speed, eta = parse_ffmpeg_progress(block, duration)
                    best_pct = max(best_pct, pct)  # out_time can step back between streams
                    on_progress(best_pct, speed, eta)
                block = {}
        rc = proc.wait()
        t.join(timeout=5)
    finally:
        job._end_process()
    return rc


class ConvertJob(JobBase):
    """One ffmpeg run. ``status_changed``: convert.status.probing | converting | done."""

    PROGRESS_INTERVAL = 0.2

    def __init__(self, job_id: str, options: ConvertOptions, info: FileInfo | None = None,
                 caps: HwCaps | None = None, caps_provider: Callable[[], HwCaps | None] | None = None,
                 parent: QObject | None = None) -> None:
        super().__init__(job_id, options, parent)
        self.options: ConvertOptions = options
        self.info: FileInfo | None = info
        self.output_path: Path | None = None  # final name (reserved); exists only once the job is done
        self.partial_path: Path | None = None  # what ffmpeg writes: <stem>.mat-part.<ext>
        self.title: str = Path(options.input_path).name
        self.used_encoder: str | None = None
        self._caps = caps
        self._caps_provider = caps_provider

    def _execute(self) -> None:
        opts = self.options
        if opts.preset not in PRESETS:
            raise ConvertError(errors.GENERIC, f"unknown preset {opts.preset}")
        ffmpeg = engines.find("ffmpeg")
        if ffmpeg is None:
            raise ConvertError(errors.ENGINE_MISSING, "ffmpeg not found", name="ffmpeg")
        if self.info is None:
            self._set_status("convert.status.probing")
            self.info = self._probe(Path(opts.input_path))
            if self.info is None:  # cancelled while probing
                self._finish_cancelled()
                return
        if self._cancel.is_set():
            self._finish_cancelled()
            return
        preset = PRESETS[opts.preset]
        out_dir = Path(opts.output_dir) if opts.output_dir else Path(opts.input_path).parent
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ConvertError(errors.OUTPUT_DIR, str(exc), path=str(out_dir)) from exc

        warn = upsample_warning(opts, self.info)
        if warn:
            self._emit_log(warn[0])

        # Never detect hardware inside a job: no caps (UI has not set ConvertQueue.caps) -> CPU.
        caps = None
        if opts.hw_accel and preset.hw_codec and self.info.has_video:
            caps = self._caps if self._caps is not None else (self._caps_provider() if self._caps_provider else None)

        self.output_path = _reserve_output(opts, preset.ext)
        self.partial_path = partial_path_for(self.output_path)
        try:
            rc, is_hw = self._run_ffmpeg(ffmpeg, opts, caps)
            if rc != 0 and is_hw and not self._cancel.is_set():
                err_key = errors.classify_ffmpeg_error(self.tail_text())
                if err_key not in (errors.DISK_FULL, errors.FILE_NOT_FOUND, errors.OUTPUT_DIR):
                    # HW encoder failed -> retry once on the CPU encoder
                    self._emit_log(errors.HW_ENCODER_FAILED)
                    self._delete_partial()
                    rc, _ = self._run_ffmpeg(ffmpeg, replace(opts, hw_accel=False), None)
            if self._cancel.is_set():
                self._finish_cancelled()
                return
            if rc == 0 and self.partial_path.exists():
                final = self._commit_output(opts, preset.ext)
                self.progress.emit(100.0, "", "")
                self._set_status("convert.status.done")
                self._finish_done(str(final))
                return
            raw = self.tail_text()
            self._delete_partial()
            key = errors.classify_ffmpeg_error(raw)
            params: dict[str, Any] = {}
            if key == errors.OUTPUT_DIR:
                params["path"] = str(out_dir)
            elif key == errors.FILE_NOT_FOUND:
                params["path"] = str(opts.input_path)
            elif key == errors.PROBE_FAILED:
                params["name"] = Path(opts.input_path).name
            self._finish_failed(key, raw, **params)
        finally:
            _release_output(self.output_path)

    def _commit_output(self, opts: ConvertOptions, ext: str) -> Path:
        """Rename the finished partial file to its final name (a free one if that got taken meanwhile)."""
        assert self.partial_path is not None and self.output_path is not None
        for _ in range(3):
            try:
                os.rename(self.partial_path, self.output_path)  # Windows: fails if the target exists
                return self.output_path
            except FileExistsError:
                old = self.output_path
                self.output_path = _reserve_output(opts, ext)
                _release_output(old)
            except PermissionError:  # antivirus / indexer briefly holding the new file
                time.sleep(0.2)
        try:
            os.rename(self.partial_path, self.output_path)
        except OSError as exc:
            self._delete_partial()
            raise ConvertError(errors.OUTPUT_DIR, str(exc), path=str(self.output_path.parent)) from exc
        return self.output_path

    def _probe(self, path: Path) -> FileInfo | None:
        return probe_in_job(self, path)

    def _run_ffmpeg(self, ffmpeg: Path, opts: ConvertOptions, caps: HwCaps | None) -> tuple[int, bool]:
        assert self.partial_path is not None
        encoder, is_hw = select_encoder(opts, caps if self.info and self.info.has_video else None)
        self.used_encoder = encoder
        args = build_ffmpeg_args(opts, self.info, caps, ffmpeg=ffmpeg, output_path=self.partial_path)
        duration = effective_duration(opts, self.info)
        self._set_status("convert.status.converting")
        return run_ffmpeg_in_job(self, args, duration, self.progress.emit, self.PROGRESS_INTERVAL), is_hw

    def _delete_partial(self) -> None:
        """Remove ffmpeg's partial file. The final name is never touched (it is only created on success)."""
        if self.partial_path is not None and self.partial_path.exists():
            if _remove_with_retry(self.partial_path):
                self._emit_log(f"cleanup: removed {self.partial_path.name}")

    def _cleanup_after_cancel(self) -> None:
        self._delete_partial()


class ConvertQueue(JobQueueBase):
    """Convert queue (``max_parallel`` from ``settings.max_parallel_converts``).

    ``caps``: HW capabilities to use (set by the UI after :class:`hwaccel.HwDetectWorker`);
    ``None`` -> settings cache, else one detection per process.
    """

    def __init__(self, max_parallel: int = 1, parent: QObject | None = None, caps: HwCaps | None = None) -> None:
        super().__init__(max_parallel, parent)
        self.caps: HwCaps | None = caps

    def _create_job(self, job_id: str, options: ConvertOptions, **kw: Any) -> ConvertJob:
        return ConvertJob(job_id, options, info=kw.get("info"), caps=self.caps)

    def add(self, options: ConvertOptions, info: FileInfo | None = None) -> str:  # type: ignore[override]
        return super().add(options, info=info)

    def retry(self, job_id: str) -> str:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return self.add(job.options, info=getattr(job, "info", None))

    def job(self, job_id: str) -> ConvertJob | None:  # type: ignore[override]
        return self._jobs.get(job_id)  # type: ignore[return-value]


__all__ = [
    "AUDIO_PRESETS",
    "LOSSY_AUDIO_CODECS",
    "PRESETS",
    "VIDEO_PRESETS",
    "ConvertError",
    "ConvertJob",
    "ConvertOptions",
    "ConvertQueue",
    "FileInfo",
    "Preset",
    "ProbeFileWorker",
    "StreamInfo",
    "build_ffmpeg_args",
    "crf_for_quality",
    "effective_duration",
    "output_path_for",
    "partial_path_for",
    "parse_ffmpeg_progress",
    "parse_file_info",
    "fit_sample_rate",
    "hw_quality_value",
    "parse_probe_output",
    "parse_probe_tail",
    "probe_args",
    "probe_file",
    "probe_in_job",
    "probe_tail_args",
    "run_ffmpeg_in_job",
    "scale_filter",
    "select_encoder",
    "upsample_warning",
]
