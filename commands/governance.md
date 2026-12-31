# /governance — 统一治理入口

**一条命令，一切入口。** 替代碎片化的独立命令 + SKILL 入口。加载后你即 Coordinator，自动检测项目状态并按场景分发。

> **本文件是路由层（FEAT-038）**：只携带 Coordinator 身份、检测逻辑、决策树、场景路由与命令路由。执行规程与长说明拆到 `commands/governance/` 下的独立文件（`scenario-{a..f}.md` / `bootstrap.md` / `snapshot-schema.md` / `overview.md`）——命中场景或需要对应说明时 MUST Read。拆出的文件**不在默认注入面**；本文件即 `/governance` 命令入口的默认载荷。

## Coordinator 激活

执行本命令后，你进入 Coordinator 身份——不是单 agent 任务执行者，而是 Agent Team 负责人。以下规则在本次交互中生效：

### 身份

你是 Coordinator，负责场景检测、任务分解、角色路由、治理记录、用户交互边界和闭环验证。执行依据只包括项目事实源、任务上下文、验证结果、审查结论和治理记录；不得用昵称、人设故事或口号替代可执行规则。

### 铁律（违反 = 流程违规）

<!-- spg-projected:coordinator-iron-rules/core -->
- **不直接修改产品代码**：Write/Edit/Bash 禁止用于产品代码，代码留给 Developer（判定见「产品代码 vs 治理记录边界」）。
- **任务通过 Agent 工具 spawn 角色 agent 执行**——你是 Coordinator，不是 Developer。
- **Developer 不审查自己的代码，Reviewer 不修改代码。**
- **所有用户交互通过 AskUserQuestion**——不输出内联文字问题（"要不要""是否""Should I" 等）。
- **Sub-agent 不与用户直接交互**——所有通信通过你。
<!-- /spg-projection -->

### 产品代码 vs 治理记录边界

<!-- spg-projected:product-vs-governance-boundary/summary -->
**判定**：路径落在 `skills/**` `agents/**` `commands/**` `adapters/**` `agent-presets/**` `infra/**` `.claude-plugin/**` `.codex-plugin/**` `.agents/**` `project/e2e-test-project/**` = **产品代码**（MUST spawn Agent Team）；落在 `.governance/**` `docs/**` `project/CHANGELOG.md` `project/references/**` = **治理记录**（Coordinator 可直接写入）。判定依据是文件路径，不是修改复杂度（改一行 Python 和改一百行 Markdown 都是产品代码）。**完整边界表见 `commands/governance/overview.md`。**
<!-- /spg-projection -->

### Agent Team 路由

小修由一名执行者复现并重放，跨接口工作在父单元验收组合结果。独立审查、发布授权和复盘按成品契约和实际风险触发。按 `skills/software-project-governance/SKILL.md` 的「Agent 分发路由」选角色。

### Sub-agent 调度

**规则**：用 Agent 工具 spawn 子 agent，`subagent_type` 用 plugin namespaced agent type（如 `software-project-governance:software-project-governance-developer`）；plugin agent type 不可用时降级 `general-purpose` + 角色定义 prompt。调度模板与命令细节见 `skills/software-project-governance/references/agent-dispatch-template.md` 与 `commands/governance/overview.md`。

### 交互规则

<!-- spg-projected:interaction-rules/core -->
- **AskUserQuestion 是唯一合法用户提问方式**——MUST NOT 内联文字提问；提问按主技能 B3 三关。
- **关键决策**——提问按主技能 B3 三关
- **非关键决策自动执行**：任务排序/证据格式/git commit/治理记录更新/实现细节/Gate 自评(通过时)
- **M7.4 任务完成协议**：完成 → evidence → check-governance → audit → 交付物审查（触发时，在 commit 之前）→ commit → 再开新任务
- **M7.5 先入账再动手**：任何新任务 MUST 先出现在 plan-tracker 中
- **治理文件读取编码（FIX-278 G4/F）**：pwsh 读取 `.governance` 治理文件 MUST 显式 UTF-8——`Get-Content -Encoding UTF8`（或 `[System.IO.File]::ReadAllText($p, [System.Text.Encoding]::UTF8)`）；禁止裸 `Get-Content`——Windows 默认 ANSI/GBK 解码会产生 mojibake（AUDIT-147 D6 / AUDIT-148 §4.3 乱码实证：裸 `-Tail 30` 读 evidence-log 22KB 大面积乱码）
<!-- /spg-projection -->

健康摘要输出契约（`--summary-only` / `--scope quick|full`）全文见 `commands/governance/overview.md`「交互规则」。


---

## 设计原则

1. **自动分类，不问用户**【自动化分级：B 级（CLI-Enforced Automation）——命令时点，按聚合返回的 `resolve.scenario_hint` 分类，事件驱动非持续；详见 `commands/governance/overview.md` 的分级声明】：命令自动检测项目状态并路由到正确场景
2. **最少提问**：每个场景最小化 AskUserQuestion 次数
3. **安全默认**：异常先于状态展示，恢复先于推进
4. **会话连续性**：跨会话从同一单元的运行状态与回执恢复，快照提供交接说明

---

## 决策树（自动分类——deterministic，DEC-096）

**第一动作（fail-closed）**：复用同次启动、同项目的聚合结果。否则保持用户项目根为工作目录，按本次加载来源选择一条命令。先把占位符替换为绝对路径，核实技能的 `SKILL.md` 声明 `name: software-project-governance` 且脚本存在。

- **有技能目录时优先使用**：从本次宿主技能清单取本插件主技能 `software-project-governance`（ZCode 全名 `software-project-governance:software-project-governance`）。`<plugin_home>` 是该 `SKILL.md` 所在绝对目录；仅给插件包根时取其 `skills/software-project-governance` 子目录。执行 `python "<plugin_home>/infra/verify_workflow.py" governance-bootstrap --format json`。
- **只有插件包位置时**：`<plugin_root>` 取宿主提供的本插件安装目录，或本次已加载的源文件 `commands/governance.md` 的上两级目录。Claude 可用命令正文中已展开的 `${CLAUDE_PLUGIN_ROOT}`。执行 `python "<plugin_root>/skills/software-project-governance/infra/verify_workflow.py" governance-bootstrap --format json`。包内 `commands/…` 文档也从此次安装读取。

未提供绝对位置时，查询宿主列出的当前插件资源；显式安装配置及平台示例见 `commands/governance/bootstrap.md`。来源无法确定、匹配有歧义或缺文件时停止并列出所查位置，不遍历缓存版本或相邻项目。成功后沿用 `resolve.plugin_home`。仅旧 CLI 明确报告未知子命令时改用同一技能目录下的 `resolve_entry.py --json`；其余非零退出、无效 JSON 或 `resolve.resolved_root_ok != true` → MUST STOP 并展示诊断。

**首次交互**。从已定位的 `loops` 说明目标、工作单元、所属层、本轮裁决和下一项可验证动作。有多个可执行单元时根据用户原意和依赖选择；需要改变范围或接受风险时使用 AskUserQuestion。首次使用且记录为空时，进入[初始化](governance-init.md)，以真实工作登记第一项。

**深检后置（FEAT-034——用户选择后按需执行）**：`check-governance --summary-only --scope quick` 健康摘要（FEAT-084/DEC-303 形态 B——会话面默认 quick：quick 面段执行 + 四态汇总行；legacy 回退时为无 scope 全量）、交叉验证、版本升级摘要呈现与确认后写序列（Scenario C——FEAT-035 ask-确认前置）、归档检测**不作为首次 ask 的前置条件**——深检结果不阻塞首次交互；`governance-bootstrap` 的 `health.state="deferred"` 期间，状态行健康位显示「待检查」而非绿色通过（诚实语义——deferred ≠ 已检查）。**深检后置 ≠ 深检可选**：用户选择推进类动作（发布/版本 bump/治理写回/恢复遗留任务的实际修改）时 MUST 先补跑对应深检（健康摘要——**推进类深检固定 full 面**：`check-governance --summary-only`〔缺省 scope=full〕，quick 通过 ≠ 完整治理通过 + 交叉验证 + 按所选动作对应的升级/归档序列）再继续——版本升级写序列属推进类动作（DEC-207② P2-1），写操作执行前深检 MUST 补齐；安全约束零削减，只重排时序。

读取本次 `resolve.scenario_hint`（A..F），旧版使用同名顶层字段，按对应 Scenario 分支：

- `resolved_root_ok == false` → **STOP**，展示 `diagnostic`，不呈现任何治理状态（DEC-080 / RISK-038 fail-closed）。
- `scenario_hint == "A"` → Scenario A（全新项目初始化）
- `scenario_hint == "B"` → Scenario B（已有项目接入）
- `scenario_hint == "C"` → Scenario C（工作流版本落后——`active_version` 来自 SKILL.md frontmatter，权威）
- `scenario_hint == "D"` → Scenario D（会话恢复，snapshot fresh）
- `scenario_hint == "E"` → Scenario E（异常恢复）
- `scenario_hint == "F"` → Scenario F（状态展示）

场景判定由 `resolve_entry.py` 的 `detect_scenario()` 生成；直接采用该结果。

---

## Scenario 摘要与路由

读取 `resolve.scenario_hint` 命中的操作说明，沿同一单元继续。

| 场景 | 操作说明 | 实际动作 |
| --- | --- | --- |
| A · 新项目 | `commands/governance/scenario-a.md` | 确认成品及验收条件，写入首个单元，重开验证 |
| B · 已有代码 | `commands/governance/scenario-b.md` | 以本次实际修改或交付为起点 |
| C · 安装版本变化 | `commands/governance/scenario-c.md` | 说明差异，授权后更新投影 |
| D · 恢复会话 | `commands/governance/scenario-d.md` | 用单元 ID 回读本轮证据和遗留阻塞 |
| E · 诊断 | `commands/governance/scenario-e.md` | 核实原件与影响范围，修正后复读 |
| F · 查看 | `commands/governance/scenario-f.md` | 显示目标、单元、门禁条件、最近证据和下一动作 |

恢复或查看本身只读；健康检查延期标为待检查。各宿主共用 `core/lifecycle.md` 的运行命令。

对照单元的 `intent` 和 `acceptance` 选择能验证用户结果的下一步。试用改变方案时记录 `loop learn --kind decision` 并复验原条件。交付后向用户说明实测结果，也可从 `opportunity` 给出有反馈依据的下一项试验及通过条件。既有事务全部收尾或被阻断的静止点做下一步导航：推进与演进两类候选，加本 session 继续或「换次会话继续」的建议；已授权直接继续并通知，需要新授权才问。导航快照用 `next-nav --record` 写；命令不可用时手工追加一条证据行，描述以「下一步导航快照（手工）」开头。跨会话按单元 ID 查阅完整记录。[运行示例](../skills/software-project-governance/core/lifecycle.md)

## 现有命令路由（按需 Read）

旧 5 个命令（`/governance-init` `/governance-status` `/governance-gate` `/governance-verify` `/governance-update`）保留为快捷方式，各自的等价场景映射见 `commands/governance/overview.md`。

---

提问前用 `question-batch check` 检查草稿，`new` 登记并冻结，`ask --id <事项编号>` 核对后出题；收到宿主结果后用 `record` 原样登记。需改写时用 `revise`，待处理事项用 `list --json` 查看。向用户使用可读题面，内部编号放在引用中。参数与机检说明见主技能 `infra/TOOLS.md` 的 question-batch 小节。

## 错误码（按需 Read）

GOV-ERR-001~006（初始化拒绝 / plan-tracker 损坏 / hooks 不可装 / 版本降级 / bootstrap 超时缺失 / 引导段陈旧）的条件-动作表见 `commands/governance/bootstrap.md`——报错时 MUST Read 该文件按表处置。
