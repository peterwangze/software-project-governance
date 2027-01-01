# AI Execution Packet 细则

<!-- FEAT-152 / D6：本文件承接 SKILL.md「AI Execution Packet」节的按需细则（设计 §7.3「入口当地图」：入口只留触发器与一层链接）。SKILL.md 保留触发条件；执行前按需读本文件。 -->

## 可交互成品的体验路径

可交互成品要从用户入口复验。本次交接选用 `product_success_contract.success_metrics` 时，写清最薄 E2E 体验路径：从启动、用户可见输出、关键操作到结果持久化/恢复，逐步列出输入、可见预期、运行命令与证据；先跑通再扩展内容。RPG 的「启动→文字可见→移动→对话→旗标→战斗→存档恢复」仅为实例，CLI/API 等按用户任务裁剪。静态可达性、测试数量或文件生成不能单独作为体验成功；未运行/任一步失败标 pending/failed，禁止借用其他指标宣称完成。Coordinator 将路径写入 `acceptance_contract.scenario/command/expected_output/demo_evidence`，实际运行后回填 `last_run`。

## 成本比较的调用账本

成本比较 MUST 使用同口径调用账本：角色前缀/任务增量为输入内部分解，不与缓存读写、未缓存输入、输出重复相加；记录调用 ID、来源、耗时、成功产出/重复探索/返工/等待，返工关联上游调用、原因与证据。缺 usage、角色、计价率或归因标 unknown/null 并报告覆盖率；残余时间不得猜为等待，FIX 名称不得猜为返工。`governance-cost-report` 保留旧指标，新增 `call_accounting`；`costAccounting` 可选字段与可重放基线见 [成本计量基线](https://github.com/peterwangze/software-project-governance/blob/7b9fd3720376549c53b06d4fc362f5fb0c96e40b/docs/diagnostics/feat-098-cost-baseline.md)。

## 子代理预算传递

execution-packet 带 `budget.max_steps`（`execution-packet --task {id} --budget {N}` 生成）时，Coordinator 派发 MUST 把预算传入 sub-agent prompt（如「步数预算：N 步，建议值」）；agent 接近/超限时应做检查点拆分——产出中间报告落盘 + 新派发续作（注入中间报告路径），而非单次无上限长跑（实测单任务 409 步/90.1M 的开销面即为此设）。
