# 配置

## 文件位置

| 项 | 解析顺序 |
| --- | --- |
| 配置文件 | `--config` → 环境变量 `AGENT_BRIDGE_CONFIG` → `%LOCALAPPDATA%\AgentBridge\agents.toml` → 内置默认（codex / kiro / antigravity） |
| 数据目录 | `--data-dir` → `AGENT_BRIDGE_DATA_DIR` → `[bridge].data_dir` → `%LOCALAPPDATA%\AgentBridge` |
| Supervisor | `--supervisor` → `AGENT_BRIDGE_SUPERVISOR`（不能写在配置文件里） |

数据目录内容：`agent_bridge.sqlite`、`logs\bridge.log`、`logs\tasks\<task_id>\stdout.log|stderr.log|command.log`、`worktrees\<task_id>`。不要把数据目录放在源码仓库内。

所有 Supervisor 应使用同一个数据目录（注册脚本显式传 `--data-dir`），这样任何一个 Bridge 都能看到全部任务，重启恢复也能识别其他实例。

完整示例：[configs/agents.example.toml](../configs/agents.example.toml)。未知字段会导致启动失败（防止拼写错误被静默忽略）。

## `[bridge]`

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `max_concurrent_tasks` | 3 | 本实例同时运行的任务上限 |
| `max_queued_tasks` | 20 | 排队上限，超出返回 `queue_full` |
| `default_timeout_seconds` | 1800 | 任务默认超时 |
| `max_timeout_seconds` | 14400 | 单任务超时上限 |
| `max_retries_per_task` | 3 | `retry_task` 次数上限 |
| `health_check_timeout_seconds` | 20 | 每个探测命令的超时 |
| `summary_max_chars` | 4000 | 返回给 Supervisor 的摘要截断长度 |

## `[agents.<id>]`

| 键 | 说明 |
| --- | --- |
| `enabled` | false 时不可派发 |
| `adapter` | `codex` / `kiro` / `antigravity` 或 `package.module:ClassName`；缺省等于 `<id>` |
| `executable` | PATH 上的名称、绝对路径或 glob（取最新修改的匹配项），支持 `%VAR%` |
| `max_concurrent_tasks` | 该 Agent 的并发上限（默认 1） |
| `model` | 传给 CLI 的模型名（任务参数 `model` 可覆盖） |
| `extra_args` | 追加到每次运行的参数（全权限参数会被拒绝） |
| `permission_args.<profile>` | 覆盖某个权限档位使用的 CLI 参数；`custom` 档位只能由这里定义 |
| `options` | Adapter 专用：codex `disable_bridge_mcp`（默认 true）；kiro `agent` |

Agent ID 规则：1–32 个字符，`a-z 0-9 - _`。

## `[workspace]`

| 键 | 说明 |
| --- | --- |
| `auto_cleanup` | true 时自动删除"没有任何修改"的任务 worktree 与分支 |
| `root` | worktree 根目录（默认 `<data_dir>\worktrees`） |
| `allowed_repository_roots` | 非空时只允许这些目录下的仓库 |

## `[security]`

| 键 | 说明 |
| --- | --- |
| `default_permission_profile` | 任务未指定时使用（默认 `read_only`） |
| `allow_recursive_dispatch` | 默认 false：Worker 上下文中的 Bridge 拒绝派发 |
| `allow_auto_push` / `allow_auto_merge` | 必须为 false（Bridge 从不 push/merge） |
| `allow_dangerous_flags` | 默认 false：拒绝 `--dangerously-*`、`--yolo`、`--trust-all-tools`、`danger-full-access`、`always-proceed` |
| `recursion_guard_server_names` | Codex Worker 中需要禁用的 MCP Server 名称 |

## 新增 Agent

1. 写一个 Adapter 类（继承 `agent_bridge.adapters.base.BaseAgentAdapter`），实现：
   - `capabilities()`：能力布尔值；
   - `build_command(request, exe)`：返回参数数组与 stdin 内容；
   - `parse_stdout_line(line, state)`：把一行输出转成统一事件，并写入 `state.session_id` / `state.messages` / `state.errors` / `state.completed`；
   - `finalize(state, exit_code)`：通常直接 `return self.outcome_from_state(state, exit_code)`；
   - 可选 `auth_status()`、`default_permission_args`、`enforcement`。
2. 在 `adapters/registry.py` 的 `ADAPTERS` 中注册，或在配置中写 `adapter = "my_pkg.module:MyAdapter"`（模块需在 Python 路径上）。
3. 添加 `[agents.<id>]` 配置并运行 `scripts\doctor.ps1`。

示例：`tests/fakes/fake_adapter.py`（测试用）。

## 环境变量

| 变量 | 说明 |
| --- | --- |
| `AGENT_BRIDGE_CONFIG` / `AGENT_BRIDGE_DATA_DIR` / `AGENT_BRIDGE_SUPERVISOR` | 见上 |
| `AGENT_BRIDGE_LOG_LEVEL` | DEBUG / INFO / WARNING |
| `AGENT_BRIDGE_PARENT_TASK_ID` / `AGENT_BRIDGE_DEPTH` | Bridge 为每个 Worker 设置，请勿手动设置 |
