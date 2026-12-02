# 把 AgentBridge 接入主 Agent（Supervisor）

主 Agent 通过 MCP 启动 AgentBridge。每个主 Agent 用自己的 `--supervisor <agent_id>` 启动一个 Bridge 进程。所有 Bridge 共享同一个数据目录（`%LOCALAPPDATA%\AgentBridge`），因此任何一个主 Agent 都能看到全部任务。

注册脚本 `scripts\register-mcp.ps1` 先备份目标文件（`<文件>.agentbridge-backup-<时间戳>`），然后只增删 `agent-bridge` 这一项，不改动其他 MCP Server。已存在时默认跳过，加 `-Force` 才会替换。推荐使用项目级配置（`-Scope workspace`），这样只影响一个项目，Worker 也看不到 AgentBridge。

脚本生成的启动命令：

```text
<repo>\.venv\Scripts\python.exe -m agent_bridge.server --supervisor <id> --data-dir %LOCALAPPDATA%\AgentBridge --config %LOCALAPPDATA%\AgentBridge\agents.toml
```

项目级配置文件包含本机绝对路径，请加入项目的 `.gitignore`（`.kiro/settings/`、`.codex/`、`.agents/mcp_config.json`、`*.agentbridge-backup-*`）。

**图形化方式（v0.2.0）**：在 AgentBridge Manager 的「项目」页选择 Supervisor 与 Worker 后点击「注册 MCP」，效果等同于运行本脚本并加上 `-Project <项目 ID> -Force`。注册的命令多了 `--project <id>`，该 MCP Server 只能派发给项目的 Worker，见 [manager.md](manager.md)。脚本参数 `-Project` 也可以手动使用。

## Supervisor 兼容性与 Worker 兼容性是两回事

| Agent | 作为 Supervisor | 作为 Worker |
| --- | --- | --- |
| Kiro | Kiro IDE 或 kiro-cli 读取 `<项目>\.kiro\settings\mcp.json`。Kiro IDE 作为主 Agent 不需要 kiro-cli | 需要 kiro-cli，并单独登录（与 IDE 登录不共享） |
| Codex | Codex 桌面版、CLI、IDE 插件共用配置：项目级 `<项目>\.codex\config.toml`（仅可信项目） | 需要可用的 `codex.exe` 并已登录 |
| Antigravity | agy、App、IDE 都读取项目级 `<项目>\.agents\mcp_config.json` 与全局 `~/.gemini/config/mcp_config.json`（旧的 `~/.gemini/antigravity/mcp_config.json` 在迁移后是指向它的链接） | 需要 agy 并已登录 |

验证状态见 [agent-compatibility.md §2](agent-compatibility.md)。

## Kiro（IDE 或 CLI）

```powershell
scripts\register-mcp.ps1 -Client kiro -Scope workspace -Workspace D:\Projects\demo
```

- 写入 `.kiro\settings\mcp.json`。只读类工具（list/status/result/logs/wait/diff/health）加入 `autoApprove`；派发、取消、清理仍需你确认。
- **Kiro IDE**：打开项目即自动连接。修改该文件后，IDE 会自动重启 Server。
- **Kiro CLI**（headless 主 Agent，例如脚本或 CI）：headless 运行同样加载工作区 MCP 配置。只信任 AgentBridge 的工具：

  ```powershell
  cd D:\Projects\demo
  "<你的需求>" | kiro-cli chat --v3 --no-interactive --require-mcp-startup --trust-tools=@agent-bridge
  ```

- 把 [AGENTS.md](../AGENTS.md) 复制为 `.kiro\steering\agent-bridge-supervisor.md`。
- 用户级注册：`-Scope user`，写入 `~/.kiro/settings/mcp.json`。即使用户级注册了 AgentBridge，Kiro Worker 也不会加载它：AgentBridge 生成的 Kiro 配置中设置了 `includeMcpJson: false`。

## Codex

```powershell
scripts\register-mcp.ps1 -Client codex -Scope workspace -Workspace D:\Projects\demo
```

写入 `.codex\config.toml`：

```toml
[mcp_servers.agent-bridge]
command = "...\\.venv\\Scripts\\python.exe"
args = ["-m", "agent_bridge.server", "--supervisor", "codex", "--data-dir", "...", "--config", "..."]
startup_timeout_sec = 30
tool_timeout_sec = 300

[mcp_servers.agent-bridge.tools.list_agents]
approval_mode = "approve"
# ……其余只读工具同上
```

- Codex 只为**可信项目**加载项目级配置。在 Codex 中打开该项目并信任一次。Codex 会在 `~/.codex/config.toml` 中写入 `[projects.'<路径>'] trust_level = "trusted"`。
- 检查：在项目目录运行 `codex mcp list`，应出现 `agent-bridge`。
- `tool_timeout_sec = 300` 让 `wait_tasks` 可以等得更久（Codex 默认 60 秒）。
- 用户级注册：`-Scope user`（调用 `codex mcp add`，先备份 `~/.codex/config.toml`）。Codex Worker 运行时，Adapter 会在该次运行中禁用 AgentBridge（`-c mcp_servers.agent-bridge.enabled=false`）。
- 把 AGENTS.md 放到项目根目录。
- headless 主 Agent（脚本）示例：

  ```powershell
  "<你的需求>" | codex exec --json -C D:\Projects\demo -c sandbox_mode=read-only -c approval_policy=never -
  ```

## Antigravity

```powershell
scripts\register-mcp.ps1 -Client antigravity -Scope workspace -Workspace D:\Projects\demo   # agy：.agents\mcp_config.json
scripts\register-mcp.ps1 -Client antigravity -Scope user -ByRepository                     # 用户级：~/.gemini/config/mcp_config.json，所有工作区共用，按任务仓库匹配项目
scripts\register-mcp.ps1 -Client antigravity -ConfigPath <其他 mcp_config.json>
```

- 生成的条目带有 `"timeoutSeconds": 600`（Antigravity 默认每次工具调用的上限是 180 秒）。
- `agy mcp list` 只显示全局配置，看不到项目级的 `.agents\mcp_config.json`，但 agy 运行时会加载它（已真实验证）。
- Antigravity 默认对 MCP 工具逐次询问，headless 运行无法回答询问。headless 主 Agent 需要允许 AgentBridge 的工具：
  - 每次运行时传入：`agy --settings '{"permissions":{"allow":["mcp(agent-bridge/*)"]}}' ...`
  - 或长期配置：在 `~/.gemini/antigravity-cli/settings.json` 的 `permissions.allow` 中加入同一条规则
- 若想用 `agy mcp add` 做用户级注册：它写入 `~/.gemini/config/mcp_config.json`，agy Worker 也会加载该文件。Worker 内启动的 Bridge 会识别出自己处于 Worker 中并拒绝派发，但仍建议使用项目级注册。

## 连通性检查与卸载

```powershell
scripts\doctor.ps1 -Supervisor kiro -McpTest          # 通过真实 MCP STDIO 调用 list_agents / health_check
scripts\register-mcp.ps1 -Client kiro        -Scope workspace -Workspace D:\Projects\demo -Uninstall
scripts\register-mcp.ps1 -Client codex       -Scope workspace -Workspace D:\Projects\demo -Uninstall
scripts\register-mcp.ps1 -Client antigravity -Scope workspace -Workspace D:\Projects\demo -Uninstall
scripts\uninstall.ps1 -Workspace D:\Projects\demo -WhatIf     # 一次移除多项，见 quickstart §9
```

恢复配置：用同目录下的 `*.agentbridge-backup-*` 文件覆盖原文件。
