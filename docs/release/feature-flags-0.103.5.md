# 0.103.5 功能开关

本补丁沿用 0.103.4 的功能开关与默认值；本版范围随插件版本生效，不新增环境变量。除了下表中的开关、注册表项与按 `DEC-558` 先例登记的破例项外，其余任务无开关，回退靠还原文件或恢复升级前 `.governance` 快照。

| 改动 | 开关／注册表项 | 回退方式 |
| --- | --- | --- |
| FIX-733、FIX-734 | `GOVERNANCE_GOAL_BRIDGE`（既有）；FIX-734 新增私有恢复标记文件 `.governance/goal-bridge/<goal>.adapter-recovery.json`（schema 1，最大 16 KiB，原子写，0600） | 设 `GOVERNANCE_GOAL_BRIDGE=off` 只恢复目标桥的既有临时止血行为，不清理已写入的恢复标记；完整回退按[回退计划](rollback-plan-0.103.5.md)还原适配器代码并恢复升级前 `.governance` 快照 |
| FIX-702、FIX-721、FIX-720 | 无开关；FIX-702 新增可选 `question-batch record review --bases/--bases-json` 与 `review.bases` 字段；FIX-721 新增可选 `change-triage --withdraw`、追加式撤回事件文件 `.governance/change-triage/<任务>.withdrawals.jsonl` 与 `.governance/materials/withdrawn-triage/` 归档目录；FIX-720 在 `review_recorded` 账本事件中增加可选 `path_window` 锚点 | 还原代码与文档文件；旧回执与旧事件无新字段仍可读；已写入的撤回件、归档材料与新事件锚点按回退计划保留核查或恢复升级前快照 |
| FIX-698、FIX-710、FIX-722 | 无开关 | 还原提交钩子与核对模块；已安装钩子按字节自升级，回退时按字节回旧版 |
| FIX-718 | 无开关；目标锁继续使用既有锁文件格式 | 还原代码；旧版回到只按 600 秒修改时间判定过期、不按 PID 接管的行为 |
| FIX-738、FIX-705、FIX-699 | 无开关；持续集成两个作业运行 `node --test tests/*.mjs` 与检查 10 M5 记录范围门；`SKILL.md` 第 10/11 条措辞与 m0 契约清单钉随版本同步 | 还原 CI、测试、`SKILL.md` 与 m0 清单文件 |
| FIX-733、FIX-714、FIX-701、FIX-723、FIX-700、FIX-711、FIX-706、FIX-719、FIX-695、FIX-696、FIX-697、FIX-724、FIX-725、FIX-726、FIX-727、FIX-728、FIX-735、FIX-736、FIX-737、FIX-739、FIX-740、FIX-741、FIX-742、DOC-032、DOC-033、MAINT-034 | 无开关；FIX-737 的归档按 `DEC-557` 逐批授权，回退不撤销已归档批次；FIX-742 只修复 FIX-720 path_window 校验在 loop_state 中的重复账本读取与投影索引，无新开关 | 还原代码、测试或文档文件；归档批次按回退计划恢复升级前快照，不改写历史证据 |

## 既有开关与登记项

- `GOVERNANCE_GOAL_BRIDGE`：取值语义沿用 0.103.4（`off`／`disabled`／`0`／`false`／`no` 关闭目标桥，其余未设值开启）。本版 FIX-733 调整策略子进程超时与目标锁等待并清理适配器自持锁；FIX-734 在目标因治理暂停时写入恢复标记，宿主重启后仅同一会话按标记自动恢复一次，桥工件仍是唯一治理真相。设 `GOVERNANCE_GOAL_BRIDGE=off` 不迁移、不回退已写入的 `path_state`、`PARKED`、交接文件或恢复标记；完整回退见[回退计划](rollback-plan-0.103.5.md)。
- `GOVERNANCE_ENFORCEMENT`、`GOVERNANCE_LEGACY_BEHAVIOR` 与 `STRATEGY` 中审查债相关登记项沿用 0.103.4 的取值与默认值，本版未改其语义。FIX-738 只对齐 `SKILL.md` 中对既有执法范围的措辞；FIX-739/FIX-740 对齐性能探针口径与 `core/perf-tolerance.json` 的 `import_count_max_delta=12`，不新增开关。
- FIX-702 的 `--bases`/`--bases-json` 与 `review.bases`、FIX-721 的 `--withdraw` 与撤回事件/归档目录、FIX-720 的 `path_window` 账本锚点、FIX-734 的恢复标记按 `DEC-558` 先例登记为破例（见变更记录 0.103.5 的「破例」一节），随候选提交与发布确认披露。

## 已知边界

- FIX-734：标记缺失或损坏时披露 `GOAL_RECOVERY_MARKER_INVALID`、不自动恢复并给出恢复流程；不同会话只提示、不跨会话自动恢复；会话或目标已消失的孤立标记本版不清理、不迁移。回退到 0.103.4 时旧版不认识该标记，按 0.103.4 的人工恢复流程处理或恢复升级前快照。
- FIX-736 只更新 `adapters/dsh/README.md`：文档记录 `workspace-write` 下直接调用会话内 `path-switch` 的免批准形态、`read-only` 不可写、DSH 0.4.0-rc.1 无命令级白名单及需用户同意的放宽路径；不改变代码行为。该文档读数不替代发布签核的独立复跑。
- FIX-735/FIX-739/FIX-740 的真实模型、GUI 与协调者会话内登记段仍未验证；补验前保持 `NOT_VERIFIED`。FIX-733 根因修复后的候选 C3 快照同场景隔离复跑已完成（39/39 admitted、0 `POLICY_TIMEOUT`、0 残留目标锁；旧快照 33/39、6 次超时、6 个残留锁），读数记入[发布核对清单](release-checklist-0.103.5.md)与转换提交 T。
- FIX-737 的账本归档、完整性验证与残留单元审计已按 DEC-686/DEC-687 完成；任务 REL-116 的 G9 归档完整性证据行 EVD-3279 已写入（任务级，非单元级）。候选 C1（`a3fc43cd`）的正式候选门因 FIX-742 失败后重新冻结为候选 C2；候选 C2（`b224d560`）的 CI 运行 52534115736 失败 3 项静态守护，FIX-742 R2 `7d3a9162` 修复后按 DEC-690 重新冻结为候选 C3；C1/C2 的 CI、候选包、回退演练、QA 验收与 G9 证据只作历史，候选 C3 的 CI（运行 52548453158，verify/windows-tests 通过）、候选包（4,461,229 B / SHA-256 `b15db894…`）、独立交付回执（`940f5f29…`）、回退演练与 FIX-733 复跑已取得并记入[发布核对清单](release-checklist-0.103.5.md)，G9 签核与正式候选门随后记录。

验收边界见[版本计划](version-plan-0.103.5.md)。如需恢复旧版判定，请按[回退计划](rollback-plan-0.103.5.md)操作。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
