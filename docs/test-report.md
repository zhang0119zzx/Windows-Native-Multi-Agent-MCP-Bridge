# 测试报告

运行日期：2026-12-02　环境：Windows 10 21H2（19044）、Python 3.12.3、Git 2.54.0、pytest 9.2、MCP Python SDK 2.3.0

Mock 测试与真实 Agent 测试分开统计。Mock 测试只证明 Bridge 自身逻辑（调度、隔离、进程管理、协议），**不能**作为任何 Agent 可用的证据。

## 1. Mock 测试（`uv run pytest`）

结果：**76 passed**（连续两次运行均通过，约 32 秒）。

| 文件 | 内容 | 用到的真实组件 |
| --- | --- | --- |
| `tests/unit/test_config_lifecycle_security.py` | 默认配置、任意 Agent 集合、非法配置拒绝（含 `[bridge].supervisor`）、状态机、脱敏、危险参数、allowed_paths 校验与审计 | — |
| `tests/unit/test_windows_process.py` | 可执行文件解析（exe 优先于 cmd、忽略 ps1/无扩展名、glob）、cmd 元字符拒绝、`.cmd` 入口无注入、UTF-8 与中文/空格路径、**Job Object 终止孙进程**、**关闭 Job 句柄（模拟 Bridge 崩溃）杀死进程树**、子进程命名 Job 检测 | 真实进程、真实 Job Object |
| `tests/unit/test_storage_worktree.py` | SQLite 往返与 CAS 状态转换、事件分页、实例表；worktree 创建 / 修改 / 未跟踪 / 删除检测 / diff / stat / 拒绝复用 / 脏工作区保护 / 强制清理与分支删除；仓库校验；ref 校验 | 真实 git、含中文与空格的仓库路径 |
| `tests/unit/test_adapters.py` | Codex（**真实输出样本**）额度错误分类、Codex 文档形态成功事件、命令构建（只读/写、resume、防递归参数、Session ID 注入拒绝）、`mcp list` 解析；Antigravity 文档样本、终态映射、stream-json stdin、stderr 权限提示；Kiro runError 与容错解析、命令构建；权限覆盖；错误分类；Registry 加载外部 Adapter | Codex 样本为真实输出，其余为文档样本 |
| `tests/integration/test_scheduler.py` | 立即返回 + 成功 + Diff + 越界审计、跨 Agent 并行、单 Agent 并发上限排队、超时杀进程树、取消运行中任务（杀孙进程）且幂等、取消排队任务、失败分类、CLI 缺失、自派发与递归拦截、**去掉环境变量后仅靠 Job Object 识别 Worker 子孙进程**、共享只读模式、参数校验快速失败、危险 custom 参数拒绝、批量独立错误与重叠警告、wait any/超时、resume 同 worktree 同会话、运行中 send_message 明确报错、retry 新 worktree 与上限、cleanup 保护、全链路脱敏、大量输出不阻塞、关闭时 interrupted 且保留 session、重启恢复孤儿任务并杀残留进程、排队上限 | 真实 TaskManager、真实进程、真实 git；Worker 为假 CLI |
| `tests/integration/test_mcp_stdio.py` | 以子进程启动 `python -m agent_bridge.server`，用官方 MCP Client 走 STDIO：15 个工具全部调用、Worker 大量输出不破坏协议、错误码透传、Supervisor 自派发拒绝、**Client 退出后 Worker 与孙进程均被终止、重启后无未知状态** | 真实 MCP STDIO 传输 |

假 Agent：`tests/fakes/fake_agent_cli.py`（读 stdin 中的 `FAKE:` 指令，输出 JSONL）与 `tests/fakes/fake_adapter.py`（通过配置 `adapter = "fake_adapter:FakeAdapter"` 加载，证明新增 Adapter 无需修改 Scheduler 或 MCP Tool）。

## 2. 真实 Agent 测试（`pytest -m real_agent`）

### Codex（codex-cli 0.171.0-alpha.13.2，桌面版内置 CLI）

| 测试 | 结果 | 说明 |
| --- | --- | --- |
| `test_real_health[codex]` | ✅ PASSED | 通过 glob 找到 exe、版本、`login status` 已登录 |
| `test_real_cancel_kills_process_tree[codex]` | ✅ PASSED | 真实 codex.exe 运行中被取消，进程已不存在 |
| `test_real_read_only_answer[codex]` | ❌ FAILED（环境原因） | `failure_kind=quota_exceeded`：ChatGPT 账户额度用尽（"try again at 5:35 AM"）。Bridge 正确识别并分类 |
| `test_real_write_then_resume[codex]` | ❌ FAILED（环境原因） | 同上 |
| `test_real_parallel_two_agents` | SKIPPED | 只有一个可用的真实 Agent |

额外的手动真实验证（MCP STDIO 全管道，Supervisor=kiro → Worker=codex）：派发、worktree 创建、真实进程、JSONL 解析、Session ID 提取、额度错误分类、UTF-8 文本、自派发拒绝均符合预期，详见 [agent-compatibility.md §3.2](agent-compatibility.md)。

### Kiro / Antigravity

未运行：本机没有 `kiro-cli` 与 `agy`。对应 Adapter 只有文档样本级别的 Mock 测试，在兼容性矩阵中标为 📄 未验证。

## 3. 尚无测试依据的需求

| 需求 | 状态 |
| --- | --- |
| Codex 成功执行、写文件、resume | 等待额度恢复后重跑 `pytest -m real_agent` |
| Kiro / Antigravity 作为 Worker | 需要安装并登录 CLI |
| 两个真实 Agent 并行 | 需要至少两个可用的真实 Worker |
| Codex 作为 Supervisor 的端到端 | 需要 `register-mcp.ps1 -Client codex` 并在 Codex 中实际调用 |
| 真实主从互换（Kiro 作为 Supervisor） | 需要在 Kiro 中注册 MCP Server 并派发到 Codex |
