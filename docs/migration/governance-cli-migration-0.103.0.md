# 从 0.102.2 升级到 0.103.0

## CLI 输出和参数

脚本可以显式传入 `--format json`，例如 `verify_workflow.py --format json governance-bootstrap` 或 `verify_workflow.py check-governance --scope quick --summary-only --format json`。标准输出包含一个 JSON 文档。已有原生 JSON 命令继续返回自己的文档，其他命令的文本位于 `governance-cli/1` 信封的 `output` 字段。脚本仍应检查实际退出码。

证据追加与任务行更新的 `--refs` 支持 `kind:value` 和 `kind=value` 两种引用写法。原有命令开关继续使用。文件列表参数的帮助说明采用同一表达。

## 任务行操作

从项目根使用当前安装的 `verify_workflow.py`。将实际任务号、事项和验收条件代入以下命令并执行预演。

```text
python <技能目录>/infra/verify_workflow.py task-row-create --task FIX-123 --title "任务标题" --priority P1 --acceptance "可复验的结果" --dry-run
```

确认预演选中的活动表及任务信息后去掉 `--dry-run` 执行。重试时复用首次执行的操作号。需要记录依赖的活动表应有 `依赖` 列。

任务对应的全部工作单元完成后，使用 `task-row-update --task FIX-123 --to completed` 一次收口。启动摘要和单元状态会提示尚待对账的任务行。收口仍要求工作单元的有效验收。

对已终态且有操作锚的任务，可以使用 `archive.py archive-row --task FIX-123 --dry-run` 查看单行归档位置。执行归档后保存操作号，撤销时用 `archive.py archive-row --undo --operation-id <操作号>`。如果归档内容已被修改，先保留原件和回执，以便核对冲突。

回退步骤见[回退计划](../release/rollback-plan-0.103.0.md)。
