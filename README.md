# AgentBridge — Windows Native Multi-Agent MCP Bridge

AgentBridge 是一个本地 MCP Server。支持 MCP Client 的 Coding Agent（Codex、Kiro、Antigravity 等）都可以作为主 Agent（Supervisor），用标准 MCP 工具把子任务派发给其他 Coding Agent（Worker）。主 Agent 可以查询任务状态，获取结果和代码 Diff，取消任务，或恢复 Worker 的会话。

- 在 Windows 上原生运行：不依赖 WSL、Docker、tmux，不使用 GUI 自动化或 Computer Use。
- 通过各 Agent 官方的 Headless CLI 调用 Worker，复用你已登录的账户，不额外调用付费模型 API。
- 每个写任务在独立的 Git worktree（分支 `agent/<task_id>`）中执行，不改动你的主工作区。
- 每个 Worker 的进程树放入 Windows Job Object：取消、超时或 Bridge 崩溃时，整棵进程树都会被终止。
- Agent 的类型、数量和主从角色都由配置与启动参数决定，没有写死在代码里。
- 结果分为三层：进程是否正常退出、Agent 声明了什么、是否通过验收。验收只由主 Agent 或你决定。

**第一次使用请看 [快速开始](docs/quickstart.md)**：安装、配置 Agent、为任意项目注册、派发任务、审查合并、清理和卸载。

**图形化管理（v0.2.0）**：双击桌面快捷方式 **AgentBridge Manager**（用 `.\scripts\create-manager-shortcut.ps1` 创建；或运行 `.\scripts\start-manager.ps1`），在浏览器（`http://127.0.0.1:8765`）中配置 Agent、为项目选择 Supervisor 与 Worker、一键注册 MCP、设置权限、查看任务、日志与 Diff。新手教程：[quickstart §0](docs/quickstart.md#0-用-manager-上手推荐)；完整说明：[docs/manager.md](docs/manager.md)。Manager 是可选的，关闭它不影响 MCP Server。

![AgentBridge Manager](docs/screenshots/04-project-detail.png)

## 当前验证状态（2026-12-02，Windows 10 21H2）

v0.2.0 代码上的真实回归：Codex 5 项、Kiro + Antigravity 11 项全部通过；Antigravity 无沙箱执行开关的关闭 → 开启 → 关闭流程已用真实 agy 验证。见 [test-report](docs/test-report.md)。

| | Codex | Kiro | Antigravity | CodeBuddy |
| --- | --- | --- | --- | --- |
| 作为 Worker：执行、写代码、resume、取消、并行 | ✅ | ✅ | ✅ | ✅（只有 read_only / workspace_write） |
| 作为 Worker：`restricted_exec`（自行运行构建/测试） | ✅ 有沙箱（看不到按用户安装的 Python） | ✅ 有操作系统沙箱（只约束 shell 命令） | ⚠️ 默认拒绝：Windows 10 上没有沙箱。可在 Manager 中显式开启无沙箱执行（白名单命令，无操作系统隔离） | ❌ 拒绝：Windows 上没有本地命令沙箱 |
| 作为 Supervisor | ✅ Codex | ✅ Kiro IDE、Kiro CLI | ✅ Antigravity CLI（项目级与用户级注册）；IDE 图形界面需手动验证 | 未接入（WorkBuddy 可手动配置 MCP，未验证） |

所有组合都用真实 Agent 测试过，包括在一个独立项目中由每个 Supervisor 并行调度另外两个 Agent。详见 [docs/agent-compatibility.md](docs/agent-compatibility.md) 和 [docs/test-report.md](docs/test-report.md)。

## 要求

- Windows 10 / 11 x64，Python 3.12+，Git for Windows（[uv](https://docs.astral.sh/uv/) 可由安装脚本安装）
- 作为 Worker 的 Agent CLI 已安装并登录：
  - **Codex**：Codex 桌面版自带的 `codex.exe`。AgentBridge 默认优先使用它，而不是 PATH 上的 npm 版 `codex`
  - **Kiro**：`kiro-cli`（`irm 'https://cli.kiro.dev/install.ps1' | iex`，然后 `kiro-cli login`，与 Kiro IDE 的登录分开）
  - **Antigravity**：`agy`（`irm https://antigravity.google/cli/install.ps1 | iex`；已登录 Antigravity App 时直接复用该账户）
  - **CodeBuddy**（可选）：`npm install -g @tencent-ai/codebuddy-code`，然后运行一次 `codebuddy` 并 `/login`。WorkBuddy 自带的 CLI 不能单独登录，不使用

## 三步上手

```powershell
cd D:\Windows-Native-Multi-Agent-MCP-Bridge
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -InstallUv            # 1. 安装
scripts\register-mcp.ps1 -Client kiro -Scope workspace -Workspace D:\Projects\demo # 2. 在项目中注册（kiro / codex / antigravity）
scripts\doctor.ps1 -McpTest                                                        # 3. 检查（不消耗额度）
```

然后用主 Agent 打开 `D:\Projects\demo`，并把 [AGENTS.md](AGENTS.md)（主 Agent 协作规则）复制到项目中。各主 Agent 的接入细节见 [docs/mcp-clients.md](docs/mcp-clients.md)。

## MCP Tools

| Tool | 用途 |
| --- | --- |
| `list_agents` | 已注册的 Agent、能力、权限档位、是否可派发，以及 `tuning`：该 Worker 实际使用的模型、思考强度、上下文窗口与可用取值 |
| `health_check` | 实时检测 Bridge 与各 CLI（路径、版本、登录状态） |
| `dispatch_task` / `dispatch_batch` | 异步派发，立即返回 task_id |
| `list_tasks` / `get_task_status` / `get_task_result` / `get_task_logs` | 查询（日志分页） |
| `wait_tasks` | 等待全部或任一任务结束（有时间上限） |
| `cancel_task` | 取消任务并终止进程树 |
| `get_task_diff` | 相对 base_commit 的修改（含新建文件），完整 Diff 可分页 |
| `resume_task` | 在同一 worktree 中继续原会话 |
| `send_message` | 任务运行中：不支持（明确报错）；已结束：等同 resume |
| `retry_task` | 在新 worktree 中用相同参数和 base commit 重跑（有次数上限） |
| `cleanup_workspace` | 删除 Bridge 创建的 worktree（可选删除分支），有未提交修改时需要 `force` |
| `report_task_acceptance` | 可选：持久化主 Agent 对终态尝试的独立验收（不改变执行状态） |
| `report_workflow_result` / `list_workflow_results` | 可选：按仓库和 Supervisor 记录、查询代表性整单的自做/协作用量与质量 |
| `get_productivity_summary` | 可选：查询项目协作策略及有限历史样本的分组统计，不自动推荐或派发 |

错误以 `[错误码] 说明` 返回，例如 `[self_dispatch_forbidden]`、`[recursive_dispatch_forbidden]`、`[workspace_dirty]`、`[capability_not_supported]`。

### 生产力数据采集（可选）

对代表性任务记录 `WorkflowReport`：自做（solo）、纯委托（delegated）或混合（mixed），整单实际耗时、最终验收、首次验收、返工及人工干预；Supervisor 用量按平台原口径上报，未知留 null。Worker 用量、排队和执行时间由已有任务记录提取，不重复执行任务、不额外调用模型。请包含失败和取消的尝试及 resume/retry 的父任务。每个尝试只能归属一个整单；使用稳定的 workflow_id，重复提交相同记录不会重复计数。验收和整单记录均为不可变报告，冲突提交会被拒绝。

数据库自动添加 v5 数据表，旧任务仍可读取。新派发记录派发者，其他 Supervisor 不能为已知属于不同派发者的尝试上报；旧任务的派发者可能未知。记录属于当前 Supervisor 和仓库，仅用于观察；不能把不同单位相加，也不能将非随机样本直接当作加速率。没有自动测量主 Agent 的 Token 或端到端耗时，也没有强制收益门控。

### 自适应协作与 Manager（建议模式）

项目配置新增 `delegation_policy`：adaptive（默认，净收益优先）、solo（优先自做）、economy（成本/稀缺额度）、speed（时间）、quality（质量）。可在 Manager 项目页保存；项目级 MCP 或按仓库匹配的用户级 MCP 读取策略，重连后生效。它是偏好提示，不是强制派发门控；要禁止某项目的派发，应取消该项目的所有 Worker。未限定项目的旧注册仍用默认 adaptive。

项目页的「生产力与历史表现」和 `get_productivity_summary` 共用同一只读统计：当前仓库与 Supervisor 最近最多 200 条整单样本（Manager 默认 100），可按 task_type 精确筛选；区分整单执行方式和 Worker 尝试，显示验收覆盖、时间、返工与原生用量覆盖。分组最多展示 30 行，以样本量排序仅用于展示；不做能力排名、跨单位换算或自动选模型。数据稀少或口径不明时继续采用净收益判断。Benchmark 的独立 manifest 尚未自动导入生产数据库，真实效果仍需实测。

## 权限档位

| 档位 | 用途 |
| --- | --- |
| `read_only`（默认） | 分析、审查。Worker 不能修改文件，也不能运行命令（Codex 可在只读沙箱中运行命令） |
| `workspace_write` | 在 worktree 中修改代码 |
| `restricted_exec` | 修改代码，并运行构建/测试命令。限制方式因 Agent 而异：Codex 用自己的 Windows 沙箱（没有命令白名单）；Kiro 用命令白名单加 `--sandbox`（沙箱只约束 shell 命令）；Antigravity 用命令白名单，Windows 10 上没有沙箱，默认拒绝，可显式开启 `allow_unsandboxed_exec`。白名单中的 `python`、`node` 等解释器可以执行任意代码，白名单本身不是安全边界 |
| `custom` | 你在配置中显式指定的参数。全权限参数默认被拒绝 |

`allowed_paths` 是给 Worker 的指令加事后 Diff 审计，不是强制访问控制。每个任务实际受到的约束列在 `get_task_result.enforcement` 中。每个 Agent 在各档位下的具体行为见[兼容性矩阵 §4](docs/agent-compatibility.md)。

## 模型调优（模型 / 思考强度 / 上下文窗口）

三者在 `[agents.<id>]` 中为每个 Agent 设默认值，Supervisor 也可以在派发时按任务覆盖（`dispatch_task(model=…, reasoning_effort=…, context_window=…)`）。`list_agents` 的 `tuning` 字段给出**实际生效值、来源、可选值与对应的 CLI 参数**，`get_task_result.tuning` 给出该任务实际使用的值——不需要猜。

| Adapter | 模型 | 思考强度 | 上下文窗口 |
| --- | --- | --- | --- |
| codex | `-m` | `-c model_reasoning_effort`（low / medium / high / xhigh / max / ultra） | `-c model_context_window`（8000–872000，同时按 80% 设 `model_auto_compact_token_limit`） |
| kiro | `--model` | `--effort`（low / medium / high / xhigh / max） | 不支持（无对应参数，明确报 `capability_not_supported`） |
| antigravity | `--model` | `--effort`（low / medium / high / xhigh / max） | 不支持（同上） |
| codebuddy | `--model` | `--effort`（minimal / low / medium / high / xhigh / max） | `--autocompact`（100k–1M，是自动压缩阈值，不是模型窗口本身） |

CLI 不支持的能力不会被静默忽略：派发返回 `[capability_not_supported]`，Manager 保存时也会拒绝。未设置时，Codex 的默认值会从 `~/.codex/config.toml` 读出并显示；Kiro / Antigravity 无法读取的项会明确显示「CLI 默认（无法读取）」而不是猜一个值。Manager 的模型字段可以直接从 CLI 自身的模型列表里选（`codex debug models`、`kiro-cli chat --list-models`、`agy models`、`codebuddy --help`），也可以手填列表外的名字。详见[配置 §模型调优](docs/configuration.md#模型调优模型--思考强度--上下文窗口)。

## 开发与测试

```powershell
uv sync
uv run pytest                                   # Mock 测试：单元 + 集成，不调用真实 Agent
$env:AGENT_BRIDGE_REAL_AGENTS = "codex,kiro,antigravity"
$env:AGENT_BRIDGE_REAL_CONFIG = "$env:LOCALAPPDATA\AgentBridge\agents.toml"
uv run pytest -m real_agent -v                  # 真实 Agent 测试（会消耗额度）
```

独立的生产力对照实验（不自动调用真实 Agent）：见 [docs/productivity-benchmark.md](docs/productivity-benchmark.md)。使用同一初始提交、同一验收标准，比较 solo / eager / adaptive，保留失败、放弃及未知用量。

## 文档

- [docs/quickstart.md](docs/quickstart.md) 快速开始（面向普通用户）
- [docs/manager.md](docs/manager.md) AgentBridge Manager 图形化管理
- [docs/mcp-clients.md](docs/mcp-clients.md) 接入 Kiro / Codex / Antigravity 作为主 Agent
- [docs/configuration.md](docs/configuration.md) 配置与新增 Agent
- [docs/troubleshooting.md](docs/troubleshooting.md) 常见问题
- [docs/agent-compatibility.md](docs/agent-compatibility.md) 兼容性矩阵
- [docs/test-report.md](docs/test-report.md) 测试报告（Mock 与真实测试分开）
- [docs/architecture.md](docs/architecture.md) 架构
- [.kiro/specs/agent-bridge/](.kiro/specs/agent-bridge/) 需求、设计、任务（v0.1.0）
- [.kiro/specs/agentbridge-manager/](.kiro/specs/agentbridge-manager/) Manager 与项目约束（v0.2.0）
