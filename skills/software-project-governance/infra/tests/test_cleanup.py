"""Unit tests for cleanup.py — FIX-053 follow-up.

Run:
    python -m unittest discover -s skills/software-project-governance/infra/tests -v
"""

import contextlib
import io
import json
import shutil
import stat
import subprocess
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

    def test_directory_cleanup_uses_the_manifest_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)
            manifest_path = root / _MANIFEST_REL
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["cleanup_scope"]["directories"] = ["skills"]
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            report, _ = self._run(root, dry_run=False)

            stray = "skills/software-project-governance/stray"
            self.assertEqual([stray], report["directories_to_delete"])
            self.assertFalse((root / stray).exists())
            self.assertTrue((root / "lib/pack/empty-a/empty-b").is_dir())

    def test_scheduled_child_symlink_keeps_its_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            _build_non_exclusive_fixture(root)
            stray = "skills/software-project-governance/stray"
            link = root / stray / "linked-file"
            target = Path(tmp) / "outside.txt"
            target.write_text("outside the installation", encoding="utf-8")
            try:
                link.symlink_to(target)
            except (NotImplementedError, OSError) as exc:
                self.skipTest(f"file symlinks unavailable on this host: {exc}")

            report, _ = self._run(root, dry_run=True)

            self.assertIn(f"{stray}/linked-file", report["files_to_delete"])
            self.assertNotIn(stray, report["directories_to_delete"])

    def test_real_cleanup_skips_directories_reported_as_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)
            lib = root / "lib"
            stray = root / "skills/software-project-governance/stray"
            residue = stray / "old.txt"
            before = _dir_snapshot(lib)
            real_is_symlink = Path.is_symlink

            def reported_as_link(path):
                return path in (lib, residue) or real_is_symlink(path)

            with mock.patch.object(Path, "is_symlink", reported_as_link):
                report, _ = self._run(root, dry_run=False)

            self.assertFalse(residue.exists())
            self.assertTrue(stray.is_dir())
            self.assertEqual([], report["directories_to_delete"])
            self.assertEqual(before, _dir_snapshot(lib))
            self.assertEqual("user data\n", (lib / "keep.txt").read_text(encoding="utf-8"))

    def test_failed_file_deletion_keeps_parent_out_of_removed_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)
            residue = root / "skills/software-project-governance/stray/old.txt"
            original_mode = residue.stat().st_mode
            residue.chmod(stat.S_IREAD)
            try:
                with contextlib.ExitStack() as stack:
                    if sys.platform != "win32":
                        # POSIX allows unlinking read-only files in writable directories.
                        real_unlink = Path.unlink

                        def unlink(path, *args, **kwargs):
                            if path == residue:
                                raise PermissionError("read-only fixture")
                            return real_unlink(path, *args, **kwargs)

                        stack.enter_context(mock.patch.object(Path, "unlink", unlink))
                    stderr = stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
                    report, stdout = self._run(root, dry_run=False)

                self.assertIn("ERROR deleting", stderr.getvalue())
                self.assertEqual(_EXPECTED_DIRS, report["directories_to_delete"])
                self.assertTrue(residue.is_file())
                self.assertTrue(residue.parent.is_dir())
                self.assertFalse((root / "lib/pack").exists())
                self.assertIn("  Removed 3 empty director(y/ies)", stdout.splitlines())
            finally:
                if residue.exists():
                    residue.chmod(original_mode)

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


# ── FIX-585: project-directory refusal ────────────────────────

_EXCLUSIVE_JSON_KEYS = {
    "manifest_version",
    "dry_run",
    "total_actual_files",
    "total_canonical_files",
    "cleanup_scope_dirs",
    "total_redundant",
    "classification",
    "files_to_delete",
    "directories_to_delete",
    "details",
}


def _note_line(evidence) -> str:
    """Return the dry-run note printed on a project directory."""
    return (
        "[NOTE] Target root looks like a project directory "
        f"({'; '.join(evidence)}). A real run would be refused here. "
        "The list above is not a deletion list for this directory."
    )


def _refusal_envelope(evidence) -> str:
    """Return the four-line stderr envelope for a refused real run."""
    return (
        "[CLEANUP-ERR-004] Real cleanup refused: the target root is a "
        "project directory, not an exclusive plugin install root.\n"
        f"  Evidence: {'; '.join(evidence)}\n"
        "  Nothing was deleted. The list printed on stdout is not a "
        "deletion list for this directory: it mixes this plugin's\n"
        "  leftovers with files that are not this plugin's. To clean for "
        "real, run this tool on the plugin's own install root (a directory "
        "that contains only this plugin).\n"
    )


def _file_snapshot(root: Path) -> set:
    """Return every file under *root* as a relative posix path."""
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file()
    }


def _run_refusal_case(root: Path, **kwargs):
    """Run the cleaner, capturing both streams and any SystemExit code."""
    out, err = io.StringIO(), io.StringIO()
    report = None
    code = None
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            report = cleanup.run_cleanup(
                manifest_path=root / _MANIFEST_REL,
                target_root=root,
                **kwargs,
            )
        except SystemExit as exc:
            code = exc.code
    return report, code, out.getvalue(), err.getvalue()


def _evidence_listing(iterdir):
    """Replace directory listing only while the project evidence is collected."""
    scan = cleanup.project_directory_evidence

    def collect(*args, **kwargs):
        with mock.patch.object(Path, "iterdir", iterdir):
            return scan(*args, **kwargs)

    return mock.patch.object(cleanup, "project_directory_evidence", collect)


def _add_user_skill(root: Path) -> None:
    skill = root / "skills" / "user-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("user skill\n", encoding="utf-8")


def _build_skill_pack_fixture(root: Path, user_skill: str = "skill") -> None:
    """Minimal plugin-in-project layout: manifest copy, P0 residue, skill."""
    core = root / "skills" / "software-project-governance" / "core"
    core.mkdir(parents=True)
    shutil.copyfile(_REAL_MANIFEST, core / "manifest.json")
    stray = root / "skills" / "software-project-governance" / "stray"
    stray.mkdir(parents=True)
    (stray / "old.txt").write_text("legacy residue\n", encoding="utf-8")
    if user_skill == "skill":
        _add_user_skill(root)
    elif user_skill == "empty":
        (root / "skills" / "user-skill").mkdir(parents=True)
    elif user_skill == "file":
        (root / "skills" / "notes.md").write_text("user notes\n", encoding="utf-8")


_MARKET_TOP_FILES = [
    ".gitattributes",
    ".gitignore",
    "AGENTS.md",
    "LICENSE",
    "README.md",
    "changelog.md",
    "cordis.patch.yml",
    "marketplace.json",
    "package.json",
    "pyproject.toml",
]

_MARKET_TOP_DIRS = [
    ".agents",
    ".claude-plugin",
    ".codex-plugin",
    ".zcode-plugin",
    ".github",
    "adapters",
    "agent-presets",
    "agents",
    "benchmarks",
    "commands",
    "docs",
    "lib",
    "project",
    "skills",
    "tests",
    "web",
]

_SKILL_DIRS = [
    "stage-architecture",
    "stage-cicd",
    "stage-development",
    "stage-infra",
    "stage-initiation",
    "stage-maintenance",
    "stage-operations",
    "stage-release",
    "stage-research",
    "stage-selection",
    "stage-testing",
    "code-review",
    "design-review",
    "main-workflow",
    "okr",
    "pr-faq",
    "release-checklist",
    "release-review",
    "requirement-clarification",
    "requirement-review",
    "retro-meeting",
    "retro-review",
    "six-pager",
    "tech-review",
    "test-review",
]


def _build_market_install_fixture(root: Path) -> None:
    """Approximate a real marketplace install root (design addendum 4.2)."""
    for name in _MARKET_TOP_FILES:
        (root / name).write_text(f"{name}\n", encoding="utf-8")
    for name in _MARKET_TOP_DIRS:
        (root / name).mkdir(parents=True, exist_ok=True)

    # Declared content in every cleanup-scope directory keeps it alive.
    scoped_files = {
        ".agents/plugins/example.json": "{}\n",
        ".claude-plugin/marketplace.json": "{}\n",
        ".codex-plugin/plugin.json": "{}\n",
        ".zcode-plugin/plugin.json": "{}\n",
        "adapters/manifest_report.py": "# adapter\n",
        "agent-presets/governance/preset.yml": "name: governance\n",
        "agents/governance-developer.md": "# agent\n",
        "commands/overview.md": "# command\n",
        "lib/index.js": "module.exports = {};\n",
    }
    for rel, content in scoped_files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    main = root / "skills" / "software-project-governance"
    (main / "core").mkdir(parents=True)
    shutil.copyfile(_REAL_MANIFEST, main / "core" / "manifest.json")
    (main / "SKILL.md").write_text("# skill\n", encoding="utf-8")
    stray = main / "stray"
    stray.mkdir()
    (stray / "old.txt").write_text("legacy residue\n", encoding="utf-8")

    for name in _SKILL_DIRS:
        skill = root / "skills" / name
        skill.mkdir()
        (skill / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")

    (root / "web" / "index.html").write_text("<html></html>\n", encoding="utf-8")


class TestProjectDirectoryRefusal(unittest.TestCase):
    """FIX-585: a project directory is listed but never really cleaned."""

    def _assert_refused(self, root: Path):
        before_dirs = _dir_snapshot(root)
        before_files = _file_snapshot(root)
        report, code, _stdout, stderr = _run_refusal_case(root, dry_run=False)
        self.assertIsNone(report)
        self.assertEqual(4, code)
        self.assertIn("[CLEANUP-ERR-004]", stderr)
        self.assertIn("not a deletion list", stderr)
        self.assertEqual(before_dirs, _dir_snapshot(root))
        self.assertEqual(before_files, _file_snapshot(root))
        return stderr

    def test_listing_error_is_evidence_and_refuses_real_cleanup(self):
        for unreadable in (".", "skills"):
            with self.subTest(unreadable=unreadable), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _build_non_exclusive_fixture(root)
                expected = ["X " + unreadable]
                if unreadable == "skills":
                    (root / ".git").mkdir()
                    (root / "user-directory").mkdir()
                    expected += ["M1 .git", "F1 user-directory"]

                iterdir = Path.iterdir

                def fail_listing(path):
                    if path == root / unreadable:
                        raise OSError("fixture directory unavailable")
                    return iterdir(path)

                before_dirs = _dir_snapshot(root)
                before_files = {rel: (root / rel).read_bytes() for rel in _file_snapshot(root)}
                with _evidence_listing(fail_listing):
                    _, code, stdout, _ = _run_refusal_case(root, json_output=True)
                    self.assertIsNone(code)
                    self.assertEqual(json.loads(stdout)["project_evidence"], expected)
                    _, code, _, stderr = _run_refusal_case(root, dry_run=False)
                self.assertEqual(code, 4)
                self.assertEqual(stderr, _refusal_envelope(expected))
                self.assertEqual(_dir_snapshot(root), before_dirs)
                self.assertEqual({rel: (root / rel).read_bytes() for rel in _file_snapshot(root)}, before_files)

    def test_multiple_evidence_groups_and_paths_are_sorted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)
            for name in (".git", ".governance", "z-user", "a-user", "skills/z-local", "skills/a-local", "agents"):
                (root / name).mkdir()
            # A declared file makes agents a known, non-owned scope in this
            # manifest so its failed listing can coexist with real F2 evidence.
            agent = root / "agents" / "sample.md"
            agent.write_text("# fixture\n", encoding="utf-8")
            manifest = root / _MANIFEST_REL
            data = json.loads(manifest.read_text(encoding="utf-8"))
            data["product"]["entries"] = [e for e in data["product"]["entries"] if e["path"] != "agents/"]
            manifest.write_text(json.dumps(data), encoding="utf-8")
            iterdir = Path.iterdir

            def unordered_listing(path):
                if path == root / "agents":
                    raise OSError("fixture directory unavailable")
                return iter(sorted(iterdir(path), key=lambda entry: entry.name, reverse=True))

            with _evidence_listing(unordered_listing):
                _, code, stdout, _ = _run_refusal_case(root, json_output=True)
            self.assertIsNone(code)
            self.assertEqual(json.loads(stdout)["project_evidence"], [
                "X agents", "M1 .git", "M2 .governance", "F1 a-user", "F1 z-user",
                "F2 skills/a-local", "F2 skills/z-local",
            ])

    def test_merged_output_lists_files_before_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)
            (root / ".git").mkdir()
            proc = subprocess.run(
                [sys.executable, "-I", "-X", "utf8", str(_INFRA_DIR / "cleanup.py")],
                cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
            )
            self.assertEqual(proc.returncode, 4, proc.stdout)
            lines = proc.stdout.decode("utf-8").splitlines()
            header = "━━━ P0 — Must remove (1 file(s))"
            refusal = _refusal_envelope(["M1 .git"]).splitlines()[0]
            self.assertLess(lines.index(header), lines.index(refusal))

    def test_m1_dot_git_is_evidence(self):
        for as_file in (False, True):
            with self.subTest(git_is_file=as_file), \
                    tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _build_non_exclusive_fixture(root)
                if as_file:
                    (root / ".git").write_text(
                        "gitdir: elsewhere\n", encoding="utf-8"
                    )
                else:
                    (root / ".git").mkdir()
                    (root / ".git" / "HEAD").write_text(
                        "ref: refs/heads/main\n", encoding="utf-8"
                    )

                report, code, stdout, _stderr = _run_refusal_case(
                    root, dry_run=True, json_output=True
                )
                self.assertIsNone(code)
                self.assertEqual(
                    ["M1 .git"], json.loads(stdout)["project_evidence"]
                )
                self._assert_refused(root)

    def test_m2_dot_governance_is_evidence(self):
        for as_file in (False, True):
            with self.subTest(governance_is_file=as_file), \
                    tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _build_non_exclusive_fixture(root)
                if as_file:
                    (root / ".governance").write_text(
                        "ledger\n", encoding="utf-8"
                    )
                else:
                    (root / ".governance").mkdir()
                    (root / ".governance" / "plan-tracker.md").write_text(
                        "# tracker\n", encoding="utf-8"
                    )

                report, code, stdout, _stderr = _run_refusal_case(
                    root, dry_run=True, json_output=True
                )
                self.assertIsNone(code)
                self.assertEqual(
                    ["M2 .governance"], json.loads(stdout)["project_evidence"]
                )
                self._assert_refused(root)

    def test_f1_top_level_undeclared_dir_is_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)
            (root / "src").mkdir()
            (root / "src" / "extra.py").write_text("x = 1\n", encoding="utf-8")

            report, code, stdout, _stderr = _run_refusal_case(
                root, dry_run=True, json_output=True
            )
            self.assertIsNone(code)
            self.assertEqual(["F1 src"], json.loads(stdout)["project_evidence"])
            self._assert_refused(root)

    def test_f2_user_skill_is_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_skill_pack_fixture(root)
            report, code, stdout, _stderr = _run_refusal_case(
                root, dry_run=True, json_output=True
            )
            self.assertIsNone(code)
            self.assertEqual(
                ["F2 skills/user-skill"], json.loads(stdout)["project_evidence"]
            )
            self._assert_refused(root)
            self.assertTrue(
                (root / "skills" / "user-skill" / "SKILL.md").is_file()
            )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_skill_pack_fixture(root, user_skill="file")
            report, code, stdout, _stderr = _run_refusal_case(
                root, dry_run=True, json_output=True
            )
            self.assertIsNone(code)
            self.assertEqual(
                ["F2 skills/notes.md"], json.loads(stdout)["project_evidence"]
            )
            self._assert_refused(root)
            self.assertTrue((root / "skills" / "notes.md").is_file())

    def test_e2e_project_shape_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)
            (root / ".governance").mkdir()
            (root / ".governance" / "plan-tracker.md").write_text(
                "# tracker\n", encoding="utf-8"
            )
            for name in ("CLAUDE.md", "AGENTS.md", "README.md", "GEMINI.md"):
                (root / name).write_text(f"{name}\n", encoding="utf-8")
            _add_user_skill(root)

            report, code, stdout, _stderr = _run_refusal_case(
                root, dry_run=True, json_output=True
            )
            self.assertIsNone(code)
            self.assertEqual(
                ["M2 .governance", "F2 skills/user-skill"],
                json.loads(stdout)["project_evidence"],
            )
            self._assert_refused(root)
            self.assertTrue(
                (root / "skills" / "user-skill" / "SKILL.md").is_file()
            )

    def test_repo_root_shape_refused_with_envelope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)
            (root / ".git").mkdir()
            (root / ".git" / "HEAD").write_text(
                "ref: refs/heads/main\n", encoding="utf-8"
            )
            (root / ".governance").mkdir()
            (root / ".governance" / "plan-tracker.md").write_text(
                "# tracker\n", encoding="utf-8"
            )
            _add_user_skill(root)

            evidence = ["M1 .git", "M2 .governance", "F2 skills/user-skill"]
            before_dirs = _dir_snapshot(root)
            before_files = _file_snapshot(root)
            report, code, stdout, stderr = _run_refusal_case(
                root, dry_run=False
            )
            self.assertIsNone(report)
            self.assertEqual(4, code)
            self.assertEqual(_refusal_envelope(evidence), stderr)
            self.assertIn("━━━ P0 — Must remove (2 file(s))", stdout.splitlines())
            self.assertIn("  - skills/software-project-governance/stray/old.txt", stdout.splitlines())
            self.assertEqual(before_dirs, _dir_snapshot(root))
            self.assertEqual(before_files, _file_snapshot(root))
            self.assertTrue(
                (root / "skills" / "user-skill" / "SKILL.md").is_file()
            )
            self.assertTrue(
                (
                    root
                    / "skills"
                    / "software-project-governance"
                    / "stray"
                    / "old.txt"
                ).is_file()
            )

    def test_empty_user_skill_dir_is_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_skill_pack_fixture(root, user_skill="empty")
            report, code, stdout, _stderr = _run_refusal_case(
                root, dry_run=True, json_output=True
            )
            self.assertIsNone(code)
            self.assertEqual(
                ["F2 skills/user-skill"], json.loads(stdout)["project_evidence"]
            )
            self._assert_refused(root)
            self.assertTrue((root / "skills" / "user-skill").is_dir())

    def test_default_target_in_project_dir_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)
            (root / ".git").mkdir()
            (root / ".git" / "HEAD").write_text(
                "ref: refs/heads/main\n", encoding="utf-8"
            )
            (root / ".governance").mkdir()
            (root / ".governance" / "plan-tracker.md").write_text(
                "# tracker\n", encoding="utf-8"
            )
            _add_user_skill(root)

            proc = subprocess.run(
                [sys.executable, "-I", str(_INFRA_DIR / "cleanup.py")],
                cwd=str(root),
                capture_output=True,
            )
            stderr = proc.stderr.decode("utf-8", "replace").replace(
                "\r\n", "\n"
            )
            self.assertEqual(4, proc.returncode)
            self.assertEqual(
                _refusal_envelope(
                    ["M1 .git", "M2 .governance", "F2 skills/user-skill"]
                ),
                stderr,
            )
            self.assertTrue(
                (root / "skills" / "user-skill" / "SKILL.md").is_file()
            )
            self.assertTrue(
                (
                    root
                    / "skills"
                    / "software-project-governance"
                    / "stray"
                    / "old.txt"
                ).is_file()
            )

    def test_project_dir_dry_run_lists_and_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)
            (root / ".git").mkdir()
            (root / ".git" / "HEAD").write_text(
                "ref: refs/heads/main\n", encoding="utf-8"
            )
            (root / ".governance").mkdir()
            (root / ".governance" / "plan-tracker.md").write_text(
                "# tracker\n", encoding="utf-8"
            )
            _add_user_skill(root)

            evidence = ["M1 .git", "M2 .governance", "F2 skills/user-skill"]
            before_dirs = _dir_snapshot(root)
            before_files = _file_snapshot(root)
            report, code, stdout, stderr = _run_refusal_case(
                root, dry_run=True
            )
            self.assertIsNone(code)
            self.assertEqual("", stderr)
            self.assertEqual(
                [
                    "skills/software-project-governance/stray/old.txt",
                    "skills/user-skill/SKILL.md",
                ],
                report["files_to_delete"],
            )
            self.assertEqual(
                [
                    "skills/user-skill",
                    "skills/software-project-governance/stray",
                    "lib/pack/empty-a/empty-b",
                    "lib/pack/empty-a",
                    "lib/pack",
                ],
                report["directories_to_delete"],
            )
            self.assertEqual(_note_line(evidence), stdout.splitlines()[-1])
            self.assertEqual(before_dirs, _dir_snapshot(root))
            self.assertEqual(before_files, _file_snapshot(root))

    def test_project_dir_json_adds_evidence_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)
            (root / ".git").mkdir()
            (root / ".git" / "HEAD").write_text(
                "ref: refs/heads/main\n", encoding="utf-8"
            )
            (root / ".governance").mkdir()
            (root / ".governance" / "plan-tracker.md").write_text(
                "# tracker\n", encoding="utf-8"
            )
            _add_user_skill(root)

            evidence = ["M1 .git", "M2 .governance", "F2 skills/user-skill"]
            keys = _EXCLUSIVE_JSON_KEYS | {"project_evidence"}

            before_files = _file_snapshot(root)
            report, code, stdout, _stderr = _run_refusal_case(
                root, dry_run=True, json_output=True
            )
            self.assertIsNone(code)
            parsed = json.loads(stdout)
            self.assertEqual(report, parsed)
            self.assertEqual(evidence, parsed["project_evidence"])
            self.assertEqual(keys, set(parsed))

            report, code, stdout, _stderr = _run_refusal_case(
                root, dry_run=False, json_output=True
            )
            self.assertIsNone(code)
            parsed = json.loads(stdout)
            self.assertEqual(report, parsed)
            self.assertFalse(parsed["dry_run"])
            self.assertEqual(evidence, parsed["project_evidence"])
            self.assertEqual(keys, set(parsed))
            self.assertEqual(before_files, _file_snapshot(root))

    def test_top_level_undeclared_file_is_not_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)
            (root / "marketplace.json").write_text("{}\n", encoding="utf-8")

            report, code, stdout, _stderr = _run_refusal_case(
                root, dry_run=True
            )
            self.assertIsNone(code)
            self.assertNotIn("project_evidence", report)
            self.assertNotIn("[NOTE]", stdout)

            before = _file_snapshot(root)
            report, code, _stdout, _stderr = _run_refusal_case(
                root, dry_run=False
            )
            self.assertIsNone(code)
            self.assertNotIn("project_evidence", report)
            self.assertTrue((root / "marketplace.json").is_file())
            self.assertFalse(
                (
                    root
                    / "skills"
                    / "software-project-governance"
                    / "stray"
                    / "old.txt"
                ).exists()
            )
            self.assertFalse((root / "lib" / "pack").exists())
            self.assertEqual(
                {"skills/software-project-governance/stray/old.txt"},
                before - _file_snapshot(root),
            )

    def test_marketplace_install_root_is_exclusive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_market_install_fixture(root)

            report, code, _stdout, _stderr = _run_refusal_case(
                root, dry_run=True
            )
            self.assertIsNone(code)
            self.assertNotIn("project_evidence", report)

            before_dirs = _dir_snapshot(root)
            before_files = _file_snapshot(root)
            report, code, _stdout, _stderr = _run_refusal_case(
                root, dry_run=False
            )
            self.assertIsNone(code)
            self.assertNotIn("project_evidence", report)
            self.assertEqual(
                {"skills/software-project-governance/stray/old.txt"},
                before_files - _file_snapshot(root),
            )
            self.assertEqual(
                {"skills/software-project-governance/stray"},
                before_dirs - _dir_snapshot(root),
            )

    def test_exclusive_root_output_is_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)

            report, code, stdout, stderr = _run_refusal_case(
                root, dry_run=True
            )
            self.assertIsNone(code)
            self.assertEqual("", stderr)
            self.assertNotIn("project_evidence", report)
            header = [
                f"Manifest version : {report['manifest_version']}",
                f"Canonical files  : {report['total_canonical_files']}",
                f"Actual files     : {report['total_actual_files']}",
                f"Redundant files  : {report['total_redundant']}",
                "",
            ]
            p0 = [
                f"━━━ P0 — Must remove ({len(report['details']['P0'])} file(s))",
                "    (stub residue / undeclared directory)",
            ]
            p0 += [f"  - {f}" for f in report["details"]["P0"]]
            p0.append("")
            expected_dry = "\n".join(
                header
                + p0
                + [
                    "[DRY-RUN] Would delete 1 file(s). No changes made.",
                    "[DRY-RUN] Would remove 4 empty director(y/ies):",
                    "  - skills/software-project-governance/stray",
                    "  - lib/pack/empty-a/empty-b",
                    "  - lib/pack/empty-a",
                    "  - lib/pack",
                ]
            ) + "\n"
            self.assertEqual(expected_dry, stdout)

            report, code, stdout, _stderr = _run_refusal_case(
                root, dry_run=False
            )
            self.assertIsNone(code)
            self.assertNotIn("project_evidence", report)
            expected_real = "\n".join(
                header
                + p0
                + [
                    "Cleanup complete:",
                    "  Deleted 1 file(s)",
                    "  Removed 4 empty director(y/ies)",
                    "  Plugin installation is now clean.",
                ]
            ) + "\n"
            self.assertEqual(expected_real, stdout)

    def test_no_redundant_fixture_output_is_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            core = root / "skills" / "software-project-governance" / "core"
            core.mkdir(parents=True)
            shutil.copyfile(_REAL_MANIFEST, core / "manifest.json")

            report, code, stdout, _stderr = _run_refusal_case(
                root, dry_run=True
            )
            self.assertIsNone(report)
            self.assertEqual(1, code)
            self.assertEqual(
                "[CLEANUP-ERR-002] No redundant files found. "
                "Plugin installation is clean.\n",
                stdout,
            )

            report, code, stdout, _stderr = _run_refusal_case(
                root, dry_run=True, json_output=True
            )
            self.assertIsNone(report)
            self.assertEqual(1, code)
            parsed = json.loads(stdout)
            self.assertEqual({"status", "message"}, set(parsed))
            self.assertEqual("clean", parsed["status"])

    def test_empty_selection_output_is_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)

            report, code, stdout, _stderr = _run_refusal_case(
                root, dry_run=True, categories=["P2"]
            )
            self.assertIsNone(code)
            self.assertEqual([], report["directories_to_delete"])
            expected = "\n".join(
                [
                    f"Manifest version : {report['manifest_version']}",
                    f"Canonical files  : {report['total_canonical_files']}",
                    f"Actual files     : {report['total_actual_files']}",
                    f"Redundant files  : {report['total_redundant']}",
                    "",
                    "No files to delete in selected categories.",
                ]
            ) + "\n"
            self.assertEqual(expected, stdout)

    def test_exclusive_non_dry_json_key_set_is_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_non_exclusive_fixture(root)
            before = _file_snapshot(root)

            report, code, stdout, _stderr = _run_refusal_case(
                root, dry_run=False, json_output=True
            )
            self.assertIsNone(code)
            self.assertEqual(_EXCLUSIVE_JSON_KEYS, set(report))
            self.assertEqual(report, json.loads(stdout))
            self.assertEqual(before, _file_snapshot(root))


if __name__ == "__main__":
    unittest.main()
