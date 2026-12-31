# 0.104.0 回退到 0.103.5

本回退计划以 0.104.0 候选树上的 Windows 与 Ubuntu 演练为准；候选包与演练回执路径、字节数、SHA-256、命令数与四阶段结论记入[发布核对清单](release-checklist-0.104.0.md)与[发布签核](signoff-0.104.0.md)（Windows `distribution/package-win.json` 38,720 B / `dff9823d…`、`rehearsal-win.json` 35,305 B / `b3ee1e1d…`；Ubuntu `package-ubuntu.json` 38,756 B / `cdc10015…`、`rehearsal-ubuntu.json` 35,046 B / `b8dc72c2…`；四阶段 0.103.5→0.104.0→0.103.5→0.104.0 PASS，Windows 54/39 命令、Ubuntu 54/39 命令，快照恢复且匹配基线，Ubuntu `permissions_preserved=true`（Windows 不适用））。若出现以下任一情况，立即停用受影响的候选包并保留原件、日志和摘要：`governance-search` 默认路径写入治理目录或返回错误/越权内容；`governance-progress` 或 `governance-bootstrap` 出现非预期写入、泄露绝对路径或破坏默认输出；索引损坏/并发/崩溃恢复导致数据丢失或误报 fresh；`loop status --brief` 破坏默认输出；Check 44 误报或漏报导致门禁异常；发布包摘要或项目根解析不符；升级/回退改变用户文件或历史账本；D12 CI 探针静默失效或断言假通过。

整体顺序：停止新工作 → 备份当前现场 → 取得并核对 0.103.5 正式件 → 恢复升级前账本快照 → 重新安装 0.103.5 → 复验入口、版本与项目根 → 重放回归/读面场景 → 记录差异。

## 回退开关与逐项边界

| 改动 | 回退开关／触发条件 | 数据与兼容性边界 |
| --- | --- | --- |
| D1 / FEAT-144 只读 SQLite 投影索引 | 无独立开关；触发条件：索引读路径写入治理目录、返回陈旧/损坏却报 fresh、并发/崩溃/重建失败导致数据不可用或误判、WAL 白名单断言失效。删除 `.index.sqlite*` 即回到源码读路径，或还原代码。 | 新增派生文件 `.governance/.index.sqlite`（及可能的 `-wal`/`-shm`）、`.governance/.index.lock`、`.governance/.index.pending-rebuild`；均非权威数据，可删除/保留核查；不改写四本账与归档；无权威数据迁移。 |
| D2 / FEAT-145 `governance-search` 与 Check 44 | 无独立开关；触发条件：默认只读路径写入治理目录、索引/源回退结果错误或越权、`--refresh` 破坏索引、Check 44 误报/漏报或 WARN 姿态错误阻断。还原 `governance_search.py`、`checks/citation_domain.py`、`citation_unit.py`、接线与测试。 | 默认只读；`--refresh` 只写派生索引；Check 44 WARN-only 不落盘为独立权威数据，结果只出现在检查输出；旧版 0.103.5 无该命令与 Check 44，不认识这些输出；不改写历史账本。 |
| D3 / FEAT-146 `governance-bootstrap/4` 与 `loop status --brief` | 无独立开关；触发条件：bootstrap 超过 8 KB/8,192 B、旧字段变化、默认 `loop status` 输出变化、`--brief` 超过 2,500 B 或泄漏绝对路径/热账本全文、治理目录缺失未显式提示。还原 `bootstrap_aggregate.py`、`bootstrap_compact_index.py`、`loop_status_brief.py`、`index_status_view.py` 与接线。 | 无持久数据；`/4` 只增 `governance`、`index`、`active_index`，旧字段不变；旧版 0.103.5 返回 `/3` 且不认识 `--brief`；回退后停止使用 `--brief`，旧版输出可正常消费。 |
| D4 / FEAT-147 `governance-progress` | 无独立开关；触发条件：任何写入、超 8,192 B/40 行/3 秒预算未披露、无索引不可用或索引状态映射错误、泄露绝对路径。还原 `governance_progress.py`、`index_status_view.py` 与 CLI 注册。 | 零 `.governance`/git 写入；只读源投影 + 只读索引状态；无持久数据；旧版 0.103.5 无该命令。 |
| D12 / FEAT-149 CI 能力探针与环境矩阵 | 无产品开关；触发条件：探针断言假通过、runner 镜像/版本漂移、自编译 SQLite 未真正预加载、Python 3.9/3.10 作业失效、Windows 新测试未发现。单提交回退 CI 配置与 `ci_probes/` 脚本/测试。 | 仅 CI 配置与 CI 用脚本；不影响已安装产品运行路径；无持久数据。 |
| D0 / FEAT-143 度量基线与评测集 | 无产品开关；触发条件：探针写产品读面/写面、冻结语料或留出集被改动/外发、基线材料路径脱敏失效。还原代码/材料；冻结语料与留出集不得随发布材料分发。 | 只读采集；不改产品读面/写面；冻结语料为 0.103.5 账本逐字副本，仅本地内部使用；无持久数据形状变化。 |
| D11 / FEAT-148 落盘瘦身 | 本版不包含（`DEC-699` 顺延至 0.105.0）；0.104.0 无 D11 写入变化、无 `artifacts/` 外置目录、无锁类回执收敛。 | 不适用；回退 0.104.0 不涉及 D11 数据；D11 的回退边界随 0.105.0 版本计划/回退计划制定。 |

**升级前账本快照**指升级前完整备份的 `.governance/` 热账本与证据账本（含 authority-ledger、evidence-log、decision-log、plan-tracker、flow-unit-runtime、session-snapshot、agent-locks、archive 索引及 loop 事件日志）。回退时整份恢复，不与新版本数据合并；新版本写入的记录另存副本，供核查，不改写历史。

## 一旦被新版本写过就不能直接用旧版本读的数据

| 数据 | 新版本写入 | 旧版本读到的结果 | 处置 |
| --- | --- | --- | --- |
| D1 派生索引 | `.governance/.index.sqlite`（及可能的 `-wal`/`-shm`）、`.index.lock`、`.index.pending-rebuild` | 0.103.5 不读这些文件，也不依赖索引；源码读路径照常工作 | 删除 `.index.sqlite*` 即回到源码读路径；锁/标记保留核查或清理；无需迁移 |
| D2 检索入口与 Check 44 | 仅派生索引写入（`--refresh`）；Check 44 结果只在检查输出中，不写权威账本 | 0.103.5 无 `governance-search`、无 Check 44；不消费新输出 | 无权威数据需要迁移；删除索引即可；历史账本未被改写 |
| D3 `governance-bootstrap/4` | 只读输出新增顶层 `governance`、`index`、`active_index`；不落盘 | 0.103.5 输出 `/3`，不识别新字段；旧字段与 `loops` 不变 | 无持久数据；回退后旧版输出正常；调用方应停止依赖新字段 |
| D3 `loop status --brief` | 只读输出，不落盘 | 0.103.5 不支持 `--brief` 参数 | 回退后不要调用 `--brief`；默认 `loop status` 输出不变 |
| D4 `governance-progress` | 只读输出，不落盘 | 0.103.5 无该命令 | 回退后停止使用；无数据迁移 |
| D12 CI 探针 | 仅 CI artifact/日志 | 产品运行路径无关 | 回退 CI 配置即可；无持久数据 |

D0、D1、D2、D3、D4、D12 不新增「一旦被新版本写过就不能直接用旧版本读」的权威数据：本版无不可逆迁移，无新增权威账本格式，无事件日志（D9 属 0.106.0），无 D11 外置正文/回执收敛（顺延 0.105.0）。历史账本、归档与审查回执保持只读。

## 整体回退到 0.103.5

1. 停止新工作与派发，保留当前 `.governance/`、工作树、日志与回执；记录当前版本、候选提交与所有未完成单元的状态。
2. 从 GitHub [v0.103.5 发行页](https://github.com/peterwangze/software-project-governance/releases/tag/v0.103.5)取得正式插件包 `peterwangze-software-project-governance-plugin-0.103.5.tgz`，核对发行页 SHA-256 为 `51201e927d4bcda948d0067f05cfe5b4c6a55db85b98808a7360f0b646f23df6`（0.103.5 正式包，4,461,620 B；标签 `v0.103.5` 指向转换提交 T `55642bf28dce5562fd6187f0dbcf7e2f78c8fd91`，PR #65 合并提交 `2bf242239f90b2994c250a4d642a8099dcccf311`；见[版本计划](version-plan-0.104.0.md)第七节与 `.governance/materials/REL-116/publication/receipt.md`）。备份消费项目、原安装配置、`.governance` 与用户文件，记录摘要；保留 0.104.0 新写入的派生索引/锁/标记副本（若有）。
3. 恢复升级前 `.governance` 快照；新版本写入的记录另存副本，不合并、不改写历史；删除或移出派生索引 `.index.sqlite*`（按需保留核查）；保留历史账本与归档原样。
4. 在独立 npm 配置与缓存下重新安装 0.103.5 正式件；从消费项目根运行 `governance-bootstrap --format json`、`check-archive-integrity` 与 `check-governance --fail-on-issues`，确认入口、版本、项目根与归档完整性。
5. 重放 0.103.5 的相关场景与回归：`governance-bootstrap` 旧字段/默认输出、`loop status` 默认输出（不使用 `--brief`）、检索相关旧入口（`loop materials` 等）、Check 44 不存在于旧版、提交钩子与目标锁、`test_goal_bridge.py` 与 `tests/dsh-*.test.mjs`；记录 0.104.0 与 0.103.5 的行为差异与未验证项。
6. 填写回退演练回执，绑定版本读数、命令退出码、差异与摘要。若快照无法恢复或出现摘要差异，停止回退并保留现场，交协调者与 Release Reviewer 处置。

## Windows 回退演练

1. 取得 0.103.5 正式包并核对 SHA-256 `51201e927d4bcda948d0067f05cfe5b4c6a55db85b98808a7360f0b646f23df6`；备份消费项目、原安装配置、`.governance` 与用户文件。用 PowerShell 读取记录时使用 `Get-Content -Encoding UTF8`，避免编码差异。
2. 在独立 npm 配置与缓存下，用 `npm install --prefix <隔离目录> --offline --ignore-scripts <本地包路径>` 依次安装 0.103.5 正式件、0.104.0 候选件、0.103.5 正式件，再重装候选件（每次使用独立目录）。
3. 每次从消费项目根运行已安装的 `skills/software-project-governance/infra/verify_workflow.py`，分别执行 `governance-bootstrap --format json`、`check-archive-integrity` 和 `check-governance --fail-on-issues`。预期：bootstrap JSON 有效、`resolve.resolved_root_ok == true`、版本字段与实际安装版本一致；`check-archive-integrity` 退出码 0；`check-governance` 退出码 0 或只出现升级前已登记的警告（逐条列出）。记录每个阶段的命令输出与文件摘要；0.104.0 候选实际读数：`distribution/package-win.json` 38,720 B / SHA-256 `dff9823d3a44214266dde48d8ed22a5e8464506fc7082ab9f1a4d22b6a5a355b`（54 命令，PASS）与 `rehearsal-win.json` 35,305 B / SHA-256 `b3ee1e1d838c3dfc33a15e920b32f8de2f7056f7a5d82e62439267348fe5846f`（39 命令，PASS）。
4. 在候选件上运行 `node --test tests/*.mjs`（记录 Node 版本）与 `test_goal_bridge.py`，记录通过数；核对 `governance-bootstrap/4` 新增字段与默认输出、`loop status --brief` 预算、`governance-progress` 零写入/无索引可用、`governance-search` 只读与回退、Check 44 WARN-only、索引在 Windows 上保持回滚日志模式（`wal_whitelisted=false`）。
5. 重放回归场景：`governance-bootstrap` 默认与 `--brief`、`loop status` 默认与 `--brief`、`governance-progress` JSON/文本、`governance-search` 标识/字面/改写/缺席查询与 `--refresh`、Check 44 引用用例、索引损坏/删除重建/并发读回退；记录 0.104.0 与 0.103.5 的行为差异，不改写历史。
6. 回到 0.103.5 后恢复升级前 `.governance` 快照；检查派生索引/锁/标记已删除或按计划保留，任务、证据、归档与用户文件摘要与升级前一致。若快照无法恢复或出现摘要差异，停止回退并保留现场。
7. 填写回退演练回执：命令、退出码、版本读数、差异与摘要记入候选的 `.governance/materials/REL-117/distribution/package-win.json` 与 `rehearsal-win.json`；已填入 `package-win.json` 38,720 B / SHA-256 `dff9823d3a44214266dde48d8ed22a5e8464506fc7082ab9f1a4d22b6a5a355b` 与 `rehearsal-win.json` 35,305 B / SHA-256 `b3ee1e1d838c3dfc33a15e920b32f8de2f7056f7a5d82e62439267348fe5846f`：四阶段 0.103.5→0.104.0→0.103.5→0.104.0 全部 PASS，命令数 54/39，rollback 快照恢复且匹配基线（package `after_restore_sha256=1dda350c43fecbc21f4d393bcd1fa08196ce0f0a60beb24a81a7a879f6ef248e`、rehearsal `c2dc584d325e6435185a6dda3ea23ff5c5bc8ba1e661a94d871ccb0c896508e9`），`install_matches_archive=true`，`permissions_preserved` 不适用（Windows）。

## Ubuntu（WSL）回退演练

1. 同 Windows 第 1 步取得并核对 0.103.5 正式包与备份；0.103.5 正式包 SHA-256 为 `51201e927d4bcda948d0067f05cfe5b4c6a55db85b98808a7360f0b646f23df6`。
2. 在独立 npm 配置与缓存下，用 `npm install --prefix "$ISOLATED" --offline --ignore-scripts "$PKG"` 依次安装 0.103.5 正式件、0.104.0 候选件、0.103.5 正式件，再重装候选件（每次使用独立目录）。
3. 每次从消费项目根运行 `python3 <隔离目录>/skills/software-project-governance/infra/verify_workflow.py governance-bootstrap --format json`、`check-archive-integrity` 和 `check-governance --fail-on-issues`。预期同 Windows 第 3 步；0.104.0 候选实际读数：`distribution/package-ubuntu.json` 38,756 B / SHA-256 `cdc10015ee6f8c3b7ab6780df81a1f5ab6369cfb60ae06c01c1293471bde414d`（54 命令，PASS，`permissions_preserved=true`）与 `rehearsal-ubuntu.json` 35,046 B / SHA-256 `b8dc72c2353777eed2c41fc1fd12f854490cf56f0fb4cef026dd1ee15b4ed869`（39 命令，PASS，四阶段 `permissions_preserved=true`）。
4. 在候选件上运行 `node --test tests/*.mjs` 并记录 Node 版本与通过数；Ubuntu 必须安装 Node，不能以「node: not installed in WSL」作为读数。记录目标锁/POSIX 路径读数、索引在系统 SQLite 3.45.1 下保持回滚日志模式（白名单仅 ≥3.51.3 的 Linux 自编译构建），以及 CI 自编译 no-FTS5/FTS5 作业的读数引用。
5. 重放场景，预期同 Windows 第 5 步；记录 0.104.0 与 0.103.5 的行为差异。
6. 回到 0.103.5 后恢复升级前快照，预期同 Windows 第 6 步。检查文件权限、行尾与可执行位没有被回退过程改变；如发现差异，记录并停止。若在 `/mnt/c`（9p drvfs）位置演练，按既有已知限制说明 `permissions_preserved` 区分力有限。
7. 填写回退演练回执；路径与 SHA-256 记入候选的 `.governance/materials/REL-117/distribution/package-ubuntu.json` 与 `rehearsal-ubuntu.json`：`package-ubuntu.json` 38,756 B / SHA-256 `cdc10015ee6f8c3b7ab6780df81a1f5ab6369cfb60ae06c01c1293471bde414d`（54 命令，PASS，`permissions_preserved=true`）与 `rehearsal-ubuntu.json` 35,046 B / SHA-256 `b8dc72c2353777eed2c41fc1fd12f854490cf56f0fb4cef026dd1ee15b4ed869`（39 命令，PASS，四阶段 `permissions_preserved=true`）；四阶段 0.103.5→0.104.0→0.103.5→0.104.0 全部 PASS，rollback 快照恢复且匹配基线（package `after_restore_sha256=c3e88353a496cf50ab061f0e7be3dd037f70d9bede5c84a2e4dfbe363f6719b9`、rehearsal `61d8c8daa2835405a510ab9c11bcf2b41c5977d62322bb483c32753fe8196546`），`install_matches_archive=true`。

## 发布后回退

若问题发生在发布后，先停止分发并告知受影响用户。按实际授权在 GitHub 发行页标明影响和回退入口，恢复已核验的 0.103.5 正式件（SHA-256 `51201e927d4bcda948d0067f05cfe5b4c6a55db85b98808a7360f0b646f23df6`）并重做第 3 步。保留原标签与附件供核查。撤回发布或变更真实安装前须确认相应授权。

## 快照与清理注意事项

- 升级前完整备份 `.governance/`（至少 plan-tracker、evidence-log、decision-log、risk-log、authority-ledger、flow-unit-runtime、session-snapshot、agent-locks、archive/index 与归档卷、loop-event-log）；记录备份文件数、字节数与 SHA-256。回退时整份恢复，不合并。
- 派生索引与锁文件不属于权威数据：`.index.sqlite`、`.index.sqlite-wal`、`.index.sqlite-shm`、`.index.lock`、`.index.pending-rebuild`；回退时删除或移出核查，不把它们写入快照作为权威记录。
- 0.104.0 不产生 `artifacts/` 外置正文目录（D11 顺延），不产生事件日志（D9 属 0.106.0），不改写历史 EVD/DEC/REVIEW 行；如升级前快照与当前账本摘要不同，停止回退并保留现场。
- 发布后清理按 FIX-728 执行并留清理记录；清理不删除发布证据、回执、账本与发行件；来源不明文件保留并列清单。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
