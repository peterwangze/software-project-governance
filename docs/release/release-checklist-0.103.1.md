# 0.103.1 发布核对清单

1. 逐项核实[版本计划](version-plan-0.103.1.md)的三项提交、行为变化与证据引用（含 FIX-665 的可见面五项）。在候选树上运行 `release-projection`、`check-version-consistency`、`check-projection-sync` 与 `check-manifest-consistency --fail-on-issues`，确认版本只由 SKILL.md frontmatter 单一权威投影得到，无 `[FAIL]`。
2. 运行清单一致性、跨引用、归档完整性与全量治理检查：`check-manifest-consistency --fail-on-issues`、`check-cross-references`、`check-archive-integrity`、`check-governance --level strict`。逐条处置 `[FAIL]`，`[WARN]` 留下处置记录；生效日常量在冻结后只读核对，不改常量。
2a. **更正入口清账核对（冻结前已执行，本节只核对，不得重复写入）**：主账已按 DEC-558 写入更正记录 `EVD-2904`（点名 EVD-2753）。核对检查 17 的 `corrected` 键指向它、`entries=7`、`EVD-2753` 仍为 `CORRECTED`、原件行内容（不含行尾 CRLF）1,970 B 与 sha256 `994161cf…` 不变；不得重复写入，不得改写或删除原件。严格检查 issues_count 必须为 0；若出现体量/孤儿引用 `[WARN]` 逐条记录；`[FAIL]` 不得以例外放行。
2b. **旧读者窗口（必须在写主账前完成；本节核对已录读数，不再写入）**：在副本写入更正记录后、写主账前，用已安装的 0.103.0 副本在第二份 worktree 上跑四项读数——检查 17、检查 19、`governance-write-guard`、一次真实追加——记录两套读数与窗口起止。任何不利读数更新回退/升级说明，不改账本。该步骤为必做：未执行不得写主账。已录读数在 `.governance/materials/FIX-665/drill-20261212-post-D/`：`oldreader-check17.json`（`entries=6`、退出码 1、判 EVD-2753 失败）、`oldreader-check19.json`（ok=true、退出码 0）、`oldreader-writeguard.json`（ok=true、退出码 0）、`oldreader-append.json`（真实追加成功、`error=false`）与 `oldreader-infra-hash-diff.txt`（350 个共同文件、23 个内容差异，换行归一后）；新代码对同一账本为 `entries=7`、`CORRECTED`。发布检查必须从候选提交的 worktree 运行。本仓库钩子 `.git/hooks/pre-commit` 的 `find_spg_home` 先解析 `REPO_ROOT/skills/software-project-governance` 再找安装缓存，故窗口内本仓库各道门用的是候选代码；窗口只影响未升级的外部消费者与显式指向安装副本的读数步骤。
3. 核实 Ubuntu 与 Windows 托管作业的实际检出树。记录 run 链接、作业号、检出提交与树、日志摘要与测试计数；两作业须对应同一候选提交。
4. 从候选提交 C 的树离线打包：以 `git archive <C>`（或 `git worktree` 检出 C）为准，工作树未跟踪项不进入候选件。候选件供交付契约、回执与账本声明使用，记录产物 SHA-256 与 npm integrity；正式附件从转换提交 T 的树打包，其摘要以发布页记录为准。两摘要分别入账，不得混用（EVD-2884）。交付契约已就位，核对 `.governance/delivery-contract.json` 的 `release_version=0.103.1` 且 `artifact` 指向 `materials/REL-112/preflight-install/` 下的候选件；候选件产出后由 Package QA 写 `.governance/delivery-receipt.json`（`contract_sha256`、`artifact_sha256`、`entrypoint`、`verifier`、`results`），回执未产出前 `delivery_acceptance` 必然失败；不得使用旧回执（已备份到 `materials/REL-112/delivery-receipt-0.102.2-backup.json`）。打包前确认工作树与候选提交一致，并复核第 2a、2b 项的读数仍是当前读数。
5. 在隔离的 Windows 与 Ubuntu 消费项目按 0.103.0 → 0.103.1 升级，按[回退计划](rollback-plan-0.103.1.md)回退到 0.103.0，再重装 0.103.1。逐字节比对归档、任务、证据文件与用户文件。
5a. **发布来源核对（候选门前置）**：确认任务表 REL-112 行带 `〔用户点名〕DEC-563/DEC-558`；DOC-005、DOC-006、FIX-657、FIX-665 行均已收口（状态 `✅ 完成`）；REL-111 保持 `⛔ BLOCKED` 停放（DEC-558 承接说明）。运行 `check-release --version 0.103.1 --unit REL-112.release-g9 --require-changelog --lineage-mode candidate --skip-execution-gates` 的静态面，`provenance_release_gate.status` 必须为 `PASS`、`undeclared_payload` 为空；若 `open_user_named` 与 `machine_signal_payload` 同时非空，按 ADR-021 先处置再跑发布门。
5b. **G9 签核（候选门前置）**：由指定 Release Reviewer 对 `REL-112.release-g9` 按 P2 后的新发布面做一次全量审阅，登记 `REVIEW-REL-112-R<n>`（APPROVED 或 APPROVED_WITH_NOTES），并把签核字段填入[发布签核](signoff-0.103.1.md)：候选提交/树、双平台 CI 作业与日志摘要、候选件摘要、正式附件摘要、演练报告路径、Release Reviewer 结论。未完成 G9 不得跑候选门。
6. 按候选模式运行 `check-release --version 0.103.1 --unit REL-112.release-g9 --require-changelog --lineage-mode candidate`，不加 `--skip-execution-gates`。确认执行门与汇总结果均通过。
7. 复核发布账本、Git 候选与附件的对应关系。经 PR 合入远端主干后创建标签并发布。
8. 以匿名访问复核 GitHub Release、标签指向与附件摘要。使用匿名下载的包复验安装与入口。
9. 生效日（2026-12-18）过后，用同一批负例在不打补丁的树上复验应仍不通过；存量披露中终局轮早于生效日的仍按披露处理。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
