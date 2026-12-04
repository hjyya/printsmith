# 安全策略 / Security Policy

## 支持范围 / Supported versions

| 版本 | 是否接受安全报告 |
| --- | --- |
| 0.1.x | ✅ |

## 上报方式 / Reporting a vulnerability

请通过 GitHub 的 **Security → Report a vulnerability** 私信维护者，不要在公开 Issue 中披露细节。
Please use GitHub's private vulnerability reporting instead of a public issue.

建议包含 / Please include:

- 受影响的版本与运行环境（OS / Python / Orca 版本）；
- 复现步骤与最小输入；
- 可能影响的范围（任意文件读写、命令注入、凭据泄露等）。

维护者会在 7 天内确认收到，并在确认后 30 天内给出修复或明确的时间表。
We aim to acknowledge within 7 days and provide a fix or timeline within 30 days.

## 边界 / Scope

- 本工具会执行本机 `snapmaker-orca.exe` 并写入用户指定的输出目录；请只处理你信任的模型文件。
- `printsmith.local.bat` 与 `PRINTSMITH_ORCA_EXE` 指向本机可执行文件，请勿提交到公共仓库。
