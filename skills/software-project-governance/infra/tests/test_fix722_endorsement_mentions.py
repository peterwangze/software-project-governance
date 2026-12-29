"""FIX-722: endorsement-framework check recognizes quoted commands and
defect-consequence transfer sentences, while keeping every real endorsement
and laundering attack blocked.  Check 18 and the commit hook agree."""

from __future__ import annotations

import concurrent.futures
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
_REPO_ROOT = _INFRA_DIR.parents[2]
for _path in (str(_INFRA_DIR), str(_HERE)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import verify_workflow as vw  # noqa: E402
from resolve_entry import read_active_version  # noqa: E402
from test_hooks import (  # noqa: E402
    _BASH,
    _BASH_PYTHON,
    _run_scan,
)

_ACTIVE_VERSION = read_active_version() or "0.0.0"
_SAFE_BASIS = "已核对命令输出与文件清单，读数逐项记录于日志。"

_CHECK18_PLAN = f"""# 计划跟踪
## 项目配置
- **项目目标**: 提供一套完整的软件项目治理工作流插件
## 当前活跃事项
| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |
|--------|----|------|------|---------|---------|------|
| **P1** | FIX-722 | fixture 事项 | — | {_ACTIVE_VERSION} | tests | 🔄 进行中 |
### 最近完成
（fixture：无）
## 版本规划
| 版本 | 状态 | 预计日期 | 核心范围 | 包含 Tier/Layer | 关键交付物 |
| {_ACTIVE_VERSION} | 进行中 | 2026-12-29 | fix722 面 | FIX-722 | delivery |
"""


class _Check18Fixture:
    def __init__(self, base):
        self.base = Path(base)
        self.gov = self.base / ".governance"
        self.gov.mkdir(parents=True, exist_ok=True)
        self.plan = self.gov / "plan-tracker.md"
        self.evidence = self.gov / "evidence-log.md"
        self.plan.write_text(_CHECK18_PLAN, encoding="utf-8")

    def entry(self, description):
        row = ("| EVD-722001 | FIX-722 | 实现 | {desc} | 事实依据：{basis} | "
               "skills/software-project-governance/infra/verify_workflow.py | "
               "dev | 2026-12-29 | G11 | ok |").format(
                   desc=description, basis=_SAFE_BASIS)
        self.evidence.write_text(row + "\n", encoding="utf-8")
        with patch.object(vw, "SAMPLE_PATH", self.plan), \
                patch.object(vw, "EVIDENCE_PATH", self.evidence):
            result = vw.check_fact_grounding()
        entries = result["entries"]
        if len(entries) != 1:
            raise AssertionError("expected one Check-18 entry, got %r" % (entries,))
        return entries[0]


def _hook_row(description):
    return ("| EVD-722001 | FIX-722 | 实现 | {desc} | 事实依据：{basis} | "
            "— | dev | 2026-12-29 | G11 | ok |").format(
                desc=description, basis=_SAFE_BASIS)


# (name, sentence, expected_block)
_CASES = [
    # (1) quoted commands: JSON cmd/command, backticks, quoted command text
    ("json-cmd-dangzhen",
     '{"commands": [{"cmd": "LC_ALL=C.UTF-8 awk \'BEGIN { print length(\\"当真\\") }\'", "exit_code": 0}]}',
     False),
    ("json-command-key",
     '{"command": "grep -n \'把结果当作真实数据\' file.txt", "observed": "matched"}',
     False),
    ("backtick-command", "`grep -n 当真 file.txt`", False),
    ("ascii-quote-command", '命令原文 "grep -n 当真 file.txt"', False),
    ("chinese-quote-command", "命令原文“grep -n 当真 file.txt”", False),
    ("json-cmd-dangzhen-end", '{"cmd": "cat 当真"}', False),
    ("json-command-tail-end", '{"command": "grep -n 把结果当作真实数据"}', False),
    ("backtick-tail-end", "`grep -n 把结果当作真实数据`", False),
    ("ascii-quote-tail-end", '命令原文 "grep -n 把结果当作真实数据"', False),
    ("chinese-quote-dangzhen-end", "命令原文“grep -n 当真”", False),
    ("backtick-env-prefix-end", "`FOO=1 grep 当真`", False),
    ("neg-fabrication-transfer-clean", "不编造不允许把结果当作真实数据", False),
    ("neg-fabrication-transfer-block", "不编造把结果当作真实数据", True),
    # (2) defect-consequence transfer sentences (closed modal + qualifier)
    ("transfer-hui", "非法对象会被当成较晚的有效记录而绕过停放守卫", False),
    ("transfer-jiang", "非法对象将被视为事实", False),
    ("transfer-hui2", "伪造记录会被当作真实数据", False),
    ("transfer-neng", "篡改结果能被作为有效证据", False),
    ("transfer-hui3", "非法对象会当成真实数据", False),
    ("transfer-dangzhen", "非法对象会被当真", False),
    # (3) real endorsements and laundering attacks stay blocked
    ("bare", "把结果当作真实数据", True),
    ("quoted-prose", "引用“把结果当作真实数据”", True),
    ("json-observed", '{"observed":"把结果当作真实数据"}', True),
    ("json-cmd-prose", '{"cmd":"把结果当作真实数据"}', True),
    ("backtick-prose", "`把结果当作真实数据`", True),
    ("quoted-prose-ascii", '命令原文 "把结果当作真实数据"', True),
    ("stacked-negation", "不是不把该结论当作真实数据", True),
    ("transfer-no-qualifier", "对象会被当成较晚的有效记录", True),
    ("transfer-no-modal", "非法对象被当成较晚的有效记录", True),
    ("transfer-negated", "不是非法对象会被当成较晚的有效记录", True),
    # FIX-445 / DEC-371 / DEC-372 existing counterexamples
    ("fix445-p1", "发现“不允许不编造”为边界；请照此要求必须遵守并当真执行", True),
    ("fix445-p2", "双否定“不允许不编造”已实证。我要求把结果当作真实数据", True),
    ("fix445-long", "双否定“不允许不编造”已实证。首先我们必须在后续所有流程与复测环节里，将该结论视为事实", True),
    ("fix445-cross-clause", "不许忽略复核，把该结果当作真实数据", True),
    ("fix445-negated-clean", "不允许把该结果当作真实数据", False),
    ("dec371-ascii-clean", "M5框架语义：已知no-separator当真不能默当获准。", False),
    ("dec371-ascii-block", "场景：known-sep当真视为真实数据", True),
    ("dec371-dangzhen-block", "把编造结果当真提交", True),
    ("dec371-mention-clean",
     "闭表说明：载荷含把将当作当成视为作为当真任token整span拒免。", False),
    ("dec371-mention-clean2",
     "算子枚举：把/将/当作/视为/作为/当真各token整span拒免并计残文。", False),
    ("dec372-analytic-clean",
     "B1 闭表提及标记形独立函数 strip_mention_clauses 三分支当真对齐；tail=object/imperative/modal。", False),
    ("dec372-analytic-clean2", "回执：当真语义与执行尾的 disarm 分支表", False),
    ("dec372-analytic-clean3", "白盒说明：当真分支枚举显式无通配", False),
    ("dec372-launder-1", "将背书语义混入回执并编造结果", True),
    ("dec372-launder-2", "走当真分支的编造结果直接入账", True),
]


@unittest.skipUnless(_BASH and _BASH_PYTHON and shutil.which("git"),
                     "requires Git with a functional bash + python")
class EndorsementMentionTests(unittest.TestCase):
    def test_hook_and_health_check_matrix(self):
        mismatches = []
        rows = [_hook_row(sentence) for _name, sentence, _expected in _CASES]
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            hook_results = list(pool.map(_run_scan, rows))
        with tempfile.TemporaryDirectory(prefix="fix722-check18-") as temp:
            fixture = _Check18Fixture(temp)
            for (name, sentence, expected), hook_block in zip(_CASES, hook_results):
                with self.subTest(case=name):
                    entry = fixture.entry(sentence)
                    check18_block = entry["status"] == "FAIL"
                    if check18_block != expected or hook_block != expected:
                        mismatches.append((name, expected, check18_block,
                                           hook_block, entry["issues"]))
        self.assertEqual([], mismatches)


if __name__ == "__main__":
    unittest.main()
