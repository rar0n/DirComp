"""
PanelVisibilityMixin: Settings tab -> Options -> "Buttons" and "Statistics
View" (2026-12-20), with copies on the Main tab in a group that stays when the
buttons are hidden: Quick Options (Compare Folders), "Extra copies keep"
(Duplicate Finder) or the Global File Filter (File Explorer mode).

Buttons off: the button groups under the panes (each pane's Select / File
Op / Clipboard) are hidden, and the central Both Panes group is cut down to
Undo and Cancel; in Duplicate
Finder mode the Comparison Options excerpt and Quick Options too. What is
left of that row -- the Global File Filter, the short Both Panes group and
Quick Options (Duplicate Finder: "Extra copies keep") -- gets the row's
whole width (CenterSplitLayout), so
the Treeview and Statistics Views above get the room.

Statistics View off: each pane's Statistics View (the lower half of the
pane's splitter) is hidden, so its Treeview gets the whole height.

Only visibility changes: nothing is rebuilt, so the panes keep their
contents, selection and expanded folders.
"""

from PySide6.QtWidgets import QCheckBox


class PanelVisibilityMixin:

    # ------------------------------------------------------------ Handlers

    def _on_show_buttons_toggled(self, checked):
        self._show_buttons = bool(checked)
        self._apply_buttons_visibility()

    def _on_show_statistics_view_toggled(self, checked):
        self._show_statistics_view = bool(checked)
        self._apply_statistics_visibility()

    # ------------------------------------------------------------- Copies

    def _visibility_copies(self) -> tuple[QCheckBox, QCheckBox]:
        """New (Buttons, Statistics View) checkboxes for the Main tab, kept in
        step with the Settings tab's (see ComparisonCopyMixin._mirror_checkbox)."""
        return (self._mirror_checkbox(self.show_buttons_cb),
                self._mirror_checkbox(self.show_statistics_view_cb))

    def _fill_filter_options(self):
        """Duplicate Finder and File Explorer mode: Stat. View, Buttons and
        File Explorer mode in the Global File Filter's second row, after
        Ignore case -- the same place in both, in a group that stays when the
        buttons are hidden (2026-12-23). (Compare Folders mode has them in
        Quick Options, see ComparisonCopyMixin._fill_quick_nice_bins.)"""
        buttons_cb, stats_cb = self._visibility_copies()
        stats_cb.setText("Stat. View")
        copies = (stats_cb, buttons_cb, self._mirror_checkbox(self.explorer_mode_cb))
        row = self._filter_options_row
        index = row.indexOf(self.ignore_case_filter_cb) + 1
        for cb in copies:
            cb.setMinimumWidth(self.ignore_case_filter_cb.minimumWidth())
            cb.setSizePolicy(self.ignore_case_filter_cb.sizePolicy())
            row.insertSpacing(index, 12)
            row.insertWidget(index + 1, cb)
            index += 2
        self._filter_visibility_copies = copies
        self._sync_global_filter_enabled()

    # -------------------------------------------------------------- Apply

    def _apply_panel_visibility(self):
        """Both settings, for a freshly built Main tab (_finish_main_tab)."""
        self._apply_buttons_visibility()
        self._apply_statistics_visibility()

    def _apply_buttons_visibility(self):
        show = bool(getattr(self, "_show_buttons", True))
        dual = self._dual_pane_enabled
        left_cluster = getattr(self.left, "cluster_container", None)
        if left_cluster is None:
            return  # mid-construction
        try:
            left_cluster.setVisible(show)
            right_cluster = getattr(self.right, "cluster_container", None)
            if right_cluster is not None:
                # Duplicate Finder mode never shows the right pane's buttons.
                right_cluster.setVisible(show and dual)
            # Both Panes stays, abbreviated to Undo and Cancel (his two
            # exceptions, 2026-12-20), between the Global File Filter and
            # Quick Options / Extra copies keep.
            kept = {getattr(self, "undo_button", None), getattr(self, "cancel_button", None)}
            for button in getattr(self, "_both_panes_buttons", ()):
                # (File Explorer mode's three always fit.)
                if button not in kept and not self._explorer_mode:
                    button.setVisible(show)
            group = getattr(self, "both_panes_group", None)
            if group is not None and group.layout() is not None:
                group.layout().invalidate()
                group.updateGeometry()
            if not dual:
                # The upper part of the Duplicate Finder block; "Extra copies
                # keep" stays. File Explorer mode: Quick Options.
                for name in ("comparison_copy_group", "global_options_group"):
                    group = getattr(self, name, None)
                    if group is not None:
                        group.setVisible(show)
        except RuntimeError:
            return  # replaced by a UI rebuild
        row_layout = getattr(self, "_cluster_row_layout", None)
        if row_layout is not None:
            row_layout.invalidate()
        if show:
            # Arranged for the width they have now (it may have changed
            # while they were hidden).
            self._relayout_all_clusters(force=True)
            if not dual:
                self._schedule_cmp_copy_offset()

    def _apply_statistics_visibility(self):
        show = bool(getattr(self, "_show_statistics_view", True))
        for pane in (self.left, self.right):
            stats = getattr(pane, "_stats_widget", None)
            splitter = getattr(pane, "file_stats_splitter", None)
            if stats is None:
                continue
            try:
                if stats.isHidden() == show:
                    stats.setVisible(show)
                    if show and splitter is not None:
                        # Back at the Treeview / Statistics View ratio.
                        self._apply_file_list_ratio_to_splitter(splitter)
            except RuntimeError:
                pass  # replaced by a UI rebuild
