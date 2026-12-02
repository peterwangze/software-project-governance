# 治理命令行行为变化与迁移说明 — 0.102.1

本文件逐片记录 0.102.1 里治理命令行的行为变化，以及调用方要做的迁移动作。总原则是对既有输出只增不改：每个命令族的退出码阶梯逐值不变，既有键的键名与键值不变，本版只增加键与行；不属于「只增」的变化在所在切片里单独写明。每个切片一个二级标题，按「范围 / 行为 / 操作者复验 / 边界」四小节写；文内 `infra/` 指 `skills/software-project-governance/infra/`。

## S1a 预期内拒绝的诊断信封（FEAT-134）

行号取自本切片合入后的代码；之后的提交会让行号漂移，以函数名与键名为准。信封的构造、码表、处置与文本渲染集中在 `skills/software-project-governance/infra/cli_diagnostics.py`。各命令族的退出码在改前改后逐值相同。

### 范围

| 命令族 | 输出信封的出口（`infra/` 内） | `error` 的类型 | 退出码（改前改后相同） |
|---|---|---|---|
| `loop` | 边界捕获 `(OSError, ValueError)`：`loop_commands.py:76-83`；`loop materials` 的 `state=invalid` 结果：`loop_materials.py:632-645` | 字符串 | 捕获退 2；`state=="invalid"` 与 verify/accept 的 iterate/escalate 退 2；其余 0（`loop_commands.py:89-91`） |
| `change-triage` | 重放路径的捕获 `change_triage.py:2778-2782`；`summary.error` 分支 `:2754-2755`；写后守卫 `:2757-2766`；写后 `commit()` 失败 `:2767-2770` | 字符串 | 四处都退 2 |
| `agent-locks-acquire` | `acquire_dispatch_locks` 的失败返回 `change_triage.py:1531-1670`，出口 `agent_locks_acquire_cli` `:1725-1727` | 字符串 | `error` 为真退 2 |
| `demand-source-revise` | `append_demand_revision` 的失败返回 `change_triage.py:1304-1395`，出口 `cmd_demand_source_revise` `:2814-2816` | 字符串 | `error` 为真退 2 |
| `review-record` | 打印内部返回载荷的出口 `review_record.py:2065-2069` | 字符串 | `error` 为真退 2 |
| `task-row-update` | `--inspect` 的失败报告：`task_row_update.py:2452-2481`，出口 `:3108-3112`；手搭的三处 `mode: result` 拒绝，信封由 `_result_refusal` 构造（`:2950-2966`）：`--refs` 解析失败 `:3095-3102`，`--operation-id` 写法不合法两处（`:3137`、`:3204`） | 字符串 | `--inspect` 找到退 0，否则退 3；手搭的三处都退 3 |
| `governance_store` 写入器族：`evidence-append`、`decision-append`、`locks-amend`、`locks-extend`、`locks-release`（`registry.py:307`、`:384`、`:409-411`） | `_emit`：`governance_store.py:3108-3128` | 布尔 | `error` 为真：`disposition=="retryable"` 退 3，其余退 2；否则 0 |
| `decision_migration` | `_emit`：`decision_migration.py:990-1012` | 布尔 | 0；拒绝 2；可重试 3（按原载荷算，`:994-997`） |
| `execution-isolation`（`isolation-write`、`isolation-snapshot`、`isolation-lease-reclaim`、`isolation-status`） | `_emit`：`execution_isolation.py:1716-1743` | 布尔 | `error` 为真或 `judge` 判负（`allowed` 为假）退 2；否则 0 |
| `goal-bridge` | `_emit`：`goal_bridge.py:1293-1313` | 布尔 | `error` 为真或裁决面（accept-delivery 的 `decision!="exit"` `:1373`、check-completion 的 `pass` 为假 `:1376`、judge 的 `any_danger` `:1395`）退 2；否则 0 |
| `closure-chain`（`run`、`status`、`finalize`、`cancel`、`reopen`、`takeover`） | `_emit_envelope` `closure_chain.py:3535-3570`，六个 `cmd_*` 各调一次（`:3612`、`:3625`、`:3652`、`:3685`、`:3707`、`:3728`） | 布尔 | `error` 为真：retryable 退 3，其余退 2；`run` 停在 blocked/awaiting-world-check 退 2；`cancel` 收敛腿未完退 3；其余 0 |
| `gate-check` | 必填参数守卫 `governance_fact_cli.py:74-82`、功能拒绝 `:83-89`；文本写到 stderr | 无（文本） | 退 2 |
| `verify_workflow` 组合根 | 根解析拒绝 `workflow_cli.py:392-397`；`Refusal` 边界 `:360-383`；文本写到 stderr | 无（文本） | 根解析拒绝退 2；`Refusal` 按命令族取 `exit_code_for` |

组合根边界的族阶梯（`skills/software-project-governance/infra/cli_diagnostics.py:184-208`，调用点是 `skills/software-project-governance/infra/workflow_cli.py:381`）：`ok` 退 0；`task-row-update` 族按 `TASK_ROW_UPDATE_EXIT_CODES`（`:82-92`）取 0、3、4、5、6，表外的码按处置落档 validation 3、conflict 4、retryable 5、manual 6（`:72-77`）；写入器族命令键（上表五个命令，加 `agent-locks-acquire` 与 `check-locks`，`:107-113`）retryable 退 3、其余退 2；`enforcement-check` 按 `ENFORCEMENT_EXIT_CODES`（`:95-100`）取 0、2、3、4；其余命令键一律退 2。`check-locks` 是打印文本的检查子命令，没有拒绝出口（`skills/software-project-governance/infra/collaboration_checks.py:321-342`）。本切片没有 `Refusal` 抛出点，这条边界目前不可达。

`decision_migration` 的可重试路径：`freeze` 取 `decision-log.md` 的目标锁（`skills/software-project-governance/infra/decision_migration.py:315`）被占且超时时抛出 `lock_contention`，`_run` 补 `disposition: retryable`（`:1015-1023`），`_emit` 退 3。

`governance_store` 的 `_emit` 先并入信封成员、后读退出码（`skills/software-project-governance/infra/governance_store.py:3116-3127`）；`skills/software-project-governance/infra/decision_migration.py:994-997` 与 `skills/software-project-governance/infra/closure_chain.py:3600-3612` 先按原载荷算退出码、再并入。并入只补载荷里没有的键，不改写已有的键。`governance_store` 的 `_emit` 只有五个调用点（`skills/software-project-governance/infra/governance_store.py:3299`、`:3315`、`:3326`、`:3347`、`:3363`），每个都是 `_run` 包着一个写入器的结果；五个写入器都带 `@_returns_payload`（同文件 `:1732`、`:1983`、`:2752`、`:2824`、`:2966`），装饰器把 `StoreError` 转成载荷时必设 `disposition` 键（`:407-425`；码未登记时值为 `null`，键仍在）。`_run`（`:3067-3088`）的 ContractViolation 分支返回带 `disposition` 的字典（`:3086`）；它直接返回 `exc.payload` 的分支只在被调函数没有装饰器时才走得到，五个写入器都有装饰器。在这五个出口上，`_TargetLock` 的竞争载荷（`:671-676`）只有 `code` 与 `detail`，它经 `_refuse` 抛出时都在写入器内部，装饰器先给它补上 `error` 与 `disposition`（`retryable`）。正常返回的拒绝载荷构造点 `_error_result`（`:377-389`）与 `_replay_payload`（`:784-800`）都带 `disposition` 键。所以经这五个 CLI 出口到 `_emit` 的拒绝载荷都带 `disposition` 键，并入不改写它，「先并入、后读退出码」给出的退出码与改前逐值相同；「带 `error`、码为 retryable、却缺 `disposition` 键」的载荷在这五个出口上不可达。

### 行为

**三处不属于只增的变化。** ① `change-triage` 写后守卫的拒绝由 stderr 的多行文本变为 stdout 的一个 JSON 信封（`skills/software-project-governance/infra/change_triage.py:2757-2766`）。② gate-check 与根解析的文本拒绝，首行在 `error:` 后多了码（`command_refused —`），并多一行「处理」（`skills/software-project-governance/infra/cli_diagnostics.py:542-552`）。③ `cmd_loop` 把 stdout 设为 UTF-8、不可编码的字符替换（`skills/software-project-governance/infra/loop_commands.py:70-73`）；信封的 `remedy` 是中文，不这样设置时非 UTF-8 管道上的 `json.dump` 写中文会以 `UnicodeEncodeError` 失败。

- **标准信封**（`refused`，`skills/software-project-governance/infra/cli_diagnostics.py:390-411`；本节其余只写行号的引用都指这个文件）：`error` 保持原字符串，新增 `code`、`disposition`、`cause`、`remedy`、`details` 五个键。未指明码时 `code` 为 `command_refused`、`disposition` 为 `validation`（`:315`）；边界捕获处的 `cause` 取原消息（`:483-485`）。
- **写入器族信封变体**（`envelope_fields`、`variant_envelope`，`:366-387`、`:419-448`）：拒绝行保留布尔 `error`（`true`）与 `detail`，新增 `cause`（取 `detail`）、`remedy`、`details`（空对象），`code`、`disposition` 缺失时一并补。读者按 `code` 与 `disposition` 分流，或用 `isinstance(error, str)`：字符串是标准信封，人读串在 `error`；布尔是变体，人读串在 `detail`。
- **裁决行**（退出非 0 而载荷没有 `error` 键）：新增五个键，不补 `error`。`isolation-write --action judge` 判负的码取 `refusals[0].reason`、说明取 `refusals[0].detail`（`skills/software-project-governance/infra/execution_isolation.py:1824-1828`）；goal-bridge 三处（`skills/software-project-governance/infra/goal_bridge.py:1373`、`:1376`、`:1395`）与 closure-chain 两处（`skills/software-project-governance/infra/closure_chain.py:3603-3608`、`:3676-3681`）同样适用。码取载荷顶层已有的码，没有则取首条拒绝理由里的码，都没有时为 `command_refused`（`:433-438`）。
- **文本出口**（`render_text`，`:536-563`）：首行 `<程序>: error: <code>`，带 `cause_key` 时在码后附 ` [<cause_key>]`，其后接 ` — <error>`；另有一行 `  处理: <remedy>`。`cause` 与 `error` 不同时另有 `  原因:` 行，`details` 另有键时另有 `  细节:` 行。文本出口是 gate-check 两处（程序名 `gate-check`）与组合根两处（程序名 `verify_workflow`）。
- **来源栈**：设 `GOVERNANCE_CLI_TRACEBACK=1`（`:463-464`）时，经 `refused_exc` 的出口把来源栈写进 `details.traceback`（JSON）或以两格缩进附在文本末尾（`:486-501`、`:558-562`）；异常未经抛出时栈由 `traceback.extract_stack()` 合成（`:488-494`），合成失败时退化为不带栈、不报错（`:498-499`）。写入器族的出口不经 `refused_exc`，`details` 不带栈。
- **逃出既有出口的异常**：组合根边界原样抛出（`skills/software-project-governance/infra/workflow_cli.py:376-379`），仍是 traceback、退 1；`cmd_loop` 只捕 `OSError` 与 `ValueError`（`skills/software-project-governance/infra/loop_commands.py:78`）。
- **未登记的码**：`envelope_fields` 抛 `ValueError`（`:374-377`），写入器族出口吞掉异常、原样打印、退出码照旧（`skills/software-project-governance/infra/governance_store.py:3116-3124`、`skills/software-project-governance/infra/decision_migration.py:998-1010`、`skills/software-project-governance/infra/execution_isolation.py:1732-1741`、`skills/software-project-governance/infra/goal_bridge.py:1302-1311`、`skills/software-project-governance/infra/closure_chain.py:3550-3570`）。

逐处「改前 → 改后」（退出码均不变）：

| 出口 | 改前 | 改后 |
|---|---|---|
| `task-row-update --inspect` 失败报告 | 只有 `error`、`found`、`mode`、`observed_revision` 等原有键 | 另有五个键；`details.cause_key` 在缺文件时为 `target_not_found`、不可读时为 `target_unreadable`、行定位失败时不设（`task_row_update.py:2463-2481`）；退 3 |
| `task-row-update` 手搭的三处 `mode: result` 拒绝：`--refs` 解析失败，`--operation-id` 写法不合法两处（`--refresh-suffix`、`--dry-run`） | 只有 `mode`、`result`（`result` 里 `operation_id`、`code`、`detail`） | 顶层另有 `error`（字符串，与 `detail` 同文）加 `code`、`disposition`、`cause`、`remedy`、`details` 五个信封成员，连同原有的 `mode`、`result` 共八个顶层键；`result` 里的三个键逐值不变（`task_row_update.py:2950-2966`）；退 3 |
| `decision-migration` 拒绝 JSON | `error`、`code`、`disposition`、`detail` | 另有 `cause`（与 `detail` 同文）、`remedy`、`details` |
| `isolation-write` 拒绝 | `error`、`code`、`disposition` | 另有 `cause`、`remedy`、`details` |
| `isolation-write --action judge` 判负 | `allowed` 为假，其余没有信封键 | 另有五个键，仍无 `error` |
| `goal-bridge` 拒绝 | `error`、`code`、`disposition` | 另有 `cause`、`remedy`、`details` |
| `goal-bridge --action judge` 判负 | `any_danger` 为真，没有信封键 | 另有五个键（`code` 为 `command_refused`），仍无 `error` |
| `closure-chain` 子命令，closure 编号格式不对 | `error`、`code`（`schema_violation`）、`disposition`（`validation`）、`detail` | 另有 `cause`（与 `detail` 同文）、`remedy`（`CLOSURE_VALIDATION_REMEDY`，「按 `cause` 修正输入后重试」，`cli_diagnostics.py:141`）、`details`；退 2 |
| `closure-chain` 的 `finalize`、`cancel`、`reopen`，编号格式合法但不存在 | `error`、`code`（`cross_record_violation`）、`disposition`（`validation`）、`detail`、`closure_id` | 另有 `cause`（与 `detail` 同文）、`remedy`（同上一行）、`details`；退 2 |
| `verify_workflow` 根解析拒绝 | stderr 一行报错、退出 2 | stderr 两行：首行在 `error:` 后多出 `command_refused —`，另加「处理」行；退出码不变 |
| `gate-check` 功能拒绝 | stderr 1 行 | stderr 2 行：首行在 `error:` 后多出 `command_refused —`，另加「处理」行 |
| `change-triage` 写后守卫 | stderr 多行文本 | stdout 一个 JSON 信封：问题清单在 `error`、`cause` 与 `details.guard_issues`，补救在 `remedy`（`change_triage.py:2757-2766`） |

`closure-chain` 的 `remedy` 由出口助手 `_emit_envelope` 选（`closure_chain.py:3535-3570`，选句在 `:3563-3565`），选句不读 `detail`。拒绝（`error` 为真）按处置选：处置是 validation 的用 `CLOSURE_VALIDATION_REMEDY`「按 `cause` 修正输入后重试」（`cli_diagnostics.py:141`），不指向 `status --closure-id`；其余处置（例如 retryable 的锁竞争）用「按 `cause` 处理后重试；逐 closure 的当前状态用 `status --closure-id <ID>` 查看」。裁决行（非零退出、没有 `error` 键：`run` 停住退 2、`cancel` 收敛腿未完退 3）一律用后一句；拒绝的处置缺失时取前一句。按文字选的话，一句文案一改就静默退回「拿不存在的编号去查」。`status` 对格式合法但不存在的编号不是拒绝：退 0，输出 `closure_id`、`found`（`false`）、`journal`，不带信封；`takeover` 对格式合法但不存在的持票编号同样退 0、不带信封（输出里 `generation` 为 1，`holder_closure_id` 为该编号）。

迁移动作：

- 只读 `error`、`code` 与退出码的调用方不需要改。
- 对拒绝输出做整字典相等或键集合相等比较的调用方，期望值要加上新的键。
- 按行数读文本输出的调用方，stderr 要多算一行「处理」，首行的内容也有上表所列的变化。
- `change-triage` 写后守卫的调用方改读 stdout 的 JSON。
- 需要来源栈时设置 `GOVERNANCE_CLI_TRACEBACK=1`；不设时输出里没有栈。
- 写入器族与裁决行的调用方不用「有没有 `code` 键」判断拒绝，用 `error` 的真值。

### 操作者复验

以下命令从仓库根执行，在一个用完即删的空目录上运行：命令里的 `<空目录>` 是该目录的路径。表中 `loop start` 缺少 `--goal` 和 `--acceptance`，退出 2，空目录保持原样。closure-chain 的 `finalize`、`cancel`、`reopen` 对不存在的编号会在该目录下留下 `.governance/closure-locks/` 的一个锁文件。`task-row-update` 不带输出开关时缺省输出 JSON，与带 `--json` 相同；带 `--text` 时手搭的三处拒绝只打印 `operation`、`code`、`detail` 三行，顶层的信封成员不显示，退出码相同，要看信封用 JSON。环境变量按所用 shell 的写法设置，表中是 bash 写法。覆盖这些出口的测试分四个文件：信封助手与守卫的测试在 `skills/software-project-governance/infra/tests/test_cli_diagnostics.py`（守卫含 `test_decision_migration_fail_codes_and_store_error_sites`）；decision-migration 出口的端到端在 `skills/software-project-governance/infra/tests/test_decision_migration.py`（`EmitEnvelopeTests`，该族每个码各一条，共六条）；closure-chain 出口的在 `skills/software-project-governance/infra/tests/test_closure_chain.py`；task-row-update 手搭拒绝的端到端在 `skills/software-project-governance/infra/tests/test_task_row_update.py`（`RefsRefusalEnvelopeTests`：`--refs` 两例，两处 `--operation-id` 各一子测试）。

| 命令 | 退出码 | 期望现象 |
|---|---|---|
| `python skills/software-project-governance/infra/verify_workflow.py --project-root` | 2 | stdout 为空；stderr 两行：首行 `verify_workflow: error: command_refused — --project-root requires a path`，第二行「处理: 按 `cause` 修正输入后重试；参数形态用 `<command> --help` 查看，机器可读状态用 `--json` 查看」 |
| `GOVERNANCE_CLI_TRACEBACK=1 python skills/software-project-governance/infra/verify_workflow.py --project-root` | 2 | stderr 同上一条的两行，其后是两格缩进的栈：两段 `Traceback (most recent call last):`，前一段止于 `IndexError: list index out of range`，后一段止于 `ValueError: --project-root requires a path` |
| `python skills/software-project-governance/infra/verify_workflow.py --project-root <空目录> gate-check G6` | 2 | stdout 为空；stderr 两行：首行 `gate-check: error: command_refused — gate-check requires --unit and --review from this unit and iteration`，第二行「处理: 按 `cause` 修正单元/门/回执参数后重试；状态用 `loop status --unit <id> --json` 查看」 |
| `python skills/software-project-governance/infra/verify_workflow.py --project-root <空目录> task-row-update --file nope.md --task NOPE-9 --inspect --json` | 3 | stdout 一个 JSON：`error` 与 `cause` 都是 `target file not found: <路径>`，`code` 为 `schema_violation`，`disposition` 为 `validation`，`details` 为 `{"cause_key": "target_not_found"}`，`remedy` 为「按 `cause` 修正目标文件或任务编号后重试；`inspect` 只读，可原样重跑」，另有 `mode`、`found`（`false`）、`observed_revision`（`null`）、`target_file`、`task_id` |
| `python skills/software-project-governance/infra/verify_workflow.py --project-root <空目录> task-row-update --task NOPE-9 --refs 探针 --json` | 3 | stdout 一个 JSON，共八个顶层键：`mode` 为 `result`；`result` 里 `operation_id` 为 `null`、`code` 为 `schema_violation`、`detail` 为 `--refs entry '探针': expected 'kind=value' with kind one of the contract's evidence reference kinds`；顶层另有 `error` 与 `cause`（都与这条 `detail` 同文）、`code`（`schema_violation`）、`disposition`（`validation`）、`remedy`（「按 `cause` 修正 `--refs` 的写法后重试」）、`details`（`{"cause_key": "refs_invalid"}`）；空目录里没有写出文件 |
| `python skills/software-project-governance/infra/verify_workflow.py --project-root <空目录> task-row-update --task NOPE-9 --reason r --file nope.md --operation-id bad --refresh-suffix --json` | 3 | 输出与上一条同形（八个顶层键）：`error`、`cause` 与 `result.detail` 同为 `malformed operation id refused (pass --operation-id as 'op-' + 32 hex, or omit it to mint one): operation_id: operation id 'bad' does not match 'op-[0-9a-f]{32}' (frozen form: 'op-' + uuid4 hex, e.g. generate via new_operation_id())`；`remedy` 为「按 `cause` 修正 `--operation-id` 的写法后重试」，`details` 为 `{"cause_key": "operation_id_invalid"}`；动手之前就被拒，空目录里没有写出文件 |
| `python skills/software-project-governance/infra/verify_workflow.py --project-root <空目录> task-row-update --task NOPE-9 --from dev --to review --reason r --file nope.md --operation-id bad --dry-run --json` | 3 | 输出同上一条 |
| `python skills/software-project-governance/infra/verify_workflow.py --project-root <空目录> loop start --unit NOPE-9 --tier inner` | 2 | stdout 一个 JSON：`error` 与 `cause` 都是 `a goal and verifiable acceptance condition are required`，`code` 为 `command_refused`，`disposition` 为 `validation`，`remedy` 为「按 `cause` 补全契约后重试：loop start --unit NOPE-9 --tier inner --goal "<目标>" --acceptance "<可验证条件>"」，`details.cause_key` 为 `incomplete_contract` |
| `python skills/software-project-governance/infra/decision_migration.py --gov-dir <空目录> verify --migration-id M-X` | 2 | stdout 一个 JSON：`error` 为 `true`，`code` 为 `revision_conflict`，`disposition` 为 `conflict`，`cause` 与 `detail` 同文，`remedy` 为「按 `cause` 处理后重试；授权状态与迁移新鲜度用本命令的 `status` 子命令查看」，`details` 为 `{}` |
| `python skills/software-project-governance/infra/verify_workflow.py --project-root <空目录> evidence-append --task NOPE-9 --type 治理记录 --description 无目标对齐字样 --basis 探针 --artifacts 探针 --refs 探针` | 2 | stdout 一个 JSON：`error` 为 `true`，`code` 为 `schema_violation`，`disposition` 为 `validation`，`cause` 与 `detail` 同文（`--refs[0]: expected kind:value, got '探针'`），`remedy` 为「按 `cause` 修正后重试；锁竞争与限流可原操作重试（同一 operation id 会重放）」，`details` 为 `{}` |
| `python skills/software-project-governance/infra/closure_chain.py --project-root <空目录> status --closure-id NOPE-9` | 2 | stdout 一个 JSON：`error` 为 `true`，`code` 为 `schema_violation`，`disposition` 为 `validation`，`cause` 与 `detail` 同文（`status: closure_id: closure id 'NOPE-9' does not match 'closure-[0-9a-f]{32}' (generate via new_closure_id())`），`remedy` 为「按 `cause` 修正输入后重试」，`details` 为 `{}`；空目录里没有写出文件 |
| `python skills/software-project-governance/infra/closure_chain.py --project-root <空目录> finalize --closure-id closure-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --commit-sha 0000000000000000000000000000000000000000` | 2 | stdout 一个 JSON：`error` 为 `true`，`code` 为 `cross_record_violation`，`disposition` 为 `validation`，`cause` 与 `detail` 同文（`closure closure-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa has no journal — nothing to finalize`），`remedy` 同上一条，`details` 为 `{}`，另有 `closure_id`；空目录里留下一个文件 `.governance/closure-locks/closure-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.lock` |

### 边界

- `governance-write-guard` 管理模式（`--activate-block`、`--break-grant` 等）的拒绝仍是一行 stderr 文本、退出 2，不带 `code/disposition/remedy`；步一不改，步二 S1b 开工时接入信封。
- `decision_migration freeze` 在缺 `decision-log.md` 时退 1、带 traceback；这是既有异常路径，不经 `_emit`。
- `task-row-update` 由写入器 API 返回的结果面不带信封：`mode` 为 `result`，拒绝在 `result` 里，带 `code` 与 `detail`（例如 `skills/software-project-governance/infra/task_row_update.py:3222-3247`）；本切片没有给它们增信封成员。
- `task-row-update` 的试跑（带 `--dry-run`，`skills/software-project-governance/infra/task_row_update.py:2627-2708`）输出里 `mode` 为 `dry-run`，可以带 `refusal`（`code` 与 `detail`）与为假的 `would_execute`。这是预览结论，不是裁决面：命令在报告「照这个入参执行会被拒」，自己没有拒绝；这种载荷没有 `error` 键，不带信封成员。退出码按预览结论算（`:3218-3220`）：`would_execute` 为真退 0，否则按 `refusal` 的 `code` 取该族的结果码表。
- `agent-locks-acquire` 的写后自检失败是 stderr 的文本数行、退出 2，不带信封（`skills/software-project-governance/infra/change_triage.py:1730-1740`）。
- 写入器族带 `--text` 的命令遇到拒绝时输出的仍是 JSON（`skills/software-project-governance/infra/execution_isolation.py:1877-1882`、`skills/software-project-governance/infra/goal_bridge.py:1428-1431`）；`render_text` 的首行消息取自 `error`（`skills/software-project-governance/infra/cli_diagnostics.py:545`），变体的文本渲染不在本切片。
- argparse 自己的用法报错不走信封：例如 gate-check 缺位置参数 `gate_id` 时，stderr 是 usage 加一行 `verify_workflow gate-check: error: the following arguments are required: gate_id`，退出 2。

## S23 任务行状态格单一读取器与 `--anchor` 回填（FIX-472）

行号取自本切片合入后的代码；之后的提交会让行号漂移，以函数名与键名为准。文内 `infra/` 同样指 `skills/software-project-governance/infra/`。

### 范围

本切片给任务表的状态格一个读取器（六条判定次序，首轮命中即定），并给写入器加 `--anchor` 回填面；状态列的定位、读取与拼接、回执取同一来源。

| 面 | 代码位置（`infra/` 内） | 说明 |
|---|---|---|
| 单一读取器 | `task_priority.py:390`（`read_task_state_with_span`），包装 `:452`（`read_task_state`） | 依次为 ① 带操作锚且词形链首轮命中 `committed`；② 格首标记或格首词形；③ 格内含 ✅；④ 六个活跃标记；⑤ 其余词形链命中；⑥ 无标记。返回的决定区间供写入器拼接 |
| 标记表与派生 | `task_priority.py:361`（`_STATUS_MARKER_STATES`） | `_ACTIVE_MARKER_STATES` 由它派生；`_NON_CANDIDATE_MARKERS` 逐项不变（🔴 一类里没有 🔄） |
| 状态列定位 | `task_priority.py:1706`（`_row_status_index`）、`:1731`（`_row_status_columns`）、`:1747`（`task_row_layout`）、`:707`（`split_row_raw`） | 带表头的表里行宽等于表头宽时取声明的状态列（空格也认）；行宽不等或没有表头时取最后一个非空格；无尾管道的行以末个竖线之后的内容为末格，末个竖线之后只有空白时才把尾部空白当后缀（切分与重拼同一约定）；行号、列号与切分出自解析源的同一次 |
| 写入器定位与拼接 | `task_row_update.py:618`（`detect_row_state`）、`:746`（`_locate_row_with_column`）、`:905`（`build_candidate_row`） | 首列 ID 的行形只在已识别的首列 ID 任务表里定位；不在任何已识别表里的裸夹具行只认恰好 7 个原始格；没有声明列的行，写入只在定位格是末格时落笔，否则拒绝定位；拼接取读取器返回的决定区间，目标状态的规范形已在格内时只补锚 |
| `--anchor` | `task_row_update.py:1866`（`execute_anchor`）、`:1377`（`_classify_anchor_cell`）、`:1775`（`_require_anchor_machine_facts`）、`:1245`/`:1264`（`_project_owner`/`_runtime_lock`）、`:1290`（`_locked_replay`）、`:1426`（`_commit_row_and_receipt`） | 两类格：无标记（声明状态）与无锚 `committed`（只补锚）。声明 completed/committed 的机器事实：有单元走 `require_task_exit`，无单元走 `change_triage._archive_completed_ids`，都在运行时文件写锁内做 |
| 回执 | `task_row_update.py:1743`、`:1849`、`:2368` | 翻转、补锚、后缀对齐三类回执都新增 `status_cell_before`（改写前状态格核心文字，逐字节；键只增） |
| CLI 入口 | `task_row_update.py:2908`（`--anchor`）、`:2919`（`--state`）、`:2969`（`_run_anchor_mode`） | `--anchor --state <state> --basis <依据>`；`--anchor` 与 `--inspect`/`--refresh-suffix`/`--dry-run` 不组合 |

链仍有两份副本：`task_priority.py:344` 与 `archive_parsing.py:326`（后者按设计不导入同伴），由逐字节比对守卫钉住；收敛另立任务。

### 行为

行为：写入器读数变化（读取侧完成判定只在两类格上变，见下）：本仓与基线的读数差共三类 17 行。14 行由 committed 变 completed：无锚的手写「✅ committed（…）」格先认格首对勾，不再认其中的 committed 词形（FIX-483、485、486、514 至 524）。1 行 REL-103 由 committed 变 completed：操作锚被后加的叙述包进同一个括号，严格的操作锚正则认不出，于是走格首对勾（「边界」小节写的那种情形）。2 行由 None 变 completed：旧读取器不认「已验收」「已完成」这两个完成词形；格首是对勾，按②读出（AUDIT-169、FEAT-112）。消费项目里有 2 行读数变化：committed 变为 completed，对应任务号记在本仓治理记录里。消费项目里有 64 行读数变化：读不出变为读得出（63 行读 completed，1 行读 dev），对应任务号记在本仓治理记录里。消费项目里有 3 行读数变化：review/blocked 变为 completed，对应任务号记在本仓治理记录里。读取侧的变化有两类：格首是非对勾的状态记号而叙述带 ✅ 的格，与格首是状态词形而叙述带 ✅ 的格，都由完成改为在途（两仓今天没有这样的行）。写入侧新增一种拒绝：没有声明列的行（没有表头的表里的行、表头没有「状态」列的表里的行、行宽不等于表头宽的行）在定位格之后还有空格时，`--anchor` 与 `--to` 拒绝定位，remedy 按成因分两句——表没有表头、或表头没有「状态」列的（含裸夹具行）给两条出路（在表头里声明状态列后重跑 `--anchor`——没有表头的补上模板的表头行，有表头的加一列「状态」——或在末格手写标记后改用 `--to`），行宽不等于表头宽的只给「改回表头宽度后重跑」一条、不给手写状态标记的出路；改前会把标记写进邻格；读取不变。不在任何已识别表里的裸夹具行，只有恰好 7 个原始格的才定位得到（改前不限宽）。

### 操作者复验

以下命令从仓库根执行。先建一个用完即删的样例目录 `<样例目录>`，在其中写入 `.governance/plan-tracker.md`（七列任务表；第三行刻意留空状态格、邻格含词形）。拒绝路径在走到目标锁后会留下 `<目标>.lock` 伴生文件（基线既有行为）。

```text
| 优先级 | ID | 描述 | 依据 | 版本 | 执行面与验收 | 状态 |
| --- | --- | --- | --- | --- | --- | --- |
| **P1** | FIX-9201 | 手写行 | — | 0.102.1 | deliver | 待定 |
| **P1** | FIX-9202 | 空状态格 | — | 0.102.1 | 验收 review 通过 |  |
```

| 命令 | 退出码 | 期望现象 |
|---|---|---|
| `python skills/software-project-governance/infra/task_row_update.py --file <样例目录>/.governance/plan-tracker.md --task FIX-9201 --inspect --json` | 0 | `found` 为真，`state` 为 `null`（无标记读 None，不再是词形猜测） |
| `python skills/software-project-governance/infra/task_row_update.py --file <样例目录>/.governance/plan-tracker.md --task FIX-9201 --anchor --state dev --basis 存量手写行补锚 --json` | 0 | 状态格变为 `🔄 进行中 〔op-<32hex>〕`；旁文件 `plan-tracker.md.ops.jsonl` 多一行回执，`action` 为 `anchor`、`declared_from` 为 `handwritten`、`status_cell_before` 为 `待定`；其余格逐字节不变 |
| `python skills/software-project-governance/infra/task_row_update.py --file <样例目录>/.governance/plan-tracker.md --task FIX-9202 --anchor --state completed --basis 无事实 --json` | 3 | `code` 为 `cross_record_violation`；`detail` 带可执行的 `loop start --unit FIX-9202 --tier inner --goal <goal> --acceptance <criterion>`；零行写入（拒绝路径会留下目标 `.lock` 伴生文件）、无回执 |
| `python skills/software-project-governance/infra/task_row_update.py --file <样例目录>/.governance/plan-tracker.md --task FIX-9202 --inspect --json` | 0 | `state` 为 `null`——空的状态格读 None，邻格的 `review` 不冒充状态 |
| `python skills/software-project-governance/infra/task_row_update.py --file <样例目录>/.governance/plan-tracker.md --task FIX-9202 --anchor --state dev --basis 空状态格补锚 --json` | 0 | 只写声明的状态列（0-based 第 6 格），邻格 `验收 review 通过` 逐字节不变 |

对任意一份 plan-tracker 只读重放两侧读数（不写任何 `.governance`）：

```bash
python -I -c "import sys; sys.path.insert(0, 'skills/software-project-governance/infra'); import plan_status, task_priority as tp, task_row_update as tru; text = open(sys.argv[1], encoding='utf-8').read(); [print(t.task_id, tru.detect_row_state(tru.locate_task_row(text, t.task_id)[1]), tp.read_task_state(t.status), tp._status_is_completed(t.status)) for t in tp.parse_task_dependencies(text)]" <plan-tracker.md>
```

覆盖本切片的测试在 `skills/software-project-governance/infra/tests/test_rel108_s23_row_state.py`（读取器、区间、状态列、回执、机器事实、拼接与守卫）与 `skills/software-project-governance/infra/tests/test_fix393_writer_terminal_states.py`（链恰好两处的守卫）。

### 边界

边界：状态格叙述含 BLOCKED 或 ⛔ 的完成态行，--to committed 会被拼接自检拒绝（逐行清单见版本计划）；REL-103 的操作锚被后加的叙述包进同一个括号，严格正则认不出，读成 completed。`--inspect`、`--dry-run` 与 `--anchor`、`--to` 共用同一个定位函数：没有声明列、定位格又不是末格的行，四个入口都报 `cross_record_violation`、零写入——这是拒绝定位，不是读不出状态；拒绝文字按成因分两句，表没有表头或表头没有「状态」列的，与行宽不等于表头宽的，各一句；`task-priority-analysis` 的完成判定对这类行仍按最后一个非空格读。行宽比表头窄而末格非空的行，定位格是末格，照改前写进末格；两仓活表没有这种行。

## 判定不再逐段重探目录规则（FIX-607）

### 范围
`isolation-write`（begin / end / judge）、`isolation-snapshot`、`isolation-lease-reclaim`、`isolation-status`，以及引擎分派到它们的入口——`infra/execution_isolation.py` 里 `_domain_key` 的全部调用点。各命令的输出键、键值与退出码阶梯与改前逐值相同；唯一不属于「只增」的变化是观察窗口内纯读判定的冲突结论，见「边界」。

### 行为
- 改前：每算一次 `domain_key` 都对路径的每一段重新探测目录是否区分大小写（`_directory_case_sensitive`：一次 scandir、一次 samefile 即两次 stat；没有可用条目时再开一次目录句柄读标志）。一次 judge_write 判一个两段的域要算四次键，合计 8 次 scandir、16 次 stat。
- 改后：`_domain_key` 改调 `_directory_rule`。目录自己亮出来的规则（经目录项、或 NTFS 上经标志读到的布尔值）按目录的绝对路径记在进程内的一张表里（`_DIRECTORY_RULES`，上限 1024 条，到上限整体清空），连续的纯读判定（judge、status）每个目录只探一次。相对路径按「当前目录 + 路径」作键。
- 何时清空：五个会写状态的操作（begin、end、snapshot、release 与 recover、lease-reclaim）的第一行，以及状态锁退出时。授予写槽的判定用的永远是这一次操作里新读到的规则；命令行每次调用是一条新进程，没有跨调用的记忆。
- 不记忆的答案每次照旧现算：目录不存在时的继承值、没有可用条目又读不到标志的返回、非布尔的返回。`domain_key` 的取值、不区分大小写目录上的折叠、区分大小写目录上的不折叠、符号链接目录项、目录不存在时的继承，与改前逐字相同——探测函数一字未改，改的只是它被调用的次数。10 毫秒预算与计时用例 `test_judge_write_wall_clock_under_10ms` 的断言一字不改。

### 操作者复验
- 判定开销的量测方法：在仓库根执行 `python -m pytest skills/software-project-governance/infra/tests/test_execution_isolation.py -q -p no:cacheprovider -k test_judge_write_wall_clock_under_10ms`，每次一条新进程，设 `PYTHONDONTWRITEBYTECODE=1`、不设 `PYTHONPATH`。用例对一个带活性租约的域连续判定 9 次，取墙钟时间的第 5 小，断言小于 0.010 秒。首判仍要对路径上的每个目录各探一次（夹具里 3 次），这一次被 9 次取第 5 小吸收，所以这条用例量的是其后热判定的开销。预算是产品侧「一次判定的开销不超过 10 毫秒量级」，用例是它在测试环境里的量尺；两者冲突时先修产品，不动量尺。
- 不再逐次重探的守卫：同一文件里的 `DirectoryRuleMemoTests`（8 条）——目录未变时第二次判定零次探测；写操作边界清空（锁外的规范域去重也算，异常穿出状态锁时同样清空）；清空之前取到的观察不越过写操作边界；表到上限整体清空且不超过上限；不存在的目录每次照旧现算；相对路径按当前目录锚定，锚不定时直接现算。读数：改前剖析 60 次调用共 0.957 秒，其中探测 0.773 秒；改后纯读判定不再探测，剩下的是读状态文件与租约文件的属性查询和 3 次句柄打开。改后实测（2026-11-30，本机，60 次调用）：中位数 1.68 毫秒（最小 1.34、最大 4.94；逐次读数的第一个值 4.9 毫秒是首判）；另一次同夹具的剖析不限条数地按名字取调用次数，`_directory_case_sensitive`、`nt.scandir`、`nt.stat` 都不出现（0 次），`nt._getfinalpathname` 120 次。

### 边界
- 观察窗口：从一个目录第一次被观察到下一次写操作之间（进程开始后的第一段也在内），若有人用 fsutil、WSL 等手段改了某个已存在目录的大小写规则，或把目录删掉重建，纯读的 judge 与 status 沿用旧规则，要到下一次写操作才重新观察。原不区分、现区分：本进程仍把两个此刻已不同的文件名折成一个键——对改前写入的存量键，纯读多报一次冲突（偏安全）；对改后由别的进程按新规则写入的存量键（不折叠），折出来的键对不上，纯读漏报冲突（偏危险）。原区分、现不区分：本进程仍不折叠，同一文件的两个拼写算成两个键，纯读漏报冲突（偏危险）；它要求目录先被显式设成区分、再在同一个进程的两次纯读之间被改回。两个方向都不影响授予：授予写槽的判定永远在本次写操作首行清空之后。
- 写进状态与锁文件的 `domain_key` 仍是写入当时的值，这一点与改前相同。回退：回退本提交即可；没有落盘格式变化，没有要迁移的数据，没有新增开关或环境变量。

## S5 `unresolved_blockers` 写入与读取同源（FIX-559）

行号取自本切片合入后的代码；之后的提交会让行号漂移，以函数名与键名为准。

### 范围

`review-record` 登记处三判的拒绝出口；Check 30 的采集器、V5 第三段与文件渠道（`review_domain.py`）；提交门重读 `review_facts._record`；机器回执与证据行的写入点（不变）。三判在 `review_record._registration_blocker_conflicts`（`review_record.py:559`），登记处调用点 `review_record.py:1786`；拒绝载荷为 `code=conflict_report_vs_record`、`disposition=conflict`，`review-record` 打印 JSON 后以退出码 2 结束（`review_record.py:2069`）。

### 行为

键后写成冒号的声明（`unresolved_blockers: 0`、`unresolved_blockers：0`）：改前读取侧不认，读成无效；改后对生效日当天及之后写下的证据行按等号写法同判，生效日之前写下的带日期证据行照旧。文件渠道没有日期，手写记录文件里的冒号写法升级后即按等号认。协议仍只写等号。

登记更严（Architect 裁定 R3，2026-11-29）：`review-record` 在登记时对结论为 APPROVED_WITH_NOTES 的报告多过三判——一处声明都没有的、键后带非零数的（含表格格内、标签之后、行内引用里）、声明后带白名单之外余文的（值后还有文字或句号、键独占表格一格），一律拒绝——没有声明的，消息说明报告里没有声明并给出写法；另两判消息点出那一行并给出写法。首格是键的表格行与行首的声明形走原有的字段冲突消息，列出字段、不点行号。只是提到键的行、标题、记号包住的零、围栏示例与注释里的键不拒（四个空格缩进的示例行不算围栏——改前行内码、引用块、缩进里的键都被忽略，现在这三处的键照判）；值后只跟分隔符（空白、括号、逗号、分号、斜杠）的行内零不拒。提交门重读在白名单模式下与登记处同一套取字段，登记放行的报告重读必放行。记录日期早于生效日的，重读先用旧规则，旧规则报冲突的再按白名单判一次——合入当天到生效日之前登记的记录日期早于生效日、登记时却按白名单判，不补这一步会登记放行、提交被挡。

登记更严对现行写法的影响（2026-11-29，返工后干跑普查）：消费拷贝 131 份可读的 APPROVED_WITH_NOTES 报告里 19 份（约 15%）登记会被拒——键后带非零数 4 份（都是复述前几轮的阻断数）、声明形余文不在白名单 15 份（其中键独占表格一格 1 份）；本仓 41 份里 2 份——没有声明 1 份、声明形余文不在白名单 1 份。拒绝消息点出那一行并给出写法——走原有字段冲突消息的那几份只列出字段、不点行；复述前几轮数字时不要带这个键，或放进围栏示例。数字取自返工后在产品代码上的干跑普查，逐份归因见版本计划。

### 操作者复验

- 三判各一例被拒，后两判的消息点出那一行；
- 白名单内的注解登记通过；
- 冒号写法与等号写法同判；
- 合入前后 Check 30 与 Check 21 违例数不增、没有告警变成违例；
- 合入后重读普查不多出冲突。

覆盖用例在 `skills/software-project-governance/infra/tests/test_fix559_blocker_whitelist.py`（`BlockedWhitelistRegistrationTests`、`BlockedWhitelistRegistrationMessageTests`、`BlockedWhitelistReadTests.test_fix559_colon_forms_pair_with_equals`）；按记录日期选模式（重读先用旧规则、报冲突的再按白名单判一次）的用例在同一文件的 `BlockedWhitelistTransitionTests`。

### 边界

机器回执与证据行仍写裸 `unresolved_blockers=0`。只是提到键的行、标题、不带值的键、围栏示例里的键不判；不带键的非零叙述机器看不见，归审查者。复述前几轮的阻断数时带键会被拒，去掉键或放进围栏示例。生效日之前写下的带日期证据行与记录照旧（提交门对旧记录比改前略宽：旧规则下可证明为零的带注解令牌，改前报冲突、现在放行；旧规则报冲突的再按白名单判一次，两份都报冲突才报冲突）；文件渠道没有日期，一律按白名单判，手写记录文件里带白名单外余文的零升级后按白名单判（消费拷贝今天 6 份）。冒号写法只在白名单模式下认。协议仍只写等号。

等号两侧带空格、值后又带余文的写法（`unresolved_blockers = 0 P3=8`）不在白名单里，登记会被拒；冒号写法不受这一条影响，冒号前后的空白不计。键被加粗或反引号包住、后面再跟冒号与非零数的写法（`- **unresolved_blockers**: 01`）仍被拒，拒绝消息是原有的字段冲突消息，列出冲突的字段、不点行号；首格是键的表格行与行首的声明形也走这条消息。

## S11b `locks-amend` 的 `--add-file` 可重复给与回执语义（FIX-597）

### 范围

`governance_store` 的 `locks-amend`、`locks-extend`、`locks-release` 的成功输出；`locks-amend` 的 `--add-file`、`--ttl-seconds`、`--extend-by` 帮助；`agent-locks-acquire` 的 `--files` 帮助文字（只改帮助，不改它的行为）。

### 行为

改前 `--add-file` 重复给只留最后一个；改后每个选项给一个仓库相对路径，全部目标在同一次事务内校验与写入，任一目标不合法则整体拒绝、零写入。操作指纹由单值 `add_file` 改为序列 `add_files`（规范化、去重、排序）。改前新 `operation-id` 的首次执行报 `replayed: true`；改后报 `false`、`replay_source` 仍是 `apply`；同一 `operation-id` 重放仍报 `true`、来源 `ledger`。成功输出只增不改：`locks-amend` 增 `held_files`、`held_count`，带调档参数时增 `ttl_scope`、`retuned_count`；`locks-release` 增 `released_files`、`released_count`。

### 操作者复验

以下两行在同一临时消费项目的根目录执行。`FIX-100` 已持有 `docs/a.md`，`docs/b.md` 和 `docs/c.md` 均存在。将 `<插件安装根>` 换成本机路径。第一次使用项目中尚未登记的操作号；第二次沿用同一个号。

```text
python "<插件安装根>/skills/software-project-governance/infra/verify_workflow.py" --project-root . locks-amend --task FIX-100 --reason retune --operation-id op-11111111111111111111111111111111 --add-file docs/c.md --add-file docs/b.md
python "<插件安装根>/skills/software-project-governance/infra/verify_workflow.py" --project-root . locks-amend --task FIX-100 --reason retune --operation-id op-11111111111111111111111111111111 --add-file docs/c.md --add-file docs/b.md
```

两次均退出 0。首个结果的 `held_files` 含上述三个路径，`held_count` 为 3，`replayed` 为 false、`replay_source` 为 apply；第二个结果的 `replayed` 为 true、`replay_source` 为 ledger，锁表字节相同。实现见 `infra/governance_store.py:784` 的回执构造、`infra/governance_store.py:2825` 的补锁入口和 `infra/workflow_cli_operations.py:496` 的获取锁帮助。

该 ledger 重放示例使用升级后新登记的 operation-id。升级前已成功的同号补锁也会报 operation_id_conflict，实际锁表及旧回执保持原样，已完成的动作无需重提。

### 边界

升级前登记、仍为 pending 的 locks-amend 操作不能用原命令续上——以同一 `operation-id` 重提得到 `operation_id_conflict`（拒绝，不丢数据）。这类条目留在账本里即可，不要手工改账；是否重提、以什么参数重提，按当时 `agent-locks.json` 的读数定。按 `replay_source` 分流的调用方不受影响；按 `replayed` 的字面判断首执的脚本要改读 `replay_source`。

## 任务行写入守卫比对写入器收据（FIX-581）

### 范围

`governance-write-guard` 对账 `.governance/plan-tracker.md` 中状态格末尾带机器锚 `〔op-…〕` 的任务行。任务状态族（`task_status`）默认使用 WARN，升级不会自动启用 BLOCK。`task-row-update` 继续使用原有收据格式。守卫与写入器共用 `infra/task_row_update.py` 的 `row_operation_id` 和 `row_sha256`。

### 行为

先前只要锚还在，手改标题或验收格就不会触发告警。现在，守卫用锚的操作号在 `.governance/plan-tracker.md.ops.jsonl` 中查找写入器收据，再将整行的 UTF-8 SHA-256 与收据的 `row_after_sha256` 比较。摘要有差异时报「写后摘要不等」。该操作号无对应收据时报「收据缺失」。如果整本台账缺失或不可读，先恢复台账再复跑。

两种告警都会留下 `open` 违规。受控直写非状态格的来由仍按 DEC-449 记入证据行或决定记录。当 `task-row-update` 经合法迁移、刷新或补锚写下覆盖当前整行的新收据后，复跑守卫会把原违规转为 `consumed`。无锚变更和锚后另有叙述的行仍走原有无凭证提示。

### 操作者复验

1. 在独立临时项目中准备一条经写入器转入 `review` 的任务行及其收据。下述子命令均接在 `python "<插件安装根>/skills/software-project-governance/infra/verify_workflow.py" --project-root "<临时项目>"` 之后。保留默认 WARN，连续运行两次 `governance-write-guard`，建立并确认基线。
2. 只改该行的验收格并复跑守卫。孤立样例仍输出 `Result: PASS`，告警显示「写后摘要不等」和完整旧锚，`.governance/.write-guard-violations.json` 多一条 `open`。执行 `task-row-update --task <任务号> --from review --to approved --reason "迁移复验"` 后复跑，原违规变为 `consumed`。
3. 在临时任务表中，给已建立基线的一条无锚行手补一个台账中不存在的 `〔op-<32位小写十六进制>〕`，再跑守卫，可看到该操作号和「收据缺失」。

### 边界

- 守卫只比较两次运行之间的变更。基线建立前已发生的漂移不追溯。若当前基线早于受控直写，升级后首轮可能告警。按 S4 将首轮两种新告警逐条对照当期决定记录，若有行无法归因，暂停集成核验并查明来源。可在升级前用旧版守卫跑一轮更新基线。
- 若对应收据缺少有效的 64 位十六进制 `row_after_sha256`，守卫跳过摘要比对。守卫按操作号取收据，不另验 `task_id` 或收据真伪。启用 BLOCK 前，在目标项目普查「有锚而无对应收据」及「收据缺少有效写后摘要」，两项都应为零，并确认终态行有可行的恢复路径。`--break-grant` 只在限时窗口内把阻断降为 WARN，违规仍待处理。
- 对已带锚且后缀没有错位的 `committed` 行，手改非状态格后，这条记录没有一条写入器命令能一步重盖。在隔离样例中，保留 `committed` 状态词，先手动撤去末尾锚，再执行 `task-row-update --task <任务号> --anchor --basis "<恢复依据>"`。撤锚的来由应记入证据行或决定记录。
- 补锚须满足 K2 规则二。有同票单元时，至少一个须有可复验的认证出口，所有已开工单元均须通过出口及其前置、子单元核验。只有状态为 `dormant` 且没有门历史的单元可略过自身尚未满足的准入依赖，其子单元仍须核验。没有同票单元时，须有归档读取器证明该票已经完成。
- 两个开启 `task_status` BLOCK 的临时项目实测中，认证齐全的一例补锚退出 0，收据从一条增至两条。新操作号与行锚一致，新摘要覆盖整行，守卫复跑退出 0，原违规为 `consumed`。另一例在同票已有认证出口后又启动一个尚未认证的活跃单元，补锚退出 3，返回 `cross_record_violation`。从手动撤锚后到写入器拒绝返回，任务表和收据文件逐字节相同，收据仍为一条。守卫复跑退出 1，原违规因撤锚转为 `superseded`，同票新增的无锚违规仍为 `open`。

## 缺失治理文件的恢复指引（FIX-614）

### 范围

当项目的 `.governance` 目录存在，而且指定热文件的目录项确实缺失时，`locks-release`、`evidence-append`、`decision-append` 分别说明缺少哪个文件和如何恢复。

### 行为

拒绝结果的 `remedy` 和 `detail` 末尾显示同一句补救说明。退出码仍为 `2`，`code` 仍为 `manual_intervention`，`disposition` 仍为 `manual`。根归因由 `details.root` 和 `details.root_source` 给出。

### 操作者复验

先查看 `details.root`，确认这是要操作的项目。已有治理记录时，先从可核对的项目历史或备份恢复原件，再重试原操作。首次建立文件时按下表处理。

| 缺失文件 | 首次建立途径 |
|---|---|
| `.governance/agent-locks.json` | 治理目录存在且目标预检通过后，由首次实际派工的 `agent-locks-acquire` 创建锁表。 |
| `.governance/evidence-log.md` | 按 `/governance` 初始化规程，从 `<plugin_home>/core/templates/evidence-log.md` 补齐。 |
| `.governance/decision-log.md` | Markdown 为决策权威时，按同一规程从 `<plugin_home>/core/templates/decision-log.md` 补齐。 |

在单独的临时项目中保留 `.governance` 目录，分别在缺少这三个文件时运行对应命令，核对 `remedy` 与 `detail` 末尾。按表完成首次建立后，实际派工的锁可用 `locks-release` 释放，两个 Markdown 台账可以用各自的追加命令带 `--dry-run` 验证。

### 边界

治理目录缺失时仍提示从用户项目根运行，或使用 `--project-root <项目根>`。目录项已经存在但不可用时，按原拒绝说明检查并恢复原目录项。`JSON_ACTIVE` 项目以 JSON 决策记录为权威，按既有途径恢复权威记录及其 Markdown 投影。Markdown 投影缺失时，`decision-append` 仍使用有效的 JSON 权威记录。

## 台账行写入校验与读回切分同源（FIX-582）

### 范围

`evidence-append` 校验证据行的 10 格，`decision-append` 校验决定行的 5 格。Markdown 决策账本和 `JSON_ACTIVE` 决策权威都执行同一项写前校验。写入器和原有读回函数共用 `infra/governance_readers.py` 的 `scan_ledger_row`。`governance-write-guard` 增加 `ledger_rows` 检查面。

### 行为

过去写入时只按反引号代码跨度区分格内与分格竖线。历史证据 EVD-2461 按这种读法有 10 格，但第 5 格的未闭合字符让读回只得到 5 格。升级后，两种读法必须得到期望格数，并且每格的文字都相同。即使格数相等，文字落入不同格也会拒绝。

新行不符时，实写与 `--dry-run` 均退出 2，返回 `schema_violation`。`cause` 和 `remedy` 说明成因与改法。`details` 给出两组格数，能定位的字符在 `cells` 中列出格序、列名、格内偏移、码位和上下文。目标台账和操作收据不写入；首次实写预检可能留下空锁目录。配平的 JSON、方括号、代码跨度以及全角标点仍可使用。末格落单的开字符也可能把右侧边框读进末格。

### 操作者复验

从插件包根目录打开 PowerShell 7.3 或更新版本。下例在系统临时目录建立一个新项目，指定证据类型、目标对齐说明及原件位置。第一次写入应退出 2，定位第 5 格 `basis` 中的 `{`（U+007B），文件摘要比较为 `True`。第二次应退出 2，`border_swallowed` 和摘要比较均为 `True`。补全 JSON 后应退出 0，返回 `ok`；新行两种读法的结果为 `10 10 True`。

```powershell
$skillDir = (Resolve-Path 'skills/software-project-governance').Path
$cli = Join-Path $skillDir 'infra/verify_workflow.py'
$project = Join-Path ([IO.Path]::GetTempPath()) ('ledger-check-' + [guid]::NewGuid())
$gov = New-Item -ItemType Directory -Path (Join-Path $project '.governance')
$ledger = Join-Path $gov.FullName 'evidence-log.md'
Copy-Item (Join-Path $skillDir 'core/templates/evidence-log.md') $ledger
$entry = @('--task','FIX-1','--type','治理记录','--artifacts','见本行',
           '--description','目标对齐：在独立临时项目中用同一条证据核对写入与读回的格数，并验证拒绝时原台账的文件摘要保持一致。用户影响：获得=自动生效；感知=写入提示；体验变化=正向；迁移指南=见本节。')
$good = '事实依据：读数（{"import_count":177}）'
$before = (Get-FileHash $ledger).Hash
$result = python -X utf8 $cli --project-root $project evidence-append @entry --basis '事实依据：读数（{"import_count":177'
$LASTEXITCODE
($result | ConvertFrom-Json).details.cells | Select-Object index,column,char,codepoint,offset
(Get-FileHash $ledger).Hash -eq $before

$result = python -X utf8 $cli --project-root $project evidence-append @entry --basis $good --conclusion 'x {'
$LASTEXITCODE
($result | ConvertFrom-Json).details.border_swallowed
(Get-FileHash $ledger).Hash -eq $before

$result = python -X utf8 $cli --project-root $project evidence-append @entry --basis $good
$LASTEXITCODE
($result | ConvertFrom-Json).code
$rowId = ($result | ConvertFrom-Json).row_id
$line = (Select-String -LiteralPath $ledger -SimpleMatch "| $rowId |").Line
python -X utf8 -c 'import sys; sys.path.insert(0,sys.argv[1]); from governance_readers import scan_ledger_row; s=scan_ledger_row(sys.argv[2]); print(len(s.code_span_cells),len(s.readback_cells),s.consistent)' (Join-Path $skillDir 'infra') $line
```

在同一个临时项目中核对决定账。下面的写入应退出 2，定位第 4 格「决策内容」的 U+007B。

```powershell
Copy-Item (Join-Path $skillDir 'core/templates/decision-log.md') $gov.FullName
$result = python -X utf8 $cli --project-root $project decision-append --decider QA --content '发布 {' --basis '临时复验'
$LASTEXITCODE
($result | ConvertFrom-Json).details.cells | Select-Object index,column,char,codepoint
```

另建一个临时项目，模拟升级前已存在的错格证据。Check 5 给出 `10 cells by separator count read as 5`，守卫指向同一物理行，披露 1 条。这个单独样例的两条命令均退出 0，证据文件摘要比较为 `True`。

```powershell
$history = Join-Path $project 'history-sample'
$histGov = New-Item -ItemType Directory -Path (Join-Path $history '.governance')
$histLog = Join-Path $histGov.FullName 'evidence-log.md'
Set-Content -Encoding utf8 (Join-Path $histGov.FullName 'plan-tracker.md') @('# Plan','## 项目配置')
Set-Content -Encoding utf8 $histLog '| EVD-1 | FIX-1 | 治理记录 | 临时历史样例 | 读数 { | 见本行 | QA | 2026-01-01 | — | 记录 |'
$before = (Get-FileHash $histLog).Hash
python -X utf8 $cli --project-root $history check-governance | Select-String 'Check 5:|EVD-1: row folds' | Select-Object -ExpandProperty Line
$LASTEXITCODE
python -X utf8 $cli --project-root $history governance-write-guard | Select-String 'EVD-1:|Result:' | Select-Object -ExpandProperty Line
$LASTEXITCODE
(Get-FileHash $histLog).Hash -eq $before
```

### 边界

- Check 5 对热 `evidence-log.md` 的 `EVD-` 行给出 `evidence_format` 告警。守卫检查热 `evidence-log.md` 和 `decision-log.md` 中去掉行首空白后以竖线开头的行，每轮披露两种读法的实际差异。两项均不扫描归档卷。该披露本身不阻断；其他检查或既有违规仍按原规则决定总结果和退出码。
- DEC-450 要求保留原行，补正时追加后续行。`review-record` 和 `change-triage` 自行写入的证据行不经过本次写前校验；这些历史或新增热行仍可在上述读面得到披露。
- 半角引号或括号内的竖线如果在反引号代码跨度外，仍可能被分成两格。可将**完整、已配平**的整段放进反引号，或使用全角 `｜`。给落单括号加反引号不能补全配对；反斜杠也不转义分格竖线。
## 循环名额从首次动工起计算（FIX-611）

### 范围

0.102.1 按当前循环层统计已动工单元。setup、inner、middle、outer 的默认名额依次为 1、5、2、1。旧运行文件中已激活、CAS 为 0、尚无门历史的单元可直接按新口径读取，原文件无需刷新。`governance-bootstrap` 的 `active_loops` 仍表示活跃循环数。项目级预算配置另属 FIX-612。

### 行为

依赖满足时，层满仍可登记为 `active / plan / CAS 0`。依赖未完成则继续等待。一次合法操作首次推进状态时，才在运行文件的跨进程 CAS 锁内争名额。此规则也适用于会首次推进状态的门、审查接线以及 `loop verify`、`loop accept`。拒绝首步时不运行验收命令或创建验收观察，正常情况下仅在日志追加 `wip_deny`；相位、CAS、门历史维持原值。获准后追加 `wip_admit` 并记录实际发生的相位或门事件。同层续步沿用已经取得的名额，完成、阻塞或撤销释放名额。恢复已经动工的受阻单元、重新激活历史待复验单元时重新判断。经核实的相同回执仍可重放。

### 操作者复验

用当前安装的 `verify_workflow.py --project-root <项目根>` 运行以下子命令。查询可用于已有项目。开工和验收示例应使用自建临时项目，或替换为已获准操作且确有相应验收契约的单元。

| 子命令或操作 | 应看到的事实 |
|---|---|
| `loop status --json`，再运行 `loop status --unit wip-f --json` | 总览 `summary.wip_by_tier` 给出各层 `budget`、`occupied`、`occupants`、`available`。单元的 `wip.state` 区分等待首步、预算满、已占用、等待复验等。前置未完可从 `waiting_on` 找到要推进的单元。两次查询均只读。 |
| 在 inner 登记五个单元，只登记和激活时查询一次，再对五个单元逐一执行 `loop step --unit <ID> --phase act` | 第一次查询占用为 0，五个首步成功后为 5。此时独立的新登记仍可成功。以候选自己的视图核对名单，其完整父链免计，兄弟仍计；全局名单保留所有实际占用者。 |
| 在真实占满时执行 `loop step --unit wip-f --phase act` | 若 wip-f 是无父链的未动工单元，退出非零，拒绝信息列出五个占用者。复查单元状态和日志，新出现的是一次拒绝审计。两个进程抢最后一席时，以实际提交和回包中的占用者为准。 |
| 有一名占用者按本来契约完成后，重新执行同一条首步命令 | 例如 wip-e 登记了可执行验收且实际检查通过，可用 `loop verify --unit wip-e` 完成它。重试 wip-f 获取释放的名额，留下 `wip_admit` 和首步的相位事件。若有其他进程已取得该名额，按新名单处理。 |

### 边界

预算咨询遇到文件读取或解码失败时可返回带原因的放行意见和未知占用数；结构不可信、活动 CAS 缺失或祖先链无法证明时，不能得出已有零占用。真实写入须重新验证原生运行文件。遇未知或不可认证的状态，应先处理诊断指向的运行数据或前置证据。

异常时保留 CLI 的完整 JSON 和现场 `.governance/flow-unit-runtime.json`、`.governance/loop-event-log.jsonl`。先用 `loop status --unit <ID> --json` 复读，再按诊断中的旧 CAS、候选 CAS 与事件 ID 对照原始日志。`state_committed=false` 且核实未提交后可重试；值为 `true` 时沿实际新状态继续，分别核对每个事件的 `confirmed`、`unconfirmed` 或 `inconsistent`；值为 `null` 时先核实提交状态。写入抛错也可能已落盘，同一 ID 内容不同要保留冲突现场。

若状态已推进而相位日志缺失，应在下一次迁移前核对。现有库入口 `loop_paro_engine.recover_state(runtime_file, event_log=日志路径)` 只读返回恢复建议。传入可读日志时，若运行文件中的 CAS 高于该单元最后一条有版本记录，可得到 `phase_recovery` 候选。首次登记中断也要这样核对：运行文件可能已保存 CAS 0，而日志为空，或只有其他单元的记录；此时也可能返回该单元的 CAS 0 恢复候选。读取不会自动追加候选。若该单元的日志版本领先于运行文件，恢复结果会标记冲突。进程在状态提交后、日志或回包落盘前退出时，当前文件无法重建当时的精确占用名单或丢失的 `wip_deny`。保留无法证实的缺口，避免为了补日志再次执行已提交的工作。详见 [ADR-014 §5.4](../architecture/ADR-014-executable-loop-engine-0.68.0.md)。

## 项目级循环预算（FIX-612）

无配置的消费项目继续使用 setup／inner／middle／outer 默认值 `1 / 5 / 2 / 1`，无需迁移运行文件或旧事件。使用本项目的治理 CLI 查看及配置：

```text
loop budget
loop budget --set inner=3 --set middle=1 --actor Coordinator --reason "按可用审查人员安排在制品"
loop status --json
loop budget --reset inner --actor Coordinator --reason "专项审查完成，恢复默认"
```

`loop budget` 显示每层的有效预算、来源和已提交的历史。只修改点名的层；相同层不能重复设置或同时设置与重置。正式变更须给出非空操作者和理由，核对已保存的前后覆盖值和生效值可再次执行 `loop budget`。写者和首次占额使用同一把运行文件 CAS 锁。降额保留已取得的占用，直到实际状态释放名额。设为零仍可登记，尚未取名额的本层工作须等待重新分配。

坏值或重复层在读取时按该层默认值显示诊断。未知键不进入四层计量。需要修复时，显式设置或重置对应层；损坏的历史需先恢复原件。项目及单元状态先检查配置与占用是否来自相容的读数；持续变化时重试查询。结束时从各次 `wip_admit` 与 `wip_deny` 的 `effective_budget`、`budget_source` 查当时真实采用值。

## 受理时解析并固定依赖单元（FIX-562／FIX-579）

### 范围

`change-triage --depends-on` 接受逗号分隔的编号。0.102.0 的依赖声明应使用具体单元号。0.102.1 新受理时先匹配完整单元号，匹配成功就只绑定该单元。没有同名单元时，完整任务号可绑定当时归属该任务的所有现有单元。换用任务号前要确认这些成员都应成为前置。详见[声明分类](../../skills/software-project-governance/infra/change_triage.py#L243)与[绑定与重放](../../skills/software-project-governance/infra/loop_workflow.py#L451)。

### 行为

任务号展开的成员保存在原生受理的 `record_path` 文件和单元的 `dependency_bindings` 中。运行态的 `dependencies` 是实际等待的单元号；展开时 `declared_dependencies` 保留原声明。成员全部满足时才解除等待。存有原绑定的请求按原声明重放，即使后来增加成员，或出现和任务号相同的单元，也继续使用原成员。旧受理记录若没有绑定字段，则沿用原有具体单元号。同样条件下的重放保持旧记录字节，不为它补写绑定字段。新一笔受理会按当时的精确单元和成员匹配。详见[原生受理与重放](../../skills/software-project-governance/infra/change_triage.py#L2594)。

以下拒绝在登记受理记录前发生，退出 2。stdout JSON 的 `code` 为 `command_refused`，`disposition` 为 `validation`，`details.cause_key` 为 `dependency_without_unit`，`details.dependency` 给出所提交编号。详见[拒绝分支](../../skills/software-project-governance/infra/change_triage.py#L2498)。

| `details.dependency_kind` | 例子与处置 |
| --- | --- |
| `task_without_unit` | 任务 `DATA-010` 已登记但还没有流程单元。对尚需完成的前置，先用 `loop start` 建立单元，再重新受理。若已完成且无需等待，可从参数中去除。 |
| `unknown_id` | `FIX-999` 在任务表、归档和运行单元中都找不到。核对后换成可定位的编号；若确无此依赖，去掉该号。 |

用 `loop start` 补建单元时，没有 `--after` 仍须给出 `--goal`。只有受理记录里已有验收时，才能单独省去 `--acceptance`。两项都省略会退出 2，报 `a goal and verifiable acceptance condition are required`。详见[开工入口](../../skills/software-project-governance/infra/loop_workflow.py#L542)。

### 操作者复验

把 `vw` 设为已安装插件的 `skills/software-project-governance/infra/verify_workflow.py` 绝对路径，`root` 设为隔离测试项目根。以下示例以已登记的 `DATA-002` 为前置，并使用测试项目的任务表及验收契约。

```sh
python "$vw" --project-root "$root" loop start --unit INTAKE-A --task DATA-002 --tier inner --goal '复验依赖' --acceptance '前置产物可核验'
python "$vw" --project-root "$root" loop start --unit INTAKE-B --task DATA-002 --tier inner --goal '复验依赖' --acceptance '前置产物可核验'
python "$vw" --project-root "$root" change-triage --task NEW-001 --title '登记迁移验证' --priority P2 --version '未规划版本' --files src/a.py --reason '复验受理' --demand-source machine-signal --acceptance 'Scoped file reviewed' --depends-on DATA-002
```

取第三条回包中的 `record_path`，检查原记录里 `DATA-002` 的绑定成员是 `INTAKE-A`、`INTAKE-B`。再在同一项目用 `loop start --unit DATA-002 --tier inner --goal '复验依赖' --acceptance '前置产物可核验'` 登记同名单元。按原参数重放受理命令应返回 `replayed: true`，原成员保持。另建 `NEW-002`（另给任务号、文件和对应验收）依赖 `DATA-002`，其实际前置为精确同名单元。

### 边界

成功回包的 `task_row_missing` 指明任务表是否尚无本行，为 `true` 时同层 `task_row_remedy` 给出补行位置，重放时也会复读。首次受理的 `analysis.dependency` 可用 `unregistered_prefix_deps`、`cross_entity_refs` 和有值时的 `dependency_entry_hints` 提示分类。精确匹配的原生编号按实际绑定；没有任务或原生单元事实的未登记前缀、风险、决定、审查引用等仍可作为提示。热任务表中已登记的自创前缀编号可以成为任务依赖，也可能同时列入 `unregistered_prefix_deps`。仅能从归档证实已完成的自创前缀编号也可被识别为任务引用。受理时仍须按现有流程单元核对并绑定。完整原分析从 `record_path` 读取。证据引用的可解析性可用 `evidence-append --refs … --dry-run` 查看，`resolvable` 表示能定位项目所给引用。详见[分类](../../skills/software-project-governance/infra/change_triage.py#L243)和[任务表提示](../../skills/software-project-governance/infra/change_triage.py#L1824)。

## 项目目录上的清理预演与删除保护（FIX-585／FIX-587）

### 范围

0.102.0 的文本真删可以删掉所选类别中位于清理范围内、清单未声明的文件。0.102.1 按 DEC-521 保留项目上的预演，真删限于插件独占的安装根。 `cleanup.py --target` 指定扫描根，省略时取当前目录。运行时只在所选类别存在待删文件的情况下检查项目证据。详见[清理入口](../../skills/software-project-governance/infra/cleanup.py#L616)和[参数](../../skills/software-project-governance/infra/cleanup.py#L794)。

### 行为

项目证据包括根的 `.git` 或 `.governance`（M1、M2，文件和目录均可）、根下未声明的目录（F1），以及没有整目录归属的清理边界第一层的未声明条目（F2，包括文件、目录和空目录，当前边界为 `skills`）。普通顶层文件本身不触发 F1。列举根或边界失败时也会登记 `X .` 或 `X <目录>`。详见[证据检测](../../skills/software-project-governance/infra/cleanup.py#L497)。

命中后，文本真删先将扫描及分类写到 stdout，再在 stderr 给出 `[CLEANUP-ERR-004]`、项目证据和未删除说明，退出 4。合并两流捕获时，仍是列表在前、拒绝在后。文本 `--dry-run` 仍提供列表，并以 `[NOTE] Target root looks like a project directory` 说明拒绝边界。 `--json` 始终只报告；带或不带 `--dry-run`，命中时都加 `project_evidence` 数组。存在候选的下列预演退出 0。详见[拒绝输出](../../skills/software-project-governance/infra/cleanup.py#L597)和[报告与执行分流](../../skills/software-project-governance/infra/cleanup.py#L700)。

### 操作者复验

把 `cleanup` 设为安装中的 `skills/software-project-governance/infra/cleanup.py`，`plugin_root` 设为插件独占安装根，`project_root` 设为含待核对项目证据的临时项目。确认插件与清单属于同一次安装后，再预演。

```sh
python "$cleanup" --target "$project_root" --manifest "$plugin_root/skills/software-project-governance/core/manifest.json" --dry-run
python "$cleanup" --target "$project_root" --manifest "$plugin_root/skills/software-project-governance/core/manifest.json" --json
python "$cleanup" --target "$plugin_root" --dry-run
```

前两条分别核对文本提示和 JSON 的 `project_evidence`。第三条只预览插件根。应在插件专用目录确认列表后，才在该目录执行相同命令并去掉 `--dry-run`。

### 边界

默认清单取目标根下的 `skills/software-project-governance/core/manifest.json`。消费项目没有该文件时，须显式传外置清单；否则预演也会退出 2（`CLEANUP-ERR-003`）。扫描确有冗余但所选类别无待删项时，正常返回且无项目证据键；整个扫描无冗余时退出 1。项目预演可能列出用户文件，例如 `skills/desktop.ini`，应把项目证据用于判断根目录归属，切勿把预演列表当作项目上的删除指令。详见[默认清单位置](../../skills/software-project-governance/infra/cleanup.py#L846)。

## Check 13 按项目基线报告存量与增量（FIX-588）

### 范围

`check-sequential-ids` 与 `check-governance` 的第 13 段使用同一个项目基线比较。 `.governance/sequential-id-baseline.json` 保存已核定的孤儿任务引用、未登记前缀引用计数、非任务前缀及 DEC、EVD、RISK 编号缺口。已登记的任务或需求，以及可识别的其他编号族，按各自分类处理。升级前单独检查的孤儿提示不能按基线划分存量和增量。详见[来源分类](../../skills/software-project-governance/infra/ledger_identifiers.py#L97)、[同源计算](../../skills/software-project-governance/infra/ledger_identifiers.py#L278)和[聚合第 13 段](../../skills/software-project-governance/infra/health_governance_sections.py#L299)。

### 行为

引用按记号和当前不同的台账来源行计数。高于已核定计数的净超额会分为增量孤儿任务、增量未登记前缀报告；缩减的存量会列作可修剪。同计数替换仍按计数处理。对展开的每个记号列出当前全部来源行；每类最多列前十个记号，另报其余数量。基线的 `source_witnesses` 包含对应记号完整而可用的旧来源时，可进一步显示见证对照新增行。没有可用见证时报告当前行和净超额，不猜具体哪行后来加入。编号缺口也分别报告增量、存量和可修剪。基线缺失或无法使用时，诊断会说明情况，当前未解引用和缺口按无基线比较。详见[计数比较](../../skills/software-project-governance/infra/ledger_identifiers.py#L231)及[增量与来源输出](../../skills/software-project-governance/infra/ledger_identifiers.py#L406)。

仅有认可存量时，该项不会单独让独立检查失败。新增未解引用会以 `[WARN]` 显示，并使独立命令退出 1。新编号缺口、热表已完成无证据和读坏任务表也可能使独立命令失败。聚合面增量引用告警本身不增加问题计数；`--fail-on-issues` 仍看聚合总数。快速面可把第 13 段列为失败，且它的摘要最多只报告三条明细；`--summary-only --level standard` 最多五条，不保证增量行有显示名额。需要定位时看完整第 13 段或单独命令。详见[两面退出条件](../../skills/software-project-governance/infra/ledger_identifiers.py#L450)和[摘要与退出](../../skills/software-project-governance/infra/governance_check_cli.py#L9)。

### 操作者复验

用当前安装的治理 CLI 指向隔离项目。 `--print-baseline` 将提案 JSON 输出到 stdout，不改项目基线。先写到基线之外的文件，核对计数、缺口、见证及判定依据，得到本项目批准后再安装。新提案可留空 `basis` 和 `notes`，正式基线要求两项皆有有效文本。直接覆盖会改变后续用于识别增量的口径。

```sh
python "$vw" --project-root "$root" check-sequential-ids --print-baseline > ./sequential-baseline-proposal.json
python "$vw" --project-root "$root" check-sequential-ids
python "$vw" --project-root "$root" check-governance --scope quick
```

例如批准基线记录 `FIX-999` 出现在 `EVD-001`、`RISK-001` 共两处；新加 `EVD-002` 同时引用 `FIX-999` 与 `ZNEW-919` 后，独立检查报告前者净超一处、见证新增 `EVD-002`，后者新增一个未登记前缀，退出 1。如果本项目的既有复核只签了计数，仍可查看全部当前引用行。详见[提案生成](../../skills/software-project-governance/infra/ledger_identifiers.py#L259)和[CLI 出口](../../skills/software-project-governance/infra/governance_fact_cli.py#L175)。

### 边界

提案是当前观察，不能作为审批或将新增告警自动转存量的依据。任务表无法读取时提案命令会给出诊断并退出 1。有效旧基线没有行见证仍可按计数使用；坏见证先核对原始行及热、冷来源。证据、决定、风险与已登记需求只按其语义归类，勿为了消除提示随意换号或人为提高计数。详见[基线验证](../../skills/software-project-governance/infra/ledger_identifiers.py#L132)。
