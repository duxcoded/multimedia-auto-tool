"""ConvertPage: drop files -> probe (worker) -> Video/Audio settings -> queue of JobRows.

Core contract (01-architecture section 4-5): ``converter.probe_file / ConvertOptions /
ConvertQueue / crf_for_quality`` and ``hwaccel.cached / detect`` (via ``Backend.detect_hw``). Probing and HW
detection run in :class:`~mat.ui.workers.Task` threads. Pure decisions (badges, upsample
warning, allowed sample rates) live in :mod:`mat.ui.convert_logic`.
"""

from __future__ import annotations

import dataclasses
import logging
import os
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Slot
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from mat.core import settings, theme
from mat.core.i18n import tr
from mat.ui import convert_logic as logic
from mat.ui.backend import backend
from mat.ui.bus import bus
from mat.ui.widgets.common import (
    Badge,
    Banner,
    Card,
    FieldLabel,
    PageHeader,
    PathPicker,
    PlainLabel,
    Spinner,
    combo_value,
    fill_combo,
    format_duration,
    format_size,
    parse_timecode,
    retranslate_combo,
    set_combo_enabled_values,
    set_combo_value,
    set_icon,
    set_prop,
    tr_safe,
)
from mat.ui.widgets.drop_area import DropArea
from mat.ui.widgets.job_list import JobListPanel
from mat.ui.widgets.job_row import JobRow
from mat.ui.widgets.pair_grid import PairGrid
from mat.ui.widgets.toast import Toast
from mat.ui.workers import Task

log = logging.getLogger("mat.ui.convert")

CONVERT_ENGINES = ("ffmpeg", "ffprobe")
COLUMNS = ("convert.col_name", "convert.col_format", "convert.col_details", "convert.col_duration", "convert.col_size", "")
MAX_TABLE_ROWS = 6
ROW_H = 34
DEFAULT_QUALITY = 50
QUALITY_FIELD = "convert_quality"  # Settings field (core, pending); persisted only once it exists


def _sr_label(value: str) -> tuple[str | None, str | None]:
    if value == "keep":
        return "convert.sample_rate_keep", None
    khz = int(value) / 1000
    return None, f"{khz:g} kHz"


class ConvertPage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._be = backend()
        self._sources: dict[str, Any] = {}  # path -> FileInfo | None (probing) | False (probe unavailable)
        self._order: list[str] = []
        self._probe_batches = 0
        self._hw_task: Task | None = None
        self._caps: Any = None
        self._hw_state = "idle"  # idle | detecting | done | unavailable
        self._queue: Any = None
        self._build()
        self._load_settings()
        self._connect_queue()
        self._refresh_readiness()
        self.retranslate()
        self.on_theme_changed()
        theme.manager().themeChanged.connect(self.on_theme_changed)
        bus().settings_changed.connect(self._on_settings_changed)
        self._sync_sources()  # empty list: hide table, counter and Clear list
        bus().hw_caps_changed.connect(self._on_hw_caps_changed)
        bus().hw_detect_requested.connect(self._on_hw_detect_requested)
        bus().engines_changed.connect(self._refresh_readiness)

    # ===================================================================== build
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(self)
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

        self.header = PageHeader("convert.title", "convert.subtitle", content)
        lay.addWidget(self.header)
        self.banner = Banner(content)
        self.banner.action_clicked.connect(lambda: bus().navigate.emit("about"))
        lay.addWidget(self.banner)
        lay.addWidget(self._build_sources_card(content))
        lay.addWidget(self._build_output_card(content))
        self.queue_panel = JobListPanel("convert.queue_title", "convert.queue_empty", content)
        self.queue_panel.clear_finished_requested.connect(self._on_clear_finished)
        lay.addWidget(self.queue_panel)
        lay.addStretch(1)

    def _build_sources_card(self, parent: QWidget) -> Card:
        card = Card("convert.sources_title", parent)
        self.sources_card = card
        self.source_count = Badge("neutral", card)
        card.header.insertWidget(1, self.source_count)
        self.probe_spinner = Spinner(16, card)
        card.header.insertWidget(2, self.probe_spinner)
        self.btn_clear_sources = QPushButton(card)
        self.btn_clear_sources.setProperty("flat", True)
        self.btn_clear_sources.clicked.connect(self.clear_sources)
        card.header.addWidget(self.btn_clear_sources)

        self.drop = DropArea(card)
        self.drop.paths_added.connect(self.add_paths)
        card.body.addWidget(self.drop)

        self.table = QTableWidget(0, len(COLUMNS), card)
        self.table.setObjectName("sourceTable")
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(ROW_H)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.setWordWrap(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3, 4):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(5, 40)
        hdr.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.itemSelectionChanged.connect(self._update_audio_hints)
        card.body.addWidget(self.table)
        return card

    def _build_output_card(self, parent: QWidget) -> Card:
        card = Card("convert.output_title", parent)
        self.output_card = card
        self.tabs = QTabWidget(card)
        self.tabs.setObjectName("convertTabs")
        self.tabs.setDocumentMode(False)
        self.tabs.addTab(self._build_video_tab(), "")
        self.tabs.addTab(self._build_audio_tab(), "")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        card.body.addWidget(self.tabs)

        out_row = QHBoxLayout()
        out_row.setSpacing(12)
        self.lbl_output = FieldLabel("convert.output_dir", card)
        out_row.addWidget(self.lbl_output)
        self.output = PathPicker("dir", placeholder_key="convert.output_same_folder", show_clear=True, parent=card)
        self.output.changed.connect(self._on_output_changed)
        out_row.addWidget(self.output, 1)
        card.body.addLayout(out_row)

        foot = QHBoxLayout()
        foot.setSpacing(12)
        self.footer_hint = PlainLabel(parent=card)
        self.footer_hint.setObjectName("hintLabel")
        self.footer_hint.setWordWrap(True)
        foot.addWidget(self.footer_hint, 1)
        self.btn_convert = QPushButton(card)
        self.btn_convert.setObjectName("bigButton")
        self.btn_convert.setProperty("primary", True)
        self.btn_convert.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_convert.setMinimumWidth(190)
        self.btn_convert.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.btn_convert.clicked.connect(self._convert)
        foot.addWidget(self.btn_convert)
        card.body.addLayout(foot)
        return card

    def _build_video_tab(self) -> QWidget:
        tab = PairGrid()
        tab.setObjectName("tabPage")
        self.video_grid = tab
        self.lbl_vpreset = FieldLabel("convert.preset", tab)
        self.vpreset = QComboBox(tab)
        fill_combo(self.vpreset, [(p, f"convert.preset.{p}", None) for p in logic.VIDEO_PRESETS])
        self.vpreset.currentIndexChanged.connect(self._on_video_preset_changed)
        tab.add(self.lbl_vpreset, self.vpreset)
        self.lbl_resolution = FieldLabel("convert.resolution", tab)
        self.resolution = QComboBox(tab)
        fill_combo(self.resolution, [(r, f"convert.resolution_{r}", None) for r in logic.RESOLUTIONS])
        tab.add(self.lbl_resolution, self.resolution)

        self.lbl_fps = FieldLabel("convert.fps", tab)
        self.fps = QComboBox(tab)
        fill_combo(self.fps, [("keep", "convert.fps_keep", None)] + [(f, None, f"{f} fps") for f in logic.FPS_VALUES[1:]])
        tab.add(self.lbl_fps, self.fps)

        self.lbl_quality = FieldLabel("convert.quality", tab)
        qbox = QVBoxLayout()
        qbox.setSpacing(2)
        self.quality = QSlider(Qt.Orientation.Horizontal, tab)
        self.quality.setRange(0, 100)
        self.quality.setValue(DEFAULT_QUALITY)
        self.quality.setPageStep(10)
        self.quality.valueChanged.connect(self._update_quality_hint)
        qbox.addWidget(self.quality)
        qlabels = QHBoxLayout()
        self.lbl_q_small = PlainLabel(parent=tab)
        self.lbl_q_mid = PlainLabel(parent=tab)
        self.lbl_q_high = PlainLabel(parent=tab)
        for lbl, align in ((self.lbl_q_small, Qt.AlignmentFlag.AlignLeft), (self.lbl_q_mid, Qt.AlignmentFlag.AlignHCenter),
                           (self.lbl_q_high, Qt.AlignmentFlag.AlignRight)):
            lbl.setObjectName("scaleLabel")
            lbl.setAlignment(align | Qt.AlignmentFlag.AlignTop)
            lbl.setWordWrap(True)  # narrow window + Vietnamese: wrap instead of widening the form
            qlabels.addWidget(lbl, 1)
        qbox.addLayout(qlabels)
        tab.add(self.lbl_quality, qbox, label_top=True)

        self.lbl_hw = FieldLabel("convert.hw_accel", tab)
        hw_box = QVBoxLayout()
        hw_box.setSpacing(4)
        hw = QHBoxLayout()
        hw.setSpacing(10)
        self.chk_hw = QCheckBox(tab)
        self.chk_hw.toggled.connect(self._on_hw_toggled)
        hw.addWidget(self.chk_hw)
        self.hw_spinner = Spinner(16, tab)
        hw.addWidget(self.hw_spinner)
        hw.addStretch(1)
        hw_box.addLayout(hw)
        self.hw_status = PlainLabel(parent=tab)
        self.hw_status.setObjectName("hintLabel")
        self.hw_status.setWordWrap(True)
        hw_box.addWidget(self.hw_status)
        tab.add(self.lbl_hw, hw_box, full=True, label_top=True)

        self.lbl_trim = FieldLabel("convert.trim", tab)
        trim_box = QVBoxLayout()
        trim_box.setSpacing(4)
        trim = QHBoxLayout()
        trim.setSpacing(8)
        self.lbl_trim_from = PlainLabel(parent=tab)
        trim.addWidget(self.lbl_trim_from)
        self.trim_start = QLineEdit(tab)
        self.trim_start.setFixedWidth(112)
        self.trim_start.editingFinished.connect(self._validate_trim)
        trim.addWidget(self.trim_start)
        trim.addSpacing(8)
        self.lbl_trim_to = PlainLabel(parent=tab)
        trim.addWidget(self.lbl_trim_to)
        self.trim_end = QLineEdit(tab)
        self.trim_end.setFixedWidth(112)
        self.trim_end.editingFinished.connect(self._validate_trim)
        trim.addWidget(self.trim_end)
        trim.addStretch(1)
        trim_box.addLayout(trim)
        self.trim_hint = PlainLabel(parent=tab)
        self.trim_hint.setObjectName("hintLabel")
        self.trim_hint.setWordWrap(True)
        trim_box.addWidget(self.trim_hint)
        tab.add(self.lbl_trim, trim_box, full=True, label_top=True)
        tab.finish()
        return tab

    def _build_audio_tab(self) -> QWidget:
        tab = PairGrid()
        tab.setObjectName("tabPage")
        self.audio_grid = tab
        self.lbl_apreset = FieldLabel("convert.preset", tab)
        self.apreset = QComboBox(tab)
        fill_combo(self.apreset, [(p, f"convert.preset.{p}", None) for p in logic.AUDIO_PRESETS])
        self.apreset.currentIndexChanged.connect(self._on_audio_preset_changed)
        tab.add(self.lbl_apreset, self.apreset)

        self.lbl_sr = FieldLabel("convert.sample_rate", tab)
        self.sample_rate = QComboBox(tab)
        fill_combo(self.sample_rate, [(v, *_sr_label(v)) for v in logic.SAMPLE_RATES])
        self.sample_rate.currentIndexChanged.connect(self._update_audio_hints)
        tab.add(self.lbl_sr, self.sample_rate)

        self.lbl_bd = FieldLabel("convert.bit_depth", tab)
        self.bit_depth = QComboBox(tab)
        fill_combo(self.bit_depth, [("keep", "convert.bit_depth_keep", None)]
                   + [(b, None, f"{b}-bit") for b in logic.BIT_DEPTHS[1:]])
        self.bit_depth.currentIndexChanged.connect(self._update_audio_hints)
        tab.add(self.lbl_bd, self.bit_depth)

        self.chk_loudnorm = QCheckBox(tab)
        tab.add(None, self.chk_loudnorm)

        self.lbl_quality_badges = FieldLabel("convert.audio_quality", tab)
        badges = QHBoxLayout()
        badges.setSpacing(8)
        self.badge_lossless = Badge("lossless", tab)
        self.badge_hires = Badge("hires", tab)
        self.badge_lossy = Badge("neutral", tab)
        badges.addWidget(self.badge_lossless)
        badges.addWidget(self.badge_hires)
        badges.addWidget(self.badge_lossy)
        self.hires_hint = PlainLabel(parent=tab)
        self.hires_hint.setObjectName("hintLabel")
        self.hires_hint.setWordWrap(True)
        badges.addWidget(self.hires_hint, 1)
        tab.add(self.lbl_quality_badges, badges, full=True)

        self.upsample_banner = Banner(tab)
        tab.add(None, self.upsample_banner, full=True)
        tab.finish()
        return tab

    # ===================================================================== settings
    def _load_settings(self) -> None:
        s = settings.current()
        saved_q = getattr(s, QUALITY_FIELD, None)
        if isinstance(saved_q, int) and 0 <= saved_q <= 100:
            self.quality.blockSignals(True)
            self.quality.setValue(saved_q)
            self.quality.blockSignals(False)
        if not set_combo_value(self.vpreset, s.last_video_preset):
            set_combo_value(self.vpreset, "mp4_h264")
        if not set_combo_value(self.apreset, s.last_audio_preset):
            set_combo_value(self.apreset, "mp3_320")
        self.chk_hw.setChecked(s.hw_accel)
        self.output.set_path(s.convert_output_dir)
        self._on_video_preset_changed()
        self._on_audio_preset_changed()

    def _on_output_changed(self, value: str) -> None:
        settings.current().convert_output_dir = value
        settings.save_current()
        bus().settings_changed.emit("convert_output_dir")

    @Slot(str)
    def _on_settings_changed(self, field: str) -> None:
        s = settings.current()
        if field == "convert_output_dir" and self.output.path() != s.convert_output_dir:
            self.output.set_path(s.convert_output_dir)
        elif field == "hw_accel":
            self.chk_hw.setChecked(s.hw_accel and self.chk_hw.isEnabled())
        elif field == "convert_quality" and self.quality.value() != s.convert_quality:  # changed on the Merge page
            self.quality.blockSignals(True)
            self.quality.setValue(s.convert_quality)
            self.quality.blockSignals(False)
            self.quality.setToolTip(str(s.convert_quality))  # _update_quality_hint did not run

    def _on_tab_changed(self, _index: int) -> None:
        self._update_footer_hint()

    # ===================================================================== readiness
    def _refresh_readiness(self) -> None:
        ready = self._be.has("converter", "ConvertOptions") and self._be.convert_queue() is not None
        if ready and self._queue is None:
            self._connect_queue()
        missing = [n for n in self._be.engines_missing() if n in CONVERT_ENGINES] if ready else []
        if not ready:
            self.banner.show_message(tr("common.module_not_ready", feature=tr("nav.convert")), "warning")
        elif missing:
            self.banner.show_message(tr("download.engines_missing", names=", ".join(missing)), "warning",
                                     tr("update.btn_download_engines"))
        else:
            self.banner.hide()
        self._ready = ready
        self.btn_convert.setEnabled(ready)
        self._update_footer_hint()

    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        if self._hw_state == "idle":
            self.detect_hw(force=False)

    # ===================================================================== hardware
    def detect_hw(self, force: bool = False) -> None:
        """Read cached HW caps or detect them (worker thread)."""
        if not self._be.can_detect_hw():
            self._hw_state = "unavailable"
            self._caps = None
            self._apply_hw()
            return
        if self._hw_task is not None and self._hw_task.running:
            return
        be = self._be

        def work(_t: Task) -> Any:
            return be.detect_hw(force)  # (caps, fresh); ~5 s on the first run

        self._hw_state = "detecting"
        self._apply_hw()
        task = Task(work, name="mat-hw-detect")
        task.done.connect(self._on_hw_done)
        task.failed.connect(self._on_hw_failed)
        self._hw_task = task
        task.start()

    def _share_caps(self, caps: Any) -> None:
        """Hand the detected caps to the queue so jobs do not detect again (``ConvertQueue.caps``)."""
        queue = self._be.convert_queue()
        if queue is not None and hasattr(queue, "caps") and caps is not None:
            try:
                queue.caps = caps
            except Exception:  # noqa: BLE001
                log.exception("cannot set queue caps")

    @Slot(object)
    def _on_hw_done(self, result: Any) -> None:
        self._hw_task = None
        caps, fresh = result
        if fresh:
            self._be.remember_hw_caps(caps)  # GUI thread: settings.hw_caps_cache + save
        self._caps = caps
        self._share_caps(caps)
        self._hw_state = "done"
        self._apply_hw()
        bus().hw_caps_changed.emit(caps)

    @Slot(str, str, object)
    def _on_hw_failed(self, key: str, raw: str, _params: dict) -> None:
        self._hw_task = None
        self._caps = None
        self._hw_state = "done"
        log.info("hw detection failed: %s %s", key, raw[:300])
        self._apply_hw()
        bus().hw_caps_changed.emit(None)  # pages waiting on hw_detect_requested stop waiting

    @Slot()
    def _on_hw_detect_requested(self) -> None:
        """The Merge page needs the caps. One detection for the whole app: start it if nobody did, else
        answer with what we have (a running detection answers when it ends)."""
        if self._hw_state == "idle":
            self.detect_hw(force=False)
        elif self._hw_state in ("done", "unavailable"):
            bus().hw_caps_changed.emit(self._caps)

    @Slot(object)
    def _on_hw_caps_changed(self, caps: Any) -> None:
        if caps is not self._caps:
            self._caps = caps
            self._share_caps(caps)
            self._hw_state = "done"
            self._apply_hw()

    def _apply_hw(self) -> None:
        state = self._hw_state
        preset = combo_value(self.vpreset)
        encoder = logic.hw_encoder_for(self._caps, preset)
        if state == "detecting":
            self.hw_spinner.start()
            self.hw_status.setText(tr("convert.hw_detecting"))
            self.chk_hw.setEnabled(False)
            return
        self.hw_spinner.stop()
        if state == "unavailable":
            self.hw_status.setText(tr("common.module_not_ready", feature=tr("convert.hw_accel")))
            self.chk_hw.setEnabled(False)
            self.chk_hw.setChecked(False)
            return
        summary = logic.hw_summary(self._caps)
        if not summary:
            self.hw_status.setText(tr("convert.hw_none") if state == "done" else tr("convert.hw_accel_hint"))
            self.chk_hw.setEnabled(False)
            self.chk_hw.blockSignals(True)
            self.chk_hw.setChecked(False)
            self.chk_hw.blockSignals(False)
            return
        if encoder is None:
            self.hw_status.setText(tr("convert.hw_not_for_preset", name=summary))
            self.chk_hw.setEnabled(False)
            return
        self.chk_hw.setEnabled(True)
        self.chk_hw.blockSignals(True)
        self.chk_hw.setChecked(settings.current().hw_accel)
        self.chk_hw.blockSignals(False)
        self.hw_status.setText(tr("convert.hw_found", name=f"{summary} → {encoder}"))

    def _on_hw_toggled(self, checked: bool) -> None:
        if self.chk_hw.isEnabled():
            settings.current().hw_accel = checked
            settings.save_current()
            bus().settings_changed.emit("hw_accel")

    # ===================================================================== presets
    def _on_video_preset_changed(self, *_: object) -> None:
        preset = combo_value(self.vpreset)
        is_gif = preset == "gif"
        self.quality.setEnabled(not is_gif)
        for lbl in (self.lbl_q_small, self.lbl_q_mid, self.lbl_q_high):
            lbl.setEnabled(not is_gif)
        settings.current().last_video_preset = preset
        settings.save_current()
        self._apply_hw()

    def _on_audio_preset_changed(self, *_: object) -> None:
        preset = combo_value(self.apreset)
        allowed_sr = logic.ALLOWED_SAMPLE_RATES.get(preset, logic.SAMPLE_RATES)
        set_combo_enabled_values(self.sample_rate, allowed_sr)
        if combo_value(self.sample_rate) not in allowed_sr:
            set_combo_value(self.sample_rate, "keep")
        allowed_bd = logic.ALLOWED_BIT_DEPTHS.get(preset)
        self.bit_depth.setEnabled(allowed_bd is not None)
        self.lbl_bd.setEnabled(allowed_bd is not None)
        set_combo_enabled_values(self.bit_depth, allowed_bd)
        if allowed_bd is None or combo_value(self.bit_depth) not in allowed_bd:
            set_combo_value(self.bit_depth, "keep")
        settings.current().last_audio_preset = preset
        settings.save_current()
        self._update_audio_hints()

    def _source_audio(self) -> list[logic.SourceAudio]:
        selected = {self.table.item(i.row(), 0).data(Qt.ItemDataRole.UserRole)
                    for i in self.table.selectionModel().selectedRows()} if self.table.rowCount() else set()
        out = []
        for path in self._order:
            info = self._sources.get(path)
            if info and (not selected or path in selected):
                out.append(logic.SourceAudio.from_info(info))
        return out

    def _update_audio_hints(self, *_: object) -> None:
        preset = combo_value(self.apreset)
        sr = combo_value(self.sample_rate) or "keep"
        bd = combo_value(self.bit_depth) or "keep"
        sources = self._source_audio()
        lossless, hires = logic.audio_badges(preset, sr, bd, sources)
        self.badge_lossless.setVisible(lossless)
        self.badge_hires.setVisible(hires)
        self.badge_lossy.setVisible(not lossless)
        if lossless and not hires:
            self.hires_hint.setText(tr("convert.hires_hint"))
        else:
            self.hires_hint.setText("")
        codec = logic.upsample_warning(preset, sr, bd, sources)
        if codec:
            self.upsample_banner.show_message(tr("convert.warn_upsample", codec=codec), "warning")
        else:
            self.upsample_banner.hide()

    def _update_quality_hint(self, value: int) -> None:
        self.quality.setToolTip(f"{value}")
        cfg = settings.current()
        if hasattr(cfg, QUALITY_FIELD) and getattr(cfg, QUALITY_FIELD) != value:
            setattr(cfg, QUALITY_FIELD, int(value))
            settings.save_current()
            bus().settings_changed.emit(QUALITY_FIELD)  # the Merge page shares the slider value

    def _validate_trim(self) -> bool:
        ok = True
        for edit in (self.trim_start, self.trim_end):
            try:
                parse_timecode(edit.text())
                set_prop(edit, "invalid", False)
            except ValueError:
                set_prop(edit, "invalid", True)
                ok = False
        if ok:
            start = parse_timecode(self.trim_start.text())
            end = parse_timecode(self.trim_end.text())
            if start is not None and end is not None and end <= start:
                set_prop(self.trim_end, "invalid", True)
                ok = False
        return ok

    # ===================================================================== sources
    def add_paths(self, paths_in: list) -> None:
        files: list[str] = []
        for raw in paths_in:
            p = Path(raw)
            if p.is_dir():
                for root, _dirs, names in os.walk(p):
                    for name in sorted(names):
                        if logic.is_media_file(name):
                            files.append(os.path.join(root, name))
            elif p.is_file() or not p.exists():
                files.append(str(p))
        new = [f for f in files if f not in self._sources]
        if not new:
            if paths_in:
                Toast.show_message(self, tr("convert.toast_no_new_files"), "info")
            return
        for f in new:
            self._sources[f] = None
            self._order.append(f)
            self._append_row(f)
        self._probe(new)
        self._sync_sources()
        Toast.show_message(self, tr("convert.toast_added", count=len(new)), "success")

    def _append_row(self, path: str) -> None:
        r = self.table.rowCount()
        self.table.insertRow(r)
        name = QTableWidgetItem(os.path.basename(path))
        name.setData(Qt.ItemDataRole.UserRole, path)
        name.setToolTip(path)
        self.table.setItem(r, 0, name)
        for c in range(1, 5):
            self.table.setItem(r, c, QTableWidgetItem("…"))
        btn = QToolButton(self.table)
        btn.setObjectName("rowAction")
        btn.setProperty("path", path)
        btn.setToolTip(tr("common.remove"))
        set_icon(btn, "icons/close.svg", "fg_muted", 14)
        btn.clicked.connect(self._on_remove_source_clicked)
        self.table.setCellWidget(r, 5, btn)

    def _row_of(self, path: str) -> int:
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == path:
                return r
        return -1

    def _on_remove_source_clicked(self) -> None:
        btn = self.sender()
        path = btn.property("path") if btn is not None else None
        if path:
            self.remove_source(str(path))

    def remove_source(self, path: str) -> None:
        r = self._row_of(path)
        if r >= 0:
            self.table.removeRow(r)
        self._sources.pop(path, None)
        if path in self._order:
            self._order.remove(path)
        self._sync_sources()

    def clear_sources(self) -> None:
        self.table.setRowCount(0)
        self._sources.clear()
        self._order.clear()
        self._sync_sources()

    def _sync_sources(self) -> None:
        n = len(self._order)
        self.table.setVisible(n > 0)
        self.btn_clear_sources.setVisible(n > 0)
        self.source_count.setVisible(n > 0)
        self.source_count.setText(str(n))
        visible_rows = min(max(n, 1), MAX_TABLE_ROWS)
        self.table.setFixedHeight(self.table.horizontalHeader().sizeHint().height() + visible_rows * ROW_H + 4)
        self._update_audio_hints()
        self._update_footer_hint()

    def _probe(self, files: list[str]) -> None:
        mod = self._be.module("converter")
        if mod is None or not hasattr(mod, "probe_file"):
            for f in files:
                self._sources[f] = False
                self._fill_row(f, None)
            return

        def work(task: Task) -> int:
            for f in files:
                if task.cancelled:
                    break
                try:
                    info = mod.probe_file(Path(f))
                    task.report((f, info, "", {}))
                except Exception as exc:  # noqa: BLE001 - per-file failure, keep going
                    key = getattr(exc, "key", "error.probe_failed")
                    params = getattr(exc, "params", None) or {"name": os.path.basename(f)}
                    task.report((f, None, key, params))
            return len(files)

        task = Task(work, name="mat-probe-files")
        task.progress.connect(self._on_probe_item)
        task.done.connect(self._on_probe_batch_done)
        task.failed.connect(self._on_probe_batch_failed)
        self._probe_batches += 1
        self.probe_spinner.start()
        task.start()

    @Slot(object)
    def _on_probe_item(self, payload: Any) -> None:
        path, info, key, params = payload
        if path not in self._sources:
            return
        if info is None:
            name = os.path.basename(path)
            log.info("probe %s failed: %s", path, key)
            self.remove_source(path)
            Toast.show_message(self, tr("convert.unsupported_file", name=name), "warning")
            return
        self._sources[path] = info
        self._fill_row(path, info)
        self._update_audio_hints()

    def _probe_batch_over(self) -> None:
        self._probe_batches = max(0, self._probe_batches - 1)
        if self._probe_batches == 0:
            self.probe_spinner.stop()

    @Slot(object)
    def _on_probe_batch_done(self, _n: Any) -> None:
        self._probe_batch_over()

    @Slot(str, str, object)
    def _on_probe_batch_failed(self, key: str, _raw: str, params: dict) -> None:
        self._probe_batch_over()
        Toast.show_message(self, tr_safe(key, **(params or {})), "error")

    @property
    def probing(self) -> bool:
        return self._probe_batches > 0

    def _fill_row(self, path: str, info: Any) -> None:
        r = self._row_of(path)
        if r < 0:
            return
        if not info:
            for c in range(1, 5):
                self.table.item(r, c).setText("—")
            return
        has_video = bool(getattr(info, "has_video", False))
        video = getattr(info, "video", None)
        audio = getattr(info, "audio", None)
        vcodec = getattr(video, "codec", None) if video is not None else None
        acodec = getattr(audio, "codec", None) if audio is not None else None
        fmt = " / ".join(c for c in ((vcodec if has_video else None), acodec) if c) or (getattr(info, "codec", "") or "—")
        details = []
        if has_video:
            w, h = getattr(info, "width", None), getattr(info, "height", None)
            if w and h:
                details.append(f"{w}×{h}")
            fps = getattr(video, "fps", None) if video is not None else None
            if fps:
                details.append(f"{fps:g} fps")
        else:
            sr = getattr(info, "sample_rate", None)
            bd = getattr(info, "bit_depth", None)
            if sr:
                details.append(f"{int(sr) / 1000:g} kHz")
            if bd:
                details.append(f"{bd}-bit")
            ch = getattr(audio, "channels", None) if audio is not None else None
            if ch:
                details.append(tr("convert.channels", n=ch))
        self.table.item(r, 1).setText(fmt.upper() if len(fmt) <= 5 else fmt)
        self.table.item(r, 2).setText(" · ".join(details) or "—")
        self.table.item(r, 3).setText(format_duration(getattr(info, "duration", None)))
        self.table.item(r, 4).setText(format_size(getattr(info, "size", None)))

    # ===================================================================== convert
    def current_kind(self) -> str:
        return "video" if self.tabs.currentIndex() == 0 else "audio"

    def build_options(self, path: str) -> Any:
        mod = self._be.module("converter")
        cls = mod.ConvertOptions
        kind = self.current_kind()
        preset = combo_value(self.vpreset) if kind == "video" else combo_value(self.apreset)
        crf = None
        if kind == "video" and preset != "gif" and hasattr(mod, "crf_for_quality"):
            try:
                crf = mod.crf_for_quality(preset, self.quality.value())
            except Exception:  # noqa: BLE001
                crf = None
        out = self.output.path()
        values = {
            "input_path": Path(path),
            "output_dir": Path(out) if out else None,
            "kind": kind,
            "preset": preset,
            "resolution": combo_value(self.resolution) if kind == "video" else "keep",
            "fps": combo_value(self.fps) if kind == "video" else "keep",
            "crf": crf,
            "hw_accel": kind == "video" and self.chk_hw.isEnabled() and self.chk_hw.isChecked(),
            "trim_start": parse_timecode(self.trim_start.text()) if kind == "video" else None,
            "trim_end": parse_timecode(self.trim_end.text()) if kind == "video" else None,
            "sample_rate": combo_value(self.sample_rate) if kind == "audio" else "keep",
            "bit_depth": (combo_value(self.bit_depth) if self.bit_depth.isEnabled() else "keep") if kind == "audio" else "keep",
            "loudnorm": kind == "audio" and self.chk_loudnorm.isChecked(),
        }
        if dataclasses.is_dataclass(cls):
            names = {f.name for f in dataclasses.fields(cls)}
            values = {k: v for k, v in values.items() if k in names}
        return cls(**values)

    def _convert(self) -> None:
        if not self._order:
            Toast.show_message(self, tr("convert.toast_no_files"), "warning")
            return
        if self.current_kind() == "video" and not self._validate_trim():
            Toast.show_message(self, tr("convert.trim_invalid"), "error")
            return
        queue = self._be.convert_queue()
        if queue is None or not self._be.has("converter", "ConvertOptions"):
            Toast.show_message(self, tr("common.module_not_ready", feature=tr("nav.convert")), "warning")
            return
        out = self.output.path()
        if out:
            try:
                Path(out).mkdir(parents=True, exist_ok=True)
            except OSError:
                Toast.show_message(self, tr("error.output_dir", path=out), "error")
                return
        added = 0
        for path in list(self._order):
            try:
                opts = self.build_options(path)
                info = self._sources.get(path) or None
                if info is not None:
                    queue.add(opts, info)  # ConvertQueue.add(options, info=None): skips a second probe
                else:
                    queue.add(opts)
                added += 1
            except Exception as exc:  # noqa: BLE001
                log.warning("cannot queue %s: %s", path, exc)
                Toast.show_message(self, tr_safe(getattr(exc, "key", "error.generic"), **(getattr(exc, "params", {}) or {})),
                                   "error")
        if added:
            Toast.show_message(self, tr("convert.toast_queued", count=added), "success")

    def _update_footer_hint(self) -> None:
        n = len(self._order)
        kind = tr("convert.kind_video") if self.current_kind() == "video" else tr("convert.kind_audio")
        self.footer_hint.setText(tr("convert.footer_hint", count=n, kind=kind) if n else tr("convert.footer_empty"))

    # ===================================================================== queue
    def _connect_queue(self) -> None:
        queue = self._be.convert_queue()
        if queue is None or queue is self._queue:
            return
        self._queue = queue
        queue.job_added.connect(self._on_job_added)
        queue.job_started.connect(self._on_job_started)
        queue.job_finished.connect(self._on_job_finished)

    @Slot(str, object)
    def _on_job_added(self, job_id: str, job: Any) -> None:
        opts = getattr(job, "options", None)
        src = getattr(opts, "input_path", None)
        out_dir = getattr(opts, "output_dir", None) or (Path(src).parent if src else None)
        title = Path(src).name if src else job_id
        row = JobRow(job_id, title, "convert", out_dir, self.queue_panel)
        row.setToolTip(str(src or ""))
        row.set_media(str(getattr(opts, "kind", "video")))
        row.cancel_requested.connect(self._on_cancel)
        row.retry_requested.connect(self._on_retry)
        row.remove_requested.connect(self._on_remove)
        row.bind(job)
        job.finished.connect(self._on_job_done_path)
        job.failed.connect(self._on_job_failed_key)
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
        Toast.show_message(self, tr("convert.toast_done", name=os.path.basename(out_path) or out_path), "success")
        self.queue_panel.refresh()

    @Slot(str, str)
    def _on_job_failed_key(self, key: str, _raw: str) -> None:
        params = getattr(self.sender(), "error_params", None)
        reason = tr_safe(key, **(params if isinstance(params, dict) else {}))
        Toast.show_message(self, tr("convert.toast_failed", reason=reason), "error")
        self.queue_panel.refresh()

    def _on_cancel(self, job_id: str) -> None:
        if self._queue is not None:
            self._queue.cancel(job_id)

    def _on_retry(self, job_id: str) -> None:
        if self._queue is None:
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
            except Exception:  # noqa: BLE001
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
        self.sources_card.retranslate()
        self.output_card.retranslate()
        self.btn_clear_sources.setText(tr("convert.btn_clear_list"))
        self.drop.retranslate()
        self.table.setHorizontalHeaderLabels([tr(k) if k else "" for k in COLUMNS])
        for r in range(self.table.rowCount()):
            w = self.table.cellWidget(r, 5)
            if w is not None:
                w.setToolTip(tr("common.remove"))
            path = self.table.item(r, 0).data(Qt.ItemDataRole.UserRole)
            info = self._sources.get(path)
            if info:
                self._fill_row(path, info)
        self.tabs.setTabText(0, tr("convert.kind_video"))
        self.tabs.setTabText(1, tr("convert.kind_audio"))
        for lbl in (self.lbl_vpreset, self.lbl_resolution, self.lbl_fps, self.lbl_quality, self.lbl_hw, self.lbl_trim,
                    self.lbl_apreset, self.lbl_sr, self.lbl_bd, self.lbl_quality_badges, self.lbl_output):
            lbl.retranslate()
        for combo in (self.vpreset, self.resolution, self.fps, self.apreset, self.sample_rate, self.bit_depth):
            retranslate_combo(combo)
        self.lbl_q_small.setText(tr("convert.quality_small"))
        self.lbl_q_mid.setText(tr("convert.quality_medium"))
        self.lbl_q_high.setText(tr("convert.quality_high"))
        self.chk_hw.setText(tr("convert.hw_use"))
        self.chk_hw.setToolTip(tr("convert.hw_accel_hint"))
        self.lbl_trim_from.setText(tr("convert.trim_start"))
        self.lbl_trim_to.setText(tr("convert.trim_end"))
        self.trim_start.setPlaceholderText(tr("convert.trim_placeholder_start"))
        self.trim_end.setPlaceholderText(tr("convert.trim_placeholder_end"))
        self.trim_hint.setText(tr("convert.trim_hint"))
        self.chk_loudnorm.setText(tr("convert.loudnorm"))
        self.badge_lossless.setText(tr("convert.badge_lossless"))
        self.badge_hires.setText(tr("convert.badge_hires"))
        self.badge_lossy.setText(tr("convert.badge_lossy"))
        self.btn_convert.setText(tr("convert.btn_convert"))
        self.output.retranslate()
        self.queue_panel.retranslate()
        self._apply_hw()
        self._update_audio_hints()
        if self.banner.isVisible() or not getattr(self, "_ready", True):
            self._refresh_readiness()
        self._update_footer_hint()
        self.video_grid.refresh()  # label widths changed: re-pick one or two pairs per row
        self.audio_grid.refresh()

    def on_theme_changed(self, *_: object) -> None:
        set_icon(self.btn_convert, "icons/play.svg", "accent_fg", 16)
        self.drop.on_theme_changed()
        self.output.on_theme_changed()
        self.banner.on_theme_changed()
        self.upsample_banner.on_theme_changed()
        self.queue_panel.on_theme_changed()
        for r in range(self.table.rowCount()):
            w = self.table.cellWidget(r, 5)
            if isinstance(w, QToolButton):
                set_icon(w, "icons/close.svg", "fg_muted", 14)
