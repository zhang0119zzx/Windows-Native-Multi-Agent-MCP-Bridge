# 测试报告

## v0.2.0 最终验收（冻结前的检查与修正）

运行：2026-12-02。Mock 测试 **172 passed**。

### 修正

| 项 | 检查结果 | 修正与测试 |
| --- | --- | --- |
| retry / resume / send_message 的权限 | 未发现绕过：retry 经 `_new_task`，resume/send_message 经 `_guard_dispatch` 与 `_validate_agent_args`，都按当前配置检查 | 新增 `test_reexecution_guards.py`：Worker 被移出项目、Agent 被禁用、Antigravity 开关关闭后，retry / resume / send_message / dispatch_batch 都被拒绝。独立审查发现 resume 未检查 `allowed_repository_roots`，已补上并测试 |
| Antigravity `allow_unsandboxed_exec` 门控 | 手动 `permission_args.restricted_exec` 会跳过开关 | 门控对所有档位生效：restricted_exec 一律检查；任何档位的 `permission_args` / `extra_args` 中的命令允许规则（JSON 解码后检查，`\u` 转义同样识别）、`always-proceed`、无法读取/解析或相对路径的 `--settings` 都被拒绝；agy 自己的设置文件含命令规则时也拒绝。`describe_enforcement` 与实际行为一致，任务派发时记录约束。`test_antigravity_gate.py`（17 项） |
| Antigravity App/IDE 用户级注册 | 原先没有 | `--project-from-repository`（按 git 根目录精确匹配项目，嵌套仓库与 `.git` 文件被拒绝）；脚本 `-ByRepository`、写入链接目标、只跟随符号链接；Manager 需勾选确认；旧位置残留条目提示 |
| 快捷方式 | | 绝对路径 + 固定 `-Config`；从 `C:\Windows` 启动验证，Manager 显示真实配置路径 |

### 真实测试（最终代码）

| 测试 | 结果 | 证据 |
| --- | --- | --- |
| `test_real_agents.py`：Codex、Kiro、Antigravity 全部 16 项（health、read_only、write + resume、cancel、restricted_exec、并行隔离） | ✅ 16 passed（门控最后一轮修改之前的代码） | `D:\AgentBridge-E2E\logs\regression-v0.2.0-final.log` |
| 门控最后一轮修改之后重跑：Antigravity 全部 5 项；Kiro + Antigravity restricted_exec；三个 Manager 真实测试 | ✅ 5 passed；5 passed（Codex 的 Adapter 与这轮修改无关，未重跑） | `regression-v0.2.0-final-antigravity.log`、`regression-v0.2.0-final-rerun.log` |
| Antigravity CLI 作为 Supervisor：Manager 注册后，真实 agy 会话调用 `list_agents → dispatch_task(codex) → dispatch_task(kiro) → wait_tasks → get_task_result` | ✅ 回答 `PROJECT=project WORKERS=kiro CODEX=worker_not_allowed KIRO=succeeded`；数据库中只有 kiro 任务，摘要 `AB_SUPERVISOR_OK` | `D:\AgentBridge-E2E\manager-e2e\agy-supervisor-*\evidence.json` |
| 用户级注册（真实 `~/.gemini/config/mcp_config.json`，经 Manager 勾选确认写入；项目中没有项目级文件）+ 真实 agy 会话 | ✅ `MODE=from_repository PROJECTS=ide-verify CODEX=worker_not_allowed STRANGER=project_not_configured`；链接未被替换；有备份 | `D:\AgentBridge-E2E\logs\agy-user-level-check.json` |
| 用户级注册命令的真实 MCP 启动（临时文件，免额度） | ✅ | `D:\AgentBridge-E2E\manager-e2e\user-level-*\evidence.json` |
| Manager → 注册 → Antigravity restricted_exec 关闭/开启/关闭 | ✅ | `D:\AgentBridge-E2E\manager-e2e\evidence-*.json` |
| Manager 操作真实 `agents.toml`：禁用并重新启用 antigravity、以相同值保存默认权限 | ✅ 中间状态确实写入真实文件；最终文件与操作前**逐字节相同**，注释保留，每次写入前有备份；`allow_unsandboxed_exec` 仍未设置（默认关闭） | `D:\AgentBridge-E2E\logs\agents.toml.before-v0.2.0-final` |
| 演示 worktree：先保存记录、Outcome、完整 Diff 与测试结果，再清理 | ✅ 4 个（均为本次测试/演示任务），测试 4/4、1/1、1/1、1/1 通过 | [evidence/manager-demo-worktrees-2026-12-02.md](evidence/manager-demo-worktrees-2026-12-02.md) |
| Antigravity IDE 图形界面 | ⏳ 未验证：需要用户手动发送测试指令（manager.md §2） | |

观察：agy 1.5.22 在同一工作区同时存在项目级与用户级 `agent-bridge` 时使用用户级那一项（两者对该项目的约束相同）。

独立审查（semantic_reviewer）结论 NEEDS_CHANGES，12 项发现已全部处理：嵌套仓库绕过、JSON 转义、agy 设置文件、相对 settings 路径、resume 仓库范围、旧位置残留、硬链接、`list_agents` 显示、快捷方式相对路径、示例脚本说明已修正；用户级卸载使用确认对话框（不要求勾选），agy Worker 读取用户级文件的影响已在界面说明。

## v0.2.0（AgentBridge Manager、项目约束、Antigravity 无沙箱执行开关）

运行：2026-12-02　环境同下（Windows 10 Pro 21H2 19044.3086，Python 3.12.3，pwsh 7.5.3 与 Windows PowerShell 5.1）

### Mock 测试（`uv run pytest`）：148 passed

| 文件 | 内容 | 真实组件 |
| --- | --- | --- |
| `tests/unit/test_manager_config.py`（22） | `[projects]` / `[manager]` 校验（Supervisor 不能是 Worker、重复、非法档位、端口）；未配置的 Agent 不导致加载失败；配置摘要；ConfigStore 保留注释、备份、原子写入、校验失败不写文件、CRLF、`[agents]` 缺失时补默认、从示例创建、恢复备份；Agent 增改删；未接入 Adapter 被拒绝；被项目引用的 Agent 不能删除；无沙箱开关需要确认，**写入后新建的 Adapter 实际生成 `--settings` 参数，关闭后恢复 `capability_not_supported`**；Codex / Kiro 参数不受影响；Settings 保存与恢复默认；项目角色规则 | 真实文件 |
| `tests/integration/test_project_scope.py`（6） | `--project`：Worker 白名单、项目默认权限、显式权限优先、retry 受约束、`list_agents` / `health_check` 报告项目；`supervisor_mismatch`、`project_not_configured` 拒绝全部派发；无 `--project` 时行为不变；实例登记 `project/config_path/config_digest`；v2 数据库迁移 | 真实调度器、进程、git |
| `tests/integration/test_manager_web.py`（24） | 外来 Host → 400；缺少 Token、错误 Origin、其他端口、无 Origin/Referer → 403；Referer 兜底；CSP 等安全头；GET 无副作用；非法 ID 与路径穿越 → 404；重定向不指向外部地址；Agent 全流程；健康检查真实探测；无沙箱开关需要确认并对新 Registry 生效；旧配置实例被标记；Settings 保存/校验失败/恢复默认/备份/恢复；配置无效时仍可恢复；项目添加、角色、Prompt、删除；**任务标题、提示词、Diff 中的 `<script>` 被转义**；**跨实例取消终止进程树且所有者不覆盖状态**；**有未提交修改时拒绝清理、分支有未合并提交时拒绝删分支**；**Manager 不恢复也不删除其他实例的任务** | 真实 SQLite、git、Worker 进程（假 CLI）、Job Object |
| `tests/integration/test_manager_registration.py`（4） | 真实 `register-mcp.ps1`：Kiro / Codex / Antigravity 三种格式注册 → Python 读回 `--project` → 其他 Server 原样保留（单元素数组、日期字符串、中文）→ 有备份、无临时文件 → 不一致检测 → 更新 → 卸载只删自己；非法值不会传给 PowerShell。**另用 Windows PowerShell 5.1 运行同一组测试，全部通过** | 真实 PowerShell 与文件 |

原有 92 个测试全部通过（未修改）。

### 真实测试

| 测试 | 结果 | 证据 |
| --- | --- | --- |
| `tests/e2e/test_real_manager.py`：独立 Git 仓库（路径含中文和空格）；Manager 添加项目（Supervisor kiro、Worker antigravity、默认 restricted_exec）→ 注册 MCP（真实脚本）→ `kiro-cli mcp list` 在项目目录中看到 agent-bridge → 用注册文件中的命令启动真实 MCP STDIO Server | ✅ 1 passed（42 s） | `D:\AgentBridge-E2E\manager-e2e\evidence-20261202-091540.json` |
| 　开关关闭：派发 Antigravity → `capability_not_supported`；派发 codex → `worker_not_allowed`；派发 kiro → `self_dispatch_forbidden` | ✅ | 同上 |
| 　Manager 中不勾选确认就开启 → 被拒绝；勾选后开启 → 新 Server 的 `health_check.config_digest` 等于新文件摘要，`restricted_exec` 出现在可用档位 | ✅ | 同上 |
| 　真实 agy 运行 `python -m unittest -v test_calc` → `succeeded`，工具输出 `Ran 1 test … OK`；`enforcement.os` 明确写"NONE … WITHOUT OS isolation" | ✅ `task_20261202141543_96d76c6d` | 同上 |
| 　真实 agy 运行 `whoami` → agy 拒绝（"permission check failed for unsandboxed whoami"）→ 任务 `failed / permission_denied` | ✅ `task_20261202141605_ffa887f9` | 同上 |
| 　Manager 中关闭 → 新 Server 再次 `capability_not_supported`；Manager 卸载注册 → 文件中不再有 agent-bridge | ✅ | 同上 |
| Codex 注册：Manager 为已信任的独立项目 `独立项目 todo` 更新注册 → `codex mcp list --json` 显示带 `--project todo` 的新参数；用该命令启动真实 MCP Server：`list_agents` 返回项目约束，派发给 codex 自己被拒绝。验证后用备份恢复了原配置 | ✅ | 本节记录 |
| 关闭 Manager 不影响 MCP Server：Antigravity 任务 `task_20261202141756_fe62fc8f` 运行中强制结束 Manager 进程 → Kiro IDE 的 MCP Server（PID 32012）仍存活，任务继续运行并 `succeeded`；Supervisor 在 worktree 中自行运行 `python -m unittest` 4/4 通过 | ✅ | 本节记录 |
| Manager 安全清理（真实数据目录）：有未提交修改的 worktree 被拒绝；已合并的只读任务 worktree 与分支被删除 | ✅ | 本节记录 |
| 原有核心回归 `test_real_agents.py`（v0.2.0 代码，Kiro + Antigravity，含 restricted_exec 与并行隔离） | ✅ 11 passed（4 min 36 s） | `D:\AgentBridge-E2E\logs\regression-v0.2.0-kiro-antigravity.log` |
| Codex Worker 回归 `test_real_agents.py`（v0.2.0 代码，额度在 10:35 恢复后运行）：health、read_only、write + resume、cancel、restricted_exec | ✅ 5 passed，1 skipped（并行测试需要两个 Agent；Codex 并行已由早先的 Codex + Antigravity / Kiro 运行覆盖） | `D:\AgentBridge-E2E\logs\codex-regression-v0.2.0.log` |

### 未验证 / 限制

- Antigravity IDE 图形界面中的调用：需要用户按 manager.md §2 手动验证（agy CLI 已用同一份注册真实验证）。
- 运行中的 MCP Server 不热加载配置；Manager 只能提示需要重启。
- 截图：`docs/screenshots/`（demo 配置副本 + 真实数据目录，Edge headless，`scripts\capture-manager-screenshots.ps1`）。

---

## v0.1.0

最近运行：2026-12-02　环境：Windows 10 21H2（19044）、Python 3.12.3、Node 24.15、Git 2.54.0、pytest 9.2、MCP Python SDK 2.3.0
Agent 版本：Codex CLI 0.171.0-alpha.13.2、kiro-cli 3.8.1、agy 1.5.22、Kiro IDE 1.6.8

Mock 测试与真实 Agent 测试分开统计。Mock 测试只证明 AgentBridge 自身的逻辑，**不能**作为任何 Agent 可用的证据。

## 1. Mock 测试（`uv run pytest`）

结果：**92 passed**（另有 `real_agent` 测试默认不运行），约 36 秒。

| 文件 | 内容 | 真实组件 |
| --- | --- | --- |
| `tests/unit/test_config_lifecycle_security.py` | 配置、状态机、脱敏、危险参数、allowed_paths | — |
| `tests/unit/test_windows_process.py` | 可执行文件解析、cmd 注入防护、UTF-8 与中文路径、Job Object 进程树终止、模拟 Bridge 崩溃 | 真实进程、Job Object |
| `tests/unit/test_storage_worktree.py` | SQLite 状态转换与分页；worktree、diff、清理 | 真实 git |
| `tests/unit/test_adapters.py` | 三个 Adapter 的命令构建与输出解析。真实样本（文件名含 `real`）：Codex 额度耗尽；Kiro 未登录、成功回合、工具调用、策略拒绝；Antigravity 额度耗尽、成功回合、被拒命令后的虚假成功。另覆盖：Kiro 生成的权限配置、防止仓库覆盖该配置、Antigravity restricted_exec 白名单（允许/拒绝的命令行）与 Windows 10 默认拒绝、Codex 优先使用桌面版 CLI、外部 Adapter 加载 | `tests/fixtures/` |
| `tests/integration/test_scheduler.py` | 调度、并行、排队、超时、取消、递归防护、resume、retry、cleanup、重启恢复等 | 真实进程与 git；Worker 为假 CLI |
| `tests/integration/test_mcp_stdio.py` | 通过真实 MCP STDIO 调用全部 15 个工具；Client 退出后进程树被清理 | 真实 MCP STDIO |
| `tests/integration/test_replay_real_output.py` | **回归测试**：真实 Adapter + 真实调度器，输入是录制的真实 CLI 输出，见下文 | 真实输出样本；CLI 进程为回放器 |

### Antigravity 虚假成功的回归测试与三层结论

`test_replay_real_output.py` 回放 T4 中录制的真实输出（agy 退出码 0，`result.status = SUCCESS`，回复为空，`denied_actions = [Bash]`，无文件修改），断言：

| 层 | 断言 |
| --- | --- |
| 进程 | `outcome.process = {exit_code: 0, ok: true}` |
| Agent 声明 | `outcome.agent.reported = "result:SUCCESS"`，Adapter 的结论为 `conclusion = "error"` |
| Bridge 检查 | `write_task_without_changes = true`，`permission_denials ≥ 1` |
| 任务状态 | `failed`，`failure_kind = permission_denied` |
| 验收 | `acceptance.status = "not_applicable"` |

其他回放：Agent 声明成功但进程退出码非 0 → `failed`；真实成功回合 → `succeeded` 且 `acceptance = pending_supervisor_review`；Kiro 成功回合会生成并使用 `agentbridge-read-only` 配置；Kiro 未登录 → `auth_required`。

## 2. 真实 Agent 测试

### 2.1 Worker 测试（`tests/e2e/test_real_agents.py`）

| 测试 | Codex | Kiro | Antigravity |
| --- | --- | --- | --- |
| `test_real_health` | ✅ | ✅ | ✅ |
| `test_real_read_only_answer`（返回指定 token、提取 session_id、无修改） | ✅ | ✅ | ✅ |
| `test_real_write_then_resume`（worktree 中建文件，resume 同会话追加） | ✅ | ✅ | ✅ |
| `test_real_cancel_kills_process_tree`（断言 Worker 主进程已终止；子孙进程靠 Job Object 终止，Job Object 本身有真实进程树测试，Codex 在 T3 中逐个核对了 8 个进程） | ✅ | ✅ | ✅ |
| `test_real_restricted_exec_runs_tests_within_limits` | ✅（`node` 测试通过，写 worktree 以外失败） | ✅（`python -m unittest` 通过，`whoami` 被拒，写 worktree 以外失败） | ✅（仅在显式开启 `allow_unsandboxed_exec` 后；测试通过，`whoami` 被拒，任务判为 `permission_denied`） |
| `test_real_parallel_write_isolation` | ✅（codex + antigravity） | ✅（kiro + antigravity） | 同左 |

注意：`whoami` 被拒只说明命令白名单拦住了误用的命令。白名单中的 `python`、`node` 可以执行任意代码，例如 `python -c "..."`。真正限制命令的是操作系统沙箱：Codex 有；Kiro 有，但只约束 shell 命令，内置文件工具由生成的配置约束；开启 `allow_unsandboxed_exec` 的 Antigravity 没有。

**最终代码上的回归**：Kiro + Antigravity 的 11 个测试全部通过。同一轮中 Codex 测试因 ChatGPT 账户额度耗尽（至 10:35）而失败，`quota_exceeded` 被正确识别。Codex 在最终代码上的证据来自 restricted_exec 测试、T7、T10–T12 中的 Codex Worker 任务和 Codex Supervisor 运行。Codex 的 read_only / resume / cancel 测试是在之前的代码上通过的；之后 Codex Adapter 只改了输出声明记录与可执行文件选择。

另一次回归运行中出现了 4 个 Kiro 失败，原因是 Shell 中残留的环境变量 `AGENT_BRIDGE_REAL_SUPERVISOR=kiro`，导致自派发被拒绝（防护按设计工作）。已把独立项目测试的变量改名为 `AGENT_BRIDGE_REAL_PROJECT_SUPERVISOR`，之后重跑全部通过。

**v0.1.0 收尾时的 Codex 回归（Checkpoint 3 `ef078d5`，2026-12-02 08:17）：未通过（未完成）。**

| 测试 | 结果 |
| --- | --- |
| `test_real_health[codex]` | ✅ |
| `test_real_cancel_kills_process_tree[codex]` | ✅ |
| `test_real_read_only_answer[codex]` | ❌ `quota_exceeded`："You've hit your usage limit … try again at 10:35 AM" |
| `test_real_write_then_resume[codex]` | ❌ 同上 |
| `test_real_restricted_exec_runs_tests_within_limits[codex]` | ❌ 同上 |

额度错误被正确识别为 `quota_exceeded`（Bridge 行为正确），但这三项没有证明 Codex 在最新代码上可用，因此不计为通过。日志：`D:\AgentBridge-E2E\logs\codex-regression-v0.1.0.log`。

额度恢复后（10:37），同一组测试在 **v0.2.0 代码**上 5 项全部通过（见本报告顶部 v0.2.0 节）。v0.2.0 对 Codex Adapter 只增加了 `mcp_client` 与 `sandbox_info()` 两项声明，命令构建与输出解析未改。`v0.1.0` 标签本身没有重新运行 Codex 测试。

### 权限描述的再次独立审查（2026-12-02）

由 Antigravity Worker 以 `read_only` 在本仓库独立核对（任务 `task_20261202132632_a9dfc116`，完整报告 `D:\AgentBridge-E2E\logs\permission-review-2026-12-02.md`）。代码中的权限行为与之前的修复一致；审查发现文档仍有 9 处不准确或夸大，已全部修改：

| 位置 | 问题 | 修改 |
| --- | --- | --- |
| README 权限档位 `restricted_exec` | 写成"运行白名单内的命令、只在有沙箱时可用"。Codex 没有命令白名单；Kiro / Antigravity 可通过选项在无沙箱时运行 | 按 Agent 分别说明，并注明白名单不是安全边界 |
| AGENTS.md | 说可用档位见 `capabilities.notes` | 改为 `list_agents` 的 `permission_profiles` |
| 兼容性矩阵 §4 Kiro workspace_write | 没说明 worktree 以外的写入没有 deny 规则 | 补充：生成的配置只允许 `./**`，用户自己的 `permissions.yaml` 允许的路径仍可写 |
| 兼容性矩阵 §4 Kiro restricted_exec、本报告的"注意" | 没说明 Kiro 沙箱只约束 shell 命令 | 补充：内置文件工具不在沙箱内 |
| 兼容性矩阵"全权限参数会被拒绝" | 忽略了 `allow_dangerous_flags = true` | 补充该例外 |
| configuration.md Antigravity restricted_exec | `--settings` 中每项白名单同时生成 `unsandboxed(regex:…)` 允许规则 | 写明 |
| configuration.md、本报告 §2.4 Kiro deny 规则 | 写成"deny 覆盖用户的 allow"，没说明范围 | 列出被覆盖的能力，并说明文件写入例外 |

### 2.2 Supervisor 测试

| 测试 | 结果 |
| --- | --- |
| `test_real_codex_supervisor.py`（本仓库，Codex → Antigravity） | ✅ |
| 同上（Codex → Kiro + Antigravity 并行，断言运行时间重叠、worktree 隔离） | ✅ |
| `test_real_independent_project.py`，Supervisor = Antigravity CLI，Workers = Codex + Kiro | ✅ |
| 同上，Supervisor = Codex，Workers = Kiro + Antigravity | ✅ |
| 同上，Supervisor = Kiro CLI，Workers = Codex + Antigravity | ✅ |
| Kiro IDE 作为 Supervisor（本会话中的手动 MCP 调用，T1–T5） | ✅ |

独立项目测试的核实方式：从 Bridge 数据库读取任务；每个 Worker 只修改了自己的两个文件；worktree 中不包含其他 Worker 的文件；运行时间重叠；在每个 worktree 中运行 `node test/run.js` 并通过；项目主工作区干净，HEAD 不变；派发给 Supervisor 自己被拒绝。

### 2.3 通过 MCP 的手动检查（Kiro IDE）

- `get_task_result` 返回 `outcome.process / agent / bridge_checks / acceptance` 四部分。
- Windows 10 上 `dispatch_task(antigravity, restricted_exec)` 立即返回 `[capability_not_supported]`，并说明原因与显式开启方式。
- `cleanup_workspace`：干净的 worktree 被删除；有修改的 worktree 不带 `force` 时被拒绝。

### 2.4 联调中发现并修复的问题

| 问题 | 发现方式 | 修复 |
| --- | --- | --- |
| Antigravity 虚假成功 | T4 | 三层结论；`denied_actions`；"写任务无修改"警告；回放回归测试 |
| Kiro `--trust-tools` 只增加信任，用户自己的 `permissions.yaml`（本机允许所有 shell）会被沿用 | 阅读本机配置与官方权限文档 | 改为生成 Kiro 配置，用 deny 规则覆盖用户对 shell / MCP / subagent / power 的 allow（read_only 还包括 fs_write）；`includeMcpJson: false`。仓库中出现同名配置时拒绝运行。worktree 以外的文件写入没有 deny 规则（见兼容性矩阵 §4） |
| Kiro 沙箱 `fsMode=block` 下命令找不到 Python/Node | restricted_exec 真实探测 | 自动为工具链目录生成只读规则 |
| Codex `workspace-write` 可写 `%TEMP%` | restricted_exec 测试最初把"外部路径"放在 TEMP 下 | 文档与 `enforcement` 说明；测试改用用户主目录下的路径 |
| Antigravity 在 Windows 10 上没有终端沙箱 | agy stderr：需要 Windows 11 24H2 | restricted_exec 默认拒绝，需要显式开启 |
| 默认 Codex 可能选中 PATH 上的旧版 npm CLI | 第一次健康检查 | 优先使用桌面版 `codex.exe` |
| 测试打印 Node 的 Unicode 输出时，GBK 控制台出错 | T10 首次运行 | 测试代码修复（产品代码无问题） |

## 3. 尚无测试依据或不支持的项

| 项 | 状态 |
| --- | --- |
| 运行中追加指令（`send_message` 对运行中的任务） | 三个 Headless 接口都不支持，返回 `capability_not_supported`（Phase 2：ACP） |
| Antigravity App / IDE（GUI）作为 Supervisor | 未验证（不使用 GUI 自动化）；CLI 作为 Supervisor 已验证 |
| Antigravity 的 restricted_exec 操作系统隔离 | 本机不可用（需要 Windows 11 24H2） |
| Kiro 沙箱内的 `node --test`（会启动子进程） | 120 秒超时；直接运行测试文件可以 |
| 真实 Agent 的超时 | 只有 Mock 测试；取消与超时共用同一终止路径，取消已真实验证 |
| 以非管理员账户运行 | 本机会话为管理员；未在普通账户下验证 |
