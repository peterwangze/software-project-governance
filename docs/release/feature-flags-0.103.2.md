# 0.103.2 功能开关

本版为 0.103 线收口的缺陷补丁。默认所有修复直接生效，不通过功能开关切换；原有命令及其 `--format json` 等输出开关照常使用。本版不新增、不翻转任何功能开关。

以下可见面不构成功能开关，但在版本计划与迁移说明披露：

- FIX-660：复用既有 `loop recheck`，不新增命令或选项；签核消费后的整树漂移按新判定重开，回退后恢复旧行为。
- FIX-661：`loop status --json` 的 `next_action` 在“已登记未消费 + 候选失配”时复用原登记全文；task-lock/recovery 提示移入新增只读键 `next_action_note`，门拒绝信封与 `next_action` 逐字一致。
- FIX-664：写侧新增拒绝码 `degraded_line_closed`、`degraded_line_unverified`、`record_only_unbound`、`line_conflict`、`line_unbound`，摘要新增 `line`、`next_round_guidance`、`line_reopen`；只在登记新回执时生效，既有回执不重验，`next_round` 机器 ID 不变。
- FIX-666：检查 21/22 的证据行格序修正后，产品任务集合主账 17→19、主账+归档合并副本 29→31；欠账与未审查清单不变。
- FIX-667：检查 17 汇总数更正为一条失败计一次；判定与退出码不变。
- FIX-668：检查 17 读写共用子字段解析器；分号行、空格遗留行与逗号行同判；热账本无状态变化，归档合并副本新增 1 条可解释 BLOCKING（`EVD-1947`）。
- DEC-563：只对冻结 allowlist 的 `EVD-2788` 输出 `FACT GROUNDING: exempt ...`；历史豁免截止日 2026-12-12，新行仍阻断，不改变检查 17/21/22 判定。
- FIX-663：治理根不在仓库顶层（N10）仍按 `identity_unknown` 拒绝；本版只写已知限制，不支持该布局。
- FIX-670：用户已裁决保持现状，不缩小检查对象；`check-review-debt --format json` 新增只读 `task_diagnostics`（含 `evidence_origin`/`supporting_rows`），判定与退出码不变。
- FIX-679：`change-triage --authority <name>` 已获用户批准（补丁版一次性例外），是用户可见选项，不是功能开关；缺省写字符串 `"未指定"`，存量单元不迁移。
- FIX-681：只重钉历史审查绑定，不改变运行时开关；R1 原件保留。
- FIX-682：Check 37 只校验当前活动版本的已完成发布单元，历史 `REL-112.release-g9`（0.103.1）的 trust pin 漂移不再误报当前发布；不改历史回执、不放宽当前版本校验，不是功能开关。

发布门与迁移入口：范围与验收见[版本计划](version-plan-0.103.2.md)，发布门核对见[发布核对清单](release-checklist-0.103.2.md)，安装与回退见[回退计划](rollback-plan-0.103.2.md)。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
