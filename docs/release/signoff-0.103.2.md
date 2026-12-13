# 0.103.2 发布签核

REL-113 的验收范围见[版本计划](version-plan-0.103.2.md)：六项缺陷、八项技术债、FIX-678~680 后置发现、FIX-681 复审重钉、候选准备期发布门缺陷 FIX-682 与 DEC-563 善后。核对步骤见[发布核对清单](release-checklist-0.103.2.md)。本文件是签核记录：下列字段在 G9 审查前按实测填写；指定 Release Reviewer 对 `REL-113.release-g9` 出具 G9 回执后，本文件构成本版发布签核。

| 待填字段 | 状态 |
| --- | --- |
| 候选提交 / 树 | `1cf11119a3b199b1b248081a9d20711f5df6b2a8` / `b7f71848dde671b64aa5995211e92434a0f451a4`（C2，重冻候选；`git_commit_adding_path` 在发布分支上唯一解析到它） |
| 双平台 CI 作业与日志摘要 | run `49051262104`（PR #55；检出 merge ref `d17f1206`，其树 = C2 树 `b7f71848…`；运行头 = C2 `1cf11119`）：`windows-tests` 作业 `150880644097`（6 例、1 skipped、success、日志 sha256 `6d07af4e…`）与 `verify` 作业 `150880643826`（6,590 例、8 skipped、success、`Ran 6590 tests in 740.750s`、日志 sha256 `6b7522a2…`）。首个候选 C1 的 run `49048087246` Ubuntu verify 失败（3.11 API 与入口登记），已作废。明细 `.governance/materials/REL-113/qa/ci/ci-facts.json` 与 `run-49051262104-*.log` |
| 候选件摘要（SHA-256 / npm integrity，从候选提交 C2 的树打包） | `3,820,986` B、sha256 `0a7521f49953b94a44674d16d3011364cd3a63a44ab335a087abfae7edbb7312`、integrity `sha512-theK50NCwtevt7Gstzy2mG3L5CyMPsDZCS7jWttErPRhx4DQfiv1k6tspQt0Y5Xn6e0Kf73emPyuNKYdtN2q7g==`；打包记录 `.governance/materials/REL-113/preflight-install/candidate-pack-record-20261213.md`（首个候选 C1 `71daa24c` 因 Ubuntu verify 失败已作废，其摘要不用于交付） |
| 正式附件摘要（SHA-256 / npm integrity，从转换提交 T 的树打包，以发布页为准） | `3,821,302` B、sha256 `0004decd9457956e918912a4f6b5868457adfe53b826b6aadaf59071a160016e`、npm shasum `05697ed65e9a4fc65b03cc481e7a1285731582e0`、integrity `sha512-bhx5nUeCIffGuEcrgjOB0MmWsAhheiDc1pTmSiU1WXevExWJN5TgNJOjqx5YDHeWIyo9tGGGDzges29PxriiHw==`（T `8c560412` / tree `fca17bed`；打包记录 `.governance/materials/REL-113/formal/formal-pack-record-20261213.md`）。发布后按发行页复核：GitHub 发行页 digest 与匿名下载 sha256 一致，见 `qa/github-release-anon.json`、`qa/anonymous-verify-0.103.2.md`。两摘要分列，未混用。 |
| 隔离演练报告路径 | `.governance/materials/REL-113/qa/`：`lifecycle-0.103.2-c2-windows.json`、`lifecycle-0.103.2-c2-ubuntu.json`（各 23 条命令，0.103.1→0.103.2→0.103.1→0.103.2，PASS）；`task-lifecycle-c2-windows.json`、`task-lifecycle-c2-ubuntu.json`（各 18 条命令，PASS）。0.103.1 基线为主矩阵所用 REL-112 候选件 `ad55db1e…`（与正式件 `0b690a53…` 仅差已发布账本）；另以正式件 `0b690a53…` 双平台复跑同矩阵 PASS：`lifecycle-0.103.2-c2-formal-baseline-windows.json`、`…-ubuntu.json` |
| 设计 R2 结论 | `REVIEW-REL-113-R2` APPROVED_WITH_NOTES（`unresolved_blockers=0`）；R0 的 B01–B08 已全部关闭，R1 的 B01/B05/B08 已关闭 |
| 历史证据处置 | `roadmap-post-0.102.1.md` 冻结回 pinned blob `da5fdb22`；0.103.2 路线图由 `roadmap-post-0.103.1.md` 承接；Check 37 为 PASS；REL-112 的 R8/R11 快照漂移另案记录 |
| Release Reviewer 结论 | Release Reviewer REL-113：REVIEW-REL-113.release-g9-R1 APPROVED_WITH_NOTES；unresolved_blockers=0。R0 的 F1–F5 已复核关闭：F1 新增 v0.103.1 正式件 0b690a53… 双平台 23 条矩阵 PASS 并披露主矩阵使用候选件 ad55db1e…；F2 CHANGELOG 已按 DEC-568 更正；F3 状态行与 5b 时序已更新；F4 回执 3,196 B / a46ffd8a… 五项证据重绑且静态门 delivery PASS；F5 打包记录已补 core.autocrlf=true/CRLF 口径。残余纯备注 R1-N1（formal-baseline 两份 JSON 未在 criterion-rollback/回执中字节绑定）与 R1-N2（plan-tracker:206 末格旧短语，登记后已修正），均不阻断。候选 C2 1cf11119a3b199b1b248081a9d20711f5df6b2a8 / tree b7f71848dde671b64aa5995211e92434a0f451a4；CI run 49051262104 双作业 success；候选件 3,820,986 B / sha256 0a7521f49953b94a44674d16d3011364cd3a63a44ab335a087abfae7edbb7312；正式附件在 G9 时点仍待 T 后按发布页核对、未声称已核对（T 后复核见下行）。 |
| 发布后复核（T 后） | PR #55 合并 `4e1339e9`；标签 `v0.103.2` → T `8c560412`；发行页附件 `3,821,302` B / sha256 `0004decd…` 与匿名下载一致；隔离安装入口 `active_version=0.103.2`、`resolved_root_ok=true`。证据 `qa/github-release-anon.json`、`qa/anonymous-verify-0.103.2.md`、`qa/ci/ci-facts-t.json`。 |

待复核对象：六项缺陷与八项技术债的 G6 审查回执、FIX-678~680 的设计审查与 G6 回执、FIX-681 的重钉回执、FIX-682 的发布门缺陷回执与 Check 37 读数、DEC-563 的处置结论、双平台 CI 与隔离演练报告。冻结对象、跨平台验证与两份摘要（候选件与正式附件分列）以本版原生发布账本及 GitHub 发行记录为准。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
