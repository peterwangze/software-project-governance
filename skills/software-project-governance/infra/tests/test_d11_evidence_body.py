"""FEAT-148 (0.105.0 D11a/D11b) — external evidence body + receipt/observation convergence tests."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA = _HERE.parent
if str(_INFRA) not in sys.path:
    sys.path.insert(0, str(_INFRA))

import evidence_body as eb  # noqa: E402
import governance_store as gs  # noqa: E402
import plan_impact  # noqa: E402
import receipt_sealing  # noqa: E402
from checks import evidence_body_domain as check45  # noqa: E402
from checks import evidence_domain as ed  # noqa: E402
from checks import review_domain as rd  # noqa: E402
from resolve_entry import read_active_version  # noqa: E402
import cleanup as cleanup_mod  # noqa: E402
import recommendation_checks  # noqa: E402

# DEC-213③: derive the active version at runtime (no literal pin).
_ACTIVE_VERSION = read_active_version() or "0.0.0"


GOAL = "目标对齐：" + ("D11 外置正文验证目标对齐段落" * 4)
IMPACT = "用户影响：获得=自动生效；感知=证据读取更清楚；体验变化=否；迁移指南=不需要。"
FACTS = {
    "commands": [{
        "cmd": "python -m unittest", "exit_code": 0,
        "summary": "all tests passed in the probe",
        "log_path": "materials/FEAT-148/raw/probe.log",
    }],
    "files_changed": ["skills/software-project-governance/infra/evidence_body.py"],
    "diff_summary": "external evidence body helper and writer integration",
    "review": {"applicability": "REQUIRED",
               "conclusion": "APPROVED_WITH_NOTES",
               "reviewer": "Code Reviewer"},
}


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _make_gov(tmp, *, evidence_rows=""):
    gov = tmp / ".governance"
    _write(
        gov / "evidence-log.md",
        "# 当前项目证据记录\n\n"
        "| id | task | type | description | basis | artifacts | actor | date | gate | conclusion |\n"
        "| EVD-1 | FIX-900 | 产品代码 | 旧行 目标对齐：占位描述文本需要超过三十个字符才能通过校验规则 用户影响：获得=自动生效；感知=占位；体验变化=否；迁移指南=不需要。 | 事实依据：旧行依据 | 某工件 | dev | 2026-08-02 | G11 | ✅ 完成 |\n"
        + evidence_rows)
    _write(gov / "plan-tracker.md",
           "## 当前活跃事项\n\n| 优先级 | 任务ID | 标题 | 依赖 | 目标版本 | 闭环路径 | 状态 |\n"
           "| --- | --- | --- | --- | --- | --- | --- |\n"
           "| P1 | FEAT-148 | D11 | — | 0.105.0 | dev | 🆕 待启动 |\n")
    _write(gov / "decision-log.md", "# 决策\n\n| 编号 | 日期 | 决策人 | 决策内容 | 依据 |\n")
    _write(gov / "risk-log.md", "# 风险\n")
    _write(gov / "agent-locks.json", json.dumps(
        {"active_tasks": {}, "file_locks": {}}, ensure_ascii=False))
    return gov


def _large_inputs():
    facts = json.dumps(FACTS, ensure_ascii=False, separators=(",", ":"))
    description = (
        "目标对齐：D11 大正文样本验证外置后热行保留指针摘要与旧版读取锚点，"
        "目标段落保持可读。" + IMPACT + ("补充说明段落 " * 80)
        + " 结构化事实：" + facts)
    basis = "事实依据：" + ("命令输出摘录 " * 200) + "END"
    return description, basis


def _append(gov, *, description, basis, operation_id=None, date="2027-01-01",
            task_id="FEAT-148", evd_type="验证",
            artifacts="docs/reviews/r.md", review_records=()):
    return gs.evidence_append(
        task_id=task_id, evd_type=evd_type, description=description,
        basis=basis, artifacts=artifacts, actor="governance-store",
        date=date, gate="G11", conclusion="✅ 完成", refs=[],
        governance_dir=gov, repo_root=gov.parent,
        operation_id=operation_id, review_records=review_records)


def _last_row(gov):
    rows = [line for line in (gov / "evidence-log.md").read_text(
        encoding="utf-8").splitlines() if line.startswith("| EVD-")]
    return rows[-1]


class ExternalBodyHelperUnitTests(unittest.TestCase):
    def test_thresholds_and_payload_plan(self):
        cells = ["EVD-2", "FEAT-148", "验证", "目标对齐：" + ("长" * 400),
                 "事实依据：短依据"] + ["x"] * 5
        plan = eb.plan_externalization(
            cells, task_id="FEAT-148", operation_id="op-" + "a" * 32,
            render_row=gs._render_row)
        self.assertIsNotNone(plan)
        self.assertIn("description", plan["fields"])
        self.assertEqual(plan["relative_path"],
                         "materials/FEAT-148/artifacts/op-" + "a" * 32 + ".json")
        self.assertLessEqual(plan["hot_row_bytes"], eb.ROW_THRESHOLD_BYTES)
        self.assertEqual(plan["payload"]["description"], cells[3])
        self.assertIn("sha256 " + plan["sha256"],
                      plan["hot_cells"][3])
        self.assertIn("目标对齐：", plan["hot_cells"][3])
        _summary = eb.summary_text(cells[3])
        self.assertTrue(_summary)
        self.assertLessEqual(eb.utf8_len(_summary), eb.SUMMARY_MAX_BYTES)

    def test_row_threshold_externalizes_remaining_largest_field(self):
        # Both fields under the field threshold; row still > 2 KB.
        desc = ("目标对齐：" + ("中" * 100) + " " + IMPACT
                + ("叙述段落 " * 45))
        basis = "事实依据：" + ("短日志" * 100)
        self.assertLessEqual(eb.utf8_len(desc), eb.FIELD_THRESHOLD_BYTES)
        self.assertLessEqual(eb.utf8_len(basis), eb.FIELD_THRESHOLD_BYTES)
        cells = ["EVD-2", "FEAT-148", "验证", desc, basis,
                 "a" * 400, "actor", "2027-01-01", "G11", "✅ 完成"]
        render = lambda c: gs._render_row(c)
        self.assertGreater(eb.utf8_len(render(cells)), eb.ROW_THRESHOLD_BYTES)
        plan = eb.plan_externalization(
            cells, task_id="FEAT-148", operation_id="op-" + "b" * 32,
            render_row=render)
        self.assertIsNotNone(plan)
        self.assertTrue(plan["fields"])
        self.assertLessEqual(plan["hot_row_bytes"], eb.ROW_THRESHOLD_BYTES)

    def test_small_row_not_externalized(self):
        cells = ["EVD-2", "FEAT-148", "验证", "目标对齐：" + ("普通" * 40),
                 "事实依据：普通依据", "a.md", "actor", "2027-01-01", "G11",
                 "✅ 完成"]
        self.assertIsNone(eb.plan_externalization(
            cells, task_id="FEAT-148", operation_id="op-" + "c" * 32,
            render_row=gs._render_row))

    def test_anchor_and_marker_preservation(self):
        desc = GOAL + " " + IMPACT + " 结构化事实：" + json.dumps(
            FACTS, ensure_ascii=False)
        basis = "事实依据：" + ("长依据" * 300) + " path-switch evidence: trigger_id=t1; trigger_review=REVIEW-FEAT-1-R0; switch_type=narrow-step; line=record_only; unresolved_findings=x （机器写入：governance-store evidence-append op-" + "d" * 32 + "；schema v1）"
        hot_desc = eb.hot_description_cell(
            desc, "materials/FEAT-148/artifacts/op-1.json", "a" * 64)
        self.assertIn("目标对齐：", hot_desc)
        self.assertIn("用户影响：", hot_desc)
        self.assertIn("sha256 " + "a" * 64, hot_desc)
        hot_basis = eb.hot_basis_cell(
            basis, "materials/FEAT-148/artifacts/op-1.json", "a" * 64)
        self.assertIn("事实依据：", hot_basis)
        self.assertIn("path-switch evidence:", hot_basis)
        self.assertTrue(hot_basis.rstrip().endswith("）"))
        self.assertIn("机器写入：governance-store evidence-append",
                      hot_basis)
        from checks.evidence_domain import parse_evidence_writer_marker
        self.assertIsNotNone(parse_evidence_writer_marker(hot_basis))


class ExternalBodyWriterTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.gov = _make_gov(self.tmp)

    def tearDown(self):
        self._td.cleanup()

    def test_large_append_externalizes_and_verifies(self):
        desc, basis = _large_inputs()
        op = "op-" + "1" * 32
        result = _append(self.gov, description=desc, basis=basis,
                         operation_id=op)
        self.assertFalse(result.get("error"), result)
        self.assertIn("external_body", result)
        plan = result["external_body"]
        self.assertTrue(plan["written"])
        self.assertEqual(plan["path"],
                         "materials/FEAT-148/artifacts/%s.json" % op)
        artifact = self.gov / "materials" / "FEAT-148" / "artifacts" / (
            op + ".json")
        self.assertTrue(artifact.is_file())
        payload = json.loads(artifact.read_text(encoding="utf-8"))
        self.assertEqual(payload["description"], desc)
        # The stored basis cell is the full basis cell (label included).
        self.assertTrue(payload["basis"].startswith("事实依据："))
        self.assertIn(basis[len("事实依据："):],
                      payload["basis"])
        row = _last_row(self.gov)
        self.assertLessEqual(eb.utf8_len(row), eb.ROW_THRESHOLD_BYTES)
        self.assertIn("materials/FEAT-148/artifacts/%s.json" % op, row)
        self.assertIn("sha256 " + plan["sha256"], row)
        # D11a/B3: exactly one pointer in the row even when both fields are
        # externalized; both fields still resolve from the same artifact.
        self.assertEqual(len(eb.find_pointers(row)), 1)
        self.assertNotIn("materials/FEAT-148/artifacts/", row.split("|")[5])
        # Old-version-read anchors remain in the hot row.
        self.assertIn("目标对齐：", row)
        self.assertIn("用户影响：", row)
        self.assertIn("事实依据：", row)
        self.assertIn("机器写入：governance-store evidence-append %s" % op,
                      row)
        # Shared reader resolves the full body.
        resolved = eb.resolve_row_fields(
            row.split("|")[4].strip(), row.split("|")[5].strip(), self.gov)
        self.assertEqual(resolved["issues"], [])
        self.assertEqual(resolved["description"], desc)
        self.assertTrue(resolved["fact_basis"].startswith("事实依据："))

    def test_dry_run_writes_nothing(self):
        desc, basis = _large_inputs()
        op = "op-" + "2" * 32
        before = (self.gov / "evidence-log.md").read_bytes()
        result = _append(self.gov, description=desc, basis=basis,
                         operation_id=op, date="2027-01-01")
        self.assertFalse(result.get("error"))
        # Real run happened; now dry-run a different op.
        op2 = "op-" + "3" * 32
        before2 = (self.gov / "evidence-log.md").read_bytes()
        dry = gs.evidence_append(
            task_id="FEAT-148", evd_type="验证", description=desc,
            basis=basis, artifacts="docs/reviews/r.md", date="2027-01-01",
            gate="G11", conclusion="✅ 完成", refs=[],
            governance_dir=self.gov, repo_root=self.gov.parent,
            operation_id=op2, dry_run=True)
        self.assertTrue(dry.get("dry_run"))
        self.assertIn("materials/FEAT-148/artifacts/%s.json" % op2,
                      dry["row"])
        self.assertEqual((self.gov / "evidence-log.md").read_bytes(), before2)
        self.assertFalse((self.gov / "materials" / "FEAT-148" / "artifacts" /
                          (op2 + ".json")).exists())
        self.assertNotEqual(before, before2)

    def test_body_write_failure_leaves_no_row(self):
        desc, basis = _large_inputs()
        op = "op-" + "4" * 32
        before = (self.gov / "evidence-log.md").read_bytes()
        real = gs._atomic_write_bytes

        def fail_artifact(path, data):
            if "/artifacts/" in str(path).replace("\\", "/"):
                raise OSError("disk full")
            return real(path, data)

        with mock.patch.object(gs, "_atomic_write_bytes",
                               side_effect=fail_artifact):
            result = _append(self.gov, description=desc, basis=basis,
                             operation_id=op)
        self.assertTrue(result.get("error"))
        self.assertIn("external body write failed", result.get("detail", ""))
        self.assertEqual((self.gov / "evidence-log.md").read_bytes(), before)
        materials = self.gov / "materials"
        self.assertFalse(materials.exists()
                         and any(materials.rglob("*.json")))

    def test_row_write_failure_leaves_unreferenced_artifact_warn(self):
        desc, basis = _large_inputs()
        op = "op-" + "5" * 32
        before = (self.gov / "evidence-log.md").read_bytes()
        real = gs._atomic_write_bytes

        def fail_row(path, data):
            if str(path).replace("\\", "/").endswith("evidence-log.md"):
                raise OSError("row write failed")
            return real(path, data)

        with mock.patch.object(gs, "_atomic_write_bytes",
                               side_effect=fail_row):
            with self.assertRaises((OSError, Exception)):
                _append(self.gov, description=desc, basis=basis,
                        operation_id=op)
        self.assertEqual((self.gov / "evidence-log.md").read_bytes(), before)
        artifact = (self.gov / "materials" / "FEAT-148" / "artifacts" /
                    (op + ".json"))
        self.assertTrue(artifact.is_file())
        result = check45.check_external_evidence_body(
            self.tmp, effective_date="2026-12-31")
        self.assertTrue(any(item["path"].endswith(op + ".json")
                            for item in result["unreferenced"]))
        self.assertTrue(artifact.is_file())  # report only, never delete

    def test_replay_and_conflict_preserve_artifact(self):
        desc, basis = _large_inputs()
        op = "op-" + "6" * 32
        first = _append(self.gov, description=desc, basis=basis,
                        operation_id=op)
        self.assertFalse(first.get("error"))
        replay = _append(self.gov, description=desc, basis=basis,
                         operation_id=op)
        self.assertTrue(replay.get("replayed"))
        rows = [line for line in (self.gov / "evidence-log.md").read_text(
            encoding="utf-8").splitlines() if line.startswith("| EVD-")]
        self.assertEqual(len([r for r in rows if op in r]), 1)
        different = _append(self.gov, description=desc + " 变化",
                            basis=basis, operation_id=op)
        self.assertTrue(different.get("error"))
        self.assertEqual(different.get("code"), "operation_id_conflict")


class ReaderAdaptationTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.gov = _make_gov(self.tmp)
        desc, basis = _large_inputs()
        res = _append(self.gov, description=desc, basis=basis,
                      operation_id="op-" + "7" * 32)
        self.assertFalse(res.get("error"), res)
        self.row = _last_row(self.gov)
        self.desc_full = desc

    def tearDown(self):
        self._td.cleanup()

    def test_parse_evidence_row_resolves_external_body(self):
        from plan_task_selection import _split_governance_table_row
        from governance_archive_data import expand_task_ids
        parsed = plan_impact.parse_evidence_row(
            self.row, split_row=_split_governance_table_row,
            expand_task_ids=expand_task_ids, governance_dir=self.gov)
        self.assertEqual(parsed["description"], self.desc_full)
        self.assertNotIn("body_issues", parsed)

    def test_missing_body_reported_by_readers(self):
        artifact = next((self.gov / "materials" / "FEAT-148" /
                         "artifacts").glob("*.json"))
        artifact.unlink()
        from plan_task_selection import _split_governance_table_row
        from governance_archive_data import expand_task_ids
        parsed = plan_impact.parse_evidence_row(
            self.row, split_row=_split_governance_table_row,
            expand_task_ids=expand_task_ids, governance_dir=self.gov)
        self.assertIn("body_issues", parsed)
        self.assertIn("外置正文缺失", parsed["body_issues"][0]["text"])
        # Check 18 fact grounding reports FAIL explicitly.
        entries = [{
            "evd_id": "EVD-2", "task_id": "FEAT-148",
            "description": parsed["description"],
            "fact_basis": parsed["fact_basis"],
            "file_location": "docs/reviews/r.md",
            "raw_line": self.row,
            "body_issues": parsed["body_issues"],
        }]
        # Mock the production binding layer (workflow_composition installs
        # _grounding_inputs/_structured_inputs at import time), so this test
        # is independent of whether verify_workflow was imported first.
        with mock.patch.object(
                ed, "_grounding_inputs",
                return_value=(lambda: entries, ed.FACT_BASIS_RE,
                              ed.resolve_first_ungrounded_claim())), \
             mock.patch.object(ed, "_governance_directory",
                               return_value=self.gov):
            result = ed.check_fact_grounding()
        self.assertFalse(result["pass"])
        self.assertEqual(result["entries"][0]["status"], "FAIL")
        self.assertIn("外置正文缺失",
                      " ".join(result["entries"][0]["issues"]))
        # Check 18b also fails closed.
        with mock.patch.object(
                ed, "_structured_inputs",
                return_value=(lambda: entries, lambda _line: False)), \
             mock.patch.object(ed, "_governance_directory",
                               return_value=self.gov):
            structured = ed.check_structured_evidence()
        self.assertFalse(structured["pass"])
        self.assertEqual(structured["entries"][0]["status"], "FAIL")

    def test_check45_status_paths(self):
        valid = check45.check_external_evidence_body(
            self.tmp, effective_date="2026-12-31")
        self.assertEqual(valid["severity"], "PASS")
        self.assertEqual(valid["stats"]["pointer_rows"], 1)
        self.assertEqual(valid["stats"]["pointers"], 1)
        self.assertEqual(valid["stats"]["verified"], 1)

        artifact = (self.gov / "materials" / "FEAT-148" / "artifacts" /
                    ("op-" + "7" * 32 + ".json"))
        original = artifact.read_bytes()
        artifact.write_bytes(original.replace(b"D11", b"D12", 1))
        mismatch = check45.check_external_evidence_body(
            self.tmp, effective_date="2026-12-31")
        self.assertEqual(mismatch["severity"], "FAIL")
        self.assertGreaterEqual(mismatch["issue_count"], 1)
        self.assertTrue(any(item["status"] == "fingerprint_mismatch"
                            for item in mismatch["findings"]))

        artifact.unlink()
        missing = check45.check_external_evidence_body(
            self.tmp, effective_date="2026-12-31")
        self.assertEqual(missing["severity"], "FAIL")
        self.assertTrue(any(item["status"] == "missing"
                            for item in missing["findings"]))

    def test_check45_historical_pointer_row_is_warn_not_counted(self):
        desc, basis = _large_inputs()
        res = _append(self.gov, description=desc, basis=basis,
                      operation_id="op-" + "8" * 32, date="2026-12-20")
        self.assertFalse(res.get("error"))
        artifact = (self.gov / res["external_body"]["path"])
        artifact.unlink()
        result = check45.check_external_evidence_body(
            self.tmp, effective_date="2026-12-31")
        self.assertEqual(result["severity"], "WARN")
        self.assertEqual(result["issue_count"], 0)
        self.assertTrue(any(item["window"] == "historical"
                            for item in result["findings"]))


class CleanupAndBackupTests(unittest.TestCase):
    def test_cleanup_hard_excludes_artifacts(self):
        self.assertTrue(cleanup_mod._is_evidence_artifact_path(
            ".governance/materials/FEAT-148/artifacts/op-1.json"))
        self.assertTrue(cleanup_mod._is_evidence_artifact_path(
            "materials/FEAT-148/artifacts/op-1.json"))
        self.assertFalse(cleanup_mod._is_evidence_artifact_path(
            "materials/FEAT-148/review.md"))
        kept = cleanup_mod._strip_protected([
            ".governance/materials/FEAT-148/artifacts/op-1.json",
            "skills/foo.py",
        ])
        self.assertEqual(kept, ["skills/foo.py"])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            art = root / "skills" / "materials" / "T" / "artifacts" / "x.json"
            art.parent.mkdir(parents=True)
            art.write_text("{}", encoding="utf-8")
            actual = cleanup_mod.scan_actual(root, set(), {"skills"})
            self.assertNotIn("skills/materials/T/artifacts/x.json", actual)

    def test_backup_manifest_includes_artifacts(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = _make_gov(tmp)
            desc, basis = _large_inputs()
            res = _append(gov, description=desc, basis=basis,
                          operation_id="op-" + "9" * 32)
            self.assertFalse(res.get("error"))
            entries = eb.backup_manifest_entries(gov)
            self.assertTrue(any("materials/FEAT-148/artifacts/" in item
                                for item in entries))
            self.assertIn("evidence-log.md", entries)


class ReceiptSealingTests(unittest.TestCase):
    def test_seal_moves_task_receipts_to_cold_file(self):
        with tempfile.TemporaryDirectory() as td:
            gov = Path(td) / ".governance"
            gov.mkdir(parents=True)
            ledger = {
                "schema_version": 1,
                "operations": {
                    "op-" + "a" * 32: {
                        "schema_version": 1, "command": "evidence-append",
                        "task_id": "FEAT-148", "status": "ok",
                        "input_fingerprint": "0" * 64,
                        "result": {"operation_id": "op-" + "a" * 32,
                                   "code": "ok"},
                    },
                    "op-" + "b" * 32: {
                        "schema_version": 1, "command": "evidence-append",
                        "task_id": "OTHER-1", "status": "ok",
                        "input_fingerprint": "1" * 64,
                        "result": {"operation_id": "op-" + "b" * 32,
                                   "code": "ok"},
                    },
                },
            }
            (gov / "governance-store-ops.json").write_text(
                json.dumps(ledger), encoding="utf-8")
            result = receipt_sealing.seal_task_receipts(gov, "FEAT-148")
            self.assertEqual(result["sealed"], 1)
            cold = json.loads((gov / "archive" / "receipts" /
                               "receipts-FEAT-148.json").read_text(
                                   encoding="utf-8"))
            self.assertIn("op-" + "a" * 32, cold["operations"])
            self.assertEqual(
                cold["operations"]["op-" + "a" * 32],
                ledger["operations"]["op-" + "a" * 32])
            hot = json.loads((gov / "governance-store-ops.json").read_text(
                encoding="utf-8"))
            self.assertNotIn("op-" + "a" * 32, hot["operations"])
            self.assertIn("op-" + "b" * 32, hot["operations"])
            self.assertIsNotNone(receipt_sealing.lookup_cold_receipt(
                gov, "FEAT-148", "op-" + "a" * 32))
            again = receipt_sealing.seal_task_receipts(gov, "FEAT-148")
            self.assertEqual(again["sealed"], 0)


class ObservationConvergenceTests(unittest.TestCase):
    def test_zero_hit_observation_not_appended_and_state_holds_result(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = _make_gov(tmp)
            # Seed a shadow repo so write guard can run; call the internal
            # face via governance_write_shapes directly.
            from governance_write_shapes import check_governance_write_shapes
            from delivery_check_bindings import (
                _load_execution_packets, _execution_packet_field_issues)
            from workflow_guard_bindings import (
                _plan_tracker_task_row_issues, _evidence_machine_row_issues,
                check_agent_locks_format, _reconcile_row_families,
                _write_guard_state_json)
            import pin_ledger

            def checks():
                from governance_write_shapes import StructureChecks
                return StructureChecks(
                    _plan_tracker_task_row_issues,
                    _evidence_machine_row_issues,
                    check_agent_locks_format,
                    _load_execution_packets,
                    _execution_packet_field_issues)

            plugin_root = _INFRA.parents[2]
            result = check_governance_write_shapes(
                gov, gov / "plan-tracker.md", plugin_root,
                checks=checks(), pin_ledger=pin_ledger,
                reconcile=_reconcile_row_families,
                state_filename=".write-guard-state.json",
                deferred_filename=".write-guard-deferred-ledger.jsonl",
                encode_baseline=_write_guard_state_json,
                persist_state=True, deferred_ledger=True)
            # First run: amnesty baseline + zero-hit observation → ledger file
            # not created.
            self.assertFalse(
                (gov / ".write-guard-deferred-ledger.jsonl").exists())
            state = json.loads((gov / ".write-guard-state.json").read_text(
                encoding="utf-8"))
            self.assertIn("observation_face", state)
            self.assertIn("surfaces", state["observation_face"])
            self.assertEqual(state["observation_face"]["hits"], 0)
            # A fired deferred hit still records a ledger entry.
            desc = "目标对齐：" + ("长" * 400) + " 登记待以后处理"
            row = ("| EVD-8101 | FEAT-148 | 治理记录 | %s | 事实依据：测试 | x "
                   "| dev | 2027-01-01 | G11 | ok |\n" % desc)
            with open(gov / "evidence-log.md", "a", encoding="utf-8") as fh:
                fh.write(row)
            check_governance_write_shapes(
                gov, gov / "plan-tracker.md", plugin_root,
                checks=checks(), pin_ledger=pin_ledger,
                reconcile=_reconcile_row_families,
                state_filename=".write-guard-state.json",
                deferred_filename=".write-guard-deferred-ledger.jsonl",
                encode_baseline=_write_guard_state_json,
                persist_state=True, deferred_ledger=True)
            ledger_path = gov / ".write-guard-deferred-ledger.jsonl"
            self.assertTrue(ledger_path.is_file())
            lines = [json.loads(line) for line in ledger_path.read_text(
                encoding="utf-8").splitlines() if line.strip()]
            self.assertTrue(any(item.get("kind") == "deferred_hit"
                                for item in lines))


class Check45RegistrationSmokeTests(unittest.TestCase):
    def test_registry_and_quickscan_have_check45(self):
        import registry
        import quickscan_registry as qr
        import release_gate_classes
        self.assertIn("45", registry.segment_ids())
        self.assertIn("45", qr._BY_ID)
        self.assertEqual(release_gate_classes.class_of_check("45"), "B")
        spec = registry._BY_CHECK_ID[registry.CHECK_ID_PREFIX + "45"]
        self.assertEqual(spec.loader,
                         "checks.evidence_body_domain.check_external_evidence_body")


class R1ExternalBodyThresholdTests(unittest.TestCase):
    def test_single_pointer_nonempty_summary_and_row_fit(self):
        desc = ("目标对齐：" + ("D11 目标段落需要保持可读。" * 20) + " "
                + IMPACT + " " + ("补充说明段落 " * 80))
        basis = "事实依据：" + ("命令输出摘录 " * 200) + "END"
        cells = ["EVD-2", "FEAT-148", "验证", desc, basis, "x.md",
                 "actor", "2027-01-01", "G11", "✅ 完成"]
        plan = eb.plan_externalization(
            cells, task_id="FEAT-148", operation_id="op-" + "e" * 32,
            render_row=gs._render_row)
        self.assertIsNotNone(plan)
        self.assertEqual(plan["fields"], ["basis", "description"])
        rendered = gs._render_row(plan["hot_cells"])
        self.assertEqual(len(eb.find_pointers(rendered)), 1)
        self.assertTrue(eb.find_pointers(plan["hot_cells"][3]))
        self.assertFalse(eb.find_pointers(plan["hot_cells"][4]))
        self.assertLessEqual(eb.utf8_len(rendered), eb.ROW_THRESHOLD_BYTES)

    def test_summary_nonempty_for_label_led_description_and_basis(self):
        desc = "目标对齐：" + ("长目标描述段落" * 100)
        basis = "事实依据：" + ("长依据命令输出摘录" * 100)
        for text in (desc, basis,
                     "事实依据：事实依据：" + ("重复前缀长依据" * 100)):
            summary = eb.summary_text(text)
            self.assertTrue(summary, text[:40])
            self.assertLessEqual(eb.utf8_len(summary), eb.SUMMARY_MAX_BYTES)
        path = "materials/FEAT-148/artifacts/op-1.json"
        sha = "a" * 64
        hot_desc = eb.hot_description_cell(desc, path, sha)
        hot_basis = eb.hot_basis_cell(basis, path, sha, include_pointer=False)
        self.assertTrue(hot_desc.split("；正文见 ")[0])
        self.assertTrue(hot_basis.startswith("事实依据："))
        self.assertFalse(eb.find_pointers(hot_basis))
        self.assertNotIn("；；", hot_desc)

    def _oversized_shape_cells(self, *, goal_repeats, basis_repeats):
        facts = json.dumps(FACTS, ensure_ascii=False, separators=(",", ":"))
        goal = "目标对齐：" + (
            "落实 DEC-705/DEC-708 与 0.105.0 D7 长任务上下文与治理动作成本杠杆"
            "——context-burden 机器信号。" * goal_repeats)
        desc = goal + " " + IMPACT + " 结构化事实：" + facts
        basis = "事实依据：" + ("独立审查报告与命令输出摘录。" * basis_repeats)
        artifacts = "；".join(
            ".governance/materials/FEAT-153/review-d7-r%d.md" % i
            for i in range(12))
        return desc, basis, artifacts

    def test_oversized_row_fail_closed_evd_3293_3294_shapes(self):
        # EVD-3293 / EVD-3294 shape: long 目标对齐 anchor + ~580 B artifacts
        # column remain in-row after description/basis externalization, so
        # the hot row stays > 2048 B and the writer must fail closed.
        for goal_repeats, basis_repeats in ((8, 38), (10, 42)):
            desc, basis, artifacts = self._oversized_shape_cells(
                goal_repeats=goal_repeats, basis_repeats=basis_repeats)
            cells = ["EVD-3294", "FEAT-155", "实现", desc, basis, artifacts,
                     "governance-store", "2027-01-01", "G6", "✅ 完成"]
            with self.assertRaises(eb.RowTooLongError) as caught:
                eb.plan_externalization(
                    cells, task_id="FEAT-155",
                    operation_id="op-" + "f" * 32, render_row=gs._render_row)
            self.assertGreater(caught.exception.hot_row_bytes,
                               eb.ROW_THRESHOLD_BYTES)
            self.assertEqual(caught.exception.row_threshold,
                             eb.ROW_THRESHOLD_BYTES)

    def test_oversized_append_refuses_without_any_write(self):
        desc, basis, artifacts = self._oversized_shape_cells(
            goal_repeats=8, basis_repeats=38)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = _make_gov(tmp)
            op = "op-" + "f" * 32
            before_row = (gov / "evidence-log.md").read_bytes()
            result = _append(
                gov, description=desc, basis=basis, artifacts=artifacts,
                operation_id=op, task_id="FEAT-155", evd_type="实现")
            self.assertTrue(result.get("error"), result)
            self.assertEqual(result.get("code"), "schema_violation")
            self.assertIn("row_too_long", result.get("detail", ""))
            self.assertIn("2048", result.get("detail", ""))
            self.assertEqual((gov / "evidence-log.md").read_bytes(), before_row)
            self.assertFalse((gov / "materials").exists())
            ops = gov / "governance-store-ops.json"
            if ops.is_file():
                self.assertNotIn(op, json.loads(
                    ops.read_text(encoding="utf-8"))["operations"])

    def test_env_switch_forces_inline(self):
        desc, basis = _large_inputs()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = _make_gov(tmp)
            op = "op-" + "3" * 32
            with mock.patch.dict(os.environ,
                                 {eb.EXTERNALIZATION_SWITCH_ENV: "1"}):
                self.assertIsNone(eb.plan_externalization(
                    ["EVD-2", "FEAT-148", "验证", desc, basis, "x", "a",
                     "2027-01-01", "G11", "✅ 完成"],
                    task_id="FEAT-148", operation_id=op,
                    render_row=gs._render_row))
                result = _append(gov, description=desc, basis=basis,
                                 operation_id=op)
            self.assertFalse(result.get("error"), result)
            self.assertNotIn("external_body", result)
            row = _last_row(gov)
            self.assertNotIn("materials/FEAT-148/artifacts/", row)
            self.assertFalse((gov / "materials").exists())


class R1ReaderAndGateTests(unittest.TestCase):
    def test_check44_resolves_external_closeout_body_and_reports_missing(self):
        import hashlib
        from checks import citation_domain as cd
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = tmp / ".governance"
            gov.mkdir()
            op = "op-" + "a" * 32
            rel = "materials/FEAT-148/artifacts/%s.json" % op
            payload = {
                "description": "目标对齐：收尾证据引用核对 参见 DEC-9001。",
                "basis": "事实依据：独立审查报告",
            }
            data = eb.canonical_payload_bytes(payload)
            artifact = gov / "materials" / "FEAT-148" / "artifacts" / (
                op + ".json")
            artifact.parent.mkdir(parents=True)
            artifact.write_bytes(data)
            sha = hashlib.sha256(data).hexdigest()
            header = (
                "| 编号 | 对应任务 ID | 阶段 | 证据类型 | 证据说明 | 证据位置 | 提交人 | 提交日期 | 关联 Gate | 备注 |\n"
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n")
            row = (
                "| EVD-1 | FEAT-148 | 收尾 | %s | 事实依据：见正文 | 工件 | 提交人 | 2027-01-03 | G11 | ok |"
                % eb.pointer_phrase(rel, sha))
            (gov / "evidence-log.md").write_text(
                "# 证据\n\n" + header + row + "\n", encoding="utf-8")
            result = cd.check_citation_origin(str(tmp))
            self.assertTrue(any(f.get("reason") == "bare_id"
                                for f in result["findings"]), result)
            artifact.unlink()
            missing = cd.check_citation_origin(str(tmp))
            self.assertEqual(missing["severity"], "FAIL")
            self.assertGreaterEqual(missing["issue_count"], 1)
            self.assertTrue(any("外置正文缺失" in (f.get("reason") or "")
                                for f in missing["findings"]), missing)

    def _write_review_gov(self, tmp):
        gov = tmp / ".governance"
        gov.mkdir(parents=True)
        (gov / "plan-tracker.md").write_text(
            "# 计划\n\n### 优先级一览\n\n"
            "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n", encoding="utf-8")
        (gov / "evidence-log.md").write_text(
            "# 证据\n\n| 编号 | 任务 | 类型 | 描述 | 依据 | 工件 | 人员 | 日期 | 门 | 结论 |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n",
            encoding="utf-8")
        return gov

    def test_check30_cold_pointer_row_missing_body_keeps_channel_and_scope(self):
        from types import SimpleNamespace
        from checks import review_domain as rdmod
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = self._write_review_gov(tmp)
            op = "op-" + "b" * 32
            rel = "materials/FIX-900/artifacts/%s.json" % op
            sha = "c" * 64
            cold_row = (
                "| REVIEW-FIX-900-R0 | FIX-900 | 产品代码 | Code Review R0 证据 %s | 事实依据：审查记录 | 报告 | 2026-12-31 | G11 | NEEDS_CHANGE |"
                % eb.pointer_phrase(rel, sha))
            with mock.patch.object(rdmod._sources, "governance_dir", return_value=gov), \
                 mock.patch.object(rdmod._sources, "plan_path",
                                   return_value=gov / "plan-tracker.md"), \
                 mock.patch.object(rdmod._sources, "evidence_path",
                                   return_value=gov / "evidence-log.md"), \
                 mock.patch.object(rdmod, "_cold_review_evidence_lines",
                                   return_value=[cold_row]):
                _seqs, _done, raw_entries, _roots = \
                    rdmod._collect_live_review_sequences_full()
                cold_entries = [e for e in raw_entries
                                if e.get("task_ref") == "FIX-900"]
                self.assertTrue(cold_entries)
                self.assertEqual(cold_entries[0].get("channel"), "cold")
                self.assertTrue(cold_entries[0].get("body_missing"))
                result = rdmod.check_review_closure()
                body_v = [v for v in result["violations"]
                          if v.get("rule") == "body-missing"]
                self.assertEqual(len(body_v), 1, result)
                self.assertEqual(body_v[0]["task_id"], "FIX-900")
                self.assertIn("外置正文缺失", body_v[0]["reason"])
                # Release scope narrowing must exclude other tasks' findings.
                other = rdmod.check_review_closure(
                    scope_task_ids={"FIX-901"})
                self.assertFalse(any(
                    v.get("rule") == "body-missing"
                    for v in other["violations"]), other)
                same = rdmod.check_review_closure(
                    scope_task_ids={"FIX-900"})
                self.assertEqual(len([v for v in same["violations"]
                                      if v.get("rule") == "body-missing"]), 1)

    def test_check45_undated_pointer_rows_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = _make_gov(tmp)
            op = "op-" + "c" * 32
            rel = "materials/FEAT-148/artifacts/%s.json" % op
            sha = "d" * 64
            row = (
                "| EVD-9 | FEAT-148 | 验证 | 描述 %s | 事实依据：测试 | x | dev | "
                "not-a-date | G11 | ok |\n" % eb.pointer_phrase(rel, sha))
            with open(gov / "evidence-log.md", "a", encoding="utf-8") as fh:
                fh.write(row)
            result = check45.check_external_evidence_body(
                tmp, effective_date="2026-12-31")
            self.assertEqual(result["severity"], "FAIL")
            self.assertEqual(result["issue_count"], 1)
            self.assertEqual(result["findings"][0]["window"], "fail")

    def test_check45_narrowing_uses_full_findings_tenth_row(self):
        import release_scope
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = _make_gov(tmp)
            rows = []
            for index in range(10):
                task = "FIX-900" if index == 9 else "FIX-901"
                op = "op-" + ("%032x" % (index + 1))
                rel = "materials/%s/artifacts/%s.json" % (task, op)
                sha = ("%064x" % (index + 1))
                rows.append(
                    "| EVD-%d | %s | 验证 | 描述 %s | 事实依据：测试 | x | dev | "
                    "2027-01-03 | G11 | ok |"
                    % (100 + index, task, eb.pointer_phrase(rel, sha)))
            with open(gov / "evidence-log.md", "a", encoding="utf-8") as fh:
                fh.write("\n".join(rows) + "\n")
            result = check45.check_external_evidence_body(
                tmp, effective_date="2026-12-31")
            self.assertEqual(result["issue_count"], 10)
            self.assertEqual(len(result["findings"]), 10)
            scope = release_scope.ReleaseScope(
                version="0.105.0", task_ids=frozenset({"FIX-900"}))
            narrowed = scope.narrow("45", result)
            self.assertEqual(narrowed["issue_count"], 1)
            self.assertEqual(len(narrowed["findings"]), 1)
            self.assertEqual(narrowed["findings"][0]["task_id"], "FIX-900")
            self.assertEqual(narrowed["stats"]["findings_total"], 1)

    def test_check45_section_shows_full_count_and_more_branch(self):
        import contextlib
        import io
        from types import SimpleNamespace
        from health_governance_sections import \
            section_45_external_evidence_body
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = _make_gov(tmp)
            rows = []
            for index in range(10):
                op = "op-" + ("%032x" % (index + 10))
                rel = "materials/FEAT-148/artifacts/%s.json" % op
                sha = ("%064x" % (index + 10))
                rows.append(
                    "| EVD-%d | FEAT-148 | 验证 | 描述 %s | 事实依据：测试 | x | dev | "
                    "2027-01-03 | G11 | ok |"
                    % (200 + index, eb.pointer_phrase(rel, sha)))
            with open(gov / "evidence-log.md", "a", encoding="utf-8") as fh:
                fh.write("\n".join(rows) + "\n")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                count = section_45_external_evidence_body(
                    str(tmp), SimpleNamespace(quick=False))
            text = out.getvalue()
            self.assertEqual(count, 10)
            self.assertIn("10 external evidence body violation(s)", text)
            self.assertIn("and 2 more violations", text)

    def test_check45_reverse_reconciliation_and_historical_still_work(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = _make_gov(tmp)
            # Historical valid pointer row.
            desc, basis = _large_inputs()
            res = _append(gov, description=desc, basis=basis,
                          operation_id="op-" + "8" * 32, date="2026-12-20")
            self.assertFalse(res.get("error"), res)
            result = check45.check_external_evidence_body(
                tmp, effective_date="2026-12-31")
            self.assertEqual(result["severity"], "PASS")
            # Add an unreferenced artifact.
            (gov / res["external_body"]["path"]).rename(
                gov / "materials" / "FEAT-148" / "artifacts" / "unused.json")
            result2 = check45.check_external_evidence_body(
                tmp, effective_date="2026-12-31")
            self.assertEqual(result2["severity"], "WARN")
            self.assertEqual(result2["issue_count"], 0)
            self.assertTrue(any("unused.json" in item["path"]
                                for item in result2["unreferenced"]))


class R1ReceiptSealingAndRecoveryTests(unittest.TestCase):
    def _ledger(self, op_id, task_id="FEAT-148", **extra):
        entry = {
            "schema_version": 1, "command": "evidence-append",
            "task_id": task_id, "status": "ok",
            "input_fingerprint": "0" * 64,
            "result": {"operation_id": op_id, "code": "ok"},
        }
        entry.update(extra)
        return entry

    def test_seal_blocks_on_shared_ledger_lock_and_preserves_concurrent_op(self):
        import threading
        import time
        with tempfile.TemporaryDirectory() as td:
            gov = Path(td) / ".governance"
            gov.mkdir(parents=True)
            hot = gov / "governance-store-ops.json"
            op_a = "op-" + "a" * 32
            op_b = "op-" + "b" * 32
            op_c = "op-" + "c" * 32
            data = {"schema_version": 1, "operations": {
                op_a: self._ledger(op_a),
                op_b: self._ledger(op_b, "OTHER-1"),
            }}
            hot.write_text(json.dumps(data), encoding="utf-8")
            outcome = {}

            def run_seal():
                outcome["result"] = receipt_sealing.seal_task_receipts(
                    gov, "FEAT-148", timeout_seconds=5.0)

            lock = gs.TargetLock(gs._ledger_path(gov), timeout_seconds=5.0)
            lock.__enter__()
            thread = threading.Thread(target=run_seal)
            try:
                thread.start()
                time.sleep(0.25)
                self.assertTrue(thread.is_alive(),
                                "seal did not block on the shared ledger lock")
                # Concurrent write while the seal is waiting (same lock):
                data["operations"][op_c] = self._ledger(op_c, "OTHER-2")
                gs._atomic_write_bytes(
                    hot, (json.dumps(data, ensure_ascii=False, indent=2)
                          + "\n").encode("utf-8"))
            finally:
                lock.__exit__(None, None, None)
            thread.join(timeout=5.0)
            self.assertFalse(thread.is_alive())
            self.assertEqual(outcome["result"]["sealed"], 1)
            current = json.loads(hot.read_text(encoding="utf-8"))
            self.assertNotIn(op_a, current["operations"])
            self.assertIn(op_b, current["operations"])
            self.assertIn(op_c, current["operations"])
            cold = json.loads((gov / "archive" / "receipts" /
                               "receipts-FEAT-148.json").read_text(
                                   encoding="utf-8"))
            self.assertIn(op_a, cold["operations"])

    def test_decision_migration_verify_dispositions_reads_cold_receipts(self):
        import decision_migration as dmig
        with tempfile.TemporaryDirectory() as td:
            gov = Path(td) / ".governance"
            gov.mkdir(parents=True)
            op_old = "op-" + "1" * 32
            op_release = "op-" + "2" * 32
            path_name = "materials/original.txt"
            holder = "FIX-607"
            original_time = "2026-11-30T01:55:58"
            release_time = "2026-11-30T08:09:06"
            future_lock = {"locked_by": holder, "locked_at": original_time,
                           "ttl_seconds": 43200, "ttl_reason": "scope addition"}
            entry = {
                "schema_version": 1, "command": "locks-amend",
                "task_id": holder, "status": "pending",
                "input_fingerprint": "a" * 64,
                "recorded_at": original_time, "updated_at": original_time,
                "result": {"operation_id": op_old, "code": "ok",
                           "new_revision": None, "execution": None},
                "baseline_effects": {
                    "file_locks": {path_name: {}},
                    "active_tasks": {holder: {"target_files": [], "files": []}}},
                "pending_effects": {
                    "file_locks": {path_name: future_lock},
                    "active_tasks": {holder: {
                        "target_files": [path_name], "files": [path_name]}}},
            }
            terminal = {
                "schema_version": 1, "command": "locks-release",
                "task_id": holder, "status": "ok",
                "input_fingerprint": "b" * 64,
                "recorded_at": release_time, "updated_at": release_time,
                "result": {"operation_id": op_release, "code": "ok",
                           "new_revision": 880,
                           "execution": "succeeded"},
                "released_files": [path_name],
            }
            hot = gov / "governance-store-ops.json"
            hot.write_text(json.dumps({"schema_version": 1, "operations": {
                op_old: entry, op_release: terminal}}), encoding="utf-8")
            (gov / "agent-locks.json").write_text(
                '{"active_tasks":{},"file_locks":{}}\n', encoding="utf-8")
            sealed = receipt_sealing.seal_archived_task_receipts(
                gov, [holder])
            self.assertEqual(sealed["sealed"], 2)
            self.assertFalse(json.loads(hot.read_text(encoding="utf-8"))
                             ["operations"])
            witness = {"entries": [{
                "operation_id": op_old,
                "operation_sha256": dmig._operation_digest(entry),
                "release_operation_id": op_release,
                "release_sha256": dmig._operation_digest(terminal),
                "approved_by": "Authorized Maintainer",
                "reason": "Refers to the exact later deletion",
            }]}
            seen, _digest = dmig._verify_lock_dispositions(gov, witness)
            self.assertIn(op_old, seen)

    def test_cancel_reconciliation_reads_cold_lock_receipts(self):
        import closure_chain
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gov = root / ".governance"
            gov.mkdir()
            op = "op-" + "3" * 32
            cold = gov / "archive" / "receipts"
            cold.mkdir(parents=True)
            (cold / "receipts-FIX-900.json").write_text(json.dumps({
                "schema": "ops-receipts-cold/1", "task_id": "FIX-900",
                "sealed_at": "2027-01-01T00:00:00",
                "operations": {op: {"schema_version": 1,
                                    "command": "locks-release",
                                    "task_id": "FIX-900", "status": "ok",
                                    "result": {"code": "ok"}}},
            }), encoding="utf-8")
            (gov / "agent-locks.json").write_text(
                '{"active_tasks":{},"file_locks":{}}\n', encoding="utf-8")
            result = closure_chain._cancel_reconciliation(
                root, "FIX-900",
                {"operation_id": op, "state": "done"},
                {"operation_id": op, "state": "done"}, [])
            self.assertEqual(result["ops_ledger"].get(op), "ok")

    def test_archive_row_triggers_receipt_sealing(self):
        import archive
        import task_row_update as writer
        from task_row_archive import archive_row
        root = Path(tempfile.mkdtemp(prefix="r1-archive-row-"))
        self.addCleanup(shutil.rmtree, str(root), True)
        gov = root / ".governance"
        gov.mkdir(parents=True)
        row_op = "op-" + "a" * 32
        archive_op = "op-" + "b" * 32
        compact_row = (
            "| **P1** | FIX-901 | 整理 | — | 1.4.2 | 完成校验 | "
            "✅ committed〔%s〕 |" % row_op)
        header = (
            "# Project", "## 当前活跃事项", "### 优先级一览",
            "| 优先级 | ID | 事项 | 需求来源 | 目标版本 | 验收要求 | 状态 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
            "| P2 | FIX-904 | Keep | — | 1.4.2 | Keep | triaged |")
        content = "\r\n".join((*header[:5], compact_row, header[5], "",
                               "### v1.4.2 — Plan", ""))
        (gov / "plan-tracker.md").write_bytes(content.encode("utf-8"))
        receipt = {"record_kind": writer.RECEIPT_RECORD_KIND,
                   "operation_id": row_op, "task_id": "FIX-901",
                   "to_state": "committed",
                   "row_after_sha256": writer.row_sha256(compact_row)}
        writer._ledger_path_for(gov / "plan-tracker.md").write_text(
            json.dumps(receipt) + "\n", encoding="utf-8")
        seal_op = "op-" + "d" * 32
        (gov / "governance-store-ops.json").write_text(json.dumps({
            "schema_version": 1, "operations": {
                seal_op: self._ledger(seal_op, "FIX-901")}}),
            encoding="utf-8")
        with mock.patch.object(archive, "ROOT", root):
            result = archive_row(
                root, render_index=archive._render_archive_index,
                task="FIX-901", operation_id=archive_op)
        self.assertEqual(result.get("receipts_sealed"), 1)
        self.assertTrue((gov / "archive" / "receipts" /
                         "receipts-FIX-901.json").is_file())

    def test_archive_followup_already_archived_seals_receipts(self):
        import archive
        root = Path(tempfile.mkdtemp(prefix="r1-archive-followup-"))
        self.addCleanup(shutil.rmtree, str(root), True)
        gov = root / ".governance"
        (gov / "archive" / "tasks").mkdir(parents=True)
        (gov / "plan-tracker.md").write_text("# 计划\n", encoding="utf-8")
        op = "op-" + "e" * 32
        (gov / "governance-store-ops.json").write_text(json.dumps({
            "schema_version": 1, "operations": {
                op: self._ledger(op, "FEAT-148")}}), encoding="utf-8")
        with mock.patch.object(archive, "ROOT", root):
            with mock.patch.object(archive, "_archived_task_versions",
                                   return_value={"FEAT-148": _ACTIVE_VERSION}):
                result = archive.migrate_by_version(
                    _ACTIVE_VERSION, _ACTIVE_VERSION, dry_run=False)
        self.assertEqual(result["tasks_archived"], 0)
        self.assertEqual(result.get("receipts_sealed"), 1)
        self.assertTrue((gov / "archive" / "receipts" /
                         "receipts-FEAT-148.json").is_file())

    def test_archive_cli_prints_seal_error_and_result(self):
        import archive_cli
        import contextlib
        import io
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            result = {"success": True, "skipped": True, "reason": "fixture",
                      "explain": {}, "receipts_sealed": 2,
                      "receipts_seal_error": "seal boom"}
            args = SimpleNamespace(
                auto=True, dry_run=False, row_family=None,
                version_start=None, version_end=None, no_evidence=False)
            impl = {"migrate_auto": lambda **_kw: result}
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                archive_cli._cli_cmd_migrate(args, None, impl)
            self.assertIn("Receipts sealed: 2", out.getvalue())
            self.assertIn("Receipts seal ERROR: seal boom", out.getvalue())
            result2 = {"success": True, "dry_run": False, "tasks_archived": 0,
                       "tasks_remaining": 0, "evidence_archived": 0,
                       "archive_files_created": [], "details": "ok",
                       "receipts_sealed": 1}
            args2 = SimpleNamespace(
                auto=False, dry_run=False, row_family="EVD",
                version_start=_ACTIVE_VERSION, version_end=_ACTIVE_VERSION,
                no_evidence=False)
            impl2 = {"migrate_by_version": lambda *_a, **_kw: result2}
            out2 = io.StringIO()
            with contextlib.redirect_stdout(out2):
                archive_cli._cli_cmd_migrate(args2, None, impl2)
            self.assertIn("Receipts sealed: 1", out2.getvalue())
            out3 = io.StringIO()
            with contextlib.redirect_stdout(out3):
                archive_cli._print_receipts_seal(
                    {"receipts_sealed": 0, "receipts_seal_error": "boom"})
            self.assertIn("Receipts seal ERROR: boom", out3.getvalue())

    def test_review_record_recovery_resolves_external_fingerprint(self):
        import review_record
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = _make_gov(tmp)
            op = "op-" + "9" * 32
            record_id = "REVIEW-AUDIT-165-R0"
            facts_input = {"commands": [{
                "cmd": "python -m unittest", "exit_code": 0,
                "summary": "tests passed"}]}
            desc = ("目标对齐：D11 审查记录崩溃恢复用例目标段落需要超过三十个字符才能通过写入校验。"
                    " " + IMPACT)
            basis = ("独立审查记录。结构化事实："
                     + json.dumps(facts_input, ensure_ascii=False)
                     + " " + ("补充命令输出摘录 " * 100))
            derived = {
                "files_changed": ["src/a.txt"],
                "diff_summary": "One reviewed file differs from base.",
                "review": {"reviewer": "Independent reviewer",
                           "conclusion": "APPROVED_WITH_NOTES",
                           "records": [{"id": record_id}]},
                "git": {"tree": "a" * 40, "commit": None, "base": "b" * 40},
            }
            with mock.patch.object(review_record, "derive_review_facts",
                                   return_value=derived):
                result = _append(
                    gov, description=desc, basis=basis, operation_id=op,
                    task_id="AUDIT-165", evd_type="验收",
                    review_records=[record_id])
                self.assertFalse(result.get("error"), result)
                self.assertIn("external_body", result)
                # Simulate a crash between row write and ledger write.
                (gov / "governance-store-ops.json").unlink()
                with mock.patch.object(
                        review_record, "derive_review_facts",
                        side_effect=AssertionError("unexpected recapture")):
                    recovered = _append(
                        gov, description=desc, basis=basis, operation_id=op,
                        task_id="AUDIT-165", evd_type="验收",
                        review_records=[record_id])
                self.assertFalse(recovered.get("error"), recovered)
                self.assertEqual(recovered.get("replay_source"),
                                 "world_recovery")
                # Missing external body on recovery is explicit, not conflict.
                (gov / "governance-store-ops.json").unlink()
                artifact = (gov / "materials" / "AUDIT-165" / "artifacts" /
                            (op + ".json"))
                artifact.unlink()
                rejected = _append(
                    gov, description=desc, basis=basis, operation_id=op,
                    task_id="AUDIT-165", evd_type="验收",
                    review_records=[record_id])
                self.assertTrue(rejected.get("error"), rejected)
                self.assertEqual(rejected.get("code"), "manual_intervention")

    def test_observation_face_surfaces_preserved_on_unchanged_fast_path(self):
        from governance_write_shapes import check_governance_write_shapes
        from delivery_check_bindings import (
            _load_execution_packets, _execution_packet_field_issues)
        from workflow_guard_bindings import (
            _plan_tracker_task_row_issues, _evidence_machine_row_issues,
            check_agent_locks_format, _reconcile_row_families,
            _write_guard_state_json)
        import pin_ledger
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = _make_gov(tmp)
            plugin_root = _INFRA.parents[2]

            def checks():
                from governance_write_shapes import StructureChecks
                return StructureChecks(
                    _plan_tracker_task_row_issues,
                    _evidence_machine_row_issues,
                    check_agent_locks_format,
                    _load_execution_packets,
                    _execution_packet_field_issues)

            def run():
                return check_governance_write_shapes(
                    gov, gov / "plan-tracker.md", plugin_root,
                    checks=checks(), pin_ledger=pin_ledger,
                    reconcile=_reconcile_row_families,
                    state_filename=".write-guard-state.json",
                    deferred_filename=".write-guard-deferred-ledger.jsonl",
                    encode_baseline=_write_guard_state_json,
                    persist_state=True, deferred_ledger=True)

            run()  # establish baseline
            # Add a managed row so the next run judges a delta on evidence.
            desc = "目标对齐：" + ("长" * 400) + " 登记待以后处理"
            row = ("| EVD-8101 | FEAT-148 | 治理记录 | %s | 事实依据：测试 | x "
                   "| dev | 2027-01-01 | G11 | ok |\n" % desc)
            with open(gov / "evidence-log.md", "a", encoding="utf-8") as fh:
                fh.write(row)
            run()
            state1 = json.loads((gov / ".write-guard-state.json").read_text(
                encoding="utf-8"))
            surfaces1 = state1["observation_face"].get("surfaces")
            self.assertTrue(surfaces1)
            # Unchanged fast path must preserve the previous surface result.
            run()
            state2 = json.loads((gov / ".write-guard-state.json").read_text(
                encoding="utf-8"))
            self.assertEqual(state2["observation_face"].get("surfaces"),
                             surfaces1)


class R1RecoveryExtraTests(unittest.TestCase):
    def test_ordinary_externalized_row_world_recovery(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = _make_gov(tmp)
            desc, basis = _large_inputs()
            op = "op-" + "7" * 32
            first = _append(gov, description=desc, basis=basis,
                            operation_id=op)
            self.assertFalse(first.get("error"), first)
            (gov / "governance-store-ops.json").unlink()
            recovered = _append(gov, description=desc, basis=basis,
                                operation_id=op)
            self.assertFalse(recovered.get("error"), recovered)
            self.assertEqual(recovered.get("replay_source"),
                             "world_recovery")

    def test_oversized_dry_run_refuses_explicitly(self):
        shape = R1ExternalBodyThresholdTests()
        desc, basis, artifacts = shape._oversized_shape_cells(
            goal_repeats=8, basis_repeats=38)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = _make_gov(tmp)
            op = "op-" + "6" * 32
            before = (gov / "evidence-log.md").read_bytes()
            result = gs.evidence_append(
                task_id="FEAT-155", evd_type="实现", description=desc,
                basis=basis, artifacts=artifacts, date="2027-01-01",
                gate="G11", conclusion="✅ 完成", refs=[],
                governance_dir=gov, repo_root=gov.parent,
                operation_id=op, dry_run=True)
            self.assertTrue(result.get("error"), result)
            self.assertEqual(result.get("code"), "schema_violation")
            self.assertIn("row_too_long", result.get("detail", ""))
            self.assertEqual((gov / "evidence-log.md").read_bytes(), before)
            self.assertFalse((gov / "materials").exists())


if __name__ == "__main__":
    unittest.main()
