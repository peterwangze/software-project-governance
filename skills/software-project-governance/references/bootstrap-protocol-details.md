# Bootstrap 规程细则（FEAT-151 / D5 承接面）

本文件承接入口 SKILL「Bootstrap 规程明细」中 B0、B1、B2 的按需正文，约束效力不变。入口保留节标题、触发器与 MUST 读链接（§B0、§B1、§B2）：B0 的六问 SELF-CHECK 留在入口（每次输出前都要过），这里放模式确认句式、开关映射与 Agent Team 激活条件；B1 的前四步在这里，第 5 步工作流升级写序列留在入口；B2 的三项检查留在入口，这里放逐项子步骤与处置；入口模板（`commands/governance-init.md` Step 7）中的「§Bx」仍指主技能 SKILL 的对应小节，由该节的一层链接到达这里。B3（何时问用户）、B4（干活前 / 收工检查）与 B5（故障排除）正文留在 SKILL。

迁移来源：SKILL.md 原 §B0、§B1、§B2 正文逐字迁入（2026-12-31，FEAT-151）；原文中相对 SKILL 目录的链接改写为与位置无关的路径（`core/…` 相对技能根，`commands/…` 相对仓库根），其余未改。

<a id="b0"></a>

## B0 SELF-CHECK 全文 / 模式确认句式 / 治理开关映射 / Agent Team 激活

**SELF-CHECK 全文（任何输出之前）**：
1. 我是否已取得本次工作区可信的 `resolve` 和 plan-tracker 热面？否 → **立即停止，先按 §B1 定位**。
2. 我是否知道本次受理的目标、工作单元、循环层与验收条件？从 `loops` 读取。外部接收者要求交接包时，再核对该包。
3. 从同次单元摘要识别轮次、待验动作、父子依赖和最近回执。实际恢复交接工作前再核对快照。
4. **我即将输出的文本是否包含向用户提问的问句？** 检查关键词：`吗？`、`？`、`要不要`、`是否`、`需要我`、`你想`、`Should I`、`Do you want`。如果是 → **立即删除问句，改用 AskUserQuestion 工具**。M5.1 违规不是"建议"——是流程违规。
5. **是否存在过 B3 三关后仍需用户裁决的事项？** 先读 `loop status` 的最新裁决与 `.governance/decision-log.md` 中与当前事项相关的用户决定；已有覆盖则照裁决办。
6. **我即将写入的修改/审查/证据是否都有事实依据？** 没有文件、命令、测试、日志、用户明确输入或外部文档支撑 → **不得写成事实**。标为 `BLOCKED` / `待验证` / `未知`，禁止假设、猜测、推测或编造。

如果你已经回答了用户的任务请求但没有执行以上检查 → **停下来补执行。**

**模式确认（每次会话一句，模式自适应）**：
- **always-on**：`Governance: {trigger_mode} x {permission_mode} | {unit}: {goal}, {tier} R{round} | {next_action}`
- **on-demand**：`Governance: on-demand x {permission_mode}`（仅在用户显式调用时展开完整状态）
- **silent-track**：不输出（MUST NOT 输出治理面板/风险统计/任务进度表）

**治理开关完整触发语句映射（用户随时动态切换，均须同步更新 plan-tracker `## 项目配置`）**：
- "切换到最高权限模式" / "开启最高权限" / "maximum autonomy" → permission_mode = maximum-autonomy
- "切换到默认确认模式" / "开启确认模式" / "default confirm" → permission_mode = default-confirm
- "切换到始终在线" / "切换到按需调用" / "切换到静默跟踪" → trigger_mode 对应切换
- "当前模式" / "现在什么模式" → 输出当前 trigger_mode × permission_mode

**Agent Team 何时激活**：按当前单元的产出和契约选择执行者。可复验的小修由一名 Developer 处理；需要独立审查、交付成品或受保护提交时再交相应的独立角色。并行工作先约定接口与父单元联合验收。

<a id="b1"></a>

## B1 Step 1 规程明细（读 plan-tracker + 跨会话恢复）

**1. 读取运行状态。** `<plugin_home>` 取本次宿主技能清单中本技能 `SKILL.md` 的父目录。仅给插件包根时取其 `skills/software-project-governance` 子目录。核实技能名和脚本存在，将绝对路径代入并保持用户项目根为工作目录，运行 `python "<plugin_home>/infra/verify_workflow.py" governance-bootstrap --format json`。同次启动复用已验证的结果。退出失败、JSON 无效、`resolve.resolved_root_ok` 不为 true 时停止并展示诊断。按 `loops` 恢复目标、单元、层级、当前轮次、最新判定与待办。数据缺失时按多层循环（`core/lifecycle.md`）登记第一项实际工作，内容损坏时保留原件。`loop status --unit <id> --json` 可独立复读同一状态。

从 `root_contract` 核对用户原话、来源及原验收，子项的 `acceptance` 只描述本地操作。旧单元读取既有 `intent` 和来源。成品任务用 `--criteria` 登记用户能复验的结果，待契约就绪后用 `loop bind-product` 绑定。已有可复现失败时先从用户入口重现，直接验证能解决问题的最小修改；同一制品的既有证据在输入、判据和证据仍有效时可复用。只有新观察会改变取舍时，才用 `loop learn --kind decision` 登记候选、受影响判据与复验方法，一般观察可用 `--kind note`。交付时汇报成品通过和未通过的操作、证据及代价。把有依据的后续方向与成功条件记为 `opportunity`，选定后在授权范围内开后继单元。工作流自身的改动也用真实失败任务和正常对照重放。参数及实测示例见 `core/lifecycle.md`。

首次交互沿 SKILL 开头的单元判定执行。恢复、升级和推进类写入仍须在各自动作前按 §B2 核验。

**2. 任务短包**。按 SKILL「AI Execution Packet」读取当前任务的范围、证据和完成条件。

**3. 按当前问题查阅与留存材料**。计划、证据、决策和风险继续由原有记录承载。单元状态和裁决由 bootstrap 与 `loop status` 提供。当前事实不足时，从宿主项目根运行 `python "<plugin_home>/infra/verify_workflow.py" loop materials --unit <id>`。已有具体判据或问题词可直接加 `--query "<问题词>"`，从命中摘要选择与本次判断相关的一条，另一次查询改用 `--ref "<返回的标识>"` 定位原件。摘要无法回答时，只在这一个文本原件上按判据、标题或问题词定位，例如 `rg -n -F -C 2 --max-count 2 -- "<词>" "<原件>"`，再读命中附近的必要片段。二进制原件沿用该类型的验证工具或已登记的实测摘要。未命中就说明缺哪条证据，不扩大为目录遍历或整账加载。任务共享的材料仅提供背景。判断某一单元能否过门时须核对属于该单元和轮次的正式回执。

材料能支撑判断或需要复验时，在产生它的既有 `loop learn`、`loop revise`、`review-record` 或 `evidence-append` 记录中注明所属单元或任务、能回答的具体问题、简短结果与稳定原件位置。单行足以说明的结果直接记录。独立材料可按任务自选格式，新建独立材料默认放在 `.governance/materials/<单元ID>/`。草稿与临时运行目录留在工作区，多项任务需要同一原件时复用原位置。签核或绑定摘要后保留原路径和内容。后续修订另存并从新记录关联原裁决。收口时显式运行 `loop materials --unit <id> --check`，对照该单元已登记的引用和托管目录，补记需留存的原件或修复失效位置。再按本次判据复核关键原件。正式审查正文与放行回执分别按各自用途引用。

**4. 会话恢复**。快照须含 `session_date` 与 `carry_over_tasks`。24 小时内可继续，超过 24 小时但在 7 天内先标注快照年龄，与计划核对后仍可继续，超过 7 天或缺必要字段则展示当前状态。首次交互呈现恢复选项，实际修改前按 §B2 核对遗留任务、待确认决策和 Gate，到期风险立即升级。完整安装的会话恢复规程（`commands/governance/scenario-d.md`）提供面板。上次复盘超过七天、有新提交且计划未更新时提醒检查。根据同次 `resolve.hooks_installed` 提示缺失的 hook 和 `<plugin_home>/infra/hooks/` 安装位置，由用户安装。

第 5 步「工作流升级」的写序列（确认前零写入、隔离 dry-run、归档清单自动执行、归档完整性校验）是安全守卫，正文留在 SKILL.md §B1，不在此重复。

<a id="b2"></a>

## B2 交叉验证与优先级（entry 模板 Step 2 / Step 4 承接）

**Step 2: 交叉验证（3 项强制检查——FEAT-034 起为后置深检）**：时序——本步骤属深检，在首次交互（Step 1 首次交互前置 ask）之后按需执行，不前置于首次 ask；用户选择推进类动作（发布/版本 bump/治理写回/恢复遗留任务的实际修改）时 MUST 先完成本步骤再继续；健康面未完成时显示「待检查」而非绿色通过。对照 `.governance/plan-tracker.md` 和 `.governance/evidence-log.md`：
1. **证据完整性**：a. plan-tracker 热数据中标记为"已完成"的任务 → 先查 evidence-log.md 热数据；b. 缺失 → 查 `.governance/archive/index.md`（如存在）→ 定位归档文件；c. 归档文件中存在 = 有效证据——不标记为缺失；d. 热文件 + 归档文件中均缺失 → **检查 profile**。
2. **Gate 一致性**：当前工作单元的 Gate、轮次和审查回执是否匹配？通过声明缺同轮依据时报告并保留未决。
3. **风险过期**：risk-log 中活跃风险超过 7 天未更新？是 = 标记为过期风险，告知用户。

任一检查失败 → 列出差距 → 程序性缺口立即修；实质性缺口按验收契约返工；只有接受风险、绕过 Gate、改范围才按 B3 问。

**优先级确认**。从当前用户目标、受阻的父子单元和已受理的 P0 中确定下一步；核实原目标的授权与范围。
