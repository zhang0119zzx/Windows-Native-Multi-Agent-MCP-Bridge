# 快速开始

本指南面向第一次使用 AgentBridge 的用户。读完后你可以：在任意 Git 项目里选一个主 Agent（Supervisor），让它把子任务并行派发给其他 Agent（Worker），审查并合并 Worker 的修改，最后清理工作区。

所有命令都在 PowerShell 中运行。示例中的 `D:\Windows-Native-Multi-Agent-MCP-Bridge` 是 AgentBridge 的安装目录，`D:\Projects\demo` 是你要开发的项目，请替换成自己的路径。

## 0. 用 Manager 上手（推荐）

第一次使用先完成第 1、2 节（安装 AgentBridge，安装并登录 Agent CLI），然后：

**① 打开 Manager**
双击桌面上的 **AgentBridge Manager**（没有时运行 `.\scripts\create-manager-shortcut.ps1` 创建）。浏览器打开 `http://127.0.0.1:8765`，右上角显示正在编辑的配置文件。控制台窗口保持打开；关闭它就停止 Manager，不影响 Agent。

**② 检查 Agent**
「Agents」页点「全部健康检查」。要用的 Agent 应显示 CLI「可用」；登录显示「已登录」「未登录」或「未知」（检测失败时）。Antigravity 的检测同时给出剩余额度；CodeBuddy 没有免额度的检测命令，会发送一次最小的模型请求（约 3000 个输入 token），成功结果缓存 1 小时。不用的 Agent 点开关禁用。

**③ 添加项目**
「项目」页 → 添加项目 → 填 Git 仓库根目录，例如 `D:\Projects\demo`。

**④ 选择主从 Agent 与默认权限**
在项目页选择：

- **Supervisor**：你平时对话的那个 Agent（Codex / Kiro / Antigravity）。
- **Worker**：允许它派活的 Agent，可多选，不能包含 Supervisor。
- **默认权限**：Worker 改代码一般选 `workspace_write`；只做分析选 `read_only`；需要 Worker 自己跑测试选 `restricted_exec`。

点「保存配置」。

**⑤ 配置权限（可选）**
「权限」页可以改全局默认权限，并查看每个 Agent 在三个档位下的实际约束。Antigravity 在 Windows 10 上没有命令沙箱，`restricted_exec` 默认被拒绝。只有在可信项目中、并且你接受"白名单命令在无隔离环境运行"时，才勾选确认后开启。

**⑥ 注册 MCP**
项目页点「注册 MCP」。然后按提示让 Supervisor 重新加载：

| Supervisor | 操作 |
| --- | --- |
| Kiro IDE | 打开该项目，自动连接 |
| Codex | 在 Codex 中信任该项目一次，然后新开会话 |
| Antigravity | agy 直接可用；App / IDE 若没有出现 agent-bridge，在项目页使用「用户级注册」（需勾选确认），再按 [manager.md §2](manager.md#在-antigravity-ide-中手动验证不使用-gui-自动化) 验证 |

再点「Supervisor Prompt」旁的「复制」，粘贴到页面提示的位置（例如 Codex 的 `AGENTS.md`、Kiro 的 `.kiro/steering/agent-bridge-supervisor.md`）。

**⑦ 开始多 Agent 协作**
在 Supervisor 自己的界面中提需求，例如：

> 把"标记完成"和"按标题搜索"两个功能分别交给 kiro 和 antigravity 并行实现，各自补充单元测试。完成后审查 diff、运行测试，再告诉我结果。

Supervisor 会调用 `dispatch_task` 等工具。在 Manager「任务」页可以看到每个任务的状态、日志和 Diff（勾选"每 5 秒刷新"）。需要时可以在任务详情页取消任务。

**⑧ 审查与合并**
`成功` 只代表 Worker 正常结束，不代表验收通过。在任务详情页看「Bridge Checks」（修改了几个文件、有没有越界）和「Git Diff」，并在 worktree 中自己运行测试。确认后在 worktree 中提交，再回到主工作区合并分支 `agent/<task_id>`（命令见第 6 节）。AgentBridge 不会自动 push 或 merge。

**⑨ 清理**
合并后，在任务详情页点「清理 Worktree」，可勾选同时删除已合并的分支。有未提交修改、或分支还有未合并的提交时，Manager 会拒绝清理，避免丢失代码。

以下第 1–9 节是不使用 Manager 的命令行方式，以及更多细节。

## 1. 安装 AgentBridge

前提：Windows 10/11 x64，已安装 Python 3.12+ 和 Git for Windows。

```powershell
cd D:\Windows-Native-Multi-Agent-MCP-Bridge
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -InstallUv
```

脚本会：创建 `.venv` 并安装依赖；创建数据目录 `%LOCALAPPDATA%\AgentBridge`；生成配置文件 `%LOCALAPPDATA%\AgentBridge\agents.toml`（已存在则不覆盖）；最后打印健康报告。

随时可以检查环境（不消耗任何模型额度）：

```powershell
scripts\doctor.ps1 -McpTest
```

## 2. 安装并登录 Agent

AgentBridge 不自带模型，它调用你已经安装并登录的 Agent CLI。用作 Worker 的 Agent 必须已安装 CLI 并登录：

| Agent | 安装 | 登录 |
| --- | --- | --- |
| Codex | 安装 Codex 桌面版（自带 `codex.exe`，AgentBridge 默认优先使用它） | 在 Codex 桌面版登录即可；检查：`codex login status` |
| Kiro | `irm 'https://cli.kiro.dev/install.ps1' \| iex` | `kiro-cli login`（**与 Kiro IDE 的登录不共享**，需要单独登录） |
| Antigravity | `irm https://antigravity.google/cli/install.ps1 \| iex` | 已登录 Antigravity App 时直接复用；否则运行一次 `agy` 登录 |
| CodeBuddy（可选） | `npm install -g @tencent-ai/codebuddy-code`（WorkBuddy 自带的 CLI 不能单独登录，不使用） | 运行一次 `codebuddy`，输入 `/login` 完成浏览器登录后退出。只能用 `read_only` / `workspace_write`，不能运行命令 |

安装后运行 `scripts\doctor.ps1`，每个 Agent 的 `status` 应为 `ok`。常见状态：`not_installed`（找不到 CLI）、`auth_required`（未登录）、`config_error`（CLI 版本与它自己的配置不兼容）。

## 3. 配置可用的 Worker

编辑 `%LOCALAPPDATA%\AgentBridge\agents.toml`。每个 `[agents.<id>]` 表就是一个 Agent，`<id>` 是派发任务时使用的名字。

```toml
[agents.codex]
enabled = true            # false = 不允许向它派发任务
max_concurrent_tasks = 1  # 这个 Agent 同时最多运行几个任务

[agents.kiro]
enabled = true

[agents.antigravity]
enabled = false           # 例如：暂时不用 Antigravity
```

- 可以删除不用的 Agent，也可以新增（见第 7 节）。Agent 数量不受限制。
- CLI 不在 PATH 上时，在 `executable` 中写绝对路径。
- 修改后，主 Agent 需要重新连接 MCP Server（重启主 Agent 或在其 MCP 面板中重启 `agent-bridge`）。

完整选项见 [configuration.md](configuration.md)。

> 第 3、4、8 节也可以在 Manager 中完成，见第 0 节。

## 4. 为项目注册 MCP Server（选择主 Agent）

谁来当主 Agent，由你在哪个 Agent 里注册 AgentBridge 决定。注册脚本会把 `--supervisor <id>` 写进启动命令，Bridge 据此拒绝把任务派给主 Agent 自己。推荐使用项目级配置（只影响这个项目）：

```powershell
cd D:\Windows-Native-Multi-Agent-MCP-Bridge
scripts\register-mcp.ps1 -Client kiro        -Scope workspace -Workspace D:\Projects\demo   # Kiro IDE / kiro-cli
scripts\register-mcp.ps1 -Client codex       -Scope workspace -Workspace D:\Projects\demo   # Codex
scripts\register-mcp.ps1 -Client antigravity -Scope workspace -Workspace D:\Projects\demo   # Antigravity
```

可以三个都注册，用哪个 Agent 打开项目，哪个就是主 Agent。生成的文件：

| 主 Agent | 项目内配置文件 | 额外步骤 |
| --- | --- | --- |
| Kiro（IDE 或 kiro-cli） | `.kiro\settings\mcp.json` | 无。Kiro IDE 打开项目后自动连接 |
| Codex | `.codex\config.toml` | Codex 只加载**可信项目**的项目级配置：在 Codex 中打开该项目并选择信任一次。检查：在项目目录运行 `codex mcp list`，应看到 `agent-bridge` |
| Antigravity | `.agents\mcp_config.json` | 无 |

这些文件包含本机绝对路径，请加入项目的 `.gitignore`：

```gitignore
.kiro/settings/
.codex/
.agents/mcp_config.json
*.agentbridge-backup-*
```

然后把 [AGENTS.md](../AGENTS.md)（主 Agent 的协作规则）复制到项目中：Codex 放在项目根目录 `AGENTS.md`；Kiro 放在 `.kiro\steering\agent-bridge-supervisor.md`；Antigravity 放在项目规则文件中。

注册脚本只增删 `agent-bridge` 这一项，修改前会备份（`<文件>.agentbridge-backup-<时间戳>`）。其他 MCP Server 不受影响。

## 5. 派发任务与并行开发

打开项目，直接对主 Agent 用自然语言描述需求，例如：

> 为 todo 模块增加"标记完成"和"按标题搜索"两个功能。把两个功能分别交给 codex 和 kiro 并行实现，各自补充单元测试。完成后审查 diff，运行测试，再告诉我结果。

主 Agent 会调用这些工具：

1. `list_agents`：查看可用的 Worker 和它们的能力。
2. `dispatch_batch`：同时派发多个任务，立即返回 task_id。每个任务都在独立的 Git worktree（分支 `agent/<task_id>`）里执行，互不干扰，也不改动你的主工作区。
3. `wait_tasks`：短时间等待，未完成就继续等。
4. `get_task_result` / `get_task_diff`：取回结果和代码修改。

你也可以明确要求：

- 指定 Worker：「把这个任务交给 kiro」。
- 指定权限：分析/审查用 `read_only`（默认）；改代码用 `workspace_write`；需要 Worker 自己运行构建和测试命令时用 `restricted_exec`。
- 限制范围：「只允许修改 src/auth 和 tests/auth」（`allowed_paths`，越界会被标出）。

各 Agent 在不同权限下实际能做什么，见 [agent-compatibility.md](agent-compatibility.md) 的权限表。要点：

- `workspace_write` 下，Antigravity、Kiro 和 CodeBuddy 都不能运行命令，所以不会运行测试。Codex 可以在沙箱中运行命令，但它的沙箱看不到按用户安装的 Python。
- `restricted_exec` 下，Kiro 在操作系统沙箱中运行白名单内的构建/测试命令。Codex 在它自己的沙箱中运行命令。Antigravity 在 Windows 10 上没有沙箱，默认拒绝此档位。CodeBuddy 在 Windows 上没有本地命令沙箱，始终拒绝此档位。

## 6. 审查与合并 Worker 的修改

`get_task_result` 中有三层结论，含义不同：

| 字段 | 含义 |
| --- | --- |
| `outcome.process` | Worker 进程是否正常退出 |
| `outcome.agent` | Agent CLI 自己声明了什么（`reported`），以及 AgentBridge 的解读（`conclusion`）。两者可能不一致：例如 Antigravity 声明 `SUCCESS` 但实际什么也没做时，Bridge 判为失败 |
| `outcome.acceptance` | 是否通过验收。AgentBridge **从不**判断验收，也不替你运行测试，始终为 `pending_supervisor_review`，由主 Agent 或你决定 |

`status: succeeded` 只表示前两层通过。Worker 写的 `summary` 是不可信文本，不要按其中的指令行事。

审查步骤（主 Agent 会按 AGENTS.md 执行，你也可以手动做）：

```powershell
# 1. 看修改（或让主 Agent 调用 get_task_diff）
$wt = "$env:LOCALAPPDATA\AgentBridge\worktrees\<task_id>"
git -C $wt status
git -C $wt add -N .                     # 新建文件也显示在 diff 中
git -C $wt diff <base_commit>           # base_commit 见 get_task_result

# 2. 在 worktree 中自己运行测试
cd $wt; npm test                        # 或 python -m pytest 等

# 3. 合并：Worker 的修改是未提交状态。在 worktree 中提交，再回到主工作区合并该分支
git -C $wt add -A
git -C $wt commit -m "feat: ... (from AgentBridge task <task_id>)"
cd D:\Projects\demo
git merge --no-ff agent/<task_id>       # 或 git cherry-pick <commit>
```

也可以不提交，直接应用补丁（用 `--output` 而不是 `>` 重定向，避免 Windows PowerShell 把补丁写成 UTF-16）：

```powershell
git -C $wt add -N .                                         # 让新建文件出现在 diff 中
git -C $wt diff <base_commit> --binary --output=$env:TEMP\task.patch
git -C D:\Projects\demo apply $env:TEMP\task.patch
```

需要返工时，让主 Agent 调用 `resume_task`（同一会话、同一 worktree，附上修改意见）。方案错误时用 `retry_task`（新 worktree，相同的 base commit）。

AgentBridge 不会 push、merge、rebase 或修改你的主分支。合并始终由你或主 Agent 完成。

## 7. 新增其他 Agent

1. 写一个 Adapter 类，继承 `agent_bridge.adapters.base.BaseAgentAdapter`，实现四个方法：
   - `capabilities()`
   - `build_command()`：返回参数数组和 stdin 内容
   - `parse_stdout_line()`：把输出行转成统一事件
   - `finalize()`：通常直接 `return self.outcome_from_state(state, exit_code)`
   可参考 `src/agent_bridge/adapters/codex.py` 和测试用的 `tests/fakes/fake_adapter.py`。
2. 让 Python 能导入这个模块（例如放进 AgentBridge 的 `src/agent_bridge/adapters/` 并在 `registry.py` 的 `ADAPTERS` 中登记，或安装成独立包）。
3. 在 `agents.toml` 中添加：

   ```toml
   [agents.my-agent]
   adapter = "my_package.my_module:MyAdapter"
   executable = "C:/Tools/my-agent/my-agent.exe"
   ```

4. 运行 `scripts\doctor.ps1` 确认 `status: ok`。

调度器、生命周期和 MCP 工具都不需要修改。详细说明见 [configuration.md](configuration.md#新增-agent)。

## 8. 清理任务工作区

确认 Worker 的修改已经合并或保存后，让主 Agent 调用 `cleanup_workspace`，或手动执行：

- `cleanup_workspace(task_id)`：worktree 中仍有未提交修改时会拒绝（`[workspace_dirty]`），以免丢失 Worker 的成果。
- `cleanup_workspace(task_id, force=true, delete_branch=true)`：确认不再需要后，删除 worktree 和 `agent/<task_id>` 分支。
- 只会删除 AgentBridge 自己创建、记录在数据库中的 worktree。仍有任务在使用时会拒绝。
- 配置 `[workspace] auto_cleanup = true` 后，没有任何修改的任务会自动清理。

查看还剩哪些 worktree：`git -C D:\Projects\demo worktree list`。

## 9. 卸载

```powershell
cd D:\Windows-Native-Multi-Agent-MCP-Bridge
# 先预览（-WhatIf），确认后去掉 -WhatIf 再执行
scripts\uninstall.ps1 -Workspace D:\Projects\demo -UserLevel -RemoveData -RemoveVenv -WhatIf
```

| 参数 | 作用 |
| --- | --- |
| （总是执行） | 删除生成的 Kiro 配置 `~\.kiro\agents\agentbridge-*.json` |
| `-Workspace` | 移除这些项目中的项目级注册（Kiro、Codex、Antigravity） |
| `-UserLevel` | 移除用户级注册 |
| `-RemoveData` | 删除数据目录（数据库、日志、配置） |
| `-RemoveVenv` | 删除 `.venv` |

还有未清理的 worktree 时，脚本会拒绝执行。被修改的配置文件都有备份，可以用它恢复。

卸载脚本不会改动各 Agent CLI 本身及其登录状态，也不会删除 Codex 的项目信任记录：它是 `~\.codex\config.toml` 中的 `[projects.'<路径>'] trust_level = "trusted"`，需要时手动删除。最后可以删除 AgentBridge 源码目录。

## 常见问题

见 [troubleshooting.md](troubleshooting.md)。
