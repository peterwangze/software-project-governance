"""Unit tests for ArchGuard architecture-health checks (REQ-101 / FIX-152 / 0.58.0).

Covers the four check_* helpers exposed by verify_workflow plus the G7 advisory
contract (WARN/ERROR must not flip the gate). Integration coverage checks
the shipped entry and a size regression at the same product-relative path.

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_architecture_health.py -q
"""

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import verify_workflow as vw

SCHEMA_JSON = """{
  "version": "1.0",
  "module_size": {"warn_lines": 2000, "error_lines": 5000, "target_lines": 1500,
    "exclusions": [{"path": "**/tests/**", "reason": "test"}, {"path": "**/test_*.py", "reason": "test"}]},
  "function_size": {"warn_lines": 200, "error_lines": 500, "target_lines": 100},
  "module_constants": {"warn_count": 150, "error_count": 300, "detect_duplicates": true},
  "duplicate_code": {"warn_pct": 60, "error_pct": 80,
    "normalize_line_endings": true, "ignore_whitespace": true,
    "source_projection_pairs": "auto-from-manifest"},
  "complexity": {"enabled": false, "warn_cyclomatic": 15, "error_cyclomatic": 30,
    "note": "proxy"},
  "technical_debt": {"root_residue_patterns": ["_fix_*", "_tmp_*", "debug_*", "scratch_*"],
    "release_docs_archive_threshold_versions": 30,
    "hooks_drift_detection": true, "ledger_cross_validate": true},
  "governance_data_size": {"enabled": true,
    "files": [".governance/plan-tracker.md", ".governance/evidence-log.md"],
    "warn_bytes": 200000, "error_bytes": 250000, "note": "FIX-160 test"},
  "gate_integration": {"fatal_on_error": false, "note": "advisory"}
}
"""


def _make_repo(tmp):
    """Create a minimal repo skeleton with the schema + infra dirs ArchGuard expects."""
    tmp = Path(tmp)
    (tmp / "skills/software-project-governance/core").mkdir(parents=True, exist_ok=True)
    (tmp / "skills/software-project-governance/infra").mkdir(parents=True, exist_ok=True)
    (tmp / "skills/software-project-governance/infra/hooks").mkdir(parents=True, exist_ok=True)
    (tmp / ".git/hooks").mkdir(parents=True, exist_ok=True)
    (tmp / "skills/software-project-governance/core/architecture-health.json").write_text(
        SCHEMA_JSON, encoding="utf-8")
    return tmp


class CheckArchitectureHealthTests(unittest.TestCase):

    def test_detects_large_module_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            # 6000-line file exceeds error_lines(5000)
            big = root / "skills/software-project-governance/infra/big.py"
            big.write_text("\n".join(["x = 1"] * 6000) + "\n", encoding="utf-8")
            result = vw.check_architecture_health(root=root)
            module_findings = [f for f in result["findings"] if f["check"] == "module_size"]
            self.assertTrue(any(f["severity"] == "ERROR" for f in module_findings),
                            f"expected ERROR module_size; got {module_findings}")

    def test_detects_long_function_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            body = "\n".join("    pass" for _ in range(600))
            (root / "skills/software-project-governance/infra/longfn.py").write_text(
                f"def huge():\n{body}\n", encoding="utf-8")
            result = vw.check_architecture_health(root=root)
            fn_findings = [f for f in result["findings"] if f["check"] == "function_size"
                           and f["name"] == "huge"]
            self.assertTrue(fn_findings, "expected a function_size finding for huge()")
            self.assertEqual(fn_findings[0]["severity"], "ERROR")

    def test_detects_duplicate_constant(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            (root / "skills/software-project-governance/infra/dup.py").write_text(
                "PRODUCT_CODE_PATTERNS = [1]\nPRODUCT_CODE_PATTERNS = [2]\n",
                encoding="utf-8")
            result = vw.check_architecture_health(root=root)
            dups = [f for f in result["findings"] if f["check"] == "duplicate_constant"
                    and f["name"] == "PRODUCT_CODE_PATTERNS"]
            self.assertEqual(len(dups), 1)
            self.assertEqual(dups[0]["severity"], "ERROR")
            self.assertEqual(len(dups[0]["lines"]), 2)

    def test_invalid_schema_returns_error_no_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            # Corrupt the schema
            (root / "skills/software-project-governance/core/architecture-health.json").write_text(
                "{ not valid json", encoding="utf-8")
            result = vw.check_architecture_health(root=root)
            self.assertIn("error", result)
            self.assertEqual(result["findings"], [])

    def test_test_files_are_excluded_from_module_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            test_dir = root / "skills/software-project-governance/infra/tests"
            test_dir.mkdir(parents=True, exist_ok=True)
            (test_dir / "test_huge.py").write_text("\n".join(["y = 2"] * 6000) + "\n",
                                                    encoding="utf-8")
            result = vw.check_architecture_health(root=root)
            module_findings = [f for f in result["findings"] if f["check"] == "module_size"]
            self.assertFalse(module_findings, "test files must be excluded from module_size")


def _write_fixture_module(root):
    """Plant a fixture-mirror module that trips function_size + module_constants
    + duplicate_constant at once (FIX-350 exemption-gate test fixture)."""
    fixture_dir = (root /
                   "project/e2e-test-project/skills/software-project-governance/infra")
    fixture_dir.mkdir(parents=True, exist_ok=True)
    body = "\n".join("    pass" for _ in range(600))  # > error_lines(500)
    constants = "\n".join(f"K{i:03d} = {i}" for i in range(200))  # > warn_count(150)
    (fixture_dir / "mirror.py").write_text(
        f"def huge():\n{body}\n\n{constants}\nX_CONST = 1\nX_CONST = 2\n",
        encoding="utf-8")
    return fixture_dir / "mirror.py"


class ExemptionGateTests(unittest.TestCase):
    """FIX-350: the module_size exclusion gate must extend to the
    function_size / module_constants / duplicate_constant faces — without
    weakening the scan when no exemption is configured."""

    def test_no_exclusions_fixture_still_scanned(self):
        """负例（机制不弱化）：schema 无 project/** 豁免时，fixture 镜像文件
        在全部三个 Python 扫描面上仍被扫描。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            _write_fixture_module(root)
            result = vw.check_architecture_health(root=root)
            mirror = [f for f in result["findings"]
                      if "mirror.py" in f.get("path", "")]
            by_check = {f["check"] for f in mirror}
            self.assertIn("function_size", by_check,
                          "no-exclusion schema: fixture must still be scanned "
                          f"(function_size); got checks={by_check}")
            self.assertIn("module_constants", by_check,
                          "no-exclusion schema: fixture must still be scanned "
                          f"(module_constants); got checks={by_check}")
            self.assertIn("duplicate_constant", by_check,
                          "no-exclusion schema: fixture must still be scanned "
                          f"(duplicate_constant); got checks={by_check}")
            self.assertTrue(any(f["severity"] == "ERROR" for f in mirror),
                            "fixture ERROR findings must survive a no-exclusion schema")

    def test_exclusion_gate_covers_function_and_constant_faces(self):
        """正例：module_size.exclusions 命中（project/**）后，function_size /
        module_constants / duplicate_constant 三面同步豁免（module_size 语义不变）。"""
        schema = json.loads(SCHEMA_JSON)
        schema["module_size"]["exclusions"].append(
            {"path": "project/**", "reason": "e2e fixture projection mirror"})
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            _write_fixture_module(root)
            result = vw.check_architecture_health(root=root, schema=schema)
            mirror = [f for f in result["findings"]
                      if "mirror.py" in f.get("path", "")]
            self.assertEqual(mirror, [],
                             "excluded fixture must produce zero findings on "
                             f"every scan face; got {mirror}")


class CheckDuplicateCodeTests(unittest.TestCase):
    """G7-adjacent: CRLF normalization is the #1 regression to lock in."""

    def test_normalizes_crlf_so_identical_content_is_high_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            # source = CRLF, projection = LF, identical content otherwise
            content = "import os\nimport sys\n\ndef main():\n    return 0\n"
            src_dir = root / "skills/software-project-governance/infra"
            proj_base = root / "project/e2e-test-project/skills/software-project-governance/infra"
            proj_base.mkdir(parents=True, exist_ok=True)
            (src_dir / "alpha.py").write_text(content.replace("\n", "\r\n"), encoding="utf-8")
            (proj_base / "alpha.py").write_text(content, encoding="utf-8")
            result = vw.check_duplicate_code(root=root)
            # identical content → duplicate_pct should be very high (not ~0%)
            self.assertGreaterEqual(result["pairs_checked"], 1,
                                    "alpha.py pair must be detected")
            alpha = [f for f in result["findings"] if "alpha" in f.get("path", "")]
            # Either flagged as duplicate (high %) or no finding because below threshold;
            # the key assertion: it must NOT report low duplicate (which would mean CRLF broke it).
            if alpha:
                self.assertGreater(alpha[0]["duplicate_pct"], 80.0,
                                   f"CRLF normalization broken: {alpha[0]}")

    def test_whitespace_only_diff_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            src = "import os\nimport sys\ndef main():\n    return 0\n"
            proj = "  import os  \n\timport sys\t\ndef main():\n\t\treturn 0;\n"
            src_dir = root / "skills/software-project-governance/infra"
            proj_base = root / "project/e2e-test-project/skills/software-project-governance/infra"
            proj_base.mkdir(parents=True, exist_ok=True)
            (src_dir / "beta.py").write_text(src, encoding="utf-8")
            (proj_base / "beta.py").write_text(proj, encoding="utf-8")
            result = vw.check_duplicate_code(root=root)
            self.assertGreaterEqual(result["pairs_checked"], 1,
                                    "beta.py pair must be detected")
            beta = [f for f in result["findings"] if "beta" in f.get("path", "")]
            # whitespace-only differences should be treated as duplicates (high %)
            if beta:
                self.assertGreater(beta[0]["duplicate_pct"], 80.0)

    def _make_alpha_pair(self, root):
        """Identical source/projection alpha.py pair → ~100% duplicate."""
        content = "import os\nimport sys\n\n\ndef main():\n    return 0\n"
        src_dir = root / "skills/software-project-governance/infra"
        proj_base = root / "project/e2e-test-project/skills/software-project-governance/infra"
        proj_base.mkdir(parents=True, exist_ok=True)
        (src_dir / "alpha.py").write_text(content, encoding="utf-8")
        (proj_base / "alpha.py").write_text(content, encoding="utf-8")

    def test_without_exclusions_pair_still_flags(self):
        """负例（机制不弱化）：duplicate_code 无 exclusions 时，镜像 pair 仍按
        阈值分级产出 finding（FIX-350 豁免通道不得静默弱化检测）。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            self._make_alpha_pair(root)
            result = vw.check_duplicate_code(root=root)
            alpha = [f for f in result["findings"] if "alpha" in f.get("path", "")]
            self.assertEqual(len(alpha), 1, "no-exclusion schema: pair must still flag")
            self.assertGreaterEqual(alpha[0]["duplicate_pct"], 80.0)
            self.assertEqual(result.get("exemptions"), [],
                             "no-exclusion schema must disclose zero exemptions")

    def test_pair_exemption_disclosed_and_excluded(self):
        """正例：schema duplicate_code.exclusions 命中 source 路径后——
        finding 消失、pair 仍计入 pairs_checked、豁免以 path+reason 披露
        （DEC-151：豁免必披露，不静默）。"""
        schema = json.loads(SCHEMA_JSON)
        schema["duplicate_code"]["exclusions"] = [
            {"path": "skills/software-project-governance/infra/alpha.py",
             "reason": "projection mirror sync (RISK-039)"}]
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            self._make_alpha_pair(root)
            result = vw.check_duplicate_code(root=root, schema=schema)
            alpha = [f for f in result["findings"] if "alpha" in f.get("path", "")]
            self.assertEqual(alpha, [], "exempt pair must not produce a finding")
            self.assertEqual(result["pairs_checked"], 1,
                             "exempt pair still counts toward pairs_checked")
            self.assertEqual(len(result["exemptions"]), 1)
            self.assertEqual(result["exemptions"][0]["path"],
                             "skills/software-project-governance/infra/alpha.py")
            self.assertIn("mirror", result["exemptions"][0]["reason"])


class CheckTechnicalDebtTests(unittest.TestCase):

    LEDGER = """# 技术债登记表

## 登记项

| 债务 ID | 登记日期 | 来源 AUDIT | 描述 | 严重度 | 影响范围 | 承载版本 | 状态 | 关联证据 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| TD-100 | 2026-06-25 | AUDIT-X | missing carrying version | 高 | 全局 | 待评估 | OPEN | EVD-x |
| TD-101 | 2026-06-25 | AUDIT-X | has carrying version | 中 | 局部 | 0.59.0 | IN_PROGRESS | EVD-y |
| TD-102 | 2026-06-25 | AUDIT-X | deferred item | 低 | 局部 | 1.0.0 | DEFERRED | EVD-z |
"""

    def test_open_without_carrying_version_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            (root / "skills/software-project-governance/core/technical-debt-ledger.md").write_text(
                self.LEDGER, encoding="utf-8")
            result = vw.check_technical_debt(root=root)
            no_version = [f for f in result["findings"]
                          if f.get("check") == "ledger_no_carrying_version"
                          and f.get("ledger_id") == "TD-100"]
            self.assertTrue(no_version, "OPEN item without 承载版本 must WARN")
            # TD-101 has a carrying version → no finding
            td101 = [f for f in result["findings"]
                     if f.get("ledger_id") == "TD-101"
                     and f.get("check") == "ledger_no_carrying_version"]
            self.assertFalse(td101, "OPEN item WITH 承载版本 must not WARN")
            # summary counts
            self.assertEqual(result["summary"]["open_items"], 2)
            self.assertEqual(result["summary"]["deferred_items"], 1)

    def test_root_residue_scripts_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            (root / "_fix_tmp_explore.py").write_text("# residue\n", encoding="utf-8")
            result = vw.check_technical_debt(root=root)
            residue = [f for f in result["findings"] if f.get("check") == "root_residue"]
            self.assertTrue(residue, "_fix_* residue script must be detected")

    def test_hooks_drift_detected_when_installed_differs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            hooks_src = root / "skills/software-project-governance/infra/hooks"
            (hooks_src / "pre-commit").write_text("source-content-v1\n", encoding="utf-8")
            (root / ".git/hooks/pre-commit").write_text("different-installed-content\n",
                                                         encoding="utf-8")
            result = vw.check_technical_debt(root=root)
            drift = [f for f in result["findings"]
                     if f.get("check") == "hooks_drift" and f.get("hook") == "pre-commit"]
            self.assertTrue(drift, "content drift between source and installed hook must WARN")

    def test_hooks_no_drift_when_source_equals_installed(self):
        """G9 root-isolation regression: identical source+installed in a synthetic root
        must yield ZERO hooks_drift findings. This catches the root-leak where the
        canonical helper ignored the caller's `root` and compared against the real repo."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            hooks_src = root / "skills/software-project-governance/infra/hooks"
            shared = "#!/bin/sh\n# identical hook body\necho governance-hook\n"
            (hooks_src / "pre-commit").write_text(shared, encoding="utf-8")
            (root / ".git/hooks/pre-commit").write_text(shared, encoding="utf-8")
            result = vw.check_technical_debt(root=root)
            drift = [f for f in result["findings"]
                     if f.get("check") == "hooks_drift" and f.get("hook") == "pre-commit"]
            self.assertFalse(drift, "identical source and installed must NOT report drift "
                                    f"(G9 root-isolation leak); got {drift}")


class CheckComplexityTests(unittest.TestCase):

    def test_disabled_returns_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            result = vw.check_complexity(root=root)
            self.assertFalse(result["enabled"])
            self.assertEqual(result["findings"], [])
            self.assertIn("note", result)


class AdvisoryGateContractTests(unittest.TestCase):
    """G7: ArchGuard WARN/ERROR must NOT increment all_issues / fail the gate.

    Verifies the advisory behavior end-to-end via the cmd handler exit code.
    """

    def test_architecture_health_cmd_does_not_fail_on_errors_when_advisory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            # force an ERROR finding (module > 5000 lines)
            (root / "skills/software-project-governance/infra/huge.py").write_text(
                "\n".join(["z = 3"] * 6000) + "\n", encoding="utf-8")
            # check_architecture_health itself reports errors but fatal_on_error=false
            result = vw.check_architecture_health(root=root)
            self.assertGreater(result["summary"]["errors"], 0)
            self.assertFalse(result["fatal_on_error"],
                             "0.58.0 schema must default fatal_on_error=false")


class RealCodebaseIntegrationTest(unittest.TestCase):
    def test_real_entry_and_oversized_copy_use_the_shipped_module_budget(self):
        entry = _INFRA_DIR / "verify_workflow.py"
        relative = entry.relative_to(_INFRA_DIR.parents[2])
        schema = json.loads((_INFRA_DIR.parent / "core/architecture-health.json").read_text(encoding="utf-8"))
        budget = schema["module_size"]
        text = entry.read_text(encoding="utf-8")
        lines = len(text.splitlines())
        self.assertLess(lines, budget["warn_lines"])

        def entry_findings(result):
            self.assertNotIn("error", result)
            return [finding for finding in result["findings"] if finding["check"] == "module_size"
                    and Path(finding["path"]) == relative]

        self.assertEqual(entry_findings(vw.check_architecture_health()), [])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            copy = root / relative
            copy.parent.mkdir(parents=True)
            oversized = text.removesuffix("\n") + "\n" + "# padding\n" * (budget["error_lines"] - lines)
            copy.write_text(oversized, encoding="utf-8")
            findings = entry_findings(vw.check_architecture_health(root=root, schema=schema))
            self.assertEqual([(f["severity"], f["lines"]) for f in findings],
                             [("ERROR", budget["error_lines"])])


class GovernanceDataSizeTest(unittest.TestCase):
    """FIX-160: governance data volume threshold check."""

    def test_error_when_file_exceeds_error_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            gov = root / ".governance"
            gov.mkdir(parents=True, exist_ok=True)
            # 260KB file > error_bytes 250000
            (gov / "plan-tracker.md").write_text("x" * 260000, encoding="utf-8")
            result = vw.check_governance_data_size(root=root)
            finds = [f for f in result["findings"] if f["check"] == "governance_data_size"]
            self.assertTrue(any(f["severity"] == "ERROR" for f in finds))
            self.assertEqual(result["summary"]["errors"], 1)

    def test_warn_when_file_between_warn_and_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            gov = root / ".governance"
            gov.mkdir(parents=True, exist_ok=True)
            # 220KB: > warn 200000 but < error 250000
            (gov / "plan-tracker.md").write_text("x" * 220000, encoding="utf-8")
            result = vw.check_governance_data_size(root=root)
            finds = [f for f in result["findings"] if f["check"] == "governance_data_size"]
            self.assertTrue(any(f["severity"] == "WARN" for f in finds))
            self.assertEqual(result["summary"]["errors"], 0)
            self.assertEqual(result["summary"]["warnings"], 1)

    def test_pass_when_file_under_warn_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            gov = root / ".governance"
            gov.mkdir(parents=True, exist_ok=True)
            # 100KB < warn 200000
            (gov / "plan-tracker.md").write_text("x" * 100000, encoding="utf-8")
            result = vw.check_governance_data_size(root=root)
            self.assertEqual(result["summary"]["errors"], 0)
            self.assertEqual(result["summary"]["warnings"], 0)
            self.assertEqual(result["findings"], [])

    def test_schema_missing_returns_error_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            # Corrupt schema: remove governance_data_size key by writing minimal schema
            (root / "skills/software-project-governance/core/architecture-health.json").write_text(
                '{"version":"1.0","gate_integration":{"fatal_on_error":false}}', encoding="utf-8")
            result = vw.check_governance_data_size(root=root)
            # No governance_data_size section → defaults empty → enabled=True, no findings
            self.assertEqual(result["summary"]["errors"], 0)

    def test_disabled_returns_note(self):
        schema = {
            "governance_data_size": {"enabled": False, "note": "off"},
            "gate_integration": {"fatal_on_error": False},
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            result = vw.check_governance_data_size(root=root, schema=schema)
            self.assertFalse(result["enabled"])
            self.assertEqual(result["findings"], [])

    def test_dec295_evidence_log_per_file_override_lines(self):
        """DEC-295(1) track-1 recalibration: the evidence-log face carries a
        PER-FILE override (warn 400000 / error 650000). Steady-state basis:
        the typed hot-table residue = 199 permanently-hot registered-ID
        rows (~280-300KB) + the working set (0.92 closeout + 0.93 in
        flight); current 515KB + migration wobble. The other faces keep
        the global 200000/250000 lines — decision-log's EXC-003 exception
        stays meaningful under the untouched global error line."""
        schema = {
            "governance_data_size": {
                "enabled": True,
                "warn_bytes": 200000, "error_bytes": 250000,
                "files": [".governance/evidence-log.md",
                          ".governance/decision-log.md"],
                "file_overrides": {
                    ".governance/evidence-log.md": {
                        "warn_bytes": 400000, "error_bytes": 650000}},
            },
            "gate_integration": {"fatal_on_error": False},
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_repo(tmp)
            gov = root / ".governance"
            gov.mkdir(parents=True, exist_ok=True)
            # evidence-log at 515KB: under the OLD 250000 line this was an
            # ERROR (the EXC-001 exception era); under the DEC-295(1)
            # override it is a WARN (400000 < 515000 < 650000).
            (gov / "evidence-log.md").write_text(
                "x" * 515000, encoding="utf-8")
            # decision-log at 260KB: exceeds the GLOBAL error line → ERROR
            # (proves the override is scoped per-file, not global).
            (gov / "decision-log.md").write_text(
                "x" * 260000, encoding="utf-8")
            result = vw.check_governance_data_size(root=root, schema=schema)
            by_path = {f["path"]: f["severity"] for f in result["findings"]}
            self.assertEqual(by_path.get(".governance/evidence-log.md"),
                             "WARN")
            self.assertEqual(by_path.get(".governance/decision-log.md"),
                             "ERROR")
            ev = next(f for f in result["findings"]
                      if f["path"] == ".governance/evidence-log.md")
            self.assertIn("400000", ev["reason"])

    def test_dec295_live_schema_and_code_comment_carry_anchor(self):
        """The DEC-295(1) decision is machine-visible in BOTH faces: the
        committed schema override and the check's own calibration
        comment (the user ruling's stated basis)."""
        import inspect
        import json as _json
        from architecture_diagnostics import check_governance_data_size
        source = inspect.getsource(check_governance_data_size)
        self.assertIn("DEC-295", source)
        live, _err = vw._archguard_load_schema(vw.ROOT)
        self.assertIsNotNone(live)
        self.assertIn("DEC-295",
                      _json.dumps(live, ensure_ascii=False))
        override = live["governance_data_size"]["file_overrides"][
            ".governance/evidence-log.md"]
        self.assertEqual(override["warn_bytes"], 400000)
        self.assertEqual(override["error_bytes"], 650000)
        self.assertEqual(live["governance_data_size"]["error_bytes"], 250000)


class ArchiveFamilySizeGuardTests(unittest.TestCase):
    """FIX-435: archive.py C2 split — the module_size debt is REPAID, not
    excluded. Guards three faces:

    1. the real-repo module_size check reports NO finding for any
       archive-family module (28n 裸露达标);
    2. the FIX-430 watchdog-freeze exclusion entry for archive.py is GONE
       from the live schema (EVD-1309 redemption stays redeemed —
       re-adding any archive-family exclusion must fail here);
    3. every family module is under the configured warn threshold by
       direct physical line count (ratchet 只紧不松).
    """

    FAMILY = ("archive.py", "archive_verdicts.py",
              "archive_migration_engine.py", "archive_entity_migration.py",
              "archive_cli.py", "archive_parsing.py", "archive_indexing.py")

    def test_real_repo_no_module_size_finding_for_archive_family(self):
        result = vw.check_architecture_health()
        if result.get("error"):
            self.skipTest(f"schema unavailable in this env: {result['error']}")
        finds = [f for f in result["findings"]
                 if f.get("check") == "module_size"
                 and "e2e-test-project" not in f.get("path", "")
                 and any(name in f.get("path", "") for name in self.FAMILY)]
        self.assertEqual(finds, [],
                         f"archive family must be clean post-FIX-435: {finds}")

    def test_live_schema_has_no_archive_exclusion(self):
        live, err = vw._archguard_load_schema(vw.ROOT)
        self.assertIsNone(err)
        paths = [e["path"]
                 for e in live["module_size"].get("exclusions", [])]
        self.assertNotIn("skills/software-project-governance/infra/archive.py",
                         paths)
        self.assertTrue(all("archive" not in p for p in paths),
                        f"no archive-family exclusions allowed (A5 纪律): "
                        f"{paths}")

    def test_family_modules_under_warn_threshold(self):
        live, err = vw._archguard_load_schema(vw.ROOT)
        self.assertIsNone(err)
        warn = live["module_size"]["warn_lines"]
        for name in self.FAMILY:
            path = (vw.ROOT / "skills/software-project-governance/infra"
                    / name)
            text = path.read_text(encoding="utf-8")
            normalized = text.replace("\r\n", "\n").replace("\r", "\n")
            if normalized.endswith("\n"):
                normalized = normalized[:-1]
            count = len(normalized.split("\n")) if normalized else 0
            self.assertLessEqual(count, warn,
                                 f"{name} exceeds module_size warn_lines "
                                 f"{warn} (FIX-435 ratchet: 只紧不松)")


class Rel113B4ConstantSingleSourceTests(unittest.TestCase):
    """FIX-669: ``PRODUCT_CODE_PATTERNS`` has ONE definition (plan_impact.py).

    Drift face: a function-local copy (the pre-fix
    ``checks/review_domain.py:1302`` list literal) silently shadows the
    module constant while importers keep working. The generic
    ``duplicate_constant`` ArchGuard rule scans only column-0 assignments
    (``^[A-Z][A-Z0-9_]+ *=`` in checks/architecture_health.py), so
    function-local copies are NOT covered by that rule. Extending the rule
    requires ``checks/architecture_health.py``, which is outside this
    batch's writable file set (REL-113 dev-workorder-B4 “可写文件”);
    the exemption is recorded here instead — object identity plus a
    definition-site scan below pin the same drift face for this constant.
    """

    CONSTANT = "PRODUCT_CODE_PATTERNS"
    EXPECTED = [
        "skills/", "agents/", "infra/", "commands/", "adapters/",
        ".claude-plugin/", ".codex-plugin/", ".agents/", "project/",
    ]

    def test_all_consumers_share_one_object(self):
        import plan_impact
        import workflow_context_bindings
        from checks import evidence_domain, review_domain

        shared = plan_impact.PRODUCT_CODE_PATTERNS
        self.assertEqual(shared, self.EXPECTED, "nine-value vocabulary drifted")
        for module in (review_domain, evidence_domain,
                       workflow_context_bindings):
            self.assertIs(getattr(module, self.CONSTANT), shared,
                          f"{module.__name__} does not expose the shared "
                          "PRODUCT_CODE_PATTERNS object")

    def test_definition_sites_only_in_plan_impact(self):
        targets = (
            "plan_impact.py",
            "checks/review_domain.py",
            "checks/evidence_domain.py",
            "workflow_context_bindings.py",
        )
        pattern = re.compile(rf"^\s*{self.CONSTANT}\s*=")
        for rel in targets:
            text = (_INFRA_DIR / rel).read_text(encoding="utf-8")
            hits = [line for line in text.splitlines()
                    if pattern.match(line)]
            if rel == "plan_impact.py":
                self.assertEqual(len(hits), 1,
                                 f"{rel}: expected the single definition")
            else:
                self.assertEqual(hits, [],
                                 f"{rel}: function-local/module copy found")


if __name__ == "__main__":
    unittest.main()
