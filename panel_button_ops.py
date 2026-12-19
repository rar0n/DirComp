"""Panel buttons (Settings tab -> "Panel buttons" -> General, 2026-12-19):
font size of the Main tab's button panel -- the Select, File Op, Clipboard
and Both Panes groups -- and "Compact buttons".

- Font size: the buttons' point size; their size follows it. At the
  default (the app font's size) every button is exactly as big as before.
- Compact buttons: no padding above or below the text, and one narrower
  width for all of them that still fits the longest label. Relative Paste
  and Paste Folders are the exceptions, as always: their own width.
Both per theme, like the other font sizes.
"""

from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import QApplication, QPushButton

from custom_widgets import fitting_button_text

# Labels the normal (non-compact) width is sized for -- the Select group's,
# as _uniform_button_size always was.
_NORMAL_WIDTH_LABELS = ("Diff Folders", "Select All", "Item Parent", "All Parents", "Item Childs", "All Childs")


class PanelButtonsMixin:
    def _init_panel_button_state(self):
        if not hasattr(self, "_panel_button_font_pt"):
            self._panel_button_font_pt = self._default_panel_button_font_pt()
            self._compact_panel_buttons = False

    @staticmethod
    def _default_panel_button_font_pt() -> int:
        size = QApplication.font().pointSize()
        return size if size > 0 else 10

    def _panel_button_font(self) -> QFont:
        font = QFont(self.font())
        font.setPointSize(int(self._panel_button_font_pt))
        return font

    def _panel_text_margin(self) -> int:
        """Room a label needs besides its own width (bevel border, padding,
        a little spare) -- for fitting_button_text's choice of long or
        short label on the panel buttons."""
        return 10 if self._compact_panel_buttons else 16

    def _panel_groups(self):
        groups = []
        panes = (self.left,) if not self._dual_pane_enabled else (self.left, self.right)
        for pane in panes:
            for attr in ("select_group", "file_op_group", "clipboard_group"):
                group = getattr(pane, attr, None)
                if group is not None:
                    groups.append(group)
        if getattr(self, "both_panes_group", None) is not None:
            groups.append(self.both_panes_group)
        return groups

    def _panel_buttons(self):
        """(uniform, own_width): the panel's buttons sharing one size, and
        the ones with a width of their own (Relative Paste, Paste Folders)."""
        own = set()
        for pane in (self.left, self.right):
            for key in ("relative_paste", "paste_folders"):
                btn = getattr(pane, "_clipboard_buttons", {}).get(key)
                if btn is not None:
                    own.add(btn)
        uniform, own_width = [], []
        for group in self._panel_groups():
            for btn in group.findChildren(QPushButton):
                (own_width if btn in own else uniform).append(btn)
        return uniform, own_width

    def _panel_button_size(self, buttons=()) -> tuple:
        """(width, height) of the panel's uniform buttons for the current
        font size and Compact setting. Normal: the old formula in the
        panel font (identical at the default size). Compact: the text's
        own height plus the bevel border, and the widest label in use plus
        an icon if it has one (a label with a shorter form counts with
        that, see `_short_texts`)."""
        fm = QFontMetrics(self._panel_button_font())
        if not self._compact_panel_buttons:
            longest = max(fm.horizontalAdvance(s) for s in _NORMAL_WIDTH_LABELS)
            return longest + 14 + fm.averageCharWidth(), fm.height() + 10
        need = 0
        for btn in buttons:
            texts = getattr(btn, "_short_texts", None) or (btn.text(),)
            width = max(fm.horizontalAdvance(t) for t in texts)
            if not btn.icon().isNull():
                width += btn.iconSize().width() + 4
            need = max(need, width)
        return need + 12, fm.height() + 4

    def _apply_panel_buttons(self, relayout: bool = False):
        """Font, Compact padding and size of every panel button; with
        `relayout`, the groups are re-measured and re-arranged too (a
        setting changed on a live Main tab)."""
        uniform, own_width = self._panel_buttons()
        if not uniform:
            return
        font = self._panel_button_font()
        compact = "true" if self._compact_panel_buttons else "false"
        for btn in uniform + own_width:
            btn.setFont(font)
            if btn.property("compact") != compact:
                btn.setProperty("compact", compact)
                btn.style().unpolish(btn)
                btn.style().polish(btn)
        width, height = self._panel_button_size(uniform)
        self._panel_button_dims = (width, height)
        for btn in uniform:
            btn.setFixedSize(width, height)
        for btn in own_width:
            btn.setMinimumWidth(0)
            btn.setMaximumWidth(16777215)
            btn.setFixedHeight(height)
            btn.adjustSize()
            btn.setFixedWidth(btn.sizeHint().width())
        # Labels with a long and a short form pick again for the new width.
        margin = self._panel_text_margin()
        for attr, texts in (("sync_button", ("2-way Sync", "Sync")),
                            ("unhide_all_button", ("Unhide both", "Unhide"))):
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.setText(fitting_button_text(btn, width, *texts, margin=margin))
        for pane in (self.left, self.right):
            btn = getattr(pane, "hide_unsel_button", None)
            if btn is not None:
                btn._hide_state = None  # forces _update_hide_button to redo it
                self._update_hide_button(pane)
        self._update_link_button()
        if relayout:
            for pane in (self.left, self.right):
                cache = getattr(pane, "_cluster_size_cache", None)
                if cache is not None:
                    cache.clear()
                pane._cluster_arrangement_cache = {}
            self._update_responsive_layout(force=True)
            row = getattr(self, "_cluster_row_layout", None)
            if row is not None:
                row.invalidate()

    # ----------------------------------------------------- Settings tab

    def _on_panel_button_font_size_changed(self, value):
        if int(value) == self._panel_button_font_pt:
            return
        self._panel_button_font_pt = int(value)
        self._apply_panel_buttons(relayout=True)

    def _on_compact_panel_buttons_changed(self, checked):
        if bool(checked) == self._compact_panel_buttons:
            return
        self._compact_panel_buttons = bool(checked)
        self._apply_panel_buttons(relayout=True)
