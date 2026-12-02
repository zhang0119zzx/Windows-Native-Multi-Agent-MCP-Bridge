# 测试报告

最近运行：2026-12-02　环境：Windows 10 21H2（19044）、Python 3.12.3、Git 2.54.0、pytest 9.2、MCP Python SDK 2.3.0
Agent 版本：codex-cli 0.171.0-alpha.13.2、kiro-cli 3.8.1、agy 1.5.22

Mock 测试与真实 Agent 测试分开统计。Mock 测试只证明 Bridge 自身逻辑（调度、隔离、进程管理、协议），**不能**作为任何 Agent 可用的证据。

## 1. Mock 测试（`uv run pytest`）

结果：**82 passed**（另 6 个 `real_agent` 测试默认不运行），约 32 秒。

| 文件 | 内容 | 用到的真实组件 |
| --- | --- | --- |
| `tests/unit/test_config_lifecycle_security.py` | 默认配置、任意 Agent 集合、非法配置拒绝（含 `[bridge].supervisor`）、状态机、脱敏、危险参数、allowed_paths 校验与审计 | — |
| `tests/unit/test_windows_process.py` | 可执行文件解析（exe 优先于 cmd、忽略 ps1/无扩展名、glob）、cmd 元字符拒绝、`.cmd` 入口无注入、UTF-8 与中文/空格路径、Job Object 终止孙进程、关闭 Job 句柄（模拟 Bridge 崩溃）杀死进程树、子进程命名 Job 检测 | 真实进程、真实 Job Object |
| `tests/unit/test_storage_worktree.py` | SQLite 往返与 CAS 状态转换、事件分页、实例表；worktree 创建 / 修改 / 未跟踪 / 删除检测 / diff / 脏工作区保护 / 清理；仓库与 ref 校验 | 真实 git、中文与空格路径 |
| `tests/unit/test_adapters.py` | 各 Adapter 的命令构建与输出解析，以及 Registry 加载外部 Adapter。解析测试使用的**真实输出样本**：Codex 额度耗尽；Kiro 未登录 `runError`；Antigravity 额度耗尽（含 stderr `AGY_ERROR`）、成功回合、被拒命令后静默结束。另有文档样本（Codex 成功事件形态、Antigravity 文档流、Kiro runError 容错）。还覆盖官方安装位置回退、Antigravity 无 Shell 提示词 | 样本文件见 `tests/fixtures/`，文件名中 `real` 表示本机真实输出、`docs` 表示文档样本 |
| `tests/integration/test_scheduler.py` | 派发、并行、排队、超时、取消、失败分类、CLI 缺失、自派发与递归拦截（含去掉环境变量后仅靠 Job Object 识别）、共享只读模式、参数校验、批量、wait、resume、retry、cleanup、脱敏、大量输出、关闭与重启恢复、排队上限 | 真实 TaskManager、进程、git；Worker 为假 CLI |
| `tests/integration/test_mcp_stdio.py` | 以子进程启动 MCP Server，用官方 MCP Client 走 STDIO 调用全部 15 个工具；Worker 大量输出不破坏协议；Client 退出后 Worker 与孙进程均被终止、重启后无未知状态 | 真实 MCP STDIO |

## 2. 真实 Agent 测试

### 2.1 pytest（`uv run pytest -m real_agent`，可重复执行）

| 测试 | Codex | Antigravity | Kiro |
| --- | --- | --- | --- |
| `test_real_health` | ✅ PASSED | ✅ PASSED | 未运行（`kiro-cli` 未登录，健康检查报告 `auth_required`） |
| `test_real_read_only_answer`（返回指定 token、提取 session_id、无文件修改） | ✅ PASSED | ✅ PASSED | 未运行 |
| `test_real_write_then_resume`（worktree 中创建文件 → resume 同会话追加一行） | ✅ PASSED | ✅ PASSED | 未运行 |
| `test_real_cancel_kills_process_tree`（运行中取消，进程不存在） | ✅ PASSED | ✅ PASSED | 未运行 |
| `test_real_parallel_write_isolation`（两个 Agent 同时修改，运行时间重叠、worktree 互不可见、Diff 正确、主仓库无修改） | ✅ PASSED（codex + antigravity） | 同左 | 未运行 |
| `test_real_codex_supervisor`（Codex 作为 Supervisor 通过 MCP 派发，结果从 Bridge 数据库独立核实） | ✅ PASSED（Worker：antigravity） | — | Worker 为 kiro 的组合未运行 |

命令：

```powershell
$env:AGENT_BRIDGE_REAL_AGENTS = "codex"                 # 4 passed
$env:AGENT_BRIDGE_REAL_AGENTS = "antigravity,codex"     # -k "antigravity or parallel": 5 passed
$env:AGENT_BRIDGE_REAL_CODEX_SUPERVISOR_WORKERS = "antigravity"   # 1 passed
$env:AGENT_BRIDGE_REAL_CONFIG = "$env:LOCALAPPDATA\AgentBridge\agents.toml"
uv run pytest -m real_agent -v
```

### 2.2 Kiro IDE 作为 Supervisor 的手动联调（通过 MCP 工具调用）

详见 [agent-compatibility.md §4](agent-compatibility.md)：

| # | 场景 | 结果 |
| --- | --- | --- |
| T1 | Kiro → Codex 真实代码修改 + Diff 回传 | ✅ |
| T2 | Kiro → Codex Session Resume | ✅ |
| T3 | Kiro → Codex 运行中取消（8 个进程全部终止） | ✅ |
| T4 | Kiro → Antigravity 真实代码修改 | 首次发现 Adapter 缺陷（被拒命令后误报成功），修正后 `retry_task` ✅ |
| T5 | Kiro 并行调度 Codex + Antigravity | ✅ |
| T6 | Codex 作为 Supervisor → Antigravity | ✅（同 2.1 最后一项） |
| T9 | `cleanup_workspace`（干净 worktree 删除；含修改的 worktree 被拒绝） | ✅ |

### 2.3 联调中发现并修复的问题

| 问题 | 发现方式 | 修复与回归测试 |
| --- | --- | --- |
| Antigravity 在 headless 中被拒命令后以 `SUCCESS` 结束、无修改，Bridge 误报 `succeeded` | T4 | 解析 `denied_actions`；无输出时判为 `permission_denied`；提示词说明无 Shell。回归：`test_antigravity_real_denied_command_is_not_success`（真实样本）、`test_antigravity_prompt_note_about_shell` |
| `--disable-slash-commands` 使 agy 的 `--mode` 失效 | agy 真实 stderr 警告 | 去掉该参数 |
| agy `error_message` 步骤被报告为未知事件 | 真实额度错误输出 | 识别该步骤类型；解析 stderr `AGY_ERROR:`。回归：`test_antigravity_real_quota_sample_is_classified` |
| CLI 安装后，已启动的 MCP Client 不在 PATH 中找到它 | Kiro IDE 中的健康检查 | 回退到官方安装位置。回归：`test_fallback_executable_used_only_when_not_configured` |
| Codex 防递归检查在 Bridge 目录而非 Worker 目录运行 `codex mcp list` | 代码审查（项目级配置场景） | 改为在 Worker 目录运行 |

## 3. 尚无测试依据的需求

| 需求 | 原因 / 下一步 |
| --- | --- |
| Kiro 作为 Worker（执行、结构化输出成功路径、resume、取消、权限名称） | 需要用户运行 `kiro-cli login` |
| Codex 作为 Supervisor 调度 Kiro + Antigravity | 同上；登录后运行 `AGENT_BRIDGE_REAL_CODEX_SUPERVISOR_WORKERS=kiro,antigravity` |
| Antigravity 作为 Supervisor | 未注册（本轮只授权注册 Kiro 与 Codex） |
| `restricted_exec` 档位的真实行为（Codex 沙箱命令、Kiro `--sandbox`、agy `--mode auto --sandbox`） | 未测试；Kiro Windows 沙箱需要管理员 `/sandbox setup` |
| 真实 Agent 的超时 | 通用机制只有 Mock 测试（取消使用同一终止路径，已真实验证） |
