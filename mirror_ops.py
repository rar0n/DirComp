"""
MirrorOpsMixin: file operations on both panes with Synchronize Views on
(Compare Folders mode, 2026-12-23). What is done to an item in one pane is
also done to its counterpart in the other: the item at the same relative path
under that pane's own folder, if there is one and it is not hidden there.

  Delete               both, after a warning that says so (_confirm_mirror_delete)
  Rename, New Folder   both (TransferMixin.rename_selected / create_new_folder)
  Batch rename, Dates  both, an option in their dialogs (on by default then)
  Paste, drops         copying or moving items to another folder within one pane
                       (_mirror_for_transfer)
  Paste Folders        within one pane, likewise

Copying or moving from one pane to the other is not mirrored: it already
involves both. Neither is pasting something from elsewhere.

Always by relative path, also when the comparison itself matches files some
other way (by content, or without extension): several files could match then,
and a selection can be undone with a click but a Delete can't.
"""

import os

from PySide6.QtWidgets import QMessageBox


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def _inside(path: str, folder: str) -> bool:
    path, folder = _norm(path), _norm(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


class MirrorOpsMixin:

    def _mirror_roots(self, pane):
        """(other pane, this pane's folder, the other's folder) when what is
        done in `pane` is to be done in the other pane too, else None."""
        if not self._dual_pane_enabled or not self._synchronize_views_enabled():
            return None
        other = self.right if pane is self.left else self.left
        if getattr(pane, "snapshot_file", None) or getattr(other, "snapshot_file", None):
            return None
        root, other_root = pane.entry.text(), other.entry.text()
        if not (root and other_root and os.path.isdir(root) and os.path.isdir(other_root)):
            return None
        # The same folder twice, or one inside the other: an item could be
        # its own counterpart's container.
        if _inside(root, other_root) or _inside(other_root, root):
            return None
        return other, root, other_root

    def _mirror_pairs(self, other, paths, root, other_root) -> list:
        """[(path, its counterpart in the `other` pane)] for those of `paths`
        that have one of the same kind (file / folder) there."""
        hidden = self._pane_hidden_paths(other)
        pairs = []
        for path in paths:
            if not _inside(path, root) or _norm(path) == _norm(root):
                continue
            match = os.path.normpath(os.path.join(other_root, os.path.relpath(path, root)))
            if not os.path.lexists(match) or os.path.isdir(match) != os.path.isdir(path):
                continue
            if hidden and not hidden.keeps(match):
                continue
            pairs.append((path, match))
        return pairs

    # ------------------------------------------------------------- Delete

    def _confirm_mirror_delete(self, pane, paths, where: str):
        """Asks before a Delete that takes the counterparts along. Returns
        the counterparts to delete too ([] = this pane only), None if
        cancelled, or False if there is nothing to ask about."""
        roots = self._mirror_roots(pane)
        pairs = self._mirror_pairs(roots[0], paths, roots[1], roots[2]) if roots else []
        if not pairs:
            return False
        other = roots[0]
        side, other_side = ("left", "right") if pane is self.left else ("right", "left")

        def items(n):
            return f"{n} item{'' if n == 1 else 's'}"

        text = ("Synchronize Views is on: the copies in BOTH panes will be deleted.\n\n"
                f"{side.capitalize()} pane: {items(len(paths))}\n"
                f"{other_side.capitalize()} pane: {items(len(pairs))} (same place, same name)")
        only_there, differ = self._mirror_differences(pane, other, pairs)
        notes = []
        if differ:
            notes.append(f"{differ} file{' differs' if differ == 1 else 's differ'} in size or date "
                         "between the panes.")
        if only_there:
            notes.append(f"{only_there} file{' exists' if only_there == 1 else 's exist'} only in the "
                         f"{other_side} pane's folders, and will be deleted with them.")
        if notes:
            text += "\n\nNote: " + "\n".join(notes)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Delete in both panes")
        box.setText(text)
        box.setInformativeText(f"Deleted items go to {where}.")
        both_btn = box.addButton("Delete in both panes", QMessageBox.DestructiveRole)
        one_btn = box.addButton(f"Only in the {side} pane", QMessageBox.AcceptRole)
        cancel_btn = box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(cancel_btn)
        box.setEscapeButton(cancel_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked is both_btn:
            return [match for _path, match in pairs]
        return [] if clicked is one_btn else None

    def _mirror_differences(self, pane, other, pairs) -> tuple:
        """(files found only in the other pane's folders, files whose size
        or modified time differ), from the panes' snapshots."""
        only_there = differ = 0
        stack = [(self._snapshot_lookup(path, pane), self._snapshot_lookup(match, other))
                 for path, match in pairs]
        while stack:
            mine, theirs = stack.pop()
            if theirs is None:
                continue
            if not theirs["is_dir"]:
                if mine is None or mine["is_dir"]:
                    only_there += 1
                elif (mine["size"] != theirs["size"]
                        or int(mine["mtime"] or 0) != int(theirs["mtime"] or 0)):
                    differ += 1
                continue
            children = (mine["children"] or {}) if mine is not None and mine["is_dir"] else {}
            by_name = {os.path.normcase(c["name"]): c for c in children.values()}
            for child in (theirs["children"] or {}).values():
                stack.append((by_name.get(os.path.normcase(child["name"])), child))
        return only_there, differ

    # ----------------------------------------------- Paste, drops, Paste Folders

    def _note_clipboard_source(self, pane, paths):
        """Copy / Cut in `pane`: remembers both panes' folders at that time,
        as they may be somewhere else by the time of the Paste."""
        roots = self._mirror_roots(pane)
        self._clipboard_mirror = (set(map(_norm, paths)), pane, roots[1], roots[2]) if roots else None

    def _clipboard_mirror_roots(self, pane, paths):
        """(folder, other pane's folder) the clipboard's `paths` were copied
        from, if that was in `pane` itself with a counterpart to follow."""
        noted = getattr(self, "_clipboard_mirror", None)
        if noted is None or noted[1] is not pane or not set(map(_norm, paths)) <= noted[0]:
            return None
        return noted[2], noted[3]

    def _mirror_for_transfer(self, pane, paths, source_roots):
        """For copying / moving `paths` within `pane`: (counterparts by
        path, function giving a target folder's counterpart), or None when
        only `pane` is concerned. `source_roots`: both panes' folders that
        `paths` are relative to. To be called before anything is moved."""
        roots = self._mirror_roots(pane)
        if roots is None or source_roots is None:
            return None
        other, root, other_root = roots
        source_root, other_source_root = source_roots
        # The panes must still be at the same place relative to each other
        # as when the items were copied (not e.g. one of them elsewhere).
        try:
            if os.path.relpath(root, source_root) != os.path.relpath(other_root, other_source_root):
                return None
        except ValueError:
            return None  # different drives
        pairs = dict(self._mirror_pairs(other, self._dedupe_nested_paths(list(paths)),
                                        source_root, other_source_root))

        def target_for(folder):
            if not _inside(folder, root):
                return None
            return os.path.normpath(os.path.join(other_root, os.path.relpath(folder, root)))
        return pairs, target_for
