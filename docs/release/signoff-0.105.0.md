# 0.105.0 发布签核

状态：**候选准备中（待 G9 独立签核）**。本文件当前为候选准备骨架，不构成 G9 签核、发布批准或发布条件已满足的声明；候选提交、树号、候选树检查/CI、候选包、交付验收、回退演练、G9 审查与正式候选门均 `<待填>`，待 Release Reviewer 独立审查后填写，不以估计值代替。

## 候选身份

- 版本：0.105.0（治理记录演进二期 minor）
- 候选提交：`<待填>`
- 候选树：`<待填>`
- 父提交：`<待填>`
- 基线：`origin/master` `7f0b3228e6bec8fc3c6c692c7397fdd19847a134`（分支 `zcode/rel-118-0.105.0`，含 D5/D6/D7/D8/D13/D11 全部实施切片）
- 发布任务：REL-118
- 发布审查单元：`REL-118.release-g9`
- 发布授权：DEC-578（0.104.0 至 0.106.0 连续开工/发布授权）、DEC-705（启动 0.105.0）；D11 顺延依据 DEC-699；实际发行与回滚环境授权由发布者在发行前核对并记入发行回执
- 合并请求：`<待填>`

## 范围与验收

按 `docs/release/version-plan-0.105.0.md` 与 `docs/release/release-checklist-0.105.0.md`：D5（FEAT-151 知识层单一权威源与生成投影）、D6（FEAT-152 卡片化、常驻不可裁剪清单、读面预算门禁）、D7（FEAT-153 长任务上下文与治理动作成本杠杆）、D8（FEAT-154 清理与保留规程工具化、收尾检查项）、D13（FEAT-155 只读交接导出包）与按 DEC-699 顺延的 D11（FEAT-148 落盘瘦身：D11a 证据正文外置、D11b 回执与观测记录收敛）。E5、E6 随 D11 在 0.105.0 验收；G7 对 D11 适用；D8 保留映射依赖 D11a 外置目录约定；D9 事件日志属 0.106.0，不在本版。

签核前核对读数：以 `docs/release/version-plan-0.105.0.md` 第三节与 QA 材料（`.governance/materials/REL-118/qa/qa-readings.json`、`summary.md`、`raw/`；QA 2027-01-02 非冻结工作树 `7f0b3228` + 已暂存发布面改动，15 项，候选树未重取，G9 按备注接受并披露）为准。QA 读数状态：E1/E2/E5/E10 pass，E6/E8/G7 partial，E9/G1/G6（gate 级）not_measured，G2 pass（scripted），G3 pass（clean-fixture），G4 pass（披露保留），G5 pass，G8 待收尾；切片与本地准备读数仅作历史对照（详见发布核对清单第 4 步）。以上待补项不在本骨架中预填，G9 结论、候选身份与签核占位保持 `<待填>`。

## 发布条件核对

- 候选门：`<待填>`（命令：`check-release --version 0.105.0 --unit REL-118.release-g9 --require-changelog --lineage-mode candidate --require-delivery-evidence --json`；退出码、`pass`、`issues`、`report_only`、各组件结果、输出原件路径/字节/SHA-256 待候选/G9 阶段填写）
- 同一候选树 CI（verify 3.9/3.10/3.11、windows-tests、sqlite-selfbuilt-probe）：`<待填>`（运行地址、检出提交/树、作业号、测试读数、日志 SHA-256 待候选冻结后填写）
- 候选包与独立交付验收：`<待填>`（候选包字节/SHA-256/integrity/shasum、文件数/解包字节/file_tree_sha256/facts SHA-256、包与导出树比对、交付契约/回执/验收说明与 artifact/windows/ubuntu 结论待候选阶段填写）
- 回退演练（Windows、Ubuntu）：`<待填>`（四阶段 0.104.0→0.105.0→0.104.0→0.105.0、命令数、快照恢复/匹配基线/权限保持/安装匹配摘要、四份演练 JSON 字节/SHA-256 待候选阶段填写）
- 变更记录、功能开关与升级说明：`<待填>`（`project/CHANGELOG.md` 0.105.0 一节、`docs/release/feature-flags-0.105.0.md`、`docs/release/rollback-plan-0.105.0.md`、`docs/release/version-plan-0.105.0.md`、`docs/release/release-checklist-0.105.0.md` 随候选提交；新增环境变量仅 `GOVERNANCE_EVIDENCE_BODY_INLINE`，既有开关语义未改；无不可逆迁移/新增权威账本格式；独立审查结论待填）
- 发布账本与候选清单（`release-ledger --version 0.105.0 --no-remote`）：`<待填>`（候选清单 `skills/software-project-governance/core/releases/0.105.0.json` 541 B / SHA-256 `7b23bc25a921b8c0f103a6cca352861e155be903754bacc44093666d70f24601`，规范字节匹配，候选态 `lifecycle_state=candidate`、`events=[]`、`effective_state=candidate`、`provenance=native`；本地准备阶段读数预期仅剩 `candidate_commit` 尚未提交添加该路径，候选冻结后重跑填入）
- 发布授权核对：`<待填>`（授权依据已核对为 DEC-578 与 DEC-705/ DEC-699；实际发行与回滚环境授权由发布者在发行前核对并记入发行回执）
- 发布后收尾与 G8 正式读数：`<待填>`（按设计 §10.4 五步留证；G8 正式读数、清理回执、`closeout-0.105.0.md` 与目标对照表在收尾时取得并记入发行回执与收尾材料，不在本页预填）
- 已知限制与未验证项：见下节；其余见变更记录与核对清单。

## 已知限制与未验证项

- D5：SKILL.md 5,000 tok 建议上限未达（当前 7,348 tok）；手抄扫描面未列 `.zcode-plugin/`（无 md）；本地被忽略 e2e `interaction-boundary.md` 旧文件；显示层重复前缀与措辞小项；`behavior-protocol.md` 钉区段 `content_sha256` 为 `8b420fe1…`（REL-118 已同步实测 `line_span`/`file_sha256`/`source_blob`）。
- D6：SKILL.md 7,348 tok 仍高于建议线；E1 余量薄（D6 155.4 tok；D7 约 878–1,002 tok）；G6 gate 级 `not_measured`（QA 2027-01-02 scripted 读数：full 49/52、`leak_rate=0.0577`、`key_step_leaks=3`、`fidelity_mismatches=0`、`blocking=true`，D1–D3 卡片读链 12/12；结构预检 12/12 仅历史对照；需隔离副本独立新协调者子代理会话，不得写成 gate 达标；旧基线 null）；非卡片化索引材料 9,940 tok 披露未卡片化；Check 44 WARN 窗口披露不计数、FAIL 窗口计 issue；D2–D6 不合规新行按 DEC-712/713 处置（不改写既有行）。
- D7：E8 post-D7 三项端到端待实测（机制 + D0 基线，未伪造）；`closed_transactions` 非 D0 字段、`cache_creation` 缺失；`dispatch check` 未带 `--gate` 的 review 输出 `warnings` exit 0 兼容；快照 50 行预算为 S1e WARN；SKILL 等量压缩；冻结 pin 已恢复。
- D8：R1–R7 / R2-N1..N3 / R3-N1..N2 为 P3 残余（junction 祖先发现路径、无效版本字符串/无版本损坏回执 NOT_APPLICABLE、`apply_plan` 库 API 信任 plan、畸形 retained_unknown_files、元数据粘连掩码、README/g5 表述、`--check-pr` 未核 ref SHA、注释、模块级 `_fallback_finding` 与 DEC-714 措辞差异、本地无 Python 3.11）；Check 46 不回溯 0.104.0；仓库外临时目录人工清理；远程分支删除离线 unknown；POSIX ctime 回退；生成卡片 EOF 空行；`test_verify_workflow` 在 `infra/tests` 目录的 6 项既有 cwd 失败（仓库根通过）。
- D13：运行态 JSON 文件按 DEC-709 路径+行文本指纹；整文件 SHA 仅用于不变对象与包自摘要；8 处渲染器旁路按 DEC-710 追认；degraded/缺失 fail-closed、无时间戳/绝对路径/零写入；真实导出读数（102,030 B / 80 records / 4 objects）为当时治理态。
- D11：G7 旧版本矩阵 QA partial（G7-0/1/3/4/5 PASS；G7-2 PARTIAL，D9 对账补录属 0.106.0 → `not_applicable_pre_D9`；仅本机 Windows 两旧版，WSL/其他宿主未覆盖）；E6 7/30 天真实增速 pending（QA）；Check 45 生效日 `2026-12-31`（可按发布日对齐，不改口径）；行超限 fail-closed；摘要非空 ≤200 B；E5 副本口径 2 内容副本 / 3 物理文件；最小样本 E6 100% 阈值边界；锁类回执保留（不劣于基线）；零命中观测历史 976 行不删不改；`after/verify-bare.txt` 历史 3 WARN 已由 REL-118 重钉与豁免登记处置；`test_rel089_release_compat.py` 注释、Check 45 `stats.invalid` 少计、`decision_migration_verify.py` 冷回执残余（R2 观察项）。
- 治理健康：本地准备 full strict `issues_count=0`、`ok=true`、exit 0；Check 37 PASS；Check 30/30c WARN 163/140 非 PASS；Check 28s `0 ERROR, 2 WARN`（`evidence-log.md` 643,358 B（628.3 KB）、`decision-log.md` 217,245 B（212.2 KB）WARN，`fatal_on_error=false`；MAINT-035 归档后低于 650,000 B）；Check 44 posture fail / FAIL window 8 rows / references 21 / passed 21 / violations 0 / WARN-window findings 25 / historical skipped 2,500 / no-date 550；Check 45 posture fail / 0 pointer rows / PASS；Check 46 未适用；Check 13 等既有 WARN 记录；复审有效性 not_measured（0.105.0 只记录）；本发布面不归档/不删除/不改写账本，后续超线按 DEC-557 授权处置或披露；本地 `.governance/plan-tracker.md` 版本 0.104.0 为 Coordinator 维护的本地状态，未改。
- QA 读数与本地准备：0.104.0 的 QA 读数（G1–G4/G6、E4）取自非冻结工作树并已由 G9 按备注接受与披露；0.105.0 的 QA 读数（QA 2027-01-02 非冻结工作树 `7f0b3228` + 已暂存发布面改动，15 项，候选树未重取，G9 按备注接受并披露）已回填版本计划第三节（原件 `.governance/materials/REL-118/qa/qa-readings.json`、`summary.md`、`raw/`）；**候选树复测与 G6 gate 级独立会话补测待候选阶段**（E8 post-D7、E9、E6 7/30 天仍 not_measured/pending；G7 partial）；G6 gate 级不得写成 gate 达标。
- 候选包与分发/演练报告待候选阶段用适配后的 REL-118 脚本生成；内部材料路径脱敏，不随包发布。
- RISK-036 外部验证项继续跟踪；真实模型/GUI 等外部条件类验证按既有决定保持未验证，直至补验。

## G9 签核

- 审查者：`<待填>`（Release Reviewer，REL-118）
- 审查单元：`REL-118.release-g9`
- 结论：`<待填>`
- 未解决阻断：`<待填>`
- 报告与摘要：`<待填>`
- 签核日期：`<待填>`

## 转换后的验证

转换提交 T、T 的 CI、正式附件摘要与大小、主干合入、标签目标、匿名下载及隔离安装结果在发行时单独核对并记入发行回执与 GitHub Release，不写入本页。请用发行页正式附件摘要校验下载。
