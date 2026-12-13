# 0.103.2 版本计划

> 状态：已发布（2026-12-13；PR #55 合并 `4e1339e9`，标签 `v0.103.2` → T `8c560412`，DEC-566）。候选 C2 `1cf11119` / tree `b7f71848`，全量候选门 PASS；正式附件 `3,821,302` B / sha256 `0004decd…`，匿名下载与隔离安装已按发行页复验。

REL-113 是 0.103 线最后的缺陷补丁，回退基线为 0.103.1（2026-12-12 发布，标签 `v0.103.1`，PR #53，合并提交 `db8563a2`）。范围是发布分支（C1 为 `zcode/v0.103.2-release`，C2 重冻后为 `zcode/v0.103.2-release-r2`）上的六项缺陷、八项技术债、FIX-678~680 后置发现、FIX-681 复审重钉、候选准备期发现的发布门缺陷 FIX-682 与 DEC-563 善后。不启动 0.104.0，不夹带演进，不改写历史。

## 范围

| ID | 类型 | 目标与验收摘要 | 证据 |
| --- | --- | --- | --- |
| FIX-658 | P1 缺陷 | linked worktree 内暂存未受审产品改动时提交钩子按主工作目录规则拦住；普通无治理账本仓库仍放行；安装钩子自升级有原生测试 | B1 R2 独立审查；hooks 原生先红后绿 |
| FIX-659 | P2 缺陷 | 审查登记只绑定治理材料时给出明确提示；核对器点名缺失绑定与补登记入口；补登记后可放行；三种情形原生测试 | B2 R1c 独立审查；binding_scope 四值矩阵 |
| FIX-660 | P2 缺陷 | 复审签核被消费后，钉住范围外的提交/暂存仍拒绝；提供原生重开路径；原签核与消费历史不改写；双平台先红后绿 | B3 R1 独立审查；loop recheck 回归 |
| FIX-661 | P2 缺陷 | 候选守护拒绝后，状态下一步与拒绝信封的处置提示指向原登记重跑门命令，不再指向重新取得发布复审 | B3 R1 独立审查；DEC-570 补充件 |
| FIX-662 | P3 技术债 | 候选守护比较/清理异常安全；不留孤儿索引锁；清理异常转 `cleanup_error`；身份解析共用截止时间；双平台测试 | B3 R1 独立审查；G6 tech-debt 汇总 |
| FIX-663 | P3 技术债 | 受保护谓词/差异命令单一出处；原因码与重试常量一致；原语拆分有结论；测试卫生；治理根不在顶层按已知限制留痕 | B3 R1 独立审查；G6 tech-debt 汇总 |
| FIX-664 | P3 技术债 | C5 降级后同线新轮次写侧拒绝或要求显式重开；边界轮 `next_round` 一致；仅留记录阻断须声明审查线；同门按键分流有绑定要求 | B2 R1c 独立审查；G6 tech-debt 汇总 |
| FIX-666 | P2 缺陷 | 检查 21/22/已审查集合从第 3 格读类型、第 4 格读说明；机器写入形状原生测试；修前修后逐任务比对并报告差异 | B4 R1 独立审查；compare-FIX-666 |
| FIX-667 | P3 技术债 | 检查 17 一条失败只计一次；原生测试钉住；修前修后逐行判定不变、仅汇总数变化 | B2 R1c/B4 R1 独立审查；compare-FIX-667 |
| FIX-668 | P2 缺陷 | 检查 17 读写共用子字段解析器；全角分号分隔的破坏性变更被正确阻断；四种子字段分隔符均有测试；修前修后逐行比对 | B4 R1 独立审查；compare-FIX-668 |
| FIX-669 | P3 技术债 | 产品代码路径模式常量单一模块级定义；其余位置导入；架构健康规则覆盖或豁免；九个模式值不变 | B4 R1 独立审查；G6 tech-debt 汇总 |
| FIX-670 | P3 技术债 | 用户裁决“保持现状并加说明”：不缩小检查对象；`check-review-debt --format json` 新增只读 `task_diagnostics`（含 `evidence_origin`/`supporting_rows`），判定与退出码不变 | B4 R1 独立审查；`task_diagnostics` 只读 JSON |
| FIX-671 | P3 技术债 | 第一形状（到限后 BLOCKED 缺引用）新增用户决定行解除；第二形状按 C5 行收尾语义补回归测试与文字，不新增逐通过 V3E；设计审查；用例钉住 | B2 R1c/B5 R2 独立审查；compare-FIX-671 |
| FIX-672 | P3 技术债 | 目标对齐正则单一来源；读写判定逐条不变；边界样例测试 | B4 R1 独立审查；G6 tech-debt 汇总 |
| FIX-678 | P2 后置发现 | 未绑定 BLOCKED 回执的 4a(ii) 取指名提问单 `refs.unit`；4b 候选按该单元收窄；缺失时给 ADVISORY 且不跨单元猜选；双平台先红后绿 | B5 R2 独立审查；compare-FIX-678 |
| FIX-679 | P2 后置发现 | 受理入口根契约含授权人或明示“未指定”；新选项 `--authority` 已获用户批准（一次性例外）；存量单元不迁移；修订入口行为与提示一致；双平台先红后绿 | B6 R1 独立审查；`--authority` 回归 |
| FIX-680 | P2 后置发现 | 先给 K1 读数（当前 K1=0）；N-2 只补文字、不改映射代码；修前修后比对 | B5 R2 独立审查；N-2 文字 |
| FIX-681 | P2 复审重钉 | 对 `review-FIX-657-R1` 8 处失配文件独立复审并重钉；实际消费者前后读数；原回执保留 | B7 R2 独立重钉；Check 37 PASS |
| FIX-682 | P1 发布门缺陷 | 候选准备期发现：Check 37 对历史 `REL-112.release-g9`（0.103.1）的 trust pin 漂移误报当前发布冲突；`release_unit_issues` 只校验当前活动版本的已完成发布单元，历史版本跳过，当前版本仍校验；活动版本不可读时保留全量校验；原生测试钉住 | `REVIEW-FIX-682-R1`；Check 37 PASS |
| DEC-563 | 善后 | 历史存疑措辞的豁免行绑定冻结 allowlist/快照与作者隔离；新行永不可豁免；不改写历史行；正反例 | B1 R2 独立审查；EVD-2929；fact_grounding_notes |

## 对外可见面

- 不新增命令。`loop recheck` 已是原生重开入口；FIX-660 只扩“签核消费后的整树漂移”判定，不新增 `--force-*` 选项。
- 新选项（已批准，一次性例外）：`change-triage --authority <name>`（FIX-679）。不填时写字符串 `"未指定"`；存量任务不迁移；列入版本计划、变更记录与迁移说明三处。
- 钩子：linked worktree 按主工作目录同一规则拦截，诊断前缀 `linked worktree <worktree> (governance root <root>)`；普通无治理账本仓库行为不变；钩子自升级仍在分根解析之前。
- 检查输出：检查 21/22 的产品任务集合按修正后的格序计数（主账 17→19，主账+归档合并副本 29→31），欠账/未审查清单不变；检查 17 分号行/空格遗留行与逗号行同判，汇总数更正为“一条失败计一次”；`loop status --json` 的 `next_action` 在“已登记未消费 + 候选失配”时指向复用原登记；FIX-670 已裁决“保持现状并加说明”，`check-review-debt --format json` 新增只读 `task_diagnostics`（含 `evidence_origin`/`supporting_rows`），判定与退出码不变。
- 写侧：FIX-664 新拒绝码 `degraded_line_closed`、`degraded_line_unverified`、`record_only_unbound`、`line_conflict`、`line_unbound`，摘要新增 `line`、`next_round_guidance`、`line_reopen`；`next_round` 机器 ID 不变。DEC-563 只对冻结 allowlist 的 `EVD-2788` 输出 `FACT GROUNDING: exempt ...`，新行仍阻断。
- 治理记录：FIX-679 新单元根契约多 `authority` 键（字符串 `"未指定"`，存量不迁移）；DEC-563 豁免行是普通 EVD 行，不改 `schema v1`；FIX-681 只新增 R2 回执，R1 不变。

## 升级与回退

- 回退基线：0.103.1（标签 `v0.103.1`）。
- 升级：按发布核对清单在隔离消费项目执行 0.103.1 → 0.103.2；保留治理记录、归档、操作账本与用户文件。迁移说明见 `docs/migration/governance-cli-migration-0.103.2.md`。
- 回退：按 `rollback-plan-0.103.2.md` 回到 0.103.1，核对检查 17/21/22、`governance-write-guard`、真实追加与归档完整性。回退后旧代码仍会阻断带注记的历史行，且 linked worktree 恢复旧的整段放行行为；这是安全回退，不是等价回退。
- FIX-660 回退后，签核消费后的整树漂移不再有原生重开路径，发布检查会继续拒绝；需在回退记录中注明。
- 0.103.1 的复审熔断生效日常量（2026-12-18）继续有效；0.103.2 若调整熔断/解除规则，须在版本计划中另定生效日并说明存量处置。本版 FIX-671 只放宽“解除提示”，不改变失败判定、段边界或计数。

## 已知限制

- 治理根不在仓库顶层（N10）经用户裁决（Q-0033）本版不支持；仍按 `identity_unknown` 拒绝写入，发布说明与迁移指南写明边界。
- FIX-668 共享解析器使归档合并副本 `EVD-1947` 由 `PASS→BLOCKING`（迁移指南路径 `docs/diagnostics/dsh-contract-preflight.md` 不存在）；热账本无状态变化、无 `BLOCKING→PASS`，按变严接受并在此披露。
- DEC-563 历史豁免截止日 **2026-12-12**；只豁免冻结 allowlist 的 `EVD-2788`，新行永不豁免。
- 0.103.2 已把行为协议 C3/T2/N-4 与 `lifecycle.md`、`behavior-contract-details.md` 的计数措辞统一为“按轮计”；`SKILL.md`、`loop-engineering-registry.json`、`agent-communication-protocol.md` 仍有“份”的旧措辞，阈值与判定不变，列为 0.104 文档债，不在本版改契约正文。
- Check 37 当前会把已完成发布单元的 recheck 标记按当前索引树校验；REL-112（0.103.1）的已消费 digest 已按 REL-108 历史标记形态退掉（`attempt`/`evidence` 与 R8/R11 gate_history 不变），Check 37 恢复 PASS。0.104 应把 `release_unit_issues` 的 recheck 校验限定到当前 `release_version`，避免新版本提交后对旧发布单元误报（DEC-571）。
- FIX-680 只同步 N-2 文字，不改映射代码；被同一提问单指名的非 BLOCKED 轮继续按现行代码归线。
- FIX-681 只重钉 8 处失配绑定，R1 原件保留；实际消费者读数以发布证据为准。
- FIX-671 第二形状按 C5 行收尾语义处理，不新增逐通过 V3E；这是已知语义，不是漏报。

## 发布门

`check-release --version 0.103.2 --unit REL-113.release-g9 --require-changelog --lineage-mode candidate`，不加 `--skip-execution-gates`。候选件从候选提交 C 的树打包，正式附件从转换提交 T 的树打包，两摘要分别入账。

候选曾于 C1 `71daa24c`（tree `11bd5bb0`）冻结；其 Ubuntu `verify` 作业因 Python 3.11 `Path.read_text(newline=...)` 兼容与新增入口 `fact_grounding_notes.py` 未登记而失败（run `49048087246`）。为保持账本“转换提交父提交 = 唯一新增账本提交”的约束且不改写历史，从 C1 的父提交 `ac1968ec` 重冻 C2 `1cf11119`（tree `b7f71848`）：逐字节承接 C1 的全部发布文档、CHANGELOG 与账本，仅加两处测试修复（`REVIEW-REL-113-R6` 发现 F1/F2，`R7/R9` 关闭）。C1 及其候选件摘要作废，不用于交付。

## 发布后

2026-12-13 实测：PR #55 合并 `4e1339e9`；标签 `v0.103.2` → T `8c560412`；GitHub 发行页附件 `3,821,302` B / sha256 `0004decd9457956e918912a4f6b5868457adfe53b826b6aadaf59071a160016e`；released 账本为 NATIVE_RELEASED、tag PASS；匿名下载与隔离安装复验通过（`qa/github-release-anon.json`、`qa/anonymous-verify-0.103.2.md`）；T 树双平台 CI run `49058500190` 双作业 success（`qa/ci/ci-facts-t.json`）。

- 已完成：同步本地 `master` 到 `origin/master`（`4e1339e9`）；删除本轮发布分支 `zcode/v0.103.2-release`（C1）与 `zcode/v0.103.2-release-r2`（T）；移除临时工作树与临时文件（明细见[发布核对清单](release-checklist-0.103.2.md)第 9 项）。
- 已完成：`project/CHANGELOG.md` 随 T 提交；路线图随发布后文档提交更新；`plan-tracker` 与会话快照在单元退出后收口。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
