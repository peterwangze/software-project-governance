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
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import archive_parsing  # noqa: E402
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
    subprocess.run(["git", "init", "-q", str(root)], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return root, gov


def _cli(root, *args):
    argv = [sys.executable, "-I", str(_VW), "change-triage",
            "--project-root", str(root), "--demand-source", "machine-signal"]
    if "--title" not in args:
        argv += ["--title", "t"]
    if "--acceptance" not in args:
        argv += ["--acceptance", "Observed in the scoped file"]
    return subprocess.run(argv + list(args), capture_output=True, text=True,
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
    """CR0-02/design S8d: a dependency that is not an existing unit id is
    refused before any write, with the three-way cause and remedy."""

    def setUp(self):
        self.root, self.gov = _cli_root(self)

    def _triage(self, *extra):
        return _cli(self.root, "--task", "NEW-001", "--priority", "P2",
                    "--version", "未规划版本", "--reason", "reading",
                    "--files", "src/a.py", *extra)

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

    def test_task_with_units_under_other_ids_refused_then_unit_id_accepted(self):
        made = _start_unit(self.root, "FIX-200", "--task", "UX-002")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        before = _tree(self.root)
        done = self._triage("--depends-on", "UX-002")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        payload = json.loads(done.stdout)
        details = payload["details"]
        self.assertEqual(payload["code"], "command_refused")
        self.assertEqual(details["cause_key"], "dependency_without_unit")
        self.assertEqual(details["dependency_kind"], "task_with_units_under_other_ids")
        self.assertEqual(details["dependency"], "UX-002")
        self.assertIn("FIX-200", json.loads(done.stdout)["cause"])
        self.assertIn("换成单元号", json.loads(done.stdout)["remedy"])
        self.assertEqual(before, _tree(self.root))
        ok = self._triage("--depends-on", "FIX-200")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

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
    "Comma-separated unit IDs of existing work units this task depends on, "
    "in PREFIX-123 form (e.g. --depends-on FIX-123). A task ID that is not a "
    "unit ID is refused before any write; the refusal names the unit IDs to "
    "use when the task has units, the command that creates them when it has "
    "none, or that the ID is unknown. Non-task refs like RISK-/DEC- are "
    "dropped and listed as hints. An entry is read as the PREFIX-123 ID it "
    "contains; an entry that exactly matches an existing unit ID is kept and "
    "judged by that unit's own status; any other entry that yields no such ID "
    "is not a dependency and is listed in the output as a hint.")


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

    def accept(self, task, entry):
        result = _cli(self.root, "--task", task, "--priority", "P2",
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
        summary, saved = self.accept("UX-002", sibling)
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
                self.assert_cycle_refusal("UX-002", request)

        self.root, self.gov = _cli_root(self)
        self.start("UX-001")
        self.assert_cycle_refusal("DATA-002", "UX-001")

        self.root, self.gov = _cli_root(self)
        self.start("UX-002")
        self.assert_cycle_refusal("UX-002", "UX-002")

    def assert_cycle_refusal(self, task, dependency):
        before = _tree(self.root)
        result = _cli(self.root, "--task", task, "--priority", "P2",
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


if __name__ == "__main__":
    unittest.main()
