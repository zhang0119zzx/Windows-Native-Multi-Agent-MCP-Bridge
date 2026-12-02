# 故障排查

先运行 `scripts\doctor.ps1 -McpTest`。它不消耗模型额度。

| 现象 | 原因 / 处理 |
| --- | --- |
| codex `config_error: unknown variant 'ultra'` | PATH 上的 npm `codex` 比 `~/.codex/config.toml` 旧。把 `[agents.codex].executable` 设为 `%LOCALAPPDATA%\OpenAI\Codex\bin\*\codex.exe`（桌面版内置 CLI），或升级 npm 版 |
| `not_installed` | CLI 不在 PATH。设置 `executable` 为绝对路径；注意 MCP Client 启动的进程可能与你的终端 PATH 不同 |
| `auth_required` | 在终端里登录一次：`codex login` / `kiro-cli login` / 运行 `agy`。kiro-cli 不共享 Kiro IDE 的登录 |
| Antigravity 任务 `failed`，`permission_denied`，提到 `Bash` | agy headless 自动拒绝了 Shell 命令，Worker 没有产出就结束。`read_only`/`workspace_write` 下 Adapter 已提示 Worker 只用文件工具；仍需要命令时改用 `restricted_exec`，或在 `[agents.antigravity.permission_args]` 中用 `--settings` 增加 `command(...)` 允许规则 |
| Codex Worker 报告"找不到 Python / 测试未运行" | Codex Windows 沙箱看不到用户安装的工具。由 Supervisor 在 worktree 中运行测试 |
| Codex 项目级 `.codex/config.toml` 不生效 | 只对可信项目加载。在 Codex 中打开项目并信任一次，然后在项目目录运行 `codex mcp list` 确认 |
| 刚安装的 CLI 在 IDE 里显示 `not_installed` | 已打开的 IDE 保留旧 PATH。Adapter 会回退到官方安装位置；若安装在别处，在配置中写绝对路径 |
| 任务 `failed`，`failure_kind=quota_exceeded` | Agent 账户额度用尽或被限流，等待恢复或换 Worker |
| `[unsafe_argument]` | 入口是 `.cmd/.bat` 且参数含 `" % ! ^ & \| < >`。改用真实 `.exe` 路径 |
| `[shared_write_forbidden]` | 写任务必须使用 `workspace_mode="worktree"` |
| `[workspace_dirty]`（cleanup） | worktree 里有未提交修改（通常就是 Worker 的成果）。先集成或保存，再 `force=true` |
| `[recursive_dispatch_forbidden]` | 这个 Bridge 是被某个 Worker 间接启动的；Worker 不允许继续派发 |
| `[self_dispatch_forbidden]` | 目标 Agent 就是当前 Supervisor |
| `wait_tasks` 超时报错 | MCP Client 自身有工具超时（Codex 默认 60 秒）。把 `timeout_seconds` 设为 30 左右并多次调用，或在 Codex 配置中为该 Server 设置 `tool_timeout_sec` |
| 重启后任务显示 `interrupted` | Bridge 退出时任务未完成（Client 断开或崩溃）。若有 `session_id` 可 `resume_task`，否则 `retry_task` |
| Kiro / Antigravity 结果里有 `unrecognized ... event types` 警告 | CLI 输出了 Adapter 尚未识别的事件类型；功能不受影响，请把 `logs\tasks\<id>\stdout.log` 片段反馈以完善解析 |

## 日志位置

- Bridge：`%LOCALAPPDATA%\AgentBridge\logs\bridge.log`（以及 MCP Client 显示的 stderr）
- 任务：`%LOCALAPPDATA%\AgentBridge\logs\tasks\<task_id>\`（`command.log`、`stdout.log`、`stderr.log`，均已脱敏）
- 也可通过 `get_task_logs(source="stdout"|"stderr")` 分页读取

## 卸载

1. `scripts\register-mcp.ps1 -Client <codex|kiro|antigravity> -Uninstall`（自动备份被修改的配置文件）。
2. 需要恢复原配置时，用同目录下的 `*.agentbridge-backup-<时间戳>` 文件覆盖。
3. 删除 worktree：对每个任务调用 `cleanup_workspace`，或在仓库中运行 `git worktree list` / `git worktree remove`；分支名均为 `agent/<task_id>`。
4. 删除数据目录 `%LOCALAPPDATA%\AgentBridge` 与项目目录下的 `.venv`。
