"""
HideOpsMixin: "Hide unsel." (Select group, per pane) and "Unhide all"
(Both Panes group, under Swap; both panes).

Hide unsel. keeps what is selected in a pane and hides everything else:
  - a selected file stays;
  - a selected folder stays with everything inside it;
  - the folders on the way down to a kept item stay too (only as the path
    to it -- the rest of their contents is hidden), the same "keep the path
    to matches" rule the File Filter uses.

With Synchronize Views on, the other pane keeps the same paths, relative
to its own root (see hide_unselected).

Pressing it again narrows further: each press adds a layer (KeepLayers),
and an item is shown only if every layer keeps it -- so selecting a
partly hidden folder and hiding again never brings its hidden contents
back. Unhide all drops every layer in both panes.

Hiding works like the File Filter: rows that are hidden are never created
(ListingMixin._build_entries asks NameFilter, which asks the pane's
KeepLayers), so everything that follows the filter -- the File List View,
folder "N items" counts, the Select group's searches, the Statistics View,
the Duplicate Finder's scope -- follows hiding too, and a hidden item can
never be selected. The Sync button leaves hidden items alone (sync_ops).

The layers are stored as paths on the DirectoryPane (pane.hide_layers,
pane.hide_root), so they survive Refresh, filter changes and UI rebuilds;
they are dropped when the pane's root folder changes (another folder is
opened, Up one folder, Clear view) and go along with Swap.
"""

import os

from PySide6.QtCore import QTimer

from custom_widgets import _bevel_button_stylesheet


def _norm(path: str) -> str:
    return os.path.normpath(path)


class KeepLayers:
    """The Hide unsel. layers of one pane: a list of (kept, path_to) path
    sets. `kept`: selected items, kept with everything under them;
    `path_to`: their ancestor folders, kept as rows only."""

    def __init__(self):
        self.layers = []
        self._memo = {}

    def __bool__(self):
        return bool(self.layers)

    def add_layer(self, selected_paths, root):
        kept, path_to = set(), set()
        root = _norm(root) if root else None
        for path in selected_paths:
            p = _norm(path)
            kept.add(p)
            parent = os.path.dirname(p)
            while parent and parent not in path_to:
                path_to.add(parent)
                if parent == root:
                    break
                up = os.path.dirname(parent)
                if up == parent:
                    break
                parent = up
        self.layers.append((kept, path_to))
        self._memo.clear()

    def add_paths(self, paths):
        """Make `paths` (and the way down to them) visible in every layer
        -- for files the Sync button just copied into this pane."""
        for kept, path_to in self.layers:
            for path in paths:
                p = _norm(path)
                kept.add(p)
                parent = os.path.dirname(p)
                while parent and parent not in path_to:
                    path_to.add(parent)
                    up = os.path.dirname(parent)
                    if up == parent:
                        break
                    parent = up
        self._memo.clear()

    def keeps(self, path: str) -> bool:
        if not self.layers:
            return True
        p = _norm(path)
        hit = self._memo.get(p)
        if hit is None:
            hit = all(self._layer_keeps(kept, path_to, p) for kept, path_to in self.layers)
            self._memo[p] = hit
        return hit

    @staticmethod
    def _layer_keeps(kept, path_to, p) -> bool:
        if p in path_to:
            return True
        current = p
        while True:
            if current in kept:
                return True
            up = os.path.dirname(current)
            if up == current:
                return False
            current = up


class HideOpsMixin:
    # ------------------------------------------------------------ State

    @staticmethod
    def _pane_keep_layers(pane):
        """The pane's KeepLayers (created on first use)."""
        layers = getattr(pane, "hide_layers", None)
        if layers is None:
            layers = pane.hide_layers = KeepLayers()
        return layers

    def _pane_hiding(self, pane) -> bool:
        return pane is not None and bool(getattr(pane, "hide_layers", None))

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
            return pane.hide_layers.keeps if self._pane_hiding(pane) else None
        panes = [p for p in (getattr(self, "left", None), getattr(self, "right", None)) if self._pane_hiding(p)]
        if not panes:
            return None
        candidates = [p for p in (getattr(self, "left", None), getattr(self, "right", None)) if p is not None]

        def keeps(path):
            norm = _norm(path)
            for p in candidates:
                index = getattr(p, "snapshot_index", None)
                if index and norm in index:
                    return p.hide_layers.keeps(norm) if self._pane_hiding(p) else True
            return True
        return keeps

    def _clear_hidden_if_root_changed(self, pane, directory):
        """Called as a pane is listed: a different root folder drops the
        pane's hidden items."""
        if not self._pane_hiding(pane):
            return
        if not directory or _norm(directory) != getattr(pane, "hide_root", None):
            pane.hide_layers = KeepLayers()
            pane.hide_root = None
            self._bump_hide_generation()
            self._update_hide_controls()

    # ---------------------------------------------------------- Buttons

    def hide_unselected(self, pane):
        """Hide unsel.: keep the selection of `pane` and hide the rest. With
        Synchronize Views on, the other pane keeps the same paths (relative
        to its own root) -- the counterparts of what is kept here, and, for
        items it lacks (Missing), the place they would go, so Sync can still
        copy them there."""
        if getattr(self, "active_transfer_progress", None) is not None:
            return
        if pane.tree is None or not pane.entry.text().strip():
            return
        selected = self._collect_selected_paths(pane.tree)
        if not selected:
            self._set_transfer_label("Hide unsel.: nothing selected to keep", pane=pane)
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
                    if not rel.startswith(os.pardir):
                        mapped.add(os.path.join(other_root, rel))
                targets.append((other, mapped))
        for target, paths in targets:
            root = target.entry.text().strip()
            self._pane_keep_layers(target).add_layer(paths, root)
            target.hide_root = _norm(root)
        self._after_hide_change()

    def unhide_all(self):
        """Unhide all: show every hidden item again, both panes."""
        if getattr(self, "active_transfer_progress", None) is not None:
            return
        if not self._any_pane_hiding():
            return
        for pane in (self.left, self.right):
            pane.hide_layers = KeepLayers()
            pane.hide_root = None
        self._after_hide_change()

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
        unsel. ignored -- what the file list would hold with everything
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
        hidden by Hide unsel., and, with Recursive Folder Selections off,
        also everything inside collapsed folders."""
        return max(0, self._tree_listable_count(pane) - listed)

    # ---------------------------------------------------------- Colors

    def _hide_button_colors(self, pane) -> tuple:
        """(fg, bg) of pane's Hide unsel. button -- the highlight colors
        while the pane has hidden items."""
        key = "hide_unsel_active" if self._pane_hiding(pane) else "hide_unsel"
        return self._select_colors[key]

    def _update_hide_controls(self):
        """Colors/enabled state of both Hide unsel. buttons, Unhide all and
        the File Filter's Clear (highlighted while a filter is active)."""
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
