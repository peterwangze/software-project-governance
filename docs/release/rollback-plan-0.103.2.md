# 0.103.2 回退到 0.103.1

在隔离的消费项目副本上演练。保存项目治理文件、归档、操作账本与用户文件的备份和摘要。使用已校验的 [v0.103.1 正式附件](https://github.com/peterwangze/software-project-governance/releases/tag/v0.103.1) 作为回退基线。实测口径：主矩阵（各 23 条命令）使用 REL-112 候选件 `ad55db1e…`（与正式件 `0b690a53…` 逐文件比较仅差已发布账本 `core/releases/0.103.1.json`，代码面一致）；另以正式件 `0b690a53…` 在 Windows 与 WSL Ubuntu 各复跑同一矩阵均 PASS（`qa/lifecycle-0.103.2-c2-formal-baseline-windows.json`、`…-ubuntu.json`），因此不以候选件冒充正式附件。

1. 在 0.103.2 中记录项目根、当前任务行、操作回执与归档完整性。本版不新增或翻转功能开关；FIX-660 复用 `loop recheck`，不新增命令或选项。回退后旧代码的整树漂移判定消失，签核消费后的漂移不再有原生重开路径，发布检查会继续拒绝；在回退记录中注明。
2. 将插件换成 0.103.1。npm 安装使用隔离的 prefix、缓存和 npm 配置。通过 Git 或市场安装时恢复到先前核验的 0.103.1。
3. 使用旧版入口检查版本、项目根、已有任务与证据。回退后记录检查 17、检查 21/22、`governance-write-guard`、一次真实追加与归档完整性读数，再逐项比对用户文件及与本次回退无关的治理文件和备份。
4. 重装 0.103.2，重跑入口、归档完整性、上述读数与已验收的治理检查，并与回退期读数逐项对比。
5. 核对回退与新装之间的记录：回退期间在 0.103.1 下产生的复审轮次与证据记录，重装后按 0.103.2 的规则判定；判不通过的段按协议补升级记录或交用户处置，不靠改生效日常量消除。

## 已知边界

- 0.103.1 的复审熔断生效日常量为 2026-12-18；本版 FIX-671 只放宽“解除提示”，不改变失败判定、段边界或计数，回退时如实披露存量段按旧规则判定。
- 回退后旧代码仍会阻断带豁免行的历史推断词（DEC-563 豁免行是 0.103.2 才识别的文本）；linked worktree 恢复旧的整段放行行为（FIX-658 拦截消失）；新写侧拒绝码 `degraded_line_closed`、`degraded_line_unverified`、`record_only_unbound`、`line_conflict`、`line_unbound` 与摘要键 `line`/`next_round_guidance`/`line_reopen` 不再生效，旧代码可能接受这些形状。`loop status` 仍可读 0.103.2 的新形状单元，但 `loop start` 重放新形状单元会报 `invalid original intake declaration` / `different_contract`，`change-triage` 对新形状受理记录的 replay 会报 immutable intake record 类错误；回退后不要重放这些记录。
- 回退后检查 17 的分号行恢复旧读法（可能不阻断），检查 21/22 的任务集合恢复旧计数（主账 17、合并副本 29），检查 17 汇总数恢复重复计数；这些是安全回退，不是等价回退。
- 治理根不在仓库顶层（N10）在 0.103.2 仍按 `identity_unknown` 拒绝，回退不改变该行为。
- FIX-681 只重钉 8 处失配绑定，R1 原件保留；回退后 R2 作为普通记录保留，不改变旧检查口径。
- 候选回退演练不构成对外回滚授权。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
