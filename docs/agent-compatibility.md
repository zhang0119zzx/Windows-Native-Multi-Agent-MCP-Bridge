# Agent 兼容性矩阵与技术验证报告

最近验证：2026-12-02　机器：Windows 10 Pro 21H2（10.0.19044）x64，PowerShell 7.5.3，Python 3.12.3，Git 2.54.0

图例：✅ 本机用真实 Agent 验证　📄 仅依据官方文档实现（本机未验证）　❌ 不支持 / 阻塞　⏳ 待验证（原因见备注）

## 1. 安装与来源校验

| Agent | 版本 / 位置 | 来源与校验 |
| --- | --- | --- |
| Codex | codex-cli 0.171.0-alpha.13.2，Codex 桌面版内置 `%LOCALAPPDATA%\OpenAI\Codex\bin\<hash>\codex.exe` | 随 Codex 桌面版安装。PATH 上的 npm `codex` 0.46.0 读不了当前 `~/.codex/config.toml`（`model_reasoning_effort = "ultra"`），健康检查报告 `config_error`，不使用 |
| Kiro CLI | kiro-cli 3.8.1，`%LOCALAPPDATA%\Kiro-Cli\kiro-cli.exe`（MSI 按用户安装，加入用户 PATH） | 官方脚本 `https://cli.kiro.dev/install.ps1`（已逐行审阅：取 manifest → 下载 MSI → 校验 SHA-256 → `msiexec /quiet`）。手动执行同样步骤：MSI SHA-256 与官方 manifest 一致；MSI 与 exe 的 Authenticode 签名有效，签名者 `Amazon Web Services, Inc.` |
| Antigravity CLI | agy 1.5.22，`%LOCALAPPDATA%\agy\bin\agy.exe`（加入用户 PATH） | 官方脚本 `https://antigravity.google/cli/install.ps1`（已审阅：取 manifest → 下载 → 校验 SHA-512 → 复制 → `agy install` 配置 PATH）。手动执行同样步骤：SHA-512 与 manifest 一致；Authenticode 签名有效，签名者 `Google LLC` |

### Kiro CLI 在 Windows 10 上的结论

官方文档把 Kiro CLI 的 Windows 要求写为 Windows 11，但 3.8.1 在本机 Windows 10 21H2 上可以原生安装和运行：`--version`、`whoami`、`diagnostic`、`chat --help` 正常；`chat --v3 --no-interactive --output-format stream-json` 能启动并输出结构化 `runError`（未登录时 `stage: "auth"`）。因此不需要寻找替代接口（ACP 同样由 kiro-cli 提供）。

剩余未知项：登录后的实际任务执行（**需要用户执行 `kiro-cli login`**，Kiro CLI 不共享 Kiro IDE 的登录），以及 Windows 本地命令沙箱（需要一次管理员 `/sandbox setup`）。

## 2. Supervisor 兼容性（作为 MCP Client 调用 AgentBridge）

| Supervisor | 配置位置 | 状态 | 证据 |
| --- | --- | --- | --- |
| Kiro IDE 1.6.8 | `<项目>\.kiro\settings\mcp.json`（项目级） | ✅ | Kiro IDE 自动连接；修改 mcp.json 后自动重启 Server；`list_agents` 返回 `supervisor: "kiro"`；`dispatch_task(agent="kiro")` 被拒绝 `[self_dispatch_forbidden]`；真实派发 T1–T5（§4） |
| Codex 0.171 | `<项目>\.codex\config.toml`（项目级，需信任项目） | ✅ | 注册并信任后 `codex mcp list` 列出 `agent-bridge`。`codex exec` 作为 Supervisor 依次调用 `list_agents`、`dispatch_batch`、`wait_tasks`、`get_task_diff` 成功，`dispatch_task(agent="codex")` 被拒绝（T6） |
| Antigravity | App：`~/.gemini/antigravity/mcp_config.json`；CLI：`agy mcp add` | 📄 | 注册脚本对 JSON 合并有 Mock 测试；未在 Antigravity 中实际调用 |

## 3. Worker 兼容性（被 AgentBridge 以 Headless 方式启动）

| 能力 | Codex（`codex exec`） | Kiro（`kiro-cli chat --v3 --no-interactive`） | Antigravity（`agy` stream-json） |
| --- | --- | --- | --- |
| Windows 原生运行 | ✅ | ✅ 启动与结构化输出（未登录状态） | ✅ |
| 认证复用 | ✅ 复用桌面版 ChatGPT 登录；`codex login status` 无额度检测 | ⏳ 需要 `kiro-cli login`；`kiro-cli whoami` 无额度检测 ✅ | ✅ 未单独登录即可运行，复用 Antigravity 账户；无已知的无额度登录检测命令 |
| 非交互执行（stdin 传提示词） | ✅ | ⏳ | ✅ |
| 结构化输出解析 | ✅ | 部分 ✅：`runError` 真实样本；成功路径 ⏳ | ✅ `init` / `step_update`（agent_response、tool、user_input、error_message）/ `result`，含 `denied_actions` |
| Session ID | ✅ `thread_id` | ⏳ | ✅ `conversation_id` |
| 真实代码修改 + worktree 隔离 + Diff | ✅（T1、T5） | ⏳ | ✅（T4、T5） |
| 会话恢复 | ✅ `codex exec resume <id>`（T2，`test_real_write_then_resume[codex]`） | ⏳ `--resume-id` | ✅ `--conversation <id>`（`test_real_write_then_resume[antigravity]`） |
| 取消（进程树） | ✅ 运行中 8 个进程全部终止（T3） | ⏳（通用机制，Mock 已测） | ✅ `test_real_cancel_kills_process_tree[antigravity]` |
| 与其他 Worker 并行 | ✅ 与 Antigravity 同时运行（T5，`test_real_parallel_write_isolation`） | ⏳ | ✅ |
| 超时 | 通用机制，Mock 已测 | 同左 | 同左 |
| 运行中追加指令 | ❌ exec 模式不支持 | ❌ headless 不支持（ACP 可，Phase 2） | 📄 多回合 stdin 可（Phase 2） |
| 错误分类 | ✅ `quota_exceeded`、`config_error`、`not_installed` | ✅ 未登录 → `auth_required`（真实样本） | ✅ 额度耗尽 → `quota_exceeded`；无输出且有被拒操作 → `permission_denied`（真实样本） |
| 防递归 | ✅ 运行前在 Worker 目录执行 `codex mcp list --json`，发现 AgentBridge 即追加 `-c mcp_servers.<name>.enabled=false` | 通用防护（Job Object + 环境变量） | 通用防护 |
| 额外 API 费用 | 无：使用 ChatGPT 订阅额度 | 无：使用 Kiro 账户（未设置 `KIRO_API_KEY`） | 无：使用 Google 账户额度 |

### 权限档位与实际约束（Worker）

| 档位 | Codex | Kiro | Antigravity |
| --- | --- | --- | --- |
| `read_only` | ✅ `sandbox_mode=read-only` | 📄 `--trust-tools=read,grep,glob`（3.8.1 帮助示例使用 `fs_read,fs_write`，登录后需确认名称） | ✅ `--mode plan` |
| `workspace_write` | ✅ `sandbox_mode=workspace-write`：写入限制在 worktree；命令在沙箱内运行 | 📄 加 `write`。内置文件工具不在 Kiro 沙箱内，被信任的写工具可写 worktree 以外的路径，只能靠提示词 + 事后 Diff 审计 | ✅ `--mode accept-edits`：文件编辑自动批准；**Shell 命令被自动拒绝**（见下） |
| `restricted_exec` | 同 workspace-write | 📄 加 `shell` + `--sandbox`；Windows 沙箱需要一次管理员 `/sandbox setup` | 📄 `--mode auto --sandbox`（未真实验证） |

### 本机发现的环境限制与对应处理

| 发现 | 处理 |
| --- | --- |
| **agy 被拒命令后静默结束**：`workspace_write`（accept-edits）下 Worker 先调用 `run_command` 列目录，被 headless 自动拒绝后回合直接结束，`result.status` 仍为 `SUCCESS`、`response` 为空、无任何修改，`result.denied_actions` 列出被拒操作 | Adapter 修正：(1) 解析 `denied_actions` 与 `state: "ERROR"` 的工具步骤，输出 `agent.permission_required`；(2) 有被拒操作且无任何输出时判为 `failed / permission_denied`，不再误报成功；(3) `read_only` / `workspace_write` 时在提示词末尾说明无 Shell、改用文件工具（用户为该档位配置了自定义参数时不添加）。修正后 `retry_task` 成功（T4） |
| **Codex Windows 沙箱看不到用户安装的 Python**：Worker 运行 `python` 失败，也无法读取 `~/.config/git/ignore` | Codex 会如实报告测试未运行。需要测试结果时由 Supervisor 在 worktree 中自行运行（AGENTS.md 已要求） |
| agy 1.5.22 同时使用 `--disable-slash-commands` 与 `--mode` 时警告 `--mode` 不生效 | 去掉 `--disable-slash-commands`；AgentBridge 生成的提示词总以 `#` 开头 |
| 在 CLI 安装之前启动的 MCP Client 看不到新 PATH | 未显式配置路径时回退到官方安装位置（`%LOCALAPPDATA%\Kiro-Cli\kiro-cli.exe`、`%LOCALAPPDATA%\agy\bin\agy.exe`、Codex 桌面版 bin 目录） |
| Codex 只为可信项目加载项目级 `.codex/config.toml` | 文档说明；本仓库已通过 `codex exec --trust` 信任（`~/.codex/config.toml` 只新增 `[projects.'d:\windows-native-multi-agent-mcp-bridge'] trust_level = "trusted"`，修改前已备份） |

## 4. 真实联调记录

演示仓库：`D:\AgentBridge-E2E\演示 项目`（路径含中文与空格），`main` 分支，基线提交 `30c434d`。T1–T5 中 Kiro IDE（本会话）是 Supervisor，通过 MCP 调用工具；每个任务完成后，Supervisor 都在 worktree 中自行运行了 `python -m unittest`，并确认主仓库仍在 `main` 且没有修改。

| # | 场景 | 结果 |
| --- | --- | --- |
| T1 | Kiro → Codex：`workspace_write`，为 `calc/basic.py` 增加 `subtract()` 并补单测 | ✅ `succeeded`，89 秒。Bridge 计算的修改：`calc/basic.py`、`tests/test_basic.py`，无越界；`get_task_diff(full)` 返回正确 Diff。Codex 自述无法运行测试；Supervisor 运行：2 个测试通过 |
| T2 | Kiro → Codex：`resume_task` 追加评审意见 | ✅ `succeeded`，46 秒。`session_id` 与 T1 相同（`codex exec resume <id>`）；Codex 正确回答上一回合新增的函数名；修改在同一 worktree，测试通过 |
| T3 | Kiro → Codex：长任务运行约 40 秒后 `cancel_task` | ✅ `cancelled`。取消前 Worker 进程树 8 个进程（codex.exe、node_repl×2、codex-code-mode-host、conhost×4），取消后 0 个存活 |
| T4 | Kiro → Antigravity：`workspace_write`，新建 `calc/advanced.py` 的 `multiply()` 与单测 | 首次：进程 `SUCCESS` 但无修改（被拒命令后静默结束，见 §3）。Adapter 修正后 `retry_task`：✅ `succeeded`，37 秒，新增 2 个文件，无越界，测试通过 |
| T5 | Kiro 用 `dispatch_batch` 并行调度 Codex（`divide()`）与 Antigravity（`power()`） | ✅ 两个 Worker 进程于 06:23:38 同时启动；Codex 105 秒、Antigravity 40 秒，均 `succeeded`；两个 worktree 互不包含对方文件；各自测试通过 |
| T6 | Codex 作为 Supervisor（`codex exec`，加载本仓库项目级注册；测试仅用 `-c` 覆盖 `--data-dir` 为临时目录，并对本次运行批准 agent-bridge 工具）→ Antigravity | ✅ Codex 调用 `list_agents`、`dispatch_batch`、`wait_tasks`、`get_task_diff` 成功；`dispatch_task(agent="codex")` 返回 `[self_dispatch_forbidden]`。测试再从 Bridge 数据库独立核实：任务 `succeeded`、只修改 `from_antigravity.txt`、内容正确、主仓库无修改 |
| T7 | Codex 作为 Supervisor → **Kiro** + Antigravity | ⏳ 等待 `kiro-cli login` |
| T8 | 任何 Kiro Worker 场景 | ⏳ 等待 `kiro-cli login` |
| T9 | `cleanup_workspace` | ✅ 无修改的 worktree 与分支被删除；含 Codex 真实修改的 worktree 被拒绝 `[workspace_dirty]` |

## 5. 不使用的方式（遵守核心约束）

- 不使用 GUI 自动化、Computer Use、截图或模拟键鼠；不解析 TUI 画面。
- 不使用 Antigravity 内部的 `language_server.exe agentapi`。
- 不读取、复制任何 Agent 的凭证文件；不设置 API Key 环境变量。
- 不默认使用 `--dangerously-*`、`--yolo`、`--trust-all-tools`、`danger-full-access`、`always-proceed`（配置中出现会被拒绝）。
