"""Find terminals that may still be using an earlier Windows sandbox selection."""

from dataclasses import dataclass
import os

from .runtime import is_locked
from .sandbox import selection
from .storage import UID


def lock_owners(paths):
    """Get owner PIDs and creation times of active thread locks from Windows Restart Manager."""
    import ctypes as ct
    from ctypes.wintypes import BOOL, DWORD, FILETIME, LPCWSTR, WCHAR

    class ProcessInfo(ct.Structure):
        _fields_ = [
            ("pid", DWORD), ("started", FILETIME), ("name", WCHAR * 256),
            ("service", WCHAR * 64), ("kind", DWORD), ("status", DWORD),
            ("session", DWORD), ("restartable", BOOL),
        ]

    rm = ct.WinDLL("rstrtmgr")
    handle = DWORD()
    if rm.RmStartSession(ct.byref(handle), 0, ct.create_unicode_buffer(33)):
        return {}
    try:
        files = (LPCWSTR * len(paths))(*(str(p) for p in paths))
        if rm.RmRegisterResources(handle, len(files), files, 0, None, 0, None):
            return {}
        needed, count, reasons = DWORD(), DWORD(16), DWORD()
        for _ in range(2):
            items = (ProcessInfo * count.value)()
            result = rm.RmGetList(handle, ct.byref(needed), ct.byref(count), items, ct.byref(reasons))
            if result != 234:  # ERROR_MORE_DATA
                break
            count.value = needed.value
        if result:
            return {}
        owners = {}
        for info in items[:count.value]:
            start = (info.started.dwHighDateTime << 32) | info.started.dwLowDateTime
            owners[info.pid] = (start - 116444736000000000) * 100
        return owners
    finally:
        rm.RmEndSession(handle)


@dataclass(frozen=True)
class State:
    choice: tuple
    changed_ns: int
    stale: bool


def _older_lock(profile, since):
    if os.name != "nt":
        return False
    locks = [p for p in (profile.home / "thread-writer-locks").glob("*.lock")
             if UID.fullmatch(p.stem) and is_locked(p)]
    if not locks:
        return False
    return any(start < since for start in lock_owners(locks).values())


def inspect_terminals(profiles, previous, launches):
    """Match by account. A leftover .lock file or a proxy-only edit isn't a sandbox change."""
    states = {}
    for p in profiles:
        if not p.managed:
            continue
        try:
            choice = selection(p)
            old = previous.get(p.key)
            if old and old.choice == choice:
                since = old.changed_ns
            elif choice == (None, None) and not old:
                since = 0
            else:
                path = p.home / "config.toml"
                since = path.stat().st_mtime_ns if path.is_file() else 0
            stale = any(key == p.key and start < since for key, start in launches)
            if since and not stale:
                stale = _older_lock(p, since)
            states[p.key] = State(choice, since, stale)
        except (OSError, ValueError, RuntimeError):
            continue
    return states
