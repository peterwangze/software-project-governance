"""Compare both production readings against their frozen, pre-consolidation definitions."""
import ast
import random
import sys
import unittest
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

import governance_readers as readers
import governance_store as store


# Verbatim reference functions from the last tree with independent definitions.
def markdown_table_cells(line):
    """Split a markdown table row while ignoring pipes inside inline code."""
    stripped = line.strip()
    if not stripped.startswith("|"):
        return []
    cells = []
    buf = []
    in_code = False
    i = 1 if stripped.startswith("|") else 0
    end = len(stripped) - 1 if stripped.endswith("|") else len(stripped)
    while i < end:
        ch = stripped[i]
        if ch == "`":
            in_code = not in_code
            buf.append(ch)
        elif ch == "|" and not in_code:
            cells.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def split_governance_table_row(line):
    """Split a Markdown table row while preserving pipes inside JSON cells.

    FIX-373: a ``"`` inside a code span is literal text and must NOT open
    the JSON-string state — an unguarded quote flipped ``in_string`` on,
    which in turn suppressed the code-span backtick toggle (backtick branch
    requires ``not in_string``), pinned the state to end-of-line and folded
    every remaining pipe (live: EVD-248 row folded 10 data cells -> 5).
    """
    parts = []
    current = []
    depth = 0
    in_string = False
    in_code_span = False
    escape = False

    for ch in line:
        if ch == "`" and not in_string:
            in_code_span = not in_code_span
            current.append(ch)
            continue

        if in_string:
            current.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue

        if ch == '"' and not in_code_span:
            in_string = True
            current.append(ch)
        elif ch in "{[":
            depth += 1
            current.append(ch)
        elif ch in "}]":
            if depth > 0:
                depth -= 1
            current.append(ch)
        elif ch == "|" and depth == 0 and not in_code_span:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)

    parts.append("".join(current))
    return parts


def governance_table_cells(line):
    cells = [p.strip() for p in split_governance_table_row(line.strip())]
    if cells and cells[0] == "":
        cells = cells[1:]
    if cells and cells[-1] == "":
        cells = cells[:-1]
    return cells


def _split_row(line: str):
    """Split a markdown table row ignoring pipes inside inline code spans.

    Same semantics as the engine's Check-14 splitter (code-span aware, no
    backslash-escape support): the leading/trailing empty parts of the
    ``| … |`` form are dropped and cell text is stripped.
    """
    stripped = line.strip()
    if not stripped.startswith("|"):
        return []
    cells = []
    buf = []
    in_code = False
    end = len(stripped) - 1 if stripped.endswith("|") else len(stripped)
    i = 1
    while i < end:
        ch = stripped[i]
        if ch == "`":
            in_code = not in_code
            buf.append(ch)
        elif ch == "|" and not in_code:
            cells.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


PROBE_PAYLOADS = [
    '平文',  # r0 01 平文
    '{"a": 1, "b": [1, 2]}',  # r0 02 完整 JSON（花括号与方括号成对）
    '{"a": 1',  # r0 03 未闭合的花括号（EVD-2461 的情形）
    '[1, 2',  # r0 04 未闭合的方括号
    '他说 "好',  # r0 05 落单的半角双引号
    '代码 `span',  # r0 06 落单的反引号
    '他说“好”',  # r0 07 全角引号
    '[1, 2]',  # r0 08 成对的方括号
    '甲 \\" 乙',  # r0 09 反斜杠转义后的半角引号
    '甲|乙',  # r0 10 格内裸竖线
    '甲\\|乙',  # r0 11 反斜杠转义的竖线（代码跨度之外）
    '"甲|乙"',  # r0 12 竖线在成对半角引号之内
    '{"k": "甲|乙"}',  # r0 13 竖线在花括号之内
    '`甲|乙`',  # r0 14 竖线在反引号代码跨度之内
    '多余的 ] 括号',  # r0 15 多余的右方括号（没有左括号）
    '多余的 } 括号',  # r0 16 多余的右花括号（没有左花括号）
    '["甲|乙", "丙|丁"]',  # r0 17 JSON 字符串数组，字符串里带竖线
    '甲｜乙',  # r0 18 全角竖线
    'C:\\path\\file" name',  # r0 19 Windows 路径后跟半角引号（反斜杠在引号前）
    '"a\\\\"',  # r0 20 字符串里转义的反斜杠之后闭合引号
    '`他说 "好` 之后',  # r0 21 代码跨度里的半角引号之后还有竖线格
    '{ 读数如下',  # r0 22 单个左花括号、后面紧跟叙述
    '[24] 注',  # r0 23 表格行形态的方括号加数字
    '（见下',  # r0 24 括号跨格：左括号在本格、右括号在下一格
    '`{"a": 1`',  # r1 A1 代码跨度里的落单左花括号
    '`{` 之后',  # r1 A2 代码跨度里的落单左花括号，后有叙述
    '`[1, 2` 之后',  # r1 A3 代码跨度里的落单左方括号，后有叙述
    '`\\{` 之后',  # r1 A4 代码跨度里反斜杠转义的左花括号
    '`{"a": 1`',  # r1 A5 代码跨度里的落单左花括号，跨度在末格
    '甲\\`乙` 丙',  # r1 B1 反斜杠之后的反引号（GFM 里是转义的反引号，不是跨度起点）
    '`他说 "好` 然后 "再',  # r1 B2 代码跨度里的半角引号闭合之后又有落单引号
    '前半 `未闭合',  # r1 C1 代码跨度跨格：本格开、下一格闭
    '} 然后 {',  # r1 D1 先右括号后左括号
    '{"a": 1} {',  # r1 D2 成对花括号之后再有一个左花括号
    '[ 然后 }',  # r1 H1 左方括号配右花括号（不配对）
    '然后 } 再',  # r1 H2 落单右花括号之后没有左括号
    '甲｜乙',  # r1 I1 全角竖线（U+FF5C）
    '`{"a": [1, 2]}`',  # r1 E1 完整 JSON 在代码跨度里
    '`{"k": "甲|乙"}`',  # r1 E2 JSON 字符串里的竖线，在代码跨度里
    '`` 之后',  # r1 F1 两个连续反引号（空跨度）
    '``` 之后',  # r1 F3 三个反引号
    '"甲`乙" 之后',  # P7, independently recorded in probe-design-r0.
]

EXAMPLE_A = '| EVD-1 | T-1 | EVD | p"a`b"q | x` | a1 | a2 | a3 | a4 | a5 | y` | b1 | b2 | b3 | b4 | b5 |'

EXAMPLE_B = '| EVD-1 | T-1 | 治理记录 | d | b | a | act | 2026-11-29 | G11 | x { |'


def rendered(cells):
    return "| " + " | ".join(cells) + " |"


def differential_rows():
    yield from ("", "   ", "|", "||", "|||", " |  |   ", " | abc", " text | unbordered  ",
                '| " |', "|\t\n", EXAMPLE_A, EXAMPLE_B)
    for value in PROBE_PAYLOADS:
        for count, target in ((10, 4), (10, 9), (5, 3)):
            cells = ["c" + str(i) for i in range(count)]
            cells[target] = value
            yield rendered(cells)
    randomizer = random.Random(582)
    alphabet = 'ab甲🔬｜｛｝ \t\n\\`"|{}[]'
    for _ in range(2000):
        value = "".join(randomizer.choices(alphabet, k=randomizer.randrange(80)))
        yield randomizer.choice((" |", "\t|", "", "|")) + value + randomizer.choice(("| ", "", "|\t"))


class LedgerRowSplitTests(unittest.TestCase):
    def test_public_readings_match_all_frozen_cells(self):
        for row in differential_rows():
            with self.subTest(row=row):
                self.assertEqual(split_governance_table_row(row), readers.split_governance_table_row(row))
                self.assertEqual(governance_table_cells(row), readers.governance_table_cells(row))
                self.assertEqual(markdown_table_cells(row), readers.markdown_table_cells(row))
                self.assertEqual(_split_row(row), store._split_row(row))

    def test_scan_matches_each_definition_and_its_events(self):
        scan_row = readers.scan_ledger_row
        for row in differential_rows():
            with self.subTest(row=row):
                scan = scan_row(row)
                self.assertEqual(split_governance_table_row(row), scan.readback_parts)
                self.assertEqual(governance_table_cells(row), scan.readback_cells)
                self.assertEqual(markdown_table_cells(row), scan.code_span_cells)
                self.assertEqual(_split_row(row), scan.code_span_cells)
                self.assertEqual(scan.consistent, scan.code_span_cells == scan.readback_cells)
                stripped = row.strip()
                if stripped.startswith("|") and stripped.endswith("|") and len(stripped) > 1:
                    self.assertEqual(scan.consistent, not scan.events)
        self.assertFalse(scan_row("|").consistent)
        self.assertFalse(scan_row("|").events)
        self.assertTrue(scan_row("||").consistent)

    def test_supported_paired_payloads_preserve_literal_text(self):
        for value in ('{"a": 1, "b": [1, 2]}', "[甲] 与 [乙]", "`a|b`", "｛半｜全｝"):
            cells = ["ID", value, "tail"]
            self.assertEqual(cells, readers.governance_table_cells(rendered(cells)))
            self.assertEqual(cells, store._split_row(rendered(cells)))

    def test_expected_and_unknown_width_classification(self):
        def row_with(changes):
            cells = ["c" + str(i) for i in range(10)]
            for index, value in changes.items():
                cells[index] = value
            return rendered(cells)

        for row, expected, unknown in (
            (row_with({3: "代码`span"}), "shared_code_span", "shared_code_span"),
            (row_with({9: "代码`span"}), "swallowed_border", "swallowed_border"),
            (EXAMPLE_B, "swallowed_border", "swallowed_border"),
            (row_with({3: "`a | b`", 9: "x {"}), "swallowed_border", "swallowed_border"),
            (row_with({3: "甲`乙", 7: "丙`丁"}), "shared_code_span", None),
            ("|", "missing_columns", "missing_columns"),
        ):
            scan = readers.scan_ledger_row(row)
            self.assertEqual(expected, readers.describe_row_disagreement(scan, expected_columns=10)["category"])
            if unknown is not None:
                self.assertEqual(unknown, readers.describe_row_disagreement(scan)["category"])
        closed = readers.scan_ledger_row(row_with({3: "甲`乙", 7: "丙`丁"}))
        sites = readers.describe_row_disagreement(closed, expected_columns=10)["cells"]
        self.assertEqual([4, 4], [s["index"] for s in sites])
        self.assertLess(sites[0]["offset"], sites[1]["offset"])

    def test_legal_inline_span_is_not_blamed_for_a_separate_fold(self):
        cells = ["ID", "`a|b`", "type", "甲`乙", "b", "c", "d", "丙`丁", "e", "f"]
        scan = readers.scan_ledger_row(rendered(cells))
        details = readers.describe_row_disagreement(scan, expected_columns=len(cells))
        self.assertEqual([4, 4], [site["index"] for site in details["cells"]])

    def test_unknown_width_reports_only_observable_boundaries(self):
        split_inputs = ["ID", "task", "type", "`one", "two`", "a", "b", "c", "d", "x {"]
        joined_inputs = split_inputs[:3] + ["`one | two`"] + split_inputs[5:]
        row = rendered(split_inputs)
        self.assertEqual(row, rendered(joined_inputs))
        scan = readers.scan_ledger_row(row)
        self.assertEqual("shared_code_span", readers.describe_row_disagreement(scan, expected_columns=10)["category"])
        self.assertEqual("swallowed_border", readers.describe_row_disagreement(scan, expected_columns=9)["category"])
        unknown = readers.describe_row_disagreement(scan)
        self.assertEqual("swallowed_border", unknown["category"])
        self.assertEqual(["{"], [site["char"] for site in unknown["cells"]])

        raw = rendered(["A | B", "C", "D", "E", "F"])
        self.assertEqual(raw, rendered(["A", "B | C", "D", "E", "F"]))
        scan = readers.scan_ledger_row(raw)
        facts = readers.describe_row_disagreement(scan, expected_columns=5)
        self.assertEqual("extra_columns", facts["category"])
        self.assertEqual([], facts["cells"])
        cuts = [end for _, end in scan.cell_ranges[:-1]]
        self.assertIn(raw.index("A | B") + 2, cuts)
        self.assertIn(raw.index("B | C") + 2, cuts)

    def test_equal_counts_do_not_hide_different_cells(self):
        facts = readers.describe_row_disagreement(readers.scan_ledger_row(EXAMPLE_A), expected_columns=10)
        self.assertEqual("both_directions", facts["category"])
        self.assertEqual((10, 10, 6, 6), (facts["separator_count"], facts["readback_count"],
                                         facts["hidden_separators"], facts["code_span_hidden_separators"]))
        self.assertEqual(list(range(4, 11)), facts["differing_cells"])
        self.assertFalse(facts["border_swallowed"])

    def test_nested_openers_use_offsets_in_the_trimmed_unicode_cell(self):
        scan = readers.scan_ledger_row(' \t| ID |    🔬中 { abc "x | after | x |   ')
        facts = readers.describe_row_disagreement(scan, column_names=("id", "basis", "actor", "date"))
        self.assertEqual("brace", facts["open_state"])
        self.assertEqual([(2, "basis", 3, "{"), (2, "basis", 9, '"')],
                         [(s["index"], s["column"], s["offset"], s["char"]) for s in facts["cells"]])
        self.assertTrue(facts["border_swallowed"])
        self.assertEqual(2, facts["hidden_separators"])

    def test_source_has_one_ledger_pipe_loop(self):
        owners = set()
        for module in ("governance_readers", "governance_store", "gate_consistency", "governance_write_shapes"):
            tree = ast.parse((INFRA / (module + ".py")).read_text(encoding="utf-8"))
            for fun in (node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)):
                for loop in (node for node in ast.walk(fun) if isinstance(node, (ast.For, ast.While))):
                    if any(isinstance(node, ast.Compare) and
                           any(isinstance(item, ast.Constant) and item.value == "|" for item in
                               [node.left, *node.comparators]) for node in ast.walk(loop)):
                        owners.add((module, fun.name))
        # plan_table_cells reads the plan grid, which has its own escaped-pipe grammar.
        self.assertEqual({("governance_readers", "scan_ledger_row"),
                          ("governance_readers", "plan_table_cells")}, owners)

    def test_store_imports_the_scanner_only_in_its_lazy_adapter(self):
        tree = ast.parse((INFRA / "governance_store.py").read_text(encoding="utf-8"))
        imports = [n for n in ast.walk(tree)
                   if (isinstance(n, ast.ImportFrom) and n.module == "governance_readers") or
                   (isinstance(n, ast.Import) and any(a.name == "governance_readers" for a in n.names))]
        self.assertEqual(1, len(imports))
        adapter = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_ledger_scan")
        self.assertIn(imports[0], list(ast.walk(adapter)))
