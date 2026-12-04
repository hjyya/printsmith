"""The expert engine: turn geometry + material into a concrete Orca configuration.

Design rules of thumb used here come from FDM practice, not from thin air:

* supports cost material and surface quality -- only pay for them where the geometry
  actually floats above the bed, which we test with an occupancy grid instead of
  trusting a normal-angle threshold alone;
* supports must be *removable*: a gap under the interface plus a sparse base pattern
  breaks away by hand, a fused 0 mm gap does not;
* adhesion is a stability problem, not a habit: brim width follows tipping angle and
  contact area, and a small ``brim_object_gap`` keeps the brim easy to peel;
* stiffness per gram comes from walls, not infill, so walls scale with load path
  (tall / thin / chunky) and infill stays as low as the shape allows;
* a tool changer with four independent nozzles does not need a purge tower for a
  single-material print -- that alone saves minutes and a couple of grams.

Every setting goes through :mod:`printsmith.schema` before it is accepted, so the
output can only contain keys and values Snapmaker Orca itself understands.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .analyze import ObjectAnalysis
from .schema import ParamError, ParamSchema


# --------------------------------------------------------------------- material
MATERIALS: Dict[str, Dict[str, Any]] = {
    "PLA": dict(overhang=45, top_z=0.20, xy=0.50, brim_gap=0.10, brim=5, speed=1.00,
                warp=0, spacing=3.0, cooling="full"),
    "PLA-CF": dict(overhang=45, top_z=0.22, xy=0.55, brim_gap=0.10, brim=6, speed=0.90,
                   warp=0, spacing=3.0, cooling="full"),
    "PLA SILK": dict(overhang=45, top_z=0.22, xy=0.55, brim_gap=0.12, brim=6, speed=0.85,
                     warp=0, spacing=3.0, cooling="full"),
    "PETG": dict(overhang=45, top_z=0.24, xy=0.60, brim_gap=0.15, brim=6, speed=0.85,
                 warp=1, spacing=3.2, cooling="medium"),
    "PETG-CF": dict(overhang=45, top_z=0.24, xy=0.60, brim_gap=0.15, brim=6, speed=0.80,
                    warp=1, spacing=3.2, cooling="medium"),
    "ABS": dict(overhang=40, top_z=0.18, xy=0.50, brim_gap=0.10, brim=8, speed=0.78,
                warp=3, spacing=3.0, cooling="low"),
    "ASA": dict(overhang=40, top_z=0.18, xy=0.50, brim_gap=0.10, brim=8, speed=0.78,
                warp=3, spacing=3.0, cooling="low"),
    "PC": dict(overhang=40, top_z=0.22, xy=0.55, brim_gap=0.12, brim=8, speed=0.72,
               warp=3, spacing=3.2, cooling="low"),
    "PA": dict(overhang=40, top_z=0.20, xy=0.55, brim_gap=0.10, brim=7, speed=0.78,
               warp=2, spacing=3.0, cooling="low"),
    "PA-CF": dict(overhang=40, top_z=0.20, xy=0.55, brim_gap=0.10, brim=7, speed=0.72,
                  warp=2, spacing=3.0, cooling="low"),
    "PCTG": dict(overhang=45, top_z=0.24, xy=0.60, brim_gap=0.15, brim=6, speed=0.85,
                 warp=1, spacing=3.2, cooling="medium"),
    "TPU": dict(overhang=60, top_z=0.26, xy=0.60, brim_gap=0.15, brim=4, speed=0.45,
                warp=0, spacing=3.5, cooling="low"),
}

SOLUBLE_SUPPORTS = {"PVA", "BVOH", "Support For PLA", "Support"}


def material_profile(name: str) -> Dict[str, Any]:
    key = (name or "PLA").upper().replace("_", " ").strip()
    if key in MATERIALS:
        return MATERIALS[key]
    for k, v in MATERIALS.items():
        if key.startswith(k):
            return v
    return MATERIALS["PLA"]


# -------------------------------------------------------------------- decisions
@dataclass
class Decision:
    key: str
    value: Any
    scope: str
    reason: str
    confidence: str = "high"

    def as_dict(self) -> Dict[str, Any]:
        return {"key": self.key, "value": self.value, "scope": self.scope,
                "reason": self.reason, "confidence": self.confidence}


@dataclass
class Plan:
    material: str
    mode: str
    print_settings: Dict[str, Any] = field(default_factory=dict)     # global config overrides
    object_settings: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    decisions: List[Decision] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    object_order: List[str] = field(default_factory=list)

    def set(self, key: str, value: Any, scope: str, reason: str, confidence: str = "high",
            schema: Optional[ParamSchema] = None) -> None:
        if schema is not None:
            ok, err = schema.validate(key, value, scope)
            if not ok:
                # The declared scope in this module is documentation for the report;
                # Orca's real scope wins so nothing gets silently dropped.
                scopes = schema.scope_of(key)
                if scopes and "unknown setting" not in err:
                    scope = scopes[0]
                    ok, err = schema.validate(key, value, scope)
                if not ok:
                    self.warnings.append(f"已跳过参数 {key}={value!r}：{err}")
                    return
        if scope == "object" and key.startswith("_obj_"):
            raise ValueError("internal")
        self.print_settings[key] = value
        self.decisions.append(Decision(key, value, scope, reason, confidence))

    def set_object(self, obj_name: str, key: str, value: Any, scope: str, reason: str,
                   confidence: str = "high", schema: Optional[ParamSchema] = None) -> None:
        if schema is not None:
            ok, err = schema.validate(key, value, scope)
            if not ok:
                self.warnings.append(f"已跳过 {obj_name} 的参数 {key}={value!r}：{err}")
                return
        self.object_settings.setdefault(obj_name, {})[key] = value
        self.decisions.append(Decision(f"{obj_name}.{key}", value, scope, reason, confidence))

    def for_report(self) -> Dict[str, Any]:
        return {
            "material": self.material,
            "mode": self.mode,
            "print_settings": self.print_settings,
            "object_settings": self.object_settings,
            "decisions": [d.as_dict() for d in self.decisions],
            "warnings": self.warnings,
            "notes": self.notes,
        }


# ------------------------------------------------------------------- the engine
def make_plan(
    analyses: List[ObjectAnalysis],
    base: Dict[str, Any],
    schema: ParamSchema,
    *,
    material: Optional[str] = None,
    mode: str = "balanced",
    filament_types: Optional[List[str]] = None,
    build_volume: Tuple[float, float, float] = (270.0, 270.0, 270.0),
    forbidden_filaments: Iterable[int] = (),
) -> Plan:
    """Build the full plan. ``mode`` is ``quality`` | ``balanced`` | ``fast``."""
    ftypes = [str(t) for t in (filament_types or []) if t]
    mat_name = (material or (ftypes[0] if ftypes else "PLA")).upper()
    prof = material_profile(mat_name)
    soluble = [i for i, t in enumerate(ftypes) if t.upper() in {s.upper() for s in SOLUBLE_SUPPORTS}]
    single_material = len({t.upper() for t in ftypes} - {s.upper() for s in SOLUBLE_SUPPORTS}) <= 1

    plan = Plan(material=mat_name, mode=mode)
    plan.object_order = [a.name for a in analyses]

    base_layer = _num(base.get("layer_height"), 0.2)
    base_outer = _first_num(base.get("outer_wall_speed"), 200.0)

    # ---------------------------------------------------------------- geometry roll-up
    total_critical = sum(a.overhang_area_critical for a in analyses)
    total_overhang = sum(a.overhang_area for a in analyses)
    max_band = max((b.area for a in analyses for b in a.overhang_bands), default=0.0)
    max_height = max((a.size[2] for a in analyses), default=0.0)
    max_volume = max((a.volume for a in analyses), default=0.0)
    total_volume = sum(a.volume for a in analyses)
    thinnest = min((a.min_wall_proxy for a in analyses), default=10.0)
    worst_aspect = max((a.aspect_ratio for a in analyses), default=0.0)
    worst_tip = min((a.tipping_angle_deg for a in analyses), default=90.0)
    worst_contact = min((a.bed_contact_area for a in analyses), default=10_000.0)
    hollow = max((a.hollow_ratio for a in analyses), default=0.0)

    # ---------------------------------------------------------------- 1. layer height
    lh = base_layer
    lh_reason = f"沿用工艺预设 {base_layer}mm（该层高与 U1 的 0.4 喷嘴、加速度配置匹配）"
    if mode == "quality" and thinnest < 1.6 and lh > 0.12:
        lh = 0.12
        lh_reason = f"最薄特征约 {thinnest:.1f}mm，降到 0.12mm 让曲面阶梯和细节更细腻"
    elif mode == "fast" and max_volume > 60_000 and max_height > 40 and lh < 0.28:
        lh = 0.28
        lh_reason = f"体积 {max_volume / 1000:.0f}cm³、高 {max_height:.0f}mm，加大到 0.28mm 换取时间"
    elif thinnest < 1.2 and lh > 0.20:
        lh = 0.16
        lh_reason = f"最薄特征仅约 {thinnest:.1f}mm，0.16mm 层高减少细节丢失"
    elif max_height > 150 and max_volume > 150_000 and lh < 0.24:
        lh = 0.24
        lh_reason = f"高 {max_height:.0f}mm 的大件，0.24mm 层高在质量与时间之间更划算"
    if abs(lh - base_layer) > 1e-9:
        plan.set("layer_height", lh, "object", lh_reason, schema=schema)
    else:
        plan.decisions.append(Decision("layer_height", lh, "object", lh_reason, "high"))

    shell_layers_top = max(4, int(round(0.8 / lh)))
    shell_layers_bottom = max(3, int(round(0.6 / lh)))

    # ---------------------------------------------------------------- 2. supports
    needs_support = total_critical >= 25.0
    if not needs_support:
        plan.set("enable_support", False, "object",
                 f"朝下且悬空（下方无材料）的面积只有 {total_critical:.0f}mm²，低于 25mm² 的经验阈值："
                 "不开支撑，省料且不损伤底面", schema=schema)
    else:
        plan.set("enable_support", True, "object",
                 f"检测到 {total_critical:.0f}mm² 悬空朝下面积（共 {total_overhang:.0f}mm² 朝下面），"
                 "需要支撑才能成型", schema=schema)
        if max_band > 1500:
            stype = "normal(auto)"
            why = (f"最大悬垂带面积 {max_band:.0f}mm²，属大面积平悬垂：普通支撑的顶层更平、"
                   "支撑面质量更好")
        else:
            stype = "tree(auto)"
            why = ("悬垂分散、以局部岛状为主：树状支撑接触点少、用料少、好拆，且不占用模型周围的走道")
            if single_material and prof["warp"] == 0:
                why += "；单材料 PLA 场景尤其划算"
        plan.set("support_type", stype, "object", why, schema=schema)
        plan.set("support_threshold_angle", prof["overhang"], "object",
                 f"{mat_name} 的悬垂临界角按 {prof['overhang']}°：超过这个角度的面自身能桥接成型",
                 schema=schema)
        plan.set("support_top_z_distance", prof["top_z"], "object",
                 f"支撑顶面与模型留 {prof['top_z']:.2f}mm 间隙：{mat_name} 下这个距离既能托住平面，"
                 "又能用手掰断", schema=schema)
        plan.set("support_bottom_z_distance", 0.2, "object",
                 "底部同样留 0.2mm，热床侧不粘死", schema=schema)
        plan.set("support_object_xy_distance", prof["xy"], "object",
                 f"支撑与模型侧壁留 {prof['xy']:.2f}mm，避免粘壁影响外观", schema=schema)
        plan.set("support_base_pattern_spacing", prof["spacing"], "object",
                 f"支撑主体间距 {prof['spacing']:.1f}mm（越疏越省料、越好拆，但托举力下降）", schema=schema)
        plan.set("support_interface_top_layers", 2, "object",
                 "顶面 2 层致密接口：既保证悬垂底面质量，又不会和模型熔成一体", schema=schema)
        plan.set("support_interface_pattern", "rectilinear", "object",
                 "接口层用直线：与模型底面的走线方向错开，最容易分离", schema=schema)
        plan.set("support_remove_small_overhang", True, "object",
                 "自动忽略细碎悬垂，减少难清理的小支撑柱", schema=schema)
        if stype.startswith("tree"):
            plan.set("tree_support_branch_angle", 40, "object",
                     "树枝与竖直方向夹角 40°：足够自适应又不至于横生", schema=schema)
            plan.set("tree_support_branch_diameter", 2.0, "object",
                     "树枝主干 2.0mm：U1 高速移动下不会晃倒", schema=schema)
            plan.set("tree_support_tip_diameter", 0.8, "object",
                     "接触尖端 0.8mm，拆下来只留小凸点", schema=schema)
            plan.set("tree_support_wall_count", 1, "object",
                     "支撑本身只走 1 圈墙：内部填充即可承力，省料", schema=schema)
            plan.set("tree_support_auto_brim", True, "object",
                     "树状支撑自动加小底座，防止高支撑被喷嘴带倒", schema=schema)
        if soluble:
            idx = soluble[0] + 1  # 1-based extruder index
            plan.set("support_interface_filament", idx, "object",
                     f"第 {idx} 号挤出机装的是可溶支撑材料：接口层用它，拆支撑后表面接近原生，"
                     "水溶/易剥", schema=schema)
            plan.set("support_filament", 0, "object",
                     "支撑主体仍用主材料，只有接口用可溶料，耗材最省", schema=schema)

    # ------------------------------------------------- 3. per-object support switch
    for a in analyses:
        if needs_support and a.overhang_area_critical < 8.0:
            plan.set_object(_base(a.name), "enable_support", False, "object",
                            f"该对象悬空面积仅 {a.overhang_area_critical:.0f}mm²，本盘其他对象开支撑时"
                            "单独把它关掉，省料省时", schema=schema)

    # ---------------------------------------------------------------- 4. adhesion
    brim = prof["brim"]
    brim_reason = f"{mat_name} 的经验起步宽度 {brim}mm"
    if worst_tip < 25 or worst_aspect > 3.5:
        brim = max(brim, 8)
        brim_reason = (f"最不利倾倒角仅 {worst_tip:.0f}°（高径比 {worst_aspect:.1f}）："
                       "加宽 brim 提高抗推倒余量")
    if worst_contact < 150:
        brim = max(brim, 10)
        brim_reason = f"最小贴床面积只有 {worst_contact:.0f}mm²，靠 10mm brim 扩大抓地"
    if prof["warp"] >= 2:
        brim = max(brim, 8)
        brim_reason += f"；{mat_name} 收缩大，再按翘边风险补到 {brim}mm"
    if brim > 12:
        brim = 12
    plan.set("brim_type", "auto_brim", "object",
             "交给 Orca 按每个对象的外形自动决定 brim 走向，避免手工画错的边角", schema=schema)
    plan.set("brim_width", brim, "object", brim_reason, schema=schema)
    plan.set("brim_object_gap", prof["brim_gap"], "object",
             f"brim 与模型留 {prof['brim_gap']:.2f}mm 缝隙：贴得越紧越难撕，这个距离既连得住又好剥",
             schema=schema)
    for a in analyses:
        if a.aspect_ratio > 3.5 or a.tipping_angle_deg < 25:
            plan.set_object(_base(a.name), "brim_width", min(12, max(brim, 10)), "object",
                            f"{a.name} 高 {a.size[2]:.0f}mm、倾倒角 {a.tipping_angle_deg:.0f}°，"
                            "单独加宽 brim", schema=schema)

    # ---------------------------------------------------------------- 5. walls & infill
    walls = 2
    wall_reason = "2 圈墙是 U1/0.4 喷嘴的通用起步值，外壁质量与强度平衡最好"
    if worst_aspect > 4 or max_volume > 80_000:
        walls = 3
        wall_reason = (f"高径比 {worst_aspect:.1f}、体积 {max_volume / 1000:.0f}cm³："
                       "加到 3 圈墙，用墙承受弯曲载荷，比堆填充更省料也更硬")
    if hollow < 0.10 and thinnest < 2.5:
        walls = 2
        wall_reason = (f"实体率仅 {hollow * 100:.0f}%、最薄处 {thinnest:.1f}mm：本来就以薄壁为主，"
                       "2 圈墙足够，再加墙只是浪费")
    plan.set("wall_loops", walls, "region", wall_reason, schema=schema)
    plan.set("top_shell_layers", shell_layers_top, "region",
             f"{shell_layers_top} 层顶壳 ≈ {shell_layers_top * lh:.2f}mm，避免顶面透出填充纹", schema=schema)
    plan.set("bottom_shell_layers", shell_layers_bottom, "region",
             f"{shell_layers_bottom} 层底壳 ≈ {shell_layers_bottom * lh:.2f}mm，兼顾底面质量与用料",
             schema=schema)
    plan.set("ensure_vertical_shell_thickness", "ensure_moderate", "region",
             "保证竖直薄壁处有连续外壳，避免出现只有填充的薄弱截面", schema=schema)

    density = 15
    pattern = "grid"
    infill_reason = "15% grid：对多数外观/功能件刚度够用，打印最快"
    if hollow < 0.12 and thinnest < 2.5:
        density = 0
        pattern = "grid"
        infill_reason = "模型本身就是薄壳结构，内部填充几乎不参与承力：填 0%，省料省时"
    elif worst_aspect > 4:
        density, pattern = 20, "gyroid"
        infill_reason = "细高件：gyroid 各向同性、抗弯扭，20% 比 grid 更抗侧向力"
    elif max_volume > 100_000:
        density, pattern = 10, "grid"
        infill_reason = f"大体积件（{max_volume / 1000:.0f}cm³）：降到 10% grid，省料优先"
    elif mode == "quality":
        density, pattern = 25, "gyroid"
        infill_reason = "质量优先模式：25% gyroid，表面更不易塌陷"
    elif mode == "fast":
        density, pattern = 10, "grid"
        infill_reason = "速度优先模式：10% grid，最短路径填充"
    plan.set("sparse_infill_density", f"{density}%", "region", infill_reason, schema=schema)
    plan.set("sparse_infill_pattern", pattern, "region",
             "填充图案跟随上面的策略（grid=最快直线，gyroid=各向同性）", schema=schema)
    plan.set("top_surface_pattern", "monotonic", "region",
             "顶面单向走线，消除来回走线留下的接缝", schema=schema)
    plan.set("internal_solid_infill_pattern", "monotonicline", "region",
             "内部实心层同向走线，减少过挤出与刮擦", schema=schema)
    plan.set("only_one_wall_top", False, "region",
             "顶面保留完整外壳，防止顶面塌陷出坑", schema=schema)

    # ---------------------------------------------------------------- 6. speed
    speed_scale = {"quality": 0.6, "balanced": 1.0, "fast": 1.25}[mode]
    overhang_scale = 1.0 if mode != "quality" else 0.8

    if mode != "balanced":
        outer = _clamp(base_outer * speed_scale, 60, 300)
        plan.set("outer_wall_speed", outer, "region",
                 f"{'质量' if mode == 'quality' else '速度'}模式：外壁 {outer:.0f}mm/s"
                 f"（基准 {base_outer:.0f}）", schema=schema)
        plan.set("inner_wall_speed", _clamp(outer * 1.6, 80, 600), "region",
                 "内壁比外壁快 60%：不影响外观又能吃掉大部分路径", schema=schema)
        plan.set("sparse_infill_speed", _clamp(outer * 2.2, 100, 600), "region",
                 "填充走线最快，因为不可见", schema=schema)
        plan.set("internal_solid_infill_speed", _clamp(outer * 1.8, 80, 500), "region",
                 "实心填充略慢于稀疏填充，保证顶底壳致密", schema=schema)

    if thinnest < 1.2:
        plan.set("small_perimeter_speed", 50, "region",
                 f"最薄处 {thinnest:.1f}mm，细小轮廓降速到 50%，避免抖动与过挤", schema=schema)
    plan.set("overhang_2_4_speed", _clamp(50 * overhang_scale, 25, 70), "region",
             "悬垂程度 25~50% 的墙段降到 50mm/s：先冷却再走下一层，减少下垂（0 表示沿用原墙速）",
             schema=schema)
    plan.set("overhang_1_4_speed", 0, "region",
             "0~25% 轻微悬垂不降速（0 = 沿用原墙速）：这一段几乎不影响成型，降速只会拖时间",
             schema=schema)
    plan.set("bridge_speed", _clamp(45 * overhang_scale, 20, 70), "region",
             "桥接走线 45mm/s：太快断丝、太慢下垂", schema=schema)
    if worst_aspect > 4:
        plan.set("travel_speed", min(_first_num(base.get("travel_speed"), 500.0), 400), "region",
                 "细高件降低空驶速度，减少惯性把件带倒", schema=schema)
        plan.set("z_hop", 0.4, "region", "抬 Z 0.4mm 跨越已打印区域，避免拖拽", schema=schema)
        plan.set("z_hop_types", "Normal Lift", "region",
                 "普通抬升即可，斜向抬升在细高件上反而增加侧向力", schema=schema)

    # ---------------------------------------------------------------- 7. cooling
    if prof["cooling"] == "full":
        plan.set("slow_down_for_layer_cooling", True, "region",
                 "小面积层自动延长冷却，PLA 悬垂/尖角才不会糊", schema=schema)
        plan.set("slow_down_layer_time", 8, "region",
                 "层时间不足 8s 就降速，给冷却风扇留时间", schema=schema)
    elif prof["cooling"] == "low":
        plan.set("slow_down_layer_time", 20, "region",
                 f"{mat_name} 需要保温缓冷，层时间不足 20s 时降速", schema=schema)

    # ---------------------------------------------------------------- 8. multi-tool
    real_filaments = max(1, len(set(t.upper() for t in ftypes)))
    # Same material in several colours still switches nozzles; the residual filament in
    # the nozzle has to be wiped or colours bleed into each other.  Counting only
    # material types used to turn the purge tower off on every multicolour PETG print.
    colours = [str(c).strip().upper() for c in (base.get("filament_colour") or []) if str(c).strip()]
    distinct_colours = len(set(colours))
    multi_colour = max(real_filaments, distinct_colours) > 1
    if multi_colour:
        tower_reason = (f"{distinct_colours} 种颜色/材料需要擦料塔做换色清洗，"
                        "同时防止喷嘴长时间待机渗料")
    else:
        tower_reason = ("U1 四个独立挤出机、单材料打印不存在换料清洗："
                        "关掉擦料塔，直接省下几克料和几十秒")
    plan.set("enable_prime_tower", multi_colour, "print", tower_reason, schema=schema)
    if multi_colour:
        plan.set("flush_multiplier", 0.7, "print",
                 "U1 每个头独立供料，换色只需清喷嘴残料，清洗系数 0.7 即可，省料不混色",
                 schema=schema)
        if total_volume < 5000:
            plan.set("flush_into_infill", True, "print",
                     "小件可把清洗料打进填充，进一步减少擦料塔废料", schema=schema, confidence="medium")

    # ---------------------------------------------------------------- 9. quality extras
    plan.set("elefant_foot_compensation", 0.2 if worst_contact < 400 else 0.15, "print",
             "首层补偿：抵消热床边缘外扩，保证贴床面尺寸准确", schema=schema)
    plan.set("initial_layer_speed", _clamp(_first_num(base.get("initial_layer_speed"), 50.0), 30, 60),
             "region", "首层 50mm/s 左右，兼顾附着与效率", schema=schema)
    plan.set("initial_layer_acceleration", 500, "region",
             "首层低加速度，减少首层被拖动的风险", schema=schema)

    # ---------------------------------------------------------------- warnings
    bx, by, bz = build_volume
    for a in analyses:
        if a.size[2] > bz - 2:
            plan.warnings.append(
                f"{a.name}: 高度 {a.size[2]:.0f}mm 接近 U1 的 {bz:.0f}mm 上限，请确认摆放位置与热床调平余量")
        if a.tipping_angle_deg < 15:
            plan.warnings.append(
                f"{a.name}: 倾倒角仅 {a.tipping_angle_deg:.0f}°，重心偏得很厉害；"
                "建议在 Orca 里旋转摆放到对称方向，或改用更大的 brim")
        if a.bridge_count and a.bridge_area > 200:
            plan.notes.append(
                f"{a.name}: 检测到 {a.bridge_count} 处桥接（约 {a.bridge_area:.0f}mm²），"
                "桥接不需要支撑，已让 Orca 自己识别，桥接速度已降到 45mm/s")
        if a.min_wall_proxy < 0.8:
            plan.warnings.append(
                f"{a.name}: 最薄处约 {a.min_wall_proxy:.1f}mm，小于两倍线宽，"
                "可能打印不连续；建议在建模端加厚到 0.9mm 以上")
        if a.shell_count > 1:
            plan.notes.append(
                f"{a.name}: 网格有 {a.shell_count} 个独立壳体，切片时按同一对象处理；"
                "如需分别设置参数请在 Orca 里拆分对象")
    if total_volume <= 0:
        plan.warnings.append("模型体积为 0，可能是非闭合网格（法线方向不一致），建议先修复 STL")

    plan.notes.append(
        f"整盘：{len(analyses)} 个对象，总体积 {total_volume / 1000:.1f}cm³，最大高度 {max_height:.0f}mm")
    return plan


# ----------------------------------------------------------------------- helpers
def _base(name: str) -> str:
    """'Cube#2' -> 'Cube' (per-instance analyses share one object)."""
    return name.split("#", 1)[0]


def _num(value: Any, default: float) -> float:
    try:
        if isinstance(value, list):
            value = value[0]
        return float(str(value).strip().rstrip("%"))
    except (TypeError, ValueError):
        return default


def _first_num(value: Any, default: float) -> float:
    if isinstance(value, (list, tuple)) and value:
        return _num(value[0], default)
    return _num(value, default)


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))
