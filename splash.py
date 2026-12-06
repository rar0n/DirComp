"""
StartupSplash: the small window shown while the app starts -- the app's
name, author and version, what is being done right now, and a progress bar
that moves one step per startup stage (see UiBuilderMixin._startup_step,
called from main.py, _build_ui and _build_settings_tab).

Drawn in the saved theme's colors, read straight from the settings file
before the app exists (settings_ops.read_startup_colors): GUI text and
background, group border, progress bar.

It is repainted directly (repaint()), never through the event loop: running
the event loop while the main window is half built would deliver that
window's own posted events (layout requests, single-shot timers) early.
The one exception is right after it is shown, before the main window
exists -- see show_centered.
"""

import time

from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication
from PySide6.QtWidgets import QApplication, QLabel, QProgressBar, QVBoxLayout, QWidget


def _mix(a: str, b: str, share_of_b: float) -> str:
    """Hex color `share_of_b` of the way from `a` to `b`."""
    ca, cb = QColor(a), QColor(b)
    t = max(0.0, min(1.0, share_of_b))
    return QColor(
        round(ca.red() + (cb.red() - ca.red()) * t),
        round(ca.green() + (cb.green() - ca.green()) * t),
        round(ca.blue() + (cb.blue() - ca.blue()) * t),
    ).name()


class StartupSplash(QWidget):
    # Longest it waits, after show(), for the window to really be on screen
    # (mapped, exposed and painted) before going on regardless.
    _SHOW_TIMEOUT = 1.0
    # Shortest time it stays up, counted from when it was first painted, so
    # it is seen even when startup is quick (see wait_min_visible).
    MIN_VISIBLE = 0.6

    def __init__(self, title: str, subtitle: str, steps: int, colors: dict):
        """`steps`: how many step() calls to expect -- the bar is full after
        that many (more only stretch the bar's range). `colors`: see
        settings_ops.read_startup_colors (fg, bg, border, bar, bar_bg)."""
        super().__init__(None, Qt.SplashScreen | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setObjectName("StartupSplash")
        self.setAttribute(Qt.WA_StyledBackground, True)
        fg, bg = colors["fg"], colors["bg"]
        dim = _mix(fg, bg, 0.35)  # secondary text: a bit toward the background
        self.setStyleSheet(f"""
            QWidget#StartupSplash {{ background: {bg}; border: 1px solid {colors["border"]}; }}
            QLabel {{ color: {fg}; background: transparent; }}
            QLabel#SplashSubtitle, QLabel#SplashStatus {{ color: {dim}; }}
            QProgressBar {{ border: 1px solid {colors["border"]}; background: {colors["bar_bg"]}; height: 10px; }}
            QProgressBar::chunk {{ background: {colors["bar"]}; }}
        """)
        self._painted = False
        self._shown_at = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(8)
        title_label = QLabel(title)
        title_font = QFont(self.font())
        title_font.setPointSizeF(title_font.pointSizeF() * 1.6)
        title_font.setBold(True)
        title_label.setFont(title_font)
        layout.addWidget(title_label)
        subtitle_label = QLabel(subtitle)
        subtitle_label.setObjectName("SplashSubtitle")
        layout.addWidget(subtitle_label)
        layout.addSpacing(10)
        self._status = QLabel("Starting...")
        self._status.setObjectName("SplashStatus")
        layout.addWidget(self._status)
        self._bar = QProgressBar()
        self._bar.setTextVisible(False)
        self._bar.setRange(0, max(1, steps))
        self._bar.setValue(0)
        layout.addWidget(self._bar)
        # Fixed (so a long status line can't stretch it mid-start), but at
        # least as wide as the title needs at this font size.
        margins = layout.contentsMargins()
        self.setFixedWidth(max(480, title_label.sizeHint().width() + margins.left() + margins.right() + 24))

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._painted:
            self._painted = True
            self._shown_at = time.monotonic()

    def show_centered(self):
        """Shows it in the middle of the primary screen and runs the event
        loop until it is really on screen -- mapped by the window manager,
        exposed and painted -- or _SHOW_TIMEOUT has passed. Done before the
        main window exists, so no other window's events can run early.
        (A single event-loop pass wasn't enough: on a compositing desktop
        only the empty window outline appeared before the main window
        replaced it.)"""
        self.adjustSize()
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            self.move(area.center().x() - self.width() // 2, area.center().y() - self.height() // 2)
        self.show()
        self.raise_()
        deadline = time.monotonic() + self._SHOW_TIMEOUT
        while time.monotonic() < deadline:
            QApplication.processEvents(QEventLoop.AllEvents, 20)
            handle = self.windowHandle()
            if self._painted and handle is not None and handle.isExposed():
                break
            time.sleep(0.005)
        # One more frame's time for a compositor to put the painted window
        # on screen.
        QApplication.processEvents(QEventLoop.AllEvents, 20)
        time.sleep(0.03)
        if self._shown_at is None:
            self._shown_at = time.monotonic()

    def step(self, text: str):
        """One startup stage begins: `text` is what is being done now."""
        value = self._bar.value() + 1
        if value > self._bar.maximum():
            self._bar.setMaximum(value)
        self._bar.setValue(value)
        self._status.setText(text)
        self.repaint()

    def wait_min_visible(self):
        """Holds startup until it has been up for MIN_VISIBLE seconds (with
        a full bar), so it can be seen even when startup is quick. Called
        before the main window is shown; sleeps rather than running the
        event loop, for the reason in the module docstring. Returns the
        seconds it held (0.0 if startup took long enough on its own)."""
        self._bar.setValue(self._bar.maximum())
        self.repaint()
        if self._shown_at is not None:
            remaining = self.MIN_VISIBLE - (time.monotonic() - self._shown_at)
            if remaining > 0:
                time.sleep(remaining)
                return remaining
        return 0.0

    def finish(self):
        """Gone -- once the main window is up."""
        self.close()
        self.deleteLater()
