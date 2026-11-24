"""Keep one Windows launcher per application directory and activate it on demand."""

import ctypes
from ctypes import wintypes
import hashlib
import os
import sys


_ERROR_ALREADY_EXISTS = 183
_WAIT_OBJECT_0 = 0


def _kernel_api():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    signatures = (
        (api.CreateEventW, wintypes.HANDLE, (wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)),
        (api.CreateMutexW, wintypes.HANDLE, (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)),
        (api.SetEvent, wintypes.BOOL, (wintypes.HANDLE,)),
        (api.WaitForSingleObject, wintypes.DWORD, (wintypes.HANDLE, wintypes.DWORD)),
        (api.CloseHandle, wintypes.BOOL, (wintypes.HANDLE,)),
    )
    for function, result, arguments in signatures:
        function.restype = result
        function.argtypes = arguments
    return api


class WindowsGuiInstance:
    def __init__(self, app_dir, *, activate_existing: bool):
        self.is_primary = True
        self._api = self._mutex = self._activation = None
        if sys.platform != "win32":
            return

        try:
            self._api = _kernel_api()
            directory = os.path.normcase(os.path.realpath(app_dir))
            directory_id = hashlib.sha256(os.fsencode(directory)).hexdigest()
            name = f"Local\\StreamChatRecorder.{directory_id}"

            # Create the shared event before choosing a primary so a launch
            # that races with initialization can still signal the winner.
            self._activation = self._api.CreateEventW(None, False, False, name + ".activate")
            if not self._activation:
                return
            ctypes.set_last_error(0)
            self._mutex = self._api.CreateMutexW(None, False, name + ".launcher")
            if not self._mutex:
                self.close()
            elif ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
                self.is_primary = False
                if activate_existing:
                    self._api.SetEvent(self._activation)
                self.close()
        except (AttributeError, OSError):
            self.close()

    def take_activation(self) -> bool:
        """Consume an activation request without blocking the Tk event loop."""
        return bool(self._activation and self._api.WaitForSingleObject(self._activation, 0) == _WAIT_OBJECT_0)

    def close(self):
        for handle in (self._activation, self._mutex):
            if handle:
                self._api.CloseHandle(handle)
        self._activation = self._mutex = None
