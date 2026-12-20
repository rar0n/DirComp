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
        if self._symmetrical_buttons:
            group.setAlignment(Qt.AlignRight)  # the title, mirrored
        outer = QVBoxLayout(group)
        margins = outer.contentsMargins()
        outer.setContentsMargins(_CLUSTER_GROUP_PAD, margins.top(), _CLUSTER_GROUP_PAD, margins.bottom())

        # The widgets are made once; _set_excerpt_stage lays them out in
        # rows (4 / 5 / 7 rows, from wide to narrow) -- see there.
        self._excerpt_widgets = {
            "type_label": QLabel("Comparison type:"),
            "type_combo": self._mirror_combo(self.comparison_type_combo),
            # Same order as the Settings tab: the name options come right
            # after the type.
            "ext": self._mirror_checkbox(self.ignore_file_extensions_cb),
            "first": self._mirror_checkbox(self.first_name_only_cb),
            "alg_label": self._mirror_label(self.hash_algorithm_label),
            "alg_combo": self._mirror_combo(self.hash_algorithm_combo),
            "same_size": self._mirror_checkbox(self.hash_same_size_cb),
            "empty": self._mirror_checkbox(self.ignore_empty_files_cb),
            "links": self._mirror_checkbox(self.ignore_hard_links_cb),
        }
        for widget in self._excerpt_widgets.values():
            widget.setParent(group)
        self._excerpt_full_labels = {k: self._excerpt_widgets[k].text() for k in self._EXCERPT_SHORT_LABELS}
        self._excerpt_rows = []
        self._excerpt_stage = None
        self._excerpt_needs = None
        # The group takes the height the "Extra copies keep" group below it
        # leaves; its rows stay at the top.
        outer.addStretch(1)
        self._set_excerpt_stage(0)
        return group

    _EXCERPT_STAGES = 5
    _EXCERPT_SHORT_LABELS = {"ext": "Ignore file ext.", "first": "Only first part",
                             "same_size": "Hash same size"}

    def _set_excerpt_stage(self, stage: int):
        """Lays the Comparison Options excerpt's controls out in rows:
        stage 0 is the wide one (4 rows), 1 pairs them up more densely (5
        rows), 2 is one column (7 rows), 3 also puts the Comparison type
        drop-down under its label (8 rows) and 4 the hash algorithm
        drop-down too, with three of the labels shortened (9 rows, the
        narrowest). Called as the room beside the Both Panes group changes
        (see _update_cmp_copy_offset)."""
        if stage == self._excerpt_stage:
            return
        group = self.comparison_copy_group
        outer = group.layout()
        w = self._excerpt_widgets
        for old in self._excerpt_rows:
            outer.removeItem(old)
            while old.count():
                item = old.takeAt(0)
                if item.widget() is not None:
                    item.widget().setParent(group)
            old.deleteLater()
        self._excerpt_rows = []

        def row(*items, indent=8):
            layout = QHBoxLayout()
            layout.setContentsMargins(0, 0, 0, 0)
            if indent:
                layout.addSpacing(indent)
            for item in items:
                if isinstance(item, int):
                    layout.addSpacing(item)
                else:
                    layout.addWidget(w[item])
            layout.addStretch(1)
            outer.insertLayout(len(self._excerpt_rows), layout)
            self._excerpt_rows.append(layout)

        if stage >= 3:
            row("type_label", indent=0)
            row("type_combo", indent=0)
        else:
            row("type_label", "type_combo", indent=0)
        if stage == 0:
            row("ext", 12, "first")
            row("alg_label", "alg_combo", 10, "same_size")
            row("empty", 20, "links", indent=20)
        elif stage == 1:
            row("ext", 12, "empty")
            row("first", 12, "links")
            row("alg_label", "alg_combo")
            row("same_size")
        else:  # 2, 3 and 4
            row("ext")
            row("first")
            if stage == 4:
                row("alg_label", indent=8)
                row("alg_combo", indent=8)
            else:
                row("alg_label", "alg_combo")
            row("same_size")
            row("empty")
            row("links")
        # The narrowest arrangement also shortens the Comparison type
        # drop-down and lets the controls sit closer to the right edge.
        combo = w["type_combo"]
        if stage == 4:
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(8)
            combo.setMinimumWidth(90)
            # (A layout never gives a combo less than its minimumSizeHint,
            # which is wider than needed here: cap the width instead.)
            combo.setMaximumWidth(118)
        else:
            combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
            combo.setMinimumWidth(0)
            combo.setMaximumWidth(16777215)
        m = outer.contentsMargins()
        outer.setContentsMargins(m.left(), m.top(), 0 if stage == 4 else _CLUSTER_GROUP_PAD, m.bottom())
        # The title too, in the narrowest arrangement.
        group.setTitle("Comparison Options" if stage == 4 else "Comparison Options excerpt")
        # The shortened labels only in the narrowest arrangement.
        for key, short in self._EXCERPT_SHORT_LABELS.items():
            w[key].setText(short if stage == 4 else self._excerpt_full_labels[key])
        self._excerpt_stage = stage
        for widget in w.values():
            widget.show()
        outer.invalidate()

    def _excerpt_need_widths(self) -> list:
        """Minimum width of the excerpt group in each stage (measured once)."""
        if self._excerpt_needs is None:
            current = self._excerpt_stage
            needs = []
            for stage in range(self._EXCERPT_STAGES):
                self._set_excerpt_stage(stage)
                self.comparison_copy_group.layout().activate()
                needs.append(self.comparison_copy_group.minimumSizeHint().width())
            self._set_excerpt_stage(current)
            self._excerpt_needs = needs
        return self._excerpt_needs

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
        # Symmetrical (ish) GUI on: everything in the group is mirrored
        # horizontally (the title too), the way the right-hand side is.
        mirrored = bool(self._symmetrical_buttons)
        if mirrored:
            group.setAlignment(Qt.AlignRight)
        drop_col, entry_col = (1, 0) if mirrored else (0, 1)
        left_edge = Qt.AlignRight if mirrored else Qt.AlignLeft
        grid = QGridLayout(group)
        # Vertical margins as the Global File Filter group's, which is what
        # makes the two equally tall.
        filter_group = getattr(self, "filter_frame_group", None)
        margins = (filter_group.layout() if filter_group is not None else grid).contentsMargins()
        # The side margins are the Global File Filter's too, so the controls
        # sit as far in from this group's edges as the filter's do from its
        # own (mirrored, the entry/Keep drop-down mirror its entry/Apply).
        pad = margins.left()
        grid.setContentsMargins(pad, margins.top(), pad, margins.bottom())

        self.prefer_names_dropdown = WidthMatchedComboBox()
        self.prefer_names_dropdown.set_width_source(self.main_comparison_type_combo)
        self.prefer_names_dropdown.setToolTip(
            "Add one of the File Filter List's entries to Prefer names.")
        self._refresh_file_type_dropdown()
        self.prefer_names_dropdown.currentIndexChanged.connect(self._prefer_add_type)
        grid.addWidget(self.prefer_names_dropdown, 0, drop_col)

        self.prefer_names_entry = QLineEdit()
        self.prefer_names_entry.setMinimumWidth(40)
        self.prefer_names_entry.setPlaceholderText("Prefer names")
        self.prefer_names_entry.setToolTip(
            f"Prefer names: copies whose name matches one of these terms (separated by {FILTER_SEPARATOR}) are kept first.")
        grid.addWidget(self.prefer_names_entry, 0, entry_col)
        grid.setColumnStretch(entry_col, 1)

        # Same size as the Global File Filter's Clear button; its colors are
        # its own (Settings -> File List View -> Duplicate Finder Misc Colors
        # -> Extra copies keep), the "active" ones while the field holds text.
        self.prefer_clear_button = QPushButton("Clear")
        self.prefer_clear_button.setFixedSize(*self._refresh_button_size())
        self.prefer_clear_button.setToolTip("Clear the Prefer names text.")
        self.prefer_clear_button.clicked.connect(lambda checked=False: self.prefer_names_entry.clear())
        self.prefer_names_entry.textChanged.connect(lambda *_: self._update_prefer_clear_style())
        self._update_prefer_clear_style()

        self.prefer_invert_cb = QCheckBox("Invert")
        self.prefer_invert_cb.setToolTip("Prefer the copies whose names match none of the terms.")
        self.prefer_ignore_case_cb = QCheckBox("Ignore case")
        self.prefer_ignore_case_cb.setChecked(True)
        self.prefer_ignore_case_cb.setToolTip(
            "On: 'Photo' also finds photo, PHOTO ...; off: capitalisation must match.")
        # The whole second row is one layout under both columns. A spacer
        # after (mirrored: before) Clear keeps Invert / Ignore case where
        # the entry starts while there's room, and gives way first, so the
        # options use the free space beside Clear when the group is narrow
        # -- the group never gets taller for it.
        options = QHBoxLayout()
        options.setContentsMargins(0, 0, 0, 0)
        options.setSpacing(0)  # gaps are explicit, so the lead spacer's arithmetic is exact
        hspace = grid.horizontalSpacing()
        hspace = 6 if hspace < 0 else hspace
        lead = max(0, self.prefer_names_dropdown.sizeHint().width() + hspace
                   - self.prefer_clear_button.width())
        lead_spacer = QSpacerItem(lead, 0, QSizePolicy.Maximum, QSizePolicy.Minimum)
        self._keep_lead_spacer = lead_spacer
        self._keep_options_layout = options
        self._keep_mirrored = mirrored
        keep_label = QLabel("Keep:")
        self.extra_copies_keep_copy = self._mirror_combo(self.extra_copies_keep_combo)
        self.extra_copies_keep_copy.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.extra_copies_keep_copy.setMinimumContentsLength(7)
        self._update_keep_size_items()
        # Buttons / Statistics View copies, only shown while the buttons are
        # hidden -- Quick Options (which has them otherwise) is hidden too
        # then (PanelVisibilityMixin). After Ignore case (mirrored: before).
        buttons_cb, stats_cb = self._visibility_copies()
        self._keep_visibility_copies = (buttons_cb, stats_cb)
        for cb in (buttons_cb, stats_cb):
            cb.setVisible(not getattr(self, "_show_buttons", True))
        if mirrored:
            # Mirrored all the way: [drop-down] : keep ... Ignore case,
            # Invert, then Clear at the right end.
            keep_label.setText(": keep")
            options.addWidget(self.extra_copies_keep_copy)
            options.addSpacing(6)
            options.addWidget(keep_label)
            options.addStretch(1)
            # Statistics View before Buttons here too (his ask, 2026-12-20).
            options.addWidget(stats_cb)
            options.addSpacing(12)
            options.addWidget(buttons_cb)
            options.addSpacing(12)
            options.addWidget(self.prefer_ignore_case_cb)
            options.addSpacing(12)
            options.addWidget(self.prefer_invert_cb)
            options.addSpacerItem(lead_spacer)
            options.addWidget(self.prefer_clear_button)
        else:
            # Clear, Invert, Ignore case ... Keep: [drop-down].
            options.addWidget(self.prefer_clear_button)
            options.addSpacerItem(lead_spacer)
            options.addWidget(self.prefer_invert_cb)
            options.addSpacing(12)
            options.addWidget(self.prefer_ignore_case_cb)
            options.addSpacing(12)
            options.addWidget(stats_cb)
            options.addSpacing(12)
            options.addWidget(buttons_cb)
            options.addStretch(1)
            options.addWidget(keep_label)
            options.addSpacing(6)
            options.addWidget(self.extra_copies_keep_copy)
        grid.addLayout(options, 1, 0, 1, 2)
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
        Selection, and a copy of Scan expanded folders), Synchronize Views
        and Binary sizes. Nice bins / Bin count, Pane drag'n'drop and
        Symmetrical GUI were dropped here (2026-12-19) so the group is as
        short as the Comparison Options excerpt beside it; they stay in the
        Settings tab."""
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

        group = self.global_options_group
        # A little tighter than the style's default, so its five lines fit
        # the excerpt's height in its widest (4-row) arrangement and don't
        # make the block taller.
        outer.setSpacing(4)
        # Still the real, live setting (the Settings tab's copy is linked to
        # it), just not shown here.
        self.symmetrical_buttons_cb.setParent(group)
        self.symmetrical_buttons_cb.hide()
        scan_copy = self._mirror_checkbox(self.scan_expanded_cb)
        outer.addWidget(self.recursive_folder_contents_cb)
        outer.addLayout(indented(self.expand_matching_cb))
        outer.addLayout(indented(scan_copy))
        # Synchronize Views / Binary sizes with, beside them (2026-12-20),
        # copies of Statistics View / Buttons -- a grid, so the two columns
        # line up.
        buttons_cb, stats_cb = self._visibility_copies()
        stats_cb.setText("Stat. View")  # short here (his ask, 2026-12-20)
        pairs = QGridLayout()
        pairs.setContentsMargins(0, 0, 0, 0)
        pairs.setHorizontalSpacing(12)
        pairs.setVerticalSpacing(outer.spacing())
        pairs.addWidget(self._mirror_checkbox(self.synchronize_views_cb, "Sync Views"), 0, 0)
        pairs.addWidget(stats_cb, 0, 1)
        pairs.addWidget(self._mirror_checkbox(self.use_binary_sizes_cb, "Binary sizes"), 1, 0)
        pairs.addWidget(buttons_cb, 1, 1)
        pairs.setColumnStretch(2, 1)
        outer.addLayout(pairs)
        outer.addStretch(1)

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
        """Compare folders mode: fills Quick Options' two slots with copies
        of the Settings tab's controls -- Pane drag'n'drop on row 1 (after
        Recursive Folder Selections); Binary sizes on row 2 (after Expand
        To Selection) and, at the right end of row 2 (where Refresh was
        before it moved to the Both Panes group, 2026-12-19), Nice bins,
        "Bin count:" and its spin box. With Symmetrical GUI off the
        slots run right to left (Quick Options mirrored). No slider beside the spin box
        (2026-12-18): Quick Options is narrower now, ending at the Both
        Panes group."""
        slots = getattr(self, "_quick_nice_bins_slots", None)
        if not slots:
            return
        row1_slot, row2_slot = slots
        vis_slots = getattr(self, "_quick_visibility_slots", None)
        if vis_slots:
            # Statistics View above Buttons (the longer name on row 1), in
            # their own column before Pane drag'n'drop / Binary sizes.
            buttons_cb, stats_cb = self._visibility_copies()
            for widget in (buttons_cb, stats_cb):
                widget.setMinimumWidth(24)
            vis_slots[0].addSpacing(16)
            vis_slots[0].addWidget(stats_cb)
            vis_slots[1].addSpacing(16)
            vis_slots[1].addWidget(buttons_cb)
        nice_cb, label, spin = self._nice_bins_copy_widgets()
        dnd_cb = self._mirror_checkbox(self.pane_dnd_cb, "Pane drag'n'drop")
        binary_cb = self._mirror_checkbox(self.use_binary_sizes_cb, "Binary sizes")
        # These give way (clipped) when Quick Options is short of room, so
        # the two fixed checkbox columns before them keep their place.
        for widget in (dnd_cb, binary_cb, nice_cb, label):
            widget.setMinimumWidth(24)
        row1_slot.addSpacing(16)
        row1_slot.addWidget(dnd_cb)
        row1_slot.addStretch(1)
        row2_slot.addSpacing(16)
        row2_slot.addWidget(binary_cb)
        row2_slot.addStretch(1)
        row2_slot.addWidget(nice_cb)
        row2_slot.addSpacing(12)
        # "Bin count:" stays before its spin box in the mirrored layout too
        # (Symmetrical GUI off -- the slots then run right to left).
        bin_count = QHBoxLayout()
        bin_count.setContentsMargins(0, 0, 0, 0)
        bin_count.addWidget(label)
        bin_count.addWidget(spin)
        row2_slot.addLayout(bin_count)

    def _fill_comparison_copy_holder(self):
        """Fills the Duplicate Finder mode block at the lower right of the
        Main tab (see UiBuilderMixin._build_cluster_row): the Comparison
        Options copy with Quick Options at its right, both as tall as each
        other (starting level with the button groups on the left), and
        under both the "Extra copies keep" group, across the whole block.
        Both are left/right-anchored
        whatever Symmetrical GUI says. Needs the Settings tab to exist, so it
        runs after both tabs are built."""
        holder = getattr(self, "_cmp_copy_holder", None)
        if holder is None:
            return
        self._fill_quick_options()
        layout = holder.layout()
        # The column is the excerpt with Quick Options at its right above
        # and, at the bottom (level with the Global File Filter), the
        # "Extra copies keep" group, reaching to the right edge.
        column = QWidget()
        column_layout = QVBoxLayout(column)
        column_layout.setContentsMargins(0, 0, 0, 0)
        column_layout.setSpacing(_PANE_GAP)
        # The cell starts right of the Both Panes group, which reaches down
        # to the bottom of the row (its Cancel row, 2026-12-18). The
        # "Extra copies keep" group uses all of its width. The excerpt above it
        # starts at the mirror image of where the left pane's Clipboard group
        # ends (see _update_cmp_copy_offset) and stays against Quick Options:
        # the spacer before it gives way if the excerpt needs the room.
        upper = QHBoxLayout()
        upper.setContentsMargins(0, 0, 0, 0)
        self._cmp_copy_spacer = QSpacerItem(0, 0, QSizePolicy.Preferred, QSizePolicy.Minimum)
        upper.addSpacerItem(self._cmp_copy_spacer)
        upper.addWidget(self._build_comparison_options_copy(), 1)
        # Quick Options at the right end of the upper row, as tall as the
        # excerpt (2026-12-19; it used to span the whole block, which kept
        # "Extra copies keep" short of the right edge).
        upper.addSpacing(layout.spacing() if layout.spacing() >= 0 else _PANE_GAP)
        upper.addWidget(self.global_options_group)
        self._cmp_copy_upper = upper
        column_layout.addLayout(upper, 1)
        column_layout.addWidget(self._build_extra_copies_keep_group())
        layout.addWidget(column, 1)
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

    def _update_keep_lead(self):
        """Sets the "Extra copies keep" second row's lead spacer (beside
        Clear) to the width that puts Invert / Ignore case right under the
        text field (mirrored: ends them at its right edge) -- from where the
        entry really sits, so it is exact whatever the style's metrics."""
        spacer = getattr(self, "_keep_lead_spacer", None)
        entry, clear = getattr(self, "prefer_names_entry", None), getattr(self, "prefer_clear_button", None)
        group = getattr(self, "extra_copies_keep_group", None)
        if spacer is None or entry is None or clear is None or group is None:
            return
        try:
            if not group.isVisible() or entry.width() <= 0:
                return
            e_left = entry.mapTo(group, QPoint(0, 0)).x()
            c_left = clear.mapTo(group, QPoint(0, 0)).x()
            gap = 0
            if self._keep_mirrored:
                lead = c_left - (e_left + entry.width()) - gap
            else:
                lead = e_left - (c_left + clear.width()) - gap
            lead = max(0, lead)
        except RuntimeError:
            return  # replaced by a UI rebuild
        if spacer.sizeHint().width() != lead:
            spacer.changeSize(lead, 0, QSizePolicy.Maximum, QSizePolicy.Minimum)
            self._keep_options_layout.invalidate()

    def _update_cmp_copy_offset(self):
        """Duplicate Finder mode: the Comparison Options excerpt's left edge
        sits as far from the window's right edge as the left pane's
        Clipboard group ends from the window's left edge, and it is
        arranged denser (more rows) when the room next to the Both Panes
        group gets short."""
        self._cmp_copy_offset_pending = False
        self._update_keep_lead()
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
            # under the Both Panes group, which the excerpt must not use:
            # it starts level with that group's top).
            desired = (row.width() - clip_right) - holder_left
            row_layout = getattr(self, "_cluster_row_layout", None)
            # The block reaches under the Both Panes group only if its cell
            # is widened (CenterSplitLayout.extend_right) -- not any more
            # since that group got its Cancel row (2026-12-18).
            # Or, in a narrow window, once that group ends above the block's
            # lowest group (CenterSplitLayout.right_cell_extended): only
            # "Extra copies keep" may use the widening, so the excerpt keeps out.
            extra = row_layout.extra_width() if row_layout is not None and (
                row_layout.extend_right or row_layout.right_cell_extended) else 0
            spacing = holder.layout().spacing()
            column_w = holder.width() - self.global_options_group.width() - (spacing if spacing >= 0 else _PANE_GAP)
            needs = self._excerpt_need_widths()
            # The densest-needed arrangement that fits right of the Both
            # Panes group (the narrowest one if none does).
            room = column_w - extra - 16  # a little to spare (fonts differ)
            stage = next((i for i, need in enumerate(needs) if need <= room), len(needs) - 1)
            self._set_excerpt_stage(stage)
            # From the mirrored position, further left only as far as the
            # arrangement needs and never into the Both Panes group.
            offset = max(extra, min(desired, column_w - needs[stage]))
        except RuntimeError:
            return  # replaced by a UI rebuild
        if spacer.sizeHint().width() != offset:
            spacer.changeSize(offset, 0, QSizePolicy.Preferred, QSizePolicy.Minimum)
            self._cmp_copy_upper.invalidate()
