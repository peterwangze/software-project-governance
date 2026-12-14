# 0.103.3 发布核对清单

REL-114 已通过候选验收及完整发布门。各项证据见[发布签核](signoff-0.103.3.md)，转换与发行以对应的远端回执为准。在仓库根执行治理子命令时使用 `python skills/software-project-governance/infra/verify_workflow.py`。

1. 对照[版本计划](version-plan-0.103.3.md)核实 FIX-683、FIX-684、FIX-685 的正反样本及独立签核。核对版本投影、变更日志、发布文档与 Git 跟踪状态。依次运行 `release-projection`、`check-version-consistency`、`check-projection-sync`、`check-manifest-consistency --fail-on-issues`、`check-cross-references`、`check-archive-integrity` 和 `check-governance --level strict`。修复失败项，记录警告处置。
2. 以首次添加 `skills/software-project-governance/core/releases/0.103.3.json` 的提交冻结候选 C。运行 `release-ledger --version 0.103.3 --no-remote`。核对 GitHub Actions 中 Ubuntu 与 Windows 两个作业实际检出的树均与 C 相同，保存运行链接、作业号、日志摘要和测试计数。
3. 用 `git archive --format=zip --output=<隔离目录>/candidate.zip <C>` 导出候选到隔离目录，解包后在包根运行 `npm pack --offline --ignore-scripts --json`。记录字节数、SHA-256、npm integrity 及打包环境。按[回退计划](rollback-plan-0.103.3.md)在两个平台演练。独立验收者按交付契约逐项核实候选包并出具交付回执，绑定契约、制品及各项证据摘要。
4. 核对需求来源、未结风险和实际发布授权。由指定 Release Reviewer 复核 C、CI、候选制品、回退演练及原始回执，登记本轮 G9 审查并填写[发布签核](signoff-0.103.3.md)。仅当该单元已通过且没有未解决阻断时运行全量候选门。

   ```text
   python skills/software-project-governance/infra/verify_workflow.py check-release --version 0.103.3 --unit REL-114.release-g9 --require-changelog --lineage-mode candidate --require-delivery-evidence --json
   ```

5. 要求候选门退出码为 0，汇总、来源、交付、执行门及 DSH 升级回归全部通过。转换提交 T 必须以 C 为唯一直接父提交，账本只追加一次发布转换事件。再次校验本地账本，核对 T 的双平台 CI，并从 T 按第 3 步另行打包正式附件。分别登记两件制品的摘要。
6. 按授权经 GitHub PR 保留提交历史合入主干。核对 T 已在主干历史中后，将标签 `v0.103.3` 指向 T，发布 GitHub Release 并上传正式附件。运行 `release-ledger --version 0.103.3` 核对远端标签。匿名下载，核对发行页摘要，在隔离目录安装并复验入口、版本与项目根。将结果补入签核记录。

任一阶段出现身份、摘要或验收差异即停止发布，保留失败证据并按回退计划处置。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
