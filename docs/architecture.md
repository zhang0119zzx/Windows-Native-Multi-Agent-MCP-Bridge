# 架构

详细设计见 [.kiro/specs/agent-bridge/design.md](../.kiro/specs/agent-bridge/design.md)。本文是维护者速览。

## 组件

```
MCP Client (Supervisor)
   │ stdio JSON-RPC
server.py ────────── 18 个 MCP Tools；BridgeError → "[code] message"
   │
scheduler/manager.py  TaskManager：校验 → 入库(queued) → asyncio Task
   │                    Agent 信号量 → 全局信号量 → starting → worktree → adapter.run() → 终态
   │
adapters/*.py        命令构建 + 输出解析 + 健康检测（唯一包含 CLI 细节的地方）
processes/windows.py 参数数组启动、.cmd 参数检查、命名 Job Object、进程树终止、UTF-8 行读取
workspace/git_worktree.py  worktree / diff / cleanup
storage/sqlite.py    tasks / events / instances（WAL，多实例共享）
events/recorder.py   统一事件入库（脱敏）+ 原始 stdout/stderr 日志文件（脱敏）
security/permissions.py   权限档位、危险参数、脱敏、路径审计、Worker 上下文检测
sessions/manager.py  resume 可行性判断
```

## 一次任务的生命周期

1. `dispatch_task`：校验 Agent / 权限 / 参数 / 仓库 / base_ref，记录 `queued`，立即返回。
2. 后台：取得 Agent 并发槽 → 全局并发槽 → `starting` → 创建 worktree（`agent/<task_id>`）。
3. Adapter 构建命令，提示词经 stdin 写入；进程放入 `Local\AgentBridge.Job.<task_id>`；→ `running`。
4. 并发读取 stdout/stderr：原始行写日志文件，Adapter 解析为统一事件写入 SQLite；Session ID 一出现即持久化。
5. 进程退出 → Adapter `finalize()` 给出结论 → Bridge 计算 `git diff` 修改列表、审计 `allowed_paths` → 终态。
6. 取消 / 超时：取消 asyncio Task → `finally` 终止 Job（整棵进程树）→ `cancelled` / `timed_out`。

## 进程与生命周期边界

| 事件 | 结果 |
| --- | --- |
| MCP Client 正常退出 | lifespan 退出 → 终止本实例所有 Worker → `interrupted`（保留 session_id，可 resume） |
| Bridge 被强杀 / 崩溃 | Job Object `KILL_ON_JOB_CLOSE` 由内核清理 Worker 进程树 |
| 重启 | 实例表中已死亡实例的非终态任务 → 终止残留进程 → `interrupted` |
| 多个 Supervisor 同时运行 | 各自一个 Bridge 进程，共享数据目录；只恢复已死亡实例的任务；跨实例 `cancel_task` 通过命名 Job 生效 |

## 递归防护

- 派发目标 == `--supervisor` → `self_dispatch_forbidden`。
- Bridge 启动/派发时检查：环境变量 `AGENT_BRIDGE_PARENT_TASK_ID`，以及当前进程是否属于某个运行中任务的命名 Job（Job 由所有子孙进程继承，Worker CLI 清理环境变量也无效）。命中则所有派发类工具返回 `recursive_dispatch_forbidden`。
- Codex Worker 额外禁用其配置中的 AgentBridge MCP Server。

## AgentBridge Manager（v0.2.0）

```
浏览器 ──HTTP 127.0.0.1──> manager/app.py（Starlette + Jinja2，Host/Origin/CSRF/CSP）
                             ├─ config_store.py  tomlkit 读写 agents.toml（校验 → 备份 → 原子替换）
                             ├─ registration.py  读取项目级 MCP 配置；写入调用 scripts/register-mcp.ps1
                             ├─ services.py      页面数据（AgentRegistry / Adapter 声明 / Storage）
                             └─ TaskManager（不调用 start()）：result / logs / diff / cancel / cleanup
```

Manager 是独立进程，与 MCP Server 只通过 `agents.toml` 和共享 SQLite 联系。它不注册为实例、不恢复孤儿任务、不启动 Worker。MCP Server 启动时在 `instances` 表登记 `project`、`config_path`、`config_digest`，Manager 据此判断哪些实例需要重启。以 `--project` 启动的 Server 在 `_guard_dispatch` 中检查项目的 Worker 列表与 Supervisor，并用项目默认权限。

## 新增 Agent

见 [configuration.md](configuration.md#新增-agent)。Scheduler、生命周期与 MCP Tools 不需要修改；测试 `tests/fakes/fake_adapter.py` 就是通过配置加载的外部 Adapter。
