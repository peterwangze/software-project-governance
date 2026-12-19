# governance-cleanup -- 声明式插件残留清理

> **推荐使用 `/governance`**——版本升级时随 Scenario C 序列触发清理检测（dry-run 先行 + AskUserQuestion 确认后执行——FEAT-035）。本命令保留为手动快捷方式。

清理命令基于 canonical manifest (`skills/software-project-governance/core/manifest.json`) 的声明式 diff：
**REDUNDANT = ACTUAL - CANONICAL - EXCLUDE**。不再维护硬编码的冗余文件列表，
每次 manifest 更新后清理逻辑自动生效。

## 触发条件

- `/governance-cleanup` -- 执行清理
- 首次使用 `/governance` 时自动检测并提示（Scenario C 升级场景）
- CLAUDE.md bootstrap 版本升级序列中执行（用户确认升级后——FEAT-035 ask-确认前置）

## 核心原理

```
CANONICAL = expand_globs(manifest.root_entries + manifest.product + manifest.repo_only)
ACTUAL     = scan_directory(target_root)
EXCLUDE    = expand_globs(manifest.exclude_from_cleanup)
REDUNDANT  = ACTUAL - CANONICAL - EXCLUDE
```

canonical manifest 是**单一事实源**：声明"当前版本应该有哪些文件"。只有清理边界内经扫描、未排除且不在 canonical 集中的文件，才列为冗余。

## 执行流程

### Step 1: 检测（dry-run）

按本次加载的主技能 `software-project-governance` §B1 或同一插件包的[入口定位](governance/bootstrap.md) 确认 `<plugin_home>`。另从本次安装信息确认工作流独占的 `<plugin_root>`。宿主工作目录或共享技能父目录不能用来推定目标。归属不明时跳过清理。用同一显式目标预演并展示清单：

```bash
python "<plugin_home>/infra/cleanup.py" --target "<plugin_root>" --dry-run
```

脚本自动完成：
- 加载 `manifest.json`（IF 不存在 -> CLEANUP-ERR-003，退出码 2）
- 展开 canonical 文件集（root_entries + product + repo_only 的 entries + glob_patterns）
- 扫描目标目录实际文件集
- 应用排除清单（`.git/`、`.governance/`、`node_modules/`、`__pycache__/`、`*.pyc`、`.env*`、`*.log`）
- 计算 REDUNDANT = ACTUAL - CANONICAL - EXCLUDE

如果扫描未发现冗余文件，返回 CLEANUP-ERR-002（退出码 1），也不清空目录。

### Step 2: 分类展示

脚本按 P0/P1/P2 三级分类展示冗余文件：

- **P0（必须移除）**: stub 残留（内容含 `plugin 发现 stub`）或文件所在目录不在 manifest 声明中（结构孤儿）
- **P1（建议移除）**: 文件不在 canonical 集中，但所在目录被 manifest 声明（已知目录中的额外文件）
- **P2（谨慎处理）**: 无法确定来源的文件

### Step 3: 用户确认（删除/清空仍确认）

本命令只做不可恢复的删除与清空，仍须确认；可逆归档由 Scenario C 自动执行并通知，不在本命令的确认范围。通过 AskUserQuestion 展示选项：

- (1) 一键清理全部（P0 + P1 + P2）
- (2) 仅清理 P0 必须移除的
- (3) 先看详情 -- 逐文件说明
- (4) 跳过 -- 保留所有文件（不推荐）

### Step 4: 执行清理

只对已确认清单中的类别执行。默认包括 P0、P1、P2；仅清理 P0 或 P0、P1 时，分别追加 `--categories P0` 或 `--categories P0,P1`。
```bash
python "<plugin_home>/infra/cleanup.py" --target "<plugin_root>"
```

以下判定在所选类别经保护过滤后仍有待删文件时启用。目标根被判为项目目录时（目标根下有 .git 或 .governance；或目标根顶层有清单未声明的目录，顶层的文件不计；或 skills 目录第一层有清单未声明的条目，文件、目录、空目录都算），工具只列清单不真删：空跑照常列出并附一行提示，非空跑文本输出时以退出码 4 拒绝并写明证据，JSON 输出只多一个 project_evidence 键、不拒绝、退出码不变。所列清单不是该目录的删除清单，不要照它手工删除；要真删，请对插件自己的安装目录运行。

顶层的 `.git`、`.governance` 无论是目录还是文件都算证据。第一层条目的检查只适用于清单未整目录声明的清理边界，目前是 `skills/`。工具无法列出目标根或这些边界的第一层时，也会把受影响的路径列为证据。没有待删文件或没有证据时，JSON 省略 `project_evidence`。

清理顺序：先删选中的文件，再从子目录向上清空目录。只检查清单指定的清理边界目录及其子目录；原本为空或删除所选文件后会空的目录均可列入。目标根最外层的 `.git/` 和 `.governance/` 受保护；嵌在边界里的同名空目录没有这项豁免。清空目录时，边界目录自身若是符号链接，不往下走，也不进目录清单。Windows 的目录联接（junction）不是符号链接，清理器会照常进入。

### Step 5: 输出报告

```
清理完成:
  Deleted {N} file(s)
  Removed {M} empty director(y/ies)
  Plugin installation is now clean.
```

## 参数

| 参数 | 类型 | 必需 | 默认值 | 描述 |
|------|------|------|---------|------|
| `--target` | 路径 | 否 | 当前工作目录 | 清理目标目录（默认：当前目录；用户机建议显式指定 plugin cache 路径） |
| `--dry-run` | 布尔 | 否 | false | 列出将删的文件与目录，不执行删除；目标根被判为项目目录时附一行提示 |
| `--json` | 布尔 | 否 | false | 输出只读 JSON 报告，无论是否加 `--dry-run` 都不执行删除 |
| `--manifest` | 路径 | 否 | `<target>/skills/software-project-governance/core/manifest.json` | 自定义 manifest 路径 |
| `--categories` | 字符串 | 否 | `P0,P1,P2` | 逗号分隔的清理类别（如 `P0` 或 `P0,P1`） |

## 错误码

清单未配置清理边界或将 `cleanup_scope.directories` 设为空列表时，沿用默认边界。下表的边界校验错误针对显式提供的非空配置。

| 代码 | 条件 | 退出码 | 动作 |
|------|------|--------|------|
| CLEANUP-ERR-001 | target 目录不存在 | 3 | 提示用户检查插件安装状态，或使用 `--target` 指定正确路径 |
| CLEANUP-ERR-002 | 无可清理文件 | 1 | 告知用户未发现冗余文件，无需操作 |
| CLEANUP-ERR-003 | manifest.json 不存在或格式错误 | 2 | 检查插件安装完整性，或用 `--manifest` 指定有效清单 |
| CLEANUP-ERR-004 | 清单的 cleanup_scope.directories 不是列表，或含不允许的值，或没有有效项 | 4 | 清单损坏：检查插件安装完整性，或用 --manifest 指定另一份清单 |
| CLEANUP-ERR-004 | 目标根被判为项目目录，拒绝真删 | 4 | 不照清单手工删除；对插件自己的安装目录运行 |

## 安全保证

- **目标根**：缺省目标根是当前目录。工具认出项目目录时拒绝文本真删；未认出时，已声明子树内的冗余文件与边界内的空目录仍可被删。请显式指定插件独占安装根。
- **受保护目录**：目标根最外层的 `.git/` 与 `.governance/` 受保护。清空目录时，边界内嵌套的同名空目录仍可被删。
- **dry-run 先展示**：所有清理前必须通过 `--dry-run` 展示待删列表；删除/清空仍须用户确认后才执行
- **排除清单**：`node_modules/`、`__pycache__/`、`*.pyc`、`.env*`、`*.log` 等永远不被视为冗余
- **可跳过**：用户始终可以选择不清理

## 自校验

- [ ] manifest.json 已加载且版本匹配
- [ ] 冗余文件列表已按 P0/P1/P2 分类展示
- [ ] 排除清单中的文件未被标记为冗余
- [ ] 用户已确认清理范围（或 dry-run 模式仅查看）
- [ ] 目标根最外层的 `.git/` 和 `.governance/` 未被触碰，待删目录均在清理边界内
- [ ] 若工具认出项目目录，已记录证据并跳过清理；若已执行真删，目标为已确认的插件独占安装根

## 设计演进

| 旧设计（v0.19.0 之前） | 新设计（v0.19.0+） |
|---|---|
| 硬编码 45 个冗余文件路径 | 从 manifest.json 自动计算 |
| "已知冗余" -- 维护者需记住上版本有什么 | "结构 diff" -- manifest 声明当前版本有什么，其余 = 冗余 |
| stub 内容检测是特例化逻辑 | cleanup.py 中作为 P0 分类辅助，不再需要手动维护 stub 列表 |
| 版本升级需手动追加清理条目 | 版本升级只需更新 manifest.json（移除旧路径、添加新路径） |
| 无参数 | 支持 `--dry-run`、`--json`、`--target`、`--manifest`、`--categories` |
| 2 个错误码 | 4 个错误码（CLEANUP-ERR-004 同时覆盖清理边界无效与项目目录拒绝真删） |
