# AgentBridge 开发任务（Tasks）

状态标记：`[x]` 完成并有测试依据，`[~]` 已实现但缺真实 Agent 验证，`[ ]` 未开始，`[!]` 阻塞（见说明）。
证据见 `docs/agent-compatibility.md`（T1–T9 联调记录）与 `docs/test-report.md`。

## Phase 0 技术可行性验证

- [x] 0.1 检查本机环境：Windows 10 19044、PowerShell 7.5、Python 3.12.3、Git 2.54、Node 24、uv（经 pip 安装）
- [x] 0.2 检测 Codex CLI：PATH 上的 npm `codex` 0.46.0 与当前 `~/.codex/config.toml` 不兼容；桌面版内置 `codex.exe` 0.171.0-alpha 可用且已登录
- [x] 0.3 实测 Codex `exec --json` 事件流与额度耗尽错误
- [x] 0.4 实测 Codex `mcp list --json` 与 `-c mcp_servers.<name>.enabled=false` 行为（未注册名称会报错）
- [x] 0.5 安装 Kiro CLI 3.8.1（官方脚本已审阅；MSI SHA-256 与 manifest 一致，签名 Amazon Web Services, Inc.）；在 Windows 10 21H2 上原生运行（version / whoami / diagnostic / headless 启动与 `runError`）
- [x] 0.6 安装 Antigravity CLI 1.5.22（官方脚本已审阅；SHA-512 一致，签名 Google LLC）；复用 Antigravity 账户，无需单独登录
- [!] 0.6a Kiro CLI 登录：需要用户执行 `kiro-cli login`（不共享 Kiro IDE 登录）
- [x] 0.7 Codex 真实成功执行、写文件、Session Resume、运行中取消（T1–T3 + pytest real_agent 4/4）
- [x] 0.8a Antigravity 真实执行、写文件、Resume、取消（T4 + pytest real_agent 4/4）
- [!] 0.8b Kiro 真实执行、Resume、取消、`--trust-tools` 名称确认（依赖 0.6a）
- [x] 0.9 两个真实 Agent 并行执行（T5 + `test_real_parallel_write_isolation`：Codex + Antigravity）
- [x] 0.10 兼容性矩阵 `docs/agent-compatibility.md`（区分 Supervisor 兼容性与 Worker 兼容性）

## Phase 1 MVP

- [x] 1.1 项目骨架：`pyproject.toml`（uv）、`src/agent_bridge`、`.gitignore`、`configs/agents.example.toml`
- [x] 1.2 `config.py`：TOML 加载、默认 Agent、数据目录、限额（R1）
- [x] 1.3 `models.py`：请求/任务/事件/结果/能力模型（R5, R8）
- [x] 1.4 `scheduler/lifecycle.py`：状态机与转换校验（R7）+ 单元测试
- [x] 1.5 `security/permissions.py`：档位、危险参数、脱敏、越界审计、Worker 上下文检测（R3, R13）+ 单元测试
- [x] 1.6 `processes/windows.py`：可执行文件解析、`.cmd` 参数检查、Job Object、进程树终止、UTF-8 行读取（R10）+ 真实进程树测试
- [x] 1.7 `storage/sqlite.py`：WAL、任务/事件/实例表、分页（R15）+ 单元测试
- [x] 1.8 `workspace/git_worktree.py`：仓库检测、worktree、diff、清理（R11, R12）+ 真实 git 测试
- [x] 1.9 `adapters/base.py` + `registry.py`：抽象与 Headless 模板（R2）；未配置路径时回退官方安装位置
- [x] 1.10 `adapters/codex.py`：真实验证（执行、写文件、resume、取消、错误分类、防递归在 Worker 目录检测）
- [~] 1.11 `adapters/kiro.py`：真实验证未登录 `runError` → `auth_required`；成功路径待 0.6a
- [x] 1.12 `adapters/antigravity.py`：真实验证；修复联调发现的问题（被拒命令后误报成功、`--disable-slash-commands` 使 `--mode` 失效、`error_message` 步骤、stderr `AGY_ERROR`）
- [x] 1.13 `scheduler/manager.py`：派发、排队、并发、超时、取消、重启恢复（R5–R9, R15）
- [x] 1.14 `server.py`：15 个 MCP Tools、`--supervisor`、stdout 隔离（R17）
- [x] 1.15 集成测试：stdio MCP Server + 假 Agent（Mock）
- [x] 1.16 新增测试 Adapter 无需修改核心逻辑的测试（补充需求 §9）
- [x] 1.17 scripts：`install.ps1`、`doctor.ps1`、`register-mcp.ps1`（新增 Codex 项目级 `.codex/config.toml` 注册，备份 + 只改 agent-bridge 表）
- [x] 1.18 文档：README、AGENTS.md、docs/*（新增 `docs/mcp-clients.md`）
- [x] 1.18a `agent-bridge doctor` / `agent-bridge selftest`
- [x] 1.19a 注册：Kiro IDE 项目级 `.kiro/settings/mcp.json`、Codex 项目级 `.codex/config.toml`（本仓库，均 gitignore）；Codex 信任本项目（用户级配置修改前已备份）
- [x] 1.19b 真实端到端：Kiro IDE 作为 Supervisor → Codex（T1–T3）、→ Antigravity（T4）、并行 Codex + Antigravity（T5）
- [x] 1.19c 真实端到端：Codex 作为 Supervisor → Antigravity（T6，`test_real_codex_supervisor`）
- [!] 1.19d 真实端到端：Codex 作为 Supervisor → Kiro + Antigravity（依赖 0.6a）
- [x] 1.20 真实主从互换：Kiro 作为 Supervisor 调度 Codex（T1），Codex 作为 Supervisor 调度 Antigravity（T6）
- [ ] 1.21 Antigravity 作为 Supervisor（本轮未授权注册）
- [ ] 1.22 `restricted_exec` 档位真实验证（Kiro Windows 沙箱需管理员 `/sandbox setup`）

## Phase 2（不在当前迭代）

- [ ] 2.1 ACP Adapter（`kiro-cli acp` / `agy acp`），支持运行中追加指令
- [ ] 2.2 Antigravity `--input-format stream-json` 多回合常驻会话实现 `send_message`
- [ ] 2.3 任务依赖 / DAG
- [ ] 2.4 独立常驻调度服务 + Streamable HTTP
