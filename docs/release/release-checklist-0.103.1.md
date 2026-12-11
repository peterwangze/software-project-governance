# 0.103.1 发布核对清单

1. 逐项核实[版本计划](version-plan-0.103.1.md)的两个提交、行为变化与证据引用。在候选树上运行 `release-projection`、`check-version-consistency`、`check-projection-sync` 与 `check-manifest-consistency --fail-on-issues`，确认版本只由 SKILL.md frontmatter 单一权威投影得到，无 `[FAIL]`。
2. 运行清单一致性、跨引用、归档完整性与全量治理检查。逐条处置 `[FAIL]`，`[WARN]` 留下处置记录；生效日常量只做读数核对，不改常量。
3. 核实 Ubuntu 与 Windows 托管作业的实际检出树。记录 run 链接、作业号、检出提交与树、日志摘要与测试计数；两作业须对应同一候选提交。
4. 从冻结的 Git 树离线打包，记录产物 SHA-256 与 npm integrity。打包前确认工作树与候选提交一致。
5. 在隔离的 Windows 与 Ubuntu 消费项目按 0.103.0 → 0.103.1 升级，按[回退计划](rollback-plan-0.103.1.md)回退到 0.103.0，再重装 0.103.1。逐字节比对归档、任务、证据文件与用户文件。
6. 按候选模式运行 `check-release --version 0.103.1 --unit REL-111 --require-changelog --lineage-mode candidate`，不加 `--skip-execution-gates`。确认执行门与汇总结果均通过。
7. 复核发布账本、Git 候选与附件的对应关系。经 PR 合入远端主干后创建标签并发布。
8. 以匿名访问复核 GitHub Release、标签指向与附件摘要。使用匿名下载的包复验安装与入口。
9. 生效日（2026-12-10）过后，用同一批负例在不打补丁的树上复验应仍不通过；存量披露中终局轮早于生效日的仍按披露处理。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
