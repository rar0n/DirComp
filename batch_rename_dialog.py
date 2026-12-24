"""
BatchRenameDialog: the dialog behind Rename (button, right-click, F2)
when more than one item is selected. The rules and checks are in
batch_rename.py; this only edits a batch_rename.Rules and shows the
preview that `build_plan(rules, kinds, also_other)` (TransferMixin)
returns for it, live as anything changes.

Rename stays disabled while any row has a problem (shown in red, with the
reason), or while nothing would change.
"""

from __future__ import annotations

import os
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QBrush
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QGridLayout,
    QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QRadioButton, QSpinBox, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)

import batch_rename as br
import dateformat

KIND_FILES, KIND_FOLDERS, KIND_BOTH = 0, 1, 2
_PROBLEM_FG = QColor("#E04040")


class BatchRenameDialog(QDialog):
    def __init__(self, parent, n_selected: int, build_plan, rules: br.Rules, kinds: int,
                 other_pane_available: bool, also_other: bool, root_of=None):
        super().__init__(parent)
        self.setWindowTitle("Batch rename")
        self._build_plan = build_plan
        self._other_available = other_pane_available
        self._root_of = root_of or (lambda path: "")
        self.plan = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(120)
        self._timer.timeout.connect(self._refresh)

        lay = QVBoxLayout(self)

        # Which of the selected items.
        top = QHBoxLayout()
        top.addWidget(QLabel(f"{n_selected} selected items. Rename:"))
        self.kind_group = QButtonGroup(self)
        for kid, text in ((KIND_FILES, "Files"), (KIND_FOLDERS, "Folders"), (KIND_BOTH, "Both")):
            rb = QRadioButton(text)
            self.kind_group.addButton(rb, kid)
            top.addWidget(rb)
        self.kind_group.button(kinds).setChecked(True)
        self.kind_group.idToggled.connect(lambda _id, on: on and self._changed())
        top.addStretch(1)
        lay.addLayout(top)

        parts = ("Name", "Extension", "Name + extension")

        # 1. Find & replace.
        find_box = QGroupBox("1. Find and replace")
        fg = QGridLayout(find_box)
        self.find_edit = QLineEdit(rules.find)
        self.find_edit.setToolTip("Find: the text to look for (leave empty to skip this step).")
        self.replace_edit = QLineEdit(rules.replace)
        self.replace_edit.setToolTip("Replace: what found text becomes (RegEx: \\1 or \\g<name> for groups).")
        fg.addWidget(QLabel("Find:"), 0, 0)
        fg.addWidget(self.find_edit, 0, 1)
        fg.addWidget(QLabel("Replace with:"), 1, 0)
        fg.addWidget(self.replace_edit, 1, 1)
        opts = QHBoxLayout()
        self.find_mode_combo = QComboBox()
        self.find_mode_combo.addItems(["Text", "Wildcard", "RegEx"])
        self.find_mode_combo.setCurrentIndex(rules.find_mode)
        self.find_mode_combo.setToolTip("Find mode: plain text, wildcards (* any run, ? one character) or a regular expression.")
        self.match_case_cb = QCheckBox("Match case")
        self.match_case_cb.setChecked(rules.match_case)
        self.find_part_combo = QComboBox()
        self.find_part_combo.addItems(parts)
        self.find_part_combo.setCurrentIndex(rules.find_part)
        opts.addWidget(self.find_mode_combo)
        opts.addWidget(self.match_case_cb)
        opts.addSpacing(12)
        opts.addWidget(QLabel("in"))
        opts.addWidget(self.find_part_combo)
        opts.addStretch(1)
        fg.addLayout(opts, 2, 1)
        lay.addWidget(find_box)

        # 2. Pattern.
        pat_box = QGroupBox("2. New name")
        pg = QGridLayout(pat_box)
        self.name_pattern_edit = QLineEdit(rules.name_pattern)
        self.name_pattern_edit.setToolTip("Name pattern: the new name; <name> is the current name after step 1.")
        self.ext_pattern_edit = QLineEdit(rules.ext_pattern)
        self.ext_pattern_edit.setToolTip("Extension pattern: the new extension, without the dot (folders have none).")
        pg.addWidget(QLabel("Name:"), 0, 0)
        pg.addWidget(self.name_pattern_edit, 0, 1)
        pg.addWidget(QLabel("Extension:"), 1, 0)
        pg.addWidget(self.ext_pattern_edit, 1, 1)
        tokens = QLabel("Tokens: <name>  <ext>  <n> counter  <date>  <parent> folder name")
        tokens.setEnabled(False)
        pg.addWidget(tokens, 2, 1)
        counter = QHBoxLayout()
        self.counter_start_spin = self._spin(0, 999999, rules.counter_start, "Counter start: the first <n>.")
        self.counter_step_spin = self._spin(-1000, 1000, rules.counter_step, "Counter step: added to <n> for each next item.")
        self.counter_digits_spin = self._spin(1, 12, rules.counter_digits, "Counter digits: <n> padded with leading zeros to this many digits.")
        for text, spin in (("<n> start", self.counter_start_spin), ("step", self.counter_step_spin),
                           ("digits", self.counter_digits_spin)):
            counter.addWidget(QLabel(text))
            counter.addWidget(spin)
        counter.addStretch(1)
        pg.addLayout(counter, 3, 1)
        date_row = QHBoxLayout()
        date_row.addWidget(QLabel("<date>"))
        self.date_source_combo = QComboBox()
        self.date_source_combo.addItems(["Modified", "Accessed", "Created" if os.name == "nt" else "Changed"])
        self.date_source_combo.setCurrentIndex(rules.date_source)
        # The Settings tab's Date format choices, shown as they come out in a
        # file name (no slashes, see br.format_date).
        sample = datetime(2026, 12, 31)
        self.date_format_combo = QComboBox()
        self.date_format_combo.addItem(
            f"System locale ({br.format_date(dateformat.locale_pattern(), sample)})", dateformat.LOCALE)
        for format_id, (_label, pattern) in dateformat.PRESETS.items():
            shown = br.format_date(pattern, sample)
            self.date_format_combo.addItem(f"{shown}  ({pattern.replace('/', '-')})", format_id)
        self.date_format_combo.addItem("Custom", dateformat.CUSTOM)
        self.date_format_combo.setCurrentIndex(max(0, self.date_format_combo.findData(rules.date_format_id)))
        self.date_format_combo.setToolTip(
            "Date format: how <date> is written; characters a file name can't have become - (a colon becomes ;).")
        self.date_format_edit = QLineEdit(rules.date_custom)
        self.date_format_edit.setToolTip(
            "Custom pattern: yyyy / yy = year, MM / M = month (MMM / MMMM = name), dd / d = day, "
            "HH mm ss = time, 'text' = as it is; or Python codes such as %Y%m%d.")
        date_row.addWidget(self.date_source_combo)
        date_row.addWidget(QLabel("format"))
        date_row.addWidget(self.date_format_combo)
        date_row.addWidget(self.date_format_edit, 1)
        pg.addLayout(date_row, 4, 1)
        self.date_format_combo.currentIndexChanged.connect(lambda _i: self._sync_date_format())
        self._sync_date_format()
        lay.addWidget(pat_box)

        # 3. Case.
        case_box = QGroupBox("3. Case")
        cg = QHBoxLayout(case_box)
        self.case_combo = QComboBox()
        self.case_combo.addItems(["Unchanged", "lower case", "UPPER CASE", "Title Case"])
        self.case_combo.setCurrentIndex(rules.case)
        self.case_part_combo = QComboBox()
        self.case_part_combo.addItems(parts)
        self.case_part_combo.setCurrentIndex(rules.case_part)
        cg.addWidget(self.case_combo)
        cg.addWidget(QLabel("for"))
        cg.addWidget(self.case_part_combo)
        cg.addStretch(1)
        lay.addWidget(case_box)

        # Options.
        opt_row = QHBoxLayout()
        self.ignore_windows_cb = QCheckBox("Ignore Windows")
        self.ignore_windows_cb.setToolTip(
            "Ignore Windows: allow characters, names and path lengths Windows won't accept (not on Windows itself).")
        self.ignore_windows_cb.setChecked(rules.ignore_windows and not br.IS_WINDOWS)
        self.ignore_windows_cb.setEnabled(not br.IS_WINDOWS)
        opt_row.addWidget(self.ignore_windows_cb)
        self.also_other_cb = QCheckBox("Also rename matches in the other pane")
        self.also_other_cb.setToolTip(
            "Also rename matches in the other pane: give the items at the same place there the same new names (starts on with Synchronize Views).")
        self.also_other_cb.setChecked(also_other and other_pane_available)
        self.also_other_cb.setVisible(other_pane_available)
        opt_row.addWidget(self.also_other_cb)
        opt_row.addStretch(1)
        lay.addLayout(opt_row)

        # Preview.
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Old name", "New name", "Folder / problem"])
        self.table.setToolTip("Preview: tinted rows are the matching items in the other pane.")
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Interactive)
        header.setSectionResizeMode(1, QHeaderView.Interactive)
        header.setStretchLastSection(True)
        self.table.setMinimumHeight(220)
        lay.addWidget(self.table, 1)

        self.summary = QLabel()
        lay.addWidget(self.summary)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText("Rename")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)

        for edit in (self.find_edit, self.replace_edit, self.name_pattern_edit, self.ext_pattern_edit,
                     self.date_format_edit):
            edit.textChanged.connect(self._changed)
        for combo in (self.find_mode_combo, self.find_part_combo, self.date_source_combo, self.date_format_combo,
                      self.case_combo,
                      self.case_part_combo):
            combo.currentIndexChanged.connect(self._changed)
        for spin in (self.counter_start_spin, self.counter_step_spin, self.counter_digits_spin):
            spin.valueChanged.connect(self._changed)
        for cb in (self.match_case_cb, self.ignore_windows_cb, self.also_other_cb):
            cb.toggled.connect(self._changed)

        self.resize(820, 640)
        self._refresh()
        self.find_edit.setFocus()

    @staticmethod
    def _spin(lo, hi, value, tip):
        spin = QSpinBox()
        spin.setRange(lo, hi)
        spin.setValue(value)
        spin.setToolTip(tip)
        return spin

    # ------------------------------------------------------------ values

    def _date_pattern(self) -> str:
        format_id = self.date_format_combo.currentData()
        if format_id == dateformat.CUSTOM:
            return self.date_format_edit.text()  # freer than the Settings tab's: see br.format_date
        return dateformat.pattern_for(format_id)

    def _sync_date_format(self):
        self.date_format_edit.setEnabled(self.date_format_combo.currentData() == dateformat.CUSTOM)

    def rules(self) -> br.Rules:
        return br.Rules(
            find=self.find_edit.text(), replace=self.replace_edit.text(),
            find_mode=self.find_mode_combo.currentIndex(), match_case=self.match_case_cb.isChecked(),
            find_part=self.find_part_combo.currentIndex(),
            name_pattern=self.name_pattern_edit.text(), ext_pattern=self.ext_pattern_edit.text(),
            counter_start=self.counter_start_spin.value(), counter_step=self.counter_step_spin.value(),
            counter_digits=self.counter_digits_spin.value(),
            date_source=self.date_source_combo.currentIndex(),
            date_format_id=self.date_format_combo.currentData(), date_custom=self.date_format_edit.text(),
            date_format=self._date_pattern(),
            case=self.case_combo.currentIndex(), case_part=self.case_part_combo.currentIndex(),
            ignore_windows=self.ignore_windows_cb.isChecked(),
        )

    def kinds(self) -> int:
        return self.kind_group.checkedId()

    def also_other(self) -> bool:
        return self._other_available and self.also_other_cb.isChecked()

    # ------------------------------------------------------------ preview

    def _changed(self, *_args):
        self._timer.start()

    def _refresh(self):
        self.plan, error = self._build_plan(self.rules(), self.kinds(), self.also_other())
        items = self.plan.items
        self.table.setUpdatesEnabled(False)
        self.table.setRowCount(len(items))
        dim = QBrush(self.palette().color(self.palette().ColorGroup.Disabled, self.palette().ColorRole.Text))
        red = QBrush(_PROBLEM_FG)
        # The other pane's rows: tinted, each right under its own item.
        base = self.palette().color(self.palette().ColorRole.Base)
        tint_src = self.palette().color(self.palette().ColorRole.Highlight)
        tint = QBrush(QColor(*(round(b * 0.8 + t * 0.2) for b, t in
                               ((base.red(), tint_src.red()), (base.green(), tint_src.green()),
                                (base.blue(), tint_src.blue())))))
        for row, it in enumerate(items):
            folder = os.path.dirname(it.path)
            root = self._root_of(it.path)
            shown_folder = os.path.relpath(folder, os.path.dirname(root)) if root else folder
            cells = (it.old_name + ("/" if it.is_dir else ""), it.new_name + ("/" if it.is_dir else ""),
                     it.problem or shown_folder)
            for col, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                if it.problem:
                    cell.setForeground(red)
                elif not it.changed:
                    cell.setForeground(dim)
                if it.other_pane:
                    cell.setBackground(tint)
                self.table.setItem(row, col, cell)
        self.table.setUpdatesEnabled(True)
        # Name columns follow their contents, within the room the dialog
        # gives them (see _fit_columns); the last one takes the rest.
        self._wanted_widths = []
        for col in (0, 1):
            self.table.resizeColumnToContents(col)
            self._wanted_widths.append(self.table.columnWidth(col))
        self._fit_columns()
        self.table.resizeRowsToContents()

        changes = len(self.plan.changes)
        problems = len(self.plan.problems)
        unchanged = len(items) - changes - problems
        if error:
            text = error
        elif not items:
            text = "Nothing of this kind is selected."
        else:
            others = sum(1 for it in self.plan.changes if it.other_pane)
            text = f"{changes} to rename" + (f" ({others} in the other pane)" if others else "") + f", {unchanged} unchanged"
            if problems:
                text += f", {problems} with a problem (fix them to rename)"
        self.summary.setText(text)
        self.summary.setStyleSheet("color: #E04040;" if (error or problems) else "")
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(bool(changes) and not problems and not error)

    def _fit_columns(self):
        """Old name / New name: as wide as their contents, but each at most
        40 % of the table (they shrink and grow with the dialog), never
        under 80 px."""
        wanted = getattr(self, "_wanted_widths", None)
        if not wanted:
            return
        room = self.table.viewport().width()
        for col, want in enumerate(wanted):
            self.table.setColumnWidth(col, max(80, min(want, int(room * 0.4))))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_columns()

    def accept(self):
        self._timer.stop()
        self._refresh()  # what is renamed is what was last checked
        if self.plan.changes and not self.plan.problems:
            super().accept()
