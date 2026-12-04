# 0.103.0 功能开关

用 `--format json` 选择机器可读输出。原有命令及其输出开关可照常使用。调用 `task-row-create` 或 `archive-row` 可使用 `--dry-run` 预演。任务行收口通过 `task-row-update --to completed` 执行。

命令用法见[CLI 升级指南](../migration/governance-cli-migration-0.103.0.md)，安装与回退见[回退计划](rollback-plan-0.103.0.md)。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
