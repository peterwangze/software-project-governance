"""S18-A: control-character admission and read-side reporting on isolated hot files."""
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

import evidence_body
import governance_store as gs
import ledger_identifiers as identifiers
from resolve_entry import read_active_version
from tests.test_governance_store import BASIS, DESCRIPTION, _call_evidence, _make_governance_dir, _payload
from tests.test_decision_migration import MigrationWorld


# Independent specification, including DEL (U+007F) in the 33-character range.
CODEPOINTS = (set(range(32)) - {9, 10} | set(range(127, 160)) | {0x2028, 0x2029, 0xFEFF}
              | set(range(0x202A, 0x202F)) | set(range(0x2066, 0x206A)))
LEGACY = (11, 12, 28, 29, 30, 133, 0x2028, 0x2029)
ALLOWED = "ab\t\u00a0\u200b👩\u200d💻｜cd"


class StoreFixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.gov = _make_governance_dir(self.root, archive=False)

    def decision(self, **fields):
        return gs.decision_append(**({"decider": "Coordinator", "content": "sample",
                                      "basis": "fixture", "governance_dir": self.gov} | fields))

    def assert_refusal(self, filename, call, count=1):
        target = self.gov / filename
        before = target.read_bytes()
        result = call()
        self.assertIs(result.get("error"), True, result)
        self.assertEqual(result["code"], "control_character", result)
        self.assertEqual(result["disposition"], "validation")
        self.assertEqual(target.read_bytes(), before)
        self.assertFalse((self.gov / gs.LEDGER_FILE_NAME).exists())
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(gs._emit(result), 2)
        payload = json.loads(out.getvalue())
        for key in ("detail", "cause"):
            self.assertIsInstance(payload[key], str)
            self.assertNotIn(payload[key].strip(), {"", "True"})
            self.assertFalse(CODEPOINTS.intersection(map(ord, payload[key])), key)
        self.assertEqual(payload["remedy"], "路径用正斜杠；不要在内容里放转义序列")
        self.assertFalse(CODEPOINTS.intersection(map(ord, out.getvalue())))
        details = payload["details"]
        self.assertEqual(details["occurrence_count"], count)
        self.assertEqual(len(details["occurrences"]), min(20, count))
        for occurrence in details["occurrences"]:
            self.assertTrue({"where", "line", "col", "codepoint", "context"} <= occurrence.keys())
            self.assertEqual(occurrence["line"], 1)
            self.assertGreaterEqual(occurrence["col"], 1)
            self.assertFalse(CODEPOINTS.intersection(map(ord, occurrence["context"])))
        return details


class EvidenceFamilyTests(StoreFixture):
    def test_each_cell_param_refused_zero_write(self):  # E1
        for key in ("evd_type", "description", "basis", "artifacts", "actor", "gate", "conclusion"):
            with self.subTest(key=key):
                fields = {key: _payload()[key] + " X\aY"}
                self.assert_refusal("evidence-log.md", lambda: _call_evidence(self.gov, fields))
        fields = {"description": DESCRIPTION + " x\ay", "basis": BASIS + " x\ay"}
        details = self.assert_refusal("evidence-log.md", lambda: _call_evidence(self.gov, fields), 2)
        self.assertEqual([o["where"] for o in details["occurrences"]], ["evidence cell[3]", "evidence cell[4]"])

    def test_date_param_still_refused_by_date_rule(self):  # E2
        self.assertEqual(_call_evidence(self.gov, {"date": "2026-11-\a30"})["code"], "schema_violation")


class DecisionFamilyTests(StoreFixture):
    def test_cells_refused(self):  # E3
        for key, ch in (("decider", "\a"), ("content", "\a"), ("basis", "\a"), ("content", "\u202e")):
            with self.subTest(key=key, ch=ch):
                self.assert_refusal("decision-log.md", lambda: self.decision(**{key: "a" + ch + "b"}))
        with self.assertRaises(gs.StoreError) as error:
            gs._build_decision_row(dec_id="DEC-1", date_str="2026-11-30", decider="fixture",
                                   content="a\ab", basis="test", op_id=gs.new_operation_id())
        self.assertEqual(error.exception.payload["code"], "control_character")
        before = (self.gov / "decision-log.md").read_bytes()
        out = io.StringIO()
        with redirect_stdout(out):
            rc = gs.main(["--project-root", str(self.root), "decision-append", "--decider", "test",
                          "--content", "a\ab"])
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(out.getvalue())["code"], "control_character")
        self.assertEqual((self.gov / "decision-log.md").read_bytes(), before)
        self.assertFalse((self.gov / gs.LEDGER_FILE_NAME).exists())

    def test_windows_path_with_backslashes_stays_literal(self):  # E4
        path = r"D:\a\b\new.txt"
        target = self.gov / "decision-log.md"
        before = target.read_bytes()
        out = io.StringIO()
        with redirect_stdout(out):
            rc = gs.main(["--project-root", str(self.root), "decision-append",
                          "--decider", "test", "--content", path])
        self.assertEqual(rc, 0, out.getvalue())
        self.assertEqual(json.loads(out.getvalue())["code"], "ok")
        after = target.read_bytes()
        self.assertTrue(after.startswith(before))
        added = after[len(before):]
        self.assertEqual(len(added.decode("utf-8").splitlines()), 1)
        self.assertIn(path.encode(), added)
        self.assertNotIn(b"\x07", added)
        self.assertNotIn(b"\x08", added)

    def test_occurrence_cap_and_neutral_context(self):  # E14
        value = "0123456789\u202e" + "\a" * 22 + "abcdefghij"
        details = self.assert_refusal("decision-log.md", lambda: self.decision(content=value), 23)
        self.assertEqual(details["cause_key"], "bidi")
        hits = details["occurrences"]
        self.assertEqual([hit["col"] for hit in hits], list(range(11, 31)))
        self.assertEqual(hits[0]["codepoint"], "U+202E")
        self.assertEqual(hits[0]["where"], "decision cell[3]")
        self.assertEqual(hits[0]["context"], "23456789U+202E" + "U+0007" * 8)


class LocksFamilyTests(StoreFixture):
    def test_reason_refused_zero_write(self):  # E5
        args = dict(task_id="FIX-100", governance_dir=self.gov, reason="x\ay")
        calls = (
            lambda: gs.locks_extend(files=["docs/a.md"], ttl_seconds=7200, **args),
            lambda: gs.locks_amend(add_file="docs/b.md", expected_new=True, **args),
            lambda: gs.locks_amend(ttl_seconds=7200, **args),
            lambda: gs.locks_amend(task_id="FIX-100", governance_dir=self.gov, reason="add doc",
                                   add_file="docs/\a.md", expected_new=True),
        )
        for index, call in enumerate(calls):
            with self.subTest(case=index):
                self.assert_refusal("agent-locks.json", call)


class StructuredFactFamilyTests(StoreFixture):
    def test_decoded_json_values_refused(self):  # E6
        for ch in ("\a", "\u202e"):
            for via_review in (False, True):
                with self.subTest(character=ord(ch), via_review=via_review):
                    commands = [{"cmd": "test", "exit_code": 0, "summary": "输出" + ch + "摘要"}]
                    basis = "事实依据：fixture；结构化事实：" + json.dumps({"commands": commands}, ensure_ascii=True)
                    fields = {"basis": basis}
                    review_ids = []
                    if via_review:
                        review_ids = ["REVIEW-FEAT-046-R0"]
                    else:
                        fields.update(task_id="AUDIT-165", evd_type="验收", artifacts="docs/research.md")
                    facts = {"files_changed": ["src/a"], "diff_summary": "reviewed change",
                             "review": {"reviewer": "Independent reviewer", "conclusion": "APPROVED",
                                        "records": [{"id": item} for item in review_ids]},
                             "git": {"tree": "a" * 40, "commit": None, "base": "b" * 40}}
                    with patch("review_record.derive_review_facts", return_value=facts):
                        details = self.assert_refusal("evidence-log.md", lambda: _call_evidence(
                            self.gov, fields, review_records=review_ids))
                    self.assertEqual(details["occurrences"][0]["codepoint"], f"U+{ord(ch):04X}")

    def test_backslash_a_in_json_is_malformed_not_decoded(self):  # E7
        basis = r'事实依据：fixture；结构化事实：{"commands":[{"summary":"a\ab"}]}'
        result = _call_evidence(self.gov, {"basis": basis}, review_records=["REVIEW-FEAT-046-R0"])
        self.assertEqual(result["code"], "schema_violation")
        self.assertIn("JSON 解析失败", result["detail"])


class ReadScanFamilyTests(StoreFixture):
    def scan(self, text):
        (self.gov / "plan-tracker.md").write_bytes(text.encode("utf-8"))
        return identifiers._scan_unicode_line_separators(governance_dir=self.gov)

    def test_bel_reported_with_position(self):  # E8
        issue, = self.scan("ab\nc\ad\n")
        self.assertEqual((issue["line"], issue["col"], issue["type"], issue["severity"]),
                         (2, 2, "forbidden_character", "WARN"))
        self.assertIn("U+0007", issue["detail"])

    def test_bidi_lone_cr_and_midfile_bom_reported(self):  # E9
        issues = self.scan("x\u202e\r\ufeffz")
        self.assertEqual([i["col"] for i in issues], [2, 3, 4])
        for code, issue in zip(("U+202E", "U+000D", "U+FEFF"), issues):
            self.assertEqual(issue["line"], 1)
            self.assertIn(code, issue["detail"])

    def test_leading_bom_and_crlf_not_reported(self):  # E10
        self.assertEqual(self.scan("\ufeffab\r\ncd\r\n"), [])
        found, = self.scan("\ufeffab\r\nc\v")
        self.assertEqual((found["line"], found["col"]), (2, 2))

    def test_only_one_file_signature_is_removed(self):
        found, = self.scan("\ufeff\ufeffok")
        self.assertEqual((found["line"], found["col"]), (1, 1))
        self.assertIn("U+FEFF", found["detail"])

    def test_invalid_utf8_propagates_decode_error(self):
        content = b"valid\n\xfftail"
        (self.gov / "plan-tracker.md").write_bytes(content)
        with self.assertRaises(UnicodeDecodeError) as raised:
            identifiers._scan_unicode_line_separators(governance_dir=self.gov)
        self.assertEqual(raised.exception.object, content)
        self.assertEqual((raised.exception.start, raised.exception.end), (6, 7))

    def test_legacy_eight_unchanged(self):  # E11
        for code in LEGACY:
            with self.subTest(code=code):
                self.assertEqual(self.scan("x" + chr(code) + "x"), [{
                    "type": "unicode_line_separator", "severity": "WARN", "file": ".governance/plan-tracker.md",
                    "line": 1, "col": 2, "detail": f"U+{code:04X} line/segment separator in hot file "
                                                  "(breaks splitlines-style parsing; EVD-890 class)",
                }])
        self.assertEqual([i["col"] for i in self.scan("\v\f\v")], [1, 3, 2])

    def test_new_findings_follow_legacy_findings(self):
        self.assertEqual([i["col"] for i in self.scan("\a\v\f\v")], [2, 4, 3, 1])

    def test_allowed_characters_pass(self):  # E12
        self.assertEqual(self.scan(ALLOWED + "✅ 完成"), [])
        self.assertEqual(self.decision(content=ALLOWED)["code"], "ok")
        target = self.gov / "evidence-log.md"
        before = target.read_bytes()
        out = io.StringIO()
        with redirect_stdout(out):
            rc = gs.main(["--project-root", str(self.root), "evidence-append", "--task", "FEAT-046",
                          "--type", "产品代码", "--description", DESCRIPTION, "--basis", BASIS,
                          "--artifacts", ALLOWED])
        self.assertEqual(rc, 0, out.getvalue())
        self.assertEqual(json.loads(out.getvalue())["code"], "ok")
        after = target.read_bytes()
        self.assertTrue(after.startswith(before))
        row, = after[len(before):].decode("utf-8").splitlines()
        cells = gs._split_row(row)
        self.assertEqual(len(cells), gs.EVIDENCE_COLUMNS)
        self.assertEqual((cells[5], cells[9]), (ALLOWED, "✅ 完成"))
        self.assertEqual(identifiers._scan_unicode_line_separators(governance_dir=self.gov), [])


class TableAgreementTests(StoreFixture):
    def test_reader_scans_all_seventy_five_codepoints(self):  # E13
        self.assertEqual(len(CODEPOINTS), 75)
        self.assertEqual(identifiers.FORBIDDEN_CHARACTERS, frozenset(CODEPOINTS))
        for cp in sorted(CODEPOINTS):
            with self.subTest(cp=cp):
                (self.gov / "plan-tracker.md").write_bytes(("x" + chr(cp) + "x").encode("utf-8"))
                found, = identifiers._scan_unicode_line_separators(governance_dir=self.gov)
                self.assertIn(f"U+{cp:04X}", found["detail"])
                self.assertEqual(found["col"], 2)

    def test_writer_and_scanner_share_one_table(self):  # E13
        self.assertIs(gs.FORBIDDEN_CHARACTERS, identifiers.FORBIDDEN_CHARACTERS)
        for cp in sorted(CODEPOINTS):
            with self.subTest(cp=cp):
                result = self.decision(content="x" + chr(cp) + "x", dry_run=True)
                self.assertEqual(result["code"], "schema_violation" if cp == 13 else "control_character")


class WriterAdmissionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        root = Path(directory.name)
        cls.markdown = root / "md"
        _make_governance_dir(cls.markdown)
        cls.json_root = root / "json"
        world = MigrationWorld(cls.json_root)
        world.cutover()
        assert world.authority()["state"] == "JSON_ACTIVE"

    def fresh(self, medium):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name) / "project"
        shutil.copytree(self.json_root if medium == "json" else self.markdown, root,
                        ignore=shutil.ignore_patterns(gs.LOCK_DIR_NAME))
        self.assertFalse((root / ".governance" / gs.LOCK_DIR_NAME).exists())
        return root

    @staticmethod
    def snapshot(root):
        return {p.relative_to(root): ("dir",) if p.is_dir() else
                ("file", p.stat().st_size, hashlib.sha256(p.read_bytes()).digest()) for p in root.rglob("*")}

    def invoke(self, root, args):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = gs.main(["--project-root", str(root), *args])
        return rc, json.loads(out.getvalue())

    def rejected(self, root, args, expected="control_character"):
        before = self.snapshot(root)
        rc, result = self.invoke(root, args)
        self.assertEqual((rc, result["code"]), (2, expected), result)
        self.assertEqual(self.snapshot(root), before)
        return result

    @staticmethod
    def decision(basis, content="note"):
        return ["decision-append", "--decider", "op", "--content", content, "--basis", basis]

    @staticmethod
    def evidence(basis, kind="验收"):
        return ["evidence-append", "--task", "AUDIT-165", "--type", kind, "--description", DESCRIPTION,
                "--basis", basis, "--artifacts", "docs/research.md"]

    def test_original_decision_basis_positions_and_aggregation(self):
        for medium in ("md", "json"):
            for mode in ([], ["--dry-run"]):
                for basis, column in (("\x85basis", 1), ("\u2028basis", 1), ("basis\x85", 6)):
                    with self.subTest(medium=medium, mode=mode, basis=basis):
                        result = self.rejected(self.fresh(medium), self.decision(basis, "a\ab") + mode)
                        details = result["details"]
                        self.assertEqual(details["occurrence_count"], 2)
                        self.assertEqual([(h["where"], h["col"], h["codepoint"]) for h in details["occurrences"]],
                                         [("decision cell[3]", 2, "U+0007"),
                                          ("decision cell[4]", column, f"U+{ord(basis[column-1]):04X}")])

    def test_lock_path_checked_before_normalization(self):
        for value in ("\x85docs/a", "docs/a\u2028", "\vdocs/a\x85", "\v\x85"):
            with self.subTest(path=value):
                args = ["locks-amend", "--task", "FIX-100", "--reason", "ok", "--add-file", value, "--expected-new"]
                result = self.rejected(self.fresh("md"), args)
                hits = result["details"]["occurrences"]
                self.assertEqual([(h["where"], h["col"]) for h in hits],
                                 [("--add-file", n) for n,c in enumerate(value, 1) if ord(c) in CODEPOINTS])

    def test_structured_facts_after_malformed_object(self):
        broken = "事实依据：fixture；结构化事实：{broken} "
        safe = '结构化事实：{"summary":"ok"}'
        for medium, command in (("md", self.evidence), ("md", self.decision), ("json", self.decision)):
            for mode in ([], ["--dry-run"]):
                for value, expected in ((broken + r'结构化事实：{"s":"x\u0007y"}', "U+0007"),
                                        (broken * 2 + r'结构化事实：{"k":[{"x\u202ey":1}]}', "U+202E")):
                    with self.subTest(medium=medium, command=command.__name__, mode=mode, value=value):
                        result = self.rejected(self.fresh(medium), command(value) + mode)
                        hit, = result["details"]["occurrences"]
                        self.assertEqual(hit["codepoint"], expected)
                        self.assertIn(".json", hit["where"])
            for value in (broken + safe, '结构化事实：{"s":"普通结构化事实：文字"}', "结尾结构化事实：", r"普通\u0007文字"):
                with self.subTest(medium=medium, command=command.__name__, value=value):
                    rc, result = self.invoke(self.fresh(medium), command(value) + ["--dry-run"])
                    self.assertEqual((rc, result["code"]), (0, "ok"))

    def test_first_refusal_does_not_construct_target_lock(self):
        for medium, command in (("md", self.evidence), ("md", self.decision), ("json", self.decision)):
            with self.subTest(medium=medium, command=command.__name__):
                root = self.fresh(medium)
                with patch.object(gs, "_TargetLock", side_effect=AssertionError("constructed target lock")):
                    self.rejected(root, command("x\ay"))

    def test_legacy_decision_whitespace(self):
        for value in ("\nbasis", "\n", "\tbasis", "  basis", r"D:\a\b"):
            with self.subTest(value=value):
                rc, result = self.invoke(self.fresh("md"), self.decision(value) + ["--dry-run"])
                self.assertEqual((rc, result["code"]), (0, "ok"))
        for value in ("x\ny", "\rbasis"):
            result = self.rejected(self.fresh("md"), self.decision(value) + ["--dry-run"], "schema_violation")
            self.assertEqual(result["detail"], "decision cell[4]: newline in cell — a row is a single line; reword the payload")

    def test_strict_parser_precedes_free_text_scan(self):
        for value in (r'结构化事实：{broken} 结构化事实：{"s":"x\u0007y"}', r'结构化事实：{"s":"\a"}'):
            for args in (self.evidence(value, "影响分析"),
                         self.evidence(value) + ["--review-record", "REVIEW-FEAT-046-R0"]):
                result = self.rejected(self.fresh("md"), args, "schema_violation")
                self.assertIn("JSON 解析失败", result["detail"])

    def test_target_errors_precede_new_character_refusal(self):
        for name, command in (("decision-log.md", self.decision), ("evidence-log.md", self.evidence)):
            root = self.fresh("md")
            (root / ".governance" / name).rename(root / name)
            result = self.rejected(root, command("x\ay"), "manual_intervention")
            self.assertEqual(result["details"]["root"], str(root))
            self.assertIn("does not exist", result["detail"])
        for name, content, real_code, preview_code in (
            ("missing", None, "manual_intervention", "manual_intervention"),
            ("empty", b"", "schema_violation", "manual_intervention"),
            ("json", b"{bad", "manual_intervention", "manual_intervention"),
            ("format", b"{}", "schema_version_unsupported", "schema_version_unsupported"),
        ):
            for mode in ([], ["--dry-run"]):
                with self.subTest(case=name, mode=mode):
                    root = self.fresh("json")
                    store = root / ".governance" / "decision-store.json"
                    if content is None:
                        store.rename(root / store.name)
                    else:
                        store.write_bytes(content)
                    rc, result = self.invoke(root, self.decision("x\ay") + mode)
                    self.assertNotEqual(rc, 0)
                    self.assertEqual(result["code"], preview_code if mode else real_code)
        root = self.fresh("json")
        rc, result = self.invoke(root, self.decision("x\ay") + ["--expected-revision", "1"])
        self.assertNotEqual(rc, 0)
        self.assertEqual(result["code"], "revision_conflict")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            world = MigrationWorld(root)
            world.sample()
            world.freeze()
            rc, result = self.invoke(root, self.decision("x\ay"))
            self.assertNotEqual(rc, 0)
            self.assertEqual(result["code"], "illegal_transition")

    def test_historical_replay_and_recovery_validate_current_input(self):
        for medium, command in (("md", self.decision), ("json", self.decision), ("md", self.evidence)):
            for value, forbidden in (("x\ay", True), ("clean", False)):
                with self.subTest(medium=medium, command=command.__name__, forbidden=forbidden):
                    root = self.fresh(medium)
                    args = command(value) + ["--operation-id", "op-" + "3" * 32, "--date", "2026-11-30"]
                    with patch.object(gs, "_refuse_forbidden_characters"):
                        self.assertEqual(self.invoke(root, args)[0], 0)
                    before = self.snapshot(root)
                    if forbidden:
                        self.rejected(root, args)
                    else:
                        self.assertTrue(self.invoke(root, args)[1]["replayed"])
                        self.assertEqual(self.snapshot(root), before)
                    ledger = root / ".governance" / gs.LEDGER_FILE_NAME
                    ledger.rename(root / "saved-ledger")
                    if forbidden:
                        self.rejected(root, args)
                    else:
                        before = self.snapshot(root)
                        rc, result = self.invoke(root, args)
                        self.assertEqual(rc, 0)
                        self.assertTrue(result["replayed"])
                        after = self.snapshot(root)
                        self.assertEqual(after.keys() - before.keys(), {ledger.relative_to(root)})
                        self.assertTrue(all(after[p] == entry for p, entry in before.items()))


class ReviewedLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.test_review_facts import ReviewFactsTests

        fixture = ReviewFactsTests()
        fixture.setUp()
        cls.addClassCleanup(fixture.doCleanups)
        cls.model = fixture.root
        _make_governance_dir(cls.model)
        cls.review_id = fixture.sign(0, "first.txt")

    def fresh(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name) / "project"
        shutil.copytree(self.model, root)
        return root

    @staticmethod
    def fact(summary="All selected regression cases passed.", pretty=False):
        data = {"commands": [{"cmd": "run test", "exit_code": 0, "summary": summary}]}
        return "结构化事实：" + json.dumps(data, ensure_ascii=True, indent=2 if pretty else None)

    def call(self, root, fact, *, field="basis", op="5", dry=False, review=True):
        body = _payload({"task_id": "FIX-301", "description": DESCRIPTION, "basis": BASIS, "artifacts": "first.txt"})
        body[field] += "；" + fact
        return gs.evidence_append(**body, governance_dir=root / ".governance", repo_root=root,
                                  review_records=[self.review_id] if review else [],
                                  operation_id="op-" + op * 32, dry_run=dry)

    def unchanged(self, root, fact, code, **kwargs):
        before = WriterAdmissionTests.snapshot(root)
        result = self.call(root, fact, **kwargs)
        self.assertEqual(result["code"], code, result)
        self.assertEqual(WriterAdmissionTests.snapshot(root), before)
        return result

    def test_pretty_first_write_preview_and_native_replay(self):
        for field in ("description", "basis"):
            with self.subTest(field=field):
                root = self.fresh()
                fact = self.fact(pretty=True)
                self.unchanged(root, fact, "ok", field=field, dry=True)
                log = root / ".governance" / "evidence-log.md"
                before = log.read_bytes()
                result = self.call(root, fact, field=field)
                self.assertEqual(result["code"], "ok", result)
                row, = log.read_bytes()[len(before):].decode("utf-8").splitlines()
                cells = gs._split_row(row)
                # D11a: a large review-facts cell may be externalized to
                # materials/<task>/artifacts/<op>.json (single pointer); read
                # the resolved full body before parsing the structured facts.
                resolved = evidence_body.resolve_row_fields(
                    cells[3], cells[4], root / ".governance")
                self.assertEqual(resolved["issues"], [])
                cell = resolved["description" if field == "description"
                                 else "fact_basis"]
                _, facts, error = gs.read_structured_fact(cell)
                self.assertIsNone(error)
                self.assertEqual(facts["commands"][0]["cmd"], "run test")
                self.assertEqual(facts["review"]["records"][0]["id"], self.review_id)
                self.assertTrue(facts["review"]["input_fingerprint"])
                self.assertTrue(self.unchanged(root, fact, "ok", field=field)["replayed"])
                self.unchanged(root, self.fact(), "operation_id_conflict", field=field)

    def test_formatting_inside_object_preserves_character_diagnostics(self):
        for field in ("description", "basis"):
            for char in ("\a", "\u202e"):
                with self.subTest(field=field, char=ord(char)):
                    outputs = []
                    for pretty in (False, True):
                        root = self.fresh()
                        with patch.object(gs, "_TargetLock", side_effect=AssertionError("constructed target lock")):
                            result = self.unchanged(root, self.fact("selected checks ran; output"+char+"end", pretty),
                                                    "control_character", field=field)
                        self.assertEqual(result["details"]["occurrences"][0]["codepoint"], f"U+{ord(char):04X}")
                        outputs.append(result["details"])
                    self.assertEqual(*outputs)

    def test_history_locator_errors_preserve_input_and_fingerprint_priorities(self):
        root = self.fresh()
        manual_bad = r'结构化事实：{"manual":"x\u0007y"}'
        self.assertIn("only commands", self.unchanged(root, manual_bad, "schema_violation")["detail"])
        self.assertEqual(self.call(root, self.fact())["code"], "ok")
        for marker_only in (False, True):
            if marker_only:
                (root / ".governance" / gs.LEDGER_FILE_NAME).rename(root / "saved-ledger")
            for value in (manual_bad, r'结构化事实：{broken} 结构化事实：{"v":"x\u0007y"}'):
                with patch.object(gs, "_TargetLock", side_effect=AssertionError("constructed target lock")):
                    self.unchanged(root, value, "control_character")
            self.unchanged(root, r'结构化事实：{"manual":"safe"}', "operation_id_conflict")
            result = self.unchanged(root, '结构化事实：\n{"manual":"x\\u0007y"}', "schema_violation")
            self.assertIn("newline in cell", result["detail"])

    def test_review_recovery_requires_authenticatable_world_row(self):
        root = self.fresh()
        fact = self.fact()
        self.assertEqual(self.call(root, fact)["code"], "ok")
        gov = root / ".governance"
        (gov / gs.LEDGER_FILE_NAME).rename(root / "saved-ledger")
        log = gov / "evidence-log.md"
        lines = log.read_bytes().splitlines(keepends=True)
        index, = [n for n, row in enumerate(lines) if b"op-" + b"5" * 32 in row]
        lines[index] = b"| extra " + lines[index]
        log.write_bytes(b"".join(lines))
        self.unchanged(root, fact, "operation_id_conflict")

    def test_outer_layout_and_history_disappearance(self):
        root = self.fresh()
        pretty = self.fact(pretty=True)
        self.unchanged(root, pretty.replace("：{", "：  {") + "  ", "ok", dry=True)
        for value in (pretty.replace("：{", "：\n{"), pretty + "\n", "\n" + pretty, "\n" + pretty + "\n"):
            self.assertIn("newline in cell", self.unchanged(root, value, "schema_violation", dry=True)["detail"])
        self.unchanged(root, pretty, "schema_violation", dry=True, review=False)
        # Simulate a completed receipt visible during admission and gone by the locked read.
        # The native lock container already exists after a previous successful write.
        self.assertEqual(self.call(root, self.fact(), op="4")["code"], "ok")
        original = gs._load_ledger
        calls = 0
        def read_ledger(gov):
            nonlocal calls
            ledger = original(gov)
            if calls == 0:
                ledger["operations"]["op-" + "5" * 32] = {}
            calls += 1
            return ledger
        with patch.object(gs, "_load_ledger", side_effect=read_ledger):
            self.unchanged(root, self.fact(), "revision_conflict")

class HotWriterAdmissionTests(unittest.TestCase):
    """S18-B at the real writer boundaries, including both loop commands."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        (self.gov / "evidence-log.md").write_text("# Evidence\n", encoding="utf-8")

    def invoke(self, *args):
        return subprocess.run(
            [sys.executable, "-X", "utf8", "-B", str(INFRA / "verify_workflow.py"),
             "--project-root", str(self.root), *args],
            cwd=self.root, capture_output=True, timeout=60)

    def refused(self, args, where, *, rc=2, point=0x202E):
        before = WriterAdmissionTests.snapshot(self.root)
        completed = self.invoke(*args)
        self.assertEqual(completed.returncode, rc, completed.stdout + completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual((payload["code"], payload["disposition"]),
                         ("control_character", "validation"), payload)
        self.assertTrue(payload["detail"], payload)
        hit, = payload["details"]["occurrences"]
        self.assertTrue(hit["where"].startswith(where), hit)
        self.assertEqual(hit["codepoint"], f"U+{point:04X}", hit)
        for text in (completed.stdout.decode().replace("\r\n", "\n"),
                     completed.stderr.decode().replace("\r\n", "\n"),
                     payload["detail"], hit["context"]):
            self.assertFalse(CODEPOINTS.intersection(map(ord, text)))
        self.assertEqual(WriterAdmissionTests.snapshot(self.root), before)
        return payload

    def written(self, *args):
        result = self.invoke(*args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_loop_start_checks_literal_and_decoded_inputs(self):
        prefix = ("loop", "start", "--unit", "delivery", "--tier", "middle",
                  "--acceptance", "Measured output")
        self.refused((*prefix, "--goal", "proof\u202e"), "--goal")
        self.refused((*prefix, "--goal", "proof", "--criteria", r'{"out":"b\u202e"}'),
                     "--criteria")
        good = ALLOWED + r" D:\a\b \u202e"
        self.written(*prefix, "--goal", good, "--criteria", json.dumps({"out": good}))
        current = json.loads((self.gov / "flow-unit-runtime.json").read_bytes())["flow_units"][0]
        self.assertEqual((current["goal"], current["root_contract"]["criteria"]["out"]), (good, good))

        args = ("loop", "start", "--unit", "command", "--tier", "inner",
                "--goal", "Run fixed command", "--acceptance", "Two lines",
                "--check-command", json.dumps([sys.executable, "-V"]))
        self.refused((*args, "--expect-output", "a\rbreak the line"), "--expect-output", point=13)
        crlf = "a\r\nb"
        self.assertEqual(self.written(*args, "--expect-output", crlf)["expected_output"], crlf)

    def test_formal_intake_checks_the_effective_goal_acceptance_and_source(self):
        from tests.test_rel108_s8_identity import _cli_root

        self.root, self.gov = _cli_root(self)
        base = ("change-triage", "--task", "NEW-301", "--priority", "P1",
                "--version", "未规划版本", "--files", "item.py", "--reason", "input",
                "--demand-source", "user-named")
        good = "核验" + ALLOWED
        fields = {"--title": good, "--acceptance": good, "--demand-basis": good}

        def args(values):
            return (*base, *(entry for pair in values.items() for entry in pair))

        where = {"--title": "goal", "--acceptance": "acceptance", "--demand-basis": "intent.basis"}
        for field, location in where.items():
            with self.subTest(field=field):
                self.refused(args({**fields, field: good + "\u202e"}), location)
        original = self.written(*args(fields))
        unit, = json.loads((self.gov / "flow-unit-runtime.json").read_bytes())["flow_units"]
        self.assertEqual((unit["goal"], unit["acceptance"], unit["intent"]["basis"]), (good, good, good))
        recorded = json.loads(Path(original["record_path"]).read_bytes())
        self.assertEqual(recorded["loop_intake"]["goal"], good)
        before = WriterAdmissionTests.snapshot(self.root)
        self.assertTrue(self.written(*args(fields))["replayed"])
        self.assertEqual(WriterAdmissionTests.snapshot(self.root), before)

    def test_public_triage_checks_the_record_with_or_without_a_unit_declaration(self):
        from change_triage import run_triage
        from tests.test_rel108_s8_identity import _cli_root

        for bound in (False, True):
            for bad_field in (None, "title", "acceptance"):
                with self.subTest(bound=bound, bad_field=bad_field):
                    root, gov = _cli_root(self)
                    fields = {"title": "工单标题", "acceptance": "工单验收"}
                    if bad_field:
                        fields[bad_field] += "\u202e甲"
                    inputs = {}
                    if bound:
                        inputs["native_intake"] = {
                            "unit_id": "NEW-306", "goal": "独立的单元目标", "acceptance": fields["acceptance"],
                            "tier": "inner", "gate": None, "parent": None, "dependencies": [],
                        }
                    before = WriterAdmissionTests.snapshot(root)
                    result = run_triage(
                        task_id="NEW-306", priority="P2", target_version="未规划版本",
                        depends_on=[], files=["item.py"], reason="来源", governance_dir=gov,
                        plan_tracker_text=(gov / "plan-tracker.md").read_text(encoding="utf-8"),
                        **fields, **inputs)
                    if bad_field:
                        self.assertEqual(result.get("code"), "control_character", result)
                        hit, = result["details"]["occurrences"]
                        self.assertEqual((hit["where"], hit["codepoint"]), (bad_field, "U+202E"))
                        self.assertEqual(WriterAdmissionTests.snapshot(root), before)
                    else:
                        self.assertTrue(result["evidence_row_written"])
                        record = json.loads(Path(result["record_path"]).read_bytes())
                        self.assertEqual((record["title"], record["acceptance"]),
                                         (fields["title"], fields["acceptance"]))
                        self.assertEqual(record.get("loop_intake"), inputs.get("native_intake"))

    def test_formal_intake_keeps_earlier_dependency_and_input_refusals(self):
        from tests.test_rel108_s8_identity import _cli_root

        self.root, self.gov = _cli_root(self)
        args = ("change-triage", "--task", "NEW-304", "--title", "任务\u202e",
                "--acceptance", "证据", "--priority", "P2", "--version", "未规划版本",
                "--reason", "input", "--demand-source", "machine-signal")
        before = WriterAdmissionTests.snapshot(self.root)
        for extra, expected in (
            (("--files", "item.py", "--depends-on", "DATA-002"), "dependency_without_unit"),
            (("--files", ""), "files is required"),
        ):
            with self.subTest(extra=extra):
                result = self.invoke(*args, *extra)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(expected, result.stdout.decode())
                self.assertNotIn("control_character", result.stdout.decode())
                self.assertEqual(WriterAdmissionTests.snapshot(self.root), before)

    def test_first_formal_intake_checks_legacy_units_whose_runtime_can_be_reused(self):
        from loop_workflow import start
        from tests.test_rel108_s8_identity import _cli_root

        for target in ("title", "acceptance", None):
            with self.subTest(target=target):
                self.root, self.gov = _cli_root(self)
                goal = "原目标" + (chr(0x202E) if target == "title" else "")
                acceptance = "原验收" + (chr(0x202E) if target == "acceptance" else "")
                # Seed through the original writer path, as a pre-S18 installation did.
                with patch.object(identifiers, "control_character_refusal", return_value=None):
                    start(self.root, unit_id="NEW-307", tier="inner", goal=goal, acceptance=acceptance)
                record = self.gov / "change-triage/NEW-307.json"
                runtime = self.gov / "flow-unit-runtime.json"
                self.assertFalse(record.exists())
                runtime_bytes = runtime.read_bytes()
                args = ("change-triage", "--task", "NEW-307", "--priority", "P2",
                        "--version", "未规划版本", "--files", "item.py", "--reason", "intake",
                        "--demand-source", "machine-signal", "--title", goal, "--acceptance", acceptance)
                if target:
                    self.refused(args, target)
                    self.assertFalse(record.exists())
                else:
                    first = self.written(*args)
                    self.assertTrue(first["evidence_row_written"])
                    self.assertFalse(first.get("replayed"))
                    stored = json.loads(record.read_bytes())
                    self.assertEqual((stored["title"], stored["acceptance"]), (goal, acceptance))
                    before = WriterAdmissionTests.snapshot(self.root)
                    self.assertTrue(self.written(*args)["replayed"])
                    self.assertEqual(WriterAdmissionTests.snapshot(self.root), before)
                self.assertEqual(runtime.read_bytes(), runtime_bytes)

    def test_start_checks_the_contract_values_the_writer_decoded(self):
        path = self.gov / "delivery-contract.json"
        base = {"schema_version": 1, "goal_id": "delivery", "release_version": read_active_version(),
                "artifact": "pkg.zip", "entrypoint": "pkg.exe", "producer": "build",
                "verifier": "independent", "criteria": {"proof": "实证" + ALLOWED},
                "authority": "授权者" + ALLOWED}
        args = ("loop", "start", "--unit", "delivery", "--tier", "middle", "--goal", "产品交付",
                "--acceptance", "验收原件", "--product-goal", "delivery")
        for overrides, where in (
            ({"criteria": {"proof": "结论\u202e乙"}}, "root_contract.criteria"),
            ({"authority": "授权\u202e人"}, "root_contract.authority"),
        ):
            with self.subTest(where=where):
                path.write_text(json.dumps({**base, **overrides}, ensure_ascii=True), encoding="utf-8")
                self.refused(args, where)
        path.write_text(json.dumps(base, ensure_ascii=True), encoding="utf-8")
        frozen = self.written(*args)["root_contract"]
        self.assertEqual((frozen["criteria"], frozen["authority"]), (base["criteria"], base["authority"]))

    def test_loop_revise_checks_original_decoded_document_and_keeps_library_path(self):
        from cli_diagnostics import Refusal
        from loop_alignment import revise

        self.written("loop", "start", "--unit", "delivery", "--tier", "middle",
                     "--goal", "Original", "--acceptance", "Proof", "--criteria", '{"out":"Proof"}')
        path = self.root / "revision.json"
        value = {"id": "counter", "kind": "counterevidence", "base_revision": 0, "unit": "delivery",
                 "actor": "Owner", "reason": "counter\u202e", "criteria": {"out": "Proof"}}
        path.write_text(json.dumps(value, ensure_ascii=True), encoding="utf-8")
        args = ("loop", "revise", "--unit", "delivery", "--evidence", path.name)
        self.refused(args, "revision evidence.json")
        before = WriterAdmissionTests.snapshot(self.root)
        with self.assertRaises(Refusal) as failure:
            revise(self.root, "delivery", path.name)
        self.assertEqual(failure.exception.code, "control_character")
        self.assertEqual(WriterAdmissionTests.snapshot(self.root), before)
        value["reason"] = ALLOWED + r" D:\a\b \u202e"
        path.write_text(json.dumps(value, ensure_ascii=True), encoding="utf-8")
        self.assertEqual(self.written(*args)["reason"], value["reason"])

    def test_review_checks_stored_reviewer_and_existing_report_path(self):
        from tests.test_review_record import _prepare_review_repository

        _prepare_review_repository(self.root)
        special = self.root / "review[R2;note]\u202e.md"
        report = "# Independent review\n\n审查结论：APPROVED\n"
        special.write_text(report, encoding="utf-8")
        (self.root / "report.md").write_text(report, encoding="utf-8")
        args = ("review-record", "--task", "FIX-601", "--round", "0", "--result", "APPROVED",
                "--bind-file", "subject.txt", "--record-only")
        self.refused((*args, "--reviewer", "Code Reviewer\u202e", "--report", "report.md"), "--reviewer")
        self.refused((*args, "--reviewer", "Code Reviewer", "--report", special.name), "--report")
        ordinary = self.root / "review[R2;note].md"
        ordinary.write_text(report, encoding="utf-8")
        self.written(*args, "--reviewer", "Code Reviewer", "--report", ordinary.name)
        self.assertIn(ordinary.name, (self.gov / "evidence-log.md").read_text(encoding="utf-8"))

    def test_demand_revision_checks_both_sources_before_either_write(self):
        directory = self.gov / "change-triage"
        directory.mkdir()
        intake = directory / "FIX-601.json"
        intake.write_text('{"task_id":"FIX-601","demand_source":"user-named"}', encoding="utf-8")
        args = ("demand-source-revise", "--task", "FIX-601", "--to", "active-defect")
        self.refused((*args, "--basis", "proof\u202e", "--authorized-by", "Owner"), "--basis")
        self.refused((*args, "--basis", "proof", "--authorized-by", "Owner\u202e"), "--authorized-by")
        good = ALLOWED + r" D:\a\b"
        before = intake.read_bytes()
        result = self.written(*args, "--basis", good, "--authorized-by", "Owner")
        event = json.loads(Path(result["path"]).read_bytes())
        self.assertEqual(event["demand_basis"], good)
        self.assertEqual(intake.read_bytes(), before)

    def test_dispatch_locks_guard_original_scalars_and_file_spelling(self):
        args = ("agent-locks-acquire", "--task", "FIX-601")
        targets = (*args, "--files", "new.txt", "--expected-new", "new.txt")
        for flag in ("--role", "--session", "--description", "--ttl-reason"):
            with self.subTest(flag=flag):
                self.refused((*targets, flag, "text\u202e"), flag)
        self.refused((*args, "--files", "new.txt\u0085", "--expected-new", "new.txt"),
                     "--files", point=0x85)
        self.refused((*args, "--files", "new.txt", "--expected-new", "new.txt\u0085"),
                     "--expected-new", point=0x85)
        self.written(*args, "--files", r"docs\new.txt", "--expected-new", "docs/new.txt",
                     "--description", ALLOWED)
        document = json.loads((self.gov / "agent-locks.json").read_bytes())
        self.assertEqual(document["active_tasks"]["FIX-601"]["description"], ALLOWED)
        self.assertTrue(document["file_locks"]["docs/new.txt"]["expected_new"])

    def test_task_row_update_guards_sidecar_with_its_existing_validation_exit(self):
        plan = self.gov / "plan-tracker.md"
        plan.write_text("# Plan\n\n## 任务追踪\n\n"
                        "| 优先级 | ID | 事项 | 需求来源 | 目标版本 | 验收要求 | 状态 |\n"
                        "|---|---|---|---|---|---|---|\n"
                        f"| P1 | FIX-601 | work | source | {read_active_version()} | proof | triaged |\n",
                        encoding="utf-8")
        args = ("task-row-update", "--task", "FIX-601", "--from", "triaged", "--to", "dev", "--json")
        response = self.refused((*args, "--reason", "reason\u202e"), "--reason", rc=3)
        self.assertEqual((response["mode"], response["result"]["code"]), ("result", "control_character"))
        self.refused((*args, "--reason", "reason", "--refs", "human_observation=bad\u202e"),
                     "--refs", rc=3)
        self.refused((*args, "--reason", "reason\u202e", "--dry-run"), "--reason", rc=3)
        good = ALLOWED + r" D:\a\b \u202e"
        self.written(*args, "--reason", good)
        row = (self.gov / "plan-tracker.md.ops.jsonl").read_bytes().splitlines()[-1]
        self.assertEqual(json.loads(row)["reason"], good)

    def test_s18a_and_s18b_use_the_same_table_and_occurrences(self):
        self.assertIs(gs.FORBIDDEN_CHARACTERS, identifiers.FORBIDDEN_CHARACTERS)
        value = "x\a\u202e" * 15
        with self.assertRaises(gs.StoreError) as old:
            gs._refuse_forbidden_characters("--reason", value)
        new = identifiers.control_character_refusal(("--reason", value)).envelope()
        for key in ("code", "disposition", "detail", "remedy", "details"):
            self.assertEqual(new[key], old.exception.payload[key])
