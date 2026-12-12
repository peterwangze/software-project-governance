# 0.103.1 功能开关

本版没有新增或翻转的功能开关。`evidence-append --corrects` 是一个命令选项，不是功能开关，不需要开关切换：只在需要更正某条被点名且原判 FAIL 的缺段落行时显式传入，不传时输出与 0.103.0 相同。原有命令及其输出开关照常使用，`--format json` 仍可选机器可读输出。FIX-657 的复审轮次判定按判定表与生效日常量（2026-12-18）执行，不通过开关切换。

对外可见面五项：

1. `evidence-append --corrects <EVD 编号>` 命令选项；
2. 记录尾部机器标记 `；corrects=EVD-<n>`；
3. 文本 `[CORRECTED]` 输出行；
4. 结果字典顶层 `corrected`、`correction_issues` 两个键（仅在非空时出现）；
5. `entries` 的 `status="CORRECTED"`（只在目标原判 FAIL 时出现，不置 `pass=False`）。

既有账本 JSON 形状与既有键不变；没有更正关系的账本，输出与 0.103.0 相同。升级与用法见[0.103.1 CLI 迁移指南](../migration/governance-cli-migration-0.103.1.md)。

发布门与迁移入口：范围与验收见[版本计划](version-plan-0.103.1.md)，发布门核对见[发布核对清单](release-checklist-0.103.1.md)，安装与回退见[回退计划](rollback-plan-0.103.1.md)。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
