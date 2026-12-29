# 0.103.5 发布核对清单

0.103.5 是进入 0.104.0 之前的缺口收口与治理收敛补丁（`DOC-032`、`DEC-677`、`DEC-678`、`DEC-679`）；发布授权为 `DEC-680`。版本计划由协调者维护，本清单只读引用。状态：候选 C1（`a3fc43cd`）的正式候选门因 FIX-742 性能回归失败并按 `DEC-689` 重新冻结为候选 C2；候选 C2（`b224d560`）的 CI 运行 52534115736 `verify` 作业失败 3 项（静态守护），FIX-742 R2 修复提交 `7d3a9162` 后按 `DEC-690` 重新冻结为候选 C3；候选 C3 的 CI、候选包、回退演练、独立验收、FIX-733 复跑、G9 签核与正式候选门待重取，未产生的值保留 `<待填>`，不以估计值代替。FIX-737 的治理数据清理与归档已按用户 2026-12-29 的 `DEC-557` 逐批授权（`DEC-686`）执行完成：证据账本 617,692 B（28s 0 ERROR、1 WARN advisory）、决策账本 192,340 B（0 ERROR/WARN；归档完成时 614,655/190,428 B），`check-archive-integrity` PASS，Check 13 历史引用基线已建立，残留单元与历史 WARN 按 `DEC-687` 处置；任务 REL-116 的 G9 归档完整性证据行 EVD-3279 已写入（`archive.py verify --record-evidence --task REL-116 --gate G9`，Pass=True；非单元级）。候选 C1/C2 的 CI、候选包、交付回执、回退演练、FIX-733 复跑与 G9 签核只作历史，不用于候选 C3。在仓库根执行治理子命令时使用 `python skills/software-project-governance/infra/verify_workflow.py`。

1. **范围与只读检查**：对照[版本计划](version-plan-0.103.5.md)、受理记录与任务行核实本版范围：新增 `FIX-733` 至 `FIX-742`（`FIX-742` 为候选 C1 正式门发现的 path_window 性能回归修复）；移入/并入 `FIX-695` 至 `FIX-702`、`FIX-705`、`FIX-706`、`FIX-710`、`FIX-711`、`FIX-714`、`FIX-718` 至 `FIX-728`；前置 `MAINT-034`、`DOC-032`、`DOC-033`。核对版本投影、变更日志、发布文档与 Git 跟踪状态；依次运行 `release-projection`、`check-version-consistency`、`check-projection-sync`、`check-manifest-consistency --fail-on-issues`、`check-cross-references`、`check-archive-integrity`、`check-sequential-ids --fail-on-issues` 与 `check-governance --level strict --fail-on-issues`。修复失败项，记录警告处置。候选 C3 树上的读数在冻结后重取并记入 `.governance/materials/REL-116/checks-c3/`；C1 读数只作历史。`check-projection-sync` 的库根 `CLAUDE.md` 是未跟踪的本地副本，若存在陈旧告警按实际读数单独披露，不作为发布内容。

2. **候选提交与发布账本（候选态）**：候选 C3 提交 `<待填：C3 提交号>`、树 `<待填：C3 树号>`、唯一父提交 `7d3a9162d2db16abb08f771852c9fc113a85f720`（FIX-742 修复提交）。发布清单文件 `skills/software-project-governance/core/releases/0.103.5.json` 必须使用规范字节（NFC、键排序、紧凑分隔符、单个结尾 LF），在候选态满足 `release-ledger.schema.json`：`schema_version=1`、`version="0.103.5"`、`lifecycle_state="candidate"`、`provenance="native"`、`events=[]`、`effective_state={"lifecycle_state":"candidate","withdrawn":false,"amendments":[]}`、`artifacts.changelog="project/CHANGELOG.md"`、`artifacts.release_docs=[feature-flags-0.103.5.md, release-checklist-0.103.5.md, rollback-plan-0.103.5.md, version-plan-0.103.5.md]`、`artifacts.review_evidence=["docs/release/signoff-0.103.5.md"]`、`trust.candidate_commit` 沿用候选冻结提交首次添加清单时的推导对象。按 `DEC-673`/`DEC-689`/`DEC-690` 先例，在该分支运行 `release-ledger --version 0.103.5 --no-remote` 会把推导候选提交指回首次添加清单的候选 C1 `a3fc43cd`（只作历史），候选 C3 的转换由 T 直接写 C3 提交号；核对 `state=PASS`、`trust_level=NATIVE_CANDIDATE`、`event_identity_digest=37517e5f3dc66819f61f5a7bb8ace1921282415f10551d2defa5c3eb0985b570`、`issues=[]`，记录 C3 读数原件与 SHA-256。核对 GitHub Actions 中 `verify` 与 `windows-tests` 两个作业在候选 C3 上实际检出的合并提交树等于候选树；记录运行地址、合并提交、作业号、测试读数与日志 SHA-256（`<待填：C3 CI>`）。

3. **候选包、回退演练与独立验收**：用 `git archive --format=zip --output=<隔离目录>/candidate.zip <候选提交>` 导出候选 C3 到隔离目录，解包后在包根运行 `npm pack --offline --ignore-scripts --json`，记录字节数、SHA-256、npm integrity/shasum、文件数、解包字节、file_tree_sha256、facts.json SHA-256，并逐文件比对包与导出树（`<待填：C3 候选包读数>`）。按[回退计划](rollback-plan-0.103.5.md)在 Windows 与 Ubuntu 上演练回退，记录四阶段、命令数、快照恢复、用户文件与权限保持读数（`<待填：C3 回退演练>`）。独立验收者按交付契约逐项核实候选 C3 包并出具交付回执：`.governance/delivery-contract.json`、`.governance/delivery-receipt.json`、验收说明的字节数/SHA-256 与三项结论（`<待填：C3 QA 验收>`）。

4. **逐项核验发布条件（版本计划第五节）**，全部满足后才可运行全量候选门：

   - [ ] **候选门**：`check-release` 带 `--version 0.103.5`、`--unit REL-116.release-g9-c3`、`--require-changelog`、`--lineage-mode candidate`、`--require-delivery-evidence`，按 0.103.4 起的发布门口径运行；正式候选门读数：`<待填：C3 check-release 退出码、pass、issues、汇总/来源/交付/执行门及 DSH 升级回归、输出原件 SHA-256>`。预检读数不是正式门。
   - [ ] **同一候选树上的两项持续集成作业**：`verify` 与 `windows-tests` 在候选 C3 树上通过，实际检出树均等于候选树（`<待填：C3 CI>`）。
   - [ ] **发布审查签核 G9**：指定 Release Reviewer 对候选 C3 独立签核，审查单元 `REL-116.release-g9-c3`，结论与报告 `<待填：C3 G9 结论、未解决阻断数、报告路径/字节数/SHA-256>`；回退办法已在 Windows 与 Ubuntu 上演练，见第 3 步。
   - [ ] **变更记录与披露**：`project/CHANGELOG.md` 的 0.103.5 一节写明本版范围、破例（`FIX-734` 恢复标记、`FIX-733` 适配器超时/锁状态、`FIX-702` 逐问依据、`FIX-721` 撤回选项与文件、`FIX-720` 账本锚点、`FIX-698`/`FIX-722` 的提交核对行为面）与「本版改动的、用户以前确认过的规则」核对；`FIX-742` 为非破例性能修复；写明已知限制与未验证项；升级说明与[功能开关清单](feature-flags-0.103.5.md)随候选 C3 提交。变更记录 SHA-256 在转换提交 T 填入：`<待填>`。
   - [ ] **发布授权**：合入主干、打标签与发行之前取得发布授权；本版授权为 `DEC-680`（用户 2026-12-29 指示完成 0.103.5 收口并发布）；候选 C3 重冻结按 `DEC-689`/`DEC-690` 沿用同一授权。
   - [x] **FIX-737 归档授权与证据（版本计划 B2–B4、第五节第 6 项）**：已按 `DEC-557` 取得用户 2026-12-29 逐批授权（`DEC-686`）；备份 242 个文件并留 manifest；执行日志 `.governance/materials/FIX-737/archive-execution-20261229.log`；28s 0 ERROR、1 WARN advisory；`check-archive-integrity` PASS；Check 13 基线 exit 0；Check 18d-RB2/30 历史 WARN 按 `DEC-687`/`DEC-688` 逐条决定记录；残留 active 单元审计见 `.governance/materials/FIX-737/ledger-audit-2026-12-29.md`；任务 REL-116 的 G9 归档完整性证据行 EVD-3279 已写入（Pass=True；非单元级）。
   - [ ] **回放、隔离实跑与未验证项**：FIX-735 验证报告 `.governance/materials/FIX-735/verification-2026-12-29.md`（A③/A④/B④/B⑦/C 的补验或按现行规则关闭依据；真实模型、GUI 与协调者会话内登记段保持 `NOT_VERIFIED`）；FIX-733 同场景隔离复跑在候选 C3 快照上重取（`<待填：C3 复跑日志与摘要>`）；FIX-736 文档读数不替代候选树独立复跑，候选树隔离复跑与真实环境证据按 `NOT_VERIFIED` 保留。
   - [ ] **升级说明与功能开关清单**：`docs/release/feature-flags-0.103.5.md` 随候选 C3 提交；确认既有开关语义沿用 0.103.4，破例项与 `FIX-742`（无新开关）逐条列出（`<待填：C3 核对记录>`）。
   - [ ] **回退演练**：候选 C1/C2 演练通过只作历史；候选 C3 的 Windows 与 Ubuntu 回退演练在第 3 步重取并记录。

   上述条件齐备且 G9 通过、没有未解决阻断后，运行全量候选门：

   ```text
   python skills/software-project-governance/infra/verify_workflow.py check-release --version 0.103.5 --unit REL-116.release-g9-c3 --require-changelog --lineage-mode candidate --require-delivery-evidence --json
   ```

5. **转换提交与正式附件**：要求候选门退出码为 0，汇总、来源、交付、执行门及 DSH 升级回归全部通过。转换提交 T 必须以候选 C3 为唯一直接父提交，账本只追加一次 `candidate_to_released` 转换事件：`lifecycle_state` 与 `effective_state.lifecycle_state` 改为 `released`，`effective_state.amendments=[]`、`withdrawn=false`，`trust.candidate_commit` 直接写候选 C3 提交号；事件 `claims` 按 0.103.4 口径填写候选提交/树、双平台 CI、候选代码审查、交付回执、正式候选门、G9 审查单元与报告摘要、`release_window_utc_date`、`public_reports`、`review_evidence` 与签名候选包摘要（各值在 T 填入）；事件 `recorded_at` 用 UTC 时间，事件 `integrity` 为去掉 `integrity` 后规范 JSON（NFC、键排序、紧凑分隔符、无结尾 LF）的 SHA-256。再次校验本地账本（`release-ledger --version 0.103.5 --no-remote`、`check-release --lineage-mode released --release-commit <T>`），核对 T 的双平台 CI，并从 T 按第 3 步另行打包正式附件。

6. **合入、标签、发行与收尾**：按授权经 GitHub PR 保留提交历史合入主干；核对 T 已在主干历史中后将标签 `v0.103.5` 指向 T，发布 GitHub Release 并上传正式附件；匿名下载核对发行页摘要并在隔离目录安装复验入口、版本与项目根；合并提交、标签目标、发行页地址、下载件 SHA-256 与隔离安装复验结论记入发行回执与 GitHub Release，不写入本清单与签核记录。按 P9 同步本地主干与活动分支、清理已合入的临时分支并记入收尾回执；按 FIX-728 清理发布过程临时文件并留清理记录。

7. **发布后收尾与 0.104.0 收敛核对**：按逐版收尾规程留证；逐项给出进入 0.104.0 的收敛门槛读数（版本计划第四节）并记录发布单元归档完整性证据行与逐批归档授权回执；未清零项须由用户裁决并留痕，否则不得启动 0.104.0。

任一阶段出现身份、摘要或验收差异即停止发布，保留失败证据并按[回退计划](rollback-plan-0.103.5.md)处置。

## 逐项验收读数核对表

| 任务 | 受理记录与验收读数 | 本版核对要点 | 状态 |
| --- | --- | --- | --- |
| FIX-733 | `.governance/change-triage/FIX-733.json`；提交 `7ef8e7c5` 与 `test_fix733_dsh_policy_lock.py`、`tests/dsh-policy-lock.test.mjs` | 策略超时 20 秒、Python 目标锁等待 5 秒、结构化 `LOCK_CONTENTION`、清理自持目标锁；根因与复现归档；候选 C3 同场景隔离复跑待重取 | 代码已提交；C3 复跑待取 |
| FIX-734 | `.governance/change-triage/FIX-734.json`；提交 `0eda972d`、`test_fix734_dsh_restart_recovery.py`、`tests/dsh-restart-recovery.test.mjs`；`DEC-683` | 恢复标记格式/限额/权限、同会话一次自动恢复与删除、缺失/损坏标记披露与恢复流程、跨会话提示、孤立标记不清理；`DEC-558` 破例已登记 | 代码与测试已提交；C3 CI 待取 |
| FIX-735、FIX-739、FIX-740 | 提交 `35bf7d25`；`docs/research/fix707-analysis-gap-recheck-0.103.5.md`；`test_goal_bridge.py`、`test_perf_protocol.py` | FIX-707 §11 逐项补核及未能核实项登记；`LineAttributionTests` 进入本地测试主体；性能阈值口径对齐；真实模型/GUI/协调者段未验证如实保留 | 文档与测试提交已落库；补验已记录 |
| FIX-736 | `.governance/change-triage/FIX-736.json`；提交 `e753db40`；`adapters/dsh/README.md` | workspace-write 免批准直接调用形态、read-only 边界、无命令级白名单与用户同意的放宽路径；不宣称真实模型/GUI 通过 | 文档已提交 |
| FIX-737 | `.governance/change-triage/FIX-737.json`；提交 `7f94ef8b`；`DEC-686`、`DEC-687`；`.governance/materials/FIX-737/ledger-audit-2026-12-29.md` | B2 28s ERROR 清零；B3 Check 13 基线 exit 0、18d-RB2/30 逐条决定记录；B4 残留单元审计处置、REL-111 保持 DEC-558 停放；`check-archive-integrity` PASS；EVD-3279 已写入 | 已完成 |
| FIX-742 | `.governance/change-triage/FIX-742.json`；提交 `0bd05bfa`、R2 `7d3a9162`；`REVIEW-FIX-742-R1`、`REVIEW-FIX-742-R2` | 单投影共享账本读取与索引；status 快速路径 `project` 段稳定不 `budget_exhausted`（实测 1.9–2.3s、deferred=[]）；FIX-720 锚点语义与独立调用新鲜度保持；R2 修复 CI 渲染器/静态守护（test_cli_diagnostics 60、test_fix717 172、test_fix742 8 tests OK） | 已提交并独立审查；C3 CI 待取 |
| FIX-738、FIX-705、FIX-699 | 提交 `5ca08026` | 双平台 CI 运行 `tests/*.mjs` 与检查 10 M5 记录范围门；Node 测试 Windows 清理竞态修复；`SKILL.md` 第 10/11 条措辞与 m0 清单钉同步 | 已提交；C3 CI 待取 |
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
- FIX-733 根因、修复与回归已落库；候选 C1 的隔离复跑证据只作历史，候选 C3 冻结后重取；原 `run_all_v5.py` 驱动不可用、使用同布局重建脚本的限制保留。FIX-736 只改文档，其隔离 `sdk-preset` 读数不替代候选树复跑。
- FIX-737 的账本归档、完整性验证与残留单元审计已完成（`DEC-686`/`DEC-687`）；归档按 `DEC-557` 取得逐批授权，归档批次不可逆，回退不撤销；REL-111 保持 `DEC-558` 停放、不归档；Check 18d-RB2/30 历史 WARN 已逐条解释并留决定记录。
- FIX-739 补核报告中部分核实/未能核实项按 `docs/research/fix707-analysis-gap-recheck-0.103.5.md` 第 4 节保留，未以推测补全。
- FIX-734 恢复标记是本版新增私有盘上状态（`DEC-683`、`DEC-558` 破例）；标记缺失/损坏、跨会话、孤立标记的处置边界见变更记录与回退计划。
- FIX-702/721/720 的新选项与持久化字段按 `DEC-558` 破例披露；旧格式回执与旧事件可读，不追溯改写。
- FIX-742 只修复性能与投影索引，无新开关与持久数据；status 快速路径测试固定 `time.monotonic`，不直接守护 3000ms 预算；实测最慢 `duration_ms=2480ms`（协调者侧最高 2710ms），距 3000ms 预算余量约 290–520ms，Ubuntu/C3 CI 待复核，高负载下仍可能触及预算。
- 本版 0.103.4 的已知限制中已被 FIX-733/734/736 覆盖或调整的部分，以本清单与签核的当前读数为准；未覆盖部分（如 FIX-689 规则 6 路径基准、81 个已修剪快照树钉子按 `DEC-658` 披露、RISK-036 外部跟踪项）继续保留。
- RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
