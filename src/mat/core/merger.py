"""Merge video/audio with the external ``ffmpeg.exe`` (spec v1.1.0, contract 08-merge).

Four modes on one page:

* ``music``      - add music to a video (video copied unless it has to be extended)
* ``join_video`` - join 2..50 clips (concat demuxer copy, or a filter graph re-encode; with
  transitions in two passes: sound first, then picture)
* ``join_audio`` - join 2..100 tracks (concat demuxer copy, or one filter graph re-encode)
* ``mux``        - picture of one file + sound of another, stream copy

Layers (same split as :mod:`mat.core.converter`)
* **Pure**: :class:`MergeInput`, :class:`MergeOptions`, :func:`plan_merge` -> :class:`MergePlan`,
  :func:`build_merge_args` -> :class:`MergeCommand`, :func:`merged_output_path`,
  :func:`sanitize_stem`, :func:`concat_list_text`, :func:`estimate_memory_mb`.
* **Qt**: :class:`MergeJob` (one or two ffmpeg passes), :class:`MergeQueue`.

Probing reuses :func:`mat.core.converter.probe_file` / :func:`mat.core.converter.probe_in_job`.
Filter graphs never contain a path (inputs go through ``-i``), and are always loaded from a file
with ``-/filter_complex`` so the command line stays far below the 32 767 character limit.
"""

from __future__ import annotations

import logging
import math
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from PySide6.QtCore import QObject

from mat.core import converter as cv
from mat.core import engines, errors, paths
from mat.core.converter import ConvertError, FileInfo, StreamInfo
from mat.core.downloader import JobBase, JobQueueBase, _remove_private_tmp, _remove_with_retry
from mat.core.hwaccel import HwCaps

if TYPE_CHECKING:  # pragma: no cover
    from mat.core.settings import Settings

log = logging.getLogger("mat.merger")

MergeMode = Literal["music", "join_video", "join_audio", "mux"]
MusicLength = Literal["video", "music", "shorter"]
Transition = Literal["none", "fade", "fadeblack", "slideleft"]
FrameChoice = Literal["first", "largest", "2160", "1080", "720"]
FpsChoice = Literal["first", "24", "30", "60"]
MuxLength = Literal["video", "shorter"]

MODES: tuple[str, ...] = ("music", "join_video", "join_audio", "mux")
MUSIC_LENGTHS: tuple[str, ...] = ("video", "music", "shorter")
TRANSITIONS: tuple[str, ...] = ("none", "fade", "fadeblack", "slideleft")
FRAMES: tuple[str, ...] = ("first", "largest", "2160", "1080", "720")
FPS_CHOICES: tuple[str, ...] = ("first", "24", "30", "60")
MUX_LENGTHS: tuple[str, ...] = ("video", "shorter")
VIDEO_FORMATS: tuple[str, ...] = ("mp4_h264", "mp4_h265", "mkv", "keep")  # "keep" = stream copy, fast path only
AUDIO_FORMATS: tuple[str, ...] = ("auto", "keep", "mp3_320", "aac_256", "flac", "wav", "alac", "opus_160", "vorbis")

INPUT_LIMITS: dict[str, tuple[int, int]] = {"music": (2, 2), "join_video": (2, 50), "join_audio": (2, 100), "mux": (2, 2)}
MIN_SEGMENT_S = 0.5  # every clip/track keeps at least this much after trimming
TRANSITION_RANGE_S = (0.5, 2.0)
CROSSFADE_RANGE_S = (1, 10)
GAP_RANGE_S = (0, 10)
FADE_RANGE_S = (0, 10)  # 0 = off
OFFSET_RANGE_S = (-10.0, 10.0)
VOLUME_RANGE = (0, 200)  # percent
MIX_SAMPLE_RATE = 48000  # music / join_video audio is resampled to 48 kHz stereo
# Music-mode limiter (no auto level). Lossy encoders (AAC / Opus / MP3) overshoot a limited signal, most of all
# when heavy limiting adds energy above ~18 kHz that the encoder then drops: band-limit first and keep a -2.5 dBFS
# ceiling -> decoded sample peak <= -0.86 dBFS and true peak <= 0 dBTP even for white noise / square waves at 200 %
# (measured). Lossless FLAC is exact, so it keeps the -1 dBFS ceiling and the full band.
LIMITER = "lowpass=f=18000:p=2,lowpass=f=18000:p=2,alimiter=limit=0.75:level=0:latency=1"
LIMITER_LOSSLESS = "alimiter=limit=0.891:level=0:latency=1"
MUSIC_AAC_BITRATE = "256k"
MEM_BUDGET_MB = 4096  # join_video re-encode is refused above this estimate (08-merge §6.4)
SOURCE_DECODE_FACTOR = 6.5  # MB per MB of source frame above the target frame (decoder buffers, measured)
MERGED_SUFFIX = " - merged"
WORK_DIR_PREFIX = "proc-merge-"  # under paths.temp_dir(); downloader.cleanup_stale_tmp removes stale proc-*

CMDLINE_LIMIT = 32000  # Windows CreateProcess limit is 32 767 characters
MUSIC_ALOOP_MAX_S = 20 * 60  # longer music that must loop is cut to a work file + -stream_loop (aloop: RAM)
TRIM_TOLERANCE_S = 0.05  # a trim end this close to the file's end counts as "to the end"
JOIN_AUDIO_BITRATE = "192k"  # join_video sound (same as the Convert video presets)
MUX_AAC_BITRATE = "256k"
OPUS_MUSIC_BITRATE = "192k"
TWO_PASS_WEIGHTS = (0.1, 0.9)  # audio pass / video pass share of the progress bar (measured 2.7 s / 25 s)
MUSIC_PREPASS_WEIGHTS = (0.2, 0.8)  # long looped music: cut the usable part / mix

_STEREO48 = f"aresample={MIX_SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo"
# silence where the sound starts late or has a hole; async=1 never stretches
_STEREO48_FROM_0 = _STEREO48.replace("aresample=", "aresample=async=1:first_pts=0:osr=")
_MP4_EXTS = ("mp4", "m4v", "mov")
_KEEP_EXTS = ("mp4", "mov", "m4v", "mkv", "webm")
_LOSSLESS_MUSIC = ("flac", "alac", "wavpack", "tta")
_MP4_VIDEO = frozenset({"h264", "hevc", "av1"})
_MP4_AUDIO = frozenset({"aac", "mp3", "opus", "alac", "flac"})
_WEBM_VIDEO = frozenset({"vp8", "vp9", "av1"})
_WEBM_AUDIO = frozenset({"opus", "vorbis"})
_SHARE_MP4_VIDEO = frozenset({"h264", "hevc", "av1", "vp9"})
_SHARE_MP4_AUDIO_COPY = frozenset({"aac", "mp3"})
# Sound that MOV takes as it is. Not FLAC and Opus, and not Vorbis: it can be written, but hardly any player reads it there.
_MOV_AUDIO = frozenset({"aac", "mp3", "alac", "ac3", "eac3", "pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_f32le"})
_HDR_TRANSFERS = frozenset({"smpte2084", "arib-std-b67"})
# Stream copy keeps only the first file's codec header. Vorbis is never copied: its setup header (codebooks)
# depends on the encoder settings, so later files would decode with the wrong codebooks. FLAC is not in this table:
# a .flac file keeps the STREAMINFO of the first song, that is only its length (encoding it again loses nothing).
_COPY_AUDIO_EXT: dict[str, str] = {
    "mp3": "mp3", "aac": "m4a", "alac": "m4a", "opus": "opus",
    "pcm_s16le": "wav", "pcm_s24le": "wav", "pcm_s32le": "wav",
}
_NEVER_COPY_AUDIO = frozenset({"vorbis"})
# The header of FLAC (STREAMINFO) holds the length and the MD5 of its own file, so it differs between any two files.
_PER_FILE_HEADER = frozenset({"flac"})
# Containers that store timestamps: the length of their streams is exact. That of an .mp3 is what its header says.
_TIMED_FORMATS = frozenset({"mov", "matroska", "ogg", "wav"})
START_TOLERANCE_S = 0.1  # a Matroska file starting late; sound other than AAC hidden before the start
AAC_PADDING_FRAMES = 3  # padding of the encoder is normal: 1 frame (ffmpeg) to 2112 samples (Apple), 0.26 s at 8 kHz
END_TOLERANCE_FRAMES = 1.5  # picture hidden behind the end: one frame may only be rounding
COPY_TOLERANCE_S = (0.5, 0.1)  # length of a copied stream: fixed part, plus this much per joint (codec padding)
_FRAME_16_9: dict[str, tuple[int, int]] = {"2160": (3840, 2160), "1080": (1920, 1080), "720": (1280, 720)}
_NTSC_RATES: tuple[tuple[float, str], ...] = (
    (24000 / 1001, "24000/1001"), (30000 / 1001, "30000/1001"), (60000 / 1001, "60000/1001"),
    (120000 / 1001, "120000/1001"),
)

# i18n keys returned in MergePlan (UI writes the text, 08-merge §13)
REASON_CODEC = "merge.reason.codec"
REASON_SIZE = "merge.reason.size"
REASON_FPS = "merge.reason.fps"
REASON_ROTATION = "merge.reason.rotation"
REASON_AUDIO = "merge.reason.audio"
REASON_MIXED_AUDIO = "merge.reason.mixed_audio"
REASON_TRIM = "merge.reason.trim"
REASON_TRANSITION = "merge.reason.transition"
REASON_FORMAT = "merge.reason.format"
REASON_EXTEND_VIDEO = "merge.reason.extend_video"
REASON_SHARE_AUDIO = "merge.reason.share_audio"
REASON_LOUDNORM = "merge.reason.loudnorm"
REASON_GAP = "merge.reason.gap"
REASON_CROSSFADE = "merge.reason.crossfade"
REASON_SAMPLE_RATE = "merge.reason.sample_rate"
REASON_TIMEBASE = "merge.reason.timebase"
REASON_ENCODER = "merge.reason.encoder"
REASON_FLAC = "merge.reason.flac"
REASON_CUT = "merge.reason.cut"
WARN_HDR = "merge.warn.hdr"
WARN_NO_ORIG_AUDIO = "merge.warn.no_orig_audio"
WARN_LOSSY_TO_LOSSLESS = "merge.warn.lossy_to_lossless"
STATUS_PROBING = "merge.status.probing"
STATUS_MERGING_AUDIO = "merge.status.merging_audio"
STATUS_MERGING = "merge.status.merging"
STATUS_DONE = "merge.status.done"


class MergeError(ConvertError):
    """``key`` = i18n ``error.*`` (``error.merge_*`` or a shared converter key); ``params`` fill it."""


class CommandTooLongError(ValueError):
    """:func:`build_merge_args` produced a command line over :data:`CMDLINE_LIMIT` characters."""


# =============================================================================
# Options
# =============================================================================


@dataclass(frozen=True)
class MergeInput:
    """One source file. ``trim_*`` in seconds of that file; ``None`` = from the start / to the end."""

    path: Path
    trim_start: float | None = None
    trim_end: float | None = None


@dataclass(frozen=True)
class MergeOptions:
    """Everything the user chose on the Merge page. Fields of other modes are ignored.

    ``inputs`` order: music -> (video, music); mux -> (picture, sound); join_* -> list order.
    """

    mode: MergeMode
    inputs: tuple[MergeInput, ...] = ()
    output_dir: Path | None = None  # None -> folder of inputs[0]
    output_name: str = ""  # file name without extension; "" -> "<stem of inputs[0]> - merged"
    # ---- music (A)
    music_mix: bool = True  # True: mix with the video's own sound; False: replace it
    orig_volume: int = 100  # percent 0..200
    music_volume: int = 40  # percent 0..200
    music_start: float = 0.0  # seconds into the music file (skip an intro)
    music_at: float = 0.0  # seconds into the video where the music starts
    music_length: MusicLength = "video"
    music_loop: bool = True  # only with music_length == "video"
    fade_out: int = 2  # seconds, 0 = off
    fade_in: int = 0  # seconds, 0 = off
    # ---- join_video (B)
    transition: Transition = "none"
    transition_s: float = 1.0
    frame: FrameChoice = "first"
    fps: FpsChoice = "first"
    video_format: str = "mp4_h264"  # VIDEO_FORMATS
    quality: int = 50  # Convert slider 0..100 -> converter.crf_for_quality
    hw_accel: bool = True
    # ---- join_audio (C)
    crossfade_s: int = 0  # 0 = butt joint
    gap_s: int = 0  # silence between tracks, only without crossfade
    loudnorm: bool = False
    audio_format: str = "auto"  # AUDIO_FORMATS; auto = mp3_320, or flac when every source is lossless
    sample_rate: str = "keep"  # converter.SampleRate; keep = highest in the list (fitted to the codec)
    bit_depth: str = "keep"  # converter.BitDepth; keep = highest in the list (lossless formats)
    # ---- mux (D)
    audio_offset: float = 0.0  # seconds, + = sound later, - = sound earlier
    mux_length: MuxLength = "video"
    share_mp4: bool = False  # MP4 output; sound re-encoded to AAC only if MP4 cannot hold it

    @classmethod
    def from_settings(cls, mode: MergeMode, inputs: Sequence[MergeInput], s: "Settings", **overrides: Any) -> "MergeOptions":
        """Options from the persisted ``merge_*`` settings (+ per-run values in *overrides*).

        Output folder: ``s.convert_output_dir`` ("" -> folder of the first input). Quality and HW
        encoders are shared with the Convert page. Per-run values that are never saved
        (``music_start``, ``music_at``, ``audio_offset``, ``output_name``...) go in *overrides*.
        """
        kw: dict[str, Any] = dict(
            mode=mode,
            inputs=tuple(inputs),
            output_dir=Path(s.convert_output_dir) if s.convert_output_dir else None,
            music_mix=s.merge_music_mix,
            orig_volume=s.merge_orig_volume,
            music_volume=s.merge_music_volume,
            music_length=s.merge_music_length,
            music_loop=s.merge_music_loop,
            fade_out=s.merge_fade_out,
            fade_in=s.merge_fade_in,
            transition=s.merge_transition,
            transition_s=s.merge_transition_ms / 1000,
            frame=s.merge_frame,
            fps=s.merge_fps,
            video_format=s.merge_video_format,
            quality=s.convert_quality,
            hw_accel=s.hw_accel,
            crossfade_s=s.merge_crossfade,
            gap_s=s.merge_gap,
            loudnorm=s.merge_loudnorm,
            audio_format=s.merge_audio_format,
            sample_rate=s.merge_sample_rate,
            bit_depth=s.merge_bit_depth,
            mux_length=s.merge_mux_length,
            share_mp4=s.merge_share_mp4,
        )
        kw.update(overrides)
        kw["inputs"] = tuple(kw["inputs"])
        return cls(**kw)


# =============================================================================
# Plan (pure)
# =============================================================================


@dataclass(frozen=True)
class Segment:
    """One input as it is used in the output."""

    index: int  # into MergeOptions.inputs / MergePlan.infos
    start: float  # seconds into the source (trim start, music_start, audio offset seek)
    duration: float  # seconds taken from the source
    has_video: bool
    has_audio: bool


@dataclass(frozen=True)
class MergePlan:
    """Result of :func:`plan_merge`. ``errors`` non-empty -> the Merge button stays disabled."""

    options: MergeOptions
    infos: tuple[FileInfo, ...]
    fast: bool  # no re-encode at all (B/C concat copy, D copy, A never: its sound is always encoded)
    video_copy: bool  # video stream copied (A unless extended, B fast, D)
    reasons: tuple[str, ...]  # i18n merge.reason.* explaining why re-encoding is needed
    duration: float  # seconds of the output = progress denominator (08-merge §8)
    ext: str  # output extension without the dot
    segments: tuple[Segment, ...]
    width: int = 0  # B re-encode target frame (even numbers)
    height: int = 0
    fps: int = 0
    video_preset: str | None = None  # converter.PRESETS id used to encode video, None = no video encode
    audio_codec: str = ""  # ffmpeg audio encoder, "copy" or "" (no audio)
    two_pass: bool = False  # B with transitions: audio pass first (08-merge §6.3)
    mem_estimate_mb: int = 0
    warnings: tuple[tuple[str, dict[str, str]], ...] = ()  # non-blocking, e.g. merge.warn.hdr
    errors: tuple[tuple[str, dict[str, str]], ...] = ()  # blocking, error.merge_*

    @property
    def ok(self) -> bool:
        return not self.errors


_Issue = tuple[str, dict[str, str]]


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _name(inp: MergeInput) -> str:
    return Path(inp.path).name


def video_duration(info: FileInfo) -> float | None:
    """Pure. Length of the video stream (container duration as fallback)."""
    v = info.video
    return (v.duration if v is not None and v.duration else None) or info.duration


def picture_end(info: FileInfo) -> float | None:
    """Pure. Seconds from the start of the file to the end of its picture: longer than :func:`video_duration` when
    the picture starts later than the sound."""
    v = info.video
    if v is None or not v.duration:
        late = info.start_time if "matroska" in info.format_name else 0.0  # its length counts from 0
        return max(0.0, info.duration - late) or None if info.duration else None
    return v.duration + max(0.0, v.start - info.start_time)


def audio_duration(info: FileInfo) -> float | None:
    """Pure. Length of the audio stream (container duration as fallback)."""
    a = info.audio
    return (a.duration if a is not None and a.duration else None) or info.duration


def display_size(v: StreamInfo) -> tuple[int, int]:
    """Pure. Frame size as shown (width/height swapped for a 90/270 degree rotation)."""
    w, h = v.width or 0, v.height or 0
    return (h, w) if v.rotation in (90, 270) else (w, h)


def fps_expr(fps: float | None) -> str:
    """Pure. ffmpeg frame rate for the ``fps`` filter: NTSC rates as exact fractions."""
    if fps is None or not 1 <= fps <= 240:
        return "30"
    for value, text in _NTSC_RATES:
        if abs(fps - value) < 0.01:
            return text
    if abs(fps - round(fps)) < 0.01:
        return str(round(fps))
    return fmt_s(fps)


def is_lossless_codec(codec: str) -> bool:
    """Pure. Lossless audio codec in the sense of the music container rule (08-merge §4)."""
    return codec in _LOSSLESS_MUSIC or codec.startswith("pcm_")


def _even(n: int) -> int:
    return max(2, n - n % 2)


def _with_trim(inp: MergeInput, total: float, errs: list[_Issue]) -> tuple[float, float, bool]:
    """(start, duration, trimmed) of one join input; invalid trims add an error and fall back to the whole file."""
    name = _name(inp)
    ts, te = inp.trim_start, inp.trim_end
    start = 0.0 if ts is None else float(ts)
    end = total if te is None else float(te)
    if ts is not None and te is not None and end <= start:
        errs.append((errors.MERGE_TRIM_ORDER, {"name": name}))
        return 0.0, total, False
    if start < 0 or start >= total or end <= 0 or end > total + TRIM_TOLERANCE_S:
        errs.append((errors.MERGE_TRIM_RANGE, {"name": name}))
        return 0.0, total, False
    end = min(end, total)
    trimmed = start > 1e-3 or end < total - TRIM_TOLERANCE_S
    if not trimmed:
        start, end = 0.0, total
    if end - start < MIN_SEGMENT_S - 1e-9:
        errs.append((errors.MERGE_SEGMENT_SHORT, {"name": name}))
    return start, end - start, trimmed


def _check_overlap(inputs: Sequence[MergeInput], durations: Sequence[float], overlap: float,
                   errs: list[_Issue]) -> None:
    """Transition / crossfade must fit: first and last D > T, middle D > 2T."""
    if overlap <= 0:
        return
    last = len(durations) - 1
    for k, d in enumerate(durations):
        need = overlap if k in (0, last) else 2 * overlap
        if d <= need + 1e-9:
            errs.append((errors.MERGE_SEGMENT_VS_TRANSITION, {"name": _name(inputs[k])}))


def max_clips_for(width: int, height: int, transitions: bool, source: tuple[int, int] | None = None) -> int:
    """Pure. Largest count of clips (each with a *source* frame, default = the target) whose
    :func:`estimate_memory_mb` stays within :data:`MEM_BUDGET_MB`."""
    src = source or (width, height)

    def fits(n: int) -> bool:
        return estimate_memory_mb(width, height, n, transitions, [src] * n) <= MEM_BUDGET_MB

    limit = INPUT_LIMITS["join_video"][1]
    n = 0
    while n < limit and fits(n + 1):
        n += 1
    return n


def _plan(opts: MergeOptions, infos: Sequence[FileInfo | None], errs: list[_Issue], warns: list[_Issue],
          **kw: Any) -> MergePlan:
    fields: dict[str, Any] = dict(fast=False, video_copy=False, reasons=(), duration=0.0, ext="", segments=())
    fields.update(kw)
    return MergePlan(options=opts, infos=tuple(infos), warnings=tuple(warns), errors=tuple(errs),  # type: ignore[arg-type]
                     **fields)


def plan_merge(opts: MergeOptions, infos: Sequence[FileInfo | None]) -> MergePlan:
    """Pure. Validate *opts* against the probed *infos* (same order as ``opts.inputs``) and decide
    fast path / re-encode, output container, target frame, total duration. Never raises for user
    mistakes: they become ``MergePlan.errors``. ``None`` in *infos* (not probed / probe failed) is an
    ``error.probe_failed`` for that file."""
    if opts.mode not in MODES:
        raise ValueError(f"unknown merge mode {opts.mode!r}")
    infos = list(infos)[: len(opts.inputs)]
    infos += [None] * (len(opts.inputs) - len(infos))
    errs: list[_Issue] = []
    warns: list[_Issue] = []
    lo, hi = INPUT_LIMITS[opts.mode]
    n = len(opts.inputs)
    if n < lo:
        errs.append((errors.MERGE_TOO_FEW, {"min": str(lo)}))
    elif n > hi:
        errs.append((errors.MERGE_TOO_MANY, {"max": str(hi)}))
    for inp, info in zip(opts.inputs, infos):
        if info is None or not info.streams:
            errs.append((errors.PROBE_FAILED, {"name": _name(inp)}))
    if errs:
        return _plan(opts, infos, errs, warns)
    ready: list[FileInfo] = [i for i in infos if i is not None]
    if opts.mode == "music":
        plan = _plan_music(opts, ready, errs, warns)
    elif opts.mode == "mux":
        plan = _plan_mux(opts, ready, errs, warns)
    elif opts.mode == "join_video":
        plan = _plan_join_video(opts, ready, errs, warns)
    else:
        plan = _plan_join_audio(opts, ready, errs, warns)
    if opts.output_name.strip() and not sanitize_stem(opts.output_name):
        plan = _replace_errors(plan, (errors.MERGE_BAD_NAME, {}))
    return plan


def _replace_errors(plan: MergePlan, extra: _Issue) -> MergePlan:
    return replace(plan, errors=plan.errors + (extra,))


# ---- A: music -----------------------------------------------------------------------------


@dataclass(frozen=True)
class _MusicTimeline:
    length: float  # L
    usable: float  # Me
    loop: bool
    extend_video: bool
    music_end: float  # where the music stops inside the output
    start: float  # music_start (>= 0)
    at: float  # music_at (>= 0)


def _music_timeline(opts: MergeOptions, v: float, m: float) -> _MusicTimeline:
    ms = max(0.0, float(opts.music_start))
    va = max(0.0, float(opts.music_at))
    usable = max(0.0, m - ms)
    length = opts.music_length if opts.music_length in MUSIC_LENGTHS else "video"
    if length == "video":
        total = v
    elif length == "music":
        total = va + usable
    else:
        total = min(v, va + usable)
    loop = length == "video" and opts.music_loop and va + usable < total
    extend = length == "music" and total > v + 1e-3
    music_end = total if loop else min(total, va + usable)
    return _MusicTimeline(total, usable, loop, extend, music_end, ms, va)


def _music_audio(ext: str, music: FileInfo) -> tuple[str, str | None]:
    """(audio encoder, bitrate) of the music output for container *ext* (08-merge §4)."""
    if ext in _MP4_EXTS:
        return "aac", MUSIC_AAC_BITRATE
    if ext == "webm":
        return "libopus", OPUS_MUSIC_BITRATE
    if music.audio is not None and is_lossless_codec(music.audio.codec):
        return "flac", None
    return "aac", MUSIC_AAC_BITRATE


def _music_ext(path: Path) -> str:
    suffix = Path(path).suffix.lower().lstrip(".")
    return suffix if suffix in (*_MP4_EXTS, "webm", "mkv") else "mkv"


def _extend_preset(ext: str, vcodec: str) -> str:
    if ext in _MP4_EXTS:
        return "mp4_h265" if vcodec == "hevc" else "mp4_h264"
    return "webm_vp9" if ext == "webm" else "mkv"


def _plan_music(opts: MergeOptions, infos: list[FileInfo], errs: list[_Issue], warns: list[_Issue]) -> MergePlan:
    vi, mi = infos
    vin, min_ = opts.inputs
    if not vi.has_video:
        errs.append((errors.MERGE_NEED_VIDEO, {"name": _name(vin)}))
    if mi.audio is None:
        errs.append((errors.MERGE_NEED_AUDIO, {"name": _name(min_)}))
    v = video_duration(vi) if vi.has_video else None
    m = audio_duration(mi) if mi.audio is not None else None
    if not errs and v is None:
        errs.append((errors.PROBE_FAILED, {"name": _name(vin)}))
    if not errs and m is None:
        errs.append((errors.PROBE_FAILED, {"name": _name(min_)}))
    if errs or v is None or m is None:
        return _plan(opts, infos, errs, warns)
    tl = _music_timeline(opts, v, m)
    if tl.start >= m - MIN_SEGMENT_S:
        errs.append((errors.MERGE_MUSIC_START, {"name": _name(min_)}))
    if opts.music_length != "music" and tl.at >= v:
        errs.append((errors.MERGE_MUSIC_AT, {}))
    has_orig = vi.audio is not None
    if not has_orig:
        warns.append((WARN_NO_ORIG_AUDIO, {}))
    ext = _music_ext(vin.path)
    if not tl.extend_video and _would_show_hidden(vi, ext):
        ext, _keeps = _hiding_container(vi.video.codec if vi.video else "", "aac")
    acodec, _ = _music_audio(ext, mi)
    assert vi.video is not None
    music_used = (tl.length - tl.at) if tl.loop else max(0.0, min(tl.usable, tl.length - tl.at))
    return _plan(
        opts, infos, errs, warns,
        fast=False,
        video_copy=not tl.extend_video,
        reasons=(REASON_EXTEND_VIDEO,) if tl.extend_video else (),
        duration=tl.length,
        ext=ext,
        segments=(Segment(0, 0.0, min(v, tl.length), True, has_orig), Segment(1, tl.start, music_used, False, True)),
        video_preset=_extend_preset(ext, vi.video.codec) if tl.extend_video else None,
        audio_codec=acodec,
    )


# ---- D: mux -------------------------------------------------------------------------------


def _mux_container(vcodec: str, acodec: str) -> str:
    if vcodec in _MP4_VIDEO and acodec in _MP4_AUDIO:
        return "mp4"
    if vcodec in _WEBM_VIDEO and acodec in _WEBM_AUDIO:
        return "webm"
    return "mkv"


def _would_show_hidden(info: FileInfo, ext: str) -> bool:
    """Pure. The picture has frames in front of its start that only the edit list of its MP4 / MOV hides (cut without
    re-encoding). A copy into Matroska / WebM shows them: 90 frames instead of 66, and the file gets longer by as much.

    ``hidden`` misses them when the file begins with a second of sound; then they are counted in ``hidden_end``."""
    v = info.video
    if v is None or ext in _MP4_EXTS or "mov" not in info.format_name:
        return False
    return v.hidden > 0 or v.hidden_end * (v.fps or 0.0) > END_TOLERANCE_FRAMES


def _hiding_container(vcodec: str, acodec: str) -> tuple[str, bool]:
    """(container with edit lists for this picture, whether the sound can be copied into it)."""
    if vcodec in ("vp9", "av1"):  # MOV takes neither of the two
        return "mp4", acodec in _MP4_AUDIO
    return "mov", acodec in _MOV_AUDIO


def _plan_mux(opts: MergeOptions, infos: list[FileInfo], errs: list[_Issue], warns: list[_Issue]) -> MergePlan:
    vi, ai = infos
    vin, ain = opts.inputs
    if not vi.has_video:
        errs.append((errors.MERGE_NEED_VIDEO, {"name": _name(vin)}))
    if ai.audio is None:
        errs.append((errors.MERGE_NEED_AUDIO, {"name": _name(ain)}))
    v = video_duration(vi) if vi.has_video else None
    a = audio_duration(ai) if ai.audio is not None else None
    if not errs and v is None:
        errs.append((errors.PROBE_FAILED, {"name": _name(vin)}))
    if not errs and a is None:
        errs.append((errors.PROBE_FAILED, {"name": _name(ain)}))
    if errs or v is None or a is None:
        return _plan(opts, infos, errs, warns)
    assert vi.video is not None and ai.audio is not None
    offset = float(opts.audio_offset)
    a_end = a + offset  # where the sound stops in the output (both signs)
    if abs(offset) > OFFSET_RANGE_S[1] + 1e-9 or a_end <= MIN_SEGMENT_S:
        errs.append((errors.MERGE_OFFSET, {}))
    total = v if opts.mux_length != "shorter" else max(0.0, min(v, a_end))
    vcodec, acodec = vi.video.codec, ai.audio.codec
    reasons: tuple[str, ...] = ()
    audio = "copy"
    if opts.share_mp4:
        if vcodec not in _SHARE_MP4_VIDEO:
            errs.append((errors.MERGE_SHARE_MP4_VIDEO, {"codec": vcodec}))
        ext = "mp4"
        if acodec not in _SHARE_MP4_AUDIO_COPY:
            audio, reasons = "aac", (REASON_SHARE_AUDIO,)
    else:
        ext = _mux_container(vcodec, acodec)
        if _would_show_hidden(vi, ext):
            ext, keeps = _hiding_container(vcodec, acodec)
            if not keeps:
                audio, reasons = "aac", (REASON_SHARE_AUDIO,)
    seek = max(0.0, -offset)
    used = max(0.0, min(a - seek, total - max(0.0, offset)))
    return _plan(
        opts, infos, errs, warns,
        fast=audio == "copy",
        video_copy=True,
        reasons=reasons,
        duration=total,
        ext=ext,
        segments=(Segment(0, 0.0, min(v, total), True, False), Segment(1, seek, used, False, True)),
        audio_codec=audio,
    )


# ---- B: join_video ------------------------------------------------------------------------


def _fps_differs(a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return a is not b
    return abs(a - b) > 0.01


def audio_header_differs(a: StreamInfo, a0: StreamInfo) -> bool:
    """Pure. Same codec, but a codec header the concat demuxer cannot switch mid-stream:
    AAC profile (LC / HE-AAC), bit depth of FLAC / ALAC / PCM (STREAMINFO, ALACSpecificConfig)."""
    if a.codec != a0.codec:
        return False  # reported as a codec difference
    if a.codec == "aac" and a.profile != a0.profile:
        return True
    if a.codec not in cv.LOSSY_AUDIO_CODECS and (a.bit_depth or 0) != (a0.bit_depth or 0):
        return True
    return False


def time_base_differs(a: StreamInfo, a0: StreamInfo) -> bool:
    """Pure. The concat demuxer hands out the timestamps of every file in the time base of the first one, without
    converting them: with another unit the later files play far too fast or too slow, or lose their frames."""
    return a.time_base != a0.time_base


def codec_setup_differs(a: StreamInfo, a0: StreamInfo) -> bool:
    """Pure. Same codec, but another codec header. A copy keeps the first file's header only, so HEVC of another
    encoder does not decode, and H.264 needs parameter sets inside an ``avc1`` stream, which not every player reads."""
    return a.codec == a0.codec and a.codec not in _PER_FILE_HEADER and a.extradata != a0.extradata


def _copy_reason(a: StreamInfo, a0: StreamInfo) -> str | None:
    """Why two streams with equal parameters still cannot be copied one after the other."""
    if time_base_differs(a, a0):
        return REASON_TIMEBASE
    return REASON_ENCODER if codec_setup_differs(a, a0) else None


def _hides_frames(s: StreamInfo) -> bool:
    if s.kind == "audio":
        limit = START_TOLERANCE_S
        if s.codec == "aac":
            limit = AAC_PADDING_FRAMES * (2048 if s.profile.startswith("HE-AAC") else 1024) / (s.sample_rate or 48000)
        return max(s.hidden, s.hidden_end) > limit
    return s.hidden > 0 or s.overrun or s.hidden_end * (s.fps or 0.0) > END_TOLERANCE_FRAMES


def cut_breaks_copy(info: FileInfo, *streams: StreamInfo | None) -> bool:
    """Pure. A file the concat demuxer cannot place on the common timeline, whatever the other files are:

    * an MP4 whose start or end was cut without re-encoding still holds the frames outside the cut (an edit list
      hides them); a copy brings them back;
    * a picture behind the end of its file (``-t … -c copy`` with B-frames) lands among those of the next file;
    * the length of a Matroska file counts from 0, so one that starts at 5 s leaves a gap of 5 s behind it."""
    if any(s is not None and _hides_frames(s) for s in streams):
        return True
    return "matroska" in info.format_name and info.start_time > START_TOLERANCE_S


def stream_layout_differs(infos: Sequence[FileInfo], kind: str) -> bool:
    """Pure. The concat demuxer routes packets by stream index (the output has the first file's streams):
    the mapped video / audio stream must sit at the same index in every file."""
    def idx(info: FileInfo) -> int | None:
        st = info.video if kind == "video" else info.audio
        return st.index if st is not None else None

    first = idx(infos[0])
    return any(idx(i) != first for i in infos[1:])


def _target_frame(choice: str, infos: Sequence[FileInfo]) -> tuple[int, int]:
    shown = [display_size(i.video) for i in infos if i.video is not None]
    first = shown[0] if shown else (0, 0)
    if choice in _FRAME_16_9:
        w, h = _FRAME_16_9[choice]
        if first[1] > first[0]:  # portrait first clip -> portrait frame
            w, h = h, w
    elif choice == "largest":
        w, h = max(shown, key=lambda s: s[0] * s[1]) if shown else (0, 0)
    else:
        w, h = first
    if w <= 0 or h <= 0:
        w, h = 1280, 720
    return _even(w), _even(h)


def _is_hdr(v: StreamInfo) -> bool:
    return "10" in v.pix_fmt or "12" in v.pix_fmt or v.color_transfer in _HDR_TRANSFERS


def _plan_join_video(opts: MergeOptions, infos: list[FileInfo], errs: list[_Issue],
                     warns: list[_Issue]) -> MergePlan:
    for inp, info in zip(opts.inputs, infos):
        if not info.has_video:
            errs.append((errors.MERGE_NEED_VIDEO, {"name": _name(inp)}))
        elif video_duration(info) is None:
            errs.append((errors.PROBE_FAILED, {"name": _name(inp)}))
    if errs:
        return _plan(opts, infos, errs, warns)
    totals = [picture_end(i) or 0.0 for i in infos]
    cuts = [_with_trim(inp, t, errs) for inp, t in zip(opts.inputs, totals)]
    durations = [d for _, d, _ in cuts]
    has_audio = [i.audio is not None for i in infos]
    vids = [i.video for i in infos]
    v0 = vids[0]
    assert v0 is not None

    reasons: list[str] = []

    def add(reason: str) -> None:
        if reason not in reasons:
            reasons.append(reason)

    for v in vids[1:]:
        assert v is not None
        found: list[str | None] = []
        if (v.codec, v.profile, v.pix_fmt) != (v0.codec, v0.profile, v0.pix_fmt):
            found.append(REASON_CODEC)
        if (v.width, v.height, v.sar or "1:1") != (v0.width, v0.height, v0.sar or "1:1"):
            found.append(REASON_SIZE)
        if _fps_differs(v.fps, v0.fps):
            found.append(REASON_FPS)
        if v.rotation != v0.rotation:
            found.append(REASON_ROTATION)
        # another codec, size or rate brings another header and time base along: name only the real difference
        for reason in found or [_copy_reason(v, v0)]:
            if reason:
                add(reason)
    # An explicit frame / frame rate the clips do not have also needs a re-encode
    frame_choice = opts.frame if opts.frame in FRAMES else "first"
    if frame_choice in _FRAME_16_9 and _target_frame(frame_choice, infos) != display_size(v0):
        add(REASON_SIZE)
    if opts.fps in FPS_CHOICES[1:] and _fps_differs(float(opts.fps), v0.fps):
        add(REASON_FPS)
    a0 = infos[0].audio
    if any(has_audio) and not all(has_audio):
        add(REASON_MIXED_AUDIO)
    elif all(has_audio):
        assert a0 is not None
        for info in infos[1:]:
            a = info.audio
            assert a is not None
            if (a.codec, a.sample_rate, a.channels) != (a0.codec, a0.sample_rate, a0.channels) \
                    or audio_header_differs(a, a0):
                add(REASON_AUDIO)
            elif reason := _copy_reason(a, a0):
                add(reason)
        if a0.codec in _NEVER_COPY_AUDIO or stream_layout_differs(infos, "audio"):
            add(REASON_AUDIO if a0.codec in _NEVER_COPY_AUDIO else REASON_CODEC)
    if stream_layout_differs(infos, "video"):
        add(REASON_CODEC)
    if not reasons and any(cut_breaks_copy(i, i.video, i.audio) for i in infos):
        add(REASON_CUT)
    if any(trimmed for _, _, trimmed in cuts):
        add(REASON_TRIM)
    transition = opts.transition if opts.transition in TRANSITIONS else "none"
    if transition != "none":
        add(REASON_TRANSITION)
    vf = opts.video_format if opts.video_format in VIDEO_FORMATS else "mp4_h264"
    acodec0 = a0.codec if all(has_audio) and a0 is not None else None
    if vf == "keep":
        suffix = Path(opts.inputs[0].path).suffix.lower().lstrip(".")
        fast_ext = suffix if suffix in _KEEP_EXTS else "mkv"
    else:
        fast_ext = cv.PRESETS[vf].ext
        want = "hevc" if vf == "mp4_h265" else "h264"
        if v0.codec != want or acodec0 not in (None, "aac"):
            add(REASON_FORMAT)

    if not reasons:
        return _plan(
            opts, infos, errs, warns,
            fast=True, video_copy=True, reasons=(),
            duration=sum(totals), ext=fast_ext,
            segments=tuple(Segment(k, 0.0, totals[k], True, has_audio[k]) for k in range(len(infos))),
            audio_codec="copy" if all(has_audio) else "",
            width=v0.width or 0, height=v0.height or 0, fps=round(v0.fps or 0),
        )

    preset = vf if vf != "keep" else "mp4_h264"  # "keep" cannot re-encode: fall back to the default
    width, height = _target_frame(frame_choice, infos)
    if opts.fps in FPS_CHOICES[1:]:
        fps = int(opts.fps)
    else:  # exact NTSC fraction is used in the command (fps_expr); the plan shows the rounded rate
        fps = round(v0.fps) if v0.fps and 1 <= v0.fps <= 240 else 30
    overlap = _clamp(float(opts.transition_s), *TRANSITION_RANGE_S) if transition != "none" else 0.0
    _check_overlap(opts.inputs, durations, overlap, errs)
    any_audio = any(has_audio)
    sources = [display_size(v) for v in vids if v is not None]
    mem = estimate_memory_mb(width, height, len(infos), overlap > 0, sources)
    if mem > MEM_BUDGET_MB:
        largest = max(sources, key=lambda s: s[0] * s[1])
        errs.append((errors.MERGE_TOO_HEAVY, {"max": str(max_clips_for(width, height, overlap > 0, largest))}))
    for inp, v in zip(opts.inputs, vids):
        if v is not None and _is_hdr(v):
            warns.append((WARN_HDR, {"name": _name(inp)}))
    return _plan(
        opts, infos, errs, warns,
        fast=False, video_copy=False, reasons=tuple(reasons),
        duration=joined_duration(durations, overlap=overlap),
        ext=cv.PRESETS[preset].ext,
        segments=tuple(Segment(k, cuts[k][0], durations[k], True, has_audio[k]) for k in range(len(infos))),
        width=width, height=height, fps=fps,
        video_preset=preset,
        audio_codec="aac" if any_audio else "",
        two_pass=overlap > 0 and any_audio,
        mem_estimate_mb=mem,
    )


# ---- C: join_audio ------------------------------------------------------------------------


@dataclass(frozen=True)
class _AudioTarget:
    preset: str
    encoder: str
    sample_rate: int
    layout: str  # "mono" | "stereo", or the layout of the songs (FLAC to FLAC)
    bits: int  # lossless formats only (16 / 24 / 32)


def _all_flac(infos: Sequence[FileInfo]) -> bool:
    return all(i.audio is not None and i.audio.codec == "flac" for i in infos)


def _join_audio_target(opts: MergeOptions, infos: Sequence[FileInfo]) -> _AudioTarget:
    streams = [i.audio for i in infos if i.audio is not None]
    lossless = all(a.codec not in cv.LOSSY_AUDIO_CODECS for a in streams)
    fmt = opts.audio_format if opts.audio_format in AUDIO_FORMATS else "auto"
    preset_id = fmt if fmt not in ("auto", "keep") else ("flac" if lossless else "mp3_320")
    preset = cv.PRESETS[preset_id]
    if opts.bit_depth in ("16", "24", "32"):
        bits = int(opts.bit_depth)
    else:
        bits = max((16 if a.codec in cv.LOSSY_AUDIO_CODECS else (a.bit_depth or 16)) for a in streams)
        bits = 16 if bits <= 16 else (24 if bits <= 24 else 32)
    if preset_id in ("flac", "alac"):
        bits = min(bits, 24)  # 32-bit FLAC is experimental (few players), ALAC stops at 24
    encoder = preset.acodec or "aac"
    if preset_id == "wav":
        encoder = {16: "pcm_s16le", 24: "pcm_s24le", 32: "pcm_s32le"}[bits]
    if opts.sample_rate.isdigit():
        rate = int(opts.sample_rate)
    else:
        rate = max((a.sample_rate or 0 for a in streams), default=0) or MIX_SAMPLE_RATE
    rate = cv.fit_sample_rate(encoder, rate)
    layout = "mono" if streams and all(a.channels == 1 for a in streams) else "stereo"
    a0 = streams[0]
    if preset_id == "flac" and _all_flac(infos) and not opts.loudnorm and a0.channel_layout \
            and all((a.channels, a.channel_layout) == (a0.channels, a0.channel_layout) for a in streams):
        layout = a0.channel_layout  # surround stays surround: FLAC can only be joined this way
    return _AudioTarget(preset_id, encoder, rate, layout, bits)


def _plan_join_audio(opts: MergeOptions, infos: list[FileInfo], errs: list[_Issue],
                     warns: list[_Issue]) -> MergePlan:
    for inp, info in zip(opts.inputs, infos):
        if info.audio is None:
            errs.append((errors.MERGE_NEED_AUDIO, {"name": _name(inp)}))
        elif audio_duration(info) is None:
            errs.append((errors.PROBE_FAILED, {"name": _name(inp)}))
    if errs:
        return _plan(opts, infos, errs, warns)
    totals = [audio_duration(i) or 0.0 for i in infos]
    cuts = [_with_trim(inp, t, errs) for inp, t in zip(opts.inputs, totals)]
    durations = [d for _, d, _ in cuts]
    crossfade = float(int(_clamp(opts.crossfade_s, 0, CROSSFADE_RANGE_S[1])))
    gap = float(int(_clamp(opts.gap_s, *GAP_RANGE_S))) if crossfade == 0 else 0.0
    streams = [i.audio for i in infos]
    a0 = streams[0]
    assert a0 is not None

    reasons: list[str] = []

    def add(reason: str) -> None:
        if reason not in reasons:
            reasons.append(reason)

    for a in streams[1:]:
        assert a is not None
        found: list[str | None] = []
        if a.codec != a0.codec:
            found.append(REASON_CODEC)
        if a.sample_rate != a0.sample_rate:
            found.append(REASON_SAMPLE_RATE)
        if a.channels != a0.channels or audio_header_differs(a, a0):
            found.append(REASON_AUDIO)
        for reason in found or [_copy_reason(a, a0)]:
            if reason:
                add(reason)
    if stream_layout_differs(infos, "audio"):  # e.g. a .m4a (sound = stream 0) + a video (sound = stream 1)
        add(REASON_CODEC)
    if not reasons and any(cut_breaks_copy(i, i.audio) for i in infos):
        add(REASON_CUT)
    if any(trimmed for _, _, trimmed in cuts):
        add(REASON_TRIM)
    if crossfade:
        add(REASON_CROSSFADE)
    if gap:
        add(REASON_GAP)
    if opts.loudnorm:
        add(REASON_LOUDNORM)
    copy_ext = _COPY_AUDIO_EXT.get(a0.codec)
    if _all_flac(infos) and opts.audio_format in ("keep", "auto", "flac") \
            and (opts.audio_format == "keep" or (opts.sample_rate, opts.bit_depth) == ("keep", "keep")):
        add(REASON_FLAC)
    elif opts.audio_format != "keep" or copy_ext is None:
        add(REASON_FORMAT)
    has_video = [i.has_video for i in infos]
    if not reasons:
        assert copy_ext is not None
        return _plan(
            opts, infos, errs, warns,
            fast=True, video_copy=False, reasons=(),
            duration=sum(totals), ext=copy_ext,
            segments=tuple(Segment(k, 0.0, totals[k], has_video[k], True) for k in range(len(infos))),
            audio_codec="copy",
        )
    target = _join_audio_target(opts, infos)
    preset = cv.PRESETS[target.preset]
    if preset.lossless and any(a is not None and a.codec in cv.LOSSY_AUDIO_CODECS for a in streams):
        warns.append((WARN_LOSSY_TO_LOSSLESS, {}))
    _check_overlap(opts.inputs, durations, crossfade, errs)
    return _plan(
        opts, infos, errs, warns,
        fast=False, video_copy=False, reasons=tuple(reasons),
        duration=joined_duration(durations, overlap=crossfade, gap=gap),
        ext=preset.ext,
        segments=tuple(Segment(k, cuts[k][0], durations[k], has_video[k], True) for k in range(len(infos))),
        audio_codec=target.encoder,
    )


# =============================================================================
# Command (pure)
# =============================================================================


@dataclass(frozen=True)
class MergeCommand:
    """What :class:`MergeJob` runs. ``files`` are written (UTF-8, ``\\n``) into the work dir first."""

    passes: tuple[tuple[str, ...], ...]  # full ffmpeg argv per pass (args[0] = ffmpeg)
    durations: tuple[float, ...]  # progress denominator per pass
    weights: tuple[float, ...]  # share of the overall bar per pass, sums to 1
    files: tuple[tuple[Path, str], ...] = ()  # (path inside work_dir, text): concat lists, filter scripts
    encoder: str | None = None  # video encoder actually used (JobRow shows it), None = copy / no video
    is_hw: bool = False


def _head(ffmpeg: Path) -> list[str]:
    return [str(ffmpeg), "-hide_banner", "-nostdin", "-nostats", "-progress", "pipe:1", "-y"]


def _faststart(ext: str) -> list[str]:
    return ["-movflags", "+faststart"] if ext in (*_MP4_EXTS, "m4a") else []


def _rf64(ext: str) -> list[str]:
    """WAV over 4 GiB: switch to RF64 only when needed (plain RIFF otherwise)."""
    return ["-rf64", "auto"] if ext == "wav" else []


def _hvc1(vcodec: str, ext: str) -> list[str]:
    return ["-tag:v", "hvc1"] if vcodec == "hevc" and ext in _MP4_EXTS else []


def _graph(lines: Sequence[str]) -> str:
    return ";\n".join(lines) + "\n"


def video_encode_args(preset_id: str, quality: int, hw_accel: bool, caps: HwCaps | None,
                      ext: str) -> tuple[list[str], str, bool]:
    """Pure. ``(-c:v ... args, encoder, is_hw)`` for a Convert video preset, exactly like Convert
    (``select_encoder``, CRF from the quality slider, vendor quality knobs, ``-pix_fmt``)."""
    preset = cv.PRESETS[preset_id]
    encoder, is_hw = cv.select_encoder(cv.ConvertOptions(Path("."), preset=preset_id, hw_accel=hw_accel), caps)
    assert encoder is not None
    crf = cv.crf_for_quality(preset_id, quality)
    args = ["-c:v", encoder]
    if is_hw:
        args += cv._hw_quality_args(encoder, crf)  # noqa: SLF001 - shared with Convert on purpose
        args += ["-pix_fmt", "nv12" if encoder.endswith("_qsv") else "yuv420p"]
    else:
        args += ["-crf", str(crf), *preset.extra_args]
    if preset.hw_codec == "hevc":
        args += _hvc1("hevc", ext)
    return args, encoder, is_hw


def output_title(opts: MergeOptions) -> str:
    """Pure. Title tag of a joined audio file: the chosen output name (without `` (1)`` suffixes)."""
    return sanitize_stem(opts.output_name) or (default_output_stem(opts.inputs[0].path) if opts.inputs else "")


def build_merge_args(plan: MergePlan, *, ffmpeg: Path, output_path: Path, work_dir: Path,
                     caps: HwCaps | None = None) -> MergeCommand:
    """Pure (no I/O: the job writes ``MergeCommand.files``). Templates in 08-merge §4-§7.

    Every pass starts ``ffmpeg -hide_banner -nostdin -nostats -progress pipe:1 -y`` and writes
    *output_path* (the ``.mat-part`` name) or a file inside *work_dir*. Filter graphs always go
    through ``-/filter_complex <work_dir>/<name>.fg.txt``, concat lists through
    ``-f concat -safe 0 -i <work_dir>/list.txt``. Raises ``ValueError`` for a plan with errors and
    :class:`CommandTooLongError` (a ``ValueError``) if a pass would exceed :data:`CMDLINE_LIMIT`.
    """
    if not plan.ok:
        raise ValueError(f"cannot build a merge with errors: {plan.errors}")
    work_dir = Path(work_dir)
    mode = plan.options.mode
    if mode == "music":
        cmd = _cmd_music(plan, ffmpeg, Path(output_path), work_dir, caps)
    elif mode == "mux":
        cmd = _cmd_mux(plan, ffmpeg, Path(output_path))
    elif mode == "join_video":
        cmd = _cmd_join_video(plan, ffmpeg, Path(output_path), work_dir, caps)
    else:
        cmd = _cmd_join_audio(plan, ffmpeg, Path(output_path), work_dir)
    for args in cmd.passes:
        length = len(subprocess.list2cmdline(list(args)))
        if length > CMDLINE_LIMIT:
            raise CommandTooLongError(f"command line of {length} characters")
    return cmd


def _cmd_music(plan: MergePlan, ffmpeg: Path, out: Path, work: Path, caps: HwCaps | None) -> MergeCommand:
    opts = plan.options
    vi, mi = plan.infos
    vin, min_ = opts.inputs
    v = video_duration(vi) or 0.0
    tl = _music_timeline(opts, v, audio_duration(mi) or 0.0)
    total = tl.length
    stream_loop = tl.loop and tl.usable > MUSIC_ALOOP_MAX_S
    prepasses: list[tuple[str, ...]] = []
    args = _head(ffmpeg) + ["-i", str(vin.path)]
    if stream_loop:
        # Long music that must loop: aloop would hold the whole track in RAM. -stream_loop restarts at the
        # start of the file (the skipped intro would come back every round), so the usable part is first
        # cut into a lossless work file, which then loops without gaps (measured: no silence >= 20 ms).
        trimmed = work / "music.flac"
        pre = _head(ffmpeg)
        if tl.start > 0:
            pre += ["-ss", fmt_s(tl.start)]
        pre += ["-i", str(min_.path), "-map", "0:a:0", "-vn", "-sn", "-dn", "-c:a", "flac", "-map_metadata", "-1",
                str(trimmed)]
        prepasses.append(tuple(pre))
        args += ["-stream_loop", "-1", "-i", str(trimmed)]
    else:
        if tl.start > 0:
            args += ["-ss", fmt_s(tl.start)]
        args += ["-i", str(min_.path)]

    chain = [f"[1:a:0]{_STEREO48}"]
    if tl.loop and not stream_loop:
        # size 1 s longer than the music: aloop then repeats exactly what it holds at EOF (measured)
        chain.append(f"aloop=loop=-1:size={math.ceil((tl.usable + 1) * MIX_SAMPLE_RATE)}")
    fade_in = int(_clamp(opts.fade_in, *FADE_RANGE_S))
    if fade_in:
        chain.append(f"afade=t=in:st=0:d={fade_in}")  # before adelay: counts from where the music enters
    chain.append(f"volume={fmt_s(_clamp(opts.music_volume, *VOLUME_RANGE) / 100)}")
    if tl.at > 0:
        chain.append(f"adelay=delays={round(tl.at * 1000)}:all=1")
    fade_out = int(_clamp(opts.fade_out, *FADE_RANGE_S))
    heard = tl.music_end - tl.at
    if fade_out and heard > 0:
        chain.append(f"afade=t=out:st={fmt_s(max(tl.at, tl.music_end - fade_out))}:d={fmt_s(min(fade_out, heard))}")
    chain.append(f"apad=whole_dur={fmt_s(total)},atrim=end={fmt_s(total)}")
    graph = [",".join(chain) + "[m]"]
    acodec, bitrate = _music_audio(plan.ext, mi)
    limiter = LIMITER_LOSSLESS if acodec == "flac" else LIMITER
    if opts.music_mix and vi.audio is not None:
        graph.append(f"[0:a:0]{_STEREO48},volume={fmt_s(_clamp(opts.orig_volume, *VOLUME_RANGE) / 100)},"
                     f"apad=whole_dur={fmt_s(total)},atrim=end={fmt_s(total)}[o]")
        graph.append(f"[o][m]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,{limiter}[aout]")
    else:
        graph.append(f"[m]{limiter}[aout]")

    encoder: str | None = None
    is_hw = False
    assert vi.video is not None
    if tl.extend_video:
        graph.append(f"[0:V:0]tpad=stop_mode=clone:stop_duration={fmt_s(total - v + 0.1)},"
                     f"trim=end={fmt_s(total)}[vout]")
    fg = work / "music.fg.txt"
    args += ["-/filter_complex", str(fg)]
    if tl.extend_video:
        assert plan.video_preset is not None
        venc, encoder, is_hw = video_encode_args(plan.video_preset, opts.quality, opts.hw_accel, caps, plan.ext)
        args += ["-map", "[vout]", *venc]
    else:
        args += ["-map", "0:V:0", "-c:v", "copy", *_hvc1(vi.video.codec, plan.ext)]
    args += ["-map", "[aout]", "-c:a", acodec]
    if bitrate:
        args += ["-b:a", bitrate]
    args += ["-t", fmt_s(total), "-map_metadata", "0", *_faststart(plan.ext), str(out)]
    if prepasses:
        return MergeCommand(passes=(*prepasses, tuple(args)), durations=(tl.usable, total),
                            weights=MUSIC_PREPASS_WEIGHTS, files=((fg, _graph(graph)),), encoder=encoder, is_hw=is_hw)
    return MergeCommand(passes=(tuple(args),), durations=(total,), weights=(1.0,),
                        files=((fg, _graph(graph)),), encoder=encoder, is_hw=is_hw)


def _cmd_mux(plan: MergePlan, ffmpeg: Path, out: Path) -> MergeCommand:
    opts = plan.options
    vi, _ = plan.infos
    vin, ain = opts.inputs
    offset = float(opts.audio_offset)
    args = _head(ffmpeg) + ["-i", str(vin.path)]
    if offset > 0:
        args += ["-itsoffset", fmt_s(offset)]
    elif offset < 0:
        # a plain -ss (or a negative -itsoffset) on copied Opus/WebM moves the picture instead (measured)
        args += ["-seek2any", "1", "-ss", fmt_s(-offset)]
    args += ["-i", str(ain.path), "-map", "0:V:0", "-map", "1:a:0", "-c:v", "copy"]
    if plan.audio_codec == "copy":
        args += ["-c:a", "copy"]
    else:
        args += ["-c:a", "aac", "-b:a", MUX_AAC_BITRATE]
    assert vi.video is not None
    args += [*_hvc1(vi.video.codec, plan.ext), "-t", fmt_s(plan.duration), "-map_metadata", "0",
             *_faststart(plan.ext), str(out)]
    return MergeCommand(passes=(tuple(args),), durations=(plan.duration,), weights=(1.0,))


def _seg_inputs(plan: MergePlan, whole: Sequence[int] = ()) -> list[str]:
    """``[-ss start] -t D -i <file>`` per segment (fast and frame-accurate when re-encoding); no ``-t`` for the
    segments in *whole* (read to the end of the file)."""
    args: list[str] = []
    for i, seg in enumerate(plan.segments):
        if seg.start > 0:
            args += ["-ss", fmt_s(seg.start)]
        if i not in whole:
            args += ["-t", fmt_s(seg.duration)]
        args += ["-i", str(plan.options.inputs[seg.index].path)]
    return args


def _video_branch(i: int, width: int, height: int, fps: str, duration: float) -> str:
    # time 0 = start of the file for picture and sound: one that starts later is filled up (first picture / silence)
    return (f"[{i}:V:0]fps={fps}:start_time=0,scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,format=yuv420p,"
            # a picture shorter than planned is held: xfade would end there and drop all the clips behind
            f"tpad=stop_mode=clone:stop_duration={fmt_s(duration)},"
            f"trim=duration={fmt_s(duration)},setpts=PTS-STARTPTS[v{i}]")


def _audio_branch(i: int, duration: float, has_audio: bool) -> str:
    d = fmt_s(duration)
    if not has_audio:
        return f"anullsrc=r={MIX_SAMPLE_RATE}:cl=stereo,atrim=duration={d}[a{i}]"
    return f"[{i}:a:0]{_STEREO48_FROM_0},apad=whole_dur={d},atrim=duration={d},asetpts=PTS-STARTPTS[a{i}]"


def _chain(labels: Sequence[str], op: Callable[[int], str], last: str, prefix: str) -> list[str]:
    """``[l0][l1]op[p1]; [p1][l2]op[p2]; ... [last]`` (k-th operation gets index k = 1..n-1)."""
    out: list[str] = []
    prev = labels[0]
    for k in range(1, len(labels)):
        nxt = last if k == len(labels) - 1 else f"{prefix}{k}"
        out.append(f"[{prev}][{labels[k]}]{op(k)}[{nxt}]")
        prev = nxt
    return out


def _cmd_join_video(plan: MergePlan, ffmpeg: Path, out: Path, work: Path, caps: HwCaps | None) -> MergeCommand:
    opts = plan.options
    paths_ = [Path(opts.inputs[s.index].path) for s in plan.segments]
    n = len(plan.segments)
    if plan.fast:
        lst = work / "list.txt"
        v0 = plan.infos[0].video
        assert v0 is not None
        # the concat output has the first file's streams in its order: map them by index (same in every file)
        args = _head(ffmpeg) + ["-f", "concat", "-safe", "0", "-i", str(lst), "-map", f"0:{v0.index}"]
        a0 = plan.infos[0].audio
        if plan.audio_codec == "copy" and a0 is not None:
            args += ["-map", f"0:{a0.index}"]
        args += ["-c", "copy", *_hvc1(v0.codec, plan.ext), "-map_metadata", "-1", *_faststart(plan.ext), str(out)]
        return MergeCommand(passes=(tuple(args),), durations=(plan.duration,), weights=(1.0,),
                            files=((lst, concat_list_text(paths_)),))

    assert plan.video_preset is not None
    v0 = plan.infos[0].video
    assert v0 is not None
    fps = str(plan.fps) if opts.fps != "first" else fps_expr(v0.fps)
    durations = [s.duration for s in plan.segments]
    overlap = _clamp(float(opts.transition_s), *TRANSITION_RANGE_S) if opts.transition in TRANSITIONS[1:] else 0.0
    any_audio = any(s.has_audio for s in plan.segments)
    venc, encoder, is_hw = video_encode_args(plan.video_preset, opts.quality, opts.hw_accel, caps, plan.ext)
    vbranches = [_video_branch(i, plan.width, plan.height, fps, d) for i, d in enumerate(durations)]
    abranches = [_audio_branch(i, d, s.has_audio) for i, (d, s) in enumerate(zip(durations, plan.segments))]
    inputs = _seg_inputs(plan)
    tail = ["-map_metadata", "-1", *_faststart(plan.ext), str(out)]
    aenc = ["-c:a", "aac", "-b:a", JOIN_AUDIO_BITRATE, "-ar", str(MIX_SAMPLE_RATE)]

    if overlap <= 0:
        fg = work / "join.fg.txt"
        if any_audio:
            pairs = "".join(f"[v{i}][a{i}]" for i in range(n))
            graph = [*vbranches, *abranches, f"{pairs}concat=n={n}:v=1:a=1[vc][aout]", "[vc]format=yuv420p[vout]"]
            maps = ["-map", "[vout]", "-map", "[aout]", *venc, *aenc]
        else:
            pairs = "".join(f"[v{i}]" for i in range(n))
            graph = [*vbranches, f"{pairs}concat=n={n}:v=1:a=0[vc]", "[vc]format=yuv420p[vout]"]
            maps = ["-map", "[vout]", *venc]
        args = _head(ffmpeg) + inputs + ["-/filter_complex", str(fg), *maps, *tail]
        return MergeCommand(passes=(tuple(args),), durations=(plan.duration,), weights=(1.0,),
                            files=((fg, _graph(graph)),), encoder=encoder, is_hw=is_hw)

    offsets = xfade_offsets(durations, overlap)
    xfade = _chain([f"v{i}" for i in range(n)],
                   lambda k: f"xfade=transition={opts.transition}:duration={fmt_s(overlap)}:offset={fmt_s(offsets[k - 1])}",
                   "vx", "vx")
    # xfade outputs yuv444p unless forced back (measured)
    vgraph = [*vbranches, *xfade, "[vx]format=yuv420p[vout]"]
    vfg = work / "video.fg.txt"
    if not any_audio:
        args = _head(ffmpeg) + inputs + ["-/filter_complex", str(vfg), "-map", "[vout]", *venc, *tail]
        return MergeCommand(passes=(tuple(args),), durations=(plan.duration,), weights=(1.0,),
                            files=((vfg, _graph(vgraph)),), encoder=encoder, is_hw=is_hw)

    # Two passes: acrossfade in the same graph as xfade makes memory grow with clip length (08-merge §6.4)
    afg, audio = work / "audio.fg.txt", work / "audio.m4a"
    across = _chain([f"a{i}" for i in range(n)], lambda k: f"acrossfade=d={fmt_s(overlap)}:c1=tri:c2=tri", "aout", "ax")
    agraph = [*abranches, *across]
    pass1 = _head(ffmpeg) + inputs + ["-/filter_complex", str(afg), "-map", "[aout]",
                                      "-c:a", "aac", "-b:a", JOIN_AUDIO_BITRATE, str(audio)]
    pass2 = _head(ffmpeg) + inputs + ["-i", str(audio), "-/filter_complex", str(vfg), "-map", "[vout]",
                                      "-map", f"{n}:a:0", *venc, "-c:a", "copy", "-shortest", *tail]
    return MergeCommand(passes=(tuple(pass1), tuple(pass2)), durations=(plan.duration, plan.duration),
                        weights=TWO_PASS_WEIGHTS, files=((afg, _graph(agraph)), (vfg, _graph(vgraph))),
                        encoder=encoder, is_hw=is_hw)


def _audio_encode_args(target: _AudioTarget) -> list[str]:
    """Like ``converter._audio_args`` for the join target (sample format pinned for lossless)."""
    preset = cv.PRESETS[target.preset]
    args = ["-c:a", target.encoder]
    if target.preset == "flac":
        args += ["-sample_fmt", "s16"] if target.bits == 16 else ["-sample_fmt", "s32", "-bits_per_raw_sample", "24"]
    elif target.preset == "alac":
        args += ["-sample_fmt", "s16p"] if target.bits == 16 else ["-sample_fmt", "s32p", "-bits_per_raw_sample", "24"]
    if preset.audio_bitrate and not preset.lossless and target.encoder != "libvorbis":
        args += ["-b:a", preset.audio_bitrate]
    args += list(preset.extra_args)
    args += ["-ar", str(target.sample_rate)]
    return args


def _cmd_join_audio(plan: MergePlan, ffmpeg: Path, out: Path, work: Path) -> MergeCommand:
    opts = plan.options
    title = ["-metadata", f"title={output_title(opts)}"]
    if plan.fast:
        lst = work / "list.txt"
        paths_ = [Path(opts.inputs[s.index].path) for s in plan.segments]
        a0 = plan.infos[0].audio
        assert a0 is not None
        args = _head(ffmpeg) + ["-f", "concat", "-safe", "0", "-i", str(lst), "-map", f"0:{a0.index}", "-c", "copy",
                                "-map_metadata", "-1", *title, *_rf64(plan.ext), *_faststart(plan.ext), str(out)]
        lengths = [plan.infos[s.index].duration if plan.infos[s.index].counted else None for s in plan.segments]
        return MergeCommand(passes=(tuple(args),), durations=(plan.duration,), weights=(1.0,),
                            files=((lst, concat_list_text(paths_, lengths)),))

    target = _join_audio_target(opts, plan.infos)
    n = len(plan.segments)
    crossfade = float(int(_clamp(opts.crossfade_s, 0, CROSSFADE_RANGE_S[1])))
    gap = float(int(_clamp(opts.gap_s, *GAP_RANGE_S))) if crossfade == 0 else 0.0
    norm = f"{cv.LOUDNORM}," if opts.loudnorm else ""  # before aresample: loudnorm itself resamples to 192 kHz
    fmt = f"aresample={target.sample_rate},aformat=sample_fmts=fltp:channel_layouts={target.layout}"
    graph: list[str] = []
    # FLAC songs that are not trimmed keep every sample: a length in milliseconds would cut or pad their end. A song
    # without a stored length is also read to its end: damage in the file can make the counted length a little wrong
    whole = [i for i, seg in enumerate(plan.segments) if (_all_flac(plan.infos) or plan.infos[seg.index].counted)
             and seg.start == 0 and seg.duration == audio_duration(plan.infos[seg.index])]
    for i, seg in enumerate(plan.segments):
        if i in whole:
            graph.append(f"[{i}:a:0]{norm}{fmt},asetpts=PTS-STARTPTS[a{i}]")
            continue
        d = fmt_s(seg.duration)
        graph.append(f"[{i}:a:0]{norm}{fmt},apad=whole_dur={d},atrim=duration={d},asetpts=PTS-STARTPTS[a{i}]")
    if crossfade > 0:
        graph += _chain([f"a{i}" for i in range(n)], lambda k: f"acrossfade=d={fmt_s(crossfade)}:c1=tri:c2=tri",
                        "aout", "x")
    else:
        labels: list[str] = []
        for i in range(n):
            labels.append(f"[a{i}]")
            if gap > 0 and i < n - 1:
                graph.append(f"anullsrc=r={target.sample_rate}:cl={target.layout},atrim=duration={fmt_s(gap)}[g{i}]")
                labels.append(f"[g{i}]")
        graph.append(f"{''.join(labels)}concat=n={len(labels)}:v=0:a=1[aout]")
    fg = work / "join_audio.fg.txt"
    args = _head(ffmpeg) + _seg_inputs(plan, whole) + ["-/filter_complex", str(fg), "-map", "[aout]",
                                                 *_audio_encode_args(target), "-map_metadata", "-1", *title,
                                                 *_rf64(plan.ext), *_faststart(plan.ext), str(out)]
    return MergeCommand(passes=(tuple(args),), durations=(plan.duration,), weights=(1.0,),
                        files=((fg, _graph(graph)),))


# =============================================================================
# Small pure helpers
# =============================================================================

_INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = frozenset({"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
                             *(f"lpt{i}" for i in range(1, 10))})
MAX_STEM = 150


def sanitize_stem(name: str) -> str:
    """Pure. A Windows-safe file name stem from what the user typed ("" if nothing usable is left)."""
    stem = _INVALID_NAME_CHARS.sub("_", name or "").strip().rstrip(". ")
    if stem.lower() in _RESERVED_NAMES:
        stem = f"_{stem}"
    return stem[:MAX_STEM].rstrip(". ")


def default_output_stem(first_input: Path) -> str:
    """Pure. ``"<stem> - merged"`` (spec G2, same in both languages)."""
    return f"{Path(first_input).stem}{MERGED_SUFFIX}"


def merged_output_path(first_input: Path, output_dir: Path | None, ext: str, name: str = "",
                       sources: Sequence[Path] = (), exists: Callable[[Path], bool] = Path.exists) -> Path:
    """Pure (``exists`` injectable). ``<dir>/<name or default stem>.<ext>``; taken names (and the path
    of any *sources* file) get `` (1)``, `` (2)``... Never returns the path of a source file."""
    folder = Path(output_dir) if output_dir else Path(first_input).parent
    stem = sanitize_stem(name) or default_output_stem(first_input)
    ext = ext.lstrip(".")
    taken = {str(Path(p)).lower() for p in sources}
    candidate = folder / f"{stem}.{ext}"
    n = 1
    while exists(candidate) or str(candidate).lower() in taken:
        candidate = folder / f"{stem} ({n}).{ext}"
        n += 1
    return candidate


def concat_quote(path: Path) -> str:
    """Pure. One concat-demuxer ``file`` line; ``'`` becomes ``'\\''`` (08-merge §3)."""
    return "file '" + str(path).replace("'", "'\\''") + "'"


def concat_list_text(paths: Sequence[Path], lengths: Sequence[float | None] = ()) -> str:
    """Pure. Whole ``-f concat`` list (``ffconcat version 1.0`` header, one file per line).

    *lengths*: seconds of a file that does not store its length. ffmpeg would guess it and start the next file there."""
    lines = ["ffconcat version 1.0"]
    for i, p in enumerate(paths):
        lines.append(concat_quote(Path(p)))
        if i < len(lengths) and lengths[i] is not None:
            lines.append(f"duration {lengths[i]:.6f}")
    return "\n".join(lines) + "\n"


def fmt_s(seconds: float) -> str:
    """Pure. Seconds for ffmpeg arguments and filter options: ``1.5``, ``2``, ``0.333``."""
    text = f"{max(0.0, float(seconds)):.3f}".rstrip("0").rstrip(".")
    return text or "0"


def joined_duration(durations: Sequence[float], overlap: float = 0.0, gap: float = 0.0) -> float:
    """Pure. Length of segments joined in order: ``sum(D) - (n-1)*overlap + (n-1)*gap``."""
    n = len(durations)
    return sum(durations) - max(0, n - 1) * overlap + max(0, n - 1) * gap if n else 0.0


def xfade_offsets(durations: Sequence[float], transition: float) -> list[float]:
    """Pure. ``offset`` of the k-th ``xfade`` (k = 1..n-1): ``sum(D[0..k-1]) - k*T``."""
    out: list[float] = []
    acc = 0.0
    for k in range(1, len(durations)):
        acc += durations[k - 1]
        out.append(acc - k * transition)
    return out


def _frame_mb(width: int, height: int) -> float:
    return max(0, width) * max(0, height) * 1.5 / (1024 * 1024)


def estimate_memory_mb(width: int, height: int, clips: int, transitions: bool,
                       sources: Sequence[tuple[int, int]] = ()) -> int:
    """Pure. Peak working set of a join_video re-encode, in MB.

    ``600 + 40*max(F, Fs_max) + clips*k*F + sum(K_SRC*max(0, Fs_i - F))`` with F = one yuv420p frame of
    the target, Fs_i = one frame of source clip i (*sources*, one (w, h) per clip; missing -> same as the
    target), k = 10 (concat) / 20 (xfade). Every input decodes at its own size before scaling, so sources
    larger than the target cost extra. Calibrated on measured peaks: 720p -> 1080p x 50 (1403 MB),
    2160p -> 2160p x 12 (2524 / 3798 MB), 2160p HEVC -> 1080p x 12 / 24 / 50 (2050 / 3084 / 5296 MB)."""
    frame_mb = _frame_mb(width, height)
    per_clip = (20 if transitions else 10) * frame_mb
    src_frames = [_frame_mb(w, h) for w, h in sources]
    biggest = max([frame_mb, *src_frames])
    extra = sum(SOURCE_DECODE_FACTOR * max(0.0, f - frame_mb) for f in src_frames)
    return int(600 + 40 * biggest + clips * per_clip + extra)


# =============================================================================
# Job + queue
# =============================================================================


def copied_stream_errors(plan: MergePlan, out: FileInfo) -> list[str]:
    """Pure. What is wrong with the length of each stream of a join made by copying (empty = fine).

    :func:`plan_merge` already refuses files that cannot be copied one after the other; this looks at the result,
    because ffmpeg ends with exit code 0 either way. The length of the whole file is not enough: the sound can be
    right while the picture is not. A stream lasts at least as long as that stream of all the sources (as far as the
    files tell), and at most as long as all the files. Sources whose length may be wrong are not judged."""
    if any(not i.counted and not _TIMED_FORMATS & set(i.format_name.split(",")) for i in plan.infos):
        return []
    slack = COPY_TOLERANCE_S[0] + COPY_TOLERANCE_S[1] * (len(plan.infos) - 1)
    wrong: list[str] = []
    checks: list[tuple[str, Callable[[FileInfo], float | None], bool]] = [
        ("video", video_duration, plan.options.mode == "join_video"),
        ("audio", audio_duration, plan.audio_codec == "copy"),
    ]
    for kind, length, wanted in checks:
        if not wanted:
            continue
        if (out.video if kind == "video" else out.audio) is None:
            wrong.append(f"{kind}: missing")
            continue
        own = [(s.duration if s is not None else None) or 0.0
               for s in ((i.video if kind == "video" else i.audio) for i in plan.infos)]
        low, high = sum(own), sum(max(d, i.duration or 0.0) for d, i in zip(own, plan.infos))
        got = length(out) or 0.0
        if not low - slack <= got <= high + slack:
            wrong.append(f"{kind}: {got:.2f} s instead of {low:.2f} to {high:.2f} s")
    return wrong


def _reserve_merged(opts: MergeOptions, ext: str) -> Path:
    """Pick a free output name and reserve it in the set shared with Convert (no collisions)."""
    with cv._reserved_lock:  # noqa: SLF001 - one reservation set for Convert and Merge
        path = merged_output_path(
            opts.inputs[0].path, opts.output_dir, ext, opts.output_name,
            sources=[i.path for i in opts.inputs],
            exists=lambda p: p.exists() or str(p).lower() in cv._reserved,  # noqa: SLF001
        )
        cv._reserved.add(str(path).lower())  # noqa: SLF001
        return path


def work_dir_for(job_id: str) -> Path:
    """``<temp_dir>/proc-merge-<id>``: removed by the job; ``cleanup_stale_tmp`` catches crashes."""
    return paths.temp_dir() / f"{WORK_DIR_PREFIX}{job_id[:12]}"


class MergeJob(JobBase):
    """One merge: probe (if needed) -> plan -> write work files -> 1..2 ffmpeg passes -> rename.

    ``status_changed``: merge.status.probing | merging_audio | merging | done. Output is written to
    ``<final>.mat-part.<ext>`` and renamed on success; the work dir (``proc-merge-*``) is removed in
    every case (08-merge §9).
    """

    PROGRESS_INTERVAL = 0.2

    def __init__(self, job_id: str, options: MergeOptions, infos: Sequence[FileInfo] | None = None,
                 caps: HwCaps | None = None, parent: QObject | None = None) -> None:
        super().__init__(job_id, options, parent)
        self.options: MergeOptions = options
        self.infos: tuple[FileInfo, ...] | None = tuple(infos) if infos is not None else None
        self.plan: MergePlan | None = None
        self.output_path: Path | None = None  # final name (reserved); exists only once the job is done
        self.partial_path: Path | None = None
        self.work_dir: Path | None = None
        self.used_encoder: str | None = None
        self.title: str = options.output_name or (default_output_stem(options.inputs[0].path) if options.inputs else "")
        self._caps = caps
        self._best_pct = 0.0

    # ---- lifecycle -------------------------------------------------------------------

    def _execute(self) -> None:
        opts = self.options
        ffmpeg = engines.find("ffmpeg")
        if ffmpeg is None:
            raise MergeError(errors.ENGINE_MISSING, "ffmpeg not found", name="ffmpeg")
        for inp in opts.inputs:
            if not Path(inp.path).is_file():
                raise MergeError(errors.FILE_NOT_FOUND, str(inp.path), path=str(inp.path))
        if self.infos is None:
            self._set_status(STATUS_PROBING)
            found: list[FileInfo] = []
            for inp in opts.inputs:
                info = cv.probe_in_job(self, Path(inp.path), tail=True)
                if info is None:  # cancelled while probing
                    self._finish_cancelled()
                    return
                found.append(info)
            self.infos = tuple(found)
        if self._cancel.is_set():
            self._finish_cancelled()
            return
        plan = self.plan = plan_merge(opts, self.infos)
        if not plan.ok:  # the page blocks this already; files may have changed since
            key, params = plan.errors[0]
            self._finish_failed(key, "", **params)
            return
        out_dir = Path(opts.output_dir) if opts.output_dir else Path(opts.inputs[0].path).parent
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise MergeError(errors.OUTPUT_DIR, str(exc), path=str(out_dir)) from exc

        self.output_path = _reserve_merged(opts, plan.ext)
        self.partial_path = cv.partial_path_for(self.output_path)
        self.work_dir = work_dir_for(self.job_id)
        try:
            self._make_work_dir()
            # Never detect hardware inside a job: caps come from the queue (set by the UI), None -> CPU.
            caps = self._caps if opts.hw_accel else None
            cmd = self._build(ffmpeg, plan, caps)
            rc, failed_at = self._run_passes(cmd)
            # Only the last pass encodes video; an earlier (sound-only) pass never uses the HW encoder.
            video_pass_failed = failed_at == len(cmd.passes) - 1
            if rc != 0 and cmd.is_hw and video_pass_failed and not self._cancel.is_set():
                key = errors.classify_ffmpeg_error(self.tail_text())
                if key not in (errors.DISK_FULL, errors.FILE_NOT_FOUND, errors.OUTPUT_DIR):
                    # HW encoder failed -> rerun the failed (video) pass once on the CPU encoder
                    self._emit_log(errors.HW_ENCODER_FAILED)
                    self._delete_partial()
                    cmd = self._build(ffmpeg, plan, None)
                    rc, _ = self._run_passes(cmd, start=failed_at)
            if self._cancel.is_set():
                self._finish_cancelled()
                return
            if rc == 0 and self.partial_path.exists():
                wrong = self._check_copy(plan)
                if self._cancel.is_set():
                    self._finish_cancelled()
                    return
                if wrong:
                    raw = "\n".join([self.tail_text(), *wrong])
                    self._delete_partial()
                    self._finish_failed(errors.MERGE_BAD_OUTPUT, raw)
                    return
                final = self._commit_output()
                self.progress.emit(100.0, "", "")
                self._set_status(STATUS_DONE)
                self._finish_done(str(final))
                return
            raw = self.tail_text()
            self._delete_partial()
            key = errors.classify_ffmpeg_error(raw)
            self._finish_failed(key, raw, **self._error_params(key, out_dir))
        finally:
            cv._release_output(self.output_path)  # noqa: SLF001
            self._remove_work_dir()

    def _build(self, ffmpeg: Path, plan: MergePlan, caps: HwCaps | None) -> MergeCommand:
        assert self.partial_path is not None and self.work_dir is not None
        try:
            cmd = build_merge_args(plan, ffmpeg=ffmpeg, output_path=self.partial_path, work_dir=self.work_dir,
                                   caps=caps)
        except CommandTooLongError as exc:
            raise MergeError(errors.MERGE_COMMAND_TOO_LONG, str(exc)) from exc
        for path, text in cmd.files:
            path.write_text(text, encoding="utf-8", newline="\n")
        self.used_encoder = cmd.encoder
        return cmd

    def _run_passes(self, cmd: MergeCommand, start: int = 0) -> tuple[int, int]:
        """Run ``cmd.passes[start:]``; returns (exit code, index of the last pass run)."""
        count = len(cmd.passes)
        base = sum(cmd.weights[:start]) * 100
        for i in range(start, count):
            weight = cmd.weights[i]
            first_of_two = count > 1 and i == 0
            self._set_status(STATUS_MERGING_AUDIO if first_of_two else STATUS_MERGING)

            def on_progress(pct: float, speed: str, eta: str, base: float = base, weight: float = weight,
                            show_eta: bool = not first_of_two) -> None:
                self._best_pct = max(self._best_pct, min(100.0, base + weight * pct))
                self.progress.emit(self._best_pct, speed, eta if show_eta else "")

            rc = cv.run_ffmpeg_in_job(self, list(cmd.passes[i]), cmd.durations[i], on_progress, self.PROGRESS_INTERVAL)
            if rc != 0 or self._cancel.is_set():
                return (rc if rc != 0 else 1), i
            base += weight * 100
        return 0, count - 1

    def _check_copy(self, plan: MergePlan) -> list[str]:
        """Read the partial file of a join made by copying (see :func:`copied_stream_errors`)."""
        if not plan.fast or plan.options.mode not in ("join_video", "join_audio"):
            return []
        assert self.partial_path is not None
        try:
            out = cv.probe_in_job(self, self.partial_path, count=True)
        except ConvertError as exc:
            if exc.key != errors.PROBE_FAILED:  # a busy disk or a missing ffprobe says nothing about the file: keep it
                self._emit_log(f"length of the joined file not checked: {exc.raw_log or exc.key}")
                return []
            return [f"cannot read the joined file: {exc.raw_log or exc.key}"]
        return copied_stream_errors(plan, out) if out is not None else []  # None = cancelled

    def _error_params(self, key: str, out_dir: Path) -> dict[str, Any]:
        if key == errors.OUTPUT_DIR:
            return {"path": str(out_dir)}
        if key == errors.FILE_NOT_FOUND:
            missing = next((i.path for i in self.options.inputs if not Path(i.path).exists()),
                           self.options.inputs[0].path)
            return {"path": str(missing)}
        if key == errors.PROBE_FAILED:
            return {"name": _name(self.options.inputs[0])}
        return {}

    def _commit_output(self) -> Path:
        """Rename the finished partial file to its final name (a free one if that got taken meanwhile)."""
        assert self.partial_path is not None and self.output_path is not None and self.plan is not None
        for _ in range(3):
            try:
                os.rename(self.partial_path, self.output_path)  # Windows: fails if the target exists
                return self.output_path
            except FileExistsError:
                old = self.output_path
                self.output_path = _reserve_merged(self.options, self.plan.ext)
                cv._release_output(old)  # noqa: SLF001
            except PermissionError:  # antivirus / indexer briefly holding the new file
                time.sleep(0.2)
        try:
            os.rename(self.partial_path, self.output_path)
        except OSError as exc:
            self._delete_partial()
            raise MergeError(errors.OUTPUT_DIR, str(exc), path=str(self.output_path.parent)) from exc
        return self.output_path

    # ---- temp files ------------------------------------------------------------------

    def _make_work_dir(self) -> None:
        assert self.work_dir is not None
        try:
            if self.work_dir.exists():
                shutil.rmtree(self.work_dir, ignore_errors=True)
            self.work_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise MergeError(errors.OUTPUT_DIR, str(exc), path=str(self.work_dir)) from exc

    def _remove_work_dir(self) -> None:
        if self.work_dir is not None and self.work_dir.exists():
            _remove_private_tmp(self.work_dir)

    def _delete_partial(self) -> None:
        """Remove ffmpeg's partial file. The final name is never touched (it is only created on success)."""
        if self.partial_path is not None and self.partial_path.exists():
            if _remove_with_retry(self.partial_path):
                self._emit_log(f"cleanup: removed {self.partial_path.name}")

    def _cleanup_after_cancel(self) -> None:
        """Remove the ``.mat-part`` file and the work dir."""
        self._delete_partial()
        self._remove_work_dir()


class MergeQueue(JobQueueBase):
    """Merge queue, separate from :class:`~mat.core.converter.ConvertQueue` (08-merge §2.3).

    ``max_parallel`` follows ``settings.max_parallel_converts``. ``caps``: HW capabilities shared by
    the UI (same object the Convert page hands to ``ConvertQueue.caps``).
    """

    def __init__(self, max_parallel: int = 1, parent: QObject | None = None, caps: HwCaps | None = None) -> None:
        super().__init__(max_parallel, parent)
        self.caps: HwCaps | None = caps

    def _create_job(self, job_id: str, options: MergeOptions, **kw: Any) -> MergeJob:
        return MergeJob(job_id, options, infos=kw.get("infos"), caps=self.caps)

    def add(self, options: MergeOptions, infos: Sequence[FileInfo] | None = None) -> str:  # type: ignore[override]
        return super().add(options, infos=infos)

    def retry(self, job_id: str) -> str:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return self.add(job.options, infos=getattr(job, "infos", None))

    def job(self, job_id: str) -> MergeJob | None:  # type: ignore[override]
        return self._jobs.get(job_id)  # type: ignore[return-value]


__all__ = [
    "AUDIO_FORMATS",
    "FPS_CHOICES",
    "FRAMES",
    "INPUT_LIMITS",
    "MODES",
    "MUSIC_LENGTHS",
    "MUX_LENGTHS",
    "TRANSITIONS",
    "VIDEO_FORMATS",
    "CommandTooLongError",
    "MergeCommand",
    "MergeError",
    "MergeInput",
    "MergeJob",
    "MergeOptions",
    "MergePlan",
    "MergeQueue",
    "Segment",
    "audio_duration",
    "build_merge_args",
    "concat_list_text",
    "concat_quote",
    "copied_stream_errors",
    "default_output_stem",
    "display_size",
    "estimate_memory_mb",
    "fmt_s",
    "fps_expr",
    "joined_duration",
    "max_clips_for",
    "merged_output_path",
    "output_title",
    "picture_end",
    "plan_merge",
    "sanitize_stem",
    "video_duration",
    "video_encode_args",
    "work_dir_for",
    "xfade_offsets",
]
