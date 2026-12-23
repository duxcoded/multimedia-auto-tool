"""Pure UI logic of the Merge page (no widgets) - unit-tested in ``tests/test_merge_page.py``.

Option ids mirror ``core.merger`` and the ``merge_*`` settings.
Times on the page are typed and shown as ``m:ss.s`` (``1:05.5``); seconds are floats everywhere else.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MODES: tuple[str, ...] = ("music", "join_video", "join_audio", "mux")
LIST_MODES = frozenset({"join_video", "join_audio"})
SLOT_MODES = frozenset({"music", "mux"})
# Slot roles of the two-file modes, in MergeOptions.inputs order.
SLOTS: dict[str, tuple[str, str]] = {"music": ("video", "music"), "mux": ("picture", "sound")}
LIST_LIMITS: dict[str, int] = {"join_video": 50, "join_audio": 100}  # = merger.INPUT_LIMITS max

MUSIC_LENGTHS: tuple[str, ...] = ("video", "music", "shorter")
TRANSITIONS: tuple[str, ...] = ("none", "fade", "fadeblack", "slideleft")
TRANSITION_MS: tuple[int, ...] = (500, 750, 1000, 1250, 1500, 1750, 2000)
FRAMES: tuple[str, ...] = ("first", "largest", "2160", "1080", "720")
FPS_CHOICES: tuple[str, ...] = ("first", "24", "30", "60")
VIDEO_FORMATS: tuple[str, ...] = ("mp4_h264", "mp4_h265", "mkv", "keep")
AUDIO_FORMATS: tuple[str, ...] = ("auto", "keep", "mp3_320", "aac_256", "flac", "wav", "alac", "opus_160", "vorbis")
SAMPLE_RATES: tuple[str, ...] = ("keep", "44100", "48000", "96000", "192000")
BIT_DEPTHS: tuple[str, ...] = ("keep", "16", "24", "32")
MUX_LENGTHS: tuple[str, ...] = ("video", "shorter")
FADE_SECONDS: tuple[int, ...] = tuple(range(0, 11))  # 0 = off
CROSSFADE_SECONDS: tuple[int, ...] = tuple(range(0, 11))  # 0 = butt joint
GAP_SECONDS: tuple[int, ...] = tuple(range(0, 11))
VOLUME_STEP = 5
OFFSET_RANGE = (-10.0, 10.0)
OFFSET_STEP = 0.05
MIN_SEGMENT_S = 0.5

# Video format -> codec family of the hardware encoder (HwCaps.encoder_for); "keep" never encodes.
HW_CODEC: dict[str, str | None] = {"mp4_h264": "h264", "mkv": "h264", "mp4_h265": "hevc", "keep": None}

# Codec names shown in the file rows (anything else is upper-cased).
_CODEC_NAMES = {
    "h264": "H.264", "hevc": "H.265", "av1": "AV1", "vp9": "VP9", "vp8": "VP8", "mpeg4": "MPEG-4",
    "aac": "AAC", "mp3": "MP3", "opus": "Opus", "vorbis": "Vorbis", "flac": "FLAC", "alac": "ALAC",
    "pcm_s16le": "PCM", "pcm_s24le": "PCM", "pcm_s32le": "PCM", "pcm_f32le": "PCM", "pcm_s24be": "PCM",
    "wmav2": "WMA", "ac3": "AC-3", "eac3": "E-AC-3",
}


# ---- time -------------------------------------------------------------------------------

def format_clock(seconds: float | None) -> str:
    """``65.46`` -> ``"1:05.5"``, ``3723`` -> ``"1:02:03.0"``; ``None`` -> ``""``. Rounded to 0.1 s."""
    if seconds is None or seconds < 0 or math.isnan(seconds):
        return ""
    tenths = int(math.floor(float(seconds) * 10 + 0.5))
    whole, frac = divmod(tenths, 10)
    h, rem = divmod(whole, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}.{frac}" if h else f"{m}:{s:02d}.{frac}"


def format_total(seconds: float | None) -> str:
    """Output length for the summary line: ``"3:25"``, ``"1:02:05"`` (nearest whole second, halves up:
    20.5 -> ``"0:21"``; ``—`` if unknown)."""
    if seconds is None or seconds < 0 or math.isnan(seconds):
        return "—"
    s = int(math.floor(float(seconds) + 0.5))  # not round(): banker's rounding gives 20.5 -> 20
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def parse_clock(text: str) -> float | None:
    """``"90"``, ``"1:30"``, ``"1:30.5"``, ``"1:30,5"``, ``"0:01:30.5"`` -> seconds; empty -> ``None``.

    Raises ``ValueError`` for anything else (negative numbers, letters, more than 3 parts).
    """
    text = (text or "").strip().replace(",", ".")
    if not text:
        return None
    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError(text)
    total = 0.0
    for i, part in enumerate(parts):
        part = part.strip()
        if not part or part.startswith(("+", "-")):
            raise ValueError(text)
        value = float(part)
        if math.isnan(value) or math.isinf(value) or value < 0:
            raise ValueError(text)
        if i < len(parts) - 1 and value != int(value):  # only the seconds may have decimals
            raise ValueError(text)
        total = total * 60 + value
    return total


def clock_or_error(text: str) -> tuple[float | None, bool]:
    """``(seconds, ok)``: never raises; invalid text -> ``(None, False)``."""
    try:
        return parse_clock(text), True
    except ValueError:
        return None, False


# ---- file rows ---------------------------------------------------------------------------

def codec_name(codec: str | None) -> str:
    if not codec:
        return ""
    return _CODEC_NAMES.get(codec.lower(), codec.upper() if len(codec) <= 5 else codec)


def media_duration(info: Any) -> float | None:
    """Length used for trims: the video stream for video files, the audio stream otherwise, then the file."""
    if info is None or info is False:
        return None
    video = getattr(info, "video", None)
    audio = getattr(info, "audio", None)
    for stream in (video, audio):
        d = getattr(stream, "duration", None) if stream is not None else None
        if isinstance(d, (int, float)) and d > 0:
            late = getattr(stream, "start", 0.0) - getattr(info, "start_time", 0.0) if stream is video else 0.0
            return float(d) + max(0.0, late)  # like merger.picture_end
    d = getattr(info, "duration", None)
    if not isinstance(d, (int, float)):
        return None
    d -= getattr(info, "start_time", 0.0) if "matroska" in getattr(info, "format_name", "") else 0.0
    return float(d) if d > 0 else None


def media_summary(info: Any, channels_text: str = "{n} ch") -> str:
    """Short technical line: ``"H.264 1920×1080 · 30 fps · AAC"`` or ``"FLAC · 96 kHz · 24-bit · 2 ch"``."""
    if not info:
        return ""
    video = getattr(info, "video", None)
    audio = getattr(info, "audio", None)
    parts: list[str] = []
    if video is not None:
        head = codec_name(getattr(video, "codec", ""))
        w, h = getattr(video, "width", None), getattr(video, "height", None)
        rotation = getattr(video, "rotation", 0) or 0
        if w and h:
            if rotation in (90, 270):
                w, h = h, w
            head = f"{head} {w}×{h}".strip()
        parts.append(head)
        fps = getattr(video, "fps", None)
        if fps:
            parts.append(f"{float(fps):g} fps")
        if audio is not None:
            parts.append(codec_name(getattr(audio, "codec", "")))
    elif audio is not None:
        parts.append(codec_name(getattr(audio, "codec", "")))
        sr = getattr(audio, "sample_rate", None)
        if sr:
            parts.append(f"{int(sr) / 1000:g} kHz")
        bd = getattr(audio, "bit_depth", None)
        if bd and codec_name(getattr(audio, "codec", "")) in ("FLAC", "ALAC", "PCM"):
            parts.append(f"{bd}-bit")
        ch = getattr(audio, "channels", None)
        if ch:
            parts.append(channels_text.format(n=ch))
    return " · ".join(p for p in parts if p)


def has_picture(info: Any) -> bool:
    return bool(info) and getattr(info, "video", None) is not None


def has_sound(info: Any) -> bool:
    return bool(info) and getattr(info, "audio", None) is not None


def has_any_picture_stream(info: Any) -> bool:
    """Video stream or cover art: worth extracting a thumbnail."""
    if not info:
        return False
    if getattr(info, "video", None) is not None:
        return True
    return any(getattr(s, "kind", "") == "video" for s in getattr(info, "streams", None) or [])


def thumbnail_time(info: Any) -> float:
    """Where to grab the row thumbnail: 10 % into the video (max 5 s), 0 for cover art."""
    if getattr(info, "video", None) is None:
        return 0.0
    d = media_duration(info) or 0.0
    return round(min(5.0, d * 0.1), 2)


# ---- durations (fallback when no plan is available) ----------------------------------------

@dataclass(frozen=True)
class Item:
    """One list row: probed info (None = probing / failed) and the trims typed on the row."""

    info: Any
    trim_start: float | None = None
    trim_end: float | None = None

    @property
    def used(self) -> float | None:
        d = media_duration(self.info)
        if d is None:
            return None
        end = self.trim_end if self.trim_end is not None else d
        start = self.trim_start or 0.0
        return max(0.0, min(end, d) - start)


def joined_length(items: Sequence[Item], overlap: float = 0.0, gap: float = 0.0) -> float | None:
    """``sum(D) - (n-1)*overlap + (n-1)*gap``; ``None`` while a length is unknown."""
    lengths = [it.used for it in items]
    if not lengths or any(v is None for v in lengths):
        return None
    n = len(lengths)
    return max(0.0, sum(lengths) - (n - 1) * overlap + (n - 1) * gap)  # type: ignore[arg-type]


# ---- choices -------------------------------------------------------------------------------

def snap(value: int, choices: Sequence[int]) -> int:
    """Nearest allowed value (stored settings may hold any number in range)."""
    return min(choices, key=lambda c: (abs(c - value), c))


def allowed_sample_rates(audio_format: str) -> tuple[str, ...]:
    """Sample rates each format accepts (same table as the Convert page); auto/keep accept all."""
    from mat.ui.convert_logic import ALLOWED_SAMPLE_RATES

    return ALLOWED_SAMPLE_RATES.get(audio_format, SAMPLE_RATES)


def allowed_bit_depths(audio_format: str) -> tuple[str, ...] | None:
    """Bit depths for lossless formats; ``None`` = the option does not apply."""
    from mat.ui.convert_logic import ALLOWED_BIT_DEPTHS

    if audio_format == "auto":
        return ("keep", "16", "24")
    return ALLOWED_BIT_DEPTHS.get(audio_format)


def output_kind(mode: str) -> str:
    """JobRow placeholder icon: ``audio`` for joined songs, ``video`` otherwise."""
    return "audio" if mode == "join_audio" else "video"


def first_stem(path: str | Path | None) -> str:
    return Path(path).stem if path else ""


def reason_keys(reasons: Sequence[str]) -> list[str]:
    """``merge.reason.*`` keys, unique and in order (core may repeat one for several clips)."""
    seen: list[str] = []
    for r in reasons:
        key = r if r.startswith("merge.reason.") else f"merge.reason.{r}"
        if key not in seen:
            seen.append(key)
    return seen


# Shared error keys whose text names another feature -> the merge wording (job row, toast, log dialog).
MERGE_ERROR_KEYS: dict[str, str] = {"error.ffmpeg_failed": "error.merge_ffmpeg_failed"}


def merge_error_key(key: str | None) -> str:
    """The key to show for a failed merge job (``error.ffmpeg_failed`` says "Conversion failed")."""
    key = key or "error.generic"
    return MERGE_ERROR_KEYS.get(key, key)


SOFT_ERRORS = frozenset({"error.merge_too_few"})  # "add more files" - shown as a hint, not in red
