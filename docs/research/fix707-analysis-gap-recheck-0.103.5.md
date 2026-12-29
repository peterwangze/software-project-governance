# FIX-739 补核记录：FIX-707 分析 v4 第 11 节未覆盖事实缺口

> 任务：FIX-739（P2，目标版本 0.103.5）。补核对象：`.governance/materials/FIX-707/analysis-whole-workflow.v4.md` 第 11 节（`:340-352`）。
> 补核基线：分支 `zcode/release-0.103.5`，工作树 HEAD `6983475d1f77b095c695753d990fbcf8dce92346`（2026-12-29）。工作树上有其他任务的并行改动；以下行号与读数均为本次在该工作树的实测值，不保证与其他候选或历史快照一致。
> 勘误指针：`.governance/materials/FIX-707/analysis-whole-workflow.v4-erratum-1.md`（v4 sha256 `983ae4d3e06ce022844fc429d6b30e5f43d9f7fa885a9b9150131d0f7df9e81a`）。勘误只改第 7.3 节"审查到限换路径的计数口径"（逐行按任务+门计数、非目标线按 task 级证据行；`consecutive_empty_paths` 仅用于预算/停滞；任务行降为 blocked 仅限 `triaged`/`dev`/`review`），不增删第 11 节的任何缺口项，本记录仍按第 11 节原文逐项补核。
> 约束与范围：只读检查、只写本报告；未改产品代码，未改 `.governance` 台账行；P12 适用（分析范围为工作流整体，无排除项）。第 11 节列出的每项均给出处置；不能核实或只能部分核实的，在文中与第 5 节如实登记原因。

## 1. 处置总表

| 编号 | 第 11 节缺口 | 本次处置 | 结论摘要 |
|---|---|---|---|
| A1 | 四份 CLI 迁移说明只检索命中行 | 基本核实 | 四份文件已通读/核对关键条文，所引条款与当前代码一致（见 2.1） |
| A2 | 适配层非文档文件未盘点 | 已补核 | 6 个 `adapter-manifest.json`、6 个 `launch.py`、DSH `AGENTS.md.template` 与 Python 模块、Pi TypeScript 扩展均已列清单并读关键路径（见 2.1） |
| A3 | R2-141 未指定授权人不能改验收是否已放开 | 已核实 | 未普遍放开；只保留 DEC-594(2) 的技术联动出口，不改固定验收命令；字面 R2-141 仍成立（见 2.1） |
| B1-B23 | 检查与代码叶、单测、13 张面、未归类三处、目标桥四段、只做站点枚举的模块、钩子、站点行、7.5 设计事实 | 多数已读到叶；部分只能部分核实 | 逐项见 2.2；测试只跑了 `test_verify_workflow.py`（1181 项通过），其余套件未全跑；站点行与部分长模块未逐行通读 |
| C1 | 归档历史决定 485 行未做全量分布 | 部分核实 | 确认 485 行/481 个编号及重复编号；因旧行有未转义竖线，精确"决策人"分布不可靠，未强行给出（见 2.3） |
| C2 | "每个工作单元最多打断一次"的决定原件 | 未能核实 | 未找到引入该规则的决定行；最早只追到 FIX-093 提交与后来引用（见 2.3） |
| C3 | 提问单数字/八种形状由谁拟定 | 部分核实 | 由 Architect 设计稿（2026-11-27/28）拟定，依据若干用户裁决；未找到对这些数字与形状表的单独用户裁决（见 2.3） |
| C4 | 交付物审查的最早决定 | 部分核实 | 最早可追溯为 FIX-017/018 提交（2026-04-30）；未找到对应决定记录原件（见 2.3） |
| D1 | 更早的到限逐次清单 | 未能核实 | 决定账只记到 DEC-365、DEC-625/631/638；无逐版本 check 30 输出归档，完整次数不可得（见 2.4） |
| D2 | FIX-689 的耽误时长 | 部分核实 | 精确首次被拦时刻无记录；由提交与材料时间可观察窗口约 12 小时 54 分（见 2.4） |
| D3 | 每次提问的分项耗时 | 未能核实 | 清单无措辞复核/机检/登记分项时间字段；只能算登记到最后发出与答复（见 2.4） |
| D4 | 用户实际看到弹框的时刻 | 未能核实 | 账本只有登记与末次发出时刻，无宿主显示/弹出时刻（见 2.4） |
| D5 | 锁过期与预算暂停的完整次数 | 未能核实 | 只能按关键词统计下界，不是结构化事件表（见 2.4） |
| D6 | FIX-657 守护与更早 V3 在 12-18 三张升级单中的因果份额 | 部分核实 | 两者都是必要条件；记录没有量化份额，不能给出比例（见 2.4） |
| D7 | Q-0037 到限在主账无对应决定行 | 已核实 | 清单有答复且无 DEC 行；证据行与 `reviews/FIX-683-Q0037-resolution.md` 有记录（见 2.4） |
| E1 | D 路 10 项未找到可靠出处 | 已核对报告，未能新增外部核实 | D 路 §7 逐项列明 10 项；主分析以类比标注；本次未做外部检索，缺源结论仍成立（见 2.5） |
| E2 | D 路三处毛病 | 已核实 | S2 在分析中已更正，D 原报告未改；标签未落到条目；若干引号为转述——均由 R1/R2 复核报告指出（见 2.5） |
| E3 | 24 个出处存在/23 支持/14 未打开 | 已核实 | R1 报告列 24 个打开、14 个未开；R2 复述 24 存在、23 支持（见 2.5） |
| F1 | K2 设计稿"文件表 33 个" | 已核实 | v4a 文件表 32 行 + 第 33 行测试文件 → 33 个；23 产品/条文/镜像 + 10 测试（见 2.6） |
| G1 | 宿主是否有命令白名单 | 部分核实 | 可读配置与 app.asar 字符串中未发现命令白名单键；但不能证明编译宿主所有代码均无（见 2.7） |
| G2 | DSH 写工具在 workspace-write 下能否改目标工件 | 部分核实 | 宿主包说明 write/edit 被限制在工作区+临时根；直写目标工件可行也不具备登记校验，不能作常规通道；未做受控宿主实测（见 2.7） |
| G3 | 隔离实跑会话外命令的原样命令行 | 部分核实 | 回执文件有原样命令、驱动路径与 sha256；临时驱动与快照已不在，无法复跑（见 2.7） |
| G4 | 真实数据里"带备注通过"的字面值 | 已核实 | 运行时 `gate_history` 有 137 条 `APPROVED_WITH_NOTES`；当前 `goal_bridge` 已按两种通过算接受（见 2.7） |
| G5 | 目标桥在当前宿主是否启用 | 部分核实 | 当前 shell 环境变量未设置，默认启用，且 `.governance/goal-bridge/` 有 5 个工件；其他进程环境未核（见 2.7） |
| H1 | 0.107.0 至 0.109.0+ 切片未逐条展开 | 部分核实 | 当前路线图有 0.107 切片表、0.108/0.109+ 分组条目；仍非逐项验收读数（见 2.8） |
| H2 | 主仓库路线图 250 行与候选 301 行不一致 | 未能复现原差异 | 当前工作树 317 行；b50c2897 对象 289 行；v0.103.4 候选工作树已不在（见 2.8） |
| H3 | 检查 30c 移出 0.103.4 后的去向 | 部分核实 | DEC-582 只写"移出本版"；后续版本计划未列去向；代码仍保留 30c（见 2.8） |
| I | 协调者自己的做法是否列入且无豁免 | 已核实 | RC1、RC6、第 7 类、F 路读数与第 11 节均明确列出，无豁免（见 2.9） |
| J | §7.5 设计阶段三项事实 | 部分核实 | 设计稿有改写清单、循环层改法与沙箱限制说明；仍留有未读准则体/严重度/解析器待设计阶段确认（见 2.10） |

## 2. 逐项补核

### 2.1 文档条文（A1-A3）

**A1 四份 CLI 迁移说明。** 四份文件当前行数：`docs/migration/governance-cli-migration-0.102.1.md` 495 行、`governance-cli-migration-0.103.0.md` 23 行、`governance-cli-migration-0.103.1.md` 60 行、`governance-cli-migration-0.103.2.md` 54 行。0.102.1 的条款段包括 `S1a`（:5 预期内拒绝诊断信封）、`S23`（:102 任务行状态格单一读取器与 `--anchor`）、`FIX-607`（:157 目录规则）、`S5`（:176 `unresolved_blockers` 同源）、`S11b`（:208 `locks-amend`）、`FIX-581`（:235 任务行写入收据），后续还有 FIX-614/582/611/612/562/579/585/587/588 各节；本次通读未发现与当前实现/条例相冲突的陈述。0.103.0 的 CLI JSON、任务行操作与回滚（:3/:9），0.103.1 的 `--corrects` 更正、P0 角色标记、发布前旧读者窗口（:7/:52/:56），0.103.2 的 linked worktree、写侧拒绝码、事实依据豁免与已知限制（:13/:34/:45/:49）均已核对。**结论：缺口已补，文字与实际条文一致；未改文档。**

**A2 适配层非文档文件。** 已盘点并读取关键行为：
- 6 个 `adapters/{claude,codex,dsh,gemini,opencode,pi}/adapter-manifest.json` 均为 JSON；共同含 `entry_type`、`support_status`、`gate_behavior`、`native_entry`、`runtime_capabilities`、`launcher` 等。`claude`/`codex` 的 `ask_user_question` 标 `degraded`（走宿主对话或阻塞）；`dsh`/`pi` 标 `native`；`gemini`/`opencode` 标 `unsupported`（走宿主对话或降级）。各清单的 `gate_behavior.on_fail` 均为 `block-next-stage`。
- `adapters/claude/launch.py`、`adapters/codex/launch.py` 是薄启动器，调用 `adapters/manifest_report.py` 打印清单报告；`gemini`/`opencode`/`pi` 的 `launch.py` 读取清单后打印只读字段（`runtime_e2e`、`gate_behavior`、`validation` 等），没有交互或停止逻辑；`adapters/pi/launch.py` 同样只读。
- DSH：`adapters/dsh/AGENTS.md.template:1-60` 是**薄指针**，不改写规则；第 11-14 行保留"默认不停、不问；提问按三关并经 `question-batch check`"的入口语句，含 SELF-CHECK、模式确认、Agent Team 映射；`adapters/dsh/launch.py` 的 `write_side_refusal`（:939）在安装/卸载/冒烟写真实家目录前拒绝，`smoke_preset`（:1549）拒绝真实 `DSH_HOME`、在临时目录安装并核验（退出码 PASS=0/FAIL=1/REFUSED=2），`verify_preset_loading`（:1371）校验渲染后的预设行；`composition_merge.py` 以 `_refuse` 对渲染/合并形状做硬失败（如 `OVERLAY_ROW_INVALID`、`PERSONA_TOKEN_MISSING`、`PLANE_UNUSABLE`），`preset_transaction.py` 用安装锁与恢复日志，`smoke_attribution.py` 用真实家目录前后指纹与并发写入归因判定冒烟可信度。这些模块不包含面向用户的提问；失败均为拒绝/错误码。
- Pi：`adapters/pi/extension/ask-user.ts` 把 `ask_user_question` 桥到 `ctx.ui.select/confirm/input`，`exposure: "model-only"`、`executionMode: "sequential"`；无 UI 的 headless 模式立即返回 `GOV_ASK_USER_HEADLESS` 错误（:129-133/:245-253）；`dispatch-agent.ts` 启动嵌套 pi 子进程，强制 `--exclude-tools ask_user_question,dispatch_agent`（:271）防递归，子进程失败以错误工具结果返回（:294 附近）；`index.ts` 注册两个桥工具，`nested-runner.ts`/`paths.ts`/`work-unit.ts` 只做进程、路径与单元上下文。未发现跳过用户交互、自动批准或隐藏停点的代码。
- 适配器清单加载集中：`adapters/manifest_report.py` 与 `skills/software-project-governance/infra/adapter_readiness.py:16` 的 `_load_adapter_manifest`；`adapter_contracts.py:366-383` 用它做静态校验。**结论：适配层非文档文件已盘点；没有发现与"默认不停、唯一提问通道"的新方向相冲突的实现。**

**A3 R2-141 未指定授权人不能改验收。** 当前候选没有普遍放开验收修改：`skills/software-project-governance/infra/loop_alignment.py:68-76` 的 `TECHNICAL_LINKAGE_REMEDY` 明文"技术联动无需用户授权，也不改根契约……不改单元的固定验收命令；固定验收命令的变更按 `core/lifecycle.md:45` 另建获授权单元"；`:77-79` 与 `:81-88` 将未指定授权人归一；`:411-416` 在授权未指定时拒绝修订，`:417` 要求 `actor` 匹配原授权人；`core/lifecycle.md:24`/`:26` 同时写"授权人可未指定；未指定时不能改验收标准"与技术联动出口；`:45` 写固定验收命令变更另建获授权单元。`loop_workflow.py:1075,1111` 与 `workflow_cli_operations.py:389` 的帮助文案同样保留拒绝与救济。**结论：只放开了 DEC-594(2) 的技术联动（改证据/取证路径、经关联决定留痕），不是 DEC-592(3) 下的一般契约修改；R2-141 的字面规则仍成立。** 没有需要修的产品代码。

### 2.2 检查与代码叶（B1-B23）

下列行号为当前工作树读数；v4 之后如代码已重做，按当前代码记录并注明与 v4 的差异。

| 编号 | 对象 | 当前核实结果 |
|---|---|---|
| B1 | 检查 3 `verify_attempt` | `skills/software-project-governance/infra/checks/loop_receipts.py:364-448`：按审查回执（`_review_receipt(... published=True)`）或观察结果两条路径核验；核对名称/迭代/尝试/结果一致，并合并 disclosure。`formal_review` 在 :248，`PublishedReceiptScan` 在 :328，`receipt_issues` 在 :390。已读到叶。 |
| B2 | 检查 14 决定台账与严重度 | `skills/software-project-governance/infra/ledger_identifiers.py:676-728` 的 `_decision_table_issues` 检查 5 格紧凑表与 11 格长表必填项/日期；`check_structural_validity` 在 :749 调用。`plugin_assets.py:43-47` 的 `structural_issue_is_blocking` 在缺 `severity` 时默认 `ERROR`，只有 INFO/WARN 不阻断；`health_governance_sections.py:363` 的 section 14 据此计数。已读严重度赋值：结构/字段缺失默认阻断，布局与未知形状为 INFO。 |
| B3 | 检查 27/归档完整性面 | `governance_archive_data.py:582-614` 的 `_load_archive_module` 加载归档模块并注入根；:615 起 `check_archive_integrity` 调用 `analyze_auto_archive_candidates()`，有可归档项时 `pass=False` 并报 `Archive trigger gap`，再合并 `archive_module.verify_archive_integrity()` 结果（残差/索引）；`health_governance_sections.py:473` section 27。当前只读模块判定与包装层，归档索引细项仍由归档模块内部实现承担。 |
| B4 | 28c 快照事实源子检查 | `hot_governance_facts.py:347-383` `_snapshot_fact_source_issues` 对比会话快照的 workflow 版本与 plan-tracker 版本、快照日期与最新已发布版本，检查缺失/不可解析日期与缺最新发布版本；`check_hot_fact_source_consistency` 在 :397。已读到叶。 |
| B5 | 28j/28l 发现函数 | `capability_context.py:113` `discover_capability_context`、:463 `check_capability_context`、:589 `check_host_capability_context`；host/项目受限条件包括 no_network、no_plugin_install、no_mcp、no_browser、no_sub_agent、local_skill_only、codex_cli_blocked、gemini_auth_blocked；校验 status/source_facts/validation_command/no_overclaim_boundary/blocked facts 等。28j 在 `health_product_sections.py:257`；**28l 在 :296 且不再有"待定"标记，直接运行 `check_host_capability_context`（不挂 product_gate_active）**。已消除 v4 的 28l 待定。 |
| B6 | 28w K-1 至 K-13 准则体 | `checks/dsh_boundary.py` 1903 行，逐项读到：K1 :391-413 合同可读/字段；K2 :564-588 宿主外字面量白名单预算；K3 :591-607 overlay 形状；K4 :613-646 token 匹配；K5 :656-699 hook 路径；K6 :762-779 patch 形状（单插入、禁按 id UPDATE/trust/!!js）；K7 :971-1072 版本证据与 TTL（ceiling/报告口径）；K8 :1125-1209 覆盖声明（强声明需夹具）；K9 :1242-1296 disposition；K10 :1302-1399 结构不变量；K11 :1437-1493 allowlist 棘轮；K12 :1777-1838 单一判定锚；K13 :1627-1700 演练基线/TTL。**当前代码另有 K14 `k14_plane_reader_bindings` :1706-1721（v4 之后新增）**；`check_dsh_boundary` :1724，`emit_check_section` :1846。 |
| B7 | 28v 组合聚合 | `dsh_compat.py:2169-2252` `_aggregate_composition` 折叠组合，行类别 FINDING/UNVERIFIED/PASS/INFO；解析错误、未声明 kind、finding 记入 failures。`:2254` `_resolve_verdict`：有 failures→FAIL；没有启用行/组合/比较→NOT_RUN；只有存在比较才 PASS。28v 在 `health_product_sections.py:535-555`，仅 product gate active 时调 `emit_check_section`。 |
| B8 | 18h 脚手架文本校验 | `scaffold_contracts.py:111-141` 的 `_validate_deterministic_scaffold_text` 检查 ≥800 字符、弱语言/结构词、必需 7 段、每信号 ≥120 字符与 ≥2 个信号/要点、可运行命令、质量维度、禁用宽泛 scope；`check_deterministic_scaffolds` 在 :141；`delivery_check_bindings.py:315-318` 包装；section 18h 在 `health_delivery_sections.py:229-247`。 |
| B9 | 检查 10 词表 | `checks/review_domain.py:386` `check_m5_compliance`；:421 `inline_patterns_cn = ["吗？","？","要不要","是否","确认吗","需要我","你想"]`，:422 `inline_patterns_en = ["Should I","Do you want"]`；匹配分 BLOCKING（中文内联问）/WARNING（英文）/BLOCKING（选项列表无提问单）；记录文档形态豁免由 `_record_shape_flags` 处理；`check_m5_compliance_with_record_scope` 在 :6439。词表已读。 |
| B10 | 交付验收回执与已发布回执扫描 | `delivery_acceptance.py:132` `_validate_contract`（release_version/goal_id/artifact/entrypoint/producer/verifier 等，producer≠verifier），:210 `evaluate_delivery_acceptance`（核对契约/回执 revision、artifact sha256、按修订提供新观察、全部 criteria PASS）；`loop_workflow.py:1529` `_review_receipt` 校验正式审查、字段重复、verdict、unit/gate、发布审查者/版本与快照钉；`review_record.py:2276` `PublishedReviewObjects` 以 `git cat-file` 批量确认提交/树对象，:2332 `verify_review_trust`；`loop_receipts.py:328` `PublishedReceiptScan` 扫描已发布回执，:390 `receipt_issues` 逐历史 attempt 核对。 |
| B11 | 决定投影三个读取器 | `decision_repository.py:333` `load_authority`（状态机/epoch/generation/backend 迁移合法性，fail-closed），:724 `render_markdown`，:761 `load_json_store`（`decision-store` schema v1），:1043 `load_projection_checkpoint`；`release_check_bindings.py:368` `_release_decision_row` 处理 MD_ACTIVE 不适用、不可核投影、JSON store 与 tag 授权；当前 `decision_projection` 面为 `not_applicable`。 |
| B12 | DSH 冒烟 `launch.py --smoke` | `adapters/dsh/launch.py:939` `write_side_refusal`；:1371 `verify_preset_loading`；:1549 `smoke_preset`：先拒绝真实 `DSH_HOME`（退出 2），派生/隔离安装并渲染，真实家目录前后指纹（`_real_home_witness`/`smoke_attribution.py`）验证只读未污染，缺 dsh CLI 时 live 面 `NOT_RUN`；退出码 PASS=0/FAIL=1/REFUSED=2，`HOST_PLANE_ABSENT` 走 2。 |
| B13 | 适配器清单加载 | `adapter_readiness.py:16` `_load_adapter_manifest`：缺失/非法 JSON 返回 `None` 并带错误；`adapter_contracts.py:366-383` 把加载结果用于静态契约校验；`host_check_bindings.py:13`、`exploration_evidence.py:23-28` 使用；6 个清单均可解析。 |
| B14 | `claim_negation` | `claim_negation.py` 93 行：`_claim_local_window` :24 用 `;；.!?！？|:：` 切句，:57 `is_claim_negated` 要求同一子句内每次出现都被否定；前置标记 ≤2 词、谓词 ≤36 词、后置 ≤3 词；`no` 需 `noun_claim_terms`。用于 `checks/capability_registry.py:54` 及包状态/发布文档/1.0.0 面。已读到叶。 |
| B15 | e2e 源根代理命令 | `product_fixture_validation.py:13-71` `_e2e_command_matrix`：status JSON（可带 `--release-scope`）、gates+scope、无 scope 的 gate G99、cleanup `--dry-run --json`、verify 已知失败签名、无 scope 的 loop status；校验器 :284-331、:362-389、:424；`cmd_e2e_check` :502。`release_execution.py:108-120` 在发布版本存在时给 governance health 与 e2e-check 传 `--release-scope`；`status_cli.py:35-59` 用 `release_scope.scope_units_view` 缩小状态/gates。**结论：`--release-scope` 下 status/gates 缩到本版任务，但无 scope 的 `loop status`、gate G99、verify 已知失败签名、cleanup 与全局 invalid loop_state 仍可触及项目状态；项目状态仍有路径进入 e2e 门。** |
| B16 | 单测 1174 个用例未读未跑 | 当前 `test_verify_workflow.py` 实际运行 **1181 tests，823.531s，OK**（`python -m unittest skills/software-project-governance/infra/tests/test_verify_workflow.py`，exit 0）。包内 `tests/test_*.py` 共 195 个文件、7672 个 `def test_`（全量套件未在本任务全跑）。v4 的 1174 已过时。 |
| B17 | 13 张面当前通过情况 | 已在当前树运行 `check-release --version 0.103.5 --skip-execution-gates --json`，结果见第 3 节。 |
| B18 | B6 未归类三处 | `release_readiness.py:180-200` `execution_gates` 把四道门失败并入 release issues，前缀环境分类（无结论不计为内容问题）；`:201-213` `project_ci` 现在**只报告**（写 `details["project_ci_evidence"]`，`report_only`），且仅宿主模式运行（`release_check_bindings.py:336`）；`release_check_bindings.py:49` `_release_exception_block` 与 :341-345 只写入 `details["governance_exceptions"]`，不进 issues（FIX-709 设计 6.7）。三处均已归类。 |
| B19 | `goal_bridge.py` 四段未读 | v4 所指四段在当前文件已读：预算配置/来源披露与 `judge_budget`（只披露不推荐，约 :450-700）；行级路径辅助与 `_review_segment_limit`/`_runtime_unit_gate_views`/`review_path_window`/`reconcile_line_markers`/`_line_switch_accepted`（约 :1940-2110）；路径窗口与记录（约 :2350-2585）；`record_path_switch`（:6646 起）与 `_record_line_path_switch_locked`（:7014-7201）校验/原子写。未发现这些段向用户提问；**重要更新：`:1744` `accepted_results = ("APPROVED", "APPROVED_WITH_NOTES")`，v4"目标桥只认 APPROVED"在当前分支已过时**。 |
| B20 | 只做站点枚举的模块 | `loop_alignment.py`（GuardRefusal :719，identity_unknown 拒绝 :777-842，index_busy :904，sleep :935）；`loop_event_log.py`（Win 锁 :362-385）；`task_row_update.py`（sleep :1122/:1166，refused :2629/:2635/:2644/:3164）；`governance_store.py`（`_LOCK_STALE_SECONDS=600` :332，锁等待 :808-837，`_stale` :859，`_ledger_transaction` :939，`validate_machine_evidence_row` :1270-1315）；`archive*.py` 只做了模块/函数级核对，未逐行通读。站点重枚举（205 个非测试 py/sh 文件、14 条正则）：1600 次命中/1585 个唯一行，v4 的 1518 已过时；主要集中 `governance_store.py`(141)、`goal_bridge.py`(119)、`change_triage.py`(110)、`review_record.py`(101)、`review_domain.py`(96) 等。**结论：这些模块的关键拒绝/锁/停顿路径已读；不是每行都通读，见 B22。** |
| B21 | 钩子仅 `commit-msg` 后半段 | 已核四个钩子的判定路径：`prepare-commit-msg`（17 行，清 `GOV_COMMIT_MSG` 后 exit 0）；`pre-commit`（479 行，自升级、linked worktree git 失败 exit 2 :337 附近、无有效自升级直接暂存 CLAUDE.md 阻断 :382-407、其余为警告/放行）；`post-commit`（493 行，只建议性提示，不改退出）；`commit-msg`（2264 行，消息不可读 exit 1、无 `.governance` 暂存提前 exit 0、任务号正则失败 exit 2、`commit_review.py` 缺失 exit 2、Step 12 事实依据缺失/编造/引用不可读阻断 exit 1（:1888,:2048,:2070,:2085,:2100）、Step 13 迁移指南 rc1/业务阻断 exit 1（:2181,:2199），不可用仅警告）。 |
| B22 | 1518 行站点仅约 30 行有初判 | 当前重枚举为 1600 命中/1585 唯一行（见 B20）；本次对拒绝、锁等待、sleep、退出码、钩子、路径切换等高风险站点做了定点阅读，但**没有对全部 1600 行逐行给出初判**。此项只部分核实；完整逐行分诊不属于本任务可交付的时间范围，已在第 5 节登记。 |
| B23 | 与重做直接相关的 7.5 事实 | 见 2.10。 |

### 2.3 出处（C1-C4）

**C1 归档决定分布。** 读取 `.governance/archive/decisions/*.md` 中 `> | DEC-...` 行：**485 行、481 个唯一编号**；重复编号为 DEC-090、DEC-091、DEC-092、DEC-093（各出现两次）。单元格形状：5 格 308 行、11 格 157 行，另有 20 行为非标准形状（3/6/9/10/12/16/18/19/20/25 格，来自未转义 `|`）。主账当前为 198 条 DEC 行（5 格 192、11 格 4、6 格 1、9 格 1），已非 v4 时的 164 条。**处置：行数、唯一编号、重复编号与形状已核实；因 20 行格式损坏，按列提取"决策人"分布不可靠，未强行给出精确分布，原始旧行不改写。**

**C2 "每个工作单元最多打断一次"的决定原件。** 在归档与主账中未找到引入该规则的决定行。最早可追的提交是 `414f2ebb`（2026-05-30，FIX-093，加入中断策略/交互边界守卫等）；`DEC-069`（归档 `decisions-v0.1.0-0.59.0.md:128`）是 0.39.0 产品成功门禁的日期，不是该规则原文；主账 `DEC-437`（`decision-log.md:72`，2026-11-28 用户答复）最早把它作为既有例外引用；`DEC-583`（:117）再次引用。**结论：未能核实决定原件与起草人；只能确认 FIX-093 提交与后来的引用。**

**C3 提问单数字与八种形状的拟定者。** `.governance/materials/REL-108/design-addendum-06-question-channel-r1.md:1-3`、`...-r2.md:1-3`、`...-r3.md:1-3` 均标"角色：Architect｜日期：2026-11-28"，`design-0.102.1.md:1-3` 标"作者：Architect｜日期：2026-11-27"；r2 第 10 行写"提问单 1 至 3 问"，:37-48 给出 F-01 至 F-08 固定形状封闭表；依据只列用户裁决 DEC-415/437/438/439/440/441/444 等，未找到针对"1 至 3 问"与"八种形状表"的单独用户裁决。当前 `question_shapes.py` 的 `FIXED_SHAPES` 只含 7 个形状（F-01、F-03 至 F-08；F-02 已随 FIX-690 删除，见 :205/:516/:614 兼容注释）。**结论：设计稿由 Architect 拟定，未见单独用户决定；当前形状已从 8 减为 7。**

**C4 交付物审查的最早决定。** `git log` 显示 `29f655c9`（2026-04-30 22:26:16 +0800，FIX-017，M7.4 新增 P0 任务/治理关键文件交付物必须经 AskUserQuestion 审查）与 `a4a25d76`（2026-04-30 23:21:12，FIX-018，把复审移到 commit 前并把摘要嵌入 AskUserQuestion）是最早可追溯规则提交；在归档与主账中未找到 FIX-017/018 对应的决定行。FIX-020、AUDIT-082 等后来提交只是迁移/拆分。**结论：最早提交已核实，决定原件仍未能核实。**

### 2.4 读数（D1-D7）

**D1 更早的到限逐次清单。** 决定记录中的相关条目：`DEC-094`（归档 `decisions-v0.1.0-0.62.0.md:44`，2026-07-04，Check 编号与 3 次熔断语义）、`DEC-247`（`decisions-v0.1.0-0.91.0.md:296`，V3 复合键链内轮次）、`DEC-365`（`decisions-v0.1.0-0.99.0.md:492`，2026-10-20 FEAT-102 R4 触发 V3 升级）、`DEC-625`（`decision-log.md:159`）、`DEC-631`（:165）、`DEC-638`（:172）。FIX-657 的 `a3-after-check30.json` 是当前账本的检查读数（violations 0、warnings 1083，其中 V3H 926、REVIEW_IDENTITY 140 等），不是历史逐次事件清单。归档证据中未找到逐版本 check 30 输出归档，故**无法得到完整次数**；已核实的只是上述明确点名的事件。

**D2 FIX-689 的耽误时长。** `FIX-689` 受理创建日期 2026-12-16（`change-triage/FIX-689.json`）。相关提交：FIX-687 `b11dc388` 2026-12-16 19:17:49、`65c903af` 19:52:45；FIX-689 修复提交 `dcc6f5fa` 与 `1bc62453` 均为 2026-12-17 08:47:12。材料时间：`design-v1.md` 12-16 18:45、`code-review-R0.md` 23:21、`code-review-R1.md` 12-17 08:22、`code-review-R2.md` 08:37。**首次被钩子误拦的精确时刻没有记录；可观察窗口从 12-16 19:52:45 到 12-17 08:47:12 为约 12 小时 54 分**；无法把整个窗口都归因为"被钩子耽误"（其中包含设计/复核时间），精确时长未能核实。

**D3 每次提问的分项耗时。** `.governance/pending-questions.json` 57 条：全部有 `registered_at`，44 条有 `last_asked_at`，`history` 合计 81 条，状态为 answered 39、withdrawn 17、parked 1；39 条有 `review` 引用（路径/轮次/sha256/结论）。字段集合为 `allowed_terms/answers/ask_batch/awaiting_result/blocking/conflict_count/history/id/last_asked_at/last_result/question_sha256/questions/raw_reply/refs/registered_at/review/review_round/shape/source/state/unanswered_count`，**没有"措辞复核开始/结束""机检完成""登记"分项时间字段**。可算登记→最后发出/答复的总时长与材料文件 mtime，不能还原每问分项耗时。

**D4 用户实际看到弹框的时刻。** 同一清单只有 `registered_at`、`last_asked_at` 与 `history.at`（发送/记录时间），没有 `shown_at`/`displayed_at`/`popup_at` 等宿主显示字段。**实际看到弹框的时刻不可得。**

**D5 锁过期与预算暂停完整次数。** 对 `.governance/evidence-log.md` 与 `.governance/archive/evidence/*.md` 做关键词计数（只读打开）：`过期文件锁` 2（0.103.1 归档 1、0.72.0 归档 1）、`文件锁过期` 1（0.102.1 归档）、`用量上限` 9（热 3、0.103.1 归档 2、0.102.1 归档 4，其中含"用量上限中断"2 条）、`预算暂停` 2（热 2）、`宿主用量` 2（0.102.1 归档）、`用量上限中断` 2。关键词多为自然语言叙述，覆盖同义表达不足且互相重叠；**只能作为下界，不能作为完整结构化次数**；账本没有这类事件表。

**D6 FIX-657 守护与更早 V3 的因果份额。** 读取 FIX-690 之前的 `review_fuse.py`（`git show 68bf246b^:skills/software-project-governance/infra/checks/review_fuse.py`，2407 行）：`FIX657_ESCALATION_RECORD_EFFECTIVE_DATE = date(2026, 12, 18)`（:50）；V3 段内到限计数、`_v3_not_escalated`（:1469-1477"fuse reached; escalation missing: BLOCKED receipt, F-02 sheet"）、`_v3_continuation`（:1479-1490）、`_v3e_*`（:1491 起）；到限触发条件为段内第 4 次 NEEDS_CHANGE（上限 3），链校验与日期门由 FIX-657 加入。`DEC-625`（:159）与 `DEC-631`（:165）明确记 12-18 检查 30 的 V3"到限而缺升级"；`DEC-638`（:172）记同日第三次到限与 Q-0057 撤回。**结论：两项都是必要条件——更早的 V3 三轮上限（DEC-094/DEC-247）提供"到限"计数，FIX-657 提供"缺升级链"的违规判定与 12-18 生效日；决定与报告均未记录可量化份额，不能给出各占百分比。** 当前分支 `checks/review_fuse.py` 已按 DEC-592/FIX-690 退役 V3/V3E（415 行，`PATH_RECORD_EFFECTIVE_DATE=date(2026,12,28)`），此条属于历史核对。

**D7 Q-0037。** `.governance/pending-questions.json` 中 Q-0037 的 `last_asked_at` 为 `2026-12-14T04:30:01.356076+00:00`，`history` 答复在 `04:48:01.614486+00:00`（约 18 分钟后），answers 为「拆小后重做并重新送审」/「不接受」；主账 `decision-log.md` 无 DEC 行引用 Q-0037（检索确认）；证据账有 EVD-2948、EVD-2949、EVD-2950、EVD-2951 提到 Q-0037；`.governance/reviews/FIX-683-Q0037-resolution.md:1-3` 记录 2026-12-14 用户原答复与返回点 FIX-683 G6。**结论与 v4 一致：该次到限在决定主账没有决定行，只能靠提问单、证据行与 reviews 文件还原。**

### 2.5 调研（E1-E3）

**E1 10 项未找到可靠出处。** `.governance/materials/FIX-707/research-user-intervention.md:353-364` 逐项列明，本次逐条核对报告原文：
1. 评审轮次上限（如 3 次）有效性的直接研究（:355）；
2. 代理工作流"到限就发问"模式的专门研究（:356）；
3. 归档/保留授权逐次审批的必要性（:357）；
4. 内部预算耗尽后询问用户的专门研究（:358）；
5. "三次"阈值的依据（:359）；
6. DORA/Accelerate 关于 CAB 的原始数据（:360）；
7. 常设授权的最优有效期/复核周期（:361）；
8. 审批疲劳的量化阈值（:362）；
9. NIST AI RMF 具体 human oversight 条款（:363）；
10. Vroom-Yetton 原文（:364）。
主分析对这些处均以"类比/推断、无直接研究"表述（如 :44、:348），没有把它们写成有直接研究的结论。**本次是仓库事实补核，未重新做外部联网检索；因此"未找到可靠出处"的结论维持 D 路报告，不能声称新增外部来源或证明互联网上不存在。** 未能核实的是"不存在此类研究"这一否定命题，如实登记。

**E2 D 路报告三处毛病。** `review-analysis-R1-sources.md:53`（R1-N-10）指出：证据强度标签（[共识]/[单一来源]）只在定义处出现、未落到任何结论；多处引号内不是原话（S2 的若干句、S30 等）。S2 读反由 `review-analysis-R1-sources.md:17`（R1-M-1）指出，主分析已在 `:44`、`:73`、`:348` 更正为"Claude Code 在连续三次被拦后是退回去逐项询问"，D 路原报告未改；R2 报告 `review-analysis-R2-sources.md:17` 确认"相符"处理。**三处毛病均已核实登记。**

**E3 复核二打开 24 个出处。** `review-analysis-R1-sources.md:190-192` 列"亲自打开 24 个：S1、S2、S3、S4、S6、S7、S8、S9、S10、S12、S13、S14、S16、S17、S18、S19、S20、S24、S26、S27、S28、S30、S31、S32"；"没能打开或没有打开 14 个：S21、S22、S23、S25、S29、S15、S33、S34、S35、S36、S37、S38、S5（及 S21 等）"；`review-analysis-R2-sources.md:123` 转述"24 个出处全部存在、23 个支持、14 个没有打开"并判"相符"。D 报告共列 S1-S38（`:368-405`）。**已确认报告计数与来源表存在；"每个来源支持/不支持"的具体判定沿用 R1/R2 报告，本次未重新打开外网逐页核对。**

### 2.6 没有找到出处的数字（F1）

K2 设计文件表的 33 个已逐行数过：`.governance/materials/AUDIT-175/fix-design/design-v4a-k2.md:491-529` 的 4.1 节表有 **32 个编号行**（`| 1 |` 到 `| 32 |`），标题为"完整文件表（32 个：产品/条文/镜像 23 + 测试 9）"；`design-v4e-k2.md:530-537` 将文件表扩为 **33 个**，新增第 33 行 `skills/software-project-governance/infra/tests/test_task_row_update.py`；`design-v4f-k2.md:310-313` 确认"K2 文件表仍为 33 个（v4a 4.1 的 32 行 + 第 33 行 test_task_row_update.py）"，合计"产品/条文/镜像 23 + 测试 10 = 33"。**结论：数字属实，来源为 K2 设计增量页自身的文件表，非分析估数。**

### 2.7 换路径登记通道（G1-G5）

**G1 宿主命令白名单。** 本次 `C:\Users\peter\.dsh` 与 `D:\app\dsh` 可读（配置文件枚举，未读凭据原件）。`.dsh` 顶层有 `settings.yaml.bak-*` 与 `settings.yaml.imported`（无当前 `settings.yaml`）；对备份与 profiles 顶层 yml 检索 `sandbox/workspace-write/approval/permission/allowlist/whitelist/command_allow/auto_approve` 无命中；`D:\app\dsh\resources\app.asar`（约 237MB）字节扫描字符串计数：`commandAllowlist` 0、`allowedCommands` 0、`allowlist` 202（多为遮蔽/守卫/客户端字符串）、`sandbox_permissions` 203、`workspace-write` 519、`whitelist` 23、`approvalPolicy` 43、`permissionMode` 87、`sandboxMode` 209、`permissionPresets` 136；未发现独立"命令白名单"配置键。**结论：可读配置与打包字符串中没有命令白名单证据；app.asar 未完全解码，不能证明宿主所有代码绝对不存在白名单。**

**G2 DSH 写工具与目标工件。** `app.asar` 内 `@deepseek-ai/dsh-fs-sandbox` 描述（偏移约 20931053/20931128）："fences write/edit by the per-call sandbox mode (read-only denies mutation, workspace-write contains it to the workspace + temp roots) while reads pass through"；`FS_SANDBOX_DENIED` 字符串存在。按该语义，workspace-write 下写 `.governance/goal-bridge/<id>.json` 位于工作区内可能不需要批准，但**直写绕过 `goal_bridge.record_path_switch` 的校验与状态迁移（`goal_bridge.py:6646+`、`_record_line_path_switch_locked` :7014-7201），不是常规通道**；`adapters/dsh/README.md:119` 明确会话内 `goal-bridge --action path-switch` 在受限沙箱需用户当场批准，未批准时被拒，只能会话外命令或提权；`FIX-688/isolated-run-qa-v4-r2-scenarios.md:401-411` 记录 `[sandbox: file access denied under workspace-write mode]` 与升级提示；0.103.5 计划 A6 由 FIX-736 实测免批准通道或白名单授权流程。**未做宿主内实际写目标的受控实验，属部分核实。**

**G3 隔离实跑原样命令行。** `materials/FIX-688/isolated-run-qa-v4-r2-scenarios.md:52-56` 记录：
```
python -B run_all_v4.py \
  --plugin C:\Users\peter\AppData\Local\Temp\spg-1034-coord\fix688-snapshot-7567c759 \
  --root   C:\Users\peter\AppData\Local\Temp\fix688-qa-v4\red-run-N \
  --scenario r2 --qa-identity devops-v4-red-runN
```
驱动路径 :8-9 为 `C:\Users\peter\AppData\Local\Temp\spg-1034-coord\dsh-run-v4\run_all_v4.py`，sha256 `8c429d18e8df73f731a62ab61ace6fc7722eadf99ba5e726d9b44c04f54b4074`（81576 字节）；后续修订驱动哈希在 :256/:385 另有记录。**命令与哈希有原始回执，已核实；但本次检查临时驱动目录与快照目录均不存在，无法复跑。**

**G4 "带备注通过"的真实字面值。** `.governance/flow-unit-runtime.json` 递归统计 `gate_history`：共 490 条，`APPROVED` 213、`APPROVED_WITH_NOTES` 137、`NEEDS_CHANGE` 134、`BLOCKED` 6。当前 `goal_bridge.py:1744` 的 `accepted_results = ("APPROVED", "APPROVED_WITH_NOTES")`；`loop_gate_processor.py:136` 也把 `APPROVED_WITH_NOTES` 及变体映射到通过。**v4 说"目标桥只认 `APPROVED`"在当前分支已过时；真实数据里字面值为 `APPROVED_WITH_NOTES`（137 条），且桥已接受。**

**G5 目标桥当前宿主是否启用。** `goal_bridge.py:133` `DISABLE_ENV_VAR = "GOVERNANCE_GOAL_BRIDGE"`，:314-322 `bridge_disabled()` 读取 `GOVERNANCE_GOAL_BRIDGE` 与 `GOVERNANCE_GOAL_BRIDGE_DISABLED`；本次 shell 环境这两个变量均为 `None`（未设置）→ 默认启用。`.governance/goal-bridge/` 现有 5 个工件：`01a23a0b-b2d0-7d50-b1db-626b3da1a5cf.json`、`REL-111.json`、`goal-d8e259e6-964b-4105-abdb-624a91c1e000.json`、`thin-core-20261119.json`、`thin-open-history-20261118.json`；`REL-111.json` 状态 `RUNNING`、revision 0。**当前 shell 读数确认未禁用且有工件；其他进程/守护环境是否设置禁用变量未核。**

### 2.8 版本范围（H1-H3）

**H1 0.107.0 至 0.109.0+ 切片。** `docs/release/roadmap-post-0.103.3.md` 当前 317 行：§4（:145-158）以表列 0.107.0 的 8 个切片（S12a/S12b/S12c/S15/S15b/S28/S32/§10-24），含规模、依赖、核心交付；§5（:160-178）按 EV1-1 至 EV8(c) 等分组列 0.108.0 条目；§6（:180-196）按 EV2-EV10、§10-36/38/39/44 分组列 0.109.0+，并写"0.108.0 收尾后按粒度拆为 1-2 个 minor 版本实施"。**已补到路线图条目级，但 0.108/0.109+ 仍是分组级、没有逐项验收读数；原"详细切片原稿未逐条展开"的缺口只部分关闭。**

**H2 主仓库与候选路线图行数。** v4 的 `version-scope-inventory.md:30/:318` 记主仓库 250 行、候选工作树 `D:/AI/agent/claude/coding/spg-zcode-v0.103.4-release` 301 行；该候选工作树目录当前不存在；当前工作树 `docs/release/roadmap-post-0.103.3.md` 为 **317 行**（2026-12-29 DOC-032 `4d79aefa` 增加 0.103.5 规划段），`git show b50c2897:docs/release/roadmap-post-0.103.3.md` 为 289 行。**原 250/301 两个数字当前无法复现；当前只有本工作树 317 行版本，作为现状记录，原差异原因未能核实。**

**H3 检查 30c 去向。** `DEC-582`（`decision-log.md:116`）第 (2) 项只写"检查 30c 移出本版"（0.103.4），理由是该版不改检查 21；`version-plan-0.103.4.md:16/:72` 与 `release-checklist-0.103.4.md:84` 复述"移出本版/`files_unmatched` 面移出本版"；`docs/release/roadmap-post-0.103.3.md` 与 `version-plan-0.103.5.md` 检索不到 30c 的后续承载版本；当前代码仍保留 `registry.py:505` 的 30c 注册、`review_domain.py:5674` `check_review_machine_provenance` 与 `health_review_sections.py:335` section 30c；redo-gates 设计把它列为 B 类（版本范围相关）而不是删除。**结论：移出 0.103.4 的事实已核实；移出后的版本去向仍未查明，没有后续计划把它明确安排到某版。**

### 2.9 协调者做法（I）

v4 第 11 节第 352 行已明确列出"当日三次发问、候选冻结规则、归档逐批授权的措辞、把 DEC-541 的内容登记在用户名下"，并写到"已如实列入 RC1、RC6、第 7 类与 F 路读数，不另设豁免"。已核对对应正文：RC1 在 `analysis-whole-workflow.v4.md:69`（写明 DEC-541 的"用户（Q-0015、Q-0017）"与协调者写入的升级条款、FIX-657 与 12-18 生效日）；RC6 在 :79（DEC-595 候选冻结规则、DEC-602 将 K2 移出 0.103.4、Q-0056 用户选择"等它通过再发布"）；第 7 类在 :101（归档逐批授权"逐批"出自协调者、DEC-557 正文）；F 路出处核在 :112 与 :132（DEC-635 正文"再次升级请用户裁决"）；`DEC-541` 主账行（`decision-log.md:83`）的决策人栏确为"用户（Q-0015、Q-0017）"。**结论：已列入、可复核，未见豁免。**

### 2.10 §7.5 设计阶段三项事实（J）

1. **必须改写的用例清单。** `.governance/materials/FIX-707/design/redo-k2.md:239-285` 给出改写/删除/新增清单与数字："改写 33、删除 37、新增 22"；B2 路按函数名可确定的约 40 个中，改写 6 个、删除 33 个（:285），并注明依据 DEC-592 第 (1) 条与 P11。已覆盖设计层面的处置清单；未逐项核对当前所有测试函数体（本次只跑了 `test_verify_workflow.py`）。
2. **循环层与沙箱具体改法。** `redo-k2.md:79-86` 2.3 节说明循环层熔断事件后由协调者同轮登记路径并执行 `loop resume`、不生成 BLOCKED/F-02、不复位审查段计数；`:289` 给出隔离受限沙箱环境，`:342` 给出验收读数；`adapters/dsh/README.md:119` 与 `version-plan-0.103.5.md:29` A6 说明沙箱白名单通道仍由 FIX-736 承接，尚未在 0.103.4 完成。**设计改法有记录；受限沙箱通道是未完成项，已在 0.103.5 计划登记。**
3. **读叶时未读完的几处。** `redo-gates.md:266-269` 仍列"28w 的 K-7 准则体未读""检查 14 `_decision_table_issues` 与严重度赋值未读""检查 4/5 证据解析器未读"；本报告 2.2 已实际读到 K7/K14、检查 14 决策表与严重度、28j/28l 等，但设计稿自身仍保留这些"实现前补齐"记录。**结论：设计阶段已给出主要改法与测试清单，但"未读项全部关闭"未在设计稿中完成；本补核对其中多数补读了，未逐行覆盖的仍在第 5 节登记。**

## 3. 实测命令与结果

1. **治理 bootstrap**（会话首动作，已有记录）：`python .../infra/verify_workflow.py governance-bootstrap --format json` → `resolved_root_ok: true`，active_version 0.103.4，snapshot_fresh true，359 units，state ready。
2. **单测**：`python -m unittest skills/software-project-governance/infra/tests/test_verify_workflow.py` → `Ran 1181 tests in 823.531s`，`OK`，exit 0。
3. **发布门当前读数**：`python skills/software-project-governance/infra/verify_workflow.py check-release --version 0.103.5 --skip-execution-gates --json` → exit 1，`pass: false`，34 issues，report_only 1（archive_integrity）。
   面结果（当前 HEAD 6983475d，其他任务并行改动存在）：

   | 面 | pass | issues | 备注 |
   |---|---|---:|---|
   | version_consistency | true | 0 | |
   | governance_pack_status | true | 0 | |
   | provenance_release_gate | false | 28 | 当前因其他 0.103.5 任务（FIX-735 等）的 user-named 未闭合问题 |
   | sd_integrity | true | 0 | |
   | agent_adapters | true | 0 | |
   | projection_sync | false | 1 | `project/e2e-test-project/.../hooks/commit-msg` 漂移 |
   | cross_references | true | 0 | |
   | archive_integrity | false | 1 | report_only（Archive trigger gap 29 行） |
   | release_docs | false | 3 | 0.103.5 release-checklist/feature-flags/rollback-plan 尚未生成 |
   | release_lineage | true | 0 | |
   | release_loop | false | 1 | 尚未绑定 0.103.5 的 G9 单元 |
   | delivery_acceptance | false | 1 | 当前契约 release_version 仍为 0.103.4 |
   | one_dot_zero_blockers | true | 0 | |
   | execution_gates | true | 0 | 本次 `--skip-execution-gates`，已跳过 |
   | dsh_upgrade_regression | true | 0 | |
   | changelog | true | 0 | |
   | governance_exceptions | true | 0 | 只写 details，不进 issues |
   | decision_projection | true | 0 | `not_applicable` |

   这些失败项集中在其他并行任务/待发布资料上；本任务未修改产品代码，不能把这些面结果归因为 FIX-739 造成。
4. **交叉引用检查**：`python skills/software-project-governance/infra/verify_workflow.py check-cross-references --fail-on-issues --format json` → exit 0；Files scanned: 82，References extracted: 459；`[PASS] No dangling references`、`No deprecated paths`、`No circular references`、`Citation/note quote sync clean`、`Exploration-channel evidence forms clean`。

## 4. 未能核实或只能部分核实的项（原因汇总）

| 编号 | 项 | 状态 | 原因 |
|---|---|---|---|
| B20/B22 | 只做站点枚举的模块与 1600 行站点全量初判 | 部分 | 已定点读关键拒绝/锁/停顿路径并重枚举；未逐行分诊全部行，行数比 v4 增加 |
| B16 | 单测全量用例体与全量运行 | 部分 | 只运行 `test_verify_workflow.py` 1181 项（通过）；其余套件未全量跑，非本任务代码改动验证重点 |
| C1 | 归档决定精确分布 | 部分 | 485/481 与形状已核实；20 行旧格式含未转义竖线，按列提取不可靠，不改写历史行 |
| C2 | "每个工作单元最多打断一次"决定原件 | 未能 | 归档/主账无引入该规则的决定行，只能追到 FIX-093 提交与 DEC-437 等引用 |
| C3 | 提问单数字/八形状的单独用户裁决 | 部分 | 设计稿署名 Architect、日期与依据可核；无单独用户裁决行；F-02 已删除 |
| C4 | 交付物审查最早决定原件 | 部分 | 最早提交 FIX-017/018 已核实；决定记录原件未找到 |
| D1 | 更早到限逐次清单 | 未能 | 无逐版本 check 30 输出归档，只有零散决定事件 |
| D2 | FIX-689 精确耽误时长 | 部分 | 无首次被拦时间；提交/材料仅能给可观察窗口约 12h54m |
| D3 | 每次提问分项耗时 | 未能 | `pending-questions.json` 无措辞复核/机检/登记分项时间字段 |
| D4 | 用户实际看到弹框时刻 | 未能 | 账本无宿主显示时间字段，只有登记与末次发出 |
| D5 | 锁过期/预算暂停完整次数 | 未能 | 无结构化事件表；关键词计数只是下界且重叠 |
| D6 | FIX-657 与更早 V3 的因果份额 | 部分 | 两者均为必要条件；记录未量化比例 |
| E1 | 10 项研究缺口 | 报告已核，未能新增外部核实 | 本次限定仓库事实；无法证明外部不存在，也未重新联网检索 |
| G1 | 宿主命令白名单不存在 | 部分 | 可读配置与 asar 字符串无白名单键；编译宿主未完全解码 |
| G2 | DSH 写工具改目标工件 | 部分 | 宿主包字符串/README 支持推断；未做真实受限沙箱写工件受控实验 |
| G3 | 隔离实跑复跑 | 部分 | 原样命令/哈希见回执；临时驱动与快照目录已不存在 |
| G5 | 目标桥其他进程启用状态 | 部分 | 只验证当前 shell 环境变量与桥工件；未核其他进程环境 |
| H1 | 0.108/0.109+ 逐项验收读数 | 部分 | 路线图只有分组条目，未展开逐项验收读数 |
| H2 | 路线图 250/301 差异 | 未能复现 | 候选工作树已不在；当前 317 行，b50c2897 对象 289 行 |
| H3 | 30c 移出后的去向 | 部分 | DEC-582 只写移出本版；后续计划未列；代码仍保留 |
| B22 | 站点全量逐行初判 | 部分 | 见上 |
| J | 设计稿未读项全关闭 | 部分 | redo-gates 仍列 K-7/14 严重度/4-5 解析器待读；本次补读多数但未逐行读全部 |

## 5. 结论与未改动声明

1. 第 11 节列出的缺口已逐项给出处置：文档条文、检查与代码叶、出处、读数、调研、数字、换路径通道、版本范围、协调者做法均有当前文件/行号、命令读数或明确的"未能核实 + 原因"。没有排除项（P12）。
2. 当前没有证据表明需要修改产品代码或改文档指针来纠正 FIX-707 分析的事实错误；本任务未作产品代码、文档（除本报告）或 `.governance` 台账修改。
3. 关键过时项（相对 v4）：`review_fuse.py` 已按 FIX-690 重做（415 行，V3/V3E 退役）；`goal_bridge.py` 已接受 `APPROVED_WITH_NOTES`；提问形状从 8 减为 7（F-02 删除）；`test_verify_workflow.py` 为 1181 项；当前路线图为 317 行；当前发布门读数受其他并行任务影响，不能直接拿来判 FIX-739 是否满足 0.103.5 发布条件。
4. 本报告是补核记录，不是独立审查结论；后续若需要以该记录作为发布/归档依据，仍按项目正常独立复核流程执行。
