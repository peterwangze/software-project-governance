"""Tests for optional ``loop status --brief`` — FEAT-146 (0.104.0 D3).

Covers the default-output byte-identical golden (fixed fixture SHA-256 and
``loop status`` == ``loop status --json``), brief JSON/text fields and the
sample layout, both faces ≤2,500 raw stdout bytes (LF/CRLF simulation and
real subprocess), fixed-point ``bytes``, ``--json``/``--format json``
priority (including global ``--format``), unknown-unit refusal unchanged,
empty/invalid/governance_missing, ``--release-scope``, read-only zero
writes, receipt report/sha parsing and path safety, pending summary, index
status read-only, no hot-ledger text, and Python 3.9 compatibility.

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_loop_status_brief.py -q
    python -m unittest skills/software-project-governance/infra/tests/test_loop_status_brief.py
"""

from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
for _entry in (str(_HERE), str(_INFRA_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import loop_status_brief as lsb  # noqa: E402
import loop_workflow  # noqa: E402
from git_env import clean_git_env  # noqa: E402

CLI = _INFRA_DIR / "verify_workflow.py"

#: Fixed-fixture default `loop status` output digest (CRLF → LF normalised).
_DEFAULT_STATUS_SHA256 = "5a3b83c59458d01455a85d4e812d1bbe0f6e46d83a4bbaf34539f043306c0db1"


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _unit(uid, *, task_id=None, status="active", gate="G6",
          gate_status="pending", phase="act", title="", goal="",
          acceptance="", blockers=None, active_loop=True, history=None,
          tier="inner"):
    acceptance = acceptance or ("%s 验收" % uid)
    unit = {
        "acceptance": acceptance,
        "acceptance_command": None,
        "blockers": list(blockers or []),
        "delivery_contract_sha256": None,
        "delivery_goal": None,
        "dependencies": [],
        "entry_gate": gate,
        "entry_tier": tier,
        "expected_output": None,
        "flow_unit_id": uid,
        "gate_state": {"evidence_refs": [], "gate_id": gate,
                       "last_result": None, "status": gate_status},
        "goal": goal or ("%s 目标" % uid),
        "loop_state": {
            "active_loop": active_loop, "active_loop_tier": tier,
            "agent_phase": phase, "cas_version": 0,
            "fuse": {"max_rounds": 5, "tripped": False},
            "iteration_within_inner": 0, "last_gate_result": None,
            "last_loop_type": None, "loop_count": 0,
            "pause_points_active": [],
        },
        "parent_unit_id": None,
        "previous_unit_id": None,
        "release_reviewer": None,
        "release_version": None,
        "root_contract": {
            "acceptance": acceptance, "authority": "未指定",
            "criteria": {"acceptance": acceptance},
            "intent": goal or ("%s 目标" % uid), "source": "unit-goal",
            "unit": uid,
        },
        "runtime_status": status,
        "task_id": task_id or uid,
    }
    if history is not None:
        unit["gate_history"] = list(history)
    return unit


def _plan_text(rows):
    lines = [
        "# 状态夹具项目",
        "",
        "## 项目配置",
        "",
        "- **项目名称**: 状态夹具项目",
        "- **项目目标**: 交付紧凑状态面",
        "- **Profile**: standard",
        "- **工作流版本**: 0.104.0",
        "",
        "## 优先级一览",
        "",
        "| 优先级 | ID | 事项 | 需求来源 | 目标版本 | 验收要求 | 状态 |",
        "|--------|----|------|----------|----------|----------|------|",
    ]
    for priority, tid, title, status in rows:
        lines.append("| %s | %s | %s | TRIAGE | 0.104.0 | 验收要求 | %s |" % (
            priority, tid, title, status))
    lines.append("")
    return "\n".join(lines)


def _make_project(root, *, units=None, rows=None, session=None,
                  runtime_text=None):
    gov = root / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    rows = rows if rows is not None else [
        ("P1", "FEAT-500", "当前任务", "🔄 进行中"),
        ("P1", "FEAT-501", "待办任务", "triaged"),
    ]
    _write(gov / "plan-tracker.md", _plan_text(rows))
    if runtime_text is None:
        units = units if units is not None else [
            _unit("FEAT-500", goal="当前任务目标", acceptance="验收当前任务"),
            _unit("FEAT-501", status="dormant", phase="plan",
                  active_loop=False),
        ]
        runtime_text = json.dumps({
            "contract_source": "loop-runtime-contract-v2",
            "flow_units": units,
            "origin": "native-loop",
            "runtime_contract": "loop-runtime-contract/v2",
            "runtime_scope": "loop-engineering-runtime",
            "schema_version": "2.0",
            "workflow_model": "loop-engineering",
        }, ensure_ascii=False)
    _write(gov / "flow-unit-runtime.json", runtime_text)
    if session:
        active = {
            task: {
                "agent_role": "Developer",
                "spawned_at": "2026-12-31T00:00:00",
                "coordinator_session": "",
                "target_files": [],
            } for task in session
        }
        _write(gov / "agent-locks.json", json.dumps({
            "active_tasks": active, "file_locks": {}}, ensure_ascii=False))
    return gov


def _run_cli(args, cwd, timeout=90):
    env = clean_git_env()
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("GOVERNANCE_ENFORCEMENT", None)
    proc = subprocess.run(
        [sys.executable, "-B", "-I", str(CLI)] + list(args),
        cwd=str(cwd), env=env, capture_output=True, timeout=timeout,
        check=False)
    proc.stdout_bytes = proc.stdout
    proc.stderr_bytes = proc.stderr
    proc.stdout = proc.stdout.decode("utf-8", "replace")
    proc.stderr = proc.stderr.decode("utf-8", "replace")
    return proc


def _normalized_body(raw_bytes):
    """Body bytes with CRLF normalised to LF and the trailing newline removed."""
    data = raw_bytes.replace(b"\r\n", b"\n")
    if data.endswith(b"\n"):
        data = data[:-1]
    return data


def _report_unit(uid="DOC-030.inner", **overrides):
    base = {
        "flow_unit_id": uid,
        "task_id": "DOC-030" if uid == "DOC-030.inner" else uid,
        "title": "文档复核",
        "goal": "按 architecture-v3.md 修订后重派 G5",
        "acceptance": "全部阻塞项关闭",
        "runtime_status": "active",
        "active_loop": True,
        "active_loop_tier": "inner",
        "loop_count": 1,
        "agent_phase": "act",
        "fuse_tripped": False,
        "gate_id": "G5",
        "gate_status": "pending",
        "last_gate_result": None,
        "last_review": {
            "gate": "G5", "iteration": 0, "result": "NEEDS_CHANGE",
            "evidence_ref": "review-DOC-030-R0.md",
        },
        "return_to": None,
        "evidence_refs": [],
        "blockers": ["G5-P1-01", "G5-P1-02"],
        "dependencies": [],
        "waiting_on": [],
        "open_children": [],
        "next_action": "按 architecture-v3.md 修订后重派 G5",
        "review_line": {"task": {"state": "open", "kind": "task"}},
    }
    base.update(overrides)
    return base


def _report(*units, **overrides):
    report = {"state": "ready" if units else "empty", "units": list(units),
              "summary": {}, "disclosures": []}
    if not units:
        report["message"] = "No work units recorded. Start a unit with loop start."
    report.update(overrides)
    return report


def _write_receipt(gov, name="review-DOC-030-R0.md", *,
                   report_line="materials/DOC-030/v2-gate-review-G5-R0.md",
                   sha="3a91" + "0" * 60, extra=""):
    lines = [
        "# Review Record (machine-written by review-record)",
        "",
        "- task: DOC-030",
        "- round: R0",
        "- reviewer: Code Reviewer",
    ]
    if report_line is not None:
        lines.append("- report: %s" % report_line)
    if sha is not None:
        lines.append("- report_sha256: %s" % sha)
    lines.extend(["", "**审查结论**: **NEEDS_CHANGE**", extra])
    _write(gov / name, "\n".join(lines))
    return gov / name


class DefaultStatusGoldenTests(unittest.TestCase):
    def test_default_output_is_byte_identical_golden(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_project(root, session=["FEAT-500"])
            plain = _run_cli(
                ["--project-root", str(root), "loop", "status"], root)
            explicit = _run_cli(
                ["--project-root", str(root), "loop", "status", "--json"], root)
            self.assertEqual(plain.returncode, 0, plain.stderr)
            self.assertEqual(explicit.returncode, 0, explicit.stderr)
            self.assertEqual(plain.stderr_bytes, b"")
            self.assertEqual(plain.stdout_bytes, explicit.stdout_bytes)
            body = _normalized_body(plain.stdout_bytes)
            self.assertEqual(
                hashlib.sha256(body).hexdigest(), _DEFAULT_STATUS_SHA256)
            self.assertTrue(body.endswith(b"}"))  # indent=2 JSON + newline
            self.assertNotIn(b'"schema"', body)
            payload = json.loads(plain.stdout)
            self.assertEqual(payload["state"], "ready")
            self.assertTrue(payload["units"])
            # Brief mode is a distinct optional face; default untouched.
            brief = _run_cli(
                ["--project-root", str(root), "loop", "status", "--brief"],
                root)
            self.assertEqual(brief.returncode, 0, brief.stderr)
            self.assertNotEqual(brief.stdout_bytes, plain.stdout_bytes)


class BriefPayloadTests(unittest.TestCase):
    def test_brief_fields_text_and_json_sample(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gov = _make_project(root, rows=[
                ("P1", "DOC-030", "文档复核", "🔄 进行中"),
            ])
            _write_receipt(gov)
            unit = _report_unit()
            summary = {
                "state": "ok", "total": 8, "blocking": 0,
                "by_state": {"registered": 8},
                "oldest_first_seen": "2026-12-01T00:00:00+00:00",
                "blocking_ids": ["Q-0001"],
            }
            with mock.patch(
                    "checks.question_checks.pending_questions_summary",
                    return_value=summary):
                payload = lsb.build_status_brief(
                    root, _report(unit), selected=unit, json_mode=False)
                payload_json = lsb.build_status_brief(
                    root, _report(unit), selected=unit, json_mode=True)
            body_text = lsb.format_payload(payload, False)
            body_json = lsb.format_payload(payload_json, True)

        self.assertEqual(payload["schema"], "loop-status-brief/1")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["unit"], "DOC-030.inner")
        self.assertEqual(payload["task"], "DOC-030")
        self.assertEqual(payload["gate"], "G5")
        self.assertEqual(payload["round"], 0)
        self.assertEqual(payload["state"], "in_review")
        self.assertEqual(payload["phase"], "act")
        self.assertEqual(payload["verdict"], "NEEDS_CHANGE")
        self.assertEqual(payload["unresolved_blockers"], 2)
        self.assertEqual(payload["report"]["path"],
                         "materials/DOC-030/v2-gate-review-G5-R0.md")
        self.assertEqual(payload["report"]["sha256"], "3a91" + "0" * 60)
        self.assertEqual(payload["blockers"], ["G5-P1-01", "G5-P1-02"])
        self.assertEqual(payload["pending_decisions"], {
            "state": "ok", "total": 8, "blocking": 0,
            "blocking_ids": ["Q-0001"],
            "oldest_first_seen": "2026-12-01T00:00:00+00:00",
        })
        self.assertEqual(payload["next_action"],
                         "按 architecture-v3.md 修订后重派 G5")
        self.assertEqual(payload["detail"],
                         "loop status --unit DOC-030.inner --json")
        self.assertEqual(payload["index"]["status"], "missing")
        self.assertFalse(payload["index"]["index_used_for_data"])
        self.assertEqual(payload["bytes"], len(body_text.encode("utf-8")))
        self.assertFalse(payload["truncated"])
        self.assertNotIn("notes", payload)

        self.assertIn("unit: DOC-030.inner   task: DOC-030   gate: G5   "
                      "round: R0   state: in_review", body_text)
        self.assertIn("verdict: NEEDS_CHANGE (unresolved_blockers=2)   "
                      "report: materials/DOC-030/v2-gate-review-G5-R0.md "
                      "(sha256 3a9100000000…)", body_text)
        self.assertIn("blockers: G5-P1-01, G5-P1-02", body_text)
        self.assertIn("pending decisions: total 8 (blocking 0, state ok)",
                      body_text)
        self.assertIn("next: 按 architecture-v3.md 修订后重派 G5", body_text)
        self.assertIn("detail: loop status --unit DOC-030.inner --json   "
                      "index: missing (degraded)   bytes: ", body_text)
        # JSON face: compact separators, full 64-char sha, no spaces.
        self.assertNotIn('": ', body_json)
        self.assertTrue(body_json.startswith('{"schema":"loop-status-brief/1"'))
        parsed = json.loads(body_json)
        self.assertEqual(parsed["report"]["sha256"], "3a91" + "0" * 60)
        self.assertEqual(parsed["bytes"], len(body_json.encode("utf-8")))

    def test_state_closed_mapping(self):
        cases = [
            ("completed", "completed", "passed", None),
            ("withdrawn", "withdrawn", "withdrawn", None),
            ("blocked", "blocked", "pending", None),
            ("dormant", "dormant", "pending", None),
            ("unverified", "unverified", "pending", None),
        ]
        for expected, runtime, gate_status, _ in cases:
            with self.subTest(runtime=runtime):
                unit = _report_unit(runtime_status=runtime,
                                    gate_status=gate_status)
                self.assertEqual(lsb._unit_state(unit), expected)
        review = {"gate": "G5", "iteration": 0, "result": "NEEDS_CHANGE"}
        active = _report_unit(gate_status="pending", last_review=review)
        self.assertEqual(lsb._unit_state(active), "in_review")
        other_gate = _report_unit(gate_status="pending", gate_id="G6",
                                  last_review=review)
        self.assertEqual(lsb._unit_state(other_gate), "active")
        no_review = _report_unit(gate_status="pending", last_review=None)
        self.assertEqual(lsb._unit_state(no_review), "active")
        self.assertEqual(lsb._unit_state(_report_unit(last_review=None)),
                         "active")

    def test_verdict_fallback_to_last_gate_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_project(root)
            unit = _report_unit(last_review=None, last_gate_result="APPROVED")
            payload = lsb.build_status_brief(
                root, _report(unit), selected=unit, json_mode=False)
        self.assertEqual(payload["verdict"], "APPROVED")
        self.assertIsNone(payload["report"])
        self.assertIn("report: none", lsb.format_payload(payload, False))

    def test_round_falls_back_to_loop_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_project(root)
            unit = _report_unit(last_review=None, loop_count=4)
            payload = lsb.build_status_brief(
                root, _report(unit), selected=unit, json_mode=False)
        self.assertEqual(payload["round"], 4)

    def test_empty_and_invalid_payloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_project(root)
            empty = lsb.build_status_brief(root, _report(), json_mode=False)
            body = lsb.format_payload(empty, False)
            self.assertEqual(empty["schema"], "loop-status-brief/1")
            self.assertEqual(empty["status"], "empty")
            self.assertIn("loop start", empty["message"])
            self.assertIn("status: empty", body)
            self.assertIn("index: ", body)
            self.assertIn("bytes: ", body)

            invalid = lsb.build_status_brief(root, {
                "state": "invalid",
                "message": "One or more work units have unverifiable evidence.",
                "issues": ["issue-1", "issue-2", "issue-3", "issue-4"],
            }, json_mode=True)
            self.assertEqual(invalid["status"], "invalid")
            self.assertNotIn("state", invalid)  # top-level uses status
            self.assertEqual(len(invalid["issues"]), 3)
            self.assertTrue(invalid["truncated"])
            text = lsb.format_payload(invalid, False)
            self.assertIn("status: invalid", text)
            self.assertIn("issue: issue-1", text)
            self.assertNotIn("issue-4", text)


class SelectionTests(unittest.TestCase):
    def _root(self, tmp, **kwargs):
        root = Path(tmp)
        _make_project(root, **kwargs)
        return root

    def test_session_bound_unit_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp, units=[
                _unit("U-PLAIN"),
                _unit("U-SESSION"),
            ], rows=[("P1", "U-PLAIN", "普通", "🔄 进行中")],
                session=["U-SESSION"])
            selected = lsb.select_unit(root, _report(
                _report_unit("U-PLAIN"), _report_unit("U-SESSION")))
        self.assertEqual(selected["flow_unit_id"], "U-SESSION")

    def test_needs_verdict_active_then_first_active_then_first_unit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp, units=[_unit("U-PLAIN")], rows=[
                ("P1", "U-VERDICT", "待裁决", "🔄 进行中"),
            ])
            plan_blocked = _report_unit("U-PB")
            # Plan row blocked makes needs_verdict true for active unit.
            _write(root / ".governance" / "plan-tracker.md", _plan_text([
                ("P1", "FEAT-700", "阻塞任务", "⛔ BLOCKED"),
            ]))
            blocked = _report_unit("U-BLOCKED-PLAN", task_id="FEAT-700",
                                   blockers=[])
            verdict = _report_unit("U-VERDICT", blockers=["blocked"])
            plain = _report_unit("U-PLAIN", blockers=[])
            self.assertEqual(
                lsb.select_unit(root, _report(plain, verdict, blocked))[
                    "flow_unit_id"], "U-VERDICT")
            self.assertEqual(
                lsb.select_unit(root, _report(plain, blocked))[
                    "flow_unit_id"], "U-BLOCKED-PLAN")
            self.assertEqual(
                lsb.select_unit(root, _report(
                    _report_unit("U-DORMANT", runtime_status="dormant",
                                 blockers=[]),
                    plain))["flow_unit_id"], "U-PLAIN")
            self.assertEqual(
                lsb.select_unit(root, _report(
                    _report_unit("U-DORMANT", runtime_status="dormant",
                                 blockers=[])))[
                    "flow_unit_id"], "U-DORMANT")
            self.assertIsNone(lsb.select_unit(root, _report()))

    def test_match_unit_exact_flow_id_then_task_id(self):
        units = [_report_unit("DOC-031.inner", task_id="DOC-031"),
                 _report_unit("DOC-030.inner", task_id="DOC-030")]
        self.assertEqual(lsb.match_unit(units, "DOC-030.inner")["task_id"],
                         "DOC-030")
        self.assertEqual(lsb.match_unit(units, "DOC-031")["task_id"],
                         "DOC-031")
        self.assertIsNone(lsb.match_unit(units, "DOC-03"))

    def test_release_scope_trims_units_before_selection(self):
        import argparse
        import release_scope
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp, units=[
                _unit("U-A"), _unit("U-B")],
                rows=[("P1", "U-A", "A", "🔄 进行中")])
            args = argparse.Namespace(
                action="status", unit=None, json=False, brief=True,
                format=None, release_scope="9.9.9")
            scoped_report = _report(_report_unit("U-B"))
            scoped_report["scope_message"] = "scoped to release 9.9.9"
            with mock.patch.object(
                    release_scope, "scope_units_view",
                    return_value=scoped_report) as scoped:
                payload = loop_workflow.run(root, args)
        self.assertEqual(scoped.call_count, 1)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["unit"], "U-B")


class ByteBudgetTests(unittest.TestCase):
    def _huge_unit(self):
        return _report_unit(
            "U-" + "i" * 120,
            task_id="T-" + "t" * 120,
            gate_id="G" + "1" * 40,
            agent_phase="p" * 100,
            last_review={
                "gate": "G5", "iteration": 3, "result": "N" * 80,
                "evidence_ref": "review-DOC-030-R3.md",
            },
            blockers=["阻塞" * 200] * 12,
            waiting_on=["等待" * 200] * 3,
            open_children=["子项" * 200] * 2,
            next_action="下一步动作 " * 2000,
            verdict_detail=None,
        )

    def test_both_faces_fit_2500_bytes_lf_and_crlf(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gov = _make_project(root, rows=[
                ("P1", "DOC-030", "文档复核", "🔄 进行中"),
            ])
            _write_receipt(gov, sha="a" * 64,
                           report_line="materials/" + "m" * 300 + ".md")
            unit = self._huge_unit()
            for json_mode in (False, True):
                with self.subTest(json_mode=json_mode):
                    payload = lsb.build_status_brief(
                        root, _report(unit), selected=unit,
                        json_mode=json_mode)
                    body = lsb.format_payload(payload, json_mode)
                    raw = body.encode("utf-8")
                    if json_mode:
                        self.assertLessEqual(len(raw) + 2, 2500)
                    else:
                        self.assertLessEqual(
                            len(raw) + body.count("\n") + 2, 2500)
                    self.assertEqual(payload["bytes"], len(raw))
                    self.assertTrue(payload["truncated"])
                    self.assertTrue(payload.get("notes"))
                    # stage 1 clipped next_action well below the 300 cap
                    self.assertLessEqual(len(payload["next_action"]), 301)

    def test_trim_order_next_pending_report_blockers_minimal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gov = _make_project(root, rows=[
                ("P1", "DOC-030", "文档复核", "🔄 进行中"),
            ])
            _write_receipt(gov)
            unit = _report_unit(
                blockers=["B-%02d-" % i + "x" * 60 for i in range(8)],
                next_action="N" * 400,
            )
            summary = {
                "state": "ok", "total": 3, "blocking": 1,
                "blocking_ids": ["Q-0001", "Q-0002"],
                "oldest_first_seen": "2026-12-01T00:00:00+00:00",
            }
            with mock.patch(
                    "checks.question_checks.pending_questions_summary",
                    return_value=summary):
                payload = lsb.build_status_brief(
                    root, _report(unit), selected=unit, json_mode=True)
            # Drive a payload that needs trimming past blockers.
            trimmed = json.loads(json.dumps(payload, ensure_ascii=False))
            lsb._trim_next(trimmed, 120)
            self.assertLessEqual(len(trimmed["next_action"]), 121)
            lsb._stage_pending_min(trimmed)
            self.assertEqual(set(trimmed["pending_decisions"]),
                             {"state", "total", "blocking"})
            lsb._stage_report_trim(trimmed)
            self.assertNotIn("sha256", trimmed["report"])
            state = {"total": len(trimmed["blockers"])}
            before = len(trimmed["blockers"])
            lsb._drop_blocker(trimmed, state)
            self.assertEqual(len(trimmed["blockers"]), before - 1)
            self.assertTrue(any("blockers truncated" in note
                                for note in trimmed.get("notes") or []))
            minimal = lsb._minimal_payload(trimmed)
            self.assertEqual(set(minimal) - {"schema", "status"},
                             {"unit", "task", "gate", "round", "state",
                              "phase", "verdict", "unresolved_blockers",
                              "next_action", "detail", "index", "bytes",
                              "truncated"})
            json_body = lsb.render_payload(minimal, True)
            text_body = lsb.render_payload(minimal, False)
            self.assertLess(len(json_body.encode("utf-8")), 600)
            self.assertLess(len(text_body.encode("utf-8")), 600)

    def test_minimal_payload_caps_every_string_field(self):
        unit = _report_unit(
            "U-" + "u" * 150, task_id="T-" + "t" * 150,
            gate_id="G" + "g" * 80, agent_phase="p" * 80,
            last_review={"gate": "G5", "iteration": 0,
                         "result": "R" * 80,
                         "evidence_ref": "review-DOC-030-R0.md"},
            blockers=["B" * 500] * 8,
            next_action="N" * 500,
        )
        huge = {
            "schema": "loop-status-brief/1", "status": "ok",
            "unit": unit["flow_unit_id"], "task": unit["task_id"],
            "gate": unit["gate_id"], "round": 0, "state": "active",
            "phase": unit["agent_phase"], "verdict": "R" * 80,
            "unresolved_blockers": 8, "report": None,
            "blockers": unit["blockers"],
            "pending_decisions": {"state": "ok", "total": 1,
                                  "blocking": 0, "blocking_ids": [],
                                  "oldest_first_seen": None},
            "next_action": unit["next_action"],
            "detail": "loop status --unit %s --json" % unit["flow_unit_id"],
            "index": {"status": "s" * 80},
            "bytes": 0, "truncated": True,
            "notes": ["note " * 100],
        }
        minimal = lsb._minimal_payload(huge)
        for key in ("unit", "task", "gate", "state", "verdict"):
            self.assertLessEqual(len(minimal[key].encode("utf-8")), 32)
        self.assertLessEqual(len(minimal["next_action"].encode("utf-8")), 60)
        self.assertLessEqual(minimal["index"]["status"].encode("utf-8").__len__(),
                             32)
        self.assertLessEqual(len(minimal["detail"].encode("utf-8")), 64)
        self.assertLess(len(lsb.render_payload(minimal, True).encode()), 600)

    def test_bytes_is_fixed_point_and_converges(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_project(root)
            for extra in ("", "x" * 50, "x" * 200, "x" * 500):
                unit = _report_unit(next_action=("动作" + extra)[:300])
                for json_mode in (False, True):
                    payload = lsb.build_status_brief(
                        root, _report(unit), selected=unit,
                        json_mode=json_mode)
                    body = lsb.format_payload(payload, json_mode)
                    self.assertEqual(payload["bytes"],
                                     len(body.encode("utf-8")))
                    # Re-rendering is stable (idempotent fixed point).
                    again = dict(payload)
                    lsb._render_fixed_point(again, json_mode)
                    self.assertEqual(json.loads(json.dumps(again)),
                                     json.loads(json.dumps(payload)))
        calls = []
        original = lsb.render_payload

        def counting(payload, json_mode=False):
            calls.append(1)
            return original(payload, json_mode)
        with mock.patch.object(lsb, "render_payload", side_effect=counting):
            lsb._render_fixed_point(
                {"schema": "loop-status-brief/1", "status": "empty",
                 "message": "m", "index": {"status": "missing"},
                 "bytes": 0, "truncated": False}, True)
        self.assertLessEqual(len(calls), 6)

    def test_subprocess_raw_stdout_bytes_both_faces(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            units = [_unit(
                "FEAT-600", goal="目标" * 200, acceptance="验收" * 200,
                blockers=["阻塞" * 80] * 4)]
            _make_project(root, units=units, rows=[
                ("P1", "FEAT-600", "长任务", "🔄 进行中")],
                session=["FEAT-600"])
            outcomes = []
            for extra in (["--brief"], ["--brief", "--json"],
                          ["--brief", "--format", "json"],
                          ["--format", "json", "loop", "status", "--brief"]):
                argv = (["--project-root", str(root)] + extra
                        if extra and extra[0] == "--format"
                        else ["--project-root", str(root), "loop", "status"]
                        + extra)
                proc = _run_cli(argv, root)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stderr_bytes, b"")
                self.assertLessEqual(len(proc.stdout_bytes), 2500)
                body = _normalized_body(proc.stdout_bytes)
                parsed = json.loads(body) if body.startswith(b"{") else None
                if parsed is not None:
                    self.assertEqual(parsed["bytes"], len(body))
                outcomes.append(proc.stdout_bytes)
            # --brief --json, --brief --format json and global --format json
            # are identical compact JSON bytes.
            self.assertEqual(outcomes[1], outcomes[2])
            self.assertEqual(outcomes[1], outcomes[3])
            self.assertTrue(outcomes[1].startswith(b'{"schema":"loop-status-brief/1"'))
            self.assertNotIn(b": ", outcomes[1])
            self.assertTrue(outcomes[0].startswith(b"unit: "))


class CliErrorAndSpecialTests(unittest.TestCase):
    def test_unknown_unit_refusal_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_project(root, session=["FEAT-500"])
            default = _run_cli(
                ["--project-root", str(root), "loop", "status",
                 "--unit", "NO-SUCH"], root)
            brief = _run_cli(
                ["--project-root", str(root), "loop", "status",
                 "--brief", "--unit", "NO-SUCH"], root)
            brief_json = _run_cli(
                ["--project-root", str(root), "loop", "status", "--brief",
                 "--json", "--unit", "NO-SUCH"], root)
        self.assertEqual(default.returncode, 2)
        self.assertEqual(brief.returncode, 2)
        self.assertEqual(brief_json.returncode, 2)
        refusal = json.loads(default.stdout)
        self.assertIn("error", refusal)
        self.assertEqual(default.stdout_bytes, brief.stdout_bytes)
        self.assertEqual(brief.stdout_bytes, brief_json.stdout_bytes)

    def test_governance_missing_short_circuits_before_unit_lookup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outcomes = []
            for extra in (["--brief"], ["--brief", "--json"],
                          ["--brief", "--unit", "NO-SUCH",
                           "--json"]):
                proc = _run_cli(
                    ["--project-root", str(root), "loop", "status"]
                    + extra, root)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                outcomes.append(proc)
        self.assertFalse((root / ".governance").exists())
        text_payload = outcomes[0].stdout
        self.assertIn("status: governance_missing", text_payload)
        self.assertIn("message:", text_payload)
        self.assertIn("remedy:", text_payload)
        self.assertIn("detail: governance-bootstrap --format json",
                      text_payload)
        self.assertIn("index: governance_missing", text_payload)
        for proc in outcomes[1:]:
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["schema"], "loop-status-brief/1")
            self.assertEqual(payload["status"], "governance_missing")
            self.assertEqual(payload["detail"],
                             "governance-bootstrap --format json")
            self.assertEqual(payload["index"]["status"], "governance_missing")
            self.assertIn("治理目录缺失", payload["message"])
            self.assertIn("维护工作区", payload["remedy"])
            self.assertFalse(payload["truncated"])

    def test_empty_project_brief(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_project(root, units=[], rows=[])
            (root / ".governance" / "flow-unit-runtime.json").unlink()
            proc = _run_cli(
                ["--project-root", str(root), "loop", "status",
                 "--brief", "--json"], root)
            text_proc = _run_cli(
                ["--project-root", str(root), "loop", "status", "--brief"],
                root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "empty")
        self.assertIn("loop start", payload["message"])
        self.assertIn("index", payload)
        self.assertEqual(text_proc.returncode, 0, text_proc.stderr)
        self.assertIn("status: empty", text_proc.stdout)

    def test_invalid_runtime_exit_two_and_default_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_project(root, runtime_text="{invalid")
            default = _run_cli(
                ["--project-root", str(root), "loop", "status"], root)
            brief = _run_cli(
                ["--project-root", str(root), "loop", "status",
                 "--brief", "--json"], root)
            brief_text = _run_cli(
                ["--project-root", str(root), "loop", "status", "--brief"],
                root)
        self.assertEqual(default.returncode, 2)
        self.assertEqual(json.loads(default.stdout)["state"], "invalid")
        self.assertEqual(brief.returncode, 2)
        payload = json.loads(brief.stdout)
        self.assertEqual(payload["status"], "invalid")
        self.assertNotIn("state", payload)
        self.assertTrue(payload["message"])
        self.assertLessEqual(len(payload["issues"]), 3)
        self.assertEqual(payload["index"]["mode"], "read_only_status")
        self.assertEqual(brief_text.returncode, 2)
        self.assertIn("status: invalid", brief_text.stdout)

    def test_brief_is_read_only_and_never_reads_hot_ledgers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = "HOT_LEDGER_BODY_MUST_NOT_ENTER_BRIEF"
            gov = _make_project(root, session=["FEAT-500"], rows=[
                ("P1", "FEAT-500", "当前任务", "🔄 进行中"),
            ])
            _write(gov / "evidence-log.md", "# 证据\n| EVD-1 | %s |\n" % marker)
            _write(gov / "decision-log.md", "# 决策\n| DEC-1 | %s |\n" % marker)
            _write(gov / "risk-log.md", "# 风险\n| RISK-1 | %s |\n" % marker)
            receipt = _write_receipt(
                gov, report_line="materials/DOC-030/report.md")
            with receipt.open("a", encoding="utf-8") as handle:
                handle.write("\nBODY_MARKER_MUST_NOT_BE_READ\n")

            def snapshot():
                state = {}
                for path in sorted(root.rglob("*")):
                    rel = path.relative_to(root).as_posix()
                    st = path.stat()
                    if path.is_dir():
                        state[rel] = ("dir", None, st.st_mtime_ns)
                    else:
                        state[rel] = (
                            "file",
                            hashlib.sha256(path.read_bytes()).hexdigest(),
                            st.st_mtime_ns)
                return state

            before = snapshot()
            for extra in (["--brief"], ["--brief", "--json"]):
                proc = _run_cli(
                    ["--project-root", str(root), "loop", "status"] + extra,
                    root)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertNotIn(marker, proc.stdout)
                self.assertNotIn("BODY_MARKER_MUST_NOT_BE_READ", proc.stdout)
            after = snapshot()
        self.assertEqual(before, after)
        self.assertFalse((root / ".governance" / ".index.sqlite").exists())

    def test_index_read_only_status_in_brief(self):
        fake = types.ModuleType("governance_index")
        calls = []

        def status_index(governance_root, budget_ms=0):
            calls.append(budget_ms)
            return {
                "status": "fresh", "index_exists": True,
                "pending_rebuild": False,
                "index_path": "C:\\Users\\alice\\proj\\.governance\\.index.sqlite",
                "capabilities": {"fts5": True, "wal_whitelisted": False,
                                 "sqlite_version": "3.50.4"},
            }

        def forbidden(*args, **kwargs):
            raise AssertionError("brief must not build/refresh the index")

        fake.status_index = status_index
        fake.build_index = forbidden
        fake.refresh_index = forbidden
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gov = _make_project(root, rows=[
                ("P1", "DOC-030", "文档复核", "🔄 进行中"),
            ])
            _write_receipt(gov)
            unit = _report_unit()
            with mock.patch.dict(sys.modules, {"governance_index": fake}):
                payload = lsb.build_status_brief(
                    root, _report(unit), selected=unit, json_mode=True)
                body = lsb.format_payload(payload, True)
        self.assertEqual(payload["index"]["status"], "fresh")
        self.assertFalse(payload["index"]["degraded"])
        self.assertEqual(payload["index"]["mode"], "read_only_status")
        self.assertFalse(payload["index"]["index_used_for_data"])
        self.assertEqual(calls, [500])  # ≤500 ms budget cap
        self.assertNotIn(".index.sqlite", body)
        self.assertNotIn("alice", body)

    def test_pending_summary_is_counts_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_project(root)
            unit = _report_unit()
            summary = {
                "state": "ok", "total": 5, "blocking": 2,
                "blocking_ids": ["Q-0001", "Q-0002"],
                "oldest_first_seen": "2026-12-01T00:00:00+00:00",
                "by_state": {"asked": 5},
            }
            with mock.patch(
                    "checks.question_checks.pending_questions_summary",
                    return_value=summary):
                payload = lsb.build_status_brief(
                    root, _report(unit), selected=unit, json_mode=True)
            self.assertEqual(payload["pending_decisions"]["total"], 5)
            self.assertEqual(payload["pending_decisions"]["blocking"], 2)
            self.assertEqual(payload["pending_decisions"]["blocking_ids"],
                             ["Q-0001", "Q-0002"])
            self.assertNotIn("by_state", payload["pending_decisions"])

    def test_report_receipt_parsing_and_path_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gov = _make_project(root)
            unit = _report_unit()
            # missing receipt file -> null + note
            missing = lsb.build_status_brief(
                root, _report(unit), selected=unit, json_mode=True)
            self.assertIsNone(missing["report"])
            self.assertTrue(any("review receipt" in note
                                for note in missing.get("notes") or []))
            # absolute path inside root -> converted to project-relative
            inside = gov / "materials" / "DOC-030" / "v2-gate-review-G5-R0.md"
            _write_receipt(gov, report_line=str(inside))
            parsed = lsb.build_status_brief(
                root, _report(unit), selected=unit, json_mode=True)
            self.assertEqual(parsed["report"]["path"],
                             ".governance/materials/DOC-030/v2-gate-review-G5-R0.md")
            # path traversal / outside root rejected
            _write_receipt(gov, report_line="../../outside.md")
            rejected = lsb.build_status_brief(
                root, _report(unit), selected=unit, json_mode=True)
            self.assertIsNone(rejected["report"])
            self.assertTrue(any("report path rejected" in note
                                for note in rejected.get("notes") or []))
            _write_receipt(gov, report_line=str(root.parent / "outside.md"))
            outside = lsb.build_status_brief(
                root, _report(unit), selected=unit, json_mode=True)
            self.assertIsNone(outside["report"])
            # evidence_ref traversal rejected without touching outside file
            bad_ref = dict(unit, last_review={
                "gate": "G5", "iteration": 0, "result": "NEEDS_CHANGE",
                "evidence_ref": "../review-secret.md"})
            bad = lsb.build_status_brief(
                root, _report(bad_ref), selected=bad_ref, json_mode=True)
            self.assertIsNone(bad["report"])
            self.assertTrue(any("receipt path rejected" in note
                                for note in bad.get("notes") or []))
            # header read is length-limited: header line beyond 4096 is unseen
            _write(gov / "review-DOC-030-R0.md",
                   "x" * 5000 + "\n- report: hidden.md\n")
            late = lsb.build_status_brief(
                root, _report(unit), selected=unit, json_mode=True)
            self.assertIsNone(late["report"])
            self.assertTrue(any("no report path" in note
                                for note in late.get("notes") or []))
            # report body is not read (marker after header never appears)
            _write_receipt(gov, extra="\nREPORT_BODY_MARKER\n")
            ok = lsb.build_status_brief(
                root, _report(unit), selected=unit, json_mode=True)
            self.assertEqual(ok["report"]["sha256"], "3a91" + "0" * 60)
            self.assertNotIn("REPORT_BODY_MARKER",
                             lsb.format_payload(ok, True))


class Python39Tests(unittest.TestCase):
    def test_brief_module_is_python39_compatible(self):
        source = (_INFRA_DIR / "loop_status_brief.py").read_text(
            encoding="utf-8")
        ast.parse(source, feature_version=(3, 9))
        self.assertIn("from __future__ import annotations", source)
        self.assertNotIn("verify_workflow", source)

    def test_modified_modules_have_no_main_entry(self):
        for name in ("loop_status_brief.py", "bootstrap_compact_index.py",
                     "index_status_view.py"):
            tree = ast.parse(
                (_INFRA_DIR / name).read_text(encoding="utf-8"))
            for node in tree.body:
                if isinstance(node, ast.If):
                    names = {sub.id for sub in ast.walk(node.test)
                             if isinstance(sub, ast.Name)}
                    consts = {sub.value for sub in ast.walk(node.test)
                              if isinstance(sub, ast.Constant)}
                    self.assertFalse("__name__" in names
                                     and "__main__" in consts, name)


if __name__ == "__main__":
    unittest.main()
