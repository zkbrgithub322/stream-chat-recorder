"""Windows notification-area icon for the desktop launcher."""

from lib.i18n import tr

import ctypes
import logging
import sys
import threading


logger = logging.getLogger(__name__)

# Existing installations used this identity for notifications, including the
# user's per-app notification preferences in Windows.
_APP_USER_MODEL_ID = "StreamChatRecorder.Desktop"


def set_windows_app_identity():
    """Set the process identity and its friendly name before creating GUI windows."""
    if sys.platform != "win32":
        return

    import winreg

    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{_APP_USER_MODEL_ID}",
            0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE,
        ) as key:
            try:
                name, _ = winreg.QueryValueEx(key, "DisplayName")
            except FileNotFoundError:
                name = None
            if name != "Stream & Chat Recorder":
                winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_EXPAND_SZ, "Stream & Chat Recorder")
    except OSError:
        logger.warning("Could not register the Stream & Chat Recorder notification name", exc_info=True)

    result = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(_APP_USER_MODEL_ID)
    if result < 0:
        logger.warning("Could not set the Stream & Chat Recorder process identity (HRESULT %#x)", result & 0xffffffff)


def _shell_text(text, capacity):
    # NOTIFYICONDATAW fields include a terminator and count UTF-16 units.
    encoded = text.partition("\0")[0].encode("utf-16-le", errors="replace")
    return encoded[: 2 * (capacity - 1)].decode("utf-16-le", errors="ignore")


def _create_icon(icon_path, on_open, on_exit):
    from PIL import Image
    from pystray import Menu, MenuItem
    from pystray._util import win32
    from pystray._win32 import Icon

    class WindowsIcon(Icon):
        # pystray 0.19.5 ignores Shell_NotifyIcon's return value. Check the add
        # result before hiding Tk and request a silent balloon independently.
        def _message(self, code, flags, **data):
            notification = win32.NOTIFYICONDATAW(
                cbSize=ctypes.sizeof(win32.NOTIFYICONDATAW),
                hWnd=self._hwnd,
                uFlags=flags,
                **data,
            )
            sent = bool(win32.Shell_NotifyIcon(code, notification))
            if code == win32.NIM_ADD and not sent:
                raise OSError("Windows did not add the notification-area icon")
            return sent

        def notify(self, message, title=None):
            return self._message(
                win32.NIM_MODIFY,
                win32.NIF_INFO,
                szInfo=_shell_text(message, 256),
                szInfoTitle=_shell_text(title or self.title, 64),
                dwInfoFlags=0x10,  # NIIF_NOSOUND
            )

    with Image.open(icon_path) as source:
        image = source.convert("RGBA")
    return WindowsIcon(
        "Stream & Chat Recorder",
        image,
        "Stream & Chat Recorder",
        menu=Menu(
            MenuItem(tr("Открыть Stream & Chat Recorder"), on_open, default=True),
            MenuItem(tr("Выход"), on_exit),
        ),
    )


class WindowsTray:
    """Own the native icon and post its actions to the Tk thread."""

    def __init__(self, icon_path, dispatch, on_open, on_exit):
        self._icon_path = icon_path
        self._dispatch = dispatch
        self._on_open = on_open
        self._on_exit = on_exit
        self._icon = None
        self._thread = None
        self._lock = threading.Lock()

    def start(self):
        """Return true once the shell has registered an accessible icon."""
        if sys.platform != "win32":
            return False
        if self._thread is not None and self._thread.is_alive():
            return self._icon is not None
        try:
            icon = _create_icon(
                self._icon_path,
                lambda: self._dispatch(self._on_open),
                lambda: self._dispatch(self._on_exit),
            )
        except Exception:
            logger.warning("Could not initialize the Windows tray", exc_info=True)
            return False

        ready = threading.Event()
        abandoned = threading.Event()

        def setup(native_icon):
            try:
                native_icon.visible = True
            except Exception:
                logger.warning("Could not show the Windows tray icon", exc_info=True)
            with self._lock:
                started = native_icon.visible and not abandoned.is_set()
                if started:
                    self._icon = native_icon
                ready.set()
            if not started:
                native_icon.stop()

        def run():
            try:
                icon.run(setup=setup)
            except Exception:
                logger.warning("Windows tray event loop failed", exc_info=True)
            finally:
                with self._lock:
                    lost = self._icon is icon
                    if lost:
                        self._icon = None
                    abandoned.set()
                    ready.set()
                if lost:
                    # An unexpected loop exit must not leave Tk withdrawn.
                    self._dispatch(self._on_open)

        self._thread = threading.Thread(target=run, name="StreamChatRecorderTray", daemon=True)
        self._thread.start()
        ready.wait(timeout=1.0)
        with self._lock:
            if self._icon is icon:
                return True
            abandoned.set()
        return False

    def notify(self, title, message):
        """Send a visual-only notification, subject to Windows settings."""
        if not self.start():
            return False
        icon = self._icon
        try:
            return icon is not None and icon.notify(message, title)
        except Exception:
            logger.warning("Could not send the Windows tray notification", exc_info=True)
            return False

    def stop(self):
        """Remove the icon when the launcher is actually exiting."""
        with self._lock:
            icon = self._icon
            self._icon = None
        if icon is not None:
            try:
                icon.stop()
                self._thread.join(timeout=0.5)
            except Exception:
                logger.warning("Could not stop the Windows tray icon", exc_info=True)
