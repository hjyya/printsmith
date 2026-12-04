"""可打印性几何分析（纯标准库，不依赖 numpy / scipy / trimesh）。

模块提供三层能力：

``OccupancyGrid``
    按采样 Z 平面做"三角面-平面求交 + 扫描线 even-odd 填充"得到的二维占据位图，
    供分析模块与 planner 复用（判断某 XY 某高度以下有没有材料）。

``analyze_object`` / ``analyze_project``
    对单个 ``ModelObject``（或整个工程的每个实例）产出 ``ObjectAnalysis``。

``analyze_mesh``
    ``analyze_object`` 的内核，直接吃一个 ``Mesh``（自测/离线分析用）。

指标口径（摘要，详见各函数 docstring）：

* 面积类指标一律用 ``cell * cell * 像素计数``，因此有 ±1 像素的量化误差。
* ``overhang_area``：朝下三角面面积之和（``nz < -cos(overhang_deg)`` 且形心离床面
  超过 ``bed_tol``），贴床面不计。
* ``overhang_area_critical``：在上面基础上，用占据栅格查三角面形心正下方
  ``0.6 + 2*layer_h`` mm 内有没有材料；有材料（被自身结构托住）则不算 critical。
* ``min_wall_proxy``：在 25%/50%/75% 高度层的占据位图上做两遍 chamfer 距离变换
  （3-4 邻域权重），取占据像素到最近空白像素的最大距离 ``d``，
  该层厚度上界为 ``2*d*cell``；全局取各层的最小值。注意这是**水平截面内**的
  厚度上界：能反映竖直薄壁，但无法反映水平薄片/薄板的厚度（切片穿过薄板时截面
  仍然很宽），chamfer 3-4 相对欧氏距离约有 5% 的低估。
* ``tipping_angle_deg``：``atan2(d, h)``，d 是质心 XY 到凸包边界的最短距离，
  h 是质心离床面高度。
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from .threemf import Mesh, ModelObject, Project3MF

__all__ = [
    "OverhangBand",
    "ObjectAnalysis",
    "OccupancyGrid",
    "build_occupancy",
    "analyze_mesh",
    "analyze_object",
    "analyze_project",
]

Vec2 = Tuple[float, float]


# --------------------------------------------------------------------- grid
class OccupancyGrid:
    """XY 占据栅格（多层），用于"某点是否有材料"的快速查询。

    第 ``i`` 层的位图 ``masks[i]`` 是长度 ``nx*ny`` 的 ``bytearray``，行主序
    （``idx = y*nx + x``），1 表示占据。栅格已经向外扩了 1 个 cell 的空白边界，
    所以对象轮廓一定落在内部。
    """

    __slots__ = ("cell", "lo", "hi", "layers", "nx", "ny", "masks")

    def __init__(
        self,
        cell: float,
        lo: Tuple[float, float],
        hi: Tuple[float, float],
        layers: List[float],
        nx: int,
        ny: int,
        masks: List[bytearray],
    ) -> None:
        self.cell = float(cell)
        self.lo = (float(lo[0]), float(lo[1]))
        self.hi = (float(hi[0]), float(hi[1]))
        self.layers = list(layers)
        self.nx = int(nx)
        self.ny = int(ny)
        self.masks = masks

    # -- 坐标 -> 像素
    def _index(self, x: float, y: float) -> int:
        """返回 ``y*nx+x``，越界返回 -1。"""
        cell = self.cell
        ix = int(math.floor((x - self.lo[0]) / cell))
        iy = int(math.floor((y - self.lo[1]) / cell))
        if 0 <= ix < self.nx and 0 <= iy < self.ny:
            return iy * self.nx + ix
        return -1

    def occupied(self, x: float, y: float, z: float) -> bool:
        """该点是否有材料：取不高于 ``z`` 的最近一层位图查表。"""
        layers = self.layers
        if not layers:
            return False
        li = bisect_right(layers, z + 1e-9) - 1
        if li < 0:
            return False
        idx = self._index(x, y)
        if idx < 0:
            return False
        return self.masks[li][idx] != 0

    def has_material_below(self, x: float, y: float, z: float, depth: float) -> bool:
        """``(x, y)`` 处在 ``(z-depth, z)`` 高度区间内是否有任何一层被占据。"""
        layers = self.layers
        if not layers:
            return False
        idx = self._index(x, y)
        if idx < 0:
            return False
        li = bisect_left(layers, z - 1e-6) - 1
        zmin = z - depth
        masks = self.masks
        while li >= 0 and layers[li] >= zmin:
            if masks[li][idx]:
                return True
            li -= 1
        return False

    def column_top(self, x: float, y: float) -> float:
        """该 XY 列上最高的材料高度；整列无材料返回 ``-inf``。"""
        idx = self._index(x, y)
        if idx < 0:
            return -math.inf
        masks = self.masks
        layers = self.layers
        for li in range(len(layers) - 1, -1, -1):
            if masks[li][idx]:
                return layers[li]
        return -math.inf


def _add_segment(rows, x1, y1, x2, y2, ylo, cell, ny) -> None:
    """把一段线段按其跨越的行中心，把 x 交点塞进 ``rows[j]``（半开区间规则）。"""
    if y1 == y2:
        return
    if y1 < y2:
        ya, xa, yb, xb = y1, x1, y2, x2
        dyy = y2 - y1
    else:
        ya, xa, yb, xb = y2, x2, y1, x1
        dyy = y1 - y2
    # 行中心 y = ylo + (j+0.5)*cell；取 ya <= yc < yb
    j0 = int(math.ceil((ya - ylo) / cell - 0.5))
    j1 = int(math.ceil((yb - ylo) / cell - 0.5)) - 1
    if j0 < 0:
        j0 = 0
    if j1 > ny - 1:
        j1 = ny - 1
    if j0 > j1:
        return
    slope = (xb - xa) / dyy
    for j in range(j0, j1 + 1):
        yc = ylo + (j + 0.5) * cell
        rows[j].append(xa + (yc - ya) * slope)


def build_occupancy(
    meshes: List[Mesh],
    *,
    cell: float = 1.0,
    layer_h: Optional[float] = None,
    max_layers: int = 40,
) -> OccupancyGrid:
    """把若干网格栅格化成多层 XY 占据位图。

    对每个采样 Z 平面，用三角面-平面求交得到线段，再按 y 行做扫描线
    even-odd 填充。

    参数
    ----
    meshes : 网格列表（通常是 ``obj.world_mesh()``，或单个 ``Mesh``）。
    cell : XY 像素边长（mm）。传 ``None`` 视作 1.0；大模型会自动放大到 ≤1.5mm。
    layer_h : 采样 Z 间距；``None`` 表示默认每 5mm 一层。
    max_layers : 层数上限（含顶/底），超出时自动加大间距。

    返回
    ----
    ``OccupancyGrid``。
    """
    if not meshes:
        return OccupancyGrid(1.0, (0.0, 0.0), (0.0, 0.0), [], 1, 1, [bytearray(1)])

    if len(meshes) == 1:
        verts = meshes[0].vertices
        tris = meshes[0].triangles
    else:
        verts = []
        tris = []
        for m in meshes:
            off = len(verts)
            verts.extend(m.vertices)
            tris.extend((a + off, b + off, c + off) for a, b, c in m.triangles)

    if not verts or not tris:
        return OccupancyGrid(1.0, (0.0, 0.0), (0.0, 0.0), [], 1, 1, [bytearray(1)])

    xs = [v[0] for v in verts]
    ys = [v[1] for v in verts]
    zs = [v[2] for v in verts]
    xmin, xmax = min(xs), max(xs)
    ymin, ymax = min(ys), max(ys)
    zmin, zmax = min(zs), max(zs)

    # --- 自动 cell：控制单层单元数，最大 1.5mm
    if cell is None or cell <= 0:
        cell = 1.0
    span_area = max((xmax - xmin) * (ymax - ymin), 1.0)
    auto_cell = min(1.5, math.sqrt(span_area / 90000.0))
    if auto_cell > cell:
        cell = auto_cell

    pad = cell
    xlo, xhi = xmin - pad, xmax + pad
    ylo, yhi = ymin - pad, ymax + pad
    nx = max(1, int(math.ceil((xhi - xlo) / cell)))
    ny = max(1, int(math.ceil((yhi - ylo) / cell)))

    # --- 采样层：至少含 0.1mm 与顶层
    if zmax - zmin < 1e-9:
        layers = [zmax]
    else:
        z0 = 0.1 if zmin < 0.05 else zmin + 0.1
        if z0 >= zmax:
            z0 = zmin
        h = zmax - z0
        step = layer_h if (layer_h and layer_h > 0) else 5.0
        n = int(h / step) + 1
        limit = max(1, int(max_layers) - 1)
        if n > limit:
            n = limit
        step = h / n
        layers = [z0 + i * step for i in range(n + 1)]
        layers[-1] = zmax

    # --- 三角形坐标缓存（避免内层热循环反复做顶点索引）
    txyz: List[Tuple[float, float, float, float, float, float, float, float, float]] = []
    for ia, ib, ic in tris:
        ax, ay, az = verts[ia]
        bx, by, bz = verts[ib]
        cx, cy, cz = verts[ic]
        txyz.append((ax, ay, az, bx, by, bz, cx, cy, cz))

    # --- 每个三角面跨越哪些层
    layer_tris: List[List[int]] = [[] for _ in layers]
    for k in range(len(txyz)):
        t = txyz[k]
        az, bz, cz = t[2], t[5], t[8]
        tzmin = az if az < bz else bz
        if cz < tzmin:
            tzmin = cz
        tzmax = az if az > bz else bz
        if cz > tzmax:
            tzmax = cz
        i0 = bisect_left(layers, tzmin)
        i1 = bisect_right(layers, tzmax) - 1
        for li in range(i0, i1 + 1):
            layer_tris[li].append(k)

    inv_cell = 1.0 / cell
    add_seg = _add_segment
    masks: List[bytearray] = []
    for li, z in enumerate(layers):
        rows: List[List[float]] = [[] for _ in range(ny)]
        for k in layer_tris[li]:
            ax, ay, az, bx, by, bz, cx, cy, cz = txyz[k]
            nhit = 0
            if (az < z) != (bz < z):
                t = (z - az) / (bz - az)
                x1 = ax + t * (bx - ax)
                y1 = ay + t * (by - ay)
                nhit = 1
            if (bz < z) != (cz < z):
                t = (z - bz) / (cz - bz)
                if nhit:
                    x2 = bx + t * (cx - bx)
                    y2 = by + t * (cy - by)
                    nhit = 2
                else:
                    x1 = bx + t * (cx - bx)
                    y1 = by + t * (cy - by)
                    nhit = 1
            if nhit == 1 and (cz < z) != (az < z):
                t = (z - cz) / (az - cz)
                x2 = cx + t * (ax - cx)
                y2 = cy + t * (ay - cy)
                nhit = 2
            if nhit == 2:
                add_seg(rows, x1, y1, x2, y2, ylo, cell, ny)

        mask = bytearray(nx * ny)
        for j in range(ny):
            row = rows[j]
            if len(row) < 2:
                continue
            row.sort()
            base = j * nx
            for p in range(0, len(row) - 1, 2):
                i0 = int(math.ceil((row[p] - xlo) * inv_cell - 0.5))
                i1 = int(math.floor((row[p + 1] - xlo) * inv_cell - 0.5))
                if i0 < 0:
                    i0 = 0
                if i1 > nx - 1:
                    i1 = nx - 1
                if i0 <= i1:
                    mask[base + i0: base + i1 + 1] = b"\x01" * (i1 - i0 + 1)
        masks.append(mask)

    return OccupancyGrid(cell, (xlo, ylo), (xhi, yhi), layers, nx, ny, masks)


# ------------------------------------------------------------ 几何辅助
def _geometry_stats(verts: Sequence[Tuple[float, float, float]],
                    tris: Sequence[Tuple[int, int, int]]) -> Dict[str, object]:
    """一趟遍历算出：面积/法向 nz/形心/三角面 z 范围/体积/体积质心。"""
    n = len(tris)
    areas = [0.0] * n
    nzs = [0.0] * n
    cxs = [0.0] * n
    cys = [0.0] * n
    czs = [0.0] * n
    zlo = [0.0] * n
    zhi = [0.0] * n
    vol6 = 0.0
    mxs = mys = mzs = 0.0
    total_area = 0.0
    sqrt = math.sqrt
    for k in range(n):
        ia, ib, ic = tris[k]
        ax, ay, az = verts[ia]
        bx, by, bz = verts[ib]
        cx, cy, cz = verts[ic]
        ux = bx - ax
        uy = by - ay
        uz = bz - az
        vx = cx - ax
        vy = cy - ay
        vz = cz - az
        nx_ = uy * vz - uz * vy
        ny_ = uz * vx - ux * vz
        nz_ = ux * vy - uy * vx
        ln = sqrt(nx_ * nx_ + ny_ * ny_ + nz_ * nz_)
        if ln > 1e-12:
            a = 0.5 * ln
            areas[k] = a
            total_area += a
            nzs[k] = nz_ / ln
        cxs[k] = (ax + bx + cx) / 3.0
        cys[k] = (ay + by + cy) / 3.0
        czs[k] = (az + bz + cz) / 3.0
        if az < bz:
            lo = az if az < cz else cz
            hi = bz if bz > cz else cz
        else:
            lo = bz if bz < cz else cz
            hi = az if az > cz else cz
        zlo[k] = lo
        zhi[k] = hi
        v6 = ax * (by * cz - bz * cy) - ay * (bx * cz - bz * cx) + az * (bx * cy - by * cx)
        vol6 += v6
        mxs += v6 * (ax + bx + cx)
        mys += v6 * (ay + by + cy)
        mzs += v6 * (az + bz + cz)

    volume = abs(vol6) / 6.0
    if abs(vol6) > 1e-12:
        # Σ v*(a+b+c)/4 / V  =>  mxs / (4*vol6)
        com = (0.25 * mxs / vol6, 0.25 * mys / vol6, 0.25 * mzs / vol6)
    else:
        m = max(1, len(verts))
        com = (sum(v[0] for v in verts) / m,
               sum(v[1] for v in verts) / m,
               sum(v[2] for v in verts) / m)
    return {
        "areas": areas,
        "nzs": nzs,
        "cxs": cxs,
        "cys": cys,
        "czs": czs,
        "zlo": zlo,
        "zhi": zhi,
        "volume": volume,
        "area": total_area,
        "com": com,
    }


def _cross(o: Vec2, a: Vec2, b: Vec2) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _convex_hull(points: Sequence[Vec2]) -> List[Vec2]:
    """Andrew monotone chain 凸包（逆时针，丢弃共线中间点）。"""
    pts = sorted(set(points))
    if len(pts) <= 2:
        return list(pts)
    lower: List[Vec2] = []
    for p in pts:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= 0.0:
            lower.pop()
        lower.append(p)
    upper: List[Vec2] = []
    for p in reversed(pts):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= 0.0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _polygon_metrics(hull: Sequence[Vec2]) -> Tuple[float, Vec2]:
    """返回 (凸包面积, 多边形形心)。"""
    m = len(hull)
    if m < 3:
        if not hull:
            return 0.0, (0.0, 0.0)
        return 0.0, hull[0]
    a2 = 0.0
    cx = 0.0
    cy = 0.0
    for i in range(m):
        x1, y1 = hull[i]
        x2, y2 = hull[(i + 1) % m]
        cr = x1 * y2 - x2 * y1
        a2 += cr
        cx += (x1 + x2) * cr
        cy += (y1 + y2) * cr
    if abs(a2) < 1e-12:
        return 0.0, (sum(p[0] for p in hull) / m, sum(p[1] for p in hull) / m)
    area = abs(a2) * 0.5
    return area, (cx / (3.0 * a2), cy / (3.0 * a2))


def _min_dist_to_polygon(p: Vec2, hull: Sequence[Vec2]) -> float:
    """点 ``p`` 到凸包边界（各条边）的最短距离。"""
    m = len(hull)
    if m < 2:
        return 0.0 if m == 0 else math.hypot(p[0] - hull[0][0], p[1] - hull[0][1])
    px, py = p
    best = math.inf
    for i in range(m):
        ax, ay = hull[i]
        bx, by = hull[(i + 1) % m]
        ex = bx - ax
        ey = by - ay
        ll = ex * ex + ey * ey
        if ll <= 1e-18:
            d = math.hypot(px - ax, py - ay)
        else:
            t = ((px - ax) * ex + (py - ay) * ey) / ll
            if t < 0.0:
                t = 0.0
            elif t > 1.0:
                t = 1.0
            d = math.hypot(px - (ax + t * ex), py - (ay + t * ey))
        if d < best:
            best = d
    return best


def _chamfer_max_half_thickness(mask: bytearray, nx: int, ny: int) -> float:
    """两遍 chamfer(3-4) 距离变换，返回占据像素到最近空白像素的最大距离（单位 cell）。

    这是"截面内半厚度"的近似；3-4 权重对欧氏距离约有 5% 的低估。
    """
    INF = 1 << 20
    size = nx * ny
    d = [INF] * size
    for i in range(size):
        if not mask[i]:
            d[i] = 0

    # 正扫
    for y in range(ny):
        base = y * nx
        for x in range(nx):
            i = base + x
            v = d[i]
            if v == 0:
                continue
            if x > 0:
                t = d[i - 1] + 3
                if t < v:
                    v = t
            if y > 0:
                up = i - nx
                t = d[up] + 3
                if t < v:
                    v = t
                if x > 0:
                    t = d[up - 1] + 4
                    if t < v:
                        v = t
                if x + 1 < nx:
                    t = d[up + 1] + 4
                    if t < v:
                        v = t
            d[i] = v

    # 反扫
    for y in range(ny - 1, -1, -1):
        base = y * nx
        for x in range(nx - 1, -1, -1):
            i = base + x
            v = d[i]
            if v == 0:
                continue
            if x + 1 < nx:
                t = d[i + 1] + 3
                if t < v:
                    v = t
            if y + 1 < ny:
                dn = i + nx
                t = d[dn] + 3
                if t < v:
                    v = t
                if x + 1 < nx:
                    t = d[dn + 1] + 4
                    if t < v:
                        v = t
                if x > 0:
                    t = d[dn - 1] + 4
                    if t < v:
                        v = t
            d[i] = v

    best = 0
    for i in range(size):
        if mask[i] and d[i] > best:
            best = d[i]
    if best >= INF:  # 整层全占据（理论上被 padding 排除），退化为 0
        return 0.0
    return best / 3.0


# ------------------------------------------------------------------ 结果类型
@dataclass
class OverhangBand:
    """一段 Z 高度区间内的悬垂面积统计。

    ``max_angle_deg`` 是该带内朝下面法向与竖直向下方向的夹角最大值
    （0° ≈ 水平朝下，45° 即通常的支撑临界角）。
    """

    z0: float
    z1: float
    area: float
    max_angle_deg: float


@dataclass
class ObjectAnalysis:
    """单个对象（某个实例）的可打印性分析结果。字段语义见模块 docstring。"""

    name: str
    size: Tuple[float, float, float]
    bbox_min: Tuple[float, float, float]
    bbox_max: Tuple[float, float, float]
    volume: float
    surface_area: float
    triangle_count: int
    shell_count: int
    bed_contact_area: float
    footprint_area: float
    contact_ratio: float
    com: Tuple[float, float, float]
    com_offset: float
    com_height: float
    aspect_ratio: float
    tipping_angle_deg: float
    overhang_area: float
    overhang_area_critical: float
    overhang_bands: List[OverhangBand]
    bridge_area: float
    bridge_count: int
    min_wall_proxy: float
    layer_areas: List[float]
    layer_zs: List[float]
    hollow_ratio: float
    warnings: List[str]
    raster: Optional[object] = None


# --------------------------------------------------------------------- 核心
def analyze_mesh(
    mesh: Mesh,
    name: str = "mesh",
    *,
    layer_h: float = 0.2,
    overhang_deg: float = 45.0,
    bed_tol: float = 0.2,
    cell: Optional[float] = None,
) -> ObjectAnalysis:
    """分析一个已烘焙到床坐标系的 ``Mesh``，返回 ``ObjectAnalysis``。"""
    verts = mesh.vertices
    tris = mesh.triangles
    warnings: List[str] = []

    if not verts or not tris:
        return ObjectAnalysis(
            name=name, size=(0.0, 0.0, 0.0),
            bbox_min=(0.0, 0.0, 0.0), bbox_max=(0.0, 0.0, 0.0),
            volume=0.0, surface_area=0.0, triangle_count=0, shell_count=0,
            bed_contact_area=0.0, footprint_area=0.0, contact_ratio=0.0,
            com=(0.0, 0.0, 0.0), com_offset=0.0, com_height=0.0,
            aspect_ratio=0.0, tipping_angle_deg=90.0,
            overhang_area=0.0, overhang_area_critical=0.0, overhang_bands=[],
            bridge_area=0.0, bridge_count=0, min_wall_proxy=0.0,
            layer_areas=[], layer_zs=[], hollow_ratio=0.0,
            warnings=["网格为空，无法分析"], raster=None,
        )

    xs = [v[0] for v in verts]
    ys = [v[1] for v in verts]
    zs = [v[2] for v in verts]
    xmin, xmax = min(xs), max(xs)
    ymin, ymax = min(ys), max(ys)
    zmin, zmax = min(zs), max(zs)
    dx, dy, dz = xmax - xmin, ymax - ymin, zmax - zmin

    st = _geometry_stats(verts, tris)
    areas: List[float] = st["areas"]  # type: ignore[assignment]
    nzs: List[float] = st["nzs"]  # type: ignore[assignment]
    cxs: List[float] = st["cxs"]  # type: ignore[assignment]
    cys: List[float] = st["cys"]  # type: ignore[assignment]
    czs: List[float] = st["czs"]  # type: ignore[assignment]
    zhi_t: List[float] = st["zhi"]  # type: ignore[assignment]
    volume: float = st["volume"]  # type: ignore[assignment]
    surface_area: float = st["area"]  # type: ignore[assignment]
    com: Tuple[float, float, float] = st["com"]  # type: ignore[assignment]

    # --- 占据栅格（默认 5mm 层高、最多 40 层、cell 默认 1mm）
    grid = build_occupancy([mesh], cell=1.0 if cell is None else cell,
                           layer_h=None, max_layers=40)
    gcell = grid.cell

    # --- 层面积 / 贴床接触（栅格）
    layer_areas = [gcell * gcell * m.count(1) for m in grid.masks]
    raster_bed = 0.0
    if layer_areas and grid.layers[0] <= max(0.5, bed_tol * 2.0):
        raster_bed = layer_areas[0]

    # --- 贴床接触（三角面：全部顶点都在床面附近且朝下）
    tri_bed = 0.0
    for k in range(len(tris)):
        if zhi_t[k] <= bed_tol and nzs[k] < -0.5:
            tri_bed += areas[k]
    bed_contact = raster_bed if raster_bed > tri_bed else tri_bed

    # --- footprint：所有顶点投影的凸包
    hull = _convex_hull([(v[0], v[1]) for v in verts])
    footprint, hull_centroid = _polygon_metrics(hull)

    # --- 悬垂 / 悬垂分带 / critical
    cth = math.cos(math.radians(overhang_deg))
    crit_depth = 0.6 + 2.0 * layer_h
    band_h = 2.0 if 10.0 * layer_h < 2.0 else 10.0 * layer_h
    bands: Dict[int, List[float]] = {}
    overhang_total = 0.0
    overhang_crit = 0.0
    has_below = grid.has_material_below
    acos = math.acos
    deg = math.degrees
    for k in range(len(tris)):
        nz = nzs[k]
        if nz >= -cth:
            continue
        zc = czs[k]
        if zc <= bed_tol:
            continue
        a = areas[k]
        if a <= 0.0:
            continue
        overhang_total += a
        if not has_below(cxs[k], cys[k], zc, crit_depth):
            overhang_crit += a
        ang = deg(acos(-nz if nz > -1.0 else 1.0))
        bi = int(zc // band_h)
        rec = bands.get(bi)
        if rec is None:
            bands[bi] = [a, ang]
        else:
            rec[0] += a
            if ang > rec[1]:
                rec[1] = ang
    overhang_bands = [
        OverhangBand(z0=bi * band_h, z1=(bi + 1) * band_h, area=v[0], max_angle_deg=v[1])
        for bi, v in sorted(bands.items())
    ]

    # --- 桥接候选：朝下、近水平、细长的三角面 --> 3mm 网格并查集聚类
    cand_area = 0.0
    cand_idx: List[int] = []
    cand_bx: List[int] = []
    cand_by: List[int] = []
    for k in range(len(tris)):
        nz = nzs[k]
        if nz > -0.985:
            continue
        if czs[k] <= bed_tol:
            continue
        ia, ib, ic = tris[k]
        ax, ay, _ = verts[ia]
        bx, by, _ = verts[ib]
        cx, cy, _ = verts[ic]
        e1 = math.hypot(bx - ax, by - ay)
        e2 = math.hypot(cx - bx, cy - by)
        e3 = math.hypot(ax - cx, ay - cy)
        emin = e1 if e1 < e2 else e2
        if e3 < emin:
            emin = e3
        emax = e1 if e1 > e2 else e2
        if e3 > emax:
            emax = e3
        if emax <= 8.0 or emin <= 1e-9 or emax / emin <= 3.0:
            continue
        cand_area += areas[k]
        cand_idx.append(k)
        cand_bx.append(int(math.floor(cxs[k] / 3.0)))
        cand_by.append(int(math.floor(cys[k] / 3.0)))

    bridge_count = 0
    if cand_idx:
        parent = list(range(len(cand_idx)))

        def find(a: int) -> int:
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        first_in_bucket: Dict[Tuple[int, int], int] = {}
        for ci in range(len(cand_idx)):
            key = (cand_bx[ci], cand_by[ci])
            rep = first_in_bucket.get(key)
            if rep is None:
                first_in_bucket[key] = ci
            else:
                ra, rb = find(ci), find(rep)
                if ra != rb:
                    parent[ra] = rb
        for key, rep in first_in_bucket.items():
            for ox in (-1, 0, 1):
                for oy in (-1, 0, 1):
                    other = first_in_bucket.get((key[0] + ox, key[1] + oy))
                    if other is not None and other != rep:
                        ra, rb = find(rep), find(other)
                        if ra != rb:
                            parent[ra] = rb
        bridge_count = len({find(i) for i in range(len(cand_idx))})
    bridge_area = cand_area

    # --- 最薄处 proxy：在 25/50/75% 层的占据位图上做 chamfer 距离变换
    thick_samples: List[float] = []
    L = len(grid.masks)
    if L:
        picked = sorted({min(L - 1, max(0, int(round(f * (L - 1)))))
                         for f in (0.25, 0.5, 0.75)})
        for li in picked:
            mask = grid.masks[li]
            if not mask.count(1):
                continue
            dmax = _chamfer_max_half_thickness(mask, grid.nx, grid.ny)
            thick_samples.append(2.0 * dmax * gcell)
    min_wall = min(thick_samples) if thick_samples else 0.0

    # --- 质心指标
    com_x, com_y, com_z = com
    com_offset = math.hypot(com_x - hull_centroid[0], com_y - hull_centroid[1])
    com_height = com_z
    if hull and com_height > 1e-9:
        d_edge = _min_dist_to_polygon((com_x, com_y), hull)
        tipping = math.degrees(math.atan2(d_edge, com_height))
    else:
        tipping = 90.0

    # --- 其它派生量
    max_xy = dx if dx > dy else dy
    aspect = dz / max_xy if max_xy > 1e-9 else 0.0
    contact_ratio = bed_contact / footprint if footprint > 1e-9 else 0.0
    if contact_ratio > 1.0:
        contact_ratio = 1.0
    box_vol = dx * dy * dz
    hollow = volume / box_vol if box_vol > 1e-9 else 0.0

    # --- 连通分量（按顶点索引并查集）
    shell_count = _shell_count(len(verts), tris)

    # --- 警告文案
    if bed_contact < 1.0:
        warnings.append("几乎无贴床接触，首层可能无法附着，建议加 brim/raft 或加支撑底座")
    elif contact_ratio < 0.15:
        warnings.append("贴床接触面积偏小（占 footprint %.0f%%），建议加 brim" % (contact_ratio * 100.0))
    if tipping < 20.0:
        warnings.append("质心偏高、底边支撑短，倾倒角仅 %.1f°，易翻倒" % tipping)
    if aspect > 3.0:
        warnings.append("高径比 %.2f，细高件，建议降低速度或加辅助支撑" % aspect)
    if overhang_crit > 0.0 and overhang_crit > 0.08 * max(surface_area, 1e-9):
        warnings.append("需要支撑的悬垂面积 %.1f mm²，建议开启支撑" % overhang_crit)
    if bridge_count > 0:
        warnings.append("检测到 %d 处桥接候选（共 %.1f mm²），桥接下方需良好冷却" % (bridge_count, bridge_area))
    if min_wall > 0.0 and min_wall < 1.2:
        warnings.append("最薄处估计约 %.2f mm，低于常见喷嘴直径，可能打印失败" % min_wall)
    if hollow < 0.12:
        warnings.append("包围盒填充率仅 %.0f%%，薄壳/大空心结构，注意壁厚与刚度" % (hollow * 100.0))
    if com_offset > 0.2 * max(max_xy, 1e-9):
        warnings.append("体积质心偏离投影形心 %.1f mm，注意送料/热床附着不均" % com_offset)

    return ObjectAnalysis(
        name=name,
        size=(dx, dy, dz),
        bbox_min=(xmin, ymin, zmin),
        bbox_max=(xmax, ymax, zmax),
        volume=volume,
        surface_area=surface_area,
        triangle_count=len(tris),
        shell_count=shell_count,
        bed_contact_area=bed_contact,
        footprint_area=footprint,
        contact_ratio=contact_ratio,
        com=com,
        com_offset=com_offset,
        com_height=com_height,
        aspect_ratio=aspect,
        tipping_angle_deg=tipping,
        overhang_area=overhang_total,
        overhang_area_critical=overhang_crit,
        overhang_bands=overhang_bands,
        bridge_area=bridge_area,
        bridge_count=bridge_count,
        min_wall_proxy=min_wall,
        layer_areas=layer_areas,
        layer_zs=list(grid.layers),
        hollow_ratio=hollow,
        warnings=warnings,
        raster=grid,
    )


def _shell_count(nverts: int, tris: Sequence[Tuple[int, int, int]]) -> int:
    """按三角面共享顶点做并查集，统计有三角面的连通分量数。"""
    if not tris:
        return 0
    parent = list(range(nverts))

    def find(a: int) -> int:
        p = parent
        while p[a] != a:
            p[a] = p[p[a]]
            a = p[a]
        return a

    for ia, ib, ic in tris:
        ra = find(ia)
        rb = find(ib)
        if ra != rb:
            parent[rb] = ra
        rc = find(ic)
        if rc != ra:
            parent[rc] = ra

    roots = set()
    for ia, ib, ic in tris:
        roots.add(find(ia))
    return len(roots)


def analyze_object(
    obj: ModelObject,
    instance: int = 0,
    *,
    layer_h: float = 0.2,
    overhang_deg: float = 45.0,
    bed_tol: float = 0.2,
    cell: Optional[float] = None,
) -> ObjectAnalysis:
    """分析 ``obj`` 的第 ``instance`` 个实例（世界坐标）。"""
    mesh = obj.world_mesh(instance if obj.instances else 0)
    return analyze_mesh(mesh, obj.name, layer_h=layer_h, overhang_deg=overhang_deg,
                        bed_tol=bed_tol, cell=cell)


def analyze_project(
    proj: Project3MF,
    *,
    layer_h: float = 0.2,
    overhang_deg: float = 45.0,
) -> List[ObjectAnalysis]:
    """分析工程里的所有对象实例，返回扁平的结果列表。"""
    out: List[ObjectAnalysis] = []
    for obj in proj.objects:
        n = max(1, len(obj.instances))
        for i in range(n):
            res = analyze_object(obj, i, layer_h=layer_h, overhang_deg=overhang_deg)
            if n > 1:
                res.name = "%s#%d" % (obj.name, i + 1)
            out.append(res)
    return out
