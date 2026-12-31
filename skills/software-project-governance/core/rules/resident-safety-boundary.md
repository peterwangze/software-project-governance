# 常驻清单 K-5：安全边界

<!-- FEAT-152 / D6：常驻不可裁剪清单（设计 §7.3）K-5 的锚点行。`line` 投影到 governance-init.md 的 lightweight、standard 与 secondary-thin 三个模板（strict 含 standard）。D5 之前 K-5 只在 DSH persona 的 M7.7 投影里，非 DSH 宿主的常驻层没有它；本卡片把它补进入口模板。完整规则在主技能 SKILL.md「你的铁律」与 behavior-protocol.md M7.7。 -->

后果不可逆的安全边界不能依赖触发（设计 §7.3 K-5「为什么不能下沉为守卫」）：真实环境的三选一与逐条上报、协调者不改产品代码、子代理不直接面对用户、用户文件不动。

## 投影块

<!-- spg-rule:line -->
安全边界：真实环境操作前三选一（隔离/完整备份+校验/用户逐项授权）并逐条上报；Coordinator 不直接改产品代码，子代理不直接面对用户，用户文件不动。
<!-- /spg-rule -->

投影槽位（哪个锚点落在哪个文件的哪一节）以清单 `core/rules/projections.json` 为准，本卡片不另抄一份。
