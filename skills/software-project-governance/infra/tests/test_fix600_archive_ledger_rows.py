"""Evidence volumes participate in the write guard's existing two-reader disclosure."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

from governance_write_shapes import _ledger_rows_face


class ArchiveLedgerRowsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.gov = Path(temporary.name) / ".governance"
        self.cold = self.gov / "archive" / "evidence"
        self.cold.mkdir(parents=True)

    def test_moved_row_keeps_its_disclosure_with_new_physical_location(self):
        row = '| RECO-9 | until { | after |\n'.encode()
        hot = self.gov / "evidence-log.md"
        hot.write_bytes(row)
        first, = _ledger_rows_face(self.gov)["issues"]
        volume = self.cold / "old-name.md"
        # A literal NEL in prose occupies one physical line.
        contents = "old\u0085title\n| SHORT | a |\n".encode() + row
        volume.write_bytes(contents)
        hot.write_bytes(b"")
        report = _ledger_rows_face(self.gov)
        self.assertEqual("PASS", report["status"])
        self.assertEqual([dict(first, file=".governance/archive/evidence/old-name.md", line=3)],
                         report["issues"])
        self.assertEqual(contents, volume.read_bytes())

    def test_prefilter_preserves_disagreement_even_at_equal_width_and_without_openers(self):
        row = '| X-1 | a "b`c"d | e` | f | g` | h |'
        (self.cold / "legacy.md").write_text(row + "\n|\n", encoding="utf-8")
        issues = _ledger_rows_face(self.gov)["issues"]
        self.assertEqual([1, 2], [item["line"] for item in issues])
        self.assertIn("格数相同", issues[0]["detail"])
        self.assertEqual("ledger_row_split_disagreement", issues[1]["type"])

    def test_missing_empty_and_unreadable_volumes(self):
        self.cold.rmdir()
        self.assertEqual({"status": "SKIPPED", "issues": []}, _ledger_rows_face(self.gov))
        self.cold.mkdir()
        (self.cold / "empty.md").touch()
        self.assertEqual({"status": "PASS", "issues": []}, _ledger_rows_face(self.gov))
        (self.cold / "broken.md").write_bytes(b"\xff")
        (self.cold / "valid.md").write_text("| EVD-2 | open [ | end |", encoding="utf-8")
        other = self.cold.parent / "decisions"
        other.mkdir()
        (other / "old.md").write_text("| DEC-4 | open [ | end |", encoding="utf-8")
        report = _ledger_rows_face(self.gov)
        self.assertEqual("PASS", report["status"])
        self.assertEqual([("ledger_rows_unreadable", ".governance/archive/evidence/broken.md", None),
                          ("ledger_row_split_disagreement", ".governance/archive/evidence/valid.md", 1)],
                         [(item["type"], item["file"], item["line"]) for item in report["issues"]])

    def test_directory_read_failure_is_reported_alongside_hot_results(self):
        hot = self.gov / "evidence-log.md"
        hot.write_text("| EVD-2 | open [ | end |", encoding="utf-8")
        iterdir = Path.iterdir

        def guarded_iterdir(path):
            if path == self.cold:
                raise PermissionError("directory access denied")
            return iterdir(path)

        with patch.object(Path, "iterdir", guarded_iterdir):
            report = _ledger_rows_face(self.gov)
        issues = {issue["file"]: issue for issue in report["issues"]}
        self.assertEqual("PASS", report["status"])
        self.assertEqual("EVD-2", issues[".governance/evidence-log.md"]["task_id"])
        refused = issues[".governance/archive/evidence"]
        self.assertEqual("ledger_rows_unreadable", refused["type"])
        self.assertIn("directory access denied", refused["detail"])
