# 0.105.0 回退到 0.104.0

本回退计划以 0.105.0 候选树上的 Windows 与 Ubuntu 四阶段演练为准；候选包与演练回执路径、字节数、SHA-256、命令数与四阶段（0.104.0→0.105.0→0.104.0→0.105.0）结论记入[发布核对清单](release-checklist-0.105.0.md)与[发布签核](signoff-0.105.0.md)（Windows `.governance/materials/REL-118/distribution/package-win.json` 40,857 B / `6e7af65ae4bab8af2fb85186eb16c09038978f575d70587e3403bd8e253c71e8`、`rehearsal-win.json` 37,364 B / `d1fa20c8059c50971d81536aa94f27bd2a86a45eb9631fa5794dd1a11636613b`；Ubuntu `package-ubuntu.json` 40,897 B / `cd77ca32f93654f1147d544741c8ee212e6969a54cd8bd648404e6735bf4b4d3`、`rehearsal-ubuntu.json` 37,104 B / `f8e0c82696f2f117c9f45c0bc9a5738d18ff0ba4cc5dc3faa326509d977a5631`；四份均 PASS，四阶段 0.104.0→0.105.0→0.104.0→0.105.0，Windows package 58 命令 / rehearsal 43 命令、Ubuntu package 58 命令 / rehearsal 43 命令，快照恢复且匹配基线，`install_matches_archive=true`，Ubuntu `permissions_preserved=true`（Windows 不适用），0.105.0 阶段读面 `zero_writes=true`）。若出现以下任一情况，立即停用受影响的候选包并保留原件、日志和摘要：规则卡片/场景卡片与生成投影不一致或注入契约/预算失败；`governance-bootstrap`/`loop status` 默认输出变化；Check 44/45/46 误报或漏报导致门禁异常；D11a 外置正文缺失/指纹不符/正文丢失或旧版本读取新行失败；D11b 零命中观测记录仍追加或状态丢失、锁类回执丢失、冷回执封存丢操作或消费者失败；D7 `context-burden`/`dispatch check` 判定错误或 `review-record` 默认范围错误；D8 `closeout-cleanup` 删除非本轮/硬排除/受保护文件或回执覆盖；D13 写入源目录、越界输出或复验错判；发布包摘要或项目根解析不符；升级/回退改变用户文件或历史账本；CI 探针静默失效或断言假通过。

整体顺序：停止新工作 → 备份当前现场 → 取得并核对 0.104.0 正式件 → 恢复升级前账本快照 → 重新安装 0.104.0 → 复验入口、版本与项目根 → 重放回归/读面场景 → 记录差异。

## 回退开关与逐项边界

| 改动 | 回退开关／触发条件 | 数据与兼容性边界 |
| --- | --- | --- |
| D5 / FEAT-151 规则卡片与生成投影 | 无独立开关；触发条件：生成块与卡片不一致、槽位手改、手抄扫描命中、注入契约/预算失败、投影/e2e 镜像漂移。还原 `core/rules/`、`core/projections.json`、`sync_rule_projection.py`、`repository_projection.py` 接线、生成投影文件与 e2e 镜像。 | 无持久数据；旧版 0.104.0 无规则卡片/投影检查；保留生成前快照，单提交回退；回退后按 0.104.0 输出核对 SKILL/AGENTS/CLAUDE/governance/overview/persona。 |
| D6 / FEAT-152 场景卡片、常驻清单与 Check 44 | 无独立开关；触发条件：单卡 >2,000 tok 或查卡返回 >4,096 B、K-1..K-6 常驻断言缺失/失败、常驻预算超 6,200、Check 44 误报/漏报或姿态/窗口错误（WARN 窗口行被计数或 FAIL 窗口违规被漏掉）。还原 `core/cards/`、`governance_card.py`、`checks/card_budget.py`、`sync_scenario_cards.py`、`injection_budget.py`、`repository_projection.py` 接线、Check 44 常量/`registry.ADVISORY_SEGMENTS`/`release_gate_classes`/health section 与生成投影。 | 无持久数据；Check 44 回退须同步 `citation_domain` 三常量、`registry.ADVISORY_SEGMENTS`、`release_gate_classes` 与 health section 接线（回到 0.104.0 WARN-only：`POSTURE="warn"`、`CITATION_ISSUE_COUNT=0`、C 类、44 在 `ADVISORY_SEGMENTS`）；旧版 0.104.0 无 `governance-card` 与 K-1..K-6；回退后停用 `governance-card`。 |
| D7 / FEAT-153 context-burden、dispatch check、复审默认增量 | 无独立开关；触发条件：`context-burden` 使用 D0 未见字段或编造缺失输入、等级/阈值错误；`dispatch check` 误派未拒绝或合法工单误拒、未带 gate 的 review 行为/警告异常；`review-record` 默认范围错误（round≥2 未 delta / round 0/1 未 full / 显式 full 未覆盖）；快照 50 行预算异常。还原 `context_burden.py`、`dispatch_check.py`、`core/dispatch-policy.json`、`review_record.py` 默认值、`workflow_cli_operations.py` 注册、模板/协议/卡片/TOOLS。 | 无权威数据格式变化；已写入的审查记录（含 delta 默认产生的记录）仍可读；旧版 0.104.0 无 `context-burden`/`dispatch check`，`review-record` 默认 full（回退后复审需显式 `--scope full`）；回退后停止使用新命令；S1e WARN 消失。 |
| D8 / FEAT-154 closeout-cleanup、保留映射与 Check 46 | 无独立开关；触发条件：默认路径写入、删除硬排除/非本轮/受保护/受跟踪或跟踪状态未知/符号链接/reparse 路径、回执覆盖、`.governance/**` 被清理、Check 46 误报/漏报或适用性错误、未合入分支被删。还原 `closeout_cleanup.py`、`checks/closeout_domain.py`、`core/retention-mapping.json`、`registry.py`/`quickscan_registry.py`/`health_governance_sections.py`/`release_gate_classes.py`/`workflow_cli_operations.py` 接线与卡片/TOOLS；DEC-712/713 口径回退同步 `citation_domain.py`/`citation_unit.py`。 | 默认 dry-run 且零写入，执行前可回退；`--apply` 已删除的本轮临时文件**不可恢复**（性质上不可回退）——因此只清本轮创建并留清理回执；收尾清单/回执/目标对照记录保留审计；已合入分支引用删除后不影响提交历史；仓库外临时目录由协调者手工清理；不重写历史账本。 |
| D13 / FEAT-155 handoff-export | 无独立开关；触发条件：对源目录任何写入、`--output` 写入 `.governance/` 内、复验错判（篡改/缺失未发现或正常包被拒）、包含时间戳/绝对路径、包自摘要不符。还原 `handoff_export.py`、`registry.py`/`workflow_cli_operations.py` 接线与测试。 | 只读，无持久数据；用户已导出到 `.governance/` 外的包文件可自行删除；旧版 0.104.0 无该命令；回退后停止使用 `handoff-export`。 |
| D11a / FEAT-148 证据正文外置 | **开关 `GOVERNANCE_EVIDENCE_BODY_INLINE`**（设为 `1`/`true`/`yes`/`on` 强制内联回退；未设/非真值 = 默认外置）；或还原 `evidence_body.py`、`governance_store.py` 写路径、读侧检查器/`loop materials`/`recommendation_checks`/`task_priority`/commit-msg hook 接线、Check 45 注册与卡片/TOOLS。触发条件：外置正文缺失/指纹不符/正文丢失、写得悬挂指针、行 >2,048 B 未 fail-closed、旧版读取新行失败、Check 45 误报/漏报。 | 外置正文 `.governance/materials/<task>/artifacts/<operation_id>.json` 为新增且只追加（可校验）；热行保留旧版读取锚点/标记与非空摘要；旧 0.104.0 忽略 `artifacts/` 并可解析热行；回退时设置内联开关可让后续写入内联，历史外置文件保留供审计或随快照恢复；Check 45 只对生效日后新增带指针行计 FAIL，历史行 WARN；无历史账本改写。 |
| D11b / FEAT-148 回执与观测记录收敛 | 无独立开关；触发条件：零命中观测仍追加 deferred ledger 或 `.write-guard-state.json` 丢失上次 `surfaces`、有命中/错误未入账、锁类回执丢失、封存丢并发操作/重复或冲突、冷回执消费者失效、CLI 回执披露错误。还原 `triage_write_guard.py`、`receipt_sealing.py`、`governance_store.py`/`archive.py`/`archive_cli.py`/`closure_chain.py`/`decision_migration.py` 接线。 | `.write-guard-state.json` 新增 `observation_face`（旧 0.104.0 加载器容忍未知键）；冷回执 `.governance/archive/receipts/receipts-<task>.json` 为新增文件（完整回执；热账本仅留未归档操作）；0.104.0 不读取冷回执，回退时保留冷文件供审计并恢复升级前热账本快照、新写入记录另存；历史 deferred ledger 与锁类回执不删不改。 |
| 既有读面（0.104.0） | 本版未改 `governance-bootstrap/4`、`loop status --brief`、`governance-search`、`governance-progress`、索引 WAL 白名单与既有开关语义 | 无变化；回退到 0.104.0 时这些读面照常可用；0.104.0 正式件包含其全部修复。 |

**升级前账本快照**指升级前完整备份的 `.governance/` 热账本与证据账本（含 authority-ledger、evidence-log、decision-log、plan-tracker、flow-unit-runtime、session-snapshot、agent-locks、archive 索引及归档卷、loop 事件日志、`governance-store-ops.json`、`.write-guard-state.json`、`materials/*/artifacts/` 与 `.governance/archive/receipts/` 的当时状态）。回退时整份恢复，不与新版本数据合并；新版本写入的记录（含外置正文、冷回执、收尾材料）另存副本，供核查，不改写历史。

## 一旦被新版本写过就不能直接用旧版本读的数据

| 数据 | 新版本写入 | 旧版本读到的结果 | 处置 |
| --- | --- | --- | --- |
| D11a 外置正文与指针热行 | `.governance/materials/<task>/artifacts/<operation_id>.json`；热行单指针 + SHA-256 + 非空摘要（锚点/机器标记保留） | 0.104.0 不识别指针语法但保留锚点/摘要；旧读取方按旧格式可解析热行，`artifacts/` 不被消费（QA 2027-01-02 G7-2 PARTIAL：旧 0.103.3/0.99.0 可读外置行；D9 事件日志对账补录属 0.106.0 → `not_applicable_pre_D9`；仅本机 Windows 两旧版，WSL/其他宿主未覆盖） | 保留 artifacts 供审计；如需旧版只读外置行完整正文，先按以上人工核对或回退升级前快照；后续写入可设 `GOVERNANCE_EVIDENCE_BODY_INLINE=1` 回到内联 |
| D11b 冷回执 | `.governance/archive/receipts/receipts-<task>.json`（`ops-receipts-cold/1`）；热 `governance-store-ops.json` 移除已封存操作 | 0.104.0 不读取冷回执；已归档任务的已封存操作不在热账本中 | 冷文件保留在 `.governance/archive/receipts/` 供审计；回退以升级前快照恢复热账本；0.104.0 重新归档/清理不应删除冷文件（QA G7-3 旧归档 PASS、G7-4 旧清理 PASS；仅本机 Windows 两旧版） |
| D11b 观测状态 | `.write-guard-state.json` 新增 `observation_face.surfaces` | 0.104.0 加载器容忍未知键（兼容测试固定）；旧版继续写自己的键 | 无需迁移；回退后旧版忽略新键 |
| D8 收尾材料 | `.governance/materials/<发布任务>/closeout-register.json`（`closeout-register/2`）、`closeout-receipt.json`、`closeout-cleanup-receipt.json`、`closeout-0.105.0.md` | 0.104.0 无 Check 46/cleanup 工具，不读取这些材料；可能把收尾材料视为普通文件 | 保留收尾材料供审计；回退后由协调者按需人工清理；不把其中登记删除的文件误当权威数据 |
| D5/D6 规则卡片与场景卡片 | `core/rules/`、`core/cards/`、`core/projections.json` 等产品文件 | 0.104.0 不检查规则投影/卡片预算/常驻清单，旧版忽略额外文件 | 还原生成前快照（单提交回退）即移除；若不还原，旧版不消费但注入契约差异由旧版检查口径为准 |
| D11a 行级阈值拒绝 | 不写入超 2,048 B 热行（`RowTooLongError`/`schema_violation`） | 旧版没有该限制；不存在旧版「能读」的新超限行 | 无迁移；若业务确需超限，先缩短锚点/拆分证据或设置内联开关后按旧版上限评估 |
| D13 导出包 | 仅调用方显式 `--output` 写入的包文件（默认 stdout，零源写入） | 0.104.0 无 `handoff-export` | 用户文件，可自行删除；不在 `.governance/` 内 |

D5–D8、D13、D11 不新增「一旦被新版本写过就不能直接用旧版本读」的权威账本格式：本版无不可逆迁移，无新增权威账本格式，无事件日志（D9 属 0.106.0）。历史账本、归档与审查回执保持只读；D11a 外置正文与 D11b 冷回执为新增派生/审计文件（只追加、可校验），旧版不依赖它们读取既有字段。G7 旧版本共存/回退演练边界：QA 2027-01-02 非冻结工作树读数为 partial（G7-0 对照、G7-1 旧读外置行、G7-3 旧归档、G7-4 旧清理、G7-5 回退演练 PASS；G7-2 PARTIAL，`not_applicable_pre_D9`；仅本机 Windows 两旧版，WSL/其他宿主未覆盖），不替代候选阶段 Windows/Ubuntu 四阶段演练。Check 46 收尾一致性（class C）仅对 `>=0.105.0` 且收尾已开始的版本生效，QA 读数为 INFO 未适用（开发期），0.105.0 收尾正式首测在收尾阶段（G8）取得，不回溯 0.104.0。

## 整体回退到 0.104.0

1. 停止新工作与派发，保留当前 `.governance/`、工作树、日志与回执；记录当前版本、候选提交与所有未完成单元的状态。
2. 从 GitHub [v0.104.0 发行页](https://github.com/peterwangze/software-project-governance/releases/tag/v0.104.0)取得正式插件包 `peterwangze-software-project-governance-plugin-0.104.0.tgz`，核对发行页 SHA-256 为 `8171a4b0e82e08759b0a95f90d767bce8389044a5df55af01c449ae133d8ad25`（0.104.0 正式包，4,700,261 B；标签 `v0.104.0` 指向转换提交 T `c15f3fce8c77703b92a2179bad9609e5bad9b580`，PR #74 合并提交 `2be24c074971e7d799c54aa8c33a3e8347763f84`；见[版本计划](version-plan-0.105.0.md)第七节与 `.governance/materials/REL-117/publication/receipt.md`）。备份消费项目、原安装配置、`.governance` 与用户文件，记录摘要；保留 0.105.0 新写入的外置正文/冷回执/收尾材料副本（若有）。
3. 恢复升级前 `.governance` 快照；新版本写入的记录另存副本，不合并、不改写历史；删除/移出 0.105.0 新产生但未随快照恢复的派生/临时项（按已登记清单）；保留历史账本与归档原样。
4. 在独立 npm 配置与缓存下重新安装 0.104.0 正式件；从消费项目根运行 `governance-bootstrap --format json`、`check-archive-integrity` 与 `check-governance --fail-on-issues`，确认入口、版本、项目根与归档完整性。
5. 重放 0.104.0 的相关场景与回归：`governance-bootstrap` 旧字段/默认输出、`loop status` 默认输出、`governance-progress`/`governance-search`、Check 44 WARN-only（0.104.0 无 Check 45/46）、规则/卡片注入契约的 0.104.0 基线、提交钩子与目标锁、`test_goal_bridge.py` 与 `tests/dsh-*.test.mjs`；记录 0.105.0 与 0.104.0 的行为差异与未验证项。
6. 填写回退演练回执，绑定版本读数、命令退出码、差异与摘要。若快照无法恢复或出现摘要差异，停止回退并保留现场，交协调者与 Release Reviewer 处置。

## Windows 回退演练

1. 取得 0.104.0 正式包并核对 SHA-256 `8171a4b0e82e08759b0a95f90d767bce8389044a5df55af01c449ae133d8ad25`；备份消费项目、原安装配置、`.governance` 与用户文件。用 PowerShell 读取记录时使用 `Get-Content -Encoding UTF8`，避免编码差异。
2. 在独立 npm 配置与缓存下，用 `npm install --prefix <隔离目录> --offline --ignore-scripts <本地包路径>` 依次安装 0.104.0 正式件、0.105.0 候选件、0.104.0 正式件，再重装候选件（每次使用独立目录）。
3. 每次从消费项目根运行已安装的 `skills/software-project-governance/infra/verify_workflow.py`，分别执行 `governance-bootstrap --format json`、`check-archive-integrity` 和 `check-governance --fail-on-issues`。预期：bootstrap JSON 有效、`resolve.resolved_root_ok == true`、版本字段与实际安装版本一致；`check-archive-integrity` 退出码 0；`check-governance` 退出码 0 或只出现升级前已登记的警告（逐条列出）。记录每个阶段的命令输出与文件摘要（0.105.0 候选实际读数：`distribution/package-win.json` 40,857 B / SHA-256 `6e7af65ae4bab8af2fb85186eb16c09038978f575d70587e3403bd8e253c71e8`（58 命令，PASS；rollback `snapshot_restored=true`、`restore_matches_baseline=true`，基线树 `2cb7755248a6019593be72e2a043bf7677331da7e450e17710a61c056d46fa18`）与 `rehearsal-win.json` 37,364 B / SHA-256 `d1fa20c8059c50971d81536aa94f27bd2a86a45eb9631fa5794dd1a11636613b`（43 命令，PASS；四阶段项目树 `1ab90f2fdc035406ffe6b559234210c58df130ef0bcf64dc926b2ae0bccb9a86`、`project_changes=[]`，`samples_ran=false`））。
4. 在候选件上运行 `node --test tests/*.mjs`（记录 Node 版本）与 `test_goal_bridge.py`，记录通过数；核对规则投影/卡片/注入契约与预算、`governance-card` 返回预算、`context-burden`/`dispatch check`（含误派拒绝与未带 gate 的 warnings）、`review-record` 默认 `--scope`（round≥2 delta）、`handoff-export` 只读与 `--verify`、`closeout-cleanup` 默认 dry-run 零写入、Check 44 FAIL/Check 45/Check 46 不适用、D11a 写序与 `GOVERNANCE_EVIDENCE_BODY_INLINE` 内联回退、D11b 零命中观测写 `.write-guard-state.json` 与冷回执封存。
5. 重放回归场景：`governance-bootstrap`/`loop status` 默认输出、`governance-progress`/`governance-search`（0.104.0 既有）、`governance-card`、`context-burden`、`dispatch check`、`handoff-export` 导出与复验、`closeout-cleanup` dry-run、evidence-append 外置与内联回退、归档封存回执、Check 44/45/46 用例；记录 0.105.0 与 0.104.0 的行为差异，不改写历史。
6. 回到 0.104.0 后恢复升级前 `.governance` 快照；检查 0.105.0 新产生的外置正文/冷回执/收尾材料已按计划保留或另存，任务、证据、归档与用户文件摘要与升级前一致。若快照无法恢复或出现摘要差异，停止回退并保留现场。
7. 填写回退演练回执：命令、退出码、版本读数、差异与摘要记入候选的 `.governance/materials/REL-118/distribution/package-win.json` 与 `rehearsal-win.json`。已填入 `package-win.json` 40,857 B / SHA-256 `6e7af65ae4bab8af2fb85186eb16c09038978f575d70587e3403bd8e253c71e8` 与 `rehearsal-win.json` 37,364 B / SHA-256 `d1fa20c8059c50971d81536aa94f27bd2a86a45eb9631fa5794dd1a11636613b`：四阶段 0.104.0→0.105.0→0.104.0→0.105.0 全部 PASS，命令数 58/43（package 17+15+11+15，rehearsal 14+11+7+11 含 4 次离线 npm install），rollback 快照恢复且匹配基线（package `after_restore_sha256=2cb7755248a6019593be72e2a043bf7677331da7e450e17710a61c056d46fa18`、rehearsal 四阶段 `after` 等于基线 `1ab90f2fdc035406ffe6b559234210c58df130ef0bcf64dc926b2ae0bccb9a86`），`install_matches_archive=true`，`permissions_preserved` 不适用（Windows）。

## Ubuntu（WSL）回退演练

1. 同 Windows 第 1 步取得并核对 0.104.0 正式包与备份；0.104.0 正式包 SHA-256 为 `8171a4b0e82e08759b0a95f90d767bce8389044a5df55af01c449ae133d8ad25`。
2. 在独立 npm 配置与缓存下，用 `npm install --prefix "$ISOLATED" --offline --ignore-scripts "$PKG"` 依次安装 0.104.0 正式件、0.105.0 候选件、0.104.0 正式件，再重装候选件（每次使用独立目录）。
3. 每次从消费项目根运行 `python3 <隔离目录>/skills/software-project-governance/infra/verify_workflow.py governance-bootstrap --format json`、`check-archive-integrity` 和 `check-governance --fail-on-issues`。预期同 Windows 第 3 步；0.105.0 候选实际读数：`distribution/package-ubuntu.json` 40,897 B / SHA-256 `cd77ca32f93654f1147d544741c8ee212e6969a54cd8bd648404e6735bf4b4d3`（58 命令，PASS，`permissions_preserved=true`，基线树 `0a6482e5ee76faea53516639f6f66632ca49923a3293825ab2e25d2c8f74e880`）与 `rehearsal-ubuntu.json` 37,104 B / SHA-256 `f8e0c82696f2f117c9f45c0bc9a5738d18ff0ba4cc5dc3faa326509d977a5631`（43 命令，PASS，四阶段 `permissions_preserved=true`，基线树 `7572d85ab1aa192f56e5b9f26890de8cbc874a651e61455d30d623b1c0154a60`）。
4. 在候选件上运行 `node --test tests/*.mjs` 并记录 Node 版本与通过数；Ubuntu 必须安装 Node，不能以「node: not installed in WSL」作为读数。记录目标锁/POSIX 路径读数、索引在系统 SQLite 下保持回滚日志模式、D11a 文件权限/路径与 `GOVERNANCE_EVIDENCE_BODY_INLINE` 内联回退、D8 路径 lstat/junction 保护、D13 带空格路径与只读导出。
5. 重放场景，预期同 Windows 第 5 步；记录 0.105.0 与 0.104.0 的行为差异。
6. 回到 0.104.0 后恢复升级前快照，预期同 Windows 第 6 步。检查文件权限、行尾与可执行位没有被回退过程改变；如发现差异，记录并停止。若在 `/mnt/c`（9p drvfs）位置演练，按既有已知限制说明 `permissions_preserved` 区分力有限。
7. 填写回退演练回执；路径与 SHA-256 记入候选的 `.governance/materials/REL-118/distribution/package-ubuntu.json` 与 `rehearsal-ubuntu.json`：`package-ubuntu.json` 40,897 B / SHA-256 `cd77ca32f93654f1147d544741c8ee212e6969a54cd8bd648404e6735bf4b4d3`（58 命令，PASS，rollback `permissions_preserved=true`）与 `rehearsal-ubuntu.json` 37,104 B / SHA-256 `f8e0c82696f2f117c9f45c0bc9a5738d18ff0ba4cc5dc3faa326509d977a5631`（43 命令，PASS，四阶段 `permissions_preserved=true`）；四阶段 0.104.0→0.105.0→0.104.0→0.105.0 全部 PASS，rollback 快照恢复且匹配基线（package `after_restore_sha256=0a6482e5ee76faea53516639f6f66632ca49923a3293825ab2e25d2c8f74e880`、rehearsal 四阶段 `after` 等于基线 `7572d85ab1aa192f56e5b9f26890de8cbc874a651e61455d30d623b1c0154a60`），`install_matches_archive=true`。

## 发布后回退

若问题发生在发布后，先停止分发并告知受影响用户。按实际授权在 GitHub 发行页标明影响和回退入口，恢复已核验的 0.104.0 正式件（SHA-256 `8171a4b0e82e08759b0a95f90d767bce8389044a5df55af01c449ae133d8ad25`）并重做第 3 步。保留原标签与附件供核查。撤回发布或变更真实安装前须确认相应授权。

## 快照与清理注意事项

- 升级前完整备份 `.governance/`（至少 plan-tracker、evidence-log、decision-log、risk-log、authority-ledger、flow-unit-runtime、session-snapshot、agent-locks、archive/index 与归档卷、loop-event-log、governance-store-ops.json、.write-guard-state.json、`materials/*/artifacts/` 与 `.governance/archive/receipts/` 的当时状态）；记录备份文件数、字节数与 SHA-256。回退时整份恢复，不合并。
- 派生/新增文件不属于权威账本：D11a `materials/*/artifacts/*.json`、D11b `archive/receipts/receipts-*.json`、`.write-guard-state.json` 的 `observation_face`、D8 收尾材料（`closeout-register.json`、`closeout-receipt.json`、`closeout-cleanup-receipt.json`、`closeout-<version>.md`）、D5/D6 生成文件（`core/rules/`、`core/cards/`、`core/projections.json`）；回退时按快照或登记清单处置，不把它们写入快照作为权威记录。
- 0.105.0 不产生事件日志（D9 属 0.106.0），不改写历史 EVD/DEC/REVIEW 行；如升级前快照与当前账本摘要不同，停止回退并保留现场。
- 发布后清理按 FIX-728 与 D8 工具执行并留清理记录（`closeout-cleanup` 默认 dry-run，核对本版收尾清单后 `--apply`，保留清理回执）；清理不删除发布证据、回执、账本、外置正文/冷回执与发行件；来源不明文件保留并列清单。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
