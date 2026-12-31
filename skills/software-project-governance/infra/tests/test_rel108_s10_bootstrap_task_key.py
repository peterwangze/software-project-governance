"""REL-108 S10 — the bootstrap report carries no hardcoded task id.

Design: ``.governance/materials/REL-108/design-0.102.1.md`` §S10 — the
``task`` key that was always ``FEAT-033`` is deleted and ``REPORT_SCHEMA``
becomes ``governance-bootstrap/3``.  FEAT-146 D3 (0.104.0) bumps the schema
to ``governance-bootstrap/4`` (additive faces only, design §4.6/§10.1); the
same no-``task`` guard applies to the live schema.

Both payload sites the slice names are covered: the normal aggregate and the
DEC-080 fail-closed refusal face. The refusal face is a separate literal
dict — a re-added constant would otherwise survive there unseen, because no
other test reads that payload's schema.

The guard is on the KEY, not on the string: provenance labels legitimately
name FEAT-033 (``health.reason`` "v1 contract (FEAT-033)", the text header),
and the slice does not retire them.

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_rel108_s10_bootstrap_task_key.py -q
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import bootstrap_aggregate as ba  # noqa: E402

_NEW_SCHEMA = "governance-bootstrap/4"


def _run(project_root):
    """Invoke cmd_governance_bootstrap and return the parsed JSON payload."""
    args = ba.build_arg_parser().parse_args(
        ["--project-root", str(project_root), "--format", "json"])
    buf = io.StringIO()
    with redirect_stdout(buf):
        ba.cmd_governance_bootstrap(args)
    return json.loads(buf.getvalue())


class PayloadFaceTests(unittest.TestCase):
    """The normal aggregate: no ``task`` key, schema at /4 (D3 bump)."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.payload = _run(cls.root)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_task_key_is_gone(self):
        self.assertNotIn("task", self.payload)

    def test_schema_bumped_to_version_3(self):
        self.assertEqual(self.payload["schema"], _NEW_SCHEMA)
        self.assertTrue(self.payload["schema"].endswith("/4"))

    def test_text_face_carries_the_bumped_schema(self):
        text = ba.format_text(self.payload)
        self.assertIn(_NEW_SCHEMA, text)
        self.assertNotIn("governance-bootstrap/3", text)


class FailClosedFaceTests(unittest.TestCase):
    """DEC-080 refusal payload is its own literal — same two facts apply."""

    def test_refusal_payload_drops_task_and_bumps_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "no-such-root-xyz"
            args = ba.build_arg_parser().parse_args(
                ["--project-root", str(missing), "--format", "json"])
            buf = io.StringIO()
            with redirect_stdout(buf):
                with self.assertRaises(SystemExit) as ctx:
                    ba.cmd_governance_bootstrap(args)
        self.assertEqual(ctx.exception.code, 1)
        payload = json.loads(buf.getvalue())
        self.assertFalse(payload["resolve"]["resolved_root_ok"])
        self.assertNotIn("task", payload)
        self.assertEqual(payload["schema"], _NEW_SCHEMA)


class ToolsDocSyncTests(unittest.TestCase):
    """TOOLS.md TOOL-054 names the live schema, not a stale token (CR0-2).

    The sync is otherwise a human judgement (this slice and dec08904 both
    were); the expected token is read off ``ba.REPORT_SCHEMA`` so a future
    bump reddens here instead of leaving the index one version behind.
    """

    def test_tools_index_names_the_current_report_schema(self):
        # assertTrue/False, not assertIn: the index is ~90KB, so a failure
        # must name the token instead of dumping the whole file.
        token = "`%s`" % ba.REPORT_SCHEMA
        text = (_INFRA_DIR / "TOOLS.md").read_text(encoding="utf-8")
        self.assertTrue(token in text,
                        "TOOLS.md TOOL-054 does not name %s" % token)
        self.assertFalse("governance-bootstrap/2" in text,
                         "TOOLS.md still carries the superseded "
                         "governance-bootstrap/2 token")


class ModuleLevelGuardTests(unittest.TestCase):
    """The constant named by the slice (:83) is deleted, not merely unread."""

    def test_hardcoded_task_constant_is_deleted(self):
        self.assertFalse(hasattr(ba, "TASK_ID"))
        source = (_INFRA_DIR / "bootstrap_aggregate.py").read_text(
            encoding="utf-8")
        for line in source.split("\n"):
            self.assertFalse(line.startswith("TASK_ID = "),
                             "hardcoded task constant re-added: %s" % line)
