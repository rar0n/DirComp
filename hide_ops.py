"""
HideOpsMixin: "Hide selected" / "Unhide" (Select group, per pane) and
"Show all" (Both Panes group). (The Both Panes group's "Unhide both" button
was dropped 2026-12-19; Undo took its place.)

Hide selected hides what is selected in a pane: a selected file, and a
selected folder with everything inside it (whether or not anything inside
is selected). Pressing it again hides more: each press adds to the pane's
hidden set (HiddenPaths), so nothing hidden comes back until Unhide or Show all.

With Synchronize Views on, the other pane hides the same paths, relative to
its own root (see hide_selected).

Hiding works like the File Filter: rows that are hidden are never created
(ListingMixin._build_entries asks NameFilter, which asks the pane's
HiddenPaths), so everything that follows the filter -- the Treeview,
folder "N items" counts, the Select group's searches, the Statistics View,
the Duplicate Finder's scope -- follows hiding too, and a hidden item can
never be selected. The Sync button leaves hidden items alone (sync_ops).

The hidden paths are stored on the DirectoryPane (pane.hidden_paths,
pane.hide_root), so they survive Refresh, filter changes and UI rebuilds;
they are dropped when the pane's root folder changes (another folder is
opened, Up one folder, Clear view) and go along with Swap.

Show all (show_all) removes every kind of filtering at once: unhides both
panes, clears the File Filter, and turns Recursive Folder Selections on
(Expand To Selection is left as it is).
"""

import os

from PySide6.QtCore import Qt, QTimer

from constants import IS_DIR_ROLE, PATH_ROLE
from custom_widgets import _bevel_button_stylesheet, fitting_button_text
from listing_ops import (
    COL_ACCESSED, COL_CHANGED, COL_COUNT, COL_MODIFIED, COL_NAME, COL_SIZE, COL_TYPE,
)


def _norm(path: str) -> str:
    return os.path.normpath(path)


class HiddenPaths:
    """The hidden items of one pane: a set of paths, each hidden with
    everything under it."""

    def __init__(self):
        self.paths = set()
        self._memo = {}
        self._by_folder = None

    def __bool__(self):
        return bool(self.paths)

    def add(self, paths):
        self.paths.update(_norm(p) for p in paths)
        self._memo.clear()
        self._by_folder = None

    def in_folder(self, folder: str) -> list:
        """The paths hidden directly in `folder`."""
        if self._by_folder is None:
            self._by_folder = {}
            for path in self.paths:
                self._by_folder.setdefault(os.path.dirname(path), []).append(path)
        return self._by_folder.get(_norm(folder), [])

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

    def _pane_has_selection(self, pane) -> bool:
        tree = getattr(pane, "tree", None)
        if tree is None:
            return False
        try:
            model = tree.selectionModel()
            return model is not None and model.hasSelection()
        except RuntimeError:
            return False

    def _on_hide_button(self, pane):
        """The Select group's Hide / Unhide toggle: Hide selected while
        something is selected in `pane`, else Unhide this pane."""
        if self._pane_has_selection(pane):
            self.hide_selected(pane)
        else:
            self.unhide_pane(pane)

    def unhide_pane(self, pane):
        """Unhide: show every item hidden in `pane` again. With Synchronize
        Views on, the other pane too (as Hide selected hides in both)."""
        if getattr(self, "active_transfer_progress", None) is not None:
            return
        panes = [pane]
        if self._synchronize_views_enabled() and not self._duplicate_mode_active():
            panes.append(self.right if pane is self.left else self.left)
        if not any(self._pane_hiding(p) for p in panes):
            return
        # The unhidden items end up selected (Ragnar, 2026-12-19), which
        # also toggles the button back to "Hide".
        unhidden = {}
        for p in panes:
            unhidden[id(p)] = (p, sorted(self._pane_hidden_paths(p).paths))
            p.hidden_paths = HiddenPaths()
            p.hide_root = None
        self._after_hide_change()

        def select_unhidden():
            # The relist pumps events while it runs: wait until it is done.
            if getattr(self, "_update_listings_pending", False) or any(
                    getattr(p, "_tree_rebuild_pending", False) for p, _paths in unhidden.values()):
                QTimer.singleShot(20, select_unhidden)
                return
            for p, paths in unhidden.values():
                if p.tree is None or not paths:
                    continue
                try:
                    self._select_paths_in_tree(
                        p.tree, paths, auto_expand=self._expand_folders_matching_selection_enabled())
                    self._scroll_tree_to_first_selected(p.tree)
                    self.update_selection_count(p.tree, p)
                except RuntimeError:
                    pass  # from before a UI rebuild
        # After _after_hide_change's own deferred relist (queued first).
        QTimer.singleShot(0, select_unhidden)

    def _filtering_active(self) -> bool:
        """Anything Show all would undo: hidden items, an applied File
        Filter, or Recursive Folder Selections off. (Expand To Selection is
        left alone: with it off nothing is kept from being selected, only
        from being expanded open.)"""
        if self._any_pane_hiding() or getattr(self, "_filter_applied_active", False):
            return True
        cb = getattr(self, "recursive_folder_contents_cb", None)
        return cb is not None and not cb.isChecked()

    def show_all(self):
        """Show all: remove every kind of filtering in one go -- unhide both
        panes, clear the File Filter, and turn Recursive Folder Selections
        on (through its own normal handler). Expand To Selection is left as
        it is."""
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
        Directories let through, every level -- what the file list would
        hold with everything expanded, nothing hidden and no File Filter.
        Remembered per snapshot and settings, since it is asked on every
        expand/collapse."""
        if pane.snapshot_root is None:
            return 0
        list_dirs = self.list_directories_cb.isChecked()
        list_files = self.list_files_cb.isChecked()
        key = (id(pane.snapshot_root), list_dirs, list_files)
        cached = getattr(pane, "_listable_count_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        count = 0
        stack = list((pane.snapshot_root["children"] or {}).values())
        while stack:
            node = stack.pop()
            if node["is_dir"]:
                if list_dirs:
                    count += 1
                stack.extend((node["children"] or {}).values())
            elif list_files:
                count += 1
        pane._listable_count_cache = (key, count)
        return count

    def _hidden_item_count(self, pane, listed: int) -> int:
        """The "- N hidden" figure: items of the whole folder tree that are
        not in the file list right now (`listed`, the Total count) --
        hidden by Hide selected, filtered away by the File Filter, and,
        with Recursive Folder Selections off, everything inside collapsed
        folders. Each item counts once, whatever keeps it out."""
        return max(0, self._tree_listable_count(pane) - listed)

    def _hidden_item_gaps(self, tree, folder):
        """Where hidden items are missing among `folder`'s rows (None: the
        top-level rows): the path of the row right before each gap, None
        for a gap before the first row. Items that wouldn't be listed anyway (File Filter, List Files/
        Directories) don't count. For Collapsed markers -> "Mark hidden
        items"; kept in the tree's hidden_gaps_cache."""
        pane = self._pane_for_tree(tree)
        if not self._pane_hiding(pane):
            return None
        if folder is None:
            if self._duplicate_mode_active() and pane is self.right:
                return None  # a list of files from all over
            path = pane.hide_root
            folder = tree.invisibleRootItem()
        elif folder.data(0, IS_DIR_ROLE):
            path = folder.data(0, PATH_ROLE)
        else:
            return None
        column = getattr(tree, "_sort_column", None)
        ascending = column is None or getattr(tree, "_sort_ascending", True)
        key = (self._hide_generation(), column, ascending, folder.childCount())
        cached = tree.hidden_gaps_cache.get(path)
        if cached is not None and cached[0] == key:
            return cached[1]
        gaps = set()
        hidden = pane.hidden_paths.in_folder(path)
        if hidden:
            memo = getattr(self, "_name_filter_memo", None)
            name_filter = self._name_filter(pane, hiding=False)
            for hidden_path in hidden:
                node = self._snapshot_lookup(hidden_path, pane)
                if node is None:
                    continue
                if node["is_dir"]:
                    listed = self.list_directories_cb.isChecked() and name_filter.dir_passes(node)
                else:
                    listed = self.list_files_cb.isChecked() and name_filter.file_passes(node)
                if listed:
                    row = self._row_of_hidden(folder, node, column, ascending)
                    gaps.add(folder.child(row - 1).data(0, PATH_ROLE) if row else None)
            # The listing's own remembered folder results stay in use.
            self._name_filter_memo = memo
        tree.hidden_gaps_cache[path] = (key, gaps)
        return gaps

    def _row_of_hidden(self, folder, node, column, ascending) -> int:
        """The row `node` would have among `folder`'s rows, in the order
        ListingMixin sorts them (_build_entries, _sort_item_list)."""
        is_dir = node["is_dir"]
        name = node["name"].lower()
        dirs_first = self.sort_directories_first_cb.isChecked()
        by_text = column in (None, COL_NAME, COL_TYPE)
        if column == COL_TYPE:
            value = "folder" if is_dir else os.path.splitext(name)[1][1:] or "file"
        elif by_text:
            value = name
        else:
            field = {COL_SIZE: "size", COL_MODIFIED: "mtime", COL_CHANGED: "ctime",
                     COL_ACCESSED: "atime", COL_COUNT: "dup_count"}.get(column)
            value = node.get(field) or 0

        def before(item):
            if dirs_first and bool(item.data(0, IS_DIR_ROLE)) != is_dir:
                return not is_dir
            if by_text:
                other = item.text(COL_NAME if column is None else column).lower()
            else:
                other = item.data(column, Qt.UserRole) or 0
            if other != value:
                return (other < value) == ascending
            return item.text(COL_NAME).lower() < name

        low, high = 0, folder.childCount()
        while low < high:
            middle = (low + high) // 2
            if before(folder.child(middle)):
                low = middle + 1
            else:
                high = middle
        return low

    # ---------------------------------------------------------- Colors

    def _hide_button_colors(self, pane) -> tuple:
        """(fg, bg) of pane's Hide / Unhide button: while something is
        selected in the pane, "Hide selected" (highlighted while the pane
        has hidden items); otherwise "Unhide (items hidden)", or greyed out
        in the "Hide selected" colors while nothing is hidden."""
        hiding = self._pane_hiding(pane)
        if self._pane_has_selection(pane):
            key = "hide_unsel_active" if hiding else "hide_unsel"
        else:
            key = "unhide_pane_active" if hiding else "hide_unsel"  # greyed out then
        return self._select_colors[key]

    def _update_hide_button(self, pane):
        """Text, colors and enabled state of `pane`'s Hide / Unhide toggle
        (Select group): Hide selected while something is selected in the
        pane, else Unhide (greyed out while nothing is hidden). Also called
        on every selection change (SelectionMixin.update_selection_count)."""
        btn = getattr(pane, "hide_unsel_button", None)
        if btn is None:
            return
        try:
            fg, bg = self._hide_button_colors(pane)
            selected = self._pane_has_selection(pane)
            if selected:
                text = fitting_button_text(btn, btn.width(), "Hide selected", "Hide",
                                           margin=self._panel_text_margin())
                tip = ("Hide selected: hide the selected items (and everything inside selected "
                       "folders) from lists, selections and Sync.")
            else:
                text = "Unhide"
                tip = "Unhide: show every item hidden in this pane again (nothing is selected)."
            # Only touched when something changed: this runs on every
            # selection change.
            state = (text, fg, bg, selected or self._pane_hiding(pane))
            if getattr(btn, "_hide_state", None) != state:
                btn._hide_state = state
                btn.setStyleSheet(_bevel_button_stylesheet(bg, fg))
                btn.setText(text)
                btn.setToolTip(tip)
                btn.setEnabled(state[3])
        except RuntimeError:
            pass  # from before a UI rebuild

    def _update_hide_controls(self):
        """Colors/enabled state of both Hide selected buttons, Show all and the File Filter's Clear (highlighted while a filter is
        active)."""
        for pane in (getattr(self, "left", None), getattr(self, "right", None)):
            if pane is not None:
                self._update_hide_button(pane)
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
