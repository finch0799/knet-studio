#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""纯 Python 标准库生成 knet Studio 桌面图标（32x32.png, 128x128.png, icon.png, icon.ico）。"""
from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def encode_png_rgba(width: int, height: int, pixels: bytearray) -> bytes:
    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)
        raw.extend(pixels[y * stride : (y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + _png_chunk(b"IEND", b"")
    )


def _dist_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    vx, vy = bx - ax, by - ay
    wx, wy = px - ax, py - ay
    c1 = vx * wx + vy * wy
    if c1 <= 0:
        return math.hypot(px - ax, py - ay)
    c2 = vx * vx + vy * vy
    if c2 <= c1:
        return math.hypot(px - bx, py - by)
    t = c1 / c2
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy))


def render_knet_icon(size: int) -> bytes:
    """绘制苹果风格圆角渐变徽标 + 白色几何 `k` 字标（4x 超采样抗锯齿）。"""
    pixels = bytearray(size * size * 4)
    radius = 0.24
    # Rounded square SDF in normalized [-0.5, 0.5]
    half = 0.45
    r_inner = half - radius
    stroke = 0.056

    for y in range(size):
        for x in range(size):
            r_acc = g_acc = b_acc = a_acc = 0.0
            for sy in (0.25, 0.75):
                for sx in (0.25, 0.75):
                    u = (x + sx) / size - 0.5
                    v = (y + sy) / size - 0.5
                    qx = max(abs(u) - r_inner, 0.0)
                    qy = max(abs(v) - r_inner, 0.0)
                    sdf = math.hypot(qx, qy) - radius
                    if sdf > 0.008:
                        continue
                    alpha = 1.0 if sdf < -0.008 else (0.008 - sdf) / 0.016
                    # Radial cyan -> indigo gradient
                    d = min(1.0, math.hypot(u + 0.18, v + 0.22) / 0.85)
                    br = 56 + (99 - 56) * d
                    bg = 189 + (102 - 189) * d
                    bb = 248 + (241 - 248) * d

                    # Crisp white geometric 'k'
                    d1 = _dist_segment(u, v, -0.15, -0.24, -0.15, 0.24)
                    d2 = _dist_segment(u, v, -0.13, 0.02, 0.14, -0.16)
                    d3 = _dist_segment(u, v, -0.04, -0.04, 0.17, 0.24)
                    kd = min(d1, d2, d3) - stroke
                    if kd < 0.01:
                        k_alpha = 1.0 if kd < -0.01 else (0.01 - kd) / 0.02
                        br = br * (1 - k_alpha) + 255 * k_alpha
                        bg = bg * (1 - k_alpha) + 255 * k_alpha
                        bb = bb * (1 - k_alpha) + 255 * k_alpha

                    r_acc += br * alpha
                    g_acc += bg * alpha
                    b_acc += bb * alpha
                    a_acc += alpha

            idx = (y * size + x) * 4
            if a_acc > 0:
                pixels[idx] = max(0, min(255, int(round(r_acc / a_acc))))
                pixels[idx + 1] = max(0, min(255, int(round(g_acc / a_acc))))
                pixels[idx + 2] = max(0, min(255, int(round(b_acc / a_acc))))
                pixels[idx + 3] = max(0, min(255, int(round((a_acc / 4.0) * 255))))
    return encode_png_rgba(size, size, pixels)


def build_ico(png_entries: list[tuple[int, bytes]]) -> bytes:
    header = struct.pack("<HHH", 0, 1, len(png_entries))
    offset = 6 + 16 * len(png_entries)
    dir_entries = bytearray()
    payload = bytearray()
    for size, data in png_entries:
        dim = 0 if size >= 256 else size
        dir_entries.extend(
            struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        )
        payload.extend(data)
        offset += len(data)
    return header + bytes(dir_entries) + bytes(payload)


def generate_all(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    p32 = render_knet_icon(32)
    p64 = render_knet_icon(64)
    p128 = render_knet_icon(128)
    p256 = render_knet_icon(256)
    (out_dir / "32x32.png").write_bytes(p32)
    (out_dir / "128x128.png").write_bytes(p128)
    (out_dir / "icon.png").write_bytes(p256)
    (out_dir / "icon.ico").write_bytes(build_ico([(32, p32), (64, p64), (128, p128), (256, p256)]))


if __name__ == "__main__":
    icons_dir = Path(__file__).resolve().parent.parent / "src-tauri" / "icons"
    generate_all(icons_dir)
    print(f"Generated icons in {icons_dir}")
