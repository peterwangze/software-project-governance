"""FEAT-145 (0.104.0 D2) Check 44 — Citation Origin tests.

Covers the three citation grammars and their validation paths (numbered lookup
across hot + archive, unnumbered indexed ledger row search, strict unindexed
path + line hash, immutable object whole-file hash), new-row effective-date
boundary, scope selection (DEC / REVIEW / closeout EVD third cell), WARN-only
section posture, --quick SKIP, path traversal rejection (drive / UNC /
symlink / reparse), detection boundary disclosure and registration/contract
snapshot pins.  All fixtures are temporary trees.
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import io
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
_REPO_ROOT = _INFRA_DIR.parents[2]
for _entry in (str(_HERE), str(_INFRA_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import citation_unit as cu  # noqa: E402
import index_corpus as ic  # noqa: E402
import quickscan_registry as qr  # noqa: E402
import registry as reg  # noqa: E402
import release_scope  # noqa: E402
from checks import citation_domain as cd  # noqa: E402
from health_governance_sections import section_44_citation_origin  # noqa: E402

FP_A = "a" * 64
FP_B = "b" * 64

DEC_HEADER = (
    "| 编号 | 日期 | 主题 | 决策内容 |\n"
    "| --- | --- | --- | --- |\n"
)
EVD_HEADER = (
    "| 编号 | 对应任务 ID | 阶段 | 证据类型 | 证据说明 | 证据位置 | 提交人 | "
    "提交日期 | 关联 Gate | 备注 |\n"
    "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _line_sha(line):
    return ic.sha256_text(line)


def _file_sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_gov(root, *, decision_rows=(), evidence_rows=(), archive_decisions=None,
              archive_evidence=None, materials=None, extra_archive=None):
    gov = Path(root) / ".governance"
    if gov.exists():
        shutil.rmtree(gov)
    gov.mkdir(parents=True, exist_ok=True)
    _write(gov / "plan-tracker.md", "# 计划\n")
    _write(gov / "risk-log.md", "# 风险\n")
    decision_lines = [DEC_HEADER.rstrip("\n")]
    decision_lines.extend(decision_rows)
    _write(gov / "decision-log.md", "# 决策\n\n" + "\n".join(decision_lines) + "\n")
    evidence_lines = [EVD_HEADER.rstrip("\n")]
    evidence_lines.extend(evidence_rows)
    _write(gov / "evidence-log.md", "# 证据\n\n" + "\n".join(evidence_lines) + "\n")
    if archive_decisions is not None:
        _write(gov / "archive" / "decisions" / "decisions-v0.1.0-0.100.0.md",
               archive_decisions)
    if archive_evidence is not None:
        _write(gov / "archive" / "evidence" / "evidence-v0.1.0-0.99.0.md",
               archive_evidence)
    for rel, text in (materials or {}).items():
        _write(gov.joinpath(*rel.split("/")), text)
    for rel, text in (extra_archive or {}).items():
        _write(gov.joinpath(*rel.split("/")), text)
    return gov


def _run_check(root, **kwargs):
    return cd.check_citation_origin(str(root), **kwargs)


class CitationGrammarTests(unittest.TestCase):
    def test_parse_three_grammars_and_fullwidth_variants(self):
        text = (
            "EVD-2944（evidence-log.md，行文本 sha256 %s） "
            "materials/x.md，行文本 sha256 %s "
            "artifacts/x.json（文件 sha256 %s）"
            % (FP_A, FP_B, FP_A)
        )
        parsed = cu.parse_citations(text, own_id="DEC-1")
        self.assertEqual(
            [(ref["kind"], ref["target"], ref["fingerprint"])
             for ref in parsed["references"]],
            [("numbered", "EVD-2944", FP_A),
             ("unnumbered", "materials/x.md", FP_B),
             ("object", "artifacts/x.json", FP_A)])
        self.assertEqual(parsed["issues"], [])

        half = cu.parse_citations(
            "EVD-2944(evidence-log.md, line sha256 %s)" % FP_A)
        self.assertEqual(len(half["references"]), 1)
        self.assertEqual(half["references"][0]["kind"], "numbered")

    def test_exclusions_own_id_refs_and_code(self):
        text = (
            "DEC-9001 本行自身编号；"
            "refs[governance_id:DEC-999=resolvable]; "
            "`EVD-1（evidence-log.md，行文本 sha256 %s）` 示例"
            % FP_A
        )
        parsed = cu.parse_citations(text, own_id="DEC-9001")
        self.assertEqual(parsed["references"], [])
        self.assertEqual(parsed["issues"], [])

    def test_bare_id_and_incomplete_fingerprint(self):
        parsed = cu.parse_citations(
            "参见 DEC-9001 与 EVD-2944（evidence-log.md，行文本 sha256 abc…）",
            own_id="DEC-9002")
        reasons = [(issue["reason"], issue["target"]) for issue in parsed["issues"]]
        self.assertIn(("bare_id", "DEC-9001"), reasons)
        self.assertIn(("incomplete_fingerprint", "EVD-2944"), reasons)
        incomplete = [i for i in parsed["issues"]
                      if i["reason"] == "incomplete_fingerprint"][0]
        self.assertIsNone(incomplete["fingerprint"])
        self.assertEqual(incomplete["token"], "abc…")

    def test_path_chars_allow_safe_punctuation_and_spaces(self):
        path = "materials/DOC-030/a+b%#@c d.md"
        parsed = cu.parse_citations(path + "，行文本 sha256 " + FP_A)
        self.assertEqual(parsed["references"][0]["path"], path)
        prose = cu.parse_citations("见 " + path + "，行文本 sha256 " + FP_A)
        self.assertEqual(prose["references"][0]["path"], path)
        self.assertEqual(prose["issues"], [])

    def test_record_family_includes_dsr_and_test(self):
        # P3-1: families present in load_ledger_index.by_id.
        self.assertTrue(cu.is_record_id_token("DSR-FIX-533-001"))
        self.assertTrue(cu.is_record_id_token("TEST-REVIEW-FEAT-001-R0"))
        parsed = cu.parse_citations(
            "参见 DSR-FIX-533-001 与 TEST-REVIEW-FEAT-001-R0",
            own_id="DEC-1")
        targets = sorted(issue["target"] for issue in parsed["issues"])
        self.assertEqual(targets,
                         ["DSR-FIX-533-001", "TEST-REVIEW-FEAT-001-R0"])


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "project"

    def _target_line(self, rid="DEC-9001", date="2027-01-02", body="正文内容"):
        return "| %s | %s | 主题 | %s |" % (rid, date, body)

    def test_numbered_reference_passes_after_append_and_archive_move(self):
        target = self._target_line()
        sha = _line_sha(target)
        new_row = (
            "| DEC-9002 | 2027-01-03 | 引用 | "
            "DEC-9001（decision-log.md，行文本 sha256 %s） |" % sha)
        gov = _make_gov(self.root, decision_rows=[target, new_row])
        result = _run_check(self.root)
        self.assertEqual(result["stats"]["new_rows"], 2)
        self.assertEqual(result["stats"]["references"], 1)
        self.assertEqual(result["stats"]["passed"], 1)
        self.assertEqual(result["stats"]["warnings"], 0, result["findings"])

        # Append a later row: line text / sha of the target is unchanged.
        with (gov / "decision-log.md").open("a", encoding="utf-8") as handle:
            handle.write("| DEC-9003 | 2027-01-04 | 追加 | 追加正文 |\n")
        result = _run_check(self.root)
        self.assertEqual(result["stats"]["passed"], 1)
        self.assertEqual(result["stats"]["warnings"], 0, result["findings"])

        # Archive move: the exact line moves from hot to archive.
        decision = gov / "decision-log.md"
        lines = decision.read_text(encoding="utf-8").splitlines()
        moved = [line for line in lines if line == target]
        self.assertEqual(len(moved), 1)
        remaining = [line for line in lines if line != target]
        decision.write_text("\n".join(remaining) + "\n", encoding="utf-8")
        archive = gov / "archive" / "decisions" / "decisions-v0.1.0-0.100.0.md"
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_text("# 归档\n\n" + target + "\n", encoding="utf-8")
        result = _run_check(self.root)
        self.assertEqual(result["stats"]["passed"], 1)
        self.assertEqual(result["stats"]["warnings"], 0, result["findings"])

    def test_unnumbered_indexed_ledger_row_passes_after_archive_move(self):
        target = (
            "| - | - | 阶段 | 类型 | 无编号账本行正文 | loc | dev | "
            "2026-12-20 | G5 | 备注 |")
        sha = _line_sha(target)
        new_row = (
            "| DEC-9002 | 2027-01-03 | 引用 | "
            "evidence-log.md，行文本 sha256 %s |" % sha)
        gov = _make_gov(self.root, decision_rows=[new_row],
                        evidence_rows=[target])
        result = _run_check(self.root)
        self.assertEqual(result["stats"]["passed"], 1)
        self.assertEqual(result["stats"]["warnings"], 0, result["findings"])

        # Move the unnumbered row to archive/evidence: hash search spans both.
        evidence = gov / "evidence-log.md"
        text = evidence.read_text(encoding="utf-8").replace(target + "\n", "")
        evidence.write_text(text, encoding="utf-8")
        _write(gov / "archive" / "evidence" / "evidence-v0.1.0-0.99.0.md",
               "# 归档\n\n" + target + "\n")
        result = _run_check(self.root)
        self.assertEqual(result["stats"]["passed"], 1)
        self.assertEqual(result["stats"]["warnings"], 0, result["findings"])

    def test_multiple_id_hits_pass_if_any_fingerprint_matches(self):
        line_a = "| RISK-037 | 2026-01-01 | 风险甲 | 低 | FEAT-1 |"
        line_b = "| RISK-037 | 2026-02-01 | 风险乙 | 低 | FEAT-1 |"
        sha_b = _line_sha(line_b)
        new_row = (
            "| DEC-9002 | 2027-01-03 | 引用 | "
            "RISK-037（archive/risks/risks-v0.1.0-0.59.0.md，行文本 sha256 %s） |"
            % sha_b)
        gov = _make_gov(
            self.root, decision_rows=[new_row],
            extra_archive={
                "archive/risks/risks-v0.1.0-0.59.0.md":
                    "# 风险\n\n" + line_a + "\n",
                "archive/risks/risks-v0.1.0-0.72.0.md":
                    "# 风险\n\n" + line_b + "\n",
            })
        result = _run_check(self.root)
        self.assertEqual(result["stats"]["passed"], 1)
        self.assertEqual(result["stats"]["warnings"], 0, result["findings"])

    def test_numbered_mismatch_reasons(self):
        target = self._target_line()
        wrong = "c" * 64
        rows = [
            "| DEC-9002 | 2027-01-03 | 缺号 | DEC-9999（decision-log.md，行文本 sha256 %s） |" % FP_A,
            "| DEC-9003 | 2027-01-03 | 失配 | DEC-9001（decision-log.md，行文本 sha256 %s） |" % wrong,
            "| DEC-9004 | 2027-01-03 | 缩写 | DEC-9001（decision-log.md，行文本 sha256 abcd…） |",
            "| DEC-9005 | 2027-01-03 | 裸提 | 参见 DEC-9001 的结论 |",
        ]
        _make_gov(self.root, decision_rows=[target] + rows)
        result = _run_check(self.root)
        reasons = sorted(finding["reason"] for finding in result["findings"])
        self.assertEqual(reasons, [
            "bare_id", "id_not_found", "incomplete_fingerprint",
            "row_sha256_mismatch"])
        # FEAT-152 / D6: rows dated 2027-01-03 are in the FAIL window.
        self.assertEqual(result["posture"], "fail")
        self.assertEqual(result["stats"]["violations"], 4)
        self.assertEqual(result["stats"]["warnings"], 0)

    def test_unnumbered_materials_path_strict_and_hash(self):
        note_rel = "materials/DOC-030/artifacts/note.md"
        note_line = "原件正文行一"
        _make_gov(
            self.root, materials={note_rel: note_line + "\n"},
            decision_rows=[])
        sha = _line_sha(note_line)
        good = (
            "| DEC-9002 | 2027-01-03 | 原件 | %s，行文本 sha256 %s |"
            % (note_rel, sha))
        _make_gov(self.root, materials={note_rel: note_line + "\n"},
                  decision_rows=[good])
        result = _run_check(self.root)
        self.assertEqual(result["stats"]["passed"], 1)
        self.assertEqual(result["stats"]["warnings"], 0, result["findings"])

        # Safe path punctuation + spaces still validate through strict path.
        safe_rel = "materials/DOC-030/a+b%#@c d.md"
        safe_line = "安全字符路径正文"
        safe_sha = _line_sha(safe_line)
        safe_row = (
            "| DEC-9002 | 2027-01-03 | 原件 | %s，行文本 sha256 %s |"
            % (safe_rel, safe_sha))
        _make_gov(self.root, materials={safe_rel: safe_line + "\n"},
                  decision_rows=[safe_row])
        safe_result = _run_check(self.root)
        self.assertEqual(safe_result["stats"]["passed"], 1)
        self.assertEqual(safe_result["stats"]["warnings"], 0,
                         safe_result["findings"])

        # Path changed: strict path mismatch (no filename/hash guessing).
        moved_rel = "materials/DOC-030/artifacts/moved.md"
        _make_gov(self.root, materials={moved_rel: note_line + "\n"},
                  decision_rows=[good])
        result = _run_check(self.root)
        self.assertEqual(
            [finding["reason"] for finding in result["findings"]],
            ["path_not_found"])

        # Path exists but line fingerprint is absent.
        wrong = (
            "| DEC-9002 | 2027-01-03 | 原件 | %s，行文本 sha256 %s |"
            % (moved_rel, FP_B))
        _make_gov(self.root, materials={moved_rel: note_line + "\n"},
                  decision_rows=[wrong])
        result = _run_check(self.root)
        self.assertEqual(
            [finding["reason"] for finding in result["findings"]],
            ["row_sha256_not_found"])

    def test_immutable_object_hash_pass_mismatch_missing(self):
        obj_rel = "materials/DOC-030/artifacts/obj.json"
        obj_text = '{"ok": true}\n'
        _make_gov(self.root, materials={obj_rel: obj_text},
                  decision_rows=[])
        obj_path = self.root / ".governance" / "materials" / "DOC-030" / "artifacts" / "obj.json"
        good_sha = _file_sha(obj_path)
        good = (
            "| DEC-9002 | 2027-01-03 | 对象 | %s（文件 sha256 %s） |"
            % (obj_rel, good_sha))
        _make_gov(self.root, materials={obj_rel: obj_text},
                  decision_rows=[good])
        result = _run_check(self.root)
        self.assertEqual(result["stats"]["passed"], 1)
        self.assertEqual(result["stats"]["warnings"], 0, result["findings"])

        bad = (
            "| DEC-9002 | 2027-01-03 | 对象 | %s（文件 sha256 %s） |"
            % (obj_rel, FP_B))
        _make_gov(self.root, materials={obj_rel: obj_text},
                  decision_rows=[bad])
        result = _run_check(self.root)
        self.assertEqual(
            [finding["reason"] for finding in result["findings"]],
            ["object_hash_mismatch"])

        missing = (
            "| DEC-9002 | 2027-01-03 | 对象 | materials/missing.json"
            "（文件 sha256 %s） |" % FP_B)
        _make_gov(self.root, materials={obj_rel: obj_text},
                  decision_rows=[missing])
        result = _run_check(self.root)
        self.assertEqual(
            [finding["reason"] for finding in result["findings"]],
            ["object_missing"])

    def test_effective_date_boundary_and_scope_selection(self):
        historical = "| DEC-8001 | 2026-12-30 | 历史 | 参见 DEC-9001 |"
        same_day = "| DEC-8002 | 2026-12-31 | 同日 | 参见 DEC-9001 |"
        new_row = "| DEC-8003 | 2027-01-01 | 新增 | 参见 DEC-9001 |"
        closeout = (
            "| EVD-2647 | REL-109 | 治理收尾 | 验证 | 收尾正文 | loc | dev | "
            "2027-01-01 | G5 | 备注 |")
        non_closeout = (
            "| EVD-2648 | REL-109 | 实施 | 验证 | 正文含收口措辞 | loc | dev | "
            "2027-01-01 | G5 | 备注 |")
        review = (
            "| REVIEW-FEAT-121-R0 | FEAT-121 | 治理记录 | review | 结论 | "
            "loc | Code Reviewer | 2027-01-01 | G11 | APPROVED |")
        _make_gov(self.root, decision_rows=[historical, same_day, new_row],
                  evidence_rows=[closeout, non_closeout, review])
        result = _run_check(self.root)
        stats = result["stats"]
        self.assertEqual(stats["skipped_historical"], 2)
        self.assertEqual(stats["new_rows"], 3)  # DEC new + closeout EVD + REVIEW
        # P11 (FEAT-154 / D8, 0.105.0; DEC-713): the task column (index 1) is
        # the row's identity, not a citation.  The old expectation counted the
        # REVIEW task FEAT-121 and closeout EVD task REL-109; that assumption
        # conflicts with DEC-713.  Only the new DEC content cell's bare
        # DEC-9001 remains a finding.
        self.assertEqual(stats["warnings"], 1)
        targets = sorted(finding["target"] for finding in result["findings"])
        self.assertEqual(targets, ["DEC-9001"])

        # Inject an earlier effective date: same-day row becomes new.
        earlier = _run_check(self.root, effective_date="2026-12-30")
        self.assertEqual(earlier["stats"]["skipped_historical"], 1)
        self.assertEqual(earlier["stats"]["new_rows"], 4)

        # Out-of-scope EVD (third cell lacks 收尾/收口) never appears.
        self.assertEqual(result["stats"]["new_rows"], 3)

    def test_traversal_and_symlink_rejection(self):
        _make_gov(self.root, decision_rows=[])
        gov = self.root / ".governance"
        self.assertEqual(cu.normalize_rel_path("C:\\Windows\\win.ini")[1],
                         "path_rejected")
        self.assertEqual(cu.normalize_rel_path("\\\\server\\share\\x.md")[1],
                         "path_rejected")
        self.assertEqual(cu.normalize_rel_path("../outside.md")[1],
                         "path_rejected")
        self.assertEqual(cu.normalize_rel_path("/etc/passwd")[1],
                         "path_rejected")
        ref = {"kind": "unnumbered", "target": "../outside.md",
               "path": "../outside.md", "fingerprint": FP_A}
        ledger = {"by_id": {}, "row_hashes": set()}
        self.assertEqual(
            cu.validate_reference(ref, str(gov), ledger),
            (False, "path_rejected"))

        # Reparse/symlink attribute detection is synthetic and portable.
        class _Stat(object):
            st_mode = 0o100644
            st_file_attributes = 0x400

        self.assertTrue(cu._is_symlink_or_reparse(_Stat()))

        # Real symlink escape when the platform permits creating one.
        outside = Path(self._tmp.name) / "outside.md"
        _write(outside, "secret\n")
        link = gov / "materials" / "DOC-030" / "artifacts" / "link.md"
        link.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(str(outside), str(link))
        except (OSError, NotImplementedError):
            return
        full, status = cu.safe_governance_path(str(gov), "materials/DOC-030/artifacts/link.md")
        self.assertIsNone(full)
        self.assertEqual(status, "path_rejected")

    def test_real_shaped_row_boundary_disclosure(self):
        target = self._target_line()
        sha = _line_sha(target)
        row = (
            "| DEC-9002 | 2027-01-03 | REL-113 B7 收尾 | "
            "DEC-9001（decision-log.md，行文本 sha256 %s）；"
            "关联 REL-113，叙述提到 DEC-9001 |" % sha)
        _make_gov(self.root, decision_rows=[target, row])
        result = _run_check(self.root)
        self.assertEqual(result["stats"]["passed"], 1)
        reasons = sorted(finding["reason"] for finding in result["findings"])
        # P11 (FEAT-154 / D8, 0.105.0; DEC-713): the DEC row's structural
        # index-2 cell (topic in this fixture; decision-maker in the live
        # ledger) is not scanned.  The two bare ids in the content cell remain.
        self.assertEqual(reasons, ["bare_id", "bare_id"])
        targets = {finding["target"] for finding in result["findings"]}
        self.assertEqual(targets, {"REL-113", "DEC-9001"})
        self.assertIn("bare_id", result["boundary"])
        self.assertIn("收尾", result["boundary"])


class MachineReviewAndScanScopeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "project"

    def _machine_row(self, report_path, pin, *, description=None, basis=None,
                     obligation=None, date="2027-01-03", extra_location=""):
        desc = description or (
            "review-record CLI 机器写入 review 结论记录（round 1）")
        basis = basis or "事实依据：review-record 输出摘要（机器写入）"
        pins = "report_sha256=%s; commit=abcdef123456" % pin
        if obligation:
            pins += "; obligation=%s" % obligation
        location = "%s; review-FEAT-900-R1.md; %s" % (report_path, pins)
        if extra_location:
            location += "; " + extra_location
        return (
            "| REVIEW-FEAT-900-R1 | FEAT-900 | 治理记录 | %s | %s | %s | "
            "Code Reviewer | %s | G11 | APPROVED |"
            % (desc, basis, location, date))

    def test_machine_review_row_valid_pin_passes_and_ignores_metadata(self):
        text = "独立审查报告正文\n"
        full = hashlib.sha256(text.encode("utf-8")).hexdigest()
        row = self._machine_row(
            ".governance/materials/FEAT-900/report.md", full[:12],
            obligation="RECHECK-FEAT-900-R1")
        _make_gov(self.root, evidence_rows=[row],
                  materials={"materials/FEAT-900/report.md": text})
        result = _run_check(self.root)
        stats = result["stats"]
        self.assertEqual(stats["new_rows"], 1)
        self.assertEqual(stats["references"], 1)
        self.assertEqual(stats["passed"], 1)
        self.assertEqual(stats["violations"], 0, result["findings"])
        self.assertEqual(stats["warnings"], 0, result["findings"])
        self.assertEqual(result["findings"], [])

    def test_machine_review_row_body_bare_ids_still_reported(self):
        text = "独立审查报告正文\n"
        full = hashlib.sha256(text.encode("utf-8")).hexdigest()
        row = self._machine_row(
            ".governance/materials/FEAT-900/report.md", full[:12],
            description=("review-record CLI 机器写入 review 结论记录（round 1）"
                         "参见 DEC-9001"),
            basis="事实依据：EVD-2944 与 review-record 输出摘要")
        _make_gov(self.root, evidence_rows=[row],
                  materials={"materials/FEAT-900/report.md": text})
        result = _run_check(self.root)
        self.assertEqual(result["stats"]["references"], 1)
        self.assertEqual(result["stats"]["passed"], 1)
        targets = sorted(finding["target"] for finding in result["findings"])
        self.assertEqual(targets, ["DEC-9001", "EVD-2944"])
        self.assertEqual(result["stats"]["violations"], 2)

    def test_machine_review_row_missing_report_fails_in_window(self):
        row = self._machine_row(
            ".governance/materials/FEAT-900/missing.md", "abcdef123456")
        _make_gov(self.root, evidence_rows=[row])
        result = _run_check(self.root)
        self.assertEqual(result["stats"]["references"], 1)
        self.assertEqual(result["stats"]["passed"], 0)
        self.assertEqual(result["stats"]["violations"], 1)
        finding = result["findings"][0]
        self.assertEqual(finding["reason"], "object_missing")
        self.assertEqual(finding["window"], "fail")

    def test_machine_review_row_pin_mismatch_fails_in_window(self):
        text = "独立审查报告正文\n"
        actual = hashlib.sha256(text.encode("utf-8")).hexdigest()
        wrong = actual[:11] + ("0" if actual[11] != "0" else "1")
        row = self._machine_row(
            ".governance/materials/FEAT-900/report.md", wrong)
        _make_gov(self.root, evidence_rows=[row],
                  materials={"materials/FEAT-900/report.md": text})
        result = _run_check(self.root)
        self.assertEqual(result["stats"]["references"], 1)
        self.assertEqual(result["stats"]["passed"], 0)
        self.assertEqual(result["stats"]["violations"], 1)
        finding = result["findings"][0]
        self.assertEqual(finding["reason"], "report_sha256_mismatch")
        self.assertEqual(finding["window"], "fail")

    def test_machine_review_row_missing_report_respects_warn_window(self):
        row = self._machine_row(
            ".governance/materials/FEAT-900/missing.md", "abcdef123456",
            date="2027-01-01")
        _make_gov(self.root, evidence_rows=[row])
        result = _run_check(self.root)
        self.assertEqual(result["stats"]["violations"], 0)
        self.assertEqual(result["stats"]["warnings"], 1)
        self.assertEqual(result["issue_count"], 0)
        self.assertEqual(result["findings"][0]["window"], "warn")

    def test_machine_review_row_rejects_path_escape(self):
        row = self._machine_row("../outside.md", "abcdef123456")
        _make_gov(self.root, evidence_rows=[row])
        result = _run_check(self.root)
        self.assertEqual(result["stats"]["violations"], 1)
        self.assertEqual(result["findings"][0]["reason"], "path_rejected")

    def test_decision_scans_only_content_and_basis(self):
        row = (
            "| DEC-9100 | 2027-01-03 | Coordinator（按 DEC-578、DEC-705 授权） | "
            "内容参见 DEC-9001 | 依据见 EVD-2944 |")
        _make_gov(self.root, decision_rows=[row])
        result = _run_check(self.root)
        targets = sorted(finding["target"] for finding in result["findings"])
        self.assertEqual(targets, ["DEC-9001", "EVD-2944"])
        self.assertNotIn("DEC-578", targets)
        self.assertNotIn("DEC-705", targets)

    def test_non_record_tokens_are_not_bare_id_findings(self):
        row = (
            "| DEC-9101 | 2027-01-03 | Coordinator | "
            "标准 SHA-256 与 UTF-8、K-1、P0-1、M-0、R1-20261213 | "
            "依据 SHA-256、UTF-8 |")
        _make_gov(self.root, decision_rows=[row])
        result = _run_check(self.root)
        self.assertEqual(result["findings"], [])

    def test_closeout_evd_scans_description_basis_location_only(self):
        row = (
            "| EVD-9100 | REL-109 | 治理收尾 | 验证 DEC-9001 | "
            "描述见 EVD-2944 | 位置见 RISK-037 | dev | 2027-01-03 | G5 | 备注 |")
        _make_gov(self.root, evidence_rows=[row])
        result = _run_check(self.root)
        targets = sorted(finding["target"] for finding in result["findings"])
        self.assertEqual(targets, ["DEC-9001", "EVD-2944", "RISK-037"])
        self.assertNotIn("REL-109", targets)

    def test_non_machine_review_row_uses_generic_grammar(self):
        row = (
            "| REVIEW-FEAT-900-R0 | FEAT-900 | 治理记录 | 结论参见 DEC-9001 | "
            "事实依据见 EVD-2944 | loc 提到 RISK-037 | Code Reviewer | "
            "2027-01-03 | G11 | APPROVED |")
        _make_gov(self.root, evidence_rows=[row])
        result = _run_check(self.root)
        targets = sorted(finding["target"] for finding in result["findings"])
        self.assertEqual(targets, ["DEC-9001", "EVD-2944", "RISK-037"])
        self.assertNotIn("FEAT-900", targets)


    def test_machine_review_metadata_masking_is_exact(self):
        # P2-5: trailing bare ids after the review filename and commit pin
        # must stay visible; only exact metadata tokens are masked.
        text = "独立审查报告正文\n"
        full = hashlib.sha256(text.encode("utf-8")).hexdigest()
        pin = full[:12]
        evidence = (
            ".governance/materials/FEAT-900/report.md; "
            "review-FEAT-900-R1.md DEC-9001; "
            "report_sha256=%s; commit=abcdef123456 DEC-9002; "
            "notes.md EVD-2944" % pin)
        row = (
            "| REVIEW-FEAT-900-R1 | FEAT-900 | 治理记录 | "
            "review-record CLI 机器写入 review 结论记录（round 1） | "
            "事实依据：review-record 输出摘要（机器写入） | %s | "
            "Code Reviewer | 2027-01-03 | G11 | APPROVED |" % evidence)
        _make_gov(self.root, evidence_rows=[row],
                  materials={"materials/FEAT-900/report.md": text})
        result = _run_check(self.root)
        self.assertEqual(result["stats"]["references"], 1)
        self.assertEqual(result["stats"]["passed"], 1)
        targets = sorted(finding["target"] for finding in result["findings"])
        self.assertEqual(targets, ["DEC-9001", "DEC-9002", "EVD-2944"])
        self.assertEqual(result["stats"]["violations"], 3)


class SectionAndRegistrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "section project"

    def test_section_counts_violations_and_quick_skips(self):
        # FEAT-152 / D6 (design §7.5): a FAIL-window violation is counted and
        # rendered as [FAIL]; the quick path still skips with zero.
        _make_gov(self.root, decision_rows=[
            "| DEC-9002 | 2027-01-03 | 裸提 | 参见 DEC-9001 |"])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            count = section_44_citation_origin(
                str(self.root), SimpleNamespace(quick=False))
        self.assertEqual(count, 1)
        text = output.getvalue()
        self.assertIn("Check 44: Citation Origin", text)
        self.assertIn("posture: fail", text)
        self.assertIn("[FAIL]", text)
        self.assertIn("bare_id", text)
        self.assertIn("检测边界", text)

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            count = section_44_citation_origin(
                str(self.root), SimpleNamespace(quick=True))
        self.assertEqual(count, 0)
        self.assertIn("[SKIP] Check 44", output.getvalue())

    def test_section_honors_active_release_scope_narrowing(self):
        # FEAT-152 R0 P1-1: Check 44 is class B; with an active release scope
        # the section must narrow to this release's tasks before counting and
        # rendering (out-of-scope FIX-901 rows excluded).
        rows = [
            "| EVD-9101 | FIX-900 | 治理收尾 | 验证 | 参见 DEC-9001 | loc | dev | 2027-01-03 | G5 | 备注 |",
            "| EVD-9102 | FIX-901 | 治理收尾 | 验证 | 参见 DEC-9001 | loc | dev | 2027-01-03 | G5 | 备注 |",
        ]
        _make_gov(self.root, evidence_rows=rows)
        raw = _run_check(self.root)
        # P11 (FEAT-154 / D8, 0.105.0; DEC-713): the task column (FIX-900 /
        # FIX-901) is row identity, not a citation; each row still carries one
        # bare DEC-9001 in its description cell -> 2 raw violations.
        self.assertEqual(raw["stats"]["violations"], 2)
        scope = release_scope.ReleaseScope(
            version="test", task_ids=frozenset({"FIX-900"}))
        release_scope.activate(scope)
        try:
            narrowed = release_scope.narrow("44", _run_check(self.root))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                count = section_44_citation_origin(
                    str(self.root), SimpleNamespace(quick=False))
        finally:
            release_scope.activate(None)
        text = output.getvalue()
        self.assertEqual(narrowed["stats"]["violations"], 1)
        self.assertEqual(count, narrowed["issue_count"])
        self.assertEqual(count, 1)
        self.assertIn("FIX-900", text)
        self.assertNotIn("FIX-901", text)
        self.assertIn("violations: 1", text)

    def test_section_pass_summary_and_finding_cap(self):
        rows = [
            "| DEC-%04d | 2027-01-03 | 裸提 | 参见 DEC-9001 |" % (9100 + i)
            for i in range(10)
        ]
        _make_gov(self.root, decision_rows=rows)
        result = _run_check(self.root)
        # FEAT-152 / D6: ten FAIL-window rows -> ten violations, display cap 8.
        self.assertEqual(result["stats"]["violations"], 10)
        self.assertEqual(result["stats"]["findings_omitted"], 2)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            section_count = section_44_citation_origin(str(self.root), SimpleNamespace(quick=False))
        text = output.getvalue()
        self.assertEqual(section_count, 10)
        self.assertEqual(text.count("[bare_id]"), 8)
        self.assertIn("and 2 more violations", text)

    def test_registration_quickscan_and_contract_snapshot(self):
        spec = reg.check_spec("44")
        self.assertEqual(spec.loader, "checks.citation_domain.check_citation_origin")
        # FEAT-152 / D6 (design §7.5): FAIL posture — BLOCKING floor, no longer advisory.
        self.assertEqual(spec.severity_floor, reg.SEVERITY_FLOOR_BLOCKING)
        self.assertNotIn("44", reg.ADVISORY_SEGMENTS)
        self.assertIn("checks.citation_domain", reg.LOADER_WHITELIST)
        self.assertEqual(qr.exclusion_reason_code("44"), "HOST_CITATION_FULL_ONLY")
        self.assertNotIn("quick", qr.segment("44").modes)
        import json

        snapshot = json.loads(
            (_INFRA_DIR / "contract_matrix" / "snapshots.json")
            .read_text(encoding="utf-8"))
        segments = snapshot["faces"]["check_segments"]
        # P11 count adaptation (FEAT-148 / D11a, 0.105.0): Check 45
        # (External Evidence Body Existence & Fingerprint) appended to the
        # frozen check-segment list; count 74 -> 75, last id 44 -> 45.
        # P11 (FEAT-154 / D8, 0.105.0): Check 46 (Closeout Consistency)
        # appended; count 75 -> 76, last id 45 -> 46.
        self.assertEqual(segments["count"], 76)
        self.assertEqual(segments["ids"][-1], "46")
        self.assertEqual(segments["ids"][-2], "45")
        self.assertEqual(segments["ids"][-3], "44")
        self.assertEqual(segments["titles"]["44"], "Citation Origin")
        self.assertEqual(segments["titles"]["45"],
                         "External Evidence Body Existence & Fingerprint")
        self.assertEqual(segments["titles"]["46"], "Closeout Consistency")

    def test_fail_window_row_counts_into_the_engine_total(self):
        # FEAT-152 / D6 (design §7.5): a row dated AFTER the FAIL date with a
        # bare id is a violation — posture FAIL, issue_count counts it, the
        # health section adds it to the engine counter, and the check is class B.
        _make_gov(self.root, decision_rows=[
            "| DEC-9002 | 2027-01-03 | 裸提 | 参见 DEC-9001 |"])
        result = _run_check(self.root)
        self.assertGreater(result["stats"]["violations"], 0)
        self.assertEqual(result["stats"]["fail_rows"], 1)
        self.assertEqual(result["posture"], "fail")
        self.assertEqual(result["severity"], "FAIL")
        self.assertEqual(result["issue_count"], result["stats"]["violations"])
        self.assertEqual(cd.POSTURE_SEVERITY, "FAIL")
        self.assertEqual(cd.CITATION_ISSUE_COUNT, 0)  # the quick-skip path still contributes 0
        from release_gate_classes import class_of_check
        self.assertEqual(class_of_check("44"), "B")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            section_count = section_44_citation_origin(
                str(self.root), SimpleNamespace(quick=False))
        self.assertEqual(section_count, result["issue_count"])
        self.assertIn("[FAIL]", output.getvalue())
        # Simulated full-check aggregate: violations move the total.
        self.assertEqual(7 + section_count, 7 + result["issue_count"])

    def test_warn_window_rows_are_grandfathered_and_never_counted(self):
        # Rows written up to the FAIL date under the 0.104.0 WARN posture stay
        # WARN: disclosed, not counted (the migration boundary design §7.5).
        _make_gov(self.root, decision_rows=[
            "| DEC-9003 | 2027-01-01 | 裸提 | 参见 DEC-9001 |",
            "| DEC-9004 | 2026-12-31 | 裸提 | 参见 DEC-9001 |"])
        result = _run_check(self.root)
        self.assertEqual(result["stats"]["warn_window_rows"], 1)
        self.assertEqual(result["stats"]["fail_rows"], 0)
        self.assertEqual(result["stats"]["warnings"], 1)
        self.assertEqual(result["stats"]["violations"], 0)
        self.assertEqual(result["issue_count"], 0)
        self.assertEqual(result["severity"], "WARN")
        self.assertTrue(all(f["window"] == "warn" for f in result["findings"]))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(section_44_citation_origin(
                str(self.root), SimpleNamespace(quick=False)), 0)
        # the historical row (on the effective date) is skipped entirely
        self.assertEqual(result["stats"]["skipped_historical"], 1)

    def test_fail_date_is_injectable_and_violations_sort_first(self):
        _make_gov(self.root, decision_rows=[
            "| DEC-9005 | 2027-01-05 | 裸提 | 参见 DEC-9001 |",
            "| DEC-9006 | 2027-01-02 | 裸提 | 参见 DEC-9001 |"])
        result = _run_check(self.root, effective_date="2027-01-01", fail_date="2027-01-04")
        self.assertEqual(result["fail_date"], "2027-01-04")
        windows = [f["window"] for f in result["findings"]]
        self.assertEqual(windows.count("fail"), 1)
        self.assertEqual(windows.count("warn"), 1)
        self.assertEqual(windows[0], "fail")

    def test_real_governance_read_only_trial(self):
        """Real repo: zero FAIL-window violations.

        FEAT-152 / D6 (P11): the D2 form asserted ``new_rows == 0`` and
        ``warnings == 0`` — a snapshot of an empty WARN window that D5's
        2027-01-01 review rows legitimately broke. Under the FAIL posture the
        invariant that matters is "no row after the FAIL date violates the
        citation grammar"; WARN-window findings are disclosures by design.
        """
        gov = _REPO_ROOT / ".governance"
        if not gov.is_dir():
            self.skipTest("local .governance not present")
        result = cd.check_citation_origin(str(_REPO_ROOT))
        self.assertEqual(result["posture"], "fail")
        self.assertEqual(result["stats"]["violations"], 0, result["findings"])
        self.assertEqual(result["issue_count"], 0)
        self.assertTrue(all(f["window"] != "fail" for f in result["findings"]))


if __name__ == "__main__":
    unittest.main()
