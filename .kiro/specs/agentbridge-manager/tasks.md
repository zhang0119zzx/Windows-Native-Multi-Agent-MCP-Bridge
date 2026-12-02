# AgentBridge Manager 开发任务（v0.2.0）

状态标记：`[x]` 完成并有测试依据，`[~]` 部分完成（见说明），`[ ]` 未做，`[-]` 不做（原因见说明）。
证据：`docs/test-report.md`（v0.2.0 节与"最终验收"节）。

## 0. v0.1.0 收尾

- [x] 0.1 第三个本地 Checkpoint `ef078d5`（未 Push）
- [x] 0.2 Codex Worker 回归：v0.1.0 代码上因额度耗尽未完成；v0.2.0 代码上全部通过（`v0.1.0` 标签本身未重跑）
- [x] 0.3 权限描述再次独立审查：文档 9 处不准确或夸大，已修改
- [x] 0.4 测试报告、兼容性矩阵、任务列表已更新
- [x] 0.5 本地标签 `v0.1.0`（`f60d945`）

## 1. 第一阶段：核心配置管理

- [x] 1.1 配置模型：`[projects.<id>]`、`[manager]`、`parse_config_text`、`config_digest`
- [x] 1.2 MCP Server：`--project`；`worker_not_allowed`、项目默认权限、`project_not_configured`、`supervisor_mismatch`
- [x] 1.3 `instances` 表登记 `project`、`config_path`、`config_digest`（含 v2 → v3 迁移）
- [x] 1.4 Adapter 声明：`mcp_client`、`sandbox_info()`、`security_options()`
- [x] 1.5 `register-mcp.ps1`：`-Project`、`-ByRepository`、原子写入、写入符号链接目标、保留日期字符串
- [x] 1.6 `manager/config_store.py`
- [x] 1.7 `manager/registration.py`（项目级 + Antigravity 用户级；Codex 信任状态只读）
- [x] 1.8 `manager/app.py`：Host / Origin / CSRF / CSP
- [x] 1.9 Agents　1.10 Projects　1.11 Security　1.12 Settings

## 2. 第二阶段：基础任务监控

- [x] 2.1 Overview　2.2 Tasks 列表　2.3 任务详情　2.4 跨实例取消与安全清理

## 3. 第三阶段：交付与验收

- [x] 3.1 Mock 测试（172 passed）
- [x] 3.2 真实 MCP 注册：Kiro、Codex、Antigravity CLI（项目级与用户级），注册的命令均由真实 Client 或真实 MCP STDIO 启动并调用工具
- [x] 3.3 真实 Antigravity restricted_exec：关闭 → 拒绝；开启 → 执行；关闭 → 拒绝
- [x] 3.4 原有核心回归：Codex、Kiro、Antigravity
- [x] 3.5 `agent-bridge manager`、`start-manager.ps1`、桌面快捷方式（已为真实配置创建）
- [x] 3.6 文档与新手教程（quickstart §0）
- [x] 3.7 界面截图
- [x] 3.8 版本号 0.2.0

## 4. 冻结前的检查与修正

- [x] 4.1 retry / resume / send_message / dispatch_batch 按当前配置重新检查（未发现绕过；resume 补充仓库范围检查）
- [x] 4.2 Antigravity 无沙箱门控不可被手动参数、转义、设置文件绕过；`describe_enforcement` 与行为一致，派发时记录
- [x] 4.3 Antigravity App/IDE 用户级注册（`--project-from-repository`，勾选确认，备份，不破坏链接）
- [~] 4.3a Antigravity IDE 图形界面中的真实调用：需要用户按 docs/manager.md §2 手动验证
- [x] 4.4 Antigravity CLI 作为 Supervisor 的真实工具调用
- [x] 4.5 Manager 操作真实 agents.toml（逐字节保留原设置）
- [x] 4.6 无沙箱执行保持默认关闭
- [x] 4.7 正式桌面快捷方式
- [x] 4.8 演示 worktree：先保存证据，再清理
- [x] 4.9 独立审查（12 项发现已处理）与最终回归

## 不做（YAGNI）

- [-] 配置热加载　- [-] Kiro / Codex 用户级注册的图形化操作（它们的桌面客户端支持项目级）　- [-] 高级 Agent 选项编辑　- [-] 日志目录单独配置
