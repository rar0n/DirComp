"""GUI Accessibility (Settings tab -> Global Settings -> GUI Accessibility,
2026-12-19): every font and control size setting in one place.

- General: the GUI font size (the application's normal font -- the Settings
  tab's too, and everything not set separately below), the Level 1 and
  Level 2 title sizes (Level 2 also sizes the Main tab's titles; Level 3
  titles are the normal font, bold), and the overview count font size.
- File List View: its font size and the diff totals' (Missing, Matching,
  Smaller, ... under each list).
- Statistics View: its font size.
- Panel buttons: font size and Compact buttons (PanelButtonsMixin).
- Other buttons: the same two for every other button.

A size that starts out equal to the GUI font size follows it until it is
set to something else. All per theme. The GUI font, title sizes and other
buttons settings rebuild the window (on slider release), with the progress
bar showing how far it has got; the others apply in place.
"""

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QGridLayout, QGroupBox, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from custom_widgets import SliderSpinBox, SpinSlider

DEFAULT_L1_TITLE_PT = 18
DEFAULT_L2_TITLE_PT = 12
DEFAULT_OVERVIEW_PT = 12

# The system's own font size, before any GUI font size is applied (main()).
_system_font_pt = None
# The saved theme's values, read before the window is built (main()).
_startup_values = {}

# Settings whose change rebuilds the window: the rebuilt widgets already
# show the new value, so a rebuild never writes the old one back.
GUI_REBUILD_KEYS = frozenset({
    "gui_font_size", "l1_title_size", "title_font_size", "other_button_font_size", "compact_other_buttons",
})
# Sizes that follow the GUI font size while equal to it.
_FOLLOWING_SPINS = ("flv_font_size_spin", "diff_counts_font_size_spin", "panel_button_font_size_spin",
                    "other_button_font_size_spin")


def system_font_pt() -> int:
    if _system_font_pt:
        return _system_font_pt
    size = QApplication.font().pointSize()
    return size if size > 0 else 10


def apply_startup_font(app, values: dict):
    """Called in main() before anything is drawn: remembers the system font
    size, and sets the application font to the saved GUI font size."""
    global _system_font_pt, _startup_values
    size = app.font().pointSize()
    _system_font_pt = size if size > 0 else 10
    _startup_values = dict(values or {})
    try:
        wanted = int(_startup_values.get("gui_font_size", _system_font_pt))
    except (TypeError, ValueError):
        wanted = _system_font_pt
    if wanted != _system_font_pt and wanted > 0:
        font = QFont(app.font())
        font.setPointSize(wanted)
        app.setFont(font)


def _startup_int(name: str, default: int) -> int:
    try:
        return int(_startup_values.get(name, default))
    except (TypeError, ValueError):
        return default


class GuiAccessMixin:
    def _init_gui_access_state(self):
        if hasattr(self, "_gui_font_pt"):
            return
        gui = _startup_int("gui_font_size", system_font_pt())
        self._gui_font_pt = gui
        self._l1_title_pt = _startup_int("l1_title_size", DEFAULT_L1_TITLE_PT)
        self._title_font_pt = _startup_int("title_font_size", DEFAULT_L2_TITLE_PT)
        self._overview_font_pt = _startup_int("overview_font_size", DEFAULT_OVERVIEW_PT)
        self._diff_counts_font_pt = _startup_int("diff_counts_font_size", gui)
        self._other_button_font_pt = _startup_int("other_button_font_size", gui)
        self._compact_other_buttons = bool(_startup_values.get("compact_other_buttons", False))

    def _gui_access_defaults(self) -> dict:
        """The built-in defaults of the GUI Accessibility settings (Reload
        Defaults) -- the first build may already be at saved sizes."""
        sys_pt = system_font_pt()
        return {
            "gui_font_size": sys_pt, "l1_title_size": DEFAULT_L1_TITLE_PT,
            "title_font_size": DEFAULT_L2_TITLE_PT, "overview_font_size": DEFAULT_OVERVIEW_PT,
            "flv_font_size": sys_pt, "diff_counts_font_size": sys_pt,
            "panel_button_font_size": sys_pt, "compact_panel_buttons": False,
            "other_button_font_size": sys_pt, "compact_other_buttons": False,
        }

    # ------------------------------------------------------------ titles

    @staticmethod
    def _title_style(pt: int) -> str:
        return f"font-size: {int(pt)}pt; font-weight: bold;"

    def _title_level_pt(self, level: int) -> int:
        if level == 1:
            return self._l1_title_pt
        if level == 2:
            return self._title_font_pt
        return self._gui_font_pt

    # ------------------------------------------------------- other buttons

    def _other_button_font(self) -> QFont:
        font = QFont(self.font())
        font.setPointSize(int(self._other_button_font_pt))
        return font

    def _other_button_metrics(self):
        """(font metrics, compact) the app's own button sizes are worked out
        with (_uniform_button_size and its siblings)."""
        return QFontMetrics(self._other_button_font()), self._compact_other_buttons

    def _clear_button_size_caches(self):
        for attr in ("_uniform_button_dims", "_view_button_w", "_refresh_button_dims",
                     "_stats_across_button_dims_copy", "_stats_across_button_dims_move"):
            if hasattr(self, attr):
                delattr(self, attr)

    def _apply_other_buttons(self):
        """Font (and Compact padding) of every button outside the panel
        area. A button built with a font of its own size (the ^ and +/-
        buttons) keeps its difference from the normal size."""
        tabs = getattr(self, "tabs", None)
        if tabs is None:
            return
        skip = set()
        for group in self._panel_groups() + self._panel_area_groups():
            skip.update(group.findChildren(QPushButton))
        base = int(self._other_button_font_pt)
        app_pt = QApplication.font().pointSize()
        compact = "true" if self._compact_other_buttons else "false"
        for btn in tabs.findChildren(QPushButton):
            if btn in skip:
                continue
            if not hasattr(btn, "_other_font_delta"):
                pt = btn.font().pointSize()
                btn._other_font_delta = (pt - app_pt) if pt > 0 and app_pt > 0 else 0
            wanted = base + btn._other_font_delta
            if wanted > 0 and btn.font().pointSize() != wanted:
                font = QFont(btn.font())
                font.setPointSize(wanted)
                btn.setFont(font)
            if btn.property("compact") != compact and (compact == "true" or btn.property("compact")):
                btn.setProperty("compact", compact)
                btn.style().unpolish(btn)
                btn.style().polish(btn)

    # ----------------------------------------------------------- rebuild

    def _schedule_gui_rebuild(self):
        """A rebuild of the window, once control is back in the event loop
        (the slider that asked for it is part of what gets rebuilt)."""
        if getattr(self, "_gui_rebuild_scheduled", False) or getattr(self, "tabs", None) is None:
            return
        self._gui_rebuild_scheduled = True
        QTimer.singleShot(0, self._run_gui_rebuild)

    def _run_gui_rebuild(self):
        # Not if another rebuild has run since (it was built with the new
        # sizes already -- see _rebuild_ui).
        if not getattr(self, "_gui_rebuild_scheduled", False):
            return
        self._gui_rebuild_scheduled = False
        self._rebuild_ui()

    def _app_font_needs_change(self) -> bool:
        return QApplication.font().pointSize() != int(self._gui_font_pt)

    def _apply_app_font(self):
        font = QFont(QApplication.font())
        font.setPointSize(int(self._gui_font_pt))
        QApplication.setFont(font)

    def _preload_gui_access(self, values: dict) -> bool:
        """Takes a set's rebuild-affecting values straight into the state,
        ahead of the widgets (theme switch, Load Settings, Reload Defaults),
        so the window is rebuilt once with all of them. True if any
        changed."""
        changed = False
        for key, attr, kind in (("gui_font_size", "_gui_font_pt", int), ("l1_title_size", "_l1_title_pt", int),
                                ("title_font_size", "_title_font_pt", int),
                                ("other_button_font_size", "_other_button_font_pt", int),
                                ("compact_other_buttons", "_compact_other_buttons", bool)):
            if key not in values:
                continue
            try:
                value = kind(values[key])
            except (TypeError, ValueError):
                continue
            if getattr(self, attr, None) != value:
                setattr(self, attr, value)
                changed = True
        return changed

    # ------------------------------------------------------- the handlers

    def _on_gui_font_size_changed(self, value):
        value = int(value)
        if value == self._gui_font_pt:
            return
        old = self._gui_font_pt
        self._gui_font_pt = value
        # Sizes still equal to the GUI font size follow it.
        for attr in _FOLLOWING_SPINS:
            spin = getattr(self, attr, None)
            if spin is not None and spin.value() == old:
                spin.setValue(value)
        self._schedule_gui_rebuild()

    def _on_l1_title_size_changed(self, value):
        if int(value) == self._l1_title_pt:
            return
        self._l1_title_pt = int(value)
        self._schedule_gui_rebuild()

    def _on_other_button_font_size_changed(self, value):
        if int(value) == self._other_button_font_pt:
            return
        self._other_button_font_pt = int(value)
        self._schedule_gui_rebuild()

    def _on_compact_other_buttons_changed(self, checked):
        if bool(checked) == self._compact_other_buttons:
            return
        self._compact_other_buttons = bool(checked)
        self._schedule_gui_rebuild()

    def _on_diff_counts_font_size_changed(self, value):
        self._diff_counts_font_pt = int(value)
        self._apply_title_style()

    # ------------------------------------------------------ Settings tab

    def _build_gui_accessibility_group(self) -> QGroupBox:
        """Global Settings -> "GUI Accessibility" (Level 2): Level 3 blocks
        General, File List View, Statistics View, Panel buttons and Other
        buttons. The spin boxes keep the names (and saved keys) they had
        in their old places."""
        group = QGroupBox("")
        outer = QVBoxLayout(group)
        labels = []

        def size_spin(attr, value, lo, hi, handler, tip):
            spin = SliderSpinBox()
            spin.setRange(lo, hi)
            spin.setValue(int(value))
            spin.setToolTip(tip)
            spin.valueChanged.connect(handler)
            setattr(self, attr, spin)
            return spin

        def block(title, rows, checkbox=None):
            body = QWidget()
            body_layout = QVBoxLayout(body)
            body_layout.setContentsMargins(0, 0, 0, 0)
            grid = QGridLayout()
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setColumnStretch(3, 1)
            for row, (text, spin) in enumerate(rows):
                label = QLabel(text)
                label.setToolTip(spin.toolTip())
                labels.append(label)
                grid.addWidget(label, row, 0)
                grid.addWidget(spin, row, 1)
                grid.addWidget(SpinSlider(spin, live=False), row, 2)
            body_layout.addLayout(grid)
            if checkbox is not None:
                body_layout.addWidget(checkbox)
            body_layout.addStretch(1)
            return self._settings_subsubsection(title, body)

        def compact_box(attr, checked, handler, tip):
            cb = QCheckBox("Compact buttons")
            cb.setChecked(checked)
            cb.setToolTip(tip)
            cb.toggled.connect(handler)
            setattr(self, attr, cb)
            return cb

        general = block("General", [
            ("GUI font size:", size_spin(
                "gui_font_size_spin", self._gui_font_pt, 6, 32, self._on_gui_font_size_changed,
                "GUI font size: the normal text size of the whole program, this tab included, "
                "wherever no size of its own is set.")),
            ("Level 1 title font size:", size_spin(
                "l1_title_size_spin", self._l1_title_pt, 6, 40, self._on_l1_title_size_changed,
                "Level 1 title font size: the size of this tab's section titles (such as Global Settings).")),
            ("Level 2 title font size:", size_spin(
                "title_font_size_spin", self._title_font_pt, 6, 32, self._on_title_font_size_changed,
                "Level 2 title font size: the size of this tab's block titles and of the Main tab's "
                "File List View and Statistics View titles.")),
            ("Overview count font size:", size_spin(
                "overview_font_size_spin", self._overview_font_pt, 6, 32, self._on_overview_font_size_changed,
                "Overview count font size: the size of the overview counts above each File List View "
                "and in the Statistics View titles.")),
        ])
        flv = block("File List View", [
            ("Font size:", size_spin(
                "flv_font_size_spin", self._default_flv_font_pt(), 6, 32, self._on_flv_font_size_changed,
                "File List View font size: the text size of both file lists.")),
            ("Diff totals font size:", size_spin(
                "diff_counts_font_size_spin", self._diff_counts_font_pt, 6, 32,
                self._on_diff_counts_font_size_changed,
                "Diff totals font size: the size of the Missing, Matching, Smaller, ... totals under "
                "each File List View.")),
        ])
        # The trees were built before this spin box existed, at the
        # application's own size -- bring them to whatever it holds now.
        # Again whenever the Main tab is rebuilt alone (new trees).
        self._wire_to_main_tab(lambda: self._apply_flv_font(self.flv_font_size_spin.value()))

        from statistics_widget import DEFAULT_LABEL_FONT_PT
        sv = block("Statistics View", [
            ("Font size:", size_spin(
                "common_font_size_spin", DEFAULT_LABEL_FONT_PT, 6, 24, self._on_common_font_size_changed,
                "Statistics View font size: the text size of both panes' Statistics Views.")),
        ])
        panel = block("Panel buttons", [
            ("Font size:", size_spin(
                "panel_button_font_size_spin", self._panel_button_font_pt, 6, 32,
                self._on_panel_button_font_size_changed,
                "Panel buttons font size: the size of the Select, File Op, Clipboard and Both Panes "
                "buttons and the groups beside them; the buttons' size follows it.")),
        ], compact_box("compact_panel_buttons_cb", self._compact_panel_buttons,
                       self._on_compact_panel_buttons_changed,
                       "Compact panel buttons: no padding above or below the panel buttons' text, and "
                       "narrower buttons that still fit their labels."))
        other = block("Other buttons", [
            ("Font size:", size_spin(
                "other_button_font_size_spin", self._other_button_font_pt, 6, 32,
                self._on_other_button_font_size_changed,
                "Other buttons font size: the size of every button outside the button panel; "
                "their size follows it.")),
        ], compact_box("compact_other_buttons_cb", self._compact_other_buttons,
                       self._on_compact_other_buttons_changed,
                       "Compact other buttons: no padding above or below the text of the buttons "
                       "outside the button panel, and narrower buttons that still fit their labels."))
        # Two columns: General and File List View at the left (6 rows), the
        # Statistics View and the buttons at the right. A column's labels
        # share one width, so its spin boxes and sliders line up.
        for column_labels in (labels[:6], labels[6:]):
            label_w = max(label.sizeHint().width() for label in column_labels)
            for label in column_labels:
                label.setMinimumWidth(label_w)
        columns = QGridLayout()
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setHorizontalSpacing(24)
        for col, blocks in enumerate(((general, flv), (sv, panel, other))):
            column = QVBoxLayout()
            column.setContentsMargins(0, 0, 0, 0)
            for index, blk in enumerate(blocks):
                if index == 0:
                    # The top titles sit level with the block's top edge.
                    blk.layout().setContentsMargins(0, 0, 0, 0)
                column.addWidget(blk)
            column.addStretch(1)
            columns.addLayout(column, 0, col)
            columns.setColumnStretch(col, 1)
        outer.addLayout(columns)
        return group
