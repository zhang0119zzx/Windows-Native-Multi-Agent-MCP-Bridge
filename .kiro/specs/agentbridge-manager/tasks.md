# AgentBridge Manager 开发任务（v0.2.0）

状态标记：`[x]` 完成并有测试依据，`[~]` 部分完成（见说明），`[ ]` 未做，`[-]` 不做（原因见说明）。
证据：`docs/test-report.md`（v0.2.0 节）。

## 0. v0.1.0 收尾

- [x] 0.1 第三个本地 Checkpoint `ef078d5`（未 Push）
- [x] 0.2 Codex Worker 回归：在 v0.1.0 代码上 read_only、write/resume、restricted_exec 因额度耗尽未完成；额度恢复后在 v0.2.0 代码上 5 项全部通过（`v0.1.0` 标签本身未重跑）
- [x] 0.3 权限描述再次独立审查（Antigravity Worker，read_only）：代码一致；文档 9 处不准确或夸大，已修改
- [x] 0.4 测试报告、兼容性矩阵、任务列表已更新
- [x] 0.5 本地标签 `v0.1.0`（`f60d945`）

## 1. 第一阶段：核心配置管理

- [x] 1.1 配置模型：`[projects.<id>]`、`[manager]`、`parse_config_text`、`config_digest`
- [x] 1.2 MCP Server：`--project`；`worker_not_allowed`、项目默认权限、`project_not_configured`、`supervisor_mismatch`；`list_agents` / `health_check` 报告项目
- [x] 1.3 `instances` 表登记 `project`、`config_path`、`config_digest`（含 v2 → v3 迁移）
- [x] 1.4 Adapter 声明：`mcp_client`、`sandbox_info()`、`security_options()`
- [x] 1.5 `register-mcp.ps1`：`-Project`、原子写入、保留日期字符串（pwsh 7.5+ 与 5.1 均测试）
- [x] 1.6 `manager/config_store.py`
- [x] 1.7 `manager/registration.py`（含 Codex 信任状态只读显示）
- [x] 1.8 `manager/app.py`：Host / Origin / CSRF / CSP；布局与导航
- [x] 1.9 Agents 页面
- [x] 1.10 Projects 页面（含 Supervisor Prompt、注册状态与实际启动参数）
- [x] 1.11 Security 页面（含 Antigravity 无沙箱执行开关与确认）
- [x] 1.12 Settings 页面（保存、重新加载、恢复默认、备份、从备份恢复）

## 2. 第二阶段：基础任务监控

- [x] 2.1 Overview
- [x] 2.2 Tasks 列表、筛选、分页、可选 5 秒自动刷新
- [x] 2.3 任务详情：四部分 Outcome、日志（事件 / stdout / stderr）、修改文件、Diff
- [x] 2.4 跨实例取消（复用 `TaskManager.cancel`）、安全清理（不提供 force；未合并分支不删）

## 3. 第三阶段：交付与验收

- [x] 3.1 Mock 测试：新增 56 个，共 148 passed
- [x] 3.2 真实 MCP 注册：Kiro（`kiro-cli mcp list` + 注册命令真实启动）、Codex（`codex mcp list --json` + 注册命令真实启动）
- [~] 3.2a Antigravity CLI 作为 Supervisor 的项目级注册：只有脚本往返测试，未用真实 agy 会话加载
- [x] 3.3 真实 Antigravity restricted_exec：关闭 → 拒绝；开启 → 白名单命令执行成功、`whoami` 被拒；关闭 → 拒绝
- [x] 3.4 原有核心回归（Kiro + Antigravity 11 passed）
- [x] 3.4a Codex 核心回归（v0.2.0 代码）：5 passed，并行测试需两个 Agent 而跳过
- [x] 3.5 `agent-bridge manager`、`scripts\start-manager.ps1`、`scripts\create-manager-shortcut.ps1`（已创建并删除验证）
- [x] 3.6 文档：`docs/manager.md`、README、configuration、mcp-clients、architecture、troubleshooting、test-report、compatibility
- [x] 3.7 界面截图 `docs/screenshots/`
- [x] 3.8 版本号 0.2.0

## 不做（YAGNI）

- [-] 配置热加载：需要改调度核心；改为提示重启并显示哪些实例使用旧配置
- [-] 用户级 MCP 注册的图形化操作：默认项目级；用户级仍用脚本
- [-] 高级 Agent 选项（extra_args / permission_args / 其他 options）的编辑：只读显示，避免误操作
- [-] 日志目录单独配置：现有配置不支持，只读显示
