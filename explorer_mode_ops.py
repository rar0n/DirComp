"""
ExplorerModeMixin: File Explorer mode (2026-12-23) -- only the left pane, in a
window half as wide, with nothing compared -- and the switch between the
app's three modes:

  Compare Folders    _dual_pane_enabled
  Duplicate Finder   neither flag (_duplicate_mode_active)
  File Explorer      _explorer_mode (_dual_pane_enabled is off)

File Explorer mode is a saved setting (Settings -> Options, with a copy in
Quick Options); the other two are picked with the mode buttons only, which
also leave File Explorer mode. Unticking the option goes back to the mode it
was switched on from.

The right pane's widgets still exist (every other mixin relies on them) but
are not shown, and its folder is neither scanned nor compared against:
Synchronize Views and folder links pause (see _synchronize_views_enabled,
LinkOpsMixin). It is re-read when Compare Folders comes back.

Main tab layout, below the pane (ExplorerBottomLayout): the button groups
without what needs a second pane, Quick Options right-aligned beside them,
under those the Global File Filter (with the Buttons / Stat. View toggles) and
the status line, and at the lower right Both Panes: Undo, Show all, Cancel.

Window width: switching halves / doubles it. Each mode keeps a width of its
own once it was resized to something else; both are saved with the settings.
A maximized window stays as it is.
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QWidget

from constants import MINIMUM_EXPLORER_WIDTH, MINIMUM_WINDOW_WIDTH, _PANE_GAP, _PANE_SIDE_MARGIN
from custom_widgets import ExplorerBottomLayout


class ExplorerModeMixin:

    # ------------------------------------------------------- Mode switch

    def _on_explorer_mode_toggled(self, checked):
        """The File Explorer mode option (Settings -> Options)."""
        if checked == self._explorer_mode:
            return
        if checked:
            self._switch_mode(dual=False, explorer=True)
        else:
            self._switch_mode(dual=not self._explorer_from_duplicates, explorer=False)

    def _switch_mode(self, dual: bool, explorer: bool):
        """Go to Compare Folders (`dual`), File Explorer mode (`explorer`) or
        the Duplicate Finder (neither): rebuilds the Main tab."""
        if (dual, explorer) == (self._dual_pane_enabled, self._explorer_mode):
            return
        was_explorer, was_duplicates = self._explorer_mode, self._duplicate_mode_active()
        self._dual_pane_enabled, self._explorer_mode = dual, explorer
        if explorer:
            self._explorer_from_duplicates = was_duplicates
        self.explorer_mode_cb.blockSignals(True)
        self.explorer_mode_cb.setChecked(explorer)
        self.explorer_mode_cb.blockSignals(False)
        # The right pane's real snapshot is put away while it shows the
        # duplicates, and back when the Duplicate Finder is left.
        if self._duplicate_mode_active():
            self._dup_stashed_right = (self.right.snapshot_root, self.right.snapshot_index)
        elif was_duplicates:
            stashed = getattr(self, "_dup_stashed_right", None)
            if stashed is not None:
                self.right.snapshot_root, self.right.snapshot_index = stashed
            self._dup_stashed_right = None
            self._set_secondary_status(self.right, "")
        if explorer != was_explorer:
            self._resize_for_mode(explorer)

        state = self._capture_ui_state()
        # The left pane keeps its expanded folders and its selection across
        # the switch (e.g. to pick things in Duplicate Finder mode and then
        # copy them elsewhere in Compare folders mode).
        left_tree = self.left.tree if getattr(self.left, "tree", None) is not None else None
        kept_expanded = self._collect_expanded_paths(left_tree) if left_tree is not None else set()
        kept_selected = self._collect_selected_paths(left_tree) if left_tree is not None else set()
        # Only the Main tab depends on the mode: the Settings tab stays as
        # it is (rebuilding it too is what made the switch slow).
        self._rebuild_main_tab()
        self._restore_ui_state(state)
        if was_explorer and self.right.entry.text() and not explorer:
            # Not looked at while it was hidden. (Duplicate Finder mode only
            # scans it again once Compare Folders is back.)
            self._right_pane_stale = True
        if dual and getattr(self, "_right_pane_stale", False):
            self._right_pane_stale = False
            self.update_listings(rescan_panes=(self.right,))
        if kept_expanded or kept_selected:
            # Left pane only: with Synchronize Views the selection must not
            # be mirrored onto the right pane (whose own selection is gone).
            guard_was_set = self._sync_guard
            self._sync_guard = True
            try:
                self._restore_expanded_paths(self.left.tree, kept_expanded)
                if kept_selected:
                    self._select_paths_in_tree(self.left.tree, kept_selected, additive=False,
                                                auto_expand=False, select_subtree=False)
            finally:
                self._sync_guard = guard_was_set
            self.update_selection_count(self.left.tree, self.left)
        # Re-apply the "no dual pane -> no comparison coloring" fallback
        # (see _recolor_all_items) now that the just-rebuilt tree is
        # freshly repopulated -- _restore_ui_state's own navigate call
        # doesn't know about this override on its own.
        self._recolor_all_items()
        # Settings -> Panel buttons, for whatever the switch rebuilt since.
        self._apply_panel_buttons(relayout=True)

    # ------------------------------------------------------ Window width

    def _minimum_width_for_mode(self) -> int:
        return MINIMUM_EXPLORER_WIDTH if self._explorer_mode else MINIMUM_WINDOW_WIDTH

    def _resize_for_mode(self, explorer: bool):
        """Entering (`explorer`) or leaving File Explorer mode: the window
        gets that mode's width. One-pane starts as half of the two-pane width;
        a width is only remembered for the mode if the window was resized
        there, so plain switching back and forth always halves and doubles."""
        width = self.width()  # before a larger minimum may widen the window
        self.setMinimumWidth(self._minimum_width_for_mode())
        if self.isMaximized() or self.isFullScreen():
            return
        if explorer:
            self._two_pane_width = width
            target = self._one_pane_width or (width + 1) // 2
            self._one_pane_start = max(target, MINIMUM_EXPLORER_WIDTH)
        else:
            resized = width != self._one_pane_start
            if resized:
                self._one_pane_width = width
            target = self._two_pane_width or 2 * width
        self.resize(max(target, self.minimumWidth()), self.height())
        if not explorer and self.isVisible() and self.screen() is not None:
            # Growing to the right may leave the screen: move left instead.
            screen = self.screen().availableGeometry()
            frame = self.frameGeometry()
            over = frame.x() + frame.width() - (screen.x() + screen.width())
            if over > 0:
                self.move(max(screen.x(), frame.x() - over), frame.y())

    def _mode_widths(self) -> dict:
        """The widths saved with the settings ("window_width" itself is the
        current one, whatever the mode)."""
        if self._explorer_mode:
            resized = self.width() != self._one_pane_start
            return {"window_width_two_panes": self._two_pane_width,
                    "window_width_one_pane": self.width() if resized else self._one_pane_width}
        return {"window_width_two_panes": self.width(), "window_width_one_pane": self._one_pane_width}

    def _restore_mode_widths(self, raw: dict):
        """Reverse of _mode_widths. A file from before this mode has none:
        half / double then."""
        if "window_width" not in raw:
            return
        for key, attr in (("window_width_two_panes", "_two_pane_width"),
                          ("window_width_one_pane", "_one_pane_width")):
            value = raw.get(key)
            setattr(self, attr, int(value) if value else None)
        self._one_pane_start = None
        if self._explorer_mode and not self._one_pane_width:
            self._one_pane_start = int(raw["window_width"])

    # ------------------------------------------------------------ Layout

    def _build_explorer_bottom(self, filter_frame, quick_options) -> QWidget:
        """Everything below the pane in File Explorer mode, status line
        included -- see the module docstring."""
        row = QWidget()
        layout = ExplorerBottomLayout(row, _PANE_GAP)
        layout.setContentsMargins(_PANE_SIDE_MARGIN, 0, _PANE_SIDE_MARGIN, 0)
        layout.set_widget("cluster", self.left.cluster_container)
        layout.set_widget("quick", quick_options)
        layout.set_widget("filter", filter_frame)
        status = self._build_status_line()
        status.layout().setContentsMargins(0, 0, 0, 0)
        layout.set_widget("status", status)
        layout.set_widget("both", self._build_both_panes_group())
        self.right.cluster_container.setParent(row)
        self.right.cluster_container.setVisible(False)
        self._cluster_row = row
        self._cluster_row_layout = layout
        self._apply_mode_button_colors()
        self._update_sync_button_enabled()
        return row

    def _fill_explorer_options(self):
        """File Explorer mode's copies of Settings-tab controls, once that
        tab exists: Quick Options in one column like Duplicate Finder
        mode's, and the Buttons / Stat. View toggles in the Global File
        Filter, which stays when the buttons are hidden."""
        outer = self._quick_options_outer
        outer.setSpacing(4)
        group = self.global_options_group
        self.symmetrical_buttons_cb.setParent(group)
        self.symmetrical_buttons_cb.hide()
        expand = QHBoxLayout()
        expand.setContentsMargins(0, 0, 0, 0)
        expand.addSpacing(20)
        expand.addWidget(self.expand_matching_cb)
        expand.addStretch(1)
        outer.addWidget(self.recursive_folder_contents_cb)
        outer.addLayout(expand)
        outer.addWidget(self._mirror_checkbox(self.use_binary_sizes_cb, "Binary sizes"))
        outer.addWidget(self._mirror_checkbox(self.explorer_mode_cb))
        outer.addWidget(self.main_comparison_type_combo, 0, Qt.AlignLeft)
        self.main_comparison_type_combo.show()
        outer.addStretch(1)

        buttons_cb, stats_cb = self._visibility_copies()
        stats_cb.setText("Stat. View")
        row = self._filter_options_row
        # After Ignore case, before the stretch and Apply.
        index = row.indexOf(self.ignore_case_filter_cb) + 1
        for cb in (buttons_cb, stats_cb):
            cb.setMinimumWidth(self.ignore_case_filter_cb.minimumWidth())
            cb.setSizePolicy(self.ignore_case_filter_cb.sizePolicy())
            row.insertWidget(index, cb)
            row.insertSpacing(index, 12)
        self._filter_visibility_copies = (buttons_cb, stats_cb)
        self._sync_global_filter_enabled()
