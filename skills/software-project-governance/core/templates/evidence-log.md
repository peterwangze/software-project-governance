# 证据记录模板

用于记录 workflow 执行过程中的关键证据，支撑任务完成与 Gate 通过。

| 编号 | 对应任务 ID | 证据类型 | 证据说明 | 事实依据 | 原件位置 | 提交人 | 提交日期 | 关联 Gate | 结论 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `<CLI 分配的 EVD 编号>` | `<任务ID>` | `<证据类型>` | `<目标对齐：用判据和问题词说明此次核对>` | `<观测、命令或实测值>` | `<项目相对路径、稳定链接或“见本行”>` | `<提交人>` | `<YYYY-MM-DD>` | `<Gx 或 —>` | `<一句话说明结果>` |

## 使用规则

- 用 `evidence-append --task <任务ID>` 写入。将判据或具体问题词写在 `--description` 的“目标对齐：”说明中，用 `--conclusion` 写短结论。模型在这两列查找材料；详细观测与命令写入 `--basis`。
- 核对结果在一行内即可复验时，`--artifacts "见本行"` 即可。已有独立原件时，`--artifacts` 填稳定的项目相对路径或链接，多项任务可复用同一位置。只对某个单元或轮次有效的判断沿该单元的原生记录绑定。
- 已完成事项必须至少有一条证据。
- Gate 结论必须可追溯到证据。
- 凡被检查 17 选中的证据行（`--type 影响分析`、产品代码类型，或引用产品代码路径的活跃任务行）必须包含 `事实依据:`、`目标对齐:`、`用户影响:`；写入器在选择谓词为真时要求 `用户影响:` 段落已经存在，缺失即拒写。完成态任务的历史豁免行除外（写侧与读侧同源）。
- `用户影响：` 包含 `获得=`、`感知=`、`体验变化=`、`迁移指南=`。获得值为 `plugin update`、`governance-init`、`governance-update`、`手动`、`自动生效（下次会话）`、`自动生效`、`不需要`。示例为“用户影响：获得=plugin update，感知=帮助文字，体验变化=否，迁移指南=不需要。”
- 账本里已有的缺字段行不改写：用 `evidence-append --corrects EVD-<编号>` 追加一条更正记录。更正记录是普通证据行，自身必须被检查 17 选中且判 PASS/WARN；目标必须是同任务的 10 列热账行且当前判 FAIL（9 列手写目标不支持）。示例（`--type 影响分析` 保证被选中，证据位置用 `.governance/` 路径避免被当作产品执行证据）：

```bash
evidence-append --task <任务ID> --type 影响分析 \
  --description "目标对齐：<≥30 字，独立措辞> 用户影响：获得=不需要, 感知=无, 体验变化=否, 迁移指南=不需要" \
  --basis "事实依据：<更正依据与读数>" \
  --artifacts ".governance/materials/<票号>/<更正原件>" \
  --refs "governance_id:<票号>" --corrects EVD-<编号>
```

- 有正式审查时，在既有 `evidence-append` 命令上逐项传入正式回执 ID，例如 `--review-record REVIEW-FIX-301-R0 --review-record REVIEW-FIX-301-R1`。每个选项接一个 ID。提交前以当前暂存树核对各轮覆盖和内容。事实依据只需记录用户影响的依据及实际执行的命令，例如：

```json
{"commands":[{"cmd":"python -m unittest tests.test_delivery","exit_code":0,"summary":"Two delivery regressions passed."}]}
```

将这一个 JSON 对象放在 `--basis` 或 `--description` 的 `结构化事实:` 标记后。写入器从正式签核和 Git 补出 `files_changed`、`diff_summary`、`review` 和 `git`。在 `--artifacts` 中指向测试回执或相关交付物。

- 提交后的复核可加 `--review-commit <实际完整 SHA>`；跨提交比较可指定 `--review-base <基线>`。例如先执行 `gh run view <run-id> --json headSha,conclusion,url`，确认 `headSha` 等于目标提交，再将真实结果和 URL 加入该笔 `commands` 与 `--refs`。本地测试结果和提交前的树只证明各自实际检查的范围。
- 既有显式 JSON 仍接受 `commands`、`files_changed`、`diff_summary` 与 `review`。无适用审查时使用 `"review":{"applicability":"NOT_REQUIRED","reason":"具体原因"}`；历史 `conclusion: NOT_REQUIRED` 记录仍然可读。
- `结构化事实:` 不得包含 API key、token、password、secret 等明文敏感值；只记录脱敏摘要或日志路径。
