"""Generate the legal-parameter catalog for Snapmaker Orca from its C++ sources.

Sources of truth (all inside the OrcaSlicer tree that ships in this repo):
  * src/libslic3r/PrintConfig.hpp -- which option belongs to which config class
    (=> scope: object / region / print) and its C++ type.
  * src/libslic3r/PrintConfig.cpp -- enum members, min/max, default, label, category.

The result is written to printsmith/data/param_schema.json and is used by
printsmith/schema.py to reject any setting that Orca itself would not accept.

Usage:
    python tools/gen_schema.py [--orca-root PATH] [-o OUT]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
# 上游源码与本仓库同级存放时的默认位置；其他布局请显式传 --orca-root
DEFAULT_ORCA = os.path.abspath(os.path.join(HERE, "..", "..", "OrcaSlicer-2.4.2"))
OUT_DEFAULT = os.path.join(HERE, "..", "printsmith", "data", "param_schema.json")

# ConfigOptionXxx -> normalized type name
TYPE_MAP = {
    "Bool": "bool",
    "Int": "int",
    "Float": "float",
    "Percent": "percent",
    "FloatOrPercent": "float_or_percent",
    "String": "string",
    "Strings": "strings",
    "Ints": "ints",
    "Floats": "floats",
    "Point": "point",
    "Points": "points",
    "Point3": "point3",
    "Point3s": "points3",
    "Enum": "enum",
    "EnumVector": "enum_vector",
    "Bools": "bools",
    "Percents": "percents",
    "FloatsOrPercents": "floats_or_percents",
    "IntsOrPercents": "ints_or_percents",
    "StringsOrPercents": "strings_or_percents",
    "Enums": "enums",
    "Pointfs": "pointfs",
}

SCOPE_OF_CLASS = {
    "PrintObjectConfig": "object",
    "PrintRegionConfig": "region",
    "PrintConfig": "print",
    "MachineEnvelopeConfig": "print",
    "GCodeConfig": "print",
    "SLAPrintConfig": "sla",
    "SLAPrintObjectConfig": "sla",
    "SLAMaterialConfig": "sla",
    "SLAPrinterConfig": "sla",
}

PAIR_RE = re.compile(r"\(\(\s*ConfigOption(\w+)\s*(?:<[^)]*>)?\s*,\s*(\w+)\s*\)\s*\)")


def parse_hpp(path: str) -> Dict[str, Dict[str, Any]]:
    """Return {option_key: {"cpp_type": ConfigOptionXxx, "scope": [...]}}."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    options: Dict[str, Dict[str, Any]] = {}
    # Walk the class definition blocks.  Each starts with PRINT_CONFIG_CLASS(_DERIVED)_DEFINE(
    # and ends with a line that is exactly ")".
    i = 0
    while True:
        m = re.search(r"PRINT_CONFIG_CLASS_(?:DERIVED_)?DEFINE\d*\(", text[i:])
        if not m:
            break
        start = i + m.end()
        # Skip the macro definition itself (#define PRINT_CONFIG_CLASS_DEFINE(CLASS_NAME, ...)).
        line_start = text.rfind("\n", 0, i + m.start()) + 1
        if text[line_start : i + m.start()].lstrip().startswith("#define"):
            nl = text.find("\n", start)
            i = nl if nl != -1 else len(text)
            continue
        # class name = first identifier token
        cm = re.match(r"\s*(\w+)", text[start:])
        if not cm:
            i = start
            continue
        class_name = cm.group(1)
        if class_name.isupper():  # macro placeholder such as CLASS_NAME
            nl = text.find("\n", start)
            i = nl if nl != -1 else len(text)
            continue
        # find the terminating line ")" at statement level
        end = text.find("\n)", start)
        block = text[start : end if end != -1 else len(text)]
        scope = SCOPE_OF_CLASS.get(class_name)
        for pm in PAIR_RE.finditer(block):
            cpp_type, key = pm.group(1), pm.group(2)
            entry = options.setdefault(key, {"cpp_type": cpp_type, "scope": []})
            if scope and scope not in entry["scope"]:
                entry["scope"].append(scope)
        i = end if end != -1 else len(text)
        if i >= len(text):
            break
    return options


ADD_RE = re.compile(r'this->add\(\s*"([^"]+)"\s*,\s*co(\w+)\s*\)')
SUPPORT_RE = re.compile(r'this->add_optsupport_?\(\s*"([^"]+)"\s*,\s*co(\w+)')


def _clean_cpp_string(body: str) -> str:
    """Turn a C++ string literal body into plain text."""
    return body.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")


def _parse_default(expr: str) -> Any:
    """Best effort parse of `new ConfigOptionXxx(...)` initializer."""
    if not expr:
        return None
    body = expr.strip()
    # strip leading "new ConfigOptionXxx"
    m = re.match(r"new\s+ConfigOption\w+\s*(?:<[^>]*>)?\s*(.*)$", body, re.S)
    if m:
        body = m.group(1).strip()
    if not body:
        return None
    if body.startswith("{"):
        inner = body.strip()
        if inner.startswith("{") and inner.endswith("}"):
            inner = inner[1:-1]
        items = re.findall(r'"([^"]*)"|([-\d.eE+]+)', inner)
        out = []
        for a, b in items:
            if a:
                out.append(a)
            elif b:
                out.append(b)
        return out
    if body.startswith("(") and body.endswith(")"):
        inner = body[1:-1]
        if '"' in inner:
            return _clean_cpp_string(inner.strip().strip('"'))
        parts = [p.strip() for p in inner.split(",") if p.strip()]
        if not parts:
            return None
        # FloatOrPercent: ConfigOptionFloatOrPercent(50, true) => "50%"
        if len(parts) == 2 and parts[1] in ("true", "false"):
            try:
                num = float(parts[0])
                num_s = str(int(num)) if num == int(num) else str(num)
                return num_s + ("%" if parts[1] == "true" else "")
            except ValueError:
                return None
        if len(parts) == 1:
            v = parts[0]
            if v in ("true", "false"):
                return v == "true"
            try:
                f = float(v)
                return int(f) if f == int(f) and "." not in v and "e" not in v.lower() else f
            except ValueError:
                return None
        return None
    if body.startswith('"'):
        return _clean_cpp_string(body.strip().strip('"'))
    return None


def parse_cpp(path: str) -> Dict[str, Dict[str, Any]]:
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    # variable -> option key, for `auto def_xxx = def = this->add("key", ...)` aliases
    var_map = dict(re.findall(r'(\w+)\s*=\s*def\s*=\s*this->add\(\s*"([^"]+)"', text))
    matches = list(ADD_RE.finditer(text))
    out: Dict[str, Dict[str, Any]] = {}
    for idx, m in enumerate(matches):
        key, co_type = m.group(1), m.group(2)
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        block = text[m.end() : end]
        d: Dict[str, Any] = {"cpp_type": "ConfigOption" + co_type}
        enums: List[str] = []
        for em in re.finditer(r"enum_values\.(?:push_back|emplace_back)\(\s*\"([^\"]*)\"\s*\)", block):
            enums.append(em.group(1))
        if enums:
            d["enum"] = enums
        am = re.search(r"def->enum_values\s*=\s*(\w+)->enum_values", block)
        if am:
            d["enum_alias"] = am.group(1)
        mm = re.search(r"def->min\s*=\s*([-\d.eE+]+)\s*;", block)
        if mm:
            d["min"] = float(mm.group(1))
        mm = re.search(r"def->max\s*=\s*([-\d.eE+]+)\s*;", block)
        if mm:
            d["max"] = float(mm.group(1))
        mm = re.search(r"def->mode\s*=\s*(com\w+)\s*;", block)
        if mm:
            d["mode"] = mm.group(1)
        dm = re.search(r"set_default_value\(\s*(new\s+ConfigOption.*?)\)\s*;", block, re.S)
        if dm:
            try:
                d["default"] = _parse_default(dm.group(1))
            except Exception:
                pass
        lm = re.search(r'def->label\s*=\s*(?:L|_)\(\s*"([^"]*)"', block)
        if lm:
            d["label"] = lm.group(1)
        cm = re.search(r'def->category\s*=\s*(?:L|_)\(\s*"([^"]*)"', block)
        if cm:
            d["category"] = cm.group(1)
        out[key] = d
    return out


def _snake(name: str) -> str:
    out = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
    return out


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--orca-root", default=DEFAULT_ORCA)
    ap.add_argument("-o", "--out", default=OUT_DEFAULT)
    args = ap.parse_args(argv)

    hpp = os.path.join(args.orca_root, "src", "libslic3r", "PrintConfig.hpp")
    cpp = os.path.join(args.orca_root, "src", "libslic3r", "PrintConfig.cpp")
    for p in (hpp, cpp):
        if not os.path.exists(p):
            print(f"missing source: {p}", file=sys.stderr)
            return 2

    scope = parse_hpp(hpp)
    defs = parse_cpp(cpp)
    with open(cpp, encoding="utf-8", errors="replace") as fh:
        _cpp_text = fh.read()
    var_map = dict(re.findall(r'(\w+)\s*=\s*def\s*=\s*this->add\(\s*"([^"]+)"', _cpp_text))

    options: Dict[str, Dict[str, Any]] = {}
    for key, d in defs.items():
        cpp_type = d.get("cpp_type", "")
        raw_type = cpp_type.replace("ConfigOption", "")
        tname = TYPE_MAP.get(raw_type) or _snake(raw_type)
        entry: Dict[str, Any] = {"type": tname}
        sc = scope.get(key, {}).get("scope")
        entry["scope"] = sc if sc else []
        for k in ("enum", "enum_alias", "min", "max", "default", "mode", "label", "category"):
            if k in d:
                entry[k] = d[k]
        options[key] = entry

    # Resolve aliased enums (def->enum_values = other_def->enum_values).
    for _ in range(3):
        for key, entry in options.items():
            alias = entry.pop("enum_alias", None)
            alias = var_map.get(alias, alias) if alias else None
            if alias and not entry.get("enum"):
                src = options.get(alias) or {}
                if src.get("enum"):
                    entry["enum"] = list(src["enum"])
                else:
                    entry["enum_alias"] = alias

    # Options declared in the hpp but not (yet) found by the cpp regex.
    for key, d in scope.items():
        if key not in options:
            _raw = d["cpp_type"].replace("ConfigOption", "")
            tname = TYPE_MAP.get(_raw) or _snake(_raw)
            options[key] = {"type": tname, "scope": d["scope"]}

    payload = {
        "_meta": {
            "generator": "printsmith/tools/gen_schema.py",
            "source_hpp": os.path.relpath(hpp, args.orca_root).replace("\\", "/"),
            "source_cpp": os.path.relpath(cpp, args.orca_root).replace("\\", "/"),
            "split_opsupscan": None,
            "count": len(options),
            "scopes": sorted({s for o in options.values() for s in o.get("scope", [])}),
        },
        "options": dict(sorted(options.items())),
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1, sort_keys=False)

    by_scope: Dict[str, int] = {}
    for o in options.values():
        for s in o.get("scope") or ["<none>"]:
            by_scope[s] = by_scope.get(s, 0) + 1
    print(f"wrote {args.out}: {len(options)} options, by scope {by_scope}")
    missing_scope = sum(1 for o in options.values() if not o.get("scope"))
    print(f"options without known scope: {missing_scope}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
