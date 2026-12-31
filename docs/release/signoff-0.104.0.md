# 0.104.0 发布签核

状态：候选 `fdf661f1` 已通过 G9 独立签核（`APPROVED_WITH_NOTES`，未解决阻断 0）与正式候选门（退出码 0、`pass=true`、`issues=[]`），转换提交 T 已登记 released 发布清单，待发行。本文件记录 0.104.0 的候选提交、树号、发布条件核对与 Release Reviewer 的 G9 签核结论；发行回执、合入/标签/发行与发布后收尾在发行与收尾时取得并记入发行回执与收尾材料，不以估计值代替。

## 候选身份

- 版本：0.104.0（治理记录演进一期 minor）
- 候选提交：`fdf661f1686fbcd1809bfd0e9a4be8bc8a8b9f73`
- 候选树：`dd4f0e664979b23509b3586580be587b34bea88f`
- 父提交：`ffa84d14095d217fd8a3c9e49405bf49a7105845`
- 发布任务：REL-117
- 发布审查单元：`REL-117.release-g9`
- 发布授权：DEC-578（0.104.0 至 0.106.0 连续开工/发布授权）、DEC-696（启动 0.104.0）；实际发行与回滚环境授权由发布者在发行前核对并记入发行回执
- 合并请求：PR #74（head `fdf661f1...`，base `ffa84d14...`）

## 范围与验收

按 `docs/release/version-plan-0.104.0.md` 与 `docs/release/release-checklist-0.104.0.md`：D0（FEAT-143 度量基线与评测集）、D1（FEAT-144 只读 SQLite 投影索引）、D2（FEAT-145 检索入口与引用原件检查）、D3（FEAT-146 bootstrap 多单元紧凑索引与可选 `loop status --brief`）、D4（FEAT-147 只读进度面）、D12（FEAT-149 CI 能力探针与环境矩阵）。D11（FEAT-148 落盘瘦身）按 DEC-699 顺延至 0.105.0，E5、E6 不计入 0.104.0 验收，D11a 最迟随 0.105.0 交付；G7 不适用。REL-117 发布面附带 G6 原生评分器修复（`skills/software-project-governance/infra/baseline/read_chain_taskset.py` 增加 `import json`，回归 `test_tool_event_args_match_command_regex` 在 `skills/software-project-governance/infra/tests/test_baseline_probes.py`），已随候选提交并复跑。

已取得的验收读数与限制见版本计划第三节与发布核对清单第 4 步：E4 公开集/留出集 QA 评测达标（公开 id 4/4、literal 2/2、trace 1/1、rewrite 前五 5/6、paraphrase q9 0/1、缺席空；留出集 id 4/4、literal 2/2、trace 1/1、rewrite 前五 5/6、paraphrase q9 1/1、缺席空；留出集仅聚合披露）、QA 冷建 1.4136 s；G1 record-only、G2 scripted fresh-subprocess 70/70 且会话快照陈旧、G3 clean-fixture pass（real-repo WSL cross-mount 披露保留）、G4 pass 带披露（Check 30/30c WARN 非 PASS、Check 28s advisory ERROR）、G6 原生评分器已修复并复跑 exit 0 但 gate 级 not_measured、G8 待收尾正式首测。候选树只读检查、候选树 CI、候选包与独立交付验收、回退演练与 G9 独立审查均已在候选树上取得；候选树 full strict 读数 exit 0/`ok=true`/`issues_count=0`（Check 37 PASS，Check 30/30c WARN 163/140 非 PASS，Check 28s advisory ERROR `evidence-log.md` 659,922 B（644.5 KB；含 EVD-3288）/`decision-log.md` 209,935 B（205.0 KB）WARN，Check 44 new rows 0/historical skipped 2,490/no-date 541，复审有效性 not_measured；原件 `.governance/materials/REL-117/checks-candidate/check-governance-strict.out.txt` 112,823 B / `28107d0a…`）。QA 的 G1/G2/G3/G4/G6 与 E4 读数取自非冻结工作树（`ffa84d14` + 未提交发布面改动与 G6 评分器修复），候选树未重取这些 QA 读数，已在下方披露；G6 修复随候选提交 `fdf661f1` 并经候选 CI 验证，但 G6 gate 级 not_measured 不得写成 gate 达标；G1 record-only、G3 clean-fixture 口径与 real-repo WSL cross-mount、G4 Check 30/30c WARN 与 28s advisory 经 G9 备注接受并披露。

## 发布条件核对

- 候选门：`check-release --version 0.104.0 --unit REL-117.release-g9 --require-changelog --lineage-mode candidate --require-delivery-evidence --json` 退出码 0、`pass=true`、`issues=[]`、`report_only=[]`；版本一致性 PASS（2 条本地告警：未跟踪 `.governance/plan-tracker.md` 0.103.5 预期 0.104.0、未跟踪本地 `CLAUDE.md` bootstrap 0.103.5 陈旧 advisory）、来源门 PASS、交付验收 PASS（契约 `e6997f37…` / 回执 `ae63b350…`）、执行门 PASS（verify、governance health `--release-scope 0.104.0`、e2e-check `--release-scope 0.104.0`、unit tests 全部 exit 0）、DSH 升级回归 PASS（临时 `DSH_HOME`，real_home_writes 0）、变更记录 PASS、治理例外 0、发布文档 PASS、release_lineage candidate PASS、release_loop `REL-117.release-g9` PASS、投影与交叉引用 PASS、归档完整性 PASS、1.0.0 blockers PASS、`decision_projection=not_applicable`；输出原件 `.governance/materials/REL-117/checks/check-release-candidate-2.out` 14,270 B / SHA-256 `b61a8e6a00376fb44962e3409f2a6eabf40f49a0a8b4acfe81cb324e0571e32e`。首次正式门运行失败 3 项（清单缺 RISK-036 边界词、缺 `REL-117` 归档证据行、执行门 governance health），原件 `.governance/materials/REL-117/checks/check-release-candidate.json` 18,391 B / SHA-256 `8d3dc86970a0e510f3749be9c896faf39af39c722f895e274008e23d0894e1c2`；补边界词并写入 EVD-3288（`archive.py verify --record-evidence --task REL-117 --gate G9`）后重跑通过。
- 同一候选树 CI（verify 3.9/3.10/3.11、windows-tests、sqlite-selfbuilt-probe）：运行 [52958098978](https://github.com/peterwangze/software-project-governance/actions/runs/52958098978)，`head_sha=fdf661f1686fbcd1809bfd0e9a4be8bc8a8b9f73`，PR #74 合并检出提交 `5893c8720a9d05c684a5baad81dd18ba796b8b01` 的树 `dd4f0e664979b23509b3586580be587b34bea88f` 等于候选树；5 作业全部 success：verify 3.9（作业 163963971922，214 tests OK skipped=2，日志 48,152 B / `edac8d49...`）、verify 3.10（163963971728，214 tests OK skipped=2，日志 47,825 B / `e4f30264...`）、verify 3.11（163963971846，7969 tests OK skipped=11，日志 1,978,878 B / `fc202e42...`）、windows-tests（163963971237，6 tests OK skipped=1 + 187 tests OK skipped=1 + 27 tests OK skipped=1，日志 76,215 B / `9cc71686...`）、sqlite-selfbuilt-probe（163963971641，自编译 SQLite 3.51.3 FTS5 off/on 探针成功、no-FTS5 90 tests OK skipped=2、FTS5+WAL 60 tests OK，日志 53,068 B / `9400188a...`）
- 候选包与独立交付验收：候选包 `.governance/materials/REL-117/candidate/peterwangze-software-project-governance-plugin-0.104.0.tgz` 4,699,739 B / SHA-256 `7c36d7211af9df39e33b84d4ff5c902980d8b66d2be6ebb3464e37fd1b21e3d8`；703 文件 / 19,273,056 解包字节 / `file_tree_sha256=d5e2e1f9ae213dfc0764120bfc75264e2515830d33b805daa990fa4f8f3311cd`；`SHA256SUMS` 7/7 OK；包内 703/703 与候选树一致（QA 独立核对，本审查抽查一致）；交付契约 `.governance/delivery-contract.json` 1,040 B / `e6997f37...`，交付回执 `.governance/delivery-receipt.json` 6,257 B / `ae63b350...`，artifact/windows/ubuntu 均 PASS；独立验收 `distribution/acceptance.md` 12,319 B / `0cc90e55...` 结论 PASS。限制：`candidate.zip` 未保留（记录 6,700,168 B / `d786407b...`，无法独立重算；QA 已用 `git archive` 独立导出 925 文件并验证 703/703 blob 与 manifest 364/925 PASS）。
- 回退演练（Windows、Ubuntu）：`distribution/package-win.json` 38,720 B / `dff9823d...`、`rehearsal-win.json` 35,305 B / `b3ee1e1d...`、`package-ubuntu.json` 38,756 B / `cdc10015...`、`rehearsal-ubuntu.json` 35,046 B / `b8dc72c2...`；四份均 PASS，命令数 54/39/54/39（package 17+13+11+13，rehearsal 14+9+7+9）全部 exit 0；四阶段 0.103.5→0.104.0→0.103.5→0.104.0；rollback `snapshot_restored=true`、`restore_matches_baseline=true` 且 `after_restore_sha256` 等于各自基线树；Ubuntu `permissions_preserved=true`（package rollback；rehearsal 四阶段），Windows 不适用；rehearsal 四阶段 `project_changes=[]`、`samples_ran=false`；0.104.0 阶段 `governance-progress/1` 与 `governance-search/1` status ok、`zero_writes=true`、search `index_status=missing`/`source_fallback`；用户文件摘要按验收记录全阶段不变。
- 变更记录、功能开关与升级说明：`project/CHANGELOG.md` 0.104.0 一节、`docs/release/feature-flags-0.104.0.md`、`docs/release/rollback-plan-0.104.0.md`、`docs/release/version-plan-0.104.0.md` 随候选提交；已独立核对无新增环境变量、无不可逆迁移/新增权威账本格式，D11 按 DEC-699 顺延，Check 44 WARN-only、`governance-search --refresh` 唯一显式写入口、`governance-progress` 零写入、`governance-bootstrap/4` 只增字段、`loop status --brief` 可选、索引 WAL 白名单仅 `(linux, >=3.51.3)`。
- 发布账本与候选清单（`release-ledger --version 0.104.0 --no-remote`）：退出 0，`state=PASS`、`pass=true`、`issues=[]`、`trust_level=NATIVE_CANDIDATE`、`candidate_commit=fdf661f1686fbcd1809bfd0e9a4be8bc8a8b9f73`、`event_identity_digest=37517e5f3dc66819f61f5a7bb8ace1921282415f10551d2defa5c3eb0985b570`；清单 `skills/software-project-governance/core/releases/0.104.0.json` 541 B / `ed78a849...`，规范字节匹配，`lifecycle_state=candidate`、`events=[]`、`effective_state=candidate`、`provenance=native`。
- 发布授权核对：授权依据已核对为 DEC-578（0.104.0 至 0.106.0 连续开工/发布授权）与 DEC-696（启动 0.104.0）；实际发行与回滚环境授权由发布者在发行前核对并记入发行回执（本签核不代替实际投产/回滚授权）。
- 发布后收尾与 G8 正式读数：按逐版收尾规程（设计 §10.4）五步留证，G8 正式读数、清理回执、`closeout-0.104.0.md` 与目标对照表在收尾时取得并记入发行回执与收尾材料，不在本页预填。
- 已知限制与未验证项：见下节；其余见变更记录与核对清单。

## 已知限制与未验证项

- D11（FEAT-148）按 DEC-699 顺延至 0.105.0；E5、E6 不计入 0.104.0 验收；D11a 最迟随 0.105.0 交付；G7 不适用。
- D0：G1 record-only（有效日边界下新增行 0，边界日 19 行被排除，样本 <30 按 D0 定标 `not_evaluable_no_new_references`，外置正文/静默摘要待 D11a/D13）；G2 为 scripted fresh-subprocess 70/70（非人工/独立新代理会话）且会话快照陈旧（2026-12-30 / 0.103.5 / 仅提及 3/14 单元）；G3 为 clean-fixture pass，real-repo `/mnt/d` 跨挂载下 WSL bootstrap 仍 exit 2、`loops.state=invalid`（本地 `.governance/review-REL-109-R3.md` 的 Windows 绝对报告路径在 WSL 下不可读），gemini runtime 缺失 5/6，macOS/其他宿主未覆盖；G4 Check 30/30c 为 WARN 163/140（非 PASS；与 D0 基线同计数，按既有口径接受并披露），QA 非冻结工作树 Check 28s advisory ERROR：`evidence-log.md` 657,796 B > 650,000 B（超 7,796 B，`fatal_on_error=false`，不计入 `issues_count`），`decision-log.md` 209,935 B WARN，复审有效性 not_measured；候选树 full strict 读数为 `evidence-log.md` 659,922 B（644.5 KB；含 EVD-3288；超 9,922 B）、`decision-log.md` 209,935 B WARN、Check 44 new rows 0/historical skipped 2,490/no-date 541；本发布面不归档/不删除/不改写，归档/瘦身须按 DEC-557 取得用户逐批授权；G6 原生评分器已修复并复跑 exit 0，但 gate 级 not_measured（QA scripted transcript 非独立新代理会话；ABC 9 任务 `leak_rate=0.075`/`key_step_leaks=3`，全 12 任务 0.2885/6，`blocking=true` 非 gate pass；3 项未触发均为 AskUserQuestion-only；D1–D3 卡片读链未测；旧读链基线 null）；G8 正式首测待收尾；E1/E9 为 provisional baseline_0（DEC-697），E8/E9 部分字段如实记缺。
- D1–D4/D12：D1 基准语料仅四本热账+归档（237 文件），WAL 仅 Linux 自编译 ≥3.51.3 白名单，Windows 不覆盖，本地未跑 Python 3.9（CI 跑）；D2 rewrite n3 未命中、paraphrase q9 单列披露、Check 44 WARN-only 与 D6 翻转接线；D3 G5 P95 4,821 ms 恰等于目标上限、timeout/deferred 20/20 仅告警、7 项 P3 备注留后续；D4 3 秒预算为阶段间协作式检查、单阶段慢盘/大文件解析不可中断；D12 macOS 未覆盖、常规作业 SQLite 3.45.1、工作流文本测试存在硬编码脆弱点。其余见变更记录与核对清单。
- QA 读数（G1/G2/G3/G4/G6 与 E4）取自非冻结工作树（`ffa84d14` + 未提交发布面改动与 G6 评分器修复），不是冻结候选树；候选提交仅含发布面、版本投影、静态引脚、m0 重钉与 G6 评分器修复，E4 相关运行时代码未变，G6 修复已随候选提交并经 CI 验证；文档已披露候选树未重取这些 QA 读数，建议后续周期在候选树重取。
- 候选包与分发/演练报告由 Node v24.13.1 / npm 11.8.0 构建（Python 3.14.3 win32 / 3.12.3 linux）；宿主当前 Node v26.15.1 / npm 11.21.3，未用 v26 生成发布读数；`candidate.zip` 未保留（QA 已独立导出树验证）；内部验收材料 `distribution/acceptance.md` 含本地仓库路径（不随包发布）。
- RISK-036 外部验证项继续跟踪；真实模型/GUI 等外部条件类验证按既有决定保持未验证，直至补验。

## G9 签核

- 审查者：Release Reviewer（REL-117）
- 审查单元：`REL-117.release-g9`
- 结论：`APPROVED_WITH_NOTES`
- 未解决阻断：`0`
- 报告与摘要：报告 `.governance/reviews/REL-117.release-g9-R0.md` 27,579 B / SHA-256 `3e846ed9dedaa7d31fa3cfacfe3501d80c8c793556e2c308603773acd47c417f`；审查记录 `REVIEW-REL-117-R0-RELEASE-REVIEWER-REL-117`（`.governance/review-REL-117-R0-release-reviewer-rel-117.md`）755 B / SHA-256 `fb1cefc5912ee9ad9fb2b6d1ca2ee6bd45633555a78434dcecdb814967444986`；报告结论 `APPROVED_WITH_NOTES`、`unresolved_blockers=0`；无 blocker、无 must_fix，9 条非阻断备注（G6 gate not_measured、G1 record-only、G4 30/30c WARN 与 28s advisory、G3 cross-mount/覆盖、QA 非冻结树与 G2 限制、清单冻结占位、candidate.zip 未保留、Node 工具链、内部材料路径卫生）。G6 不得在发行说明/回执中写成 gate 达标；后续需按设计 §7.5 补取独立会话 G6、在候选树重取 QA 读数并按 DEC-557 处置 Check 28s。
- 签核日期：2026-12-31

## 转换后的验证

转换提交 T 只更新发布清单与发布文字；T 的 CI、正式附件摘要与大小、主干合入、标签目标、匿名下载及隔离安装结果随发行单独核对，记入发行回执与 GitHub Release，不写入本页。请用发行页正式附件摘要校验下载。
