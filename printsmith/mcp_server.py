"""MCP server (stdio, newline-delimited JSON-RPC) exposing printsmith to agents.

Run it from an MCP client config:

    {"mcpServers": {"printsmith": {"command": "python", "args": ["-m", "printsmith.mcp_server"],
                                   "cwd": "/absolute/path/to/printsmith"}}}

Tools
-----
``analyze_model``    geometry + printability report, no file written
``optimize_model``   the main tool: analyse -> decide -> write a slice-ready 3MF
``batch_models``     same thing for a whole folder, with per-file results
``verify_model``     slice an existing 3MF headless, report stats and effective config
``slice_model``      slice and return the G-code path + material/time
``list_presets``     machine / process / filament presets available for the U1
``describe_params``  ask whether a setting is legal, its type, range and enum values

Every tool answers with a single text block containing JSON, so an agent can parse it
directly.  Errors are reported as JSON-RPC errors, never as a traceback on stdout.
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from typing import Any, Dict, List, Optional

from . import __version__, pipeline, verify
from .profiles import PresetLibrary
from .schema import ParamSchema

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "printsmith", "version": __version__}

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "analyze_model",
        "description": (
            "分析一个 3MF/STL/OBJ 模型的可打印性：尺寸、体积、贴床面积、真正悬空的朝下面积、"
            "桥接、倾倒角、最薄处、壳体数量，并给出是否需要支撑/brim 的结论与参数建议。不写文件。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "模型文件绝对路径（.3mf/.stl/.obj）"},
                "material": {"type": "string", "description": "覆盖材料判定，如 PLA/PETG/ABS/ASA/PA-CF/TPU"},
                "machine": {"type": "string", "description": "机型预设名，默认 Snapmaker U1 (0.4 nozzle)"},
                "process": {"type": "string", "description": "工艺预设名，默认 0.20mm Standard @Snapmaker U1"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "optimize_model",
        "description": (
            "核心工具：读取模型 → 按 Snapmaker U1 的机器特性与合法参数自动决策（支撑、brim、"
            "墙数、填充、速度、冷却、换色/擦料塔等）→ 输出一个内嵌完整打印配置、"
            "用 Snapmaker Orca 打开即可切片打印的 3MF，并（默认）用本机 Orca 无头试切片验证。"
            "返回输出路径、报告路径、决策列表与切片统计。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "输入模型绝对路径（.3mf/.stl/.obj）"},
                "output": {"type": "string", "description": "输出 3MF 路径；不填则放在 <输入目录>/<名字>_printsmith/"},
                "out_dir": {"type": "string", "description": "报告与切片结果目录"},
                "material": {"type": "string", "description": "PLA/PETG/ABS/ASA/PA-CF/TPU 等"},
                "mode": {"type": "string", "enum": ["quality", "balanced", "fast"], "description": "策略，默认 balanced"},
                "slice_check": {"type": "boolean", "description": "是否试切片验证，默认 true"},
                "canonicalize": {"type": "boolean",
                                 "description": "是否让 Orca 重存一遍工程以补全内部配置键，默认 true"},
                "machine": {"type": "string"},
                "process": {"type": "string"},
                "filaments": {"type": "array", "items": {"type": "string"},
                              "description": "耗材预设名列表，多色/多材料时按顺序给"},
                "overrides": {
                    "type": "object",
                    "additionalProperties": True,
                    "description": (
                        "手动指定要改的参数，优先级高于自动决策。键用 Orca 参数名，"
                        "或用 '对象名.参数名' 只改某个对象；值按人的写法给即可"
                        "（80 / \"15%\" / \"tree\" / true / [\"0.4\"]）。"
                        "键或取值不合法会直接报错并列出原因，不会静默忽略。"
                    ),
                },
            },
            "required": ["path"],
        },
    },
    {
        "name": "batch_models",
        "description": (
            "批量处理：给一个目录（或若干文件），把里面所有 3MF/STL/OBJ 逐个分析调参并输出 3MF。"
            "默认另存到 <目录>/output，也可 inplace 覆盖原 3MF（自动 .bak 备份）。"
            "单个文件失败不会中断整批，返回逐项结果（成功/失败原因/耗材/时间）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {
                    "type": "array", "items": {"type": "string"},
                    "description": "目录或文件绝对路径，可给多个",
                },
                "out_dir": {"type": "string", "description": "输出目录，默认 <输入目录>/output"},
                "inplace": {"type": "boolean", "description": "覆盖原 3MF（先备份 .bak）；默认 false"},
                "recursive": {"type": "boolean", "description": "递归扫描子目录，默认 false"},
                "mode": {"type": "string", "enum": ["quality", "balanced", "fast"]},
                "material": {"type": "string"},
                "machine": {"type": "string"},
                "process": {"type": "string"},
                "filaments": {"type": "array", "items": {"type": "string"}},
                "slice_check": {"type": "boolean", "description": "逐个试切片验证，默认 true"},
                "overrides": {"type": "object", "additionalProperties": True,
                              "description": "对每个文件统一应用的参数覆盖（同 optimize_model）"},
            },
            "required": ["paths"],
        },
    },
    {
        "name": "verify_model",
        "description": "用本机 Snapmaker Orca 无头切片指定 3MF，返回耗材用量、预计时间、层数与 G-code 里的实际配置回显。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "out_dir": {"type": "string"},
                "keys": {"type": "array", "items": {"type": "string"},
                         "description": "想回读的配置键；不填则返回关键项"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "slice_model",
        "description": "只切片，返回 G-code 路径与统计（不改配置、不写 3MF）。",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "out_dir": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "list_presets",
        "description": "列出可用的机型/工艺/耗材预设（默认只列 Snapmaker U1 相关）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["machine", "process", "filament"]},
                "filter": {"type": "string", "description": "名称包含的子串，默认 U1"},
            },
        },
    },
    {
        "name": "describe_params",
        "description": "查询打印参数是否合法：类型、作用域、枚举取值、范围、默认值。写参数前用它确认。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "keys": {"type": "array", "items": {"type": "string"}},
                "scope": {"type": "string", "enum": ["print", "object", "region"], "description": "按作用域过滤"},
            },
        },
    },
]

KEY_CONFIG = [
    "layer_height", "initial_layer_print_height", "wall_loops", "top_shell_layers",
    "bottom_shell_layers", "sparse_infill_density", "sparse_infill_pattern",
    "enable_support", "support_type", "support_threshold_angle", "support_top_z_distance",
    "brim_type", "brim_width", "brim_object_gap", "enable_prime_tower",
    "outer_wall_speed", "inner_wall_speed", "sparse_infill_speed", "travel_speed",
]


# ------------------------------------------------------------------ json-rpc glue
def _send(payload: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _ok(msg_id: Any, result: Dict[str, Any]) -> None:
    _send({"jsonrpc": "2.0", "id": msg_id, "result": result})


def _err(msg_id: Any, code: int, message: str, data: Any = None) -> None:
    err: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    _send({"jsonrpc": "2.0", "id": msg_id, "error": err})


def _text(payload: Any) -> Dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}]}


# ---------------------------------------------------------------------- handlers
def tool_analyze(args: Dict[str, Any]) -> Dict[str, Any]:
    res = pipeline.analyze_only(
        args["path"], material=args.get("material"),
        machine=args.get("machine"), process=args.get("process"),
        filaments=args.get("filaments"),
    )
    if not res.ok:
        raise RuntimeError(res.error or "分析失败")
    payload = res.summary(verbose=False)
    payload["advice"] = [f"{d.key} = {d.value}：{d.reason}" for d in (res.plan.decisions if res.plan else [])]
    return _text(payload)


def tool_optimize(args: Dict[str, Any]) -> Dict[str, Any]:
    res = pipeline.run(
        args["path"], args.get("output"), material=args.get("material"),
        mode=args.get("mode", "balanced"), machine=args.get("machine"),
        process=args.get("process"), filaments=args.get("filaments"),
        do_slice=bool(args.get("slice_check", True)), out_dir=args.get("out_dir"),
        canonicalize=bool(args.get("canonicalize", True)),
        overrides=args.get("overrides"),
    )
    if not res.ok:
        raise RuntimeError(res.error or "生成失败")
    return _text(res.summary(verbose=True))


def tool_batch(args: Dict[str, Any]) -> Dict[str, Any]:
    from . import batch as batch_mod

    res = batch_mod.run(
        args.get("paths") or [], out_dir=args.get("out_dir"),
        inplace=bool(args.get("inplace", False)),
        recursive=bool(args.get("recursive", False)),
        mode=args.get("mode", "balanced"), material=args.get("material"),
        machine=args.get("machine"), process=args.get("process"),
        filaments=args.get("filaments"), overrides=args.get("overrides"),
        do_slice=bool(args.get("slice_check", True)),
    )
    payload = res.summary()
    if not res.items:
        payload["hint"] = "没找到可处理的模型：检查路径，或加 recursive=true 扫子目录"
    return _text(payload)


def tool_verify(args: Dict[str, Any]) -> Dict[str, Any]:
    path = args["path"]
    out = args.get("out_dir") or os.path.join(os.path.dirname(os.path.abspath(path)), "verify")
    sl = verify.slice_project(path, out)
    if not sl.ok:
        raise RuntimeError(sl.error or "切片失败")
    keys = args.get("keys") or KEY_CONFIG
    cfg = {k: sl.config.get(k) for k in keys if k in sl.config}
    return _text({"ok": True, "stats": sl.stats, "gcode": sl.gcode_path,
                  "seconds": round(sl.seconds, 2), "config": cfg})


def tool_slice(args: Dict[str, Any]) -> Dict[str, Any]:
    return tool_verify(args)


def tool_list_presets(args: Dict[str, Any]) -> Dict[str, Any]:
    lib = PresetLibrary()
    kind = args.get("kind", "process")
    needle = args.get("filter", "U1")
    names = [n for n in lib.names(kind) if not needle or needle.lower() in n.lower()]
    return _text({"kind": kind, "count": len(names), "names": names})


def tool_describe_params(args: Dict[str, Any]) -> Dict[str, Any]:
    sch = ParamSchema()
    keys = args.get("keys") or [k for k in sch.options if k.startswith("support_")]
    out: Dict[str, Any] = {}
    for k in keys:
        opt = sch.get(k)
        if not opt:
            out[k] = {"exists": False, "suggest": sch.suggest(k)}
            continue
        entry = {"exists": True, "type": opt.get("type"), "scope": opt.get("scope"),
                 "enum": opt.get("enum"), "min": opt.get("min"), "max": opt.get("max"),
                 "default": opt.get("default"), "label": opt.get("label")}
        if args.get("scope") and args["scope"] not in (opt.get("scope") or []):
            entry["note"] = f"该参数不在 {args['scope']} 作用域"
        out[k] = entry
    return _text(out)


HANDLERS = {
    "analyze_model": tool_analyze,
    "optimize_model": tool_optimize,
    "batch_models": tool_batch,
    "verify_model": tool_verify,
    "slice_model": tool_slice,
    "list_presets": tool_list_presets,
    "describe_params": tool_describe_params,
}


def dispatch(msg: Dict[str, Any]) -> None:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        _ok(msg_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
            "instructions": ("printsmith：把 3MF/STL 变成可直接切片的 Snapmaker U1 打印工程。"
                             "先用 analyze_model 体检，再用 optimize_model 生成，"
                             "最后可用 verify_model 复核。"),
        })
        return
    if method in ("notifications/initialized", "initialized", "notifications/cancelled"):
        return
    if method == "ping":
        _ok(msg_id, {})
        return
    if method == "tools/list":
        _ok(msg_id, {"tools": TOOLS})
        return
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        handler = HANDLERS.get(name or "")
        if not handler:
            _err(msg_id, -32601, f"unknown tool: {name}")
            return
        try:
            _ok(msg_id, handler(args))
        except Exception as exc:  # noqa: BLE001 - reported to the client, not swallowed
            _err(msg_id, -32000, str(exc), {"traceback": traceback.format_exc(limit=4)})
        return

    if msg_id is not None:
        _err(msg_id, -32601, f"method not found: {method}")


def main() -> int:
    # Never write logs to stdout: stdout carries the protocol.
    print(f"printsmith MCP server {__version__} ready", file=sys.stderr, flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            _err(None, -32700, "parse error")
            continue
        if isinstance(msg, list):          # batch
            for item in msg:
                dispatch(item)
        else:
            dispatch(msg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
