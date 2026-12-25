"""SettingsPage: language / theme (applied instantly), download & convert defaults, HW re-detect,
log / engine folders. Every change is saved immediately (``settings.save_current()``)."""

from __future__ import annotations

import logging
import re

from PySide6.QtCore import Qt, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from mat.core import i18n, paths, settings, theme
from mat.core.i18n import tr
from mat.core.settings import DEFAULT_FILENAME_TEMPLATE
from mat.ui import convert_logic as logic
from mat.ui.backend import backend
from mat.ui.bus import bus
from mat.ui.widgets.common import (
    Card,
    FieldLabel,
    PageHeader,
    PathPicker,
    PlainLabel,
    SegmentedControl,
    Spinner,
    combo_value,
    fill_combo,
    open_path,
    retranslate_combo,
    set_combo_value,
    set_icon,
    set_prop,
)
from mat.ui.widgets.toast import Toast
from mat.ui.workers import Task

log = logging.getLogger("mat.ui.settings")

_RATE_RE = re.compile(r"^\d+(\.\d+)?[KMGkmg]?$")
LABEL_MIN_WIDTH = 210


class SettingsPage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._be = backend()
        self._hw_task: Task | None = None
        self._labels: list[FieldLabel] = []
        self._cards: list[Card] = []
        self._build()
        self._load()
        self.retranslate()
        self.on_theme_changed()
        theme.manager().themeChanged.connect(self.on_theme_changed)
        bus().settings_changed.connect(self._on_settings_changed)
        bus().hw_caps_changed.connect(self._on_hw_caps)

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
        self.header = PageHeader("settings.title", "settings.subtitle", content)
        lay.addWidget(self.header)

        # ---- general
        g = self._card("settings.section_general", content, lay)
        self.language = QComboBox(g)
        self.language.setMinimumWidth(220)
        fill_combo(self.language, [("auto", "settings.language_auto", None)]
                   + [(code, None, i18n.LANGUAGE_NAMES[code]) for code in ("vi", "en")])
        self.language.currentIndexChanged.connect(self._on_language)
        self.theme = SegmentedControl((("light", "settings.theme_light", None),
                                       ("dark", "settings.theme_dark", None),
                                       ("auto", "settings.theme_auto_short", None)), g)
        self.theme.changed.connect(self._on_theme)
        self.theme_hint = PlainLabel(parent=g)
        self.theme_hint.setObjectName("hintLabel")
        self.chk_updates = QCheckBox(g)
        self.chk_updates.toggled.connect(self._on_check_updates)
        grid = self._grid(g)
        self._row(grid, 0, "settings.language", self.language, g)
        theme_box = QHBoxLayout()
        theme_box.setSpacing(12)
        theme_box.addWidget(self.theme)
        theme_box.addWidget(self.theme_hint, 1)
        self._row(grid, 1, "settings.theme", theme_box, g)
        self._row(grid, 2, "settings.updates", self.chk_updates, g)

        # ---- download
        d = self._card("settings.section_download", content, lay)
        self.output_dir = PathPicker("dir", parent=d)
        self.output_dir.changed.connect(self._on_output_dir)
        self.template = QLineEdit(d)
        self.template.editingFinished.connect(self._on_template)
        self.btn_template_reset = QPushButton(d)
        self.btn_template_reset.clicked.connect(self._reset_template)
        tpl_box = QVBoxLayout()
        tpl_box.setSpacing(4)
        tpl_row = QHBoxLayout()
        tpl_row.setSpacing(6)
        tpl_row.addWidget(self.template, 1)
        tpl_row.addWidget(self.btn_template_reset)
        tpl_box.addLayout(tpl_row)
        self.template_hint = PlainLabel(parent=d)
        self.template_hint.setObjectName("hintLabel")
        self.template_hint.setWordWrap(True)
        tpl_box.addWidget(self.template_hint)
        self.max_dl = QSpinBox(d)
        self.max_dl.setRange(1, 8)
        self.max_dl.setFixedWidth(90)
        self.max_dl.valueChanged.connect(self._on_max_dl)
        self.rate = QLineEdit(d)
        self.rate.setMinimumWidth(300)
        self.rate.setMaximumWidth(340)
        self.rate.editingFinished.connect(self._on_rate)
        grid = self._grid(d)
        self._row(grid, 0, "settings.output_dir", self.output_dir, d)
        self._row(grid, 1, "settings.filename_template", tpl_box, d, top=True)
        self._row(grid, 2, "settings.max_parallel_downloads", self._left(self.max_dl), d)
        self._row(grid, 3, "download.option_rate_limit", self._left(self.rate), d)

        # ---- convert
        c = self._card("settings.section_convert", content, lay)
        self.convert_dir = PathPicker("dir", placeholder_key="convert.output_same_folder", show_clear=True, parent=c)
        self.convert_dir.changed.connect(self._on_convert_dir)
        self.max_cv = QSpinBox(c)
        self.max_cv.setRange(1, 8)
        self.max_cv.setFixedWidth(90)
        self.max_cv.valueChanged.connect(self._on_max_cv)
        self.chk_hw = QCheckBox(c)
        self.chk_hw.toggled.connect(self._on_hw)
        hw_row = QHBoxLayout()
        hw_row.setSpacing(10)
        self.btn_redetect = QPushButton(c)
        self.btn_redetect.clicked.connect(self.redetect_hw)
        hw_row.addWidget(self.btn_redetect)
        self.hw_spinner = Spinner(16, c)
        hw_row.addWidget(self.hw_spinner)
        self.hw_status = PlainLabel(parent=c)
        self.hw_status.setObjectName("hintLabel")
        self.hw_status.setWordWrap(True)
        hw_row.addWidget(self.hw_status, 1)
        hw_box = QVBoxLayout()
        hw_box.setSpacing(8)
        hw_box.addWidget(self.chk_hw)
        hw_box.addLayout(hw_row)
        grid = self._grid(c)
        self._row(grid, 0, "settings.convert_output_dir", self.convert_dir, c)
        self._row(grid, 1, "settings.max_parallel_converts", self._left(self.max_cv), c)
        self._row(grid, 2, "convert.hw_accel", hw_box, c, top=True)

        # ---- folders
        f = self._card("settings.section_folders", content, lay)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_logs = QPushButton(f)
        self.btn_logs.clicked.connect(lambda: self._open_dir(paths.logs_dir()))
        self.btn_engines = QPushButton(f)
        self.btn_engines.clicked.connect(lambda: self._open_dir(paths.bin_dir()))
        self.btn_settings_dir = QPushButton(f)
        self.btn_settings_dir.clicked.connect(lambda: self._open_dir(paths.config_dir()))
        for b in (self.btn_logs, self.btn_engines, self.btn_settings_dir):
            row.addWidget(b)
        row.addStretch(1)
        f.body.addLayout(row)
        lay.addStretch(1)

    def _card(self, key: str, parent: QWidget, lay: QVBoxLayout) -> Card:
        card = Card(key, parent)
        self._cards.append(card)
        lay.addWidget(card)
        return card

    @staticmethod
    def _grid(card: Card) -> QGridLayout:
        grid = QGridLayout()
        grid.setHorizontalSpacing(20)
        grid.setVerticalSpacing(14)
        grid.setColumnStretch(1, 1)
        card.body.addLayout(grid)
        return grid

    @staticmethod
    def _left(widget: QWidget) -> QHBoxLayout:
        box = QHBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(widget)
        box.addStretch(1)
        return box

    def _row(self, grid: QGridLayout, r: int, key: str, field: object, parent: QWidget, top: bool = False) -> None:
        label = FieldLabel(key, parent)
        label.setWordWrap(True)
        label.setMinimumWidth(LABEL_MIN_WIDTH)
        label.setMaximumWidth(LABEL_MIN_WIDTH + 40)
        self._labels.append(label)
        align = Qt.AlignmentFlag.AlignTop if top else Qt.AlignmentFlag.AlignVCenter
        if top:
            label.setContentsMargins(0, 6, 0, 0)
        grid.addWidget(label, r, 0, align)
        if isinstance(field, QWidget):
            grid.addWidget(field, r, 1)
        else:
            grid.addLayout(field, r, 1)  # type: ignore[arg-type]

    # ===================================================================== load / save
    def _load(self) -> None:
        s = settings.current()
        self._loading = True
        set_combo_value(self.language, s.language)
        self.theme.set_value(s.theme)
        self.chk_updates.setChecked(s.check_updates_on_start)
        self.output_dir.set_path(str(s.effective_output_dir()))
        self.template.setText(s.filename_template)
        self.max_dl.setValue(s.max_parallel_downloads)
        self.rate.setText(s.rate_limit)
        self.convert_dir.set_path(s.convert_output_dir)
        self.max_cv.setValue(s.max_parallel_converts)
        self.chk_hw.setChecked(s.hw_accel)
        self._loading = False
        self._update_theme_hint()

    def _save(self, field: str) -> None:
        if getattr(self, "_loading", False):
            return
        settings.save_current()
        bus().settings_changed.emit(field)

    def _on_language(self, *_: object) -> None:
        if getattr(self, "_loading", False):
            return
        value = combo_value(self.language)
        settings.current().language = value
        self._save("language")
        i18n.translator().load(i18n.resolve_language(value))

    def _on_theme(self, value: str) -> None:
        settings.current().theme = value
        self._save("theme")
        theme.apply(value)
        self._update_theme_hint()

    def _update_theme_hint(self) -> None:
        if self.theme.value() == "auto":
            eff = theme.manager().effective
            self.theme_hint.setText(tr("settings.theme_auto_now", mode=tr(f"settings.theme_{eff}")))
        else:
            self.theme_hint.setText("")

    def _on_check_updates(self, checked: bool) -> None:
        settings.current().check_updates_on_start = checked
        self._save("check_updates_on_start")

    def _on_output_dir(self, value: str) -> None:
        settings.current().output_dir = value
        self._save("output_dir")
        if not value:
            self.output_dir.set_path(str(settings.current().effective_output_dir()))

    def _on_template(self) -> None:
        value = self.template.text().strip()
        valid = bool(value) and "%(" in value
        set_prop(self.template, "invalid", not valid)
        if not valid:
            Toast.show_message(self, tr("settings.filename_template_invalid"), "error")
            return
        if value != settings.current().filename_template:
            settings.current().filename_template = value
            self._save("filename_template")

    def _reset_template(self) -> None:
        self.template.setText(DEFAULT_FILENAME_TEMPLATE)
        self._on_template()

    def _on_max_dl(self, value: int) -> None:
        settings.current().max_parallel_downloads = value
        self._be.set_max_parallel("download", value)
        self._save("max_parallel_downloads")

    def _on_max_cv(self, value: int) -> None:
        settings.current().max_parallel_converts = value
        self._be.set_max_parallel("convert", value)
        self._save("max_parallel_converts")

    def _on_rate(self) -> None:
        value = self.rate.text().strip()
        valid = not value or bool(_RATE_RE.match(value))
        set_prop(self.rate, "invalid", not valid)
        if not valid:
            Toast.show_message(self, tr("settings.rate_limit_invalid"), "error")
            return
        if value != settings.current().rate_limit:
            settings.current().rate_limit = value
            self._save("rate_limit")

    def _on_convert_dir(self, value: str) -> None:
        settings.current().convert_output_dir = value
        self._save("convert_output_dir")

    def _on_hw(self, checked: bool) -> None:
        settings.current().hw_accel = checked
        self._save("hw_accel")

    @Slot(str)
    def _on_settings_changed(self, field: str) -> None:
        """Keep in sync with edits made on the Download / Convert pages."""
        s = settings.current()
        self._loading = True
        if field == "output_dir":
            self.output_dir.set_path(str(s.effective_output_dir()))
        elif field == "convert_output_dir":
            self.convert_dir.set_path(s.convert_output_dir)
        elif field == "hw_accel":
            self.chk_hw.setChecked(s.hw_accel)
        self._loading = False

    # ===================================================================== hardware
    def redetect_hw(self) -> None:
        if not self._be.can_detect_hw():
            self.hw_status.setText(tr("common.module_not_ready", feature=tr("convert.hw_accel")))
            return
        if self._hw_task is not None and self._hw_task.running:
            return
        be = self._be
        task = Task(lambda _t: be.detect_hw(force=True), name="mat-hw-redetect")
        task.done.connect(self._on_hw_done)
        task.failed.connect(self._on_hw_failed)
        self._hw_task = task
        self.btn_redetect.setEnabled(False)
        self.hw_spinner.start()
        self.hw_status.setText(tr("convert.hw_detecting"))
        task.start()

    @Slot(object)
    def _on_hw_done(self, result: object) -> None:
        self._hw_task = None
        caps, fresh = result  # type: ignore[misc]
        if fresh:
            self._be.remember_hw_caps(caps)
        self.btn_redetect.setEnabled(True)
        self.hw_spinner.stop()
        self._show_caps(caps)
        bus().hw_caps_changed.emit(caps)

    @Slot(str, str, object)
    def _on_hw_failed(self, key: str, _raw: str, _params: dict) -> None:
        self._hw_task = None
        self.btn_redetect.setEnabled(True)
        self.hw_spinner.stop()
        self.hw_status.setText(tr(key))

    @Slot(object)
    def _on_hw_caps(self, caps: object) -> None:
        if self._hw_task is None:
            self._show_caps(caps)

    def _show_caps(self, caps: object) -> None:
        self._caps = caps
        summary = logic.hw_summary(caps)
        self.hw_status.setText(tr("convert.hw_found", name=summary) if summary else tr("convert.hw_none"))

    def _open_dir(self, path: object) -> None:
        from pathlib import Path

        p = Path(str(path))
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError:
            log.warning("cannot create %s", p)
        open_path(p)

    # ===================================================================== i18n / theme
    def retranslate(self) -> None:
        """Refresh every visible string from the active language."""
        self._loading = True
        self.header.retranslate()
        for card in self._cards:
            card.retranslate()
        for label in self._labels:
            label.retranslate()
        retranslate_combo(self.language)
        self.theme.retranslate()
        self.chk_updates.setText(tr("settings.check_updates_on_start"))
        self.output_dir.retranslate()
        self.btn_template_reset.setText(tr("settings.btn_default"))
        self.template_hint.setText(tr("settings.filename_template_hint"))
        self.rate.setPlaceholderText(tr("download.rate_limit_placeholder"))
        self.convert_dir.retranslate()
        self.chk_hw.setText(tr("settings.hw_accel"))
        self.btn_redetect.setText(tr("settings.btn_redetect_hw"))
        self.btn_logs.setText(tr("about.btn_open_logs"))
        self.btn_engines.setText(tr("settings.btn_open_engines_dir"))
        self.btn_settings_dir.setText(tr("settings.btn_open_settings_dir"))
        caps = getattr(self, "_caps", None)
        if self._hw_task is not None and self._hw_task.running:
            self.hw_status.setText(tr("convert.hw_detecting"))
        elif caps is not None:
            self._show_caps(caps)
        else:
            self.hw_status.setText(tr("settings.hw_hint"))
        self._update_theme_hint()
        self._loading = False

    def on_theme_changed(self, *_: object) -> None:
        self.theme.on_theme_changed()
        self.output_dir.on_theme_changed()
        self.convert_dir.on_theme_changed()
        set_icon(self.btn_redetect, "icons/chip.svg", "fg", 16)
        set_icon(self.btn_logs, "icons/log.svg", "fg", 16)
        set_icon(self.btn_engines, "icons/folder_open.svg", "fg", 16)
        set_icon(self.btn_settings_dir, "icons/settings.svg", "fg", 16)
        self._update_theme_hint()
