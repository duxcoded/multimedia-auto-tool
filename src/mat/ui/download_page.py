"""DownloadPage: links -> (optional) analyze -> options -> queue of JobRows.

Core contract (01-architecture section 3): ``downloader.probe()`` (blocking, run in a
:class:`~mat.ui.workers.Task`), ``DownloadOptions`` dataclass and ``DownloadQueue``
(``job_added / job_started / job_finished``). Everything degrades to a "not ready" banner
when ``mat.core.downloader`` is missing.

A page with several videos comes back as ``MediaInfo.picks``: :class:`PickList` shows them and every ticked one
becomes a job of its own (``DownloadOptions.pick``). The list belongs to one link and goes away with it.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Slot
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from mat.core import errors, paths, platforms, settings, theme
from mat.core.i18n import tr
from mat.core.pagepick import NOT_SCANNED, PLAIN, needs_list
from mat.ui.backend import backend
from mat.ui.bus import bus
from mat.ui.widgets.common import (
    Badge,
    Banner,
    Card,
    ClampedLabel,
    ElidedLabel,
    FieldLabel,
    FlowLayout,
    InfoTip,
    PageHeader,
    PathPicker,
    PlainLabel,
    SegmentedControl,
    Spinner,
    combo_value,
    cover_pixmap,
    fill_combo,
    format_duration,
    placeholder_pixmap,
    plain_tooltip,
    retranslate_combo,
    set_combo_value,
    set_icon,
    set_prop,
    tr_safe,
)
from mat.ui.widgets.job_list import JobListPanel
from mat.ui.widgets.job_row import JobRow
from mat.ui.widgets.pick_list import (
    PickList,
    facts,
    host_text,
    title_text,
)
from mat.ui.widgets.thumbnail import loader
from mat.ui.widgets.toast import Toast
from mat.ui.workers import Task

log = logging.getLogger("mat.ui.download")

QUALITIES = ("best", "2160", "1440", "1080", "720", "480", "360")
CONTAINERS = ("mp4", "mkv", "webm")
H264_CONTAINER = "mp4"  # the only format "Easy to share (H.264)" produces
AUDIO_FORMATS = (("mp3", "download.format_mp3"), ("m4a", "download.format_m4a"), ("flac", "download.format_flac"),
                 ("wav", "download.format_wav"), ("opus", "download.format_opus"))
DOWNLOAD_ENGINES = ("yt-dlp", "ffmpeg", "ffprobe", "deno")
PREVIEW_W, PREVIEW_H = 144, 81
_URL_RE = re.compile(r"^(https?|ftp)://\S+$", re.IGNORECASE)
PLATFORM_NAMES_SHOWN = 3  # "YouTube · TikTok · X (Twitter) +2"
SCANNING = "download.status.scanning"  # second pass: looking for videos on the page
# errors the user answers by analyzing the link again and choosing
REANALYZE_ERRORS = frozenset({errors.PICK_GONE, errors.PICK_REQUIRED})
# too long for the line next to the Analyze button: shown in full under it
NOTICE_ERRORS = REANALYZE_ERRORS | {errors.NO_VIDEO_ON_PAGE, errors.SCAN_UNSAFE, errors.BOT_CHECK_PAGE,
                                   errors.OUT_OF_MEMORY}


def split_urls(text: str) -> list[str]:
    """One link per line (also tolerates spaces between links); order kept, duplicates dropped."""
    seen: dict[str, None] = {}
    for token in text.split():
        token = token.strip().strip("<>\"'")
        if token:
            seen.setdefault(token, None)
    return list(seen)


def looks_like_url(text: str) -> bool:
    return bool(_URL_RE.match(text))


def detected_platforms(urls: Iterable[str]) -> list[platforms.Platform]:
    """Distinct known platforms of the links (first-seen order); unknown sites and non-links are skipped."""
    found: dict[str, platforms.Platform] = {}
    for url in urls:
        if looks_like_url(url):
            hit = platforms.detect(url)
            if hit is not None:
                found.setdefault(hit.key, hit)
    return list(found.values())


def platform_summary(found: Sequence[platforms.Platform], limit: int = PLATFORM_NAMES_SHOWN) -> str:
    """Brand names joined by " · ", at most *limit* of them, then "+N" ("" when nothing was recognised)."""
    names = [p.name for p in found]
    if len(names) > limit:
        return f"{' · '.join(names[:limit])} +{len(names) - limit}"
    return " · ".join(names)


def _entry_dicts(info: Any) -> list[dict]:
    raw = getattr(info, "raw", None)
    entries = raw.get("entries") if isinstance(raw, dict) else None
    return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


def media_thumbnail(info: Any) -> str | None:
    """Thumbnail of *info*, else of its first entry (a multi-video post has none of its own).

    ``None`` for videos found on an unknown page: their pictures come as bytes, their links are not opened."""
    if getattr(info, "picks", ()):
        return None
    url = getattr(info, "thumbnail_url", None)
    if url:
        return url
    for entry in _entry_dicts(info):
        thumbs = entry.get("thumbnails")
        last = thumbs[-1] if isinstance(thumbs, list) and thumbs else None
        url = entry.get("thumbnail") or (last.get("url") if isinstance(last, dict) else None)
        if isinstance(url, str) and url:
            return url
    return None


def _short_side(fmt: dict) -> int | None:
    """Same rule as core ``parse_media_info``: short side of a video format (720x1280 -> 720), else
    its height; ``vcodec`` "none" (audio-only / storyboard) is skipped, ``None`` (unknown) is kept."""
    if fmt.get("vcodec") == "none":
        return None
    w, h = fmt.get("width"), fmt.get("height")
    h = h if isinstance(h, int) and h > 0 else None
    if h and isinstance(w, int) and w > 0:
        return min(w, h)
    return h


def media_heights(info: Any) -> tuple[int, ...]:
    """Qualities of *info* as the Quality box means them (short side, descending); for a multi-video
    post (no formats of its own) gathered from its entries' formats."""
    heights = tuple(getattr(info, "available_heights", ()) or ())
    if heights:
        return heights
    found: set[int] = set()
    for entry in _entry_dicts(info):
        for f in entry.get("formats") or ():
            side = _short_side(f) if isinstance(f, dict) else None
            if side:
                found.add(side)
    return tuple(sorted(found, reverse=True))


class DownloadRow(JobRow):
    """Queue row of a download: knows its link."""

    def __init__(self, job_id: str, title: str, url: str, output_dir: Any, parent: QWidget | None = None) -> None:
        super().__init__(job_id, title, "download", output_dir, parent)
        self.url = url
        self.setToolTip(plain_tooltip(url))

    def _refresh_title_from_job(self) -> None:
        if getattr(self._job, "title", "") != self.url:  # the link stands there until yt-dlp says the title
            super()._refresh_title_from_job()

    @Slot(str, str)
    def on_failed(self, key: str, raw: str) -> None:
        super().on_failed(key, raw)
        self._name_retry()

    def retranslate(self) -> None:
        super().retranslate()
        self._name_retry()

    def _name_retry(self) -> None:
        if self.error_key in REANALYZE_ERRORS:  # see DownloadPage._on_retry
            self.btn_retry.setToolTip(tr("download.btn_analyze_again"))


class DownloadPage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._be = backend()
        self._probe_task: Task | None = None
        self._probed: dict[str, Any] = {}  # url -> MediaInfo
        self._probe_url = ""
        self._probe_phase = "download.analyzing"
        self._tickets: dict[str, str] = {}  # url -> MediaInfo.ticket, only while the link stays in the box
        self._preview_url = ""
        self._preview_pick: Any = None  # the only video found on a page: shown like any other link
        self._picks_url = ""  # link the pick list belongs to, "" = no picks
        self._pick_titles: dict[tuple[str, str], tuple[str, QPixmap | None]] = {}  # (url, pick) of queued videos
        self._notice: tuple[str, dict, str, bool] | None = None  # (error key, params, url, came from the queue)
        self._subtitles_choice = self._cover_choice = False  # the user's; the boxes may be forced off
        self._queue: Any = None
        self._container_choice = CONTAINERS[0]  # the user's format; the box may show a forced MP4 instead
        self._build()
        self._load_settings()
        self._connect_queue()
        self._refresh_readiness()
        self.retranslate()
        self.on_theme_changed()
        theme.manager().themeChanged.connect(self.on_theme_changed)
        bus().settings_changed.connect(self._on_settings_changed)
        bus().engines_changed.connect(self._refresh_readiness)
        loader().loaded.connect(self._on_thumbnail)

    # ===================================================================== build
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = scroll = QScrollArea(self)
        scroll.setObjectName("pageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)
        content = QWidget(scroll)
        content.setObjectName("pageContent")
        scroll.setWidget(content)
        lay = QVBoxLayout(content)
        lay.setContentsMargins(28, 22, 28, 28)
        lay.setSpacing(16)

        self.header = PageHeader("download.title", "download.subtitle", content)
        lay.addWidget(self.header)
        self.banner = Banner(content)
        self.banner.action_clicked.connect(self._on_banner_action)
        lay.addWidget(self.banner)

        lay.addWidget(self._build_links_card(content))
        lay.addWidget(self._build_options_card(content))

        self.queue_panel = JobListPanel("download.queue_title", "download.queue_empty", content)
        self.queue_panel.clear_finished_requested.connect(self._on_clear_finished)
        lay.addWidget(self.queue_panel)
        lay.addStretch(1)

    def _build_links_card(self, parent: QWidget) -> Card:
        card = Card("download.links_title", parent)
        self.links_card = card
        # Detected platform(s), right after the "Links" title: next to the box it describes, out of the
        # Analyze/status line (that one reports probe results and errors).
        self.platform_badge = Badge("neutral", card)  # objectName "badge": styled by the badge QSS
        self.platform_badge.hide()
        card.header.insertWidget(1, self.platform_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self.platform_hint = ElidedLabel("", parent=card)
        self.platform_hint.setObjectName("hintLabel")
        self.platform_hint.hide()
        card.header.insertWidget(2, self.platform_hint, 1, Qt.AlignmentFlag.AlignVCenter)
        card.header.setStretch(3, 0)  # the hint takes the free space (elided when narrow)
        row = QHBoxLayout()
        row.setSpacing(16)

        left = QVBoxLayout()
        left.setSpacing(10)
        self.url_edit = QPlainTextEdit(card)
        self.url_edit.setObjectName("urlEdit")
        self.url_edit.setTabChangesFocus(True)
        self.url_edit.setFixedHeight(104)
        self.url_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.url_edit.textChanged.connect(self._on_urls_changed)
        left.addWidget(self.url_edit)
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_paste = QPushButton(card)
        self.btn_paste.clicked.connect(self._paste)
        btns.addWidget(self.btn_paste)
        self.btn_analyze = QPushButton(card)
        self.btn_analyze.clicked.connect(self._analyze)
        btns.addWidget(self.btn_analyze)
        self.btn_cancel = QPushButton(card)  # in place of Analyze while it runs
        self.btn_cancel.clicked.connect(self._cancel_probe)
        self.btn_cancel.hide()
        btns.addWidget(self.btn_cancel)
        self.spinner = Spinner(18, card)
        btns.addWidget(self.spinner)
        self.analyze_status = ElidedLabel("", parent=card)
        self.analyze_status.setObjectName("hintLabel")
        btns.addWidget(self.analyze_status, 1)
        left.addLayout(btns)
        row.addLayout(left, 1)

        self.preview = QFrame(card)
        self.preview.setObjectName("preview")
        self.preview.setFixedWidth(330)
        pv = QVBoxLayout(self.preview)
        pv.setContentsMargins(12, 12, 12, 12)
        self.preview_stack = QStackedWidget(self.preview)
        pv.addWidget(self.preview_stack)

        empty = QWidget(self.preview_stack)
        ev = QVBoxLayout(empty)
        ev.setContentsMargins(4, 4, 4, 4)
        ev.addStretch(1)
        self.preview_empty_icon = QLabel(empty)
        self.preview_empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ev.addWidget(self.preview_empty_icon)
        self.preview_empty = PlainLabel(parent=empty)
        self.preview_empty.setObjectName("emptyState")
        self.preview_empty.setWordWrap(True)
        self.preview_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ev.addWidget(self.preview_empty)
        ev.addStretch(1)
        self.preview_stack.addWidget(empty)

        info = QWidget(self.preview_stack)
        iv = QHBoxLayout(info)
        iv.setContentsMargins(0, 0, 0, 0)
        iv.setSpacing(12)
        self.preview_thumb = QLabel(info)
        self.preview_thumb.setFixedSize(PREVIEW_W, PREVIEW_H)
        iv.addWidget(self.preview_thumb, 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(3)
        self.preview_title = ClampedLabel("", max_lines=2, parent=info)  # never a half-cut 3rd line
        self.preview_title.setObjectName("previewTitle")
        texts.addWidget(self.preview_title)
        self.preview_uploader = ElidedLabel("", parent=info)
        self.preview_uploader.setObjectName("hintLabel")
        texts.addWidget(self.preview_uploader)
        self.preview_duration = PlainLabel(parent=info)
        self.preview_duration.setObjectName("hintLabel")
        texts.addWidget(self.preview_duration)
        texts.addStretch(1)
        iv.addLayout(texts, 1)
        info_outer = QWidget(self.preview_stack)
        io = QVBoxLayout(info_outer)
        io.setContentsMargins(0, 0, 0, 0)
        io.setSpacing(8)
        io.addWidget(info)
        self.preview_formats = PlainLabel(parent=info_outer)
        self.preview_formats.setObjectName("hintLabel")
        self.preview_formats.setWordWrap(True)
        io.addWidget(self.preview_formats)
        io.addStretch(1)
        self.preview_stack.addWidget(info_outer)
        row.addWidget(self.preview, 0)

        card.body.addLayout(row)
        self.notice = Banner(card)
        self.notice.button.setAutoDefault(False)
        self.notice.action_clicked.connect(self._on_notice_action)
        card.body.addWidget(self.notice)
        self.pick_list = PickList(card)  # full width: a row does not fit into the preview box
        self.pick_list.selection_changed.connect(self._sync_footer)
        self.pick_list.picture_ready.connect(self._on_pick_picture)
        card.body.addWidget(self.pick_list)
        return card

    def _build_options_card(self, parent: QWidget) -> Card:
        card = Card("download.options_title", parent)
        self.options_card = card

        # row 1: mode + quality/container or audio format
        r1 = QHBoxLayout()
        r1.setSpacing(10)
        self.mode = SegmentedControl((("video", "download.mode_video", "icons/video.svg"),
                                      ("audio", "download.mode_audio", "icons/music.svg")), card)
        self.mode.changed.connect(self._on_mode_changed)
        r1.addWidget(self.mode)
        r1.addSpacing(14)
        self.lbl_quality = FieldLabel("download.quality", card)
        r1.addWidget(self.lbl_quality)
        self.quality = QComboBox(card)
        self.quality.setMinimumWidth(150)
        fill_combo(self.quality, [(q, f"download.quality_{q}", None) for q in QUALITIES])
        self.quality.currentIndexChanged.connect(self._save_options)
        r1.addWidget(self.quality)
        r1.addSpacing(6)
        self.lbl_container = FieldLabel("download.container", card)
        r1.addWidget(self.lbl_container)
        self.container = QComboBox(card)
        self.container.setMinimumWidth(90)
        fill_combo(self.container, [(c, None, c.upper()) for c in CONTAINERS])
        self.container.currentIndexChanged.connect(self._on_container_changed)
        r1.addWidget(self.container)
        self.lbl_audio = FieldLabel("download.audio_format", card)
        r1.addWidget(self.lbl_audio)
        self.audio_format = QComboBox(card)
        self.audio_format.setMinimumWidth(170)
        fill_combo(self.audio_format, [(v, k, None) for v, k in AUDIO_FORMATS])
        self.audio_format.currentIndexChanged.connect(self._save_options)
        r1.addWidget(self.audio_format)
        r1.addStretch(1)
        card.body.addLayout(r1)

        # row 2: checkboxes (wrap onto a second row when the window is narrow)
        r2 = FlowLayout(h_spacing=22, v_spacing=10)
        self.chk_playlist = QCheckBox(card)
        self.chk_subtitles = QCheckBox(card)
        self.chk_thumbnail = QCheckBox(card)
        self.chk_h264 = QCheckBox(card)  # last: hiding it in Audio mode does not move the others
        self.chk_h264.toggled.connect(self._apply_container_lock)
        for chk in (self.chk_playlist, self.chk_subtitles, self.chk_thumbnail, self.chk_h264):
            chk.toggled.connect(self._save_options)
            r2.addWidget(chk)
        self.chk_playlist.toggled.connect(self._on_playlist_changed)
        card.body.addLayout(r2)

        # rows 3-4: cookies + output folder
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(1, 1)
        self.lbl_cookies = FieldLabel("download.option_cookies", card)
        grid.addWidget(self.lbl_cookies, 0, 0)
        cookies_row = QHBoxLayout()
        cookies_row.setSpacing(6)
        self.cookies = PathPicker("file", placeholder_key="download.cookies_placeholder",
                                  file_filter_key="download.cookies_filter", show_open=False, show_clear=True,
                                  parent=card)
        self.cookies.changed.connect(self._save_options)
        cookies_row.addWidget(self.cookies, 1)
        self.cookies_tip = InfoTip("download.cookies_tooltip", card)
        cookies_row.addWidget(self.cookies_tip)
        grid.addLayout(cookies_row, 0, 1)
        self.lbl_output = FieldLabel("download.output_dir", card)
        grid.addWidget(self.lbl_output, 1, 0)
        self.output = PathPicker("dir", parent=card)
        self.output.changed.connect(self._on_output_changed)
        grid.addWidget(self.output, 1, 1)
        card.body.addLayout(grid)

        # footer: big Download button
        foot = QHBoxLayout()
        foot.setSpacing(12)
        self.footer_hint = PlainLabel(parent=card)
        self.footer_hint.setObjectName("hintLabel")
        self.footer_hint.setWordWrap(True)
        foot.addWidget(self.footer_hint, 1)
        self.btn_download = QPushButton(card)
        self.btn_download.setObjectName("bigButton")
        self.btn_download.setProperty("primary", True)
        self.btn_download.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_download.setMinimumWidth(190)
        self.btn_download.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.btn_download.clicked.connect(self._download)
        foot.addWidget(self.btn_download)
        card.body.addLayout(foot)
        return card

    # ===================================================================== settings
    def _load_settings(self) -> None:
        s = settings.current()
        self._loading = True
        self.mode.set_value(s.download_mode if s.download_mode in ("video", "audio") else "video")
        set_combo_value(self.quality, s.download_quality)
        self._container_choice = s.download_container if s.download_container in CONTAINERS else CONTAINERS[0]
        set_combo_value(self.audio_format, s.audio_format)
        self.chk_playlist.setChecked(s.download_playlist)
        self._subtitles_choice, self._cover_choice = s.download_subtitles, s.embed_thumbnail
        self.chk_subtitles.setChecked(s.download_subtitles)
        self.chk_thumbnail.setChecked(s.embed_thumbnail)
        self.chk_h264.setChecked(s.prefer_h264)
        self.cookies.set_path(s.cookies_file)
        self.output.set_path(str(s.effective_output_dir()))
        self._loading = False
        self._apply_mode()

    def _save_options(self, *_: object) -> None:
        if getattr(self, "_loading", False):
            return
        s = settings.current()
        s.download_mode = self.mode.value()
        s.download_quality = combo_value(self.quality)
        s.download_container = self._container_choice  # never the MP4 forced by the H.264 option
        s.audio_format = combo_value(self.audio_format)
        s.download_playlist = self.chk_playlist.isChecked()
        if self.chk_subtitles.isEnabled():
            self._subtitles_choice = self.chk_subtitles.isChecked()
            self._cover_choice = self.chk_thumbnail.isChecked()
        s.download_subtitles = self._subtitles_choice
        s.embed_thumbnail = self._cover_choice
        s.prefer_h264 = self.chk_h264.isChecked()
        s.cookies_file = self.cookies.path()
        settings.save_current()

    def _on_output_changed(self, value: str) -> None:
        s = settings.current()
        s.output_dir = value
        settings.save_current()
        if not value:
            self.output.set_path(str(s.effective_output_dir()))
        bus().settings_changed.emit("output_dir")

    @Slot(str)
    def _on_settings_changed(self, field: str) -> None:
        if field == "output_dir":
            current = str(settings.current().effective_output_dir())
            if self.output.path() != current:
                self.output.set_path(current)

    def _on_mode_changed(self, _value: str) -> None:
        self._apply_mode()
        self._save_options()

    def _apply_mode(self) -> None:
        video = self.mode.value() == "video"
        for w in (self.lbl_quality, self.quality, self.lbl_container, self.container):
            w.setVisible(video)
        for w in (self.lbl_audio, self.audio_format):
            w.setVisible(not video)
        self.chk_h264.setVisible(video)  # keeps its value while hidden
        self._apply_container_lock()

    def _wants_h264(self) -> bool:
        return self.mode.value() == "video" and self.chk_h264.isChecked()

    def _apply_container_lock(self, *_: object) -> None:
        """H.264 option on: Format shows MP4 and is disabled; off: back to the user's own format."""
        locked = self._wants_h264()
        with QSignalBlocker(self.container):  # not a choice of the user: must not reach the settings
            set_combo_value(self.container, H264_CONTAINER if locked else self._container_choice)
        self.container.setEnabled(not locked)
        self.lbl_container.setEnabled(not locked)

    def _on_container_changed(self, *_: object) -> None:
        if not self._wants_h264():
            self._container_choice = combo_value(self.container)
        self._save_options()

    def _apply_extras_lock(self) -> None:
        """Videos chosen from a page have no subtitles or embedded thumbnail: with nothing else to download, both
        boxes are off and disabled; afterwards they show the user's choice again."""
        locked = bool(self._picks_url) and all(u == self._picks_url for u in self._urls())
        reason = tr("download.pick_no_extras") if locked else ""
        for chk, choice in ((self.chk_subtitles, self._subtitles_choice), (self.chk_thumbnail, self._cover_choice)):
            if chk.isEnabled() == locked:
                with QSignalBlocker(chk):  # not a choice of the user: must not reach the settings
                    chk.setChecked(choice and not locked)
                chk.setEnabled(not locked)
            chk.setToolTip(reason)
            chk.setAccessibleDescription(reason)

    # ===================================================================== readiness
    def _refresh_readiness(self) -> None:
        ready = self._be.has("downloader", "DownloadOptions") and self._be.download_queue() is not None
        if ready and self._queue is None:
            self._connect_queue()
        missing = [n for n in self._be.engines_missing() if n in DOWNLOAD_ENGINES] if ready else []
        if not ready:
            self.banner.show_message(tr("common.module_not_ready", feature=tr("nav.download")), "warning")
        elif missing:
            self.banner.show_message(tr("download.engines_missing", names=", ".join(missing)), "warning",
                                     tr("update.btn_download_engines"))
        else:
            self.banner.hide()
        self._ready = ready
        self.btn_analyze.setEnabled(ready and self._be.has("downloader", "probe") and not self._probing())
        self._sync_footer()

    def _on_banner_action(self) -> None:
        bus().navigate.emit("about")

    def _probing(self) -> bool:
        return self._probe_task is not None and self._probe_task.running

    # ===================================================================== links
    def _urls(self) -> list[str]:
        return split_urls(self.url_edit.toPlainText())

    def _on_urls_changed(self) -> None:
        urls = self._urls()
        self._tickets = {u: t for u, t in self._tickets.items() if u in urls}
        if self._picks_url and self._picks_url not in urls:
            self._drop_picks()
        if self._notice is not None and not self._notice[3] and self._notice[2] not in urls:
            self._set_notice(None)
        self._apply_extras_lock()
        self._sync_footer()
        self._update_platform_label()

    def _on_playlist_changed(self, *_: object) -> None:
        """What the analysis found was for the other choice: nothing of it is shown or passed on any more."""
        guessed = {u for u, ticket in self._tickets.items() if ticket not in ("", PLAIN)}
        self._tickets.clear()
        if self._notice is not None and self._notice[0] == NOT_SCANNED:
            guessed.add(self._notice[2])
            self._set_notice(None)
        if self._picks_url:
            self._drop_picks()
        elif self._preview_url in guessed:  # an ordinary link keeps its preview: it is the same video
            self._forget_analysis()

    def _forget_analysis(self) -> None:
        self._clear_preview()
        self._analyze_text = None
        self.analyze_status.setText("")

    def _update_platform_label(self) -> None:
        """Show the recognised platform(s) of the links; nothing for unknown sites (they may still work)."""
        found = detected_platforms(self._urls())
        self.platform_badge.setVisible(bool(found))
        if not found:
            self.platform_badge.setText("")
            self.platform_badge.setToolTip("")
            self.platform_badge.setAccessibleName("")
            self.platform_hint.setText("")
            self.platform_hint.hide()
            return
        detected = tr("download.platform_detected", names=", ".join(p.name for p in found))
        self.platform_badge.setText(platform_summary(found))
        self.platform_badge.setAccessibleName(detected)
        login = [p.name for p in found if p.needs_login_hint]
        hint = tr("download.platform_login_hint", names=", ".join(login)) if login else ""
        self.platform_badge.setToolTip(f"{detected}\n{hint}" if hint else detected)
        self.platform_badge.setAccessibleDescription(hint)
        self.platform_hint.setText(hint)
        self.platform_hint.setAccessibleName(hint)
        self.platform_hint.setVisible(bool(hint))

    def _sync_footer(self, *_: object) -> None:
        """Hint and Download button; with a pick list the button says how many videos it will download."""
        urls = self._urls()
        hint = tr("download.links_count", count=len(urls)) if urls else tr("download.hint_no_analyze")
        text, enabled = tr("download.btn_download"), getattr(self, "_ready", True)
        if self._picks_url:
            chosen, videos = len(self.pick_list.selected()), self.pick_list.chosen_videos()
            others = sum(1 for u in urls if u != self._picks_url and looks_like_url(u))
            if not chosen:
                enabled = False
                hint = tr("download.pick_choose_one" if self.pick_list.can_select() else "download.pick_none_available")
            elif others:
                text = tr("download.btn_download_items", count=chosen + others)
            else:
                text = tr("download.btn_download_one") if videos == 1 else tr("download.btn_download_videos",
                                                                              count=videos)
        self.footer_hint.setText(hint)
        self.btn_download.setText(text)
        self.btn_download.setEnabled(enabled)

    def _paste(self) -> None:
        text = QGuiApplication.clipboard().text().strip()
        if not text:
            Toast.show_message(self, tr("download.toast_clipboard_empty"), "warning")
            return
        current = self.url_edit.toPlainText().rstrip()
        self.url_edit.setPlainText(f"{current}\n{text}" if current else text)
        cursor = self.url_edit.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.url_edit.setTextCursor(cursor)

    def _analyze(self) -> None:
        urls = self._urls()
        if not urls:
            Toast.show_message(self, tr("download.toast_no_url"), "warning")
            return
        url = urls[0]
        if not looks_like_url(url):
            Toast.show_message(self, tr("error.invalid_url", url=url), "error")
            return
        mod = self._be.module("downloader")
        if mod is None or not hasattr(mod, "probe"):
            Toast.show_message(self, tr("common.module_not_ready", feature=tr("nav.download")), "warning")
            return
        self._cancel_probe()
        self._tickets.pop(url, None)
        self._drop_picks()  # never the videos of another link next to this one
        self._set_notice(None)
        playlist = self.chk_playlist.isChecked()
        cookies = self.cookies.path()

        def work(task: Task) -> tuple[str, Any, bool]:
            info = mod.probe(url, playlist=playlist, cookies_file=cookies, status_cb=task.report,
                             cancel=task.cancel_event)
            return url, info, playlist

        task = Task(work, name="mat-probe-url")
        task.done.connect(self._on_probe_done)
        task.failed.connect(self._on_probe_failed)
        task.progress.connect(self._on_probe_status)
        self._probe_task = task
        self._probe_url = url
        self._probe_phase = "download.analyzing"
        self.spinner.start()
        self._swap_buttons(self.btn_cancel, self.btn_analyze)  # first: a disabled button loses the focus
        self.btn_analyze.setEnabled(False)
        set_prop(self.analyze_status, "status", "")
        self._analyze_text = None
        self.analyze_status.setText(tr(self._probe_phase))
        task.start()

    def _swap_buttons(self, shown: QPushButton, hidden: QPushButton) -> None:
        """Analyze <-> Cancel in the same place; the keyboard focus moves along."""
        focused = self.window().focusWidget() is hidden
        shown.show()
        if focused:
            shown.setFocus(Qt.FocusReason.OtherFocusReason)
        hidden.hide()

    def _end_probe(self) -> None:
        self._probe_task = None
        self._probe_phase = "download.analyzing"
        self.spinner.stop()
        self.btn_analyze.setEnabled(self._ready)
        self._swap_buttons(self.btn_analyze, self.btn_cancel)
        self._retranslate_empty()

    def _cancel_probe(self, *_: object) -> None:
        """Stop the running analysis: the core ends yt-dlp. Whatever still comes from its thread is ignored."""
        if self._probe_task is None:
            return
        self._probe_task.cancel()
        self._end_probe()
        self._analyze_text = lambda: tr("error.cancelled")
        self.analyze_status.setText(self._analyze_text())

    def shutdown(self) -> None:
        """The app quits: end yt-dlp and let the core delete its temporary files (a copy of the cookies among them)."""
        task = self._probe_task
        self._cancel_probe()
        if task is not None:
            task.wait(3)

    @Slot(object)
    def _on_probe_status(self, key: Any) -> None:
        if self.sender() is not self._probe_task or key != SCANNING:
            return
        self._probe_phase = SCANNING
        self.analyze_status.setText(tr(SCANNING))
        self._clear_preview()  # it takes a while: say so instead of showing the previous link
        self._retranslate_empty()

    @Slot(object)
    def _on_probe_done(self, result: Any) -> None:
        if self.sender() is not self._probe_task:
            return  # cancelled, or another link is being analyzed
        url, info, playlist = result
        self._preview_whole_playlist = bool(playlist)
        self._probed[url] = info
        self._end_probe()
        picks = tuple(getattr(info, "picks", ()) or ())
        ticket, notice = getattr(info, "ticket", ""), getattr(info, "notice", "")
        urls = self._urls()
        same = bool(playlist) == self.chk_playlist.isChecked()  # see _on_playlist_changed
        if url not in urls or not same and (picks or notice or ticket not in ("", PLAIN)):  # changed meanwhile
            self._forget_analysis()
            return
        more = len(urls) - 1
        self._analyze_text = (lambda: tr("download.analyzed_more", count=more)) if more > 0 else None
        self.analyze_status.setText(self._analyze_text() if self._analyze_text else "")
        if picks:
            self._show_picks(url, info, picks)
        else:
            self._show_preview(url, info)
        if same:
            self._tickets[url] = ticket
        if notice:
            self._set_notice((notice, {}, url, False))

    @Slot(str, str, object)
    def _on_probe_failed(self, key: str, raw: str, params: dict) -> None:
        if self.sender() is not self._probe_task:
            return
        self._end_probe()
        self._forget_analysis()  # n8: never leave the previous link's info next to this link's error
        if self._probe_url not in self._urls():
            return  # nor this error next to another link
        long = key in NOTICE_ERRORS
        # Re-translated on language switch (n3). A long text goes to the notice below, not beside the buttons.
        self._analyze_text = None if long else lambda: tr_safe(key, **(params or {}))
        text = self._analyze_text() if self._analyze_text else ""
        set_prop(self.analyze_status, "status", "error")
        self.analyze_status.setText(text)
        if long:
            self._set_notice((key, params or {}, self._probe_url, False))
        else:
            Toast.show_message(self, f"{tr('download.analyze_failed')}: {text}", "error")
        log.info("probe failed: %s", raw[:500] if raw else key)

    # ===================================================================== videos found on a page
    def _show_picks(self, url: str, info: Any, picks: Sequence[Any]) -> None:
        """The list, or the usual preview when there is nothing to choose. Either way they download by key."""
        self._picks_url = url
        self.pick_list.set_picks(picks)
        listed = needs_list(picks)
        self.pick_list.setVisible(listed)
        self.preview.setVisible(not listed)
        if listed:
            self._clear_preview()
            if self.window().focusWidget() is self.btn_analyze:  # keyboard: go on in the list
                self.pick_list.focus_list()
            QTimer.singleShot(0, self._reveal_picks)
        else:
            self._show_preview(url, info, picks[0])
        self._apply_extras_lock()
        self._sync_footer()

    def _drop_picks(self) -> None:
        if not self._picks_url:
            return
        self._picks_url = ""
        self.pick_list.clear()
        self.pick_list.hide()
        self.preview.show()
        self._forget_analysis()
        self._apply_extras_lock()
        self._sync_footer()

    def _reveal_picks(self) -> None:
        """Small window: scroll so that the card starts at the top when the list does not fit below it."""
        content, view = self.scroll.widget(), self.scroll.viewport()
        bottom = self.pick_list.mapTo(view, self.pick_list.rect().bottomLeft()).y()
        if self._picks_url and bottom > view.height():
            top = self.links_card.mapTo(content, self.links_card.rect().topLeft()).y()
            self.scroll.verticalScrollBar().setValue(top - 12)

    @Slot(str, QPixmap)
    def _on_pick_picture(self, key: str, pixmap: QPixmap) -> None:
        if self._preview_pick is not None and self._preview_pick.key == key:
            self._set_preview_thumb(pixmap)

    def _set_notice(self, notice: tuple[str, dict, str, bool] | None) -> None:
        self._notice = notice
        if notice is None:
            self.notice.hide()
            return
        key, params, _url, _from_queue = notice
        action = tr("download.btn_analyze_again") if key in REANALYZE_ERRORS else None
        self.notice.show_message(tr_safe(key, **params), "warning", action)

    def _on_notice_action(self) -> None:
        if self._notice is not None:
            self._analyze_again(self._notice[2])

    def _analyze_again(self, url: str) -> None:
        """Put *url* first (only the first link is analyzed), keep the other links, analyze."""
        self.url_edit.setPlainText("\n".join([url, *(u for u in self._urls() if u != url)]))
        self.scroll.verticalScrollBar().setValue(0)
        self.btn_analyze.setFocus(Qt.FocusReason.OtherFocusReason)
        self._analyze()

    # ===================================================================== preview
    def _show_preview(self, url: str, info: Any, pick: Any = None) -> None:
        """*pick*: the only video found on the page; it knows more than *info* does."""
        self._preview_url = url
        self._preview_pick = pick
        title = getattr(info, "title", "") or url
        self.preview_title.setText(title if pick is None else title_text(pick))
        self.preview_uploader.setText(host_text(pick.host) if pick is not None else getattr(info, "uploader", "") or "")
        self._preview_info = info
        self._preview_thumb_url = media_thumbnail(info)
        self._retranslate_preview()
        self._set_preview_thumb(None)
        if self._preview_thumb_url:
            loader().request(self._preview_thumb_url)
        self.preview_stack.setCurrentIndex(1)

    def _clear_preview(self) -> None:
        """Back to the empty "Analyze a link to preview..." state."""
        self._preview_url = ""
        self._preview_info = None
        self._preview_pick = None
        self._preview_thumb_url = None
        self.preview_title.setText("")
        self.preview_uploader.setText("")
        self.preview_duration.setText("")
        self.preview_formats.setText("")
        self.preview_stack.setCurrentIndex(0)

    def _retranslate_preview(self) -> None:
        info = getattr(self, "_preview_info", None)
        if info is None:
            return
        pick = self._preview_pick
        if pick is not None:
            self.preview_title.setText(title_text(pick))
            self.preview_duration.setText(" · ".join(facts(pick)))
            self.preview_formats.setText(tr("download.pick_no_extras"))
            return
        count = getattr(info, "entries", 0)
        # Probed with --no-playlist and still got several items: one post with several videos
        # (Threads / X carousel). yt-dlp downloads all of them, "whole playlist" ticked or not.
        multi = getattr(info, "is_playlist", False) and not getattr(self, "_preview_whole_playlist", True)
        if multi:
            self.preview_duration.setText(tr("download.info_multi_video", count=count))
        elif getattr(info, "is_playlist", False):
            self.preview_duration.setText(tr("download.info_playlist", count=count))
        else:
            self.preview_duration.setText(f"{tr('download.info_duration')}: {format_duration(getattr(info, 'duration', None))}")
        lines = []
        heights = media_heights(info)
        if heights:
            lines.append(f"{tr('download.info_formats')}: {' · '.join(f'{h}p' for h in heights[:6])}")
        if multi:  # full-width, wrapped line: the column next to the thumbnail is too narrow for this
            lines.append(tr("download.info_multi_video_note", count=count))
        self.preview_formats.setText("\n".join(lines))

    def _retranslate_empty(self) -> None:
        self.preview_empty.setText(tr("download.scanning_hint" if self._probe_phase == SCANNING
                                      else "download.preview_empty"))

    def _set_preview_thumb(self, pix: QPixmap | None) -> None:
        dpr = self.devicePixelRatioF() or 1.0
        if pix is None:
            self.preview_thumb.setPixmap(placeholder_pixmap(PREVIEW_W, PREVIEW_H, 8, "icons/video.svg", dpr))
        else:
            self.preview_thumb.setPixmap(cover_pixmap(pix, PREVIEW_W, PREVIEW_H, 8, dpr))

    @Slot(str, QPixmap)
    def _on_thumbnail(self, url: str, pix: QPixmap) -> None:
        if getattr(self, "_preview_info", None) is not None and getattr(self, "_preview_thumb_url", None) == url:
            self._set_preview_thumb(pix)
        for row in self.queue_panel.rows():
            if row.property("thumb_url") == url:
                row.set_thumbnail(pix)

    # ===================================================================== download
    def build_options(self, url: str, pick: Any = None) -> Any:
        """``DownloadOptions`` for *url* from the current UI state.

        *pick*: the video to take from that page. Without one the core may have left a ticket, which says how to
        download this very link; it is passed on unread."""
        mod = self._be.module("downloader")
        s = settings.current()
        values = {
            "url": url,
            "mode": self.mode.value(),
            "quality": combo_value(self.quality),
            "container": combo_value(self.container),
            "audio_format": combo_value(self.audio_format),
            "playlist": self.chk_playlist.isChecked(),
            "subtitles": self.chk_subtitles.isChecked(),
            "subtitle_langs": s.subtitle_langs,
            "embed_thumbnail": self.chk_thumbnail.isChecked(),
            "prefer_h264": self._wants_h264(),
            "cookies_file": self.cookies.path(),
            "output_dir": Path(self.output.path() or paths.default_output_dir()),
            "filename_template": s.filename_template,
            "rate_limit": s.rate_limit,
            "ticket": self._tickets.get(url, "") if pick is None else "",
        }
        if pick is not None:
            values |= {"pick": pick.key, "pick_url": pick.own_url, "playlist": False, "subtitles": False,
                       "embed_thumbnail": False}
        return mod.DownloadOptions(**values)

    def _download(self) -> None:
        urls = self._urls()
        if not urls:
            Toast.show_message(self, tr("download.toast_no_url"), "warning")
            self.url_edit.setFocus()
            return
        invalid = [u for u in urls if not looks_like_url(u)]
        valid = [u for u in urls if looks_like_url(u)]
        if invalid:
            Toast.show_message(self, tr("error.invalid_url", url=invalid[0]), "error")
        if not valid:
            return
        queue = self._be.download_queue()
        if queue is None or not self._be.has("downloader", "DownloadOptions"):
            Toast.show_message(self, tr("common.module_not_ready", feature=tr("nav.download")), "warning")
            return
        out_dir = Path(self.output.path() or paths.default_output_dir())
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            Toast.show_message(self, tr("error.output_dir", path=str(out_dir)), "error")
            return
        jobs: list[tuple[str, Any]] = []
        for url in valid:
            if url == self._picks_url:
                chosen = self.pick_list.selected()
                self._pick_titles |= {(url, p.key): (title_text(p), self.pick_list.picture(p.key)) for p in chosen}
                jobs += [(url, p) for p in chosen]
            else:
                jobs.append((url, None))
        added = 0
        for url, pick in jobs:
            try:
                queue.add(self.build_options(url, pick))
                added += 1
            except Exception as exc:  # noqa: BLE001 - core validation errors -> toast
                key = getattr(exc, "key", "error.generic")
                params = getattr(exc, "params", {}) or {}
                log.warning("cannot queue %s: %s", url, exc)
                Toast.show_message(self, tr_safe(key, **params), "error")
        if added:
            key = "download.toast_added" if not self._picks_url else "download.toast_added_items"
            Toast.show_message(self, tr(key, count=added), "success")
            self._set_notice(None)
            remaining = "\n".join(invalid)
            self.url_edit.setPlainText(remaining)

    # ===================================================================== queue
    def _connect_queue(self) -> None:
        queue = self._be.download_queue()
        if queue is None or queue is self._queue:
            return
        self._queue = queue
        queue.job_added.connect(self._on_job_added)
        queue.job_started.connect(self._on_job_started)
        queue.job_finished.connect(self._on_job_finished)

    @Slot(str, object)
    def _on_job_added(self, job_id: str, job: Any) -> None:
        opts = getattr(job, "options", None)
        url = getattr(opts, "url", "") if opts is not None else ""
        info = self._probed.get(url)
        title = (getattr(info, "title", "") if info is not None else "") or getattr(job, "title", "") or url or job_id
        picked = self._pick_titles.get((url, getattr(opts, "pick", "")))
        if picked is not None:
            title = picked[0]
        row = DownloadRow(job_id, title, url, getattr(opts, "output_dir", None), self.queue_panel)
        row.set_media(str(getattr(opts, "mode", "video")))
        row.cancel_requested.connect(self._on_cancel)
        row.retry_requested.connect(self._on_retry)
        row.remove_requested.connect(self._on_remove)
        row.bind(job)
        job.finished.connect(self._on_job_done_path)
        job.failed.connect(self._on_job_failed_key)
        if picked is not None and picked[1] is not None:
            row.set_thumbnail(picked[1])
        thumb_url = media_thumbnail(info) if info is not None else None
        if thumb_url:
            row.setProperty("thumb_url", thumb_url)
            cached = loader().cached(thumb_url)
            if cached is not None:
                row.set_thumbnail(cached)
            else:
                loader().request(thumb_url)
        self.queue_panel.add_row(row)

    @Slot(str)
    def _on_job_started(self, job_id: str) -> None:
        row = self.queue_panel.row(job_id)
        if row is not None:
            row.set_started()

    @Slot(str, str)
    def _on_job_finished(self, job_id: str, state: str) -> None:
        row = self.queue_panel.row(job_id)
        if row is not None:
            row.set_state(state)
        self.queue_panel.refresh()

    @Slot(str)
    def _on_job_done_path(self, out_path: str) -> None:
        row = self.queue_panel.row(getattr(self.sender(), "job_id", ""))  # bound first: it already knows how it ended
        if row is not None and row.partial:
            Toast.show_message(self, row.note_text(), "warning")
        else:
            Toast.show_message(self, tr("download.toast_done", name=os.path.basename(out_path) or out_path), "success")
        self.queue_panel.refresh()

    @Slot(str, str)
    def _on_job_failed_key(self, key: str, _raw: str) -> None:
        job = self.sender()
        params = getattr(job, "error_params", None)
        reason = tr_safe(key, **(params if isinstance(params, dict) else {}))
        # The download succeeded, only the H.264 conversion failed (also: disk full while converting):
        # "Download failed:" would be wrong.
        downloaded = key == errors.H264_FAILED or bool(getattr(job, "conversion_failed", False))
        text = reason if downloaded else tr("download.toast_failed", reason=reason)
        Toast.show_message(self, text, "error")
        # The row says it too: never in place of a warning about a link still in the box.
        if key in REANALYZE_ERRORS and (self._notice is None or self._notice[0] in NOTICE_ERRORS):
            url = getattr(getattr(job, "options", None), "url", "")
            self._set_notice((key, params if isinstance(params, dict) else {}, url, True))
        self.queue_panel.refresh()

    def _on_cancel(self, job_id: str) -> None:
        if self._queue is not None:
            self._queue.cancel(job_id)

    def _on_retry(self, job_id: str) -> None:
        if self._queue is None:
            return
        row = self.queue_panel.row(job_id)
        if isinstance(row, DownloadRow) and row.error_key in REANALYZE_ERRORS:
            self._analyze_again(row.url)  # the same job would only fail again
            return
        try:
            self._queue.retry(job_id)
        except Exception:  # noqa: BLE001
            log.exception("retry failed")
            Toast.show_message(self, tr("error.generic"), "error")
            return
        self._on_remove(job_id)

    def _on_remove(self, job_id: str) -> None:
        if self._queue is not None:
            try:
                self._queue.remove(job_id)
            except Exception:  # noqa: BLE001 - running jobs cannot be removed
                log.info("cannot remove %s from queue", job_id)
                return
        self.queue_panel.remove_row(job_id)

    def _on_clear_finished(self, ids: list) -> None:
        for job_id in ids:
            self._on_remove(job_id)

    # ===================================================================== i18n / theme
    def retranslate(self) -> None:
        """Refresh every visible string from the active language."""
        self.header.retranslate()
        self.links_card.retranslate()
        self.options_card.retranslate()
        self.url_edit.setPlaceholderText(tr("download.url_placeholder"))
        self.btn_paste.setText(tr("download.btn_paste"))
        self.btn_analyze.setText(tr("download.btn_analyze"))
        self.btn_cancel.setText(tr("download.btn_cancel"))
        self._retranslate_empty()
        self.mode.retranslate()
        for lbl in (self.lbl_quality, self.lbl_container, self.lbl_audio, self.lbl_cookies, self.lbl_output):
            lbl.retranslate()
        retranslate_combo(self.quality)
        retranslate_combo(self.audio_format)
        self.chk_playlist.setText(tr("download.option_playlist"))
        self.chk_subtitles.setText(tr("download.option_subtitles"))
        self.chk_thumbnail.setText(tr("download.option_thumbnail"))
        self.chk_h264.setText(tr("download.option_h264"))
        self.chk_h264.setAccessibleName(tr("download.option_h264"))
        h264_tip = tr("download.option_h264_tooltip")
        self.chk_h264.setToolTip(h264_tip)
        self.chk_h264.setAccessibleDescription(h264_tip.replace("\n", " "))
        self.cookies.retranslate()
        self.cookies_tip.retranslate()
        self.output.retranslate()
        self.queue_panel.retranslate()
        self._retranslate_preview()
        self.pick_list.retranslate()
        self._set_notice(self._notice)
        self._apply_extras_lock()
        if self._probing():
            self.analyze_status.setText(tr(self._probe_phase))
        elif getattr(self, "_analyze_text", None) is not None:
            self.analyze_status.setText(self._analyze_text())
        if self.banner.isVisible() or not getattr(self, "_ready", True):
            self._refresh_readiness()
        self._sync_footer()
        self._update_platform_label()

    def on_theme_changed(self, *_: object) -> None:
        set_icon(self.btn_paste, "icons/paste.svg", "fg", 16)
        set_icon(self.btn_analyze, "icons/search.svg", "fg", 16)
        set_icon(self.btn_download, "icons/download.svg", "accent_fg", 18)
        self.preview_empty_icon.setPixmap(
            theme.tinted_icon("icons/link.svg", theme.manager().color("fg_muted"), 56).pixmap(28, 28))
        self.mode.on_theme_changed()
        self.cookies.on_theme_changed()
        self.cookies_tip.on_theme_changed()
        self.output.on_theme_changed()
        self.banner.on_theme_changed()
        self.notice.on_theme_changed()
        self.pick_list.on_theme_changed()
        self.queue_panel.on_theme_changed()
        if self._preview_pick is not None:
            self._set_preview_thumb(self.pick_list.picture(self._preview_pick.key))
            return
        url = getattr(self, "_preview_thumb_url", None) if getattr(self, "_preview_info", None) is not None else None
        self._set_preview_thumb(loader().cached(url) if url else None)
