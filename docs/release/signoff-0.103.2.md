# 0.103.2 发布签核

REL-113 的验收范围见[版本计划](version-plan-0.103.2.md)：六项缺陷、八项技术债、FIX-678~680 后置发现、FIX-681 复审重钉、候选准备期发布门缺陷 FIX-682 与 DEC-563 善后。核对步骤见[发布核对清单](release-checklist-0.103.2.md)。本文件是签核记录：下列字段在 G9 审查前按实测填写；指定 Release Reviewer 对 `REL-113.release-g9` 出具 G9 回执后，本文件构成本版发布签核。

| 待填字段 | 状态 |
| --- | --- |
| 候选提交 / 树 | 待定稿（首次新增 `core/releases/0.103.2.json` 的提交即候选提交 C） |
| 双平台 CI 作业与日志摘要 | 待定稿（run、作业号、检出提交与树、日志 sha256、测试计数） |
| 候选件摘要（SHA-256 / npm integrity，从候选提交 C 的树打包） | 待定稿 |
| 正式附件摘要（SHA-256 / npm integrity，从转换提交 T 的树打包，以发布页为准） | 待定稿（两摘要不得混用） |
| 隔离演练报告路径 | 待定稿（0.103.1 → 0.103.2 → 0.103.1 → 0.103.2，Windows/Ubuntu） |
| 设计 R2 结论 | `REVIEW-REL-113-R2` APPROVED_WITH_NOTES（`unresolved_blockers=0`）；R0 的 B01–B08 已全部关闭，R1 的 B01/B05/B08 已关闭 |
| 历史证据处置 | `roadmap-post-0.102.1.md` 冻结回 pinned blob `da5fdb22`；0.103.2 路线图由 `roadmap-post-0.103.1.md` 承接；Check 37 为 PASS；REL-112 的 R8/R11 快照漂移另案记录 |
| Release Reviewer 结论 | 待定稿（`REVIEW-REL-113.release-g9-R<n>`；unresolved_blockers） |

待复核对象：六项缺陷与八项技术债的 G6 审查回执、FIX-678~680 的设计审查与 G6 回执、FIX-681 的重钉回执、FIX-682 的发布门缺陷回执与 Check 37 读数、DEC-563 的处置结论、双平台 CI 与隔离演练报告。冻结对象、跨平台验证与两份摘要（候选件与正式附件分列）以本版原生发布账本及 GitHub 发行记录为准。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
