# 0.103.5 发布核对清单

0.103.5 是进入 0.104.0 之前的缺口收口与治理收敛补丁（`DOC-032`、`DEC-677`、`DEC-678`、`DEC-679`）；发布授权为 `DEC-680`。版本计划由协调者维护，本清单只读引用。状态：发布前草案；尚未产生的候选提交、树号、持续集成运行号与作业号、包大小与摘要、独立交付回执、回退演练回执与签核记录一律保留占位（`<待填>`），不得以估计值代替。FIX-737 的治理数据清理与归档已按用户 2026-12-29 的 `DEC-557` 逐批授权（`DEC-686`）执行完成：证据账本 614,655 B（28s 0 ERROR、1 WARN advisory）、决策账本 190,428 B（0 ERROR/WARN），`check-archive-integrity` PASS，Check 13 历史引用基线已建立，残留单元与历史 WARN 按 `DEC-687` 处置；本版发布单元的归档完整性证据行待发布单元建立后写入。各项证据由 Release Reviewer 在 G9 签核时汇总到同一签核文件。在仓库根执行治理子命令时使用 `python skills/software-project-governance/infra/verify_workflow.py`。

1. **范围与只读检查**：对照[版本计划](version-plan-0.103.5.md)、受理记录与任务行核实本版范围：新增 `FIX-733` 至 `FIX-741`；移入/并入 `FIX-695` 至 `FIX-702`、`FIX-705`、`FIX-706`、`FIX-710`、`FIX-711`、`FIX-714`、`FIX-718` 至 `FIX-728`；前置 `MAINT-034`、`DOC-032`、`DOC-033`。核对版本投影、变更日志、发布文档与 Git 跟踪状态；依次运行 `release-projection`、`check-version-consistency`、`check-projection-sync`、`check-manifest-consistency --fail-on-issues`、`check-cross-references`、`check-archive-integrity` 与 `check-governance --level strict`。修复失败项，记录警告处置。本版候选树上的读数：`<待填：checks-0.103.5 九项检查退出码与结果>`、静态版本号钉子扫描 `<待填>`、`check-governance --fail-on-issues` `<待填>`。`check-projection-sync` 的库根 `CLAUDE.md` 是未跟踪的本地副本，若存在陈旧告警按实际读数单独披露，不作为发布内容。

2. **候选提交与发布账本（候选态）**：候选提交 `<待填：候选提交号>`、树 `<待填：候选树号>`、父提交 `<待填：父提交号>`。发布清单文件 `skills/software-project-governance/core/releases/0.103.5.json` 必须使用规范字节（NFC、键排序、紧凑分隔符、单个结尾 LF），在候选态满足 `release-ledger.schema.json`：`schema_version=1`、`version="0.103.5"`、`lifecycle_state="candidate"`、`provenance="native"`、`events=[]`、`effective_state={"lifecycle_state":"candidate","withdrawn":false,"amendments":[]}`、`artifacts.changelog="project/CHANGELOG.md"`、`artifacts.release_docs=[feature-flags-0.103.5.md, release-checklist-0.103.5.md, rollback-plan-0.103.5.md, version-plan-0.103.5.md]`、`artifacts.review_evidence=["docs/release/signoff-0.103.5.md"]`、`trust.candidate_commit` 为候选提交 40 位提交号或 `{"derivation":"git_commit_adding_path"}`（候选清单首次由候选冻结提交添加时用推导；转换提交按 `FIX-730` 后的 schema 直接写候选提交号）。在仓库根运行 `release-ledger --version 0.103.5 --no-remote`，核对 `state=PASS`、`trust_level=NATIVE_CANDIDATE`、`candidate_commit=<候选提交>`、`event_identity_digest=<待填>`、`issues=[]`（原件 `<待填：checks/release-ledger-0.103.5.out 及 SHA-256>`）。核对 GitHub Actions 中 `verify` 与 `windows-tests` 两个作业实际检出的合并提交树等于候选树：运行 `<待填：CI 运行链接>`；`verify` 作业 `<待填：job_id>`，`Ran <待填> tests`、`OK (skipped=<待填>)`（通过 `<待填>`），日志 SHA-256 `<待填>`；`windows-tests` 作业 `<待填：job_id>`，`Ran <待填> tests`、`OK (skipped=<待填>)`（通过 `<待填>`），日志 SHA-256 `<待填>`；无「Unexpected Ubuntu skip」。

3. **候选包、回退演练与独立验收**：用 `git archive --format=zip --output=<隔离目录>/candidate.zip <候选提交>` 导出候选到隔离目录，解包后在包根运行 `npm pack --offline --ignore-scripts --json`。记录字节数、SHA-256、npm integrity 及打包环境：`<待填：文件数、字节数、SHA-256、integrity、shasum、解包字节数、file_tree_sha256、Node/npm 版本、facts.json SHA-256>`。包与导出树逐文件比对：`<待填：相同/缺失/内容不同/包内独有/未打包受控文件数>`。按[回退计划](rollback-plan-0.103.5.md)在 Windows 与 Ubuntu 上演练回退，四阶段均通过，记录两份演练回执摘要：`<待填：Windows 回退回执与包级记录路径、字节数、SHA-256、命令数及四阶段结论>`；`<待填：Ubuntu 回退回执与包级记录路径、字节数、SHA-256、命令数及四阶段结论>`。独立验收者按交付契约逐项核实候选包并出具交付回执：`<待填：QA 单元、验收人、.governance/delivery-contract.json、.governance/delivery-receipt.json 与验收说明的字节数/SHA-256/三项结论>`。

4. **逐项核验发布条件（版本计划第五节）**，全部满足后才可运行全量候选门：

   - [ ] **候选门**：`check-release` 带 `--version 0.103.5`、`--require-changelog`、`--lineage-mode candidate`、`--require-delivery-evidence`（并绑定本版发布审查单元 `<待填：REL-xxx.release-g9>`），按 0.103.4 起的发布门口径运行（A 类照拦、B 类限定到本版任务、C 类只报告、只认失败级、环境三档）；候选提交与转换提交按发布账本要求。正式候选门读数：`<待填：退出码、pass、issues、汇总/来源/交付/执行门及 DSH 升级回归、输出原件 SHA-256>`。预检读数不是正式门，须另行记录。
   - [ ] **同一候选树上的两项持续集成作业**：`verify` 与 `windows-tests` 在同一棵候选树上通过，实际检出树均等于候选树；记录运行链接、作业号、测试数、跳过数、日志 SHA-256（`<待填>`）。
   - [ ] **发布审查签核 G9**：指定 Release Reviewer 对同一候选独立签核，审查单元 `<待填：REL-xxx.release-g9>`，结论 `<待填：APPROVED/APPROVED_WITH_NOTES、未解决阻断数、报告路径/字节数/SHA-256>`；回退办法已在 Windows 与 Ubuntu 上演练，见第 3 步。
   - [ ] **变更记录与披露**：`project/CHANGELOG.md` 的 0.103.5 一节写明本版范围、按 `DEC-558` 先例登记的破例（`FIX-734` 恢复标记、`FIX-733` 适配器超时/锁状态、`FIX-702` 逐问依据、`FIX-721` 撤回选项与文件、`FIX-720` 账本锚点，及 `FIX-698`/`FIX-722` 的提交核对行为面）与「本版改动的、用户以前确认过的规则」的核对结果（本版未改动 0.103.4 已确认规则）；写明已知限制与未验证项；升级说明与[功能开关清单](feature-flags-0.103.5.md)随候选提交。变更记录 SHA-256 在转换提交后由协调者填入：`<待填>`。
   - [ ] **发布授权**：合入主干、打标签与发行之前取得发布授权（一次问清）；本版授权为 `DEC-680`，确认单须覆盖本版范围、`DEC-558` 破例与未验证项（真实模型、GUI、协调者段 `NOT_VERIFIED`、FIX-737 归档状态）；授权记录 `<待填>`。
   - [x] **FIX-737 归档授权与证据（版本计划 B2–B4、第五节第 6 项）**：已按 `DEC-557` 取得用户 2026-12-29 逐批授权（`DEC-686`：主迁移 v0.1.0~0.103.4 27 任务行/94 决定/288 证据；补充 7 条早期未写版本任务行及 25 证据/16 REVIEW/7 TRIAGE）；备份 242 个文件并留 manifest；执行日志 `.governance/materials/FIX-737/archive-execution-20261229.log`。收敛读数：28s 0 ERROR、1 WARN advisory（证据账本 614,655 B、决策账本 190,428 B）、`check-archive-integrity` PASS、Check 13 基线 exit 0、Check 18d-RB2/30 历史 WARN 按 `DEC-687` 逐条决定记录、残留 active 单元审计见 `.governance/materials/FIX-737/ledger-audit-2026-12-29.md`。本版发布单元 `<待填：REL-116.release-g9>` 的归档完整性证据行必须存在且通过（G9 替代停点）（`<待填：证据号>`）。
   - [ ] **回放、隔离实跑与未验证项**：0.103.4 回放 A③/④、B④/⑦、C 目标级及 DSH 隔离实跑缺口按版本计划与 FIX-735/FIX-733 处理：记录补验结果或按现行规则的关闭依据（`<待填>`）；DSH 隔离实跑同场景复跑通过且无残留目标锁（`<待填：回执与摘要>`）；真实模型与 GUI 实跑、协调者会话内登记段仍按 `DEC-630` 由用户决定补验，补验前如实记录为未验证（`<待填：状态>`）。FIX-736 文档记录的两条 workspace-write 调用形态读数不能替代本候选树的独立复跑证据。
   - [ ] **升级说明与功能开关清单**：`docs/release/feature-flags-0.103.5.md` 随候选提交；确认 `GOVERNANCE_GOAL_BRIDGE`、`GOVERNANCE_ENFORCEMENT`、`GOVERNANCE_LEGACY_BEHAVIOR` 与审查债登记项沿用 0.103.4 语义，破例项逐条列出（`<待填：核对记录>`）。
   - [ ] **回退演练**：Windows 与 Ubuntu 回退演练通过（见第 3 步），记录 `<待填>`。

   上述条件齐备且 G9 通过、没有未解决阻断后，运行全量候选门：

   ```text
   python skills/software-project-governance/infra/verify_workflow.py check-release --version 0.103.5 --unit <发布审查单元> --require-changelog --lineage-mode candidate --require-delivery-evidence --json
   ```

5. **转换提交与正式附件**：要求候选门退出码为 0，汇总、来源、交付、执行门及 DSH 升级回归全部通过。转换提交 T 必须以候选提交为唯一直接父提交，账本只追加一次 `candidate_to_released` 转换事件：`lifecycle_state` 与 `effective_state.lifecycle_state` 改为 `released`，`effective_state.amendments=[]`、`withdrawn=false`，`trust.candidate_commit` 直接写候选提交号，事件 `claims` 按 0.103.4 口径填写候选提交/树、双平台 CI、候选代码审查、交付回执、正式候选门、G9 审查单元与报告摘要、`release_window_utc_date`、`public_reports`、`review_evidence` 与签名候选包摘要（各值 `<待填>`）；事件 `recorded_at` 用 UTC 时间，事件 `integrity` 为去掉 `integrity` 后规范 JSON（NFC、键排序、紧凑分隔符、无结尾 LF）的 SHA-256，事件按 `(recorded_at,id)` 排序。再次校验本地账本（`release-ledger --version 0.103.5 --no-remote`、`check-release --lineage-mode candidate` 与转换后 `--lineage-mode released --release-commit <T>`），核对 T 的双平台 CI，并从 T 按第 3 步另行打包正式附件。正式候选门输出 SHA-256 `<待填>`；候选包见第 3 步，正式附件摘要记入发行回执。

6. **合入、标签、发行与收尾**：按授权经 GitHub PR 保留提交历史合入主干。核对 T 已在主干历史中后，将标签 `v0.103.5` 指向 T，发布 GitHub Release 并上传正式附件。运行 `release-ledger --version 0.103.5` 核对远端标签。匿名下载，核对发行页摘要，在隔离目录安装并复验入口、版本与项目根。合并提交、标签目标、发行页地址、下载件 SHA-256 与隔离安装复验结论记入发行回执与 GitHub Release，不写入本清单与签核记录。按 P9 同步本地主干与活动分支、清理已合入的临时分支并记入收尾回执；退役或未合入的候选分支按已有授权保留。按 FIX-728（`skills/release-checklist/SKILL.md`、`skills/stage-release/SKILL.md`）执行发布收尾清理并留一条清理记录：清理发布过程产生的临时文件（临时目录复跑日志、审查用工作树、隔离检出、中间包与备份等），保留发布证据、回执、账本与发行件，记录清理与保留对象的位置与大小。

7. **发布后收尾与 0.104.0 收敛核对**：按逐版收尾规程留证；逐项给出进入 0.104.0 的收敛门槛读数（版本计划第四节：范围完成、验收闭合、治理健康、账本一致、质量门与例外），并记录发布单元的归档完整性证据行与逐批归档授权回执；未清零项须由用户裁决并留痕，否则不得启动 0.104.0。

任一阶段出现身份、摘要或验收差异即停止发布，保留失败证据并按[回退计划](rollback-plan-0.103.5.md)处置。

## 逐项验收读数核对表

| 任务 | 受理记录与验收读数 | 本版核对要点 | 状态 |
| --- | --- | --- | --- |
| FIX-733 | `.governance/change-triage/FIX-733.json`；提交 `7ef8e7c5` 与 `test_fix733_dsh_policy_lock.py`、`tests/dsh-policy-lock.test.mjs` | 策略超时 20 秒、Python 目标锁等待 5 秒、结构化 `LOCK_CONTENTION`、清理自持目标锁；根因与复现归档；同场景隔离复跑通过且零残留锁（证据 `<待填>`） | 代码已提交；隔离复跑证据待取 |
| FIX-734 | `.governance/change-triage/FIX-734.json`；提交 `0eda972d`、`test_fix734_dsh_restart_recovery.py`、`tests/dsh-restart-recovery.test.mjs`；`DEC-683` | 恢复标记格式/限额/权限、同会话一次自动恢复与删除、缺失/损坏标记披露与恢复流程、跨会话提示、孤立标记不清理；`DEC-558` 破例已登记 | 代码与测试已提交；候选树读数 `<待填>` |
| FIX-735、FIX-739、FIX-740 | 提交 `35bf7d25`；`docs/research/fix707-analysis-gap-recheck-0.103.5.md`；`test_goal_bridge.py`、`test_perf_protocol.py` | FIX-707 §11 逐项补核及未能核实项登记；`LineAttributionTests` 进入本地测试主体；性能阈值口径与 `architecture-baseline.json` 对齐；真实模型/GUI/协调者段未验证如实保留 | 文档与测试提交已落库；补验状态 `<待填>` |
| FIX-736 | `.governance/change-triage/FIX-736.json`；提交 `e753db40`；`adapters/dsh/README.md` | workspace-write 免批准直接调用形态、read-only 边界、无命令级白名单与用户同意的放宽路径；不宣称真实模型/GUI 通过 | 文档已提交 |
| FIX-737 | `.governance/change-triage/FIX-737.json`；提交 `7f94ef8b`；`DEC-686`、`DEC-687`；`.governance/materials/FIX-737/ledger-audit-2026-12-29.md` | B2 28s ERROR 清零（证据 614,655 B/决策 190,428 B，0 ERROR、1 WARN advisory）；B3 Check 13 基线 exit 0、18d-RB2/30 逐条决定记录；B4 残留单元审计处置、REL-111 保持 DEC-558 停放；`check-archive-integrity` PASS；发布单元归档完整性证据行待发布单元建立后写入（`<待填>`） | 已完成（发布单元证据行待填） |
| FIX-738、FIX-705、FIX-699 | 提交 `5ca08026` | 双平台 CI 运行 `tests/*.mjs` 与检查 10 M5 记录范围门；Node 测试 Windows 清理竞态修复；`SKILL.md` 第 10/11 条措辞与 m0 清单钉同步 | 已提交；双平台 CI `<待填>` |
| FIX-741、FIX-720 | 提交 `e69d7d2e`、`test_fix741_check30_boundaries.py`、`test_fix720_path_window_anchor.py` | 七条 V7 边界逐条收紧/接受；`path_window` 锚点、旧事件兼容、展示行不一致披露；`DEC-558` 破例已登记 | 已提交 |
| FIX-714、FIX-721 | 提交 `dca7464b`、`test_fix714_answer_label_validation.py`、`test_fix721_triage_identity.py` | 选中标签属于实际发出的选项；重复任务编号拒绝；`--withdraw` 归档/事件/回滚；`DEC-558` 破例已登记 | 已提交 |
| FIX-701、FIX-702 | 提交 `07462df2`、`test_fix701_question_paraphrase.py`、`test_fix702_question_receipt_basis.py` | 词形归一化、`guarantee=self_only` 披露、逐问依据、旧回执可读、无依据旧调用仍取消；`DEC-558` 破例已登记 | 已提交 |
| FIX-718、FIX-726 | 提交 `8d5e0e27`、`test_fix718_target_lock_pid.py`、`test_fix726_task_id_shape.py` | 已死 PID 目标锁接管、存活 PID 600 秒窗口、只读探测、严格任务编号；回退边界 | 已提交 |
| FIX-723、FIX-700、FIX-711、FIX-706、FIX-719 | 提交 `4d6b7a82`、`030e8544`、`6983475d` | 检查 30 共享声明式模式门禁与有界整数样本；按解释器校准启动导入预算；只留记录登记门格单一规则 | 已提交 |
| FIX-695、FIX-697、FIX-724、FIX-727、FIX-696 | 提交 `4c5fc4b6`、`2b3e6f56` | Git 环境隔离、Python 3.12/PYTHONPATH 适配、遗留 e2e 夹具双平台处置 | 已提交 |
| FIX-710、FIX-698、FIX-722 | 提交 `050a2069`、`cdd6c02b` | 关联工作树治理根按账本文件判定；无冲突已审 cherry-pick 沿用审查；背书框架封闭豁免与检查 18 同判定；钩子字节自升级 | 已提交 |
| FIX-725、FIX-728 | 提交 `d8abad1f`、`27757442` | 工具目录措辞对齐；发布收尾临时文件清理与记录要求 | 已提交 |
| DOC-032、DOC-033、MAINT-034 | 提交 `4d79aefa`、`5c1197f9`；`EVD-3239` | 版本计划、P-v8/P13 投影、账本收尾对齐；0.104.0 收敛门槛见版本计划第四节 | 已完成（前置） |

## 已知限制与披露核对

- 真实模型与 GUI 实跑未进行；协调者会话内登记段 `NOT_VERIFIED`；按 `DEC-630` 在用户提供密钥或批准条件时补验，补验前保持未验证。
- FIX-733 修复根因与回归已落库，但同场景 DSH 隔离复跑与零残留目标锁证据须在签核前重取；FIX-736 只改文档，其隔离 `sdk-preset` 读数不替代候选树复跑。
- FIX-737 的账本归档、完整性验证与残留单元审计已完成（`DEC-686`/`DEC-687`）；归档按 `DEC-557` 取得 0.103.5 自身逐批授权，归档批次不可逆，回退不撤销；REL-111 保持 `DEC-558` 停放、不归档；Check 18d-RB2/30 历史 WARN 已逐条解释并留决定记录。
- FIX-739 补核报告中部分核实/未能核实项按 `docs/research/fix707-analysis-gap-recheck-0.103.5.md` 第 4 节保留（含站点全量逐行初判、更早到限清单、提问分项耗时、外部分布与站点 H3 等），未以推测补全。
- FIX-734 恢复标记是本版新增私有盘上状态（`DEC-683`、`DEC-558` 破例）；标记缺失/损坏、跨会话、孤立标记的处置边界见变更记录与回退计划。
- FIX-702/721/720 的新选项与持久化字段按 `DEC-558` 破例披露；旧格式回执与旧事件可读，不追溯改写。
- 本版 0.103.4 的已知限制中已被 FIX-733/734/736 覆盖或调整的部分，以本清单与签核的当前读数为准；未覆盖部分（如 FIX-689 规则 6 路径基准、81 个已修剪快照树钉子按 `DEC-658` 披露、RISK-036 外部跟踪项）继续保留。
- RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
