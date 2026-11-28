"""Unit tests for cleanup.py — FIX-053 follow-up.

Run:
    python -m unittest discover -s skills/software-project-governance/infra/tests -v
"""

import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import cleanup

_REAL_MANIFEST = _INFRA_DIR.parent / "core" / "manifest.json"
_MANIFEST_REL = Path("skills") / "software-project-governance" / "core" / "manifest.json"

# FIX-577 fixture: children first, matching the cleaner's bottom-up order.
_EXPECTED_DIRS = [
    "skills/software-project-governance/stray",
    "lib/pack/empty-a/empty-b",
    "lib/pack/empty-a",
    "lib/pack",
]


class TestPluginScopeDirs(unittest.TestCase):
    """Verification that PLUGIN_SCOPE_DIRS covers all manifest-declared
    plugin directories (FIX-053 review finding F-001)."""

    def test_adapters_in_plugin_scope_dirs(self):
        """`adapters/` is declared in manifest.json product.entries and
        must be included in PLUGIN_SCOPE_DIRS so residual files under
        adapters/ are detected by scan_actual()."""
        self.assertIn(
            "adapters",
            cleanup.PLUGIN_SCOPE_DIRS,
            "FIX-053 F-001: PLUGIN_SCOPE_DIRS must include 'adapters' "
            "(declared in manifest.json product.entries line 32)",
        )

    def test_all_manifest_dirs_covered(self):
        """Every top-level directory declared in manifest.json
        product.entries must appear in or be a child of an entry in
        PLUGIN_SCOPE_DIRS.

        Nested dirs like ``skills/software-project-governance/core/``
        are already covered because ``skills/`` is in PLUGIN_SCOPE_DIRS
        and scan_actual() uses rglob.
        """
        manifest_path = (
            _INFRA_DIR.parent / "core" / "manifest.json"
        )
        if not manifest_path.exists():
            manifest_path = (
                Path.cwd()
                / "skills"
                / "software-project-governance"
                / "core"
                / "manifest.json"
            )

        if not manifest_path.exists():
            self.skipTest("manifest.json not found — cannot verify coverage")

        import json
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)

        manifest_dirs = set()
        for entry in manifest.get("product", {}).get("entries", []):
            if entry["type"] == "dir":
                dir_name = entry["path"].rstrip("/").rstrip("\\")
                manifest_dirs.add(dir_name)

        # A dir is "covered" if it IS in PLUGIN_SCOPE_DIRS, or is a
        # child of an entry in PLUGIN_SCOPE_DIRS.
        uncovered = set()
        for d in sorted(manifest_dirs):
            covered = d in cleanup.PLUGIN_SCOPE_DIRS or any(
                d.startswith(sd + "/") or d.startswith(sd + "\\")
                for sd in cleanup.PLUGIN_SCOPE_DIRS
            )
            if not covered:
                uncovered.add(d)

        self.assertEqual(
            set(),
            uncovered,
            f"FIX-053 F-001: manifest.json declares these top-level "
            f"dirs not covered by PLUGIN_SCOPE_DIRS: {uncovered}",
        )


def _build_non_exclusive_fixture(root: Path) -> None:
    """Create the FIX-577 non-exclusive-root fixture under *root*.

    ``root`` must be a temporary directory: the non-dry-run cases delete
    from it.  The manifest is a copy of the real one.
    """
    core = root / "skills" / "software-project-governance" / "core"
    core.mkdir(parents=True)
    shutil.copyfile(_REAL_MANIFEST, core / "manifest.json")

    # P0 residue: opening the deletion gate; ``stray/`` empties afterwards.
    stray = root / "skills" / "software-project-governance" / "stray"
    stray.mkdir(parents=True)
    (stray / "old.txt").write_text("legacy residue\n", encoding="utf-8")

    # ``lib/`` is a directory entry: keep.txt is canonical, so lib/ stays.
    (root / "lib").mkdir()
    (root / "lib" / "keep.txt").write_text("user data\n", encoding="utf-8")
    (root / "lib" / "pack" / "empty-a" / "empty-b").mkdir(parents=True)

    # Same-named user dir with a file: must survive.
    (root / "commands").mkdir()
    (root / "commands" / "user-note.md").write_text("user note\n", encoding="utf-8")

    # Outside the cleanup scope: never scanned, never cleaned.
    (root / "docs" / "figures" / "empty-x" / "empty-y").mkdir(parents=True)


def _dir_snapshot(root: Path) -> set:
    """Return every directory under *root* as a relative posix path."""
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_dir()
    }


def _printed_dirs(text: str) -> list:
    """Extract the directory list from a dry-run report."""
    dirs = []
    collecting = False
    for line in text.splitlines():
        if line.startswith("[DRY-RUN] Would remove"):
            collecting = True
            continue
        if collecting:
            if line.startswith("  - "):
                dirs.append(line[4:].strip())
            else:
                break
    return dirs


class TestCleanupDirectoryScope(unittest.TestCase):
    """FIX-577: dry-run reports the directories it would remove, and
    empty-dir cleanup never leaves the manifest cleanup scope."""

    def _run(self, root: Path, **kwargs):
        """Run the cleaner with an explicit target root; capture stdout."""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            report = cleanup.run_cleanup(
                manifest_path=root / _MANIFEST_REL,
                target_root=root,
                **kwargs,
            )
        return report, buf.getvalue()

    def test_dry_run_reports_directories_without_deleting(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)

            report, stdout = self._run(root, dry_run=True)

            self.assertEqual(_EXPECTED_DIRS, report["directories_to_delete"])
            self.assertEqual(
                ["skills/software-project-governance/stray/old.txt"],
                report["files_to_delete"],
            )
            self.assertEqual(_EXPECTED_DIRS, _printed_dirs(stdout))

            # A dry run must not touch the fixture.
            self.assertTrue(
                (root / "skills/software-project-governance/stray/old.txt").is_file()
            )
            self.assertTrue((root / "lib" / "pack" / "empty-a" / "empty-b").is_dir())
            self.assertTrue(
                (root / "docs" / "figures" / "empty-x" / "empty-y").is_dir()
            )

    def test_non_dry_run_removes_only_scope_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)
            before = _dir_snapshot(root)

            report, _stdout = self._run(root, dry_run=False)

            removed = before - _dir_snapshot(root)
            self.assertEqual(set(_EXPECTED_DIRS), removed)
            self.assertEqual(_EXPECTED_DIRS, report["directories_to_delete"])
            self.assertFalse(
                (root / "skills/software-project-governance/stray/old.txt").exists()
            )

            # Everything outside the cleanup scope is untouched.
            self.assertTrue(
                (root / "docs" / "figures" / "empty-x" / "empty-y").is_dir()
            )
            self.assertTrue((root / "commands" / "user-note.md").is_file())
            self.assertTrue((root / "lib" / "keep.txt").is_file())

    def test_scope_dir_symlink_is_not_walked(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "root"
            outside = base / "outside"
            root.mkdir()
            outside.mkdir()
            _build_non_exclusive_fixture(root)

            shutil.move(str(root / "lib"), str(outside / "lib"))
            try:
                (root / "lib").symlink_to(
                    outside / "lib", target_is_directory=True
                )
            except (OSError, NotImplementedError):
                self.skipTest("directory symlinks unavailable on this host")

            report, _stdout = self._run(root, dry_run=True)
            self.assertEqual(
                ["skills/software-project-governance/stray"],
                report["directories_to_delete"],
            )

            self._run(root, dry_run=False)
            self.assertTrue((root / "lib").is_symlink())
            self.assertTrue((outside / "lib" / "keep.txt").is_file())
            self.assertTrue(
                (outside / "lib" / "pack" / "empty-a" / "empty-b").is_dir()
            )

    def test_scope_dir_reported_as_link_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)

            real_is_symlink = Path.is_symlink
            scope_link = root / "lib"

            def fake_is_symlink(path):
                if path == scope_link:
                    return True
                return real_is_symlink(path)

            with mock.patch.object(Path, "is_symlink", fake_is_symlink):
                dirs = cleanup.compute_dirs_to_delete(
                    root,
                    ["skills/software-project-governance/stray/old.txt"],
                    ["lib", "skills"],
                )

            self.assertEqual(
                ["skills/software-project-governance/stray"], dirs
            )

    def test_three_way_directory_list_equality(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)

            dry_report, dry_stdout = self._run(root, dry_run=True)
            json_report, json_stdout = self._run(
                root, dry_run=True, json_output=True
            )
            self.assertEqual(json_report, json.loads(json_stdout))

            # Dry run, JSON and the actual removals expose one list.
            self.assertEqual(_EXPECTED_DIRS, dry_report["directories_to_delete"])
            self.assertEqual(_EXPECTED_DIRS, json_report["directories_to_delete"])
            self.assertEqual(
                json_report["directories_to_delete"], _printed_dirs(dry_stdout)
            )

            before = _dir_snapshot(root)
            real_report, _stdout = self._run(root, dry_run=False)
            removed = before - _dir_snapshot(root)
            self.assertEqual(
                sorted(real_report["directories_to_delete"]), sorted(removed)
            )
            self.assertEqual(_EXPECTED_DIRS, real_report["directories_to_delete"])

    def test_empty_delete_list_reports_no_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)

            # P2 only: the P0 residue opens no gate, so nothing is listed.
            dry_report, dry_stdout = self._run(
                root, dry_run=True, categories=["P2"]
            )
            self.assertEqual([], dry_report["files_to_delete"])
            self.assertEqual([], dry_report["directories_to_delete"])
            self.assertEqual([], _printed_dirs(dry_stdout))

            json_report, _stdout = self._run(
                root, dry_run=True, json_output=True, categories=["P2"]
            )
            self.assertEqual([], json_report["directories_to_delete"])

            before = _dir_snapshot(root)
            real_report, _stdout = self._run(
                root, dry_run=False, categories=["P2"]
            )
            self.assertEqual([], real_report["directories_to_delete"])
            self.assertEqual(before, _dir_snapshot(root))

    def test_user_files_in_declared_dirs_are_never_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)

            report, _stdout = self._run(root, dry_run=True)
            self.assertNotIn("lib/keep.txt", report["files_to_delete"])
            self.assertNotIn("commands/user-note.md", report["files_to_delete"])

            self._run(root, dry_run=False)
            self.assertTrue((root / "lib" / "keep.txt").is_file())
            self.assertTrue((root / "commands" / "user-note.md").is_file())


if __name__ == "__main__":
    unittest.main()
