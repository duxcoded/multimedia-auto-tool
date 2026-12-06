from pathlib import Path

import pytest

from mat.core import engines, paths


@pytest.mark.parametrize(
    ("name", "output", "expected"),
    [
        ("yt-dlp", "2026.12.06\n", "2026.12.06"),
        ("ffmpeg", "ffmpeg version N-123456-gabcdef1234-20261205 Copyright (c) 2000-2026\nbuilt with gcc", "N-123456-gabcdef1234-20261205"),
        ("ffprobe", "ffprobe version 7.1.1-full_build Copyright", "7.1.1-full_build"),
        ("deno", "deno 2.9.8 (stable, release, x86_64-pc-windows-msvc)\nv8 14.0\ntypescript 5.9", "2.9.8"),
        ("deno", "", None),
    ],
)
def test_parse_version_output(name: str, output: str, expected: str | None) -> None:
    assert engines.parse_version_output(name, output) == expected


def test_missing_when_bin_dir_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "dev_engines_dir", lambda: None)
    assert engines.missing() == list(engines.ENGINES)
    assert engines.find("ffmpeg") is None
    with pytest.raises(engines.EngineMissingError):
        engines.require("ffmpeg")


def test_find_prefers_bin_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = tmp_path / "data" / "bin"
    bin_dir.mkdir(parents=True)
    exe = bin_dir / engines.exe_name("yt-dlp")
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(paths, "dev_engines_dir", lambda: None)
    assert engines.find("yt-dlp") == exe
    assert "yt-dlp" not in engines.missing()


def test_unknown_engine_rejected() -> None:
    with pytest.raises(ValueError):
        engines.find("vlc")


def test_bootstrap_from_bundle_copies_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = tmp_path / "bundle" / "engines"
    bundle.mkdir(parents=True)
    (bundle / engines.exe_name("deno")).write_bytes(b"deno")
    monkeypatch.setattr(paths, "resource", lambda rel: tmp_path / "bundle" / rel)
    assert engines.bootstrap_from_bundle() == ["deno"]
    assert (paths.bin_dir() / engines.exe_name("deno")).read_bytes() == b"deno"
    assert engines.bootstrap_from_bundle() == []  # already present


def test_popen_kwargs_hide_window() -> None:
    kw = engines.popen_kwargs()
    import sys

    if sys.platform == "win32":
        import subprocess

        assert kw["creationflags"] & subprocess.CREATE_NO_WINDOW
