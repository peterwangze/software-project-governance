# 0.103.5 回退到 0.103.4

本回退计划以 0.103.5 候选 C3 树上的 Windows 与 Ubuntu 演练为准；候选 C1（`a3fc43cd`）的演练记录（Windows `a16a5f94…`/`542f0d73…`、Ubuntu `fd6dfeeb…`/`69a6b9c8…`）与候选 C2 的演练/包/QA 记录只作历史，不用于候选 C3。候选 C3 冻结后按本计划在 Windows 与 Ubuntu 重取演练，实际回执路径、字节数、SHA-256、命令数与四阶段结论记入转换提交 T 的发布核对清单与签核（Windows `distribution-c3/package-win.json` 36,034 B / `553041d1…`、`rehearsal-win.json` 33,315 B / `d224f901…`；Ubuntu `package-ubuntu.json` 35,904 B / `71088d01…`、`rehearsal-ubuntu.json` 32,492 B / `b1c31b75…`；四阶段 PASS，Windows 50/35 命令、Ubuntu 50/35 命令，Ubuntu `permissions_preserved=true`）。若出现以下任一情况，立即停用受影响的候选包并保留原件、日志和摘要：DSH 目标在宿主重启后错误自动恢复或损坏恢复标记；策略超时或目标锁清理导致锁竞争、并发写入或残留锁异常；审查证据锚点丢失或门禁误判；`question-batch` 拒绝合法回执或放行非法依据；`change-triage` 撤回破坏历史证据或重复受理；目标锁接管导致并发的存活持锁被抢占；发布包摘要或项目根解析不符；数据被意外改变；归档越出用户逐批授权范围。

整体顺序：停止新工作 → 备份当前现场 → 取得并核对 0.103.4 正式件 → 恢复升级前账本快照 → 重新安装 0.103.4 → 复验入口、版本与项目根 → 重放回归/回放场景 → 记录差异。

## 回退开关与逐项边界

| 改动 | 回退开关／触发条件 | 数据与兼容性边界 |
| --- | --- | --- |
| FIX-733 | 无独立开关；可先设 `GOVERNANCE_GOAL_BRIDGE=off` 临时止血。触发条件：策略子进程超时/锁等待使准入或换路径登记持续失败、并发锁异常、清理了非自持目标锁。完整回退还原适配器与 Python 目标锁等待代码。 | 策略子进程超时由 20 秒回到 4 秒、Python 目标锁等待回到默认；旧版不清理被杀策略子进程自持的锁，适配器超时前被杀可能再次留下残留锁。不新增持久数据形状；既有目标锁文件按 0.103.4 的过期规则处理，必要时恢复升级前快照。 |
| FIX-734 | 无独立开关；触发条件：宿主重启后错误自动恢复、标记缺失/损坏导致误报或漏报、标记写入破坏目标状态。回退适配器代码。 | 新增私有恢复标记 `.governance/goal-bridge/<goal>.adapter-recovery.json`（schema 1，最大 16 KiB，原子写，0600）；0.103.4 不认识该文件，不会自动恢复，也不会因该文件改变桥工件（桥工件仍是唯一治理真相）。回退后按 0.103.4 的人工恢复流程（先在宿主 `/goal resume`，必要时 `path-switch`）；孤立标记保留核查或按升级前快照恢复，不迁移。**不可将其继续当作 0.103.5 自动恢复能力使用**。 |
| FIX-735、FIX-739、FIX-740 | 无开关；触发条件：补核结论与当前代码/文档不符、性能阈值口径回归、补核报告遗漏 P12 范围。回退文档、测试导入与 `core/perf-tolerance.json`/`perf_protocol.py` 的阈值口径。 | 只涉及文档、测试与性能阈值数据；无持久治理数据形状变化，回退为文件还原。 |
| FIX-736 | 无开关；触发条件：文档中的沙箱调用形态与真实宿主不符或导致误以为 `read-only` 可写。回退 `adapters/dsh/README.md`。 | 纯文档，无数据迁移；不改变代码行为。 |
| FIX-737 | 无开关；归档按 `DEC-557` 逐批授权，不可回退撤销。触发条件：`check-archive-integrity` 失败、28s ERROR/历史 WARN 未收敛或索引与证据不一致。回退代码并恢复升级前账本快照；已归档批次保留为历史，不删除、不改写。 | 治理数据归档/瘦身改变 `.governance` 账本布局；本版发布单元的归档完整性证据行与逐批授权回执是发布条件。完整回退恢复升级前的完整账本快照（含归档索引）；新写入件另存副本。**归档不可逆，不直接回退**。 |
| FIX-738、FIX-705、FIX-699 | 无开关；触发条件：持续集成 Node 作业或检查 10 门误报/漏报、Windows 清理竞态回归。回退 CI 配置、测试、`SKILL.md` 措辞与 m0 清单钉。 | 无持久数据变化；只还原 CI、测试与文档，回退为纯文件还原。 |
| FIX-741、FIX-720、FIX-742 | 无开关；触发条件：检查 30 V7 误报或漏报、`path_window` 锚点导致旧事件不可读、展示行篡改未披露或误判门禁、状态入口性能回归。回退检查、阈值记录代码、`review_record` 锚点代码与 FIX-742 的共享账本/投影索引代码。 | 新 `review_recorded` 事件带可选 `path_window` 载荷；旧事件无该键照常读取。回退到 0.103.4 后新版写入的锚点键不再被该版消费，`- path_window:` 展示行回到 DEC-656 的非权威展示口径；门禁与状态判断仍以账本为准。需要重新冻结证据时恢复升级前账本快照，不改写旧事件。 |
| FIX-714 | 无开关；触发条件：合法选项标签被误拒或未提供的标签被放行、重复任务编号仍被受理。回退选项校验代码。 | 只改读取/登记校验，不新增持久字段；既有记录可读，无数据迁移。 |
| FIX-721 | 无开关；触发条件：撤回误删历史证据、重复任务编号拦截错误、撤回后循环单元/事件日志损坏。回退撤回归档/代码。 | 新增 `--withdraw`、追加式撤回事件 `.governance/change-triage/<任务>.withdrawals.jsonl` 与 `.governance/materials/withdrawn-triage/` 归档目录；0.103.4 不认识撤回事件与归档目录，已撤回的受理记录需以升级前 `.governance` 快照恢复；撤回只追加、不改写历史证据，**不可直接交给旧版继续受理**。 |
| FIX-701、FIX-702 | 无开关；触发条件：合法同义改写被误拒、内部术语被放行、`guarantee=self_only` 被表述为机器实质判断、逐问依据被绕过或旧回执不可读。回退词形归一化与回执依据代码。 | `question-batch` 输出新增 `guarantee`/`guarantee_note`；新格式复核回执持久化 `review.bases`。旧格式回执（无 `bases`）与旧提问单仍可读、不追溯改写；0.103.4 不要求逐问依据，也不识别新字段的校验语义；需要保留已写回执时恢复升级前快照。 |
| FIX-718、FIX-726 | 无开关；触发条件：存活 PID 被误判死亡、已死 PID 锁未接管、任务编号校验误拒或漏拒。回退锁接管与任务编号校验代码。 | 复用既有目标锁文件格式，不新增字段/文件；回退后回到只按 600 秒修改时间判过期、不按 PID 接管，残留锁需人工清理或等过期；`FIX-726` 严格任务编号读法回到旧行为。 |
| FIX-723、FIX-700、FIX-711、FIX-706、FIX-719 | 无开关；触发条件：目标工件声明式门禁误拒/漏放、有界整数诊断异常、启动导入预算按解释器校准失真、只留记录门格写入与核对不一致。回退对应代码/基线文件。 | 不新增持久数据；只改读取、诊断与门格规则，既有证据行不改写；无数据迁移。 |
| FIX-695、FIX-697、FIX-724、FIX-727、FIX-696 | 无开关；触发条件：测试环境隔离失效、跨平台夹具误报、Git 环境变量导出回归。回退测试辅助、夹具与 `.gitattributes`。 | 只改测试与夹具，无产品代码和持久数据变化。 |
| FIX-710、FIX-698、FIX-722 | 无开关；触发条件：关联工作树治理根误判、干净 cherry-pick 被错误要求新审查或冲突 cherry-pick 被放行、背书豁免误放真实背书或误拦合法引用。回退钩子与核对模块。 | 已安装钩子按字节自升级，回退时按字节回旧版；既有证据行与审查记录读法不变；无持久数据变化。 |
| FIX-725、FIX-728 | 无开关；触发条件：工具目录措辞与详情冲突、发布收尾清理要求缺失。回退文档与技能文本。 | 纯文档/技能条文，无数据迁移。 |
| DOC-032、DOC-033、MAINT-034 | 无开关；触发条件：版本计划/原则投影与决定记录不一致、账本收尾状态回退。按文档与账本记录核对；不撤销已完成的前置账本对齐。 | 无产品数据模型变化；账本对齐已写入的状态按升级前快照处理。 |

**升级前账本快照**指升级前完整备份的 `.governance/` 热账本与证据账本（含 authority-ledger、evidence-log、decision-log、归档索引及 loop 事件日志）。回退时整份恢复，不与新版本数据合并；新版本写入的记录另存副本，供核查，不改写历史。

## 一旦被新版本写过就不能直接用旧版本读的数据

| 数据 | 新版本写入 | 旧版本读到的结果 | 处置 |
| --- | --- | --- | --- |
| FIX-734 恢复标记 | `.governance/goal-bridge/<goal>.adapter-recovery.json` | 0.103.4 不认识该文件，不自动恢复；按 0.103.4 人工恢复流程处理；标记本身不影响桥工件 | 保留核查或按升级前快照恢复；降级前确认没有期待自动恢复的暂停目标。 |
| FIX-721 撤回记录 | `.withdrawals.jsonl`、`withdrawn-triage/` 归档材料、撤回后的运行时状态 | 0.103.4 不认识撤回事件；已撤回的受理记录仍保留归档，不自动理解撤回 | 恢复升级前 `.governance` 快照；保留归档材料与原记录供核查，避免旧版重复受理。 |
| FIX-702 复核依据 | 提问事项 `review.bases`（逐问 `decision`/`internal_terms`）及新格式回执 | 0.103.4 读取旧格式回执照常可读，但不要求、也不校验新格式依据 | 旧格式回执可继续读；新格式回执保留原件，需要旧版判定时恢复升级前快照。 |
| FIX-720 账本锚点 | `review_recorded` 事件载荷中的可选 `path_window` 对象 | 0.103.4 不消费该锚点；`- path_window:` 展示行回到 DEC-656 非权威展示口径 | 一般无需迁移；需要重新核验审查证据时恢复升级前账本快照，不改写旧事件。 |
| FIX-737 归档批次 | 已归档的账本/证据/决定卷与更新后的归档索引 | 旧版读取新的归档布局与索引；未按旧版预期归档的行不在热文件里 | 归档不可逆；完整回退恢复升级前完整快照，已归档批次不得手工删除或改写。 |

FIX-733、FIX-735、FIX-738、FIX-741、FIX-742、FIX-714、FIX-718、FIX-723、FIX-700、FIX-706、FIX-695、FIX-696、FIX-710、FIX-698、FIX-725、FIX-728 不新增「一旦被新版本写过就不能直接用旧版本读」的数据：锁文件沿用既有格式，恢复标记以外无新盘上状态，测试与文档改动无持久数据；FIX-710/698/722 的钩子按字节回退即可。

## 整体回退到 0.103.4

1. 停止新工作与派发，保留当前 `.governance/`、工作树、日志与回执；记录当前版本、候选提交与所有未完成单元的状态。
2. 从 GitHub v0.103.4 发行页取得正式插件包，核对发行页 SHA-256 为 `34d325318e43762a75a54bc889832b25f3f3fa3b432778b477747db92e5b58fc`（0.103.4 正式包，4,364,213 B；见[版本计划](version-plan-0.103.5.md)第八节）。备份消费项目、原安装配置、`.governance` 与用户文件，记录摘要；保留 0.103.5 新写入的恢复标记、撤回记录、归档材料与账本副本。
3. 恢复升级前 `.governance` 快照；新版本写入的记录另存副本，不合并、不改写历史；若发布前已按授权归档，按保留的升级前快照整份恢复归档索引与账本（已归档批次原件保留，不删除）。
4. 在独立 npm 配置与缓存下重新安装 0.103.4 正式件；从消费项目根运行 `governance-bootstrap --format json`、`check-archive-integrity` 与 `check-governance --fail-on-issues`，确认入口、版本、项目根与归档完整性。
5. 重放 0.103.4 的相关场景与回归：提问通道与 `question-batch` 旧回执、审查到限换路径与目标桥、提交钩子与 cherry-pick、目标锁与目标工件状态、`test_goal_bridge.py` 与 `tests/dsh-*.test.mjs`；记录 0.103.5 与 0.103.4 的行为差异与未验证项。
6. 填写回退演练回执，绑定版本读数、命令退出码、差异与摘要。若快照无法恢复或出现摘要差异，停止回退并保留现场，交协调者与 Release Reviewer 处置。

## Windows 回退演练

1. 取得 0.103.4 正式包并核对 SHA-256 `34d325318e43762a75a54bc889832b25f3f3fa3b432778b477747db92e5b58fc`；备份消费项目、原安装配置、`.governance` 与用户文件。用 PowerShell 读取记录时使用 `Get-Content -Encoding UTF8`，避免编码差异。
2. 在独立 npm 配置与缓存下，用 `npm install --prefix <隔离目录> --offline --ignore-scripts <本地包路径>` 依次安装 0.103.4 正式件、0.103.5 候选件、0.103.4 正式件，再重装候选件（每次使用独立目录）。
3. 每次从消费项目根运行已安装的 `skills/software-project-governance/infra/verify_workflow.py`，分别执行 `governance-bootstrap --format json`、`check-archive-integrity` 和 `check-governance --fail-on-issues`。预期：bootstrap JSON 有效、`resolve.resolved_root_ok == true`、版本字段与实际安装版本一致；`check-archive-integrity` 退出码 0；`check-governance` 退出码 0 或只出现升级前已登记的警告（逐条列出）。记录每个阶段的命令输出与文件摘要；候选 C3 实际读数：`distribution-c3/package-win.json` 36,034 B / SHA-256 `553041d1350309b9b5e213ffb51219643f12dc1c3fac8167fffe26ef2412569f`（50 命令，PASS）与 `rehearsal-win.json` 33,315 B / SHA-256 `d224f9014beaef83c25dab40554d01b1179dce26862c38c80e1d083c469a3aef`（35 命令，PASS）。
4. 在候选件上运行 `node --test tests/*.mjs`（记录 Node 版本，本版 Windows 作业使用 Node 24.13.1）与 `test_goal_bridge.py`，记录通过数；核对 FIX-733 目标锁超时/清理、FIX-734 恢复标记在同会话重启后的自动恢复与损坏标记披露、FIX-736 文档调用形态。
5. 重放回归场景：审查到限换路径与目标桥（含 `GOVERNANCE_GOAL_BRIDGE=off` 对照）、提问单与复核回执（含旧格式回执）、提交钩子与干净/冲突 cherry-pick、目标工件 schema 与 Check 30 V7 边界；记录 0.103.5 与 0.103.4 的行为差异，不改写历史。
6. 回到 0.103.4 后恢复升级前 `.governance` 快照；检查恢复标记、撤回记录与归档材料已按计划保留或移出，任务、证据、归档与用户文件摘要与升级前一致。若快照无法恢复或出现摘要差异，停止回退并保留现场。
7. 填写回退演练回执：命令、退出码、版本读数、差异与摘要记入候选 C3 的 `.governance/materials/REL-116/distribution-c3/package-win.json` 与 `rehearsal-win.json`（路径与 SHA-256 见本节开头，T 定稿时填入）。

## Ubuntu（WSL）回退演练

1. 同 Windows 第 1 步取得并核对 0.103.4 正式包与备份；0.103.4 正式包 SHA-256 为 `34d325318e43762a75a54bc889832b25f3f3fa3b432778b477747db92e5b58fc`。
2. 在独立 npm 配置与缓存下，用 `npm install --prefix "$ISOLATED" --offline --ignore-scripts "$PKG"` 依次安装 0.103.4 正式件、0.103.5 候选件、0.103.4 正式件，再重装候选件（每次使用独立目录）。
3. 每次从消费项目根运行 `python3 <隔离目录>/skills/software-project-governance/infra/verify_workflow.py governance-bootstrap --format json`、`check-archive-integrity` 和 `check-governance --fail-on-issues`。预期同 Windows 第 3 步；候选 C3 实际读数：`distribution-c3/package-ubuntu.json` 35,904 B / SHA-256 `71088d016b652d9071e487ed6e236247066f50cb70741b466ff7c46ff2f1f775`（50 命令，PASS，`permissions_preserved=true`）与 `rehearsal-ubuntu.json` 32,492 B / SHA-256 `b1c31b75d3e3ef4276785bfdd3579d2041e64bfeb95f2fec88cb657cbb7157d3`（35 命令，PASS）。
4. 在候选件上运行 `node --test tests/*.mjs` 并记录 Node 版本与通过数；Ubuntu 必须安装 Node，不能以「node: not installed in WSL」作为读数。记录目标锁 `PID` 探测（`/proc`）与 `GOAL_RECOVERY_MARKER_*` 相关读数。
5. 重放场景，预期同 Windows 第 5 步；记录 0.103.5 与 0.103.4 的行为差异。
6. 回到 0.103.4 后恢复升级前快照，预期同 Windows 第 6 步。检查文件权限、行尾与可执行位没有被回退过程改变；如发现差异，记录并停止。若在 `/mnt/c`（9p drvfs）位置演练，按 0.103.4 已知限制说明 `permissions_preserved` 区分力有限。
7. 填写回退演练回执；路径与 SHA-256 记入候选 C3 的 `.governance/materials/REL-116/distribution-c3/package-ubuntu.json` 与 `rehearsal-ubuntu.json`（见本节开头，T 定稿时填入）。

若问题发生在发布后，先停止分发并告知受影响用户。按实际授权在 GitHub 发行页标明影响和回退入口，恢复已核验的 0.103.4 正式件并重做第 3 步。保留原标签与附件供核查。撤回发布或变更真实安装前须确认相应授权。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
