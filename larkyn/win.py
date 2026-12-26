"""The Windows calls Larkyn needs: which window is in front, the clipboard, and
sending keys.

Nothing here reads what is typed or shown in other apps. A window's title is
used for one thing only, picking a writing style, and is never kept.
"""

from __future__ import annotations

import ctypes
import functools
import os
import time
from ctypes import wintypes

from larkyn.core.interfaces import Target

# Marks the keys Larkyn sends, so its own hotkey listener can tell them apart.
OWN_KEYS = 0x4C41524B

VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN = 0x10, 0x11, 0x12, 0x5B, 0x5C
MODIFIERS = (VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN)

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_dwmapi = ctypes.WinDLL("dwmapi")
_version = ctypes.WinDLL("version")
_crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)

_EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_ULONG_PTR = ctypes.c_size_t


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR)]


class _MOUSEINPUT(ctypes.Structure):  # only here to give INPUT its real size
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", _ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class _BLOB(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


class _JOBLIMITS(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [("times", ctypes.c_int64 * 2), ("LimitFlags", wintypes.DWORD),
                ("workingSets", ctypes.c_size_t * 2), ("processes", wintypes.DWORD),
                ("affinity", _ULONG_PTR), ("classes", wintypes.DWORD * 2),
                ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]


def _declare(dll, name, restype, *argtypes):
    # Handles are 64-bit; without these ctypes would cut them to 32.
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = restype, argtypes


_H, _D, _B = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
_declare(_user32, "GetForegroundWindow", wintypes.HWND)
_declare(_user32, "SetForegroundWindow", _B, wintypes.HWND)
_declare(_user32, "GetWindowThreadProcessId", _D, wintypes.HWND, ctypes.POINTER(_D))
_declare(_user32, "GetWindowTextW", ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_declare(_user32, "GetClassNameW", ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_declare(_user32, "GetWindowLongPtrW", ctypes.c_ssize_t, wintypes.HWND, ctypes.c_int)
_declare(_user32, "FindWindowExW", wintypes.HWND, wintypes.HWND, wintypes.HWND,
         wintypes.LPCWSTR, wintypes.LPCWSTR)
_declare(_user32, "EnumWindows", _B, _EnumProc, wintypes.LPARAM)
_declare(_user32, "IsWindow", _B, wintypes.HWND)
_declare(_user32, "IsWindowVisible", _B, wintypes.HWND)
_declare(_user32, "IsIconic", _B, wintypes.HWND)
_declare(_user32, "GetAsyncKeyState", ctypes.c_short, ctypes.c_int)
_declare(_user32, "VkKeyScanW", ctypes.c_short, wintypes.WCHAR)
_declare(_user32, "MapVirtualKeyW", wintypes.UINT, wintypes.UINT, wintypes.UINT)
_declare(_user32, "SendInput", wintypes.UINT, wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int)
_declare(_user32, "OpenClipboard", _B, wintypes.HWND)
_declare(_user32, "CloseClipboard", _B)
_declare(_user32, "EmptyClipboard", _B)
_declare(_user32, "SetClipboardData", _H, wintypes.UINT, _H)
_declare(_user32, "RegisterClipboardFormatW", wintypes.UINT, wintypes.LPCWSTR)
_declare(_user32, "CreateWindowExW", wintypes.HWND, _D, wintypes.LPCWSTR, wintypes.LPCWSTR, _D,
         ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
         wintypes.HINSTANCE, wintypes.LPVOID)
_declare(_user32, "DestroyWindow", _B, wintypes.HWND)
_declare(_kernel32, "OpenProcess", _H, _D, _B, _D)
_declare(_kernel32, "CloseHandle", _B, _H)
_declare(_kernel32, "QueryFullProcessImageNameW", _B, _H, _D, wintypes.LPWSTR, ctypes.POINTER(_D))
_declare(_kernel32, "GlobalAlloc", _H, wintypes.UINT, ctypes.c_size_t)
_declare(_kernel32, "GlobalLock", wintypes.LPVOID, _H)
_declare(_kernel32, "GlobalUnlock", _B, _H)
_declare(_kernel32, "GlobalFree", _H, _H)
_declare(_kernel32, "LocalFree", _H, _H)
_declare(_kernel32, "CreateJobObjectW", _H, wintypes.LPVOID, wintypes.LPCWSTR)
_declare(_kernel32, "SetInformationJobObject", _B, _H, ctypes.c_int, wintypes.LPVOID, _D)
_declare(_kernel32, "AssignProcessToJobObject", _B, _H, _H)
_declare(_kernel32, "TerminateJobObject", _B, _H, wintypes.UINT)
for _name in ("CryptProtectData", "CryptUnprotectData"):
    _declare(_crypt32, _name, _B, ctypes.POINTER(_BLOB), wintypes.LPVOID, wintypes.LPVOID,
             wintypes.LPVOID, wintypes.LPVOID, _D, ctypes.POINTER(_BLOB))
_declare(_dwmapi, "DwmGetWindowAttribute", ctypes.c_long, wintypes.HWND, _D, wintypes.LPVOID, _D)
_declare(_version, "GetFileVersionInfoSizeW", _D, wintypes.LPCWSTR, ctypes.POINTER(_D))
_declare(_version, "GetFileVersionInfoW", _B, wintypes.LPCWSTR, _D, _D, wintypes.LPVOID)
_declare(_version, "VerQueryValueW", _B, wintypes.LPVOID, wintypes.LPCWSTR,
         ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.UINT))


# --- windows ----------------------------------------------------------------
def _process_of(window: int) -> int:
    pid = _D()
    _user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
    return pid.value


def _exe_path(process: int) -> str:
    handle = _kernel32.OpenProcess(0x1000, False, process)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size = _D(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        ok = _kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
        return buffer.value if ok else ""
    finally:
        _kernel32.CloseHandle(handle)


# Programs whose own description isn't what people call them.
_NAMES = {
    "windowsterminal.exe": "Terminal", "explorer.exe": "File Explorer", "olk.exe": "Outlook",
    "ms-teams.exe": "Microsoft Teams", "code.exe": "VS Code",
}


@functools.lru_cache(maxsize=256)
def _app_name(path: str) -> str:
    """The program's name as Windows shows it, e.g. "Microsoft Outlook"."""
    exe = os.path.basename(path)
    if exe.lower() in _NAMES:
        return _NAMES[exe.lower()]
    fallback = os.path.splitext(exe)[0]
    size = _version.GetFileVersionInfoSizeW(path, None)
    if not size:
        return fallback
    data = ctypes.create_string_buffer(size)
    if not _version.GetFileVersionInfoW(path, 0, size, data):
        return fallback
    value, length = wintypes.LPVOID(), wintypes.UINT()
    if not _version.VerQueryValueW(data, r"\VarFileInfo\Translation", ctypes.byref(value),
                                   ctypes.byref(length)) or length.value < 4:
        return fallback
    language, codepage = ctypes.cast(value, ctypes.POINTER(wintypes.WORD))[:2]
    key = rf"\StringFileInfo\{language:04x}{codepage:04x}\FileDescription"
    if not _version.VerQueryValueW(data, key, ctypes.byref(value), ctypes.byref(length)):
        return fallback
    return (ctypes.wstring_at(value) if value else "").strip() or fallback


def describe(window: int) -> Target | None:
    if not window or not _user32.IsWindow(window):
        return None
    process = _process_of(window)
    path = _exe_path(process)
    if os.path.basename(path).lower() == "applicationframehost.exe":
        # Store apps are drawn inside a frame that belongs to Windows.
        inner = _user32.FindWindowExW(window, None, "Windows.UI.Core.CoreWindow", None)
        if inner:
            process = _process_of(inner)
            path = _exe_path(process)
    title = ctypes.create_unicode_buffer(512)
    _user32.GetWindowTextW(window, title, 512)
    return Target(window=window, process=process, exe=os.path.basename(path).lower(),
                  app=_app_name(path) if path else "", title=title.value)


def foreground_target() -> Target | None:
    """The window that keystrokes go to right now."""
    return describe(_user32.GetForegroundWindow())


_SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
                  "Windows.UI.Core.CoreWindow", "XamlExplorerHostIslandWindow",
                  "TopLevelWindowForOverflowXamlIsland", "NotifyIconOverflowWindow"}


def last_app_target() -> Target | None:
    """The app the user was last in, for when Larkyn's own panel is in front."""
    own = os.getpid()
    found: list[int] = []

    def visit(window, _):
        name = ctypes.create_unicode_buffer(256)
        _user32.GetClassNameW(window, name, 256)
        style = _user32.GetWindowLongPtrW(window, -20)  # extended style
        hidden = _D()
        _dwmapi.DwmGetWindowAttribute(window, 14, ctypes.byref(hidden), 4)  # DWMWA_CLOAKED
        if (_user32.IsWindowVisible(window) and not _user32.IsIconic(window)
                and not hidden.value and not style & (0x80 | 0x08000000)  # tool, no-activate
                and name.value not in _SHELL_CLASSES and _process_of(window) != own
                and _user32.GetWindowTextW(window, name, 256)):
            found.append(window)
            return False  # windows come front to back, so the first is the last used
        return True

    _user32.EnumWindows(_EnumProc(visit), 0)
    return describe(found[0]) if found else None


def activate(target: Target, timeout: float = 0.5) -> bool:
    """Bring a window to the front. Windows allows this right after a click on Larkyn."""
    _user32.SetForegroundWindow(target.window)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _user32.GetForegroundWindow() == target.window:
            return True
        time.sleep(0.01)
    return False


def window_frame(window: int) -> tuple[int, int, int, int] | None:
    """Left, top, right, bottom of the visible window, in real screen pixels."""
    if not window or not _user32.IsWindow(window) or _user32.IsIconic(window):
        return None
    rect = wintypes.RECT()
    if _dwmapi.DwmGetWindowAttribute(window, 9, ctypes.byref(rect), ctypes.sizeof(rect)):
        return None  # 9 = DWMWA_EXTENDED_FRAME_BOUNDS, without the invisible border
    return rect.left, rect.top, rect.right, rect.bottom


# --- keyboard ---------------------------------------------------------------
def key_down(vk: int) -> bool:
    """Is this key held right now?"""
    return bool(_user32.GetAsyncKeyState(vk) & 0x8000)


def vk_for_char(char: str) -> int:
    """The key that types this character on the user's keyboard layout, or 0."""
    code = _user32.VkKeyScanW(char)
    return code & 0xFF if code != -1 else 0


def modifiers_down() -> bool:
    return any(key_down(vk) for vk in MODIFIERS)


def send_ctrl(letter: str) -> None:
    """Press Ctrl and a letter in the app that has the keyboard."""
    keys = (_INPUT * 4)()
    vk = ord(letter.upper())
    for i, (code, up) in enumerate(((VK_CONTROL, 0), (vk, 0), (vk, 2), (VK_CONTROL, 2))):
        keys[i].type = 1  # keyboard
        keys[i].u.ki = _KEYBDINPUT(code, _user32.MapVirtualKeyW(code, 0), up, 0, OWN_KEYS)
    sent = _user32.SendInput(4, keys, ctypes.sizeof(_INPUT))
    if sent != 4:
        raise OSError("Windows didn't accept the keystrokes")


# --- clipboard --------------------------------------------------------------
class ClipboardBusy(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Another app is holding the clipboard.")


def set_clipboard(text: str, timeout: float = 1.0) -> None:
    """Put text on the clipboard. It stays on this PC: Windows is told not to
    copy it to the user's other devices."""
    text = text.replace("\r\n", "\n").replace("\n", "\r\n")  # older apps need both
    # Windows requires the clipboard to be opened by a window.
    owner = _user32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, -3, None, None, None)
    try:
        deadline = time.monotonic() + timeout
        while not _user32.OpenClipboard(owner):
            if time.monotonic() > deadline:
                raise ClipboardBusy
            time.sleep(0.01)
        try:
            _user32.EmptyClipboard()
            _put(13, (text + "\0").encode("utf-16-le", "surrogatepass"))  # CF_UNICODETEXT
            _put(_user32.RegisterClipboardFormatW("CanUploadToCloudClipboard"), bytes(4))
        finally:
            _user32.CloseClipboard()
    finally:
        _user32.DestroyWindow(owner)


def _put(kind: int, data: bytes) -> None:
    memory = _kernel32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
    if not memory:
        raise MemoryError
    ctypes.memmove(_kernel32.GlobalLock(memory), data, len(data))
    _kernel32.GlobalUnlock(memory)
    if not _user32.SetClipboardData(kind, memory):  # Windows owns the memory from here
        _kernel32.GlobalFree(memory)
        raise ClipboardBusy


# --- secrets ------------------------------------------------------------------
def protect(data: bytes) -> bytes:
    """Encrypt something so that only this Windows user on this PC can read it."""
    return _crypt(_crypt32.CryptProtectData, data)


def unprotect(data: bytes) -> bytes:
    """The other way round. OSError if it was encrypted for somebody else."""
    return _crypt(_crypt32.CryptUnprotectData, data)


def _crypt(call, data: bytes) -> bytes:
    source = ctypes.create_string_buffer(data, len(data))
    given, made = _BLOB(len(data), ctypes.addressof(source)), _BLOB()
    if not call(ctypes.byref(given), None, None, None, None, 1, ctypes.byref(made)):  # no window
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(made.data, made.size)
    finally:
        _kernel32.LocalFree(made.data)


# --- helper programs ------------------------------------------------------------
class Tether:
    """Ends a program with everything it has started, at the latest when Larkyn itself
    ends. Windows sees to that, so it also holds if Larkyn crashes."""

    def __init__(self, process) -> None:
        self._job = _kernel32.CreateJobObjectW(None, None)
        limits = _JOBLIMITS(LimitFlags=0x2000)  # KILL_ON_JOB_CLOSE
        if not (_kernel32.SetInformationJobObject(self._job, 9, ctypes.byref(limits),
                                                  ctypes.sizeof(limits))
                and _kernel32.AssignProcessToJobObject(self._job, int(process._handle))):
            error = ctypes.WinError(ctypes.get_last_error())
            process.kill()
            raise error

    def end(self) -> None:
        # Two threads can want this at once. Closing a handle twice could close somebody
        # else's, because Windows uses the numbers again.
        job, self._job = self._job, None
        if job:
            _kernel32.TerminateJobObject(job, 1)
            _kernel32.CloseHandle(job)
