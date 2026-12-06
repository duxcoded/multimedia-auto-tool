"""The ``licenses`` folder shipped next to the exe (installer/licenses + scripts/gen_notices.py)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LICENSES = ROOT / "installer" / "licenses"
GPL3_SHA256 = "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986"  # gnu.org gpl-3.0.txt


@pytest.fixture(scope="module")
def gen_notices():
    spec = importlib.util.spec_from_file_location("gen_notices", ROOT / "scripts" / "gen_notices.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["gen_notices"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize(
    "name",
    ["LICENSE", "GPL-3.0.txt", "LGPL-3.0.txt", "yt-dlp-UNLICENSE.txt", "deno-MIT.txt", "THIRD-PARTY-NOTICES.md"],
)
def test_required_license_files_exist(name: str) -> None:
    assert (LICENSES / name).is_file()


def test_license_copy_matches_repo_license() -> None:
    assert (LICENSES / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()


def test_license_texts_look_right() -> None:
    assert hashlib.sha256((LICENSES / "GPL-3.0.txt").read_bytes()).hexdigest() == GPL3_SHA256
    lgpl = (LICENSES / "LGPL-3.0.txt").read_text("ascii")
    assert "GNU LESSER GENERAL PUBLIC LICENSE" in lgpl and "Version 3, 29 June 2007" in lgpl
    assert "This is free and unencumbered software released into the public domain." in (
        LICENSES / "yt-dlp-UNLICENSE.txt").read_text("ascii")
    deno = (LICENSES / "deno-MIT.txt").read_text("ascii")
    assert deno.startswith("MIT License") and "the Deno authors" in deno


def test_notices_reference_every_shipped_file_and_source() -> None:
    text = (LICENSES / "THIRD-PARTY-NOTICES.md").read_text("utf-8")
    for f in LICENSES.rglob("*"):
        if f.is_file() and f.name not in ("THIRD-PARTY-NOTICES.md", "LICENSE") and not f.name.startswith("packaging-"):
            assert f.name in text, f"{f.name} not mentioned in THIRD-PARTY-NOTICES.md"
    for link in ("https://github.com/FFmpeg/FFmpeg", "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/latest",
                 "https://github.com/yt-dlp/yt-dlp", "https://github.com/denoland/deno", "pyside-setup.git"):
        assert link in text


def test_stage_renders_versions_and_engine_table(gen_notices, tmp_path: Path) -> None:
    eng = tmp_path / "engines"
    eng.mkdir()
    (eng / "versions.json").write_text(json.dumps({
        "yt-dlp": {"tag": "2026.12.06"},
        "ffmpeg": {"tag": "latest", "release_name": "Latest Auto-Build (2026-12-05 12:43)"},
        "deno": {"tag": "v2.9.8"},
    }), encoding="utf-8")
    out = tmp_path / "licenses"
    (out / "stale").mkdir(parents=True)  # replaced, not merged
    assert gen_notices.stage(out, eng) == []
    assert not (out / "stale").exists()
    text = (out / "THIRD-PARTY-NOTICES.md").read_text("utf-8")
    assert "{{" not in text and "ENGINE-VERSIONS" not in text
    assert f"| {sys.version.split()[0]} |" in text
    assert "https://github.com/yt-dlp/yt-dlp/releases/tag/2026.12.06" in text
    assert "https://github.com/denoland/deno/releases/tag/v2.9.8" in text
    assert "Latest Auto-Build (2026-12-05 12:43)" in text
    assert (out / "python" / "requests-NOTICE.txt").is_file()


def test_stage_without_engines(gen_notices, tmp_path: Path) -> None:
    out = tmp_path / "licenses"
    assert gen_notices.stage(out, None) == []
    assert "versions unknown" in (out / "THIRD-PARTY-NOTICES.md").read_text("utf-8")


@pytest.mark.parametrize(
    ("version", "commit"),
    [("N-129547-gf9808ae2ce-20261205", "f9808ae2ce"), ("n7.1-12-gabc1234", "abc1234"), ("7.1", None)],
)
def test_ffmpeg_commit_regex(gen_notices, version: str, commit: str | None) -> None:
    m = gen_notices.FFMPEG_COMMIT.search(version)
    assert (m.group(1) if m else None) == commit
