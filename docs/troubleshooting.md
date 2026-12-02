# 故障排查

先运行 `scripts\doctor.ps1 -McpTest`。它不消耗模型额度。

| 现象 | 原因 / 处理 |
| --- | --- |
| codex `config_error`（例如 `unknown variant 'ultra'`） | 选中的 CLI 比 `~/.codex/config.toml` 旧。默认会优先使用桌面版 `codex.exe`；如果你在 `executable` 中指定了 npm 版，请升级它或改回默认 |
| `not_installed` | CLI 不在 PATH。设置 `executable` 为绝对路径；注意 MCP Client 启动的进程可能与你的终端 PATH 不同 |
| `auth_required` | 在终端里登录一次：`codex login` / `kiro-cli login` / 运行 `agy`。kiro-cli 不共享 Kiro IDE 的登录 |
| Antigravity 任务 `failed`，`permission_denied`，提到 `Bash` | agy headless 自动拒绝了 Shell 命令，Worker 没有产出就结束了（agy 会声明 `SUCCESS`，见 `outcome.agent.reported`）。需要运行命令的任务请交给 Kiro 或 Codex 的 `restricted_exec` |
| Antigravity `restricted_exec` 返回 `[capability_not_supported]` | agy 的终端沙箱需要 Windows 11 24H2。在此之前的系统上，允许的命令会在没有隔离的情况下运行，所以默认拒绝。确实需要时设置 `[agents.antigravity.options] allow_unsandboxed_exec = true` |
| Kiro `restricted_exec` 中命令"not recognized" | Kiro Windows 沙箱只允许读取工作区和授权目录。默认会授权 PATH 上常见工具链的安装目录；其他工具在 `[agents.kiro.options] exec_read_paths` 中加入其安装目录（只读） |
| Kiro `restricted_exec` 中命令被拒绝（`Blocked by a permission rule ... Source: agent-profile`） | 命令不在白名单中。在 `[agents.kiro.options] exec_commands` 中加入该命令的模式 |
| Kiro 任务报 `[unsafe_workspace]` | 仓库中有 `.kiro/agents/agentbridge-*.json`，它会覆盖 AgentBridge 的权限配置。从仓库中删除这些文件 |
| Kiro 沙箱中 `node --test` 超时 | 它会为每个测试文件启动子进程。改为直接运行测试文件，或用一个 in-process 的入口脚本（参见 quickstart 的示例项目）|
| Codex Worker 报告"找不到 Python / 测试未运行" | Codex 的 elevated 沙箱以独立的 Windows 用户运行，读不到你用户目录下的 Python。可以为所有用户安装 Python（例如安装到 Program Files），或把需要 Python 的测试交给 Kiro；也可以由 Supervisor 在 worktree 中运行测试 |
| Codex Worker 在 `%TEMP%` 中写了文件 | Codex 的 `workspace-write` 沙箱设计上允许写 TEMP。需要更严格时，在 `permission_args` 中加 `-c sandbox_workspace_write.exclude_tmpdir_env_var=true` |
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

见 [quickstart.md §9](quickstart.md#9-卸载)：`scripts\uninstall.ps1`（先用 `-WhatIf` 预览）。它会删除生成的 Kiro 配置，并按参数移除项目级/用户级注册、数据目录和 `.venv`。还有未清理的 worktree 时会拒绝执行。被修改的配置文件都有备份 `*.agentbridge-backup-<时间戳>`。
