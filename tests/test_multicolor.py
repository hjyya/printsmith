"""Regression tests for multicolour data and source-project intent.

Run:  python tests/test_multicolor.py        (no slicing, ~1s)

Bugs these pin down:
1. Orca paints per-triangle colours with ``paint_color`` attributes.  Rewriting the
   mesh used to drop them, turning a three-colour project into a single-colour one.
2. The purge tower was switched off when all filaments shared a material type even
   though they had different colours.
3. Orca stores booleans as the strings ``'0'`` / ``'1'``; plain Python truthiness
   made a disabled feature look enabled in summaries and reports.
Supports and brim stay under the planner's automatic control -- callers that need an
exception pass an explicit override.
"""

from __future__ import annotations

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from printsmith import threemf  # noqa: E402
from printsmith.planner import make_plan  # noqa: E402
from printsmith.schema import ParamSchema, truthy  # noqa: E402

results = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, cond, detail))
    print(f"  {'OK  ' if cond else 'FAIL'} {name}" + (f"  ({detail})" if detail else ""))


def tiny_project() -> "threemf.Project3MF":
    mesh = threemf.Mesh(
        vertices=[(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 10.0, 0.0), (10.0, 10.0, 0.0)],
        triangles=[(0, 1, 2), (1, 3, 2)],
        paint_colors=["4", "8"],
    )
    vol = threemf.Volume(id=1, name="part", mesh=mesh)
    obj = threemf.ModelObject(id=2, name="part", volumes=[vol],
                              instances=[[r[:] for r in threemf.IDENTITY]])
    return threemf.Project3MF(
        objects=[obj],
        plates=[threemf.Plate(index=0, instances=[(2, 0)])],
    )


def main() -> int:
    print("== multicolour round trip ==")
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "painted.3mf")
        threemf.write_3mf(tiny_project(), path)
        with __import__("zipfile").ZipFile(path) as zf:
            xml = zf.read("3D/3dmodel.model").decode("utf-8")
        check("paint_color written into 3MF", xml.count("paint_color=") == 2,
              f"{xml.count('paint_color=')} attrs")

        back = threemf.load_model(path)
        colors = [v.mesh.paint_colors for o in back.objects for v in o.volumes]
        check("paint_color survives read back", colors == [["4", "8"]], str(colors))

        # The original preview is kept verbatim so a painted project still looks
        # multicolour in Orca's plater.
        proj = tiny_project()
        proj.thumbnails["Metadata/plate_1.png"] = b"\x89PNG\r\n\x1a\nORIGINAL"
        threemf.write_3mf(proj, path)
        with __import__("zipfile").ZipFile(path) as zf:
            check("original preview preserved",
                  zf.read("Metadata/plate_1.png").endswith(b"ORIGINAL"))

        # Transform / merge paths used by world_mesh must carry the colours along.
        baked = back.objects[0].world_mesh(0)
        check("world_mesh keeps paint colors", baked.paint_colors == ["4", "8"],
              str(baked.paint_colors))

    print("== boolean config values ==")
    check("truthy('0') is off", truthy("0") is False)
    check("truthy('1') is on", truthy("1") is True)
    check("truthy(False) is off", truthy(False) is False)

    print("== planner still owns supports & brim ==")
    base = {
        "layer_height": 0.2,
        "filament_type": ["PETG", "PETG", "PETG"],
        "filament_colour": ["#000000", "#FFFFFF", "#0BCCF4"],
    }
    auto = make_plan([], base, ParamSchema())
    check("planner decides supports", auto.print_settings.get("enable_support") is False)
    check("planner decides brim", isinstance(auto.print_settings.get("brim_width"), (int, float)),
          str(auto.print_settings.get("brim_width")))
    check("same material, 3 colours keeps purge tower",
          auto.print_settings.get("enable_prime_tower") is True,
          str(auto.print_settings.get("enable_prime_tower")))

    mono = make_plan([], {"layer_height": 0.2, "filament_type": ["PLA"],
                          "filament_colour": ["#FFFFFF"]}, ParamSchema())
    check("single colour drops purge tower",
          mono.print_settings.get("enable_prime_tower") is False,
          str(mono.print_settings.get("enable_prime_tower")))

    ok = sum(1 for _, good, _ in results if good)
    print(f"\n总计: {ok} OK / {len(results) - ok} FAIL")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
