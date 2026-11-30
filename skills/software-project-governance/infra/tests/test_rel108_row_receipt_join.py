"""FIX-581 — task-row receipt join: the guard pairs a task row with its writer receipt.

R1-R14 of the design's red-to-green list (design-r1.md section 10) live in
this file. Fixtures that need an anchored row or a receipt produce them
through the REAL writer (``task_row_update.execute_update`` /
``execute_anchor`` / ``execute_refresh``) — no hand-built receipts.

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_rel108_row_receipt_join.py -q
"""

import hashlib
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import task_row_update as tru  # noqa: E402
import verify_workflow as vw  # noqa: E402
import write_guard_state as wgs  # noqa: E402
from write_guard_reconciliation import (  # noqa: E402
    RowInspection,
    _credential_index,
    _judge_row_delta,
)

_OP_A = "op-" + "a" * 32
_OP_B = "op-" + "b" * 32
_OP_C = "op-" + "c" * 32
_OP_UNKNOWN = "op-" + "d" * 32

_HEADER = "| 优先级 | ID | 描述 | 依据 | 版本 | 执行面与验收 | 状态 |"
_SEPARATOR = "| --- | --- | --- | --- | --- | --- | --- |"

_DEV_CELL = "🔄 进行中 (2026-09-26)"
_ACCEPTANCE_INDEX = 6
_STATUS_INDEX = -2


def _row(task_id, status, acceptance="fixture 验收"):
    return ("| **P1** | {0} | fixture {0} | — | rel | {1} | {2} |"
            .format(task_id, acceptance, status))


def _table(*rows, eol="\n"):
    return eol.join([_HEADER, _SEPARATOR] + list(rows)) + eol


class _RowReceiptFixture(unittest.TestCase):
    """Shared fixtures: a temp governance dir, the real-writer row, the guard."""

    def _gov(self, td):
        gov = Path(td)
        gov.mkdir(parents=True, exist_ok=True)
        return gov

    def _write_tracker(self, gov, *rows, eol="\n", newline=None):
        tracker = Path(gov) / "plan-tracker.md"
        tracker.write_text(_table(*rows, eol=eol), encoding="utf-8",
                           newline=newline)
        return tracker

    def _written_row(self, gov, task_id="FIX-9581", acceptance="fixture 验收",
                     operation_id=_OP_A):
        """Seed a dev row and flip it through the real writer (anchor + receipt)."""
        tracker = self._write_tracker(
            gov, _row(task_id, _DEV_CELL, acceptance))
        result = tru.execute_update(
            target=tracker, task_id=task_id, from_state="dev",
            to_state="review", reason="FIX-581 fixture",
            operation_id=operation_id)
        self.assertEqual(result.code, "ok", result.detail)
        return tracker

    def _run_guard(self, gov, persist_state=True):
        tracker = Path(gov) / "plan-tracker.md"
        with mock.patch.object(vw, "SAMPLE_PATH", tracker), \
             mock.patch.object(vw, "GOVERNANCE_DIR", Path(gov)):
            return vw.check_governance_write_shapes(
                persist_state=persist_state)

    def _plan_issues(self, result):
        return [i for i in result["row_families"]["issues"]
                if i["type"] == "unattributed_row_change"
                and i["file"] == ".governance/plan-tracker.md"]

    def _ledger(self, gov):
        return json.loads(
            (Path(gov) / wgs.LEDGER_FILE_NAME).read_text(encoding="utf-8"))

    def _open_records(self, gov):
        return [r for r in self._ledger(gov)["violations"].values()
                if r["status"] == "open"]

    def _replace_cell(self, gov, task_id, index, value):
        """Hand-edit one cell of the row (the incident class under test)."""
        tracker = Path(gov) / "plan-tracker.md"
        lines = tracker.read_text(encoding="utf-8").split("\n")
        for lineno, line in enumerate(lines):
            if "| " + task_id + " |" not in line:
                continue
            parts = line.split("|")
            parts[index] = " " + value + " "
            lines[lineno] = "|".join(parts)
            tracker.write_text("\n".join(lines), encoding="utf-8")
            return
        raise AssertionError("row {0} not found".format(task_id))

    def _replace_anchor(self, gov, old_op, new_op):
        tracker = Path(gov) / "plan-tracker.md"
        text = tracker.read_text(encoding="utf-8")
        self.assertIn("〔" + old_op + "〕", text)
        tracker.write_text(
            text.replace("〔" + old_op + "〕", "〔" + new_op + "〕"),
            encoding="utf-8")

    def _ledger_path(self, gov):
        return Path(gov) / "plan-tracker.md.ops.jsonl"

    def _receipts_by_op(self, gov):
        receipts = {}
        for receipt in tru._read_receipts(self._ledger_path(gov)):
            receipts[receipt.get("operation_id")] = receipt
        return receipts

    def _locate_written_line(self, tracker, task_id):
        text = tru._read_file_text(tracker)
        _index, line = tru.locate_task_row(text, task_id)
        return line


class RowReceiptJoinTests(_RowReceiptFixture):
    """The task-row receipt join (FIX-581) — R1 to R14."""

    # ── R1: hand-edited non-status cell after a writer flip ────────────────

    def test_r1_digest_mismatch_reported_after_hand_edit(self):
        task_id = "FIX-9581"
        with tempfile.TemporaryDirectory() as td:
            gov = self._gov(td)
            self._written_row(gov, task_id)
            self._run_guard(gov)                  # establish the baseline
            self.assertEqual(self._plan_issues(self._run_guard(gov)), [])
            self._replace_cell(gov, task_id, _ACCEPTANCE_INDEX, "手改验收")
            result = self._run_guard(gov)
            issues = self._plan_issues(result)
            self.assertEqual(len(issues), 1, result["row_families"])
            issue = issues[0]
            detail = issue["detail"]
            self.assertEqual(issue["task_id"], task_id)
            self.assertIn("写后摘要不等", detail)
            self.assertIn(f"〔{_OP_A}〕", detail)
            self.assertIn("经写入器重做", detail)
            self.assertIn("补记来由", detail)
            self.assertNotIn("收据缺失", detail)
            self.assertNotIn("状态列须携", detail)
            self.assertEqual(result["row_families"]["status"], "PASS")
            open_records = self._open_records(gov)
            self.assertEqual(len(open_records), 1)
            self.assertEqual(open_records[0]["family"], "plan-tracker.md")
            self.assertEqual(open_records[0]["object_id"], task_id)

    # ── R2: writer rewrite consumes the violation ──────────────────────────

    def test_r2_writer_rewrite_consumes_violation(self):
        task_id = "FIX-9582"
        with tempfile.TemporaryDirectory() as td:
            gov = self._gov(td)
            tracker = self._written_row(gov, task_id)
            self._run_guard(gov)
            self._replace_cell(gov, task_id, _ACCEPTANCE_INDEX, "手改验收")
            self.assertEqual(len(self._plan_issues(self._run_guard(gov))), 1)
            record = self._open_records(gov)[0]
            flip = tru.execute_update(
                target=tracker, task_id=task_id, from_state="review",
                to_state="approved", reason="FIX-581 remediation",
                operation_id=_OP_B)
            self.assertEqual(flip.code, "ok", flip.detail)
            result = self._run_guard(gov)
            self.assertEqual(self._plan_issues(result), [])
            ledger = self._ledger(gov)
            self.assertEqual(
                ledger["violations"][record["violation_id"]]["status"],
                "consumed")

    # ── R3: an unanchored row keeps the legacy guidance ────────────────────

    def test_r3_unanchored_row_keeps_legacy_guidance(self):
        task_id = "FIX-9583"
        with tempfile.TemporaryDirectory() as td:
            gov = self._gov(td)
            self._write_tracker(gov, _row(task_id, _DEV_CELL))
            self._run_guard(gov)
            self._replace_cell(gov, task_id, _ACCEPTANCE_INDEX, "手改验收")
            issues = self._plan_issues(self._run_guard(gov))
            self.assertEqual(len(issues), 1, issues)
            detail = issues[0]["detail"]
            self.assertIn("use task_row_update", detail)
            self.assertIn("状态列须携", detail)
            self.assertNotIn("写后摘要不等", detail)
            self.assertNotIn("收据缺失", detail)

    # ── R4a: an anchor with no receipt in the ledger ───────────────────────

    def test_r4a_unknown_anchor_reports_receipt_missing(self):
        task_id = "FIX-9584"
        with tempfile.TemporaryDirectory() as td:
            gov = self._gov(td)
            self._written_row(gov, task_id)
            self._run_guard(gov)
            self._replace_anchor(gov, _OP_A, _OP_UNKNOWN)
            self._replace_cell(gov, task_id, _ACCEPTANCE_INDEX, "手改验收")
            issues = self._plan_issues(self._run_guard(gov))
            self.assertEqual(len(issues), 1, issues)
            detail = issues[0]["detail"]
            self.assertIn("收据缺失", detail)
            self.assertIn(f"〔{_OP_UNKNOWN}〕", detail)
            self.assertNotIn("写后摘要不等", detail)

    # ── R4b: a hand-added anchor on an unanchored row ──────────────────────

    def test_r4b_hand_added_anchor_reports_receipt_missing(self):
        task_id = "FIX-9585"
        with tempfile.TemporaryDirectory() as td:
            gov = self._gov(td)
            tracker = self._write_tracker(gov, _row(task_id, _DEV_CELL))
            self._run_guard(gov)
            lines = tracker.read_text(encoding="utf-8").split("\n")
            for lineno, line in enumerate(lines):
                if "| " + task_id + " |" not in line:
                    continue
                parts = line.split("|")
                parts[_STATUS_INDEX] = (
                    parts[_STATUS_INDEX] + "〔" + _OP_UNKNOWN + "〕")
                lines[lineno] = "|".join(parts)
                break
            tracker.write_text("\n".join(lines), encoding="utf-8")
            issues = self._plan_issues(self._run_guard(gov))
            self.assertEqual(len(issues), 1, issues)
            detail = issues[0]["detail"]
            self.assertIn("收据缺失", detail)
            self.assertIn(f"〔{_OP_UNKNOWN}〕", detail)

    # ── R4c: the ledger is gone ────────────────────────────────────────────

    def test_r4c_missing_ledger_reports_receipt_missing(self):
        task_id = "FIX-9586"
        with tempfile.TemporaryDirectory() as td:
            gov = self._gov(td)
            self._written_row(gov, task_id)
            self._run_guard(gov)
            self._ledger_path(gov).unlink()
            self._replace_cell(gov, task_id, _ACCEPTANCE_INDEX, "手改验收")
            issues = self._plan_issues(self._run_guard(gov))
            self.assertEqual(len(issues), 1, issues)
            detail = issues[0]["detail"]
            self.assertIn("收据缺失", detail)
            self.assertIn("先恢复台账", detail)
            self.assertNotIn("写后摘要不等", detail)

    # ── R5: whitespace padding + CRLF round-trips through the writer ───────

    def test_r5_writer_roundtrip_with_whitespace_and_crlf_stays_silent(self):
        task_id = "FIX-9587"
        with tempfile.TemporaryDirectory() as td:
            gov = self._gov(td)
            spacey = "  " + _row(task_id, _DEV_CELL) + "  "
            tracker = self._write_tracker(gov, spacey, eol="\r\n",
                                           newline="")
            self._run_guard(gov)
            flip = tru.execute_update(
                target=tracker, task_id=task_id, from_state="dev",
                to_state="review", reason="FIX-581 CRLF fixture",
                operation_id=_OP_A)
            self.assertEqual(flip.code, "ok", flip.detail)
            issues = self._plan_issues(self._run_guard(gov))
            self.assertEqual(issues, [])
            receipts = self._receipts_by_op(gov)
            line = self._locate_written_line(tracker, task_id)
            self.assertEqual(
                receipts[_OP_A]["row_after_sha256"],
                hashlib.sha256(line.encode("utf-8")).hexdigest())

    # ── R6: a receipt without the write-after digest still passes ──────────

    def test_r6_receipt_without_digest_passes(self):
        task_id = "FIX-9588"
        with tempfile.TemporaryDirectory() as td:
            gov = self._gov(td)
            self._write_tracker(
                gov, _row(task_id, "✅ 完成 (2026-09-26)〔" + _OP_A + "〕"))
            self._ledger_path(gov).write_text(
                json.dumps({"operation_id": _OP_A,
                            "record_kind": "task_row_update"}) + "\n",
                encoding="utf-8")
            self._run_guard(gov)
            self._replace_cell(gov, task_id, _ACCEPTANCE_INDEX, "手改验收")
            result = self._run_guard(gov)
            self.assertEqual(self._plan_issues(result), [])
            self.assertEqual(result["row_families"]["status"], "PASS")

    # ── R7: unconsumable until the writer writes again ─────────────────────

    def test_r7_unconsumable_until_writer_rewrite(self):
        task_id = "FIX-9589"
        with tempfile.TemporaryDirectory() as td:
            gov = self._gov(td)
            tracker = self._written_row(gov, task_id)
            self._run_guard(gov)
            self._replace_anchor(gov, _OP_A, _OP_UNKNOWN)
            self._replace_cell(gov, task_id, _ACCEPTANCE_INDEX, "手改验收")
            self.assertEqual(len(self._plan_issues(self._run_guard(gov))), 1)
            record = self._open_records(gov)[0]
            again = self._run_guard(gov)
            self.assertEqual(self._plan_issues(again), [])
            self.assertEqual(
                self._ledger(gov)["violations"][record["violation_id"]]
                ["status"], "open")
            flip = tru.execute_update(
                target=tracker, task_id=task_id, from_state="review",
                to_state="approved", reason="FIX-581 remediation",
                operation_id=_OP_B)
            self.assertEqual(flip.code, "ok", flip.detail)
            self.assertEqual(self._plan_issues(self._run_guard(gov)), [])
            self.assertEqual(
                self._ledger(gov)["violations"][record["violation_id"]]
                ["status"], "consumed")

    # ── R8: an anchor followed by narrative keeps the old path ─────────────

    def test_r8_anchor_with_narrative_tail_keeps_legacy_path(self):
        task_id = "FIX-9590"
        with tempfile.TemporaryDirectory() as td:
            gov = self._gov(td)
            status = ("committed 已 lock 待派发 (2026-09-23) 〔" + _OP_A
                      + "〕〔R0 备注〕")
            self._write_tracker(gov, _row(task_id, status))
            self._run_guard(gov)
            self._replace_cell(gov, task_id, _ACCEPTANCE_INDEX, "手改验收")
            issues = self._plan_issues(self._run_guard(gov))
            self.assertEqual(len(issues), 1, issues)
            detail = issues[0]["detail"]
            self.assertIn("use task_row_update", detail)
            self.assertNotIn("写后摘要不等", detail)
            self.assertNotIn("收据缺失", detail)

    # ── R9: first sighting of a hand-edited anchored row is amnestied ──────

    def test_r9_first_sighting_of_hand_edited_anchored_row_is_amnestied(self):
        task_id = "FIX-9591"
        with tempfile.TemporaryDirectory() as td:
            gov = self._gov(td)
            self._written_row(gov, task_id)
            self._replace_cell(gov, task_id, _ACCEPTANCE_INDEX, "手改验收")
            result = self._run_guard(gov)
            self.assertEqual(self._plan_issues(result), [])
            self.assertIn(".governance/plan-tracker.md",
                          result["row_families"]["baselined"])

    # ── R10: torn receipt line skipped; non-UTF-8 ledger = missing ─────────

    def test_r10_torn_line_skipped_and_non_utf8_ledger_missing(self):
        task_id = "FIX-9592"
        with tempfile.TemporaryDirectory() as td:
            gov = self._gov(td)
            tracker = self._written_row(gov, task_id)
            with self._ledger_path(gov).open("a", encoding="utf-8") as fh:
                fh.write('{"operation_id": "' + _OP_UNKNOWN
                         + '", "record_kind": "task_row_u\n')
            self._run_guard(gov)
            flip = tru.execute_update(
                target=tracker, task_id=task_id, from_state="review",
                to_state="approved", reason="FIX-581 torn line",
                operation_id=_OP_B)
            self.assertEqual(flip.code, "ok", flip.detail)
            self.assertEqual(self._plan_issues(self._run_guard(gov)), [])
            self._ledger_path(gov).write_bytes(b"\xff\xfe\x00broken\n")
            self._replace_cell(gov, task_id, _ACCEPTANCE_INDEX, "二次手改")
            result = self._run_guard(gov)
            issues = self._plan_issues(result)
            self.assertEqual(len(issues), 1, issues)
            self.assertIn("收据缺失", issues[0]["detail"])
            unreadable = [i for i in result["row_families"]["issues"]
                          if i["type"] == "row_family_surface_unreadable"
                          and i["file"]
                          == ".governance/plan-tracker.md.ops.jsonl"]
            self.assertEqual(len(unreadable), 1, result["row_families"])

    # ── R11: BLOCK posture turns the join into a FAIL + exit 1 ─────────────

    def test_r11_block_posture_fails_face_and_exits_one(self):
        task_id = "FIX-9593"
        with tempfile.TemporaryDirectory() as td:
            gov = self._gov(td)
            self._written_row(gov, task_id)
            self._run_guard(gov)
            payload, refusal = wgs.activate_family_postures(
                Path(gov), families=["task_status"], posture="block",
                reason="FIX-581 测试激活", authorized_by="test-coordinator")
            self.assertIsNone(refusal, payload)
            self._replace_cell(gov, task_id, _ACCEPTANCE_INDEX, "手改验收")
            result = self._run_guard(gov)
            issues = self._plan_issues(result)
            self.assertEqual(len(issues), 1, result["row_families"])
            self.assertEqual(issues[0].get("posture"), "block")
            self.assertEqual(result["row_families"]["status"], "FAIL")
            tracker = Path(gov) / "plan-tracker.md"
            with mock.patch.object(vw, "SAMPLE_PATH", tracker), \
                 mock.patch.object(vw, "GOVERNANCE_DIR", Path(gov)), \
                 mock.patch("sys.stdout", new_callable=lambda: io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    vw.cmd_governance_write_guard(types.SimpleNamespace())
            self.assertEqual(ctx.exception.code, 1)
            again = self._plan_issues(self._run_guard(gov))
            self.assertEqual(len(again), 1)
            self.assertEqual(again[0].get("posture"), "block")

    # ── R12: all three write paths record the full write-after sha256 ──────

    def test_r12_all_three_write_paths_record_full_row_digest(self):
        with tempfile.TemporaryDirectory() as td:
            gov = self._gov(td)
            updated, anchored, refreshed = (
                "FIX-9594", "FIX-9595", "FIX-9596")
            tracker = self._write_tracker(
                gov,
                _row(updated, _DEV_CELL),
                _row(anchored, "待定"),
                _row(refreshed,
                     "committed 已 lock 待派发 (2026-09-23) 〔" + _OP_A + "〕"),
            )
            flip = tru.execute_update(
                target=tracker, task_id=updated, from_state="dev",
                to_state="review", reason="FIX-581 update",
                operation_id=_OP_A)
            self.assertEqual(flip.code, "ok", flip.detail)
            anchor = tru.execute_anchor(
                target=tracker, task_id=anchored, state="dev",
                basis="FIX-581 补锚", operation_id=_OP_B)
            self.assertEqual(anchor.code, "ok", anchor.detail)
            refresh = tru.execute_refresh(
                target=tracker, task_id=refreshed, reason="FIX-581 刷新",
                operation_id=_OP_C)
            self.assertEqual(refresh.code, "ok", refresh.detail)
            receipts = self._receipts_by_op(gov)
            for task_id, operation_id in ((updated, _OP_A),
                                          (anchored, _OP_B),
                                          (refreshed, _OP_C)):
                line = self._locate_written_line(tracker, task_id)
                self.assertEqual(
                    receipts[operation_id]["row_after_sha256"],
                    hashlib.sha256(line.encode("utf-8")).hexdigest(),
                    task_id)

    # ── R12b: the named digest is the writer's full-length algorithm ───────

    def test_r12b_row_sha256_matches_inline_hash(self):
        sample = "  | **P1** | FIX-9597 | fixture | — | rel | 验收 | dev  |  "
        digest = tru.row_sha256(sample)
        self.assertEqual(
            digest, hashlib.sha256(sample.encode("utf-8")).hexdigest())
        self.assertEqual(len(digest), 64)
        self.assertNotEqual(
            digest, hashlib.sha256(sample.strip().encode("utf-8"))
            .hexdigest()[:32])

    # ── R12c: the named operation-id reader consumes only the end anchor ───

    def test_r12c_row_operation_id_extracts_end_anchor_only(self):
        with tempfile.TemporaryDirectory() as td:
            gov = self._gov(td)
            task_id = "FIX-9598"
            tracker = self._written_row(gov, task_id)
            text = tru._read_file_text(tracker)
            _index, line = tru.locate_task_row(text, task_id)
            status_cell = tru._raw_cells(line)[1][-1]
            self.assertEqual(tru.row_operation_id(status_cell), _OP_A)
            receipts = self._receipts_by_op(gov)
            self.assertEqual(tru.row_operation_id(status_cell),
                             receipts[_OP_A]["operation_id"])
            self.assertIsNone(tru.row_operation_id(_DEV_CELL))
            self.assertIsNone(tru.row_operation_id(
                "committed 已发布 〔" + _OP_A + "〕〔R0 备注〕"))

    # ── R13: a refresh round-trip stays silent ─────────────────────────────

    def test_r13_refresh_roundtrip_stays_silent(self):
        task_id = "FIX-9599"
        with tempfile.TemporaryDirectory() as td:
            gov = self._gov(td)
            tracker = self._write_tracker(
                gov,
                _row(task_id,
                     "committed 已 lock 待派发 (2026-09-23) 〔" + _OP_A + "〕"))
            self._run_guard(gov)
            refresh = tru.execute_refresh(
                target=tracker, task_id=task_id, reason="FIX-581 刷新",
                operation_id=_OP_B)
            self.assertEqual(refresh.code, "ok", refresh.detail)
            self.assertEqual(self._plan_issues(self._run_guard(gov)), [])

    # ── R14: the new members/keywords are required (no silent fallback) ────

    def test_r14_row_inspection_and_engine_keywords_are_required(self):
        with self.assertRaises(TypeError):
            RowInspection(lambda s, c: [], lambda s, r: {},
                          lambda *a, **k: None)
        with self.assertRaises(TypeError):
            _judge_row_delta("plan-tracker.md",
                             ".governance/plan-tracker.md", [], {}, [],
                             has_receipt=lambda *a, **k: True)
        with self.assertRaises(TypeError):
            _credential_index("plan-tracker.md", [],
                              has_receipt=lambda *a, **k: True)


if __name__ == "__main__":
    unittest.main()
