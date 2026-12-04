"""Parameter overrides supplied by a human or an agent.

An override is the one place where something other than the planner decides a value, so
it must be at least as strict: every key and value goes through the same whitelist parsed
from Orca's source.  An override that cannot be applied raises instead of being dropped --
"the agent changed it but the file still has the old value" is the worst possible failure.

Supported key forms::

    {"outer_wall_speed": 80}          # plate-wide
    {"Cube.brim_width": 8}            # one object only

Values are given the way a person would say them (``80``, ``"15%"``, ``"tree"``,
``true``); they are normalised to what Orca writes.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .schema import ARRAY_TYPES, ParamSchema

# Options whose value is a per-extruder list; a bare scalar is broadcast to that width.
_SCOPE_LABELS = {"print": "全局", "region": "区域", "object": "逐对象", "sla": "光固化"}

# Orca's own schema accepts these values (it only type-checks), but a printer does not.
# Reported as warnings, never blocked: the caller may be testing a deliberate extreme.
_SOFT_LIMITS = {
    "wall_loops": (0, 20, "圈"),
    "brim_width": (0, 30, "mm"),
    "layer_height": (0.04, 1.0, "mm"),
    "outer_wall_speed": (10, 1000, "mm/s"),
    "nozzle_temperature": (150, 350, "°C"),
    "support_top_z_distance": (0, 2.0, "mm"),
    "support_object_xy_distance": (0, 5.0, "mm"),
}


@dataclass
class OverrideResult:
    """Parsed and validated overrides, split by where they have to be written."""

    project: Dict[str, Any] = field(default_factory=dict)          # plate-wide settings
    per_object: Dict[str, Dict[str, Any]] = field(default_factory=dict)  # object -> settings
    notes: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def count(self) -> int:
        return len(self.project) + sum(len(v) for v in self.per_object.values())


def parse(
    raw: Optional[Mapping[str, Any]],
    schema: ParamSchema,
    *,
    base: Optional[Mapping[str, Any]] = None,
    object_names: Optional[Sequence[str]] = None,
) -> OverrideResult:
    """Validate ``raw`` against the whitelist and normalise its values.

    Never raises for bad input: every problem lands in ``errors`` so the caller can report
    the whole set at once instead of one key per attempt.
    """
    result = OverrideResult()
    if not raw:
        return result
    if not isinstance(raw, Mapping):
        result.errors.append("overrides 必须是一个对象，例如 {\"outer_wall_speed\": 80}")
        return result

    known_objects = {str(n).split("#", 1)[0] for n in (object_names or [])}

    for raw_key, value in raw.items():
        key = str(raw_key).strip()
        if not key:
            continue

        obj_name: Optional[str] = None
        param = key
        if "." in key:
            head, _, tail = key.partition(".")
            if head in known_objects and tail:
                obj_name, param = head, tail
            elif head and tail and param not in schema.options:
                result.errors.append(
                    f"'{key}'：没有名为 '{head}' 的对象（可用：{sorted(known_objects) or '无'}）")
                continue

        opt = schema.options.get(param)
        if opt is None:
            hint = difflib.get_close_matches(param, list(schema.options), n=3, cutoff=0.6)
            suffix = f"；你是不是想写 {hint}" if hint else ""
            result.errors.append(f"未知参数 '{param}'：Orca 的 PrintConfig 里没有这个键{suffix}")
            continue

        scopes = list(opt.get("scope") or [])
        if not scopes:
            result.errors.append(f"'{param}' 没有可用的作用域，无法确定写到哪里")
            continue

        value = _expand_enum(schema, param, value)
        value = _broadcast_input(schema, param, value, base)
        ok, err = _validate_any_scope(schema, param, value, scopes)
        if not ok:
            result.errors.append(err)
            continue

        try:
            project_value = schema.to_json_value(param, value)
        except Exception as exc:  # pragma: no cover - validate() already covered this
            result.errors.append(f"'{param}' 无法序列化：{exc}")
            continue
        result.warnings.extend(_soft_check(param, value))

        if obj_name:
            result.per_object.setdefault(obj_name, {})[param] = value
            result.notes.append(f"{obj_name}.{param} = {_show(value)}（逐对象指定）")
        else:
            result.project[param] = project_value
            result.notes.append(
                f"{param} = {_show(value)}（{_SCOPE_LABELS.get(scopes[0], scopes[0])}指定）")

    # A key written both plate-wide and per-object is ambiguous; fight it out now.
    for obj_name, kv in result.per_object.items():
        for param in list(kv):
            if param in result.project:
                kv.pop(param)
                result.notes.append(f"{obj_name}.{param} 与全局设置冲突，保留全局值")

    _support_hint(result)
    return result


def apply_to_plan(result: OverrideResult, plan, schema: ParamSchema) -> None:
    """Force the overrides into ``plan``, after the planner has had its say."""
    from .planner import Decision

    def drop(key: str) -> None:
        """The same key must appear once in the report: the override wins."""
        plan.decisions = [d for d in plan.decisions if d.key != key]

    for param, value in result.project.items():
        plan.print_settings[param] = value
        drop(param)
        # A plate-wide value must not be shadowed by a per-object one the planner wrote.
        for overrides in plan.object_settings.values():
            overrides.pop(param, None)
        plan.decisions.append(Decision(
            key=param, value=value, scope="print",
            reason="你/Agent 明确指定，优先级高于自动决策", confidence="high"))

    for obj_name, kv in result.per_object.items():
        target = plan.object_settings.setdefault(obj_name, {})
        target.update(kv)
        for param, value in kv.items():
            drop(f"{obj_name}.{param}")
            plan.decisions.append(Decision(
                key=f"{obj_name}.{param}", value=value, scope="object",
                reason="你/Agent 指定该对象专用值", confidence="high"))


def _expand_enum(schema: ParamSchema, key: str, value: Any) -> Any:
    """Accept ``tree`` for ``tree(auto)`` -- the shorthand people actually type.

    Only expands when exactly one ``(auto)`` variant exists, so ``normal`` cannot silently
    turn into ``normal(manual)``.
    """
    if schema.type_of(key) != "enum":
        return value
    options = schema.enum_values(key)
    if not options:
        return value
    text = str(value).strip()
    if text in options:
        return text
    lowered = {o.lower(): o for o in options}
    if text.lower() in lowered:
        return lowered[text.lower()]
    stem = text.lower()
    matches = [o for o in options if o.lower().startswith(stem + "(")]
    autos = [o for o in matches if o.lower().endswith("(auto)")]
    if len(autos) == 1:
        return autos[0]
    return value


def _validate_any_scope(schema: ParamSchema, key: str, value: Any, scopes: Sequence[str]):
    """``ParamSchema.validate`` insists on a matching scope; try each one it declares."""
    first = ""
    for scope in scopes:
        ok, err = schema.validate(key, value, scope)
        if ok:
            return True, ""
        first = first or err
    return False, first or f"'{key}' 的取值不合法"


def _broadcast_input(schema: ParamSchema, key: str, value: Any,
                     base: Optional[Mapping[str, Any]]) -> Any:
    """A scalar given for a per-extruder array is repeated to the width the preset uses.

    ``to_json_value`` returns a list for those options, so the widening has to happen on
    the *input* -- doing it afterwards produced ``"['120.0'],['120.0']"``.
    """
    if schema.type_of(key) not in ARRAY_TYPES:
        return value
    if isinstance(value, (list, tuple)) and len(value) > 1:
        return value
    if isinstance(value, str) and "," in value:
        return [p.strip() for p in value.split(",") if p.strip()]
    previous = (base or {}).get(key)
    width = len(previous) if isinstance(previous, (list, tuple)) and previous else 1
    if width <= 1:
        return value
    scalar = value[0] if isinstance(value, (list, tuple)) and value else value
    return [scalar] * width


def _soft_check(key: str, value: Any) -> List[str]:
    """Flag values Orca accepts but a printer will not enjoy."""
    limit = _SOFT_LIMITS.get(key)
    if not limit:
        return []
    low, high, unit = limit
    items = value if isinstance(value, (list, tuple)) else [value]
    numbers: List[float] = []
    for item in items:
        try:
            numbers.append(float(str(item).strip().rstrip("%")))
        except (TypeError, ValueError):
            return []
    bad = [n for n in numbers if n < low or n > high]
    if not bad:
        return []
    return [f"{key} = {bad[0]:g} 超出常见范围 {low:g}~{high:g}{unit}："
            f"Orca 不会拒绝，但这样打印多半不理想"]


def _support_hint(result: "OverrideResult") -> None:
    """``support_type`` alone does not switch supports on -- say so before it confuses anyone."""
    keys = set(result.project)
    for kv in result.per_object.values():
        keys.update(kv)
    if "support_type" in keys and "enable_support" not in keys:
        result.warnings.append(
            "你改了 support_type 但没改 enable_support：支撑开关仍由模型几何决定。"
            "要强制开启请再加 enable_support=true")


def _show(value: Any) -> str:
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value)
    return str(value)
