"""
ComparisonCopyMixin: a second copy of the Settings tab's "Comparison Options"
group, shown on the Main tab in Duplicate Finder mode (below the right pane,
where the button groups sit in Compare Folders mode; titled "Comparison
Options excerpt" -- it leaves out the hash cache controls), together with
that mode's Quick Options column beside it -- see
UiBuilderMixin._build_cluster_row.

The Settings tab's widgets (self.comparison_type_combo, ...) stay the real,
live controls: everything that reads, saves or reacts to a comparison setting
still goes through them. Each widget here only mirrors one of them, both ways
(a change in the copy is handed to the original, whose own handlers do the
rest), and follows the original's enabled state, so greying a control on the
Settings tab greys its copy too.
"""

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGroupBox, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget,
)

from constants import _CLUSTER_GROUP_PAD
from custom_widgets import SliderSpinBox, SpinSlider, spin_slider_inline


class _EnabledMirror(QObject):
    """Keeps `target`'s enabled state equal to `source`'s."""

    def __init__(self, source, target):
        super().__init__(target)
        self._source = source
        self._target = target
        source.installEventFilter(self)
        target.setEnabled(source.isEnabled())

    def eventFilter(self, obj, event):
        if obj is self._source and event.type() == QEvent.EnabledChange:
            try:
                self._target.setEnabled(self._source.isEnabled())
            except RuntimeError:
                pass  # the copy is gone (UI rebuilt)
        return False


class _DroppingRow(QWidget):
    """A row of widget groups that never squeezes its neighbours: it
    asks for nothing as its minimum width, and while it gets less than
    its full width it hides groups, last group first, until the rest
    fit (and shows them again once there's room)."""

    def __init__(self, groups, spacing=16, parent=None):
        super().__init__(parent)
        # Each group in its own box, its lead spacing as the box's left
        # margin, so a hidden group takes its spacing away with it.
        self._groups = []
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        # `spacing`: one lead spacing for every group, or one per group.
        leads = list(spacing) if isinstance(spacing, (tuple, list)) else [spacing] * len(groups)
        for group, lead in zip(groups, leads):
            box = QWidget()
            box_layout = QHBoxLayout(box)
            box_layout.setContentsMargins(lead, 0, 0, 0)
            for widget in group:
                box_layout.addWidget(widget, 0, Qt.AlignVCenter)
            layout.addWidget(box, 0, Qt.AlignVCenter)
            self._groups.append(box)
        layout.addStretch(1)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

    def _full_width(self, count) -> int:
        return sum(box.sizeHint().width() for box in self._groups[:count])

    def sizeHint(self):
        hint = super().sizeHint()
        hint.setWidth(self._full_width(len(self._groups)))
        return hint

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        hint.setWidth(0)
        return hint

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = event.size().width()
        shown = len(self._groups)
        while shown > 0 and self._full_width(shown) > width:
            shown -= 1
        for i, box in enumerate(self._groups):
            if box.isHidden() != (i >= shown):
                box.setVisible(i < shown)


class ComparisonCopyMixin:

    # ---------------------------------------------------- Mirroring helpers

    def _mirror_combo(self, primary: QComboBox) -> QComboBox:
        copy = QComboBox()
        for i in range(primary.count()):
            copy.addItem(primary.itemText(i), primary.itemData(i))
        copy.setCurrentIndex(primary.currentIndex())
        copy.setToolTip(primary.toolTip())

        def to_primary(index, primary=primary):
            if primary.currentIndex() != index:
                primary.setCurrentIndex(index)

        def to_copy(index, copy=copy):
            try:
                if copy.currentIndex() != index:
                    copy.blockSignals(True)
                    copy.setCurrentIndex(index)
                    copy.blockSignals(False)
            except RuntimeError:
                pass  # the copy is gone (UI rebuilt)

        copy.activated.connect(to_primary)
        primary.currentIndexChanged.connect(to_copy)
        _EnabledMirror(primary, copy)
        return copy

    def _mirror_checkbox(self, primary: QCheckBox) -> QCheckBox:
        copy = QCheckBox(primary.text())
        copy.setToolTip(primary.toolTip())
        copy.setStyleSheet(primary.styleSheet())
        self._link_checkboxes(primary, copy)
        _EnabledMirror(primary, copy)
        return copy

    def _mirror_label(self, primary: QLabel) -> QLabel:
        copy = QLabel(primary.text())
        _EnabledMirror(primary, copy)
        return copy

    def _mirror_spin(self, primary: SliderSpinBox, slider_width=None):
        """(spin box, slider) following `primary`."""
        copy = SliderSpinBox()
        copy.setRange(primary.minimum(), primary.maximum())
        copy.setSingleStep(primary.singleStep())
        copy.setSuffix(primary.suffix())
        copy.setValue(primary.value())
        copy.setToolTip(primary.toolTip())

        def to_primary(value, primary=primary):
            if primary.value() != value:
                primary.setValue(value)

        def to_copy(value, copy=copy):
            try:
                if copy.value() != value:
                    copy.blockSignals(True)
                    copy.setValue(value)
                    copy.blockSignals(False)
            except RuntimeError:
                pass  # the copy is gone (UI rebuilt)

        copy.valueChanged.connect(to_primary)
        primary.valueChanged.connect(to_copy)
        _EnabledMirror(primary, copy)
        return copy, SpinSlider(copy, width=slider_width, live=False)

    # ------------------------------------------------------------- The group

    def _build_comparison_options_copy(self) -> QGroupBox:
        """The compact copy: the same controls as the Settings tab's
        Comparison Options group, in fewer, wider rows."""
        def row(indent=20):
            layout = QHBoxLayout()
            layout.setContentsMargins(0, 0, 0, 0)
            if indent:
                layout.addSpacing(indent)
            return layout

        group = QGroupBox("Comparison Options excerpt")
        self.comparison_copy_group = group  # gets the Group border color
        outer = QVBoxLayout(group)
        margins = outer.contentsMargins()
        outer.setContentsMargins(_CLUSTER_GROUP_PAD, margins.top(), _CLUSTER_GROUP_PAD, margins.bottom())

        type_row = row(0)
        type_row.addWidget(QLabel("Comparison type:"))
        type_row.addWidget(self._mirror_combo(self.comparison_type_combo))
        type_row.addStretch(1)
        outer.addLayout(type_row)

        # Same order as the Settings tab: the name options come right after
        # the type.
        name_row = row(8)
        name_row.addWidget(self._mirror_checkbox(self.ignore_file_extensions_cb))
        name_row.addSpacing(12)
        name_row.addWidget(self._mirror_checkbox(self.first_name_only_cb))
        name_row.addStretch(1)
        outer.addLayout(name_row)

        algorithm_row = row(8)
        algorithm_row.addWidget(self._mirror_label(self.hash_algorithm_label))
        algorithm_row.addWidget(self._mirror_combo(self.hash_algorithm_combo))
        algorithm_row.addSpacing(10)
        algorithm_row.addWidget(self._mirror_checkbox(self.hash_same_size_cb))
        algorithm_row.addStretch(1)
        outer.addLayout(algorithm_row)

        labels = []
        for label_source, spin_source in ((self.fingerprint_start_label, self.fingerprint_start_spin),
                                          (self.fingerprint_end_label, self.fingerprint_end_spin)):
            chunk_row = row()
            label = self._mirror_label(label_source)
            labels.append(label)
            spin, slider = self._mirror_spin(spin_source)
            chunk_row.addWidget(spin_slider_inline(label, spin, slider, spacing=6), 0, Qt.AlignVCenter)
            chunk_row.addStretch(1)
            outer.addLayout(chunk_row)
        width = max(label.sizeHint().width() for label in labels)
        for label in labels:
            label.setFixedWidth(width)  # spin boxes and sliders line up

        ignore_row = row()
        ignore_row.addWidget(self._mirror_checkbox(self.ignore_empty_files_cb))
        ignore_row.addSpacing(20)
        ignore_row.addWidget(self._mirror_checkbox(self.ignore_hard_links_cb))
        ignore_row.addStretch(1)
        outer.addLayout(ignore_row)

        keep_row = row()
        keep_row.addWidget(QLabel("Extra copies keep:"))
        keep_row.addWidget(self._mirror_combo(self.extra_copies_keep_combo))
        keep_row.addStretch(1)
        outer.addLayout(keep_row)
        # The group is as tall as the block (like Quick Options beside it);
        # its rows stay at the top.
        outer.addStretch(1)
        return group

    def _fill_quick_options(self):
        """Duplicate Finder mode's Quick Options: one column -- Recursive
        Folder Selections, its two dependents indented below it (Expand To
        Selection, and a copy of Scan expanded folders), Symmetrical GUI,
        and Refresh at the bottom right."""
        outer = getattr(self, "_quick_options_outer", None)
        if outer is None:
            return

        def indented(widget):
            layout = QHBoxLayout()
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addSpacing(20)
            layout.addWidget(widget)
            layout.addStretch(1)
            return layout

        scan_copy = self._mirror_checkbox(self.scan_expanded_cb)
        outer.addWidget(self.recursive_folder_contents_cb)
        outer.addLayout(indented(self.expand_matching_cb))
        outer.addLayout(indented(scan_copy))
        outer.addWidget(self.symmetrical_buttons_cb)

        # The Statistics View "Nice bins / Bin count" copy, folded into
        # this narrow column: Nice bins on one line, Bin count + spin box
        # (+ the slider, if it still fits at a usable length) on the next,
        # else the slider on a third line of its own -- either way no wider
        # than the column's widest line above, so the group keeps its width.
        column_w = max(
            self.recursive_folder_contents_cb.sizeHint().width(),
            20 + self.expand_matching_cb.sizeHint().width(),
            20 + scan_copy.sizeHint().width(),
            self.symmetrical_buttons_cb.sizeHint().width(),
        )
        nice_cb, label, spin = self._nice_bins_copy_widgets()
        spacing = outer.spacing() if outer.spacing() >= 0 else 6
        # The slider's two step buttons are about as wide as the spin box is tall.
        slider_extra = 2 * spin.sizeHint().height() + 2 * 2
        lead_w = label.sizeHint().width() + spacing + spin.sizeHint().width() + 8
        inline_groove = column_w - lead_w - slider_extra
        outer.addWidget(nice_cb)
        count_row = QHBoxLayout()
        count_row.setContentsMargins(0, 0, 0, 0)
        count_row.addWidget(label, 0, Qt.AlignVCenter)
        count_row.addWidget(spin, 0, Qt.AlignVCenter)
        if inline_groove >= 70:
            count_row.addSpacing(8)
            count_row.addWidget(self._nice_bins_copy_slider(spin, inline_groove), 0, Qt.AlignVCenter)
            count_row.addStretch(1)
            outer.addLayout(count_row)
        else:
            count_row.addStretch(1)
            outer.addLayout(count_row)
            slider_row = QHBoxLayout()
            slider_row.setContentsMargins(0, 0, 0, 0)
            groove = max(40, column_w - slider_extra)
            slider_row.addWidget(self._nice_bins_copy_slider(spin, groove), 0, Qt.AlignVCenter)
            slider_row.addStretch(1)
            outer.addLayout(slider_row)

        outer.addStretch(1)
        outer.addWidget(self.refresh_button, 0, Qt.AlignRight)

    # ------------------------------------------- Nice bins / Bin count copy

    def _nice_bins_copy_widgets(self):
        """(Nice bins checkbox, "Bin count:" label, bin count spin box):
        copies of the Settings tab's Statistics View controls, kept in step
        both ways like the rest of this mixin's copies."""
        nice_cb = self._mirror_checkbox(self.common_nice_bins_cb)
        label = QLabel("Bin count:")
        spin = SliderSpinBox()
        primary = self.common_bin_count_spin
        spin.setRange(primary.minimum(), primary.maximum())
        spin.setValue(primary.value())
        spin.setToolTip(
            "Target number of bins across the Statistics views (same setting "
            "as Settings > Statistics View > Bin count).")

        def to_primary(value, primary=primary):
            if primary.value() != value:
                primary.setValue(value)

        def to_copy(value, spin=spin):
            try:
                if spin.value() != value:
                    spin.blockSignals(True)
                    spin.setValue(value)
                    spin.blockSignals(False)
            except RuntimeError:
                pass  # the copy is gone (UI rebuilt)

        spin.valueChanged.connect(to_primary)
        primary.valueChanged.connect(to_copy)
        _EnabledMirror(primary, spin)
        _EnabledMirror(primary, label)
        return nice_cb, label, spin

    @staticmethod
    def _nice_bins_copy_slider(spin, groove_width=None):
        # Not live, like the Settings tab's: every step re-bins both panes.
        return SpinSlider(spin, width=groove_width, live=False)

    def _fill_quick_nice_bins(self):
        """Compare folders mode: fills Quick Options' two slots -- Nice
        bins on row 1 (after Expand To Selection), Bin count + spin box +
        slider on row 2 (after Symmetrical GUI)."""
        slots = getattr(self, "_quick_nice_bins_slots", None)
        if not slots:
            return
        row1_slot, row2_slot = slots
        nice_cb, label, spin = self._nice_bins_copy_widgets()
        # In a narrow window these drop out (slider first, then Bin count;
        # Nice bins on its own row) rather than squeezing the options left
        # of them.
        row1_slot.addWidget(_DroppingRow([[nice_cb]]), 1)
        row2_slot.addWidget(
            _DroppingRow([[label, spin], [self._nice_bins_copy_slider(spin)]], spacing=(16, 8)), 1)

    def _fill_comparison_copy_holder(self):
        """Fills the Duplicate Finder mode block at the lower right of the
        Main tab (see UiBuilderMixin._build_cluster_row): the Comparison
        Options copy at its left and at its right end Quick Options, both as
        tall as the block (so both start level with the button groups on the
        left, and Refresh ends up in the lower right corner, just above the
        progress bar). Both are left/right-anchored
        whatever Symmetrical GUI says. Needs the Settings tab to exist, so it
        runs after both tabs are built."""
        holder = getattr(self, "_cmp_copy_holder", None)
        if holder is None:
            return
        self._fill_quick_options()
        layout = holder.layout()
        # Stretch 1: takes all the width left of Quick Options.
        layout.addWidget(self._build_comparison_options_copy(), 1)
        layout.addWidget(self.global_options_group)
