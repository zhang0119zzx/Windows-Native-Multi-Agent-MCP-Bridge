# AgentBridge 开发任务（Tasks）

状态标记：`[x]` 完成并有测试依据，`[~]` 部分完成（见说明），`[ ]` 未做，`[-]` 不支持 / 不在范围内（原因见说明）。
证据：`docs/agent-compatibility.md`（T1–T12）、`docs/test-report.md`、`docs/evidence/real-e2e-2026-12-02.md`。

## Phase 0 技术可行性验证

- [x] 0.1 本机环境：Windows 10 19044、PowerShell 7.5、Python 3.12.3、Git 2.54、Node 24、uv
- [x] 0.2 Codex CLI：桌面版内置 `codex.exe` 0.171 可用；npm 版 `codex` 当时为 0.46（不兼容，后被更新为 0.173）
- [x] 0.3 Codex `exec --json` 事件流与错误
- [x] 0.4 Codex `mcp list --json` / `-c mcp_servers.<name>.enabled=false` 行为
- [x] 0.5 Kiro CLI 3.8.1 安装（官方脚本已审阅，SHA-256 + 签名校验），可在 Windows 10 原生运行
- [x] 0.6 Antigravity CLI 1.5.22 安装（官方脚本已审阅，SHA-512 + 签名校验）
- [x] 0.6a Kiro CLI 登录（用户完成）
- [x] 0.7 Codex 真实执行、写文件、resume、取消、restricted_exec
- [x] 0.8 Kiro 真实执行、结构化输出、resume、取消、restricted_exec（沙箱）
- [x] 0.8a Antigravity 真实执行、resume、取消；restricted_exec 只在显式开启后可用（无操作系统沙箱）
- [x] 0.9 真实并行：Codex + Antigravity、Kiro + Antigravity、Codex + Kiro
- [x] 0.10 兼容性矩阵（Supervisor 与 Worker 分开）

## Phase 1 MVP

- [x] 1.1–1.9 骨架、配置、模型、状态机、安全、进程、存储、worktree、Adapter 抽象
- [x] 1.10 `adapters/codex.py`：优先使用桌面版 CLI；记录 Agent 声明（`turn.completed` / `turn.failed`）
- [x] 1.11 `adapters/kiro.py`：按真实输出重写解析（ACP 风格 `sessionUpdate`、`runFinished`、`runError`、策略拒绝）；权限档位改为生成 Kiro 配置（deny 优先于用户 allow，`includeMcpJson: false`）；拒绝仓库内的同名配置；restricted_exec 使用 `--sandbox`，并自动授予工具链只读权限
- [x] 1.12 `adapters/antigravity.py`：虚假成功修复；restricted_exec 使用每次运行的 `--settings` 命令白名单；Windows 11 24H2 以下默认拒绝
- [x] 1.13 `scheduler/manager.py`：`get_task_result.outcome` 分为四部分：process / agent / bridge_checks / acceptance；写任务无修改时给出警告
- [x] 1.14 `server.py`：15 个 MCP Tools
- [x] 1.15 集成测试（Mock）+ 1.15a 回放真实输出的回归测试（`test_replay_real_output.py`）
- [x] 1.16 新增 Adapter 无需修改核心逻辑
- [x] 1.17 scripts：install / doctor / register-mcp（Kiro、Codex、Antigravity 项目级）/ uninstall / export_evidence
- [x] 1.18 文档：README、quickstart、AGENTS.md、docs/*
- [x] 1.19 注册：Kiro IDE（本仓库）；Codex、Kiro、Antigravity（独立项目，均为项目级）；Codex 信任两个项目（修改前已备份）
- [x] 1.20 主从互换：Kiro IDE / Kiro CLI / Codex / Antigravity CLI 各自作为 Supervisor 调度其他 Agent（T1–T12）
- [x] 1.21 独立项目复用验证（T10–T12）
- [x] 1.22 restricted_exec 真实测试（Codex、Kiro 有操作系统沙箱；Antigravity 默认拒绝）
- [x] 1.23 真实 worktree 清理（清理前已导出证据）
- [~] 1.24 Antigravity App / IDE 作为 Supervisor：配置文件已支持，未在 GUI 中实际调用（不使用 GUI 自动化）
- [-] 1.25 运行中追加指令：三个 Headless 接口都不支持，明确返回 `capability_not_supported`（Phase 2）

## v0.1.0 收尾（2026-12-02）

- [x] 第三个本地 Checkpoint `ef078d5`（未 Push）
- [~] Codex Worker 回归（最新代码）：health、cancel 通过；read_only、write/resume、restricted_exec 因 ChatGPT 额度耗尽未完成，不计为通过（test-report §2.1）
- [x] 权限描述再次独立审查：代码行为一致，文档 9 处不准确或夸大已修改（test-report §2.1）
- [x] 本地标签 `v0.1.0`
- 下一阶段：`.kiro/specs/agentbridge-manager/`（v0.2.0）

## 已知未解决问题

- [ ] Antigravity restricted_exec 在 Windows 10 上没有操作系统隔离（需要 Windows 11 24H2）
- [ ] Codex Windows 沙箱看不到按用户安装的 Python
- [ ] Kiro 沙箱内 `node --test`（会启动子进程）超时
- [ ] 真实 Agent 的超时只有 Mock 测试
- [ ] 未在非管理员账户下验证

## Phase 2（不在当前迭代）

- [ ] 2.1 ACP Adapter（`kiro-cli acp` / `agy acp`），支持运行中追加指令
- [ ] 2.2 Antigravity 多回合 stdin 会话实现 `send_message`
- [ ] 2.3 任务依赖 / DAG
- [ ] 2.4 独立常驻调度服务 + Streamable HTTP
