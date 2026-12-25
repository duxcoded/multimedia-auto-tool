"""The list of videos found on a page: texts and pictures of an unknown site, limits, keyboard."""

from __future__ import annotations

import struct
import zlib
from collections.abc import Iterator

import pytest
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QAccessible, QColor, QImage, QTextDocument
from PySide6.QtNetwork import QNetworkAccessManager
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from fakes.fake_core import make_pick
from mat import app as mat_app
from mat.core import i18n, theme
from mat.core.pagepick import MAX_IMAGE, MAX_SELECTED, needs_list
from mat.ui.widgets import pick_list as pl
from mat.ui.widgets import thumbnail
from mat.ui.widgets.pick_list import PickList, decode_picture, host_text, lock_key
from test_ui_pages import flush_deletes, pump, wait_until

MARKUP = '<img src="file:///C:/Windows/win.ini"><b>Film</b> & more'


@pytest.fixture
def window() -> Iterator[QWidget]:
    mat_app.create_app(["pytest"])
    i18n.translator().load("en")
    theme.apply("light")
    w = QWidget()
    w.resize(700, 700)
    w.show()
    w.activateWindow()
    yield w
    w.close()
    w.deleteLater()
    flush_deletes()


def show(window: QWidget, *picks) -> PickList:  # noqa: ANN002
    box = PickList(window)
    box.resize(700, 600)
    box.set_picks(picks)
    box.show()
    pump()
    return box


def picture(fmt: str = "PNG", w: int = 320, h: int = 180, color: str = "#2060c0") -> bytes:
    image = QImage(w, h, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, fmt)
    return bytes(data.data())


def huge_png(w: int, h: int) -> bytes:
    """A valid 1-bit PNG: a few KB on disk, *w* x *h* pixels when decoded."""
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    rows = zlib.compress(bytes((w + 7) // 8 + 1) * h, 9)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 1, 0, 0, 0, 0))
            + chunk(b"IDAT", rows) + chunk(b"IEND", b""))


# ---- texts of the page -----------------------------------------------------------------------
def test_markup_is_shown_as_text(window: QWidget) -> None:
    box = show(window, make_pick(1, title=MARKUP, file="<i>a</i>.mp4"), make_pick(2, title=MARKUP, file="<u>b</u>.mp4"))
    row = box.rows()[0]
    assert row.title_label.full_text() == MARKUP and row.title_label.text().startswith("<img src=")
    for label in row.findChildren(QLabel):
        if label is not row.ad_badge and not label.pixmap():
            assert label.textFormat() == Qt.TextFormat.PlainText
    assert "<i>a</i>.mp4" in row.meta_label.full_text()  # same title twice: the file name tells them apart


def test_tooltip_is_escaped(window: QWidget) -> None:
    box = show(window, make_pick(1, title=MARKUP + " long title" * 30, file="<i>a</i>.mp4", host="<b>x.example"),
               make_pick(2))
    row = box.rows()[0]
    assert row.title_label.text().endswith("…")  # cut, so the label has a tooltip of its own
    for widget in (row, row.title_label):
        tip = widget.toolTip()
        assert tip and "<img" not in tip and "<b>" not in tip and "<i>" not in tip
        shown = QTextDocument()
        shown.setHtml(tip)
        assert shown.toPlainText().startswith(MARKUP)  # what the user reads
    row.title_label.resize(90, 20)  # an elided label sets its tooltip again on every resize
    row.title_label.setText(MARKUP + " again" * 30)
    assert "<img" not in row.title_label.toolTip()


def test_title_with_line_breaks_stays_one_line(window: QWidget) -> None:
    box = show(window, make_pick(1, title="Film\n\n\t name\r\nsecond"))
    assert box.rows()[0].title_label.full_text() == "Film name second"


def test_host_is_ascii(window: QWidget) -> None:
    lookalike = "www.g\u043e\u043egle.com"  # Cyrillic "o"
    box = show(window, make_pick(1, host=lookalike), make_pick(2, host="\u200f\u202e.example"))
    first, second = box.rows()
    assert "xn--" in first.meta_label.full_text()
    for row in (first, second):
        for text in (row.meta_label.full_text(), row.toolTip(), row.accessibleName()):
            assert lookalike not in text and "\u202e" not in text
    assert host_text("video.example.com") == "video.example.com"
    assert host_text("a" * 80 + ".b\u00fcro.example").isascii()


def test_long_host_keeps_its_end(window: QWidget) -> None:
    host = "www.google.com." + "x" * 60 + ".evil.example"
    row = show(window, make_pick(1, host=host)).rows()[0]
    assert "evil.example" in row.meta_label.full_text() and "google" not in row.meta_label.full_text()
    assert host in row.toolTip() and host in row.accessibleName()


# ---- pictures ---------------------------------------------------------------------------------
def test_big_and_svg_pictures_show_the_icon(window: QWidget) -> None:
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10"/></svg>'
    big = huge_png(7000, 7000)
    assert len(big) < MAX_IMAGE  # only the pixel limit can stop it
    bad = {
        "svg": svg, "pixels": big, "bytes": picture() + bytes(MAX_IMAGE), "bmp": picture("BMP"),
        "cut": picture()[:60], "html": b"<html>", "text": "not bytes",
    }
    for name, data in bad.items():
        assert decode_picture(data) is None, name
    good = decode_picture(huge_png(3000, 3000))  # the same kind of file within the limit
    assert good is not None and (good.width(), good.height()) == (pl.PICTURE_W, pl.PICTURE_H)

    box = show(window, make_pick(1, image=svg), make_pick(2, image=big), make_pick(3, image=picture()))
    assert wait_until(lambda: box.picture(box.rows()[2].key) is not None)
    icon = show(window, make_pick(9)).rows()[0].thumb.pixmap().toImage()
    shown = [r.thumb.pixmap().toImage() for r in box.rows()]
    assert shown[0] == icon and shown[1] == icon and shown[2] != icon


def test_size_is_checked_before_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    decoded: list[int] = []

    class Image(QImage):
        @staticmethod
        def fromData(*args):  # noqa: ANN002, ANN205, N802
            decoded.append(1)
            return QImage.fromData(*args)

    monkeypatch.setattr(pl, "QImage", Image)
    assert decode_picture(picture()) is not None and decoded == [1]
    assert decode_picture(huge_png(7000, 7000)) is None and decoded == [1]


GIF = b"GIF89a" + struct.pack("<HH", 7, 5) + b"\x80\x00\x00\x00\x00\x00\xff\xff\xff,\x00\x00\x00\x00" \
    + struct.pack("<HH", 7, 5) + b"\x00\x02\x06\x84\x8f\xa9\xcb\xed]\x00;"


def test_header_size_is_the_decoded_size() -> None:
    def size(data: bytes) -> tuple[int, int]:
        return pl._picture_size(data, pl._picture_format(data) or "")  # noqa: SLF001

    for w, h in ((1, 1), (3, 700), (1023, 33), (2500, 1200)):
        jpeg = picture("JPEG", w, h)
        # looks like a frame header, but sits inside another segment
        app1 = b"\xff\xe1" + struct.pack(">H", 14) + b"\xff\xc0\x00\x11\x08\x00\x01\x00\x01\x03xx"
        for data in (picture("PNG", w, h), jpeg, jpeg[:2] + app1 + jpeg[2:], picture("WEBP", w, h)):
            image = QImage.fromData(data)
            assert size(data) == (image.width(), image.height()) == (w, h)
    assert size(GIF) == (7, 5)
    lossy = b"RIFF\x00\x00\x00\x00WEBPVP8 " + bytes(4) + b"\x10\x00\x00\x9d\x01\x2a" + struct.pack("<HH", 640, 360)
    extended = b"RIFF\x00\x00\x00\x00WEBPVP8X" + bytes(8) + (15999).to_bytes(3, "little") + (8999).to_bytes(3, "little")
    assert size(lossy) == (640, 360) and size(extended) == (16000, 9000)
    assert decode_picture(extended) is None  # too many pixels


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_cut_and_broken_pictures_do_no_harm(fmt: str) -> None:
    data = picture(fmt, 40, 30)
    for cut in range(0, min(len(data), 200)):
        decode_picture(data[:cut])  # must not raise
    for head in (b"\xff\xd8\xff", b"GIF89a", b"\x89PNG\r\n\x1a\n"):  # never handed to the SVG reader
        assert decode_picture(head + b'<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9"/>') is None


def test_no_python_device_is_given_to_qt() -> None:
    """Qt calls such a device while it holds a lock: with an icon being loaded in the UI thread the app hangs."""
    assert not {"QBuffer", "QImageReader", "QIODevice"} & set(vars(pl))


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
@pytest.mark.parametrize("size", [(1, 1), (1, 4000), (4000, 1), (320, 180)])
def test_allowed_formats_and_odd_sizes(fmt: str, size: tuple[int, int]) -> None:
    image = decode_picture(picture(fmt, *size))
    assert image is not None and (image.width(), image.height()) == (pl.PICTURE_W, pl.PICTURE_H)


def test_pictures_are_decoded_outside_the_ui_thread(window: QWidget, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    names: list[str] = []
    real = pl.decode_picture
    monkeypatch.setattr(pl, "decode_picture", lambda d: names.append(threading.current_thread().name) or real(d))
    box = show(window, make_pick(1, image=picture()))
    assert wait_until(lambda: box.picture(box.rows()[0].key) is not None)
    assert names == ["mat-pick-pictures"]


def test_list_never_uses_the_network(window: QWidget, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []
    monkeypatch.setattr(thumbnail.ThumbnailLoader, "request", lambda _self, url: asked.append(url))
    monkeypatch.setattr(QNetworkAccessManager, "get", lambda _self, req: asked.append(req.url().toString()))
    link = "https://pictures.example/poster.jpg"
    box = show(window, make_pick(1, title=f'<img src="{link}">', image=link.encode()), make_pick(2, image=picture()))
    assert wait_until(lambda: box.picture(box.rows()[1].key) is not None)
    box.on_theme_changed()
    box.retranslate()
    pump()
    assert asked == [] and not box.findChildren(QNetworkAccessManager)


def test_pictures_of_a_replaced_list_are_ignored(window: QWidget) -> None:
    box = show(window, make_pick(1, image=picture()))
    box.set_picks([make_pick(1)])  # same key, before the first decoder reported
    pump(200)
    assert box.picture(box.rows()[0].key) is None


# ---- content -----------------------------------------------------------------------------------
def test_unknown_values_are_said_not_guessed(window: QWidget) -> None:
    row = show(window, make_pick(1, title="", duration=None, width=None, height=None, host="")).rows()[0]
    assert row.title_label.full_text() == i18n.tr("download.pick_untitled")
    for key in ("duration", "resolution", "host"):
        assert i18n.tr(f"download.pick_unknown_{key}") in row.meta_label.full_text()
    row = show(window, make_pick(1)).rows()[0]
    assert "1:30:00" in row.meta_label.full_text() and "1920×1080" in row.meta_label.full_text()


@pytest.mark.parametrize("lang", ["en", "vi"])
@pytest.mark.parametrize("flag", ["live", "drm", "twin", "many"])
def test_locked_rows_say_why_and_stay_unticked(window: QWidget, flag: str, lang: str) -> None:
    i18n.translator().load(lang)
    try:
        box = show(window, make_pick(1, **{flag: True}), make_pick(2))
        locked, film = box.rows()
        assert film.isChecked() and not locked.isChecked()  # the first one that can be downloaded
        reason = i18n.tr(f"download.pick_locked_{flag}")
        assert locked.lock_label.isVisibleTo(box) and locked.lock_label.full_text() == reason
        assert reason in locked.accessibleName()
        QTest.mouseClick(locked, Qt.MouseButton.LeftButton)
        locked.setFocus()
        QTest.keyClick(locked, Qt.Key.Key_Space)
        locked.toggle()  # what assistive tools do: no click involved
        assert not locked.isChecked() and [p.key for p in box.selected()] == [film.key]
    finally:
        i18n.translator().load("en")


def test_many_is_locked(window: QWidget) -> None:
    """A whole list of videos is one row that cannot be chosen, also when it is all there is."""
    assert needs_list([make_pick(many=True)])
    assert lock_key(make_pick(many=True, twin=True)) == "download.pick_locked_many"  # says what to do next
    box = show(window, make_pick(many=True, kind="embed", duration=None, width=None, height=None))
    row = box.rows()[0]
    row.toggle()
    assert not row.isChecked() and not box.can_select() and box.selected() == []
    reason = i18n.tr("download.pick_locked_many")
    assert row.lock_label.full_text() == reason and reason in row.toolTip()  # in full even when the row is narrow
    assert box.warning.text.text() == i18n.tr("download.pick_none_available")


def test_ad_label_has_words(window: QWidget) -> None:
    film, ad = show(window, make_pick(1), make_pick(2, duration=15.0, suspected=True)).rows()
    assert ad.ad_badge.isVisibleTo(ad) and ad.ad_badge.text() == i18n.tr("download.pick_ad")
    assert i18n.tr("download.pick_ad") in ad.accessibleName()
    assert not film.ad_badge.isVisibleTo(film) and i18n.tr("download.pick_ad") not in film.accessibleName()


def test_when_the_list_is_needed() -> None:
    assert not needs_list([]) and not needs_list([make_pick()])
    assert needs_list([make_pick(1), make_pick(2)]) and needs_list([make_pick(suspected=True)])
    assert needs_list([make_pick(live=True)])


def test_warnings_above_the_list(window: QWidget) -> None:
    box = show(window, make_pick(1, suspected=True), make_pick(2, suspected=True))
    assert box.warning.text.text() == i18n.tr("download.pick_only_ads") and box.rows()[0].isChecked()
    box.set_picks([make_pick(1, live=True), make_pick(2, twin=True)])
    assert box.warning.text.text() == i18n.tr("download.pick_none_available")
    assert not box.can_select() and box.selected() == []
    box.set_picks([make_pick(1), make_pick(2, suspected=True)])
    assert not box.warning.isVisibleTo(box)


def test_video_21_cannot_be_ticked_and_the_reason_is_shown(window: QWidget) -> None:
    box = show(window, *(make_pick(n) for n in range(1, 31)))
    rows = box.rows()
    for row in rows[1:MAX_SELECTED]:
        QTest.mouseClick(row, Qt.MouseButton.LeftButton)
    assert len(box.selected()) == MAX_SELECTED == 20
    text = i18n.tr("download.pick_limit", max=20)
    assert box.limit_label.isVisibleTo(box) and box.limit_label.text() == text
    assert text in rows[20].accessibleName() and text not in rows[0].accessibleName()
    QTest.mouseClick(rows[20], Qt.MouseButton.LeftButton)
    rows[21].toggle()
    assert len(box.selected()) == 20 and not rows[20].isChecked() and not rows[21].isChecked()
    QTest.mouseClick(rows[0], Qt.MouseButton.LeftButton)  # one less: free again
    assert not box.limit_label.isVisibleTo(box) and text not in rows[20].accessibleName()
    QTest.mouseClick(rows[20], Qt.MouseButton.LeftButton)
    assert rows[20].isChecked() and len(box.selected()) == 20


# ---- keyboard / screen reader ---------------------------------------------------------------------
def test_keyboard_moves_and_ticks(window: QWidget) -> None:
    box = show(window, *(make_pick(n, live=n == 3) for n in range(1, 31)))
    rows = box.rows()
    box.focus_list()
    focus = window.focusWidget
    assert focus() is rows[0]
    QTest.keyClick(focus(), Qt.Key.Key_Space)
    assert box.selected() == []
    for key, index in ((Qt.Key.Key_Down, 1), (Qt.Key.Key_Down, 2), (Qt.Key.Key_PageDown, 7), (Qt.Key.Key_Up, 6),
                       (Qt.Key.Key_End, 29), (Qt.Key.Key_Down, 29), (Qt.Key.Key_PageUp, 24), (Qt.Key.Key_Home, 0)):
        QTest.keyClick(focus(), key)
        assert focus() is rows[index], (key, index)  # locked rows too: their reason must be readable
        top = rows[index].mapTo(box.scroll.viewport(), rows[index].rect().topLeft()).y()
        assert 0 <= top and top + rows[index].height() <= box.scroll.viewport().height()  # in view
    QTest.keyClick(focus(), Qt.Key.Key_Down)
    QTest.keyClick(focus(), Qt.Key.Key_Space)
    assert [p.key for p in box.selected()] == [rows[1].key]
    tab_stops = [r for r in rows if r.focusPolicy() & Qt.FocusPolicy.TabFocus]
    assert tab_stops == [rows[1]]


def test_focus_is_visible(window: QWidget) -> None:
    box = show(window, make_pick(1), make_pick(2))
    for name in ("light", "dark"):
        theme.apply(name)
        pump()
        box.rows()[0].setFocus()
        pump()
        without = box.rows()[1].grab().toImage()
        box.rows()[1].setFocus()
        pump()
        with_focus = box.rows()[1].grab().toImage()
        accent = theme.manager().color("accent")
        middle = with_focus.height() // 2
        assert with_focus.pixelColor(0, middle).name() == accent.name() != without.pixelColor(0, middle).name()
    theme.apply("light")


def test_screen_reader_gets_role_name_and_state(window: QWidget) -> None:
    row = show(window, make_pick(1, title="Big film")).rows()[0]
    face = QAccessible.queryAccessibleInterface(row)
    assert face.role() == QAccessible.Role.CheckBox and face.state().checked
    name = face.text(QAccessible.Text.Name)
    assert name == "Big film, 1:30:00, 1920×1080, video.example.com"
    assert face.text(QAccessible.Text.Description) == i18n.tr("download.pick_keys_hint")


# ---- language / theme / size ------------------------------------------------------------------------
def test_language_and_theme_keep_the_choice(window: QWidget) -> None:
    box = show(window, make_pick(1), make_pick(2, suspected=True), make_pick(3, drm=True, duration=None))
    QTest.mouseClick(box.rows()[1], Qt.MouseButton.LeftButton)
    chosen = box.selected()
    icon = box.rows()[0].thumb.pixmap().toImage()
    english = box.title.text()
    try:
        i18n.translator().load("vi")
        theme.apply("dark")
        box.retranslate()
        box.on_theme_changed()
        assert box.selected() == chosen and box.title.text() != english
        assert box.rows()[1].ad_badge.text() == "Có thể là quảng cáo"
        assert "không rõ thời lượng" in box.rows()[2].meta_label.full_text()
        assert box.rows()[2].lock_label.full_text() == i18n.tr("download.pick_locked_drm")
        assert box.rows()[0].thumb.pixmap().toImage() != icon
    finally:
        i18n.translator().load("en")
        theme.apply("light")


def test_thirty_rows_scroll_inside_the_list(window: QWidget) -> None:
    box = show(window, *(make_pick(n, title="Very long title " * 20) for n in range(1, 31)))
    pump(100)
    row = box.rows()[0]
    assert box.scroll.height() < 7 * row.height()
    assert row.minimumSizeHint().width() < 420  # long titles never widen the page
    assert row.width() <= box.scroll.viewport().width()
    assert row.height() >= row.sizeHint().height()


@pytest.mark.parametrize("best", [1, 12])
def test_long_list_comes_in_steps_and_nothing_jumps(window: QWidget, monkeypatch: pytest.MonkeyPatch, best: int) -> None:
    monkeypatch.setattr(pl, "STEP_SECONDS", 0)  # one row at a time
    decoded: list[int] = []
    monkeypatch.setattr(pl, "decode_picture", lambda _data: decoded.append(len(box._rows)))  # noqa: SLF001
    picks = [make_pick(n, live=n < best, image=b"x") for n in range(1, 31)]
    seen: list[tuple] = []
    button = QPushButton(window)  # the user is somewhere else on the page
    button.show()
    button.setFocus()
    box = PickList(window)
    box.resize(700, 600)
    box.show()
    box.selection_changed.connect(lambda n: seen.append((len(box._rows), n)))  # noqa: SLF001
    box.set_picks(picks)
    height, title = box.scroll.height(), box.title.text()
    assert len(box._rows) == pl.FIRST_ROWS and "30" in title  # noqa: SLF001
    assert box.selected() == [picks[best - 1]] and box.can_select() and not box.warning.isVisibleTo(box)
    assert wait_until(lambda: len(decoded) == 30, 6000)
    assert seen[-25:] == [(n, 1) for n in range(6, 31)]  # the others one by one, always one video chosen
    assert set(decoded) == {30}  # pictures after the rows
    assert [r.pick for r in box.rows()] == picks and box.selected() == [picks[best - 1]]
    assert (box.scroll.height(), box.title.text(), box.scroll.verticalScrollBar().value()) == (height, title, 0)
    assert [n for n, r in enumerate(box.rows(), 1) if r.focusPolicy() == Qt.FocusPolicy.StrongFocus] == [best]


def test_end_key_reaches_rows_that_are_still_to_come(window: QWidget, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pl, "STEP_SECONDS", 0)
    box = PickList(window)
    box.resize(700, 600)
    box.show()
    box.set_picks([make_pick(n) for n in range(1, 31)])
    assert wait_until(lambda: len(box._rows) > pl.FIRST_ROWS)  # noqa: SLF001
    box.focus_list()
    assert len(box._rows) < 30  # noqa: SLF001
    QTest.keyClick(window.focusWidget(), Qt.Key.Key_End)
    last, view = box.rows()[29], box.scroll.viewport()
    assert window.focusWidget() is last and view.rect().contains(last.mapTo(view, last.rect().center()))


def test_replaced_list_stops_decoding(window: QWidget, monkeypatch: pytest.MonkeyPatch) -> None:
    done: list[bytes] = []
    monkeypatch.setattr(pl, "decode_picture", done.append)
    box = show(window, *(make_pick(n, image=b"%d" % n) for n in range(1, 9)))
    assert wait_until(lambda: bool(done))
    box.clear()
    count = len(done)
    pump(300)
    assert len(done) <= count + 1 < 8


def test_limit_is_about_rows_not_videos(window: QWidget) -> None:
    box = show(window, make_pick(1, count=25), *(make_pick(n) for n in range(2, 23)))
    rows = box.rows()
    assert not box.limit_label.isVisibleTo(box)
    for row in rows[1:]:
        row.click()
    assert len(box.selected()) == pl.MAX_SELECTED and box.limit_label.isVisibleTo(box)
    assert box.count_label.text() == "44 selected"
