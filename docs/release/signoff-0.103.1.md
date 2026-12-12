# 0.103.1 发布签核

REL-112 的验收范围见[版本计划](version-plan-0.103.1.md)：`FIX-656`、`FIX-657`、`FIX-665` 三项修复，核对步骤见[发布核对清单](release-checklist-0.103.1.md)。本文件是签核占位：下列字段均待填，填写前不构成签核、批准或任何门禁通过。

| 待填字段 | 状态 |
| --- | --- |
| 候选提交 / 树 | 待填 |
| 双平台 CI 作业与日志摘要 | 待填 |
| 候选件摘要（SHA-256 / npm integrity，从候选提交 C 的树打包） | 待填 |
| 正式附件摘要（SHA-256 / npm integrity，从转换提交 T 的树打包，以发布页为准） | 待填 |
| 隔离演练报告路径 | `.governance/materials/FIX-665/drill-20261212-post-D/`（旧读者四项读数：检查 17、检查 19、写防护、真实追加） |
| Release Reviewer 结论 | 待填 |

待复核对象：G6 代码审查回执 `REVIEW-FIX-656-R5`（APPROVED_WITH_NOTES、未解决阻断 0）与目标树红绿/隔离证据 EVD-2708、EVD-2712；G6 代码审查回执 `REVIEW-FIX-657-R0`；证据行 EVD-2864～EVD-2870；冻结记录 `materials/FIX-657/v3-frozen-20261211.txt`；FIX-665 的 G6 代码审查回执 `REVIEW-FIX-665-R1-CODE-REVIEWER-FIX-665`、实现提交 `a1caee18` 与主账更正记录 `EVD-2904`（点名 EVD-2753；原件行内容（不含行尾 CRLF）1,970 B、sha256 `994161cf…` 不变，执行时实测）。冻结对象、跨平台验证与两份摘要（候选件与正式附件分列）以本版原生发布账本及 GitHub 发行记录为准。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
