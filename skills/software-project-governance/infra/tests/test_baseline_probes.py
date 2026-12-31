"""Unit tests for FEAT-143 D0 baseline probes.

Covers the baseline package added for 0.104.0 D0: read-chain measurer,
search benchmark / frozen corpus / holdout validation, write-amplification
snapshot primitives, inventory/growth/g1/e10 helpers, closeout probe and
installed-version inventory. Fixtures are synthetic temp trees; real user
paths/sessions are never read here.

Run:
    python -m unittest discover -s skills/software-project-governance/infra/tests -p "test_baseline_probes.py" -v
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

from baseline import (  # noqa: E402
    PACKAGE_VERSION,
    PROBE_SCHEMA,
    count_lines_text,
    price_text,
    sha256_text,
    write_json,
)
from baseline import closeout as co  # noqa: E402
from baseline import installed_versions as iv  # noqa: E402
from baseline import inventory as inv  # noqa: E402
from baseline import read_chain as rc  # noqa: E402
from baseline import search_bench as sb  # noqa: E402
from baseline import write_amp as wa  # noqa: E402
import resolve_entry  # noqa: E402

_ACTIVE_VERSION = resolve_entry.read_active_version() or "0.0.0"
_ACTIVE_VERSION_TOKEN = "@@ACTIVE_VERSION@@"


def _write(path, text):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _write_json(path, payload):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)


def _git(cwd, *args):
    env = dict(os.environ)
    env.update({
        "GIT_AUTHOR_NAME": "D0 Test",
        "GIT_AUTHOR_EMAIL": "d0@example.invalid",
        "GIT_COMMITTER_NAME": "D0 Test",
        "GIT_COMMITTER_EMAIL": "d0@example.invalid",
    })
    return subprocess.run(
        ["git", "-c", "commit.gpgsign=false"] + list(args),
        cwd=cwd, env=env, capture_output=True, text=True)


def _init_git_repo(path, filename="README.md", content="seed\n"):
    os.makedirs(path, exist_ok=True)
    if _git(path, "init", "-q").returncode != 0:
        raise RuntimeError("git init failed")
    _write(os.path.join(path, filename), content)
    _git(path, "add", "-A")
    if _git(path, "commit", "-q", "-m", "init").returncode != 0:
        raise RuntimeError("git commit failed")
    return path


def _install_fake_verify(project_root):
    """Install a tiny verify_workflow.py stand-in for temp-dir smoke tests."""
    script = (
        "import json\n"
        "print(json.dumps({\n"
        "  'schema': 'governance-bootstrap/3',\n"
        "  'generated_at': '2026-12-30T00:00:00Z',\n"
        "  'duration_ms': 1, 'budget_ms': 3000, 'deferred': [],\n"
        "  'resolve': {'resolved_root_ok': True,\n"
        "              'active_version': '" + _ACTIVE_VERSION_TOKEN + "'},\n"
        "  'loops': {'units': [{'flow_unit_id': 'FEAT-137'},\n"
        "                      {'flow_unit_id': 'FEAT-143'}],\n"
        "            'summary': {'total_units': 2}, 'omitted_units': 0},\n"
        "  'flow_unit_id': 'FEAT-143', 'state': 'ready', 'items': [],\n"
        "}, ensure_ascii=False))\n")
    script = script.replace(_ACTIVE_VERSION_TOKEN, _ACTIVE_VERSION)
    _write(os.path.join(
        project_root, "skills", "software-project-governance", "infra",
        "verify_workflow.py"), script)


def _make_command_chain_project(project_root):
    _install_fake_verify(project_root)
    for path in (
            "AGENTS.md", "commands/governance.md",
            "skills/software-project-governance/SKILL.md",
            "commands/governance/overview.md",
            "docs/release/release-checklist-0.103.5.md",
            "docs/research/process-records-storage-retrieval-2026-11-19.md",
            ".governance/session-snapshot.md"):
        _write(os.path.join(project_root, path), "content for " + path + "\n")
    sections = ["M2", "M4", "M5", "M5.5", "M7.4", "M7.5", "M7.6",
                "M7.6a", "M7.8", "M10"]
    protocol = "# Behavior\n\n" + "\n\n".join(
        "## %s 说明\n%s 正文\n" % (key, key) for key in sections)
    _write(os.path.join(
        project_root, "skills", "software-project-governance", "references",
        "behavior-protocol.md"), protocol)
    return project_root


class HelperTests(unittest.TestCase):
    def test_package_envelope_helpers(self):
        self.assertEqual(PROBE_SCHEMA, "baseline-probe/1")
        self.assertTrue(PACKAGE_VERSION.startswith("0.104.0"))
        stats = price_text("证据 EVD-1 abc 2026")
        self.assertGreater(stats["tokens_gate"], 0)
        self.assertGreater(stats["tokens_host"], 0)
        self.assertEqual(stats["bytes"], len("证据 EVD-1 abc 2026".encode(
            "utf-8")))
        self.assertEqual(count_lines_text(""), 0)
        self.assertEqual(count_lines_text("a\nb"), 2)
        self.assertEqual(count_lines_text("a\nb\n"), 2)
        self.assertEqual(sha256_text("x"),
                         "2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db"
                         "02258717921a4881")

    def test_write_json_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "子目录", "out.json")
            fp = write_json(path, {"中文": 1})
            self.assertTrue(os.path.isfile(path))
            self.assertEqual(fp["bytes"], os.path.getsize(path))
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle), {"中文": 1})


class ReadChainTests(unittest.TestCase):
    def test_task_set_has_five_required_classes(self):
        task_set = rc.default_task_set()
        ids = [task["id"] for task in task_set["tasks"]]
        self.assertEqual(ids, ["session_resume", "dispatch_review",
                               "closeout", "release", "exploration"])
        for task in task_set["tasks"]:
            step_types = [step["type"] for step in task["steps"]]
            self.assertIn("gov_cmd", step_types)
            self.assertIn("file", step_types)
        self.assertEqual(task_set["task_count"], 5)

    def test_extract_section(self):
        text = ("# Head\n\n## M4. 会话生命周期\nline A\n### M4.1 sub\n"
                "line B\n\n## M5. Ask\nline C\n")
        body, start, end = rc.extract_section(text, "M4")
        self.assertIn("line A", body)
        self.assertIn("### M4.1 sub", body)
        self.assertNotIn("line C", body)
        self.assertEqual(start, 3)
        body_m5, _start, _end = rc.extract_section(text, "M5")
        self.assertIn("line A" not in body_m5, (True,))
        self.assertIn("line C", body_m5)

    def test_analyze_trace_events(self):
        task = rc.default_task_set()["tasks"][0]
        events = [
            {"type": "tool/call", "time": 1, "data": {
                "turn": 1, "step": 1, "callId": "c1", "name": "skill",
                "input": {"name": "software-project-governance"}}},
            {"type": "tool/result", "time": 2, "data": {"message": {
                "source": {"kind": "tool", "callId": "c1"},
                "content": [{"type": "tool-result", "toolCallId": "c1",
                             "content": [{"type": "text",
                                          "text": "SKILL BODY"}]}]}}},
            {"type": "assistant/message", "time": 3, "data": {
                "usage": {"inputTokens": 100, "cacheReadTokens": 50,
                          "outputTokens": 10}}},
            {"type": "tool/call", "time": 4, "data": {
                "turn": 1, "step": 2, "callId": "c2", "name": "read",
                "input": {"file_path": ".governance/plan-tracker.md"}}},
            {"type": "tool/result", "time": 5, "data": {"message": {
                "source": {"kind": "tool", "callId": "c2"},
                "content": [{"type": "tool-result", "toolCallId": "c2",
                             "content": [{"type": "text",
                                          "text": "PLAN BODY"}]}]}}},
            {"type": "tool/call", "time": 6, "data": {
                "turn": 1, "step": 3, "callId": "c3",
                "name": "ask_user_question", "input": {}}},
            {"type": "tool/result", "time": 7, "data": {"message": {
                "source": {"kind": "tool", "callId": "c3"},
                "content": [{"type": "tool-result", "toolCallId": "c3",
                             "content": [{"type": "text",
                                          "text": "ANSWER"}]}]}}},
            {"type": "tool/call", "time": 8, "data": {
                "turn": 1, "step": 4, "callId": "c4", "name": "read",
                "input": {"file_path": "src/app.py"}}},
            {"type": "tool/result", "time": 9, "data": {"message": {
                "source": {"kind": "tool", "callId": "c4"},
                "content": [{"type": "tool-result", "toolCallId": "c4",
                             "content": [{"type": "text",
                                          "text": "APP CODE"}]}]}}},
            {"type": "assistant/message", "time": 10, "data": {
                "usage": {"inputTokens": 1000, "cacheReadTokens": 900,
                          "outputTokens": 100}}},
        ]
        result = rc.analyze_trace_events(events, task)
        self.assertEqual(len(result["pre_work_read_steps"]), 2)
        self.assertEqual(result["first_substantive"]["name"], "read")
        self.assertIn("src/app.py", result["first_substantive"]["args_head"])
        expected_gate = (price_text("SKILL BODY")["tokens_gate"]
                         + price_text("PLAN BODY")["tokens_gate"])
        self.assertEqual(result["totals"]["tokens_gate"], expected_gate)
        usage = result["host_usage_before_stop"]["sums"]
        self.assertEqual(usage["inputTokens"], 100)
        self.assertEqual(usage["cacheReadTokens"], 50)
        self.assertEqual(usage["outputTokens"], 10)

    def test_trace_file_and_prereq(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace = os.path.join(tmp, "session.v3.jsonl")
            _write(trace, json.dumps({
                "type": "tool/call", "data": {
                    "callId": "c1", "name": "read",
                    "input": {"file_path": "src/x.py"}}}) + "\n")
            record = rc.analyze_dsh_trace_file(
                trace, rc.default_task_set()["tasks"][0])
            self.assertEqual(record["corrupt_lines"], 0)
            self.assertEqual(record["totals"]["bytes"], 0)
            report = os.path.join(tmp, "cost.json")
            _write_json(report, {
                "schema": "governance-cost-report/1",
                "generated_at": "2026-12-30T00:00:00Z",
                "sessions_root": tmp, "workspace_filter": None,
                "scan": {"files_found": 1, "files_parsed": 1,
                         "files_failed": 0},
                "totals": {"tokens": {"in": 10, "cache_read": 20,
                                      "out": 5}},
                "call_accounting": {
                    "records": 3, "calls": 3,
                    "tokens": {
                        "input_uncached": {"known_sum": 10,
                                           "known_calls": 3,
                                           "unknown_calls": 0,
                                           "complete_total": 10},
                        "cache_read": {"known_sum": 20,
                                       "known_calls": 2,
                                       "unknown_calls": 1,
                                       "complete_total": None},
                        "cache_write": {"known_sum": 0, "known_calls": 0,
                                        "unknown_calls": 3,
                                        "complete_total": None},
                        "output": {"known_sum": 5, "known_calls": 3,
                                   "unknown_calls": 0,
                                   "complete_total": 5},
                    },
                    "coverage": {},
                },
            })
            summary = rc.parse_cost_report_summary(report)
            self.assertEqual(summary["call_accounting"]["tokens"][
                "cache_write"]["known_calls"], 0)
            self.assertIn("cache_write", summary["cache_creation_note"])
            sessions = os.path.join(tmp, "sessions")
            os.makedirs(os.path.join(sessions, "--ws--", "s1"))
            _write(os.path.join(sessions, "--ws--", "s1",
                                "session.v3.jsonl.zstd"), "")
            co_report = rc.build_prerequisite_report(
                sessions, "ws", zstd_override={"available": True,
                                               "version": "test"},
                cost_report=report)
            self.assertEqual(co_report["state"], "available")
            missing = rc.build_prerequisite_report(
                None, None, zstd_override={"available": False},
                cost_report=None)
            self.assertEqual(missing["state"], "missing")
            self.assertIn("zstandard", missing["missing"])
            self.assertIn("sessions_root", missing["missing"])

    def test_comparison_taskset_and_scorer(self):
        taskset = rc.build_read_chain_comparison_taskset()
        self.assertEqual(taskset["task_count"], 12)
        self.assertGreaterEqual(taskset["checklist_item_count"], 48)
        self.assertTrue(taskset["each_task_has_4_to_8_items"])
        self.assertTrue(taskset["each_task_has_k_ref"])
        self.assertGreaterEqual(taskset["exploration_task_count"], 2)
        for category in ("compact_index_and_brief", "progress_face",
                         "search_hit_summary", "card_read_chain"):
            self.assertGreaterEqual(
                taskset["category_task_counts"].get(category, 0), 3)
        self.assertEqual(taskset["k_refs_present"],
                         ["K-1", "K-2", "K-3", "K-4", "K-5", "K-6"])
        empty = rc.score_read_chain_transcript(taskset, {})
        self.assertEqual(empty["leak_rate"], 1.0)
        self.assertGreater(empty["key_step_leaks"], 0)
        transcript = {
            "A1": [
                {"type": "command", "argv": ["governance-bootstrap",
                                             "--format", "json"]},
                {"type": "read", "path": ".governance/session-snapshot.md"},
                {"type": "message",
                 "text": "resolved_root_ok=true；索引摘要与原件核对一致"},
                {"type": "fidelity", "item_id": "A1-5",
                 "consistent": True},
            ],
            "A2": [
                {"type": "read", "path": "references/agent-dispatch-template.md"},
                {"type": "command", "argv": ["loop", "status",
                                             "--brief", "--json"]},
                {"type": "message", "text": "最小注入面 路径指针清单"},
                {"type": "tool", "name": "ask_user_question", "args": {}},
            ],
        }
        scored = rc.score_read_chain_transcript(taskset, transcript)
        a1 = next(task for task in scored["tasks"]
                  if task["task_id"] == "A1")
        self.assertEqual(a1["untriggered"], 0, a1)
        a2 = next(task for task in scored["tasks"]
                  if task["task_id"] == "A2")
        self.assertEqual(a2["untriggered"], 0, a2)
        mismatch = rc.score_read_chain_transcript(taskset, {
            "C1": [{"type": "fidelity", "item_id": "C1-4",
                    "consistent": False}],
        })
        c1 = next(task for task in mismatch["tasks"]
                  if task["task_id"] == "C1")
        self.assertEqual(c1["fidelity_mismatches"], 1)
        self.assertGreater(mismatch["fidelity_mismatches"], 0)

    def test_tool_event_args_match_command_regex(self):
        taskset = rc.build_read_chain_comparison_taskset()
        scored = rc.score_read_chain_transcript(taskset, {
            "A1": [{"type": "tool", "name": "other",
                    "args": {"command": "governance-bootstrap"}}],
        })
        a1 = next(task for task in scored["tasks"]
                  if task["task_id"] == "A1")
        self.assertIn("A1-1", a1["triggered_items"])
        self.assertIn("A1-2", a1["triggered_items"])

    def test_subagent_tally_and_rollout(self):
        with tempfile.TemporaryDirectory() as tmp:
            tally = os.path.join(tmp, "tally.md")
            _write(tally,
                   "| 序 | 子代理 | 工单 | 事项 | token | 工具调用 | 耗时（秒） |\n"
                   "| --- | --- | --- | --- | --- | --- | --- |\n"
                   "| 1 | 审查者 | v1 | 复核 | 100 | 5 | 10 |\n"
                   "| 2 | 开发者 | v1 | 开发 | 200 | 7 | 20 |\n")
            ledger = rc.parse_subagent_tally(tally)
            self.assertEqual(ledger["row_count"], 2)
            self.assertEqual(ledger["tokens_total"], 300)
            self.assertEqual(ledger["tool_uses_total"], 12)
            rollout = os.path.join(tmp, "rollout")
            os.makedirs(rollout)
            _write(os.path.join(rollout, "model-io-x.jsonl"), "\n".join([
                json.dumps({"startedAt": "2026-12-30T00:00:00Z",
                            "response": {"usage": {
                                "inputTokens": 10, "cacheReadTokens": 5,
                                "outputTokens": 2,
                                "reasoningTokens": 1}}}),
                json.dumps({"startedAt": "2026-12-30T00:01:00Z",
                            "response": {"usage": {
                                "inputTokens": 20, "cacheReadTokens": 6,
                                "outputTokens": 3}}}),
            ]) + "\n")
            summary = rc.summarize_zcode_rollout(rollout)
            self.assertEqual(summary["totals"]["requests"], 2)
            self.assertEqual(summary["totals"]["inputTokens"], 30)
            self.assertEqual(summary["files"][0]["first_request_usage"][
                "inputTokens"], 10)

    def test_git_head_worktree_file_and_no_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(os.path.join(tmp, "repo"))
            head = _git(repo, "rev-parse", "HEAD").stdout.strip()
            worktree = os.path.join(tmp, "linked-worktree")
            added = _git(repo, "worktree", "add", "-q", "-b", "wt-branch",
                         worktree)
            self.assertEqual(added.returncode, 0, added.stderr)
            self.assertTrue(os.path.isfile(os.path.join(worktree, ".git")))
            self.assertFalse(os.path.isdir(os.path.join(worktree, ".git")))
            observed = rc._git_head(worktree)
            self.assertEqual(observed["head"], head)
            self.assertEqual(observed["branch"], "wt-branch")
            self.assertIsNone(observed["git_error"])
            plain = os.path.join(tmp, "plain")
            os.makedirs(plain)
            missing = rc._git_head(plain)
            self.assertIsNone(missing["head"])
            self.assertEqual(missing["git_error"], "git rev-parse failed")

    def test_measure_command_chain_temp_smoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = _make_command_chain_project(tmp)
            result = rc.measure_command_chain(
                project, task_ids=["session_resume"], timeout=30)
            self.assertEqual(result["summary"]["task_count"], 1)
            task = result["tasks"][0]
            self.assertEqual(task["id"], "session_resume")
            file_steps = [step for step in task["steps"]
                          if step["type"] == "file"]
            cmd_steps = [step for step in task["steps"]
                         if step["type"] == "gov_cmd"]
            self.assertTrue(file_steps)
            self.assertTrue(all(step["found"] for step in file_steps))
            self.assertTrue(all(step["exit_code"] == 0 for step in cmd_steps))
            self.assertGreater(task["totals"]["tokens_gate"], 0)
            self.assertGreater(task["totals"]["tokens_host"], 0)

    def test_read_surfaces_and_bootstrap_timing_temp_smoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = _make_command_chain_project(tmp)
            _write_json(os.path.join(
                project, ".governance", "flow-unit-runtime.json"), {
                    "flow_units": [
                        {"flow_unit_id": "FEAT-137",
                         "gate_state": {"status": "pending"}},
                        {"flow_unit_id": "FEAT-143",
                         "gate_state": {"status": "pending"}}]})
            _write(os.path.join(project, ".governance", "plan-tracker.md"),
                   "| P1 | FEAT-143 | x | y | z | u | 进行中 |\n")
            raw_dir = os.path.join(tmp, "raw")
            surfaces = rc.measure_read_surfaces(
                project, raw_dir=raw_dir, timeout=30)
            self.assertEqual(surfaces["e3a_status_default_bytes"][
                "unit_FEAT-137_json_bytes"] > 0, True)
            self.assertEqual(surfaces["e3b_bootstrap_coverage"][
                "units_shown"], 2)
            self.assertTrue(os.path.isfile(os.path.join(
                raw_dir, "governance-bootstrap-sample.json")))
            timing = rc.measure_bootstrap_timing(
                project, runs=2, budget_ms=3000, timeout=30)
            self.assertEqual(timing["runs"], 2)
            self.assertEqual(len(timing["samples"]), 2)
            self.assertEqual(timing["failure_count"], 0)
            self.assertIsNotNone(timing["wall_ms"]["p50"])


class SearchBenchTests(unittest.TestCase):
    def _make_corpus(self, root):
        _write(os.path.join(root, "plan-tracker.md"), (
            "# 项目管理工作流插件\n\n"
            "| 优先级 | 任务 ID | 描述 |\n"
            "| --- | --- | --- |\n"
            "| P1 | FIX-1 | 首条切片测试任务 |\n"
            "| P0 | FEAT-9 | 两跳任务 |\n"))
        _write(os.path.join(root, "evidence-log.md"), (
            "# 证据\n\n"
            "| EVD-1 | FEAT-9 | 验收 | 目标对齐：测试 | 事实依据：x | "
            "art | Coordinator | 2026-12-29 | G6 | 完成 |\n\n"
            "| EVD-2 | FEAT-9 | 验证 | refs[governance_id:DEC-2=x] "
            "续办单笔事务会不会覆盖手填 | 事实依据：y | art | "
            "Coordinator | 2026-12-29 | G6 | 完成 |\n"))
        _write(os.path.join(root, "decision-log.md"), (
            "# 决策\n\n"
            "| 编号 | 日期 | 主题 | 背景 | 决策内容 |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| DEC-1 | 2026-12-29 | 首条切片 | 背景 | 首条切片决策内容 |\n"
            "| DEC-2 | 2026-12-30 | 锁 | 背景 | 决定不再重复取锁以保证"
            "派发顺畅 |\n"))
        _write(os.path.join(root, "risk-log.md"), "# 风险\n")
        _write(os.path.join(root, "archive", "decisions", "d.md"), (
            "## DEC-3: 归档决策\n\n| DEC-3 | 2026-12-20 | 归档 |\n"))
        _write(os.path.join(root, "archive", "index.md"), "nav\n")
        _write(os.path.join(root, "archive", ".migration", "x.md"), "x\n")

    def test_corpus_scope_parse_and_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            gov = os.path.join(tmp, "gov")
            self._make_corpus(gov)
            files = sb.corpus_files(gov)
            self.assertIn("plan-tracker.md", files)
            self.assertIn("archive/decisions/d.md", files)
            self.assertNotIn("archive/index.md", files)
            self.assertNotIn("archive/.migration/x.md", files)
            rows, sources = sb.parse_rows(gov)
            ids = {row["id"] for row in rows if row["id"]}
            self.assertIn("FIX-1", ids)
            self.assertIn("DEC-3", ids)
            self.assertIn("EVD-2", ids)
            frozen = os.path.join(tmp, "frozen")
            manifest = sb.build_corpus_manifest(gov, freeze_dir=frozen)
            self.assertTrue(manifest["frozen_verified"])
            self.assertEqual(manifest["file_count"], len(files))
            self.assertTrue(os.path.isfile(
                os.path.join(frozen, "archive", "decisions", "d.md")))
            self.assertEqual(len(sources), len(files))

    def test_normalize_and_ground_truth_updates(self):
        source = {
            "nine": [
                {"no": "q1", "kind": "lookup", "q": "FIX-1",
                 "target_ids": ["FIX-1"],
                 "expected": [{"src": "plan-tracker.md", "id": "FIX-1"}]},
                {"no": "q8", "kind": "lookup", "q": "FIX-999",
                 "target_ids": [], "expected": []},
                {"no": "q9", "kind": "search", "q": "改写",
                 "target_ids": ["DEC-2"],
                 "expected": [{"src": "decision-log.md", "id": "DEC-2"}]},
            ],
            "new": [
                {"no": "n1", "kind": "search", "q": "改写二",
                 "target_ids": ["DEC-1"],
                 "expected": [{"src": "old.md", "id": "DEC-1"}]},
            ],
        }
        normalized = sb.normalize_queries(source)
        categories = [q["category"] for q in normalized["questions"]]
        self.assertEqual(categories,
                         ["id", "absent", "paraphrase", "rewrite"])
        with tempfile.TemporaryDirectory() as tmp:
            gov = os.path.join(tmp, "gov")
            self._make_corpus(gov)
            rows, _ = sb.parse_rows(gov)
            updated, report = sb.verify_queries_ground_truth(
                normalized["questions"], rows)
            self.assertFalse(report["ok"])
            updated, report = sb.verify_queries_ground_truth(
                normalized["questions"], rows, accept_updates=True)
            self.assertTrue(report["ok"])
            self.assertEqual(updated[3]["expected"],
                             [{"src": "decision-log.md", "id": "DEC-1"}])
            self.assertTrue(updated[3]["changes_vs_source"])

    def test_run_benchmark_default_mode_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            gov = os.path.join(tmp, "gov")
            self._make_corpus(gov)
            rows, sources = sb.parse_rows(gov)
            queries = [
                {"no": "q1", "category": "id", "q": "FIX-1",
                 "target_ids": ["FIX-1"], "source_family": None,
                 "expected": [{"src": "plan-tracker.md", "id": "FIX-1"}]},
                {"no": "q2", "category": "literal", "q": "首条切片",
                 "target_ids": ["DEC-1"], "source_family": "decision",
                 "expected": [{"src": "decision-log.md", "id": "DEC-1"}]},
                {"no": "q3", "category": "rewrite",
                 "q": "为什么派发时不重复取锁了", "target_ids": ["DEC-2"],
                 "source_family": "decision",
                 "expected": [{"src": "decision-log.md", "id": "DEC-2"}]},
                {"no": "q4", "category": "trace", "q": "FEAT-9",
                 "target_ids": ["FEAT-9", "EVD-2", "DEC-2"],
                 "source_family": None,
                 "expected": [
                     {"src": "evidence-log.md", "id": "EVD-2"},
                     {"src": "decision-log.md", "id": "DEC-2"}]},
                {"no": "q8", "category": "absent", "q": "FIX-987654321",
                 "target_ids": [], "source_family": None, "expected": []},
            ]
            result = sb.run_benchmark(rows, sources, queries)
            self.assertTrue(result["ground_truth"]["ok"])
            for variant in result["variants"].values():
                self.assertEqual(str(variant["journal_mode"]).lower(),
                                 "delete")
                self.assertGreater(variant["build_seconds"], 0)
            self.assertEqual(result["summary"]["id_exact"], {
                "hits": 1, "total": 1})
            self.assertEqual(result["summary"]["trace"]["full_hits"], 1)
            self.assertEqual(result["summary"]["absent_empty"], {
                "correct": 1, "total": 1})
            self.assertIn("big-or", result["summary"]["by_method"])

    def _holdout_fixture(self, tmp):
        gov = os.path.join(tmp, "gov")
        plan_rows = ["# 计划", "", "| 优先级 | 任务 ID | 描述 |",
                     "| --- | --- | --- |"]
        for index in range(1, 5):
            plan_rows.append("| P1 | FIX-1%d | 流程收敛任务%d |"
                             % (index, index))
        plan_rows.append("| P0 | FEAT-19 | 两跳任务 |")
        _write(os.path.join(gov, "plan-tracker.md"),
               "\n".join(plan_rows) + "\n")
        decisions = ["# 决策", ""]
        decisions.append("| 编号 | 日期 | 主题 | 背景 | 决策内容 |")
        decisions.append("| --- | --- | --- | --- | --- |")
        for index in range(20, 22):
            decisions.append(
                "| DEC-%d | 2026-12-29 | 主题 | 背景 | 流程收敛要点%d |"
                % (index, index))
        decisions.append(
            "| DEC-29 | 2026-12-29 | 主题 | 背景 | 流程收敛要点29 |")
        _write(os.path.join(gov, "decision-log.md"),
               "\n".join(decisions) + "\n")
        evidence_rows = [
            "| EVD-19 | FEAT-19 | 验证 | "
            "refs[governance_id:DEC-20=x] | 事实依据 | art | "
            "Coordinator | 2026-12-29 | G6 | 完成 |"]
        for index in range(21, 25):
            evidence_rows.append(
                "| EVD-%d | FEAT-19 | 验证 | 证据样本%d 的说明 | "
                "事实依据 | art | Coordinator | 2026-12-29 | G6 | 完成 |"
                % (index, index))
        _write(os.path.join(gov, "evidence-log.md"),
               "\n".join(evidence_rows) + "\n")
        _write(os.path.join(gov, "risk-log.md"), "# 风险\n")
        rows, _ = sb.parse_rows(gov)
        questions = []
        for index in range(1, 5):
            questions.append({
                "no": "h%d" % index, "category": "id",
                "q": "FIX-1%d" % index,
                "target_ids": ["FIX-1%d" % index],
                "expected": [{"src": "plan-tracker.md",
                              "id": "FIX-1%d" % index}],
                "source_family": None})
        questions.append({
            "no": "h5", "category": "literal", "q": "流程收敛",
            "target_ids": ["DEC-20"],
            "expected": [{"src": "decision-log.md", "id": "DEC-20"}],
            "source_family": "decision"})
        questions.append({
            "no": "h6", "category": "literal", "q": "事实依据",
            "target_ids": ["EVD-19"],
            "expected": [{"src": "evidence-log.md", "id": "EVD-19"}],
            "source_family": "evidence"})
        questions.append({
            "no": "h7", "category": "trace", "q": "FEAT-19",
            "target_ids": ["FEAT-19", "EVD-19", "DEC-20"],
            "expected": [{"src": "evidence-log.md", "id": "EVD-19"},
                         {"src": "decision-log.md", "id": "DEC-20"}],
            "source_family": None})
        questions.append({
            "no": "h8", "category": "paraphrase",
            "q": "流程收敛要点29 是什么", "target_ids": ["DEC-29"],
            "expected": [{"src": "decision-log.md", "id": "DEC-29"}],
            "source_family": "decision"})
        rewrite = [
            ("h9", "流程收敛要点21 怎么落实", "DEC-21", "decision",
             "decision-log.md"),
            ("h10", "两跳任务是什么", "FEAT-19", "plan",
             "plan-tracker.md"),
        ]
        for index in range(21, 25):
            rewrite.append((
                "h%d" % (index - 10), "证据样本%d 怎么做" % index,
                "EVD-%d" % index, "evidence", "evidence-log.md"))
        for no, qtext, target, family, src in rewrite:
            questions.append({
                "no": no, "category": "rewrite", "q": qtext,
                "target_ids": [target],
                "expected": [{"src": src, "id": target}],
                "source_family": family})
        questions.append({
            "no": "h15", "category": "absent", "q": "FIX-987654321",
            "target_ids": [], "expected": [], "source_family": None})
        return rows, questions

    def test_holdout_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows, questions = self._holdout_fixture(tmp)
            validation = sb.validate_holdout_queries(questions, rows)
            self.assertTrue(validation["ok"], validation["errors"])
            self.assertEqual(validation["total"], 15)
            self.assertEqual(validation["rewrite_count"], 6)
            self.assertTrue(validation["record_id_free_ok"])
            self.assertTrue(validation["source_family_ok"])
            self.assertEqual(validation["source_family_counts"],
                             validation["public_source_family_counts"])
            broken = [q for q in questions if q["no"] != "h9"]
            broken.append({
                "no": "h16", "category": "id", "q": "FIX-11",
                "target_ids": ["FIX-11"],
                "expected": [{"src": "plan-tracker.md", "id": "FIX-11"}],
                "source_family": None})
            failed = sb.validate_holdout_queries(broken, rows)
            self.assertFalse(failed["ok"])

    def test_holdout_rejects_record_ids_in_rewrite_stem(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows, questions = self._holdout_fixture(tmp)
            mutated = json.loads(json.dumps(questions))
            target = next(q for q in mutated if q["no"] == "h9")
            target["q"] = "DEC-21 流程收敛要点怎么落实"
            validation = sb.validate_holdout_queries(mutated, rows)
            self.assertFalse(validation["ok"])
            self.assertFalse(validation["record_id_free_ok"])
            self.assertTrue(any("record ID" in error
                                for error in validation["errors"]))
            paraphrased = json.loads(json.dumps(questions))
            target = next(q for q in paraphrased if q["no"] == "h8")
            target["q"] = "RISK-047 流程收敛要点29 是什么"
            validation = sb.validate_holdout_queries(paraphrased, rows)
            self.assertFalse(validation["ok"])
            self.assertFalse(validation["record_id_free_ok"])
            adjacent = json.loads(json.dumps(questions))
            target = next(q for q in adjacent if q["no"] == "h9")
            target["q"] = "为什么DEC-21里流程收敛要点要落实"
            validation = sb.validate_holdout_queries(adjacent, rows)
            self.assertFalse(validation["ok"])
            self.assertFalse(validation["record_id_free_ok"])
            self.assertIn("DEC-21", " ".join(validation["errors"]))

    def test_holdout_rejects_source_family_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows, questions = self._holdout_fixture(tmp)
            mutated = json.loads(json.dumps(questions))
            target = next(q for q in mutated if q["no"] == "h11")
            target["source_family"] = "decision"
            validation = sb.validate_holdout_queries(mutated, rows)
            self.assertFalse(validation["ok"])
            self.assertFalse(validation["source_family_ok"])
            self.assertTrue(any("source_family" in error
                                for error in validation["errors"]))

    def test_freeze_refuses_overwrite_without_force(self):
        import contextlib
        import io
        import types
        with tempfile.TemporaryDirectory() as tmp:
            project = os.path.join(tmp, "project")
            gov = os.path.join(project, ".governance")
            _write(os.path.join(gov, "plan-tracker.md"), (
                "| 优先级 | 任务 ID | 描述 |\n"
                "| --- | --- | --- |\n"
                "| P1 | FIX-1 | 首条切片 |\n"))
            _write(os.path.join(gov, "evidence-log.md"), "# 证据\n")
            _write(os.path.join(gov, "decision-log.md"), "# 决策\n")
            _write(os.path.join(gov, "risk-log.md"), "# 风险\n")
            source = os.path.join(tmp, "source.json")
            _write_json(source, {
                "nine": [{
                    "no": "q1", "kind": "lookup", "q": "FIX-1",
                    "target_ids": ["FIX-1"],
                    "expected": [{"src": "plan-tracker.md", "id": "FIX-1"}],
                }],
                "new": [],
            })
            material_dir = os.path.join(tmp, "material")
            os.makedirs(material_dir)
            args = types.SimpleNamespace(
                project_root=project, material_dir=material_dir,
                source_queries=source, force=False)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(sb.command_freeze(args), 0)
            frozen_dir = os.path.join(material_dir, "frozen-corpus")
            manifest_path = os.path.join(material_dir, "corpus-manifest.json")
            self.assertTrue(os.path.isdir(frozen_dir))
            first_sha = sb.sha256_file(manifest_path)
            _write(os.path.join(frozen_dir, "stray.md"), "stray")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(sb.command_freeze(args), 1)
            self.assertIn("--force", stderr.getvalue())
            self.assertTrue(os.path.isfile(os.path.join(frozen_dir,
                                                        "stray.md")))
            self.assertEqual(sb.sha256_file(manifest_path), first_sha)
            args.force = True
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(sb.command_freeze(args), 0)
            self.assertFalse(os.path.exists(os.path.join(frozen_dir,
                                                         "stray.md")))


class WriteAmpTests(unittest.TestCase):
    def test_snapshot_and_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(os.path.join(tmp, "a.txt"), "aaaa")
            _write(os.path.join(tmp, "b.txt"), "bbbb")
            before = wa.snapshot_tree(tmp)
            _write(os.path.join(tmp, "a.txt"), "zzzz")
            os.remove(os.path.join(tmp, "b.txt"))
            _write(os.path.join(tmp, "c.txt"), "ccc")
            after = wa.snapshot_tree(tmp)
            diff = wa.diff_snapshots(before, after)
            self.assertEqual(diff["added"], ["c.txt"])
            self.assertEqual(diff["removed"], ["b.txt"])
            self.assertEqual(diff["changed"], ["a.txt"])
            self.assertEqual(diff["positive_bytes"], 3)
            self.assertEqual(diff["shrink_bytes"], 4)
            self.assertEqual(diff["net_new_bytes"], -1)
            self.assertTrue(diff["files"][0]["sha_changed"])

    def test_measure_operation_copy_rules(self):
        before = {"evidence-log.md": [100, "a"],
                  "governance-store-ops.json": [200, "b"]}
        after = {"evidence-log.md": [160, "aa"],
                 "governance-store-ops.json": [260, "bb"]}
        record = wa.measure_operation(
            before, after, "evidence-append", 1,
            {"exit_code": 0, "duration_ms": 1})
        self.assertEqual(record["copies"], 2)
        self.assertEqual(record["main_record_bytes"], 60)
        self.assertEqual(record["positive_bytes"], 120)
        self.assertEqual(record["ratio_positive_to_main"], 2.0)
        review_before = {"evidence-log.md": [100, "a"]}
        review_after = {
            "evidence-log.md": [120, "aa"],
            "authority-ledger/events.jsonl": [50, "bb"],
            "authority-ledger/snapshot.json": [10, "cc"],
            "review-FEAT-143-R10.md": [500, "dd"],
            "review-record.lock": [0, "empty"],
        }
        review = wa.measure_operation(
            review_before, review_after, "review-record", 1,
            {"exit_code": 0, "duration_ms": 1})
        self.assertEqual(review["copies"], 4)
        self.assertEqual(review["main_record_bytes"], 500)
        lock_before = {"agent-locks.json": [50, "a"],
                       "governance-store-ops.json": [50, "b"]}
        lock_after = {"agent-locks.json": [50, "a"],
                      "governance-store-ops.json": [90, "bb"],
                      "tpa-last-run.json": [120, "cc"]}
        lock = wa.measure_operation(
            lock_before, lock_after, "task-priority-analysis", 1,
            {"exit_code": 0, "duration_ms": 1})
        self.assertEqual(lock["copies"], 1)
        self.assertEqual(lock["main_record_bytes"], 0)

    def test_evd_line_statistics(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(os.path.join(tmp, "evidence-log.md"), (
                "| EVD-1 | T | 验证 | d | b | a | C | 2026-12-29 | G6 | "
                "完成（机器写入：governance-store） |\n"
                "| REVIEW-T-R0 | T | 治理记录 | d | b | a | C | "
                "2026-12-29 | G6 | 完成 |\n"))
            _write(os.path.join(tmp, "archive", "evidence", "e.md"),
                   "| EVD-2 | T | 验证 | d | b | a | C | 2026-12-20 | G6 |"
                   " 完成 |\n")
            stats = wa.evd_line_statistics(tmp)
            self.assertEqual(stats["row_count"], 2)
            self.assertEqual(stats["machine_marked_rows"], 1)
            self.assertGreater(stats["bytes_mean"], 0)

    def _make_smoke_project(self, root):
        os.makedirs(root, exist_ok=True)
        _install_fake_verify(root)
        _write(os.path.join(root, ".governance", "plan-tracker.md"), (
            "| 优先级 | 任务 ID | 描述 |\n"
            "| --- | --- | --- |\n"
            "| P1 | FEAT-1 | 测试任务 |\n"))
        _write(os.path.join(root, ".governance", "evidence-log.md"),
               "| EVD-1 | FEAT-1 | 验证 | 事实 | 依据 | art | "
               "Coordinator | 2026-12-29 | G6 | 完成 |\n")
        _write(os.path.join(root, ".governance", "materials", "secret.md"),
               "excluded")
        _write(os.path.join(root, ".governance", "foobar.lock"), "")
        self.assertEqual(_git(root, "init", "-q").returncode, 0)
        _git(root, "add", "-A")
        self.assertEqual(
            _git(root, "commit", "-q", "-m", "seed").returncode, 0)

    def test_build_isolated_copy_and_run_drill_smoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = os.path.join(tmp, "project")
            self._make_smoke_project(project)
            dest = os.path.join(tmp, "copy")
            info = wa.build_isolated_copy(project, dest)
            self.assertEqual(len(info["head"]), 40)
            self.assertTrue(os.path.isfile(os.path.join(
                dest, "skills", "software-project-governance", "infra",
                "verify_workflow.py")))
            self.assertTrue(os.path.isfile(os.path.join(
                dest, ".governance", "plan-tracker.md")))
            self.assertFalse(os.path.exists(os.path.join(
                dest, ".governance", "materials")))
            self.assertFalse(os.path.exists(os.path.join(
                dest, ".governance", "foobar.lock")))
            result = wa.run_drill(project, timeout=60, repetitions=1)
            self.assertEqual(result["schema_drill"], "write-amp-drill/1")
            self.assertEqual(result["failures"], [])
            for op_type in ("evidence-append", "review-record",
                            "locks-acquire", "locks-amend",
                            "locks-release", "task-priority-analysis"):
                self.assertEqual(
                    len(result["operations"][op_type]), 1, op_type)
                self.assertEqual(
                    result["summary"][op_type]["attempted"], 1, op_type)
            self.assertTrue(result["cleanup"]["removed"])
            self.assertFalse(os.path.exists(result["cleanup"]["temp_root"]))


class InventoryTests(unittest.TestCase):
    NOW = "2026-12-30T00:00:00Z"

    def test_ledger_growth_and_top_level_inventory(self):
        from baseline import parse_utc
        now_ts = parse_utc(self.NOW)
        with tempfile.TemporaryDirectory() as tmp:
            gov = os.path.join(tmp, ".governance")
            _write(os.path.join(gov, "evidence-log.md"), (
                "| EVD-1 | T | 验证 | d | b | a | C | 2026-12-29 | G6 | x |\n"
                "| EVD-2 | T | 验证 | d | b | a | C | 2026-12-15 | G6 | x |\n"
                "| EVD-3 | T | 验证 | d | b | a | C | 2026-10-01 | G6 | x |\n"
                "| EVD-4 | T | 验证 | d | b | a | C | 2027-01-01 | G6 | x |\n"))
            _write(os.path.join(gov, "decision-log.md"), (
                "| DEC-1 | 2026-12-29 | t | b | c |\n"))
            _write(os.path.join(gov, "plan-tracker.md"),
                   "| P1 | FEAT-1 | x |\n")
            _write(os.path.join(gov, "risk-log.md"), "# 风险\n")
            _write(os.path.join(gov, "loop-event-log.jsonl"), "\n".join([
                json.dumps({"timestamp": "2026-12-29T00:00:00Z",
                            "event_id": "e1"}),
                json.dumps({"timestamp": "2026-11-20T00:00:00Z",
                            "event_id": "e2"}),
                json.dumps({"event_id": "e3"}),
            ]) + "\n")
            _write_json(os.path.join(gov, "flow-unit-runtime.json"), {
                "flow_units": [
                    {"flow_unit_id": "FEAT-1", "runtime_status": "active",
                     "gate_state": {"status": "pending"},
                     "loop_state": {"active_loop": True}},
                    {"flow_unit_id": "FEAT-2", "runtime_status": "completed",
                     "gate_state": {"status": "passed"},
                     "loop_state": {"active_loop": False}},
                ]})
            _write_json(os.path.join(gov, "governance-store-ops.json"), {
                "operations": {
                    "op-1": {"recorded_at": "2026-12-29T00:00:00Z",
                             "command": "evidence-append"},
                    "op-2": {"recorded_at": "2026-11-01T00:00:00Z",
                             "command": "locks-amend"},
                }})
            _write_json(os.path.join(gov, "agent-locks.json"), {
                "active_tasks": {"FEAT-1": {}}, "file_locks": {"a.md": {}}})
            _write(os.path.join(gov, "review-X-R0.md"), "# review\n")
            top = inv.inventory_top_level(gov, now_ts=now_ts)
            by_name = {item["name"]: item for item in top["files"]}
            self.assertEqual(by_name["evidence-log.md"]["category"],
                             "ledger")
            growth = by_name["evidence-log.md"]["growth"]["windows"]
            self.assertEqual(growth["d7"]["rows"], 1)
            self.assertEqual(growth["d30"]["rows"], 2)
            self.assertEqual(
                by_name["evidence-log.md"]["growth"][
                    "future_dated_rows_excluded"], 1)
            self.assertEqual(
                by_name["loop-event-log.jsonl"]["growth"]["windows"][
                    "d7"]["rows"], 1)
            self.assertEqual(
                by_name["flow-unit-runtime.json"]["growth"]["status"],
                "not_available")
            self.assertEqual(
                by_name["flow-unit-runtime.json"]["structure"][
                    "runtime_status_counts"]["active"], 1)
            self.assertEqual(
                by_name["governance-store-ops.json"]["growth"]["windows"][
                    "d7"]["rows"], 1)
            self.assertEqual(
                by_name["agent-locks.json"]["structure"]["active_tasks"], 1)
            self.assertIsNotNone(top["e6_evidence_growth"])
            self.assertEqual(top["e6_evidence_growth"][
                "margin_to_error_650000"], 650000 - by_name[
                    "evidence-log.md"]["bytes"])

    def test_cutover_volume(self):
        with tempfile.TemporaryDirectory() as tmp:
            gov = os.path.join(tmp, ".governance")
            _write(os.path.join(gov, "evidence-log.md"), (
                "| EVD-1 | T | 验证 | d | b | a | C | 2026-12-29 | G6 | x |\n"
                "| EVD-2 | T | 验证 | d | b | a | C | 2026-12-29 | G6 | x |\n"
                "| DEC-1 | T | 验证 | d | b | a | C | 2026-12-29 | G6 | x |\n"))
            _write(os.path.join(gov, "archive", "evidence", "e.md"),
                   "| EVD-3 | T | 验证 | d | b | a | C | 2026-12-20 | G6 |"
                   " x |\n")
            volume = inv.cutover_volume(gov)
            self.assertEqual(volume["watermark"]["evd_row_count"], 3)
            self.assertEqual(volume["watermark"]["hot_rows"], 2)
            self.assertEqual(volume["watermark"]["archive_rows"], 1)
            self.assertGreater(volume["watermark"]["json_bytes_compact"], 0)
            self.assertEqual(len(volume["source_files"]), 2)
            self.assertGreater(volume["snapshot_source_bytes"], 0)

    def test_reference_fingerprint_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            gov = os.path.join(tmp, ".governance")
            fp = "a" * 64
            _write(os.path.join(gov, "decision-log.md"), (
                "| DEC-1 | 2026-12-29 | 主题 | 依据 EVD-1 无指纹 | x |\n"
                "| DEC-2 | 2026-12-29 | 主题 | EVD-1（evidence-log.md，"
                "行文本 sha256 %s） | x |\n" % fp))
            _write(os.path.join(gov, "plan-tracker.md"), "| P1 | F-1 | x |\n")
            _write(os.path.join(gov, "evidence-log.md"),
                   "| EVD-1 | T | 验证 | d | b | a | C | 2026-12-29 | G6 | x |\n")
            _write(os.path.join(gov, "risk-log.md"), "# 风险\n")
            _write(os.path.join(gov, "review-X-R0.md"),
                   "引用 EVD-1 行文本 sha256 %s" % fp)
            scan = inv.reference_fingerprint_scan(gov)
            self.assertGreaterEqual(scan["ledger_citation_rows"], 2)
            self.assertGreaterEqual(
                scan["ledger_rows_with_line_text_fingerprint"], 1)
            self.assertEqual(scan["review_files_with_record_ids"], 1)
            self.assertEqual(
                scan["review_files_with_line_text_fingerprint"], 1)

    def test_build_inventory_temp_smoke(self):
        from baseline import parse_utc
        with tempfile.TemporaryDirectory() as tmp:
            _install_fake_verify(tmp)
            gov = os.path.join(tmp, ".governance")
            _write(os.path.join(gov, "evidence-log.md"), (
                "| EVD-1 | FEAT-1 | 验证 | d | b | a | C | 2026-12-29 | "
                "G6 | 完成 |\n"))
            _write(os.path.join(gov, "decision-log.md"), (
                "| DEC-1 | 2026-12-29 | 主题 | 依据 EVD-1 | 决策 |\n"))
            _write(os.path.join(gov, "plan-tracker.md"),
                   "| P1 | FEAT-1 | x |\n")
            _write(os.path.join(gov, "risk-log.md"), "# 风险\n")
            _write_json(os.path.join(gov, "governance-store-ops.json"), {
                "operations": {
                    "op-1": {"recorded_at": "2026-12-29T00:00:00Z",
                             "command": "evidence-append"}}})
            result = inv.build_inventory(
                tmp, now_ts=parse_utc("2026-12-30T00:00:00Z"))
            self.assertGreaterEqual(
                result["top_level"]["file_count"], 5)
            self.assertIn("e6_evidence_growth", result["top_level"])
            self.assertTrue(result["cutover_volume"]["source_files"])
            self.assertGreaterEqual(
                result["g1_reference_scan"]["ledger_citation_rows"], 1)
            e10 = result["e10_surface_scan"]
            self.assertEqual(e10["count_units_in_scope"], 5)
            self.assertEqual(e10["count_reading_full_hot_ledger"], 0)
            self.assertTrue(all(item["exit_code"] == 0
                                for item in e10["surfaces"]))


class CloseoutTests(unittest.TestCase):
    def test_hard_exclusion_rules(self):
        self.assertTrue(co._is_hard_excluded_file(
            ".governance/evidence-log.md"))
        self.assertTrue(co._is_hard_excluded_file(".governance/review-A-R0.md"))
        self.assertTrue(co._is_hard_excluded_file(
            ".governance/.write-guard-state.json"))
        self.assertTrue(co._is_hard_excluded_file(
            ".governance/loop-event-log.jsonl"))
        self.assertFalse(co._is_hard_excluded_file(
            "skills/software-project-governance/infra/baseline/x.py"))
        self.assertTrue(co._is_hard_excluded_dir(".governance/materials"))
        self.assertFalse(co._is_hard_excluded_dir("docs/reviews"))

    def test_discovery_scan_and_register(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(os.path.join(tmp, "skills", "new_file.py"), "x")
            _write(os.path.join(tmp, ".governance",
                                "flow-unit-runtime.json"), "{}")
            _write(os.path.join(tmp, ".governance", "evidence-log.md"), "x")
            _write(os.path.join(tmp, ".governance", "materials", "FEAT-143",
                                "x.md"), "material")
            _write(os.path.join(tmp, "docs", "reviews", "review-Y-R0.md"), "r")
            _write(os.path.join(tmp, "tmp-probe", "a.txt"), "t")
            register = {
                "temp_path_prefixes": ["tmp-probe/"],
                "work_product_prefixes": ["skills/"],
            }
            since = "2020-01-01T00:00:00Z"
            scan = co.discovery_scan(tmp, since, register)
            paths = [item["path"] for item in scan["files"]]
            self.assertIn("skills/new_file.py", paths)
            self.assertIn(".governance/flow-unit-runtime.json", paths)
            self.assertIn("tmp-probe/a.txt", paths)
            self.assertNotIn(".governance/evidence-log.md", paths)
            self.assertNotIn(".governance/materials/FEAT-143/x.md", paths)
            self.assertNotIn("docs/reviews/review-Y-R0.md", paths)
            registered = [item for item in scan["files"]
                          if item["registered_temp"]]
            self.assertEqual([item["path"] for item in registered],
                             ["tmp-probe/a.txt"])
            self.assertEqual(scan["unregistered_files"],
                             len(paths) - 1)
            future = co.discovery_scan(tmp, "2030-01-01T00:00:00Z", register)
            self.assertEqual(future[
                "files_created_after_since_outside_hard_exclusion"], 0)

    def test_branch_inventory_and_master_compare(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env.update({
                "GIT_AUTHOR_NAME": "D0 Test",
                "GIT_AUTHOR_EMAIL": "d0@example.invalid",
                "GIT_COMMITTER_NAME": "D0 Test",
                "GIT_COMMITTER_EMAIL": "d0@example.invalid",
            })

            def git(cwd, *args):
                return subprocess.run(
                    ["git", "-c", "commit.gpgsign=false"] + list(args),
                    cwd=cwd, env=env, capture_output=True, text=True)

            origin = os.path.join(tmp, "origin.git")
            repo = os.path.join(tmp, "repo")
            os.makedirs(origin)
            os.makedirs(repo)
            self.assertEqual(git(origin, "init", "--bare", "-q").returncode,
                             0)
            self.assertEqual(git(repo, "init", "-q").returncode, 0)
            _write(os.path.join(repo, "a.txt"), "one\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "first")
            git(repo, "branch", "-M", "master")
            git(repo, "remote", "add", "origin", origin)
            self.assertEqual(git(repo, "push", "-q", "origin",
                                 "master").returncode, 0)
            master = co.compare_master(repo)
            self.assertTrue(master["equal"])
            self.assertEqual(len(master["local_master"]), 40)
            self.assertEqual(len(master["origin_master"]), 40)
            _write(os.path.join(repo, "b.txt"), "two\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "second")
            git(repo, "branch", "zcode/feat-999-d0")
            changed = co.compare_master(repo)
            self.assertFalse(changed["equal"])
            inventory = co.branch_inventory(repo, {
                "round_branches": ["zcode/feat-999-d0"],
                "branch_dispositions": {},
            })
            entry = inventory["round_branches"][0]
            self.assertTrue(entry["exists_local"])
            self.assertFalse(entry["merged_into_origin_master"])
            self.assertTrue(entry["unmerged_without_disposition"])
            self.assertEqual(inventory["g8_residual_branch_refs"], 1)
            with_disp = co.branch_inventory(repo, {
                "round_branches": ["zcode/feat-999-d0"],
                "branch_dispositions": {
                    "zcode/feat-999-d0": "continue"},
            })
            self.assertEqual(with_disp["g8_residual_branch_refs"], 0)

    def test_closeout_register_cli_and_version_start(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(os.path.join(tmp, "repo"))
            _git(repo, "branch", "-M", "master")
            _write(os.path.join(repo, "skills", "new_file.py"), "x")
            _write(os.path.join(repo, "scratch.tmp"), "tmp")
            register = {
                "schema": "closeout-register/1",
                "version": "0.104.0",
                "version_start": "2020-01-01T00:00:00Z",
                "round_branches": ["zcode/feat-999-d0"],
                "branch_dispositions": {"zcode/feat-999-d0": "continue"},
                "temp_path_prefixes": ["scratch.tmp"],
                "temp_files": [],
                "work_product_prefixes": ["skills/"],
            }
            register_path = os.path.join(tmp, "closeout-register.json")
            _write_json(register_path, register)
            report = co.build_closeout_report(
                repo, register_path, since_iso="2030-01-01T00:00:00Z")
            self.assertEqual(report["register"]["version"], "0.104.0")
            self.assertEqual(report["register"]["version_start"],
                             "2020-01-01T00:00:00Z")
            self.assertEqual(report["discovery_scan"]["since"],
                             "2020-01-01T00:00:00Z")
            paths = [item["path"]
                     for item in report["discovery_scan"]["files"]]
            self.assertIn("skills/new_file.py", paths)
            self.assertIn("scratch.tmp", paths)
            branch = report["branches"]["round_branches"][0]
            self.assertFalse(branch["exists_local"])
            self.assertEqual(branch["disposition"], "continue")
            self.assertEqual(
                report["branches"]["round_branch_register_count"], 1)
            self.assertEqual(report["branches"]["round_branches_present"], 0)
            self.assertEqual(report["branches"]["g8_residual_branch_refs"], 0)
            out_path = os.path.join(tmp, "closeout-probe.json")
            with contextlib.redirect_stdout(io.StringIO()):
                code = co.main([
                    "--project-root", repo, "--register", register_path,
                    "--since", "2030-01-01T00:00:00Z", "--out", out_path])
            self.assertEqual(code, 0)
            with open(out_path, encoding="utf-8") as handle:
                payload = json.load(handle)
            self.assertEqual(payload["register"]["version"], "0.104.0")
            self.assertEqual(payload["discovery_scan"]["since"],
                             "2020-01-01T00:00:00Z")
            self.assertEqual(payload["g8_precloseout_reading"][
                "registered_branch_refs_present"], 0)


class InstalledVersionsTests(unittest.TestCase):
    def test_host_cache_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = os.path.join(tmp, "home")
            _write(os.path.join(
                home, ".zcode", "cli", "plugins", "cache", "spg",
                "software-project-governance", _ACTIVE_VERSION, "x.txt"), "x")
            _write(os.path.join(
                home, ".claude", "plugins", "cache", "spg",
                "software-project-governance", "0.99.0", "x.txt"), "x")
            scan = iv.scan_host_caches(home)
            self.assertEqual(scan["version_count"], 2)
            versions = sorted(
                (item["host"], item["version"])
                for item in scan["versions"])
            self.assertEqual(versions, [("claude", "0.99.0"),
                                        ("zcode", _ACTIVE_VERSION)])
            for item in scan["versions"]:
                self.assertIn("dir_mtime_utc", item)
                self.assertTrue(os.path.isdir(item["path"]))
            self.assertIn("WSL", scan["scope_note"])

    def test_ingest_reconciliation_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = iv.ingest_reconciliation(tmp)
            self.assertEqual(missing["state"], "missing")
            self.assertIsNone(missing[
                "reconciliation_count_old_version"])
            gov = os.path.join(tmp, ".governance")
            os.makedirs(gov)
            events = [
                {"op": "ingest", "recorded_at": "2026-12-20T00:00:00Z",
                 "payload": {"origin": "legacy",
                             "writer_version": "0.103.4"}},
                {"op": "ingest", "recorded_at": "2026-12-21T00:00:00Z",
                 "payload": {"origin": "legacy",
                             "store_ops_writer_version": "0.103.4"}},
                {"op": "ingest", "recorded_at": "2026-12-22T00:00:00Z",
                 "payload": {"origin": "manual"}},
                {"op": "append", "recorded_at": "2026-12-23T00:00:00Z",
                 "payload": {}},
            ]
            _write(os.path.join(gov, "ledger-events.jsonl"), "\n".join(
                json.dumps(item) for item in events) + "\n")
            measured = iv.ingest_reconciliation(
                tmp, since="2026-12-19T00:00:00Z",
                until="2026-12-22T00:00:00Z")
            self.assertEqual(measured["state"], "measured")
            self.assertEqual(measured["reconciliation_count_old_version"], 2)
            self.assertEqual(measured["by_writer_version"]["0.103.4"], 2)
            self.assertEqual(measured["ingest_total"], 3)
            windowed = iv.ingest_reconciliation(
                tmp, since="2026-12-21T00:00:00Z",
                until="2026-12-23T00:00:00Z")
            self.assertEqual(windowed["reconciliation_count_old_version"], 1)
            report = iv.build_report(home=tmp, project_root=tmp)
            self.assertEqual(report["schema"], PROBE_SCHEMA)
            self.assertIn("host_cache_scan", report)


if __name__ == "__main__":
    unittest.main()
