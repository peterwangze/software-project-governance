# 过程记录的存储、检索与按需加载

本文是 DOC-030 的调研笔记（2026-12-14），回答两个问题：证据、决定、任务、回执这类过程记录应当怎样存储与检索；会话入口与治理读面（读取治理状态的入口及其返回内容）怎样按需加载，而不丢掉可审计的原件。它合并了两份调研（过程记录的存储与检索技术；上下文管理、渐进式披露与过程记录实践），分别列 36 与 39 个来源，范围从 Claude Code、Codex、OpenHands、Temporal、DBOS、beads、Zep、Mem0 等系统，到 Agent Skills 与 MCP 规范、Anthropic 与 OpenAI 的工程文章，以及 DO-178C、IEC 62304 等标准与记录管理文档；本仓样本是冻结的热账（平时仍在频繁追加的账本文件，此处用它的冻结快照）、归档与常驻加载的核心文件。[AUDIT-165](process-records-storage-retrieval-2026-11-19.md) 是两份调研的上游，未发现与之相悖的陈述。

方法：打开原件取原句并逐条标注核实程度，再在本仓账本的隔离副本上做试用，不改动真实账本；带数字的读数经抽查与复核后更正，本文一律用更正后的值。本文只陈述事实与取舍，不替用户与架构设计者选型，相关裁决均未作出。

## 问题、结论与依据

| 问题 | 结论 | 依据 | 来源 |
| --- | --- | --- | --- |
| 成熟系统怎样持久化过程记录 | 所调查的成熟系统分三层：权威是追加式明细（JSONL、逐事件文件、事件历史、系统表），索引与状态是可重建的投影，会话入口是有硬预算的小索引。本项目已有追加日志与 Markdown 权威账本，形状上接近第一层，缺的是可重建的投影与有预算的入口〔推断〕。 | OpenHands 每个事件一个文件、基础状态整体覆盖，进程崩溃后可恢复；Temporal 的状态由事件历史重建；DBOS 有状态表、输出表与事件历史表。Codex 的状态库损坏会卡启动，「可由 JSONL 回填」出自用户报告，无维护者确认，属二手。 | [2]、[3]、[4]、[5] |
| 控制的是一次加载多少，还是总共存多少 | 所调查的多数系统里，控制的是「一次加载多少」，不是「总共存多少」，历史按标识仍可回溯；同批另有反例。现状缺的不是更小的账本，而是可重建的投影与有预算的入口〔推断〕；归档压缩是在缩存储，会移动原件、增加一次指针跳转〔推断〕。 | Claude Code 启动只加载 `MEMORY.md` 前 200 行或 25KB（以先到者为准），主题文件按需读；Agent Skills 的元数据约 100 token 常驻，正文激活时才加载（建议 <5000 token、<500 行），引用链只保持一层；OpenAI 用约 100 行的 `AGENTS.md` 当地图。反例是 Cursor 的本地库无界增长到约 30GB（出自论坛帖，属二手），以及 Letta 的归档库。 | [1]、[6]、[7]、[22]、[24] |
| 按标识、字面与语义检索各能做到什么 | 按标识定位已证明有效，是主干；字面检索作混合检索的一路，短词保留字面回退；向量与语义排序只作候选生成与人工回查的入口，不作审计回源依据。公开基准测的是聊天记忆，不是审计记录。 | 归档指针答对编号题 5/5，SQLite 已开连接 0.069 毫秒；六道中文改写题里 BM25、BGE 与融合排名的首位命中都是 0/6，两道无答案题仍有候选；trigram 对少于 3 个字符的词不匹配，前 20 检索失败率：基线为 5.7%，加上下文嵌入为 3.7%，再加 BM25 为 2.9%，再加重排为 1.9%。本机试用中标识与字面题 8/8 命中：标识精确查 2.2 毫秒内，全文字面查询 3–12 毫秒，无全文索引时的字面回退 46–70 毫秒；既有九题里的改写题 q9 在全部七种方法下 0 命中。新增中文改写 6 题里只有「二元影子列 + OR + bm25」有效（首位 4/6、前五 5/6，冷建 1.49 秒），现行定向查询入口 `loop materials` 对 15 题 0 命中。 | [10]、[11]、[12]；本机试用（检索） |
| 一致性与可审计性靠什么保证 | 通行做法是事件日志加派生读模型；更正是指向目标的新记录，不是对旧记录的改写；审计类知识图谱已采用双时态，边只失效不删除。对本项目，一条记录至少要有生效日期、登记时间、被取代时间三个时间量，更正与补记各算一次登记〔推断〕。 | Zep 同时记事实何时为真（t_valid / t_invalid）与系统何时登记或作废（t_created / t_expired），出现矛盾时使受影响的边失效；Graphiti 每条派生事实回到 episodes，旧事实失效而非删除；Mem0 的提取只追加、不覆盖。仓内 FIX-665 的证据更正入口已定「原件不改写、只追加，更正行不参与 latest-wins 取代」（FIX-665 已有的做法，不属于本文待裁决项），AUDIT-165 用原件字节 SHA-256 作来源指纹。 | [14]、[15]、[16]；仓内（路线图中的 FIX-665 条目） |
| 记录粒度、保留与处置 | 过程记录按风险定粒度，只追加、被取代而不改写；处置须有授权。本项目缺的是按风险分级决定记录粒度与保留期〔推断〕。 | DO-178C 按失效后果分级，需满足的目标数为 A 71、B 69、C 62、D 26、E 0；IEC 62304 按伤害风险分 A、B、C 三类，C 类最严（可能致死亡或严重伤害），「软件详细设计」仅 C 类要求；两条均出自维基百科，属二手。决定记录（ADR）写一到两页，决定被推翻时保留旧的并标为 superseded。美国国家档案馆把记录生命周期分为建立、维护使用、处置三段，销毁须经批准的处置授权。 | [37]、[38]、[39]、[40] |
| 长任务与跨会话的上下文怎样管理 | 预加载与即时检索是显式取舍，推荐混合策略；长任务靠结构化外部状态续跑；子代理用独立上下文，只回传摘要。 | MCP 建议工具定义占上下文窗口 1%–5% 时改为渐进发现，并给出 catalog、inspect、execute 三层；该模式仍处探索期，工作组明确不过早定唯一规范。Anthropic 内部让代理写特性清单、只改其中的状态字段，把进度写进提交说明与进度文件；子代理消耗数万 token、回传 1,000–2,000 token 摘要，多代理系统用量约为对话的 15 倍。输入越长表现越不稳定，单个干扰项即拉低表现，相关信息在中间时显著变差。 | [26]、[27]、[28]、[29]、[30]、[32]、[33] |
| 压缩与清理为什么常常无效 | 整体重写式摘要会丢细节，越写越短；无关内容随之加载有实测代价。清理本身有缓存代价，常驻面保持稳定前缀、按需内容追加在后，比频繁重排更省钱〔推断〕。 | ACE 把这两类失败命名为 context collapse 与 brevity bias，改用结构化增量更新，结果为代理任务 +10.6%、金融任务 +8.6%。工具定义的中途增删会使提示缓存失效，损失可能超过删掉的内容；缓存写为基准价的 1.25 倍（5 分钟）或 2 倍（1 小时），缓存读为 0.1 倍，命中要求前缀完全相同。上下文编辑默认在 100,000 输入 token 触发，只清最旧的工具结果。 | [28]、[31]、[35]、[36] |
| 本仓现状读数说明了什么 | 归档确实缩小了证据账本，但不到一天就会再次越线；按大小阈值压缩没有解决无关内容进入上下文，读面裁剪与存储归档要分开度量〔推断〕。常驻注入面已有预算门禁，缺口在运行态读面；主技能正文一次全量加载是当前最大的一笔固定支出〔推断〕。 | 真实归档迁出 205 行（任务 4、证据 190、决策 11），证据账本 973,624 → 636,388 字节，距 error 阈值 650,000 字节只剩 13,612 字节；体积超限检查是提示级（返回 0、不计入问题数、不挡发布），阈值 warn 400,000 / error 650,000 字节，按近 30 天约 30,639 B/天与近 7 天约 56,794 B/天的增速，约 0.24–0.44 天再次越线。新会话到首次实质工作约 4.8 万 token，7 个核心文件约 9.0 万 token，`loop status` 单单元输出约 4,866 token（均为治理检查里估算 token 的函数所估算）；主技能 `SKILL.md` 实测 11,895 token，FEAT-052 登记的历史基线为 14,456。常驻预算门禁（TOOL-055）的常驻层硬上限为 6,200 token、技能层为 16,000 token；启动投影只有 8KB 上限，`loop status` 与 `loop materials` 的返回体没有同口径的 token 预算；`loop materials` 只匹配单元已登记材料的元数据，单次返回上限 4,096 字节。 | DOC-030 现状基线与归档执行记录；[22] |
| 存储层在工程上是否可行 | FTS5 与 trigram 在本机与 WSL 可用，CI 的 Ubuntu 与 macOS 尚未实跑；WAL 要求单写者、同主机、不走网络文件系统，WAL 文件是持久状态的一部分。现有 ops / jsonl 日志不能重建四本账。 | Windows 官方 CPython 构建预定义了 FTS5 开关（主干分支），Debian 的 sqlite3 打包启用 FTS5；本机实测 Python 3.14（SQLite 3.50.4）、3.13（3.51.2）与 Ubuntu 24.04（3.12.3 / 3.45.1）均可用。并发试用里 2 与 4 进程各 200 个写事务零冲突零损坏，崩溃后自动恢复无损，损坏后删库全量重建 1.03 秒；实验用的 SQLite 3.50.4 低于 WAL-reset 损坏缺陷的修复版本线 3.51.3，正式实现须记录版本或用 3.51.3 及以上。五份现有日志只有指纹与回执、没有一行账本文本，最早只到 2026-09-20，风险账没有日志；新事件日志必须携带完整行载荷，现有序号加哈希链可作骨架。 | [18]、[19]、[20]、[21]；本机试用（FTS5 探测、并发、日志重建） |
| 成本与效果怎样度量 | 成本要分缓存读、缓存写、未命中三项看，不能只看 token 总数〔推断〕；「信噪比」没有业界通用指标，可改用可测的比例〔推断〕。效能度量至少三个维度并用，不得单独用于奖惩。 | 每次请求的用量含缓存写、缓存读与未缓存输入三项，相加为总输入；SPACE 要求至少三个维度的度量并用。本仓已有常驻注入面预算检查（TOOL-055）与按 in / cache / out 分项的用量报告（TOOL-053，仅 DSH 一种宿主）。可操作的替代是三个比例：一次判断实际引用的条目数占加载条目数的比例，回传摘要占子代理消耗的比例，同一规则重复出现的处数〔推断〕。 | [35]、[41] |

## 对本项目的取舍与采用条件

候选沿用调研的记法：A 只加只读索引层，Markdown / JSON 权威不变；B SQLite 成为机器记录权威，Markdown 降为生成的视图；C 分层，追加事件日志为权威、SQLite 投影可重建、Markdown 作视图、全文按需；D 采用现成版本化数据库；E 只做有预算的索引加渐进披露，不引入数据库。下表只写两份调研已有的判断，不替用户与架构设计者选型。A 与 E 可先行且互不排斥，C 是 B 的低风险前身〔推断〕；B 的触发条件、先动哪一类记录、库文件是否入库与如何跨机交接，是带不可逆后果的选择，应由用户裁决〔推断〕。

| 实践 | 支持或约束的候选 | 采用它要先满足的条件 | 来源 |
| --- | --- | --- | --- |
| 只读索引层：按标识与字面检索 | 支持 A | 零迁移，索引可随时删除重建；退路是删掉索引，回到现行命令行与归档指针。每次权威变更后要验鲜（核对索引与权威是否仍一致），重验全部来源 66.7 毫秒，不比 rg 快；多一份派生物要防漂移，投影必须可删可重建。命中单元应是「标识加物理位置加字节指纹」，不是业务编号。 | [10]；本机试用（检索） |
| 有预算的索引加渐进披露：治理读面分索引行、正文、原件三层，入口文件当地图 | 支持 E，与 A 互不排斥；也服务于只读进度面（EV5(a)） | 可直接引入，只改读面投影，不动权威存储；这条实践不提供跨记录事务、时间点查询与关系查询，索引预算靠约定维持。常驻只放索引行，细则留指针，引用链不超过一层；给会话快照与 `plan-tracker.md` 的热区加上限和合并规则，每个工作单元维护一行索引；截断可能丢关键条目。索引行写不出要点就会该加载时没加载，这一失败模式没有公开评测，改动读面之前要先测关键步骤的触发基线。 | [1]、[22]、[23]、[24]、[25]；仓内（路线图 EV5(a)） |
| 追加事件日志为权威，投影可重建 | 支持 C | 现有五份日志只有指纹与回执，不可重建；新事件日志必须携带完整行载荷，现有序号加哈希链可作骨架，写入方要改为先写日志。日志与投影会漂移，须打开即验鲜；可按记录类别分批，先证据，再决策，再任务行。退路是投影删除重建；日志保留，Markdown 仍可重新生成。 | [2]、[3]、[5]；本机试用（日志重建） |
| SQLite 成为机器记录权威，Markdown 降为生成的视图 | 约束 B | 收益是跨记录单事务（中断回滚、重试只生效一次），列位与行形由 schema 定死，可做时间点与关系查询。须先清点并改造全部读写方；手改路径消失，要先有替代入口；存量 5 格与 11 格决策行、归档行、重号都要迁移与裁决；回放、备份恢复、宿主整体验收缺一不可。触发条件「手改率降到阈值以下」与先动哪一类记录，是用户与架构设计者的判据。 | [10] |
| 现成版本化数据库（Dolt / beads 形态） | 约束 D | 自带提交历史、单元格级合并与跨机 push / pull，但引入 Go 二进制依赖，每个宿主适配面都要能安装该依赖（现登记六个，出自 2026-12-14 实跑 `check-agent-adapters` 的登记表）；beads 是问题跟踪器，不承载证据行与审查回执，导出的 JSONL「不是备份」。许可证原文未打开，该候选已记为不在推荐路径上，只作参考实现。 | [8]、[9]；仓内（`check-agent-adapters` 登记的宿主适配面） |
| 检索层的平台与并发条件 | 约束 A、B、C 的实现：检索层能否只靠标准库 | CI 的 Ubuntu 与 macOS 须实跑检测并留档；macOS 没有 CI 就记为未覆盖并写明降级路径（无 FTS5 时退回标识精确查与字面检索）；目标版本 Python 3.9 未实测。每个 worktree 各有一份治理目录、互不共享，跨 worktree 与跨机交接要在架构设计里单列处理；试用只验证了同一工作区内多进程并发写同一库。做法是 WAL 加 busy_timeout 加应用层单写者队列，或每工作树一库再加合并〔推断，单写者队列无出处〕。 | [18]；本机试用（FTS5 探测、并发） |
| 只追加的更正、双时态与内容指纹 | 约束各候选的数据模型 | 更正记录带被更正对象与登记时间，原件不改写；一条记录至少三个时间量〔推断〕。关系查询的前提是列位与行形统一，否则关系字段读不到；AUDIT-165 的原件字节指纹做法可直接沿用。OpenTelemetry GenAI 与 OpenInference 描述的是一次调用的轨迹，适合统一派发与子代理返回这类事件；决策、证据、任务这类有生命周期与引用关系的实体不在其覆盖面内，只能借字段命名与用量口径，不能直接当治理账本的 schema〔推断〕。 | [14]、[15]、[16]、[17]、[42]；仓内（路线图中的 FIX-665 条目） |
| 运行态读面定预算；子代理只回传摘要与回链 | 支持 E；约束只读进度面与下一步导航的形态 | 给 `loop status`、`loop materials` 的返回体定与常驻面同口径的 token 预算，按需内容追加在缓存断点之后。摘要须带回执编号回链；上界可参考 1,000–2,000 token 的量级、导航输出宜为候选加指针而不展开正文，这两条是调研作者的适用性判断〔推断〕。就绪队列与旧任务摘要化可参考 beads，但摘要化有损，token 对比数字未核实到。 | [8]、[28]、[30] |
| 增量更新代替整体重写 | 约束归档压缩的做法 | 归档保留原件，另加索引和增量条目；ACE 的场景是让 playbook 自我演化，不是治理账本，可迁移的只是原则〔推断〕。迁移效果未在本仓验证；可追溯性提高，但存储不减少。 | [28]、[31] |
| 按风险分级决定记录粒度；清理须有授权 | 约束清理与保留策略；仅当方案保留「按任务优先级精简证据记录」时才影响其合法性 | 把 P0–P3 映射到记录粒度与保留期需用户裁决；实测 P2、P3 任务的证据行合计只占热证据账本约 3.8% 的字节。清理授权是单独的裁决项，不并入首批：`incidents/` 1,304.6 MB（其中一个目录占 75%）、`materials/` 789.0 MB（发布候选包占 58%）；误删不可恢复。 | [38]、[39]、[40]；本机试用（目录抽样） |
| 库文件入库与跨机交接 | 待用户裁决，属带不可逆后果的选择 | `.governance/` 不入 git，新 worktree 与新机器读不到。sqlite.org 关于数据库文件与版本控制的原文补开之前，不把「可入库」写成事实。把计划连同进度和决策日志入库与现行做法相反（OpenAI 把 docs/ 当 system of record），要先裁决仓库体积与内容敏感性。 | [24] |
| 三项暂不适用的做法：以更大上下文窗口硬扛；依赖语义或向量检索找原件；引入持久执行引擎 | 不采用 | 各种大小的上下文窗口都会有上下文污染与信息相关问题。本地实测语义排序不可靠，且有干扰项代价；sqlite-vec 自称 pre-v1、会有破坏性变更。本项目没有持久执行引擎，跨会话按单元 ID 恢复即可。 | [13]、[28]、[32]、[34] |

## 未验证与缺口

| 缺口 | 影响的判断 | 现状与补验 |
| --- | --- | --- |
| CI 的 Ubuntu 与 macOS 上 Python 实际链接的 SQLite 是否带 FTS5 与 trigram | 检索层能否只靠标准库 | 本机与 WSL 已实测可用；CI 双平台待实跑并留档（Ubuntu 22.04 / 24.04 目前只是文档推定，Windows 镜像清单没有 SQLite 行）；macOS 没有 CI，记为未覆盖，降级路径是无 FTS5 时退回标识精确查与字面检索；目标版本 Python 3.9 未实测。Windows 一项取自 CPython 主干分支，具体发行版未逐版核对。 |
| SQLite 文件直接入库的官方立场 | 「库文件是否入库」的得失 | 须在提交用户裁决之前补开 sqlite.org 关于数据库文件与版本控制的原文；此前不把「可入库」写成事实。 |
| 本仓 P0–P3 是否按影响或风险定义；检查 17、18c、29、30 对 P2、P3 任务是否与 P0、P1 同样强制 | 仅当方案保留「按任务优先级精简证据记录」时影响其合法性 | 待架构方案定取舍；保留则须在提交裁决之前逐项读码核实。实测 P2、P3 任务的证据行合计只占热证据账本约 3.8% 的字节。 |
| 「索引行写不好导致漏读」没有公开评测 | 渐进披露的失败模式 | 并入演进首个版本的度量基线（见「复跑与局限」）；评测题由没有参与被评测改动的一方拟出。 |
| 带数字的未核实条目：DORA 文档质量对团队绩效的百分比、ACE 的 token 节省比例、工具整合的前后对比 | 论据强度 | 不作为本文论据，引用处保留「未核实」。 |
| 只影响引用完整度的未核实项：MCP 规范里延迟加载（deferred 工具与 search_tool）的原文、ALCOA+ 九项属性原文、FDA 计算机软件保证的风险基线、Diátaxis 的两种区分、MemoryAgentBench 对弃答的结论、GitHub 对代理每条评论迭代次数的上限、Backstage 目录模型的理由、Anthropic 关于「red thread」摘要结构的原帖、Claude Code 记忆博客原文、LoCoMo 与 WHO 记录管理指南；Fowler 的事件溯源与双时态专文、XTDB、Git 对象模型、LanceDB 与 DuckDB 文档未打开 | 规范定义与记录属性的业界依据 | 本文未引用；后续设计需要时先补开原件。 |
| 只有二手或未见原文：Cursor（论坛帖）、Codex 回填（用户 issue）、beads 从 JSONL 加 SQLite 迁到 Dolt 的历史（只见搜索摘要）；DO-178C 与 IEC 62304 出自维基百科；Dolt 类候选的许可证原文未打开 | 引用强度 | 引用处已标注二手，不作为选型依据；许可证原文不再补开。 |
| 没有权威出处：应用层单写者队列的通行写法、把 GitHub Issues / Projects 当代理记录系统；OpenTelemetry GenAI 语义约定的稳定性（页面已迁仓） | 并发模型的写法；过程事件的数据模型参考 | 保留「未核实」标注。 |
| 样本局限：Zep、Mem0 的数字是厂商自测；公开基准都是聊天记忆语料；本仓的 0/6 只有六道题、每题只标一份原件；新增中文改写题由试用执行者拟定，目标先用标识精确查核对 | 检索效果的预期 | 不引用公开基准作为本语料的效果承诺，效果以本仓隔离副本的试用为准。 |
| token 读数是估算 | 目标数值的口径 | 估算公式系数已更正；验收时同时报告宿主实际用量。 |
| 尚未抽样或未读完：`change-triage/`（17.9 MB）、工具说明只读了前 120 行、Spec Kit 的制品文件名 | 清理面设计；命令细节 | 留待清理面设计时抽样，或明示暂不抽样。 |

## 来源

查阅日期均为 2026-12-14。「取得方式」照调研来源清单的标注：打开并取得原句，指页面或全文已打开并取得原句，另注「全文」者通读、注「抽查」者另经逐字核对；打开，仅摘要页，指只打开论文摘要页；打开，摘录转述，指页面由抓取工具打开、引文经工具转述而未逐字重读；二手指用户报告、论坛帖或百科。

| 编号 | 名称 | 链接 | 取得方式 |
| --- | --- | --- | --- |
| 1 | Claude Code 文档：How Claude remembers your project | https://code.claude.com/docs/en/memory | 打开并取得原句（全文） |
| 2 | OpenHands SDK 文档：Persistence | https://docs.openhands.dev/sdk/guides/convo-persistence | 打开并取得原句（全文） |
| 3 | Temporal 文档：Workflow Execution limits | https://docs.temporal.io/workflow-execution/limits | 打开并取得原句（抽查） |
| 4 | DBOS 文档：Programming Guide；System Tables | https://docs.dbos.dev/python/programming-guide 与 https://docs.dbos.dev/explanations/system-tables | 打开，摘录转述 |
| 5 | openai/codex issue #21750：state_5.sqlite 损坏卡启动 | https://github.com/openai/codex/issues/21750 | 打开并取得原句（全文）；二手，用户报告 |
| 6 | Cursor 论坛：state.vscdb grows to 30GB | https://forum.cursor.com/t/state-vscdb-grows-to-30gb-due-to-bubbleid-agentkv-entries/167641 | 打开，摘录转述；二手，论坛帖 |
| 7 | Letta 文档：Archival memory | https://docs.letta.com/v1-sdk/memory/archival-memory | 打开，摘录转述 |
| 8 | gastownhall/beads README | https://github.com/gastownhall/beads | 打开并取得原句（全文）；token 对比数字未见 |
| 9 | DoltHub 文档：What is Dolt | https://www.dolthub.com/docs/introduction/what-is-dolt | 打开，摘录转述 |
| 10 | AUDIT-165：治理记录的写入与查找 | [仓内受控文档](process-records-storage-retrieval-2026-11-19.md) | 仓内文档，全文 |
| 11 | Anthropic Engineering：Introducing Contextual Retrieval | https://www.anthropic.com/engineering/contextual-retrieval | 打开并取得原句（抽查） |
| 12 | SQLite FTS5：The Trigram Tokenizer | https://www.sqlite.org/fts5.html#the_trigram_tokenizer | 打开并取得原句（抽查） |
| 13 | asg017/sqlite-vec README | https://github.com/asg017/sqlite-vec | 打开，摘录转述 |
| 14 | getzep/graphiti README | https://github.com/getzep/graphiti | 打开，摘录转述 |
| 15 | Zep: A Temporal Knowledge Graph Architecture for Agent Memory（arXiv 2501.13956） | https://arxiv.org/abs/2501.13956 | 打开，摘录转述；厂商自测 |
| 16 | mem0ai/mem0 README | https://github.com/mem0ai/mem0 | 打开，摘录转述；分数来自托管平台 |
| 17 | Arize-ai/openinference README | https://github.com/Arize-ai/openinference | 打开，摘录转述 |
| 18 | SQLite：Write-Ahead Logging | https://www.sqlite.org/wal.html | 打开，摘录转述 |
| 19 | CPython：PCbuild/sqlite3.vcxproj | https://raw.githubusercontent.com/python/cpython/main/PCbuild/sqlite3.vcxproj | 打开并取得原句（抽查） |
| 20 | Python 文档：sqlite3 | https://docs.python.org/3/library/sqlite3.html | 打开，摘录转述 |
| 21 | Debian sqlite3 打包规则 | https://sources.debian.org/src/sqlite3/latest/debian/rules/ | 打开，摘录转述 |
| 22 | Agent Skills 规范 | https://agentskills.io/specification | 打开并取得原句 |
| 23 | Anthropic：Equipping agents for the real world with Agent Skills（2025-10-16） | https://www.anthropic.com/engineering/equipping-agents-for-the-real-world-with-agent-skills | 打开并取得原句 |
| 24 | OpenAI：Harness engineering: leveraging Codex in an agent-first world（2026-02-11） | https://openai.com/index/harness-engineering/ | 打开并取得原句 |
| 25 | Claude Code 文档：Best practices for Claude Code | https://code.claude.com/docs/en/best-practices | 打开并取得原句 |
| 26 | MCP：Client Best Practices（2025-11-25） | https://modelcontextprotocol.io/docs/2025-11-25/develop/clients/client-best-practices | 打开并取得原句（全文） |
| 27 | MCP 工作组：Progressive Disclosure Charter | https://modelcontextprotocol.io/community/working-groups/progressive-disclosure | 打开并取得原句 |
| 28 | Anthropic：Effective context engineering for AI agents（2025-09-29） | https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents | 打开并取得原句（全文） |
| 29 | Anthropic：Effective harnesses for long-running agents（2025-11-26） | https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents | 打开并取得原句 |
| 30 | Anthropic：How we built our multi-agent research system（2025-06-13） | https://www.anthropic.com/engineering/multi-agent-research-system | 打开并取得原句 |
| 31 | Agentic Context Engineering（arXiv:2510.04618） | https://arxiv.org/abs/2510.04618 | 打开，仅摘要页 |
| 32 | Chroma Research：Context Rot（2025-07-14） | https://www.trychroma.com/research/context-rot | 打开并取得原句 |
| 33 | Lost in the Middle（arXiv:2307.03172） | https://arxiv.org/abs/2307.03172 | 打开，仅摘要页 |
| 34 | Temporal 文档：Continue-As-New | https://docs.temporal.io/workflow-execution/continue-as-new | 打开并取得原句 |
| 35 | Claude API 文档：Prompt caching | https://platform.claude.com/docs/en/build-with-claude/prompt-caching | 打开并取得原句 |
| 36 | Claude API 文档：Context editing | https://platform.claude.com/docs/en/build-with-claude/context-editing | 打开并取得原句 |
| 37 | Michael Nygard：Documenting Architecture Decisions（2011-11-15） | https://cognitect.com/blog/2011/11/15/documenting-architecture-decisions | 打开并取得原句 |
| 38 | DO-178C（维基百科） | https://en.wikipedia.org/wiki/DO-178C | 打开并取得原句；二手百科 |
| 39 | IEC 62304（维基百科） | https://en.wikipedia.org/wiki/IEC_62304 | 打开并取得原句；二手百科 |
| 40 | 美国国家档案馆：Records Basics | https://www.archives.gov/records-mgmt/scheduling/basics | 打开并取得原句 |
| 41 | ACM Queue：The SPACE of Developer Productivity（2021） | https://queue.acm.org/detail.cfm?id=3454124 | 打开并取得原句 |
| 42 | OpenTelemetry GenAI 语义约定（迁仓提示页） | https://opentelemetry.io/docs/specs/semconv/gen-ai/ 与 https://github.com/open-telemetry/semantic-conventions-genai | 打开；只读到迁仓说明，稳定性未读到 |
| 仓内 | [0.103.1 之后的版本路线图](../release/roadmap-post-0.103.1.md)（EV4、EV5 所在） | 见链接 | 仓内文档 |
| 本机 | DOC-030 现状基线、试用结果与归档执行记录 | 未入库，见「复跑与局限」 | 本机只读 |

## 复跑与局限

- 试用脚本与逐题结果目前只保存在 DOC-030 的本机材料目录（`trials/`），仓库内没有；两份调研全文与逐条标注同样只在本机。`.governance/` 不进版本库，新克隆与新机器读不到，下列读数因此暂时不能在新检出上复算。
- 来自本机试用的读数：检索层（8/8 命中、2.2 毫秒、3–12 毫秒、46–70 毫秒、q9 与 15 题 0 命中、首位 4/6、前五 5/6、冷建 1.49 秒）、FTS5 探测的版本组合、并发与重建（各 200 个写事务、1.03 秒）、日志不可重建、写放大（证据 2 份 / 2.05 倍；审查结论只留记录时 4 份 / 3.31 倍，门禁绑定路径至多 6 份）、目录抽样（1,304.6 MB、789.0 MB）。试用在本仓账本的隔离副本上进行；写放大一项原预期的「至少 6 份 / 至少 4 份」已被源码与实测推翻。
- 归档读数分两次：隔离副本预演迁出 190 行，证据账本 966,728 → 629,492 字节（−34.9%）；经用户确认清单后在真实账本执行，迁出 205 行，973,624 → 636,388 字节，与确认清单逐行一致，校验通过。
- token 读数是治理检查里的估算函数按读入文本估算，不是宿主实际用量；主技能的 11,895 token 是实际命令读数。验收时应同时报告宿主实际用量。
- 仓内已有的可复跑入口是 AUDIT-165：实验代码与公开夹具随仓库分发，检索需要支持 FTS5 / trigram 的 Python SQLite，写入与统计另需固定版本的依赖；项目九题与三道追加题需要本机冻结的治理目录。步骤见[治理记录的写入与查找](process-records-storage-retrieval-2026-11-19.md)。
- 度量基线与评测集将随后续版本入库：演进首个版本按「每个任务必须触发的关键步骤清单」建立基线，覆盖多单元紧凑索引行与状态简表、进度面、检索命中摘要、卡片读链四类读面，在改动读面之前测得，并写明不达标时的处置。
- 局限：试用只覆盖一个工作区与本机、WSL 平台，跨 worktree 与跨机交接、macOS 与 CI 平台尚未实测；本仓检索题只有六道改写题，每题只标一份原件；公开基准均为聊天记忆语料。
