# Windows Native Multi-Agent MCP Bridge

## 1. 项目背景

目前我同时拥有并使用以下三个 AI Coding Agent：

- OpenAI Codex
- AWS Kiro
- Google Antigravity

这三个 Agent 均拥有独立的模型能力、上下文管理、代码编辑能力、终端工具及开发环境。

目前它们相互独立，缺乏统一的任务调度与协作机制。我希望构建一套异构 Multi-Agent 协作系统，从三个 Agent 中选择一个作为主 Agent（Supervisor / Orchestrator），由主 Agent 负责需求分析、架构设计、任务拆解、任务分配、代码审查和最终验收，剩余两个 Agent 作为 Worker 执行具体任务。

初始方案考虑过 AWS Labs 的 CLI Agent Orchestrator（CAO），但该项目依赖 tmux 等组件，不支持 Windows 原生运行，且部分通信机制依赖终端会话管理，不完全符合我的技术偏好。

因此，决定自行开发一个轻量级、Windows 原生运行、基于 MCP 和 Agent 原生程序化接口的 Multi-Agent Bridge。

项目暂定名：**AgentBridge**。

## 2. 项目目标

实现一个本地 MCP Server，使任意一个支持 MCP Client 的 Coding Agent 均可以作为主 Agent，通过标准 MCP 工具调用其他 Coding Agent。

预期效果：

1. 用户只需要与主 Agent 进行交互。
2. 主 Agent 能够自主拆解需求并分配任务。
3. 多个 Worker Agent 能够并行执行任务。
4. 主 Agent 能够查询执行状态、获取结果、追加指令、取消任务。
5. Worker Agent 能够修改代码、执行测试、分析项目及完成其他开发任务。
6. 主 Agent 能够获取 Worker 的代码修改、测试结果及执行摘要。
7. 不同 Worker 之间具备独立的工作目录，避免并行修改造成冲突。
8. 支持不同 Agent 之间动态切换主从角色。
9. 尽可能复用各 Agent 已有的 CLI 登录状态及账户权限，而不是重新调用底层模型 API。
10. 整个系统能够在 Windows 10/11 原生环境下运行。

## 3. 核心约束

以下为必须遵守的技术约束：

- 不使用 Computer Use。
- 不使用 GUI 自动化。
- 不使用截图识别或模拟鼠标、键盘输入。
- 不依赖 tmux。
- 不依赖 WSL、Docker 或 Linux 环境。
- 不通过解析交互式 TUI 画面获取执行结果。
- 优先使用 Agent 官方提供的 Headless CLI、ACP 或 SDK。
- 不重新实现各 Coding Agent 已经具备的模型推理及工具调用能力。
- 不强制依赖额外的付费模型 API。
- 不引入没有必要的大型 Agent Framework。
- 不将账户凭证、Token 或 API Key 写入日志、数据库或版本控制系统。
- 不绕过官方认证、权限限制或产品使用政策。

本项目是一个 Agent 编排及协议桥接层，而不是新的 AI Coding Agent。

## 4. 总体架构

采用以下架构：

```
                    User
                      |
              Supervisor Agent
          Codex / Kiro / Antigravity
                      |
                 MCP Protocol
                      |
              AgentBridge Server
                      |
    +-----------------+-----------------+
    |                 |                 |
Task Scheduler   Session Manager   Workspace Manager
    |                 |                 |
    +-----------------+-----------------+
                      |
                Agent Adapters
          +-----------+-----------+
          |           |           |
        Codex        Kiro     Antigravity
        Adapter     Adapter     Adapter
          |           |           |
        CLI/SDK     CLI/ACP     CLI/ACP
          |           |           |
       Worktree A  Worktree B  Worktree C
```

主 Agent 负责智能决策，AgentBridge 负责确定性的任务调度、进程管理、状态维护和通信，Worker Agent 负责实际任务执行。

AgentBridge 本身不应依赖 LLM 来完成任务路由。

## 5. Agent 角色设计

### 5.1 Supervisor Agent

主 Agent 负责：

- 分析用户需求。
- 理解现有项目及代码结构。
- 制定技术方案。
- 拆分开发任务。
- 定义任务依赖关系。
- 指定 Worker Agent。
- 定义任务范围及验收标准。
- 监督任务执行。
- 审查 Worker 提交的代码。
- 要求 Worker 返工。
- 进行代码集成和最终测试。
- 向用户汇报执行结果。

默认使用 Codex 作为 Supervisor。

### 5.2 Worker Agent

Worker Agent 负责：

- 接收结构化任务。
- 在指定工作目录内执行任务。
- 分析代码。
- 编写和修改代码。
- 执行命令及测试。
- 输出执行结果。
- 根据后续指令继续执行或修复问题。

默认使用 Kiro 和 Antigravity 作为 Worker。

### 5.3 动态角色切换

角色不能硬编码。

系统应支持以下组合：

| Supervisor  | Worker 1 | Worker 2    |
| ----------- | -------- | ----------- |
| Codex       | Kiro     | Antigravity |
| Kiro        | Codex    | Antigravity |
| Antigravity | Codex    | Kiro        |

应防止 Agent 将任务递归派发给自身，或者 Worker 在未经授权的情况下继续调用其他 Worker，造成循环调用、无限递归和额度消耗。

## 6. 技术栈

建议采用：

| 组件          | 技术选型                                 |
| ------------- | ---------------------------------------- |
| 开发语言      | Python 3.12+                             |
| MCP Server    | 官方 MCP Python SDK                      |
| MCP Transport | STDIO，后续可扩展 Streamable HTTP        |
| 数据校验      | Pydantic                                 |
| 并发执行      | asyncio                                  |
| 进程管理      | asyncio subprocess / Windows Job Objects |
| 数据存储      | SQLite                                   |
| 配置管理      | TOML 或 YAML                             |
| 工作区隔离    | Git Worktree                             |
| 日志管理      | Python logging / JSONL                   |
| 包及依赖管理  | uv                                       |
| 测试框架      | pytest / pytest-asyncio                  |
| 开发环境      | Windows Native                           |

以上为建议选型。如果存在更合理的替代方案，可以在 Design 阶段提出，但不得违反项目核心约束。

首个版本不需要前端界面、Web Dashboard、Redis、Celery、消息中间件或分布式架构。

## 7. Agent Adapter 抽象层

系统应建立统一的 Agent Adapter 接口，不允许将各 Agent 的 CLI 命令直接耦合在 MCP Tool 内部。

建议提供以下抽象能力：

```
class BaseAgentAdapter:

    async def check_availability(self):
        ...

    async def get_capabilities(self):
        ...

    async def start_task(self, task):
        ...

    async def resume_task(self, session_id, prompt):
        ...

    async def cancel_task(self, task_id):
        ...

    async def get_status(self, task_id):
        ...

    async def parse_event(self, event):
        ...
```

实际接口可根据设计调整。

每一个 Agent Adapter 负责：

- CLI 路径检测。
- CLI 版本检测。
- 认证可用性检测。
- 功能兼容性检测。
- 构建执行参数。
- 设置工作目录。
- 启动子进程。
- 读取 stdout 和 stderr。
- 解析结构化输出。
- 提取 Session ID。
- 任务恢复。
- 进程取消。
- 错误分类。
- 将不同 Agent 的事件转换为统一格式。

未来应能够方便地增加 Claude Code、OpenCode、Cursor CLI 等其他 Agent，而无需重构任务调度核心。

## 8. 三种 Agent 的接入方式

### 8.1 Codex Adapter

优先研究 Codex CLI 的非交互式执行能力。

参考命令：

```
codex exec --json "Analyze the current repository"
```

需要验证：

- JSONL 事件格式。
- Session ID 提取方式。
- Session Resume 能力。
- 工作目录配置。
- Sandbox 和权限设置。
- Windows 原生进程管理。
- 已有账户认证复用。

参考文档：

- https://github.com/openai/codex
- https://learn.chatgpt.com/docs/cli/reference
- https://learn.chatgpt.com/docs/extend/mcp

### 8.2 Kiro Adapter

优先研究 Kiro CLI 的 Headless Mode 及 ACP。

参考命令：

```
kiro-cli chat --v3 --no-interactive --output-format stream-json "Analyze the current repository"
```

ACP 接入方式：

```
kiro-cli acp
```

需要验证：

- Windows 原生 CLI 支持情况。
- Headless 输出事件格式。
- ACP JSON-RPC 协议支持情况。
- Session 创建和恢复。
- 工具授权机制。
- 已有账户认证复用。
- 进程及会话生命周期管理。

参考文档：

- https://kiro.dev/docs/cli/headless/
- https://kiro.dev/docs/cli/acp/
- https://kiro.dev/docs/cli/reference/cli-commands/

### 8.3 Antigravity Adapter

优先研究 Antigravity CLI 的 Headless Mode 及 ACP。

参考命令：

```
agy -p "Analyze the current repository" --output-format stream-json
```

支持相关功能的版本可以研究 ACP：

```
agy acp
```

需要验证：

- Windows 原生 CLI 支持情况。
- Headless JSON / JSONL 输出。
- ACP 支持情况。
- Session ID 和会话恢复。
- 权限审批机制。
- 任务取消及超时机制。
- 已有 Google 账户认证复用。

参考文档：

- https://antigravity.google/docs/cli/headless/
- https://antigravity.google/docs/cli/reference
- https://antigravity.google/docs/cli/tutorial/

### 8.4 接入策略

首个版本优先实现 Headless CLI Adapter，以降低开发复杂度。

对于长期会话、运行中追加指令、双向事件流及高级权限交互，可在后续版本中引入 ACP 或其他官方程序化接口。

不得假设不同 Agent 的 CLI 参数、JSON 字段、权限行为及会话恢复机制完全一致。

以上命令仅作为技术调研起点。必须根据本机安装版本、官方文档及实际执行结果进行验证。

## 9. MCP Tools 设计

AgentBridge 应通过标准 MCP Tool 暴露以下能力。

| Tool              | 功能                | 优先级 |
| ----------------- | ------------------- | ------ |
| list_agents       | 获取已注册 Agent    | P0     |
| health_check      | 检测 CLI 和运行环境 | P0     |
| dispatch_task     | 异步派发单个任务    | P0     |
| dispatch_batch    | 批量派发并行任务    | P0     |
| list_tasks        | 查询任务列表        | P0     |
| get_task_status   | 获取任务状态        | P0     |
| get_task_result   | 获取任务执行结果    | P0     |
| get_task_logs     | 分页查询任务日志    | P0     |
| wait_tasks        | 等待指定任务完成    | P0     |
| cancel_task       | 取消正在执行的任务  | P0     |
| get_task_diff     | 获取代码修改        | P0     |
| resume_task       | 恢复会话并继续执行  | P1     |
| send_message      | 向 Worker 追加指令  | P1     |
| retry_task        | 重试失败任务        | P1     |
| cleanup_workspace | 清理任务工作区      | P1     |

### 9.1 dispatch_task

建议输入参数：

```
{
  "agent": "kiro",
  "title": "Implement authentication service",
  "prompt": "Implement JWT authentication and unit tests.",
  "repository": "D:/Projects/example",
  "base_ref": "HEAD",
  "workspace_mode": "worktree",
  "allowed_paths": [
    "src/auth",
    "tests/auth"
  ],
  "acceptance_criteria": [
    "All authentication tests pass",
    "No unrelated files are modified"
  ],
  "timeout_seconds": 1800,
  "permission_profile": "workspace_write"
}
```

建议返回：

```
{
  "task_id": "task_001",
  "agent": "kiro",
  "status": "queued",
  "workspace": "D:/AgentBridge/worktrees/task_001",
  "branch": "agent/task_001",
  "created_at": "ISO-8601 timestamp"
}
```

dispatch_task 必须尽快返回 Task ID，而不是等待 Worker 完成全部任务。

### 9.2 dispatch_batch

支持一次性向多个 Agent 分配独立任务。

应支持：

- 并行执行。
- 每个任务独立超时。
- 每个任务独立错误处理。
- 可配置最大并发数。
- 一项任务失败时不影响其他独立任务。

任务依赖关系及 DAG 调度可作为后续增强功能。

### 9.3 get_task_result

建议返回统一结构：

```
{
  "task_id": "task_001",
  "agent": "kiro",
  "status": "succeeded",
  "session_id": "provider_session_id",
  "summary": "Authentication service implemented.",
  "exit_code": 0,
  "changed_files": [
    "src/auth/service.py",
    "tests/auth/test_service.py"
  ],
  "git_branch": "agent/task_001",
  "base_commit": "base_commit_sha",
  "commit_sha": null,
  "test_results": [],
  "warnings": [],
  "error": null,
  "duration_seconds": 125
}
```

注意：进程正常退出不等于业务任务通过验收。Worker 的执行摘要、测试声明与实际验证结果应明确区分。

## 10. 任务生命周期管理

统一任务状态：

```
QUEUED
   |
STARTING
   |
RUNNING
   |
   +--- SUCCEEDED
   +--- FAILED
   +--- TIMED_OUT
   +--- CANCELLED
   +--- INTERRUPTED
```

应实现：

- 唯一 Task ID。
- 状态转换校验。
- 创建及更新时间记录。
- Agent 类型记录。
- Session ID 持久化。
- 任务超时。
- 执行日志持久化。
- 任务取消。
- 并发限制。
- 服务重启后的状态恢复。
- 失败原因分类。

MCP Server 使用 STDIO 时，其生命周期通常与 MCP Client 绑定。

因此 MVP 必须明确：

- MCP Client 正常退出时如何处理正在运行的任务。
- MCP Server 异常退出时如何避免孤儿进程。
- 服务重启后如何识别未完成任务。
- 哪些任务允许恢复，哪些任务只能标记为 INTERRUPTED。

后续可以引入独立的常驻 Scheduler Service，使长时间任务不依赖 MCP Client 的生命周期。

## 11. Windows 原生进程管理

Windows 兼容性是本项目的重点。

必须处理以下情况：

- `.exe`、`.cmd` 等不同形式的 CLI 入口。
- PATH 环境变量。
- 包含空格及中文字符的文件路径。
- 不同 CLI 的 UTF-8 输出。
- PowerShell 和 CMD 参数转义差异。
- 非阻塞读取 stdout 和 stderr。
- 子进程及孙进程的取消。
- 超时后的进程树清理。
- CLI 异常退出。
- MCP STDIO 协议流与日志输出隔离。

优先使用参数数组调用进程，避免拼接用户输入形成 Shell 命令。

对于需要通过 CMD 执行的入口，应建立受控的启动方式，防止 Shell Injection。

考虑使用 Windows Job Objects 管理任务进程树。

MCP Server 的 stdout 只能用于 MCP 协议通信，内部日志必须写入 stderr 或独立日志文件。

## 12. Git Worktree 工作区管理

禁止多个具备写权限的 Worker 默认在同一个工作目录中并行修改代码。

对于代码修改类任务，应自动创建独立 Git Worktree：

```
Project Repository
    |
    +--- Main Workspace
    |       Supervisor
    |
    +--- Worktree/task_001
    |       Kiro
    |
    +--- Worktree/task_002
            Antigravity
```

工作区管理器需要支持：

- Git Repository 检测。
- Base Commit 固定。
- 独立分支创建。
- 独立 Worktree 创建。
- 任务与工作区绑定。
- Git Status 获取。
- Git Diff 获取。
- 未跟踪文件识别。
- 修改文件列表获取。
- Worktree 清理。
- 分支清理。
- 防止误删除用户已有工作区。
- 防止覆盖已有未提交修改。

只读分析任务可以在经过授权的共享工作目录中执行。

Worker 不得默认自动 Push、Merge、Rebase 或修改主分支。

最终合并由 Supervisor 完成，并根据用户要求进行审批。

Worktree 仅提供工作目录隔离，不等同于安全沙箱。

## 13. 权限及安全管理

至少定义以下权限模式：

| Profile         | 用途                         |
| --------------- | ---------------------------- |
| read_only       | 代码分析、架构审查           |
| workspace_write | 指定工作区内的代码修改       |
| restricted_exec | 允许经过授权的构建和测试命令 |
| custom          | 由用户明确配置的其他权限     |

需要区分：

1. 提示词中的行为约束。
2. CLI 原生权限控制。
3. 操作系统实际访问控制。
4. 任务完成后的 Git Diff 审计。

不能将提示词中的 allowed_paths 视为强制访问控制。

如果无法通过 Agent 原生 Sandbox 或操作系统权限落实目录限制，应明确标识该限制仅用于行为指导及事后审计。

禁止默认启用全权限或全工具自动审批模式。

需要防止：

- Shell Injection。
- Path Traversal。
- 非授权目录访问。
- 任务递归调用。
- 无限重试。
- 无限并发。
- 凭证泄露。
- 日志敏感信息泄露。
- Worker 输出中的 Prompt Injection 导致 Supervisor 执行非授权操作。

## 14. 统一事件及日志系统

不同 Agent 的原始输出应通过 Adapter 转换为统一事件：

```
task.created
task.started
agent.message
agent.tool_call
agent.tool_result
agent.permission_required
agent.warning
agent.error
task.completed
task.failed
task.cancelled
```

统一事件应包含：

```
{
  "timestamp": "ISO-8601 timestamp",
  "task_id": "task_001",
  "agent": "kiro",
  "event_type": "agent.message",
  "payload": {}
}
```

需要保留必要的原始日志用于调试，但应进行敏感信息过滤。

不要将 Worker 的完整执行日志直接发送给 Supervisor，避免浪费主 Agent 上下文及 Token。

默认返回：

- 执行状态。
- 执行摘要。
- 修改文件。
- 测试结果。
- 错误信息。
- Git Diff 摘要。

仅在 Supervisor 主动请求时返回分页详细日志或完整 Diff。

## 15. 项目目录结构

建议采用以下结构：

```
agent-bridge/
├── pyproject.toml
├── uv.lock
├── README.md
├── AGENTS.md
├── .gitignore
├── configs/
│   └── agents.example.toml
├── src/
│   └── agent_bridge/
│       ├── server.py
│       ├── config.py
│       ├── models.py
│       ├── adapters/
│       │   ├── base.py
│       │   ├── registry.py
│       │   ├── codex.py
│       │   ├── kiro.py
│       │   └── antigravity.py
│       ├── scheduler/
│       │   ├── manager.py
│       │   └── lifecycle.py
│       ├── processes/
│       │   └── windows.py
│       ├── sessions/
│       │   └── manager.py
│       ├── workspace/
│       │   └── git_worktree.py
│       ├── storage/
│       │   └── sqlite.py
│       ├── security/
│       │   └── permissions.py
│       └── logging/
│           └── events.py
├── scripts/
│   ├── install.ps1
│   ├── doctor.ps1
│   └── register-mcp.ps1
├── tests/
│   ├── unit/
│   ├── integration/
│   └── e2e/
└── docs/
    ├── architecture.md
    ├── configuration.md
    ├── troubleshooting.md
    └── agent-compatibility.md
```

运行时数据库、任务日志和 Worktree 应使用可配置的独立数据目录，不应污染源代码仓库。

## 16. 配置文件设计

建议支持以下配置形式：

```
[bridge]
max_concurrent_tasks = 3
default_timeout_seconds = 1800
supervisor = "codex"

[agents.codex]
enabled = true
executable = "codex"
transport = "headless"
max_concurrent_tasks = 1

[agents.kiro]
enabled = true
executable = "kiro-cli"
transport = "headless"
max_concurrent_tasks = 1

[agents.antigravity]
enabled = true
executable = "agy"
transport = "headless"
max_concurrent_tasks = 1

[workspace]
mode = "git_worktree"
auto_cleanup = false

[security]
default_permission_profile = "read_only"
allow_recursive_dispatch = false
allow_auto_push = false
allow_auto_merge = false
```

以上配置仅为设计参考。

应允许用户指定各 CLI 的绝对路径，并支持不同 Provider 的独立参数及权限配置。

## 17. MCP Client 集成

需要提供三个 Agent 作为 Supervisor 时的接入文档。

Codex 的注册示例：

```
codex mcp add agent-bridge -- uv --directory "D:/Projects/agent-bridge" run python -m agent_bridge.server
```

实际启动命令应与最终 Python Package 入口一致。

同时提供：

- Codex MCP 配置说明。
- Kiro MCP 配置说明。
- Antigravity MCP 配置说明。
- 自动注册 PowerShell 脚本。
- MCP Tool 连通性检测。
- 卸载及配置恢复说明。

不得覆盖用户已有 MCP 配置。

Worker 运行时应避免自动继承可造成递归调度的 AgentBridge MCP Tool，必要时使用独立配置或禁用相关 Server。

## 18. Supervisor 协作规则

项目需要提供一份可供主 Agent 使用的 Supervisor Prompt 或 AGENTS.md 模板。

核心规则：

1. 收到用户需求后，先分析项目及任务范围。
2. 将复杂需求拆分为边界清晰的子任务。
3. 为每个子任务定义验收标准。
4. 根据任务性质选择合适的 Worker。
5. 对没有依赖关系的任务执行并行派发。
6. 避免不同 Worker 修改相同文件。
7. 不将完整主会话上下文无差别传给 Worker。
8. 获取 Worker 结果后必须进行独立审查。
9. 必要时要求 Worker 返工。
10. 不得仅凭 Worker 自述判断任务成功。
11. 最终执行集成测试并向用户汇报。
12. 未经授权不得自动推送远程仓库。
13. 对于简单任务，Supervisor 可以直接完成，不必强制派发。

Worker 分工应根据任务动态决定，不固定为某个 Agent 永远负责前端或后端。

## 19. 典型使用场景

用户向 Codex 提出：

“为当前项目添加完整的用户认证模块，包括后端 JWT 认证、登录注册页面及相关测试。”

预期工作流：

1. Codex 分析代码库并制定技术方案。
2. Codex 确定前后端 API Contract。
3. Codex 调用 AgentBridge 的 dispatch_batch。
4. Kiro 在独立 Worktree 内实现后端认证及测试。
5. Antigravity 在独立 Worktree 内实现前端页面及测试。
6. AgentBridge 管理两个任务的并行执行。
7. Codex 获取任务结果及 Git Diff。
8. Codex 进行代码审查。
9. 如果发现问题，调用 resume_task 或创建新的修复任务。
10. Codex 完成代码集成及最终测试。
11. Codex 向用户报告最终结果。

用户无需手动切换到其他 Agent 的 IDE 或终端。

## 20. 开发阶段规划

### Phase 0：技术可行性验证

在编写核心业务代码之前，完成三个 Agent 的真实接口验证。

需要验证：

- Windows CLI 安装及版本。
- 非交互式任务执行。
- JSON / JSONL 输出。
- 工作目录指定。
- 本地认证复用。
- 权限机制。
- Session ID 获取。
- 会话恢复。
- 进程取消。
- 两个 Agent 并行执行。
- 是否会产生额外 API 费用。

输出兼容性矩阵及技术验证报告。

若某项功能无法通过真实 CLI 支持，应明确标注，不得通过虚构接口、模拟成功结果或 GUI 自动化替代。

### Phase 1：MVP

实现：

- MCP STDIO Server。
- 三种 Agent Adapter。
- CLI 可用性检测。
- 异步任务派发。
- 并行任务执行。
- 状态查询。
- 结果获取。
- 日志查询。
- 超时和取消。
- SQLite 持久化。
- Windows 进程管理。
- Git Worktree 基础隔离。
- Codex 作为 Supervisor 的完整端到端测试。

### Phase 2：高级协作能力

实现：

- Session Resume。
- ACP Adapter。
- 运行中追加指令。
- 任务重试。
- 任务依赖关系。
- DAG 调度。
- 更完整的权限管理。
- 动态 Supervisor 切换。
- 独立常驻任务调度服务。
- Streamable HTTP Transport。

### Phase 3：可选增强

在核心功能稳定后再评估：

- Web Dashboard。
- 实时日志查看。
- 多项目管理。
- GitHub Pull Request 集成。
- 任务历史统计。
- Token 及额度监控（仅在官方接口提供相关信息时）。
- 更多 Agent Provider。
- Agent 能力及任务适配度路由。

不要在 MVP 阶段过度设计。

## 21. 验收标准

项目至少满足以下条件：

- 在 Windows 原生环境成功安装及运行。
- 不需要 WSL、Docker、tmux 或 Computer Use。
- 能够检测 Codex、Kiro 和 Antigravity CLI。
- 三种 Agent 均能在各自支持的模式下被调用。
- Codex 可以通过 MCP 调用 AgentBridge。
- Codex 可以向 Kiro 派发任务。
- Codex 可以向 Antigravity 派发任务。
- Kiro 和 Antigravity 可以真实并行执行。
- 可以查询任务状态及执行结果。
- 可以取消任务及清理相应进程树。
- 支持任务超时。
- 可以处理 CLI 未安装、未登录、权限不足及执行失败等异常。
- 可以为代码修改任务自动创建独立 Git Worktree。
- 不同 Worker 不会默认修改相同工作目录。
- Supervisor 可以获取 Worker 的代码 Diff。
- 任务日志不会破坏 MCP STDIO 协议通信。
- 服务异常退出后不存在无法识别的任务状态。
- 不会记录或泄露用户账户凭证。
- 提供完整 README、安装指南及配置指南。
- 提供单元测试、集成测试及真实 CLI 端到端测试。
- 明确区分 Mock Test 与真实 Agent Test 的执行结果。
- 所有已声明完成的功能均有可验证的测试依据。

## 22. 对 Kiro 的开发执行要求

请使用 Kiro 的 Spec Driven Development 工作流进行项目开发。

首先创建：

```
.kiro/specs/agent-bridge/
├── requirements.md
├── design.md
└── tasks.md
```

具体要求：

1. 根据本文档生成结构化需求及 EARS Acceptance Criteria。
2. 检查当前 Windows 环境及三个 Agent 的实际 CLI 可用性。
3. 查阅官方文档，完成 Phase 0 技术验证。
4. 输出技术兼容性矩阵，识别潜在技术阻塞。
5. 制定详细技术设计、模块边界和数据模型。
6. 制定分阶段开发任务列表。
7. 按照 MVP 优先原则推进代码实现。
8. 每完成一个模块，补充对应测试。
9. 不得使用 Mock Test 冒充真实 CLI 验证。
10. 对于未经验证的能力，明确记录限制与替代方案。
11. 避免不必要的依赖及过度架构设计。
12. 最终提供可直接安装、配置、运行和维护的完整项目。

项目最终目标不是制作一个概念性 Demo，而是交付一个真正能够在日常软件开发中使用的、稳定的、低开销的异构多 Agent 协作基础设施。