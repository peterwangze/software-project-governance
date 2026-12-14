# 0.103.3 发布签核

REL-114 依据 DEC-574 从独立补丁分支发起 [PR #58](https://github.com/peterwangze/software-project-governance/pull/58)。本页固定转换前可复核的证据，转换后的结果由 [GitHub Release](https://github.com/peterwangze/software-project-governance/releases/tag/v0.103.3) 与发布回执单独记录。

## 变更与复审

| 变更 | 审查回执 | 已核实边界 |
| --- | --- | --- |
| FIX-683 | REVIEW-FIX-683-R3 | 既有裁决的追认与新增暂行决定分别判定，同一记录中新增事项仍需关联。 |
| FIX-684 | REVIEW-FIX-684-R0 | 仅凭原生连续跨门回执识别已收口单元的轮号缺口。缺失或被改动的证明仍阻断。 |
| FIX-685 | REVIEW-FIX-685-R1 | PR #38 可追溯至 DOC-006。验证反例包括空子树和不存在的 blob，两者均拒绝继承任务号。 |
| 候选树 | REVIEW-REL-114-R1 | 独立审查报告 SHA-256 为 `1dba675577ce4fd0a71e78baf9fb146ef5336b1b026053800eed55e2680b8f88`。 |

## 候选与持续集成

候选 C 为 `58fbe89f6e34cf0dda2d455c47e487e89095ae6f`，树为 `085d1fe7364412a55168b23c9594b9e8e3d9988f`。本地原生账本核实候选身份。[本轮 CI](https://github.com/peterwangze/software-project-governance/actions/runs/49219832745) 两个作业实际检出 `08c719144054a13345c89979cef813940a820aea`，核对其第二父提交为 C，树与 C 完全一致。

| 作业 | 总计 | 通过 | 跳过 | 原始日志 SHA-256 |
| --- | ---: | ---: | ---: | --- |
| [verify · 151418703132](https://github.com/peterwangze/software-project-governance/actions/runs/49219832745/job/151418703132) | 6615 | 6607 | 8 | `5a351e1e3c2a0f094af06e43d783ff84a0d39d117202e95fc318483c81334108` |
| [windows-tests · 151418703431](https://github.com/peterwangze/software-project-governance/actions/runs/49219832745/job/151418703431) | 6 | 5 | 1 | `f9569235bff2540afe60245ad7567ef1f8cc527fe90f27d73f909435da7da19a` |

## 候选交付与恢复

从 C 导出的 `peterwangze-software-project-governance-plugin-0.103.3.tgz` 包含 612 个文件，共 3834344 字节。

- SHA-256 为 `807b1d7e7bd8e3566212d6b5e39470166b23e13257efbadab07f81578bbc3c3c`。
- npm integrity 为 `sha512-6bZEsTmjuX3lPHbxXomIEH3Wo2o0XhgV8ASrfYrSDAfcG/Mn9wDR6hEY5dm661OjLWYGxBZwIGZmJqEVWE0RIw==`。
- 独立交付回执 SHA-256 为 `bd9f27d0a367fe1537114f481369c411b00866be4df254310206dcf7b5107727`。

已核对 [0.103.2 正式附件](https://github.com/peterwangze/software-project-governance/releases/tag/v0.103.2) 的 SHA-256 为 `0004decd9457956e918912a4f6b5868457adfe53b826b6aadaf59071a160016e`。Windows 和 WSL Ubuntu 各运行 50 条离线包验证命令。另在两个系统上分别运行 73 条命令，以 npm 安装 0.103.2、升级到候选、回退到 0.103.2、重新安装候选。每阶段复测 12 个样本，八次宿主全检均无问题，消费项目文件摘要保持一致。合成回执用于规则测试，实际发布签核另行绑定候选树。

| 回退演练 | 记录 SHA-256 |
| --- | --- |
| Windows | `7afdd2c5f199266190b2e951920e4ff2cd8b20fa9cd1d4a5a52c95a2a5111328` |
| WSL Ubuntu | `8d34b02c5b78d8507834ee0c312045721aa94039c03504ee93b1702773a39e77` |

## 发布门

Release Reviewer REL-114 独立核验 REL-114.release-g9 第 0 轮，REVIEW-REL-114.release-g9-R0 结论为 APPROVED_WITH_NOTES，未解决阻断为 0。报告 SHA-256 为 `9599853648f167b737fbbbb5d1993d03249aa4bd5f8540b7bee72874ac646945`，登记回执 SHA-256 为 `7dccd37b76e271b1fdbecb8e1758d62488c3a8d4e03ffd9208b49066104abbf1`。

[核对清单](release-checklist-0.103.3.md)第 4 步完整候选命令返回 0。发布来源、交付验收、四项执行门与 DSH 升级检查通过，问题 0 项。完整输出 SHA-256 为 `2b83f8cea2cb719460aecb2c181622fdcbfadaace8fc6ab26fd29702fca6151b`，其中 JSON 报告 SHA-256 为 `774fbffe60bcb7aec40eee2edd6d3ad9d11997610b80f61032310621dcf0d53c`。

首次本地发布检查退出 1。Windows 下恢复测试环境后，Git 的空配置值缺失，造成临时仓库初始化失败。已在隔离进程中保留空值，逐字节核实 Git 有效配置及作用域不变，复验六项相关测试后重跑全部检查。未修改候选代码、原始测试或通过标准。详见 [Git 环境变量说明](https://git-scm.com/docs/git-config) 和 [Windows 运行库空值语义](https://learn.microsoft.com/en-us/cpp/c-runtime-library/reference/putenv-wputenv)。

隔离验证期间，共享工作区的计划版本与四个已安装钩子仍为 0.103.2。为保护活动工作，保留这五项预期的版本差异提示，每次实际提交按对应树核实并执行四个仓库钩子。严格全检的历史审查、引用及观察期警告保留原文。托管作业提示部分 Actions 使用旧 Node 声明，实际作业状态及跳过数见上表。

## 转换后的验证

转换提交 T 只更新账本与发布文字。T 的 CI、正式附件摘要、主干合入、标签目标、匿名下载及隔离安装结果须随发行单独核对。请用发行页的正式附件摘要校验下载。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
