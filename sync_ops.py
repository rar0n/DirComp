"""
FolderSyncMixin: the Both Panes group's "Sync" button -- makes the two
panes' folders equal by copying, in both directions, whatever the other
side lacks or has an older version of (newest Modified date wins).

Nothing is ever deleted. A file that is overwritten is first moved to its
drive's undo folder (Undo mode Full, see UndoOpsMixin) or else sent to the
trash (send2trash, as Delete does); Undo reverts a whole Sync. Before anything happens a full overview is shown (see
_sync_confirm) with a warning, the number and size of the copies in each
direction, the files that will go to the trash, the conflicts that will be
skipped and -- while a File Filter is active -- how many items it leaves
out; Cancel is the default answer.

Rules (build_sync_plan, a plain function on two snapshot trees, no Qt):
 - Items are paired by relative path.
 - Only the Modified date decides which of two files is newer (whole
   seconds, like the comparison itself). Equal dates: nothing is copied --
   unless the sizes differ, which is reported as a conflict.
 - A file/folder name that is a file on one side and a folder on the other
   is a conflict; so is an unreadable folder. Conflicts are skipped.
 - A folder missing on one side is created there, with its contents.
 - An active File Filter limits what is copied to the files whose names
   pass it (existence on the other side is judged without the filter, so a
   filtered-out file is never mistaken for a missing one); folders
   that would only receive filtered-out files are not created.
 - Items hidden with "Hide selected" (HideOpsMixin) are left alone: a file is
   synced only if its path is shown in both panes -- where it exists, and,
   in the pane it doesn't exist in yet, where it would land (so nothing is
   copied over a hidden file or into a hidden folder). Hiding counts
   as an active filter for empty folders (none are created). Collapsed is
   not hidden: the contents of a collapsed, shown folder are synced. (What
   Sync copies lands only where it is shown, so it is shown afterwards.)
 - Both folders are scanned afresh when Sync is pressed, so the plan never
   rests on a stale listing.
"""

import os
import shutil

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QPushButton,
                               QStyle, QVBoxLayout)

from trash_compat import send2trash, SEND2TRASH_AVAILABLE
from transfer_ops import _CHUNK_MIN, _ITEM_UNITS, _TransferTally, _units

_LR, _RL = "lr", "rl"
_BANNER_RED = "#8B1A1A"  # the warning banners' background
_MAX_DETAIL_LINES = 400


def _ignored_item_count(root, keeps=None, node_passes=None) -> int:
    """Items under `root` (a snapshot tree) that Sync ignores because they
    are hidden: hidden with Hide selected (`keeps(path)` False -- the item
    and everything inside it), or files the File Filter (`node_passes`)
    leaves out. Collapsed folders are not hidden: their contents count as
    shown. The root itself is never counted."""
    if root is None or (keeps is None and node_passes is None):
        return 0
    count = 0
    stack = list((root.get("children") or {}).values())
    while stack:
        node = stack.pop()
        if keeps is not None and not keeps(node["full_path"]):
            inner = [node]
            while inner:
                n = inner.pop()
                count += 1
                inner.extend((n.get("children") or {}).values())
            continue
        if node["is_dir"]:
            stack.extend((node.get("children") or {}).values())
        elif node_passes is not None and not node_passes(node):
            count += 1
    return count


def _shown_nodes(root, keeps):
    """Every node under `root` that isn't hidden with Hide selected."""
    stack = list((root["children"] or {}).values())
    while stack:
        node = stack.pop()
        if keeps is None or keeps(node["full_path"]):
            yield node
            stack.extend((node["children"] or {}).values())


def build_sync_plan(left_root, right_root, node_passes=None, left_keeps=None, right_keeps=None):
    """Plan syncing two snapshot trees (see DiffEngineMixin._build_snapshot).
    `node_passes(file node) -> bool` is the File Filter (None = no filter).
    `left_keeps`/`right_keeps(path) -> bool`: is the path shown in that pane
    as far as Hide selected goes (None = nothing hidden there).

    Returns {"ops": [...], "mkdirs": [...], "conflicts": [...], "filtered": n}:
      ops       {"src", "dest", "size", "dest_size" (the file an update
                replaces; 0 for new), "kind": "new"|"update", "dir": "lr"|"rl"}
      mkdirs    (path, dir) -- empty folders to create (no filter only)
      conflicts (display path, reason)
      filtered  files that would have been copied but fail the File Filter
      hidden    files that would have been copied (or overwritten) but are
                hidden in a pane
      left_total/right_total  files in each folder within the File Filter's
                scope; left_only/right_only: those without a counterpart at
                the same relative path (see _sync_mismatch)"""
    plan = {"ops": [], "mkdirs": [], "conflicts": [], "filtered": 0, "hidden": 0,
            "left_total": 0, "right_total": 0, "left_only": 0, "right_only": 0}
    ops, conflicts = plan["ops"], plan["conflicts"]
    filter_active = node_passes is not None
    hiding_active = left_keeps is not None or right_keeps is not None

    def passes(node):
        return node_passes(node) if filter_active else True

    def shown(path, keeps):
        return keeps is None or keeps(path)

    def in_scope(src_path, dest_path, direction):
        """The item is shown in both panes (dest_path: where it lands)."""
        src_keeps, dest_keeps = (left_keeps, right_keeps) if direction == _LR else (right_keeps, left_keeps)
        return shown(src_path, src_keeps) and shown(dest_path, dest_keeps)

    def add_op(src_node, dest_path, kind, direction, scoped=True, dest_size=0):
        if not passes(src_node):
            plan["filtered"] += 1
            return
        if not scoped:
            plan["hidden"] += 1
            return
        ops.append({"src": src_node["full_path"], "dest": dest_path, "size": src_node["size"],
                    "dest_size": dest_size, "kind": kind, "dir": direction})

    def copy_missing(node, dest_path, direction):
        """`node` (a file or folder) has no counterpart: copy all of it."""
        stack = [(node, dest_path)]
        while stack:
            current, dest = stack.pop()
            scoped = in_scope(current["full_path"], dest, direction)
            if not current["is_dir"]:
                if passes(current) and scoped:
                    side = "left" if direction == _LR else "right"
                    plan[side + "_total"] += 1
                    plan[side + "_only"] += 1
                add_op(current, dest, "new", direction, scoped)
                continue
            if current.get("scan_failed") and scoped:
                conflicts.append((current["full_path"], "Unreadable folder"))
            if not filter_active and not hiding_active:
                plan["mkdirs"].append((dest, direction))
            for name, child in (current["children"] or {}).items():
                stack.append((child, os.path.join(dest, name)))

    if left_root is None or right_root is None:
        return plan
    stack = [(left_root, right_root)]
    while stack:
        left, right = stack.pop()
        if left.get("scan_failed") or right.get("scan_failed"):
            bad = left if left.get("scan_failed") else right
            conflicts.append((bad["full_path"], "Unreadable folder"))
            continue
        left_children, right_children = left["children"] or {}, right["children"] or {}
        for name in set(left_children) | set(right_children):
            l_node, r_node = left_children.get(name), right_children.get(name)
            if r_node is None:
                copy_missing(l_node, os.path.join(right["full_path"], name), _LR)
            elif l_node is None:
                copy_missing(r_node, os.path.join(left["full_path"], name), _RL)
            elif l_node["is_dir"] and r_node["is_dir"]:
                stack.append((l_node, r_node))
            elif l_node["is_dir"] != r_node["is_dir"]:
                if in_scope(l_node["full_path"], r_node["full_path"], _LR):
                    conflicts.append((l_node["full_path"], "A file on one side, a folder on the other"))
            else:
                scoped = in_scope(l_node["full_path"], r_node["full_path"], _LR)
                if (passes(l_node) or passes(r_node)) and scoped:
                    plan["left_total"] += 1
                    plan["right_total"] += 1
                l_time, r_time = int(l_node["mtime"]), int(r_node["mtime"])
                if l_time > r_time:
                    add_op(l_node, r_node["full_path"], "update", _LR, scoped, dest_size=r_node["size"])
                elif r_time > l_time:
                    add_op(r_node, l_node["full_path"], "update", _RL, scoped, dest_size=l_node["size"])
                elif l_node["size"] != r_node["size"] and scoped:
                    conflicts.append((l_node["full_path"], "Same date, different size"))
    return plan


def _plan_new_dirs(plan, direction) -> int:
    """How many folders executing `plan` creates on the side that receives
    `direction`'s copies (counting the missing parents of every copy)."""
    dirs = {path for path, d in plan["mkdirs"] if d == direction}
    for op in plan["ops"]:
        if op["dir"] != direction:
            continue
        parent = os.path.dirname(op["dest"])
        while parent and not os.path.isdir(parent) and parent not in dirs:
            dirs.add(parent)
            parent = os.path.dirname(parent)
    return len(dirs)


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


class FolderSyncMixin:
    # --------------------------------------------------------- Enabling

    def _sync_unavailable_reason(self) -> str:
        """Why Sync can't run right now ("" = it can)."""
        if self._explorer_mode:
            return "Sync needs two folders -- it is not available in 1-pane mode."
        if self._duplicate_mode_active():
            return "Sync needs two folders -- it is not available in Duplicate Finder mode."
        if not SEND2TRASH_AVAILABLE and not getattr(self, "_sync_overwrite", False):
            return ("Sync sends overwritten files to the trash, which needs the 'send2trash' "
                    "package (pip install send2trash) -- or turn on \"Overwrite files (no "
                    "undo)\" in Settings -> Sync Settings.")
        for pane in (self.left, self.right):
            if getattr(pane, "snapshot_file", None):
                return "Sync can't work on a loaded snapshot (.fss file)."
        left, right = self.left.entry.text().strip(), self.right.entry.text().strip()
        if not (left and right and os.path.isdir(left) and os.path.isdir(right)):
            return "Open a folder in each pane first."
        a, b = _norm(left), _norm(right)
        if a == b or a.startswith(b + os.sep) or b.startswith(a + os.sep):
            return "The two folders are the same, or one is inside the other."
        return ""

    def _update_sync_button_enabled(self, operation_enabled: bool = True):
        button = getattr(self, "sync_button", None)
        if button is None:
            return
        try:
            reason = self._sync_unavailable_reason() if operation_enabled else ""
            button.setEnabled(operation_enabled and not reason)
            button.setToolTip(self._SYNC_TOOLTIP + (f"\n\nUnavailable: {reason}" if reason else ""))
        except RuntimeError:
            pass  # replaced by a UI rebuild

    _SYNC_TOOLTIP = (
        "2-way Sync: copy missing and newer files both ways so the two folders become equal; nothing is deleted."
    )

    # ------------------------------------------------------------- Sync

    def _sync_panes(self):
        if getattr(self, "active_transfer_progress", None) is not None:
            return
        reason = self._sync_unavailable_reason()
        if reason:
            QMessageBox.warning(self, "Sync", reason)
            return
        left_dir, right_dir = self.left.entry.text().strip(), self.right.entry.text().strip()

        # Fresh scans of both folders (busy bar, Cancel works).
        progress = self._start_transfer_progress(label="Scanning...", pane=None)
        try:
            left_root, _ = self._build_snapshot(left_dir, progress)
            right_root, _ = self._build_snapshot(right_dir, progress) if not progress.cancelled else (None, None)
            if progress.cancelled or left_root is None or right_root is None:
                if not progress.cancelled:
                    QMessageBox.warning(self, "Sync", "A folder could not be read.")
                return
            name_filter = self._name_filter(hiding=False)
            unhashed = 0
            if name_filter.spec.uses_hash:
                self._prepare_hash_filter()
                for root, pane in ((left_root, self.left), (right_root, self.right)):
                    unhashed += self._unhashed_count(_shown_nodes(root, self._keep_predicate(pane)))
            plan = build_sync_plan(left_root, right_root, name_filter.node_passes if name_filter.active else None,
                                   self._keep_predicate(self.left), self._keep_predicate(self.right))
        finally:
            self._finish_transfer_progress()

        if unhashed:
            QMessageBox.warning(
                self, "Sync", f"The File Filter has a hash: term, and {unhashed} file"
                f"{'s are' if unhashed != 1 else ' is'} not hashed, so it can't tell which files to sync.\n\n"
                "Hash both panes first (Hash button), or clear the filter.")
            return
        if name_filter.spec.failed:
            QMessageBox.warning(self, "Sync", "The File Filter's RegEx takes too long on these names.")
            return
        if not self._sync_confirm(plan, left_dir, right_dir, name_filter, left_root, right_root):
            return
        self._sync_execute(plan)

    def _sync_mismatch(self, plan):
        """(left share, right share, warn) -- the share of each folder's
        files (within the File Filter's scope) that have no counterpart at
        the same path, and whether the "folders look unrelated" warning
        applies: both shares above the threshold setting, unless a side has
        fewer files than the small-folder limit. See the Settings tab's
        Sync Settings."""
        def share(only, total):
            return only / total if total else 0.0
        left = share(plan["left_only"], plan["left_total"])
        right = share(plan["right_only"], plan["right_total"])
        if not getattr(self, "_sync_warn_enabled", True):
            return left, right, False
        if getattr(self, "_sync_min_enabled", True):
            limit = getattr(self, "_sync_min_files", 10)
            if plan["left_total"] < limit or plan["right_total"] < limit:
                return left, right, False
        threshold = getattr(self, "_sync_warn_percent", 50) / 100.0
        return left, right, min(left, right) > threshold

    def _sync_totals(self, plan, direction):
        new = [op for op in plan["ops"] if op["dir"] == direction and op["kind"] == "new"]
        upd = [op for op in plan["ops"] if op["dir"] == direction and op["kind"] == "update"]
        return new, upd

    @staticmethod
    def _sync_space_needed(new, upd, overwrite: bool) -> int:
        """Bytes the receiving drive needs for one direction: every new
        file, plus for each newer file either its whole size (the old one
        goes to the trash, which stays on the same drive) or, overwriting,
        only the difference to the file it replaces (negative = frees)."""
        need = sum(op["size"] for op in new)
        if overwrite:
            need += sum(op["size"] - op.get("dest_size", 0) for op in upd)
        else:
            need += sum(op["size"] for op in upd)
        return need

    def _sync_confirm(self, plan, left_dir, right_dir, name_filter, left_root=None, right_root=None) -> bool:
        """The overview: True = Continue. Shows nothing to confirm (just a
        note) when there is nothing to copy. "Overwrite files (no undo)"
        can be switched in the dialog too (same setting as Settings -> Sync
        Settings); the space figures, the notes and whether Continue is
        allowed are worked out again when it is."""
        esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        no_ops = not plan["ops"] and not plan["mkdirs"]
        left_share, right_share, mismatch = self._sync_mismatch(plan)
        directions = []
        for direction, title, dest_dir, share, only, total, src_root, src_pane in (
                (_LR, "Left &rarr; Right", right_dir, left_share, plan["left_only"], plan["left_total"],
                 left_root, self.left),
                (_RL, "Right &larr; Left", left_dir, right_share, plan["right_only"], plan["right_total"],
                 right_root, self.right)):
            new, upd = self._sync_totals(plan, direction)
            try:
                free = shutil.disk_usage(dest_dir).free
            except OSError:
                free = None
            hidden = _ignored_item_count(src_root, self._keep_predicate(src_pane),
                                         name_filter.node_passes if name_filter.active else None)
            directions.append(dict(title=title, dest_dir=dest_dir, share=share, only=only, total=total,
                                   new=new, upd=upd, folders=_plan_new_dirs(plan, direction),
                                   free=free, hidden=hidden))
        updates = sum(1 for op in plan["ops"] if op["kind"] == "update")

        conflicts_html = ""
        if plan["conflicts"]:
            conflicts_html = (f"<p>{len(plan['conflicts'])} conflict{'' if len(plan['conflicts']) == 1 else 's'} "
                              "will be skipped (see Show Details).</p>")

        def build(overwrite: bool):
            """(html above the option, html below it, problems) for the
            current "Overwrite files" choice."""
            fmt = self.format_size
            problems, rows = [], []
            for d in directions:
                need = self._sync_space_needed(d["new"], d["upd"], overwrite)
                free = d["free"]
                short = free is not None and need > free
                need_text = fmt(need) if need >= 0 else f"\u2212{fmt(-need)} (frees)"
                rows.append({"title": d["title"], "ratio": f"{d['share']:.0%} ({d['only']} of {d['total']})",
                             "mismatch": mismatch, "new": len(d["new"]), "newer": len(d["upd"]),
                             "folders": d["folders"], "hidden": d["hidden"], "need": need_text,
                             "free": fmt(free) if free is not None else "unknown",
                             "free_known": free is not None, "short": short})
                if short:
                    problems.append(f"Not enough free space in {esc(d['dest_dir'])}: needs {fmt(need)}, "
                                    f"{fmt(free)} free."
                                    + ("" if overwrite else " (Overwriting files instead of sending "
                                       "them to the trash may need less.)"))
            top = [self._sync_banner("WARNING: this changes files in BOTH folders.<br>"
                                     "Check that these are the right two folders:"),
                   f"<p><b>Left:</b> {esc(left_dir)}<br><b>Right:</b> {esc(right_dir)}</p>"]
            if mismatch:
                top.append(self._sync_banner(
                    f"These folders look unrelated: {left_share:.0%} of the files in the left folder and "
                    f"{right_share:.0%} in the right have no counterpart at the same path "
                    f"(warning threshold {getattr(self, '_sync_warn_percent', 50)}%).<br>"
                    "Make sure these are the folders you mean to merge -- this is expected only "
                    "for a first sync."))
            top.append(self._sync_table(rows))
            bottom = []
            if updates and overwrite:
                bottom.append(self._sync_banner(
                    f"{updates} older file{'' if updates == 1 else 's'} will be OVERWRITTEN -- "
                    "Undo can't bring them back (they are not kept in an undo folder or the trash)."))
            elif updates:
                where = ("their drive's undo folder (the trash where that's not possible), so Undo can "
                         "put them back" if self._undo_mode() == self.UNDO_FULL else "the trash")
                bottom.append(f"<p>{updates} older file{'' if updates == 1 else 's'} will be moved to "
                              f"{where} before being replaced. Nothing is deleted otherwise.</p>")
            if conflicts_html:
                bottom.append(conflicts_html)
            if name_filter.active:
                bottom.append("<p style='color:#E68C14'><b>The File Filter is ACTIVE</b> ("
                              + esc(", ".join(name_filter.terms))
                              + (", inverted" if name_filter.invert else "")
                              + f"): only matching files are synced; {plan['filtered']} otherwise-needed "
                              f"cop{'y is' if plan['filtered'] == 1 else 'ies are'} left out.</p>")
            hidden_sides = [side for side, pane in (("left", self.left), ("right", self.right))
                            if self._pane_hiding(pane)]
            if hidden_sides:
                bottom.append("<p style='color:#E68C14'><b>Items are HIDDEN</b> (\"Hide selected\") in the "
                              + " and ".join(hidden_sides) + f" pane: only what is shown is synced; "
                              f"{plan['hidden']} otherwise-needed cop{'y is' if plan['hidden'] == 1 else 'ies are'} "
                              "left out. Use \"Unhide\" (Select group) or \"Show all\" to sync everything.</p>")
            for problem in problems:
                bottom.append(self._sync_banner(problem))
            if not SEND2TRASH_AVAILABLE and not overwrite:
                problems.append("send2trash missing")
                bottom.append(self._sync_banner(
                    "The 'send2trash' package is not installed, so older files can't go to the "
                    "trash: turn on \"Overwrite files (no undo)\" to sync anyway."))
            return "".join(top), "".join(bottom), problems

        detail = []
        for op in plan["ops"][:_MAX_DETAIL_LINES]:
            arrow = "Left -> Right" if op["dir"] == _LR else "Right -> Left"
            detail.append(f"[{arrow}] {'NEW   ' if op['kind'] == 'new' else 'NEWER '} {op['src']}")
        if len(plan["ops"]) > _MAX_DETAIL_LINES:
            detail.append(f"... and {len(plan['ops']) - _MAX_DETAIL_LINES} more")
        for path, why in plan["conflicts"][:_MAX_DETAIL_LINES]:
            detail.append(f"[SKIPPED] {path}: {why}")

        if no_ops:
            return self._sync_dialog(
                "<p><b>Nothing to sync</b> -- every file that exists on both sides has the same Modified "
                "date, and neither side lacks anything"
                + (" (within the File Filter)" if name_filter.active else "")
                + (" (among the items that are shown)" if self._any_pane_hiding() else "") + ".</p>"
                + conflicts_html,
                "\n".join(detail), proceed=False, warning=False)
        return self._sync_dialog("", "\n".join(detail), proceed=True, warning=True, build=build)

    def _sync_dialog(self, html: str, detail: str, proceed: bool, warning: bool, build=None) -> bool:
        """The overview dialog (wide, with a roomy collapsible details list).
        True = Continue was clicked; Cancel is the default. With `build`
        (overwrite -> (html above, html below, problems)), the overview
        is split around an "Overwrite files (no undo)" checkbox -- the same
        setting as Settings -> Sync Settings -- and rebuilt when it is
        toggled; Continue is only enabled while there are no problems."""
        dialog = QDialog(self)
        dialog.setWindowTitle("Sync folders")
        dialog.setMinimumWidth(820)
        outer = QVBoxLayout(dialog)
        top = QHBoxLayout()
        icon = QLabel()
        style = self.style()
        icon.setPixmap(style.standardIcon(
            QStyle.SP_MessageBoxWarning if warning else QStyle.SP_MessageBoxInformation).pixmap(40, 40))
        icon.setAlignment(Qt.AlignTop)
        top.addWidget(icon)
        column = QVBoxLayout()

        def rich_label(text):
            label = QLabel(text)
            label.setTextFormat(Qt.RichText)
            label.setWordWrap(True)
            label.setMinimumWidth(740)
            return label
        label = rich_label(html)
        column.addWidget(label)
        overwrite_cb = below = None
        if build is not None:
            overwrite_cb = QCheckBox("Overwrite files (no undo)")
            overwrite_cb.setToolTip(self._SYNC_OVERWRITE_TOOLTIP)
            overwrite_cb.setChecked(bool(getattr(self, "_sync_overwrite", False)))
            column.addWidget(overwrite_cb)
            below = rich_label("")
            column.addWidget(below)
        top.addLayout(column, 1)
        outer.addLayout(top)
        details = QPlainTextEdit(detail)
        details.setReadOnly(True)
        details.setLineWrapMode(QPlainTextEdit.NoWrap)
        details.setMinimumHeight(320)
        details.setVisible(False)
        outer.addWidget(details, 1)
        buttons = QHBoxLayout()
        toggle = None
        if detail:
            toggle = QPushButton("Show Details...")
            toggle.setCheckable(True)

            def on_toggle(checked):
                toggle.setText("Hide Details" if checked else "Show Details...")
                details.setVisible(checked)
                dialog.adjustSize()
            toggle.toggled.connect(on_toggle)
            buttons.addWidget(toggle)
        buttons.addStretch(1)
        cancel = QPushButton("Cancel" if proceed else "Close")
        cancel.clicked.connect(dialog.reject)
        go = None
        if proceed:
            go = QPushButton("Continue")
            go.clicked.connect(dialog.accept)
            buttons.addWidget(go)
        buttons.addWidget(cancel)
        cancel.setDefault(True)
        cancel.setAutoDefault(True)
        outer.addLayout(buttons)
        state = {"ok": proceed}
        if build is not None:
            def refresh(overwrite):
                above_html, below_html, problems = build(bool(overwrite))
                label.setText(above_html)
                below.setText(below_html)
                state["ok"] = not problems
                go.setEnabled(state["ok"])
                dialog.adjustSize()

            def on_overwrite(checked):
                # The real setting (Settings -> Sync Settings) follows.
                settings_cb = getattr(self, "sync_overwrite_cb", None)
                if settings_cb is not None:
                    settings_cb.setChecked(checked)
                else:
                    self._on_sync_overwrite_toggled(checked)
                refresh(checked)
            overwrite_cb.toggled.connect(on_overwrite)
            refresh(overwrite_cb.isChecked())
        dialog.adjustSize()
        return dialog.exec() == QDialog.Accepted and state["ok"]

    _SYNC_OVERWRITE_TOOLTIP = (
        "Overwrite files (no undo): Sync replaces older files in place instead of keeping them in the undo folder or trash, so Undo can't bring them back.")

    def _on_sync_overwrite_toggled(self, checked):
        """Settings -> Sync Settings -> "Overwrite files (no undo)" (also
        switched from the Sync overview)."""
        self._sync_overwrite = bool(checked)
        self._update_sync_button_enabled()

    def _sync_table(self, rows) -> str:
        """The per-direction summary: a two-line header row, a header
        column, left-aligned, with a blank line (the dialog's own font
        size) above it. `rows`: one dict per direction (see _sync_confirm).
        Only the cells that flag something get colors (Settings -> Sync
        Settings -> Sync table overview): the Missing ratio while the
        folders look unrelated, the Free space cell (enough / not enough),
        and Hidden items while there are any; the header row and every
        other cell keep the dialog's own colors."""
        heads = ("Missing<br>ratio", "Newer files<br>overwriting older", "New<br>Files", "New<br>Folders",
                 "Hidden items<br>(ignored)", "Total extra<br>size needed", "Free space<br>on drive")
        colors = self._sync_table_colors

        def cell(text, key=None, bold=False):
            fg, bg = colors[key] if key else (None, None)
            body = f"<b>{text}</b>" if bold else f"{text}"
            if fg:
                body = f"<font color='{fg}'>{body}</font>"
            bg_attr = f" bgcolor='{bg}'" if bg else ""
            return f"<td align='center'{bg_attr}>{body}</td>"

        pad = "cellpadding='6' cellspacing='0'"
        out = ["<p style='margin-top:0; margin-bottom:0'>&nbsp;</p>",
               f"<table border='1' {pad} style='border-color:#808080'>",
               "<tr><td></td>" + "".join(f"<td align='center'><b>{h}</b></td>" for h in heads) + "</tr>"]
        for row in rows:
            free_key = None
            if row["free_known"]:
                free_key = "free_short" if row["short"] else "free_ok"
            out.append(
                f"<tr><td><b>{row['title']}</b></td>"
                + cell(row["ratio"], "mismatch" if row["mismatch"] else None, bold=row["mismatch"])
                + cell(row["newer"]) + cell(row["new"]) + cell(row["folders"])
                + cell(row["hidden"], "hidden" if row["hidden"] else None, bold=bool(row["hidden"]))
                + cell(row["need"])
                + cell(row["free"], free_key, bold=row["short"])
                + "</tr>")
        out.append("</table><br>")
        return "".join(out)

    @staticmethod
    def _sync_banner(text: str) -> str:
        """White bold text on a dark red block -- readable on any theme."""
        return (f"<table width='100%' cellpadding='8' cellspacing='0'><tr><td bgcolor='{_BANNER_RED}'>"
                f"<font color='#FFFFFF'><b>{text}</b></font></td></tr></table>")

    def _sync_execute(self, plan):
        """Runs the plan in two phases, one per direction, each on its own
        side of the status line: Left -> Right on the left bar (filling
        rightwards, as the left pane's Copy -->), Right -> Left on the right
        one. Each phase has its own items/bytes/speed/time left and ends
        with its own count on its side; Cancel (asked first) stops the
        whole Sync."""
        ops = plan["ops"]
        phases = []
        for pane, direction in ((self.left, _LR), (self.right, _RL)):
            d_ops = [op for op in ops if op["dir"] == direction]
            d_mkdirs = [m for m in plan["mkdirs"] if m[1] == direction]
            if d_ops or d_mkdirs:
                phases.append((pane, d_ops, d_mkdirs))
        if not phases:
            return
        progress = self._start_transfer_progress(label="Syncing...", pane=phases[0][0])
        errors, pairs = [], []
        copied = {}  # pane -> files copied in its phase
        # "Overwrite files (no undo)": older files are replaced instead of
        # going to the trash (big files via a part-file that replaces the
        # old one once complete, or rewritten in place when the drive is
        # too full for that -- see _copy_file_in_chunks).
        overwrite = bool(getattr(self, "_sync_overwrite", False))
        # Everything the sync put into a pane -- new and updated files, and
        # every folder it created -- by the pane it landed in (a Left ->
        # Right copy lands in the right pane): selected there afterwards.
        # A created folder is selected whole (its contents are all new).
        arrived = {self.left: [], self.right: []}

        def make_dirs(path, direction):
            """os.makedirs, noting each folder that didn't exist before."""
            missing, parent = [], path
            while parent and not os.path.isdir(parent):
                missing.append(parent)
                up = os.path.dirname(parent)
                if up == parent:
                    break
                parent = up
            os.makedirs(path, exist_ok=True)
            arrived[self.right if direction == _LR else self.left].extend(missing)
            for d in reversed(missing):  # for Undo, outermost first
                self._undo_capture_add({"k": "mkdir", "path": d})

        self._undo_capture_begin()
        try:
            for index, (side, d_ops, d_mkdirs) in enumerate(phases):
                if index:
                    # The first side keeps its own count; on to the other.
                    self._show_result_count(copied.get(phases[index - 1][0], 0), pane=phases[index - 1][0])
                    self._switch_transfer_side(progress, side)
                    self._set_transfer_label("Syncing...")
                self._sync_phase(progress, side, d_ops, d_mkdirs, overwrite, make_dirs,
                                 arrived, errors, pairs, copied)
                if progress.cancelled:
                    break
            if pairs:
                self._cache_files_copied(pairs)
            self._update_listings_after_transfer(progress)
            # Each pane now selects exactly what the sync put into it, files
            # and created folders (the earlier selection is replaced, or just
            # cleared when nothing arrived there).
            if not progress.cancelled:
                self._set_transfer_label("Selecting...")
                progress.start_phase(sum(1 for pane in arrived for _ in self._iter_items(pane.tree)) or None)
                for pane, paths in arrived.items():
                    if paths:
                        self._select_paths_in_tree(
                            pane.tree, paths, progress=progress,
                            auto_expand=self._expand_folders_matching_selection_enabled(),
                        )
                        self._scroll_tree_to_first_selected(pane.tree)
                    else:
                        pane.tree.clearSelection()
        finally:
            self._undo_capture_commit("2-way Sync")
            self._finish_transfer_progress()
            for side, _ops, _mk in phases:
                if side in copied:
                    self._show_result_count(copied[side], pane=side)
        self._sync_report_errors(errors)

    def _sync_phase(self, progress, side, ops, mkdirs, overwrite, make_dirs, arrived, errors, pairs, copied):
        """One direction of _sync_execute. Same progress as Copy/Paste (see
        TransferMixin._transfer_paths): the bar counts bytes plus a share
        per file/folder, big files are copied in chunks (the bar moving,
        Cancel noticed within the file), and the status line shows items,
        sizes, speed and time left."""
        copied[side] = 0
        if overwrite:
            # Overwrites that make a file smaller go first: the space they
            # free is then there for everything that needs room. That way,
            # whenever the overview's space check says this direction fits
            # (see _sync_space_needed), every single file fits too, in
            # whatever order the plan listed them.
            ops = sorted(ops, key=lambda op: not (op["kind"] == "update"
                                                  and op.get("dest_size", 0) > op.get("size", 0)))
        sizes = {}
        for op in ops:
            try:
                sizes[op["src"]] = os.stat(op["src"]).st_size
            except OSError:
                sizes[op["src"]] = 0
            if not progress.pump():
                return
        total_bytes = sum(sizes.values())
        n_items = len(ops) + len(mkdirs)
        live = _TransferTally(self, n_items, total_bytes)

        def advance(n_bytes=0, item=False) -> bool:
            live.add(n_bytes, item)
            return progress.advance(_units(n_bytes) + (_ITEM_UNITS if item else 0))

        progress.start_phase(max(1, _units(total_bytes) + _ITEM_UNITS * n_items))
        progress.cancel_verb = "copying"  # Cancel asks first
        try:
            for path, direction in mkdirs:
                if progress.cancelled or not advance(item=True):
                    return
                try:
                    make_dirs(path, direction)
                except OSError as e:
                    errors.append(f"{path}: {e}")
            for op in ops:
                if progress.cancelled or not advance(item=True):
                    return
                src, dest = op["src"], op["dest"]
                size = sizes.get(src, 0)
                to_trash = op["kind"] == "update" and not overwrite
                try:
                    if not os.path.exists(src):
                        raise OSError("source no longer exists")
                    if op["kind"] == "new" and os.path.lexists(dest):
                        raise OSError("appeared since the scan -- skipped")
                    make_dirs(os.path.dirname(dest), op["dir"])
                except Exception as e:
                    errors.append(f"{dest}: {e}")
                    advance(size)
                    continue
                # Undo mode Full: the old version goes to its drive's undo
                # folder (Undo puts it back); else, or if that's not
                # possible there, to the trash as before.
                held = {}

                def keep_old(d=dest, h=held):
                    h.update(self._undo_backup(d) or {})
                    if not h:
                        send2trash(d)
                    # "not_kept" (an external drive set so): the copy
                    # just replaces it.
                if size >= _CHUNK_MIN:
                    # Big file: copied in chunks to a part-file; the old
                    # version goes to the trash (or is overwritten) only
                    # once the new one is complete, so a Cancel or an
                    # error leaves it where it was.
                    try:
                        status = self._copy_file_in_chunks(
                            src, dest, advance, before_replace=keep_old if to_trash else None)
                    except Exception as e:  # send2trash raises several kinds
                        errors.append(f"{dest}: {e}")
                        continue
                    if status == "partial":
                        errors.append(f"{dest}: cancelled while overwriting -- this file is incomplete")
                    if status != "done":
                        return  # cancelled midway
                else:
                    try:
                        if to_trash:
                            # The old version is kept (undo folder or trash).
                            keep_old()
                    except Exception as e:  # send2trash raises several kinds
                        errors.append(f"{dest}: {e}")
                        advance(size)
                        continue
                    try:
                        shutil.copy2(src, dest)
                    except OSError as e:
                        note = " (the previous version is in the trash)" if to_trash else ""
                        errors.append(f"{dest}: {e}{note}")
                        advance(size)
                        continue
                    advance(size)
                copied[side] += 1
                pairs.append((src, dest))
                if op["kind"] == "update":
                    self._undo_capture_add({"k": "overwrite", "src": src, "dest": dest, "move": False,
                                            **held, **self._undo_file_stamp(dest)})
                else:
                    self._undo_capture_add({"k": "copy", "src": src, "dest": dest, **self._undo_file_stamp(dest)})
                arrived[self.right if op["dir"] == _LR else self.left].append(dest)
        finally:
            progress.cancel_verb = None

    def _sync_report_errors(self, errors):
        if errors:
            shown = errors[:30] + ([f"... and {len(errors) - 30} more"] if len(errors) > 30 else [])
            QMessageBox.warning(self, "Sync completed with errors", "\n".join(shown))
