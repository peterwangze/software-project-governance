# 0.103.0 发布核对清单

1. 逐项核实[版本计划](version-plan-0.103.0.md)的操作证据和独立审查。运行版本投影、清单、跨引用、归档完整性和全量治理检查。
2. 核实 Ubuntu 与 Windows 托管作业的实际检出树。复跑本版的 CLI JSON、任务写入、并发及回退场景。
3. 从冻结的 Git 树离线打包并记录 SHA-256 与 npm integrity。在隔离的 Windows 和 Ubuntu 消费项目跑完安装、升级、回退和重新安装。比较归档、任务、证据文件与用户文件。
4. 复核发布签核、原生发布账本、Git 候选和附件的对应关系。经 PR 合入远端主干后创建标签并发布。
5. 以匿名访问复核 GitHub Release、标签指向和附件摘要。使用匿名下载的包复验安装和入口。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
