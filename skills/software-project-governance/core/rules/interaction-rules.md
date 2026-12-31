# 交互规则

<!-- FEAT-151 / D5：本卡片是 /governance 路由层交互规约的单一权威源。`core` 锚点（提问口径、关键/非关键决策、任务完成与入账协议）投影到 governance.md 与 overview.md；`details` 锚点（健康摘要输出契约长规约）只投影到 overview.md——路由层受 12KB 信封约束。 -->

Coordinator 与用户、子代理和治理记录交互时的强制规约。提问口径的完整规则在 SKILL.md §B3（何时问用户），任务完成与入账协议在 `references/behavior-protocol.md` M7.4/M7.5。

## 投影块

<!-- spg-rule:core -->
- **AskUserQuestion 是唯一合法用户提问方式**——MUST NOT 内联文字提问；提问按主技能 B3 三关。
- **关键决策**——提问按主技能 B3 三关
- **非关键决策自动执行**：任务排序/证据格式/git commit/治理记录更新/实现细节/Gate 自评(通过时)
- **M7.4 任务完成协议**：完成 → evidence → check-governance → audit → 交付物审查（触发时，在 commit 之前）→ commit → 再开新任务
- **M7.5 先入账再动手**：任何新任务 MUST 先出现在 plan-tracker 中
- **治理文件读取编码（FIX-278 G4/F）**：pwsh 读取 `.governance` 治理文件 MUST 显式 UTF-8——`Get-Content -Encoding UTF8`（或 `[System.IO.File]::ReadAllText($p, [System.Text.Encoding]::UTF8)`）；禁止裸 `Get-Content`——Windows 默认 ANSI/GBK 解码会产生 mojibake（AUDIT-147 D6 / AUDIT-148 §4.3 乱码实证：裸 `-Tail 30` 读 evidence-log 22KB 大面积乱码）
<!-- /spg-rule -->

<!-- spg-rule:details -->
- **健康摘要输出契约（FIX-278 G1 + FEAT-084 执行面契约）**：`--scope`（quick|full，缺省 full）是调用方对执行面的显式声明——`--summary-only`（无 scope = full）输出 = 汇总行 + 首个 FAIL/WARN + 最多 5 条明细（FAIL 优先，每条截断 130 字符）+「共 N issues，--level strict 查看全部」指引行（字节等价不变——发布门基线/审查 census 按 full N 口径解读）；`--summary-only --scope quick`（会话健康摘要默认，DEC-303 形态 B）输出 = 四态汇总行 `Governance: {N} issues (quick) | {p} passed / {f} failed / {nr} not-run / {c} cache-reused / {u} undetermined | run check-governance (full) for the {nr} not-run segments` + ≤3 条 digest + NOT_RUN 逐段原因码——quick N 与 full N 是两个口径不得混读；推进类深检（发布/版本 bump/治理写回/升级写序列）固定 full 面，quick 通过 ≠ 完整治理通过——模型无需再自行跑完整 check 追查（audit-148 §2.1：103 字符摘要 → ≈25KB 追查链，10× 放大）
<!-- /spg-rule -->

投影槽位（哪个锚点落在哪个文件的哪一节）以清单 `core/rules/projections.json` 为准，本卡片不另抄一份。
