"""Generate a few printable test shapes (plain STL, no dependencies)."""

from __future__ import annotations

import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from printsmith.threemf import Mesh  # noqa: E402


def box(mesh: Mesh, x0, y0, z0, x1, y1, z1) -> None:
    """Append an axis-aligned box with outward-facing triangles."""
    base = len(mesh.vertices)
    mesh.vertices += [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]
    quads = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
             (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
             (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    mesh.triangles += [(a + base, b + base, c + base) for a, b, c in quads]


def cantilever() -> Mesh:
    """A pillar with a 45 mm arm sticking out at z=30 -- needs support underneath."""
    m = Mesh()
    box(m, 0, 0, 0, 25, 25, 30)
    box(m, 0, 0, 30, 70, 25, 38)
    return m


def overhang_wedge() -> Mesh:
    """A 50 deg ramp: supported geometry, no support needed."""
    m = Mesh()
    base = 0
    # triangular prism, slope facing down at 50 degrees from vertical
    h = 30.0
    run = 25.0
    m.vertices += [(0, 0, 0), (50, 0, 0), (50, 0, h), (0, 0, h - 0), (0, 25, 0), (50, 25, 0), (50, 25, h), (0, 25, h)]
    tris = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
            (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
            (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    m.triangles += tris
    del base
    return m


def tall_thin() -> Mesh:
    """200 mm tall 12 mm column -- tipping / brim test."""
    m = Mesh()
    box(m, 0, 0, 0, 12, 12, 200)
    box(m, 0, 0, 200, 40, 40, 208)
    return m


def sphere(radius: float = 30.0, rings: int = 24, segments: int = 48) -> Mesh:
    m = Mesh()
    for i in range(rings + 1):
        phi = math.pi * i / rings
        for j in range(segments):
            theta = 2 * math.pi * j / segments
            m.vertices.append((radius * math.sin(phi) * math.cos(theta),
                               radius * math.sin(phi) * math.sin(theta),
                               radius * math.cos(phi)))
    for i in range(rings):
        for j in range(segments):
            a = i * segments + j
            b = i * segments + (j + 1) % segments
            c = (i + 1) * segments + (j + 1) % segments
            d = (i + 1) * segments + j
            m.triangles.append((a, b, c))
            m.triangles.append((a, c, d))
    return m


def write_binary_stl(mesh: Mesh, path: str) -> str:
    import struct

    with open(path, "wb") as fh:
        fh.write(b"printsmith test".ljust(80, b" "))
        fh.write(struct.pack("<I", len(mesh.triangles)))
        for a, b, c in mesh.triangles:
            fh.write(struct.pack("<3f", 0.0, 0.0, 0.0))
            for idx in (a, b, c):
                fh.write(struct.pack("<3f", *mesh.vertices[idx]))
            fh.write(struct.pack("<H", 0))
    return path


MODELS = {
    "cantilever": cantilever,
    "wedge": overhang_wedge,
    "tall_thin": tall_thin,
    "sphere": sphere,
}


def main() -> int:
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")
    os.makedirs(out, exist_ok=True)
    for name, fn in MODELS.items():
        mesh = fn()
        path = write_binary_stl(mesh, os.path.join(out, f"{name}.stl"))
        print(f"{name}: {len(mesh.triangles)} triangles -> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
