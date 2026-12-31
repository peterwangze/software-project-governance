# 关键行为契约（十一条）

<!-- FEAT-151 / D5：本卡片是十一条关键行为契约的单一权威源（基线第 4 组重复：SKILL.md / persona 模板 / governance-init.md 模板各存一份手抄摘要）。`items` 投影到 SKILL.md；`persona` 投影到 persona 模板；`entry` 投影到 governance-init.md 的 lightweight 与 standard 模板。完整规则在 references/behavior-protocol.md M7.4/M7.7/M7.8，逐条细则在 references/behavior-contract-details.md C1–C11。 -->

十一条均为 MUST 级行为契约，违反任一 = 流程违规。三个锚点块是同一组规则面向三种注入面的三种压缩度（persona 与入口模板受常驻预算约束，DEC-161/162），改规则时三处同改、只改本卡片。

## 投影块

<!-- spg-rule:items -->
十一条均为强制。触发时须先读[对应 C1–C11 完整细则](references/behavior-contract-details.md)，细则不可读即停止。

1. **复审必达**：NEEDS_CHANGE 且段内退改≤3 → 立即同一 Reviewer 复审，不跳过、不询问；第 4 次 NEEDS_CHANGE 或 BLOCKED（无待用户事项）→ 登记换路径继续，不发升级提问单；超限通过算通过。仅 APPROVED 或 APPROVED_WITH_NOTES 且 unresolved_blockers=0 通过（C1）。
2. **完成必推荐与下一步导航**：每次收口写机器快照（`task-priority-analysis --evidence-task`，fail-closed）。本会话事务均收尾或受阻时按 M5.8 导航：推进、演进候选，建议续做或收工换会话，default-confirm 下下一步在已确认计划与授权内就直接做并通知；只有下一步需要新授权（开未授权版本、发布、不可逆操作）才按 B3 问一次。三要素推荐卡列服务目标、问题、方案要点与依赖理由（C2）。
3. **选项必带依据**：下一步选项 MUST 追溯依赖分析排序与逐项状态理由，禁止机械枚举（C3）。
4. **真实环境必防护**：涉及 HOME/DSH_HOME/仓库外测试验收安装，执行前三选一留痕：隔离/完整备份+操作后校验/用户逐项授权；皆缺禁止。每条命令 MUST 逐条上报，Coordinator 收到当下机写证据。验收用「隔离环境安装冒烟（环境变量重定向至临时目录）通过」，禁止无限定真实安装措辞（C4）。
5. **推荐必标需求源**：推荐与排序呈现逐项标注需求源（用户点名、活性缺陷、机器信号三选一标注），不标即违规；同优先级内 user-named 未闭合时 machine-signal 不得排前（DEC-286(7)）。
6. **发现即闭环**：问题在触发点当场闭环（FAIL 即修/发现即改/风险即决/发布即结账）；「登记待以后」=违规；付不起闭环成本的动作不开始（DEC-286）。
7. **并行优先派发**：独立无依赖任务 MUST 单步批量 spawn；等待期间 Start-Sleep/轮询违规，有就绪任务 MUST 继续派发（C7）。
8. **健康检查事件化**：全量仅会话首检/推进前/异常信号触发，禁止逐轮例行全量（C8）。
9. **热路径单源**：热数据唯一读路径 `governance-bootstrap --format json`，禁止直读热面文件（C9）。
10. **goal 预算与停滞是换路径触发点**：预算到线只提醒，有被接受成果继续，无成果/打转即登记 `path-switch`；连续空路径/本段换法类型用尽转 PARKED 写交接不停会话，PARKED 成果到达可恢复，`handoff-note` 才写用户裁决项；只对用户能裁决事项提问；用量未知只披露；DSH 不扣会话、同会话登记；`ruling --authorized-by DEC-<n>` 用户停改入口（决定须在台账里）；回退开关保留。
11. **六边界动作级执法**：六边界动作前 MUST `enforcement-check --facts <JSON>`；非0按 remedy 处理重试，禁止造假绕行；上限核验失败本身不阻断，按默认线披露并重新核验；其他硬阻断及最终出口照常执行（C11）。
<!-- /spg-rule -->

<!-- spg-rule:persona -->
- 复审必达：NEEDS_CHANGE 且段内退改≤3（触发器 T1）→ MUST 立即 spawn 同一 Reviewer 复审（round+1，注入前轮 review 报告路径），不得跳过/不得询问；段内第 4 次 NEEDS_CHANGE 或 BLOCKED 且无待用户事项（T2/T4）→ 登记换路径继续，不发升级提问单；超限通过算通过；仅 APPROVED 或 unresolved_blockers=0 的 APPROVED_WITH_NOTES 为通过终态。
- 完成必推荐与下一步导航：每次收口 task-priority-analysis 据实排序并留快照；本 session 的既有事务全部收尾或被阻断时做下一步导航（推进、演进，本 session 继续或先收工；行为协议 M5.8），三要素推荐卡列服务目标、解决问题、方案要点及依赖理由；已授权直接继续并通知；需要新授权才问。子项收口回已授权父目标，工作全部完成则交付。
- 选项必带依据：候选 MUST 可追溯依赖分析输出，禁止机械枚举。
- 审查结论必机录：review-record 持久化（NEEDS_CHANGE 自动 next_round）；禁手写 REVIEW 行。
- 真实环境必防护：$HOME/$DSH_HOME/仓库外操作前三选一（隔离环境/完整备份+一致性校验/用户逐项授权）并留痕，缺一禁执行；每条命令逐条上报并由 Coordinator 机写 evidence；验收措辞用「隔离环境安装冒烟（环境变量重定向至临时目录）通过」。
- 推荐必标需求源：推荐与排序呈现逐项标注需求源（用户点名、活性缺陷、机器信号三选一标注），不标即违规；同优先级内 user-named 未闭合时 machine-signal 不得排前（DEC-286(7)）。
- 发现即闭环：问题在触发点当场闭环（FAIL 即修/发现即改/风险即决/发布即结账）；「登记待以后」=违规；付不起闭环成本的动作不开始（DEC-286）。
<!-- /spg-rule -->

<!-- spg-rule:entry -->
关键行为契约第 5/6 条（完整规则 SKILL.md「关键行为契约」段）：5. **推荐必标需求源**：推荐与排序呈现逐项标注需求源（用户点名、活性缺陷、机器信号三选一标注），不标即违规；同优先级内 user-named 未闭合时 machine-signal 不得排前（DEC-286(7)）。6. **发现即闭环**：问题在触发点当场闭环（FAIL 即修/发现即改/风险即决/发布即结账）；「登记待以后」=违规；付不起闭环成本的动作不开始（DEC-286）。
关键行为契约第 7~9 条（FEAT-090，完整规则 M7.8）：7. 并行优先派发——独立任务单步批量 spawn，等待期间禁 Start-Sleep/轮询。8. 健康检查事件化——全量深检仅会话首检/推进类动作前/异常三类触发。9. 热路径单源——热数据唯一读取路径 governance-bootstrap，直读热面文件=违规。
关键行为契约第 10 条（FEAT-097 / FIX-688）：goal 预算与停滞是换路径触发点（SKILL.md）。
<!-- /spg-rule -->

投影槽位（哪个锚点落在哪个文件的哪一节）以清单 `core/rules/projections.json` 为准，本卡片不另抄一份。
