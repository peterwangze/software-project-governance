# 工作流工具目录

本文件是工作流第三层"基础工具/脚本层"的统一索引。所有工具独立于阶段，可被多个子工作流共用，也可被用户直接调用。

## 工具总览

| 工具 ID | 名称 | 类型 | 位置 | 触发场景 | 所属子工作流 | 可独立使用 |
|---------|------|------|------|---------|------------|----------|
| TOOL-001 | 需求澄清 checklist | checklist | `skills/requirement-clarification/SKILL.md` | 需求模糊需要结构化澄清时 | 立项（initiation） | 是 |
| TOOL-002 | 技术评审 checklist | checklist | `skills/tech-review/SKILL.md` | 架构/技术方案需要评审时 | 架构设计（architecture） | 是 |
| TOOL-003 | Code Review 规范 | standard | `skills/code-review/SKILL.md` | 代码变更需要审查时 | 开发（development） | 是 |
| TOOL-004 | 发布 checklist | checklist | `skills/release-checklist/SKILL.md` | 版本发布前做最终检查时 | 版本发布（release） | 是 |
| TOOL-005 | 回顾会议模板 | template | `skills/retro-meeting/SKILL.md` | 阶段结束或项目复盘时 | 维护（maintenance） | 是 |
| TOOL-006 | 校验脚本 | script | `infra/verify_workflow.py` | 验证工作流资产完整性时 | 全部阶段 | 是 |
| TOOL-007 | governance-update 命令 | command | `commands/governance-update.md` | 更新 平台原生入口文件 bootstrap 到最新版本（不触碰 .governance/） | 维护（maintenance） | 是 |
| TOOL-008 | 发布就绪检查 | script | `infra/verify_workflow.py check-release` | 版本发布前聚合门禁检查时 | 发布（release） | 是 |
| TOOL-009 | 主流 agent adapter 检查 | script | `infra/verify_workflow.py check-agent-adapters [--runtime]` | 验证 Claude/Codex/Gemini/opencode adapter 状态与 runtime probe 时 | 架构/发布/维护 | 是 |
| TOOL-010 | 治理归档工具 | script | `infra/archive.py` | 治理数据膨胀、版本发布后持续归档、归档迁移时 | 维护/发布 | 是 |
| TOOL-011 | 清理工具 | script | `infra/cleanup.py` | 插件升级后清理过期文件，或做 cleanup dry-run 时 | 维护 | 是 |
| TOOL-012 | Git hooks 防护网 | hook | `infra/hooks/` | commit 前后执行治理门禁、证据检查、锁清理时 | 全部阶段 | 否（由 Git 自动触发） |
| TOOL-013 | 交叉引用检查 | script | `infra/verify_workflow.py check-cross-references` | 路径迁移、文档/skill/agent 引用变更后 | 架构/维护 | 是 |
| TOOL-014 | 真实 agent runtime E2E harness | script | `infra/verify_workflow.py agent-runtime-e2e` | Claude/Codex/Gemini/opencode 真实运行环境入口验证时 | 测试/发布/维护 | 是 |
| TOOL-015 | AI execution packet 生成与检查 | script | `infra/verify_workflow.py execution-packet` + `check-governance` Check 18c | 按接收方需要生成目标单元的执行包并验证已声明的交接 | 全部阶段 | 是 |
| TOOL-016 | Projection sync guard | script | `infra/verify_workflow.py check-projection-sync` + `check-governance` Check 28b | workflow source、target fixture、native entry、plugin manifest 变更后 | 测试/发布/维护 | 是 |
| TOOL-017 | Hot fact-source consistency guard | script | `infra/verify_workflow.py check-hot-fact-source` + `check-governance` Check 28c | plan-tracker 热区项目配置、总览、活跃事项、路线图、依赖链和需求矩阵变更后 | 发布/维护 | 是 |
| TOOL-018 | Product Success Contract guard | script | `infra/verify_workflow.py check-product-success-contracts` + `check-governance` Check 18d | 对接收方要求的交接检查产品成功契约 | 开发/测试/发布/维护 | 是 |
| TOOL-019 | Executable Acceptance Contract guard | script | `infra/verify_workflow.py check-acceptance-contracts` + `check-governance` Check 18e | 对接收方要求的交接检查可运行验收契约 | 开发/测试/发布/维护 | 是 |
| TOOL-020 | Quality Budget Gate | script | `infra/verify_workflow.py check-quality-budget` + `check-governance` Check 18f | 检查已声明的质量阈值及验证证据 | 开发/测试/CI/CD/发布/维护 | 是 |
| TOOL-021 | Vertical Slice Delivery Packet guard | script | `infra/verify_workflow.py check-vertical-slices` + `check-governance` Check 18g | 对接收方要求的交接检查用户可见切片、demo、scope guard 和 rollback | 开发/测试/发布/维护 | 是 |
| TOOL-022 | Weak-LLM Deterministic Scaffold generator/check | script + template | `infra/verify_workflow.py generate-deterministic-scaffold` + `check-deterministic-scaffolds` + `check-governance` Check 18h | 弱 LLM 或新项目启动时生成 PRD-lite、验收、质量预算、垂直切片和 demo checklist 脚手架 | 立项/开发/测试/发布/维护 | 是 |
| TOOL-023 | User Interruption Policy v2 guard | script + template | `infra/verify_workflow.py check-interruption-policy` + `check-governance` Check 18i | 对接收方要求的交接检查 critical-only 打断边界、assumption record 和打断预算 | 立项/开发/测试/发布/维护 | 是 |
| TOOL-024 | Runtime Readiness Matrix guard | script + doc | `infra/verify_workflow.py check-runtime-readiness-matrix` + `check-governance` Check 28d | adapter runtime facts、公开 readiness matrix 或 release gate 变更后 | 测试/发布/维护 | 是 |
| TOOL-025 | First-Session Measurement guard | script + doc | `infra/verify_workflow.py check-first-session-measurement` + `check-governance` Check 28e | local demo / external pilot 证据或 release note boundary 变更后 | 测试/发布/维护 | 是 |
| TOOL-026 | Governance Pack Registry guard | script + registry | `infra/verify_workflow.py check-governance-packs` + `check-governance` Check 28f | composable governance pack registry、pack 文件/检查归属或 no-overclaim boundary 变更后 | 架构/测试/发布/维护 | 是 |
| TOOL-027 | Governance Context Discovery | script + command contract | `infra/verify_workflow.py governance-context` + `check-governance` Check 28g | `/governance`/status 恢复已有项目、跨会话继续工作或 context-aware resume 验收时 | 立项/测试/发布/运营/维护 | 是 |
| TOOL-028 | README Pack Guidance guard | script + README contract | `infra/verify_workflow.py check-readme-pack-guidance` + `check-governance` Check 28h | README first-run pack guidance、pack registry 或 no-overclaim boundary 变更后 | 立项/测试/发布/维护 | 是 |
| TOOL-029 | Manifest Product Artifact guard | manifest + cleanup integration | `core/manifest.json` + `infra/cleanup.py` + `infra/verify_workflow.py check-manifest-consistency` | canonical product artifact、cleanup scope 或 pack registry shipping boundary 变更后 | 测试/发布/维护 | 是 |
| TOOL-030 | Governance Pack Status Boundary guard | script + command contract + release detail | `infra/verify_workflow.py check-governance-pack-status` + `check-governance` Check 28i + `check-release` governance pack status detail | `/governance`/status Delivery Trust Snapshot pack summary、default/enabled pack wording 或 release pack no-overclaim boundary 变更后 | 测试/发布/维护 | 是 |
| TOOL-031 | Capability Context Selection Trace | script + command contract | `infra/verify_workflow.py capability-context` + `check-governance` Check 28j | 0.45.0 capability context/selection trace、受限环境能力选择诊断或 release gate 前 | 调研/架构/开发/测试/发布/维护 | 是 |
| TOOL-032 | Capability Registry guard | script + registry | `infra/verify_workflow.py check-capability-registry` + `check-governance` Check 28k | external capability registry、plugin/skill/tool/MCP/browser/sub-agent/script/fallback catalog 或 no-overclaim boundary 变更后 | 调研/架构/测试/发布/维护 | 是 |
| TOOL-033 | Host Capability Context benchmark | script + benchmark/diagnostic | `infra/verify_workflow.py check-host-capability-context` + `check-governance` Check 28l | FIX-117 restricted-environment fixtures、no network/no plugin install/no MCP/no browser/no sub-agent/local skill only、simulated Codex CLI blocked/Gemini auth blocked 诊断或 release gate 前 | 调研/架构/测试/发布/维护 | 是 |
| TOOL-035 | Mainstream Agent Loading guard | script + README/adapter docs contract | `infra/verify_workflow.py check-mainstream-agent-loading` + `check-governance` Check 28n | 0.47.0 README mainstream loading matrix、Tier 1 adapter loading guide、Tier 2 compatibility/research rows 或 no-overclaim boundary 变更后 | 调研/测试/发布/维护 | 是 |
| TOOL-036 | External Project Validation harness | script + temporary workspace | `infra/verify_workflow.py external-project-validation --target <path> --fail-on-issues` | 1.0.0 前外部项目验证、VAL-001 复跑、真实外部 target 的完整 workflow surface 验证 | 测试/发布/维护 | 是 |
| TOOL-037 | Dynamic Lifecycle Registry guard | script + registry | `infra/verify_workflow.py check-lifecycle-registry` + `core/lifecycle-registry.json` | 0.51.0 lifecycle registry、classic-phase-gate 兼容 preset、flow unit schema 或 schema-only/no-overclaim 边界变更后 | 架构/测试/发布/维护 | 是 |
| TOOL-038 | 工作单元状态检查 | CLI | `check-flow-unit-runtime [--fixture <path>]` | 核对宿主当前单元、适用门禁或其证据 | 架构/测试/维护 | 是 |
| TOOL-039 | Project-Type Gate Presets guard | script + registry presets | `infra/verify_workflow.py check-lifecycle-registry --fail-on-issues` + `core/lifecycle-registry.json` `project_type_gate_presets` | 0.53.0 project type gate presets、profile/project-type 正交边界、默认 packs、质量预算、验收模板、release checks、gate policy 或 gate standards 变更后 | 架构/测试/发布/维护 | 是 |
| TOOL-040 | Gate Execution Registry guard | script + registry execution metadata | `infra/verify_workflow.py check-lifecycle-registry --fail-on-issues` + `infra/verify_workflow.py gate-check <G1-G11>` + `core/lifecycle-registry.json` `gate_execution_registry` | 0.54.0 classic G1-G11 registry execution、gate checks、evidence query、automation metadata、human-confirmation policy、severity 或 project-type overrides 变更后 | 架构/测试/发布/维护 | 是 |
| TOOL-043 | ArchGuard Architecture Health | CLI check (advisory) | `infra/verify_workflow.py check-architecture-health` + `core/architecture-health.json` | 0.58.0 模块/函数/模块常量大小阈值 + 重复常量检测（3 级 PASS/WARN/ERROR，advisory 不阻断 release） | 架构/维护 | 是 |
| TOOL-044 | ArchGuard Duplicate Code | CLI check (advisory) | `infra/verify_workflow.py check-duplicate-code` | 0.58.0 source/projection 语义重复检测（normalize 换行符 + 忽略空白，避免 CRLF/LF 误判） | 架构/维护 | 是 |
| TOOL-045 | ArchGuard Technical Debt | CLI check (advisory) | `infra/verify_workflow.py check-technical-debt` + `core/technical-debt-ledger.md` | 0.58.0 根目录游离脚本/历史 release 文档/hooks 内容漂移/技术债登记交叉验证 | 维护 | 是 |
| TOOL-046 | ArchGuard Complexity | CLI check (advisory) | `infra/verify_workflow.py check-complexity` | 0.58.0 圈复杂度（line-based proxy，AST 留 0.59.0+），advisory | 架构/维护 | 是 |
| TOOL-047 | Declarative Release Ledger | schema + CLI | `core/releases/` + `infra/verify_workflow.py release-ledger` | 候选/发布 commit、tag、remote、historical trust 与 artifact ledger 验证 | 发布/维护 | 是 |
| TOOL-048 | Artifact Projection Generator | registry + CLI | `core/version-projections.json` + `infra/verify_workflow.py release-projection [--write]` | SKILL frontmatter 版本投影检查与原子写入 | 发布/维护 | 是 |
| TOOL-049 | Optional Quality Tool Probe | CLI probe | `infra/verify_workflow.py quality-tools` | Ruff/mypy 可用性与版本探测，结构化 PASS/NOT_RUN/FAIL | 开发/测试/发布/维护 | 是 |
| TOOL-052 | DSH Preset Schema Compat Guard | CLI check（可独立运行） | `infra/dsh_compat.py` + `infra/verify_workflow.py check-dsh-preset-compat`（`check-governance` Check 28v） | 用**解析态** dsh 插件集的 loader YAML 方言 + loader `evaluate` + cordis `resolveConfig` 逐行校验每个 preset 组合（含 `group` 递归、`disabled` 祖先继承语义），行级报告 row id + 模块名 + schema 原文消息；无 node / 无可解析插件集 → NOT_RUN（可选工具政策，不计 issues） | 开发/测试/发布/维护 | 是 |
| TOOL-053 | 治理成本埋点报告 | CLI report（只读扫描） | `infra/governance_cost.py` + `infra/verify_workflow.py governance-cost-report --sessions-root <dir> [--workspace <str>] --format json\|text` | 0.84.0 治理成本可观测（FEAT-032/AUDIT-154 切片 A-1）：解析 DSH 会话轨迹（session.v3.jsonl.zstd），机读输出每轮 TTFA（用户消息→首次 ask_user_question）、进入实质工作时间（首次 ask→首个非治理工具调用或轮结束）、token 分项（in/cache/out 累计请求量）、工具时长分布、LLM vs 工具时间占比；`--sessions-root` 缺省取 `DSH_SESSIONS_ROOT` 环境变量，两者皆缺 → fail-closed（exit 2）；zstandard 缺失 → 清晰报错不静默降级；对用户会话目录仅只读 | 架构/开发/测试/维护 | 是 |
| TOOL-054 | 只读 bootstrap 聚合命令 | CLI aggregate（只读） | `infra/bootstrap_aggregate.py` + `infra/verify_workflow.py governance-bootstrap [--budget-ms N] [--format json\|text] [--profile lite\|standard\|strict]` | 0.84.0 bootstrap 聚合快路径（FEAT-033/AUDIT-154 切片 A-2）；0.104.0 D3（FEAT-146）升 `governance-bootstrap/4`（只增不改）：新增 `governance`（缺失治理目录的结构化提示与 remedy）、`index`（只读 `status_index` 状态，不建库/不刷新、不含路径）、`active_index`（活跃单元紧凑索引，会话→待裁决→优先级排序；超 8 KB 先压待裁决行为 id+标题并标 `compact`/`compressed`，再截断并披露 `truncated`/`total`/`omitted`/`omitted_pending_verdict`/`omitted_session_count`/`read_entry`/`progress_entry`）；`loops` 及旧字段不变；单次输出 resolve envelope + 状态投影 + 候选（空推荐带结构化空原因）+ migration 标志 + health（v1 恒 `deferred`）+ next_actions；`--budget-ms`（默认 3000）超时 fail-safe 返回已完成部分 + `deferred`；零 .governance 写入、零 git 写入、零子进程；JSON 紧凑输出 payload ≤8,190 B（CRLF 原始 stdout ≤8,192 B），text ≤40 行；可选 `loop status --brief`（文本/紧凑 JSON 均 ≤2,500 B，默认输出不变） | 立项/架构/开发/测试/发布/运营/维护 | 是 |
| TOOL-055 | 注入面体积预算门禁 | CLI check（可独立运行） | `infra/verify_workflow.py check-injection-budget [--budget-tokens N] [--profile lightweight\|standard\|strict] [--format text\|json]`（`check-governance` Check 33 内联同报；同块的 `check-injection-contract` 自 FEAT-151 起合并报出规则卡片投影一致性——生成器 `infra/sync_rule_projection.py`，卡片与清单在 `core/rules/`） | 0.84.0 治理自身资源预算门禁（FEAT-039/AUDIT-154 切片 A-8）：对**实际加载集合**（多文件求和，非单文件——拆分文件不能绕过预算）定价并裁决；分项输出每面 bytes/chars/CJK/token（预算价 + DSH host 价）；口径 = CJK 1 tok/char、ASCII ceil(chars/4)、其他 ceil(chars*2/5)，**不引外部 tokenizer 依赖**（假设在 `--format json` 的 `tokenizer` 字段与 help 中文档化）；resident 层（persona + 所选 profile 入口模板 + 双入口薄指针 + agent-instructions）默认预算 6200 tok（**hard 硬门**，FEAT-050/DEC-211③ 翻 hard；arch 目标 4K），超限即显式 issue + FAIL（EVD-1104 瘦身后三 profile 4,216/5,694/5,966 全达标，当前树零超预算；未来增长 fail-closed）；skill 层独立预算 **16,000 tok**（FEAT-052：实测基线 14,456——FEAT-041 progressive disclosure 明细迁移的设计性增长；姿态保持 report-only 数据字段化——不翻硬门，翻硬为 0.86.0+ 候选经 FEAT-047 BaselineMetadata 承载）；command 层按需加载单独计量（report-only，实测 3,466 tok 远低于 resident 线，无独立数值需求）；任一 canonical 源解析失败 → 显式 issue + fail-closed；tool-return 面登记 FEAT-033 `MAX_JSON_BYTES=8192`（引用断言，不重实现） | 架构/开发/测试/发布/维护 | 是 |
| TOOL-056 | 行为灰度开关 / legacy 回退通道 | 模块 + CLI 面（只读） | `infra/behavior_profile.py` + `infra/verify_workflow.py governance-bootstrap` 的 `behavior` 面 | 0.84.0 切片 A 行为变更回退通道（FEAT-040/AUDIT-154 切片 A-9）：`GOVERNANCE_LEGACY_BEHAVIOR=1` 或 plan-tracker `behavior_profile: legacy` → 只回退性能/编排行为（快路径/首次交互前置/≤8 字段视图/Scenario 按需）；**安全语义不回退**（升级确认门/异常不隐藏/fail-closed/真实环境防护/复审必达）——边界为机检契约（`revert_contract_issues`）非注释 | 全部阶段 | 是 |
| TOOL-057 | Governance Write Guard（直写路径守卫 + 行族对账 + 违规持久状态机 + 分族 BLOCK 姿态） | CLI check（5 面） | `infra/verify_workflow.py governance-write-guard`（`check_governance_write_shapes`；状态机实体 `infra/write_guard_state.py`） | Coordinator 直写 `.governance/` 后一次性复跑：面 1 plan-tracker 任务行形状（M1 签名）/面 2 evidence-log 机器行族列数+ID（DEC-168）/面 3 agent-locks schema（Check 26）/面 4 execution-packets 结构（Check 18c）/面 5 **受管行族对账**（FEAT-057：EVD/DEC/REVIEW 行 + 任务状态列 + `*.ops.jsonl` receipt 台账的行级变更凭 `机器写入：governance-store` 标记、task_row_update `〔op-…〕` 锚、receipt `operation_id` 对账——无机器凭证 → 响亮披露 `unattributed row change — use governance_store/task_row_update`；分族 BLOCK 机制已交付未激活——FEAT-064，出厂默认全 WARN 字节恒等）。首跑建立 `.governance/.write-guard-state.json` 状态基线（amnesty——存量行不追溯，零 WARN）；状态文件为守卫自身工件非修复（治理记录零写入零改写语义不变）；对账基线仅在 CLI 路径落盘，probe 调用（contract-matrix/测试）零写入。**FEAT-060（0.88.0 B1）**：CLI 路径检测的违规额外持久化进 `.governance/.write-guard-violations.json` 违规状态机（12 规范字段 + 六规则 + 消费权台账 + ops 可恢复消费事务；消费权闭集 = guard CLI，hook 经 CLI 消费；健康宿主零足迹）。**FEAT-064（0.88.0 D1）**：分族 BLOCK 激活机制 + break-glass 恢复通道（详见工具详情 TOOL-057 节；真实翻转时点由 Coordinator 裁定） | 全部阶段（每次直写后） | 是 |
| TOOL-057a | 证据更正入口（`evidence-append --corrects`，FIX-665 / DEC-558） | CLI 选项（非新子命令） | `infra/verify_workflow.py evidence-append --corrects EVD-<编号>` + `infra/plan_impact.py` 读侧认定 | 补正主账里已有的缺字段失败行：目标须为同任务 10 列热账行、被检查 17 选中且当前 FAIL；更正行自身须 PASS/WARN；读侧显示 `[CORRECTED]` 或 `target-not-FAIL`/`target-not-judged`/`target-not-selected`/`target-ambiguous` WARN | 全部阶段（账本补正） | 是 |
| TOOL-058 | 审查到限换路径接口（goal-bridge 路径线 / evidence-append 任务线，FIX-690） | CLI 选项 + 状态读数 | `infra/verify_workflow.py goal-bridge --action record --gate <Gx>`、`goal-bridge --action path-switch`（目标线 `--line-key <task>:<gate>` / 整目标 `--goal <goal-id>`）、`evidence-append --type 换路径 --path-*`、`goal-bridge --action status` 的 `line_review.reconcile` | 审查到限（T2/T4）、循环层熔断、线停放后带新信息再登记时 | 全部阶段（审查闭环） | 是 |
| TOOL-059 | 审查快照树钉子库存与补齐（FIX-715） | CLI check（只读库存 + 保护引用） | `infra/verify_workflow.py review-pins --status\|--protect` + `infra/review_record.py`（`review_pin_inventory`、`protect_review_pins`、`cmd_review_pins`）+ `infra/workflow_guard_bindings.py` | 审查记录的 `snapshot_tree` 钉子核对与补齐：按 `.governance/review-*.md`（含 `.pre-*.md`）的 `snapshot_tree` 钉子核对库存，给对象在而未受保护的树建保护引用 `refs/governance/review-trees/tree-<完整树号>`；新增库存查询只在确认的完整克隆，或部分克隆且 `git --no-lazy-fetch` 能力具备（实际带开关）时执行；其余情形不发出对象查询并披露 `complete: false`，不把未查询对象伪计为缺失 | 开发/测试/维护 | 是 |
| TOOL-060 | 只读进度面（governance-progress，FEAT-147） | CLI report（只读） | `infra/governance_progress.py` + `infra/verify_workflow.py governance-progress [--unit <id>] [--format json\|text] [--budget-ms N]` | 0.104.0 D4 只读进度面：一屏呈现目标（goal：当前/活跃单元 root contract goal/acceptance 与项目目标）、完成（completed：单元/任务计数 + 少量近期示例）、在途（in_progress：活跃单元含状态/阶段/Gate/阻塞/指针，按「本会话单元、待裁决、其余按优先级」排序）、待决（pending：待裁决/待回答问题/阻塞/待审查项）、下一步（next：当前单元 next_action 或下一可执行动作）；活跃单元 = flow-unit-runtime 当前门状态未到终态（passed/completed/closed/done/withdrawn 为终态）+ plan-tracker 未开始/进行中/待审查/开发中/triaged 任务所属单元 + 本会话绑定单元；零 .governance 写入、零 git 写入、零子进程、零库重建/刷新；数据只取源投影，索引只读状态报告（`mode=read_only_status`、`data_source=source_projection`、`index_used_for_data=false`，无索引仍可用并报告 missing/fresh/stale/corrupt/busy/pending_rebuild 等且不泄漏绝对路径）；治理目录缺失返回结构化 `governance_missing` 与处置提示；JSON 原始 stdout ≤8,192 B（payload ≤8,190 B，预留 LF 1 B / Windows CRLF 2 B 换行），超预算先压缩待决行/待裁决行、再截断（多会话绑定单元也先压 id+标题+session 标记，仍超按预算截多余会话单元并至少保留最早/选中会话单元，披露 `truncated/total/omitted`、`omitted_pending_verdict`/`omitted_session_count`，含 `unit_not_found` 等所有返回路径最终回落最小载荷）；text ≤40 行；`--budget-ms`（默认 3000）阶段间协作式检查 + 已完成部分 fail-safe（`deferred`），单个慢阶段不可中断为残余风险 | 全部阶段 | 是 |
| TOOL-061 | 索引检索入口（governance-search，FEAT-145） | CLI report（默认只读；`--refresh` 显式写） | `infra/governance_search.py` + `infra/verify_workflow.py governance-search <query> [--limit N] [--format json\|text] [--governance-dir DIR] [--index PATH] [--budget-ms N] [--refresh]` | 0.104.0 D2 检索入口：默认只读调用 D1 `query_index`（缺失/陈旧/损坏/忙/待重建/能力或 WAL 不符走源解析回退并在 `index` 披露 status/mode/fallback_reason/degraded）；关系追溯 `trace`（`mode=relations`、`seed`、有序 `path` 命中行；fresh 索引走 D1 schema SQL，陈旧等走 `parse_corpus` + `extract_relations`；q7 口径 `EVD-2254 → DEC-396`）；补充排序在包装层对全部 `records`（含 `kind='ref'` 归档正文行）做 IDF 词项重叠评分并把命中的 ref 行归一到规范记录行（`kind!='ref'`，优先 `title`），与 D1 结果按 RRF（k=60）融合；JSON schema `governance-search/1`，命中行字段 `id/kind/family/task/date/path/line/row_sha256/brief/drift`；`governance_missing` 结构化状态 + 处置提示退出 0；空查询退出 2；宿主根不可用/顶层 I/O 失败退出 1；JSON 原始 stdout ≤4,096 B（payload ≤4,094 B，预留 CRLF 2 B）与 text ≤4,096 B（CRLF 最坏计法），所有返回路径统一预算（截 query → 去可选字段 → 从尾部弹 hits 保首位 → 压缩字段 → 截 `trace.path` 保 seed → 最小载荷）；`index.status` 额外使用文档化补充词汇 `not_queried`（`invalid_query`/`host_root_unavailable` 未查索引时）；ASCII 子串匹配边界（如 `v1` 可能命中 `v10`）由 IDF 缓解但保留；`--refresh` 显式写授权：D1 `refresh_index` 后查询，`index.refresh` 仅白名单字段（attempted/ok/status/reason/added/changed/removed/records/relations/seconds/journal_mode，不含绝对 `index_path`/`governance_root`），刷新失败仍回退查询 | 全部阶段 | 是 |
| TOOL-062 | 上下文负担机器信号（context-burden，FEAT-153） | CLI report（只读） | `infra/context_burden.py` + `infra/verify_workflow.py context-burden [--cost-report FILE\|--action-cost FILE\|--sessions-root DIR] [--workspace S] [--input-uncached N] [--cache-read N] [--cache-creation N] [--tool-return-bytes N] [--closed-transactions N] [--format json\|text]` | 0.105.0 D7 上下文负担信号（吸收 §10-37）：输出 `light`/`medium`/`heavy`（无可算维度时 `unknown` + `status=insufficient_input`，不编造）；输入 = D0 采集字段 `input_uncached`、`cache_read`、`cache_creation`（D0 缺失：known_calls=0，如实列入 `missing_fields` 且不进入信号）、`tool_return_bytes` + M5.8 会话自报 `closed_transactions`（设计 §7.4 已收尾事务数，非 D0 字段；显式 `--closed-transactions` 传入，缺省披露不估算）；子代理用量台账不进信号；阈值 `d7-context-burden/1` 由 D0 语料定标（token 总压 p50 3,013,150 / p90 25,319,889 → light ≤3,000,000 / medium ≤25,000,000 / heavy；工具返回字节 p50 225,243 / p95 703,539 → light ≤225,000 / medium ≤700,000 / heavy；已收尾事务 2/5 分档）；取最重维度；零写入、零子进程、stdlib-only import | 全部阶段 | 是 |
| TOOL-063 | 派发前核对（dispatch check，FEAT-153） | CLI check（只读；拒绝退出 2） | `infra/dispatch_check.py` + `infra/verify_workflow.py dispatch check --role R [--workorder-type TYPE] [--gate Gx] [--review-round N] [--review-scope full\|delta] [--agent-mode new\|continue] [--injection ITEMS] [--format json\|text]` | 0.105.0 D7 派发前核对：工单类型取 `core/dispatch-policy.json` 枚举；审查工单 MUST 带 `--gate`（尽量带 `--injection`），未带 gate 输出 `warnings`（gate-role mapping not verified）且保持 exit 0；签门角色以 `core/loop-engineering-registry.json` 的 `reviewer_gates` 为唯一权威（不手抄），G2 派 Design Reviewer 等误派 exit 2 + `expected_roles` + 修正建议；复审 round≥2 默认 `delta`、round 0/1 `full`、显式覆盖；复审必须新开代理（`--agent-mode continue` 拒绝）；最小注入面词表校验（`inline_material`/`full_ledger`/`whole_document`/`full_context`/`full_report` 拒绝）；成功输出 E8 `registration` 字段（类型/角色/门/注入面/是否复审/轮次/范围/新开代理；tokens/tool_uses/duration_s 留待宿主返回后补） | 全部阶段（派发前） | 是 |
| TOOL-064 | 只读交接导出包（handoff-export，FEAT-155） | CLI report（只读） | `infra/handoff_export.py` + `infra/verify_workflow.py handoff-export [--output PATH] [--verify PACKAGE] [--recent-decisions N] [--format json\|text]` | 0.105.0 D13 只读交接导出包（设计 §4.2、§4.5、§10.1）：导出活跃单元（复用 D3/D4 的 `active_unit_entries` 定义）、根契约（活跃单元 `root_contract`）、待裁决事项（`pending-questions.json` 活跃题项、authority-ledger 未清复审义务、活跃单元待裁决/阻塞/待审查标记）、近期决定（最近 N 条 DEC 行，默认 10）与校验值清单；每条记录带 §4.2 引用单元（有编号=编号+行文本 sha256，完整 64 位十六进制，跨热表+归档按编号定位；无编号=路径+行文本 sha256；不变对象=路径+整文件 sha256，仅用于审查报告原件/外置正文与导出包自身规范摘要）；`--verify PACKAGE` 只读复验（先按编号热表+归档定位→多处按行文本指纹选一致→比对指纹；报告失配/缺失清单，逐条对象整文件指纹与自摘要；ok 退出 0，失配/无效/治理目录缺失退出 2）；账本追加（行号变化）与归档搬移（路径变化）后仍通过；导出默认 stdout、对 `.governance/` 零写入（不建索引/不写锁/不写回执），`--output PATH` 仅由调用方指定且必须位于 `.governance/` 之外；同一状态规范 JSON 字节一致（无时间戳、无绝对路径）；顶层 stdlib-only、Python 3.9 兼容、无 `__main__` 入口；`registry.py` 加载白名单与命令表登记 `handoff_export` / `handoff-export` | 全部阶段 | 是 |
| TOOL-065 | 收尾清理与收尾一致性检查（closeout-cleanup / Check 46，FEAT-154） | CLI（默认 dry-run；`--apply` 写清理回执）+ 检查项 | `infra/closeout_cleanup.py` + `infra/checks/closeout_domain.py` + `core/retention-mapping.json` + `infra/verify_workflow.py closeout-cleanup [--register PATH] [--apply] [--receipt PATH] [--version X.Y.Z] [--since ISO] [--check-pr] [--format json\|text]` | 0.105.0 D8 清理与保留规程工具化、收尾检查项（设计 §7.2、§7.6、§10.1、§10.4）：自动清理只动本轮登记临时路径（文件/前缀）与已确认合入本轮分支引用，硬排除永不触碰（含 `materials/**/artifacts/`、审查回执、四本账/archive、`.write-guard-deferred-ledger.jsonl` 等），默认 dry-run，`--apply` 写 `closeout-cleanup-receipt/1`；发现式扫描来源不明文件不删、记明保留；保留映射表 `core/retention-mapping.json` 落地（`.write-guard-deferred-ledger.jsonl` 保留、只追加、不列为可清项）；Check 46「收尾一致性」(a)–(d) + 硬排除内本轮临时文件只列清单核对，阻断收尾、不阻断发布签核 | 发布、维护（收尾） | 是 |

## 工具详情

### TOOL-001：需求澄清 checklist

- **文件**：`skills/requirement-clarification/SKILL.md`
- **子命令**：通过 Claude Code slash command `/requirement-clarification` 调用，或直接在上下文中加载
- **输入**：用户对需求的原始描述
- **输出**：经过 5 问法 + IN/OUT 边界分析后的结构化需求文档
- **触发条件**：用户表述模糊、需求边界不清、缺乏量化验收标准
- **依赖**：无
- **被以下子工作流使用**：立项（initiation）

### TOOL-002：技术评审 checklist

- **文件**：`skills/tech-review/SKILL.md`
- **子命令**：通过 Claude Code slash command `/tech-review-checklist` 调用，或直接在上下文中加载
- **输入**：待评审的技术方案或架构设计文档
- **输出**：结构化的评审结论（通过/有条件通过/需修改）+ 具体评审意见
- **触发条件**：架构设计完成、技术选型确定、重大技术决策做出后
- **依赖**：无
- **被以下子工作流使用**：架构设计（architecture）、技术选型（selection）

### TOOL-003：Code Review 规范

- **文件**：`skills/code-review/SKILL.md`
- **子命令**：通过 Claude Code slash command `/code-review-standard` 调用，或直接在上下文中加载
- **输入**：待审查的代码变更（diff 或 PR）
- **输出**：分级审查结论（P0 阻塞 / P1 关键 / P2 建议）+ 逐条审查意见
- **触发条件**：代码变更提交 Review、合并前检查
- **依赖**：无
- **被以下子工作流使用**：开发（development）

### TOOL-004：发布 checklist

- **文件**：`skills/release-checklist/SKILL.md`
- **子命令**：通过 Claude Code slash command `/release-checklist` 调用，或直接在上下文中加载
- **输入**：当前版本的变更清单和测试报告
- **输出**：逐项检查结论（通过/未通过/不适用）+ 发布建议
- **触发条件**：版本发布前
- **依赖**：测试报告（子工作流 testing）
- **被以下子工作流使用**：版本发布（release）

### TOOL-005：回顾会议模板

- **文件**：`skills/retro-meeting/SKILL.md`
- **子命令**：通过 Claude Code slash command `/retro-meeting` 调用，或直接在上下文中加载
- **输入**：本阶段/本轮的产出物和治理记录
- **输出**：结构化的回顾结论（目标回顾、结果评估、根因分析、改进计划）
- **触发条件**：阶段完成、项目里程碑、定期回顾
- **依赖**：本阶段的 evidence-log、decision-log、risk-log
- **被以下子工作流使用**：维护（maintenance），也可被任意阶段结束时调用

### TOOL-006：校验脚本

- **文件**：`infra/verify_workflow.py`
- **子命令**：`verify` 检查产品一致性，`governance-bootstrap` 和 `loop status` 恢复项目。工作单元的建立、动作和独立回执消费见 TOOL-054。`gate-check <Gx>` 可诊断相关工件。
- **输入**：无（自动读取项目文件）
- **输出**：校验结果（PASSED/FAILED）+ 治理状态摘要
- **触发条件**：工作流资产变更后、Gate 检查时、定期巡检
- **依赖**：项目需已完成 `governance-init`
- **被以下子工作流使用**：全部阶段

### TOOL-007：governance-update 命令

- **文件**：`commands/governance-update.md`
- **子命令**：`/governance update`
- **输入**：当前仓库中的平台原生入口文件和工作流版本
- **输出**：升级后的 bootstrap 段落和升级摘要
- **触发条件**：插件更新后、bootstrap 模板变化后、用户显式要求更新入口文件
- **依赖**：`commands/governance-init.md` 中的 canonical bootstrap 模板
- **被以下子工作流使用**：维护（maintenance）

### TOOL-008 发布就绪检查

`check-release --version X.Y.Z --unit <发布单元> [--json]` 复核该版本的 G9 审查、候选身份、子单元证据和交付契约。在宿主仓读取本项目的 CI 声明与凭证。治理插件发布还检查插件的入口、投影、适配器和发行材料，并运行适用的集成验证。`--skip-execution-gates` 供诊断使用，候选版本仍须提交自己的签核。发布后运行 `check-release --lineage-mode released --version X.Y.Z --release-commit <commit>` 核对本地和远端标签。

### TOOL-009：主流 agent adapter 检查

- **文件**：`infra/verify_workflow.py`
- **子命令**：`check-agent-adapters [--runtime]`
- **输入**：adapter manifest/README/launcher；`--runtime` 时读取本机 PATH 中的 agent CLI
- **输出**：Claude/Codex/Gemini/opencode 的 STATIC/PASS/UNSUPPORTED/FAIL 状态
- **触发条件**：适配层变更后、发布前检查、主流 agent runtime 证据刷新时
- **依赖**：`adapters/{claude,codex,gemini,opencode}/adapter-manifest.json`
- **被以下子工作流使用**：架构设计（architecture）、版本发布（release）、维护（maintenance）

### TOOL-010：治理归档工具

- **文件**：`infra/archive.py`
- **子命令**：`migrate --auto [--dry-run]`；`verify [--record-evidence --task <发布任务> --gate G9]`
- **输入**：`.governance/plan-tracker.md`、`.governance/evidence-log.md`、`.governance/archive/index.md`
- **输出**：归档迁移摘要、归档后的 task/evidence 文件、索引更新；`verify --record-evidence` 在完整性 PASS 后用 `evidence-append` 的同一写入器落一条 `治理数据归档` 证据行（默认 G9），供正式发布门的归档替代停点读取；PASS 前失败不写、退出码不变
- **触发条件**：插件升级归档迁移、版本发布后持续归档、plan-tracker 膨胀到阈值时
- **依赖**：`verify_workflow.py check-archive-integrity`
- **被以下子工作流使用**：版本发布（release）、维护（maintenance）

### TOOL-011：清理工具

- **文件**：`infra/cleanup.py`
- **子命令**：`--dry-run --json`；升级流程中可执行实际清理
- **输入**：`manifest.json` canonical 文件集合与当前工作区文件
- **输出**：清理候选或已清理文件摘要
- **触发条件**：插件升级后、manifest 变化后、需要检查过期文件残留时
- **依赖**：`skills/software-project-governance/core/manifest.json`
- **被以下子工作流使用**：维护（maintenance）

### TOOL-012：Git hooks 防护网

- **文件**：`infra/hooks/prepare-commit-msg`、`infra/hooks/pre-commit`、`infra/hooks/commit-msg`、`infra/hooks/post-commit`
- **触发方式**：Git 自动触发
- **输入**：staged diff、commit message、治理记录、agent locks
- **输出**：阻断型错误或允许型治理提醒；post-commit 锁清理
- **触发条件**：每次 commit
- **依赖**：`.governance/evidence-log.md`、`.governance/plan-tracker.md`、`.governance/agent-locks.json`
- **被以下子工作流使用**：全部阶段

### TOOL-013：交叉引用检查

- **文件**：`infra/verify_workflow.py`
- **子命令**：`check-cross-references [--fail-on-issues]`
- **输入**：`skills/software-project-governance/`、`commands/`、`agents/` 下的 Markdown/Python 引用
- **输出**：dangling reference、deprecated path、circular reference 检查结果
- **触发条件**：路径迁移、文档重构、skill/agent/command 引用变更后
- **依赖**：无外部依赖
- **被以下子工作流使用**：架构设计（architecture）、维护（maintenance）

### TOOL-014：真实 agent runtime E2E harness

- **文件**：`infra/verify_workflow.py`
- **子命令**：`agent-runtime-e2e [--target PATH] [--timeout SECONDS] [--agent claude|codex|gemini|opencode]`
- **输入**：`project/e2e-test-project` 或指定 target cwd；本机 PATH 中的 Claude/Codex/Gemini/opencode CLI
- **输出**：每个平台的 `PASS` / `BLOCKED` / `FAIL` 状态、执行命令、cwd、blocked_reason 和截断日志摘要
- **触发条件**：主流 agent 适配状态刷新、发布前真实 runtime 验证、外部环境诊断
- **依赖**：`project/e2e-test-project` 四平台 native entry fixture；对应 agent CLI 与本机认证/模型配置
- **PASS schema**：真实 agent 输出必须包含 `E2E_PLATFORM=<platform>; E2E_AGENT=<workflow role>; E2E_STAGE=<current stage>; E2E_MODE=<trigger x permission>`；platform 必须匹配当前 CLI，workflow role/stage 不得为占位，mode 必须是合法触发模式 × 权限模式
- **判定口径**：`BLOCKED` 表示环境或 agent runtime 配置阻塞，不等于 harness 失败；`FAIL` 表示未分类失败或结构化 PASS schema 不完整，需要修复 harness 或入口适配
- **被以下子工作流使用**：测试（testing）、版本发布（release）、维护（maintenance）

### TOOL-015：AI execution packet 生成与检查

- **文件**：`infra/verify_workflow.py`
- **子命令**：`execution-packet [--write] [--task TASK_ID]`
- **输入**：`.governance/plan-tracker.md` 的 `## 当前活跃事项`
- **输出**：`.governance/execution-packets.json`，包含每个已选交接单元的 `goal`、`allowed_change_scope`、`required_evidence`、`next_commands`、`done_definition`
- **触发条件**：当用户或宿主明确要求交接；`check-governance` Check 18c 发现缺包或短包无效时
- **依赖**：`check-governance`、`core/templates/execution-packet.md`
- **被以下子工作流使用**：全部阶段，尤其是维护、开发、发布

### TOOL-016：Projection sync guard

- 夹具中每个技能和角色文件由哪项检查看护，见[夹具文件清单](../../../project/e2e-test-project/README.md#fixture-plugin-files)。
- **文件**：`infra/verify_workflow.py`
- **子命令**：`check-projection-sync [--fail-on-issues]`
- **输入**：source `skills/**`、`commands/**`、`agents/**`；target fixture `project/e2e-test-project`；`.claude-plugin/plugin.json`、`.codex-plugin/plugin.json`、core manifest 和 target plan-tracker 版本声明
- **输出**：source 版本、镜像文件检查数量、版本声明检查结果、target fixture drift/missing file/native entry marker 缺失问题
- **触发条件**：修改 workflow source、target fixture、native entry、plugin manifest 后；发布前 release readiness 门禁
- **依赖**：`check-governance` Check 28b、`check-release` projection sync detail、`project/e2e-test-project`
- **被以下子工作流使用**：测试（testing）、发布（release）、维护（maintenance）

### TOOL-017：Hot fact-source consistency guard

- **文件**：`infra/verify_workflow.py`
- **子命令**：`check-hot-fact-source [--fail-on-issues]`
- **输入**：`.governance/plan-tracker.md` 热区：项目配置、项目总览、当前活跃事项、`1.0.0 依赖链`、版本规划、需求跟踪矩阵
- **输出**：版本阶段叙事、活跃 task 状态、依赖链 blocker、需求矩阵交付状态之间的不一致问题
- **触发条件**：更新当前版本任务状态、路线图、1.0.0 依赖链、需求矩阵或发布前事实源复核时
- **依赖**：`check-governance` Check 28c、`check-release` hot fact source detail
- **被以下子工作流使用**：发布（release）、维护（maintenance）

### TOOL-018：Product Success Contract guard

- **文件**：`infra/verify_workflow.py`
- **子命令**：`check-product-success-contracts [--fail-on-issues]`
- **输入**：`.governance/execution-packets.json` 中交接单元的 `product_success_contract`
- **输出**：每个活跃任务的用户、JTBD、非目标、成功指标、竞争基线和完成定义完整性检查结果；拒绝占位草案和仅 governance/review/evidence 完成的流程型指标
- **触发条件**：交接方要求对应契约时或发布前产品成功门禁复核时
- **依赖**：`check-governance` Check 18d、`core/templates/product-success-contract.md`、`core/templates/execution-packet.md`
- **被以下子工作流使用**：立项（initiation）、开发（development）、测试（testing）、发布（release）、维护（maintenance）

### TOOL-019：Executable Acceptance Contract guard

- **文件**：`infra/verify_workflow.py`
- **子命令**：`check-acceptance-contracts [--fail-on-issues]`
- **输入**：`.governance/execution-packets.json` 中交接单元的 `acceptance_contract`
- **输出**：每个活跃任务的验收场景、可运行命令、预期输出、最近运行结果和 demo 证据检查结果；拒绝占位草案、不可运行命令和未 PASS 的最近运行结果
- **触发条件**：交接方要求对应契约时或发布前验收门禁复核时
- **依赖**：`check-governance` Check 18e、`core/templates/executable-acceptance-contract.md`、`core/templates/execution-packet.md`
- **被以下子工作流使用**：开发（development）、测试（testing）、发布（release）、维护（maintenance）

### TOOL-020：Quality Budget Gate

- **文件**：`infra/verify_workflow.py`
- **子命令**：`check-quality-budget [--fail-on-issues]`
- **输入**：`.governance/execution-packets.json` 中交接单元的 `quality_budget`
- **输出**：实际约定维度的检查结果；占位数据、失败状态和无依据的例外须修正
- **触发条件**：交接方要求对应契约时或发布前质量门禁复核时
- **依赖**：`check-governance` Check 18f、`core/templates/quality-budget.md`、`core/templates/execution-packet.md`
- **被以下子工作流使用**：开发（development）、测试（testing）、CI/CD、发布（release）、维护（maintenance）

### TOOL-021：Vertical Slice Delivery Packet guard

- **文件**：`infra/verify_workflow.py`
- **子命令**：`check-vertical-slices [--fail-on-issues]`
- **输入**：`.governance/execution-packets.json` 中交接单元的 `vertical_slice`
- **输出**：每个活跃任务的用户可见切片、demo 路径、范围边界、回滚方案、状态和证据检查结果；拒绝占位草案、纯技术层切片、不可演示路径、全仓范围和 review/prose-only 证据
- **触发条件**：交接方要求对应契约时或发布前垂直切片门禁复核时
- **依赖**：`check-governance` Check 18g、`core/templates/vertical-slice-delivery-packet.md`、`core/templates/execution-packet.md`
- **被以下子工作流使用**：开发（development）、测试（testing）、发布（release）、维护（maintenance）

### TOOL-022：Weak-LLM Deterministic Scaffold generator/check

- **文件**：`infra/verify_workflow.py` + `core/templates/deterministic-scaffolds/`
- **子命令**：`generate-deterministic-scaffold --type web-app|cli-tool|workflow-plugin [--output PATH]`；`check-deterministic-scaffolds [--fail-on-issues]`
- **输入**：项目类型；scaffold 模板库中的 `index.md`、`web-app.md`、`cli-tool.md`、`workflow-plugin.md`
- **输出**：可直接放入目标项目的 PRD-lite / Product Success Contract / Executable Acceptance / Quality Budget / Vertical Slice / Demo Checklist / Tooling 脚手架；模板完整性检查结果
- **触发条件**：弱 LLM 执行新项目、常见项目类型启动、P0/P1 任务缺产品成功路径、发布前确认 0.39.0 产品成功门禁工具库完整性
- **依赖**：`check-governance` Check 18h、`core/templates/deterministic-scaffolds/index.md`
- **被以下子工作流使用**：立项（initiation）、开发（development）、测试（testing）、发布（release）、维护（maintenance）

### TOOL-023：User Interruption Policy v2 guard

- **文件**：`infra/verify_workflow.py` + `core/templates/user-interruption-policy.md` + `references/interaction-boundary.md`
- **子命令**：`check-interruption-policy [--fail-on-issues]`；alias `check-user-interruption-policy [--fail-on-issues]`
- **输入**：interaction boundary 规则、用户打断策略模板、`.governance/execution-packets.json` 中交接单元的 `interruption_policy`
- **输出**：critical-only 策略完整性、产品意图/验收标准/不可逆决策分类 examples、assumption record 五字段和 interruption budget 检查结果
- **触发条件**：P0/P1 任务启动前、任务关闭前、用户反馈打断过多或关键处漏问、发布前 0.39.0 产品成功门禁复核时
- **依赖**：`check-governance` Check 18i、`core/templates/execution-packet.md`
- **被以下子工作流使用**：立项（initiation）、开发（development）、测试（testing）、发布（release）、维护（maintenance）

### TOOL-024：Runtime Readiness Matrix guard

- **文件**：`infra/verify_workflow.py` + `docs/requirements/runtime-readiness-matrix-0.43.0.md`
- **子命令**：`check-runtime-readiness-matrix [--fail-on-issues]`
- **输入**：`adapters/claude|codex|gemini|opencode/adapter-manifest.json`、公开 runtime/readiness matrix 文档
- **输出**：公开矩阵是否覆盖 Claude/Codex/Gemini/opencode/Cursor/Copilot，是否与 adapter manifest 的 PASS/BLOCKED/DEGRADED、version command、blocked reason、workflow closure 和 no-overclaim 边界一致
- **触发条件**：更新 adapter runtime facts、发布 readiness 文档、0.43.0 Cross-Harness E2E Closure 或 release gate 前
- **依赖**：`check-governance` Check 28d、`check-release` runtime readiness matrix detail、`check-agent-adapters --runtime`、`agent-runtime-e2e`
- **被以下子工作流使用**：测试（testing）、发布（release）、维护（maintenance）

### TOOL-025：First-Session Measurement guard

- **文件**：`infra/verify_workflow.py` + `docs/requirements/first-session-measurement-0.43.0.md`
- **子命令**：`check-first-session-measurement [--fail-on-issues]`
- **输入**：first-session measurement evidence 文档中的 `Measurement Status` 表、local demo 命令和 external pilot 状态
- **输出**：local_demo 是否只声明 LOCAL_DEMO_ONLY PASS，external_pilot 是否只使用 PASS/BLOCKED/NOT_MEASURED 且不把 `first-run-demo` local proof 包装成外部 pilot PASS，release note no-overclaim boundary 是否完整
- **触发条件**：更新 5-minute first-session 证据、发布 0.43.0 release notes、外部 pilot 测量状态变化或 release gate 前
- **依赖**：`check-governance` Check 28e、`check-release` first-session measurement detail、`first-run-demo --assert-snapshot`
- **被以下子工作流使用**：测试（testing）、发布（release）、维护（maintenance）

### TOOL-026：Governance Pack Registry guard

- **文件**：`infra/verify_workflow.py` + `core/governance-packs.json`
- **子命令**：`check-governance-packs [--fail-on-issues]`
- **输入**：canonical governance pack registry 中的 pack ID、profile、capability、file reference、check reference、validation command 和 no-overclaim boundary
- **输出**：`governance-core`、`quality-gates`、`release-governance`、`agent-team`、`enterprise` 是否完整；引用文件和引用检查是否存在；是否出现 official approval / marketplace approval / 1.0.0 production-ready 等过度声明
- **触发条件**：新增或调整 composable governance pack、改变文件/检查归属、发布 0.44.0 pack boundary 或 release gate 前
- **依赖**：`check-governance` Check 28f、`core/manifest.json`
- **被以下子工作流使用**：架构设计（architecture）、测试（testing）、发布（release）、维护（maintenance）

### TOOL-027：Governance Context Discovery

- **文件**：`infra/verify_workflow.py` + `/governance` 与 `/governance-status` command contracts
- **子命令**：`governance-context [--fixture <project-root>] [--fail-on-issues]`
- **输入**：`.governance/plan-tracker.md` active rows/version roadmap、`.governance/session-snapshot.md` carry-over/next priorities、`.governance/risk-log.md` open risks、目标项目命令契约文档
- **输出**：fact-backed unfinished work handoff：detected item、source facts、blocker state、next action、auto-continue 和 interrupt boundary；无事实时明确 `not found` 且 `do not invent`
- **触发条件**：`/governance`/status 恢复已有项目、跨会话继续工作、0.44.0 context-aware resume 验收或 release gate 前
- **依赖**：`check-governance` Check 28g、Delivery Trust Snapshot、`first-run-demo --assert-snapshot`
- **被以下子工作流使用**：立项（initiation）、测试（testing）、发布（release）、运营（operations）、维护（maintenance）

### TOOL-028：README Pack Guidance guard

- **文件**：`infra/verify_workflow.py` + `README.md` + `core/governance-packs.json`
- **子命令**：`check-readme-pack-guidance [--fail-on-issues]`
- **输入**：README first-run preset guidance、0.44.0 pack ID、profile vs pack 边界和 no-overclaim wording
- **输出**：README 是否把 `lite`/`standard`/`strict` 映射到 `governance-core`、`quality-gates`、`release-governance`、`agent-team`、`enterprise`，并明确 packs 不替代 profiles、pack enabled 不等于 evidence/review/quality/release/approval/runtime PASS
- **触发条件**：更新 README first-run 文案、调整 pack registry、发布 0.44.0 pack boundary 或 release gate 前
- **依赖**：`check-governance` Check 28h、`check-governance-packs`
- **被以下子工作流使用**：立项（initiation）、测试（testing）、发布（release）、维护（maintenance）

### TOOL-029：Manifest Product Artifact guard

- **文件**：`core/manifest.json` + `infra/cleanup.py` + `infra/verify_workflow.py`
- **子命令**：`check-manifest-consistency [--fail-on-issues]`
- **输入**：`canonical_product_artifacts.entries`、`cleanup_scope.directories`、tracked git file set、product file entries
- **输出**：critical product artifact 是否显式声明为 product file、是否存在、是否由 git 跟踪、是否带验证命令；cleanup 扫描范围是否由 manifest 声明并与 verifier plugin scope 同步
- **触发条件**：新增或迁移 pack registry、改变 manifest product entries、调整 cleanup scope、发布 0.44.0 pack boundary 或 release gate 前
- **依赖**：`core/governance-packs.json`、`check-governance-packs`、`infra/cleanup.py`
- **被以下子工作流使用**：测试（testing）、发布（release）、维护（maintenance）

### TOOL-030：Governance Pack Status Boundary guard

- **文件**：`infra/verify_workflow.py` + source/fixture `/governance-status` and `/governance` command contracts + `docs/requirements/composable-governance-packs-0.44.0.md`
- **子命令**：`check-governance-pack-status [--fail-on-issues]`
- **输入**：Delivery Trust Snapshot pack summary/default packs/enabled packs/pack boundary contract，以及 0.44.0 release pack boundary/no-overclaim detail
- **输出**：status/release surfaces 是否说明 packs 是 capability modules、profiles 是 intensity presets；是否展示 `governance-core`、`quality-gates`、`release-governance`、`agent-team`、`enterprise`；是否阻断 pack enabled/pack membership 被宣称为 evidence、review、quality gate、release gate、official approval、marketplace approval、universal/full runtime support 或 1.0.0 production-ready
- **触发条件**：修改 `/governance`、`/governance-status`、0.44.0 pack requirements、release readiness/check-release detail 或 pack boundary wording 后
- **依赖**：`check-governance` Check 28i、`check-release` governance pack status detail、`core/governance-packs.json`
- **被以下子工作流使用**：测试（testing）、发布（release）、维护（maintenance）

### TOOL-031：Capability Context Selection Trace

- **文件**：`infra/verify_workflow.py` + `docs/requirements/capability-discovery-orchestration-0.45.0.md`
- **子命令**：`capability-context [--fixture <project-root>] [--fail-on-issues]`
- **输入**：当前项目或 fixture 的 host/package/entry 文件事实、`verify_workflow.py` 命令注册事实、runtime readiness matrix、governance pack registry、Codex Desktop marketplace-management E2E 规划文档，以及未来 FIX-116 external capability registry 是否存在
- **输出**：`scenario`、`host_id`、`available_capabilities`、`selected_capability`、`source_facts`、`rejected_alternatives`、`degradation`、`side_effect_boundary`、`validation_command`、`review_requirement`、`no_overclaim_boundary`
- **触发条件**：0.45.0 FIX-115 capability context/selection trace 验收、受限环境能力选择诊断、后续 FIX-116/FIX-117/REL-022 release gate 前
- **依赖**：`check-governance` Check 28j、`check-runtime-readiness-matrix`、`check-governance-packs`
- **边界**：read-only diagnostic；不得声明 automatic global best-tool selection；不得把 catalog entry 当 runtime PASS；不得把 diagnostic selection trace 当 successful external execution；preferred capability 不可用时必须输出 `BLOCKED`、`DEGRADED`、`NOT_SUPPORTED` 或 `NOT_FOUND`
- **被以下子工作流使用**：调研（research）、架构设计（architecture）、开发（development）、测试（testing）、发布（release）、维护（maintenance）

### TOOL-032：Capability Registry guard

- **文件**：`infra/verify_workflow.py` + `core/capability-registry.json`
- **子命令**：`check-capability-registry [--fail-on-issues]`
- **输入**：canonical capability registry 中的 plugin、skill、tool、MCP、browser、sub-agent、script、fallback 条目；每条的 `kind`、`host_surface`、`scenarios`、`status`、`source_facts`、`validation_command`、`side_effect_boundary`、`no_overclaim_boundary`
- **输出**：registry 是否 registry-first 且不做物理插件拆分；是否覆盖所需 kind；是否缺 source facts / validation command / side effect boundary；是否把 catalog entry 当 runtime PASS 或 external capability available；是否把 governance packs 混同为 external capability；是否出现 official/marketplace/universal/automatic best-tool/1.0.0 overclaim
- **触发条件**：新增或调整外部 capability catalog、引用 host tools / adapter manifests / plugin manifests / fallback 路径、发布 0.45.0 capability discovery 边界或 release gate 前
- **依赖**：`check-governance` Check 28k、`core/manifest.json`、TOOL-031
- **边界**：catalog membership is not runtime PASS；registry 是 capability fact source，不执行 plugin install、MCP call、browser action、sub-agent spawn、network call 或 external API；governance packs 保持 internal capability modules，不等同 external plugin/skill/tool availability
- **被以下子工作流使用**：调研（research）、架构设计（architecture）、测试（testing）、发布（release）、维护（maintenance）

### TOOL-033：Host Capability Context benchmark

- **文件**：`infra/verify_workflow.py` + `docs/requirements/capability-discovery-orchestration-0.45.0.md`
- **子命令**：`check-host-capability-context [--fixture <project-root>] [--fail-on-issues]`
- **输入**：当前项目或测试 fixture 的 capability registry/catalog facts、local skill/script facts、runtime readiness facts，以及 no network、no plugin install、no MCP、no browser、no sub-agent、local skill only、simulated Codex CLI blocked、simulated Gemini auth blocked 等受限环境场景
- **输出**：restricted host capability context 是否覆盖 8 个场景；每个场景是否给出 `source_facts`、`selected_capability`、降级边界、`validation_command` 与 no-overclaim boundary；是否阻断 blocked/degraded/catalog fact 被包装成 runtime PASS/AVAILABLE、automatic best-tool selection 或 universal plugin availability
- **触发条件**：FIX-117 restricted-environment fixtures、capability discovery/orchestration release gate、受限宿主诊断或 no-overclaim boundary 变更后
- **依赖**：`check-governance` Check 28l、TOOL-031、TOOL-032、runtime readiness matrix
- **边界**：benchmark/diagnostic only；not external execution；not Desktop marketplace E2E PASS；不执行 network、plugin install、MCP call、browser action、sub-agent spawn、Codex CLI runtime 或 Gemini auth flow；blocked capability is not runtime PASS；catalog fact is not runtime PASS
- **被以下子工作流使用**：调研（research）、架构设计（architecture）、测试（testing）、发布（release）、维护（maintenance）

### 历史版本验收回放

从仓库根目录运行 `git worktree add --detach ../replay-0.46.0 v0.46.0`，进入新工作树，用该 tag 的代码和材料执行以下对应步骤。回放其他版本时将工作树路径和 tag 一并换为目标版本。

| Tag | 在对应工作树中执行 |
| --- | --- |
| `v0.45.0`、`v0.46.0`、`v0.47.0` | 查阅当版 `docs/release/release-checklist-<版本>.md`，按需执行 `python skills/software-project-governance/infra/verify_workflow.py check-release --version <版本> --require-changelog --runtime-adapters`。0.46.0 的 TOOL-034 可单独运行 `python skills/software-project-governance/infra/verify_workflow.py check-official-submission-ecosystem --fail-on-issues`。 |
| `v0.66.2` | REL-063 的历史证据校验器与演练脚本保存在该 tag。以 `python -m unittest discover -s skills/software-project-governance/infra/tests -p test_verify_rel063_evidence.py` 运行该版证据测试。如需校验当次实际发布，按该版发布清单提供当时的签收、提交和远端证据。涉及写入 Git 引用的演练使用该版脚本的一次性仓库。 |

### TOOL-035：Mainstream Agent Loading guard

- **文件**：`infra/verify_workflow.py` + `README.md` + `adapters/claude/README.md` + `adapters/codex/README.md` + `adapters/gemini/README.md` + `adapters/opencode/README.md` + `docs/requirements/mainstream-agent-loading-0.47.0.md`
- **子命令**：`check-mainstream-agent-loading [--fail-on-issues]`
- **输入**：0.47.0 mainstream agent loading requirements、README Tier 1/Tier 2 loading matrix、Claude/Codex/Gemini/opencode adapter loading guides、source citations、validation commands、runtime/readiness and no-overclaim boundary text
- **输出**：加载说明是否覆盖 Codex、Claude Code、Gemini CLI、opencode；compatibility/research rows 是否覆盖 Cursor、GitHub Copilot coding agent、Cline、Windsurf/Cascade、Kiro；requirements row 是否带 source URL；Tier 2 是否保持 RESEARCH_ONLY / NOT_RUNTIME_VERIFIED；是否阻断 official approval、marketplace approval、universal/full runtime support、Desktop marketplace-management E2E PASS、automatic best-tool selection、catalog runtime PASS、1.0.0 production-ready 等越界声明
- **触发条件**：0.47.0 loading/readme/adapter docs、mainstream agent compatibility matrix、validation commands 或 no-overclaim wording 变更后
- **依赖**：`check-governance` Check 28n、`check-agent-adapters`、TOOL-024、RISK-036
- **边界**：documentation/adapter contract guard only；not official approval；not marketplace approval；not universal/full runtime support；not Codex Desktop marketplace-management E2E PASS；not automatic best-tool selection；not catalog entry runtime PASS；not 1.0.0 production-ready
- **被以下子工作流使用**：调研（research）、测试（testing）、发布（release）、维护（maintenance）

### TOOL-036：External Project Validation harness

- **文件**：`infra/verify_workflow.py`
- **子命令**：`external-project-validation --target <path> [--workspace-parent <path>] [--keep-workspace] [--timeout N] [--fail-on-issues]`
- **输入**：真实外部项目目录、当前仓库 git-tracked workflow surface、生成的临时 `.governance/` 最小记录
- **输出**：临时 validation workspace、复制的 surface 文件数、`status`、`gate G1`、`governance-context --fail-on-issues`、`check-governance --fail-on-issues` 结果和 JSON 摘要
- **触发条件**：VAL-001 复跑、1.0.0 前外部验证、外部新项目 install-surface regression、release gate 前需要机器可复跑外部 target 证据
- **依赖**：当前 git-tracked source surface、`check-governance`、`governance-context`、`core/manifest.json`
- **边界**：temporary workspace only；不修改 `--target`；不是 official approval；不是 marketplace approval；不是 external validation full PASS；不是 Desktop lifecycle E2E PASS；不关闭 RISK-036；不是 1.0.0 production-ready
- **被以下子工作流使用**：测试（testing）、发布（release）、维护（maintenance）

### TOOL-037：生命周期登记校验

`check-lifecycle-registry` 校验活跃默认 `loop-engineering`、活动目录、按单元使用的实质检查条款和拓扑引用。运行状态以 `loop status` 为准。

### TOOL-038 工作单元状态检查

`check-flow-unit-runtime [--fixture <path>]` 使用会话与面板的同一读面，列出每个单元的目标、验收条件、所属循环、当前门禁、最近证据和下一步。新项目没有单元时显示空状态。无法验证的原件或损坏状态返回非零。

### TOOL-039：Project-Type Gate Presets guard

- **文件**：`infra/verify_workflow.py` + `core/lifecycle-registry.json`
- **子命令**：`check-lifecycle-registry [--fail-on-issues]`
- **输入**：canonical lifecycle registry 中的 `project_type_hooks` 与 `project_type_gate_presets`，覆盖 game、web-app、mobile-app、library、cli-tool、ai-agent-plugin、internal-script；每个 preset 的 profile 正交边界、默认 packs、质量预算、验收模板、release checks、gate policy 和 gate standards。
- **输出**：required project types 是否完整；preset 是否有 hook 对应项；default flow unit type 是否同时属于 preset/hook templates 和 `flow_unit_schema.allowed_unit_types`；profile/project-type 是否声明正交；game 是否覆盖 chapter/level/asset/narrative/playability gate standards；library 是否覆盖 api/semver/docs/downstream-tests gate standards；no-overclaim 文本是否阻断 declarative gate engine、项目迁移、dynamic default、RISK-036/RISK-037 closure 和 1.0.0 readiness。
- **触发条件**：0.53.0 project-type gate presets、项目类型默认 packs、质量预算、验收模板、release checks、gate policy、gate standards 或 profile/project-type 正交边界变更后。
- **依赖**：TOOL-037、`core/manifest.json`、`core/stage-gates.md`、`check-manifest-consistency`。
- **边界**：preset data contract only；classic-phase-gate 保持 active/default；dynamic-flow-gate 保持 inactive/schema-only；不激活 declarative gate engine；不迁移项目；不把 dynamic-flow-gate 设为默认；不关闭 RISK-036/RISK-037；不是 1.0.0 production-ready。
- **被以下子工作流使用**：架构设计（architecture）、测试（testing）、发布（release）、维护（maintenance）

### TOOL-040：门禁检查目录校验

`check-gate-execution-registry` 核对每个门所需的工件、检查函数、授权和实质条件。`loop gate` 将适用条件与本单元的独立证据绑定。



### TOOL-042：Local Web Console launcher

- **文件**：`infra/verify_workflow.py` + repo-only `web/`
- **子命令**：`web-console --status`；`web-console --governance-entry`；`web-console --summary-link`；`web-console --start [--install] [--open] [--host 127.0.0.1] [--port 5173]`；`--install` 超时由 `SPG_WEB_INSTALL_TIMEOUT` 参数化（默认 120s，非法回退默认——FIX-238.4）
- **输入**：当前仓库中的 `web/package.json`、本机 `npm`、可选 `web/node_modules`
- **输出**：Web console 可用性、启动/复用结果、手动启动命令、本地 URL；`--governance-entry` 是手动 `/governance` 默认入口，启动或复用本地 Web UI；`--summary-link` 输出阶段/session 总结可追加的只读入口且不启动服务；`--start` 后台启动 Vite dev server 并写入 `web/web-dev.log` 与 `.spg-web-console.pid`；npm install 超时输出分类诊断（`timed out after Ns (SPG_WEB_INSTALL_TIMEOUT)`）不挂起，`--fail-on-issues` 时 exit 124
- **触发条件**：用户手动执行 `/governance`，或希望从 CLI/客户端打开可视化状态面板、查看本地配置、状态、证据/风险或高级维护入口时
- **依赖**：repo-only `web/` React/Vite console、`npm`、`check-manifest-consistency`
- **边界**：local companion dashboard only；主交互仍在 CLI/agent client；手动 `/governance` 默认启动或复用 Web console，便于后续 Web UI 交互；阶段/session 总结只追加 `--summary-link` 只读入口；缺少依赖时不静默安装，提示显式 `--install`；不自动执行 agent 任务；不是 Codex Desktop 内嵌 UI、marketplace lifecycle PASS、official approval 或 1.0.0 readiness 证据。
- **被以下子工作流使用**：立项（initiation）、测试（testing）、运营（operations）、维护（maintenance）

### TOOL-051：Entry bootstrap + resolve_entry 超时兜底

- **文件**：`infra/bootstrap.sh`、`infra/bootstrap.cmd`、`infra/verify_workflow.py`（`resolve-entry` 薄入口）
- **子命令**：`resolve-entry [--project-root <path>]`；POSIX 直调 `bash "<plugin_home>/infra/bootstrap.sh"`；Windows 直调 `& "<plugin_home>\infra\bootstrap.cmd"`
- **输入**：插件包内 `infra/resolve_entry.py`；宿主项目根（默认 cwd，或 `--project-root`）
- **输出**：resolve_entry JSON envelope（stdout）；分类诊断（`spg-bootstrap-error: <category>`）——file-not-found / timeout / python-missing / store-stub，exit 非 0（fail-closed，FIX-238.3）
- **退出码契约**：0 成功；1 其他失败；2 python 缺失；3 resolve_entry.py 缺失；4 超时；5 store stub（缺 FX-130 canonical marker）
- **触发条件**：宿主无 AGENTS.md/CLAUDE.md 时定位引导入口；`/governance` 第一动作；resolve_entry 卡住/缺失诊断（FIX-238）
- **依赖**：resolve_entry.py 本体零改动（DEC-096）；`SPG_RESOLVE_TIMEOUT`（默认 15s，非法回退默认）
- **边界**：不做路径考古、不无限 fallback、不修改 resolve_entry.py；超时/缺失时只输出诊断并停止；`@bootstrap-version` 升级链按入口引导命令文档的规则由 agent 执行
- **被以下子工作流使用**：维护（maintenance）、发布（release）、运营（operations）

### TOOL-043：ArchGuard Architecture Health check

- **文件**：`infra/verify_workflow.py`（`check_architecture_health`）+ `core/architecture-health.json`
- **子命令**：`check-architecture-health [--fail-on-issues]`
- **输入**：仓库下 `.py/.js/.ts` 文件 + `core/architecture-health.json` 声明式阈值预算
- **输出**：3 级（PASS/WARN/ERROR）发现清单——module_size（文件行数）、function_size（Python AST 函数行数）、module_constants（模块常量计数）、duplicate_constant（重复定义如 PRODUCT_CODE_PATTERNS）
- **触发条件**：大型项目持续演进中需要看模块/函数膨胀信号时；CI/本地一键扫描
- **依赖**：`core/architecture-health.json`（manifest 双重登记）、Python `ast`
- **边界**：0.58.0 advisory-only（`gate_integration.fatal_on_error=false`）——WARN/ERROR 告警但不阻断 release gate；schema `module_size.exclusions` 豁免（FIX-350 起同时 gate 全部四个扫描面：module_size/function_size/module_constants/duplicate_constant；无豁免 schema 行为与旧版一致）；`project/**`（e2e fixture 投影镜像）与 `.governance/**`（宿主治理运行时数据）已豁免；不重写代码，仅诊断。
- **被以下子工作流使用**：架构（architecture）、维护（maintenance）

### TOOL-047：Declarative Release Ledger

- **事实源**：`core/releases/<version>.json`，schema 为 `core/release-ledger.schema.json`
- **子命令**：`release-ledger [--version X.Y.Z] [--remote origin] [--no-remote]`
- **状态**：`PASS=0`、`FAIL=1`、`UNKNOWN=2`、`BLOCKED=3`
- **边界**：historical backfill 永不等价于 native PASS；缺失历史 tag 只记录 `missing_requires_decision`，不得自动创建
- **被以下子工作流使用**：发布（release）、维护（maintenance）

### TOOL-048：Artifact Projection Generator

- 运行写入命令前，可从[夹具文件清单](../../../project/e2e-test-project/README.md#fixture-plugin-files)核对哪些文件会被刷新。
- **事实源**：`skills/software-project-governance/SKILL.md` frontmatter version
- **检查**：`release-projection`，默认只读
- **写入**：`release-projection --write`，预生成并全量校验后原子替换；失败按 rollback journal 恢复
- **安全**：拒绝绝对路径、`..`、symlink traversal、重复 target、缺失 JSON pointer 和替换计数漂移
- **被以下子工作流使用**：发布（release）、维护（maintenance）

### TOOL-049：Optional Quality Tool Probe

- **子命令**：`quality-tools`
- **输出**：Ruff/mypy 各自 `PASS`、`NOT_RUN` 或 `FAIL`，以及 `runtime_dependency=false`
- **边界**：未安装必须为 `NOT_RUN`；不安装依赖，不把未运行写成 PASS
- **被以下子工作流使用**：开发、测试、发布、维护

### TOOL-052：DSH Preset Schema Compat Guard

- **文件**：`infra/dsh_compat.py`（独立可运行）、`infra/tests/test_dsh_compat.py`
- **子命令**：`check-dsh-preset-compat [--fail-on-issues]`；`check-governance` 内为 Check 28v（FIX-270 插件产品自检，宿主模式需 `--product-gates`）
- **输入**：从所选宿主的基础预设与治理 overlay 派生的组合，以及显式提供的完整 `agent.cordis.yml`+ **解析态** dsh 插件集的 `@deepseek-ai/cordis-plugin-include` `entryListSchema`、`@deepseek-ai/cordis-plugin-loader` `evaluate`/`isJsExpr`、`@deepseek-ai/cordis` `resolveConfig`；解析面优先级 = `DSH_INSTALL_DIR` / `DSH_HARNESS_NODE_MODULES` → `$DSH_HOME/profiles/<profile>/node_modules` 与 `profiles/node_modules`（**只读**，且仅在 `$DSH_HOME` 被显式导出时；绝不猜测 `~/.dsh`）→ PATH `dsh` 的 install anchor。输出中逐包报告解析出的绝对路径与版本；`@deepseek-ai/dsh` CLI 版本仅作参考（schema 权威是 oracle 包，不是 CLI 版本串）
- **输出**：逐行 `PASS / CONFIG_INVALID / MODULE_UNRESOLVED / IMPORT_ERROR / CONFIG_EXPR_ERROR / DISABLED_EXPR_ERROR / ROW_SHAPE / NO_SCHEMA / BUILTIN / DISABLED_INHERITED`，失败行携带 row id + 模块名 + schema 原文消息；整体 `PASS` / `FAIL` / `NOT_RUN`
- **安全边界**：只读静态分析 + 从解析面 import 模块（不调用 `apply`，不构造 Context）；子进程 `DSH_HOME` 重定向到临时空目录，`home_writes` = 该临时目录的条目数（构造时为空）⇒ **仅证明未写入该隔离 home**，不是全局零写入证明（模块 import 与 `$DSH_HOME/profiles` 只读探测都在其外），M7.7 (a) 先例
- **边界**：无 node / 无可解析插件集 → `NOT_RUN`（不计 issues，不写成 PASS）；schema 判定只来自解析面 `Config`，不复制任何 schema；`disabled` 语义按 loader 的 `Entry._disabled` 祖先链继承（group 自身恒为 enabled，但其 `disabled` 由子行继承 ⇒ 子行记 `DISABLED_INHERITED`，不出 finding）
- **被以下子工作流使用**：开发、测试、发布、维护

### TOOL-053：治理成本埋点报告（FEAT-032 / AUDIT-154 切片 A-1）

- **文件**：`infra/governance_cost.py`（正式模块，EVD-1071 研究脚本逻辑提升）、`infra/tests/test_governance_cost.py`；`project/research/dsh-trace-analysis/` 下脚本为 deprecated 指针
- **子命令**：`governance-cost-report --sessions-root <dir> [--workspace <str>] --format json|text [--ttfa-acceptance]`
- **输入**：`--sessions-root` 下 `**/session.v3.jsonl.zstd`（zstandard 解压；`--sessions-root` 缺省取 `DSH_SESSIONS_ROOT` 环境变量，两者皆缺 → exit 2 fail-closed，不硬编码用户路径）；`--workspace` 按 cwd 子串过滤后再聚合
- **输出**：机读 JSON（schema `governance-cost-report/1`）+ 人类可读 text：每轮 TTFA（用户消息→首次 ask_user_question）、进入实质工作时间（首次 ask→首个非治理工具调用或轮结束，含 endpoint 判别）、token 分项（in/cache/out，累计请求量口径）、工具时长分布（按名聚合 count/total/max/avg）、LLM vs 工具时间占比与 labeled residual、ask_user_question 挂起（用户等待）单列；报告内嵌 `calibration` 口径披露（审计报告 §4：原始时间戳差值不加工、LLM 窗口内 TTFT/解码不可分离、残差语义）
- **口径**：`user/message` 无 turn 字段按事件序归属当前 turn（EVD-1071/审计 §2）；治理工具按名分类仅 `ask_user_question`+`skill`（声明式常量，通用工具按名不可分类、计入实质工作候选——已在 calibration 披露）
- **安全边界**：对 sessions root 纯只读（rglob + 读字节）；zstandard 缺失 → 清晰报错 exit 1，不静默降级；模块 import 期 stdlib-only（引擎冷启动面 +1），zstandard 懒加载
- **依赖**：zstandard（可选运行时依赖，缺失 fail-closed——依赖登记由 Coordinator 决策，未修改 requirements/pyproject）
- **验收面（`--ttfa-acceptance`，FEAT-040 / RISK-055 一键复验路径）**：追加成对 TTFA+TTW 验收块——阈值常量在代码（`TTFA_ACCEPTANCE_P50_MS = 25000` / `TTFA_ACCEPTANCE_P95_MS = 45000` / `TTFA_ACCEPTANCE_MIN_TURNS = 3`），采样口径与 `totals.ttfa_ms` 同一全体（DEC-207① 要求的同快照口径，与 EVD-1073/RISK-052 基线可直接对比）；`TTW` 逐行配对（首次 ask → 首个非治理工具 | 轮结束），因为单看 TTFA 可以用"更早发问"买分。verdict ∈ `PASS` / `FAIL` / `PENDING`——样本 < 3 时 **PENDING 而非绿**：机制未跑就宣称达标正是 AUDIT-154 点名的度量诚实性问题。**一键命令**（在新会话跑过新协议后执行）：
  `python <plugin_home>/infra/verify_workflow.py governance-cost-report --sessions-root "$env:DSH_SESSIONS_ROOT" --workspace project_management_workflow --ttfa-acceptance --format text`
- **被以下子工作流使用**：架构、开发、测试、维护（FEAT-033/034/039 消费其指标；RISK-055 复验）

### TOOL-054：工作单元启动、恢复和门禁

- `governance-bootstrap [--budget-ms N] [--format json|text] [--profile lite|standard|strict]` 在项目根只读运行。`governance-bootstrap/4` 返回 `resolve`、当前 `loops`、任务、风险、近期决策、建议和延期项，并新增 `governance`（治理目录缺失时显式 `governance_missing` + message/remedy）、`index`（只读索引状态：missing/fresh/stale/corrupt/busy/pending_rebuild 等，不建库不刷新、不含路径）与 `active_index`（活跃单元紧凑索引，会话与待裁决优先；超 8 KB 先压缩待裁决行为 `compact` 再截断，披露 `truncated`/`total`/`omitted`/`omitted_pending_verdict`/`omitted_session_count` 与读取入口）。`loops` 与既有字段不变；JSON 紧凑输出 payload ≤8,190 B（LF/CRLF 原始 stdout ≤8,192 B）。未初始化、数据损坏和已有阻塞分别呈现。详情用 `loop status [--unit <id>] [--json]` 核对；可选 `loop status --brief` 返回 ≤2,500 B 的文本或 `--brief --json` 紧凑 JSON，默认输出逐字节不变。
- `loop start --unit <id> --intent "<用户原话>" --goal "<目标>" --acceptance "<复验操作>" --tier <setup|inner|middle|outer>` 建立工作单元。已受理的工作沿用立项依据，DSH 已绑定的目标沿原生契约继续。首次立项显式指定 `--tier setup --gate G1`，子项用 `--parent`，发布用 `--release-version`。
- `loop learn --unit <id> --id <记录ID> --kind decision --observation "<实测结果>" --action "<选定的做法>" --validation "<如何复验>" --evidence <项目相对路径>` 保留本轮取舍，再按原验收操作检验成品。交付反馈可用同一命令加 `--kind opportunity` 记录建议和成功条件。选定后用 `loop start --unit <新单元> --tier <层级> --after <已完成单元> --from-learning <机会ID>` 开始后继工作。
- 可重放的局部修复可在 `loop start` 同时提供 `--check-command`（参数数组）和 `--expect-output`。`loop verify --unit <id> [--timeout <秒>]` 从项目根执行操作，要求退出码为零、完整 UTF-8 标准输出与预期相符。LF 与 CRLF 等价，末尾可有一个换行；其余空格和额外内容参与比较。复杂检查可用项目断言命令验证结果，将日志发往标准错误，仅将预期结果写到标准输出。显式 `--timeout` 值没有上限；未传时兜底 1800 秒（只在不传时生效）；超过 120 秒只在观察记录与进度摘要披露「仍在运行、已用时 X」，不判失败；到兜底值或给定值才判超时。
- 操作者用 `loop step --unit <id> --phase act|observe|reflect` 记录当前尝试。独立审查者用 `review-record` 登记工件和裁决。待用户决定时，`review-record --result BLOCKED --awaiting-user` 保留本次匹配的未清复审义务。使用 `loop gate --unit <id> --gate <Gx> --review <review-id>` 消费对应回执，得到允许的动作或返工原因。参见 [运行协议](../core/lifecycle.md)。
- `loop budget` 读取或调整项目各层级的在制品（WIP）预算，输出 JSON。不带参数时只读，返回 `path`、各层级 `budgets`（`effective_budget` 与 `budget_source`，后者取 `default` 或 `project`）、`diagnostics` 和变更 `history`。用重复的 `--set <tier>=<count>`（层级为 setup|inner|middle|outer，数量为非负整数）设置项目覆盖，用重复的 `--reset <tier>` 恢复默认；这两类改动必须同时给出非空的 `--actor` 与 `--reason`，成功时另返回 `changed: true` 与 `receipt`（`change_id`、`at`、`actor`、`reason`、`changes`），没有实际变化时返回 `changed: false`。准入语义：预算来源为默认线时，到达或超出预算只披露并放行；项目覆盖或调用方显式传入的预算仍按限额拒绝（FIX-708 R7；DEC-638、DEC-639、DEC-640、P11）。
- 超过 bootstrap 的时间预算会保留 `deferred` 项。`resolve.resolved_root_ok` 为假时先处理根路径诊断。

#### question-batch 提问单

`governance-bootstrap --format json` 汇总待裁决事项。`check-governance --scope full` 中的 Check 43 检查冻结题面、等待时限、暂行假设和决定回指。Check 44（Citation Origin）检查新增 DEC / REVIEW / 收尾 EVD 账本行的引用原件文法与指纹（0.105.0 D6 起 FAIL 姿态：2027-01-01 之后 FAIL 窗口违规计 issue；2026-12-31 之后至 2027-01-01 的 WARN 窗口行只披露不计数；`--quick` 跳过；class B 按 release scope 收窄）。按 DEC-713，DEC 行只扫描内容/依据两格（决定人列不算引用），REVIEW 与收尾 EVD 行只扫描描述/依据/证据位置三格（任务列、本行编号与机器元数据不算引用）；仅已知治理记录编号族（DEC/EVD/REVIEW/RISK/FEAT/FIX/REL/MAINT/AUDIT/DOC/TRIAGE/RECO/DESIGN/REQ/VAL/QA/TOOL/Q/ADR 等）的裸提报 `bare_id`，`SHA-256`/`UTF-8`/`K-1` 等非记录 token 不计；机器写入 REVIEW 行按报告路径与 `report_sha256` 12 位前缀校验报告原件（成功计 passed 引用，缺失报 `object_missing`、前缀不符报 `report_sha256_mismatch`），其报告路径、review 文件名与 pins 不作为 `bare_id`，描述/依据正文中的裸提仍报。 Check 45（External Evidence Body Existence & Fingerprint）检查 EVD 账本热表与归档里带外置正文指针的行：逐条核对 `.governance/` 下正文文件存在且整文件 SHA-256 与行内指纹一致；晚于 2026-12-31 的新增行违规计 issue 并 FAIL，历史行只披露；`materials/*/artifacts/` 下无引用正文文件只报 WARN（逆向核对，不删除）；quick 面保留，class B 按 release scope 收窄。Check 46（Closeout Consistency，FEAT-154 / D8）只对 `>=0.105.0` 且收尾已开始（收尾回执/清理回执/目标对照记录存在，或收尾清单 `closeout_started:true`）的版本生效，开发期仅清单或无材料时 NOT_APPLICABLE；生效后核对 (a) 收尾回执提交号与步骤 1 合并提交 SHA 一致（只读记录，不实时比较本地/远端主干）、(b) 登记临时分支残留 0 且未合入已登记去向、(c) 登记临时路径残留 0、(d) 目标对照记录存在且读数可回溯到材料路径与整文件 SHA-256，并列出硬排除内本轮临时文件（只列清单、不删除）；**阻断收尾、不阻断发布签核**（class C，发布门内计数归零）。

以项目为根运行 `verify_workflow.py --project-root <项目> question-batch <动作>`。输出为 JSON；成功退出 0，拒绝退出 2。提问单草稿是 UTF-8 JSON，用 `--sheet <文件>` 指定，省略或传 `-` 时读标准输入。相对文件路径从项目根解析。

| 动作 | 操作与回读 |
|---|---|
| `check`、`new` | 检查草稿，或登记并冻结题面。专名可用重复的 `--allow-term` 明确放行。登记返回事项编号及带专名说明的题面。 |
| `ask --id Q-0001` | 核对冻结题面，返回主持人可发出的题面及归属。重复 `--id` 合并一次提问。用户明确要求重问时加 `--user-requested`。 |
| `revise --id Q-0001 --sheet 修改.json` | 重新冻结题面；改写后仍走同一套机检。新增专名随本次改写冻结。 |
| `record answered --id Q-0001 --raw-reply-file 原文.txt --answers 逐问.json` | 保存宿主原文与逐问结果。逐问文件以问号为键，值为选项、自填内容或 null。一次问出多个事项用 `record batch --records 事项结果.json --raw-reply-file 原文.txt`，每项含 id、result 及对应答案。 |
| `record provisional --id Q-0001` | 需同时给出 `--assumption`、`--basis`、`--reversibility`、`--validation`、`--rollback` 五个字段，可选带一个关联决定或证据编号。其他处置见 `record --help`。 |
| `list --json` | 按首次登记时间列出事项、阻断标记及超出等待时间仍无结果的标记。用 `--state` 筛选。 |

所有提问单同一套机检（结构、说明、推荐项、术语、`why_user`、维持现状降披露），在 `new`/`revise` 时执行；逐问复核不再作为发问前置（DEC-640），不带逐问依据的旧复核登记仍返回取消（`question_review_cancelled`）。需要登记设计复核回执时，用 `record` 的 `review` 子动作并附 `--bases <FILE>` 或 `--bases-json <JSON>`：逐问依据以问号键控，每问含 `decision`（去掉术语后定的是什么）与 `internal_terms`（需要内部背景才能懂的词句列表，可为空）；缺依据或格式不符的回执被拒绝（`question_review_invalid`），既有旧格式回执仍可读。机检只核对结构、字段与封闭词表，「只有用户能裁决」的实质判断没有机器保障，输出统一标 `guarantee=self_only`，不得表述为机器能判断只有用户能裁决。

### TOOL-055：注入面体积预算门禁（FEAT-039 / AUDIT-154 切片 A-8）

- **文件**：`infra/checks/injection_budget.py`（`check_injection_budget` / `load_injection_surface` / `estimate_surface_tokens` / `cmd_check_injection_budget`——handler 在 leaf，`infra/verify_workflow.py` 只做 dispatch 接线 + Check 33 内联同报；`check-injection-contract` 同块扩展）；`infra/tests/test_verify_workflow.py::Feat039InjectionBudgetTests`
- **子命令**：`check-injection-budget [--budget-tokens N] [--profile lightweight|standard|strict] [--format text|json] [--fail-on-issues]`
- **输入（实际加载集合，多文件求和——非单文件，拆分文件不能绕过预算）**：
  - `resident` 层：persona（`agent-presets/governance/persona.md.template` 的治理正文；宿主自有前缀由所选基础预设提供）+ 入口模板（`commands/governance-init.md` Step 7 按 `--profile` 选 canonical 模板）+ 次要入口薄指针（secondary-thin 模板，双入口工作区才在场）+ `agent-instructions`（`adapters/dsh/AGENTS.md.template` 整文件）；
  - `skill` / `command` 层（按需加载，单独计量，**不并入 resident**）：`skills/software-project-governance/SKILL.md`（**独立预算 16,000 tok**——FEAT-052，tier 聚合与 surface 行按各自预算线判定超限，实测基线 14,456）、`/governance` 命令入口默认载荷（FEAT-038 路由层——拆出的场景/说明文件不在默认注入面，故不计入）。
  - 口径说明：入口面按 **canonical 模板**定价（不是某个工作区的入口文件），因此改一份工作区的入口文件不会移动这个门禁；活体工作区入口由 `check-entry-bootstrap-sync` 守护。**块边界不在此处重实现**——切片直接委托 `sync_entry_projection`（生成平台入口文件的同一权威：标签 → 区块内**最后一个**裸围栏，嵌套围栏不截断），故定价数字与注入文本不会分叉（R1/FEAT-039：私有切片规则曾把薄指针模板后的规格说明文字计入，并保留 markdown 围栏标记）。
- **输出**：分项表（surface / tier / bytes / chars / CJK / 预算价 token / DSH host 价 token / 状态 / `sha256[:16]` 内容指纹——**漂移锚**：等长改写不改变 token 数，指纹可检）+ 三层 TOTAL + 全域诊断 TOTAL + tokenizer 口径 + "Tier budgets" 逐层预算线行（FEAT-052）+ "Over budget — gated / report-only" 两行口径 + tool-return 面登记行；`--format json` 输出机读 payload（含每面 `sha256_16`、`tokenizer` 口径字段与 `verdict`）
- **tokenizer 口径（文档化假设——不引外部 tokenizer 依赖）**：CJK 字符 = 1 token；ASCII = `ceil(chars/4)`（与 DSH host `@deepseek-ai/dsh-token-meter` 的 `CHARS_PER_TOKEN = 4` 同率）；其他字符 = `ceil(chars*2/5)`。`tokens_host` 一列同时给出纯 `ceil(chars/4)` 口径便于与宿主自身计数对照。Han 文本在真实 BPE 下 ≈1 token/字符，按宿主 4 字符/token 定价会低估 3-4 倍——这正是预算要覆盖的语料。
- **预算与裁决**：`--budget-tokens` 默认 6200（**resident hard 硬门**，FEAT-050/DEC-211③ 自切片 A 放宽档翻转；arch 最终目标 4K）。`BUDGET_TIER_POLICY` 逐层声明 gate 姿态与预算线：`resident` = hard（EVD-1104 瘦身后三 profile 4,216/5,694/5,966 全 ≤6,000——slice-A 放宽窗已关闭，超限即 issue + FAIL，未来增长 fail-closed）、`skill` = report-only + **独立预算线 16,000**（FEAT-052 数据字段化——policy 行显式 `budget_tokens` 字段，tier 聚合/surface 行/报告按该线判定与呈现，实测 14,456 在线内；姿态不翻硬门，翻硬为 0.86.0+ 候选经 FEAT-047 BaselineMetadata 承载）、`command` = report-only（无独立数值——实测 3,466 tok 远低于 resident 线，无实证需求；无 `budget_tokens` 字段的 tier 沿用 resident 线）。verdict ∈ `PASS` / `ADVISORY` / `FAIL`（当前策略表无 advisory 档，ADVISORY 分支为数据驱动保留臂）；**裁决只由 gated 档决定**——报告与 Check 33 显式分列 "gated over"（动裁决）与 "report-only over"（仅测量）+ "Tier budgets" 逐层预算线行（FEAT-052），不混称 over-budget（P2-1）；`BUDGET_TIER_POLICY` 缺 `resident` 行时输出显式 issue + FAIL，不是 `KeyError`（fail-closed）。任一 canonical 源解析失败（文件缺失/锚点损坏/切片越界/canonical 源不可解析）→ 显式 issue + `FAIL`（fail-closed，绝不静默记 0）。
- **tool-return 预算面（登记，不重实现）**：FEAT-033 的 `bootstrap_aggregate.MAX_JSON_BYTES = 8192` 由 `check_tool_return_budget` 断言（常量值 + `_enforce_projection_budget` 存在），预算被悄悄放宽会在本门禁报 issue。
- **CI 接线（不新建 CI 系统——复用既有 check 面）**：① 每次 commit/PR 走既有 `governance` hook 与 `check-governance` 聚合（Check 33 段内已内联体积分项与 ADVISORY 行）；② 需要在流水线里单独取退出码时用 `python skills/software-project-governance/infra/verify_workflow.py check-injection-budget --fail-on-issues`（FAIL → exit 1；ADVISORY → exit 0）；③ 机读断言用 `--format json` 的 `verdict` / `tiers` 字段。zstandard 依赖面：FEAT-032 的 zstd fixture 测试在依赖缺失时**显式 FAIL**（`test_governance_cost.py::Feat039ZstandardDependencyAssertionTests`，提示 `pip install zstandard`），不再静默 skip（DEC-205②）。
- **边界**：只测量与裁决，不修改任何被测量文件、不写 `.governance/`、不执行 git；不替代 `check-injection-contract`（锚点存在性）与 `check-entry-bootstrap-sync`（投影一致性）——三者互补：注入面**在不在** / **一致不一致** / **贵不贵**。
- **规则卡片投影（FEAT-151 / D5——`check-injection-contract` 同块扩展，设计 §7.3「单一权威与生成投影」）**：规则以 `core/rules/<card>.md` 为单一权威源（锚点块 `<!-- spg-rule:<anchor> -->`…`<!-- /spg-rule -->`，一张卡片一条规则或一个互斥场景），`core/rules/projections.json` 记录「投影槽位 → 卡片 + 锚点」且是槽位的完整盘点；生成器 `infra/sync_rule_projection.py` 把锚点块**逐字**写进注入面的 `<!-- spg-projected:<card>/<anchor> -->` 槽位——SKILL.md、governance.md、overview.md、persona 模板直接写入，CLAUDE.md / AGENTS.md 经 `commands/governance-init.md` 模板槽位 + `sync_entry_projection` 渲染到达（不双写，否则下次入口再生会覆盖）。作者工作流：改卡片一处 → `python skills/software-project-governance/infra/sync_rule_projection.py --write`（不带开关即只读检查，没有 `--check` 开关）→ `verify_workflow.py release-projection --write` 再生 e2e 镜像（`project/e2e-test-project/**` 下的 SKILL.md / governance.md / overview.md / governance-init.md 是字节镜像，由 `check-projection-sync` 守护，生成器不写它们）→ `check-injection-contract`（锚点存在性与投影一致性合并报出，Check 33 同覆盖；独立子命令可调用，设计 §11.2 第 6 条已核实）→ 卡片与生成物同一提交。检查失效关闭：槽位缺失 / 数量与清单不符 / 孤立 / 未闭合或嵌套、内容漂移（报首个不一致行）、槽外手抄（E2「0 组，全部为生成投影」：手抄索引取**全部卡片的全部锚点块**，不只取当前文件投影的块；扫描面 = 全部清单 target + 产品树的 `*.md` / `*.md.template`（`skills/`、`commands/`、`agents/`、`adapters/`、`agent-presets/` 与三个插件目录——已发行规则 reference、宿主模板、阶段技能都在内）；不在扫描面的是卡片自身、`tests` / `fixtures`、治理记录与设计文档、渲染出的入口文件（`check-entry-bootstrap-sync` 守护）与 e2e 镜像（`check-projection-sync` 守护）；清单 target 之外出现的槽位标记按孤儿处理）、`governance-init.md` 槽位落在 Step 7 模板围栏之外；写入器只在纯漂移时写、幂等、保留目标 EOL，遇结构性问题拒绝写入；`--write` 随后再生两个入口根的入口文件（`--no-entry-sync` 跳过）。常驻清单 K-1..K-5 的锚点（`项目质量原则` / `resolved_root_ok` / `新授权` / `发布须有用户授权` / `真实环境` / `逐条上报`）登记在 `INJECTION_CONTRACT_ANCHORS`（含 `commands/governance-init.md` 与 persona/dsh），按四个渲染模板（lightweight / standard / strict / secondary-thin）逐一断言；K-6 以 D6 前锚点基线做超集断言。桥接函数 `rule_projection_status` 只对既无清单也无规则目录的根报 `skipped`（注入面夹具只拷锚点面）；只要有清单或规则目录之一而卡片缺失、清单损坏或卡片无人投影，一律按结构性问题 FAIL（审查 R0 P2-1）。测试：`infra/tests/test_rule_projection.py`、`test_windows_d5.py`。
- **场景卡片与常驻清单（FEAT-152 / D6，设计 §7.3）**：`core/cards/` 由 `infra/sync_scenario_cards.py` 按互斥场景从 `behavior-protocol.md` 与 `infra/TOOLS.md` 逐字生成（当前 127 张，单卡 ≤2,000 tok）；查卡用 `infra/governance_card.py` / `verify_workflow.py governance-card <M 编号|TOOL 编号|关键词>`，单次返回 ≤4,096 B。`check-injection-budget` 同报 card budget（≤2,000 tok/卡、≤4,096 B/返回）与常驻不可裁剪清单 K-1..K-6 下限（`RESIDENT_CHECKLIST`，缺失即 FAIL）；`check-injection-contract` 断言 K-1..K-6 锚点并与 D6 前锚点基线做超集比对（删锚即 FAIL）。测试：`test_scenario_cards.py`、`test_governance_card.py`、`test_d6_resident_checklist.py`、`test_windows_d6.py`。
- **被以下子工作流使用**：架构、开发、测试、发布、维护

### TOOL-056：行为灰度开关 / legacy 回退通道（FEAT-040 / AUDIT-154 切片 A-9）

- **文件**：`infra/behavior_profile.py`（核心模块，stdlib-only leaf）、`infra/tests/test_behavior_profile.py`；引擎面零改动（`governance-bootstrap` 的 `behavior` 面由 `infra/bootstrap_aggregate.py` 承载——ArchGuard R1/R4/R5 不动）
- **调用形态**：无独立子命令。判定入口 = `governance-bootstrap --format json` 的 `behavior` 面（`profile`/`source`/`env_var`/`plan_tracker_key`/`reverted`/`invariants`/`invalid`）+ `--format text` 的 `behavior:` 行；legacy 生效时回退提示置于 `next_actions` **首位**（不可被 5 条上限挤掉）
- **输入（两臂 + 默认）**：会话级环境变量 `GOVERNANCE_LEGACY_BEHAVIOR`（`1/true/yes/on/legacy` → legacy；`0/false/no/off/modern` → modern）> 项目级 plan-tracker `## 项目配置` 的 `- **behavior_profile**: legacy|modern` > 默认 `modern`
- **回退范围（`LEGACY_REVERTS`，**只回退性能/编排行为**）**：FEAT-034 快路径→六段读取；FEAT-034 首次交互前置→深检先行；FEAT-036 ≤8 字段默认视图→完整快照契约；FEAT-038 Scenario 按需→预加载。每条带 `class` 字段，`ALLOWED_REVERT_CLASSES = {performance}`
- **安全硬边界（`SAFETY_INVARIANTS`，legacy 一律不回退）**：升级确认门（FEAT-035，确认前零写操作）/ 异常不隐藏 / fail-closed（`resolved_root_ok == false` 即停）/ 真实环境防护（M7.7 三选一）/ 复审必达（M7.4）
- **机检契约**：`revert_contract_issues()` 断言 (1) 回退表只允许 `performance` 类；(2) 回退表与安全不变量不得共享 FEAT（FEAT-035 只出现在不变量侧）；(3) 每个不变量带非空协议 marker；(4) 面/id 唯一。守护测试除「真实表干净」外**注入违规**验证 checker 真的会失败（净表断言无法证明 checker 有效）
- **非干扰契约（守护测试）**：同一宿主树下 modern/legacy 两次 `governance-bootstrap` payload 除 `behavior` 与回退 next_action 外**逐面相等**——`health` 仍为 `deferred`（不借绿），`resolve`（fail-closed 权威）不变，治理面无缺失
- **发布面**：六个注入面必须携带 `行为灰度开关` 标记（canonical Step 7 四个模板 + 路由层 + bootstrap 说明 + SKILL.md + DSH 模板 + persona），由 `test_behavior_profile.py::PublicationTests` 守护；薄指针上限（≤40 行/≤3KB）由 `check-entry-bootstrap-sync` 守护
- **边界**：只读纯函数（AST 守护：仅 `os`/`re` 导入、零写调用）；不 import `verify_workflow`（ArchGuard R2/R6）；不做用户提示、不写 `.governance/`
- **被以下子工作流使用**：全部阶段（每会话 bootstrap 生效面）；发布/维护（回退通道可用性验收）

### TOOL-057：Governance Write Guard（直写路径守卫 + 行族对账 + 违规持久状态机，FEAT-011 / FEAT-057 / FEAT-060）

- **文件**：`infra/verify_workflow.py`（`check_governance_write_shapes` + `cmd_governance_write_guard` + face 5 对账/判定函数）+ `infra/write_guard_state.py`（FEAT-060 违规持久状态机 + 消费权台账 + ops 可恢复消费事务——实现实体模块，引擎文件仅保留薄接线，RISK-039 thin-entry 纪律；FIX-381 triage 勘误惯例：锁面按实现实体扩展并披露）
- **子命令**：`governance-write-guard`（post-commit hook Step 4b 自动接线，30s 超时预算；亦可手动复跑）
- **检查面（5 面）**：面 1 plan-tracker 任务行形状（AUDIT-149 §4 M1 两签名）；面 2 evidence-log 机器行族 TRIAGE/RECO 列数 + ID 格式（DEC-168 行族权威）；面 3 agent-locks.json schema（复用 Check 26）；面 4 execution-packets.json 结构（复用 Check 18c 字段表）；面 5 **受管行族对账**（FEAT-057，WARN 姿态）
- **面 5 对账范围**：evidence-log EVD/REVIEW 行、decision-log DEC 行、plan-tracker 任务行（状态列 = 末单元格，写入器 schema）、`.governance/*.ops.jsonl` receipt 台账；凭证判据消费写入器自有形状——governance-store `机器写入：governance-store` 标记（evidence-append/decision-append）、`checks.review_domain.REVIEW_MACHINE_ROW_MARKER`（Check 30c V7 权威）、`task_row_update.STATUS_CELL_OP_SUFFIX_PATTERN`（`〔op-<32hex>〕` 状态锚，末单元格端锚定）、receipt 行 `operation_id`；guard 测试将判据绑定到写入器实建行（标记漂移测试先红）
- **状态基线（新增工件，非修复）**：`.governance/.write-guard-state.json`（schema_version=1；每受管面存 sha256 快路径 + 行级 digest 多重集）。首跑建立基线——存量手写行属历史事实不追溯（amnesty 零 WARN）；此后每轮对账「自上轮以来的行级差分」，改写/新增行无机器凭证 → `unattributed_row_change` WARN（响亮披露 + 写入器指引，退出码不变）；行删除不追溯（归档迁移合法机器面）；TRIAGE/RECO 不做标记判定（写入器先于标记纪律，列数契约已覆盖——Check 30c V7 分类先例）；`governance-store-ops.json`（JSON 文档账本）不做行 diff（BT-4 邻域，后切片）
- **违规持久状态机（FEAT-060，0.88.0 B1——DEC-224 双约束 + arch Q2）**：CLI 路径检测到的 `unattributed_row_change` 额外持久化进 `.governance/.write-guard-violations.json`（守卫自身工件，健康宿主零足迹）——12 规范字段（violation_id/family/object_id/before_hash/after_hash/workflow_run_id/hook_identity/first_seen/occurrence/status〔open/consumed/superseded〕/grant_id/consumption_event）+ 寻址字段（type/file/line/snapshot/session_id/last_seen/escalated/notes）；六规则（观测≠接受/WARN 不改基线〔机制面=基线写入对违规状态零权力；字面「WARN 不前移对账基线」属 FEAT-064 BLOCK 翻转〕/同会话二次独立触发升级〔`GOVERNANCE_SESSION_ID` 注入，未注入保守不升〕/跨会话保留/hook 消费权预授予+单次原子消费/台账损坏不吸收不前移）；消费权闭集注册表（`CONSUMER_REGISTRY`，当前唯一消费者 = guard CLI——post-commit hook 经 CLI 消费，hook 不直接消费）；**消费 + 基线更新走 ops 可恢复事务**（journal `pending_txn` + 世界判定 resume——崩溃仅留 journal 残留，无半状态；实现复用 governance_store `_TargetLock`/`_atomic_write_bytes` 单源；plain 推进与事务/恢复共用同一状态文件锁——P1-1 review-FEAT-060-R0：锁竞争让行披露 `row_family_state_lock_busy`，窗口保持开放复跑重推）。
- **WARN→BLOCK 升级（FEAT-064，0.88.0 D1——分族 BLOCK 激活机制交付）**：DEC-224 五族以 FEAT-049 写入器契约注册表为枚举基线**逐族裁定**（裁定表 = `write_guard_state.FAMILY_RULING_DECLARATION`，逐族含写入器与覆盖理由）：**evidence / review / decision / ops_ledger 裁定 BLOCK**（合法写路径全部经写入器——decision 族双后端论证：MD 权威行携标记，JSON 权威经 md 投影逐字重放行摘要恒等）；**task_status 留 WARN 后置**（📋/⏳ 建行/激活面存在合法手工路径——先补机录激活路径或入豁免台账再 BLOCK，0.89+ 出槽）。**交付 = 机制 + 测试；真实翻转（上线动作）由 Coordinator 裁定执行**——出厂默认全 WARN（无姿态配置 = 行为字节恒等；配置损坏 fail-safe 全 WARN + 响亮披露）。姿态工件 `.governance/.write-guard-posture.json`（guard 自身工件，仅 CLI 管理模式写入，含 history 审计）；管理模式：`--activate-block FAMILIES`（需 --reason/--authorized-by）/ `--deactivate-block`（B-12 族级 flag 回 WARN 的审计通道）/ `--show-posture`。BLOCK 激活后：该族未归属行变更 = BLOCK 级 issue（face 5 FAIL、exit 1——守卫为写后执法，能阻断工作流 ≠ 阻止文件被修改，措辞如实）+ 该面基线**保持前像**（R2 BLOCK 翻转：不吸收不前移，仅消费事务收口——DEC-236 ① 兑现）；唯一合法解锁 = 写入器补机器凭证 → 复跑自动消费。**break-glass 恢复通道**：`--break-grant`（限定留痕 = 对象 --families / 操作者 --authorized-by / 理由 --reason / 有效期 --ttl-hours / 次数 --max-uses；同一时刻一个窗口；无 BLOCK 激活时拒绝授予）——窗口内 scoped 族 BLOCK 降级为响亮 WARN 披露（违规照记 open、基线保持钳制——窗口是披露通道非豁免），**每次 guard CLI 运行记 use 审计事件入台账（不可静默）**；用满/过期即惰化 + 响亮披露；`--break-clear` 移入 `break_glass_history`（审计保留）。FEAT-060 遗留三件随本票兑现：hook_identity 消费不覆写（P2-1）/ A-B-A 会话序升级定案 = 会话累计触发计数 `session_triggers`（P2-2）/ `--session-id` 显式会话身份接线（优先于 GOVERNANCE_SESSION_ID）
- **锁外披露先例**：本守卫不要求 file_lock/agent-locks 在场即可运行（锁缺席不 SKIP 不 FAIL）——对账面以状态基线差分为准，不依赖锁状态；hook ✅ 行后 WARN-gated 计数披露行（`write-guard: N WARN(s) —— run governance-write-guard for details`，N>0 才现——详情需复跑 guard 查看）
- **安全边界**：守卫只检不改——治理记录零写入零改写（faces 1-4 原契约不变）；唯一落盘工件是状态基线文件与违规台账（均为守卫自身工件，非修复），且仅在 CLI 路径（probe 调用——contract-matrix representative 提取/聚合读/测试——零写入、不消费对账窗口、不建台账）；SKIPPED 面 = 产物缺席非缺陷；faces 1-4 非 UTF-8 fail-closed（FIX-333），面 5 不可读面 WARN 披露后跳过
- **发版管线自举面（FIX-383，0.88.0 B2——rollback §8 #7 ⑩拆票之一）**：`write-guard-bootstrap` 子命令——版本切换期发布链（M-1~M-8）依赖的检查器自身状态工件的自举恢复。**converge 模式**（默认）= 一次 guard persist 路径运行（基线 regen/推进 + FEAT-060 三分支查世界事务 resume + 违规重检测/资格消费）+ 收敛后世界判定——只写守卫自身工件，治理记录零写入；未收敛 → 结构化 `manual_intervention` 拒绝 + exit 1（响亮阻断，不静默吸收）。**`--check-only` 模式** = 只读世界判定（五检查：`guard_state_current` 基线在场且 schema 当前 / `row_families_clean` probe 面零问题〔零写入零消费〕/ `violation_ledger_healthy` 台账健康〔R6 损坏不吸收〕/ `no_pending_txn` 待完成消费事务为空 / `ledger_no_drift` 无行号漂移 open 记录——账本行号漂移 = open 违规登记内容摘要不再命中其登记身份；不可判定面缺席记录按资格规则消费，其余 R1/R4 保持 open 响亮）——发布窗口 preflight/审计面 + closure-chain 自举链 `release-window-bootstrap` 的效果探针（FIX-383：查世界不信日志，中断后重入零人工修复）。退出码：0 收敛 / 1 未收敛
- **被以下子工作流使用**：全部阶段（Coordinator 直写后复跑）；CI/CD（post-commit hook 自动面板）；发布（M-1~M-8 版本切换期自举——closure-chain `release-window-bootstrap` 链承载）



### TOOL-057a：证据更正入口（`evidence-append --corrects`，FIX-665 / DEC-558）

- **命令**：`evidence-append ... --corrects EVD-<编号>`（一个选项，不是新子命令；`schema v1` 不变，关系写在机器标记尾部 `；corrects=EVD-<n>）`）。一次只接受一个 `--corrects`，不接受逗号列表；与 `--review-record` 不可同用。
- **目标校验（真实写入与 `--dry-run` 共用同一函数）**：目标必须存在于主账热账、只出现一次、为 10 列机器布局、与更正行同任务、被检查 17 选中（任务活跃或类型为 `影响分析`），且当前判定为缺用户影响的 `FAIL`。目标不存在 / 已归档 / 重复 / 9 列 / 跨任务 / 未选中 / 非 FAIL 一律 `cross_record_violation`，写入前拒绝、零字节、操作账本不变。`--corrects` 只支持 10 列主账机器行；9 列手写目标不支持。
- **段落要求**：被检查 17 选中的行缺 `用户影响：` 段落即拒写并给补写指引；完成态任务的历史豁免行除外（写侧与读侧同源）。非活跃/完成态任务的产品行仍接受。
- **更正行自身**：必须被检查 17 选中且按读侧同一判定函数为 PASS/WARN；否则 `schema_violation`。推荐写法：`--type 影响分析` + `.governance/` 证据位置（避免被检查 21/22 当作产品执行证据）。
- **读侧披露**：被更正且原判 FAIL 的行显示 `[CORRECTED] ... 更正于 <EVD>；原判 <原因>`，不置失败；无效更正输出 `[WARN] <更正行>: 更正无效（<原因>，目标 <EVD>），未改变任何判定`，原因取值为 `target-not-FAIL`（目标非 FAIL）、`target-not-judged`（目标被更晚的非更正行取代）、`target-not-selected`（目标属于完成态任务的历史豁免行）、`target-ambiguous`（目标 ID 同任务重复，无法确定对象，fail-closed）。`corrected` / `correction_issues` 两个结果键仅在非空时出现；均不影响 `pass` 与退出码。
- **P0 角色标记口径（检查 20）**：不要为绕过检查无条件添加 `Analyst:`/`Architect:` 文本；只有该角色真实参与时才写，或把 `--actor` 设为含该角色的值（不编造参与事实）。
- **归档**：更正行与目标同批迁移；目标被保留热账而更正行本可迁移时，分类结果钉住为 `correction_target_stays_hot`（允许悬空更正，不允许单独迁走更正行）。钉住取格与读侧共用 code-span 感知的行读取器（反引号内的 `|` 不会截断事实依据格）。
- **本仓验收记录（0.103.1，FIX-665）**：临时副本演练使用 `--task REL-111 --corrects EVD-2753`，回执 `row_id=EVD-2901`，检查 17 entries 6→7、EVD-2753 由 FAIL 变 CORRECTED、EVD-2875 仍 PASS、目标行逐字节不变。



### TOOL-058：审查到限换路径接口（goal-bridge 路径线 / evidence-append 任务线，FIX-690）

- **目标线登记**（仅在目标桥可用时：本任务绑定了运行中的目标工件且目标桥开着；审查线到限且不管有无标记都走目标线；桥关闭、无可用目标工件、或审查线未到限走任务级）：`goal-bridge --action path-switch --goal <goal-id> --line-key <task>:<gate> --path-id <path-id> --switch-type <menu-id> --idea "<idea>" --unresolved-findings "<unresolved finding>" --stagnation-evidence "trigger_id=<trigger-id> trigger_review=<REVIEW-{task}-R{n}>"`。`--unresolved-findings` 必填；换法类型取 `goal-bridge --action thresholds --text` 的 `switch_menu`；线级记录写 `line_paths[<line_key>][]`、`line_pending`/`line_parked`。有标记且与到限轮一致时 `trigger_id` 与 `trigger_review` 用 `line_pending` 的真实值；确实无标记时省略 `trigger_id=`，只带实际到限轮的回执，由目标桥按账本核实；标记指向旧的一轮（过期）时同样只带到限轮回执、省略 `trigger_id=`，不要求先查状态，也不要填旧标记的触发号——登记入口会自己按账本重算并刷新标记、写入触发号。
- **整目标登记**（预算或停滞触发，不带线号与触发轮）：`goal-bridge --action path-switch --goal <goal-id> --path-id <path-id> --switch-type <menu-id> --idea "<idea>" --unresolved-findings "<unresolved finding>" --stagnation-evidence "trigger_id=<trigger-id>"`。`switch_pending` 时触发号取 `pending_switch.trigger_id`；`PARKED` 时取 `handoff.trigger_id`，并在 `--stagnation-evidence` 中写明新的 `DEC-<n>` 或 `EVD-<n>`。
- **任务级登记**：`evidence-append --type 换路径 --task <task-id> --description "<change note; 目标对齐：<at least 30 chars>>" --basis "<fact basis>" --artifacts <artifacts> --path-trigger-id <trigger-id> --path-trigger-review <REVIEW-{task}-R{n}> --path-switch-type <menu-id> --path-unresolved-findings "<unresolved finding>" --path-line record_only`。`--task`、`--description`、`--basis`、`--artifacts` 四项是 `evidence-append` 的基础必填字段（`--description` 内的 `目标对齐：` 后不少于 30 字；`--description` 带「用户影响：」段落时该段落须过登记入口的同一校验），`--actor` 有默认值 `governance-store`（具名操作者另行指定），五个 `--path-*` 参数在 `--type 换路径` 时全部必填，走与目标线同一个校验函数；机器标记写在事实依据格的机器尾。任务级线没有机器签发的触发号：`--path-trigger-id` 的形状为 `[A-Za-z0-9][A-Za-z0-9._:-]*`，可直接用该审查线最近一轮的审查回执编号（如 `REVIEW-{task}-R{n}`，满足形状要求；循环层熔断同样用它）。
- **审查记录里的窗口事实**：机器记录中的 `- path_window:` 行是非授权性的历史展示事实，只在重放摘要中返回；登记时的窗口与检查 30 的窗口都从原始事件重新计算，不消费该行，授权依据仍是报告摘要、快照树与提交、绑定对象及权威账本事件链。该行没有与正式结论同等的防篡改能力（形状合法但数值被改无法检出），读取方不得把它当作授权依据；缺失、损坏或重复行按各自的读取诊断处理。
- **停放行**：`--type 换路径-停放` 不能直接登记——停放行由写入器在计数用尽（连续 3 次换法无被接受成果或菜单用尽）时随同一笔写入产生；解停用 `--type 换路径` 带新的 `DEC-<n>` 或 `EVD-<n>`。
- **记录用量**：`goal-bridge --action record` 新增 `--gate <Gx>`，与 `--task` 一起算线号（`<task>:<gate>`）；带 `--gate` 而不带 `--task` 时拒绝（`schema_violation`）。
- **状态读数**：`goal-bridge --action status` 的文本面逐条输出 `line_pending=`/`line_parked=`、`unattributed_reason=<原因>`、`line_stale=<line_key> expected=<应有的触发审查编号> marker=<标记里的触发审查编号>` 与 `disclosure=<披露>`；数据面 `line_review.reconcile` 给出逐线的过期核对、应有的触发审查编号、触发号与标记里的触发审查编号。
- **字段取值契约（FIX-717，第 11 轮 schema 化）**：目标工件的共享扫描器、主加载器（`_load_artifact`）、状态读取（`_status_from_artifact`）与写入前最终门禁（`_save`/`_validate_goal_artifact_for_write`）共用声明式 schema（`goal_bridge._GOAL_ARTIFACT_SCHEMA`）递归校验每个被代码读取到叶子的字段；叶子种类含 string、nullable string、non-negative integer（排除 bool）、finite number（排除 bool/NaN/Infinity，转换防 OverflowError）、boolean、enum，容器含 object（未列键允许，必填项由 schema/特殊规则表达）、map、array、nullable wrapper。schema 之外仅保留明确特殊规则并附理由：普通 vs 原生绑定 `revision`（普通历史工件允许非负整数或显式 null，负整数在所有入口、状态面与 `_goal_revision_value` 一致拒绝；绑定工件必须存在非负整数且不能 null/缺失）、`current_path_id` 缺省取首个路径记录 `path_id` 否则 `path-1`、`line_pending` 显式 null/非对象标记保留消费者兼容语义（显式 null 视为空集合，非对象标记按未验证处理而非加载致命失败）、绑定工件额外必填字段与路径状态严格规则（`_validate_path_state`：非空 `current_path_id` 与非空 `paths`，每条路径与线路径的 `path_id` 与合法 `switch_type`，`switch_pending`/`parked` 与对应对象一致，线级集合形状及 `line_pending` 非空 `trigger_id`、`line_parked.handoff`、非负 `line_switch_index`）。路径记录字段实际可空：`trigger_id`、`trigger_reason`、`ended_at`、`ended_reason`、`reopened_at` 为 nullable string（`trigger_review`、`recorded_at`、`started_at` 为 string）；线路径记录仅 `trigger_reason` 可空，`trigger_id`/`trigger_review` 非空。所有非法形状按文件+字段位置结构化失败（无 traceback），不渲染正常状态、不改写原件；合法历史缺省仍可读。共享扫描器只校验 `task_ref` 为字符串且等于目标任务号的工件；`task_ref` 非字符串的无关文件按不能绑定任何任务跳过，仅在 `unreadable` 记文件级诊断，不改变扫描状态、不使其他任务失败。`budget_config`、`budget_consumption`、`scope_ruling` 当前与历史的 `new_limits` 数值经共享 safe finite 校验，布尔/字符串/数组/超大整数不得绕过或触发崩溃；`progress_watermark.usage` 显式 null 合法并按未测量处理（披露 `USER_LIMIT_UNMEASURED`、增量 0），与消费边界一致。规范化只保留一份实现（`_normalize_path_state`，只读视图用副本，写入在副本上原地补默认值），在填充模板前捕获原始字段存在性，显式 `empty_segment_path_ids: []` 与缺省不同，不重建当前身份。所有持锁变更入口经公共助手完成“加载并校验→在副本上修改→最终对象再校验→从副本投影状态→保存”，`_save` 写入前再次校验并覆盖 DSH 适配器的直接保存；写入前最终门禁对绑定工件复用与加载边界同一实现的跨字段校验（`_bound_artifact_problem`：绑定身份、`native_dsh`/`direct_work`/`tree_stop`/`path_state` 等），不存在可写入加载会拒绝的绑定工件。DSH 直接保存受 `_save` 门禁约束，但不是统一入口的“先投影后保存”流程：原生 `tree-stop` 后 `tree_stop.status=PENDING` 且未结算时，新修订号的 `admit` 在首次保存前返回 `HOLD TREE_SETTLE_REQUIRED`（不记录、不保存）；须先 `tree-settle` 到 `SETTLED`/`INCOMPLETE` 再 `admit` 写入 `resumed_revision`。其适配器编辑（`adapter_round_limit_edit`）在加载边界和请求入口先完成完整输入与历史字段预校验，随后执行业务记录保存与追加编辑保存两段（第二段仅幂等追加已预校验记录，不因输入失败；两段之间仍可能因磁盘 I/O 等非输入因素失败）。恢复时间比较按事件日期本地规则解释 naive 值（`astimezone()` 无参数）；naive 历史值不携带原生产地时区，跨宿主读取不能宣称恢复原始绝对时刻，DST 回拨重叠/前拨缺口在不能证明先后时失败关闭。持锁变更入口的字段异常统一返回结构化 `schema_violation`，不冒出 traceback。
- **被以下子工作流使用**：全部阶段（审查闭环、循环层熔断恢复）


### TOOL-044：ArchGuard Duplicate Code check

- **文件**：`infra/verify_workflow.py`（`check_duplicate_code`）
- **子命令**：`check-duplicate-code [--fail-on-issues]`
- **输入**：source（`skills/software-project-governance/infra/*.py`）与 projection（`project/e2e-test-project/.../infra/*.py`）文件对
- **输出**：每对的重复率（duplicate_pct）+ 阈值分级（WARN≥60%/ERROR≥80%）；FIX-350 起豁免对（schema `duplicate_code.exclusions`，按 source 相对路径匹配）计入 pairs_checked 并以 `[EXEMPT]` 行披露（DEC-151：豁免必披露，不静默）
- **触发条件**：监控 source/projection 双写腐化、评估拆分收益时
- **依赖**：`core/architecture-health.json` 的 `duplicate_code` 段
- **边界**：**MUST normalize 换行符**（CRLF→LF）+ 忽略空白——否则 source(CRLF) vs projection(LF) 会误判 100% 差异；advisory-only；`__init__.py`/`resolve_entry.py`/`cleanup.py` 三个镜像对为预期同步（RISK-039 双写债），已按 source 路径豁免。
- **被以下子工作流使用**：架构（architecture）、维护（maintenance）

### TOOL-045：ArchGuard Technical Debt check

- **文件**：`infra/verify_workflow.py`（`check_technical_debt`，复用 `_external_validation_read_text`/`_external_validation_canonical_hook_text`）+ `core/technical-debt-ledger.md`
- **子命令**：`check-technical-debt [--fail-on-issues]`
- **输入**：根目录文件、`docs/release/` 版本数、`infra/hooks/*` vs `.git/hooks/*`、`core/technical-debt-ledger.md`
- **输出**：root_residue（游离脚本）、release_docs_versions（历史文档版本数）、hooks_drift（源 vs 已安装内容漂移）、ledger_no_carrying_version（OPEN/IN_PROGRESS 项无承载版本）
- **触发条件**：定期技术债巡检、发布前 hooks 一致性检查
- **依赖**：`core/technical-debt-ledger.md`（manifest 登记）、`core/architecture-health.json`
- 资源健康检查给出提示。hooks 漂移沿用现有检测，游离脚本由维护者处理。`release_docs_versions` 统计工作树内的发布版本数（当前阈值 100）。保留现行消费者所需的文档，已发布版本的原件从对应发布或回填提交核验。
- **被以下子工作流使用**：维护（maintenance）

### TOOL-046：ArchGuard Complexity check

- **文件**：`infra/verify_workflow.py`（`check_complexity`）
- **子命令**：`check-complexity [--fail-on-issues]`
- **输入**：`core/architecture-health.json` 的 `complexity` 段
- **输出**：0.58.0 `enabled=false` 时返回 line-based proxy 提示；启用时复用 architecture-health 函数行数数据作为圈复杂度代理
- **触发条件**：评估函数复杂度（0.59.0+ 启用 AST 圈复杂度后）
- **依赖**：`core/architecture-health.json`
- **边界**：0.58.0 line-based proxy（AST 圈复杂度留 0.59.0+）；advisory-only。
- **被以下子工作流使用**：架构（architecture）、维护（maintenance）

### TOOL-059：审查快照树钉子库存与补齐（FIX-715）

- **文件**：`infra/review_record.py`（`review_pin_inventory`、`protect_review_pins`、`cmd_review_pins`）+ `infra/workflow_guard_bindings.py`
- **子命令**：`review-pins --status [--format json|text]`（只读库存；读得出退出 0，读不出退出 2）；`review-pins --protect`（给对象在、未受保护的树建 `refs/governance/review-trees/tree-<完整树号>` 只创建引用；库存读不出或无法证明不联网退出 2，仍有未保护/失败退出 1，其余 0）
- **输入**：`.governance/review-*.md`（含 `.pre-*.md`）的 `snapshot_tree` 钉子、`refs/governance/review-trees/` 保护引用、git 对象库
- **输出**：`records / tree_pins / distinct_trees / present / protected / unprotected / missing / unresolved / symbolic_refs / complete / reason / unprotected_records / missing_records`；补齐另给 `created / kept / failed / remaining_unprotected`
- **边界**：新增库存查询只在确认的完整克隆，或部分克隆且 `git --no-lazy-fetch` 能力具备（实际带开关）时执行；其余情形不发出对象查询并披露 `complete: false`，不把未查询对象伪计为缺失。`review-record` 登记时自动为本次绑定树建保护引用，失败仅披露 `pin_protection.result = "unavailable"`，不是登记失败。
- **审查信任结论**：`CLEAN`（全部钉子复验通过）、`PRUNED`（git 可用而钉住的快照树对象已不在对象库，记录/报告/其余钉子复验通过，被审快照本身无法复验）、`CONFLICT`（钉子不一致或类型错误）、`UNKNOWN`（当前无法完整复验，优先级高于 `PRUNED`）、`UNPINNED`（旧式无钉子记录）。已闭合单元的历史回读只披露 `PRUNED`；提交授权、当前发布候选与门操作仍拒绝。
- **被以下子工作流使用**：开发（development）、测试（testing）、维护（maintenance）

### TOOL-060：只读进度面（governance-progress，FEAT-147）

- **文件**：`infra/governance_progress.py`（`build_progress_payload`、`format_text`、`map_index_status`、`cmd_governance_progress`）+ `infra/workflow_cli_operations.py`（parser）+ `infra/registry.py`（handler）
- **子命令**：`verify_workflow.py governance-progress [--unit <id>] [--format json|text] [--budget-ms N]`；默认 `--format text`（一屏 ≤40 行），JSON 面 schema `governance-progress/1`（原始 stdout 字节 ≤8,192 B：`print()` 在 POSIX 追加 LF、在 Windows 文本模式将 `\n` 转成 CRLF，故 `PAYLOAD_BYTES_LIMIT=8190=MAX_JSON_BYTES-2` 预留 2 B；payload ≤8,190 B）；`--unit` 缺省选本会话绑定单元，其次待裁决单元，其余按优先级；显式 `--unit` 未找到退出 2（结构化 `unit_not_found`）
- **输入**：`.governance/flow-unit-runtime.json`（记录态单元投影）、`.governance/plan-tracker.md`（流式扫描项目配置/任务行，按 256 行检查阶段预算，不返回或嵌入热账本全文）、`.governance/agent-locks.json`（只读 session-bound 任务）、`.governance/pending-questions.json`（只读问题汇总，不暴露题面文本）、`.governance/session-snapshot.md`（下一步兜底）、只读 D1 `status_index`（仅 `governance_index.status_index`，不触发 build/refresh；`index` 字段只报告状态，不代表 D4 从索引取数）
- **输出**：`schema / generated_at / budget_ms / duration_ms / status / index / goal / completed / in_progress / pending / next / deferred / notes`；`in_progress.items` 每项含 `id/status/phase/gate/gate_status/blockers/title/pointer`（有等待依赖时含 `waiting_on`；另带 `flags` 标注 `session/needs_verdict/blocked/review`）；`pending` 含 `questions` 汇总与 `items`（`kind/id/title/detail`）；`index` 为稳定映射 `{status, index_exists, pending_rebuild, degraded, mode, data_source, index_used_for_data, ...}`：`mode="read_only_status"`、`data_source="source_projection"`、`index_used_for_data=false`（无论索引 fresh 与否，D4 的 goal/completed/in_progress/pending/next 都来自源投影，索引仅报告状态），`status` 覆盖 `missing/fresh/stale/corrupt/busy/pending_rebuild/schema_mismatch/capability_mismatch/wal_uncheckpointed/unavailable`，不泄漏绝对路径/索引库路径；异常 `detail` 经 `_sanitize_index_text` 脱敏
- **预算与截断**：JSON 超预算时按序披露处理：①压 `in_progress` 待裁决行（id+标题）与 `pending` 行（去 `detail`）；②从尾部截断非会话行（会话/待裁决优先）；③多会话绑定行合计仍超时把 session 行压成 `id+title+compact+session`；④仍超则从尾部按预算截断多余 session 行（至少保留最早/选中的第一个 session 单元），写 `truncated/total/omitted`，并按需写 `omitted_pending_verdict`/`omitted_session_count`；⑤再裁 `pending`/`available_units`/`completed.recent_units` 与紧急字符串裁剪；⑥仍超则回落最小必需载荷（保留 schema/status/计数/首个会话紧凑项与披露）；`governance_missing`、`unit_not_found`、`host_root_unavailable` 等所有返回路径都经同一上限约束（payload 上限 8,190 B，原始 stdout 含 LF/CRLF 均 ≤8,192 B）；text 超过 40 行时截成 39 行 + 披露行
- **预算边界**：`--budget-ms`（默认 3000）是阶段间的协作式检查，并在 `plan-tracker` 流式扫描中按行检查；超时返回已完成部分 + `deferred` 列出剩余阶段（`reason: budget_exhausted`），不猜测通过。单个慢阶段（`status_index` 指纹比对、`flow-unit-runtime.json`/`pending-questions.json` JSON 解析）不可中断，墙钟可能超出预算至该阶段完成——这是残余风险，不是硬实时中断
- **降级**：`.governance/` 缺失返回 `status: governance_missing` + `remedy`（在维护工作区运行或读取只读导出包）；无索引返回 `index.status: missing` 且其余各面照常可用；`status_index` 失败或状态异常仅披露 `index.detail`（已脱敏），不阻塞进度面
- **只读边界**：零 `.governance` 写入、零 git 写入、零子进程、零索引重建/刷新；无索引/索引陈旧无需重建即可输出；不整读热账本全文（仅投影）
- **实现约束**：`governance_progress.py` 不设 `__main__` 入口（避免新增入口隔离项）；Python 3.9 兼容（生产与新增测试仅用 3.9 可用语法/标准库 API；本机只在 3.14 实跑，3.9/3.10 由 CI 实跑验证）；`registry.py` 加载白名单登记 `governance_progress`
- **被以下子工作流使用**：立项（initiation）、架构（architecture）、开发（development）、测试（testing）、发布（release）、运营（operations）、维护（maintenance）

### TOOL-061：索引检索入口（governance-search，FEAT-145）

- **文件**：`infra/governance_search.py`（`build_search_payload`、`format_text`、`add_arguments`、`cmd_governance_search`）+ `infra/workflow_cli_operations.py`（parser）+ `infra/registry.py`（handler）
- **子命令**：`verify_workflow.py governance-search <query> [--limit N] [--format json|text] [--governance-dir DIR] [--index PATH] [--budget-ms N] [--refresh]`；`--limit` 默认 5，由 D2 强制 1–10（`<1` 回落 5，`>10` 截到 10）；`--format` 默认 `json`（`governance-search/1`），`text` 为人工摘要；`--governance-dir` 覆盖 `--project-root`；`--budget-ms` 默认 3000；`--refresh` 默认关闭
- **输入**：默认只读 D1 `query_index`（`governance_index`）+ fresh 索引的只读 SQL（`records`/`relations`）或源解析回退（`index_corpus.parse_corpus` + `extract_relations`）；`--refresh` 调用 D1 `refresh_index`（显式写授权，`.index.lock` 与预算内）
- **输出**：`schema / query / status / index{status,mode,fallback_reason,degraded,refresh} / hits[] / trace / count / limit / truncated / omitted / elapsed_ms / budget_ms / script_version`（预算裁剪时省略可选字段）；命中行字段 `id/kind/family/task/date/path/line/row_sha256/brief/drift`；`trace` 为 `{mode:"relations", seed, path:[命中行...]}`（无关系链为 null；截断披露 `trace_truncated`/`trace_omitted`）；`index.refresh` 仅白名单字段（attempted/ok/status/reason/added/changed/removed/records/relations/seconds/journal_mode），绝不透传绝对 `index_path`/`governance_root`；无绝对路径、无 `error` 键
- **关系追溯**：fresh 索引 SQL 用 `kind!='ref' AND id LIKE 'EVD-%' AND family IN ('evidence','archive-evidence') AND (task_id=? OR unit_id=?) AND instr(text,'refs[governance_id:')>0` 取首行，再按 `relations.rel_type='refs'` 取 `decision`/`archive-decisions` 行；stale/busy/corrupt/pending/WAL/能力不符等一律源回退；trace 不改 hits 排序；`trace.path` 最多 6 行（seed + 决策行），超出披露
- **补充排序**：D1 排除 `kind='ref'` 行，但归档引用行携带完整记录正文；包装层对全部 `records` 行做通用词项重叠评分（版本/数字 ASCII token 权重 2 + CJK bigram，IDF 加权），命中 ref 行归一到规范记录行（`kind!='ref'`，优先同路径 `title`，同 id），与 D1 排序做 RRF（k=60）融合；exact-ID 查询与 ID 形查询不重排；输出 hit 始终为规范 title/row 行。边界：ASCII token 匹配按子串（如 `v1` 可能命中 `v10`），IDF 降低常见子串权重但不消除该边界
- **预算与退出码**：JSON 原始 stdout ≤4,096 B（payload ≤4,094 B，预留 CRLF 2 B）；text ≤4,096 B（CRLF 最坏计法）；所有返回路径（含 `invalid_query`/`governance_missing`/刷新失败）统一经预算函数：截 query 200 字 → 去可选字段 → 从尾部弹 hits 保留首位 → 压缩字段（brief 截短/空值省略）→ 截 `trace.path` 保留 seed → 最小载荷；`governance_missing` 返回结构化状态 + 处置提示退出 0；空/空白 query 退出 2；宿主根不可用或顶层 I/O 失败退出 1；刷新失败不使查询失败；`index.status` 词汇额外含 `not_queried`（`invalid_query`/`host_root_unavailable` 未查索引时）
- **只读边界**：默认路径零 `.governance`/`.index*` 写入、无锁/刷新；索引缺失/陈旧/损坏/忙/待重建等回退源解析并披露 `degraded=true`；`--refresh` 是唯一显式写入入口（只读角色代理不得传入）
- **实现约束**：`governance_search.py` 不设 `__main__` 入口；Python 3.9 兼容；顶层仅标准库，D1 模块函数内延迟导入；`registry.py` 加载白名单登记 `governance_search`
- **被以下子工作流使用**：立项（initiation）、架构（architecture）、开发（development）、测试（testing）、发布（release）、运营（operations）、维护（maintenance）

### TOOL-062：上下文负担机器信号（context-burden，FEAT-153）

- **文件**：`infra/context_burden.py`（`evaluate_signal`、`build_payload`、`format_text`、`add_arguments`、`cmd_context_burden`）+ `infra/workflow_cli_operations.py`（parser）+ `infra/registry.py`（handler）
- **子命令**：`verify_workflow.py context-burden [--cost-report FILE | --action-cost FILE | --sessions-root DIR] [--workspace S] [--input-uncached N] [--cache-read N] [--cache-creation N] [--tool-return-bytes N] [--closed-transactions N] [--format json|text]`；默认 `--format json`（`context-burden/1`）
- **输入与缺失披露**：D0 采集字段——`input_uncached`、`cache_read`（governance-cost-report 的 `call_accounting.tokens.*` 或旧 `totals.tokens`）、`cache_creation`（D0 `cache_write known_calls=0` → 列入 `missing_fields` 且排除出 token 合计，绝不估算）、`tool_return_bytes`（D0 `tool_return_bytes.text_bytes_total` / DSH tool/result 文本字节）；另加 M5.8 会话自报维度 `closed_transactions`（设计 §7.4 已收尾事务数，**非 D0 采集字段**；由 `--closed-transactions` 显式传入，或 action-cost 已自带时读取；缺省列入 `missing_fields` 排除，不估算）。子代理用量台账只供 E8，不进信号；输出 token / 宿主 rollout 字段不进信号
- **输出**：`schema/status/level/inputs/dimensions/missing_fields/thresholds_version/caliber/notes`；`level ∈ light|medium|heavy`，无任何可用维度时为 `unknown` + `status=insufficient_input`（不编造等级）；每个维度给 `included/value/level/inputs_used/thresholds`，并逐字段披露 `available/value/source/reason`
- **阈值（`d7-context-burden/1`，D0 语料定标，版本内不改）**：token 总压 = input_uncached+cache_read(+cache_creation if known)：light ≤3,000,000、medium ≤25,000,000、heavy >25,000,000（D0 每会话 n=581：p50=3,013,150、p90=25,319,889）；tool_return_bytes：light ≤225,000、medium ≤700,000、heavy >700,000（n=581：p50=225,243、p95=703,539）；closed_transactions：light ≤2、medium ≤5、heavy ≥6（M5.8 会话自报/显式 CLI 维度，非 D0 字段）。组合取最重维度
- **降级**：缺 `cache_creation` 不影响 token 维度（只用已知两项）；缺 `input_uncached` 或 `cache_read` 之一则 token 维度不纳入并披露；`--sessions-root` 缺 zstandard 或扫描失败按字段 unavailable 披露；无可算维度输出 unknown 并退出 0；文件不可读/JSON 损坏退出 2
- **只读边界**：零写入、零子进程（`--sessions-root` 为只读扫描）、顶层仅标准库；不读用户主目录固定路径
- **实现约束**：`context_burden.py` 带 `__main__` 入口（已登记 `test_entry_isolation` ENTRIES）；Python 3.9 兼容；`registry.py` 加载白名单与命令表登记 `context-burden`
- **被以下子工作流使用**：立项（initiation）、架构（architecture）、开发（development）、测试（testing）、发布（release）、运营（operations）、维护（maintenance）

### TOOL-063：派发前核对（dispatch check，FEAT-153）

- **文件**：`infra/dispatch_check.py`（`evaluate_dispatch`、`format_text`、`add_arguments`、`cmd_dispatch`）+ `core/dispatch-policy.json`（工单类型/非审查角色/最小注入面/复审与回传默认值）+ `infra/workflow_cli_operations.py`（parser）+ `infra/registry.py`（handler）
- **子命令**：`verify_workflow.py dispatch check --role R [--workorder-type TYPE] [--gate Gx] [--review-round N] [--review-scope full|delta] [--agent-mode new|continue] [--injection ITEMS] [--format json|text]`；默认 `--format json`（`dispatch-check/1`）
- **核对规则**：工单类型取 `core/dispatch-policy.json`（review/implementation/research/test/release/exploration，接受常见中英文别名）；审查工单 MUST 带 `--gate`（尽量带 `--injection`），未带 `--gate` 时只校验注册审查者并输出 `warnings`（`review work order without --gate: gate-role mapping not verified`，保持 exit 0 兼容，不视为签门核对）；审查工单的签门角色从 `core/loop-engineering-registry.json` 的 `reviewer_gates` 经 `loop_engine.resolve_reviewer_role` 解析（唯一权威，不手抄第二份）；给定 `--gate` 时角色必须是该门签门者（G2 派 Design Reviewer 等误派 → exit 2、`issues[].kind=misdispatched_gate_role`、`expected_roles`、`remedy`）；非审查工单角色取该类型允许清单且不接受审查角色；复审 round≥2 默认 `delta`（round 0/1 `full`，显式 `--review-scope` 覆盖）；复审（round≥1）必须 `--agent-mode new`，`continue` 拒绝；`--injection` 词表校验，`inline_material/full_ledger/whole_document/full_context/full_report` 等内联项拒绝
- **输出**：成功 `status=ok` + `checks` + `warnings`（未带 `--gate` 的审查工单显式提示）+ `signable_roles` + `registration`（E8 登记字段：workorder_type/role/gate/injection_surface/is_rereview/review_round/review_scope/review_scope_source/new_agent/return_summary_tokens/backlinks_required；tokens/tool_uses/duration_s 留 null 待宿主返回后由 Coordinator 补入）；拒绝 `status=rejected`、`issues`、`remedy`、退出 2；策略或登记表不可读按 `policy_unavailable` 拒绝退出 2
- **只读边界**：零写入、零子进程、顶层仅标准库（`loop_engine` 函数内延迟导入）；不修改 `.governance/`
- **实现约束**：`dispatch_check.py` 带 `__main__` 入口（已登记 `test_entry_isolation` ENTRIES）；Python 3.9 兼容；`registry.py` 加载白名单与命令表登记 `dispatch`
- **被以下子工作流使用**：全部阶段（派发前）

### TOOL-064：只读交接导出包（handoff-export，FEAT-155）

- **文件**：`infra/handoff_export.py`（`build_export_payload`、`verify_package`、`compute_package_sha256`、`format_text`、`add_arguments`、`cmd_handoff_export`）+ `infra/workflow_cli_operations.py`（parser）+ `infra/registry.py`（handler）
- **子命令**：`verify_workflow.py handoff-export [--output PATH] [--verify PACKAGE] [--recent-decisions N] [--format json|text]`；默认 `--format json`（导出包 schema `governance-handoff/1`，复验 schema `governance-handoff-verify/1`，清单 schema `handoff-checksums/1`，`--output` 回执 schema `governance-handoff-write/1`）；`--recent-decisions` 默认 10（范围 0–1000）；`--output` 缺省不写文件（stdout），写入时只接受调用方显式路径且拒绝 `.governance/` 内的路径（`output_path_rejected`，退出 2）；`status` 为 `ok`（完整）或 `degraded`（存在缺失引用/对象、事件日志完整性异常等，`degraded_reasons` 逐项披露；CLI 退出 2），`governance_missing`/`unavailable` 保留结构化状态；非 ok 状态下 `--output` 仍写出结构化包并返回同状态回执（`degraded: true` + `degraded_reasons`）
- **输入（全部只读）**：`governance_progress.active_unit_entries`（复用 §7.4/D3 活跃单元定义：`flow-unit-runtime.json` 非终态门单元 ∪ `plan-tracker.md` 未开始/进行中/待审查等任务所属单元 ∪ `agent-locks.json` 会话绑定单元）；`plan-tracker.md` + 四本热账与 `archive/**/*.md` 的解析行（`citation_unit.load_ledger_index`）；`flow-unit-runtime.json` 的 `root_contract`；`pending-questions.json` 活跃题项；`authority-ledger/events.jsonl`（经 `authority_ledger._read_events_raw` 校验 seq/哈希链，披露 `integrity.ok/problems/skipped_lines`；`review_recorded` 报告路径、未清 `recheck_obligation_registered` 义务）；证据行中 `materials/<任务>/artifacts/*.json` 外置正文路径；`agent-locks.json` 会话绑定任务行
- **输出**：`schema / status / kind / authority / caliber / source / project / active_units{total,definition,items[]} / root_contracts{total,items[],missing_unit_ids[]} / pending_decisions{total,by_kind,state,items[]} / recent_decisions{limit,total_available,items[]} / immutable_objects{total,items[],unresolved[]} / degraded_reasons[] / checksums{schema,caliber,counts,references[],objects[],package} / package_sha256`；每条记录含 `reference`（`kind=numbered`：`target` 编号 + `path`/`line` 提示 + `line_text_sha256`；`kind=unnumbered`：`path` + `line` 提示 + `line_text_sha256`；`kind=object`：`path` + `file_sha256`；无来源时 `kind=missing` + `missing: true` + `reason`，绝不回退第 1 行）；`checksums.references` 与 `checksums.objects` 是校验值清单（逐项列出，`counts` 含 `records/numbered/unnumbered/missing/objects`），`checksums.package` 为导出包自身摘要条目；活跃单元引用优先单元/任务账本行，其次单元自身 `flow-unit-runtime.json` 行，会话绑定单元取 `agent-locks.json` 含该 task id 的物理行，仍无来源则显式缺失并降级
- **指纹口径（§4.2）**：行文本指纹 = 被引物理行不含行尾换行、换行归一 LF、UTF-8 编码的完整 64 位小写十六进制 SHA-256；整文件 SHA-256 只用于不变对象（`review_recorded` 指向的审查报告原件、证据行引用的 `artifacts/*.json` 外置正文）与导出包自身规范摘要，绝不用于账本行；导出包自身 `package_sha256` 为去掉顶层 `package_sha256` 与 `checksums.package` 后的规范 JSON（UTF-8、sort_keys、紧凑分隔符）摘要，原始文件字节 SHA-256 仅在 `--verify` 报告中以 `package_file_sha256` 回报、不写入包内
- **只读复验（`--verify PACKAGE`）**：按 §4.2 校验顺序——有编号记录先在热表+归档一起按编号定位（追加只改行号、归档搬移只改路径，均不改编号与行文本），多处命中用行文本指纹选一致一处，再比对行文本指纹；编号找不到或指纹不一致即失配；无编号的入索引账本行按行文本指纹跨热表+归档找，不入索引文件先按路径定位再比行指纹；不变对象比整文件指纹；同时核对校验值清单与各节 `reference` 一致、`checksums.counts` 与各节 `total`/清单计数一致、`package_sha256` 自摘要与 `checksums.package`、`immutable_objects.unresolved` 为空；顶层 `status != ok` 的包（`governance_missing`/`degraded`/`unavailable`）一律拒绝（`invalid_package`，`reason=package_status_not_ok`，披露 `package_status`）。输出 `status`（`ok`/`mismatch`/`governance_missing`/`invalid_package`）、`counts`、`checksum_manifest`、`mismatches[]`、`missing[]`、`objects[]`；`ok` 退出 0，其余退出 2
- **降级**：`.governance/` 缺失时导出返回结构化 `status: governance_missing` + `message`/`remedy`（在维护工作区运行或读取只读导出包），不返回静默空集、不创建治理目录；复验遇治理目录缺失返回 `governance_missing` 并退出 2；`authority-ledger` 完整性异常、缺失/不可解析不变对象或缺失引用使导出降级为 `degraded`（不静默 ok）并让复验失败
- **只读边界与确定性**：导出与复验对 `.governance/` 零写入（不建索引、不刷新、不创建 `.index.lock`/锁文件、不写回执、不启动子进程）；无时间戳、无绝对路径，同一治理态重复导出规范 JSON 字节一致；`--output` 写入在 `.governance/` 之外
- **实现约束**：`handoff_export.py` 不设 `__main__` 入口；顶层仅标准库（governance 模块函数内延迟导入）；Python 3.9 兼容；`registry.py` 加载白名单与命令表登记 `handoff_export` / `handoff-export`
- **被以下子工作流使用**：全部阶段

### TOOL-065：收尾清理与收尾一致性检查（closeout-cleanup / Check 46，FEAT-154）

- **文件**：`infra/closeout_cleanup.py`（`build_plan`、`apply_plan`、`load_retention_mapping`、`registered_temp_matches`、`discovery_scan`、`branch_inventory`、`add_arguments`、`cmd_closeout_cleanup`）+ `infra/checks/closeout_domain.py`（`check_closeout_consistency`）+ `core/retention-mapping.json`（保留映射权威源）+ `infra/registry.py` / `infra/workflow_cli_operations.py` / `infra/health_governance_sections.py`
- **子命令**：`verify_workflow.py closeout-cleanup [--register PATH] [--apply] [--receipt PATH] [--version X.Y.Z] [--since ISO] [--check-pr] [--format json|text]`；默认 dry-run（零删除、零写入、不写回执），`--apply` 才执行并写 `closeout-cleanup-receipt/1`（默认寄存器同目录 `closeout-cleanup-receipt.json`；`--receipt` 只接受 `.governance/` 内路径，dry-run 也校验；已存在回执拒绝覆盖；越界/跨盘符/经符号链接或 junction 的路径一律拒绝）；退出码 0 成功（含 dry-run）、1 删除/写回执错误、2 参数/清单/路径拒绝。
- **清理边界**：只清理本版 `closeout-register.json` 登记且存在的 `temp_files`/`temp_path_prefixes`（非硬排除、非 git 跟踪/跟踪状态未知、非工作产物/目录、非符号链接或 reparse 祖先）与已确认合入的 `round_branches` 本地分支引用/本地 `origin/*` 远程跟踪引用；路径逐段 `lstat` 拒绝符号链接/Windows reparse point 并以 `realpath` 做包含判定，大小写不敏感比较硬排除，Windows 尾随点/空格别名拒绝；`.governance/**` 非临时样式路径默认按最高级拒绝清理（未列入/不确定 → 不清理）；合入判据 `git merge-base --is-ancestor <sha> origin/master`，或显式 `--check-pr` 时 `gh pr view --json state,mergeCommit <branch>` 返回 MERGED（离线/不可用记 unknown，不删）。未合入分支不动并列出（须有 `branch_dispositions`）；工作目录只列清单提示；发现式扫描（`version_start` 后新建、硬排除外）只列出，未登记来源不明文件记入回执 `retained_unknown_files`（`deleted:false`），工具不提供静默删除路径；硬排除（四本账/archive/materials 含 artifacts/incidents/authority-ledger/事件日志与 ledger-snapshots/审查回执/.write-guard-* 与 `.write-guard-deferred-ledger.jsonl`/pending-questions/change-triage/corrections/审查快照/索引库/治理锁与未列入治理状态/用户文件/EarthOnlineGameMaster/非本轮分支与工作目录等）永不触碰，回执声明 `hard_exclusions_untouched:true` 并列出硬排除内登记的临时路径；`.write-guard-deferred-ledger.jsonl` 在保留映射中单列「保留、只追加」，清理工具不列为可清项。
- **保留映射**：`core/retention-mapping.json`（`retention-mapping/1`）是设计 §7.2 的机器可读权威源：记录类型、失效后果、必写字段（不减）、最早可归档时点、到期动作、硬排除、临时文件样式、只追加台账；加载即校验（字段完整性、无销毁、未知/不确定按 `unlisted_record_type` / `rules.uncertain_policy = "highest"` 兜底并落到路径分类谓词）；归档授权仍按 DEC-557 逐批用户授权，工具不代行归档、不删历史。
- **Check 46（Closeout Consistency，class C）**：适用性——仅 `>=0.105.0` 且收尾已开始（收尾回执/清理回执/目标对照记录存在，或清单 `closeout_started:true`），多个版本取已触发收尾版本中最高；仅清单或开发期无材料 → NOT_APPLICABLE 不报 issue；可识别路径的损坏寄存器与显式缺失/损坏寄存器 fail-closed。生效后核对 (a) 收尾回执 `step1_merge.merge_commit`（40 位）与寄存器 `merge_commit` 一致、`step3 local_master == origin_master`（40 位）且 `equal` 非 false（只读记录，不实时比较本地/远端主干，不要求 local/origin 等于 merge commit）；(b) 登记分支残留 0、未合入已登记去向；(c) 登记临时路径/空目录残留 0；(d) 目标对照记录存在且每个读数可回溯到 `.governance/materials/` 路径与整文件 SHA-256（安全路径解析拒绝符号链接/reparse 越界）；硬排除内本轮临时文件只列清单不删除（未人工清理报 FAIL）；清理回执硬排除未触碰、寄存器 path/sha256 与当前一致、删除文件/目录在登记范围且 summary 与列表及 discovery 未登记文件交叉一致。**阻断收尾（不得开工下一版），不阻断发布签核**（发布门内 class C 计数归零）。`registry.py` 加载白名单与命令表登记 `closeout_cleanup` / `closeout-cleanup` / `checks.closeout_domain`。
- **被以下子工作流使用**：发布、维护（版本收尾）

## 工具与子工作流的关系矩阵

| 工具 | 立项 | 调研 | 选型 | 环境 | 架构 | 开发 | 测试 | CI/CD | 发布 | 运营 | 维护 |
|------|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|
| 需求澄清 | ● | ○ | ○ | | | | | | | | |
| 技术评审 | | | ● | | ● | | | | | | |
| Code Review | | | | | | ● | | | | | |
| 发布检查 | | | | | | | | | ● | | |
| 发布就绪脚本 | | | | | | | | | ● | | ○ |
| Agent adapter 检查 | | | | | ● | | | | ● | | ● |
| 回顾模板 | ○ | ○ | ○ | ○ | ○ | ○ | ○ | ○ | ○ | ○ | ● |
| 校验脚本 | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● |
| 治理归档 | | | | | | | | | ● | | ● |
| 清理工具 | | | | | | | | | | | ● |
| Git hooks | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● |
| 交叉引用检查 | | | | | ● | | | | | | ● |
| 真实 agent runtime E2E | | | | | ○ | | ● | | ● | | ● |
| AI execution packet | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● |
| Projection sync guard | | | | | ○ | | ● | | ● | | ● |
| Hot fact-source consistency guard | | | | | ○ | | | | ● | | ● |
| Product Success Contract guard | ● | | | | ○ | ● | ● | | ● | | ● |
| Executable Acceptance Contract guard | | | | | ○ | ● | ● | | ● | | ● |
| Quality Budget Gate | | | | | ○ | ● | ● | ● | ● | | ● |
| Vertical Slice Delivery Packet guard | | | | | ○ | ● | ● | | ● | | ● |
| Weak-LLM Deterministic Scaffold generator/check | ● | ○ | | | ○ | ● | ● | | ● | | ● |
| User Interruption Policy v2 guard | ● | ○ | | | ○ | ● | ● | | ● | | ● |
| Runtime Readiness Matrix guard | | | | | ○ | | ● | | ● | | ● |
| First-Session Measurement guard | | | | | ○ | | ● | | ● | | ● |
| Governance Context Discovery | ● | ○ | | | ○ | ○ | ● | | ● | ● | ● |
| README Pack Guidance guard | ● | | | | ○ | | ● | | ● | | ● |
| Manifest Product Artifact guard | | | | | ○ | | ● | | ● | | ● |
| Governance Pack Status Boundary guard | | | | | ○ | | ● | | ● | | ● |
| Host Capability Context benchmark | | ● | | | ○ | | ● | | ● | | ● |
| Capability Context Selection Trace | | ● | | | ● | ● | ● | | ● | | ● |
| Capability Registry guard | | ● | | | ● | | ● | | ● | | ● |
| Official Submission Ecosystem guard | | ● | | | ○ | | ● | | ● | | ● |
| Mainstream Agent Loading guard | | ● | | | ○ | | ● | | ● | | ● |
| External Project Validation harness | | | | | | | ● | | ● | | ● |
| Dynamic Lifecycle Registry guard | | | | | ● | | ● | | ● | | ● |
| Flow Unit Runtime hot-state guard | | | | | ● | | ● | | ● | | ● |
| Gate Execution Registry guard | | | | | ● | | ● | ● | ● | | ● |
| Dynamic Lifecycle Migration dry-run preview | | | | | ● | | ● | | ● | | ● |
| Local Web Console launcher | ● | | | | | | ● | | | ● | ● |
| 入口引导 bootstrap（resolve_entry 超时兜底） | | | | ● | | | | | ● | ● | ● |
| Declarative Release Ledger | | | | | ● | | ● | | ● | | ● |
| Artifact Projection Generator | | | | | ● | ● | ● | | ● | | ● |
| Optional Quality Tool Probe | | | | | | ● | ● | | ● | | ● |
| 行为灰度开关（legacy 回退通道） | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● |
| Governance Write Guard（直写守卫+行族对账） | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● |
| 审查到限换路径接口（goal-bridge 路径线 / evidence-append 任务线，FIX-690） | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● |
| 审查快照树钉子库存与补齐（FIX-715） | | | | | | ● | ● | | | | ● |
| 只读进度面（governance-progress，FEAT-147） | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● |
| 索引检索入口（governance-search，FEAT-145） | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● |
| 上下文负担机器信号（context-burden，FEAT-153） | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● |
| 派发前核对（dispatch check，FEAT-153） | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● |
| 只读交接导出包（handoff-export，FEAT-155） | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● |
| 收尾清理与收尾一致性检查（closeout-cleanup / Check 46，FEAT-154） | | | | | | | | | ● | | ● |

> ● 主要使用者  ○ 可选用

## 添加新工具的约定

向本工作流添加新工具时：

1. **放置位置**：与阶段强绑定的放在对应 `skills/stage-*/SKILL.md` 或专项 `skills/*/SKILL.md`；跨阶段自动化脚本放在 `skills/software-project-governance/infra/`
2. **命名规范**：`<动词>-<对象>.md`（如 `requirement-clarification.md`）
3. **必须包含**：触发条件、输入输出、执行步骤、独立使用说明、子工作流映射
4. **更新本索引**：在本文件中新增工具条目和关系矩阵；关系矩阵行名须与工具详情标题逐字一致（去掉 `### TOOL-NNN：` 前缀，保留括号与其中的编号后缀如 `，FIX-690`）
5. **更新校验脚本**：在 `verify_workflow.py` 中补入新工具的存在性检查；若工具是发布/门禁相关行为，优先提供可复跑子命令
