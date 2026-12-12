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

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QSizePolicy, QSpacerItem, QVBoxLayout, QWidget,
)

from constants import _CLUSTER_GROUP_PAD, _PANE_GAP, FILTER_SEPARATOR
from custom_widgets import SliderSpinBox, SpinSlider, WidthMatchedComboBox, _bevel_button_stylesheet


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


class _HideWhenCramped(QObject):
    """Hides `widget` (a shrinkable slider in `row`, a layout inside
    `group`) once `group` is too narrow for `row` to hold it at its
    minimum width -- i.e. right before it would start pushing the
    widgets before it together -- and shows it again once there's room.
    Measured from the group's own width on every resize, so it works
    the same while the widget is hidden (and gets no resizes itself)."""

    def __init__(self, group, row, widget):
        super().__init__(widget)
        self._group = group
        self._row = row
        self._widget = widget
        group.installEventFilter(self)
        self._update(group.width())

    def eventFilter(self, obj, event):
        if obj is self._group and event.type() == QEvent.Resize:
            try:
                self._update(event.size().width())
            except RuntimeError:
                pass  # the widget is gone (UI rebuilt)
        return False

    def _update(self, group_width: int):
        margins = self._group.layout().contentsMargins()
        room = group_width - margins.left() - margins.right()
        need = self._row.minimumSize().width()
        if self._widget.isHidden():
            spacing = self._row.spacing() if self._row.spacing() >= 0 else 6
            need += self._widget.minimumSizeHint().width() + spacing
        show = room >= need
        if self._widget.isHidden() == show:
            self._widget.setVisible(show)


class _GeometryWatcher(QObject):
    """Event filter calling `callback` when a watched widget moves, resizes
    or is shown."""

    def __init__(self, callback, parent=None):
        super().__init__(parent)
        self._callback = callback

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Move, QEvent.Resize, QEvent.Show):
            self._callback()
        return False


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

    def _mirror_checkbox(self, primary: QCheckBox, text: str = None) -> QCheckBox:
        copy = QCheckBox(primary.text() if text is None else text)
        copy.setToolTip(primary.toolTip())
        copy.setStyleSheet(primary.styleSheet())
        self._link_checkboxes(primary, copy)
        _EnabledMirror(primary, copy)
        return copy

    def _mirror_label(self, primary: QLabel) -> QLabel:
        copy = QLabel(primary.text())
        _EnabledMirror(primary, copy)
        return copy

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

        ignore_row = row()
        ignore_row.addWidget(self._mirror_checkbox(self.ignore_empty_files_cb))
        ignore_row.addSpacing(20)
        ignore_row.addWidget(self._mirror_checkbox(self.ignore_hard_links_cb))
        ignore_row.addStretch(1)
        outer.addLayout(ignore_row)

        # The group takes the height the "Extra copies keep" group below it
        # leaves; its rows stay at the top.
        outer.addStretch(1)
        return group

    def _build_extra_copies_keep_group(self) -> QGroupBox:
        """The "Extra copies keep" group under the Comparison Options excerpt,
        laid out like the Global File Filter beside it (same height, so the
        two sit level): the file type drop-down and the "Prefer names" entry
        on the first row; Clear under the drop-down, Invert / Ignore case
        under the entry and "Keep:" (a copy of Settings -> "Extra copies
        keep") at the right end of the second.

        "Prefer names" works like the File Filter (terms separated by
        FILTER_SEPARATOR, wildcards, Invert, Ignore case) but picks which
        copy "Extra copies" leaves alone -- see DuplicateFinderMixin.
        _dup_survivor_node. It is not a setting: nothing of it is saved."""
        group = QGroupBox("Extra copies keep")
        self.extra_copies_keep_group = group  # gets the Group border color
        grid = QGridLayout(group)
        # Vertical margins as the Global File Filter group's, which is what
        # makes the two equally tall.
        filter_group = getattr(self, "filter_frame_group", None)
        margins = (filter_group.layout() if filter_group is not None else grid).contentsMargins()
        grid.setContentsMargins(_CLUSTER_GROUP_PAD, margins.top(), _CLUSTER_GROUP_PAD, margins.bottom())

        self.prefer_names_dropdown = WidthMatchedComboBox()
        self.prefer_names_dropdown.set_width_source(self.main_comparison_type_combo)
        self.prefer_names_dropdown.setToolTip(
            "Add one of the File Filter List's entries to Prefer names.")
        self._refresh_file_type_dropdown()
        self.prefer_names_dropdown.currentIndexChanged.connect(self._prefer_add_type)
        grid.addWidget(self.prefer_names_dropdown, 0, 0)

        self.prefer_names_entry = QLineEdit()
        self.prefer_names_entry.setMinimumWidth(40)
        self.prefer_names_entry.setPlaceholderText("Prefer names")
        self.prefer_names_entry.setToolTip(
            f"Prefer names: search terms, separated by {FILTER_SEPARATOR}  (a name that "
            "matches any of them counts), written like the File Filter's: a plain term "
            "matches anywhere in a name; * and ? make it match the whole name, e.g. *.jpg.\n"
            "In every group of copies only those whose name matches compete for being "
            "kept (all of them if none does); \"Keep\" then picks among them. "
            "Empty: \"Keep\" alone decides.\n"
            "Not a saved setting.")
        grid.addWidget(self.prefer_names_entry, 0, 1)
        grid.setColumnStretch(1, 1)

        # Same size as the Global File Filter's Clear button; its colors are
        # its own (Settings -> File List View -> Duplicate Finder Misc Colors
        # -> Extra copies keep), the "active" ones while the field holds text.
        self.prefer_clear_button = QPushButton("Clear")
        self.prefer_clear_button.setFixedSize(*self._refresh_button_size())
        self.prefer_clear_button.setToolTip("Clear the Prefer names text.")
        self.prefer_clear_button.clicked.connect(lambda checked=False: self.prefer_names_entry.clear())
        grid.addWidget(self.prefer_clear_button, 1, 0, Qt.AlignLeft | Qt.AlignVCenter)
        self.prefer_names_entry.textChanged.connect(lambda *_: self._update_prefer_clear_style())
        self._update_prefer_clear_style()

        self.prefer_invert_cb = QCheckBox("Invert")
        self.prefer_invert_cb.setToolTip("Prefer the copies whose names match none of the terms.")
        self.prefer_ignore_case_cb = QCheckBox("Ignore case")
        self.prefer_ignore_case_cb.setChecked(True)
        self.prefer_ignore_case_cb.setToolTip(
            "On: 'Photo' also finds photo, PHOTO ...; off: capitalisation must match.")
        options = QHBoxLayout()
        options.setContentsMargins(0, 0, 0, 0)
        options.addWidget(self.prefer_invert_cb)
        options.addSpacing(12)
        options.addWidget(self.prefer_ignore_case_cb)
        options.addStretch(1)
        # The drop-down gives way first when the group is narrow.
        keep_label = QLabel("Keep:")
        self.extra_copies_keep_copy = self._mirror_combo(self.extra_copies_keep_combo)
        self.extra_copies_keep_copy.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.extra_copies_keep_copy.setMinimumContentsLength(7)
        self._update_keep_size_items()
        options.addWidget(keep_label)
        options.addWidget(self.extra_copies_keep_copy)
        grid.addLayout(options, 1, 1)
        return group

    def _update_prefer_clear_style(self):
        """Colors of the Prefer names Clear button: normal while the entry is
        empty, the "active" pair while it holds text."""
        button = getattr(self, "prefer_clear_button", None)
        entry = getattr(self, "prefer_names_entry", None)
        if button is None or entry is None:
            return
        try:
            key = "prefer_clear_active" if entry.text().strip() else "prefer_clear"
            button.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for(key)))
        except RuntimeError:
            pass  # replaced by a UI rebuild

    def _prefer_add_type(self, _index):
        """A File Filter List entry picked in the Prefer names drop-down:
        appended to the entry, like the Global File Filter's drop-down."""
        combo = self.prefer_names_dropdown
        selected = combo.currentText()
        if not selected:
            return
        current = self.prefer_names_entry.text().strip()
        self.prefer_names_entry.setText(f"{current} {FILTER_SEPARATOR} {selected}" if current else selected)
        combo.blockSignals(True)
        combo.setCurrentIndex(0)
        combo.blockSignals(False)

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
        # Nice bins and a copy of Use Binary sizes ("Binary sizes") share a
        # line, the gap between them narrowed (up to 12 px) to what the
        # column's width allows; Binary sizes gets a line of its own if
        # even no gap is too wide.
        binary_cb = self._mirror_checkbox(self.use_binary_sizes_cb, "Binary sizes")
        nice_row = QHBoxLayout()
        nice_row.setContentsMargins(0, 0, 0, 0)
        row_spacing = nice_row.spacing() if nice_row.spacing() >= 0 else spacing
        gap = column_w - nice_cb.sizeHint().width() - binary_cb.sizeHint().width() - row_spacing
        nice_row.addWidget(nice_cb)
        if gap >= 0:
            # addSpacing adds a second inter-item spacing of its own.
            nice_row.addSpacing(max(0, min(12, gap - row_spacing)))
            nice_row.addWidget(binary_cb)
            nice_row.addStretch(1)
            outer.addLayout(nice_row)
        else:
            nice_row.addStretch(1)
            outer.addLayout(nice_row)
            outer.addWidget(binary_cb)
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
        # Bottom row: a copy of Synchronize Views (as "Sync Views" if the
        # full name doesn't fit beside Refresh) and Refresh.
        sync_copy = self._mirror_checkbox(self.synchronize_views_cb)
        sync_copy.setEnabled(True)  # always usable here, in either mode
        avail = column_w - self.refresh_button.sizeHint().width() - 8
        if sync_copy.sizeHint().width() > avail:
            sync_copy.setText("Sync Views")
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.addWidget(sync_copy, 0, Qt.AlignVCenter)
        bottom.addStretch(1)
        bottom.addWidget(self.refresh_button, 0, Qt.AlignRight)
        outer.addLayout(bottom)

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
            "Target number of bins across the Statistics Views (same setting "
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
        bins and Binary sizes (a copy of Use Binary sizes) on row 1 (after Expand To Selection), Bin
        count + spin box +
        slider on row 2 (after Symmetrical GUI)."""
        slots = getattr(self, "_quick_nice_bins_slots", None)
        if not slots:
            return
        row1_slot, row2_slot = slots
        nice_cb, label, spin = self._nice_bins_copy_widgets()
        row1_slot.addSpacing(16)
        row1_slot.addWidget(nice_cb)
        row1_slot.addSpacing(12)
        row1_slot.addWidget(self._mirror_checkbox(self.use_binary_sizes_cb, "Binary sizes"))
        row1_slot.addStretch(1)
        row2_slot.addSpacing(16)
        row2_slot.addWidget(label)
        row2_slot.addWidget(spin)
        row2_slot.addSpacing(8)
        # Narrowing the window squeezes the slider first (down to a stub,
        # where it's hidden); past that the row is clipped like the rest
        # of Quick Options. The big stretch factor gives it the spare
        # room (up to its full width) ahead of the trailing stretch.
        slider = SpinSlider(spin, live=False, min_width=24)
        row2_slot.addWidget(slider, 1000)
        row2_slot.addStretch(1)
        # Once squeezed to its stub it's no use: it vanishes rather than
        # start pushing the Bin count spin box (see _HideWhenCramped).
        _HideWhenCramped(self.global_options_group, self._quick_options_row2, slider)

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
        # Stretch 1: takes all the width left of Quick Options. The column is
        # the excerpt above and, at the bottom (level with the Global File
        # Filter), the "Extra copies keep" group.
        column = QWidget()
        column_layout = QVBoxLayout(column)
        column_layout.setContentsMargins(0, 0, 0, 0)
        column_layout.setSpacing(_PANE_GAP)
        # The cell reaches under the Both Panes group (CenterSplitLayout.
        # extra_width), like the left one the Global File Filter sits in. The
        # "Extra copies keep" group uses all of it. The excerpt above it
        # starts at the mirror image of where the left pane's Clipboard group
        # ends (see _update_cmp_copy_offset) and stays against Quick Options:
        # the spacer before it gives way if the excerpt needs the room.
        upper = QHBoxLayout()
        upper.setContentsMargins(0, 0, 0, 0)
        self._cmp_copy_spacer = QSpacerItem(0, 0, QSizePolicy.Preferred, QSizePolicy.Minimum)
        upper.addSpacerItem(self._cmp_copy_spacer)
        upper.addWidget(self._build_comparison_options_copy(), 1)
        self._cmp_copy_upper = upper
        column_layout.addLayout(upper, 1)
        column_layout.addWidget(self._build_extra_copies_keep_group())
        layout.addWidget(column, 1)
        layout.addWidget(self.global_options_group)
        # Re-measure whenever the left Clipboard group or this block moves
        # or resizes (window resize, the button groups re-arranging).
        self._cmp_copy_filter = _GeometryWatcher(self._schedule_cmp_copy_offset, holder)
        for watched in (holder, getattr(self.left, "clipboard_group", None)):
            if watched is not None:
                watched.installEventFilter(self._cmp_copy_filter)
        self._schedule_cmp_copy_offset()

    def _schedule_cmp_copy_offset(self):
        if getattr(self, "_cmp_copy_offset_pending", False):
            return
        self._cmp_copy_offset_pending = True
        QTimer.singleShot(0, self._update_cmp_copy_offset)

    def _update_cmp_copy_offset(self):
        """Duplicate Finder mode: the Comparison Options excerpt's left edge
        sits as far from the window's right edge as the left pane's
        Clipboard group ends from the window's left edge."""
        self._cmp_copy_offset_pending = False
        spacer = getattr(self, "_cmp_copy_spacer", None)
        holder = getattr(self, "_cmp_copy_holder", None)
        row = getattr(self, "_cluster_row", None)
        clip = getattr(self.left, "clipboard_group", None)
        if spacer is None or holder is None or row is None or clip is None or not self._duplicate_mode_active():
            return
        try:
            if not clip.isVisible() or not holder.isVisible():
                return
            clip_right = clip.mapTo(row, QPoint(clip.width(), 0)).x()
            holder_left = holder.mapTo(row, QPoint(0, 0)).x()
            # The column starts at the holder's left edge (the cell reaches
            # under the Both Panes group).
            offset = max(0, (row.width() - clip_right) - holder_left)
        except RuntimeError:
            return  # replaced by a UI rebuild
        if spacer.sizeHint().width() != offset:
            spacer.changeSize(offset, 0, QSizePolicy.Preferred, QSizePolicy.Minimum)
            self._cmp_copy_upper.invalidate()
