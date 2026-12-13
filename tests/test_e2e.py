"""End-to-end test: model -> tuned 3MF -> real headless slice -> config verification.

Run:  python tests/test_e2e.py            (fast: cube + cantilever)
      python tests/test_e2e.py --all      (adds tall_thin + sphere; slower)
"""

from __future__ import annotations

import json
import os
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from printsmith import pipeline, threemf  # noqa: E402
import make_models  # noqa: E402

MODELS_DIR = os.path.join(HERE, "models")
FAST = ["cantilever", "cube"]
SLOW = ["tall_thin", "sphere"]

results = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, cond, detail))
    print(f"  {'OK  ' if cond else 'FAIL'} {name}" + (f"  ({detail})" if detail else ""))


def ensure_models() -> None:
    os.makedirs(MODELS_DIR, exist_ok=True)
    for name, fn in make_models.MODELS.items():
        path = os.path.join(MODELS_DIR, f"{name}.stl")
        if not os.path.exists(path):
            make_models.write_binary_stl(fn(), path)
    cube_path = os.path.join(MODELS_DIR, "cube.stl")
    if not os.path.exists(cube_path):
        m = threemf.Mesh()
        make_models.box(m, 0, 0, 0, 30, 30, 30)
        make_models.write_binary_stl(m, cube_path)


def run_model(name: str) -> None:
    print(f"\n[{name}]")
    path = os.path.join(MODELS_DIR, f"{name}.stl")
    out_dir = os.path.join(HERE, "_e2e", name)
    res = pipeline.run(path, os.path.join(out_dir, f"{name}.3mf"), out_dir=out_dir, do_slice=True)

    check(f"{name}: 生成成功", res.ok, res.error)
    if not res.ok:
        return
    check(f"{name}: 3MF 存在", os.path.exists(res.output))
    check(f"{name}: 报告存在", os.path.exists(res.report_md) and os.path.getsize(res.report_md) > 500)

    with zipfile.ZipFile(res.output) as zf:
        names = set(zf.namelist())
        check(f"{name}: 含 project_settings", "Metadata/project_settings.config" in names)
        check(f"{name}: 含 model_settings", "Metadata/model_settings.config" in names)
        check(f"{name}: 含缩略图", any(n.endswith(".png") for n in names))
        ps = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
        check(f"{name}: printer_settings_id 已写", bool(ps.get("printer_settings_id")), str(ps.get("printer_settings_id")))
        check(f"{name}: filament_settings_id 与 filament_type 等长",
              len(ps.get("filament_settings_id") or []) == len(ps.get("filament_type") or []),
              f"{len(ps.get('filament_settings_id') or [])} vs {len(ps.get('filament_type') or [])}")
        # The GUI keeps only keys listed here and reverts the rest to the system preset;
        # the headless slice below cannot detect a missing entry, so assert it directly.
        diff = ps.get("different_settings_to_system") or []
        check(f"{name}: different_settings_to_system 长度 = 耗材数 + 2",
              len(diff) == len(ps.get("filament_settings_id") or []) + 2, str(len(diff)))
        listed = set(diff[0].split(";")) if diff and diff[0] else set()
        if name == "cantilever":
            check(f"{name}: enable_support 列入 different_settings_to_system",
                  "enable_support" in listed, diff[0] if diff else "<missing>")

    proj = threemf.read_3mf(res.output)
    check(f"{name}: 回读对象数一致", len(proj.objects) == len(res.analyses),
          f"{len(proj.objects)} vs {len(res.analyses)}")
    lo, hi = proj.bbox()
    check(f"{name}: 模型在热床上", lo[2] >= -0.01 and hi[0] <= 271 and hi[1] <= 271,
          f"z_min={lo[2]:.2f} x_max={hi[0]:.1f} y_max={hi[1]:.1f}")

    if res.slice_result is None:
        check(f"{name}: 已切片", False, "no slice result")
        return
    check(f"{name}: 试切片成功", res.slice_result.ok, res.slice_result.error.splitlines()[0] if res.slice_result.error else "")
    if res.slice_result.ok:
        check(f"{name}: 参数全部生效", not res.config_problems,
              "; ".join(f"{k}: {e}!={a}" for k, e, a in res.config_problems[:4]))
        g = res.slice_result.stats.get("filament_g", 0)
        check(f"{name}: 有耗材统计", g and g > 0, f"{g} g")
        with open(res.slice_result.gcode_path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        check(f"{name}: 含打印起始代码", "PRINT_START" in text)


def run_overrides() -> None:
    """Overrides must be applied verbatim, and bad ones must fail loudly."""
    cube = os.path.join(MODELS_DIR, "cube.stl")
    out_dir = os.path.join(HERE, "_e2e", "overrides")
    os.makedirs(out_dir, exist_ok=True)

    res = pipeline.run(cube, os.path.join(out_dir, "ok.3mf"), overrides={
        "wall_loops": 4, "layer_height": 0.24, "support_type": "tree",
    }, do_slice=True, out_dir=out_dir, canonicalize=False)
    check("overrides: 生成成功", res.ok, res.error)
    if res.ok:
        settings = res.summary()["settings"]
        check("overrides: 墙数取指定值", str(settings.get("wall_loops")) == "4",
              str(settings.get("wall_loops")))
        check("overrides: 层高取指定值", str(settings.get("layer_height")) == "0.24",
              str(settings.get("layer_height")))
        check("overrides: 简写 tree 展开为 tree(auto)",
              str(settings.get("support_type")) == "tree(auto)")
        if res.slice_result and res.slice_result.ok:
            check("overrides: 切片后参数全部生效", not res.config_problems,
                  str(res.config_problems[:2]))
            check("overrides: 层数随层高变化", res.slice_result.stats.get("layers", 0) > 60,
                  str(res.slice_result.stats.get("layers")))

    bad = pipeline.run(cube, os.path.join(out_dir, "bad.3mf"),
                       overrides={"support_type": "treee"},
                       do_slice=False, out_dir=out_dir, canonicalize=False)
    check("overrides: 非法枚举被拒绝", not bad.ok and "tree(auto)" in (bad.error or ""),
          (bad.error or "").splitlines()[-1][:60])

    unknown = pipeline.run(cube, os.path.join(out_dir, "u.3mf"),
                           overrides={"outerwall_speed": 80},
                           do_slice=False, out_dir=out_dir, canonicalize=False)
    check("overrides: 未知键给出拼写建议",
          not unknown.ok and "outer_wall_speed" in (unknown.error or ""))

    soft = pipeline.run(cube, os.path.join(out_dir, "s.3mf"),
                        overrides={"wall_loops": 999},
                        do_slice=False, out_dir=out_dir, canonicalize=False)
    check("overrides: 离谱值放行但警告",
          soft.ok and any("999" in w for w in soft.summary()["warnings"]))


def main() -> int:
    ensure_models()
    names = list(FAST) + (list(SLOW) if "--all" in sys.argv else [])
    for n in names:
        run_model(n)
    run_overrides()
    ok = sum(1 for _, c, _ in results if c)
    bad = [r for r in results if not r[1]]
    print(f"\n总计: {ok} OK / {len(bad)} FAIL")
    for name, _, detail in bad:
        print(f"  - {name} {detail}")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
