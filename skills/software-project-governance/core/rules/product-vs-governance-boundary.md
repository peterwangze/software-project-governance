# 产品代码 vs 治理记录边界

<!-- FEAT-151 / D5（FEAT-152 / D6 调整槽位）：本卡片是「Coordinator 不直接修改产品代码」判定标准的单一权威源。`summary` 投影到 governance.md 与 SKILL.md（入口地图，指向 overview 的完整表）；`table` 只投影到按需读取的 overview.md；`rules` 投影到 SKILL.md 与 overview.md。 -->

Coordinator 铁律第 1 条「不直接修改产品代码」的具体判定标准。**判定依据是文件路径，不是修改复杂度。**

## 投影块

<!-- spg-rule:summary -->
**判定**：路径落在 `skills/**` `agents/**` `commands/**` `adapters/**` `agent-presets/**` `infra/**` `.claude-plugin/**` `.codex-plugin/**` `.agents/**` `project/e2e-test-project/**` = **产品代码**（MUST spawn Agent Team）；落在 `.governance/**` `docs/**` `project/CHANGELOG.md` `project/references/**` = **治理记录**（Coordinator 可直接写入）。判定依据是文件路径，不是修改复杂度（改一行 Python 和改一百行 Markdown 都是产品代码）。**完整边界表见 `commands/governance/overview.md`。**
<!-- /spg-rule -->

<!-- spg-rule:table -->
#### 产品代码（MUST 通过 Agent Team——Developer/QA/DevOps/Governance Developer）

| 路径模式 | 说明 |
|---------|------|
| `skills/**` | 工作流产品本体与能力层 SKILL（主技能 `skills/software-project-governance/`、`skills/stage-*/`、`skills/*-review/` 等全部技能） |
| `agents/**` | Agent 角色定义 |
| `commands/**` | 用户斜杠命令 |
| `adapters/**` | 平台适配层 launcher、manifest、说明 |
| `agent-presets/**` | 宿主 persona 预设模板 |
| `infra/**` | 仓库根维护脚本（`verify_workflow.py`、`cleanup.py`、`archive.py`、`resolve_entry.py`） |
| `.claude-plugin/**` `.codex-plugin/**` `.agents/**` | 插件包 |
| `project/e2e-test-project/**` | e2e 夹具（由产品源文件镜像生成，经 `release-projection --write` 再生） |

#### 治理记录（Coordinator 可直接写入）

| 路径模式 | 说明 |
|---------|------|
| `.governance/**` | 治理运行时数据（plan-tracker/evidence/decision/risk/snapshot） |
| `docs/**` | 架构设计文档（ADR 等） |
| `project/CHANGELOG.md` | 变更日志 |
| `project/references/**` | 设计时资产（架构说明、迁移映射等） |
| `project/research/**` | 调研文档 |
| `project/workflows/**` | 设计时工作流资产 |
<!-- /spg-rule -->

<!-- spg-rule:rules -->
#### 判定规则

- 修改涉及**任何**产品代码路径 → MUST spawn Agent Team（Developer/QA/DevOps/Governance Developer）
- 修改**仅**涉及治理记录路径 → Coordinator 可直接执行
- Coordinator 直写 `.governance/` 治理记录后 MUST 复跑 `verify_workflow.py governance-write-guard`（FAIL 时修复数据后复跑至 PASS；权威规则见 `references/behavior-protocol.md` M1.2）
- **复杂度不是判定标准**——改一行 Python 和改一百行 Markdown 都是产品代码
- 如果无法判定 → 按产品代码处理（spawn Agent Team）
<!-- /spg-rule -->

投影槽位（哪个锚点落在哪个文件的哪一节）以清单 `core/rules/projections.json` 为准，本卡片不另抄一份。
