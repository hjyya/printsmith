"""Batch front-end tests: scanning rules, output naming, in-place safety.

Run:  python tests/test_batch.py        (no slicing, ~2s)
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from printsmith import batch, threemf  # noqa: E402

MODELS = os.path.join(HERE, "models")
results = []


def _object_count(path: str) -> int:
    try:
        return len(threemf.load_model(path).objects)
    except Exception:  # noqa: BLE001 - 读不回来就是失败，交给断言
        return 0


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, cond, detail))
    print(f"  {'OK  ' if cond else 'FAIL'} {name}" + (f"  ({detail})" if detail else ""))


def prepare(tmp: str) -> str:
    """A folder with two models, one already-tuned product and an output/ dir."""
    work = os.path.join(tmp, "models")
    os.makedirs(os.path.join(work, "output"), exist_ok=True)
    os.makedirs(os.path.join(work, "sub"), exist_ok=True)
    shutil.copyfile(os.path.join(MODELS, "cube.stl"), os.path.join(work, "cube.stl"))
    shutil.copyfile(os.path.join(MODELS, "wedge.stl"), os.path.join(work, "wedge.stl"))
    # a previous product must never be re-processed
    shutil.copyfile(os.path.join(MODELS, "cube.stl"), os.path.join(work, "old_tuned.stl"))
    # neither must anything already inside output/
    shutil.copyfile(os.path.join(MODELS, "cube.stl"), os.path.join(work, "output", "x.stl"))
    # a nested file, only picked up with recursive=True
    shutil.copyfile(os.path.join(MODELS, "cube.stl"), os.path.join(work, "sub", "nested.stl"))
    return work


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="ps_batch_")
    try:
        work = prepare(tmp)

        # --- scanning -------------------------------------------------------
        found, _ = batch.collect([work])
        names = sorted(os.path.basename(p) for p in found)
        check("扫描：找到 2 个模型", len(found) == 2, str(names))
        check("扫描：跳过 _tuned 产物", "old_tuned.stl" not in names)
        check("扫描：跳过 output 目录", "x.stl" not in names)
        check("扫描：默认不递归", "nested.stl" not in names)

        found_r, _ = batch.collect([work], recursive=True)
        check("扫描：递归可选", any(p.endswith("nested.stl") for p in found_r),
              f"{len(found_r)} 个")

        check("扫描：带引号和空格的路径可用",
              len(batch.collect([f'  "{os.path.join(work, "cube.stl")}"  '])[0]) == 1)

        # --- 另存模式 -------------------------------------------------------
        out = os.path.join(tmp, "out")
        res = batch.run([work], out_dir=out, do_slice=False, canonicalize=False)
        check("另存：全部成功", res.ok_count == 2, f"{res.ok_count}/2")
        check("另存：产物落在 output 目录", all(os.path.dirname(i.output) == out for i in res.items))
        check("另存：文件名带 _tuned",
              sorted(os.path.basename(i.output) for i in res.items)
              == ["cube_tuned.3mf", "wedge_tuned.3mf"])
        check("另存：每个文件独立报告目录",
              len({os.path.dirname(i.report_md) for i in res.items}) == 2)
        check("另存：原文件未被动",
              os.path.getsize(os.path.join(work, "cube.stl")) ==
              os.path.getsize(os.path.join(MODELS, "cube.stl")))

        # --- 覆盖模式：3MF 备份 + 不覆盖用户同名文件 ------------------------
        ip = prepare(os.path.join(tmp, "ip"))
        # 一个正常命名的 3MF 输入（会被原地覆盖 + 备份）
        shutil.copyfile(os.path.join(out, "cube_tuned.3mf"), os.path.join(ip, "model.3mf"))
        # 与 cube.stl 同名的 3MF：STL 的产物必须让路，不能把用户文件顶掉
        shutil.copyfile(os.path.join(out, "cube_tuned.3mf"), os.path.join(ip, "cube.3mf"))
        res2 = batch.run([ip], inplace=True, do_slice=False, canonicalize=False)
        by_src = {os.path.basename(i.source): i for i in res2.items}
        check("覆盖：3MF 生成 .bak 备份",
              bool(by_src["model.3mf"].backup) and os.path.exists(by_src["model.3mf"].backup))
        check("覆盖：备份内容与原始一致",
              os.path.getsize(by_src["model.3mf"].backup) ==
              os.path.getsize(os.path.join(out, "cube_tuned.3mf")))
        check("覆盖：STL 产物不与同名 3MF 撞名",
              os.path.basename(by_src["cube.stl"].output) == "cube_tuned.3mf",
              os.path.basename(by_src["cube.stl"].output))
        check("覆盖：同名 3MF 本身仍被保留",
              os.path.normcase(by_src["cube.3mf"].output) ==
              os.path.normcase(os.path.join(ip, "cube.3mf")))
        check("覆盖：STL 本身未被改动",
              os.path.getsize(os.path.join(ip, "cube.stl")) ==
              os.path.getsize(os.path.join(MODELS, "cube.stl")))

        # --- 覆盖模式：同目录 .3mf + 同名 .stl 不互相踩 --------------------
        clash = os.path.join(tmp, "clash")
        os.makedirs(clash)
        shutil.copyfile(os.path.join(out, "cube_tuned.3mf"), os.path.join(clash, "part.3mf"))
        shutil.copyfile(os.path.join(MODELS, "cube.stl"), os.path.join(clash, "part.stl"))
        res3 = batch.run([clash], inplace=True, do_slice=False, canonicalize=False)
        outs = {os.path.basename(i.source): i.output for i in res3.items}
        check("同名：两个输入产出不同文件",
              os.path.normcase(outs["part.3mf"]) != os.path.normcase(outs["part.stl"]),
              f"{os.path.basename(outs['part.3mf'])} / {os.path.basename(outs['part.stl'])}")
        check("同名：两个产物都可作为模型读回",
              all(_object_count(p) > 0 for p in outs.values()))

        # --- 空目录 ---------------------------------------------------------
        empty = os.path.join(tmp, "empty")
        os.makedirs(empty)
        res4 = batch.run([empty], do_slice=False, canonicalize=False)
        check("空目录：不报错、0 个任务", len(res4.items) == 0 and not res4.ok)

        # --- 不存在的路径 ---------------------------------------------------
        _, skipped = batch.collect([os.path.join(tmp, "nope.3mf")])
        check("缺路径：给出跳过原因", bool(skipped) and "不存在" in skipped[0])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    failed = [r for r in results if not r[1]]
    print(f"\n总计: {len(results) - len(failed)} OK / {len(failed)} FAIL")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
