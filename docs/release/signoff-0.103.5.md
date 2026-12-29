# 0.103.5 发布签核

状态：候选 C3 验证中（待 G9 独立签核）。候选 C1（`a3fc43cd`，树 `2b58afd9`）的正式候选门因 FIX-742 性能回归失败，按 `DEC-689` 重新冻结为候选 C2；候选 C2（`b224d560`）的 CI 运行 52534115736 `verify` 作业失败 3 项静态守护，FIX-742 R2 提交 `7d3a9162` 后按 `DEC-690` 重新冻结为候选 C3；本文件记录候选 C3 的身份、发布条件核对与 Release Reviewer 的 G9 签核结论，未产生的值保留 `<待填>`，不以估计值代替。

## 候选身份

- 版本：0.103.5（缺陷补丁，进入 0.104.0 前的缺口收口与治理收敛）
- 候选提交：`<待填：C3 提交号>`
- 候选树：`<待填：C3 树号>`
- 父提交：`7d3a9162d2db16abb08f771852c9fc113a85f720`（FIX-742 修复提交）
- 发布任务：REL-116
- 发布审查单元：`REL-116.release-g9-c3`
- 发布授权：`DEC-680`（用户 2026-12-29 指示完成 0.103.5 收口并发布；重冻结按 `DEC-689` 沿用）
- 历史：候选 C1（`a3fc43cd`）和候选 C2（`b224d560`）的 CI、候选包、交付回执、回退演练、FIX-733 复跑与 G9 签核只作历史，不用于候选 C3。

## 范围与验收

按 `docs/release/version-plan-0.103.5.md` 与 `docs/release/release-checklist-0.103.5.md`：FIX-733 至 FIX-742（FIX-742 为候选 C1 正式门发现的 path_window 性能回归修复）、FIX-695 至 FIX-702、FIX-705、FIX-706、FIX-710、FIX-711、FIX-714、FIX-718 至 FIX-728、DOC-032、DOC-033、MAINT-034。FIX-737 的账本归档按用户 2026-12-29 `DEC-557` 逐批授权（`DEC-686`）执行，残留单元与历史 WARN 按 `DEC-687` 处置；REL-111 保持 `DEC-558` 停放。

## 发布条件核对

- 候选门：`<待填：C3 正式 check-release 输出与 SHA-256>`
- 双平台 CI（verify、windows-tests）：`<待填：C3 CI 运行、检出树、测试读数与日志 SHA-256>`
- 回退演练（Windows、Ubuntu）：`<待填：C3 四阶段回执与摘要>`
- 独立交付验收：`<待填：C3 QA 回执与契约摘要>`
- 变更记录、功能开关与升级说明：`project/CHANGELOG.md` 0.103.5 一节、`docs/release/feature-flags-0.103.5.md`、`docs/release/rollback-plan-0.103.5.md`、`docs/release/version-plan-0.103.5.md` 随候选 C3 提交；破例与未验证项逐条披露。
- 任务 REL-116 的 G9 归档完整性证据行：EVD-3279（`archive.py verify --record-evidence --task REL-116 --gate G9`，Pass=True；任务级，非单元级）；归档授权 `DEC-686`（`DEC-557` 逐批授权），`check-archive-integrity` PASS。
- FIX-733 同场景隔离复跑：`<待填：C3 快照复跑日志与摘要>`
- 已知限制与未验证项：真实模型与 GUI 实跑、协调者会话内登记段按 `DEC-630` 保持未验证；FIX-735/739/740/FIX-736 的保留项与披露见变更记录与核对清单；FIX-742 为性能修复（无新开关/持久数据），审查 R0 `NEEDS_CHANGE` → R1 `APPROVED_WITH_NOTES`（0 阻断、1 非阻断备注）。

## G9 签核

- 审查者：Release Reviewer REL-116
- 审查单元：`REL-116.release-g9-c3`
- 结论：`<待填：APPROVED / APPROVED_WITH_NOTES / NEEDS_CHANGE>`
- 未解决阻断：`<待填>`
- 报告与摘要：`<待填>`

## 已知限制与披露

- 真实模型与 GUI 实跑未进行；协调者会话内登记段 `NOT_VERIFIED`；按 `DEC-630` 在用户提供密钥或批准条件时补验，补验前保持未验证。
- FIX-733 原 `run_all_v5.py` 驱动不可用、使用同布局重建脚本的限制保留；FIX-736 只改文档，其隔离 `sdk-preset` 读数不替代候选树复跑。
- FIX-737 归档批次不可逆，回退不撤销；REL-111 保持 `DEC-558` 停放、不归档；Check 18d-RB2/30 历史 WARN 已按 `DEC-687`/`DEC-688` 逐条解释并留决定记录。
- FIX-739 补核报告中部分核实/未能核实项按报告第 4 节保留；FIX-734/702/721/720 的破例按变更记录与功能开关清单披露。
- FIX-742 修复性能与投影索引，不改变 FIX-720 `path_window` 锚点核对语义；status 快速路径测试固定 `time.monotonic`，不直接守护 3000ms 预算；实测最慢 `duration_ms=2480ms`（协调者侧最高 2710ms），距 3000ms 预算余量约 290–520ms，Ubuntu/C3 CI 待复核，高负载下仍可能触及预算。
- `check-projection-sync` 的退出 1 仅来自未跟踪本地 `CLAUDE.md` 的 bootstrap drift（非发布内容）；28 个跟踪镜像一致。
- RISK-036 跟踪外部验证；official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自独立证据。

## 转换后的验证

转换提交 T 只更新发布清单与发布文字；T 的 CI、正式附件摘要与大小、主干合入、标签目标、匿名下载及隔离安装结果随发行单独核对，记入发行回执与 GitHub Release，不写入本页。请用发行页正式附件摘要校验下载。
