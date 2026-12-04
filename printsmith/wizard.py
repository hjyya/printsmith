"""Interactive console wizard behind the double-clickable ``printsmith.bat``.

Why a Python wizard instead of an all-batch menu: cmd.exe mis-parses multi-byte
characters in a batch file (jumping labels, eating the first bytes of a line), so a
Chinese .bat menu is only reliable when the whole file is ASCII.  The launcher is
therefore a tiny ASCII stub; everything the user reads and types lives here.

Menu:
    1  优化单个模型
    2  批量优化一个文件夹
    3  环境自检
    4  固化当前环境
    0  退出
"""

from __future__ import annotations

import os
import sys
from typing import List, Optional

from . import batch, envsetup
from .profiles import find_profiles_root
from .schema import ParamSchema

RULE = "=" * 62
THIN = "-" * 62


# --------------------------------------------------------------------------- io
def _clear() -> None:
    if os.name == "nt":
        os.system("cls")
    else:
        os.system("clear")


def _ask(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        return ""


def _pause(text: str = "按回车返回主菜单...") -> None:
    _ask(f"\n{text}")


def _clean(text: str) -> str:
    """Accept a dragged path (quoted, sometimes with trailing space) verbatim."""
    s = (text or "").strip()
    while len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1].strip()
    s = s.replace('"', "").strip()
    return os.path.expanduser(s)


def _human_size(path: str) -> str:
    try:
        n = os.path.getsize(path)
    except OSError:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return ""


# --------------------------------------------------------------------------- menu
def _header() -> None:
    from . import __version__
    from . import verify

    print(RULE)
    print(f"   printsmith {__version__}   ·   Snapmaker U1 打印参数自动优化")
    print(RULE)
    print()
    exe = verify.find_exe()
    if exe:
        print(f"   Orca : {exe}")
    else:
        print("   Orca : 未找到（仍可生成 3MF，但没有试切片自证）")
    print(f"   Python: {sys.version.split()[0]}  ({sys.executable})")
    print()


def main(argv: Optional[List[str]] = None) -> int:
    # 不 chdir：用户从任意目录启动时，相对路径应相对启动目录解析；
    # 启动器自己已经 cd 到本目录，所以 local.bat 仍会写在正确的位置。
    while True:
        _clear()
        _header()
        print("   [1] 优化单个模型")
        print("   [2] 批量优化一个文件夹")
        print("   [3] 环境自检")
        print("   [4] 固化当前环境（生成 printsmith.local.bat）")
        print("   [0] 退出")
        print()
        pick = _ask("请输入编号后回车: ").strip()
        if pick == "1":
            _single()
        elif pick == "2":
            _folder()
        elif pick == "3":
            _env_check()
        elif pick == "4":
            _freeze()
        elif pick == "0" or pick == "":
            _clear()
            print("已退出。")
            return 0
        else:
            continue


# --------------------------------------------------------------------------- flows
def _single() -> None:
    _clear()
    print("--- 优化单个模型 ---")
    print()
    print("   支持 .3mf / .stl / .obj。")
    print("   最省事：把文件直接拖进这个窗口，回车即可（引号会自动去掉）。")
    print()
    raw = _ask("模型路径: ")
    path = _clean(raw)
    if not path:
        return
    if os.path.isdir(path):
        print("\n[!] 这是一个文件夹，请用菜单 [2] 做批量处理。")
        _pause()
        return
    if not os.path.isfile(path):
        print(f"\n[!] 找不到这个文件：{path}")
        _pause()
        return
    ext = os.path.splitext(path)[1].lower()
    if ext not in batch.MODEL_EXTS:
        print(f"\n[!] 不支持 {ext or '这种'} 格式，只认 .3mf / .stl / .obj。")
        if ext in (".step", ".stp"):
            print("    STEP 请先在 Snapmaker Orca 里另存为 3MF。")
        _pause()
        return
    _process(path)


def _folder() -> None:
    _clear()
    print("--- 批量优化一个文件夹 ---")
    print()
    print("   处理该文件夹下的 .3mf / .stl / .obj（不递归子目录）。")
    print("   也可以把文件夹直接拖进窗口。")
    print()
    raw = _ask("文件夹路径: ")
    path = _clean(raw)
    if not path:
        return
    if not os.path.isdir(path):
        print(f"\n[!] 找不到这个文件夹：{path}")
        _pause()
        return
    found, skipped = batch.collect([path])
    print()
    if not found:
        print("[!] 这个文件夹里没有可处理的模型。")
        for s in skipped:
            print(f"    · {s}")
        _pause()
        return
    print(f"   找到 {len(found)} 个模型：")
    for f in found[:12]:
        print(f"     · {os.path.basename(f)}")
    if len(found) > 12:
        print(f"     ... 另外 {len(found) - 12} 个")
    for s in skipped:
        print(f"   （跳过）{s}")
    _process(path)


def _choose_mode(target: str) -> Optional[bool]:
    """Return True for in-place, False for output/, None to go back."""
    is_single_3mf = os.path.isfile(target) and target.lower().endswith(".3mf")
    _clear()
    print("--- 选择输出方式 ---")
    print()
    print(f"   目标：{target}")
    print()
    print("   [1] 覆盖原文件")
    if is_single_3mf:
        print("       原 3MF 会先备份成 <名字>.3mf.bak，可随时还原")
    else:
        print("       .3mf 会先备份 .bak；.stl/.obj 生成同目录同名 3MF（不动原文件）")
        print("       若同名 3MF 已存在，会自动改名为 <名字>_tuned.3mf，不覆盖你的文件")
    print()
    print("   [2] 另存到 output 文件夹")
    print("       在模型所在目录建 output，输出 <名字>_tuned.3mf，原文件不动")
    print()
    print("   [0] 返回主菜单")
    print()
    pick = _ask("请选择: ").strip()
    if pick == "1":
        return True
    if pick == "2":
        return False
    return None


def _process(target: str) -> None:
    inplace = _choose_mode(target)
    if inplace is None:
        return
    _clear()
    print(RULE)
    print("   确认")
    print(RULE)
    print()
    print(f"   输入：{target}")
    print(f"   方式：{'覆盖原文件' if inplace else '另存到 output 文件夹'}")
    print()
    print("   将自动决定：支撑 / brim / 墙数 / 填充 / 层高 / 速度，")
    print("   并用本机 Orca 试切片，回报耗材与时间。")
    print()
    go = _ask("开始？直接回车=开始，输入 N=取消: ").strip().lower()
    if go == "n":
        return
    print()

    def on_start(i: int, total: int, src: str) -> None:
        print(f"[{i}/{total}] {os.path.basename(src)} ... ", end="", flush=True)

    def on_done(i: int, total: int, item: batch.BatchItem) -> None:
        if item.ok:
            tail = f"{item.grams:.1f} g / {item.print_time}" if item.grams else "已生成（未试切片）"
            print(f"✓ {tail}")
        else:
            print(f"✗ {(item.error or '未知错误').splitlines()[0]}")

    try:
        res = batch.run([target], inplace=inplace, on_start=on_start, on_done=on_done)
    except KeyboardInterrupt:
        print("\n\n[!] 已中断。已生成的产物不会被删除。")
        _pause()
        return
    _print_result(res)
    _pause()


def _print_result(res: batch.BatchResult) -> None:
    print()
    print(THIN)
    for s in res.skipped:
        print(f"  跳过：{s}")
    if not res.inplace:
        print(f"  输出目录：{res.out_dir}")
    print(f"  结果：{res.ok_count} 成功 / {len(res.failed)} 失败，"
          f"共 {len(res.items)} 个，用时 {res.seconds:.1f}s")
    print(THIN)
    for item in res.items:
        if item.ok:
            print(f"\n  ✓ {os.path.basename(item.source)}")
            print(f"    产物：{item.output}")
            print(f"    大小：{_human_size(item.output)}")
            if item.note and item.note not in ("另存", "覆盖原文件"):
                print(f"    说明：{item.note}")
            if item.backup:
                print(f"    备份：{item.backup}")
            if item.report_md:
                print(f"    报告：{item.report_md}")
        else:
            print(f"\n  ✗ {os.path.basename(item.source)}")
            print(f"    原因：{(item.error or '未知错误').splitlines()[0]}")


# --------------------------------------------------------------------------- env
def _env_check() -> None:
    _clear()
    print("--- 环境自检 ---")
    print()
    snap = envsetup.snapshot()
    print(f"   Python      : {snap['python']}  ({snap['python_version']})")
    print(f"   Orca 可执行 : {snap['orca_exe'] or '未找到'}")
    print(f"   Orca 预设库 : {snap['orca_profiles'] or '未找到（必需）'}")
    try:
        schema = ParamSchema()
        print(f"   参数白名单 : {len(schema.options)} 项"
              f"（来自 {os.path.basename(schema.meta.get('source_cpp', '?'))}）")
    except Exception as exc:  # noqa: BLE001 - 自检要给出原因而不是崩
        print(f"   参数白名单 : 读取失败 {exc}")

    try:
        from .profiles import PresetLibrary

        lib = PresetLibrary()
        mach, proc, fil = lib.find_u1()
        print(f"   U1 预设     : {mach}")
        print(f"                 {proc}")
        print(f"                 {fil}")
        print(f"                 工艺 {len([n for n in lib.names('process') if 'U1' in n])} 个 / "
              f"耗材 {len([n for n in lib.names('filament') if '@U1' in n])} 个")
    except Exception as exc:  # noqa: BLE001
        print(f"   U1 预设     : 读取失败 {exc}")

    print()
    if not snap["orca_exe"]:
        print("   提示：没有 Orca 只是少了「试切片自证」，3MF 与报告仍会正常生成。")
        print("   装好 Orca 后用菜单 [4] 固化路径即可。")
    if not snap["orca_profiles"]:
        print("   ⚠ 预设库是必需的：没有它无法解析机台/工艺/耗材基线。")
        print("     设置 PRINTSMITH_ORCA_PROFILES 指向 Orca 的 resources/profiles。")
    _pause()


def _freeze() -> None:
    _clear()
    print("--- 固化当前环境 ---")
    print()
    print("   把本机探测到的 Python / Orca / 预设库路径写入 printsmith.local.bat，")
    print("   以后双击启动器会自动读取；换机器时删掉重新生成一次即可。")
    print()
    snap = envsetup.snapshot()
    print(f"   Orca 可执行 : {snap['orca_exe'] or '未找到'}")
    print(f"   Orca 预设库 : {snap['orca_profiles'] or '未找到'}")
    print()
    try:
        path = envsetup.write_local_bat(os.getcwd())
        print(f"✓ 已写入 {path}")
        if not snap["orca_exe"]:
            print("\n   （没探测到 Orca，文件里留了注释示例，可手工填路径）")
    except OSError as exc:
        print(f"✗ 写入失败：{exc}")
    _pause()


if __name__ == "__main__":
    raise SystemExit(main())
