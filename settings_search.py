"""
SettingsSearchMixin: the search line at the top of the Settings tab, above
"Global Settings" and outside the scroll area.

While it holds text, only the groups (the blocks a section's FlowLayout
arranges) with a matching option are shown, under their section's title; a
section without any goes too. Whole groups are hidden, never single rows:
the rows sit in aligned grids and color tables. The options that matched are
marked with a translucent box (_MatchMarks), which touches no stylesheet.

What is searched: an option's text, its tooltip, a drop-down's entries, a
color table's rows and headers. Upper / lower case doesn't matter; with
several words all of them must be found in the same option, its group's
titles included. A match in a title alone shows the whole group (or
section). Nothing but visibility changes, so Save Settings and the rest work
the same during a search.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTableWidget, QWidget,
)

from custom_widgets import FlowLayout

_DELAY_MS = 200  # after the last key, before the groups are re-arranged
_OUTLINE_STRENGTH = 4.5  # a mark's outline is this much stronger than its fill


class _SearchEdit(QLineEdit):
    """Esc clears it."""

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self.text():
            self.clear()
            return
        super().keyPressEvent(event)


class _MatchMarks(QWidget):
    """Laid over the whole Settings page: a box around every match. Takes no
    clicks; the places are looked up when painting, so it follows any
    re-arrangement."""

    def __init__(self, page: QWidget, look):
        """`look()`: (color hex, opacity in %) to paint with."""
        super().__init__(page)
        self._look = look
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._targets = []  # (widget, table item or None)
        page.installEventFilter(self)
        self.hide()

    def set_targets(self, targets):
        self._targets = targets
        self.setVisible(bool(targets))
        if targets:
            self.setGeometry(self.parentWidget().rect())
            self.raise_()
            self.update()

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Resize, QEvent.LayoutRequest) and self._targets:
            self.setGeometry(self.parentWidget().rect())
            self.update()
        return False

    def paintEvent(self, event):
        page = self.parentWidget()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        color_hex, opacity = self._look()
        color = QColor(color_hex)
        color.setAlphaF(min(1.0, opacity / 100 * _OUTLINE_STRENGTH))
        painter.setPen(QPen(color, 1))
        color.setAlphaF(opacity / 100)
        painter.setBrush(color)
        for widget, item in self._targets:
            try:
                if not widget.isVisibleTo(page):
                    continue
                if item is not None:
                    view = widget.viewport()
                    rect = widget.visualItemRect(item).intersected(view.rect())
                    rect = QRect(view.mapTo(page, rect.topLeft()), rect.size())
                else:
                    size = widget.size()
                    if isinstance(widget, QLabel) or (isinstance(widget, QAbstractButton)
                                                      and not isinstance(widget, QPushButton)):
                        # Not the empty rest of a stretched label's row.
                        size.setWidth(min(size.width(), widget.sizeHint().width()))
                    rect = QRect(widget.mapTo(page, widget.rect().topLeft()), size)
            except RuntimeError:
                continue  # deleted since
            if rect.isValid():
                painter.drawRoundedRect(rect.adjusted(-2, -1, 2, 1), 3, 3)


def _flow_blocks(layout) -> list:
    """The widgets of every FlowLayout in `layout` (and in the layouts
    inside it, but not inside its widgets)."""
    blocks = []
    for i in range(layout.count()):
        item = layout.itemAt(i)
        if item.layout() is not None:
            blocks += _flow_blocks(item.layout())
        elif item.widget() is not None and isinstance(layout, FlowLayout):
            blocks.append(item.widget())
    return blocks


def _option_texts(block: QWidget):
    """(widget, table item or None, text) of everything in `block` that can
    be searched."""
    for w in block.findChildren(QWidget):
        parts = [w.toolTip()]
        if isinstance(w, QTableWidget):
            for row in range(w.rowCount()):
                for col in range(w.columnCount()):
                    item = w.item(row, col)
                    if item is not None and item.text():
                        yield w, item, f"{item.text()} {item.toolTip()}"
            headers = (w.horizontalHeaderItem(c) for c in range(w.columnCount()))
            parts += [h.text() for h in headers if h is not None]
        elif isinstance(w, QComboBox):
            parts += [w.itemText(i) for i in range(w.count())]
        elif isinstance(w, QAbstractButton):
            parts.append(w.text().replace("&&", "\0").replace("&", "").replace("\0", "&"))
        elif isinstance(w, QLabel):
            parts.append(w.text())
        text = " ".join(p for p in parts if p)
        if text:
            yield w, None, text


class SettingsSearchMixin:
    def _build_settings_search_row(self) -> QWidget:
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(9, 6, 9, 0)
        lay.addWidget(QLabel("Search settings:"))
        self.settings_search_edit = edit = _SearchEdit(getattr(self, "_settings_search_text", ""))
        edit.setToolTip("Search settings: show only the groups with a setting that matches.")
        edit.setMaximumWidth(edit.fontMetrics().averageCharWidth() * 50)
        lay.addWidget(edit, 1)
        self.settings_search_clear = clear = QPushButton("Clear")
        clear.setToolTip("Clear: empty the search field and show every setting again.")
        clear.clicked.connect(edit.clear)
        lay.addWidget(clear)
        self.settings_search_info = QLabel("")
        lay.addSpacing(8)
        lay.addWidget(self.settings_search_info)
        lay.addStretch(1)
        timer = QTimer(edit)
        timer.setSingleShot(True)
        timer.setInterval(_DELAY_MS)
        timer.timeout.connect(self._apply_settings_search)

        def changed(text):
            clear.setEnabled(bool(text))
            if text.strip():
                timer.start()
            else:
                timer.stop()
                self._apply_settings_search()
        clear.setEnabled(bool(edit.text()))
        edit.textChanged.connect(changed)
        edit.returnPressed.connect(self._apply_settings_search)
        return row

    def _init_settings_search(self, page: QWidget):
        """The page is complete: a search that was on when the window was
        rebuilt (a theme change, ...) goes on."""
        self._settings_match_marks = _MatchMarks(
            page, lambda: (self._search_highlight_color, self._search_highlight_opacity))
        if self.settings_search_edit.text().strip():
            self._apply_settings_search(rebuilt=True)

    def _apply_settings_search(self, rebuilt: bool = False):
        text = self.settings_search_edit.text()
        words = text.casefold().split()
        before = getattr(self, "_settings_search_text", "").split()
        self._settings_search_text = text
        bar = self._settings_scroll.verticalScrollBar()
        if words and not before:
            self._settings_search_scroll = bar.value()
        if before and not words and not rebuilt:
            # Laying every group out again takes a moment (searching doesn't).
            self._show_layout_busy(paint_now=True)
        page = self._settings_page
        targets, shown_blocks = [], 0
        # The layouts rest until every group is shown or hidden: Qt re-arranges
        # at each single change otherwise, a search for the best arrangement
        # every time (clearing took 3 s). Now each section is arranged once,
        # and for "everything" the arrangement it had before is still known.
        layouts = [page.layout()] + [layout for _title, container, group in self._settings_sections
                                     for layout in (container.layout(), group.layout())]
        page.setUpdatesEnabled(False)
        for layout in layouts:
            layout.setEnabled(False)
        try:
            for title, container, group in self._settings_sections:
                whole = all(w in title.casefold() for w in words)
                shown_here = 0
                for block in _flow_blocks(group.layout()):
                    matches = [] if whole else self._settings_block_matches(block, words)
                    show = whole or bool(matches)
                    block.setVisible(show)
                    shown_here += show
                    targets += matches
                container.setVisible(shown_here > 0)
                # The first section shown starts at the top: no empty band
                # above its title (only Global Settings has none itself).
                margins = container.layout().contentsMargins()
                band = container.property("dircomp_band")
                if band is None:
                    band = margins.top()
                    container.setProperty("dircomp_band", band)
                margins.setTop(0 if words and not shown_blocks else band)
                container.layout().setContentsMargins(margins)
                shown_blocks += shown_here
        finally:
            for layout in reversed(layouts):  # the innermost first
                layout.setEnabled(True)
                layout.invalidate()
            page.layout().activate()
            page.setUpdatesEnabled(True)
        self._settings_match_marks.set_targets(targets if words else [])
        self.settings_search_info.setText(
            "" if not words else "No matching settings" if not shown_blocks
            else f"{shown_blocks} group{'s' if shown_blocks != 1 else ''}")
        if rebuilt:
            return  # the rebuild restores the scroll position itself
        if words:
            bar.setValue(0)
        elif before:
            # Back to where it was before the search, once everything is
            # laid out again.
            pos = getattr(self, "_settings_search_scroll", 0)
            QTimer.singleShot(0, bar, lambda: bar.setValue(pos))

    def _on_search_highlight_color_changed(self, hex_color: str):
        """Misc Colors -> "Settings search highlight"."""
        self._search_highlight_color = hex_color
        self._settings_match_marks.update()

    def _on_search_highlight_opacity_changed(self, value: int):
        """Misc Colors -> "Search highlight opacity"."""
        self._search_highlight_opacity = int(value)
        marks = getattr(self, "_settings_match_marks", None)
        if marks is not None:
            marks.update()

    @staticmethod
    def _settings_block_matches(block, words) -> list:
        """The (widget, table item) pairs in `block` that match."""
        titles = " ".join(label.text() for label in block.findChildren(QLabel)
                          if label.property("dircomp_settings_title")).casefold()
        matches = []
        for widget, item, text in _option_texts(block):
            text = text.casefold()
            if any(w in text for w in words) and all(w in text or w in titles for w in words):
                matches.append((widget, item))
        return matches
