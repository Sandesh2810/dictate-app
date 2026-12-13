"""The window (dictation, History, Settings) is a local web page shown in a Microsoft Edge
app window. This serves it on 127.0.0.1 only, from a random port.

Every API call and the event stream need a random token that only the page opened by
Dictate knows, and the Host header must be our own address, so other programs and web
pages on this PC cannot use the API."""
from __future__ import annotations

import ctypes
import json
import logging
import os
import queue
import secrets
import shutil
import subprocess
import threading
import time
import winreg
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import win32 as W

log = logging.getLogger(__name__)
UI_DIR = Path(__file__).resolve().parent / "ui"
# The window's size (logical pixels, title bar included). Chosen so the page shows at
# 100 %: its smallest text is 10.5 px and help text 11.5 px, Windows' own small-text sizes.
# The page shrinks to fit narrower windows only down to 85 %, so text never gets tiny.
# On a small screen the window is capped at SCREEN_SHARE of the work area.
WINDOW_SIZE = (900, 720)
SCREEN_SHARE = 0.9
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".ico": "image/x-icon", ".png": "image/png", ".svg": "image/svg+xml", ".css": "text/css; charset=utf-8"}


class WebServer:
    def __init__(self, api, profile_dir: Path):
        self.api = api                     # name -> callable(**args) -> JSON-able
        self.profile_dir = profile_dir
        self.token = secrets.token_urlsafe(24)
        self.clients: list[queue.Queue] = []
        self.lock = threading.Lock()
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):  # never log requests: they may carry an API key
                pass

            def _ok_host(self) -> bool:
                return self.headers.get("Host") == f"127.0.0.1:{server.port}"

            def _send(self, code: int, body: bytes, ctype: str) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy",
                                 "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                                 "style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if not self._ok_host():
                    return self._send(403, b"forbidden", "text/plain")
                url = urlparse(self.path)
                if url.path == "/events":
                    if parse_qs(url.query).get("t", [""])[0] != server.token:
                        return self._send(403, b"forbidden", "text/plain")
                    return server._stream(self)
                name = "index.html" if url.path == "/" else url.path.lstrip("/")
                f = (UI_DIR / name).resolve()
                if f.parent != UI_DIR or not f.is_file():
                    return self._send(404, b"not found", "text/plain")
                self._send(200, f.read_bytes(), TYPES.get(f.suffix, "application/octet-stream"))

            def do_POST(self):
                url = urlparse(self.path)
                n = int(self.headers.get("Content-Length") or 0)
                if n > 1_000_000:
                    self.close_connection = True
                    return self._send(413, b"too large", "text/plain")
                body = self.rfile.read(n)  # read it even when refusing, or Windows resets the connection
                if (not self._ok_host() or self.headers.get("X-Dictate-Token") != server.token
                        or not url.path.startswith("/api/")):
                    return self._send(403, b"forbidden", "text/plain")
                try:
                    args = json.loads(body or b"{}")
                    f = server.api.get(url.path[5:])
                    if f is None or not isinstance(args, dict):
                        raise ValueError("unknown request")
                    out = {"ok": True, "value": f(**args)}
                except Exception as e:  # shown to the user, like the earlier version's errors
                    if not isinstance(e, (ValueError, OSError)):
                        log.exception("api %s", url.path)
                    out = {"ok": False, "error": str(e) or type(e).__name__}
                self._send(200, json.dumps(out).encode(), "application/json")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]

    def start(self) -> None:
        threading.Thread(target=self.httpd.serve_forever, name="web", daemon=True).start()

    def stop(self) -> None:
        self.emit("app-quit", None)
        self.httpd.shutdown()

    # ---------------------------------------------------------------- events
    def _stream(self, h: BaseHTTPRequestHandler) -> None:
        q: queue.Queue = queue.Queue()
        with self.lock:
            self.clients.append(q)
        log.info("window connected")
        try:
            h.send_response(200)
            h.send_header("Content-Type", "text/event-stream")
            h.send_header("Cache-Control", "no-store")
            h.end_headers()
            h.wfile.write(b": connected\n\n")
            h.wfile.flush()
            while True:
                try:
                    item = q.get(timeout=15)
                except queue.Empty:
                    item = None
                if item is None:
                    h.wfile.write(b": keep-alive\n\n")
                else:
                    name, payload = item
                    h.wfile.write(f"data: {json.dumps({'event': name, 'payload': payload})}\n\n".encode())
                h.wfile.flush()
                if item and item[0] == "app-quit":
                    return
        except OSError:
            pass
        finally:
            with self.lock:
                self.clients.remove(q)
            log.info("window disconnected")
            h.close_connection = True

    def emit(self, name: str, payload) -> None:
        with self.lock:
            for q in self.clients:
                q.put((name, payload))

    def window_open(self) -> bool:
        with self.lock:
            return bool(self.clients)

    # ---------------------------------------------------------------- the Edge window
    def show(self, tab: str = "main") -> None:
        """Bring the window to the front on `tab`, opening it if it is not open."""
        if self.window_open():
            self.emit("show-tab", tab)
            hwnd = find_window()
            if hwnd:
                if W.IsIconic(hwnd):
                    W.ShowWindow(hwnd, W.SW_RESTORE)
                W.SetForegroundWindow(hwnd)
                return
        url = f"http://127.0.0.1:{self.port}/?t={self.token}#{tab}"
        edge = edge_path()
        if edge:
            self.profile_dir.mkdir(parents=True, exist_ok=True)
            forget_window_size(self.profile_dir)
            W.AllowSetForegroundWindow(0xFFFFFFFF)  # ASFW_ANY: let the new window come to the front
            subprocess.Popen([edge, f"--app={url}", f"--user-data-dir={self.profile_dir}", "--no-first-run",
                              "--no-default-browser-check", "--window-size=%d,%d" % WINDOW_SIZE, "--disable-sync",
                              "--disable-extensions"], close_fds=True)
            # Edge does not always honour --window-size, so size the window once it appears.
            threading.Thread(target=size_new_window, name="size-window", daemon=True).start()
        else:
            os.startfile(url)  # noqa: S606 - no Edge: the default browser


def forget_window_size(profile_dir: Path) -> bool:
    """Edge remembers where an app window was and how big, and then ignores --window-size.
    Forget it, so the window always opens at WINDOW_SIZE. Only called when the window is
    not open; best effort (a profile Edge has never used has nothing to forget)."""
    prefs = Path(profile_dir) / "Default" / "Preferences"
    try:
        data = json.loads(prefs.read_text(encoding="utf-8"))
        browser = data.get("browser")
        if not isinstance(browser, dict) or "app_window_placement" not in browser:
            return False
        del browser["app_window_placement"]
        tmp = prefs.with_name("Preferences.dictate-tmp")
        tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, prefs)
        return True
    except (OSError, ValueError) as e:
        log.debug("could not reset the window size: %s", e)
        return False


def window_rect(work: tuple[int, int, int, int], dpi: int, size=WINDOW_SIZE) -> tuple[int, int, int, int]:
    """(x, y, width, height) in physical pixels: `size` (logical) at this DPI, no bigger than
    SCREEN_SHARE of the work area (left, top, right, bottom), centred in it."""
    left, top, right, bottom = work
    scale = (dpi or 96) / 96
    wd = min(round(size[0] * scale), round((right - left) * SCREEN_SHARE))
    ht = min(round(size[1] * scale), round((bottom - top) * SCREEN_SHARE))
    return left + (right - left - wd) // 2, top + (bottom - top - ht) // 2, wd, ht


def size_new_window(timeout: float = 8.0) -> bool:
    """Wait for the window Edge is opening, then give it WINDOW_SIZE, centred on its screen."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        hwnd = find_window()
        if hwnd:
            try:
                mi = W.MONITORINFO()
                mi.cbSize = ctypes.sizeof(W.MONITORINFO)
                W.GetMonitorInfoW(W.MonitorFromWindow(hwnd, W.MONITOR_DEFAULTTONEAREST), ctypes.byref(mi))
                r = mi.rcWork
                x, y, wd, ht = window_rect((r.left, r.top, r.right, r.bottom), W.GetDpiForWindow(hwnd))
                W.SetWindowPos(hwnd, None, x, y, wd, ht, W.SWP_NOZORDER | W.SWP_NOACTIVATE)
                return True
            except OSError as e:
                log.debug("could not size the window: %s", e)
                return False
        time.sleep(0.1)
    return False


def find_window():
    """The Edge window showing our page (its title is "Dictate")."""
    found = []

    def cb(hwnd, _):
        if W.IsWindowVisible(hwnd) and W.window_text(hwnd) == "Dictate" and W.class_name(hwnd) == "Chrome_WidgetWin_1":
            found.append(hwnd)
            return False
        return True

    W.EnumWindows(W.EnumWindowsProc(cb), 0)
    return found[0] if found else None


def edge_path() -> str | None:
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe") as k:
                p = winreg.QueryValue(k, None)
                if p and os.path.exists(p):
                    return p
        except OSError:
            pass
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if base:
            p = os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe")
            if os.path.exists(p):
                return p
    return shutil.which("msedge")
