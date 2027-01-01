"""S2 (FIX-556) — product entry scripts must start under ``python -I``.

``-I`` implies ``-P``: the script's own directory is **not** prepended to
``sys.path``.  Every product entry that imports sibling modules therefore has
to re-add its own directory before its first local import (design
``.governance/materials/REL-108/design-0.102.1.md`` §S2, probe-1 A).  This
suite starts each entry as a real process from an unrelated temporary
directory and asks the entry itself to answer ``--help``.

Entries whose ``--help`` cannot be used as a probe (manual ``sys.argv``
parsing, or a ``__main__`` smoke that ignores argv and runs its default
action) are listed in ``EXEMPT`` with the reason and are covered by an
import-only probe instead.  Two guards keep the list honest:
``test_entries_match_the_tree`` re-derives the entry set from the tree in both
directions, so a new entry cannot be silently left untested and a stale entry
cannot survive; ``test_entry_set_is_fully_accounted_for`` pins the inventory
size and the TESTED/EXEMPT partition.
"""

from __future__ import annotations

import ast
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


_INFRA_DIR = Path(__file__).resolve().parents[1]
_REPO_ROOT = _INFRA_DIR.parents[2]

#: The product entries of probe-1 A: ``infra/`` 31 + ``adapters/`` 7, plus
#: the six FEAT-143 D0 baseline CLIs (``infra/baseline/``), the FEAT-144 D1
#: ``governance_index.py`` entry, the FEAT-151 D5 rule-card generator
#: ``sync_rule_projection.py``, the two FEAT-152 D6 scenario-card entries
#: (``sync_scenario_cards.py`` generator, ``governance_card.py`` lookup) and
#: the two FEAT-153 D7 entries (``context_burden.py`` signal,
#: ``dispatch_check.py`` pre-dispatch check) and the two FEAT-148 D11 entries
#: (``evidence_body.py`` helper CLI, ``baseline/d11_probe.py`` probe) = 52.
ENTRIES = (
    "skills/software-project-governance/infra/archive.py",
    "skills/software-project-governance/infra/authority_ledger.py",
    "skills/software-project-governance/infra/baseline/closeout.py",
    "skills/software-project-governance/infra/baseline/d11_probe.py",
    "skills/software-project-governance/infra/baseline/installed_versions.py",
    "skills/software-project-governance/infra/baseline/inventory.py",
    "skills/software-project-governance/infra/baseline/read_chain.py",
    "skills/software-project-governance/infra/baseline/search_bench.py",
    "skills/software-project-governance/infra/baseline/write_amp.py",
    "skills/software-project-governance/infra/baseline_metadata.py",
    "skills/software-project-governance/infra/checks/dsh_boundary.py",
    "skills/software-project-governance/infra/ci_probes/t1_probe.py",
    "skills/software-project-governance/infra/cleanup.py",
    "skills/software-project-governance/infra/closure_chain.py",
    "skills/software-project-governance/infra/commit_review.py",
    "skills/software-project-governance/infra/contract_matrix/generator.py",
    "skills/software-project-governance/infra/decision_migration.py",
    "skills/software-project-governance/infra/decision_migration_verify.py",
    "skills/software-project-governance/infra/dsh_compat.py",
    "skills/software-project-governance/infra/dsh_doctor.py",
    "skills/software-project-governance/infra/dsh_goal_native.py",
    "skills/software-project-governance/infra/enforcement.py",
    "skills/software-project-governance/infra/execution_isolation.py",
    "skills/software-project-governance/infra/evidence_body.py",
    "skills/software-project-governance/infra/fact_grounding_notes.py",
    "skills/software-project-governance/infra/fact_grounding_terms.py",
    "skills/software-project-governance/infra/goal_bridge.py",
    "skills/software-project-governance/infra/governance_index.py",
    "skills/software-project-governance/infra/governance_store.py",
    "skills/software-project-governance/infra/loop_admission.py",
    "skills/software-project-governance/infra/loop_event_log.py",
    "skills/software-project-governance/infra/loop_gate_processor.py",
    "skills/software-project-governance/infra/loop_health.py",
    "skills/software-project-governance/infra/loop_paro_engine.py",
    "skills/software-project-governance/infra/perf_protocol.py",
    "skills/software-project-governance/infra/resolve_entry.py",
    "skills/software-project-governance/infra/sync_entry_projection.py",
    "skills/software-project-governance/infra/sync_rule_projection.py",
    "skills/software-project-governance/infra/sync_scenario_cards.py",
    "skills/software-project-governance/infra/governance_card.py",
    "skills/software-project-governance/infra/context_burden.py",
    "skills/software-project-governance/infra/dispatch_check.py",
    "skills/software-project-governance/infra/task_row_update.py",
    "skills/software-project-governance/infra/user_impact_check.py",
    "skills/software-project-governance/infra/verify_workflow.py",
    "adapters/claude/launch.py",
    "adapters/codex/launch.py",
    "adapters/dsh/launch.py",
    "adapters/dsh/toolchain/esbuild-relay.py",
    "adapters/gemini/launch.py",
    "adapters/opencode/launch.py",
    "adapters/pi/launch.py",
)

#: ``--help`` is not a usable probe: the entry parses argv by hand, or its
#: ``__main__`` block ignores argv and runs a default action.  Reasons cite
#: symbols (not line numbers, which rot with every edit).
EXEMPT = {
    "skills/software-project-governance/infra/commit_review.py":
        "no argparse: main() reads positional sys.argv[1] and sys.argv[2], "
        "so --help is treated as a path and exits 2 "
        "(IndexError -> M7.4 BLOCKED)",
    "skills/software-project-governance/infra/loop_admission.py":
        "the __main__ block is a manual smoke that ignores argv and prints "
        "WIP_BUDGET_DEFAULTS",
    "skills/software-project-governance/infra/loop_event_log.py":
        "the __main__ block is a manual smoke that ignores argv "
        "(build_event/validate_event)",
    "skills/software-project-governance/infra/loop_gate_processor.py":
        "the __main__ block is a manual smoke that ignores argv "
        "(loop_fuse_check)",
    "skills/software-project-governance/infra/loop_paro_engine.py":
        "the __main__ block is a manual smoke that ignores argv "
        "(validate_transition cases)",
    "adapters/claude/launch.py":
        "no argparse: main() ignores argv and prints the adapter manifest "
        "report",
    "adapters/codex/launch.py":
        "no argparse: main() ignores argv and prints the adapter manifest "
        "report",
    "adapters/gemini/launch.py":
        "no argparse: main() ignores argv and prints the adapter manifest",
    "adapters/opencode/launch.py":
        "no argparse: main() ignores argv and prints the adapter manifest",
    "adapters/pi/launch.py":
        "no argparse: main() ignores argv and prints the adapter manifest",
}

#: Every exempt entry is import-probed: ``runpy.run_path`` never enters
#: ``__main__``, so no manual smoke/default action runs and no write/lock path
#: is entered.
IMPORT_ONLY_PROBES = tuple(EXEMPT)

TESTED = tuple(entry for entry in ENTRIES if entry not in EXEMPT)


def _entry_path(entry):
    return _REPO_ROOT / entry


def _run_help(entry):
    # The cwd is an unrelated empty directory: neither the repo root nor the
    # entry's own directory is importable from it.
    with tempfile.TemporaryDirectory() as host:
        return subprocess.run(
            [sys.executable, "-I", str(_entry_path(entry)), "--help"],
            cwd=host, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180, check=False,
        )


def _has_top_level_main_guard(path):
    """True when the module top level carries an ``__name__ == "__main__"`` test."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if not isinstance(node, ast.If):
            continue
        test = node.test
        has_name = any(isinstance(sub, ast.Name) and sub.id == "__name__"
                       for sub in ast.walk(test))
        has_main = any(isinstance(sub, ast.Constant)
                       and sub.value == "__main__"
                       for sub in ast.walk(test))
        if has_name and has_main:
            return True
    return False


def _entry_files_on_tree(root):
    """Entry files actually on the tree, same caliber as probe-1 A."""
    found = set()
    for base in ("skills/software-project-governance/infra", "adapters"):
        for path in (root / base).rglob("*.py"):
            relative = path.relative_to(root)
            if "tests" in relative.parts:
                continue
            if _has_top_level_main_guard(path):
                found.add(relative.as_posix())
    return found


class EntryIsolationTests(unittest.TestCase):
    def test_entries_start_under_python_isolated(self):
        for entry in TESTED:
            with self.subTest(entry=entry):
                result = _run_help(entry)
                self.assertEqual(
                    result.returncode, 0,
                    "{0}: python -I --help exited {1}\nstdout: {2}\nstderr: {3}".format(
                        entry, result.returncode,
                        result.stdout[-2000:], result.stderr[-4000:]),
                )
                self.assertNotIn(
                    "ModuleNotFoundError", result.stderr,
                    "{0}: a sibling import was not resolvable under python -I\n"
                    "stderr: {1}".format(entry, result.stderr[-4000:]),
                )

    def test_exempt_entries_import_under_python_isolated(self):
        # ``runpy.run_path`` executes the module body without
        # ``__name__ == "__main__"``, so no manual smoke/default action runs.
        program = (
            "import runpy, sys; "
            "runpy.run_path(sys.argv[1], run_name='entry_isolation_probe')"
        )
        for entry in IMPORT_ONLY_PROBES:
            with self.subTest(entry=entry):
                with tempfile.TemporaryDirectory() as host:
                    result = subprocess.run(
                        [sys.executable, "-I", "-c", program,
                         str(_entry_path(entry))],
                        cwd=host, capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=180,
                        check=False,
                    )
                self.assertEqual(
                    result.returncode, 0,
                    "{0}: module body failed to import under python -I\n"
                    "stderr: {1}".format(entry, result.stderr[-4000:]),
                )
                self.assertNotIn(
                    "ModuleNotFoundError", result.stderr,
                    "{0}: a sibling import was not resolvable under python -I\n"
                    "stderr: {1}".format(entry, result.stderr[-4000:]),
                )

    def test_archive_root_resolution_uses_the_isolated_script_dir(self):
        # archive's root resolvers fall back to _LEGACY_ROOT on ImportError.
        # Under -I the fallback would silently mask a lost self-location, so
        # assert the resolved host root is the cwd the process was started in.
        program = (
            "import runpy, sys; "
            "ns = runpy.run_path(sys.argv[1], run_name='archive_root_probe'); "
            "print(ns['HOST_PROJECT_ROOT'])"
        )
        with tempfile.TemporaryDirectory() as host:
            result = subprocess.run(
                [sys.executable, "-I", "-c", program,
                 str(_entry_path(
                     "skills/software-project-governance/infra/archive.py"))],
                cwd=host, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=180, check=False,
            )
            self.assertEqual(
                result.returncode, 0,
                "archive: module body failed under python -I\nstderr: {0}".format(
                    result.stderr[-4000:]),
            )
            lines = [line for line in result.stdout.splitlines() if line.strip()]
            self.assertTrue(lines, "archive: no HOST_PROJECT_ROOT printed")
            observed = Path(lines[-1].strip())
            expected = Path(host).resolve()
        self.assertEqual(
            observed, expected,
            "archive: HOST_PROJECT_ROOT did not resolve from the -I cwd "
            "(self-location lost; the _LEGACY_ROOT fallback was taken)",
        )

    def test_entries_match_the_tree(self):
        on_tree = _entry_files_on_tree(_REPO_ROOT)
        self.assertEqual(
            sorted(on_tree - set(ENTRIES)), [],
            "entry files on the tree that ENTRIES does not list",
        )
        self.assertEqual(
            sorted(set(ENTRIES) - on_tree), [],
            "ENTRIES paths that are not top-level entry files on the tree",
        )

    def test_entry_set_is_fully_accounted_for(self):
        # The count pins the probe-1 A inventory (infra 31 + adapters 7) plus
        # the six FEAT-143 D0 baseline CLIs, the FEAT-144 D1 governance_index.py
        # entry, the FEAT-151 D5 sync_rule_projection.py entry and the two
        # FEAT-152 D6 scenario-card entries = 48; the tree scan in
        # test_entries_match_the_tree is what actually catches an unlisted new
        # entry.
        # FEAT-152 D6 scenario-card entries and the two FEAT-153 D7 entries
        # (context_burden, dispatch_check) = 50; the tree scan in
        # test_entries_match_the_tree is what actually catches an unlisted new
        # entry.
        self.assertEqual(len(ENTRIES), 52)
        self.assertEqual(len(set(ENTRIES)), len(ENTRIES))
        self.assertEqual(set(TESTED) | set(IMPORT_ONLY_PROBES), set(ENTRIES))
        self.assertEqual(set(IMPORT_ONLY_PROBES), set(EXEMPT))
        self.assertFalse(set(TESTED) & set(IMPORT_ONLY_PROBES))

    def test_exempt_entries_carry_a_reason(self):
        for entry in EXEMPT:
            self.assertIn(entry, ENTRIES)
            self.assertTrue(EXEMPT[entry].strip(),
                            "{0}: exemption needs a reason".format(entry))


if __name__ == "__main__":
    unittest.main()
