"""FEAT-155 / D13 — read-only handoff export package tests.

Covers export structure (active units, root contracts, pending decisions,
recent decisions, checksum list), §4.2 line-text and whole-file fingerprints,
verification after ledger appends and archive relocation, tamper/missing
mismatch reporting, zero writes to the source directory, determinism,
governance-missing handling, CLI contract and Python 3.9 compatibility.

Run:
    python -m unittest test_handoff_export -v
"""

from __future__ import annotations

import ast
import copy
import hashlib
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
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import handoff_export as he  # noqa: E402

CLI = _INFRA_DIR / "verify_workflow.py"


def _write(path, text, newline="\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline=newline) as handle:
        handle.write(text)


def _chain_events(events):
    """Add seq/prev_hash/hash so events.jsonl satisfies the writer chain."""
    previous = "0" * 64
    chained = []
    for seq, event in enumerate(events, 1):
        item = dict(event)
        item.pop("hash", None)
        item["seq"] = seq
        item["prev_hash"] = previous
        body = json.dumps(
            item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        item["hash"] = hashlib.sha256(body.encode("utf-8")).hexdigest()
        previous = item["hash"]
        chained.append(item)
    return chained


def _unit(uid, *, status="active", gate="G6", gate_status="pending",
          phase="plan", title="", goal="", acceptance="", blockers=None,
          contract=True, history=None):
    acceptance = acceptance or ("%s 验收" % uid)
    unit = {
        "flow_unit_id": uid,
        "task_id": uid,
        "title": title or ("%s 标题" % uid),
        "runtime_status": status,
        "goal": goal or ("%s 目标" % uid),
        "acceptance": acceptance,
        "blockers": list(blockers or []),
        "dependencies": [],
        "parent_unit_id": None,
        "previous_unit_id": None,
        "gate_state": {
            "gate_id": gate,
            "status": gate_status,
            "evidence_refs": [],
            "last_result": None,
        },
        "loop_state": {
            "active_loop": status == "active",
            "active_loop_tier": "inner",
            "agent_phase": phase,
            "return_to": [],
            "fuse": {"max_rounds": 5, "tripped": False},
        },
        "gate_history": list(history or []),
    }
    if contract:
        unit["root_contract"] = {
            "unit": uid,
            "intent": "%s 意图" % uid,
            "acceptance": acceptance,
            "authority": "未指定",
            "source": "change-triage/%s:user-named" % uid,
            "criteria": {"acceptance": acceptance},
        }
    return unit


PLAN_TEXT = """# Handoff 夹具

## 项目配置

- **项目名称**: 交接导出夹具
- **项目目标**: 验证只读交接导出包
- **Profile**: standard
- **工作流版本**: 0.105.0

## 优先级一览

| 优先级 | ID | 事项 | 需求来源 | 目标版本 | 验收要求 | 状态 |
|--------|----|------|----------|----------|----------|------|
| P1 | FEAT-100 | 活跃单元甲 | TRIAGE | 0.105.0 | 验收甲 | 🔄 进行中 |
| P1 | FEAT-101 | 活跃单元乙 | TRIAGE | 0.105.0 | 验收乙 | triaged |
| P1 | FIX-200 | 已完成单元 | TRIAGE | 0.105.0 | 验收丙 | ✅ committed |
"""

DECISION_TEXT = """# 当前项目决策记录

| 编号 | 日期 | 主题 | 背景 | 决策内容 | 备选方案 | 选择原因 | 影响范围 | 决策人 | 关联任务 | 后续动作 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| DEC-100 | 2026-12-30 | 旧决定 | 背景100 | 决定内容100 | 无 | 原因100 | 范围100 | Coordinator | FEAT-100 | 无 |
| DEC-101 | 2026-12-31 | 新决定 | 背景101 | 决定内容101 | 无 | 原因101 | 范围101 | Coordinator | FEAT-101 | 无 |
"""

EVIDENCE_TEXT = """# 证据记录

| 编号 | 关联任务 | 证据类型 | 日期 | 证据说明 | 摘要 | 待办事项 | 关联门 | 结论 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| EVD-200 | FEAT-100 | 证据 | 2026-12-31 | 正文外置 materials/FEAT-100/artifacts/evidence.json | 外置正文证据 | 无 | G6 | 通过 | 无 |
"""


def _make_project(root, *, decision_newline="\n"):
    gov = root / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    _write(gov / "plan-tracker.md", PLAN_TEXT)
    _write(gov / "decision-log.md", DECISION_TEXT,
           newline=decision_newline)
    _write(gov / "evidence-log.md", EVIDENCE_TEXT)
    _write(gov / "agent-locks.json", json.dumps({
        "active_tasks": {}, "file_locks": {}}, ensure_ascii=False))
    _write(gov / "flow-unit-runtime.json", json.dumps({
        "schema_version": "2.0",
        "workflow_model": "loop-engineering",
        "flow_units": [
            _unit("FEAT-100", blockers=["等待复核"]),
            _unit("FEAT-101", status="dormant",
                  history=[{"result": "NEEDS_CHANGE", "gate": "G6"}]),
            _unit("FEAT-102", status="dormant", gate_status="failed",
                  contract=False),
            _unit("FIX-200", status="completed", gate_status="passed",
                  phase="reflect"),
        ],
    }, ensure_ascii=False, indent=1) + "\n")
    _write(gov / "pending-questions.json", json.dumps({
        "schema": "pending-questions/1",
        "items": [
            {
                "id": "Q-0001",
                "state": "asked",
                "blocking": True,
                "awaiting_result": False,
                "registered_at": "2026-12-31T00:00:00+00:00",
                "last_asked_at": "2026-12-31T00:01:00+00:00",
                "last_result": "asked",
                "questions": [{
                    "header": "发布授权",
                    "question": "是否发布 0.105.0？",
                }],
            },
            {
                "id": "Q-0002",
                "state": "answered",
                "blocking": False,
                "awaiting_result": False,
                "questions": [{
                    "header": "旧问题",
                    "question": "已经回答",
                }],
            },
        ],
    }, ensure_ascii=False, separators=(",", ":")) + "\n")
    report_text = "# REVIEW-FEAT-100-R0\n\nAPPROVED\n"
    _write(gov / "materials/FEAT-100/review-R0.md", report_text)
    _write(gov / "materials/FEAT-100/artifacts/evidence.json",
           '{"evidence":"ok"}\n')
    events = _chain_events([
        {
            "event_id": "evt-1",
            "kind": "review_recorded",
            "actor": "review_record",
            "payload": {
                "task_id": "FEAT-100",
                "report_path": ".governance/materials/FEAT-100/review-R0.md",
                "review_id": "REVIEW-FEAT-100-R0",
                "verdict": "APPROVED",
            },
        },
        {
            "event_id": "evt-2",
            "kind": "recheck_obligation_registered",
            "payload": {
                "task_id": "FEAT-100",
                "obligation_id": "RECHECK-FEAT-100-R1",
                "created_by": "REVIEW-FEAT-100-R0",
                "prev_report": ".governance/materials/FEAT-100/review-R0.md",
            },
        },
        {
            "event_id": "evt-3",
            "kind": "recheck_obligation_registered",
            "payload": {
                "task_id": "FIX-200",
                "obligation_id": "RECHECK-FIX-200-R1",
                "created_by": "REVIEW-FIX-200-R0",
            },
        },
        {
            "event_id": "evt-4",
            "kind": "recheck_obligation_cleared",
            "payload": {
                "task_id": "FIX-200",
                "obligation_id": "RECHECK-FIX-200-R1",
            },
        },
    ])
    _write(gov / "authority-ledger/events.jsonl",
           "".join(json.dumps(event, ensure_ascii=False,
                              separators=(",", ":")) + "\n"
                   for event in events))
    return gov


def _tree_snapshot(root):
    state = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        stat = path.stat()
        if path.is_dir():
            state[rel] = ("dir", None, stat.st_mtime_ns)
        else:
            state[rel] = (
                "file", hashlib.sha256(path.read_bytes()).hexdigest(),
                stat.st_mtime_ns)
    return state


def _line_hash(line):
    return hashlib.sha256(line.encode("utf-8")).hexdigest()


def _run_cli(args, cwd):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("GOVERNANCE_ENFORCEMENT", None)
    return subprocess.run(
        [sys.executable, "-B", "-I", str(CLI)] + list(args),
        cwd=str(cwd), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120, check=False)


class HandoffExportTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="spg-handoff-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "handoff project"
        self.root.mkdir(parents=True)
        self.gov = _make_project(self.root)

    def _export(self, limit=10):
        return he.build_export_payload(self.root, self.gov,
                                       recent_decisions=limit)

    def _verify(self, package, raw=None):
        if raw is None:
            raw = he.canonical_package_bytes(package)
        return he.verify_package(
            json.loads(raw.decode("utf-8")), self.gov, raw_bytes=raw)

    # ── export structure and fingerprints ──────────────────────────────

    def test_export_structure_is_complete_and_uses_shared_definitions(self):
        payload = self._export()
        self.assertEqual(payload["schema"], "governance-handoff/1")
        self.assertEqual(payload["status"], "ok")
        self.assertIn("not a backup", payload["authority"])
        self.assertIn("active_unit_definition", payload["caliber"])

        active_ids = [item["id"] for item in payload["active_units"]["items"]]
        self.assertEqual(set(active_ids), {"FEAT-100", "FEAT-101", "FEAT-102"})
        self.assertEqual(payload["active_units"]["total"], 3)
        for item in payload["active_units"]["items"]:
            self.assertIn("reference", item)
            self.assertEqual(
                len(item["reference"]["line_text_sha256"]), 64)

        roots = payload["root_contracts"]
        self.assertEqual(roots["total"], 2)
        self.assertEqual(roots["missing_unit_ids"], ["FEAT-102"])
        root_by_unit = {item["unit_id"]: item for item in roots["items"]}
        self.assertEqual(root_by_unit["FEAT-100"]["intent"], "FEAT-100 意图")
        self.assertEqual(
            root_by_unit["FEAT-100"]["acceptance"], "FEAT-100 验收")

        pending = payload["pending_decisions"]
        kinds = {item["kind"]: item for item in pending["items"]}
        self.assertEqual(pending["by_kind"], {
            "blocked": 1, "question": 1, "recheck_obligation": 1,
            "review": 1, "verdict": 1})
        self.assertEqual(kinds["question"]["id"], "Q-0001")
        self.assertEqual(kinds["question"]["state"], "asked")
        self.assertTrue(kinds["question"]["blocking"])
        self.assertEqual(kinds["question"]["headers"], ["发布授权"])
        self.assertIn("0.105.0", kinds["question"]["prompt"])
        self.assertEqual(kinds["recheck_obligation"]["id"],
                         "RECHECK-FEAT-100-R1")
        self.assertNotIn(
            "RECHECK-FIX-200-R1",
            [item["id"] for item in pending["items"]])
        self.assertEqual(kinds["blocked"]["id"], "FEAT-100")
        self.assertEqual(kinds["review"]["id"], "FEAT-101")
        self.assertEqual(kinds["verdict"]["id"], "FEAT-102")
        for item in pending["items"]:
            self.assertIn("reference", item)
            self.assertIn("line_text_sha256", item["reference"])

        recent = payload["recent_decisions"]
        self.assertEqual(recent["total_available"], 2)
        self.assertEqual([item["id"] for item in recent["items"]],
                         ["DEC-101", "DEC-100"])
        self.assertEqual(recent["items"][0]["date"], "2026-12-31")
        self.assertEqual(recent["items"][0]["path"], "decision-log.md")
        self.assertTrue(recent["items"][0]["summary"].startswith("DEC-101"))

        immutable = payload["immutable_objects"]
        by_path = {item["path"]: item for item in immutable["items"]}
        self.assertIn("materials/FEAT-100/review-R0.md", by_path)
        self.assertIn("materials/FEAT-100/artifacts/evidence.json", by_path)
        self.assertEqual(by_path["materials/FEAT-100/review-R0.md"]["role"],
                         "review_report")
        self.assertEqual(
            by_path["materials/FEAT-100/artifacts/evidence.json"]["role"],
            "external_body")

        checksums = payload["checksums"]
        self.assertEqual(checksums["schema"], "handoff-checksums/1")
        self.assertEqual(checksums["counts"]["records"], 12)
        self.assertEqual(checksums["counts"]["objects"], 2)
        self.assertEqual(len(checksums["references"]), 12)
        self.assertEqual(len(checksums["objects"]), 2)
        self.assertIn("package", checksums)
        self.assertEqual(checksums["package"]["kind"], "object")
        self.assertEqual(checksums["package"]["file_sha256"],
                         payload["package_sha256"])

    def test_line_text_and_whole_file_fingerprints_are_correct(self):
        payload = self._export()
        decision_lines = (self.gov / "decision-log.md").read_text(
            encoding="utf-8").split("\n")
        dec101 = next(line for line in decision_lines
                      if line.startswith("| DEC-101 |"))
        recent = [item for item in payload["recent_decisions"]["items"]
                  if item["id"] == "DEC-101"][0]
        self.assertEqual(recent["line_text_sha256"], _line_hash(dec101))
        self.assertEqual(recent["reference"]["target"], "DEC-101")
        self.assertEqual(recent["reference"]["kind"], "numbered")
        self.assertEqual(recent["reference"]["line_text_sha256"],
                         _line_hash(dec101))

        plan_lines = (self.gov / "plan-tracker.md").read_text(
            encoding="utf-8").split("\n")
        feat100 = next(line for line in plan_lines
                       if line.startswith("| P1 | FEAT-100 |"))
        unit = [item for item in payload["active_units"]["items"]
                if item["id"] == "FEAT-100"][0]
        self.assertEqual(unit["reference"]["kind"], "numbered")
        self.assertEqual(unit["reference"]["target"], "FEAT-100")
        self.assertEqual(unit["reference"]["line_text_sha256"],
                         _line_hash(feat100))

        runtime_lines = (self.gov / "flow-unit-runtime.json").read_text(
            encoding="utf-8").split("\n")
        feat102 = next(line for line in runtime_lines
                       if '"flow_unit_id": "FEAT-102"' in line)
        unit102 = [item for item in payload["active_units"]["items"]
                   if item["id"] == "FEAT-102"][0]
        self.assertEqual(unit102["reference"]["kind"], "unnumbered")
        self.assertEqual(unit102["reference"]["path"],
                         "flow-unit-runtime.json")
        self.assertEqual(unit102["reference"]["line_text_sha256"],
                         _line_hash(feat102))

        report_path = self.gov / "materials/FEAT-100/review-R0.md"
        report_sha = hashlib.sha256(report_path.read_bytes()).hexdigest()
        obj = [item for item in payload["immutable_objects"]["items"]
               if item["path"] == "materials/FEAT-100/review-R0.md"][0]
        self.assertEqual(obj["file_sha256"], report_sha)
        self.assertEqual(obj["reference"]["kind"], "object")
        artifact_path = self.gov / "materials/FEAT-100/artifacts/evidence.json"
        artifact_sha = hashlib.sha256(artifact_path.read_bytes()).hexdigest()
        artifact = [item for item in payload["immutable_objects"]["items"]
                    if item["path"] ==
                    "materials/FEAT-100/artifacts/evidence.json"][0]
        self.assertEqual(artifact["file_sha256"], artifact_sha)

        self.assertEqual(payload["package_sha256"],
                         he.compute_package_sha256(payload))
        self.assertEqual(len(payload["package_sha256"]), 64)
        report = self._verify(payload)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["counts"]["records_checked"], 12)
        self.assertEqual(report["counts"]["records_passed"], 12)
        self.assertEqual(report["counts"]["objects_checked"], 2)
        self.assertEqual(report["counts"]["objects_passed"], 2)
        self.assertEqual(report["mismatches"], [])
        self.assertEqual(report["missing"], [])
        self.assertTrue(report["checksum_manifest"]["ok"])
        self.assertEqual(
            report["package_file_sha256"],
            hashlib.sha256(he.canonical_package_bytes(payload)).hexdigest())

    # ── append / archive relocation survival ───────────────────────────

    def test_verify_passes_after_ledger_append_line_shift_and_archive_move(self):
        payload = self._export()
        raw = he.canonical_package_bytes(payload)

        # Append new rows to the hot ledgers (real append operation).
        with (self.gov / "decision-log.md").open(
                "a", encoding="utf-8", newline="\n") as handle:
            handle.write(
                "| DEC-102 | 2026-12-31 | 追加决定 | 背景102 | 决定内容102 | "
                "无 | 原因102 | 范围102 | Coordinator | FEAT-102 | 无 |\n")
        with (self.gov / "evidence-log.md").open(
                "a", encoding="utf-8", newline="\n") as handle:
            handle.write(
                "| EVD-201 | FEAT-101 | 证据 | 2026-12-31 | 追加证据 | 摘要 | "
                "无 | G6 | 通过 | 无 |\n")
        with (self.gov / "plan-tracker.md").open(
                "a", encoding="utf-8", newline="\n") as handle:
            handle.write(
                "| P2 | FEAT-103 | 追加任务 | TRIAGE | 0.105.0 | 验收 | "
                "triaged |\n")
        # Also shift DEC line numbers with an inserted row (hints only).
        decision_text = (self.gov / "decision-log.md").read_text(
            encoding="utf-8")
        marker = "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
        self.assertIn(marker, decision_text)
        decision_text = decision_text.replace(
            marker,
            marker + "| DEC-099 | 2026-12-29 | 插入决定 | 背景099 | 决定099 | "
            "无 | 原因099 | 范围099 | Coordinator | FEAT-100 | 无 |\n",
            1)
        _write(self.gov / "decision-log.md", decision_text)

        report = self._verify(payload, raw)
        self.assertEqual(report["status"], "ok", report["mismatches"])
        self.assertEqual(report["counts"]["records_failed"], 0)

        # Archive relocation: move DEC-101 and FEAT-100 rows byte-identically
        # to archive files (paths and line numbers both change).
        lines = (self.gov / "decision-log.md").read_text(
            encoding="utf-8").split("\n")
        dec101_line = next(line for line in lines
                           if line.startswith("| DEC-101 |"))
        lines = [line for line in lines if line != dec101_line]
        _write(self.gov / "decision-log.md", "\n".join(lines))
        _write(self.gov / "archive/decisions/decisions-2026.md",
               "# 归档决定\n\n"
               "| 编号 | 日期 | 主题 | 背景 | 决策内容 | 备选方案 | 选择原因 | "
               "影响范围 | 决策人 | 关联任务 | 后续动作 |\n"
               "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
               + dec101_line + "\n")

        plan_lines = (self.gov / "plan-tracker.md").read_text(
            encoding="utf-8").split("\n")
        feat100_line = next(line for line in plan_lines
                            if line.startswith("| P1 | FEAT-100 |"))
        plan_lines = [line for line in plan_lines if line != feat100_line]
        _write(self.gov / "plan-tracker.md", "\n".join(plan_lines))
        _write(self.gov / "archive/tasks/archived-2026.md",
               "# 归档任务\n\n"
               "| 优先级 | ID | 事项 | 需求来源 | 目标版本 | 验收要求 | 状态 |\n"
               "|--------|----|------|----------|----------|----------|------|\n"
               + feat100_line + "\n")

        moved = self._verify(payload, raw)
        self.assertEqual(moved["status"], "ok", moved["mismatches"])
        self.assertEqual(moved["counts"]["records_passed"], 12)
        self.assertEqual(moved["missing"], [])

    # ── mismatch reporting ─────────────────────────────────────────────

    def test_verify_reports_line_tamper_and_missing_id(self):
        payload = self._export()
        raw = he.canonical_package_bytes(payload)
        decision_path = self.gov / "decision-log.md"
        text = decision_path.read_text(encoding="utf-8")
        decision_path.write_text(
            text.replace("决定内容101", "决定内容101-已改"),
            encoding="utf-8", newline="\n")
        report = self._verify(payload, raw)
        self.assertEqual(report["status"], "mismatch")
        reasons = {
            (item.get("key"), item.get("reason"))
            for item in report["mismatches"]
        }
        self.assertIn(("DEC-101", "row_sha256_mismatch"), reasons)
        self.assertTrue(report["checksum_manifest"]["ok"])

        # Missing numbered id: delete the FEAT-100 plan row.
        plan_path = self.gov / "plan-tracker.md"
        plan_lines = plan_path.read_text(encoding="utf-8").split("\n")
        plan_lines = [line for line in plan_lines
                      if not line.startswith("| P1 | FEAT-100 |")]
        _write(plan_path, "\n".join(plan_lines))
        report2 = self._verify(payload, raw)
        self.assertEqual(report2["status"], "mismatch")
        missing = {(item.get("target"), item.get("reason"))
                   for item in report2["missing"]}
        self.assertIn(("FEAT-100", "id_not_found"), missing)

    def test_verify_reports_fingerprint_and_manifest_mismatch(self):
        payload = self._export()
        # Tamper only the checksum manifest: manifest consistency + source
        # validation both catch it.
        tampered = copy.deepcopy(payload)
        target = next(
            entry for entry in tampered["checksums"]["references"]
            if entry["section"] == "recent_decisions"
            and entry["key"] == "DEC-100")
        target["line_text_sha256"] = "0" * 64
        report = self._verify(tampered)
        self.assertEqual(report["status"], "mismatch")
        manifest_kinds = {issue["kind"]
                          for issue in report["checksum_manifest"]["issues"]}
        self.assertIn("manifest_reference_mismatch", manifest_kinds)
        reasons = [item["reason"] for item in report["mismatches"]]
        self.assertIn("row_sha256_mismatch", reasons)

        # Tamper both the record reference and the manifest entry so the
        # manifest is internally consistent: the source fingerprint catches it.
        consistent = copy.deepcopy(payload)
        for item in consistent["recent_decisions"]["items"]:
            if item["id"] == "DEC-100":
                item["reference"]["line_text_sha256"] = "1" * 64
                item["line_text_sha256"] = "1" * 64
        for entry in consistent["checksums"]["references"]:
            if entry["section"] == "recent_decisions" and entry["key"] == "DEC-100":
                entry["line_text_sha256"] = "1" * 64
        # Recompute the package self digest after the deliberate package edit.
        consistent.pop("package_sha256", None)
        consistent["checksums"].pop("package", None)
        digest = he.compute_package_sha256(consistent)
        consistent["checksums"]["package"] = {
            "kind": "object", "target": "export_package", "path": None,
            "file_sha256": digest, "hash_scope": he.PACKAGE_SELF_SCOPE}
        consistent["package_sha256"] = digest
        report2 = self._verify(consistent)
        self.assertEqual(report2["status"], "mismatch")
        self.assertTrue(report2["checksum_manifest"]["ok"])
        reasons2 = {
            (item.get("key"), item.get("reason"))
            for item in report2["mismatches"]
        }
        self.assertIn(("DEC-100", "row_sha256_mismatch"), reasons2)

    def test_verify_reports_immutable_object_tamper_and_missing(self):
        payload = self._export()
        raw = he.canonical_package_bytes(payload)
        report_path = self.gov / "materials/FEAT-100/review-R0.md"
        report_path.write_text("# tampered report\n", encoding="utf-8")
        report = self._verify(payload, raw)
        self.assertEqual(report["status"], "mismatch")
        reasons = {
            (item.get("path"), item.get("reason"))
            for item in report["mismatches"]
        }
        self.assertIn(
            ("materials/FEAT-100/review-R0.md", "object_hash_mismatch"),
            reasons)

        artifact_path = self.gov / "materials/FEAT-100/artifacts/evidence.json"
        artifact_path.unlink()
        report2 = self._verify(payload, raw)
        reasons2 = {
            (item.get("path"), item.get("reason"))
            for item in report2["missing"]
        }
        self.assertIn(
            ("materials/FEAT-100/artifacts/evidence.json",
             "object_missing"), reasons2)

    def test_verify_package_self_digest_detects_tampering(self):
        payload = self._export()
        tampered = copy.deepcopy(payload)
        tampered["active_units"]["items"][0]["title"] = "tampered title"
        report = self._verify(tampered)
        self.assertEqual(report["status"], "mismatch")
        reasons = {(item.get("key"), item.get("reason"))
                   for item in report["mismatches"]}
        self.assertIn(("package_sha256", "package_sha256_mismatch"), reasons)

    # ── zero writes / output boundary / determinism / CLI ──────────────

    def test_zero_write_export_and_verify_with_external_output(self):
        before = _tree_snapshot(self.root)
        with tempfile.TemporaryDirectory(prefix="spg-handoff-out-") as out_dir:
            output = Path(out_dir) / "handoff package.json"
            export = _run_cli([
                "--project-root", str(self.root), "handoff-export",
                "--recent-decisions", "2", "--output", str(output)],
                out_dir)
            self.assertEqual(export.returncode, 0, export.stderr)
            receipt = json.loads(export.stdout)
            self.assertEqual(receipt["schema"], "governance-handoff-write/1")
            self.assertEqual(receipt["status"], "ok")
            self.assertTrue(output.is_file())
            self.assertEqual(
                receipt["package_sha256"],
                json.loads(output.read_text(encoding="utf-8"))["package_sha256"])
            verify = _run_cli([
                "--project-root", str(self.root), "handoff-export",
                "--verify", str(output)], out_dir)
            self.assertEqual(verify.returncode, 0, verify.stderr)
            report = json.loads(verify.stdout)
            self.assertEqual(report["schema"], "governance-handoff-verify/1")
            self.assertEqual(report["status"], "ok")
            self.assertFalse(report["checksum_manifest"]["issues"])
        after = _tree_snapshot(self.root)
        self.assertEqual(before, after)
        gov = self.root / ".governance"
        self.assertFalse((gov / ".index.sqlite").exists())
        self.assertFalse((gov / ".index.lock").exists())

    def test_output_inside_governance_source_is_rejected(self):
        before = _tree_snapshot(self.root)
        target = self.gov / "handoff.json"
        with tempfile.TemporaryDirectory() as cwd:
            proc = _run_cli([
                "--project-root", str(self.root), "handoff-export",
                "--output", str(target)], cwd)
        self.assertEqual(proc.returncode, 2)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "output_path_rejected")
        self.assertFalse(target.exists())
        self.assertEqual(before, _tree_snapshot(self.root))

    def test_determinism_and_cli_stdout_matches_output_file(self):
        first = self._export(3)
        second = self._export(3)
        self.assertEqual(he.canonical_package_bytes(first),
                         he.canonical_package_bytes(second))
        self.assertNotIn(str(self.root), he.canonical_json(first))
        with tempfile.TemporaryDirectory() as cwd:
            stdout_proc = _run_cli([
                "--project-root", str(self.root), "handoff-export",
                "--recent-decisions", "3"], cwd)
            self.assertEqual(stdout_proc.returncode, 0, stdout_proc.stderr)
            from_stdout = json.loads(stdout_proc.stdout)
            self.assertEqual(from_stdout, first)
            out_a = Path(cwd) / "a.json"
            out_b = Path(cwd) / "b.json"
            for target in (out_a, out_b):
                proc = _run_cli([
                    "--project-root", str(self.root), "handoff-export",
                    "--recent-decisions", "3", "--output", str(target)], cwd)
                self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(out_a.read_bytes(), out_b.read_bytes())
            self.assertEqual(out_a.read_bytes(),
                             he.canonical_package_bytes(first))

    def test_verify_cli_exit_codes_and_invalid_package(self):
        payload = self._export()
        with tempfile.TemporaryDirectory() as td:
            package = Path(td) / "pkg.json"
            package.write_bytes(he.canonical_package_bytes(payload))
            ok = _run_cli([
                "--project-root", str(self.root), "handoff-export",
                "--verify", str(package)], td)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertEqual(json.loads(ok.stdout)["status"], "ok")

            tampered = copy.deepcopy(payload)
            tampered["recent_decisions"]["items"][0]["summary"] = "改过"
            package.write_bytes(he.canonical_package_bytes(tampered))
            bad = _run_cli([
                "--project-root", str(self.root), "handoff-export",
                "--verify", str(package)], td)
            self.assertEqual(bad.returncode, 2)
            report = json.loads(bad.stdout)
            self.assertEqual(report["status"], "mismatch")
            self.assertTrue(report["mismatches"])

            package.write_text("{not json", encoding="utf-8")
            invalid = _run_cli([
                "--project-root", str(self.root), "handoff-export",
                "--verify", str(package)], td)
            self.assertEqual(invalid.returncode, 2)
            self.assertEqual(
                json.loads(invalid.stdout)["status"], "invalid_package")

            missing = _run_cli([
                "--project-root", str(self.root), "handoff-export",
                "--verify", str(Path(td) / "absent.json")], td)
            self.assertEqual(missing.returncode, 2)
            self.assertEqual(
                json.loads(missing.stdout)["status"], "invalid_package")

    def test_missing_governance_returns_structured_status(self):
        empty_root = Path(self._tmp.name) / "empty"
        empty_root.mkdir()
        payload = he.build_export_payload(empty_root)
        self.assertEqual(payload["status"], "governance_missing")
        self.assertIn("治理目录缺失", payload["message"])
        self.assertIn("只读导出包", payload["remedy"])
        self.assertEqual(payload["active_units"]["items"], [])
        self.assertTrue(payload["package_sha256"])

        # Verify against a missing governance root: not a silent pass.
        valid = self._export()
        moved_gov = Path(self._tmp.name) / "moved-gov"
        shutil.move(str(self.root / ".governance"), str(moved_gov))
        report = he.verify_package(valid, self.root / ".governance")
        self.assertEqual(report["status"], "governance_missing")

        with tempfile.TemporaryDirectory() as td:
            package = Path(td) / "pkg.json"
            package.write_bytes(he.canonical_package_bytes(valid))
            proc = _run_cli([
                "--project-root", str(empty_root), "handoff-export",
                "--verify", str(package)], td)
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(
                json.loads(proc.stdout)["status"], "governance_missing")
            export_missing = _run_cli([
                "--project-root", str(empty_root), "handoff-export"], td)
            self.assertEqual(export_missing.returncode, 0)
            self.assertEqual(
                json.loads(export_missing.stdout)["status"],
                "governance_missing")

    def test_crlf_ledger_lines_are_fingerprinted_after_lf_normalization(self):
        root = Path(self._tmp.name) / "crlf project"
        root.mkdir()
        gov = _make_project(root, decision_newline="\r\n")
        payload = he.build_export_payload(root, gov, recent_decisions=2)
        raw = (gov / "decision-log.md").read_bytes()
        text = raw.decode("utf-8").replace("\r\n", "\n")
        dec101 = next(line for line in text.split("\n")
                      if line.startswith("| DEC-101 |"))
        item = [i for i in payload["recent_decisions"]["items"]
                if i["id"] == "DEC-101"][0]
        self.assertEqual(item["line_text_sha256"], _line_hash(dec101))
        report = he.verify_package(payload, gov)
        self.assertEqual(report["status"], "ok", report["mismatches"])

    # ── R0 review fixes: missing references, status, integrity, objects ──

    def _write_locks(self, active_tasks):
        _write(self.gov / "agent-locks.json", json.dumps({
            "active_tasks": active_tasks,
            "file_locks": {},
        }, ensure_ascii=False, indent=1) + "\n")

    def _rewrite_events(self, mutate):
        lines = (self.gov / "authority-ledger/events.jsonl").read_text(
            encoding="utf-8").split("\n")
        events = [json.loads(line) for line in lines if line.strip()]
        events = [dict(event) for event in events]
        for event in events:
            event.pop("seq", None)
            event.pop("prev_hash", None)
            event.pop("hash", None)
        mutate(events)
        chained = _chain_events(events)
        _write(
            self.gov / "authority-ledger/events.jsonl",
            "".join(json.dumps(event, ensure_ascii=False,
                               separators=(",", ":")) + "\n"
                    for event in chained))

    def test_session_bound_unit_reference_uses_agent_locks_line(self):
        self._write_locks({
            "FEAT-999": {
                "agent_role": "Developer",
                "spawned_at": "2026-12-31T00:00:00",
                "coordinator_session": "",
                "target_files": [],
            },
        })
        payload = self._export()
        self.assertEqual(payload["status"], "ok", payload["degraded_reasons"])
        unit = next(
            item for item in payload["active_units"]["items"]
            if item["id"] == "FEAT-999")
        reference = unit["reference"]
        self.assertEqual(reference["kind"], "unnumbered")
        self.assertEqual(reference["path"], "agent-locks.json")
        self.assertNotEqual(reference["path"], "flow-unit-runtime.json")
        locks_lines = (self.gov / "agent-locks.json").read_text(
            encoding="utf-8").split("\n")
        referenced_line = locks_lines[reference["line"] - 1]
        self.assertIn("FEAT-999", referenced_line)
        self.assertEqual(reference["line_text_sha256"],
                         _line_hash(referenced_line))
        runtime_first = (self.gov / "flow-unit-runtime.json").read_text(
            encoding="utf-8").split("\n")[0]
        self.assertEqual(runtime_first, "{")
        report = self._verify(payload)
        self.assertEqual(report["status"], "ok", report["mismatches"])

        # Negative: the referenced agent-locks line changes while the first
        # line of flow-unit-runtime.json stays "{" — verify must not be ok.
        tampered = (self.gov / "agent-locks.json").read_text(
            encoding="utf-8").replace('"FEAT-999"', '"FEAT-998"')
        _write(self.gov / "agent-locks.json", tampered)
        self.assertEqual(
            (self.gov / "flow-unit-runtime.json").read_text(
                encoding="utf-8").split("\n")[0], "{")
        report2 = self._verify(payload)
        self.assertEqual(report2["status"], "mismatch")
        reasons = {item.get("reason") for item in report2["mismatches"]}
        self.assertTrue(
            reasons & {"row_sha256_not_found", "path_not_found",
                       "path_rejected"},
            reasons)

    def test_missing_reference_without_source_is_degraded_and_fails_closed(self):
        direct = he._active_unit_reference(
            [], self.gov, "FEAT-999", "FEAT-999",
            runtime_lines=[], locks_lines=[])
        self.assertEqual(direct["kind"], "missing")
        self.assertTrue(direct["missing"])
        self.assertEqual(direct["reason"], "no_source_line")
        self.assertNotIn("line_text_sha256", direct)

        ghost_record = {
            "id": "FEAT-999",
            "task_id": "FEAT-999",
            "title": "无来源单元",
            "runtime_status": "active",
            "gate_id": None,
            "gate_status": None,
            "phase": None,
            "blockers": [],
            "root_contract": None,
        }
        ghost_entry = {
            "record": ghost_record,
            "plan_row": None,
            "waiting": [],
            "open_children": [],
            "flags": {
                "plan_status": "",
                "needs_verdict": False,
                "blocked": False,
                "pending_review": False,
                "last_result": None,
            },
            "session": True,
        }
        projection = {
            "entries": [ghost_entry],
            "records": [ghost_record],
            "by_id": {"FEAT-999": ghost_record},
            "children": {},
            "plan_info": {
                "project_name": "夹具",
                "project_goal": "缺失来源",
                "tasks": [],
                "by_id": {},
            },
            "runtime_state": "ok",
            "session_tasks": {"FEAT-999"},
        }
        import governance_progress
        with mock.patch.object(
                governance_progress, "active_unit_entries",
                return_value=projection):
            payload = he.build_export_payload(
                self.root, self.gov, recent_decisions=0)
        self.assertEqual(payload["status"], "degraded")
        unit = payload["active_units"]["items"][0]
        self.assertEqual(unit["id"], "FEAT-999")
        self.assertEqual(unit["reference"]["kind"], "missing")
        self.assertTrue(unit["reference"]["missing"])
        self.assertEqual(unit["reference"]["reason"], "no_source_line")
        self.assertIn(
            "missing_reference",
            {item.get("kind") for item in payload["degraded_reasons"]})
        report = he.verify_package(payload, self.gov)
        self.assertNotEqual(report["status"], "ok")
        self.assertEqual(report["status"], "invalid_package")
        self.assertEqual(report["reason"], "package_status_not_ok")
        with tempfile.TemporaryDirectory() as td:
            package = Path(td) / "ghost.json"
            package.write_bytes(he.canonical_package_bytes(payload))
            proc = _run_cli([
                "--project-root", str(self.root), "handoff-export",
                "--verify", str(package)], td)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(
            json.loads(proc.stdout)["reason"], "package_status_not_ok")

    def test_verify_rejects_non_ok_package_against_live_governance(self):
        empty_root = Path(self._tmp.name) / "empty no gov"
        empty_root.mkdir()
        missing_package = he.build_export_payload(empty_root)
        self.assertEqual(missing_package["status"], "governance_missing")
        report = he.verify_package(missing_package, self.gov)
        self.assertEqual(report["status"], "invalid_package")
        self.assertEqual(report["reason"], "package_status_not_ok")
        self.assertEqual(report["package_status"], "governance_missing")
        with tempfile.TemporaryDirectory() as td:
            package = Path(td) / "missing.json"
            package.write_bytes(he.canonical_package_bytes(missing_package))
            proc = _run_cli([
                "--project-root", str(self.root), "handoff-export",
                "--verify", str(package)], td)
        self.assertEqual(proc.returncode, 2)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "invalid_package")
        self.assertEqual(payload["reason"], "package_status_not_ok")
        self.assertEqual(payload["package_status"], "governance_missing")

    def test_output_writes_degraded_and_missing_packages_with_receipt(self):
        # Missing governance: --output writes the structured package.
        empty_root = Path(self._tmp.name) / "empty out gov"
        empty_root.mkdir()
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "missing-package.json"
            proc = _run_cli([
                "--project-root", str(empty_root), "handoff-export",
                "--output", str(out)], td)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            receipt = json.loads(proc.stdout)
            self.assertEqual(receipt["status"], "governance_missing")
            self.assertTrue(receipt["degraded"])
            self.assertTrue(out.is_file())
            written = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(written["status"], "governance_missing")

        # Missing immutable object degrades export and exit is non-zero;
        # --output still writes the degraded package with a receipt.
        (self.gov / "materials/FEAT-100/review-R0.md").unlink()
        payload = self._export()
        self.assertEqual(payload["status"], "degraded")
        self.assertIn(
            "immutable_object_not_ok",
            {item.get("kind") for item in payload["degraded_reasons"]})
        target = next(
            item for item in payload["immutable_objects"]["items"]
            if item["path"] == "materials/FEAT-100/review-R0.md")
        self.assertEqual(target["status"], "missing")
        report = he.verify_package(payload, self.gov)
        self.assertEqual(report["status"], "invalid_package")
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "degraded-package.json"
            proc = _run_cli([
                "--project-root", str(self.root), "handoff-export",
                "--output", str(out)], td)
            self.assertEqual(proc.returncode, 2)
            receipt = json.loads(proc.stdout)
            self.assertEqual(receipt["status"], "degraded")
            self.assertTrue(receipt["degraded"])
            self.assertTrue(receipt["degraded_reasons"])
            self.assertTrue(out.is_file())
            written = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(written["status"], "degraded")

    def test_corrupt_authority_events_degrades_export_and_fails_verify(self):
        path = self.gov / "authority-ledger/events.jsonl"
        lines = path.read_text(encoding="utf-8").split("\n")
        nonempty = [line for line in lines if line.strip()]
        self.assertGreaterEqual(len(nonempty), 2)
        nonempty[1] = nonempty[1][:max(8, len(nonempty[1]) // 2)]
        _write(path, "\n".join(nonempty) + "\n")
        payload = self._export()
        self.assertEqual(payload["status"], "degraded")
        state = payload["pending_decisions"]["state"]
        self.assertEqual(state["authority_events"], "integrity_error")
        self.assertFalse(state["authority_events_integrity"]["ok"])
        self.assertTrue(state["authority_events_integrity"]["problems"])
        self.assertGreaterEqual(state["authority_events_skipped_lines"], 1)
        self.assertIn(
            "authority_events_not_ok",
            {item.get("kind") for item in payload["degraded_reasons"]})
        self.assertNotIn(
            "RECHECK-FEAT-100-R1",
            [item["id"] for item in payload["pending_decisions"]["items"]])
        report = he.verify_package(payload, self.gov)
        self.assertNotEqual(report["status"], "ok")
        self.assertEqual(report["reason"], "package_status_not_ok")

    def test_report_path_absolute_inside_governance_is_normalized_and_outside_disclosed(self):
        report_file = self.gov / "materials/FEAT-100/review-R0.md"

        def use_absolute(events):
            events[0]["payload"]["report_path"] = str(report_file)

        self._rewrite_events(use_absolute)
        payload = self._export()
        self.assertEqual(payload["status"], "ok", payload["degraded_reasons"])
        paths = [item["path"]
                 for item in payload["immutable_objects"]["items"]]
        self.assertIn("materials/FEAT-100/review-R0.md", paths)
        self.assertEqual(payload["immutable_objects"]["unresolved"], [])
        self.assertNotIn(str(self.root), he.canonical_json(payload))
        report = self._verify(payload)
        self.assertEqual(report["status"], "ok", report["mismatches"])

        def use_outside(events):
            events[0]["payload"]["report_path"] = "C:/outside/review.md"

        self._rewrite_events(use_outside)
        degraded = self._export()
        self.assertEqual(degraded["status"], "degraded")
        unresolved = degraded["immutable_objects"]["unresolved"]
        self.assertEqual(unresolved[0]["role"], "review_report")
        self.assertEqual(unresolved[0]["path"], "C:/outside/review.md")
        self.assertEqual(unresolved[0]["reason"], "outside_governance_root")
        self.assertIn(
            "unresolved_immutable_object",
            {item.get("kind") for item in degraded["degraded_reasons"]})
        report2 = self._verify(degraded)
        self.assertNotEqual(report2["status"], "ok")

    def test_verify_reports_counts_and_section_total_mismatch(self):
        payload = self._export()
        tampered = copy.deepcopy(payload)
        tampered["checksums"]["counts"]["records"] = 999
        report = self._verify(tampered)
        kinds = {issue.get("kind")
                 for issue in report["checksum_manifest"]["issues"]}
        self.assertIn("counts_mismatch", kinds)
        self.assertEqual(report["status"], "mismatch")

        tampered2 = copy.deepcopy(payload)
        tampered2["active_units"]["total"] = 999
        report2 = self._verify(tampered2)
        kinds2 = {issue.get("kind")
                  for issue in report2["checksum_manifest"]["issues"]}
        self.assertIn("section_total_mismatch", kinds2)
        self.assertEqual(report2["status"], "mismatch")

    # ── Python 3.9 compatibility ───────────────────────────────────────

    def test_module_and_tests_are_python39_parseable(self):
        source = (_INFRA_DIR / "handoff_export.py").read_text(encoding="utf-8")
        tree = ast.parse(source, feature_version=(3, 9))
        self.assertIn("from __future__ import annotations", source)
        imported = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
        self.assertTrue(
            imported <= {"__future__", "hashlib", "json", "os", "re", "sys",
                         "pathlib"}, imported)
        self.assertNotIn("verify_workflow", imported)
        self.assertNotIn("zip(strict=", source)
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "zip"):
                self.assertFalse(any(k.arg == "strict" for k in node.keywords))
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "write_text"):
                self.assertFalse(any(k.arg == "newline" for k in node.keywords))
        test_source = (_HERE / "test_handoff_export.py").read_text(
            encoding="utf-8")
        ast.parse(test_source, feature_version=(3, 9))


if __name__ == "__main__":
    unittest.main()
