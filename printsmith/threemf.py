"""Read and write Snapmaker Orca project 3MF files.

The format is Orca's own flavour of 3MF (derived from Bambu Studio).  Two files matter:

``3D/3dmodel.model``
    geometry.  Every *volume* is its own ``<object>`` with a ``<mesh>``; the model object
    is an ``<object>`` holding ``<components>`` that place those volumes; ``<build><item>``
    places the model object on the bed.

``Metadata/model_settings.config``
    everything the slicer needs beyond raw triangles: object names, which volume is a
    normal part / negative part / support enforcer / support blocker, **per-object and
    per-volume print settings**, and which instances sit on which plate.

``Metadata/project_settings.config``
    the flattened print configuration (printer + process + filaments).  This is what makes
    a project open *ready to slice* instead of falling back to whatever preset is selected.

Matrices: 3MF ``transform`` attributes are 12 numbers in column-major order with the
translation last; ``model_settings.config`` ``matrix`` metadata is 16 numbers row-major.
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

Matrix = List[List[float]]
Vec3 = Tuple[float, float, float]

CORETYPE_MODEL = "application/vnd.ms-package.3dmanufacturing-3dmodel+xml"

VOLUME_SUBTYPES = {
    "normal_part": "normal",
    "negative_part": "negative",
    "modifier_part": "modifier",
    "support_enforcer": "support_enforcer",
    "support_blocker": "support_blocker",
}
SUBTYPE_TO_XML = {
    "normal": "normal_part",
    "negative": "negative_part",
    "modifier": "modifier_part",
    "support_enforcer": "support_enforcer",
    "support_blocker": "support_blocker",
}

# --------------------------------------------------------------------- matrices
IDENTITY: Matrix = [[1.0, 0, 0, 0], [0, 1.0, 0, 0], [0, 0, 1.0, 0], [0, 0, 0, 1.0]]


def parse_transform12(text: str) -> Matrix:
    """'m00 m10 m20 m01 m11 m21 m02 m12 m22 tx ty tz' (column-major 3x3 + translation)."""
    if not text:
        return [row[:] for row in IDENTITY]
    nums = [float(v) for v in text.replace(",", " ").split()]
    if len(nums) == 16:  # some exporters emit a full 4x4, row-major
        return [nums[i * 4 : i * 4 + 4] for i in range(4)]
    if len(nums) != 12:
        return [row[:] for row in IDENTITY]
    m = [row[:] for row in IDENTITY]
    for i in range(9):
        m[i % 3][i // 3] = nums[i]
    m[0][3], m[1][3], m[2][3] = nums[9], nums[10], nums[11]
    return m


def format_transform12(m: Matrix) -> str:
    vals = [m[i % 3][i // 3] for i in range(9)] + [m[0][3], m[1][3], m[2][3]]
    return " ".join(_num(v) for v in vals)


def parse_matrix16(text: str) -> Matrix:
    """16 numbers, row-major (``for r: for c:``) as written by Orca."""
    if not text:
        return [row[:] for row in IDENTITY]
    nums = [float(v) for v in text.replace(",", " ").split()]
    if len(nums) == 12:
        return parse_transform12(text)
    if len(nums) != 16:
        return [row[:] for row in IDENTITY]
    return [nums[i * 4 : i * 4 + 4] for i in range(4)]


def format_matrix16(m: Matrix) -> str:
    return " ".join(_num(m[r][c]) for r in range(4) for c in range(4))


def _num(v: float) -> str:
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    return ("%.9f" % v).rstrip("0").rstrip(".")


def mat_mul(a: Matrix, b: Matrix) -> Matrix:
    return [[sum(a[r][k] * b[k][c] for k in range(4)) for c in range(4)] for r in range(4)]


def mat_apply(m: Matrix, p: Sequence[float]) -> Vec3:
    x, y, z = p[0], p[1], p[2]
    return (
        m[0][0] * x + m[0][1] * y + m[0][2] * z + m[0][3],
        m[1][0] * x + m[1][1] * y + m[1][2] * z + m[1][3],
        m[2][0] * x + m[2][1] * y + m[2][2] * z + m[2][3],
    )


def translation(x: float, y: float, z: float) -> Matrix:
    m = [row[:] for row in IDENTITY]
    m[0][3], m[1][3], m[2][3] = x, y, z
    return m


def rotation_z(deg: float) -> Matrix:
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    m = [row[:] for row in IDENTITY]
    m[0][0], m[0][1] = c, -s
    m[1][0], m[1][1] = s, c
    return m


# ---------------------------------------------------------------------- meshes
@dataclass
class Mesh:
    vertices: List[Vec3] = field(default_factory=list)
    triangles: List[Tuple[int, int, int]] = field(default_factory=list)
    # Orca stores multi-colour / MMU painting as a ``paint_color`` attribute on each
    # <triangle>.  Keep it as a parallel list so all existing ``for a, b, c in
    # mesh.triangles`` call sites stay valid; an empty list means an unpainted mesh.
    paint_colors: List[Optional[str]] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.triangles)

    def transformed(self, m: Matrix) -> "Mesh":
        if m == IDENTITY:
            return Mesh(self.vertices, self.triangles, self.paint_colors)
        return Mesh([mat_apply(m, v) for v in self.vertices], self.triangles,
                    self.paint_colors)

    def bbox(self) -> Tuple[Vec3, Vec3]:
        if not self.vertices:
            return ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        xs = [v[0] for v in self.vertices]
        ys = [v[1] for v in self.vertices]
        zs = [v[2] for v in self.vertices]
        return ((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))

    def volume(self) -> float:
        """Signed volume via the divergence theorem; absolute value returned."""
        vol = 0.0
        verts = self.vertices
        for a, b, c in self.triangles:
            ax, ay, az = verts[a]
            bx, by, bz = verts[b]
            cx, cy, cz = verts[c]
            vol += (
                ax * (by * cz - bz * cy)
                - ay * (bx * cz - bz * cx)
                + az * (bx * cy - by * cx)
            )
        return abs(vol) / 6.0

    def area(self) -> float:
        total = 0.0
        verts = self.vertices
        for a, b, c in self.triangles:
            ax, ay, az = verts[a]
            bx, by, bz = verts[b]
            cx, cy, cz = verts[c]
            ux, uy, uz = bx - ax, by - ay, bz - az
            vx, vy, vz = cx - ax, cy - ay, cz - az
            nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
            total += 0.5 * math.sqrt(nx * nx + ny * ny + nz * nz)
        return total

    def centroid(self) -> Vec3:
        """Volume centroid (closed mesh); falls back to vertex average."""
        vol = 0.0
        cx = cy = cz = 0.0
        verts = self.vertices
        for a, b, c in self.triangles:
            ax, ay, az = verts[a]
            bx, by, bz = verts[b]
            px, py, pz = verts[c]
            v = (
                ax * (by * pz - bz * py)
                - ay * (bx * pz - bz * px)
                + az * (bx * py - by * px)
            ) / 6.0
            vol += v
            cx += v * (ax + bx + px) / 4.0
            cy += v * (ay + by + py) / 4.0
            cz += v * (az + bz + pz) / 4.0
        if abs(vol) < 1e-9:
            n = max(1, len(verts))
            return (sum(v[0] for v in verts) / n, sum(v[1] for v in verts) / n, sum(v[2] for v in verts) / n)
        return (cx / vol, cy / vol, cz / vol)


# --------------------------------------------------------------------- project
@dataclass
class Volume:
    id: int
    name: str
    subtype: str = "normal"          # normal | negative | modifier | support_enforcer | support_blocker
    matrix: Matrix = field(default_factory=lambda: [r[:] for r in IDENTITY])
    config: Dict[str, Any] = field(default_factory=dict)   # per-volume (region) settings
    mesh: Mesh = field(default_factory=Mesh)
    source_file: str = ""


@dataclass
class ModelObject:
    id: int                            # 3MF parent object id
    name: str
    volumes: List[Volume] = field(default_factory=list)
    config: Dict[str, Any] = field(default_factory=dict)   # per-object settings
    instances: List[Matrix] = field(default_factory=list)  # world transforms (one per instance)
    plate: int = 1
    identify_id: int = 0

    def world_mesh(self, instance: int = 0) -> Mesh:
        """All normal-part volumes baked into bed coordinates for one instance."""
        base = self.instances[instance] if self.instances else [r[:] for r in IDENTITY]
        out = Mesh()
        for vol in self.volumes:
            if vol.subtype in ("negative", "modifier"):
                continue
            m = mat_mul(base, vol.matrix)
            part = vol.mesh.transformed(m)
            off = len(out.vertices)
            out.vertices.extend(part.vertices)
            out.triangles.extend((a + off, b + off, c + off) for a, b, c in part.triangles)
            out.paint_colors.extend(part.paint_colors or [None] * len(part.triangles))
        return out

    def all_world_meshes(self, instance: int = 0) -> List[Mesh]:
        base = self.instances[instance] if self.instances else [r[:] for r in IDENTITY]
        return [v.mesh.transformed(mat_mul(base, v.matrix)) for v in self.volumes]


@dataclass
class Plate:
    index: int = 0
    name: str = ""
    instances: List[Tuple[int, int]] = field(default_factory=list)  # (object_id, instance_id)
    meta: Dict[str, str] = field(default_factory=dict)


@dataclass
class Project3MF:
    objects: List[ModelObject] = field(default_factory=list)
    plates: List[Plate] = field(default_factory=list)
    project_settings: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, str] = field(default_factory=dict)
    # Original preview images.  Re-rendering them in pure Python loses the per-triangle
    # paint colours, which makes a three-colour project look single-colour in Orca.
    thumbnails: Dict[str, bytes] = field(default_factory=dict)
    source_path: str = ""
    had_settings: bool = False
    had_project_config: bool = False

    def object_by_id(self, oid: int) -> Optional[ModelObject]:
        for obj in self.objects:
            if obj.id == oid:
                return obj
        return None

    def bbox(self) -> Tuple[Vec3, Vec3]:
        lo = [math.inf] * 3
        hi = [-math.inf] * 3
        for obj in self.objects:
            for inst in range(max(1, len(obj.instances))):
                mn, mx = obj.world_mesh(inst).bbox()
                for i in range(3):
                    lo[i] = min(lo[i], mn[i])
                    hi[i] = max(hi[i], mx[i])
        if lo[0] is math.inf:
            return ((0, 0, 0), (0, 0, 0))
        return (tuple(lo), tuple(hi))  # type: ignore[return-value]


# ------------------------------------------------------------------- xml utils
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _find(el: ET.Element, name: str) -> Optional[ET.Element]:
    for child in el:
        if _local(child.tag) == name:
            return child
    return None


def _findall(el: ET.Element, name: str) -> List[ET.Element]:
    return [c for c in el if _local(c.tag) == name]


def _attr(el: ET.Element, name: str) -> Optional[str]:
    """Attribute lookup that tolerates namespaced names (``p:path`` -> ``{ns}path``)."""
    if name in el.attrib:
        return el.attrib[name]
    for key, value in el.attrib.items():
        if key.endswith("}" + name):
            return value
    return None


def _merge_meshes(a: Mesh, b: Mesh) -> Mesh:
    offset = len(a.vertices)
    colors_a = a.paint_colors or [None] * len(a.triangles)
    colors_b = b.paint_colors or [None] * len(b.triangles)
    return Mesh(a.vertices + b.vertices,
                a.triangles + [(i + offset, j + offset, k + offset) for i, j, k in b.triangles],
                colors_a + colors_b)


def _collect_model_parts(zf: "zipfile.ZipFile", names: set, main_name: str) -> Dict[str, Dict[str, Any]]:
    """Index every ``.model`` part in the archive by object id.

    Orca (and Studio) re-save projects using the 3MF production extension: the main
    ``3dmodel.model`` only carries ``<component p:path="/3D/Objects/x.model" objectid="1">``
    and the triangles live in that separate part.  A reader that only looks at the main
    model therefore sees empty geometry -- for our own canonicalised output as much as
    for any community file.
    """
    parts: Dict[str, Dict[str, Any]] = {}
    ordered = [main_name] + [n for n in sorted(names)
                             if n.lower().endswith(".model") and n != main_name]
    for name in ordered:
        try:
            with zf.open(name) as fh:
                root = ET.parse(fh).getroot()
        except (ET.ParseError, KeyError, OSError):
            continue
        entry: Dict[str, Any] = {"meshes": {}, "components": {}}
        resources = _find(root, "resources")
        if resources is not None:
            for obj_el in _findall(resources, "object"):
                oid = int(obj_el.get("id", "0"))
                mesh_el = _find(obj_el, "mesh")
                if mesh_el is not None:
                    entry["meshes"][oid] = _read_mesh(mesh_el)
                    continue
                comps_el = _find(obj_el, "components")
                if comps_el is not None:
                    items = []
                    for comp in _findall(comps_el, "component"):
                        sub = _attr(comp, "path") or ""
                        if sub.startswith("/"):
                            sub = sub.lstrip("/")
                        # No p:path means "same part as the parent object".
                        sub = sub or name
                        items.append((sub, int(comp.get("objectid", "0")),
                                      parse_transform12(comp.get("transform", ""))))
                    entry["components"][oid] = items
        parts[name] = entry
    return parts


def _resolve_part_mesh(parts: Dict[str, Dict[str, Any]], part: str, oid: int,
                       depth: int = 0) -> Mesh:
    """Follow component references (possibly into another part) and merge the geometry."""
    entry = parts.get(part) or {}
    mesh = entry.get("meshes", {}).get(oid)
    if mesh is not None:
        return mesh
    if depth >= 3:
        return Mesh()
    out = Mesh()
    for sub_part, sub_oid, matrix in entry.get("components", {}).get(oid, []):
        child = _resolve_part_mesh(parts, sub_part or part, sub_oid, depth + 1)
        if not child.triangles:
            continue
        child = child.transformed(matrix)
        out = child if not out.triangles else _merge_meshes(out, child)
    return out


def _meta_map(el: ET.Element) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for child in _findall(el, "metadata"):
        k = child.get("key")
        if k is not None:
            out[k] = child.get("value", "")
    return out


# ------------------------------------------------------------------ 3mf reader
def read_3mf(path: str) -> Project3MF:
    proj = Project3MF(source_path=path)
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        model_name = "3D/3dmodel.model"
        if model_name not in names:
            candidates = [n for n in names if n.lower().endswith(".model")]
            if not candidates:
                raise ValueError(f"{path}: 不是有效的 3MF（找不到 3dmodel.model）")
            model_name = candidates[0]
        with zf.open(model_name) as fh:
            model_root = ET.parse(fh).getroot()
        for n in names:
            if n.startswith("Metadata/") and n.lower().endswith(".png"):
                try:
                    proj.thumbnails[n] = zf.read(n)
                except (KeyError, OSError):
                    pass
        settings_root = None
        if "Metadata/model_settings.config" in names:
            with zf.open("Metadata/model_settings.config") as fh:
                settings_root = ET.parse(fh).getroot()
            proj.had_settings = True
        if "Metadata/project_settings.config" in names:
            with zf.open("Metadata/project_settings.config") as fh:
                try:
                    proj.project_settings = json.loads(fh.read().decode("utf-8-sig"))
                    proj.had_project_config = True
                except ValueError:
                    proj.project_settings = {}

    # ---- geometry
    if _find(model_root, "resources") is None:
        raise ValueError(f"{path}: 3MF 缺少 <resources>")
    with zipfile.ZipFile(path) as zf:
        parts = _collect_model_parts(zf, names, model_name)
    main_part = parts.get(model_name) or {"meshes": {}, "components": {}}
    meshes: Dict[int, Mesh] = main_part["meshes"]
    components: Dict[int, List[Tuple[str, int, Matrix]]] = main_part["components"]

    build = _find(model_root, "build")
    build_items: List[Tuple[int, Matrix]] = []
    if build is not None:
        for item in _findall(build, "item"):
            build_items.append((int(item.get("objectid", "0")), parse_transform12(item.get("transform", ""))))

    # ---- model_settings.config (names, subtypes, per-object settings, plates)
    obj_meta: Dict[int, Dict[str, Any]] = {}
    parts_meta: Dict[int, Dict[str, Any]] = {}
    if settings_root is not None:
        for obj_el in _findall(settings_root, "object"):
            oid = int(obj_el.get("id", "0"))
            meta = _meta_map(obj_el)
            for part in _findall(obj_el, "part"):
                pid_attr = part.get("id")
                if pid_attr is not None:
                    ids = [int(pid_attr)]
                else:
                    first = int(part.get("firstid", "0"))
                    last = int(part.get("lastid", "0"))
                    ids = list(range(first, last + 1))
                pmeta = _meta_map(part)
                for pid in ids:
                    parts_meta[pid] = pmeta
            obj_meta[oid] = meta
        for plate_el in _findall(settings_root, "plate"):
            plate = Plate(meta=_meta_map(plate_el))
            try:
                plate.index = int(plate.meta.get("plater_id", "1")) - 1
            except ValueError:
                plate.index = 0
            plate.name = plate.meta.get("plater_name", "")
            for mi in _findall(plate_el, "model_instance"):
                mm = _meta_map(mi)
                try:
                    plate.instances.append((int(mm.get("object_id", "0")), int(mm.get("instance_id", "0"))))
                except ValueError:
                    continue
            proj.plates.append(plate)

    # ---- assemble the object graph
    instance_counter: Dict[int, int] = {}
    by_parent: Dict[int, ModelObject] = {}
    for parent_id, item_matrix in build_items:
        if parent_id in by_parent:
            obj = by_parent[parent_id]
        else:
            obj = ModelObject(id=parent_id, name=(obj_meta.get(parent_id, {}) or {}).get("name", f"Object_{parent_id}"))
            meta = obj_meta.get(parent_id, {})
            obj.config = {k: v for k, v in meta.items() if k not in ("name", "module")}
            obj.identify_id = 0
            if parent_id in components:
                for child_part, child_id, comp_matrix in components[parent_id]:
                    pm = parts_meta.get(child_id, {})
                    subtype = VOLUME_SUBTYPES.get(pm.get("subtype", "normal_part"), "normal")
                    vol = Volume(
                        id=child_id,
                        name=pm.get("name", f"volume_{child_id}"),
                        subtype=subtype,
                        matrix=parse_matrix16(pm["matrix"]) if pm.get("matrix") else comp_matrix,
                        config={k: v for k, v in pm.items()
                                if k not in ("name", "matrix", "subtype", "source_file",
                                             "source_object_id", "source_volume_id",
                                             "source_offset_x", "source_offset_y", "source_offset_z",
                                             "merged_group_id")},
                        mesh=_resolve_part_mesh(parts, child_part, child_id),
                        source_file=pm.get("source_file", ""),
                    )
                    obj.volumes.append(vol)
            elif parent_id in meshes:
                pm = parts_meta.get(parent_id, {})
                obj.volumes.append(Volume(id=parent_id, name=obj.name, mesh=meshes[parent_id],
                                          subtype=VOLUME_SUBTYPES.get(pm.get("subtype", "normal_part"), "normal"),
                                          matrix=parse_matrix16(pm["matrix"]) if pm.get("matrix") else None or [r[:] for r in IDENTITY]))
            by_parent[parent_id] = obj
            proj.objects.append(obj)
        idx = instance_counter.get(parent_id, 0)
        instance_counter[parent_id] = idx + 1
        obj.instances.append(item_matrix)

    # ---- plate assignment
    if proj.plates:
        for plate in proj.plates:
            for oid, inst in plate.instances:
                obj = by_parent.get(oid)
                if obj is not None and inst == 0:
                    obj.plate = plate.index + 1
    else:
        proj.plates = [Plate(index=0, name="", instances=[
            (o.id, i) for o in proj.objects for i in range(len(o.instances))
        ])]

    # ---- document metadata
    for meta in _findall(model_root, "metadata"):
        name = meta.get("name")
        if name:
            proj.metadata[name] = meta.text or ""

    return proj


def _read_mesh(mesh_el: ET.Element) -> Mesh:
    verts: List[Vec3] = []
    tris: List[Tuple[int, int, int]] = []
    colors: List[Optional[str]] = []
    v_el = _find(mesh_el, "vertices")
    if v_el is not None:
        for v in _findall(v_el, "vertex"):
            verts.append((float(v.get("x", 0)), float(v.get("y", 0)), float(v.get("z", 0))))
    t_el = _find(mesh_el, "triangles")
    if t_el is not None:
        for t in _findall(t_el, "triangle"):
            tris.append((int(t.get("v1", 0)), int(t.get("v2", 0)), int(t.get("v3", 0))))
            colors.append(t.get("paint_color"))
    return Mesh(verts, tris, colors)


# ------------------------------------------------------------------ 3mf writer
CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
 <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
 <Default Extension="model" ContentType="{model}"/>
 <Default Extension="png" ContentType="image/png"/>
 <Default Extension="config" ContentType="text/xml"/>
 <Default Extension="gcode" ContentType="text/x.gcode"/>
 <Default Extension="txt" ContentType="text/plain"/>
</Types>
""".format(model=CORETYPE_MODEL)

RELS = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>
"""


def _esc(text: str) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def write_3mf(proj: Project3MF, path: str, *, app_name: str = "Snapmaker_Orca-2.4.2",
              write_project_config: bool = True, write_thumbnails: bool = True) -> str:
    """Write ``proj`` as an Orca project 3MF. Returns the path."""
    # 1) assign ids: children first, then a parent object per model object
    next_id = 1
    child_ids: Dict[int, List[int]] = {}
    parent_ids: Dict[int, int] = {}
    for obj in proj.objects:
        ids = []
        for _ in obj.volumes:
            ids.append(next_id)
            next_id += 1
        child_ids[obj.id] = ids
        parent_ids[obj.id] = next_id
        next_id += 1

    model_parts: List[str] = []
    model_parts.append('<?xml version="1.0" encoding="UTF-8"?>\n')
    model_parts.append('<model unit="millimeter" xml:lang="en-US" '
                       'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n')
    model_parts.append(f' <metadata name="Application">{_esc(app_name)}</metadata>\n')
    model_parts.append(' <metadata name="Snapmaker_Orca:3mfVersion">1</metadata>\n')
    for name, value in (proj.metadata or {}).items():
        if name in ("Application", "Snapmaker_Orca:3mfVersion"):
            continue
        model_parts.append(f' <metadata name="{_esc(name)}">{_esc(value)}</metadata>\n')
    model_parts.append(' <resources>\n')

    for obj in proj.objects:
        for pid, vol in zip(child_ids[obj.id], obj.volumes):
            model_parts.append(f'  <object id="{pid}" type="model">\n   <mesh>\n    <vertices>\n')
            buf = []
            for x, y, z in vol.mesh.vertices:
                buf.append(f'     <vertex x="{_num(x)}" y="{_num(y)}" z="{_num(z)}"/>\n')
            model_parts.append("".join(buf))
            model_parts.append('    </vertices>\n    <triangles>\n')
            buf = []
            colors = vol.mesh.paint_colors
            for i, (a, b, c) in enumerate(vol.mesh.triangles):
                paint = colors[i] if i < len(colors) else None
                extra = f' paint_color="{_esc(paint)}"' if paint is not None else ""
                buf.append(f'     <triangle v1="{a}" v2="{b}" v3="{c}"{extra}/>\n')
            model_parts.append("".join(buf))
            model_parts.append('    </triangles>\n   </mesh>\n  </object>\n')
        model_parts.append(f'  <object id="{parent_ids[obj.id]}" type="model">\n   <components>\n')
        for pid, vol in zip(child_ids[obj.id], obj.volumes):
            model_parts.append(f'    <component objectid="{pid}" transform="{format_transform12(vol.matrix)}"/>\n')
        model_parts.append('   </components>\n  </object>\n')
    model_parts.append(' </resources>\n <build>\n')
    for obj in proj.objects:
        for inst in (obj.instances or [IDENTITY]):
            model_parts.append(f'  <item objectid="{parent_ids[obj.id]}" '
                               f'transform="{format_transform12(inst)}" printable="1"/>\n')
    model_parts.append(' </build>\n</model>\n')

    # 2) model_settings.config
    cfg = ['<?xml version="1.0" encoding="UTF-8"?>\n<config>\n']
    for obj in proj.objects:
        cfg.append(f' <object id="{parent_ids[obj.id]}">\n')
        cfg.append(f'  <metadata key="name" value="{_esc(obj.name)}"/>\n')
        for key, value in obj.config.items():
            cfg.append(f'  <metadata key="{_esc(key)}" value="{_esc(value)}"/>\n')
        for pid, vol in zip(child_ids[obj.id], obj.volumes):
            cfg.append(f'  <part id="{pid}" subtype="{SUBTYPE_TO_XML.get(vol.subtype, "normal_part")}">\n')
            cfg.append(f'   <metadata key="name" value="{_esc(vol.name)}"/>\n')
            cfg.append(f'   <metadata key="matrix" value="{format_matrix16(vol.matrix)}"/>\n')
            for key, value in vol.config.items():
                cfg.append(f'   <metadata key="{_esc(key)}" value="{_esc(value)}"/>\n')
            cfg.append('   <mesh_stat edges_fixed="0" degenerate_facets="0" facets_removed="0" '
                       'facets_reversed="0" backwards_edges="0"/>\n')
            cfg.append('  </part>\n')
        cfg.append(' </object>\n')

    plates = proj.plates or [Plate(index=0, instances=[(o.id, i) for o in proj.objects for i in range(len(o.instances))])]
    thumbnails: Dict[str, bytes] = {}
    if write_thumbnails:
        # Reuse the project's original previews byte-for-byte.  Our own renderer is
        # monochrome, so re-rendering a painted model would make it look single-colour
        # in the Orca plater even though all paint_color data survived.
        for name, blob in proj.thumbnails.items():
            if name.startswith("Metadata/") and name.lower().endswith(".png"):
                thumbnails[name] = blob

        from .render import render_top_view

        for plate in plates:
            n = plate.index + 1
            wanted = [pattern % n for pattern in
                      ("Metadata/plate_%d.png", "Metadata/plate_no_light_%d.png",
                       "Metadata/top_%d.png", "Metadata/pick_%d.png")]
            if all(name in thumbnails for name in wanted):
                continue
            meshes = []
            for oid, inst in plate.instances:
                obj = proj.object_by_id(oid)
                if obj is None:
                    continue
                meshes.append(obj.world_mesh(inst))
            if not meshes:
                meshes = [o.world_mesh(0) for o in proj.objects]
            png = render_top_view(meshes)
            for name in wanted:
                thumbnails.setdefault(name, png)

    ident = 1
    for plate in plates:
        n = plate.index + 1
        cfg.append(' <plate>\n')
        cfg.append(f'  <metadata key="plater_id" value="{n}"/>\n')
        cfg.append(f'  <metadata key="plater_name" value="{_esc(plate.name)}"/>\n')
        cfg.append('  <metadata key="locked" value="false"/>\n')
        if write_thumbnails:
            cfg.append(f'  <metadata key="thumbnail_file" value="Metadata/plate_{n}.png"/>\n')
            cfg.append(f'  <metadata key="thumbnail_no_light_file" value="Metadata/plate_no_light_{n}.png"/>\n')
            cfg.append(f'  <metadata key="top_file" value="Metadata/top_{n}.png"/>\n')
            cfg.append(f'  <metadata key="pick_file" value="Metadata/pick_{n}.png"/>\n')
        for key, value in plate.meta.items():
            if key in ("plater_id", "plater_name", "locked", "thumbnail_file",
                       "thumbnail_no_light_file", "top_file", "pick_file"):
                continue
            cfg.append(f'  <metadata key="{_esc(key)}" value="{_esc(value)}"/>\n')
        seen = set()
        for oid, inst in plate.instances:
            if oid not in parent_ids:
                continue
            key = (oid, inst)
            if key in seen:
                continue
            seen.add(key)
            cfg.append('  <model_instance>\n')
            cfg.append(f'   <metadata key="object_id" value="{parent_ids[oid]}"/>\n')
            cfg.append(f'   <metadata key="instance_id" value="{inst}"/>\n')
            cfg.append(f'   <metadata key="identify_id" value="{ident}"/>\n')
            cfg.append('  </model_instance>\n')
            ident += 1
        cfg.append(' </plate>\n')
    cfg.append('</config>\n')

    # 3) zip
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES)
        zf.writestr("_rels/.rels", RELS)
        zf.writestr("3D/3dmodel.model", "".join(model_parts))
        zf.writestr("Metadata/model_settings.config", "".join(cfg))
        if write_project_config and proj.project_settings:
            zf.writestr("Metadata/project_settings.config",
                        json.dumps(proj.project_settings, ensure_ascii=False, indent=1))
        for name, blob in thumbnails.items():
            zf.writestr(name, blob)
    return path


# ---------------------------------------------------------------- stl / obj io
def weld_mesh(mesh: Mesh, eps: float = 5) -> Mesh:
    """Merge coincident vertices (STL stores every triangle's corners separately).

    Without this, connectivity tests such as "how many shells" always report one shell
    per triangle.
    """
    seen: Dict[Tuple[float, float, float], int] = {}
    verts: List[Vec3] = []
    remap: List[int] = []
    for v in mesh.vertices:
        key = (round(v[0], eps), round(v[1], eps), round(v[2], eps))
        idx = seen.get(key)
        if idx is None:
            idx = len(verts)
            seen[key] = idx
            verts.append(v)
        remap.append(idx)
    tris, colors = [], []
    colors_in = mesh.paint_colors or [None] * len(mesh.triangles)
    for i, (a, b, c) in enumerate(mesh.triangles):
        if remap[a] == remap[b] or remap[b] == remap[c] or remap[a] == remap[c]:
            continue
        tris.append((remap[a], remap[b], remap[c]))
        colors.append(colors_in[i] if i < len(colors_in) else None)
    return Mesh(verts, tris, colors)


def read_stl(path: str) -> List[Mesh]:
    """Read a binary or ASCII STL into a list of meshes (one per connected blob is
    *not* attempted here -- the whole file becomes one mesh)."""
    with open(path, "rb") as fh:
        head = fh.read(84)
        fh.seek(0)
        data = fh.read()
    if len(data) < 84:
        raise ValueError(f"{path}: STL 文件过短")
    if data[:5].lower() == b"solid" and b"facet" in data[:2048]:
        return [weld_mesh(_read_ascii_stl(data))]
    n = int.from_bytes(head[80:84], "little")
    if 84 + n * 50 > len(data) + 1:
        return [_read_ascii_stl(data)]
    verts: List[Vec3] = []
    tris: List[Tuple[int, int, int]] = []
    off = 84
    for _ in range(n):
        # normal(3f) + 3 vertices(9f) + attr(2B)
        vals = [0.0] * 3 + [0.0] * 9
        chunk = data[off + 12 : off + 48]
        f = [float(x) for x in _unpack_floats(chunk)]
        verts.append((f[0], f[1], f[2]))
        verts.append((f[3], f[4], f[5]))
        verts.append((f[6], f[7], f[8]))
        base = len(verts) - 3
        tris.append((base, base + 1, base + 2))
        off += 50
    return [weld_mesh(Mesh(verts, tris))]


def _unpack_floats(chunk: bytes) -> Tuple[float, ...]:
    import struct

    return struct.unpack("<9f", chunk)


def _read_ascii_stl(data: bytes) -> Mesh:
    verts: List[Vec3] = []
    tris: List[Tuple[int, int, int]] = []
    cur: List[int] = []
    for line in data.decode("utf-8", "replace").splitlines():
        s = line.strip()
        if s.startswith("vertex"):
            parts = s.split()
            verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
            cur.append(len(verts) - 1)
            if len(cur) == 3:
                tris.append((cur[0], cur[1], cur[2]))
                cur = []
    return Mesh(verts, tris)


def read_obj(path: str) -> List[Mesh]:
    verts: List[Vec3] = []
    tris: List[Tuple[int, int, int]] = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if line.startswith("v "):
                p = line.split()
                verts.append((float(p[1]), float(p[2]), float(p[3])))
            elif line.startswith("f "):
                idx = []
                for tok in line.split()[1:]:
                    i = int(tok.split("/")[0])
                    idx.append(i - 1 if i > 0 else len(verts) + i)
                for k in range(1, len(idx) - 1):
                    tris.append((idx[0], idx[k], idx[k + 1]))
    return [Mesh(verts, tris)]


def project_from_meshes(meshes: List[Mesh], names: Optional[List[str]] = None,
                        bed: Tuple[float, float] = (270.0, 270.0)) -> Project3MF:
    """Wrap loose meshes into a project, centred on the bed with z=0 on the plate."""
    proj = Project3MF()
    lo = [math.inf] * 3
    hi = [-math.inf] * 3
    for m in meshes:
        mn, mx = m.bbox()
        for i in range(3):
            lo[i] = min(lo[i], mn[i])
            hi[i] = max(hi[i], mx[i])
    dx = bed[0] / 2.0 - (lo[0] + hi[0]) / 2.0
    dy = bed[1] / 2.0 - (lo[1] + hi[1]) / 2.0
    for i, m in enumerate(meshes):
        name = (names[i] if names and i < len(names) else
                ("part" if len(meshes) == 1 else f"part_{i + 1}"))
        vol = Volume(id=i + 1, name=name, mesh=m, matrix=[r[:] for r in IDENTITY])
        proj.objects.append(ModelObject(id=i + 1, name=name, volumes=[vol],
                                        instances=[translation(dx, dy, -lo[2])]))
    proj.plates = [Plate(index=0, instances=[(o.id, 0) for o in proj.objects])]
    return proj


def load_model(path: str) -> Project3MF:
    """Load .3mf / .stl / .obj into a Project3MF (geometry only for the latter two)."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".3mf":
        return read_3mf(path)
    if ext in (".step", ".stp"):
        raise ValueError(
            "本构建的 Snapmaker Orca 命令行不支持 STEP 输入（只认 stl/obj/amf/3mf）。"
            "请先在 Orca 里打开 STEP 并『另存为 3MF』，再把那个 3MF 交给本工具。")
    if ext == ".stl":
        meshes = read_stl(path)
    elif ext == ".obj":
        meshes = read_obj(path)
    else:
        raise ValueError(f"不支持的输入格式: {ext}（支持 .3mf / .stl / .obj；STEP 需先另存为 3MF）")

    base = os.path.splitext(os.path.basename(path))[0]
    names = [base] if len(meshes) == 1 else [f"part_{i + 1}" for i in range(len(meshes))]
    proj = project_from_meshes(meshes, names)
    proj.source_path = path
    return proj
