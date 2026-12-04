# 贡献指南 / Contributing

感谢你考虑让 printsmith 变得更好。Thanks for making printsmith better.

## 环境 / Setup

- Python 3.7+，纯标准库，无需 `pip install`。
- 可选：Snapmaker Orca 的 `resources/profiles`（决定预设基线）与 `snapmaker-orca.exe`（试切片自证）。
- 设置 `PRINTSMITH_ORCA_EXE` 指向可执行文件，预设库会在旁边自动寻找。

```bash
git clone https://github.com/hjyya/printsmith.git
cd printsmith
python -m printsmith info      # 自检
python tests/test_analyze.py
python tests/test_batch.py
python tests/test_e2e.py
```

## 改动原则 / Ground rules

- **不要硬编码本机路径**。路径推导走环境变量或基于 `__file__` 的相对布局。
- **不要绕过参数白名单**。新增/修改参数语义时，用 `tools/gen_schema.py` 重新生成 `data/param_schema.json`。
- **非法参数必须报错**，不要静默忽略。
- **覆盖范围**：`batch.py` 的覆盖模式不得覆盖用户已有文件；先备份、再写入。
- 决策规则改动要同时更新 `report.md` 里的理由文本和 `tests/test_e2e.py` 的断言。

## 提交与 PR / Commits & PRs

- 提交信息使用约定式提交：`feat:` / `fix:` / `docs:` / `chore:` / `refactor:` / `test:`。
- PR 请说明：解决了什么问题、如何验证、是否影响输出 3MF 的参数。
- 涉及参数决策的 PR 请附一次真实切片结果（耗材、时间、`config_mismatches`）。

## 报告问题 / Reporting issues

用 Issue 模板提交模型信息、命令、预期与实际结果。涉及具体模型的 bug 欢迎附可复现的小模型（STL 优先）。
