# Agent 兼容性矩阵与 Phase 0 技术验证报告

验证日期：2026-12-02　验证机器：Windows 10 Pro 21H2（10.0.19044）x64，PowerShell 7.5.3，Python 3.12.3，Git 2.54.0

图例：✅ 已在本机用真实 CLI 验证　📄 仅依据官方文档实现（未在本机验证）　❌ 不支持 / 阻塞　⏳ 待验证

## 1. 本机安装状态

| Agent | 本机发现 | 结论 |
| --- | --- | --- |
| Codex | PATH 上 `%APPDATA%\npm\codex.cmd` = codex-cli **0.46.0**；Codex 桌面版内置 `%LOCALAPPDATA%\OpenAI\Codex\bin\<hash>\codex.exe` = codex-cli **0.171.0-alpha.13.2** | npm 版无法读取当前 `~/.codex/config.toml`（`model_reasoning_effort = "ultra"` 不被识别）→ AgentBridge 健康检查报告 `config_error`。桌面版内置 CLI 可用且已登录。配置中用 glob `%LOCALAPPDATA%\OpenAI\Codex\bin\*\codex.exe` 自动选最新版本 |
| Kiro | 只有 Kiro IDE 1.6.8（`D:\Kiro\bin\kiro.cmd`），**没有 `kiro-cli`** | ❌ 阻塞：需要安装 Kiro CLI（`irm 'https://cli.kiro.dev/install.ps1' \| iex`）并 `kiro-cli login`。官方文档写明 CLI 的 Windows 要求为 **Windows 11**，本机为 Windows 10，需实测 |
| Antigravity | Antigravity App 与 Antigravity IDE 已安装，**没有 `agy`**。`~/.gemini/antigravity/bin/agentapi.bat` 调用的是内部 `language_server.exe agentapi`，不是官方 Headless CLI，不使用 | ❌ 阻塞：需要安装 Antigravity CLI（`irm https://antigravity.google/cli/install.ps1 \| iex`，安装到 `%LOCALAPPDATA%\agy\bin`）并先交互登录一次 |

## 2. 能力矩阵

| 能力 | Codex（codex exec） | Kiro（kiro-cli chat --v3） | Antigravity（agy） |
| --- | --- | --- | --- |
| Windows 原生 CLI | ✅ `codex.exe`（原生 exe） | 📄 官方支持 Windows 11 PowerShell；Win10 ⏳ | 📄 官方 PowerShell 安装器 |
| 非交互执行 | ✅ `codex exec ... -`（stdin 传提示词） | 📄 `--no-interactive`，无位置参数时读取 stdin | 📄 `--input-format stream-json`，stdin 一行 JSON 用户消息，关闭 stdin 后本回合结束即退出 |
| 结构化输出 | ✅ `--json` JSONL：`thread.started` / `turn.started` / `item.*` / `turn.completed` / `turn.failed` / `error` | 📄 `--output-format stream-json`；仅 `runError` 结构有文档，其余事件容错解析 | 📄 `--output-format stream-json`：`init` / `step_update` / `result` |
| 工作目录 | ✅ `-C <dir>` + 进程 cwd；含空格与中文路径实测通过 | 📄 进程 cwd | 📄 进程 cwd（`init.cwd` 回显） |
| 认证复用 | ✅ 复用桌面版 ChatGPT 登录；`codex login status` 无额度消耗 | 📄 复用 `kiro-cli login` 存储的登录；`kiro-cli whoami` 检测 | 📄 复用交互式登录缓存；无已知的无额度检测命令（健康检查报告"未知"） |
| Session ID | ✅ `thread.started.thread_id` | 📄 事件中的 `sessionId` | 📄 `conversation_id` |
| 会话恢复 | ⏳ `codex exec resume <id> --json -`（参数已用真实 CLI 校验可解析，成功路径待额度恢复） | 📄 `--resume-id <id>` | 📄 `--conversation <id>` |
| 运行中追加指令 | ❌ exec 模式不支持（`codex queue` 需要守护进程，不在 MVP） | ❌ headless 不支持；ACP 支持（Phase 2） | 📄 多回合 stdin 流可支持（Phase 2） |
| 取消 | ✅ Job Object 终止整个进程树；运行中的真实 codex.exe 已被取消（`test_real_cancel_kills_process_tree[codex]`） | 同左（通用机制） | 同左（通用机制） |
| 超时 | ✅ Bridge 侧计时 + 终止进程树 | 同左 | 同左；另有 `--print-timeout` |
| 只读权限 | ✅ `-c sandbox_mode=read-only -c approval_policy=never`（真实 CLI 接受该参数） | 📄 `--trust-tools=read,grep,glob`，未信任工具在 headless 中被拒绝 | 📄 `--mode plan` |
| 工作区写权限 | 📄 `sandbox_mode=workspace-write`（Codex Windows 沙箱） | 📄 加 `write`；**不限路径**，仅提示词 + 事后审计 | 📄 `--mode accept-edits` |
| 受限执行 | 📄 同 workspace-write（沙箱内执行命令，默认无网络） | 📄 加 `shell` + `--sandbox`（沙箱无法启动时直接失败） | 📄 `--mode auto --sandbox` |
| 防递归 | ✅ `codex mcp list --json` 检测，`-c mcp_servers.<name>.enabled=false` 禁用（实测：对未注册名称设置会报错 `invalid transport`，因此必须先检测） | 依赖 Bridge 通用防护（Job Object + 环境变量） | 依赖 Bridge 通用防护 |
| 错误分类 | ✅ 额度耗尽实测 → `quota_exceeded`；配置不兼容实测 → `config_error`；CLI 缺失实测 → `not_installed` | 📄 `runError.errorType`（如 `ThrottlingException`）→ `quota_exceeded` | 📄 `result.status`：SUCCESS / ERROR / CANCELED / INTERRUPTED / WAITING |
| 额外 API 费用 | 不产生：使用用户自己的 ChatGPT 订阅额度 | 不产生：使用 Kiro 账户额度（不设置 `KIRO_API_KEY`） | 不产生：使用 Google 账户额度 |
| 作为 Supervisor（MCP Client） | 📄 `codex mcp add` | ✅ Kiro IDE 支持 MCP（`.kiro/settings/mcp.json`）；注册脚本已测试 JSON 合并 | 📄 `~/.gemini/antigravity/mcp_config.json` |

## 3. 真实 CLI 证据

### 3.1 Codex JSONL（真实输出，保存在 `tests/fixtures/codex_real_quota_exhausted.jsonl`）

```text
{"type":"thread.started","thread_id":"01a235f1-735f-7d83-a184-c37ac702a8f9"}
{"type":"turn.started"}
{"type":"error","message":"You’ve hit your usage limit. ... try again at 5:35 AM."}
{"type":"turn.failed","error":{"message":"You’ve hit your usage limit. ..."}}
exit code 1
```

### 3.2 Codex 通过完整 AgentBridge 管道（MCP STDIO → Scheduler → Worktree → codex.exe）

Supervisor=kiro，派发 `read_only` 任务到 codex：

- `dispatch_task` 立即返回 `queued`，worktree 位于数据目录，分支 `agent/<task_id>`。
- `wait_tasks` → `failed`，`failure_kind = quota_exceeded`，耗时 11 秒。
- `session_id` 已提取（`01a235f6-...`），事件序列：`task.created, task.started, agent.session, agent.error, task.failed`。
- 错误文本 UTF-8 正确（数据库中为 U+2019）。
- 同一会话中 `dispatch_task(agent="kiro")` 被拒绝：`[self_dispatch_forbidden]`。

### 3.3 Codex 参数行为

- `codex exec resume --help`（0.171）：resume 不接受 `-s` / `-C`，但接受 `-c`、`--json`、`-m`，因此 Adapter 统一用 `-c sandbox_mode=...`，恢复时以进程 cwd 指定工作区。
- `codex mcp list -c mcp_servers.agent-bridge.enabled=false` 在未注册时报错 `invalid transport in mcp_servers.agent-bridge`。

## 4. 阻塞项与替代方案

| 阻塞 | 影响 | 处理 |
| --- | --- | --- |
| Codex 额度耗尽（至 05:35 恢复） | Codex 成功路径、写文件、resume 未验证（真实取消已验证） | 额度恢复后执行 `pytest -m real_agent`（AGENT_BRIDGE_REAL_AGENTS=codex） |
| kiro-cli 未安装；官方要求 Win11 | Kiro 作为 Worker 未验证 | 需用户授权安装并登录；若 Win10 不可用，替代：Kiro 仅作为 Supervisor（Kiro IDE 已支持 MCP），Worker 用 Codex/Antigravity |
| agy 未安装 | Antigravity 作为 Worker 未验证 | 需用户授权安装并登录一次 |
| Kiro stream-json 事件结构文档不完整 | 解析可能遗漏字段 | 容错解析 + 未知事件类型写入 `warnings`，首次真实运行后据样本补全 |
| Headless 模式不支持运行中追加指令 | `send_message` 仅能在任务结束后通过 resume 投递 | Phase 2：Kiro ACP / agy 多回合 stdin |

## 5. 不使用的方式（遵守核心约束）

- 不使用 GUI 自动化、Computer Use、截图或模拟键鼠。
- 不解析 TUI 画面；不使用 Antigravity 内部 `language_server.exe agentapi`。
- 不读取、复制任何 Agent 的凭证文件；不设置 API Key 环境变量。
- 不默认使用 `--dangerously-*`、`--yolo`、`--trust-all-tools`、`danger-full-access`（配置中出现会被拒绝）。
