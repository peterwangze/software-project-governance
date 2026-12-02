# 0.102.1 回退步骤

安装包摘要不一致，启动无法识别消费项目，材料无法从其绑定单元读取，或清理改变了用户内容时，暂停扩大分发。保留实际安装路径、版本、包摘要、任务和单元号，以及相关命令回执。

1. 备份消费项目的治理文件和材料，另保存自建技能、用户内容与根配置。在独立副本中复现，并留路径、文件类型及校验清单。
2. 从上一版正式发布取 v0.102.0 附件。核对 SHA-256 为 2cccec006788055d9fc1338e454dd4a7dccb33a168dc5ab73d5ef35532dee44a，公开标签剥离到 6d9d74ba8bae7a5eb0c8a57a8ffd8dd804a1ffcb。在隔离宿主使用离线方式安装。[v0.102.0 正式发布](https://github.com/peterwangze/software-project-governance/releases/tag/v0.102.0)
3. 用该版已安装的主技能运行 `python -B -X utf8 infra/verify_workflow.py governance-bootstrap --format json`，核程序版本和消费项目根。用 `loop status --unit <单元> --json` 与该版材料查询复核原目标、判据、审查和材料读取。对前后项目逐件比对。
4. 在隔离宿主再装已经核验摘要的 0.102.1 制品，重跑相同操作和新版最小保护用例。正式切回旧版时只切对应安装与宿主配置，保留通过新版已登记的原始数据。
5. 旧版对等待用户的记录按普通 BLOCKED 读取。仍在等待的旧任务用原回执和单元状态核对。运行新版停放操作须使用支持 `--awaiting-user` 的已装入口。

已回退到 0.102.0 的消费项目，按旧版帮助仅用 `cleanup.py --dry-run` 枚举候选。0.102.1 中保护自建技能的真正删除限制在旧版尚不可用。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
