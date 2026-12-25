"""MergePage: add music to a video, join videos, join audio, combine picture + sound (spec v1.1.0).

Core contract: ``merger.MergeInput / MergeOptions / plan_merge / merged_output_path /
sanitize_stem`` and ``backend().merge_queue()`` (``MergeQueue.add(options, infos=...)``). Files are probed
with ``converter.probe_file`` in :class:`~mat.ui.workers.Task` threads; row thumbnails come from
``Backend.frame_thumbnail`` (one ffmpeg frame, also in a Task). ``plan_merge`` is pure and fast, so it runs
on the GUI thread after every change of files, order, trims or options (coalesced by a 0 ms timer); its
result drives the summary (output length, fast path or why re-encoding), the warnings, the first blocking
error and the Merge button. A missing / unfinished merger module shows the "not ready" banner instead.

Pure helpers live in :mod:`mat.ui.merge_logic`; the list and slot widgets in
:mod:`mat.ui.widgets.media_rows` and :mod:`mat.ui.widgets.sortable_list`.
"""

from __future__ import annotations

import dataclasses
import logging
import os
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer, Slot
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from mat.core import settings, theme
from mat.core.i18n import tr
from mat.ui import convert_logic
from mat.ui import merge_logic as logic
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
    SegmentedControl,
    Spinner,
    combo_value,
    fill_combo,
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
from mat.ui.widgets.media_rows import MediaRow, MediaSlot
from mat.ui.widgets.pair_grid import PairGrid
from mat.ui.widgets.sortable_list import SortableList
from mat.ui.widgets.toast import Toast
from mat.ui.workers import Task

log = logging.getLogger("mat.ui.merge")

MERGE_ENGINES = ("ffmpeg", "ffprobe")
SAVE_DELAY_MS = 300
PREVIEW_DELAY_MS = 250  # "Will be saved as" checks taken names once typing pauses


def file_signature(path: str) -> tuple[int, int] | None:
    """Worker thread: ``(size, mtime_ns)`` of *path*, ``None`` if it cannot be read. A file read before
    is read again when this changes (re-exported under the same name)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns

# (merge mode, i18n key of the segment) - order of the mode switch at the top of the page
MODE_ITEMS: tuple[tuple[str, str, str | None], ...] = (
    ("music", "merge.mode.music", None),
    ("join_video", "merge.mode.join_video", None),
    ("join_audio", "merge.mode.join_audio", None),
    ("mux", "merge.mode.mux", None),
)
SLOT_MEDIA = {"video": "video", "music": "audio", "picture": "video", "sound": "audio"}


class LongCheckBox(QCheckBox):
    """Check box whose long text may be elided by the layout instead of widening the page past the
    minimum window (PairGrid measures ``minimumSizeHint``); the full text stays in the tooltip."""

    MIN_W = 160

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(min(self.MIN_W, super().minimumSizeHint().width()), super().minimumSizeHint().height())

    def setText(self, text: str) -> None:  # noqa: N802
        super().setText(text)
        self.setToolTip(text)


def _volume_row(parent: QWidget) -> tuple[QSlider, PlainLabel, QHBoxLayout]:
    box = QHBoxLayout()
    box.setSpacing(10)
    slider = QSlider(Qt.Orientation.Horizontal, parent)
    slider.setRange(0, 200)
    slider.setSingleStep(logic.VOLUME_STEP)
    slider.setPageStep(25)
    slider.setTickInterval(50)
    slider.setMinimumWidth(110)
    box.addWidget(slider, 1)
    value = PlainLabel(parent=parent)
    value.setObjectName("sliderValue")
    value.setMinimumWidth(46)
    value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    box.addWidget(value)
    return slider, value, box


def _time_edit(parent: QWidget) -> QLineEdit:
    edit = QLineEdit(parent)
    edit.setObjectName("timeEdit")
    edit.setPlaceholderText("0:00.0")
    edit.setFixedWidth(96)
    return edit


class MergePage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._be = backend()
        self._queue: Any = None
        self._ready = False
        self._plan: Any = None
        self._infos: dict[str, Any] = {}  # path -> FileInfo | None (probing) | False (probe failed)
        self._fail: dict[str, tuple[str, dict]] = {}  # path -> (i18n key, params) of a failed probe
        self._sigs: dict[str, tuple[int, int] | None] = {}  # path -> (size, mtime_ns) when it was read
        self._thumbs: dict[str, QPixmap | None] = {}  # path -> frame (None = no picture / failed)
        self._thumb_queue: list[tuple[str, float]] = []
        self._thumb_task: Task | None = None
        self._probe_batches = 0
        self._hw_state = "idle"  # idle | detecting | done | unavailable
        self._caps: Any = None
        self._names: dict[str, str] = {}  # mode -> output name typed by the user ("" = default)
        self._name_auto: dict[str, bool] = {}  # mode -> name field still shows the default
        self._keep_video_ok = False
        self._keep_audio_ok = False
        self._share_ok = True
        self._loading = True
        cfg = settings.current()
        self._video_format_choice = cfg.merge_video_format  # what the user picked (keep may be unavailable)
        self._audio_format_choice = cfg.merge_audio_format
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(0)
        self._refresh_timer.timeout.connect(self.refresh_plan)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_DELAY_MS)
        self._save_timer.timeout.connect(settings.save_current)
        self._preview_key: tuple | None = None
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(PREVIEW_DELAY_MS)
        self._preview_timer.timeout.connect(self._start_preview)
        self._build()
        self._load_settings()
        self._loading = False
        self._connect_queue()
        self._refresh_readiness()
        self._on_mode_changed(self.current_mode())
        self.retranslate()
        self.on_theme_changed()
        theme.manager().themeChanged.connect(self.on_theme_changed)
        bus().settings_changed.connect(self._on_settings_changed)
        bus().hw_caps_changed.connect(self._on_hw_caps_changed)
        bus().engines_changed.connect(self._refresh_readiness)
        bus().engines_changed.connect(self._reprobe_failed)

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

        self.header = PageHeader("merge.title", "merge.subtitle", content)
        lay.addWidget(self.header)
        self.mode_switch = SegmentedControl(MODE_ITEMS, content)
        self.mode_switch.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.mode_switch.changed.connect(self._on_mode_changed)
        lay.addWidget(self.mode_switch, 0, Qt.AlignmentFlag.AlignLeft)
        self.mode_hint = PlainLabel(parent=content)
        self.mode_hint.setObjectName("hintLabel")
        self.mode_hint.setWordWrap(True)
        lay.addWidget(self.mode_hint)
        self.banner = Banner(content)
        self.banner.action_clicked.connect(lambda: bus().navigate.emit("about"))
        lay.addWidget(self.banner)
        lay.addWidget(self._build_sources_card(content))
        lay.addWidget(self._build_options_card(content))
        lay.addWidget(self._build_output_card(content))
        self.queue_panel = JobListPanel("merge.queue_title", "merge.queue_empty", content)
        self.queue_panel.clear_finished_requested.connect(self._on_clear_finished)
        lay.addWidget(self.queue_panel)
        lay.addStretch(1)

    # ---- sources ----------------------------------------------------------------------
    def _build_sources_card(self, parent: QWidget) -> Card:
        card = Card("merge.sources_title", parent)
        self.sources_card = card
        self.source_count = Badge("neutral", card)
        card.header.insertWidget(1, self.source_count)
        self.probe_spinner = Spinner(16, card)
        card.header.insertWidget(2, self.probe_spinner)
        self.btn_clear = QPushButton(card)
        self.btn_clear.setProperty("flat", True)
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.clicked.connect(self.clear_inputs)
        card.header.addWidget(self.btn_clear)

        # two-file modes
        self.slots: dict[str, MediaSlot] = {}
        self.slot_boxes: dict[str, QWidget] = {}
        for mode, roles in logic.SLOTS.items():
            box = QWidget(card)
            v = QVBoxLayout(box)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(8)
            for role in roles:
                slot = MediaSlot(role, SLOT_MEDIA[role], box)
                slot.files_chosen.connect(self._on_slot_files)
                slot.remove_requested.connect(self._on_slot_remove)
                self.slots[role] = slot
                v.addWidget(slot)
            self.slot_boxes[mode] = box
            card.body.addWidget(box)

        # list modes
        self.list_box = QWidget(card)
        lv = QVBoxLayout(self.list_box)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(10)
        self.drop = DropArea(self.list_box)
        self.drop.paths_added.connect(self._on_list_paths)
        lv.addWidget(self.drop)
        self.lists: dict[str, SortableList] = {}
        for mode in ("join_video", "join_audio"):
            lst = SortableList(self.list_box, max_visible=5)
            lst.order_changed.connect(self._sync_inputs)
            lst.files_dropped.connect(self._on_list_files_dropped)
            self.lists[mode] = lst
            lv.addWidget(lst)
        self.list_hint = PlainLabel(parent=self.list_box)
        self.list_hint.setObjectName("hintLabel")
        self.list_hint.setWordWrap(True)
        lv.addWidget(self.list_hint)
        card.body.addWidget(self.list_box)
        return card

    # ---- options ----------------------------------------------------------------------
    def _build_options_card(self, parent: QWidget) -> Card:
        card = Card("merge.options_title", parent)
        self.options_card = card
        self.option_pages: dict[str, PairGrid] = {
            "music": self._build_music_options(card),
            "join_video": self._build_video_options(card),
            "join_audio": self._build_audio_options(card),
            "mux": self._build_mux_options(card),
        }
        for grid in self.option_pages.values():
            card.body.addWidget(grid)
        return card

    def _grid(self, parent: QWidget) -> PairGrid:
        grid = PairGrid(parent, margins=0)
        grid.setObjectName("tabPage")
        return grid

    def _build_music_options(self, parent: QWidget) -> PairGrid:
        g = self._grid(parent)
        self.lbl_mix = FieldLabel("merge.opt.orig_audio", g)
        self.combo_mix = QComboBox(g)
        fill_combo(self.combo_mix, [("mix", "merge.opt.mix", None), ("replace", "merge.opt.replace", None)])
        self.combo_mix.currentIndexChanged.connect(self._on_music_option)
        g.add(self.lbl_mix, self.combo_mix)
        self.lbl_length = FieldLabel("merge.opt.length", g)
        self.combo_length = QComboBox(g)
        fill_combo(self.combo_length, [(v, f"merge.length.{v}", None) for v in logic.MUSIC_LENGTHS])
        self.combo_length.currentIndexChanged.connect(self._on_music_option)
        g.add(self.lbl_length, self.combo_length)

        self.lbl_orig_vol = FieldLabel("merge.opt.orig_volume", g)
        self.orig_volume, self.orig_volume_value, box = _volume_row(g)
        self.orig_volume.valueChanged.connect(self._on_volume)
        g.add(self.lbl_orig_vol, box)
        self.lbl_music_vol = FieldLabel("merge.opt.music_volume", g)
        self.music_volume, self.music_volume_value, box = _volume_row(g)
        self.music_volume.valueChanged.connect(self._on_volume)
        g.add(self.lbl_music_vol, box)

        self.lbl_music_start = FieldLabel("merge.opt.music_start", g)
        self.music_start = _time_edit(g)
        self.music_start.textEdited.connect(self._on_time_edited)
        self.music_start.editingFinished.connect(self._normalize_time)
        g.add(self.lbl_music_start, self.music_start)
        self.lbl_music_at = FieldLabel("merge.opt.music_at", g)
        self.music_at = _time_edit(g)
        self.music_at.textEdited.connect(self._on_time_edited)
        self.music_at.editingFinished.connect(self._normalize_time)
        g.add(self.lbl_music_at, self.music_at)

        self.lbl_fade_in = FieldLabel("merge.opt.fade_in", g)
        self.combo_fade_in = QComboBox(g)
        self.combo_fade_in.currentIndexChanged.connect(self._on_music_option)
        g.add(self.lbl_fade_in, self.combo_fade_in)
        self.lbl_fade_out = FieldLabel("merge.opt.fade_out", g)
        self.combo_fade_out = QComboBox(g)
        self.combo_fade_out.currentIndexChanged.connect(self._on_music_option)
        g.add(self.lbl_fade_out, self.combo_fade_out)

        self.chk_loop = LongCheckBox(g)
        self.chk_loop.toggled.connect(self._on_music_option)
        g.add(None, self.chk_loop, full=True)
        self.music_hint = PlainLabel(parent=g)
        self.music_hint.setObjectName("hintLabel")
        self.music_hint.setWordWrap(True)
        g.add(None, self.music_hint, full=True)
        g.finish()
        return g

    def _build_video_options(self, parent: QWidget) -> PairGrid:
        g = self._grid(parent)
        self.lbl_transition = FieldLabel("merge.opt.transition", g)
        self.combo_transition = QComboBox(g)
        fill_combo(self.combo_transition, [(v, f"merge.transition.{v}", None) for v in logic.TRANSITIONS])
        self.combo_transition.currentIndexChanged.connect(self._on_video_option)
        g.add(self.lbl_transition, self.combo_transition)
        self.lbl_transition_s = FieldLabel("merge.opt.transition_s", g)
        self.combo_transition_s = QComboBox(g)
        fill_combo(self.combo_transition_s, [(str(ms), None, f"{ms / 1000:g} s") for ms in logic.TRANSITION_MS])
        self.combo_transition_s.currentIndexChanged.connect(self._on_video_option)
        g.add(self.lbl_transition_s, self.combo_transition_s)

        self.lbl_frame = FieldLabel("merge.opt.frame", g)
        self.combo_frame = QComboBox(g)
        fill_combo(self.combo_frame, [("first", "merge.frame.first", None), ("largest", "merge.frame.largest", None),
                                      ("2160", "convert.resolution_2160", None), ("1080", "convert.resolution_1080", None),
                                      ("720", "convert.resolution_720", None)])
        self.combo_frame.currentIndexChanged.connect(self._on_video_option)
        g.add(self.lbl_frame, self.combo_frame)
        self.lbl_fps = FieldLabel("convert.fps", g)
        self.combo_fps = QComboBox(g)
        fill_combo(self.combo_fps, [("first", "merge.fps.first", None)]
                   + [(f, None, f"{f} fps") for f in logic.FPS_CHOICES[1:]])
        self.combo_fps.currentIndexChanged.connect(self._on_video_option)
        g.add(self.lbl_fps, self.combo_fps)

        self.lbl_vformat = FieldLabel("merge.opt.format", g)
        self.combo_vformat = QComboBox(g)
        self._fill_video_formats(keep=False)
        self.combo_vformat.currentIndexChanged.connect(self._on_video_format_picked)
        g.add(self.lbl_vformat, self.combo_vformat)

        self.lbl_quality = FieldLabel("convert.quality", g)
        qbox = QVBoxLayout()
        qbox.setSpacing(2)
        self.quality = QSlider(Qt.Orientation.Horizontal, g)
        self.quality.setRange(0, 100)
        self.quality.setPageStep(10)
        self.quality.valueChanged.connect(self._on_quality)
        qbox.addWidget(self.quality)
        qlabels = QHBoxLayout()
        self.lbl_q_small = PlainLabel(parent=g)
        self.lbl_q_high = PlainLabel(parent=g)
        for lbl, align in ((self.lbl_q_small, Qt.AlignmentFlag.AlignLeft), (self.lbl_q_high, Qt.AlignmentFlag.AlignRight)):
            lbl.setObjectName("scaleLabel")
            lbl.setAlignment(align | Qt.AlignmentFlag.AlignTop)
            lbl.setWordWrap(True)
            qlabels.addWidget(lbl, 1)
        qbox.addLayout(qlabels)
        g.add(self.lbl_quality, qbox, label_top=True)

        self.lbl_hw = FieldLabel("convert.hw_accel", g)
        hw_box = QVBoxLayout()
        hw_box.setSpacing(4)
        hw = QHBoxLayout()
        hw.setSpacing(10)
        self.chk_hw = QCheckBox(g)
        self.chk_hw.toggled.connect(self._on_hw_toggled)
        hw.addWidget(self.chk_hw)
        self.hw_spinner = Spinner(16, g)
        hw.addWidget(self.hw_spinner)
        hw.addStretch(1)
        hw_box.addLayout(hw)
        self.hw_status = PlainLabel(parent=g)
        self.hw_status.setObjectName("hintLabel")
        self.hw_status.setWordWrap(True)
        hw_box.addWidget(self.hw_status)
        g.add(self.lbl_hw, hw_box, full=True, label_top=True)
        g.finish()
        return g

    def _build_audio_options(self, parent: QWidget) -> PairGrid:
        g = self._grid(parent)
        self.lbl_crossfade = FieldLabel("merge.opt.track_join", g)
        self.combo_crossfade = QComboBox(g)
        self.combo_crossfade.currentIndexChanged.connect(self._on_audio_option)
        g.add(self.lbl_crossfade, self.combo_crossfade)
        self.lbl_gap = FieldLabel("merge.opt.gap", g)
        self.combo_gap = QComboBox(g)
        self.combo_gap.currentIndexChanged.connect(self._on_audio_option)
        g.add(self.lbl_gap, self.combo_gap)

        self.lbl_aformat = FieldLabel("merge.opt.format", g)
        self.combo_aformat = QComboBox(g)
        self._fill_audio_formats(keep=False)
        self.combo_aformat.currentIndexChanged.connect(self._on_audio_format_picked)
        g.add(self.lbl_aformat, self.combo_aformat)
        self.lbl_sr = FieldLabel("convert.sample_rate", g)
        self.combo_sr = QComboBox(g)
        fill_combo(self.combo_sr, [("keep", "merge.sample_rate_keep", None)]
                   + [(v, None, f"{int(v) / 1000:g} kHz") for v in logic.SAMPLE_RATES[1:]])
        self.combo_sr.currentIndexChanged.connect(self._on_audio_option)
        g.add(self.lbl_sr, self.combo_sr)
        self.lbl_bd = FieldLabel("convert.bit_depth", g)
        self.combo_bd = QComboBox(g)
        fill_combo(self.combo_bd, [("keep", "merge.bit_depth_keep", None)]
                   + [(v, None, f"{v}-bit") for v in logic.BIT_DEPTHS[1:]])
        self.combo_bd.currentIndexChanged.connect(self._on_audio_option)
        g.add(self.lbl_bd, self.combo_bd)
        self.chk_loudnorm = LongCheckBox(g)
        self.chk_loudnorm.toggled.connect(self._on_audio_option)
        g.add(None, self.chk_loudnorm)
        g.finish()
        return g

    def _build_mux_options(self, parent: QWidget) -> PairGrid:
        g = self._grid(parent)
        self.lbl_offset = FieldLabel("merge.opt.offset", g)
        self.offset = QDoubleSpinBox(g)
        self.offset.setRange(*logic.OFFSET_RANGE)
        self.offset.setSingleStep(logic.OFFSET_STEP)
        self.offset.setDecimals(2)
        self.offset.setSuffix(" s")
        self.offset.setMinimumWidth(110)
        self.offset.valueChanged.connect(self.schedule_refresh)
        g.add(self.lbl_offset, self.offset)
        self.lbl_mux_length = FieldLabel("merge.opt.length", g)
        self.combo_mux_length = QComboBox(g)
        fill_combo(self.combo_mux_length, [("video", "merge.mux_length.video", None),
                                           ("shorter", "merge.length.shorter", None)])
        self.combo_mux_length.currentIndexChanged.connect(self._on_mux_option)
        g.add(self.lbl_mux_length, self.combo_mux_length)
        self.offset_hint = PlainLabel(parent=g)
        self.offset_hint.setObjectName("hintLabel")
        self.offset_hint.setWordWrap(True)
        g.add(None, self.offset_hint, full=True)
        self.chk_share = LongCheckBox(g)
        self.chk_share.toggled.connect(self._on_mux_option)
        g.add(None, self.chk_share, full=True)
        self.share_hint = PlainLabel(parent=g)
        self.share_hint.setObjectName("hintLabel")
        self.share_hint.setWordWrap(True)
        g.add(None, self.share_hint, full=True)
        g.finish()
        return g

    # ---- output -----------------------------------------------------------------------
    def _build_output_card(self, parent: QWidget) -> Card:
        card = Card("merge.output_title", parent)
        self.output_card = card
        g = PairGrid(card, margins=0)
        self.output_grid = g
        self.lbl_output = FieldLabel("convert.output_dir", g)
        self.output = PathPicker("dir", placeholder_key="merge.output_same_folder", show_clear=True, parent=g)
        self.output.changed.connect(self._on_output_changed)
        g.add(self.lbl_output, self.output, full=True)
        self.lbl_name = FieldLabel("merge.output_name", g)
        name_box = QHBoxLayout()
        name_box.setSpacing(6)
        self.name_edit = QLineEdit(g)
        self.name_edit.setObjectName("nameEdit")
        self.name_edit.textEdited.connect(self._on_name_edited)
        name_box.addWidget(self.name_edit, 1)
        self.ext_label = PlainLabel(parent=g)
        self.ext_label.setObjectName("extLabel")
        self.ext_label.setMinimumWidth(40)
        name_box.addWidget(self.ext_label)
        g.add(self.lbl_name, name_box, full=True)
        self.name_hint = PlainLabel(parent=g)
        self.name_hint.setObjectName("hintLabel")
        self.name_hint.setWordWrap(True)
        self.name_hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        g.add(None, self.name_hint, full=True)
        g.finish()
        card.body.addWidget(g)

        summary = QVBoxLayout()
        summary.setSpacing(4)
        self.duration_label = PlainLabel(parent=card)
        self.duration_label.setObjectName("statusText")
        self.duration_label.setWordWrap(True)
        summary.addWidget(self.duration_label)
        self.path_label = PlainLabel(parent=card)
        self.path_label.setObjectName("pathLabel")
        self.path_label.setWordWrap(True)
        summary.addWidget(self.path_label)
        card.body.addLayout(summary)
        self.warn_banner = Banner(card)
        card.body.addWidget(self.warn_banner)

        self.error_label = PlainLabel(parent=card)
        self.error_label.setObjectName("mergeError")
        self.error_label.setWordWrap(True)
        card.body.addWidget(self.error_label)
        self.btn_merge = QPushButton(card)
        self.btn_merge.setObjectName("bigButton")
        self.btn_merge.setProperty("primary", True)
        self.btn_merge.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_merge.clicked.connect(self.merge)
        card.body.addWidget(self.btn_merge)
        return card

    def _fill_video_formats(self, keep: bool) -> None:
        # short labels: the combo shares a row with Quality and must fit at the 1000 px minimum window
        items = [(f, f"merge.format.{f}", None) for f in logic.VIDEO_FORMATS if f != "keep"]
        if keep:
            items.append(("keep", "merge.format.keep", None))
        self._refill(self.combo_vformat, items)

    def _fill_audio_formats(self, keep: bool) -> None:
        items = [("auto", "merge.format.auto", None)]
        if keep:
            items.append(("keep", "merge.format.keep_audio", None))
        items += [(f, f"convert.preset.{f}", None) for f in logic.AUDIO_FORMATS if f not in ("auto", "keep")]
        self._refill(self.combo_aformat, items)

    @staticmethod
    def _refill(combo: QComboBox, items: list[tuple[str, str | None, str | None]]) -> None:
        current = combo_value(combo)
        with QSignalBlocker(combo):
            fill_combo(combo, items)
            if not set_combo_value(combo, current):
                combo.setCurrentIndex(0)

    def _fill_seconds(self, combo: QComboBox, values: tuple[int, ...], zero_key: str, key: str) -> None:
        """Items ``0 -> tr(zero_key)``, ``n -> tr(key, n=n)``; re-run on language change (keeps the choice)."""
        if combo.count() != len(values):
            with QSignalBlocker(combo):
                combo.clear()
                for v in values:
                    combo.addItem("", str(v))
        for i, v in enumerate(values):
            combo.setItemText(i, tr(zero_key) if v == 0 else tr(key, n=v))

    # ===================================================================== settings
    def _load_settings(self) -> None:
        s = settings.current()
        self._fill_seconds(self.combo_fade_in, logic.FADE_SECONDS, "merge.opt.off", "merge.seconds")
        self._fill_seconds(self.combo_fade_out, logic.FADE_SECONDS, "merge.opt.off", "merge.seconds")
        self._fill_seconds(self.combo_crossfade, logic.CROSSFADE_SECONDS, "merge.join.butt", "merge.join.crossfade")
        self._fill_seconds(self.combo_gap, logic.GAP_SECONDS, "merge.opt.no_gap", "merge.seconds")
        widgets = (self.mode_switch, self.combo_mix, self.combo_length, self.orig_volume, self.music_volume,
                   self.chk_loop, self.combo_fade_in, self.combo_fade_out, self.combo_transition,
                   self.combo_transition_s, self.combo_frame, self.combo_fps, self.combo_vformat, self.quality,
                   self.chk_hw, self.combo_crossfade, self.combo_gap, self.chk_loudnorm, self.combo_aformat,
                   self.combo_sr, self.combo_bd, self.combo_mux_length, self.chk_share)
        blockers = [QSignalBlocker(w) for w in widgets]
        self.mode_switch.set_value(s.merge_mode)
        set_combo_value(self.combo_mix, "mix" if s.merge_music_mix else "replace")
        set_combo_value(self.combo_length, s.merge_music_length)
        self.orig_volume.setValue(s.merge_orig_volume)
        self.music_volume.setValue(s.merge_music_volume)
        self.chk_loop.setChecked(s.merge_music_loop)
        set_combo_value(self.combo_fade_in, str(s.merge_fade_in))
        set_combo_value(self.combo_fade_out, str(s.merge_fade_out))
        set_combo_value(self.combo_transition, s.merge_transition)
        set_combo_value(self.combo_transition_s, str(logic.snap(s.merge_transition_ms, logic.TRANSITION_MS)))
        set_combo_value(self.combo_frame, s.merge_frame)
        set_combo_value(self.combo_fps, s.merge_fps)
        set_combo_value(self.combo_vformat, s.merge_video_format if s.merge_video_format != "keep" else "mp4_h264")
        self.quality.setValue(max(0, min(100, int(getattr(s, "convert_quality", 50)))))
        self.chk_hw.setChecked(s.hw_accel)
        set_combo_value(self.combo_crossfade, str(s.merge_crossfade))
        set_combo_value(self.combo_gap, str(s.merge_gap))
        self.chk_loudnorm.setChecked(s.merge_loudnorm)
        set_combo_value(self.combo_aformat, s.merge_audio_format if s.merge_audio_format != "keep" else "auto")
        set_combo_value(self.combo_sr, s.merge_sample_rate)
        set_combo_value(self.combo_bd, s.merge_bit_depth)
        set_combo_value(self.combo_mux_length, s.merge_mux_length)
        self.chk_share.setChecked(s.merge_share_mp4)
        del blockers
        self.output.set_path(s.convert_output_dir)
        self._update_volume_labels()
        self._apply_enabled_states()

    def _save(self, field: str, value: Any, shared: bool = False) -> None:
        """Set a Settings field and save soon (sliders fire many times). Shared fields notify other pages."""
        if self._loading:
            return
        cfg = settings.current()
        if not hasattr(cfg, field) or getattr(cfg, field) == value:
            return
        setattr(cfg, field, value)
        if shared:
            settings.save_current()
            bus().settings_changed.emit(field)
        else:
            self._save_timer.start()

    def flush_settings(self) -> None:
        if self._save_timer.isActive():
            self._save_timer.stop()
            settings.save_current()

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        self.flush_settings()
        super().hideEvent(event)

    @Slot(str)
    def _on_settings_changed(self, field: str) -> None:
        s = settings.current()
        if field == "convert_output_dir" and self.output.path() != s.convert_output_dir:
            self.output.set_path(s.convert_output_dir)
            self.schedule_refresh()
        elif field == "hw_accel":
            with QSignalBlocker(self.chk_hw):
                self.chk_hw.setChecked(s.hw_accel)
            self._apply_hw()
        elif field == "convert_quality" and self.quality.value() != s.convert_quality:
            with QSignalBlocker(self.quality):
                self.quality.setValue(s.convert_quality)

    def _on_output_changed(self, value: str) -> None:
        self._save("convert_output_dir", value, shared=True)
        self.schedule_refresh()

    # ---- option handlers ---------------------------------------------------------------
    def _on_music_option(self, *_: object) -> None:
        if self.combo_mix.isEnabled():  # locked to "replace" for a silent video: keep the saved choice
            self._save("merge_music_mix", combo_value(self.combo_mix) != "replace")
        self._save("merge_music_length", combo_value(self.combo_length))
        self._save("merge_music_loop", self.chk_loop.isChecked())
        self._save("merge_fade_in", int(combo_value(self.combo_fade_in) or 0))
        self._save("merge_fade_out", int(combo_value(self.combo_fade_out) or 0))
        self._apply_enabled_states()
        self.schedule_refresh()

    def _on_volume(self, *_: object) -> None:
        for slider in (self.orig_volume, self.music_volume):  # snap to the 5 % step (mouse drags are free)
            v = slider.value()
            snapped = int(round(v / logic.VOLUME_STEP) * logic.VOLUME_STEP)
            if snapped != v:
                with QSignalBlocker(slider):
                    slider.setValue(snapped)
        self._save("merge_orig_volume", self.orig_volume.value())
        self._save("merge_music_volume", self.music_volume.value())
        self._update_volume_labels()
        self.schedule_refresh()

    def _update_volume_labels(self) -> None:
        for slider, label, key in ((self.orig_volume, self.orig_volume_value, "merge.opt.orig_volume"),
                                   (self.music_volume, self.music_volume_value, "merge.opt.music_volume")):
            text = tr("merge.percent", n=slider.value())
            label.setText(text)
            slider.setAccessibleName(tr(key))
            slider.setAccessibleDescription(text)
            slider.setToolTip(text)

    def _on_time_edited(self, *_: object) -> None:
        for edit in (self.music_start, self.music_at):
            _v, ok = logic.clock_or_error(edit.text())
            set_prop(edit, "invalid", not ok)
        self.schedule_refresh()

    def _normalize_time(self) -> None:
        edit = self.sender()
        if isinstance(edit, QLineEdit):
            value, ok = logic.clock_or_error(edit.text())
            if ok and value is not None and logic.format_clock(value) != edit.text():
                edit.setText(logic.format_clock(value))

    def _on_video_option(self, *_: object) -> None:
        self._save("merge_transition", combo_value(self.combo_transition))
        self._save("merge_transition_ms", int(combo_value(self.combo_transition_s) or 1000))
        self._save("merge_frame", combo_value(self.combo_frame))
        self._save("merge_fps", combo_value(self.combo_fps))
        self._apply_enabled_states()
        self.schedule_refresh()

    def _on_video_format_picked(self, *_: object) -> None:
        self._video_format_choice = combo_value(self.combo_vformat)
        self._save("merge_video_format", self._video_format_choice)
        self._apply_hw()
        self.schedule_refresh()

    def _on_quality(self, value: int) -> None:
        self.quality.setToolTip(str(value))
        self._save("convert_quality", int(value), shared=True)

    def _on_audio_option(self, *_: object) -> None:
        self._save("merge_crossfade", int(combo_value(self.combo_crossfade) or 0))
        self._save("merge_gap", int(combo_value(self.combo_gap) or 0))
        self._save("merge_loudnorm", self.chk_loudnorm.isChecked())
        self._save("merge_sample_rate", combo_value(self.combo_sr) or "keep")
        self._save("merge_bit_depth", combo_value(self.combo_bd) or "keep")
        self._apply_enabled_states()
        self.schedule_refresh()

    def _on_audio_format_picked(self, *_: object) -> None:
        self._audio_format_choice = combo_value(self.combo_aformat)
        self._save("merge_audio_format", self._audio_format_choice)
        self._apply_enabled_states()
        self.schedule_refresh()

    def _on_mux_option(self, *_: object) -> None:
        self._save("merge_mux_length", combo_value(self.combo_mux_length))
        if self.chk_share.isEnabled():
            self._save("merge_share_mp4", self.chk_share.isChecked())
        self.schedule_refresh()

    def _on_hw_toggled(self, checked: bool) -> None:
        if self.chk_hw.isEnabled():
            self._save("hw_accel", checked, shared=True)

    # ===================================================================== mode
    def current_mode(self) -> str:
        return self.mode_switch.value() or "music"

    def set_mode(self, mode: str) -> None:
        self.mode_switch.set_value(mode, emit=True)

    def _on_mode_changed(self, mode: str) -> None:
        self._save("merge_mode", mode)
        for m, box in self.slot_boxes.items():
            box.setVisible(m == mode)
        self.list_box.setVisible(mode in logic.LIST_MODES)
        for m, lst in self.lists.items():
            lst.setVisible(m == mode and lst.count() > 0)
        for m, grid in self.option_pages.items():
            grid.setVisible(m == mode)
        self._restore_name(mode)
        self._update_texts_for_mode()
        self._sync_inputs()

    def _update_texts_for_mode(self) -> None:
        mode = self.current_mode()
        self.mode_hint.setText(tr(f"merge.mode_hint.{mode}"))
        if mode in logic.LIST_MODES:
            self.list_hint.setText(tr("merge.list_hint"))

    # ===================================================================== inputs
    def mode_paths(self, mode: str | None = None) -> list[str]:
        """Input paths of *mode* in MergeOptions.inputs order ("" for an empty slot)."""
        mode = mode or self.current_mode()
        if mode in logic.SLOT_MODES:
            return [self.slots[role].path for role in logic.SLOTS[mode]]
        return [row.path for row in self.list_rows(mode)]

    def list_rows(self, mode: str | None = None) -> list[MediaRow]:
        mode = mode or self.current_mode()
        lst = self.lists.get(mode)
        return [r for r in lst.rows() if isinstance(r, MediaRow)] if lst is not None else []

    @staticmethod
    def _scan(paths: list) -> list[str]:
        """Worker thread: *paths* with folders replaced by their media files (recursive, sorted).

        Never on the GUI thread: ``is_dir`` / ``os.walk`` can stall for seconds on network drives.
        """
        files: list[str] = []
        for raw in paths:
            p = Path(raw)
            try:
                is_dir = p.is_dir()
            except OSError:
                is_dir = False
            if not is_dir:
                files.append(str(p))
                continue
            for root, dirs, names in os.walk(p):
                dirs.sort()
                files.extend(os.path.join(root, n) for n in sorted(names) if convert_logic.is_media_file(n))
        return files

    def add_paths(self, paths: list, index: int | None = None, mode: str | None = None,
                  first_role: str | None = None) -> None:
        """Add files and folders to the list of a join mode, or fill the slots of a two-file mode.

        Folders are scanned on a worker thread; :attr:`probing` stays true until the files are read.
        """
        mode = mode or self.current_mode()
        paths = [str(p) for p in paths]
        if not paths:
            return
        scan = self._scan

        def work(_t: Task) -> tuple:
            return scan(paths), index, mode, first_role

        task = Task(work, name="mat-merge-scan")
        task.done.connect(self._on_scanned)
        task.failed.connect(self._on_scan_failed)
        self._busy_begin()
        task.start()

    @Slot(object)
    def _on_scanned(self, result: Any) -> None:
        files, index, mode, first_role = result
        try:
            self._add_files(files, index, mode, first_role)
        finally:
            self._busy_end()

    @Slot(str, str, object)
    def _on_scan_failed(self, key: str, raw: str, _params: dict) -> None:
        log.info("folder scan failed: %s %s", key, raw[:300])
        Toast.show_message(self, tr("convert.toast_no_new_files"), "info")
        self._busy_end()

    def _add_files(self, files: list[str], index: int | None, mode: str, first_role: str | None) -> int:
        if not files:
            Toast.show_message(self, tr("convert.toast_no_new_files"), "info")
            return 0
        if mode in logic.SLOT_MODES:
            return self._fill_slots(mode, files, first_role)
        lst = self.lists[mode]
        room = logic.LIST_LIMITS[mode] - lst.count()
        if len(files) > room:
            Toast.show_message(self, tr("merge.toast_limit", max=logic.LIST_LIMITS[mode], count=len(files) - max(0, room)),
                               "warning")
            files = files[: max(0, room)]
        if not files:
            return 0
        media = "audio" if mode == "join_audio" else "video"
        rows = []
        for f in files:
            row = MediaRow(f, media)
            row.move_requested.connect(self._on_row_move)
            row.remove_requested.connect(self._on_row_remove)
            row.trim_changed.connect(self.schedule_refresh)
            rows.append(row)
        lst.add_rows(rows, index)
        lst.setVisible(True)
        for row in rows:
            self._apply_info(row)
        self._probe(list(dict.fromkeys(files)))
        self._sync_inputs()
        Toast.show_message(self, tr("convert.toast_added", count=len(files)), "success")
        return len(files)

    def _fill_slots(self, mode: str, files: list[str], first_role: str | None = None) -> int:
        roles = list(logic.SLOTS[mode])
        if first_role is not None:  # the dropped-on slot first, then the other one if it is empty
            order = [first_role] + [r for r in roles if r != first_role and not self.slots[r].path]
        else:
            order = [r for r in roles if not self.slots[r].path] or roles[:1]
        used = 0
        for role, f in zip(order, files, strict=False):
            self._set_slot(role, f)
            used += 1
        if len(files) > used:
            Toast.show_message(self, tr("merge.toast_slot_extra", count=len(files) - used), "info")
        self._forget_unused()
        self._sync_inputs()
        return used

    def _set_slot(self, role: str, path: str) -> None:
        slot = self.slots[role]
        slot.set_file(path)
        self._apply_info(slot)
        if path:
            self._probe([path])
        self._update_default_name()

    @Slot(list)
    def _on_slot_files(self, paths: list) -> None:
        slot = self.sender()
        if not isinstance(slot, MediaSlot):
            return
        mode = next(m for m, roles in logic.SLOTS.items() if slot.role in roles)
        self.add_paths(paths, None, mode, first_role=slot.role)

    @Slot()
    def _on_slot_remove(self) -> None:
        slot = self.sender()
        if isinstance(slot, MediaSlot):
            slot.clear_file()
            self._forget_unused()
            self._sync_inputs()

    def _on_list_paths(self, paths: list) -> None:
        self.add_paths(paths)

    def _on_list_files_dropped(self, paths: list, index: int) -> None:
        lst = self.sender()
        mode = next((m for m, x in self.lists.items() if x is lst), self.current_mode())
        self.add_paths(paths, index, mode)

    def _on_row_move(self, row: MediaRow, delta: int) -> None:
        for lst in self.lists.values():
            if lst.row(row.key) is row:
                lst.move_by(row, delta)

    def _on_row_remove(self, row: MediaRow) -> None:
        for lst in self.lists.values():
            if lst.row(row.key) is row:
                lst.remove_row(row)
        self._forget_unused()
        self._sync_inputs()

    def clear_inputs(self) -> None:
        mode = self.current_mode()
        if mode in logic.SLOT_MODES:
            for role in logic.SLOTS[mode]:
                self.slots[role].clear_file()
        else:
            self.lists[mode].clear()
        self._forget_unused()
        self._sync_inputs()

    def _sync_inputs(self) -> None:
        mode = self.current_mode()
        paths = [p for p in self.mode_paths(mode) if p]
        n = len(paths)
        self.source_count.setVisible(n > 0)
        self.source_count.setText(str(n))
        self.btn_clear.setVisible(n > 0)
        if mode in self.lists:
            self.lists[mode].setVisible(self.lists[mode].count() > 0)
        self._update_default_name()
        self.schedule_refresh()

    # ---- probing -------------------------------------------------------------------------
    def _targets(self, path: str) -> list[Any]:
        out: list[Any] = [s for s in self.slots.values() if s.path == path]
        for lst in self.lists.values():
            out += [r for r in lst.rows() if isinstance(r, MediaRow) and r.path == path]
        return out

    def _apply_info(self, target: Any) -> None:
        path = target.path
        if not path:
            return
        info = self._infos.get(path)
        if info is None:
            if isinstance(target, MediaRow):
                target.set_probing()
            return
        if info is False:
            key, params = self._fail.get(path, ("error.probe_failed", {"name": os.path.basename(path)}))
            target.set_failed(tr_safe(key, **params))
            return
        target.set_info(info)
        if path in self._thumbs:
            target.set_thumbnail(self._thumbs[path])

    def _forget_unused(self) -> None:
        """Drop what we know about files no longer on the page (a later add reads them again)."""
        used = {s.path for s in self.slots.values() if s.path}
        for lst in self.lists.values():
            used.update(r.path for r in lst.rows() if isinstance(r, MediaRow))
        for cache in (self._infos, self._fail, self._sigs, self._thumbs):
            for path in [p for p in cache if p not in used]:
                if cache is self._infos and cache[path] is None:
                    continue  # still being read; its result is dropped when it arrives
                del cache[path]

    def _probe(self, files: list[str], force: bool = False) -> None:
        """Read *files* on a worker thread. A known FileInfo is reused only while size and mtime match;
        failures are never reused. ``force`` reads every file again."""
        files = [f for f in files if not (f in self._infos and self._infos[f] is None)]  # skip in-flight
        if not files:
            return
        mod = self._be.module("converter")
        known = {} if force else {f: (self._infos[f], self._sigs.get(f)) for f in files if self._infos.get(f)}
        for f in files:
            if f not in known:
                self._infos[f] = None
                for t in self._targets(f):
                    self._apply_info(t)
        if mod is None or not hasattr(mod, "probe_file"):
            for f in files:
                self._infos[f] = False
                self._fail[f] = ("common.module_not_ready", {"feature": tr("nav.convert")})
                for t in self._targets(f):
                    self._apply_info(t)
            return

        def work(task: Task) -> int:
            for f in files:
                if task.cancelled:
                    break
                sig = file_signature(f)
                cached = known.get(f)
                if cached is not None and cached[1] == sig:
                    task.report((f, cached[0], sig, "", {}))
                    continue
                try:
                    task.report((f, mod.probe_file(Path(f), tail=True), sig, "", {}))
                except Exception as exc:  # noqa: BLE001 - per-file failure, keep going
                    key = getattr(exc, "key", "error.probe_failed")
                    params = getattr(exc, "params", None) or {"name": os.path.basename(f)}
                    task.report((f, None, sig, key, dict(params)))
            return len(files)

        task = Task(work, name="mat-merge-probe")
        task.progress.connect(self._on_probe_item)
        task.done.connect(self._on_probe_batch_done)
        task.failed.connect(self._on_probe_batch_failed)
        self._busy_begin()
        task.start()

    def _busy_begin(self) -> None:
        self._probe_batches += 1
        self.probe_spinner.start()
        self.schedule_refresh()

    def _busy_end(self) -> None:
        self._probe_batches = max(0, self._probe_batches - 1)
        if self._probe_batches == 0:
            self.probe_spinner.stop()
        self.schedule_refresh()

    @Slot(object)
    def _on_probe_item(self, payload: Any) -> None:
        path, info, sig, key, params = payload
        if not self._targets(path):  # removed while it was being read
            for cache in (self._infos, self._fail, self._sigs):
                cache.pop(path, None)
            return
        self._sigs[path] = sig
        if info is None:
            log.info("probe %s failed: %s", path, key)
            self._infos[path] = False
            self._fail[path] = (key or "error.probe_failed", params or {"name": os.path.basename(path)})
            self._thumbs.pop(path, None)
        else:
            changed = self._infos.get(path) is not info
            self._infos[path] = info
            self._fail.pop(path, None)
            if changed:
                self._thumbs.pop(path, None)
            self._request_thumb(path, info)
        for t in self._targets(path):
            self._apply_info(t)
        self._apply_enabled_states()
        self.schedule_refresh()

    @Slot(object)
    def _on_probe_batch_done(self, _n: Any) -> None:
        self._busy_end()

    @Slot(str, str, object)
    def _on_probe_batch_failed(self, key: str, _raw: str, params: dict) -> None:
        for path, info in list(self._infos.items()):
            if info is None:
                self._infos[path] = False
                self._fail[path] = (key, params or {"name": os.path.basename(path)})
                for t in self._targets(path):
                    self._apply_info(t)
        self._busy_end()

    def _reprobe_failed(self) -> None:
        """Engines installed / updated: read again every file that could not be read."""
        failed = [p for p, info in self._infos.items() if info is False and self._targets(p)]
        if failed:
            self._probe(failed, force=True)

    @property
    def probing(self) -> bool:
        """Folders being scanned, files being read, or the pre-merge check running."""
        return self._probe_batches > 0

    # ---- thumbnails ------------------------------------------------------------------------
    def _request_thumb(self, path: str, info: Any) -> None:
        if path in self._thumbs or any(p == path for p, _t in self._thumb_queue):
            return
        if not logic.has_any_picture_stream(info) or not hasattr(self._be, "frame_thumbnail"):
            self._thumbs[path] = None
            return
        self._thumb_queue.append((path, logic.thumbnail_time(info)))
        if self._thumb_task is None:
            self._start_thumbs()

    def _start_thumbs(self) -> None:
        batch, self._thumb_queue = self._thumb_queue, []
        if not batch:
            return
        be = self._be

        def work(task: Task) -> int:
            for path, at in batch:
                if task.cancelled:
                    break
                try:
                    data = be.frame_thumbnail(path, at)
                except Exception:  # noqa: BLE001 - a thumbnail is never worth an error
                    log.info("thumbnail of %s failed", path, exc_info=True)
                    data = None
                task.report((path, data))
            return len(batch)

        task = Task(work, name="mat-merge-thumbs")
        task.progress.connect(self._on_thumb)
        task.done.connect(self._on_thumbs_done)
        task.failed.connect(self._on_thumbs_done)
        self._thumb_task = task
        task.start()

    @Slot(object)
    def _on_thumb(self, payload: Any) -> None:
        path, data = payload
        pix: QPixmap | None = None
        if data:
            pix = QPixmap()
            if not pix.loadFromData(bytes(data)) or pix.isNull():
                pix = None
        self._thumbs[path] = pix
        for t in self._targets(path):
            t.set_thumbnail(pix)

    @Slot(object)
    def _on_thumbs_done(self, *_: object) -> None:
        self._thumb_task = None
        if self._thumb_queue:
            self._start_thumbs()

    # ===================================================================== output name
    def _restore_name(self, mode: str) -> None:
        with QSignalBlocker(self.name_edit):
            self.name_edit.setText(self._names.get(mode, ""))
        self._update_default_name()

    def _default_stem(self, mode: str) -> str:
        paths = self.mode_paths(mode)
        first = paths[0] if paths else ""
        if not first:
            return ""
        mod = self._be.module("merger")
        fn = getattr(mod, "default_output_stem", None) if mod is not None else None
        try:
            return fn(Path(first)) if callable(fn) else f"{Path(first).stem} - merged"
        except Exception:  # noqa: BLE001
            return f"{Path(first).stem} - merged"

    def _update_default_name(self) -> None:
        mode = self.current_mode()
        default = self._default_stem(mode)
        self.name_edit.setPlaceholderText(default or tr("merge.output_name_placeholder"))
        if self._name_auto.get(mode, True):
            with QSignalBlocker(self.name_edit):
                self.name_edit.setText(default)
            self._names[mode] = default

    def _on_name_edited(self, text: str) -> None:
        mode = self.current_mode()
        self._names[mode] = text
        self._name_auto[mode] = not text.strip()
        self.schedule_refresh()

    def output_name(self) -> str:
        return self.name_edit.text().strip()

    # ===================================================================== plan
    def schedule_refresh(self, *_: object) -> None:
        self._refresh_timer.start()

    def _merger(self) -> Any:
        mod = self._be.module("merger")
        if mod is None or not all(hasattr(mod, a) for a in ("MergeOptions", "MergeInput", "plan_merge")):
            return None
        return mod

    def collect_inputs(self, mode: str | None = None) -> tuple[list[tuple[str, float | None, float | None]], list]:
        """``([(path, trim_start, trim_end)], ui_errors)``; ui_errors are ``(key, params)`` the core never sees."""
        mode = mode or self.current_mode()
        errors: list[tuple[str, dict]] = []
        if mode in logic.SLOT_MODES:
            return [(p, None, None) for p in self.mode_paths(mode) if p], errors
        out = []
        for row in self.list_rows(mode):
            start, end, ok = row.trims()
            if not ok and not errors:
                errors.append(("merge.trim_invalid", {"name": row.name}))
            out.append((row.path, start, end))
        return out, errors

    def _option_values(self, mode: str, inputs: list, video_format: str, audio_format: str) -> dict[str, Any]:
        mod = self._merger()
        out = self.output.path()
        music_start, _ = logic.clock_or_error(self.music_start.text())
        music_at, _ = logic.clock_or_error(self.music_at.text())
        return {
            "mode": mode,
            "inputs": tuple(mod.MergeInput(Path(p), ts, te) for p, ts, te in inputs),
            "output_dir": Path(out) if out else None,
            "output_name": self.output_name(),
            "music_mix": combo_value(self.combo_mix) != "replace",
            "orig_volume": self.orig_volume.value(),
            "music_volume": self.music_volume.value(),
            "music_start": music_start or 0.0,
            "music_at": music_at or 0.0,
            "music_length": combo_value(self.combo_length) or "video",
            "music_loop": self.chk_loop.isChecked(),
            "fade_out": int(combo_value(self.combo_fade_out) or 0),
            "fade_in": int(combo_value(self.combo_fade_in) or 0),
            "transition": combo_value(self.combo_transition) or "none",
            "transition_s": int(combo_value(self.combo_transition_s) or 1000) / 1000,
            "frame": combo_value(self.combo_frame) or "first",
            "fps": combo_value(self.combo_fps) or "first",
            "video_format": video_format,
            "quality": self.quality.value(),
            "hw_accel": (self.chk_hw.isEnabled() and self.chk_hw.isChecked()) if mode == "join_video"
            else bool(settings.current().hw_accel),
            "crossfade_s": int(combo_value(self.combo_crossfade) or 0),
            "gap_s": int(combo_value(self.combo_gap) or 0) if not int(combo_value(self.combo_crossfade) or 0) else 0,
            "loudnorm": self.chk_loudnorm.isChecked(),
            "audio_format": audio_format,
            "sample_rate": (combo_value(self.combo_sr) or "keep") if self.combo_sr.isEnabled() else "keep",
            "bit_depth": (combo_value(self.combo_bd) or "keep") if self.combo_bd.isEnabled() else "keep",
            "audio_offset": round(self.offset.value(), 3),
            "mux_length": combo_value(self.combo_mux_length) or "video",
            "share_mp4": self.chk_share.isChecked() and self.chk_share.isEnabled(),
        }

    def _make_options(self, values: dict[str, Any]) -> Any:
        cls = self._merger().MergeOptions
        if dataclasses.is_dataclass(cls):
            names = {f.name for f in dataclasses.fields(cls)}
            values = {k: v for k, v in values.items() if k in names}
        return cls(**values)

    def _infos_for(self, paths: list[str]) -> list[Any]:
        return [self._infos.get(p) or None for p in paths]

    def _run_plan(self, values: dict[str, Any], infos: list[Any]) -> Any:
        mod = self._merger()
        return mod.plan_merge(self._make_options(values), infos)

    def build_options(self, mode: str | None = None) -> Any:
        """MergeOptions of the current page state (``None`` when the merger module is not available)."""
        mode = mode or self.current_mode()
        if self._merger() is None:
            return None
        inputs, _errors = self.collect_inputs(mode)
        vf = self._video_format_choice if (self._video_format_choice != "keep" or self._keep_video_ok) else "mp4_h264"
        af = self._audio_format_choice if (self._audio_format_choice != "keep" or self._keep_audio_ok) else "auto"
        return self._make_options(self._option_values(mode, inputs, vf, af))

    def refresh_plan(self) -> None:
        """Re-plan the current mode and update summary, warnings, errors and the Merge button."""
        self._refresh_timer.stop()
        mode = self.current_mode()
        inputs, ui_errors = self.collect_inputs(mode)
        paths = [p for p, _s, _e in inputs]
        infos = self._infos_for(paths)
        waiting = self.probing or any(self._infos.get(p) is None for p in paths)
        slots_missing = mode in logic.SLOT_MODES and len(paths) < 2
        time_ok = all(logic.clock_or_error(e.text())[1] for e in (self.music_start, self.music_at)) \
            if mode == "music" else True
        if not time_ok:
            ui_errors.append(("merge.time_invalid", {}))
        name = self.output_name()
        mod = self._merger()
        if name and mod is not None and hasattr(mod, "sanitize_stem") and not mod.sanitize_stem(name):
            ui_errors.append(("error.merge_bad_name", {}))

        plan = None
        broken = False
        if mod is not None and self._ready and paths and not slots_missing and not waiting:
            try:
                plan = self._plan_with_choices(mode, inputs, infos)
            except NotImplementedError:
                broken = True
            except Exception:  # noqa: BLE001 - a planning bug must not take the page down
                log.exception("plan_merge failed")
                broken = True
        self._plan = plan
        if broken:
            self._set_not_ready()
        self._show_plan(mode, plan, inputs, ui_errors, waiting=waiting, slots_missing=slots_missing)

    def _plan_with_choices(self, mode: str, inputs: list, infos: list[Any]) -> Any:
        """Plan once more with "keep" / "share MP4" to know whether those choices are possible."""
        vf_choice, af_choice = self._video_format_choice, self._audio_format_choice
        base = self._option_values(mode, inputs, "mp4_h264", "auto")
        if mode == "join_video":
            probe = self._run_plan({**base, "video_format": "keep"}, infos)
            self._set_keep_video(bool(probe.ok and probe.fast))
        elif mode == "join_audio":
            probe = self._run_plan({**base, "audio_format": "keep"}, infos)
            self._set_keep_audio(bool(probe.ok and probe.fast))
        elif mode == "mux":
            probe = self._run_plan({**base, "share_mp4": True}, infos)
            self._set_share_ok(not any(k == "error.merge_share_mp4_video" for k, _p in probe.errors), probe)
            base["share_mp4"] = self.chk_share.isChecked() and self.chk_share.isEnabled()
        vf = vf_choice if (vf_choice != "keep" or self._keep_video_ok) else "mp4_h264"
        af = af_choice if (af_choice != "keep" or self._keep_audio_ok) else "auto"
        self._apply_enabled_states()
        return self._run_plan({**base, "video_format": vf, "audio_format": af}, infos)

    def _set_keep_video(self, ok: bool) -> None:
        if ok != self._keep_video_ok:
            self._keep_video_ok = ok
            self._fill_video_formats(keep=ok)
        with QSignalBlocker(self.combo_vformat):
            target = self._video_format_choice if (self._video_format_choice != "keep" or ok) else "mp4_h264"
            set_combo_value(self.combo_vformat, target)

    def _set_keep_audio(self, ok: bool) -> None:
        if ok != self._keep_audio_ok:
            self._keep_audio_ok = ok
            self._fill_audio_formats(keep=ok)
        with QSignalBlocker(self.combo_aformat):
            target = self._audio_format_choice if (self._audio_format_choice != "keep" or ok) else "auto"
            set_combo_value(self.combo_aformat, target)

    def _set_share_ok(self, ok: bool, probe: Any = None) -> None:
        self._share_ok = ok
        with QSignalBlocker(self.chk_share):
            self.chk_share.setEnabled(ok)
            self.chk_share.setChecked(ok and settings.current().merge_share_mp4)
        if ok:
            self.share_hint.setText(tr("merge.opt.share_mp4_hint"))
            set_prop(self.share_hint, "status", "")
        else:
            params = next((p for k, p in getattr(probe, "errors", ()) if k == "error.merge_share_mp4_video"), {})
            self.share_hint.setText(tr_safe("error.merge_share_mp4_video", **params))
            set_prop(self.share_hint, "status", "warning")

    def _show_plan(self, mode: str, plan: Any, inputs: list, ui_errors: list, *, waiting: bool,
                   slots_missing: bool) -> None:
        # ---- output length
        duration = getattr(plan, "duration", None) if plan is not None else None
        if not duration or duration <= 0:
            duration = self._fallback_length(mode, inputs)
        self.duration_label.setText(tr("merge.total_duration", duration=logic.format_total(duration))
                                    if duration else "")
        self.duration_label.setVisible(bool(duration))

        # ---- fast path / re-encode
        path_text, status = "", ""
        if plan is not None and plan.ok:
            if mode == "music":
                if plan.video_copy:
                    path_text, status = tr("merge.path.video_copy"), "success"
                else:
                    path_text = tr("merge.path.reencode", reasons=self._reasons_text(plan.reasons))
            elif plan.fast:
                path_text, status = tr("merge.path.copy" if mode == "mux" else "merge.path.fast"), "success"
            else:
                path_text = tr("merge.path.reencode", reasons=self._reasons_text(plan.reasons))
        self.path_label.setText(path_text)
        self.path_label.setVisible(bool(path_text))
        set_prop(self.path_label, "status", status)

        # ---- warnings
        warnings = list(getattr(plan, "warnings", ()) or ()) if plan is not None else []
        if warnings:
            self.warn_banner.show_message("\n".join(tr_safe(k, **(p or {})) for k, p in warnings), "warning")
        else:
            self.warn_banner.hide()

        # ---- first blocking problem
        error: tuple[str, dict] | None = None
        soft = False
        if not self._ready:
            error, soft = None, True
        elif ui_errors:
            error = ui_errors[0]
        elif slots_missing or not inputs:
            error, soft = (f"merge.need_files.{mode}", {}), True
        elif waiting:
            error, soft = ("merge.status.probing", {}), True
        elif plan is not None and not plan.ok:
            error = plan.errors[0]
            soft = error[0] in logic.SOFT_ERRORS
        if error is not None:
            self.error_label.setText(tr_safe(error[0], **(error[1] or {})))
            set_prop(self.error_label, "soft", soft)
        else:
            self.error_label.setText("")
        self.error_label.setVisible(error is not None)
        bad_name = error[1].get("name") if error is not None and isinstance(error[1], dict) else None
        self._mark_rows(mode, None if soft else bad_name)

        ok = bool(self._ready and plan is not None and plan.ok and not ui_errors and not waiting)
        self.btn_merge.setEnabled(ok)
        self._update_output_preview(mode, plan)
        self._apply_hw()

    def _mark_rows(self, mode: str, name: str | None) -> None:
        targets: list[Any] = ([self.slots[r] for r in logic.SLOTS[mode]] if mode in logic.SLOT_MODES
                              else self.list_rows(mode))
        marked = False
        for t in targets:
            hit = bool(name) and not marked and os.path.basename(t.path) == name
            marked = marked or hit
            t.set_error(hit)

    def _reasons_text(self, reasons: Any) -> str:
        return ", ".join(tr(k) for k in logic.reason_keys(list(reasons or ()))) or tr("merge.reason.format")

    def _fallback_length(self, mode: str, inputs: list) -> float | None:
        if mode not in logic.LIST_MODES or not inputs:
            return None
        items = [logic.Item(self._infos.get(p) or None, s, e) for p, s, e in inputs]
        if mode == "join_video":
            t = int(combo_value(self.combo_transition_s) or 1000) / 1000
            overlap = t if combo_value(self.combo_transition) not in ("", "none") else 0.0
            return logic.joined_length(items, overlap=overlap)
        x = int(combo_value(self.combo_crossfade) or 0)
        g = 0 if x else int(combo_value(self.combo_gap) or 0)
        return logic.joined_length(items, overlap=x, gap=g)

    def _update_output_preview(self, mode: str, plan: Any) -> None:
        """"Will be saved as": shown at once without touching the disk, then refined on a worker thread
        (which names are taken) once the inputs stop changing; network folders can be slow."""
        ext = getattr(plan, "ext", "") if plan is not None else ""
        self.ext_label.setText(f".{ext}" if ext else "")
        paths = [p for p in self.mode_paths(mode) if p]
        mod = self._merger()
        if not (ext and paths and mod is not None and hasattr(mod, "merged_output_path")):
            self._preview_key = None
            self.name_hint.setText("")
            self.name_hint.setVisible(False)
            return
        out = self.output.path()
        key = (paths[0], out, ext, self.output_name(), tuple(paths))
        if key == self._preview_key:
            return
        self._preview_key = key
        try:
            target = mod.merged_output_path(Path(paths[0]), Path(out) if out else None, ext, self.output_name(),
                                            sources=[Path(p) for p in paths], exists=lambda _p: False)
        except Exception:  # noqa: BLE001
            log.exception("merged_output_path failed")
            self.name_hint.setVisible(False)
            return
        self.name_hint.setText(tr("merge.output_name_hint", path=str(target)))
        self.name_hint.setVisible(True)
        self._preview_timer.start()

    def _start_preview(self) -> None:
        key = self._preview_key
        mod = self._merger()
        if key is None or mod is None:
            return
        first, out, ext, name, paths = key

        def work(_t: Task) -> tuple:
            target = mod.merged_output_path(Path(first), Path(out) if out else None, ext, name,
                                            sources=[Path(p) for p in paths])
            return key, str(target)

        task = Task(work, name="mat-merge-preview")
        task.done.connect(self._on_preview)
        task.start()

    @Slot(object)
    def _on_preview(self, result: Any) -> None:
        key, target = result
        if key == self._preview_key:
            self.name_hint.setText(tr("merge.output_name_hint", path=target))
            self.name_hint.setVisible(True)

    # ---- enabled states -----------------------------------------------------------------
    def _apply_enabled_states(self) -> None:
        # A: the video's own sound
        video_info = self._infos.get(self.slots["video"].path) if self.slots["video"].path else None
        no_sound = bool(video_info) and not logic.has_sound(video_info)
        self.combo_mix.setEnabled(not no_sound)
        self.lbl_mix.setEnabled(not no_sound)
        if no_sound:
            with QSignalBlocker(self.combo_mix):
                set_combo_value(self.combo_mix, "replace")
        else:
            with QSignalBlocker(self.combo_mix):
                set_combo_value(self.combo_mix, "mix" if settings.current().merge_music_mix else "replace")
        mixing = not no_sound and combo_value(self.combo_mix) == "mix"
        self.orig_volume.setEnabled(mixing)
        self.lbl_orig_vol.setEnabled(mixing)
        self.orig_volume_value.setEnabled(mixing)
        follow_video = combo_value(self.combo_length) == "video"
        self.chk_loop.setEnabled(follow_video)
        self.music_hint.setText(tr("merge.opt.no_orig_audio") if no_sound else "")
        self.music_hint.setVisible(no_sound)
        # B
        transition = combo_value(self.combo_transition) not in ("", "none")
        self.combo_transition_s.setEnabled(transition)
        self.lbl_transition_s.setEnabled(transition)
        # C
        crossfade = int(combo_value(self.combo_crossfade) or 0) > 0
        self.combo_gap.setEnabled(not crossfade)
        self.lbl_gap.setEnabled(not crossfade)
        fmt = combo_value(self.combo_aformat) or "auto"
        if fmt == "auto":
            fmt = self._auto_audio_format()
        keep = fmt == "keep"
        allowed_sr = logic.allowed_sample_rates(fmt)
        set_combo_enabled_values(self.combo_sr, allowed_sr)
        if combo_value(self.combo_sr) not in allowed_sr:
            with QSignalBlocker(self.combo_sr):
                set_combo_value(self.combo_sr, "keep")
        self.combo_sr.setEnabled(not keep)
        self.lbl_sr.setEnabled(not keep)
        allowed_bd = None if keep else logic.allowed_bit_depths(fmt)
        set_combo_enabled_values(self.combo_bd, allowed_bd)
        self.combo_bd.setEnabled(allowed_bd is not None)
        self.lbl_bd.setEnabled(allowed_bd is not None)
        if allowed_bd is not None and combo_value(self.combo_bd) not in allowed_bd:
            with QSignalBlocker(self.combo_bd):
                set_combo_value(self.combo_bd, "keep")

    def _auto_audio_format(self) -> str:
        """What "Automatic" becomes for the current list: FLAC if every file is lossless, else MP3 320."""
        infos = [self._infos.get(r.path) for r in self.list_rows("join_audio")]
        known = [i for i in infos if i]
        if known and all(logic.has_sound(i) and not getattr(i, "is_lossy_audio", True) for i in known):
            return "flac"
        return "mp3_320"

    # ===================================================================== readiness
    def _set_not_ready(self) -> None:
        self._ready = False
        self.banner.show_message(tr("common.module_not_ready", feature=tr("nav.merge")), "warning")
        self.btn_merge.setEnabled(False)

    def _refresh_readiness(self) -> None:
        ready = self._merger() is not None and self._be.merge_queue() is not None
        if ready and self._queue is None:
            self._connect_queue()
        missing = [n for n in self._be.engines_missing() if n in MERGE_ENGINES] if ready else []
        if not ready:
            self.banner.show_message(tr("common.module_not_ready", feature=tr("nav.merge")), "warning")
        elif missing:
            self.banner.show_message(tr("download.engines_missing", names=", ".join(missing)), "warning",
                                     tr("update.btn_download_engines"))
        else:
            self.banner.hide()
        self._ready = ready
        self.schedule_refresh()

    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        if self._hw_state == "idle":
            self.detect_hw(force=False)

    # ===================================================================== hardware
    def detect_hw(self, force: bool = False) -> None:
        """Ask for the HW caps: the Convert page owns the one detection (cache or ``hwaccel.detect``) and
        answers on ``bus().hw_caps_changed``, so two detections never run on the GPU at the same time."""
        if not self._be.can_detect_hw():
            self._hw_state = "unavailable"
            self._apply_hw()
            return
        if self._caps is not None and not force:
            return
        self._hw_state = "detecting"
        self._apply_hw()
        bus().hw_detect_requested.emit()

    @Slot(object)
    def _on_hw_caps_changed(self, caps: Any) -> None:
        if caps is not self._caps or self._hw_state != "done":
            self._set_caps(caps)

    def _set_caps(self, caps: Any) -> None:
        self._caps = caps
        self._hw_state = "done"
        queue = self._be.merge_queue()
        if queue is not None and caps is not None and hasattr(queue, "caps"):
            try:
                queue.caps = caps
            except Exception:  # noqa: BLE001
                log.exception("cannot set merge queue caps")
        self._apply_hw()

    def _apply_hw(self) -> None:
        fast = bool(self._plan is not None and getattr(self._plan, "fast", False)
                    and self.current_mode() == "join_video")
        fmt = combo_value(self.combo_vformat) or "mp4_h264"
        encodes = not fast and fmt != "keep"
        for w in (self.quality, self.lbl_quality, self.lbl_q_small, self.lbl_q_high):
            w.setEnabled(encodes)
        state = self._hw_state
        if state == "detecting":
            self.hw_spinner.start()
            self.hw_status.setText(tr("convert.hw_detecting"))
            self.chk_hw.setEnabled(False)
            return
        self.hw_spinner.stop()
        if not encodes:
            self.chk_hw.setEnabled(False)
            self.lbl_hw.setEnabled(False)
            self.hw_status.setText(tr("merge.opt.no_encode_hint"))
            return
        self.lbl_hw.setEnabled(True)
        if state == "unavailable":
            self.hw_status.setText(tr("common.module_not_ready", feature=tr("convert.hw_accel")))
            self.chk_hw.setEnabled(False)
            return
        summary = convert_logic.hw_summary(self._caps)
        codec = logic.HW_CODEC.get(fmt)
        encoder = None
        if self._caps is not None and codec is not None:
            fn = getattr(self._caps, "encoder_for", None)
            encoder = fn(codec) if callable(fn) else None
        with QSignalBlocker(self.chk_hw):
            if not summary:
                self.hw_status.setText(tr("convert.hw_none") if state == "done" else tr("convert.hw_accel_hint"))
                self.chk_hw.setEnabled(False)
                self.chk_hw.setChecked(False)
            elif encoder is None:
                self.hw_status.setText(tr("convert.hw_not_for_preset", name=summary))
                self.chk_hw.setEnabled(False)
            else:
                self.chk_hw.setEnabled(True)
                self.chk_hw.setChecked(settings.current().hw_accel)
                self.hw_status.setText(tr("convert.hw_found", name=f"{summary} → {encoder}"))

    # ===================================================================== merge
    def merge(self) -> None:
        """Re-check the files (size / mtime) and the output folder on a worker thread, then queue."""
        self.refresh_plan()
        plan = self._plan
        if plan is None or not plan.ok or not self.btn_merge.isEnabled():
            text = self.error_label.text() or tr("merge.need_files." + self.current_mode())
            Toast.show_message(self, text, "warning")
            return
        if self._be.merge_queue() is None:
            Toast.show_message(self, tr("common.module_not_ready", feature=tr("nav.merge")), "warning")
            return
        paths = [p for p in self.mode_paths() if p]
        sigs = {p: self._sigs.get(p) for p in paths}
        out = self.output.path()

        def work(_t: Task) -> tuple:
            changed = [p for p in dict.fromkeys(paths) if file_signature(p) != sigs[p]]
            out_ok = True
            if out and not changed:
                try:
                    Path(out).mkdir(parents=True, exist_ok=True)
                except OSError:
                    out_ok = False
            return plan, paths, changed, out, out_ok

        task = Task(work, name="mat-merge-check")
        task.done.connect(self._on_merge_checked)
        task.failed.connect(self._on_merge_check_failed)
        self._busy_begin()
        task.start()

    @Slot(object)
    def _on_merge_checked(self, result: Any) -> None:
        self._busy_end()
        _old, paths, changed, out, out_ok = result
        if changed:  # edited or replaced since it was read: read again, let the user look, press again
            self._probe(changed, force=True)
            Toast.show_message(self, tr("merge.toast_files_changed", count=len(changed)), "warning")
            return
        if not out_ok:
            Toast.show_message(self, tr("error.output_dir", path=out), "error")
            return
        self.refresh_plan()
        plan = self._plan
        if paths != [p for p in self.mode_paths() if p] or plan is None or not plan.ok:
            # the files changed while checking (or the plan is no longer valid): the user looks again
            Toast.show_message(self, self.error_label.text() or tr("merge.need_files." + self.current_mode()),
                               "warning")
            return
        queue = self._be.merge_queue()
        infos = tuple(self._infos.get(p) for p in paths)
        try:
            queue.add(plan.options, infos=infos)
        except Exception as exc:  # noqa: BLE001
            log.warning("cannot queue merge: %s", exc)
            Toast.show_message(self, tr_safe(getattr(exc, "key", "error.generic"), **(getattr(exc, "params", {}) or {})),
                               "error")
            return
        self.flush_settings()
        Toast.show_message(self, tr("merge.toast_queued"), "success")

    @Slot(str, str, object)
    def _on_merge_check_failed(self, key: str, raw: str, params: dict) -> None:
        self._busy_end()
        log.warning("pre-merge check failed: %s %s", key, raw[:300])
        Toast.show_message(self, tr_safe(key, **(params or {})), "error")

    # ===================================================================== queue
    def _connect_queue(self) -> None:
        queue = self._be.merge_queue()
        if queue is None or queue is self._queue:
            return
        self._queue = queue
        queue.job_added.connect(self._on_job_added)
        queue.job_started.connect(self._on_job_started)
        queue.job_finished.connect(self._on_job_finished)
        if self._caps is not None and hasattr(queue, "caps"):
            queue.caps = self._caps

    @Slot(str, object)
    def _on_job_added(self, job_id: str, job: Any) -> None:
        opts = getattr(job, "options", None)
        inputs = getattr(opts, "inputs", ()) or ()
        first = Path(inputs[0].path) if inputs else None
        out_dir = getattr(opts, "output_dir", None) or (first.parent if first else None)
        title = getattr(job, "title", "") or (first.name if first else job_id)
        row = JobRow(job_id, title, "merge", out_dir, self.queue_panel)
        row.setToolTip("\n".join(str(i.path) for i in inputs[:10]) + ("\n…" if len(inputs) > 10 else ""))
        row.set_media(logic.output_kind(str(getattr(opts, "mode", "music"))))
        row.cancel_requested.connect(self._on_cancel)
        row.retry_requested.connect(self._on_retry)
        row.remove_requested.connect(self._on_remove)
        row.bind(job)
        job.finished.connect(self._on_job_done_path)
        job.failed.connect(self._on_job_failed_key)
        self.queue_panel.add_row(row)
        if first is not None and self._thumbs.get(str(first)) is not None:
            row.set_thumbnail(self._thumbs[str(first)])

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
        Toast.show_message(self, tr("merge.toast_done", name=os.path.basename(out_path) or out_path), "success")
        self.queue_panel.refresh()

    @Slot(str, str)
    def _on_job_failed_key(self, key: str, _raw: str) -> None:
        params = getattr(self.sender(), "error_params", None)
        reason = tr_safe(logic.merge_error_key(key), **(params if isinstance(params, dict) else {}))
        Toast.show_message(self, tr("merge.toast_failed", reason=reason), "error")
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
                log.info("cannot remove %s from merge queue", job_id)
                return
        self.queue_panel.remove_row(job_id)

    def _on_clear_finished(self, ids: list) -> None:
        for job_id in ids:
            self._on_remove(job_id)

    # ===================================================================== i18n / theme
    def retranslate(self) -> None:
        self.header.retranslate()
        self.mode_switch.retranslate()
        for card in (self.sources_card, self.options_card, self.output_card):
            card.retranslate()
        self.btn_clear.setText(tr("merge.btn_clear"))
        self.btn_clear.setToolTip(tr("merge.btn_clear_hint"))
        self.drop.retranslate()
        for slot in self.slots.values():
            slot.retranslate()
        for lst in self.lists.values():
            for row in lst.rows():
                if isinstance(row, MediaRow):
                    row.retranslate()
                    if row.info is False:
                        key, params = self._fail.get(row.path, ("error.probe_failed", {"name": row.name}))
                        row.set_failed_text(tr_safe(key, **params))
        for slot in self.slots.values():
            if slot.info is False:
                key, params = self._fail.get(slot.path, ("error.probe_failed", {"name": os.path.basename(slot.path)}))
                slot.set_failed_text(tr_safe(key, **params))
        for lbl in self.findChildren(FieldLabel):
            lbl.retranslate()
        for combo in (self.combo_mix, self.combo_length, self.combo_transition, self.combo_frame, self.combo_fps,
                      self.combo_vformat, self.combo_aformat, self.combo_sr, self.combo_bd, self.combo_mux_length):
            retranslate_combo(combo)
        self._fill_seconds(self.combo_fade_in, logic.FADE_SECONDS, "merge.opt.off", "merge.seconds")
        self._fill_seconds(self.combo_fade_out, logic.FADE_SECONDS, "merge.opt.off", "merge.seconds")
        self._fill_seconds(self.combo_crossfade, logic.CROSSFADE_SECONDS, "merge.join.butt", "merge.join.crossfade")
        self._fill_seconds(self.combo_gap, logic.GAP_SECONDS, "merge.opt.no_gap", "merge.seconds")
        self.chk_loop.setText(tr("merge.opt.loop"))
        self.lbl_music_start.setToolTip(tr("merge.opt.music_start_hint"))
        self.music_start.setToolTip(tr("merge.opt.music_start_hint"))
        self.lbl_music_at.setToolTip(tr("merge.opt.music_at_hint"))
        self.music_at.setToolTip(tr("merge.opt.music_at_hint"))
        self.music_start.setAccessibleName(tr("merge.opt.music_start"))
        self.music_at.setAccessibleName(tr("merge.opt.music_at"))
        self._update_volume_labels()
        self.lbl_q_small.setText(tr("convert.quality_small"))
        self.lbl_q_high.setText(tr("convert.quality_high"))
        self.quality.setAccessibleName(tr("convert.quality"))
        self.chk_hw.setText(tr("convert.hw_use"))
        self.chk_hw.setToolTip(tr("convert.hw_accel_hint"))
        self.combo_vformat.setToolTip(tr("merge.format.tooltip"))
        self.chk_loudnorm.setText(tr("merge.opt.loudnorm"))
        self.offset.setAccessibleName(tr("merge.opt.offset"))
        self.offset.setToolTip(tr("merge.opt.offset_hint"))
        self.offset_hint.setText(tr("merge.opt.offset_hint"))
        self.chk_share.setText(tr("merge.opt.share_mp4"))
        self._set_share_ok(self._share_ok)
        self.output.retranslate()
        self.name_edit.setAccessibleName(tr("merge.output_name"))
        self.btn_merge.setText(tr("merge.btn_merge"))
        self.queue_panel.retranslate()
        for name, combo in (("merge.opt.orig_audio", self.combo_mix), ("merge.opt.length", self.combo_length),
                            ("merge.opt.fade_in", self.combo_fade_in), ("merge.opt.fade_out", self.combo_fade_out),
                            ("merge.opt.transition", self.combo_transition),
                            ("merge.opt.transition_s", self.combo_transition_s), ("merge.opt.frame", self.combo_frame),
                            ("convert.fps", self.combo_fps), ("merge.opt.format", self.combo_vformat),
                            ("merge.opt.track_join", self.combo_crossfade), ("merge.opt.gap", self.combo_gap),
                            ("merge.opt.format", self.combo_aformat), ("convert.sample_rate", self.combo_sr),
                            ("convert.bit_depth", self.combo_bd), ("merge.opt.length", self.combo_mux_length)):
            combo.setAccessibleName(tr(name))
        self._update_texts_for_mode()
        self._apply_enabled_states()
        if not self._ready:
            self._refresh_readiness()
        elif self.banner.isVisible():
            self._refresh_readiness()
        self._update_default_name()
        for grid in self.option_pages.values():
            grid.refresh()
        self.output_grid.refresh()
        self.refresh_plan()

    def on_theme_changed(self, *_: object) -> None:
        self.mode_switch.on_theme_changed()
        set_icon(self.btn_merge, "icons/merge.svg", "accent_fg", 16)
        self.drop.on_theme_changed()
        self.output.on_theme_changed()
        self.banner.on_theme_changed()
        self.warn_banner.on_theme_changed()
        self.queue_panel.on_theme_changed()
        for slot in self.slots.values():
            slot.on_theme_changed()
        for lst in self.lists.values():
            for row in lst.rows():
                if isinstance(row, MediaRow):
                    row.on_theme_changed()
