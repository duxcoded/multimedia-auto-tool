import importlib
import re
import subprocess
import sys
from pathlib import Path

from mat.core import version

ROOT = Path(__file__).resolve().parents[1]
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def test_version_files_are_single_source_of_truth() -> None:
    file_version = (ROOT / "VERSION").read_text("utf-8").strip()
    file_date = (ROOT / "RELEASE_DATE").read_text("utf-8").strip()
    assert SEMVER.match(file_version)
    assert re.match(r"^\d{4}-\d{2}-\d{2}$", file_date)
    assert version.app_version() == file_version
    assert version.release_date() == file_date


def test_spec_values() -> None:
    assert version.app_version() == "1.0.0"
    assert version.release_date() == "2026-12-03"


def test_package_dunder_version() -> None:
    import mat

    assert mat.__version__ == version.app_version()


def test_gen_version_script(tmp_path: Path) -> None:
    out = tmp_path / "_version.py"
    subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "gen_version.py"), "--output", str(out)],
        check=True,
        capture_output=True,
    )
    text = out.read_text("utf-8")
    assert f'__version__ = "{version.app_version()}"' in text
    assert f'__release_date__ = "{version.release_date()}"' in text
    assert "GENERATED" in text


def test_generated_module_takes_precedence(tmp_path: Path, monkeypatch) -> None:
    pkg = tmp_path / "mat"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", "utf-8")
    (pkg / "_version.py").write_text('__version__ = "9.9.9"\n__release_date__ = "2099-01-01"\n', "utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "mat", raising=False)
    monkeypatch.delitem(sys.modules, "mat._version", raising=False)
    version.version_info.cache_clear()
    try:
        fake = importlib.import_module("mat._version")
        assert fake.__version__ == "9.9.9"
        info = version.version_info()
        assert (info.version, info.release_date, info.source) == ("9.9.9", "2099-01-01", "module")
    finally:
        version.version_info.cache_clear()
        monkeypatch.undo()
        sys.modules.pop("mat._version", None)
        sys.modules.pop("mat", None)
        version.version_info.cache_clear()
