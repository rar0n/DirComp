"""
HideOpsMixin: "Hide selected" (Select group, per pane), "Unhide both" and
"Show all" (Both Panes group).

Hide selected hides what is selected in a pane: a selected file, and a
selected folder with everything inside it (whether or not anything inside
is selected). Pressing it again hides more: each press adds to the pane's
hidden set (HiddenPaths), so nothing hidden comes back until Unhide both.

With Synchronize Views on, the other pane hides the same paths, relative to
its own root (see hide_selected).

Hiding works like the File Filter: rows that are hidden are never created
(ListingMixin._build_entries asks NameFilter, which asks the pane's
HiddenPaths), so everything that follows the filter -- the File List View,
folder "N items" counts, the Select group's searches, the Statistics View,
the Duplicate Finder's scope -- follows hiding too, and a hidden item can
never be selected. The Sync button leaves hidden items alone (sync_ops).

The hidden paths are stored on the DirectoryPane (pane.hidden_paths,
pane.hide_root), so they survive Refresh, filter changes and UI rebuilds;
they are dropped when the pane's root folder changes (another folder is
opened, Up one folder, Clear view) and go along with Swap.

Show all (show_all) removes every kind of filtering at once: unhides both
panes, clears the File Filter, and turns Recursive Folder Selections and
Expand To Selection on.
"""

import os

from PySide6.QtCore import QTimer

from custom_widgets import _bevel_button_stylesheet


def _norm(path: str) -> str:
    return os.path.normpath(path)


class HiddenPaths:
    """The hidden items of one pane: a set of paths, each hidden with
    everything under it."""

    def __init__(self):
        self.paths = set()
        self._memo = {}

    def __bool__(self):
        return bool(self.paths)

    def add(self, paths):
        self.paths.update(_norm(p) for p in paths)
        self._memo.clear()

    def keeps(self, path: str) -> bool:
        """Is `path` shown -- neither it nor any folder above it hidden."""
        if not self.paths:
            return True
        p = _norm(path)
        hit = self._memo.get(p)
        if hit is None:
            hit = True
            current = p
            while True:
                if current in self.paths:
                    hit = False
                    break
                up = os.path.dirname(current)
                if up == current:
                    break
                current = up
            self._memo[p] = hit
        return hit


class HideOpsMixin:
    # ------------------------------------------------------------ State

    @staticmethod
    def _pane_hidden_paths(pane):
        """The pane's HiddenPaths (created on first use)."""
        hidden = getattr(pane, "hidden_paths", None)
        if hidden is None:
            hidden = pane.hidden_paths = HiddenPaths()
        return hidden

    def _pane_hiding(self, pane) -> bool:
        return pane is not None and bool(getattr(pane, "hidden_paths", None))

    def _any_pane_hiding(self) -> bool:
        return any(self._pane_hiding(p) for p in (getattr(self, "left", None), getattr(self, "right", None)))

    def _hide_generation(self) -> int:
        """Bumped on every change to any pane's hidden items -- part of the
        listing/filter state, so a change re-lists and drops cached filter
        results."""
        return getattr(self, "_hide_gen", 0)

    def _bump_hide_generation(self):
        self._hide_gen = self._hide_generation() + 1

    def _keep_predicate(self, pane=None):
        """path -> bool (is it shown, as far as hiding goes), or None when
        nothing is hidden. With `pane` None the pane is found from the path
        (the one whose snapshot holds it, left first -- the same order
        DiffEngineMixin._snapshot_lookup uses)."""
        if pane is not None:
            return pane.hidden_paths.keeps if self._pane_hiding(pane) else None
        panes = [p for p in (getattr(self, "left", None), getattr(self, "right", None)) if self._pane_hiding(p)]
        if not panes:
            return None
        candidates = [p for p in (getattr(self, "left", None), getattr(self, "right", None)) if p is not None]

        def keeps(path):
            norm = _norm(path)
            for p in candidates:
                index = getattr(p, "snapshot_index", None)
                if index and norm in index:
                    return p.hidden_paths.keeps(norm) if self._pane_hiding(p) else True
            return True
        return keeps

    def _clear_hidden_if_root_changed(self, pane, directory):
        """Called as a pane is listed: a different root folder drops the
        pane's hidden items."""
        if not self._pane_hiding(pane):
            return
        if not directory or _norm(directory) != getattr(pane, "hide_root", None):
            pane.hidden_paths = HiddenPaths()
            pane.hide_root = None
            self._bump_hide_generation()
            self._update_hide_controls()

    # ---------------------------------------------------------- Buttons

    def hide_selected(self, pane):
        """Hide selected: hide the selection of `pane` (a selected folder
        with everything inside it). With Synchronize Views on, the other
        pane hides the same paths, relative to its own root."""
        if getattr(self, "active_transfer_progress", None) is not None:
            return
        if pane.tree is None or not pane.entry.text().strip():
            return
        selected = self._collect_selected_paths(pane.tree)
        if not selected:
            self._set_transfer_label("Hide selected: nothing selected", pane=pane)
            return
        targets = [(pane, selected)]
        if self._synchronize_views_enabled() and not self._duplicate_mode_active():
            other = self.right if pane is self.left else self.left
            other_root = other.entry.text().strip() if other.tree is not None else ""
            if other_root:
                root = _norm(pane.entry.text().strip())
                mapped = set()
                for path in selected:
                    rel = os.path.relpath(_norm(path), root)
                    if rel != os.curdir and not rel.startswith(os.pardir):
                        mapped.add(os.path.join(other_root, rel))
                targets.append((other, mapped))
        for target, paths in targets:
            if not paths:
                continue
            root = target.entry.text().strip()
            self._pane_hidden_paths(target).add(paths)
            target.hide_root = _norm(root)
        self._after_hide_change()

    def unhide_all(self):
        """Unhide both: show every hidden item again, both panes."""
        if getattr(self, "active_transfer_progress", None) is not None:
            return
        if not self._any_pane_hiding():
            return
        for pane in (self.left, self.right):
            pane.hidden_paths = HiddenPaths()
            pane.hide_root = None
        self._after_hide_change()

    def _filtering_active(self) -> bool:
        """Anything Show all would undo: hidden items, an applied File
        Filter, Recursive Folder Selections or Expand To Selection off."""
        if self._any_pane_hiding() or getattr(self, "_filter_applied_active", False):
            return True
        for attr in ("recursive_folder_contents_cb", "expand_matching_cb"):
            cb = getattr(self, attr, None)
            if cb is not None and not cb.isChecked():
                return True
        return False

    def show_all(self):
        """Show all: remove every kind of filtering in one go -- unhide both
        panes, clear the File Filter, and turn Recursive Folder Selections
        and Expand To Selection on (each through its own normal handler)."""
        if getattr(self, "active_transfer_progress", None) is not None:
            return
        if self._any_pane_hiding():
            for pane in (self.left, self.right):
                pane.hidden_paths = HiddenPaths()
                pane.hide_root = None
            self._bump_hide_generation()
            self._name_filter_memo = None
        if not self.recursive_folder_contents_cb.isChecked():
            self.recursive_folder_contents_cb.setChecked(True)
        if not self.expand_matching_cb.isChecked():
            self.expand_matching_cb.setChecked(True)
        # Relists (deferred), which also picks up the unhiding above.
        self.clear_filter()
        self._update_hide_controls()

    def _after_hide_change(self):
        self._bump_hide_generation()
        self._name_filter_memo = None
        self._update_hide_controls()
        # Deferred like apply_filter (see there): the tree is rebuilt, and
        # this runs from a button's own click handling.
        QTimer.singleShot(0, lambda: self.update_listings(rescan_disk=False))

    def _tree_listable_count(self, pane) -> int:
        """How many items of `pane`'s whole folder tree List Files/
        Directories and the File Filter let through, every level, Hide
        selected ignored -- what the file list would hold with everything
        expanded and nothing hidden. Remembered per snapshot and settings,
        since it is asked on every expand/collapse."""
        if pane.snapshot_root is None:
            return 0
        list_dirs = self.list_directories_cb.isChecked()
        list_files = self.list_files_cb.isChecked()
        key = (id(pane.snapshot_root), tuple(self._filter_terms()), self._filter_invert(),
               self._filter_ignore_case(), list_dirs, list_files)
        cached = getattr(pane, "_listable_count_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        nf = self._name_filter(pane, hiding=False)
        nf.recursive = True  # folders are judged by their whole contents here
        count = 0
        stack = list((pane.snapshot_root["children"] or {}).values())
        while stack:
            node = stack.pop()
            if node["is_dir"]:
                if list_dirs and nf.dir_passes(node):
                    count += 1
                stack.extend((node["children"] or {}).values())
            elif list_files and nf.name_passes(node["name"]):
                count += 1
        pane._listable_count_cache = (key, count)
        return count

    def _hidden_item_count(self, pane, listed: int) -> int:
        """The "- N hidden" figure: items of the whole folder tree that are
        not in the file list right now (`listed`, the Total count) --
        hidden by Hide selected, and, with Recursive Folder Selections off,
        also everything inside collapsed folders."""
        return max(0, self._tree_listable_count(pane) - listed)

    # ---------------------------------------------------------- Colors

    def _hide_button_colors(self, pane) -> tuple:
        """(fg, bg) of pane's Hide selected button -- the highlight colors
        while the pane has hidden items."""
        key = "hide_unsel_active" if self._pane_hiding(pane) else "hide_unsel"
        return self._select_colors[key]

    def _update_hide_controls(self):
        """Colors/enabled state of both Hide selected buttons, Unhide both,
        Show all and the File Filter's Clear (highlighted while a filter is
        active)."""
        for pane in (getattr(self, "left", None), getattr(self, "right", None)):
            btn = getattr(pane, "hide_unsel_button", None) if pane is not None else None
            if btn is None:
                continue
            try:
                fg, bg = self._hide_button_colors(pane)
                btn.setStyleSheet(_bevel_button_stylesheet(bg, fg))
            except RuntimeError:
                pass  # from before a UI rebuild
        unhide = getattr(self, "unhide_all_button", None)
        if unhide is not None:
            try:
                hiding = self._any_pane_hiding()
                key = "unhide_all_active" if hiding else "unhide_all"
                unhide.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for(key)))
                unhide.setEnabled(hiding)
            except RuntimeError:
                pass
        show_all = getattr(self, "show_all_button", None)
        if show_all is not None:
            try:
                active = self._filtering_active()
                key = "show_all_active" if active else "show_all"
                show_all.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for(key)))
                show_all.setEnabled(active)
            except RuntimeError:
                pass
        clear = getattr(self, "clear_filter_button", None)
        if clear is not None:
            try:
                key = "filter_clear_active" if getattr(self, "_filter_applied_active", False) else "filter_clear"
                clear.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for(key)))
            except RuntimeError:
                pass

    def _note_filter_applied(self):
        """Remember whether the File Filter just applied filters anything
        (any search terms), for the Clear button's highlight."""
        self._filter_applied_active = bool(self._filter_terms())
        self._update_hide_controls()
