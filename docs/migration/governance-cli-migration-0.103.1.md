# 从 0.103.0 升级到 0.103.1

## CLI 输出和参数

本版新增一个命令选项 `evidence-append --corrects EVD-<编号>`，不是新子命令，也不改变 `--format json` 与既有输出开关。一次只接受一个 `--corrects`，不接受逗号列表，不与 `--review-record` 同用。该选项是对「小修补版本不加新入口」的一次性例外（DEC-558），不构成后续补丁版先例。不传该选项时，读取输出与 JSON 形状与 0.103.0 相同；写入侧收紧（见「写入侧收紧与归档」）对未带该选项的追加同样生效。

## 更正入口

从项目根使用当前安装的 `verify_workflow.py`。把实际任务号、更正说明、事实依据与证据位置代入以下命令，先做预演：

```text
python <技能目录>/infra/verify_workflow.py evidence-append --task FIX-123 --type 影响分析 --description "目标对齐：<至少 30 字的说明> 用户影响: 获得=不需要, 感知=<一句感知>, 体验变化=否, 迁移指南=不需要" --basis "事实依据：<事实与目标行编号>" --artifacts "<.governance 下的报告路径>" --corrects EVD-<编号> --dry-run
```

预演会打印将要写入的行并执行与真实写入相同的目标校验（`bytes_written=0`）。确认任务、目标行与证据位置后去掉 `--dry-run` 执行；重试时复用首次执行的操作号。

更正关系写在事实依据格末尾的机器标记 `；corrects=EVD-<n>`，`schema v1` 不升版。原件不改写，只追加一条更正记录。

## 有效更正的判据

目标行必须同时满足：

- 存在于主账热账且只出现一次（重复 ID 视为无法确定对象，fail-closed）；
- 为 10 列机器布局，与更正行同一任务，且早于更正行（更正只能指向更早的记录）；
- 被检查 17 选中（类型为 `影响分析`，或任务活跃且为产品行）；
- 当前判定为缺用户影响段落的 `FAIL`。

更正行自身也必须被检查 17 选中且判定为 PASS/WARN，否则以 `schema_violation` 拒绝。推荐写法：`--type 影响分析` 并把证据位置放在 `.governance/` 下，避免被检查 21/22 当作产品执行证据。目标不存在、已归档、重复、9 列、跨任务、未被选中、非 FAIL 一律在写入前以 `cross_record_violation` 拒绝，零字节写入、操作账本不变。

`--corrects` 只支持 10 列主账机器行；9 列手写目标不支持，请先按现行模板补齐列数再更正。

## 可见面五项

1. `evidence-append --corrects <EVD 编号>` 命令选项；
2. 记录尾部机器标记 `；corrects=EVD-<n>`；
3. 文本 `[CORRECTED] <任务> (<EVD>)：更正于 <EVD>；原判 <原因>` 输出行（检查 17 段与 `check-user-impact` CLI 两面渲染）；
4. 结果字典顶层 `corrected`、`correction_issues` 两个键，仅在非空时出现；
5. `entries` 的 `status="CORRECTED"`，只在目标原判 FAIL 时出现。

既有账本 JSON 形状与既有键不变；没有更正关系的账本，输出与 0.103.0 相同。导入方按需读取新键。

## 判定语义

被更正且原判 FAIL 的目标行显示 `[CORRECTED]`，不置失败、不改变 `pass` 与退出码。读侧没有放宽：更正行不参与 latest-wins 取代，被更正行仍在检查 17 的判定列表里；目标若仍被判 WARN/BLOCKING/PASS，状态不变，只多一条诊断。

标记格式不完整时按普通行处理，不构成更正，也不产生更正诊断。构成更正关系但无效的情形（目标已被更晚的非更正行取代、目标属于完成态任务的历史豁免行、目标 ID 重复等）输出 `[WARN] <更正行>: 更正无效（<原因>，目标 <EVD>），未改变任何判定`；常见原因包括 `target-not-found`、`different-task`、`not-earlier`、`corrector-FAIL`、`corrector-BLOCKING`、`target-not-FAIL`、`target-not-judged`、`target-not-selected`、`target-ambiguous`，同时进入 `correction_issues`。这些 `[WARN]` 行会出现在健康 JSON 的 `first_issues` 里，快速摘要会把该段标为有问题行；问题总数与退出码不变。

## 写入侧收紧与归档

被检查 17 选中的活跃产品行缺 `用户影响：` 段落时，写入会直接拒绝并给出补写指引，包括仅因引用产品代码路径而被选中的行；非活跃/完成态任务的产品行仍接受。归档迁移时，目标行保留热账则更正行钉住不迁（报告原因值 `correction_target_stays_hot`，属保留类，不报错）；更正行与目标同批迁移、或目标已归档时允许迁移，悬空更正无害。

## P0 跨层任务的角色标记

检查 20 统计 P0 跨层任务的 Analyst/Architect 参与。不要为绕过检查无条件添加 `Analyst:`/`Architect:` 文本：只在真实有该角色参与时写，或把 `--actor` 设为含该角色的值，不编造参与事实。

## 发布前旧读者窗口

升级前若主账已含更正记录，0.103.0 会把 `；corrects=` 标记当作普通文本，被更正行按旧规则重新显示失败。该窗口只存在于 0.103.1 安装前：本仓库的发布检查一律从候选提交的 worktree 运行，窗口内不得改写账本掩盖读数。装好 0.103.1 后读数恢复。外部消费项目只要不写更正记录就不受影响。

回退步骤见[回退计划](../release/rollback-plan-0.103.1.md)。
