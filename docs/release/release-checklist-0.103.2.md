# 0.103.2 发布核对清单

> 状态：实施完成，候选准备中（DEC-566）。第 0、2 项已按实测登记；第 3-9 项待候选 C、双平台 CI、隔离演练与 G9 签核后填写。

0. 设计 v1.1 经 R1 独立复核为 APPROVED 或 APPROVED_WITH_NOTES；Q-0032（新选项 / 检查范围 / 独立目录提交）与 Q-0033（非顶层治理根）的答复已登记，未答复项按已记录的技术决定或默认路径写入决策账与发布说明；设计 R0 的 8 项阻断逐项关闭。DEC-567（旧路线图冻结、新路线图承接、Check 37 实际冲突）与 DEC-568（FIX-681 验收字面保留、直接证据口径）已入账。设计 v1.2 经 R2 独立复核为 APPROVED_WITH_NOTES（unresolved_blockers=0）；DEC-570（FIX-661 按 task/gate/unit 归属）与 DEC-571（REL-112 recheck 标记退场、Check 37 恢复）已入账。
1. 逐项核实[版本计划](version-plan-0.103.2.md)的 18 项已登记范围、候选准备期发布门缺陷 FIX-682、行为变化与证据引用。在候选树上运行 `release-projection`、`check-version-consistency`、`check-projection-sync` 与 `check-manifest-consistency --fail-on-issues`，确认版本只由 `SKILL.md` frontmatter 单一权威投影得到，无 `[FAIL]`。2026-12-13 实测：`release-projection --write` 写入 16 项后 PASS（source 0.103.2、27 项投影）；`check-version-consistency`、`check-projection-sync` 与 `check-manifest-consistency` 均 PASS。
2. 运行清单一致性、跨引用、归档完整性与全量治理检查：`check-manifest-consistency --fail-on-issues`、`check-cross-references`、`check-archive-integrity`、`check-governance --level strict`。逐条处置 `[FAIL]`，`[WARN]` 留下处置记录；0.103.1 的复审熔断生效日常量在冻结后只读核对，不改常量。2026-12-13 实测：上述四项全部 PASS（manifest 402/800、cross-reference 82 文件/454 引用、archive hot 65 + archived 236 = 301、strict exit 0）；0.103.1 的 `REVIEW_CIRCUIT_BREAKER_ROUNDS=3` 与生效日常量未改。候选准备期复评：Check 28c 快照版本已对齐 0.103.2；Check 37 经 FIX-682 恢复 PASS；Check 28s 证据账本 926.3 KB 为 advisory（`fatal_on_error=false`，不阻断发布），已在签核披露。
3. 核实 Ubuntu 与 Windows 托管作业的实际检出树。记录 run 链接、作业号、检出提交与树、日志摘要与测试计数；两作业须对应同一候选提交。
4. 从候选提交 C 的树离线打包：以 `git archive <C>`（或 `git worktree` 检出 C）为准，工作树未跟踪项不进入候选件。候选件供交付契约、回执与账本声明使用，记录产物 SHA-256 与 npm integrity；正式附件从转换提交 T 的树打包，其摘要以发布页记录为准。两摘要分别入账，不得混用。交付契约的 `release_version=0.103.2`，`artifact` 指向 `materials/REL-113/preflight-install/` 下的候选件；候选件产出后由契约 `verifier` 逐字一致的 QA 写 `.governance/delivery-receipt.json`。
5. 在隔离的 Windows 与 Ubuntu 消费项目按 0.103.1 → 0.103.2 升级，按[回退计划](rollback-plan-0.103.2.md)回退到 0.103.1，再重装 0.103.2。逐字节比对归档、任务、证据文件与用户文件。
5a. **发布来源核对（候选门前置）**：确认任务表 REL-113 行带 `〔用户点名〕DEC-566`；六项缺陷、FIX-678~680、FIX-681 行均已收口；技术债随 REL-113 证据行收口。运行 `check-release --version 0.103.2 --unit REL-113.release-g9 --require-changelog --lineage-mode candidate --skip-execution-gates` 的静态面，`provenance_release_gate.status` 必须为 `PASS`、`undeclared_payload` 为空。2026-12-13 实测：FIX-658/659/660/661/666/668/678/679/680/681 十个任务行已收口并各有 G6 回执；`REL-113.tech-debt` G6 为 APPROVED_WITH_NOTES/0 并 exit；候选准备期发现并修复 FIX-682（Check 37 历史发布单元误报），`REVIEW-FIX-682-R1` 后 Check 37 PASS；provenance 为 PASS、`undeclared_payload` 为空。REL-113 行待 G9 后收口。
5b. **G9 签核（候选门前置）**：由指定 `Release Reviewer REL-113`（必须与 `REL-113.release-g9` 单元字段逐字一致）对 `REL-113.release-g9` 做一次全量审阅，登记 `REVIEW-REL-113.release-g9-R<n>`（APPROVED 或 APPROVED_WITH_NOTES），并把签核字段填入[发布签核](signoff-0.103.2.md)：候选提交/树、双平台 CI 作业与日志摘要、候选件摘要、正式附件摘要、演练报告路径、Release Reviewer 结论。未完成 G9 不得跑候选门。
6. 按候选模式运行 `check-release --version 0.103.2 --unit REL-113.release-g9 --require-changelog --lineage-mode candidate`，不加 `--skip-execution-gates`。确认执行门与汇总结果均通过。
7. 复核发布账本、Git 候选与附件的对应关系。经 PR 合入远端主干后创建标签并发布。
8. 以匿名访问复核 GitHub Release、标签指向与附件摘要。使用匿名下载的包复验安装与入口。
9. 发布后同步本地 `master` 到 `origin/master`，删除本轮发布分支、临时工作树与临时文件（保留治理材料与发布证据）；删除用户确认的 4 份 `outputs/REL-108-*.md` 临时稿。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
