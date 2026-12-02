# AgentBridge — Windows Native Multi-Agent MCP Bridge

AgentBridge 是一个本地 MCP Server。任何支持 MCP Client 的 Coding Agent（Codex、Kiro、Antigravity 等）都可以作为主 Agent（Supervisor），通过标准 MCP 工具把子任务派发给其他 Coding Agent（Worker），并查询状态、获取结果与代码 Diff、取消、恢复会话。

- Windows 原生运行：不依赖 WSL、Docker、tmux，不使用 GUI 自动化或 Computer Use。
- 通过各 Agent 官方 Headless CLI 调用 Worker，复用各自已登录的账户，不额外调用付费模型 API。
- 每个写任务在独立 Git Worktree（分支 `agent/<task_id>`）中执行，不改动你的主工作区。
- 每个 Worker 进程树放入 Windows Job Object：取消、超时、Bridge 崩溃时整棵进程树都会被终止。
- Agent 类型、数量、主从角色均由配置和启动参数决定，没有硬编码。

> 当前验证状态（哪些能力已用真实 Agent 验证、哪些仅依据文档实现）以 [docs/agent-compatibility.md](docs/agent-compatibility.md) 与 [docs/test-report.md](docs/test-report.md) 为准。

## 要求

- Windows 10 / 11 x64
- Python 3.12+、Git for Windows、[uv](https://docs.astral.sh/uv/)
- 作为 Worker 的 Agent CLI 需已安装并登录：
  - Codex：Codex 桌面版内置的 `codex.exe`（推荐），或较新的 `codex` CLI
  - Kiro：`kiro-cli`（`irm 'https://cli.kiro.dev/install.ps1' | iex`，安装到 `%LOCALAPPDATA%\Kiro-Cli`，然后 `kiro-cli login`）。本机 Windows 10 21H2 上 3.8.1 可原生运行
  - Antigravity：`agy`（`irm https://antigravity.google/cli/install.ps1 | iex`，安装到 `%LOCALAPPDATA%\agy\bin`）。已登录 Antigravity App 时直接复用该账户
  - 安装后不在 PATH 上（例如 MCP Client 在安装前就已启动）也没关系：Adapter 会回退到上述官方安装位置

## 安装

```powershell
cd D:\Windows-Native-Multi-Agent-MCP-Bridge
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -InstallUv
```

脚本会执行 `uv sync`，创建数据目录 `%LOCALAPPDATA%\AgentBridge`，并在其中生成 `agents.toml`（已存在则不覆盖），最后输出健康报告。

检查环境（不消耗模型额度）：

```powershell
scripts\doctor.ps1 -McpTest
```

## 注册到主 Agent

主 Agent 的身份由启动参数 `--supervisor <agent_id>` 决定，注册脚本会自动填写。脚本先备份再合并配置，不覆盖其他 MCP Server。推荐项目级配置：

```powershell
scripts\register-mcp.ps1 -Client kiro  -Scope workspace -Workspace D:\Projects\demo   # Kiro IDE：.kiro\settings\mcp.json
scripts\register-mcp.ps1 -Client codex -Scope workspace -Workspace D:\Projects\demo   # Codex：.codex\config.toml（需信任该项目）
scripts\register-mcp.ps1 -Client antigravity                                          # Antigravity App：~/.gemini/antigravity/mcp_config.json
scripts\register-mcp.ps1 -Client codex -Scope workspace -Workspace D:\Projects\demo -Uninstall   # 卸载
```

各主 Agent 的细节、用户级配置与 Antigravity CLI 的 `agy mcp add` 见 [docs/mcp-clients.md](docs/mcp-clients.md)。

注意：作为主 Agent 和作为 Worker 是两种不同的兼容性。例如 Kiro IDE 作为主 Agent 不需要 kiro-cli；而 Kiro 作为 Worker 需要单独安装并登录 kiro-cli（与 IDE 登录不共享）。

手动注册时使用的命令（与注册脚本一致）：

```text
D:\Windows-Native-Multi-Agent-MCP-Bridge\.venv\Scripts\python.exe -m agent_bridge.server --supervisor codex --data-dir %LOCALAPPDATA%\AgentBridge
```

也可以用 `uv --directory D:\Windows-Native-Multi-Agent-MCP-Bridge run agent-bridge --supervisor codex`。

然后把 [AGENTS.md](AGENTS.md)（Supervisor 规则模板）复制到你的项目中。

## 使用示例

对主 Agent 说："为当前项目添加用户认证：后端 JWT 交给 kiro，前端登录页交给 antigravity，完成后审查并集成。"

主 Agent 会调用：

1. `list_agents` → 查看可用 Worker 与能力
2. `dispatch_batch` → 两个 `workspace_write` 任务，`allowed_paths` 互不重叠
3. `wait_tasks` → 循环短等待
4. `get_task_result` / `get_task_diff` → 审查（Worker 自述标记为不可信）
5. `resume_task` → 返工意见；或 `retry_task`
6. 自行集成、运行测试、汇报；`cleanup_workspace` 清理

## MCP Tools

| Tool | 用途 |
| --- | --- |
| `list_agents` | 已注册 Agent、能力、权限档位、是否可派发 |
| `health_check` | 实时检测 Bridge 与各 CLI（路径、版本、登录） |
| `dispatch_task` / `dispatch_batch` | 异步派发，立即返回 task_id |
| `list_tasks` / `get_task_status` / `get_task_result` / `get_task_logs` | 查询（日志分页） |
| `wait_tasks` | 等待全部或任一任务结束（有上限） |
| `cancel_task` | 取消并终止进程树 |
| `get_task_diff` | 相对 base_commit 的修改（含未跟踪文件），可分页完整 Diff |
| `resume_task` | 在同一 worktree 中继续原会话 |
| `send_message` | 运行中：不支持（明确报错）；已结束：等价于 resume |
| `retry_task` | 新 worktree、相同参数与 base commit 重跑（有次数上限） |
| `cleanup_workspace` | 删除 Bridge 创建的 worktree（可选分支），有未提交修改时需 `force` |

错误以 `[错误码] 说明` 返回，例如 `[self_dispatch_forbidden]`、`[recursive_dispatch_forbidden]`、`[workspace_dirty]`、`[capability_not_supported]`。

## 权限档位

| 档位 | 用途 | 说明 |
| --- | --- | --- |
| `read_only`（默认） | 分析、审查 | Codex：只读沙箱；Kiro：只信任读工具；Antigravity：plan 模式 |
| `workspace_write` | 在 worktree 中修改代码 | 写任务必须使用 worktree |
| `restricted_exec` | 修改 + 构建/测试命令 | 依赖各 CLI 沙箱 |
| `custom` | 用户在配置中显式指定的参数 | 全权限参数默认被拒绝 |

`allowed_paths` 只是给 Worker 的指令加事后 Diff 审计，不是强制访问控制。各层实际约束强度在 `get_task_result.enforcement` 中给出。

## 开发与测试

```powershell
uv sync
uv run pytest                    # 单元 + 集成（Mock Agent，不调用真实 Agent）
$env:AGENT_BRIDGE_REAL_AGENTS = "codex"
$env:AGENT_BRIDGE_REAL_CONFIG = "$env:LOCALAPPDATA\AgentBridge\agents.toml"
uv run pytest -m real_agent -v   # 真实 Agent 端到端（会消耗额度）
```

## 文档

- [docs/architecture.md](docs/architecture.md) 架构与模块
- [docs/configuration.md](docs/configuration.md) 配置说明与新增 Agent
- [docs/mcp-clients.md](docs/mcp-clients.md) 接入 Kiro / Codex / Antigravity 作为主 Agent
- [docs/troubleshooting.md](docs/troubleshooting.md) 常见问题
- [docs/agent-compatibility.md](docs/agent-compatibility.md) 兼容性矩阵与 Phase 0 报告
- [docs/test-report.md](docs/test-report.md) 测试报告（Mock 与真实分开）
- [.kiro/specs/agent-bridge/](.kiro/specs/agent-bridge/) 需求、设计、任务
