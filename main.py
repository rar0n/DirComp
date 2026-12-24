"""
DirComp - Directory Comparison and Duplicate Finder (PySide6)

Dual-pane directory comparison with a Duplicate Finder mode, hash/fingerprint
comparison, folder snapshots and a Statistics View (the former Timeline
Explorer). Ported from a Tkinter original.

This file is the entry point. It composes DirectoryComparisonApp out of
mixins that each own one concern (see the base classes below), so a change
usually only touches one file. docs/File-structure.txt lists every file with
a short description.

Mixins are listed before QMainWindow in the class bases so their methods
(e.g. resizeEvent/showEvent) take precedence over QMainWindow's defaults in
the MRO.
"""

import time

# Startup time is counted from here, before the (heavy) imports below -- see
# UiBuilderMixin._show_startup_time.
_START = time.perf_counter()

import sys  # noqa: E402 -- after the clock starts, on purpose

from PySide6.QtWidgets import QApplication, QMainWindow, QGroupBox

from panes import DirectoryPane
from progress import _CancellableProgress
from diff_engine import DiffEngineMixin
from settings_search import SettingsSearchMixin
from hash_ops import HashOpsMixin
from hash_compare import HashCompareMixin
from duplicate_ops import DuplicateFinderMixin
from snapshot_ops import SnapshotOpsMixin
from listing_ops import ListingMixin
from selection_ops import SelectionMixin
from transfer_ops import TransferMixin
from sync_views import SyncMixin
from swap_ops import SwapOpsMixin
from sync_ops import FolderSyncMixin
from comparison_copy import ComparisonCopyMixin
from statistics_ops import TimelineOpsMixin
from settings_ops import SettingsMixin, read_startup_colors, read_startup_widget_values
from file_filter_tab import FileFilterTabMixin
from name_filter_ops import NameFilterMixin
from hide_ops import HideOpsMixin
from mirror_ops import MirrorOpsMixin
from link_ops import LinkOpsMixin
from panel_button_ops import PanelButtonsMixin
from panel_visibility import PanelVisibilityMixin
from explorer_mode_ops import ExplorerModeMixin
from gui_access_ops import GuiAccessMixin, apply_startup_font
from context_menu_ops import ContextMenuMixin
from undo_ops import UndoOpsMixin
from date_ops import DateOpsMixin
from ui_builder import UiBuilderMixin, PANE_TIMELINE_HEIGHT
from custom_widgets import install_spinbox_wheel_guard, set_busy_hook
from constants import APP_AUTHOR, APP_NAME, APP_SHORT_NAME, APP_VERSION
from splash import StartupSplash

# Steps the splash's progress bar is sized for: Main tab, the Settings
# tab's five sections, finishing the Main tab, loading settings, opening
# the window -- see UiBuilderMixin._startup_step.
_STARTUP_STEPS = 9


class DirectoryComparisonApp(
    UiBuilderMixin,
    ListingMixin,
    SelectionMixin,
    TransferMixin,
    SyncMixin,
    SwapOpsMixin,
    FolderSyncMixin,
    ComparisonCopyMixin,
    DiffEngineMixin,
    HashOpsMixin,
    HashCompareMixin,
    DuplicateFinderMixin,
    SnapshotOpsMixin,
    TimelineOpsMixin,
    SettingsMixin,
    SettingsSearchMixin,
    FileFilterTabMixin,
    NameFilterMixin,
    HideOpsMixin,
    MirrorOpsMixin,
    LinkOpsMixin,
    PanelButtonsMixin,
    PanelVisibilityMixin,
    ExplorerModeMixin,
    GuiAccessMixin,
    ContextMenuMixin,
    DateOpsMixin,
    UndoOpsMixin,
    QMainWindow,
):
    def __init__(self, splash: "StartupSplash | None" = None):
        super().__init__()
        # Reports each startup stage to the splash (see _startup_step);
        # main() drops it once the window is up, so later rebuilds don't.
        self._startup_splash = splash
        self.setWindowTitle(f"{APP_NAME}  (C) {APP_AUTHOR} {APP_VERSION}")
        # +PANE_TIMELINE_HEIGHT: since each pane grew a timeline panel of
        # roughly that height, start the window that much taller so it
        # doesn't eat into room the file list used to have.
        self.resize(2000, 800 + PANE_TIMELINE_HEIGHT)

        self.left = DirectoryPane()
        self.right = DirectoryPane()

        # Tracks an in-progress "cut" so we can clear the visual mark and
        # the system clipboard once the paste completes. Paths, not tree
        # rows: any list rebuild (New Folder, entering a folder, Refresh)
        # deletes the rows, and the italics are re-applied from these
        # paths as rows are built (see TransferMixin._mark_if_cut).
        self._cut_source_pane = None
        self._cut_paths = set()
        # Base directory the current clipboard contents were copied/cut
        # from, used to preserve relative subfolder structure on paste.
        self._clipboard_source_base_dir = None
        self._flat_stage_dir = None  # temp folder of Copy flat (see copy_flat_to_clipboard)
        # (removed) The "Recursive Folder Contents" checkbox now lives once
        # in the shared File Filter frame -- see _build_filter_frame.
        # "Expand Folders Matching Selection" lives there too now, right of
        # "Recursive Folder Contents" -- it's only meaningful while that's on.

        # Reentrancy guard for "Synchronize Views": prevents a selection,
        # expand/collapse, or scroll change that we're propagating to the
        # other pane from bouncing back and re-triggering itself.
        self._sync_guard = False

        # Set once _build_directory_widgets runs for each side. No longer
        # used to position anything (the old floating Status/Transfer
        # group is gone -- see ui_builder._build_status_line), but kept
        # around in case a future layout piece needs a live reference to
        # each pane's Clipboard group.
        self.left_clipboard_group: QGroupBox | None = None
        self.right_clipboard_group: QGroupBox | None = None
        # Set while a move/paste is in progress, so the central Cancel
        # button has something to flag.
        self.active_transfer_progress: "_CancellableProgress | None" = None

        # Applied *before* _build_ui() rather than left for load_settings
        # (below) to handle -- _build_ui computes every custom button/
        # group-box/spinbox stylesheet from the current QPalette at
        # construction time (see ui_builder._default_button_colors and
        # its Settings-tab counterparts), so building against whatever
        # default palette Qt/the OS hands back, then only correcting the
        # *palette* itself afterward (which is all load_settings's own
        # _apply_theme_palette call does), left every one of those
        # already-baked stylesheets stuck with the wrong shade until
        # something else forced a real _rebuild_ui() -- load_settings
        # only does that when the saved theme actually *differs* from
        # this default, which it normally doesn't. Setting the palette
        # first means the very first _build_ui() already computes every
        # color from the right palette, so nothing downstream needs to
        # correct itself later. The saved theme and the few other saved
        # values a later change of which means a rebuild are read ahead of
        # the rest, so the window is built once.
        self._preload_startup_look()
        self._init_file_filter_state()
        self._apply_theme_palette(self._theme)

        self._build_ui()

        # Restore every saved option/spinbox from the last Save Settings
        # (or a previous session's automatic one) -- quiet=True since a
        # brand new install with nothing saved yet shouldn't announce
        # that on every launch (see SettingsMixin.load_settings).
        self._startup_step("Loading settings")
        self.load_settings(quiet=True)


def main():
    app = QApplication(sys.argv)
    # Spin boxes only take the mouse wheel while focused (see
    # custom_widgets._SpinBoxWheelGuard) -- installed before the window
    # is built so every spin box passes through it.
    install_spinbox_wheel_guard()
    # GUI Accessibility -> GUI font size: the saved theme's, before anything
    # (the splash included) is drawn -- see gui_access_ops.
    apply_startup_font(app, read_startup_widget_values())
    # The splash is drawn in the saved theme's colors (read ahead of the
    # app's own settings load) and kept up for at least
    # StartupSplash.MIN_VISIBLE seconds, so it is seen even on a quick start.
    splash = StartupSplash(APP_SHORT_NAME, f"(C) {APP_AUTHOR}  {APP_VERSION}", _STARTUP_STEPS,
                           read_startup_colors())
    splash.show_centered()
    set_busy_hook(splash.tick)  # long work inside a step moves the bar, answers Cancel
    window = DirectoryComparisonApp(splash)
    # print(QApplication.style().objectName())
    splash.step("Opening window")
    held = splash.wait_min_visible()
    window.show()
    app.processEvents()  # the window's first layout and paint, still under the splash
    window._startup_splash = None
    splash.finish()
    window._show_startup_time(time.perf_counter() - _START, held)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
