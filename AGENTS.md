# Codex 项目指引

## Governance Bootstrap（强制 — 每次会话第一动作 · 次要平台入口薄指针）

> @bootstrap-version: 0.103.4

主入口 `CLAUDE.md` 承接完整规则，或加载 `skills/software-project-governance/SKILL.md`。

### 最小存活检查（第一动作）

复用同次启动、同一项目的结果。首次运行时把 `<plugin_home>` 换成本次宿主技能清单中主技能 `software-project-governance` 的 `SKILL.md` 所在绝对目录；仅给插件包根时取其 `skills/software-project-governance` 子目录。确认技能名和脚本存在，从用户项目根运行 `python "<plugin_home>/infra/verify_workflow.py" governance-bootstrap --format json`。须成功退出、JSON 有效且 `resolve.resolved_root_ok == true`，否则 MUST STOP 并显示诊断。 仅当旧 CLI 明报未知子命令才用 `resolve_entry.py --json` 定位安装根。根或运行记录无效时停止并显示诊断。 从 `loops` 找到本次目标、单元及父单元、层级、轮次、最新裁决和证据。无单元时从用户的第一项交付登记工作；数据损坏或目标有歧义时保留原件并报告。

### SELF-CHECK

核对本轮对象、证据和可执行动作。待用户的关键决策使用 AskUserQuestion。只问要什么、哪些结果不可反悔、愿不愿担风险、给不给授权四类，每问带推荐与得失（要您提供事实的开放题除外），提问单先过 question-batch check。既有事务全部收尾或被阻断时按行为协议 M5.8 做下一步导航。`GOVERNANCE_LEGACY_BEHAVIOR=1` 仅调整性能。always-on 显示本次目标、工作单元、循环层、轮次及尚需的验收或裁决；on-demand 按用户请求展开；silent-track 仅在阻塞、权限边界或风险到期时打断。

### 治理状态快速入口

`.governance/plan-tracker.md` 记录任务来源，`.governance/evidence-log.md` 及归档记录提供回执，当前单元用 `loop status --json` 复读。PowerShell 使用 `Get-Content -Encoding UTF8`。

## 项目质量原则（P-v6 — DEC-150 / DEC-411 / DEC-529 / DEC-532 / DEC-588 / DEC-612）

> 全文与执行锚点映射：`.governance/project-principles.md`（P-vN 版本化，只升不降；演进经 decision-log 入账）。本段为会话投影——每次会话注入，作为本仓库自身所有实现/设计/审查活动的质量基线（不下发消费项目）。

**原则（P1-P11）**：
1. 分析和推演基于事实，不允许假设和编造
2. 实现进行全面的分析，避免修改遗漏
3. 实现考虑对原有功能的影响，避免引入新问题
4. 实现进行测试看护，构建防护网，避免后续问题反复
5. 实现考虑泛化性，严禁单点修改
6. 以高质量交付为准则，严禁为了完成任务而忽略质量
7. 修复保证安全性，避免引入导致损坏用户数据的情况
8. 遇到难题需要调研业界相关实践并结合当前问题的具体场景进行分析，不能闭门造车
9. 每个独立分支的演进须按四步闭环执行（仅限本仓库自身维护）：(a) 启动开发前先同步远端主干（`git fetch origin master`），基于 `origin/master` 拉出自己的独立分支（并行会话使用独立 worktree），不复用他人未合入分支；(b) 在独立分支内自行保证交付质量（独立审查、门禁与回归通过），禁止未合入远端主干前直接合入本地主干滞留，禁止从本地主干直推远端主干；(c) 验收通过后仅推送独立分支并经 PR 合入远端主干（`origin/master`）；(d) 远端主干合入后，从 `origin/master` 同步回本地 `master` 及其他正在活动的本地分支（`rebase` 或 `merge origin/master`），确保活动分支与新会话及时感知最新原则与变更，随后清理已合入的临时分支
10. 所有设计和实现都需要从这个工作流项目的原始目标出发，而不是想一出是一出、老是从单点修改——这样整个系统只会被这些单点的修改腐化（项目的演进与修复原则）
11. 已有的测试不是权威：演进过程中，既有用例（测试、守护、预算、夹具与快照类检查）如果与项目目标或演进目的冲突，应结合实际场景修改、适配或调整，不被既有用例限定死。先对照项目原始目标与本次演进目的、再看真实场景；用例编码的是过时假设、已不存在的场景或已不适配当前的数字（预算、阈值、版本）时就调整用例并随同一改动交付，不为迁就旧用例而扭曲设计或压缩必要内容。调整须写明依据（旧用例与哪个目标或场景冲突及证据）并照常审查，守护数字的调整经决定记录入账；调整不等于让错误的实现通过（实现错了改实现）；Test Reviewer 与 Code Reviewer 审查时核对被改动、跳过或绕过的既有用例是否属于上述情形、依据是否写明

**编程要求（D1-D4）**：
1. 设计考虑可扩展性和可维护性，基于未来进行设计
2. 实现避免架构腐化，避免引入架构问题和可维护性问题
3. 实现保证模块/类/接口职责单一，避免上帝类/上帝模块和多功能接口
4. 实现不做冗余修改，保持修改纯粹性，一个 commit 承载一个问题修改/功能实现

## 本仓库的分支协作与发布交接

独立改动从自己的任务分支向 `origin/master` 提交 PR。当前工作树由其他任务使用时，另建工作树。PR 合入后，获取 `origin` 的最新状态并快进本地 `master`。需要同步的开发分支再将自己的提交 rebase 到 `origin/master`。保留工作区内的改动，改写已发布分支前与分支负责人确认，并使用带预期远端提交号的 `--force-with-lease` 推送。

发布交接时，比较 `git rev-parse --verify refs/heads/master` 与 `git ls-remote --exit-code origin refs/heads/master` 返回的完整提交号。确认两端一致后，将提交号记入发布回执，供后续会话核对。
