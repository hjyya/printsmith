"""Assemble a finished project: geometry + plan + Orca presets -> .3mf

The output is meant to be opened (or sliced from the CLI) with zero manual edits:
the flattened project configuration travels inside the file, per-object overrides are
written into ``model_settings.config``, and plate metadata matches the machine.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from . import threemf
from .analyze import ObjectAnalysis
from .planner import Plan
from .profiles import PresetLibrary, build_base_config
from .schema import ParamSchema, strip_meta


DEFAULT_MACHINE = "Snapmaker U1 (0.4 nozzle)"
DEFAULT_PROCESS = "0.20mm Standard @Snapmaker U1 (0.4 nozzle)"
DEFAULT_FILAMENT = "Generic PLA @U1 0.4 nozzle"

# Settings that belong to the machine, not to the part.  A community 3MF built for
# another printer carries its own bed size, nozzle, start/end gcode and accelerations;
# copying those onto a U1 yields a project that *claims* to be a U1 while emitting
# another machine's motion -- it fails, or worse, half-works.
_MACHINE_PREFIXES = ("machine_", "printer_", "extruder_", "auxiliary_fan",
                     "thumbnails_", "printhost_", "host_", "bed_")
_MACHINE_KEYS = {
    "printable_area", "printable_height", "bed_shape", "bed_exclude_area",
    "bed_custom_texture", "bed_custom_model",
    "nozzle_diameter", "nozzle_type", "nozzle_volume", "nozzle_hrc",
    "gcode_flavor", "use_relative_e_distances", "single_extruder_multi_material",
    "physical_extruder_map", "change_filament_gcode", "layer_change_gcode",
    "time_lapse_gcode", "start_gcode", "end_gcode", "before_layer_change_gcode",
}


def _norm_setting(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return ",".join(str(v).strip() for v in value)
    return str(value).strip()


def same_machine(base: Dict[str, Any], project_settings: Dict[str, Any]) -> bool:
    """Does the imported project describe the same machine we are targeting?

    Bed size and nozzle diameter are the two that decide whether a toolpath is even
    physically valid, so they are what we compare.  Everything else (speeds, infill,
    temperatures) is the user's business and is preserved.
    """
    for key in ("printable_area", "bed_shape", "nozzle_diameter"):
        imported = project_settings.get(key)
        target = base.get(key)
        if imported is None or target is None:
            continue
        if _norm_setting(imported) != _norm_setting(target):
            return False
    return True


def is_machine_owned(key: str) -> bool:
    return key in _MACHINE_KEYS or key.startswith(_MACHINE_PREFIXES)


def build_project_settings(
    base: Dict[str, Any],
    plan: Plan,
    schema: ParamSchema,
    *,
    machine_name: str = DEFAULT_MACHINE,
    process_name: str = DEFAULT_PROCESS,
    filament_names: Optional[List[str]] = None,
    extruders: int = 4,
) -> Dict[str, Any]:
    """Flatten the base preset config, apply the plan, and add the bookkeeping keys
    Orca's CLI dereferences while loading a project."""
    settings: Dict[str, Any] = {}
    for key, value in strip_meta(base).items():
        try:
            settings[key] = schema.to_json_value(key, value)
        except Exception:
            # Unknown-but-shipped keys (printer only) are passed through untouched.
            settings[key] = value if isinstance(value, list) else str(value)

    for key, value in plan.print_settings.items():
        try:
            settings[key] = schema.to_json_value(key, value)
        except Exception as exc:  # pragma: no cover - guarded earlier by validate()
            plan.warnings.append(f"参数 {key} 序列化失败：{exc}")

    # Bookkeeping: Orca reads these while loading and dereferences them unguarded.
    settings["printer_settings_id"] = machine_name
    settings["print_settings_id"] = process_name
    fil = list(filament_names or [settings.get("filament_type", ["PLA"])[0]])
    settings["filament_settings_id"] = fil
    settings["printer_model"] = settings.get("printer_model") or "Snapmaker U1"
    settings["printer_variant"] = settings.get("printer_variant") or "0.4"
    settings.setdefault("from", "project")

    # per-filament arrays must match the filament count, everything else is machine-sized
    fil_count = max(1, len(fil))
    for key, value in list(settings.items()):
        if key in ("filament_settings_id", "nozzle_diameter") or not isinstance(value, list):
            continue
        if key in _MACHINE_ARRAY_KEYS:
            continue
        if len(value) > fil_count and _looks_per_filament(key):
            settings[key] = value[:fil_count]

    settings["version"] = settings.get("version") or "2.4.2"
    settings["name"] = "project_settings"
    settings["from"] = "project"
    return settings


_MACHINE_ARRAY_KEYS = {
    "nozzle_diameter", "extruder_offset", "extruder_colour", "min_layer_height",
    "max_layer_height", "retraction_length", "machine_max_acceleration_x",
    "machine_max_acceleration_y", "machine_max_acceleration_z", "machine_max_acceleration_e",
    "machine_max_feedrate_x", "machine_max_feedrate_y", "machine_max_feedrate_z",
    "machine_max_feedrate_e", "machine_max_jerk_x", "machine_max_jerk_y",
    "machine_max_jerk_z", "machine_max_jerk_e", "printable_area", "bed_exclude_area",
    "thumbnails", "deretraction_speed", "retract_before_wipe", "retract_restart_extra",
    "retract_length_toolchange", "retract_restart_extra_toolchange", "retract_lift_above",
    "retract_lift_below", "long_retractions_when_cut", "retraction_distances_when_cut",
    "wipe_distance", "travel_slope", "z_hop_types", "retract_lift_enforce",
    "filament_map", "flush_volumes_matrix",
}


def _looks_per_filament(key: str) -> bool:
    return (key.startswith("filament_") or key.startswith("nozzle_temperature")
            or key.startswith("hot_plate_temp") or key.startswith("textured_plate_temp")
            or key.startswith("cool_plate_temp") or key.startswith("eng_plate_temp")
            or key in ("pressure_advance", "supertack_plate_temp", "chamber_temperatures"))


def apply_object_settings(proj: "threemf.Project3MF", plan: Plan,
                          schema: ParamSchema) -> None:
    for obj in proj.objects:
        overrides = plan.object_settings.get(obj.name) or plan.object_settings.get(f"{obj.name}#1")
        if not overrides:
            continue
        for key, value in overrides.items():
            try:
                obj.config[key] = schema.to_metadata_string(key, value)
            except Exception as exc:
                plan.warnings.append(f"{obj.name}: 逐对象参数 {key} 写入失败（{exc}）")


def arrange_objects(proj: "threemf.Project3MF", bed: Tuple[float, float] = (270.0, 270.0),
                    spacing: float = 6.0) -> List[str]:
    """Shelf-pack the plate when objects overlap or stick out. Returns human notes."""
    boxes = []
    for obj in proj.objects:
        mn = [1e9, 1e9, 1e9]
        mx = [-1e9, -1e9, -1e9]
        for m in (obj.instances or [threemf.IDENTITY]):
            bmn, bmx = _instance_bbox(obj, m)
            for i in range(3):
                mn[i] = min(mn[i], bmn[i])
                mx[i] = max(mx[i], bmx[i])
        boxes.append((obj, mn, mx))

    def overlaps(a, b) -> bool:
        return not (a[2][0] + 0.01 < b[1][0] or b[2][0] + 0.01 < a[1][0]
                    or a[2][1] + 0.01 < b[1][1] or b[2][1] + 0.01 < a[1][1])

    out_of_bed = any(b[1][0] < 0 or b[1][1] < 0 or b[2][0] > bed[0] or b[2][1] > bed[1]
                     for b in boxes)
    clashing = any(overlaps(boxes[i], boxes[j])
                   for i in range(len(boxes)) for j in range(i + 1, len(boxes)))
    if not out_of_bed and not clashing:
        return []

    boxes.sort(key=lambda b: -(b[2][1] - b[1][1]))
    x = y = 2.0
    row_h = 0.0
    notes = ["检测到对象重叠或超出热床，已按 6mm 间距重新排布"]
    for obj, mn, mx in boxes:
        w = mx[0] - mn[0]
        d = mx[1] - mn[1]
        if x + w > bed[0] - 2.0:
            x = 2.0
            y += row_h + spacing
            row_h = 0.0
        dx = x - mn[0]
        dy = y - mn[1]
        obj.instances = [threemf.mat_mul(threemf.translation(dx, dy, 0.0), m)
                         for m in (obj.instances or [threemf.IDENTITY])]
        x += w + spacing
        row_h = max(row_h, d)
    return notes


def _instance_bbox(obj: "threemf.ModelObject", matrix) -> Tuple[Tuple[float, float, float], Tuple[float, float, float]]:
    mn = [1e9, 1e9, 1e9]
    mx = [-1e9, -1e9, -1e9]
    for vol in obj.volumes:
        if vol.subtype in ("negative", "modifier"):
            continue
        bmn, bmx = vol.mesh.transformed(threemf.mat_mul(matrix, vol.matrix)).bbox()
        for i in range(3):
            mn[i] = min(mn[i], bmn[i])
            mx[i] = max(mx[i], bmx[i])
    if mn[0] == 1e9:
        return ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    return (tuple(mn), tuple(mx))


def ensure_on_bed(proj: "threemf.Project3MF", bed: Tuple[float, float] = (270.0, 270.0),
                  margin: float = 2.0) -> List[str]:
    """Shift the whole plate if objects fall outside the printable area or below z=0."""
    messages: List[str] = []
    lo, hi = proj.bbox()
    dx = dy = dz = 0.0
    if lo[0] < margin:
        dx = margin - lo[0]
    elif hi[0] > bed[0] - margin:
        dx = (bed[0] - margin) - hi[0]
    if lo[1] < margin:
        dy = margin - lo[1]
    elif hi[1] > bed[1] - margin:
        dy = (bed[1] - margin) - hi[1]
    if lo[2] < 0:
        dz = -lo[2]
    if abs(dz) > 1e-6:
        messages.append(f"模型最低点在 z={lo[2]:.2f}mm，已整体上移到热床面")
    if abs(dx) > 1e-6 or abs(dy) > 1e-6:
        messages.append(f"模型超出可打印范围，已整体平移 ({dx:+.1f}, {dy:+.1f})mm")
    if abs(dx) > 1e-6 or abs(dy) > 1e-6 or abs(dz) > 1e-6:
        shift = threemf.translation(dx, dy, dz)
        for obj in proj.objects:
            obj.instances = [threemf.mat_mul(shift, m) for m in (obj.instances or [threemf.IDENTITY])]
    return messages


def resolve_base(
    proj: "threemf.Project3MF",
    library: PresetLibrary,
    *,
    machine: str = DEFAULT_MACHINE,
    process: str = DEFAULT_PROCESS,
    filaments: Optional[List[str]] = None,
) -> Tuple[Dict[str, Any], List[str], str]:
    """Pick the base configuration: the project's own settings when it has any, else presets.

    Returns ``(base_config, filament_preset_names, human_note)``.
    """
    ps = proj.project_settings or {}
    given = list(filaments or [DEFAULT_FILAMENT])

    # A 3MF that already carries filaments keeps them (multi-colour projects survive).
    proj_fil = [str(f) for f in (ps.get("filament_settings_id") or []) if str(f).strip()]
    proj_types = [str(t) for t in (ps.get("filament_type") or []) if str(t).strip()]
    if proj_fil and all(library.has(n) and n in library._index["filament"] for n in proj_fil):
        given = proj_fil

    base = build_base_config(library, machine, process, given)
    if len(given) == 1:
        note = f"{machine} + {process} + {given[0]}（解析内置预设）"
    else:
        note = f"{machine} + {process} + {len(given)} 种耗材（解析内置预设）"

    if ps:
        overlay = strip_meta(ps)
        if same_machine(base, ps):
            # Half-edited project for this very printer: keep the user's work, only
            # override what the plan decides.
            base.update(overlay)
            note = f"沿用 3MF 内已保存的打印配置（{ps.get('printer_settings_id') or machine}），只覆盖策略涉及的参数"
        else:
            foreign = ps.get("printer_settings_id") or "未知机台"
            # Speeds/accelerations are as machine-specific as the bed: a preset tuned for
            # a 500 mm/s printer does not survive on a U1.  Keep only the material hint.
            kept_type = overlay.get("filament_type") or proj_types
            if kept_type:
                base["filament_type"] = kept_type
            note = (f"检测到原工程来自「{foreign}」，热床尺寸/喷嘴与本机不一致："
                    f"已按 {machine} 重算全部机台与工艺参数，只保留材料类型")

    if proj_types:
        base["filament_type"] = proj_types
    return base, given, note


def assemble(
    proj: "threemf.Project3MF",
    plan: Plan,
    schema: ParamSchema,
    library: Optional[PresetLibrary] = None,
    *,
    machine: str = DEFAULT_MACHINE,
    process: str = DEFAULT_PROCESS,
    filaments: Optional[List[str]] = None,
    bed_type: Optional[str] = None,
) -> "threemf.Project3MF":
    """Apply the plan to ``proj`` in place and return it with project settings filled."""
    library = library or PresetLibrary()
    base, filaments, _note = resolve_base(proj, library, machine=machine, process=process,
                                          filaments=filaments)

    settings = build_project_settings(base, plan, schema, machine_name=machine,
                                      process_name=process, filament_names=filaments)
    settings["different_settings_to_system"] = system_diff(
        settings, library, schema, machine=machine, process=process, filaments=filaments)
    proj.project_settings = settings

    apply_object_settings(proj, plan, schema)

    for plate in proj.plates:
        plate.meta.setdefault("bed_type", bed_type or base.get("curr_bed_type", "Textured PEI Plate"))
        plate.meta.setdefault("print_sequence", base.get("print_sequence", "by layer"))
        plate.meta.setdefault("filament_map_mode", "Auto For Flush")

    proj.metadata.setdefault("Application", "Snapmaker_Orca-2.4.2")
    proj.metadata.setdefault("Snapmaker_Orca:3mfVersion", "1")
    return proj


_DIFF_IGNORE = {"version", "name", "from", "different_settings_to_system", "inherits_group"}


def system_diff(
    settings: Dict[str, Any],
    library: PresetLibrary,
    schema: ParamSchema,
    *,
    machine: str,
    process: str,
    filaments: List[str],
) -> List[str]:
    """Build Orca's ``different_settings_to_system`` for ``settings``.

    The GUI does not load a project's flattened config as-is: it matches
    ``print_settings_id`` / ``filament_settings_id`` / ``printer_settings_id`` to the
    system presets of the same name and keeps only the keys this list names as
    modified.  With the list empty or missing, every tuned value silently reverts to
    the stock preset on open (e.g. supports switch back off).  The CLI slicer reads
    the flattened config directly, which is why a headless test slice cannot see this.

    Layout (as Orca writes it): ``[process, filament_0 .. filament_n-1, printer]``,
    each entry a ``;``-joined, sorted key list.
    """
    stub = type("_EmptyPlan", (), {})()
    stub.print_settings, stub.warnings = {}, []
    stock_base = build_base_config(library, machine, process, filaments)
    stock = build_project_settings(stock_base, stub, schema, machine_name=machine,
                                   process_name=process, filament_names=filaments)

    proc_keys = set(library.config(process))
    mach_keys = set(library.config(machine))
    fil_keys: set = set()
    for name in filaments:
        fil_keys |= set(library.config(name))

    proc_diff: set = set()
    mach_diff: set = set()
    fil_diff: List[set] = [set() for _ in filaments]

    for key, value in settings.items():
        if key in _DIFF_IGNORE or key.endswith("_settings_id"):
            continue
        ref = stock.get(key)
        if key in fil_keys:
            vals = value if isinstance(value, list) else [value]
            refs = ref if isinstance(ref, list) else [ref]
            for i in range(len(filaments)):
                v = vals[i] if i < len(vals) else vals[0] if vals else None
                r = refs[i] if i < len(refs) else refs[0] if refs else None
                if r is None or _norm_setting(v) != _norm_setting(r):
                    fil_diff[i].add(key)
            continue
        if ref is not None and _norm_setting(value) == _norm_setting(ref):
            continue
        if key in proc_keys:
            proc_diff.add(key)
        elif key in mach_keys or is_machine_owned(key):
            mach_diff.add(key)
        else:
            proc_diff.add(key)

    join = lambda keys: ";".join(sorted(keys))
    return [join(proc_diff)] + [join(d) for d in fil_diff] + [join(mach_diff)]


def default_bed_type(base: Dict[str, Any]) -> str:
    v = base.get("curr_bed_type")
    if isinstance(v, list):
        v = v[0] if v else None
    return str(v or "Textured PEI Plate")
