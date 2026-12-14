# 0.103.3 回退到 0.103.2

候选演练已在 Windows 与 WSL Ubuntu 的隔离副本中通过，见[发布签核](signoff-0.103.3.md)。若新暂行决定或无证据的跳号被放行、项目根解析错误、数据意外改变或附件摘要不符，立即停用受影响的候选包并保留原件、日志和摘要。

1. 从 [GitHub v0.103.2 发行页](https://github.com/peterwangze/software-project-governance/releases/tag/v0.103.2) 取得正式插件包，按发行页核验 SHA-256。备份消费项目和原安装配置，记录任务、证据、归档及用户文件的摘要。
2. 在独立 npm 配置与缓存下，用 `npm install --prefix <隔离目录> --offline --ignore-scripts <本地包路径>` 依次安装 0.103.2 正式件、0.103.3 候选件、0.103.2 正式件，再重装候选件。每次安装使用独立目录，让同一项目副本调用相应目录中的插件入口。
3. 每次从消费项目根运行已安装的 `skills/software-project-governance/infra/verify_workflow.py`，分别执行 `governance-bootstrap --format json`、`check-archive-integrity` 和 `check-governance --fail-on-issues`。核对实际版本和项目根，重放[两组消费项目验收样本](version-plan-0.103.3.md)，比对各阶段文件摘要并解释所有差异。
4. 回退到 0.103.2 后，旧版可能再次把明确追认或清理标注判为缺少暂行关联，也可能把有完整跨门证据的跳号判为失败。记录差异并保留原始回执，不改写历史或补造轮次。

若问题发生在发布后，先停止分发并告知受影响用户。按实际授权在 GitHub 发行页标明影响和回退入口，恢复已核验的 0.103.2 正式件并重做第 3 步。保留原标签与附件供核查。撤回发布或变更真实安装前须确认相应授权。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
