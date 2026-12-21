"""App logo: app.ico, the drawing for each size, packaging, and the logo in the window."""

from __future__ import annotations

import ast
import importlib.util
import re
import struct
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QSize
from PySide6.QtGui import QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

from fakes import FakeBackend
from mat import app as mat_app
from mat.core import settings, theme
from mat.ui import logo
from mat.ui.backend import set_backend

ROOT = Path(__file__).resolve().parents[1]
ICONS = ROOT / "src" / "mat" / "resources" / "icons"
_QAPP = QApplication.instance() or QApplication(["pytest"])

ICO_DRAWINGS = {16: "app-small.svg", 24: "app-24.svg", 32: "app-small.svg", 48: "app-48.svg",
                64: "app-48.svg", 128: "app.svg", 256: "app.svg"}
ALL_DRAWINGS = sorted(set(ICO_DRAWINGS.values()))
TOLERANCE = 8  # of 255: another Qt patch release may antialias slightly differently


def draw(name: str, px: int) -> QImage:
    """Independent of mat.ui.logo: one drawing at one size."""
    renderer = QSvgRenderer(str(ICONS / name))
    assert renderer.isValid(), name
    img = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(0)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter)
    painter.end()
    return img


def max_diff(a: QImage, b: QImage) -> int:
    assert a.size() == b.size()
    fmt = QImage.Format.Format_RGBA8888_Premultiplied
    a, b = a.convertToFormat(fmt), b.convertToFormat(fmt)  # keep both alive while their bits are read
    return max(abs(x - y) for x, y in zip(bytes(a.constBits()), bytes(b.constBits()), strict=True))


def assert_drawing(img: QImage, name: str) -> None:
    """``img`` is ``name`` at its size, and none of the other drawings."""
    px = img.width()
    assert max_diff(img, draw(name, px)) <= TOLERANCE, f"{px} px is not {name}"
    for other in ALL_DRAWINGS:
        if other != name:
            assert max_diff(img, draw(other, px)) > TOLERANCE, f"{px} px also matches {other}"


def ico_images(path: Path) -> dict[int, QImage]:
    data = path.read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", data)
    assert (reserved, kind) == (0, 1)
    out: dict[int, QImage] = {}
    for n in range(count):
        w, h, _, _, planes, bpp, length, offset = struct.unpack_from("<BBBBHHII", data, 6 + 16 * n)
        assert w == h and (planes, bpp) == (1, 32)
        img = QImage.fromData(data[offset:offset + length])
        assert img.width() == img.height() == (w or 256)
        out[w or 256] = img
    assert len(out) == count
    return out


# ---- files ---------------------------------------------------------------------
def test_ico_has_every_size_from_its_own_drawing() -> None:
    images = ico_images(ICONS / "app.ico")
    assert sorted(images) == sorted(ICO_DRAWINGS)
    for px, img in images.items():
        assert_drawing(img, ICO_DRAWINGS[px])
    assert_drawing(QImage(str(ICONS / "app-256.png")), "app.svg")


def test_make_icon_reproduces_the_files(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("make_icon", ROOT / "scripts" / "make_icon.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(tmp_path) == 0
    made, shipped = ico_images(tmp_path / "app.ico"), ico_images(ICONS / "app.ico")
    assert list(made) == list(shipped)
    for px in made:
        assert max_diff(made[px], shipped[px]) <= TOLERANCE, px
    assert max_diff(QImage(str(tmp_path / "app-256.png")), QImage(str(ICONS / "app-256.png"))) <= TOLERANCE


def test_logo_files_are_packed() -> None:
    """mat.spec ships the whole resources folder, its filter keeps the logo, exe and Setup use app.ico."""
    text = (ROOT / "installer" / "mat.spec").read_text("utf-8")
    assert 'datas=[(str(PKG / "resources"), "resources")]' in text
    assert 'ICON = PKG / "resources" / "icons" / "app.ico"' in text and "icon=str(ICON)" in text
    wanted = {"_DROP_NAMES", "_DROP_PREFIXES", "_DROP_DIRS"}
    nodes = [n for n in ast.parse(text).body
             if (isinstance(n, ast.FunctionDef) and n.name == "_keep")
             or (isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") in wanted)]
    assert len(nodes) == 4
    scope: dict = {"re": re, "_qt_excludes": []}
    exec(compile(ast.Module(nodes, []), "mat.spec", "exec"), scope)  # noqa: S102 - our own build file
    for name in ("app.ico", "app-256.png", *ALL_DRAWINGS):
        assert (ICONS / name).is_file(), name
        assert scope["_keep"]((f"resources\\icons\\{name}", "", "DATA")), name

    iss = (ROOT / "installer" / "setup.iss").read_text("utf-8-sig")
    setup_icon = re.search(r"^SetupIconFile=(.+)$", iss, re.M)
    assert setup_icon
    assert (ROOT / "installer" / setup_icon[1].strip().replace("\\", "/")).resolve() == (ICONS / "app.ico").resolve()


# ---- choice of drawing -----------------------------------------------------------
@pytest.mark.parametrize(("px", "name"), [*ICO_DRAWINGS.items(), (20, "app-small.svg"), (40, "app-48.svg"),
                                          (56, "app-48.svg"), (95, "app-48.svg"), (96, "app.svg"), (192, "app.svg")])
def test_drawing_for_size(px: int, name: str) -> None:
    assert logo.drawing_for(px) == f"icons/{name}"
    assert_drawing(logo.render_logo(px), name)


@pytest.mark.parametrize("px", sorted(ICO_DRAWINGS))
def test_window_icon_uses_the_small_drawings(px: int) -> None:
    icon: QIcon = mat_app.app_icon()
    assert {s.width() for s in icon.availableSizes()} == set(ICO_DRAWINGS)
    assert_drawing(icon.pixmap(QSize(px, px), 1.0).toImage(), ICO_DRAWINGS[px])


@pytest.mark.parametrize(("size", "dpr", "name"), [
    (32, 1.0, "app-small.svg"), (32, 1.25, "app-48.svg"), (32, 1.5, "app-48.svg"), (32, 2.0, "app-48.svg"),
    (96, 1.0, "app.svg"), (96, 1.25, "app.svg"), (96, 1.5, "app.svg"), (96, 2.0, "app.svg")])
def test_label_follows_display_scaling(size: int, dpr: float, name: str) -> None:
    class Label(logo.LogoLabel):
        ratio = 3.0

        def devicePixelRatioF(self) -> float:  # noqa: N802 - Qt name
            return self.ratio

        def setPixmap(self, pix: QPixmap) -> None:  # noqa: N802 - Qt name; pixmap() returns a scaled copy
            self.shown = pix

    label = Label(size)
    assert label.shown.width() == size * 3
    label.ratio = dpr  # moved to a screen with another scaling
    QApplication.sendEvent(label, QEvent(QEvent.Type.DevicePixelRatioChange))
    pix = label.shown
    assert (pix.width(), pix.devicePixelRatio()) == (round(size * dpr), dpr)
    assert_drawing(pix.toImage(), name)


@pytest.mark.parametrize("content", [None, "not an SVG"])
def test_broken_drawing_leaves_the_label_empty(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                               caplog: pytest.LogCaptureFixture, content: str | None) -> None:
    svg = tmp_path / "broken.svg"
    if content is not None:
        svg.write_text(content, "utf-8")
    monkeypatch.setattr(logo.paths, "resource", lambda _rel: svg)
    with caplog.at_level("WARNING", logger="mat.ui.logo"):
        label = logo.LogoLabel(32)
    assert label.pixmap().isNull() and label.width() == 32
    assert "logo not shown" in caplog.text
    with pytest.raises(ValueError, match="invalid SVG"):  # scripts/make_icon.py must not write an empty icon
        logo.render_logo(32)


# ---- window ------------------------------------------------------------------------
@pytest.fixture
def win() -> Iterator:
    set_backend(FakeBackend())
    mat_app.create_app(["pytest"])
    settings.current().check_updates_on_start = False
    from mat.ui.main_window import MainWindow

    w = MainWindow()
    w.resize(1100, 720)
    w.show()
    yield w
    w.close()
    w.deleteLater()
    set_backend(None)


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_logo_in_both_themes(win, mode: str) -> None:  # noqa: ANN001
    theme.apply(mode)
    win.show_page("about")
    QApplication.processEvents()
    for label, size in ((win.app_logo, 32), (win.about_page.logo, 96)):
        assert label.isVisible()
        shot = label.grab().toImage()
        want = logo.render_logo(shot.width())
        assert shot.width() == round(size * label.devicePixelRatioF())
        # the inner part covers the background completely, so it is the same in both themes
        cut = shot.width() // 8
        box = (cut, cut, shot.width() - 2 * cut, shot.width() - 2 * cut)
        assert max_diff(shot.copy(*box), want.copy(*box)) <= TOLERANCE
