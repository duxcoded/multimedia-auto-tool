"""scripts/make_portable_zip.py: portable zip entry names must use "/" (ZIP APPNOTE 4.4.17)."""

from __future__ import annotations

import importlib.util
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def mpz():
    spec = importlib.util.spec_from_file_location("make_portable_zip", ROOT / "scripts" / "make_portable_zip.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "Multimedia Auto Tool"
    for rel in ("MultimediaAutoTool.exe", "portable.txt", "engines/ffmpeg.exe", "licenses/python/requests-NOTICE.txt",
                "_internal/PySide6/plugins/platforms/qwindows.dll"):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(rel.encode() * 50)
    return root


def test_zip_uses_forward_slashes_and_one_top_folder(mpz, tmp_path: Path) -> None:
    root = _tree(tmp_path)
    dest = tmp_path / "out" / "p.zip"
    assert mpz.make_zip(root, dest) == 5
    with zipfile.ZipFile(dest) as zf:
        raw = [i.orig_filename for i in zf.infolist()]
        assert zf.read("Multimedia Auto Tool/engines/ffmpeg.exe") == b"engines/ffmpeg.exe" * 50
        assert all(i.compress_type == zipfile.ZIP_DEFLATED for i in zf.infolist())
    assert all("\\" not in n for n in raw)
    assert "Multimedia Auto Tool/_internal/PySide6/plugins/platforms/qwindows.dll" in raw
    assert mpz.check_zip(dest, ["portable.txt", "engines/ffmpeg.exe"]) == []
    assert not (tmp_path / "out" / "p.zip.part").exists()


def test_check_zip_reports_missing_required(mpz, tmp_path: Path) -> None:
    root = _tree(tmp_path)
    dest = tmp_path / "p.zip"
    mpz.make_zip(root, dest)
    assert mpz.check_zip(dest, ["engines/deno.exe"]) == ["missing Multimedia Auto Tool/engines/deno.exe"]


def test_check_zip_detects_backslash_names(mpz, tmp_path: Path) -> None:
    """What Windows PowerShell 5.1 Compress-Archive / ZipFile.CreateFromDirectory produce."""
    dest = tmp_path / "bad.zip"
    with zipfile.ZipFile(dest, "w") as zf:
        zi = zipfile.ZipInfo("x")
        zi.filename = "Multimedia Auto Tool" + chr(92) + "portable.txt"  # chr(92) = backslash; set after __init__ (which normalises os.sep)
        zf.writestr(zi, b"p")
    problems = mpz.check_zip(dest, [])
    assert problems and problems[0].startswith("entry with backslash")


def test_main_exit_codes(mpz, tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert mpz.main([str(root), str(tmp_path / "ok.zip"), "--require", "portable.txt"]) == 0
    assert mpz.main([str(root), str(tmp_path / "bad.zip"), "--require", "nope.txt"]) == 1
    assert mpz.main([str(tmp_path / "missing"), str(tmp_path / "x.zip")]) == 1
