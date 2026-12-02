# AgentBridge Manager（v0.2.0）

AgentBridge Manager 是一个可选的本地 Web 管理界面，用来配置 Agent、为项目选择 Supervisor 与 Worker、注册项目级 MCP、设置权限、查看任务与结果。

它不替代 Supervisor：需求分析、任务拆分、派发和代码审查仍然在 Codex、Kiro、Antigravity 等 Agent 自己的界面中进行。Manager 只修改配置文件、读取任务记录，以及提供两个复用现有逻辑的操作（取消任务、安全清理 worktree）。

![总览](screenshots/01-overview.png)

## 1. 启动与停止

```powershell
cd D:\Windows-Native-Multi-Agent-MCP-Bridge
.\scripts\start-manager.ps1            # 启动并打开浏览器
# 或者
.\.venv\Scripts\agent-bridge.exe manager
```

- 地址：`http://127.0.0.1:8765`（端口可用 `-Port` / `--port` 或配置 `[manager].port` 修改）。只监听 127.0.0.1，局域网无法访问。
- 端口上已有 Manager 时，再次启动只会打开浏览器指向它。
- 停止：关闭控制台窗口或按 Ctrl+C。**MCP Server 和正在运行的任务不受影响**（已真实验证：在 Antigravity 任务运行时强制结束 Manager 进程，任务照常完成）。
- 桌面快捷方式：`.\scripts\create-manager-shortcut.ps1`（删除：`-Remove`；`scripts\uninstall.ps1` 也会删除它）。
- 其他参数：`-Config <agents.toml>`、`-DataDir <目录>`、`-NoBrowser`。默认与 MCP Server 使用相同的解析顺序（见 [configuration.md](configuration.md)）。

依赖：`uv sync` 会安装 Manager 需要的 `jinja2` 与 `tomlkit`。Web 服务使用 MCP SDK 已经带来的 Starlette 与 uvicorn，没有 Node.js、Electron 或前端构建步骤。

## 2. 典型流程：为一个项目配置主从角色

1. **Agents**：确认要用的 Agent 已启用，点击「全部健康检查」（运行 `--version` 与不消耗额度的登录检测）。
2. **项目 → 添加项目**：填写本地 Git 仓库根目录，例如 `D:\Projects\MyProject`。
3. 在项目页选择 **Supervisor**（只列出已接入 MCP Client 注册方式的 Agent），勾选 **Worker**（数量不限，不能包含 Supervisor），选择**默认权限**，点击「保存配置」。
4. 点击「注册 MCP」。Manager 调用 `scripts\register-mcp.ps1 -Scope workspace`，把 agent-bridge 写入该 Supervisor 的项目级配置文件（先备份，保留其他 MCP Server）。
5. 按页面提示重新加载 MCP Client：Kiro IDE 会自动重启 Server；Codex 需要新会话，并且项目必须在 Codex 中被信任（Manager 只显示信任状态，不会替你信任）；agy / kiro-cli 每次运行都重新加载。
6. 复制页面上的 **Supervisor Prompt**，放到对应位置（Codex：`AGENTS.md`；Kiro：`.kiro/steering/agent-bridge-supervisor.md`；Antigravity：项目规则文件）。
7. 在 Supervisor 自己的界面中提出需求。

选择 Supervisor 不会启动对应的 IDE 或 Agent 会话。

![项目配置](screenshots/04-project-detail.png)

### 项目配置如何生效

项目配置保存在 `agents.toml` 的 `[projects.<id>]` 中，注册的启动参数只包含 `--supervisor <id> --project <id>`。以 `--project` 启动的 MCP Server：

| 情况 | 结果 |
| --- | --- |
| 派发给不在 Worker 列表中的 Agent | `[worker_not_allowed]` |
| 任务没有指定 `permission_profile` | 使用项目默认权限，项目未设置时使用全局默认 |
| 项目配置的 Supervisor 与 `--supervisor` 不同（例如切换 Supervisor 后旧注册仍在） | 所有派发返回 `[supervisor_mismatch]` |
| `[projects.<id>]` 被删除 | 所有派发返回 `[project_not_configured]` |
| 派发给 Supervisor 自己 | `[self_dispatch_forbidden]`（原有防护） |

`resume_task` / `retry_task` 也受同样约束。`list_agents` 返回 `project` 信息与每个 Agent 的 `project_worker`。没有 `--project` 的旧注册行为与 v0.1.0 相同。

修改 Worker 或默认权限不需要重新注册，但运行中的 MCP Server 要重启后才会读取。切换 Supervisor 后需要为新 Supervisor 注册，并卸载旧 Supervisor 的注册（项目页会显示它已不一致）。

![注册参数不一致](screenshots/12-project-mismatch.png)

## 3. 各页面

| 页面 | 内容 |
| --- | --- |
| 总览 | 版本、Windows 版本、Agent 数量、各 CLI 与登录状态（最近一次健康检查；无法检测时为"未知"）、运行中任务数、最近任务、运行中的 MCP Server 实例及其是否已加载当前配置、警告 |
| Agents | 新增 / 编辑 / 启用禁用 / 删除；Adapter 列表来自 Adapter Registry；可执行文件的配置值与自动检测结果；能力、可用权限档位、沙箱信息。高级选项（`extra_args`、`permission_args`、`options`）只读显示 |
| 项目 | 添加仓库、Git 状态、Supervisor / Worker / 默认权限、三种 MCP Client 的项目级注册状态与实际启动参数、注册 / 更新 / 卸载、Supervisor Prompt |
| 任务 | 按项目、Agent、状态筛选；详情包括原始任务描述、Worker 摘要（标注为不可信）、错误与警告、Process / Agent / Bridge Checks / Acceptance、事件日志与 stdout/stderr、修改文件、Git Diff、worktree 与分支。可选每 5 秒自动刷新 |
| 权限 | 全局默认权限；每个 Agent 三个档位是否可用、CLI 层约束、操作系统隔离；Antigravity 无沙箱执行开关；其他固定启用的安全机制 |
| 设置 | 并发数、默认超时、数据目录、Worktree 根目录、自动清理、Manager 端口；保存、重新加载、恢复默认、立即备份、从备份恢复 |

删除 Agent 只删除 `[agents.<id>]`，不会卸载 CLI，也不会改动其账户、历史记录或用户配置；被项目引用的 Agent 不能删除。添加没有 Adapter 的 Agent 会被拒绝，并提示先实现 Adapter（[configuration.md](configuration.md#新增-agent)）。新的 Adapter 注册后会自动出现在界面中。

## 4. 任务操作

- **取消**（运行中的任务）：复用 `cancel_task` 已有的跨实例路径：数据库状态改为 `cancelled`，并终止该任务的命名 Job Object（整棵进程树）。拥有该任务的 MCP Server 随后发现进程已退出，不会覆盖状态。
- **清理 Worktree**（已结束的任务）：复用 `cleanup_workspace` 的检查（任务已结束、路径在 worktree 根目录内、没有其他任务使用）。有未提交修改时拒绝，Manager 不提供强制清理。默认保留分支 `agent/<task_id>`；勾选删除分支时，如果分支有尚未合并到仓库当前 HEAD 的提交，也会拒绝。

Manager 不会恢复或清理其他实例的孤儿任务，也不会注册为 MCP Server 实例。

## 5. Antigravity 无沙箱执行（`allow_unsandboxed_exec`）

agy 的终端沙箱需要 Windows 11 24H2（内部版本 26100）。在 Windows 10 上，默认拒绝 Antigravity 的 `restricted_exec`（`capability_not_supported`）。

在 **权限** 页面开启前，Manager 显示：当前操作系统、agy 沙箱是否可用、`restricted_exec` 当前有效模式、是否已允许无沙箱执行、需要重启 MCP Server。开启需要勾选确认（服务器端也会检查），风险提示为：

> 当前 Windows 环境不支持 Antigravity 原生命令沙箱。启用此选项后，Antigravity 将能够在没有操作系统沙箱保护的情况下执行已授权命令。命令白名单、Git Worktree 和 Windows Job Objects 不构成完整安全隔离。请仅在可信项目中使用。

另外，白名单包含 `python`、`node` 等解释器，它们可以执行任意代码，所以开启后 Worker 实际上可以以你的 Windows 账户运行任意程序。开启并**没有**让 Windows 10 获得沙箱。

开启后的实际参数：`--mode accept-edits --sandbox --settings <白名单允许规则>`。白名单以外的命令仍被 agy 拒绝；不使用 `always-proceed` 等全权限参数；Codex 与 Kiro 的权限不受影响。

![权限设置](screenshots/09-security.png)

## 6. 配置何时生效

```
Manager 保存 → agents.toml（先备份，再原子替换）
   ├─ 正在运行的任务：不受影响（CLI 参数在启动时已确定）
   ├─ 已运行的 MCP Server：继续使用启动时加载的配置，直到在 MCP Client 中重新连接 agent-bridge
   └─ 新启动的 MCP Server：加载新配置，它派发的新任务使用新参数
```

每个 MCP Server 启动时在数据库中登记配置文件路径与内容摘要。Manager 比较摘要，在总览、权限页和页面顶部提示哪些实例还在使用旧配置。v0.1.0 启动的实例没有登记摘要，显示为"未知（旧版本实例）"。

数据目录与端口的修改需要重启 Manager。已注册的 MCP 启动参数显式包含 `--data-dir`，修改数据目录后需要在项目页点击「更新 MCP 注册」；历史任务不会迁移。修改 Worktree 根目录后，旧根目录下的 worktree 不能再通过 cleanup 删除，请先清理。

## 7. 安全

| 项 | 做法 |
| --- | --- |
| 网络 | 只监听 127.0.0.1 |
| DNS Rebinding | Host 头必须是 `127.0.0.1` 或 `localhost`，否则返回 400 |
| CSRF | 所有修改操作都是 POST，必须带进程级随机 Token，Origin（缺失时 Referer）必须是 Manager 自己的地址；GET 请求没有副作用 |
| XSS | 模板自动转义；CSP 只允许同源脚本与样式；`X-Frame-Options: DENY` |
| 命令执行 | 只以参数数组调用 git 与固定的 `register-mcp.ps1`，所有值先校验；没有任意命令接口 |
| 路径 | Task / Agent / 项目 ID 用严格正则校验；备份恢复只接受该配置文件自己的备份 |
| 凭证 | 不读取凭证文件；摘要、日志、提示词在显示前再次脱敏 |
| 确认 | 删除 Agent、删除项目、卸载 MCP、清理 worktree、取消任务、恢复备份都需要确认；无沙箱执行需要勾选风险确认 |

## 8. 已知限制

- 只做项目级（Workspace）注册。用户级注册仍用 `scripts\register-mcp.ps1 -Scope user`。Antigravity App / IDE 只读取用户级配置，因此不在 Manager 范围内。
- 支持的 MCP Client 注册格式：Kiro（`.kiro/settings/mcp.json`）、Codex（`.codex/config.toml`）、Antigravity CLI（`.agents/mcp_config.json`）。新 Agent 作为 Supervisor 时需要先在脚本与 `manager/registration.py` 中加入其格式，并在 Adapter 中声明 `mcp_client`。
- 配置不热加载：运行中的 MCP Server 需要重启。
- 健康检查结果只保存在 Manager 进程内存中，重启 Manager 后需要重新检查。Antigravity 没有不消耗额度的登录检测，显示"未知"。
- 高级 Agent 选项（`extra_args`、`permission_args`、`options` 中的其他键）只读显示，需要手动编辑配置文件。
- 日志目录由数据目录决定，不能单独配置。
- 注册写入的项目级配置文件包含本机绝对路径，会出现在项目的 `git status` 中，请加入项目的 `.gitignore`。
