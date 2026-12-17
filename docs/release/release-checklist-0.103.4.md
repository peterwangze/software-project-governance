# 0.103.4 发布核对清单

REL-115 起草，状态：候选验证中。版本计划由协调者维护，本清单只读引用；候选提交、CI 运行号、包摘要、回执等未产生值一律留占位，不得以估计值代替。集成阶段已完成：FIX-688、FIX-693、FIX-694、FIX-691（主提交、文字修补、用例调整）、FIX-689 与 REL-115 收尾/原则投影共九个提交按 `DEC-611` 逐步集成核验后汇入发布分支，记录见[发布签核](signoff-0.103.4.md)。各项证据由 Release Reviewer 在 G9 签核时汇总到同一签核文件。在仓库根执行治理子命令时使用 `python skills/software-project-governance/infra/verify_workflow.py`。

1. 对照[版本计划](version-plan-0.103.4.md)、受理记录与设计勘误页核实本版八项范围：`AUDIT-175`、`FIX-686`、`FIX-687`、`FIX-688`、`FIX-689`、`FIX-691`、`FIX-693`、`FIX-694`。版本计划与受理记录、`DEC-587`、`DEC-592`、`DEC-594`、`DEC-599`、`DEC-602`、`DEC-603` 的范围记载一致；`FIX-686` 的检查 21 文字已按 `DEC-582` 更正（检查 21 本版不改、不新增失败条件）。`FIX-690`（K2）已按 `DEC-602` 移到 0.103.5；`FIX-692`（K5 原生通道）已按 `DEC-594` 退回 0.109.0，本版由 `FIX-694` 小改法承接，两者不作为本版验收项。核对版本投影、变更日志、发布文档与 Git 跟踪状态；依次运行 `release-projection`、`check-version-consistency`、`check-projection-sync`、`check-manifest-consistency --fail-on-issues`、`check-cross-references`、`check-archive-integrity` 和 `check-governance --level strict`。修复失败项，记录警告处置。检查结果为〔待候选冻结后填：各命令退出码、失败项与警告数〕。

2. 以首次添加 `skills/software-project-governance/core/releases/0.103.4.json` 的提交冻结候选 C。运行 `release-ledger --version 0.103.4 --no-remote`。核对 GitHub Actions 中 Ubuntu 与 Windows 两个作业实际检出的树均与 C 相同，保存运行链接、作业号、日志摘要和测试计数：候选 C 为〔待候选冻结后填：候选提交完整提交号与树号〕；CI 运行链接为〔待候选冻结后填：运行链接〕；verify 作业号为〔待候选冻结后填：作业号与测试计数〕；windows-tests 作业号为〔待候选冻结后填：作业号与测试计数〕；两份原始日志 SHA-256 为〔待候选冻结后填：日志摘要〕。

3. 用 `git archive --format=zip --output=<隔离目录>/candidate.zip <C>` 导出候选到隔离目录，解包后在包根运行 `npm pack --offline --ignore-scripts --json`。记录字节数、SHA-256、npm integrity 及打包环境：候选包字节数为〔待候选冻结后填：字节数〕；SHA-256 为〔待候选冻结后填：SHA-256〕；npm integrity 为〔待候选冻结后填：integrity〕；打包环境为〔待候选冻结后填：Node/npm 版本与平台〕。按[回退计划](rollback-plan-0.103.4.md)在 Windows 与 Ubuntu 上演练回退，记录两份演练回执摘要：〔待候选冻结后填：Windows 演练回执 SHA-256 与结论〕、〔待候选冻结后填：Ubuntu 演练回执 SHA-256 与结论〕。独立验收者按交付契约逐项核实候选包并出具交付回执，绑定契约、制品及各项证据摘要：〔待候选冻结后填：交付回执编号与 SHA-256〕。

4. 逐项核验发布条件，全部满足后才可运行全量候选门：

   - [ ] **候选门**：`check-release` 带 `--require-changelog`、`--lineage-mode candidate`、`--require-delivery-evidence`；候选提交与转换提交按发布账本的要求。候选提交为〔待候选冻结后填：C 的完整提交号〕，转换提交为〔待候选冻结后填：T 的完整提交号〕。
   - [ ] **同一候选树上的两项持续集成作业**：`verify` 与 `windows-tests` 均在同一棵候选树上通过；运行链接与作业号见第 2 步，结论为〔待候选冻结后填：两项作业的通过/失败与测试计数〕。
   - [ ] **发布审查签核 G9**：指定 Release Reviewer 对同一候选 C 独立签核，审查单元按惯例命名为 `REL-115.release-g9`；REVIEW 回执为〔待候选冻结后填：REVIEW-REL-115.release-g9-R<n> 与结论〕，未解决阻断为〔待候选冻结后填：阻断数〕。回退办法已在 Windows 与 Ubuntu 上演练过，见第 3 步。
   - [ ] **变更记录写明全部破例**：`project/CHANGELOG.md` 的 0.103.4 节逐条写明 `FIX-688` 的破例；`FIX-690` 与 `FIX-692` 的破例已分别随 K2 移出、随 K5 原生通道取消，不得再列为本版破例。`FIX-687` 的 `why_user` 与术语检查、`FIX-689` 的取行规则与规则 6 路径基准写在升级说明。变更记录 SHA-256 为〔待候选冻结后填：变更记录摘要〕；升级说明与[功能开关清单](feature-flags-0.103.4.md)随候选提交。
   - [ ] **发布与归档经用户确认**：发布内容摘要、发布后归档批次 A/B/C 的授权（`DEC-557` 要求逐批授权）、是否要求补做真实模型实跑、届时仍未裁决的事项，合并成一张提问单，发布前问一次；素材见 `.governance/materials/REL-115/confirmation-sheet-material.md`。用户确认记录为〔待用户确认：发布内容摘要、归档批次与决定编号、真实模型实跑要求；未确认前不得发布或归档〕。
   - [ ] **DSH 隔离实跑**：在隔离环境实跑一次 goal 路径结束（准入路径与树预算路径都含）、协调者登记 `path-switch`（会话内优先；被宿主 `workspace-write` 沙箱拒绝时按会话外命令登记并在证据里写明）、适配器自动 `goals.resume` 与较新原生轮准入的完整链路并留证据；证据必须写明 `registrar`（`coordinator-session` 或 `qa-script-outside-session`）、`registration_channel`（`in-session-tool`／`out-of-session-cli`）、`in_session_registration`、`implementer_participated=false` 与 `qa_identity`。只有会话外登记时标记 `ADAPTER_BRIDGE_PASS`，不得标 `ADMISSION PASS`；协调者段未验证时标 `NOT_VERIFIED`，不得宣称「不停会话」已通过。另核实宿主 `max_rounds` 上限实际执行方。证据为〔待候选冻结后填：链路回执、日志摘要、宿主 max_rounds 实测读数与登记字段〕。未验证通过不得发布。
   - [ ] **两个回放场景**：场景 A 用 DOC-030 的五张提问单（Q-0039 至 Q-0043，九问），新检查下至少六问被拒绝或降为披露，其余可问，题面不含系统术语，提问数降到只有用户必须裁决的数目；场景 B 用用户截图的预算暂停（阈值 140 万 token 与 9 小时，实际 902 万与 11 小时 13 分），有可验证进展时不停任务（预算线与用户上限同样只触发路径复核，不硬停）。两个场景的证据绑定最终候选树；之后新增的修复若触及提问登记或预算桥，合入后重放。回放回执为〔待候选冻结后填：场景 A/B 回执 SHA-256 与结论〕。

   上述条件齐备且 `REL-115.release-g9` 已通过、没有未解决阻断后，运行全量候选门：

   ```text
   python skills/software-project-governance/infra/verify_workflow.py check-release --version 0.103.4 --unit REL-115.release-g9 --require-changelog --lineage-mode candidate --require-delivery-evidence --json
   ```

5. 要求候选门退出码为 0，汇总、来源、交付、执行门及 DSH 升级回归全部通过。转换提交 T 必须以 C 为唯一直接父提交，账本只追加一次发布转换事件。再次校验本地账本，核对 T 的双平台 CI，并从 T 按第 3 步另行打包正式附件。分别登记两件制品的摘要：候选包与正式附件的字节数、SHA-256、npm integrity 为〔待候选冻结后填：两件制品摘要〕。候选门输出 SHA-256 为〔待候选冻结后填：完整输出摘要〕。

6. 按授权经 GitHub PR 保留提交历史合入主干。核对 T 已在主干历史中后，将标签 `v0.103.4` 指向 T，发布 GitHub Release 并上传正式附件。运行 `release-ledger --version 0.103.4` 核对远端标签。匿名下载，核对发行页摘要，在隔离目录安装并复验入口、版本与项目根。将结果补入签核记录：PR 编号为〔待候选冻结后填：PR 编号〕；合并提交为〔待候选冻结后填：合并提交完整提交号〕；标签与发行页为〔待候选冻结后填：标签目标与发行页地址〕；匿名下载摘要为〔待候选冻结后填：下载件 SHA-256 与隔离安装复验结论〕。

任一阶段出现身份、摘要或验收差异即停止发布，保留失败证据并按回退计划处置。

## 逐项验收读数核对表

| 任务 | 受理记录与验收读数 | 本版核对要点 | 状态 |
| --- | --- | --- | --- |
| AUDIT-175 | `.governance/change-triage/AUDIT-175.json`；报告 `.governance/materials/AUDIT-175/report-2026-12-16.md`（六项读数与判定、问题清单） | 17 项接触面逐处六项读数与判定；问题清单按用户代价排序；DOC-030 九问与预算暂停两个回放场景。回放结果一节待候选树出来后补。 | 排查报告已出，回放待候选树 |
| FIX-686 | `.governance/change-triage/FIX-686.json`；验收读数见版本计划对应条目；提交 `978ba7a5` 在发布分支；`EVD-2972`、`REVIEW-FIX-686-R3` | 义务键带审查者或受审范围；跨线登记不清除、不顶替；检查 30 的复审判断按线，检查 21 本版不改、不新增失败条件（`DEC-582`）；单线回归、旧记录可读。`DEC-582` 的验收文件范围扩张与根契约旧文件清单残留已披露。 | 已汇入发布分支，待候选冻结确认 |
| FIX-687 | `.governance/change-triage/FIX-687.json`；验收读数见版本计划对应条目与设计 v4；提交 `44f95763`、`f43beff8` 在发布分支；`EVD-2975`、`EVD-2976`、`REVIEW-FIX-687-R4`、`REVIEW-FIX-687-R5` | `why_user` 必填与完整性哈希；术语与技术词拒绝；维持现状降为披露；九问回归至少六问被拒/降级；旧格式双向可读；八种固定形状不变。第三个提交只改出处注释、版本钉台账与测试，用户行为不变。 | 已汇入发布分支，待候选冻结确认 |
| FIX-688 | `.governance/change-triage/FIX-688.json`；验收读数见版本计划对应条目与设计勘误页 `.governance/materials/FIX-688/design-v9a.md`；`EVD-2985`、`REVIEW-FIX-688-R10` | 只暂停目标、不扣留会话；同会话登记 `path-switch`；有成果提醒、无成果/打转换路径、连续空路径停放写交接；预算线与用户上限不硬停；用量未知只披露；隔离实跑登记字段与 `max_rounds` 执行方；两条已知限制：受限沙箱下会话内登记需用户当场批准，宿主重启后需人工恢复目标、之后由桥放行并写 `resumed_revision`；适配器重启恢复不在本版。 | 已汇入发布分支，待候选冻结确认 |
| FIX-689 | `.governance/change-triage/FIX-689.json`；验收读数见受理记录与设计 v3 + v4 + v4a；`EVD-2981`、`REVIEW-FIX-689-R6`；实现回执第 10 节 | 钩子第 13 步与全检第 17 项同一条取行规则；带真实理由的「不需要」放行；规则 6 宿主项目根；helper 不可用告警放行；helper 墙钟上限 2 秒，超过按缺陷处理；回退触发只有 helper 误拦。 | 已汇入发布分支，待候选冻结确认 |
| FIX-691 | `.governance/change-triage/FIX-691.json`；验收读数见 `DEC-599` 勘误、设计 v3 第 1 章 + v4 + v4a；`EVD-2980`、`EVD-2982`、`REVIEW-FIX-691-R6`、`REVIEW-FIX-691-R7` | 默认线 100 只披露并排期补审；用户上限按热文件加归档决策卷核验；超线输出 `review_debt` 与 `over_line_streak`；WIP 豁免只在 `merge` 边界，核验失败只对适用动作硬阻断（`DEC-609`）；V6、第 1 层、V1、检查 21 保留；策略语义字段与投影逐字节一致；白名单/开关不变。 | 已汇入发布分支，待候选冻结确认 |
| FIX-693 | `.governance/change-triage/FIX-693.json`；验收读数见 `DEC-599` 勘误、设计 v3 第 3 章 + v4 + v4a；`EVD-2979`、`REVIEW-FIX-693-R6` | 只问产品级完成定义/验收结果歧义；验收命令、预期输出、demo 证据、非用户可察觉工程阈值由执行者推导并留 assumption 五字段；产品级质量目标仍问；固定形状八种不变；存量执行包不会自动收窄。 | 已汇入发布分支，待候选冻结确认 |
| FIX-694 | `.governance/change-triage/FIX-694.json`；验收读数见 `DEC-594`、`DEC-599`、`DEC-601`、设计 v3 第 2 章 + v4 + v4a；`EVD-2977`、`REVIEW-FIX-694-R6` | 判据只写产品级完成定义；技术联动走协调者技术决定、独立复核、任务行下一次状态迁移引用决定号、披露；固定验收命令不在此列；不新增 `kind=technical`；历史单元不追溯改写。 | 已汇入发布分支，待候选冻结确认 |

## 归档授权批次（建议，供发布确认单逐批勾选）

以下为当前账本读数下的建议范围，候选冻结时由归档工具重新列出可归档行，数量与行号以工具清单为准；本清单只列批次，不执行归档。归档仍按 `DEC-557` 逐批授权。

| 批次 | 账本与建议范围 | 当前读数 | 建议 |
| --- | --- | --- | --- |
| A 证据账本（旧版本已闭环） | `.governance/evidence-log.md` 第 1–1600 行 | 约 1600 行；候选冻结时复核 | 建议归档；范围以归档工具清单为准 |
| B 决策账本（旧版本已生效） | `.governance/decision-log.md` 第 17–95 行（DEC-002 至 DEC-557） | 约 79 行 | 建议归档；范围以归档工具清单为准 |
| C 审查记录（旧版本已闭环） | `.governance/evidence-log.md` 第 1–1600 行中的 `REVIEW-*` 行 | 行数与条数候选冻结时复核 | 建议随批次 A 归档；范围以归档工具清单为准 |
| D 本版及紧邻过程记录（发布证据） | `.governance/evidence-log.md` 第 1601–1826 行；`.governance/decision-log.md` 第 96–138 行（DEC-558 至 DEC-603） | 当前约 226 行证据、43 行决策 | 建议发布后保留，暂不归档 |

## 已知限制与披露核对

- FIX-688 两条限制：(1) 受限沙箱（workspace-write）下，会话内登记 `path-switch` 需要用户当场批准；无人值守时只能会话外登记，协调者段如实记未验证，只有会话外登记时只能证明桥与适配器两段，不得宣称「不停会话」已通过（`DEC-603`、`DEC-607`、`DEC-610`）。(2) DSH 上目标处于暂停期间宿主重启，适配器不自动恢复；需要先在宿主里人工恢复目标，之后由桥放行并写入 `resumed_revision`，0.103.5 承接自动恢复（`DEC-603` 第 (3) 项）。
- 适配器脚本测试（`tests/*.mjs`）目前不在持续集成里运行；本版读数来自 Windows 本机与 Ubuntu 手工运行（Node 24.13.1，`EVD-2985` 的 Node 测试 65/65）。
- 隔离实跑采用本地脚本模型（真实宿主、真实驱动与适配器），真实模型实跑没有做，由用户在确认发布时决定是否要求补做（`DEC-597`）；协调者段未验证时不得宣称「不停会话」已通过（`DEC-603` 第 (4) 项）。
- FIX-689 规则 6 的路径基准改为宿主项目根；独立项目里若有存量行依赖插件包根作基准，可能由通过变成阻断，出路是把路径改对或改成理由；本仓库观察不到（`DEC-596` 第 (2) 项）。变更记录文字按 FIX-689 实现回执第 10.1、10.2 节落地。「路径后接句号再接说明文字」不在覆盖内；带中文原因时提交面板框线宽 4 列（纯外观）。
- 三次 `--no-verify` 提交的原因：`DEC-591` 是钩子第 13 步只读任务第一条带「用户影响」的证据行、不识别带说明的「不需要」；`DEC-593`、`DEC-598` 是把路径后面的句号算进路径。三种原因本版都由 FIX-689 修复。
- FIX-686 的根契约判据文字仍含旧文件清单，按 `DEC-582` 先例作为已知残留披露，不追溯改写；检查 21 本版不改、不新增失败条件，检查 30c 的 `files_unmatched` 面移出本版。
- 过程事件：2026-12-16 22:50–23:26，WSL 测试导出 `GIT_*` 环境变量，测试里的临时仓库用例把 72 个测试提交推到四条本地任务分支，并三次改写主仓库共享配置；已全部恢复并逐项核对（工作文件与在途改动无差异、无游离文件、无测试提交被推送、故障窗口内无正式提交）。根因是测试辅助函数不清理 `GIT_*`，登记为 FIX-695，不进本版；修正后的重跑方法为一次性隔离检出、按树号逐字节核对、全程不导出 `GIT_*`（`DEC-607`、`.governance/materials/AUDIT-175/incident-2026-12-16-git-dir-export.md`）。本事件不影响产品行为。
- 本地 Ubuntu 读数在 WSL 的一次性隔离检出里取，解释器是 Python 3.12.3，而持续集成用 3.11：基线树与各任务树各有 1 例 `ArchitectureFactSourceTests.test_architecture_fact_source_external_paths_do_not_call_is_relative_to` 因 3.12 标准库 `relative_to` 内部调用 `is_relative_to` 而失败，按「与基线树对照」陈述；PR 上的持续集成是权威读数（`DEC-607` 第 (5) 项）。
- `SKILL.md` 关键行为契约小节的字节预算：集成后实测 4,063 / 4,096 字节，余量 33（预算用例取法），用例为绿。以候选冻结树实测为准；集成时该小节若有别的增长，预算用例会再红（`REVIEW-FIX-691-R7` 观察）。
- FIX-691 的 P3 备注：`facts` 不可读时 `limit_applicable` 取 `true`，审查员判定可接受、无功能影响；本版不改，记入遗留清单，由 0.103.5 承接（`REVIEW-FIX-691-R7` 协调者处置）。
- 退回后续版本：FIX-688 的深度性能优化、`review_active` 持续状态口径、路径与证据文本长度上限、适配器重启恢复 → 0.103.5；FIX-691 的 facts 不可读时 `limit_applicable` 取值更正 → 0.103.5；K2 其余承接项 → 0.104.0（阈值校准）、0.106.0（结构化审查路径存储）、0.107.0（循环层熔断换路径）、0.109.0（语义评估、F-02 收敛单问）；FIX-692 原生通道 → 0.109.0。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
