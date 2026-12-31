# 0.104.0 版本计划（治理记录一期：度量基线、只读检索、高密度读面与 CI 环境矩阵）

0.104.0 是治理记录演进一期（minor），按 `DEC-578`（0.104.0 至 0.106.0 连续开工/发布授权）与 `DEC-696`（启动 0.104.0）推进；范围以[路线图](roadmap-post-0.103.3.md)第四节第 1 小节与[治理记录演进设计](../architecture/governance-records-evolution-design.md)第 10.2 节「0.104.0 的发布下限」为准。当前状态：D0（FEAT-143）、D1（FEAT-144）、D2（FEAT-145）、D3（FEAT-146）、D4（FEAT-147）、D12（FEAT-149）均已合并入主干并完成各自内部审查；D11（FEAT-148）按 `DEC-699` 顺延至 0.105.0，E5、E6 不计入 0.104.0 验收。本文件是发布面准备文档：候选冻结、候选包、候选树双平台 CI、回退演练、QA 与交付验收、G9 独立签核、正式候选门、合入/标签/发行与收尾尚未在本文件中被声称完成，实际读数以[发布核对清单](release-checklist-0.104.0.md)与后续签核材料为准。

## 一、目的与依据

- **定位**：演进线 minor 版本，主题为「找得到、读得少、写得瘦；先有基线」。本版交付度量基线与评测集、只读 SQLite 投影索引、检索入口、bootstrap 紧凑索引与可选 `loop status --brief`、只读进度面、CI 能力探针与环境矩阵；不引入事件日志（D9 属 0.106.0），不执行落盘瘦身写入改造（D11 顺延至 0.105.0）。
- **依据**：`DEC-578`（连续开工/发布授权）、`DEC-696`（启动 0.104.0；0.103.5 收敛门槛已按 `DEC-692`/`DEC-693` 通过）、`DEC-697`（G5/E1/E9 基线口径）、`DEC-698`（D1 索引设计口径）、`DEC-699`（D11 顺延与 E5/E6 改记）、`DEC-701`（E4 计分口径澄清）；[路线图](roadmap-post-0.103.3.md)第四节第 1 小节；[治理记录演进设计](../architecture/governance-records-evolution-design.md)第 6、8、9、10、12 节；各切片本地材料 `.governance/materials/FEAT-143/`、`FEAT-144/`、`FEAT-145/`、`FEAT-146/`、`FEAT-147/`、`FEAT-149/`。
- **分析范围（P12）**：本计划分析范围为工作流整体、无排除项；已核对 0.104.0 发布下限内的全部切片、D11 顺延决定、E/G 指标、发布条件、回退边界与已知限制，未把未取得读数的项写成已通过。
- **与既有安排的关系**：按 `DEC-699`，D11（FEAT-148）从 0.104.0 顺延到 0.105.0；E5、E6 的 0.104.0 目标随 D11 改记到 0.105.0，0.104.0 验收读数不计 E5、E6；D11a（证据正文外置与 `artifacts/` 目录约定）最迟随 0.105.0 交付以满足 D8 保留映射依赖。其余 0.104.0 范围不变。
- **不引入的变更**：本版不新增环境变量；不新增持久权威数据模型；不改写历史账本；`governance-bootstrap`、`loop status` 默认输出不变；`--brief` 为可选参数；`governance-search` 默认只读、`--refresh` 为唯一显式写索引入口；`governance-progress` 零写入；Check 44 在本版为 WARN-only。

## 二、范围与任务

| 切片 | 任务 | 合并与提交 | 状态与要点 |
| --- | --- | --- | --- |
| D0 | FEAT-143 度量基线与评测集 | PR #68，合并 `eaeaf8e0`；实现 `43fff534`、`b5134c90` | 已完成。§9.2 九项交付物、阈值定标、G1-G8/E1-E10 基线表与材料指纹；只读采集，不改产品读面/写面。 |
| D1 | FEAT-144 只读 SQLite 投影库与增量验鲜 | PR #69，合并 `3178943c`；实现 `25e7736e`、`24feeb24`、`7b58502f`；CI 运行 52812123714 | 已完成。冷建/删库重建 ≤2 秒、真实跨进程锁、并发/崩溃恢复/损坏重建、无 FTS5 降级、Linux 自编译 SQLite 3.51.3 WAL 断言、Python 3.9/3.10 接入。 |
| D2 | FEAT-145 检索入口接入索引 | PR #72，合并 `9b55895f`；实现 `53b0e0e2`；CI 运行 52908730118 | 已完成。`governance-search`、Check 44「引用原件」WARN-only、`--refresh` 显式写索引、4 KB 返回预算、E4 公开集复测；QA 已在合并主干 `ffa84d14` 上完成独立 E4 公开集与留出集评测（聚合读数见第三节）。 |
| D3 | FEAT-146 bootstrap 多单元紧凑索引与可选 `loop status --brief` | PR #73，合并 `ffa84d14`；实现 `88202dd5`（含 `e1279aeb`、`20a17936`、`490292f1`）；CI 运行 52929197871 | 已完成。`governance-bootstrap/4` 只增不改；活跃单元紧凑索引；`loop status --brief` ≤2,500 B；默认输出逐字节不变；G5 P95 达标。 |
| D4 | FEAT-147 只读进度面 | PR #70，合并 `aa0655ea`；实现 `7bd0666b`、`9f91acec`；CI 运行 52888800379 | 已完成。`governance-progress` 一屏呈现目标/完成/在途/待决/下一步；零写入；JSON ≤8 KB、文本 ≤40 行、3 秒预算。 |
| D12 | FEAT-149 CI 能力探针与环境矩阵 | PR #67，合并 `c32a2a07`；实现 `66f0fd2d`；CI 运行 52686177806 | 已完成。runner 镜像钉住 `ubuntu-24.04`/`windows-2025`；Python 3.9/3.10/3.11 矩阵；Ubuntu 自编译无 FTS5 与 ≥3.51.3 两套 SQLite 探针；Windows 新测试发现规则。 |
| D11 | FEAT-148 落盘瘦身：证据正文外置与回执、观测记录收敛 | —（未合并入 0.104.0） | **顺延至 0.105.0（`DEC-699`）**；单元 dormant；E5、E6 不计入 0.104.0 验收；D11a 最迟随 0.105.0 交付。 |
| 规程 A/B | 逐版收尾规程、工单最小注入面规程 | — | 自 0.104.0 起人工执行；0.104.0 自身收尾按规程 A 执行并留证。 |

**REL-117 发布面附带修复（G6 原生评分器）**：QA follow-up 发现 G6 原生 `score-transcript` 在含 tool 事件的 transcript 上因 `skills/software-project-governance/infra/baseline/read_chain_taskset.py` 缺少 `import json` 而 `NameError`（exit 1）。工作树已修复（增加 `import json`）并新增回归测试 `test_tool_event_args_match_command_regex`（`skills/software-project-governance/infra/tests/test_baseline_probes.py`）；该修复随 REL-117 候选提交，候选冻结后须复跑原生 `score-transcript`、回归测试与 G6 读数。本次发布文档更新未修改产品代码，仅记录该修复与读数。

## 三、验收读数（E/G）

### 3.1 0.104.0 验收相关读数

| 指标 | 0.104.0 目标／口径 | 当前读数与来源 | 状态／待办 |
| --- | --- | --- | --- |
| E3a `status --brief` 输出字节 | 文本与 JSON 两个面均 ≤2,500 B；默认输出不变 | FEAT-146 文本 308 B（LF 原始 309 / CRLF 315）、JSON 712 B（LF 713 / CRLF 714）；REL-111 文本 475 B（CRLF 482）、JSON 951 B（CRLF 953）；默认输出改动前后逐字节相同（3,596 B / 4,559 B）。来源：`.governance/materials/FEAT-146/e3a-brief-bytes.json` | 达标 |
| E3b bootstrap 覆盖活跃单元 | 未截断时 100%；≤8 KB；截断时本会话与待裁决单元优先并披露 | 活跃单元 27/27 全覆盖（未截断），payload 7,400 B / CRLF 原始 stdout 7,402 B ≤8,192 B；session 1/1、needs_verdict 3/3 在场；D0 冻结分母 31 已对账（树状态变化）。来源：`.governance/materials/FEAT-146/e3b-bootstrap-coverage.json` | 达标 |
| E4 检索命中（公开集与留出集） | 公开集：id/literal/trace 首位 7/7；rewrite 前五 ≥5/6；paraphrase q9 单列披露；缺席返回空。留出集：id/literal/trace 首位 7/7；rewrite 前五 ≥4/6；paraphrase q9 单列披露；缺席返回空。单次 ≤4,096 B；冷建 ≤2 秒 | QA 在合并主干 `ffa84d14` 上独立评测（2026-12-31，D0 冻结语料临时副本）：公开集 id 4/4、literal 2/2、trace 1/1（q7 首位 `FEAT-121`，`trace.path=[EVD-2254, DEC-396]`）、rewrite 前五 5/6、paraphrase q9 top1/top5 0/1 单列披露、缺席空；留出集 id 4/4、literal 2/2、trace 1/1、rewrite 前五 5/6（≥4/6）、paraphrase q9 top1/top5 1/1 单列披露、缺席空；全部 `fresh`、无 `source_fallback`、最大原始 stdout 公开 2,115 B / 留出 2,174 B ≤4,096 B、零写入；冷建 `build_seconds=1.4136` s（wall 1.6923 s）≤2.0 s，`journal_mode=delete`、SQLite 3.50.4、Python 3.14.3。来源：`.governance/materials/FEAT-145/e4-summary.json`、`e4-holdout-summary.json`、`e4-public-raw.json`（私有留出集题面/目标不外发）；D1 基准冷建 1.5427 s、删库重建 1.4263 s（`FEAT-144/benchmark_summary.json`） | 公开集与留出集均达标；QA 冷建达标；D2 早期并发冷建 2.324 s 读数仅作历史观察（隔离 1.9186 s） |
| E5 写放大与行长 | 0.104.0 目标随 D11 改记到 0.105.0 | D0 基线已记录：evidence-append 2 份 / 均 1,143.2 B / 2.299×；review-record 4 份 / 均 2,269 B / 3.151×；锁 acquire 1 份 / 704.9 B、amend 2 份 / 673.1 B；EVD 行均 2,508.1 B（热账 1,569.9 B）；store-ops 锁类占比 64.76%；write-guard deferred ledger 1,040 行（943 零命中）。来源：`FEAT-143/write-amp-baseline.json`、`threshold-calibration.md` | 按 `DEC-699` 不计入 0.104.0 验收；随 D11 在 0.105.0 验收 |
| E6 热账本增速 | 0.104.0 目标随 D11 改记到 0.105.0 | D0 读数：7 天 11,482.6 B/天、30 天 10,148.0 B/天；证据热账 628,661 B，距 error 650,000 余 21,339 B。来源：`FEAT-143/ledger-inventory.json`、`threshold-calibration.md` | 按 `DEC-699` 不计入 0.104.0 验收；随 D11a 在 0.105.0 验收 |
| G1 审计回源成功率 | 只对 D2 上线后新增的决定、审查回执、收尾证据计分；≥99%；外置正文缺失 0；静默只给摘要 0；样本不足按 D0 定标兜底 | QA 2026-12-31 读数（非冻结工作树 `ffa84d14` + 未提交发布面改动）：D2 有效日 `2026-12-31`，严格 `>` 有效日边界下 Check 44 `new_rows=0`、`references=0`、`valid=0`、`invalid=0`；直接扫描 149 文件 / 7,349 行，最大行日期 `2026-12-31`，新增行 0；边界日 19 行（17 review、2 decision，如 `DEC-700`、`REVIEW-FEAT-144-R1`）被严格边界排除；样本 <30，按 D0 定标记 `not_evaluable_no_new_references`（只记录不断言）；外置正文缺失与静默只给摘要均 not_measured（D11a/D13 未交付，Check 44 本版不实现外置正文检查）。D0 存量：8,322 引用行 / 0 带行文本指纹（0.0%，只记录不断言）。来源：`.governance/materials/REL-117/qa/qa-readings.json`、`summary.md`、`raw/g1-check44.json`、`raw/g1-direct-scan.json`、`FEAT-143/baseline-metrics.md`、`threshold-calibration.md` | **not_measured（record-only）**：0 个新增行样本，不能断言 ≥99%；外置正文/静默摘要待 D11a/D13；候选树/后续周期重取；存量不用于判定 |
| G2 跨会话恢复成功率 | 固定任务集 ≥10 个；新会话只运行 bootstrap、`status --brief` 并读会话快照，回答五问；不低于基线 | QA 2026-12-31 scripted fresh-subprocess（非冻结工作树）：固定 14 单元（12 活跃 + FEAT-143/REL-116 两个已完成）×5 问 = 70/70 匹配（100%）；brief JSON 与文本两面五问全匹配，文本 312–530 B、JSON 自报 709–971 B，均 ≤2,500 B；每单元 bootstrap/status exit 0；bootstrap `resolved_root_ok=true`、active_version=0.104.0、active_index 26/26 未截断、12/14 在活跃索引（两个已完成单元不在 active-only 索引，符合预期）；**会话快照陈旧**：`.governance/session-snapshot.md` 2026-12-30 / 0.103.5 / 称 0.104.0 未开始、仅提及 3/14 单元、`snapshot_fresh=false`；五问答案来自 bootstrap+brief 并与全量 loop status 比对。方法为全新子进程而非人工/独立新代理会话；D0 基线未测，无法比较“不低于基线”。来源：`.governance/materials/REL-117/qa/tasks/g2/g2-results.json`、`qa-readings.json`、`summary.md` | **pass（scripted fresh-subprocess）**；方法限制与快照陈旧已披露；候选树重取 |
| G3 多宿主读面可用性 | 宿主矩阵以 `check-agent-adapters` 为准（六个适配面）；bootstrap、进度面、检索入口在可覆盖宿主上 100% 可用，含降级路径 | QA 2026-12-31 读数（非冻结工作树）：`check-agent-adapters` 静态 6 适配面（claude/codex/gemini/opencode/dsh/pi）全 runtime-verified；`--runtime` 探针 5/6 存在、Windows gemini `command not found`（exit 1）。Windows 3/3 面有效结构化 JSON exit 0（bootstrap `resolved_root_ok=true`/`loops.state=ready`；progress `status=ok`/index missing；search `status=ok`/count=1/source_fallback）。**WSL Ubuntu clean POSIX fixture（最小 `.governance`，无 review 记录、无 Windows 绝对路径）3/3 面 exit 0 有效 JSON**：bootstrap exit 0/schema 4/`resolved_root_ok=true`/`active_version=0.104.0`/`loops.state=empty`；progress exit 0/`status=ok`；search exit 0/`status=ok`/count=1/source_fallback。**real-repo `/mnt/d` 跨挂载披露**：WSL bootstrap 返回有效 JSON（7,646 B）但 exit 2、`loops.state=invalid`，根因为本地 `.governance/review-REL-109-R3.md` 第 7 行 `report:` 为 Windows 盘符绝对路径、WSL 下不可读，致 rel109 三个单元 review evidence UNKNOWN（`rel109.release-0.102.2` / `rel109.release.f-0.102.2` / `rel109.release.sync-0.102.2`）；同树 Windows ready/exit 0；属数据可移植性问题，clean fixture 证明读面在 WSL 可用。macOS 等其他宿主与各适配器运行时内执行未覆盖并披露。来源：`.governance/materials/REL-117/qa/raw/check-agent-adapters*.json`、`g3-win-*.json`、`g3-wsl-*.json`、`g3-wsl-clean-fixture.json`、`qa-readings.json`、`summary.md` | **pass（clean-fixture 口径；real-repo cross-mount 披露保留）**；Windows 3/3、WSL clean fixture 3/3 达标；real-repo WSL bootstrap 仍 exit 2/`loops.state=invalid`（本地 review 回执 Windows 绝对路径跨挂载不可读），gemini runtime missing（5/6）、macOS/其他宿主未覆盖；需 Release Reviewer 确认口径并披露，不得隐去限制 |
| G4 质量门与独立审查链 | `check-governance` 全量问题数不增；检查 30、30c、37 通过；复审有效性 0.104.0 只记录不断言（0.106.0 起按绝对值） | QA 2026-12-31 在非冻结工作树运行 `check-governance --level strict --fail-on-issues`（full，JSON 与全量文本）：exit 0、`ok=true`、`issues_count=0`，文本 931 行 / 113,546 B，“PASSED — 0 issues found”；Check 37 PASS；**Check 30 WARN（163 closure WARN）、Check 30c WARN（140 历史 review identity notices、0 undated）**，计数与 D0 基线一致但不是 PASS；**Check 28s advisory ERROR**：`evidence-log.md` 657,796 B（642.4 KB）> 650,000 B（超 7,796 B，`fatal_on_error=false`，不计入 `issues_count`），`decision-log.md` 209,935 B（205.0 KB）WARN；Check 44 new rows 0、historical skipped 2,486、no-date 541；复审有效性 not_measured（0.104.0 只记录）。D0 基线：full strict `ok=true`、`issues_count=0`、exit 0，Check 30/30c 同计数 WARN（`FEAT-143/raw/check-governance-full.json`）。来源：`.governance/materials/REL-117/qa/raw/check-governance-strict.stdout.json/.txt`、`raw/g4-summary.json`、`qa-readings.json`、`summary.md` | **pass（带披露）**：`issues_count=0`/`ok=true`/exit 0 与 D0 基线一致；Check 37 PASS；Check 30/30c 为 WARN（与基线同计数）不是 PASS，需 Release Reviewer 确认既有口径；Check 28s advisory ERROR 不计入 issues 但需按 `DEC-557` 处置/披露；复审有效性只记录；候选树重取 |
| G5 bootstrap 耗时与失败率 | baseline_0 = D0 20 次 wall_ms P95 4,383 ms；0.104.0 目标 P95 ≤4,821 ms；failure_rate 与 json_parse_failures 不升；重建连续失败 0 | D3 20 次：wall P50 3,983 ms、P95 4,821 ms（恰等于目标）、max 5,815 ms；failure_rate 0、json_parse_failures 0；timeout/deferred 20/20 仅告警；阶段耗时 active_index P95 41.2 ms、index status P95 1.4 ms，索引文件未创建。来源：`FEAT-146/g5-bootstrap-timing.json`、`g5-stage-timings.json` | 达标（贴线、无余量；高负载风险见第五节） |
| G6 漏读率 | 四类读面、≥12 任务、≥48 清单项；新读链不高于旧读链；关键步骤漏读 0 | QA 2026-12-31 follow-up 读数（非冻结工作树）：**原生评分器缺陷已在工作树修复**（`skills/software-project-governance/infra/baseline/read_chain_taskset.py` 增加 `import json`；回归测试 `test_tool_event_args_match_command_regex` 在 `skills/software-project-governance/infra/tests/test_baseline_probes.py`）；native `score-transcript` 复跑 **exit 0**，与辅助分一致：全 12 任务 / 52 项 `leak_rate=0.2885`、`key_step_leaks=6`、`fidelity_mismatches=0`、`blocking=true`；ABC 9 任务 / 40 项（0.104.0 计分三类读面）`leak_rate=0.075`、`key_step_leaks=3`、`fidelity_mismatches=0`、`blocking=true`（**不是 gate pass**）；未触发 A2-4/B2-3/C2-4 均为仅接受 `ask_user_question`/`AskUserQuestion` tool 事件的 key_step 项（QA 角色不能调用、只读任务无范围/验收变化，未伪造事件）；其余 37/37 可测项触发、5/5 证据保真一致。D1–D3 卡片读链 0/12 未执行（D6 卡片未在 0.104.0 交付，按设计 §7.5 不计入 0.104.0 计分并披露未测）；旧读链基线 `leak_rate=null`，无法比较“新不高于旧”；gate 级 G6 仍需隔离副本中的新协调者子代理独立会话（当前为 QA 脚本化 transcript，非独立新代理会话）。来源：`.governance/materials/REL-117/qa/tasks/g6/transcript.json`、`native-score-full-12.json`、`native-score-abc-9.json`、`score-abc-9.aux.json`、`score-full-12.aux.json`、`raw/score-native-*.stderr.txt`（修复前历史）、`qa-readings.json`、`summary.md` | **gate 级 not_measured**；原生评分器已修复并复跑 exit 0，native 与辅助分一致；scripted 读数 `leak_rate=0.075`/`key_step_leaks=3`（ABC 9 任务，blocking=true，3 项 AskUserQuestion-only 未触发）不是 gate pass；卡片读链 D1–D3 未测；需新协调者子代理在隔离副本重取 |
| G7 并存期完整性 | 仅对存在并存期行为的版本适用 | 0.104.0 无并存期（D11 顺延，D9 在 0.106.0） | 不适用 |
| G8 收尾残留 | 本版登记的临时分支引用与临时文件残留 0；未合入分支 100% 登记去向 | D0 预演（2026-12-30，D12 合并后）：master 两端一致 `c32a2a07`；register 2 个分支（`zcode/feat-143-d0` active、`zcode/feat-149-d12` merged_deleted）；`unmerged_without_disposition=0`、`g8_residual_branch_refs=0`、登记临时文件 residual 0；发现式扫描 20 个文件。正式 G8 在 0.104.0 收尾清理后首测。来源：`FEAT-143/closeout-probe.json`、`threshold-calibration.md` | **待 0.104.0 收尾正式首测**；阻断收尾 |
| D12 环境矩阵 | 两个 CI 作业实跑探针并留档；runner 钉版本；Python 3.9/3.10；Ubuntu 自编译无 FTS5 与 ≥3.51.3 两套 SQLite 断言；常规双平台保持回滚日志模式 | CI 运行 52686177806 五项全绿；探针：Ubuntu 3.9.25/3.10.22/3.11.18 SQLite 3.45.1 FTS5 可用；Windows 3.11.9 SQLite 3.45.1 FTS5 可用；自编译 no-FTS5 3.51.3 FTS5=false；自编译 FTS5 3.51.3 FTS5=true。来源：`.governance/materials/FEAT-149/ci-run-52686177806/summary.md` | 达标 |

> 注：G1–G4/G6 的 QA 读数取自 2026-12-31 的非冻结工作树（`ffa84d14` + 未提交的 REL-117 发布面改动与 G6 评分器修复），不是冻结候选树；候选冻结后须在候选树上重取 G1/G2/G3/G4/G6（及 E4）读数。

### 3.2 D0 基线／仅记录指标（0.104.0 不作为门禁目标，除注明外）

| 指标 | 读数与来源 | 说明 |
| --- | --- | --- |
| E1 启动读取量 | provisional baseline_0（`DEC-697`）：command_chain 固定 5 任务 gate 均值 40,107 tok、host 均值 18,555；0.105.0 目标 ≤20,000 gate tok。来源：`FEAT-143/read-chain-baseline.json`、`threshold-calibration.md` | 0.103.5 DSH 端到端轨迹不可得（止于 2026-10-16），待重测替换；0.105.0 目标 |
| E2 规则手抄重复 | 4 组（静态沿用文档基线，未在 0.103.5 树重测）。来源：`FEAT-143/baseline-metrics.md`、`threshold-calibration.md` | 0.105.0 目标 0 组 |
| E7 | 设计 v2 的 E7 已并入 G8（收尾残留），不单列 | 见 G8 |
| E8 治理动作成本 | 结构化台账 70 行、合计 118,022,617 token、中位 928,118；宿主机未回传注入面清单/角色枚举/工单类型枚举等字段。来源：`FEAT-143/governance-action-cost.json`、`baseline-metrics.md` | 0.105.0 目标（复审新开增量单次 ≤300,000 token 等） |
| E9 缓存分项 | provisional baseline_0（`DEC-697`）：DSH 历史工作区 input 192,645,266（known 41,972/unknown 31）、cache_read 7,235,276,952（known 41,504/unknown 499）、cache_write known 0/unknown 42,003、output 39,874,733；ZCode 305 请求 in 100,173,049 / cache 96,948,224 / out 440,162；`cache_creation` 如实记缺。来源：`FEAT-143/governance-action-cost.json`、`baseline-metrics.md` | 待 0.103.5 DSH 轨迹后重测替换；0.105.0 目标「不低于基线」 |
| E10 整读热账本的入口数 | D0 5 个可用面 0 命中；D3 8 个面 0 命中。来源：`FEAT-143/ledger-inventory.json`、`FEAT-146/e10-surfaces.json` | 0.105.0 目标 0 |
| G4 复审有效性 | 无机器可读退回缺陷台账，D0 如实记缺（未伪造 0） | 0.104.0/0.105.0 只记录；0.106.0 起按绝对值 |

## 四、发布边界与条件

### 4.1 发布下限与边界

- **发布下限**：D0–D4 与 D12（设计 §10.2）；D11 按 `DEC-699` 顺延到 0.105.0，E5/E6 不计入 0.104.0 验收，0.104.0 的验收读数相应不计 E5/E6；D11a 最迟随 0.105.0 交付以满足 D8 保留映射依赖。
- **读面/写面边界**：D1–D4 均为只读派生层；唯一显式写入口为 `governance-search --refresh`（写 `.index.sqlite` 派生索引）；`governance-progress` 零写入；`governance-bootstrap/4` 只增顶层 `governance`、`index`、`active_index`，旧字段与默认输出不变；`loop status --brief` 可选；Check 44 WARN-only；`governance-index.py` 为独立 CLI，WAL 白名单仅 `("linux", ">=3.51.3")`，Windows 不入白名单。
- **数据边界**：无不可逆迁移；新增派生文件 `.governance/.index.sqlite`（及可能的 `-wal`/`-shm`）、`.governance/.index.lock`、`.governance/.index.pending-rebuild`；不新增权威账本格式；不改写历史记录；`D11` 的外置正文/回执收敛不在本版。
- **回退边界**：删除 `.index.sqlite*` 即回到原读路径，没有独立索引开关；D0 只读；D12 只改 CI 配置与 CI 用脚本，单提交回退；完整回退到 0.103.5 的步骤见[回退计划](rollback-plan-0.104.0.md)。

### 4.2 发布条件（候选门与正式门之前核对）

1. **候选门**：`check-release --version 0.104.0 --unit REL-117.release-g9-<候选轮次> --require-changelog --lineage-mode candidate --require-delivery-evidence --json` 退出码 0、`pass=true`、`issues=[]`；版本一致性、来源门、交付验收（PASS）、执行门、发布文档、发布账本、变更记录、治理例外、投影与交叉引用全部通过；输出原件与 SHA-256 记入发布核对清单。候选门正式读数取得前不得把预检当正式门。
2. **同一候选树持续集成**：`verify`（3.9/3.10/3.11）、`windows-tests`、`sqlite-selfbuilt-probe` 在候选树通过，实际检出树等于候选树；运行地址、合并提交/树、作业号、测试读数与日志 SHA-256 记入发布核对清单。
3. **G9 独立签核**：Release Reviewer 对同一候选独立签核，审查单元与报告写入 `docs/release/signoff-0.104.0.md`；未解决阻断必须为 0；签核前核对本计划第三节全部适用读数（含 QA 的 G1/G2/G3/G4/G6 读数与限制、E4 公开集与留出集、G8 收尾口径）。
4. **候选包与交付验收**：用 `git archive` 导出候选提交到隔离目录，运行 `npm pack --offline --ignore-scripts --json`；记录字节数、SHA-256、npm integrity/shasum、文件数、解包字节、file_tree_sha256、facts.json SHA-256，并逐文件比对包与导出树；独立验收者按交付契约出具交付回执（artifact/windows/ubuntu 全 PASS，delivery acceptance PASS，issues=[]）。
5. **回退演练**：按[回退计划](rollback-plan-0.104.0.md)在 Windows 与 Ubuntu 上完成四阶段演练，记录命令数、快照恢复、用户文件与权限保持读数、包级与演练 JSON 的字节/SHA-256。
6. **文档与披露**：`project/CHANGELOG.md` 0.104.0 一节、`docs/release/feature-flags-0.104.0.md`、`docs/release/rollback-plan-0.104.0.md`、`docs/release/version-plan-0.104.0.md` 随候选提交；写明范围、D11 顺延、功能开关与默认值、升级说明、已知限制与未验证项；本版不新增环境变量，不改动用户已确认规则（除新增只读面/可选参数与 WARN 检查外）。
7. **发布授权与收尾**：发布授权依据 `DEC-578` 与 `DEC-696`；合入主干、打标签与发行前由 Coordinator 核对授权与发布条件；合入后按 P9 同步本地主干与活动分支、清理已合入临时分支，按规程 A 完成 0.104.0 收尾、G8 正式读数与清理回执；发布后匿名下载核对发行页摘要并在隔离目录安装复验入口、版本与项目根。
8. **发布后核对**：逐版收尾规程五步（合入、发布、同步本地主干、清理、目标对照）；`closeout-0.104.0.md` 与目标对照表按设计 §10.4/§10.5 留证；RISK-036 外部验证项继续跟踪。

## 五、已知限制、未验证项与待处置问题

### 5.1 D0 基线与度量

- G1/G2/G3/G4/G6 的 QA 读数已取得（见第三节），但 G1 为 record-only（0 个新增行样本）、G3 为 clean-fixture pass（real-repo WSL bootstrap 仍 exit 2/`loops.state=invalid`，触发来源为本地 `.governance/review-REL-109-R3.md` 的 Windows 绝对路径跨挂载不可读；gemini runtime missing 5/6、macOS/其他宿主未覆盖）、G6 gate 级仍 not_measured（原生评分器已在工作树修复并复跑 exit 0；scripted 读数 `leak_rate=0.075`/`key_step_leaks=3`，不是 gate pass；卡片读链 D1–D3 未测），G2 为 scripted fresh-subprocess 且会话快照陈旧，G4 的 Check 30/30c 为 WARN（非 PASS）、复审有效性未测；G2/G6 的 D0 基线未测。E1/E9 按 `DEC-697` 为 provisional baseline_0（0.103.5 DSH 轨迹不可得，止于 2026-10-16），待重测替换；E8/E9 的宿主未回传字段（注入面清单、角色/工单类型枚举、`cache_creation`）如实记缺；G5 baseline_0 的 20/20 次 timeout/deferred 与旧文档基线差异已按 `DEC-697` 记录；G8 发现式扫描分母规则已定标，正式首测在收尾；D0 冻结语料为 0.103.5 账本逐字副本，仅本地内部使用，不得外发或进入发布包/CI artifact。
- 留出集 15 题私有同构集已校验（6 改写；类别与 `source_family` 配比与公开集一致；题干无记录编号），**未调参**；不得随发布材料分发或交给 D2 实施方。QA 已在合并主干 `ffa84d14` 上完成独立公开集与留出集评测，聚合读数见第三节（仅计数与文件 SHA，不含题面/目标；私有留出集文件不随发布材料分发）。QA 运行前发现 D0 `frozen-corpus` 有一个 0 字节 `.index.lock`（不在 237 项 manifest 范围内）；QA 只读复制、未修改 D0 材料，随后已移除，D0 manifest 保持 pristine（`corpus-manifest.json` 指纹与 237 项条目哈希前后一致）。

### 5.2 D1 索引层

- 基准范围：D0 冻结语料只含四本热账 + `archive/**/*.md`（237 文件 / 12,028,634 B / 16,127 行），不含治理根顶层 Markdown；真实治理根会解析更多顶层文件。D1 解析行 8,791 / 带 ID 行 8,479，与 D0 manifest 的 `row_count=9,273` / `id_row_count=7,803` 口径差异已注明（D1 跳过表头/分隔行并识别加粗优先级行）。
- WAL 仅由 Ubuntu 自编译 SQLite ≥3.51.3 作业补验并写入白名单；Windows 与常规 3.11 作业保持默认回滚日志模式；本地 Windows 跳过 POSIX WAL 用例；Python 3.9 运行时仅由 CI 实跑（本地仅 3.14）。
- 读路径在陈旧/缺索引/损坏/模式不符/待重建/锁忙/能力不符时回退源码解析并报告状态；读等待超时回退（`busy_timeout`）与重建占用有界重试已测，但慢盘/超大语料下的等待时长仍需发布环境观测。`records.text` 列按 `DEC-698` 保留。

### 5.3 D2 检索与引用检查

- 公开集 `rewrite` 5/6（n3 通用模板句无内容词，未命中；按 `DEC-701` 不作调整）；paraphrase q9 top1/top5 0/1 单列披露，不作门槛；`n4` 经 ref-row 提升命中。QA 在合并主干 `ffa84d14` 上复测冷建 `build_seconds=1.4136` s（wall 1.6923 s）≤2.0 s 阈值，`journal_mode=delete`、SQLite 3.50.4、Python 3.14.3；D2 早期并发下 2.324 s（隔离 1.9186 s）仅作历史观察。QA 公开集最大原始 stdout 2,115 B、留出集 2,174 B ≤4,096 B；公开集索引模式 exact 5 / fts 8 / fallback 2，留出集 exact 5 / fts 9 / fallback 1，全部 `fresh`、无 `source_fallback`、零写入。
- Check 44 为 WARN-only（`severity=WARN`、`issue_count=0`、`release_gate_classes` C 类、`ADVISORY_SEGMENTS` 含 44），`CITATION_ORIGIN_EFFECTIVE_DATE="2026-12-31"`；D2–D6 期间写下的不合规新行在 D6 翻 FAIL 时需补正/迁移或记录范围决定，D6 翻转不是单常量修改（须同步 `citation_domain` 三常量、`registry.ADVISORY_SEGMENTS`、`release_gate_classes` 与 health section 接线）。P3 备注：materials/审查报告排除夹具区分度偏弱（D1 用例兜底）、两处未使用定义、首段含空格的路径截断边界、D6 文案 `non-blocking` 硬编码。

### 5.4 D3 bootstrap 与 brief

- G5 P95 4,821 ms 恰等于目标上限（baseline 4,383 × 1.1），max 5,815 ms，timeout/deferred 20/20 仅告警；无性能余量，高负载下可能越线，后续版本加前置阶段需复测。P3 备注（`REVIEW-FEAT-146-R0` 7 项随下一版处理）：最小投影新增顶层 `truncated` 且可弹性裁剪新面、`--brief --unit` 额外接受 `task_id`、UNC 路径脱敏正则缺口、G5 顶层 `index_rebuild_consecutive_failures` 仍为 null、E3a 字节口径文档细节、文本面兜底截断可能切尾、测试方法命名遗留。D3 同时修复了既有模块 Python 3.9 导入兼容（`loop_wip_budget.py` 等 4 个模块缺少 `from __future__ import annotations`）并把 `test_fix709_g4` limit 从 64 调到 512（P11 依据已注明）。`test_verify_workflow` 从 `infra/tests` 目录运行有 6 项失败（`HOST_PROJECT_ROOT` 解析分歧），仓库根运行相关方法通过。

### 5.5 D4 只读进度面

- 3 秒预算为阶段间协作式检查（plan-tracker 每 256 行检查 deadline）；`status_index` 指纹比对、`flow-unit-runtime.json`（约 1.5 MB）/`pending-questions.json`（约 401 KB）解析等单阶段不可中断，慢盘/超大语料下墙钟可能超过 3 秒至当前阶段完成（已披露，不作硬实时中断承诺）。`_derive_next_action()` 复用 `governance_readers` 私有 helper（try/except 保护），后续可提供公开稳定 helper。Python 3.9 运行时由 CI 验证（本地仅 3.14）。实测 JSON 8,147 B（payload 8,145 + CRLF 2）≤8,192 B、文本 35 行 / 4,417 B、内部 143 ms / 墙钟 657.1 ms、零写入、无索引可用。

### 5.6 D12 CI 环境矩阵

- WAL 仅在 Ubuntu 自编译 SQLite 3.51.3 作业的临时探针库验证；产品索引 WAL 路径仅白名单 `(linux, >=3.51.3)`，Windows 未入白名单。常规作业系统 SQLite 3.45.1 低于 3.51.3；macOS 无 CI/本机环境未覆盖。P3 备注：常规作业“不跑 WAL”的措辞与探针临时库 WAL 读数需区分、工作流文本测试对注释/runner 标签硬编码脆弱、`test_contract_matrix.py:536` 注释仍写 `.gitattributes` 只锁 `*.py/*.json`（纯注释）。

### 5.7 治理健康与待处置问题（非本发布面可修）

- **Check 28s 证据账本体积**：QA full strict 与当前 `check-governance --quick` 读数均为 `.governance/evidence-log.md` 657,796 B（642.4 KB；FEAT-146 E10 时为 651,523 B），超过 650,000 B 的 ERROR 线（超 7,796 B，`fatal_on_error=false`，不计入 `issues_count`），`decision-log.md` 209,935 B（205.0 KB）WARN；证据账本自 0.103.5 发布后追加增长，按 0.103.5 回退计划/归档授权口径，归档或瘦身须经用户逐批授权（`DEC-557`），本发布面**不归档、不删除、不改写**证据账本，留待 Coordinator/维护单元按授权处置或披露。设计 §6.2 说明 Check 28s 为提示级（不计入 `issues_count`、不挡发布），但全量检查文本汇总会列出 `[ERROR]`，G4 与发布签核须如实记录当前读数与处置。
- **G4 full strict 读数（QA 2026-12-31，非冻结工作树）**：`check-governance --level strict --fail-on-issues` exit 0、`ok=true`、`issues_count=0`；Check 37 PASS；Check 30 WARN 163 closure WARN、Check 30c WARN 140 历史 review identity notices（与 D0 基线同计数，**不是 PASS**）；Check 44 new rows 0 / historical skipped 2,486 / no-date 541；复审有效性 not_measured（0.104.0 只记录）；Check 18d-RB2/25/35 等既有 WARN/notice 已披露；候选树全量读数待重取。原件见 `.governance/materials/REL-117/qa/raw/` 与 `summary.md`。
- **G3 多宿主读面（clean-fixture pass；real-repo cross-mount 披露保留）**：静态 6 适配面全 runtime-verified；`--runtime` 探针 5/6 存在，Windows `gemini` 缺失（exit 1）；Windows 3/3 面有效结构化 JSON exit 0；**WSL Ubuntu clean POSIX fixture 3/3 面 exit 0**（bootstrap schema 4/`resolved_root_ok=true`/`active_version=0.104.0`/`loops.state=empty`；progress `status=ok`；search `status=ok`/count=1/source_fallback）；real-repo `/mnt/d` 跨挂载下 `governance-bootstrap` 返回有效 JSON 却 exit 2、`loops.state=invalid`（`rel109.release-0.102.2` / `rel109.release.f-0.102.2` / `rel109.release.sync-0.102.2` 的 review evidence UNKNOWN；触发来源为本地 `.governance/review-REL-109-R3.md` 第 7 行 `report:` 含 Windows 盘符绝对路径在 WSL 下不可读，属数据可移植性问题而非读面缺失；同树 Windows ready/exit 0）；macOS/其他宿主与“各适配器运行时内执行”未覆盖。clean fixture 证明读面在 WSL 可用，但 real-repo 跨挂载限制与覆盖缺口须由 Release Reviewer 确认口径并如实披露，不得隐去。
- **G6 漏读率（gate 级 not_measured；原生评分器已修复）**：原生 `score-transcript` 的 `NameError: name 'json' is not defined` 缺陷（`skills/software-project-governance/infra/baseline/read_chain_taskset.py:350` 缺 `import json`）已在工作树修复并新增回归测试 `test_tool_event_args_match_command_regex`（`skills/software-project-governance/infra/tests/test_baseline_probes.py`）；native `score-transcript` 复跑 **exit 0**，与辅助分一致：全 12 任务/52 项 `leak_rate=0.2885`、`key_step_leaks=6`、`fidelity_mismatches=0`、`blocking=true`；ABC 9 任务/40 项（0.104.0 计分三类读面）`leak_rate=0.075`、`key_step_leaks=3`、`fidelity_mismatches=0`、`blocking=true`（**不是 gate pass**）。未触发 A2-4/B2-3/C2-4 为仅接受 `AskUserQuestion` tool 事件的 key_step 项（QA 角色不能调用、只读任务无范围/验收变化，未伪造事件）；其余 37/37 可测项触发、5/5 证据保真一致；D1–D3 卡片读链 0/12 未执行（D6 卡片未在 0.104.0 交付，按设计 §7.5 不计入 0.104.0 计分并披露未测）；旧读链基线 `leak_rate=null`，无法比较“新不高于旧”。当前 transcript 为 QA 脚本化运行而非独立新代理会话，gate 级读数仍需隔离副本中的新协调者子代理重取。
- **G1 审计回源（record-only）**：有效日 `2026-12-31` 严格 `>` 边界下 Check 44 `new_rows=0`、`references=0`；直接扫描 149 文件/7,349 行，最大行日期 `2026-12-31`，新增行 0；边界日 19 行（17 review、2 decision）被严格边界排除；样本 <30，按 D0 定标 `not_evaluable_no_new_references` 只记录不断言；外置正文缺失/静默只给摘要因 D11a/D13 未交付不可测。
- **G2 跨会话恢复（scripted fresh-subprocess）**：14 单元 × 5 问 = 70/70（100%）匹配；brief 文本 312–530 B、JSON 自报 709–971 B ≤2,500 B；每单元 bootstrap/status exit 0；方法为全新子进程而非人工/独立新代理会话；D0 基线未测，无法比较“不低于基线”；**会话快照陈旧**（`.governance/session-snapshot.md` 2026-12-30 / 0.103.5 / 称 0.104.0 未开始、仅提及 3/14 单元、`snapshot_fresh=false`），仅依赖快照的新会话会得到陈旧信息。
- **非冻结工作树**：以上 QA 读数取自 `ffa84d14` + 未提交的 REL-117 发布面改动与 G6 评分器修复（`read_chain_taskset.py` + `test_baseline_probes.py`），不是冻结候选树；候选冻结后须在候选树重取 G1/G2/G3/G4/G6 与 E4，并复跑 G6 原生评分器与回归测试。
- **D11 顺延**：E5/E6 不在 0.104.0 验收；D11a 最迟随 0.105.0 交付；G7 不适用。
- **RISK-036**：official approval、marketplace approval、universal/full runtime support、external first-session pilot success 仍需各自独立证据，不随本版关闭。
- **发布面状态**：`docs/release/signoff-0.104.0.md` 已创建候选准备骨架（占位，不构成 G9 签核），G9 结论由 Release Reviewer 独立审查后填写；候选包、候选 CI、回退演练、交付回执、G9、正式门等占位见[发布核对清单](release-checklist-0.104.0.md)，不得把占位当作已取得。

## 六、回退摘要

- 回退目标为 0.103.5 正式件（GitHub v0.103.5 发行页，正式包 4,461,620 B / SHA-256 `51201e927d4bcda948d0067f05cfe5b4c6a55db85b98808a7360f0b646f23df6`；标签 `v0.103.5` 指向转换提交 T `55642bf28dce5562fd6187f0dbcf7e2f78c8fd91`，PR #65 合并提交 `2bf242239f90b2994c250a4d642a8099dcccf311`）。
- 0.104.0 无不可逆迁移、无新增权威账本格式；回退时先停止新工作并备份当前 `.governance/` 与用户文件，取得并核对 0.103.5 正式件，恢复升级前 `.governance` 快照，重新安装 0.103.5，复验入口/版本/项目根，重放相关读面并记录差异。
- 删除 `.index.sqlite*`（含 `-wal`/`-shm`）即回到源码读路径；`.index.lock`、`.index.pending-rebuild` 为派生锁/标记，可按回退计划保留核查或清理；`governance-bootstrap/4` 新增字段为只增不改，旧版 0.103.5 不识别但不影响旧字段；`governance-search`、`governance-progress`、`loop status --brief`、Check 44 在旧版不存在，旧版不会消费新索引与 WARN 检查结果；升级前快照是完整回退的依据。Windows 与 Ubuntu 演练步骤、快照与差异记录见[回退计划](rollback-plan-0.104.0.md)。

## 七、附：0.103.5 发布事实（回退基线）

- 0.103.5（REL-116）于 2026-12-29 正式发布：GitHub 发行页 [v0.103.5](https://github.com/peterwangze/software-project-governance/releases/tag/v0.103.5)，PR #65 合并提交 `2bf242239f90b2994c250a4d642a8099dcccf311`，标签 `v0.103.5` 指向转换提交 T `55642bf28dce5562fd6187f0dbcf7e2f78c8fd91`（树 `1df184e81e1c9577a7bca4bdb324e26cb2ace153`），正式包 4,461,620 B / SHA-256 `51201e927d4bcda948d0067f05cfe5b4c6a55db85b98808a7360f0b646f23df6`；候选 C3 提交 `15af71acc7e197d999ac9507e64296ae872b4ee6`。回执见 `.governance/materials/REL-116/publication/receipt.md`。
- 0.104.0 的架构与切片范围不变（`DEC-576`、`DEC-578`）；D11 顺延按 `DEC-699` 留证；本计划只补充发布面核对与已知限制，不改变既定范围。
