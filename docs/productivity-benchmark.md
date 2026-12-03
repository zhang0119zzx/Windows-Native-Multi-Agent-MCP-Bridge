# 生产力对照实验（Phase 4）

本工具与功能回归测试分开。它不启动真实 Agent，也不自动消耗额度。用户显式运行各 CLI/IDE 会话时才消耗各自额度。

## 实验设计

同一 case、repeat 的三组使用完全相同的初始 Git commit、代码、任务要求、验收程序及 AGENTS.md，仅用户提示中的协作策略不同：

- solo：Supervisor 独立实现，禁止派发；
- eager：积极委托，至少使用一个 Worker；不强制无意义的重复实现；
- adaptive：按 AGENTS.md 净收益规则决定是否派发（零 Worker 合法）。

初始任务覆盖小 Bug、独立模块、耦合功能。它们是小型可复现试验，不代表真实大型项目。每组至少三次再作为探索性比较；扩大任务集和样本前不宣称统计显著。默认只生成一轮九次，避免意外额度开销。固定 Supervisor、模型、思考强度、CLI 版本、Worker 配置、权限、机器、时间预算；尽量在相近额度窗口完成。每次新会话，不复用历史。顺序按 seed 随机化；按 manifest 顺序运行。不要跨组查看代码或答案。

## Windows 操作

从 AgentBridge 源码目录运行（不需要额外依赖）：

    uv run python benchmarks/productivity.py prepare D:\AB-bench --supervisor codex --model YOUR_MODEL --effort medium --repeats 1

指定一个**不存在的目录**。它会生成 manifest.json、每个 case 的初始仓库和各次运行的独立 repo、prompt.txt、bridge-data；不会改现有开发仓库。

对 manifest 中每个 run_id：

1. 使用同一 Supervisor 的全新会话打开该次 repo。用原有脚本在该 repo 注册独立 MCP 实例，使用相同 agents.toml 和单独 bridge-data，例如（替换 RUN_ID 和配置路径）：

       scripts\register-mcp.ps1 -Client codex -Scope workspace -Workspace D:\AB-bench\RUN_ID\repo -DataDir D:\AB-bench\RUN_ID\bridge-data -BridgeConfig "$env:LOCALAPPDATA\AgentBridge\agents.toml"

   按客户端要求信任测试目录并重新连接 MCP，确认初始化了该次数据库且没有 Worker 任务；solo 也使用相同 MCP 注册，以保持上下文条件一致。不要使用用户级注册覆盖该独立数据目录。不要改全局安全权限；项目级配置或 allowed_repository_roots 若阻止测试，请为专用测试目录配置合法范围，不要取消安全限制。
2. 完成准备后开始计时：

       uv run python benchmarks/productivity.py start D:\AB-bench RUN_ID

   将输出的完整 prompt 原样发送给 Supervisor。计时使用本机墙钟，包含人为等待、交接、执行、返工、集成及最终外部验收，但不含预先注册/准备。保持操作节奏一致。不要并行运行不同试验。
3. Supervisor 完成后，确认所有 Worker 已终止、代码已集成到该 repo。先审查代码。可用 check 做一次独立验收，失败可在同一会话修复；若无需中间检查，直接 finish。不要用它挑选多个候选答案。每组采用事先约定的相同整单时限、验收与返工政策；超过预算时取消 Worker 并记录 abandoned，保留失败样本。

       uv run python benchmarks/productivity.py check D:\AB-bench RUN_ID --allow-exec
       uv run python benchmarks/productivity.py finish D:\AB-bench RUN_ID --allow-exec

   **外部验收会执行 AI 生成的 Python，-I 不是 OS 沙箱。** 在安全的专用测试环境中检查代码后再显式使用 --allow-exec。不要用于不可信仓库。验收文件位于工具源码目录，不在待测 repo 内；这是正确性测试而非防恶意作弊机制。所有失败或放弃都应记录。放弃时不执行代码：

       uv run python benchmarks/productivity.py finish D:\AB-bench RUN_ID --abandoned

   可附加 --human-interventions N 与 --usage 路径。usage JSON 示例（仅示例数字）：

       [{"unit":"input_tokens","value":1200},{"unit":"output_tokens","value":300}]

   计量口径按平台原样记录，credits/额度窗口用 meter 区分。未知不填，禁止用零代替。不要将重叠的 total/input/output 等指标相加。Worker 原生 usage 来自该次独立 SQLite 数据库（只读），无需 Supervisor 再抄写。
4. 试验全部完成后：

       uv run python benchmarks/productivity.py report D:\AB-bench

## 解释报告

- 每组 planned、finished、accepted、rejected、abandoned、policy_violations 都展示；未完成不是成功或失败。先比较验收率及覆盖，再比较速度。
- accepted_per_hour 的分母包含所有已结束试验耗时（含失败、放弃），避免只看成功样本。另报成功样本耗时中位数。
- 只有同一 case/repeat 的两组都验收通过且遵守策略时，才计算成对时间差；不合格的配对显式列出。
- first_observed_check_passed 是第一次外部检查结果，不等于 Agent 内部第一次尝试成功。check/finish 之间的修复时间计入整单耗时。
- 用量覆盖率和原始记录保存在 manifest.json；报告对相同 Supervisor 的相同 unit + meter 分开统计，标明已知样本数和完整性；配对差仅在两组均有同口径数据时给出。不强行把不同平台 credits、限额、token 汇总成一个成本。没有可信用量时不能宣称省 Token。
- Worker 运行时间区间重叠作为辅助指标，仅表明观测到同时运行，不证明有用工作真正并行。
- 策略合规仅依据是否有派发任务：solo 不得派发，eager 必须至少派发一次，adaptive 可不派发。无法自动证明任务真正并行、策略遵守程度、模型配置、人工干预或实际配额；需检查真实日志。不得把报告当因果证明或强制调度依据。

不上传 manifest 或本地日志：可能包含项目路径和平台用量。当前版本为人工驱动的真实实验框架，不是自动化真实 Agent runner；不改变产品调度，也不写生产数据库。实际效率需运行后得出。
