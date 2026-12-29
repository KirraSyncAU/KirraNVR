#!/usr/bin/env python3
"""Generate kirranvr.ico (simple camera icon) with the standard library.

The .ico is a binary, so it is generated at build/kit time rather than
committed: build-windows.ps1 and make-build-kit.sh run this script.
Draws a gold camera on a deep-purple rounded square, PNG-in-ICO.
Credit: Rasel Mahmud (founder); Ashi + Arizrah developers. MIT.
"""
import struct, sys, zlib
from pathlib import Path

S = 64
BG = (36, 26, 69, 255)       # deep purple
GOLD = (232, 182, 76, 255)   # Kirra gold
DARK = (20, 14, 40, 255)
WHITE = (255, 255, 255, 255)

def px(x, y):
    # rounded square background
    r = 12
    cx = min(max(x, r), S - 1 - r); cy = min(max(y, r), S - 1 - r)
    if (x - cx) ** 2 + (y - cy) ** 2 > r * r and not (r <= x < S - r or r <= y < S - r):
        if not (r <= x < S - r and 0 <= y < S) and not (0 <= x < S and r <= y < S - r):
            return (0, 0, 0, 0)
    # camera body
    if 10 <= x < 54 and 24 <= y < 48:
        # lens
        if (x - 32) ** 2 + (y - 36) ** 2 <= 64:
            return DARK
        if (x - 32) ** 2 + (y - 36) ** 2 <= 100:
            return WHITE
        if 44 <= x < 50 and 28 <= y < 32:
            return (200, 40, 40, 255)  # record dot
        return GOLD
    # viewfinder bump
    if 24 <= x < 40 and 18 <= y < 24:
        return GOLD
    return BG

def png_bytes():
    raw = b""
    for y in range(S):
        raw += b"\x00" + b"".join(struct.pack("4B", *px(x, y)) for x in range(S))
    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", S, S, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))

def main():
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("kirranvr.ico")
    png = png_bytes()
    ico = struct.pack("<HHH", 0, 1, 1)
    ico += struct.pack("<BBBBHHII", S, S, 0, 0, 1, 32, len(png), 6 + 16)
    ico += png
    out.write_bytes(ico)
    print(f"Wrote {out} ({len(ico)} bytes)")

if __name__ == "__main__":
    main()
