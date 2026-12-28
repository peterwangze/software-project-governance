"""FIX-709 GXN: coverage gaps named by the G3N review's notes.

Basis: code-review-G3N notes 6 (N-8) and 8 (N-8's second half), plus P11
(a changed case states its basis).  These are coverage pins, not behaviour
changes: the tuple branch of the release text renderer and the combination
"stale rehearsal fixture + a structural rehearsal problem" were only read
from the code, never exercised.
"""

import argparse
import io
import sys
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(INFRA))

from checks import dsh_boundary as boundary
import release_scope
from resolve_entry import read_active_version

_ACTIVE_VERSION = read_active_version() or "0.0.0"


class ReleaseTextTupleWarningTests(unittest.TestCase):
    """G3N N-8: a tuple in ``details`` renders once per entry, never split."""

    def test_tuple_warnings_render_one_line_each(self):
        from release_validation_cli import cmd_check_release

        payload = {
            "pass": True, "issues": [], "report_only": [],
            "details": {"release_warnings": ("first warning", "second warning")},
        }
        args = argparse.Namespace(
            json=False, version=None, runtime_adapters=False,
            skip_execution_gates=True, lineage_mode="candidate")
        with redirect_stdout(io.StringIO()) as out:
            cmd_check_release(args,
                              check_release_readiness=lambda **kwargs: payload,
                              write_cli_json=lambda *a, **k: None)
        text = out.getvalue()
        warn_lines = [line for line in text.splitlines()
                      if line.startswith("  [WARN]")]
        # A tuple is iterated entry-by-entry: exactly two lines, in order.
        # (The old failure mode printed one line per character.)
        self.assertEqual(warn_lines, [
            "  [WARN] release warnings — first warning",
            "  [WARN] release warnings — second warning",
        ])


class RehearsalStalePlusStructureTests(unittest.TestCase):
    """G3N N-8: under the scope, a stale fixture is disclosed while a
    structural rehearsal problem is still returned as a failure."""

    _TODAY = date(2026, 12, 19)
    _STALE = "2020-01-01T00:00:00+00:00"

    def test_scoped_stale_plus_structure_keeps_the_structure_finding(self):
        release_scope.activate(release_scope.ReleaseScope(
            version=_ACTIVE_VERSION))
        self.addCleanup(release_scope.activate, None)
        with redirect_stdout(io.StringIO()) as out:
            findings = boundary.rehearsal_findings(
                {"captured_at": self._STALE, "dsh_version": "0.9.9"},
                {"captured_at": self._STALE, "dsh_version": "0.9.9"},
                ttl_days=180, today=self._TODAY)
        joined = "\n".join(findings)
        self.assertIn("rehearsal no-op", joined)
        self.assertIn("time order", joined)
        self.assertNotIn("EVIDENCE-STALE", joined)
        self.assertIn(boundary.TTL_REPORT_ONLY_PREFIX, out.getvalue())


if __name__ == "__main__":
    unittest.main()
