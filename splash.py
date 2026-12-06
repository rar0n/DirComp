"""
StartupSplash: the small window shown while the app starts -- the app's
name, author and version, what is being done right now, and a progress bar
that moves one step per startup stage (see UiBuilderMixin._startup_step,
called from main.py, _build_ui and _build_settings_tab).

Shown before the main window exists, so it can't use the saved theme (the
settings aren't loaded yet): a fixed, neutral dark look.

It is repainted directly (repaint()), never through the event loop: running
the event loop while the main window is half built would deliver that
window's own posted events (layout requests, single-shot timers) early.
"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import QApplication, QLabel, QProgressBar, QVBoxLayout, QWidget


class StartupSplash(QWidget):
    _STYLE = """
        QWidget#StartupSplash { background: #2b2b2b; border: 1px solid #5a5a5a; }
        QLabel { color: #e0e0e0; background: transparent; }
        QLabel#SplashSubtitle, QLabel#SplashStatus { color: #a8a8a8; }
        QProgressBar { border: 1px solid #5a5a5a; background: #1e1e1e; height: 10px; }
        QProgressBar::chunk { background: #4682DC; }
    """

    def __init__(self, title: str, subtitle: str, steps: int):
        """`steps`: how many step() calls to expect -- the bar is full after
        that many (more only stretch the bar's range)."""
        super().__init__(None, Qt.SplashScreen | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setObjectName("StartupSplash")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(self._STYLE)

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
        self.setFixedWidth(440)

    def show_centered(self):
        """Shows it in the middle of the primary screen and paints it once
        through the event loop -- the only time that's done, before the
        main window exists (the window must be mapped before repaint()
        can draw it)."""
        self.adjustSize()
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            self.move(area.center().x() - self.width() // 2, area.center().y() - self.height() // 2)
        self.show()
        QApplication.processEvents()

    def step(self, text: str):
        """One startup stage begins: `text` is what is being done now."""
        value = self._bar.value() + 1
        if value > self._bar.maximum():
            self._bar.setMaximum(value)
        self._bar.setValue(value)
        self._status.setText(text)
        self.repaint()

    def finish(self):
        """Full bar, then gone -- once the main window is up."""
        self._bar.setValue(self._bar.maximum())
        self.repaint()
        self.close()
        self.deleteLater()
