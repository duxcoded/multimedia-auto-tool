"""What goes into the packed app: names in the portable zip, modules of the app, yt-dlp plugins.

* scripts/make_portable_zip.py: entry names must use "/" (ZIP APPNOTE 4.4.17)
* installer/mat.spec: every module of the package, the resources without bytecode caches
* scripts/check_plugins.py: the packed yt-dlp plugins are those of the source tree, and yt-dlp loads them
"""

from __future__ import annotations

import ast
import importlib.util
import re
import shutil
import zipfile
from pathlib import Path

import pytest

from mat.core import engines

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ROOT / "src" / "mat" / "resources" / "ytdlp_plugins"
EXTRACTORS = "mat/yt_dlp_plugins/extractor/"


def _script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def mpz():
    return _script("make_portable_zip")


@pytest.fixture(scope="module")
def cp():
    return _script("check_plugins")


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


# ---- installer/mat.spec --------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def spec() -> dict:
    """The functions of mat.spec that choose modules and files, without a build."""
    tree = ast.parse((ROOT / "installer" / "mat.spec").read_text("utf-8"))
    names = {"_DROP_NAMES", "_DROP_PREFIXES", "_DROP_DIRS", "_keep", "_package_modules"}
    tree.body = [n for n in tree.body if getattr(n, "name", "") in names
                 or isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") in names]
    scope = {"re": re, "SRC": ROOT / "src", "PKG": ROOT / "src" / "mat", "_qt_excludes": []}
    exec(compile(tree, "mat.spec", "exec"), scope)
    return scope


def test_every_module_is_packed(spec) -> None:
    files = [p.relative_to(ROOT / "src").with_suffix("") for d in ("core", "ui") for p in (ROOT / "src/mat" / d).rglob("*.py")]
    modules = {".".join(p.parts).removesuffix(".__init__") for p in files}
    assert {"mat.core.downloader", "mat.core.pagepick", "mat.core.adhosts"} <= modules
    assert modules <= set(spec["_package_modules"]())
    assert not [m for m in spec["_package_modules"]() if "resources" in m]  # plugins are data, not modules


def test_plugin_files_are_kept_without_bytecode(spec) -> None:
    folder = "resources\\ytdlp_plugins\\mat\\yt_dlp_plugins\\extractor\\"
    for name in [p.name for p in PLUGINS.rglob("*.py")]:
        assert spec["_keep"]((folder + name, "", "DATA")), name
    assert not spec["_keep"]((folder + "__pycache__\\mat_page.cpython-313.pyc", "", "DATA"))


# ---- yt-dlp plugins --------------------------------------------------------------------------------------


@pytest.fixture
def app(cp, tmp_path: Path) -> Path:
    """The folder of the exe as PyInstaller makes it, with nothing in it but the plugins."""
    folder = tmp_path / "Multimedia Auto Tool"
    shutil.copytree(PLUGINS, folder / cp.PACKED, ignore=shutil.ignore_patterns("__pycache__"))
    return folder


def _zipped(mpz, app: Path) -> Path:
    mpz.make_zip(app, app.parent / "p.zip")
    return app.parent / "p.zip"


def test_all_plugins_packed(cp, mpz, app: Path) -> None:
    files = {EXTRACTORS + n for n in ("mat_threads.py", "mat_page.py", "_mat_guard.py", "_mat_read.py")}
    assert files <= cp.source_files().keys()
    assert cp.main([str(app)]) == 0
    assert cp.main([str(_zipped(mpz, app))]) == 0


@pytest.mark.parametrize("name", sorted(p.relative_to(PLUGINS).as_posix() for p in PLUGINS.rglob("*.py")))
def test_missing_or_changed_plugin_stops_the_build(cp, mpz, app: Path, capsys, name: str) -> None:
    packed = app / cp.PACKED / name
    packed.write_bytes(packed.read_bytes() + b"#")
    for target in (app, _zipped(mpz, app)):
        assert cp.main([str(target)]) == 1
        assert f"differs from the source tree: {name}" in capsys.readouterr().err
    packed.unlink()
    for target in (app, _zipped(mpz, app)):
        assert cp.main([str(target)]) == 1
        assert f"missing: {name}" in capsys.readouterr().err


def test_bytecode_next_to_the_plugins_stops_the_build(cp, app: Path, capsys) -> None:
    cache = app / cp.PACKED / EXTRACTORS / "__pycache__" / "mat_page.cpython-314.pyc"
    cache.parent.mkdir()
    cache.write_bytes(b"")
    assert cp.main([str(app)]) == 1
    assert "not in the source tree" in capsys.readouterr().err


def test_app_without_plugins_stops_the_build(cp, mpz, tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert cp.main([str(root)]) == 1
    assert cp.main([str(_zipped(mpz, root))]) == 1


def test_build_checks_the_folder_and_the_zip() -> None:
    steps = dict(re.findall(r'^    Invoke-Step "([^"]+)" \{\n(.*?)^    \}$', (ROOT / "scripts/build.ps1").read_text("ascii"), re.M | re.S))
    order = list(steps)
    folder, zipped = steps["yt-dlp plugins in the bundle"], steps["Portable zip"]
    assert order.index("PyInstaller") < order.index("yt-dlp plugins in the bundle") < order.index("Inno Setup")
    assert "check_plugins.py" in folder and '"--ytdlp"' in folder and "$PyiDist $AppFolder" in folder
    assert zipped.index("make_portable_zip.py") < zipped.index('check_plugins.py"), $zip)')


def test_answer_of_yt_dlp_is_read(cp) -> None:
    good = "[debug] Extractor Plugins: MatPageIE, MatThreadsIE\nERROR: [mat:page] x: MATPICK dedicated: youtube\n"
    names = cp.extractor_names(PLUGINS)
    assert names == {"MatPageIE", "MatThreadsIE"}
    assert cp.load_problems(good, names) == []
    assert cp.load_problems(good.replace("MatThreadsIE", "Other"), names) == ["yt-dlp did not load MatThreadsIE"]
    assert len(cp.load_problems("ERROR: Unable to import the plugin\n", names)) == 3
    assert cp.load_problems(good.replace("dedicated", "guard"), names)


@pytest.mark.skipif(engines.find("yt-dlp") is None or engines.find("deno") is None, reason="yt-dlp/deno not available")
@pytest.mark.parametrize("broken", ["", "_mat_guard.py", "mat_threads.py"])
def test_yt_dlp_loads_the_packed_plugins(cp, app: Path, capsys, broken: str) -> None:
    """Real yt-dlp, no internet. A plugin with an error is there, but yt-dlp goes on without it."""
    ytdlp, deno = engines.find("yt-dlp"), engines.find("deno")
    if broken:
        with (app / cp.PACKED / EXTRACTORS / broken).open("ab") as f:
            f.write(b"\nraise RuntimeError\n")
    assert bool(cp.check_loading(app, ytdlp, deno)) == bool(broken)
    assert not list(app.rglob("__pycache__"))
