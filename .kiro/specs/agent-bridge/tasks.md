# AgentBridge 开发任务（Tasks）

状态标记：`[x]` 完成并有测试依据，`[~]` 已实现但缺真实 CLI 验证，`[ ]` 未开始，`[!]` 阻塞（见说明）。

## Phase 0 技术可行性验证

- [x] 0.1 检查本机环境：Windows 10 19044、PowerShell 7.5、Python 3.12.3、Git 2.54、Node 24、uv（经 pip 安装）
- [x] 0.2 检测 Codex CLI：PATH 上的 npm `codex` 0.46.0 与当前 `~/.codex/config.toml` 不兼容；桌面版内置 `codex.exe` 0.171.0-alpha 可用且已登录
- [x] 0.3 实测 Codex `exec --json` 事件流（thread.started / turn.started / error / turn.failed）与额度耗尽错误
- [x] 0.4 实测 Codex `mcp list --json` 与 `-c mcp_servers.<name>.enabled=false` 行为（未注册名称会报错）
- [!] 0.5 Kiro CLI：未安装（仅 Kiro IDE 1.6.8）。官方 Windows 安装 `irm 'https://cli.kiro.dev/install.ps1' | iex`，官方要求 Windows 11 —— 需用户授权安装并登录
- [!] 0.6 Antigravity CLI：未安装（仅 Antigravity IDE/App）。官方 Windows 安装 `irm https://antigravity.google/cli/install.ps1 | iex` —— 需用户授权安装并登录
- [x] 0.7a Codex 真实取消（运行中 codex.exe 被终止）、真实健康检查、真实额度错误经完整 MCP 管道分类
- [ ] 0.7b Codex 真实成功执行、写文件、Session 恢复（等待额度恢复）
- [ ] 0.8 Kiro / Antigravity 真实验证（依赖 0.5 / 0.6）
- [ ] 0.9 两个真实 Agent 并行执行
- [x] 0.10 输出兼容性矩阵 `docs/agent-compatibility.md`（持续更新）

## Phase 1 MVP

- [x] 1.1 项目骨架：`pyproject.toml`（uv）、`src/agent_bridge`、`.gitignore`、`configs/agents.example.toml`
- [x] 1.2 `config.py`：TOML 加载、默认 Agent、数据目录、限额（R1）
- [x] 1.3 `models.py`：请求/任务/事件/结果/能力模型（R5, R8）
- [x] 1.4 `scheduler/lifecycle.py`：状态机与转换校验（R7）+ 单元测试
- [x] 1.5 `security/permissions.py`：档位、危险参数、脱敏、越界审计、Worker 上下文检测（R3, R13）+ 单元测试
- [x] 1.6 `processes/windows.py`：可执行文件解析、`.cmd` 参数检查、Job Object、进程树终止、UTF-8 行读取（R10）+ 真实进程树测试
- [x] 1.7 `storage/sqlite.py`：WAL、任务/事件/实例表、分页（R15）+ 单元测试
- [x] 1.8 `workspace/git_worktree.py`：仓库检测、worktree、diff、清理（R11, R12）+ 真实 git 测试
- [x] 1.9 `adapters/base.py` + `registry.py`：抽象与 Headless 模板（R2）
- [~] 1.10 `adapters/codex.py`：真实健康检查、真实取消、真实错误分类已验证；成功路径与 resume 待额度恢复后验证
- [~] 1.11 `adapters/kiro.py`：按文档实现；待真实 CLI 验证
- [~] 1.12 `adapters/antigravity.py`：按文档样本测试解析；待真实 CLI 验证
- [x] 1.13 `scheduler/manager.py`：派发、排队、并发、超时、取消、重启恢复（R5–R9, R15）
- [x] 1.14 `server.py`：15 个 MCP Tools、`--supervisor`、stdout 隔离（R17）
- [x] 1.15 集成测试：stdio MCP Server + 假 Agent（Mock）
- [x] 1.16 新增测试 Adapter 无需修改核心逻辑的测试（补充需求 §9）
- [x] 1.17 scripts：`install.ps1`、`doctor.ps1`、`register-mcp.ps1`
- [x] 1.18 文档：README、AGENTS.md（Supervisor 规则）、docs/*（含 test-report.md）
- [x] 1.18a `agent-bridge doctor` / `agent-bridge selftest`（MCP STDIO 连通性自检）
- [ ] 1.19 真实端到端：Codex 作为 Supervisor 派发到 Kiro / Antigravity（依赖 0.5–0.8）
- [ ] 1.20 真实主从互换：Kiro 作为 Supervisor 派发到 Codex（依赖 Codex 额度 + Kiro MCP 注册）

## Phase 2（不在当前迭代）

- [ ] 2.1 ACP Adapter（`kiro-cli acp` / `agy acp`），支持运行中追加指令
- [ ] 2.2 Antigravity `--input-format stream-json` 多回合常驻会话实现 `send_message`
- [ ] 2.3 任务依赖 / DAG
- [ ] 2.4 独立常驻调度服务 + Streamable HTTP
