"""FEAT-154 (0.105.0 D8) — closeout cleanup, retention mapping and Check 46.

Covers the G5-calibrated rules, retention mapping integrity, dry-run zero-side
effects, apply scope (registered current-round temp paths + confirmed-merged
round branch refs), hard-exclusion guarantees, discovery-scan retention,
zero-hit observation convergence (D11b / DEC-579 item 3), Check 46 (a)-(d) +
hard-excluded temp listing + applicability + blocking semantics, CLI exit
codes and Python 3.9 compatibility.

Run:
    python -m unittest test_d8_closeout -v
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
_REPO_ROOT = _INFRA_DIR.parents[2]
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import closeout_cleanup as cc  # noqa: E402
from checks import closeout_domain as cd  # noqa: E402
import registry  # noqa: E402
import quickscan_registry as qr  # noqa: E402
import release_gate_classes  # noqa: E402
import release_scope  # noqa: E402
from health_governance_sections import section_46_closeout_consistency  # noqa: E402

CLI = _INFRA_DIR / "verify_workflow.py"
#: Derive the D8 effective version from the implementation constant instead
#: of pinning the repository's current active version literally (FIX-352).
TEST_VERSION = cc.CLOSEOUT_EFFECTIVE_VERSION


# ── fixture helpers ─────────────────────────────────────────────────────────


def _write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    with open(path, "wb") as handle:
        handle.write(data)


def _write_json(path, payload):
    _write(path, json.dumps(payload, ensure_ascii=False, indent=2))


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _file_sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _tree_snapshot(root):
    result = {}
    root = Path(root)
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            full = Path(dirpath) / name
            rel = str(full.relative_to(root)).replace("\\", "/")
            result[rel] = _file_sha256(full)
    return result


def _git(cwd, *args):
    env = dict(os.environ)
    env.update({
        "GIT_AUTHOR_NAME": "D8 Test",
        "GIT_AUTHOR_EMAIL": "d8@example.invalid",
        "GIT_COMMITTER_NAME": "D8 Test",
        "GIT_COMMITTER_EMAIL": "d8@example.invalid",
    })
    return subprocess.run(
        ["git", "-c", "commit.gpgsign=false"] + list(args),
        cwd=str(cwd), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=60)


def _init_git(root):
    root = Path(root)
    if _git(root, "init", "-q").returncode != 0:
        raise RuntimeError("git init failed")
    _git(root, "symbolic-ref", "HEAD", "refs/heads/master")
    _write(root / "README.md", "seed\n")
    _git(root, "add", "-A")
    if _git(root, "commit", "-q", "-m", "init").returncode != 0:
        raise RuntimeError("git commit failed")
    base = _git(root, "rev-parse", "HEAD").stdout.strip()
    _git(root, "update-ref", "refs/remotes/origin/master", base)
    return base


def _commit_file(root, rel, content, message):
    _write(Path(root) / rel, content)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)
    return _git(root, "rev-parse", "HEAD").stdout.strip()


def _make_dir_link(link, target):
    """Create a directory symlink (POSIX) or junction (Windows)."""
    link = Path(link)
    target = Path(target)
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(str(target), str(link), target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        pass
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=30)
        return proc.returncode == 0
    return False


def _remove_dir_link(link):
    link = Path(link)
    try:
        if link.is_symlink() or not link.is_dir():
            link.unlink()
        else:
            link.rmdir()
    except OSError:
        pass


def _seed_cleanup_project(tmp, *, with_git=False, register_overrides=None):
    tmp = Path(tmp)
    gov = tmp / ".governance"
    task_dir = gov / "materials" / "REL-999"
    files = {
        "scratch/temp-a.txt": "temp a\n",
        "scratch/tempdir/b.txt": "temp b\n",
        "scratch/tempdir/sub/c.txt": "temp c\n",
        "scratch/workdir/keep.txt": "work dir\n",
        "docs/deliverable.md": "deliverable\n",
        "user-notes.txt": "user notes\n",
        "skills/pkg/__pycache__/x.pyc": "bytecode\n",
        ".governance/.tmp-old.txt": "old temp\n",
        ".governance/evidence-log.md": "# evidence\n",
        ".governance/.write-guard-deferred-ledger.jsonl": '{"hits":0}\n',
        ".governance/review-REL-999-R0.md": "review\n",
        ".governance/materials/REL-999/artifacts/op-1.json": '{"description":"x"}\n',
        ".governance/materials/REL-999/hard-temp/file.tmp": "hard temp\n",
    }
    for rel, content in files.items():
        _write(tmp / rel, content)
    register = {
        "schema": "closeout-register/2",
        "version": TEST_VERSION,
        "version_start": "2020-01-01T00:00:00Z",
        "round_branches": [],
        "branch_dispositions": {},
        "temp_path_prefixes": [
            "scratch/tempdir",
            ".governance/materials/REL-999/hard-temp",
        ],
        "temp_files": [
            "scratch/temp-a.txt",
            ".governance/.write-guard-deferred-ledger.jsonl",
            ".governance/evidence-log.md",
            ".governance/review-REL-999-R0.md",
            ".governance/materials/REL-999/artifacts/op-1.json",
        ],
        "work_product_prefixes": ["docs/deliverable.md"],
        "work_directories": ["scratch/workdir"],
        "notes": "D8 test fixture",
    }
    if register_overrides:
        register.update(register_overrides)
    register_path = task_dir / "closeout-register.json"
    _write_json(register_path, register)
    # P3-7: deletion tests need a known git tracking state (untracked in an
    # initialized repo) rather than the git-unavailable fail-closed path.
    if not (tmp / ".git").exists():
        _git(tmp, "init", "-q")
    return tmp, register_path, register


def _make_closeout_project(tmp, *, version=TEST_VERSION, merge_sha="a" * 40,
                           with_receipt=True, with_target=True,
                           with_cleanup_receipt=True, closeout_started=False,
                           register_extra=None):
    tmp = Path(tmp)
    gov = tmp / ".governance"
    task_dir = gov / "materials" / "REL-999"
    evidence_rel = ".governance/materials/REL-999/after/e4.json"
    evidence_bytes = b'{"reading":"e4"}\n'
    _write(tmp / evidence_rel, evidence_bytes)
    register = {
        "schema": "closeout-register/2",
        "version": version,
        "version_start": "2020-01-01T00:00:00Z",
        "round_branches": [],
        "branch_dispositions": {},
        "temp_path_prefixes": [],
        "temp_files": [],
        "work_product_prefixes": [],
        "merge_commit": merge_sha,
    }
    if closeout_started:
        register["closeout_started"] = True
    if register_extra:
        register.update(register_extra)
    register_path = task_dir / "closeout-register.json"
    _write_json(register_path, register)
    if with_receipt:
        _write_json(task_dir / "closeout-receipt.json", {
            "schema": "closeout-receipt/1",
            "version": version,
            "step1_merge": {"pr": 80, "merge_commit": merge_sha},
            "step2_release": {"tag": "v" + version},
            "step3_master_sync": {
                "local_master": merge_sha,
                "origin_master": merge_sha,
                "equal": True,
            },
            "recorded_at": "2027-01-02T00:00:00Z",
        })
    target_doc = {
        "schema": "closeout-target-comparison/1",
        "version": version,
        "readings": [{
            "target": "目标一：探索更优的过程记录技术与架构",
            "metric": "E4",
            "baseline": "0/15",
            "reading": "8/15",
            "conclusion": "达标",
            "evidence": [{
                "path": evidence_rel,
                "sha256": _sha256_bytes(evidence_bytes),
            }],
        }],
    }
    if with_target:
        _write(task_dir / ("closeout-%s.md" % version),
               "# closeout\n\n```json\n"
               + json.dumps(target_doc, ensure_ascii=False, indent=2)
               + "\n```\n")
    if with_cleanup_receipt:
        plan = cc.build_plan(tmp)
        result = cc.apply_plan(tmp, plan)
        if result.get("exit_code") != 0:
            raise RuntimeError("fixture cleanup receipt failed: %r" % result)
    return tmp, task_dir, register_path


def _codes(result):
    return [item.get("code") for item in result.get("findings") or []]


# ── retention mapping ───────────────────────────────────────────────────────


class RetentionMappingTests(unittest.TestCase):
    def test_mapping_loads_validates_and_carries_the_required_classes(self):
        mapping = cc.load_retention_mapping()
        self.assertEqual(cc.validate_retention_mapping(mapping), [])
        ids = {item["id"] for item in mapping["record_types"]}
        for required in (
                "decision-record", "review-receipt", "completion-evidence",
                "correction-record", "real-environment-trail", "task-row",
                "risk-record", "navigation-snapshot", "runtime-projection",
                "idempotency-receipt", "machine-observation",
                "event-log-and-switchpoint-snapshot", "external-evidence-body",
                "process-temp-file"):
            self.assertIn(required, ids)
        self.assertEqual(mapping["rules"]["uncertain_policy"], "highest")
        self.assertIs(mapping["rules"]["field_reduction_allowed"], False)
        self.assertIs(mapping["rules"]["destroy_allowed"], False)
        self.assertIn("DEC-557", mapping["rules"]["archive_authorization"])
        deferred = next(
            item for item in mapping["append_only_ledgers"]
            if item["path"] == ".governance/.write-guard-deferred-ledger.jsonl")
        self.assertEqual(deferred["retention"], "keep-append-only")
        self.assertTrue(deferred["append_only"])
        self.assertFalse(deferred["cleanup_eligible"])

    def test_unknown_record_type_resolves_to_highest_retention(self):
        policy = cc.resolve_record_policy("some-new-record-type")
        self.assertEqual(policy["resolved"], "unlisted_default_highest")
        self.assertEqual(policy["failure_consequence"], "highest")
        self.assertTrue(policy["never_destroy"])
        self.assertFalse(policy["cleanup_eligible"])
        self.assertFalse(policy["archiveable"])
        self.assertTrue(policy["required_fields"])
        known = cc.resolve_record_policy("decision-record")
        self.assertEqual(known["resolved"], "registered")
        self.assertEqual(known["required_fields"][0][:2], "现行")

    def test_only_process_temp_is_cleanup_eligible(self):
        mapping = cc.load_retention_mapping()
        for item in mapping["record_types"]:
            if item["id"] == "process-temp-file":
                self.assertTrue(item["cleanup_eligible"])
            else:
                self.assertFalse(item["cleanup_eligible"], item["id"])
                self.assertTrue(item["never_destroy"], item["id"])
                self.assertTrue(item["required_fields"], item["id"])

    def test_validation_rejects_field_reduction_destroy_and_missing_deferred(self):
        base = cc.load_retention_mapping()
        broken = json.loads(json.dumps(base))
        broken["rules"]["field_reduction_allowed"] = True
        broken["rules"]["destroy_allowed"] = True
        broken["rules"]["uncertain_policy"] = "low"
        decision = next(item for item in broken["record_types"]
                        if item["id"] == "decision-record")
        decision["required_fields"] = []
        decision["cleanup_eligible"] = True
        broken["append_only_ledgers"] = []
        issues = cc.validate_retention_mapping(broken)
        joined = " | ".join(issues)
        self.assertIn("field_reduction_allowed", joined)
        self.assertIn("destroy_allowed", joined)
        self.assertIn("uncertain_policy", joined)
        self.assertIn("record_types[0]", joined)
        self.assertIn("required_fields must not be reduced to empty", joined)
        self.assertIn("cleanup_eligible may only be true", joined)
        self.assertIn("write-guard-deferred-ledger", joined)

    def test_hard_exclusion_predicates_cover_all_required_categories(self):
        for rel in (
                ".governance/plan-tracker.md",
                ".governance/evidence-log.md",
                ".governance/decision-log.md",
                ".governance/risk-log.md",
                ".governance/archive/evidence/old.md",
                ".governance/materials/FEAT-154/artifacts/op-1.json",
                ".governance/materials/FEAT-154/notes.md",
                ".governance/artifacts/op-1.json",
                ".governance/incidents/AUDIT-1/log.txt",
                ".governance/authority-ledger/events.jsonl",
                ".governance/ledger-events.jsonl",
                ".governance/ledger-snapshots/snap.json",
                ".governance/.write-guard-state.json",
                ".governance/.write-guard-deferred-ledger.jsonl",
                ".governance/pending-questions.json",
                ".governance/change-triage/Q-1.json",
                ".governance/corrections/c.md",
                ".governance/review-snapshots/x.json",
                ".governance/review-FEAT-154-R0.md",
                ".governance/materials/FEAT-154/review-d8-r0.md",
                ".governance/.index.sqlite",
                "EarthOnlineGameMaster/save.dat",
                "docs/reviews/review-FEAT-100-CODE-R0.md"):
            self.assertTrue(cc.is_hard_excluded(rel), rel)
        for rel in ("scratch/notes.txt", ".governance/.tmp-current.txt",
                    "docs/report.md", "review-workorder.md"):
            self.assertFalse(cc.is_hard_excluded(rel), rel)

    def test_review_report_original_from_authority_ledger_rule(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _write(tmp / ".governance/authority-ledger/events.jsonl",
                   json.dumps({"kind": "review_recorded",
                               "payload": {"report_path": "docs/custom/original.md"}})
                   + "\n")
            context = cc.build_hard_exclusion_context(tmp)
            self.assertTrue(cc.is_hard_excluded("docs/custom/original.md",
                                                context=context))
            self.assertFalse(cc.is_hard_excluded("docs/custom/other.md",
                                                 context=context))

    def test_temp_style_predicates(self):
        cases = {
            "skills/x/__pycache__/a.pyc": "python_bytecode_cache",
            "a.pyc": "python_bytecode_cache",
            "a.pyo": "python_bytecode_cache",
            ".pytest_cache/v/cache/nodeids": "test_lint_cache",
            ".ruff_cache/0.1": "test_lint_cache",
            ".governance/.tmp-help.txt": "command_output_temp",
            "x.tmp": "generic_temp_file",
            "x.bak": "editor_backup_temp",
            "x.swp": "editor_backup_temp",
            "x~": "editor_backup_temp",
            ".DS_Store": "os_metadata_temp",
            "Thumbs.db": "os_metadata_temp",
        }
        for rel, style in cases.items():
            self.assertEqual(cc.is_temp_style_path(rel), style, rel)
        for rel in ("x.log", "x.lock", "node_modules/a.js", "docs/a.json",
                    ".governance/materials/FEAT-154/artifacts/op-1.json"):
            self.assertIsNone(cc.is_temp_style_path(rel), rel)


    def test_governance_unlisted_paths_are_hard_excluded_by_default(self):
        # P3-4: .governance/** non-temp-style paths default to highest
        # retention (never auto-clean); named state/lock paths are covered.
        for rel in (
                ".governance/project-principles.md",
                ".governance/tpa-last-run.json",
                ".governance/tpa-last-run.txt",
                ".governance/foo.lock",
                ".governance/.governance-store-locks/state.json",
                ".governance/.execution-isolation-locks/x",
                ".governance/unknown-state.json"):
            self.assertTrue(cc.is_hard_excluded(rel), rel)
        # Recognized temp-style paths under .governance remain eligible only
        # when explicitly registered (existing predicate contract).
        self.assertFalse(cc.is_hard_excluded(".governance/.tmp-current.txt"))


# ── cleanup dry-run / apply / CLI ───────────────────────────────────────────


class CloseoutCleanupTests(unittest.TestCase):
    def test_dry_run_plan_is_zero_side_effect_and_scoped(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, register_path, _register = _seed_cleanup_project(td)
            before = _tree_snapshot(tmp)
            plan = cc.build_plan(tmp)
            after = _tree_snapshot(tmp)
            self.assertEqual(plan["status"], "ok", plan.get("errors"))
            self.assertEqual(before, after, "dry-run must not touch the tree")
            delete_paths = {item["path"] for item in plan["would_delete_temp_files"]}
            self.assertEqual(delete_paths, {
                "scratch/temp-a.txt",
                "scratch/tempdir/b.txt",
                "scratch/tempdir/sub/c.txt",
            })
            hard_paths = {item["path"] for item in plan["hard_excluded_registered_temp"]}
            self.assertEqual(hard_paths, {
                ".governance/.write-guard-deferred-ledger.jsonl",
                ".governance/evidence-log.md",
                ".governance/review-REL-999-R0.md",
                ".governance/materials/REL-999/artifacts/op-1.json",
                ".governance/materials/REL-999/hard-temp/file.tmp",
            })
            self.assertTrue(plan["hard_exclusions_untouched"])
            self.assertEqual(plan["hard_exclusions_touched"], [])
            unknown = {item["path"] for item in plan["retained_unknown_files"]}
            self.assertIn("user-notes.txt", unknown)
            self.assertIn("skills/pkg/__pycache__/x.pyc", unknown)
            self.assertNotIn("docs/deliverable.md", unknown)
            self.assertNotIn("scratch/workdir/keep.txt", unknown)
            self.assertNotIn("scratch/temp-a.txt", unknown)
            self.assertFalse(any(
                path.startswith(".governance/materials/REL-999/artifacts/")
                for path in unknown))
            self.assertEqual(plan["work_directories"][0]["action"],
                             "listed_only_never_cleaned")
            self.assertFalse(
                (Path(tmp) / ".governance/materials/REL-999/closeout-cleanup-receipt.json").exists())

    def test_apply_deletes_only_registered_clean_temp_and_preserves_hard(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, _register_path, _register = _seed_cleanup_project(td)
            plan = cc.build_plan(tmp)
            result = cc.apply_plan(tmp, plan)
            self.assertEqual(result["exit_code"], 0, result)
            self.assertEqual(result["status"], "ok")
            for rel in ("scratch/temp-a.txt", "scratch/tempdir/b.txt",
                        "scratch/tempdir/sub/c.txt"):
                self.assertFalse((Path(tmp) / rel).exists(), rel)
            self.assertFalse((Path(tmp) / "scratch/tempdir").exists())
            for rel in (
                    ".governance/.write-guard-deferred-ledger.jsonl",
                    ".governance/evidence-log.md",
                    ".governance/review-REL-999-R0.md",
                    ".governance/materials/REL-999/artifacts/op-1.json",
                    ".governance/materials/REL-999/hard-temp/file.tmp",
                    "user-notes.txt", "docs/deliverable.md",
                    "scratch/workdir/keep.txt", "skills/pkg/__pycache__/x.pyc"):
                self.assertTrue((Path(tmp) / rel).exists(), rel)
            receipt_path = (Path(tmp) / ".governance/materials/REL-999/"
                            "closeout-cleanup-receipt.json")
            self.assertTrue(receipt_path.is_file())
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            self.assertEqual(receipt["schema"], cc.CLEANUP_RECEIPT_SCHEMA)
            self.assertTrue(receipt["hard_exclusions_untouched"])
            self.assertEqual(receipt["hard_exclusions_touched"], [])
            self.assertEqual(
                {item["path"] for item in receipt["deleted_temp_files"]},
                {"scratch/temp-a.txt", "scratch/tempdir/b.txt",
                 "scratch/tempdir/sub/c.txt"})
            self.assertEqual(
                {item["path"] for item in receipt["hard_excluded_registered_temp"]},
                {item["path"] for item in plan["hard_excluded_registered_temp"]})
            unknown = {item["path"]: item for item in receipt["retained_unknown_files"]}
            self.assertIn("user-notes.txt", unknown)
            self.assertIs(unknown["user-notes.txt"]["deleted"], False)
            self.assertTrue(receipt["branch_dispositions"] == {})

    def test_hard_excluded_categories_are_never_deleted(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = tmp / ".governance"
            task_dir = gov / "materials" / "REL-999"
            protected = {
                "plan-tracker.md": "plan\n",
                "evidence-log.md": "evidence\n",
                "decision-log.md": "decision\n",
                "risk-log.md": "risk\n",
                "archive/evidence/old.md": "archived\n",
                "materials/REL-999/artifacts/op-1.json": '{"x":1}\n',
                "artifacts/op-2.json": '{"x":2}\n',
                "incidents/AUDIT-1/log.txt": "incident\n",
                "authority-ledger/events.jsonl": '{"kind":"x"}\n',
                "ledger-events.jsonl": '{"seq":1}\n',
                "ledger-snapshots/snap.json": "{}\n",
                ".write-guard-state.json": "{}\n",
                ".write-guard-deferred-ledger.jsonl": '{"hits":0}\n',
                "pending-questions.json": "{}\n",
                "change-triage/Q-1.json": "{}\n",
                "corrections/c.md": "c\n",
                "review-snapshots/x.json": "{}\n",
                "review-REL-999-R0.md": "review\n",
                ".index.sqlite": "sqlite\n",
            }
            for rel, content in protected.items():
                _write(gov / rel, content)
            _write(tmp / "EarthOnlineGameMaster/save.dat", "save\n")
            protected["EarthOnlineGameMaster/save.dat"] = "save\n"
            _write(tmp / "user-file.txt", "user\n")
            protected["user-file.txt"] = "user\n"
            temp_files = [".governance/" + rel for rel in protected
                          if not rel.startswith("EarthOnlineGameMaster/")
                          and rel != "user-file.txt"]
            temp_files += ["EarthOnlineGameMaster/save.dat"]
            register = {
                "schema": "closeout-register/2",
                "version": TEST_VERSION,
                "version_start": "2020-01-01T00:00:00Z",
                "round_branches": [],
                "branch_dispositions": {},
                "temp_path_prefixes": [],
                "temp_files": temp_files,
                "work_product_prefixes": [],
            }
            register_path = task_dir / "closeout-register.json"
            _write_json(register_path, register)
            plan = cc.build_plan(tmp)
            self.assertEqual(plan["status"], "ok", plan.get("errors"))
            self.assertEqual(plan["would_delete_temp_files"], [])
            hard = {item["path"] for item in plan["hard_excluded_registered_temp"]}
            # EarthOnlineGameMaster and user-file.txt are rule-protected by
            # scope (not registered temp deletion candidates) or hard-excluded.
            for rel in protected:
                project_rel = (rel if rel.startswith("EarthOnlineGameMaster/")
                               or rel == "user-file.txt" else ".governance/" + rel)
                self.assertTrue((tmp / project_rel).exists(), project_rel)
                if project_rel not in ("EarthOnlineGameMaster/save.dat",
                                       "user-file.txt"):
                    self.assertIn(project_rel, hard, project_rel)
            result = cc.apply_plan(tmp, plan)
            self.assertEqual(result["exit_code"], 0, result)
            for rel in protected:
                project_rel = (rel if rel.startswith("EarthOnlineGameMaster/")
                               or rel == "user-file.txt" else ".governance/" + rel)
                self.assertTrue((tmp / project_rel).exists(), project_rel)

    def test_apply_refuses_receipt_outside_governance_before_deleting(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, _register_path, _register = _seed_cleanup_project(td)
            plan = cc.build_plan(tmp)
            result = cc.apply_plan(tmp, plan, receipt_path=Path(tmp) / "outside.json")
            self.assertEqual(result["status"], "refused")
            self.assertEqual(result["exit_code"], 2)
            self.assertTrue((Path(tmp) / "scratch/temp-a.txt").exists())
            self.assertFalse((Path(tmp) / "outside.json").exists())

    def test_apply_refuses_invalid_or_missing_register(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _write(tmp / ".governance/materials/X/closeout-register.json",
                   "{not-json")
            plan = cc.build_plan(tmp)
            self.assertEqual(plan["status"], "error")
            result = cc.apply_plan(tmp, plan)
            self.assertEqual(result["status"], "refused")
            self.assertEqual(result["exit_code"], 2)

    def test_discovery_scan_filters_by_version_window_and_retains_unknown(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, _register_path, register = _seed_cleanup_project(td)
            scan = cc.discovery_scan(tmp, register["version_start"],
                                     register=register)
            paths = {item["path"] for item in scan["files"]}
            self.assertIn("user-notes.txt", paths)
            self.assertIn("skills/pkg/__pycache__/x.pyc", paths)
            self.assertIn("scratch/temp-a.txt", paths)
            self.assertNotIn(".governance/materials/REL-999/artifacts/op-1.json", paths)
            self.assertNotIn(".governance/evidence-log.md", paths)
            style_entry = next(item for item in scan["files"]
                               if item["path"] == "skills/pkg/__pycache__/x.pyc")
            self.assertEqual(style_entry["temp_style"], "python_bytecode_cache")
            self.assertEqual(style_entry["source_hint"], "temp_style_unregistered")
            future = cc.discovery_scan(tmp, "2030-01-01T00:00:00Z",
                                       register=register)
            self.assertEqual(future["total"], 0)
            self.assertIn(future["time_source"], ("st_ctime", "st_birthtime"))

    def test_cli_default_is_dry_run_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, register_path, _register = _seed_cleanup_project(td)
            before = _tree_snapshot(tmp)
            proc = subprocess.run(
                [sys.executable, str(CLI), "--project-root", str(tmp),
                 "closeout-cleanup", "--register", str(register_path),
                 "--format", "json"],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["schema"], cc.PLAN_SCHEMA)
            self.assertEqual(payload["mode"], "dry_run")
            self.assertEqual(before, _tree_snapshot(tmp))
            self.assertFalse(
                (Path(tmp) / ".governance/materials/REL-999/closeout-cleanup-receipt.json").exists())

            text_proc = subprocess.run(
                [sys.executable, str(CLI), "--project-root", str(tmp),
                 "closeout-cleanup", "--register", str(register_path),
                 "--format", "text"],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=120)
            self.assertEqual(text_proc.returncode, 0, text_proc.stderr)
            self.assertIn("dry-run", text_proc.stdout)
            self.assertIn("hard_exclusions_untouched: true", text_proc.stdout)

            mismatch = subprocess.run(
                [sys.executable, str(CLI), "--project-root", str(tmp),
                 "closeout-cleanup", "--register", str(register_path),
                 "--version", "9.9.9"],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=120)
            self.assertEqual(mismatch.returncode, 2)

            bad = Path(tmp) / "bad-register.json"
            _write(bad, "{}")
            bad_proc = subprocess.run(
                [sys.executable, str(CLI), "--project-root", str(tmp),
                 "closeout-cleanup", "--register", str(bad)],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=120)
            self.assertEqual(bad_proc.returncode, 2)

    def test_cli_apply_writes_receipt(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, register_path, _register = _seed_cleanup_project(td)
            proc = subprocess.run(
                [sys.executable, str(CLI), "--project-root", str(tmp),
                 "closeout-cleanup", "--register", str(register_path),
                 "--apply", "--format", "json"],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            receipt = json.loads(proc.stdout)
            self.assertEqual(receipt["schema"], cc.CLEANUP_RECEIPT_SCHEMA)
            self.assertTrue(receipt["applied"])
            self.assertFalse((Path(tmp) / "scratch/temp-a.txt").exists())
            self.assertTrue((Path(tmp) / "user-notes.txt").exists())
            self.assertTrue((Path(tmp) / ".governance/evidence-log.md").exists())


    def test_case_variant_hard_exclusions_are_refused(self):
        # P1-1: Windows case variants of hard-excluded governance paths must
        # stay hard-excluded and never be deleted.
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = tmp / ".governance"
            task_dir = gov / "materials" / "REL-999"
            for rel in (
                    ".governance/evidence-log.md",
                    ".GOVERNANCE/evidence-log.md",
                    ".governance/materials/REL-999/artifacts/op-1.json",
                    ".GOVERNANCE/materials/REL-999/artifacts/op-1.json"):
                _write(tmp / rel, "# evidence\n" if "evidence" in rel
                       else '{"x":1}\n')
            register = {
                "schema": "closeout-register/2",
                "version": TEST_VERSION,
                "version_start": "2020-01-01T00:00:00Z",
                "round_branches": [],
                "branch_dispositions": {},
                "temp_path_prefixes": [".GOVERNANCE/materials"],
                "temp_files": [
                    ".GOVERNANCE/evidence-log.md",
                    ".GOVERNANCE/materials/REL-999/artifacts/op-1.json",
                ],
                "work_product_prefixes": [],
            }
            _write_json(task_dir / "closeout-register.json", register)
            _git(tmp, "init", "-q")
            self.assertTrue(cc.is_hard_excluded(".GOVERNANCE/evidence-log.md"))
            self.assertTrue(cc.is_hard_excluded(
                ".GOVERNANCE/materials/REL-999/artifacts/op-1.json"))
            plan = cc.build_plan(tmp)
            self.assertEqual(plan["status"], "ok", plan.get("errors"))
            self.assertEqual(plan["would_delete_temp_files"], [])
            hard = {item["path"] for item in plan["hard_excluded_registered_temp"]}
            self.assertIn(".GOVERNANCE/evidence-log.md", hard)
            self.assertIn(
                ".GOVERNANCE/materials/REL-999/artifacts/op-1.json", hard)
            result = cc.apply_plan(tmp, plan)
            self.assertEqual(result["exit_code"], 0, result)
            self.assertTrue((gov / "evidence-log.md").exists())
            self.assertTrue(
                (gov / "materials/REL-999/artifacts/op-1.json").exists())

    def test_trailing_dot_and_space_aliases_are_rejected(self):
        # P1-1: Windows trailing-dot/space segment aliases are unsafe.
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _write(tmp / "scratch/victim.txt", "victim\n")
            self.assertIsNotNone(cc.safe_join(tmp, "scratch/victim.txt ")[1])
            self.assertIsNotNone(cc.safe_join(tmp, "scratch/victim.")[1])
            task_dir = tmp / ".governance/materials/REL-999"
            register = {
                "schema": "closeout-register/2",
                "version": TEST_VERSION,
                "version_start": "2020-01-01T00:00:00Z",
                "round_branches": [],
                "branch_dispositions": {},
                "temp_path_prefixes": [],
                "temp_files": ["scratch/victim.txt ", "scratch/victim."],
                "work_product_prefixes": [],
            }
            _write_json(task_dir / "closeout-register.json", register)
            plan = cc.build_plan(tmp)
            self.assertEqual(plan["status"], "error")
            self.assertTrue(any("unsafe" in str(err)
                                for err in plan["errors"]), plan["errors"])
            self.assertTrue((tmp / "scratch/victim.txt").exists())

    def test_ancestor_junction_or_symlink_not_traversed_or_deleted(self):
        # P1-2: an ancestor directory symlink/junction pointing outside the
        # project must not expose external files to cleanup.
        with tempfile.TemporaryDirectory() as td, \
                tempfile.TemporaryDirectory() as outside_td:
            tmp = Path(td)
            outside = Path(outside_td)
            _write(outside / "victim.txt", "important user data\n")
            link = tmp / "linkdir"
            if not _make_dir_link(link, outside):
                self.skipTest("cannot create directory symlink/junction")
            try:
                task_dir = tmp / ".governance/materials/REL-999"
                register = {
                    "schema": "closeout-register/2",
                    "version": TEST_VERSION,
                    "version_start": "2020-01-01T00:00:00Z",
                    "round_branches": [],
                    "branch_dispositions": {},
                    "temp_path_prefixes": [],
                    "temp_files": ["linkdir/victim.txt"],
                    "work_product_prefixes": [],
                }
                _write_json(task_dir / "closeout-register.json", register)
                _git(tmp, "init", "-q")
                target, error = cc.safe_join(tmp, "linkdir/victim.txt")
                self.assertIsNone(target)
                self.assertIn("symlink or reparse", error)
                plan = cc.build_plan(tmp)
                self.assertEqual(plan["status"], "ok", plan.get("errors"))
                self.assertEqual(plan["would_delete_temp_files"], [])
                retained = {item["path"]: item
                            for item in plan["retained_registered_temp"]}
                self.assertIn("linkdir/victim.txt", retained)
                self.assertIn(
                    retained["linkdir/victim.txt"]["reason"],
                    ("symlink_not_deleted", "path_rejected"))
                result = cc.apply_plan(tmp, plan)
                self.assertEqual(result["exit_code"], 0, result)
                self.assertTrue((outside / "victim.txt").exists())
            finally:
                _remove_dir_link(link)

    def test_receipt_path_through_junction_and_dry_run_validation(self):
        # P1-2 / P3-6: receipt through a junction is rejected both in
        # dry-run planning and before any deletion in apply.
        with tempfile.TemporaryDirectory() as td, \
                tempfile.TemporaryDirectory() as outside_td:
            tmp, _register_path, _register = _seed_cleanup_project(td)
            outside = Path(outside_td)
            link = tmp / ".governance" / "linkdir"
            if not _make_dir_link(link, outside):
                self.skipTest("cannot create directory symlink/junction")
            try:
                target = link / "receipt.json"
                plan = cc.build_plan(tmp)
                self.assertEqual(plan["status"], "ok", plan.get("errors"))
                dry = cc.build_plan(tmp, receipt_path=target)
                self.assertEqual(dry["status"], "error")
                self.assertTrue(any("receipt path" in str(err)
                                    for err in dry["errors"]), dry["errors"])
                result = cc.apply_plan(tmp, plan, receipt_path=target)
                self.assertEqual(result["status"], "refused")
                self.assertEqual(result["exit_code"], 2)
                self.assertFalse((outside / "receipt.json").exists())
                self.assertTrue((tmp / "scratch/temp-a.txt").exists())
            finally:
                _remove_dir_link(link)

    def test_receipt_cross_drive_value_error_refused_before_delete(self):
        # P2-1: commonpath/relpath ValueError (different drives) is caught
        # and returns refused/exit 2 before any deletion.
        with tempfile.TemporaryDirectory() as td:
            tmp, _register_path, _register = _seed_cleanup_project(td)
            plan = cc.build_plan(tmp)
            with mock.patch.object(
                    cc.os.path, "relpath",
                    side_effect=ValueError("Paths don't have the same drive")):
                target, error = cc._validate_receipt_path(tmp, "Z:\\outside.json")
                self.assertIsNone(target)
                self.assertIn("stay inside .governance", error)
                result = cc.apply_plan(tmp, plan,
                                       receipt_path="Z:\\outside.json")
            self.assertEqual(result["status"], "refused")
            self.assertEqual(result["exit_code"], 2)
            self.assertTrue((tmp / "scratch/temp-a.txt").exists())
            self.assertFalse((tmp / "outside.json").exists())

    def test_dry_run_validates_receipt_path_and_cli_exit2(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, register_path, _register = _seed_cleanup_project(td)
            outside = tmp / "outside.json"
            plan = cc.build_plan(tmp, receipt_path=outside)
            self.assertEqual(plan["status"], "error")
            self.assertTrue(any("receipt" in str(err)
                                for err in plan["errors"]), plan["errors"])
            proc = subprocess.run(
                [sys.executable, str(CLI), "--project-root", str(tmp),
                 "closeout-cleanup", "--register", str(register_path),
                 "--receipt", str(outside), "--format", "json"],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=120)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertTrue((tmp / "scratch/temp-a.txt").exists())
            self.assertFalse(outside.exists())

    def test_existing_receipt_is_not_overwritten(self):
        # P3-5: second --apply must not overwrite the first receipt with
        # deleted_files=0 history loss.
        with tempfile.TemporaryDirectory() as td:
            tmp, _register_path, _register = _seed_cleanup_project(td)
            plan = cc.build_plan(tmp)
            first = cc.apply_plan(tmp, plan)
            self.assertEqual(first["exit_code"], 0, first)
            receipt_path = (tmp / ".governance/materials/REL-999/"
                            "closeout-cleanup-receipt.json")
            before = receipt_path.read_bytes()
            second = cc.apply_plan(tmp, plan)
            self.assertEqual(second["status"], "refused")
            self.assertEqual(second["exit_code"], 2)
            self.assertEqual(receipt_path.read_bytes(), before)

    def test_governance_state_files_cannot_be_deleted_when_registered(self):
        # P3-4: unlisted .governance/** state is hard-excluded by default.
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = tmp / ".governance"
            task_dir = gov / "materials" / "REL-999"
            files = [
                "project-principles.md", "tpa-last-run.json",
                "tpa-last-run.txt", "foo.lock",
                ".governance-store-locks/state.json", "unknown-state.json",
            ]
            for rel in files:
                _write(gov / rel, "state\n")
            register = {
                "schema": "closeout-register/2",
                "version": TEST_VERSION,
                "version_start": "2020-01-01T00:00:00Z",
                "round_branches": [],
                "branch_dispositions": {},
                "temp_path_prefixes": [],
                "temp_files": [".governance/" + rel for rel in files],
                "work_product_prefixes": [],
            }
            _write_json(task_dir / "closeout-register.json", register)
            _git(tmp, "init", "-q")
            plan = cc.build_plan(tmp)
            self.assertEqual(plan["status"], "ok", plan.get("errors"))
            self.assertEqual(plan["would_delete_temp_files"], [])
            hard = {item["path"] for item in plan["hard_excluded_registered_temp"]}
            for rel in files:
                self.assertIn(".governance/" + rel, hard)
            result = cc.apply_plan(tmp, plan)
            self.assertEqual(result["exit_code"], 0, result)
            for rel in files:
                self.assertTrue((gov / rel).exists(), rel)

    def test_git_tracked_unknown_is_retained_fail_closed(self):
        # P3-7: git unavailable => tracked status unknown => retain.
        with tempfile.TemporaryDirectory() as td:
            tmp, _register_path, _register = _seed_cleanup_project(td)

            def unavailable(_argv):
                return {"exit_code": 127, "stdout": "", "stderr": "git unavailable"}

            plan = cc.build_plan(tmp, git_runner=unavailable)
            self.assertEqual(plan["status"], "ok", plan.get("errors"))
            self.assertEqual(plan["would_delete_temp_files"], [])
            retained = {item["path"]: item["reason"]
                        for item in plan["retained_registered_temp"]}
            self.assertEqual(retained.get("scratch/temp-a.txt"),
                             "git_tracked_unknown")
            result = cc.apply_plan(tmp, plan)
            self.assertEqual(result["exit_code"], 0, result)
            self.assertTrue((tmp / "scratch/temp-a.txt").exists())

    def test_git_tracked_file_is_retained(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, _register_path, _register = _seed_cleanup_project(td)
            _git(tmp, "add", "scratch/temp-a.txt")
            plan = cc.build_plan(tmp)
            retained = {item["path"]: item["reason"]
                        for item in plan["retained_registered_temp"]}
            self.assertEqual(retained.get("scratch/temp-a.txt"),
                             "tracked_by_git")
            self.assertNotIn("scratch/temp-a.txt",
                             {item["path"]
                              for item in plan["would_delete_temp_files"]})

    def test_apply_revalidates_plan_and_derives_hard_exclusions_touched(self):
        # P3-11: a library-injected plan containing hard-excluded paths is
        # refused before any deletion; touched declaration is derived.
        with tempfile.TemporaryDirectory() as td:
            tmp, _register_path, _register = _seed_cleanup_project(td)
            plan = cc.build_plan(tmp)
            plan["would_delete_temp_files"].append(
                {"path": ".governance/evidence-log.md", "bytes": 1})
            result = cc.apply_plan(tmp, plan)
            self.assertEqual(result["status"], "refused")
            self.assertEqual(result["exit_code"], 2)
            self.assertTrue((tmp / ".governance/evidence-log.md").exists())
            self.assertTrue((tmp / "scratch/temp-a.txt").exists())
            self.assertFalse(
                (tmp / ".governance/materials/REL-999/"
                 "closeout-cleanup-receipt.json").exists())

            plan2 = cc.build_plan(tmp)
            plan2["would_delete_temp_dirs"].append(
                ".governance/materials/REL-999")
            result2 = cc.apply_plan(tmp, plan2)
            self.assertEqual(result2["status"], "refused")
            self.assertEqual(result2["exit_code"], 2)
            self.assertTrue((tmp / ".governance/materials/REL-999").exists())
            self.assertTrue((tmp / "scratch/temp-a.txt").exists())


# ── branch cleanup ──────────────────────────────────────────────────────────


class CloseoutBranchTests(unittest.TestCase):
    def _branch_repo(self, tmp):
        base = _init_git(tmp)
        _git(tmp, "branch", "zcode/merged-round", base)
        _git(tmp, "update-ref", "refs/remotes/origin/zcode/merged-round", base)
        _git(tmp, "checkout", "-q", "-b", "zcode/unmerged-round")
        _commit_file(tmp, "unmerged.txt", "u\n", "unmerged")
        _git(tmp, "checkout", "-q", "master")
        _git(tmp, "checkout", "-q", "-b", "zcode/disposition-round")
        _commit_file(tmp, "disposition.txt", "d\n", "disposition")
        _git(tmp, "checkout", "-q", "master")
        task_dir = Path(tmp) / ".governance/materials/REL-999"
        register = {
            "schema": "closeout-register/2",
            "version": TEST_VERSION,
            "version_start": "2020-01-01T00:00:00Z",
            "round_branches": [
                "zcode/merged-round", "zcode/unmerged-round",
                "zcode/disposition-round"],
            "branch_dispositions": {
                "zcode/merged-round": "merged_deleted — PR #1",
                "zcode/disposition-round": "continue — active work",
            },
            "temp_path_prefixes": [],
            "temp_files": [],
            "work_product_prefixes": [],
        }
        _write_json(task_dir / "closeout-register.json", register)
        return task_dir, register

    def test_apply_deletes_only_confirmed_merged_round_refs(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            task_dir, _register = self._branch_repo(tmp)
            plan = cc.build_plan(tmp)
            self.assertEqual(plan["status"], "ok", plan.get("errors"))
            deletes = {item["ref"] for item in plan["would_delete_branch_refs"]}
            remote_deletes = {item["ref"] for item in plan["would_delete_remote_tracking_refs"]}
            self.assertEqual(deletes, {"refs/heads/zcode/merged-round"})
            self.assertEqual(remote_deletes,
                             {"refs/remotes/origin/zcode/merged-round"})
            retained = {item["name"]: item["reason"]
                        for item in plan["retained_branches"]}
            self.assertEqual(retained["zcode/unmerged-round"],
                             "unmerged_without_disposition")
            self.assertEqual(retained["zcode/disposition-round"],
                             "unmerged_with_registered_disposition")
            result = cc.apply_plan(tmp, plan)
            self.assertEqual(result["exit_code"], 0, result)
            refs = _git(tmp, "for-each-ref", "--format=%(refname)",
                        "refs/heads", "refs/remotes").stdout
            self.assertNotIn("refs/heads/zcode/merged-round", refs)
            self.assertNotIn("refs/remotes/origin/zcode/merged-round", refs)
            self.assertIn("refs/heads/zcode/unmerged-round", refs)
            self.assertIn("refs/heads/zcode/disposition-round", refs)
            receipt = json.loads((task_dir / "closeout-cleanup-receipt.json")
                                 .read_text(encoding="utf-8"))
            self.assertEqual(
                [item["ref"] for item in receipt["deleted_branch_refs"]],
                ["refs/heads/zcode/merged-round"])
            self.assertEqual(
                receipt["branch_dispositions"]["zcode/disposition-round"],
                "continue — active work")
            self.assertEqual(receipt["origin_remote_branch_deleted"],
                             "unknown_offline")

    def test_current_branch_is_never_deleted(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._branch_repo(tmp)
            _git(tmp, "checkout", "-q", "zcode/merged-round")
            plan = cc.build_plan(tmp)
            deletes = {item["ref"] for item in plan["would_delete_branch_refs"]}
            self.assertNotIn("refs/heads/zcode/merged-round", deletes)
            retained = {item["name"]: item for item in plan["retained_branches"]}
            self.assertEqual(retained["zcode/merged-round"]["reason"],
                             "current_or_protected_branch")
            result = cc.apply_plan(tmp, plan)
            self.assertEqual(result["exit_code"], 0, result)
            self.assertIn("refs/heads/zcode/merged-round",
                          _git(tmp, "for-each-ref", "--format=%(refname)",
                               "refs/heads").stdout)


    def test_check_pr_uses_positional_branch_and_injectable_runner(self):
        # P2-2: gh pr view takes the branch as a positional argument.
        calls = []

        def runner(payload, exit_code=0):
            def run(argv):
                calls.append(list(argv))
                return {"exit_code": exit_code,
                        "stdout": json.dumps(payload) if payload is not None else "",
                        "stderr": ""}
            return run

        merged, basis = cc._pr_merge_status(
            ".", "zcode/x",
            gh_runner=runner({"state": "MERGED",
                              "mergeCommit": {"oid": "a" * 40}}))
        self.assertEqual((merged, basis), (True, "pr_merged"))
        self.assertEqual(calls[-1],
                         ["pr", "view", "--json", "state,mergeCommit", "zcode/x"])

        closed, basis = cc._pr_merge_status(
            ".", "zcode/x", gh_runner=runner({"state": "CLOSED"}))
        self.assertEqual((closed, basis), (False, "pr_closed"))

        unknown, basis = cc._pr_merge_status(
            ".", "zcode/x", gh_runner=runner({"state": "WEIRD"}))
        self.assertEqual((unknown, basis), (None, "pr_unknown"))

        unavailable, basis = cc._pr_merge_status(
            ".", "zcode/x",
            gh_runner=lambda _argv: {"exit_code": 127, "stdout": "",
                                     "stderr": "gh unavailable"})
        self.assertEqual((unavailable, basis), (None, "gh_unavailable"))

        with mock.patch.object(cc.shutil, "which", return_value=None):
            no_gh, basis = cc._pr_merge_status(".", "zcode/x")
        self.assertEqual((no_gh, basis), (None, "gh_unavailable"))

    def test_branch_inventory_check_pr_uses_runner_merged(self):
        with tempfile.TemporaryDirectory() as td:
            sha = "1" * 40

            def git_runner(argv):
                if argv and argv[0] == "for-each-ref":
                    return {"exit_code": 0,
                            "stdout": "refs/heads/zcode/r1|%s|2027-01-01\n" % sha,
                            "stderr": ""}
                if argv[:2] == ["rev-parse", "--abbrev-ref"]:
                    return {"exit_code": 0, "stdout": "master\n", "stderr": ""}
                if argv and argv[0] == "merge-base":
                    return {"exit_code": 1, "stdout": "", "stderr": ""}
                return {"exit_code": 1, "stdout": "", "stderr": ""}

            def gh_runner(argv):
                self.assertEqual(
                    argv, ["pr", "view", "--json", "state,mergeCommit", "zcode/r1"])
                return {"exit_code": 0,
                        "stdout": json.dumps({"state": "MERGED"}),
                        "stderr": ""}

            inventory = cc.branch_inventory(
                td,
                {"round_branches": ["zcode/r1"], "branch_dispositions": {}},
                git_runner=git_runner, check_pr=True, gh_runner=gh_runner)
            entry = inventory["round_branches"][0]
            self.assertIs(entry["merged_into_origin_master"], True)
            self.assertEqual(entry["merge_basis"], "pr_merged")


# ── Check 46 ────────────────────────────────────────────────────────────────


class Check46ApplicabilityTests(unittest.TestCase):
    def test_no_closeout_materials_is_not_applicable(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / ".governance").mkdir()
            _write(tmp / ".governance/evidence-log.md", "# log\n")
            result = cd.check_closeout_consistency(tmp)
            self.assertEqual(result["applicability"], "not_applicable")
            self.assertEqual(result["issue_count"], 0)
            self.assertEqual(result["findings"], [])

    def test_lone_register_is_not_applicable_but_closeout_started_triggers(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, _task_dir, _reg = _make_closeout_project(
                td, with_receipt=False, with_target=False,
                with_cleanup_receipt=False)
            result = cd.check_closeout_consistency(tmp)
            self.assertEqual(result["applicability"], "not_applicable")
            self.assertEqual(result["issue_count"], 0)
            _task_dir = Path(tmp) / ".governance/materials/REL-999"
            reg_path = _task_dir / "closeout-register.json"
            data = json.loads(reg_path.read_text(encoding="utf-8"))
            data["closeout_started"] = True
            _write_json(reg_path, data)
            triggered = cd.check_closeout_consistency(tmp)
            self.assertEqual(triggered["applicability"], "applicable")
            self.assertGreater(triggered["issue_count"], 0)
            self.assertIn("closeout_receipt_missing", _codes(triggered))
            self.assertIn("cleanup_receipt_missing", _codes(triggered))
            self.assertIn("target_comparison_missing", _codes(triggered))

    def test_old_version_materials_are_not_retro_judged(self):
        with tempfile.TemporaryDirectory() as td:
            # 0.103.0 is below the D8 effective version (0.105.0); do not pin
            # the repository's current active version literally (FIX-352).
            tmp, _task_dir, _reg = _make_closeout_project(
                td, version="0.103.0", merge_sha="b" * 40)
            result = cd.check_closeout_consistency(tmp)
            self.assertEqual(result["applicability"], "not_applicable")
            self.assertEqual(result["issue_count"], 0)

    def test_receipt_or_target_triggers_even_without_cleanup_receipt(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, _task_dir, _reg = _make_closeout_project(
                td, with_cleanup_receipt=False)
            result = cd.check_closeout_consistency(tmp)
            self.assertEqual(result["applicability"], "applicable")
            self.assertIn("cleanup_receipt_missing", _codes(result))


    def test_higher_lone_register_does_not_mask_lower_triggered_version(self):
        # P2-4: 0.105.0 closeout_started=true + 0.106.0 lone register must
        # check 0.105.0 (and report its missing materials).
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gov = tmp / ".governance"
            reg_105 = {
                "schema": "closeout-register/2",
                "version": "0.105.0",
                "version_start": "2020-01-01T00:00:00Z",
                "round_branches": [],
                "branch_dispositions": {},
                "temp_path_prefixes": [],
                "temp_files": [],
                "work_product_prefixes": [],
                "closeout_started": True,
            }
            reg_106 = dict(reg_105, version="0.106.0")
            reg_106.pop("closeout_started", None)
            _write_json(gov / "materials/T1/closeout-register.json", reg_105)
            _write_json(gov / "materials/T2/closeout-register.json", reg_106)
            result = cd.check_closeout_consistency(tmp)
            self.assertEqual(result["applicability"], "applicable")
            self.assertEqual(result["version"], "0.105.0")
            codes = _codes(result)
            self.assertIn("closeout_receipt_missing", codes)
            self.assertIn("cleanup_receipt_missing", codes)
            self.assertIn("target_comparison_missing", codes)
            self.assertGreater(result["issue_count"], 0)

    def test_explicit_missing_or_corrupt_register_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / ".governance").mkdir()
            missing = tmp / ".governance/missing-register.json"
            result = cd.check_closeout_consistency(
                tmp, register_path=missing)
            self.assertEqual(result["applicability"], "applicable")
            self.assertIn("register_missing", _codes(result))
            self.assertGreater(result["issue_count"], 0)

            corrupt = tmp / ".governance/bad-register.json"
            _write(corrupt, "{broken")
            result = cd.check_closeout_consistency(
                tmp, register_path=corrupt)
            self.assertEqual(result["applicability"], "applicable")
            self.assertIn("register_invalid", _codes(result))
            self.assertGreater(result["issue_count"], 0)

    def test_corrupt_register_alone_fails_closed(self):
        # P3-10: an identifiable-path corrupt register must not be treated as
        # NOT_APPLICABLE.
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _write(tmp / ".governance/materials/T1/closeout-register.json",
                   "{broken")
            result = cd.check_closeout_consistency(tmp)
            self.assertEqual(result["applicability"], "applicable")
            self.assertIn("register_invalid", _codes(result))
            self.assertGreater(result["issue_count"], 0)


class Check46PositiveAndNegativeTests(unittest.TestCase):
    def test_positive_fixture_passes(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, _task_dir, _reg = _make_closeout_project(td)
            result = cd.check_closeout_consistency(tmp)
            self.assertEqual(result["applicability"], "applicable")
            self.assertEqual(result["findings"], [])
            self.assertEqual(result["issue_count"], 0)
            self.assertEqual(result["stats"]["target_readings"], 1)
            self.assertEqual(result["stats"]["target_evidence"], 1)
            self.assertEqual(result["stats"]["target_evidence_verified"], 1)
            self.assertEqual(result["files"]["register"],
                             ".governance/materials/REL-999/closeout-register.json")
            self.assertEqual(result["files"]["closeout_receipt"],
                             ".governance/materials/REL-999/closeout-receipt.json")
            self.assertEqual(result["files"]["cleanup_receipt"],
                             ".governance/materials/REL-999/closeout-cleanup-receipt.json")
            self.assertEqual(result["files"]["target_comparison"],
                             ".governance/materials/REL-999/closeout-%s.md"
                             % TEST_VERSION)

    def test_a_receipt_commit_mismatch_and_master_sync_fail_without_git(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, task_dir, _reg = _make_closeout_project(td)
            # No git repository exists here: a passing result proves (a) does
            # not compare local/remote master live.
            receipt_path = task_dir / "closeout-receipt.json"
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            receipt["step1_merge"]["merge_commit"] = "b" * 40
            _write_json(receipt_path, receipt)
            result = cd.check_closeout_consistency(tmp)
            self.assertIn("commit_mismatch", _codes(result))

            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            receipt["step1_merge"]["merge_commit"] = "a" * 40
            receipt["step3_master_sync"]["local_master"] = "c" * 40
            _write_json(receipt_path, receipt)
            result = cd.check_closeout_consistency(tmp)
            self.assertIn("master_sync_mismatch", _codes(result))
            # P3-8: local/origin master need not equal the step-1 merge commit.
            self.assertNotIn("commit_mismatch", _codes(result))

            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            receipt["step3_master_sync"]["local_master"] = "a" * 40
            receipt["step3_master_sync"]["equal"] = False
            _write_json(receipt_path, receipt)
            result = cd.check_closeout_consistency(tmp)
            self.assertIn("master_sync_mismatch", _codes(result))

            # P3-8 relaxed positive: master advanced after merge (local ==
            # origin == c, merge_commit == a) must not false-fire.
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            receipt["step1_merge"]["merge_commit"] = "a" * 40
            receipt["step3_master_sync"] = {
                "local_master": "c" * 40, "origin_master": "c" * 40,
                "equal": True}
            _write_json(receipt_path, receipt)
            result = cd.check_closeout_consistency(tmp)
            self.assertEqual(result["findings"], [], result["findings"])

            receipt.pop("step1_merge", None)
            _write_json(receipt_path, receipt)
            result = cd.check_closeout_consistency(tmp)
            self.assertIn("step1_merge_commit_missing", _codes(result))

    def test_a_register_merge_commit_missing_or_mismatched(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, task_dir, register_path = _make_closeout_project(td)
            register = json.loads(register_path.read_text(encoding="utf-8"))
            register["merge_commit"] = "d" * 40
            _write_json(register_path, register)
            result = cd.check_closeout_consistency(tmp)
            self.assertIn("commit_mismatch", _codes(result))
            self.assertIn("cleanup_receipt_register_mismatch", _codes(result))

            register.pop("merge_commit", None)
            _write_json(register_path, register)
            result = cd.check_closeout_consistency(tmp)
            self.assertIn("register_merge_commit_missing", _codes(result))

    def test_b_branches_merged_residual_unmerged_disposition_unknown(self):
        def runner(local_refs, remote_refs=None, merge_exit=1, for_each_exit=0):
            local_refs = local_refs or {}
            remote_refs = remote_refs or {}

            def run(argv):
                if argv and argv[0] == "for-each-ref":
                    if for_each_exit != 0:
                        return {"exit_code": for_each_exit, "stdout": "",
                                "stderr": "git unavailable"}
                    lines = []
                    for name, sha in local_refs.items():
                        lines.append("refs/heads/%s|%s|2027-01-01" % (name, sha))
                    for name, sha in remote_refs.items():
                        lines.append("refs/remotes/%s|%s|2027-01-01" % (name, sha))
                    return {"exit_code": 0, "stdout": "\n".join(lines),
                            "stderr": ""}
                if argv[:2] == ["rev-parse", "--abbrev-ref"]:
                    return {"exit_code": 0, "stdout": "master\n", "stderr": ""}
                if argv and argv[0] == "merge-base":
                    return {"exit_code": merge_exit, "stdout": "", "stderr": ""}
                return {"exit_code": 1, "stdout": "", "stderr": "unexpected"}
            return run

        def check_with(register_extra, fake):
            with tempfile.TemporaryDirectory() as td:
                tmp, _task_dir, register_path = _make_closeout_project(td)
                register = json.loads(register_path.read_text(encoding="utf-8"))
                register.update(register_extra)
                _write_json(register_path, register)
                # Regenerate the cleanup receipt so register sha matches.
                receipt = (Path(tmp) / ".governance/materials/REL-999/"
                           "closeout-cleanup-receipt.json")
                if receipt.exists():
                    receipt.unlink()
                plan = cc.build_plan(tmp)
                cc.apply_plan(tmp, plan)
                return cd.check_closeout_consistency(tmp, git_runner=fake)

        sha_merged = "1" * 40
        sha_other = "2" * 40
        result = check_with(
            {"round_branches": ["zcode/r1"],
             "branch_dispositions": {"zcode/r1": "continue"}},
            runner({"zcode/r1": sha_other}, merge_exit=1))
        self.assertEqual(result["issue_count"], 0, result["findings"])
        self.assertTrue(any("unmerged branch zcode/r1 retained" in line
                            for line in result["info"]))

        result = check_with(
            {"round_branches": ["zcode/r1"], "branch_dispositions": {}},
            runner({"zcode/r1": sha_other}, merge_exit=1))
        self.assertIn("unmerged_branch_without_disposition", _codes(result))

        result = check_with(
            {"round_branches": ["zcode/r1"],
             "branch_dispositions": {"zcode/r1": "merged"}},
            runner({"zcode/r1": sha_merged},
                   {"origin/zcode/r1": sha_merged}, merge_exit=0))
        self.assertIn("branch_ref_residual", _codes(result))

        result = check_with(
            {"round_branches": ["zcode/r1"], "branch_dispositions": {}},
            runner({}, merge_exit=0))
        self.assertNotIn("branch_ref_residual", _codes(result))

        result = check_with(
            {"round_branches": ["zcode/r1"], "branch_dispositions": {}},
            runner({"zcode/r1": sha_other}, for_each_exit=128))
        self.assertIn("git_unavailable", _codes(result))

    def test_c_registered_temp_residual_and_hard_excluded_list_only(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, task_dir, register_path = _make_closeout_project(td)
            register = json.loads(register_path.read_text(encoding="utf-8"))
            register["temp_files"] = [
                "scratch/left.txt",
                ".governance/materials/REL-999/hard-temp/left.tmp",
            ]
            _write_json(register_path, register)
            # Generate the cleanup receipt while the files do not exist yet,
            # then create them: this reproduces a residual left after cleanup
            # (and a hard-excluded temp path that the tool never deletes).
            receipt = task_dir / "closeout-cleanup-receipt.json"
            receipt.unlink()
            plan = cc.build_plan(tmp)
            cc.apply_plan(tmp, plan)
            self.assertFalse((tmp / "scratch/left.txt").exists())
            _write(tmp / "scratch/left.txt", "left\n")
            hard_temp = tmp / ".governance/materials/REL-999/hard-temp/left.tmp"
            _write(hard_temp, "hard\n")
            result = cd.check_closeout_consistency(tmp)
            self.assertIn("registered_temp_residual", _codes(result))
            self.assertIn("hard_excluded_temp_files_remain", _codes(result))
            self.assertTrue(hard_temp.exists(), "Check 46 must never delete")
            self.assertTrue((tmp / "scratch/left.txt").exists())

    def test_hard_excluded_current_round_pycache_is_listed_not_deleted(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, task_dir, _register_path = _make_closeout_project(td)
            pyc = (tmp / ".governance/materials/REL-999/__pycache__/x.pyc")
            _write(pyc, "bytecode\n")
            result = cd.check_closeout_consistency(tmp)
            self.assertIn("hard_excluded_temp_files_remain", _codes(result))
            self.assertTrue(any(item["path"].endswith("__pycache__/x.pyc")
                                for item in result["hard_excluded_temp_files"]))
            self.assertTrue(pyc.exists(), "hard-excluded temp must be listed only")

    def test_d_target_comparison_missing_invalid_traceability(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, task_dir, _register_path = _make_closeout_project(td)
            target = task_dir / ("closeout-%s.md" % TEST_VERSION)
            target.unlink()
            result = cd.check_closeout_consistency(tmp)
            self.assertIn("target_comparison_missing", _codes(result))

            doc = {
                "schema": "closeout-target-comparison/1",
                "version": TEST_VERSION,
                "readings": [{
                    "target": "目标一", "metric": "E4", "baseline": "0",
                    "reading": "1", "conclusion": "ok",
                    "evidence": [{
                        "path": ".governance/materials/REL-999/after/e4.json",
                        "sha256": "0" * 64,
                    }],
                }],
            }
            _write(target, "```json\n" + json.dumps(doc) + "\n```\n")
            result = cd.check_closeout_consistency(tmp)
            self.assertIn("target_comparison_reading_invalid", _codes(result))

            doc["readings"][0]["evidence"] = [{
                "path": "docs/not-a-material.md", "sha256": "0" * 64}]
            _write(target, "```json\n" + json.dumps(doc) + "\n```\n")
            result = cd.check_closeout_consistency(tmp)
            self.assertIn("target_comparison_reading_invalid", _codes(result))

            doc["readings"][0]["evidence"] = [{
                "path": ".governance/materials/REL-999/after/e4.json",
                "sha256": _file_sha256(
                    tmp / ".governance/materials/REL-999/after/e4.json")}]
            doc["readings"][0].pop("reading")
            _write(target, "```json\n" + json.dumps(doc) + "\n```\n")
            result = cd.check_closeout_consistency(tmp)
            self.assertIn("target_comparison_reading_invalid", _codes(result))

    def test_d_sidecar_json_is_accepted_with_markdown_record(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, task_dir, _register_path = _make_closeout_project(td)
            target = task_dir / ("closeout-%s.md" % TEST_VERSION)
            doc_text = target.read_text(encoding="utf-8")
            start = doc_text.index("```json")
            end = doc_text.index("```", start + 7) + 3
            block = doc_text[start:end]
            payload = block.split("\n", 1)[1].rsplit("```", 1)[0]
            _write_json(task_dir / ("closeout-%s.json" % TEST_VERSION),
                        json.loads(payload))
            _write(target, "# closeout (sidecar carries the structured block)\n")
            result = cd.check_closeout_consistency(tmp)
            self.assertEqual(result["findings"], [], result["findings"])

    def test_cleanup_receipt_consistency_checks(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, task_dir, _register_path = _make_closeout_project(td)
            receipt_path = task_dir / "closeout-cleanup-receipt.json"
            original = json.loads(receipt_path.read_text(encoding="utf-8"))

            mutated = json.loads(json.dumps(original))
            mutated["hard_exclusions_untouched"] = False
            _write_json(receipt_path, mutated)
            self.assertIn("cleanup_receipt_invalid",
                          _codes(cd.check_closeout_consistency(tmp)))

            mutated = json.loads(json.dumps(original))
            mutated["retained_unknown_files"] = [{
                "path": "user-notes.txt", "deleted": True}]
            _write_json(receipt_path, mutated)
            self.assertIn("cleanup_receipt_invalid",
                          _codes(cd.check_closeout_consistency(tmp)))

            mutated = json.loads(json.dumps(original))
            mutated["summary"]["deleted_files"] = 99
            _write_json(receipt_path, mutated)
            self.assertIn("cleanup_receipt_invalid",
                          _codes(cd.check_closeout_consistency(tmp)))

            mutated = json.loads(json.dumps(original))
            mutated["deleted_temp_files"] = [{
                "path": ".governance/.write-guard-deferred-ledger.jsonl",
                "bytes": 1}]
            _write_json(receipt_path, mutated)
            self.assertIn("cleanup_receipt_invalid",
                          _codes(cd.check_closeout_consistency(tmp)))

            mutated = json.loads(json.dumps(original))
            mutated["register"]["sha256"] = "0" * 64
            _write_json(receipt_path, mutated)
            self.assertIn("cleanup_receipt_register_mismatch",
                          _codes(cd.check_closeout_consistency(tmp)))

            receipt_path.unlink()
            self.assertIn("cleanup_receipt_missing",
                          _codes(cd.check_closeout_consistency(tmp)))

    def test_corrupt_register_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, task_dir, register_path = _make_closeout_project(td)
            _write(register_path, "{broken")
            result = cd.check_closeout_consistency(tmp)
            self.assertEqual(result["applicability"], "applicable")
            self.assertIn("register_invalid", _codes(result))
            self.assertGreater(result["issue_count"], 0)

    def test_retention_mapping_error_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, _task_dir, _register_path = _make_closeout_project(td)
            with mock.patch.object(cc, "load_retention_mapping",
                                   side_effect=ValueError("mapping boom")):
                result = cd.check_closeout_consistency(tmp)
            self.assertEqual(result["applicability"], "applicable")
            self.assertIn("retention_mapping_invalid", _codes(result))
            self.assertIn("mapping boom", result["findings"][0]["detail"])


    def test_cleanup_receipt_register_dirs_and_summary_fail_closed(self):
        # P2-3: missing register.sha256/path, out-of-scope/hard-excluded
        # deleted dirs, summary mismatches and unknown cross-check all FAIL.
        with tempfile.TemporaryDirectory() as td:
            tmp, task_dir, register_path = _make_closeout_project(td)
            register = json.loads(register_path.read_text(encoding="utf-8"))
            register["temp_path_prefixes"] = ["scratch/emptydir"]
            _write_json(register_path, register)
            receipt_path = task_dir / "closeout-cleanup-receipt.json"
            receipt_path.unlink()
            _write(tmp / "scratch/emptydir/x.txt", "x\n")
            _git(tmp, "init", "-q")
            plan = cc.build_plan(tmp)
            applied = cc.apply_plan(tmp, plan)
            self.assertEqual(applied["exit_code"], 0, applied)
            original = json.loads(receipt_path.read_text(encoding="utf-8"))
            self.assertEqual(original["deleted_temp_dirs"],
                             ["scratch/emptydir"])
            self.assertEqual(cd.check_closeout_consistency(tmp)["findings"], [])

            def codes_with(mutator):
                mutated = json.loads(json.dumps(original))
                mutator(mutated)
                _write_json(receipt_path, mutated)
                return _codes(cd.check_closeout_consistency(tmp))

            def drop_sha(data):
                data["register"].pop("sha256", None)

            self.assertIn("cleanup_receipt_register_mismatch",
                          codes_with(drop_sha))

            def drop_path(data):
                data["register"].pop("path", None)

            self.assertIn("cleanup_receipt_register_mismatch",
                          codes_with(drop_path))

            def hard_dir(data):
                data["deleted_temp_dirs"] = [".governance/materials/REL-999"]
                data["summary"]["deleted_dirs"] = 1

            self.assertIn("cleanup_receipt_invalid", codes_with(hard_dir))

            def outside_dir(data):
                data["deleted_temp_dirs"] = ["scratch/not-registered"]
                data["summary"]["deleted_dirs"] = 1

            self.assertIn("cleanup_receipt_invalid", codes_with(outside_dir))

            def bad_bytes(data):
                data["summary"]["deleted_bytes"] = 12345

            self.assertIn("cleanup_receipt_invalid", codes_with(bad_bytes))

            def bad_branches(data):
                data["summary"]["retained_branches"] = 1

            self.assertIn("cleanup_receipt_invalid", codes_with(bad_branches))

            def bad_hard(data):
                data["summary"]["hard_excluded_registered_temp"] = 1

            self.assertIn("cleanup_receipt_invalid", codes_with(bad_hard))

            def missing_retained_reg(data):
                data["summary"].pop("retained_registered_temp", None)

            self.assertIn("cleanup_receipt_invalid",
                          codes_with(missing_retained_reg))

            def unknown_cross(data):
                data["retained_unknown_files"].append(
                    {"path": "ghost.txt", "deleted": False})
                data["summary"]["retained_unknown_files"] = len(
                    data["retained_unknown_files"])

            self.assertIn("cleanup_receipt_invalid",
                          codes_with(unknown_cross))

    def test_c_empty_registered_temp_dir_counts_as_residual(self):
        # P3-2: recreating an empty registered temp directory is residual.
        with tempfile.TemporaryDirectory() as td:
            tmp, task_dir, register_path = _make_closeout_project(td)
            register = json.loads(register_path.read_text(encoding="utf-8"))
            register["temp_path_prefixes"] = ["scratch/emptydir"]
            _write_json(register_path, register)
            receipt_path = task_dir / "closeout-cleanup-receipt.json"
            receipt_path.unlink()
            (tmp / "scratch/emptydir").mkdir(parents=True)
            _git(tmp, "init", "-q")
            plan = cc.build_plan(tmp)
            applied = cc.apply_plan(tmp, plan)
            self.assertEqual(applied["exit_code"], 0, applied)
            self.assertFalse((tmp / "scratch/emptydir").exists())
            self.assertEqual(cd.check_closeout_consistency(tmp)["findings"], [])
            (tmp / "scratch/emptydir").mkdir(parents=True)
            result = cd.check_closeout_consistency(tmp)
            self.assertIn("registered_temp_residual", _codes(result))
            self.assertGreaterEqual(
                result["stats"]["registered_temp_residual"], 1)

    def test_d_evidence_junction_escape_rejected(self):
        # P3-3: target evidence path through a junction inside materials
        # pointing outside must be rejected (no read of external file).
        with tempfile.TemporaryDirectory() as td, \
                tempfile.TemporaryDirectory() as outside_td:
            tmp, task_dir, _register_path = _make_closeout_project(td)
            outside = Path(outside_td)
            secret = outside / "secret.txt"
            _write(secret, "secret\n")
            link = task_dir / "link"
            if not _make_dir_link(link, outside):
                self.skipTest("cannot create directory symlink/junction")
            try:
                doc = {
                    "schema": "closeout-target-comparison/1",
                    "version": TEST_VERSION,
                    "readings": [{
                        "target": "目标一", "metric": "E4", "baseline": "0",
                        "reading": "1", "conclusion": "ok",
                        "evidence": [{
                            "path": (".governance/materials/REL-999/"
                                     "link/secret.txt"),
                            "sha256": _file_sha256(secret),
                        }],
                    }],
                }
                target = task_dir / ("closeout-%s.md" % TEST_VERSION)
                _write(target, "```json\n" + json.dumps(doc) + "\n```\n")
                result = cd.check_closeout_consistency(tmp)
                self.assertIn("target_comparison_reading_invalid",
                              _codes(result))
                self.assertEqual(
                    result["stats"]["target_evidence_verified"], 0)
            finally:
                _remove_dir_link(link)


class Check46BlockingAndRegistrationTests(unittest.TestCase):
    def test_blocks_closeout_not_release_signoff(self):
        self.assertEqual(release_gate_classes.class_of_check("46"), "C")
        scope = release_scope.ReleaseScope(version=TEST_VERSION)
        self.assertEqual(scope.finalise("46", 4), 0)
        release_scope.activate(None)
        self.assertEqual(release_scope.finalise("46", 4), 4)

    def test_section_renders_and_release_scope_zeroes_class_c(self):
        with tempfile.TemporaryDirectory() as td:
            tmp, task_dir, _register_path = _make_closeout_project(td)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                count = section_46_closeout_consistency(
                    str(tmp), SimpleNamespace(quick=False))
            self.assertEqual(count, 0)
            self.assertIn("Check 46: Closeout Consistency", out.getvalue())
            self.assertIn("[PASS]", out.getvalue())

            (task_dir / ("closeout-%s.md" % TEST_VERSION)).unlink()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                count = section_46_closeout_consistency(
                    str(tmp), SimpleNamespace(quick=False))
            self.assertGreater(count, 0)
            self.assertIn("[FAIL]", out.getvalue())
            self.assertIn("blocks closeout, not release signoff", out.getvalue())

            release_scope.activate(release_scope.ReleaseScope(version=TEST_VERSION))
            try:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    count = section_46_closeout_consistency(
                        str(tmp), SimpleNamespace(quick=False))
                self.assertEqual(count, 0)
                self.assertIn("[FAIL]", out.getvalue())
            finally:
                release_scope.activate(None)

    def test_registration_and_manifest_wiring(self):
        self.assertIn("46", registry.segment_ids())
        self.assertIn("46", qr._BY_ID)
        self.assertIn("closeout-cleanup", registry.command_keys())
        self.assertTrue(callable(registry.load_handler("closeout-cleanup")))
        spec = registry.check_spec("46")
        self.assertEqual(spec.loader,
                         "checks.closeout_domain.check_closeout_consistency")
        self.assertEqual(spec.severity_floor, registry.SEVERITY_FLOOR_BLOCKING)
        self.assertNotIn("46", registry.ADVISORY_SEGMENTS)
        self.assertIn("quick", qr.segment("46").modes)
        self.assertIn("checks.closeout_domain", registry.LOADER_WHITELIST)
        self.assertIn("closeout_cleanup", registry.LOADER_WHITELIST)
        manifest = json.loads(
            (_REPO_ROOT / "skills/software-project-governance/core/manifest.json")
            .read_text(encoding="utf-8"))
        product_paths = {item["path"] for item in manifest["product"]["entries"]}
        for rel in (
                "skills/software-project-governance/core/retention-mapping.json",
                "skills/software-project-governance/infra/closeout_cleanup.py",
                "skills/software-project-governance/infra/checks/closeout_domain.py",
                "skills/software-project-governance/infra/tests/test_d8_closeout.py",
                "skills/software-project-governance/infra/tests/test_windows_d8.py"):
            self.assertIn(rel, product_paths)

    def test_python39_syntax_and_stdlib_import_surface(self):
        for rel in ("closeout_cleanup.py", "checks/closeout_domain.py",
                    "tests/test_d8_closeout.py", "tests/test_windows_d8.py"):
            source = (_INFRA_DIR / rel).read_text(encoding="utf-8")
            ast.parse(source, feature_version=(3, 9))
            if rel == "closeout_cleanup.py":
                self.assertIn("from __future__ import annotations", source)
                tree = ast.parse(source, feature_version=(3, 9))
                imported = set()
                for node in tree.body:
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            imported.add(alias.name.split(".")[0])
                    elif isinstance(node, ast.ImportFrom):
                        imported.add((node.module or "").split(".")[0])
                self.assertTrue(
                    imported <= {"__future__", "argparse", "datetime", "fnmatch",
                                 "hashlib", "json", "os", "shutil", "stat",
                                 "subprocess", "sys"}, imported)
                self.assertNotIn("verify_workflow", imported)
                for node in ast.walk(tree):
                    if (isinstance(node, ast.Call)
                            and isinstance(node.func, ast.Attribute)
                            and node.func.attr == "write_text"):
                        self.assertFalse(any(k.arg == "newline" for k in node.keywords))


# ── D11b zero-hit observation convergence (D8 item 5) ───────────────────────


class ZeroHitObservationRuleTests(unittest.TestCase):
    def test_zero_hit_observation_not_appended_and_history_append_only(self):
        from governance_write_shapes import _append_deferred_ledger

        with tempfile.TemporaryDirectory() as td:
            gov = Path(td) / ".governance"
            gov.mkdir()
            ledger = gov / ".write-guard-deferred-ledger.jsonl"
            row_face = {
                "issues": [],
                "deferred_observation": {
                    "rows_judged": 4, "hits": 0, "fired": 0,
                    "detector_errors": 0},
            }
            _append_deferred_ledger(gov, ledger.name, [], row_face)
            self.assertFalse(ledger.exists(),
                             "zero-hit observation must not be appended")

            history = ('{"kind": "observation_face", "date": "2026-12-14", '
                       '"hits": 0, "fired": 0}\n')
            _write(ledger, history)
            before = ledger.read_bytes()
            _append_deferred_ledger(gov, ledger.name, [], row_face)
            self.assertEqual(ledger.read_bytes(), before,
                             "historical ledger rows must not be rewritten")

            fired_face = {
                "issues": [],
                "deferred_observation": {
                    "rows_judged": 4, "hits": 1, "fired": 1,
                    "detector_errors": 0},
            }
            _append_deferred_ledger(
                gov, ledger.name, [{"kind": "deferred_hit", "hits": 1}],
                fired_face)
            raw = ledger.read_bytes()
            self.assertTrue(raw.startswith(before))
            lines = [json.loads(line) for line in raw.decode("utf-8").splitlines()
                     if line.strip()]
            self.assertEqual(lines[0]["date"], "2026-12-14")
            self.assertTrue(any(item.get("kind") == "deferred_hit"
                                for item in lines))
            self.assertFalse(any(item.get("kind") == "observation_face"
                                 and item.get("hits") == 0
                                 and item.get("date") != "2026-12-14"
                                 for item in lines))

    def test_append_only_ledger_is_never_cleanup_eligible(self):
        self.assertTrue(cc.is_append_only_ledger(
            ".governance/.write-guard-deferred-ledger.jsonl"))
        self.assertTrue(cc.is_hard_excluded(
            ".governance/.write-guard-deferred-ledger.jsonl"))


if __name__ == "__main__":
    unittest.main()
