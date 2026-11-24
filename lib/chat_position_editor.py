"""Qt editor for the persisted 1920×1080 chat layout."""

import math
import queue
import re
import sys
import threading
from pathlib import Path

from lib.i18n import install_qml_translation, tr

from PySide6.QtCore import QByteArray, QPointF, QRectF, QSettings, QSignalBlocker, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor, QCursor, QFont, QFontDatabase, QFontMetricsF, QIcon, QImage, QKeySequence, QLinearGradient, QPainter, QPen,
    QShortcut, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument, QTextImageFormat, QTextOption,
)
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QLabel, QLayout, QMessageBox, QPushButton, QScrollArea, QSlider,
    QSizePolicy, QSpinBox, QToolTip, QVBoxLayout, QWidget,
)

if __package__:
    from .chat_position_gui import (
        DEFAULT_POSITION, PRIORITIES, PRIORITY_HELP, PRIORITY_LABELS, get_default_priority,
        get_positions_config_path, load_chat_position, save_chat_position,
    )
    from .chat_position_preview import get_stream_preview, read_local_frame
    from .qt_window_fit import WorkAreaFit
    from .windows_tray import set_windows_app_identity
else:
    from chat_position_gui import (
        DEFAULT_POSITION, PRIORITIES, PRIORITY_HELP, PRIORITY_LABELS, get_default_priority,
        get_positions_config_path, load_chat_position, save_chat_position,
    )
    from chat_position_preview import get_stream_preview, read_local_frame
    from qt_window_fit import WorkAreaFit
    from windows_tray import set_windows_app_identity


FRAME_W, FRAME_H = 1920, 1080
ACCENT = "#a674ff"
PRESETS = (
    ("Справа сверху", (1520, 20, 380, 720)),
    ("Справа снизу", (1520, 460, 380, 600)),
    ("Слева сверху", (20, 20, 380, 720)),
    ("Слева снизу", (20, 460, 380, 600)),
    ("Сайдбар справа", (1540, 0, 380, 1080)),
    ("Сайдбар слева", (0, 0, 380, 1080)),
    ("Снизу по центру", (720, 640, 480, 420)),
)
ASSETS = Path(__file__).resolve().parent / "assets"
SAMPLE_BADGES = ("sub", "vip", "mod")
EMOTE_TOKEN = re.compile(r"(\b(?:Smile|Wave|Sparkle)\b)")
SAMPLE = (
    ("sub", "Reader_01", "#65a9ff", "Добрый вечер, чат! 😊"),
    ("vip", "Viewer_02", "#ffb347", "Успели к самому началу!"),
    ("mod", "Helper_03", "#4ee7a0", "Привет! Не спойлерим, пожалуйста."),
    ("", "Viewer_04", "#b58aff", "Вот это момент! ✨"),
    ("sub", "Reader_05", "#52cede", "Кто видел прошлый эфир? Я только что зашёл. Расскажите, чем закончился последний раунд."),
    ("vip", "Viewer_06", "#ee80bb", "Звук отличный."),
    ("", "Viewer_07", "#d0db9c", "Ещё одну катку!"),
    ("mod", "Helper_08", "#8cbdf8", "Спасибо, что заглянули! 👋"),
    ("sub", "Reader_09", "#e6a08f", "Вот это тайминг! ✨"),
    ("", "Viewer_10", "#acaabc", "Хорошего стрима!"),
)


def _preview_font():
    font_dir = ASSETS / "preview_fonts"
    family = "Segoe UI"
    for filename in ("Inter-Regular.ttf", "Inter-Bold.ttf"):
        font_id = QFontDatabase.addApplicationFont(str(font_dir / filename))
        families = QFontDatabase.applicationFontFamilies(font_id)
        if families:
            family = families[0]
    return family

DARK_STYLE = """
QDialog, QScrollArea, QWidget#editorContent { background: #141318; color: #f5f1fa; }
QWidget { font-family: "Segoe UI"; font-size: 13px; }
QLabel, QCheckBox { color: #f5f1fa; }
QLabel#heading { font-size: 20px; font-weight: 650; }
QLabel#section { font-weight: 650; }
QLabel#muted { color: #bbb0c7; }
QLabel#helpBadge {
    color: #c6b2fa; background: #2b2438; border: 1px solid #483a5c; border-radius: 8px;
    font-size: 11px; font-weight: 700; min-width: 16px; max-width: 16px; min-height: 16px; max-height: 16px;
    qproperty-alignment: AlignCenter;
}
QLabel#helpBadge:hover { color: #ffffff; background: #6f3fc8; border-color: #9368d9; }
QLabel#coordinates { color: #c6b2fa; font-family: Consolas; }
QFrame#panel { background: #211e28; border: 1px solid #383140; border-radius: 10px; }
QPushButton, QComboBox, QSpinBox {
    color: #f5f1fa; background: #2a2533; border: 1px solid #383140; border-radius: 6px;
    padding: 5px 10px; min-height: 20px;
}
QPushButton:hover, QComboBox:hover { background: #332b40; border-color: #554667; }
QPushButton:focus, QComboBox:focus, QSpinBox:focus { border-color: #a674ff; }
QPushButton#save { background: #6f3fc8; color: #fff; border-color: #9368d9; font-weight: 650; }
QPushButton#save:hover { background: #824cde; }
QPushButton:disabled, QComboBox:disabled, QSpinBox:disabled { color: #81798c; }
QComboBox QAbstractItemView {
    background: #2a2533; color: #f5f1fa; selection-background-color: #4b376d; padding: 3px;
}
QSlider::groove:horizontal { height: 4px; background: #41364f; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #a674ff; border-radius: 2px; }
QSlider::handle:horizontal {
    width: 13px; height: 13px; margin: -5px 0; border-radius: 6px; background: #c3a5ff;
}
QScrollArea { border: none; }
"""


def _bounded(value, minimum, maximum):
    return max(minimum, min(maximum, value))


def _snap(value, minimum, maximum, targets):
    """Return the clamped value and a guide position when a valid target is near."""
    value = _bounded(value, minimum, maximum)
    for target, guide in targets:
        if minimum <= target <= maximum and abs(value - target) < 14:
            return target, guide
    return value, None


def _move_axis(position, extent, delta, frame):
    end = frame - extent
    return _snap(position + delta, 0, end, (
        (0, 0), (end, frame), (20, 20), (end - 20, frame - 20), (end // 2, frame // 2),
    ))


def _resize_axis(position, extent, delta, frame, direction, minimum):
    end = position + extent
    targets = ((0, 0), (frame, frame), (20, 20), (frame - 20, frame - 20))
    if direction < 0:
        start, guide = _snap(position + delta, 0, end - minimum, targets)
        return start, end - start, guide
    if direction > 0:
        edge, guide = _snap(end + delta, position + minimum, frame, targets)
        return position, edge - position, guide
    return position, extent, None


class ChatPreview(QWidget):
    boxChanged = Signal(tuple)
    guidesChanged = Signal(bool)

    def __init__(self, position, parent=None):
        super().__init__(parent)
        self.setMinimumSize(290, 170)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(tr("Область предпросмотра чата"))
        self.setMouseTracking(True)
        self.background = QImage()
        self.opacity = position["opacity"]
        self.font_size = position["font_size"]
        self.outline = position["outline"]
        self.side_panel = str(position["layout"]).lower() == "side"
        self.box = tuple(position[key] for key in ("x", "y", "width", "height"))
        self.minimum_w = min(220, self.box[2])
        self.minimum_h = min(200, self.box[3])
        self.guides_visible = False
        self.snap_guides = (None, None)
        self.drag = None
        self.document = QTextDocument(self)
        self.document.setDocumentMargin(0)
        option = self.document.defaultTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document.setDefaultTextOption(option)
        self.outline_document = None
        self.document_key = None
        self.badge_placements = []
        self.font_family = _preview_font()
        self.emotes = {image.stem: QImage(str(image)) for image in (ASSETS / "preview_emotes").glob("*.png")}
        badge_dir = ASSETS / "preview_badges"
        self.badges = {name: QImage(str(badge_dir / f"{name}.png")) for name in SAMPLE_BADGES}

    def set_box(self, x, y, width, height):
        width = _bounded(width, self.minimum_w, FRAME_W)
        height = _bounded(height, self.minimum_h, FRAME_H)
        candidate = (
            _bounded(x, 0, FRAME_W - width), _bounded(y, 0, FRAME_H - height), width, height,
        )
        if candidate != self.box:
            self.box = candidate
            self.boxChanged.emit(candidate)
        self.update()

    def set_guides(self, enabled):
        self.guides_visible = enabled
        self.guidesChanged.emit(enabled)
        self.update()

    def _transform(self):
        frame_width = FRAME_W + (self.box[2] if self.side_panel else 0)
        scale = min(self.width() / frame_width, self.height() / FRAME_H)
        left = (self.width() - frame_width * scale) / 2
        top = (self.height() - FRAME_H * scale) / 2
        return left, top, scale

    def _chat_rect(self):
        x, y, width, height = self.box
        if self.side_panel:
            return QRectF(FRAME_W, 0, width, FRAME_H)
        return QRectF(x, y, width, height)

    @staticmethod
    def _message_format(color, bold=False):
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(color))
        if bold:
            fmt.setFontWeight(QFont.Weight.Bold)
        return fmt

    @staticmethod
    def _insert_icon(cursor, name, image, height):
        fmt = QTextImageFormat()
        fmt.setName(name)
        fmt.setHeight(height)
        fmt.setWidth(height * image.width() / image.height())
        fmt.setVerticalAlignment(QTextCharFormat.VerticalAlignment.AlignMiddle)
        cursor.insertImage(fmt)

    def _update_document(self, width, size):
        key = (width, size, self.outline)
        if key == self.document_key:
            return
        self.document_key = key
        doc = self.document
        doc.clear()
        doc.setTextWidth(width)
        font = QFont(self.font_family)
        font.setPixelSize(size)
        doc.setDefaultFont(font)
        transparent = QImage(1, 1, QImage.Format.Format_ARGB32_Premultiplied)
        transparent.fill(Qt.GlobalColor.transparent)
        for name, image in self.emotes.items():
            doc.addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), image)
        for name in self.badges:
            doc.addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), transparent)

        cursor = QTextCursor(doc)
        body = self._message_format("#ffffff")
        block = QTextBlockFormat()
        # TwitchDownloader 1.56.5 uses a 40 px section and 24 px inter-message
        # gap at 24 px font size. Wrapped lines share the same section height.
        block.setLineHeight(size * 40 // 24, QTextBlockFormat.LineHeightTypes.FixedHeight.value)
        block.setBottomMargin(size)
        cursor.setBlockFormat(block)
        badge_rows = []
        badge_height = size * 1.5
        for index, (badge, nick, color, message) in enumerate(SAMPLE * 2):
            if index:
                cursor.insertBlock(block)
            badge_image = self.badges.get(badge)
            if badge_image is not None and not badge_image.isNull():
                self._insert_icon(cursor, badge, badge_image, badge_height)
                cursor.insertText("\u00a0", body)
                badge_rows.append((cursor.block(), nick, badge_image))
            cursor.insertText(nick, self._message_format(color, bold=True))
            cursor.insertText(": ", body)
            for part in EMOTE_TOKEN.split(tr(message)):
                image = self.emotes.get(part)
                if image is not None and not image.isNull():
                    self._insert_icon(cursor, part, image, image.height() * size / 12)
                elif part:
                    cursor.insertText(part, body)

        # The inline placeholders reserve width. Align the painted badges to
        # the nickname's glyphs instead of the line box, which can include tall emotes.
        doc.size()
        font.setBold(True)
        nickname_metrics = QFontMetricsF(font)
        self.badge_placements = []
        for text_block, nickname, image in badge_rows:
            layout = text_block.layout()
            line = layout.lineAt(0)
            origin = layout.position()
            baseline = origin.y() + line.y() + line.ascent()
            center = baseline + nickname_metrics.tightBoundingRect(nickname).center().y()
            x = origin.x() + line.cursorToX(0)[0]
            width = badge_height * image.width() / image.height()
            rect = QRectF(x, center - badge_height / 2, width, badge_height)
            self.badge_placements.append((rect, image))

        if self.outline_document is not None:
            self.outline_document.deleteLater()
            self.outline_document = None
        if self.outline:
            # Qt's text outline can cover the fill of small glyphs. Paint the
            # outline as a separate pass, then draw the normal filled text.
            self.outline_document = doc.clone(self)
            outline_cursor = QTextCursor(self.outline_document)
            outline_cursor.select(QTextCursor.SelectionType.Document)
            stroke = QTextCharFormat()
            stroke.setTextOutline(QPen(Qt.GlobalColor.black, size / 12))
            outline_cursor.mergeCharFormat(stroke)
            for name in self.emotes:
                self.outline_document.addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), transparent)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        painter.fillRect(self.rect(), QColor("#100f15"))
        left, top, scale = self._transform()
        painter.translate(left, top)
        painter.scale(scale, scale)

        frame = QRectF(0, 0, FRAME_W, FRAME_H)
        if self.background.isNull():
            gradient = QLinearGradient(0, 0, FRAME_W, FRAME_H)
            gradient.setColorAt(0, QColor("#292239"))
            gradient.setColorAt(1, QColor("#1a2435"))
            painter.fillRect(frame, gradient)
            painter.setPen(QColor("#b9accd"))
            placeholder_font = QFont("Segoe UI")
            placeholder_font.setPixelSize(28)
            painter.setFont(placeholder_font)
            painter.drawText(frame, Qt.AlignmentFlag.AlignCenter, tr("Пример кадра · 1920 × 1080"))
        else:
            painter.drawImage(frame, self.background)

        if self.guides_visible:
            pen = QPen(QColor("#8e80a7"), 1, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            painter.setPen(pen)
            for x in (20, FRAME_W // 2, FRAME_W - 20):
                painter.drawLine(QPointF(x, 0), QPointF(x, FRAME_H))
            for y in (20, FRAME_H // 2, FRAME_H - 20):
                painter.drawLine(QPointF(0, y), QPointF(FRAME_W, y))

        chat = self._chat_rect()
        if self.side_panel:
            painter.fillRect(chat, QColor("#111111"))
        else:
            # Match the compositor's maximum backing attenuation of 75%.
            painter.fillRect(chat, QColor(0, 0, 0, round(255 * 0.75 * self.opacity / 100)))
        # Like the old editor, keep a 6 px legibility floor for a small window.
        size = max(self.font_size, math.ceil(6 / scale))
        padding = size // 4
        width = round(chat.width()) - 2 * padding
        if width > 0:
            self._update_document(width, size)
            content_top = chat.bottom() - size - self.document.size().height()
            painter.save()
            painter.setClipRect(chat)
            painter.translate(chat.left() + padding, content_top)
            visible = QRectF(0, chat.top() - content_top, width, chat.height())
            if self.outline_document is not None:
                self.outline_document.drawContents(painter, visible)
            self.document.drawContents(painter, visible)
            for rect, image in self.badge_placements:
                if rect.intersects(visible):
                    painter.drawImage(rect, image)
            painter.restore()

        outline = QPen(QColor(ACCENT), 2 if self.hasFocus() else 1)
        outline.setCosmetic(True)
        painter.setPen(outline)
        painter.drawRect(chat)
        if not self.side_panel:
            painter.setBrush(QColor(ACCENT))
            handle = 4 / scale
            for point in (chat.topLeft(), chat.topRight(), chat.bottomLeft(), chat.bottomRight()):
                painter.drawRect(QRectF(point.x() - handle, point.y() - handle, 2 * handle, 2 * handle))
        guide_x, guide_y = self.snap_guides
        guide_pen = QPen(QColor("#72e2cf"), 1, Qt.PenStyle.DashLine)
        guide_pen.setCosmetic(True)
        painter.setPen(guide_pen)
        if guide_x is not None:
            painter.drawLine(QPointF(guide_x, 0), QPointF(guide_x, FRAME_H))
        if guide_y is not None:
            painter.drawLine(QPointF(0, guide_y), QPointF(FRAME_W, guide_y))

    def _to_frame(self, point):
        left, top, scale = self._transform()
        return QPointF((point.x() - left) / scale, (point.y() - top) / scale)

    def _hit(self, point):
        if self.side_panel:
            return None
        rect = self._chat_rect()
        tolerance = 8 / self._transform()[2]
        if not rect.adjusted(-tolerance, -tolerance, tolerance, tolerance).contains(point):
            return None
        horizontal = -1 if abs(point.x() - rect.left()) <= tolerance else (
            1 if abs(point.x() - rect.right()) <= tolerance else 0
        )
        vertical = -1 if abs(point.y() - rect.top()) <= tolerance else (
            1 if abs(point.y() - rect.bottom()) <= tolerance else 0
        )
        return horizontal, vertical

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        point = self._to_frame(event.position())
        direction = self._hit(point)
        if direction is not None:
            self.setFocus()
            self.drag = point, self.box, direction
            event.accept()

    def mouseMoveEvent(self, event):
        point = self._to_frame(event.position())
        if self.drag is None:
            direction = self._hit(point)
            cursors = {
                None: Qt.CursorShape.ArrowCursor, (0, 0): Qt.CursorShape.SizeAllCursor,
                (-1, 0): Qt.CursorShape.SizeHorCursor, (1, 0): Qt.CursorShape.SizeHorCursor,
                (0, -1): Qt.CursorShape.SizeVerCursor, (0, 1): Qt.CursorShape.SizeVerCursor,
                (-1, -1): Qt.CursorShape.SizeFDiagCursor, (1, 1): Qt.CursorShape.SizeFDiagCursor,
                (1, -1): Qt.CursorShape.SizeBDiagCursor, (-1, 1): Qt.CursorShape.SizeBDiagCursor,
            }
            self.setCursor(cursors[direction])
            return
        origin, (x, y, width, height), (horizontal, vertical) = self.drag
        delta_x, delta_y = round(point.x() - origin.x()), round(point.y() - origin.y())
        if horizontal == vertical == 0:
            x, guide_x = _move_axis(x, width, delta_x, FRAME_W)
            y, guide_y = _move_axis(y, height, delta_y, FRAME_H)
        else:
            x, width, guide_x = _resize_axis(x, width, delta_x, FRAME_W, horizontal, self.minimum_w)
            y, height, guide_y = _resize_axis(y, height, delta_y, FRAME_H, vertical, self.minimum_h)
        self.snap_guides = (guide_x, guide_y)
        self.set_box(x, y, width, height)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.drag is not None:
            self.drag = None
            self.snap_guides = (None, None)
            self.update()

    def keyPressEvent(self, event):
        x, y, width, height = self.box
        arrows = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0),
                  Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}
        if not self.side_panel and event.key() in arrows:
            modifiers = event.modifiers()
            step = 50 if modifiers & Qt.KeyboardModifier.ControlModifier else (
                2 if modifiers & Qt.KeyboardModifier.ShiftModifier else 10
            )
            dx, dy = arrows[event.key()]
            self.set_box(x + dx * step, y + dy * step, width, height)
        elif event.key() in (Qt.Key.Key_Plus, Qt.Key.Key_Equal, Qt.Key.Key_Minus):
            step = -20 if event.key() == Qt.Key.Key_Minus else 20
            self.set_box(x, y, min(FRAME_W - x, width + step),
                         height if self.side_panel else min(FRAME_H - y, height + step))
        else:
            super().keyPressEvent(event)
            return
        event.accept()


class _HelpBadge(QLabel):
    def __init__(self, text="?", tooltip_text="", parent=None):
        super().__init__(text, parent)
        self.setObjectName("helpBadge")
        self.setCursor(Qt.CursorShape.WhatsThisCursor)
        self.tooltip_text = tooltip_text
        if tooltip_text:
            self.setToolTip(tooltip_text)

    def mousePressEvent(self, event):
        if self.tooltip_text and event.button() == Qt.MouseButton.LeftButton:
            QToolTip.showText(QCursor.pos(), self.tooltip_text, self)
        super().mousePressEvent(event)


def _label(text, name=""):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setObjectName(name)
    return label


class _ElidedLabel(QLabel):
    def __init__(self, text, name):
        super().__init__(objectName=name)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text):
        self._full_text = text
        self.setAccessibleName(text)
        self._refresh_text()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh_text()

    def _refresh_text(self):
        text = self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideRight, self.contentsRect().width())
        super().setText(text)
        self.setToolTip(self._full_text if text != self._full_text else "")


def _spin(minimum, maximum, suffix=""):
    spin = QSpinBox()
    spin.setRange(minimum, maximum)
    spin.setSuffix(suffix)
    spin.setKeyboardTracking(False)
    return spin


def _inherited_priority_text(priority):
    return tr("По умолчанию ({priority})").format(priority=tr(PRIORITY_LABELS[priority]))


def _display_position(position):
    result = dict(position)
    def numeric_value(key):
        try:
            return int(position[key])
        except (TypeError, ValueError, OverflowError):
            return DEFAULT_POSITION[key]

    for key, low, high in (("width", 2, FRAME_W), ("height", 2, FRAME_H),
                           ("opacity", 0, 100), ("font_size", 8, 28)):
        result[key] = _bounded(numeric_value(key), low, high)
    result["x"] = _bounded(numeric_value("x"), 0, FRAME_W - result["width"])
    result["y"] = _bounded(numeric_value("y"), 0, FRAME_H - result["height"])
    return result


class ChatPositionEditor(QDialog):
    MINIMUM_SIZE = QSize(440, 300)

    def __init__(self, channel_name, background_frame_path=None):
        super().__init__()
        self.setWindowFlag(Qt.WindowType.WindowMinMaxButtonsHint)
        self.channel_name = (channel_name or "").lower().strip().lstrip("#")
        self.original = load_chat_position(self.channel_name, resolve_priority=False)
        default_priority = get_default_priority()
        self.saved = dict(self.original)
        if self.saved["priority"] is None:
            self.saved["priority"] = default_priority
        self._priority_edited = False
        self._record_chat_edited = False
        position = _display_position(self.original)
        self.setWindowTitle(tr("Редактор чата · Stream & Chat Recorder"))
        self.setWindowIcon(QIcon(str(Path(__file__).resolve().parents[1] / "assets" / "icon.ico")))
        self.setStyleSheet(DARK_STYLE)
        self.resize(1110, 680)
        self.setMinimumSize(self.MINIMUM_SIZE)
        window_settings_path = Path(get_positions_config_path()).with_name("chat_editor_window.ini")
        self.window_settings = QSettings(str(window_settings_path), QSettings.Format.IniFormat, self)
        self.open_maximized = self.window_settings.value("open_maximized", False, type=bool)
        self.preview = ChatPreview(position, self)
        self.frame_results = None
        self.frame_timer = QTimer(self, interval=60)
        self.frame_timer.timeout.connect(self._read_frame)
        self._layout_mode = None
        self._build(position, default_priority)
        geometry = self.window_settings.value("geometry")
        restored = isinstance(geometry, QByteArray) and not geometry.isEmpty() and self.restoreGeometry(geometry)
        self._restored_geometry = self.normalGeometry() if restored else None
        self.setWindowState(Qt.WindowState.WindowMaximized if self.open_maximized else Qt.WindowState.WindowNoState)
        self.winId()
        self._window_fit = WorkAreaFit(self.windowHandle(), self.MINIMUM_SIZE, widget=self)
        self._arrange(self.size())
        if isinstance(background_frame_path, tuple):
            background_frame_path = background_frame_path[0]
        if background_frame_path:
            self._open_frame(background_frame_path)
        elif self.channel_name:
            self._refresh_frame()

    def _build(self, position, default_priority):
        outer = QVBoxLayout(self)
        outer.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)

        heading = QHBoxLayout()
        title = tr("Положение чата") + (f"  ·  #{self.channel_name}" if self.channel_name else "")
        title_label = _ElidedLabel(title, "heading")
        heading.addWidget(title_label, 1)
        self.coordinates = _label("", "coordinates")
        heading.addWidget(self.coordinates)
        outer.addLayout(heading)

        self._toolbar = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        frame_buttons = QHBoxLayout()
        frame_buttons.setSpacing(6)
        window_options = QHBoxLayout()
        self.refresh_button = QPushButton(tr("Обновить кадр"))
        self.refresh_button.clicked.connect(self._refresh_frame)
        self.refresh_button.setEnabled(bool(self.channel_name))
        self.file_button = QPushButton(tr("Открыть файл…"))
        self.file_button.clicked.connect(self._choose_frame)
        self.clipboard_button = QPushButton(tr("Из буфера"))
        self.clipboard_button.clicked.connect(self._paste_frame)
        self.frame_status = _ElidedLabel(tr("Пример кадра"), "muted")
        for button in (self.refresh_button, self.file_button, self.clipboard_button):
            button.setAutoDefault(False)
            frame_buttons.addWidget(button)
        frame_buttons.addStretch(1)
        window_options.addWidget(self.frame_status, 1)
        self.window_mode = QComboBox()
        self.window_mode.setAccessibleName(tr("Открытие редактора"))
        self.window_mode.setToolTip(tr("Открытие редактора. Применяется при следующем открытии."))
        self.window_mode.addItems([tr("Запоминать размер и положение"), tr("Всегда разворачивать")])
        self.window_mode.setCurrentIndex(int(self.open_maximized))
        self.window_mode.currentIndexChanged.connect(self._save_window_mode)
        window_options.addWidget(self.window_mode)
        self._toolbar.addLayout(frame_buttons)
        self._toolbar.addLayout(window_options, 1)
        outer.addLayout(self._toolbar)

        self._middle = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._middle.addWidget(self.preview, 3)
        outer.addLayout(self._middle, 1)

        self._pane = QFrame(objectName="panel")
        pane_layout = QVBoxLayout(self._pane)
        pane_layout.setContentsMargins(10, 10, 10, 10)
        scroll = QScrollArea(widgetResizable=True, objectName="editorFieldsScroll")
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea, QWidget#editorContent { background: transparent; }")
        fields = QWidget(objectName="editorContent")
        column = QVBoxLayout(fields)
        column.setContentsMargins(0, 0, 5, 0)
        column.setSpacing(10)
        scroll.setWidget(fields)
        pane_layout.addWidget(scroll)
        self._middle.addWidget(self._pane, 2)

        column.addWidget(_label(tr("Положение и размер"), "section"))
        self.preset = QComboBox()
        self.preset.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.preset.setMinimumContentsLength(12)
        self.preset.addItem(tr("Выбрать пресет"))
        self.preset.addItems([tr(name) for name, _ in PRESETS])
        self.preset.activated.connect(self._apply_preset)
        self.preset.setEnabled(not self.preview.side_panel)
        column.addWidget(self.preset)
        if self.preview.side_panel:
            note = _label(tr("Боковая панель на всю высоту кадра"), "muted")
            note.setWordWrap(True)
            column.addWidget(note)

        geometry = QFormLayout()
        geometry.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        geometry.setVerticalSpacing(8)
        geometry.setHorizontalSpacing(12)
        self.x_spin = _spin(0, FRAME_W)
        self.y_spin = _spin(0, FRAME_H)
        self.width_spin = _spin(self.preview.minimum_w, FRAME_W)
        self.height_spin = _spin(self.preview.minimum_h, FRAME_H)
        for title, spin in (("X", self.x_spin), ("Y", self.y_spin), (tr("Ширина"), self.width_spin),
                            (tr("Высота"), self.height_spin)):
            geometry.addRow(title, spin)
            spin.valueChanged.connect(self._update_box)
        column.addLayout(geometry)
        if self.preview.side_panel:
            for spin in (self.x_spin, self.y_spin, self.height_spin):
                spin.setEnabled(False)

        column.addSpacing(4)
        column.addWidget(_label(tr("Оформление чата"), "section"))
        opacity_row = QHBoxLayout()
        self.opacity = QSlider(Qt.Orientation.Horizontal)
        self.opacity.setRange(0, 100)
        self.opacity.setValue(position["opacity"])
        self.opacity.setEnabled(not self.preview.side_panel)
        self.opacity.setAccessibleName(tr("Непрозрачность подложки"))
        self.opacity_label = _label(f"{position['opacity']}%", "coordinates")
        self.opacity.valueChanged.connect(self._set_opacity)
        opacity_row.addWidget(self.opacity, 1)
        opacity_row.addWidget(self.opacity_label)
        column.addWidget(_label(tr("Непрозрачность подложки")))
        column.addLayout(opacity_row)

        styles = QFormLayout()
        styles.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        styles.setVerticalSpacing(8)
        styles.setHorizontalSpacing(12)
        self.font_size = _spin(8, 28, " px")
        self.font_size.setValue(position["font_size"])
        self.font_size.valueChanged.connect(self._set_font_size)
        styles.addRow(tr("Размер шрифта"), self.font_size)
        column.addLayout(styles)

        self.priority = QComboBox()
        self.priority.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.priority.setMinimumContentsLength(12)
        self.priority.setToolTip(tr(PRIORITY_HELP))
        self.priority.setAccessibleName(tr("Приоритет"))
        self.priority.addItem(_inherited_priority_text(default_priority))
        for priority in PRIORITIES:
            self.priority.addItem(tr(PRIORITY_LABELS[priority]), priority)
        if position["priority"] is not None:
            priority_index = self.priority.findData(position["priority"])
            if priority_index < 0:
                self.priority.addItem(str(position["priority"]), position["priority"])
                priority_index = self.priority.count() - 1
            self.priority.setCurrentIndex(priority_index)
        self.priority.activated.connect(self._mark_priority_edited)

        priority_label_widget = QWidget()
        priority_label_layout = QHBoxLayout(priority_label_widget)
        priority_label_layout.setContentsMargins(0, 0, 0, 0)
        priority_label_layout.setSpacing(4)
        priority_title = _label(tr("Приоритет"))
        self.priority_help_badge = _HelpBadge("?", tr(PRIORITY_HELP))
        self.priority_help_badge.setAccessibleName(tr("Справка о приоритете процесса"))
        priority_label_layout.addWidget(priority_title)
        priority_label_layout.addWidget(self.priority_help_badge)
        priority_label_layout.addStretch(1)

        column.addWidget(priority_label_widget)
        column.addWidget(self.priority)

        priority_hint = _label(tr("Приоритет CPU для рендера и сведения"), "muted")
        priority_hint.setWordWrap(True)
        priority_hint.setToolTip(tr(PRIORITY_HELP))
        column.addWidget(priority_hint)
        self.outline = QCheckBox(tr("Контур текста"))
        self.outline.setChecked(bool(position["outline"]))
        self.outline.toggled.connect(self._set_outline)
        column.addWidget(self.outline)

        self.record_chat = QCheckBox(tr("Записывать чат"))
        self.record_chat.setObjectName("recordChat")
        self.record_chat.setChecked(bool(position.get("record_chat", True)))
        self.record_chat.setToolTip(tr("Записывать и сводить чат Twitch для этого стримера"))
        self.record_chat.toggled.connect(self._mark_record_chat_edited)
        column.addWidget(self.record_chat)

        column.addStretch(1)

        footer = QHBoxLayout()
        guides = QCheckBox(tr("Сетка"))
        guides.toggled.connect(self.preview.set_guides)
        self.preview.guidesChanged.connect(guides.setChecked)
        footer.addWidget(guides)
        reset = QPushButton(tr("Сбросить"))
        reset.setAutoDefault(False)
        reset.clicked.connect(self._reset)
        footer.addWidget(reset)
        help_message = tr("Стрелки — сдвиг · Shift — точно · Ctrl — крупный шаг")
        self._shortcut_help = _ElidedLabel(help_message, "muted")
        guides.setToolTip(help_message)
        footer.addWidget(self._shortcut_help, 1)
        footer.addStretch(1)
        cancel = QPushButton(tr("Отмена"))
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        save = QPushButton(tr("Сохранить"), objectName="save")
        save.setDefault(True)
        save.clicked.connect(self._save)
        footer.addWidget(save)
        outer.addLayout(footer)

        QShortcut(QKeySequence("G"), self, activated=guides.toggle)
        QShortcut(QKeySequence("R"), self, activated=self._reset)
        QShortcut(QKeySequence.StandardKey.Paste, self, activated=self._paste_frame)
        self.preview.boxChanged.connect(self._sync_box)
        self._sync_box(self.preview.box)
        self.preview.setFocus()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange(event.size())

    def _arrange(self, size):
        width, height = size.width(), size.height()
        narrow = width < 710
        compact = narrow or height < 460
        stacked = width < 570 and height >= 410
        pane_width = 220 if width < 540 else 246 if narrow else 284
        mode = narrow, compact, stacked, pane_width
        if mode == self._layout_mode:
            return
        self._layout_mode = mode

        horizontal = QBoxLayout.Direction.LeftToRight
        vertical = QBoxLayout.Direction.TopToBottom
        margin_x, margin_y, spacing = (12, 9, 7) if compact else (20, 16, 12)
        self.layout().setContentsMargins(margin_x, margin_y, margin_x, margin_y)
        self.layout().setSpacing(spacing)
        self._toolbar.setDirection(vertical if narrow else horizontal)
        self._toolbar.setSpacing(6 if compact else 10)
        self._middle.setDirection(vertical if stacked else horizontal)
        self._middle.setSpacing(spacing)
        if stacked:
            self._pane.setMinimumWidth(0)
            self._pane.setMaximumWidth(self.maximumWidth())
        else:
            self._pane.setFixedWidth(pane_width)
        self.preview.setMinimumSize(QSize(150, 96) if compact else QSize(290, 170))
        self._shortcut_help.setVisible(not compact)

    def _save_window_mode(self, index):
        self.window_settings.setValue("open_maximized", index == 1)
        self.window_settings.sync()

    def done(self, result):
        normal = self.normalGeometry() if self.isMaximized() else self.geometry()
        unchanged = self._restored_geometry is not None and normal in (
            self._restored_geometry, self._window_fit.adjusted_geometry,
        )
        if self.isVisible() and not unchanged:
            self.window_settings.setValue("geometry", self.saveGeometry())
            self.window_settings.sync()
        super().done(result)

    def _sync_box(self, box):
        x, y, width, height = box
        for spin, value, maximum in (
            (self.x_spin, x, FRAME_W - width), (self.y_spin, y, FRAME_H - height),
            (self.width_spin, width, FRAME_W - x), (self.height_spin, height, FRAME_H - y),
        ):
            with QSignalBlocker(spin):
                spin.setMaximum(maximum)
                spin.setValue(value)
        if self.preview.side_panel:
            self.coordinates.setText(f"{width} × {FRAME_H} px")
        else:
            self.coordinates.setText(f"X {x}  Y {y}   ·   {width} × {height} px")

    def _update_box(self, _value):
        self.preview.set_box(self.x_spin.value(), self.y_spin.value(),
                             self.width_spin.value(), self.height_spin.value())

    def _apply_preset(self, index):
        if index > 0:
            self.preview.set_box(*PRESETS[index - 1][1])
            self.preset.setCurrentIndex(0)
            self.preview.setFocus()

    def _set_opacity(self, value):
        self.preview.opacity = value
        self.opacity_label.setText(f"{value}%")
        self.preview.update()

    def _set_font_size(self, value):
        self.preview.font_size = value
        self.preview.update()

    def _set_outline(self, enabled):
        self.preview.outline = enabled
        self.preview.update()

    def _mark_priority_edited(self):
        self._priority_edited = True

    def _mark_record_chat_edited(self):
        self._record_chat_edited = True

    def _reset(self):
        self.preview.set_box(*PRESETS[0][1])
        self.opacity.setValue(DEFAULT_POSITION["opacity"])
        self.font_size.setValue(DEFAULT_POSITION["font_size"])
        self.outline.setChecked(DEFAULT_POSITION["outline"])
        self.record_chat.setChecked(DEFAULT_POSITION.get("record_chat", True))
        self.priority.setItemText(0, _inherited_priority_text(get_default_priority()))
        self.priority.setCurrentIndex(0)
        self._mark_priority_edited()
        self._mark_record_chat_edited()

    def _set_loading(self, busy):
        self.refresh_button.setEnabled(not busy and bool(self.channel_name))

    def _queue_frame(self, loader, *args):
        # A user-selected file can replace a slow live preview request.
        self._set_loading(True)
        self.frame_status.setText(tr("Загружаем кадр…"))
        self.frame_results = results = queue.Queue(maxsize=1)

        def run():
            try:
                results.put_nowait(loader(*args))
            except Exception:
                results.put_nowait((None, tr("Кадр недоступен")))

        try:
            threading.Thread(target=run, daemon=True, name="ChatPreviewLoader").start()
        except RuntimeError:
            self.frame_timer.stop()
            self._set_loading(False)
            self.frame_status.setText(tr("Не удалось запустить загрузку кадра"))
        else:
            self.frame_timer.start()

    def _read_frame(self):
        if self.frame_results is None:
            return
        try:
            frame, status = self.frame_results.get_nowait()
        except queue.Empty:
            return
        self.frame_timer.stop()
        self.frame_results = None
        self._set_loading(False)
        if frame:
            width, height, pixels = frame
            self.preview.background = QImage(
                pixels, width, height, width * 3, QImage.Format.Format_RGB888,
            ).copy()
            self.preview.update()
        self.frame_status.setText(status)

    def _refresh_frame(self):
        self._queue_frame(get_stream_preview, self.channel_name)

    def _choose_frame(self):
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Открыть кадр или запись"), str(Path.home()),
            tr("Изображения и видео (*.png *.jpg *.jpeg *.webp *.bmp *.mp4 *.mkv *.ts *.webm *.mov);;Все файлы (*)"),
        )
        if path:
            self._open_frame(path)

    def _open_frame(self, path):
        def read_file():
            frame = read_local_frame(path)
            return frame, Path(path).name if frame else tr("Не удалось открыть кадр")
        self._queue_frame(read_file)

    def _paste_frame(self):
        image = QApplication.clipboard().image()
        if image.isNull():
            self.frame_status.setText(tr("В буфере обмена нет изображения"))
        else:
            self.frame_timer.stop()
            self.frame_results = None
            self._set_loading(False)
            self.preview.background = image
            self.preview.update()
            self.frame_status.setText(tr("Кадр из буфера обмена"))

    def _save(self):
        x, y, width, height = self.preview.box
        result = dict(x=x, y=y, width=width, height=height, layout=self.original["layout"],
                      opacity=self.opacity.value(), font_size=self.font_size.value(), outline=self.outline.isChecked())
        if self._priority_edited:
            result["priority"] = self.priority.currentData()
        if self._record_chat_edited:
            result["record_chat"] = self.record_chat.isChecked()
        try:
            save_chat_position(self.channel_name, result)
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, tr("Не удалось сохранить настройки чата"), tr(str(exc)))
            return
        self.saved = load_chat_position(self.channel_name)
        self.accept()


_owned_app = None


def edit_chat_position(channel_name, background_frame_path=None):
    """Open a modal editor, creating a QApplication for standalone CLI calls."""
    global _owned_app
    app = QApplication.instance()
    if app is None:
        set_windows_app_identity()
        _owned_app = app = QApplication([sys.argv[0]])
        app.setApplicationName("Stream & Chat Recorder")
        install_qml_translation(app)
    editor = ChatPositionEditor(channel_name, background_frame_path)
    editor.exec()
    return editor.saved
