"""analyze.py 自测：直接运行 ``python tests/test_analyze.py``。

构造 4 个解析网格 + 1 个 20 万面网格（性能），断言物理量并打印 OK/FAIL 摘要。
"""

import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from printsmith.analyze import analyze_mesh  # noqa: E402
from printsmith.threemf import Mesh  # noqa: E402

RESULTS = []


def check(cond, label, detail=""):
    RESULTS.append((bool(cond), label, detail))


# ------------------------------------------------------------------ 网格构造
def box(x0, y0, z0, x1, y1, z1):
    """轴对齐长方体，外向绕序。"""
    v = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]
    t = [
        (0, 3, 2), (0, 2, 1),   # bottom -z
        (4, 5, 6), (4, 6, 7),   # top +z
        (0, 1, 5), (0, 5, 4),   # -y
        (1, 2, 6), (1, 6, 5),   # +x
        (2, 3, 7), (2, 7, 6),   # +y
        (3, 0, 4), (3, 4, 7),   # -x
    ]
    return Mesh(v, t)


def merge(*meshes):
    verts, tris = [], []
    for m in meshes:
        off = len(verts)
        verts.extend(m.vertices)
        tris.extend((a + off, b + off, c + off) for a, b, c in m.triangles)
    return Mesh(verts, tris)


def uv_sphere(cx, cy, cz, r, stacks=32, slices=64):
    """经纬度球，外法向；闭合网格。"""
    verts = [(cx, cy, cz + r)]
    for i in range(1, stacks):
        phi = math.pi * i / stacks
        z = cz + r * math.cos(phi)
        rr = r * math.sin(phi)
        for j in range(slices):
            th = 2.0 * math.pi * j / slices
            verts.append((cx + rr * math.cos(th), cy + rr * math.sin(th), z))
    bottom = len(verts)
    verts.append((cx, cy, cz - r))

    tris = []
    first = 1
    for j in range(slices):
        jn = (j + 1) % slices
        tris.append((0, first + j, first + jn))
    for i in range(stacks - 2):
        a = 1 + i * slices
        b = a + slices
        for j in range(slices):
            jn = (j + 1) % slices
            tris.append((a + j, b + j, b + jn))
            tris.append((a + j, b + jn, a + jn))
    last = 1 + (stacks - 2) * slices
    for j in range(slices):
        jn = (j + 1) % slices
        tris.append((last + j, bottom, last + jn))
    return Mesh(verts, tris)


# ------------------------------------------------------------------ 用例 1
def test_cube():
    a = analyze_mesh(box(0, 0, 0, 20, 20, 20), "cube20")
    check(abs(a.volume - 8000.0) / 8000.0 < 0.01,
          "立方体体积≈8000", "volume=%.2f" % a.volume)
    check(abs(a.bed_contact_area - 400.0) / 400.0 < 0.05,
          "立方体贴床面积≈400", "bed=%.1f" % a.bed_contact_area)
    check(a.overhang_area < 1e-6,
          "立方体无悬垂", "overhang=%.3f" % a.overhang_area)
    check(a.shell_count == 1, "立方体 shell_count=1", "shell=%d" % a.shell_count)
    check(15.0 <= a.min_wall_proxy <= 25.0,
          "立方体 min_wall_proxy∈[15,25]", "min_wall=%.2f" % a.min_wall_proxy)
    check(abs(a.tipping_angle_deg - 45.0) < 2.0,
          "立方体倾倒角≈45°", "tipping=%.2f" % a.tipping_angle_deg)
    check(a.footprint_area > 380.0 and a.footprint_area < 420.0,
          "立方体 footprint≈400", "footprint=%.2f" % a.footprint_area)
    check(len(a.layer_areas) == len(a.layer_zs) and len(a.layer_zs) >= 2,
          "层面积/层高列表一致", "%d 层" % len(a.layer_zs))
    check(abs(a.com[2] - 10.0) < 0.01, "质心高度=10", "com_z=%.3f" % a.com[2])


# ------------------------------------------------------------------ 用例 2
def test_overhang_L():
    # 立柱 10x10x25 + 横臂 x:10..40, y:0..12, z:20..25（臂下表面 30x12=360mm² 悬空）
    m = merge(box(0, 0, 0, 10, 10, 25), box(10, 0, 20, 40, 12, 25))
    a = analyze_mesh(m, "inverted_L")
    check(a.overhang_area_critical > 300.0,
          "L 形需要支撑的悬垂 > 300", "critical=%.1f / total=%.1f"
          % (a.overhang_area_critical, a.overhang_area))
    check(abs(a.overhang_area - 360.0) / 360.0 < 0.05,
          "L 形悬垂面积≈360", "overhang=%.1f" % a.overhang_area)
    check(a.bridge_count == 0 and a.bridge_area < 1e-6,
          "L 形横臂不误判为桥接", "bridge=%d / %.1f" % (a.bridge_count, a.bridge_area))
    check(len(a.overhang_bands) >= 1, "L 形有悬垂分带", "%d 带" % len(a.overhang_bands))


# ------------------------------------------------------------------ 用例 3
def test_two_cubes():
    m = merge(box(0, 0, 0, 10, 10, 10), box(30, 0, 0, 40, 10, 10))
    a = analyze_mesh(m, "two_cubes")
    check(a.shell_count == 2, "两个分离立方体 shell_count=2", "shell=%d" % a.shell_count)
    check(abs(a.volume - 2000.0) < 1.0, "两个立方体体积=2000", "volume=%.2f" % a.volume)


# ------------------------------------------------------------------ 用例 4
def test_sphere():
    r = 15.0
    a = analyze_mesh(uv_sphere(0, 0, 15, r), "sphere_d30")
    vtrue = 4.0 / 3.0 * math.pi * r ** 3
    err = abs(a.volume - vtrue) / vtrue
    check(err < 0.05, "球体积误差<5%", "volume=%.1f 理论=%.1f 误差=%.2f%%"
          % (a.volume, vtrue, err * 100.0))
    check(a.bed_contact_area < 50.0, "球贴床面积<50", "bed=%.1f" % a.bed_contact_area)
    check(a.footprint_area > 500.0, "球 footprint>500", "footprint=%.1f" % a.footprint_area)
    check(a.shell_count == 1, "球 shell_count=1", "shell=%d" % a.shell_count)


# ------------------------------------------------------------------ 性能
def test_perf():
    m = uv_sphere(0, 0, 50, 50, stacks=280, slices=360)  # 201,600 面
    t0 = time.perf_counter()
    a = analyze_mesh(m, "sphere_200k")
    dt = time.perf_counter() - t0
    check(a.triangle_count >= 190000, "20 万面网格已生成", "%d 面" % a.triangle_count)
    check(dt < 10.0, "20 万面分析 <10s", "%.2f s" % dt)
    print("    [perf] %d 三角面，耗时 %.2f s" % (a.triangle_count, dt))
    return dt


def main():
    tests = [
        ("立方体", test_cube),
        ("倒 L 悬垂", test_overhang_L),
        ("两个分离立方体", test_two_cubes),
        ("经纬度球", test_sphere),
    ]
    for title, fn in tests:
        print("[%s]" % title)
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            check(False, "%s 抛出异常" % title, repr(exc))

    print("[性能]")
    try:
        test_perf()
    except Exception as exc:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        check(False, "性能测试抛出异常", repr(exc))

    ok = sum(1 for r in RESULTS if r[0])
    bad = len(RESULTS) - ok
    print("")
    for passed, label, detail in RESULTS:
        print("  %s %s%s" % ("OK  " if passed else "FAIL", label,
                            ("  (%s)" % detail) if detail else ""))
    print("")
    print("总计: %d OK / %d FAIL" % (ok, bad))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
