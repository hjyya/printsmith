"""Tiny pure-Python renderer: a PNG writer plus a top-view silhouette rasteriser.

Orca regenerates plate thumbnails with OpenGL when they are missing, which crashes in
headless CLI mode.  Shipping our own thumbnails keeps ``--slice`` and ``--export-3mf``
working, and gives the project a sensible preview in the file browser.
"""

from __future__ import annotations

import math
import struct
import zlib
from typing import Iterable, List, Sequence, Tuple


# ------------------------------------------------------------------------ png
def write_png(width: int, height: int, rgb_rows: List[bytes], path: str) -> str:
    """rgb_rows: list of ``height`` bytes objects, each ``width*3`` long."""
    raw = b"".join(b"\x00" + row[: width * 3] for row in rgb_rows)
    compressed = zlib.compress(raw, 9)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", compressed)
           + chunk(b"IEND", b""))
    with open(path, "wb") as fh:
        fh.write(png)
    return path


def png_bytes(width: int, height: int, rgb_rows: List[bytes]) -> bytes:
    raw = b"".join(b"\x00" + row[: width * 3] for row in rgb_rows)
    compressed = zlib.compress(raw, 9)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", compressed)
            + chunk(b"IEND", b""))


# ---------------------------------------------------------------- silhouette
def render_top_view(
    meshes: Sequence[object],
    size: int = 320,
    bed: Tuple[float, float] = (270.0, 270.0),
    background: Tuple[int, int, int] = (247, 247, 247),
    max_triangles: int = 400_000,
) -> bytes:
    """Rasterise a top-down, height-shaded silhouette. Returns PNG bytes."""
    xs: List[float] = []
    for m in meshes:
        for v in m.vertices:  # type: ignore[attr-defined]
            xs.append(v[0])
    if not xs:
        rows = [bytes(background) * size for _ in range(size)]
        return png_bytes(size, size, rows)
    lo_x = min(xs)
    hi_x = max(xs)
    lo_y = min(v[1] for m in meshes for v in m.vertices)  # type: ignore[attr-defined]
    hi_y = max(v[1] for m in meshes for v in m.vertices)  # type: ignore[attr-defined]
    span = max(hi_x - lo_x, hi_y - lo_y, 1.0)
    margin = size * 0.06
    scale = (size - 2 * margin) / span

    height = [0.0] * (size * size)
    # cheap z-buffer by height: keep the tallest surface per pixel
    tri_budget = max_triangles
    for m in meshes:
        verts = m.vertices  # type: ignore[attr-defined]
        tris = m.triangles  # type: ignore[attr-defined]
        step = max(1, len(tris) // tri_budget) if len(tris) > tri_budget else 1
        for a, b, c in tris[::step]:
            ax, ay, az = verts[a]
            bx, by, bz = verts[b]
            cx, cy, cz = verts[c]
            px = [(v[0] - lo_x) * scale + margin for v in ((ax, ay, az), (bx, by, bz), (cx, cy, cz))]
            py = [(v[1] - lo_y) * scale + margin for v in ((ax, ay, az), (bx, by, bz), (cx, cy, cz))]
            x0 = max(0, int(math.floor(min(px))))
            x1 = min(size - 1, int(math.ceil(max(px))))
            y0 = max(0, int(math.floor(min(py))))
            y1 = min(size - 1, int(math.ceil(max(py))))
            if x1 < x0 or y1 < y0:
                continue
            d = (py[1] - py[2]) * (px[0] - px[2]) + (px[2] - px[1]) * (py[0] - py[2])
            if abs(d) < 1e-12:
                continue
            for yy in range(y0, y1 + 1):
                fy = yy + 0.5
                for xx in range(x0, x1 + 1):
                    fx = xx + 0.5
                    w0 = ((py[1] - py[2]) * (fx - px[2]) + (px[2] - px[1]) * (fy - py[2])) / d
                    w1 = ((py[2] - py[0]) * (fx - px[2]) + (px[0] - px[2]) * (fy - py[2])) / d
                    w2 = 1.0 - w0 - w1
                    if w0 < -1e-6 or w1 < -1e-6 or w2 < -1e-6:
                        continue
                    z = w0 * az + w1 * bz + w2 * cz
                    idx = yy * size + xx
                    if z > height[idx]:
                        height[idx] = z

    zs = [z for z in height if z > 0]
    zmin = min(zs) if zs else 0.0
    zmax = max(zs) if zs else 1.0
    zspan = max(zmax - zmin, 1e-6)
    rows: List[bytes] = []
    for yy in range(size):
        row = bytearray()
        for xx in range(size):
            z = height[yy * size + xx]
            if z <= 0:
                row += bytes(background)
            else:
                t = (z - zmin) / zspan
                # warm gradient, darker = lower
                r = int(232 - 70 * (1 - t))
                g = int(120 + 90 * t)
                b = int(96 + 60 * (1 - t))
                row += bytes((r, g, b))
        rows.append(bytes(row))
    return png_bytes(size, size, rows)
