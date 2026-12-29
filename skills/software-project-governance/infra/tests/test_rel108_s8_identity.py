"""REL-108 S8a — task identity single rule (design K2 rule one).

One source decides "is this a task": a live task-table row (or a proven
archived completion) wins over the prefix convention; a builtin task-family
prefix with no row anywhere stays fail-closed (FIX-171 unchanged); a
self-invented prefix with no row anywhere is a cross-entity reference.

Review receipts (``REVIEW-<task>-R<n>[-<slug>]``) resolve from the ledger's
review id or the receipt file — never from the task table.

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_rel108_s8_identity.py -v
"""

import argparse
import ast
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
_VW = _INFRA_DIR / "verify_workflow.py"
for _path in (str(_HERE), str(_INFRA_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import archive_parsing  # noqa: E402
from git_env import clean_git_env  # noqa: E402
import change_triage as ct  # noqa: E402
import governance_store as gs  # noqa: E402
import task_priority as tp  # noqa: E402


# Self-invented prefixes (UX / DATA) have rows in the live table; both are
# task rows, so the dependency UX-001 -> DATA-002 must block.
_TRACKER = """\
# Plan Tracker

### 优先级一览

| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |
|--------|----|------|------|---------|---------|------|
| **P1** | UX-001 | 自创前缀任务 | DATA-002 | 未规划版本 | open | ⏳ 待执行 |
| **P1** | DATA-002 | 自创前缀依赖 | — | 未规划版本 | open | ⏳ 待执行 |
| **P2** | FIX-100 | 内置前缀完成 | — | 0.1.0 | closed | ✅ 完成 |
"""

_BUILTIN_UNKNOWN_TRACKER = """\
# Plan Tracker

### 优先级一览

| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |
|--------|----|------|------|---------|---------|------|
| **P1** | FIX-500 | 内置前缀任务 | FIX-999 | 未规划版本 | open | ⏳ 待执行 |
"""


def _mkdtemp(case, prefix):
    path = tempfile.mkdtemp(prefix=prefix)
    case.addCleanup(shutil.rmtree, path, True)
    return path


def _gov_dir(tmpdir):
    gov = Path(tmpdir) / ".governance"
    gov.mkdir(parents=True, exist_ok=True)
    (gov / "evidence-log.md").write_text("# Evidence Log\n\n", encoding="utf-8")
    return gov


class TaskIdentityRuleTests(unittest.TestCase):
    """K2 rule one — the dependency face."""

    def test_self_invented_prefix_dependency_blocks(self):
        tasks = {t.task_id: t for t in tp.parse_task_dependencies(_TRACKER)}
        self.assertIn("DATA-002", tasks["UX-001"].dependencies,
                      "a dep with a live task row is a task regardless of prefix")
        report = tp.compute_unblocked_tasks(list(tasks.values()))
        blocked = {b.task.task_id: list(b.blocking_dependencies)
                   for b in report.blocked}
        self.assertEqual(blocked.get("UX-001"), ["DATA-002"])

    def test_builtin_prefix_without_row_still_blocks(self):
        """FIX-171 conservative default is untouched: a builtin prefix with
        no row anywhere stays a blocking dependency."""
        tasks = tp.parse_task_dependencies(_BUILTIN_UNKNOWN_TRACKER)
        report = tp.compute_unblocked_tasks(tasks)
        blocked = {b.task.task_id: list(b.blocking_dependencies)
                   for b in report.blocked}
        self.assertEqual(blocked.get("FIX-500"), ["FIX-999"])

    def test_split_dep_ids_keeps_self_invented_task_rows(self):
        self.assertEqual(
            ct.split_dep_ids("DATA-002, RISK-039",
                             known_task_ids=frozenset({"DATA-002"})),
            ["DATA-002"])

    def test_split_dep_ids_drops_self_invented_without_row(self):
        self.assertEqual(
            ct.split_dep_ids("NOPE-001", known_task_ids=frozenset()), [])

    def test_split_dep_ids_follows_rule_one_for_every_prefix(self):
        """Rule one is prefix-agnostic: a live row wins even for a
        registry-shaped prefix; with no row it stays descriptive context
        (K2 branch 3 — "两处皆无" is the condition, not the prefix alone)."""
        self.assertEqual(
            ct.split_dep_ids("REVIEW-100",
                             known_task_ids=frozenset({"REVIEW-100"})),
            ["REVIEW-100"])
        self.assertEqual(
            ct.split_dep_ids("REVIEW-100", known_task_ids=frozenset()), [])


class GovernanceIdIdentityTests(unittest.TestCase):
    """K2 rule one — the reference-resolution face (governance_id refs)."""

    def setUp(self):
        self.tmpdir = _mkdtemp(self, "rel108s8a_")
        self.gov = _gov_dir(self.tmpdir)
        (self.gov / "plan-tracker.md").write_text(_TRACKER, encoding="utf-8")

    def test_self_invented_prefix_with_live_row_is_resolvable(self):
        state, _detail = gs._validate_governance_id("UX-001", self.gov)
        self.assertEqual(state, "resolvable")

    def test_self_invented_prefix_without_row_is_rejected(self):
        state, _detail = gs._validate_governance_id("UX-999", self.gov)
        self.assertEqual(state, "unresolvable")

    def test_review_receipt_recorded_in_ledger_is_resolvable(self):
        (self.gov / "evidence-log.md").write_text(
            "# Evidence Log\n\n"
            "| EVD-001 | 2026-01-01 | 审查回执 | REVIEW-CODE-003-R1 |\n",
            encoding="utf-8")
        state, detail = gs._validate_governance_id("REVIEW-CODE-003-R1", self.gov)
        self.assertEqual(state, "resolvable", detail)
        state, detail = gs._validate_governance_id("REVIEW-DOC-007-R1", self.gov)
        self.assertEqual(state, "unresolvable", detail)

    def test_review_receipt_file_is_resolvable(self):
        (self.gov / "review-DOC-007-R1.md").write_text(
            "# Review\n", encoding="utf-8")
        state, detail = gs._validate_governance_id("REVIEW-DOC-007-R1", self.gov)
        self.assertEqual(state, "resolvable", detail)

    def test_missing_receipt_is_rejected(self):
        state, _detail = gs._validate_governance_id("REVIEW-DOC-007-R9", self.gov)
        self.assertEqual(state, "unresolvable")


class PrefixMirrorGuardTests(unittest.TestCase):
    """Anti-drift guard: the task-family mirrors must agree.

    archive_parsing.py deliberately keeps DOC out of its evidence-migration
    gate (FEAT-074 / DEC-278 carve-out, documented at the set). The guard
    therefore pins the exact carve-out instead of pretending the three sets
    are byte-identical — any OTHER drift fails here.
    """

    def test_task_priority_and_change_triage_mirrors_are_equal(self):
        self.assertEqual(set(tp._TASK_FAMILY_PREFIXES),
                         set(ct._TASK_FAMILY_PREFIXES))

    def test_archive_parsing_mirror_differs_only_by_documented_doc_carveout(self):
        archive = set(archive_parsing._TASK_FAMILY_PREFIXES)
        tp_set = set(tp._TASK_FAMILY_PREFIXES)
        self.assertEqual(tp_set - archive, {"DOC"})
        self.assertEqual(archive - tp_set, set())

    def test_cross_entity_mirrors_are_equal(self):
        self.assertEqual(set(tp._CROSS_ENTITY_PREFIXES),
                         set(ct._CROSS_ENTITY_PREFIXES))
        self.assertEqual(set(tp._CROSS_ENTITY_PREFIXES),
                         set(archive_parsing._CROSS_ENTITY_PREFIXES))

    def test_doc_stays_in_the_archive_entity_set(self):
        # CR0-07 / design errata E-02: the DOC carve-out rests on TWO
        # premises — DOC absent from the archive task-family table and
        # present in its _OTHER_ENTITY_REF_PREFIXES (the classification
        # branch at archive_parsing.py:1010-1014). The second had no
        # assertion; a one-sided edit left it unguarded.
        self.assertIn("DOC", archive_parsing._OTHER_ENTITY_REF_PREFIXES)


# ── CLI fixture: --depends-on classification and the unit refusal ──────────
#
# CR0-02 / design S8a/S8d: the raw --depends-on text is classified first
# (kept task deps / unregistered-prefix hints / cross-entity hints); the
# kept deps must then each be an EXISTING flow-unit id, else the intake is
# refused before any write. The fixture keeps one self-invented task row
# (UX-001 / DATA-002), one task row with a unit under another id (UX-002 /
# unit FIX-200), and the builtin rows.

_CLI_TRACKER = """\
# Plan Tracker

### 优先级一览

| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |
|--------|----|------|------|---------|---------|------|
| **P1** | UX-001 | 自创前缀任务 | DATA-002 | 未规划版本 | open | ⏳ 待执行 |
| **P1** | DATA-002 | 自创前缀依赖 | — | 未规划版本 | open | ⏳ 待执行 |
| **P1** | UX-002 | 单元号不等于任务号 | — | 未规划版本 | open | ⏳ 待执行 |
| **P2** | FIX-100 | 内置前缀完成 | — | 0.1.0 | closed | ✅ 完成 |
| **P2** | FIX-101 | 已完成词 | — | 0.1.0 | closed | 已完成 |
| **P2** | CODE-003 | 回执任务行 | — | 未规划版本 | open | ⏳ 待执行 |
"""


def _cli_root(case):
    tmpdir = tempfile.mkdtemp(prefix="rel108s8cli_")
    case.addCleanup(shutil.rmtree, tmpdir, ignore_errors=True)
    root = Path(tmpdir)
    gov = root / ".governance"
    gov.mkdir(parents=True)
    (gov / "plan-tracker.md").write_text(_CLI_TRACKER, encoding="utf-8")
    (gov / "evidence-log.md").write_text("# Evidence Log\n\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], env=clean_git_env(), check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return root, gov


def _cli(root, *args):
    argv = [sys.executable, "-I", str(_VW), "change-triage",
            "--project-root", str(root), "--demand-source", "machine-signal"]
    if "--title" not in args:
        argv += ["--title", "t"]
    if "--acceptance" not in args:
        argv += ["--acceptance", "Observed in the scoped file"]
    return subprocess.run(argv + list(args), env=clean_git_env(), capture_output=True, text=True,
                          encoding="utf-8", timeout=180)


def _start_unit(root, unit, *extra):
    return subprocess.run(
        [sys.executable, "-I", str(_VW), "loop", "start",
         "--project-root", str(root), "--unit", unit, "--tier", "inner",
         "--goal", "g", "--acceptance", "a", *extra],
        capture_output=True, text=True, encoding="utf-8", timeout=180)


def _tree(root):
    # Lock files are not governance state: a refused intake may leave a
    # transient .cas.lock behind (the work order excludes them too).
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in Path(root).rglob("*")
            if path.is_file() and ".git" not in path.parts
            and not path.name.endswith(".lock")}


class DependencyUnitRefusalTests(unittest.TestCase):
    """Bind native dependencies, preserve immutable declarations, and refuse missing sources."""

    def setUp(self):
        self.root, self.gov = _cli_root(self)

    def _triage(self, *extra):
        return _cli(self.root, "--task", "NEW-001", "--priority", "P2",
                    "--version", "未规划版本", "--reason", "reading",
                    "--files", "src/a.py", *extra)

    def test_saved_hint_does_not_become_a_dependency_when_a_task_alias_appears(self):
        self.assertEqual(_start_unit(self.root, "first.work").returncode, 0)
        args = ("--depends-on", "first.work,side.project")
        original = self._triage(*args)
        self.assertEqual(original.returncode, 0, original.stdout)
        saved = json.loads(original.stdout)["analysis"]["dependency"]["dependency_entry_hints"]
        self.assertEqual(_start_unit(self.root, "later.member", "--task", "side.project").returncode, 0)
        before = _tree(self.root)
        replay = self._triage(*args)
        self.assertEqual(replay.returncode, 0, replay.stdout)
        self.assertEqual(json.loads(replay.stdout)["analysis"]["dependency"]["dependency_entry_hints"], saved)
        self.assertEqual(self._triage("--depends-on", "first.work").returncode, 0)
        self.assertEqual(self._triage("--depends-on", "side.project").returncode, 2)
        self.assertEqual(self._triage("--depends-on", "first.work,later.member").returncode, 2)
        self.assertEqual(_tree(self.root), before)

    def test_partial_hint_cannot_replace_an_explicit_cross_entity_unit_dependency(self):
        self.assertEqual(_start_unit(self.root, "RISK-731").returncode, 0)
        original = self._triage("--depends-on", "RISK-731,note.RISK-731")
        self.assertEqual(original.returncode, 0, original.stdout)
        self.assertEqual(_start_unit(self.root, "later.member", "--task", "note.RISK-731").returncode, 0)
        before = _tree(self.root)
        self.assertEqual(self._triage("--depends-on", "RISK-731,note.RISK-731").returncode, 0)
        self.assertEqual(self._triage("--depends-on", "note.RISK-731").returncode, 2)
        self.assertEqual(_tree(self.root), before)

    def test_competing_formal_registration_between_json_and_row_reads(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import loop_workflow
        from write_guard_records import _triage_write_structure_guard

        for direct in (True, False):
            with self.subTest(direct=direct):
                root, gov = _cli_root(self)
                (gov / "archive/evidence").mkdir(parents=True)
                self.assertEqual(_start_unit(root, "first.work", "--task", "UX-002").returncode, 0)
                task = "NEW-301"
                elected = []
                verify_row = ct._require_intake_row

                def publish_then_verify(governance_dir, task_id, record):
                    if task_id == task and record is None and not elected:
                        result = _cli(root, "--task", task, "--title", "g", "--acceptance", "a",
                                      "--priority", "P2", "--version", "未规划版本", "--files", "item.py",
                                      "--reason", "r", "--depends-on", "UX-002")
                        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                        elected.append(_tree(root))
                    return verify_row(governance_dir, task_id, record)

                with patch.object(ct, "_require_intake_row", publish_then_verify):
                    if direct:
                        result = loop_workflow.start(root, unit_id=task, goal="g", acceptance="a",
                                                     tier="inner", dependencies=["UX-002"], explain_replay=True)
                        self.assertEqual(result["note"], "unit_already_exists")
                    else:
                        args = SimpleNamespace(task=task, title="g", acceptance="a", priority="P2",
                                               reason="r", version="未规划版本", files="item.py",
                                               demand_source="machine-signal", depends_on="UX-002",
                                               demand_basis="", prior_art=None)
                        output = []
                        ct.cmd_change_triage(args, host_root=root, governance_dir=gov, plan_path=gov / "plan-tracker.md",
                                             read_task_rows=lambda text: [], check_write=_triage_write_structure_guard,
                                             output_json=lambda payload, **kwargs: output.append(payload))
                        self.assertTrue(output[0]["replayed"])
                self.assertEqual(elected, [_tree(root)])

    def test_task_without_unit_refused_then_accepted_after_unit_exists(self):
        before = _tree(self.root)
        done = self._triage("--depends-on", "DATA-002")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        payload = json.loads(done.stdout)
        self.assertEqual(payload["code"], "command_refused")
        details = payload["details"]
        self.assertEqual(details["cause_key"], "dependency_without_unit")
        self.assertEqual(details["dependency"], "DATA-002")
        self.assertEqual(details["dependency_kind"], "task_without_unit")
        self.assertIn("DATA-002", payload["cause"])
        self.assertIn("loop start --unit DATA-002", payload["remedy"])
        self.assertIn("--tier", payload["remedy"])
        self.assertIn("--goal", payload["remedy"])
        self.assertEqual(before, _tree(self.root), "refusal wrote to the tree")
        made = _start_unit(self.root, "DATA-002")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        again = self._triage("--depends-on", "DATA-002")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)

    def test_task_reference_freezes_all_original_members_and_replays(self):
        for name in ("followup.work", "FIX-200"):
            made = _start_unit(self.root, name, "--task", "UX-002")
            self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        result = self._triage("--depends-on", "UX-002,FIX-200")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("UX-002", json.loads(result.stdout)["analysis"]["dependency"]["blocked_by"])
        record_path = self.gov / "change-triage" / "NEW-001.json"
        original = record_path.read_bytes()
        bindings = [{"reference": "UX-002", "kind": "task", "unit_ids": ["FIX-200", "followup.work"]},
                    {"reference": "FIX-200", "kind": "unit", "unit_ids": ["FIX-200"]}]
        self.assertEqual(json.loads(original)["dependency_bindings"], bindings)
        for name in ("third.work", "UX-002"):
            self.assertEqual(_start_unit(self.root, name, "--task", "UX-002").returncode, 0)
        replay = self._triage("--depends-on", "UX-002,FIX-200")
        self.assertEqual(replay.returncode, 0, replay.stdout + replay.stderr)
        self.assertTrue(json.loads(replay.stdout)["replayed"])
        self.assertEqual(record_path.read_bytes(), original)
        unit = next(u for u in json.loads((self.gov / "flow-unit-runtime.json").read_bytes())["flow_units"]
                    if u["flow_unit_id"] == "NEW-001")
        self.assertEqual(unit["dependencies"], ["FIX-200", "followup.work"])
        self.assertEqual(unit["declared_dependencies"], ["UX-002", "FIX-200"])
        self.assertEqual(unit["dependency_bindings"], bindings)
        changed = self._triage("--depends-on", "FIX-200,followup.work")
        self.assertEqual(changed.returncode, 2, changed.stdout + changed.stderr)
        exact = _start_unit(self.root, "exact.work", "--depends-on", "UX-002")
        self.assertEqual(exact.returncode, 0, exact.stdout + exact.stderr)
        self.assertEqual(json.loads(exact.stdout)["dependencies"], ["UX-002"])

    def test_direct_start_rejects_unknown_dependencies_without_creating_lock_files(self):
        before = sorted(p.relative_to(self.root) for p in self.root.rglob("*"))
        result = _start_unit(self.root, "direct", "--depends-on", "FIX-999")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["details"]["dependency_kind"], "unknown_id")
        self.assertEqual(sorted(p.relative_to(self.root) for p in self.root.rglob("*")), before)

    def test_short_cold_orphan_reports_its_location_and_preserves_files(self):
        cold = self.gov / "archive" / "evidence" / "evidence-log-001.md"
        cold.parent.mkdir(parents=True)
        cold.write_text("# Archive\n| TRIAGE-NEW-001\n", encoding="utf-8")
        before = _tree(self.root)
        for result in (self._triage(), _start_unit(self.root, "NEW-001", "--task", "OTHER-001")):
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            cause = json.loads(result.stdout)["cause"]
            self.assertIn("evidence-log-001.md:2", cause)
            self.assertIn("NEW-001.json", cause)
            self.assertEqual(_tree(self.root), before)

    def test_full_cold_orphan_reserves_its_unit_only_and_preserves_all_locations(self):
        cold = self.gov / "archive/evidence/original.md"
        cold.parent.mkdir(parents=True)
        line, _ = ct._evidence_row("NEW-001", "NEW-001.json", "2026-01-02", "机器信号")
        cold.write_text(line, encoding="utf-8")
        before = _tree(self.root)
        for result in (self._triage(), _start_unit(self.root, "NEW-001")):
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertIn("original.md:1", json.loads(result.stdout)["cause"])
            self.assertIn("NEW-001.json", json.loads(result.stdout)["cause"])
            self.assertEqual(_tree(self.root), before)
        sibling = _start_unit(self.root, "new.round", "--task", "NEW-001")
        self.assertEqual(sibling.returncode, 0, sibling.stdout + sibling.stderr)
        self.assertEqual(cold.read_text(encoding="utf-8"), line)

    def test_direct_and_formal_freeze_even_after_an_exact_id_is_registered(self):
        for uid in ("first.work", "other.work"):
            self.assertEqual(_start_unit(self.root, uid, "--task", "alias.work").returncode, 0)
        direct = _start_unit(self.root, "NEW-001", "--depends-on", "alias.work")
        self.assertEqual(direct.returncode, 0, direct.stdout + direct.stderr)
        original = json.loads(direct.stdout)
        self.assertEqual(original["dependencies"], ["first.work", "other.work"])
        self.assertEqual(_start_unit(self.root, "third.work", "--task", "alias.work").returncode, 0)
        middle = _start_unit(self.root, "between.work", "--depends-on", "alias.work")
        self.assertEqual(json.loads(middle.stdout)["dependencies"], ["first.work", "other.work", "third.work"])
        self.assertEqual(_start_unit(self.root, "alias.work").returncode, 0)
        before = _tree(self.root)
        same = _start_unit(self.root, "NEW-001", "--depends-on", "alias.work")
        self.assertEqual(json.loads(same.stdout)["dependency_bindings"], original["dependency_bindings"])
        self.assertEqual(_tree(self.root), before)
        different = _start_unit(self.root, "NEW-001", "--depends-on", "first.work", "--depends-on", "other.work")
        self.assertEqual(json.loads(different.stdout)["details"]["cause_key"], "different_contract")
        self.assertEqual(_tree(self.root), before)
        formal = self._triage("--title", "g", "--acceptance", "a", "--depends-on", "alias.work")
        self.assertEqual(formal.returncode, 0, formal.stdout + formal.stderr)
        record = json.loads((self.gov / "change-triage/NEW-001.json").read_bytes())
        self.assertEqual(record["dependency_bindings"], original["dependency_bindings"])
        self.assertEqual(record["loop_intake"]["dependencies"], ["alias.work"])

    def test_expanded_parent_cycle_mixed_invalid_batch_and_changed_original_are_zero_write(self):
        self.assertEqual(_start_unit(self.root, "parent.work", "--task", "UX-002").returncode, 0)
        before = _tree(self.root)
        for args in (("--depends-on", "UX-002", "--parent", "parent.work"),
                     ("--depends-on", "parent.work", "--depends-on", "FIX-999")):
            result = _start_unit(self.root, "child", *args)
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertEqual(_tree(self.root), before)
        accepted = self._triage("--title", "g", "--acceptance", "a", "--depends-on", "UX-002")
        self.assertEqual(accepted.returncode, 0, accepted.stdout)
        path = self.gov / "change-triage/NEW-001.json"
        original = json.loads(path.read_bytes())
        original["loop_intake"]["goal"] = "A different previously recorded goal"
        path.write_text(json.dumps(original), encoding="utf-8")
        before = _tree(self.root)
        result = _start_unit(self.root, "NEW-001", "--depends-on", "UX-002")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(_tree(self.root), before)

    def test_missing_native_unit_recovers_only_via_its_original_cold_intake(self):
        self.assertEqual(_start_unit(self.root, "only.work", "--task", "UX-002").returncode, 0)
        runtime = self.gov / "flow-unit-runtime.json"
        source = runtime.read_bytes()
        target = self._triage("--depends-on", "UX-002")
        self.assertEqual(target.returncode, 0, target.stdout + target.stderr)
        record = self.gov / "change-triage/NEW-001.json"
        original = record.read_bytes()
        # The target was dormant and generated no event. Restore the real pre-intake runtime.
        runtime.write_bytes(source)
        self.assertEqual(_start_unit(self.root, "late.work", "--task", "UX-002").returncode, 0)
        hot = self.gov / "evidence-log.md"
        cold = self.gov / "archive/evidence/prior.md"
        cold.parent.mkdir(parents=True)
        row = next(line for line in hot.read_text(encoding="utf-8").splitlines() if line.startswith("| TRIAGE-"))
        cold.write_text(row + "\n", encoding="utf-8")
        hot.write_text("# Evidence Log\n", encoding="utf-8")
        before = _tree(self.root)
        attempt = _start_unit(self.root, "NEW-001", "--depends-on", "UX-002")
        self.assertEqual(attempt.returncode, 2, attempt.stdout)
        self.assertIn("original change-triage", json.loads(attempt.stdout)["cause"])
        self.assertEqual(_tree(self.root), before)
        for malformed in (row.replace("NEW-001.json | change-triage", "incorrect.json | change-triage"),
                          row + "\n" + row):
            cold.write_text(malformed + "\n", encoding="utf-8")
            broken = _tree(self.root)
            result = self._triage("--depends-on", "UX-002")
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertIn("prior.md:", json.loads(result.stdout)["cause"])
            self.assertEqual(_tree(self.root), broken)
        cold.write_text(row + "\n", encoding="utf-8")
        done = self._triage("--depends-on", "UX-002")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(json.loads(done.stdout)["replayed"])
        self.assertEqual(record.read_bytes(), original)
        self.assertNotIn("TRIAGE", hot.read_text(encoding="utf-8"))
        unit = next(u for u in json.loads(runtime.read_bytes())["flow_units"] if u["flow_unit_id"] == "NEW-001")
        self.assertEqual(unit["dependencies"], ["only.work"])

    def test_corrupt_bindings_block_full_and_lightweight_native_readers(self):
        import copy
        from checks.flow_unit_runtime_v2 import native_origin_issue, validate_native_loop_payload

        for uid in ("first.work", "other.work"):
            self.assertEqual(_start_unit(self.root, uid, "--task", "UX-002").returncode, 0)
        self.assertEqual(_start_unit(self.root, "target", "--depends-on", "UX-002").returncode, 0)
        runtime = self.gov / "flow-unit-runtime.json"
        original = json.loads(runtime.read_bytes())
        for mutation in ("missing edge", "extra edge", "wrong owner", "missing declaration", "null binding"):
            with self.subTest(mutation=mutation):
                state = copy.deepcopy(original)
                target = state["flow_units"][-1]
                if mutation == "missing edge":
                    target["dependencies"].pop()
                elif mutation == "extra edge":
                    target["dependencies"].append("target")
                elif mutation == "wrong owner":
                    state["flow_units"][0]["task_id"] = "wrong"
                elif mutation == "missing declaration":
                    del target["declared_dependencies"]
                else:
                    target["dependency_bindings"] = None
                self.assertIn("target", native_origin_issue(state))
                self.assertTrue(any("target" in issue for issue in validate_native_loop_payload(state)))
                runtime.write_text(json.dumps(state), encoding="utf-8")
                before = _tree(self.root)
                call = [sys.executable, "-I", str(_VW), "loop", "step",
                        "--project-root", str(self.root), "--unit", "target", "--phase", "act"]
                result = subprocess.run(call, capture_output=True, text=True, encoding="utf-8", timeout=30)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(_tree(self.root), before)

    def test_unknown_id_refused_without_triage_guidance(self):
        before = _tree(self.root)
        done = self._triage("--depends-on", "FIX-999")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        payload = json.loads(done.stdout)
        details = payload["details"]
        self.assertEqual(payload["code"], "command_refused")
        self.assertEqual(details["cause_key"], "dependency_without_unit")
        self.assertEqual(details["dependency_kind"], "unknown_id")
        self.assertEqual(details["dependency"], "FIX-999")
        self.assertIn("核对依赖号", payload["remedy"])
        self.assertNotIn("受理", payload["remedy"])
        self.assertEqual(before, _tree(self.root))

    def test_lost_runtime_state_refused_with_state_is_missing(self):
        # Guard case: the runtime file is gone but the event journal proves
        # execution history — never "no units", the loop-start refusal
        # verbatim (design S8d: green before and after).
        (self.gov / "loop-event-log.jsonl").write_text(
            '{"event": "start"}\n', encoding="utf-8")
        before = _tree(self.root)
        done = self._triage("--depends-on", "DATA-002")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("state is missing", json.loads(done.stdout)["cause"])
        self.assertEqual(before, _tree(self.root))


class DependencyClassificationTests(unittest.TestCase):
    """CR0-02: classify first, then (only) the kept deps face the unit check."""

    def test_classify_splits_three_faces_first_seen_order(self):
        result = ct.classify_dep_refs(
            "NOPE-001, RISK-039, UX-001, DATA-002, REVIEW-FIX-100",
            frozenset({"UX-001", "DATA-002"}))
        self.assertEqual(result["deps"], ["UX-001", "DATA-002"])
        self.assertEqual(result["unregistered_prefix_deps"],
                         ["NOPE-001", "UX-001", "DATA-002"])
        self.assertEqual(result["cross_entity_refs"], ["RISK-039"])

    def test_archived_self_invented_prefix_is_a_task_not_a_hint(self):
        result = ct.classify_dep_refs(
            "ARCH-001, NOPE-001", frozenset({"ARCH-001"}), frozenset())
        self.assertEqual(result["deps"], ["ARCH-001"])
        self.assertEqual(result["unregistered_prefix_deps"], ["NOPE-001"])

    def test_split_dep_ids_is_the_thin_wrapper(self):
        self.assertEqual(
            ct.split_dep_ids("NOPE-001, RISK-039, DATA-002",
                             frozenset({"DATA-002"})),
            ["DATA-002"])


class DependsOnHintOutputTests(unittest.TestCase):
    """CR0-02 (2): both hint keys land in the output and the record."""

    def setUp(self):
        self.root, self.gov = _cli_root(self)

    def test_cli_lists_dropped_refs_and_still_accepts(self):
        made = _start_unit(self.root, "DATA-002")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        done = _cli(self.root, "--task", "NEW-002", "--priority", "P2",
                    "--version", "未规划版本", "--reason", "reading",
                    "--files", "src/a.py",
                    "--depends-on", "NOPE-001, RISK-039, DATA-002")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        dependency = json.loads(done.stdout)["analysis"]["dependency"]
        self.assertEqual(dependency["unregistered_prefix_deps"],
                         ["NOPE-001", "DATA-002"])
        self.assertEqual(dependency["cross_entity_refs"], ["RISK-039"])
        self.assertNotIn("NOPE-001", dependency["blocked_by"])
        self.assertNotIn("RISK-039", dependency["blocked_by"])
        record = json.loads(
            (self.gov / "change-triage" / "NEW-002.json").read_text(encoding="utf-8"))
        self.assertEqual(record["analysis"]["dependency"]["unregistered_prefix_deps"],
                         ["NOPE-001", "DATA-002"])
        self.assertEqual(record["analysis"]["dependency"]["cross_entity_refs"],
                         ["RISK-039"])

    def test_replay_of_a_record_with_the_new_keys_still_matches(self):
        made = _start_unit(self.root, "DATA-002")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        args = ("--task", "NEW-003", "--priority", "P2", "--version", "未规划版本",
                "--reason", "reading", "--files", "src/a.py",
                "--depends-on", "NOPE-001, DATA-002")
        first = _cli(self.root, *args)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        replay = _cli(self.root, *args)
        self.assertEqual(replay.returncode, 0, replay.stdout + replay.stderr)
        self.assertTrue(json.loads(replay.stdout)["replayed"])


class ReceiptIdentityTests(unittest.TestCase):
    """CR0-12 (d)(f): receipts never consult the task table."""

    def setUp(self):
        self.tmpdir = _mkdtemp(self, "rel108s8r_")
        self.addCleanup(shutil.rmtree, self.tmpdir, ignore_errors=True)
        self.gov = Path(self.tmpdir) / ".governance"
        self.gov.mkdir(parents=True)
        (self.gov / "plan-tracker.md").write_text(_CLI_TRACKER, encoding="utf-8")
        (self.gov / "evidence-log.md").write_text("# Evidence Log\n\n", encoding="utf-8")

    def test_task_row_without_receipt_still_refused(self):
        # CODE-003 is a live task row; the RECEIPT is what must exist.
        state, detail = gs._validate_governance_id("REVIEW-CODE-003-R1", self.gov)
        self.assertEqual(state, "unresolvable", detail)

    def test_mixed_case_slug_resolves_from_the_file_face_or_the_ledger_face(self):
        # The file-name candidates are only the lowercase and the uppercase
        # spellings and whether a mixed-case file hits is a filesystem
        # property, so measure it here in the receipt's directory.
        (self.gov / "CaseProbe.txt").write_text("x", encoding="utf-8")
        file_face_finds_mixed_case = (self.gov / "caseprobe.txt").is_file()
        (self.gov / "review-CODE-003-R1-Reviewer.md").write_text(
            "# Review\n", encoding="utf-8")
        state, detail = gs._validate_governance_id("REVIEW-CODE-003-R1-REVIEWER", self.gov)
        self.assertEqual(
            state,
            "resolvable" if file_face_finds_mixed_case else "unresolvable",
            detail)
        state, detail = gs._validate_governance_id("REVIEW-CODE-003-R1-REVIEWER2", self.gov)
        self.assertEqual(state, "unresolvable", detail)
        (self.gov / "evidence-log.md").write_text(
            "# Evidence Log\n\n| EVD-001 | 2026-01-01 | 审查回执 "
            "| REVIEW-CODE-003-R1-REVIEWER2 |\n", encoding="utf-8")
        state, detail = gs._validate_governance_id("REVIEW-CODE-003-R1-REVIEWER2", self.gov)
        self.assertEqual(state, "resolvable", detail)


class KnownTaskIdsCallGuardTests(unittest.TestCase):
    """CR0-02 (3): no call site may rely on the `known_task_ids` default.

    The guarded function set is DERIVED from the scanned sources (any
    function with a `known_task_ids` parameter that has a default), never
    hand-written. Scope: infra top-level + the checks subpackage, no tests,
    no fixtures, no __pycache__.
    """

    def _scanned_files(self):
        files = sorted(_INFRA_DIR.glob("*.py"))
        files += sorted((_INFRA_DIR / "checks").glob("*.py"))
        return [p for p in files if "tests" not in p.parts
                and "__pycache__" not in p.parts]

    @staticmethod
    def _defaulted_param_index(node):
        args = node.args
        positional = list(args.posonlyargs) + list(args.args)
        defaulted = positional[len(positional) - len(args.defaults):]
        for index, arg in enumerate(positional):
            if arg.arg == "known_task_ids" and arg in defaulted:
                return index
        if any(arg.arg == "known_task_ids" for arg in args.kwonlyargs):
            return None  # keyword-only: a positional argument can never pass it
        return None

    def test_every_call_passes_known_task_ids(self):
        trees = {}
        targets = {}
        for path in self._scanned_files():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            trees[path] = tree
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    index = self._defaulted_param_index(node)
                    if index is not None:
                        targets[node.name] = index
        offenders = []
        for path, tree in trees.items():
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = (node.func.id if isinstance(node.func, ast.Name)
                        else node.func.attr if isinstance(node.func, ast.Attribute)
                        else None)
                if name not in targets:
                    continue
                if any(k.arg == "known_task_ids" for k in node.keywords):
                    continue
                if len(node.args) > targets[name]:
                    continue
                offenders.append("{0}:{1} {2}".format(path.name, node.lineno, name))
        self.assertEqual(offenders, [])


_HELP_EXPECTED = (
    "Comma-separated prerequisite references (e.g. --depends-on FIX-123). An exact unit ID takes priority. "
    "Otherwise an exact task ID binds all of its current units. Every bound unit must complete. "
    "If a task shares a unit ID, list individual unit IDs to wait for the other units. "
    "Replaying an intake keeps its original members. Tasks without a unit and unknown task IDs are refused. "
    "Non-task references such as RISK-/DEC- are listed as hints. Other text is checked for task IDs; "
    "unmatched or partial entries are reported as hints.")


class DependsOnHelpTests(unittest.TestCase):
    """Ruling A (a1): the help string is pinned verbatim."""

    def test_change_triage_depends_on_help_is_pinned(self):
        import workflow_cli_operations as wco
        parser = argparse.ArgumentParser()
        subs = parser.add_subparsers()
        wco.register_change_requests(subs)
        action = next(
            item for item in subs.choices["change-triage"]._actions
            if "--depends-on" in item.option_strings)
        self.assertEqual(action.help, _HELP_EXPECTED)


class DependsOnLiveSubsetTests(unittest.TestCase):
    """Ruling B: the third argument (live rows) is passed explicitly.

    Deleting the live subset from cmd_change_triage's classify call makes the
    first case red (the archived self-invented task is then "known" but not
    "live", and the default lists it).
    """

    def setUp(self):
        self.root, self.gov = _cli_root(self)
        archive = self.gov / "archive"
        archive.mkdir(parents=True, exist_ok=True)
        (archive / "index.md").write_text(
            "# Archive\n\n## Task 索引\n\n| ID | 状态 | 版本 |\n"
            "|----|------|------|\n| ARCH-001 | ✅ 完成 | 0.1.0 |\n",
            encoding="utf-8")
        made = _start_unit(self.root, "ARCH-001")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)

    def _triage(self, task, dep):
        return _cli(self.root, "--task", task, "--priority", "P2",
                    "--version", "未规划版本", "--reason", "r",
                    "--files", "src/a.py", "--depends-on", dep)

    def test_archived_self_invented_dep_is_not_a_hint(self):
        done = self._triage("NEW-900", "ARCH-001")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        dependency = json.loads(done.stdout)["analysis"]["dependency"]
        self.assertEqual(dependency["unregistered_prefix_deps"], [])

    def test_live_row_self_invented_dep_is_listed(self):
        (self.gov / "plan-tracker.md").write_text(
            _CLI_TRACKER + "| **P2** | ARCH-002 | 活体自创前缀行 | — "
            "| 未规划版本 | open | ⏳ 待执行 |\n", encoding="utf-8")
        made = _start_unit(self.root, "ARCH-002")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        done = self._triage("NEW-901", "ARCH-002")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        dependency = json.loads(done.stdout)["analysis"]["dependency"]
        self.assertEqual(dependency["unregistered_prefix_deps"], ["ARCH-002"])


class ExactDependencyEntryTests(unittest.TestCase):
    """Verify change-triage with actual public work-unit registrations."""

    def setUp(self):
        self.root, self.gov = _cli_root(self)

    def start(self, unit, *args):
        result = _start_unit(self.root, unit, *args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def accept(self, task, entry, title="t"):
        # FIX-721 (P11): reusing an id that already has a task-table row
        # requires the row's title; mismatched-title reuse is refused.
        result = _cli(self.root, "--task", task, "--title", title, "--priority", "P2",
                      "--version", "未规划版本", "--reason", "Observe dependency acceptance",
                      "--files", "src/a.py", "--depends-on", entry)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        summary = json.loads(result.stdout)
        path = self.gov / "change-triage" / (task + ".json")
        return summary, json.loads(path.read_bytes())

    def test_existing_numberless_and_suffixed_units_are_kept_exactly(self):
        self.start("notes.anchor", "--task", "UX-002")
        self.start("FIX-100-r1", "--task", "DATA-002")
        summary, saved = self.accept("NEW-910", "notes.anchor, FIX-100-r1")
        self.assertEqual(saved["depends_on"], ["notes.anchor", "FIX-100-r1"])
        self.assertEqual(saved["loop_intake"]["dependencies"], saved["depends_on"])
        self.assertEqual(summary["analysis"]["dependency"]["blocked_by"], saved["depends_on"])

    def test_exact_unit_status_wins_over_equally_named_hot_row(self):
        self.start("FIX-100", "--task", "UX-002")
        finished = "satisfied.unit"
        self.start(finished, "--task", "DATA-002", "--check-command",
                   json.dumps([sys.executable, "-c", "print('ready')"]), "--expect-output", "ready")
        checked = subprocess.run(
            [sys.executable, "-I", str(_VW), "loop", "verify", "--project-root", str(self.root),
             "--unit", finished],
            capture_output=True, text=True, encoding="utf-8", timeout=180)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        units = json.loads((self.gov / "flow-unit-runtime.json").read_bytes())["flow_units"]
        self.assertEqual({u["flow_unit_id"]: u["runtime_status"] for u in units},
                         {"FIX-100": "active", finished: "completed"})
        summary, saved = self.accept("NEW-911", f"{finished}, FIX-100")
        self.assertEqual(saved["depends_on"], [finished, "FIX-100"])
        self.assertEqual(summary["analysis"]["dependency"]["blocked_by"], ["FIX-100"])

    def test_every_unread_entry_and_partial_token_is_disclosed(self):
        self.start("FIX-123")
        entries = "typo.unit, REVIEW-FIX-123;说明文字, FIX-123-r1, 用 FIX-123 与 DEC-039"
        summary, saved = self.accept("NEW-912", entries)
        analysis = summary["analysis"]["dependency"]
        hints = analysis["dependency_entry_hints"]
        self.assertEqual([item["entry"] for item in hints],
                         ["typo.unit", "REVIEW-FIX-123", "说明文字", "FIX-123-r1", "用 FIX-123 与 DEC-039"])
        self.assertEqual([item["matched_ids"] for item in hints],
                         [[], [], [], ["FIX-123"], ["FIX-123", "DEC-039"]])
        self.assertIn("其余", hints[-1]["detail"])
        self.assertEqual(analysis["cross_entity_refs"], ["DEC-039"])
        self.assertEqual(saved["analysis"]["dependency"]["dependency_entry_hints"], hints)
        self.assertEqual(saved["depends_on"], ["FIX-123"])


    def test_completed_same_task_sibling_is_preserved_as_a_unit_edge(self):
        sibling = "ready.anchor"
        self.start(sibling, "--task", "UX-002", "--check-command",
                   json.dumps([sys.executable, "-c", "print('ready')"]), "--expect-output", "ready")
        checked = subprocess.run(
            [sys.executable, "-I", str(_VW), "loop", "verify", "--project-root", str(self.root),
             "--unit", sibling],
            capture_output=True, text=True, encoding="utf-8", timeout=180)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        # FIX-721 (P11): UX-002's task-table title is 单元号不等于任务号.
        summary, saved = self.accept("UX-002", sibling, title="单元号不等于任务号")
        dependency = summary["analysis"]["dependency"]
        self.assertEqual(dependency["blocked_by"], [])
        self.assertFalse(dependency["new_task_cycle"])
        self.assertEqual(saved["depends_on"], [sibling])
        self.assertEqual(saved["loop_intake"]["dependencies"], [sibling])
        units = json.loads((self.gov / "flow-unit-runtime.json").read_bytes())["flow_units"]
        by_unit = {unit["flow_unit_id"]: unit for unit in units}
        self.assertEqual(by_unit[sibling]["runtime_status"], "completed")
        self.assertEqual(by_unit["UX-002"]["dependencies"], [sibling])

    def test_unfinished_same_task_sibling_and_real_cycles_remain_refused(self):
        for request, status in (("active.anchor", "active"), ("waiting.anchor", "dormant")):
            with self.subTest(sibling_state=status):
                self.root, self.gov = _cli_root(self)
                extras = ()
                if status == "dormant":
                    self.start("open.anchor", "--task", "DATA-002")
                    extras = ("--depends-on", "open.anchor")
                self.start(request, "--task", "UX-002", *extras)
                units = json.loads((self.gov / "flow-unit-runtime.json").read_bytes())["flow_units"]
                self.assertEqual({unit["flow_unit_id"]: unit["runtime_status"] for unit in units}[request], status)
                # FIX-721 (P11): use the task-table titles so the cycle guard
                # itself is still reached instead of the title-conflict refusal.
                self.assert_cycle_refusal("UX-002", request, title="单元号不等于任务号")

        self.root, self.gov = _cli_root(self)
        self.start("UX-001")
        self.assert_cycle_refusal("DATA-002", "UX-001", title="自创前缀依赖")

        self.root, self.gov = _cli_root(self)
        self.start("UX-002")
        self.assert_cycle_refusal("UX-002", "UX-002", title="单元号不等于任务号")

    def assert_cycle_refusal(self, task, dependency, title=None):
        before = _tree(self.root)
        title_args = ("--title", title) if title is not None else ()
        result = _cli(self.root, "--task", task, *title_args, "--priority", "P2",
                      "--version", "未规划版本", "--reason", "Check the actual cycle guard",
                      "--files", "src/a.py", "--depends-on", dependency)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["code"], "command_refused")
        self.assertEqual(_tree(self.root), before)

    def test_mixed_exact_unit_and_risk_reference_keep_both_classifications(self):
        cases = (("RISK-850, 根据 RISK-850", ["RISK-850"], True),
                 ("根据 RISK-850, RISK-850", ["RISK-850"], True),
                 ("RISK-850", [], False), ("根据 RISK-850", ["RISK-850"], True))
        for entry, cross_refs, partial in cases:
            with self.subTest(entry=entry):
                self.root, self.gov = _cli_root(self)
                self.start("RISK-850", "--task", "UX-002")
                actual, stored = self.accept("NEW-913", entry)
                analysis = actual["analysis"]["dependency"]
                self.assertEqual(analysis["cross_entity_refs"], cross_refs)
                hints = analysis.get("dependency_entry_hints", [])
                self.assertEqual([item["entry"] for item in hints], ["根据 RISK-850"] if partial else [])
                self.assertEqual(stored["analysis"]["dependency"]["cross_entity_refs"], cross_refs)
                self.assertEqual(stored["analysis"]["dependency"].get("dependency_entry_hints", []), hints)
                self.assertEqual(stored["depends_on"], [] if entry == "根据 RISK-850" else ["RISK-850"])


    def test_accepted_same_task_siblings_release_or_block_by_the_actual_unit(self):
        for expected_status, sibling in (("completed", "ready.anchor"), ("active", "FIX-799"),
                                         ("dormant", "wait.anchor")):
            with self.subTest(status=expected_status):
                self.root, self.gov = _cli_root(self)
                owner = "NEW-745"
                options = ()
                if expected_status == "completed":
                    options = ("--check-command", json.dumps([sys.executable, "-c", "print('ready')"]),
                               "--expect-output", "ready")
                elif expected_status == "dormant":
                    self.start("preflight.anchor", "--task", owner)
                    options = ("--depends-on", "preflight.anchor")
                else:
                    archive = self.gov / "archive"
                    archive.mkdir()
                    (archive / "index.md").write_text(
                        "## Task 索引\n| ID | 状态 |\n| FIX-799 | 已完成 |\n", encoding="utf-8")
                self.start(sibling, "--task", owner, *options)
                if expected_status == "completed":
                    verified = subprocess.run(
                        [sys.executable, "-I", str(_VW), "loop", "verify",
                         "--project-root", str(self.root), "--unit", sibling],
                        capture_output=True, text=True, encoding="utf-8", timeout=180)
                    self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)

                received, record = self.accept(owner, sibling)
                self.assertTrue(received["task_row_missing"])
                self.assertEqual(record["depends_on"], [sibling])
                self.assertEqual(record["loop_intake"]["dependencies"], [sibling])
                runtime = json.loads((self.gov / "flow-unit-runtime.json").read_bytes())
                units = {unit["flow_unit_id"]: unit for unit in runtime["flow_units"]}
                self.assertEqual(units[sibling]["runtime_status"], expected_status)
                tracker = self.gov / "plan-tracker.md"
                header = _CLI_TRACKER.split("| **P1**", 1)[0]
                for cell in ("—", sibling):
                    with self.subTest(dependency_cell=cell):
                        tracker.write_text(header +
                            f"| P2 | {owner} | Decide readiness | {cell} | 未规划版本 | open | ⏳ 待执行 |\n",
                            encoding="utf-8")
                        report, _ = tp.read_project_priority_report(
                            tracker.read_text(encoding="utf-8"), self.gov)
                        self.assertEqual(report.cycles, [])
                        self.assertEqual(report.dependency_graph[owner], ())
                        self.assertEqual(report.dependency_warnings, ())
                        if expected_status == "completed":
                            self.assertEqual([task.task_id for task in report.recommended_next], [owner])
                        else:
                            self.assertEqual(report.recommended_next, [])
                            blocked, = report.blocked
                            self.assertEqual(blocked.blocking_dependencies, (sibling,))
                            self.assertEqual(report.unblock_recommendation.root_task_id, sibling)
                            self.assertIn("flow unit", report.unblock_recommendation.reason)

    def test_internal_runtime_order_needs_a_task_declaration_to_affect_readiness(self):
        owner = "UX-002"
        sibling = "primary.preflight"
        self.start(sibling, "--task", owner)
        self.start(owner, "--task", owner, "--depends-on", sibling)
        tracker = self.gov / "plan-tracker.md"
        original = tracker.read_text(encoding="utf-8")
        report, _ = tp.read_project_priority_report(original, self.gov)
        self.assertIn(owner, [task.task_id for task in report.unblocked])
        named = original.replace("| UX-002 | 单元号不等于任务号 | —",
                                 f"| UX-002 | 单元号不等于任务号 | {sibling}")
        report, _ = tp.read_project_priority_report(named, self.gov)
        blocker = next(row for row in report.blocked if row.task.task_id == owner)
        self.assertEqual(blocker.blocking_dependencies, (sibling,))
        self.assertEqual(report.cycles, [])


class ArchiveReadDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.root, self.gov = _cli_root(self)
        self.archive = self.gov / "archive"
        self.archive.mkdir()
        self.index = self.archive / "index.md"

    def snapshot(self):
        return {p.relative_to(self.gov): p.read_bytes() if p.is_file() else None
                for p in self.gov.rglob("*")}

    def write_index(self):
        self.index.write_text("# Archive\n\n## Task 索引\n\n"
                              "| FIX-890 | ✅ 完成 | 0.1.0 |\n"
                              "| ZZQ-891 | ✅ 完成 | 0.1.0 |\n", encoding="utf-8")

    def triage(self, *args):
        return _cli(self.root, "--task", "FIX-898", "--priority", "P2", "--files", "src/a.py", *args)

    def assert_errors(self, errors, expected):
        self.assertEqual([(e["reader"], e["path"], e["exception_type"]) for e in errors], expected)
        for e in errors:
            self.assertEqual(set(e), {"reader", "path", "exception_type", "message"})
            self.assertTrue(e["message"])

    def test_real_intake_refusal_success_and_replay_keep_the_current_diagnostic(self):
        records = self.gov / "change-triage"
        records.mkdir()
        (records / "FIX-890.json").write_text(
            json.dumps({"task_id": "FIX-890", "files": ["src/a.py"]}), encoding="utf-8")
        self.index.write_bytes(b"\xff")
        before = self.snapshot()
        for ref, kind in (("FIX-890", "unknown_id"), ("DATA-002", "task_without_unit")):
            with self.subTest(ref=ref):
                result = self.triage("--depends-on", ref)
                self.assertEqual(result.returncode, 2, result.stdout)
                reply = json.loads(result.stdout)
                self.assertEqual(reply["code"], "command_refused")
                details = reply["details"]
                self.assertEqual((details["dependency"], details["dependency_kind"], details["cause_key"]),
                                 (ref, kind, "dependency_without_unit"))
                self.assert_errors(details["archive_read_errors"],
                                   [("read_archive_index_completed_ids", ".governance/archive/index.md",
                                     "UnicodeDecodeError")])
                self.assertEqual(self.snapshot(), before)

        request = ("--depends-on", "ZZQ-891")
        result = self.triage(*request)
        self.assertEqual(result.returncode, 0, result.stdout)
        reply = json.loads(result.stdout)
        self.assertEqual(reply["analysis"]["dependency"]["unregistered_prefix_deps"], ["ZZQ-891"])
        self.assertEqual([row["task_id"] for row in reply["analysis"]["conflicts"]], ["FIX-890"])
        first_errors = reply["archive_read_errors"]
        self.assert_errors(first_errors, [("read_archive_index_completed_ids",
                                          ".governance/archive/index.md", "UnicodeDecodeError")])
        self.assertNotIn(b"archive_read_errors", (records / "FIX-898.json").read_bytes())
        before = self.snapshot()
        result = self.triage(*request)
        self.assertEqual(result.returncode, 0, result.stdout)
        replay = json.loads(result.stdout)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["archive_read_errors"], first_errors)
        self.assertEqual(self.snapshot(), before)
        self.write_index()
        before = self.snapshot()
        result = self.triage(*request)
        # Repairing the index now proves ZZQ-891 is an actual task with no unit.
        # Preserve the existing classification, since it changes the declaration.
        self.assertEqual(result.returncode, 2, result.stdout)
        reply = json.loads(result.stdout)
        self.assertEqual(reply["details"]["dependency_kind"], "task_without_unit")
        self.assertNotIn("archive_read_errors", reply["details"])
        self.assertEqual(self.snapshot(), before)

    def test_same_declaration_replay_reads_the_repaired_index(self):
        self.index.write_bytes(b"\xff")
        result = self.triage()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(len(json.loads(result.stdout)["archive_read_errors"]), 1)
        self.write_index()
        before = self.snapshot()
        result = self.triage()
        self.assertEqual(result.returncode, 0, result.stdout)
        reply = json.loads(result.stdout)
        self.assertTrue(reply["replayed"])
        self.assertNotIn("archive_read_errors", reply)
        self.assertEqual(self.snapshot(), before)

    def test_intake_uses_the_archive_published_before_the_write_lock(self):
        from concurrent.futures import ThreadPoolExecutor

        from loop_event_log import _cross_process_lock
        from loop_paro_engine import _commit_lock

        # Signal after preflight and before the real writer acquires its lock.
        # Publish both facts in that window. The volume reader can already
        # prove the task exists before the index is rebuilt.
        observe_lock = """
import os
from pathlib import Path
import runpy
import sys

def observe(frame, event, arg):
    if (event == "call" and frame.f_code.co_name == "_cross_process_lock"
            and Path(frame.f_locals["path"]).name == "flow-unit-runtime.json"):
        sys.setprofile(None)
        print(f"preflight-complete {os.getpid()}", flush=True)

sys.argv = sys.argv[1:]
sys.setprofile(observe)
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        python = [sys.executable, "-I", "-B", "-X", "utf8"]
        for starting_index in ("healthy", "bad UTF-8"):
            with self.subTest(starting_index=starting_index):
                root, gov = _cli_root(self)
                archive = gov / "archive"
                archive.mkdir()
                publisher = [*python, str(_INFRA_DIR / "archive.py"), "--project-root", str(root)]
                initial = subprocess.run(
                    [*publisher, "build-index"], cwd=root, capture_output=True, encoding="utf-8", timeout=30,
                )
                self.assertEqual(initial.returncode, 0, initial.stdout + initial.stderr)
                index = archive / "index.md"
                self.assertNotIn("ZZQ-891", index.read_text(encoding="utf-8"))
                if starting_index == "bad UTF-8":
                    index.write_bytes(b"\xff")
                volume = archive / "tasks/legacy-v0.1.0.md"

                runtime = gov / "flow-unit-runtime.json"
                command = [
                    *python, "-c", observe_lock, str(_VW), "--project-root", str(root), "change-triage",
                    "--demand-source", "machine-signal", "--task", "FIX-898", "--title", "Archive classification",
                    "--priority", "P2", "--files", "src/a.py", "--acceptance", "Classification follows the rebuilt index",
                    "--depends-on", "ZZQ-891",
                ]
                with ThreadPoolExecutor(max_workers=1) as reader:
                    with _cross_process_lock(runtime), _commit_lock(runtime):
                        intake = subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE,
                                                  stderr=subprocess.PIPE, text=True, encoding="utf-8")
                        try:
                            signal = reader.submit(intake.stdout.readline).result(timeout=15)
                            self.assertEqual(signal.strip(), f"preflight-complete {intake.pid}")
                            volume.write_text(
                                "### v0.1.0 — 完成\n\n"
                                "| **P2** | ZZQ-891 | 原任务 | — | 0.1.0 | closed | ✅ 完成 |\n",
                                encoding="utf-8",
                            )
                            rebuilt = subprocess.run(
                                [*publisher, "rebuild-index"], cwd=root, capture_output=True, encoding="utf-8", timeout=30,
                            )
                            self.assertEqual(rebuilt.returncode, 0, rebuilt.stdout + rebuilt.stderr)
                            self.assertIn("ZZQ-891", tp.read_archive_index_completed_ids(gov))
                            published = _tree(gov)
                        except BaseException:
                            intake.kill()
                            intake.wait(timeout=15)
                            intake.stdout.close()
                            intake.stderr.close()
                            raise
                    try:
                        stdout, stderr = intake.communicate(timeout=30)
                    finally:
                        if intake.poll() is None:
                            intake.kill()
                            intake.communicate()
                self.assertEqual(intake.returncode, 2, stdout + stderr)
                reply = json.loads(stdout)
                details = reply["details"]
                self.assertEqual((details["dependency"], details["dependency_kind"], details["cause_key"]),
                                 ("ZZQ-891", "task_without_unit", "dependency_without_unit"))
                self.assertNotIn("archive_read_errors", details)
                self.assertEqual(_tree(gov), published)

    def test_real_governance_id_refusal_records_only_its_own_archive_read_errors(self):
        self.index.write_bytes(b"\xff")
        before = self.snapshot()
        common = [sys.executable, "-I", str(_VW), "--project-root", str(self.root), "evidence-append",
                  "--task", "FIX-890", "--type", "test", "--description",
                  "目标对齐：验证真实归档读错误属于当前证据引用，并且拒绝不会创建机器证据或写入锁。",
                  "--basis", "Observed in the fixture", "--artifacts", "report.md",
                  "--operation-id", "op-11111111111111111111111111111111"]
        for references, damaged in (("governance_id:ZZQ-891", True),
                                    ("governance_id:DATA-002;repo_file:absent.md", False)):
            with self.subTest(references=references):
                result = subprocess.run([*common, "--refs", references], cwd=self.root, capture_output=True,
                                        text=True, encoding="utf-8", timeout=45)
                self.assertEqual(result.returncode, 2, result.stdout)
                reply = json.loads(result.stdout)
                self.assertEqual(reply["code"], "cross_record_violation")
                if damaged:
                    self.assertIn("unknown governance id family 'ZZQ'", reply["detail"])
                    self.assert_errors(reply["details"]["archive_read_errors"],
                                       [("read_archive_index_completed_ids", ".governance/archive/index.md",
                                         "UnicodeDecodeError")])
                else:
                    self.assertIn("repo_file:absent.md", reply["detail"])
                    self.assertNotIn("archive_read_errors", reply["details"])
                self.assertEqual(self.snapshot(), before)

    def test_each_archive_reader_keeps_its_own_success_and_error_paths(self):
        self.write_index()
        tasks = self.archive / "tasks"
        tasks.mkdir()
        (tasks / "a.md").write_text("| FIX-892 | t | v | s | o | w | x | y | z | 已完成 |\n",
                                    encoding="utf-8")
        for name in ("b.md", "c.md"):
            (tasks / name).write_bytes(b"\xff")
        errors = []
        index_ids, completed = ct._archive_completion(self.gov, archive_read_errors=errors)
        self.assertIn("FIX-890", index_ids & completed)
        self.assertNotIn("FIX-892", completed)
        self.assert_errors(errors, [("GovernanceDataSource.get_all_completed_task_ids",
                                    f".governance/archive/tasks/{name}", "UnicodeDecodeError")
                                   for name in ("b.md", "c.md")])
        self.index.write_bytes(b"\xff")
        errors = []
        index_ids, completed = ct._archive_completion(self.gov, archive_read_errors=errors)
        self.assertFalse({"FIX-890", "FIX-892"} & completed)
        self.assertEqual(len(errors), 3)
        for name in ("b.md", "c.md"):
            (tasks / name).unlink()
        errors = []
        index_ids, completed = ct._archive_completion(self.gov, archive_read_errors=errors)
        self.assertFalse(index_ids)
        self.assertIn("FIX-892", completed)
        self.assert_errors(errors, [("read_archive_index_completed_ids",
                                    ".governance/archive/index.md", "UnicodeDecodeError")])

    def test_index_absence_empty_content_and_real_io_errors_are_distinguished(self):
        from unittest.mock import patch

        errors = []
        tasks = self.archive / "tasks"
        tasks.mkdir()
        tp.read_archive_index_completed_ids(self.gov, archive_read_errors=errors)
        self.assertFalse(errors)
        (tasks / "a.md").write_text("Archive material\n", encoding="utf-8")
        tp.read_archive_index_completed_ids(self.gov, archive_read_errors=errors)
        self.assert_errors(errors, [("read_archive_index_completed_ids",
                                    ".governance/archive/index.md", "FileNotFoundError")])
        errors.clear()
        for valid in ("", "## Evidence 索引\n\n| EVD-903 | 已完成 |\n",
                      "## Task 索引\n\n| FIX-890 | 待执行 |\n"):
            self.index.write_text(valid, encoding="utf-8")
            self.assertEqual(tp.read_archive_index_completed_ids(self.gov, archive_read_errors=errors), frozenset())
            self.assertFalse(errors)
        self.index.unlink()
        self.index.mkdir()
        tp.read_archive_index_completed_ids(self.gov, archive_read_errors=errors)
        self.assert_errors(errors, [("read_archive_index_completed_ids",
                                    ".governance/archive/index.md", "IsADirectoryError")])
        self.index.rmdir()
        self.write_index()
        real_iteration = Path.iterdir

        def unreadable(path):
            if path == tasks:
                raise PermissionError("could not list task volumes")
            return real_iteration(path)

        errors.clear()
        with patch.object(Path, "iterdir", unreadable):
            index_ids, completed = ct._archive_completion(self.gov, archive_read_errors=errors)
        self.assertEqual(index_ids, completed)
        self.assert_errors(errors, [("GovernanceDataSource.get_all_completed_task_ids",
                                    ".governance/archive/tasks", "PermissionError")])

        volume = tasks / "a.md"
        real_read = Path.read_text

        def disappeared(path, *args, **kwargs):
            if path == volume:
                raise FileNotFoundError("task volume disappeared after listing")
            return real_read(path, *args, **kwargs)

        errors.clear()
        with patch.object(Path, "read_text", disappeared):
            index_ids, completed = ct._archive_completion(self.gov, archive_read_errors=errors)
        self.assertEqual(index_ids, completed)
        self.assert_errors(errors, [("GovernanceDataSource.get_all_completed_task_ids",
                                    ".governance/archive/tasks/a.md", "FileNotFoundError")])

    def test_library_dependency_refusal_uses_one_archive_read_when_the_index_reader_raises(self):
        from unittest.mock import patch

        before = self.snapshot()
        with patch.object(tp, "read_archive_index_completed_ids",
                          side_effect=OSError(5, "injected I/O failure", str(self.index))) as reader:
            reply = ct.run_triage(task_id="FIX-898", title="Archive decision", priority="P2",
                                  target_version="未规划版本", depends_on=["FIX-890"], files=["src/a.py"],
                                  plan_tracker_text=_CLI_TRACKER, governance_dir=self.gov)
        reader.assert_called_once()
        self.assertIn("unknown task-family dependency id(s): FIX-890", reply["error"])
        self.assert_errors(reply["details"]["archive_read_errors"],
                           [("read_archive_index_completed_ids", ".governance/archive/index.md", "OSError")])
        self.assertEqual(self.snapshot(), before)



if __name__ == "__main__":
    unittest.main()
