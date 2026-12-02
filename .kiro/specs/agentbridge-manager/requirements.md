# AgentBridge Manager 需求规格（v0.2.0）

> 来源：《AgentBridge 下一阶段开发需求 — 权限配置与轻量级图形化管理》。基线：v0.1.0（`.kiro/specs/agent-bridge/`）。
> 验收条件采用 EARS 语法。"Manager" 指本地 Web 管理界面进程；"MCP Server" 指由 MCP Client 以 STDIO 启动的 `agent_bridge.server` 进程；"配置文件" 指 `agents.toml`。

## 0. 范围

**在范围内**：Manager 本地 Web UI（Overview / Agents / Projects / Tasks / Security / Settings）；项目级配置（Supervisor、Worker、默认权限）及其在 MCP Server 中的强制执行；通过现有 `register-mcp.ps1` 注册/更新/卸载项目级 MCP；Antigravity `allow_unsandboxed_exec` 的图形化开关与风险确认；只读任务监控、跨实例取消、安全的 worktree 清理；启动脚本与桌面快捷方式。

**不在范围内**：替代 Supervisor 做需求分析或审查；Electron / Node 前端构建 / 大型前端框架 / Redis / 新数据库 / 事件总线；Token 或额度统计图表；运行中任务拓扑图、思考过程可视化、工作流编辑器；Adapter 插件市场；用户级（全局）MCP 注册的图形化操作；独立 EXE 安装包；移动端适配。

---

## M1 Manager 进程与启动

1. THE 系统 SHALL 提供 `agent-bridge manager` 命令与 `scripts\start-manager.ps1` 启动 Manager，启动后打开默认浏览器（可用 `--no-browser` 关闭）。
2. THE Manager SHALL 只监听 `127.0.0.1`，端口默认 8765，可由 `--port` 或配置 `[manager].port` 指定。
3. WHEN 端口上已有 Manager 在运行，THE 启动命令 SHALL 打开浏览器指向该实例并退出，而不是报错。
4. THE Manager SHALL NOT 调用调度器的启动逻辑（不注册为 MCP Server 实例、不恢复或清理孤儿任务、不启动 Worker）。
5. WHEN Manager 关闭，THE 运行中的 MCP Server 与 Worker 任务 SHALL 不受影响。
6. IF 配置文件无效，THEN THE Manager SHALL 仍然启动，并显示校验错误与备份恢复入口。
7. THE 系统 SHALL 提供创建桌面快捷方式的脚本。

## M2 配置读写

1. THE Manager SHALL 读写与 MCP Server 相同的配置文件（解析顺序同 `load_config`），并使用与 MCP Server 相同的 Pydantic 模型校验。
2. WHEN 保存配置，THE Manager SHALL 先校验修改后的完整配置；IF 校验失败，THEN SHALL 不写文件并显示错误。
3. THE Manager SHALL 在每次写入前创建备份 `agents.toml.agentbridge-backup-<时间戳>`，并以"临时文件 + 原子替换"方式写入。
4. THE Manager SHALL 保留配置文件中未被本次操作修改的内容，包括注释、手工添加的键和表。
5. WHERE 配置文件不存在，THE Manager SHALL 在第一次保存时于默认位置创建它，并保留内置默认 Agent。
6. THE Manager SHALL 区分"已保存配置"与"运行中 MCP Server 实例已加载的配置"：每个实例记录启动时配置文件的路径与摘要，Manager 比较摘要并提示哪些实例需要重启。
7. THE Manager SHALL 在每个会影响 MCP Server 的保存操作后提示：已运行的任务不受影响；运行中的 MCP Server 需重启（重新加载 MCP Client 中的 agent-bridge）后才会使用新配置。

## M3 Overview

1. THE Overview SHALL 显示：AgentBridge 版本、Windows 版本（产品名、版本号、内部版本号）、已配置/已启用/健康检查可用的 Agent 数量、各 Agent 的 CLI 状态与登录状态（无法检测时显示"未知"，未检查时显示"未检查"）、运行中任务数、最近任务、运行中的 MCP Server 实例、重要警告。
2. THE Overview SHALL 提供快捷入口：运行健康检查、添加项目、任务记录、权限设置。
3. THE Overview SHALL NOT 显示无法通过真实接口获得的数据（额度、Token 统计、进度百分比）。

## M4 Agents

1. THE Manager SHALL 列出配置中的所有 Agent，并显示 Adapter、启用状态、配置的与自动检测到的可执行文件、并发上限、模型、能力、支持的权限档位、最近一次健康检查结果。
2. THE Manager SHALL 支持新增、编辑、删除、启用、禁用 Agent。可编辑字段：Adapter、可执行文件、并发上限、模型、启用状态。
3. THE Adapter 选项 SHALL 来自 Adapter Registry（`ADAPTERS`），另可填写 `package.module:ClassName`；Manager 中不得写死 Agent 种类或数量。
4. IF 所选 Adapter 无法加载，THEN THE Manager SHALL 拒绝保存并提示需要先完成 Adapter 接入（指向文档）。
5. WHEN 删除 Agent，THE Manager SHALL 只删除配置中的 `[agents.<id>]` 表，并明确说明不会卸载 CLI、不会删除账户、历史记录或该 CLI 的用户配置。IF 该 Agent 被某项目引用为 Supervisor 或 Worker，THEN SHALL 拒绝删除并说明原因。
6. WHEN 用户运行健康检查，THE Manager SHALL 调用 Adapter 现有的 `check_availability()`（不消耗模型额度），显示可执行文件路径、版本、登录状态与错误详情。

## M5 Projects

1. THE Manager SHALL 支持添加本地 Git 仓库（必须是仓库根目录），显示名称、路径与 Git 状态（分支、HEAD、未提交文件数）。
2. 每个项目 SHALL 可设置：Supervisor（单选）、Worker（多选，数量不限）、默认权限档位（read_only / workspace_write / restricted_exec / 使用全局默认）。
3. THE Supervisor 选项 SHALL 只包含其 Adapter 声明了可注册 MCP Client 类型的 Agent；Worker 选项 SHALL 包含所有 Adapter 可加载的 Agent，并排除所选 Supervisor。
4. IF Supervisor 同时出现在 Worker 中，THEN THE 系统 SHALL 拒绝保存（Manager 与配置校验都拒绝）。
5. THE 项目配置 SHALL 保存在配置文件 `[projects.<id>]` 中；为项目注册的 MCP Server 启动参数 SHALL 包含 `--supervisor <id> --project <project_id>`。
6. WHEN MCP Server 以 `--project` 启动，THE MCP Server SHALL：
   - 拒绝派发给不在该项目 Worker 列表中的 Agent（`worker_not_allowed`）；
   - 在任务未指定 `permission_profile` 时使用项目默认权限；
   - IF 项目在配置中不存在，THEN 拒绝所有派发（`project_not_configured`）；
   - IF 项目配置的 Supervisor 与 `--supervisor` 不同，THEN 拒绝所有派发（`supervisor_mismatch`）；
   - 在 `list_agents` 与 `health_check` 中报告项目约束。
7. WHEN MCP Server 未带 `--project` 启动，THE 行为 SHALL 与 v0.1.0 相同。
8. THE Manager SHALL 一键为所选 Supervisor 注册、更新、卸载项目级 MCP，调用现有 `scripts\register-mcp.ps1`（保留其他 MCP Server、修改前备份），并显示每种 MCP Client 配置文件中 agent-bridge 条目的实际启动参数，以及这些参数与当前项目配置是否一致。
9. THE Manager SHALL NOT 将项目设置为 Codex 可信项目；WHERE Codex 需要信任项目才能加载项目级配置，Manager SHALL 只读显示信任状态并说明需要用户在 Codex 中信任。
10. WHEN Supervisor 被修改，THE Manager SHALL 提示：需要为新 Supervisor 注册 MCP；旧 Supervisor 的注册仍存在时会被 MCP Server 拒绝派发，可以卸载；各 MCP Client 是否需要重新加载。THE Manager SHALL 明确说明选择 Supervisor 不会启动对应 IDE 或 Agent 会话。
11. THE Manager SHALL 为项目生成可复制的 Supervisor Prompt（基于 AGENTS.md，包含项目的 Supervisor、Worker、默认权限），并说明各 Supervisor 的放置位置。
12. WHEN 删除项目，THE Manager SHALL 只删除 `[projects.<id>]`，不删除仓库文件；IF 项目仍有 agent-bridge 注册，THEN SHALL 提示先卸载。

## M6 Tasks

1. THE 任务列表 SHALL 显示 Task ID、所属项目、Worker Agent、标题、状态、开始时间、耗时，支持按项目、Agent、状态筛选与分页。
2. THE 任务详情 SHALL 显示：原始任务描述、Agent 摘要（标注为不可信）、错误与警告、Process / Agent / Bridge Checks / Acceptance 四部分 Outcome、事件日志与 stdout/stderr（分页）、修改文件列表、Git Diff（分页）、worktree 路径与分支。
3. THE Manager SHALL 复用调度器现有的 `result` / `logs` / `diff` 逻辑，SHALL NOT 显示虚构的进度百分比。
4. THE 页面 SHALL 支持手动刷新与可选的定时刷新（5 秒）。
5. WHERE 任务处于 queued / starting / running，THE Manager SHALL 提供"取消"按钮，复用 `TaskManager.cancel()` 现有的跨实例取消路径（终止该任务的命名 Job Object），并在确认后执行。THE Manager SHALL NOT 以只修改数据库状态的方式模拟取消。
6. WHERE 任务已结束且有 AgentBridge 创建的 worktree，THE Manager SHALL 提供清理操作，复用 `TaskManager.cleanup()` 的安全检查，且：
   - SHALL NOT 提供 `force`：有未提交修改时拒绝；
   - 默认保留分支 `agent/<task_id>`；用户选择同时删除分支时，IF 分支包含尚未合并到仓库当前 HEAD 的提交，THEN 拒绝删除分支。

## M7 Security 与 Antigravity 无沙箱执行

1. THE Security 页面 SHALL 允许设置全局默认权限档位（read_only / workspace_write / restricted_exec），并显示每个 Agent 在三个档位下是否可用、CLI 层约束、操作系统隔离情况与兼容性说明。
2. THE Adapter SHALL 通过统一接口声明 Sandbox 信息与可由用户切换的安全选项；Manager SHALL 据此生成界面，不写死 Agent 名称。
3. THE Antigravity Adapter SHALL 声明 `allow_unsandboxed_exec` 选项：默认 false；显示当前操作系统版本、agy 终端沙箱是否可用（Windows 11 24H2，内部版本 26100 及以上）、restricted_exec 当前有效模式、是否已允许无沙箱执行、是否需要重启 MCP Server。
4. WHEN 用户开启 `allow_unsandboxed_exec`，THE Manager SHALL 显示风险提示并要求用户勾选确认；IF 请求中没有确认，THEN 服务器端 SHALL 拒绝。风险提示 SHALL 包含："当前 Windows 环境不支持 Antigravity 原生命令沙箱。启用此选项后，Antigravity 将能够在没有操作系统沙箱保护的情况下执行已授权命令。命令白名单、Git Worktree 和 Windows Job Objects 不构成完整安全隔离。请仅在可信项目中使用。"
5. WHEN 开启后启动的 MCP Server 派发 Antigravity restricted_exec 任务，THE Adapter SHALL 使用命令白名单（`--settings`）与 `--mode accept-edits` 执行；WHEN 关闭后，SHALL 返回 `capability_not_supported`。
6. THE 系统 SHALL NOT 使用全权限或跳过全部审批的参数，SHALL NOT 改变 Codex 与 Kiro 的权限策略，SHALL NOT 把无沙箱执行描述为获得了操作系统沙箱。
7. THE Security 页面 SHALL 只读列出其余安全机制：自派发防护、递归委派防护、禁止 push / merge、worktree 隔离、Job Object 进程树管理、危险参数拒绝。
8. THE 文档 SHALL 说明生效机制：配置写入文件 → 新启动的 MCP Server 加载 → 其派发的新任务使用新参数；运行中的任务保持启动时的 CLI 参数；运行中的 MCP Server 需重启。

## M8 Settings

1. THE Settings 页面 SHALL 只开放已有配置支持的参数：全局最大并发任务数、默认任务超时、数据目录、Worktree 根目录、Worktree 自动清理、Manager 端口。日志目录 SHALL 只读显示（由数据目录决定）。
2. THE Manager SHALL 支持保存、重新加载、恢复这些参数的默认值、立即备份、从备份恢复配置文件。
3. THE Settings 页面 SHALL 说明每个参数的生效方式（新 MCP Server 实例 / Manager 重启 / 需要更新 MCP 注册），并说明保存配置不会中断运行中的任务。
4. WHEN 数据目录与已注册 MCP 启动参数中的 `--data-dir` 不一致，THE Projects 页面 SHALL 显示不一致并提供"更新 MCP 注册"。

## M9 Web 安全

1. THE Manager SHALL 拒绝 Host 头不是 `127.0.0.1` 或 `localhost` 的请求（防 DNS Rebinding）。
2. THE Manager SHALL 对所有修改操作（POST）校验 Origin（缺失时校验 Referer）与 CSRF Token；GET 请求 SHALL 无副作用。
3. THE Manager SHALL 设置 Content-Security-Policy（仅允许同源脚本与样式）、`X-Frame-Options: DENY`、`X-Content-Type-Options: nosniff`。
4. THE Manager SHALL 对所有输出进行 HTML 转义（日志、Diff、摘要、提示词），SHALL 对摘要、日志、提示词再做一次凭证脱敏。
5. THE Manager SHALL 用严格正则校验 Task ID、Agent ID、Project ID，防止路径穿越；SHALL 只以参数数组调用固定的脚本与 git，不提供任意命令执行接口。
6. 删除 Agent、删除项目、卸载 MCP、清理 worktree、取消任务、开启无沙箱执行 SHALL 需要确认。

## M10 测试与交付

1. THE 现有测试 SHALL 全部通过；新增功能 SHALL 有 Mock 测试（配置读写、项目约束、注册脚本、Web 安全、任务页面、取消与清理安全检查）。
2. THE 交付 SHALL 包含真实测试：真实 MCP 注册（真实 MCP Client 加载/真实 STDIO 启动注册的命令）、真实 Antigravity restricted_exec（开启前拒绝 → 开启后执行 → 关闭后拒绝）、原有核心功能回归。
3. 未完成或受额度限制的真实测试 SHALL 在测试报告中标为未通过或未执行，不得标为通过。
4. THE 交付 SHALL 包含界面截图、Manager 使用文档、已知限制。
