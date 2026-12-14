# 0.103.3 功能开关

本候选补丁沿用 0.103.2 的功能开关和默认值。三项修复随插件版本生效，无须切换配置、迁移记录或更换运行环境。

- FIX-683 只影响对既有暂行决定的明确追认及相关标注清理。新暂行决定仍需可核验的关联记录。
- FIX-684 在原生证据足以证明跨门连续通过时，检查 30 会列出相应的轮号缺口警告。收到警告后应按单元和门次序核对签核原件。
- FIX-685 依据合并记录与原始树差异核实任务来源。检查只读取本地 Git 对象，不会重写分支历史。

验收边界见[版本计划](version-plan-0.103.3.md)。如需恢复旧版判定，请按[回退计划](rollback-plan-0.103.3.md)操作。

RISK-036 跟踪外部验证。official approval、marketplace approval、universal/full runtime support 和 external first-session pilot success 仍需各自的独立证据。
