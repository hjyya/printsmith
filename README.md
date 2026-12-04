# printsmith

> **把任意 3MF / STL 变成「用 Snapmaker Orca 打开就能直接切片」的打印工程——不用猜参数，也不用靠截图看模型。**

[English](README.en.md) · [简体中文](README.md)

**In one sentence:** Stop guessing slicer settings. printsmith reads the mesh, decides every print parameter from voxel-based geometry analysis and Orca's own legal-parameter catalog, writes a ready-to-slice 3MF, then proves the settings actually landed by slicing it headlessly.

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.7+](https://img.shields.io/badge/python-3.7%2B-green.svg)](#-30-秒开始)
[![Version 0.1.0](https://img.shields.io/badge/version-0.1.0-orange.svg)](CHANGELOG.md)
[![Stars](https://img.shields.io/github/stars/hjyya/printsmith?style=social)](https://github.com/hjyya/printsmith/stargazers)

---

## 你有没有遇到过这些

- 社区下载的 3MF，打开一看是**别人的机器**：0.6 喷嘴、256 热床、参数全是另一台打印机的。
- 做了个悬臂件，支撑开不开？tree 还是 normal？brim 要 8mm 还是 12mm？试了三版，两小时没了。
- 让 Agent 帮忙调参，它只能看截图**猜**——它并不知道模型正下方到底有没有材料。
- 参数是改了，但切片器静默忽略了一个写错的键，打完才发现支撑根本没生成。

printsmith 把这件事变成**一步**：给它模型，它还你一个配置内嵌完整、打开即切、并且**自己切过一遍证明参数生效**的工程文件。

| | 手工 / 看图猜 | printsmith |
| --- | --- | --- |
| 悬空判断 | 看法向角，把被自身托住的面也算成悬空 | 体素占用栅格，只算「朝下且正下方确实没有材料」的面 |
| 参数合法性 | 凭记忆写 `support_type=tree`，Orca 静默忽略 | 829 项参数从 Orca C++ 源码生成，写入前逐条校验 |
| 参数落地 | 切片后肉眼看 | 无头切片 + `CONFIG_BLOCK` 回读，逐项比对期望值 |
| 外来工程 | 沿用别人的机台参数，打出来尺寸/温度全不对 | 比对热床与喷嘴，异机台只保留耗材类型，其余按 U1 重算 |
| 决策依据 | 凭经验 | 每条决策都带理由，写进报告，可直接转述给用户 |

## ✨ 核心能力

- **算得准**：体素判定真实悬空，分散岛状用树状支撑、大片平悬垂用普通支撑，微小悬垂自动忽略。
- **写得对**：参数白名单从 `PrintConfig.cpp/.hpp` 解析生成（829 项，含作用域/枚举/范围），非法参数直接报错而不是静默失效。
- **自证生效**：调用 `snapmaker-orca.exe --slice 0` 真切一刀，从 G-code 回读最终配置逐项核对，报告耗材与时间。
- **不毁配置**：3MF → 3MF 时沿用原有配置作基线，只覆盖策略涉及的键；逐对象设置、多色分配、位置都保留。
- **双模式运行**：完全算法驱动、不依赖大模型独立工作；需要微调时通过 MCP 接入 Agent，或用 `--set` 指定个别参数。
- **零依赖好移植**：纯 Python 标准库，无需 `pip install`；Windows 双击 `printsmith.bat` 即可，中文界面。

## 🚀 30 秒开始

### Windows：双击即用

双击 **`printsmith.bat`** → 把 3MF/STL 拖进窗口 → 选「覆盖原文件」或「另存到 output」→ 回车。
菜单 `[3]` 可自检环境，`[4]` 可把本机路径固化成 `printsmith.local.bat`。

### 命令行

```bash
cd /path/to/printsmith

# 只体检，不写文件
python -m printsmith analyze part.3mf

# 生成可直接切片的工程 + 中文报告 + 试切片验证
python -m printsmith build part.3mf

# 指定输出与策略
python -m printsmith build part.3mf -o out/part.3mf --material PETG --mode quality

# 批量处理整个目录
python -m printsmith batch ./models
python -m printsmith batch ./models --inplace     # 覆盖原 3MF（自动 .bak 备份）
```

预期结果：终端打印 `✓ 试切片通过：19.57 g / 36m 49s，参数校验 全部生效`，并给出 3MF、报告和 G-code 路径。

## 🧠 它替你决定了什么

| 维度 | 判断依据 | 典型动作 |
| --- | --- | --- |
| 要不要支撑 | 真实悬空面积、最大悬垂带 | 小于 25mm² 关闭；大面积平悬垂用普通支撑，分散岛状用树状 |
| 支撑好不好拆 | 材料粘性 | 顶面 0.2mm 间隙 + 2 层直线接口，支撑主体间距 3.0mm |
| 怎么站稳 | 倾倒角、高径比、贴床面积 | brim 5→12mm，留 0.1~0.15mm 缝，细高件降空驶速度并加 Z 抬升 |
| 怎么省料 | 体积、壳体率、最薄处 | 薄壳件填充 0%、大件 10%、单材料关擦料塔 |
| 强度 | 高径比、壁厚 | 墙 2~3 圈（比加填充划算），顶/底壳按层高折算 |
| 速度 | 最薄特征、悬垂、策略档位 | 细轮廓降速、四级悬垂降速、桥接 45mm/s |
| 层高 | 最薄特征、高度、体积 | 0.12 / 0.16 / 0.2 / 0.24 / 0.28 自动取舍 |
| 多色 | 耗材数量、是否可溶 | 单材料关塔；多材料开塔并把接口层切到可溶料 |

每条决策都有 `reason`，在 `report.md` 与 `plan.json` 里能逐条追溯。

## 🤖 给 Agent 用（MCP）

把下面的路径换成你本机位置，加进 MCP 客户端配置（也可用 [`examples/mcp.json`](examples/mcp.json)）：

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

| 工具 | 用途 |
| --- | --- |
| `analyze_model` | 体检 + 建议，不写文件 |
| `optimize_model` | **主入口**：分析 → 决策 → 写 3MF →（默认）试切片验证 |
| `batch_models` | 批量目录/多文件，返回逐项结果与失败原因 |
| `verify_model` / `slice_model` | 无头切片任意 3MF，回报耗材/时间与关键配置实际值 |
| `list_presets` | 列出 U1 可用的机型/工艺/耗材预设 |
| `describe_params` | 查询参数是否合法、类型、枚举、范围 |

接上后请把 [`AGENTS.md`](AGENTS.md) 作为该 Agent 的项目规则——那是写给 Agent 的操作手册（标准流程、何时可覆盖建议、追问口径），比让它自己摸索 API 可靠得多。

## 🎛 手动微调（overrides）

自动决策之上还有一层「你说了算」：

```bash
python -m printsmith build part.3mf \
  --set wall_loops=5 \
  --set support_type=tree \
  --set "Cube.brim_width=12"
```

```json
{"path": "part.3mf", "overrides": {"wall_loops": 5, "support_type": "tree"}}
```

- 优先级最高；`对象名.参数名` 只改某个对象。
- 值按人的写法：`80`、`"15%"`、`"tree"`、`true`；`tree` 自动展开成 `tree(auto)`。
- **不合法直接停止并给拼写建议**，绝不静默忽略；离谱值放行但报告警告。
- 改 `layer_height` 会让分层分析与速度决策按新层高重算，不是单纯改个数字。

## 🔍 它是怎么证明参数生效的

```
模型 → 体素分析 → 规则决策(829 项白名单校验) → 写出 3MF
     → Orca 无头切片 → G-code CONFIG_BLOCK 回读 → 逐项比对 → 报告
```

3MF 项目结构包含 `3D/3dmodel.model`、`Metadata/model_settings.config`（对象名与逐对象参数）、
`Metadata/project_settings.config`（摊平后的完整打印配置，这是「打开即用」的关键）以及缩略图。

## 📁 输出物

默认放在 `<输入目录>/<名字>_printsmith/`：

| 文件 | 内容 |
| --- | --- |
| `<名字>_tuned.3mf` | **可直接切片打印的工程文件** |
| `report.md` | 中文方案报告：体检表、每条决策与理由、风险提示、验证结果 |
| `plan.json` | 机器可读的完整决策与体检指标 |
| `slice/plate_1.gcode` | 试切片产物（可核对或直接预览） |

`examples/` 里的 `plan.json` / `report.md` 是真实跑出来的记录；对应的 `.3mf` 属于生成物，没有入库。想复现的话，用 `tests/models/` 里的测试模型跑一次 `python -m printsmith build ...` 即可。

## 🧰 换一台电脑

纯标准库、无 pip 依赖，Python 3.7+ 即可。把本仓库和 Orca 放成这样最省事：

```
D:\tools\printsmith\
├─ printsmith.bat
├─ printsmith\            ← 代码 + data/param_schema.json（已预生成）
└─ OrcaSlicer-2.4.2\      ← 与包同级即可
   ├─ resources\profiles\       必需：机台/工艺/耗材预设
   └─ build\src\snapmaker-orca.exe  可选：试切片验证
```

双击 bat → 菜单 `[3]` 自检 → 菜单 `[4]` 固化路径。删掉 `printsmith.local.bat` 即可恢复自动探测。
没有 Orca 也能用：加 `--no-slice` 跳过试切片，照样出 3MF 和报告。

## 📚 文档

- [README.en.md](README.en.md) — English introduction
- [AGENTS.md](AGENTS.md) — Agent 使用手册
- [CHANGELOG.md](CHANGELOG.md) — 版本记录
- [CONTRIBUTING.md](CONTRIBUTING.md) — 贡献指南
- [SECURITY.md](SECURITY.md) — 安全问题上报

## 🤝 贡献

欢迎 Issue 与 Pull Request。贡献前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 📄 许可证

本项目采用 [MIT](LICENSE) 许可证。

## 🙏 致谢

基于 Snapmaker Orca / OrcaSlicer 的预设体系与参数语义构建。
