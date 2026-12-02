# AgentBridge 需求规格（Requirements）

> 来源：《Windows Native Multi-Agent MCP Bridge 项目开发任务书》与《AgentBridge 轻量化通用性补充需求》（冲突时以补充需求为准）。
> 验收条件采用 EARS 语法：`WHEN`（事件）、`IF … THEN`（异常）、`WHILE`（状态）、`WHERE`（可选特性）、无前缀（普适）。
> "系统" 指 AgentBridge MCP Server 及其内部模块。

## 0. 术语

| 术语 | 含义 |
| --- | --- |
| Agent ID | 配置文件 `[agents.<id>]` 中的字符串标识，不是产品枚举 |
| Adapter | 实现 `BaseAgentAdapter` 的类，负责某种 Agent CLI 的命令构建、输出解析、健康检测 |
| Supervisor | 通过 MCP 调用 AgentBridge 的主 Agent，身份来自启动参数 `--supervisor` 或环境变量 `AGENT_BRIDGE_SUPERVISOR` |
| Worker | 被 AgentBridge 以 Headless 方式启动的 Agent 进程 |
| Worker 上下文 | AgentBridge 进程运行在某个 Worker 进程树之内（即被 Worker 间接启动） |
| 终态 | `succeeded` / `failed` / `timed_out` / `cancelled` / `interrupted` |

## 1. 范围

**在范围内（MVP + P1）**：MCP STDIO Server、配置驱动的 Agent Registry、Codex/Kiro/Antigravity 三个 Headless Adapter、异步/批量派发、状态/结果/日志/Diff 查询、超时与取消、SQLite 持久化、Windows Job Object 进程树管理、Git Worktree 隔离、权限配置档、递归调用防护、resume/retry/cleanup、MCP 客户端注册脚本与文档、真实 CLI 端到端测试。

**不在范围内**：插件包与自动发现、Provider/Transport 双层抽象、多级 Supervisor、递归调度、DAG 引擎、Event Bus、A2A、分布式/远程执行、智能路由、Web Dashboard、Linux/macOS 适配、Computer Use/GUI 自动化/TUI 解析、WSL/Docker/tmux。

---

## R1 配置驱动的 Agent Registry

**User Story**：作为用户，我希望通过配置文件增删、启用或禁用任意数量的 Agent，而不修改核心代码。

1. THE 系统 SHALL 使用字符串 Agent ID 标识 Agent，且 MCP Tool 参数中只接受 Agent ID。
2. THE 系统 SHALL 从 TOML 配置文件的 `[agents.<id>]` 表加载任意数量的 Agent，每个 Agent 通过 `adapter` 字段选择 Adapter（缺省时等于 Agent ID）。
3. WHEN 配置中某 Agent 的 `enabled = false`，THE 系统 SHALL 不允许向该 Agent 派发任务，并在 `list_agents` 中标识为 disabled。
4. IF 配置引用了未注册的 Adapter 名称，THEN THE 系统 SHALL 在启动时记录配置错误并将该 Agent 标记为不可用，其余 Agent 正常工作。
5. IF 某 Agent 的 CLI 未安装或未登录，THEN THE 系统 SHALL 仍然正常启动，并在健康检查中报告该 Agent 的具体原因。
6. THE 系统 SHALL 允许为每个 Agent 指定 CLI 绝对路径、并发上限、模型、额外参数和各权限档位的 CLI 参数。
7. WHERE 未提供配置文件，THE 系统 SHALL 使用内置默认配置（codex、kiro、antigravity 三个 Agent）。
8. THE 系统 SHALL 允许通过 `adapter = "module:Class"` 引用外部 Adapter 类，新增 Adapter 时无需修改 Scheduler、生命周期或 MCP Tool 代码。

## R2 统一 Adapter 接口与能力描述

1. THE 系统 SHALL 定义统一 `BaseAgentAdapter` 接口，包含：可用性检测、能力描述、运行任务（新建/恢复）、输出事件解析、结果归纳。
2. THE Adapter SHALL 声明以下能力布尔值：`non_interactive`、`structured_output`、`session_resume`、`cancel`、`send_message`（运行中追加指令）。
3. WHEN Supervisor 请求某 Agent 不支持的能力，THE 系统 SHALL 返回错误码 `capability_not_supported`，且不影响其他功能。
4. THE MCP Tool 层 SHALL NOT 直接拼接任何 Agent 的 CLI 参数。

## R3 Supervisor 身份与递归防护

1. THE 系统 SHALL 从启动参数 `--supervisor <agent_id>` 或环境变量 `AGENT_BRIDGE_SUPERVISOR` 读取 Supervisor 身份，并且 SHALL NOT 接受普通工具请求自行声明 Supervisor 身份。
2. IF 派发目标 Agent ID 等于当前 Supervisor ID，THEN THE 系统 SHALL 拒绝派发并返回 `self_dispatch_forbidden`。
3. WHEN 系统检测到自身运行于 Worker 上下文（进程属于某个运行中任务的 Job Object，或继承了 `AGENT_BRIDGE_PARENT_TASK_ID` 环境变量），且 `allow_recursive_dispatch = false`，THE 系统 SHALL 拒绝所有派发类工具（dispatch/batch/resume/retry/send_message）并返回 `recursive_dispatch_forbidden`。
4. THE 系统 SHALL 为 Worker 进程设置 `AGENT_BRIDGE_PARENT_TASK_ID` 与 `AGENT_BRIDGE_DEPTH` 环境变量。
5. WHERE Adapter 能确认 Worker CLI 配置中注册了 AgentBridge MCP Server，THE Adapter SHALL 在本次 Worker 运行中禁用该 Server（例如 Codex `-c mcp_servers.<name>.enabled=false`）。
6. WHERE 未配置 Supervisor 身份，THE 系统 SHALL 在 `health_check` 中给出警告。

## R4 健康检查与 CLI 检测

1. WHEN 调用 `health_check`，THE 系统 SHALL 并行检测每个已启用 Agent 的：可执行文件路径解析、入口类型（.exe/.cmd/.bat）、版本、认证状态（若 CLI 提供无额度消耗的检测命令）、错误分类。
2. THE 健康检查 SHALL 为每个外部命令设置超时（默认 20 秒），超时视为 `unavailable` 而非挂起。
3. THE 健康检查 SHALL 报告 Bridge 自身状态：版本、数据目录、SQLite、Git 可用性、Job Object 可用性、Supervisor 身份、是否处于 Worker 上下文。
4. THE 系统 SHALL NOT 在健康检查中调用会消耗模型额度的命令。

## R5 异步任务派发（dispatch_task）

1. WHEN 调用 `dispatch_task`，THE 系统 SHALL 校验参数、创建任务记录并在不等待 Worker 执行的情况下返回 `task_id`、`agent`、`status=queued`、`workspace`、`branch`、`created_at`。
2. THE 系统 SHALL 生成全局唯一的 Task ID（跨多个 Bridge 实例不冲突）。
3. IF Agent 不存在、被禁用、仓库路径无效、`base_ref` 无法解析、权限档位未知，THEN THE 系统 SHALL 同步返回明确的错误码，不创建运行中任务。
4. THE 系统 SHALL 将 `title`、`prompt`、`allowed_paths`、`acceptance_criteria` 组装成结构化任务提示词发送给 Worker，并通过 stdin 传递提示词。
5. IF 排队任务数达到 `max_queued_tasks`，THEN THE 系统 SHALL 拒绝新任务并返回 `queue_full`。

## R6 批量派发与并发控制（dispatch_batch）

1. WHEN 调用 `dispatch_batch`，THE 系统 SHALL 逐项校验并派发任务，单项失败只在该项结果中报告错误，不影响其他项。
2. THE 系统 SHALL 同时遵守全局 `max_concurrent_tasks` 与每个 Agent 的 `max_concurrent_tasks`；超出部分保持 `queued`。
3. THE 系统 SHALL 为每个任务独立计时超时、独立处理错误。
4. WHEN 同一批次内多个写任务针对同一仓库且 `allowed_paths` 重叠，THE 系统 SHALL 在返回中给出冲突警告。

## R7 任务生命周期

1. THE 系统 SHALL 使用状态集合 `queued → starting → running → {succeeded, failed, timed_out, cancelled, interrupted}`，并校验每次状态转换；非法转换 SHALL 被拒绝并记录。
2. THE 系统 SHALL 记录创建、开始、结束、更新时间，Agent ID，Session ID，进程 PID，退出码，失败分类。
3. THE 系统 SHALL 区分"进程退出码"与"业务结论"：`succeeded` 仅表示 Worker 进程正常结束且 Agent 报告成功，不代表通过验收。
4. THE 系统 SHALL 对失败原因进行分类：`cli_not_found`、`auth_required`、`quota_exceeded`、`permission_denied`、`agent_error`、`process_error`、`timeout`、`cancelled`、`interrupted`、`workspace_error`、`config_error`、`capability_not_supported`、`unknown`。

## R8 查询类工具

1. WHEN 调用 `list_tasks`，THE 系统 SHALL 支持按 agent、status 过滤并分页返回任务摘要。
2. WHEN 调用 `get_task_status`，THE 系统 SHALL 返回状态、时间、Session ID、最近一条事件摘要，不返回完整日志。
3. WHEN 调用 `get_task_result`，THE 系统 SHALL 返回统一结果结构（task_id、agent、status、session_id、summary、exit_code、changed_files、git_branch、base_commit、commit_sha、test_results、warnings、error、duration_seconds），并明确区分 Worker 自述（`worker_report`，标记为不可信内容）与 Bridge 核实信息（`verification`）。
4. WHEN 调用 `get_task_logs`，THE 系统 SHALL 按偏移量和数量分页返回统一事件或原始 stdout/stderr 行，单页大小有上限。
5. WHEN 调用 `wait_tasks`，THE 系统 SHALL 等待指定任务全部（或任一）进入终态，或在超时（默认 30 秒，上限 600 秒）后返回当前状态。
6. THE 默认返回 SHALL NOT 包含完整日志或完整 Diff；仅在显式请求时分页返回。

## R9 取消与超时

1. WHEN 调用 `cancel_task` 且任务未处于终态，THE 系统 SHALL 终止该任务的整个进程树并将状态置为 `cancelled`。
2. WHEN 任务运行时间超过 `timeout_seconds`，THE 系统 SHALL 终止进程树并将状态置为 `timed_out`。
3. WHEN 取消一个 `queued` 任务，THE 系统 SHALL 直接将其置为 `cancelled` 且不启动进程。
4. IF 任务已处于终态，THEN `cancel_task` SHALL 返回当前状态且不报错。

## R10 Windows 原生进程管理

1. THE 系统 SHALL 使用参数数组启动进程，SHALL NOT 通过 Shell 拼接用户输入。
2. THE 系统 SHALL 支持 `.exe`、`.cmd`、`.bat` 入口；WHEN 入口为 `.cmd/.bat`，THE 系统 SHALL 拒绝包含 `" % ! ^ & | < >` 或换行的参数，以防止 cmd.exe 注入。
3. THE 系统 SHALL 正确处理包含空格与中文字符的路径（通过进程 `cwd` 与参数数组传递）。
4. THE 系统 SHALL 以 UTF-8 解码子进程输出（非法字节替换），并非阻塞地并发读取 stdout 与 stderr。
5. THE 系统 SHALL 将每个 Worker 进程分配到设置了 `KILL_ON_JOB_CLOSE` 的 Windows Job Object；取消、超时时终止整个 Job；Job Object 不可用时回退到 `taskkill /T /F`。
6. WHEN Bridge 进程异常退出，THE Job Object SHALL 确保 Worker 进程树随之终止，不留孤儿进程。
7. THE MCP Server 的 stdout SHALL 只用于 MCP 协议；所有内部日志 SHALL 写入 stderr 或日志文件；Worker 进程 SHALL NOT 继承 Bridge 的 stdout。

## R11 Git Worktree 工作区隔离

1. WHEN 派发写类任务（权限档位非 `read_only`），THE 系统 SHALL 为任务创建独立分支 `agent/<task_id>` 与独立 Worktree（位于数据目录下），基于固定的 `base_commit`。
2. IF 写类任务请求 `workspace_mode = shared`，THEN THE 系统 SHALL 拒绝并返回 `shared_write_forbidden`。
3. WHERE 任务为只读且 `workspace_mode = shared`，THE 系统 SHALL 在指定仓库目录内直接运行 Worker。
4. THE 系统 SHALL 在创建前检测 Git 仓库、解析 `base_ref` 为提交 SHA，并拒绝以 `-` 开头的 ref 或分支名。
5. WHEN 用户主工作区存在未提交修改，THE 系统 SHALL 在任务警告中说明这些修改不会出现在 Worker 工作区中，并且 SHALL NOT 修改用户主工作区。
6. WHERE 配置了 `allowed_repository_roots`，THE 系统 SHALL 拒绝不在这些根目录下的仓库（使用规范化绝对路径比较，防止路径穿越）。
7. THE Worker SHALL NOT 被 Bridge 指示执行 Push、Merge、Rebase 或修改主分支；Bridge 自身 SHALL NOT 执行这些操作。

## R12 Diff 获取（get_task_diff）

1. WHEN 调用 `get_task_diff`，THE 系统 SHALL 返回相对 `base_commit` 的修改文件列表（含未跟踪文件）、`--stat` 摘要，以及可选的分页完整 Diff。
2. THE 系统 SHALL 将修改文件与 `allowed_paths` 比对，并在结果中列出越界文件。

## R13 权限与安全

1. THE 系统 SHALL 支持权限档位 `read_only`、`workspace_write`、`restricted_exec`、`custom`，默认档位来自配置（默认 `read_only`）。
2. THE 每个 Adapter SHALL 将档位映射到该 CLI 原生的权限/沙箱参数，并在结果中说明各层约束的实际强度（提示词约束 / CLI 原生 / 操作系统 / 事后 Diff 审计）。
3. THE 系统 SHALL 明确标识 `allowed_paths` 仅为行为指导及事后审计，不是强制访问控制。
4. THE 系统 SHALL NOT 默认启用全权限或全工具自动审批；IF `custom` 档位参数包含已知的全权限参数（如 `--dangerously-*`、`--trust-all-tools`、`--yolo`）且 `allow_dangerous_flags = false`，THEN THE 系统 SHALL 拒绝该任务。
5. THE 系统 SHALL 在写入日志、数据库与返回 Supervisor 前过滤凭证类敏感信息（API Key、Bearer Token、JWT、`*_API_KEY=` 等）。
6. THE 系统 SHALL 限制：最大并发、最大排队数、单任务最大重试次数、单任务最大超时。
7. THE 返回给 Supervisor 的 Worker 文本 SHALL 标记为不可信内容并截断到上限长度。

## R14 统一事件与日志

1. THE 系统 SHALL 将各 Agent 原始输出转换为统一事件：`task.created`、`task.started`、`agent.message`、`agent.tool_call`、`agent.tool_result`、`agent.permission_required`、`agent.warning`、`agent.error`、`task.completed`、`task.failed`、`task.cancelled`（另含 `task.timed_out`、`task.interrupted`、`agent.session`、`agent.usage`）。
2. THE 统一事件 SHALL 包含 `timestamp`、`task_id`、`agent`、`event_type`、`payload`。
3. THE 系统 SHALL 保存经过脱敏的原始 stdout/stderr 日志文件用于调试。

## R15 持久化与重启恢复

1. THE 系统 SHALL 使用 SQLite（WAL 模式）持久化任务、事件与 Bridge 实例记录，数据目录可配置且默认不在源码仓库内。
2. WHEN Bridge 启动，THE 系统 SHALL 找出其所属实例已不存在的非终态任务，终止残留进程（若 PID 与创建时间匹配），并将其标记为 `interrupted`（`failure_kind = interrupted`）。
3. WHEN MCP Client 正常断开（stdin EOF）导致 Bridge 退出，THE 系统 SHALL 终止本实例的运行中任务并标记为 `interrupted`，保留 Session ID 以便后续 `resume_task`。
4. THE 系统 SHALL 允许多个 Bridge 实例（不同 Supervisor）共享同一数据目录而不互相误判任务状态。

## R16 P1 能力

1. WHEN 调用 `resume_task` 且原任务处于终态、具有 Session ID、Adapter 支持恢复，THE 系统 SHALL 创建一个关联原任务的新任务，在原工作区内以原会话继续执行。
2. WHEN 调用 `send_message`，IF 任务正在运行且 Adapter 不支持运行中输入，THEN THE 系统 SHALL 返回 `capability_not_supported` 并提示改用 `resume_task`；IF 任务已处于终态，THEN THE 系统 SHALL 等价于 `resume_task`。
3. WHEN 调用 `retry_task`，THE 系统 SHALL 使用原参数在新工作区创建新任务；IF 重试次数超过 `max_retries_per_task`，THEN THE 系统 SHALL 拒绝。
4. WHEN 调用 `cleanup_workspace`，THE 系统 SHALL 只删除由本系统为该任务创建并记录在数据库中的 Worktree（及可选分支）；IF Worktree 有未提交修改且未指定 `force`，THEN THE 系统 SHALL 拒绝；IF 任务仍在运行，THEN THE 系统 SHALL 拒绝。

## R17 MCP 客户端集成

1. THE 系统 SHALL 提供入口 `python -m agent_bridge.server --supervisor <id> [--config <path>] [--data-dir <path>]`，以及 console script `agent-bridge`。
2. THE 项目 SHALL 提供 Codex、Kiro、Antigravity 作为 Supervisor 的 MCP 配置文档与 PowerShell 注册脚本；脚本 SHALL 备份并合并现有配置，SHALL NOT 覆盖已有其他 MCP Server。
3. THE 项目 SHALL 提供卸载/恢复说明与连通性检测脚本。

## R18 Supervisor 协作规则

1. THE 项目 SHALL 提供 Supervisor 规则模板（AGENTS.md / steering），涵盖任务拆分、验收标准、并行派发、独立审查、不信任 Worker 自述、禁止自动推送等规则。

## R19 测试与验证

1. THE 项目 SHALL 提供单元测试、集成测试（使用假 Agent 进程，标记为 Mock）与真实 CLI 端到端测试（标记 `real_agent`，默认跳过）。
2. THE 测试报告 SHALL 明确区分 Mock 测试结果与真实 Agent 测试结果；未经真实验证的能力 SHALL 在兼容性矩阵中标注为"未验证"。
3. THE 新增一个测试 Adapter 的测试 SHALL 不修改 Scheduler 或 MCP Tool 代码。

## R20 Phase 0 技术验证

1. THE 项目 SHALL 输出兼容性矩阵（`docs/agent-compatibility.md`），记录每个 Agent 在本机的安装、版本、非交互执行、结构化输出、工作目录、认证复用、权限、Session、恢复、取消、并行、费用的验证结果与证据。
2. IF 某能力无法通过真实 CLI 验证，THEN 文档 SHALL 标注为阻塞或未验证，并给出替代方案，SHALL NOT 以模拟结果代替。
