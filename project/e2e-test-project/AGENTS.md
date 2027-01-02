# Codex / opencode Project Guidance

## Governance Bootstrap（强制 — 每次会话第一动作 · 次要平台入口薄指针）

> @bootstrap-version: 0.105.0

主入口 `CLAUDE.md` 承接完整规则，或加载 `skills/software-project-governance/SKILL.md`。

### 最小存活检查（第一动作）

复用同次启动、同一项目的结果。首次运行时把 `<plugin_home>` 换成本次宿主技能清单中主技能 `software-project-governance` 的 `SKILL.md` 所在绝对目录；仅给插件包根时取其 `skills/software-project-governance` 子目录。确认技能名和脚本存在，从用户项目根运行 `python "<plugin_home>/infra/verify_workflow.py" governance-bootstrap --format json`。须成功退出、JSON 有效且 `resolve.resolved_root_ok == true`，否则 MUST STOP 并显示诊断。 仅当旧 CLI 明报未知子命令才用 `resolve_entry.py --json` 定位安装根。根或运行记录无效时停止并显示诊断。 从 `loops` 找到本次目标、单元及父单元、层级、轮次、最新裁决和证据。无单元时从用户的第一项交付登记工作；数据损坏或目标有歧义时保留原件并报告。

### SELF-CHECK

核对本轮对象、证据和可执行动作。提问按主技能 B3，AskUserQuestion 是唯一合法提问通道；默认不停、不问；提问单先过 `question-batch check` 机检。既有事务全部收尾或被阻断时按行为协议 M5.8 做下一步导航，静止点需要新授权才问。`GOVERNANCE_LEGACY_BEHAVIOR=1` 仅调整性能。always-on 显示本次目标、工作单元、循环层、轮次及尚需的验收或裁决；on-demand 按用户请求展开；silent-track 仅在阻塞、权限边界或风险到期时打断。

### 治理状态快速入口

`.governance/plan-tracker.md` 记录任务来源，`.governance/evidence-log.md` 及归档记录提供回执，当前单元用 `loop status --json` 复读。PowerShell 使用 `Get-Content -Encoding UTF8`。
<!-- spg-projected:resident-project-principles/line -->
项目质量原则（如有，见 `.governance/project-principles.md`）是本项目实现、设计、审查的质量基线，每次会话在场。
<!-- /spg-projection -->
<!-- spg-projected:resident-release-authorization/line -->
发布与授权：发布须有用户授权；安装验收用隔离环境并留回退办法；发布交接比对本地与远端主干提交号。
<!-- /spg-projection -->
<!-- spg-projected:resident-safety-boundary/line -->
安全边界：真实环境操作前三选一（隔离/完整备份+校验/用户逐项授权）并逐条上报；Coordinator 不直接改产品代码，子代理不直接面对用户，用户文件不动。
<!-- /spg-projection -->
