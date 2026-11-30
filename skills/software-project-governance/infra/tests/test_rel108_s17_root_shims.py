"""FIX-568 (REL-108 S17a) + FIX-603 (S17): entry wording and package-root shims.

S17a covered ``<plugin_home>`` resolution only. S17 (FIX-603) adds four
forwarding shims at the repository-root ``infra/`` and registers them in
``core/manifest.json`` ``root_entries.files`` only: ``root_entries.directories``,
``cleanup_scope`` and both ``PLUGIN_SCOPE_DIRS`` lists stay untouched, so the
package-root ``infra/`` directory remains outside the cleanup scan boundary.

Coverage:

  1. the router (``commands/governance.md``) no longer derives ``<plugin_home>``
     from a "资源根" and carries the AGENTS.md-aligned sentence;
  2. the bootstrap page takes the ``SKILL.md`` directory and keeps the
     package-root route from its existing "仅有包位置时" paragraph;
  3. none of the three entry files (router, bootstrap page, skill entry)
     mentions "资源根" / "resourceBase";
  4. the three e2e mirrors stay byte-identical to the originals; this case
     asserts the mirror exists before reading it;
  5. the skill entry (``skills/software-project-governance/SKILL.md``) takes
     the ``SKILL.md`` parent directory and keeps the "仅给插件包根时" route;
  6. the four shims forward ``--help`` from an unrelated cwd: exit 0 and no
     ``Traceback`` / ``ModuleNotFoundError`` on stderr;
  7. on a copy with the real entry removed, a shim exits 2 and names the
     absolute path it could not find;
  8. the cleanup shim's ``--dry-run`` run on a temporary copy matches the real
     entry's output;
  9. ``compute_redundant`` reports 0 on a shim-carrying copy, and an extra
     unregistered ``infra/stray.txt`` changes neither the count nor the
     redundant list (that directory is outside the scan boundary).

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_rel108_s17_root_shims.py -q
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
_REPO_ROOT = _INFRA_DIR.parent.parent.parent

_COMMAND_FILES = (
    Path("commands") / "governance.md",
    Path("commands") / "governance" / "bootstrap.md",
    Path("skills") / "software-project-governance" / "SKILL.md",
)
_E2E_MIRROR_ROOT = Path("project") / "e2e-test-project"

# FIX-603 (S17): package-root forwarding shims live one level above the skill
# directory, under the repository root.
_SHIM_DIR = _REPO_ROOT / "infra"
_SHIM_NAMES = (
    "verify_workflow.py",
    "resolve_entry.py",
    "cleanup.py",
    "archive.py",
)

if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import cleanup as _cleanup  # noqa: E402


def _run_entry(entry: Path, args, cwd: Path) -> subprocess.CompletedProcess:
    """Run *entry* through ``python -I`` from *cwd*; keep stdout/stderr as bytes."""
    return subprocess.run(
        [sys.executable, "-I", str(entry), *map(str, args)],
        cwd=str(cwd),
        capture_output=True,
    )


def _ignore_caches(_directory, names):
    return {
        name
        for name in names
        if name in ("__pycache__", ".pytest_cache", ".mypy_cache")
        or name.endswith(".pyc")
    }


class TestEntryWording(unittest.TestCase):
    def test_command_files_drop_resource_root_wording(self):
        for relative in _COMMAND_FILES:
            with self.subTest(command_file=str(relative)):
                text = (_REPO_ROOT / relative).read_text(encoding="utf-8")
                self.assertNotIn("资源根", text)
                self.assertNotIn("resourceBase", text)

    def test_router_carries_the_agents_projection_sentence(self):
        text = (_REPO_ROOT / _COMMAND_FILES[0]).read_text(encoding="utf-8")
        self.assertIn("`<plugin_home>` 是该 `SKILL.md` 所在绝对目录", text)
        self.assertIn(
            "仅给插件包根时取其 `skills/software-project-governance` 子目录",
            text,
        )
        self.assertNotIn("只拿到插件包根时", text)

    def test_bootstrap_takes_the_skill_directory_and_keeps_the_package_root_route(self):
        text = (_REPO_ROOT / _COMMAND_FILES[1]).read_text(encoding="utf-8")
        self.assertIn("`SKILL.md` 所在目录为 `<plugin_home>`", text)
        self.assertIn("仅有包位置时", text)
        self.assertIn(
            "`<plugin_home> = <plugin_root>/skills/software-project-governance`",
            text,
        )

    def test_skill_entry_takes_the_parent_directory_only(self):
        text = (_REPO_ROOT / _COMMAND_FILES[2]).read_text(encoding="utf-8")
        self.assertIn(
            "`<plugin_home>` 取本次宿主技能清单中本技能 `SKILL.md` 的父目录。"
            "仅给插件包根时取其 `skills/software-project-governance` 子目录。",
            text,
        )

    def test_e2e_mirrors_are_byte_identical(self):
        for relative in _COMMAND_FILES:
            with self.subTest(command_file=str(relative)):
                mirror = _REPO_ROOT / _E2E_MIRROR_ROOT / relative
                self.assertTrue(
                    mirror.is_file(),
                    f"missing e2e mirror for {relative}: {mirror}",
                )
                self.assertEqual(
                    (_REPO_ROOT / relative).read_bytes(),
                    mirror.read_bytes(),
                )


class TestPackageRootShims(unittest.TestCase):
    """FIX-603 (S17): the four package-root forwarding shims."""

    def test_shims_forward_help_from_unrelated_cwd(self):
        self.assertTrue(
            _SHIM_DIR.is_dir(), f"missing package-root shim directory: {_SHIM_DIR}"
        )
        with tempfile.TemporaryDirectory() as tmp:
            for name in _SHIM_NAMES:
                with self.subTest(shim=name):
                    shim = _SHIM_DIR / name
                    self.assertTrue(shim.is_file(), f"missing shim: {shim}")
                    proc = _run_entry(shim, ["--help"], Path(tmp))
                    stderr = proc.stderr.decode("utf-8", "replace")
                    self.assertEqual(
                        0,
                        proc.returncode,
                        f"{name} --help exited {proc.returncode}: {stderr}",
                    )
                    self.assertNotIn("Traceback", stderr)
                    self.assertNotIn("ModuleNotFoundError", stderr)
                    direct = _run_entry(_INFRA_DIR / name, ["--help"], Path(tmp))
                    self.assertEqual(0, direct.returncode, direct.stderr)
                    self.assertEqual(direct.stdout, proc.stdout)
                    self.assertEqual(direct.stderr, proc.stderr)

    def test_shim_exits_two_when_real_entry_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp) / "package"
            shim_dir = package / "infra"
            shim_dir.mkdir(parents=True)
            (package / "skills" / "software-project-governance" / "infra").mkdir(
                parents=True
            )
            for name in _SHIM_NAMES:
                with self.subTest(shim=name):
                    shutil.copyfile(_SHIM_DIR / name, shim_dir / name)
                    proc = _run_entry(shim_dir / name, ["--help"], Path(tmp))
                    stderr = proc.stderr.decode("utf-8", "replace")
                    missing = (
                        package
                        / "skills"
                        / "software-project-governance"
                        / "infra"
                        / name
                    )
                    self.assertEqual(2, proc.returncode, stderr)
                    self.assertIn("forwarding target not found", stderr)
                    self.assertIn(str(missing.resolve()), stderr)
                    self.assertNotIn("Traceback", stderr)

    def test_cleanup_shim_dry_run_matches_real_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "package"
            core = root / "skills" / "software-project-governance" / "core"
            core.mkdir(parents=True)
            shutil.copyfile(
                _INFRA_DIR.parent / "core" / "manifest.json", core / "manifest.json"
            )
            stray = root / "skills" / "software-project-governance" / "stray"
            stray.mkdir()
            (stray / "old.txt").write_text("legacy residue\n", encoding="utf-8")

            args = [
                "--target",
                root,
                "--manifest",
                core / "manifest.json",
                "--dry-run",
            ]
            shim = _run_entry(_SHIM_DIR / "cleanup.py", args, Path(tmp))
            direct = _run_entry(_INFRA_DIR / "cleanup.py", args, Path(tmp))
            self.assertEqual(
                0, shim.returncode, shim.stderr.decode("utf-8", "replace")
            )
            self.assertEqual(
                0, direct.returncode, direct.stderr.decode("utf-8", "replace")
            )
            self.assertEqual(direct.stdout, shim.stdout)
            self.assertEqual(direct.stderr, shim.stderr)

    def test_cleanup_shim_preserves_nothing_to_clean_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "package"
            core = root / "skills" / "software-project-governance" / "core"
            manifest = core / "manifest.json"
            manifest.parent.mkdir(parents=True)
            shutil.copyfile(_INFRA_DIR.parent / "core" / "manifest.json", manifest)
            args = ["--target", root, "--manifest", manifest, "--dry-run"]
            direct = _run_entry(_INFRA_DIR / "cleanup.py", args, Path(tmp))
            shim = _run_entry(_SHIM_DIR / "cleanup.py", args, Path(tmp))
            self.assertEqual(direct.returncode, 1, direct.stderr)
            self.assertIn(b"CLEANUP-ERR-002", direct.stdout)
            self.assertEqual(shim.returncode, 1, shim.stderr)
            self.assertEqual(direct.stdout, shim.stdout)
            self.assertEqual(direct.stderr, shim.stderr)

    def test_compute_redundant_ignores_package_root_infra(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "package"
            root.mkdir()
            shutil.copytree(
                _REPO_ROOT / "skills",
                root / "skills",
                ignore=_ignore_caches,
            )
            (root / "infra").mkdir()
            for name in _SHIM_NAMES:
                shutil.copyfile(_SHIM_DIR / name, root / "infra" / name)
            manifest = (
                root
                / "skills"
                / "software-project-governance"
                / "core"
                / "manifest.json"
            )

            baseline = _cleanup.compute_redundant(manifest, root)
            self.assertEqual(
                0, baseline["redundant_count"], baseline["redundant_files"]
            )

            (root / "infra" / "stray.txt").write_text(
                "unregistered\n", encoding="utf-8"
            )
            with_stray = _cleanup.compute_redundant(manifest, root)
            self.assertEqual(
                0, with_stray["redundant_count"], with_stray["redundant_files"]
            )
            self.assertNotIn("infra/stray.txt", with_stray["redundant_files"])


if __name__ == "__main__":
    unittest.main()
