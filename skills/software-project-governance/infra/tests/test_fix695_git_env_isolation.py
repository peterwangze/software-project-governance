"""FIX-695: temporary-repository fixtures must never act on the host repository.

An inherited ``GIT_DIR`` / ``GIT_WORK_TREE`` / ``GIT_INDEX_FILE`` redirects Git
discovery ahead of ``-C <fixture>``.  The shared helper removes every
``GIT_*`` variable before a fixture invokes Git, and this module proves both
the helper contract and the end-to-end fixture behavior under a hostile
environment pointing at a sentinel repository.
"""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
for _path in (str(_HERE), str(_INFRA_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from git_env import (  # noqa: E402
    GIT_REDIRECT_VARS,
    clean_git_env,
    purge_inherited_git_env,
)


def _hostile_env(host: Path) -> dict:
    """Every redirecting Git variable pointed at the sentinel repository."""
    git_dir = host / ".git"
    return {
        "GIT_DIR": str(git_dir),
        "GIT_WORK_TREE": str(host),
        "GIT_INDEX_FILE": str(git_dir / "index"),
        "GIT_PREFIX": "",
        "GIT_COMMON_DIR": str(git_dir),
        "GIT_OBJECT_DIRECTORY": str(git_dir / "objects"),
        "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(git_dir / "objects"),
        "GIT_NAMESPACE": "fix695",
        "GIT_CEILING_DIRECTORIES": str(host),
        "GIT_DISCOVERY_ACROSS_FILESYSTEM": "0",
    }


def _git(root: Path, *args) -> str:
    return subprocess.check_output(
        ["git", "--no-optional-locks", "-C", str(root), *args],
        env=clean_git_env(), text=True, encoding="utf-8",
        stderr=subprocess.DEVNULL).strip()


def _snapshot_repository(root: Path) -> dict:
    """Branch, staging area and local configuration fingerprint."""
    return {
        "branch": _git(root, "rev-parse", "--abbrev-ref", "HEAD"),
        "head": _git(root, "rev-parse", "HEAD"),
        "staged": _git(root, "ls-files", "--stage"),
        "index_sha256": hashlib.sha256((root / ".git" / "index").read_bytes()).hexdigest(),
        "config_sha256": hashlib.sha256((root / ".git" / "config").read_bytes()).hexdigest(),
        "config": _git(root, "config", "--local", "--list"),
    }


def _make_sentinel_repository(root: Path) -> None:
    env = clean_git_env()
    for argv in (
        ["init", "-q"],
        ["config", "user.name", "Host Sentinel"],
        ["config", "user.email", "sentinel@example.invalid"],
        ["config", "fix695.sentinel", "keep"],
    ):
        subprocess.run(["git", "-C", str(root), *argv], env=env,
                       check=True, capture_output=True)
    (root / "tracked.txt").write_text("baseline\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "tracked.txt"], env=env,
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "commit", "-qm", "sentinel baseline"],
                   env=env, check=True, capture_output=True)
    (root / "tracked.txt").write_text("staged change\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "tracked.txt"], env=env,
                   check=True, capture_output=True)
    (root / "untracked.txt").write_text("untracked\n", encoding="utf-8")


class GitEnvHelperTests(unittest.TestCase):
    def test_clean_git_env_removes_all_git_variables_and_keeps_unrelated(self):
        base = {"PATH": "bin", "KEEP_ME": "1"}
        for name in (*GIT_REDIRECT_VARS, "GIT_CONFIG_GLOBAL", "GIT_CONFIG_COUNT",
                     "GIT_EXEC_PATH", "GIT_NO_LAZY_FETCH"):
            base[name] = "hostile"
        env = clean_git_env(base)
        self.assertEqual(env, {"PATH": "bin", "KEEP_ME": "1"})

    def test_clean_git_env_reapplies_only_explicit_scenario_overrides(self):
        base = {"PATH": "bin", "GIT_DIR": "host/.git", "GIT_WORK_TREE": "host"}
        env = clean_git_env(base, {"GIT_INDEX_FILE": "fixture-index",
                                   "GIT_CONFIG_COUNT": "0"})
        self.assertEqual(env["PATH"], "bin")
        self.assertEqual(env["GIT_INDEX_FILE"], "fixture-index")
        self.assertEqual(env["GIT_CONFIG_COUNT"], "0")
        self.assertNotIn("GIT_DIR", env)
        self.assertNotIn("GIT_WORK_TREE", env)

    def test_clean_git_env_default_strips_hostile_process_environment(self):
        with patch.dict(os.environ, _hostile_env(Path("host"))):
            env = clean_git_env()
        for name in GIT_REDIRECT_VARS:
            self.assertNotIn(name, env)

    def test_purge_inherited_git_env_removes_git_keys_only(self):
        environ = {"PATH": "bin", "GIT_DIR": "x", "GIT_INDEX_FILE": "y", "LANG": "C"}
        removed = purge_inherited_git_env(environ)
        self.assertEqual(environ, {"PATH": "bin", "LANG": "C"})
        self.assertEqual(sorted(key for key, _ in removed),
                         ["GIT_DIR", "GIT_INDEX_FILE"])


@unittest.skipUnless(shutil.which("git"), "Git is required for fixture isolation")
class HostRepositoryIsolationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.host = self.base / "host-sentinel"
        self.host.mkdir()
        _make_sentinel_repository(self.host)
        self.hostile = _hostile_env(self.host)
        self.before = _snapshot_repository(self.host)

    def assertHostUnchanged(self):
        self.assertEqual(_snapshot_repository(self.host), self.before)

    def test_cli_diagnostics_git_repo_helper_ignores_hostile_environment(self):
        import test_cli_diagnostics

        fixture = self.base / "cli-diagnostics-fixture"
        fixture.mkdir()
        with patch.dict(os.environ, self.hostile):
            test_cli_diagnostics._git_repo(fixture)
        self.assertEqual(_git(fixture, "log", "-1", "--format=%s"), "init")
        self.assertHostUnchanged()

    def test_cli_diagnostics_run_script_child_environment_has_no_git_redirect(self):
        import test_cli_diagnostics

        probe = self.base / "probe.py"
        probe.write_text(
            "import json, os\n"
            "print(json.dumps({k: os.environ.get(k) for k in "
            "('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE')}))\n",
            encoding="utf-8")
        with patch.dict(os.environ, self.hostile):
            proc = test_cli_diagnostics._run_script(
                probe, [], self.base, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(),
                         '{"GIT_DIR": null, "GIT_WORK_TREE": null, "GIT_INDEX_FILE": null}')
        self.assertHostUnchanged()

    def test_verify_workflow_git_fixture_helpers_ignore_hostile_environment(self):
        from test_verify_workflow import VersionConsistencyBootstrapMarkerTests

        fixture = self.base / "verify-workflow-fixture"
        fixture.mkdir()
        with patch.dict(os.environ, self.hostile):
            VersionConsistencyBootstrapMarkerTests._git(
                "-C", str(fixture), "init", "-q")
            self.assertHostUnchanged()
            VersionConsistencyBootstrapMarkerTests._git(
                "-C", str(fixture), "config", "user.name", "Fixture")
            self.assertHostUnchanged()
        self.assertTrue((fixture / ".git").is_dir())
        self.assertEqual(_git(fixture, "config", "user.name"), "Fixture")

    def test_pre_commit_fixture_commit_ignores_hostile_environment(self):
        from test_pre_commit_review_evidence import create_fixture_commit

        fixture = self.base / "fixture-commit"
        fixture.mkdir()
        env = clean_git_env()
        subprocess.run(["git", "-C", str(fixture), "init", "-q"], env=env,
                       check=True, capture_output=True)
        subprocess.run(["git", "-C", str(fixture), "config", "user.name", "Fixture"],
                       env=env, check=True, capture_output=True)
        subprocess.run(["git", "-C", str(fixture), "config", "user.email",
                        "fixture@example.invalid"], env=env, check=True, capture_output=True)
        with patch.dict(os.environ, self.hostile):
            create_fixture_commit(fixture)
        self.assertHostUnchanged()
        self.assertEqual(_git(fixture, "log", "-1", "--format=%s"), "fixture baseline")

    def test_hooks_fixture_environment_strips_hostile_git_variables(self):
        from test_hooks import _fix658_env

        env = _fix658_env(self.base)
        for name in GIT_REDIRECT_VARS:
            self.assertNotIn(name, env)
        self.assertEqual(env["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertEqual(Path(env["GIT_CONFIG_GLOBAL"]),
                         self.base / "empty-gitconfig")

    def test_selected_temp_repo_tests_leave_host_untouched_under_hostile_env(self):
        tests = [
            "test_cli_diagnostics.ExistingExitBehaviourTest."
            "test_loop_gate_review_from_another_iteration_is_an_envelope",
            "test_verify_workflow.VersionConsistencyBootstrapMarkerTests."
            "test_stale_marker_in_tracked_entry_file_fails",
            "test_verify_workflow.CommitMessageSourceHardeningTests."
            "test_git_commit_m_requires_review_evidence_for_product_code",
        ]
        if shutil.which("python"):
            tests.append(
                "test_hooks.PostCommitQuickCheckTests."
                "test_installed_hook_quick_legacy_and_unavailable")
        env = clean_git_env(extra=self.hostile)
        proc = subprocess.run(
            [sys.executable, "-m", "unittest", *tests],
            cwd=str(_HERE), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=240)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertHostUnchanged()


if __name__ == "__main__":
    unittest.main()
