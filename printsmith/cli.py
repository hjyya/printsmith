"""Command line front-end: ``python -m printsmith build part.3mf``."""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import List, Optional

from . import __version__, batch, pipeline, report, threemf, verify
from .profiles import PresetLibrary
from .schema import ParamSchema, truthy


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--material", help="覆盖材料判定，例如 PLA / PETG / ABS / ASA / PA-CF / TPU")
    p.add_argument("--machine", help="机型预设名（默认 Snapmaker U1 (0.4 nozzle)）")
    p.add_argument("--process", help="工艺预设名（默认 0.20mm Standard @Snapmaker U1）")
    p.add_argument("--filament", action="append", help="耗材预设名，可重复（多色/多材料）")
    p.add_argument("--json", action="store_true", help="输出 JSON，便于程序消费")


def _parse_set(items: Optional[List[str]]) -> dict:
    """Turn ``--set key=value`` pairs into a mapping with plausible types."""
    out: dict = {}
    for item in items or []:
        key, sep, raw = item.partition("=")
        if not sep or not key.strip():
            raise SystemExit(f"--set 需要 KEY=VALUE 形式，收到：{item!r}")
        out[key.strip()] = _coerce(raw.strip())
    return out


def _coerce(text: str):
    low = text.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if text.endswith("%"):
        return text
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="printsmith",
        description="面向 Agent 的 3MF 打印方案工具：分析模型、按 Snapmaker U1 特性调参、"
                    "输出可直接切片的 3MF。",
    )
    ap.add_argument("--version", action="version", version=f"printsmith {__version__}")
    sub = ap.add_subparsers(dest="cmd")

    b = sub.add_parser("build", help="分析 + 调参 + 写出可直接切片的 3MF（默认命令）")
    b.add_argument("input", help="输入文件：.3mf / .stl / .obj")
    b.add_argument("-o", "--output", help="输出 3MF 路径")
    b.add_argument("--out-dir", help="输出目录（报告、切片结果都放这里）")
    b.add_argument("--mode", default="balanced", choices=["quality", "balanced", "fast"],
                   help="策略：quality 质量优先 / balanced 均衡 / fast 速度优先")
    b.add_argument("--no-slice", action="store_true", help="不调用 Orca 试切片（更快，但少了验证）")
    b.add_argument("--no-canonicalize", action="store_true",
                   help="不让 Orca 重新保存一遍工程（默认会，用于补全内部配置键）")
    b.add_argument("-s", "--set", action="append", metavar="KEY=VALUE",
                   help="手动指定参数，优先级最高，可重复。例如 "
                        "--set outer_wall_speed=80 --set support_type=tree "
                        "--set Cube.brim_width=8")
    _add_common(b)

    bt = sub.add_parser("batch", help="批量处理一个目录（或单个文件）：逐个分析调参、写 3MF")
    bt.add_argument("inputs", nargs="+", help="目录或文件，可给多个")
    bt.add_argument("--out-dir", help="输出目录（默认 <输入目录>/output）")
    bt.add_argument("--inplace", action="store_true",
                    help="覆盖原 3MF（自动备份为 .bak）；STL/OBJ 写到同目录同名 3MF")
    bt.add_argument("--no-backup", action="store_true", help="--inplace 时不备份（不推荐）")
    bt.add_argument("-r", "--recursive", action="store_true", help="递归扫描子目录")
    bt.add_argument("--mode", default="balanced", choices=["quality", "balanced", "fast"])
    bt.add_argument("--no-slice", action="store_true", help="不试切片（更快）")
    bt.add_argument("--no-canonicalize", action="store_true", help="不让 Orca 重存补全配置键")
    bt.add_argument("-s", "--set", action="append", metavar="KEY=VALUE",
                   help="对每个文件统一指定的参数，可重复")
    _add_common(bt)

    a = sub.add_parser("analyze", help="只体检，不写文件")
    a.add_argument("input", help="输入文件：.3mf / .stl / .obj")
    a.add_argument("--mode", default="balanced", choices=["quality", "balanced", "fast"])
    _add_common(a)

    v = sub.add_parser("verify", help="用本机 Orca 无头切片一个 3MF，回报统计与配置回显")
    v.add_argument("input", help="3MF 文件")
    v.add_argument("--out-dir", help="切片输出目录")
    v.add_argument("--json", action="store_true")

    i = sub.add_parser("info", help="环境自检：Orca 可执行文件、预设库、参数目录")
    i.add_argument("--json", action="store_true")

    st = sub.add_parser("setup", help="固化本机环境：把探测到的 Python/Orca 路径写成 printsmith.local.bat")
    st.add_argument("--write-local", action="store_true",
                    help="在当前目录生成 printsmith.local.bat（Windows 启动器会自动读取）")
    st.add_argument("--json", action="store_true")

    p = sub.add_parser("params", help="查询参数是否合法、取值范围（给 Agent 用）")
    p.add_argument("keys", nargs="*", help="要查询的参数名；留空则列出所有 support_* 参数")
    p.add_argument("--scope", help="按作用域过滤：print / object / region")
    p.add_argument("--json", action="store_true")
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        build_parser().print_help()
        return 2
    if argv[0] not in {"build", "batch", "analyze", "verify", "info", "params", "setup",
                       "-h", "--help", "--version"}:
        argv.insert(0, "build")
    args = build_parser().parse_args(argv)

    if args.cmd == "build":
        return _cmd_build(args)
    if args.cmd == "batch":
        return _cmd_batch(args)
    if args.cmd == "analyze":
        return _cmd_analyze(args)
    if args.cmd == "verify":
        return _cmd_verify(args)
    if args.cmd == "info":
        return _cmd_info(args)
    if args.cmd == "setup":
        return _cmd_setup(args)
    if args.cmd == "params":
        return _cmd_params(args)
    build_parser().print_help()
    return 2


# ----------------------------------------------------------------------- commands
def _cmd_build(args) -> int:
    res = pipeline.run(
        args.input, args.output, material=args.material, mode=args.mode,
        machine=args.machine, process=args.process, filaments=args.filament,
        do_slice=not args.no_slice, out_dir=args.out_dir,
        canonicalize=not args.no_canonicalize,
        overrides=_parse_set(args.set),
    )
    if args.json:
        print(json.dumps(res.summary(), ensure_ascii=False, indent=2))
        return 0 if res.ok else 1
    if not res.ok:
        print(f"✗ {res.error}", file=sys.stderr)
        return 1
    _print_build_summary(res)
    return 0


def _cmd_batch(args) -> int:
    def on_start(i: int, total: int, src: str) -> None:
        print(f"[{i}/{total}] {os.path.basename(src)} ... ", end="", flush=True)

    def on_done(i: int, total: int, item) -> None:
        if item.ok:
            tail = f"{item.grams:.1f} g / {item.print_time}" if item.grams else "未试切片"
            print(f"✓ {tail}")
        else:
            first = (item.error or "未知错误").splitlines()[0]
            print(f"✗ {first}")

    res = batch.run(
        args.inputs, out_dir=args.out_dir, inplace=args.inplace,
        backup=not args.no_backup, recursive=args.recursive, mode=args.mode,
        material=args.material, machine=args.machine, process=args.process,
        filaments=args.filament, overrides=_parse_set(args.set),
        do_slice=not args.no_slice, canonicalize=not args.no_canonicalize,
        on_start=None if args.json else on_start,
        on_done=None if args.json else on_done,
    )
    if args.json:
        print(json.dumps(res.summary(), ensure_ascii=False, indent=2))
        return 0 if res.ok else 1

    if not res.items:
        print("✗ 没有找到可处理的模型（支持 .3mf / .stl / .obj）")
        for s in res.skipped:
            print(f"  · {s}")
        return 1

    for s in res.skipped:
        print(f"  · 跳过 {s}")

    print()
    if res.inplace:
        print(f"输出方式：覆盖原文件{'（已备份 .bak）' if not args.no_backup else '（未备份）'}")
    else:
        print(f"输出目录：{res.out_dir}")
    print(f"结果：{res.ok_count} 成功 / {len(res.failed)} 失败，共 {len(res.items)} 个，"
          f"用时 {res.seconds:.1f}s")

    rows = [i for i in res.items if i.ok]
    if rows:
        print("\n成功：")
        for i in rows:
            print(f"  ✓ {os.path.basename(i.source)} → {i.output}")
            if i.note and i.note != "另存":
                print(f"    {i.note}")
            if i.backup:
                print(f"    备份：{i.backup}")
            if i.report_md:
                print(f"    报告：{i.report_md}")
    for i in res.failed:
        print(f"\n失败：{i.source}")
        print(f"  {(i.error or '未知错误').splitlines()[0]}")
    return 0 if res.ok else 1


def _cmd_analyze(args) -> int:
    res = pipeline.analyze_only(args.input, material=args.material, machine=args.machine,
                               process=args.process, filaments=args.filament)
    if args.json:
        print(json.dumps(res.summary(), ensure_ascii=False, indent=2))
        return 0
    print(f"模型：{os.path.basename(res.source)}　基线：{res.base_note}\n")
    for a in res.analyses:
        print(f"▸ {a.name}  {a.size[0]:.1f}×{a.size[1]:.1f}×{a.size[2]:.1f} mm"
              f"　体积 {a.volume / 1000:.1f} cm³　壳体 {a.shell_count}")
        print(f"  贴床 {a.bed_contact_area:.0f} mm²　悬空需支撑 {a.overhang_area_critical:.0f} mm²"
              f"　倾倒角 {a.tipping_angle_deg:.0f}°　最薄 {a.min_wall_proxy:.1f} mm")
        if a.bridge_count:
            print(f"  桥接 {a.bridge_count} 处（约 {a.bridge_area:.0f} mm²，不需要支撑）")
        for w in a.warnings:
            print(f"  ⚠ {w}")
    if res.plan:
        print("\n建议：")
        for d in res.plan.decisions:
            print(f"  {d.key} = {d.value}   ← {d.reason}")
        for w in res.plan.warnings:
            print(f"  ⚠ {w}")
    return 0


def _cmd_verify(args) -> int:
    out = args.out_dir or os.path.join(os.path.dirname(os.path.abspath(args.input)), "verify")
    sl = verify.slice_project(args.input, out)
    payload = {"ok": sl.ok, "error": sl.error, "stats": sl.stats, "gcode": sl.gcode_path,
               "seconds": round(sl.seconds, 2)}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if sl.ok else 1
    if not sl.ok:
        print(f"✗ {sl.error}", file=sys.stderr)
        return 1
    print("✓ 切片成功")
    for k, v in sl.stats.items():
        print(f"  {k}: {v}")
    print(f"  G-code: {sl.gcode_path}")
    print(f"  切片耗时: {sl.seconds:.1f}s")
    return 0


def _cmd_info(args) -> int:
    exe = verify.find_exe()
    lib = PresetLibrary()
    sch = ParamSchema()
    info = {
        "version": __version__,
        "python": sys.version.split()[0],
        "orca_exe": exe,
        "orca_profiles": lib.root,
        "param_catalog": {
            "options": len(sch.options),
            "generated_from": sch.meta.get("source_cpp", ""),
        },
        "u1": {
            "machine": lib.find_u1()[0],
            "process": lib.find_u1()[1],
            "filament": lib.find_u1()[2],
            "machines": [n for n in lib.names("machine") if "U1" in n],
            "process_count": len([n for n in lib.names("process") if "U1" in n]),
            "filament_count": len([n for n in lib.names("filament") if "@U1" in n]),
        },
    }
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    print(f"printsmith {info['version']}  (Python {info['python']})")
    print(f"Orca 可执行文件 : {exe or '未找到（设置 PRINTSMITH_ORCA_EXE）'}")
    print(f"预设库         : {lib.root}")
    print(f"参数目录       : {info['param_catalog']['options']} 个选项，来自 {info['param_catalog']['generated_from']}")
    print(f"U1 机型        : {', '.join(info['u1']['machines'])}")
    print(f"U1 工艺预设    : {info['u1']['process_count']} 个　耗材预设：{info['u1']['filament_count']} 个")
    return 0


def _cmd_setup(args) -> int:
    """Freeze the paths found on this machine into ``printsmith.local.bat``."""
    from . import envsetup

    snap = envsetup.snapshot()
    payload = dict(snap, local_file="")
    if args.write_local:
        try:
            payload["local_file"] = envsetup.write_local_bat(os.getcwd())
        except OSError as exc:
            payload["error"] = f"写入 printsmith.local.bat 失败：{exc}"

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if not payload.get("error") else 1

    print(f"Python        : {payload['python']}  ({payload['python_version']})")
    print(f"Orca 可执行文件 : {snap['orca_exe'] or '未找到（只生成 3MF，跳过试切片）'}")
    print(f"Orca 预设库     : {snap['orca_profiles'] or '未找到（必需，否则无法解析机台/工艺预设）'}")
    if payload["local_file"]:
        print(f"\n✓ 已固化到 {payload['local_file']}")
        print("  以后双击启动器会自动读取它；换机器时删掉重新生成即可。")
    else:
        print("\n加 --write-local 可把上面的路径写成 printsmith.local.bat")
    if payload.get("error"):
        print(f"\n✗ {payload['error']}")
        return 1
    if not snap["orca_profiles"]:
        print("\n⚠ 缺预设库：设置 PRINTSMITH_ORCA_PROFILES 或把 Orca 的 resources/profiles 放到旁边。")
        return 1
    return 0


def _cmd_params(args) -> int:
    sch = ParamSchema()
    keys = args.keys or [k for k in sch.options if k.startswith("support_")]
    out = {}
    for k in keys:
        opt = sch.get(k)
        if not opt:
            out[k] = {"exists": False, "suggest": sch.suggest(k)}
            continue
        out[k] = {
            "exists": True,
            "type": opt.get("type"),
            "scope": opt.get("scope"),
            "enum": opt.get("enum"),
            "min": opt.get("min"),
            "max": opt.get("max"),
            "default": opt.get("default"),
            "label": opt.get("label"),
        }
    if args.scope:
        out = {k: v for k, v in out.items() if v.get("exists") and args.scope in (v.get("scope") or [])}
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    for k, v in out.items():
        if not v.get("exists"):
            print(f"{k}: 不存在" + (f"（你是不是想写 {v['suggest']}？）" if v.get("suggest") else ""))
            continue
        extra = []
        if v.get("enum"):
            extra.append("可选: " + ", ".join(map(str, v["enum"][:12])))
        if v.get("min") is not None or v.get("max") is not None:
            extra.append(f"范围: {v.get('min')}..{v.get('max')}")
        print(f"{k} [{v['type']}] scope={v.get('scope')} " + "  ".join(extra))
    return 0


def _print_build_summary(res) -> None:
    print(f"✓ 已生成 {res.output}")
    print(f"  基线：{res.base_note}")
    if res.plan:
        p = res.plan
        print(f"  材料：{p.material}　策略：{p.mode}　决策 {len(p.decisions)} 项")
        on = truthy(p.print_settings.get("enable_support"))
        sup = "开" if on else "关"
        stype = p.print_settings.get("support_type", "-") if on else "-"
        print(f"  支撑：{sup} ({stype})"
              f"　brim：{p.print_settings.get('brim_width')}mm"
              f"　墙数：{p.print_settings.get('wall_loops')}"
              f"　填充：{p.print_settings.get('sparse_infill_density')}"
              f"　层高：{p.print_settings.get('layer_height', '预设')}")
        for w in p.warnings:
            print(f"  ⚠ {w}")
    if res.slice_result:
        if res.slice_result.ok:
            s = res.slice_result.stats
            print(f"  ✓ 试切片通过：{s.get('filament_g', 0):.2f} g / {s.get('print_time', '?')}"
                  f"，参数校验 {'全部生效' if not res.config_problems else f'{len(res.config_problems)} 项不一致'}")
        else:
            print(f"  ✗ 试切片失败：{res.slice_result.error.splitlines()[0]}")
    if res.report_md:
        print(f"  报告：{res.report_md}")
        print(f"  计划：{res.plan_json}")


if __name__ == "__main__":
    raise SystemExit(main())
