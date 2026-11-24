"""Keep normal Qt windows inside the work area of their current screen."""

from PySide6.QtCore import QObject, QRect, QSize, QTimer
from PySide6.QtGui import QWindow


class WorkAreaFit(QObject):
    def __init__(self, window, minimum_size, *, widget=None):
        super().__init__(widget if widget is not None else window)
        self.window = window
        self.target = widget if widget is not None else window
        self.minimum_size = minimum_size
        self.adjusted_geometry = QRect()
        self.adjusted_size = QSize()
        self._screen = None
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._fit)
        window.screenChanged.connect(self._watch_screen)
        window.visibilityChanged.connect(self._schedule)
        self._watch_screen(window.screen())

    def _watch_screen(self, screen):
        if self._screen is not None:
            try:
                self._screen.availableGeometryChanged.disconnect(self._schedule)
            except (RuntimeError, TypeError):
                pass  # The screen may already have been removed.
        self._screen = screen
        if screen is not None:
            screen.availableGeometryChanged.connect(self._schedule)
        self._schedule()

    def _schedule(self, *_args):
        self._timer.start(0)

    def _fit(self):
        if self.window.visibility() != QWindow.Visibility.Windowed or self._screen is None:
            return
        bounds = self._screen.availableGeometry().marginsRemoved(self.window.frameMargins())
        if bounds.isEmpty():
            return
        current = self.target.geometry()
        self.target.setMinimumSize(self.minimum_size.boundedTo(bounds.size()))
        size = current.size().boundedTo(bounds.size()).expandedTo(self.target.minimumSize())
        x = max(bounds.left(), min(current.x(), bounds.right() - size.width() + 1))
        y = max(bounds.top(), min(current.y(), bounds.bottom() - size.height() + 1))
        fitted = QRect(x, y, size.width(), size.height())
        if fitted != current:
            self.adjusted_geometry = fitted
            if size != current.size():
                self.adjusted_size = size
            self.target.setGeometry(fitted)
