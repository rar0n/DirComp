"""
UiBuilderMixin: constructs every widget and layout in the app -- the two
panes (toolbar, tree, item-count row, Select/Clipboard groups), the
central "Transfer" group (operation label, progress bar, Copy/Move
across-pane buttons, Cancel -- kept aligned with the Clipboard/Select
groups' outer edges as the window/splitter resize), the shared "File
Filter" group, and the shared "Global Options" group at the bottom. The
Transfer group's bar/Cancel are shared by both actual transfers and the
Select group's recursive searches (see TransferMixin/SelectionMixin) --
there's no per-pane progress bar anymore. Pure layout/construction; the
behavior wired up here lives in the other mixins.

Two runtime-toggleable layout settings live here:
  - self._symmetrical_buttons: when True (default), the right pane's
    Select/Clipboard groups and surrounding buttons mirror the left
    pane's around the vertical center. When False, the right pane uses
    the same left-to-right order as the left pane instead of mirroring
    it. Toggling it rebuilds the whole central widget (see _rebuild_ui).
Split across files -- all still reached as `self._...`, since
UiBuilderMixin inherits the mixins below:
  - settings_tab.py      Settings tab construction (SettingsTabMixin)
  - theme_ops.py         color/theme handlers, palette, color sets (ThemeOpsMixin)
  - pane_builder.py      one pane's widgets + Statistics panel (PaneBuilderMixin)
  - responsive_layout.py dynamic button-group layout (ResponsiveLayoutMixin)
  - constants.py         layout/style constants shared by all of the above
                         (last section; the date-column ones live in responsive_layout.py)
What stays in this file: the window skeleton (_build_ui/_build_main_tab/
_rebuild_ui, UI state capture/restore), button colors/sizes, the status
line, the File Filter and Global Options groups, and the small
filter/clear/select-directory actions.
"""

import os

from PySide6.QtCore import Qt, QTimer, QPoint, QRect
from PySide6.QtGui import QColor, QFont, QPalette, QFontMetrics
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QLineEdit, QPushButton, QCheckBox,
    QComboBox, QGroupBox, QStyle, QSplitter, QFileDialog, QProgressBar, QSpinBox, QTabWidget, QButtonGroup, QSizePolicy,
    QBoxLayout, QSpacerItem,
    QApplication,
)

# Project-module imports below that this file itself no longer uses are kept
# on purpose: other modules may still import them via ui_builder.
from constants import IS_DIR_ROLE, CHANGED_FIELD_LABEL, TIMELINE_SCROLLBAR_RANGE, TAG_COLORS
from constants import CMP_NAME_SIZE_DATE, DEFAULT_HASH_ALGORITHM, DEFAULT_FINGERPRINT_CHUNK_KB
from constants import COMPARISON_TYPE_ITEMS, FILTER_SEPARATOR
from panes import DirectoryPane
from snapshot_ops import is_snapshot_file_name
from dnd_widgets import DirDropLineEdit, DirDropTreeWidget
from statistics_widget import TimelineWidget, DEFAULT_BIN_COUNT, DEFAULT_LABEL_FONT_PT, TICK_LABEL_ANGLE_DEG
from listing_ops import COL_MODIFIED, COL_CHANGED, COL_ACCESSED
from gui_access_ops import GUI_REBUILD_KEYS
from custom_widgets import (
    SELECTION_HIGHLIGHT_COLOR, EqualSplitLayout, CenterSplitLayout, StatusLineLayout, StatusLabel, _INVERT_BUTTON_COLORS, _SELECT_KEY_TO_TAG_COLOR_KEYS,
    _DEFAULT_SELECT_COLORS, _SCROLLBAR_COLORS,
    _DEFAULT_MAIN_BUTTON_COLORS, _MAIN_BUTTON_ICON_KINDS,
    _STATS_BUTTON_KEYS, _THEME_DEFAULT_MAIN_BUTTON_KEYS,
    _press_blend, _darken_hex, _bevel_edge_colors, _bevel_button_stylesheet, _mode_button_stylesheet,
    fitting_button_text, PaneTitleRowLayout, MirroredProgressBar,
    InvertButton, WidthMatchedComboBox, _SelectionColorDelegate, _ThemedScrollBar, _SelectionMarkerScrollBar,
    install_wrapped_tooltips, set_unnatural_scrolling, is_unnatural_scrolling_enabled,
)

# Layout/style constants live in constants.py now (shared with the mixins below);
# re-imported here so `from ui_builder import X` keeps working elsewhere. The two
# date-column ones moved into responsive_layout.py, their only user.
from constants import (  # noqa: F401
    PANE_TIMELINE_HEIGHT, _PANE_GAP, _PANE_SIDE_MARGIN, _CLUSTER_V_GAP,
    _DISABLED_CHECKBOX_STYLE, _CLUSTER_GROUP_GAP, _CLUSTER_GROUP_PAD, _TABLE_HEADER_STYLE, _SECTION_HEADER_PT,
    _SECTION_HEADER_STYLE, _SUBTITLE_PT, _SUBTITLE_STYLE, _SUBSUBTITLE_PT, _SUBSUBTITLE_STYLE,
    _SUBSECTION_GAP, _DISABLED_SPINBOX_STYLE, _DEFAULT_TREE_INDENTATION, _MIN_TREE_INDENTATION,
    _MAX_TREE_INDENTATION,
)
from settings_tab import SettingsTabMixin
from theme_ops import ThemeOpsMixin
from pane_builder import PaneBuilderMixin
from responsive_layout import ResponsiveLayoutMixin, _METRIC_TO_DATE_COLUMN, _DATE_COLUMNS  # noqa: F401


class UiBuilderMixin(SettingsTabMixin, ThemeOpsMixin, PaneBuilderMixin, ResponsiveLayoutMixin):
    def _schedule_selection_markers_update(self, pane: DirectoryPane):
        """Coalesce rapid-fire selection/expand signals (a batched bulk
        selection ticking through hundreds of items, a whole subtree's
        worth of expand signals) into a single deferred recompute per
        pane, run once the current call stack unwinds instead of
        synchronously inside whatever signal triggered it.

        _update_selection_markers walks live QTreeWidgetItems
        (childCount/isSelected/data). QTreeWidgetItem isn't a QObject, so
        it doesn't get the usual "touching a deleted Qt object raises a
        clean Python exception" safety net -- calling into it while the
        tree is still mid-mutation on the C++ side (tree.clear() and
        rebuild on double-click navigation, a bulk select, drag-and-
        drop's own nested event loop) risks dereferencing an item that's
        already gone, which segfaults rather than raising. Deferring to
        the next event-loop turn lets whatever's mutating the tree finish
        first. It also fixes a smaller ordering issue: connected directly,
        an itemExpanded handler here would run before the *other*
        itemExpanded handler that actually lazily populates the folder's
        children (see _on_item_expanded, connected later in
        _build_directory_widgets), computing markers against children
        that don't exist yet -- deferred, population has already
        happened by the time this runs.

        Deferring to "the next event-loop turn" isn't automatically
        "safely after whatever was mutating the tree has finished",
        though: ListingMixin.update_listing's own rebuild ticks a
        progress object that periodically pumps
        QApplication.processEvents() to keep Cancel responsive on a
        large folder, and that pump can let an already-scheduled call
        like this one through reentrant, mid-rebuild -- walking a tree
        that's either already been cleared or is still only half-
        repopulated. pane._tree_rebuild_pending (set for the whole
        rebuild, not just around tree.clear() itself -- see there) is
        checked inside run() for exactly that: if it's set, this
        re-defers itself instead of touching the tree, and
        update_listing calls _update_selection_markers directly, once,
        right at the end of its own rebuild (see its tail) -- so this
        still ends up correct, just doesn't run mid-flight."""
        if getattr(pane, "_markers_update_pending", False):
            return
        pane._markers_update_pending = True

        def run():
            pane._markers_update_pending = False
            if pane.tree is None:
                return
            if getattr(pane, "_tree_rebuild_pending", False):
                pane._markers_update_pending = True
                QTimer.singleShot(0, run)
                return
            self._update_selection_markers(pane)

        QTimer.singleShot(0, run)

    def _update_selection_markers(self, pane: DirectoryPane):
        """Recompute (pane.tree's) scrollbar selection markers -- see
        _SelectionMarkerScrollBar -- from whatever's currently selected.
        Always go through _schedule_selection_markers_update rather than
        calling this directly from a signal handler -- see its docstring.

        Positions are fractions along _iter_visible_items' own order --
        the same "on-screen row order, respecting collapse state" the
        scrollbar itself is actually scrolling through -- rather than
        _iter_items' full, collapse-blind order, which would place a
        marker at the wrong height (or show one at all for a row that's
        currently hidden inside a collapsed folder)."""
        tree = pane.tree
        scrollbar = tree.verticalScrollBar()
        if not isinstance(scrollbar, _SelectionMarkerScrollBar):
            return
        items = list(self._iter_visible_items(tree))
        markers = []
        total = len(items)
        if total > 1:
            for i, item in enumerate(items):
                if not item.isSelected():
                    continue
                tag = item.data(0, Qt.UserRole)
                # Same simplification ListingMixin._apply_tag itself
                # applies before coloring the row, so a marker always
                # matches what that row is actually showing on screen --
                # a recursive-mode differing folder reads as the single
                # "folder differs" color there, not whichever finer-
                # grained smaller/larger/newer/older tag it's really
                # storing underneath.
                display_tag = self._display_tag(item, tag) if tag else tag
                if display_tag and display_tag.startswith("dup_"):
                    bg = self._duplicate_group_colors(int(display_tag[4:]))[0]
                else:
                    bg, _fg = TAG_COLORS.get(display_tag, (None, None))
                # A "file"/"directory" tag (TAG_COLORS has no background
                # for either -- see constants.py) means there's nothing
                # on the other side to diff against right now, most
                # commonly because the other pane has no folder open at
                # all. The row itself still shows selected (via the
                # tree's own selection color -- see selection_color
                # above), so fall back to that same color here rather
                # than silently showing no marker for a real selection.
                if bg is None:
                    bg = self._selection_tint_color
                markers.append((i / (total - 1), QColor(bg)))
        scrollbar.set_markers(markers, total)

    def _startup_step(self, text: str):
        """Reports a startup stage to the splash screen (splash.py), if one
        is up -- only during the app's first build (see main.py)."""
        splash = getattr(self, "_startup_splash", None)
        if splash is not None:
            splash.step(text)
            return
        # A rebuild of the window (see _rebuild_ui) steps its own bar.
        bar = getattr(self, "_rebuild_progress", None)
        if bar is not None:
            try:
                bar.setValue(min(bar.maximum(), bar.value() + 1))
                bar.repaint()
            except RuntimeError:
                self._rebuild_progress = None

    def _show_startup_time(self, seconds: float, held: float = 0.0):
        """Left status line, right after startup: "Startup time: N.NN s" --
        from main.py's first line until the window has drawn itself. `held`:
        how much of that the splash only waited out (its minimum visible
        time, see splash.StartupSplash.wait_min_visible), shown separately
        so the time the app itself took can still be seen. Stays until the
        next status replaces it, like any other result there."""
        label = getattr(self, "left_selection_label", None)
        if label is None:
            return
        text = f"Startup time: {seconds:.2f} s"
        if held >= 0.005:
            text += f" (of which {held:.2f} s splash screen hold)"
        label.setText(text)
        label.setStyleSheet(self._status_line_style(False))

    def _build_ui(self):
        # Every tooltip in the app gets hard line breaks at ~56
        # characters (see custom_widgets._WrappedToolTipFilter) --
        # installed once, whichever build pass gets here first.
        install_wrapped_tooltips()
        if not hasattr(self, "_symmetrical_buttons"):
            self._symmetrical_buttons = True
        if not hasattr(self, "_dual_pane_enabled"):
            self._dual_pane_enabled = True
            # 1-pane mode (ExplorerModeMixin): saved, off by default.
            self._explorer_mode = False
            self._explorer_from_duplicates = False
            # Window widths with two panes / one pane (None: not known yet),
            # and the one 1-pane mode was entered with.
            self._two_pane_width = None
            self._one_pane_width = None
            self._one_pane_start = None
        if not hasattr(self, "_force_single_date_column"):
            self._force_single_date_column = False
        if not hasattr(self, "_selection_tint_color"):
            self._selection_tint_color = SELECTION_HIGHLIGHT_COLOR
        if not hasattr(self, "_selection_tint_opacity"):
            self._selection_tint_opacity = 50
        if not hasattr(self, "_flv_bg_color"):
            # Settings tab -> Treeview -> Treeview Colors ->
            # "Default Background": the file lists' own background. None
            # = follow the theme's list background (_default_base_color,
            # i.e. what it has always been); a hex string once it's been
            # set explicitly. Per theme.
            self._flv_bg_color = None
        if not hasattr(self, "_indent_line_steps"):
            self._indent_line_steps = 1
        if not hasattr(self, "_indent_line_color1"):
            self._indent_line_color1 = "#A0A0A0"
        if not hasattr(self, "_indent_line_color2"):
            self._indent_line_color2 = "#4682DC"
        if not hasattr(self, "_indent_line_reverse"):
            self._indent_line_reverse = False
        if not hasattr(self, "_indent_hover_color"):
            self._indent_hover_color = SELECTION_HIGHLIGHT_COLOR
        if not hasattr(self, "_indent_hover_opacity"):
            self._indent_hover_opacity = 50
        if not hasattr(self, "_indent_lines_enabled"):
            # Settings tab -> Treeview -> Indentation Line ->
            # Enable / Line thickness (see DirDropTreeWidget.drawBranches).
            self._indent_lines_enabled = True
        if not hasattr(self, "_indent_line_thickness"):
            self._indent_line_thickness = 1
        if not hasattr(self, "_indent_line_style"):
            # Settings tab -> Treeview -> Indentation Line -> Line
            # style: 0 straight, 1 diagonally indented, 2 curved
            # indented, 3 S-curve indented (dnd_widgets.LINE_STYLE_*).
            # Per theme.
            self._indent_line_style = 0

        if not hasattr(self, "_dup_steps"):
            # Settings tab -> Treeview Colors -> Default / Misc colors -> Duplicate File Colors (Duplicate
            # Finder mode: one background color per set of identical files,
            # from a color-wheel range like the indentation lines'; see
            # ThemeMixin._duplicate_group_colors). Per theme. _dup_fg_mode:
            # 0 = the chosen Fg color, 1 = inverse of the background,
            # 2 = black or white by the background's luminance.
            self._dup_steps = 7
            self._dup_color1 = "#F0A0A0"
            self._dup_color2 = "#A0A0F0"
            self._dup_reverse = False
            self._dup_fg_mode = 2
            self._dup_fg_color = "#000000"

        if not hasattr(self, "_indent_tick_enabled"):
            # Settings tab -> Treeview -> Indentation Line -> Line
            # style -> Enable file tick marks / Tick mark length. Per theme.
            self._indent_tick_enabled = False
            self._indent_tick_length = 6

        if not hasattr(self, "_tree_indentation"):
            self._tree_indentation = _DEFAULT_TREE_INDENTATION
        if not hasattr(self, "_sticky_scroll_enabled"):
            # Settings tab -> Treeview -> Sticky scroll (see
            # DirDropTreeWidget._sticky_rows). Per theme: the widget values
            # through the color set's "widgets", the separator color as a
            # color-set entry of its own (theme_ops).
            self._sticky_scroll_enabled = True
            self._sticky_scroll_mode = 0          # dnd_widgets.STICKY_OUTERMOST
            self._sticky_scroll_max_height = 30   # % of the list's height
            self._sticky_separator_thickness = 2  # px
        if not hasattr(self, "_sticky_bg_color"):
            # Sticky scroll -> Background color. None: the list's own
            # background (Settings -> Treeview Colors). Per theme.
            self._sticky_bg_color = None
        if not hasattr(self, "_indent_mark_sticky"):
            # Indentation Line -> Collapsed markers (see DirDropTreeWidget.
            # _collapsed_marker_for). Per theme (persisted widgets).
            self._indent_mark_sticky = True
            self._indent_mark_collapsed = False
            self._indent_marker_style = 0  # dnd_widgets.MARKER_GAP
            self._indent_mark_all_lines = False
            self._indent_mark_last_pinned = False
        if not hasattr(self, "_indent_hover_bold"):
            # Indentation Line -> "Hovered indentation line folder bold
            # highlight". Per theme (a persisted widget, see settings_ops).
            self._indent_hover_bold = False
        if not hasattr(self, "_sticky_separator_color"):
            self._sticky_separator_color = "#606060" if getattr(self, "_theme", "dark") == "light" else "#A0A0A0"
        if not hasattr(self, "_file_list_history_limit"):
            # Settings tab -> Global Options -> "Nr. of history entries in
            # Treeview" (see panes.DirectoryPane.folder_history /
            # SettingsMixin._record_folder_history).
            self._file_list_history_limit = 10
        if not hasattr(self, "_ctx_sep_spaces"):
            # Settings tab -> Context Menu -> "Plain text formatting"
            # (see ContextMenuMixin._copy_flv_data). Plain attributes so
            # they survive a UI rebuild.
            self._ctx_sep_spaces = True    # False: tab-separated; True: spaces
            self._ctx_col_spaces = 2
            self._ctx_indent_spaces = 2
            self._ctx_nice_format = True
            # Settings tab -> Options -> "Use Binary sizes" (see
            # constants.format_bytes): off = decimal kB/MB, on = KiB/MiB.
            self._binary_sizes = False
            # Settings tab -> Global Options -> "Tooltips" (see
            # custom_widgets.set_tooltips_enabled).
            self._tooltips_enabled = True
            # Settings tab -> Options -> "Buttons" / "Statistics View" (and
            # their Quick Options copies, 2026-12-20): show the button panel
            # under the panes / each pane's Statistics View -- see
            # PanelVisibilityMixin.
            self._show_buttons = True
            self._show_statistics_view = True
            # Settings tab -> Undo -> "Undo levels" (UndoOpsMixin): how many
            # undo entries are kept; 0 = Undo off.
            self._undo_levels = 20
            # ... "Undo mode" (0 Full: overwritten items kept in undo
            # folders, 1 Partial: not kept, 2 Off), the undo folders' name,
            # and limits on them (0 = none).
            self._undo_mode_value = 0
            self._undo_folder_name_value = ".DirComp-undo"
            self._undo_max_gb = 10
            self._undo_max_days = 30
            # ... "External drives: kept items go to" (undo_folders.EXTERNAL_*).
            self._undo_external_mode = 0
            # Settings tab -> Sync Settings (see FolderSyncMixin._sync_mismatch).
            self._sync_warn_enabled = True
            self._sync_warn_percent = 50
            self._sync_min_enabled = True
            self._sync_min_files = 10
            # Settings tab -> Mouse -> "Mouse drag tolerance" (px): moving
            # less than this between press and release is a click, never a
            # drag -- Treeview (drag-select, drag'n'drop) and
            # Statistics View (selections, panning) alike.
            self._drag_tolerance = 10
            # Settings tab -> Date format (dateformat.py): the chosen
            # format's id and the Custom pattern.
            self._date_format_id = 1      # dateformat.ISO
            self._date_format_custom = "dd.MM.yyyy"
            # Settings tab -> Sync Settings -> "Overwrite files (no undo)":
            # replace older files in place instead of trashing them.
            self._sync_overwrite = False
        if not hasattr(self, "_cmp_type"):
            # Settings tab -> Global Options -> comparison type controls.
            # Plain attributes (not read back from the widgets) so they
            # survive a UI rebuild; see DiffEngineMixin._comparison_key
            # and SettingsMixin._on_comparison_setting_changed.
            self._cmp_type = CMP_NAME_SIZE_DATE
            self._cmp_algorithm = DEFAULT_HASH_ALGORITHM
            self._cmp_chunk_start_kb = DEFAULT_FINGERPRINT_CHUNK_KB
            self._cmp_chunk_end_kb = DEFAULT_FINGERPRINT_CHUNK_KB
            self._cmp_ignore_ext = False
            self._cmp_first_name = False
            self._cmp_applied_key = None
            # Settings tab -> Options -> "Ignore empty files" / "Ignore hard
            # links" (see DiffEngineMixin._ignored_kind): off by default.
            self._ignore_empty = False
            self._ignore_hardlinks = False
            self._ignore_applied = (False, False)
            # Settings tab -> Global Options -> "Scan expanded folders" and
            # "Hash only same-size files" (see DuplicateFinderMixin).
            self._dup_survivor = 0  # Extra copies keep: 0 shortest path, 1 oldest, 2 newest, 3 first, 4 largest, 5 smallest
            self._scan_expanded = True
            self._hash_same_size = True
            # Settings tab -> Options -> "Cache hashed folders" (see
            # HashOpsMixin._hash_cache_enabled): off by default.
            self._cache_hashed_folders = False
        if not hasattr(self, "_select_colors"):
            self._select_colors = dict(_DEFAULT_SELECT_COLORS)
        if not hasattr(self, "_summary_colors"):
            # Settings tab -> Comparison Type Colors -> "Summary Text Color":
            # the colors of the per-type summary under each file list. Per theme.
            self._summary_colors = {k: c for k, (_label, c) in self._SELECT_TYPE_COLORS.items()}
        if not hasattr(self, "_folder_color"):
            self._folder_color = TAG_COLORS.get("directory", (None, "#E0E090"))[::-1]  # (fg, bg)
        if not hasattr(self, "_progress_bar_colors"):
            self._progress_bar_colors = {"fg": "#4A90D9", "bg": "#2A2A2A", "busy": "#E0A030"}
        if not hasattr(self, "_custom_default_button_colors"):
            self._custom_default_button_colors = None  # None -> palette-derived (see _default_button_colors)
        if not hasattr(self, "_theme"):
            self._theme = "dark"
        if not hasattr(self, "_gui_colors"):
            # Settings tab -> Misc Colors -> "GUI": custom (fg, bg)
            # for the window text/background, kept separately for each
            # theme -- None -> that theme's built-in colors (see
            # _effective_gui_colors/_apply_theme_palette).
            self._gui_colors = {"dark": None, "light": None}
        if not hasattr(self, "_mirror_statistics_buttons"):
            self._mirror_statistics_buttons = False
        if not hasattr(self, "_subdivide_log_grid"):
            # Settings tab -> Statistics View -> General options:
            # "Subdivide logarithmic axis grid"
            self._subdivide_log_grid = False
        if not hasattr(self, "_log_base"):
            # Settings tab -> Statistics View -> General options:
            # "Log base" of every logarithmic axis ("2", "e" or "10")
            self._log_base = "10"
        if not hasattr(self, "_file_list_ratio"):
            # Fraction of each pane's vertical space the Treeview
            # gets, the rest going to the Statistics view below it --
            # see _apply_file_list_ratio_to_splitter/_set_file_list_ratio
            # and the draggable QSplitter built in
            # _build_directory_widgets. 0.75 matches the old, fixed
            # visual proportions reasonably closely.
            self._file_list_ratio = 0.75
        if not hasattr(self, "_stats_colors"):
            # Statistics view palette, split by mode (file/folder) -- see
            # Settings tab's "Statistics View Colors" and
            # TimelineOpsMixin._apply_stats_palette/_stats_palette_for,
            # which push these straight onto TimelineWidget.set_palette.
            # Keys match set_palette's own keyword names (background_
            # color included -- background is per-mode too, not a value
            # shared across both); values mirror statistics_widget.py's
            # module-level defaults exactly, so an untouched install
            # looks exactly as it always did.
            _default_stats_palette = {
                "background_color": "#1E1E20",
                "selection_color": "#E68C14",
                "selection_opacity": 35,
                "bin_info_color": "#d2d2d2",
                "stripped_info_color": "#00ff7f",
                "hover_color": "#D2D2D2",
                "hover_opacity": 35,
                "partial_lerp": 50,
                "bin_color": "#4682DC",
                "grid_color": "#3C3C3C",
                "axis_label_color": "#D2D2D2",
                "hover_label_color": "#D2D2D2",
                "selection_info_color": "#E68C14",
            }
            self._stats_colors = {
                "file": dict(_default_stats_palette),
                "folder": dict(_default_stats_palette),
            }
        if not hasattr(self, "_stats_button_colors"):
            # (bg, fg) per button, or None -> falls back to
            # _default_button_colors() (see _stats_button_color_for)
            # until the user actually customizes one via the Settings
            # tab's Statistics View Buttons table -- same "None means
            # automatic" convention as _custom_default_button_colors.
            self._stats_button_colors = {key: None for key in _STATS_BUTTON_KEYS}
        if not hasattr(self, "_main_button_colors"):
            self._main_button_colors = {k: list(v) for k, v in _DEFAULT_MAIN_BUTTON_COLORS.items()}
            # Rename, Copy -->/Move -->, Refresh and the Treeview's
            # own buttons have no fixed design color of their own -- None
            # here means "use _default_button_colors()" until customized,
            # same convention self._stats_button_colors uses.
            for key in _THEME_DEFAULT_MAIN_BUTTON_KEYS:
                self._main_button_colors[key] = None
        if not hasattr(self, "_title_numeric_color"):
            # Settings tab -> "Misc Colors" -> "Title Numeric Colors":
            # the color applied to just the numeric portion of a Main-
            # tab/Statistics-view title (see _numeric_span) -- e.g. the
            # "1,234" and "56.7 MB" in "Total: 1,234 items (56.7 MB)", or the file/
            # folder counts in "Files: X - Folders: Y". Defaults to the
            # same orange used elsewhere for "something worth noticing"
            # (the Statistics view's own selection-info color, Fixed
            # Range readout, ...) rather than inventing a new accent.
            self._title_numeric_color = "#E68C14"
        if not hasattr(self, "_title_numeric_bold"):
            self._title_numeric_bold = True
        if not hasattr(self, "_title_text_color"):
            # Misc Colors -> "Title text": the words of the titles above the
            # file lists and the Statistics Views ("Total:", "items",
            # "Free:", "Files:", "Statistics view", ...) -- everything but
            # the figures (see _numeric_span). None = the GUI text color.
            self._title_text_color = None
        if not hasattr(self, "_title_text_bold"):
            self._title_text_bold = True
        if not hasattr(self, "_title_label_color"):
            # Title and overview counts -> Title Colors -> "Titles": the
            # "Treeview" / "Statistics View" titles (and the Duplicate
            # Finder heading). None = the GUI text color. Per theme.
            self._title_label_color = None
            self._title_label_bold = True
            # Title Colors -> "Hidden count" -> B.
            self._hidden_count_bold = True
        if not hasattr(self, "_sync_table_colors"):
            # Sync Settings -> "Sync table overview": [fg, bg] of the Sync
            # overview table's warning cells (None = the dialog's own).
            # Per theme (see ThemeOpsMixin._builtin_color_set).
            self._sync_table_colors = self._default_sync_table_colors(getattr(self, "_theme", "dark"))
        if not hasattr(self, "_hidden_count_color"):
            # Misc Colors -> "Hidden count (Hide selected)": the title line's
            # "- N hidden" while Hide selected is in effect in that pane.
            self._hidden_count_color = "#E68C14"
        if not hasattr(self, "_status_selected_color"):
            # Settings tab -> Global Settings -> "Misc Colors" -> "Status
            # line Selected info" / "Status line Unselected" (foreground
            # only): the color of each pane's status-line summary at the
            # bottom of the Main tab (left_selection_label/
            # right_selection_label, see SelectionMixin.
            # update_selection_count) while something is / nothing is
            # selected. Selected defaults to the yellow that was
            # hardcoded there before; None for Unselected means "no color
            # of its own", i.e. the widget's normal palette text color,
            # which is what that label always had.
            self._status_selected_color = "#F5D400"
        if not hasattr(self, "_status_unselected_color"):
            self._status_unselected_color = None
        if not hasattr(self, "_search_highlight_color"):
            # Misc Colors -> "Settings search highlight" and its opacity in %
            # (SettingsSearchMixin). Both per theme: the color in the color
            # set, the opacity as a persisted widget.
            self._search_highlight_color = SELECTION_HIGHLIGHT_COLOR
            self._search_highlight_opacity = 10
        if not hasattr(self, "_status_warning_color"):
            # Misc Colors -> "Status line warning": e.g. a loaded snapshot
            # that cannot be compared by hash.
            self._status_warning_color = "#FF5050"
        if not hasattr(self, "_history_live_color"):
            # Treeview -> Folder history drop-down colors -> "Live folder entries" / "Snapshot
            # file" (Fg only): drop-down text colors of the entry combos.
            self._history_live_color = "#FFFFFF"
            self._history_snapshot_color = "#C8C8C8"
        if not hasattr(self, "_history_linked_color"):
            # ... -> "Linked folder or snapshot": entries with a folder link
            # (LinkOpsMixin), whether a live folder or a snapshot file.
            self._history_linked_color = "#6CB4FF"
        self._init_link_state()
        # GUI Accessibility sizes (titles, overview counts, other buttons, ...).
        self._init_gui_access_state()
        self._init_panel_button_state()
        if not hasattr(self, "_dropdown_colors"):
            # Drop-down list colors (Settings tab tables) -- see
            # ThemeOpsMixin._apply_dropdown_colors. Per theme.
            from theme_ops import _empty_dropdown_colors
            self._dropdown_colors = _empty_dropdown_colors()
        if not hasattr(self, "_tooltip_colors"):
            # Misc Colors -> "Tooltip" (fg, bg): every tooltip. Per theme
            # (see _builtin_color_set); Qt's own tooltip colors by default.
            from theme_ops import _DEFAULT_TOOLTIP_COLORS
            self._tooltip_colors = tuple(_DEFAULT_TOOLTIP_COLORS)
        if not hasattr(self, "_group_border_color"):
            # Misc Colors -> "Group border": edge color of the Main tab's
            # button groups (Select/File Op/Clipboard/Both Panes/Quick
            # Options/Global File Filter). Per theme (see _builtin_color_set).
            self._group_border_color = "#8C8C8C"
        if not hasattr(self, "_color_sets"):
            # One full set of every color setting per theme (see
            # _builtin_color_set). Only the *inactive* theme's entry is
            # authoritative: the live self._select_colors/TAG_COLORS/...
            # attributes above are the active theme's set, and get
            # captured back into this dict (see _capture_color_set) when
            # the theme switches or settings are saved.
            self._color_sets = {
                "dark": self._builtin_color_set("dark"),
                "light": self._builtin_color_set("light"),
            }

        self.setMinimumWidth(self._minimum_width_for_mode())

        # A rebuild keeps the tab that was showing, and the new tab widget
        # starts on it: any event pumping while the rest of the UI is built
        # then never paints the Main tab (the flash).
        try:
            previous_tab = self.tabs.currentIndex()
        except (AttributeError, RuntimeError):
            previous_tab = 0
        # Main-tab group boxes the build below may not recreate (the
        # Comparison Options excerpt exists only in single-pane mode): drop
        # the references to the previous build's, now deleted, widgets so
        # _apply_group_borders never touches a dead one.
        for stale in ("comparison_copy_group", "filter_frame_group", "global_options_group", "both_panes_group",
                      "prefer_names_dropdown", "prefer_names_entry", "prefer_invert_cb",
                      "prefer_ignore_case_cb", "prefer_clear_button", "extra_copies_keep_copy",
                      "extra_copies_keep_group"):
            setattr(self, stale, None)
        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)
        # Sticky scroll's "Room for up to N pinned rows" (Settings tab):
        # the lists may have been resized while the Settings tab was shown.
        self.tabs.currentChanged.connect(lambda _i: self._update_sticky_room_label())
        # ... and hashes may have been stored since it was last shown.
        self.tabs.currentChanged.connect(lambda _i: self._update_hash_cache_size_label())
        # Switching to the Settings tab can take a moment (its sections
        # re-arrange for the current width before it shows): the Main
        # tab's bar goes busy and is painted before the switch, and back
        # to idle once things settle (see _show_layout_busy).
        self.tabs.tabBarClicked.connect(self._on_tab_bar_clicked)
        # The Main tab's page is a plain holder, so the mode switch can swap
        # what's inside it without touching the tab widget itself (see
        # _rebuild_main_tab).
        main_page = QWidget()
        main_page_layout = QVBoxLayout(main_page)
        main_page_layout.setContentsMargins(0, 0, 0, 0)
        self._startup_step("Building Main tab")
        self._main_tab_content = self._build_main_tab()
        main_page_layout.addWidget(self._main_tab_content)
        self._main_tab_page_layout = main_page_layout
        self.tabs.addTab(main_page, "Main")
        self.tabs.addTab(self._build_settings_tab(), "Settings")
        self.tabs.setCurrentIndex(previous_tab)
        self._startup_step("Finishing Main tab")
        self._finish_main_tab()

        if not hasattr(self, "_widget_defaults"):
            # The per-theme widgets' values exactly as this very first
            # build created them -- i.e. the built-in defaults, before
            # any settings file is loaded. Seeds both themes' sets, and
            # is what Reload Defaults puts back.
            self._widget_defaults = self._capture_theme_widget_values()
            # This build may already be at the saved GUI Accessibility sizes
            # (applied before the window was built): the defaults are the
            # built-in ones.
            self._widget_defaults.update(self._gui_access_defaults())
            for color_set in self._color_sets.values():
                color_set["widgets"] = dict(self._widget_defaults)

    def _finish_main_tab(self):
        """What a freshly built Main tab needs once the Settings tab exists
        (both a full _build_ui and a Main-tab-only _rebuild_main_tab)."""
        if self._explorer_mode:
            self._fill_explorer_options()
        elif not self._dual_pane_enabled:
            self._fill_comparison_copy_holder()
        else:
            self._fill_quick_nice_bins()
        self._fill_filter_options()

        self._apply_right_pane_drops()
        self._dup_update_expand_buttons()
        # Settings -> Panel buttons: font size / Compact buttons, before the
        # groups are measured and arranged below.
        self._apply_panel_buttons()

        # Apply the right button-group arrangement and date-column
        # visibility for the window's actual current width --
        # resizeEvent/showEvent keep this current from here on, but
        # neither is guaranteed to fire before the first paint.
        # GUI Accessibility -> Other buttons: font size / Compact buttons.
        self._apply_other_buttons()
        self._update_responsive_layout(force=True)
        self._apply_group_borders()
        self._apply_dropdown_colors()
        # Settings -> Options -> Buttons / Statistics View.
        self._apply_panel_visibility()

    def _rebuild_main_tab(self):
        """Rebuild only the Main tab, in place, leaving the Settings tab
        (by far the slower of the two to build, and nothing on it depends
        on the mode) exactly as it is -- used by the mode switch. What the
        Settings tab connects to Main-tab widgets is wired to the new ones
        again (SettingsTabMixin._wire_to_main_tab)."""
        old_main = self._main_tab_content
        for stale in ("comparison_copy_group", "filter_frame_group", "global_options_group", "both_panes_group",
                      "prefer_names_dropdown", "prefer_names_entry", "prefer_invert_cb",
                      "prefer_ignore_case_cb", "prefer_clear_button", "extra_copies_keep_copy",
                      "extra_copies_keep_group"):
            setattr(self, stale, None)
        page = old_main.parentWidget()
        page.setUpdatesEnabled(False)
        try:
            self._main_tab_content = self._build_main_tab()
            self._main_tab_page_layout.replaceWidget(old_main, self._main_tab_content)
            old_main.hide()
            # Deleted later, not now: the mode switch is running from a
            # signal of a checkbox inside it.
            old_main.deleteLater()
        finally:
            page.setUpdatesEnabled(True)
        for wire in self._main_tab_wires:
            wire()
        self._finish_main_tab()

    def _apply_right_pane_drops(self):
        """Dropping a folder on the right pane means nothing in Duplicate
        Finder mode (it lists the left pane's duplicates), so its entry
        field, file list and Statistics view only accept drops in Compare
        folders mode."""
        enabled = self._dual_pane_enabled
        pane = self.right
        for widget in (getattr(pane, "entry", None), getattr(pane, "tree", None)):
            if widget is not None:
                widget.setAcceptDrops(enabled)
        timeline = getattr(pane, "timeline", None)
        if timeline is not None:
            timeline.set_drops_enabled(enabled)

    def _build_main_tab(self) -> QWidget:
        """Everything that used to be the whole central widget, before
        the Main/Settings tab split -- both panes, the filter/global-
        options row, and the status line. Unchanged in substance; just
        living inside a tab now instead of being the entire window."""
        central = QWidget()
        main_layout = QVBoxLayout(central)
        # 6 px above and below (was 10) -- 8 px off the minimum height.
        main_layout.setContentsMargins(10, 6, 10, 6)
        self._main_layout = main_layout

        # The two panes sit in a plain row with equal stretch factors, so
        # they always split the width exactly in the center (no draggable
        # divider any more). Dual Pane off: the right pane's widgets still
        # exist underneath (every other mixin can keep assuming
        # self.right.tree etc. are real, live widgets) -- just not shown,
        # so the left pane gets the freed width.
        panes_row = QWidget()
        panes_layout = EqualSplitLayout(panes_row, _PANE_GAP)
        left_widget = self._build_directory_widgets(self.left)
        right_widget = self._build_directory_widgets(self.right)
        # Above both panes: each pane's status line either side of the
        # centered Compare Folders / Duplicate Finder buttons
        # (built after the panes, which create the status labels).
        main_layout.addWidget(self._build_main_tab_top_row())
        panes_layout.addWidget(left_widget)
        panes_layout.addWidget(right_widget)
        # Duplicate Finder mode shows it too: it lists the duplicates found
        # in the left pane (DuplicateFinderMixin._dup_sync_right). 1-pane
        # mode doesn't.
        right_widget.setVisible(not self._explorer_mode)
        if self._duplicate_mode_active():
            # Duplicate Finder mode: the right pane looks right from the
            # start, with or without a folder loaded.
            self._dup_style_right_pane()
        self._panes_row = panes_row
        main_layout.addWidget(panes_row, stretch=1)
        if self._explorer_mode:
            main_layout.addWidget(self._build_explorer_bottom(
                self._build_filter_frame(), self._build_global_options_group()))
            self.file_type_dropdown.set_width_source(self.main_comparison_type_combo)
            return central
        # Under the panes: each pane's Select/File Op/Clipboard cluster
        # either side of the central Both Panes group.
        filter_frame = self._build_filter_frame()
        global_options = self._build_global_options_group()
        self.file_type_dropdown.set_width_source(self.main_comparison_type_combo)
        # Symmetrical GUI: Quick Options (the right side's group) gets its
        # title at the right, like the right pane's other groups. Its
        # contents stay as they are. (_style_group_border reads this.)
        if self._symmetrical_buttons:
            global_options.setAlignment(Qt.AlignRight)
        if not self._dual_pane_enabled:
            # Duplicate Finder mode: Quick Options and the Comparison Options
            # copy share one block at the lower right, as tall as the button
            # groups and the Global File Filter together (see
            # _build_cluster_row).
            global_options.setParent(central)
        # The Global File Filter (and, Compare folders mode, Quick Options)
        # sit in the cluster row's bottom cells, under the button groups and
        # beside the Both Panes group (2026-12-18; they used to be a row of
        # their own, each as wide as its pane).
        main_layout.addWidget(self._build_cluster_row(filter_frame, global_options))

        # Bottom status line: each pane's status label either side of the
        # one centered progress bar -- see _build_status_line.
        main_layout.addWidget(self._build_status_line())

        return central

    def _mode_button_sheet(self) -> str:
        """Stylesheet of the two mode-switch buttons: Settings tab ->
        Misc Buttons -> "Mode switch (unpressed)" / "(pressed)"."""
        bg, fg = self._main_button_color_for("mode_unpressed")
        pressed_bg, pressed_fg = self._main_button_color_for("mode_pressed")
        return _mode_button_stylesheet(bg, fg, pressed_bg, pressed_fg)

    def _dup_list_button_sheet(self) -> str:
        """Stylesheet of the Duplicate Finder's list-mode switch (In
        folders / In file sets): Settings tab -> Treeview ->
        In folders / In file sets."""
        bg, fg = self._main_button_color_for("dup_list_unpressed")
        pressed_bg, pressed_fg = self._main_button_color_for("dup_list_pressed")
        return _mode_button_stylesheet(bg, fg, pressed_bg, pressed_fg)

    def _build_main_tab_top_row(self) -> QWidget:
        """The row above both panes (where each pane's Hash button used to
        sit): each pane's "Treeview" title with that pane's folder
        entry combo beside it (placement follows Symmetrical GUI on the right --
        see PaneTitleRowLayout), and centered in the row the mode switch --
        [Compare Folders] [Duplicate Finder] -- which is not
        mirrored by Symmetrical GUI. The two mode buttons behave like radio
        buttons (exactly one is pressed in, always the current mode) and
        share one width, wide enough for the longer title; clicking the
        other one switches mode, same as the "Compare folders" checkbox
        on the Settings tab (self.dual_pane_cb, which stays the real
        setting -- see _build_global_options_group)."""
        _uniform_w, uniform_h = self._uniform_button_size()
        row = QWidget()
        # Same side inset as each pane's own contents, so the status lines
        # line up with the folder entries below them.
        row_layout = PaneTitleRowLayout(row, _PANE_GAP, mirrored=bool(self._symmetrical_buttons))
        row_layout.setContentsMargins(_PANE_SIDE_MARGIN, 0, _PANE_SIDE_MARGIN, 0)

        cluster = QWidget()
        cluster_layout = QHBoxLayout(cluster)
        cluster_layout.setContentsMargins(0, 0, 0, 0)
        cluster_layout.setSpacing(6)

        metrics, compact = self._other_button_metrics()  # GUI Accessibility -> Other buttons
        mode_w = max(metrics.horizontalAdvance("Duplicate Finder"),
                     metrics.horizontalAdvance("Compare Folders")) + (12 if compact else 2 * (8 + 2) + 16)

        mode_group = QButtonGroup(cluster)
        # 1-pane mode: neither is pressed (an exclusive group would
        # keep the first one clicked in; the switch rebuilds them anyway).
        mode_group.setExclusive(not self._explorer_mode)

        self.mode_duplicate_button = QPushButton("Duplicate Finder", cluster)
        self.mode_duplicate_button.setToolTip(
            "Duplicate Finder mode: the left pane is searched for duplicate files, "
            "listed in the right pane (click again for 1-pane mode)."
        )
        self.mode_compare_button = QPushButton("Compare Folders", cluster)
        self.mode_compare_button.setToolTip(
            "Compare Folders mode: the two panes' folders are compared with each other "
            "(click again for 1-pane mode)."
        )
        for button in (self.mode_duplicate_button, self.mode_compare_button):
            button.setCheckable(True)
            button.setFixedSize(mode_w, uniform_h)
            mode_group.addButton(button)
        self.mode_compare_button.setChecked(self._dual_pane_enabled)
        self.mode_duplicate_button.setChecked(self._duplicate_mode_active())
        # clicked, not toggled: only a real click changes mode -- on the
        # pressed-in button to 1-pane mode (see _request_mode).
        self.mode_duplicate_button.clicked.connect(lambda checked=False: self._request_mode(False))
        self.mode_compare_button.clicked.connect(lambda checked=False: self._request_mode(True))

        cluster_layout.addWidget(self.mode_compare_button)
        cluster_layout.addWidget(self.mode_duplicate_button)
        # 1-pane mode: only Compare Folders, more room for the folder
        # entry (2026-12-23). The Duplicate Finder is one more click away.
        self.mode_duplicate_button.setVisible(not self._explorer_mode)

        self._apply_mode_button_colors()

        # Symmetrical GUI off (either mode): no centered mode switch -- each
        # pane's row reads the same (title, entry, button), with Compare
        # Folders at the left pane's end and Duplicate Finder at the right
        # edge (2026-12-19; Duplicate Finder mode too since 2026-12-20, its
        # big title taking the entry's place). See PaneTitleRowLayout.
        split_switch = not self._symmetrical_buttons and not self._explorer_mode
        row_layout.single = self._explorer_mode
        if split_switch:
            for button in (self.mode_compare_button, self.mode_duplicate_button):
                cluster_layout.removeWidget(button)
                button.setParent(row)
            row_layout.set_widget("left_button", self.mode_compare_button)
            row_layout.set_widget("right_button", self.mode_duplicate_button)
            cluster.setParent(row)
            cluster.hide()

        # Each pane's "Treeview" title: the left one at the left edge,
        # the right one at the right edge with Symmetrical GUI on, else just
        # right of the mode switch; each pane's folder entry combo (history
        # drop-down) takes the room beside its title, up to the mode switch
        # -- see PaneTitleRowLayout. (It used to have a row of its own at
        # the top of each pane, 2026-12-18.) Duplicate Finder mode: the
        # right pane's "Duplicate Finder" title takes its entry's place.
        for side, pane in (("left", self.left), ("right", self.right)):
            title = QLabel("Treeview", row)
            if self._explorer_mode and pane is self.right:
                # Not shown, but other code expects both to exist.
                pane.flv_title_label = title
                title.hide()
                pane.entry.setParent(row)
                pane.entry.hide()
                continue
            title.setToolTip("The Treeview of this pane, below.")
            pane.flv_title_label = title
            entry = pane.entry
            entry.setParent(row)
            dup_title = getattr(pane, "dup_title_label", None)
            if dup_title is not None:
                dup_title.setParent(row)
                entry.setVisible(False)  # (setParent hides it anyway)
                row_layout.set_widget(f"{side}_entry", dup_title)
            else:
                entry.setVisible(True)  # setParent hides a widget; show it again
                row_layout.set_widget(f"{side}_entry", entry)
            row_layout.set_widget(f"{side}_title", title)
        if not split_switch:
            row_layout.set_widget("center", cluster)
        self._apply_title_style()
        return row

    def _build_cluster_row(self, filter_frame, global_options) -> QWidget:
        """The row under both panes: the left pane's button cluster, the
        central "Both Panes" group (Undo, Sync, Swap, Link, Show all,
        Refresh, Cancel), and the right pane's cluster. The two clusters share the
        width the central group leaves over equally (see CenterSplitLayout
        and ResponsiveLayoutMixin._cluster_available_width), so they
        re-arrange their buttons for that narrower width. Not mirrored by
        Symmetrical GUI.

        Under the left cluster, at the bottom of the row, the Global File
        Filter, ending at the Both Panes group; Compare folders mode: under
        the right cluster Quick Options, starting at the Both Panes group
        (CenterSplitLayout's bottom cells) -- so the Both Panes group can
        reach down beside them.

        Duplicate Finder mode: the right cell is one block, as tall as the
        whole row, for the Comparison Options copy and Quick Options
        (ComparisonCopyMixin), lowered to end just above the status line."""
        row = QWidget()
        # bottom_gap: the same gap as between the Both Panes group and the
        # Duplicate Finder block (the row's own cell spacing).
        layout = CenterSplitLayout(row, _PANE_GAP, bottom_gap=_PANE_GAP)
        layout.setContentsMargins(_PANE_SIDE_MARGIN, 0, _PANE_SIDE_MARGIN, 0)
        # Lower button rows may reach into the free middle under the Both Panes
        # group -- with two panes only when the right one is mirrored (its
        # buttons are anchored to the right edge); with one pane (Duplicate
        # Finder) the left cluster may always. The Duplicate Finder block on
        # the right does not: the Both Panes group reaches down to the
        # bottom of the row there.
        layout.extend_right = self._dual_pane_enabled and bool(self._symmetrical_buttons)
        # Duplicate Finder mode: in a narrow window, the File Filter and the
        # block's "Extra copies keep" meet under the Both Panes group.
        layout.meet_right_cell = not self._dual_pane_enabled
        layout.addWidget(self.left.cluster_container)
        layout.addWidget(self._build_both_panes_group())
        if self._dual_pane_enabled:
            layout.addWidget(self.right.cluster_container)
            layout.set_bottom("right", global_options)
        else:
            # The right pane is only a list of the duplicates, so its button
            # groups are not shown (and never get arranged -- see
            # _update_responsive_layout). In their place: the block with a
            # copy of the Settings tab's Comparison Options and Quick
            # Options, filled in once that tab exists (see
            # ComparisonCopyMixin).
            self.right.cluster_container.setParent(row)
            self.right.cluster_container.setVisible(False)
            holder = QWidget()
            holder.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            QHBoxLayout(holder).setContentsMargins(0, 0, 0, 0)
            self._cmp_copy_holder = holder
            layout.addWidget(holder)
        layout.set_bottom("left", filter_frame)
        self._cluster_row = row
        self._cluster_row_layout = layout
        self._apply_mode_button_colors()
        self._update_sync_button_enabled()
        return row

    def _build_both_panes_group(self) -> QGroupBox:
        """The central "Both Panes" button group -- one button column for
        now (self._both_panes_buttons, top to bottom; append further buttons
        there). Its last row is the Cancel button for any running operation.
        The group reaches down beside the Global File Filter / Quick Options
        (see CenterSplitLayout's bottom cells)."""
        uniform_w, uniform_h = self._uniform_button_size()
        # "Misc" in 1-pane mode, where there are no two panes (2026-12-24).
        group = QGroupBox("Misc" if self._explorer_mode else "Both Panes")
        grid = QGridLayout(group)
        margins = grid.contentsMargins()
        # Top/bottom as in the side clusters' groups (their layouts get 9 px
        # from the style, this grid got 11), so Cancel sits as close to the
        # lower edge as their last buttons do (2026-12-19).
        grid.setContentsMargins(_CLUSTER_GROUP_PAD, min(margins.top(), 9), _CLUSTER_GROUP_PAD,
                                min(margins.bottom(), 9))
        group.setAlignment(Qt.AlignHCenter)

        self.swap_pane_button = QPushButton("Swap")
        self.swap_pane_button.setFixedSize(uniform_w, uniform_h)
        self.swap_pane_button.clicked.connect(lambda checked=False: self._swap_panes())
        # One row tall like the rest of the group, always (the group keeps
        # its five rows); just "Sync" if "2-way Sync" doesn't fit.
        self.sync_button = QPushButton()
        self.sync_button.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for("sync")))
        self.sync_button.setText(fitting_button_text(self.sync_button, uniform_w, "2-way Sync", "Sync"))
        self.sync_button.setToolTip(self._SYNC_TOOLTIP)
        self.sync_button.setFixedSize(uniform_w, uniform_h)
        self.sync_button.clicked.connect(lambda checked=False: self._sync_panes())
        # Undo (UndoOpsMixin, 2026-12-19; took the place of "Unhide both",
        # the Select group's Unhide and Show all cover that): reverts the
        # newest recorded file operation; right-click lists the undo
        # history. Greyed out while there is nothing to undo.
        self.undo_button = QPushButton("Undo")
        self.undo_button.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for("undo")))
        self.undo_button.setFixedSize(uniform_w, uniform_h)
        self.undo_button.clicked.connect(lambda checked=False: self._undo_last())
        self.undo_button.setContextMenuPolicy(Qt.CustomContextMenu)
        self.undo_button.customContextMenuRequested.connect(self._show_undo_history_menu)
        # Show all (HideOpsMixin.show_all): removes every kind of filtering
        # at once. Greyed out while there's nothing to undo, highlighted
        # while there is.
        self.show_all_button = QPushButton("Show all")
        self.show_all_button.setToolTip(
            "Show all: remove all filtering (unhide, clear the File Filter, turn on Recursive Folder Selections).")
        self.show_all_button.setFixedSize(uniform_w, uniform_h)
        self.show_all_button.clicked.connect(self.show_all)
        # Refresh (moved here from Quick Options, 2026-12-19): re-reads
        # both panes. Same size as the group's other buttons.
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setToolTip("Re-read both panes' listings from disk.")
        self.refresh_button.setFixedSize(uniform_w, uniform_h)
        # Settings tab -> Global Settings -> Misc Colors -> "Refresh button"
        # (the theme's default button colors until one is picked).
        self.refresh_button.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for("refresh")))
        self.refresh_button.clicked.connect(lambda checked=False: self._refresh_all())
        # Cancel (last row, 2026-12-18; it used to sit beside the progress
        # bars in the status line): stops whatever operation is running, on
        # either pane -- only one ever runs at once. Disabled while nothing
        # runs (TransferMixin enables it per operation).
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setFixedSize(uniform_w, uniform_h)
        self.cancel_button.setStyleSheet(self._cancel_button_stylesheet())
        self.cancel_button.clicked.connect(self._on_cancel_button_clicked)
        self.cancel_button.setEnabled(False)
        # Code that picks "this side's Cancel" still works: both are this one.
        self.left_cancel_button = self.cancel_button
        self.right_cancel_button = self.cancel_button
        # Link folders (LinkOpsMixin, 2026-12-19): links the two loaded
        # folders, so opening one opens the other in the other pane; reads
        # "Unlink folders" (highlighted) while they are linked.
        self.link_button = QPushButton()
        self.link_button.setFixedSize(uniform_w, uniform_h)
        self.link_button.clicked.connect(lambda checked=False: self._toggle_folder_link())
        # The shortest labels these show, for Compact buttons' width
        # (PanelButtonsMixin._panel_button_size).
        self.link_button._short_texts = ("Link", "Unlink")
        self.sync_button._short_texts = ("Sync",)
        self._both_panes_buttons = [self.undo_button, self.sync_button, self.swap_pane_button, self.link_button,
                                    self.show_all_button, self.refresh_button, self.cancel_button]
        if self._explorer_mode:
            # One pane: just these three (the pane has a Refresh of its own).
            shown = [self.undo_button, self.show_all_button, self.cancel_button]
            for button in self._both_panes_buttons:
                if button not in shown:
                    button.setParent(group)
                    button.hide()
            self._both_panes_buttons = shown
        for row, button in enumerate(self._both_panes_buttons):
            grid.addWidget(button, row, 0, alignment=Qt.AlignHCenter)
        self.both_panes_group = group
        self._update_hide_controls()
        self._update_link_button()
        self._update_undo_button()
        self._install_undo_shortcuts()
        return group

    def _apply_mode_button_colors(self):
        """Restyle the mode switch and Swap pane buttons from the Settings
        tab's Misc Buttons colors (also called by _apply_main_button_colors)."""
        mode_sheet = self._mode_button_sheet()
        for attr in ("mode_duplicate_button", "mode_compare_button"):
            button = getattr(self, attr, None)
            if button is not None:
                button.setStyleSheet(mode_sheet)
        swap = getattr(self, "swap_pane_button", None)
        if swap is not None:
            swap.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for("swap_pane")))
        sync = getattr(self, "sync_button", None)
        if sync is not None:
            sync.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for("sync")))
        for button in getattr(getattr(self, "right", None), "dup_list_buttons", None) or []:
            try:
                button.setStyleSheet(self._dup_list_button_sheet())
            except RuntimeError:
                pass  # replaced by a UI rebuild

    def _request_mode(self, compare_folders: bool):
        """A mode button was clicked: switch to that mode, or, if it is the
        current one (its button is pressed in), to 1-pane mode."""
        current = self._dual_pane_enabled if compare_folders else self._duplicate_mode_active()
        self._switch_mode(dual=compare_folders and not current, explorer=current)

    # ------------------------------------------------------- Rebuild/state

    def _rebuild_ui(self):
        """Full teardown/rebuild of the central widget -- used when a
        setting that affects layout construction (Symmetrical Buttons,
        Dual Pane, a color/theme change, ...) is toggled at runtime.
        Preserves pane paths and the other option
        checkboxes' states across the rebuild -- and which tab
        (Main/Settings) was active, since _build_ui creates a brand new
        QTabWidget each time, which would otherwise always default back
        to tab 0 (Main) regardless of which tab you actually triggered
        this rebuild from. setCurrentIndex happens right after
        _build_ui, before _restore_ui_state -- that call's own
        update_listings()/_recount_all_panes() can pump enough events to
        actually repaint the freshly built tab 0 on screen, so doing it
        after would show that flash of the Main tab before flipping back
        to whichever tab was really active.

        Not re-entrant: _restore_ui_state's recount pumps events, so a
        second quick toggle could start another rebuild in the middle of
        this one and delete the widgets (e.g. the progress bar) it is
        still using. Such a request is held and run once this rebuild
        is done -- the setting itself already changed, so that rebuild
        picks up its latest value (2026-12-19)."""
        if getattr(self, "_rebuild_running", False):
            self._rebuild_pending = True
            return
        self._rebuild_running = True
        # A GUI Accessibility rebuild still waiting is covered by this one.
        self._gui_rebuild_scheduled = False
        try:
            # Something visible while the (blocking) rebuild runs.
            # A progress bar over the status line's, stepped as the build
            # goes (see _startup_step); the busy bar if there is none.
            self._rebuild_progress = self._make_rebuild_progress()
            if self._rebuild_progress is None:
                self._show_busy_bar_now()
            state = self._capture_ui_state()
            current_tab = self.tabs.currentIndex() if getattr(self, "tabs", None) else 0
            # GUI Accessibility -> GUI font size: the application font changes
            # once the old widgets are out of the window, so they aren't all
            # re-laid out for a font they never show again.
            if self._app_font_needs_change():
                old = self.takeCentralWidget()
                self._apply_app_font()
                if old is not None:
                    old.hide()
                    old.deleteLater()
            # Button sizes are worked out from the fonts once, and cached.
            self._clear_button_size_caches()
            self._build_ui()
            self.tabs.setCurrentIndex(current_tab)
            self._startup_step("Restoring settings")
            self._restore_ui_state(state)
            # Settings -> Panel buttons, for whatever was rebuilt since the
            # Main tab was finished (e.g. Symmetrical (ish) GUI toggled).
            self._apply_panel_buttons(relayout=True)
        finally:
            self._rebuild_running = False
            bar = getattr(self, "_rebuild_progress", None)
            self._rebuild_progress = None
            if bar is not None:
                try:
                    bar.hide()
                    bar.deleteLater()
                except RuntimeError:
                    pass
        if getattr(self, "_rebuild_pending", False):
            self._rebuild_pending = False
            QTimer.singleShot(0, self._rebuild_ui)

    # _startup_step calls in one _build_ui, plus _rebuild_ui's own one.
    _REBUILD_STEPS = 9

    def _make_rebuild_progress(self):
        """A plain progress bar of the window's own, laid over whichever
        status-line bar shows now (Main or Settings tab), in its look -- it
        outlives the rebuild that deletes those. None if neither shows, or
        while an operation drives the bar."""
        if getattr(self, "active_transfer_progress", None) is not None:
            return None
        source = None
        for attr in ("settings_progress_bar", "progress_bar"):
            bar = getattr(self, attr, None)
            try:
                if bar is not None and bar.isVisible():
                    source = bar
                    break
            except RuntimeError:
                continue
        if source is None:
            return None
        try:
            overlay = QProgressBar(self)
            overlay.setStyleSheet(source.styleSheet())
            overlay.setTextVisible(source.isTextVisible())
            overlay.setFormat("Rebuilding window... %p%")
            overlay.setRange(0, self._REBUILD_STEPS)
            overlay.setValue(0)
            overlay.setGeometry(QRect(source.mapTo(self, QPoint(0, 0)), source.size()))
            overlay.show()
            overlay.raise_()
            overlay.repaint()
        except RuntimeError:
            return None
        return overlay

    def _show_busy_bar_now(self):
        """Puts the status-line progress bar (and so the Settings tab's
        copy) into busy mode and paints it right away -- for blocking work
        with no progress of its own to report (see _rebuild_ui). Left
        alone while an operation already drives the bar."""
        bar = getattr(self, "progress_bar", None)
        if bar is None or getattr(self, "active_transfer_progress", None) is not None:
            return
        try:
            bar.setProperty("busy", True)
            bar.style().unpolish(bar)
            bar.style().polish(bar)
            bar.setRange(0, 0)
            for widget in [bar] + list(getattr(bar, "_mirrors", [])):
                widget.repaint()
        except RuntimeError:
            return  # replaced by a UI rebuild

    def _on_tab_bar_clicked(self, index: int):
        tabs = getattr(self, "tabs", None)
        if tabs is None or index == tabs.currentIndex() or index != 1:
            return
        self._show_layout_busy(paint_now=True)

    def _show_layout_busy(self, paint_now: bool = False):
        """While the Settings tab re-arranges its sections (the window
        resized while it is showing, switching to it -- see
        _on_tab_bar_clicked -- or its search cleared), the status-line bar and its Settings tab
        copy show busy; they go back to idle once nothing has asked for
        a moment (the timer only fires when the event loop is idle again,
        i.e. after the relayout work is done). `paint_now` paints the
        bar right away, before blocking work starts. Left alone while an
        operation drives the bar (2026-12-19)."""
        bar = getattr(self, "progress_bar", None)
        if bar is None or getattr(self, "active_transfer_progress", None) is not None:
            return
        try:
            if not bar.property("busy"):
                bar.setProperty("busy", True)
                bar.style().unpolish(bar)
                bar.style().polish(bar)
                bar.setRange(0, 0)
            if paint_now:
                for widget in [bar] + list(getattr(bar, "_mirrors", [])):
                    widget.repaint()
        except RuntimeError:
            return  # replaced by a UI rebuild
        timer = getattr(self, "_layout_busy_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(300)
            timer.timeout.connect(self._clear_layout_busy)
            self._layout_busy_timer = timer
        timer.start()

    def _clear_layout_busy(self):
        bar = getattr(self, "progress_bar", None)
        if bar is None or getattr(self, "active_transfer_progress", None) is not None:
            return
        try:
            bar.setProperty("busy", False)
            bar.style().unpolish(bar)
            bar.style().polish(bar)
            bar.setRange(0, 1)
            bar.setValue(0)
        except RuntimeError:
            pass  # replaced by a UI rebuild

    def _capture_ui_state(self) -> dict:
        return {
            "left_path": self.left.entry.text() if getattr(self.left, "entry", None) else "",
            "right_path": self.right.entry.text() if getattr(self.right, "entry", None) else "",
            "filter_text": self.file_filter_entry.text() if hasattr(self, "file_filter_entry") else "",
            "invert_filter": self.invert_filter_cb.isChecked() if hasattr(self, "invert_filter_cb") else False,
            "ignore_case_filter": self.ignore_case_filter_cb.isChecked() if hasattr(self, "ignore_case_filter_cb") else True,
            "include_path_filter": self.include_path_cb.isChecked() if hasattr(self, "include_path_cb") else True,
            # "Prefer names" (Duplicate Finder mode's excerpt): not saved in the
            # settings file, but kept across a rebuild of the window.
            "prefer_text": self.prefer_names_entry.text() if getattr(self, "prefer_names_entry", None) else "",
            "prefer_invert": self.prefer_invert_cb.isChecked() if getattr(self, "prefer_invert_cb", None) else False,
            "prefer_ignore_case": (self.prefer_ignore_case_cb.isChecked()
                                   if getattr(self, "prefer_ignore_case_cb", None) else True),
            "synchronize_views": self.synchronize_views_cb.isChecked() if hasattr(self, "synchronize_views_cb") else False,
            "recursive_folder_contents": self.recursive_folder_contents_cb.isChecked() if hasattr(self, "recursive_folder_contents_cb") else True,
            "expand_matching": self.expand_matching_cb.isChecked() if hasattr(self, "expand_matching_cb") else True,
            "list_directories": self.list_directories_cb.isChecked() if hasattr(self, "list_directories_cb") else True,
            "list_files": self.list_files_cb.isChecked() if hasattr(self, "list_files_cb") else True,
            "sort_directories_first": self.sort_directories_first_cb.isChecked() if hasattr(self, "sort_directories_first_cb") else True,
            # Statistics View (common) settings -- common_font_size_spin/
            # common_nice_bins_cb/common_bin_count_spin/common_tick_angle_
            # spin are recreated fresh at their hardcoded defaults every
            # _build_ui() (see _build_settings_tab), same as every other
            # widget a rebuild tears down -- unlike the checkboxes above,
            # though, nothing previously carried their actual current
            # value across that rebuild, so any full rebuild (Symmetrical
            # GUI, Dual Pane, Include footer buttons and options in
            # Symmetrical GUI, ...) silently reset the axis font size/
            # nice bins/bin count/tick angle back to defaults. Captured
            # here purely defensively (hasattr guards for the very first
            # build, before these exist yet) and restored below.
            "common_font_size": self.common_font_size_spin.value() if hasattr(self, "common_font_size_spin") else None,
            "common_nice_bins": self.common_nice_bins_cb.isChecked() if hasattr(self, "common_nice_bins_cb") else None,
            "common_bin_count": self.common_bin_count_spin.value() if hasattr(self, "common_bin_count_spin") else None,
            "common_tick_angle": self.common_tick_angle_spin.value() if hasattr(self, "common_tick_angle_spin") else None,
            "common_auto_tick_angle": self.common_auto_tick_angle_cb.isChecked() if hasattr(self, "common_auto_tick_angle_cb") else None,
            "flv_font_size": self.flv_font_size_spin.value() if hasattr(self, "flv_font_size_spin") else None,
            # Invert scrollwheel zoom direction -- a Global Option (see
            # _build_global_options_group), but pushed onto both panes'
            # TimelineWidgets the same way the common_* Statistics View
            # settings above are, so it needs the same capture/restore
            # treatment: the freshly-rebuilt TimelineWidgets otherwise
            # default back to invert_zoom_direction=False.
            "invert_statistics_zoom": self.invert_statistics_zoom_cb.isChecked() if hasattr(self, "invert_statistics_zoom_cb") else None,
            # Settings tab's own scroll position -- _build_settings_tab
            # builds a brand new QScrollArea every rebuild, which always
            # starts scrolled to the top; restored (deferred - see
            # _restore_ui_state) so a rebuild triggered from partway down
            # the tab (e.g. clicking Symmetrical GUI or Include footer
            # buttons and options in Symmetrical GUI there) doesn't throw
            # you back up to the top of it.
            "settings_scroll_pos": (
                self._settings_scroll.verticalScrollBar().value()
                if getattr(self, "_settings_scroll", None) else None
            ),
            # Every persisted control's current value (SettingsMixin.
            # _settings_widgets -- the same list Save Settings writes), so
            # _restore_ui_state can put ALL of them back on the freshly
            # built widgets, not just a handpicked few: a rebuild recreates
            # most Settings-tab controls at their hardcoded defaults, which
            # used to reset e.g. the Statistics View's "Strip most
            # significant calendar units" options, Bold title boxes, binary
            # sizes, the Sync warning limits, ... on every mode switch or
            # Symmetrical GUI toggle.
            "widget_values": self._rebuild_widget_values(),
        }

    # Settings whose own change is what triggers a rebuild, so the freshly
    # built widget already shows the new value -- never written back.
    # GUI Accessibility's GUI font, title sizes and other buttons settings
    # too (gui_access_ops.GUI_REBUILD_KEYS): the rebuild builds with them.
    _REBUILD_TRIGGER_SETTINGS = frozenset({"symmetrical_buttons"}) | GUI_REBUILD_KEYS

    def _rebuild_widget_values(self) -> dict:
        """name -> value of every persisted control (see _capture_ui_state)."""
        if not hasattr(self, "_settings_widgets"):
            return {}
        values = {}
        for name, widget in self._settings_widgets().items():
            if name in self._REBUILD_TRIGGER_SETTINGS:
                continue
            value = self._widget_value(widget)
            if value is not None:
                values[name] = value
        return values

    def _restore_ui_state(self, state: dict):
        self.file_filter_entry.setText(state["filter_text"])

        self.invert_filter_cb.blockSignals(True)
        self.invert_filter_cb.setChecked(state["invert_filter"])
        self.invert_filter_cb.blockSignals(False)

        self.ignore_case_filter_cb.blockSignals(True)
        self.ignore_case_filter_cb.setChecked(state.get("ignore_case_filter", True))
        self.ignore_case_filter_cb.blockSignals(False)

        self.include_path_cb.blockSignals(True)
        self.include_path_cb.setChecked(state.get("include_path_filter", True))
        self.include_path_cb.blockSignals(False)

        if getattr(self, "prefer_names_entry", None) is not None:
            self.prefer_names_entry.setText(state.get("prefer_text", ""))
            self.prefer_invert_cb.setChecked(state.get("prefer_invert", False))
            self.prefer_ignore_case_cb.setChecked(state.get("prefer_ignore_case", True))

        self.synchronize_views_cb.setChecked(state["synchronize_views"])

        self.recursive_folder_contents_cb.blockSignals(True)
        self.recursive_folder_contents_cb.setChecked(state["recursive_folder_contents"])
        self.recursive_folder_contents_cb.blockSignals(False)

        self.expand_matching_cb.setChecked(state["expand_matching"])

        self.list_directories_cb.blockSignals(True)
        self.list_directories_cb.setChecked(state["list_directories"])
        self.list_directories_cb.blockSignals(False)

        self.list_files_cb.blockSignals(True)
        self.list_files_cb.setChecked(state["list_files"])
        self.list_files_cb.blockSignals(False)

        self.sort_directories_first_cb.blockSignals(True)
        self.sort_directories_first_cb.setChecked(state["sort_directories_first"])
        self.sort_directories_first_cb.blockSignals(False)

        self.expand_matching_cb.setEnabled(self.recursive_folder_contents_cb.isChecked())

        # Statistics View (common) settings -- restore onto the freshly-
        # rebuilt widgets (see _capture_ui_state) before anything below
        # might repaint the panes; setValue/setChecked's own signal
        # (_on_common_font_size_changed etc.) re-applies the restored
        # value to both panes' TimelineWidgets the same way the user's
        # own change would, so there's no separate "push this onto
        # pane.timeline" step needed here.
        if state.get("common_font_size") is not None and hasattr(self, "common_font_size_spin"):
            self.common_font_size_spin.setValue(state["common_font_size"])
        if state.get("common_nice_bins") is not None and hasattr(self, "common_nice_bins_cb"):
            self.common_nice_bins_cb.setChecked(state["common_nice_bins"])
        if state.get("common_bin_count") is not None and hasattr(self, "common_bin_count_spin"):
            self.common_bin_count_spin.setValue(state["common_bin_count"])
        if state.get("common_tick_angle") is not None and hasattr(self, "common_tick_angle_spin"):
            self.common_tick_angle_spin.setValue(state["common_tick_angle"])
        if state.get("common_auto_tick_angle") is not None and hasattr(self, "common_auto_tick_angle_cb"):
            self.common_auto_tick_angle_cb.setChecked(state["common_auto_tick_angle"])
        if state.get("flv_font_size") is not None and hasattr(self, "flv_font_size_spin"):
            self.flv_font_size_spin.setValue(state["flv_font_size"])
        if state.get("invert_statistics_zoom") is not None and hasattr(self, "invert_statistics_zoom_cb"):
            self.invert_statistics_zoom_cb.setChecked(state["invert_statistics_zoom"])
        # Then every other persisted control (see _capture_ui_state's
        # "widget_values"), through the widgets' own setters like Load
        # Settings does, so their handlers push the values on to whatever
        # the rebuild recreated (the TimelineWidgets, ...). Setters that
        # don't change anything emit nothing, so the controls restored
        # above (some with signals blocked on purpose) are left alone.
        widgets = self._settings_widgets()
        for name, value in state.get("widget_values", {}).items():
            widget = widgets.get(name)
            if widget is not None:
                self._set_widget_value(widget, value)
        self._sync_global_filter_enabled()
        self._update_filter_field()
        self._update_prefer_field()

        # Settings tab scroll position -- deferred a beat via
        # QTimer.singleShot(0, ...) since the freshly-built scroll area's
        # content hasn't been laid out yet at this exact point in
        # _rebuild_ui/_on_dual_pane_changed, so its scrollbar range isn't
        # necessarily final yet; restoring on the next event-loop turn
        # (same idiom as update_listings elsewhere -- see qt-pitfalls)
        # guarantees the range is real before we set a position against it.
        scroll_pos = state.get("settings_scroll_pos")
        if scroll_pos is not None:
            def _restore_scroll(scroll=self._settings_scroll, pos=scroll_pos):
                if scroll is not None:
                    scroll.verticalScrollBar().setValue(pos)
            QTimer.singleShot(0, _restore_scroll)

        if state["left_path"]:
            self._navigate_pane(self.left, state["left_path"], refresh=False, record_history=False)
        if state["right_path"]:
            self._navigate_pane(self.right, state["right_path"], refresh=False, record_history=False)
        # Rebuilding here doesn't mean either pane's directory could
        # have actually changed -- this only ever runs after a purely
        # cosmetic full rebuild (Symmetrical GUI, Dual Pane, a color/
        # theme change, ...), so there's no reason to re-walk the
        # filesystem the way a real update_listings() call would.
        # _relist_from_existing_snapshots repopulates both (freshly
        # emptied) trees straight from each pane's still-valid, already-
        # in-memory snapshot instead -- see its own docstring.
        if state["left_path"] or state["right_path"]:
            self._relist_from_existing_snapshots()
            self._recount_all_panes()

        # Re-sync each pane's Files/Folders toggle to its actual
        # persisted mode (pane.tl_folder_mode -- set by
        # TimelineOpsMixin._on_timeline_mode_changed, survives the
        # rebuild since the DirectoryPane objects themselves aren't
        # recreated) -- the toggle buttons themselves ARE recreated
        # fresh every rebuild (see _build_directory_widgets) and always
        # default to Files checked, which otherwise left a pane still
        # actually plotting Folder bins with its buttons silently
        # showing Files selected instead. Done last, after the data
        # refresh above, so a genuine mode change this triggers (Files
        # checked -> False, since only an actual state flip emits
        # toggled) has current data to plot rather than whatever the
        # fresh TimelineWidget started with.
        for pane in (self.left, self.right):
            if getattr(pane, "tl_folder_mode", False):
                pane.tl_folders_mode_button.setChecked(True)

    def _on_symmetrical_buttons_changed(self, checked_state):
        self._symmetrical_buttons = bool(checked_state)
        self._rebuild_ui()

    def _on_unnatural_scrolling_changed(self, checked_state):
        # No self._ flag needed -- the app-wide filter's install state
        # (see custom_widgets.set_unnatural_scrolling/
        # is_unnatural_scrolling_enabled) already is that flag, and
        # survives _rebuild_ui the same way.
        set_unnatural_scrolling(bool(checked_state))

    def _on_invert_statistics_zoom_changed(self, checked_state):
        checked = bool(checked_state)
        for pane in (self.left, self.right):
            pane.timeline.set_invert_zoom_direction(checked)

    def _on_dual_pane_changed(self, checked_state):
        enabled = bool(checked_state)
        if enabled == self._dual_pane_enabled:
            return
        self._switch_mode(dual=enabled, explorer=False)

    def _on_force_single_date_column_changed(self, checked):
        self._force_single_date_column = bool(checked)
        for pane in (self.left, self.right):
            self._update_pane_date_columns(pane)

    # ------------------------------------------------------- Transfer group

    def _numeric_span(self, value) -> str:
        """Rich-text <span> wrapping one numeric value for a Main-tab/
        File-List-View/Statistics-view title (e.g. the "1,234 (56.7 MB)"
        of "Total: 1,234 items (56.7 MB)" -- each figure separately -- or a "Files: X" count) --
        self._title_numeric_color/_title_numeric_bold (Settings tab ->
        Misc Colors -> "Title Numeric Colors"). The surrounding label
        text (the "Total:"/"items"/"Files:" part, parentheses included) is left with no color of
        its own so it always follows the widget's normal palette text
        color instead of a hardcoded, theme-blind hex -- see
        _build_directory_widgets/_build_statistics_panel, which used to
        set color: #F5F5F5 directly on these labels and looked fine on
        Dark but washed out on Light."""
        # Explicit either way: some of these titles (the Main tab's
        # "Total: ..." line) are already bold as a whole, so a span with
        # no weight of its own just inherits that -- which made the Bold
        # setting look like it did nothing there.
        weight = "font-weight:bold;" if self._title_numeric_bold else "font-weight:normal;"
        return f'<span style="color:{self._title_numeric_color};{weight}">{value}</span>'

    # The overview count labels: "Total: N items (size)" and "Free: size"
    # above each Treeview, "Files: X - Folders: Y" in each Statistics
    # View's title line.
    _OVERVIEW_LABELS = ("total_items_label", "free_space_label", "tl_totals_label")
    # The titles: "Treeview" (row above the panes), "Statistics View".
    _TITLE_LABELS = ("flv_title_label", "tl_title_label")

    def _overview_text_stylesheet(self) -> str:
        """Stylesheet of the overview count labels (Title and overview
        counts -> Title Colors -> "Overview count text" and its Bold box);
        the figures in them carry their own color/weight (_numeric_span)."""
        weight = "bold" if self._title_text_bold else "normal"
        color = f" color: {self._title_text_color};" if self._title_text_color else ""
        return f"font-weight: {weight};{color}"

    def _title_label_stylesheet(self) -> str:
        """Stylesheet of the titles (Title Colors -> "Titles" and its Bold
        box)."""
        weight = "bold" if self._title_label_bold else "normal"
        color = f" color: {self._title_label_color};" if self._title_label_color else ""
        return f"font-weight: {weight};{color}"

    @staticmethod
    def _set_label_point_size(label, point_size):
        """`label`'s font at `point_size` (None: the application's)."""
        font = QFont(label.font())
        size = point_size or QApplication.font().pointSize()
        if size > 0 and font.pointSize() != size:
            font.setPointSize(int(size))
            label.setFont(font)

    def _apply_title_style(self):
        """Re-applies the title and overview count look -- colors, Bold and
        font sizes (Settings -> Global Settings -> Title and overview
        counts) -- to every such label, both panes, then re-lays out the
        overview counts (their wrapping depends on the font)."""
        overview_sheet = self._overview_text_stylesheet()
        title_sheet = self._title_label_stylesheet()
        for pane in (getattr(self, "left", None), getattr(self, "right", None)):
            if pane is None:
                continue
            for attrs, sheet, size in ((self._OVERVIEW_LABELS, overview_sheet, self._overview_font_pt),
                                       (self._TITLE_LABELS, title_sheet, self._title_font_pt)):
                for attr in attrs:
                    label = getattr(pane, attr, None)
                    if label is None:
                        continue
                    try:
                        if label.styleSheet() != sheet:
                            label.setStyleSheet(sheet)
                        self._set_label_point_size(label, size)
                    except RuntimeError:
                        pass  # from before a UI rebuild
            # GUI Accessibility -> Treeview -> Diff totals font size.
            label = getattr(pane, "count_label", None)
            if label is not None:
                try:
                    self._set_label_point_size(label, self._diff_counts_font_pt)
                except RuntimeError:
                    pass
            # The big "Duplicate Finder" heading keeps its own bold font,
            # in the Titles color.
            label = getattr(pane, "dup_title_label", None)
            if label is not None:
                wanted = f"color: {self._title_label_color};" if self._title_label_color else ""
                try:
                    if label.styleSheet() != wanted:
                        label.setStyleSheet(wanted)
                except RuntimeError:
                    pass
        if hasattr(self, "_render_toolbar_labels"):
            self._render_toolbar_labels()

    def _status_line_style(self, has_selection: bool) -> str:
        """Stylesheet for a pane's status-line summary label (see
        SelectionMixin.update_selection_count): the "Status line Selected
        info" color while something is selected, "Status line Unselected"
        otherwise (no color rule at all when that one is None -- the
        widget's own palette text color)."""
        color = self._status_selected_color if has_selection else self._status_unselected_color
        return f"color: {color}; padding: 2px 0;" if color else "padding: 2px 0;"

    def _style_group_border(self, group):
        """Gives one Main-tab group box an edge in self._group_border_color.
        A stylesheet'd QGroupBox ignores setAlignment() for its title, so
        the title position is spelled out here from the group's current
        alignment -- hence this must be re-run whenever that changes
        (see ResponsiveLayoutMixin._fill_group)."""
        if group is None:
            return
        align = group.alignment()
        if align & Qt.AlignRight:
            position, offset = "top right", "right: 8px;"
        elif align & Qt.AlignHCenter:
            position, offset = "top center", ""
        else:
            position, offset = "top left", "left: 8px;"
        group.setStyleSheet(
            f"QGroupBox {{ border: 1px solid {self._group_border_color};"
            " border-radius: 3px; margin-top: 1.2ex; }"
            f" QGroupBox::title {{ subcontrol-origin: margin;"
            f" subcontrol-position: {position}; {offset} padding: 0 3px; }}"
        )

    def _apply_group_borders(self):
        """Restyles every Main-tab group box's edge, and the Settings
        page's (Settings tab -> Misc Colors -> "Group border")."""
        groups = [
            getattr(self, "both_panes_group", None),
            getattr(self, "filter_frame_group", None),
            getattr(self, "global_options_group", None),
            getattr(self, "comparison_copy_group", None),
            getattr(self, "extra_copies_keep_group", None),
        ]
        for pane in (self.left, self.right):
            for attr in ("select_group", "file_op_group", "clipboard_group"):
                groups.append(getattr(pane, attr, None))
        for group in groups:
            self._style_group_border(group)
        page = getattr(self, "_settings_page", None)
        if page is not None:
            try:
                page.setStyleSheet(self._settings_page_stylesheet())
            except RuntimeError:
                pass  # the page from before a UI rebuild, already deleted

    def _apply_status_line_colors(self):
        """Re-applies the two status-line colors to both panes' summary
        labels right away -- called by the Settings tab's color swatches
        when either changes, and after Load Settings/Reload Defaults/a
        theme switch. Restyles only (the text itself may currently be an
        operation message rather than the selection summary, and isn't
        this method's to overwrite)."""
        for pane in (self.left, self.right):
            tree = getattr(pane, "tree", None)
            label = self.left_selection_label if pane is self.left else getattr(self, "right_selection_label", None)
            if tree is None or label is None:
                continue
            label.setStyleSheet(self._status_line_style(bool(tree.selectedItems())))
            self._update_secondary_status(pane)  # its message's color

    def _default_button_colors(self) -> tuple[str, str]:
        """Neutral color for buttons that don't already have a
        meaningful color of their own (Expand/Collapse/Rename/Refresh/
        etc.) -- self._custom_default_button_colors (Settings tab ->
        Colors & Theme -> "Default Button Colors"), when set, overrides
        the automatic computation below entirely. Otherwise: computed as
        just a shade brighter than the window background itself, rather
        than a fixed light gray, so on a dark theme these buttons read
        as "a bit lighter than the surrounding GUI" instead of standing
        out starkly bright against it. Falls back to slightly *darker*
        than the background on a light theme, for the same reason in
        reverse."""
        if self._custom_default_button_colors is not None:
            return self._custom_default_button_colors
        bg = getattr(self, "_theme_window_color", None) or self.palette().color(QPalette.Window)
        if bg.lightness() < 128:
            default_bg = bg.lighter(130)
            default_fg = "#F5F5F5"
        else:
            default_bg = bg.darker(110)
            default_fg = "black"
        return default_bg.name(), default_fg

    def _stats_button_color_for(self, key: str) -> tuple[str, str]:
        """(bg, fg) for one of the four Statistics-view buttons (Files/
        Folders mode toggle, Copy--> /Move--> ) -- self._stats_button_
        colors[key], when set, overrides _default_button_colors()
        entirely, same "explicit override or fall back to the neutral
        default" pattern _default_button_colors itself uses for
        self._custom_default_button_colors."""
        custom = self._stats_button_colors.get(key)
        if custom is not None:
            return tuple(custom)
        if key == "mode_pressed":
            # The Files/Folders switch's pressed-in look starts as the Main
            # tab mode switch's fixed blue, not the theme's button default.
            return tuple(_DEFAULT_MAIN_BUTTON_COLORS["mode_pressed"])
        return self._default_button_colors()

    def _stats_mode_button_sheet(self) -> str:
        """Stylesheet of a Statistics View's Files/Folders mode switch:
        Settings tab -> Statistics View -> Buttons -> "Mode switch
        (released)" / "(pressed)" -- same kind of sheet as the Main tab's
        mode switch (_mode_button_sheet)."""
        bg, fg = self._stats_button_color_for("mode_unpressed")
        pressed_bg, pressed_fg = self._stats_button_color_for("mode_pressed")
        return _mode_button_stylesheet(bg, fg, pressed_bg, pressed_fg)

    def _fit_range_stylesheet(self, enabled: bool) -> str:
        """Stylesheet for a Statistics View's Fit Range button, in its
        own color (Statistics View -> Buttons -> "Fit Range"). It sits
        disabled for as long as Auto Range is on; the disabled look is
        _bevel_button_stylesheet's own :disabled rule (the same one the
        Hash button gets), so `enabled` no longer changes the sheet. The
        parameter stays so the existing call sites keep working."""
        bg, fg = self._stats_button_color_for("fit_range")
        return _bevel_button_stylesheet(bg, fg)

    def _apply_stats_button_colors(self):
        """Re-applies self._stats_button_colors to the live Statistics-
        view buttons on both panes (Files/Folders mode switch, Reset, Fit
        Range, Zoom in/out), without a full rebuild -- called by each
        color swatch's own change handler (see
        _on_stats_button_color_changed) and once after Load Settings.
        One shared color per button regardless of which pane -- same
        convention the rest of this app's button colors use."""
        for pane in (self.left, self.right):
            for attr in ("tl_files_mode_button", "tl_folders_mode_button"):
                button = getattr(pane, attr, None)
                if button is not None:
                    button.setStyleSheet(self._stats_mode_button_sheet())
            for key, attr in (
                ("reset", "tl_reset_button"),
                ("zoom_in", "tl_zoom_in_button"), ("zoom_out", "tl_zoom_out_button"),
            ):
                button = getattr(pane, attr, None)
                if button is not None:
                    button.setStyleSheet(_bevel_button_stylesheet(*self._stats_button_color_for(key)))
            fit_range = getattr(pane, "tl_readjust_vrange_button", None)
            if fit_range is not None:
                fit_range.setStyleSheet(self._fit_range_stylesheet(fit_range.isEnabled()))

    def _on_stats_button_color_changed(self, key: str, is_bg: bool, hex_color: str):
        bg, fg = self._stats_button_color_for(key)
        bg, fg = (hex_color, fg) if is_bg else (bg, hex_color)
        self._stats_button_colors[key] = [bg, fg]
        self._apply_stats_button_colors()

    def _main_button_color_for(self, key: str) -> tuple[str, str]:
        """(bg, fg) for one of Clipboard's Copy/Cut/Paste/Paste Folders/
        Copy -->/Move -->, File Op's Rename/New Folder/Delete, Refresh, or
        the Treeview's Up one folder/Select Directory/Empty view/
        Expand/Collapse. An explicit self._main_button_colors[key] (list,
        not None) always wins; failing that, _DEFAULT_MAIN_BUTTON_COLORS
        [key]'s fixed design color for the ones that have one, or
        _default_button_colors() (the same theme-neutral fallback
        _stats_button_color_for uses) for the rest (see custom_widgets.
        _THEME_DEFAULT_MAIN_BUTTON_KEYS)."""
        custom = self._main_button_colors.get(key)
        if custom is not None:
            return tuple(custom)
        if key in _DEFAULT_MAIN_BUTTON_COLORS:
            return tuple(_DEFAULT_MAIN_BUTTON_COLORS[key])
        return self._default_button_colors()

    def _apply_main_button_colors(self):
        """Re-applies self._main_button_colors to every live button it
        colors -- Clipboard (incl. Copy -->/Move -->), File Op, the File
        List View's own buttons (both panes) and Global Options' Refresh
        -- button fg and, where that button has one, its icon's color too,
        without a full rebuild. Called by each color swatch's own change
        handler (see _on_main_button_color_changed) and once after Load
        Settings."""
        refresh = getattr(self, "refresh_button", None)
        if refresh is not None:
            refresh.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for("refresh")))
        self._apply_mode_button_colors()
        for attr in ("left_cancel_button", "right_cancel_button"):
            button = getattr(self, attr, None)
            if button is not None:
                try:
                    button.setStyleSheet(self._cancel_button_stylesheet())
                except RuntimeError:
                    pass  # replaced by a UI rebuild
        for attr, key in (("apply_filter_button", "filter_apply"), ("filter_to_list_button", "filter_to_list")):
            button = getattr(self, attr, None)
            if button is not None:
                button.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for(key)))
        # The Settings tab's Save / Load Settings and Reload Defaults.
        for attr, key in (("save_settings_button", "settings_save"),
                          ("load_settings_button", "settings_load"),
                          ("reset_settings_button", "settings_reload")):
            button = getattr(self, attr, None)
            if button is not None:
                try:
                    button.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for(key)))
                except RuntimeError:
                    pass  # replaced by a UI rebuild
        self._update_prefer_clear_style()  # Duplicate Finder mode's Prefer names Clear
        # The File Filter's Clear, Show all and both Hide selected buttons:
        # their colors depend on whether anything is filtered/hidden.
        self._update_hide_controls()
        self._update_link_button()
        self._update_undo_button()
        for pane in (self.left, self.right):
            across = getattr(pane, "_across_buttons", {})
            buttons = {
                **pane._clipboard_buttons,
                "copy_across": across.get("copy"), "move_across": across.get("move"),
                "new_folder": pane.new_folder_button, "delete": pane.delete_button,
                "rename": pane.rename_button, "dates": getattr(pane, "dates_button", None),
                "up": getattr(pane, "up_button", None),
                "select_dir": getattr(pane, "select_button", None),
                "hash": getattr(pane, "hash_button", None),
                "pane_refresh": getattr(pane, "pane_refresh_button", None),
                "save_snapshot": getattr(pane, "save_snapshot_button", None),
                "clear_view": getattr(pane, "clear_view_button", None),
                "expand_all": getattr(pane, "expand_all_button", None),
                "collapse_all": getattr(pane, "collapse_all_button", None),
            }
            for key, button in buttons.items():
                if button is None:
                    continue
                bg, fg = self._main_button_color_for(key)
                button.setStyleSheet(_bevel_button_stylesheet(bg, fg))
                icon_kind = _MAIN_BUTTON_ICON_KINDS.get(key)
                if icon_kind is not None:
                    button.setIcon(self._make_icon(icon_kind, fg))

    def _on_main_button_color_changed(self, key: str, is_bg: bool, hex_color: str):
        bg, fg = self._main_button_color_for(key)
        bg, fg = (hex_color, fg) if is_bg else (bg, hex_color)
        self._main_button_colors[key] = [bg, fg]
        self._apply_main_button_colors()

    def _uniform_button_size(self) -> tuple[int, int]:
        """(width, height) shared by essentially every button in the app
        -- sized to fit the longest label among the Select group's own
        buttons ("Diff Folders"/"Select All"/"Item Parent"), plus
        padding for the 3D bevel border and a bit of breathing room (one
        average character width extra, past the tightest fit, since
        "Diff Folders" was still clipping at the previous padding) --
        rather than stretching to fit far longer labels elsewhere
        ("Select Directory", "Make New Folder"), which made every button
        needlessly big. Computed once and cached, since it depends only
        on the app's font, not on anything that changes per pane/group."""
        if not hasattr(self, "_uniform_button_dims"):
            # GUI Accessibility -> Other buttons: their font size, and
            # Compact buttons (no padding above or below, a tight width).
            fm, compact = self._other_button_metrics()
            longest = max(
                fm.horizontalAdvance(s) for s in ("Diff Folders", "Select All", "Item Parent", "All Parents", "Item Childs", "All Childs")
            )
            if compact:
                self._uniform_button_dims = (longest + 12, fm.height() + 4)
            else:
                self._uniform_button_dims = (longest + 14 + fm.averageCharWidth(), fm.height() + 10)
        return self._uniform_button_dims

    def _view_button_width(self) -> int:
        """Shared width of the Treeview's "Empty view" and the
        Statistics View's "Reset view" buttons, which sit one above the
        other at the pane's outer edge: the wider of the two labels plus
        the usual bevel and one-average-character padding. Cached --
        depends only on the app's font."""
        if not hasattr(self, "_view_button_w"):
            fm, compact = self._other_button_metrics()
            self._view_button_w = max(
                fm.horizontalAdvance("Empty view"), fm.horizontalAdvance("Reset view")
            ) + (12 if compact else 14 + fm.averageCharWidth())
        return self._view_button_w

    def _stats_across_button_size(self, kind: str = "copy") -> tuple[int, int]:
        """Fixed size for the Statistics View's Copy--> / Move--> buttons
        -- computed from each action's own actual labels (`kind` is
        "copy" or "move"), unlike _uniform_button_size's, which is sized
        for the Select group's much longer "Diff Folders"/"Select All"
        and left these two short arrow-labeled buttons sitting in a wide
        band of dead space on either side of their text. Takes the max
        width across both arrow directions for the given kind rather
        than each pane computing its own from just the label it happens
        to show, so the two panes' buttons for the same action stay the
        same width as each other regardless of which side's arrow points
        which way. Both kinds get the same one-extra-average-character
        pad on top of their own text width -- Ragnar found the plain
        text-hugging width read a touch cramped for both. Cached per
        kind, same way _uniform_button_size caches its own -- depends
        only on the app's font."""
        cache_attr = f"_stats_across_button_dims_{kind}"
        if not hasattr(self, cache_attr):
            fm, compact = self._other_button_metrics()
            labels = ("Copy \u2192", "\u2190 Copy") if kind == "copy" else ("Move \u2192", "\u2190 Move")
            longest = max(fm.horizontalAdvance(s) for s in labels)
            width = longest + (12 if compact else 8 + 2 * fm.averageCharWidth())
            _, height = self._uniform_button_size()
            setattr(self, cache_attr, (width, height))
        return getattr(self, cache_attr)

    def _refresh_button_size(self) -> tuple[int, int]:
        """Fixed size for the Refresh button -- its own actual label
        width plus a small fixed pad, rather than _uniform_button_size's
        (sized for the Select group's much longer "Diff Folders"/"Select
        All", which left Refresh sitting in a wide band of dead space on
        either side of its own short text). Same one-extra-average-
        character pad _stats_across_button_size now gives Copy/Move, on
        top of that base pad -- Ragnar found the first pass a touch too
        narrow. Cached the same way those do -- depends only on the
        app's font."""
        if not hasattr(self, "_refresh_button_dims"):
            fm, compact = self._other_button_metrics()
            width = fm.horizontalAdvance("Refresh") + (12 if compact else 14 + fm.averageCharWidth())
            _, height = self._uniform_button_size()
            self._refresh_button_dims = (width, height)
        return self._refresh_button_dims

    def _cancel_button_stylesheet(self) -> str:
        """Cancel buttons use the "cancel" color (Settings -> Misc Buttons,
        red by default) while active; while disabled they fade
        toward the window's own background color instead of staying a
        flat/dark color, for a proper "grayed out" look regardless of the
        active Qt palette/theme."""
        active_hex, fg_hex = self._main_button_color_for("cancel")
        active = QColor(active_hex)
        bg = getattr(self, "_theme_window_color", None) or self.palette().color(QPalette.Window)
        t = 0.65  # how far toward the background color to blend
        disabled = QColor(
            int(active.red() + (bg.red() - active.red()) * t),
            int(active.green() + (bg.green() - active.green()) * t),
            int(active.blue() + (bg.blue() - active.blue()) * t),
        )
        disabled_fg = bg.lighter(160) if bg.lightness() < 128 else bg.darker(160)
        pressed = _darken_hex(active_hex)
        return (
            "QPushButton {"
            f" background-color: {active_hex}; color: {fg_hex};"
            f" border: 2px solid {active_hex}; border-style: outset;"
            " border-radius: 3px; padding: 4px 8px;"
            "}"
            f"QPushButton:pressed {{"
            f" background-color: {pressed}; color: {fg_hex};"
            f" border: 2px solid {active_hex}; border-style: inset;"
            f" border-radius: 3px; padding: 4px 8px;"
            f"}}"
            f"QPushButton:disabled {{"
            f" background-color: {disabled.name()}; color: {disabled_fg.name()};"
            f" border: 2px solid {disabled.name()}; border-style: outset;"
            f" border-radius: 3px; padding: 4px 8px;"
            f"}}"
        )

    def _status_progress_bar_stylesheet(self) -> str:
        """Shared look for both status-line progress bars -- identical to
        the old single Transfer-group bar's style, just factored out
        since there are two of them now. Colors come from
        self._progress_bar_colors (Settings tab: foreground = chunk,
        background = track, busy = indeterminate-mode chunk) rather than
        being fixed, so a color change there just means re-applying this
        same stylesheet string to both bars again -- see
        _on_progress_bar_color_changed."""
        colors = self._progress_bar_colors
        return (
            "QProgressBar {"
            f" background-color: {colors['bg']}; border: 1px solid #555555;"
            " border-radius: 3px;"
            "}"
            "QProgressBar::chunk {"
            f" background-color: {colors['fg']}; border-radius: 2px;"
            "}"
            "QProgressBar[busy=\"true\"]::chunk {"
            f" background-color: {colors['busy']};"
            "}"
        )

    def _build_status_line(self) -> QWidget:
        """Bottom status line -- one row (2026-12-18), laid out by
        StatusLineLayout:

          [left status label]  [==== progress bar ====]  [right status label]

        left_selection_label/right_selection_label sit at their pane's
        edge, doing double duty as each side's live selection count, that
        side's own operation status text ("Enumerating...", "Copying...",
        a live "N items" tick, etc, set by TransferMixin/SelectionMixin --
        see _active_status_label) and its messages (hash cache, snapshot
        origin, "Copied ..." -- see SnapshotOpsMixin._set_secondary_status); a
        result just sits in that label until the next thing overwrites it.

        One progress bar, always shown, centered: a quarter of the row's
        width. A left-pane operation fills it left-to-right, a right-pane
        one right-to-left (setInvertedAppearance, set per operation by
        TransferMixin). left_progress_bar and right_progress_bar are both
        this one bar, so code that picks "this side's bar" still works.
        The Cancel button lives in the Both Panes group (see
        _build_both_panes_group)."""
        # Mirrored on the Settings tab's own bar (see
        # SettingsTabMixin._build_settings_progress_row).
        self.progress_bar = MirroredProgressBar()
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(20)
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        self.progress_bar.setStyleSheet(self._status_progress_bar_stylesheet())
        self.left_progress_bar = self.progress_bar
        self.right_progress_bar = self.progress_bar

        # Left/right pane selection counts -- moved here from the
        # Select group's own title (see selection_ops.py, wherever it
        # currently formats that string) so the title itself can be
        # dropped in the narrow layout without losing the count. Now
        # also where that side's own operation status text lives (see
        # docstring above) -- left-aligned toward the left pane's own
        # edge, right-aligned toward the right pane's.
        self.left_selection_label = StatusLabel("")
        self.left_selection_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.left_selection_label.setStyleSheet("padding: 2px 0;")

        self.right_selection_label = StatusLabel("")
        self.right_selection_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.right_selection_label.setStyleSheet("padding: 2px 0;")

        # Both labels get one fixed height, whatever they show. An empty
        # QLabel asks for almost no height, and the rich-text layout
        # QLabel switches to for markup (colored/bold spans -- e.g. an
        # appended operation duration) asks for a pixel or two more than
        # plain text does. With the row free to follow its tallest label,
        # every time a pane's operation emptied its own label or flipped it
        # between plain and rich text, the row shrank or grew, and the main
        # layout handed those pixels to and from the splitter above: the
        # Treeview and Statistics View visibly stuttered. Once the
        # *other* label had shown the tallest variant it held the row
        # open, which is why the stutter stopped after the first action
        # on the other pane (and, with Dual Pane off, never would have,
        # the right label being hidden). So: the tallest of plain text,
        # rich text, and one font line plus the "padding: 2px 0" every
        # stylesheet these labels get (see _status_line_style) -- measured
        # through sizeHint, which includes that stylesheet padding. Never
        # clips anything: neither label word-wraps.
        probe = self.left_selection_label
        heights = [QFontMetrics(probe.font()).height() + 4]
        for sample in ("Ag", '<span style="font-weight:bold;color:#E68C14;">Ag</span> Ag'):
            probe.setText(sample)
            heights.append(probe.sizeHint().height())
        probe.setText("")
        status_line_h = max(heights)
        self.left_selection_label.setFixedHeight(status_line_h)
        self.right_selection_label.setFixedHeight(status_line_h)

        container = QWidget()
        layout = StatusLineLayout(container)
        layout.setContentsMargins(_PANE_SIDE_MARGIN, 0, _PANE_SIDE_MARGIN, 0)
        self._status_line_layout = layout
        layout.single = self._explorer_mode
        layout.set_widget("left_label", self.left_selection_label)
        layout.set_widget("bar", self.progress_bar)
        if self._explorer_mode:
            self.right_selection_label.setParent(container)
            self.right_selection_label.hide()
        else:
            layout.set_widget("right_label", self.right_selection_label)
        settings_bar = getattr(self, "settings_progress_bar", None)
        if settings_bar is not None and MirroredProgressBar._alive(settings_bar):
            self.progress_bar.add_mirror(settings_bar)
        # Each pane's standing message, attached after its status text.
        for pane in (self.left, self.right):
            self._update_secondary_status(pane)
        return container

    def _build_filter_frame(self) -> QGroupBox:
        """File Filter group: just the filter controls themselves plus
        Invert (Invert applies to the filter, so it stays here rather
        than moving to Global Options with the other checkboxes) --
        row 1 is the dropdown and the entry; row 2 is Clear (lower left,
        under the dropdown) and Invert/Ignore case (left) and Apply
        (right), aligned directly below the text entry via a QGridLayout
        column. The dropdown is as wide as Quick Options' Comparison type
        drop-down (see _build_main_tab)."""
        frame = QGroupBox("Global File Filter")
        self.filter_frame_group = frame
        grid = QGridLayout(frame)

        _uniform_w, uniform_h = self._uniform_button_size()

        self.clear_filter_button = QPushButton("Clear")
        # Same size as Quick Options' Refresh button.
        self.clear_filter_button.setFixedSize(*self._refresh_button_size())
        self.clear_filter_button.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for("filter_clear")))
        self.clear_filter_button.clicked.connect(self.clear_filter)
        # Lower left corner of the group: first in the second row, below.

        self.file_type_dropdown = WidthMatchedComboBox()
        self._refresh_file_type_dropdown()
        self.file_type_dropdown.currentIndexChanged.connect(self.add_file_type)
        grid.addWidget(self.file_type_dropdown, 0, 0)

        self.file_filter_entry = QLineEdit()
        # Not a fixed width: a minimum width (so it never collapses to
        # nothing) plus the column stretch below makes the entry the one
        # that grows/narrows with the window.
        self.file_filter_entry.setMinimumWidth(40)
        self.file_filter_entry.textChanged.connect(lambda _text: self._on_filter_text_edited())
        self.file_filter_entry.returnPressed.connect(self.apply_filter)
        grid.addWidget(self.file_filter_entry, 0, 1)
        grid.setColumnStretch(1, 1)

        self.apply_filter_button = QPushButton("Apply")
        self.apply_filter_button.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for("filter_apply")))
        self.apply_filter_button.setFixedSize(self.apply_filter_button.sizeHint().width(), uniform_h)
        self.apply_filter_button.clicked.connect(self.apply_filter)

        self.filter_to_list_button = QPushButton("+List")
        self.filter_to_list_button.setStyleSheet(_bevel_button_stylesheet(*self._main_button_color_for("filter_to_list")))
        self.filter_to_list_button.setFixedSize(self.filter_to_list_button.sizeHint().width(), uniform_h)
        self.filter_to_list_button.setToolTip(
            "+List: add the filter as a new entry in the File Filter List (Settings tab), and save the settings.")
        self.filter_to_list_button.clicked.connect(self._add_filter_to_list)
        self.file_filter_entry.textChanged.connect(lambda _text: self._update_filter_to_list_button())

        # Row 2, directly below the text entry: Invert on the left, Apply
        # right-aligned at the entry's right edge.
        self.invert_filter_cb = QCheckBox("Invert")
        self.invert_filter_cb.stateChanged.connect(self.apply_filter)
        invert_apply_row = QHBoxLayout()
        self._filter_options_row = invert_apply_row
        invert_apply_row.setContentsMargins(0, 0, 0, 0)
        invert_apply_row.addWidget(self.invert_filter_cb)
        # On by default, and a plain per-session choice like Invert: not
        # saved in the settings file. Not touched by Clear either.
        self.ignore_case_filter_cb = QCheckBox("Ig. case")
        self.ignore_case_filter_cb.setChecked(True)
        self.ignore_case_filter_cb.setToolTip(
            "Ignore case: 'Photo' also finds photo, PHOTO ...; off, capitalisation must match.")
        self.ignore_case_filter_cb.stateChanged.connect(self.apply_filter)
        invert_apply_row.addSpacerItem(self._filter_row_gap())
        invert_apply_row.addWidget(self.ignore_case_filter_cb)
        # Like Ignore case: on by default, not saved, not touched by Clear.
        self.include_path_cb = QCheckBox("Path")
        self.include_path_cb.setChecked(True)
        self.include_path_cb.setToolTip(
            "Include path: the filter also looks at the names of the folders a file is in, not just the file's own.")
        self.include_path_cb.stateChanged.connect(self.apply_filter)
        invert_apply_row.addSpacerItem(self._filter_row_gap())
        invert_apply_row.addWidget(self.include_path_cb)
        # What hides parts of the GUI goes in here, at the right (see
        # _fill_filter_options).
        invert_apply_row.addStretch(1)
        invert_apply_row.addWidget(self.filter_to_list_button)
        invert_apply_row.addWidget(self.apply_filter_button)
        # In a narrow window the two checkboxes' texts are clipped (never
        # their boxes) instead of pushing Apply past the group's right edge.
        indicator = self.style().pixelMetric(QStyle.PM_IndicatorWidth) + 4
        for cb in (self.invert_filter_cb, self.ignore_case_filter_cb, self.include_path_cb):
            cb.setMinimumWidth(indicator)
            cb.setSizePolicy(QSizePolicy.Preferred, cb.sizePolicy().verticalPolicy())
        if not self.invert_filter_cb.toolTip():
            self.invert_filter_cb.setToolTip("Invert: show only what does not match the filter.")
        # Clear starts the row instead of having the drop-down's column to
        # itself: three more checkboxes to fit (_fill_filter_options).
        invert_apply_row.insertWidget(0, self.clear_filter_button)
        invert_apply_row.insertSpacerItem(1, self._filter_row_gap())
        grid.addLayout(invert_apply_row, 1, 0, 1, 2)

        self._sync_global_filter_enabled()
        self._update_hide_controls()
        self._update_filter_field()
        return frame

    @staticmethod
    def _filter_row_gap() -> QSpacerItem:
        """A gap in the filter's second row; it gives way in a narrow window."""
        return QSpacerItem(12, 0, QSizePolicy.Maximum, QSizePolicy.Minimum)

    def _any_folder_set(self) -> bool:
        """True if at least one pane's directory entry holds an existing
        folder -- the same test update_listings uses for a pane's
        directory being valid."""
        for pane in (getattr(self, "left", None), getattr(self, "right", None)):
            entry = getattr(pane, "entry", None)
            if entry is None:
                continue
            try:
                if self._isdir(entry.text()):
                    return True
            except RuntimeError:
                # The entry from before a UI rebuild, already deleted.
                continue
        return False

    def _sync_global_filter_enabled(self):
        """Global File Filter (the whole group: Clear, type dropdown,
        text, Apply, Invert) only works against loaded folders -- applying
        it before any is set crashes -- so it stays disabled until at
        least one pane has a folder, and is disabled again (and cleared,
        see clear_pane_view) when the last one goes."""
        frame = getattr(self, "filter_frame_group", None)
        if frame is None:
            return
        enabled = self._any_folder_set()
        try:
            # This group also holds the Statistics View / Buttons / 1-pane
            # mode options, which work without a folder.
            toggles = getattr(self, "_filter_visibility_copies", ())
            for child in frame.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
                if child not in toggles:
                    child.setEnabled(enabled)
            frame.setToolTip("" if enabled else "Available once a folder is loaded.")
            self._update_filter_to_list_button()
        except RuntimeError:
            pass  # the frame from before a UI rebuild, already deleted

    def _global_options_row_indents(self, row1: QHBoxLayout, row2: QHBoxLayout) -> tuple[int, int]:
        """Computed leading-space amounts for Global Options' two-row
        wide layout: (recursive_indent, expand_extra_indent).
        recursive_indent is how much blank space Row 1 needs before
        "Recursive Folder Selections" so it lands above "Expand To
        Selection" in Row 2 -- derived from Synchronize Views/
        Symmetrical GUI's own actual rendered widths (plus Row 2's own
        fixed 20px lead-in and both rows' real inter-widget spacing)
        rather than a guessed pixel constant, so it keeps tracking
        correctly if the app's font or DPI changes. expand_extra_indent
        is a small additional nudge applied to Row 2's own spacing right
        before Expand To Selection, so it reads as sitting a bit
        indented under Recursive Folder Selections rather than exactly
        flush with it. Both rows share the same left margin (the same
        outer QVBoxLayout), so this only produces a correct result if
        Row 1/Row 2 are assembled the same way both here and in
        _relayout_global_options_group's own wide branch -- both call
        this same method (passing their own not-yet-populated row1/row2)
        rather than each hand-computing/duplicating the spacing, so the
        two can't drift out of sync. Callable before row1/row2 have any
        widgets added -- only their own .spacing() is used, which
        reflects Qt's style default even when empty."""
        row1_spacing = row1.spacing() if row1.spacing() >= 0 else 6
        row2_spacing = row2.spacing() if row2.spacing() >= 0 else 6
        row2_leading = 20
        expand_extra_indent = 16
        sync_w = self.synchronize_views_cb.sizeHint().width()
        sym_w = self.symmetrical_buttons_cb.sizeHint().width()
        dual_w = self.dual_pane_cb.sizeHint().width()
        target_x = row2_leading + sync_w + row2_spacing + sym_w + row2_spacing
        recursive_indent = max(int(target_x - dual_w - row1_spacing), 8)
        return recursive_indent, expand_extra_indent

    def _build_global_options_group(self) -> QGroupBox:
        """Global Options group: a handful of quick-access toggles next
        to the File Filter, in two rows -- row 1 is options that either
        stand alone or decide another option's enabled state (Dual Pane,
        Recursive Folder Selections); row 2,
        indented, is the options whose enabled state actually depends on
        one of those (Synchronize Views/Symmetrical GUI on Dual Pane,
        Expand To Selection on Recursive Folder Selections). Recursive
        Folder Selections itself gets pushed right (see
        _global_options_row_indents) to land above Expand To Selection
        rather than sitting flush after Dual Pane, which is why this
        group is noticeably wider than its four checkboxes' own text
        would otherwise need. Everything else that used to live in this
        row (List Directories/List Files/Sort Directories First, the two
        unnatural-scrolling/zoom checkboxes) still exists as real, live widgets --
        just parented here without being added to the visible row, so
        they stay valid primaries for _link_checkboxes/_link_spinboxes'
        Settings-tab copies (and for settings_ops.py's persistence) --
        the full set is reachable from the Settings tab's own Global
        Options section instead of cluttering this quick-access row."""
        group = QGroupBox("Quick Options")
        self.global_options_group = group
        outer = QVBoxLayout(group)

        # Not shown on the Main tab any more (the mode switch buttons above
        # the panes replace it -- see _build_main_tab_top_row), but still the
        # real, live setting: the Settings tab's "Compare folders" checkbox
        # is linked to it, and so are the mode buttons.
        self.dual_pane_cb = QCheckBox("Compare folders", group)
        self.dual_pane_cb.setToolTip(
            "Compare folders: show and compare both panes; off is Duplicate Finder mode."
        )
        self.dual_pane_cb.blockSignals(True)
        self.dual_pane_cb.setChecked(self._dual_pane_enabled)
        self.dual_pane_cb.blockSignals(False)
        self.dual_pane_cb.stateChanged.connect(self._on_dual_pane_changed)
        # Also disabled (via the whole group) while a listing runs -- see
        # TransferMixin._set_operation_controls_enabled -- and the app's
        # palette doesn't visibly grey a disabled checkbox on its own.
        self.dual_pane_cb.setStyleSheet(_DISABLED_CHECKBOX_STYLE)
        self.dual_pane_cb.hide()

        # Recursive Folder Selections isn't added to row1
        # yet -- it is constructed here (so their own signal wiring
        # happens in the usual place/order), but the actual
        # row1.addWidget calls for them are deferred to the end of this
        # method, once Synchronize Views/Symmetrical GUI exist for
        # _global_options_row_indents to measure against.
        self.recursive_folder_contents_cb = QCheckBox("Recursive Folder Selections")
        self.recursive_folder_contents_cb.setToolTip(
            "Recursive Folder Selections: compare, search and count folders by their full contents, even unexpanded."
        )
        self.recursive_folder_contents_cb.setChecked(True)
        self.recursive_folder_contents_cb.stateChanged.connect(self._on_recursive_folder_contents_changed)
        # Same reason as dual_pane_cb above.
        self.recursive_folder_contents_cb.setStyleSheet(_DISABLED_CHECKBOX_STYLE)

        # A copy of the Settings tab's "Comparison type" drop-down (kept in
        # step both ways; algorithm and chunk sizes stay in the Settings
        # tab). Sits at the end of row 1.
        self.main_comparison_type_combo = QComboBox()
        for type_id, label in COMPARISON_TYPE_ITEMS:
            self.main_comparison_type_combo.addItem(label, type_id)
        self.main_comparison_type_combo.setCurrentIndex(
            max(0, self.main_comparison_type_combo.findData(getattr(self, "_cmp_type", 0))))
        self.main_comparison_type_combo.setFixedHeight(self._refresh_button_size()[1])
        self.main_comparison_type_combo.setToolTip(
            "Comparison type: how a file is judged to match its counterpart (also in Settings)."
        )
        self.main_comparison_type_combo.activated.connect(self._on_main_comparison_type_activated)

        # Duplicate Finder and 1-pane mode: Quick Options is laid
        # out differently (_quick_options_outer below). Synchronize Views
        # and the comparison type drop-down stay as live widgets, just not
        # shown there (each has a copy in that layout).
        one_line = not self._dual_pane_enabled

        self.synchronize_views_cb = QCheckBox("Synchronize Views")
        self.synchronize_views_cb.setToolTip(
            "Synchronize Views: keep the two panes' scrolling, selection and expanded folders in step, "
            "and do file operations on the matching items in both; in the Duplicate Finder, the right pane "
            "follows the left one's selection."
        )
        if one_line:
            self.synchronize_views_cb.setParent(group)
            self.synchronize_views_cb.hide()
            self.main_comparison_type_combo.setParent(group)
            self.main_comparison_type_combo.hide()
        # (Compare Folders mode: Synchronize Views goes in row 1, after
        # Recursive Folder Selections -- see below -- and Expand To Selection
        # takes its place under Recursive Folder Selections in row 2.)
        self.synchronize_views_cb.stateChanged.connect(self._on_synchronize_views_changed)
        # Keeps both panes' Statistics-view Metric combos in step the
        # moment Synchronize Views is switched on (copies left's Metric
        # onto the right) -- see statistics_ops.TimelineOpsMixin._on_
        # synchronize_views_toggled_for_metric. A second, independent
        # connection to the same signal rather than folding this into
        # _on_synchronize_views_changed itself (defined in sync_views.py)
        # so this Metric-specific behavior lives entirely in
        # statistics_ops.py, next to _propagate_metric_to_other_pane
        # (the ongoing "whoever changes it last wins" half of the same
        # feature, for after this initial sync).
        self.synchronize_views_cb.stateChanged.connect(self._on_synchronize_views_toggled_for_metric)

        # Duplicate Finder mode has no real right-hand button groups to mirror, so
        # the layout is only symmetrical-ish there.
        self.symmetrical_buttons_cb = QCheckBox("Symmetrical (ish) GUI")
        self.symmetrical_buttons_cb.setToolTip(
            "Symmetrical (ish) GUI: mirror the right pane's button groups and titles around the center."
        )
        self.symmetrical_buttons_cb.blockSignals(True)
        self.symmetrical_buttons_cb.setChecked(self._symmetrical_buttons)
        self.symmetrical_buttons_cb.blockSignals(False)
        # Applies to both panes in both modes (the right pane's buttons are
        # hidden in Duplicate Finder mode, but its layout still mirrors).
        self.symmetrical_buttons_cb.setStyleSheet(_DISABLED_CHECKBOX_STYLE)
        self.symmetrical_buttons_cb.stateChanged.connect(self._on_symmetrical_buttons_changed)
        if not one_line:
            # Slots for copies of Settings tab controls: Binary sizes in row
            # 1 (after Recursive Folder Selections); Nice bins + Bin count
            # at the right end of row 2. Empty here: filled once the Settings
            # tab (the real controls) exists -- see
            # ComparisonCopyMixin._fill_quick_nice_bins.
            nice_bins_row1_slot = QHBoxLayout()
            nice_bins_row1_slot.setContentsMargins(0, 0, 0, 0)
            nice_bins_row2_slot = QHBoxLayout()
            nice_bins_row2_slot.setContentsMargins(0, 0, 0, 0)
            self._quick_nice_bins_slots = (nice_bins_row1_slot, nice_bins_row2_slot)
        else:
            self._quick_nice_bins_slots = None

        self.expand_matching_cb = QCheckBox("Expand To Selection")
        self.expand_matching_cb.setToolTip(
            "Expand To Selection: expand folders to reveal the items the Select buttons find."
        )
        self.expand_matching_cb.setChecked(True)
        self.expand_matching_cb.setEnabled(self.recursive_folder_contents_cb.isChecked())
        self.recursive_folder_contents_cb.toggled.connect(self.expand_matching_cb.setEnabled)
        self.expand_matching_cb.setStyleSheet(_DISABLED_CHECKBOX_STYLE)
        # Show all (Both Panes) is highlighted while this is off.
        self.recursive_folder_contents_cb.toggled.connect(lambda _checked=False: self._update_hide_controls())

        if one_line:
            # Filled in once the Settings tab exists (it needs a copy of one
            # of its checkboxes) -- see ComparisonCopyMixin.
            self._quick_options_outer = outer
        else:
            # A grid, so the columns line up across both rows:
            #   Synchronize Views     | Recursive Folder Selections | Binary sizes ... Comparison type
            #   Symmetrical (ish) GUI |    Expand To Selection      | ... Nice bins Bin count
            # Expand To Selection stays indented under Recursive Folder
            # Selections (its dependent), in a holder with a 20 px lead.
            # When Quick Options is short of room, each checkbox shrinks
            # and clips its own text, down to its check box -- never
            # drawn over by its neighbour (2026-12-19).
            # Symmetrical GUI off (2026-12-19): mirrored -- the columns in
            # reverse order and the last column's contents right to left
            # (see also ComparisonCopyMixin._fill_quick_nice_bins); each
            # widget, and the indent inside Expand To Selection's holder,
            # unchanged.
            expand_indent = 20
            box_min = 22  # about a check box and its margin
            for cb in (self.synchronize_views_cb, self.symmetrical_buttons_cb,
                       self.recursive_folder_contents_cb, self.expand_matching_cb):
                cb.setMinimumWidth(box_min)
            expand_holder = QWidget(group)
            expand_layout = QHBoxLayout(expand_holder)
            expand_layout.setContentsMargins(0, 0, 0, 0)
            expand_layout.setSpacing(0)
            expand_layout.addSpacing(expand_indent)
            expand_layout.addWidget(self.expand_matching_cb)
            expand_layout.addStretch(1)

            mirrored = not self._symmetrical_buttons
            self._quick_options_mirrored = mirrored
            row1_slot, row2_slot = self._quick_nice_bins_slots
            # Row 1's tail: the slot stretches up to the combo (no
            # trailing gap, so the Bin count spin box at row 2's end lines
            # up with the drop-down above).
            row1_tail = QHBoxLayout()
            row1_tail.setContentsMargins(0, 0, 0, 0)
            row1_tail.addLayout(row1_slot, 1)
            row1_tail.addWidget(self.main_comparison_type_combo)
            if mirrored:
                for layout in (row1_tail, row1_slot, row2_slot):
                    layout.setDirection(QBoxLayout.RightToLeft)

            grid = QGridLayout()
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setVerticalSpacing(outer.spacing() if outer.spacing() >= 0 else 6)
            columns = [
                (self.synchronize_views_cb, self.symmetrical_buttons_cb, 0),
                (self.recursive_folder_contents_cb, expand_holder, 0),
                (row1_tail, row2_slot, 1),
            ]
            if mirrored:
                columns.reverse()
            for col, (top, bottom, stretch) in enumerate(columns):
                for row_i, item in ((0, top), (1, bottom)):
                    if isinstance(item, QWidget):
                        grid.addWidget(item, row_i, col, Qt.AlignVCenter)
                    else:
                        grid.addLayout(item, row_i, col)
                grid.setColumnStretch(col, stretch)
            outer.addLayout(grid)

        # ---- Not shown on the Main tab, but still real/live -- see
        # this method's docstring. ----
        self.list_directories_cb = QCheckBox("List Directories", group)
        self.list_directories_cb.setChecked(True)
        # Lambda, not a direct connect: stateChanged fires with the new
        # Qt::CheckState int (0/1/2), which a direct connect silently
        # bound to update_listings' own initiating_pane parameter --
        # every other checkbox in the app instead routes through its
        # own dedicated _on_..._changed(state) handler built to receive
        # that int, but these three had nothing of the sort and passed
        # it straight through as if it were a DirectoryPane. That int
        # then reached _start_transfer_progress(pane=...) before
        # update_listings' own try/finally even began, so whatever went
        # wrong in there happened outside the block that guarantees the
        # tree's visibility gets restored -- explaining why the tree
        # stayed gone afterward no matter what else was clicked.
        # rescan_disk=False on all three below -- same reasoning as
        # apply_filter/add_file_type: these change what's shown of a
        # pane's contents, not the contents themselves, so there's a
        # snapshot already in memory that's just as valid after
        # flipping one of these as it was before.
        # Deferred via QTimer.singleShot(0, ...) for the same reason
        # apply_filter's own call is -- see there. These three fire
        # update_listings() straight from their own checkbox click,
        # same hazard as Apply/Clear Filter/the file-type dropdown.
        self.list_directories_cb.stateChanged.connect(
            lambda _state: QTimer.singleShot(0, lambda: self.update_listings(rescan_disk=False))
        )
        self.list_directories_cb.hide()

        self.list_files_cb = QCheckBox("List Files", group)
        self.list_files_cb.setChecked(True)
        self.list_files_cb.stateChanged.connect(
            lambda _state: QTimer.singleShot(0, lambda: self.update_listings(rescan_disk=False))
        )
        self.list_files_cb.hide()

        self.sort_directories_first_cb = QCheckBox("Sort Directories First", group)
        self.sort_directories_first_cb.setChecked(True)
        self.sort_directories_first_cb.stateChanged.connect(
            lambda _state: QTimer.singleShot(0, lambda: self.update_listings(rescan_disk=False))
        )
        self.sort_directories_first_cb.hide()

        # Unnatural scrolling: reverses mouse-wheel scroll direction
        # app-wide (see custom_widgets._UnnaturalScrollFilter). Same
        # "real, live, but only shown via its Settings-tab copy" pattern
        # as List Directories/List Files/Sort Directories First above --
        # no natural place for it in the Main tab's quick-access row.
        self.unnatural_scrolling_cb = QCheckBox("Unnatural scrolling", group)
        self.unnatural_scrolling_cb.setToolTip(
            "Unnatural scrolling: reverse the mouse wheel's scroll direction everywhere in the app."
        )
        self.unnatural_scrolling_cb.blockSignals(True)
        self.unnatural_scrolling_cb.setChecked(is_unnatural_scrolling_enabled())
        self.unnatural_scrolling_cb.blockSignals(False)
        self.unnatural_scrolling_cb.stateChanged.connect(self._on_unnatural_scrolling_changed)
        self.unnatural_scrolling_cb.hide()

        # Invert scrollwheel zoom direction: a Global Option (not
        # per-theme -- moved here from a Statistics View common control
        # at Ragnar's request) so it sits alongside Unnatural scrolling,
        # which it's meant to be combinable/independent with (see that
        # tooltip). Pushed onto both panes' TimelineWidgets by
        # _on_invert_statistics_zoom_changed below, same as any other
        # Statistics View setting that isn't captured on the widget
        # itself -- see _capture_ui_state/_restore_ui_state for how it
        # survives a rebuild.
        self.invert_statistics_zoom_cb = QCheckBox("Invert scrollwheel zoom direction", group)
        self.invert_statistics_zoom_cb.setToolTip(
            "Invert scrollwheel zoom direction: reverse which way the mouse wheel zooms the Statistics View."
        )
        self.invert_statistics_zoom_cb.stateChanged.connect(self._on_invert_statistics_zoom_changed)
        self.invert_statistics_zoom_cb.hide()

        # Save/Load Settings moved to the Settings tab (bottom, same
        # height as Cancel on the Main tab's status line) -- see
        # _build_settings_tab. Everything they need to save/load now
        # lives in that tab anyway (colors/theme, the common Statistics
        # View settings, the synced copies of these very checkboxes),
        # so that's a more natural home than Global Options.

        # Now that recursive_folder_contents_cb and expand_matching_cb both
        # exist, wire up the enable/disable relationship between them (the
        # latter only means anything while the former is on).
        self.expand_matching_cb.setEnabled(self.recursive_folder_contents_cb.isChecked())

        return group

    def clear_filter(self):
        """Clears the filter text and turns off Invert, then applies
        that. invert_filter_cb.stateChanged is connected straight to
        apply_filter (see _build_filter_frame), so setChecked(False)
        below already fires a full apply_filter() pass on its own
        whenever Invert was actually on -- blockSignals around it avoids
        scheduling that pass twice back to back (once from the signal,
        once from the explicit call just below). Both are deferred (see
        apply_filter's own docstring), so "twice" here would otherwise
        mean two separate queued update_listings() calls landing back
        to back on the next event-loop turn -- redundant, not unsafe by
        itself now that neither runs reentrant inside this click
        anymore, but still pointless work worth skipping."""
        self.file_filter_entry.clear()
        self.invert_filter_cb.blockSignals(True)
        self.invert_filter_cb.setChecked(False)
        self.invert_filter_cb.blockSignals(False)
        self.apply_filter()

    def apply_filter(self):
        # Deferred via QTimer.singleShot(0, ...) rather than called
        # directly: apply_filter is reached synchronously from real
        # button/checkbox click and combobox-selection events (Apply,
        # Clear Filter, Invert, the file-type dropdown, List Directories/
        # Files, Sort Directories First), and update_listings tears down
        # and rebuilds the tree -- including whatever item Qt's own
        # internal event-handling machinery still considers "current"
        # at that exact moment, several native frames up the same call
        # stack (QAbstractButton::clicked/QComboBox's own popup-close
        # handling, both themselves invoked from real
        # QApplicationPrivate::sendMouseEvent delivery). Rebuilding the
        # tree reentrant, still inside that delivery, was confirmed (via
        # a matching, independently-reported PySide/Qt crash with the
        # identical shape: QMetaObject::activate -> PySide::
        # SignalManager::callPythonMetaMethod -> a QTreeWidget rebuild,
        # landing several frames deeper inside Qt's own C++ -- not a
        # deep-recursion/stack-depth crash, a shallow one) to corrupt
        # something in that still-in-flight event handling and segfault,
        # regardless of how carefully the rebuild itself detaches/
        # reorders things beforehand -- the same class of hazard this
        # codebase already defers around elsewhere (see dnd_widgets.
        # DirDropTreeWidget.startDrag, and _schedule_selection_markers_
        # update). Scheduling this for the next event-loop turn instead
        # lets the click/selection event finish unwinding through Qt's
        # own machinery first, so the rebuild runs on a fresh stack with
        # nothing above it still expecting the old tree/items to exist.
        # rescan_disk=False: the filter text/Invert changing doesn't mean
        # either pane's on-disk contents did -- see update_listings'
        # own docstring. Reuses whatever snapshot is already in memory
        # from the last real disk read (initial open, Refresh, or a
        # transfer's post-op refresh) and just re-filters/re-diffs the
        # visible tree against it.
        self._note_filter_applied()
        QTimer.singleShot(0, lambda: self.update_listings(rescan_disk=False))

    def add_file_type(self, index):
        selected_type = self.file_type_dropdown.currentData()
        if not selected_type:
            return
        current = self.file_filter_entry.text().strip()
        if current:
            self.file_filter_entry.setText(f"{current} {FILTER_SEPARATOR} {selected_type}")
        else:
            self.file_filter_entry.setText(selected_type)
        self.file_type_dropdown.blockSignals(True)
        self.file_type_dropdown.setCurrentIndex(0)
        self.file_type_dropdown.blockSignals(False)
        # Deferred for the same reason apply_filter's own call is -- see
        # there. This one's reached from the file-type dropdown's own
        # currentIndexChanged, itself fired while Qt's combobox popup-
        # close/mouse-release handling for that same click is still
        # unwinding.
        self._note_filter_applied()
        QTimer.singleShot(0, lambda: self.update_listings(rescan_disk=False))

    # ------------------------------------------------------------ Listings

    def clear_pane_view(self, pane: DirectoryPane):
        """"Empty view": empty this pane's directory entry, file list, and
        embedded timeline entirely -- the same blank state a pane starts
        in before any folder's ever been opened. The other pane's own
        folder stays put; only its diff coloring resets to plain, the
        same as it would if this pane's directory had simply gone
        invalid (see update_listings).

        update_listings() alone only clears a pane's *tree* when its
        directory is actually valid (see update_listing's own
        tree.clear()) -- an invalid/empty directory on its own would
        leave the tree sitting on stale, now-orphaned items, so that
        part's done explicitly here. The snapshot/timeline reset
        update_listings() triggers via _refresh_pane_snapshot is enough
        on its own now that it unconditionally refreshes the timeline
        too."""
        self._unload_snapshot(pane)
        pane.entry.setText("")
        self._clear_hidden_if_root_changed(pane, None)
        if not self._any_folder_set():
            # That was the last folder: the Global File Filter goes with
            # it (text and Invert, same as its Clear button -- just
            # without its own apply_filter pass, since update_listings
            # right below re-lists anyway).
            self.file_filter_entry.clear()
            self.invert_filter_cb.blockSignals(True)
            self.invert_filter_cb.setChecked(False)
            self.invert_filter_cb.blockSignals(False)
            self._note_filter_applied()
        pane.tree.clear()
        self.update_listings(initiating_pane=pane)

    def select_directory(self, pane: DirectoryPane):
        start_dir = pane.entry.text()
        if is_snapshot_file_name(start_dir) or self._is_snapshot_path(start_dir):
            start_dir = os.path.dirname(getattr(pane, "snapshot_file", None) or start_dir)
        if not os.path.isdir(start_dir):
            start_dir = ""
        # A folder, or a folder snapshot file (.fss) -- see
        # SnapshotOpsMixin._choose_directory_or_snapshot.
        directory = self._choose_directory_or_snapshot(start_dir)
        if directory:
            self._navigate_pane(pane, directory)
