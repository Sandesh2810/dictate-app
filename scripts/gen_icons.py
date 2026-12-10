"""Draw the Dictate logo (ui/logo.svg) as app icons, with the standard library only.

The logo: a voice waveform that ends in a text cursor (speech becomes text), on an
indigo-to-violet rounded square. Shapes are given in the SVG's 0..100 units; each pixel is
4x4 supersampled for smooth edges.

Writes src-tauri/icons/{32x32.png,128x128.png,icon.png,icon.ico}.
"""
import math
import struct
import sys
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "src-tauri" / "icons"

# (x, y, w, h, radius, rgb) in SVG units, painted in order after the background
BG = (2, 2, 96, 96, 23)
TOP_LEFT, BOTTOM_RIGHT = (0x4F, 0x46, 0xE5), (0x93, 0x33, 0xEA)
WHITE, TEAL = (255, 255, 255), (0x5E, 0xEA, 0xD4)
SHAPES = [
    (21.25, 39, 7.5, 22, 3.75, WHITE),
    (32.25, 27, 7.5, 46, 3.75, WHITE),
    (43.25, 20, 7.5, 60, 3.75, WHITE),
    (54.25, 34, 7.5, 32, 3.75, WHITE),
    (70.5, 24, 5, 52, 2.5, TEAL),
]
SS = 4  # supersamples per axis


def in_rrect(px, py, x, y, w, h, r):
    """Point inside a rounded rectangle."""
    cx = min(max(px, x + r), x + w - r)
    cy = min(max(py, y + r), y + h - r)
    return (px - cx) ** 2 + (py - cy) ** 2 <= r * r and x <= px <= x + w and y <= py <= y + h


def sample(u, v):
    """RGBA (0..1 floats, premultiplied) of the logo at SVG point (u, v)."""
    if not in_rrect(u, v, *BG):
        return (0.0, 0.0, 0.0, 0.0)
    t = min(1.0, max(0.0, ((u - 2) + (v - 2)) / 192))  # diagonal gradient
    rgb = tuple(a + (b - a) * t for a, b in zip(TOP_LEFT, BOTTOM_RIGHT))
    for x, y, w, h, r, col in SHAPES:
        if in_rrect(u, v, x, y, w, h, r):
            rgb = col
    return (rgb[0] / 255, rgb[1] / 255, rgb[2] / 255, 1.0)


def pixels(size):
    """RGBA rows, 8 bits per channel, straight (not premultiplied) alpha."""
    rows = []
    step = 100 / size
    for y in range(size):
        row = bytearray()
        for x in range(size):
            r = g = b = a = 0.0
            for sy in range(SS):
                for sx in range(SS):
                    pr, pg, pb, pa = sample((x + (sx + 0.5) / SS) * step, (y + (sy + 0.5) / SS) * step)
                    r += pr * pa; g += pg * pa; b += pb * pa; a += pa
            n = SS * SS
            if a == 0:
                row += bytes((0, 0, 0, 0))
            else:
                row += bytes((round(255 * r / a), round(255 * g / a), round(255 * b / a), round(255 * a / n)))
        rows.append(bytes(row))
    return rows


def png(size):
    raw = b"".join(b"\x00" + r for r in pixels(size))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def dib(size):
    """32-bit BGRA DIB for an ICO entry (bottom-up, plus a 1-bit AND mask)."""
    rows = pixels(size)
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    xor = b"".join(bytes(b for i in range(0, len(r), 4) for b in (r[i + 2], r[i + 1], r[i], r[i + 3]))
                   for r in reversed(rows))
    mask_row = ((size + 31) // 32) * 4
    return header + xor + b"\x00" * (mask_row * size)


def ico(sizes):
    """Small sizes as DIBs; 256 as PNG (allowed in ICO since Vista, and much smaller)."""
    images = [png(s) if s >= 256 else dib(s) for s in sizes]
    out = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    for s, img in zip(sizes, images):
        out += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(img), offset)
        offset += len(img)
    return out + b"".join(images)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "32x32.png").write_bytes(png(32))
    (OUT / "128x128.png").write_bytes(png(128))
    (OUT / "icon.png").write_bytes(png(512))
    (OUT / "icon.ico").write_bytes(ico([16, 24, 32, 48, 64, 256]))
    print("icons written to", OUT, file=sys.stderr)
    # Tile and Store images for the Microsoft Store package (msix/AppxManifest.xml).
    assets = Path(__file__).resolve().parent.parent / "msix" / "Assets"
    assets.mkdir(parents=True, exist_ok=True)
    for name, size in [("Square44x44Logo", 44), ("Square150x150Logo", 150), ("StoreLogo", 50)]:
        (assets / f"{name}.png").write_bytes(png(size))
    print("Store images written to", assets, file=sys.stderr)


if __name__ == "__main__":
    main()
