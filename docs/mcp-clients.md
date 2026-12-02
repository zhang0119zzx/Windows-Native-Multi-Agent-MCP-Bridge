# 把 AgentBridge 接入主 Agent（Supervisor）

主 Agent 通过 MCP 启动 AgentBridge。每个主 Agent 用自己的 `--supervisor <agent_id>` 启动一个 Bridge 进程，所有 Bridge 共享同一个数据目录（`%LOCALAPPDATA%\AgentBridge`），因此任何一个主 Agent 都能看到全部任务。

注册脚本 `scripts\register-mcp.ps1` 会先备份目标文件（`<文件>.agentbridge-backup-<时间戳>`），只增删 `agent-bridge` 这一项，不改动其他 MCP Server。已存在时默认跳过，`-Force` 才替换。

启动命令（脚本自动生成）：

```text
<repo>\.venv\Scripts\python.exe -m agent_bridge.server --supervisor <id> --data-dir %LOCALAPPDATA%\AgentBridge --config %LOCALAPPDATA%\AgentBridge\agents.toml
```

## Supervisor 兼容性与 Worker 兼容性是两回事

| Agent | 作为 Supervisor（MCP Client） | 作为 Worker（被 Bridge 以 Headless 方式启动） |
| --- | --- | --- |
| Kiro | Kiro IDE：读取 `<项目>\.kiro\settings\mcp.json`。不需要 kiro-cli | 需要 `kiro-cli`（独立登录，与 Kiro IDE 的登录不共享） |
| Codex | Codex 桌面版 / CLI / IDE 插件共用配置：项目级 `<项目>\.codex\config.toml`（仅可信项目）或用户级 `~/.codex/config.toml` | 需要可用的 `codex.exe` 并已登录 |
| Antigravity | Antigravity App/IDE：`~/.gemini/antigravity/mcp_config.json`；Antigravity CLI：`agy mcp add` | 需要 `agy` 并已登录 |

当前验证状态见 [agent-compatibility.md](agent-compatibility.md)。

## Kiro IDE 作为 Supervisor（推荐项目级）

```powershell
scripts\register-mcp.ps1 -Client kiro -Scope workspace -Workspace D:\Projects\demo
```

写入 `D:\Projects\demo\.kiro\settings\mcp.json`，Kiro IDE 会自动连接。只读类工具（list/status/result/logs/wait/diff/health）加入 `autoApprove`，派发、取消、清理仍需确认。

用户级（所有项目可用）：`-Scope user`，写入 `~/.kiro/settings/mcp.json`。注意 kiro-cli Worker 也会读取用户级配置；Bridge 的递归防护会拒绝 Worker 发起的派发，但项目级配置可以让 Worker 根本看不到这个 Server。

把 [AGENTS.md](../AGENTS.md) 复制为 `<项目>\.kiro\steering\agent-bridge-supervisor.md`。

## Codex 作为 Supervisor（推荐项目级）

```powershell
scripts\register-mcp.ps1 -Client codex -Scope workspace -Workspace D:\Projects\demo
```

写入 `D:\Projects\demo\.codex\config.toml`：

```toml
[mcp_servers.agent-bridge]
command = "...\\.venv\\Scripts\\python.exe"
args = ["-m", "agent_bridge.server", "--supervisor", "codex", "--data-dir", "...", "--config", "..."]
startup_timeout_sec = 30
tool_timeout_sec = 300

[mcp_servers.agent-bridge.tools.list_agents]
approval_mode = "approve"
# ...其余只读工具同上
```

Codex 只为**可信项目**加载项目级配置。在 Codex 中打开该目录并选择信任一次即可（Codex 会在 `~/.codex/config.toml` 写入 `[projects.'<路径>'] trust_level = "trusted"`）。检查：在项目目录运行 `codex mcp list`，应出现 `agent-bridge`。

用户级：`-Scope user`（调用 `codex mcp add`，先备份 `~/.codex/config.toml`）。Codex Worker 运行时，Codex Adapter 会自动用 `-c mcp_servers.agent-bridge.enabled=false` 在该次运行中禁用它。

把 AGENTS.md 放到项目根目录。

`tool_timeout_sec = 300` 让 `wait_tasks` 可以等待更久；未设置时 Codex 默认 60 秒，`wait_tasks` 的 `timeout_seconds` 应小于 60。

## Antigravity 作为 Supervisor

App / IDE：

```powershell
scripts\register-mcp.ps1 -Client antigravity                       # ~/.gemini/antigravity/mcp_config.json
scripts\register-mcp.ps1 -Client antigravity -ConfigPath <其他 mcp_config.json>
```

Antigravity CLI（`agy`）使用自己的 MCP 配置，通过官方命令添加：

```powershell
agy mcp add agent-bridge -- D:\Windows-Native-Multi-Agent-MCP-Bridge\.venv\Scripts\python.exe -m agent_bridge.server --supervisor antigravity --data-dir $env:LOCALAPPDATA\AgentBridge
agy mcp remove agent-bridge
```

`agy mcp add` 是用户级配置，agy Worker 也会加载它；Bridge 通过 Job Object 判断出自己运行在 Worker 内部，会拒绝所有派发。

## 连通性检查与卸载

```powershell
scripts\doctor.ps1 -Supervisor kiro -McpTest     # 通过真实 MCP STDIO 调用 list_agents / health_check
scripts\register-mcp.ps1 -Client kiro  -Scope workspace -Workspace D:\Projects\demo -Uninstall
scripts\register-mcp.ps1 -Client codex -Scope workspace -Workspace D:\Projects\demo -Uninstall
scripts\register-mcp.ps1 -Client codex -Uninstall          # 用户级
```

恢复：用同目录的 `*.agentbridge-backup-*` 文件覆盖原文件。
