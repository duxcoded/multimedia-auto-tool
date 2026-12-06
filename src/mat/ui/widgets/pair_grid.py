"""Responsive label/field form: two pairs per row when there is room, one pair per row otherwise.

Vietnamese labels are long, and the 1000 px minimum window leaves ~650 px for a form inside a tab.
A fixed 4-column ``QGridLayout`` would then force a horizontal scrollbar, so ``PairGrid`` measures
the minimum widths of its columns and switches between the two layouts on resize.
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QComboBox, QGridLayout, QLabel, QLayout, QWidget


class PairGrid(QWidget):
    """``add(label, field)`` pairs; ``full=True`` rows always span the whole width."""

    def __init__(self, parent: QWidget | None = None, *, margins: int = 16, h_spacing: int = 12,
                 v_spacing: int = 12) -> None:
        super().__init__(parent)
        self._pairs: list[tuple[QWidget | None, QWidget, bool, bool]] = []
        self._wide: bool | None = None
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(margins, margins, margins, margins)
        self._grid.setHorizontalSpacing(h_spacing)
        self._grid.setVerticalSpacing(v_spacing)
        # The widget's minimum width is ours (narrow layout), not the layout's current one.
        self._grid.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)

    # ---- building ----------------------------------------------------------------------
    def add(self, label: QWidget | None, field: QWidget | QLayout, *, full: bool = False,
            label_top: bool = False) -> QWidget:
        """Add a pair. ``field`` may be a layout (wrapped in a plain widget). Returns the field widget."""
        if isinstance(field, QLayout):
            box = QWidget(self)
            field.setContentsMargins(0, 0, 0, 0)
            box.setLayout(field)
            field = box
        if isinstance(label, QLabel):
            label.setWordWrap(True)  # one-pair-per-row mode may wrap long (Vietnamese) labels
        if isinstance(field, QComboBox):
            # Let combos shrink below their longest item; the popup stays wide enough (see _fit_popups).
            field.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            field.setMinimumContentsLength(8)
        self._pairs.append((label, field, full, label_top))
        return field

    def finish(self) -> None:
        self._relayout(self._fits_wide(self.width() or 10_000))

    # ---- measuring ---------------------------------------------------------------------
    @staticmethod
    def _min_w(w: QWidget | None) -> int:
        if w is None or w.isHidden():
            return 0
        return max(w.minimumSizeHint().width(), w.minimumWidth())

    @staticmethod
    def _label_w(w: QWidget | None) -> int:
        """Unwrapped label width: two pairs per row only when no label has to wrap."""
        if w is None or w.isHidden():
            return 0
        if isinstance(w, QLabel) and w.wordWrap():
            return w.fontMetrics().horizontalAdvance(w.text()) + w.contentsMargins().left() + w.contentsMargins().right() + 4
        return w.sizeHint().width()

    def _margins_w(self) -> int:
        m = self._grid.contentsMargins()
        return m.left() + m.right()

    def wide_min_width(self) -> int:
        cols = [0, 0, 0, 0]
        full_need = 0
        side = 0
        for label, field, full, _ in self._pairs:
            if full:
                full_need = max(full_need, self._label_w(label) + self._min_w(field))
                cols[0] = max(cols[0], self._label_w(label))  # full rows share the first label column
                side = 0
                continue
            cols[side * 2] = max(cols[side * 2], self._label_w(label))
            cols[side * 2 + 1] = max(cols[side * 2 + 1], self._min_w(field))
            side = 1 - side
        sp = self._grid.horizontalSpacing()
        return self._margins_w() + max(sum(cols) + 3 * sp, full_need + sp)

    def narrow_min_width(self) -> int:
        label_w = max((self._min_w(p[0]) for p in self._pairs), default=0)
        field_w = max((self._min_w(p[1]) for p in self._pairs), default=0)
        return self._margins_w() + label_w + self._grid.horizontalSpacing() + field_w

    def _fits_wide(self, width: int) -> bool:
        return width >= self.wide_min_width()

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.narrow_min_width(), self._grid.minimumSize().height())

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.wide_min_width(), self._grid.sizeHint().height())

    @property
    def is_wide(self) -> bool:
        return bool(self._wide)

    # ---- layout ------------------------------------------------------------------------
    def refresh(self) -> None:
        """Re-measure (after a language change) and re-layout if needed."""
        self._fit_popups()
        wide = self._fits_wide(self.width())
        if wide != self._wide:
            self._relayout(wide)
        self.updateGeometry()

    def showEvent(self, event) -> None:  # noqa: ANN001, N802
        super().showEvent(event)
        self.refresh()  # a hidden tab page missed the resizes / language changes

    def resizeEvent(self, event) -> None:  # noqa: ANN001, N802
        super().resizeEvent(event)
        wide = self._fits_wide(event.size().width())
        if wide != self._wide:
            self._relayout(wide)

    def _relayout(self, wide: bool) -> None:
        g = self._grid
        while g.count():
            g.takeAt(0)
        for c in range(4):
            g.setColumnStretch(c, 0)
        top = Qt.AlignmentFlag.AlignTop
        row = side = 0
        for label, field, full, label_top in self._pairs:
            if full or not wide:
                if side:
                    row, side = row + 1, 0
                if label is None and not full:  # e.g. a checkbox: keep it in the field column
                    g.addWidget(field, row, 1)
                elif label is not None:
                    g.addWidget(label, row, 0, top if label_top else Qt.AlignmentFlag(0))
                    g.addWidget(field, row, 1, 1, 3 if wide else 1)
                else:
                    g.addWidget(field, row, 0, 1, 4 if wide else 2)
                row += 1
                continue
            c = side * 2
            if label is not None:
                g.addWidget(label, row, c, top if label_top else Qt.AlignmentFlag(0))
            g.addWidget(field, row, c + 1)
            side = 1 - side
            if side == 0:
                row += 1
        if side:
            row += 1
        g.setColumnStretch(1, 1)
        if wide:
            g.setColumnStretch(3, 1)
        # Wide mode was chosen because labels fit unwrapped: reserve that width (wrapped QLabels under-report it).
        label_cols = [0, 0]
        side = 0
        for label, _field, full, _ in self._pairs:
            if full or not wide:
                label_cols[0] = max(label_cols[0], self._label_w(label) if wide else 0)
                side = 0
                continue
            label_cols[side] = max(label_cols[side], self._label_w(label))
            side = 1 - side
        g.setColumnMinimumWidth(0, label_cols[0])
        g.setColumnMinimumWidth(2, label_cols[1] if wide else 0)
        for r in range(g.rowCount()):
            g.setRowStretch(r, 0)
        g.setRowStretch(row, 1)
        self._wide = wide
        self._fit_popups()
        self.updateGeometry()

    def _fit_popups(self) -> None:
        for _, field, _, _ in self._pairs:
            if isinstance(field, QComboBox):
                view = field.view()
                view.setMinimumWidth(view.sizeHintForColumn(0) + 28)
