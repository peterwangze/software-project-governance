# 0.103.1 发布签核

REL-112 的验收范围见[版本计划](version-plan-0.103.1.md)：`FIX-656`、`FIX-657`、`FIX-665` 三项修复，核对步骤见[发布核对清单](release-checklist-0.103.1.md)。本文件是签核记录：下列字段在 G9 审查前按实测填写；指定 Release Reviewer 对 `REL-112.release-g9` 出具 G9 回执后，本文件构成本版发布签核。

| 待填字段 | 状态 |
| --- | --- |
| 候选提交 / 树 | `23d96d04591ea37557a794eb0c4d223c1b700e1c` / `97a1f3722af10f5f7a579271addca709c892ee9a`（首次新增 `core/releases/0.103.1.json` 的提交即候选提交 C） |
| 双平台 CI 作业与日志摘要 | run `48945077333`（检出 merge ref `20bf7bc`，其树 = C 树 `97a1f372…`；运行头 = C `23d96d04`）：`windows-tests` 作业 `150538848096`（6 例、1 skipped、success、日志 sha256 `9ead7b54…`）与 `verify` 作业 `150538848264`（6,425 例、8 skipped、success、日志 sha256 `974a78d1…`）；前置修复 run `48944309643`（`e4169b02`）双作业 success。明细 `.governance/materials/REL-112/qa/ci/ci-facts.json` 与 `ci-run-48945077333-summary.txt` |
| 候选件摘要（SHA-256 / npm integrity，从候选提交 C 的树打包） | `3,761,485` B、sha256 `ad55db1e9dfadfa049229c7f6fd4a9bb84f03d87e93f8e09d30d3087c96e6836`、integrity `sha512-OeflSpj2OlKKqlFeqNYUoObsVgHfeV6stM2Rw+HIMDWz1QqjdKi3QaqSTjGqNFIGWJYkpz+oMjcI0zoISYUGRg==`；打包记录 `.governance/materials/REL-112/preflight-install/candidate-pack-record-20261212.md` |
| 正式附件摘要（SHA-256 / npm integrity，从转换提交 T 的树打包，以发布页为准） | 从转换提交 T 的树另行打包，摘要以 GitHub 发行页记录为准（发布后回填发行页；本表不预填未产生的摘要，两摘要不得混用，EVD-2884） |
| 隔离演练报告路径 | `.governance/materials/REL-112/qa/`：`lifecycle-0.103.1-windows.json`、`lifecycle-0.103.1-ubuntu.json`（各 4 次安装 0.103.0→0.103.1→0.103.0→0.103.1，PASS）、`lifecycle-regression-windows.json`、`lifecycle-regression-ubuntu.json`、`correction-entry-windows.json`、`correction-entry-ubuntu.json`、`criterion-artifacts.json`、`criterion-behavior.json`、`criterion-health.json`、`criterion-roadmap.json`、`criterion-rollback.json`；发布前旧读者四项读数仍见 `.governance/materials/FIX-665/drill-20261212-post-D/` |
| Release Reviewer 结论 | `APPROVED_WITH_NOTES（REVIEW-REL-112-R8；unresolved_blockers=0）`；只签核 0.103.1 候选面，正式附件摘要待 T 后按发行页回填，不构成对外回滚授权 |

待复核对象：G6 代码审查回执 `REVIEW-FIX-656-R5`（APPROVED_WITH_NOTES、未解决阻断 0）与目标树红绿/隔离证据 EVD-2708、EVD-2712；G6 代码审查回执 `REVIEW-FIX-657-R0`；证据行 EVD-2864～EVD-2870；冻结记录 `materials/FIX-657/v3-frozen-20261211.txt`；FIX-665 的 G6 代码审查回执 `REVIEW-FIX-665-R1-CODE-REVIEWER-FIX-665`、实现提交 `a1caee18` 与主账更正记录 `EVD-2904`（点名 EVD-2753；原件行内容（不含行尾 CRLF）1,970 B、sha256 `994161cf…` 不变，执行时实测）。冻结对象、跨平台验证与两份摘要（候选件与正式附件分列）以本版原生发布账本及 GitHub 发行记录为准。

时点口径说明：检查 17 的 `entries` 在 FIX-665 任务行收口后由 7 变为 6（EVD-2761 转入历史豁免）；`CORRECTED`、EVD-2753 原件 1,970 B / `994161cf…` 不变与 `issues_count=0` 在发布核实时实测成立。`plan-tracker workflow version=0.103.0, expected=0.103.1` 为已知非阻断 WARN（产品版本与投影均为 0.103.1），在此披露并在 G9 证据逐条记录。FIX-657 复审重钉承接：`FIX-681`（目标版本 0.103.2；G9 R8 的 R-01）。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
