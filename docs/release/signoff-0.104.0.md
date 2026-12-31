# 0.104.0 发布签核

状态：候选准备中（待 G9 独立签核）。本文件记录 0.104.0 的候选提交、树号、发布条件核对与 Release Reviewer 的 G9 签核结论；未产生的值保留 `<待填>`，不以估计值代替。本文件当前为候选准备骨架，不构成 G9 签核或发布批准；Release Reviewer 独立审查后填写。

## 候选身份

- 版本：0.104.0（治理记录演进一期 minor）
- 候选提交：`<待填：候选提交号>`
- 候选树：`<待填：候选树号>`
- 父提交：`<待填：父提交号>`
- 发布任务：REL-117
- 发布审查单元：`<待填：REL-117.release-g9>`
- 发布授权：DEC-578（0.104.0 至 0.106.0 连续开工/发布授权）、DEC-696（启动 0.104.0）

## 范围与验收

按 `docs/release/version-plan-0.104.0.md` 与 `docs/release/release-checklist-0.104.0.md`：D0（FEAT-143 度量基线与评测集）、D1（FEAT-144 只读 SQLite 投影索引）、D2（FEAT-145 检索入口与引用原件检查）、D3（FEAT-146 bootstrap 多单元紧凑索引与可选 `loop status --brief`）、D4（FEAT-147 只读进度面）、D12（FEAT-149 CI 能力探针与环境矩阵）。D11（FEAT-148 落盘瘦身）按 DEC-699 顺延至 0.105.0，E5、E6 不计入 0.104.0 验收，D11a 最迟随 0.105.0 交付；G7 不适用。REL-117 发布面附带 G6 原生评分器修复（`skills/software-project-governance/infra/baseline/read_chain_taskset.py` 增加 `import json`，回归 `test_tool_event_args_match_command_regex` 在 `skills/software-project-governance/infra/tests/test_baseline_probes.py`），候选冻结时须随候选提交并复跑。

已取得的验收读数与限制见版本计划第三节与发布核对清单第 4 步：E4 公开集/留出集 QA 评测达标、QA 冷建 1.4136 s；G1 record-only、G2 scripted fresh-subprocess 70/70 且会话快照陈旧、G3 clean-fixture pass（real-repo WSL cross-mount 披露保留）、G4 pass 带披露（Check 30/30c WARN 非 PASS、Check 28s advisory ERROR）、G6 原生评分器已修复并复跑 exit 0 但 gate 级 not_measured、G8 待收尾正式首测。候选树读数与 G9 独立验收结论待后续取得。

## 发布条件核对

- 候选门：`<待填>`
- 同一候选树 CI（verify 3.9/3.10/3.11、windows-tests、sqlite-selfbuilt-probe）：`<待填>`
- 候选包与独立交付验收：`<待填>`
- 回退演练（Windows、Ubuntu）：`<待填>`
- 变更记录、功能开关与升级说明：`<待填>`
- 发布账本与候选清单（`release-ledger --version 0.104.0 --no-remote`）：`<待填>`
- 发布授权核对：`<待填>`
- 发布后收尾与 G8 正式读数：`<待填>`
- 已知限制与未验证项：见下节；其余见变更记录与核对清单。

## 已知限制与未验证项

- D11（FEAT-148）按 DEC-699 顺延至 0.105.0；E5、E6 不计入 0.104.0 验收；D11a 最迟随 0.105.0 交付；G7 不适用。
- D0：G1 record-only（有效日边界下新增行 0，边界日 19 行被排除，外置正文/静默摘要待 D11a/D13）；G2 为 scripted fresh-subprocess 70/70（非人工/独立新代理会话）且会话快照陈旧（2026-12-30 / 0.103.5 / 仅提及 3/14 单元）；G3 为 clean-fixture pass，real-repo `/mnt/d` 跨挂载下 WSL bootstrap 仍 exit 2、`loops.state=invalid`（本地 `.governance/review-REL-109-R3.md` 的 Windows 绝对报告路径在 WSL 下不可读），gemini runtime 缺失 5/6，macOS/其他宿主未覆盖；G4 Check 30/30c 为 WARN 163/140（非 PASS），Check 28s advisory ERROR：`evidence-log.md` 657,796 B > 650,000 B（`fatal_on_error=false`，不计入 `issues_count`），复审有效性 not_measured；G6 原生评分器已修复并复跑 exit 0，但 gate 级 not_measured（QA scripted transcript 非独立新代理会话；ABC 9 任务 `leak_rate=0.075`/`key_step_leaks=3`，全 12 任务 0.2885/6；D1–D3 卡片读链未测；旧读链基线 null）；G8 正式首测待收尾；E1/E9 为 provisional baseline_0（DEC-697），E8/E9 部分字段如实记缺。
- D1–D4/D12：D1 基准语料仅四本热账+归档（237 文件），WAL 仅 Linux 自编译 ≥3.51.3 白名单，Windows 不覆盖，本地未跑 Python 3.9（CI 跑）；D2 rewrite n3 未命中、paraphrase q9 单列披露、Check 44 WARN-only 与 D6 翻转接线；D3 G5 P95 4,821 ms 恰等于目标上限、timeout/deferred 20/20 仅告警、7 项 P3 备注留后续；D4 3 秒预算为阶段间协作式检查、单阶段慢盘/大文件解析不可中断；D12 macOS 未覆盖、常规作业 SQLite 3.45.1、工作流文本测试存在硬编码脆弱点。其余见变更记录与核对清单。
- QA 读数取自非冻结工作树（`ffa84d14` + 未提交发布面改动与 G6 评分器修复），候选树须重取 G1/G2/G3/G4/G6 与 E4，并复跑 G6 原生评分器与回归测试。
- RISK-036 外部验证项继续跟踪；真实模型/GUI 等外部条件类验证按既有决定保持未验证，直至补验。

## G9 签核

以下由 Release Reviewer 在独立审查后填写；候选准备阶段保持占位。

- 审查者：`<待填：Release Reviewer>`
- 结论：`<待填：APPROVED / APPROVED_WITH_NOTES / NEEDS_CHANGE>`
- 未解决阻断：`<待填>`
- 报告与摘要：`<待填>`
- 签核日期：`<待填>`
