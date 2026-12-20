"""
DateOpsMixin: Change dates -- the File Op group's Dates button and the
right-click menu's File operations... > Change dates. Opens
ChangeDatesDialog (date_change_dialog.py) for the selected items; the
rules and the work are in date_change.py. One undo entry ("dates") per
change; UndoOpsMixin._undo_dates_action puts the old dates back.
"""

from __future__ import annotations

import os
import time

from PySide6.QtWidgets import QDialog, QMessageBox

import date_change as dc
from constants import IS_DIR_ROLE, PATH_ROLE
from date_change_dialog import KIND_BOTH, ChangeDatesDialog
from panes import DirectoryPane


class DateOpsMixin:

    def change_dates(self, pane: DirectoryPane):
        if self._snapshot_blocks(pane, what="Change dates"):
            return
        entries = {}
        for it in pane.tree.selectedItems():
            path = it.data(0, PATH_ROLE)
            if path and path not in entries:
                entries[path] = bool(it.data(0, IS_DIR_ROLE))
        if not entries:
            QMessageBox.information(self, "Change dates", "Select the items whose dates to change first.")
            return
        # File List View order, top to bottom.
        order = {}
        for path, _d in self._rename_candidates(pane):
            order.setdefault(path, len(order))
        candidates = sorted(entries.items(), key=lambda pd: (order.get(pd[0], len(order)), pd[0]))

        other_pane = self.right if pane is self.left else self.left
        base_dir = pane.entry.text()
        other_base = other_pane.entry.text()
        other_ok = (self._dual_pane_enabled and bool(other_base)
                    and os.path.isdir(other_base) and not getattr(other_pane, "snapshot_file", None)
                    and os.path.normpath(other_base) != os.path.normpath(base_dir))

        def counterpart(path):
            if not other_ok or not self._safe_rel_root([path], base_dir):
                return None
            other = os.path.join(other_base, os.path.relpath(path, base_dir))
            return other if os.path.lexists(other) else None

        def with_contents(items):
            """The items plus everything inside the folders among them."""
            out, seen = [], set()

            def add(p, d):
                key = os.path.normcase(os.path.normpath(p))
                if key not in seen:
                    seen.add(key)
                    out.append((p, d))
            for path, is_dir in items:
                add(path, is_dir)
                if is_dir and not os.path.islink(path):
                    for root, dirs, files in os.walk(path):
                        dirs.sort()
                        for name in dirs:
                            add(os.path.join(root, name), True)
                        for name in sorted(files):
                            add(os.path.join(root, name), False)
            return out

        def build_plan(rules, kinds, include_contents, also_other):
            items = with_contents(candidates) if include_contents else list(candidates)
            wanted = [(p, d) for p, d in items if kinds == KIND_BOTH or d == (kinds == 1)]
            entries_ = []
            for p, d in wanted:
                entries_.append((p, d, False))
                if also_other and other_ok:
                    other = counterpart(p)
                    if other is not None:
                        entries_.append((other, os.path.isdir(other), True))
            plan = dc.make_plan(entries_, rules, counterpart=counterpart)
            if also_other and other_ok and rules.mode in (dc.MODE_FIELD, dc.MODE_NAME):
                # A match gets the same new dates as its own item (Set to
                # and Shift by already work on it the same way).
                for i, it in enumerate(plan.items):
                    if not it.other_pane or i == 0 or it.problem:
                        continue
                    mine = plan.items[i - 1]
                    if mine.skipped or mine.problem:
                        it.new, it.skipped = {}, "its own item is skipped"
                        continue
                    it.skipped = ""
                    target = {f: mine.new.get(f, mine.old.get(f)) for f in rules.fields if f in dc.SETTABLE}
                    it.new = {f: ns for f, ns in target.items() if ns is not None and ns != it.old.get(f)}
            return plan, None

        def root_of(path):
            for root in (base_dir, other_base):
                if root and self._safe_rel_root([path], root):
                    return root
            return ""

        n_files = sum(1 for _p, d in candidates if not d)
        kinds = KIND_BOTH if 0 < n_files < len(candidates) else (0 if n_files else 1)
        # "Set to" starts at the first item's modified date.
        try:
            start_ns = dc.read_dates(candidates[0][0])[dc.FIELD_MODIFIED]
        except OSError:
            start_ns = time.time_ns()
        state = getattr(self, "_change_dates_state", None) or {}
        rules = state.get("rules")
        if rules is not None:
            rules.set_ns = start_ns
        dialog = ChangeDatesDialog(
            self, len(candidates), build_plan, rules=rules, kinds=kinds, start_ns=start_ns,
            other_pane_available=other_ok, also_other=self._synchronize_views_enabled(), root_of=root_of,
            include_contents=state.get("include_contents", False))
        accepted = dialog.exec() == QDialog.Accepted
        # Remembered for the next time (this session only).
        self._change_dates_state = {"rules": dialog.rules(), "include_contents": dialog.include_contents()}
        if not accepted:
            return
        done, errors = dc.execute(dialog.plan)
        if done:
            n = len(done)
            self._undo_record("dates", f"Change dates of {n} item{'s' if n != 1 else ''}",
                              [{"path": p, "old": old, "new": new} for p, old, new in done])
        self.update_listings(initiating_pane=pane)
        # Select what was selected (and changed) again.
        changed = {p for p, _o, _n in done}
        for p in (pane, other_pane):
            root = p.entry.text()
            mine = [path for path in changed if root and self._safe_rel_root([path], root)]
            if p is pane:
                mine = [path for path, _d in candidates if path in changed] or mine
            if mine:
                p.tree.clearSelection()
                self._select_paths_in_tree(p.tree, mine, auto_expand=self._expand_folders_matching_selection_enabled(),
                                           select_subtree=False, expand_matched_dirs=False)
        if errors:
            QMessageBox.warning(self, "Change dates completed with errors", "\n".join(errors[:30]))
