# 0.104.0 功能开关

本版为治理记录演进一期（D0–D4、D12；D11 按 `DEC-699` 顺延至 0.105.0）。**本版不新增环境变量**；既有 `GOVERNANCE_LEGACY_BEHAVIOR`、`GOVERNANCE_GOAL_BRIDGE`、`GOVERNANCE_ENFORCEMENT`、`STRATEGY` 的取值与默认值沿用 0.103.5，本版未改其语义。除下表中的可选参数、只读命令、派生索引文件与 Check 44 姿态外，其余改动无开关；回退靠还原文件、删除派生索引或恢复升级前 `.governance` 快照。

| 改动 | 开关／注册表项／默认值 | 回退方式 |
| --- | --- | --- |
| D1 / FEAT-144 只读 SQLite 投影索引 | 无环境开关；新增派生文件 `.governance/.index.sqlite`（可能带 `-wal`/`-shm`）、`.governance/.index.lock`、`.governance/.index.pending-rebuild`；默认回滚日志模式；WAL 运行时白名单仅 `("linux", ">=3.51.3")`，Windows 不入白名单；独立 CLI `governance_index.py {build,refresh,status,query}`（默认只读；`build`/`refresh` 显式写）；`DEFAULT_LOCK_TIMEOUT_S=5.0` | 删除 `.index.sqlite*` 即回到源码读路径，没有独立「索引开关」；`.index.lock`/`.index.pending-rebuild` 为派生锁/标记，保留核查或清理；回退代码后旧版不读索引。完整回退见[回退计划](rollback-plan-0.104.0.md) |
| D2 / FEAT-145 `governance-search` 与 Check 44 | 无环境开关；`governance-search <query>` 默认只读调用 D1 `query_index`，`--refresh` 是唯一显式写索引入口；`--limit` 默认 5（强制 1–10）、`--format` 默认 json、`--governance-dir`/`--index`/`--budget-ms` 可选；索引缺失/陈旧/损坏/忙/待重建/能力或 WAL 不符时回退源码解析并在 `index.status` 披露；Check 44「引用原件」本版为 **WARN-only**（`POSTURE_SEVERITY="WARN"`、`CITATION_ISSUE_COUNT=0`、`release_gate_classes` C 类、`ADVISORY_SEGMENTS` 含 44、`CITATION_ORIGIN_EFFECTIVE_DATE="2026-12-31"`、`--quick` 跳过） | 还原 `governance_search.py`、`checks/citation_domain.py`、`citation_unit.py` 及接线；旧版 0.103.5 无该命令与 Check 44；`--refresh` 只写派生索引，删除 `.index.sqlite*` 即撤销；Check 44 WARN 期记录不落盘为独立权威数据，回退不改写历史账本 |
| D3 / FEAT-146 `governance-bootstrap/4` 与 `loop status --brief` | 无环境开关；`governance-bootstrap` 报告模式升为 `/4`，只增顶层 `governance`、`index`、`active_index`，旧字段名/类型/语义与 `loops` 不变；`--budget-ms`（默认 3000）/`--format`/`--profile` 沿用；`loop status --brief` 为可选参数（文本/紧凑 JSON ≤2,500 B），默认 `loop status` 输出逐字节不变；治理目录缺失显式 `governance_missing` | 还原 `bootstrap_aggregate.py`、`bootstrap_compact_index.py`、`loop_status_brief.py`、`index_status_view.py` 及接线；旧版 0.103.5 返回 `/3` 且不认识 `--brief`，回退后停止使用 `--brief` 并按 0.103.5 输出核对；无持久数据 |
| D4 / FEAT-147 `governance-progress` | 无环境开关；新增只读命令 `governance-progress [--unit <id>] [--format json\|text] [--budget-ms N]`；默认文本、`--format json` 为 `governance-progress/1`；JSON 原始 stdout ≤8,192 B（payload ≤8,190 B）、文本 ≤40 行、3 秒预算；索引只读状态报告（`mode=read_only_status`、`data_source=source_projection`、`index_used_for_data=false`）；零 `.governance`/git 写入、不建库/不刷新 | 还原 `governance_progress.py`、`index_status_view.py` 与 CLI 注册；旧版 0.103.5 无该命令；无持久数据；删除索引不影响该命令可用性（无索引仍可用并报 `missing`） |
| D12 / FEAT-149 CI 能力探针与环境矩阵 | 无产品开关；仅 CI 配置与 `infra/ci_probes/` 脚本：runner `ubuntu-24.04`/`windows-2025`、Python 3.9/3.10/3.11 矩阵、Ubuntu 自编译无 FTS5 与 SQLite 3.51.3 两套探针、Windows 新测试发现规则；常规双平台作业保持回滚日志模式 | 单提交回退 CI 配置、`ci_probes/`、`test_ci_probes.py`、`.gitattributes` 与相关测试；不影响已安装产品运行路径 |
| D0 / FEAT-143 度量基线与评测集 | 无产品开关；只读探针 `infra/baseline/*` 与本地材料（不进入发布包/CI artifact）；冻结语料与留出集仅本地内部使用 | 回退代码/材料为文件还原；不改产品读面/写面；冻结语料与留出集不得随发布材料分发 |
| D11 / FEAT-148 落盘瘦身 | 本版无（按 `DEC-699` 顺延至 0.105.0；E5/E6 不计入 0.104.0 验收；D11a 最迟随 0.105.0） | 不适用；0.104.0 不包含 D11 的正文外置/回执收敛写入变化 |

## 既有开关与登记项

- `GOVERNANCE_LEGACY_BEHAVIOR`：沿用 0.103.5 语义（`1` 只回退性能/编排行为，安全语义不回退；默认 modern；非法值披露）；本版未改。
- `GOVERNANCE_GOAL_BRIDGE`：沿用 0.103.5 取值语义（`off`／`disabled`／`0`／`false`／`no` 关闭目标桥，其余未设值开启）；本版未改其行为。
- `GOVERNANCE_ENFORCEMENT` 与 `STRATEGY` 中审查债相关登记项沿用 0.103.5 的取值与默认值；本版未改其语义。
- 本版新增的 `governance-search`、`governance-progress`、`loop status --brief`、`governance-bootstrap/4` 新字段、Check 44 均为只读/可选/只增/告警姿态，不新增环境变量，不改变既有命令默认输出；D1–D4 的新增用例已随各自 PR 接入 3.9、3.10 与 Windows 作业，D11 的用例随 D11 顺延到 0.105.0 接入。

## 已知边界

- Check 44 在 0.104.0 为 WARN-only：不增加 `issues_count`、不阻断发布；`--quick` 跳过；D2–D6 期间写下的不合规新行在 D6 翻 FAIL 时需补正/迁移或记录范围决定。D6 翻转不是单常量修改，须同步 `citation_domain` 三常量、`registry.ADVISORY_SEGMENTS`、`release_gate_classes` 的 44 分类与 health section 接线（见 `TOOLS.md` 与 `review-d2-r1.md`）。
- 索引 WAL 白名单仅 `("linux", ">=3.51.3")`；常规作业与 Windows 使用默认回滚日志模式；WAL 仅在 Ubuntu 自编译作业的临时探针库验证。索引损坏/能力不符/待重建时读面回退源码解析并报告状态，不静默假绿。
- `governance-bootstrap/4` 与 `loop status --brief` 的预算/截断行为见版本计划第三节与 D3 材料；G5 P95 4,821 ms 恰等于目标上限，高负载下可能越线。
- `governance-progress` 3 秒预算为阶段间协作式检查，单阶段慢盘/大文件解析不可中断；JSON 8,192 B 与文本 40 行为硬上限。
- `governance-search` 默认只读，`--refresh` 是唯一显式写；默认语料不含 `materials/`，审查回执是否入索引按 D1/D2 设计；n3 通用模板句不命中、paraphrase q9 单列披露；QA 已在合并主干 `ffa84d14` 上完成 E4 公开集与留出集独立评测（公开与留出集均达标，聚合读数见[版本计划](version-plan-0.104.0.md)第三节；私有留出集题面/目标不随发布材料分发）；QA 冷建 `build_seconds=1.4136` s ≤2.0 s（默认回滚日志模式，Python 3.14.3 / SQLite 3.50.4）。
- 本版不改写历史账本、不新增权威数据模型、无不可逆迁移；D11 顺延意味着证据正文外置/锁类回执收敛不在本版，E5/E6 与 G7 不在 0.104.0 验收。

验收边界见[版本计划](version-plan-0.104.0.md)。如需恢复旧版判定或删除派生索引，请按[回退计划](rollback-plan-0.104.0.md)操作。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
