"""Linked folders (Main tab -> Both Panes -> Link folders, 2026-12-19).

A link pairs two folders (or folder snapshot files, .fss). Opening one of
them on purpose in either pane -- Select Directory, a drop, a typed path or
the folder history drop-down -- also opens its linked folder in the other
pane, if that one is available. Browsing inside a comparison (double-click
drill-down, Up one folder) does not follow links, the same rule folder
history follows.

Rules (agreed with Ragnar, 2026-12-19):
- Links work both ways; it does not matter which pane each folder was in.
- One link per folder: linking a folder again replaces its old link.
- The other pane is replaced without asking.
- Compare Folders mode only.
- Stored in the settings file ("folder_links", shared, not per theme). A
  new link is saved right away; a removed one (Unlink, Delete) only on an
  explicit Save Settings, so Load Settings brings it back -- the same rule
  as folder history's DEL (self._saved_folder_links is the on-disk copy).
- Shown by the Link/Unlink button's state, and in the folder history
  drop-downs by a link symbol plus the "Linked folder or snapshot" color
  (File List View -> Folder history drop-down colors).
- Removed by Unlink (with the pair loaded) or from the Settings tab's
  "Linked folders" table.
"""

import os

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QPushButton, QSizePolicy, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from custom_widgets import _bevel_button_stylesheet, fitting_button_text, set_wheel_needs_focus
from snapshot_ops import is_snapshot_file_name

# Shown in front of a linked entry in the folder history drop-downs.
LINK_SYMBOL = "\U0001F517"


def link_key(path: str) -> str:
    """The form two paths are compared in: absolute, normalized, and case
    folded where the file system is (Windows)."""
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


class _DeleteKeyFilter(QObject):
    """Runs `handler` for the Delete key pressed in the watched widget."""

    def __init__(self, parent, handler):
        super().__init__(parent)
        self._handler = handler

    def eventFilter(self, obj, event):
        if event.type() == QEvent.KeyPress and event.key() == Qt.Key_Delete:
            self._handler()
            return True
        return False


class LinkOpsMixin:
    # ------------------------------------------------------------ The links

    def _init_link_state(self):
        if not hasattr(self, "_folder_links"):
            # [[path_a, path_b], ...] -- normalized absolute paths.
            self._folder_links = []
            # What every automatic save writes: removals only reach it on
            # an explicit Save Settings (see save_settings).
            self._saved_folder_links = []

    def _set_folder_links(self, links):
        """Replace every link (Load Settings)."""
        clean = []
        seen = set()
        for pair in links or []:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                continue
            a, b = (os.path.normpath(str(p)) for p in pair)
            ka, kb = link_key(a), link_key(b)
            if ka == kb or ka in seen or kb in seen:
                continue  # one link per folder
            seen.update((ka, kb))
            clean.append([a, b])
        self._folder_links = clean
        self._saved_folder_links = [list(pair) for pair in clean]
        self._after_links_changed(save=False)

    def _linked_keys(self) -> set:
        return {link_key(p) for pair in getattr(self, "_folder_links", []) for p in pair}

    def _linked_folder_for(self, path: str):
        """The folder linked to `path`, or None."""
        if not path:
            return None
        key = link_key(path)
        for a, b in getattr(self, "_folder_links", []):
            if link_key(a) == key:
                return b
            if link_key(b) == key:
                return a
        return None

    @staticmethod
    def _link_target_available(path: str) -> bool:
        return os.path.isdir(path) or (is_snapshot_file_name(path) and os.path.isfile(path))

    def _pane_link_path(self, pane):
        """The pane's current folder (or loaded snapshot file) if it can be
        linked, else None (empty pane, or a folder inside a snapshot)."""
        if pane is None or pane.entry is None:
            return None
        text = pane.entry.text()
        if not text:
            return None
        path = os.path.normpath(os.path.abspath(text))
        return path if self._link_target_available(path) else None

    def _current_pair_linked(self) -> bool:
        left = self._pane_link_path(getattr(self, "left", None))
        right = self._pane_link_path(getattr(self, "right", None))
        if not left or not right:
            return False
        other = self._linked_folder_for(left)
        return other is not None and link_key(other) == link_key(right)

    def _remove_links_with(self, *paths, saved: bool = False):
        """Drop every link of `paths`; from the on-disk copy too only if
        `saved` (a new link replacing old ones)."""
        keys = {link_key(p) for p in paths}

        def keep(pair):
            return link_key(pair[0]) not in keys and link_key(pair[1]) not in keys
        self._folder_links = [pair for pair in self._folder_links if keep(pair)]
        if saved:
            self._saved_folder_links = [pair for pair in self._saved_folder_links if keep(pair)]

    def _after_links_changed(self, save: bool = True):
        if save:
            self.save_settings(quiet=True)
        for pane in (getattr(self, "left", None), getattr(self, "right", None)):
            if pane is not None and pane.entry is not None:
                self._refresh_history_combo(pane)
        self._update_link_button()
        self._fill_links_table()

    # ------------------------------------------------------- Link / Unlink

    def _toggle_folder_link(self):
        """Both Panes -> Link folders / Unlink folders."""
        if getattr(self, "active_transfer_progress", None) is not None:
            return
        left = self._pane_link_path(self.left)
        right = self._pane_link_path(self.right)
        if not left or not right or link_key(left) == link_key(right):
            return
        if self._current_pair_linked():
            # Not saved until Save Settings (Load Settings undoes it).
            self._remove_links_with(left)
            message = "Folders unlinked"
            save = False
        else:
            replaced = [p for p in (self._linked_folder_for(left), self._linked_folder_for(right)) if p]
            self._remove_links_with(left, right, saved=True)
            self._folder_links.append([left, right])
            self._saved_folder_links.append([left, right])
            message = "Folders linked"
            if replaced:
                message = "Folders linked (replaced an earlier link)"
            save = True
        self._after_links_changed(save=save)
        for pane in (self.left, self.right):
            self._set_secondary_status(pane, message)

    def _update_link_button(self):
        """Text, colors and enabled state of the Link folders button."""
        button = getattr(self, "link_button", None)
        if button is None:
            return
        try:
            linked = self._current_pair_linked()
            # Long labels only if both fit, so the button doesn't switch
            # between "Link folders" and a bare "Unlink".
            w = button.width()
            long_fits = fitting_button_text(button, w, "Unlink folders", "",
                                            margin=self._panel_text_margin()) == "Unlink folders"
            if linked:
                button.setText("Unlink folders" if long_fits else "Unlink")
                button.setToolTip("Unlink folders: remove the link between the two loaded folders.")
            else:
                button.setText("Link folders" if long_fits else "Link")
                button.setToolTip("Link folders: opening one of the two loaded folders "
                                  "also opens the other in the other pane.")
            key = "link_active" if linked else "link"
            button.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for(key)))
            left = self._pane_link_path(getattr(self, "left", None))
            right = self._pane_link_path(getattr(self, "right", None))
            enabled = (not self._duplicate_mode_active()
                       and getattr(self, "active_transfer_progress", None) is None
                       and bool(left) and bool(right) and link_key(left) != link_key(right))
            button.setEnabled(enabled)
        except RuntimeError:
            pass  # from before a UI rebuild

    # ------------------------------------------------------ Following links

    def _follow_folder_link(self, pane, path: str):
        """Called by SyncMixin._navigate_pane for a deliberate open of `path`
        in `pane` (before its listing work): opens the linked folder in the
        other pane without a listing pass of its own, so the caller's one
        update_listings covers both. Returns the other pane if it was
        navigated, else None."""
        if self._duplicate_mode_active():
            return None
        linked = self._linked_folder_for(path)
        if linked is None:
            return None
        other = self.right if pane is self.left else self.left
        current = other.entry.text() if other.entry is not None else ""
        if current and link_key(current) == link_key(linked):
            return None  # already there
        if not self._link_target_available(linked):
            self._pending_snapshot_warning = (other, f"Linked folder not available: {linked}")
            return None
        self._navigate_pane(other, linked, refresh=False, follow_link=False)
        self._set_secondary_status(other, f"Linked folder opened: {os.path.basename(linked) or linked}")
        return other

    # ------------------------------------------ Settings tab: Linked folders

    def _build_links_table_block(self) -> QWidget:
        """Settings tab -> Global Settings -> Options -> "Linked folders":
        every link, one per row, and below them a Delete button for the
        selected rows."""
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        table = QTableWidget(0, 2)
        table.setHorizontalHeaderLabels(["Folder", "Linked folder"])
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        table.verticalHeader().setVisible(False)
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        table.setMinimumHeight(110)
        # Never wider than Global Options: long paths are elided instead.
        table.setMinimumWidth(120)
        table.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        table.setTextElideMode(Qt.ElideMiddle)
        table.setProperty("dircomp_own_width", True)  # see SettingsTabMixin's table fitting
        table.setMaximumHeight(160)
        table.setToolTip("Linked folders: opening one folder of a pair also opens the other in the other pane.")
        set_wheel_needs_focus(table)
        # The Delete key does what the Delete button does, while the
        # table has focus.
        table._delete_key_filter = _DeleteKeyFilter(table, self._delete_selected_links)
        table.installEventFilter(table._delete_key_filter)
        column.addWidget(table, 1)
        buttons = QHBoxLayout()
        uniform_w, uniform_h = self._uniform_button_size()
        delete = QPushButton("Delete")
        delete.setFixedSize(uniform_w, uniform_h)
        delete.setStyleSheet(_bevel_button_stylesheet(*self._default_button_colors()))
        delete.setToolTip("Delete: remove the selected links (kept on disk until Save Settings).")
        delete.clicked.connect(lambda checked=False: self._delete_selected_links())
        buttons.addWidget(delete)
        buttons.addStretch(1)
        column.addLayout(buttons)
        self.links_table = table
        self._fill_links_table()
        return holder

    def _fill_links_table(self):
        table = getattr(self, "links_table", None)
        if table is None:
            return
        try:
            table.setRowCount(0)
            for a, b in getattr(self, "_folder_links", []):
                r = table.rowCount()
                table.insertRow(r)
                for col, path in enumerate((a, b)):
                    item = QTableWidgetItem(path)
                    item.setToolTip(path)
                    item.setData(Qt.UserRole, path)
                    table.setItem(r, col, item)
        except RuntimeError:
            pass  # from before a UI rebuild

    def _delete_selected_links(self):
        table = getattr(self, "links_table", None)
        if table is None:
            return
        rows = sorted({index.row() for index in table.selectionModel().selectedRows()}, reverse=True)
        if not rows:
            return
        for r in rows:
            if 0 <= r < len(self._folder_links):
                del self._folder_links[r]
        # Not saved until Save Settings (Load Settings undoes it).
        self._after_links_changed(save=False)
