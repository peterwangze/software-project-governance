# 0.103.4 功能开关

本补丁沿用 0.103.3 的功能开关与默认值；本版范围随插件版本生效，不新增环境变量（重做新增的各项只增加命令行参数与内部选项）。除下面列出的开关与注册表项外，其余任务无开关，回退靠还原文件。

| 改动 | 开关／注册表项 | 回退方式 |
| --- | --- | --- |
| FIX-688、FIX-690 | `GOVERNANCE_GOAL_BRIDGE` | 设为 `off` 恢复 0.103.3 的目标桥行为（审查到限后的线级换路径登记随之不可用，只作临时止血）；完整回退见[回退计划](rollback-plan-0.103.4.md) |
| FIX-691、FIX-708 | `GOVERNANCE_ENFORCEMENT`；`STRATEGY.thresholds.review_debt_budget` 与 `review_debt_budget_semantics`；验收命令超时用 `loop verify --timeout`（既有命令的可选参数，没给时兜底 1800 秒并披露） | 关闭执法或恢复 `_decide` 第 2 层旧分支；无数据迁移 |
| FIX-686、FIX-687、FIX-689、FIX-693、FIX-694、FIX-707、FIX-712、FIX-713、FIX-715、FIX-716、FIX-717、FIX-729、FIX-730、FIX-731、FIX-732 | 无开关 | 还原文件（FIX-689、FIX-712、FIX-716 的钩子按字节自升级回旧版；FIX-715 的保护引用保留、不随回退删除） |
| FIX-703、FIX-709 | 无开关；发布门的归类限定由 `check-release` 注入内部选项 `--release-scope`，使用者不直接写 | 还原文件：发布门的归类限定与检查 10 的记录形态识别（`FIX-703` 当时的挪文档已随根因修复挪回原位置） |
| AUDIT-175 | 无行为，无开关 | 无需回退 |

`FIX-703` 当时只移动一份已交付设计文档的位置并更新链接；重做之后根因修复随 `FIX-709` 落地（检查 10 识别记录形态），文档挪回原位置，`FIX-704` 按技术判断关闭。`FIX-709` 的发布门归类登记是一张静态表，不落盘、不迁移；`--release-scope` 是 `check-release` 注入的内部选项。`FIX-708`、`FIX-712`、`FIX-713` 不新增开关。候选验证期间并入的三项（`FIX-715`、`FIX-716`、`FIX-717`）与候选 C₆ 发布门预检失败后并入的 `FIX-729`、候选 C₇ 转换提交审查失败后并入的 `FIX-730` 同样不新增开关：`FIX-715` 新增的是只读命令 `review-pins`，不是开关；`FIX-716`、`FIX-717`、`FIX-729`、`FIX-730` 没有开关（`FIX-730` 回退靠还原 `core/release-ledger.schema.json`，纯代码回退、无数据迁移）；候选 C₈ 候选验证失败后并入的 `FIX-731`、`FIX-732` 也没有开关（只改测试夹具，纯测试改动、无数据迁移）。

## GOVERNANCE_GOAL_BRIDGE（FIX-688 回退开关）

- 取值沿用现有实现：`off`／`disabled`／`0`／`false`／`no` 时关闭目标桥（直通、零状态写入）；未设或取其他值时开启。
- 开启时：审查线到限（同一审查段第 M+1 次需修改，或审查者判阻断但没有写明需要用户改范围、接受风险或授权）自动进入换路径，协调者登记换路径后单元继续，不问用户（`FIX-690`；不挂在目标上的线走任务级的换路径证据行，不经过这个开关）；预算（时间、token；默认线与用户自定上限同样）到线只触发路径复核／换路径；有被接受成果只提醒并继续；无成果或原地打转立即换路径；连续空路径后目标停放并写交接，不停会话；治理暂停只暂停原生目标，不扣留协调者会话，协调者仍在同一会话内登记 `path-switch`；用量未知只披露。
- 设为 `off` 时：恢复 0.103.3 的 checkpoint／ruling／judge 行为；`path-switch`／`handoff-note` 零写入。这是应急止血开关，不迁移、不回退已经写入的 `path_state`、`PARKED`、交接文件或换路径记录；完整回退按[回退计划](rollback-plan-0.103.4.md)恢复升级前账本快照。
- 已知限制（两条，`DEC-603`、`DEC-607`、`DEC-610`）：(1) 受限安全模式（workspace-write 沙箱）下，会话内登记 `path-switch` 需要用户当场批准；无人值守时只能会话外登记，协调者段如实记未验证，只有会话外登记时只能证明桥与适配器两段，不得宣称「不停会话」已通过。(2) DSH 上目标处于暂停期间宿主重启，适配器不自动恢复；需要先在宿主里人工恢复目标（`/goal resume` 或界面按钮），之后由桥放行并写入 `resumed_revision`，自动恢复是 0.103.4 之后第一个补丁的候选项。适配器脚本测试目前不在持续集成里运行；本版读数来自 Windows 本机与 Ubuntu 手工运行（Node 24.13.1）。隔离实跑为本地脚本模型，真实模型实跑没有做；按 `DEC-630`，发布之后、用户在场时补验一次（第一件用假模型加用户批准的安全模式放行，第二件在用户愿意提供密钥时用真实模型），补验前两件仍如实写为未验证（`DEC-597`、`DEC-627`、`DEC-630`）。

## K4 的审查债注册表项与执法开关（FIX-691）

- `STRATEGY.thresholds.review_debt_budget` 保留 100，作为**默认披露线**，不再具有限流语义。
- `STRATEGY.review_debt_budget_semantics` 为用户可见的语义声明：`default_line="disclose_only"`、`user_limit="throttle"`。策略输出变化时同一改动重新生成 `lib/dsh-native/strategy-projection.json`，投影须与 `enforcement-check --print-strategy` 输出逐字节相同；`lib/dsh-native/guard.js` 不变。
- 用户明示上限通过 facts 的两个可选字段生效：`state.review_debt_budget_user_limit`（正整数）与 `state.review_debt_budget_source`（`DEC-\d+`）。命令行按**热文件加归档决策卷**核验，只认以该决定编号开头的记录行，恰有一条；决策人须以「用户」开头（`FIX-708` 起收紧，协调者格里提到用户不算），正文须含同一完整阿拉伯数字。自 `FIX-708` 起核验失败不再硬阻断：放行并按默认线披露，下一次准入自动重新核验；决定输出带 `review_debt_limit_verification`、`review_debt_limit_reason_code`、`review_debt_limit_reason`、`review_debt_limit_remedy`、`review_debt_limit_disclosures`，原因码区分 `review-debt-limit-unverified`、`review-debt-limit-read-timeout`、`review-debt-limit-read-error`；不适用上限的动作不读台账，按默认线判定。不是只靠调用方自报。用户上限生效以协调者在 facts 里同时带上两个字段为前提；机器查不出「设了上限却没带」，这一点在变更记录里向用户披露。
- 每个决定输出带布尔字段 `limit_applicable`；进度摘要 M5.7 的「用户上限」行与审查债行取最近一次 `limit_applicable` 为真且 `review_debt` 非 null 的决定输出，不适用动作不刷新这两行（`DEC-609` 第 (3) 项）。`facts` 不可读的信封 `limit_applicable` 取 `true` 是审查员判定可接受、无功能影响的 P3，本版不改（`REVIEW-FIX-691-R7`），随主干维护。
- `GOVERNANCE_ENFORCEMENT` 取值：空或未设＝开启（默认执法）；`on`／`1`／`true`／`enabled`／`yes`＝开启；`off`／`0`／`false`／`disabled`／`no`＝关闭（advisory 基线：一切放行、零记录、零副作用）；其他值＝非法，按 fail-closed 保守阻断并披露（`reason_code=enforcement-fail-closed`）。
- 开启时，默认线 100 只披露并排期补审（排期由协调者执行，`enforcement` 本身只判定），并输出 `review_debt`（含 `over`、`limit_state`、`user_limit`、`source`、`disclosure`、`over_line_streak`）与最老义务；存在已核验用户上限且积分超过该上限时才限流。用户上限高于 100 时默认线不再提醒；连续超线从本版首次运行起算。解除路径是关闭义务，不再要求提额裁决。
- 不变的边界：`fix`／`re-review`／`forensics` 白名单通道、WIP 豁免只在 `merge` 边界成立（准入动作带 `wip_checkpoint` 标记并不豁免，`DEC-609`）、故障 fail-closed、`GOVERNANCE_ENFORCEMENT=off` 的零记录语义；V6 复看窗口、第 1 层同任务阻塞复审硬阻断与检查 21 保留；检查 30 的复审收口按 `FIX-690` 的新口径（段计数加到限路径面，升级链时代的 V3、V3E 与阻断分支不再报）。
- 注意：`off` 不是回退到 0.103.3 的行为；它只是关闭执法。要恢复旧判定，按[回退计划](rollback-plan-0.103.4.md)操作。

## GOVERNANCE_LEGACY_BEHAVIOR

本版未改。该开关的取值与语义沿用现状；本版改动不依赖它，也不因它改变默认行为。

验收边界见[版本计划](version-plan-0.103.4.md)。如需恢复旧版判定，请按[回退计划](rollback-plan-0.103.4.md)操作。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
