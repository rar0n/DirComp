"""
TransferMixin: the Clipboard group (Cut/Copy/Paste/Delete), the cross-pane
Move/Copy buttons, "Make New Folder", and the low-level file-transfer
machinery (overwrite confirmation, free-space checks, nested-selection
dedup, and the central progress bar/Cancel/operation-label) they all
share. That central bar is also reused by SelectionMixin for the Select
group's recursive searches -- see _start_transfer_progress -- since only
one such operation can ever be in flight at once.
"""

import atexit
import errno
import collections
import os
import shutil
import sys
import tempfile
import time

from PySide6.QtCore import Qt, QTimer, QUrl, QMimeData
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QInputDialog, QLabel, QMessageBox,
                               QPushButton, QVBoxLayout)

from constants import IS_DIR_ROLE, PATH_ROLE, GNOME_COPIED_FILES_MIME
import batch_rename
import trash_restore
import undo_folders
from batch_rename_dialog import BatchRenameDialog, KIND_BOTH
from custom_widgets import _bevel_button_stylesheet
from listing_ops import COLUMN_COUNT
from panes import DirectoryPane
from progress import _CancellableProgress
from trash_compat import send2trash, SEND2TRASH_AVAILABLE, too_long_for_trash, delete_permanently, windows_long_paths_enabled

# Transfer progress (see _transfer_paths): the bar counts work in units of
# _UNIT bytes (so even terabytes fit a QProgressBar's int range), and each
# file or folder adds _ITEM_UNITS for the cost of creating it -- about what
# copying 64 KiB takes, so lots of tiny files still move the bar evenly.
_UNIT = 4096
_ITEM_UNITS = 16
# Files of at least _CHUNK_MIN bytes that are really copied go a chunk of
# _CHUNK bytes at a time, with the bar moving (and Cancel noticed) between
# chunks; smaller ones are quick enough to copy in one go.
_CHUNK = 4 * 1024 * 1024
_CHUNK_MIN = _CHUNK
# A big file that replaces an existing one is written to a part-file next
# to it first (the old one stays until the new one is complete) -- if the
# drive has room for the whole new file plus this much. Otherwise it is
# rewritten in place, which needs no room beyond the size difference.
_PART_FILE_MARGIN = 16 * 1024 * 1024
# ...and in place only if the old file's space plus the free space holds the
# new one with this much to spare (else the file is skipped, left as it was).
_IN_PLACE_MARGIN = 1024 * 1024


def _units(n_bytes: int) -> int:
    return n_bytes // _UNIT


class _CopyCancelled(Exception):
    pass


class _TransferTally:
    """Live "N of M items, X of Y, S/s, T left" status text during a
    transfer (the bar itself counts bytes, see _transfer_paths), refreshed
    about once a second. Speed and time left come from the last few
    seconds (so they follow the drive, not the whole run's average), shown
    once there is at least half a second of data. Time left uses the same
    work measure as the bar -- bytes plus a share per item -- so a run of
    many small files is estimated as well as one big file."""

    _SPEED_WINDOW = 3.0
    _ITEM_BYTES = _ITEM_UNITS * _UNIT

    def __init__(self, app, total_items: int, total_bytes: int):
        self._app = app
        self.total_items = total_items
        self.total_bytes = total_bytes
        self.items = 0
        self.bytes = 0
        self._last = None
        self._samples = collections.deque()  # (time, bytes, work) so far

    def _work(self, n_bytes, n_items):
        return n_bytes + n_items * self._ITEM_BYTES

    def rates(self, now: float):
        """(bytes/s, work/s) over the window, or None if too early."""
        samples = self._samples
        while len(samples) > 1 and now - samples[1][0] >= self._SPEED_WINDOW:
            samples.popleft()
        t0, b0, w0 = samples[0]
        dt = now - t0
        if dt < 0.5:
            return None
        return (self.bytes - b0) / dt, (self._work(self.bytes, self.items) - w0) / dt

    @staticmethod
    def _format_left(seconds: float) -> str:
        s = int(seconds + 0.5)
        if s < 60:
            return f"{s} s left"
        if s < 3600:
            return f"{s // 60} min {s % 60:02d} s left"
        return f"{s // 3600} h {s % 3600 // 60:02d} min left"

    def add(self, n_bytes: int, item: bool):
        self.bytes += n_bytes
        if item:
            self.items += 1
        now = time.monotonic()
        self._samples.append((now, self.bytes, self._work(self.bytes, self.items)))
        if self._last is not None and now - self._last < 1.0:
            return
        self._last = now
        label = getattr(self._app, "_active_status_label", None)
        if label is None:
            return
        text = f"{self.items} of {self.total_items} items"
        fmt = self._app.format_size
        rates = self.rates(now)
        if self.total_bytes:
            text += f", {fmt(self.bytes)} of {fmt(self.total_bytes)}"
            if rates is not None:
                text += f", {fmt(int(rates[0]))}/s"
        if rates is not None and rates[1] > 0:
            left = (self._work(self.total_bytes, self.total_items)
                    - self._work(self.bytes, self.items)) / rates[1]
            if left >= 1:
                text += f", {self._format_left(left)}"
        duration = self._app._format_last_operation_duration()
        label.setText(f"{text} ({duration})" if duration else text)


class TransferMixin:
    def _start_transfer_progress(self, total=None, label="", pane=None, silent=False) -> "_CancellableProgress":
        """Arm the status line's progress bar/Cancel for a move/paste, a
        Recursive Folder Contents item recount, or a Select-group search
        (see SelectionMixin._start_select_progress -- it's the same
        token either way, since only one of these can ever be running
        at once). With total=None it runs as a busy indicator instead,
        for whenever the real amount of work isn't known ahead of time
        -- see _transfer_paths' enumeration phase, which later calls
        progress.start_phase() once it knows the real count. `label` is
        shown in the status line's operation text (e.g. "Copying...",
        "Enumerating...", "Searching...") so it's clear which of these
        is actually running.

        `silent`: this cycle is purely internal bookkeeping (an item
        recount after a folder open/Refresh, a lazy large-folder
        populate) rather than something the person actually asked for --
        see _finish_transfer_progress, which restores the status line to
        whatever it showed right before this cycle started rather than
        leaving it on this cycle's own in-progress text or a live-tick
        reading that never got a real final value. Leave it False (the
        default) for anything the person would recognize as "an
        operation" -- a transfer, a Select-group search, Clear -- even
        one that reports its result purely via the live tick rather than
        an explicit result_count; those should keep whatever that tick
        last showed as their own final answer, not get reverted past it.

        `pane` is the pane whose own button/action kicked this off (a
        transfer's source_pane, a paste's own pane, a search's pane,
        an expand/recount's own pane) -- picks which of the two status-
        line bars actually shows this operation: the right pane's own
        bar when `pane` is the right pane, the left one otherwise
        (including `pane=None`, for operations -- a full Refresh, both-
        panes recount -- that aren't really "started by" one side).
        Each bar's fill direction is fixed at construction (left bar
        left-to-right, right bar right-to-left -- see
        ui_builder._build_status_line's setInvertedAppearance), so
        which one lights up is what shows which side is doing the work,
        regardless of Symmetrical Buttons -- unlike the old single
        shared bar, this no longer depends on that setting.

        The status *text* and Cancel *button* follow the same side --
        self._active_status_label (left_selection_label/
        right_selection_label -- see ui_builder._build_status_line,
        which doubles these up as each side's own operation status now
        that there's no more single shared center label) and self.
        _active_cancel_button (left_cancel_button/right_cancel_button)
        are picked here alongside the bar, and every other method below
        that used to touch a single shared transfer_label/
        transfer_cancel_button now goes through these instead."""
        self._set_operation_controls_enabled(False)
        self._operation_start_time = time.monotonic()
        is_right_initiated = pane is not None and pane is getattr(self, "right", None)
        self._active_progress_bar = self.right_progress_bar if is_right_initiated else self.left_progress_bar
        self._active_status_label = self.right_selection_label if is_right_initiated else self.left_selection_label
        self._active_cancel_button = self.right_cancel_button if is_right_initiated else self.left_cancel_button
        progress = _CancellableProgress(self._active_progress_bar, total=total, on_tick=self._update_live_count_label)
        self.active_transfer_progress = progress
        self._active_cancel_button.setEnabled(True)
        self._set_progress_direction(is_right_initiated)
        self._silent_operation = silent
        # Snapshot of whatever this side's status label was showing
        # right before this cycle's own label/live-tick counter start
        # overwriting it (see _update_live_count_label) -- only actually
        # restored by _finish_transfer_progress for a `silent` cycle
        # (see above), but cheap enough to always take regardless.
        if self._active_status_label is not None:
            self._pre_operation_label_text = self._active_status_label.text()
            self._pre_operation_label_style = self._active_status_label.styleSheet()
        self._set_transfer_label(label)
        QApplication.processEvents()
        return progress

    def _update_live_count_label(self, count: int):
        """Live "N items (duration)" readout while a long operation is
        still running -- same shape _show_result_count uses once it's
        actually finished, so the label reads as one continuous count
        rather than only appearing at the end. Called by
        _CancellableProgress.tick(), already throttled to roughly once a
        second there -- updating this on every single tick would mean
        redrawing the label thousands of times for no visible benefit."""
        label = getattr(self, "_active_status_label", None)
        if label is None:
            return
        duration = self._format_last_operation_duration()
        suffix = f" ({duration})" if duration else ""
        label.setText(f"{count} item{'' if count == 1 else 's'}{suffix}")

    def _set_operation_controls_enabled(self, enabled: bool):
        """Enable/disable the controls that could kick off a *second*,
        independent listing/navigation operation while one's already
        running against the shared progress bar/Cancel button --
        the whole Global Options group (Dual Pane, Synchronize Views,
        Symmetrical GUI, Recursive Folder Selections, Expand To
        Selection, Refresh), and each pane's Select Directory/Up-folder/
        Make New Folder buttons and path entry field.

        All of those end up calling update_listings() (which clears and
        rebuilds both trees from scratch) or, for Dual Pane/Symmetrical
        Buttons, a full widget rebuild. If one of those fires while a *different*
        operation is still mid-scan and periodically pumping the event
        loop to stay responsive/cancelable (see _CancellableProgress.tick
        and _start_transfer_progress's own initial pump), that first
        operation is left holding Python references to QTreeWidgetItems
        that just got deleted out from under it in C++ -- which is what
        caused a hard crash (RuntimeError: ... already deleted) rather
        than just wrong results.

        Selecting/expanding/collapsing/scrolling in the tree deliberately
        stay enabled throughout -- those don't clear anything, and
        disabling them would defeat the entire point of keeping the UI
        responsive during a long scan. Double-click-to-navigate and Up
        One Folder *do* clear things, though, and can't be blocked by
        simply disabling a widget the same way (a tree has to stay
        interactive for selection to keep working) -- see
        SyncMixin._on_item_double_clicked/go_up_one_folder for the
        narrower, in-code guards that cover those instead."""
        # The whole group at once, rather than its widgets one by one:
        # disabling a parent leaves each child's *own* enabled flag
        # alone, so the dependencies between them (Symmetrical GUI/
        # Synchronize Views off while Dual Pane is off, Expand To
        # Selection off while Recursive Folder Selections is) come back
        # exactly as they were once the group's re-enabled. The old
        # per-widget setEnabled(True) calls at the end of an operation
        # would re-enable e.g. Symmetrical GUI even with Dual Pane off.
        # Also covers Dual Pane and Synchronize Views, which weren't
        # locked out before despite Dual Pane triggering a full rebuild.
        group = getattr(self, "global_options_group", None)
        if group is not None:
            group.setEnabled(enabled)
        # The Main tab's mode switch and Swap pane button: a mode change
        # rebuilds the UI, a swap relists both panes.
        # Refresh (Both Panes group) too: it was disabled with Quick Options
        # before it moved (2026-12-19).
        for attr in ("mode_duplicate_button", "mode_compare_button", "swap_pane_button", "refresh_button",
                     "explorer_mode_cb"):
            button = getattr(self, attr, None)
            if button is not None:
                button.setEnabled(enabled)
        for pane in (getattr(self, "left", None), getattr(self, "right", None)):
            if pane is None:
                continue
            for attr in ("select_button", "up_button", "new_folder_button", "entry"):
                widget = getattr(pane, attr, None)
                if widget is not None:
                    widget.setEnabled(enabled)
        self._update_hash_buttons_enabled(enabled)
        self._update_link_button()

    def _begin_timed_operation(self, pane: "DirectoryPane | None" = None):
        """Record the start of an operation that reports a result count
        but doesn't go through _start_transfer_progress (Clear, File/All
        Parents, delete -- none of those show the progress bar at all,
        being effectively instant), so _show_result_count still has
        something to time. _start_transfer_progress does this itself for
        every progress-bar-driven operation; this covers the rest.

        `pane`, like _start_transfer_progress's own `pane` param, picks
        which side's status label (self._active_status_label) the
        eventual _show_result_count call lands on -- the right pane's
        own label when `pane` is the right pane, the left one otherwise
        (including `pane=None`). Matters here specifically because these
        instant operations never call _start_transfer_progress at all,
        so without this _active_status_label would just be left over
        from whatever the last progress-bar-driven cycle happened to
        set it to -- possibly the wrong side, or stale from a much
        earlier operation."""
        self._operation_start_time = time.monotonic()
        is_right = pane is not None and pane is getattr(self, "right", None)
        self._active_status_label = self.right_selection_label if is_right else self.left_selection_label

    def _format_last_operation_duration(self) -> str:
        """How long since the current operation began (see
        _begin_timed_operation/_start_transfer_progress) -- h:mm:ss with
        every leading zero *segment* dropped rather than just the hours:
        under a minute shows as "N.NNs" (two decimal places, no "0:"
        minutes prefix either), under an hour as "M:SS", only reaching
        "H:MM:SS" once there's actually an hour to show. Most operations
        here take seconds, not hours or even whole minutes -- decimals
        matter at that scale (plenty of these finish in well under a
        second now), but would just be noise once minutes/hours are
        already in the picture, so those stay whole-second."""
        start = getattr(self, "_operation_start_time", None)
        if start is None:
            return ""
        elapsed = max(0.0, time.monotonic() - start)
        total = int(elapsed)
        hours, remainder = divmod(total, 3600)
        minutes, seconds = divmod(remainder, 60)
        if hours:
            return f"{hours}:{minutes:02d}:{seconds:02d}"
        if minutes:
            return f"{minutes}:{seconds:02d}"
        return f"{elapsed:.2f}s"

    def _append_operation_duration(self):
        """Append this operation's elapsed time to whatever's already
        showing in the active status label, instead of replacing it
        outright the way _show_result_count does. Used by the Select
        group's own search buttons (Missing/Matching/Newer/Older/
        Smaller/Larger/Diff Folders -- see SelectionMixin._run_select/
        _finish_select_progress): by the time one of those finishes,
        update_selection_count has already written a genuinely more
        useful "N selected, X files, Y folders, <size>" breakdown to
        this exact same label (see ui_builder._build_status_line), and
        a search's own result *is* that same selection -- so replacing
        it with _show_result_count's generic "N items (duration)"
        summary right afterward, as used to happen, only threw away the
        breakdown the user just got and left a bare count and a
        timestamp in its place. Appending the timing onto the existing
        text instead keeps the breakdown intact.

        A second call before anything else touched the label (e.g. an
        immediately repeated search) replaces rather than doubles up
        the previous "(duration)" suffix."""
        target = getattr(self, "_active_status_label", None)
        if target is None:
            return
        duration = self._format_last_operation_duration()
        if not duration:
            return
        current = target.text()
        if current.endswith(")") and " (" in current:
            current = current.rsplit(" (", 1)[0]
        target.setText(f"{current} ({duration})")

    def _set_transfer_label(self, label: str, pane: "DirectoryPane | None" = None):
        """Set the label shown above this cycle's own bar while an
        operation is actively running ("Enumerating...", "Copying...",
        etc) -- self._active_status_label, picked by _start_transfer_
        progress to match whichever side's bar/Cancel button this cycle
        is using. `pane`, if given, overrides that for this call only
        (updating self._active_status_label to match) -- for callers
        that need to target a specific side without going through a
        full _start_transfer_progress/_begin_timed_operation cycle (see
        SelectionMixin.select_all, whose combined-total message must
        stay attached to whichever pane's own button was actually
        pressed, not whichever side an inner per-pane pass happened to
        touch last). Always resets to the plain white/non-bold look --
        see _show_result_count for the styled look a *finished*
        operation's result count gets -- so starting a new operation
        right after a result was shown doesn't carry that styling
        over."""
        if pane is not None:
            self._active_status_label = self._selection_label_for_pane(pane)
        target = getattr(self, "_active_status_label", None)
        if target is not None:
            target.setStyleSheet("color: #F5F5F5;")
            target.setText(label)

    def _selection_label_for_pane(self, pane: "DirectoryPane | None"):
        """The left/right status label instance for `pane` -- same left/
        right resolution _set_transfer_label/_show_result_count already
        do inline, factored out for call sites (like
        transfer_between_panes) that need to retarget self.
        _active_status_label at a specific pane themselves, without
        going through either of those (see _append_operation_duration,
        which only ever touches whatever's already targeted)."""
        is_right = pane is getattr(self, "right", None)
        return self.right_selection_label if is_right else self.left_selection_label

    def _show_result_count(self, count: int, pane: "DirectoryPane | None" = None):
        """Once an operation (a transfer, a Select-group search, Invert,
        Clear, File Parent/All Parents, etc) finishes: how many items it
        worked on/found/selected, and how long that took (see
        _format_last_operation_duration) -- shown in this cycle's own
        side's status label (self._active_status_label), the same one
        _set_transfer_label used while it was running. `pane`, if given,
        overrides that (see _set_transfer_label's own `pane` param for
        why a caller would need to). Timing starts once per outer
        operation (nested/reused progress cycles -- e.g. a folder auto-
        populating mid-selection -- don't restart the clock; see
        _start_transfer_progress/_begin_timed_operation), so this
        reflects the whole thing the user actually asked for, not just
        its last phase. Yellow if the count is more than zero, plain
        white if it came up empty -- a quick "did anything actually
        happen" signal at a glance, same spirit as the Select group's
        own title color (see SelectionMixin.update_selection_count)."""
        if pane is not None:
            self._active_status_label = self._selection_label_for_pane(pane)
        target = getattr(self, "_active_status_label", None)
        if target is None:
            return
        color = "#F5D400" if count else "#F5F5F5"
        target.setStyleSheet(f"color: {color}; font-weight: bold;")
        duration = self._format_last_operation_duration()
        suffix = f" ({duration})" if duration else ""
        target.setText(f"{count} item{'' if count == 1 else 's'}{suffix}")

    def _finish_transfer_progress(self, result_count: "int | None" = None):
        """End the current operation's bar/Cancel cycle. `result_count`,
        if given, leaves the label showing what the operation actually
        did (see _show_result_count); every call site that has a
        meaningful count to report should pass one.

        Left out (the default), what happens depends on whether
        _start_transfer_progress's own `silent` flag was set for this
        cycle: a `silent` cycle gets the label restored to whatever it
        showed right before the cycle started (its own in-progress text/
        live-tick reading is discarded -- it was purely internal
        bookkeeping with nothing user-facing to report). A non-silent
        cycle with no result_count is left exactly as the live tick left
        it -- that's by design for operations that report their result
        purely through _update_live_count_label's own running tally
        rather than an explicit count here, and reverting past that
        would just throw the real result away. Either way, an untouched
        label naturally stays as-is until the next thing overwrites it
        (a selection change on that side, another operation, Clear) --
        these labels do double duty as each side's live selection count
        now (see ui_builder._build_status_line), so that's exactly the
        "count stays visible until something else happens" behavior
        this is meant to have.

        Resets whichever bar/Cancel button _start_transfer_progress
        picked for this cycle (self._active_progress_bar/
        self._active_cancel_button) -- not both sides unconditionally --
        so the *other* side's bar/Cancel (idle the whole time this
        operation ran) is never touched.

        Calls active_transfer_progress.flush_to_max() first, before any
        of the actual collapsing below -- cosmetic only, for a cycle
        whose `total` was an estimate (see statistics_ops.
        _on_timeline_selection) and so may finish with real ticks short
        of the bar's own maximum; a no-op for busy mode, a cancelled
        cycle, or a cycle whose ticks already reached `total` exactly,
        so this is safe to do unconditionally rather than threading an
        opt-in through every call site."""
        progress = getattr(self, "active_transfer_progress", None)
        if progress is not None:
            progress.flush_to_max()
        bar = getattr(self, "_active_progress_bar", None) or self.left_progress_bar
        bar.setProperty("busy", False)
        style = bar.style()
        style.unpolish(bar)
        style.polish(bar)
        bar.setRange(0, 1)
        bar.setValue(0)
        cancel_button = getattr(self, "_active_cancel_button", None) or self.left_cancel_button
        cancel_button.setEnabled(False)
        self.active_transfer_progress = None
        self._set_operation_controls_enabled(True)
        silent = getattr(self, "_silent_operation", False)
        self._silent_operation = False
        if result_count is not None:
            self._show_result_count(result_count)
        elif silent:
            target = getattr(self, "_active_status_label", None)
            if target is not None:
                target.setText(getattr(self, "_pre_operation_label_text", ""))
                target.setStyleSheet(
                    getattr(self, "_pre_operation_label_style", "color: #F5F5F5;")
                )

    def _cancel_transfer_progress(self):
        """Handler of the status line's Cancel button (left_cancel_button
        and right_cancel_button are both that one button now): stops the in-progress move/paste, enumeration,
        item recount, or Select-group search -- whichever button was
        clicked, since only one such operation is ever running at once
        (see _start_transfer_progress), so both buttons cancel the same
        self.active_transfer_progress regardless of which side's own
        button happened to be the enabled one. Whatever's already been
        moved/copied when this is clicked stays that way -- only items
        not yet reached are skipped; see _transfer_paths."""
        if self.active_transfer_progress is not None:
            self.active_transfer_progress.cancelled = True

    def _on_cancel_button_clicked(self):
        """Either side's Cancel button. During a copy, move or Sync (a
        progress with a `cancel_verb`, see _transfer_paths/_sync_execute)
        it asks first -- the work pauses while the question is open;
        anything else (a search, a recount, a listing) stops at once."""
        progress = self.active_transfer_progress
        if progress is None:
            return
        verb = getattr(progress, "cancel_verb", None)
        if verb and not self._confirm_cancel_transfer(verb):
            return
        self._cancel_transfer_progress()

    def _confirm_cancel_transfer(self, verb: str) -> bool:
        """"Really cancel" / "Continue <verb>" -- the two buttons far apart,
        continuing the default (Enter, Esc and closing the window all
        continue). Mentions a file being rewritten in place (see
        _copy_file_in_chunks): cancelling leaves that one incomplete."""
        dialog = QDialog(self)
        dialog.setWindowTitle("Cancel?")
        layout = QVBoxLayout(dialog)
        done = {"copying": "copied", "moving": "moved"}.get(verb, "done")
        text = (f"Stop {verb}?\n\nWhat is already {done} stays as it is; "
                f"the rest is skipped.")
        in_place = getattr(self, "_overwriting_in_place", None)
        if in_place:
            text += (f"\n\n\"{os.path.basename(in_place)}\" is being overwritten in place "
                     f"(too little free space for a safe copy): stopping now leaves it "
                     f"incomplete -- its old contents are already gone.")
        label = QLabel(text)
        label.setWordWrap(True)
        layout.addWidget(label)
        row = QHBoxLayout()
        continue_btn = QPushButton(f"Continue {verb}")
        cancel_btn = QPushButton("Really cancel")
        row.addWidget(continue_btn)
        row.addSpacing(120)
        row.addStretch(1)
        row.addWidget(cancel_btn)
        layout.addSpacing(8)
        layout.addLayout(row)
        # Colors: Settings > Misc Buttons ("Cancel?" rows).
        # (Size by minimum, not padding: the bevel style sets its own
        # padding per state, so the face stays the same size when pressed.)
        continue_btn.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for("cancel_continue")))
        cancel_btn.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for("cancel_really")))
        for btn in (continue_btn, cancel_btn):
            btn.setMinimumSize(btn.sizeHint().width() + 24, 28)
        continue_btn.setDefault(True)
        continue_btn.setAutoDefault(True)
        cancel_btn.setAutoDefault(False)
        continue_btn.clicked.connect(dialog.reject)
        cancel_btn.clicked.connect(dialog.accept)
        dialog.setMinimumWidth(420)
        return dialog.exec() == QDialog.Accepted

    def _switch_transfer_side(self, progress, pane: DirectoryPane):
        """Move a running `progress` onto `pane`'s side of the status line
        (bar, status text, Cancel) -- Sync's second direction (see
        _sync_execute). The side it leaves is reset the way
        _finish_transfer_progress resets it."""
        old_bar = getattr(self, "_active_progress_bar", None)
        if old_bar is not None:
            old_bar.setProperty("busy", False)
            old_bar.style().unpolish(old_bar)
            old_bar.style().polish(old_bar)
            old_bar.setRange(0, 1)
            old_bar.setValue(0)
        old_cancel = getattr(self, "_active_cancel_button", None)
        if old_cancel is not None:
            old_cancel.setEnabled(False)
        is_right = pane is self.right
        self._active_progress_bar = self.right_progress_bar if is_right else self.left_progress_bar
        self._active_status_label = self.right_selection_label if is_right else self.left_selection_label
        self._active_cancel_button = self.right_cancel_button if is_right else self.left_cancel_button
        progress._bar = self._active_progress_bar
        self._active_cancel_button.setEnabled(True)
        self._set_progress_direction(is_right)

    def _set_progress_direction(self, is_right: bool):
        """The status line's one progress bar fills from the side of the pane
        whose operation is running: a left-pane operation left-to-right, a
        right-pane one right-to-left (ui_builder._build_status_line)."""
        bar = getattr(self, "progress_bar", None)
        if bar is None:
            return
        try:
            bar.setInvertedAppearance(bool(is_right))
        except RuntimeError:
            pass  # replaced by a UI rebuild

    def _update_listings_after_transfer(self, progress, **update_kwargs):
        """self.update_listings(), but not short-circuited by `progress`
        already being marked cancelled from the transfer that just ran --
        see transfer_between_panes/paste_from_clipboard, which call this
        while `progress` is still active_transfer_progress (so
        update_listings sees owns_progress=False and would otherwise
        honor an already-cancelled flag as "stop this refresh early too").

        That's the right behavior for a nested phase *within* the same
        logical operation (see _CancellableProgress.start_phase's own
        "cancellation carries over" note) but wrong here: reflecting
        what's actually on disk after a transfer is its own step that
        should run in full regardless of whether the transfer itself got
        cut short -- otherwise the very first pane refreshed (always
        `self.left`, see update_listings) rebuilds its snapshot from a
        progress that's already reporting cancelled, which aborts
        _build_snapshot on the first entry and leaves that pane's
        snapshot (and, through it, its embedded timeline -- see
        _refresh_pane_timeline) looking at an empty tree, even though the
        on-screen file list itself was left showing the old, merely
        stale listing (its own update_listing call gets skipped the same
        way) rather than anything actually wrong -- which is what made
        the bug read as "the timeline went blank" specifically.

        The original cancelled state is preserved across the call
        (restored after, unless the refresh triggers a fresh cancel of
        its own -- Cancel stays live throughout) so a caller checking
        progress.cancelled right after this to decide whether to still
        select what was just transferred still sees the transfer's own
        cancellation correctly."""
        was_cancelled = progress.cancelled
        progress.cancelled = False
        try:
            self.update_listings(**update_kwargs)
        finally:
            progress.cancelled = was_cancelled or progress.cancelled

    def _pane_for_tree(self, tree):
        return self.left if tree is self.left.tree else self.right

    def _cut_font(self):
        """The file lists' own font, in italics (a row's own font would
        otherwise be the application's, ignoring the FLV font size)."""
        tree = getattr(self.left, "tree", None)
        font = QFont(tree.font()) if tree is not None else QFont()
        font.setItalic(True)
        return font

    def _set_item_cut_font(self, item, cut: bool):
        font = self._cut_font() if cut else None
        for col in range(COLUMN_COUNT):
            item.setData(col, Qt.FontRole, font)

    def _mark_if_cut(self, item, path):
        """Called for every row as it is built (see ListingMixin.
        _make_child_items): a cut item keeps its italics through any
        rebuild of the list."""
        if self._cut_paths and path in self._cut_paths:
            self._set_item_cut_font(item, True)

    def _refresh_cut_marks(self):
        """Re-applies the italics to rows already in the lists (after a
        font size change)."""
        if not self._cut_paths:
            return
        for pane in (self.left, self.right):
            tree = getattr(pane, "tree", None)
            if tree is None:
                continue
            for item in self._iter_items(tree):
                if item.data(0, PATH_ROLE) in self._cut_paths:
                    self._set_item_cut_font(item, True)

    def _clear_cut_marks(self):
        """Forget the cut and take the italics off whatever rows show it
        now. Rows are looked up by path in the current lists, never kept
        from the time of the Cut: those rows are deleted by any rebuild
        in between (entering a folder, New Folder, Refresh), and touching
        one raised "Internal C++ object already deleted" -- in the middle
        of a Paste, after the files had moved but before the list was
        refreshed."""
        paths = self._cut_paths
        self._cut_paths = set()
        self._cut_source_pane = None
        if not paths:
            return
        for pane in (self.left, self.right):
            tree = getattr(pane, "tree", None)
            if tree is None:
                continue
            for item in self._iter_items(tree):
                if item.data(0, PATH_ROLE) in paths:
                    self._set_item_cut_font(item, False)

    def copy_to_clipboard(self, pane: DirectoryPane):
        self._do_copy_or_cut(pane, cut=False)

    def cut_to_clipboard(self, pane: DirectoryPane):
        self._do_copy_or_cut(pane, cut=True)

    def copy_flat_to_clipboard(self, pane: DirectoryPane):
        """Copy without the folder structure: every selected item ends up
        directly in whatever folder it is pasted into, here or in another
        file explorer. A selected folder still brings its own contents
        (and an item selected inside a selected folder is just part of
        that folder's copy -- see _dedupe_nested_paths). Items that share
        a name get " (1)", " (2)", ... on all but the first (before the
        extension for files). Only when some name actually had to change
        are the items staged under their new names in a temporary folder
        (hard links where the file system allows, copies otherwise) so
        that other programs see a conflict-free set; otherwise the plain
        paths go on the clipboard, with no source base folder so that
        Paste drops each one directly into the target."""
        if self._snapshot_blocks(pane, what="Copy flat"):
            return
        selected_items = pane.tree.selectedItems()
        if not selected_items:
            QMessageBox.warning(self, "Selection Error", "No items selected.")
            return
        paths = self._dedupe_nested_paths([item.data(0, PATH_ROLE) for item in selected_items])
        names = self._unique_flat_names(paths)
        self._cleanup_flat_stage()
        staged_dir = None
        if any(names[i] != os.path.basename(p) for i, p in enumerate(paths)):
            staged_dir = tempfile.mkdtemp(prefix="dircomp_flat_")
            self._flat_stage_dir = staged_dir
            atexit.register(shutil.rmtree, staged_dir, True)
            error = None
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                paths = [self._stage_flat_item(p, os.path.join(staged_dir, names[i])) for i, p in enumerate(paths)]
            except OSError as e:
                error = e
            finally:
                QApplication.restoreOverrideCursor()
            if error is not None:
                self._cleanup_flat_stage()
                QMessageBox.warning(self, "Copy flat", f"Could not prepare the items: {error}")
                return
        self._set_clipboard_paths(paths, cut=False, base_dir=staged_dir)
        self._clear_cut_marks()

    @staticmethod
    def _unique_flat_names(paths) -> list:
        """One name per path, same order: the basename, with " (n)" added
        (before the extension, for files) to later ones sharing it."""
        used = {}
        result = []
        for p in paths:
            name = os.path.basename(os.path.normpath(p))
            candidate = name
            if candidate.lower() in used:
                stem, ext = (name, "") if os.path.isdir(p) else os.path.splitext(name)
                n = used[name.lower()]
                while True:
                    n += 1
                    candidate = f"{stem} ({n}){ext}"
                    if candidate.lower() not in used:
                        break
                used[name.lower()] = n
            used.setdefault(candidate.lower(), 0)
            result.append(candidate)
        return result

    @staticmethod
    def _stage_flat_item(src, dest):
        """Hard-link (or copy) `src` to `dest`; folders are rebuilt the
        same way. Returns dest."""
        def link_or_copy(s, d, **_kw):
            try:
                os.link(s, d)
            except OSError:
                shutil.copy2(s, d)
            return d
        if os.path.isdir(src):
            shutil.copytree(src, dest, copy_function=link_or_copy, symlinks=True)
        else:
            link_or_copy(src, dest)
        return dest

    def _cleanup_flat_stage(self):
        stage = getattr(self, "_flat_stage_dir", None)
        if stage:
            shutil.rmtree(stage, ignore_errors=True)
            self._flat_stage_dir = None

    def _set_clipboard_paths(self, paths, cut: bool, base_dir):
        self._clipboard_source_base_dir = base_dir
        self._clipboard_mirror = None
        urls = [QUrl.fromLocalFile(p) for p in paths]
        mime = QMimeData()
        mime.setUrls(urls)
        op = b"cut" if cut else b"copy"
        uri_lines = "\n".join(u.toString() for u in urls)
        mime.setData(GNOME_COPIED_FILES_MIME, op + b"\n" + uri_lines.encode("utf-8"))
        QApplication.clipboard().setMimeData(mime)

    def _do_copy_or_cut(self, pane: DirectoryPane, cut: bool):
        if self._snapshot_blocks(pane, what="Cut/Copy"):
            return
        self._cleanup_flat_stage()
        selected_items = pane.tree.selectedItems()
        if not selected_items:
            QMessageBox.warning(self, "Selection Error", "No items selected.")
            return

        base_dir = pane.entry.text()
        file_paths = [item.data(0, PATH_ROLE) for item in selected_items]
        self._clipboard_source_base_dir = base_dir
        self._note_clipboard_source(pane, file_paths)
        urls = [QUrl.fromLocalFile(p) for p in file_paths]

        mime = QMimeData()
        mime.setUrls(urls)
        op = b"cut" if cut else b"copy"
        uri_lines = "\n".join(u.toString() for u in urls)
        mime.setData(GNOME_COPIED_FILES_MIME, op + b"\n" + uri_lines.encode("utf-8"))
        QApplication.clipboard().setMimeData(mime)

        # Clear any previous cut marks before applying a new state.
        self._clear_cut_marks()
        if cut:
            self._cut_source_pane = pane
            self._cut_paths = {p for p in file_paths if p}
            for item in selected_items:
                self._set_item_cut_font(item, True)

    def delete_selected(self, pane: DirectoryPane):
        if self._snapshot_blocks(pane, what="Delete"):
            return
        if not SEND2TRASH_AVAILABLE:
            QMessageBox.warning(
                self, "Delete",
                "The 'send2trash' package is not installed.\n"
                "Install it with:  pip install send2trash",
            )
            return

        selected_items = pane.tree.selectedItems()
        if not selected_items:
            QMessageBox.warning(self, "Selection Error", "No items selected.")
            return

        paths = [item.data(0, PATH_ROLE) for item in selected_items]
        # Selecting a whole matched folder (Matching/Missing/Select All
        # with select_subtree=True) leaves every item inside it
        # individually selected too -- see
        # SelectionMixin._set_whole_subtree_selected -- so the raw
        # selection can contain both a folder and its own descendants.
        # Deleting each one independently would send the folder to
        # trash, then immediately fail trying to trash the now-gone
        # children underneath it: same end result, spurious "errors"
        # reported for a delete that actually fully succeeded. Only the
        # outermost selected item along each branch needs to actually be
        # deleted; _transfer_paths already relies on the same dedup for
        # copy/move.
        paths = self._dedupe_nested_paths(paths)

        # Windows: the Recycle Bin can't take an item with a path of 260+
        # characters (or with such a path inside it) -- Windows would
        # delete it for good, so ask first (see trash_compat).
        permanent, to_stash = [], []
        undo_on = self._undo_recording()
        # Synchronize Views (Compare Folders): the other pane's copies too,
        # with a warning of its own instead of the plain question below.
        in_folders = undo_on and bool(getattr(self, "_undo_always_folders", False))
        matches = self._confirm_mirror_delete(
            pane, paths, f"DirComp's undo folder ({self._undo_folder_name()})" if in_folders else "the trash")
        if matches is None:
            return
        confirmed = matches is not False
        paths = paths + (matches or [])
        # Settings -> Undo -> "Always use DirComp undo folders": every item
        # goes to its drive's undo folder instead (no Recycle Bin, so no
        # long-path question either); those that can't go there fall back
        # to the trash below.
        if in_folders:
            to_stash, paths = paths, []
            n = len(to_stash)
            choice = QMessageBox.Yes if confirmed else QMessageBox.question(
                self, "Delete",
                f"Move {n} item{'' if n == 1 else 's'} to DirComp's undo folder "
                f"({self._undo_folder_name()})?",
                QMessageBox.Yes | QMessageBox.No,
            )
            if choice != QMessageBox.Yes:
                return
        long_paths = [p for p in paths if too_long_for_trash(p)]
        if long_paths:
            n = len(long_paths)
            names = "\n".join(os.path.basename(p) for p in long_paths[:10])
            if n > 10:
                names += f"\n... and {n - 10} more"
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Warning)
            box.setWindowTitle("Paths too long for the Recycle Bin")
            box.setText(
                f"{n} of the {len(paths)} selected item{'' if len(paths) == 1 else 's'} "
                f"{'has a path' if n == 1 else 'have paths'} of 260 characters or more "
                "(or something inside with one).\n\n"
                "Windows can't put these in the Recycle Bin. "
                + ("They can go to DirComp's undo folder on their drive instead "
                   f"({self._undo_folder_name()}), so Undo can bring them back, "
                   "or be deleted permanently.\n\n"
                   if undo_on else
                   "With Undo off (Settings -> Undo) they can only be deleted "
                   "permanently.\n\n")
                + names
                + ("\n\nTip: Settings -> Undo -> \"Always use DirComp undo folders\" sends every "
                   "Delete to the undo folders, without this question." if undo_on else "")
                + ("\n\nWindows' \"long paths\" option (LongPathsEnabled) seems to be off on this "
                   "PC, so moving or deleting these may fail too. It can be turned on in the "
                   "Group Policy editor or the registry (needs admin rights)."
                   if windows_long_paths_enabled() is False else ""))
            stash_btn = (box.addButton("Move them to the undo folder", QMessageBox.AcceptRole)
                         if undo_on else None)
            delete_btn = box.addButton("Delete them permanently", QMessageBox.DestructiveRole)
            skip_btn = box.addButton("Skip them", QMessageBox.RejectRole)
            box.addButton(QMessageBox.Cancel)
            box.setDefaultButton(stash_btn or skip_btn)
            box.exec()
            clicked = box.clickedButton()
            if clicked is delete_btn:
                permanent = long_paths
            elif stash_btn is not None and clicked is stash_btn:
                to_stash = long_paths
            elif clicked is not skip_btn:
                return
            paths = [p for p in paths if p not in long_paths]
            if not paths and not permanent and not to_stash:
                return

        if paths and not confirmed:
            also = (f"\n(And delete {len(permanent)} permanently.)" if permanent else
                    f"\n(And move {len(to_stash)} to the undo folder.)" if to_stash else "")
            choice = QMessageBox.question(
                self, "Move to Trash",
                f"Move {len(paths)} item{'' if len(paths) == 1 else 's'} to trash?" + also,
                QMessageBox.Yes | QMessageBox.No,
            )
            if choice != QMessageBox.Yes:
                return

        self._begin_timed_operation(pane)
        errors = []
        deleted_count = 0
        actions = []
        # Too long for the Recycle Bin (or "Always use DirComp undo
        # folders"): into the drive's undo folder (the same one Sync's
        # overwritten files go to -- see undo_folders). Those that can't go
        # there go to the trash instead (send2trash refuses long paths).
        stash = None
        if to_stash:
            stash = undo_folders.UndoStash(time.time_ns(), self._undo_folder_name(),
                                           int(getattr(self, "_undo_external_mode", 0)))
            for path in to_stash:
                saved = None
                try:
                    saved = stash.stash(os.path.normpath(path))
                except OSError:
                    pass
                if saved is None or saved.get("skip"):
                    paths.append(path)
                    continue
                deleted_count += 1
                self._cache_path_deleted(path)
                actions.append({"k": "stash", "path": path, "backup": saved["stash"],
                                "size": saved.get("size", 0)})
        # Undo: where each item lands in the trash (see trash_restore).
        watch = trash_restore.TrashWatch(paths) if trash_restore.SUPPORTED else None
        trashed = []
        for path in paths:
            try:
                send2trash(path)
                deleted_count += 1
                trashed.append(path)
                self._cache_path_deleted(path)
            except Exception as e:
                errors.append(f"{os.path.basename(path)}: {e}")
        for path in permanent:
            try:
                delete_permanently(path)
                deleted_count += 1
                self._cache_path_deleted(path)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{os.path.basename(path)}: {e}")
        if watch is not None and trashed:
            found = watch.match(trashed)
            for path in trashed:
                hit = found.get(path)
                if hit:
                    # Its size, for Settings -> Undo's "kept in the trash".
                    actions.append({"k": "trash", "path": path, "data": hit[0], "info": hit[1],
                                    "size": undo_folders.item_size(hit[0])})
                else:
                    errors.append(f"{os.path.basename(path)}: deleted, but not found in the "
                                  "trash, so Undo can't bring it back.")
        # Nothing to undo if none of them was found in the trash.
        if actions:
            n = len(actions)
            self._undo_record("delete", f"Delete {n} item{'s' if n != 1 else ''}"
                              + (" (both panes)" if matches else ""), actions,
                              backup_dirs=stash.session_dirs if stash else None,
                              extra={"bytes_by_undo_dir": stash.bytes_by_undo_dir} if stash else None)
        elif stash is not None:
            for d in stash.session_dirs:
                shutil.rmtree(d, ignore_errors=True)

        if pane is self._cut_source_pane or (matches and self._cut_source_pane is not None):
            self._clear_cut_marks()

        self.update_listings(initiating_pane=pane)
        self._show_result_count(deleted_count)

        if errors:
            QMessageBox.warning(self, "Delete completed with errors", "\n".join(errors))

    def _check_space_for_transfer(self, paths, dest_dir, move: bool) -> bool:
        """Warn if the destination drive doesn't have enough free space.
        Returns True if the transfer should proceed.

        A same-drive move is just a relocation (no extra space needed), so
        only cross-drive moves and all copies count toward the total."""
        try:
            dest_dev = os.stat(dest_dir).st_dev
        except OSError:
            return True

        needed = 0
        for src in paths:
            try:
                src_dev = os.stat(src).st_dev
            except OSError:
                continue
            if move and src_dev == dest_dev:
                continue
            needed += self._path_size(src)

        if needed == 0:
            return True

        try:
            free = shutil.disk_usage(dest_dir).free
        except OSError:
            return True

        if needed <= free:
            return True

        msg = QMessageBox(self)
        msg.setIcon(QMessageBox.Warning)
        msg.setWindowTitle("Insufficient Space")
        msg.setText(
            f"This operation needs about {self.format_size(needed)}, but only "
            f"{self.format_size(free)} is free on the destination drive."
        )
        msg.setInformativeText("Continue anyway, or cancel the operation?")
        continue_btn = msg.addButton("Continue", QMessageBox.AcceptRole)
        msg.addButton("Cancel", QMessageBox.RejectRole)
        msg.exec()
        return msg.clickedButton() is continue_btn

    def _safe_rel_root(self, paths, rel_root):
        """Return rel_root if every path in `paths` actually lives under it
        (so relative sub-paths make sense there), otherwise None."""
        if not rel_root or not os.path.isdir(rel_root):
            return None
        rel_root_abs = os.path.abspath(rel_root)
        for p in paths:
            try:
                common = os.path.commonpath([os.path.abspath(p), rel_root_abs])
            except ValueError:
                return None
            if common != rel_root_abs:
                return None
        return rel_root

    def _dedupe_nested_paths(self, paths):
        """Drop any path that's already contained inside another path in
        the same list -- e.g. a folder and one of its own descendants both
        selected at once. Copying/moving the ancestor already carries the
        descendant along, so treating the descendant as a second, separate
        item is redundant and is what caused a spurious "already exists"
        warning: the ancestor's copy would create it first, then the
        descendant's own turn would find it already there."""
        entries = [(p, os.path.normpath(os.path.abspath(p))) for p in paths]
        abs_set = {ap for _, ap in entries}
        result = []
        for p, ap in entries:
            parent = os.path.dirname(ap)
            nested = False
            while parent and parent != os.path.dirname(parent):
                if parent in abs_set:
                    nested = True
                    break
                parent = os.path.dirname(parent)
            if not nested:
                result.append(p)
        return result

    def _enumerate_folders_only(self, paths, recursive, progress=None):
        """Like _enumerate_transfer_items, but folders only, and never
        looks at files at all. With `recursive` on, walks each folder in
        `paths` all the way down, same as a real transfer's own
        enumeration; off, just takes the top-level folders in `paths`
        as-is, without descending into their own subfolders. Returns
        whatever had been found so far if cancelled partway through --
        same convention as _enumerate_transfer_items."""
        dirs = []
        for p in paths:
            if progress is not None and not progress.tick():
                return dirs
            dirs.append(p)
            if not recursive:
                continue
            for root, subdirs, _files in os.walk(p):
                for d in subdirs:
                    if progress is not None and not progress.tick():
                        return dirs
                    dirs.append(os.path.join(root, d))
        return dirs

    def _enumerate_transfer_items(self, paths, progress=None):
        """Recursively walk every path in `paths` (the top-level
        files/folders selected for a transfer) and return (dirs, files):
        every subdirectory found (so empty folders get recreated at the
        destination too, not just the ones that happen to contain a
        file) and every actual file, at any depth. This is what makes
        the progress bar afterward track real work instead of top-level
        item count -- one giant folder used to count as a single tick
        that then sat at the same spot until the whole thing finished;
        now it's counted (and progress reported) file by file.

        `progress`, if given, is ticked once per filesystem entry visited
        -- runs in whatever mode the bar is currently in (typically busy,
        since the total isn't known until this finishes) purely so
        Cancel works and the UI stays responsive during a large scan, not
        to represent a fraction complete. Returns whatever had been
        found so far if cancelled partway through."""
        dirs = []
        files = []
        for p in paths:
            if progress is not None and not progress.tick():
                return dirs, files
            if os.path.isdir(p):
                dirs.append(p)
                for root, subdirs, filenames in os.walk(p):
                    for d in subdirs:
                        if progress is not None and not progress.tick():
                            return dirs, files
                        dirs.append(os.path.join(root, d))
                    for fname in filenames:
                        if progress is not None and not progress.tick():
                            return dirs, files
                        files.append(os.path.join(root, fname))
            else:
                files.append(p)
        return dirs, files

    def _transfer_weights(self, files, dest_dir, move: bool, progress=None):
        """({file: size}, {files whose bytes are really copied}) for a
        transfer's progress bar. A move within one drive is a rename, as
        fast for a huge file as for a tiny one, so its bytes don't count;
        a copy, or a move to another drive, copies every byte."""
        try:
            dest_dev = os.stat(dest_dir).st_dev
        except OSError:
            dest_dev = None
        sizes = {}
        counted = set()
        for f in files:
            if progress is not None and not progress.pump():
                break
            try:
                st = os.stat(f)
            except OSError:
                continue
            sizes[f] = st.st_size
            if not move or dest_dev is None or st.st_dev != dest_dev:
                counted.add(f)
        return sizes, counted

    def _copy_file_in_chunks(self, src, dest, advance, before_replace=None) -> str:
        """Copy `src` to `dest` (contents and metadata, like shutil.copy2)
        a chunk at a time, calling advance(bytes) after each one -- so the
        bar moves during a big file and Cancel is noticed within it.
        Written to a hidden part-file next to `dest` and renamed over it
        only when complete: a Cancel (returns False) or an error removes
        the part-file and leaves any existing `dest` untouched.
        `before_replace()`, if given, runs once the copy is complete, just
        before the rename (Sync sends the old version to the trash there,
        so a cancelled copy never leaves the target missing).

        Overwriting an existing file (no before_replace) on a drive without
        room for the whole new file plus _PART_FILE_MARGIN: the old file is
        rewritten in place instead -- no room needed beyond the size
        difference, but a Cancel midway then leaves it incomplete.

        Returns "done", "cancelled" (nothing changed) or "partial"
        (cancelled while rewriting in place: `dest` is incomplete)."""
        if before_replace is None and os.path.isfile(dest):
            try:
                size = os.path.getsize(src)
                free = shutil.disk_usage(os.path.dirname(dest) or ".").free
            except OSError:
                size, free = 0, None
            if free is not None and free < size + _PART_FILE_MARGIN:
                # Even in place the new file needs the old one's space plus
                # whatever free space is left: if that's not enough, leave
                # the old file alone rather than truncate it and run out.
                if free + os.path.getsize(dest) < size + _IN_PLACE_MARGIN:
                    raise OSError(errno.ENOSPC, "not enough free space to replace it (left unchanged)")
                return self._rewrite_file_in_place(src, dest, advance)
        part = os.path.join(os.path.dirname(dest), f".{os.path.basename(dest)}.dircomp-part")
        try:
            with open(src, "rb") as fin, open(part, "wb") as fout:
                use_sendfile = hasattr(os, "sendfile") and not sys.platform.startswith("win")
                offset = 0
                while True:
                    n = 0
                    if use_sendfile:
                        try:
                            n = os.sendfile(fout.fileno(), fin.fileno(), offset, _CHUNK)
                        except OSError:
                            # Not supported for these files: plain reads
                            # from where sendfile stopped.
                            use_sendfile = False
                            fin.seek(offset)
                            fout.seek(offset)
                            continue
                    else:
                        data = fin.read(_CHUNK)
                        if data:
                            fout.write(data)
                        n = len(data)
                    if n == 0:
                        break
                    offset += n
                    if not advance(n):
                        raise _CopyCancelled()
            shutil.copystat(src, part)
            if before_replace is not None:
                before_replace()
            os.replace(part, dest)
            return "done"
        except _CopyCancelled:
            try:
                os.remove(part)
            except OSError:
                pass
            return "cancelled"
        except Exception:  # OSError, or whatever before_replace raised
            try:
                os.remove(part)
            except OSError:
                pass
            raise

    def _rewrite_file_in_place(self, src, dest, advance) -> str:
        """Overwrite `dest` with `src` in place, in chunks (see
        _copy_file_in_chunks for when): truncating it first frees its old
        space. While running, self._overwriting_in_place names it so the
        Cancel question can warn. "done" or "partial"."""
        self._overwriting_in_place = dest
        try:
            with open(src, "rb") as fin, open(dest, "wb") as fout:
                while True:
                    data = fin.read(_CHUNK)
                    if not data:
                        break
                    fout.write(data)
                    if not advance(len(data)):
                        return "partial"
            shutil.copystat(src, dest)
            return "done"
        finally:
            self._overwriting_in_place = None

    def _transfer_paths(self, paths, dest_dir, move: bool, rel_root=None, progress=None,
                        names=None, overwrite_policy=None):
        """Copy or move each path into dest_dir, confirming before overwrite.
        When rel_root is given, each item's path relative to rel_root is
        preserved under dest_dir -- recreating any subfolders as needed --
        so a nested selection lands in the same relative spot on the other
        side. Without it, items are placed directly in dest_dir by basename.

        Runs in two phases against `progress` (if given): first a full
        recursive enumeration (see _enumerate_transfer_items, busy-mode,
        labelled "Enumerating..."), then the actual copy/move, retargeted
        (see _CancellableProgress.start_phase) to a determinate total and
        ticked once per *file* -- so the bar advances roughly linearly
        with real work even when the selection is a few huge folders,
        instead of stalling at "1 of 3" for the duration of the biggest
        one. Cancelling during either phase stops the transfer; whatever
        was already written stays written.

        An overwrite conflict asks once, with Yes/Yes to All/No/No to
        All/Cancel -- picking a "to All" option then applies silently to
        every later conflict in this same transfer (see
        overwrite_policy), so a huge tree landing on top of itself
        doesn't mean a dialog per file; Cancel stops the whole transfer
        the same as clicking the progress bar's own Cancel button would.

        `names` (no rel_root only): {top-level path: name to give it in
        dest_dir} -- Paste's "Rename" answer to a name conflict (see
        _flat_paste_plan); unlisted items keep their own name.
        `overwrite_policy` presets the "to All" answer (True = overwrite
        without asking, as Paste's "Overwrite" answer does).

        Returns (errors, dest_paths): a list of error strings, and the
        *top-level* destination paths that were actually reached (used to
        auto-select the transferred items afterward)."""
        paths = self._dedupe_nested_paths(paths)
        if not self._check_space_for_transfer(paths, dest_dir, move):
            return [], []
        if progress is not None:
            # Cancel asks first while this runs (see _on_cancel_button_clicked).
            progress.cancel_verb = "moving" if move else "copying"
        try:
            return self._transfer_paths_run(paths, dest_dir, move, rel_root, progress, names, overwrite_policy)
        finally:
            if progress is not None:
                progress.cancel_verb = None

    def _transfer_paths_run(self, paths, dest_dir, move, rel_root, progress, names, overwrite_policy):
        """The body of _transfer_paths (see there)."""
        if progress is not None:
            self._set_transfer_label("Enumerating...")
        dirs, files = self._enumerate_transfer_items(paths, progress=progress)
        if progress is not None and progress.cancelled:
            return [], []

        # The bar counts work, not items: each file's bytes, plus a fixed
        # per-item share (folders included) for the cost of creating it --
        # so a big file moves the bar as it is copied and a run of tiny
        # files still moves it. A move within one drive is only a rename:
        # just the per-item share (see _transfer_weights).
        sizes, byte_counted = self._transfer_weights(files, dest_dir, move, progress)
        if progress is not None and progress.cancelled:
            return [], []
        total_bytes = sum(sizes[f] for f in files if f in byte_counted)
        live = _TransferTally(self, len(dirs) + len(files), total_bytes)
        if progress is not None:
            progress.start_phase(
                max(1, _units(total_bytes) + _ITEM_UNITS * (len(dirs) + len(files))))
            self._set_transfer_label("Moving..." if move else "Copying...")

        def advance(n_bytes=0, item=False) -> bool:
            """Move the bar by `n_bytes` (+ one item's share); False once
            cancelled."""
            live.add(n_bytes, item)
            if progress is None:
                return True
            return progress.advance(_units(n_bytes) + (_ITEM_UNITS if item else 0))

        tops = [os.path.normpath(os.path.abspath(p)) for p in paths]
        # Undo selects these (the items picked, not what is inside them)
        # once they are back where they were.
        for top in tops:
            self._undo_capture_add({"k": "top", "path": top, "move": bool(move)})
        top_names = {}
        for p in paths:
            top = os.path.normpath(os.path.abspath(p))
            top_names[top] = (names or {}).get(p) or os.path.basename(top)

        def dest_for(src):
            if rel_root:
                rel = os.path.relpath(src, rel_root)
            else:
                # No common root: each top-level item lands directly in
                # dest_dir under its own name, carrying whatever it holds
                # (a folder's contents keep their structure inside it).
                asrc = os.path.normpath(os.path.abspath(src))
                rel = os.path.basename(asrc)
                for top in tops:
                    if asrc == top or asrc.startswith(top + os.sep):
                        rel = os.path.join(top_names[top], os.path.relpath(asrc, top)) if asrc != top else top_names[top]
                        break
            return os.path.join(dest_dir, rel)

        errors = []

        # Recreate the directory structure first -- including empty leaf
        # folders, which a plain file-by-file copy would otherwise drop.
        for d in dirs:
            if not advance(item=True):
                break
            dest = dest_for(d)
            try:
                self._makedirs_recorded(dest)
            except OSError as e:
                errors.append(f"{d}: {e}")

        # None = ask on the next conflict; True/False = "to All" was
        # already picked once this transfer (or preset by the caller), so
        # every later conflict is resolved silently the same way.

        moved_files = []
        transferred = []  # (src, dest) pairs, for the hash cache
        for src in files:
            if progress is not None and progress.cancelled:
                break
            # This file's own share of the bar, unless it ends up moved
            # or copied below (which advances it chunk by chunk instead).
            pending_bytes = sizes.get(src, 0) if src in byte_counted else 0
            if not advance(item=True):
                break
            if not os.path.exists(src):
                errors.append(f"{src} (not found)")
                continue

            dest = dest_for(src)
            if os.path.abspath(src) == os.path.abspath(dest):
                advance(pending_bytes)
                continue

            dest_parent = os.path.dirname(dest)
            if dest_parent and not os.path.isdir(dest_parent):
                try:
                    self._makedirs_recorded(dest_parent)
                except OSError as e:
                    errors.append(f"{dest_parent}: {e}")
                    continue

            replaced = os.path.exists(dest)
            backup = None  # where the replaced item was kept, for Undo
            if replaced:
                if overwrite_policy is None:
                    choice = QMessageBox.question(
                        self, "Overwrite?",
                        f"'{os.path.basename(dest)}' already exists in\n{os.path.dirname(dest)}\n\nOverwrite it?",
                        QMessageBox.Yes | QMessageBox.YesToAll | QMessageBox.No
                        | QMessageBox.NoToAll | QMessageBox.Cancel,
                    )
                    if choice == QMessageBox.Cancel:
                        if progress is not None:
                            progress.cancelled = True
                        break
                    if choice == QMessageBox.YesToAll:
                        overwrite_policy = True
                    elif choice == QMessageBox.NoToAll:
                        overwrite_policy = False
                    overwrite = choice in (QMessageBox.Yes, QMessageBox.YesToAll)
                else:
                    overwrite = overwrite_policy
                if not overwrite:
                    advance(pending_bytes)
                    continue
                # A file copied in chunks (see _copy_file_in_chunks)
                # replaces the old one only once complete, so a Cancel
                # midway leaves the old file as it was: keep it until then.
                # Undo mode Full: the old item goes to its drive's undo
                # folder instead of away (see UndoOpsMixin._undo_backup).
                if not (pending_bytes >= _CHUNK_MIN and os.path.isfile(dest)):
                    backup = self._undo_backup(dest)
                    try:
                        if backup is None or backup.get("not_kept"):
                            if os.path.isdir(dest):
                                shutil.rmtree(dest)
                            else:
                                os.remove(dest)
                    except OSError as e:
                        errors.append(f"{dest}: {e}")
                        advance(pending_bytes)
                        continue

            try:
                if pending_bytes >= _CHUNK_MIN:
                    # Big file, really copied (a copy, or a move to
                    # another drive): in chunks, the bar moving with it.
                    # Replacing one with Undo mode Full: the old version
                    # goes to the undo folder once the new one is complete.
                    before = None
                    if replaced and os.path.isfile(dest) and self.__dict__.get("_undo_stash") is not None:
                        held = {}
                        before = lambda d=dest, h=held: h.update(self._undo_backup(d) or {})
                    status = self._copy_file_in_chunks(src, dest, advance, before_replace=before)
                    if before is not None:
                        backup = held or None
                    if status == "partial":
                        errors.append(f"{dest}: cancelled while overwriting -- this file is incomplete")
                    if status != "done":
                        break  # cancelled midway (a part-file copy is removed)
                    if move:
                        os.remove(src)
                else:
                    if move:
                        shutil.move(src, dest)
                    else:
                        shutil.copy2(src, dest)
                    advance(pending_bytes)
            except OSError as e:
                errors.append(f"{src}: {e}")
                advance(pending_bytes)
                continue
            moved_files.append(src)
            transferred.append((src, dest))
            # Undo: a move goes back, a new copy goes to the trash; what
            # an overwrite replaced is gone (Undo reports it).
            if replaced:
                self._undo_capture_add({"k": "overwrite", "src": src, "dest": dest, "move": bool(move),
                                        **(backup or {}), **self._undo_file_stamp(dest)})
            else:
                self._undo_capture_add({"k": "move" if move else "copy", "src": src, "dest": dest,
                                        **self._undo_file_stamp(dest)})

        # Keep the hash cache right: moved files take their hashes along,
        # copies inherit them when size and date are equal.
        if transferred:
            if move:
                self._cache_files_moved(transferred)
            else:
                self._cache_files_copied(transferred)

        if move:
            # The directories themselves were recreated at the
            # destination up front, but the *source* copies are only
            # emptied out as their files get moved above -- clean up
            # whatever's now-empty on the source side, deepest first, so
            # a moved folder doesn't leave a hollow shell behind. Left
            # alone (silently) if something inside failed to move, or
            # wasn't part of this transfer to begin with.
            for d in sorted(dirs, key=len, reverse=True):
                try:
                    os.rmdir(d)
                    self._undo_capture_add({"k": "rmdir_src", "path": d})
                except OSError:
                    pass

        moved_set = set(moved_files)
        dest_paths = []
        for p in paths:
            if os.path.isdir(p):
                dest_paths.append(dest_for(p))
            elif p in moved_set:
                dest_paths.append(dest_for(p))
        return errors, dest_paths

    def rename_selected(self, pane: DirectoryPane):
        """Rename the single selected item. With Synchronize Views on,
        also renames its counterpart on the other pane -- found by the
        same relative path under that pane's own root, the same
        correspondence Make New Folder and the Select-group searches
        use -- if one exists there. More than one item selected: the
        batch rename dialog (_batch_rename)."""
        if self._snapshot_blocks(pane, what="Rename"):
            return
        # With Recursive Folder Selections a selected folder brings all
        # of its contents into the selection: that still counts as one
        # item (the folder) to rename.
        selected = self._rename_candidates(pane)
        if len(selected) > 1:
            self._batch_rename(pane, selected)
            return
        selected = [p for p, _d in selected]
        if len(selected) != 1:
            QMessageBox.warning(self, "Rename", "Select an item to rename.")
            return

        old_path = selected[0]
        if not old_path or not os.path.exists(old_path):
            QMessageBox.warning(self, "Rename", "That item no longer exists.")
            return
        old_name = os.path.basename(old_path)

        name, ok = QInputDialog.getText(self, "Rename", "New name:", text=old_name)
        if not ok:
            return
        name = name.strip()
        if not name or name == old_name:
            return
        if os.sep in name or (os.altsep and os.altsep in name):
            QMessageBox.warning(self, "Rename", "Name can't contain a path separator.")
            return

        new_path = os.path.join(os.path.dirname(old_path), name)
        if os.path.exists(new_path):
            QMessageBox.warning(self, "Rename", f"'{name}' already exists here.")
            return

        targets = [(pane, old_path, new_path)]
        # Compare Folders only: in the other modes the right pane's folder
        # isn't on screen.
        if self._dual_pane_enabled and self._synchronize_views_enabled():
            base_dir = pane.entry.text()
            other_pane = self.right if pane is self.left else self.left
            other_base = other_pane.entry.text()
            if other_base and os.path.isdir(other_base) and self._safe_rel_root([old_path], base_dir):
                other_old_path = os.path.join(other_base, os.path.relpath(old_path, base_dir))
                if os.path.exists(other_old_path):
                    other_new_path = os.path.join(os.path.dirname(other_old_path), name)
                    if not os.path.exists(other_new_path):
                        targets.append((other_pane, other_old_path, other_new_path))

        errors = []
        renamed = []
        undo_actions = []
        for p, src, dest in targets:
            try:
                os.rename(src, dest)
                renamed.append((p, dest))
                undo_actions.append(self._rename_undo_action(src, dest))
                self._cache_path_renamed(src, dest)
            except OSError as e:
                errors.append(f"{src}: {e}")
        if undo_actions:
            label = f"Rename '{old_name}' to '{name}'"
            if len(undo_actions) > 1:
                label += " (both panes)"
            self._undo_record("rename", label, undo_actions)

        if pane is self._cut_source_pane:
            self._clear_cut_marks()

        self.update_listings(initiating_pane=pane)
        for p, dest in renamed:
            self._select_paths_in_tree(p.tree, [dest])

        if errors:
            QMessageBox.warning(self, "Rename completed with errors", "\n".join(errors))

    def _rename_candidates(self, pane: DirectoryPane):
        """[(path, is_dir)] of what Rename acts on, in Treeview order:
        the items the user picked -- with Recursive Folder Selections on,
        a selected folder's contents (selected along with it) are left
        out, so only the folder itself counts."""
        def position(item):
            rows = []
            while item is not None:
                parent = item.parent()
                rows.append(parent.indexOfChild(item) if parent is not None
                            else pane.tree.indexOfTopLevelItem(item))
                item = parent
            return rows[::-1]
        entries = {}
        for it in pane.tree.selectedItems():
            path = it.data(0, PATH_ROLE)
            if path and path not in entries:
                entries[path] = (position(it), bool(it.data(0, IS_DIR_ROLE)))
        paths = list(entries)
        cb = getattr(self, "recursive_folder_contents_cb", None)
        if cb is None or cb.isChecked():
            paths = self._dedupe_nested_paths(paths)
        paths.sort(key=lambda p: entries[p][0])
        return [(p, entries[p][1]) for p in paths]

    def _batch_rename(self, pane: DirectoryPane, candidates):
        """Rename several items at once through BatchRenameDialog (see
        batch_rename for the rules and checks). With Synchronize Views on,
        optionally also their counterparts in the other pane (same
        relative path). One undo entry for all of it."""
        other_pane = self.right if pane is self.left else self.left
        base_dir = pane.entry.text()
        other_base = other_pane.entry.text()
        # Counterparts can be renamed whenever two different real folders
        # are loaded; the option starts on with Synchronize Views on.
        other_ok = (self._dual_pane_enabled and bool(other_base)
                    and os.path.isdir(other_base) and not getattr(other_pane, "snapshot_file", None)
                    and os.path.normpath(other_base) != os.path.normpath(base_dir))

        def counterpart(path):
            if not self._safe_rel_root([path], base_dir):
                return None
            other = os.path.join(other_base, os.path.relpath(path, base_dir))
            return other if os.path.lexists(other) else None

        def build_plan(rules, kinds, also_other):
            wanted = [(p, d) for p, d in candidates
                      if kinds == KIND_BOTH or d == (kinds == 1)]
            plan, error = batch_rename.make_plan(wanted, rules)
            if also_other and other_ok:
                # Each counterpart right after its own item, so the
                # preview pairs them up (OtherPaneItem: tinted rows).
                paired = []
                for it in plan.items:
                    paired.append(it)
                    other = counterpart(it.path)
                    if other is None:
                        continue
                    name = it.new_name if not it.problem else os.path.basename(other)
                    paired.append(batch_rename.Item(other, os.path.isdir(other), new_name=name, other_pane=True))
                plan.items = paired
            batch_rename.check_plan(plan, rules.ignore_windows)
            return plan, error

        def root_of(path):
            for root in (base_dir, other_base):
                if root and self._safe_rel_root([path], root):
                    return root
            return ""

        state = getattr(self, "_batch_rename_state", None) or {}
        # Files / Folders / Both: from what is selected.
        n_files = sum(1 for _p, d in candidates if not d)
        kinds = KIND_BOTH if 0 < n_files < len(candidates) else (0 if n_files else 1)
        dialog = BatchRenameDialog(
            self, len(candidates), build_plan,
            rules=state.get("rules") or batch_rename.Rules(), kinds=kinds,
            other_pane_available=other_ok, also_other=self._synchronize_views_enabled(), root_of=root_of)
        accepted = dialog.exec() == QDialog.Accepted
        # Remembered for the next batch rename (this session only).
        self._batch_rename_state = {"rules": dialog.rules()}
        if not accepted:
            return
        plan = dialog.plan
        done, errors = batch_rename.execute(plan, on_renamed=self._cache_path_renamed)
        if done:
            n = len(done)
            self._undo_record("batch_rename", f"Batch rename {n} item{'s' if n != 1 else ''}",
                              [self._rename_undo_action(old, new) for old, new in done])
        if self._cut_source_pane is not None:
            self._clear_cut_marks()
        self.update_listings(initiating_pane=pane)
        # Select the renamed items (only the top ones: a renamed folder's
        # renamed contents are inside it).
        final = [new for _old, new in done]
        for p in (pane, other_pane):
            root = p.entry.text()
            mine = [f for f in final if root and self._safe_rel_root([f], root)]
            if mine:
                self._select_paths_in_tree(p.tree, self._dedupe_nested_paths(mine))
        if errors:
            QMessageBox.warning(self, "Batch rename completed with errors", "\n".join(errors[:30]))

    def create_new_folder(self, pane: DirectoryPane, parent_dir: "str | None" = None):
        """Create a new folder in `parent_dir` -- the right-click menu's
        current folder -- or, None, in `pane`'s own folder (the File Op
        button). With Synchronize Views on, also creates one of the same
        name at the same relative place in the other pane, if that folder
        exists there."""
        if self._snapshot_blocks(pane, what="New Folder"):
            return
        root = self._pane_root_dir(pane)
        current_dir = parent_dir or root
        if not current_dir or not os.path.isdir(current_dir):
            QMessageBox.warning(self, "New Folder", "Select a valid directory first.")
            return

        name, ok = QInputDialog.getText(self, "New Folder", "Folder name:")
        if not ok:
            return
        name = name.strip()
        if not name:
            return
        if os.sep in name or (os.altsep and os.altsep in name):
            QMessageBox.warning(self, "New Folder", "Folder name can't contain a path separator.")
            return

        targets = [(pane, current_dir)]
        # Compare Folders only, like Rename's.
        if self._dual_pane_enabled and self._synchronize_views_enabled():
            other_pane = self.right if pane is self.left else self.left
            other_dir = other_pane.entry.text()
            if other_dir and current_dir != root:
                # Same relative place as in this pane (Rename's rule).
                other_dir = (os.path.join(other_dir, os.path.relpath(current_dir, root))
                             if self._safe_rel_root([current_dir], root) else None)
            if other_dir and os.path.isdir(other_dir):
                targets.append((other_pane, other_dir))

        errors = []
        created = []
        for p, d in targets:
            new_path = os.path.join(d, name)
            if os.path.exists(new_path):
                errors.append(f"'{name}' already exists in {d}.")
                continue
            try:
                os.makedirs(new_path)
                created.append((p, new_path))
            except OSError as e:
                errors.append(f"{new_path}: {e}")
        if created:
            self._undo_record("transfer", f"New Folder '{name}'" + (" (both panes)" if len(created) > 1 else ""),
                              [{"k": "mkdir", "path": path} for _p, path in created])

        self.update_listings(initiating_pane=pane)
        for p, path in created:
            self._select_paths_in_tree(p.tree, [path])

        if errors:
            QMessageBox.warning(self, "New Folder", "\n".join(errors))

    def transfer_between_panes(self, source_pane: DirectoryPane, dest_pane: DirectoryPane, move: bool):
        if self._snapshot_blocks(source_pane, dest_pane, what="Copy/Move"):
            return
        selected_items = source_pane.tree.selectedItems()
        if not selected_items:
            QMessageBox.warning(self, "Selection Error", "No items selected.")
            return

        dest_dir = dest_pane.entry.text()
        if not dest_dir or not os.path.isdir(dest_dir):
            QMessageBox.warning(self, "Transfer", "Select a valid destination directory first.")
            return

        src_dir = source_pane.entry.text()
        paths = [item.data(0, PATH_ROLE) for item in selected_items]
        rel_root = self._safe_rel_root(paths, src_dir)

        progress = self._start_transfer_progress(label="Enumerating...", pane=source_pane)
        errors, dest_paths = [], []
        self._undo_capture_begin()
        try:
            try:
                errors, dest_paths = self._transfer_paths(paths, dest_dir, move=move, rel_root=rel_root,
                                                          progress=progress)
            finally:
                n = len(self._dedupe_nested_paths(paths))
                self._undo_capture_commit(f"{'Move' if move else 'Copy'} {n} item{'s' if n != 1 else ''} "
                                          f"to {os.path.basename(os.path.normpath(dest_dir)) or dest_dir}")

            if move and source_pane is self._cut_source_pane:
                self._clear_cut_marks()

            self._update_listings_after_transfer(progress)

            # Keep the same bar/Cancel running through the "select what
            # was just transferred" step too, rather than resetting to
            # 0% right after the copy/move and then applying the
            # selection in one silent, uncancellable pass -- see
            # _select_paths_in_tree's progress parameter. Sized to the
            # destination tree's own item count (what the walk actually
            # has to visit), not dest_paths' length (what it's looking
            # for).
            if not progress.cancelled and dest_paths:
                self._set_transfer_label("Selecting...")
                progress.start_phase(sum(1 for _ in self._iter_items(dest_pane.tree)) or None)
                # auto_expand matches the Select group's own searches
                # (see SelectionMixin._run_select) instead of always
                # expanding regardless of that setting, and the same
                # "go look at what just got selected" scroll those get
                # too -- a paste landing a bunch of newly-selected items
                # somewhere off-screen in the destination pane used to
                # leave the user with no visual confirmation anything
                # actually arrived without scrolling to find it by hand.
                self._select_paths_in_tree(
                    dest_pane.tree, dest_paths, progress=progress,
                    auto_expand=self._expand_folders_matching_selection_enabled(),
                )
                self._scroll_tree_to_first_selected(dest_pane.tree)

            # A copy (not a move) leaves the source items themselves
            # untouched -- update_listings() above just rebuilt the
            # source tree from scratch (fresh QTreeWidgetItems, nothing
            # selected), so without this the source selection would
            # simply vanish even though every one of those items is
            # still sitting right there. Restore it to what it was
            # before the copy, same paths (`paths`, captured above --
            # still valid, since nothing was removed). Skipped for a
            # move (those paths are gone from the source now, there's
            # nothing to reselect) and while Synchronize Views is on
            # (its own selection-mirroring already governs what the
            # source pane ends up showing as selected; layering this on
            # top would fight it rather than complement it).
            if not move and not self._synchronize_views_enabled() and not progress.cancelled and paths:
                self._set_transfer_label("Reselecting source...")
                progress.start_phase(sum(1 for _ in self._iter_items(source_pane.tree)) or None)
                self._select_paths_in_tree(source_pane.tree, paths, progress=progress)
        finally:
            # Append the duration to whichever side(s) actually ended up
            # with a fresh update_selection_count breakdown above,
            # rather than the old _finish_transfer_progress(result_
            # count=len(selected_items)) call this replaces: that
            # overwrote source_pane's own label (self._active_status_
            # label stays pointed there the whole way through, from
            # _start_transfer_progress(..., pane=source_pane) at the
            # top -- nothing above retargets it) with a generic "N
            # items (duration)" -- discarding whatever "Reselecting
            # source..." had just written there -- while dest_pane's own
            # "N selected, X files, Y folders, <size>" breakdown (from
            # the "Selecting..." step above) was left with no timing
            # attached to it at all.
            self._finish_transfer_progress()
            appended = False
            if not progress.cancelled and dest_paths:
                self._active_status_label = self._selection_label_for_pane(dest_pane)
                self._append_operation_duration()
                appended = True
            if not move and not self._synchronize_views_enabled() and not progress.cancelled and paths:
                self._active_status_label = self._selection_label_for_pane(source_pane)
                self._append_operation_duration()
                appended = True
            if not appended:
                # Cancelled, or nothing actually ended up transferred --
                # neither branch above had a fresh breakdown to attach
                # the timing to, so fall back to the old generic
                # count/duration message rather than leaving the label
                # stuck on stale "Enumerating.../Copying..." text.
                self._show_result_count(len(dest_paths), pane=source_pane)

        if errors:
            QMessageBox.warning(self, "Transfer completed with errors", "\n".join(errors))

    def paste_from_clipboard(self, pane: DirectoryPane, target_dir: "str | list | None" = None,
                             keep_path: bool = True):
        if self._snapshot_blocks(pane, what="Paste"):
            return
        # target_dir: where to paste -- one folder, or a list of them (the
        # right-click menu passes the folders its paste rule works out; with
        # more than one, the person is asked to confirm first); None = the
        # pane's own folder, as the Clipboard group's Paste buttons do.
        # keep_path (Relative Paste): each item lands at the same place
        # relative to the folder it was copied from; off (Paste), every item
        # goes directly into the target, as in a file explorer -- with one
        # question first if names are already taken there (Overwrite /
        # Rename / Cancel, see _flat_paste_plan).
        if isinstance(target_dir, (list, tuple)):
            targets = list(dict.fromkeys(target_dir))
        else:
            targets = [target_dir or pane.entry.text()]
        targets = targets or [pane.entry.text()]
        for base_dir in targets:
            if not base_dir or not os.path.isdir(base_dir):
                QMessageBox.warning(self, "Paste", "Select a valid directory first.")
                return
        base_dir = targets[0]

        clipboard = QApplication.clipboard()
        mime = clipboard.mimeData()

        cut = False
        urls = []
        if mime.hasFormat(GNOME_COPIED_FILES_MIME):
            raw = bytes(mime.data(GNOME_COPIED_FILES_MIME)).decode("utf-8", "replace")
            lines = raw.splitlines()
            if lines:
                cut = lines[0].strip() == "cut"
                urls = [QUrl(u) for u in lines[1:] if u.strip()]
        elif mime.hasUrls():
            urls = mime.urls()

        paths = [u.toLocalFile() for u in urls if u.isLocalFile()]
        if not paths:
            QMessageBox.warning(self, "Paste", "Clipboard has no files to paste.")
            return

        if len(targets) > 1:
            if cut:
                QMessageBox.warning(self, "Paste", "Cut items can only be pasted into one location.")
                return
            answer = QMessageBox.question(
                self, "Paste",
                f"{len(targets)} locations are selected.\n\nPaste into all of them?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return

        mirror_roots = self._clipboard_mirror_roots(pane, paths)
        if keep_path:
            rel_root = self._safe_rel_root(paths, self._clipboard_source_base_dir)
            self._paste_paths(pane, paths, base_dir, cut, rel_root, from_clipboard=True, extra_dirs=targets[1:],
                              mirror_roots=mirror_roots)
            return
        plan = self._flat_paste_plan(paths, targets, cut)
        if plan is None:
            return  # Cancel
        names_by_target, overwrite = plan
        self._paste_paths(pane, paths, base_dir, cut, None, from_clipboard=True, extra_dirs=targets[1:],
                          names_by_target=names_by_target, overwrite_policy=overwrite, mirror_roots=mirror_roots)

    @staticmethod
    def _numbered_name(name: str, is_dir: bool, taken: set) -> str:
        """`name` with " (1)", " (2)", ... added (before the extension, for
        files) -- the first one not in `taken` (normcased names). Same
        numbering as Copy flat (see _unique_flat_names)."""
        stem, ext = (name, "") if is_dir else os.path.splitext(name)
        n = 0
        while True:
            n += 1
            candidate = f"{stem} ({n}){ext}"
            if os.path.normcase(candidate) not in taken:
                return candidate

    def _flat_paste_plan(self, paths, targets, cut: bool):
        """What Paste (items directly into each target folder) does about
        names: returns ({target: {path: new name}}, overwrite_policy), or
        None if cancelled.

        A name already used in the target is a conflict, and one question
        covers them all: Overwrite (files are replaced without asking
        again, folders merged), Rename (" (1)", " (2)", ... as Copy flat
        does), or Cancel. Copying an item into its own folder is always a
        conflict (it can only be pasted renamed: Overwrite leaves it as
        it is); cutting one into its own folder is not (nothing to do).
        Clipboard items that share a name with each other (from different
        folders) are always numbered, without asking: one overwriting the
        other would lose a file, a moved one for good."""
        tops = self._dedupe_nested_paths(paths)
        clashes = {}   # target -> [paths whose name is taken there]
        internal = {}  # target -> [paths sharing a name with an earlier clipboard item]
        taken_by_target = {}
        for t in targets:
            try:
                taken = {os.path.normcase(n) for n in os.listdir(t)}
            except OSError:
                taken = set()
            taken_by_target[t] = taken
            seen = set()
            t_norm = os.path.normcase(os.path.normpath(os.path.abspath(t)))
            for p in tops:
                name = os.path.basename(os.path.normpath(p))
                key = os.path.normcase(name)
                parent = os.path.normcase(os.path.dirname(os.path.normpath(os.path.abspath(p))))
                if key in seen:
                    internal.setdefault(t, []).append(p)
                elif cut and parent == t_norm:
                    pass  # already there: no-op
                elif key in taken:
                    clashes.setdefault(t, []).append(p)
                seen.add(key)

        overwrite = None
        rename = False
        count = sum(len(v) for v in clashes.values())
        if count:
            where = "the destination folder" if len(targets) == 1 else f"the {len(targets)} destination folders"
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Question)
            box.setWindowTitle("Paste")
            box.setText(f"{count} item{'' if count == 1 else 's'} with the same name already "
                        f"exist{'s' if count == 1 else ''} in {where}.")
            box.setInformativeText(
                "Overwrite: replace those files (folders are merged).\n"
                "Rename: paste them as \"name (1)\", \"name (2)\", ...")
            overwrite_btn = box.addButton("Overwrite", QMessageBox.DestructiveRole)
            rename_btn = box.addButton("Rename", QMessageBox.AcceptRole)
            cancel_btn = box.addButton("Cancel", QMessageBox.RejectRole)
            box.setDefaultButton(rename_btn)
            box.setEscapeButton(cancel_btn)
            box.exec()
            clicked = box.clickedButton()
            if clicked is overwrite_btn:
                overwrite = True
            elif clicked is rename_btn:
                rename = True
            else:
                return None

        names_by_target = {}
        for t in targets:
            to_number = set(internal.get(t, []))
            if rename:
                to_number |= set(clashes.get(t, []))
            if not to_number:
                continue
            # Names in use: the folder's own, plus every clipboard item's
            # (so a new number can't land on an item pasted after it).
            taken = set(taken_by_target[t])
            taken |= {os.path.normcase(os.path.basename(os.path.normpath(p))) for p in tops}
            names = {}
            for p in tops:  # clipboard order, so the numbers follow it
                if p in to_number:
                    new = self._numbered_name(os.path.basename(os.path.normpath(p)), os.path.isdir(p), taken)
                    taken.add(os.path.normcase(new))
                    names[p] = new
            names_by_target[t] = names
        return names_by_target, overwrite

    def _on_paths_dropped(self, pane: DirectoryPane, paths, target_dir: str, move: bool, source_tree):
        """Items dragged from one of the file lists and dropped on `pane`
        (see DirDropTreeWidget._internal_drop_plan
        for move/copy and the target): into `target_dir`, or the pane's own
        folder when that is "". Works as Paste does -- items directly into
        the folder by name, the same Overwrite / Rename / Cancel question
        if a name is taken there -- and selects what arrived. Deferred to
        the next event-loop turn so the drag itself finishes first."""
        def run():
            if getattr(self, "active_transfer_progress", None) is not None:
                return
            source_pane = self._pane_for_tree(source_tree)
            if source_pane is None or self._snapshot_blocks(source_pane, pane, what="Copy/Move"):
                return
            base_dir = target_dir or pane.entry.text()
            if not base_dir or not os.path.isdir(base_dir):
                QMessageBox.warning(self, "Copy/Move", "Select a valid destination directory first.")
                return
            plan = self._flat_paste_plan(list(paths), [base_dir], move)
            if plan is None:
                return  # Cancel
            names_by_target, overwrite = plan
            roots = self._mirror_roots(pane) if source_pane is pane else None
            self._paste_paths(pane, list(paths), base_dir, move, None, source_pane=source_pane,
                              names_by_target=names_by_target, overwrite_policy=overwrite,
                              mirror_roots=roots[1:] if roots else None)
        QTimer.singleShot(0, run)

    def _paste_paths(self, pane: DirectoryPane, paths, base_dir: str, cut: bool, rel_root,
                     from_clipboard: bool = False, source_pane: "DirectoryPane | None" = None,
                     extra_dirs=(), names_by_target=None, overwrite_policy=None, mirror_roots=None):
        """Copies (or, `cut`, moves) `paths` into `base_dir` and selects the
        results in `pane` -- the second half of Paste, also used for drops.
        `from_clipboard` clears the clipboard/cut marks after a move; a drop
        passes `source_pane` instead, whose selection is put back after a
        copy (when it is another pane). `extra_dirs`: further folders to copy
        into as well (never with a move). `names_by_target` /
        `overwrite_policy`: Paste's answer to name conflicts, per target
        folder (see _flat_paste_plan / _transfer_paths). `mirror_roots`: set
        when `paths` come from `pane` itself, so that Synchronize Views does
        the same with their counterparts in the other pane (see
        MirrorOpsMixin._mirror_for_transfer); names already taken over there
        are asked about on their own, never overwritten by the answer given
        for this pane."""
        mirror = self._mirror_for_transfer(pane, paths, mirror_roots)
        mirrored = False
        progress = self._start_transfer_progress(label="Enumerating...", pane=pane)
        errors, dest_paths = [], []
        self._undo_capture_begin()
        try:
            try:
                for dest_dir in (base_dir, *extra_dirs):
                    part_errors, part_paths = self._transfer_paths(
                        paths, dest_dir, move=cut, rel_root=rel_root, progress=progress,
                        names=(names_by_target or {}).get(dest_dir), overwrite_policy=overwrite_policy)
                    errors += part_errors
                    dest_paths += part_paths
                    if progress.cancelled:
                        break
                    other_dir = mirror[1](dest_dir) if mirror and mirror[0] else None
                    if other_dir is None:
                        continue
                    try:
                        self._makedirs_recorded(other_dir)
                    except OSError as e:
                        errors.append(f"{other_dir}: {e}")
                        continue
                    names = (names_by_target or {}).get(dest_dir) or {}
                    part_errors, part_paths = self._transfer_paths(
                        list(mirror[0].values()), other_dir, move=cut,
                        rel_root=mirror_roots[1] if rel_root else None, progress=progress,
                        names={match: names[p] for p, match in mirror[0].items() if p in names})
                    errors += part_errors
                    mirrored = mirrored or bool(part_paths)
                    if progress.cancelled:
                        break
            finally:
                n = len(self._dedupe_nested_paths(list(paths)))
                verb = ("Drop-move" if cut else "Drop-copy") if source_pane is not None else ("Cut-paste" if cut else "Paste")
                self._undo_capture_commit(f"{verb} {n} item{'s' if n != 1 else ''} "
                                          f"into {os.path.basename(os.path.normpath(base_dir)) or base_dir}"
                                          + (" (both panes)" if mirrored else ""))

            if cut and from_clipboard:
                QApplication.clipboard().clear()
                self._clear_cut_marks()
            elif cut and self._cut_paths & set(paths):
                # A drag-move of items that were also Cut: they have moved.
                self._clear_cut_marks()

            self._update_listings_after_transfer(progress)

            # See transfer_between_panes -- same reason for keeping this
            # bar/Cancel alive through the post-paste selection step
            # instead of resetting between the copy and this.
            if not progress.cancelled and dest_paths:
                self._set_transfer_label("Selecting...")
                progress.start_phase(sum(1 for _ in self._iter_items(pane.tree)) or None)
                # See transfer_between_panes -- same auto_expand/scroll
                # treatment for a plain Paste's own newly-selected items.
                self._select_paths_in_tree(
                    pane.tree, dest_paths, progress=progress,
                    auto_expand=self._expand_folders_matching_selection_enabled(),
                )
                self._scroll_tree_to_first_selected(pane.tree)
            # A copy leaves the source items where they are, but the
            # refresh above dropped their selection: put it back (a
            # drop from the other pane only, and not while Synchronize
            # Views governs the selections itself).
            if (source_pane is not None and not cut and source_pane.tree is not pane.tree
                    and not self._synchronize_views_enabled() and not progress.cancelled):
                self._set_transfer_label("Reselecting source...")
                progress.start_phase(sum(1 for _ in self._iter_items(source_pane.tree)) or None)
                self._select_paths_in_tree(source_pane.tree, paths, progress=progress)
        finally:
            # Same "keep the breakdown, add the timing" treatment as
            # transfer_between_panes above, rather than the old
            # _finish_transfer_progress(result_count=len(dest_paths))
            # call this replaces (which overwrote pane's own freshly-
            # selected breakdown from the "Selecting..." step with a
            # generic "N items (duration)").
            self._finish_transfer_progress()
            if not progress.cancelled and dest_paths:
                self._active_status_label = self._selection_label_for_pane(pane)
                self._append_operation_duration()
            else:
                # Cancelled, or nothing actually got pasted -- no fresh
                # breakdown to attach the timing to, so fall back to
                # the generic count/duration message.
                self._show_result_count(len(dest_paths), pane=pane)

        if errors:
            QMessageBox.warning(self, "Paste completed with errors", "\n".join(errors))

    def paste_folders_from_clipboard(self, pane: DirectoryPane, target_dirs: "list[str] | None" = None):
        if self._snapshot_blocks(pane, what="Paste Folders"):
            return
        """Paste Folders: like Paste, but recreates only the *directory*
        structure from whatever's cut/copied -- no files. With Recursive
        Folder Selections on, every subfolder at any depth under a
        copied folder is recreated too (still empty); with it off, only
        the top-level folders actually on the clipboard are created,
        exactly as selected -- their own subfolders are left alone.
        Files on the clipboard (and, when not recursing, a folder's
        nested subfolders) are silently skipped rather than erroring.

        `target_dirs`: the folders to paste into (the right-click menu
        passes one per distinct clicked/selected location); None = just
        the pane's own root folder, as the Clipboard group's button does.
        With more than one, the person is asked to confirm first.

        The source folder list is enumerated in full, once, *before*
        anything is created, and then reused for every target -- so
        pasting a folder into itself (or into one of its own subfolders,
        or into a target that's inside another target's copy) can't
        pick up the folders this very operation just made. Never treated
        as a "cut": the originals are left where they are."""
        targets = list(dict.fromkeys(target_dirs or [pane.entry.text()]))
        for t in targets:
            if not t or not os.path.isdir(t):
                QMessageBox.warning(self, "Paste Folders", f"Not a valid directory:\n{t}" if t else "Select a valid directory first.")
                return

        clipboard = QApplication.clipboard()
        mime = clipboard.mimeData()

        urls = []
        if mime.hasFormat(GNOME_COPIED_FILES_MIME):
            raw = bytes(mime.data(GNOME_COPIED_FILES_MIME)).decode("utf-8", "replace")
            lines = raw.splitlines()
            urls = [QUrl(u) for u in lines[1:] if u.strip()]
        elif mime.hasUrls():
            urls = mime.urls()

        paths = [u.toLocalFile() for u in urls if u.isLocalFile()]
        folder_paths = [p for p in paths if os.path.isdir(p)]
        if not folder_paths:
            QMessageBox.warning(self, "Paste Folders", "Clipboard has no folders to paste.")
            return

        if len(targets) > 1:
            answer = QMessageBox.question(
                self, "Paste Folders",
                f"{len(targets)} locations are selected.\n\nPaste the folders into all of them?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return

        rel_root = self._safe_rel_root(folder_paths, self._clipboard_source_base_dir)
        recursive = self._recursive_folder_contents_enabled()
        top_set = set(folder_paths)
        # Synchronize Views, pasted within one pane: the same new folders in
        # the other pane (as New Folder does).
        mirror = self._mirror_for_transfer(pane, folder_paths, self._clipboard_mirror_roots(pane, folder_paths))

        def dest_for(src, base_dir):
            rel = os.path.relpath(src, rel_root) if rel_root else os.path.basename(src)
            return os.path.join(base_dir, rel)

        errors = []
        dest_paths = []
        progress = self._start_transfer_progress(label="Enumerating...", pane=pane)
        self._undo_capture_begin()
        try:
            dirs = self._enumerate_folders_only(folder_paths, recursive, progress=progress)
            if not progress.cancelled:
                progress.start_phase(len(dirs) * len(targets))
                self._set_transfer_label("Creating folders...")
                stop = False
                for base_dir in targets:
                    for d in dirs:
                        if not progress.tick():
                            stop = True
                            break
                        dest = dest_for(d, base_dir)
                        try:
                            self._makedirs_recorded(dest)
                            if d in top_set and dest not in dest_paths:
                                dest_paths.append(dest)
                            other_dest = mirror[1](dest) if mirror else None
                            if other_dest:
                                self._makedirs_recorded(other_dest)
                        except OSError as e:
                            errors.append(f"{d} -> {base_dir}: {e}")
                    if stop:
                        break

            # Not self.update_listings(): a cancelled `progress` would
            # make that refresh abort halfway -- see
            # _update_listings_after_transfer.
            self._update_listings_after_transfer(progress, initiating_pane=pane)
            if dest_paths:
                # Whatever was created is selected -- also after a Cancel,
                # so a half-finished or mistaken paste can be deleted
                # straight away. The previous selection is dropped first
                # so the new folders are the only thing selected. Expands
                # to them only when Recursive Folder Selections + Expand
                # To Selection are both on. The cancelled flag is lifted
                # for the duration (and restored) so the selection step
                # itself can't be cut short by the very Cancel click that
                # stopped the paste.
                was_cancelled = progress.cancelled
                progress.cancelled = False
                try:
                    pane.tree.clearSelection()
                    self._select_paths_in_tree(
                        pane.tree, dest_paths,
                        auto_expand=self._expand_folders_matching_selection_enabled(),
                    )
                    self._scroll_tree_to_first_selected(pane.tree)
                finally:
                    progress.cancelled = was_cancelled
        finally:
            self._undo_capture_commit(f"Paste Folders ({len(folder_paths)} folder{'s' if len(folder_paths) != 1 else ''})")
            self._finish_transfer_progress()
            if dest_paths:
                self._active_status_label = self._selection_label_for_pane(pane)
                self._append_operation_duration()
            else:
                self._show_result_count(len(dest_paths), pane=pane)

        if errors:
            QMessageBox.warning(self, "Paste Folders completed with errors", "\n".join(errors))


def main():
    app = QApplication(sys.argv)
    window = DirectoryComparisonApp()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
