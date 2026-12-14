# 0.103.3 发布签核

REL-114 候选准备中，尚未签核。按[发布核对清单](release-checklist-0.103.3.md)逐项记录实测结果与原件位置。

| 核对项 | 待登记内容 |
| --- | --- |
| 变更与授权 | FIX-683、FIX-684、FIX-685 原始样本和复审回执，DEC-574 与实际操作授权范围 |
| 候选 C | 完整提交号、树、候选账本校验结果 |
| 候选 CI | Ubuntu 和 Windows 的运行链接、作业号、实际检出树、测试计数及日志 SHA-256 |
| 候选件 | 包名、字节数、SHA-256、npm integrity、打包记录与交付回执 |
| 回退演练 | 两个平台使用 0.103.2 正式件的升级、回退、重装报告与文件比对结果 |
| G9 独立审查 | REL-114.release-g9 指定审查者、轮次、回执 ID、结论及未解决阻断数 |
| 全量候选门 | 命令、退出码、原始输出及警告处置 |
| 转换 T 与正式附件 | T 的提交号、树、双平台 CI、正式包名、字节数、SHA-256 与 npm integrity |
| 发布后复核 | 合并记录、标签目标、GitHub 发行页、远端账本、匿名下载及隔离安装结果 |

正式附件摘要待 T 打包后独立登记。候选摘要仅用于候选验收。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
