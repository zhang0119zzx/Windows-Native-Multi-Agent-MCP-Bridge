# AgentBridge Manager 技术设计（v0.2.0）

## 1. 现有代码中可直接复用的部分

| 需要的能力 | 复用 | 新增或修改 |
| --- | --- | --- |
| 配置模型与校验 | `config.BridgeConfig`、`load_config` | 抽出 `parse_config_text()` 供 Manager 校验未保存的修改；新增 `[projects.<id>]`、`[manager]` 两个表；记录配置文件摘要 |
| Agent 列表、Adapter 类 | `adapters.registry.ADAPTERS`、`AgentRegistry`、`load_adapter_class` | 无 |
| 健康检查（版本、登录） | `BaseAgentAdapter.check_availability()` | 无 |
| 权限档位是否可用 | `adapter.permission_args(profile)`、`describe_enforcement()`、`capabilities()` | Adapter 新增 `sandbox_info()`、`security_options()`、`mcp_client` 三个声明（默认空） |
| 任务查询 | `Storage.list_tasks/get_task/get_events`、`read_raw_log` | `list_tasks` 增加 `repository` 过滤 |
| 结果四层 Outcome、Diff、日志 | `TaskManager.result/diff/logs` | 无 |
| 取消 | `TaskManager.cancel()` 已有跨实例路径（数据库终态 + 终止命名 Job Object） | 无 |
| worktree 清理 | `TaskManager.cleanup()`（拒绝 dirty / 使用中 / 非托管路径） | Manager 侧追加"分支未合并则不删分支"检查 |
| MCP 注册 | `scripts/register-mcp.ps1`（备份、保留其他 Server、`-Force` 替换） | 新增 `-Project` 参数；写文件改为原子替换；pwsh 7.5+ 解析 JSON 时保留日期字符串 |
| 实例存活判断 | `is_same_process_alive` | `instances` 表新增 `project`、`config_path`、`config_digest` 列 |

结论：不改调度核心。服务端只增加两处检查（项目 Worker 白名单、Supervisor 一致性）和一处默认值来源（项目默认权限）。

## 2. 技术选型

| 选项 | 决定 | 理由 |
| --- | --- | --- |
| Web 框架 | **Starlette**（不引入 FastAPI） | Starlette 与 uvicorn 已是 MCP SDK 的依赖，已安装。Manager 只渲染 HTML 表单，不需要 FastAPI 的 OpenAPI 与依赖注入。少一个依赖 |
| 模板 | Jinja2（新依赖） | 默认自动转义，日志与 Diff 不会被当作 HTML |
| TOML 写入 | tomlkit（新依赖） | 保留注释、顺序与手工内容；`tomllib` 只能读 |
| 前端交互 | 原生 HTML 表单 + POST/Redirect/GET；约 100 行原生 JS（确认框、复制、定时刷新、提交时禁用按钮） | 不需要 HTMX；无构建步骤；CSP 只允许同源脚本 |
| 数据库 | 现有 SQLite（WAL、busy_timeout） | Manager 只读查询；取消与清理复用调度器方法 |

新依赖只有 `jinja2`、`tomlkit`，均为纯 Python 小包。MCP Server 不导入它们。

## 3. 结构

```
src/agent_bridge/
├── config.py            + ProjectConfig / ManagerSettings / parse_config_text / config_digest
├── server.py            + --project；`agent-bridge manager` 子命令（延迟导入 Manager）
├── adapters/base.py     + mcp_client / sandbox_info() / security_options()
├── adapters/*.py        各自声明上面三项
├── scheduler/manager.py + 项目约束（_guard_dispatch、默认权限、list_agents、health）
├── storage/sqlite.py    + instances 列、list_tasks(repository=)
└── manager/             新包：AgentBridge Manager
    ├── __main__.py      python -m agent_bridge.manager
    ├── cli.py           参数解析、端口检测、打开浏览器、uvicorn
    ├── app.py           Starlette 路由与中间件（Host、Origin、CSRF、安全头）
    ├── config_store.py  tomlkit 读写、校验、备份、原子写入、恢复
    ├── registration.py  MCP Client 注册：读取状态（Python）、写入（调用 register-mcp.ps1）
    ├── system.py        Windows 版本、MCP Server 实例、健康检查缓存
    ├── views.py         各页面的数据整理（不含 HTTP）
    ├── templates/       base + 6 个页面 + 详情页
    └── static/          manager.css、manager.js
scripts/start-manager.ps1, scripts/create-manager-shortcut.ps1
```

包名 `agent_bridge.manager` 与 `agent_bridge.scheduler.manager`（TaskManager）不同，导入路径不冲突。

## 4. 配置模型

```toml
[manager]
port = 8765                       # 只监听 127.0.0.1，不可配置 host

[projects.todo]                   # 项目 ID：1–64 个 a-z 0-9 - _
name = "独立项目 todo"
path = "D:\\AgentBridge-E2E\\独立项目 todo"
supervisor = "codex"              # 可省略
workers = ["kiro", "antigravity"]
default_permission_profile = "workspace_write"   # 省略 = 使用 [security].default_permission_profile
```

校验：`supervisor` 不能在 `workers` 中（配置错误）；`workers` 不能重复；Agent ID 格式与 `[agents]` 相同。引用不存在的 Agent **不是**加载错误（避免手工删除 Agent 后所有 MCP Server 都无法启动），在 `health_check` 与 Manager 中显示警告，派发时按 `worker_not_allowed` 或 `unknown_agent` 拒绝。

`load_config` 额外记录 `config_digest`（文件内容 SHA-256 前 16 位；无文件时为 `None`）。

### `[agents]` 缺失时的写入

`[agents]` 表缺失时，MCP Server 使用内置的三个默认 Agent。Manager 第一次写入 `[agents.<id>]` 前，先把默认 Agent 写入文件，否则只写一个新表会让默认 Agent 消失。

## 5. MCP Server 侧的项目约束

`server.py` 接受 `--project <id>`（或环境变量 `AGENT_BRIDGE_PROJECT`），传给 `TaskManager(project=...)`。

`_guard_dispatch(agent_id)` 在原有递归与自派发检查之后增加：

1. `--project` 指定但配置中没有 → `project_not_configured`（拒绝所有派发，失败即关闭）
2. 项目设置了 Supervisor 且与 `--supervisor` 不同 → `supervisor_mismatch`（防止切换 Supervisor 后旧注册仍可派发）
3. `agent_id` 不在项目 Worker 中 → `worker_not_allowed`

`resume_task`、`retry_task`、`send_message`（已结束任务）都经过 `_guard_dispatch`，同样受约束。默认权限解析：`spec.permission_profile` → 项目默认 → 全局默认。`dispatch_batch` 的重叠检测使用同一解析函数。

`list_agents` 增加 `project` 对象与每个 Agent 的 `project_worker`，`dispatchable` 同时考虑项目约束。`health_check` 增加 `bridge.project` 与相关警告。

## 6. 配置生效机制（Manager 与 MCP Server）

```
Manager 保存 → agents.toml（备份 + 原子替换）
                 │
                 ├─ 运行中的 MCP Server：继续使用启动时加载的配置（不热加载）
                 │      └─ 其运行中的任务：CLI 参数在进程启动时已确定，不受影响
                 └─ 新启动的 MCP Server：加载新配置 → 新派发的任务使用新参数
```

不做热加载的原因：调度器的信号量、Adapter 实例、注册表都在启动时创建；热加载需要处理运行中任务与新配置的一致性，属于核心改动。

每个 MCP Server 在 `instances` 表登记 `config_path` 与 `config_digest`。Manager 读取存活实例（`is_same_process_alive`，只读，不删除过期行），与当前文件摘要比较，显示"已加载当前配置 / 使用旧配置，需重启 / 使用其他配置文件 / 未知（旧版本实例）"。

重启方式因 Client 而异：Kiro IDE 在 MCP 面板中重新连接 agent-bridge（修改 mcp.json 时会自动重启）；Codex 需要新会话；agy / kiro-cli headless 每次运行都会启动新的 Server。

## 7. MCP 注册

- Agent → MCP Client 类型：Adapter 类属性 `mcp_client`（`codex` / `kiro` / `antigravity`）。未声明的 Adapter 只能做 Worker；Manager 提示"该 Agent 的 MCP Client 注册方式尚未接入"。
- 写入：调用 `pwsh`（找不到时用 Windows PowerShell）执行 `scripts\register-mcp.ps1 -Client <kind> -Scope workspace -Workspace <path> -Supervisor <id> -Project <pid> -DataDir <dir> -BridgeConfig <cfg> -Force [-Uninstall]`。参数数组调用，不经过 shell；所有值事先校验。
- 读取状态：Python 直接解析三个项目级文件（`.kiro/settings/mcp.json`、`.agents/mcp_config.json`、`.codex/config.toml`），取出 agent-bridge 条目的 `command` 与 `args`，与期望值比较（`--supervisor`、`--project`、`--data-dir`、`--config`、Python 路径）。
- 路径表在 Python 与脚本中各有一份，由集成测试（脚本写入 → Python 读取）保证一致。
- Codex 信任状态：只读解析 `~/.codex/config.toml`（或 `$CODEX_HOME`）中的 `[projects.'<路径>'].trust_level`；Manager 不写该文件。
- 只做项目级注册。用户级注册仍用脚本手动执行（文档说明）。

## 8. Adapter 新增的声明

```python
class BaseAgentAdapter:
    mcp_client: ClassVar[str | None] = None
    def sandbox_info(self) -> dict:          # {"available": bool | None, "detail": str}
    def security_options(self) -> list[SecurityOption]   # 默认 []
```

| Adapter | `mcp_client` | `sandbox_info()` | `security_options()` |
| --- | --- | --- | --- |
| codex | codex | available=True：Codex 内置 Windows 沙箱 | — |
| kiro | kiro | available=`options.exec_os_sandbox`（默认 True）：`--sandbox` | — |
| antigravity | antigravity | available=`os_sandbox_supported()`（Windows 内部版本 ≥ 26100） | `allow_unsandboxed_exec`（需要确认，附风险提示） |

Manager 只允许写入 Adapter 声明过的 `security_options` 键（白名单），值只能是布尔值。

## 9. Web 安全

| 威胁 | 措施 |
| --- | --- |
| 局域网访问 | uvicorn 固定 `host=127.0.0.1` |
| DNS Rebinding | `TrustedHostMiddleware(["127.0.0.1", "localhost"])` |
| CSRF | 所有修改操作为 POST；校验 Origin（缺失时校验 Referer）必须是本 Manager 的地址；表单携带进程级随机 Token，`hmac.compare_digest` 比较 |
| XSS | Jinja2 自动转义；CSP `default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'`；模板中不用内联脚本与内联样式 |
| 点击劫持 | `X-Frame-Options: DENY` + `frame-ancestors 'none'` |
| 路径穿越 | Task ID `^task_\d{14}_[0-9a-f]{8}$`；Agent ID / Project ID 正则；静态文件由 `StaticFiles` 限定目录 |
| 命令注入 | 只以参数数组调用 git 与固定脚本；无任意命令接口 |
| 凭证泄露 | 显示前再次 `redact()`；不读取凭证文件；健康检查详情已脱敏 |

## 10. 任务页面

- 列表：`Storage.list_tasks(agent, statuses, repository, limit, offset)`；项目列由仓库路径匹配项目配置得到。
- 详情：`TaskManager(config, storage, registry, supervisor=None, instance_id="manager_<hex>")`，**不调用 `start()`**，只调用 `result / logs / diff / cancel / cleanup`。
- 取消：`cancel()` 对非本实例任务走现有跨实例路径：数据库转为 `cancelled`，并终止命名 Job Object `Local\AgentBridge.Job.<task_id>`（失败时按 PID 终止进程树）。所有者实例随后发现进程退出，`_finish` 的状态转换失败，只更新修改文件列表。
- 清理：先检查任务已结束；勾选删除分支时检查 `git merge-base --is-ancestor agent/<id> HEAD`，不是祖先就拒绝删分支；然后调用 `cleanup(force=False)`，有未提交修改时拒绝。

## 11. 测试策略

| 层 | 内容 |
| --- | --- |
| 单元 | 配置模型（项目、Manager 端口）；`ConfigStore` 保留注释、备份、原子写入、校验失败不写、`[agents]` 缺失时补默认；Adapter 新声明 |
| 集成（调度器） | 项目 Worker 白名单、项目默认权限、`project_not_configured`、`supervisor_mismatch`、resume/retry 同样受约束；实例登记摘要；旧数据库迁移 |
| 集成（Web） | Starlette TestClient：Host / Origin / CSRF 拒绝；六个页面渲染；Agent 增改删与引用保护；无沙箱开关需要确认且真实写入；Settings 保存/恢复默认；XSS 转义；非法 Task ID；Manager 启动不改变活动任务 |
| 集成（注册脚本） | 真实 PowerShell：临时项目已有其他 Server（JSON 与 TOML）→ 注册 → Python 读取到 `--project` → 其他 Server 原样保留 → 有备份 → 卸载只删自己 |
| 集成（取消/清理） | 实例 A 运行假 Worker，Manager 取消 → 进程树终止、状态 cancelled；dirty 拒绝；未合并分支拒绝删除 |
| 真实 | 注册的命令由真实 MCP STDIO 启动并调用 `list_agents`；`codex mcp list` 在项目目录中看到注册；Antigravity restricted_exec：关闭 → 拒绝，开启 → 执行，关闭 → 拒绝；原有 `test_real_agents.py` 回归 |
