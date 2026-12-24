"""The Windows functions Dictate calls through ctypes. Every function gets argtypes and
restype: ctypes' default of a C int would cut 64-bit handles in half."""
from __future__ import annotations

import ctypes
from ctypes import POINTER, Structure, Union, WINFUNCTYPE, byref, c_int, c_uint, c_void_p, sizeof
from ctypes import wintypes as w

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
winmm = ctypes.WinDLL("winmm", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
ole32 = ctypes.WinDLL("ole32", use_last_error=True)
gdiplus = ctypes.WinDLL("gdiplus", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WPARAM, LPARAM = w.WPARAM, w.LPARAM
HANDLE, HWND = w.HANDLE, w.HWND
ULONG_PTR = ctypes.c_size_t


def fn(dll, name, restype, *argtypes):
    f = getattr(dll, name)
    f.restype, f.argtypes = restype, list(argtypes)
    return f


# ------------------------------------------------------------------ structures

class POINT(Structure):
    _fields_ = [("x", w.LONG), ("y", w.LONG)]


class SIZE(Structure):
    _fields_ = [("cx", w.LONG), ("cy", w.LONG)]


class RECT(Structure):
    _fields_ = [("left", w.LONG), ("top", w.LONG), ("right", w.LONG), ("bottom", w.LONG)]


class MSG(Structure):
    _fields_ = [("hwnd", HWND), ("message", w.UINT), ("wParam", WPARAM), ("lParam", LPARAM),
                ("time", w.DWORD), ("pt", POINT), ("lPrivate", w.DWORD)]


WNDPROC = WINFUNCTYPE(LRESULT, HWND, w.UINT, WPARAM, LPARAM)
HOOKPROC = WINFUNCTYPE(LRESULT, c_int, WPARAM, LPARAM)


class WNDCLASSEXW(Structure):
    _fields_ = [("cbSize", w.UINT), ("style", w.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", c_int), ("cbWndExtra", c_int), ("hInstance", w.HINSTANCE),
                ("hIcon", w.HICON), ("hCursor", HANDLE), ("hbrBackground", w.HBRUSH),
                ("lpszMenuName", w.LPCWSTR), ("lpszClassName", w.LPCWSTR), ("hIconSm", w.HICON)]


class KBDLLHOOKSTRUCT(Structure):
    _fields_ = [("vkCode", w.DWORD), ("scanCode", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(Structure):
    _fields_ = [("wVk", w.WORD), ("wScan", w.WORD), ("dwFlags", w.DWORD), ("time", w.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(Structure):
    _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("mouseData", w.DWORD), ("dwFlags", w.DWORD),
                ("time", w.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _INPUTUNION(Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(Structure):
    _fields_ = [("type", w.DWORD), ("u", _INPUTUNION)]


class GUID(Structure):
    _fields_ = [("Data1", w.DWORD), ("Data2", w.WORD), ("Data3", w.WORD), ("Data4", w.BYTE * 8)]

    @classmethod
    def parse(cls, text: str) -> "GUID":
        import uuid
        u = uuid.UUID(text)
        g = cls()
        g.Data1, g.Data2, g.Data3 = u.fields[0], u.fields[1], u.fields[2]
        g.Data4[:] = list(u.bytes[8:])
        return g


class NOTIFYICONDATAW(Structure):
    _fields_ = [("cbSize", w.DWORD), ("hWnd", HWND), ("uID", w.UINT), ("uFlags", w.UINT),
                ("uCallbackMessage", w.UINT), ("hIcon", w.HICON), ("szTip", w.WCHAR * 128),
                ("dwState", w.DWORD), ("dwStateMask", w.DWORD), ("szInfo", w.WCHAR * 256),
                ("uVersion", w.UINT), ("szInfoTitle", w.WCHAR * 64), ("dwInfoFlags", w.DWORD),
                ("guidItem", GUID), ("hBalloonIcon", w.HICON)]


class BLENDFUNCTION(Structure):
    _fields_ = [("BlendOp", w.BYTE), ("BlendFlags", w.BYTE), ("SourceConstantAlpha", w.BYTE),
                ("AlphaFormat", w.BYTE)]


class BITMAPINFOHEADER(Structure):
    _fields_ = [("biSize", w.DWORD), ("biWidth", w.LONG), ("biHeight", w.LONG),
                ("biPlanes", w.WORD), ("biBitCount", w.WORD), ("biCompression", w.DWORD),
                ("biSizeImage", w.DWORD), ("biXPelsPerMeter", w.LONG), ("biYPelsPerMeter", w.LONG),
                ("biClrUsed", w.DWORD), ("biClrImportant", w.DWORD)]


class MONITORINFO(Structure):
    _fields_ = [("cbSize", w.DWORD), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", w.DWORD)]


class TRACKMOUSEEVENT(Structure):
    _fields_ = [("cbSize", w.DWORD), ("dwFlags", w.DWORD), ("hwndTrack", HWND), ("dwHoverTime", w.DWORD)]


# ------------------------------------------------------------------ constants

WM_DESTROY, WM_CLOSE, WM_QUIT, WM_TIMER = 0x0002, 0x0010, 0x0012, 0x0113
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0100, 0x0101, 0x0104, 0x0105
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONUP = 0x0200, 0x0201, 0x0202, 0x0205
WM_MOUSELEAVE, WM_SETCURSOR, WM_MOUSEACTIVATE, WM_CONTEXTMENU = 0x02A3, 0x0020, 0x0021, 0x007B
WM_COMMAND, WM_NULL, WM_APP, WM_DPICHANGED = 0x0111, 0x0000, 0x8000, 0x02E0
MA_NOACTIVATE = 3
WH_KEYBOARD_LL, HC_ACTION, LLKHF_INJECTED = 13, 0, 0x10
WS_POPUP = 0x80000000
WS_EX_TOPMOST, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE, WS_EX_LAYERED = 0x8, 0x80, 0x08000000, 0x80000
SW_HIDE, SW_SHOWNOACTIVATE, SW_RESTORE = 0, 4, 9
HWND_TOPMOST = HWND(-1)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x2, 0x10, 0x40
SWP_NOZORDER = 0x4
ULW_ALPHA, AC_SRC_OVER, AC_SRC_ALPHA = 2, 0, 1
INPUT_KEYBOARD, KEYEVENTF_KEYUP = 1, 0x2
VK_CONTROL, VK_SHIFT, VK_MENU, VK_LWIN, VK_RWIN = 0x11, 0x10, 0x12, 0x5B, 0x5C
CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x2
NIM_ADD, NIM_MODIFY, NIM_DELETE, NIM_SETVERSION = 0, 1, 2, 4
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_SHOWTIP = 0x1, 0x2, 0x4, 0x80
NOTIFYICON_VERSION_4, NIN_SELECT, NIN_KEYSELECT = 4, 0x400, 0x401
MF_STRING, MF_SEPARATOR, MF_GRAYED = 0x0, 0x800, 0x1
TPM_RIGHTBUTTON, TPM_RETURNCMD, TPM_NONOTIFY = 0x2, 0x100, 0x80
IMAGE_ICON, LR_LOADFROMFILE, LR_DEFAULTSIZE = 1, 0x10, 0x40
IDC_ARROW, IDC_HAND = 32512, 32649
ERROR_ALREADY_EXISTS = 183
MONITOR_DEFAULTTONEAREST = 2
TME_LEAVE = 0x2
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = c_void_p(-4)

# ------------------------------------------------------------------ functions

GetModuleHandleW = fn(kernel32, "GetModuleHandleW", w.HMODULE, w.LPCWSTR)
GetCurrentThreadId = fn(kernel32, "GetCurrentThreadId", w.DWORD)
GetCurrentProcessId = fn(kernel32, "GetCurrentProcessId", w.DWORD)
CreateMutexW = fn(kernel32, "CreateMutexW", HANDLE, c_void_p, w.BOOL, w.LPCWSTR)
CreateEventW = fn(kernel32, "CreateEventW", HANDLE, c_void_p, w.BOOL, w.BOOL, w.LPCWSTR)
WaitForSingleObject = fn(kernel32, "WaitForSingleObject", w.DWORD, HANDLE, w.DWORD)
CloseHandle = fn(kernel32, "CloseHandle", w.BOOL, HANDLE)
GlobalAlloc = fn(kernel32, "GlobalAlloc", HANDLE, w.UINT, ctypes.c_size_t)
GlobalLock = fn(kernel32, "GlobalLock", c_void_p, HANDLE)
GlobalUnlock = fn(kernel32, "GlobalUnlock", w.BOOL, HANDLE)
GlobalFree = fn(kernel32, "GlobalFree", HANDLE, HANDLE)
OpenProcess = fn(kernel32, "OpenProcess", HANDLE, w.DWORD, w.BOOL, w.DWORD)
QueryFullProcessImageNameW = fn(kernel32, "QueryFullProcessImageNameW", w.BOOL, HANDLE, w.DWORD,
                                w.LPWSTR, POINTER(w.DWORD))
K32EnumProcesses = fn(kernel32, "K32EnumProcesses", w.BOOL, POINTER(w.DWORD), w.DWORD, POINTER(w.DWORD))

RegisterClassExW = fn(user32, "RegisterClassExW", w.ATOM, POINTER(WNDCLASSEXW))
CreateWindowExW = fn(user32, "CreateWindowExW", HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                     c_int, c_int, c_int, c_int, HWND, w.HMENU, w.HINSTANCE, c_void_p)
DestroyWindow = fn(user32, "DestroyWindow", w.BOOL, HWND)
DefWindowProcW = fn(user32, "DefWindowProcW", LRESULT, HWND, w.UINT, WPARAM, LPARAM)
GetMessageW = fn(user32, "GetMessageW", w.BOOL, POINTER(MSG), HWND, w.UINT, w.UINT)
TranslateMessage = fn(user32, "TranslateMessage", w.BOOL, POINTER(MSG))
DispatchMessageW = fn(user32, "DispatchMessageW", LRESULT, POINTER(MSG))
PostMessageW = fn(user32, "PostMessageW", w.BOOL, HWND, w.UINT, WPARAM, LPARAM)
PostThreadMessageW = fn(user32, "PostThreadMessageW", w.BOOL, w.DWORD, w.UINT, WPARAM, LPARAM)
PostQuitMessage = fn(user32, "PostQuitMessage", None, c_int)
RegisterWindowMessageW = fn(user32, "RegisterWindowMessageW", w.UINT, w.LPCWSTR)
FindWindowW = fn(user32, "FindWindowW", HWND, w.LPCWSTR, w.LPCWSTR)
SetTimer = fn(user32, "SetTimer", ULONG_PTR, HWND, ULONG_PTR, w.UINT, c_void_p)
KillTimer = fn(user32, "KillTimer", w.BOOL, HWND, ULONG_PTR)
ShowWindow = fn(user32, "ShowWindow", w.BOOL, HWND, c_int)
SetWindowPos = fn(user32, "SetWindowPos", w.BOOL, HWND, HWND, c_int, c_int, c_int, c_int, w.UINT)
IsWindowVisible = fn(user32, "IsWindowVisible", w.BOOL, HWND)
IsIconic = fn(user32, "IsIconic", w.BOOL, HWND)
GetForegroundWindow = fn(user32, "GetForegroundWindow", HWND)
SetForegroundWindow = fn(user32, "SetForegroundWindow", w.BOOL, HWND)
GetWindowThreadProcessId = fn(user32, "GetWindowThreadProcessId", w.DWORD, HWND, POINTER(w.DWORD))
GetClassNameW = fn(user32, "GetClassNameW", c_int, HWND, w.LPWSTR, c_int)
GetWindowTextW = fn(user32, "GetWindowTextW", c_int, HWND, w.LPWSTR, c_int)
EnumWindowsProc = WINFUNCTYPE(w.BOOL, HWND, LPARAM)
EnumWindows = fn(user32, "EnumWindows", w.BOOL, EnumWindowsProc, LPARAM)
SetWindowsHookExW = fn(user32, "SetWindowsHookExW", w.HHOOK, c_int, HOOKPROC, w.HINSTANCE, w.DWORD)
UnhookWindowsHookEx = fn(user32, "UnhookWindowsHookEx", w.BOOL, w.HHOOK)
CallNextHookEx = fn(user32, "CallNextHookEx", LRESULT, w.HHOOK, c_int, WPARAM, LPARAM)
SendInput = fn(user32, "SendInput", w.UINT, w.UINT, POINTER(INPUT), c_int)
GetAsyncKeyState = fn(user32, "GetAsyncKeyState", w.SHORT, c_int)
OpenClipboard = fn(user32, "OpenClipboard", w.BOOL, HWND)
CloseClipboard = fn(user32, "CloseClipboard", w.BOOL)
EmptyClipboard = fn(user32, "EmptyClipboard", w.BOOL)
GetClipboardData = fn(user32, "GetClipboardData", HANDLE, w.UINT)
SetClipboardData = fn(user32, "SetClipboardData", HANDLE, w.UINT, HANDLE)
IsClipboardFormatAvailable = fn(user32, "IsClipboardFormatAvailable", w.BOOL, w.UINT)
GetClipboardSequenceNumber = fn(user32, "GetClipboardSequenceNumber", w.DWORD)
RegisterClipboardFormatW = fn(user32, "RegisterClipboardFormatW", w.UINT, w.LPCWSTR)
LoadImageW = fn(user32, "LoadImageW", HANDLE, w.HINSTANCE, w.LPCWSTR, w.UINT, c_int, c_int, w.UINT)
LoadCursorW = fn(user32, "LoadCursorW", HANDLE, w.HINSTANCE, c_void_p)
SetCursor = fn(user32, "SetCursor", HANDLE, HANDLE)
DestroyIcon = fn(user32, "DestroyIcon", w.BOOL, w.HICON)
CreatePopupMenu = fn(user32, "CreatePopupMenu", w.HMENU)
AppendMenuW = fn(user32, "AppendMenuW", w.BOOL, w.HMENU, w.UINT, ULONG_PTR, w.LPCWSTR)
TrackPopupMenu = fn(user32, "TrackPopupMenu", w.BOOL, w.HMENU, w.UINT, c_int, c_int, c_int, HWND, c_void_p)
DestroyMenu = fn(user32, "DestroyMenu", w.BOOL, w.HMENU)
GetCursorPos = fn(user32, "GetCursorPos", w.BOOL, POINTER(POINT))
MonitorFromPoint = fn(user32, "MonitorFromPoint", w.HMONITOR, POINT, w.DWORD)
MonitorFromWindow = fn(user32, "MonitorFromWindow", w.HMONITOR, HWND, w.DWORD)
GetMonitorInfoW = fn(user32, "GetMonitorInfoW", w.BOOL, w.HMONITOR, POINTER(MONITORINFO))
GetDC = fn(user32, "GetDC", w.HDC, HWND)
ReleaseDC = fn(user32, "ReleaseDC", c_int, HWND, w.HDC)
UpdateLayeredWindow = fn(user32, "UpdateLayeredWindow", w.BOOL, HWND, w.HDC, POINTER(POINT), POINTER(SIZE),
                         w.HDC, POINTER(POINT), w.COLORREF, POINTER(BLENDFUNCTION), w.DWORD)
TrackMouseEvent = fn(user32, "TrackMouseEvent", w.BOOL, POINTER(TRACKMOUSEEVENT))
SetProcessDpiAwarenessContext = fn(user32, "SetProcessDpiAwarenessContext", w.BOOL, c_void_p)
GetDpiForWindow = fn(user32, "GetDpiForWindow", w.UINT, HWND)
AllowSetForegroundWindow = fn(user32, "AllowSetForegroundWindow", w.BOOL, w.DWORD)

CreateCompatibleDC = fn(gdi32, "CreateCompatibleDC", w.HDC, w.HDC)
DeleteDC = fn(gdi32, "DeleteDC", w.BOOL, w.HDC)
CreateDIBSection = fn(gdi32, "CreateDIBSection", w.HBITMAP, w.HDC, c_void_p, w.UINT, POINTER(c_void_p), HANDLE, w.DWORD)
SelectObject = fn(gdi32, "SelectObject", w.HGDIOBJ, w.HDC, w.HGDIOBJ)
DeleteObject = fn(gdi32, "DeleteObject", w.BOOL, w.HGDIOBJ)

Shell_NotifyIconW = fn(shell32, "Shell_NotifyIconW", w.BOOL, w.DWORD, POINTER(NOTIFYICONDATAW))
GetDpiForMonitor = fn(ctypes.WinDLL("shcore"), "GetDpiForMonitor", ctypes.c_long, w.HMONITOR, c_int,
                      POINTER(c_uint), POINTER(c_uint))

CoInitializeEx = fn(ole32, "CoInitializeEx", ctypes.c_long, c_void_p, w.DWORD)
CoUninitialize = fn(ole32, "CoUninitialize", None)
CoCreateInstance = fn(ole32, "CoCreateInstance", ctypes.c_long, POINTER(GUID), c_void_p, w.DWORD,
                      POINTER(GUID), POINTER(c_void_p))

DwmSetWindowAttribute = fn(dwmapi, "DwmSetWindowAttribute", ctypes.c_long, HWND, w.DWORD, c_void_p, w.DWORD)


# ------------------------------------------------------------------ helpers

def run_message_loop() -> None:
    msg = MSG()
    while GetMessageW(byref(msg), None, 0, 0) > 0:
        TranslateMessage(byref(msg))
        DispatchMessageW(byref(msg))


def window_pid(hwnd) -> int:
    pid = w.DWORD(0)
    GetWindowThreadProcessId(hwnd, byref(pid))
    return pid.value


def class_name(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_text(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    GetWindowTextW(hwnd, buf, 256)
    return buf.value


def process_path(pid: int) -> str | None:
    h = OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = w.DWORD(1024)
        return buf.value if QueryFullProcessImageNameW(h, 0, buf, byref(n)) else None
    finally:
        CloseHandle(h)


def all_pids() -> list[int]:
    arr = (w.DWORD * 4096)()
    needed = w.DWORD(0)
    if not K32EnumProcesses(arr, sizeof(arr), byref(needed)):
        return []
    return list(arr[: needed.value // sizeof(w.DWORD)])


def key_down(vk: int) -> bool:
    return bool(GetAsyncKeyState(vk) & 0x8000)


def last_error() -> int:
    return ctypes.get_last_error()


def loword(v: int) -> int:
    return v & 0xFFFF


def hiword(v: int) -> int:
    return (v >> 16) & 0xFFFF


def signed16(v: int) -> int:
    v &= 0xFFFF
    return v - 0x10000 if v & 0x8000 else v
