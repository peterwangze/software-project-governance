# 0.102.2 回退到 0.102.1

在相同消费项目数据的隔离副本上验证两个已校验的版本。先备份项目治理文件、归档和用户配置，并记录备份摘要。

1. 安装 v0.102.2，运行治理入口并记录版本、项目根和 Git 对象。核对关键记录读回。
2. 将插件代码换为 v0.102.1 的对应发行件。npm 安装使用隔离的 prefix、缓存及 npm 配置。Git 或市场安装恢复到先前已核实的版本，再用该版本的技能入口启动。
3. 核对现有归档与任务记录仍可读取。将用户文件、配置和证据与备份比较；任何意外修改先留原件，再按备份恢复。
4. 重装 v0.102.2，复验入口和受影响的操作。

[v0.102.1 发行件](https://github.com/peterwangze/software-project-governance/releases/tag/v0.102.1)

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
