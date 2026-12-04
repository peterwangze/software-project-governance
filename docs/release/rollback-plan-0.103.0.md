# 0.103.0 回退到 0.102.2

在隔离的消费项目副本上演练。保存项目治理文件、归档、操作账本与用户文件的备份和摘要。使用已校验的 [v0.102.2 正式附件](https://github.com/peterwangze/software-project-governance/releases/tag/v0.102.2) 作为回退基线。

1. 在 0.103.0 中记录项目根、当前任务行、操作回执与归档完整性。若要撤销本版执行的单行归档，先在 0.103.0 使用该次归档操作号调用撤销，并核对热表、归档和索引。
2. 将插件换成 0.102.2。npm 安装使用隔离的 prefix、缓存和 npm 配置。通过 Git 或市场安装时恢复到先前核验的 0.102.2。
3. 使用旧版入口检查版本、项目根、已有任务与证据。将用户文件及与本次回退无关的治理文件和备份逐项比对。
4. 重装 0.103.0，重跑入口、归档完整性和已验收的任务操作。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
