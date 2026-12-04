# printsmith

> **Turn any 3MF/STL into a ready-to-slice Snapmaker U1 project — no parameter guessing, no screenshot-based intuition.**

[简体中文](README.md) · [English](README.en.md)

**In one sentence:** slicer defaults know nothing about *your* model. printsmith reads the mesh, decides every print setting from voxel-based geometry analysis and Orca's own legal-parameter catalog, writes a fully self-contained 3MF, and proves the settings landed by slicing it headlessly.

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.7+](https://img.shields.io/badge/python-3.7%2B-green.svg)](#quick-start)
[![Version 0.1.0](https://img.shields.io/badge/version-0.1.0-orange.svg)](CHANGELOG.md)
[![Stars](https://img.shields.io/github/stars/hjyya/printsmith?style=social)](https://github.com/hjyya/printsmith/stargazers)

---

## Sound familiar?

- You downloaded a community 3MF and found it was tuned for **someone else's printer** — 0.6 mm nozzle, 256 mm bed, print settings from a different machine.
- You printed a cantilever and burned two hours guessing: supports on or off? Tree or normal? 8 mm brim or 12?
- You asked an AI agent to tune it, but all it could do was look at a screenshot — it had no idea whether there was material directly under that overhang.
- You changed a parameter, but the slicer silently ignored the invalid key and the supports never appeared.

printsmith collapses all of that into **one step**: give it a model, get back a complete project that opens and slices as-is — plus a real headless slice proving every setting actually took effect.

| | Manual / guesswork | printsmith |
| --- | --- | --- |
| Overhangs | Face normals only; self-supported faces counted as overhangs | Voxel occupancy grid: only downward faces with **no material below** count |
| Valid settings | `support_type=tree` typed from memory, silently ignored | 829 parameters generated from Orca C++ sources, validated before writing |
| Settings applied | Eyeball the sliced result | Headless slice + `CONFIG_BLOCK` read-back, compared item by item |
| Foreign projects | Inherit another machine's settings | Compare bed/nozzle; keep only filament type when the machine differs |
| Reasoning | Tribal knowledge | Every decision carries a `reason` you can paste into a reply |

## ✨ What it does

- **Detects real overhangs** with a voxel grid — tree supports for scattered islands, normal supports for large flat overhangs, tiny slivers ignored.
- **Writes only legal settings**: the whitelist (829 parameters, scopes, enums, ranges) is parsed from `PrintConfig.cpp/.hpp`; invalid input fails loudly instead of being dropped.
- **Proves it works**: runs `snapmaker-orca.exe --slice 0`, reads the effective config back from G-code, and reports material use and print time.
- **Preserves your work**: on 3MF → 3MF it inherits the existing configuration as a baseline and overrides only what the strategy changes; per-object settings, multi-color assignments and placement survive.
- **Runs two ways**: fully algorithmic and LLM-free on its own, or via MCP when an agent needs to fine-tune with `overrides`.
- **Zero dependencies**: Python standard library only, no `pip install`; on Windows just double-click `printsmith.bat`.

## 🚀 Quick start

### Windows: double-click

Run **`printsmith.bat`**, drag a 3MF/STL into the window, choose *overwrite* or *save to output/*, press Enter.
Menu `[3]` checks the environment; `[4]` pins the detected paths into `printsmith.local.bat`.

### CLI

```bash
cd /path/to/printsmith

# Inspect only — no files written
python -m printsmith analyze part.3mf

# Produce a slice-ready 3MF + report + slice verification
python -m printsmith build part.3mf

# Choose output and strategy
python -m printsmith build part.3mf -o out/part.3mf --material PETG --mode quality

# Batch a whole folder
python -m printsmith batch ./models
python -m printsmith batch ./models --inplace     # overwrite originals, with .bak backups
```

Expected: `✓ Slice check passed: 19.57 g / 36m 49s, all parameters verified`, followed by the paths to the 3MF, report and G-code.

## 🧠 What it decides for you

| Dimension | Signal | Typical action |
| --- | --- | --- |
| Supports | Real overhang area, largest overhang band | Off below 25 mm²; normal supports for large flat areas, tree supports for scattered islands |
| Support removal | Material adhesion | 0.2 mm top gap, 2 interface layers, 3.0 mm support spacing |
| Bed adhesion | Tipping angle, height/width ratio, contact area | 5→12 mm brim, 0.1–0.15 mm gap, slower travel and Z-hop for tall thin parts |
| Material saving | Volume, shell ratio, thinnest feature | 0% infill for thin shells, 10% for large parts, prime tower off for single material |
| Strength | Aspect ratio, wall thickness | 2–3 walls (cheaper than infill), top/bottom shells derived from layer height |
| Speed | Thin features, overhangs, quality mode | Perimeter slowdown, four-level overhang slowdown, 45 mm/s bridges |
| Layer height | Thin features, height, volume | 0.12 / 0.16 / 0.2 / 0.24 / 0.28 auto-selected |
| Multi-color | Filament count, solubility | Tower off for one material; on for multi-material with soluble interfaces |

Every decision is traceable in `report.md` and `plan.json`.

## 🤖 MCP for agents

Replace the paths with your own and add this to your MCP client config (see also [`examples/mcp.json`](examples/mcp.json)):

```json
{
  "mcpServers": {
    "printsmith": {
      "command": "python",
      "args": ["-m", "printsmith.mcp_server"],
      "env": {
        "PYTHONPATH": "/absolute/path/to/printsmith",
        "PRINTSMITH_ORCA_EXE": "/absolute/path/to/snapmaker-orca.exe"
      }
    }
  }
}
```

| Tool | Purpose |
| --- | --- |
| `analyze_model` | Inspect printability, no files written |
| `optimize_model` | **Main entry**: analyze → decide → write 3MF → (by default) slice verification |
| `batch_models` | Batch a folder or file list, with per-item results |
| `verify_model` / `slice_model` | Headless slice any 3MF and read back effective settings |
| `list_presets` | List available U1 machine / process / filament presets |
| `describe_params` | Check whether a setting is legal, and its type / enum / range |

Load [`AGENTS.md`](AGENTS.md) as project rules for that agent — it is an operating manual (standard workflow, when to override a suggestion, how to answer follow-ups) and far more reliable than letting the agent invent an API.

## 🎛 Manual overrides

Human intent wins over the automatic plan:

```bash
python -m printsmith build part.3mf \
  --set wall_loops=5 \
  --set support_type=tree \
  --set "Cube.brim_width=12"
```

```json
{"path": "part.3mf", "overrides": {"wall_loops": 5, "support_type": "tree"}}
```

- Highest priority; `Object.param` targets one object only.
- Human-style values: `80`, `"15%"`, `"tree"`, `true`; `tree` expands to `tree(auto)`.
- **Invalid keys stop the run with spelling suggestions** — nothing is silently ignored; implausible values pass with a warning.
- Changing `layer_height` re-runs layer analysis and speed decisions at the new height instead of merely editing a number.

## 🔍 How it proves settings landed

```
model → voxel analysis → rule decisions (829-key whitelist) → write 3MF
      → headless Orca slice → CONFIG_BLOCK read-back → compare → report
```

The 3MF contains `3D/3dmodel.model`, `Metadata/model_settings.config` (objects and per-object settings),
`Metadata/project_settings.config` (fully flattened print configuration — the key to "opens and slices"), and thumbnails.

## 📁 Outputs

By default under `<input dir>/<name>_printsmith/`:

| File | Contents |
| --- | --- |
| `<name>_tuned.3mf` | **Slice-ready print project** |
| `report.md` | Chinese report: inspection table, decisions with reasons, risks, verification |
| `plan.json` | Machine-readable decisions and inspection metrics |
| `slice/plate_1.gcode` | Slice output for inspection or preview |

The `plan.json` / `report.md` files under `examples/` are real run records; the matching `.3mf` files are generated artifacts and are not checked in. To reproduce one, run `python -m printsmith build ...` on a model from `tests/models/`.

## 🧰 Portability

Pure standard library, no pip, Python 3.7+. This layout is the simplest:

```
D:\tools\printsmith\
├─ printsmith.bat
├─ printsmith\            ← code + pre-generated data/param_schema.json
└─ OrcaSlicer-2.4.2\      ← next to the package
   ├─ resources\profiles\       required: machine/process/filament presets
   └─ build\src\snapmaker-orca.exe  optional: slice verification
```

Run the bat, use menu `[3]` for a self-check and `[4]` to pin paths. Delete `printsmith.local.bat` to return to auto-detection. Without the Orca binary, pass `--no-slice` and you still get the 3MF and report.

## 📚 Documentation

- [README.md](README.md) — 中文介绍
- [AGENTS.md](AGENTS.md) — agent operating manual
- [CHANGELOG.md](CHANGELOG.md) — release history
- [CONTRIBUTING.md](CONTRIBUTING.md) — contribution guide
- [SECURITY.md](SECURITY.md) — security reports

## 🤝 Contributing

Issues and PRs are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first.

## 📄 License

[MIT](LICENSE).

## 🙏 Acknowledgements

Built on the preset system and parameter semantics of Snapmaker Orca / OrcaSlicer.
