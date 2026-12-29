"""Guard tests for infra/governance_store.py — FEAT-046 (batch 1 writer family).

Covers the acceptance red faces and the DoD §4 item 7 negative controls:

  - evidence-append: 10-column skeleton (ID continuity / ISO date / all
    cells non-empty / 目标对齐 >= 30 / 事实依据 non-empty), machine
    provenance marker, ×415 legacy rows untouched;
  - typed --refs machine-check per kind (repo_file / git_object /
    governance_id / url / human_observation) with the frozen three-state
    reference_validation recorded IN the row — never a verdict;
  - decision-append: 5-cell live shape, four mandatory non-empty cells;
  - idempotency: same operation_id + same payload → replay (one row);
    same id + different payload → operation_id_conflict; world-recovery
    after a simulated crash between target write and ledger write;
  - concurrency: threaded appends lose no row (test_loop_paro_engine
    L871 precedent) + lock-contention is retryable;
  - reliability: CRLF preserved, no BOM, explicit UTF-8 (GBK-safe CJK
    payload), byte-prefix preservation, dry-run writes nothing;
  - locks-extend / locks-amend / locks-release reuse the acquire-pipeline
    schema (Check 26 mirror): extend/amend/replay/resume/drift refusals;
  - locks-release (FIX-370): happy release (active entry + all owned file
    locks gone, ops-ledger row on disk), fail-closed zero-write refusal on
    a lockless task, idempotent replay as a success no-op;
  - markdown pipe special characters: raw pipe refused (shape), inline-code
    span accepted (the engine splitter's documented convention).

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_governance_store.py -v
"""

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import governance_store as gs  # noqa: E402
import verify_workflow as vw  # noqa: E402 — FIX-375 边缘① engine dispatch face
from contracts import (  # noqa: E402
    ERROR_CODE_DISPOSITIONS,
    ContractViolation,
    OPERATION_ID_PATTERN,
    REFERENCE_VALIDATION_STATES,
)
from resolve_entry import read_active_version  # noqa: E402

# FIX-665 R1 (REL-112 CI fix): the correction-entry fixtures speak the ACTIVE
# version by DERIVATION, never by literal pin (DEC-213③ / FIX-352/353 shape,
# test_bootstrap_aggregate precedent). After the next bump the fixtures
# self-adapt with zero re-anchoring and zero exemption-ledger rows.
_ACTIVE_VERSION = read_active_version() or "0.0.0"

GOAL = ("目标对齐：批 1 写入器族把确定性结构操作软件化，"
        "消灭手工追加 schema 事故类，与项目目标（过程自动、质量不低质）一致。")
USER_IMPACT = ("用户影响：获得=自动生效；感知=结构操作不再手写；"
               "体验变化=正向；迁移指南=不需要。")
DESCRIPTION = (f"FEAT-046 交付三命令写入器族（locks/evidence/decision）验证。"
               f"{GOAL} {USER_IMPACT}")
BASIS = "事实依据：本测试守护写入器骨架契约与幂等协议"


def _payload(overrides=None):
    base = {
        "task_id": "FEAT-046",
        "evd_type": "产品代码",
        "description": DESCRIPTION,
        "basis": BASIS,
        "artifacts": "test_governance_store.py",
        "actor": "governance-store",
        "date": "2026-09-19",
        "gate": "G11",
        "conclusion": "✅ 完成",
        "refs": [],
    }
    base.update(overrides or {})
    return base


def _call_evidence(governance_dir, overrides=None, **kwargs):
    payload = _payload(overrides)
    params = dict(
        task_id=payload["task_id"], evd_type=payload["evd_type"],
        description=payload["description"], basis=payload["basis"],
        artifacts=payload["artifacts"], actor=payload["actor"],
        date=payload["date"], gate=payload["gate"],
        conclusion=payload["conclusion"], refs=payload["refs"],
        governance_dir=governance_dir, repo_root=governance_dir.parent,
        operation_id=None,
    )
    params.update(kwargs)
    return gs.evidence_append(**params)


LEGACY_9_COL = ("| EVD-901 | FIX-900 | 产品代码 | 旧 9 列手工行（×415 基线"
                "样本，只读不动） | 事实依据：历史叙述 | 某审查者 | 2026-08-01 "
                "| G11 | ✅ 完成 |")
STANDARD_10_COL = ("| EVD-902 | FIX-901 | 产品代码 | 标准 10 列机器行样本"
                   " 目标对齐：占位描述文本需要超过三十个字符才能通过校验规则 "
                   "用户影响：占位 | 事实依据：占位依据 | 占位工件 | 测试 "
                   "| 2026-08-02 | G11 | ✅ 完成 |")


def _write_bytes(path: Path, text: str) -> None:
    """Write explicit UTF-8 LF bytes (text mode would translate \\n → CRLF
    on Windows and break byte-prefix assertions)."""
    path.write_bytes(text.encode("utf-8"))


def _seed_decision_log_with_forward_ref(gov):
    """Reshape the fixture's decision log to one DEC-1 record whose body
    mentions DEC-2 (the 2026-11-28 wedge shape: a forward reference inside
    another record's prose)."""
    target = gov / "decision-log.md"
    row = gs._build_decision_row(
        dec_id="DEC-1", date_str="2026-11-28", decider="Coordinator",
        content="暂行采纳另记 DEC-2，待下一次追加落行。", basis="种子",
        op_id="op-seed-forward-ref")
    header = target.read_text(encoding="utf-8").split("| DEC-201")[0]
    _write_bytes(target, header + row + "\n")


def _make_governance_dir(tmp, *, evidence=True, decision=True, locks=True,
                         archive=False):
    gov = tmp / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    if evidence:
        _write_bytes(gov / "evidence-log.md",
                     "# 当前项目证据记录\n\n"
                     "| id | task | type | description | basis | artifacts "
                     "| actor | date | gate | conclusion |\n"
                     f"{STANDARD_10_COL}\n\n{LEGACY_9_COL}\n")
    if decision:
        _write_bytes(gov / "decision-log.md",
                     "# 当前项目决策记录\n\n"
                     "| 编号 | 日期 | 主题 | 背景 | 决策内容 | 备选方案 "
                     "| 选择原因 | 影响范围 | 决策人 | 关联任务 | 后续动作 |\n"
                     "| --- | --- | --- | --- | --- | --- | --- | --- | --- "
                     "| --- | --- |\n"
                     "| DEC-201 | 2026-09-17 | 主题样本 | 背景样本 | 决策内容"
                     "样本 | 备选 | 原因 | 范围 | Coordinator | FIX-1 | 动作"
                     " |\n")
    if locks:
        _write_bytes(gov / "agent-locks.json", json.dumps({
            "active_tasks": {
                "FIX-100": {
                    "agent_role": "Developer",
                    "spawned_at": "2026-09-19T10:00:00",
                    "coordinator_session": "session-x",
                    "target_files": ["docs/a.md"],
                    "description": "",
                    "acquired": "2026-09-19T10:00:00",
                    "files": ["docs/a.md"],
                },
            },
            "file_locks": {
                "docs/a.md": {
                    "locked_by": "FIX-100",
                    "locked_at": "2026-09-19T10:00:00",
                    "ttl_seconds": 3600,
                    "ttl_reason": "seed",
                },
            },
        }, ensure_ascii=False, indent=4) + "\n")
    if archive:
        arch = gov / "archive" / "evidence"
        arch.mkdir(parents=True, exist_ok=True)
        _write_bytes(arch / "archive-evidence-old.md",
                     "- EVD-903 归档样本\n- DEC-150 归档决策样本\n")
    return gov


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp_ctx = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp_ctx.name)
        self.gov = _make_governance_dir(self.tmp, archive=False)

    def tearDown(self):
        self._tmp_ctx.cleanup()

    def evidence_bytes(self):
        return (self.gov / "evidence-log.md").read_bytes()

    def evidence_rows(self):
        text = self.evidence_bytes().decode("utf-8")
        return [line for line in text.split("\n")
                if line.strip().startswith("| EVD-")]

    def dec_rows(self):
        text = (self.gov / "decision-log.md").read_text(encoding="utf-8")
        return [line for line in text.split("\n")
                if line.strip().startswith("| DEC-")]

    def assertRefused(self, payload, code):
        self.assertTrue(payload.get("error"), payload)
        self.assertEqual(payload.get("code"), code)
        self.assertEqual(payload.get("disposition"),
                         ERROR_CODE_DISPOSITIONS[code])


class EvidenceAppendTests(StoreTestCase):

    def test_evidence_help_describes_the_declared_user_impact_vocabulary(self):
        parser = argparse.ArgumentParser()
        gs.add_evidence_append_arguments(parser)
        help_text = " ".join(re.sub(r"-\n[ \t]+", "-", parser.format_help()).split())
        fields = "、".join(label for label, _ in gs.USER_IMPACT_SUBFIELD_RES)
        self.assertIn(fields, help_text)
        vocabulary = help_text.split("获得= accepts ", 1)[1].split(".", 1)[0].split("、")
        self.assertEqual(vocabulary, list(gs.VALID_OBTAIN_VALUES))
        self.assertIn("--review-record REVIEW-FIX-301-R0 --review-record REVIEW-FIX-301-R1", help_text)
        self.assertIn('--basis', help_text)
        self.assertIn('"commands"', help_text)

    def test_append_writes_next_id_10_col_row_with_marker(self):
        result = _call_evidence(self.gov, operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        self.assertEqual(result["code"], "ok")
        self.assertEqual(result["execution"], "succeeded")
        self.assertIsNone(result["observed_revision"])
        rows = self.evidence_rows()
        self.assertEqual(len(rows), 3)
        new_row = rows[-1]
        cells = gs._split_row(new_row)
        self.assertEqual(len(cells), gs.EVIDENCE_COLUMNS)
        self.assertEqual(cells[0], "EVD-903")
        self.assertTrue(all(cell.strip() for cell in cells))
        self.assertIn("机器写入：governance-store evidence-append", cells[4])
        self.assertIn(result["operation_id"], new_row)
        self.assertEqual(cells[6], "governance-store")
        # original bytes are a strict byte-prefix of the new file (DoD 3/4)
        before = STANDARD_10_COL + "\n\n" + LEGACY_9_COL + "\n"
        current = self.evidence_bytes().decode("utf-8")
        self.assertTrue(current.startswith(
            "# 当前项目证据记录\n\n"
            "| id | task | type | description | basis | artifacts | actor "
            "| date | gate | conclusion |\n" + before))

    def test_row_validation_and_postwrite_share_one_validator(self):
        """FIX-665 F19: one validator OBJECT per append (same active-task
        judgment set) is shared by the pre-write check and the post-write
        reread — a predicate passed by value per call could drift."""
        seen = {}
        calls = []
        factory_calls = []
        original_factory = gs._evidence_row_validator_for
        original_post = gs._post_write_append_check

        def factory(active_task_ids, completed_task_ids):
            factory_calls.append((active_task_ids, completed_task_ids))
            validator = original_factory(active_task_ids, completed_task_ids)

            def recording(row_text, op_id):
                calls.append((row_text, op_id))
                return validator(row_text, op_id)

            seen["validator"] = recording
            return recording

        def spy(target, original_bytes, row_text, op_id, marker, validator,
                **kwargs):
            # K5 (FIX-690 §3.8): the two-row path write passes extra_rows
            # (the parking row) — the spy forwards it and still records the
            # SAME validator object the pre-write leg used.
            seen["post"] = validator
            return original_post(target, original_bytes, row_text, op_id,
                                 marker, validator, **kwargs)

        with mock.patch.object(gs, "_evidence_row_validator_for", factory), \
                mock.patch.object(gs, "_post_write_append_check", spy):
            _call_evidence(self.gov, operation_id=gs.new_operation_id())
        self.assertEqual(len(factory_calls), 1)
        self.assertIs(seen["post"], seen["validator"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], calls[1])
        # the SAME validator accepts the written row on a clean re-run
        seen["validator"](calls[0][0].strip(), calls[0][1])

    def test_crlf_preserved_and_no_bom(self):
        target = self.gov / "evidence-log.md"
        target.write_bytes(
            target.read_bytes().replace(b"\n", b"\r\n"))
        before = target.read_bytes()
        _call_evidence(self.gov, operation_id=gs.new_operation_id())
        after = target.read_bytes()
        self.assertTrue(after.startswith(before))
        self.assertIn(b"\r\n| EVD-903 ", after)
        self.assertFalse(after.startswith(b"\xef\xbb\xbf"))

    def test_raw_pipe_in_cell_refused_and_nothing_written(self):
        before = self.evidence_bytes()
        payload = _call_evidence(
            self.gov,
            overrides={"description": DESCRIPTION + " 非法 | 管道"},
            operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")
        self.assertIn("|", payload["detail"])
        self.assertEqual(self.evidence_bytes(), before)
        self.assertFalse((self.gov / gs.LEDGER_FILE_NAME).exists())

    def test_inline_code_pipe_accepted(self):
        result = _call_evidence(
            self.gov,
            overrides={"description": DESCRIPTION + " 状态列写 `✅ 完成 |`"
                                               " 形态测试"},
            operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        self.assertEqual(len(gs._split_row(self.evidence_rows()[-1])),
                         gs.EVIDENCE_COLUMNS)

    def test_newline_in_cell_refused(self):
        before = self.evidence_bytes()
        payload = _call_evidence(
            self.gov,
            overrides={"description": DESCRIPTION + "\n第二行"},
            operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")
        self.assertEqual(self.evidence_bytes(), before)

    def test_missing_goal_alignment_refused(self):
        payload = _call_evidence(
            self.gov,
            overrides={"description": "没有目标对齐字段的描述"},
            operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")

    def test_short_goal_alignment_refused(self):
        payload = _call_evidence(
            self.gov,
            overrides={"description": "目标对齐：太短了"},
            operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")

    def test_fact_basis_prefix_normalized_by_writer(self):
        # the writer owns the 事实依据： prefix (cell normalization); a bare
        # payload is prefixed deterministically — the skeleton refuses only
        # an EMPTY payload (enforced by --basis non-empty).
        result = _call_evidence(
            self.gov,
            overrides={"basis": "没有前缀的载荷会被写入器规范化"},
            operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        self.assertIn("事实依据：没有前缀的载荷会被写入器规范化",
                      self.evidence_rows()[-1])

    # ── B4-1 (FIX-405 batch): Check 17 mirrored at intake ────────────────

    def test_user_impact_with_bad_subfields_refused_at_append(self):
        """A description carrying 用户影响： but missing any of the four
        sub-fields (获得=/感知=/体验变化=/迁移指南=) is refused AT APPEND
        — the EVD-1252 class (a Check 17 after-the-fact red row) can never
        be written again."""
        before = self.evidence_bytes()
        payload = _call_evidence(
            self.gov,
            overrides={"description":
                       "B4-1 验证。"
                       + GOAL
                       + " 用户影响：获得=自动生效；感知=可见；"
                         "体验变化=正向。"},
            operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")
        self.assertIn("迁移指南=", payload["detail"])
        self.assertIn("Check 17", payload["detail"])
        self.assertEqual(self.evidence_bytes(), before)

    def test_user_impact_with_invalid_obtain_value_refused(self):
        before = self.evidence_bytes()
        payload = _call_evidence(
            self.gov,
            overrides={"description":
                       "B4-1 验证。"
                       + GOAL
                       + " 用户影响：获得=某种不在枚举里的获得途径；感知=可见；"
                         "体验变化=正向；迁移指南=不需要。"},
            operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")
        self.assertIn("获得", payload["detail"])
        self.assertEqual(self.evidence_bytes(), before)

    def test_non_active_product_row_without_passage_legacy_fixture_accepted(self):
        """FIX-665 F8 rename: this fixture has NO plan-tracker, so FEAT-046 is
        a non-active task and the write-side paragraph requirement does not
        apply (read side treats product rows as inactive too). The active-row
        refusal is covered by FIX665CorrectionWriteTests.
        test_active_product_row_without_passage_refused."""
        result = _call_evidence(
            self.gov,
            overrides={"description":
                       "B4-1 无用户影响段验证。" + GOAL},
            operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        self.assertEqual(len(self.evidence_rows()), 3)

    def test_breaking_change_without_migration_guide_refused(self):
        """FIX-406 F-2: the Check 17 rule-5 BLOCKING mirror — 体验变化=是
        (a breaking user-visible change) with 迁移指南=不需要 is refused
        at intake (migration guidance is mandatory for breaking rows)."""
        before = self.evidence_bytes()
        payload = _call_evidence(
            self.gov,
            overrides={"description":
                       "FIX-406 F-2 验证。"
                       + GOAL
                       + " 用户影响：获得=自动生效；感知=可见；"
                         "体验变化=是；迁移指南=不需要。"},
            operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")
        self.assertIn("迁移指南", payload["detail"])
        self.assertEqual(self.evidence_bytes(), before)

    def test_empty_basis_refused(self):
        payload = _call_evidence(
            self.gov,
            overrides={"basis": "  "},
            operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")

    def test_bad_date_refused(self):
        payload = _call_evidence(
            self.gov,
            overrides={"date": "2026-13-45"},
            operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")

    def test_bad_task_id_refused(self):
        payload = _call_evidence(
            self.gov,
            overrides={"task_id": "fix-100"},
            operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")

    def test_id_collision_with_archive_refused(self):
        # hot max = 902 → candidate EVD-903; the archive already holds 903
        gov2 = _make_governance_dir(self.tmp / "coll", archive=True)
        before = (gov2 / "evidence-log.md").read_bytes()
        payload = _call_evidence(gov2, operation_id=gs.new_operation_id())
        self.assertRefused(payload, "cross_record_violation")
        self.assertEqual((gov2 / "evidence-log.md").read_bytes(), before)

    def test_forward_ref_in_other_row_body_does_not_block_next_id(self):
        # FIX-576: a mention of the next id inside another record's body is
        # prose, not a record — the hot collision check is row-anchored.
        gov = _make_governance_dir(self.tmp / "fwd-evd", archive=False)
        target = gov / "evidence-log.md"
        seed, _ = gs._build_evidence_row(
            evd_id="EVD-1", task_id="FEAT-046", evd_type="产品代码",
            description=DESCRIPTION, basis=BASIS + " 另记 EVD-2，待落行。",
            artifacts="test_governance_store.py", actor="tester",
            date_str="2026-11-28", gate="G11", conclusion="✅ 完成",
            refs=[], op_id="op-seed-evd-forward-ref")
        header = target.read_text(encoding="utf-8").split("| EVD-902")[0]
        _write_bytes(target, header + seed + "\n")
        result = _call_evidence(gov, operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        self.assertEqual(result["row_id"], "EVD-2")
        rows = [line for line in
                target.read_text(encoding="utf-8").split("\n")
                if line.strip().startswith("| EVD-")]
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[-1].strip().startswith("| EVD-2 "))

    def test_dry_run_forward_ref_in_other_row_body_yields_next_id(self):
        # FIX-576 CR0-01(b): the EVD dry-run path shares _next_row_id with
        # the real write — the forward reference must yield EVD-2 and write
        # nothing.
        gov = _make_governance_dir(self.tmp / "fwd-evd-dry", archive=False)
        target = gov / "evidence-log.md"
        seed, _ = gs._build_evidence_row(
            evd_id="EVD-1", task_id="FEAT-046", evd_type="产品代码",
            description=DESCRIPTION, basis=BASIS + " 另记 EVD-2，待落行。",
            artifacts="test_governance_store.py", actor="tester",
            date_str="2026-11-28", gate="G11", conclusion="✅ 完成",
            refs=[], op_id="op-seed-evd-forward-ref")
        header = target.read_text(encoding="utf-8").split("| EVD-902")[0]
        _write_bytes(target, header + seed + "\n")
        before = target.read_bytes()
        payload = _call_evidence(gov, dry_run=True,
                                 operation_id=gs.new_operation_id())
        self.assertTrue(payload["dry_run"], payload)
        self.assertEqual(payload["next_id"], "EVD-2")
        self.assertEqual(target.read_bytes(), before)

    def test_legacy_x415_rows_untouched_after_append(self):
        gov2 = _make_governance_dir(self.tmp / "clean", archive=False)
        result = _call_evidence(gov2, operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        text = (gov2 / "evidence-log.md").read_text(encoding="utf-8")
        self.assertIn(LEGACY_9_COL, text)

    def test_same_operation_replays_without_duplicate_row(self):
        op = gs.new_operation_id()
        first = _call_evidence(self.gov, operation_id=op)
        second = _call_evidence(self.gov, operation_id=op)
        self.assertFalse(first.get("error"), first)
        self.assertFalse(second.get("error"), second)
        self.assertTrue(second.get("replayed"))
        self.assertEqual(second.get("replay_source"), "ledger")
        self.assertEqual(second["operation_id"], first["operation_id"])
        self.assertEqual(len(self.evidence_rows()), 3)

    def test_same_operation_different_payload_conflicts(self):
        op = gs.new_operation_id()
        _call_evidence(self.gov, operation_id=op)
        before = self.evidence_bytes()
        payload = _call_evidence(
            self.gov, overrides={"description": DESCRIPTION + "（改）"},
            operation_id=op)
        self.assertRefused(payload, "operation_id_conflict")
        self.assertIsNotNone(payload["observed_revision"])
        self.assertIsNone(payload["execution"])
        self.assertEqual(self.evidence_bytes(), before)

    def test_world_recovery_after_crash_between_write_and_ledger(self):
        op = gs.new_operation_id()
        # Simulate the crash window: the row landed, the ledger did not.
        target = self.gov / "evidence-log.md"
        row, _ = gs._build_evidence_row(
            evd_id="EVD-903", task_id="FEAT-046", evd_type="产品代码",
            description=DESCRIPTION, basis=BASIS, artifacts="recovery", actor="x",
            date_str="2026-09-19", gate="G11", conclusion="✅ 完成",
            refs=[], op_id=op)
        target.write_bytes(target.read_bytes() + (row + "\n").encode("utf-8"))
        result = _call_evidence(self.gov, operation_id=op)
        self.assertFalse(result.get("error"), result)
        self.assertTrue(result.get("replayed"))
        self.assertEqual(result.get("replay_source"), "world_recovery")
        rows = [line for line in
                target.read_text(encoding="utf-8").split("\n")
                if line.strip().startswith("| EVD-")]
        self.assertEqual(len(rows), 3)
        ledger = json.loads(
            (self.gov / gs.LEDGER_FILE_NAME).read_text(encoding="utf-8"))
        self.assertEqual(ledger["operations"][op]["status"], "ok")

    def test_dry_run_writes_nothing_anywhere(self):
        before = self.evidence_bytes()
        payload = _call_evidence(self.gov, dry_run=True,
                                 operation_id=gs.new_operation_id())
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["bytes_written"], 0)
        self.assertEqual(payload["next_id"], "EVD-903")
        self.assertIn("| EVD-903 ", payload["row"])
        self.assertEqual(len(gs._split_row(payload["row"]),
                         ), gs.EVIDENCE_COLUMNS)
        self.assertEqual(self.evidence_bytes(), before)
        self.assertFalse((self.gov / gs.LEDGER_FILE_NAME).exists())

    def test_expected_revision_conflict_reports_observed(self):
        payload = _call_evidence(
            self.gov, expected_revision=1,
            operation_id=gs.new_operation_id())
        self.assertRefused(payload, "revision_conflict")
        self.assertEqual(payload["observed_revision"],
                         len(self.evidence_bytes()))

    def test_concurrent_appends_lose_no_row(self):
        op_ids = [gs.new_operation_id() for _ in range(8)]
        results = [None] * 8
        barriers = threading.Barrier(8)

        def worker(index):
            barriers.wait()
            results[index] = _call_evidence(
                self.gov,
                overrides={"description": DESCRIPTION +
                           f" 并发分片 {index} 号线程的独立叙述"},
                operation_id=op_ids[index])

        threads = [threading.Thread(target=worker, args=(i,))
                   for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertTrue(all(r and not r.get("error") for r in results),
                        results)
        ids = [gs._split_row(row)[0] for row in self.evidence_rows()]
        self.assertEqual(len(ids), 2 + 8)  # fixture has 2 EVD rows
        self.assertEqual(len(set(ids)), len(ids))

    def test_lock_contention_is_retryable(self):
        target = self.gov / "evidence-log.md"
        lock_dir = self.gov / gs.LOCK_DIR_NAME
        lock_dir.mkdir(exist_ok=True)
        lock = lock_dir / "evidence-log.md.lock"
        lock.write_text("held")
        payload = _call_evidence(self.gov, timeout_seconds=0.2,
                                 operation_id=gs.new_operation_id())
        self.assertRefused(payload, "lock_contention")
        lock.unlink()

    def test_cjk_payload_survives_utf8_roundtrip(self):
        cjk = "中文载荷与 emoji 🚀 以及全角｜管道均安全"
        result = _call_evidence(
            self.gov,
            overrides={"description": DESCRIPTION + " " + cjk},
            operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        raw = self.evidence_bytes()
        text = raw.decode("utf-8")  # raises if the writer used a locale codec
        self.assertIn(cjk, text)


class ReviewedEvidenceTests(StoreTestCase):
    commands = [{"cmd": "test x | check", "exit_code": 0, "summary": "Both cases passed."}]

    def basis(self, facts):
        return "独立运行验收。结构化事实：" + json.dumps(facts, ensure_ascii=False)

    def snapshot(self):
        return {path.relative_to(self.gov): path.read_bytes() if path.is_file() else None
                for path in self.gov.rglob("*")}

    def test_partial_declaration_cannot_fall_back_to_writer_credential(self):
        # EVD-2264 had a machine receipt and commands, but missed diff and review.
        before = self.snapshot()
        for basis in (self.basis({"commands": self.commands}), "结构化事实：{bad}", "结构化事实："):
            for dry_run in (True, False):
                with self.subTest(basis=basis, dry_run=dry_run):
                    result = _call_evidence(self.gov, {"basis": basis}, dry_run=dry_run)
                    self.assertRefused(result, "schema_violation")
                    self.assertEqual(self.snapshot(), before)


    def test_review_input_remedy_keeps_ids_and_commands_separate(self):
        before = self.snapshot()
        cases = (
            (["REVIEW-FEAT-046-R0"], "A real command was run."),
            (["REVIEW-FEAT-046-R0"], self.basis({})),
            ([json.dumps({"commands": self.commands})], self.basis({"commands": self.commands})),
        )
        for ids, basis in cases:
            with self.subTest(ids=ids, basis=basis):
                outcome = _call_evidence(self.gov, {"basis": basis}, review_records=ids, dry_run=True)
                self.assertRefused(outcome, "schema_violation")
                self.assertIn("--basis or --description", outcome["detail"])
                self.assertIn('"commands"', outcome["detail"])
                if ids[0].startswith("{"):
                    self.assertIn("--review-record REVIEW-FIX-301-R0", outcome["detail"])
                self.assertEqual(self.snapshot(), before)

    def test_research_receipt_keeps_its_own_evidence_shape(self):
        basis = self.basis({"experiments": ["open-source project comparison"]})
        result = _call_evidence(self.gov, {"task_id": "AUDIT-165", "evd_type": "验收",
                                           "artifacts": "docs/research/comparison.md", "basis": basis})
        self.assertFalse(result.get("error"), result)
        self.assertFalse(vw.requires_impact_evidence("AUDIT-165", "验收", "docs/research/comparison.md"))

    def test_review_proof_owns_fields_and_replay_survives_a_different_index(self):
        records = ["REVIEW-FEAT-046-R0", "REVIEW-FEAT-046-R1"]
        supplied = {"basis": self.basis({"commands": self.commands})}
        derived = {"files_changed": ["src/a.txt", "src/b.txt"],
                   "diff_summary": "Two reviewed files differ from the base.",
                   "review": {"reviewer": "Independent reviewer", "conclusion": "APPROVED_WITH_NOTES",
                              "records": [{"id": value} for value in records]},
                   "git": {"tree": "a" * 40, "commit": None, "base": "b" * 40}}
        op_id = gs.new_operation_id()
        with mock.patch("review_record.derive_review_facts", return_value=derived) as derive:
            result = _call_evidence(self.gov, supplied, review_records=records, operation_id=op_id)
            self.assertFalse(result.get("error"), result)
            derive.assert_called_once_with(self.gov.parent, "FEAT-046", records, base=None, commit=None)
        row = self.evidence_rows()[-1]
        cells = gs._split_row(row)
        facts = json.loads(vw._extract_structured_fact_json(cells[4]))
        self.assertEqual(facts["review"]["records"], [{"id": value} for value in records])
        self.assertEqual(facts["commands"], self.commands)
        self.assertEqual(facts["files_changed"], derived["files_changed"])
        self.assertNotIn("ci", facts)
        entry = {"description": cells[3], "fact_basis": cells[4], "raw_line": row,
                 "evd_id": cells[0], "task_id": cells[1]}
        with mock.patch.object(vw, "_current_release_impact_entries", return_value=[entry]):
            checked = vw.check_structured_evidence()
        self.assertTrue(checked["pass"], checked)
        self.assertFalse(checked["entries"][0]["machine_attested"])
        self.assertEqual(checked["entries"][0]["files_changed"], 2)

        saved_bytes = self.evidence_bytes()
        with mock.patch("review_record.derive_review_facts", side_effect=AssertionError("unexpected recapture")):
            self.assertFalse(_call_evidence(self.gov, supplied, review_records=records,
                                            operation_id=op_id).get("error"))
            # Simulate a persisted row whose operation ledger has not been saved yet.
            (self.gov / gs.LEDGER_FILE_NAME).unlink()
            rejected = _call_evidence(self.gov, supplied, review_records=records[:1], operation_id=op_id)
            self.assertRefused(rejected, "operation_id_conflict")
            self.assertFalse((self.gov / gs.LEDGER_FILE_NAME).exists())
            replay = _call_evidence(self.gov, supplied, review_records=records, operation_id=op_id)
            self.assertFalse(replay.get("error"), replay)
        self.assertEqual(self.evidence_bytes(), saved_bytes)

    def test_review_refuses_extra_self_attestations_and_missing_proofs_without_writes(self):
        before = self.snapshot()
        for extra in ("files_changed", "diff_summary", "review", "git", "ci"):
            result = _call_evidence(self.gov, {"basis": self.basis({"commands": self.commands, extra: "passed"})},
                                    review_records=["REVIEW-FEAT-046-R0"])
            self.assertRefused(result, "schema_violation")
        with mock.patch("review_record.derive_review_facts", side_effect=ValueError("source changed")):
            result = _call_evidence(self.gov, {"basis": self.basis({"commands": self.commands})},
                                    review_records=["REVIEW-FEAT-046-R0"])
            self.assertRefused(result, "schema_violation")
            self.assertIn("source changed", result["detail"])
        self.assertEqual(self.snapshot(), before)

    def test_legacy_verdicts_and_review_applicability(self):
        for state in ("APPROVED", "APPROVED_WITH_NOTES", "NEEDS_CHANGE", "NEEDS_CHANGES", "BLOCKED",
                      "ABORTED", "UNKNOWN", "NOT_REQUIRED"):
            facts = {"files_changed": ["sample"], "diff_summary": "Actual diff summary",
                     "commands": self.commands, "review": {"conclusion": state, "reviewer": "historical signer"}}
            with self.subTest(state=state):
                self.assertEqual(vw._validate_structured_fact_payload(facts), [])
        facts["review"] = {"applicability": "NOT_REQUIRED", "reason": "No product code changed."}
        self.assertEqual(vw._validate_structured_fact_payload(facts), [])
        facts["review"]["conclusion"] = "APPROVED"
        self.assertTrue(vw._validate_structured_fact_payload(facts))
        facts["review"] = {"applicability": "NOT_REQUIRED", "reason": ""}
        self.assertTrue(vw._validate_structured_fact_payload(facts))


class EvidenceRefTests(StoreTestCase):
    def refs_result(self, refs, **kwargs):
        return _call_evidence(self.gov, overrides={"refs": refs},
                              operation_id=gs.new_operation_id(), **kwargs)

    def test_missing_repo_file_refused(self):
        payload = self.refs_result(["repo_file:docs/does-not-exist.md"])
        self.assertRefused(payload, "cross_record_violation")
        self.assertIn("unresolvable", payload["detail"])

    def test_existing_repo_file_recorded_resolvable(self):
        real = self.tmp / "docs" / "a.md"
        real.parent.mkdir(exist_ok=True)
        real.write_text("x", encoding="utf-8")
        result = self.refs_result(["repo_file:docs/a.md"])
        self.assertFalse(result.get("error"), result)
        self.assertIn("refs[repo_file:docs/a.md=resolvable]",
                      self.evidence_rows()[-1])

    def test_governance_id_existing_resolvable(self):
        result = self.refs_result(["governance_id:DEC-201"])
        self.assertFalse(result.get("error"), result)
        self.assertIn("refs[governance_id:DEC-201=resolvable]",
                      self.evidence_rows()[-1])

    def test_governance_id_missing_refused(self):
        payload = self.refs_result(["governance_id:DEC-999"])
        self.assertRefused(payload, "cross_record_violation")

    def test_governance_id_unknown_family_refused(self):
        payload = self.refs_result(["governance_id:XXX-1"])
        self.assertRefused(payload, "cross_record_violation")

    # ── FIX-379 item-2: id-family vocabulary aligned to a single source ──

    def _seed_plan_tracker(self, *ids):
        rows = "\n".join(
            f"| **P1** | {i} | 词表对齐夹具行 | - | 0.88.0 | 验收=测试用例 "
            f"| approved |" for i in ids)
        _write_bytes(
            self.gov / "plan-tracker.md",
            "# 计划跟踪\n\n| 优先级 | ID | 事项 | 依赖 | 版本 | "
            "执行面与验收 | 状态 |\n| --- | --- | --- | --- | --- | "
            "--- | --- |\n" + rows + "\n")

    def test_task_family_outside_old_hand_copy_now_addressable(self):
        # DOC is an authoritative task-family prefix (task_priority) that
        # the pre-FIX-379 hand-copied map omitted — a MENTIONED doc-family
        # task id must be addressable as a governance_id ref.
        self._seed_plan_tracker("DOC-042")
        result = self.refs_result(["governance_id:DOC-042"])
        self.assertFalse(result.get("error"), result)
        self.assertIn("refs[governance_id:DOC-042=resolvable]",
                      self.evidence_rows()[-1])

    def test_known_task_family_absent_id_still_refused_as_not_found(self):
        # Deriving the families is additive only: a known family with an
        # id genuinely absent from the tracker still refuses (honest
        # not-found, same closed code).
        self._seed_plan_tracker("DOC-042")
        payload = self.refs_result(["governance_id:DOC-999"])
        self.assertRefused(payload, "cross_record_violation")
        self.assertIn("not found", payload["detail"])

    def test_id_families_cover_task_family_vocabulary_single_source(self):
        # The alignment pin: every authoritative task-family prefix maps
        # to plan-tracker.md; record families keep their dedicated files;
        # the pre-alignment 13 task prefixes are all covered now.
        import task_priority as tp
        for family in tp._TASK_FAMILY_PREFIXES:
            self.assertEqual(gs._GOVERNANCE_ID_FAMILIES.get(family),
                             ("plan-tracker.md",), family)
        self.assertEqual(gs._GOVERNANCE_ID_FAMILIES["DEC"],
                         ("decision-log.md",))
        self.assertEqual(gs._GOVERNANCE_ID_FAMILIES["RISK"],
                         ("risk-log.md",))
        for family in ("EVD", "REVIEW", "RECO", "TRIAGE"):
            self.assertEqual(gs._GOVERNANCE_ID_FAMILIES[family],
                             ("evidence-log.md",), family)

    def test_url_alias_syntax_valid_not_fetched(self):
        result = self.refs_result(["url_syntax:https://example.com/doc"])
        self.assertFalse(result.get("error"), result)
        row = self.evidence_rows()[-1]
        self.assertIn("refs[url:https://example.com/doc=resolvable]", row)

    def test_url_bad_syntax_refused(self):
        payload = self.refs_result(["url:ftp://bad example"])
        self.assertRefused(payload, "cross_record_violation")

    def test_git_object_bad_form_refused(self):
        payload = self.refs_result(["git_object:DROP TABLE;"])
        self.assertRefused(payload, "cross_record_violation")

    def test_git_object_unavailable_is_not_yet_verifiable(self):
        with mock.patch.object(gs.subprocess, "run",
                               side_effect=FileNotFoundError("no git")):
            result = self.refs_result(["git_object:abc1234"])
        self.assertFalse(result.get("error"), result)
        self.assertIn("refs[git_object:abc1234=not_yet_verifiable]",
                      self.evidence_rows()[-1])

    def test_git_object_unknown_sha_in_real_repo_refused(self):
        gov = _make_governance_dir(self.tmp / "repo-case", archive=True)
        payload = _call_evidence(
            gov, overrides={"refs": ["git_object:" + "0" * 40]},
            repo_root=Path(__file__).resolve().parents[4],
            operation_id=gs.new_operation_id())
        self.assertRefused(payload, "cross_record_violation")

    def test_human_observation_recorded_not_yet_verifiable(self):
        result = self.refs_result(["human_note:用户口头确认发布窗口"])
        self.assertFalse(result.get("error"), result)
        row = self.evidence_rows()[-1]
        self.assertIn("human_observation:用户口头确认发布窗口="
                      "not_yet_verifiable", row)

    def test_unknown_kind_refused_by_contract(self):
        payload = self.refs_result(["newspaper:today"])
        self.assertRefused(payload, "schema_violation")

    def test_validation_states_stay_in_frozen_enum(self):
        for kind, value in (("repo_file", "docs/a.md"),
                            ("governance_id", "DEC-201"),
                            ("human_note", "观察")):
            real = self.tmp / "docs" / "a.md"
            real.parent.mkdir(exist_ok=True)
            real.write_text("x", encoding="utf-8")
            payload = _call_evidence(
                self.gov, dry_run=True,
                overrides={"refs": [f"{kind}:{value}"]},
                operation_id=gs.new_operation_id())
            for item in payload["refs"]:
                self.assertIn(item["validation"],
                              REFERENCE_VALIDATION_STATES)


class DecisionAppendTests(StoreTestCase):
    def call_decision(self, **overrides):
        params = dict(
            decider="Coordinator", content="决策内容样本，用于守护测试。",
            basis="依据样本", date="2026-09-19",
            governance_dir=self.gov, operation_id=None)
        params.update(overrides)
        return gs.decision_append(**params)

    def test_append_5_cell_row_at_end(self):
        result = self.call_decision(operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        rows = self.dec_rows()
        self.assertEqual(rows[-1].strip().startswith("| DEC-202"), True)
        cells = gs._split_row(rows[-1])
        self.assertEqual(len(cells), gs.DEC_COLUMNS)
        for index in range(gs.DEC_MANDATORY_CELLS):
            self.assertTrue(cells[index].strip())
        self.assertIn("机器写入：governance-store decision-append", cells[4])

    def test_four_mandatory_cells_enforced(self):
        payload = self.call_decision(decider="   ",
                                     operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")
        payload = self.call_decision(content="  ",
                                     operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")

    def test_bad_date_refused(self):
        payload = self.call_decision(date="19-09-2026",
                                     operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")

    def test_replay_and_conflict(self):
        op = gs.new_operation_id()
        first = self.call_decision(operation_id=op)
        second = self.call_decision(operation_id=op)
        self.assertTrue(second.get("replayed"))
        self.assertEqual(len(self.dec_rows()), 2)
        payload = self.call_decision(content="不同内容", operation_id=op)
        self.assertRefused(payload, "operation_id_conflict")

    def test_dry_run_zero_write(self):
        before = (self.gov / "decision-log.md").read_bytes()
        payload = self.call_decision(dry_run=True,
                                     operation_id=gs.new_operation_id())
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["next_id"], "DEC-202")
        self.assertEqual(
            (self.gov / "decision-log.md").read_bytes(), before)
        self.assertFalse((self.gov / gs.LEDGER_FILE_NAME).exists())

    def test_world_recovery(self):
        op = gs.new_operation_id()
        target = self.gov / "decision-log.md"
        row = gs._build_decision_row(
            dec_id="DEC-202", date_str="2026-09-19", decider="Coordinator",
            content="恢复样本", basis="", op_id=op)
        target.write_bytes(target.read_bytes() + (row + "\n").encode("utf-8"))
        result = self.call_decision(content="恢复样本", operation_id=op)
        self.assertTrue(result.get("replayed"))
        self.assertEqual(len(self.dec_rows()), 2)

    def test_id_collision_with_archive_refused(self):
        gov = _make_governance_dir(self.tmp / "dcoll", archive=True)
        (gov / "archive" / "evidence" / "old.md").write_text(
            "DEC-202 归档样本\n", encoding="utf-8")
        params = dict(
            decider="Coordinator", content="碰撞样本", basis="", date=None,
            governance_dir=gov, operation_id=gs.new_operation_id())
        try:
            payload = gs.decision_append(**params)
        except gs.StoreError as exc:
            payload = exc.payload
        self.assertRefused(payload, "cross_record_violation")

    def test_forward_ref_in_other_row_body_does_not_block_next_id(self):
        # FIX-576: DEC-1's body mentions DEC-2; the next append mints DEC-2
        # instead of being refused as a collision.
        gov = _make_governance_dir(self.tmp / "fwd-dec", archive=False)
        _seed_decision_log_with_forward_ref(gov)
        result = self.call_decision(governance_dir=gov,
                                    operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        self.assertEqual(result["row_id"], "DEC-2")
        rows = [line for line in
                (gov / "decision-log.md").read_text(encoding="utf-8")
                .split("\n") if line.strip().startswith("| DEC-")]
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[-1].strip().startswith("| DEC-2 "))

    def test_dry_run_forward_ref_yields_next_id_and_writes_nothing(self):
        # dry-run shares _next_row_id with the real write — the same
        # forward-reference scenario must yield DEC-2 and write nothing.
        gov = _make_governance_dir(self.tmp / "fwd-dec-dry", archive=False)
        _seed_decision_log_with_forward_ref(gov)
        before = (gov / "decision-log.md").read_bytes()
        payload = self.call_decision(governance_dir=gov, dry_run=True,
                                     operation_id=gs.new_operation_id())
        self.assertTrue(payload["dry_run"], payload)
        self.assertEqual(payload["next_id"], "DEC-2")
        self.assertEqual((gov / "decision-log.md").read_bytes(), before)

    def test_row_anchored_candidate_row_still_refused(self):
        # Guard face: max+1 cannot reach an existing row id by construction,
        # so the mock makes the candidate land on the DEC-2 record row that
        # is already present — the independent row-anchored check (not the
        # numbering arithmetic) must refuse instead of duplicating the key.
        gov = _make_governance_dir(self.tmp / "guard-dec", archive=False)
        text = ("| DEC-1 | 2026-11-28 | Coordinator | 种子 | 依据 |\n"
                "| DEC-2 | 2026-11-28 | Coordinator | 已存在的记录行 | 依据 |\n")
        with mock.patch.object(gs, "_hot_id_numbers", return_value=[1]):
            with self.assertRaises(gs.StoreError) as caught:
                gs._next_row_id(gov, text, gs.DEC_ROW_PREFIX)
        self.assertEqual(caught.exception.payload["code"],
                         "cross_record_violation")

    def test_candidate_mentioned_in_body_without_row_is_not_a_collision(self):
        # CR0-01(a): same mock, candidate DEC-2 appears only inside DEC-1's
        # body — no row starts with DEC-2, so the id is returned.
        gov = _make_governance_dir(self.tmp / "guard-body", archive=False)
        text = ("| DEC-1 | 2026-11-28 | Coordinator | 另记 DEC-2 尚未落行"
                " | 依据 |\n")
        with mock.patch.object(gs, "_hot_id_numbers", return_value=[1]):
            self.assertEqual(
                gs._next_row_id(gov, text, gs.DEC_ROW_PREFIX), "DEC-2")

    def test_candidate_word_boundary_skips_longer_row_ids(self):
        # CR0-01(a): DEC-20 and DEC-2x rows do not end the DEC-2 token —
        # dropping the trailing \b would make this refuse.
        gov = _make_governance_dir(self.tmp / "guard-boundary", archive=False)
        text = ("| DEC-1 | 2026-11-28 | Coordinator | 种子 | 依据 |\n"
                "| DEC-20 | 2026-11-28 | Coordinator | 另一条记录 | 依据 |\n"
                "| DEC-2x | 2026-11-28 | Coordinator | 非数字后缀 | 依据 |\n")
        with mock.patch.object(gs, "_hot_id_numbers", return_value=[1]):
            self.assertEqual(
                gs._next_row_id(gov, text, gs.DEC_ROW_PREFIX), "DEC-2")

    def test_raw_pipe_refused(self):
        payload = self.call_decision(content="含 | 管道",
                                     operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")


class LocksExtendTests(StoreTestCase):
    def call_extend(self, **overrides):
        params = dict(
            task_id="FIX-100", files=["docs/a.md"], ttl_seconds=None,
            extend_by=None, reason="续期", governance_dir=self.gov,
            operation_id=None)
        params.update(overrides)
        return gs.locks_extend(**params)

    def test_fresh_apply_reports_replayed_false(self):
        result = self.call_extend(extend_by=60)
        self.assertIs(result["replayed"], False)
        self.assertEqual(result["replay_source"], "apply")

    def test_extend_absolute_updates_entry_keep_identity(self):
        result = self.call_extend(ttl_seconds=7200,
                                  operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        data = json.loads(
            (self.gov / "agent-locks.json").read_text(encoding="utf-8"))
        entry = data["file_locks"]["docs/a.md"]
        self.assertEqual(entry["ttl_seconds"], 7200)
        self.assertEqual(entry["locked_by"], "FIX-100")
        self.assertEqual(entry["locked_at"], "2026-09-19T10:00:00")
        self.assertTrue(entry["ttl_reason"].startswith("extend:"))
        self.assertEqual(gs._validate_locks_schema(data), [])

    def test_extend_delta(self):
        result = self.call_extend(extend_by=600,
                                  operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        data = json.loads(
            (self.gov / "agent-locks.json").read_text(encoding="utf-8"))
        self.assertEqual(data["file_locks"]["docs/a.md"]["ttl_seconds"], 4200)

    def test_refuses_foreign_or_missing_lock(self):
        payload = self.call_extend(files=["docs/other.md"],
                                   ttl_seconds=1,
                                   operation_id=gs.new_operation_id())
        self.assertRefused(payload, "cross_record_violation")
        gov2 = _make_governance_dir(self.tmp / "nolock")
        data = json.loads(
            (gov2 / "agent-locks.json").read_text(encoding="utf-8"))
        del data["file_locks"]["docs/a.md"]
        (gov2 / "agent-locks.json").write_text(
            json.dumps(data), encoding="utf-8")
        payload = gs.locks_extend(
            task_id="FIX-100", files=["docs/a.md"], ttl_seconds=1,
            extend_by=None, reason="r", governance_dir=gov2,
            operation_id=gs.new_operation_id())
        self.assertRefused(payload, "cross_record_violation")

    def test_requires_exactly_one_ttl_flag(self):
        payload = self.call_extend(operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")
        payload = self.call_extend(ttl_seconds=10, extend_by=5,
                                   operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")

    def test_replay_does_not_double_extend(self):
        op = gs.new_operation_id()
        first = self.call_extend(extend_by=600, operation_id=op)
        second = self.call_extend(extend_by=600, operation_id=op)
        self.assertTrue(second.get("replayed"))
        data = json.loads(
            (self.gov / "agent-locks.json").read_text(encoding="utf-8"))
        self.assertEqual(data["file_locks"]["docs/a.md"]["ttl_seconds"], 4200)
        self.assertEqual(first["code"], "ok")

    def test_resume_applies_once_from_baseline(self):
        op = gs.new_operation_id()
        fingerprint = gs._fingerprint({
            "command": "locks-extend", "task": "FIX-100",
            "files": ["docs/a.md"], "ttl_seconds": None,
            "extend_by": 600, "reason": "续期",
        })
        baseline = {"file_locks": {"docs/a.md": {
            "locked_by": "FIX-100", "locked_at": "2026-09-19T10:00:00",
            "ttl_seconds": 3600, "ttl_reason": "seed"}}}
        target_state = {"file_locks": {"docs/a.md": dict(
            baseline["file_locks"]["docs/a.md"], ttl_seconds=4200,
            ttl_reason="extend: 续期")}}
        entry = gs._ledger_entry(
            op, "locks-extend", "FIX-100", fingerprint, status="pending",
            revision=None, now=datetime(2026, 9, 19, 10, 0, 0),
            pending_effects=target_state, baseline_effects=baseline)

        def seed(ledger):
            ledger["operations"][op] = entry

        gs._ledger_transaction(self.gov, seed)
        result = self.call_extend(extend_by=600, operation_id=op)
        self.assertFalse(result.get("error"), result)
        # FEAT-055 (batch-2.0): tightened from the original
        # assertIn(..., ("apply", "resume")).  This scenario's world is at
        # the RECORDED BASELINE (crash before apply), so the shared locks
        # pipeline re-applies the deterministic mutator exactly once and
        # completes — replay_source == "apply" is this leg's exact contract
        # (_locks_execute docstring: world==baseline → re-apply → complete);
        # conflating it with "resume" would let an apply-leg regression hide.
        self.assertEqual(result.get("replay_source"), "apply")
        data = json.loads(
            (self.gov / "agent-locks.json").read_text(encoding="utf-8"))
        self.assertEqual(data["file_locks"]["docs/a.md"]["ttl_seconds"], 4200)
        ledger = json.loads(
            (self.gov / gs.LEDGER_FILE_NAME).read_text(encoding="utf-8"))
        self.assertEqual(ledger["operations"][op]["status"], "ok")

    def test_resume_completes_without_reapplying_when_target_reached(self):
        """FEAT-055 (batch-2.0): the resume leg gets its own exact pin —
        world==pending_effects (the crash happened AFTER the apply) → the
        re-run completes from the recorded target, reports
        replay_source == "resume" and never mutates the TTL again."""
        op = gs.new_operation_id()
        fingerprint = gs._fingerprint({
            "command": "locks-extend", "task": "FIX-100",
            "files": ["docs/a.md"], "ttl_seconds": None,
            "extend_by": 600, "reason": "续期",
        })
        target_state = {"file_locks": {"docs/a.md": {
            "locked_by": "FIX-100", "locked_at": "2026-09-19T10:00:00",
            "ttl_seconds": 4200, "ttl_reason": "extend: 续期"}}}
        entry = gs._ledger_entry(
            op, "locks-extend", "FIX-100", fingerprint, status="pending",
            revision=None, now=datetime(2026, 9, 19, 10, 0, 0),
            pending_effects=target_state,
            baseline_effects={"file_locks": {"docs/a.md": dict(
                target_state["file_locks"]["docs/a.md"],
                ttl_seconds=3600, ttl_reason="seed")}})

        def seed(ledger):
            ledger["operations"][op] = entry

        gs._ledger_transaction(self.gov, seed)
        # the world is ALREADY at the recorded target: the locks file
        # carries ttl 4200 — the apply happened, only the ledger completion
        # was lost to the crash.
        locks = json.loads(
            (self.gov / "agent-locks.json").read_text(encoding="utf-8"))
        locks["file_locks"]["docs/a.md"]["ttl_seconds"] = 4200
        locks["file_locks"]["docs/a.md"]["ttl_reason"] = "extend: 续期"
        gs._atomic_write_bytes(
            self.gov / "agent-locks.json",
            (json.dumps(locks, ensure_ascii=False, indent=4) + "\n")
            .encode("utf-8"))
        result = self.call_extend(extend_by=600, operation_id=op)
        self.assertFalse(result.get("error"), result)
        self.assertEqual(result.get("replay_source"), "resume")
        data = json.loads(
            (self.gov / "agent-locks.json").read_text(encoding="utf-8"))
        self.assertEqual(data["file_locks"]["docs/a.md"]["ttl_seconds"],
                         4200)  # completed, never re-applied (+600)

    def test_drift_refuses_manual_intervention(self):
        op = gs.new_operation_id()
        fingerprint = gs._fingerprint({
            "command": "locks-extend", "task": "FIX-100",
            "files": ["docs/a.md"], "ttl_seconds": None,
            "extend_by": 600, "reason": "续期",
        })
        entry = gs._ledger_entry(
            op, "locks-extend", "FIX-100", fingerprint, status="pending",
            revision=None, now=datetime(2026, 9, 19, 10, 0, 0),
            pending_effects={"file_locks": {"docs/a.md": {
                "ttl_seconds": 9999}}},
            baseline_effects={"file_locks": {"docs/a.md": {
                "ttl_seconds": 1}}})

        def seed(ledger):
            ledger["operations"][op] = entry

        gs._ledger_transaction(self.gov, seed)
        payload = self.call_extend(extend_by=600, operation_id=op)
        self.assertRefused(payload, "manual_intervention")

    def test_unknown_task_refused(self):
        payload = self.call_extend(task_id="FIX-999", ttl_seconds=10,
                                   operation_id=gs.new_operation_id())
        self.assertRefused(payload, "cross_record_violation")

    def test_corrupt_locks_refused_fail_closed(self):
        gov2 = _make_governance_dir(self.tmp / "corrupt")
        (gov2 / "agent-locks.json").write_text("{not json", encoding="utf-8")
        payload = gs.locks_extend(
            task_id="FIX-100", files=["docs/a.md"], ttl_seconds=10,
            extend_by=None, reason="r", governance_dir=gov2,
            operation_id=gs.new_operation_id())
        self.assertRefused(payload, "manual_intervention")


    def test_same_op_different_payload_conflicts_structured(self):
        # P0-1 red phase: the conflict leg must produce a STRUCTURED
        # operation_id_conflict (carrying observed_revision per the frozen
        # face-5 invariant), never an uncaught ContractViolation.
        op = gs.new_operation_id()
        first = self.call_extend(extend_by=600, operation_id=op)
        self.assertFalse(first.get("error"), first)
        before = (self.gov / "agent-locks.json").read_bytes()
        payload = self.call_extend(extend_by=700, reason="改错字",
                                   operation_id=op)
        self.assertRefused(payload, "operation_id_conflict")
        self.assertIsNotNone(payload["observed_revision"])
        self.assertIsNone(payload["execution"])
        self.assertEqual(
            (self.gov / "agent-locks.json").read_bytes(), before)

    def test_same_op_different_payload_conflicts_cli_exit2(self):
        op = gs.new_operation_id()
        first = subprocess.run(
            [sys.executable, str(_INFRA_DIR / "governance_store.py"),
             "--project-root", str(self.tmp),
             "locks-extend", "--task", "FIX-100", "--files", "docs/a.md",
             "--extend-by", "600", "--reason", "first",
             "--operation-id", op],
            capture_output=True, timeout=60)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        second = subprocess.run(
            [sys.executable, str(_INFRA_DIR / "governance_store.py"),
             "--project-root", str(self.tmp),
             "locks-extend", "--task", "FIX-100", "--files", "docs/a.md",
             "--extend-by", "700", "--reason", "typo",
             "--operation-id", op],
            capture_output=True, timeout=60)
        self.assertEqual(second.returncode, 2, second.stdout + second.stderr)
        payload = json.loads(second.stdout.decode("utf-8"))
        self.assertEqual(payload["code"], "operation_id_conflict")
        self.assertIsNotNone(payload["observed_revision"])
        self.assertNotIn("ContractViolation",
                         second.stderr.decode("utf-8"))

    def test_dry_run_executes_id_collision_check(self):
        # P2-1: dry-run must run the SAME collision-checked id assignment
        # as a real write — a dry-run PASS predicts the real write.
        gov2 = _make_governance_dir(self.tmp / "drycoll", archive=True)
        before = (gov2 / "evidence-log.md").read_bytes()
        payload = _call_evidence(gov2, dry_run=True,
                                 operation_id=gs.new_operation_id())
        self.assertRefused(payload, "cross_record_violation")
        self.assertEqual((gov2 / "evidence-log.md").read_bytes(), before)

    def test_ledger_entry_without_fingerprint_refused(self):
        # P2-2: a tampered ok-entry with no fingerprint must not make
        # decide_operation_replay treat the op as unseen (double-apply).
        op = gs.new_operation_id()

        def seed(ledger):
            ledger["operations"][op] = {
                "schema_version": 1, "command": "locks-extend",
                "task_id": "FIX-100", "input_fingerprint": None,
                "status": "ok",
                "result": {"operation_id": op, "code": "ok",
                           "new_revision": 1, "observed_revision": None,
                           "execution": "succeeded", "detail": None},
                "pending_effects": None, "baseline_effects": None,
                "recorded_at": "2026-09-19T10:00:00",
                "updated_at": "2026-09-19T10:00:00",
            }

        gs._ledger_transaction(self.gov, seed)
        before = (self.gov / "agent-locks.json").read_bytes()
        payload = self.call_extend(extend_by=600, operation_id=op)
        self.assertRefused(payload, "manual_intervention")
        self.assertEqual(
            (self.gov / "agent-locks.json").read_bytes(), before)

    def test_split_cli_list_accepts_both_separators(self):
        # P2-3: the --files help promises semicolon AND comma forms;
        # refs keep the semicolon-only splitter (a URL value may contain
        # a comma).
        self.assertEqual(gs._split_cli_list("a;b,c"),
                         ["a", "b", "c"])
        self.assertEqual(gs._split_cli_list("a, b ; c"),
                         ["a", "b", "c"])
        self.assertEqual(gs._split_refs_list("url:https://x.io/a,b;c:d"),
                         ["url:https://x.io/a,b", "c:d"])

    def test_empty_target_refused_at_entry_even_with_cas(self):
        # P2-4: an empty hot file is refused BEFORE the CAS check — an
        # observed revision of 0 cannot back the conflict channel.
        target = self.gov / "evidence-log.md"
        target.write_bytes(b"")
        payload = _call_evidence(self.gov, expected_revision=5,
                                 operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")
        self.assertIn("empty", payload["detail"])
        self.assertEqual(target.read_bytes(), b"")
        gov2 = _make_governance_dir(self.tmp / "emptydec")
        (gov2 / "decision-log.md").write_bytes(b"")
        payload = gs.decision_append(
            decider="Coordinator", content="x", basis="", date=None,
            governance_dir=gov2, expected_revision=5,
            operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")

    def test_cli_lock_contention_exits_3(self):
        # P3-10: the retryable disposition surfaces as CLI exit 3.
        lock_dir = self.gov / gs.LOCK_DIR_NAME
        lock_dir.mkdir(exist_ok=True)
        lock = lock_dir / "evidence-log.md.lock"
        lock.write_text("held")
        proc = subprocess.run(
            [sys.executable, str(_INFRA_DIR / "governance_store.py"),
             "--project-root", str(self.tmp),
             "evidence-append", "--task", "FEAT-046", "--type", "产品代码",
             "--description", DESCRIPTION, "--basis", BASIS,
             "--artifacts", "guard", "--timeout", "0.2",
             "--operation-id", gs.new_operation_id()],
            capture_output=True, timeout=60)
        lock.unlink()
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(payload["code"], "lock_contention")
        self.assertEqual(payload["disposition"], "retryable")


class LocksAmendTests(StoreTestCase):
    def call_amend(self, **overrides):
        params = dict(
            task_id="FIX-100", add_file=None, expected_new=False,
            ttl_seconds=None, extend_by=None, reason="外扩",
            governance_dir=self.gov, repo_root=self.tmp, operation_id=None)
        params.update(overrides)
        return gs.locks_amend(**params)

    def _amend_cli(self, *options):
        output = io.StringIO()
        with mock.patch.object(gs.sys, "stdout", output):
            code = gs.main(["--project-root", str(self.tmp), "locks-amend",
                            "--task", "FIX-100", "--reason", "r", *options])
        return code, json.loads(output.getvalue())

    def _make_paths(self, *names):
        (self.tmp / "docs").mkdir(exist_ok=True)
        for name in names:
            (self.tmp / name).touch()

    def test_fresh_apply_reports_replayed_false(self):
        result = self.call_amend(add_file="docs/b.md", expected_new=True)
        self.assertIs(result["replayed"], False)
        self.assertEqual(result["replay_source"], "apply")

    def test_cli_two_add_files_both_written(self):
        self._make_paths("docs/b.md", "docs/c.md")
        code, result = self._amend_cli("--add-file", "docs/c.md", "--add-file", "docs/b.md")
        self.assertEqual(code, 0, result)
        state = json.loads((self.gov / gs.LOCKS_FILE_NAME).read_bytes())
        for files in (state["active_tasks"]["FIX-100"]["target_files"],
                      state["active_tasks"]["FIX-100"]["files"], list(state["file_locks"])):
            self.assertEqual(files, ["docs/a.md", "docs/b.md", "docs/c.md"])

    def test_library_add_files_and_dedupe(self):
        op = gs.new_operation_id()
        result = self.call_amend(add_file="docs/b.md", add_files=["docs/c.md", "docs/b.md"],
                                 expected_new=True, operation_id=op)
        self.assertEqual(result["held_files"], ["docs/a.md", "docs/b.md", "docs/c.md"])
        code, again = self._amend_cli("--add-file", "docs/b.md", "--add-file", "docs/c.md",
                                      "--add-file", "docs/b.md", "--expected-new")
        self.assertEqual(code, 0, again)
        prior = (self.gov / gs.LOCKS_FILE_NAME).read_bytes()
        replay = self.call_amend(add_files=["docs/b.md", "docs/c.md"], expected_new=True, operation_id=op)
        self.assertEqual(replay["replay_source"], "ledger")
        self.assertIs(replay["replayed"], True)
        self.assertEqual(prior, (self.gov / gs.LOCKS_FILE_NAME).read_bytes())
        self.assertEqual(json.loads(prior)["active_tasks"]["FIX-100"]["files"].count("docs/b.md"), 1)

    def _refuse_conflicted_pair(self, conflict_name, good_name):
        """Zero-write refusal for a batch whose ``conflict_name`` is held by
        another task.  G7R (review G7-N2, P11 basis): the two callers now pick
        names that sort BEFORE and AFTER the good file, so the sorted
        processing order (the implementation de-dups then sorts; CLI argument
        order is irrelevant) hits the conflict first in one case and last in
        the other.  The fixture lock is unexpired relative to the real CLI
        clock, otherwise it tests the takeover rule instead of the refusal."""
        p = self.gov / gs.LOCKS_FILE_NAME
        locks = json.loads(p.read_bytes())
        locks["file_locks"][conflict_name] = dict(
            locks["file_locks"]["docs/a.md"], locked_by="FIX-200",
            locked_at=datetime.now().replace(microsecond=0).isoformat(),
            ttl_seconds=3600)
        p.write_text(json.dumps(locks), encoding="utf-8")
        before = p.read_bytes()
        # CLI order deliberately differs from the sorted order.
        code, result = self._amend_cli(
            "--add-file", good_name, "--add-file", conflict_name,
            "--expected-new")
        self.assertEqual(code, 2, result)
        self.assertRefused(result, "cross_record_violation")
        self.assertIn("FIX-200", result["detail"])
        self.assertEqual(before, p.read_bytes())
        self.assertFalse((self.gov / gs.LEDGER_FILE_NAME).exists())

    def test_second_file_invalid_writes_neither(self):
        # Sorted order: docs/aa.md (good) then docs/zz.md (conflict) — the
        # in-memory addition happens first, then the conflict rejects all.
        self._refuse_conflicted_pair("docs/zz.md", "docs/aa.md")

    def test_first_file_invalid_writes_neither(self):
        # Sorted order: docs/aa.md (conflict) first, docs/zz.md (good) after.
        self._refuse_conflicted_pair("docs/aa.md", "docs/zz.md")

    def test_missing_second_file_refused_before_lock(self):
        self._make_paths("docs/b.md")
        p = self.gov / gs.LOCKS_FILE_NAME
        before = p.read_bytes()
        code, result = self._amend_cli("--add-file", "docs/b.md", "--add-file", "docs/gone.md")
        self.assertEqual(code, 2)
        self.assertRefused(result, "cross_record_violation")
        self.assertIn("docs/gone.md", result["detail"])
        self.assertEqual(before, p.read_bytes())
        self.assertFalse((self.gov / gs.LEDGER_FILE_NAME).exists())
        self.assertFalse((self.gov / gs.LOCK_DIR_NAME).exists())

    def test_all_missing_paths_and_forbidden_input_remain_atomic(self):
        code, result = self._amend_cli("--add-file", "docs/b.md", "--add-file", "docs/c.md")
        self.assertEqual(code, 2)
        for name in ("docs/b.md", "docs/c.md"):
            self.assertIn(name, result["detail"])
        before = (self.gov / gs.LOCKS_FILE_NAME).read_bytes()
        for names in [("\x85docs/b.md", "docs/c.md"), ("docs/b.md", "docs/c.md\u2028")]:
            code, result = self._amend_cli("--add-file", names[0], "--add-file", names[1], "--expected-new")
            self.assertEqual(code, 2)
            self.assertEqual(result["code"], "control_character")
            self.assertEqual(result["disposition"], "validation")
        self.assertEqual(before, (self.gov / gs.LOCKS_FILE_NAME).read_bytes())
        self.assertFalse((self.gov / gs.LEDGER_FILE_NAME).exists())
        self.assertFalse((self.gov / gs.LOCK_DIR_NAME).exists())

    def test_success_output_echoes_held_files(self):
        tuned = self.call_amend(ttl_seconds=60)
        self.assertIn("全部锁", tuned["ttl_scope"])
        self.assertEqual(tuned["retuned_count"], 1)
        self.assertEqual(tuned["held_files"], ["docs/a.md"])
        added = self.call_amend(add_files=["docs/b.md", "docs/c.md"], expected_new=True)
        self.assertEqual(added["held_files"], ["docs/a.md", "docs/b.md", "docs/c.md"])
        self.assertEqual(added["held_count"], 3)
        self.assertNotIn("ttl_scope", added)
        self.assertNotIn("retuned_count", added)

    def test_reapply_and_resume_legs_replayed_values(self):
        for point, source, replayed in [("_apply_locks", "apply", False),
                                        ("_complete_pending", "resume", True)]:
            with self.subTest(point=point):
                gov = _make_governance_dir(self.tmp / source)
                args = dict(task_id="FIX-100", add_files=["docs/c.md", "docs/b.md"],
                            expected_new=True, reason="r", operation_id=gs.new_operation_id(),
                            governance_dir=gov)
                with mock.patch.object(gs, point, side_effect=RuntimeError("interrupted")):
                    with self.assertRaisesRegex(RuntimeError, "interrupted"):
                        gs.locks_amend(**args, now=datetime(2026, 11, 29))
                pending = gs._load_ledger(gov)["operations"][args["operation_id"]]["pending_effects"]
                result = gs.locks_amend(**dict(args, add_files=["docs/b.md", "docs/c.md"]),
                                        now=datetime(2026, 11, 30))
                self.assertTrue(gs._state_matches(gs.locks_load(gov)[1], pending))
                self.assertIs(result["replayed"], replayed)
                self.assertEqual(result["replay_source"], source)
                self.assertEqual(result["held_files"], ["docs/a.md", "docs/b.md", "docs/c.md"])

    def test_pre_upgrade_pending_fingerprint_is_conflict(self):
        op = gs.new_operation_id()
        old = gs._fingerprint(dict(command="locks-amend", task="FIX-100", add_file="docs/b.md",
                                   expected_new=True, ttl_seconds=None, extend_by=None, reason="外扩"))
        entry = gs._ledger_entry(op, "locks-amend", "FIX-100", old, status="pending",
                                 revision=None, now=datetime(2026, 9, 19),
                                 baseline_effects={"file_locks": {"docs/b.md": {}}},
                                 pending_effects={"file_locks": {"docs/b.md": {"locked_by": "FIX-100"}}})
        gs._ledger_transaction(self.gov, lambda ledger: ledger["operations"].update({op: entry}))
        files = [self.gov / name for name in (gs.LOCKS_FILE_NAME, gs.LEDGER_FILE_NAME)]
        before = [p.read_bytes() for p in files]
        result = self.call_amend(add_file="docs/b.md", expected_new=True, operation_id=op)
        self.assertRefused(result, "operation_id_conflict")
        self.assertEqual(before, [p.read_bytes() for p in files])

    def test_same_op_different_payload_conflicts_structured(self):
        # P0-1 amend-side red phase: structured operation_id_conflict with
        # observed_revision (frozen face-5 invariant), world unchanged.
        real = self.tmp / "docs" / "b.md"
        real.parent.mkdir(exist_ok=True)
        real.write_text("x", encoding="utf-8")
        op = gs.new_operation_id()
        first = self.call_amend(add_file="docs/b.md", operation_id=op)
        self.assertFalse(first.get("error"), first)
        before = (self.gov / "agent-locks.json").read_bytes()
        payload = self.call_amend(add_file="docs/b.md", reason="改错字",
                                  operation_id=op)
        self.assertRefused(payload, "operation_id_conflict")
        self.assertIsNotNone(payload["observed_revision"])
        self.assertIsNone(payload["execution"])
        self.assertEqual(
            (self.gov / "agent-locks.json").read_bytes(), before)

    def test_add_existing_file_updates_task_and_locks(self):
        real = self.tmp / "docs" / "b.md"
        real.parent.mkdir(exist_ok=True)
        real.write_text("x", encoding="utf-8")
        result = self.call_amend(add_file="docs/b.md",
                                 operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        data = json.loads(
            (self.gov / "agent-locks.json").read_text(encoding="utf-8"))
        self.assertEqual(gs._validate_locks_schema(data), [])
        entry = data["file_locks"]["docs/b.md"]
        self.assertEqual(entry["locked_by"], "FIX-100")
        self.assertEqual(entry["ttl_seconds"], 3600)
        self.assertNotIn("expected_new", entry)
        active = data["active_tasks"]["FIX-100"]
        self.assertIn("docs/b.md", active["target_files"])
        self.assertIn("docs/b.md", active["files"])

    def test_add_expected_new_file(self):
        result = self.call_amend(add_file="docs/new.md", expected_new=True,
                                 operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        data = json.loads(
            (self.gov / "agent-locks.json").read_text(encoding="utf-8"))
        self.assertTrue(data["file_locks"]["docs/new.md"]["expected_new"])

    def test_add_missing_file_without_expected_new_refused(self):
        payload = self.call_amend(add_file="docs/ghost.md",
                                  operation_id=gs.new_operation_id())
        self.assertRefused(payload, "cross_record_violation")

    def test_add_file_conflict_with_other_owner_refused(self):
        """An UNEXPIRED foreign lock still refuses (FIX-709 G7, P11 basis:
        DEC-639/DEC-640 — the takeover rule only covers stale residue; the
        live conflict keeps its zero-write refusal).  The clock is injected
        because the fixture's 60s TTL must be live relative to the judgment
        now: under the real clock this fixture is expired and encodes the
        OLD unconditional-refusal behaviour, which the takeover rule
        deliberately replaces."""
        gov2 = _make_governance_dir(self.tmp / "conflict")
        root = self.tmp / "conflict"
        (root / "docs").mkdir(parents=True, exist_ok=True)
        (root / "docs" / "b.md").touch()
        data = json.loads(
            (gov2 / "agent-locks.json").read_text(encoding="utf-8"))
        data["file_locks"]["docs/b.md"] = {
            "locked_by": "FIX-200", "locked_at": "2026-09-19T10:00:00",
            "ttl_seconds": 60, "ttl_reason": "other"}
        (gov2 / "agent-locks.json").write_text(json.dumps(data),
                                               encoding="utf-8")
        before = (gov2 / "agent-locks.json").read_bytes()
        payload = gs.locks_amend(
            task_id="FIX-100", add_file="docs/b.md", expected_new=False,
            ttl_seconds=None, extend_by=None, reason="r", governance_dir=gov2,
            repo_root=root, operation_id=gs.new_operation_id(),
            now=datetime(2026, 9, 19, 10, 0, 30))
        self.assertRefused(payload, "cross_record_violation")
        self.assertIn("FIX-200", payload["detail"])
        self.assertEqual(before, (gov2 / "agent-locks.json").read_bytes())
        self.assertFalse((gov2 / gs.LEDGER_FILE_NAME).exists())

    def test_add_file_takes_over_expired_foreign_lock(self):
        """FIX-709 G7 / design 7.2: ``locks-amend --add-file`` follows the
        acquisition rule — an EXPIRED foreign entry is stale residue, taken
        over under the same target lock and disclosed on the receipt.  Driven
        through the real CLI (``gs.main``), not the library helper."""
        self._make_paths("docs/b.md")
        p = self.gov / gs.LOCKS_FILE_NAME
        locks = json.loads(p.read_bytes())
        locks["active_tasks"]["FIX-200"] = {
            "spawned_at": "2020-01-01T00:00:00",
            "coordinator_session": "s", "target_files": ["docs/b.md"],
        }
        locks["file_locks"]["docs/b.md"] = {
            "locked_by": "FIX-200", "locked_at": "2020-01-01T00:00:00",
            "ttl_seconds": 60, "ttl_reason": "stale"}
        p.write_text(json.dumps(locks, indent=4), encoding="utf-8")
        code, result = self._amend_cli("--add-file", "docs/b.md")
        self.assertEqual(code, 0, result)
        data = json.loads(p.read_text(encoding="utf-8"))
        entry = data["file_locks"]["docs/b.md"]
        self.assertEqual(entry["locked_by"], "FIX-100")
        self.assertNotEqual(entry["locked_at"], "2020-01-01T00:00:00")
        # G7R (review G7-N2): the rewritten entry carries THIS task's lease
        # fields, not the stale holder's — checked directly, not only via
        # the schema validator and the changed owner.
        self.assertEqual(entry["ttl_seconds"], 3600)  # _task_reference_entry
        self.assertEqual(entry["ttl_reason"], "r")  # _amend_cli's --reason
        self.assertIn("docs/b.md", data["active_tasks"]["FIX-100"]["files"])
        self.assertIn("docs/b.md", data["active_tasks"]["FIX-100"]["target_files"])
        # The stale holder's active_tasks entry is KEPT (same rule as
        # acquisition, review G5 N-8) and the receipt says how to clear it.
        self.assertIn("FIX-200", data["active_tasks"])
        warnings = result.get("warnings") or []
        self.assertEqual(len(warnings), 1, result)
        self.assertTrue(warnings[0].startswith("reclaimed_expired_lock:"))
        self.assertIn("FIX-200", warnings[0])
        self.assertIn("active_tasks entry is KEPT", warnings[0])
        self.assertIn("locks-release", warnings[0])

    def test_add_file_takes_over_expired_lock_without_holder_entry(self):
        """FIX-709 G7: the disclosure must state the holder's actual state —
        no ``active_tasks`` entry means nothing to release (G5N wording)."""
        self._make_paths("docs/b.md")
        p = self.gov / gs.LOCKS_FILE_NAME
        locks = json.loads(p.read_bytes())
        locks["file_locks"]["docs/b.md"] = {
            "locked_by": "FIX-200", "locked_at": "2020-01-01T00:00:00",
            "ttl_seconds": 60, "ttl_reason": "stale"}
        p.write_text(json.dumps(locks, indent=4), encoding="utf-8")
        result = self.call_amend(
            add_file="docs/b.md", operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        warnings = result.get("warnings") or []
        self.assertEqual(len(warnings), 1, result)
        self.assertIn("no active_tasks entry", warnings[0])
        self.assertNotIn("is KEPT", warnings[0])
        self.assertEqual(
            json.loads(p.read_text(encoding="utf-8"))["file_locks"]
            ["docs/b.md"]["locked_by"], "FIX-100")

    # G7R (review G7-F1): shapes where the expiry judgment has no valid
    # date/TTL contract — every one must read as NOT expired (strict side).
    _MALFORMED_FOREIGN_ENTRIES = {
        "compact_numeric_date": {"locked_at": 20200101, "ttl_seconds": 60},
        "date_bool": {"locked_at": True, "ttl_seconds": 60},
        "date_list": {"locked_at": [2020, 1, 1], "ttl_seconds": 60},
        "date_dict": {"locked_at": {"year": 2020}, "ttl_seconds": 60},
        "boolean_ttl": {"locked_at": "2020-01-01T00:00:00", "ttl_seconds": True},
        "negative_ttl": {"locked_at": "2020-01-01T00:00:00", "ttl_seconds": -60},
    }

    def test_malformed_foreign_entries_never_take_over(self):
        """G7R / review G7-F1: a foreign entry whose date is not a plain
        string or whose TTL is not a non-bool number is NOT stale residue —
        amend refuses it as a live conflict, writes nothing and registers no
        operation.  G7R2 (review G7R-N1): every subtest gets its OWN
        governance directory and ledger, so a failure in one shape can never
        be caused by an earlier subtest's ledger — the assertion is per-shape."""
        for name, shape in self._MALFORMED_FOREIGN_ENTRIES.items():
            with self.subTest(case=name):
                root = self.tmp / ("malformed-" + name)
                gov = _make_governance_dir(root)
                (root / "docs").mkdir(parents=True, exist_ok=True)
                (root / "docs" / "b.md").touch()
                p = gov / gs.LOCKS_FILE_NAME
                locks = json.loads(p.read_bytes())
                locks["active_tasks"]["FIX-200"] = {
                    "spawned_at": "2020-01-01T00:00:00",
                    "coordinator_session": "s", "target_files": ["docs/b.md"]}
                entry = dict(shape, locked_by="FIX-200", ttl_reason="malformed")
                locks["file_locks"]["docs/b.md"] = entry
                p.write_text(json.dumps(locks, indent=4), encoding="utf-8")
                before = p.read_bytes()
                payload = gs.locks_amend(
                    task_id="FIX-100", add_file="docs/b.md", reason="外扩",
                    governance_dir=gov, repo_root=root,
                    operation_id=gs.new_operation_id())
                self.assertRefused(payload, "cross_record_violation")
                self.assertEqual(before, p.read_bytes())
                self.assertFalse((gov / gs.LEDGER_FILE_NAME).exists())

    def test_malformed_holder_field_refused_fail_closed(self):
        """G7R / review G7-N1: ``locked_by`` must be a non-empty string — a
        list shape is refused on the existing schema boundary (never treated
        as "no active_tasks entry", never a TypeError)."""
        self._make_paths("docs/b.md")
        p = self.gov / gs.LOCKS_FILE_NAME
        locks = json.loads(p.read_bytes())
        locks["file_locks"]["docs/b.md"] = {
            "locked_by": ["FIX-200"], "locked_at": "2020-01-01T00:00:00",
            "ttl_seconds": 60, "ttl_reason": "malformed holder"}
        p.write_text(json.dumps(locks), encoding="utf-8")
        before = p.read_bytes()
        code, result = self._amend_cli("--add-file", "docs/b.md")
        self.assertEqual(code, 2, result)
        self.assertEqual(result.get("code"), "manual_intervention")
        self.assertIn("locked_by", result.get("detail", ""))
        self.assertEqual(before, p.read_bytes())
        self.assertFalse((self.gov / gs.LEDGER_FILE_NAME).exists())

    def _seed_stale_b(self):
        self._make_paths("docs/b.md")
        p = self.gov / gs.LOCKS_FILE_NAME
        locks = json.loads(p.read_bytes())
        locks["file_locks"]["docs/b.md"] = {
            "locked_by": "FIX-200", "locked_at": "2020-01-01T00:00:00",
            "ttl_seconds": 60, "ttl_reason": "stale"}
        p.write_text(json.dumps(locks, indent=4), encoding="utf-8")
        return p

    def test_takeover_disclosure_after_crash_before_write(self):
        """G7R / review G7-F2 branch 1: crash before the lock file is written
        — the retry re-runs the mutator and the first success receipt carries
        the full takeover disclosure."""
        p = self._seed_stale_b()
        args = dict(task_id="FIX-100", add_file="docs/b.md", reason="r",
                    governance_dir=self.gov, repo_root=self.tmp,
                    operation_id=gs.new_operation_id())
        with mock.patch.object(gs, "_apply_locks",
                               side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                gs.locks_amend(**args)
        self.assertEqual(json.loads(p.read_bytes())["file_locks"]["docs/b.md"]
                         ["locked_by"], "FIX-200")
        result = gs.locks_amend(**args)
        self.assertFalse(result.get("error"), result)
        self.assertEqual(result["replay_source"], "apply")
        warnings = result.get("warnings") or []
        self.assertEqual(len(warnings), 1, result)
        self.assertIn("FIX-200", warnings[0])
        self.assertIn("no active_tasks entry", warnings[0])
        self.assertEqual(json.loads(p.read_bytes())["file_locks"]["docs/b.md"]
                         ["locked_by"], "FIX-100")

    def test_takeover_disclosure_after_crash_between_write_and_ledger(self):
        """G7R / review G7-F2 branch 2: the lock file was written and the
        ledger entry is still pending — the retry completes the pending
        operation WITHOUT re-running the mutator, yet its first success
        receipt must carry the full disclosure recorded with the operation.
        The lock file is not rewritten."""
        p = self._seed_stale_b()
        args = dict(task_id="FIX-100", add_file="docs/b.md", reason="r",
                    governance_dir=self.gov, repo_root=self.tmp,
                    operation_id=gs.new_operation_id())
        with mock.patch.object(gs, "_complete_pending",
                               side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                gs.locks_amend(**args)
        written = p.read_bytes()
        self.assertEqual(json.loads(written)["file_locks"]["docs/b.md"]
                         ["locked_by"], "FIX-100")
        result = gs.locks_amend(**args)
        self.assertFalse(result.get("error"), result)
        self.assertEqual(result["replay_source"], "resume")
        self.assertTrue(result["replayed"])
        self.assertEqual(p.read_bytes(), written)
        warnings = result.get("warnings") or []
        self.assertEqual(len(warnings), 1, result)
        self.assertIn("reclaimed_expired_lock:", warnings[0])
        self.assertIn("FIX-200", warnings[0])
        self.assertIn("taken over by FIX-100", warnings[0])

    def test_takeover_disclosure_normal_success_and_history_replay(self):
        """G7R / review G7-F2 branch 3: a normal success discloses once; a
        later replay of the completed operation is a historical no-op and
        does NOT repeat the takeover warning."""
        p = self._seed_stale_b()
        args = dict(task_id="FIX-100", add_file="docs/b.md", reason="r",
                    governance_dir=self.gov, repo_root=self.tmp,
                    operation_id=gs.new_operation_id())
        first = gs.locks_amend(**args)
        self.assertFalse(first.get("error"), first)
        self.assertEqual(first["replay_source"], "apply")
        self.assertEqual(len(first.get("warnings") or []), 1, first)
        written = p.read_bytes()
        replay = gs.locks_amend(**args)
        self.assertEqual(replay["replay_source"], "ledger")
        self.assertTrue(replay["replayed"])
        self.assertNotIn("warnings", replay)
        self.assertEqual(p.read_bytes(), written)

    def test_plain_amend_success_has_no_warnings(self):
        """G7R / review G7-F2: an operation without a takeover produces no
        warning at all."""
        self._make_paths("docs/b.md")
        result = self.call_amend(add_file="docs/b.md")
        self.assertFalse(result.get("error"), result)
        self.assertNotIn("warnings", result)

    def _old_gov(self, name, *, with_holder):
        root = self.tmp / name
        gov = _make_governance_dir(root)
        (root / "docs").mkdir(parents=True, exist_ok=True)
        (root / "docs" / "b.md").touch()
        p = gov / gs.LOCKS_FILE_NAME
        locks = json.loads(p.read_bytes())
        if with_holder:
            locks["active_tasks"]["FIX-200"] = {
                "spawned_at": "2020-01-01T00:00:00",
                "coordinator_session": "s", "target_files": ["docs/b.md"]}
        locks["file_locks"]["docs/b.md"] = {
            "locked_by": "FIX-200", "locked_at": "2020-01-01T00:00:00",
            "ttl_seconds": 60, "ttl_reason": "stale"}
        p.write_text(json.dumps(locks, indent=4), encoding="utf-8")
        return root, gov, p

    def _old_amend_args(self, root, gov, op):
        return dict(task_id="FIX-100", add_file="docs/b.md", reason="r",
                    governance_dir=gov, repo_root=root, operation_id=op)

    def _strip_takeover_field(self, gov, op):
        """Simulate a pre-G7R registration: the pending entry carries no
        ``reclaimed_expired`` field (the old code never wrote one)."""
        ledger_path = gov / gs.LEDGER_FILE_NAME
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        ledger["operations"][op].pop("reclaimed_expired", None)
        ledger_path.write_text(
            json.dumps(ledger, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")

    def test_old_pending_target_resume_discloses_holder_states(self):
        """G7R2 / review G7R-F1: a pre-G7R pending operation that already
        matches its target snapshot (lock file written, ledger still pending,
        no takeover record on the entry) must still disclose once on its
        first success receipt — recovered from the registered baseline/target
        snapshots; the historical facts and the holder's CURRENT state are
        stated separately.  Both holder states are covered."""
        for with_holder in (True, False):
            with self.subTest(holder_entry=with_holder):
                name = "old-pending-holder" if with_holder else "old-pending-noholder"
                root, gov, p = self._old_gov(name, with_holder=with_holder)
                op = gs.new_operation_id()
                args = self._old_amend_args(root, gov, op)
                with mock.patch.object(gs, "_complete_pending",
                                       side_effect=RuntimeError("interrupted")):
                    with self.assertRaisesRegex(RuntimeError, "interrupted"):
                        gs.locks_amend(**args)
                written = p.read_bytes()
                self.assertEqual(json.loads(written)["file_locks"]["docs/b.md"]
                                 ["locked_by"], "FIX-100")
                self._strip_takeover_field(gov, op)
                result = gs.locks_amend(**args)
                self.assertFalse(result.get("error"), result)
                self.assertEqual(result["replay_source"], "resume")
                self.assertEqual(p.read_bytes(), written)  # not rewritten
                warnings = result.get("warnings") or []
                self.assertEqual(len(warnings), 1, result)
                self.assertTrue(warnings[0].startswith("reclaimed_expired_lock:"))
                self.assertIn("FIX-200", warnings[0])
                self.assertIn("is now held by FIX-100", warnings[0])
                self.assertIn("recovered from the operation snapshots",
                              warnings[0])
                if with_holder:
                    self.assertIn("currently has an active_tasks entry",
                                  warnings[0])
                else:
                    self.assertIn("currently has no active_tasks entry",
                                  warnings[0])

    def test_old_baseline_resume_then_second_crash_still_discloses(self):
        """G7R2 / review G7R-F1: a pre-G7R pending operation recovers from
        its baseline snapshot (mutator re-runs, in-memory records only) and
        crashes AGAIN after the lock file is written — the second retry must
        still disclose (the ledger entry is still the old field-less one)."""
        root, gov, p = self._old_gov("old-two-crashes", with_holder=True)
        op = gs.new_operation_id()
        args = self._old_amend_args(root, gov, op)
        with mock.patch.object(gs, "_apply_locks",
                               side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                gs.locks_amend(**args)
        self._strip_takeover_field(gov, op)
        with mock.patch.object(gs, "_complete_pending",
                               side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                gs.locks_amend(**args)
        written = p.read_bytes()
        self.assertEqual(json.loads(written)["file_locks"]["docs/b.md"]
                         ["locked_by"], "FIX-100")
        result = gs.locks_amend(**args)
        self.assertFalse(result.get("error"), result)
        self.assertEqual(result["replay_source"], "resume")
        self.assertEqual(p.read_bytes(), written)
        warnings = result.get("warnings") or []
        self.assertEqual(len(warnings), 1, result)
        self.assertIn("FIX-200", warnings[0])
        self.assertIn("is now held by FIX-100", warnings[0])

    def test_malformed_reclaimed_ledger_field_refuses_fail_closed(self):
        """G7R2 / review G7R-N2: the optional ``reclaimed_expired`` ledger
        field gets a LOCAL shape check — a damaged non-empty value is refused
        on the existing fail-closed envelope (manual_intervention), never a
        TypeError and never silently read as "no takeover"."""
        cases = {
            "int_records": 5,
            "list_file": [{"file": ["docs/b.md"], "locked_by": "FIX-200",
                           "locked_at": "2020-01-01T00:00:00",
                           "ttl_seconds": 60,
                           "holder_has_active_entry": False}],
            "non_dict_record": ["docs/b.md"],
        }
        for name, bad in cases.items():
            with self.subTest(case=name):
                root, gov, p = self._old_gov("bad-" + name, with_holder=False)
                op = gs.new_operation_id()
                args = self._old_amend_args(root, gov, op)
                with mock.patch.object(gs, "_complete_pending",
                                       side_effect=RuntimeError("interrupted")):
                    with self.assertRaisesRegex(RuntimeError, "interrupted"):
                        gs.locks_amend(**args)
                written = p.read_bytes()
                ledger_path = gov / gs.LEDGER_FILE_NAME
                ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
                ledger["operations"][op]["reclaimed_expired"] = bad
                ledger_path.write_text(
                    json.dumps(ledger, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
                ledger_bytes = ledger_path.read_bytes()
                result = gs.locks_amend(**args)
                self.assertTrue(result.get("error"), result)
                self.assertEqual(result.get("code"), "manual_intervention")
                self.assertIn("reclaimed_expired", result.get("detail", ""))
                self.assertEqual(ledger_path.read_bytes(), ledger_bytes)
                self.assertEqual(p.read_bytes(), written)
                self.assertNotIn("warnings", result)

    def test_malformed_reclaimed_ledger_field_refuses_before_baseline_rewrite(self):
        """G7R3 / review G7R2-F1: the shape check of the optional
        ``reclaimed_expired`` field runs BEFORE the baseline-restore branch
        re-runs the mutator and ``_apply_locks`` writes the locks file — a
        damaged record refuses with the same ``manual_intervention`` envelope,
        the ledger stays pending and byte-identical, the locks file is
        untouched (FIX-200 keeps the lock) and no warning is produced."""
        cases = {
            "int_records": 5,
            "list_file": [{"file": ["docs/b.md"], "locked_by": "FIX-200",
                           "locked_at": "2020-01-01T00:00:00",
                           "ttl_seconds": 60,
                           "holder_has_active_entry": False}],
            "non_dict_record": ["docs/b.md"],
        }
        for name, bad in cases.items():
            with self.subTest(case=name):
                root, gov, p = self._old_gov("baseline-bad-" + name,
                                             with_holder=False)
                op = gs.new_operation_id()
                args = self._old_amend_args(root, gov, op)
                # First call crashes at the entry of the write step: the
                # operation is registered pending and the locks file is
                # still held by FIX-200.
                with mock.patch.object(gs, "_apply_locks",
                                       side_effect=RuntimeError("interrupted")):
                    with self.assertRaisesRegex(RuntimeError, "interrupted"):
                        gs.locks_amend(**args)
                lock_before = p.read_bytes()
                self.assertEqual(json.loads(lock_before)["file_locks"]
                                 ["docs/b.md"]["locked_by"], "FIX-200")
                ledger_path = gov / gs.LEDGER_FILE_NAME
                ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
                ledger["operations"][op]["reclaimed_expired"] = bad
                ledger_path.write_text(
                    json.dumps(ledger, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
                ledger_before = ledger_path.read_bytes()
                with mock.patch.object(
                        gs, "_apply_locks",
                        side_effect=AssertionError(
                            "atomic write step reached")) as write:
                    result = gs.locks_amend(**args)
                self.assertFalse(write.called, "lock write step was reached")
                self.assertTrue(result.get("error"), result)
                self.assertEqual(result.get("code"), "manual_intervention")
                self.assertIn("reclaimed_expired", result.get("detail", ""))
                self.assertEqual(ledger_path.read_bytes(), ledger_before)
                self.assertEqual(
                    json.loads(ledger_path.read_text(encoding="utf-8"))
                    ["operations"][op]["status"], "pending")
                self.assertEqual(p.read_bytes(), lock_before)
                self.assertNotIn("warnings", result)

    def test_lock_family_public_names_and_legacy_aliases(self):
        """FIX-709 G7: the lock scaffold and the atomic writer are exported
        under public names; the underscore names stay aliases so no existing
        importer breaks."""
        self.assertIs(gs.TargetLock, gs._TargetLock)
        self.assertIs(gs.atomic_write_bytes, gs._atomic_write_bytes)
        self.assertTrue(callable(gs.lock_entry_expired))
        for name in ("TargetLock", "atomic_write_bytes", "lock_entry_expired"):
            self.assertIn(name, gs.__all__)
        # Both spellings take the same lock path (usable, not just present).
        target = self.gov / "agent-locks.json"
        self.assertEqual(gs.TargetLock.path_for(target),
                         gs._TargetLock.path_for(target))
        with gs.TargetLock(target, 1.0):
            self.assertTrue(gs.TargetLock.path_for(target).exists())
        self.assertFalse(gs.TargetLock.path_for(target).exists())

    def test_nothing_to_amend_refused(self):
        payload = self.call_amend(operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")

    def test_replay_add_file_not_duplicated(self):
        real = self.tmp / "docs" / "b.md"
        real.parent.mkdir(exist_ok=True)
        real.write_text("x", encoding="utf-8")
        op = gs.new_operation_id()
        self.call_amend(add_file="docs/b.md", operation_id=op)
        second = self.call_amend(add_file="docs/b.md", operation_id=op)
        self.assertTrue(second.get("replayed"))
        data = json.loads(
            (self.gov / "agent-locks.json").read_text(encoding="utf-8"))
        self.assertEqual(
            data["active_tasks"]["FIX-100"]["target_files"].count(
                "docs/b.md"), 1)

    def test_ttl_only_amend(self):
        result = self.call_amend(ttl_seconds=60,
                                 operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        data = json.loads(
            (self.gov / "agent-locks.json").read_text(encoding="utf-8"))
        self.assertEqual(data["file_locks"]["docs/a.md"]["ttl_seconds"], 60)


class LocksReleaseTests(StoreTestCase):
    """FIX-370 — the release leg of the locks family (B-10 先登记后删除).

    Task contract three faces: happy release (active entry + ALL owned
    file locks gone, ops-ledger row carrying the released file list),
    fail-closed zero-write refusal on a lockless task, and idempotent
    replay (same operation_id → success no-op, locks file untouched).
    """

    def seed_release_fixture(self):
        """FIX-100 holds two file locks + the active entry; FIX-200 holds
        its own entry + one file lock (must stay untouched)."""
        locks = {
            "active_tasks": {
                "FIX-100": {
                    "spawned_at": "2026-09-19T10:00:00",
                    "coordinator_session": "session-x",
                    "target_files": ["docs/a.md"],
                    "files": ["docs/a.md", "docs/b.md"],
                },
                "FIX-200": {
                    "spawned_at": "2026-09-19T11:00:00",
                    "coordinator_session": "session-y",
                    "target_files": ["docs/c.md"],
                    "files": ["docs/c.md"],
                },
            },
            "file_locks": {
                "docs/a.md": {
                    "locked_by": "FIX-100",
                    "locked_at": "2026-09-19T10:00:00",
                    "ttl_seconds": 3600,
                    "ttl_reason": "seed",
                },
                "docs/b.md": {
                    "locked_by": "FIX-100",
                    "locked_at": "2026-09-19T10:05:00",
                    "ttl_seconds": 7200,
                    "ttl_reason": "amend: added",
                },
                "docs/c.md": {
                    "locked_by": "FIX-200",
                    "locked_at": "2026-09-19T11:00:00",
                    "ttl_seconds": 3600,
                    "ttl_reason": "seed",
                },
            },
        }
        gs._atomic_write_bytes(
            self.gov / "agent-locks.json",
            (json.dumps(locks, ensure_ascii=False, indent=4) + "\n")
            .encode("utf-8"))
        return locks

    def call_release(self, **overrides):
        params = dict(task_id="FIX-100", governance_dir=self.gov,
                      operation_id=None)
        params.update(overrides)
        return gs.locks_release(**params)

    def test_release_receipt_survives_an_interrupted_ledger_replace(self):
        ledger = self.gov / gs.LEDGER_FILE_NAME
        locks = self.gov / gs.LOCKS_FILE_NAME
        expected = ["docs/a.md", "docs/b.md"]
        for after_replace in (False, True):
            with self.subTest(after_replace=after_replace):
                seeded = self.seed_release_fixture()
                op = gs.new_operation_id()
                replace = os.replace

                def interrupt_receipt(src, dst):
                    if Path(dst) == ledger:
                        row = json.loads(Path(src).read_bytes())["operations"][op]
                        if row["status"] == "ok" and row.get("released_files") == expected:
                            if after_replace:
                                replace(src, dst)
                            raise OSError("interrupted release receipt")
                    return replace(src, dst)

                with mock.patch.object(os, "replace", side_effect=interrupt_receipt):
                    with self.assertRaises(OSError):
                        self.call_release(operation_id=op)

                released_world = locks.read_bytes()
                world = json.loads(released_world)
                self.assertEqual(world["file_locks"], {"docs/c.md": seeded["file_locks"]["docs/c.md"]})
                self.assertEqual(world["active_tasks"], {"FIX-200": seeded["active_tasks"]["FIX-200"]})
                row = json.loads(ledger.read_bytes())["operations"][op]
                if after_replace:
                    self.assertEqual(row["status"], "ok")
                    self.assertEqual(row["released_files"], expected)
                else:
                    self.assertEqual(row["status"], "pending")
                    self.assertEqual(sorted(row["pending_effects"]["file_locks"]), expected)

                command = [sys.executable, "-I", "-B", str(_INFRA_DIR / "verify_workflow.py"),
                           "--project-root", str(self.tmp), "locks-release",
                           "--task", "FIX-100", "--operation-id", op]
                for source in ("ledger" if after_replace else "resume", "ledger"):
                    before_retry = ledger.read_bytes()
                    proc = subprocess.run(command, cwd=self.tmp, capture_output=True, check=True)
                    receipt = json.loads(proc.stdout)
                    self.assertEqual(receipt["replay_source"], source)
                    self.assertEqual(receipt["released_files"], expected)
                    self.assertEqual(receipt["released_count"], 2)
                    self.assertEqual(locks.read_bytes(), released_world)
                    if source == "ledger":
                        self.assertEqual(ledger.read_bytes(), before_retry)
                self.assertEqual(json.loads(ledger.read_bytes())["operations"][op]["released_files"], expected)

    def test_active_only_release_records_an_empty_file_list(self):
        seeded = self.seed_release_fixture()
        seeded["file_locks"] = {"docs/c.md": seeded["file_locks"]["docs/c.md"]}
        seeded["active_tasks"]["FIX-100"].update(files=[], target_files=[])
        locks = self.gov / gs.LOCKS_FILE_NAME
        locks.write_text(json.dumps(seeded), encoding="utf-8")
        op = gs.new_operation_id()
        receipt = self.call_release(operation_id=op)
        self.assertEqual((receipt["released_files"], receipt["released_count"]), ([], 0))
        ledger = self.gov / gs.LEDGER_FILE_NAME
        original = ledger.read_bytes()
        self.assertEqual(json.loads(original)["operations"][op]["released_files"], [])
        world = json.loads(locks.read_bytes())
        self.assertEqual(world["file_locks"], seeded["file_locks"])
        self.assertEqual(world["active_tasks"], {"FIX-200": seeded["active_tasks"]["FIX-200"]})
        replay = self.call_release(operation_id=op)
        self.assertEqual((replay["replay_source"], replay["released_files"], replay["released_count"]),
                         ("ledger", [], 0))
        self.assertEqual(ledger.read_bytes(), original)

    def test_fresh_apply_reports_replayed_false(self):
        self.seed_release_fixture()
        result = self.call_release()
        self.assertIs(result["replayed"], False)
        self.assertEqual(result["replay_source"], "apply")

    def test_success_output_echoes_released_files(self):
        for point, source in [(None, "apply"), ("_apply_locks", "apply"), ("_complete_pending", "resume")]:
            with self.subTest(point=point):
                self.seed_release_fixture()
                op = gs.new_operation_id()
                if point:
                    with mock.patch.object(gs, point, side_effect=RuntimeError("interrupted")):
                        with self.assertRaisesRegex(RuntimeError, "interrupted"):
                            self.call_release(operation_id=op)
                first = self.call_release(operation_id=op)
                replay = self.call_release(operation_id=op)
                self.assertEqual(first["replay_source"], source)
                self.assertEqual(replay["replay_source"], "ledger")
                for item in (first, replay):
                    self.assertEqual(item["released_files"], ["docs/a.md", "docs/b.md"])
                    self.assertEqual(item["released_count"], 2)

    def test_legacy_release_without_audit_list_replays_empty_list(self):
        self.seed_release_fixture()
        op = gs.new_operation_id()
        self.call_release(operation_id=op)
        gs._ledger_transaction(self.gov, lambda rows: rows["operations"][op].pop("released_files"))
        before = (self.gov / gs.LEDGER_FILE_NAME).read_bytes()
        replay = self.call_release(operation_id=op)
        self.assertIs(replay["replayed"], True)
        self.assertEqual(replay["released_files"], [])
        self.assertEqual(replay["released_count"], 0)
        self.assertEqual((self.gov / gs.LEDGER_FILE_NAME).read_bytes(), before)

    def test_release_removes_active_entry_and_all_owned_file_locks(self):
        self.seed_release_fixture()
        result = self.call_release(operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        self.assertEqual(result["code"], "ok")
        data = json.loads(
            (self.gov / "agent-locks.json").read_text(encoding="utf-8"))
        self.assertNotIn("FIX-100", data["active_tasks"])
        self.assertNotIn("docs/a.md", data["file_locks"])
        self.assertNotIn("docs/b.md", data["file_locks"])
        # collateral damage zero: the other task's rows stay untouched
        self.assertIn("FIX-200", data["active_tasks"])
        self.assertEqual(data["file_locks"]["docs/c.md"]["locked_by"],
                         "FIX-200")
        self.assertEqual(gs._validate_locks_schema(data), [])
        # B-10 留痕: the ok row carries operation_id + the released file
        # list; the family convention (effects dropped at completion, see
        # _complete_pending) stays pinned, so the FIX-370 retention field
        # is the surviving audit record
        ledger = json.loads(
            (self.gov / gs.LEDGER_FILE_NAME).read_text(encoding="utf-8"))
        entry = ledger["operations"][result["operation_id"]]
        self.assertEqual(entry["status"], "ok")
        self.assertEqual(entry["command"], "locks-release")
        self.assertEqual(entry["task_id"], "FIX-100")
        self.assertIsNone(entry["baseline_effects"])
        self.assertEqual(entry["released_files"],
                         ["docs/a.md", "docs/b.md"])

    def test_lockless_task_refused_zero_writes(self):
        self.seed_release_fixture()
        before = (self.gov / "agent-locks.json").read_bytes()
        payload = self.call_release(task_id="FIX-999",
                                    operation_id=gs.new_operation_id())
        self.assertRefused(payload, "cross_record_violation")
        self.assertIn("nothing to release", payload["detail"])
        self.assertEqual((self.gov / "agent-locks.json").read_bytes(),
                         before)
        self.assertFalse((self.gov / gs.LEDGER_FILE_NAME).exists())

    def test_file_locks_only_task_released_without_active_entry(self):
        locks = self.seed_release_fixture()
        del locks["active_tasks"]["FIX-200"]
        gs._atomic_write_bytes(
            self.gov / "agent-locks.json",
            (json.dumps(locks, ensure_ascii=False, indent=4) + "\n")
            .encode("utf-8"))
        result = self.call_release(task_id="FIX-200",
                                   operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        data = json.loads(
            (self.gov / "agent-locks.json").read_text(encoding="utf-8"))
        self.assertNotIn("FIX-200", data["active_tasks"])
        self.assertNotIn("docs/c.md", data["file_locks"])
        self.assertIn("docs/a.md", data["file_locks"])  # FIX-100 untouched

    def test_replay_is_success_noop_locks_file_unchanged(self):
        self.seed_release_fixture()
        op = gs.new_operation_id()
        first = self.call_release(operation_id=op)
        self.assertFalse(first.get("error"), first)
        after_first = (self.gov / "agent-locks.json").read_bytes()
        second = self.call_release(operation_id=op)
        self.assertTrue(second.get("replayed"), second)
        self.assertEqual(second["code"], "ok")
        self.assertEqual((self.gov / "agent-locks.json").read_bytes(),
                         after_first)

    def test_resume_leg_completing_release_stamps_released_files(self):
        """FIX-375 边缘③ (REVIEW-FIX-370 F-1): crash AFTER the locks write
        but BEFORE the ledger completion → the re-run resumes from the
        recorded target (replay_source == "resume", no re-apply) and the ok
        row MUST carry ``released_files`` — the same audit semantics the
        apply leg already has.  RED today: the resume leg completes without
        running ``effects_of``, so ``owned_files`` stays empty by
        construction and the apply-leg stamp condition never fires."""
        self.seed_release_fixture()
        op = gs.new_operation_id()
        fingerprint = gs._fingerprint(
            {"command": "locks-release", "task": "FIX-100"})
        # 登记先行: the pending entry carries BOTH effect states exactly as
        # the release pipeline records them — target = released world (empty
        # per-file snapshot = not locked, None = active entry gone)
        target_state = {"file_locks": {"docs/a.md": {}, "docs/b.md": {}},
                        "active_tasks": {"FIX-100": None}}
        baseline_effects = {
            "file_locks": {
                "docs/a.md": {"locked_by": "FIX-100",
                              "locked_at": "2026-09-19T10:00:00",
                              "ttl_seconds": 3600, "ttl_reason": "seed"},
                "docs/b.md": {"locked_by": "FIX-100",
                              "locked_at": "2026-09-19T10:05:00",
                              "ttl_seconds": 7200,
                              "ttl_reason": "amend: added"}},
            "active_tasks": {"FIX-100": {"target_files": ["docs/a.md"],
                                         "files": ["docs/a.md",
                                                   "docs/b.md"]}}}
        entry = gs._ledger_entry(
            op, "locks-release", "FIX-100", fingerprint, status="pending",
            revision=None, now=datetime(2026, 9, 19, 10, 0, 0),
            pending_effects=target_state, baseline_effects=baseline_effects)

        def seed(ledger):
            ledger["operations"][op] = entry

        gs._ledger_transaction(self.gov, seed)
        # the world is ALREADY released: the crash lost only the ledger
        # completion, FIX-100's active entry and both file locks are gone
        locks = json.loads(
            (self.gov / "agent-locks.json").read_text(encoding="utf-8"))
        del locks["active_tasks"]["FIX-100"]
        del locks["file_locks"]["docs/a.md"]
        del locks["file_locks"]["docs/b.md"]
        gs._atomic_write_bytes(
            self.gov / "agent-locks.json",
            (json.dumps(locks, ensure_ascii=False, indent=4) + "\n")
            .encode("utf-8"))
        result = self.call_release(operation_id=op)
        self.assertFalse(result.get("error"), result)
        self.assertEqual(result.get("replay_source"), "resume")
        ledger = json.loads(
            (self.gov / gs.LEDGER_FILE_NAME).read_text(encoding="utf-8"))
        entry = ledger["operations"][op]
        self.assertEqual(entry["status"], "ok")
        self.assertEqual(entry["released_files"],
                         ["docs/a.md", "docs/b.md"])

    def test_reapply_leg_completing_release_stamps_released_files(self):
        """FIX-375 F-1 (review R0, 探针⑤): crash AFTER the ledger
        registration but BEFORE the locks write → the re-run finds world ==
        recorded baseline, re-applies the mutator and completes with
        replay_source == "apply".  This recovery leg never runs
        ``effects_of`` either (owned_files stays empty by construction),
        so the fresh-apply stamp branch short-circuits — the leg MUST take
        its audit list from the same pre-read capture.  RED before F-1:
        the ok row carried no released_files."""
        self.seed_release_fixture()
        op = gs.new_operation_id()
        fingerprint = gs._fingerprint(
            {"command": "locks-release", "task": "FIX-100"})
        # 登记先行: target = the released world the crashed apply never
        # reached; baseline = the fixture world exactly as _state_matches
        # reads it (the seeded fixture IS the baseline — nothing to mutate)
        target_state = {"file_locks": {"docs/a.md": {}, "docs/b.md": {}},
                        "active_tasks": {"FIX-100": None}}
        baseline_effects = {
            "file_locks": {
                "docs/a.md": {"locked_by": "FIX-100",
                              "locked_at": "2026-09-19T10:00:00",
                              "ttl_seconds": 3600, "ttl_reason": "seed"},
                "docs/b.md": {"locked_by": "FIX-100",
                              "locked_at": "2026-09-19T10:05:00",
                              "ttl_seconds": 7200,
                              "ttl_reason": "amend: added"}},
            "active_tasks": {"FIX-100": {"target_files": ["docs/a.md"],
                                         "files": ["docs/a.md",
                                                   "docs/b.md"]}}}
        entry = gs._ledger_entry(
            op, "locks-release", "FIX-100", fingerprint, status="pending",
            revision=None, now=datetime(2026, 9, 19, 10, 0, 0),
            pending_effects=target_state, baseline_effects=baseline_effects)

        def seed(ledger):
            ledger["operations"][op] = entry

        gs._ledger_transaction(self.gov, seed)
        result = self.call_release(operation_id=op)
        self.assertFalse(result.get("error"), result)
        self.assertEqual(result.get("replay_source"), "apply")
        data = json.loads(
            (self.gov / "agent-locks.json").read_text(encoding="utf-8"))
        self.assertNotIn("FIX-100", data["active_tasks"])
        self.assertNotIn("docs/a.md", data["file_locks"])
        self.assertNotIn("docs/b.md", data["file_locks"])
        self.assertIn("FIX-200", data["active_tasks"])  # collateral zero
        ledger = json.loads(
            (self.gov / gs.LEDGER_FILE_NAME).read_text(encoding="utf-8"))
        entry = ledger["operations"][op]
        self.assertEqual(entry["status"], "ok")
        self.assertEqual(entry["released_files"],
                         ["docs/a.md", "docs/b.md"])


class FIX665CorrectionWriteTests(StoreTestCase):
    """FIX-665 / DEC-558: ``evidence-append --corrects EVD-<n>``.

    The writer accepts a correction row only when the named target is a
    10-column hot row of the same task, selected by Check 17, and currently
    failing with a missing user-impact passage. Every refusal is zero-byte
    and leaves the operation ledger untouched — on the REAL write path, not
    only under --dry-run (F4). The row validator is one object per append
    (F19) and the active-task predicate matches the read side hot-set minus
    completed tasks (F6/F18).
    """

    TARGET_DESC = ("目标对齐：被更正行缺少用户影响段落，用于验证更正入口的"
                   "写入侧拒绝表。")
    OUTSIDE_DESC = ("目标对齐：该描述不承载任何用户影响内容但需要满足检查"
                    "十六的三十字符骨架门槛。")
    CORRECTION_DESC = DESCRIPTION
    ACTIVE_PLAN = "\n".join([
        "# 计划跟踪",
        "",
        "## 当前活跃事项",
        "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
        f"| **P1** | FIX-912 | active row | — | {_ACTIVE_VERSION} | path | 🔄 进行中 |",
        "",
    ])
    COMPLETED_PLAN = "\n".join([
        "# 计划跟踪",
        "",
        "## 当前活跃事项",
        "| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
        f"| **P1** | FIX-913 | finished row | — | {_ACTIVE_VERSION} | path | ✅ 已完成 |",
        "",
    ])

    HEADER = ("# 当前项目证据记录\n\n"
              "| 编号 | 关联Task | 类型 | 说明 | 事实依据 | 证据位置 "
              "| 负责人 | 日期 | 门 | 结论 |\n"
              "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n")

    def _row(self, evd_id="EVD-910", task="FIX-910", desc=None, *,
             evd_type="影响分析", location="docs/target.md",
             basis="事实依据：FIX-665 写入侧夹具。"):
        return (f"| {evd_id} | {task} | {evd_type} | {desc or self.TARGET_DESC} "
                f"| {basis} | {location} | Developer | 2026-12-01 | G11 "
                "| PASS |")

    def _seed(self, rows, *, plan=None):
        text = self.HEADER + "\n".join(rows) + "\n"
        _write_bytes(self.gov / "evidence-log.md", text)
        if plan is not None:
            _write_bytes(self.gov / "plan-tracker.md", plan)
        self._before_bytes = self.evidence_bytes()
        self._before_ledger = self._ledger_bytes()
        return self._before_bytes

    def _ledger_bytes(self):
        path = self.gov / gs.LEDGER_FILE_NAME
        return path.read_bytes() if path.exists() else None

    def _append(self, *, corrects=None, overrides=None, operation_id=None,
                **kwargs):
        payload = {"task_id": "FIX-910", "evd_type": "影响分析"}
        payload.update(overrides or {})
        return _call_evidence(self.gov, payload, corrects=corrects,
                              operation_id=operation_id or gs.new_operation_id(),
                              **kwargs)

    def _assert_zero_byte_refusal(self, result, code, *fragments):
        self.assertRefused(result, code)
        for fragment in fragments:
            self.assertIn(fragment, result["detail"])
        self.assertEqual(self.evidence_bytes(), self._before_bytes)
        self.assertEqual(self._ledger_bytes(), self._before_ledger)

    def test_correction_append_writes_marker_and_keeps_target_bytes(self):
        self._seed([self._row()])
        result = self._append(corrects="EVD-910")
        self.assertFalse(result.get("error"), result)
        self.assertEqual(result["code"], "ok")
        self.assertTrue(self.evidence_bytes().startswith(self._before_bytes))
        new_row = self.evidence_rows()[-1]
        cells = gs._split_row(new_row)
        self.assertEqual(cells[0], "EVD-911")
        self.assertIn("；corrects=EVD-910）", cells[4])
        self.assertIn("schema v1", cells[4])
        self.assertIn(result["operation_id"], new_row)
        target_row = [row for row in self.evidence_rows()
                      if row.strip().startswith("| EVD-910 |")][0]
        self.assertIn(self.TARGET_DESC, target_row)

    def test_correction_duplicate_target_rows_refused_real_write(self):
        self._seed([self._row(), self._row()])
        result = self._append(corrects="EVD-910")
        self._assert_zero_byte_refusal(result, "cross_record_violation", "2 次")

    def test_correction_unknown_target_refused_zero_bytes_real_write(self):
        self._seed([self._row()])
        result = self._append(corrects="EVD-9999")
        self._assert_zero_byte_refusal(result, "cross_record_violation", "不存在")

    def test_correction_cross_task_refused_zero_bytes_real_write(self):
        self._seed([self._row(task="FIX-910")])
        result = self._append(corrects="EVD-910",
                              overrides={"task_id": "FIX-911"})
        self._assert_zero_byte_refusal(result, "cross_record_violation", "同任务")

    def test_correction_non_fail_target_refused_zero_bytes_real_write(self):
        self._seed([self._row(
            evd_id="EVD-920",
            desc=DESCRIPTION)])
        result = self._append(corrects="EVD-920")
        self._assert_zero_byte_refusal(result, "cross_record_violation",
                                       "FAIL", "PASS")
        self._seed([self._row(
            evd_id="EVD-921",
            desc=(self.OUTSIDE_DESC + " "
                  "用户影响：获得=手动, 感知=需要手动迁移, 体验变化=是, "
                  "迁移指南=不需要。"))])
        result = self._append(corrects="EVD-921")
        self._assert_zero_byte_refusal(result, "cross_record_violation",
                                       "BLOCKING")

    def test_correction_archived_target_refused_zero_bytes_real_write(self):
        arch = self.gov / "archive" / "evidence"
        arch.mkdir(parents=True, exist_ok=True)
        _write_bytes(arch / "evidence-old.md",
                     self._row(evd_id="EVD-930") + "\n")
        self._seed([])
        result = self._append(corrects="EVD-930")
        self._assert_zero_byte_refusal(result, "cross_record_violation", "已归档")

    def test_correction_target_not_selected_refused(self):
        self._seed([self._row(
            evd_id="EVD-940", evd_type="过程偏差披露", location="docs/x.md")])
        result = self._append(corrects="EVD-940")
        self._assert_zero_byte_refusal(result, "cross_record_violation", "无需更正")

    def test_correction_row_outside_selection_refused(self):
        self._seed([self._row()])
        result = self._append(corrects="EVD-910",
                              overrides={"evd_type": "治理记录",
                                         "artifacts": "docs/record.md"})
        self._assert_zero_byte_refusal(result, "schema_violation",
                                       "未被检查 17 选中", "--type 影响分析")

    def test_correction_row_read_side_failure_refused(self):
        self._seed([self._row()])
        result = self._append(corrects="EVD-910",
                              overrides={"description": self.OUTSIDE_DESC})
        self._assert_zero_byte_refusal(result, "schema_violation",
                                       "读侧判定", "FAIL")
        self._seed([self._row()])
        result = self._append(
            corrects="EVD-910",
            overrides={"description": (
                self.OUTSIDE_DESC + " 用户影响：获得=自动生效, 感知=可见, "
                "体验变化=是, 迁移指南=docs/missing-guide.md。")})
        self._assert_zero_byte_refusal(result, "schema_violation",
                                       "读侧判定", "BLOCKING")

    def test_correction_with_review_record_refused(self):
        self._seed([self._row()])
        result = self._append(corrects="EVD-910",
                              review_records=["REVIEW-FIX-910-R0"])
        self._assert_zero_byte_refusal(result, "schema_violation", "不可同用")

    def test_duplicate_corrects_refused(self):
        self._seed([self._row(), self._row(evd_id="EVD-911")])
        result = self._append(corrects=["EVD-910", "EVD-911"])
        self._assert_zero_byte_refusal(result, "schema_violation",
                                       "一次只接受一个")
        blank = self._append(corrects=[""])
        self._assert_zero_byte_refusal(blank, "schema_violation", "--corrects")

    def test_correction_fingerprint_binds_target(self):
        self._seed([self._row(), self._row(evd_id="EVD-911")])
        op_id = gs.new_operation_id()
        first = self._append(corrects="EVD-910", operation_id=op_id)
        self.assertFalse(first.get("error"), first)
        rows_after_first = len(self.evidence_rows())
        conflict = self._append(corrects="EVD-911", operation_id=op_id)
        self.assertRefused(conflict, "operation_id_conflict")
        self.assertEqual(len(self.evidence_rows()), rows_after_first)
        # A row WITHOUT --corrects keeps the pre-fix fingerprint shape:
        # same op id + same payload replays instead of conflicting.
        op_plain = gs.new_operation_id()
        plain = self._append(operation_id=op_plain,
                             overrides={"description": self.OUTSIDE_DESC + " "
                                        + "用户影响：获得=不需要, 感知=无需, "
                                          "体验变化=否, 迁移指南=不需要。"})
        self.assertFalse(plain.get("error"), plain)
        replay = self._append(operation_id=op_plain,
                              overrides={"description": self.OUTSIDE_DESC + " "
                                         + "用户影响：获得=不需要, 感知=无需, "
                                           "体验变化=否, 迁移指南=不需要。"})
        self.assertFalse(replay.get("error"), replay)

    def test_correction_dry_run_reports_row_without_writing(self):
        self._seed([self._row()])
        result = self._append(corrects="EVD-910", dry_run=True)
        self.assertFalse(result.get("error"), result)
        self.assertEqual(result["bytes_written"], 0)
        self.assertIn("；corrects=EVD-910）", result["row"])
        self.assertEqual(self.evidence_bytes(), self._before_bytes)
        self.assertIsNone(self._ledger_bytes())
        refused = self._append(corrects="EVD-9999", dry_run=True)
        self.assertEqual(refused.get("code"), "cross_record_violation")

    def test_dry_run_and_real_path_refusal_parity(self):
        self._seed([self._row()])
        dry = self._append(corrects="EVD-9999", dry_run=True)
        real = self._append(corrects="EVD-9999")
        self.assertEqual((dry.get("code"), dry.get("detail")),
                         (real.get("code"), real.get("detail")))

    def test_fieldless_impact_row_refused_with_guidance(self):
        self._seed([])
        result = self._append(
            overrides={"evd_type": "影响分析",
                       "description": self.OUTSIDE_DESC,
                       "artifacts": "docs/x.md"})
        self._assert_zero_byte_refusal(result, "schema_violation",
                                       "用户影响", "获得=", "感知=",
                                       "体验变化=", "迁移指南=", "--corrects")

    def test_active_product_row_without_passage_refused(self):
        self._seed([], plan=self.ACTIVE_PLAN)
        result = self._append(
            overrides={"task_id": "FIX-912", "evd_type": "产品代码",
                       "description": self.OUTSIDE_DESC,
                       "artifacts": "docs/x.md"})
        self._assert_zero_byte_refusal(result, "schema_violation", "--corrects")

    def test_non_active_product_row_without_passage_still_accepted(self):
        self._seed([])
        result = self._append(
            overrides={"task_id": "FIX-912", "evd_type": "产品代码",
                       "description": self.OUTSIDE_DESC,
                       "artifacts": "docs/x.md"})
        self.assertFalse(result.get("error"), result)

    def test_completed_task_product_row_without_passage_still_accepted(self):
        self._seed([], plan=self.COMPLETED_PLAN)
        result = self._append(
            overrides={"task_id": "FIX-913", "evd_type": "产品代码",
                       "description": self.OUTSIDE_DESC,
                       "artifacts": "docs/x.md"})
        self.assertFalse(result.get("error"), result)

    def test_completed_task_impact_row_without_passage_still_accepted(self):
        # The read side exempts a completed task's rows (historical_exempted);
        # the writer must not demand a passage the judge never reads.
        self._seed([], plan=self.COMPLETED_PLAN)
        result = self._append(
            overrides={"task_id": "FIX-913", "evd_type": "影响分析",
                       "description": self.OUTSIDE_DESC,
                       "artifacts": "docs/x.md"})
        self.assertFalse(result.get("error"), result)

    def test_correction_completed_target_refused(self):
        self._seed([self._row(evd_id="EVD-950", task="FIX-913")],
                   plan=self.COMPLETED_PLAN)
        result = self._append(corrects="EVD-950",
                              overrides={"task_id": "FIX-913"})
        self._assert_zero_byte_refusal(result, "cross_record_violation", "完成态")

    def test_fieldless_non_impact_row_still_accepted(self):
        self._seed([], plan=self.ACTIVE_PLAN)
        result = self._append(
            overrides={"task_id": "FIX-912", "evd_type": "治理记录",
                       "description": self.OUTSIDE_DESC,
                       "artifacts": "docs/x.md"})
        self.assertFalse(result.get("error"), result)


class ContractFaceTests(unittest.TestCase):
    def test_success_result_carries_revision_and_execution_only(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            gov = _make_governance_dir(Path(tmp))
            result = gs.evidence_append(
                task_id="FEAT-046", evd_type="产品代码",
                description=DESCRIPTION, basis=BASIS, artifacts="guard",
                governance_dir=gov, repo_root=Path(tmp),
                operation_id=gs.new_operation_id())
            self.assertFalse(result.get("error"))
            self.assertIsNotNone(result["new_revision"])
            self.assertEqual(result["execution"], "succeeded")
            self.assertIsNone(result["observed_revision"])

    def test_conflict_result_carries_observed_revision_only(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            gov = _make_governance_dir(Path(tmp))
            op = gs.new_operation_id()
            params = dict(
                task_id="FEAT-046", evd_type="产品代码",
                description=DESCRIPTION, basis=BASIS, artifacts="guard",
                governance_dir=gov, repo_root=Path(tmp), operation_id=op)
            gs.evidence_append(**params)
            conflict = gs.evidence_append(
                **{**params, "description": DESCRIPTION + "（改动）"})
            self.assertTrue(conflict["error"])
            self.assertIsNone(conflict["new_revision"])
            self.assertIsNotNone(conflict["observed_revision"])
            self.assertIsNone(conflict["execution"])

    def test_schema_window_refuses_unknown_versions(self):
        self.assertTrue(gs.SCHEMA_WINDOW.supports(1))
        self.assertFalse(gs.SCHEMA_WINDOW.supports(2))
        with self.assertRaises(Exception):
            gs.SCHEMA_WINDOW.require_supported("x", 2)

    def test_generated_operation_ids_match_frozen_form(self):
        import re
        for _ in range(3):
            self.assertRegex(gs.new_operation_id(), OPERATION_ID_PATTERN)

    def test_split_row_matches_engine_semantics(self):
        line = "| a | `b|c` | d |"
        self.assertEqual(gs._split_row(line), ["a", "`b|c`", "d"])

    def test_commands_registry_is_the_composition_root(self):
        self.assertEqual(
            set(gs.COMMANDS),
            {"locks-extend", "locks-amend", "locks-release",
             "evidence-append", "decision-append"})
        for name, handler in gs.COMMANDS.items():
            self.assertTrue(callable(handler))


class CliSubprocessTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp_ctx = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp_ctx.name)
        self.gov = _make_governance_dir(self.tmp)

    def tearDown(self):
        self._tmp_ctx.cleanup()

    def _run(self, *args):
        return subprocess.run(
            [sys.executable, str(_INFRA_DIR / "governance_store.py"),
             "--project-root", str(self.tmp), *args],
            capture_output=True, timeout=60)

    def test_missing_locks_target_does_not_create_any_project_paths(self):
        variants = (
            ("locks-release",),
            ("locks-extend", "--files", "src/x.py", "--extend-by", "60", "--reason", "test"),
            ("locks-amend", "--add-file", "src/new.py", "--expected-new", "--reason", "test"),
            ("locks-amend", "--ttl-seconds", "120", "--reason", "test"),
        )
        for i, args in enumerate(variants):
            for initialized in (False, True):
                with self.subTest(command=args, governance_dir=initialized):
                    root = self.tmp / f"missing-{i}-{initialized}"
                    root.mkdir()
                    if initialized:
                        (root / ".governance").mkdir()
                    before = set(root.rglob("*"))
                    result = subprocess.run(
                        [sys.executable, str(_INFRA_DIR / "verify_workflow.py"), "--project-root", str(root),
                         *args, "--task", "FIX-100"], cwd=self.tmp, capture_output=True, timeout=30)
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertFalse(result.stderr)
                    payload = json.loads(result.stdout)
                    self.assertEqual(payload["code"], "manual_intervention")
                    self.assertIn("cannot read", payload["detail"])
                    self.assertEqual(payload["details"], {"root": str(root), "root_source": "project_root"})
                    self.assertEqual(set(root.rglob("*")), before)

    def test_evidence_append_happy_path_exit0(self):
        proc = self._run(
            "evidence-append", "--task", "FEAT-046", "--type", "产品代码",
            "--description", DESCRIPTION, "--basis", BASIS,
            "--artifacts", "cli-guard",
            "--operation-id", gs.new_operation_id())
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(payload["code"], "ok")

    def test_refusal_exit2_with_closed_code(self):
        proc = self._run(
            "evidence-append", "--task", "bad-id", "--type", "x",
            "--description", DESCRIPTION, "--basis", BASIS,
            "--artifacts", "cli-guard")
        self.assertEqual(proc.returncode, 2)
        payload = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(payload["code"], "schema_violation")

    def test_decision_append_dry_run_exit0_no_write(self):
        target = self.gov / "decision-log.md"
        before = target.read_bytes()
        proc = self._run("decision-append", "--decider", "Coordinator",
                         "--content", "干跑样本", "--dry-run")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(target.read_bytes(), before)
        payload = json.loads(proc.stdout.decode("utf-8"))
        self.assertTrue(payload["dry_run"])

    def test_malformed_operation_id_structured_exit2_no_traceback(self):
        """FIX-375 边缘②: a malformed --operation-id must come back as the
        structured schema_violation refusal on stdout with a non-zero exit —
        never as a bare ContractViolation traceback on stderr.  RED today:
        the exception leaks through the Namespace executor (_run only
        catches StoreError) and the CLI dies with a traceback (exit 1)."""
        proc = self._run(
            "evidence-append", "--task", "FEAT-046", "--type", "产品代码",
            "--description", DESCRIPTION, "--basis", BASIS,
            "--artifacts", "cli-guard", "--operation-id", "not-an-op-id")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(payload["code"], "schema_violation")
        self.assertNotIn("Traceback", proc.stderr.decode("utf-8"))


class MalformedOperationIdTests(StoreTestCase):
    """FIX-375 边缘② — 畸形 --operation-id 的双面语义钉。

    ``require_operation_id`` (contracts face 1) raises ContractViolation;
    the writers' ``@_returns_payload`` only converts StoreError, so the
    exception used to leak to the CLI as a bare traceback.  The dispatch
    face (``cmd_*`` → ``_run``) now renders the closed-code refusal, while
    the LIBRARY face keeps raising — import semantics unchanged (the
    SystemExit/exception disclosure in the task line).
    """

    def call_cmd_evidence(self, operation_id):
        out = io.StringIO()
        with mock.patch.object(gs.sys, "stdout", out):
            code = gs.cmd_evidence_append(argparse.Namespace(
                task="FEAT-046", evd_type="产品代码",
                description=DESCRIPTION, basis=BASIS,
                artifacts="cli-guard", actor="governance-store",
                date=None, gate="G11", conclusion="✅ 完成", refs="",
                operation_id=operation_id, dry_run=False,
                expected_revision=None, timeout=10.0,
                project_root=str(self.tmp)))
        return code, out.getvalue()

    def test_cmd_face_renders_structured_schema_violation(self):
        code, rendered = self.call_cmd_evidence("not-an-op-id")
        self.assertEqual(code, 2)
        payload = json.loads(rendered)
        self.assertTrue(payload["error"])
        self.assertEqual(payload["code"], "schema_violation")
        self.assertEqual(payload["disposition"],
                         ERROR_CODE_DISPOSITIONS["schema_violation"])
        self.assertIn("not-an-op-id", payload["detail"])

    def test_library_face_keeps_contract_exception(self):
        # guard (not a red test): the library face NEVER converts — direct
        # import callers keep the ContractViolation semantics unchanged.
        with self.assertRaises(ContractViolation):
            _call_evidence(self.gov, operation_id="not-an-op-id")


# ── FIX-387: engine host-root rebind surface snapshot/restore ────────────
# ``_apply_project_root_override`` (verify_workflow.py L234-276) rebinds
# 12 module globals and mutates REQUIRED_FILES in place whenever the
# engine is invoked in-process with an explicit --project-root, and the
# CLI never restores them — process-lifetime state for a CLI, a leak in
# a shared pytest process (FIX-377 investigation ③: the in-process pin
# below flipped 18 later-run suite nodes red via
# ``_host_plugin_roots_divergent()`` while isolated runs stayed green).
# Every test that reaches that face in-process must snapshot the full
# surface in setUp and restore it in tearDown.
_VW_REBIND_GLOBALS = (
    "HOST_PROJECT_ROOT", "GOVERNANCE_DIR", "EXECUTION_PACKET_PATH",
    "SAMPLE_PATH", "SESSION_SNAPSHOT_PATH", "EVIDENCE_PATH", "RISK_PATH",
    "ARCHIVE_INDEX_PATH", "ARCHIVE_TASKS_DIR", "ARCHIVE_EVIDENCE_DIR",
    "ARCHIVE_DECISIONS_DIR", "ARCHIVE_RISKS_DIR",
)
_VW_MISSING = object()


def _vw_rebind_surface_snapshot():
    """Capture the engine host-root rebind surface (globals + REQUIRED_FILES)."""
    surface = {name: getattr(vw, name, _VW_MISSING)
               for name in _VW_REBIND_GLOBALS}
    surface["REQUIRED_FILES"] = dict(vw.REQUIRED_FILES)
    return surface


def _vw_rebind_surface_restore(surface):
    """Restore a snapshot taken by ``_vw_rebind_surface_snapshot``.

    REQUIRED_FILES is rebuilt in place (clear + update) so objects that
    captured the dict by reference keep seeing the restored contents.
    """
    for name in _VW_REBIND_GLOBALS:
        value = surface[name]
        if value is _VW_MISSING:
            vw.__dict__.pop(name, None)
        else:
            setattr(vw, name, value)
    vw.REQUIRED_FILES.clear()
    vw.REQUIRED_FILES.update(surface["REQUIRED_FILES"])


def _vw_rebind_surface_drift(surface, baseline):
    """Diff two rebind-surface snapshots; ``{}`` means identical."""
    drifted = {}
    for name in _VW_REBIND_GLOBALS:
        base, current = baseline[name], surface[name]
        if base is _VW_MISSING or current is _VW_MISSING:
            if base is not current:
                drifted[name] = (base, current)
        elif base != current:
            drifted[name] = (base, current)
    if surface["REQUIRED_FILES"] != baseline["REQUIRED_FILES"]:
        drifted["REQUIRED_FILES"] = (baseline["REQUIRED_FILES"],
                                     surface["REQUIRED_FILES"])
    return drifted


# Import-time baseline: captured before any test runs, so the file-end
# canary pins "exactly as verify_workflow loaded them" regardless of the
# cwd pytest was invoked from — the cwd-independent equivalent of the
# dogfood identity HOST_PROJECT_ROOT == PLUGIN_ROOT.
_VW_HOST_BASELINE = _vw_rebind_surface_snapshot()


class EngineDispatchExitCodeTests(unittest.TestCase):
    """FIX-375 边缘① — engine dispatch face exit-code transparency.

    verify_workflow.py's ``commands[cmd](args)`` dropped the writer family's
    int return code (0 ok / 2 refusal / 3 retryable — the FEAT-055 batch
    handlers are the return-style exception among otherwise sys.exit-style
    engine handlers), so a refused writer command still exited 0 (假绿).
    The in-process pin holds ``main`` itself to the return-code contract;
    the subprocess pins hold the real process exit codes.  Red-state
    evidence (TRIAGE-FIX-375 机录 2026-09-20 probe): engine-face refusal
    exited 0 while the module's own CLI exited 2.

    FIX-387: the in-process face below is the only in-suite caller that
    reaches ``_apply_project_root_override`` with a VALID root, so setUp
    snapshots the full host-root rebind surface and tearDown restores it
    — the rebinding must not outlive this test (it used to flip 18
    later-run suite nodes red; the file-end
    ``HostRootRebindCanaryTests`` pins the surface against its
    import-time baseline).
    """

    def setUp(self):
        import tempfile
        self._tmp_ctx = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp_ctx.name)
        self.gov = _make_governance_dir(self.tmp)
        # FIX-387: the tests below run the engine in-process with a VALID
        # --project-root; snapshot the full rebind surface so the CLI's
        # process-lifetime rebinding (verify_workflow.py L234-276) cannot
        # outlive a test in this class.
        self._vw_surface = _vw_rebind_surface_snapshot()

    def tearDown(self):
        _vw_rebind_surface_restore(self._vw_surface)
        self._tmp_ctx.cleanup()

    def test_engine_main_returns_writer_refusal_code(self):
        # FIX-387: kept in-process on purpose — this pin holds main's
        # return-code contract, which the subprocess siblings cannot see;
        # the setUp/tearDown snapshot/restore around it keeps the
        # host-root rebinding from leaking into the shared pytest process.
        out = io.StringIO()
        with mock.patch.object(gs.sys, "stdout", out):
            rc = vw.main(["--project-root", str(self.tmp), "locks-extend",
                          "--task", "nope", "--files", "a.txt",
                          "--extend-by", "600", "--reason", "r"])
        self.assertEqual(rc, 2)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["code"], "schema_violation")

    def test_engine_subprocess_refusal_exit2(self):
        proc = subprocess.run(
            [sys.executable, str(_INFRA_DIR / "verify_workflow.py"),
             "--project-root", str(self.tmp), "locks-extend",
             "--task", "nope", "--files", "a.txt",
             "--extend-by", "600", "--reason", "r"],
            capture_output=True, timeout=120)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(payload["code"], "schema_violation")

    def test_engine_subprocess_success_exit0_unchanged(self):
        proc = subprocess.run(
            [sys.executable, str(_INFRA_DIR / "verify_workflow.py"),
             "--project-root", str(self.tmp), "locks-extend",
             "--task", "FIX-100", "--files", "docs/a.md",
             "--extend-by", "600", "--reason", "r"],
            capture_output=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(payload["code"], "ok")


class AcquireRefusalZeroWriteTests(StoreTestCase):
    """REL-115 WDR2 (P3 被拒零写): the pure-input refusals of dispatch-lock
    acquisition are decided BEFORE the ledger target lock is taken — a
    refused call leaves the governance directory byte-identical (no
    ``.governance-store-locks`` scaffold), while a valid acquisition still
    succeeds under that lock."""

    def _seed_target(self):
        (self.tmp / "docs").mkdir(exist_ok=True)
        (self.tmp / "docs" / "a.md").write_text("x\n", encoding="utf-8")
        self.assertFalse((self.gov / gs.LOCK_DIR_NAME).exists())
        return self.tmp

    def _snapshot(self):
        return {
            path.relative_to(self.tmp).as_posix():
                (path.read_bytes() if path.is_file() else None)
            for path in self.tmp.rglob("*")}

    def test_control_character_refusal_leaves_no_lock_directory(self):
        import change_triage as ct

        root = self._seed_target()
        locks_before = (self.gov / gs.LOCKS_FILE_NAME).read_bytes()
        before = self._snapshot()
        cases = {
            "role": dict(agent_role="text\u202e"),
            "session": dict(coordinator_session="text\u202e"),
            "description": dict(description="text\u202e"),
            "ttl_reason": dict(ttl_reason="text\u202e"),
            "file_spelling": dict(files=["docs/a.md\u0085"]),
        }
        for name, overrides in cases.items():
            with self.subTest(field=name):
                kwargs = dict(task_id="FIX-210", files=["docs/a.md"],
                              governance_dir=self.gov, repo_root=root)
                kwargs.update(overrides)
                payload = ct.acquire_dispatch_locks(**kwargs)
                self.assertTrue(payload.get("error"), payload)
                self.assertEqual(payload.get("code"), "control_character")
                self.assertEqual(payload.get("disposition"), "validation")
                self.assertEqual(self._snapshot(), before)
                self.assertFalse((self.gov / gs.LOCK_DIR_NAME).exists())
                self.assertEqual(
                    (self.gov / gs.LOCKS_FILE_NAME).read_bytes(),
                    locks_before)

    def test_valid_acquire_still_succeeds_and_uses_the_lock_directory(self):
        import change_triage as ct

        root = self._seed_target()
        payload = ct.acquire_dispatch_locks(
            task_id="FIX-210", files=["docs/new.md"],
            expected_new=["docs/new.md"], governance_dir=self.gov,
            repo_root=root)
        self.assertFalse(payload.get("error"), payload)
        self.assertTrue(payload["written"])
        self.assertTrue((self.gov / gs.LOCK_DIR_NAME).is_dir())
        data = json.loads(
            (self.gov / gs.LOCKS_FILE_NAME).read_text(encoding="utf-8"))
        self.assertEqual(data["file_locks"]["docs/new.md"]["locked_by"],
                         "FIX-210")

    def _fresh_acquire_case(self, name):
        root = self.tmp / name
        gov = _make_governance_dir(root)
        (root / "docs").mkdir(parents=True, exist_ok=True)
        (root / "docs" / "a.md").write_text("x\n", encoding="utf-8")
        self.assertFalse((gov / gs.LOCK_DIR_NAME).exists())
        return root, gov

    def test_one_shot_files_iterator_acquires_like_a_list(self):
        """WDR2R / review WDR2-F1 (reproduction 1): a one-shot iterator for
        ``files`` is consumed ONCE by the pre-lock snapshot and the in-lock
        validation reads that same snapshot — iterator and list inputs both
        succeed and leave the same lock ownership."""
        import change_triage as ct

        owners = {}
        for label, make_files in (("list", lambda: ["docs/a.md"]),
                                  ("iterator", lambda: iter(["docs/a.md"]))):
            with self.subTest(input=label):
                root, gov = self._fresh_acquire_case("iter-files-" + label)
                payload = ct.acquire_dispatch_locks(
                    task_id="FIX-210", files=make_files(),
                    governance_dir=gov, repo_root=root)
                self.assertFalse(payload.get("error"), payload)
                self.assertTrue(payload["written"], payload)
                data = json.loads(
                    (gov / gs.LOCKS_FILE_NAME).read_text(encoding="utf-8"))
                owners[label] = data["file_locks"]["docs/a.md"]["locked_by"]
                self.assertEqual(owners[label], "FIX-210")
        self.assertEqual(owners["list"], owners["iterator"])

    def test_one_shot_expected_new_iterator_keeps_the_declaration(self):
        """WDR2R / review WDR2-F1 (reproduction 2): a one-shot iterator for
        ``expected_new`` is not lost after the pre-lock validation — a not yet
        existing new file is still accepted and the written lock entry carries
        ``expected_new: true``."""
        import change_triage as ct

        root = self._seed_target()
        self.assertFalse((root / "docs" / "new.md").exists())
        payload = ct.acquire_dispatch_locks(
            task_id="FIX-210", files=["docs/new.md"],
            expected_new=iter(["docs/new.md"]), governance_dir=self.gov,
            repo_root=root)
        self.assertFalse(payload.get("error"), payload)
        self.assertEqual(payload.get("expected_new"), ["docs/new.md"])
        data = json.loads(
            (self.gov / gs.LOCKS_FILE_NAME).read_text(encoding="utf-8"))
        entry = data["file_locks"]["docs/new.md"]
        self.assertEqual(entry["locked_by"], "FIX-210")
        self.assertIs(entry.get("expected_new"), True)

    def test_one_shot_iterators_with_control_characters_refuse_zero_write(self):
        """WDR2R / review WDR2-F1 (reproduction 3): both file parameters as
        one-shot iterators carrying a forbidden control character are still
        refused BEFORE the target lock — governance dir snapshot unchanged,
        no lock directory."""
        import change_triage as ct

        root = self._seed_target()
        locks_before = (self.gov / gs.LOCKS_FILE_NAME).read_bytes()
        before = self._snapshot()
        payload = ct.acquire_dispatch_locks(
            task_id="FIX-210", files=iter(["docs/a.md\u0085"]),
            expected_new=iter(["docs/a.md\u0085"]),
            governance_dir=self.gov, repo_root=root)
        self.assertTrue(payload.get("error"), payload)
        self.assertEqual(payload.get("code"), "control_character")
        self.assertEqual(payload.get("disposition"), "validation")
        hits = payload.get("details", {}).get("occurrences") or []
        self.assertTrue(hits, payload)
        self.assertTrue(hits[0]["where"].startswith("--files"), hits)
        self.assertEqual(self._snapshot(), before)
        self.assertFalse((self.gov / gs.LOCK_DIR_NAME).exists())
        self.assertEqual((self.gov / gs.LOCKS_FILE_NAME).read_bytes(),
                         locks_before)


class StaleLockTakeoverTests(unittest.TestCase):
    """P3-2 negative controls (batch-2.0 FEAT-055): the stale-takeover face
    of ``_TargetLock._stale`` now has both red faces — a stale lockfile IS
    taken over, a fresh one never is.  The takeover semantics and the
    transient-exclusion boundary are disclosed in the ``_TargetLock``
    docstring; the 600s window itself stays unreachable by a healthy write.
    """

    def setUp(self):
        import tempfile
        self._tmp_ctx = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp_ctx.name)
        self.target = self.tmp / "target.md"
        _write_bytes(self.target, "content")

    def tearDown(self):
        self._tmp_ctx.cleanup()

    def _lock_path(self):
        lock = self.target.parent / gs.LOCK_DIR_NAME \
            / (self.target.name + ".lock")
        lock.parent.mkdir(parents=True, exist_ok=True)
        return lock

    def test_stale_lockfile_is_taken_over(self):
        lock = self._lock_path()
        lock.write_text("999999", encoding="ascii")
        old = time.time() - (gs._LOCK_STALE_SECONDS + 60)
        os.utime(lock, (old, old))
        with gs._TargetLock(self.target, timeout_seconds=1.0) as held:
            self.assertTrue(held._acquired)
            self.assertTrue(lock.exists())  # takeover re-created the file
            self.assertEqual(lock.read_text(encoding="ascii"),
                             str(os.getpid()))
        self.assertFalse(lock.exists())  # clean exit unlinks its own lock

    def test_fresh_lockfile_is_never_judged_stale(self):
        lock = self._lock_path()
        # FIX-718 / P11: a fresh lock protects its holder only while the
        # recorded PID is alive; use this live process's PID instead of a
        # fabricated dead one.
        lock.write_text(str(os.getpid()), encoding="ascii")
        holder = gs._TargetLock(self.target, timeout_seconds=0.2)
        self.assertFalse(holder._stale())
        self.assertTrue(lock.exists())  # a fresh rival's lock is untouched

    def test_a_stale_successor_cannot_revoke_an_active_holder(self):
        """The takeover only fires past _LOCK_STALE_SECONDS for a live
        holder: a lock that is seconds old blocks the acquirer
        (lock_contention), it is never silently revoked."""
        lock = self._lock_path()
        # FIX-718 / P11: the holder PID must exist for the 600s mtime rule
        # to apply (a dead PID is taken over immediately).
        lock.write_text(str(os.getpid()), encoding="ascii")
        recent = time.time() - 5  # well inside the 600s window
        os.utime(lock, (recent, recent))
        with self.assertRaises(gs.StoreError) as caught:
            with gs._TargetLock(self.target, timeout_seconds=0.1):
                pass
        self.assertEqual(caught.exception.payload["code"], "lock_contention")
        self.assertTrue(lock.exists())  # the recent lock survives


class RepoFileRootContainmentTests(StoreTestCase):
    """P3-4 read-side tightening (batch-2.0 FEAT-055): a repo_file reference
    must resolve INSIDE the repo root — absolute paths and ``..``-prefixed
    escapes report unresolvable (→ cross_record_violation), root-internal
    paths behave exactly as before.
    """

    def refs_result(self, refs):
        return _call_evidence(self.gov, overrides={"refs": refs},
                              operation_id=gs.new_operation_id())

    def test_dotdot_escape_refused(self):
        secret = self.tmp / "outside-secret.txt"
        _write_bytes(secret, "secret")
        payload = self.refs_result(["repo_file:../outside-secret.txt"])
        self.assertRefused(payload, "cross_record_violation")
        self.assertIn("escapes the repo root", payload["detail"])

    def test_absolute_path_refused(self):
        # a real file OUTSIDE the repo root, addressed by absolute path:
        # the governed repo lives at <tmp>/repo, the secret sits beside it.
        repo_root = self.tmp / "repo"
        outside = self.tmp / "outside-abs-secret.txt"
        _write_bytes(outside, "secret")
        result = _call_evidence(
            self.gov, overrides={"refs": ["repo_file:" + str(outside)]},
            repo_root=repo_root, operation_id=gs.new_operation_id())
        self.assertRefused(result, "cross_record_violation")
        self.assertIn("escapes the repo root", result["detail"])

    def test_root_internal_path_still_resolvable(self):
        real = self.tmp / "docs" / "a.md"
        real.parent.mkdir(exist_ok=True)
        _write_bytes(real, "x")
        state, detail = gs._validate_ref(
            gs._parse_refs(["repo_file:docs/a.md"])[0],
            self.tmp, self.gov)
        self.assertEqual(state, "resolvable")

    def test_missing_root_internal_path_reports_plain_unresolvable(self):
        real = self.tmp / "docs" / "a.md"
        real.parent.mkdir(exist_ok=True)
        _write_bytes(real, "x")
        state, detail = gs._validate_ref(
            gs._parse_refs(["repo_file:docs/gone.md"])[0],
            self.tmp, self.gov)
        self.assertEqual(state, "unresolvable")
        self.assertIn("path does not exist", detail)


class WriterCliHandlerTests(StoreTestCase):
    """The engine-dispatch faces added by FEAT-055 (``cmd_*`` Namespace
    handlers) get the same guard the self-contained CLI already has: one
    happy path, one structured refusal, and the project-root default —
    proving the engine Namespace flows straight into the executor (FEAT-047
    P2-1 caliber, no argv round-trip).
    """

    def test_cmd_locks_amend_string_namespace_writes_one_file(self):
        output = io.StringIO()
        with mock.patch.object(gs.sys, "stdout", output):
            code = gs.cmd_locks_amend(argparse.Namespace(
                task="FIX-100", add_file="docs/b.md", expected_new=True, ttl_seconds=None,
                extend_by=None, reason="r", operation_id="", timeout=10.0, project_root=str(self.tmp)))
        self.assertEqual(code, 0, output.getvalue())
        data = json.loads((self.gov / gs.LOCKS_FILE_NAME).read_bytes())
        self.assertEqual(set(data["file_locks"]), {"docs/a.md", "docs/b.md"})

    def test_help_texts_state_accepted_forms(self):
        import workflow_cli_operations as operations
        parser = argparse.ArgumentParser()
        subs = parser.add_subparsers()
        operations.register_ledger_writers(subs)
        operations.register_write_guard(subs)
        independent = gs.build_parser()
        for name, phrase in [("--add-file", "重复"), ("--ttl-seconds", "全部锁"), ("--extend-by", "全部锁")]:
            self.assertIn(phrase, subs.choices["locks-amend"]._option_string_actions[name].help)
        self.assertIn("同一个 --files", subs.choices["agent-locks-acquire"]._option_string_actions["--files"].help)
        from contextlib import redirect_stdout
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit):
            independent.parse_args(["locks-amend", "--help"])
        self.assertEqual(subs.choices["locks-amend"].format_help().split("options:", 1)[1],
                         output.getvalue().split("options:", 1)[1])

    def test_cmd_locks_extend_namespace_exit0(self):
        out = io.StringIO()
        with mock.patch.object(gs.sys, "stdout", out):
            code = gs.cmd_locks_extend(argparse.Namespace(
                task="FIX-100", files="docs/a.md", ttl_seconds=None,
                extend_by=600, reason="r", operation_id=gs.new_operation_id(),
                timeout=10.0, project_root=str(self.tmp)))
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["code"], "ok")

    def test_cmd_locks_release_namespace_exit0(self):
        out = io.StringIO()
        with mock.patch.object(gs.sys, "stdout", out):
            code = gs.cmd_locks_release(argparse.Namespace(
                task="FIX-100", operation_id=gs.new_operation_id(),
                timeout=10.0, project_root=str(self.tmp)))
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["code"], "ok")

    def test_cmd_locks_release_lockless_refusal_exit2(self):
        out = io.StringIO()
        with mock.patch.object(gs.sys, "stdout", out):
            code = gs.cmd_locks_release(argparse.Namespace(
                task="FIX-999", operation_id=gs.new_operation_id(),
                timeout=10.0, project_root=str(self.tmp)))
        self.assertEqual(code, 2)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["code"], "cross_record_violation")

    def test_cmd_decision_append_refusal_exit2(self):
        out = io.StringIO()
        with mock.patch.object(gs.sys, "stdout", out):
            code = gs.cmd_decision_append(argparse.Namespace(
                decider="   ", content="x", basis="", date=None,
                operation_id=gs.new_operation_id(), dry_run=False,
                expected_revision=None, timeout=10.0,
                project_root=str(self.tmp)))
        self.assertEqual(code, 2)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["code"], "schema_violation")

    def test_governance_dir_defaults_to_cwd_without_project_root(self):
        args = argparse.Namespace(task="FIX-100")
        # the self-contained CLI's original face: a relative default that
        # resolves against the process cwd at use time
        self.assertEqual(gs._governance_dir_from(args),
                         Path(".") / gs.GOVERNANCE_DIR_NAME)


class PremiseDeclarationTests(StoreTestCase):
    """FIX-463: decision-append --premise-observable/--premise-threshold."""

    def call_decision(self, **overrides):
        params = dict(
            decider="Coordinator", content="决策内容样本，用于守护测试。",
            basis="依据样本", date="2026-10-24",
            governance_dir=self.gov, operation_id=None)
        params.update(overrides)
        return gs.decision_append(**params)

    def test_premise_tail_written_and_parsed_back(self):
        import premise_tracker as pt
        result = self.call_decision(
            premise_observable="bypass_count", premise_threshold=2,
            operation_id=gs.new_operation_id())
        self.assertFalse(result.get("error"), result)
        row = self.dec_rows()[-1]
        self.assertIn("premise={observable:bypass_count,threshold:2}", row)
        premise = pt.parse_decision_premise(row)
        self.assertEqual(premise, {"observable": "bypass_count",
                                   "threshold": 2})
        declarations = pt.collect_premise_declarations(
            (self.gov / "decision-log.md").read_text(encoding="utf-8"))
        self.assertIn("DEC-202", declarations)

    def test_premise_flags_must_travel_together(self):
        payload = self.call_decision(premise_observable="bypass_count",
                                     operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")
        payload = self.call_decision(premise_threshold=2,
                                     operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")

    def test_premise_threshold_must_be_positive_int(self):
        payload = self.call_decision(premise_observable="bypass_count",
                                     premise_threshold=0,
                                     operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")
        payload = self.call_decision(premise_observable="bypass_count",
                                     premise_threshold=-1,
                                     operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")

    def test_premise_unknown_observable_refused(self):
        payload = self.call_decision(premise_observable="vibes",
                                     premise_threshold=2,
                                     operation_id=gs.new_operation_id())
        self.assertRefused(payload, "schema_violation")

    def test_premise_is_part_of_the_idempotency_key(self):
        op = gs.new_operation_id()
        first = self.call_decision(premise_observable="bypass_count",
                                   premise_threshold=2, operation_id=op)
        self.assertFalse(first.get("error"), first)
        second = self.call_decision(premise_observable="bypass_count",
                                    premise_threshold=2, operation_id=op)
        self.assertTrue(second.get("replayed"))
        self.assertEqual(len(self.dec_rows()), 2)
        # Same op id, DIFFERENT premise -> conflict (fingerprint carries it).
        payload = self.call_decision(premise_observable="bypass_count",
                                     premise_threshold=5, operation_id=op)
        self.assertRefused(payload, "operation_id_conflict")


def _historical_calibration_ledgers():
    yield _HERE / "fixtures" / "dec368"
    live = _INFRA_DIR.parents[2] / ".governance"
    if any((live / path).exists() for path in ("evidence-log.md", "archive", "plan-tracker.md")):
        yield live


class PremiseTrackerEventTests(StoreTestCase):
    """FIX-463: premise-events.jsonl writer + aggregation semantics."""

    def _count_event(self, total, refs="synthetic", decision="DEC-368",
                     observable="bypass_count", source="ref"):
        import premise_tracker as pt
        return pt.append_event(self.gov, {
            "type": "count", "decision_id": decision,
            "observable": observable, "source": source,
            "refs": refs, "total": total})

    def test_count_event_written_and_reloaded(self):
        import premise_tracker as pt
        receipt, code = self._count_event(3)
        self.assertEqual(code, 0)
        self.assertEqual(receipt["effect"], "written")
        events = pt.load_events(self.gov)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["total"], 3)
        self.assertEqual(events[0]["decision_id"], "DEC-368")

    def test_count_idempotent_noop_zero_bytes(self):
        import premise_tracker as pt
        _receipt, code = self._count_event(3)
        self.assertEqual(code, 0)
        before = (self.gov / pt.EVENTS_FILE_NAME).read_bytes()
        receipt, code = self._count_event(3)
        self.assertEqual(code, 0)
        self.assertEqual(receipt["effect"], "idempotent_noop")
        self.assertEqual((self.gov / pt.EVENTS_FILE_NAME).read_bytes(),
                         before)

    def test_ref_source_requires_refs(self):
        receipt, code = self._count_event(5, refs="  ")
        self.assertEqual(code, 2)
        self.assertEqual(receipt["code"], "refused")
        self.assertFalse((self.gov / "premise-events.jsonl").exists())

    def test_malformed_stream_fails_closed(self):
        import premise_tracker as pt
        (self.gov / pt.EVENTS_FILE_NAME).write_text(
            "{not json}\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            pt.load_events(self.gov)

    def test_premise_status_three_states(self):
        import premise_tracker as pt
        declarations = {"DEC-368": {"observable": "bypass_count",
                                    "threshold": 2, "line": 1}}
        # State 1: below threshold -> standing.
        _r, code = self._count_event(1)
        self.assertEqual(code, 0)
        status = pt.premise_status(declarations, pt.load_events(self.gov))
        self.assertEqual(status["collapsed"], [])
        # State 2: crossed -> collapsed.
        _r, code = self._count_event(4)
        self.assertEqual(code, 0)
        status = pt.premise_status(declarations, pt.load_events(self.gov))
        self.assertEqual(status["collapsed"], ["DEC-368"])
        # State 3: user re-review resets the baseline -> standing again
        # (history never rewritten; only post-review events count).
        receipt, code = pt.append_event(self.gov, {
            "type": "premise_reviewed", "decision_id": "DEC-368",
            "note": "user re-affirmed"})
        self.assertEqual(code, 0)
        status = pt.premise_status(declarations, pt.load_events(self.gov))
        self.assertEqual(status["collapsed"], [])
        # A NEW post-review event re-arms the verdict from zero.
        _r, code = self._count_event(2, refs="post-review")
        self.assertEqual(code, 0)
        status = pt.premise_status(declarations, pt.load_events(self.gov))
        self.assertEqual(status["collapsed"], ["DEC-368"])

    def test_dec368_retro_calibration_readonly_demo(self):
        """Replay the historical DEC-368② premise (formalized in DEC-369)."""
        import premise_tracker as pt
        synthetic_row = ("| DEC-900 | 2026-10-24 | 用户（验收演示） | "
                         "合成声明行 | 依据；（机器写入：…；schema v1；"
                         "premise={observable:bypass_count,threshold:2}） |")
        declarations = pt.collect_premise_declarations(synthetic_row)
        self.assertEqual(declarations["DEC-900"]["threshold"], 2)
        for ledger in _historical_calibration_ledgers():
            with self.subTest(ledger=ledger):
                counts = pt.evidence_bypass_counts(ledger)
                ids = ("EVD-2145", "EVD-2146", "EVD-2148")
                weights = [counts[evd] for evd in ids]
                self.assertEqual(weights, [1, 1, 2])
                event = {"type": "count", "decision_id": "DEC-900",
                         "observable": "bypass_count", "source": "auto",
                         "refs": ", ".join(ids), "total": sum(weights), "sequence": 1}
                status = pt.premise_status(declarations, [event])
                self.assertEqual(status["collapsed"], ["DEC-900"])


class PremiseArchiveCountTests(StoreTestCase):
    def _count_cli(self, expected_code=0):
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", str(_INFRA_DIR / "verify_workflow.py"),
             "--project-root", str(self.tmp), "premise", "count",
             "--decision", "DEC-369", "--observable", "bypass_count"],
            cwd=self.gov, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(proc.returncode, expected_code, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def test_moving_and_repeating_disclosures_preserves_the_persisted_snapshot(self):
        import premise_tracker as pt
        sample = _HERE / "fixtures/dec368/archive/evidence/calibration.md"
        hot = self.gov / "evidence-log.md"
        cold = self.gov / "archive/evidence"
        events = self.gov / pt.EVENTS_FILE_NAME
        hot.write_bytes(sample.read_bytes())
        expected = {"EVD-2145": 1, "EVD-2146": 1, "EVD-2148": 2}
        self.assertEqual(pt.evidence_bypass_counts(self.gov), expected)
        self.assertEqual(self._count_cli()["effect"], "written")
        original = events.read_bytes()
        event, = pt.load_events(self.gov)
        self.assertEqual(event["total"], 4)
        self.assertEqual(event["refs"], "EVD-2145(+1); EVD-2146(+1); EVD-2148(+2)")

        cold.mkdir(parents=True)
        (cold / "first.md").write_bytes(sample.read_bytes())
        for stage in ("both layers", "archive only", "overlapping volumes"):
            with self.subTest(stage=stage):
                if stage == "archive only":
                    hot.unlink()
                elif stage == "overlapping volumes":
                    (cold / "second.md").write_bytes(sample.read_bytes())
                self.assertEqual(pt.evidence_bypass_counts(self.gov), expected)
                self.assertEqual(self._count_cli()["effect"], "idempotent_noop")
                self.assertEqual(events.read_bytes(), original)

    def test_hot_correction_wins_and_unrelated_sources_contribute_nothing(self):
        import premise_tracker as pt
        cold = self.gov / "archive/evidence"
        cold.mkdir(parents=True)
        _write_bytes(cold / "volume.md", "| EVD-11 | REL-1 | hook --no-verify |\n"
                     "| EVD-12 | REL-1 | hook --no-verify |\n")
        _write_bytes(self.gov / "evidence-log.md",
                     "| EVD-11 | REL-1 | hook 未 --no-verify |\n"
                     "| EVD-13 | REL-1 | --no-verify |\n"
                     "| REVIEW-14 | REL-1 | hook --no-verify |\n")
        _write_bytes(self.gov / "archive/index.md", "## Evidence 索引\n"
                     "| Evidence ID | Task | Archive |\n|---|---|---|\n"
                     "| EVD-15 | hook --no-verify | archive/evidence/volume.md |\n")
        migration = self.gov / "archive/.migration"
        migration.mkdir()
        _write_bytes(migration / "receipt.md", "| EVD-16 | REL-1 | hook --no-verify |\n")
        self.assertEqual(pt.evidence_bypass_counts(self.gov), {"EVD-12": 1})
        self.assertEqual(self._count_cli()["effect"], "written")
        events = self.gov / pt.EVENTS_FILE_NAME
        original = events.read_bytes()
        event, = pt.load_events(self.gov)
        self.assertEqual((event["refs"], event["total"]), ("EVD-12(+1)", 1))
        self.assertEqual(self._count_cli()["effect"], "idempotent_noop")
        self.assertEqual(events.read_bytes(), original)

    def test_archive_created_just_before_hot_read_is_included(self):
        import premise_tracker as pt
        hot = self.gov / "evidence-log.md"
        cold = self.gov / "archive/evidence"
        cold.mkdir(parents=True)
        hot.write_text("| EVD-17 | REL-1 | hook --no-verify |", encoding="utf-8")
        read_text = Path.read_text

        def finish_migration_then_read(path, **kwargs):
            if path == hot:
                (cold / "moved.md").write_bytes(hot.read_bytes())
                hot.write_bytes(b"")
            return read_text(path, **kwargs)

        with mock.patch.object(Path, "read_text", finish_migration_then_read):
            self.assertEqual(pt.evidence_bypass_counts(self.gov), {"EVD-17": 1})

    def test_empty_ledger_and_absent_sources_have_different_outcomes(self):
        import premise_tracker as pt
        hot = self.gov / "evidence-log.md"
        hot.unlink()
        receipt = self._count_cli(expected_code=2)
        self.assertEqual(receipt["code"], "refused")
        self.assertFalse((self.gov / pt.EVENTS_FILE_NAME).exists())
        hot.write_bytes(b"")
        self.assertEqual(pt.evidence_bypass_counts(self.gov), {})
        self.assertEqual(self._count_cli()["effect"], "written")
        event, = pt.load_events(self.gov)
        self.assertEqual((event["refs"], event["total"]), ("no rows", 0))

    def test_unreadable_or_missing_indexed_evidence_preserves_prior_events(self):
        import premise_tracker as pt
        self.assertEqual(self._count_cli()["effect"], "written")
        events = self.gov / pt.EVENTS_FILE_NAME
        original = events.read_bytes()
        cold = self.gov / "archive/evidence"
        cold.mkdir(parents=True)
        index = self.gov / "archive/index.md"
        missing = ("## Evidence 索引\n| Evidence ID | Task | Archive |\n|---|---|---|\n"
                   "| EVD-1 | REL-1 | archive/evidence/missing.md |\n").encode("utf-8")
        for label, index_data, volume_data, diagnostic in (
                ("missing volume", missing, b"", "missing.md"),
                ("invalid index", b"\xff", b"", "utf-8"),
                ("invalid volume", b"", b"\xff", "utf-8")):
            with self.subTest(label=label):
                index.write_bytes(index_data)
                (cold / "present.md").write_bytes(volume_data)
                receipt = self._count_cli(expected_code=2)
                self.assertEqual(receipt["code"], "refused")
                self.assertTrue(receipt["error"])
                self.assertIn(diagnostic, receipt["detail"])
                self.assertEqual(events.read_bytes(), original)
        index.unlink()
        (cold / "present.md").write_bytes(b"")
        hot = self.gov / "evidence-log.md"
        hot.unlink()
        hot.mkdir()
        self.assertIn("evidence-log.md", self._count_cli(expected_code=2)["detail"])
        self.assertEqual(events.read_bytes(), original)


class PremiseAutoSourceTests(unittest.TestCase):
    """FIX-463: replayable auto-source adapters (pure functions)."""

    def test_bypass_row_shapes_and_exclusions(self):
        import premise_tracker as pt
        disclosure = ("| EVD-2145 | REL-103 | 发布门事件披露 | …hook 文档化"
                      "应急通道 --no-verify 的事实与根因… | x | y |")
        recurrence = ("| EVD-2148 | REL-103 | 发布终账 | …在 M-7/M-5b 两次"
                      "拦截，--no-verify 应急通道走先例（hook 否定窗口）… |")
        negated = "| EVD-928 | FIX-282 | 产品代码 | …commit 不再被迫 --no-verify 例外（hook 修复）… |"
        non_hook = "| EVD-1 | X | 产品代码 | 用户提到过 --no-verify 这个词 |"
        anti_event = "| EVD-2 | X | 产品代码 | hook 暂态未 --no-verify 即写入 |"
        result = pt.count_hook_bypasses(
            "\n".join([disclosure, recurrence, negated, non_hook,
                       anti_event]))
        self.assertEqual(result["count"], 3)  # 1 + 2; prose rows excluded
        self.assertEqual(len(result["rows"]), 2)

    def test_pin_recurrence_counter(self):
        import premise_tracker as pt
        synthetic = ("STATIC_PIN_EXEMPTIONS = {\n"
                     "    # pins register op-" + "a" * 32 + ": new row\n"
                     "    # pins re-anchor op-" + "b" * 32 + ": moved\n"
                     "    (1, \"0.1.0\", \"r\"),\n"
                     "}\n")
        self.assertEqual(pt.count_pin_recurrences(synthetic)["count"], 2)
        self.assertEqual(pt.count_pin_recurrences("no rows here")["count"], 0)

    def test_live_tree_bypass_floor(self):
        import premise_tracker as pt
        for ledger in _historical_calibration_ledgers():
            with self.subTest(ledger=ledger):
                counts = pt.evidence_bypass_counts(ledger)
                # e254584, M-7 and M-5b. EVD-2146 re-reports e254584.
                self.assertGreaterEqual(counts["EVD-2145"] + counts["EVD-2148"], 3)


class HostRootRebindCanaryTests(unittest.TestCase):
    """FIX-387 防回归 canary — the engine host-root rebind surface must be
    identical to its import-time baseline once this file's tests have run.

    ``_apply_project_root_override`` (verify_workflow.py L234-276) rebinds
    12 module globals and mutates REQUIRED_FILES in place with no restore:
    that state is the CLI's process lifetime, but a test invoking the
    engine in-process makes it the pytest process's lifetime.  The
    FIX-375 polluter (``EngineDispatchExitCodeTests``, pre-FIX-387)
    leaked host/plugin-root divergence into 18 later-run suite nodes
    while every isolated run stayed green.  Defined last so pytest
    (definition order) runs it after every class in this file, it fails
    if any test here — or any earlier test in the same pytest process —
    leaks the surface again.
    """

    def test_host_root_rebind_surface_unchanged_after_file_run(self):
        drifted = _vw_rebind_surface_drift(
            _vw_rebind_surface_snapshot(), _VW_HOST_BASELINE)
        self.assertEqual(
            drifted, {},
            "FIX-387 canary: engine host-root rebind surface drifted from "
            "its import-time baseline — some test in this file (or an "
            "earlier test in this pytest process) reached the engine "
            "in-process with an explicit --project-root and leaked "
            "_apply_project_root_override's rebinding (verify_workflow.py "
            "L234-276) without restoring it. Snapshot the surface in setUp "
            "and restore it in tearDown (see EngineDispatchExitCodeTests."
            "setUp / _vw_rebind_surface_restore); baseline→current: "
            + repr(drifted))


# ────────────────────────────────────────────────────────────
# REL-113 B4 (FIX-668 / FIX-672) — shared parser and single-source regex
# ────────────────────────────────────────────────────────────

class Rel113B4UserImpactParserTests(unittest.TestCase):
    """FIX-668: ``governance_store.parse_user_impact_subscores`` is the ONE
    four-subfield parser; 4 separators x 4 rotations, tail punctuation, and
    the space-separated legacy row must all land on the same values."""

    ORDER = ("获得", "感知", "体验变化", "迁移指南")
    VALUES = {"获得": "不需要", "感知": "无", "体验变化": "是", "迁移指南": "不需要"}
    SEPARATORS = (", ", "，", "; ", "；")

    def test_parser_matrix_16_cases(self):
        for separator in self.SEPARATORS:
            for rotation in range(4):
                labels = self.ORDER[rotation:] + self.ORDER[:rotation]
                text = separator.join(
                    f"{label}={self.VALUES[label]}" for label in labels)
                with self.subTest(separator=separator, rotation=rotation):
                    parsed = gs.parse_user_impact_subscores(text)
                    self.assertEqual(parsed, {
                        f"{label}=": self.VALUES[label]
                        for label in self.ORDER})

    def test_space_legacy_row_parses_next_subfield_terminator(self):
        parsed = gs.parse_user_impact_subscores(
            "获得=不需要 感知=无 体验变化=是 迁移指南=不需要")
        self.assertEqual(parsed["体验变化="], "是")
        self.assertEqual(parsed["迁移指南="], "不需要")

    def test_trailing_punctuation_is_stripped(self):
        parsed = gs.parse_user_impact_subscores(
            "获得=不需要; 感知=无，体验变化=是；迁移指南=不需要。")
        self.assertEqual(parsed["迁移指南="], "不需要")
        self.assertEqual(parsed["体验变化="], "是")

    def test_write_side_uses_the_shared_parser(self):
        with mock.patch.object(
                gs, "parse_user_impact_subscores",
                wraps=gs.parse_user_impact_subscores) as parser:
            gs._validate_user_impact_passage(
                "用户影响：获得=不需要, 感知=无, 体验变化=否, 迁移指南=不需要")
        parser.assert_called_once()

    def test_write_side_refuses_breaking_change_for_each_separator(self):
        for separator in self.SEPARATORS:
            body = separator.join([
                "获得=不需要", "感知=无", "体验变化=是", "迁移指南=不需要"])
            with self.subTest(separator=separator):
                with self.assertRaises(gs.StoreError) as ctx:
                    gs._validate_user_impact_passage("用户影响：" + body)
                # Rule-5 mirror text, not a swallowed 获得= enum failure.
                self.assertIn("破坏性变更", ctx.exception.payload["detail"])

    def test_write_side_refuses_space_legacy_breaking_change(self):
        with self.assertRaises(gs.StoreError) as ctx:
            gs._validate_user_impact_passage(
                "用户影响：获得=不需要 感知=无 体验变化=是 迁移指南=不需要")
        self.assertIn("破坏性变更", ctx.exception.payload["detail"])


class Rel113B4GoalAlignmentSingleSourceTests(unittest.TestCase):
    """FIX-672: ``GOAL_ALIGNMENT_RE`` is defined once in governance_store and
    consumed by plan_impact; the engine-side copy is gone."""

    def test_public_constant_replaces_private_alias(self):
        self.assertTrue(hasattr(gs, "GOAL_ALIGNMENT_RE"))
        self.assertFalse(hasattr(gs, "_GOAL_ALIGNMENT_RE"))

    def test_check_goal_alignment_consumes_the_shared_object(self):
        import plan_impact
        sentinel = re.compile(r"SENTINEL[:：]\s*(.+?)$")
        entries = ([{
            "evd_id": "EVD-1", "task_id": "TASK-1",
            "description": "SENTINEL：共享常量消费证明文本，长度超过三十字符门槛。",
            "file_location": "skills/x.py", "fact_basis": "",
        }], [])
        with mock.patch.object(gs, "GOAL_ALIGNMENT_RE", sentinel):
            result = plan_impact.check_goal_alignment(
                parse_impact_analysis_entries_with_exemptions=lambda: entries,
                parse_project_config=lambda: {"项目目标": "目标"})
        self.assertEqual(len(result["entries"]), 1)
        self.assertTrue(
            result["entries"][0]["goal_text"].startswith("共享常量消费证明"),
            result["entries"][0])


if __name__ == "__main__":
    unittest.main()
