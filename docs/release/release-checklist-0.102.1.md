# 0.102.1 发布核对清单

发行引用、制品校验及结果以同一轮实际签发记录为准。

1. 核对包、主技能、市场清单、宿主投影和变更记录。运行 `release-projection`、`check-version-consistency`、`check-projection-sync` 及 `check-manifest-consistency --fail-on-issues`。记录每个检查的退出状态和实际 Git 对象。
2. 从冻结候选的 Git 树导出并离线打包。核版本、成员、大小、SHA-256、npm integrity，核真实 Windows 和 Ubuntu CI 作业检出的提交及树。安装到独立消费项目，再执行该版交付契约。
3. 在两端复验启动、材料定位与篡改诊断，核停放、恢复及复审义务，检查升级项目既有记录可读。使用隔离项目检查真实清理：自建技能、用户文件和清理根外的文件保留，预演列出候选，独占安装正例可清理。
4. 分别保存候选和正式制品的独立 QA、G9 签核和发行账本。正式制品重新构建并复验，核实其唯一父提交和发行转换字段。按[回退步骤](rollback-plan-0.102.1.md)执行新版、旧版及新版的实际切换。
5. 公开后以匿名请求核标签、UTC 发布日期、附件大小和 SHA-256。从匿名下载件在新的临时消费项目做离线安装，记录已装版本和真实入口复验结果。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
