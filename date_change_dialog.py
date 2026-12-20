"""
ChangeDatesDialog: the dialog behind the File Op group's Dates button
(and File operations... > Change dates). The rules and the work are in
date_change.py; this edits a date_change.Rules and shows the preview that
`build_plan(rules, kinds, include_contents, also_other)` (DateOpsMixin)
returns for it, live as anything changes.

Change stays disabled while nothing would change. Rows with a problem
(can't be read, date out of range) are left out, and rows the rule gives
no date (no match, no date in the name) are skipped.
"""

from __future__ import annotations

import os
from datetime import datetime

from PySide6.QtCore import QDateTime, Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QDateTimeEdit, QDialog, QDialogButtonBox,
    QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QRadioButton, QSpinBox,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

import date_change as dc

KIND_FILES, KIND_FOLDERS, KIND_BOTH = 0, 1, 2
_PROBLEM_FG = QColor("#E04040")


class ChangeDatesDialog(QDialog):
    def __init__(self, parent, n_selected: int, build_plan, rules: "dc.Rules | None", kinds: int,
                 start_ns: int, other_pane_available: bool, also_other: bool, root_of=None,
                 include_contents: bool = False):
        super().__init__(parent)
        self.setWindowTitle("Change dates")
        self._build_plan = build_plan
        self._other_available = other_pane_available
        self._root_of = root_of or (lambda path: "")
        self.plan = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._refresh)
        rules = rules or dc.Rules(set_ns=start_ns)

        lay = QVBoxLayout(self)

        # Which items.
        top = QHBoxLayout()
        top.addWidget(QLabel(f"{n_selected} selected items. Change:"))
        self.kind_group = QButtonGroup(self)
        for kid, text in ((KIND_FILES, "Files"), (KIND_FOLDERS, "Folders"), (KIND_BOTH, "Both")):
            rb = QRadioButton(text)
            self.kind_group.addButton(rb, kid)
            top.addWidget(rb)
        self.kind_group.button(kinds).setChecked(True)
        self.kind_group.idToggled.connect(lambda _id, on: on and self._changed())
        top.addSpacing(12)
        self.contents_cb = QCheckBox("Include contents of selected folders")
        self.contents_cb.setToolTip(
            "Include contents of selected folders: also change everything inside the selected folders, at all levels.")
        self.contents_cb.setChecked(include_contents)
        top.addWidget(self.contents_cb)
        top.addStretch(1)
        lay.addLayout(top)

        # Which dates.
        fields_box = QGroupBox("Dates to change")
        fl = QHBoxLayout(fields_box)
        self.field_cbs = {}
        for f in dc.FIELDS:
            cb = QCheckBox(dc.FIELD_NAMES[f])
            cb.setChecked(f in rules.fields and f in dc.SETTABLE)
            if f not in dc.SETTABLE:
                cb.setEnabled(False)
                cb.setToolTip("Created: can only be set on Windows (Linux has no way to set it).")
            fl.addWidget(cb)
            self.field_cbs[f] = cb
        fl.addStretch(1)
        lay.addWidget(fields_box)

        # How.
        how_box = QGroupBox("New date")
        hg = QGridLayout(how_box)
        self.mode_group = QButtonGroup(self)

        def mode_radio(mode, text, tip, row):
            rb = QRadioButton(text)
            rb.setToolTip(tip)
            self.mode_group.addButton(rb, mode)
            hg.addWidget(rb, row, 0)
            return rb

        mode_radio(dc.MODE_SET, "Set to", "Set to: give the chosen dates this date and time.", 0)
        self.set_edit = QDateTimeEdit()
        self.set_edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.set_edit.setCalendarPopup(True)
        self.set_edit.setDateTime(QDateTime.fromMSecsSinceEpoch(rules.set_ns // 1_000_000))
        self.set_edit.setToolTip("Set to: the new date and time (local time); click a part, e.g. the year, and type or use the arrows / mouse wheel.")
        set_row = QHBoxLayout()
        set_row.addWidget(self.set_edit)
        set_row.addStretch(1)
        hg.addLayout(set_row, 0, 1)

        mode_radio(dc.MODE_YEAR, "Set year only",
                   "Set year only: give the chosen dates this year, keeping each item's own month, day and time.", 1)
        self.year_spin = self._spin(1970, 2100, rules.year if rules.year != 2000 else
                                    QDateTime.currentDateTime().date().year(),
                                    "Set year only: the new year (type it, or use the arrows or mouse wheel).")
        year_row = QHBoxLayout()
        year_row.addWidget(self.year_spin)
        year_note = QLabel("each item keeps its own month, day and time")
        year_note.setEnabled(False)
        year_row.addWidget(year_note)
        year_row.addStretch(1)
        hg.addLayout(year_row, 1, 1)

        mode_radio(dc.MODE_SHIFT, "Shift by", "Shift by: move the chosen dates later (or earlier, with minus).", 2)
        shift = rules.shift_seconds
        sign = -1 if shift < 0 else 1
        shift = abs(shift)
        shift_row = QHBoxLayout()
        self.shift_days = self._spin(-36500, 36500, sign * (shift // 86400), "Shift by: days (minus for earlier).")
        self.shift_hours = self._spin(-23, 23, sign * (shift // 3600 % 24), "Shift by: hours (minus for earlier).")
        self.shift_minutes = self._spin(-59, 59, sign * (shift // 60 % 60), "Shift by: minutes (minus for earlier).")
        self.shift_seconds = self._spin(-59, 59, sign * (shift % 60), "Shift by: seconds (minus for earlier).")
        for spin, text in ((self.shift_days, "days"), (self.shift_hours, "hours"),
                           (self.shift_minutes, "minutes"), (self.shift_seconds, "seconds")):
            shift_row.addWidget(spin)
            shift_row.addWidget(QLabel(text))
        shift_row.addStretch(1)
        hg.addLayout(shift_row, 2, 1)

        self.other_rb = mode_radio(
            dc.MODE_OTHER, "From the other pane",
            "From the other pane: copy each date from the matching item in the other pane (same place there).", 3)
        other_note = QLabel("the matching item's same dates")
        other_note.setEnabled(False)
        hg.addWidget(other_note, 3, 1)
        if not other_pane_available:
            self.other_rb.setEnabled(False)
            self.other_rb.setToolTip("From the other pane: needs a different folder loaded in the other pane.")

        mode_radio(dc.MODE_FIELD, "From another date",
                   "From another date: copy one of the item's own dates into the chosen ones.", 4)
        self.source_combo = QComboBox()
        for f in dc.SOURCES:
            self.source_combo.addItem(dc.FIELD_NAMES[f], f)
        idx = self.source_combo.findData(rules.source_field)
        self.source_combo.setCurrentIndex(max(0, idx))
        self.source_combo.setToolTip("From another date: the item's own date to copy from.")
        src_row = QHBoxLayout()
        src_row.addWidget(self.source_combo)
        src_row.addStretch(1)
        hg.addLayout(src_row, 4, 1)

        mode_radio(dc.MODE_NAME, "From the name",
                   "From the name: read the date from the item's name, e.g. 2023-05-01 or IMG_20230501_143015.", 5)
        self.name_format_edit = QLineEdit(rules.name_format)
        self.name_format_edit.setPlaceholderText("common patterns (2023-05-01, 20230501_1430, 01.05.2023 ...), or a format like %Y%m%d")
        self.name_format_edit.setToolTip(
            "Name format: empty finds common date patterns; or %Y %y %m %d %H %M %S, with * for any text.")
        hg.addWidget(self.name_format_edit, 5, 1)
        hg.setColumnStretch(1, 1)

        mode = rules.mode if (rules.mode != dc.MODE_OTHER or other_pane_available) else dc.MODE_SET
        self.mode_group.button(mode).setChecked(True)
        self.mode_group.idToggled.connect(lambda _id, on: on and self._changed())
        lay.addWidget(how_box)

        # Options.
        opt_row = QHBoxLayout()
        self.also_other_cb = QCheckBox("Also change matches in the other pane")
        self.also_other_cb.setToolTip(
            "Also change matches in the other pane: give the items at the same place there the same new dates "
            "(starts on with Synchronize Views).")
        self.also_other_cb.setChecked(also_other and other_pane_available)
        self.also_other_cb.setVisible(other_pane_available)
        opt_row.addWidget(self.also_other_cb)
        opt_row.addStretch(1)
        lay.addLayout(opt_row)

        # Preview.
        self.table = QTableWidget(0, 0)
        self.table.setToolTip("Preview: tinted rows are the matching items in the other pane.")
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setMinimumHeight(220)
        lay.addWidget(self.table, 1)

        self.summary = QLabel()
        lay.addWidget(self.summary)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText("Change")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)

        for cb in (self.contents_cb, self.also_other_cb, *self.field_cbs.values()):
            cb.toggled.connect(self._changed)
        self.set_edit.dateTimeChanged.connect(self._changed)
        for spin in (self.shift_days, self.shift_hours, self.shift_minutes, self.shift_seconds):
            spin.valueChanged.connect(self._changed)
        self.source_combo.currentIndexChanged.connect(self._changed)
        self.name_format_edit.textChanged.connect(self._changed)
        self.year_spin.valueChanged.connect(self._changed)

        self.resize(900, 640)
        self._refresh()

    @staticmethod
    def _spin(lo, hi, value, tip):
        spin = QSpinBox()
        spin.setRange(lo, hi)
        spin.setValue(value)
        spin.setToolTip(tip)
        return spin

    # ------------------------------------------------------------ values

    def rules(self) -> dc.Rules:
        shift = (self.shift_days.value() * 86400 + self.shift_hours.value() * 3600
                 + self.shift_minutes.value() * 60 + self.shift_seconds.value())
        return dc.Rules(
            fields=tuple(f for f, cb in self.field_cbs.items() if cb.isChecked() and cb.isEnabled()),
            mode=self.mode_group.checkedId(),
            set_ns=self.set_edit.dateTime().toMSecsSinceEpoch() * 1_000_000,
            shift_seconds=shift,
            source_field=self.source_combo.currentData(),
            name_format=self.name_format_edit.text().strip(),
            year=self.year_spin.value(),
        )

    def kinds(self) -> int:
        return self.kind_group.checkedId()

    def include_contents(self) -> bool:
        return self.contents_cb.isChecked()

    def also_other(self) -> bool:
        # Copying from the other pane already reads the matches there.
        return (self._other_available and self.also_other_cb.isChecked()
                and self.mode_group.checkedId() != dc.MODE_OTHER)

    # ------------------------------------------------------------ preview

    def _changed(self, *_args):
        self.also_other_cb.setEnabled(self.mode_group.checkedId() != dc.MODE_OTHER)
        self._timer.start()

    def _refresh(self):
        rules = self.rules()
        self.plan, error = self._build_plan(rules, self.kinds(), self.include_contents(), self.also_other())
        items = self.plan.items
        fields = list(rules.fields)
        headers = ["Name"]
        for f in fields:
            headers += [f"{dc.FIELD_NAMES[f]} now", f"{dc.FIELD_NAMES[f]} new"]
        headers.append("Folder / note")
        self.table.setUpdatesEnabled(False)
        self.table.clear()
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setRowCount(len(items))
        pal = self.palette()
        dim = QBrush(pal.color(pal.ColorGroup.Disabled, pal.ColorRole.Text))
        red = QBrush(_PROBLEM_FG)
        base = pal.color(pal.ColorRole.Base)
        tint_src = pal.color(pal.ColorRole.Highlight)
        tint = QBrush(QColor(*(round(b * 0.8 + t * 0.2) for b, t in
                               ((base.red(), tint_src.red()), (base.green(), tint_src.green()),
                                (base.blue(), tint_src.blue())))))
        bold = self.font()
        bold.setBold(True)
        for row, it in enumerate(items):
            folder = os.path.dirname(os.path.normpath(it.path))
            root = self._root_of(it.path)
            shown_folder = os.path.relpath(folder, os.path.dirname(root)) if root else folder
            cells = [(it.name + ("/" if it.is_dir else ""), False)]
            for f in fields:
                old = it.old.get(f)
                cells.append((dc.format_ns(old), False))
                cells.append((dc.format_ns(it.new[f]) if f in it.new else "", f in it.new))
            cells.append((it.problem or it.skipped or shown_folder, False))
            for col, (text, changed) in enumerate(cells):
                cell = QTableWidgetItem(text)
                if it.problem:
                    cell.setForeground(red)
                elif not it.changed:
                    cell.setForeground(dim)
                if changed:
                    cell.setFont(bold)
                if it.other_pane:
                    cell.setBackground(tint)
                self.table.setItem(row, col, cell)
        header = self.table.horizontalHeader()
        for col in range(len(headers) - 1):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
        self.table.setUpdatesEnabled(True)
        self._wanted_widths = []
        for col in range(len(headers) - 1):
            self.table.resizeColumnToContents(col)
            self._wanted_widths.append(self.table.columnWidth(col))
        self._fit_columns()
        self.table.resizeRowsToContents()

        changes = len(self.plan.changes)
        problems = len(self.plan.problems)
        skipped = sum(1 for it in items if it.skipped and not it.problem)
        unchanged = len(items) - changes - problems - skipped
        if error:
            text = error
        elif not fields:
            text = "Tick at least one date to change."
        elif not items:
            text = "Nothing of this kind is selected."
        else:
            others = sum(1 for it in self.plan.changes if it.other_pane)
            text = f"{changes} to change" + (f" ({others} in the other pane)" if others else "") + f", {unchanged} unchanged"
            if skipped:
                text += f", {skipped} skipped"
            if problems:
                text += f", {problems} with a problem (they are left out)"
        self.summary.setText(text)
        self.summary.setStyleSheet("color: #E04040;" if (error or problems) else "")
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(bool(changes) and not error)

    def _fit_columns(self):
        """The name column at most 30 % of the table, the date columns as
        wide as their contents; the last column takes the rest."""
        wanted = getattr(self, "_wanted_widths", None)
        if not wanted:
            return
        room = self.table.viewport().width()
        self.table.setColumnWidth(0, max(80, min(wanted[0], int(room * 0.3))))
        for col, want in enumerate(wanted[1:], start=1):
            self.table.setColumnWidth(col, want)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_columns()

    def accept(self):
        self._timer.stop()
        self._refresh()  # what is changed is what was last checked
        if self.plan.changes:
            super().accept()
