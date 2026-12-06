"""Pure UI decision logic for the Convert page (no Qt) - unit-tested.

Preset ids mirror ``core.converter.PRESETS`` / ``ConvertOptions`` (01-architecture section 4).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

VIDEO_PRESETS: tuple[str, ...] = ("mp4_h264", "mp4_h265", "mkv", "webm_vp9", "av1", "gif")
AUDIO_PRESETS: tuple[str, ...] = ("mp3_320", "aac_256", "flac", "wav", "alac", "opus_160", "vorbis")
RESOLUTIONS: tuple[str, ...] = ("keep", "2160", "1440", "1080", "720", "480")
FPS_VALUES: tuple[str, ...] = ("keep", "24", "30", "60")
SAMPLE_RATES: tuple[str, ...] = ("keep", "44100", "48000", "96000", "192000")
BIT_DEPTHS: tuple[str, ...] = ("keep", "16", "24", "32")

LOSSLESS_PRESETS = frozenset({"flac", "wav", "alac"})
LOSSY_AUDIO_CODECS = frozenset({"mp3", "aac", "opus", "vorbis", "wmav2", "wmav1", "ac3", "eac3", "mp2", "dts"})

# What each audio encoder accepts (others are greyed out in the combos).
ALLOWED_SAMPLE_RATES: dict[str, tuple[str, ...]] = {
    "mp3_320": ("keep", "44100", "48000"),
    "aac_256": ("keep", "44100", "48000", "96000"),
    "opus_160": ("keep", "48000"),
    "vorbis": ("keep", "44100", "48000", "96000"),
    "flac": SAMPLE_RATES,
    "wav": SAMPLE_RATES,
    "alac": SAMPLE_RATES,
}
ALLOWED_BIT_DEPTHS: dict[str, tuple[str, ...]] = {
    "flac": ("keep", "16", "24"),
    "alac": ("keep", "16", "24"),
    "wav": BIT_DEPTHS,
}

# Video preset -> codec family used to look up a hardware encoder (HwCaps.encoder_for)
HW_CODEC: dict[str, str | None] = {
    "mp4_h264": "h264", "mkv": "h264", "mp4_h265": "hevc", "av1": "av1", "webm_vp9": None, "gif": None,
}

HW_VENDORS = (("nvenc", "NVIDIA NVENC"), ("qsv", "Intel Quick Sync"), ("amf", "AMD AMF"))
HW_CODEC_NAMES = (("h264", "H.264"), ("hevc", "HEVC"), ("av1", "AV1"))

MEDIA_EXTENSIONS = frozenset({
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".wmv", ".m4v", ".mpg", ".mpeg", ".ts", ".m2ts", ".3gp",
    ".ogv", ".gif", ".mp3", ".m4a", ".aac", ".flac", ".wav", ".alac", ".opus", ".ogg", ".oga", ".wma", ".aiff",
    ".aif", ".ape", ".wv", ".dsf", ".ac3", ".mka",
})


@dataclass(frozen=True)
class SourceAudio:
    """What the audio badges need to know about one source file."""

    codec: str | None
    sample_rate: int | None
    bit_depth: int | None

    @property
    def lossy(self) -> bool:
        return bool(self.codec) and self.codec.lower() in LOSSY_AUDIO_CODECS

    @classmethod
    def from_info(cls, info: Any) -> "SourceAudio":
        """Build from a ``core.converter.FileInfo`` (duck-typed; tolerant to missing attrs)."""
        audio = getattr(info, "audio", None)
        codec = getattr(audio, "codec", None) if audio is not None else None
        sr = getattr(audio, "sample_rate", None) if audio is not None else getattr(info, "sample_rate", None)
        bd = getattr(audio, "bit_depth", None) if audio is not None else getattr(info, "bit_depth", None)
        if codec is None and not getattr(info, "has_video", False):
            codec = getattr(info, "codec", None)
        return cls(codec, _int_or_none(sr), _int_or_none(bd))


def _int_or_none(v: Any) -> int | None:
    try:
        return int(v) if v else None
    except (TypeError, ValueError):
        return None


def effective_audio(sample_rate: str, bit_depth: str, sources: Sequence[SourceAudio]) -> tuple[int | None, int | None]:
    """Resolve ``keep`` against the sources (lowest common value; ``None`` if unknown)."""
    if sample_rate != "keep":
        sr: int | None = int(sample_rate)
    else:
        rates = [s.sample_rate for s in sources]
        sr = min(rates) if rates and all(rates) else None  # type: ignore[type-var]
    if bit_depth != "keep":
        bd: int | None = int(bit_depth)
    else:
        depths = [s.bit_depth for s in sources]
        bd = min(depths) if depths and all(depths) else None  # type: ignore[type-var]
    return sr, bd


def audio_badges(preset: str, sample_rate: str, bit_depth: str, sources: Sequence[SourceAudio] = ()) -> tuple[bool, bool]:
    """``(lossless, hi_res)``. Hi-Res = lossless output with >= 24-bit and >= 48 kHz."""
    lossless = preset in LOSSLESS_PRESETS
    if not lossless:
        return False, False
    sr, bd = effective_audio(sample_rate, bit_depth, sources)
    hi_res = sr is not None and bd is not None and sr >= 48000 and bd >= 24
    return True, hi_res


def upsample_warning(preset: str, sample_rate: str, bit_depth: str, sources: Iterable[SourceAudio]) -> str | None:
    """Codec name of a lossy source that the chosen output would "upsample", else ``None``.

    Triggers when a lossy source is converted to a lossless preset, or to a higher sample
    rate than it has, or to a bit depth above 16.
    """
    for src in sources:
        if not src.lossy:
            continue
        if preset in LOSSLESS_PRESETS:
            return src.codec
        if sample_rate != "keep" and src.sample_rate and int(sample_rate) > src.sample_rate:
            return src.codec
        if bit_depth not in ("keep", "16"):
            return src.codec
    return None


def hw_summary(caps: Any) -> str:
    """``"NVIDIA NVENC (H.264, HEVC, AV1)"``; empty string when nothing usable."""
    if caps is None:
        return ""
    parts = []
    for vendor, label in HW_VENDORS:
        codecs = [name for codec, name in HW_CODEC_NAMES if getattr(caps, f"{codec}_{vendor}", False)]
        if codecs:
            parts.append(f"{label} ({', '.join(codecs)})")
    return "; ".join(parts)


def hw_encoder_for(caps: Any, preset: str) -> str | None:
    codec = HW_CODEC.get(preset)
    if caps is None or codec is None:
        return None
    fn = getattr(caps, "encoder_for", None)
    if callable(fn):
        try:
            return fn(codec)
        except Exception:  # noqa: BLE001
            return None
    for vendor, _label in HW_VENDORS:
        if getattr(caps, f"{codec}_{vendor}", False):
            return f"{codec}_{vendor}"
    return None


def is_media_file(name: str) -> bool:
    dot = name.rfind(".")
    return dot >= 0 and name[dot:].lower() in MEDIA_EXTENSIONS
