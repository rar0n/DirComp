"""
Right-click menu -> File operations -> "Compare Hash / Fingerprint...":
does this file have the hash (or fingerprint) I was given? A field for the
value, its type (guessed from the value's length), Compare and Cancel, and a
progress bar while the file is read.

  - digest_in: finds the value in pasted text (no Qt).
  - HashCompareDialog: the dialog. It knows nothing of panes or caches; it
    asks `lookup` for an already known digest and `compute` for a new one.
  - HashCompareMixin: opens it, and supplies those two from HashOpsMixin.

A digest that is already stored is used at once and marked as such; "Read
file again" then hashes the file itself, which also finds contents that
changed without the size or date changing. The comparison type chosen in the
Settings tab is never touched. A new digest is stored like any other.
"""

from __future__ import annotations

import os
import re
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QProgressBar,
    QPushButton, QVBoxLayout,
)

from constants import CMP_FINGERPRINT, CMP_HASH, HASH_ALGORITHMS, format_bytes

# Hex digits of each HASH_ALGORITHMS entry's value.
DIGEST_LENGTHS = {"MD5": 32, "SHA-1": 40, "SHA-256": 64, "BLAKE2b": 128}
_LENGTHS = frozenset(DIGEST_LENGTHS.values())
_HEX_RUN = re.compile(r"(?<![0-9a-zA-Z])[0-9a-fA-F]+(?![0-9a-zA-Z])")
_BAR_STEPS = 1000
_PUMP_SECONDS = 0.05


def digest_in(text: str, file_name: str = "") -> str:
    """The hash value in pasted `text`, in lower case, or "". Takes a plain
    value, one with a label ("sha256:..."), one written in groups ("AB CD
    ..." / "ab:cd:..."), and sha256sum-style lists ("<value>  <name>"), where
    the line with `file_name` is the one that counts."""
    found = [m for m in _HEX_RUN.finditer(text) if len(m.group()) in _LENGTHS]
    if file_name:
        for m in found:
            rest = re.match(r"\s+\*?(?:\S*[/\\])?" + re.escape(file_name) + r"(?=\s|$)", text[m.end():])
            if rest:
                return m.group().lower()
    if found:
        return found[0].group().lower()
    joined = re.sub(r"[\s:\-]", "", text)
    if len(joined) in _LENGTHS and re.fullmatch(r"[0-9a-fA-F]+", joined):
        return joined.lower()
    return ""


class HashCompareDialog(QDialog):
    """`types`: [(label, comparison key)] for the type drop-down, `initial`
    the key it starts on. `lookup(key)`: the stored digest or None.
    `compute(key, on_bytes)`: the digest of the file as it is now, None if it
    can't be read or on_bytes returned False."""

    def __init__(self, parent, path: str, size: int, types, initial, lookup, compute, cost):
        super().__init__(parent)
        self.setWindowTitle("Compare Hash / Fingerprint")
        self._name = os.path.basename(path)
        self._lookup, self._compute, self._cost = lookup, compute, cost
        self._running = False
        self._stop = False
        self._close_after = False

        lay = QVBoxLayout(self)
        grid = QGridLayout()
        lay.addLayout(grid)
        name = QLabel(f"{self._name}  ({' '.join(format_bytes(size).split())})")
        name.setTextFormat(Qt.PlainText)
        name.setWordWrap(True)
        name.setToolTip(path)
        grid.addWidget(QLabel("File:"), 0, 0, Qt.AlignTop)
        grid.addWidget(name, 0, 1)
        self.value_edit = QLineEdit()
        self.value_edit.setMinimumWidth(self.fontMetrics().averageCharWidth() * 68)
        self.value_edit.setPlaceholderText("Paste the hash or fingerprint to compare with")
        self.value_edit.setToolTip(
            "Compare with: the value the file should have; a line copied from a checksum file works too.")
        grid.addWidget(QLabel("Compare with:"), 1, 0)
        grid.addWidget(self.value_edit, 1, 1)
        self.type_combo = QComboBox()
        for label, key in types:
            self.type_combo.addItem(label, key)
        self.type_combo.setCurrentIndex(max(0, [key for _label, key in types].index(initial)))
        self.type_combo.setToolTip("Type: what kind of value it is; chosen by its length when you paste one.")
        grid.addWidget(QLabel("Type:"), 2, 0)
        grid.addWidget(self.type_combo, 2, 1, Qt.AlignLeft)
        grid.setColumnStretch(1, 1)

        self.result_label = QLabel()
        self.result_label.setAlignment(Qt.AlignCenter)
        self.detail_label = QLabel()
        self.detail_label.setTextFormat(Qt.PlainText)
        self.detail_label.setWordWrap(True)
        self.detail_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        # Room for the result from the start, so the dialog doesn't jump.
        line = self.fontMetrics().lineSpacing()
        self.result_label.setMinimumHeight(line + 10)
        self.detail_label.setMinimumHeight(line * 4)
        self.detail_label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        lay.addWidget(self.result_label)
        lay.addWidget(self.detail_label)
        self.bar = QProgressBar()
        self.bar.setRange(0, _BAR_STEPS)
        self.bar.setValue(0)
        lay.addWidget(self.bar)

        buttons = QHBoxLayout()
        self.again_button = QPushButton("Read file again")
        self.again_button.setToolTip("Read file again: hash the file itself instead of using the stored value.")
        self.again_button.setEnabled(False)
        self.compare_button = QPushButton("Compare")
        self.compare_button.setDefault(True)
        self.cancel_button = QPushButton("Cancel")
        self.again_button.setAutoDefault(False)
        self.cancel_button.setAutoDefault(False)
        buttons.addWidget(self.again_button)
        buttons.addStretch(1)
        buttons.addWidget(self.compare_button)
        buttons.addWidget(self.cancel_button)
        lay.addLayout(buttons)

        self.value_edit.textChanged.connect(self._on_value_changed)
        self.type_combo.currentIndexChanged.connect(lambda _i: self._refresh())
        self.compare_button.clicked.connect(lambda _c=False: self._compare(False))
        self.again_button.clicked.connect(lambda _c=False: self._compare(True))
        self.cancel_button.clicked.connect(self.reject)
        self._refresh()
        self.value_edit.setFocus()

    # ------------------------------------------------------------- input

    @staticmethod
    def _digits(key) -> int:
        return DIGEST_LENGTHS[HASH_ALGORITHMS[key[1]]]

    def _on_value_changed(self, text):
        """Pick the type the value's length belongs to -- unless the chosen
        one (a fingerprint, say) already has that length."""
        value = digest_in(text, self._name)
        if value and self._digits(self.type_combo.currentData()) != len(value):
            for i in range(self.type_combo.count()):
                if self._digits(self.type_combo.itemData(i)) == len(value):
                    self.type_combo.setCurrentIndex(i)
                    break
        self._refresh()

    def _refresh(self):
        """The value or type changed: forget the last result, and say what
        is wrong with the value if anything is."""
        text = self.value_edit.text()
        value = digest_in(text, self._name)
        digits = self._digits(self.type_combo.currentData())
        self._show_result("", "")
        if text.strip() and not value:
            self.detail_label.setText(
                "This is not a complete hash value: "
                + ", ".join(f"{name} has {n}" for name, n in DIGEST_LENGTHS.items()) + " hex digits.")
        elif value and len(value) != digits:
            self.detail_label.setText(
                f"The value has {len(value)} hex digits, but the chosen type has {digits}.")
        self.compare_button.setEnabled(bool(value) and len(value) == digits)
        self.again_button.setEnabled(False)
        self.bar.setValue(0)

    def _show_result(self, text, color):
        self.result_label.setText(text)
        self.result_label.setStyleSheet(
            f"background: {color}; color: #FFFFFF; font-weight: bold; padding: 3px;" if color else "")

    # ----------------------------------------------------------- compare

    def _compare(self, read_file: bool):
        if self._running:
            return
        key = self.type_combo.currentData()
        wanted = digest_in(self.value_edit.text(), self._name)
        stored = self._lookup(key)
        digest = None if read_file else stored
        from_store = digest is not None
        if digest is None:
            digest = self._read(key)
            if self._close_after:
                self.done(QDialog.Rejected)
                return
            if digest is None:
                self._show_result("", "")
                self.detail_label.setText("Stopped." if self._stop else "The file could not be read.")
                self.bar.setValue(0)
                return
        self.bar.setValue(_BAR_STEPS)
        if digest == wanted:
            self._show_result("Match", "#2E7D32")
        else:
            self._show_result("No match", "#C62828")
        detail = f"The file has:\n{digest}"
        if from_store:
            detail += "\n(Stored earlier; the file's size and date are unchanged since.)"
        elif read_file and stored is not None and stored != digest:
            detail += "\nThe stored value was different: the contents changed, but not the size or date."
        self.detail_label.setText(detail)
        self.again_button.setEnabled(from_store)

    def _read(self, key):
        """Hash the file, with the bar moving and Cancel answering."""
        self._running, self._stop = True, False
        inputs = (self.value_edit, self.type_combo, self.compare_button, self.again_button)
        for widget in inputs:
            widget.setEnabled(False)
        self._show_result("Reading the file...", "")
        self.detail_label.setText("")
        self.bar.setValue(0)
        total = max(1, self._cost(key))
        done = 0
        last = 0.0

        def on_bytes(n):
            nonlocal done, last
            done += n
            now = time.monotonic()
            if now - last >= _PUMP_SECONDS:
                last = now
                self.bar.setValue(min(_BAR_STEPS, done * _BAR_STEPS // total))
                QApplication.processEvents()
            return not self._stop
        try:
            QApplication.processEvents()
            return None if self._stop else self._compute(key, on_bytes)
        finally:
            self._running = False
            for widget in inputs:
                widget.setEnabled(True)
            self.again_button.setEnabled(False)

    def reject(self):
        """Cancel / Esc: stops the reading; closes when nothing is running."""
        if self._running:
            self._stop = True
            return
        super().reject()

    def closeEvent(self, event):
        if self._running:  # the window's X: stop, then close
            self._stop = self._close_after = True
            event.ignore()
            return
        super().closeEvent(event)


class HashCompareMixin:
    def _compare_hash_dialog(self, pane, path):
        """Right-click menu -> File operations -> "Compare Hash /
        Fingerprint..." on the file at `path`."""
        try:
            size = os.stat(path).st_size
        except OSError as e:
            self._show_warning_status(pane, f"Could not read {os.path.basename(path)}: {e.strerror}")
            return
        types = [(name, (CMP_HASH, i)) for i, name in enumerate(HASH_ALGORITHMS)]
        fingerprint = self._hash_key_for(CMP_FINGERPRINT)
        types.append((f"Fingerprint ({HASH_ALGORITHMS[fingerprint[1]]}, first {fingerprint[2]} kB + "
                      f"last {fingerprint[3]} kB)", fingerprint))
        initial = fingerprint if self._cmp_type == CMP_FINGERPRINT else self._hash_key_for(CMP_HASH)
        listed_changed = []

        def lookup(key):
            return self._stored_digest_for_key(path, key)

        def compute(key, on_bytes):
            digest, shown = self._digest_file_now(path, key, on_bytes)
            if shown:
                listed_changed.append(path)
            return digest

        dialog = HashCompareDialog(self, path, size, types, initial, lookup, compute,
                                   lambda key: self._hash_cost(size, key))
        dialog.exec()
        dialog.deleteLater()
        if listed_changed:
            # It got a hash of the comparison type in use: re-tag the panes,
            # as after the Hash button.
            self._reattach_cached_hashes()
            self._invalidate_dir_rank_cache()
            self.update_listings(rescan_disk=False)
