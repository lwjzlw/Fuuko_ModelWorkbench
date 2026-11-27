"""Bring a window opened from a reply link to the front.

The server runs in the background, so Windows' foreground lock leaves windows it
launches (Explorer, editors, viewers) behind the workbench. After launching we
watch for the new window for a few seconds and raise it. Best effort only: any
failure leaves the window where Windows put it and never blocks the open request.
"""
from __future__ import annotations

import os
import threading
import time

WAIT_SECONDS = 6.0
POLL_SECONDS = 0.15
EXISTING_AFTER = 1.0  # give a brand-new window a head start before reusing an existing one

# Only one window is chased at a time. force_foreground injects a synthetic Alt tap into the global
# input queue, so concurrent watchers fight each other and steal keystrokes from whatever the user
# is typing into. Opens that arrive while a watcher runs simply keep the placement Windows gave them.
_watching = threading.Lock()


def names_for(path, action):
    """Title fragments that identify the opened window (Explorer shows the folder name, apps the file name)."""
    if action == 'folder':
        folder = path if path.is_dir() else path.parent
        return [folder.name] if folder.name else []
    names = [path.name]
    if path.stem != path.name and len(path.stem) >= 3:
        names.append(path.stem)  # e.g. Word shows "report - Word"
    return names


def choose(before, now, names, exclude, elapsed, final):
    """Pick the window to raise from {hwnd: title} snapshots; None means keep waiting.

    Preference: a new window whose title names the target, then (after a short
    head start) an existing one whose title changed to it (VS Code reuse, Explorer
    tabs), and only at the deadline a single unnamed new window.
    """
    wanted = [n.lower() for n in names if n]
    named = lambda title: any(n in title.lower() for n in wanted)
    candidates = {h: t for h, t in now.items() if h not in exclude}
    new = [h for h in candidates if h not in before]
    for hwnd in new:
        if named(candidates[hwnd]):
            return hwnd
    if elapsed >= EXISTING_AFTER:
        for hwnd, title in candidates.items():
            if named(title):
                return hwnd
    if final and len(new) == 1:
        return new[0]
    return None


if os.name == 'nt':
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL('user32', use_last_error=True)
    _dwm = ctypes.WinDLL('dwmapi')
    _kernel32 = ctypes.WinDLL('kernel32')
    _ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _user32.EnumWindows.argtypes = [_ENUM, wintypes.LPARAM]
    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    _user32.GetWindow.restype = wintypes.HWND
    _user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _user32.BringWindowToTop.argtypes = [wintypes.HWND]
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    _user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
    _dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]

    def _cloaked(hwnd):
        value = wintypes.DWORD(0)
        ok = _dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(value), ctypes.sizeof(value))  # DWMWA_CLOAKED
        return ok == 0 and value.value != 0

    def snapshot():
        """Visible, titled, unowned top-level app windows as {hwnd: title}."""
        found = {}

        def visit(hwnd, _):
            try:
                if not _user32.IsWindowVisible(hwnd) or _user32.GetWindow(hwnd, 4):  # GW_OWNER
                    return True
                if _user32.GetWindowLongW(hwnd, -20) & 0x80:  # GWL_EXSTYLE / WS_EX_TOOLWINDOW
                    return True
                length = _user32.GetWindowTextLengthW(hwnd)
                if length <= 0 or _cloaked(hwnd):
                    return True
                buffer = ctypes.create_unicode_buffer(length + 1)
                _user32.GetWindowTextW(hwnd, buffer, length + 1)
                found[int(hwnd)] = buffer.value
            except Exception:
                pass
            return True

        _user32.EnumWindows(_ENUM(visit), 0)
        return found

    def foreground():
        return int(_user32.GetForegroundWindow() or 0)

    def force_foreground(hwnd):
        """Raise hwnd despite the foreground lock; returns True when it ended up in front."""
        if _user32.IsIconic(hwnd):
            _user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        if _user32.SetForegroundWindow(hwnd) and foreground() == hwnd:
            return True
        # A synthetic Alt tap makes this process the last-input owner, which lifts the lock.
        _user32.keybd_event(0x12, 0, 0x1, 0)
        _user32.keybd_event(0x12, 0, 0x1 | 0x2, 0)
        _user32.SetForegroundWindow(hwnd)
        _user32.BringWindowToTop(hwnd)
        if foreground() == hwnd:
            return True
        current = _kernel32.GetCurrentThreadId()
        target = _user32.GetWindowThreadProcessId(_user32.GetForegroundWindow(), None)
        attached = bool(target and target != current and _user32.AttachThreadInput(current, target, True))
        try:
            _user32.BringWindowToTop(hwnd)
            _user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                _user32.AttachThreadInput(current, target, False)
        return foreground() == hwnd
else:
    def snapshot():
        return {}

    def foreground():
        return 0

    def force_foreground(hwnd):
        return False


def prepare():
    """Call just before launching: remembers existing windows and the workbench window itself."""
    try:
        return snapshot(), {foreground()} - {0}
    except Exception:
        return None


def raise_later(state, names, wait=WAIT_SECONDS):
    """Watch for the launched window on a daemon thread and bring it to the front.

    Returns None when another watcher already holds the slot: raising is best effort, and a second
    watcher would only compete for the foreground while the first one is still working.
    """
    if state is None or os.name != 'nt':
        return None
    if not _watching.acquire(False):
        return None

    def watch():
        try:
            before, exclude = state
            start = time.monotonic()
            while True:
                elapsed = time.monotonic() - start
                final = elapsed >= wait
                try:
                    hwnd = choose(before, snapshot(), names, exclude, elapsed, final)
                    if hwnd:
                        force_foreground(hwnd)
                        return
                except Exception:
                    return
                if final:
                    return
                time.sleep(POLL_SECONDS)
        finally:
            _watching.release()

    thread = threading.Thread(target=watch, name='raise-opened-window', daemon=True)
    thread.start()
    return thread
