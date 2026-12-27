#!/usr/bin/env python3
"""Buat ikon PNG 256x256 orisinal (menu boot GRUB) tanpa pustaka gambar."""
import os
import struct
import zlib

W = H = 256
px = [(0, 0, 0, 0)] * (W * H)


def put(x, y, color):
    if 0 <= x < W and 0 <= y < H:
        px[y * W + x] = color


def rect(x0, y0, x1, y1, color):
    for y in range(y0, y1):
        for x in range(x0, x1):
            put(x, y, color)


def rounded_rect(x0, y0, x1, y1, r, color):
    for y in range(y0, y1):
        for x in range(x0, x1):
            cx = min(max(x, x0 + r), x1 - r - 1)
            cy = min(max(y, y0 + r), y1 - r - 1)
            if (x - cx) ** 2 + (y - cy) ** 2 <= r * r:
                put(x, y, color)


def circle(cx, cy, r, color):
    for y in range(cy - r, cy + r + 1):
        for x in range(cx - r, cx + r + 1):
            if (x - cx) ** 2 + (y - cy) ** 2 <= r * r:
                put(x, y, color)


# Latar biru gelap membulat dengan gradasi sederhana.
for y in range(H):
    t = y / H
    color = (int(18 + 20 * t), int(28 + 26 * t), int(58 + 42 * t), 255)
    for x in range(W):
        cx = min(max(x, 36), W - 37)
        cy = min(max(y, 36), H - 37)
        if (x - cx) ** 2 + (y - cy) ** 2 <= 36 * 36:
            put(x, y, color)

# Jendela menu boot.
rounded_rect(38, 48, 218, 208, 14, (238, 242, 248, 255))
rounded_rect(38, 48, 218, 84, 14, (52, 68, 104, 255))
rect(38, 70, 218, 84, (52, 68, 104, 255))
for i, color in enumerate([(240, 96, 84, 255), (246, 190, 72, 255),
                           (92, 199, 120, 255)]):
    circle(60 + i * 26, 66, 8, color)
# Baris menu, baris pertama terpilih (oranye).
rounded_rect(54, 98, 202, 126, 8, (245, 146, 32, 255))
rounded_rect(54, 136, 202, 160, 8, (205, 214, 228, 255))
rounded_rect(54, 170, 202, 194, 8, (205, 214, 228, 255))
rect(68, 108, 150, 116, (255, 255, 255, 255))
rect(68, 144, 132, 152, (120, 134, 158, 255))
rect(68, 178, 142, 186, (120, 134, 158, 255))

raw = b"".join(b"\x00" + b"".join(struct.pack("4B", *px[y * W + x])
                                   for x in range(W))
               for y in range(H))


def chunk(kind, data):
    body = kind + data
    return struct.pack(">I", len(data)) + body + struct.pack(
        ">I", zlib.crc32(body) & 0xFFFFFFFF)


png = (b"\x89PNG\r\n\x1a\n"
       + chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 6, 0, 0, 0))
       + chunk(b"IDAT", zlib.compress(raw, 9))
       + chunk(b"IEND", b""))
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                   "pemasang-tema-grub.png")
with open(out, "wb") as f:
    f.write(png)
print("Ikon dibuat:", os.path.normpath(out), len(png), "byte")
