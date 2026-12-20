"""
UndoOpsMixin: the Both Panes group's Undo button, its right-click undo
history, Ctrl+Z, and F2 (rename the selected item in the File List View
that has focus).

File operations record what they did with _undo_record (see undo_journal
for the history on disk); Undo reverts the newest entry, the history menu
everything down to an older one, always newest first. Before an item is
put back it is checked to still be as the operation left it: anything
changed since (moved, edited, or its old name taken again) is skipped and
reported, never overwritten.

Undoable so far: Rename (with Synchronize Views, both panes' renames are
one entry) and batch rename (2026-12-20, undone as one batch). Each op has
a handler in _UNDO_HANDLERS that undoes one recorded action, or in
_UNDO_ENTRY_HANDLERS that undoes a whole entry; later ops (Paste, Move,
Delete, Sync, date edits) add theirs there.

Settings tab -> Global Settings -> Undo: "Undo levels" (how many entries
are kept; 0 = Undo off) and "Clear undo history".
"""

from __future__ import annotations

import os
import shutil
import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox

import batch_rename
import trash_restore
from trash_compat import send2trash, SEND2TRASH_AVAILABLE
from undo_journal import UndoJournal

# How many entries the history menu lists (the rest: "... N older").
_MENU_MAX = 30


class UndoOpsMixin:

    # ------------------------------------------------------------ journal

    def _undo_journal(self) -> UndoJournal:
        journal = self.__dict__.get("_undo_journal_obj")
        if journal is None:
            journal = self.__dict__["_undo_journal_obj"] = UndoJournal()
        return journal

    def _undo_levels_value(self) -> int:
        return int(getattr(self, "_undo_levels", 20))

    def _undo_record(self, op: str, label: str, actions: list, backup_dirs=None):
        """Called by a file operation once it is done: remember how to
        undo it. Does nothing with Undo off (Undo levels 0)."""
        self._undo_journal().add(op, label, actions, self._undo_levels_value(), backup_dirs)
        self._update_undo_button()

    # -------------------------------------------- recording file operations

    def _undo_capture_begin(self):
        """Start collecting the actions of one operation (a Paste, Move,
        ...); _undo_capture_commit makes them one undo entry."""
        self.__dict__["_undo_capture"] = []

    def _undo_capture_add(self, action: dict):
        capture = self.__dict__.get("_undo_capture")
        if capture is not None:
            capture.append(action)

    def _undo_capture_commit(self, label: str, op: str = "transfer"):
        actions = self.__dict__.pop("_undo_capture", None)
        if actions:
            self._undo_record(op, label, actions)

    def _makedirs_recorded(self, path: str):
        """os.makedirs, noting each folder it really creates (for Undo)."""
        missing = []
        p = os.path.normpath(path)
        while p and not os.path.isdir(p):
            missing.append(p)
            parent = os.path.dirname(p)
            if parent == p:
                break
            p = parent
        os.makedirs(path, exist_ok=True)
        for d in reversed(missing):  # outermost first
            self._undo_capture_add({"k": "mkdir", "path": d})

    @staticmethod
    def _undo_file_stamp(path: str) -> dict:
        """A file's size and modification time, so Undo can tell if it
        changed since ({} for a folder or a missing file)."""
        try:
            if os.path.isdir(path):
                return {}
            st = os.lstat(path)
            return {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
        except OSError:
            return {}

    @staticmethod
    def _stamp_matches(path: str, action: dict) -> bool:
        if "size" not in action:
            return True
        try:
            st = os.lstat(path)
        except OSError:
            return False
        return st.st_size == action["size"] and st.st_mtime_ns == action.get("mtime_ns")

    @staticmethod
    def _rename_undo_action(old: str, new: str) -> dict:
        """One renamed item, as recorded right after the rename: a file's
        size and modification time too, so Undo can tell if it changed."""
        action = {"old": old, "new": new}
        try:
            st = os.lstat(new)
            if not os.path.isdir(new):
                action["size"] = st.st_size
                action["mtime_ns"] = st.st_mtime_ns
        except OSError:
            pass
        return action

    # ------------------------------------------------------------ button

    def _update_undo_button(self):
        button = getattr(self, "undo_button", None)
        if button is None:
            return
        try:
            newest = self._undo_journal().newest() if self._undo_levels_value() > 0 else None
            button.setEnabled(newest is not None)
            if newest is None:
                tip = "Undo: revert the last file operation (nothing to undo now)."
            else:
                tip = (f"Undo: revert the last file operation -- {newest.get('label', '?')} "
                       f"({self._undo_time_text(newest)}). Right-click for the undo history.")
            button.setToolTip(tip)
        except RuntimeError:
            pass  # from before a UI rebuild

    @staticmethod
    def _undo_time_text(entry: dict) -> str:
        t = entry.get("time")
        if not isinstance(t, (int, float)):
            return "?"
        if time.strftime("%Y%m%d", time.localtime(t)) == time.strftime("%Y%m%d"):
            return time.strftime("%H:%M", time.localtime(t))
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))

    def _show_undo_history_menu(self, pos):
        button = self.undo_button
        menu = QMenu(button)
        entries = self._undo_journal().entries()[::-1] if self._undo_levels_value() > 0 else []
        if not entries:
            action = menu.addAction("Nothing to undo")
            action.setEnabled(False)
        for i, entry in enumerate(entries[:_MENU_MAX]):
            text = f"{entry.get('label', '?')}   ({self._undo_time_text(entry)})"
            menu.addAction(text.replace("&", "&&"),
                           lambda checked=False, n=i + 1: self._undo_entries(n))
        if len(entries) > _MENU_MAX:
            more = menu.addAction(f"... {len(entries) - _MENU_MAX} older")
            more.setEnabled(False)
        menu.addSeparator()
        clear = menu.addAction("Clear undo history", self._on_clear_undo_history)
        clear.setEnabled(bool(entries))
        menu.exec(button.mapToGlobal(pos))

    def _on_clear_undo_history(self):
        n = self._undo_journal().count()
        if not n:
            return
        answer = QMessageBox.question(
            self, "Clear undo history",
            f"Forget all {n} undo entr{'y' if n == 1 else 'ies'}? This can't be undone.")
        if answer == QMessageBox.Yes:
            self._undo_journal().clear()
            self._update_undo_button()
            self._update_undo_settings_label()

    def _update_undo_settings_label(self):
        label = getattr(self, "undo_history_count_label", None)
        if label is not None:
            try:
                n = self._undo_journal().count()
                label.setText(f"{n} entr{'y' if n == 1 else 'ies'} kept")
            except RuntimeError:
                pass

    def _on_undo_levels_changed(self, value):
        self._undo_levels = int(value)
        # Fewer levels: the oldest entries go now (0: all of them).
        if self._undo_levels <= 0:
            self._undo_journal().clear()
        else:
            self._undo_journal().trim(self._undo_levels)
        self._update_undo_button()
        self._update_undo_settings_label()

    # ------------------------------------------------------------ shortcuts

    def _install_undo_shortcuts(self):
        """Ctrl+Z (Undo) and F2 (Rename), once per window: they belong to
        the window, so they outlive UI rebuilds. A text field with focus
        keeps Ctrl+Z for its own text."""
        if self.__dict__.get("_undo_shortcuts"):
            return
        undo = QShortcut(QKeySequence.Undo, self)
        undo.setContext(Qt.WindowShortcut)
        undo.activated.connect(self._on_undo_shortcut)
        rename = QShortcut(QKeySequence(Qt.Key_F2), self)
        rename.setContext(Qt.WindowShortcut)
        rename.activated.connect(self._on_rename_shortcut)
        self.__dict__["_undo_shortcuts"] = (undo, rename)

    def _on_main_tab(self) -> bool:
        tabs = getattr(self, "tabs", None)
        return tabs is not None and tabs.tabText(tabs.currentIndex()) == "Main"

    def _on_undo_shortcut(self):
        if self._on_main_tab():
            self._undo_last()

    def _on_rename_shortcut(self):
        """F2: rename in the File List View that has the keyboard focus."""
        if not self._on_main_tab():
            return
        focus = QApplication.focusWidget()
        for pane in (getattr(self, "left", None), getattr(self, "right", None)):
            tree = getattr(pane, "tree", None)
            if tree is not None and focus is not None and (focus is tree or tree.isAncestorOf(focus)):
                if pane.tree.selectedItems():
                    self.rename_selected(pane)
                return

    # ------------------------------------------------------------ undo

    def _undo_last(self):
        self._undo_entries(1)

    def _undo_entries(self, count: int):
        """Undo the `count` newest entries, newest first."""
        if getattr(self, "active_transfer_progress", None) is not None:
            QMessageBox.information(self, "Undo", "Wait for the running operation to finish (or cancel it) first.")
            return
        entries = self._undo_journal().entries()[::-1][:count]
        if not entries:
            self._update_undo_button()
            return
        if count > 1:
            answer = QMessageBox.question(
                self, "Undo",
                f"Undo the {len(entries)} newest actions, down to and including "
                f"\"{entries[-1].get('label', '?')}\"?")
            if answer != QMessageBox.Yes:
                return

        restored = []   # paths put back, to select afterwards
        problems = []
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            changed = self._undo_entries_run(entries, restored, problems)
        finally:
            QApplication.restoreOverrideCursor()
        self._update_undo_button()
        self._update_undo_settings_label()
        # Re-read the panes whenever anything changed on disk -- also when
        # nothing is left to select (an undone copy just goes away).
        if changed or restored:
            self._after_undo(restored)
        if problems:
            QMessageBox.warning(self, "Undo completed with problems",
                                "These items were left as they are:\n\n" + "\n".join(problems[:30])
                                + (f"\n... and {len(problems) - 30} more" if len(problems) > 30 else ""))

    def _undo_entries_run(self, entries, restored, problems) -> bool:
        """Undo `entries` in order; True if any of them was (partly) undone."""
        changed = False
        for entry in entries:
            done, entry_problems, paths = self._undo_one_entry(entry)
            restored.extend(paths)
            if done:
                changed = True
                problems.extend(entry_problems)
                self._undo_journal().remove(entry)
                continue
            # Nothing of this entry could be undone: keep it unless the
            # user says it can go, and stop (older entries may depend on it).
            QApplication.restoreOverrideCursor()
            answer = QMessageBox.question(
                self, "Undo",
                f"Nothing of \"{entry.get('label', '?')}\" could be undone:\n\n"
                + "\n".join(entry_problems[:10])
                + "\n\nRemove it from the undo history?")
            QApplication.setOverrideCursor(Qt.WaitCursor)
            if answer == QMessageBox.Yes:
                self._undo_journal().remove(entry)
            break
        return changed

    def _undo_one_entry(self, entry: dict):
        """(done, problems, restored paths) for one entry. `done`: some of
        it was undone (or was already as before), so the entry can go."""
        whole = self._UNDO_ENTRY_HANDLERS.get(entry.get("op"))
        if whole is not None:
            return whole(self, entry)
        handler = self._UNDO_HANDLERS.get(entry.get("op"))
        if handler is None:
            return False, [f"Unknown kind of action: {entry.get('op')!r}"], []
        done = False
        problems = []
        restored = []
        for action in reversed(entry.get("actions") or []):
            status, path, problem = handler(self, action)
            if status in ("done", "already"):
                done = True
            if status == "done" and path:
                restored.append(path)
            if problem:
                problems.append(problem)
        return done, problems, restored

    @staticmethod
    def _rename_undo_check(action: dict):
        """Can this renamed item get its old name back? (status, problem):
        "ok", "already" (it has it already) or "failed"."""
        old, new = action.get("old"), action.get("new")
        if not old or not new:
            return "failed", "A damaged undo entry (no names)."
        if not os.path.lexists(new):
            if os.path.lexists(old):
                return "already", None  # renamed back already
            return "failed", f"{new}: no longer there (moved or deleted since)."
        if "size" in action:
            try:
                st = os.lstat(new)
            except OSError as e:
                return "failed", f"{new}: {e}"
            if st.st_size != action["size"] or st.st_mtime_ns != action.get("mtime_ns"):
                return "failed", f"{new}: changed since it was renamed, so it kept its new name."
        return "ok", None

    def _undo_rename_action(self, action: dict):
        """Rename `new` back to `old`. ("done" | "already" | "failed",
        restored path, problem text)."""
        status, problem = self._rename_undo_check(action)
        if status != "ok":
            return status, None, problem
        old, new = action["old"], action["new"]
        same_item = os.path.normcase(os.path.abspath(old)) == os.path.normcase(os.path.abspath(new))
        if not same_item and os.path.lexists(old):
            try:
                same_item = os.path.samefile(old, new)  # a case-only rename
            except OSError:
                same_item = False
            if not same_item:
                return "failed", None, f"{old}: that name is taken again, so {os.path.basename(new)} kept its name."
        try:
            os.rename(new, old)
        except OSError as e:
            return "failed", None, f"{new}: {e}"
        self._cache_path_renamed(new, old)
        return "done", old, None

    def _undo_batch_rename(self, entry: dict):
        """A batch rename is undone as one batch (see batch_rename.execute),
        so swapped names swap back. Folders first, then what was inside
        them (recorded under the folders' old names)."""
        problems, items, already = [], [], False
        for action in entry.get("actions") or []:
            status, problem = self._rename_undo_check(action)
            if status == "already":
                already = True
            elif status == "failed":
                problems.append(problem)
            else:
                items.append(batch_rename.Item(action["new"], os.path.isdir(action["new"]),
                                               new_name=os.path.basename(action["old"])))
        plan = batch_rename.Plan(items)
        # Names taken by something not being renamed back are skipped.
        moving = {os.path.normcase(os.path.normpath(it.path)) for it in items}
        for it in items:
            target = os.path.normcase(os.path.normpath(it.new_path))
            if os.path.lexists(it.new_path) and target not in moving and not self._same_file(it.path, it.new_path):
                it.problem = "taken"
                problems.append(f"{it.new_path}: that name is taken again, so {os.path.basename(it.path)} kept its name.")
        done, errors = batch_rename.execute(plan, on_renamed=self._cache_path_renamed, deepest_first=False)
        problems.extend(errors)
        return bool(done) or already, problems, [new for _old, new in done]

    def _undo_transfer(self, entry: dict):
        """Copy / Move / Paste / drops / Paste Folders / New Folder:
        removed source folders come back, moved items move back, new
        copies go to the trash (a wholly new folder in one go), and the
        folders the operation made are removed once empty. Anything
        changed since is left alone and reported."""
        actions = entry.get("actions") or []
        problems, restored = [], []
        done = False
        copies, mkdirs = [], []
        moved_back = []
        # What the operation acted on: after a move, these are selected
        # again once back (not the files inside them).
        tops = [a["path"] for a in actions if a.get("k") == "top" and a.get("move")]
        for a in reversed(actions):
            k = a.get("k")
            if k == "rmdir_src":
                try:
                    os.makedirs(a["path"], exist_ok=True)
                except OSError as e:
                    problems.append(f"{a['path']}: {e}")
            elif k == "move":
                src, dest = a["src"], a["dest"]
                if not os.path.lexists(dest):
                    if os.path.lexists(src):
                        done = True  # moved back already
                    else:
                        problems.append(f"{dest}: no longer there (moved or deleted since).")
                    continue
                if not self._stamp_matches(dest, a):
                    problems.append(f"{dest}: changed since it was moved, so it was left there.")
                    continue
                if os.path.lexists(src):
                    problems.append(f"{src}: that name is taken again, so {dest} was left there.")
                    continue
                try:
                    os.makedirs(os.path.dirname(src), exist_ok=True)
                    shutil.move(dest, src)
                except OSError as e:
                    problems.append(f"{dest}: {e}")
                    continue
                moved_back.append((dest, src))
                restored.append(src)
                done = True
            elif k == "copy":
                copies.append(a)
            elif k == "mkdir":
                mkdirs.append(a["path"])
            elif k == "overwrite":
                problems.append(f"{a['dest']}: replaced an older item, which can't be brought back yet, "
                                "so the new one was left there.")
        if moved_back:
            self._cache_files_moved(moved_back)

        # New copies: to the trash, if unchanged.
        if copies and not SEND2TRASH_AVAILABLE:
            problems.append("The 'send2trash' package is not installed, so the copies were left where they are.")
            copies = []
        valid = set()
        for a in copies:
            dest = a["dest"]
            if not os.path.lexists(dest):
                done = True  # gone already
            elif self._stamp_matches(dest, a):
                valid.add(os.path.normpath(dest))
            else:
                problems.append(f"{dest}: changed since it was copied, so it was kept.")
        created = {os.path.normpath(d) for d in mkdirs if os.path.isdir(d)}
        # A new folder holding nothing but this operation's own unchanged
        # copies (and folders) goes to the trash whole.
        for top in sorted(created, key=len):
            if os.path.dirname(top) in created or top not in created:
                continue
            inside_files, inside_dirs, extra = set(), set(), False
            for root, dirnames, filenames in os.walk(top):
                for name in dirnames:
                    inside_dirs.add(os.path.join(root, name))
                for name in filenames:
                    inside_files.add(os.path.join(root, name))
            extra = not inside_files <= valid or not inside_dirs <= created
            if extra or not inside_files:
                continue
            try:
                send2trash(top)
            except Exception as e:  # noqa: BLE001 -- send2trash raises various
                problems.append(f"{top}: {e}")
                continue
            self._cache_path_deleted(top)
            valid -= inside_files
            created -= inside_dirs | {top}
            done = True
        for dest in sorted(valid):
            try:
                send2trash(dest)
                self._cache_path_deleted(dest)
                done = True
            except Exception as e:  # noqa: BLE001
                problems.append(f"{dest}: {e}")
        # The folders it made: removed once empty (deepest first).
        for d in sorted(created, key=len, reverse=True):
            try:
                os.rmdir(d)
                done = True
            except OSError:
                if os.path.isdir(d):
                    problems.append(f"{d}: a folder it created is not empty now, so it was kept.")
        if not actions:
            done = True
        if tops:
            restored = [t for t in tops if os.path.lexists(t)]
        return done or not problems, problems, restored

    def _undo_delete(self, entry: dict):
        """Delete: each item back from the trash to where it was."""
        problems, restored = [], []
        for a in entry.get("actions") or []:
            why = trash_restore.restore(a["path"], a["data"], a["info"])
            if why is None:
                restored.append(a["path"])
            elif os.path.lexists(a["path"]) and not os.path.lexists(a["data"]):
                pass  # restored already
            else:
                problems.append(f"{a['path']}: {why}")
        return bool(restored) or not problems, problems, restored

    @staticmethod
    def _same_file(a, b) -> bool:
        try:
            return os.path.samefile(a, b)
        except OSError:
            return False

    # Ops undone one action at a time, newest first...
    _UNDO_HANDLERS = {
        "rename": _undo_rename_action,
    }
    # ...and ops undone as a whole: handler(self, entry) -> (done, problems,
    # restored paths).
    _UNDO_ENTRY_HANDLERS = {
        "batch_rename": _undo_batch_rename,
        "transfer": _undo_transfer,
        "delete": _undo_delete,
    }

    def _pane_for_path(self, path: str):
        """The pane whose loaded folder holds `path` (the deeper root if
        both do), or None."""
        best, best_len = None, -1
        for pane in (getattr(self, "left", None), getattr(self, "right", None)):
            if pane is None or getattr(pane, "snapshot_file", None):
                continue
            root = pane.entry.text()
            if not root:
                continue
            root = os.path.normpath(root)
            norm = os.path.normpath(path)
            if (norm == root or norm.startswith(root.rstrip(os.sep) + os.sep)) and len(root) > best_len:
                best, best_len = pane, len(root)
        return best

    def _after_undo(self, restored):
        """Re-read the panes and select what was put back."""
        by_pane = {}
        for path in restored:
            pane = self._pane_for_path(path)
            if pane is not None:
                by_pane.setdefault(id(pane), (pane, []))[1].append(path)
        if getattr(self, "_cut_source_pane", None) is not None:
            self._clear_cut_marks()
        first = next(iter(by_pane.values()), (None, None))[0]
        self.update_listings(initiating_pane=first)
        if not by_pane:
            return
        # Only the items themselves: a restored folder is neither opened
        # nor has its contents selected; its parents open only with Expand
        # To Selection on.
        expand = self._expand_folders_matching_selection_enabled()
        for pane, paths in by_pane.values():
            pane.tree.clearSelection()
            self._select_paths_in_tree(pane.tree, self._dedupe_nested_paths(paths), auto_expand=expand,
                                       select_subtree=False, expand_matched_dirs=False)
