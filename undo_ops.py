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
are kept; 0 = Undo off), "Undo mode" (Full: overwritten items are kept in
each drive's undo folder, see undo_folders; Partial: they aren't; Off),
the undo folder name, "Max size per drive", "Max age" and "Clear undo
history" (entries and undo folders). At startup the history is checked
against the undo folders (_undo_startup_check).
"""

from __future__ import annotations

import os
import shutil
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox

import date_change
import batch_rename
import trash_restore
from trash_compat import send2trash, SEND2TRASH_AVAILABLE
import undo_folders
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

    # Settings tab -> Undo -> "Undo mode".
    UNDO_FULL, UNDO_PARTIAL, UNDO_OFF = 0, 1, 2

    def _undo_mode(self) -> int:
        return int(getattr(self, "_undo_mode_value", self.UNDO_FULL))

    def _undo_folder_name(self) -> str:
        name = (getattr(self, "_undo_folder_name_value", "") or "").strip()
        return name if name and os.sep not in name and "/" not in name else undo_folders.DEFAULT_FOLDER_NAME

    def _undo_record(self, op: str, label: str, actions: list, backup_dirs=None, extra=None):
        """Called by a file operation once it is done: remember how to
        undo it. Does nothing with Undo off (Undo mode Off or Undo levels
        0) -- then the backups made for it go at once."""
        if self._undo_mode() == self.UNDO_OFF or self._undo_levels_value() <= 0:
            for d in backup_dirs or []:
                shutil.rmtree(d, ignore_errors=True)
            return
        self._undo_journal().add(op, label, actions, self._undo_levels_value(), backup_dirs, extra)
        self._undo_trim_limits()
        self._update_undo_button()
        self._update_undo_settings_label()

    def _undo_trim_limits(self):
        """Settings -> Undo: entries older than "Max age" days go, and the
        oldest entries holding backups on a drive go while that drive's
        undo folder holds more than "Max size per drive" (0 = no limit)."""
        journal = self._undo_journal()
        days = int(getattr(self, "_undo_max_days", 0) or 0)
        limit_gb = float(getattr(self, "_undo_max_gb", 0) or 0)
        entries = journal.entries()
        if days > 0:
            cutoff = time.time() - days * 86400
            for entry in [e for e in entries if (e.get("time") or 0) < cutoff]:
                journal.remove(entry)
                entries.remove(entry)
        if limit_gb > 0:
            limit = limit_gb * 1e9
            totals = {}
            for entry in entries:
                for undo_dir, size in (entry.get("bytes_by_undo_dir") or {}).items():
                    totals[undo_dir] = totals.get(undo_dir, 0) + size
            for entry in list(entries):  # oldest first
                over = [d for d, size in (entry.get("bytes_by_undo_dir") or {}).items()
                        if totals.get(d, 0) > limit]
                if not over:
                    continue
                for undo_dir, size in (entry.get("bytes_by_undo_dir") or {}).items():
                    totals[undo_dir] -= size
                journal.remove(entry)

    def _undo_backup(self, path: str) -> "dict | None":
        """An operation is about to overwrite `path`: with Undo mode Full,
        move it into its drive's undo folder first. {"backup": where} or
        None (Partial/Off, or no undo folder possible on that drive --
        the caller then goes on as without undo), or {"not_kept": True}
        (an external drive set to "Not kept": just overwrite it)."""
        stash = self.__dict__.get("_undo_stash")
        if stash is None:
            return None
        saved = stash.stash(path)
        if saved is not None and saved.get("skip"):
            return {"not_kept": True}  # an external drive set to "Not kept"
        if saved is not None:
            self._cache_path_deleted(path)
            return {"backup": saved["stash"]}
        # No undo folder possible on that drive: the trash instead, noting
        # where it went so Undo can take it back from there.
        if not SEND2TRASH_AVAILABLE or not trash_restore.SUPPORTED:
            return None
        watch = trash_restore.TrashWatch([path])
        try:
            send2trash(path)
        except Exception:  # noqa: BLE001 -- send2trash raises various
            return None
        self._cache_path_deleted(path)
        hit = watch.new_entries().get(os.path.normcase(os.path.normpath(os.path.abspath(path))))
        # Trashed either way: an empty "backup_trash" still tells the
        # caller not to remove it again.
        return {"backup_trash": hit[0], "backup_info": hit[1]} if hit else {"backup_trash": ""}

    # -------------------------------------------- recording file operations

    def _undo_recording(self) -> bool:
        return self._undo_mode() != self.UNDO_OFF and self._undo_levels_value() > 0

    def _undo_capture_begin(self):
        """Start collecting the actions of one operation (a Paste, Move,
        ...); _undo_capture_commit makes them one undo entry. With Undo
        mode Full, overwritten items go to the undo folders meanwhile."""
        self.__dict__["_undo_capture"] = []
        recording = self._undo_mode() != self.UNDO_OFF and self._undo_levels_value() > 0
        self.__dict__["_undo_stash"] = (
            undo_folders.UndoStash(time.time_ns(), self._undo_folder_name(),
                                   int(getattr(self, "_undo_external_mode", 0)))
            if recording and self._undo_mode() == self.UNDO_FULL else None)

    def _undo_capture_add(self, action: dict):
        capture = self.__dict__.get("_undo_capture")
        if capture is not None:
            capture.append(action)

    def _undo_capture_commit(self, label: str, op: str = "transfer"):
        actions = self.__dict__.pop("_undo_capture", None)
        stash = self.__dict__.pop("_undo_stash", None)
        dirs = stash.session_dirs if stash is not None else []
        if actions:
            extra = {"bytes_by_undo_dir": stash.bytes_by_undo_dir} if stash is not None else None
            self._undo_record(op, label, actions, backup_dirs=dirs, extra=extra)
        else:
            for d in dirs:
                shutil.rmtree(d, ignore_errors=True)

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
        """Same size, and the same modification time give or take 2 s:
        drives like FAT/exFAT and NTFS through FUSE store times coarser
        than they first report, so an untouched file can later read a
        slightly different time."""
        if "size" not in action:
            return True
        try:
            st = os.lstat(path)
        except OSError:
            return False
        return (st.st_size == action["size"]
                and abs(st.st_mtime_ns - (action.get("mtime_ns") or 0)) <= 2_000_000_000)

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
            newest = (self._undo_journal().newest()
                      if self._undo_levels_value() > 0 and self._undo_mode() != self.UNDO_OFF else None)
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

    def _known_undo_dirs(self) -> "set[str]":
        """Every drive's undo folder DirComp knows of: those the history
        uses, and those of the drives the panes show."""
        dirs = set()
        for entry in self._undo_journal().entries():
            for d in entry.get("backup_dirs") or []:
                dirs.add(os.path.normpath(os.path.dirname(d)))
        for pane in (getattr(self, "left", None), getattr(self, "right", None)):
            root = pane.entry.text() if pane is not None else ""
            if root and os.path.isdir(root):
                for d in undo_folders.undo_dir_candidates(root, self._undo_folder_name()):
                    dirs.add(os.path.normpath(d))
        return dirs

    def _on_clear_undo_history(self):
        n = self._undo_journal().count()
        undo_dirs = {d for d in self._known_undo_dirs() if os.path.isdir(d)}
        if not n and not undo_dirs:
            return
        answer = QMessageBox.question(
            self, "Clear undo history",
            f"Forget all {n} undo entr{'y' if n == 1 else 'ies'} and delete the undo folders "
            "(with the overwritten items kept there)? This can't be undone.")
        if answer == QMessageBox.Yes:
            self._undo_journal().clear()
            for d in undo_dirs:
                undo_folders.remove_session_dirs_in(d)
            self._update_undo_button()
            self._update_undo_settings_label()

    def _on_undo_mode_changed(self, index):
        self._undo_mode_value = int(index)
        self._update_undo_button()

    def _on_undo_limits_changed(self, _value=None):
        spin_gb = getattr(self, "undo_max_gb_spin", None)
        spin_days = getattr(self, "undo_max_days_spin", None)
        if spin_gb is not None:
            self._undo_max_gb = spin_gb.value()
        if spin_days is not None:
            self._undo_max_days = spin_days.value()
        self._undo_trim_limits()
        self._update_undo_button()
        self._update_undo_settings_label()

    def _undo_startup_check(self):
        """Once, after startup: the history against the undo folders.
        - An entry whose kept items' folder is gone (deleted by hand)
          while its drive is there is marked "(partial)": Undo still does
          the rest and lists what it can't. A drive that isn't there now
          (unplugged) is skipped, not counted as missing.
        - Operation folders in an undo folder that no entry refers to
          are deleted (left over, e.g. after the history was deleted)."""
        journal = self._undo_journal()
        referenced = set()
        for entry in journal.entries():
            missing = False
            for d in entry.get("backup_dirs") or []:
                d = os.path.normpath(d)
                referenced.add(d)
                undo_dir = os.path.dirname(d)
                drive_there = os.path.isdir(os.path.dirname(undo_dir))
                if drive_there and not os.path.isdir(d):
                    missing = True
            if missing and not entry.get("partial"):
                entry["partial"] = True
                entry["label"] = f"{entry.get('label', '?')} (partial: kept items deleted)"
                journal.update(entry)
        for undo_dir in self._known_undo_dirs():
            if os.path.isdir(undo_dir):
                undo_folders.remove_session_dirs_in(undo_dir, keep=referenced)
        self._update_undo_button()
        self._update_undo_settings_label()

    def _update_undo_settings_label(self):
        label = getattr(self, "undo_history_count_label", None)
        if label is not None:
            try:
                entries = self._undo_journal().entries()
                n = len(entries)
                kept = sum(sum((e.get("bytes_by_undo_dir") or {}).values()) for e in entries)
                # Deleted items wait in the trash (emptying it ends their
                # undo); their sizes were noted when they were deleted.
                trashed = sum(a.get("size") or 0 for e in entries if e.get("op") == "delete"
                              for a in (e.get("actions") or []) if a.get("k") != "stash")

                def size(b):
                    return (f"{b / 1e9:.2f} GB" if b >= 1e8 else f"{b / 1e6:.1f} MB"
                            if b >= 1e5 else f"{max(1, round(b / 1e3))} kB")
                text = f"{n} entr{'y' if n == 1 else 'ies'} kept"
                if kept:
                    text += f", {size(kept)} in undo folders"
                if trashed:
                    text += f", {size(trashed)} in the trash"
                label.setText(text)
                label.setToolTip("Undo history: deleted items wait in the trash, so emptying the trash "
                                 "ends their undo; overwritten items are kept in the undo folders.")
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
        # The history against the undo folders, once the window is up.
        QTimer.singleShot(3000, self._undo_startup_check)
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
            self._undo_problems_box(
                "Undo completed with problems",
                f"Undo is done, but {len(problems)} item{' was' if len(problems) == 1 else 's were'} "
                "left as they are.", problems).exec()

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
            box = self._undo_problems_box(
                "Undo", f"Nothing of \"{entry.get('label', '?')}\" could be undone.\n\n"
                "Remove it from the undo history?", entry_problems, question=True)
            answer = box.exec()
            QApplication.setOverrideCursor(Qt.WaitCursor)
            if answer == QMessageBox.Yes:
                self._undo_journal().remove(entry)
            break
        return changed

    def _undo_problems_box(self, title: str, text: str, problems, question: bool = False) -> QMessageBox:
        """A compact box: the summary and the first few items; "Show
        Details..." reveals the whole list (like the Sync overview)."""
        box = QMessageBox(QMessageBox.Question if question else QMessageBox.Warning, title, text, parent=self)
        shown = problems[:3]
        more = len(problems) - len(shown)
        box.setInformativeText("\n".join(shown) + (f"\n... and {more} more" if more > 0 else ""))
        if more > 0:
            box.setDetailedText("\n".join(problems))
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No if question else QMessageBox.Ok)
        return box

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
            if not UndoOpsMixin._stamp_matches(new, action):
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

    def _undo_dates_action(self, action: dict):
        """Change dates: put the old dates back, unless the item was
        modified since (then it keeps its dates)."""
        path = action.get("path")
        old, new = action.get("old") or {}, action.get("new") or {}
        if not path or not old:
            return "failed", None, "A damaged undo entry (no dates)."
        try:
            now = date_change.read_dates(path)
        except OSError:
            return "failed", None, f"{path}: no longer there (moved or deleted since)."
        tol = 2 * date_change.NS  # FAT keeps 2-second dates
        if all(now.get(f) is not None and abs(now[f] - ns) <= tol for f, ns in old.items()
               if f != date_change.FIELD_ACCESSED and ns is not None) and date_change.FIELD_MODIFIED in old:
            return "already", None, None
        m_new = new.get(date_change.FIELD_MODIFIED)
        if m_new is not None and abs(now[date_change.FIELD_MODIFIED] - m_new) > tol:
            return "failed", None, f"{path}: modified since its dates were changed, so it kept its dates."
        try:
            date_change.set_dates(path, {f: ns for f, ns in old.items() if ns is not None})
        except OSError as e:
            return "failed", None, f"{path}: {e.strerror or e}"
        return "done", path, None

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
                dest, src = a["dest"], a.get("src")
                kept_at = a.get("backup") or a.get("backup_trash")
                if not kept_at:
                    problems.append(f"{dest}: replaced an older item that wasn't kept (Undo mode Partial, "
                                    "or overwriting without undo), so the new one was left there.")
                    continue
                if not os.path.lexists(kept_at):
                    problems.append(f"{dest}: its older version is no longer kept (undo folder or trash), so the "
                                    "new one was left there.")
                    continue
                if not os.path.lexists(dest) or not self._stamp_matches(dest, a):
                    problems.append(f"{dest}: changed since, so it was left there (its older version is "
                                    f"still in {a['backup']}).")
                    continue
                if a.get("move"):
                    if not src or os.path.lexists(src):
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
                else:
                    try:
                        if SEND2TRASH_AVAILABLE:
                            send2trash(dest)
                        else:
                            os.remove(dest)  # a copy of a file that still exists
                    except Exception as e:  # noqa: BLE001 -- send2trash raises various
                        problems.append(f"{dest}: {e}")
                        continue
                    self._cache_path_deleted(dest)
                if a.get("backup"):
                    why = undo_folders.restore_stashed(a["backup"], dest)
                else:
                    why = trash_restore.restore(dest, a["backup_trash"], a.get("backup_info", ""))
                if why:
                    problems.append(f"{dest}: the older version couldn't be put back -- {why}.")
                else:
                    restored.append(dest)
                done = True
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
        """Delete: each item back from the trash (or, for a path too long
        for the Windows Recycle Bin, from the undo folder) to where it was."""
        problems, restored = [], []
        for a in entry.get("actions") or []:
            if a.get("k") == "stash":
                why = undo_folders.restore_stashed(a["backup"], a["path"])
                if why is None:
                    restored.append(a["path"])
                    continue
                if os.path.lexists(a["path"]) and not os.path.lexists(a["backup"]):
                    continue  # restored already
                problems.append(f"{a['path']}: {why}")
                continue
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
        "dates": _undo_dates_action,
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
