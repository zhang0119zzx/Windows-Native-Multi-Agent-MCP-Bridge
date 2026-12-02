# AgentBridge 轻量化通用性补充需求

本文件是对最初版本《Windows Native Multi-Agent MCP Bridge》项目开发任务书的补充及修订。如存在冲突，以本文件为准。

## 1. 项目定位

本项目仍然定位为一个轻量级、Windows 原生运行的 Multi-Agent MCP Bridge，而不是复杂的通用 Multi-Agent Orchestration Framework。

核心目标保持不变：

- 不依赖 Computer Use、GUI 自动化、WSL 或 tmux。
- 通过 MCP 实现 Agent 之间的任务委派。
- 通过 Headless CLI 或官方程序化接口调用 Worker。
- 支持任务并行执行、状态查询、结果回收和工作区隔离。

本次补充仅解决 Agent 类型、数量和主从角色不能被硬编码的问题，不引入其他不必要的架构复杂度。

## 2. Agent 类型及数量不固定

Codex、Kiro 和 Antigravity 是首批支持的 Agent，而不是系统唯一支持的 Agent。

要求：

- 使用统一的 BaseAgentAdapter 接口。
- 保留简单的 Agent Registry。
- 通过配置文件注册、启用或禁用 Agent。
- 使用字符串作为 Agent ID，不使用固定的 Agent 产品枚举。
- 支持任意配置数量的 Agent，并受实际资源及并发限制约束。
- 新增其他 Agent 时，原则上只需要增加对应的 Adapter、注册代码及配置文件。
- 不应修改 MCP Tool、任务调度器、任务生命周期等核心逻辑。

不要求实现独立插件包、自动插件发现或复杂的插件管理系统。

## 3. 主从角色不固定

不得将 Codex 硬编码为 Supervisor，也不得将 Kiro 和 Antigravity 硬编码为 Worker。

任何具备标准 MCP Client 能力、必要工具调用能力且经过授权的 Agent，均可以作为 Supervisor。

任何已注册且具备相应 Adapter 的 Agent，均可以作为 Worker。

Supervisor 角色由用户当前选择的主 Agent 及其 MCP 连接配置决定。

允许以下组合：

- Codex 作为主 Agent，Kiro 和 Antigravity 作为 Worker。
- Kiro 作为主 Agent，Codex 和 Antigravity 作为 Worker。
- Antigravity 作为主 Agent，Codex 和 Kiro 作为 Worker。
- 其他兼容 MCP 的 Agent 作为主 Agent。
- 其他已接入的 Agent 作为 Worker。
- 一个 Supervisor 调度一个或多个 Worker。

不要求实现运行过程中自动切换 Supervisor，也不要求实现多级 Supervisor 或递归任务委派。

用户在启动或配置协作环境时选择主 Agent 即可。

应防止 Supervisor 将任务派发给自身，以及 Worker 未经授权进行递归任务委派。Supervisor 身份应来自用户配置的可信启动参数，而不是由普通任务请求自行声明。

## 4. 保持简单的 Adapter 架构

继续采用原方案中的 Adapter Pattern。

建议目录结构：

```
agent_bridge/
├── server.py
├── config.py
├── models.py
├── adapters/
│   ├── base.py
│   ├── registry.py
│   ├── codex.py
│   ├── kiro.py
│   └── antigravity.py
├── scheduler/
├── processes/
├── sessions/
├── workspace/
├── storage/
├── security/
└── logging/
```

所有 Agent Adapter 遵循统一接口。

各 Adapter 内部自行处理对应 Agent 的：

- CLI 命令参数。
- 结构化输出解析。
- 会话管理。
- 权限控制。
- 执行状态。
- 任务取消。
- 错误处理。

不需要额外将 Provider 与 Transport 拆分为两套独立的抽象体系。

如果未来需要接入其他 Agent，只需要实现新的 Adapter，并将其注册到 Agent Registry。

## 5. 配置驱动

配置文件示例：

```
[bridge]
max_concurrent_tasks = 3
default_timeout_seconds = 1800

[agents.codex]
enabled = true
adapter = "codex"
executable = "codex"
max_concurrent_tasks = 1

[agents.kiro]
enabled = true
adapter = "kiro"
executable = "kiro-cli"
max_concurrent_tasks = 1

[agents.antigravity]
enabled = true
adapter = "antigravity"
executable = "agy"
max_concurrent_tasks = 1

[workspace]
mode = "git_worktree"
auto_cleanup = false

[security]
default_permission_profile = "read_only"
allow_recursive_dispatch = false
allow_auto_push = false
allow_auto_merge = false
```

配置文件不得要求固定的 Agent 类型及数量。

允许新增其他 Adapter 对应的 Agent 配置。

Supervisor 不在全局配置中永久绑定，而是通过 MCP Server 的启动参数或独立的客户端配置指定。

例如，MCP Server 可以设计为接受：

```
python -m agent_bridge.server --supervisor codex
```

或者：

```
python -m agent_bridge.server --supervisor kiro
```

以上命令是建议实现的启动接口，而不是现有命令。

不同主 Agent 可以使用同一套 AgentBridge 程序及 Agent 配置文件。

## 6. 基础能力检测

不同 Agent 支持的功能可能不同。

Adapter 只需要提供简单的能力描述，例如：

- 是否可用。
- 是否支持非交互式执行。
- 是否支持结构化输出。
- 是否支持会话恢复。
- 是否支持任务取消。
- 是否支持运行中追加指令。

list_agents 可以返回这些基本信息，供 Supervisor 判断如何使用 Worker。

如果某个 Agent 不支持某项功能，应返回明确错误。

不需要开发独立的能力发现引擎、智能路由引擎或自动 Agent 选择算法。

Worker 的选择由 Supervisor 决定。

## 7. MCP 接口

继续使用原任务书中的 MCP Tools。

包括：

- list_agents
- health_check
- dispatch_task
- dispatch_batch
- list_tasks
- get_task_status
- get_task_result
- get_task_logs
- wait_tasks
- cancel_task
- get_task_diff
- resume_task
- send_message
- retry_task
- cleanup_workspace

所有涉及 Agent 的工具参数统一使用 Agent ID，不得使用固定产品枚举。

不需要新增复杂的 Provider 管理、Transport 管理或 Workflow 管理接口。

## 8. 明确不在当前开发范围内的功能

为避免过度设计，当前版本不需要实现：

- 独立插件包及自动插件发现机制。
- Provider 与 Transport 双层抽象。
- 多级 Supervisor。
- 递归 Agent 调度。
- DAG Workflow Engine。
- Event Bus。
- A2A 协议。
- 分布式 Agent 调度。
- 远程 Agent 执行。
- 自动 Agent 能力匹配及智能路由。
- Web Dashboard。
- Linux 或 macOS 适配。

除本补充文件明确修改的内容外，最初版本项目开发任务书中的其他需求继续有效。

## 9. 补充验收标准

- 未安装部分 Agent 时，AgentBridge 仍然可以正常启动。
- Agent 类型及数量不被硬编码。
- 可以通过配置启用或禁用不同 Agent。
- 任意兼容的 MCP Client Agent 可以作为 Supervisor。
- 任意已注册且可用的 Agent 可以作为 Worker。
- 可以支持一主一从及一主多从。
- 可以使用 Codex 作为 Supervisor。
- 可以使用 Kiro 或 Antigravity 作为 Supervisor，并完成至少一种真实的主从角色互换测试。
- 新增一个测试 Adapter 不需要修改 Scheduler 或 MCP Tool 的核心逻辑。
- 不支持某项可选能力的 Agent 不会影响系统其他功能。
- 不允许未经授权的递归委派。
- 不引入与当前目标无关的复杂架构。

## 10. 开发要求

请根据上述补充需求，修订 requirements.md、design.md 和 tasks.md。

继续按照最初项目任务书推进技术验证、MVP 开发及真实端到端测试。

遵循 KISS、YAGNI 和适度的接口抽象原则。

最终目标是构建一个简单、稳定、实用、低开销且容易扩展的 Windows Native MCP Agent Bridge，而不是构建一个面面俱到的 Agent 编排平台。