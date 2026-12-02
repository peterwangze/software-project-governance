# 0.102.1 运行设置

| 操作 | 入口及行为 |
| --- | --- |
| 核对当前项目、工作单元与审查摘要 | 使用已安装主技能的 `infra/verify_workflow.py`，运行 `governance-bootstrap --format json`。 |
| 定位单元的材料 | `loop materials --unit <单元> --query <问题词>` 返回归属单元的匹配摘要。用 `--ref <标识>` 读取原件定位。用 `--check` 核验托管材料的当前位置和内容。 |
| 记录等待用户的停放 | review-record 的 `--awaiting-user` 仅用于 `--result BLOCKED`。按协议登记时保留原复审义务。恢复后由审查者带单元，在下一轮处理。 |
| 调查安装目录中的清理候选 | 先读已安装 `cleanup.py` 的帮助并做预演，核实际目标和列出的路径。识别为消费项目时会给出项目证据并保留用户内容。 |

无人值守等待时限的缺省为 30 分钟。项目值及读取路径见行为协议 M5.6。`GOVERNANCE_LEGACY_BEHAVIOR=1` 沿用既有性能设置。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
