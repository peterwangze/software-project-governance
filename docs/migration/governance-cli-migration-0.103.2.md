# 从 0.103.1 升级到 0.103.2

> 状态：随 0.103.2 候选定稿。标“待裁决”的条目以 Q-0032/Q-0033 的答复为准；未获批准的新入口不进入本版。

## 升级

从 0.103.1 升级到 0.103.2 不需要迁移治理记录。安装 0.103.2 后：

- 已安装的 Git 钩子按既有自升级机制更新；分根解析在自升级之后执行，不改变“先升级钩子再运行”的顺序。
- 旧账本只读兼容：缺少 `authority` 的存量单元按“未指定”读取，不重写；`事实依据检查豁免` 只是普通证据行，不改 `schema v1`。
- 回退：删除 0.103.2 后，旧代码的 `loop status` 仍能读新单元，但 `loop start` 重放 0.103.2 创建的新形状单元会报 `invalid original intake declaration` / `different_contract`，`change-triage` 对新形状受理记录的 replay 会报 immutable intake record 类错误；回退后不要重放这些新形状记录。旧代码不识别豁免行类型，仍会阻断带豁免行的历史推断词。FIX-660 的签核后重开路径消失；FIX-664 的新拒绝码/摘要键消失；回退同时恢复 FIX-658 的旧钩子行为（linked worktree 暂存未受审产品改动不再被拦截）与检查 17 的旧解析（分号行可能不再阻断）。这是安全回退，不是等价回退。步骤见[回退计划](../release/rollback-plan-0.103.2.md)。

## 链接工作树（linked worktree）

0.103.2 起，在链接工作树中运行已安装钩子时，治理根按以下顺序解析：当前根有 `.governance`（或 `HEAD:.governance` 存在）→ 当前根；否则主工作目录有 `.governance` → 主工作目录；否则遍历 `git worktree list` 找第一个有 `.governance` 的根。命中分根模式后，钩子只在内部导出 `GIT_DIR`、`GIT_WORK_TREE`、`GIT_INDEX_FILE`，不新增用户命令或选项。

因此：

- 链接工作树里暂存未受审产品改动会被拦截（`M7.4 BLOCKED`），诊断前缀带 `linked worktree <工作树> (governance root <治理根>)`。
- 提交前先在治理根登记并绑定产品文件；只绑定治理材料仍会被提示 `binding_scope: "governance-only"`，并按拒绝文案补登记。
- `post-commit` 不早退：普通无治理账本仓库仍保留既有 advisory 输出；只有 `pre-commit`/`commit-msg` 在无治理根时直接放行。

## CLI 与检查读数

- `change-triage --authority <name>`：受理入口登记授权人（已批准，一次性例外）。不填时写字符串 `"未指定"`；未指定授权人的单元不能修改验收标准，只能提交原验收下的反证或另立单元；已登记授权人的单元保留既有拒绝文案。存量单元不迁移，读取时投影为 `"未指定"`。`loop start`/`change-triage` 的空串或纯空白授权人按 `"未指定"` 归一；若存在产品契约且契约本身写了具名授权人，未指定会回落到该契约授权人（契约即指定）。
- `loop status --json` 的 `next_action`：登记未消费且候选失配时，指向 `loop gate ... --review <id>`（复用原登记），不再提示重新复审。已消费或无登记时文案不变。task-lock/recovery 等提示从 `next_action` 移入新增只读键 `next_action_note`，门拒绝信封仍与 `next_action` 全文逐字一致。
- `loop recheck`：版本化 G9 单元在签核消费后，若当前暂存树与受审树不一致（`git diff-index --cached` 返回 1），可重开并重新走 full 复审与 gate 消费；返回 0 表示仍一致、返回其他错误码表示无法核验，均不重开。不新增命令或选项。
- 检查 21/22：修正证据行格序后，产品任务集合变大（主账 17→19，主账+归档合并副本 29→31），欠账与未审查清单不变。用户已裁决“保持现状并加说明”：`check-review-debt --format json` 新增只读 `task_diagnostics`（含 `evidence_origin` 与 `supporting_rows`），不改变任务集合与判定。
- 检查 17：`体验变化=是；迁移指南=不需要` 的分号行、以及空格分隔的 `体验变化=是 迁移指南=不需要` 遗留行，现在与逗号行一致判 BLOCKING；一条失败只计 1，不再重复计 2。既有账本按新口径复评：热账本 0 行新 FAIL/BLOCKING；主账+归档合并副本新增 1 条可解释的 BLOCKING（`EVD-1947`，迁移指南路径不存在），无 `BLOCKING→PASS`。
- 检查 30（FIX-671）：到限后 BLOCKED 缺引用时，若存在用户决定行引用相关提问单、点名该 BLOCKED 回执、日期不早于该回执、且正文只点名这一份回执，则把 V3E 降为 WARN 并注记 `released by <DEC-id>`；不改变链成立、段边界、后续计数。第二形状（前一份超限通过后夹着已接受降级的通过）按 C5 行收尾语义处理，不新增逐通过 V3E，只补回归测试与文字。
- 检查 30（FIX-678）：未绑定 BLOCKED 的恢复记录按“指名它的提问单”的 `refs.unit` 收窄；提问单没有 `refs.unit` 时不跨单元猜选，到限前给 ADVISORY、到限后给 WARN，不制造 V3E。
- 检查 37 / FIX-681 / FIX-682：`REVIEW-FIX-657-R1` 的 8 处快照绑定已由独立复审重钉为 `REVIEW-FIX-657-R2`；R1 字节不变，作为历史证据保留。FIX-657 R1 没有 trust-pin 消费者，本版不以 Check 37 作为它的复评条件；REL-112 的历史 roadmap/manifest 快照漂移另案处置（冻结旧路线图，新增 `roadmap-post-0.103.1.md`）。FIX-682 把发布单元证据校验限定到当前活动版本：历史 `REL-112.release-g9`（0.103.1）不再因 0.103.2 版本投影后的 trust pin 漂移误报；当前版本仍按原规则校验，活动版本不可读时保留全量校验。

## 写侧拒绝码与边界提示（FIX-664）

`review-record` 只对新登记生效，既有回执不重验、不改写；不新增 `--chain` 选项。新增：

- `degraded_line_closed`：同一审查线已有“用户确认的接受降级”收尾后，再登记任何审查轮次（APPROVED/NEEDS_CHANGE/BLOCKED）都会拒绝；需要新任务/新线，或一条用户决定明确写 `重开审查线`、引用接受降级提问单、正文只点名新轮次。
- `degraded_line_unverified`：提问单/决定不可读，无法判断是否已收尾，fail-closed 拒绝。
- `record_only_unbound`：`--record-only` 且结论为 `BLOCKED` 时必须点名单元，供 4a(ii) 恢复判定使用。
- `line_conflict`：显式 `--gate`/`--unit` 与 ledger/runtime 推导的线不一致。
- `line_unbound`：多线任务的 record-only 登记未给 `--gate`/`--unit`，无法确定线；单线任务允许隐式绑定。
- `next_round_guidance`：段内 NEEDS_CHANGE 计数达到/超过上限时，在 summary 新增人类指引；`next_round` 机器 ID 不变。

## 事实依据检查豁免（DEC-563）

`commit-msg` 的 Step 12 对历史推断词提供一条窄豁免：只允许冻结 allowlist 中的 `EVD-2788`（FIX-665），历史豁免截止日为 **2026-12-12**（只豁免日期不晚于该日的历史行），且目标行必须与 0.103.2 冻结账本快照的行号/行哈希一致。豁免行是普通 EVD 行，标题 `事实依据检查豁免`，正文含 `豁免目标=EVD-2788；依据=DEC-563；理由=<含目标短语的说明>`；作者必须是用户或独立审查角色，且不得等于目标行作者。有效豁免行自身不参与推断词扫描；命中时打印 `FACT GROUNDING: exempt EVD-2788 per DEC-563 (historical wording)`，退出码不变。新行永不可豁免；`事实依据:` 存在性与编造/幻觉扫描仍用全量行；无效/重复注记不豁免。

## 已知限制

- 治理根不在仓库顶层（N10）本版仍不支持；写入按 `identity_unknown` 拒绝，发布说明与回退计划写明边界。
- FIX-680 只同步 N-2 文字，不改映射代码；被同一提问单指名的非 BLOCKED 轮继续按现行代码归线。
- FIX-671 第二形状按 C5 行收尾语义处理，不新增逐通过 V3E；这是已知语义，不是漏报。
- FIX-681 只重钉 8 处失配绑定，R1 原件保留；历史审查身份公告仍按既有口径显示。
