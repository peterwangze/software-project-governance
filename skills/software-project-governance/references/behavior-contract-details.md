# 关键行为契约执行细则（FIX-450）

本文件承接入口 SKILL 的按需细则，约束效力不变。入口保留触发器和安全边界；任一触发出现，Coordinator MUST 在执行对应动作前读取相应 C1–C11 / 执法 / 健康摘要节，不能把按需读取当作可选或豁免。原规则逐字承接如下；入口条目计数由十条校正为实际十一条，安全语义不变。FEAT-151 / D5 起，十一条条文的单一权威源是规则卡片「关键行为契约（十一条）」（`core/rules/`），入口「关键行为契约」段是它的生成投影；本文件只承接细则，没有附加细则的条款（C5、C6）只留指针。

## 关键行为契约完整规则

<a id="c1"></a>

### C1

1. **复审必达（M7.4 step 4.6，T1-T4）**：收到 Reviewer 审查结论后 MUST 立即判定并执行——结论含 NEEDS_CHANGE 且本轮是本审查段第 3 次或更少的 NEEDS_CHANGE（触发器 T1）→ spawn 同一 Reviewer 复审（round+1，prompt 注入前轮 review 报告路径为强制读取项；复审的工单不得预设裁决——不预设、暗示或要求审查结论或 `unresolved_blockers` 的取值），不得跳过、不得询问；本审查段（路径窗口）内退改计数达到上限+1（触发器 T2）→ 登记换路径（目标线 `goal-bridge --action path-switch --line-key <task>:<gate>`；任务级线 `evidence-append --type 换路径`，见行为协议 M7.4 第 4.6 步「换路径出口」），不再派普通复审，不发升级提问单；APPROVED 或带 `unresolved_blockers=0` 的 APPROVED_WITH_NOTES 为唯一通过终态（该字段为 0，或带注解但可证明为零——判定见 step 4.6 的 (C4)）；`BLOCKED` 且没有写明待用户裁决 → 同样登记换路径后继续。**delta 注入面（FEAT-091/FEAT-153）**：R2+（round≥2）复审注入面 = 修复 diff + 前轮报告路径 + 验收标准，省略 `--scope` 时 `review-record` 自动取 `delta`（round 0/1 取 `full`，显式 `--scope full` 覆盖），不默认全量重审；结构性变更时 Reviewer 可要求全量（M7.4 T1）。

<a id="c2"></a>

### C2

2. **完成必推荐与下一步导航（M7.4 step 6、M5.8）**：每次任务收口先用 `task-priority-analysis --evidence-task`（fail-closed）核实依赖并留机器快照。向用户呈现下一步只在静止点（本 session 的既有事务全部收尾或被阻断）：推进与演进两类候选，加本 session 继续或「换次会话继续」的建议；静止点只发简报与推荐卡并通知；需要新授权才问；用三要素推荐卡说明服务目标、解决问题、方案要点及依赖理由。已授权子项直接回父目标，原目标悉数完成时交付结果。

<a id="c3"></a>

### C3

3. **选项必带依据（interaction-boundary.md 任务排序行 + 反打断违规表）**：凡向用户呈现"接下来做什么"类选项，选项 MUST 可追溯到依赖分析输出（排序候选 + 每项依赖状态理由），禁止机械枚举未完成事项。

<a id="c4"></a>

### C4

4. **真实环境必防护（M7.7 R1/R4/R5，FIX-271/274）**：任何涉及用户真实环境（`$HOME` 下配置目录、`$DSH_HOME`、仓库外任意路径）的测试/验收/安装操作，执行前 MUST 满足三选一并留痕——(a) 隔离环境（环境变量重定向至临时目录）/(b) 完整备份 + 操作后一致性校验/(c) 用户逐项授权（ask_user_question）；三者皆缺 = 禁止执行，无豁免。真实环境每条命令 MUST 逐条上报（角色 agent 结构化返回，Coordinator 于收到当下机写 evidence 行；无上报或收到未机写均按违规处理；预授权 incidents log 追加例外）。验收措辞 MUST 用「隔离环境安装冒烟（环境变量重定向至临时目录）通过」——无限定语的「真实安装/真实环境」= 违规措辞。

<a id="c5"></a>

### C5

5. **推荐必标需求源**——条文见入口 SKILL「关键行为契约」段第 5 条（规则卡片的生成投影）；本条没有附加细则，改条文只改卡片。

<a id="c6"></a>

### C6

6. **发现即闭环**——条文见入口 SKILL「关键行为契约」段第 6 条（规则卡片的生成投影）；本条没有附加细则，改条文只改卡片。

<a id="c7"></a>

### C7

7. **并行优先派发（M7.8.1，FEAT-090）**：独立无依赖任务 MUST 单步批量 spawn；等待子代理期间 Start-Sleep/轮询 = 违规；等待期有就绪任务 MUST 继续派发。

<a id="c8"></a>

### C8

8. **健康检查事件化（M7.8.2，FEAT-090）**：全量深检仅三类触发——会话首检/推进类动作前/异常信号；逐轮例行全量 = 违规。

<a id="c9"></a>

### C9

9. **热路径单源（M7.8.3，FEAT-090，write-guard 同级）**：热数据唯一读取路径 governance-bootstrap --format json；直读 plan-tracker/execution-packets/evidence-log = 违规。

<a id="c10"></a>

### C10

10. **goal 预算与停滞是换路径的触发点（FEAT-097 / FIX-688，RPG §3.1/§3.8）**：harness goal 续跑经 `goal-bridge --action record` 记录用量与进展；预算（时间、token；默认线与用户自定上限同样）到线只提醒，不打断有被接受成果的工作；预算线按路径起点用量加配置额度计算；预算到线或连续若干工作轮没有可接受成果时触发路径复核——当前路径自开始/最近一次被接受成果以来有成果则提醒并继续（触发后成果到达可清待换路径继续原路径），没有成果或原地打转则立即换不同的思路和路径再试，不停下来等用户；换路径 MUST 经 `goal-bridge --action path-switch` 登记（新路径编号、换法类型、新思路一句话、含 `trigger_id` 的上一条路径停滞证据、已试路径清单；编号/思路对全部已试路径去重，换法类型在当前连续空路径段内去重），树尾部未结算先等宿主自动结算再登记，留痕并在进度摘要披露，旧路径在其后 `record` 被拒直到登记；连续若干条不同路径都没有被接受成果或本段换法类型用尽时目标停放（PARKED）并写交接（已试路径、证据、建议、恢复条件、可选 `needs_user_decision` 经 `handoff-note` 写入），PARKED 期间成果到达可清停放继续原路径，目标停放不是阻断——会话继续其他工作，进度摘要报告；用户正文给新信息或改目标（或协调者带新证据登记新路径）后经 `path-switch` 续跑；只有用户能裁决的事项才 AskUserQuestion，模型侧问题由工作流处理；`ruling --authorized-by DEC-<n>` 保留为用户主动停/改目标入口（决定须在台账里），BLOCKED 仍须用户授权；用量未知只披露，不停；`rounds`/`cost` 只作消耗披露（宿主原生 `max_rounds` 上限按隔离实跑确认；DSH 原生轮数到上限会停为已知限制）；checkpoint 工件携账本/义务/修订/规则版本/用量/进展水位/路径记录跨会话恢复（幂等；规则变更响亮披露）；映射表/阈值/换思路菜单为配置面数据（`thresholds --text`、`mapping --text`、`render_switch_menu_text` 与 path-switch/status 可 grep；调整不动状态机）；`GOVERNANCE_GOAL_BRIDGE=off` 回退既有 goal 行为（回退 0.103.3 的 PARKED 与 `tree_stop PENDING+RUNNING` 不兼容按设计披露）。DSH 暂停只暂停目标，不扣留会话；协调者在同一会话登记 `path-switch`；树尾部未结算先重试。

**交付目标完成前检查（FEAT-114）**：采用交付验收契约后，Coordinator 在将契约所绑定的宿主 goal 标为 `complete` 前，MUST 对同一未变更的候选制品运行 `verify_workflow.py goal-bridge --action check-completion --goal <goal_id>`。退出码 0 且 `state=PASS` 表示交付证据通过，保留既有预算和授权判断；退出码 2 时按 `issues` 补证或报告阻断，保持目标未完成。该命令只读，宿主原生 goal 状态由调用方更新。`GOVERNANCE_GOAL_BRIDGE=off` 控制预算桥，交付证据检查仍独立执行。契约和验收回执格式见 `skills/stage-release/SKILL.md` 的「采用交付验收契约」。

**按原始目标重排和恢复（FEAT-115）**

1. 在交付契约就绪后，用 `verify_workflow.py goal-bridge --action bind-intent --goal <id> --intent "<用户原话>"` 冻结用户目标与该契约的摘要。重复绑定相同输入不写盘。预算裁决保留原始目标与验收范围。若经用户明确更改目标或验收范围，用新的目标 ID 及对应契约重新绑定。
2. 在已有 `.governance/execution-packets.json` 中为明确服务该目标的工作包写入 `goal_link`。关联的准则 ID 来自交付契约，详见示例。`repair` 对应有有效证据的失败，`verify` 对应待验证或证据失效。估算是该动作需用的轮次，可省略。

   ```json
   {"goal_link":{"goal_id":"launch-preview","contract_sha256":"<绑定命令返回的契约摘要>","criteria":["menu-returns"],"action":"repair","estimated_rounds":2}}
   ```

3. 初次测得预算、验收证据或预算区间变化，以及跨会话恢复时，运行 `verify_workflow.py next-candidates --goal <id>`。命令从当前验收结论、任务表、工作包、代理锁和持久化 goal 状态重排，不写推荐快照。`--top-n` 在排序后截取。同一准则已被真实在途任务处理时，其他关联任务候选让位，独立缺口仍可并行。警戒时按剩余至收口边界的实测轮次排除未知估算和不可负担动作，其他预算维度以独立记录的当前状态判断，`unmeasured_dimensions` 明示缺项。既有优先级、需求来源和依赖约束仍适用。
4. 恢复时用结果中的 `original_intent`、`obligations` 和 `task_ref` 对照当前契约及预算。执行确实已开始时可在原有 `goal-bridge --action record --goal <id> --task <task_id>` 中携带实测累计预算和任务 ID。`mode=resume` 指已有工作可续办的建议，`in_flight` 指有锁的在途任务。`HOLD` 只披露预算停止状态并保存 checkpoint，不等待授权；默认线只披露并排期补审、不拦无关新工作；用户明示上限经命令行核验后按其决定处理。处于 `HOLD` 的结果不带该目标的候选（`recommended_top_n` 为空，`checkpoint_materialized` 与预算读数照常给出），恢复运行之后才出候选；下一步文本对收口中、已收口、停放三种状态写的是换路径登记恢复运行（带新的决定号或证据号，不等授权），对阻断写的是仅用户经裁决授权后可恢复。`CONTRACT_CHANGED` 和各待证状态禁止从通用推荐补选该目标的新工作。（HOLD 状态机本身由 K 链的目标桥核对）。所有实际派发仍须经既有预算、范围裁决和锁检查。`CHECK_COMPLETION` 表示交付证据返回 PASS，仍须核对恢复的义务和授权，再按 FEAT-114 执行完成前检查。

`next-candidates --goal` 是调用时执行的只读建议。该 CLI 不调度、不更新宿主目标、不授权续跑。未加 `--goal` 的普通推荐保留原行为。

<a id="c11"></a>

### C11

11. **六边界动作级执法（FEAT-095，DEC-330「检查必须影响执行权限」）**：Coordinator 在六边界动作（派发执行/派发审查/接受完成/合并/发布/goal 续跑）前 MUST 过执法判定——CLI 面 `verify_workflow.py enforcement-check --facts <边界动作 facts JSON>`（出口码 0=放行 / 2=硬阻断（含 fail-closed）/ 3=限流 / 4=提示重建），非 0 即 MUST 停下按 remedy 解除后重试，不得绕行；**上限核验失败（FIX-708 R9）**：上限核验失败本身不阻断——按默认线 100 披露并重新核验，输出带 `review_debt_limit_verification="unverified"` 与 `review_debt_limit_reason_code`、`review_debt_limit_reason`、`review_debt_limit_remedy`、`review_debt_limit_disclosures`；其他硬阻断（修订错配、未授权写入、身份重复、相关阻塞复审未闭合）及最终出口照常执行，下一次准入重新核验（不缓存失败）。完整分层语义与降级披露见下方「动作级执法（FEAT-095）」段。

<a id="enforcement"></a>

### 动作级执法（FEAT-095）——六边界分层阻断（protocol 级契约；CLI 面 `enforcement-check` 强制）

> DEC-330 arch 联合裁定「检查必须影响执行权限否则 advisory 无效」。本段是六边界执法的**协议级落地面**（Coordinator 侧 MUST 检查与阻断语义）；CLI 级落地面为 `infra/enforcement.py` + `verify_workflow.py enforcement-check`（出口码三态可区分），两面对齐由守护测试 `test_enforcement_skill_protocol_face_matches_cli_face` 机守。**降级披露（M-0 调研结论）**：六平台均无已接线宿主级拦截（[宿主能力调查](https://github.com/peterwangze/software-project-governance/blob/7b9fd3720376549c53b06d4fc362f5fb0c96e40b/docs/research/feat-095-harness-enforcement-capability-2026-10-10.md) §5-§7 U1-U7）——本执法面 = 协议级 + CLI 级，**不做宿主级拦截能力声明**；绕过面（不调用 CLI 直接动作）由本段 MUST 纪律补位，RPG §3.4 实证即此形态衰减来源。

**六边界 × 三层策略表**（策略表与执行器分离——新增边界改表 `enforcement.py STRATEGY` 不动执行器；`--print-strategy` 可 grep）：

| 边界 | 硬阻断（exit 2） | 限流升级（exit 3） | 提示重建（exit 4） |
|---|---|---|---|
| `dispatch-execute` 派发执行 | 四类零漏放（见下） | 默认线超阈只披露并排期补审；用户明示上限到线才限流 | 冷面过期提示 |
| `dispatch-review` 派发审查 | 四类零漏放（修订错配的复审派发同样被拒——白名单不豁免错配） | — | 冷面过期提示 |
| `accept-completion` 接受完成 | 四类零漏放 | —（无关任务不冻结——scoped 非全局） | 冷面过期提示 |
| `merge` 合并 commit/组装 | 四类零漏放（**WIP checkpoint 豁免一切：`wip_checkpoint=true` 始终放行——commit 前不设卡**） | — | 冷面过期提示 |
| `release` 发布 tag/push | 四类零漏放 | — | 冷面过期提示 |
| `goal-resume` goal 续跑 | 四类零漏放 | 默认线超阈只披露并排期补审；用户明示上限到线才限流（21 轮静默续跑的执法补位） | 冷面过期提示 |

**四类硬阻断（零漏放）**：`revision-mismatch` 修订错配（派发目标修订 ≠ 治理期望修订）/ `unauthorized-write` 未授权写入（actor 不在 write 目标授权面）/ `duplicate-identity` 重复身份（actor 身份已 active）/ `unresolved-blocking-review` 相关阻塞复审未闭合（该 task 有未闭合阻塞审查——仅 `fix`/`re-review`/`forensics` 白名单通道豁免本规则，豁免是策略表数据 `allowlist_exempt`；白名单**不**豁免其余三类）。

**审查债预算（默认披露线 + 用户上限限流层，reason_code=`review-debt-budget-exceeded`）**：`Σ min(severity,5) × min(age_days,30)`（未闭合义务按严重性×年龄）；默认线 100（表数据）只披露并排期补审，不拦无关新工作；用户明示上限经命令行的决定记录核验（热文件加归档卷、只认以该决定编号开头的记录行、恰有一条，且决策人格以「用户」开头）后，超上限 → 新工作准入边界（dispatch-execute / goal-resume）限流（exit 3），白名单通道不受冻。核验失败（记录缺失、重复、决策人不是以「用户」开头、正文不指向上限）本身不阻断：按默认线 100 披露并重新核验，输出带 `review_debt_limit_verification="unverified"` 与原因码、原因、出路、披露列表；其他硬阻断及最终出口照常执行。**冷面提示（第 3 层）**：gate/总览/TPA/风险 touch 时效超 7 天 → 非阻断提示重建（exit 4，动作仍放行）。

**执法语义铁边界**：①scoped 语义（DEC-357 口径，按 DEC-592 第 (2) 条修订默认线行为）：硬阻断与未闭合复审按任务/通道 scoped；审查债默认线只披露并排期补审，用户明示上限（经决定记录核验）到线才限流（仅 dispatch-execute/goal-resume 两 admission 面）；修复/复审/取证白名单通道与 WIP 豁免保留，提额裁决不再是解除路径；本版按 `DEC-592` 修订 `DEC-357` 的默认线口径；②commit 前不设卡（WIP checkpoint 始终放行）；③不改各 Check 判定语义（执法只消费检查输出 facts 投影）；④fail-closed（执法器自身异常/未知边界/非法开关值 → 保守阻断 exit 2 并披露，绝不静默放行）；⑤零漂移开关 `GOVERNANCE_ENFORCEMENT=off` → advisory 基线（一切放行、零记录、零副作用）；⑥每次判定留机器可读记录（`<record-dir>/enforcement-log.jsonl`，grep 锚点 `ENFORCEMENT-ACTION`，含 reason 与解除路径 remedy）。

**Coordinator MUST 用法**：六边界动作前组装 facts JSON（boundary/action/state——修订号、channel、actor、write_paths、未闭合审查、义务账、冷面时效），运行 `python <plugin_home>/infra/verify_workflow.py enforcement-check --facts <path>`；exit 2 → 按 remedy 解除（重对齐修订/走授权写者/释放身份/闭合复审）后重试，禁止 `--facts` 造假绕行；exit 3 → 先闭合义务（审查债限流不再提供「提额裁决」解除路径；有用户明示上限时按该上限判断）；exit 4 → 重建展示面后继续（动作本身放行）。用户给项目定了上限，并登记了决策人格以「用户」开头、正文含该阿拉伯数字上限的决定记录后，协调者在两个准入边界（dispatch-execute / goal-resume）的 facts 里同时带上 `state.review_debt_budget_user_limit` 与 `state.review_debt_budget_source`（填 `DEC-n`）；没有用户上限时不带这两个字段。上限只在上限可以生效的动作上核验并限流：该边界行带审查债限流、非白名单通道；WIP 豁免只对策略表的 `wip_carve_out_boundary`（merge）生效，带 `wip_checkpoint: true` 的准入动作仍适用用户上限。其余动作不读决定台账、按默认线 100 判定；决定输出的布尔字段 `limit_applicable` 标明本次动作是否适用上限，M5.7 的上限与审查债两行取最近一次 `limit_applicable` 为真且 `review_debt` 非 null 的决定输出。

<a id="bootstrap-health"></a>

### 每会话 bootstrap 健康摘要（REQ-145.1, A3）

本 SKILL 经 persona 加载。先按 §B1 一次取得聚合结果；按当前模式报告目标。有实际待决事项时进入首次交互。健康摘要（`check-governance --summary-only --scope quick`）**后置**到相关动作之前按需执行——深检结果不作为首次 ask 的前置条件；`health.state="deferred"` 期间状态行健康位显示「待检查」而非绿色通过。**深检后置 ≠ 深检可选**：用户选择推进类动作（发布/版本 bump/治理写回/恢复遗留任务的实际修改）时 MUST 先补跑健康摘要与对应深检再继续——**推进类深检固定 full 面（FEAT-084/DEC-303，安全语义不回退）**：用 `check-governance --summary-only`（缺省 scope=full，全量引擎全部段）或显式 `--scope full`，quick 通过 ≠ 完整治理通过（插件产品自检/ArchGuard/loop-claim 等排除面段不在 quick 面）。后置执行时按以下契约运行健康摘要：

- 运行 `python skills/software-project-governance/infra/verify_workflow.py check-governance --summary-only --scope quick`（DSH 支持 CLI；FEAT-084/DEC-303 形态 B——会话摘要默认 quick 面：FEAT-025 注册表 quick 面段执行 + 排除面段 NOT_RUN 披露，段数以注册表为准）。读取四态汇总行 `Governance: {N} issues (quick) | {p} passed / {f} failed / {nr} not-run / {c} cache-reused / {u} undetermined | run check-governance (full) for the {nr} not-run segments`——**quick N 与 full N 是两个口径，不得混读**（`(quick)` 标记与四态计数由 QR-4 机守卫强制；发布门基线/审查 census 一律按 full 口径解读）；NOT_RUN 段逐段携带注册表原因码，全部实质段未执行时 N 显示 `N=unknown` 而非 0；注册表守卫不可信时 fail-closed 自动回退 full 跑满（FIX-304 口径）。摘要**只读、只显示、不阻断**（fail-safe 到简报而非硬失败）；`--level` 详略档仅对 full 面生效，quick 输出不按 level 拆。legacy 回退（FEAT-040）：`GOVERNANCE_LEGACY_BEHAVIOR=1` 时会话摘要命令回退 `--summary-only`（无 scope，全量引擎）。按摘要驱动后续动作：
  - `Governance: [PASS]`／`0 issues (quick)`（N=0）→ 无动作，继续 bootstrap。
  - `Governance: {N} issues (quick)`（N>0，附首条 digest——FAIL 类优先，≤3 条）→ FAIL 级直达用户、WARN 记入会话上下文（M5.4b 纯通知；只读优先，不因摘要本身阻断）。
  - `Governance: unavailable` → `check-governance` 不可运行（verify_workflow.py 未定位）→ 继续 bootstrap 不阻断（fail-safe）。
  - `Governance: timed out` → 运行超时（>60s）→ 软超时取消该步，继续会话。
  - `Governance: N=unknown (quick)` / `Governance: N issues (parse degraded)` → quick 面无实质执行知识或摘要解析降级（输出格式漂移 fail-safe），不报错；需要确数时运行 full 面深检。
- **详略分档（full 面）**（`--level lightweight|standard|strict`，缺省 standard）：轻量=汇总+首个 FAIL；标准=汇总+首个 FAIL/WARN+最多 5 条明细（FAIL 优先，每条截断 130 字符）+「共 N issues，--level strict 查看全部」指引行（FIX-278 G1 top-N——消除 103 字符摘要触发 ~25KB 追查链的放大（audit-148 §2.1））；严格=汇总+全部 FAIL/WARN。三档**跑同一个** `--summary-only`，仅输出详略不同，**不按 profile 拆逻辑**。
- **bootstrap 聚合快路径（FEAT-033/034）**：复用 §B1 的 `resolve` 与热面；`health.state="deferred"` 期间显示「待检查」。深检以后置的健康摘要为准。


<a id="automation-levels"></a>

## 自动化能力分级声明（plugin-contract.md L114）

本工作流对「自动/看护」的承诺按 plugin-contract.md 三级划分；**禁止用笼统的「自动」一词同时指向 A 级与 C 级能力**（plugin-contract.md L114 禁令——README 和对外文档必须显式说明当前各项能力处于哪一级）：

- **A 级（Agent Protocol Automation）**：行为协议自动化——agent 按协议纪律自动执行。例如「Coordinator 接管用户交互：用户交互只在过 B3 三关后发生；已授权即可逆的推进直接做」（见上方「你负责」清单）= A 级。
- **B 级（CLI-Enforced Automation）**：CLI/脚本强制——`verify_workflow.py check-governance` 与 commit hooks 在命令/commit 时点强制（= B 级）。本文件「治理基础设施（自动使用）」与 `commands/governance.md`（FEAT-038 起为**路由层**：只含 Coordinator 身份/检测逻辑/决策树/六 Scenario 摘要与路由，执行规程按需 Read `commands/governance/` 下文件）「自动分类，不问用户」均属本级（事件驱动，非持续）。
- **governance-write-guard（FEAT-011 / FIX-297 / FEAT-017）= B 级检查器工件 + A 级协议触发（post-commit advisory 显示面）**：CLI 被调用即强制（结构违约 FAIL 退出码 1）；post-commit 面板接线已交付（FEAT-017——advisory 显示、非阻断，回滚=删 post-commit Step 4b 段），复跑时点仍由 `references/behavior-protocol.md` M1.2「直写后 MUST 复跑」协议纪律约束并保留为权威与回退路径；对外宣示不得写成 write-guard hook 时点强制或 C 级（B 级时点强制属 commit-msg/pre-commit 既有 hook 面）。
- **C 级（System Automation）**：后台系统自动触发、不依赖 agent 记忆——**未实现**（plugin-contract.md L102：MCP/headless runner 仅有协议样例，无可用实现）。0.76.0 通过 `check-governance --summary-only` 的会话 bootstrap 自动运行实现「会话级」自动触发（见上方「每会话 bootstrap 健康摘要」），但**不是** C 级后台 daemon。

**当前治理自动级别 = A 级 + B 级；C 级为 roadmap（未实现）**。各级别能力所处级别必须向用户显式说明（plugin-contract.md L114）；对外宣示不得把 C 级未实现说成已实现。
