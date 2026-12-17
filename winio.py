"""Thin ctypes layer over Win32: low-level hooks, SendInput, clipboard, windows."""
import ctypes
import ctypes.wintypes as wt
import os
import time

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

ULONG_PTR = ctypes.c_size_t
LRESULT = ctypes.c_ssize_t

WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105
WM_QUIT = 0x0012
MOUSE_DOWN_MSGS = {0x201, 0x204, 0x207, 0x20B}  # L/R/M/X button down
LLKHF_EXTENDED, LLKHF_INJECTED = 0x01, 0x10

MAGIC = 0x534D4153          # tags our synthetic keystrokes
MAGIC_REPLAY = MAGIC + 1    # tags user keystrokes we held back and re-send


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)
CTRL_HANDLER = ctypes.WINFUNCTYPE(wt.BOOL, wt.DWORD)

user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD)
user32.SetWindowsHookExW.restype = wt.HHOOK
user32.CallNextHookEx.argtypes = (wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM)
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = (wt.HHOOK,)
user32.GetMessageW.argtypes = (ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
user32.TranslateMessage.argtypes = (ctypes.POINTER(wt.MSG),)
user32.DispatchMessageW.argtypes = (ctypes.POINTER(wt.MSG),)
user32.PostThreadMessageW.argtypes = (wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM)
kernel32.GetModuleHandleW.argtypes = (wt.LPCWSTR,)
kernel32.GetModuleHandleW.restype = wt.HMODULE
kernel32.GetCurrentThreadId.restype = wt.DWORD
kernel32.SetConsoleCtrlHandler.argtypes = (CTRL_HANDLER, wt.BOOL)
kernel32.GetConsoleWindow.restype = wt.HWND


# ----------------------------------------------------------------- SendInput
class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = (wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wt.UINT
user32.MapVirtualKeyW.argtypes = (wt.UINT, wt.UINT)
user32.MapVirtualKeyW.restype = wt.UINT
user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.GetKeyState.argtypes = (ctypes.c_int,)
user32.GetKeyState.restype = ctypes.c_short

KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 0x1, 0x2
EXTENDED_VKS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0xA3, 0xA5, 0x5B, 0x5C, 0x6F}
VK_BACK, VK_LEFT, VK_RIGHT = 0x08, 0x25, 0x27
VK_LSHIFT, VK_LCONTROL = 0xA0, 0xA2


def key_input(vk, up=False, extra=MAGIC, scan=None, extended=None):
    flags = 0
    if extended if extended is not None else vk in EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    if up:
        flags |= KEYEVENTF_KEYUP
    sc = user32.MapVirtualKeyW(vk, 0) if scan is None else scan
    return INPUT(type=1, u=_INPUTUNION(ki=KEYBDINPUT(wVk=vk, wScan=sc, dwFlags=flags, time=0, dwExtraInfo=extra)))


def send(inputs):
    if not inputs:
        return True
    arr = (INPUT * len(inputs))(*inputs)
    return user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)) == len(inputs)


def tap(vk, times=1):
    return send([key_input(vk), key_input(vk, True)] * times)


def combo(mods, vk, times=1):
    seq = [key_input(m) for m in mods]
    seq += [key_input(vk), key_input(vk, True)] * times
    seq += [key_input(m, True) for m in reversed(mods)]
    return send(seq)


def ctrl(letter):
    return combo([VK_LCONTROL], ord(letter.upper()))


def select_left(n):
    return combo([VK_LSHIFT], VK_LEFT, n)


def modifiers_down():
    return any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in (0x10, 0x11, 0x12, 0x5B, 0x5C))


def caps_on():
    return bool(user32.GetKeyState(0x14) & 1)


# ----------------------------------------------------------------- clipboard
user32.OpenClipboard.argtypes = (wt.HWND,)
user32.GetClipboardData.argtypes = (wt.UINT,)
user32.GetClipboardData.restype = wt.HANDLE
user32.SetClipboardData.argtypes = (wt.UINT, wt.HANDLE)
user32.SetClipboardData.restype = wt.HANDLE
user32.EnumClipboardFormats.argtypes = (wt.UINT,)
user32.EnumClipboardFormats.restype = wt.UINT
user32.GetClipboardSequenceNumber.restype = wt.DWORD
user32.RegisterClipboardFormatW.argtypes = (wt.LPCWSTR,)
user32.RegisterClipboardFormatW.restype = wt.UINT
kernel32.GlobalAlloc.argtypes = (wt.UINT, ctypes.c_size_t)
kernel32.GlobalAlloc.restype = wt.HGLOBAL
kernel32.GlobalLock.argtypes = (wt.HGLOBAL,)
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = (wt.HGLOBAL,)
kernel32.GlobalSize.argtypes = (wt.HGLOBAL,)
kernel32.GlobalSize.restype = ctypes.c_size_t
kernel32.GlobalFree.argtypes = (wt.HGLOBAL,)
kernel32.GlobalFree.restype = wt.HGLOBAL

CF_UNICODETEXT = 13
_GDI_FORMATS = {2, 3, 9, 14, 0x80, 0x82, 0x83, 0x8E}
_NO_HISTORY = [user32.RegisterClipboardFormatW(n) for n in (
    "ExcludeClipboardContentFromMonitorProcessing",
    "CanIncludeInClipboardHistory",
    "CanUploadToCloudClipboard")]


def _open_clipboard(tries=25):
    for _ in range(tries):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.01)
    return False


def _put(fmt, data):
    h = kernel32.GlobalAlloc(0x0002, max(1, len(data)))  # GMEM_MOVEABLE
    if not h:
        return
    p = kernel32.GlobalLock(h)
    ctypes.memmove(p, data, len(data))
    kernel32.GlobalUnlock(h)
    if not user32.SetClipboardData(fmt, h):
        kernel32.GlobalFree(h)


def _mark_no_history():
    for f in _NO_HISTORY:
        _put(f, b"\0\0\0\0")


def clip_seq():
    return user32.GetClipboardSequenceNumber()


def wait_clip_change(seq, timeout=0.6):
    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        if user32.GetClipboardSequenceNumber() != seq:
            time.sleep(0.02)  # let the owner finish writing all formats
            return True
        time.sleep(0.01)
    return False


def save_clipboard(limit=64 << 20):
    """Copy every memory-based clipboard format so it can be restored."""
    if not _open_clipboard():
        return None
    items, total, fmt = [], 0, 0
    try:
        while True:
            fmt = user32.EnumClipboardFormats(fmt)
            if not fmt:
                break
            if fmt in _GDI_FORMATS or 0x200 <= fmt <= 0x3FF:
                continue
            h = user32.GetClipboardData(fmt)
            if not h:
                continue
            size = kernel32.GlobalSize(h)
            if not size or total + size > limit:
                continue
            p = kernel32.GlobalLock(h)
            if not p:
                continue
            try:
                items.append((fmt, ctypes.string_at(p, size)))
                total += size
            finally:
                kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()
    return items


def restore_clipboard(items):
    if items is None or not _open_clipboard():
        return
    try:
        user32.EmptyClipboard()
        for fmt, data in items:
            _put(fmt, data)
        _mark_no_history()
    finally:
        user32.CloseClipboard()


def get_clipboard_text():
    if not _open_clipboard():
        return None
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        p = kernel32.GlobalLock(h)
        if not p:
            return None
        try:
            return ctypes.wstring_at(p)
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def set_clipboard_text(text):
    if not _open_clipboard():
        return False
    try:
        user32.EmptyClipboard()
        _put(CF_UNICODETEXT, (text + "\0").encode("utf-16-le"))
        _mark_no_history()
        return True
    finally:
        user32.CloseClipboard()


# ------------------------------------------------------------------- windows
user32.GetForegroundWindow.restype = wt.HWND
user32.GetWindowThreadProcessId.argtypes = (wt.HWND, ctypes.POINTER(wt.DWORD))
user32.GetWindowThreadProcessId.restype = wt.DWORD
kernel32.OpenProcess.argtypes = (wt.DWORD, wt.BOOL, wt.DWORD)
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = (wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD))
kernel32.CloseHandle.argtypes = (wt.HANDLE,)
user32.GetWindowRect.argtypes = (wt.HWND, ctypes.POINTER(wt.RECT))
user32.MonitorFromWindow.argtypes = (wt.HWND, wt.DWORD)
user32.MonitorFromWindow.restype = wt.HMONITOR
user32.GetClassNameW.argtypes = (wt.HWND, wt.LPWSTR, ctypes.c_int)


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


user32.GetMonitorInfoW.argtypes = (wt.HMONITOR, ctypes.POINTER(MONITORINFO))

_proc_cache = {}


def foreground():
    return user32.GetForegroundWindow()


def process_name(hwnd):
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    pid = pid.value
    name = _proc_cache.get(pid)
    if name is None:
        name = ""
        h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if h:
            buf = ctypes.create_unicode_buffer(1024)
            n = wt.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                name = os.path.basename(buf.value).lower()
            kernel32.CloseHandle(h)
        if len(_proc_cache) > 512:
            _proc_cache.clear()
        _proc_cache[pid] = name
    return name


user32.GetWindowLongW.argtypes = (wt.HWND, ctypes.c_int)
user32.GetWindowLongW.restype = wt.LONG


SHELL_CLASSES = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow",
                 "TopLevelWindowForOverflowXamlIsland", "Progman", "WorkerW"}


def is_shell_or_own(hwnd):
    """Taskbar, tray overflow, desktop, or a window of this process (e.g. the tray
    menu): never the text box the user wants fixed."""
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value == os.getpid():
        return True
    cls = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(hwnd, cls, 64)
    return cls.value in SHELL_CLASSES


def is_fullscreen(hwnd):
    """True for borderless windows covering the whole monitor (games, F11)."""
    if not hwnd:
        return False
    if (user32.GetWindowLongW(hwnd, -16) & 0x00C00000) == 0x00C00000:  # has WS_CAPTION
        return False
    cls = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(hwnd, cls, 64)
    if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd"):
        return False
    r = wt.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return False
    mi = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    if not user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, 2), ctypes.byref(mi)):
        return False
    m = mi.rcMonitor
    return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom
