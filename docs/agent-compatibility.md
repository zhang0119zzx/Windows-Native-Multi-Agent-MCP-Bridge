# Agent 兼容性矩阵

验证日期：2026-12-02　机器：Windows 10 Pro 21H2（10.0.19044）x64，PowerShell 7.5.3，Python 3.12.3，Node 24.15，Git 2.54.0
Agent 版本：Codex CLI 0.171.0-alpha.13.2（桌面版内置）、kiro-cli 3.8.1、agy 1.5.22；Kiro IDE 1.6.8；CodeBuddy Code 2.188.1（npm，2026-12-03 验证，见 §10）

图例：✅ 本机用真实 Agent 验证　❌ 不支持 / 被拒绝（原因见备注）　⚠️ 可用但有限制　📄 仅依据文档实现，未验证

测试证据见 [test-report.md](test-report.md)。T 编号对应 §5 的联调记录。

## 1. 安装与来源

| Agent | 位置 | 来源与校验 |
| --- | --- | --- |
| Codex | `%LOCALAPPDATA%\OpenAI\Codex\bin\<hash>\codex.exe`（随 Codex 桌面版安装并自动更新） | 见 §6 关于 npm 版 `codex` 的说明 |
| Kiro CLI | `%LOCALAPPDATA%\Kiro-Cli\kiro-cli.exe` | 官方脚本 `cli.kiro.dev/install.ps1`，已审阅。MSI SHA-256 与官方 manifest 一致，Authenticode 签名者 `Amazon Web Services, Inc.` |
| Antigravity CLI | `%LOCALAPPDATA%\agy\bin\agy.exe` | 官方脚本 `antigravity.google/cli/install.ps1`，已审阅。SHA-512 与 manifest 一致，Authenticode 签名者 `Google LLC` |

**Kiro CLI 与 Windows 10**：官方文档写 Windows 11，但 3.8.1 在 Windows 10 21H2 上可以原生安装和运行，完整 Worker 功能已验证，包括 Windows 本地命令沙箱。不需要替代接口。kiro-cli 的登录与 Kiro IDE 分开。

## 2. Supervisor 兼容性（作为 MCP Client 调用 AgentBridge）

| Supervisor | 配置（项目级） | 状态 | 证据 |
| --- | --- | --- | --- |
| Kiro IDE 1.6.8 | `<项目>\.kiro\settings\mcp.json` | ✅ | 自动连接；修改 mcp.json 后自动重启 Server。派发到 Codex、Antigravity，以及两者并行（T1–T5）。自派发被拒绝 |
| Kiro CLI 3.8.1（headless） | 同上（headless 运行也加载工作区 MCP 配置） | ✅ | 独立项目中调度 Codex + Antigravity 并行（T12）。只信任 `@agent-bridge` 工具（`--trust-tools=@agent-bridge`） |
| Codex 0.171 | `<项目>\.codex\config.toml`（项目需受信任） | ✅ | 本仓库中调度 Antigravity（T6），以及 Kiro + Antigravity 并行（T7）。独立项目中调度 Kiro + Antigravity 并行（T11） |
| Antigravity CLI 1.5.22（headless） | `<项目>\.agents\mcp_config.json` | ✅ | 独立项目中调度 Codex + Kiro 并行（T10）。`agy mcp list` 只显示全局配置，但运行时会加载项目级文件（全局配置为空时仍调用成功）。需允许该次运行调用 `mcp(agent-bridge/*)` |
| Antigravity App / IDE | 项目级 `<项目>\.agents\mcp_config.json`，或用户级 `~/.gemini/config/mcp_config.json`（Manager「用户级注册」，`--project-from-repository`） | ⚠️ | 同一份用户级注册已用真实 agy 会话验证（项目约束生效）；IDE 图形界面中的调用需要用户按 [manager.md §2](manager.md#在-antigravity-ide-中手动验证不使用-gui-自动化) 手动验证（不使用 GUI 自动化） |

所有 Supervisor 都能看到同一个数据目录，派发给自己会被 `[self_dispatch_forbidden]` 拒绝。

**v0.2.0 项目级注册（AgentBridge Manager）**：

| Supervisor 的 MCP Client | Manager 注册 / 卸载 | 真实 Client 识别 | 注册的命令可启动 |
| --- | --- | --- | --- |
| Kiro（`.kiro/settings/mcp.json`） | ✅ | ✅ `kiro-cli mcp list` 在项目目录中列出 agent-bridge | ✅ 真实 MCP STDIO：list_agents、health_check、dispatch_task（Antigravity 实际执行） |
| Codex（`.codex/config.toml`） | ✅ | ✅ `codex mcp list --json` 显示 `--project todo` 的新参数（已信任的项目；验证后恢复原配置） | ✅ 真实 MCP STDIO：list_agents 返回项目约束；派发给自己被拒绝 |
| Antigravity CLI（`.agents/mcp_config.json`） | ✅ | ✅ 真实 headless agy 会话在项目中调用 list_agents、dispatch_task（codex 被 `worker_not_allowed` 拒绝，kiro 任务成功）、wait_tasks、get_task_result | ✅ |
| Antigravity 用户级（`~/.gemini/config/mcp_config.json`，`--project-from-repository`） | ✅（需勾选确认；写入链接目标，不破坏 `~/.gemini/antigravity/mcp_config.json` 链接） | ✅ 真实 agy 会话（项目中没有项目级文件）：`mode = from_repository`，codex → `worker_not_allowed`，未配置的仓库 → `project_not_configured` | ✅ |
| Antigravity IDE 图形界面 | 同上 | ⏳ 需要用户手动验证（步骤见 manager.md §2） | — |

## 3. Worker 兼容性（被 AgentBridge 以 Headless 方式启动）

| 能力 | Codex（`codex exec --json`） | Kiro（`kiro-cli chat --v3 --no-interactive --output-format stream-json`） | Antigravity（`agy` stream-json） |
| --- | --- | --- | --- |
| Windows 原生运行 | ✅ | ✅（Windows 10 亦可） | ✅ |
| 认证复用 / 无额度检测 | ✅ 桌面版登录；`codex login status` | ✅ `kiro-cli login`；`kiro-cli whoami` | ✅ 复用 Antigravity 账户；`agy usage --json`（账户额度查询，不调用模型，token 计数为 0；同时报告剩余额度） |
| 非交互执行（stdin 传提示词） | ✅ | ✅ | ✅ |
| 结构化输出解析 | ✅ `thread.started` / `item.*` / `turn.completed` / `turn.failed` | ✅ `runStarted` / `sandboxStatus` / `sessionUpdate`（ACP：`agent_message_chunk`、`tool_call`、`tool_call_update`）/ `metadata` / `runFinished` / `runError` | ✅ `init` / `step_update` / `result`（含 `denied_actions`） |
| Session ID | ✅ `thread_id` | ✅ `sessionId`（`sess_...`） | ✅ `conversation_id` |
| 真实代码修改 + worktree 隔离 + Diff | ✅ | ✅ | ✅ |
| 会话恢复（resume_task） | ✅ `codex exec resume <id>` | ✅ `--resume-id <id>` | ✅ `--conversation <id>` |
| 运行中取消（进程树清理） | ✅ | ✅ | ✅ |
| 与其他 Worker 并行 | ✅ | ✅ | ✅ |
| 运行中追加指令 | ❌ exec 模式不支持 | ❌ headless 不支持（ACP 可，Phase 2） | ❌ 当前实现不支持（多回合 stdin 可，Phase 2） |
| 错误分类（真实样本） | 额度耗尽 → `quota_exceeded`；配置不兼容 → `config_error` | 未登录 → `auth_required` | 额度耗尽 → `quota_exceeded`；无输出且有被拒操作 → `permission_denied` |
| 防递归 | ✅ 在 Worker 目录检测 `codex mcp list`，对本次运行禁用 AgentBridge | ✅ 生成的配置 `includeMcpJson: false`，Worker 不加载任何 mcp.json | ✅ 通用防护：命名 Job Object + 环境变量（Worker 内启动的 Bridge 拒绝派发） |
| 额外 API 费用 | 无（ChatGPT 订阅额度） | 无（Kiro 账户额度，未设置 `KIRO_API_KEY`） | 无（Google 账户额度） |

## 3.1 模型调优（模型 / 思考强度 / 上下文窗口）

三者的取值与对应的 CLI 参数来自各 CLI 自己的 `--help`（本次核对：codex-cli 0.173.0-alpha、kiro-cli 3.8.1、agy 1.5.22、codebuddy 2.188.1），Adapter 把它们翻译成参数；不支持的组合会被拒绝，不会静默忽略。

| 项 | Codex | Kiro | Antigravity | CodeBuddy |
| --- | --- | --- | --- | --- |
| 模型 | ✅ `-m <model>` | ✅ `--model <model>` | ✅ `--model <model>` | ✅ `--model <model>`（取值见 CLI 帮助） |
| 思考强度 | ✅ `-c model_reasoning_effort="…"`：low / medium / high / xhigh / max / ultra（`codex debug models` 的 supported_reasoning_levels，逐模型不同） | ✅ `--effort`：low / medium / high / xhigh / max | ✅ `--effort`：low / medium / high / xhigh / max | ✅ `--effort`：minimal / low / medium / high / xhigh / max |
| 上下文窗口 | ✅ `-c model_context_window=<n>`（8000–872000），并按 80% 设 `model_auto_compact_token_limit`。⚠️ 配置值只是假设值：运行时受模型 `max_context_window` 限制，再按 95% 生效（本机实测：配置 1000000 → 会话报告 828400，即 872000 × 95%）。`model_auto_compact_token_limit` 高于实际窗口时永不触发 | ❌ 无对应参数 | ❌ 无对应参数 | ⚠️ `--autocompact <n>`（100000–1000000）：自动压缩阈值，不是模型窗口本身 |
| 未设置时的默认值来源 | 读取 `$CODEX_HOME\config.toml`（默认 `~\.codex\config.toml`）并显示 | 无法读取，显示「CLI 默认（无法读取）」 | 同 Kiro | 同 Kiro |

设置位置：`[agents.<id>]` 的 `model` / `reasoning_effort` / `context_window`（Manager 的 Agent 详情页同样可编辑，并显示将要生成的参数）；Supervisor 可用 `dispatch_task(..., model=, reasoning_effort=, context_window=)` 按任务覆盖。`list_agents.tuning` 与 `get_task_result.tuning` 分别给出「将要使用」和「本次实际使用」的值。

## 4. 权限档位：实际约束（Worker）
| 档位 | Codex | Kiro | Antigravity |
| --- | --- | --- | --- |
| `read_only` | ✅ `sandbox_mode=read-only` | ✅ 生成的 `agentbridge-read-only`：只有读工具，fs_write / shell / mcp / subagent 被 deny（deny 优先于用户自己的 allow 规则） | ✅ `--mode plan`；命令被拒绝 |
| `workspace_write` | ✅ 沙箱写入限于 worktree 和 `%TEMP%`；命令在沙箱中运行，无网络 | ✅ `agentbridge-workspace-write`：允许写 `./**`；shell 被 deny。写 worktree 以外的路径：生成的配置**没有**对应的 deny 规则，Kiro 会请求审批，headless 中被拒绝（本机真实验证）；如果你自己的 `permissions.yaml` 允许写这些路径，则会被允许 | ✅ `--mode accept-edits`：允许编辑工作区文件；命令被拒绝 |
| `restricted_exec` | ✅ 同沙箱（真实验证：`node` 测试通过；写 worktree 以外的用户目录被拒绝）。⚠️ 沙箱以独立 Windows 用户运行，看不到按用户安装的 Python | ✅ `agentbridge-restricted-exec` + `--sandbox`。命令白名单只放行构建/测试命令的开头（真实验证：`python -m unittest` 通过、`whoami` 被 deny）。⚠️ 白名单包含 `python *`、`node *` 等解释器，所以它只能拦住误用的命令，拦不住故意的：例如 `python -c "import os; os.system('whoami')"` 能运行任意程序。真正的限制来自操作系统沙箱，但它**只约束 shell 命令**：`fsMode=block`、网络 `default_blocked`，命令写 worktree 以外被拒绝（真实验证）。Kiro 内置的文件工具不在沙箱内，由生成的配置约束（允许 `./**`，其他路径同 workspace_write）。自动授予 PATH 上 python/node/git/dotnet 等安装目录的**只读**权限。⚠️ `node --test`（会启动子进程）在沙箱内 120 秒超时；直接运行测试文件可以 | ❌ 默认拒绝：agy 的终端沙箱需要 Windows 11 24H2。⚠️ 显式开启 `allow_unsandboxed_exec` 后（v0.2.0 起可在 Manager「权限」页经风险确认开启，已真实验证：关闭 → 拒绝，开启 → `python -m unittest` 通过、`whoami` 被拒，再关闭 → 拒绝）：白名单命令可运行（`python -m unittest` 通过、`whoami` 被拒绝），但白名单中的解释器可以执行**任意代码**，并且**没有操作系统隔离**。也就是说，开启后等同于允许 Worker 以你的身份运行任意程序。agy 在一次拒绝后会结束本回合，Bridge 判为 `permission_denied` |

不论哪个档位，AgentBridge 自己都不使用全权限参数（`--dangerously-*`、`--trust-all-tools`、`--yolo`、`danger-full-access`、`always-proceed`）。配置中出现这些参数时派发会被拒绝，除非你显式设置 `[security].allow_dangerous_flags = true`。

## 5. 联调记录

### 演示仓库 `D:\AgentBridge-E2E\演示 项目`（Python，路径含中文与空格）

| # | 场景 | 结果 |
| --- | --- | --- |
| T1 | Kiro IDE → Codex：新增 `subtract()` 与单测 | ✅ Diff 正确，Supervisor 自行运行测试通过 |
| T2 | Kiro IDE → Codex：`resume_task` 修改意见 | ✅ 同一会话（记得上一回合）、同一 worktree |
| T3 | Kiro IDE → Codex：运行中取消 | ✅ 8 个进程全部终止 |
| T4 | Kiro IDE → Antigravity：新增 `multiply()` | 首次发现 Adapter 缺陷：Bridge 把 Antigravity 的虚假成功报告为成功，已修复；修复后 `retry_task` ✅ |
| T5 | Kiro IDE 并行调度 Codex + Antigravity | ✅ 两个进程同时启动；worktree 互相隔离；测试通过 |
| T6 | Codex → Antigravity | ✅ |
| T7 | Codex 并行调度 Kiro + Antigravity | ✅ 运行时间重叠；各自只修改自己的文件 |

### 独立项目 `D:\AgentBridge-E2E\独立项目 todo`（Node.js，独立 Git 仓库）

验证 AgentBridge 可被其他项目直接复用：在该项目中用 `register-mcp.ps1 -Scope workspace` 为三个 Supervisor 注册，由各 Supervisor 在该项目目录中运行。每次都是两个 Worker 并行写代码。之后测试从 Bridge 数据库独立核实，在每个 worktree 中运行 `node test/run.js`，并确认项目主工作区与 HEAD 不变。

| # | Supervisor | Workers | 结果 |
| --- | --- | --- | --- |
| T10 | Antigravity CLI | Codex + Kiro | ✅ 测试 2/2、3/3 通过 |
| T11 | Codex | Kiro + Antigravity | ✅ 测试 3/3、4/4 通过 |
| T12 | Kiro CLI | Codex + Antigravity | ✅ 测试 2/2、5/5 通过 |

清理前，12 个 worktree 的 Diff 与测试输出已保存在 [evidence/real-e2e-2026-12-02.md](evidence/real-e2e-2026-12-02.md)，之后用 `cleanup_workspace(force, delete_branch)` 全部删除。

## 6. 旧版 npm Codex CLI

| 项 | 结论 |
| --- | --- |
| 本机情况 | PATH 上的 `%APPDATA%\npm\codex.cmd`（npm 包 `@openai/codex`）在本次开发开始时是 0.46.0，无法读取 `~/.codex/config.toml`（不认识 `model_reasoning_effort = "ultra"`）。04:12 时它被更新到 0.173.0（不是 AgentBridge 更新的），现在可以读取该配置 |
| AgentBridge 默认行为 | 未显式配置时，Codex Adapter **优先**使用桌面版内置的 `codex.exe`（原生 exe，不经过 cmd.exe 与 node），找不到时才使用 PATH。示例配置也显式写了桌面版路径的 glob |
| 兼容性检测 | 健康检查运行 `codex login status`；CLI 读不了配置时报告 `config_error`，并给出可执行文件路径 |
| 固定版本 | 在 `[agents.codex].executable` 写绝对路径即可（例如指定 npm 版） |

## 7. 本机发现的环境限制

| 发现 | 影响与处理 |
| --- | --- |
| Antigravity 被拒命令后以 `SUCCESS` 结束、无输出、无修改 | Bridge 根据 `denied_actions`、空回复和"写任务无修改"三项判断为 `failed / permission_denied`。提示词告诉 Worker 当前档位能用什么。另有回归测试，见 test-report |
| Codex 沙箱看不到按用户安装的 Python | Codex 会如实报告无法运行测试。`restricted_exec` 下 Node/Git/dotnet（安装在 Program Files 或 D:\）可用。需要 Python 时：为所有用户安装 Python，或改用 Kiro |
| Codex `workspace-write` 允许写 `%TEMP%` | Codex 的设计如此（构建工具需要）。如需更严格，可在 `permission_args` 中加 `-c sandbox_workspace_write.exclude_tmpdir_env_var=true` |
| Kiro Windows 沙箱 `fsMode=block` 下命令看不到工具链 | Adapter 自动为 PATH 上的工具链安装目录生成只读规则，可用 `options.exec_read_paths` 覆盖 |
| agy `--disable-slash-commands` 使 `--mode` 失效 | 不使用该参数 |
| 已打开的 MCP Client 看不到新 PATH | 未配置路径时回退到官方安装位置 |
| Kiro CLI 以管理员身份运行时在 stderr 打印警告 | 不影响功能；本机会话为管理员。建议在普通权限终端中运行主 Agent |

## 8. 不使用的方式

不使用 GUI 自动化、Computer Use、截图或模拟键鼠，不解析 TUI 画面。不使用 Antigravity 内部的 `language_server.exe agentapi`。不读取或复制任何凭证文件，也不设置 API Key 环境变量。

## 9. 剩余额度查询

健康检查（Manager「Agents」页的「剩余额度」列、MCP `health_check` 的 `quota` 字段）显示各 CLI 自己报告的额度，AgentBridge 不做估算。全部在 2026-12-03 用真实账户验证，都不调用模型。

| Agent | 来源 | 显示内容 |
| --- | --- | --- |
| Codex | `codex app-server` JSON-RPC `account/rateLimits/read`（与 Codex TUI 的 /status 相同的数据） | 5 小时窗口、每周窗口的剩余百分比与重置时间；是否已达限制；可用的免费重置次数。只保留额度字段，丢弃账户 ID 等 |
| Kiro | `kiro-cli acp`：新建会话（生成的只读配置，不加载 MCP，空目录）后执行 `/usage`（`_kiro.dev/commands/execute`） | 套餐 credits、赠送 / 加购 credits 的剩余量与过期时间、计费周期重置日。约 6 秒 |
| Antigravity | `agy usage --json`（与登录检测是同一次调用） | 每个模型组的每周、5 小时窗口剩余百分比与重置时间。同组模型共享额度，任一窗口用完该组就不可用；只有所有组都用完才标为"额度已用完" |
| CodeBuddy | 不支持 | 2.188.1 没有查询额度的命令。ACP 方法 `_codebuddy.ai/getUserInfo` 会返回登录令牌，所以不使用 |

查询失败（超时、CLI 版本不支持等）不影响健康检查结果，只在该列显示"查询失败"及原因。回放样本：`tests/fixtures/codex_real_rate_limits.json`、`kiro_real_usage.json`、`antigravity_real_usage.json`（已去除账户信息，用 `scripts/capture_quota_samples.py` 重新采集）。

## 10. CodeBuddy（Worker）

验证日期：2026-12-03，`@tencent-ai/codebuddy-code` 2.188.1（npm 安装的 `codebuddy.cmd`），同一台 Windows 10 21H2。

| 项 | 结论 |
| --- | --- |
| 安装与登录 | `npm install -g @tencent-ai/codebuddy-code`，运行一次 `codebuddy` 并 `/login`。没有免额度的登录检测命令（`--help` 和内部命令表中都没有 whoami / usage 一类命令；`--max-turns 0` 不检查登录），所以健康检查发送一次最小的模型请求：一行系统提示词、只有 Read 工具、1 回合、空目录，实测约 3000 个输入 token。成功结果缓存 1 小时（`options.auth_probe_ttl_seconds`），`options.auth_probe = false` 可关闭。未登录时 CLI 在调用模型之前就以 `result:error_during_execution` 结束（不消耗额度），健康检查显示未登录，派发的任务判为 `auth_required` |
| WorkBuddy 自带的 CLI | `<WorkBuddy>\resources\app.asar.unpacked\cli` 是同一个程序（2.176），但单独运行时未登录：WorkBuddy 在启动它时才传入凭证。AgentBridge 不读取或复制凭证，所以不使用它 |
| 非交互执行 | `codebuddy -p --output-format stream-json --verbose`，提示词从 stdin 传入。事件：`system/init`、`assistant`（`text` / `thinking` / `tool_use`）、`user`（`tool_result`）、`file-history-snapshot`、`result` |
| 结论来源 | 出错时进程退出码也是 0（真实观察），所以按 `result.subtype` / `is_error` / `errors` 判断 |
| 会话恢复 | ✅ `--resume <session_id>`：真实 `resume_task` 记得上一回合，在同一 worktree 中继续 |
| 运行中取消 | ✅ `cancel_task` 后没有残留的 codebuddy / node 进程 |
| 防递归 | `--strict-mcp-config`（init 事件中 `mcp_servers` 为空），Worker 不加载任何 MCP Server |
| 额外 API 费用 | 无（CodeBuddy 账户额度，未设置 API Key） |

**权限档位（全部真实验证）**

| 档位 | 实现 | 验证结果 |
| --- | --- | --- |
| `read_only` | `--permission-mode default --tools Read,Glob,Grep`，`--disallowedTools` 拒绝写、命令、网络、子 Agent、协作、MCP 资源等工具，`--setting-sources user`，`--strict-mcp-config` | 模型只拿到 Read/Glob/Grep；要求写文件、运行 `whoami` 都无法执行，worktree 无修改 |
| `workspace_write` | 同上，`--tools` 加 Edit/Write/MultiEdit/NotebookEdit；`--settings` 传入 AgentBridge 生成的 PreToolUse 钩子（`adapters/codebuddy_guard.py`），只批准 worktree 内的编辑 | worktree 内新建、多级目录、Edit 均成功；写同级目录、用户目录、`%TEMP%`、`../`、`.git/hooks/` 全部被钩子拒绝。钩子无法运行时，编辑全部被拒绝（fail closed） |
| `restricted_exec` | 不支持，派发返回 `capability_not_supported` | CodeBuddy 在 Windows 上没有本地命令沙箱（`--sandbox` 指 Docker / E2B） |

**为什么 workspace_write 用钩子**：本机实测，`--permission-mode acceptEdits` 会批准**任意路径**的写入（同级目录、用户目录、`%TEMP%` 都写成功）；按路径的允许规则（`Write(./**)`、`Edit(./**)`、`Write(/**)`、`Write(//D:/…/**)`）在 Windows 上都不匹配，而 `Write(**)` 又放行所有路径。所以改用 `default` 模式：编辑默认需要审批，headless 下被拒绝，只有守卫钩子批准的 worktree 内编辑才能执行。钩子由 `AGENTBRIDGE_WRITE_ROOT`（Bridge 设置，不来自模型输入）决定允许的目录，并拒绝 `.git`、`.codebuddy`、UNC、设备路径和备用数据流。

**限制**

- `--setting-sources user`：仓库中的 `.codebuddy/settings*.json`（hooks、允许规则）不会加载，你自己用户级的 hooks 仍会运行。
- 钩子命令依赖 CodeBuddy 用来运行 hooks 的 shell（本机是 Git Bash）。如果它无法运行，workspace_write 的所有编辑都会被拒绝，任务表现为写任务无修改。
- 会话记录由 CLI 保存在它自己的配置目录中（本机为 `~/.workbuddy/projects/`），可能出现在 WorkBuddy 的历史中。
- 只接入为 Worker。作为 Supervisor 时，WorkBuddy 可以在自己的 MCP 设置中手动添加 AgentBridge（`--supervisor workbuddy`），未验证；Manager 的「注册 MCP」不支持它。

**联调记录**（演示仓库 `D:\AgentBridge-E2E\cb-e2e`，Python；通过真实 MCP STDIO 启动 `agent_bridge.server --supervisor kiro`，使用用户配置）

| # | 场景 | 结果 |
| --- | --- | --- |
| C1 | `list_agents` / `health_check` | codebuddy 可派发，档位为 read_only、workspace_write；CLI 可用，2.188.1 |
| C2 | `restricted_exec` 派发 | `[capability_not_supported]` |
| C3 | `workspace_write`：新增 `subtract()` 与单测 | ✅ 修改 2 个文件，越界 0，Diff 正确 |
| C4 | `resume_task`：再加 `multiply()`，并说出上一回合加了什么 | ✅ 同一会话（回答 subtract）、同一 worktree；Supervisor 在 worktree 中运行 `python -m unittest`：3/3 通过 |
| C5 | `read_only` 长任务运行中 `cancel_task` | ✅ `cancelled`，无残留进程 |

验证后 worktree 已用 `cleanup_workspace(force, delete_branch)` 删除。回放样本：`tests/fixtures/codebuddy_real_*.jsonl`。
