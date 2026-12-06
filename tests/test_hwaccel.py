"""Tests for mat.core.hwaccel."""

from __future__ import annotations

from pathlib import Path

import pytest

from mat.core import engines, hwaccel, settings
from mat.core.hwaccel import HwCaps

FIX = Path(__file__).parent / "fixtures"


def test_parse_encoders_fixture() -> None:
    names = hwaccel.parse_encoders((FIX / "ffmpeg_encoders.txt").read_text("utf-8"))
    for n in ("libx264", "libx265", "libsvtav1", "libvpx-vp9", "flac", "alac", "libmp3lame", "h264_nvenc", "hevc_qsv"):
        assert n in names
    assert "------" not in names and "V....." not in names


def test_parse_encoders_ignores_header() -> None:
    text = "Encoders:\n V..... = Video\n A..... = Audio\n ------\n V....D h264_nvenc  NVIDIA\n A....D aac  AAC\n"
    assert hwaccel.parse_encoders(text) == {"h264_nvenc", "aac"}


def test_encoder_priority() -> None:
    caps = HwCaps(h264_qsv=True, h264_amf=True, hevc_amf=True, av1_nvenc=True)
    assert caps.encoder_for("h264") == "h264_qsv"
    assert caps.encoder_for("hevc") == "hevc_amf"
    assert caps.encoder_for("av1") == "av1_nvenc"
    assert HwCaps(h264_nvenc=True, h264_qsv=True).encoder_for("h264") == "h264_nvenc"
    assert HwCaps().encoder_for("h264") is None and not HwCaps().any()
    assert caps.any() and caps.encoders() == ["av1_nvenc", "h264_qsv", "h264_amf", "hevc_amf"]


def test_roundtrip_dict() -> None:
    caps = HwCaps(hevc_qsv=True, ffmpeg_version="N-1", detected_at="2026-12-06T00:00:00+00:00")
    assert HwCaps.from_dict(caps.to_dict()) == caps
    assert HwCaps.from_dict({"bogus": 1, "h264_nvenc": 1, "ffmpeg_version": 5}) == HwCaps(h264_nvenc=True)


def test_test_args() -> None:
    a = hwaccel.test_args(Path("ff.exe"), "h264_nvenc")
    assert a[0] == "ff.exe" and "color=c=black:s=256x256:d=0.1" in a
    assert a[a.index("-c:v") + 1] == "h264_nvenc" and a[-3:] == ["-f", "null", "-"]
    assert a[a.index("-frames:v") + 1] == "1"


def test_detect_tests_only_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    tested: list[str] = []
    monkeypatch.setattr(hwaccel, "list_encoders", lambda ff: {"libx264", "h264_nvenc", "hevc_qsv", "av1_amf"})
    monkeypatch.setattr(hwaccel, "test_encoder", lambda ff, n, t=20: tested.append(n) or n != "av1_amf")
    monkeypatch.setattr(engines, "version", lambda name, path=None, use_cache=True: "N-42")
    caps = hwaccel.detect(Path("ff.exe"))
    assert sorted(tested) == ["av1_amf", "h264_nvenc", "hevc_qsv"]
    assert caps.h264_nvenc and caps.hevc_qsv and not caps.av1_amf and caps.ffmpeg_version == "N-42"
    assert caps.detected_at


def test_cached_invalidates_on_ffmpeg_change(monkeypatch: pytest.MonkeyPatch) -> None:
    s = settings.Settings(hw_caps_cache=HwCaps(hevc_nvenc=True, ffmpeg_version="N-1").to_dict())
    monkeypatch.setattr(engines, "version", lambda name, path=None, use_cache=True: "N-1")
    assert hwaccel.cached(s) == HwCaps(hevc_nvenc=True, ffmpeg_version="N-1")
    monkeypatch.setattr(engines, "version", lambda name, path=None, use_cache=True: "N-2")
    assert hwaccel.cached(s) is None
    assert hwaccel.cached(settings.Settings()) is None


def test_detect_and_cache_saves(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(hwaccel, "detect", lambda ffmpeg=None, timeout=10: HwCaps(h264_qsv=True, ffmpeg_version="N-9"))
    s = settings.Settings()
    caps = hwaccel.detect_and_cache(s)
    assert caps.h264_qsv and s.hw_caps_cache["h264_qsv"] is True
    assert settings.load().hw_caps_cache["ffmpeg_version"] == "N-9"


@pytest.mark.skipif(engines.find("ffmpeg") is None, reason="ffmpeg not available")
def test_software_encoder_probe_real() -> None:
    ff = engines.find("ffmpeg")
    assert ff is not None
    assert hwaccel.test_encoder(ff, "libx264", timeout=30)
    assert not hwaccel.test_encoder(ff, "definitely_not_an_encoder", timeout=30)


# =============================================================================
# Review round 1 regressions (#8: no settings writes from worker threads; safe save)
# =============================================================================


def test_r1_worker_emits_caps_without_saving(monkeypatch: pytest.MonkeyPatch) -> None:
    from mat.core import paths

    monkeypatch.setattr(hwaccel, "detect", lambda ffmpeg=None, timeout=10: HwCaps(hevc_nvenc=True))
    monkeypatch.setattr(settings, "save", lambda *a, **k: pytest.fail("worker must not save settings"))
    s = settings.Settings()
    got: list = []
    w = hwaccel.HwDetectWorker(settings=s)
    w.finished.connect(got.append)
    w.run()
    assert got == [HwCaps(hevc_nvenc=True)]
    assert s.hw_caps_cache == {} and not paths.settings_file().exists()


def test_r1_store_caps_on_gui_thread() -> None:
    s = settings.Settings()
    assert hwaccel.store_caps(s, HwCaps(h264_amf=True, ffmpeg_version="N-7"))
    assert settings.load().hw_caps_cache["h264_amf"] is True


def test_r1_concurrent_saves_are_safe(tmp_path: Path) -> None:
    import threading

    target = tmp_path / "settings.json"
    errors: list[BaseException] = []

    def writer(i: int) -> None:
        try:
            for _ in range(20):
                assert settings.save(settings.Settings(subtitle_langs=f"t{i}"), target)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert settings.load(target).subtitle_langs.startswith("t")
    assert [p.name for p in tmp_path.iterdir()] == ["settings.json"]  # no stray .tmp files


def test_r1_save_retries_locked_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    real = os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError(13, "locked")
        return real(src, dst)

    monkeypatch.setattr(settings.os, "replace", flaky)
    monkeypatch.setattr(settings, "REPLACE_DELAY", 0.001)
    target = tmp_path / "settings.json"
    assert settings.save(settings.Settings(theme="dark"), target)
    assert calls["n"] == 3 and settings.load(target).theme == "dark"
    tmp_names = [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert tmp_names == []


def test_r1_save_unique_tmp_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    real = settings.os.replace

    def spy(src, dst):
        seen.append(Path(src).name)
        return real(src, dst)

    monkeypatch.setattr(settings.os, "replace", spy)
    target = tmp_path / "settings.json"
    settings.save(settings.Settings(), target)
    settings.save(settings.Settings(), target)
    assert len(set(seen)) == 2
    assert all(n.startswith(f"settings.json.{__import__('os').getpid()}.") and n.endswith(".tmp") for n in seen)


# =============================================================================
# Round 2: no ffmpeg noise on the console; Convert quality setting
# =============================================================================


def test_r2_test_args_are_quiet() -> None:
    a = hwaccel.test_args(Path(r"C:\e\ffmpeg.exe"), "h264_nvenc")
    assert a[1:4] == ["-hide_banner", "-loglevel", "error"]


@pytest.mark.skipif(engines.find("ffmpeg") is None, reason="ffmpeg not fetched")
def test_r2_failing_encoder_prints_nothing(capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture) -> None:
    """A missing GPU must not leak "Error while opening encoder" to the console (fd 1/2) or INFO logs."""
    import logging

    ff = engines.find("ffmpeg")
    with caplog.at_level(logging.INFO, logger=hwaccel.log.name):
        ok = hwaccel.test_encoder(ff, "no_such_encoder_xyz")
    out, err = capfd.readouterr()
    assert ok is False
    assert out == "" and err == ""
    info = [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO]
    assert info and not any("Error" in m or "Unknown encoder" in m for m in info)


def test_r2_convert_quality_setting(tmp_path: Path) -> None:
    from mat.core import converter as cv

    s = settings.Settings()
    assert s.convert_quality == cv.DEFAULT_QUALITY == 50
    target = tmp_path / "settings.json"
    settings.save(settings.Settings(convert_quality=80), target)
    assert settings.load(target).convert_quality == 80
    assert settings.Settings.from_dict({"convert_quality": 250}).convert_quality == 100
    assert settings.Settings.from_dict({"convert_quality": -5}).convert_quality == 0
    assert settings.Settings.from_dict({"convert_quality": "high"}).convert_quality == 50


def test_r2_default_quality_gives_preset_default_crf() -> None:
    from mat.core import converter as cv

    for pid, p in cv.PRESETS.items():
        if p.kind == "video" and p.default_crf is not None:
            assert cv.crf_for_quality(pid, cv.DEFAULT_QUALITY) == p.default_crf, pid
