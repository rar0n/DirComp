"""
Small custom Qt widgets shared by both panes: a QLineEdit that accepts a
directory dropped on it (from a file manager), and the QTreeWidget used
for each pane's listing -- native Qt drag-and-drop (no external dnd
library needed), a name column that resizes to fill leftover space, and a
GNOME/Nemo/Nautilus/Dolphin-compatible drag source (see
"x-special/gnome-copied-files" in constants.py).
"""

import math
import os

from PySide6.QtCore import Qt, QEvent, QUrl, Signal, QMimeData, QRect, QPoint, QPointF
from PySide6.QtGui import (
    QBrush, QColor, QCursor, QDrag, QFontMetricsF, QPainter, QPalette, QPolygonF, QRegion,
)
from PySide6.QtCore import QItemSelection, QItemSelectionModel, QPersistentModelIndex, QTimer
from PySide6.QtWidgets import (
    QComboBox, QLineEdit, QTreeWidget, QTreeWidgetItem, QAbstractItemView, QStyle, QStyleOptionViewItem,
)

# Sticky scroll modes (Settings tab -> Treeview -> Sticky scroll):
# pin the outermost folder levels (from the root down), or only the innermost
# ones -- the levels closest to where you are, "rolling" deeper as you go.
STICKY_OUTERMOST = 0
STICKY_INNERMOST = 1

# Collapsed markers (Settings tab -> Indentation Line -> Collapsed markers):
# the shape drawn into the indentation line next to a folder whose contents
# are hidden, in place of the middle of that line on the folder's row.
MARKER_GAP = 0      # a gap in the line
MARKER_ZIGZAG = 1   # a short zig-zag joining the line above and below
MARKER_SINE = 2     # a short vertical sine wave joining it the same way
MARKER_SLASH = 3    # the line runs on, ends in a short slash, then a gap
MARKER_DOUBLE_TICK = 4  # two short parallel strokes across the line ("broken axis")
MARKER_DOTTED = 5   # the line goes dotted
MARKER_CAPACITOR = 6  # a capacitor symbol: two plates across the line, a gap between
# Stands in for the folder owning the top level's indentation line (the
# outermost one, at the left edge), which has no row of its own.
TOP_LEVEL = object()
# Part of the row height the marker takes, centered on the row.
_MARKER_BAND = 0.6


def _paint_collapsed_marker(painter, color, line_w, style, xt, yt, xb, yb, amplitude, unit=16.0):
    """The marker from (xt, yt) (where the line above it ends) to (xb, yb)
    (where the line below it starts). A gap draws nothing; a zig-zag or sine
    wave swings `amplitude` px either side of the straight path between the
    two ends, in the line's own color and thickness, so it joins the line
    without a step.

    `unit` is the Treeview font's line height (px): the capacitor's
    plate gap, the dot spacing and the double tick's spacing are sized from
    it, so every marker grows with the font size (the caller sizes
    `amplitude` from it too)."""
    if style == MARKER_GAP:
        return
    from PySide6.QtGui import QPainterPath, QPen
    path = QPainterPath(QPointF(xt, yt))
    length = yb - yt
    if style == MARKER_DOTTED:
        # Dots of the line's thickness along the path, a dot and a gap.
        dot = max(1.0, float(line_w), unit * 0.08)
        spacing = max(dot * 2 + 1, unit * 0.2)
        count = max(2, int(length / spacing))
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        for i in range(count + 1):
            f = i / count
            cx = xt + (xb - xt) * f
            cy = yt + length * f
            painter.drawEllipse(QPointF(cx, cy), dot / 2.0 + 0.3, dot / 2.0 + 0.3)
        painter.restore()
        return
    if style == MARKER_CAPACITOR:
        # The line runs into a plate across it, a gap, a second plate, and
        # carries on from there -- the circuit-diagram capacitor.
        gap = max(float(line_w) * 2 + 3.0, unit * 0.45)
        gap = min(gap, length * 0.7)
        mid_x, mid_y = (xt + xb) / 2.0, yt + length / 2.0
        y_a, y_b = mid_y - gap / 2.0, mid_y + gap / 2.0
        path.lineTo(QPointF(xt + (xb - xt) * ((y_a - yt) / length if length else 0.5), y_a))
        path.moveTo(QPointF(mid_x - amplitude, y_a))
        path.lineTo(QPointF(mid_x + amplitude, y_a))
        path.moveTo(QPointF(mid_x - amplitude, y_b))
        path.lineTo(QPointF(mid_x + amplitude, y_b))
        path.moveTo(QPointF(xt + (xb - xt) * ((y_b - yt) / length if length else 0.5), y_b))
        path.lineTo(QPointF(xb, yb))
    elif style == MARKER_DOUBLE_TICK:
        # The line runs through unbroken, with two short parallel slanted
        # strokes across its middle.
        path.lineTo(QPointF(xb, yb))
        rise = amplitude * 0.6
        gap = max(float(line_w) + 2.0, unit * 0.2)
        mid_x, mid_y = (xt + xb) / 2.0, yt + length / 2.0
        for dy in (-gap / 2.0, gap / 2.0):
            path.moveTo(QPointF(mid_x - amplitude, mid_y + dy + rise))
            path.lineTo(QPointF(mid_x + amplitude, mid_y + dy - rise))
    elif style == MARKER_SLASH:
        # The line carries on a little way, then ends in a short slash
        # across it (like a sans-serif stroke end); the rest is a gap.
        end_y = yt + length * 0.4
        end_x = xt + (xb - xt) * 0.4
        path.lineTo(QPointF(end_x, end_y))
        rise = amplitude * 0.6
        path.moveTo(QPointF(end_x - amplitude, end_y + rise))
        path.lineTo(QPointF(end_x + amplitude, end_y - rise))
    elif style == MARKER_ZIGZAG:
        steps = 4
        for i in range(1, steps + 1):
            f = i / steps
            side = 0 if i == steps else (amplitude if i % 2 else -amplitude)
            path.lineTo(QPointF(xt + (xb - xt) * f + side, yt + length * f))
    else:
        # One full wavelength over the marker's length.
        steps = 24
        for i in range(1, steps + 1):
            f = i / steps
            path.lineTo(QPointF(xt + (xb - xt) * f + amplitude * math.sin(f * 2.0 * math.pi),
                                yt + length * f))
    pen = QPen(color)
    pen.setWidthF(max(1.0, float(line_w)))
    pen.setCapStyle(Qt.FlatCap)
    pen.setJoinStyle(Qt.MiterJoin if style == MARKER_ZIGZAG else Qt.RoundJoin)
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawPath(path)
    painter.restore()

from constants import IS_DIR_ROLE, PATH_ROLE
from custom_widgets import _press_blend, _indent_wheel_color, hash_fill_for, paint_hash_fill


# Indentation line styles (Settings tab -> Indentation Line -> Line style).
# The integer values are what the settings store (per theme) and what the
# color provider's 9th element carries -- see DirDropTreeWidget.drawBranches.
LINE_STYLE_STRAIGHT = 0
LINE_STYLE_DIAGONAL = 1
LINE_STYLE_CURVED = 2
LINE_STYLE_SCURVE = 3
_CURVED_STYLES = (LINE_STYLE_CURVED, LINE_STYLE_SCURVE)

# Points sampled along a curved piece -- plenty for a piece that is only
# one row tall, and cheap enough to redo on every paint.
_CURVE_SEGMENTS = 16

# S-curve style: how sharply the line changes sideways in the middle of
# its slide. The curve is x = t^k / (t^k + (1-t)^k) (t = how far down
# the row): k = 1 is a plain diagonal, and the higher it is the longer
# the line stays vertical at both ends and the steeper it moves across
# in between -- 2.0 is roughly the plain cosine S, 4-5 a clearly
# S-shaped one even on a single 20-odd pixel row.
_SCURVE_SHARPNESS = 5.0

# How far the diagonal/curved/S-curve styles slide their lines sideways
# for the rows between a folder's first and last row, as a divisor of
# the Indentation setting: 2 = half an indentation, 3 = a third, 4 = a
# quarter, 1.5 = two thirds (not below 1: a full indentation would put
# the line on top of its neighbour's column). Expand arrows move out of
# the way by the same amount (see drawBranches), and the hover/click
# bands follow (see _line_at). Applied through _line_shift below, which
# keeps it a whole number of pixels.
_LINE_SHIFT_DIVISOR = 3


def _shift_profile(dy, h, style):
    """The path a guide line takes to move sideways by `h` pixels over a
    vertical distance of `dy`, as [(x_offset, u), ...] with u running
    0..dy downwards from the end that stays at the line's normal x
    (x_offset 0, the line's free start/end) to the end that has moved
    (x_offset h, where it joins the straight run through the middle).

    Diagonal: just the two end points.
    Curved: a circular arc that is vertical where it meets the straight
    run (the moved end) and leaves the free end at a shallow angle --
    convex towards the right, i.e. the line flares out sideways at its
    very start and end. The circle through both ends whose centre lies
    on the horizontal line through the moved end. When the piece is
    shorter than it is wide (dy < h: a huge indentation on short rows)
    that circle would turn back on itself, so a quarter ellipse with
    the same tangents is used instead -- the two coincide at dy == h.
    S-curve: vertical at both ends (see _SCURVE_SHARPNESS).
    """
    if style not in _CURVED_STYLES or dy <= 0 or h <= 0:
        return [(0.0, 0.0), (float(h), float(dy))]
    n = _CURVE_SEGMENTS
    if style == LINE_STYLE_SCURVE:
        k = _SCURVE_SHARPNESS
        pts = []
        for i in range(n + 1):
            t = i / n
            a, b = t ** k, (1.0 - t) ** k
            pts.append((h * a / (a + b), dy * t))
        return pts
    pts = []
    if dy >= h:
        r = (h * h + dy * dy) / (2.0 * h)
        theta_end = math.atan2(dy, r - h)
        for i in range(n + 1):
            th = theta_end * (1.0 - i / n)
            pts.append((h - r + r * math.cos(th), dy - r * math.sin(th)))
    else:
        for i in range(n + 1):
            phi = (math.pi / 2.0) * (1.0 - i / n)
            pts.append((h * math.cos(phi), dy * (1.0 - math.sin(phi))))
    return pts


def _tip_arc_profile(height, h):
    """Curved style's single-row folder: one smooth ")" arc from the
    row's top edge out to `h` at its middle and back to the bottom edge,
    as [(x_offset, u), ...] with u running 0..height. The line has no
    vertical run before or after it (it exists only on this one row),
    so the ends don't need to be vertical -- the arc's own tangent is
    vertical at the apex, which is what makes it read as a ")".
    Circle through the three points while the row is at least twice as
    tall as the bump is deep (h <= height / 2); a half ellipse otherwise
    (the circle would spill out of the row) -- the two coincide at
    h == height / 2."""
    n = _CURVE_SEGMENTS * 2
    half = height / 2.0
    if height <= 0 or h <= 0:
        return [(0.0, 0.0), (float(h), half), (0.0, float(height))]
    pts = []
    if h <= half:
        r = (h * h + half * half) / (2.0 * h)
        cx = h - r
        theta_end = math.asin(min(1.0, half / r))
        for i in range(n + 1):
            th = -theta_end + 2.0 * theta_end * i / n
            pts.append((cx + r * math.cos(th), half + r * math.sin(th)))
    else:
        for i in range(n + 1):
            phi = math.pi * i / n
            pts.append((h * math.sin(phi), height * (1.0 - math.cos(phi)) / 2.0))
    return pts


def _shifted_line_polygon(kind, style, x0, h, thickness, y1, y2):
    """Filled outline of one row's piece of a guide line that isn't just
    a straight vertical run: the line's own x is x0 where it stays put,
    x0 + h where it has moved out.
      "out"  -- first row under the folder: x0 at the top edge, x0 + h
                at the bottom edge.
      "back" -- last row of the folder's contents: x0 + h at the top
                edge, back to x0 at the bottom edge.
      "tip"  -- the folder's only row: out to x0 + h at the row's
                middle and back again (">" when diagonal, one smooth
                ")" arc when curved, a double S when S-curve).
    Thickness is horizontal (the polygon is the path plus the same path
    shifted `thickness` pixels right), so it matches what the straight
    style's fillRect does, and the horizontal edges land exactly on the
    row's top/bottom pixel boundaries -- neighbouring rows' pieces meet
    without seams because they share the same x there.
    """
    height = y2 - y1
    if kind == "out":
        pts = [(x0 + xo, y1 + u) for xo, u in _shift_profile(height, h, style)]
    elif kind == "back":
        pts = [(x0 + xo, y2 - u) for xo, u in reversed(_shift_profile(height, h, style))]
    elif style == LINE_STYLE_CURVED:  # "tip", one smooth ")" arc
        pts = [(x0 + xo, y1 + u) for xo, u in _tip_arc_profile(height, h)]
    else:
        # "tip" of the diagonal style (straight legs: ">") and of the
        # S-curve style: an S-curve out over the top half of the row
        # and its mirror image back over the bottom half -- a miniature
        # double S, a little like a "}".
        half = height / 2.0
        profile = _shift_profile(half, h, style)
        top = [(x0 + xo, y1 + u) for xo, u in profile]
        bottom = [(x0 + xo, y2 - u) for xo, u in reversed(profile)]
        pts = top + bottom[1:]  # both halves end on the same apex point
    outline = [QPointF(x, y) for x, y in pts]
    outline += [QPointF(x + thickness, y) for x, y in reversed(pts)]
    return QPolygonF(outline)


def _line_shift(indent):
    """Sideways slide of the shifted line styles in whole pixels:
    indent / _LINE_SHIFT_DIVISOR (whole so the straight runs stay
    crisp; below one full indentation so a line never reaches its
    neighbour's column)."""
    return max(0, min(indent - 1, int(indent / max(1.0, float(_LINE_SHIFT_DIVISOR)))))


def _line_kind(level, depth, first_child, next_depth):
    """How level `level`'s guide line behaves on a row at `depth`:
    "mid" (plain run), "out" (first row under its folder), "back" (last
    row of the folder's visible contents) or "tip" (both at once -- the
    folder has exactly one visible row underneath). Only the row's
    immediate parent's line can be "first" (any deeper row is further
    into that folder's contents); any ancestor's line is "last" when the
    next visible row is no longer inside that ancestor (its depth is at
    most the ancestor's own)."""
    first = first_child and level == depth - 1
    last = next_depth <= level
    if first and last:
        return "tip"
    if first:
        return "out"
    if last:
        return "back"
    return "mid"


def _line_shift_fraction(kind, frac):
    """How far along its sideways shift (0 = normal x, 1 = fully out) a
    line of this kind is at `frac` (0 top .. 1 bottom) of its row --
    straight-line approximation, only used for hit-testing."""
    if kind == "mid":
        return 1.0
    if kind == "out":
        return frac
    if kind == "back":
        return 1.0 - frac
    return 1.0 - abs(2.0 * frac - 1.0)


def _profile_x_at(profile, u):
    """x offset of a _shift_profile path at distance `u` from its free
    end, linearly between the sampled points (u ascends along every
    profile, see _shift_profile)."""
    x_prev, u_prev = profile[0]
    if u <= u_prev:
        return x_prev
    for x, u_cur in profile[1:]:
        if u <= u_cur:
            span = u_cur - u_prev
            return x if span <= 0 else x_prev + (x - x_prev) * (u - u_prev) / span
        x_prev, u_prev = x, u_cur
    return profile[-1][0]


def _line_path(kind, style, h, height):
    """Where a guide line of this `kind` (see _line_kind) is, sideways,
    over a row `height` pixels tall, as [(x_offset, u), ...] with u
    running 0..height down from the row's top edge and x_offset the
    line's left edge relative to its normal x -- exactly the path
    _shifted_line_polygon draws (0 on a straight run in the straight
    style, `h` on a middle run, the slide/tip shapes on the first/last/
    only row). Read with _profile_x_at."""
    if kind == "mid":
        return [(float(h), 0.0), (float(h), float(height))]
    if kind == "out":
        return _shift_profile(height, h, style)
    if kind == "back":
        return [(xo, height - u) for xo, u in reversed(_shift_profile(height, h, style))]
    if style == LINE_STYLE_CURVED:  # "tip": one smooth ")" arc
        return _tip_arc_profile(height, h)
    # "tip" of the diagonal/S-curve styles: the slide out over the top
    # half of the row and its mirror image back over the bottom half.
    profile = _shift_profile(height / 2.0, h, style)
    top = list(profile)
    bottom = [(xo, height - u) for xo, u in reversed(profile)]
    return top + bottom[1:]


def _tick_rects(path, outer_path, has_outer, x0, indent, thickness, length,
                left_side, y1, y2, bar=None):
    """The tick mark beside a row, as a list of QRects to fill (empty
    if there's no room for one): a horizontal bar `thickness` tall,
    centered on the row, attached to its parent's guide line and
    reaching `length` pixels beyond that line -- to the right of it
    (default) or, with `left_side`, to the left of it.

    `path` is that line's path through this row (see _line_path; None =
    a plain vertical line at x0, the straight style) and `outer_path`
    the line one level further out (None = a plain one at x0 - indent;
    `has_outer` False = there is none, a top-level row). On the slanted or
    curved pieces of line (first/last row of a folder in the diagonal/
    curved/S-curve styles) the line is a tilted band, so the tick's
    pixel rows meet it at different x. Each pixel row of the tick
    therefore gets its own start (right side) or end (left side), in
    the middle of the band where that row crosses it: the tick then
    never sticks out on the wrong side of the line or leaves a gap,
    whatever the tilt. The far end is the same for every row, taken
    where the line is at the row's middle. On a straight run all rows
    come out alike and merge into one rectangle.

    Right side: cut off at the right edge of the row's own arrow
    column (x0 + indent), so it never runs into the icon/name.
    Left side: cut off at the right edge of the line one level further
    out (the left edge of the arrow column when there is none), so it
    never runs into that line.
    """
    length = int(length)
    if length <= 0:
        return []
    height = y2 - y1

    def line_x(line, u):
        return 0.0 if line is None else _profile_x_at(line, u)

    reach = int(math.floor(x0 + line_x(path, height / 2.0) + 0.5))
    far = reach - length if left_side else min(reach + thickness + length, x0 + indent)
    # `thickness` is the parent line's width (where the tick starts and
    # how far it reaches); `bar` the tick's own height (default: the same).
    bar = thickness if bar is None else int(bar)
    top = (y1 + y2 - bar) // 2
    runs = []  # [start, end, first_row, row_count], consecutive equal rows merged
    for row in range(top, top + bar):
        u = row + 0.5 - y1
        centre = x0 + line_x(path, u) + thickness / 2.0
        if left_side:
            limit = x0 - indent
            if has_outer:
                limit = int(math.ceil(x0 - indent + line_x(outer_path, u) + thickness))
            start, end = max(far, limit), int(math.ceil(centre))
        else:
            start, end = int(math.floor(centre)), far
        if end <= start:
            continue
        if runs and runs[-1][0] == start and runs[-1][1] == end and runs[-1][2] + runs[-1][3] == row:
            runs[-1][3] += 1
        else:
            runs.append([start, end, row, 1])
    return [QRect(start, row, end - start, count) for start, end, row, count in runs]


def _droppable(path: str) -> bool:
    """A dropped path DirComp can open: a folder, or a folder snapshot file."""
    return os.path.isdir(path) or (os.path.isfile(path) and path.lower().endswith(".fss"))


class DirDropLineEdit(QLineEdit):
    """QLineEdit that accepts a dropped directory (from a file manager)."""
    directoryDropped = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if _droppable(path):
                self.directoryDropped.emit(path)
                event.acceptProposedAction()
                return


class DirDropComboBox(QComboBox):
    """Editable QComboBox that replaces the plain entry field above
    "Select Directory": it still shows the pane's current folder as its
    edit text and still accepts a directory dropped on it (from a file
    manager), exactly like DirDropLineEdit above -- but its dropdown now
    doubles as the pane's folder-open history (most-recent-first; see
    UiBuilderMixin._record_folder_history/_refresh_history_combo).

    .text()/.setText()/.textChanged are kept as thin QLineEdit-compatible
    shims (setEditText/currentText/the internal line edit's own signal)
    so every existing call site that still treats `pane.entry` as a plain
    QLineEdit (pane.entry.text(), pane.entry.setText(""), .textChanged.
    connect(...)) keeps working unchanged.

    Drops are handled on the combo box itself rather than its internal
    line edit -- setAcceptDrops(False) on the line edit below means a
    drop lands the same way whether it's aimed at the text or the arrow
    button beside it, same as dropping directly on the tree."""
    directoryDropped = Signal(str)
    # A real dropdown pick (mouse or keyboard), never a programmatic
    # setText()/set_history() -- see _on_activated.
    historyEntryActivated = Signal(str)
    # DEL pressed on an entry in the open dropdown -- see eventFilter.
    # Already removed from this widget's own list by the time it fires;
    # the owner only needs to drop it from its backing history list.
    historyEntryDeleted = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.NoInsert)
        self.setAcceptDrops(True)
        self.lineEdit().setAcceptDrops(False)
        # Re-exposed under the QLineEdit-compatible name every existing
        # `entry.textChanged.connect(...)` call site already uses.
        self.textChanged = self.lineEdit().textChanged
        self.activated.connect(self._on_activated)
        # The pane's actual current folder, tracked separately from
        # whatever the combo box happens to be *displaying* right now --
        # see setText() and _on_activated's invalid-path case, which
        # needs to roll the displayed text back to this after Qt's own
        # auto-select-on-pick has already overwritten it with a path
        # that turned out not to exist.
        self._current_valid_text = ""
        # The dropdown's list view is a separate popup widget that owns
        # the keyboard while it is open, so DEL is caught there.
        self.view().installEventFilter(self)

    def eventFilter(self, obj, event):
        """DEL while the dropdown is open removes the entry under the
        mouse cursor (or, if the cursor isn't over an entry, the
        keyboard-highlighted one) -- no confirmation. The popup stays
        open so several entries can be removed in a row."""
        if (obj is self.view() and event.type() == QEvent.KeyPress
                and event.key() == Qt.Key_Delete):
            view = self.view()
            index = view.indexAt(view.viewport().mapFromGlobal(QCursor.pos()))
            if not index.isValid():
                index = view.currentIndex()
            if index.isValid():
                self._delete_history_row(index.row())
            return True  # swallow DEL either way: never reaches the line edit
        return super().eventFilter(obj, event)

    def _delete_history_row(self, row: int):
        path = self.itemData(row, Qt.UserRole) or self.itemText(row)
        # removeItem can move the current index, which makes the combo
        # overwrite the edit text -- block signals and restore it, same
        # reasoning as set_history.
        current = self.currentText()
        line_edit = self.lineEdit()
        self.blockSignals(True)
        line_edit.blockSignals(True)
        self.removeItem(row)
        self.setEditText(current)
        line_edit.blockSignals(False)
        self.blockSignals(False)
        if path:
            self.historyEntryDeleted.emit(path)

    def text(self) -> str:
        return self.currentText()

    def setText(self, value: str):
        self._current_valid_text = value or ""
        self.setEditText(self._current_valid_text)

    def set_history_colors(self, live_color, snapshot_color, linked_color=None):
        """Text colors of the dropdown entries: `snapshot_color` for
        folder-snapshot files (.fss), `live_color` for live folders, and
        `linked_color` for either kind with a folder link (LinkOpsMixin).
        Applied by the next set_history()."""
        self._history_live_color = live_color
        self._history_snapshot_color = snapshot_color
        self._history_linked_color = linked_color

    def set_history(self, paths, linked_keys=()):
        """Repopulate the dropdown list from `paths` (most-recent-first),
        leaving the box's own displayed text untouched. Signals are
        blocked on both this widget and its internal line edit for the
        duration -- clear()/addItems() can otherwise sync the line edit's
        text to whatever item ends up "current" for a moment, which
        would fire a spurious textChanged with the wrong value before
        setEditText below puts the real one back."""
        current = self.currentText()
        line_edit = self.lineEdit()
        self.blockSignals(True)
        line_edit.blockSignals(True)
        self.clear()
        live = getattr(self, "_history_live_color", None)
        snap = getattr(self, "_history_snapshot_color", None)
        linked_color = getattr(self, "_history_linked_color", None)
        for i, path in enumerate(paths):
            # The real path lives in the item's user data (that is what a
            # pick or DEL acts on); a snapshot file shows just its file
            # name, the full path as tooltip. A linked entry gets the link
            # symbol in front and the "Linked folder or snapshot" color.
            is_snapshot = path.lower().endswith(".fss")
            is_linked = bool(linked_keys) and (
                os.path.normcase(os.path.normpath(os.path.abspath(path))) in linked_keys)
            shown = os.path.basename(path) if is_snapshot else path
            if is_linked:
                shown = "\U0001F517 " + shown
            self.addItem(shown, path)
            if is_snapshot:
                self.setItemData(i, path, Qt.ToolTipRole)
            color = snap if is_snapshot else live
            if is_linked and linked_color:
                color = linked_color
            if color:
                self.setItemData(i, QBrush(QColor(color)), Qt.ForegroundRole)
        self.setEditText(current)
        line_edit.blockSignals(False)
        self.blockSignals(False)

    def _on_activated(self, index):
        path = self.itemData(index, Qt.UserRole) or self.itemText(index)
        if path:
            self.historyEntryActivated.emit(path)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if _droppable(path):
                self.directoryDropped.emit(path)
                event.acceptProposedAction()
                return


class DirDropTreeWidget(QTreeWidget):
    """QTreeWidget that:
    - accepts a dropped directory from outside (a file manager) and
      navigates this view into it
    - lets selected items be dragged: out as real files/folders, e.g. onto a
      file manager window, or onto this or the other pane, into the folder
      they are dropped on or in, moved or copied (see _internal_drop_plan).
      The drag has to start on a selected row (2026-12-23): anywhere else,
      dragging selects rows -- see mousePressEvent.
    """
    directoryDropped = Signal(str)
    # (paths, target folder or "" for this pane's own root, move?, source tree)
    pathsDropped = Signal(list, str, bool, object)
    #: The room for pinned (sticky) rows may have changed: the list was
    #: resized or its font changed (see sticky_room_rows).
    stickyRoomChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        # Qt itself never starts a drag: _file_drag_press / mouseMoveEvent do.
        self.setDragDropMode(QAbstractItemView.DropOnly)
        self.setDefaultDropAction(Qt.CopyAction)
        self.setTextElideMode(Qt.ElideRight)
        self.header().sectionResized.connect(self._on_section_resized)
        # Set by the owner to get notified once an outgoing drag finishes.
        self.after_drag = None
        # Set by the owner (UiBuilderMixin._build_directory_widgets) to a
        # zero-arg callable returning the current indentation-line
        # settings as a tuple: (enabled, thickness_px, steps, color1_hex,
        # color2_hex, reverse, hover_color_hex, hover_opacity_pct,
        # line_style, tick_enabled, tick_files, tick_files_left,
        # tick_file_length, tick_folders, tick_folders_left,
        # tick_folder_length). line_style: LINE_STYLE_STRAIGHT/
        # DIAGONAL/CURVED/SCURVE; the tick values are the tick marks
        # beside each row, see drawBranches. Everything from line_style
        # on is optional (missing = straight, no ticks)
        # -- re-read on every paint
        # (see drawBranches) rather than fixed at construction, same
        # reasoning as custom_widgets._make_color_swatch's get_hex,
        # since these settings can change from the Settings tab after
        # this tree is built.
        self.indent_color_provider = None
        # Mouse tracking is off by default on QAbstractItemView (it only
        # gets move events while a button is held) -- needed here so
        # drawBranches can highlight the indentation line nearest the
        # cursor as it moves, not just while dragging/selecting.
        self.setMouseTracking(True)
        # Which indentation guide line is currently hover-highlighted,
        # identified by the QTreeWidgetItem that "owns" it (the
        # ancestor whose own row is at that column's depth -- its line
        # is what runs continuously down through every one of its
        # visible descendants) -- see mouseMoveEvent/leaveEvent/
        # drawBranches. Storing the owning item rather than a (row,
        # level) pair is what lets a single hover state highlight that
        # whole vertical run across every row it passes through,
        # without drawBranches needing to know row ranges: each row's
        # own paint call independently checks whether its ancestor at a
        # given level is this item, so the highlight "just happens" to
        # line up across every row that shares that ancestor.
        self._hover_ancestor = None
        # Sticky scroll: set by the owner (PaneBuilderMixin) to a zero-arg
        # callable returning (enabled, mode, max_height_pct,
        # separator_color_hex, separator_thickness_px, background_hex) --
        # re-read on every paint, like indent_color_provider. None = off.
        self.sticky_scroll_provider = None
        # Set by the owner to a zero-arg callable: is "Hovered indentation
        # line folder bold highlight" on? (see is_hover_bold)
        self.hover_bold_provider = None
        # Set by the owner to a zero-arg callable returning (mark pinned
        # folders, mark collapsed folders, marker shape, mark every line on
        # the row, mark the last pinned row's lines) -- see _collapsed_marker_for / drawBranches.
        self.collapsed_marker_provider = None
        # Set by the owner to a callable(folder item) telling where in its
        # contents hidden items are missing, or None ("Mark hidden items",
        # see HideOpsMixin._hidden_item_gaps); its answers are kept until
        # the rows change (doItemsLayout).
        self.hidden_gaps_provider = None
        # Set by the owner to a callable(folder item): does the folder have
        # nothing to list? (see _would_list_rows)
        self.empty_folder_provider = None
        self.hidden_gaps_cache = {}
        # While a pinned row is being painted: (its folder, the row shown
        # right below it) -- so drawBranches can tell whether that folder's
        # contents are hidden (see _collapsed_marker_for).
        self._sticky_painting = None
        # While the last pinned row is being painted: which of its ancestors'
        # lines get a marker (see _ancestors_hiding_rows).
        self._last_pinned_marked = ()
        # Bottom edge (px) of the pinned rows + shadow as last painted, so a
        # scroll can repaint exactly the area they occupied (see
        # scrollContentsBy).
        self._sticky_painted_h = 0
        # A press on a pinned row that was handled here rather than by Qt
        # (see mousePressEvent): its release must not reach Qt either.
        self._sticky_swallow_release = False
        # Drag-select (see mousePressEvent / _drag_select_update): None, or
        # the state of a left press -- press position, the row pressed (None
        # below the last row), the guide line under it (a click on that
        # still jumps to its folder), the selection to keep (Ctrl), whether
        # it has turned into a drag yet, the last pointer position and the
        # row the selection currently reaches. "row": the press was on a
        # row's name/columns or below the rows, and Qt has handled it.
        self._dsel = None
        # A press on a selected row, which starts dragging the
        # selected files once moved (see _file_drag_press), or None.
        self._file_press = None
        # The folder whose pinned row was just clicked, for a double-click.
        self._sticky_clicked = None
        # Where a Shift range starts: the row last pressed without Shift
        # (see _shift_anchor).
        self._range_anchor = None
        # Scrolls the list while a drag-select is held above or below it.
        self._dsel_timer = QTimer(self)
        self._dsel_timer.setInterval(40)
        self._dsel_timer.timeout.connect(self._drag_select_autoscroll)
        # Set by the owner to a zero-arg callable: Settings -> Mouse ->
        # "Mouse drag tolerance" (px). None = 10.
        self.drag_tolerance_provider = None
        # normpath -> item, for Synchronize Views' row matching while
        # scrolling (see item_for_path). Built on demand, dropped whenever
        # rows are added/removed/reset.
        self._path_index = None
        model = self.model()
        for signal in (model.rowsInserted, model.rowsRemoved, model.modelReset,
                       model.layoutChanged, model.rowsMoved):
            signal.connect(self._drop_path_index)

    # ------------------------------------------------------ path lookup

    def _drop_path_index(self, *args):
        self._path_index = None

    def item_for_path(self, path):
        """The item whose PATH_ROLE is `path` (normalized), among the items
        that exist right now (never-expanded folders have none), or None.
        O(1) after a one-off walk that is redone only after rows change --
        unlike SyncMixin._find_item_by_path, which walks the tree each call
        and is too slow to run for many rows on every scroll step."""
        if not path:
            return None
        if self._path_index is None:
            index = {}
            stack = [self.topLevelItem(i) for i in range(self.topLevelItemCount())]
            while stack:
                item = stack.pop()
                p = item.data(0, PATH_ROLE)
                if p:
                    index[os.path.normpath(p)] = item
                stack.extend(item.child(i) for i in range(item.childCount()))
            self._path_index = index
        item = self._path_index.get(os.path.normpath(path))
        if item is None:
            return None
        try:
            if item.treeWidget() is not self:
                return None
        except RuntimeError:  # the C++ item is gone
            self._path_index = None
            return None
        return item

    # ---------------------------------------------------- sticky scroll
    #
    # While scrolling through an expanded folder, the folder's own row (and
    # its parent folders' rows) stays pinned at the top of the list once it
    # has scrolled off, the way VS Code's explorer does. The pinned rows are
    # painted over the top of the viewport after the normal paint (see
    # paintEvent) with the tree's own drawRow, so they look exactly like
    # their real rows -- every column, diff colors, selection, guide lines,
    # hash fill. indexAt reports the pinned folder for a point on its pinned
    # row, so hover, tooltips, the right-click menu and drops onto it all
    # treat it as that folder. A click selects it and scrolls back to it
    # (see mousePressEvent).

    def _sticky_settings(self):
        """(enabled, mode, max_height_pct, separator_hex, separator_px)
        from the owner's provider; off without one."""
        provider = self.sticky_scroll_provider
        if provider is None:
            return False, STICKY_OUTERMOST, 0, "#808080", 0
        enabled, mode, pct, sep_hex, sep_px = tuple(provider())[:5]
        return bool(enabled), int(mode), int(pct), sep_hex, max(0, int(sep_px))

    def _sticky_background(self) -> QColor:
        """The pinned rows' own background (Settings: Sticky scroll ->
        Background color) -- seen wherever a row has no color of its own,
        mostly the indentation area. The list's background without one."""
        provider = self.sticky_scroll_provider
        values = tuple(provider()) if provider is not None else ()
        if len(values) > 5 and values[5]:
            return QColor(values[5])
        return self.palette().color(QPalette.Base)

    def is_hover_bold(self, index) -> bool:
        """Whether the delegate should paint `index` in bold: the Name cell
        of the folder whose indentation line is hovered (see
        mouseMoveEvent/_hover_ancestor), with the "bold highlight" option on
        -- selected or not."""
        ancestor = self._hover_ancestor
        if ancestor is None or index.column() != 0:
            return False
        provider = self.hover_bold_provider
        if provider is None or not provider():
            return False
        return self.itemFromIndex(index) is ancestor

    def _collapsed_marker_for(self, item, index):
        """The marker shape to draw into the line next to `item` on its row,
        or None for the plain line. Two cases, each with its own on/off
        option: a pinned (sticky) folder whose contents are partly hidden --
        the row shown right below its pinned row isn't its first item -- and
        a folder that isn't expanded but has contents (an empty folder hides
        nothing, so it gets no marker)."""
        provider = self.collapsed_marker_provider
        if provider is None:
            return None
        mark_sticky, mark_collapsed, shape = tuple(provider())[:3]
        sticky = self._sticky_painting
        if sticky is not None and sticky[0] is item:
            if not mark_sticky:
                return None
            shown = self._shown_children(item)
            if shown and shown[0] is not sticky[1]:
                return int(shape)
            return None
        if mark_collapsed and not item.isExpanded() and self._would_list_rows(item, index):
            return int(shape)
        return None

    def _would_list_rows(self, item, index) -> bool:
        """Would expanding this collapsed row show anything? hasChildren
        alone can't tell: every folder says yes until it is first expanded."""
        if item.childCount() > 0:
            return True
        if not self.model().hasChildren(index):
            return False
        empty = self.empty_folder_provider
        return empty is None or not empty(item)

    def doItemsLayout(self):
        self.hidden_gaps_cache.clear()
        super().doItemsLayout()

    def _lines_with_hidden_items(self, item, chain, next_depth) -> list:
        """The folders of `chain` (`item`'s ancestors) whose line gets a
        marker on `item`'s row because hidden items are missing right there:
        after this row, or before it when it is the folder's first one. An
        expanded folder with nothing but hidden items has no line of its
        own to show that on, so the line next to its row is marked instead.
        TOP_LEVEL stands for the top level's line."""
        provider = self.hidden_gaps_provider
        if provider is None:
            return []

        def gaps(owner):
            return provider(None if owner is TOP_LEVEL else owner)

        found = []
        owners = [TOP_LEVEL, *chain]  # each line's folder, outermost first
        parent = owners[-1]
        parent_gaps = gaps(parent)
        first = self.topLevelItem(0) if parent is TOP_LEVEL else parent.child(0)
        if parent_gaps and None in parent_gaps and first is item:
            found.append(parent)
        elif item.isExpanded() and item.childCount() == 0 and gaps(item):
            found.append(parent)
        for depth in range(len(chain), -1, -1):
            if next_depth > depth:
                break  # more rows of this folder's contents follow
            child = item if depth == len(chain) else chain[depth]
            missing = gaps(owners[depth])
            if missing and child.data(0, PATH_ROLE) in missing:
                found.append(owners[depth])
        return found

    def _sticky_separator_px(self) -> int:
        return self._sticky_settings()[4]

    def _sticky_row_height(self) -> int:
        top = QTreeWidget.indexAt(self, QPoint(1, 0))
        if top.isValid():
            height = self.visualRect(top).height()
            if height > 0:
                return height
        return max(1, self.fontMetrics().height())

    def _sticky_cap(self) -> int:
        """How many rows may be pinned at most right now: as many whole
        rows as fit in "Max height" (a share of the list's height)."""
        enabled, _mode, pct, _hex, _px = self._sticky_settings()
        if not enabled:
            return 0
        return self.sticky_room_rows(pct)

    @staticmethod
    def _shown_children(item) -> list:
        return [item.child(i) for i in range(item.childCount()) if not item.child(i).isHidden()]

    def _last_shown_descendant(self, item):
        """The last row of `item`'s expanded contents (item itself if none)."""
        node = item
        while node.isExpanded():
            children = self._shown_children(node)
            if not children:
                break
            node = children[-1]
        return node

    def _sticky_rows(self) -> list:
        """The rows to pin right now, root-most first: [(item, y, height)],
        for the mode set (see _sticky_rows_outermost/_innermost)."""
        if self._sticky_settings()[1] == STICKY_INNERMOST:
            rolled = self._sticky_rows_innermost()
            if rolled:
                return rolled
        return self._sticky_rows_outermost()

    def _sticky_rows_innermost(self) -> list:
        """"Rolling" mode, for when the folders you are scrolled into go
        deeper than there is room for (cap rows): the outermost ones roll
        up and away and only the innermost cap folders stay pinned. []
        while every folder fits -- then the outermost mode's rows are
        used, so the two modes look the same until there is too little
        room.

        The row just under a full stack (at y = cap * row height) decides:
        if it lies inside more than cap folders, its cap innermost ones are
        pinned, in slots 0..cap-1. Each of them is listed above that row,
        so each one's own row is scrolled off or under the stack anyway --
        nothing in plain view gets covered, and no test on where their own
        rows sit is needed. (Earlier versions had one; with nested folders
        listed one right under the other their rows sit exactly at the
        slots, so the test failed and nothing rolled.) The innermost
        pinned folder is pushed up by the rows after its contents, as in
        the outermost mode; scrolling on past them, the row under the
        stack lies in one folder less and the stack rolls back out."""
        cap = self._sticky_cap()
        if cap <= 0:
            return []
        row_h = self._sticky_row_height()
        under = self.itemFromIndex(QTreeWidget.indexAt(self, QPoint(1, cap * row_h)))
        if under is None:
            return []
        chain = self._ancestor_chain(under)
        if len(chain) <= cap:
            return []
        pinned = chain[-cap:]
        rows = []
        for slot, folder in enumerate(pinned):
            rect = self.visualItemRect(folder)
            rows.append((folder, slot * row_h, rect.height() or row_h))
        folder, y, height = rows[-1]
        last_rect = self.visualItemRect(self._last_shown_descendant(folder))
        if last_rect.isValid():
            rows[-1] = (folder, min(y, last_rect.bottom() + 1 - height), height)
        return rows

    def _ancestors_hiding_rows(self, item, rows, below) -> list:
        """The ancestors of `item` (the last pinned row) that have rows
        scrolled away between their own row and `below`, the first row shown
        under the pinned ones -- at any depth inside them; the pinned rows
        (`rows`) are not hidden. Settings: Collapsed markers -> "Mark all
        lines on the Sticky scroll separator line". TOP_LEVEL
        stands for the top level's line."""
        pinned = [row[0] for row in rows]
        hiding = []
        for ancestor in [TOP_LEVEL, *self._ancestor_chain(item)]:
            # At most the pinned rows in between, so this is a short walk.
            row = self.topLevelItem(0) if ancestor is TOP_LEVEL else self.itemBelow(ancestor)
            while row is not None and row is not below and any(row is p for p in pinned):
                row = self.itemBelow(row)
            if row is not None and row is not below:
                hiding.append(ancestor)
        return hiding

    def _sticky_rows_outermost(self) -> list:
        """The outermost folder levels, from the root down. Level L's slot is at y = L * row height; a folder is pinned there
        when its own row has scrolled above that slot and the row now in the
        slot is inside it. Near the end of a folder's contents its pinned
        row is pushed up by the rows after it (y below its slot), and
        nothing deeper is pinned then."""
        cap = self._sticky_cap()
        rows = []
        y = 0
        while len(rows) < cap:
            # The real row under the slot -- not our indexAt override.
            under = self.itemFromIndex(QTreeWidget.indexAt(self, QPoint(1, y)))
            if under is None:
                break
            chain = self._ancestor_chain(under)
            if under.isExpanded() and self._shown_children(under):
                chain.append(under)
            level = len(rows)
            if len(chain) <= level or (level and chain[level - 1] is not rows[-1][0]):
                break
            folder = chain[level]
            rect = self.visualItemRect(folder)
            if not rect.isValid() or rect.top() >= y:
                break  # its own row is in view at or below the slot
            height = rect.height()
            last_rect = self.visualItemRect(self._last_shown_descendant(folder))
            draw_y = min(y, last_rect.bottom() + 1 - height)
            rows.append((folder, draw_y, height))
            if draw_y < y:
                break
            y += height
        return rows

    def sticky_height(self) -> int:
        """Bottom edge of the pinned rows right now (0 when none)."""
        rows = self._sticky_rows()
        return max((y + h for _, y, h in rows), default=0)

    def _sticky_hit(self, pos):
        """(item, level) of the pinned row under `pos`, or None. The
        shallower row wins where a pushed-up row slides under its parent's,
        matching the painting order."""
        y = pos.y()
        for level, (item, top, height) in enumerate(self._sticky_rows()):
            if top <= y < top + height:
                return item, level
        return None

    def _sticky_target_top(self, item) -> int:
        """Where `item`'s row has to sit to be just below the rows that get
        pinned above it: one row per ancestor, up to the cap."""
        if self._sticky_cap() <= 0:
            return 0
        depth = len(self._ancestor_chain(item))
        return min(depth, self._sticky_cap()) * self._sticky_row_height()

    def scroll_by_pixels(self, dy: int):
        """Scroll the list so every row moves up by `dy` pixels (down when
        negative) -- in whole rows when the view scrolls per item."""
        if not dy:
            return
        bar = self.verticalScrollBar()
        if self.verticalScrollMode() == QAbstractItemView.ScrollPerItem:
            step = round(dy / self._sticky_row_height())
        else:
            step = dy
        if step:
            bar.setValue(bar.value() + step)

    def indexAt(self, pos):
        hit = self._sticky_hit(pos)
        if hit is not None:
            column = max(0, self.columnAt(pos.x()))
            return self.indexFromItem(hit[0], column)
        return super().indexAt(pos)

    def scrollTo(self, index, hint=QAbstractItemView.EnsureVisible):
        """Qt's own scrolling, then -- with sticky scroll on -- moved so the
        row doesn't end up hidden under the pinned rows (keyboard moves,
        scrollToItem, revealing a clicked folder)."""
        super().scrollTo(index, hint)
        if hint not in (QAbstractItemView.EnsureVisible, QAbstractItemView.PositionAtTop):
            return
        if not index.isValid() or self._sticky_cap() <= 0:
            return
        item = self.itemFromIndex(index)
        rect = self.visualRect(index)
        if item is None or not rect.isValid():
            return
        target = self._sticky_target_top(item)
        if rect.top() < target or (hint == QAbstractItemView.PositionAtTop and rect.top() != target):
            self.scroll_by_pixels(rect.top() - target)

    def _invalidate_sticky_area(self):
        if self._sticky_painted_h or self._sticky_cap() > 0:
            height = max(self._sticky_painted_h, self.sticky_height() + self._sticky_separator_px())
            if height > 0:
                self.viewport().update(QRect(0, 0, self.viewport().width(), height))

    def scrollContentsBy(self, dx, dy):
        # Qt scrolls by moving the viewport's pixels, pinned rows included,
        # and repaints only the strip that came into view -- so the area the
        # pinned rows held and now hold has to be repainted too.
        # Scrolling up moves the old pinned rows *down* by the scrolled
        # distance, so that stretch below them needs repainting as well --
        # missing that left copies of them riding along with the list.
        # (dy is in rows when the view scrolls per item, else pixels.)
        old_height = self._sticky_painted_h
        super().scrollContentsBy(dx, dy)
        if old_height and dy > 0:
            moved = dy * self._sticky_row_height() \
                if self.verticalScrollMode() == QAbstractItemView.ScrollPerItem else dy
            self.viewport().update(QRect(0, 0, self.viewport().width(), old_height + moved))
        self._invalidate_sticky_area()

    def dataChanged(self, top_left, bottom_right, roles=()):
        # A pinned folder's real row is off-screen, so Qt's own repaint of
        # it (a recolor, a hash fill step) wouldn't reach the pinned copy.
        super().dataChanged(top_left, bottom_right, roles)
        self._invalidate_sticky_area()

    def paintEvent(self, event):
        super().paintEvent(event)
        rows = self._sticky_rows()
        if not rows:
            self._sticky_painted_h = 0
            return
        viewport = self.viewport()
        width = viewport.width()
        base = self._sticky_background()
        painter = QPainter(viewport)
        try:
            # Deepest first, so a row being pushed up slides under its
            # parent's pinned row rather than over it.
            bottom = max(top + height for _, top, height in rows)
            below = self.itemFromIndex(QTreeWidget.indexAt(self, QPoint(1, bottom)))
            provider = self.collapsed_marker_provider
            mark_last = provider is not None and len(tuple(provider())) > 4 and bool(tuple(provider())[4])
            for i in range(len(rows) - 1, -1, -1):
                item, top, height = rows[i]
                if mark_last and i == len(rows) - 1:
                    self._last_pinned_marked = self._ancestors_hiding_rows(item, rows, below)
                shown_next = rows[i + 1][0] if i + 1 < len(rows) else below
                painter.fillRect(QRect(0, top, width, height), base)
                self._sticky_painting = (item, shown_next)
                try:
                    self._paint_sticky_row(painter, item, top, height)
                finally:
                    self._sticky_painting = None
                    self._last_pinned_marked = ()
            # Separator line under the pinned rows, the whole width of the
            # list (Settings: Separator line color/thickness).
            _e, _m, _p, sep_hex, sep_px = self._sticky_settings()
            if sep_px > 0:
                painter.fillRect(QRect(0, bottom, width, sep_px), QColor(sep_hex))
        finally:
            painter.end()
        self._sticky_painted_h = bottom + sep_px

    def _paint_sticky_row(self, painter, item, top, height):
        """Paints `item`'s row at y=`top`: what QTreeView::drawRow does for
        a row, minus its one catch -- drawRow takes the row's indentation
        (and alternate-row shading) from an internal "row being drawn now"
        counter that only its own paint loop sets, so called from here it
        indented a pinned row like whichever row Qt happened to paint last
        (the names jumping about on every hover repaint). Here the
        indentation comes from the item's own depth instead. Columns in
        their on-screen order, each: row background, then for the Name
        column the indentation area (background + our drawBranches guide
        lines/arrow), then the delegate's cell."""
        header = self.header()
        selection = self.selectionModel()
        style = self.style()
        index0 = self.indexFromItem(item, 0)
        depth = len(self._ancestor_chain(item))
        indent_w = self.indentation() * (depth + (1 if self.rootIsDecorated() else 0))
        focused = self.hasFocus()
        current = self.currentIndex()
        cursor = self.viewport().mapFromGlobal(QCursor.pos())
        hovered = (self.viewport().underMouse() and top <= cursor.y() < top + height
                   and 0 <= cursor.x() < self.viewport().width())
        columns = [header.logicalIndex(v) for v in range(header.count())]
        columns = [c for c in columns if not header.isSectionHidden(c)]
        for n, column in enumerate(columns):
            index = index0.sibling(index0.row(), column)
            if not index.isValid():
                continue
            position = self.columnViewportPosition(column)
            col_w = header.sectionSize(column)
            opt = QStyleOptionViewItem()
            self.initViewItemOption(opt)
            opt.showDecorationSelected = True  # whole rows are selected
            if len(columns) == 1:
                opt.viewItemPosition = QStyleOptionViewItem.OnlyOne
            elif n == 0:
                opt.viewItemPosition = QStyleOptionViewItem.Beginning
            elif n == len(columns) - 1:
                opt.viewItemPosition = QStyleOptionViewItem.End
            else:
                opt.viewItemPosition = QStyleOptionViewItem.Middle
            if selection is not None and selection.isSelected(index):
                opt.state |= QStyle.State_Selected
            if focused and current == index:
                opt.state |= QStyle.State_HasFocus
            if hovered:
                opt.state |= QStyle.State_MouseOver
            opt.palette.setCurrentColorGroup(
                QPalette.Active if opt.state & QStyle.State_Active else QPalette.Inactive)
            if column == 0:
                branches = QRect(position, top, indent_w, height)
                clip = branches.width() > col_w
                if clip:
                    painter.save()
                    painter.setClipRect(QRect(position, top, col_w, height), Qt.IntersectClip)
                show_dec = opt.showDecorationSelected
                opt.showDecorationSelected = bool(style.styleHint(
                    QStyle.SH_ItemView_ShowDecorationSelected, opt, self))
                opt.features |= QStyleOptionViewItem.HasDecoration
                opt.rect = branches
                style.drawPrimitive(QStyle.PE_PanelItemViewRow, opt, painter, self)
                opt.features &= ~QStyleOptionViewItem.HasDecoration
                state = opt.state
                opt.state &= ~QStyle.State_Selected
                opt.rect = QRect(position + indent_w, top, col_w - indent_w, height)
                style.drawPrimitive(QStyle.PE_PanelItemViewRow, opt, painter, self)
                opt.state = state
                opt.showDecorationSelected = show_dec
                if self.indentation():
                    self.drawBranches(painter, branches, index0)
                if clip:
                    painter.restore()
            else:
                state = opt.state
                opt.state &= ~QStyle.State_Selected
                opt.rect = QRect(position, top, col_w, height)
                style.drawPrimitive(QStyle.PE_PanelItemViewRow, opt, painter, self)
                opt.state = state
            delegate = self.itemDelegateForIndex(index) or self.itemDelegate()
            delegate.paint(painter, opt, index)

    def _sticky_select(self, item, modifiers):
        """Selects a pinned folder's row (Ctrl toggles it, Shift extends the
        selection from the current row to it)."""
        if modifiers & Qt.ShiftModifier and self._shift_anchor() is not None:
            self._drag_select_click(item, modifiers & ~Qt.ControlModifier)
            return
        index = self.indexFromItem(item, 0)
        selection = self.selectionModel()
        if modifiers & Qt.ControlModifier:
            flags = QItemSelectionModel.Toggle | QItemSelectionModel.Rows
        else:
            flags = QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows
        selection.select(index, flags)
        selection.setCurrentIndex(index, QItemSelectionModel.NoUpdate)

    def _sticky_click(self, item, modifiers):
        """A click on a pinned row: scroll back to that folder and select it
        (never collapsing it). A double-click then lands on its real row."""
        self.scrollTo(self.indexFromItem(item, 0), QAbstractItemView.PositionAtTop)
        self._sticky_select(item, modifiers)
        self._sticky_clicked = item

    def mouseReleaseEvent(self, event):
        press = self._file_press
        if press is not None and event.button() == Qt.LeftButton:
            # On a selected row, but not dragged: a plain click.
            self._file_press = None
            if press["qt"]:
                super().mouseReleaseEvent(event)
                return
            if press["sticky"]:
                self._sticky_click(press["item"], press["modifiers"])
            else:
                self._drag_select_click(press["item"], press["modifiers"])
            event.accept()
            return
        state = self._dsel
        if state is not None and event.button() == Qt.LeftButton:
            self._dsel = None
            self._dsel_timer.stop()
            if state.get("row") and not state["active"]:
                super().mouseReleaseEvent(event)  # an ordinary click
                return
            if not state["active"]:
                if state.get("sticky"):
                    self._sticky_click(state["anchor"], state["modifiers"])
                elif state["on_arrow"]:
                    # The expand arrow: opens/closes on release (so a drag
                    # starting on it selects instead of expanding).
                    item = state["anchor"]
                    item.setExpanded(not item.isExpanded())
                elif state["ancestor"] is not None:
                    # Clicking a guide line jumps to its owning folder,
                    # the top level's to the start of the list.
                    if state["ancestor"] is TOP_LEVEL:
                        self.scrollToTop()
                    else:
                        self._reveal_ancestor(state["ancestor"])
                else:
                    self._drag_select_click(state["anchor"], state["modifiers"])
            event.accept()
            return
        if self._sticky_swallow_release:
            self._sticky_swallow_release = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        clicked, self._sticky_clicked = self._sticky_clicked, None
        if clicked is not None and event.button() == Qt.LeftButton:
            # On a pinned row: opens its folder, whatever row the first
            # click's scrolling has put here (Qt didn't see that click).
            event.accept()
            self.itemDoubleClicked.emit(clicked, 0)
            return
        if self._sticky_hit(event.position().toPoint()) is not None:
            # Still on a pinned row (its folder couldn't be scrolled to
            # that spot): the first press already selected it.
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _ancestor_chain(self, item) -> list:
        """This item's ancestors, root-most first (chain[0] is the
        top-level ancestor, chain[-1] is the immediate parent) -- built
        once per item rather than re-walking parent() once per
        indentation level, since a row with N ancestors needs to look
        up all N of them (see drawBranches). chain[level] is exactly
        the item that owns the guide line drawn at that level for any
        row descended from it."""
        chain = []
        node = item.parent()
        while node is not None:
            chain.append(node)
            node = node.parent()
        chain.reverse()
        return chain

    def _line_settings(self):
        """The color provider's current values as a 16-tuple (enabled,
        thickness, steps, color1, color2, reverse, hover_color,
        hover_opacity, line_style, tick_enabled, tick_files,
        tick_files_left, tick_file_length, tick_folders,
        tick_folders_left, tick_folder_length), or None without a
        provider. A provider that predates line styles (8 values) reads
        as straight, one that predates tick marks as ticks off."""
        provider = self.indent_color_provider
        if provider is None:
            return None
        values = tuple(provider())
        style = int(values[8]) if len(values) > 8 else LINE_STYLE_STRAIGHT
        if len(values) >= 16:
            ticks = (bool(values[9]), bool(values[10]), bool(values[11]), int(values[12]),
                     bool(values[13]), bool(values[14]), int(values[15]))
        else:
            ticks = (False, True, False, 0, False, True, 0)
        if len(values) >= 19:
            # (selected folders thicker, the increase, hovered line thicker)
            sel = (bool(values[16]), int(values[17]), bool(values[18]))
        else:
            sel = (False, 0, False)
        return values[:8] + (style,) + ticks + sel

    def _effective_thickness(self, owner, thickness, indent, sel_enabled, sel_increase,
                             hover_thick=False):
        """Width of the guide line owned by `owner`: `thickness`, plus
        Highlight's "Line thickness increase" when the owning folder is
        selected (it is expanded if its line is drawn) with "Selected
        folders indentation line thickness" on, or when it is the hovered
        line with the hover "Line thickness increase" on. Capped so the
        line never reaches the next indentation level. Tick marks and
        collapsed markers on the line follow this width."""
        if sel_increase > 0 and ((sel_enabled and owner is not TOP_LEVEL and owner.isSelected())
                                 or (hover_thick and owner is self._hover_ancestor)):
            return max(thickness, min(thickness + int(sel_increase), indent - 1))
        return thickness

    def selectionChanged(self, selected, deselected):
        super().selectionChanged(selected, deselected)
        # The lines of a folder's descendants change with its selection.
        self.viewport().update()

    def _row_line_context(self, item, index):
        """(ancestor chain, first_child, next_depth) for the row at
        `index` -- what _line_kind needs to decide how each guide line
        passes through this row. Both come from the view's own visible
        row order (indexAbove/indexBelow), so hidden/filtered rows and
        collapsed folders are accounted for automatically, and it costs
        O(depth) per row instead of scanning siblings.
        first_child: the row directly above is this row's parent, i.e.
        this is the first visible row of the parent's contents (at the top
        level: the first row of all).
        next_depth: depth of the next visible row (-1 if none)."""
        chain = self._ancestor_chain(item)
        above = self.indexAbove(index)
        if chain:
            first_child = above.isValid() and self.itemFromIndex(above) is item.parent()
        else:
            first_child = not above.isValid()
        next_depth = -1
        below = self.indexBelow(index)
        if below.isValid():
            next_depth = 0
            node = below.parent()
            while node.isValid():
                next_depth += 1
                node = node.parent()
        return chain, first_child, next_depth

    def _line_at(self, pos):
        """Returns (owning_ancestor_item, level) for the indentation
        guide line under `pos` -- (TOP_LEVEL, -1) for the top level's --, or (None, None) if `pos` isn't over any
        row's guide-line area -- that includes the row's own
        expand/collapse arrow column (level == depth) and everything to
        its right (the item's own icon/text), which must fall through
        to Qt's normal click/hover handling rather than being claimed
        here. Shared by mouseMoveEvent (hover) and mousePressEvent
        (click-to-reveal) so the two always agree on hit area -- what
        lights up on hover is exactly what's clickable."""
        settings = self._line_settings()
        if settings is not None and not settings[0]:
            # Indentation lines switched off in Settings: nothing is
            # drawn, so nothing should hover-highlight or be clickable
            # either.
            return None, None
        style = settings[8] if settings is not None else LINE_STYLE_STRAIGHT
        item = self.itemAt(pos)
        if item is None:
            return None, None
        index = self.indexFromItem(item)
        chain, first_child, next_depth = self._row_line_context(item, index)
        depth = len(chain)
        owners = [TOP_LEVEL, *chain]  # level L's is owners[L + 1]
        indent = self.indentation()
        x = pos.x()
        shifted = style != LINE_STYLE_STRAIGHT
        half = _line_shift(indent)
        thickness = 1
        if settings is not None:
            thickness = max(1, min(int(settings[1]), indent - 1))
        # The row's own arrow column starts at depth * indent in the
        # straight style, so everything from there rightwards (its
        # arrow, then its icon/text) is never a guide line -- checked
        # first, since the last guide line's hit band (below) would
        # otherwise reach into the left half of that arrow column. In
        # the diagonal/curved styles the arrow sits in the right half of
        # its column, after the line's own shifted position (see
        # drawBranches), so that's where the cut-off moves to.
        if shifted and settings is not None:
            thickness = self._effective_thickness(
                owners[-1], thickness, indent, settings[16], settings[17], settings[18])
        arrow_left = depth * indent + (half + thickness if shifted else 0)
        if depth == 0 and not shifted:
            # Nothing to the left of the top level's straight line, so it
            # gets a bit of the column it borders instead: half of it, or a
            # narrow strip beside an expand arrow.
            expandable = self.model().hasChildren(index)
            arrow_left = max(thickness, indent // 4) if expandable else max(thickness, indent // 2)
        if x >= arrow_left:
            return None, None
        if not shifted:
            # Level L's line is drawn at (L + 1) * indent (see
            # drawBranches -- the boundary between its owner's arrow
            # column and its owner's name), so its hit band is that x
            # +/- indent // 2: the same "indent"-wide band the line has
            # always had, just centered on where the line now actually
            # is. Shifting by indent // 2 before dividing is what
            # centers it.
            level = (x + indent // 2) // indent - 1
            if depth == 0:
                level = -1
            if level < -1 or level >= depth:
                return None, None
            return owners[level + 1], level
        # Shifted styles: each line's x now depends on where in its row
        # the cursor is, so take the line that's nearest at this y (its
        # band is the same indent-wide one, centered on its current x).
        rect = self.visualItemRect(item)
        top, bottom = rect.top(), rect.bottom() + 1
        frac = 0.5 if bottom <= top else min(1.0, max(0.0, (pos.y() - top) / (bottom - top)))
        best = None
        for level in range(-1, depth):
            kind = _line_kind(level, depth, first_child, next_depth)
            line_x = (level + 1) * indent + half * _line_shift_fraction(kind, frac)
            low = line_x - indent // 2
            if low <= x < low + indent:
                dist = abs(x - line_x)
                if best is None or dist < best[0]:
                    best = (dist, level)
        if best is None:
            return None, None
        return owners[best[1] + 1], best[1]

    # ------------------------------------------- drag-select (indent area)

    def _drag_tolerance(self) -> float:
        provider = self.drag_tolerance_provider
        try:
            return float(provider()) if provider is not None else 10.0
        except Exception:
            return 10.0

    def _indent_area_item(self, pos):
        """(row, on_arrow) when `pos` is left of a row's icon and name --
        its indentation area (where its ancestors' guide lines run) or its
        own expand-arrow column, top-level rows included -- else (None,
        False). `on_arrow`: in the arrow column of a row that can expand
        (a click there toggles it on release, see mouseReleaseEvent). The
        arrow column starts where _line_at's guide-line area ends, so
        every clickable guide line is inside the area."""
        item = self.itemAt(pos)
        if item is None:
            return None, False
        text_left = self.visualItemRect(item).left()
        if pos.x() >= text_left:
            return None, False
        depth = 0
        parent = item.parent()
        while parent is not None:
            depth += 1
            parent = parent.parent()
        indent = self.indentation()
        arrow_left = depth * indent
        settings = self._line_settings()
        if depth and settings is not None and settings[0]:
            style = settings[8] if len(settings) > 8 else LINE_STYLE_STRAIGHT
            if style != LINE_STYLE_STRAIGHT:
                thickness = max(1, min(int(settings[1]), indent - 1))
                if len(settings) > 17:
                    chain = self._ancestor_chain(item)
                    if chain:
                        thickness = self._effective_thickness(
                            chain[-1], thickness, indent, settings[16], settings[17], settings[18])
                arrow_left += _line_shift(indent) + thickness
        expandable = (item.childCount() > 0
                      or item.childIndicatorPolicy() == QTreeWidgetItem.ShowIndicator)
        return item, bool(expandable and pos.x() >= min(arrow_left, text_left - indent))

    def _rows_between(self, a, b) -> list:
        """Every visible row from `a` to `b` (either order), inclusive."""
        if a is b:
            return [a]
        if self.visualItemRect(a).top() > self.visualItemRect(b).top():
            a, b = b, a
        rows = [a]
        item = a
        while item is not None and item is not b:
            item = self.itemBelow(item)
            if item is not None:
                rows.append(item)
        return rows if rows[-1] is b else [a, b]

    def _select_rows(self, rows, base: "QItemSelection | None" = None):
        """Makes the selection `rows` (whole rows), plus `base` if given."""
        model = self.model()
        last_col = max(0, self.columnCount() - 1)
        selection = QItemSelection()
        for item in rows:
            index = self.indexFromItem(item, 0)
            selection.select(index, index.siblingAtColumn(last_col))
        if base is not None and not base.isEmpty():
            selection.merge(base, QItemSelectionModel.Select)
        self.selectionModel().select(selection, QItemSelectionModel.ClearAndSelect)

    def _drag_select_row_at(self, y: int):
        """The row a drag-select at viewport y reaches: the row there, or
        the first/last row when y is above/below them. Inside the pinned
        (sticky) rows it counts as the first row under them."""
        top = self._sticky_painted_h or 0
        y = max(int(y), top + 1)
        item = self.itemAt(QPoint(1, y))
        if item is not None:
            return item
        if y >= self.viewport().height():
            item = self.itemAt(QPoint(1, self.viewport().height() - 2))
        if item is None:
            # Below the last row: the last visible row of the list.
            count = self.topLevelItemCount()
            item = self.topLevelItem(count - 1) if count else None
            while item is not None and item.isExpanded() and item.childCount():
                item = item.child(item.childCount() - 1)
        return item

    def _drag_select_update(self):
        state = self._dsel
        if state is None:
            return
        if state["anchor"] is None:
            # Pressed below the last row: nothing until the pointer reaches
            # the rows, then from the last row up.
            if self.itemAt(QPoint(1, state["pos"].y())) is None:
                return
            state["anchor"] = self._drag_select_row_at(self.viewport().height())
        current = self._drag_select_row_at(state["pos"].y())
        if current is None or current is state["current"]:
            return
        state["current"] = current
        self._select_rows(self._rows_between(state["anchor"], current), state["base"])
        auto_scroll = self.hasAutoScroll()
        self.setAutoScroll(False)
        try:
            self.selectionModel().setCurrentIndex(self.indexFromItem(current, 0),
                                                  QItemSelectionModel.NoUpdate)
        finally:
            self.setAutoScroll(auto_scroll)

    def _drag_select_autoscroll(self):
        """While a drag-select is held above the rows (or the pinned ones)
        or below them: scroll that way, faster the further out, and let
        the selection follow."""
        state = self._dsel
        if state is None or not state["active"]:
            self._dsel_timer.stop()
            return
        y = state["pos"].y()
        # A drag started on a pinned row scrolls up only once the pointer
        # leaves the top of the list (not while it's still in the pinned rows).
        top = 0 if state.get("sticky") else (self._sticky_painted_h or 0)
        bottom = self.viewport().height()
        if y < top:
            dy = -(1 + (top - y) // 8)
        elif y >= bottom:
            dy = 1 + (y - bottom) // 8
        else:
            return
        bar = self.verticalScrollBar()
        step = max(1, bar.singleStep()) if self.verticalScrollMode() != QAbstractItemView.ScrollPerItem else 1
        bar.setValue(bar.value() + dy * step)
        state["current"] = None  # same y, new row under it
        self._drag_select_update()

    def range_anchor_item(self):
        """The row last pressed without Shift, or None."""
        index = self._range_anchor
        if index is None or not index.isValid():
            return None
        return self.itemFromIndex(self.model().index(index.row(), index.column(), index.parent()))

    def set_range_anchor_item(self, item):
        self._range_anchor = None if item is None else QPersistentModelIndex(self.indexFromItem(item, 0))

    def select_items(self, items):
        """Add `items` to the selection in one go, neighbouring rows as one
        range (much faster than one by one for thousands of rows)."""
        rows = {}
        for item in items:
            index = self.indexFromItem(item, 0)
            parent = index.parent()
            rows.setdefault(parent.internalId() if parent.isValid() else None, (parent, []))[1].append(index.row())
        model = self.model()
        last_column = self.columnCount() - 1
        selection = QItemSelection()
        for parent, numbers in rows.values():
            numbers.sort()
            start = previous = numbers[0]
            for row in numbers[1:] + [None]:
                if row is None or row != previous + 1:
                    selection.select(model.index(start, 0, parent), model.index(previous, last_column, parent))
                    start = row
                previous = row
        self.selectionModel().select(selection, QItemSelectionModel.Select)

    def _shift_anchor(self):
        """The row a Shift range starts at: the one last pressed without
        Shift while it is still selected, else the current row."""
        item = self.range_anchor_item()
        if item is not None and item.isSelected():
            return item
        return self.currentItem()

    def _drag_select_click(self, item, modifiers):
        """A press and release in the indentation area that didn't move
        far enough to be a drag (and wasn't on a guide line): selects the
        row the way a click on it always did -- Ctrl toggles it, Shift
        extends from the current row, otherwise it alone is selected."""
        selection = self.selectionModel()
        index = self.indexFromItem(item, 0)
        if modifiers & Qt.ControlModifier:
            selection.select(index, QItemSelectionModel.Toggle | QItemSelectionModel.Rows)
        elif modifiers & Qt.ShiftModifier and self._shift_anchor() is not None:
            self._select_rows(self._rows_between(self._shift_anchor(), item))
            return
        else:
            selection.select(index, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        selection.setCurrentIndex(index, QItemSelectionModel.NoUpdate)

    def mouseMoveEvent(self, event):
        press = self._file_press
        if press is not None:
            delta = event.position().toPoint() - press["press"]
            if math.hypot(delta.x(), delta.y()) >= self._drag_tolerance():
                self._file_press = None
                self.startDrag(Qt.CopyAction | Qt.MoveAction)
            event.accept()
            return
        state = self._dsel
        if state is not None:
            pos = event.position().toPoint()
            state["pos"] = pos
            if not state["active"]:
                delta = pos - state["press"]
                if math.hypot(delta.x(), delta.y()) < self._drag_tolerance():
                    event.accept()
                    return
                state["active"] = True
                if self._hover_ancestor is not None:
                    self._hover_ancestor = None
                    self.viewport().update()
                self._dsel_timer.start()
            self._drag_select_update()
            event.accept()
            return
        super().mouseMoveEvent(event)
        ancestor, _ = self._line_at(event.position().toPoint())
        if ancestor is not self._hover_ancestor:
            self._hover_ancestor = ancestor
            self.viewport().update()
        elif self._sticky_painted_h:
            # The hovered row may be (or have been) a pinned one, whose
            # real row is off-screen where Qt's hover repaint goes.
            self._invalidate_sticky_area()

    def mousePressEvent(self, event):
        self._sticky_swallow_release = False
        self._sticky_clicked = None
        hit = self._sticky_hit(event.position().toPoint())
        if event.button() == Qt.RightButton:
            # A right-click never changes the selection (2026-12-20): the
            # right-click menu acts on the selection, the clicked spot only
            # decides where Paste / New Folder go. On a pinned (sticky) row the menu is about that folder,
            # not the real row hidden underneath (see
            # ContextMenuMixin._show_flv_context_menu).
            self._menu_item = hit[0] if hit is not None else None
            if hit is not None:
                self._sticky_swallow_release = True
            event.accept()
            return
        if hit is not None and event.button() != Qt.LeftButton:
            # Right/middle press on a pinned row: select the folder (if it
            # isn't already) without scrolling, so the right-click menu that
            # follows is about it. Not handed to Qt, which would test the
            # expand arrow of the real row hidden underneath.
            index = self.indexFromItem(hit[0], 0)
            selection = self.selectionModel()
            if not selection.isSelected(index):
                selection.select(index, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
            auto_scroll = self.hasAutoScroll()
            self.setAutoScroll(False)
            try:
                selection.setCurrentIndex(index, QItemSelectionModel.NoUpdate)
            finally:
                self.setAutoScroll(auto_scroll)
            self._sticky_swallow_release = True
            event.accept()
            return
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            if not event.modifiers() & Qt.ShiftModifier:
                pressed = hit[0] if hit is not None else self.itemAt(QPoint(1, pos.y()))
                self._range_anchor = (QPersistentModelIndex(self.indexFromItem(pressed, 0))
                                      if pressed is not None else None)
            if self._file_drag_press(event, hit[0] if hit is not None else None):
                event.accept()
                return
            if hit is not None:
                # A pinned row: a drag from here selects rows, like
                # anywhere else in the list; only a click (released within
                # the drag tolerance) scrolls back to the folder and selects
                # it -- on release (see mouseReleaseEvent).
                ctrl = bool(event.modifiers() & Qt.ControlModifier)
                self._dsel = {
                    "press": pos, "pos": pos, "anchor": hit[0], "ancestor": None,
                    "on_arrow": False, "sticky": True,
                    "base": QItemSelection(self.selectionModel().selection()) if ctrl else None,
                    "modifiers": event.modifiers(), "active": False, "current": None,
                }
                event.accept()
                return
            area_item, on_arrow = self._indent_area_item(pos)
            if area_item is not None:
                # A press left of a row's icon and name (its indentation
                # area or its expand arrow): a drag from here selects
                # rows (Ctrl adds to the selection) rather than starting a
                # drag'n'drop; a click on a guide line still jumps to its
                # folder, and a click elsewhere selects the row as before
                # -- both decided on release (see mouseReleaseEvent).
                # Consumed here, so Qt's own select/drag handling never
                # starts.
                ancestor, _ = self._line_at(pos)
                if ancestor is TOP_LEVEL:
                    on_arrow = False
                ctrl = bool(event.modifiers() & Qt.ControlModifier)
                self._dsel = {
                    "press": pos, "pos": pos, "anchor": area_item,
                    "ancestor": None if on_arrow else ancestor, "on_arrow": on_arrow,
                    "base": QItemSelection(self.selectionModel().selection()) if ctrl else None,
                    "modifiers": event.modifiers(), "active": False, "current": None,
                }
                event.accept()
                return
            # A row's name/columns, or below the last row (2026-12-23): Qt
            # selects as on any press, but moving on from here drag-selects.
            # Ctrl adds to the selection as it was, Shift goes on from the
            # row its range starts at.
            modifiers = event.modifiers()
            ctrl = bool(modifiers & Qt.ControlModifier)
            base = QItemSelection(self.selectionModel().selection()) if ctrl else None
            anchor = self.itemAt(QPoint(1, pos.y()))
            if modifiers & Qt.ShiftModifier and not ctrl:
                anchor = self._shift_anchor() or anchor
            super().mousePressEvent(event)
            self._dsel = {
                "press": pos, "pos": pos, "anchor": anchor, "ancestor": None,
                "on_arrow": False, "row": True, "base": base,
                "modifiers": modifiers, "active": False, "current": None,
            }
            return
        super().mousePressEvent(event)

    def _file_drag_press(self, event, pinned) -> bool:
        """A left press on the name/columns of a selected row (`pinned`: the
        pinned row under the pointer, if any) is the start of dragging the
        selected files -- if the pointer then moves (see mouseMoveEvent);
        released in place it is the click it always was. On a row that isn't
        selected, or in the indentation area, a drag selects instead. True
        when this press is one of those."""
        pos = event.position().toPoint()
        item = pinned or self.itemAt(pos)
        if item is None or not item.isSelected() or getattr(self, "items_not_draggable", False):
            return False
        if pos.x() < self.visualItemRect(item).left():
            return False
        # Without Ctrl/Shift Qt gets the press and the release: it keeps the
        # selection until the release, and a double-click needs its press.
        to_qt = pinned is None and not event.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier)
        if to_qt:
            super().mousePressEvent(event)
        self._file_press = {"press": pos, "item": item, "sticky": pinned is not None,
                            "modifiers": event.modifiers(), "qt": to_qt}
        return True

    def _reveal_ancestor(self, ancestor):
        """Scrolls just enough to bring `ancestor`'s own row into view,
        anchored at the top of the viewport -- e.g. when its guide line
        is clicked further down the tree, after scrolling has carried
        the folder itself off the top. Only scrolls if the row isn't
        already fully on-screen, so clicking a line whose folder is
        already visible doesn't yank the current scroll position
        around for no reason."""
        rect = self.visualItemRect(ancestor)
        viewport_height = self.viewport().height()
        # With sticky scroll on, a row tucked under the pinned rows counts
        # as off-screen too, and "top" means just below the rows pinned
        # above it (see scrollTo).
        if rect.top() < self._sticky_target_top(ancestor) or rect.bottom() > viewport_height:
            self.scrollToItem(ancestor, QAbstractItemView.PositionAtTop)

    def scrollToItem(self, item, hint=QAbstractItemView.EnsureVisible):
        # QTreeWidget::scrollToItem calls QTreeView::scrollTo by its full
        # name, skipping our scrollTo override -- so the sticky-scroll
        # placement (below the pinned rows) never happened for it, e.g.
        # when clicking an indentation line. Routed through scrollTo here,
        # which covers every Python caller of scrollToItem in the app.
        if item is None:
            return
        self.scrollTo(self.indexFromItem(item, 0), hint)

    def leaveEvent(self, event):
        if self._hover_ancestor is not None:
            self._hover_ancestor = None
            self.viewport().update()
        super().leaveEvent(event)

    def _paint_selected_indent_tint(self, painter, rect, index):
        """Gives the indentation area of a selected row (this `rect`,
        everything left of the name, where the guide lines and expand
        arrows go) the same treatment _SelectionColorDelegate gives the
        cells to its right: the tree's normal row color tinted toward the
        selection color by Settings -> Treeview -> Selection
        opacity. Qt fills that area itself with the flat Highlight color
        -- at full strength, i.e. ignoring the opacity -- before calling
        drawBranches, so this paints over that fill; everything
        drawBranches draws goes on top of it. An unselected row: nothing
        to do. (At 100% the tint is the flat Highlight color anyway.)"""
        selection = self.selectionModel()
        if selection is None or not selection.isSelected(index):
            return
        delegate = self.itemDelegateForColumn(0) or self.itemDelegate()
        get_tint = getattr(delegate, "selection_tint", None)
        if get_tint is None:
            return
        tint_hex, opacity_pct = get_tint()
        if not tint_hex:
            return
        # Unlike a cell, this area never carries a diff-tag background,
        # so it always blends from the plain list background.
        base_hex = self.palette().color(QPalette.Base).name()
        painter.fillRect(rect, _press_blend(base_hex, tint_hex, opacity_pct / 100.0))

    def _paint_hash_fill_indent(self, painter, rect, index):
        """The indentation area's share of a row's hash progress fill (see
        custom_widgets.hash_fill_for): the same left-to-right fraction as the
        cells, measured over the whole viewport width."""
        fill = hash_fill_for(self, index)
        if fill is None:
            return
        fraction, fill_hex = fill
        base_hex = self.palette().color(QPalette.Base).name()
        selection = self.selectionModel()
        if selection is not None and selection.isSelected(index):
            delegate = self.itemDelegateForColumn(0) or self.itemDelegate()
            get_tint = getattr(delegate, "selection_tint", None)
            tint_hex, opacity_pct = get_tint() if get_tint else (None, 100)
            if tint_hex:
                base_hex = _press_blend(base_hex, tint_hex, opacity_pct / 100.0).name()
                fill_hex = _press_blend(fill_hex, tint_hex, opacity_pct / 100.0).name()
        paint_hash_fill(painter, self, rect, fraction, base_hex, fill_hex)

    def drawBranches(self, painter, rect, index):
        """Replaces Qt's native branch painting (previously just QSS
        border-image tiles set on QTreeView::branch -- see the removed
        UiBuilderMixin._tree_branch_stylesheet) with hand-drawn guide
        lines, one per ancestor depth, colored per the Settings tab's
        Indentation Line Colors group and shaded toward a hover color
        for whichever line the cursor is currently nearest -- the
        whole line, i.e. every row descended from that same ancestor,
        not just the row directly under the cursor (see
        mouseMoveEvent/_ancestor_chain). QSS branch selectors have no
        way to target a line based on cursor proximity or per-depth
        color, so this needed to move to real painting either way.

        Still responsible for the expand/collapse arrow itself (Qt
        normally draws that as part of the same native branch paint
        this replaces) -- drawn last, in its own rightmost column, via
        the style's own PE_IndicatorBranch so it still matches the
        active Qt style rather than being hand-drawn from scratch.

        No more has-siblings/adjoins-item "T"/"L" connector shapes --
        just one line per ancestor depth through the whole height of
        this row, which is what makes uniform per-depth/hover coloring
        possible without hand-tracking sibling geometry too.

        Line style (Settings -> Indentation Line -> Line style):
        straight is a plain vertical line at the left edge of the
        column after its owner's arrow column. Diagonal/curved/S-curve
        lines
        keep that same x where they start and end, but sit half an
        indentation further right for the rows in between: they slide
        out over the first row under their folder, run straight, and
        slide back over the last visible row of the folder's contents
        (a folder with a single visible row underneath gets a ">"/")"
        tip instead). Each row only draws its own piece (see
        _line_kind), and the pieces meet at the row edges, so nothing
        needs to be remembered between rows. In those two styles every
        row's arrow moves to the right half of its column (past that
        line) as well.

        Tick marks (Settings -> Indentation Line -> Line style ->
        Enable Tick Marks): a short horizontal tick from the parent's
        guide line towards each row, in that line's color (hover blend
        included) and thickness, at the vertical middle of the row.
        Files and folders are switched on, sided (left or right of the
        line) and sized independently. A folder's own expand arrow is
        drawn over its tick, so a right-hand folder tick runs behind
        it. The tick joins the line wherever it really is on that row
        in the active line style (see _line_path/_tick_rects), so it
        meets the straight line, the slides, the curves and the
        single-row tips alike."""
        item = self.itemFromIndex(index)
        if item is not None:
            self._paint_selected_indent_tint(painter, rect, index)
            self._paint_hash_fill_indent(painter, rect, index)
        settings = self._line_settings()
        if item is None or settings is None:
            return
        (enabled, thickness, steps, color1, color2, reverse,
         hover_color, hover_opacity, style, tick_enabled, tick_files,
         tick_files_left, tick_file_length, tick_folders,
         tick_folders_left, tick_folder_length,
         sel_enabled, sel_increase, hover_thick) = settings
        chain, first_child, next_depth = self._row_line_context(item, index)
        depth = len(chain)
        indent = self.indentation()
        # Never wider than the gap between two neighboring lines, or
        # they'd merge into each other -- the Settings tab's thickness
        # spin box is capped the same way, this just keeps a value
        # loaded from a file (or a later indentation decrease) safe too.
        thickness = max(1, min(int(thickness), indent - 1))
        half = _line_shift(indent)
        shifted = bool(enabled) and style in (LINE_STYLE_DIAGONAL,) + _CURVED_STYLES
        # Each line's folder, outermost first: owners[0] is the top level's
        # line, at the left edge.
        owners = [TOP_LEVEL, *chain]
        # Per-level line widths: a line whose owning folder is selected
        # (and expanded, as it has visible rows below it) is thicker by
        # the highlight increase, never past the next indentation level.
        widths = [self._effective_thickness(owner, thickness, indent, sel_enabled, sel_increase,
                                            hover_thick)
                  for owner in owners]
        # Collapsed marker on the line next to this row's folder (its
        # parent's line, level depth - 1), if any -- see _collapsed_marker_for.
        marker = self._collapsed_marker_for(item, index) if enabled else None
        # "Mark all lines": every line on the row gets it, not only the one
        # right next to the folder.
        marker_all = (marker is not None and self.collapsed_marker_provider is not None
                      and len(tuple(self.collapsed_marker_provider())) > 3
                      and bool(tuple(self.collapsed_marker_provider())[3]))
        # "Mark all lines on the Sticky scroll separator line" and "Mark
        # hidden items": each line for itself.
        lines_marked = []
        if enabled:
            lines_marked = [*self._last_pinned_marked, *self._lines_with_hidden_items(item, chain, next_depth)]
        if marker is None and lines_marked:
            line_marker = int(tuple(self.collapsed_marker_provider())[2])
        else:
            line_marker = marker
        # The font's line height: what every marker is sized from.
        marker_unit = QFontMetricsF(self.font()).height() if line_marker is not None else 16.0
        if enabled:
            painter.save()
            if shifted:
                # Only the slanted/curved pieces need it (vertical runs
                # are whole-pixel rectangles either way).
                painter.setRenderHint(QPainter.Antialiasing, True)
            y1, y2 = rect.top(), rect.bottom() + 1
            parent_color = None
            for level in range(-1, depth):  # -1: the top level's
                owner = owners[level + 1]
                base_color = _indent_wheel_color(color1, color2, steps, level + 1, reverse)
                line_w = widths[level + 1]
                if owner is self._hover_ancestor:
                    base_color = _press_blend(
                        base_color.name(), hover_color, hover_opacity / 100.0,
                    )
                if level == depth - 1:
                    # The immediate parent's line (hover blend and all):
                    # the color of this row's file tick, below.
                    parent_color = base_color
                # At the boundary between this ancestor's own arrow
                # column and its name (i.e. the left edge of the
                # column to its right), rather than centered under
                # its arrow -- so each line starts directly below the
                # beginning of the folder name it belongs to. Derived
                # purely from `indent`, so it follows the Settings
                # tab's Indentation spin box at any value.
                x = rect.left() + indent * (level + 1)
                if (marker is not None and (level == depth - 1 or marker_all)
                        or any(owner is a for a in lines_marked)):
                    # The line is drawn as usual except for a band in the
                    # middle of the row, where the marker goes instead.
                    height = y2 - y1
                    band_top = y1 + int(round(height * (1 - _MARKER_BAND) / 2))
                    band_bottom = y2 - int(round(height * (1 - _MARKER_BAND) / 2))
                    kind = _line_kind(level, depth, first_child, next_depth) if shifted else "mid"
                    def line_x(y):
                        if not shifted:
                            return x
                        frac = (y - y1) / height if height else 0.5
                        return x + half * _line_shift_fraction(kind, frac)
                    painter.save()
                    clip = QRegion(QRect(rect.left(), y1, rect.width(), band_top - y1))
                    clip = clip.united(QRect(rect.left(), band_bottom, rect.width(), y2 - band_bottom))
                    painter.setClipRegion(clip, Qt.IntersectClip)
                    self._paint_line_piece(painter, base_color, line_w, x, half, shifted,
                                           kind, style, y1, y2)
                    painter.restore()
                    # Sized from the font (marker_unit), never so wide that
                    # it reaches the neighbouring indentation line.
                    _paint_collapsed_marker(
                        painter, base_color, line_w, line_marker,
                        line_x(band_top) + line_w / 2.0, band_top,
                        line_x(band_bottom) + line_w / 2.0, band_bottom,
                        max(1.5, min(indent / 2.0 - line_w, marker_unit * 0.25)),
                        marker_unit,
                    )
                    continue
                if not shifted:
                    # Leftmost pixel column always at x (where the line
                    # has always been), so a thicker line grows to the
                    # right.
                    painter.fillRect(QRect(x, y1, line_w, y2 - y1), base_color)
                    continue
                kind = _line_kind(level, depth, first_child, next_depth)
                if kind == "mid":
                    painter.fillRect(QRect(x + half, y1, line_w, y2 - y1), base_color)
                else:
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(base_color)
                    painter.drawPolygon(_shifted_line_polygon(
                        kind, style, x, half, line_w, y1, y2,
                    ))
            if tick_enabled and parent_color is not None:
                is_dir = bool(index.sibling(index.row(), 0).data(IS_DIR_ROLE))
                wanted, left_side, length = (
                    (tick_folders, tick_folders_left, tick_folder_length) if is_dir
                    else (tick_files, tick_files_left, tick_file_length)
                )
                if wanted and length > 0:
                    height = y2 - y1
                    # Level depth-1's line is the one at x0 = this row's
                    # own arrow column's left edge (see the loop above);
                    # a tick on the left of it must also know where the
                    # line one level further out is (none at the top level).
                    x0 = rect.left() + indent * depth
                    has_outer = depth >= 1
                    path = outer_path = None
                    if shifted:
                        path = _line_path(
                            _line_kind(depth - 1, depth, first_child, next_depth),
                            style, half, height,
                        )
                        if left_side and has_outer:
                            outer_path = _line_path(
                                _line_kind(depth - 2, depth, first_child, next_depth),
                                style, half, height,
                            )
                    for tick in _tick_rects(
                        path, outer_path, has_outer, x0, indent, widths[-1], length,
                        left_side, y1, y2,
                        bar=widths[-1],
                    ):
                        painter.fillRect(tick, parent_color)
            painter.restore()
        # This item's own expand/collapse arrow, in the rightmost
        # indentation column (i.e. at its own depth). Decided by the
        # model's own hasChildren(index) -- the exact same test Qt's
        # native drawBranches, and QTreeView's own click-to-expand
        # hit-testing, both use -- rather than childCount() > 0: that
        # one only sees real child items, but hasChildren also honors
        # QTreeWidgetItem.setChildIndicatorPolicy (ShowIndicator = "draw
        # an arrow even though there are no children yet", i.e. a
        # lazily-populated folder that hasn't been expanded/populated
        # once). Using childCount() here made such a folder still
        # *expand* on a click before its name (Qt's own hit-testing
        # said it had children) while drawing no arrow for it until
        # that first expansion actually added real children.
        if self.model().hasChildren(index):
            # Diagonal/curved: the parent's line now runs through the
            # middle of this column, so the arrow gets the part of the
            # column to its right instead of the whole width.
            arrow_shift = (half + widths[-1]) if shifted else 0
            opt = QStyleOptionViewItem()
            opt.rect = QRect(
                rect.left() + indent * depth + arrow_shift, rect.top(),
                max(1, indent - arrow_shift), rect.height(),
            )
            opt.state = QStyle.State_Enabled | QStyle.State_Item | QStyle.State_Children
            if item.isExpanded():
                opt.state |= QStyle.State_Open
            self.style().drawPrimitive(QStyle.PE_IndicatorBranch, opt, painter, self)

    @staticmethod
    def _paint_line_piece(painter, color, line_w, x, half, shifted, kind, style, y1, y2):
        """One row's piece of a guide line, as drawBranches' loop draws it."""
        if not shifted:
            painter.fillRect(QRect(x, y1, line_w, y2 - y1), color)
        elif kind == "mid":
            painter.fillRect(QRect(x + half, y1, line_w, y2 - y1), color)
        else:
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawPolygon(_shifted_line_polygon(kind, style, x, half, line_w, y1, y2))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_name_column()
        self.stickyRoomChanged.emit()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.FontChange:
            self.stickyRoomChanged.emit()

    def sticky_room_rows(self, pct: int) -> int:
        """How many rows "Max height" `pct` (% of the list's height) has
        room for at the list's current height and row height -- what
        _sticky_cap allows while sticky scroll is on."""
        if pct <= 0:
            return 0
        return max(0, int(self.viewport().height() * pct / 100.0) // self._sticky_row_height())

    def _on_section_resized(self, index, old_size, new_size):
        if index != 0:
            self._fit_name_column()

    def _fit_name_column(self):
        """Keep the Name column filling any leftover width (and shrinking,
        text elided, when the window gets smaller), while the other columns
        stay at whatever width the user set for them."""
        header = self.header()
        count = self.columnCount()
        if count < 2:
            return
        other_width = sum(header.sectionSize(i) for i in range(1, count))
        min_width = 80
        available = self.viewport().width() - other_width
        header.resizeSection(0, max(min_width, available))

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def _internal_drop_plan(self, event):
        """For a drag that started in one of the app's own file lists (either
        pane, or this one): (paths, target folder or "" for this pane's own
        root, move) when dropping here would do something, else None.

        A plain drop moves within one pane and copies across panes (whatever
        drives they are on); Ctrl copies, Shift moves (Shift wins if both are
        held). Dropped on a folder row the items go into that folder, on a
        file row into that file's folder, anywhere else into the pane's own
        folder."""
        modifiers = event.modifiers()
        if modifiers & Qt.ShiftModifier:
            move = True
        elif modifiers & Qt.ControlModifier:
            move = False
        else:
            move = event.source() is self
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if not paths:
            return None
        item = self.itemAt(event.position().toPoint())
        target = ""
        if item is not None:
            path = item.data(0, PATH_ROLE)
            if path:
                target = path if item.data(0, IS_DIR_ROLE) else os.path.dirname(path)
        dest = target or self.root_folder()
        if not dest:
            return None
        norm = os.path.normpath
        # Never onto itself or into its own subtree; a move also skips
        # what is already in that folder (nothing to do). A copy into its
        # own folder is left to Paste's name-conflict question.
        paths = [p for p in paths
                 if norm(p) != norm(dest)
                 and not norm(dest).startswith(norm(p) + os.sep)
                 and not (move and norm(os.path.dirname(p)) == norm(dest))]
        if not paths:
            return None
        return paths, target, move

    def root_folder(self) -> str:
        """The pane's own folder (set by the owner via root_folder_getter)."""
        getter = getattr(self, "root_folder_getter", None)
        return getter() if getter else ""

    def dragMoveEvent(self, event):
        if not event.mimeData().hasUrls():
            return
        if isinstance(event.source(), DirDropTreeWidget):
            plan = self._internal_drop_plan(event)
            if plan is None:
                event.ignore()
                return
            event.setDropAction(Qt.MoveAction if plan[2] else Qt.CopyAction)
            event.accept()
            return
        event.acceptProposedAction()

    def dropEvent(self, event):
        source = event.source()
        if isinstance(source, DirDropTreeWidget):
            plan = self._internal_drop_plan(event)
            if plan is None:
                event.ignore()
                return
            paths, target, move = plan
            # Accepted as a copy whatever the action: the originals are
            # only ever removed by the move itself, never by the drag.
            event.setDropAction(Qt.CopyAction)
            event.accept()
            self.pathsDropped.emit(paths, target, move, source)
            return
        urls = event.mimeData().urls()
        if len(urls) == 1:
            path = urls[0].toLocalFile()
            if _droppable(path):
                self.directoryDropped.emit(path)
                event.acceptProposedAction()
                return
        event.ignore()

    def startDrag(self, supportedActions):
        items = self.selectedItems()
        if not items or getattr(self, "items_not_draggable", False):
            return  # (a snapshot's items don't exist on disk)
        urls = [QUrl.fromLocalFile(p) for p in
                (item.data(0, PATH_ROLE) for item in items) if p]
        if not urls:
            return
        mime = QMimeData()
        mime.setUrls(urls)
        drag = QDrag(self)
        drag.setMimeData(mime)
        result = drag.exec(Qt.CopyAction | Qt.MoveAction, Qt.CopyAction)
        if self.after_drag:
            self.after_drag(result)

