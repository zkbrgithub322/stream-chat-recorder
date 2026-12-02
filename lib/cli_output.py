"""Pipe-safe CLI stream restoration and parent-process exit detection."""

from __future__ import annotations

import errno
import os
import sys
import threading

_BROKEN_PIPE_ERRNOS = frozenset(
    value for value in (
        getattr(errno, "EINVAL", None),
        getattr(errno, "EPIPE", None),
        getattr(errno, "EBADF", None),
    )
    if value is not None
)
_BROKEN_PIPE_WINERRORS = frozenset({6, 109, 232})  # INVALID_HANDLE, BROKEN_PIPE, NO_DATA
_SYNCHRONIZE = 0x00100000
_ERROR_INVALID_PARAMETER = 87
_WAIT_OBJECT_0 = 0
_DUPLICATE_SAME_ACCESS = 2
_KERNEL32 = None
_KERNEL32_LOCK = threading.Lock()


def _win32_kernel32():
    global _KERNEL32
    if _KERNEL32 is not None:
        return _KERNEL32
    with _KERNEL32_LOCK:
        if _KERNEL32 is not None:
            return _KERNEL32
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel32.GetStdHandle.restype = wintypes.HANDLE
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.DuplicateHandle.argtypes = [
            wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE,
            ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
        ]
        kernel32.DuplicateHandle.restype = wintypes.BOOL
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        _KERNEL32 = kernel32
        return _KERNEL32


def is_broken_pipe_error(exc: BaseException) -> bool:
    """Return True when an exception represents a closed or disconnected OS pipe."""
    if isinstance(exc, BrokenPipeError):
        return True
    if not isinstance(exc, OSError):
        return False
    return exc.errno in _BROKEN_PIPE_ERRNOS or getattr(exc, "winerror", None) in _BROKEN_PIPE_WINERRORS


def _is_tty(stream) -> bool:
    try:
        return bool(stream.isatty())
    except Exception:
        return False


class PipeSafeTextStream:
    """Thread-safe text stream wrapper that tolerates disconnected pipe readers."""

    def __init__(self, stream):
        self._stream = stream
        self._lock = threading.RLock()
        self._broken = False

    @property
    def pipe_broken(self) -> bool:
        return self._broken

    @property
    def closed(self) -> bool:
        if self._broken:
            return True
        return bool(getattr(self._stream, "closed", False))

    @property
    def encoding(self):
        return getattr(self._stream, "encoding", "utf-8")

    @property
    def errors(self):
        return getattr(self._stream, "errors", "replace")

    def _mark_broken(self) -> None:
        with self._lock:
            self._broken = True
            close_fn = getattr(self._stream, "close", None)
            if close_fn is not None:
                try:
                    close_fn()
                except (OSError, ValueError):
                    pass

    def write(self, data) -> int:
        with self._lock:
            if self._broken:
                return len(data)
            try:
                return self._stream.write(data)
            except ValueError:
                self._mark_broken()
                return len(data)
            except OSError as exc:
                if is_broken_pipe_error(exc):
                    self._mark_broken()
                    return len(data)
                raise

    def writelines(self, lines) -> None:
        with self._lock:
            if self._broken:
                return
            try:
                self._stream.writelines(lines)
            except ValueError:
                self._mark_broken()
            except OSError as exc:
                if is_broken_pipe_error(exc):
                    self._mark_broken()
                    return
                raise

    def flush(self) -> None:
        with self._lock:
            if self._broken:
                return
            try:
                self._stream.flush()
            except ValueError:
                self._mark_broken()
            except OSError as exc:
                if is_broken_pipe_error(exc):
                    self._mark_broken()
                    return
                raise

    def close(self) -> None:
        with self._lock:
            if self._broken:
                return
            try:
                self._stream.close()
            except ValueError:
                self._broken = True
            except OSError as exc:
                if is_broken_pipe_error(exc):
                    self._broken = True
                    return
                raise

    def reconfigure(self, **kwargs) -> None:
        with self._lock:
            if self._broken:
                return
            reconfig = getattr(self._stream, "reconfigure", None)
            if reconfig is None:
                return
            try:
                reconfig(**kwargs)
            except ValueError:
                self._mark_broken()
            except OSError as exc:
                if is_broken_pipe_error(exc):
                    self._mark_broken()
                    return
                raise

    def isatty(self) -> bool:
        if self._broken:
            return False
        return _is_tty(self._stream)

    def __getattr__(self, name):
        return getattr(self._stream, name)


def restore_cli_output_streams(*, reconfigure_existing: bool = False) -> None:
    """Ensure stdout/stderr exist and safely handle disconnected Windows pipes."""
    for name, std_id in (("stdout", -11), ("stderr", -12)):
        existing = getattr(sys, name)
        if isinstance(existing, PipeSafeTextStream):
            continue
        if existing is not None:
            if reconfigure_existing:
                reconfig = getattr(existing, "reconfigure", None)
                if reconfig is not None:
                    try:
                        reconfig(encoding="utf-8", errors="replace", line_buffering=True)
                    except (OSError, ValueError):
                        pass
            if not _is_tty(existing):
                setattr(sys, name, PipeSafeTextStream(existing))
            continue

        stream = None
        if sys.platform == "win32":
            try:
                import ctypes
                import msvcrt
                from ctypes import wintypes

                kernel32 = _win32_kernel32()
                handle = kernel32.GetStdHandle(std_id & 0xFFFFFFFF)
                current = kernel32.GetCurrentProcess()
                duplicate = wintypes.HANDLE()
                if (handle and handle != wintypes.HANDLE(-1).value
                        and kernel32.DuplicateHandle(
                            current, handle, current, ctypes.byref(duplicate),
                            0, False, _DUPLICATE_SAME_ACCESS)):
                    fd = msvcrt.open_osfhandle(duplicate.value, os.O_WRONLY | os.O_BINARY)
                    stream = os.fdopen(fd, "w", encoding="utf-8", errors="replace", buffering=1)
            except (OSError, ValueError):
                pass
        target = stream if stream is not None else open(os.devnull, "w", encoding="utf-8")
        setattr(sys, name, PipeSafeTextStream(target))


class ParentProcessMonitor:
    """Lightweight pollable handle for detecting forced termination of the launcher."""

    def __init__(self, parent_pid: int | None = None):
        valid = isinstance(parent_pid, int) and parent_pid > 0 and parent_pid != os.getpid()
        self._parent_pid = parent_pid if valid else None
        self._handle = None
        self._exited = False
        self._lock = threading.Lock()
        if self._parent_pid is not None and sys.platform == "win32":
            import ctypes

            kernel32 = _win32_kernel32()
            handle = kernel32.OpenProcess(_SYNCHRONIZE, False, self._parent_pid)
            if handle:
                self._handle = handle
            elif ctypes.get_last_error() == _ERROR_INVALID_PARAMETER:
                self._exited = True

    @property
    def active(self) -> bool:
        return self._parent_pid is not None

    @classmethod
    def from_env(cls, env_var: str) -> "ParentProcessMonitor":
        raw = os.environ.get(env_var, "").strip()
        if not raw:
            return cls(None)
        try:
            pid = int(raw, 10)
        except ValueError:
            return cls(None)
        return cls(pid if pid > 0 else None)

    def exited(self) -> bool:
        if not self.active:
            return False
        if self._exited:
            return True
        if getattr(sys.stdout, "pipe_broken", False) or getattr(sys.stderr, "pipe_broken", False):
            self._exited = True
            return True
        if sys.platform == "win32":
            with self._lock:
                handle = self._handle
                if handle:
                    if _win32_kernel32().WaitForSingleObject(handle, 0) == _WAIT_OBJECT_0:
                        self._exited = True
                        return True
        elif os.getppid() != self._parent_pid:
            self._exited = True
            return True
        return False

    def close(self) -> None:
        with self._lock:
            handle = self._handle
            self._handle = None
        if handle:
            try:
                _win32_kernel32().CloseHandle(handle)
            except Exception:
                pass

    def __enter__(self) -> "ParentProcessMonitor":
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
