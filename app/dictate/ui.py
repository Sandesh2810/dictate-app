"""Dictate's own windows, all on one UI thread: a hidden window that owns the tray icon and
receives calls from other threads, and the floating bar shown while dictating.

The bar never takes the keyboard away from the app being typed in: it is a no-activate,
topmost tool window, drawn with per-pixel transparency (UpdateLayeredWindow)."""
from __future__ import annotations

import ctypes
import logging
import math
import queue
import threading
import time
from ctypes import byref, sizeof
from pathlib import Path

from . import gdip
from . import win32 as W
from .gdip import argb

log = logging.getLogger(__name__)

MSG_CLASS = "DictateMsgWindow"
BAR_CLASS = "DictateBarWindow"
WM_TRAY = W.WM_APP + 1
WM_ACTIVATE_OTHER = W.WM_APP + 2   # from a second copy of Dictate: wParam 1 History, 2 Settings, 3 quit
WM_CALL = W.WM_APP + 3
TIMER_ANIM = 1

# Logical size of the bar window (room around the pill for its shadow; the pill is drawn at
# its right end, and only the pill and its shadow show) and of the pill.
BAR_W, BAR_H = 400, 56
PILL_H = 36
PILL_RIGHT = 10       # room right of the pill, inside the window, for its shadow
LIVE_W = 266          # pill width while listening
ABOVE_TASKBAR = 6
FROM_RIGHT = 8        # gap between the window and the right edge of the screen
DOT = 40              # logical size of the window when the bar has shrunk to a dot
DISC = 13             # radius of the dot's dark disc
SHRINK_AFTER = 10.0   # seconds of listening before the bar shrinks to a dot

ID_HISTORY, ID_SETTINGS, ID_QUIT = 1, 2, 3


def bar_rect(work: tuple[int, int, int, int], scale: float, mini: bool = False) -> tuple[int, int, int, int]:
    """Where the bar goes, in physical pixels: the bottom right corner of the screen's work
    area, just above the taskbar's clock. mini: the small dot it shrinks to.
    work = (left, top, right, bottom)."""
    _left, _top, right, bottom = work
    w, h = (DOT, DOT) if mini else (BAR_W, BAR_H)
    wd, ht = round(w * scale), round(h * scale)
    return right - wd - round(FROM_RIGHT * scale), bottom - ht - round(ABOVE_TASKBAR * scale), wd, ht


class Bar:
    BADGE = {"listening": "LISTENING", "paused": "PAUSED", "working": "POLISHING", "done": "TYPED",
             "error": "NOT TYPED", "starting": "STARTING"}
    LIVE = ("starting", "listening", "paused")  # the states with a timer and buttons
    COLORS = {  # text, fill, ring
        "starting": ("#cfcac3", "#222226", "#7d7a78"),
        "listening": ("#ffb072", "#2e1c0f", "#ff9447"),
        "paused": ("#ffd27a", "#2e2610", "#f5b942"),
        "working": ("#ffcf9e", "#26201a", "#e8a66a"),
        "done": ("#8fdca3", "#10261a", "#5cc77e"),
        "error": ("#ff8f87", "#2e1210", "#ff6b62"),
    }

    def __init__(self, hinst, on_action, status):
        self.on_action = on_action      # "pause" | "finish" | "cancel"
        self.status = status            # () -> (level 0..1, elapsed seconds)
        self.state, self.message = "hidden", ""
        self.level = 0.0
        self.t = 0.0
        self.last_elapsed = 0.0  # the time stays on screen after talking stops
        self.hover = None
        self.scale = 1.0
        self.size = (BAR_W, BAR_H)
        self.pos = (0, 0)
        self.work = (0, 0, BAR_W, BAR_H)
        self.mini = False      # shrunk to a dot after SHRINK_AFTER seconds of listening
        self.quiet = False     # shrunk during this dictation: no "Polishing" / "Typed" after it
        self.shown_at = 0.0
        self._proc = W.WNDPROC(self._wndproc)
        wc = W.WNDCLASSEXW()
        wc.cbSize = sizeof(W.WNDCLASSEXW)
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.lpszClassName = BAR_CLASS
        wc.hCursor = W.LoadCursorW(None, ctypes.c_void_p(W.IDC_ARROW))
        W.RegisterClassExW(byref(wc))
        ex = W.WS_EX_LAYERED | W.WS_EX_TOPMOST | W.WS_EX_TOOLWINDOW | W.WS_EX_NOACTIVATE
        self.hwnd = W.CreateWindowExW(ex, BAR_CLASS, "Dictate bar", W.WS_POPUP, 0, 0, BAR_W, BAR_H,
                                      None, None, hinst, None)
        self._buttons: dict[str, tuple[float, float, float]] = {}

    # ---------------------------------------------------------------- state
    def set_state(self, state: str, message: str = "", fresh: bool = False) -> None:
        if fresh:
            self.level, self.last_elapsed = 0.0, 0.0
            self.mini, self.quiet, self.shown_at = False, False, time.monotonic()
        if state in ("working", "done") and (self.mini or self.quiet):
            self.quiet = True
            state = "hidden"   # it shrank while you talked: let go and it is gone
        elif state == "error":
            self.mini = False  # a problem always gets the full bar
        self.state, self.message = state, message
        if state == "hidden":
            W.KillTimer(self.hwnd, TIMER_ANIM)
            W.ShowWindow(self.hwnd, W.SW_HIDE)
            return
        if not W.IsWindowVisible(self.hwnd):
            self._place()
            self._render()
            W.ShowWindow(self.hwnd, W.SW_SHOWNOACTIVATE)
            W.SetWindowPos(self.hwnd, W.HWND_TOPMOST, 0, 0, 0, 0, W.SWP_NOMOVE | W.SWP_NOSIZE | W.SWP_NOACTIVATE)
            W.SetTimer(self.hwnd, TIMER_ANIM, 33, None)
        self._resize()
        self._render()

    def _place(self) -> None:
        pt = W.POINT()
        W.GetCursorPos(byref(pt))
        mon = W.MonitorFromPoint(pt, W.MONITOR_DEFAULTTONEAREST)
        mi = W.MONITORINFO()
        mi.cbSize = sizeof(mi)
        W.GetMonitorInfoW(mon, byref(mi))
        dx, dy = ctypes.c_uint(96), ctypes.c_uint(96)
        W.GetDpiForMonitor(mon, 0, byref(dx), byref(dy))
        self.scale = dx.value / 96
        r = mi.rcWork
        self.work = (r.left, r.top, r.right, r.bottom)
        self._resize()

    def _resize(self) -> None:
        x, y, wd, ht = bar_rect(self.work, self.scale, self.mini)
        self.pos, self.size = (x, y), (wd, ht)

    def _set_mini(self, on: bool) -> None:
        self.mini, self.hover = on, None
        if not on:
            self.shown_at = time.monotonic()  # another SHRINK_AFTER seconds before it shrinks again
        self._resize()

    # ---------------------------------------------------------------- drawing
    def _render(self) -> None:
        if self.state == "hidden":
            return
        if (self.state in self.LIVE and not self.mini and self.hover is None
                and time.monotonic() - self.shown_at >= SHRINK_AFTER):
            self._set_mini(True)
        wd, ht = self.size
        level, elapsed = self.status()
        if self.state in self.LIVE:
            self.last_elapsed = elapsed
        elapsed = self.last_elapsed
        want = level if self.state == "listening" else 0.12 if self.state == "working" else 0.0
        self.level += (want - self.level) * 0.25
        self.t += 0.004 if self.state == "paused" else 0.05

        screen = W.GetDC(None)
        mem = W.CreateCompatibleDC(screen)
        bmi = W.BITMAPINFOHEADER(sizeof(W.BITMAPINFOHEADER), wd, -ht, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        dib = W.CreateDIBSection(screen, byref(bmi), 0, byref(bits), None, 0)
        old = W.SelectObject(mem, dib)
        try:
            c = gdip.Canvas(bits.value, wd, ht, self.scale)
            try:
                self._draw(c, elapsed)
            finally:
                c.close()
            blend = W.BLENDFUNCTION(W.AC_SRC_OVER, 0, 255, W.AC_SRC_ALPHA)
            W.UpdateLayeredWindow(self.hwnd, screen, byref(W.POINT(*self.pos)), byref(W.SIZE(wd, ht)),
                                  mem, byref(W.POINT(0, 0)), 0, byref(blend), W.ULW_ALPHA)
        finally:
            W.SelectObject(mem, old)
            W.DeleteObject(dib)
            W.DeleteDC(mem)
            W.ReleaseDC(None, screen)

    def _label(self, elapsed: float) -> str:
        if self.state in self.LIVE:
            secs = int(elapsed)
            return f"{secs // 60:02d}:{secs % 60:02d}"
        if self.state == "done" and self.message:
            return self.message.upper()
        return self.BADGE.get(self.state, self.state.upper())

    def _badge_w(self, label: str) -> float:
        return 62 if self.state in self.LIVE else 26 + 6.3 * len(label)

    def _pill_width(self, label: str = "") -> float:
        if self.state in self.LIVE:
            return LIVE_W
        bw = self._badge_w(label or self._label(0))
        if self.state == "working":
            return 38 + bw + 6 + 70 + 12
        if self.state == "error" and self.message:
            return min(BAR_W - 2 * PILL_RIGHT, 38 + bw + 8 + 5.6 * len(self.message) + 14)
        return 38 + bw + 12

    def _draw(self, c: gdip.Canvas, elapsed: float) -> None:
        if self.mini:
            self._draw_dot(c)
            return
        label = self._label(elapsed)
        pw = self._pill_width(label)
        px, py = BAR_W - PILL_RIGHT - pw, (BAR_H - PILL_H) / 2
        # soft shadow
        for i in range(5, 0, -1):
            b = c.solid(argb("#000000", 0.04))
            c.round_rect(px - i, py - i + 3, pw + 2 * i, PILL_H + 2 * i, PILL_H / 2 + i, brush=b)
            gdip.GdipDeleteBrush(b)
        # pill
        b = c.gradient(px, py, px + pw, py + PILL_H,
                       [(0, argb("#1f1f23")), (0.45, argb("#161618")), (1, argb("#0d0d0f"))])
        border = c.pen(argb("#ffffff", 0.09), 1)
        c.round_rect(px, py, pw, PILL_H, PILL_H / 2, brush=b, pen=border)
        gdip.GdipDeleteBrush(b)
        gdip.GdipDeletePen(border)

        self._draw_mic(c, px + 7, py + 5, 26 / 44)
        x = px + 38
        live = self.state in self.LIVE
        # badge: status dot with the timer while listening, else the state's name
        text, fill, ring = self.COLORS.get(self.state, self.COLORS["working"])
        bw = self._badge_w(label)
        fb, rp = c.solid(argb(fill, 0.9)), c.pen(argb(ring), 1.2)
        c.round_rect(x, py + 8, bw, 20, 10, brush=fb, pen=rp)
        gdip.GdipDeleteBrush(fb)
        gdip.GdipDeletePen(rp)
        pulse = 0.35 + 0.65 * (0.5 + 0.5 * math.cos(time.monotonic() * 5.2)) if self.state == "listening" else 1
        dot = c.solid(argb(ring, pulse))
        c.ellipse(x + 7, py + 15, 6, 6, dot)
        gdip.GdipDeleteBrush(dot)
        c.text(label, x + 16, py + 8, bw - 18, 20, 10.5 if live else 9.5, argb(text), bold=True)
        wx = x + bw + 6
        if live:
            self._draw_wave(c, wx, py + 5, 64, PILL_H - 10)
        elif self.state == "working":
            self._draw_wave(c, wx, py + 5, px + pw - 12 - wx, PILL_H - 10)
        elif self.state == "error" and self.message:
            c.text(self.message, x + bw + 8, py, px + pw - 12 - (x + bw + 8), PILL_H, 10.5, argb("#cfcac3"))
        self._buttons = {}
        if live:
            for i, name in enumerate(("pause", "finish", "cancel")):
                self._draw_button(c, name, px + pw - 23 - 25 * (2 - i), py + PILL_H / 2)

    def _draw_mic(self, c, x, y, k=1.0) -> None:
        """The microphone logo in a 44 x 44 box at (x, y), scaled by k."""
        def X(v): return x + v * k
        def Y(v): return y + v * k
        grad = c.gradient(x, y, x, Y(44), [(0, argb("#ffd2a8")), (0.5, argb("#ffb072")), (1, argb("#ff8a3d"))])
        pen = c.pen(grad, 2.4 * k, brush=True)
        body = c.gradient(x, y, x, Y(30), [(0, argb("#ffe4cc")), (0.6, argb("#ffc08a")), (1, argb("#ff9a52"))])
        c.round_rect(X(15), Y(4), 14 * k, 22 * k, 7 * k, brush=body)
        c.arc(X(10), Y(10), 24 * k, 22 * k, 0, 180, pen)
        c.line(X(22), Y(32), X(22), Y(38), pen)
        c.line(X(16), Y(38), X(28), Y(38), pen)
        pink, violet = c.pen(argb("#ff9447"), 2.2 * k), c.pen(argb("#ffcf9e"), 2.2 * k)
        c.arc(X(4), Y(8), 14 * k, 22 * k, 120, 120, pink)
        c.arc(X(26), Y(8), 14 * k, 22 * k, -60, 120, violet)
        for o in (grad, body):
            gdip.GdipDeleteBrush(o)
        for p in (pen, pink, violet):
            gdip.GdipDeletePen(p)

    def _draw_dot(self, c) -> None:
        """The shrunk bar: a dark disc with a pulsing dot, red while listening, amber when
        paused, and a ring that follows your voice. Click it for the full bar."""
        cx = cy = DOT / 2
        d = DISC
        _text, _fill, ring = self.COLORS["paused" if self.state == "paused" else "listening"]
        for i in range(5, 0, -1):  # soft shadow
            b = c.solid(argb("#000000", 0.05))
            c.ellipse(cx - d - i, cy - d - i + 2, 2 * (d + i), 2 * (d + i), b)
            gdip.GdipDeleteBrush(b)
        disc = c.gradient(cx - d, cy - d, cx + d, cy + d, [(0, argb("#222226")), (1, argb("#0d0d0f"))])
        border = c.pen(argb("#ffffff", 0.14) if self.hover is None else argb("#ffffff", 0.4), 1)
        c.ellipse(cx - d, cy - d, 2 * d, 2 * d, disc)
        c.arc(cx - d, cy - d, 2 * d, 2 * d, 0, 360, border)
        gdip.GdipDeleteBrush(disc)
        gdip.GdipDeletePen(border)
        if self.state == "listening":
            r = 6.5 + 5 * self.level  # voice ring
            p = c.pen(argb(ring, 0.25 + 0.5 * self.level), 1.6)
            c.arc(cx - r, cy - r, 2 * r, 2 * r, 0, 360, p)
            gdip.GdipDeletePen(p)
        pulse = 0.45 + 0.55 * (0.5 + 0.5 * math.cos(time.monotonic() * 5.2)) if self.state == "listening" else 1
        dot = c.solid(argb(ring, pulse))
        c.ellipse(cx - 4, cy - 4, 8, 8, dot)
        gdip.GdipDeleteBrush(dot)
        self._buttons = {"expand": (cx, cy, d)}

    def _draw_wave(self, c, x, y, wd, ht) -> None:
        grad = c.gradient(x, 0, x + wd, 0, [(0, argb("#ff7a2e")), (0.2, argb("#ffa25c")), (0.4, argb("#ffc58f")),
                                            (0.55, argb("#ffe0c2")), (0.7, argb("#ffb072")), (0.85, argb("#ff9447")),
                                            (1, argb("#ff7a2e"))])
        cy = y + ht / 2
        amp = (ht / 2 - 3) * (0.06 + 0.94 * self.level)
        t = self.t
        for k in range(5):
            # a few moving bumps, quiet at both ends
            pen = c.pen(grad, 1.5, brush=True)
            ph, f = k * 1.1 + t * (1 + k * 0.1), 2.0 + k * 0.22
            sc = 0.55 + 0.45 * math.cos((k / 4 - 0.5) * math.pi)
            pts = []
            for i in range(61):
                u = i / 60
                env = math.sin(math.pi * u) ** 1.5 * (0.55 + 0.45 * math.sin(u * 9 + t * 1.7) * math.sin(u * 4.3 - t * 1.1))
                pts.append((x + u * wd, cy + amp * sc * env * math.sin(2 * math.pi * f * u + ph)))
            c.lines(pts, pen)
            gdip.GdipDeletePen(pen)
        gdip.GdipDeleteBrush(grad)

    def _draw_button(self, c, name, cx, cy, r=11) -> None:
        k = r / 16  # the icons were drawn for a 16 px radius
        self._buttons[name] = (cx, cy, r)
        if name == "finish":
            b = c.gradient(cx - r, cy - r, cx + r, cy + r, [(0, argb("#ffc08a")), (1, argb("#ff8a3d"))])
            c.ellipse(cx - r, cy - r, 2 * r, 2 * r, b)
            gdip.GdipDeleteBrush(b)
        elif self.hover == name:
            b = c.solid(argb("#ffffff", 0.12))
            c.ellipse(cx - r, cy - r, 2 * r, 2 * r, b)
            gdip.GdipDeleteBrush(b)
        if name == "finish":
            col = argb("#1a0f06")          # dark tick on the orange button
        else:
            col = argb("#ffffff") if self.hover == name else argb("#cfcac3")
        if name == "pause" and self.state == "paused":   # play
            b = c.solid(col)
            c.polygon([(cx - 3.5 * k, cy - 6 * k), (cx - 3.5 * k, cy + 6 * k), (cx + 6 * k, cy)], b)
            gdip.GdipDeleteBrush(b)
        elif name == "pause":
            b = c.solid(col)
            c.round_rect(cx - 5.5 * k, cy - 6 * k, 3.5 * k, 12 * k, 1, brush=b)
            c.round_rect(cx + 2 * k, cy - 6 * k, 3.5 * k, 12 * k, 1, brush=b)
            gdip.GdipDeleteBrush(b)
        elif name == "finish":
            p = c.pen(col, 2.3 * k)
            c.lines([(cx - 5 * k, cy + 0.5 * k), (cx - 1.5 * k, cy + 4 * k), (cx + 5.5 * k, cy - 4 * k)], p)
            gdip.GdipDeletePen(p)
        else:
            p = c.pen(col, 2 * k)
            c.line(cx - 4.5 * k, cy - 4.5 * k, cx + 4.5 * k, cy + 4.5 * k, p)
            c.line(cx + 4.5 * k, cy - 4.5 * k, cx - 4.5 * k, cy + 4.5 * k, p)
            gdip.GdipDeletePen(p)

    # ---------------------------------------------------------------- input
    def _hit(self, lparam) -> str | None:
        x = W.signed16(lparam) / self.scale
        y = W.signed16(lparam >> 16) / self.scale
        for name, (cx, cy, r) in self._buttons.items():
            if (x - cx) ** 2 + (y - cy) ** 2 <= (r + 2) ** 2:
                return name
        return None

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == W.WM_TIMER and wparam == TIMER_ANIM:
                self._render()
                return 0
            if msg == W.WM_MOUSEACTIVATE:
                return W.MA_NOACTIVATE
            if msg == W.WM_MOUSEMOVE:
                h = self._hit(lparam)
                if h != self.hover:
                    self.hover = h
                    tme = W.TRACKMOUSEEVENT(sizeof(W.TRACKMOUSEEVENT), W.TME_LEAVE, hwnd, 0)
                    W.TrackMouseEvent(byref(tme))
                return 0
            if msg == W.WM_MOUSELEAVE:
                self.hover = None
                return 0
            if msg == W.WM_SETCURSOR and self.hover:
                W.SetCursor(W.LoadCursorW(None, ctypes.c_void_p(W.IDC_HAND)))
                return 1
            if msg == W.WM_LBUTTONUP:
                h = self._hit(lparam)
                if h == "expand":
                    self._set_mini(False)
                    self._render()
                elif h:
                    self.on_action(h)
                return 0
        except Exception:
            log.exception("bar")
        return W.DefWindowProcW(hwnd, msg, wparam, lparam)


class UI:
    """Starts the UI thread. Other threads use call() to run code on it."""

    def __init__(self, icon_path: Path, tooltip: str, on_menu, on_bar_action, bar_status):
        self.icon_path, self.tooltip = icon_path, tooltip
        self.on_menu = on_menu             # "history" | "settings" | "quit"
        self.on_bar_action = on_bar_action
        self.bar_status = bar_status
        self.calls: queue.Queue = queue.Queue()
        self.hwnd = None
        self.bar: Bar | None = None
        self._icon = None
        self._taskbar_created = W.RegisterWindowMessageW("TaskbarCreated")
        self._proc = W.WNDPROC(self._wndproc)
        self._ready = threading.Event()
        self.thread = threading.Thread(target=self._run, name="ui", daemon=True)

    def start(self) -> None:
        self.thread.start()
        if not self._ready.wait(10) or not self.hwnd:
            raise OSError("the tray icon could not be created")

    def call(self, f) -> None:
        self.calls.put(f)
        if self.hwnd:
            W.PostMessageW(self.hwnd, WM_CALL, 0, 0)

    def quit(self) -> None:
        self.call(lambda: W.DestroyWindow(self.hwnd))

    # ---------------------------------------------------------------- thread
    def _run(self) -> None:
        try:
            hinst = W.GetModuleHandleW(None)
            wc = W.WNDCLASSEXW()
            wc.cbSize = sizeof(W.WNDCLASSEXW)
            wc.lpfnWndProc = self._proc
            wc.hInstance = hinst
            wc.lpszClassName = MSG_CLASS
            W.RegisterClassExW(byref(wc))
            self.hwnd = W.CreateWindowExW(0, MSG_CLASS, "Dictate", 0, 0, 0, 0, 0, None, None, hinst, None)
            self.bar = Bar(hinst, self.on_bar_action, self.bar_status)
            self._add_icon()
        except Exception:
            log.exception("ui start")
        finally:
            self._ready.set()
        W.run_message_loop()

    def _nid(self) -> W.NOTIFYICONDATAW:
        nid = W.NOTIFYICONDATAW()
        nid.cbSize = sizeof(nid)
        nid.hWnd = self.hwnd
        nid.uID = 1
        return nid

    def _add_icon(self) -> None:
        if not self._icon:
            size = 32 if self._dpi() > 120 else 16
            self._icon = W.LoadImageW(None, str(self.icon_path), W.IMAGE_ICON, size, size, W.LR_LOADFROMFILE)
        nid = self._nid()
        nid.uFlags = W.NIF_MESSAGE | W.NIF_ICON | W.NIF_TIP | W.NIF_SHOWTIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._icon
        nid.szTip = self.tooltip[:127]
        W.Shell_NotifyIconW(W.NIM_ADD, byref(nid))
        nid.uVersion = W.NOTIFYICON_VERSION_4
        W.Shell_NotifyIconW(W.NIM_SETVERSION, byref(nid))

    def _dpi(self) -> int:
        try:
            return W.GetDpiForWindow(self.hwnd) or 96
        except OSError:
            return 96

    def set_tooltip(self, text: str) -> None:
        def f():
            self.tooltip = text
            nid = self._nid()
            nid.uFlags = W.NIF_TIP | W.NIF_SHOWTIP
            nid.szTip = text[:127]
            W.Shell_NotifyIconW(W.NIM_MODIFY, byref(nid))
        self.call(f)

    def _menu(self) -> None:
        m = W.CreatePopupMenu()
        W.AppendMenuW(m, W.MF_STRING, ID_HISTORY, "History")
        W.AppendMenuW(m, W.MF_STRING, ID_SETTINGS, "Settings")
        W.AppendMenuW(m, W.MF_SEPARATOR, 0, None)
        W.AppendMenuW(m, W.MF_STRING, ID_QUIT, "Quit Dictate")
        pt = W.POINT()
        W.GetCursorPos(byref(pt))
        W.SetForegroundWindow(self.hwnd)  # so the menu closes when clicking elsewhere
        cmd = W.TrackPopupMenu(m, W.TPM_RIGHTBUTTON | W.TPM_RETURNCMD | W.TPM_NONOTIFY, pt.x, pt.y, 0, self.hwnd, None)
        W.PostMessageW(self.hwnd, W.WM_NULL, 0, 0)
        W.DestroyMenu(m)
        choice = {ID_HISTORY: "history", ID_SETTINGS: "settings", ID_QUIT: "quit"}.get(cmd)
        if choice:
            self.on_menu(choice)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_CALL:
                while True:
                    try:
                        f = self.calls.get_nowait()
                    except queue.Empty:
                        break
                    try:
                        f()
                    except Exception:
                        log.exception("ui call")
                return 0
            if msg == WM_TRAY:
                event = W.loword(lparam)
                if event in (W.NIN_SELECT, W.NIN_KEYSELECT):
                    self.on_menu("history")
                elif event == W.WM_CONTEXTMENU:
                    self._menu()
                return 0
            if msg == WM_ACTIVATE_OTHER:
                self.on_menu({2: "settings", 3: "quit"}.get(wparam, "history"))
                return 0
            if msg == self._taskbar_created:   # Explorer restarted: put the icon back
                self._add_icon()
                return 0
            if msg == W.WM_DESTROY:
                W.Shell_NotifyIconW(W.NIM_DELETE, byref(self._nid()))
                W.PostQuitMessage(0)
                return 0
        except Exception:
            log.exception("ui")
        return W.DefWindowProcW(hwnd, msg, wparam, lparam)
