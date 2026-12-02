# AgentBridge 技术设计（Design）

## 1. 设计原则

- KISS / YAGNI：单进程 MCP STDIO Server 内嵌调度器；不引入消息中间件、插件框架、DAG 引擎。
- Bridge 只做确定性工作：参数校验、进程管理、状态机、持久化、Git 操作。所有"智能"决策由 Supervisor 完成。
- Adapter 是唯一知道 CLI 细节的地方。MCP Tool 与 Scheduler 只依赖 `BaseAgentAdapter`。
- 安全默认：默认 `read_only`；不使用任何 `--dangerously-*` / `--trust-all-tools` / `--yolo`；提示词经 stdin 传递。

## 2. 总体结构

```
Supervisor (Codex / Kiro / Antigravity / 其他 MCP Client)
        │  MCP (stdio, JSON-RPC)
        ▼
agent_bridge.server  ── MCP Tools（参数校验、错误码映射，不含 CLI 细节）
        │
        ▼
scheduler.manager.TaskManager ── 并发控制 / 生命周期 / 超时 / 取消 / 恢复
   │            │                 │                │
   ▼            ▼                 ▼                ▼
adapters.*   workspace.git_worktree  storage.sqlite  security.permissions
   │
   ▼
processes.windows（参数数组启动、Job Object、进程树终止、UTF-8 行读取）
   │
   ▼
codex.exe / kiro-cli.exe / agy.exe（Headless 模式）
```

### 模块边界

| 模块 | 职责 | 不负责 |
| --- | --- | --- |
| `config.py` | 读取 TOML、默认值、路径解析、数据目录 | CLI 细节 |
| `models.py` | Pydantic 数据模型（请求、任务、事件、结果、能力） | 业务逻辑 |
| `adapters/base.py` | Adapter 抽象、Headless 运行模板 `run()`、命令规格 | 并发、状态机 |
| `adapters/registry.py` | Adapter 名称 → 类；`module:Class` 动态加载；Agent 实例化 | 健康检测细节 |
| `adapters/codex.py` 等 | 构建参数、解析 JSONL、错误分类、健康检测 | 进程树管理 |
| `scheduler/lifecycle.py` | 状态枚举、合法转换表 | I/O |
| `scheduler/manager.py` | 派发、排队、信号量、超时、取消、重启恢复、resume/retry | CLI 参数 |
| `processes/windows.py` | 可执行文件解析、`.cmd` 安全检查、Job Object、进程启动与终止、行读取 | 解析 Agent 输出 |
| `sessions/manager.py` | Session 可恢复性判定 | 进程 |
| `workspace/git_worktree.py` | 仓库检测、base commit、worktree/分支创建与清理、status/diff | 任务状态 |
| `storage/sqlite.py` | 任务、事件、实例表；WAL；迁移 | 业务规则 |
| `security/permissions.py` | 权限档位、危险参数检测、脱敏、路径越界审计、Worker 上下文检测 | — |
| `events/` | 统一事件构造、原始日志写入（脱敏） | — |

> 与任务书建议结构的唯一偏差：日志模块命名为 `agent_bridge/events/` 而非 `agent_bridge/logging/`，避免与标准库 `logging` 同名导致脚本方式运行时遮蔽。

## 3. Adapter 抽象

```python
class BaseAgentAdapter(ABC):
    adapter_name: ClassVar[str]

    def __init__(self, agent_id: str, config: AgentConfig): ...

    # 能力与健康
    def capabilities(self) -> AgentCapabilities: ...
    async def check_availability(self) -> AgentHealth: ...

    # Headless 模板方法（ACP 等长连接 Adapter 可整体覆盖 run）
    def build_command(self, run: RunRequest) -> CommandSpec: ...   # 新建 / 恢复都在此区分
    def new_parse_state(self) -> ParseState: ...
    def parse_stdout_line(self, line: str, state: ParseState) -> list[AgentEvent]: ...
    def parse_stderr_line(self, line: str, state: ParseState) -> list[AgentEvent]: ...
    def finalize(self, state: ParseState, exit_code: int | None) -> RunOutcome: ...

    async def run(self, run: RunRequest, sink: EventSink, proc_handle: ProcessHandleSlot) -> RunOutcome:
        """默认实现：解析可执行文件 → 启动进程（Job Object）→ 写 stdin → 并发读 stdout/stderr → 解析 → finalize。"""
```

- 取消 / 超时：Scheduler 取消承载 `run()` 的 asyncio Task；`run()` 的 `finally` 终止 Job（整个进程树）。Scheduler 根据取消原因写入 `cancelled` 或 `timed_out`。
- `CommandSpec`：`argv: list[str]`、`stdin: bytes | None`、`cwd`、`env_overrides`。
- `RunOutcome`：`agent_status`（Adapter 的结论：success / error / cancelled / interrupted / unknown）、`agent_reported`（CLI 原样声明，例如 `turn.completed`、`result:SUCCESS`、`runFinished:success:end_turn`）、`session_id`、`summary`、`error_message`、`failure_kind`、`usage`。
- 结论分层（联调中发现 Antigravity 会声明 `SUCCESS` 但实际未完成，因此加入）：`get_task_result.outcome` = `process`（退出码）/ `agent`（声明与结论）/ `bridge_checks`（git 计算的修改、越界、被拒操作、写任务无修改）/ `acceptance`（始终由 Supervisor 判断）。任务 `succeeded` 要求进程退出码为 0 且 Adapter 结论为 success。

> 修订（联调后）：§4 中 Kiro 与 Antigravity 的权限映射已按真实行为调整，见 `docs/configuration.md`「权限档位如何落到各 CLI」与 `docs/agent-compatibility.md` §4。要点：Kiro 使用 AgentBridge 生成的 agent 配置（deny 规则覆盖用户的 allow 规则，`includeMcpJson: false`）；restricted_exec 使用 `--sandbox` 和命令白名单。Antigravity 的 restricted_exec 使用每次运行的 `--settings` 命令白名单，在没有终端沙箱的系统上默认拒绝。

### 注册

```python
ADAPTERS = {"codex": CodexAdapter, "kiro": KiroAdapter, "antigravity": AntigravityAdapter}
register_adapter("my_agent", MyAdapter)         # 代码注册
[agents.foo] adapter = "my_pkg.foo:FooAdapter"   # 配置引用
```

## 4. 三个 Adapter 的映射（基于 Phase 0 调研，详见 docs/agent-compatibility.md）

### 4.1 Codex（`codex exec`，已在本机 0.171.0-alpha 实测事件格式）

| 项 | 实现 |
| --- | --- |
| 新任务 | `codex exec --json --color never -C <cwd> -c sandbox_mode="<mode>" [-m model] [extra] -`，提示词经 stdin |
| 恢复 | `codex exec resume <session_id> --json -c sandbox_mode="<mode>" [-m model] -`，进程 cwd=工作区 |
| Session ID | `{"type":"thread.started","thread_id":...}` |
| 消息 | `item.completed` 且 `item.type=agent_message` → `agent.message`；最后一条作为 summary |
| 工具 | `item.started/completed` 的 `command_execution`、`file_change`、`mcp_tool_call`、`web_search` |
| 失败 | `turn.failed.error.message` / `error.message`；含 "usage limit" → `quota_exceeded`；含 login/401/unauthorized → `auth_required` |
| 用量 | `turn.completed.usage` |
| 权限 | read_only → `read-only`；workspace_write / restricted_exec → `workspace-write`（OS 级沙箱，Codex Windows sandbox） |
| 健康 | `codex --version`、`codex login status`（不消耗额度） |
| 防递归 | `codex mcp list --json`，若存在命令/参数包含 `agent_bridge` 或名称在 `recursion_guard_server_names` 中的 Server，则追加 `-c mcp_servers.<name>.enabled=false`（实测：对未注册名称设置会报错，所以必须先检测） |

### 4.2 Kiro（`kiro-cli chat --v3 --no-interactive`，本机未安装，按官方文档实现，标注未验证）

| 项 | 实现 |
| --- | --- |
| 新任务 | `kiro-cli chat --v3 --no-interactive --output-format stream-json --trust-tools=<list> [--agent a] [--model m]`，提示词经 stdin |
| 恢复 | 追加 `--resume-id <session_id>` |
| 权限 | read_only → `--trust-tools=read,grep,glob`；workspace_write → 加 `write`；restricted_exec → 加 `shell` 且 `--sandbox`（无法启用沙箱时 CLI 直接失败）；未被信任的工具在 headless 下被拒绝 |
| 解析 | 容错解析：任意 JSON 对象中的 `sessionId/session_id` 提取会话；`runError` 为终止错误；文本类字段累积为消息 |
| 健康 | `kiro-cli --version`、`kiro-cli whoami` |

### 4.3 Antigravity（`agy`，本机未安装，按官方文档实现，标注未验证）

| 项 | 实现 |
| --- | --- |
| 新任务 | `agy --input-format stream-json --output-format stream-json --disable-slash-commands --mode <m> [--sandbox] [--model m]`，stdin 写入一行 `{"event":"user","message":{"content":...}}` 后关闭（文档：关闭 stdin 后当前回合完成即退出） |
| 恢复 | 追加 `--conversation <id>` |
| Session ID | `init.conversation_id` / `result.conversation_id` |
| 消息 | `step_update` 中 `agent_response` 的 `text_delta` 累积；`result.response` 为最终回复 |
| 工具 | `step_type=tool` 的 `tool_info` |
| 结果 | `result.status`：SUCCESS / ERROR / CANCELED / INTERRUPTED / WAITING / INVALID / RUNNING |
| 权限 | read_only → `--mode plan`；workspace_write → `--mode accept-edits`；restricted_exec → `--mode auto --sandbox`；headless 中需审批的操作被 soft-deny（stderr 提示 → `agent.permission_required`） |
| 健康 | `agy --version` |

所有映射均可在配置 `[agents.<id>.permission_args]` 中按档位覆盖。

## 5. 数据模型（SQLite）

```sql
tasks(
  task_id TEXT PRIMARY KEY, agent TEXT, title TEXT, prompt TEXT,
  status TEXT, permission_profile TEXT, workspace_mode TEXT,
  repository TEXT, base_ref TEXT, base_commit TEXT,
  workspace TEXT, branch TEXT, workspace_created INTEGER, workspace_owner TEXT,
  allowed_paths TEXT/*json*/, acceptance_criteria TEXT/*json*/,
  timeout_seconds INTEGER, model TEXT,
  session_id TEXT, pid INTEGER, pid_created REAL,
  owner_instance TEXT, parent_task_id TEXT, kind TEXT /*new|resume|retry*/, attempt INTEGER,
  exit_code INTEGER, summary TEXT, error TEXT, failure_kind TEXT,
  warnings TEXT/*json*/, changed_files TEXT/*json*/, usage TEXT/*json*/,
  created_at TEXT, started_at TEXT, finished_at TEXT, updated_at TEXT)
events(id INTEGER PK, task_id TEXT, ts TEXT, agent TEXT, event_type TEXT, payload TEXT)
instances(instance_id TEXT PK, pid INTEGER, pid_created REAL, supervisor TEXT, started_at TEXT)
```

- Task ID：`task_<yyyymmddHHMMSS>_<8 hex>`。
- 时间：UTC ISO-8601。
- 原始日志：`<data_dir>/logs/tasks/<task_id>/stdout.log|stderr.log`（逐行脱敏）。
- Bridge 日志：stderr + `<data_dir>/logs/bridge.log`。

## 6. 生命周期与并发

```
queued ─► starting ─► running ─► succeeded | failed | timed_out | cancelled | interrupted
  │          │
  └──────────┴──► cancelled | failed | interrupted | timed_out
```

- 每个任务一个 asyncio Task：先获取 Agent 信号量，再获取全局信号量（避免占用全局槽位等待繁忙 Agent）。
- `starting`：创建 Worktree、构建命令、启动进程。进程启动成功 → `running`。
- 超时：`asyncio.timeout(timeout_seconds)` 包裹 `starting+running`；超时 → 终止 Job → `timed_out`。
- 结果判定：进程退出码 0 且 Adapter 报告 success → `succeeded`；否则 `failed` 并分类。
- 结束后计算 `changed_files`（worktree 任务）并审计 `allowed_paths`。

### 进程退出与重启

| 场景 | 处理 |
| --- | --- |
| MCP Client 正常退出（stdin EOF） | `lifespan` 退出时取消本实例全部运行中任务，终止 Job，标记 `interrupted`（保留 session_id，可 `resume_task`） |
| Bridge 崩溃 / 被强杀 | Job Object `KILL_ON_JOB_CLOSE` 由内核终止 Worker 进程树 |
| 重启 | 实例表中 PID+创建时间已不存在的实例 → 其非终态任务：若 Worker PID+创建时间仍存活则终止 → 标记 `interrupted` |
| 多实例 | 各实例只管理自己 `owner_instance` 的任务；查询可跨实例（共享 SQLite） |

`queued` 任务在重启后也标记为 `interrupted`（不自动重跑，避免意外额度消耗），由 Supervisor 决定 `retry_task`。

## 7. 递归防护

1. Supervisor 身份：`--supervisor` / `AGENT_BRIDGE_SUPERVISOR`（启动配置，Tool 参数无法修改）。派发目标 == Supervisor → 拒绝。
2. Worker 上下文检测（两层，任一命中即视为 Worker 上下文）：
   - 环境变量 `AGENT_BRIDGE_PARENT_TASK_ID`（Bridge 为每个 Worker 设置）。
   - 命名 Job Object：每个任务的 Job 命名为 `AgentBridge.Job.<task_id>`。新启动的 Bridge 打开数据库中所有运行中任务的 Job，调用 `IsProcessInJob(当前进程)`。Job 由子进程继承且未允许 breakaway，因此不依赖 CLI 是否传递环境变量。
3. Worker 上下文中且 `allow_recursive_dispatch=false` → 所有派发类工具返回 `recursive_dispatch_forbidden`；查询类工具仍可用。
4. Adapter 层尽量对 Worker 禁用 AgentBridge MCP Server（Codex 已实现；Kiro/Antigravity 无单次运行禁用参数，依赖第 2 层）。

## 8. 工作区

- 写任务：`git worktree add -b agent/<task_id> <data_dir>/worktrees/<task_id> <base_commit>`。
- 只读任务：默认也使用 worktree（隔离、可复现）；显式 `workspace_mode="shared"` 时直接在仓库目录运行。
- Diff：`git add -A -N`（仅 worktree 自己的 index，使未跟踪文件可见）后 `git diff <base_commit>`；`--name-status`、`--stat`、完整 diff 分页（按字符偏移）。
- 清理：仅限 DB 记录的、位于 `<data_dir>/worktrees/` 下且分支前缀为 `agent/` 的工作区；有未提交修改需 `force`。
- 参数安全：所有 git 调用使用参数数组；ref 不允许以 `-` 开头，并使用 `--end-of-options`。

## 9. 权限四层说明（返回给 Supervisor 的 `enforcement` 字段）

| 层 | Codex | Kiro | Antigravity |
| --- | --- | --- | --- |
| 提示词约束 | ✔ | ✔ | ✔ |
| CLI 原生 | sandbox_mode | trust-tools 白名单 | --mode |
| 操作系统 | Codex Windows sandbox（写入限制在工作区） | `--sandbox`（仅 restricted_exec，未验证） | `--sandbox`（仅 restricted_exec，未验证） |
| 事后审计 | git diff + allowed_paths 越界检查 | 同左 | 同左 |

## 10. 安全

- `.cmd/.bat` 入口：拒绝含 `" % ! ^ & | < >`、CR/LF、NUL 的参数；提示词永不进入命令行。
- 危险参数黑名单：`--dangerously-bypass-approvals-and-sandbox`、`--yolo`、`--dangerously-skip-permissions`、`--trust-all-tools`、`danger-full-access`。
- 脱敏：OpenAI `sk-`、GitHub `ghp_/gho_/github_pat_`、AWS `AKIA`、Google `AIza`、`Bearer xxx`、JWT、`*_API_KEY=`/`token=`/`password=` 键值。
- 限额：`max_concurrent_tasks`、`max_queued_tasks`、`max_timeout_seconds`、`max_retries_per_task`、日志单页上限、summary 截断。
- 不记录环境变量；不读取、不复制任何 Agent 的凭证文件。

## 11. MCP Tools

| Tool | 说明 |
| --- | --- |
| `list_agents` | 配置、能力、Supervisor 标记（不执行外部命令） |
| `health_check(agent?)` | 实时检测（并行、带超时） |
| `dispatch_task` / `dispatch_batch` | 见 R5/R6 |
| `list_tasks` / `get_task_status` / `get_task_result` / `get_task_logs` / `wait_tasks` | 查询 |
| `cancel_task` / `get_task_diff` | 控制与审计 |
| `resume_task` / `send_message` / `retry_task` / `cleanup_workspace` | P1 |

错误统一抛出 `ToolError("[<code>] <message>")`，Supervisor 可按错误码处理。

## 12. 测试策略

| 层 | 内容 | 是否真实 CLI |
| --- | --- | --- |
| unit | 配置、状态机、脱敏、权限、各 Adapter 解析（使用 Phase 0 实测样本 + 文档样本）、Git worktree（真实 git）、Job Object（真实进程树） | 否（Adapter 解析为样本测试） |
| integration | 通过真实 stdio 启动 MCP Server + 假 Agent Adapter（Python 脚本模拟 CLI），覆盖派发、并行、超时、取消、diff、递归防护、重启恢复 | 否（Mock，测试报告中单列） |
| e2e | `-m real_agent`：真实 codex / kiro-cli / agy | 是 |

## 13. 已知限制

- STDIO 模式下任务生命周期绑定 MCP Client；常驻调度服务为 Phase 2。
- `send_message` 运行中注入暂不支持（三个 Headless 接口均为单回合）；终态任务上等价于 `resume_task`。
- Kiro CLI 官方 Windows 要求为 Windows 11；本机为 Windows 10 19044，需实测。
- 多实例共享数据目录时，并发上限按实例计算。
