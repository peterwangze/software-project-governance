# 0.103.5 发布签核

状态：候选 C3 已通过 G9 独立签核（`APPROVED_WITH_NOTES`，未解决阻断 0）与正式候选门（退出码 0、`pass=true`、`issues=[]`），转换提交 T 已登记 released 发布清单，待发行。候选 C1（`a3fc43cd`，树 `2b58afd9`）的正式候选门因 FIX-742 性能回归失败，按 `DEC-689` 重新冻结为候选 C2；候选 C2（`b224d560`）的 CI 运行 52534115736 `verify` 作业失败 3 项静态守护，FIX-742 R2 提交 `7d3a9162` 后按 `DEC-690` 重新冻结为候选 C3；本文件记录候选 C3 的身份、发布条件核对与 Release Reviewer 的 G9 签核结论。

## 候选身份

- 版本：0.103.5（缺陷补丁，进入 0.104.0 前的缺口收口与治理收敛）
- 候选提交：`15af71acc7e197d999ac9507e64296ae872b4ee6`
- 候选树：`a11af6c5b368e609c7343d8d5845faac32ec236d`
- 父提交：`7d3a9162d2db16abb08f771852c9fc113a85f720`（FIX-742 修复提交）
- 发布任务：REL-116
- 发布审查单元：`REL-116.release-g9-c3`
- 发布授权：`DEC-680`（用户 2026-12-29 指示完成 0.103.5 收口并发布；重冻结按 `DEC-689`/`DEC-690` 沿用）
- 历史：候选 C1（`a3fc43cd`）和候选 C2（`b224d560`）的 CI、候选包、交付回执、回退演练、FIX-733 复跑与 G9 签核只作历史，不用于候选 C3。

## 范围与验收

按 `docs/release/version-plan-0.103.5.md` 与 `docs/release/release-checklist-0.103.5.md`：FIX-733 至 FIX-742（FIX-742 为候选 C1 正式门发现的 path_window 性能回归修复）、FIX-695 至 FIX-702、FIX-705、FIX-706、FIX-710、FIX-711、FIX-714、FIX-718 至 FIX-728、DOC-032、DOC-033、MAINT-034。FIX-737 的账本归档按用户 2026-12-29 `DEC-557` 逐批授权（`DEC-686`）执行，残留单元与历史 WARN 按 `DEC-687` 处置；REL-111 保持 `DEC-558` 停放。

## 发布条件核对

- 候选门：`check-release --version 0.103.5 --unit REL-116.release-g9-c3 --require-changelog --lineage-mode candidate --require-delivery-evidence --json` 退出码 0、`pass=true`、`issues=[]`、`report_only=[]`；版本一致性、来源门、交付验收（PASS）、执行门、DSH 升级回归、归档完整性、release_docs、release_lineage、release_loop、变更记录、治理例外、投影与交叉引用全部通过；输出原件 `.governance/materials/REL-116/checks-c3/check-release-c3-formal.out` 13,278 B / SHA-256 `39c5f418abad3371078548608f7e2f8ae2545d261af2b876f36c254aac8f4546`
- 双平台 CI（verify、windows-tests）：运行 [52548453158](https://github.com/peterwangze/software-project-governance/actions/runs/52548453158)，检出合并提交 `e41c2336eaa61c4713976874d1a6a9d0f52bee86` 的树 `a11af6c5b368e609c7343d8d5845faac32ec236d`；verify 作业 162584177877 success（7719 tests OK skipped=9，日志 2,197,418 B / `d7fe480ffeea09c3eb82ca04663987994d7afb726c48c14d7080adc4b168f5a2`），windows-tests 作业 162584177405 success（6 tests OK skipped=1，日志 43,648 B / `45bd8564fe66df29757753c43fb2987c10c0bf1bed03c40f253a110978e748e0`）
- 回退演练（Windows、Ubuntu）：Windows `distribution-c3/package-win.json` 36,034 B / `553041d1…`、`rehearsal-win.json` 33,315 B / `d224f901…`；Ubuntu `package-ubuntu.json` 35,904 B / `71088d01…`、`rehearsal-ubuntu.json` 32,492 B / `b1c31b75…`；四阶段 PASS，命令数 50/35/50/35，rollback 快照恢复，Ubuntu `permissions_preserved=true`
- 独立交付验收：契约 `.governance/delivery-contract.json` 1,047 B / `d6fba8a11de4eccd1c69c39ef3999236b958ff27ce09e059d323acae0468e561`；回执 `.governance/delivery-receipt.json` 5,550 B / `940f5f2964699bd5a684c89152fb50816debaec62bf7dd7b49b6a440ed682ac4`；验收说明 `.governance/materials/REL-116/distribution-c3/acceptance.md` 20,579 B / `65498abf7b567b08278139fd90fd8f6e11f253da87f360e38d35aa4eda199915`；artifact/windows/ubuntu PASS，delivery acceptance PASS（issues=[]）
- 变更记录、功能开关与升级说明：`project/CHANGELOG.md` 0.103.5 一节、`docs/release/feature-flags-0.103.5.md`、`docs/release/rollback-plan-0.103.5.md`、`docs/release/version-plan-0.103.5.md` 随候选 C3 提交；破例与未验证项逐条披露。
- 任务 REL-116 的 G9 归档完整性证据行：EVD-3279（`archive.py verify --record-evidence --task REL-116 --gate G9`，Pass=True；任务级，非单元级）；归档授权 `DEC-686`（`DEC-557` 逐批授权），`check-archive-integrity` PASS。
- FIX-733 同场景隔离复跑：`distribution-c3/fix733-isolated-replay-2026-12-29.log` 4,336 B / `3cce93ae25daa557b0de6e4c809db220fb24d815d6a2d89e98311507a27b7c8a`；旧快照 33/39 admitted、6 超时、6 残留；C3 快照 39/39 admitted、0 `POLICY_TIMEOUT`、0 残留
- 已知限制与未验证项：真实模型与 GUI 实跑、协调者会话内登记段按 `DEC-630` 保持未验证；FIX-735/739/740/FIX-736 的保留项与披露见变更记录与核对清单；FIX-742 为性能修复（无新开关/持久数据），审查链 R0 `NEEDS_CHANGE` → R1 `APPROVED_WITH_NOTES` → R2 `APPROVED_WITH_NOTES`（0 阻断、1 非阻断备注）。

## G9 签核

- 审查者：Release Reviewer REL-116
- 审查单元：`REL-116.release-g9-c3`
- 结论：`APPROVED_WITH_NOTES`
- 未解决阻断：`0`
- 报告与摘要：报告 `.governance/reviews/REL-116.release-g9-c3-R0.md` 20,045 B / SHA-256 `8225a1aaf42125eaf15758fa6cac386c5dbbc98c175b1ef2a0823aac317ba0cc`；审查记录 `REVIEW-REL-116-R3`（`.governance/review-REL-116-R3.md`）761 B / SHA-256 `3d8901ac35cb26e795f213c26f18a4b2d2d29f07586ccf8aab32aa5344f2a1ca`

## 已知限制与披露

- 真实模型与 GUI 实跑未进行；协调者会话内登记段 `NOT_VERIFIED`；按 `DEC-630` 在用户提供密钥或批准条件时补验，补验前保持未验证。
- FIX-733 原 `run_all_v5.py` 驱动不可用、使用同布局重建脚本的限制保留；FIX-736 只改文档，其隔离 `sdk-preset` 读数不替代候选树复跑。
- FIX-737 归档批次不可逆，回退不撤销；REL-111 保持 `DEC-558` 停放、不归档；Check 18d-RB2/30 历史 WARN 已按 `DEC-687`/`DEC-688` 逐条解释并留决定记录。
- FIX-739 补核报告中部分核实/未能核实项按报告第 4 节保留；FIX-734/702/721/720 的破例按变更记录与功能开关清单披露。
- FIX-742 修复性能与投影索引，不改变 FIX-720 `path_window` 锚点核对语义；status 快速路径测试固定 `time.monotonic`，不直接守护 3000ms 预算；R1 最慢 `duration_ms=2480ms`（协调者侧最高 2710ms），R2 实测 `duration_ms=1918–2080ms`、`wall_ms=2276–2514ms`（余量约 920–1082ms）；C3 CI 与 Ubuntu 演练已通过，高负载下仍可能触及预算。
- `check-projection-sync` 的退出 1 仅来自未跟踪本地 `CLAUDE.md` 的 bootstrap drift（非发布内容）；28 个跟踪镜像一致。
- RISK-036 跟踪外部验证；official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自独立证据。

## 转换后的验证

转换提交 T 只更新发布清单与发布文字；T 的 CI、正式附件摘要与大小、主干合入、标签目标、匿名下载及隔离安装结果随发行单独核对，记入发行回执与 GitHub Release，不写入本页。请用发行页正式附件摘要校验下载。
