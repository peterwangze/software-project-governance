# Test Project
Test task
test2
test3
test4
test5

## Project Goal
Build a simple task tracker that helps developers manage their daily work.
Success criteria: 90% of tasks completed within 48 hours of creation.
// Test hook fix

<a id="fixture-plugin-files"></a>
## 夹具中 skills 和 agents 的来源

2026-11-30 在已使用的测试项目里逐文件核对了 88 个文件。外层产品仓跟踪其中 12 个，干净检出会得到这 12 个；其余 76 个只存在于本机。夹具内嵌的 Git 仓另有自己的索引，两个目录里的文件均未列入内层索引。表内路径均相对于本夹具，提交状态按外层索引判定。[忽略规则](../../.gitignore#L28)

### 版本投影（1 个）

修改仓根同名文件后，发布维护者在产品仓运行 `python skills/software-project-governance/infra/verify_workflow.py release-projection --write` 刷新此目标，并将目标随源文件一起提交。`check-projection-sync --fail-on-issues` 检查注册的投影。直接改目标会造成漂移，下次刷新会重新写入源文件的字节。[投影写入逻辑](../../skills/software-project-governance/infra/release/projection.py#L325) · [同步检查](../../skills/software-project-governance/infra/checks/projection.py#L77)

| 夹具文件 | 同步来源 | 外层跟踪 | 注册依据 |
| --- | --- | --- | --- |
| `skills/software-project-governance/SKILL.md` | 仓根同路径，逐字节复制 | 是 | [version-projections.json:24](../../skills/software-project-governance/core/version-projections.json#L24) |

### 冻结旧快照（10 个）

这些文件来自夹具的历史版本。发布维护者用 `check_legacy_snapshots` 核对文件存在、与登记的仓根文件仍有差异、冻结理由与已批准的定向回补仍有效。各行的注册项给出对应的 `canonical` 路径和原因。冻结件的改动会进入外层提交；需要回补时按登记的回补规则验收。[检查实现](../../skills/software-project-governance/infra/release/projection.py#L343) · [回补规则](../../skills/software-project-governance/core/version-projections.json#L287)

| 夹具文件 | 同步状态 | 外层跟踪 | 冻结登记 |
| --- | --- | --- | --- |
| `skills/software-project-governance/infra/TOOLS.md` | 冻结，独立于仓根版本 | 是 | [version-projections.json:224](../../skills/software-project-governance/core/version-projections.json#L224) |
| `skills/software-project-governance/infra/archive.py` | 冻结，独立于仓根版本 | 是 | [version-projections.json:231](../../skills/software-project-governance/core/version-projections.json#L231) |
| `skills/software-project-governance/infra/cleanup.py` | 冻结，独立于仓根版本 | 是 | [version-projections.json:238](../../skills/software-project-governance/core/version-projections.json#L238) |
| `skills/software-project-governance/infra/hooks/commit-msg` | 冻结，独立于仓根版本 | 是 | [version-projections.json:252](../../skills/software-project-governance/core/version-projections.json#L252) |
| `skills/software-project-governance/infra/hooks/post-commit` | 冻结，独立于仓根版本 | 是 | [version-projections.json:259](../../skills/software-project-governance/core/version-projections.json#L259) |
| `skills/software-project-governance/infra/hooks/pre-commit` | 冻结，独立于仓根版本 | 是 | [version-projections.json:245](../../skills/software-project-governance/core/version-projections.json#L245) |
| `skills/software-project-governance/infra/hooks/prepare-commit-msg` | 冻结，独立于仓根版本 | 是 | [version-projections.json:266](../../skills/software-project-governance/core/version-projections.json#L266) |
| `skills/software-project-governance/infra/tests/test_archive.py` | 冻结，独立于仓根版本 | 是 | [version-projections.json:273](../../skills/software-project-governance/core/version-projections.json#L273) |
| `skills/software-project-governance/infra/tests/test_verify_workflow.py` | 冻结，独立于仓根版本 | 是 | [version-projections.json:280](../../skills/software-project-governance/core/version-projections.json#L280) |
| `skills/software-project-governance/infra/verify_workflow.py` | 冻结，独立于仓根版本 | 是 | [version-projections.json:205](../../skills/software-project-governance/core/version-projections.json#L205) |

### 仓内无登记刷新器的文件（77 个）

这里有 63 个未跟踪的插件文件、1 个受版本管理的测试脚本和 13 个本机字节码缓存。表内“相同”和“不同”是盘点时与仓根 Git 跟踪的同路径文件的字节比较。自动同步关系以注册表为准。普通安装件的历史安装命令无法从现存仓库还原；未跟踪项的修改不会随常规产品提交发布。[版本投影注册表](../../skills/software-project-governance/core/version-projections.json#L19) · [忽略规则](../../.gitignore#L28)

下列检索从产品仓根执行。先看 `rev-parse --show-toplevel` 返回的根目录。只有返回夹具自身目录时，才读取内层索引。下面用 `--show-prefix` 的空结果确认当前目录正是该根。

```sh
git ls-files -- project/e2e-test-project/skills project/e2e-test-project/agents
if git -C project/e2e-test-project rev-parse --show-toplevel &&
   fixture_prefix=$(git -C project/e2e-test-project rev-parse --show-prefix) &&
   [ -z "$fixture_prefix" ]; then
    git -C project/e2e-test-project ls-files -- skills agents
else
    echo '无内层索引'
fi
rg --files --no-ignore --hidden project/e2e-test-project/skills project/e2e-test-project/agents
git grep -n -e 'e2e-test-project/skills' -e 'e2e-test-project/agents' -- '*.py' '*.sh' '*.ps1' '*.json'
git grep -n -E '(cp |cp -r|copytree\(|Copy-Item|rsync).*(e2e|E2E_DIR|fixture)' -- '*.py' '*.sh' '*.ps1'
git ls-files -- 'adapters/**/launch.py'
```

实际读取了六个宿主的 `launch.py`。`claude`、`codex`、`gemini`、`opencode`、`pi` 的入口在各自第 8 行，`dsh` 的预设安装在第 666 行。它们均未将插件树复制到本夹具。`verify-e2e.sh` 检查项目结构、引导内容、计划表和 Git 钩子。E2E 验证器创建临时项目，将夹具的治理数据复制到其中的 `.governance`，并将仓根插件复制到同一临时项目的 `skills/software-project-governance`。投影测试也只在临时目录构造样本。[宿主入口目录](../../adapters) · [验证脚本](../../skills/software-project-governance/infra/verify-e2e.sh#L19) · [复制治理数据](../../skills/software-project-governance/infra/product_fixture_validation.py#L519) · [复制插件](../../skills/software-project-governance/infra/product_fixture_validation.py#L521) · [投影测试夹具](../../skills/software-project-governance/infra/tests/test_projection_legacy_snapshots.py#L51)

当前默认的同步检查按注册表生成计划。显式指定镜像模式时，外层 Git 索引决定哪些目标可检查。旧快照检查还会统计可发现的同路径文件的字节差异，其中 `infra/` 下的未声明差异有专门的范围测试。安装副本未获逐文件的发布同步或冻结回补承诺。[同步检查分支](../../skills/software-project-governance/infra/checks/projection.py#L77) · [索引过滤](../../skills/software-project-governance/infra/repository_projection.py#L140) · [差异统计](../../skills/software-project-governance/infra/release/projection.py#L539) · [范围测试](../../skills/software-project-governance/infra/tests/test_projection_legacy_snapshots.py#L172)

| 夹具文件 | 与仓根同路径比较 | 外层跟踪 | 来源或管理依据 |
| --- | --- | --- | --- |
| `agents/analyst.md` | 不同 | 否 | [.gitignore:30](../../.gitignore#L30) |
| `agents/architect.md` | 不同 | 否 | [.gitignore:30](../../.gitignore#L30) |
| `agents/code-reviewer.md` | 不同 | 否 | [.gitignore:30](../../.gitignore#L30) |
| `agents/coordinator.md` | 仓根无跟踪的同名文件 | 否 | [.gitignore:30](../../.gitignore#L30) |
| `agents/design-reviewer.md` | 不同 | 否 | [.gitignore:30](../../.gitignore#L30) |
| `agents/developer.md` | 不同 | 否 | [.gitignore:30](../../.gitignore#L30) |
| `agents/devops.md` | 不同 | 否 | [.gitignore:30](../../.gitignore#L30) |
| `agents/governance-developer.md` | 不同 | 否 | [.gitignore:30](../../.gitignore#L30) |
| `agents/maintenance.md` | 不同 | 否 | [.gitignore:30](../../.gitignore#L30) |
| `agents/qa.md` | 不同 | 否 | [.gitignore:30](../../.gitignore#L30) |
| `agents/release-reviewer.md` | 不同 | 否 | [.gitignore:30](../../.gitignore#L30) |
| `agents/release.md` | 不同 | 否 | [.gitignore:30](../../.gitignore#L30) |
| `agents/requirement-reviewer.md` | 不同 | 否 | [.gitignore:30](../../.gitignore#L30) |
| `agents/retro-reviewer.md` | 不同 | 否 | [.gitignore:30](../../.gitignore#L30) |
| `agents/test-reviewer.md` | 不同 | 否 | [.gitignore:30](../../.gitignore#L30) |
| `skills/code-review/SKILL.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/design-review/SKILL.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/main-workflow/SKILL.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/okr/SKILL.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/pr-faq/SKILL.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/release-checklist/SKILL.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/release-review/SKILL.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/requirement-clarification/SKILL.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/requirement-review/SKILL.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/retro-meeting/SKILL.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/retro-review/SKILL.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/six-pager/SKILL.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/VERSIONING.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/audit-framework.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/lifecycle.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/manifest.json` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/manifest.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/onboarding.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/profiles.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/protocol/command-schema.md` | 相同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/protocol/external-command-contract.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/protocol/headless-runner-sample.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/protocol/plugin-contract.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/protocol/workflow-schema.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/stage-gates.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/task-gate-model.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/templates/decision-log.md` | 相同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/templates/evidence-log.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/templates/execution-packet.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/templates/plan-tracker.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/core/templates/risk-log.md` | 相同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/infra/__init__.py` | 相同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/infra/resolve_entry.py` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/infra/tests/README.md` | 相同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/infra/tests/__init__.py` | 相同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/infra/tests/e2e/__init__.py` | 相同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/infra/tests/e2e/test_governance_init.py` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/infra/tests/test_cleanup.py` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/infra/verify-e2e.sh` | 相同 | 是 | `c87652ef` 更新了已有的仓根脚本，并首次将相同字节加入夹具，按上述范围测试看护。[仓根脚本](../../skills/software-project-governance/infra/verify-e2e.sh#L1) |
| `skills/software-project-governance/references/agent-communication-protocol.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/references/agent-dispatch-template.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/references/agent-failure-modes.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/references/behavior-protocol.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/references/change-impact-checklist.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/references/company-practices-summary.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/references/interaction-boundary.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/references/methodology-routing.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/references/skill-index.md` | 不同 | 否 | [.gitignore:31](../../.gitignore#L31) |
| `skills/software-project-governance/references/stage-skill-depth-rubric.md` | 相同 | 否 | [.gitignore:31](../../.gitignore#L31) |

#### 本机运行产生的文件

这些文件名带 CPython 或 pytest 的缓存标记，来源为对应的 Python 模块或测试模块。它们随运行环境生成，仅记录盘点时实际存在的名称。外层忽略 `__pycache__/`，投影同步与冻结检查均不管理字节码。[.gitignore:13](../../.gitignore#L13)

| 夹具缓存 | 来源模块（相对于夹具） | 外层跟踪 | 依据 |
| --- | --- | --- | --- |
| `skills/software-project-governance/infra/__pycache__/__init__.cpython-314.pyc` | `skills/software-project-governance/infra/__init__.py` | 否 | [.gitignore:13](../../.gitignore#L13) |
| `skills/software-project-governance/infra/__pycache__/archive.cpython-314.pyc` | `skills/software-project-governance/infra/archive.py` | 否 | [.gitignore:13](../../.gitignore#L13) |
| `skills/software-project-governance/infra/__pycache__/cleanup.cpython-314.pyc` | `skills/software-project-governance/infra/cleanup.py` | 否 | [.gitignore:13](../../.gitignore#L13) |
| `skills/software-project-governance/infra/tests/__pycache__/__init__.cpython-314.pyc` | `skills/software-project-governance/infra/tests/__init__.py` | 否 | [.gitignore:13](../../.gitignore#L13) |
| `skills/software-project-governance/infra/tests/__pycache__/test_archive.cpython-314-pytest-9.0.3.pyc` | `skills/software-project-governance/infra/tests/test_archive.py` | 否 | [.gitignore:13](../../.gitignore#L13) |
| `skills/software-project-governance/infra/tests/__pycache__/test_archive.cpython-314.pyc` | `skills/software-project-governance/infra/tests/test_archive.py` | 否 | [.gitignore:13](../../.gitignore#L13) |
| `skills/software-project-governance/infra/tests/__pycache__/test_cleanup.cpython-314-pytest-9.0.3.pyc` | `skills/software-project-governance/infra/tests/test_cleanup.py` | 否 | [.gitignore:13](../../.gitignore#L13) |
| `skills/software-project-governance/infra/tests/__pycache__/test_cleanup.cpython-314.pyc` | `skills/software-project-governance/infra/tests/test_cleanup.py` | 否 | [.gitignore:13](../../.gitignore#L13) |
| `skills/software-project-governance/infra/tests/__pycache__/test_verify_workflow.cpython-314-pytest-9.0.3.pyc` | `skills/software-project-governance/infra/tests/test_verify_workflow.py` | 否 | [.gitignore:13](../../.gitignore#L13) |
| `skills/software-project-governance/infra/tests/__pycache__/test_verify_workflow.cpython-314.pyc` | `skills/software-project-governance/infra/tests/test_verify_workflow.py` | 否 | [.gitignore:13](../../.gitignore#L13) |
| `skills/software-project-governance/infra/tests/e2e/__pycache__/__init__.cpython-314.pyc` | `skills/software-project-governance/infra/tests/e2e/__init__.py` | 否 | [.gitignore:13](../../.gitignore#L13) |
| `skills/software-project-governance/infra/tests/e2e/__pycache__/test_governance_init.cpython-314-pytest-9.0.3.pyc` | `skills/software-project-governance/infra/tests/e2e/test_governance_init.py` | 否 | [.gitignore:13](../../.gitignore#L13) |
| `skills/software-project-governance/infra/tests/e2e/__pycache__/test_governance_init.cpython-314.pyc` | `skills/software-project-governance/infra/tests/e2e/test_governance_init.py` | 否 | [.gitignore:13](../../.gitignore#L13) |
