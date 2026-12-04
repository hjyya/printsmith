"""One call that does the whole job: analyse -> decide -> write 3MF -> verify.

Both the command line and the MCP server go through here, so an agent and a human get
exactly the same behaviour.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from . import builder, overrides as ov_mod, planner, report, threemf, verify
from .analyze import ObjectAnalysis, analyze_project
from .schema import ParamSchema
from .profiles import PresetLibrary


@dataclass
class PipelineResult:
    ok: bool
    source: str = ""
    output: str = ""
    report_md: str = ""
    plan_json: str = ""
    base_note: str = ""
    analyses: List[ObjectAnalysis] = field(default_factory=list)
    plan: Optional[planner.Plan] = None
    slice_result: Optional[verify.SliceResult] = None
    config_problems: List[Any] = field(default_factory=list)
    messages: List[str] = field(default_factory=list)
    error: str = ""
    overrides: Dict[str, Any] = field(default_factory=dict)

    def summary(self, verbose: bool = True) -> Dict[str, Any]:
        stats = (self.slice_result.stats if self.slice_result and self.slice_result.ok else {}) or {}
        payload: Dict[str, Any] = {
            "ok": self.ok,
            "source": self.source,
            "output": self.output,
            "report_md": self.report_md,
            "plan_json": self.plan_json,
            "base": self.base_note,
            "objects": [
                {
                    "name": a.name,
                    "size_mm": [round(v, 2) for v in a.size],
                    "volume_cm3": round(a.volume / 1000.0, 2),
                    "bed_contact_mm2": round(a.bed_contact_area, 1),
                    "overhang_critical_mm2": round(a.overhang_area_critical, 1),
                    "tipping_angle_deg": round(a.tipping_angle_deg, 1),
                    "min_wall_mm": round(a.min_wall_proxy, 2),
                }
                for a in self.analyses
            ],
            "settings": (self.plan.print_settings if self.plan else {}),
            "object_settings": (self.plan.object_settings if self.plan else {}),
            "warnings": (self.plan.warnings if self.plan else []) + self.messages,
            "overrides": self.overrides,
            "slice": None,
        }
        if verbose and self.plan:
            payload["decisions"] = [d.as_dict() for d in self.plan.decisions]
        if self.slice_result is not None:
            payload["slice"] = {
                "ok": self.slice_result.ok,
                "stats": stats,
                "gcode": self.slice_result.gcode_path,
                "seconds": round(self.slice_result.seconds, 2),
                "error": self.slice_result.error,
                "config_mismatches": [
                    {"key": k, "expected": e, "actual": a} for k, e, a in self.config_problems
                ],
            }
        if self.error:
            payload["error"] = self.error
        return payload


def run(
    source: str,
    output: Optional[str] = None,
    *,
    material: Optional[str] = None,
    mode: str = "balanced",
    machine: Optional[str] = None,
    process: Optional[str] = None,
    filaments: Optional[List[str]] = None,
    do_slice: bool = True,
    out_dir: Optional[str] = None,
    verbose: bool = True,
    canonicalize: bool = True,
    overrides: Optional[Dict[str, Any]] = None,
) -> PipelineResult:
    schema = ParamSchema()
    library = PresetLibrary()
    source = os.path.abspath(source)
    base_name = os.path.splitext(os.path.basename(source))[0]
    output = os.path.abspath(output or os.path.join(
        os.path.dirname(source), f"{base_name}_printsmith", f"{base_name}_tuned.3mf"))
    out_dir = os.path.abspath(out_dir or os.path.dirname(output))
    os.makedirs(out_dir, exist_ok=True)

    res = PipelineResult(ok=False, source=source, output=output)
    try:
        proj = threemf.load_model(source)
    except Exception as exc:
        res.error = f"读取模型失败：{exc}"
        return res

    if not proj.objects or not any(o.volumes for o in proj.objects):
        res.error = "文件里没有可切的网格"
        return res

    mach = machine or builder.DEFAULT_MACHINE
    proc = process or builder.DEFAULT_PROCESS
    proc = _pick_process(library, proc, mach)

    base, fil_names, note = builder.resolve_base(proj, library, machine=mach, process=proc,
                                                 filaments=filaments or [builder.DEFAULT_FILAMENT])
    res.base_note = note
    fil_types = [str(t) for t in (base.get("filament_type") or ["PLA"])]

    parsed = ov_mod.parse(overrides, schema, base=base,
                          object_names=[o.name for o in proj.objects])
    if parsed.errors:
        res.error = ("手动指定的参数没通过校验，已停止（不做静默忽略）：\n- "
                     + "\n- ".join(parsed.errors))
        return res
    if parsed.count:
        # Let the decisions see the intent: a caller who asks for 0.28mm layers should not
        # get overhang analysis and speed tuning computed for 0.2mm.
        base.update(parsed.project)
        res.overrides = dict(parsed.project)
        for name, kv in parsed.per_object.items():
            res.overrides.update({f"{name}.{k}": v for k, v in kv.items()})
        res.messages.append(f"已应用 {parsed.count} 项你指定要改的参数")
        res.messages.extend(parsed.warnings)

    analyses = analyze_project(proj, layer_h=_first_float(base.get("layer_height"), 0.2))
    res.analyses = analyses

    bed = _bed_size(base)
    res.messages += builder.arrange_objects(proj, (bed[0], bed[1]))
    res.messages += builder.ensure_on_bed(proj, (bed[0], bed[1]))

    plan = planner.make_plan(analyses, base, schema, material=material, mode=mode,
                             filament_types=fil_types, build_volume=(bed[0], bed[1], bed[2]))
    if parsed.count:
        ov_mod.apply_to_plan(parsed, plan, schema)
    res.plan = plan

    builder.assemble(proj, plan, schema, library, machine=mach, process=proc, filaments=fil_names)
    threemf.write_3mf(proj, output)
    res.ok = True

    if canonicalize:
        if verify.canonicalize_3mf(output, os.path.join(out_dir, "_canon")):
            res.messages.append("已用 Orca 自身重新保存一遍，补全了它内部写入的配置键")
        else:
            res.messages.append("Orca 规范化保存未成功，保留 printsmith 直接写出的工程（同样可切片）")

    problems: List[Any] = []
    if do_slice:
        sl = verify.slice_project(output, os.path.join(out_dir, "slice"))
        res.slice_result = sl
        if sl.ok:
            problems = verify.compare_config(sl.config, plan.print_settings, schema)
            res.config_problems = problems
            if problems:
                res.messages.append(f"{len(problems)} 项参数未按预期生效，见报告")
        else:
            res.messages.append(f"切片验证失败：{sl.error.splitlines()[0] if sl.error else '未知错误'}")

    paths = report.write_reports(
        out_dir, plan, analyses, source=source, output=output,
        slice_result=res.slice_result, config_problems=res.config_problems, base_note=note,
        extra={"python": "printsmith", "filaments": fil_names},
    )
    res.report_md = paths["markdown"]
    res.plan_json = paths["json"]
    return res


def analyze_only(source: str, *, material: Optional[str] = None,
                 machine: Optional[str] = None, process: Optional[str] = None,
                 filaments: Optional[List[str]] = None) -> PipelineResult:
    """体检而不产出文件。"""
    schema = ParamSchema()  # noqa: F841  (kept for symmetry / future checks)
    library = PresetLibrary()
    res = PipelineResult(ok=False, source=os.path.abspath(source))
    proj = threemf.load_model(res.source)
    mach = machine or builder.DEFAULT_MACHINE
    proc = process or builder.DEFAULT_PROCESS
    base, fil_names, note = builder.resolve_base(proj, library, machine=mach, process=proc,
                                                 filaments=filaments or [builder.DEFAULT_FILAMENT])
    res.base_note = note
    fil_types = [str(t) for t in (base.get("filament_type") or ["PLA"])]
    res.analyses = analyze_project(proj, layer_h=_first_float(base.get("layer_height"), 0.2))
    bed = _bed_size(base)
    plan = planner.make_plan(res.analyses, base, ParamSchema(), material=material,
                             filament_types=fil_types, build_volume=(bed[0], bed[1], bed[2]))
    res.plan = plan
    res.ok = True
    return res


def _pick_process(library: PresetLibrary, wanted: str, machine: str) -> str:
    if wanted in library._index["process"]:
        return wanted
    if "U1" in machine:
        nozzle = "0.4"
        for cand in (f"0.20mm Standard @Snapmaker U1 ({nozzle} nozzle)",
                     f"0.16mm Standard @Snapmaker U1 ({nozzle} nozzle)"):
            if cand in library._index["process"]:
                return cand
    return wanted


def _bed_size(base: Dict[str, Any]):
    area = base.get("printable_area")
    width = depth = 270.0
    if isinstance(area, list) and len(area) >= 3:
        try:
            pts = []
            for p in area:
                x, _, y = str(p).partition("x")
                pts.append((float(x), float(y)))
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            width = max(xs) - min(xs)
            depth = max(ys) - min(ys)
        except ValueError:
            pass
    height = _first_float(base.get("printable_height"), 270.0)
    return width, depth, height


def _first_float(value: Any, default: float) -> float:
    try:
        if isinstance(value, (list, tuple)):
            value = value[0] if value else default
        return float(str(value).strip().rstrip("%"))
    except (TypeError, ValueError):
        return default
