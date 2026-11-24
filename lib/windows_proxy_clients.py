"""Find loopback listeners owned by known proxy clients on Windows."""

import ctypes
import ipaddress
import os
import socket
from ctypes import wintypes
from dataclasses import dataclass
from functools import lru_cache


_FRONTENDS = {
    "happ.exe": "Happ",
    "happd.exe": "Happ",
    "incy.exe": "INCY",
    "nekobox.exe": "NekoBox",
    "nekoray.exe": "NekoRay",
    "throne.exe": "Throne",
    "v2rayn.exe": "v2rayN",
    "v2raytun.exe": "v2RayTun",
}
_CORES = {
    "happ-service.exe", "happservice.exe", "mihomo.exe", "nekobox_core.exe", "nekoray_core.exe",
    "sing-box.exe", "thronecore.exe", "v2ray.exe", "xray.exe",
}
_DWORD = ctypes.c_uint32
_ADDRESS6 = ctypes.c_ubyte * 16


@dataclass(frozen=True)
class Listener:
    host: str
    port: int
    client: str


class _TCP4Row(ctypes.Structure):
    _fields_ = [
        ("state", _DWORD), ("local_address", _DWORD), ("local_port", _DWORD),
        ("remote_address", _DWORD), ("remote_port", _DWORD), ("pid", _DWORD),
    ]


class _TCP6Row(ctypes.Structure):
    _fields_ = [
        ("local_address", _ADDRESS6), ("local_scope", _DWORD), ("local_port", _DWORD),
        ("remote_address", _ADDRESS6), ("remote_scope", _DWORD), ("remote_port", _DWORD),
        ("state", _DWORD), ("pid", _DWORD),
    ]


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("size", _DWORD), ("usage", _DWORD), ("pid", _DWORD),
        ("default_heap", ctypes.c_size_t), ("module_id", _DWORD), ("thread_count", _DWORD),
        ("parent_pid", _DWORD), ("base_priority", ctypes.c_int32), ("flags", _DWORD),
        ("executable", ctypes.c_wchar * 260),
    ]


def _bind(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.argtypes = arguments
    function.restype = result
    return function


def _process_snapshot(kernel, close_handle):
    snapshot = _bind(kernel, "CreateToolhelp32Snapshot", wintypes.HANDLE, _DWORD, _DWORD)
    entry_pointer = ctypes.POINTER(_ProcessEntry)
    first = _bind(kernel, "Process32FirstW", wintypes.BOOL, wintypes.HANDLE, entry_pointer)
    next_entry = _bind(kernel, "Process32NextW", wintypes.BOOL, wintypes.HANDLE, entry_pointer)
    handle = snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if handle == ctypes.c_void_p(-1).value or not handle:
        return {}
    processes = {}
    try:
        entry = _ProcessEntry(size=ctypes.sizeof(_ProcessEntry))
        found = first(handle, ctypes.byref(entry))
        while found:
            processes[entry.pid] = (entry.executable.casefold(), entry.parent_pid)
            found = next_entry(handle, ctypes.byref(entry))
    finally:
        close_handle(handle)
    return processes


def _creation_time_reader(kernel, close_handle):
    open_process = _bind(kernel, "OpenProcess", wintypes.HANDLE, _DWORD, wintypes.BOOL, _DWORD)
    filetime_pointer = ctypes.POINTER(wintypes.FILETIME)
    get_times = _bind(kernel, "GetProcessTimes", wintypes.BOOL, wintypes.HANDLE,
                      filetime_pointer, filetime_pointer, filetime_pointer, filetime_pointer)

    @lru_cache(maxsize=None)
    def creation_time(pid):
        process = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            return None
        try:
            created, exited, cpu_kernel, cpu_user = (wintypes.FILETIME() for _ in range(4))
            if get_times(process, ctypes.byref(created), ctypes.byref(exited),
                         ctypes.byref(cpu_kernel), ctypes.byref(cpu_user)):
                return (created.dwHighDateTime << 32) | created.dwLowDateTime
        finally:
            close_handle(process)
        return None

    return creation_time


def _client_for_pid(pid, processes, creation_time):
    # Generic cores are meaningful only under a recognized frontend. A parent
    # started after its supposed child means that Windows reused the old PID.
    seen = set()
    while pid in processes and pid not in seen:
        executable, parent = processes[pid]
        if executable in _FRONTENDS:
            return _FRONTENDS[executable]
        if executable not in _CORES or parent not in processes:
            return None
        child_time, parent_time = creation_time(pid), creation_time(parent)
        if child_time is None or parent_time is None or parent_time > child_time:
            return None
        seen.add(pid)
        pid = parent
    return None


def _tcp_rows(table, family, row_type):
    size = _DWORD()
    # Winsock can grow the table between calls. Bound retries and allocations.
    buffer = None
    for _ in range(3):
        result = table(buffer, ctypes.byref(size), False, family, 3, 0)  # TCP_TABLE_OWNER_PID_LISTENER
        if result == 0 and buffer is not None:
            header = ctypes.sizeof(_DWORD)
            count = _DWORD.from_buffer(buffer).value
            if count <= (len(buffer) - header) // ctypes.sizeof(row_type):
                return (row_type * count).from_buffer(buffer, header)
            break
        if result != 122 or not 4 <= size.value <= 4 * 1024 * 1024:  # ERROR_INSUFFICIENT_BUFFER
            break
        buffer = ctypes.create_string_buffer(size.value)
    return ()


def _loopback_host(address):
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if address.is_loopback:
        return str(address)
    if address.is_unspecified:
        return "::1" if address.version == 6 else "127.0.0.1"
    return None


def known_proxy_listeners():
    """Return ownership evidence only. A caller must verify the proxy protocol."""
    if os.name != "nt":
        return ()
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        close_handle = _bind(kernel, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
        processes = _process_snapshot(kernel, close_handle)
        if not any(name in _FRONTENDS for name, _ in processes.values()):
            return ()
        creation_time = _creation_time_reader(kernel, close_handle)
        table = _bind(ctypes.WinDLL("iphlpapi"), "GetExtendedTcpTable", _DWORD,
                      ctypes.c_void_p, ctypes.POINTER(_DWORD), wintypes.BOOL, _DWORD, _DWORD, _DWORD)
    except (OSError, AttributeError):
        return ()

    owners = {}
    for family, row_type in ((socket.AF_INET, _TCP4Row), (socket.AF_INET6, _TCP6Row)):
        for row in _tcp_rows(table, family, row_type):
            # IPv4 is stored in network byte order in the row's 32-bit field.
            address = (ipaddress.IPv4Address(row.local_address.to_bytes(4, "little"))
                       if family == socket.AF_INET else ipaddress.IPv6Address(bytes(row.local_address)))
            host = _loopback_host(address)
            port = socket.ntohs(row.local_port & 0xFFFF)
            if host and port:
                owners.setdefault((host, port), set()).add(row.pid)
    listeners = []
    for (host, port), pids in owners.items():
        # A wildcard socket can share a port with a more specific bind.
        # In this case the destination's listener owner is ambiguous.
        if len(pids) != 1:
            continue
        client = _client_for_pid(next(iter(pids)), processes, creation_time)
        if client:
            listeners.append(Listener(host, port, client))
    listeners.sort(key=lambda item: (item.host != "127.0.0.1", item.port, item.host))
    return tuple(listeners[:64])
