"""Tests for the D3 bootstrap compact active-unit index — FEAT-146 (0.104.0 D3).

Covers the active-unit definition union (flow non-terminal ∪ plan active ∪
session), row fields and byte-aware caps, ordering, pointer template,
untruncated 100% coverage, pending-verdict compression markers, staged
truncation disclosures (truncated/total/omitted/omitted_pending_verdict/
omitted_session_count/read_entry/progress_entry), session-first priority,
the 8,190 B payload / 8,192 B CRLF hard cap, minimal projection, text
≤40 lines, governance-missing, read-only determinism, active_index/index
ordering before loops, index status states (never build/refresh), and
Python 3.9 compatibility.

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_bootstrap_compact_index.py -q
    python -m unittest skills/software-project-governance/infra/tests/test_bootstrap_compact_index.py
"""

from __future__ import annotations

import ast
import hashlib
import io
import json
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
for _entry in (str(_HERE), str(_INFRA_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import bootstrap_aggregate as ba  # noqa: E402
import bootstrap_compact_index as bci  # noqa: E402
import index_status_view as isv  # noqa: E402

VOLATILE_KEYS = ("generated_at", "duration_ms")


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _unit(uid, *, task_id=None, status="active", gate="G6",
          gate_status="pending", phase="act", title="", goal="",
          acceptance="", blockers=None, deps=None, active_loop=True,
          history=None, tier="inner", parent=None, last_gate_result=None,
          loop_count=0):
    acceptance = acceptance or ("%s 验收" % uid)
    unit = {
        "acceptance": acceptance,
        "acceptance_command": None,
        "blockers": list(blockers or []),
        "delivery_contract_sha256": None,
        "delivery_goal": None,
        "dependencies": list(deps or []),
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
            "iteration_within_inner": 0, "last_gate_result": last_gate_result,
            "last_loop_type": None, "loop_count": loop_count,
            "pause_points_active": [],
        },
        "parent_unit_id": parent,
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
        "# 进度夹具项目",
        "",
        "## 项目配置",
        "",
        "- **项目名称**: 进度夹具项目",
        "- **项目目标**: 交付紧凑活跃索引",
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
                  plan=True):
    gov = root / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    if plan:
        rows = rows if rows is not None else [
            ("P1", "FEAT-300", "进行中任务", "🔄 进行中"),
            ("P2", "FEAT-301", "待办任务", "triaged"),
            ("P1", "FIX-400", "已完成任务", "✅ committed"),
        ]
        _write(gov / "plan-tracker.md", _plan_text(rows))
    units = units if units is not None else [_unit("U-ACT")]
    _write(gov / "flow-unit-runtime.json", json.dumps({
        "contract_source": "loop-runtime-contract-v2",
        "flow_units": units,
        "origin": "native-loop",
        "runtime_contract": "loop-runtime-contract/v2",
        "runtime_scope": "loop-engineering-runtime",
        "schema_version": "2.0",
        "workflow_model": "loop-engineering",
    }, ensure_ascii=False))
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


def _run_bootstrap(root, extra_args=()):
    args = ba.build_arg_parser().parse_args(
        ["--project-root", str(root), "--format", "json", *extra_args])
    buf = io.StringIO()
    with redirect_stdout(buf):
        ba.cmd_governance_bootstrap(args)
    return json.loads(buf.getvalue())


def _strip_volatile(payload):
    cleaned = dict(payload)
    for key in VOLATILE_KEYS:
        cleaned.pop(key, None)
    return cleaned


def _tree_state(root):
    state = {}
    for path in sorted(Path(root).rglob("*")):
        rel = path.relative_to(root).as_posix()
        st = path.stat()
        if path.is_dir():
            state[rel] = ("dir", None, st.st_mtime_ns)
        else:
            state[rel] = (
                "file", hashlib.sha256(path.read_bytes()).hexdigest(),
                st.st_mtime_ns)
    return state


def _entry(record, *, session=False, needs_verdict=False, waiting=None,
           open_children=None):
    return {
        "record": record,
        "plan_row": None,
        "waiting": list(waiting or []),
        "open_children": list(open_children or []),
        "flags": {"needs_verdict": needs_verdict},
        "session": session,
        "priority_rank": 9,
    }


def _section(items, **overrides):
    section = {
        "state": "ok",
        "definition": bci.DEFINITION,
        "total": len(items),
        "shown": len(items),
        "omitted": 0,
        "truncated": False,
        "compressed": False,
        "items": list(items),
        "pointer_template": bci.POINTER_TEMPLATE,
    }
    section.update(overrides)
    return section


class ActiveIndexProjectionTests(unittest.TestCase):
    def test_active_definition_union_and_pointer_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gov = _make_project(root, units=[
                _unit("U-ACT", status="active", gate_status="pending"),
                _unit("U-DONE", status="completed", gate_status="passed",
                      active_loop=False),
                _unit("FEAT-777", status="completed", gate_status="passed",
                      active_loop=False),
            ], rows=[
                ("P1", "FEAT-300", "进行中任务", "🔄 进行中"),
                ("P2", "FEAT-301", "待办任务", "triaged"),
                ("P1", "FIX-400", "已完成任务", "✅ committed"),
            ], session=["FEAT-777"])
            section = bci.active_index_section(root, gov)
        ids = [item["id"] for item in section["items"]]
        self.assertEqual(section["state"], "ok")
        self.assertEqual(section["total"], 4)  # U-ACT + FEAT-777 + 2 plan rows
        self.assertEqual(sorted(ids), ["FEAT-300", "FEAT-301", "FEAT-777", "U-ACT"])
        self.assertNotIn("U-DONE", ids)
        self.assertNotIn("FIX-400", ids)
        self.assertEqual(section["pointer_template"],
                         "loop status --unit <id> --json")
        # Design-review R0 P3: plan-only synthetic rows disclose that the
        # pointer template resolves flow-unit rows only.
        self.assertIn("plan-only rows", section["pointer_note"])
        self.assertEqual(section["shown"], section["total"])
        self.assertEqual(section["omitted"], 0)
        self.assertFalse(section["truncated"])
        self.assertFalse(section["compressed"])
        self.assertNotIn("read_entry", section)
        self.assertNotIn("progress_entry", section)
        # Session-bound row leads (D4 ordering).
        self.assertEqual(ids[0], "FEAT-777")
        self.assertTrue(section["items"][0].get("session"))
        # Synthetic plan-only row carries plan status and null gate/phase.
        plan_row = next(item for item in section["items"]
                        if item["id"] == "FEAT-301")
        self.assertEqual(plan_row["status"], "triaged")
        self.assertIsNone(plan_row["gate"])
        self.assertIsNone(plan_row["phase"])
        self.assertEqual(plan_row["blockers"], [])
        self.assertEqual(set(plan_row), {
            "id", "title", "status", "phase", "gate", "blockers"})

    def test_row_fields_byte_caps_and_blockers_more(self):
        record = {
            "id": "UNIT-" + "x" * 60,
            "task_id": "TASK-" + "y" * 60,
            "title": "标题" * 40,
            "runtime_status": "active-status-too-long-for-cap",
            "phase": "phase-name-too-long-for-cap",
            "gate_id": "G123456789",
            "gate_status": "unverified-status",
            "blockers": ["b1-" + "z" * 60, "b2-" + "z" * 60],
            "gate_history": [{"result": "NEEDS_CHANGE_LONG_RESULT"}],
            "_raw": None,
        }
        row = bci.row_from_entry(_entry(
            record, waiting=["w1-" + "w" * 60],
            open_children=["c1-" + "c" * 60]))
        self.assertLessEqual(len(row["id"].encode("utf-8")), bci.ID_LIMIT)
        self.assertLessEqual(len(row["task"].encode("utf-8")), bci.TASK_LIMIT)
        self.assertLessEqual(len(row["title"].encode("utf-8")), bci.TITLE_LIMIT)
        self.assertLessEqual(len(row["status"].encode("utf-8")),
                             bci.STATUS_LIMIT)
        self.assertLessEqual(len(row["phase"].encode("utf-8")),
                             bci.PHASE_LIMIT)
        self.assertLessEqual(len(row["gate"].encode("utf-8")), bci.GATE_LIMIT)
        self.assertLessEqual(len(row["verdict"].encode("utf-8")),
                             bci.VERDICT_LIMIT)
        self.assertTrue(row["id"].endswith("…"))
        self.assertEqual(len(row["blockers"]), bci.MAX_BLOCKERS)
        for blocker in row["blockers"]:
            self.assertLessEqual(len(blocker.encode("utf-8")),
                                 bci.BLOCKER_LIMIT)
        self.assertEqual(row["blockers_more"], 2)
        # task only appears when it differs from the flow_unit_id.
        same = dict(record, task_id=record["id"])
        row_same = bci.row_from_entry(_entry(same))
        self.assertNotIn("task", row_same)
        # last_gate_result is the verdict fallback when no history exists.
        raw = {"loop_state": {"last_gate_result": "APPROVED"}}
        fallback = bci.row_from_entry(_entry(dict(
            record, gate_history=[], _raw=raw)))
        self.assertEqual(fallback["verdict"], "APPROVED")

    def test_sort_session_verdict_priority_source_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gov = _make_project(root, units=[
                _unit("U-PLAIN", status="active", gate_status="pending"),
                _unit("U-VERDICT", status="active", gate_status="failed",
                      blockers=["blocked"]),
                _unit("U-SESSION", status="active", gate_status="pending"),
            ], rows=[
                ("P1", "FEAT-310", "P1 任务", "triaged"),
                ("P0", "FEAT-311", "P0 任务", "triaged"),
            ], session=["U-SESSION"])
            section = bci.active_index_section(root, gov)
        ids = [item["id"] for item in section["items"]]
        self.assertEqual(ids[0], "U-SESSION")
        self.assertEqual(ids[1], "U-VERDICT")
        self.assertEqual(ids[2], "FEAT-311")  # P0 before P1
        self.assertEqual(ids[3], "FEAT-310")
        self.assertEqual(ids[4], "U-PLAIN")

    def test_untruncated_coverage_is_100_percent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gov = _make_project(root, units=[_unit("U-1"), _unit("U-2")], rows=[
                ("P1", "FEAT-320", "任务一", "triaged"),
            ])
            section = bci.active_index_section(root, gov)
        self.assertEqual(section["total"], 3)
        self.assertEqual(section["shown"], len(section["items"]))
        self.assertEqual(section["shown"], section["total"])
        self.assertEqual(section["omitted"], 0)
        self.assertFalse(section["truncated"])

    def test_governance_missing_is_explicit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = _run_bootstrap(root)
            self.assertFalse((root / ".governance").exists())
        self.assertEqual(payload["schema"], "governance-bootstrap/4")
        self.assertEqual(payload["governance"]["present"], False)
        self.assertEqual(payload["governance"]["status"], "governance_missing")
        self.assertIn("治理目录缺失", payload["governance"]["message"])
        self.assertIn("维护工作区", payload["governance"]["remedy"])
        active = payload["active_index"]
        self.assertEqual(active["state"], "governance_missing")
        self.assertEqual(active["total"], 0)
        self.assertEqual(active["items"], [])
        self.assertEqual(payload["index"]["status"], "governance_missing")
        self.assertTrue(payload["index"]["degraded"])
        # next_actions keeps its original construction (no inserted hint).
        self.assertTrue(any("loop start" in action
                            for action in payload["next_actions"]))
        text = ba.format_text(payload)
        self.assertIn("governance: governance_missing", text)
        self.assertIn("remedy:", text)


class StagedBudgetTests(unittest.TestCase):
    def test_compress_needs_verdict_rows_marks_compact_compressed(self):
        session_verdict = {
            "id": "U-SV", "title": "会话待裁决", "status": "active",
            "phase": "act", "gate": "G6:failed", "blockers": ["b"],
            "verdict": "NEEDS_CHANGE", "session": True, "needs_verdict": True,
        }
        verdict = {
            "id": "U-V", "title": "待裁决", "status": "active",
            "phase": "act", "gate": "G6:failed", "blockers": ["b"],
            "verdict": "NEEDS_CHANGE", "needs_verdict": True,
        }
        plain = {"id": "U-P", "title": "普通", "status": "active",
                 "phase": "act", "gate": "G6:pending", "blockers": []}
        section = _section([session_verdict, verdict, plain])
        self.assertTrue(bci.compress_needs_verdict_rows(section))
        self.assertTrue(section["compressed"])
        self.assertEqual(section["items"][0], {
            "id": "U-SV", "title": "会话待裁决", "compact": True,
            "needs_verdict": True, "session": True})
        self.assertEqual(section["items"][1], {
            "id": "U-V", "title": "待裁决", "compact": True,
            "needs_verdict": True})
        self.assertEqual(section["items"][2], plain)

        fresh = json.loads(json.dumps([{
            "id": "U-SV", "title": "会话待裁决", "status": "active",
            "phase": "act", "gate": "G6:failed", "blockers": ["b"],
            "verdict": "NEEDS_CHANGE", "session": True,
            "needs_verdict": True,
        }, {
            "id": "U-V", "title": "待裁决", "status": "active",
            "phase": "act", "gate": "G6:failed", "blockers": ["b"],
            "verdict": "NEEDS_CHANGE", "needs_verdict": True,
        }, {
            "id": "U-P", "title": "普通", "status": "active",
            "phase": "act", "gate": "G6:pending", "blockers": [],
        }], ensure_ascii=False))
        payload = {"active_index": _section(fresh)}
        payload["padding"] = "x" * 400
        limit = bci.payload_bytes(payload) - 20
        bci.enforce_active_index_budget(payload, limit)
        self.assertTrue(payload["active_index"]["compressed"])
        self.assertTrue(any("active_index pending-verdict rows compressed "
                            "to id+title" in note
                            for note in payload.get("notes") or []))
        self.assertLessEqual(bci.payload_bytes(payload), limit)

    def test_truncate_plain_rows_discloses_omitted_and_entries(self):
        items = [
            {"id": "U-S", "title": "s", "status": "active", "phase": "act",
             "gate": "G6:pending", "blockers": [], "session": True},
            {"id": "U-V", "title": "v", "status": "active", "phase": "act",
             "gate": "G6:failed", "blockers": ["b"], "needs_verdict": True},
        ] + [
            {"id": "U-%02d" % i, "title": "t" * 30, "status": "active",
             "phase": "act", "gate": "G6:pending", "blockers": []}
            for i in range(20)
        ]
        payload = {"active_index": _section(items)}
        limit = bci.payload_bytes(payload) - 120
        bci.enforce_active_index_budget(payload, limit)
        section = payload["active_index"]
        self.assertLessEqual(bci.payload_bytes(payload), limit)
        self.assertTrue(section["truncated"])
        self.assertGreater(section["omitted"], 0)
        self.assertEqual(section["total"], len(items))
        self.assertEqual(section["shown"], len(section["items"]))
        self.assertEqual(section["omitted"] + section["shown"], len(items))
        self.assertEqual(section["read_entry"], "loop status --json")
        self.assertEqual(section["progress_entry"],
                         "governance-progress --format json")
        ids = [item["id"] for item in section["items"]]
        self.assertIn("U-S", ids)
        self.assertIn("U-V", ids)
        self.assertTrue(any("tail rows omitted" in note
                            for note in payload.get("notes") or []))

    def test_session_units_survive_verdict_truncation(self):
        items = [
            {"id": "U-S1", "title": "s1", "status": "active", "phase": "act",
             "gate": "G6:pending", "blockers": [], "session": True},
        ] + [
            {"id": "U-V%02d" % i, "title": "verdict " + "v" * 40,
             "status": "active", "phase": "act", "gate": "G6:failed",
             "blockers": ["b" * 20], "verdict": "NEEDS_CHANGE",
             "needs_verdict": True}
            for i in range(12)
        ]
        payload = {"active_index": _section(items)}
        compressed = json.loads(json.dumps(payload, ensure_ascii=False))
        bci.compress_needs_verdict_rows(compressed["active_index"])
        limit = bci.payload_bytes(compressed) - 80
        bci.enforce_active_index_budget(payload, limit)
        section = payload["active_index"]
        self.assertLessEqual(bci.payload_bytes(payload), limit)
        ids = [item["id"] for item in section["items"]]
        self.assertIn("U-S1", ids)
        self.assertTrue(section["truncated"])
        self.assertGreater(section.get("omitted_pending_verdict", 0), 0)
        self.assertEqual(section["read_entry"], "loop status --json")
        self.assertEqual(section["progress_entry"],
                         "governance-progress --format json")
        self.assertTrue(any("session units prioritized" in note
                            for note in payload.get("notes") or []))
        self.assertTrue(any(item.get("compact") for item in section["items"]))

    def test_extra_session_rows_omitted_session_count(self):
        items = [
            {"id": "U-S%02d" % i, "title": "session " + "s" * 60,
             "status": "active", "phase": "act", "gate": "G6:pending",
             "blockers": [], "session": True}
            for i in range(5)
        ]
        payload = {"active_index": _section(items)}
        one = {"active_index": _section([dict(items[0])])}
        limit = bci.payload_bytes(one) + 320
        bci.enforce_active_index_budget(payload, limit)
        section = payload["active_index"]
        self.assertLessEqual(bci.payload_bytes(payload), limit)
        ids = [item["id"] for item in section["items"]]
        self.assertEqual(ids[0], "U-S00")  # earliest session row kept
        self.assertLess(len(ids), 5)
        self.assertEqual(section["omitted_session_count"], 5 - len(ids))
        self.assertEqual(section["omitted"], 5 - len(ids))
        self.assertTrue(section["truncated"])
        self.assertTrue(any("extra session rows omitted" in note
                            for note in payload.get("notes") or []))

    def test_bootstrap_payload_hard_cap_8190_with_crlf(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            units = []
            rows = []
            for index in range(45):
                uid = "FEAT-%03d" % (500 + index)
                units.append(_unit(
                    uid, status="active", gate_status="pending",
                    title="长标题 " * 20, goal="目标" * 400,
                    acceptance="验收" * 200,
                    blockers=["阻塞" * 30]))
                rows.append(("P1", uid, "长标题 " * 10, "🔄 进行中"))
            _make_project(root, units=units, rows=rows, session=["FEAT-500"])
            payload = _run_bootstrap(root)
        self.assertEqual(payload["schema"], "governance-bootstrap/4")
        self.assertLessEqual(ba._payload_bytes(payload),
                             ba.PAYLOAD_BYTES_LIMIT)
        self.assertEqual(ba.PAYLOAD_BYTES_LIMIT, 8190)
        self.assertLessEqual(ba._payload_bytes(payload) + 2, 8192)
        # Compact serialization is the measured face (no whitespace).
        compact = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        self.assertEqual(len(compact.encode("utf-8")), ba._payload_bytes(payload))
        section = payload["active_index"]
        self.assertEqual(section["total"], 45)
        self.assertTrue(section["truncated"] or section["compressed"])
        self.assertTrue(section["items"])
        self.assertTrue(payload.get("notes"))

    def test_minimal_payload_keeps_summary_and_priority_rows(self):
        items = [
            {"id": "U-S", "title": "session", "status": "active",
             "phase": "act", "gate": "G6:pending", "blockers": [],
             "session": True},
            {"id": "U-V", "title": "verdict", "status": "active",
             "phase": "act", "gate": "G6:failed", "blockers": ["b"],
             "needs_verdict": True},
        ] + [
            {"id": "U-%02d" % i, "title": "t" * 50, "status": "active",
             "phase": "act", "gate": "G6:pending", "blockers": []}
            for i in range(40)
        ]
        payload = {
            "schema": "governance-bootstrap/4",
            "generated_at": "2026-12-31T00:00:00Z",
            "budget_ms": 3000, "profile": "standard",
            "resolve": {"resolved_root_ok": True,
                        "host_project_root": "C:\\proj"},
            "governance": {"present": True, "status": "ok"},
            "index": {"status": "missing", "degraded": True,
                      "index_used_for_data": False},
            "active_index": _section(items, omitted=5, truncated=True,
                                     omitted_pending_verdict=1,
                                     read_entry="loop status --json",
                                     progress_entry="governance-progress --format json"),
            "loops": {"state": "ready", "units": [{"x": "y" * 1000}]},
            "notes": ["note " + "n" * 200],
        }
        result = bci.minimal_payload(payload, 2500)
        self.assertLessEqual(bci.payload_bytes(result), 2500)
        self.assertTrue(result["truncated"])
        section = result["active_index"]
        self.assertEqual(section["total"], len(items))
        self.assertTrue(section["truncated"])
        self.assertIn("read_entry", section)
        self.assertIn("progress_entry", section)
        ids = [item["id"] for item in section["items"]]
        self.assertIn("U-S", ids)
        self.assertIn("U-V", ids)
        self.assertEqual(section["shown"], len(section["items"]))
        self.assertEqual(section["omitted"],
                         section["total"] - section["shown"])
        # A stricter limit still holds the hard promise.
        tighter = bci.minimal_payload(payload, 1200)
        self.assertLessEqual(bci.payload_bytes(tighter), 1200)

    def test_text_face_line_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            units = []
            rows = []
            for index in range(60):
                uid = "FEAT-%03d" % (600 + index)
                units.append(_unit(uid, status="active", gate_status="pending",
                                   goal="目标" * 60, acceptance="验收" * 60))
                rows.append(("P1", uid, "任务 %d" % index, "🔄 进行中"))
            _make_project(root, units=units, rows=rows, session=["FEAT-600"])
            payload = _run_bootstrap(root)
        text = ba.format_text(payload)
        lines = text.splitlines()
        self.assertLessEqual(len(lines), 40)
        self.assertTrue(any(line.startswith("active_index: total 60")
                            for line in lines))
        self.assertTrue(any("pointer: loop status --unit <id> --json" in line
                            for line in lines))
        self.assertTrue(any(line.startswith("index: ") for line in lines))


class ReadOnlyAndOrderingTests(unittest.TestCase):
    def test_bootstrap_is_read_only_and_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_project(root, units=[_unit("U-1"), _unit("U-2")],
                          session=["U-1"])
            before = _tree_state(root)
            first = _run_bootstrap(root)
            mid = _tree_state(root)
            second = _run_bootstrap(root)
            after = _tree_state(root)
        self.assertEqual(before, mid)
        self.assertEqual(mid, after)
        self.assertEqual(_strip_volatile(first), _strip_volatile(second))
        self.assertFalse(any(".index.sqlite" in key for key in after))

    def test_active_index_and_index_run_before_loops(self):
        import governance_readers
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_project(root)
            calls = []
            orig_active = ba.bootstrap_compact_index.active_index_section
            orig_index = ba.index_status_view.index_section
            orig_loop = governance_readers.loop_state

            def active(*args, **kwargs):
                calls.append("active_index")
                return orig_active(*args, **kwargs)

            def index(*args, **kwargs):
                calls.append("index")
                return orig_index(*args, **kwargs)

            def loop(*args, **kwargs):
                calls.append("loops")
                return orig_loop(*args, **kwargs)

            import resolve_entry
            import time
            with mock.patch.object(ba.bootstrap_compact_index,
                                   "active_index_section", active), \
                 mock.patch.object(ba.index_status_view, "index_section", index), \
                 mock.patch.object(governance_readers, "loop_state", loop):
                payload = ba._build_payload(
                    root, resolve_entry.resolve(root), 3000, "standard",
                    time.monotonic())
        self.assertEqual(calls[:3], ["active_index", "index", "loops"])
        self.assertIn("active_index", payload)
        self.assertIn("index", payload)

    def test_budget_zero_defers_active_index_and_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_project(root)
            payload = _run_bootstrap(root, ["--budget-ms", "0"])
        sections = [entry["section"] for entry in payload["deferred"]]
        self.assertEqual(sections[0], "active_index")
        self.assertIn("index", sections)
        self.assertNotIn("active_index", payload)
        self.assertNotIn("index", payload)
        self.assertIn("governance", payload)

    def test_no_index_build_or_refresh_and_status_states(self):
        fake = types.ModuleType("governance_index")

        def status_index(governance_root, budget_ms=0):
            return {
                "status": "stale", "index_exists": True,
                "pending_rebuild": False,
                "index_path": "C:\\proj\\.governance\\.index.sqlite",
                "governance_root": "C:\\proj\\.governance",
                "freshness": {"added_count": 1, "changed_count": 2,
                              "removed_count": 0},
                "capabilities": {"fts5": True, "wal_whitelisted": False,
                                 "sqlite_version": "3.50.4"},
            }

        def forbidden(*args, **kwargs):
            raise AssertionError("bootstrap must never build/refresh the index")

        fake.status_index = status_index
        fake.build_index = forbidden
        fake.refresh_index = forbidden
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_project(root)
            with mock.patch.dict(sys.modules, {"governance_index": fake}):
                payload = _run_bootstrap(root)
        index = payload["index"]
        self.assertEqual(index["status"], "stale")
        self.assertTrue(index["degraded"])
        self.assertFalse(index["index_used_for_data"])
        self.assertEqual(index["mode"], "read_only_status")
        self.assertEqual(index["data_source"], "source_projection")
        self.assertNotIn("index_path", index)
        self.assertNotIn("governance_root", index)
        serialized = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn(".index.sqlite", serialized)
        self.assertNotIn("C:\\\\proj", serialized)
        self.assertEqual(index["freshness"],
                         {"added_count": 1, "changed_count": 2,
                          "removed_count": 0})

    def test_unavailable_index_never_fails_bootstrap(self):
        fake = types.ModuleType("governance_index")

        def broken(*args, **kwargs):
            raise RuntimeError("cannot open C:\\proj\\.governance\\.index.sqlite")

        fake.status_index = broken
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_project(root)
            with mock.patch.dict(sys.modules, {"governance_index": fake}):
                payload = _run_bootstrap(root)
        self.assertEqual(payload["index"]["status"], "unavailable")
        self.assertTrue(payload["index"]["degraded"])
        self.assertNotIn("C:\\\\proj", json.dumps(payload, ensure_ascii=False))


class IndexStatusMappingTests(unittest.TestCase):
    STATUSES = (
        "missing", "fresh", "stale", "corrupt", "busy", "pending_rebuild",
        "wal_uncheckpointed", "readonly_unavailable", "schema_mismatch",
        "capability_mismatch", "governance_missing", "deferred", "unavailable",
        "unknown",
    )

    def test_status_vocabulary_and_path_sanitization(self):
        for status in self.STATUSES:
            with self.subTest(status=status):
                mapped = isv.map_index_status({
                    "status": status,
                    "index_exists": status not in ("missing", "governance_missing"),
                    "pending_rebuild": status == "pending_rebuild",
                    "index_path": "C:\\Users\\alice\\proj\\.governance\\.index.sqlite",
                    "governance_root": "C:\\Users\\alice\\proj\\.governance",
                    "error_detail": "C:\\Users\\alice\\proj\\.governance\\x",
                    "pending_marker": {"reason": "replace failed C:\\Users\\alice\\proj\\.governance\\x"},
                })
                self.assertEqual(mapped["status"], status)
                self.assertEqual(mapped["degraded"], status != "fresh")
                self.assertEqual(mapped["mode"], "read_only_status")
                self.assertEqual(mapped["data_source"], "source_projection")
                self.assertFalse(mapped["index_used_for_data"])
                self.assertNotIn("index_path", mapped)
                self.assertNotIn("governance_root", mapped)
                serialized = json.dumps(mapped, ensure_ascii=False)
                self.assertNotIn("C:\\\\Users", serialized)
                self.assertNotIn("alice", serialized)
                if status == "pending_rebuild":
                    self.assertIn("reason", mapped)
                if status in ("wal_uncheckpointed", "readonly_unavailable"):
                    self.assertIn("detail", mapped)
        self.assertEqual(isv.map_index_status({})["status"], "unknown")

    def test_index_section_budget_cap_and_exception_mapping(self):
        calls = []
        fake = types.ModuleType("governance_index")

        def status_index(governance_root, budget_ms=0):
            calls.append(budget_ms)
            return {"status": "fresh", "index_exists": True,
                    "pending_rebuild": False}

        fake.status_index = status_index
        with tempfile.TemporaryDirectory() as tmp:
            gov = Path(tmp) / ".governance"
            gov.mkdir()
            with mock.patch.dict(sys.modules, {"governance_index": fake}):
                fresh = isv.index_section(gov, 5000, max_budget_ms=500)
                capped = isv.index_section(gov, 100, max_budget_ms=500)
                d4 = isv.index_section(gov, 5000)
        self.assertEqual(fresh["status"], "fresh")
        self.assertFalse(fresh["degraded"])
        self.assertEqual(calls, [500, 100, 5000])
        self.assertEqual(capped["status"], "fresh")
        self.assertEqual(d4["status"], "fresh")

        broken = types.ModuleType("governance_index")

        def boom(*args, **kwargs):
            raise RuntimeError("boom C:\\Users\\alice\\proj")

        broken.status_index = boom
        with tempfile.TemporaryDirectory() as tmp:
            gov = Path(tmp) / ".governance"
            gov.mkdir()
            with mock.patch.dict(sys.modules, {"governance_index": broken}):
                unavailable = isv.index_section(gov, 500, max_budget_ms=500)
        self.assertEqual(unavailable["status"], "unavailable")
        self.assertTrue(unavailable["degraded"])
        self.assertNotIn("alice", json.dumps(unavailable, ensure_ascii=False))


class Python39AndModuleTests(unittest.TestCase):
    def test_new_modules_python39_compatible_stdlib_no_main(self):
        for name in ("index_status_view.py", "bootstrap_compact_index.py",
                     "loop_status_brief.py"):
            with self.subTest(module=name):
                source = (_INFRA_DIR / name).read_text(encoding="utf-8")
                tree = ast.parse(source, feature_version=(3, 9))
                self.assertIn("from __future__ import annotations", source)
                self.assertNotIn("itertools.pairwise", source)
                self.assertNotIn("zip(strict=", source)
                self.assertNotIn("Zip(strict=", source)
                for node in tree.body:
                    if isinstance(node, ast.If):
                        names = {sub.id for sub in ast.walk(node.test)
                                 if isinstance(sub, ast.Name)}
                        consts = {sub.value for sub in ast.walk(node.test)
                                  if isinstance(sub, ast.Constant)}
                        self.assertFalse("__name__" in names and "__main__" in consts)
                imported = set()
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            imported.add(alias.name.split(".")[0])
                    elif isinstance(node, ast.ImportFrom):
                        imported.add((node.module or "").split(".")[0])
                self.assertNotIn("verify_workflow", imported)

    def test_new_test_modules_python39_parseable(self):
        for name in ("test_bootstrap_compact_index.py",
                     "test_loop_status_brief.py", "test_windows_d3.py"):
            source = (_HERE / name).read_text(encoding="utf-8")
            ast.parse(source, feature_version=(3, 9))
            for node in ast.walk(ast.parse(source)):
                if (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "write_text"):
                    for keyword in node.keywords:
                        self.assertNotEqual(keyword.arg, "newline", name)


if __name__ == "__main__":
    unittest.main()
