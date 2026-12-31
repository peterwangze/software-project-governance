"""Run the public Ubuntu suite and surface tests lost to missing dependencies."""

import sys
import unittest
from pathlib import Path


# These tests read the current host project's private governance records.
PRIVATE_DATA_TESTS = {
    "test_hooks.RealEvdStep12ReplayTests.test_current_real_rows_all_clean_under_real_step12",
    "test_triage_write_guard.GovernanceWriteGuardPlanTrackerTests.test_live_plan_tracker_flags_only_known_m1_rows",
    # FEAT-145 D2: Check 44 real .governance read-only trial (new rows 0 WARN).
    "test_citation_origin.SectionAndRegistrationTests.test_real_governance_read_only_trial",
}

# The encoding control also requires Windows PowerShell with ANSI code page 936.
WINDOWS_TESTS = {
    "test_loop_learning.LearningTest.test_windows_state_lock_timeout_preserves_state",
    "test_rel108_s26_completed_review_scope.ProductEvidenceWindowTests.test_unknown_windows_launcher_cannot_read_history_via_an_unrelated_git_exec_path",
    "test_rel108_s26_completed_review_scope.ProductEvidenceWindowTests.test_windows_bootstrap_budget_controls_the_process_doing_the_git_read",
    "test_verify_workflow.BootstrapScriptTests.test_bootstrap_cmd_success_emits_envelope_on_windows",
    "test_verify_workflow.BootstrapScriptTests.test_bootstrap_cmd_timeout_classified_on_windows",
    "test_utf8_read_guard.Utf8ReadSimulationTests.test_bare_getcontent_reproduces_gbk_mojibake_on_gbk_codepage",
}

# D1: requires the POSIX WAL whitelist (Linux SQLite >= 3.51.3); the regular
# Ubuntu 3.11 suite runs system SQLite 3.45.1 and skips by design. The
# sqlite-selfbuilt-probe job runs this case against self-built SQLite 3.51.3.
SELF_BUILT_WAL_TESTS = {
    "test_windows_d1.WalConcurrentReaderRebuildTests.test_wal_reader_sidecars_are_not_unlinked_during_rebuild",
}

# This test needs the locally installed legacy 0.103.3 reader (SPG_LEGACY_READER_INFRA,
# FIX-717 design addendum 6 H3). Ubuntu CI has no such install, so skipping is expected;
# the always-on structural compatibility test covers CI.
LEGACY_READER_TESTS = {
    "test_fix717_task_line_window.Round1ReworkTests.test_m1_02_0_103_3_reader_reads_new_path_window_field",
}


def main():
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root))
    suite = unittest.defaultTestLoader.discover(
        str(root / "skills/software-project-governance/infra/tests")
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    allowed = (PRIVATE_DATA_TESTS | WINDOWS_TESTS
               | SELF_BUILT_WAL_TESTS | LEGACY_READER_TESTS)
    unexpected = [(test.id(), reason) for test, reason in result.skipped
                  if test.id() not in allowed]
    for test_id, reason in unexpected:
        print(f"Unexpected Ubuntu skip: {test_id}: {reason}", file=sys.stderr)
    return 0 if result.testsRun and result.wasSuccessful() and not unexpected else 1


if __name__ == "__main__":
    sys.exit(main())
