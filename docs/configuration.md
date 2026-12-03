# 配置

## 文件位置

| 项 | 解析顺序 |
| --- | --- |
| 配置文件 | `--config` → 环境变量 `AGENT_BRIDGE_CONFIG` → `%LOCALAPPDATA%\AgentBridge\agents.toml` → 内置默认（codex / kiro / antigravity） |
| 数据目录 | `--data-dir` → `AGENT_BRIDGE_DATA_DIR` → `[bridge].data_dir` → `%LOCALAPPDATA%\AgentBridge` |
| Supervisor | `--supervisor` → `AGENT_BRIDGE_SUPERVISOR`（不能写在配置文件里） |
| 项目 | `--project <id>` → `AGENT_BRIDGE_PROJECT`（可选；指向 `[projects.<id>]`） |

AgentBridge Manager 读写同一个文件：保存前校验并备份（`agents.toml.agentbridge-backup-<时间>`），用 tomlkit 保留注释与手工内容，原子替换。见 [manager.md](manager.md)。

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
| `adapter` | `codex` / `kiro` / `antigravity` / `codebuddy` 或 `package.module:ClassName`；缺省等于 `<id>` |
| `executable` | PATH 上的名称、绝对路径或 glob（取最新修改的匹配项），支持 `%VAR%`。使用默认名称时，按"优先位置 → PATH → 官方安装位置"的顺序查找（见下表） |
| `max_concurrent_tasks` | 该 Agent 的并发上限（默认 1） |
| `model` | 传给 CLI 的模型名（任务参数 `model` 可覆盖） |
| `extra_args` | 追加到每次运行的参数（全权限参数会被拒绝） |
| `permission_args.<profile>` | 覆盖某个权限档位使用的 CLI 参数；`custom` 档位只能由这里定义。覆盖后，该档位不再使用下表中的自动生成规则 |
| `options` | Adapter 专用选项，见下表 |

Agent ID 规则：1–32 个字符，`a-z 0-9 - _`。

### 内置 Adapter 的默认查找顺序与 `options`

| Adapter | 默认可执行文件查找 | `options` |
| --- | --- | --- |
| codex | ① `%LOCALAPPDATA%\OpenAI\Codex\bin\*\codex.exe`（桌面版，取最新）② PATH 上的 `codex` | `disable_bridge_mcp`（默认 true）：Worker 运行时禁用其 Codex 配置中的 AgentBridge |
| kiro | ① PATH 上的 `kiro-cli` ② `%LOCALAPPDATA%\Kiro-Cli\kiro-cli.exe` | `exec_commands`：restricted_exec 允许的命令模式（Kiro 语法，`*` 匹配任意字符；不允许单独的 `*`）。`exec_read_paths`：沙箱中命令可**读取**的目录，默认是 PATH 上 python/node/git/dotnet/cargo/go/java/uv 等的安装目录。`exec_os_sandbox`（默认 true）：restricted_exec 传 `--sandbox` |
| antigravity | ① PATH 上的 `agy` ② `%LOCALAPPDATA%\agy\bin\agy.exe` | `exec_allow`：restricted_exec 允许的整行命令正则（默认为构建/测试命令，参数中不得含 `; & \| < > `` ` `` $`）。`allow_unsandboxed_exec`（默认 false）：系统没有 agy 终端沙箱（Windows 11 24H2 以下）时，是否仍允许 restricted_exec（无操作系统隔离）。可在 Manager「权限」页经风险确认后切换。`shell_note`（默认 true）：在提示词中告诉 Worker 当前档位能否运行命令 |
| codebuddy | ① PATH 上的 `codebuddy`（npm 安装的 `codebuddy.cmd`）② `%APPDATA%\npm\codebuddy.cmd` | `auth_probe`（默认 true）：健康检查时用一次最小的模型请求检测登录。`auth_probe_ttl_seconds`（默认 3600，0 = 不缓存）：成功结果的缓存时间。workspace_write 的守卫配置写在 `<数据目录>\codebuddy\agentbridge-workspace-write.json`，内容变化时才重写 |

### 权限档位如何落到各 CLI

| 档位 | codex | kiro | antigravity | codebuddy |
| --- | --- | --- | --- | --- |
| read_only | `-c sandbox_mode=read-only -c approval_policy=never` | `--agent agentbridge-read-only --trust-tools=` | `--mode plan` | `--permission-mode default --tools Read,Glob,Grep --disallowedTools <写、命令、网络、子 Agent 等工具> --setting-sources user --strict-mcp-config` |
| workspace_write | `-c sandbox_mode=workspace-write -c approval_policy=never` | `--agent agentbridge-workspace-write --trust-tools=` | `--mode accept-edits` | 同 read_only，但 `--tools` 加上 Edit/Write/MultiEdit/NotebookEdit，并加 `--settings <守卫配置>`：PreToolUse 钩子只批准 worktree 内（不含 `.git` / `.codebuddy`）的编辑 |
| restricted_exec | 同 workspace_write | `--agent agentbridge-restricted-exec --trust-tools= --sandbox` | `--mode accept-edits --sandbox --settings <允许规则>`（需要终端沙箱或 `allow_unsandboxed_exec`）。白名单中的每一项写成两条允许规则：`command(regex:…)` 与 `unsandboxed(regex:…)`，后者允许该命令在沙箱外运行 | 不支持（`capability_not_supported`） |

Kiro 的 `agentbridge-*` 配置由 AgentBridge 在首次使用时写入 `~/.kiro/agents/`（设置了 `KIRO_HOME` 时写入 `$KIRO_HOME/agents/`），内容变化时才重写。卸载时由 `scripts\uninstall.ps1` 删除。这些配置用 deny 规则覆盖你自己 `permissions.yaml` 中对 shell（restricted_exec 中为白名单以外的命令）、MCP、subagent、power 的 allow 规则（read_only 还包括 fs_write），并设置 `includeMcpJson: false`。注意：workspace_write 与 restricted_exec 只允许写 `./**`，但**没有**为其他路径写 deny 规则；如果你的 `permissions.yaml` 允许写其他路径，Worker 也可以写。如果仓库中出现同名的 `.kiro/agents/agentbridge-*.json`，任务会被拒绝（`[unsafe_workspace]`），因为工作区配置会覆盖全局配置。Kiro IDE 的自定义 Agent 列表中也会显示这些配置。

## `[workspace]`

| 键 | 说明 |
| --- | --- |
| `auto_cleanup` | true 时自动删除"没有任何修改"的任务 worktree 与分支 |
| `root` | worktree 根目录（默认 `<data_dir>\worktrees`） |
| `allowed_repository_roots` | 非空时只允许这些目录下的仓库 |

## `[projects.<id>]`（v0.2.0）

由 Manager 的「项目」页写入，也可以手工编辑。项目 ID：1–64 个字符，`a-z 0-9 - _`。

```toml
[projects.myproject]
name = "MyProject"
path = "D:\\Projects\\MyProject"         # Git 仓库根目录
supervisor = "codex"                      # 可省略；不能同时出现在 workers 中
workers = ["kiro", "antigravity"]         # 该项目的 MCP Server 只能派发给这些 Agent
default_permission_profile = "workspace_write"   # 可省略 = [security].default_permission_profile
```

只有以 `--project <id>` 启动的 MCP Server（Manager 项目级注册）或 `--project-from-repository` 启动的 MCP Server（Manager 用户级注册：每个任务按仓库的 git 根目录精确匹配项目，项目必须把 Supervisor 设为该 Server 的 `--supervisor`）才执行这些约束，见 [manager.md §2](manager.md#项目约束如何执行)。引用未配置的 Agent 不会导致配置加载失败，但在 `health_check` 与 Manager 中给出警告，派发时被拒绝。

## `[manager]`（v0.2.0）

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `port` | 8765 | Manager 端口（1024–65535）。只监听 127.0.0.1，不能配置地址 |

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
   - 可选（Manager 使用）：`mcp_client`（该 Agent 作为 Supervisor 时的 MCP Client 注册格式：`codex` / `kiro` / `antigravity`）、`sandbox_info()`、`security_options()`（可在界面切换的布尔安全选项）。
2. 在 `adapters/registry.py` 的 `ADAPTERS` 中注册，或在配置中写 `adapter = "my_pkg.module:MyAdapter"`（模块需在 Python 路径上）。
3. 添加 `[agents.<id>]` 配置（或在 Manager 的 Agents 页添加）并运行 `scripts\doctor.ps1`。

新 Agent 若要作为 Supervisor 且使用新的 MCP 配置格式，还需要在 `scripts/register-mcp.ps1` 与 `agent_bridge/manager/registration.py` 中加入该格式。

示例：`tests/fakes/fake_adapter.py`（测试用）。

## 环境变量

| 变量 | 说明 |
| --- | --- |
| `AGENT_BRIDGE_CONFIG` / `AGENT_BRIDGE_DATA_DIR` / `AGENT_BRIDGE_SUPERVISOR` / `AGENT_BRIDGE_PROJECT` | 见上 |
| `AGENT_BRIDGE_LOG_LEVEL` | DEBUG / INFO / WARNING |
| `AGENT_BRIDGE_PARENT_TASK_ID` / `AGENT_BRIDGE_DEPTH` | Bridge 为每个 Worker 设置，请勿手动设置 |
