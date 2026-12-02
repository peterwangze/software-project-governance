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


class WriterRowValidationTests(unittest.TestCase):
    def refused(self, validator, *args):
        with self.assertRaises(store.StoreError) as refusal:
            validator(*args)
        result = refusal.exception.payload
        self.assertEqual("schema_violation", result["code"])
        return result

    def test_historical_cut_points_to_both_openers_and_refuses_before_any_file_write(self):
        import tempfile
        from tests.test_governance_store import _call_evidence, _make_governance_dir

        basis = '依据🔬读数（{"import_count": 177, "import_set_sha256": "ac8cc66e5bd50cd7）'
        with tempfile.TemporaryDirectory() as tmp:
            gov = _make_governance_dir(Path(tmp))
            def files():
                return {p.relative_to(gov): p.read_bytes() for p in gov.rglob("*") if p.is_file()}

            before = files()
            op = store.new_operation_id()
            for preview in (True, False):
                result = _call_evidence(gov, {"basis": basis}, operation_id=op, dry_run=preview)
                self.assertEqual(("schema_violation", "validation"), (result["code"], result["disposition"]))
                self.assertEqual(before, files())
                facts = result["details"]
                self.assertEqual(("row_split_disagreement", "evidence", 10, 10, 5, 5, 0, True, "brace"),
                                 tuple(facts[k] for k in ("cause_key", "ledger", "expected_columns",
                                       "separator_count", "readback_count", "hidden_separators",
                                       "code_span_hidden_separators", "border_swallowed", "open_state")))
                text = "事实依据：" + basis
                expected = [(5, "basis", "{", "U+007B", text.index("{")),
                            (5, "basis", '"', "U+0022", text.rindex('"'))]
                self.assertEqual(expected, [(c["index"], c["column"], c["char"], c["codepoint"], c["offset"])
                                            for c in facts["cells"]])
                for cell in facts["cells"]:
                    self.assertIn(cell["char"], cell["context"])
                    self.assertLessEqual(len(cell["context"]), 32)
                for word in ("读回折格", "落单", "basis", "U+007B"):
                    self.assertIn(word, result["cause"])
                self.assertIn("只把它包进反引号没有用", result["remedy"])
            self.assertEqual("succeeded", _call_evidence(gov, operation_id=op)["execution"])
            replay = _call_evidence(gov, operation_id=op)
            self.assertIs(replay.get("replayed"), True)
            self.assertEqual("ledger", replay["replay_source"])

    def test_two_equal_counts_cannot_hide_different_cells(self):
        for row, differing, hidden, code_hidden, border, words in (
            (EXAMPLE_A, list(range(4, 11)), 6, 6, False, ("格数相同", "文字不同", "两个方向")),
            (EXAMPLE_B, [10], 0, 0, True, ("末格", "行尾边框竖线")),
        ):
            with self.subTest(row=row):
                reply = self.refused(store._evidence_row_validator, row, "op")
                d = reply["details"]
                self.assertEqual((10, 10, differing, hidden, code_hidden, border),
                                 tuple(d[k] for k in ("separator_count", "readback_count", "differing_cells",
                                                        "hidden_separators", "code_span_hidden_separators",
                                                        "border_swallowed")))
                for word in words:
                    self.assertIn(word, reply["cause"])

    def test_quoted_pipe_openers_and_shared_code_spans_keep_their_actual_diagnoses(self):
        def failure(value, last=None):
            cells = ["X"] * 10
            cells[3] = value
            if last is not None:
                cells[-1] = last
            return self.refused(store._evidence_row_validator, rendered(cells), "op")

        for index in (2, 3, 4, 8, 18, 21, 24, 25, 26, 27, 30, 32, 33):
            with self.subTest(value=PROBE_PAYLOADS[index]):
                result = failure(PROBE_PAYLOADS[index])
                self.assertIn("读回折格", result["cause"])
                self.assertIn("补全配对", result["remedy"])
        for index in (11, 12, 16):
            result = failure(PROBE_PAYLOADS[index])
            self.assertRegex(result["detail"], r"^row has 1[12] columns, expected 10")
            self.assertIn("成对的", result["cause"])
            self.assertIn("把整段包进反引号", result["remedy"])
        self.assertIn("引号里的反引号", failure(PROBE_PAYLOADS[-1])["cause"])
        result = failure("甲`乙")
        self.assertIn("一起", result["cause"])
        self.assertIn("落单", result["cause"])
        self.assertTrue(result["details"]["border_swallowed"])
        result = failure("甲`乙", "丙`丁")
        self.assertEqual("separator_count_mismatch", result["details"]["cause_key"])
        self.assertNotIn("落单", result["cause"])
        self.assertEqual([4, 4], [p["index"] for p in result["details"]["cells"]])
        self.assertLess(result["details"]["cells"][0]["offset"], result["details"]["cells"][1]["offset"])
        self.assertIn("末格", failure("`普通 | 跨度`", "落单`")["cause"])

    def test_raw_pipe_location_requires_actual_input_boundaries(self):
        # Both sets render identical bytes; the writer still knows who supplied the pipe.
        a = ["DEC-1", "2026-11-30", "A | B", "C", "Z"]
        b = ["DEC-1", "2026-11-30", "A", "B | C", "Z"]
        self.assertEqual(rendered(a), rendered(b))
        for cells, index, column in ((a, 3, "决策人"), (b, 4, "决策内容")):
            for tail in ("Z", "Z {"):
                with self.subTest(column=column, tail=tail):
                    result = self.refused(store._render_decision_row, [*cells[:-1], tail])
                    self.assertIn("裸竖线", result["cause"])
                    pipes = [v for v in result["details"]["cells"] if v["char"] == "|"]
                    self.assertEqual([(index, column, 2, "U+007C")],
                                     [(p["index"], p["column"], p["offset"], p["codepoint"]) for p in pipes])
                    if tail.endswith("{"):
                        self.assertIn("补全末格的配对", result["remedy"])
                        brace = next(v for v in result["details"]["cells"] if v["char"] == "{")
                        self.assertEqual((6, "依据", 2), (brace["index"], brace["column"], brace["offset"]))
        row_only = self.refused(store._decision_row_validator, rendered(a), "op")
        self.assertEqual([], row_only["details"]["cells"])

    def test_closed_early_segment_and_open_tail_have_distinct_remedies(self):
        for content in ("paired [a|b] in description", " ".join(["[a|b]"] * 9)):
            with self.subTest(content=content):
                cells = ["DEC-9", "2026-09-01", "actor", content, "tail {"]
                result = self.refused(store._render_decision_row, cells)
                facts = result["details"]
                self.assertTrue(result["detail"].startswith(
                    f"row has {facts['separator_count']} columns, expected 5"))
                self.assertIn("成对", result["cause"])
                self.assertIn("U+007B", result["cause"])
                self.assertIn("依据", result["cause"])
                self.assertNotIn("U+005B） 落单", result["cause"])
                self.assertIn("全角", result["remedy"])
                self.assertIn("补全配对", result["remedy"])

    def test_equal_width_border_reports_only_raw_pipes_in_the_source_arguments(self):
        first = ["DEC-9", "2026-09-01", "actor`A", "B` | RAW", "tail {"]
        second = ["DEC-9", "2026-09-01", "actor`A | B`", "RAW", "tail {"]
        self.assertEqual(rendered(first), rendered(second))
        for origin, raw in ((first, True), (second, False), (None, False)):
            with self.subTest(origin=origin):
                if origin is None:
                    result = self.refused(store._decision_row_validator, rendered(first), "op")
                else:
                    result = self.refused(store._render_decision_row, origin)
                facts = result["details"]
                self.assertEqual((5, 5, True), (facts["separator_count"], facts["readback_count"],
                                                facts["border_swallowed"]))
                self.assertEqual(raw, "裸竖线" in result["cause"])
                self.assertEqual(raw, "裸竖线" in result["remedy"])
                if raw:
                    self.assertIn("全角 ｜", result["remedy"])
                    self.assertIn("反引号", result["remedy"])
                    self.assertTrue(any(p["char"] == "|" and p["column"] == "决策内容" and p["offset"] == 3
                                        for p in facts["cells"]))

    def test_supported_rows_keep_every_cell_and_share_one_validator(self):
        for value in ('{"a":[1,2]}', '"q"', "[a] [b]", "`a|b`", "｛a｜b｝"):
            cells = ["x"] * 9 + [value]
            self.assertEqual(cells, readers.governance_table_cells(store._render_evidence_row(cells)))
        self.assertEqual(store.EVIDENCE_COLUMNS, len(store.EVIDENCE_COLUMN_NAMES))
        self.assertEqual(store.DEC_COLUMNS, len(store.DECISION_COLUMN_NAMES))
        tree = ast.parse((INFRA / "governance_store.py").read_text(encoding="utf8"))
        callers = {f.name for f in tree.body if isinstance(f, ast.FunctionDef) and any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_validate_row_shape"
            for n in ast.walk(f))}
        self.assertLessEqual({"_render_evidence_row", "_evidence_row_validator",
                              "_render_decision_row", "_decision_row_validator"}, callers)


    def test_decision_content_refused_in_preview_and_write_on_both_authorities(self):
        import tempfile
        from tests.test_decision_migration import MigrationWorld

        for activate_json in (False, True):
            with self.subTest(json_authority=activate_json), tempfile.TemporaryDirectory() as tmp:
                world = MigrationWorld(Path(tmp))
                if activate_json:
                    _, activated = world.cutover()
                    self.assertEqual("JSON_ACTIVE", activated["state"])
                before = {p: p.read_bytes() for p in world.gov.rglob("*") if p.is_file()}
                op = store.new_operation_id()
                for content, codepoint in (("内容 {", "U+007B"), ("内容 [", "U+005B"), ('内容 "', "U+0022")):
                    for preview in (True, False):
                        reply = world.append(content, operation_id=op, dry_run=preview)
                        self.assertEqual(("schema_violation", "validation"), (reply["code"], reply["disposition"]))
                        facts = reply["details"]
                        self.assertEqual("decision", facts["ledger"])
                        self.assertEqual((4, "决策内容", 3, codepoint),
                                         tuple(facts["cells"][0][k] for k in ("index", "column", "offset", "codepoint")))
                        self.assertEqual(before, {p: p.read_bytes() for p in world.gov.rglob("*") if p.is_file()})
                corrected = world.append('完整 {"规则":[1]}，`甲|乙`', operation_id=op)
                self.assertEqual("ok", corrected["code"])
                self.assertFalse(corrected.get("replayed"), corrected)
                replay = world.append('完整 {"规则":[1]}，`甲|乙`', operation_id=op)
                self.assertIs(replay["replayed"], True)
                self.assertIn('完整 {"规则":[1]}，`甲|乙`', world.md_text())

    def test_paired_final_evidence_cells_round_trip_on_disk(self):
        import tempfile
        from tests.test_governance_store import _call_evidence, _make_governance_dir

        with tempfile.TemporaryDirectory() as tmp:
            gov = _make_governance_dir(Path(tmp))
            for value in ('x {y}', '"q"', '`c`', '{"条目":[1,2]}', '`a|b`', '｛a｜b｝'):
                reply = _call_evidence(gov, {"conclusion": value}, operation_id=store.new_operation_id())
                self.assertEqual("ok", reply["code"], reply)
                line = (gov / "evidence-log.md").read_text(encoding="utf8").splitlines()[-1]
                self.assertEqual(markdown_table_cells(line), readers.governance_table_cells(line))
                self.assertEqual(value, readers.governance_table_cells(line)[-1])

    def test_exported_ledger_columns_have_one_production_definition(self):
        for name in ("EVIDENCE_COLUMN_NAMES", "DECISION_COLUMN_NAMES"):
            self.assertIn(name, store.__all__)
            fields = getattr(store, name)
            definitions = []
            for path in INFRA.rglob("*.py"):
                if "tests" in path.relative_to(INFRA).parts:
                    continue
                source = path.read_text(encoding="utf-8")
                if not all(field in source for field in fields):
                    continue
                for node in ast.walk(ast.parse(source, filename=str(path))):
                    if isinstance(node, ast.Tuple) and all(isinstance(part, ast.Constant) for part in node.elts):
                        if tuple(part.value for part in node.elts) == fields:
                            definitions.append(path.relative_to(INFRA).as_posix())
            self.assertEqual(["governance_store.py"], definitions)


class WriteGuardLedgerRowsTests(unittest.TestCase):
    def inspect(self, governance_dir):
        from unittest.mock import patch
        import verify_workflow as workflow

        with patch.object(workflow, "GOVERNANCE_DIR", governance_dir), patch.object(
                workflow, "SAMPLE_PATH", governance_dir / "plan-tracker.md"):
            return workflow.check_governance_write_shapes(persist_state=False)

    def test_hot_rows_only_all_families_and_real_closing_border(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            gov = Path(tmp)
            (gov / "archive").mkdir()
            (gov / "archive" / "evidence-log.md").write_text(EXAMPLE_B, encoding="utf8")
            self.assertEqual({"status": "SKIPPED", "issues": []}, self.inspect(gov)["ledger_rows"])
            tail = '| OTHER-9 | pre `one | two` | x { |'
            (gov / "evidence-log.md").write_text("\n".join((
                "heading", "| SHORT | consistent |", "  | EVD-7 | 证据 { | x | y |",
                EXAMPLE_A, tail)), encoding="utf8")
            # This approved template contains a real 11-column placeholder decision row.
            template = INFRA.parent / "core/templates/decision-log.md"
            (gov / "decision-log.md").write_bytes(template.read_bytes() + "\n| DEC-42 | a [ | z |\n".encode())
            before = {p: p.read_bytes() for p in gov.rglob("*") if p.is_file()}
            result = self.inspect(gov)["ledger_rows"]
            self.assertEqual(before, {p: p.read_bytes() for p in gov.rglob("*") if p.is_file()})
            self.assertEqual("PASS", result["status"])
            issues = result["issues"]
            self.assertEqual(["EVD-7", "EVD-1", "OTHER-9", "DEC-42"], [v["task_id"] for v in issues])
            self.assertEqual([3, 4, 5], [v["line"] for v in issues[:3]])
            self.assertEqual(".governance/decision-log.md", issues[-1]["file"])
            for issue in issues:
                self.assertEqual("ledger_row_split_disagreement", issue["type"])
                self.assertNotIn("存量", issue["detail"])
                self.assertIn("原行不改", issue["expected"])
                self.assertNotRegex(issue["expected"], r"\d+\s*格")
            self.assertIn("读回折格", issues[0]["detail"])
            self.assertIn("U+007B", issues[0]["detail"])
            self.assertIn("格数相同", issues[1]["detail"])
            self.assertIn("文字不同", issues[1]["detail"])
            self.assertIn("行尾边框竖线", issues[2]["detail"])
            self.assertIn("x { |", issues[2]["detail"])
            self.assertNotIn("跨格", issues[2]["detail"])

    def test_unreadable_sources_do_not_hide_the_other_ledger(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            gov = Path(tmp)
            (gov / "decision-log.md").write_bytes(b"\xff")
            result = self.inspect(gov)
            self.assertEqual(["ledger_rows_unreadable"], [i["type"] for i in result["ledger_rows"]["issues"]])
            self.assertEqual("PASS", result["ledger_rows"]["status"])
            (gov / "decision-log.md").write_text("| DEC-8 | x { |", encoding="utf8")
            (gov / "evidence-log.md").write_bytes(b"\xff")
            result = self.inspect(gov)
            self.assertEqual("FAIL", result["evidence_log"]["status"])
            self.assertEqual(["ledger_rows_unreadable", "ledger_row_split_disagreement"],
                             [i["type"] for i in result["ledger_rows"]["issues"]])

    def test_mixed_readback_states_do_not_blame_an_earlier_closed_character(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            gov = Path(tmp)
            row = '| DEC-8 | paired [a|b] | tail { |'
            (gov / "decision-log.md").write_text(row, encoding="utf8")
            detail = self.inspect(gov)["ledger_rows"]["issues"][0]["detail"]
            self.assertIn("U+005B", detail)
            self.assertIn("U+007B", detail)
            self.assertIn("tail { |", detail)
            self.assertNotIn("决策内容", detail)

    def test_guard_uses_the_scanner_only_in_its_lazy_face(self):
        tree = ast.parse((INFRA / "governance_write_shapes.py").read_text(encoding="utf8"))
        imports = [n for n in ast.walk(tree) if (isinstance(n, ast.ImportFrom) and n.module == "governance_readers")
                   or (isinstance(n, ast.Import) and any(a.name == "governance_readers" for a in n.names))]
        face = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_ledger_rows_face")
        self.assertEqual(1, len(imports))
        self.assertIn(imports[0], list(ast.walk(face)))

    def test_public_cli_reports_disclosures_on_pass_and_keeps_other_failures(self):
        import subprocess
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gov = root / ".governance"
            gov.mkdir()
            text = EXAMPLE_A + "\n" + EXAMPLE_B + "\n| EVD-9 | a { | tail |\n"
            ledger = gov / "evidence-log.md"
            ledger.write_bytes(text.encode())
            command = [sys.executable, "-I", "-B", "-X", "utf8", str(INFRA / "verify_workflow.py"),
                       "--project-root", str(root), "governance-write-guard"]
            for rc in (0, 1):
                if rc:
                    (gov / "execution-packets.json").write_bytes(b"{broken")
                result = subprocess.run(command, capture_output=True)
                stdout = result.stdout.decode("utf8")
                self.assertEqual(rc, result.returncode, (stdout, result.stderr))
                self.assertIn("台账行两种读法不一致 3 条", stdout)
                self.assertIn("L2 EVD-1", stdout)
                result_line = next(line for line in stdout.splitlines() if line.startswith("Result:"))
                self.assertIn("FAIL" if rc else "0 FAIL issue(s)", result_line)
                self.assertEqual(text.encode(), ledger.read_bytes())

    def test_readback_explains_the_opener_that_hid_a_separator_without_a_final_border(self):
        import tempfile

        rows = [
            "| DEC-802 | release { | unfinished description | final basis",
            "| DEC-803 | release {a|b} | final basis",
            "| DEC-804 | release { | unfinished description | final basis |",
            "| DEC-805 | release {a|b} | final basis {",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "decision-log.md"
            ledger.write_text("\n".join(rows), encoding="utf8")
            issues = self.inspect(ledger.parent)["ledger_rows"]["issues"]
            open_span, paired, open_border, later_opener = [issue["detail"] for issue in issues]
            self.assertIn("未闭合", open_span)
            self.assertIn("U+007B", open_span)
            self.assertNotIn("成对", open_span)
            self.assertNotIn("行尾边框竖线并入末格", open_span)
            self.assertIn("成对", paired)
            self.assertIn("未闭合", open_border)
            self.assertIn("行尾边框", open_border)
            self.assertIn("成对", later_opener)


class CheckFiveLedgerRowTests(unittest.TestCase):
    def test_bound_evidence_diagnostics_and_historical_layouts(self):
        import tempfile
        from tests.test_verify_workflow import _format_issues

        evidence = [
            "| EVD-2461 | T | type | description | partial { | path | actor | 2025-01-01 | G1 | done |",
            EXAMPLE_A.replace("EVD-1", "EVD-2", 1),
            EXAMPLE_B.replace("EVD-1", "EVD-3", 1),
            "| EVD-4 | T | type | d | b | who | 2025-01-01 | G1 | done",
            "| EVD-5 | T | type | d | b | path | actor | date |",
            "| REVIEW-X | T | type | d | ignored { | path | actor | date | G1 | done |",
            "| EVD-7 | T | type | d | b | | actor | 2025-01-01 | G1 | done |",
            '| EVD-8 | T | type | d | "a|b" | path | actor | 2025-01-01 | G1 | done |',
            '| EVD-9 | T | type | d | "mark`end" | path | actor | 2025-01-01 | G1 | done |',
            "| EVD-10 | release { | unfinished description | final basis",
            "| EVD-11 | pair [a|b] | tail { | final basis",
            "| EVD-12 | pair [a|b] | tail {",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            issues = _format_issues(tmp, "\n".join(evidence))
        by_id = {issue.partition(":")[0]: issue for issue in issues}
        self.assertEqual(len(issues), len(by_id))
        self.assertEqual(set(by_id), {"EVD-2461", "EVD-2", "EVD-3", "EVD-5", "EVD-7", "EVD-8", "EVD-9", "EVD-10", "EVD-11", "EVD-12"})
        expected = {
            "EVD-2461": ("row folds on read-back", "10 cells by separator count read as 5", "cell 5", "U+007B", "5 separators"),
            "EVD-2": ("row reads back differently", "both readings give 10 cells", "cells 4-10 differ"),
            "EVD-3": ("row reads back differently", "both readings give 10 cells", "border", "cell 10", "U+007B"),
            "EVD-8": ("row folds on read-back", "11 cells by separator count read as 10", "cell 5", "U+0022"),
            "EVD-9": ("row folds by separator count", "5 cells by separator count read as 10", "cell 5", "U+0060"),
        }
        expected.update({
            "EVD-10": ("4 cells by separator count read as 2", "cell 2", "unpaired", "U+007B", "2 separators"),
            "EVD-11": ("row folds on read-back", "cell 2", "U+005B", "cell 4", "unpaired", "U+007B"),
            "EVD-12": ("row folds on read-back", "cell 2", "U+005B"),
        })
        for key, parts in expected.items():
            with self.subTest(key=key):
                for part in parts:
                    self.assertIn(part, by_id[key])
                self.assertTrue(by_id[key].endswith("; append-only ledger, see DEC-450"))
        self.assertNotIn("unpaired", by_id["EVD-8"])
        self.assertNotIn("that hides 2 separators", by_id["EVD-11"])
        self.assertNotIn("that hides 1 separator", by_id["EVD-12"])
        self.assertEqual(by_id["EVD-5"], "EVD-5: only 8 data fields (expected ≥9)")
        self.assertIn("Location", by_id["EVD-7"])

    def test_direct_caller_without_new_reader_retains_short_row_issue(self):
        import re
        import tempfile
        from gate_consistency import check_protocol_compliance
        from task_priority import read_task_rows

        with tempfile.TemporaryDirectory() as tmp:
            gov = Path(tmp)
            plan = gov / "plan-tracker.md"
            plan.write_text("# Plan", encoding="utf8")
            (gov / "evidence-log.md").write_text("| EVD-1 | t | type | desc | { | a | b | c | d | e |", encoding="utf8")
            for optional in ({}, {"scan_ledger_row": None}):
                with self.subTest(optional=optional):
                    issues = check_protocol_compliance(
                        governance_dir=gov, plan_path=plan, date_shape=re.compile(r"\d{4}-\d{2}-\d{2}"),
                        governance_table_cells=readers.governance_table_cells, status_is_terminal_cell=lambda _: False,
                        read_task_rows=read_task_rows, **optional,
                    )
                    self.assertEqual(issues["evidence_format"], ["EVD-1: only 5 data fields (expected ≥9)"])
