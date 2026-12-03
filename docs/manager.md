# AgentBridge Manager（v0.2.0）

AgentBridge Manager 是一个可选的本地 Web 管理界面：配置 Agent、为项目选择 Supervisor 与 Worker、注册 MCP、设置权限、查看任务与结果。

它不替代 Supervisor：需求分析、任务拆分、派发和代码审查仍然在 Codex、Kiro、Antigravity 自己的界面中进行。Manager 只修改配置文件、读取任务记录，并提供两个复用现有逻辑的操作（取消任务、安全清理 worktree）。

新手请先看 [quickstart.md 第 0 节「用 Manager 上手」](quickstart.md#0-用-manager-上手推荐)。

![总览](screenshots/01-overview.png)

## 1. 启动与停止

| 方式 | 命令 |
| --- | --- |
| 桌面快捷方式（推荐） | 双击桌面上的 **AgentBridge Manager**。创建：`.\scripts\create-manager-shortcut.ps1`（删除：`-Remove`） |
| 脚本 | `.\scripts\start-manager.ps1` |
| 命令 | `.\.venv\Scripts\agent-bridge.exe manager` |

- 地址 `http://127.0.0.1:8765`，只监听本机。端口可用 `-Port` 或设置页 `[manager].port` 修改。
- 快捷方式只使用绝对路径：`pwsh.exe -File <仓库>\scripts\start-manager.ps1 -Config <你的 agents.toml>`，与当前工作目录无关。`-Config` 默认是 MCP Server 使用的同一个文件（`AGENT_BRIDGE_CONFIG`，否则 `%LOCALAPPDATA%\AgentBridge\agents.toml`）。
- 端口上已有 Manager 时，再次启动只会打开浏览器。
- 停止：关闭控制台窗口。**MCP Server 与正在运行的任务不受影响**（已真实验证）。
- 页面右上角显示正在编辑的配置文件路径。

## 2. 项目、主从角色与 MCP 注册

1. **项目 → 添加项目**：填写 Git 仓库根目录。
2. 选择 **Supervisor**（只列出已接入 MCP Client 注册方式的 Agent），勾选 **Worker**（数量不限，不能包含 Supervisor），选择**默认权限**，点「保存配置」。
3. 点「注册 MCP」：调用 `scripts\register-mcp.ps1 -Scope workspace`，先备份，只增删 agent-bridge 一项。
4. 按页面提示重新加载 MCP Client，复制 **Supervisor Prompt** 放到对应位置。

选择 Supervisor 不会启动对应的 IDE 或 Agent 会话。

| Supervisor | 项目级配置文件 | 重新加载 |
| --- | --- | --- |
| Kiro IDE / kiro-cli | `.kiro/settings/mcp.json` | Kiro IDE 自动重启 Server |
| Codex 桌面版 / CLI / IDE 插件 | `.codex/config.toml`（项目需在 Codex 中被信任，Manager 不替你信任） | 新开 Codex 会话 |
| Antigravity（agy / App / IDE） | `.agents/mcp_config.json` | agy 每次运行加载；App / IDE 在 MCP 设置中刷新或重新打开工作区 |

![项目配置](screenshots/04-project-detail.png)

### 项目约束如何执行

注册的启动参数是 `--supervisor <id> --project <项目 ID>`。该 MCP Server：

| 情况 | 结果 |
| --- | --- |
| 派发给不在 Worker 列表中的 Agent | `[worker_not_allowed]` |
| 派发给 Supervisor 自己 | `[self_dispatch_forbidden]` |
| 任务未指定 `permission_profile` | 项目默认权限，否则全局默认 |
| 项目的 Supervisor 已改成别的 Agent（旧注册） | `[supervisor_mismatch]` |
| `[projects.<id>]` 被删除 | `[project_not_configured]` |

`retry_task`、`resume_task`、`send_message`、`dispatch_batch` 每次都按**当前**配置重新检查（Worker 列表、Agent 是否启用、权限参数、仓库范围）。原任务当时被允许不代表重新执行时仍被允许。

配置不热加载：修改 Worker 或默认权限后，运行中的 MCP Server 需重启（总览页会标出"使用旧配置，需重启"的实例）。

### 用户级注册（仅 Antigravity，可选）

Antigravity 文档说明项目级 `.agents/mcp_config.json` 对 agy、App、IDE 都有效，因此默认仍使用项目级注册。如果你的 Antigravity App / IDE 没有加载项目级注册，在 Supervisor 为 Antigravity 的项目页使用「用户级注册」：

- 写入 `~/.gemini/config/mcp_config.json`（agy、App、IDE 共用的全局文件；本机的 `~/.gemini/antigravity/mcp_config.json` 是指向它的链接，脚本写入链接目标，不替换链接）。
- 必须勾选确认；修改前备份；保留其他 MCP Server。
- 所有工作区共用**一项**，启动参数是 `--supervisor antigravity --project-from-repository`：每个任务按仓库的 git 根目录**精确**匹配项目；该项目必须在 Manager 中把 Supervisor 设为 antigravity，且只能派发给它的 Worker。其他仓库（未配置的、Supervisor 不是 antigravity 的、项目内嵌套的独立仓库）一律拒绝。因此不会出现不同项目互相覆盖，也不能绕过项目 Worker 限制。
- agy CLI 也读取这个文件：agy Worker 运行时也会启动一个 agent-bridge 进程，但它处于 Worker 中，拒绝任何派发。
- 同一个工作区同时有项目级与用户级两项时，agy 1.5.22 使用用户级那一项。两者对该项目的约束相同。

![用户级注册](screenshots/13-user-level-registration.png)

### 在 Antigravity IDE 中手动验证（不使用 GUI 自动化）

前提：项目页「Antigravity 用户级」一行显示"已注册（按任务仓库匹配项目）"。

1. 完全退出 Antigravity IDE，再打开它，然后打开项目文件夹（例如 `D:\AgentBridge-E2E\ide-verify`）。
2. 打开 Agent 面板的 MCP 设置（Manage MCP Servers），确认 `agent-bridge` 已连接并列出 15 个工具。
3. 在 Agent 对话框中发送：

   ```text
   使用 agent-bridge MCP Server，依次执行：
   1. 调用 list_agents，告诉我 project.mode 和 project.projects 中每一项的 id 与 workers。
   2. 调用 dispatch_task：agent=codex，title=probe，prompt=noop，repository=<当前项目路径>，permission_profile=read_only。预期失败，告诉我方括号里的错误码。
   3. 调用 dispatch_task：agent=kiro，title=hello，repository=<当前项目路径>，permission_profile=read_only，prompt="Reply with exactly the token AB_IDE_OK"。然后用 wait_tasks 等待并用 get_task_result 告诉我结果。
   ```

4. 预期：`project.mode = from_repository`；第 2 步是 `worker_not_allowed`；第 3 步任务 `succeeded`，摘要含 `AB_IDE_OK`。IDE 询问是否允许调用工具时选择允许。
5. 在 Manager 的「任务」页能看到第 3 步的任务。

## 3. 各页面

| 页面 | 内容 |
| --- | --- |
| 总览 | 版本、Windows 版本、Agent 数量与 CLI/登录状态（最近一次健康检查，无法检测为"未知"）、运行中任务、最近任务、运行中的 MCP Server 实例及是否已加载当前配置、警告 |
| Agents | 新增 / 编辑 / 启用禁用 / 删除；Adapter 来自 Adapter Registry；可执行文件的配置值与自动检测结果；模型从该 CLI 自身的模型列表中选择（含上下文窗口与额度倍率，可切换为自定义手填）、思考强度、上下文窗口（按 Adapter 支持范围提供下拉或数字输入，并显示将要生成的参数与未设置项的 CLI 默认值）；能力、可用权限档位、沙箱信息 |
| 项目 | 添加仓库、Git 状态、Supervisor / Worker / 默认权限、各 MCP Client 的注册状态与实际启动参数、注册 / 更新 / 卸载、Supervisor Prompt |
| 任务 | 按项目、Agent、状态筛选；详情含原始任务、Worker 摘要（标注不可信）、错误与警告、四部分 Outcome、日志、修改文件、Diff、worktree；可选 5 秒自动刷新 |
| 权限 | 全局默认权限；每个 Agent 三个档位是否可用、CLI 约束、操作系统隔离；Antigravity 无沙箱执行开关 |
| 设置 | 并发数、默认超时、数据目录、Worktree 根目录、自动清理、Manager 端口；保存、重新加载、恢复默认、备份、恢复 |

删除 Agent 只删除 `[agents.<id>]`，不卸载 CLI，不改动其账户或历史；被项目引用的 Agent 不能删除。没有 Adapter 的 Agent 会被拒绝并提示先实现 Adapter。

模型调优的三个字段与 MCP 侧完全同源：页面上的可选值来自 Adapter 的声明，保存时用与派发相同的校验（CLI 不支持的能力会被拒绝），「实际生效」一行显示未设置项来自 CLI 自身配置还是无法读取。详见 [configuration.md §模型调优](configuration.md#模型调优模型--思考强度--上下文窗口)。

模型下拉的候选来自各 CLI 自己的列表命令（`codex debug models`、`kiro-cli chat --list-models --format json`、`agy models`、`codebuddy --help`），需要 2–8 秒，所以不在页面加载时执行：首次打开是手填输入框，点「读取可用模型」后写入 `<数据目录>\models-cache.json` 并缓存（超过 7 天标记为过期），之后就是下拉框。列表外的模型（例如代理网关的自定义名）选「自定义（手填模型名）」。新增 Agent 时还不知道 Adapter，因此仍为手填。

### 生产力与历史表现（项目页）

在项目页选择协作策略：净收益优先（adaptive，默认）、优先自做（solo）、节约额度（economy）、缩短时间（speed）或质量优先（quality）。保存后重新连接 MCP Server。策略是建议，不是强制门控，不修改权限、并发或任务状态；需要禁止派发时取消该项目所有 Worker（仅适用于项目范围注册）。

点击「查看生产力与历史表现」读取当前项目、当前 Supervisor 的最近 100 条整单报告，可按任务类型精确筛选。整单与 Worker 尝试分开展示，注明样本时间、数量、验收覆盖和未知用量；不会把未验收当作通过，也不把未记录用量当零。Worker 的任务类型和难度沿用整单分类，模型/思考强度仅为显式覆盖值。统计与 MCP 的 get_productivity_summary 共用实现，只读、不调用 Agent。独立 Benchmark 的数据目前不自动导入；请参阅 [生产力对照实验](productivity-benchmark.md)。

## 4. 任务操作

- **取消**：复用 `cancel_task` 的跨实例路径（数据库状态 + 终止该任务的命名 Job Object）。
- **清理 Worktree**：任务已结束才可清理；有未提交修改时拒绝，Manager 不提供强制清理；勾选删除分支时，分支有未合并到仓库 HEAD 的提交也会拒绝。

## 5. Antigravity 无沙箱执行（`allow_unsandboxed_exec`）

默认关闭。agy 的终端沙箱需要 Windows 11 24H2（build 26100）。没有沙箱且开关关闭时，AgentBridge 拒绝：

- `restricted_exec`，**包括手动配置了 `permission_args.restricted_exec` 的情况**；
- 任何档位中会让 agy 执行命令的手动参数：`permission_args` 或 `extra_args` 中的 `command(...)` / `unsandboxed(...)` 允许规则（解码 JSON 后检查，`\u` 转义同样被识别）、`always-proceed`、无法读取或无法解析的 `--settings`、相对路径的 `--settings`；
- agy 自己的设置文件（`~/.gemini/antigravity-cli/settings.json`、`~/.gemini/settings.json`、worktree 中的 `.agents/settings.json`、`.gemini/settings.json`）含命令允许规则时，所有 Antigravity 任务。

在「权限」页开启前需要勾选风险确认（服务器端也检查）。开启后实际参数为 `--mode accept-edits --sandbox --settings <白名单>`；白名单以外的命令仍被 agy 拒绝；手动参数在通过开关之后才生效。开启**没有**让 Windows 10 获得沙箱：白名单中的 `python`、`node` 等解释器可以执行任意代码。

每个任务在派发时记录当时的权限约束，任务详情显示的是这份记录（v0.2.0 之前的任务显示按当前配置计算的描述，并标注来源）。

![权限设置](screenshots/09-security.png)

## 6. 配置何时生效

```
Manager 保存 → agents.toml（先备份，再原子替换；保留注释与手工内容）
   ├─ 正在运行的任务：不受影响（CLI 参数在启动时已确定）
   ├─ 已运行的 MCP Server：继续使用启动时加载的配置，直到在 MCP Client 中重新连接
   └─ 新启动的 MCP Server：加载新配置，它派发的新任务使用新参数
```

数据目录与端口的修改需要重启 Manager；已注册 MCP 的 `--data-dir` 需在项目页「更新 MCP 注册」。

## 7. 安全

| 项 | 做法 |
| --- | --- |
| 网络 | 只监听 127.0.0.1 |
| DNS Rebinding | Host 必须是 `127.0.0.1` / `localhost` |
| CSRF | 修改操作均为 POST，带进程级 Token，Origin（或 Referer）必须是 Manager 自己；GET 无副作用 |
| XSS | 模板自动转义；CSP 只允许同源脚本与样式 |
| 命令执行 | 只以参数数组调用 git 与固定的 `register-mcp.ps1`；无任意命令接口 |
| 凭证 | 不读取凭证文件；显示前再次脱敏 |
| 确认 | 删除、卸载、清理、取消、恢复备份需确认；用户级注册与无沙箱执行需勾选确认 |

## 8. 已知限制

- Antigravity IDE 图形界面中的真实调用需要你按 §2 的步骤手动验证；agy CLI 已用同一份用户级与项目级注册真实验证。
- Codex 项目级注册只对已信任的项目生效。
- 配置不热加载，运行中的 MCP Server 需重启。
- 健康检查结果只保存在 Manager 内存中；「剩余额度」列显示各 CLI 自己报告的额度（Codex：5 小时与每周窗口；Kiro：套餐与赠送 credits；Antigravity：每个模型组的每周与 5 小时窗口；CodeBuddy：不支持）。Antigravity 用 `agy usage` 检测登录（不消耗额度，并显示剩余额度）；CodeBuddy 发送一次最小的模型请求，成功结果缓存 1 小时；无法判断时显示"未知"。
- 高级 Agent 选项（`extra_args`、`permission_args`、其他 `options`）只读显示，需手动编辑配置文件；日志目录由数据目录决定。
- 项目级注册文件含本机绝对路径，请加入项目 `.gitignore`。
- `--project` 模式不检查任务仓库是否就是该项目（与 v0.1.0 行为一致）；`--project-from-repository` 模式按仓库精确匹配。
