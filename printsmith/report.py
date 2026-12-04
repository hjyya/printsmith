"""Human- and agent-readable reports.

Two artefacts come out of every run:

* ``plan.json`` -- machine readable: every decision with key, value, scope, reason.
* ``report.md`` -- written for a person: what the model looks like, why each knob moved,
  what to watch out for, and the verification result of the actual slice.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

from .analyze import ObjectAnalysis
from .planner import Plan
from .schema import truthy

_SECTIONS = [
    ("支撑", ("support", "tree_support")),
    ("附着与稳定", ("brim", "raft", "elefant_foot", "z_hop")),
    ("强度", ("wall_loops", "shell", "infill", "shell_thickness", "only_one_wall")),
    ("顶/底面", ("surface_pattern", "internal_solid_infill", "ironing", "surface_density")),
    ("速度与冷却", ("speed", "acceleration", "cooling", "slow_down", "overhang_", "bridge_")),
    ("层高与细节", ("layer_height", "seam", "ironing", "elephant")),
    ("多色与效率", ("prime_tower", "flush")),
]


def _section_of(key: str) -> str:
    for title, prefixes in _SECTIONS:
        if any(p in key for p in prefixes):
            return title
    return "其他"


def render_markdown(
    plan: Plan,
    analyses: List[ObjectAnalysis],
    *,
    source: str = "",
    output: str = "",
    slice_result: Any = None,
    config_problems: Optional[List[Any]] = None,
    base_note: str = "",
) -> str:
    stats = getattr(slice_result, "stats", {}) or {}
    ok = bool(getattr(slice_result, "ok", False))

    lines: List[str] = []
    lines.append(f"# 打印方案 · {os.path.basename(source) or 'model'}")
    lines.append("")
    if output:
        lines.append(f"- 输出文件：`{output}`（已内嵌完整打印配置，用 Snapmaker Orca 打开即可切片打印）")
    lines.append(f"- 材料：**{plan.material}**　策略：**{plan.mode}**")
    if base_note:
        lines.append(f"- 基线配置：{base_note}")
    if ok:
        g = stats.get("filament_g")
        t = stats.get("print_time")
        lines.append(f"- 试切片验证：**通过**　预计耗材 **{g:.2f} g**　预计时间 **{t}**"
                     if g else "- 试切片验证：**通过**")
        if config_problems is not None:
            lines.append(f"- 参数落地校验：{len(plan.print_settings)} 项中 "
                         f"**{len(config_problems)} 项不一致**" if config_problems
                         else f"- 参数落地校验：{len(plan.print_settings)} 项全部生效，切片器没有静默忽略任何设置")
    elif slice_result is not None:
        lines.append(f"- 试切片验证：**未执行/失败**　{getattr(slice_result, 'error', '')}")
    lines.append("")

    # ---------------------------------------------------------------- geometry
    lines.append("## 一、模型体检")
    lines.append("")
    lines.append("| 对象 | 尺寸 (mm) | 体积 (cm³) | 贴床面积 (mm²) | 悬空朝下面积 (mm²) | 倾倒角 | 最薄处 (mm) |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for a in analyses:
        lines.append(
            f"| {a.name} | {a.size[0]:.1f} × {a.size[1]:.1f} × {a.size[2]:.1f} | "
            f"{a.volume / 1000:.1f} | {a.bed_contact_area:.0f} | {a.overhang_area_critical:.0f} | "
            f"{a.tipping_angle_deg:.0f}° | {a.min_wall_proxy:.1f} |")
    lines.append("")
    lines.append("判读方式：**悬空朝下面积**统计的是“朝下、而且正下方确实没有材料”的表面积，"
                 "已经扣掉被自身结构托住的部分，所以它比单纯按 45° 法向统计更接近真实支撑需求；"
                 "**倾倒角**是绕底面最不利边把件推倒所需的倾角，越小越容易被喷嘴带倒。")
    lines.append("")

    # ---------------------------------------------------------------- summary answer
    lines.append("## 二、结论：要不要加支撑、怎么加")
    lines.append("")
    total_crit = sum(a.overhang_area_critical for a in analyses)
    if truthy(plan.print_settings.get("enable_support")):
        stype = plan.print_settings.get("support_type", "")
        kind = "树状（有机）支撑" if str(stype).startswith("tree") else "普通支撑"
        lines.append(f"- **要加**，用{kind}。全盘需要托住的悬空面积约 {total_crit:.0f} mm²。")
        lines.append(f"- 判定角度 {plan.print_settings.get('support_threshold_angle', 45)}°，"
                     "超过这个角度的斜面靠自身桥接就能成型，不再浪费支撑料。")
        lines.append(f"- 顶面留 **{plan.print_settings.get('support_top_z_distance', 0.2)} mm** 间隙 + "
                     f"{plan.print_settings.get('support_interface_top_layers', 2)} 层直线接口："
                     "既能托住平面，又能用手掰断、几乎不留毛刺。")
        lines.append(f"- 支撑主体间距 {plan.print_settings.get('support_base_pattern_spacing', 3.0)} mm："
                     "稀疏到足以省料和好拆，又不至于塌。")
        if plan.print_settings.get("support_interface_filament"):
            lines.append("- 检测到可溶支撑材料，接口层已切到该耗材，拆完表面接近原生。")
    else:
        lines.append(f"- **不用加**。全盘真正需要托住的悬空面积只有 {total_crit:.0f} mm²，"
                     "低于 25 mm² 的经验阈值，开支撑只会浪费料并牺牲底面质量。")
    lines.append("")

    lines.append("## 三、怎么稳、怎么好拆")
    lines.append("")
    for a in analyses:
        bits = []
        if a.tipping_angle_deg < 25:
            bits.append(f"倾倒角仅 {a.tipping_angle_deg:.0f}°，"
                        f"已把 brim 加宽到 {plan.object_settings.get(a.name, {}).get('brim_width', plan.print_settings.get('brim_width'))} mm")
        if a.bed_contact_area < 150:
            bits.append(f"贴床面积仅 {a.bed_contact_area:.0f} mm²，靠 brim 扩大抓地")
        if a.aspect_ratio > 3.5:
            bits.append(f"高径比 {a.aspect_ratio:.1f}，已降空驶速度并加 Z 抬升，减少被带倒")
        if a.bridge_count:
            bits.append(f"{a.bridge_count} 处桥接，桥接段不需要支撑")
        lines.append(f"- **{a.name}**：" + ("；".join(bits) if bits else "姿态稳定，按常规 brim 即可"))
    lines.append(f"- brim 与模型之间留 {plan.print_settings.get('brim_object_gap', 0.1)} mm 缝隙，"
                 "既连得住又好撕，不用刀刻。")
    lines.append("")

    # ---------------------------------------------------------------- decisions
    lines.append("## 四、参数决策明细")
    lines.append("")
    grouped: Dict[str, List[Any]] = {}
    for d in plan.decisions:
        grouped.setdefault(_section_of(d.key), []).append(d)
    order = [t for t, _ in _SECTIONS] + ["其他"]
    for title in order:
        items = grouped.get(title)
        if not items:
            continue
        lines.append(f"### {title}")
        lines.append("")
        lines.append("| 参数 | 取值 | 理由 |")
        lines.append("| --- | --- | --- |")
        for d in items:
            val = d.value
            if isinstance(val, bool):
                val = "开" if val else "关"
            elif isinstance(val, (list, tuple)):
                uniq = {str(v) for v in val}
                val = str(val[0]) if len(uniq) == 1 else ", ".join(str(v) for v in val)
            lines.append(f"| `{d.key}` | {val} | {d.reason} |")
        lines.append("")

    if plan.object_settings:
        lines.append("### 逐对象覆盖")
        lines.append("")
        lines.append("| 对象 | 参数 | 取值 |")
        lines.append("| --- | --- | --- |")
        for name, cfg in plan.object_settings.items():
            for k, v in cfg.items():
                lines.append(f"| {name} | `{k}` | {v} |")
        lines.append("")

    # ---------------------------------------------------------------- warnings
    if plan.warnings or plan.notes:
        lines.append("## 五、需要你留意的")
        lines.append("")
        for w in plan.warnings:
            lines.append(f"- ⚠️ {w}")
        for n in plan.notes:
            lines.append(f"- {n}")
        lines.append("")

    # ---------------------------------------------------------------- verification
    lines.append("## 六、落地验证")
    lines.append("")
    if ok:
        lines.append("已用本机的 Snapmaker Orca 无头切片验证（`--slice 0`），结果显示：")
        lines.append("")
        lines.append(f"- 切片成功，共 {stats.get('layers', '?')} 层")
        if stats.get("filament_g"):
            lines.append(f"- 预计耗材 {stats['filament_g']:.2f} g / {stats.get('filament_cm3', 0):.2f} cm³")
        if stats.get("print_time"):
            lines.append(f"- 预计时间 {stats['print_time']}")
        if config_problems:
            lines.append("")
            lines.append("以下参数在切片器里没有按预期生效，请检查：")
            lines.append("")
            for key, want, got in config_problems[:20]:
                lines.append(f"- `{key}`：期望 {want}，实际 {got}")
        else:
            lines.append("- 写入的每一项参数都在 G-code 的配置块中原值回显，说明没有键名/取值被静默忽略")
    else:
        lines.append("未做切片验证（未找到可执行文件，或用户显式跳过）。")
    lines.append("")
    return "\n".join(lines)


def write_reports(
    out_dir: str,
    plan: Plan,
    analyses: List[ObjectAnalysis],
    *,
    source: str = "",
    output: str = "",
    slice_result: Any = None,
    config_problems: Optional[List[Any]] = None,
    base_note: str = "",
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    os.makedirs(out_dir, exist_ok=True)
    md = render_markdown(plan, analyses, source=source, output=output,
                         slice_result=slice_result, config_problems=config_problems,
                         base_note=base_note)
    md_path = os.path.join(out_dir, "report.md")
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write(md)

    payload: Dict[str, Any] = {
        "source": source,
        "output": output,
        "plan": plan.for_report(),
        "objects": [
            {
                "name": a.name,
                "size_mm": [round(v, 3) for v in a.size],
                "volume_cm3": round(a.volume / 1000.0, 3),
                "bed_contact_mm2": round(a.bed_contact_area, 1),
                "footprint_mm2": round(a.footprint_area, 1),
                "overhang_mm2": round(a.overhang_area, 1),
                "overhang_critical_mm2": round(a.overhang_area_critical, 1),
                "bridge_count": a.bridge_count,
                "bridge_mm2": round(a.bridge_area, 1),
                "tipping_angle_deg": round(a.tipping_angle_deg, 1),
                "aspect_ratio": round(a.aspect_ratio, 2),
                "min_wall_mm": round(a.min_wall_proxy, 2),
                "shell_count": a.shell_count,
                "hollow_ratio": round(a.hollow_ratio, 3),
                "warnings": a.warnings,
            }
            for a in analyses
        ],
    }
    if slice_result is not None:
        payload["slice"] = {
            "ok": bool(slice_result.ok),
            "error": slice_result.error,
            "stats": slice_result.stats,
            "seconds": round(slice_result.seconds, 2),
            "config_mismatches": [
                {"key": k, "expected": e, "actual": a} for k, e, a in (config_problems or [])
            ],
        }
    if extra:
        payload.update(extra)
    json_path = os.path.join(out_dir, "plan.json")
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    return {"markdown": md_path, "json": json_path}
