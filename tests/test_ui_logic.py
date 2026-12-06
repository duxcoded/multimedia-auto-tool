"""Pure UI helpers: formatting, URL splitting, convert badges / warnings (no widgets)."""

from __future__ import annotations

import pytest

from mat.core import i18n
from mat.ui import convert_logic as logic
from mat.ui.convert_logic import SourceAudio
from mat.ui.download_page import looks_like_url, split_urls
from mat.ui.widgets.common import format_date, format_duration, format_size, parse_timecode


@pytest.fixture(autouse=True)
def _english() -> None:
    i18n.translator().load("en")


def test_format_date_per_language() -> None:
    assert format_date("2026-12-03", "vi") == "03/12/2026"
    assert format_date("2026-12-03", "en") == "Dec 3, 2026"


@pytest.mark.parametrize(("seconds", "text"), [(None, "—"), (5, "0:05"), (634, "10:34"), (3725, "1:02:05")])
def test_format_duration(seconds: float | None, text: str) -> None:
    assert format_duration(seconds) == text


def test_format_size() -> None:
    assert format_size(None) == "—"
    assert format_size(512) == "512 B"
    assert format_size(107 * 1024 * 1024) == "107 MB"
    assert format_size(1.2 * 1024**3) == "1.2 GB"


@pytest.mark.parametrize(("text", "value"), [("", None), ("90", 90.0), ("1:30", 90.0), ("01:02:03", 3723.0),
                                             ("1:30.5", 90.5)])
def test_parse_timecode(text: str, value: float | None) -> None:
    assert parse_timecode(text) == value


def test_parse_timecode_rejects_garbage() -> None:
    with pytest.raises(ValueError):
        parse_timecode("abc")


def test_split_urls_dedupes_and_ignores_blank_lines() -> None:
    text = " https://youtu.be/a \n\nhttps://youtu.be/a\nhttps://x.com/u/status/1 https://vimeo.com/2\n"
    assert split_urls(text) == ["https://youtu.be/a", "https://x.com/u/status/1", "https://vimeo.com/2"]
    assert looks_like_url("https://www.facebook.com/reel/123")
    assert not looks_like_url("not a url")


FLAC_24_96 = SourceAudio("flac", 96000, 24)
MP3_44 = SourceAudio("mp3", 44100, None)


def test_hi_res_badge_requires_lossless_24bit_48k() -> None:
    assert logic.audio_badges("flac", "96000", "24", [FLAC_24_96]) == (True, True)
    assert logic.audio_badges("flac", "keep", "keep", [FLAC_24_96]) == (True, True)
    assert logic.audio_badges("flac", "44100", "16", [FLAC_24_96]) == (True, False)
    assert logic.audio_badges("mp3_320", "keep", "keep", [FLAC_24_96]) == (False, False)
    assert logic.audio_badges("wav", "48000", "24", [MP3_44]) == (True, True)


def test_upsample_warning_for_lossy_sources() -> None:
    assert logic.upsample_warning("flac", "96000", "24", [MP3_44]) == "mp3"
    assert logic.upsample_warning("flac", "keep", "keep", [MP3_44]) == "mp3"  # lossy -> lossless gains nothing
    assert logic.upsample_warning("mp3_320", "keep", "keep", [MP3_44]) is None
    assert logic.upsample_warning("flac", "96000", "24", [FLAC_24_96]) is None


def test_allowed_options_per_codec() -> None:
    assert "96000" not in logic.ALLOWED_SAMPLE_RATES["mp3_320"]
    assert "32" not in logic.ALLOWED_BIT_DEPTHS["flac"]
    assert "32" in logic.ALLOWED_BIT_DEPTHS["wav"]


def test_hw_summary_and_encoder() -> None:
    from fakes.fake_core import HwCaps

    caps = HwCaps(h264_nvenc=True, hevc_nvenc=True, av1_nvenc=True)
    assert logic.hw_summary(caps) == "NVIDIA NVENC (H.264, HEVC, AV1)"
    assert logic.hw_encoder_for(caps, "mp4_h265") == "hevc_nvenc"
    assert logic.hw_encoder_for(HwCaps(), "mp4_h264") is None
    assert logic.hw_encoder_for(caps, "webm_vp9") is None  # VP9 never uses a GPU encoder


def test_is_media_file() -> None:
    assert logic.is_media_file("a.MKV") and logic.is_media_file("b.flac")
    assert not logic.is_media_file("notes.txt")
