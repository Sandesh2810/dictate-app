"""A small wrapper over GDI+ (part of Windows) for drawing the bar with smooth edges and
real transparency."""
from __future__ import annotations

import ctypes
from ctypes import POINTER, Structure, byref, c_float, c_int, c_uint, c_void_p
from ctypes import wintypes as w

from . import win32 as W

G = W.gdiplus
Status = c_int


class GdiplusStartupInput(Structure):
    _fields_ = [("GdiplusVersion", c_uint), ("DebugEventCallback", c_void_p),
                ("SuppressBackgroundThread", w.BOOL), ("SuppressExternalCodecs", w.BOOL)]


class PointF(Structure):
    _fields_ = [("X", c_float), ("Y", c_float)]


class RectF(Structure):
    _fields_ = [("X", c_float), ("Y", c_float), ("Width", c_float), ("Height", c_float)]


def _f(name, *args):
    return W.fn(G, name, Status, *args)


P = c_void_p
PP = POINTER(c_void_p)
GdiplusStartup = _f("GdiplusStartup", POINTER(W.ULONG_PTR), POINTER(GdiplusStartupInput), c_void_p)
GdipCreateBitmapFromScan0 = _f("GdipCreateBitmapFromScan0", c_int, c_int, c_int, c_int, c_void_p, PP)
GdipGetImageGraphicsContext = _f("GdipGetImageGraphicsContext", P, PP)
GdipDisposeImage = _f("GdipDisposeImage", P)
GdipDeleteGraphics = _f("GdipDeleteGraphics", P)
GdipGraphicsClear = _f("GdipGraphicsClear", P, c_uint)
GdipSetSmoothingMode = _f("GdipSetSmoothingMode", P, c_int)
GdipSetTextRenderingHint = _f("GdipSetTextRenderingHint", P, c_int)
GdipSetPixelOffsetMode = _f("GdipSetPixelOffsetMode", P, c_int)
GdipScaleWorldTransform = _f("GdipScaleWorldTransform", P, c_float, c_float, c_int)
GdipCreatePath = _f("GdipCreatePath", c_int, PP)
GdipDeletePath = _f("GdipDeletePath", P)
GdipAddPathArc = _f("GdipAddPathArc", P, c_float, c_float, c_float, c_float, c_float, c_float)
GdipAddPathLine = _f("GdipAddPathLine", P, c_float, c_float, c_float, c_float)
GdipAddPathLine2 = _f("GdipAddPathLine2", P, POINTER(PointF), c_int)
GdipClosePathFigure = _f("GdipClosePathFigure", P)
GdipStartPathFigure = _f("GdipStartPathFigure", P)
GdipCreateSolidFill = _f("GdipCreateSolidFill", c_uint, PP)
GdipCreateLineBrush = _f("GdipCreateLineBrush", POINTER(PointF), POINTER(PointF), c_uint, c_uint, c_int, PP)
GdipSetLinePresetBlend = _f("GdipSetLinePresetBlend", P, POINTER(c_uint), POINTER(c_float), c_int)
GdipDeleteBrush = _f("GdipDeleteBrush", P)
GdipFillPath = _f("GdipFillPath", P, P, P)
GdipDrawPath = _f("GdipDrawPath", P, P, P)
GdipFillEllipse = _f("GdipFillEllipse", P, P, c_float, c_float, c_float, c_float)
GdipCreatePen1 = _f("GdipCreatePen1", c_uint, c_float, c_int, PP)
GdipCreatePen2 = _f("GdipCreatePen2", P, c_float, c_int, PP)
GdipSetPenLineCap197819 = _f("GdipSetPenLineCap197819", P, c_int, c_int, c_int)
GdipSetPenLineJoin = _f("GdipSetPenLineJoin", P, c_int)
GdipDeletePen = _f("GdipDeletePen", P)
GdipDrawLines = _f("GdipDrawLines", P, P, POINTER(PointF), c_int)
GdipDrawLine = _f("GdipDrawLine", P, P, c_float, c_float, c_float, c_float)
GdipDrawArc = _f("GdipDrawArc", P, P, c_float, c_float, c_float, c_float, c_float, c_float)
GdipCreateFontFamilyFromName = _f("GdipCreateFontFamilyFromName", w.LPCWSTR, c_void_p, PP)
GdipCreateFont = _f("GdipCreateFont", P, c_float, c_int, c_int, PP)
GdipDeleteStringFormat = _f("GdipDeleteStringFormat", P)
GdipCreateStringFormat = _f("GdipCreateStringFormat", c_int, w.WORD, PP)
GdipSetStringFormatAlign = _f("GdipSetStringFormatAlign", P, c_int)
GdipSetStringFormatLineAlign = _f("GdipSetStringFormatLineAlign", P, c_int)
GdipSetStringFormatTrimming = _f("GdipSetStringFormatTrimming", P, c_int)
GdipDrawString = _f("GdipDrawString", P, w.LPCWSTR, c_int, P, POINTER(RectF), P, P)
GdipMeasureString = _f("GdipMeasureString", P, w.LPCWSTR, c_int, P, POINTER(RectF), P, POINTER(RectF),
                       POINTER(c_int), POINTER(c_int))

PIXEL_FORMAT_32BPP_PARGB = 0x000E200B
SMOOTH_ANTIALIAS, TEXT_ANTIALIAS_GRIDFIT, PIXEL_OFFSET_HALF = 4, 3, 4
UNIT_PIXEL, LINECAP_ROUND, LINEJOIN_ROUND = 2, 2, 2
ALIGN_NEAR, ALIGN_CENTER, ALIGN_FAR = 0, 1, 2
FONT_REGULAR, FONT_BOLD = 0, 1
STRING_FORMAT_NOWRAP, TRIM_ELLIPSIS = 0x1000, 3

_started = False


def startup() -> None:
    global _started
    if _started:
        return
    token = W.ULONG_PTR()
    inp = GdiplusStartupInput(1, None, False, False)
    if GdiplusStartup(byref(token), byref(inp), None) != 0:
        raise OSError("GDI+ did not start")
    _started = True


def argb(hex_rgb: str, alpha: float = 1.0) -> int:
    h = hex_rgb.lstrip("#")
    return (round(alpha * 255) << 24) | int(h, 16)


class Canvas:
    """Draw on a premultiplied-alpha pixel buffer, in logical pixels scaled by `scale`."""

    def __init__(self, bits: int, width: int, height: int, scale: float):
        startup()
        self.bitmap, self.g = c_void_p(), c_void_p()
        GdipCreateBitmapFromScan0(width, height, width * 4, PIXEL_FORMAT_32BPP_PARGB, bits, byref(self.bitmap))
        GdipGetImageGraphicsContext(self.bitmap, byref(self.g))
        GdipSetSmoothingMode(self.g, SMOOTH_ANTIALIAS)
        GdipSetPixelOffsetMode(self.g, PIXEL_OFFSET_HALF)
        GdipSetTextRenderingHint(self.g, TEXT_ANTIALIAS_GRIDFIT)
        GdipScaleWorldTransform(self.g, scale, scale, 0)
        GdipGraphicsClear(self.g, 0)
        self._fonts: dict = {}

    def close(self) -> None:
        GdipDeleteGraphics(self.g)
        GdipDisposeImage(self.bitmap)

    # ---- brushes and pens (deleted after use by the callers below)
    @staticmethod
    def solid(color: int):
        b = c_void_p()
        GdipCreateSolidFill(color, byref(b))
        return b

    @staticmethod
    def gradient(x1, y1, x2, y2, stops: list[tuple[float, int]]):
        b = c_void_p()
        GdipCreateLineBrush(byref(PointF(x1, y1)), byref(PointF(x2, y2)), stops[0][1], stops[-1][1], 0, byref(b))
        if len(stops) > 2:
            n = len(stops)
            cols = (c_uint * n)(*[c for _, c in stops])
            pos = (c_float * n)(*[p for p, _ in stops])
            GdipSetLinePresetBlend(b, cols, pos, n)
        return b

    @staticmethod
    def pen(color_or_brush, width: float, brush: bool = False):
        p = c_void_p()
        if brush:
            GdipCreatePen2(color_or_brush, width, UNIT_PIXEL, byref(p))
        else:
            GdipCreatePen1(color_or_brush, width, UNIT_PIXEL, byref(p))
        GdipSetPenLineCap197819(p, LINECAP_ROUND, LINECAP_ROUND, 0)
        GdipSetPenLineJoin(p, LINEJOIN_ROUND)
        return p

    # ---- shapes
    @staticmethod
    def _round_rect_path(x, y, wd, ht, r):
        path = c_void_p()
        GdipCreatePath(0, byref(path))
        r = min(r, wd / 2, ht / 2)
        d = 2 * r
        GdipAddPathArc(path, x, y, d, d, 180, 90)
        GdipAddPathArc(path, x + wd - d, y, d, d, 270, 90)
        GdipAddPathArc(path, x + wd - d, y + ht - d, d, d, 0, 90)
        GdipAddPathArc(path, x, y + ht - d, d, d, 90, 90)
        GdipClosePathFigure(path)
        return path

    def round_rect(self, x, y, wd, ht, r, brush=None, pen=None):
        path = self._round_rect_path(x, y, wd, ht, r)
        if brush:
            GdipFillPath(self.g, brush, path)
        if pen:
            GdipDrawPath(self.g, pen, path)
        GdipDeletePath(path)

    def ellipse(self, x, y, wd, ht, brush):
        GdipFillEllipse(self.g, brush, x, y, wd, ht)

    def polygon(self, points, brush):
        path = c_void_p()
        GdipCreatePath(0, byref(path))
        arr = (PointF * len(points))(*[PointF(px, py) for px, py in points])
        GdipAddPathLine2(path, arr, len(points))
        GdipClosePathFigure(path)
        GdipFillPath(self.g, brush, path)
        GdipDeletePath(path)

    def lines(self, points, pen):
        arr = (PointF * len(points))(*[PointF(px, py) for px, py in points])
        GdipDrawLines(self.g, pen, arr, len(points))

    def line(self, x1, y1, x2, y2, pen):
        GdipDrawLine(self.g, pen, x1, y1, x2, y2)

    def arc(self, x, y, wd, ht, start, sweep, pen):
        GdipDrawArc(self.g, pen, x, y, wd, ht, start, sweep)

    # ---- text
    def font(self, size: float, bold: bool = False):
        key = (size, bold)
        if key not in self._fonts:
            self._fonts[key] = _font(size, bold)
        return self._fonts[key]

    def text(self, s: str, x, y, wd, ht, size, color: int, bold=False, align=ALIGN_NEAR):
        fmt = c_void_p()
        GdipCreateStringFormat(STRING_FORMAT_NOWRAP, 0, byref(fmt))
        GdipSetStringFormatAlign(fmt, align)
        GdipSetStringFormatLineAlign(fmt, ALIGN_CENTER)
        GdipSetStringFormatTrimming(fmt, TRIM_ELLIPSIS)
        b = self.solid(color)
        GdipDrawString(self.g, s, -1, self.font(size, bold), byref(RectF(x, y, wd, ht)), fmt, b)
        GdipDeleteBrush(b)
        GdipDeleteStringFormat(fmt)


_font_cache: dict = {}


def _font(size: float, bold: bool):
    key = (size, bold)
    if key in _font_cache:
        return _font_cache[key]
    fam = c_void_p()
    for name in ("Segoe UI Variable Display", "Segoe UI", "Arial"):
        if GdipCreateFontFamilyFromName(name, None, byref(fam)) == 0:
            break
    f = c_void_p()
    GdipCreateFont(fam, size, FONT_BOLD if bold else FONT_REGULAR, UNIT_PIXEL, byref(f))
    _font_cache[key] = f
    return f
