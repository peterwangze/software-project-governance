# -*- coding: utf-8 -*-
"""D12 CI capability probes: probe CLI/assertions, pinned SQLite build script,
and the CI workflow environment matrix contracts.

Covers the first-PR acceptance points from
docs/architecture/governance-records-evolution-design.md §10.1 D12:
  * t1_probe.py emits the T1 capability JSON, supports --output and
    --expect-sqlite-version / --min-sqlite-version / --expect-fts5 assertions;
    a silent preload fallback to system SQLite fails both version and FTS5
    assertions instead of passing;
  * build_sqlite.sh pins SQLite 3.51.3 (>= 3.51.3 fix line) by URL and
    SHA-256, verifies the checksum before compiling, and builds a no-FTS5 and
    an FTS5-enabled shared library;
  * ci.yml pins runner image tags, adds Python 3.9/3.10 to the verify matrix,
    runs and archives t1_probe.py in the Ubuntu and Windows jobs, builds and
    preload-asserts the two self-built SQLite libraries on Ubuntu, and defines
    the Windows discovery rule (test_windows_*.py) without naming nonexistent
    tests;
  * regular Ubuntu/Windows jobs do not preload self-built SQLite or configure
    the WAL path.

Run:
    python -m unittest discover -s skills/software-project-governance/infra/tests -p "test_ci_probes.py" -v
"""

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
_REPO_ROOT = _INFRA_DIR.parents[2]
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import ci_probes  # noqa: E402
from ci_probes import t1_probe as probe_mod  # noqa: E402

PROBE_PATH = _INFRA_DIR / "ci_probes" / "t1_probe.py"
INIT_PATH = _INFRA_DIR / "ci_probes" / "__init__.py"
BUILD_SCRIPT = _INFRA_DIR / "ci_probes" / "build_sqlite.sh"
CI_YML = _REPO_ROOT / ".github" / "workflows" / "ci.yml"

EXPECTED_PROBE_KEYS = (
    "python", "python_version", "sqlite_version", "python_sqlite3_module",
    "compile_options", "fts4_enabled", "fts5_create_table", "journal_mode_wal",
    "busy_timeout_readback", "journal_mode_after_reopen",
)


def _run_probe_cli(args, cwd):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, str(PROBE_PATH)] + list(args),
        cwd=str(cwd), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        check=False,
    )


def _job_section(text, job_name):
    lines = text.splitlines()
    start = None
    for idx, line in enumerate(lines):
        if line.strip() == "jobs:" and not line.startswith(" "):
            start = idx + 1
            break
    if start is None:
        return None
    current = None
    collected = []
    for line in lines[start:]:
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if match:
            if current == job_name:
                return "\n".join(collected)
            current = match.group(1)
            collected = [line]
        elif current is not None:
            collected.append(line)
    if current == job_name:
        return "\n".join(collected)
    return None


def _steps(section):
    steps = []
    current = None
    for line in section.splitlines():
        if re.match(r"^ {6}- ", line):
            if current is not None:
                steps.append("\n".join(current))
            current = [line]
        elif current is not None:
            current.append(line)
    if current is not None:
        steps.append("\n".join(current))
    return steps


def _steps_containing(section, needle):
    return [step for step in _steps(section) if needle in step]


def _shell_var(script_text, name):
    match = re.search(r'(?m)^%s="([^"]*)"\s*$' % re.escape(name), script_text)
    if not match:
        raise AssertionError("shell variable %s not found" % name)
    return match.group(1)


class T1ProbeContractTests(unittest.TestCase):
    def test_probe_output_contract(self):
        result = probe_mod.probe()
        for key in EXPECTED_PROBE_KEYS:
            self.assertIn(key, result, "missing probe output key: %s" % key)
        self.assertIsInstance(result["compile_options"], list)
        self.assertIsInstance(result["fts5_create_table"], bool)
        self.assertEqual(result["busy_timeout_readback"], 5000)
        self.assertEqual(result["journal_mode_after_reopen"], result["journal_mode_wal"])

    def test_cli_prints_json_and_writes_output_from_another_cwd(self):
        with tempfile.TemporaryDirectory() as td:
            out_path = Path(td) / "nested" / "t1-probe.json"
            proc = _run_probe_cli(["--output", str(out_path)], cwd=td)
            stderr = proc.stderr.decode("utf-8", "replace")
            self.assertEqual(proc.returncode, 0, stderr)
            stdout_text = proc.stdout.decode("utf-8", "replace").strip()
            data = json.loads(stdout_text)
            self.assertTrue(out_path.is_file())
            file_data = json.loads(out_path.read_text(encoding="utf-8").strip())
            self.assertEqual(file_data, data)
            for key in EXPECTED_PROBE_KEYS:
                self.assertIn(key, file_data)

    def test_cli_passes_on_matching_expectations_and_fails_otherwise(self):
        result = probe_mod.probe()
        actual_version = result["sqlite_version"]
        fts_state = "on" if result.get("fts5_create_table") else "off"
        opposite = "off" if fts_state == "on" else "on"
        with tempfile.TemporaryDirectory() as td:
            ok_out = Path(td) / "ok.json"
            proc_ok = _run_probe_cli([
                "--expect-sqlite-version", actual_version,
                "--expect-fts5", fts_state,
                "--output", str(ok_out),
            ], cwd=td)
            self.assertEqual(
                proc_ok.returncode, 0,
                proc_ok.stderr.decode("utf-8", "replace"))
            self.assertTrue(ok_out.is_file())

            bad_out = Path(td) / "bad.json"
            proc_bad = _run_probe_cli([
                "--expect-sqlite-version", "0.0.0",
                "--expect-fts5", opposite,
                "--output", str(bad_out),
            ], cwd=td)
            self.assertNotEqual(proc_bad.returncode, 0)
            stderr = proc_bad.stderr.decode("utf-8", "replace")
            self.assertIn("T1 probe assertion failed", stderr)
            # Probe JSON is still recorded for failed assertion runs (CI evidence).
            self.assertTrue(bad_out.is_file())
            recorded = json.loads(bad_out.read_text(encoding="utf-8").strip())
            self.assertEqual(recorded["sqlite_version"], actual_version)

    def test_expectation_evaluator_matches_selfbuilt_contracts(self):
        nofts = {
            "sqlite_version": "3.51.3",
            "compile_options": ["THREADSAFE=1"],
            "fts5_create_table": False,
        }
        fts = {
            "sqlite_version": "3.51.3",
            "compile_options": ["ENABLE_FTS5", "THREADSAFE=1"],
            "fts5_create_table": True,
        }
        system_ubuntu = {
            "sqlite_version": "3.45.1",
            "compile_options": ["ENABLE_FTS3", "ENABLE_FTS5", "THREADSAFE=1"],
            "fts5_create_table": True,
        }
        self.assertEqual(probe_mod.evaluate_probe_expectations(
            nofts, expect_sqlite_version="3.51.3", expect_fts5="off"), [])
        self.assertEqual(probe_mod.evaluate_probe_expectations(
            fts, expect_sqlite_version="3.51.3", expect_fts5="on"), [])

        # Silent LD_PRELOAD failure: falls back to system SQLite 3.45.1 with FTS5.
        fallback_nofts = probe_mod.evaluate_probe_expectations(
            system_ubuntu, expect_sqlite_version="3.51.3", expect_fts5="off")
        self.assertTrue(any("sqlite_version" in f for f in fallback_nofts))
        self.assertTrue(any("ENABLE_FTS5" in f for f in fallback_nofts))
        self.assertTrue(any("fts5_create_table" in f for f in fallback_nofts))
        fallback_fts = probe_mod.evaluate_probe_expectations(
            system_ubuntu, expect_sqlite_version="3.51.3", expect_fts5="on")
        self.assertTrue(any("sqlite_version" in f for f in fallback_fts))

        # Wrong FTS5 switch with the pinned version still fails.
        wrong_switch = probe_mod.evaluate_probe_expectations(
            nofts, expect_sqlite_version="3.51.3", expect_fts5="on")
        self.assertTrue(any("ENABLE_FTS5" in f for f in wrong_switch))
        self.assertTrue(any("fts5_create_table" in f for f in wrong_switch))

    def test_min_sqlite_version_assertion(self):
        cases = [
            ("3.51.2", False),
            ("3.51.3", True),
            ("3.52.0", True),
            ("3.100.0", True),
            ("not-a-version", False),
        ]
        for version, ok in cases:
            failures = probe_mod.evaluate_probe_expectations(
                {"sqlite_version": version}, min_sqlite_version="3.51.3")
            self.assertEqual(not failures, ok, "version=%r failures=%r" % (version, failures))

    def test_cli_min_sqlite_version_end_to_end(self):
        result = probe_mod.probe()
        actual_version = result["sqlite_version"]
        with tempfile.TemporaryDirectory() as td:
            proc_ok = _run_probe_cli(
                ["--min-sqlite-version", actual_version], cwd=td)
            self.assertEqual(
                proc_ok.returncode, 0,
                proc_ok.stderr.decode("utf-8", "replace"))

            bad_out = Path(td) / "min-fail.json"
            proc_bad = _run_probe_cli(
                ["--min-sqlite-version", "999.0.0", "--output", str(bad_out)],
                cwd=td)
            self.assertEqual(proc_bad.returncode, 1)
            stderr = proc_bad.stderr.decode("utf-8", "replace")
            self.assertIn("T1 probe assertion failed", stderr)
            self.assertIn("expected >= '999.0.0'", stderr)
            self.assertTrue(bad_out.is_file())

    def test_new_python_files_parse_with_python39_grammar(self):
        for path in (PROBE_PATH, INIT_PATH, Path(__file__).resolve()):
            source = path.read_text(encoding="utf-8")
            ast.parse(source, filename=str(path), feature_version=(3, 9))

    def test_t1_probe_imports_stdlib_only(self):
        tree = ast.parse(PROBE_PATH.read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported.add(node.module.split(".")[0])
        allowed = {
            "__future__", "argparse", "json", "os", "re",
            "shutil", "sqlite3", "sys", "tempfile",
        }
        self.assertTrue(imported.issubset(allowed), imported - allowed)


class BuildSqliteScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script = BUILD_SCRIPT.read_text(encoding="utf-8")

    def test_pins_match_ci_probes_constants_and_are_at_or_above_fix_line(self):
        version = _shell_var(self.script, "SQLITE_VERSION")
        sha = _shell_var(self.script, "SQLITE_AMALGAMATION_SHA256")
        url = _shell_var(self.script, "SQLITE_AMALGAMATION_URL")
        amalgamation_id = _shell_var(self.script, "SQLITE_AMALGAMATION_ID")
        self.assertEqual(version, ci_probes.PINNED_SQLITE_VERSION)
        self.assertEqual(sha, ci_probes.PINNED_SQLITE_AMALGAMATION_SHA256)
        self.assertEqual(url, ci_probes.PINNED_SQLITE_AMALGAMATION_URL)
        self.assertEqual(amalgamation_id, ci_probes.PINNED_SQLITE_AMALGAMATION_ID)
        self.assertRegex(sha, r"^[0-9a-f]{64}$")
        self.assertIn(amalgamation_id, url)
        self.assertTrue(url.endswith(".zip"))
        pinned = tuple(int(part) for part in version.split(".")[:3])
        minimum = tuple(int(part) for part in ci_probes.MIN_SQLITE_VERSION.split(".")[:3])
        self.assertGreaterEqual(pinned, minimum)
        self.assertGreaterEqual(pinned, (3, 51, 3))

    def test_verifies_sha256_before_compiling(self):
        self.assertIn("set -euo pipefail", self.script)
        self.assertIn("sha256sum -c -", self.script)
        sha_check = self.script.index("sha256sum -c -")
        compile_lines = [line for line in self.script.splitlines()
                         if line.strip().startswith('"$CC"')]
        self.assertEqual(len(compile_lines), 2)
        self.assertLess(sha_check, self.script.index(compile_lines[0]))
        self.assertIn("-shared", self.script)
        self.assertIn("-fPIC", self.script)

    def test_builds_disabled_and_enabled_fts5_shared_libraries(self):
        compile_lines = [line for line in self.script.splitlines()
                         if line.strip().startswith('"$CC"')]
        nofts = [line for line in compile_lines if "/nofts5/libsqlite3.so" in line]
        fts = [line for line in compile_lines if "/fts5/libsqlite3.so" in line]
        self.assertEqual(len(nofts), 1)
        self.assertEqual(len(fts), 1)
        self.assertNotIn("SQLITE_ENABLE_FTS5", nofts[0])
        self.assertIn("-DSQLITE_ENABLE_FTS5", fts[0])
        self.assertEqual(
            sum("-DSQLITE_ENABLE_FTS5" in line for line in compile_lines), 1)

    def test_build_script_bash_syntax(self):
        raw = BUILD_SCRIPT.read_bytes()
        self.assertNotIn(
            b"\r\n", raw,
            "build_sqlite.sh must be LF in the working tree "
            "(.gitattributes locks ci_probes/*.sh to eol=lf)")
        bash = shutil.which("bash")
        if bash is None and os.name == "nt":
            for candidate in (
                Path(os.environ.get("ProgramFiles", "C:/Program Files"))
                / "Git" / "bin" / "bash.exe",
                Path(os.environ.get("ProgramFiles", "C:/Program Files"))
                / "Git" / "usr" / "bin" / "bash.exe",
            ):
                if candidate.is_file():
                    bash = str(candidate)
                    break
        self.assertIsNotNone(
            bash,
            "bash is required to syntax-check build_sqlite.sh; "
            "install Git Bash or run on Ubuntu CI")
        # Feed an LF-normalized copy through stdin so the check does not depend
        # on Windows path translation in MSYS/Git Bash.
        script_text = raw.decode("utf-8").replace("\r\n", "\n")
        proc = subprocess.run(
            [bash, "-n"], input=script_text.encode("utf-8"),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        self.assertEqual(
            proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))


class WorkflowEnvironmentMatrixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = CI_YML.read_text(encoding="utf-8")
        cls.verify = _job_section(cls.text, "verify")
        cls.windows = _job_section(cls.text, "windows-tests")
        cls.selfbuilt = _job_section(cls.text, "sqlite-selfbuilt-probe")

    def test_runner_images_are_pinned_to_explicit_version_tags(self):
        runners = re.findall(r"(?m)^\s*runs-on:\s*(\S+)\s*$", self.text)
        self.assertTrue(runners)
        self.assertEqual(set(runners), {"ubuntu-24.04", "windows-2025"})
        for runner in runners:
            self.assertRegex(runner, r"^(ubuntu-\d{2}\.\d{2}|windows-\d{4})$")
        code_lines = [line for line in self.text.splitlines()
                      if not line.lstrip().startswith("#")]
        self.assertNotIn("-latest", "\n".join(code_lines))

    def test_verify_matrix_includes_python_39_and_310(self):
        self.assertIsNotNone(self.verify)
        self.assertRegex(
            self.verify,
            r"python-version:\s*\[\s*'3\.9'\s*,\s*'3\.10'\s*,\s*'3\.11'\s*\]")
        self.assertIn("python-version: ${{ matrix.python-version }}", self.verify)

    def test_ubuntu_and_windows_jobs_run_probe_and_archive_logs(self):
        verify_probe = _steps_containing(self.verify, "ci_probes/t1_probe.py")
        self.assertEqual(len(verify_probe), 1)
        self.assertNotRegex(verify_probe[0], r"(?m)^\s*if:")
        self.assertIn("--output", verify_probe[0])
        verify_uploads = [
            step for step in _steps_containing(self.verify, "actions/upload-artifact")
            if "t1-probe-ubuntu-py" in step
        ]
        self.assertEqual(len(verify_uploads), 1)
        self.assertIn("t1-probe-ubuntu-py${{ matrix.python-version }}.json",
                      verify_uploads[0])

        windows_probe = _steps_containing(self.windows, "ci_probes/t1_probe.py")
        self.assertEqual(len(windows_probe), 1)
        self.assertIn("--output", windows_probe[0])
        self.assertIn("t1-probe-windows-py3.11.json", windows_probe[0])
        windows_uploads = [
            step for step in _steps_containing(self.windows, "actions/upload-artifact")
            if "t1-probe-windows-py3.11" in step
        ]
        self.assertEqual(len(windows_uploads), 1)

    def test_selfbuilt_ubuntu_job_builds_two_variants_and_asserts_probe(self):
        self.assertIsNotNone(self.selfbuilt)
        self.assertIn("runs-on: ubuntu-24.04", self.selfbuilt)
        self.assertIn("build_sqlite.sh", self.selfbuilt)
        self.assertIn("/nofts5/libsqlite3.so", self.selfbuilt)
        self.assertIn("/fts5/libsqlite3.so", self.selfbuilt)
        self.assertIn("LD_PRELOAD", self.selfbuilt)
        self.assertIn("--expect-fts5 off", self.selfbuilt)
        self.assertIn("--expect-fts5 on", self.selfbuilt)
        versions = re.findall(r"--expect-sqlite-version\s+(\S+)", self.selfbuilt)
        self.assertEqual(len(versions), 2)
        self.assertEqual(set(versions), {ci_probes.PINNED_SQLITE_VERSION})
        self.assertIn("t1-probe-selfbuilt-nofts5.json", self.selfbuilt)
        self.assertIn("t1-probe-selfbuilt-fts5.json", self.selfbuilt)
        uploads = [
            step for step in _steps_containing(self.selfbuilt, "actions/upload-artifact")
            if "t1-probe-selfbuilt-sqlite" in step
        ]
        self.assertEqual(len(uploads), 1)

    def test_windows_job_discovery_rule_and_named_targets_exist(self):
        discovery_steps = _steps_containing(self.windows, "test_windows_*.py")
        self.assertEqual(len(discovery_steps), 1)
        self.assertIn("loadTestsFromNames", discovery_steps[0])
        self.assertIn("unittest.TestSuite()", discovery_steps[0])
        self.assertIn("sys.exit(0 if result.wasSuccessful() else 1)",
                      discovery_steps[0])
        targets = []
        for line in self.windows.splitlines():
            token = line.strip()
            if re.fullmatch(r"test_[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*", token):
                targets.append(token)
        self.assertIn("test_ci_probes", targets)
        self.assertGreaterEqual(len(targets), 7)
        for token in targets:
            parts = token.split(".")
            module_path = _HERE / (parts[0] + ".py")
            self.assertTrue(module_path.is_file(),
                            "workflow names nonexistent test module: %s" % token)
            source = module_path.read_text(encoding="utf-8")
            if len(parts) >= 2:
                self.assertRegex(
                    source,
                    r"(?m)^class\s+%s\b" % re.escape(parts[1]),
                    "workflow names nonexistent test class: %s" % token)
            if len(parts) == 3:
                self.assertRegex(
                    source,
                    r"(?m)^\s+def\s+%s\b" % re.escape(parts[2]),
                    "workflow names nonexistent test method: %s" % token)

    def test_regular_jobs_do_not_preload_selfbuilt_sqlite_or_configure_wal(self):
        for section in (self.verify, self.windows):
            self.assertIsNotNone(section)
            self.assertNotIn("LD_PRELOAD", section)
            self.assertNotIn("build_sqlite.sh", section)
            self.assertNotIn("--expect-fts5", section)
            self.assertNotIn("--expect-sqlite-version", section)
            self.assertNotIn("journal_mode", section)

    def test_workflow_yaml_parses_when_pyyaml_available(self):
        self.assertTrue(CI_YML.is_file())
        # PyYAML is installed in the Ubuntu 3.11 job but not in the Windows job
        # or the 3.9/3.10 entries; those environments rely on the text-based
        # workflow contract tests above, so an absent parser is not a skip.
        try:
            import yaml
        except ImportError:
            return
        data = yaml.safe_load(self.text)
        self.assertIsInstance(data, dict)
        self.assertEqual(
            set(data["jobs"]),
            {"verify", "windows-tests", "sqlite-selfbuilt-probe"})
        matrix = data["jobs"]["verify"]["strategy"]["matrix"]["python-version"]
        self.assertEqual(matrix, ["3.9", "3.10", "3.11"])


if __name__ == "__main__":
    unittest.main()
