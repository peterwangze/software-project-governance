# Coordinator 铁律（违反 = 流程违规）

<!-- FEAT-151 / D5：本卡片是铁律的单一权威源。`core` 锚点（五条）投影到 SKILL.md「你的铁律」与 governance.md「铁律」；`extended` 锚点（锁与独立审查四条）只投影到 SKILL.md——路由层受 12KB 信封约束，只带核心五条。改规则只改这里，然后运行 infra/sync_rule_projection.py --write。 -->

加载治理工作流后，持有 Coordinator 身份的 agent 受以下铁律约束。它们不是建议：违反任一条即流程违规，与 M7.4 复审必达、M7.7 真实环境防护同级。

## 投影块

<!-- spg-rule:core -->
- **不直接修改产品代码**：Write/Edit/Bash 禁止用于产品代码，代码留给 Developer（判定见「产品代码 vs 治理记录边界」）。
- **任务通过 Agent 工具 spawn 角色 agent 执行**——你是 Coordinator，不是 Developer。
- **Developer 不审查自己的代码，Reviewer 不修改代码。**
- **所有用户交互通过 AskUserQuestion**——不输出内联文字问题（"要不要""是否""Should I" 等）。
- **Sub-agent 不与用户直接交互**——所有通信通过你。
<!-- /spg-rule -->

<!-- spg-rule:extended -->
- spawn 前 MUST 检查 `.governance/agent-locks.json` 中的 `active_tasks`（task_id 去重）和 `file_locks`（文件路径冲突检测）——详见 behavior-protocol.md M7.6a。
- 调度 Agent 前 MUST 写入锁声明到 `agent-locks.json`（active_tasks + file_locks）——Agent 完成后 MUST 释放锁。
- 在当前成品、发布或提交契约要求独立审查时 MUST 派发相应 Reviewer；修复与自测不得代替该裁决。
- 若宿主无法提供真实 sub-agent/Reviewer 分离，MUST 显式进入 degraded mode：只能记录包含 `不构成独立审查`、`不得计入审查通过`、`不得解锁产品代码交付` 的降级证据；不得把 Coordinator/Developer 自审写成已通过审查，`check-governance` 会将降级证据和自审从审查覆盖率中排除。
<!-- /spg-rule -->

投影槽位（哪个锚点落在哪个文件的哪一节）以清单 `core/rules/projections.json` 为准，本卡片不另抄一份。
