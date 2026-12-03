# 0.102.2 发布核对清单

1. 逐条核对[版本计划](version-plan-0.102.2.md)的交付证据。运行 `release-projection`、`check-version-consistency`、`check-projection-sync`、`check-manifest-consistency --fail-on-issues` 和跨引用检查。
2. 核实 Ubuntu 和 Windows 托管作业检出的 Git 提交和树。在维护仓和隔离消费项目记录快速摘要耗时与范围声明。核对全量治理检查及归档完整性。
3. 从冻结树离线打包。记录安装包版本、大小、SHA-256 与 npm integrity。独立验收在隔离消费项目安装、运行 CLI 测试并执行回退往返。
4. 核实发布签核、原生版本账本与制品指向同一版本和 Git 对象。正式包的内容和字节摘要以签发证据为准。
5. 正式发布后匿名获取标签、发布时间、附件及摘要。从匿名下载件完成隔离安装和入口复验。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
