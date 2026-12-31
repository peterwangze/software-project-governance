"""FIX-709 G4a: C-class faces, the release decision row, hooks and e2e scope.

Basis: design redo-gates.r2 6.1/6.2/6.4/6.6/6.7 and 9.1 rewrites 3/4, with
DEC-639 (an unreasonable restriction is itself a blocker), DEC-640 (identify
blockers from the user's view) and P11 (a changed case states its basis).
The old behaviour — any whole-ledger projection problem failed the release
and hooks counted as release content — restricted releases for reasons that
were not this version's content; these cases pin the new boundaries.
"""

import argparse
import io
import json
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

INFRA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(INFRA))

import bootstrap_aggregate
import decision_repository
import product_fixture_validation
import release_readiness
import release_scope
import status_cli
from checks import sd_integrity
from resolve_entry import read_active_version

_ACTIVE_VERSION = read_active_version() or "0.0.0"


_GATE_VERSION_SCRIPT = textwrap.dedent("""\
    from pathlib import Path
    import json
    import sys
    from unittest.mock import patch

    sys.path.insert(0, sys.argv[1])
    root, mode = Path(sys.argv[2]), sys.argv[3]
    import decision_repository as repository
    import loop_workflow
    import verify_workflow

    store_path = root / ".governance" / repository.JSON_STORE_FILE
    store = repository.load_json_store(store_path)
    if mode == "stale_row_intact":
        # A row for another version arrives in the store and the Markdown
        # projection is not refreshed: the whole-ledger projection is stale
        # while THIS version's row still renders unchanged.
        store["items"] = list(store["items"]) + [{
            "kind": repository.CLASS_CONTENT,
            "line_no": 999,
            "text": "HISTORICAL_TAG_AUTHORIZATION_JSON: " + json.dumps({
                "decision_id": "DEC-999", "action": "approved",
                "version": "0.81.0", "commit": "b" * 40,
                "tag": "v0.81.0", "status": "approved"}),
        }]
    elif mode == "stale_row_missing":
        # THIS version's row leaves the store, again without projecting:
        # stale whole-ledger projection AND a missing release decision row.
        store["items"] = [item for item in store["items"]
                          if "v0.80.0" not in item.get("text", "")]
    store_path.write_text(json.dumps(store), encoding="utf-8")
    with patch.object(loop_workflow, "release_issues", return_value=[]):
        sys.exit(verify_workflow.main([
            "--project-root", str(root), "check-release",
            "--skip-execution-gates", "--version", "0.80.0", "--json",
        ]) or 0)
""")


class CClassReportOnlyTests(unittest.TestCase):
    """Design 6.1/6.7: archive integrity and project CI never derive the verdict."""

    def test_archive_integrity_reports_only(self):
        details, report_only = {}, []
        release_readiness.archive_integrity(
            details, report_only,
            {"issues": ["pending archive row"], "pending_archive_tasks": 1})
        self.assertEqual(report_only, ["archive integrity: pending archive row"])
        self.assertTrue(details["archive_integrity"]["report_only"])
        self.assertFalse(details["archive_integrity"]["pass"])

    def test_project_ci_reports_only(self):
        details, report_only = {}, []
        release_readiness.project_ci(
            details, report_only,
            {"violations": [{"reason": "CI claim has no run"}],
             "verdict": "FAIL", "reason": "fixture"})
        self.assertEqual(report_only, ["project CI: CI claim has no run"])
        self.assertTrue(details["project_ci_evidence"]["report_only"])


class ReleaseDecisionRowTests(unittest.TestCase):
    """Design 6.4: only THIS version's release decision row is judged."""

    def setUp(self):
        workdir = tempfile.TemporaryDirectory()
        self.addCleanup(workdir.cleanup)
        self.root = Path(workdir.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        self.md = self.gov / decision_repository.MD_FILE_NAME
        self.store = self.gov / decision_repository.JSON_STORE_FILE
        self.commit = "a" * 40
        self.authorization = {
            "decision_id": "DEC-123", "action": "approved", "version": "0.80.0",
            "commit": self.commit, "tag": "v0.80.0", "status": "approved",
        }
        self.line = ("HISTORICAL_TAG_AUTHORIZATION_JSON: "
                     + json.dumps(self.authorization))
        self.md.write_text("# Decisions\n", encoding="utf-8")

    def _activate(self, *, authorized=True):
        if authorized:
            self.md.write_text(self.line + "\n", encoding="utf-8")
        store = decision_repository.build_store_from_document(
            decision_repository.classify_md_document(
                self.md.read_text(encoding="utf-8")))
        decision_repository.write_authority_transition(
            self.gov, from_state=decision_repository.STATE_MD_ACTIVE,
            to_state=decision_repository.STATE_CUTOVER_FROZEN,
            expected_epoch=0)
        self.store.write_text(json.dumps(store), encoding="utf-8")
        decision_repository.write_authority_transition(
            self.gov, from_state=decision_repository.STATE_CUTOVER_FROZEN,
            to_state=decision_repository.STATE_JSON_ACTIVE,
            expected_epoch=1)
        decision_repository.project_store_to_markdown(
            self.gov, reason="FIX-709 G4 fixture")

    def _row(self, version):
        # Imported per call so the red run (old module without the helper)
        # fails inside the case, not at module import.
        from release_check_bindings import _release_decision_row
        return _release_decision_row(self.gov, version)

    def _rewrite_gate_projection(self, text):
        self.md.write_text(text, encoding="utf-8")
        store = decision_repository.build_store_from_document(
            decision_repository.classify_md_document(text))
        self.store.write_text(json.dumps(store), encoding="utf-8")
        decision_repository.project_store_to_markdown(
            self.gov, reason="contradictory twin fixture")

    def test_fresh_row_passes(self):
        self._activate(authorized=True)
        row = self._row("0.80.0")
        self.assertEqual(row["status"], "fresh")
        self.assertTrue(row["pass"])
        self.assertEqual(row["issues"], [])

    def test_missing_row_fails(self):
        self._activate(authorized=False)
        row = self._row("0.80.0")
        self.assertEqual(row["status"], "missing")
        self.assertFalse(row["pass"])
        self.assertTrue(any("v0.80.0" in issue for issue in row["issues"]))

    def test_divergent_projection_fails(self):
        self._activate(authorized=True)
        self.md.write_text("# Replaced projection\n", encoding="utf-8")
        row = self._row("0.80.0")
        self.assertEqual(row["status"], "inconsistent")
        self.assertFalse(row["pass"])
        self.assertTrue(any("rendered differently" in issue
                            for issue in row["issues"]))

    def test_unreadable_markdown_projection_fails_the_row(self):
        # Review R11 必改 1 (design 6.4): the row must exist in its Markdown
        # projection.  A projection that cannot be read is a projection the
        # row is not in — the release must not pass on an unverified row.
        self._activate(authorized=True)
        (self.gov / decision_repository.MD_FILE_NAME).unlink()
        row = self._row("0.80.0")
        self.assertNotEqual(row["status"], "fresh")
        self.assertEqual(row["status"], "inconsistent")
        self.assertFalse(row["pass"])
        self.assertTrue(row["issues"])
        self.assertIn("cannot be found in the Markdown decision projection",
                      row["issues"][0])

    def test_two_rows_claiming_the_same_tag_are_ambiguous(self):
        # Review R11 N-2: the tag criterion must not pick one of two
        # approved rows for the same version.
        self._activate(authorized=True)
        store = json.loads(self.store.read_text(encoding="utf-8"))
        duplicate = "HISTORICAL_TAG_AUTHORIZATION_JSON: " + json.dumps(
            {**self.authorization, "decision_id": "DEC-124"})
        store["items"].append({"kind": decision_repository.CLASS_CONTENT,
                               "line_no": 999, "text": duplicate})
        self.store.write_text(json.dumps(store), encoding="utf-8")
        row = self._row("0.80.0")
        self.assertEqual(row["status"], "inconsistent")
        self.assertFalse(row["pass"])
        self.assertTrue(any("ambiguous" in issue for issue in row["issues"]))

    def test_contradictory_twin_under_the_same_identity_fails(self):
        # G-12 (addendum supplement 9): a twin with the same decision id,
        # version and commit but a different action/tag/status makes the
        # release decision ambiguous — never a pass (DEC-639/DEC-640/P11).
        self._activate(authorized=True)
        twin = {**self.authorization, "action": "rejected"}
        self._rewrite_gate_projection(
            self.line + "\n" + "HISTORICAL_TAG_AUTHORIZATION_JSON: "
            + json.dumps(twin) + "\n")
        row = self._row("0.80.0")
        self.assertEqual(row["status"], "inconsistent")
        self.assertFalse(row["pass"])
        self.assertTrue(any("contradictory twin" in issue
                            for issue in row["issues"]))

    def test_a_rejected_row_with_a_different_decision_id_is_not_a_twin(self):
        # G-12: rows with a different decision id are separate decisions; the
        # approved row's own identity has no contradictory twin.
        self._activate(authorized=True)
        other = {**self.authorization, "decision_id": "DEC-124",
                 "action": "rejected"}
        self._rewrite_gate_projection(
            self.line + "\n" + "HISTORICAL_TAG_AUTHORIZATION_JSON: "
            + json.dumps(other) + "\n")
        row = self._row("0.80.0")
        self.assertEqual(row["status"], "fresh")
        self.assertTrue(row["pass"])

    def test_transition_window_is_disclosed_not_judged(self):
        # Review R11 N-2: between Markdown authority and JSON authority
        # there is no Markdown projection to compare; the row check is
        # unverifiable, not a FAIL.
        self.md.write_text(self.line + "\n", encoding="utf-8")
        store = decision_repository.build_store_from_document(
            decision_repository.classify_md_document(
                self.md.read_text(encoding="utf-8")))
        decision_repository.write_authority_transition(
            self.gov, from_state=decision_repository.STATE_MD_ACTIVE,
            to_state=decision_repository.STATE_CUTOVER_FROZEN,
            expected_epoch=0)
        self.store.write_text(json.dumps(store), encoding="utf-8")
        row = self._row("0.80.0")
        self.assertEqual(row["status"], "unverifiable")
        self.assertTrue(row["pass"])
        self.assertEqual(row["issues"], [])

    def test_unreadable_authority_is_disclosed_not_judged(self):
        # Review R11 N-2: without a readable authority the store cannot be
        # located at all; this stays a disclosure (the whole-ledger
        # projection face reports it), never a row FAIL.
        (self.gov / decision_repository.AUTHORITY_STATE_FILE).write_text(
            "{not json", encoding="utf-8")
        row = self._row("0.80.0")
        self.assertEqual(row["status"], "unverifiable")
        self.assertTrue(row["pass"])
        self.assertEqual(row["issues"], [])

    def test_row_criterion_is_defined_once_in_the_release_ledger(self):
        # Review R11 N-4: the row prefix/keys, the approved+active status
        # set and the action/tag matching live in release.ledger only; the
        # gate consumes them, so a changed criterion is observed here
        # instead of drifting between two hand-written copies.
        from release import ledger
        self._activate(authorized=True)
        with patch.object(ledger, "RELEASE_DECISION_STATUSES",
                          frozenset({"retired"})):
            row = self._row("0.80.0")
        self.assertEqual(row["status"], "missing")
        self.assertFalse(row["pass"])

    def test_markdown_authority_has_no_projection_to_judge(self):
        # MD_ACTIVE: the Markdown is the authority itself; there is no store
        # projection to compare, so the row check is not applicable (it never
        # turns a non-JSON authority into a FAIL).
        row = self._row("0.80.0")
        self.assertEqual(row["status"], "not_applicable")
        self.assertTrue(row["pass"])
        self.assertEqual(row["issues"], [])

    def test_no_version_is_not_applicable(self):
        row = self._row(None)
        self.assertEqual(row["status"], "not_applicable")

    def _gate(self):
        import release_check_bindings as bindings
        (self.gov / "plan-tracker.md").write_text("# Tracker\n", encoding="utf-8")
        with patch.object(bindings.paths, "HOST_PROJECT_ROOT", self.root):
            return bindings.check_release_readiness(
                version="0.80.0", run_execution_gates=False)

    def test_public_gate_reports_missing_row_in_issues(self):
        self._activate(authorized=False)
        result = self._gate()
        row = result["details"]["decision_projection"]["release_decision_row"]
        self.assertEqual(row["status"], "missing")
        self.assertTrue(any(issue.startswith("release decision row: ")
                            for issue in result["issues"]), result["issues"])
        self.assertFalse(result["pass"])

    def test_public_gate_has_no_row_issue_when_the_row_renders(self):
        self._activate(authorized=True)
        result = self._gate()
        row = result["details"]["decision_projection"]["release_decision_row"]
        self.assertEqual(row["status"], "fresh")
        self.assertFalse(any(issue.startswith("release decision row: ")
                             for issue in result["issues"]), result["issues"])

    def _gate_cli(self, mode):
        import shutil
        with tempfile.TemporaryDirectory() as directory:
            shutil.copytree(self.gov, Path(directory) / ".governance")
            return subprocess.run(
                [sys.executable, "-I", "-X", "utf8", "-c",
                 _GATE_VERSION_SCRIPT, str(INFRA), directory, mode],
                capture_output=True, encoding="utf-8", timeout=60)

    def test_public_gate_passes_when_only_the_whole_projection_is_stale(self):
        # Review R11 N-8: a stale whole-ledger projection is report-only;
        # with THIS version's row intact the release gate still passes.
        self._activate(authorized=True)
        completed = self._gate_cli("stale_row_intact")
        payload = json.loads(completed.stdout)
        self.assertEqual(completed.returncode, 0, payload)
        self.assertTrue(payload["pass"], payload)
        projection = payload["details"]["decision_projection"]
        self.assertEqual(projection["status"], "stale")
        self.assertEqual(projection["release_decision_row"]["status"], "fresh")
        self.assertTrue(any(issue.startswith("decision projection: ")
                            for issue in payload["report_only"]), payload)
        self.assertFalse(any(issue.startswith("release decision row: ")
                             for issue in payload["issues"]), payload)

    def test_public_gate_exits_one_when_the_stale_projection_lacks_the_row(self):
        # Review R11 N-8: whatever the whole projection's state, a missing
        # release decision row for this version is exit 1.
        self._activate(authorized=True)
        completed = self._gate_cli("stale_row_missing")
        payload = json.loads(completed.stdout)
        self.assertEqual(completed.returncode, 1, payload)
        self.assertFalse(payload["pass"], payload)
        projection = payload["details"]["decision_projection"]
        self.assertEqual(projection["status"], "stale")
        self.assertEqual(projection["release_decision_row"]["status"], "missing")
        self.assertTrue(any(issue.startswith("release decision row: ")
                            for issue in payload["issues"]), payload)


class HookLocalStateTests(unittest.TestCase):
    """Design 6.2: hooks are this worktree's local state, not release content."""

    def test_release_face_is_projection_only(self):
        with patch.object(sd_integrity, "projection_face_paths",
                          return_value={"paths": ["projection-target"]}):
            face = sd_integrity.release_face_paths("host", "plugin")
        self.assertEqual(face, {"paths": ["projection-target"]})

    def test_local_hook_state_is_disclosed_but_not_judged(self):
        details, issues = {}, []
        with patch.object(sd_integrity, "release_face_paths",
                          return_value={"paths": []}), \
             patch.object(sd_integrity, "local_hook_state_paths",
                          return_value=[Path("hooks/pre-commit")]), \
             patch.object(sd_integrity, "scan_sd_readability",
                          return_value={"scanned": 0, "unreadable": [],
                                        "remediation": [], "pass": True}):
            release_readiness.security_descriptors(
                details, issues, "host", "plugin")
        self.assertEqual(issues, [])
        self.assertEqual(details["sd_integrity"]["local_hook_state"],
                         [str(Path("hooks/pre-commit"))])
        # Review R12 N-1: the error key is always present and empty on the
        # success path — consumers judge it by truth, not by presence.
        self.assertIsNone(details["sd_integrity"]["local_hook_state_error"])

    def test_unresolvable_local_hook_state_has_its_own_key(self):
        # Review R11 N-13: consumers distinguish "no hooks" from "could not
        # resolve" structurally instead of parsing a prefixed string.
        details, issues = {}, []
        with patch.object(sd_integrity, "release_face_paths",
                          return_value={"paths": []}), \
             patch.object(sd_integrity, "local_hook_state_paths",
                          side_effect=OSError("no worktree")), \
             patch.object(sd_integrity, "scan_sd_readability",
                          return_value={"scanned": 0, "unreadable": [],
                                        "remediation": [], "pass": True}):
            release_readiness.security_descriptors(
                details, issues, "host", "plugin")
        face = details["sd_integrity"]
        self.assertEqual(face["local_hook_state"], [])
        self.assertEqual(face["local_hook_state_error"], "no worktree")
        self.assertEqual(issues, [])


class E2eReleaseScopeTests(unittest.TestCase):
    """Design 6.6: the e2e proxies scope their loops view to the release."""

    def _validators(self):
        return {
            "validate_e2e_cleanup": lambda result: (True, ""),
            "validate_e2e_gate_g99": lambda result: (True, ""),
            "validate_e2e_gates": lambda result: (True, ""),
            "validate_e2e_governance_proxy": lambda result: (True, ""),
            "validate_e2e_status": lambda result: (True, ""),
            "validate_e2e_verify_known_failure": lambda result: (True, ""),
        }

    def _matrix(self, release_scope_version):
        return product_fixture_validation._e2e_command_matrix(
            package_root=Path("pkg"), release_scope=release_scope_version,
            **self._validators())

    def test_scope_is_passed_to_status_and_gates(self):
        entries = {entry["label"]: entry["command"]
                   for entry in self._matrix(_ACTIVE_VERSION)}
        for label in ("/governance-status", "/governance-gates"):
            self.assertEqual(entries[label][-2:],
                             ["--release-scope", _ACTIVE_VERSION], label)
        # `loop status` needs loop_workflow.py (another task's file this
        # round) — the scope stays out until G4b.
        self.assertNotIn("--release-scope",
                         entries["/governance Scenario F proxy"])

    def test_daily_matrix_is_unchanged(self):
        entries = {entry["label"]: entry["command"]
                   for entry in self._matrix(None)}
        for command in entries.values():
            self.assertNotIn("--release-scope", command)

    def test_scope_units_view_limits_and_discloses(self):
        scope = release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, unit_ids=frozenset({"REL-1"}),
            source={"task_source": "task_table", "task_count": 1,
                    "unit_count": 1})
        view = {"state": "ready",
                "units": [{"flow_unit_id": "REL-1"}, {"flow_unit_id": "REL-2"}]}
        with patch.object(release_scope, "build", return_value=scope):
            scoped = release_scope.scope_units_view(view, _ACTIVE_VERSION)
        self.assertEqual([unit["flow_unit_id"] for unit in scoped["units"]],
                         ["REL-1"])
        self.assertEqual(scoped["omitted_units"], 1)
        self.assertEqual(scoped["scope_message"],
                         f"scoped to release {_ACTIVE_VERSION}")
        # The caller's view is never mutated.
        self.assertEqual(len(view["units"]), 2)

    def test_empty_closure_discloses_the_reason(self):
        scope = release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, unit_ids=frozenset(),
            source={"task_source": "task_table", "task_count": 1,
                    "unit_count": 0,
                    "empty_units": ["flow-unit-runtime has no G9 unit"]})
        with patch.object(release_scope, "build", return_value=scope):
            scoped = release_scope.scope_units_view(
                {"state": "ready", "units": [{"flow_unit_id": "U-9"}]},
                _ACTIVE_VERSION)
        self.assertEqual(scoped["units"], [])
        self.assertIn("closure is empty", scoped["scope_message"])
        self.assertIn("no_conclusion", scoped["scope_message"])

    def test_gates_view_scopes_units_and_discloses(self):
        report = {"state": "ready", "message": None,
                  "units": [{"flow_unit_id": "REL-1", "gate_id": "G9"},
                            {"flow_unit_id": "REL-2", "gate_id": "G6"}]}
        scope = release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, unit_ids=frozenset({"REL-1"}),
            source={"task_source": "task_table"})
        args = argparse.Namespace(unit=None, gate_id=None,
                                  release_scope=_ACTIVE_VERSION)
        with patch("governance_readers.loop_state", return_value=report), \
             patch.object(release_scope, "build", return_value=scope), \
             redirect_stdout(io.StringIO()) as out:
            status_cli.cmd_gates(args, host_root=INFRA)
        payload = json.loads(out.getvalue())
        self.assertEqual([unit["flow_unit_id"] for unit in payload["units"]],
                         ["REL-1"])
        self.assertEqual(payload["omitted_units"], 1)
        self.assertEqual(payload["scope_message"],
                         f"scoped to release {_ACTIVE_VERSION}")

    def test_status_view_scoping_helper(self):
        payload = {"loops": {"state": "ready",
                             "units": [{"flow_unit_id": "REL-1"},
                                       {"flow_unit_id": "REL-2"}]}}
        scope = release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, unit_ids=frozenset({"REL-1"}),
            source={"task_source": "task_table"})
        with patch.object(release_scope, "build", return_value=scope):
            scoped = bootstrap_aggregate._scope_release_view(
                payload, _ACTIVE_VERSION, INFRA)
        self.assertEqual([unit["flow_unit_id"]
                          for unit in scoped["loops"]["units"]], ["REL-1"])
        self.assertEqual(scoped["scope_message"],
                         f"scoped to release {_ACTIVE_VERSION}")
        self.assertEqual(scoped["loops"]["omitted_units"], 1)

    def test_status_gates_and_e2e_parsers_accept_the_option(self):
        for command in ("status", "gates", "e2e-check"):
            with self.subTest(command=command):
                completed = subprocess.run(
                    [sys.executable, "-I", "-X", "utf8",
                     str(INFRA / "verify_workflow.py"), command, "--help"],
                    capture_output=True, encoding="utf-8", timeout=60)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertIn("--release-scope", completed.stdout)

    def test_e2e_check_passes_args_scope_through_to_the_matrix(self):
        # Review R11 N-8: the e2e-check handler reads args.release_scope and
        # hands it to the matrix factory; the matrix then scopes status and
        # gates.  This pins the args -> matrix link, not the matrix itself.
        import workflow_runtime_bindings
        captured = {}

        def fake_run(_args, *, e2e_command_matrix, **_kwargs):
            captured["matrix"] = e2e_command_matrix()

        with patch.object(product_fixture_validation, "cmd_e2e_check",
                          fake_run):
            workflow_runtime_bindings.cmd_e2e_check(
                argparse.Namespace(release_scope="0.99.0"))
        entries = {entry["label"]: entry["command"]
                   for entry in captured["matrix"]}
        for label in ("/governance-status", "/governance-gates"):
            self.assertEqual(entries[label][-2:],
                             ["--release-scope", "0.99.0"], label)


class BootstrapReleaseScopeTests(unittest.TestCase):
    """Design 6.6 + review R11 N-6/N-7: scope before the 8KB clamp, and the
    text face shows the scope_message the JSON face carries."""

    def setUp(self):
        workdir = tempfile.TemporaryDirectory()
        self.addCleanup(workdir.cleanup)
        self.root = Path(workdir.name)

    def test_release_scoping_runs_before_the_projection_budget(self):
        # Review R11 N-6: the clamp must already see the scoped view; a
        # budget trim performed on the unscoped view would drop units before
        # the closure is built and could report an empty closure that is not.
        payload = {"schema": "bootstrap",
                   "loops": {"state": "ready",
                             "units": [{"flow_unit_id": "REL-1"},
                                       {"flow_unit_id": "OTHER-1"}]}}
        scope = release_scope.ReleaseScope(
            version=_ACTIVE_VERSION, unit_ids=frozenset({"REL-1"}),
            source={"task_source": "task_table"})
        seen = {}

        def record_budget(projected, limit=None):
            seen["units"] = [unit["flow_unit_id"]
                             for unit in projected["loops"]["units"]]
            seen["scope_message"] = projected.get("scope_message")
            return projected

        envelope = {"resolved_root_ok": True,
                    "host_project_root": str(self.root)}
        args = argparse.Namespace(
            release_scope=_ACTIVE_VERSION, format="json", budget_ms=1000,
            profile="standard", project_root=None)
        with patch.object(bootstrap_aggregate.resolve_entry,
                          "resolve_host_root", return_value=str(self.root)), \
             patch.object(bootstrap_aggregate.resolve_entry, "resolve",
                          return_value=envelope), \
             patch.object(bootstrap_aggregate, "_build_payload",
                          return_value=payload), \
             patch.object(release_scope, "build", return_value=scope), \
             patch.object(bootstrap_aggregate, "_enforce_projection_budget",
                          side_effect=record_budget), \
             redirect_stdout(io.StringIO()):
            bootstrap_aggregate.cmd_governance_bootstrap(args)
        self.assertEqual(seen["units"], ["REL-1"])
        self.assertEqual(seen["scope_message"],
                         f"scoped to release {_ACTIVE_VERSION}")

    def test_budget_accumulates_units_already_omitted_by_the_scope(self):
        # Review R11 N-6: trimming adds to the omitted count the scope
        # already set instead of overwriting it (otherwise the disclosed
        # "N further unit(s)" undercounts the hidden units).
        def unit(unit_id):
            return {"flow_unit_id": unit_id, "blockers": [], "waiting_on": [],
                    "open_children": [], "dependencies": [], "evidence_refs": []}

        payload = {"loops": {"state": "ready", "omitted_units": 3,
                             "issues": ["x" * 400],
                             "units": [unit("REL-1"), unit("REL-2")]}}
        # P11 (FEAT-146 D3): at limit=64 D3's emergency minimal projection
        # drops loops entirely (no units/omitted_units to inspect); 512 is a
        # budget where the staged trim keeps loops with units=[] and
        # omitted_units=5, so the accumulation contract stays verified.
        result = bootstrap_aggregate._enforce_projection_budget(
            payload, limit=512)
        self.assertEqual(result["loops"]["units"], [])
        self.assertEqual(result["loops"]["omitted_units"], 5)

    def _text_payload(self, **loops):
        return {"resolve": {}, "project": {}, "tasks": {}, "risks": {},
                "candidates": {}, "migration": {},
                "loops": {"state": "ready", "units": [], **loops},
                "behavior": {}}

    def test_text_face_shows_the_scope_message(self):
        # Review R11 N-7: the --format text face must disclose the same
        # scope the JSON face carries, including an empty-closure reason.
        message = (f"scoped to release {_ACTIVE_VERSION} — "
                   "release unit closure is empty: no_conclusion")
        text = bootstrap_aggregate.format_text(
            self._text_payload(scope_message=message))
        self.assertIn("scope: " + message, text)

    def test_daily_text_face_has_no_scope_line(self):
        # Review R12 N-5: assert a line-START `scope: ` — the unit detail
        # lines carry `local scope: …`, which a bare substring would match.
        text = bootstrap_aggregate.format_text(self._text_payload())
        self.assertNotIn("\nscope: ", "\n" + text)

    def test_scoped_text_face_stays_within_the_forty_line_budget(self):
        # Review R12 N-6: format_text promises a ≤40-line summary; the
        # scoped face adds exactly one `scope:` line.  Pin both the cap and
        # the delta so a future detail line cannot grow the internal path
        # past the documented budget unnoticed.
        unit = {"flow_unit_id": "REL-1", "title": "release unit",
                "goal": "ship it", "acceptance": "accepted",
                "next_action": "run the gate", "active_loop_tier": "middle",
                "runtime_status": "active", "loop_count": 1,
                "gate_id": "G9", "gate_status": "passed",
                "blockers": [], "waiting_on": [], "open_children": [],
                "dependencies": [], "evidence_refs": []}
        daily = self._text_payload(units=[unit], omitted_units=0)
        scoped = self._text_payload(units=[unit], omitted_units=0,
                                    scope_message=f"scoped to release {_ACTIVE_VERSION}")
        daily_lines = bootstrap_aggregate.format_text(daily).splitlines()
        scoped_lines = bootstrap_aggregate.format_text(scoped).splitlines()
        self.assertEqual(len(scoped_lines), len(daily_lines) + 1)
        self.assertLessEqual(len(scoped_lines), 40)

    def test_scoped_text_face_worst_case_stays_within_the_budget(self):
        # Review R16 N-4: the worst realistic scoped face — six visible units
        # each carrying a material lookup line, the maximum three issue lines
        # plus their summary line, an omitted line, notes, next actions, a
        # deferred entry and the `scope:` line — must still fit the
        # documented ≤40-line text face.
        def unit(index):
            return {"flow_unit_id": f"REL-{index}", "title": "release unit",
                    "goal": "ship it", "acceptance": "accepted",
                    "next_action": "run the gate",
                    "active_loop_tier": "middle", "runtime_status": "active",
                    "loop_count": 1, "gate_id": "G9", "gate_status": "passed",
                    "blockers": [], "waiting_on": [], "open_children": [],
                    "dependencies": [], "evidence_refs": [],
                    "learning_count": 2, "learning": []}

        payload = self._text_payload(
            units=[unit(index) for index in range(1, 7)],
            omitted_units=2,
            issues=["issue one", "issue two", "issue three", "issue four"],
            message="loop message",
            scope_message=f"scoped to release {_ACTIVE_VERSION}")
        payload.update({
            "tasks": {"total": 6, "completed": 3, "unblocked": 2,
                      "blocked": 1, "p0_pending": 0},
            "risks": {"open": 1, "escalation_overdue": 0,
                      "escalation_soon": 0},
            "candidates": {"items": [{"task_id": "T-1", "priority": "P1",
                                      "status": "open"}]},
            "materials_if_needed": "materials",
            "notes": ["note one", "note two"],
            "next_actions": ["a", "b", "c"],
            "deferred": [{"section": "s1", "reason": "r1"}],
            "duration_ms": 1, "budget_ms": 2,
            "health": {"state": "ok"},
        })
        lines = bootstrap_aggregate.format_text(payload).splitlines()
        # Review R18 N-4: four problem rows are what makes the "three shown
        # issue lines plus their summary line" comment true — pin the summary.
        self.assertIn("Further evidence issues", "\n".join(lines))
        self.assertLessEqual(len(lines), 40)


if __name__ == "__main__":
    unittest.main()
