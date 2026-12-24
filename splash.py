"""
StartupSplash: the small window shown while the app starts -- the app's
name, author and version, what is being done right now, and a progress bar
that moves one step per startup stage (see UiBuilderMixin._startup_step,
called from main.py, _build_ui and _build_settings_tab), and creeps on
inside a stage while long work calls custom_widgets.busy_tick() (tick():
also answers Cancel).

Drawn in the saved theme's colors, read straight from the settings file
before the app exists (settings_ops.read_startup_colors): GUI text and
background, group border, progress bar.

It is repainted directly (repaint()), not through the event loop: running
the event loop while the main window is half built would deliver that
window's own posted events (layout requests, single-shot timers) early.
One exception is right after it is shown, before the main window exists --
see show_centered; the other is Cancel.

Cancel (top right, 2026-12-24, from Sleeplog Visualizer) quits at once:
nothing is saved, and the process ends right there (_check_cancel). For its
click to arrive, step() and tick() run the event loop briefly with _HoldBack
installed: timer, layout-request and input events for anything but the
splash are eaten (an unfired timer fires again on a later pass, and layouts
are requested again when the window is shown), so the half-built main window
gets no layout passes, timers or clicks early.
"""

import math
import os
import sys
import time

from PySide6.QtCore import QEvent, QEventLoop, QObject, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QWindow
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)


class _HoldBack(QObject):
    """App-wide event filter while step() runs the event loop: eats timer
    and layout-request events meant for anything but the splash (see the
    module docstring), lets the rest (the Cancel click) through."""

    # Timers and layout passes of the half-built window, and any input to it
    # (a click on the main window while it is still being set up would run
    # its handlers in the middle of a step).
    _HELD = (QEvent.Timer, QEvent.LayoutRequest, QEvent.MouseButtonPress,
             QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick, QEvent.MouseMove,
             QEvent.Wheel, QEvent.KeyPress, QEvent.KeyRelease, QEvent.ShortcutOverride)

    def __init__(self, splash: "StartupSplash"):
        super().__init__()
        self.splash = splash

    def eventFilter(self, obj, event):
        if event.type() in self._HELD:
            # Input reaches the splash's native window (a QWindow, outside
            # the widget tree) before its widgets: that window is the
            # splash's too, or its Cancel click would be eaten there.
            if isinstance(obj, QWindow):
                return obj is not self.splash.windowHandle()
            w = obj
            while w is not None and w is not self.splash:
                w = w.parent() if isinstance(w, QObject) else None
            return w is None
        return False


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

    # The bar has this many units per step, so tick() can move it inside a
    # step; and tick() does its work at most this often (seconds).
    _UNITS = 100
    _TICK_EVERY = 0.04
    # Within a step the bar creeps toward the next step's start (never
    # reaching it): this many seconds to cover about 63% of the way.
    _CREEP_S = 0.8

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
            QPushButton {{ color: {fg}; background: {colors["bar_bg"]};
                           border: 1px solid {colors["border"]}; padding: 2px 10px; }}
            QPushButton:hover {{ border-color: {colors["bar"]}; }}
        """)
        self._painted = False
        self._shown_at = None
        self._cancelled = False
        self._hold_back = _HoldBack(self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(8)
        title_label = QLabel(title)
        title_font = QFont(self.font())
        title_font.setPointSizeF(title_font.pointSizeF() * 1.6)
        title_font.setBold(True)
        title_label.setFont(title_font)
        top = QHBoxLayout()
        top.addWidget(title_label)
        top.addStretch(1)
        self._cancel = QPushButton("Cancel")
        self._cancel.setToolTip("Stop starting and quit (nothing is saved).")
        self._cancel.setFocusPolicy(Qt.NoFocus)
        self._cancel.clicked.connect(self._on_cancel)
        top.addWidget(self._cancel, 0, Qt.AlignTop)
        layout.addLayout(top)
        subtitle_label = QLabel(subtitle)
        subtitle_label.setObjectName("SplashSubtitle")
        layout.addWidget(subtitle_label)
        layout.addSpacing(10)
        self._status = QLabel("Starting...")
        self._status.setObjectName("SplashStatus")
        layout.addWidget(self._status)
        self._bar = QProgressBar()
        self._bar.setTextVisible(False)
        self._bar.setRange(0, max(1, steps) * self._UNITS)
        self._bar.setValue(0)
        self._step_no = 0
        self._step_started = time.monotonic()
        self._last_tick = 0.0
        layout.addWidget(self._bar)
        # Fixed (so a long status line can't stretch it mid-start), but at
        # least as wide as the title needs at this font size.
        margins = layout.contentsMargins()
        self.setFixedWidth(max(480, title_label.sizeHint().width() + self._cancel.sizeHint().width()
                               + margins.left() + margins.right() + 36))

    def _on_cancel(self):
        self._cancelled = True

    def _check_cancel(self):
        """Quit now if Cancel was clicked. os._exit, not sys.exit: a step can
        run inside a Qt signal handler (a saved setting that rebuilds the
        window), where an exception doesn't reach main(), and taking the
        half-built window apart would only take time. Nothing has been
        opened or written yet, and DirComp has no threads or processes of
        its own, so nothing is left running."""
        if self._cancelled:
            self.close()
            for stream in (sys.stdout, sys.stderr):
                if stream is not None:  # None under pythonw
                    stream.flush()
            os._exit(0)

    def _poll(self):
        """Run the event loop briefly for the Cancel button only (timers and
        layout requests of other windows held back), then quit if clicked."""
        app = QApplication.instance()
        app.installEventFilter(self._hold_back)
        try:
            QApplication.processEvents(QEventLoop.AllEvents, 10)
        finally:
            app.removeEventFilter(self._hold_back)
        self._check_cancel()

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
        self._check_cancel()

    def step(self, text: str):
        """One startup stage begins: `text` is what is being done now. The
        bar shows the stages before it as done; tick() moves it on inside
        this one."""
        self._step_no += 1
        value = (self._step_no - 1) * self._UNITS
        if value + self._UNITS > self._bar.maximum():
            self._bar.setMaximum(value + self._UNITS)
        self._bar.setValue(value)
        self._step_started = time.monotonic()
        self._status.setText(text)
        self.repaint()
        self._poll()
        self._last_tick = time.monotonic()

    def tick(self):
        """Called often from long work inside a step (custom_widgets.busy_tick,
        set up by main.py): at most every _TICK_EVERY seconds, the bar creeps
        on within the step and Cancel is answered."""
        now = time.monotonic()
        if now - self._last_tick < self._TICK_EVERY:
            return
        self._last_tick = now
        share = 1.0 - math.exp(-(now - self._step_started) / self._CREEP_S)
        base = max(self._step_no - 1, 0) * self._UNITS
        value = base + int(share * 0.95 * self._UNITS)
        if value != self._bar.value():
            self._bar.setValue(value)
            self._bar.repaint()
        self._poll()
        self._last_tick = time.monotonic()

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
                end = time.monotonic() + remaining
                while time.monotonic() < end:  # short naps, so Cancel still answers
                    time.sleep(min(0.05, max(end - time.monotonic(), 0.0)))
                    self._poll()
                return remaining
        self._poll()
        return 0.0

    def finish(self):
        """Gone -- once the main window is up. (A Cancel clicked while the
        window was first drawn still counts.)"""
        self._check_cancel()
        from custom_widgets import set_busy_hook
        set_busy_hook(None)
        self.close()
        self.deleteLater()
