# Changelog

所有值得注意的变更都会记录在此文件中。
格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循 [Semantic Versioning](https://semver.org/lang/zh-CN/)。

## [未发布]

### Added
-

## [0.1.0] - 2026-12-04

首个公开版本：从模型到「打开即切」工程的一站式工具，支持命令行、MCP 与 Windows 双击启动器。

### Added

- 几何体检：尺寸、体积、贴床面积、真实悬空面积、桥接、倾倒角、最薄处、壳体数。
- 体素占用栅格判定真实悬空，只统计「朝下且正下方无材料」的面。
- 规则决策引擎：支撑、brim、墙数、填充、层高、速度、冷却、擦料塔，每条决策附理由。
- 从 Orca C++ 源码生成的 829 项合法参数目录，写入前逐条校验作用域、枚举与范围。
- 无头切片自证：`snapmaker-orca.exe --slice 0` + `CONFIG_BLOCK` 回读逐项比对，报告耗材与时间。
- 3MF 生产扩展分卷读取、几何/逐对象设置/多色分配保留，输出自带缩略图。
- 外来机台配置隔离：比对热床与喷嘴，异机台只继承耗材类型。
- `overrides`：CLI `--set` 与 MCP `overrides` 手动覆盖，非法即停并给拼写建议，数组自动广播。
- MCP stdio 服务，7 个工具：`analyze_model`、`optimize_model`、`batch_models`、`verify_model`、
  `slice_model`、`list_presets`、`describe_params`。
- 批量处理：目录扫描、输出命名、覆盖模式 `.bak` 备份、同名冲突保护、逐项结果汇总。
- Windows 双击启动器 `printsmith.bat` + 中文交互向导；自动探测 Python/Orca，可固化本机路径。
- 中英文 README、贡献指南、安全策略与 Issue / PR 模板。

### Fixed

- 3MF 被 Orca 重存后几何进入分卷导致读回 0 面：递归解析 `p:path` 引用。
- 数组参数广播发生在 JSON 序列化之前，避免 `['120.0'],['120.0']` 被切片器静默忽略。
- 批量目录中同名的 `.3mf` 与 `.stl` 争用同一输出路径，导致已生成工程被覆盖。
- `support_type` 简写展开、多实例对象命名、作用域错配等参数落地问题。

[未发布]: https://github.com/hjyya/printsmith/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/hjyya/printsmith/releases/tag/v0.1.0
