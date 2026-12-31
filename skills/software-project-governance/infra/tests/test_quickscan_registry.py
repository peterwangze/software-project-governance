"""FEAT-025 Slice-1 tests — quick-scan 检查段事实源注册表（70 段）。

Bidirectional machine checks (正/负对照) for the five Slice-1 acceptance items
of ``docs/requirements/quickscan-evaluation-0.79.0.md`` §6 (FX-195 §250):

  ① 70/70 coverage — registry segment set ≡ FEAT-020 frozen snapshot Check ids
     (``git show c92bf5d --stat`` → infra/contract_matrix/snapshots.json
     ``faces.check_segments``), via ``reconcile_snapshot``.
  ② completeness guard — an engine segment absent from the table warns and
     fails closed back to ``full`` (missing-segment fixture).
  ③ table schema ⊂ CheckSpec field set (§3.6 of
     ``docs/requirements/architecture-evolution-0.80.0.md``) — Phase-2
     translation claim.
  ④ C3 four segments (28g / 28j / 28l / 29) adjudicated per segment with
     code-level evidence, default-retain quick face (fail-safe).
  ⑤ carrier discipline — the registry is an independent data module: the
     monolith ``verify_workflow.py`` neither imports nor references it
     (zero-modification red line, FX-195 §255).

Negative controls operate on synthetic id fixtures held in memory; the real
engine, the real FEAT-020 snapshot and the real governance data are read-only.

FIX-304 (FEAT-025 R0 findings F-1~F-10) hardens the *guards* rather than the
accepted surface: F-1 AST module-body judgement (replacing the text slice that
stopped at the first ``def``), F-2 fail-closed product-gate parse, F-3
observation-side census uniqueness (§4.1 R5), F-4 ``not-quick:`` vocabulary
disclosure, F-5 ``fallback_target`` naming, F-6 ``SEGMENTS`` export, F-7
body-scan offset, F-8 census-order caliber, F-10 C3 basis symbol resolution.

Run:
    python -m unittest skills/software-project-governance/infra.tests.test_quickscan_registry -v
"""

import ast
import contextlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
_SKILL_ROOT = _INFRA_DIR.parent
_REPO_ROOT = _SKILL_ROOT.parents[1]
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import quickscan_registry as qr  # noqa: E402

ENGINE = _INFRA_DIR / "verify_workflow.py"
SNAPSHOT = _INFRA_DIR / "contract_matrix" / "snapshots.json"
ARCH_DOC = _REPO_ROOT / "docs" / "requirements" / "architecture-evolution-0.80.0.md"
EVAL_DOC = _REPO_ROOT / "docs" / "requirements" / "quickscan-evaluation-0.79.0.md"

# FEAT-020 freeze commit (authoritative snapshot provenance).
FREEZE_COMMIT = "c92bf5d"


@contextlib.contextmanager
def _sandbox_tmp(prefix="quickscan-fixture-"):
    """Sandbox-safe fixture dir (FIX-411; the discipline test_verify_workflow
    established as ``_governance_temp_dir`` / FIX-404): mkdtemp dirs (mode
    0o700) deny writes to the engine-copy fixtures under the UAC-filtered
    DSH sandbox token — a plain default-mode mkdir keeps them writable, and
    cleanup carries the same ``rmtree(ignore_errors=True)`` protection."""
    root = Path(tempfile.gettempdir()) / (prefix + uuid.uuid4().hex[:12])
    root.mkdir()
    try:
        yield str(root)
    finally:
        shutil.rmtree(root, ignore_errors=True)

# quickscan-evaluation §3.1 C1（现 26 段排除）/ C2 / C3（4 段待判定）。
# 28v（DSH preset schema-compat guard）与 28u 同源同根（事实源 = 插件包本体
# presets/ + adapters/dsh 组合），按 C1 判据随 28u 一并排除——排除集仍 ≡
# FIX-270 `_PLUGIN_PRODUCT_CHECK_IDS`（机判恒等由
# test_excluded_set_equals_the_engine_product_gate_declaration 守住）。
# FIX-310: "40" (DSH Skills Manifest) left the set with its subject — the
# dead `dsh.skills` declaration is gone from package.json, so the guard and
# its segment are gone too.
EVAL_C1_EXCLUDED = (
    "7", "10", "11", "12", "15", "24", "28b", "28d", "28e", "28f", "28h",
    "28i", "28k", "28n", "28o", "28p", "28q", "28r", "28t", "28u",
    "28v", "28w", "30b", "33",
)
EVAL_C3_SEGMENTS = ("28g", "28j", "28l", "29")

# Box-drawing dashes used by the engine's ``# ── <id>. `` section markers.
_DASH = "\u2500"


def _write_snapshot(directory, count, ids):
    """Synthetic FEAT-020-shaped snapshot fixture (never the real one)."""
    path = directory / "snapshots.json"
    path.write_text(
        json.dumps({"faces": {"check_segments": {"count": count, "ids": ids}}}),
        encoding="utf-8",
    )
    return path


def _write_engine_fixture(directory, extra_segments=()):
    """Synthetic engine source whose segment census mirrors the real one."""
    lines = ["def _run_full_engine_checks(args):"]
    for check_id in tuple(_engine_ids_for_fixture()) + tuple(extra_segments):
        lines.append(f"    # {_DASH}{_DASH} {check_id}. Fixture segment {_DASH}{_DASH}")
    lines.append("    return 0")
    lines.append("")
    lines.append("def _after():")
    lines.append("    pass")
    path = directory / "verify_workflow_fixture.py"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _engine_ids_for_fixture():
    return qr.registry_ids()


def _snapshot_ids():
    data = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    return tuple(data["faces"]["check_segments"]["ids"])


def _engine_source():
    return ENGINE.read_text(encoding="utf-8")


# ── F-1: AST judge of import-time statements (declarations only, zero I/O) ──────
# Precedent: tests/test_contracts.py ZeroIoZeroDependencyTests (node whitelist on
# the real module body). The pre-FIX-304 guard was a text slice that stopped at
# the first ``def`` and therefore never saw SEGMENTS / C3_ADJUDICATION / _BY_ID.
_MODULE_BODY_DECLARATIONS = (
    ast.Import,
    ast.ImportFrom,
    ast.Assign,
    ast.AnnAssign,
    ast.ClassDef,
    ast.FunctionDef,
    ast.Expr,
    ast.If,
)
_MODULE_LEVEL_FORBIDDEN_NAMES = frozenset(("open", "print", "eval", "exec", "compile", "__import__"))
_MODULE_LEVEL_FORBIDDEN_ATTRS = frozenset(
    ("read_text", "read_bytes", "write_text", "write_bytes", "load", "loads",
     "read", "readline", "readlines", "glob", "rglob")
)


def _import_time_statements(nodes):
    """Statements that actually run at import time (defs are deferred)."""
    for node in nodes:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if isinstance(node, ast.ClassDef):
            yield from _import_time_statements(node.body)
            continue
        yield node


def _module_level_io_offenses(source):
    """Import-time statements must be declarations with zero I/O / side effects.

    Function bodies are legitimately allowed to read the engine: they run on
    call, not at import. Every offense is reported as a ``line N: …`` string so
    a failure is self-describing.
    """
    offenses = []
    for node in _import_time_statements(ast.parse(source).body):
        if not isinstance(node, _MODULE_BODY_DECLARATIONS):
            offenses.append(f"line {node.lineno}: import-time {type(node).__name__}")
            continue
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Call):
                continue
            func = sub.func
            if isinstance(func, ast.Name) and func.id in _MODULE_LEVEL_FORBIDDEN_NAMES:
                offenses.append(f"line {sub.lineno}: module-level {func.id}()")
            elif isinstance(func, ast.Attribute) and func.attr in _MODULE_LEVEL_FORBIDDEN_ATTRS:
                offenses.append(f"line {sub.lineno}: module-level .{func.attr}()")
    return offenses


# ── F-10: symbol universe quoted by the C3 adjudication bases ──────────────────
_UNDERSCORE_SYMBOL_RE = re.compile(r"(?<![A-Za-z0-9_])_[A-Za-z][A-Za-z0-9_]*")
_PYTHON_SOURCES = None


def _python_sources():
    """Read the context, path and gate definitions used by the four adjudicated sections."""
    global _PYTHON_SOURCES
    if _PYTHON_SOURCES is None:
        parts = [(_INFRA_DIR / filename).read_text(encoding="utf-8") for filename in (
            "workflow_context_bindings.py", "workflow_project_roots.py", "workflow_report_selection.py",
            "capability_context.py",
        )]
        parts.extend(
            path.read_text(encoding="utf-8")
            for path in sorted((_INFRA_DIR / "checks").glob("*.py"))
        )
        _PYTHON_SOURCES = "\n".join(parts)
    return _PYTHON_SOURCES


def _undefined_basis_symbols(basis, sources):
    """``_``-prefixed identifiers a basis quotes that no source module defines."""
    return tuple(
        sorted({tok for tok in _UNDERSCORE_SYMBOL_RE.findall(basis) if tok not in sources})
    )


class Acceptance1CoverageTests(unittest.TestCase):
    """① 70/70 coverage against the FEAT-020 frozen snapshot (machine identity)."""

    def test_registry_declares_exactly_the_frozen_segment_ids(self):
        self.assertEqual(len(qr.registry_ids()), len(_snapshot_ids()))
        self.assertEqual(set(qr.registry_ids()), set(_snapshot_ids()))

    def test_registry_order_follows_the_frozen_snapshot_order(self):
        # Declaring rows in snapshot order keeps the human-readable review diff
        # aligned with the frozen contract face (no hidden re-ordering).
        self.assertEqual(tuple(qr.registry_ids()), tuple(_snapshot_ids()))

    def test_snapshot_count_field_matches_ids_and_the_freeze_provenance(self):
        data = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        face = data["faces"]["check_segments"]
        self.assertEqual(face["count"], len(_snapshot_ids()))
        self.assertEqual(face["count"], len(face["ids"]))
        # Snapshot provenance is FEAT-020 (freeze commit c92bf5d).
        self.assertEqual(data["freeze_point"]["task"], "FEAT-020")
        self.assertEqual(data["task"], "FEAT-020")
        self.assertEqual(len(FREEZE_COMMIT), 7)

    def test_reconcile_snapshot_reports_identity_on_the_real_tree(self):
        report = qr.reconcile_snapshot()
        self.assertTrue(report.ok, report.lines())
        self.assertEqual(report.missing, ())
        self.assertEqual(report.extra, ())
        self.assertEqual(len(report.expected), len(_snapshot_ids()))
        self.assertEqual(len(report.actual), len(_snapshot_ids()))

    def test_reconcile_snapshot_negative_control_missing_and_extra(self):
        """Negative control: a drifted registry MUST be reported, never silent."""
        drifted = tuple(i for i in _snapshot_ids() if i != "28o") + ("99",)
        report = qr.reconcile_snapshot(actual_ids=drifted)
        self.assertFalse(report.ok)
        self.assertEqual(report.missing, ("28o",))
        self.assertEqual(report.extra, ("99",))
        self.assertTrue(any("28o" in line for line in report.lines()))

    def test_engine_discovery_yields_the_same_segments_as_the_snapshot(self):
        """The live engine's own segment list must equal the frozen snapshot."""
        observed = qr.discover_engine_segment_ids()
        self.assertEqual(len(observed), len(_snapshot_ids()))
        self.assertEqual(set(observed), set(_snapshot_ids()))

    def test_engine_discovery_ignores_non_segment_sections(self):
        """Only invoked reports count; an unused owner function cannot keep a deleted section live."""
        from contract_matrix import generator
        from unittest.mock import patch

        with _sandbox_tmp() as tmp:
            engine = Path(tmp) / ENGINE.name
            shutil.copytree(_INFRA_DIR, engine.parent, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("tests", "__pycache__"))
            selector = engine.with_name("workflow_report_selection.py")
            source = selector.read_text(encoding="utf-8")
            call = "    yield product.section_28w_dsh_boundary(product_gate_active, _print_product_gate_skipped)"
            self.assertEqual(source.count(call), 1)
            for replacement, error in ((call + "\n" + call, "duplicate"),
                                       ("    return\n" + call, "sequence"),
                                       (call.replace("dsh_boundary", "missing_report"), "missing report"),
                                       ("", "product-gate declarations")):
                selector.write_text(source.replace(call, replacement), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, error):
                    qr.discover_engine_segment_ids(engine)
            # A report outside the product-gate set can disappear without changing
            # either gate declaration. Both observers must still report its absence.
            nongate = next(line for line in source.splitlines() if "yield review.section_39_" in line)
            selector.write_text(source.replace(nongate, ""), encoding="utf-8")
            self.assertNotIn("39", qr.discover_engine_segment_ids(engine))
            with patch.object(generator, "_ENGINE_PATH", engine):
                self.assertNotIn("39", generator.extract_check_segments()["ids"])
            selector.write_text(source, encoding="utf-8")
            self.assertEqual(set(qr.discover_engine_segment_ids(engine)), set(_snapshot_ids()))

    def test_quick_observes_fresh_source_when_its_accelerator_cannot_load(self):
        from types import SimpleNamespace
        from unittest import mock
        from cli_registration import inspect_cli_registration
        from quickscan_selector import run_quick_checks
        from full_check_sources import parse_module_source

        def run_checks(args):
            for key, handler in (("capability-context", "cmd_capability_context"),
                                 ("change-triage", "cmd_change_triage")):
                self.assertTrue(all(inspect_cli_registration(ENGINE, key, handler).values()))
            print("│  Result: PASSED — 0 issues found")
            return 0

        expected = run_quick_checks(SimpleNamespace(quick=True), run_checks)
        with _sandbox_tmp() as directory:
            module = Path(directory) / "engine_source.py"
            broken_engine = Path(directory) / "bad_engine.py"
            broken_engine.write_text("bad syntax!", encoding="utf-8")
            for case, content in (("absent", None), ("syntax", "def broken(!"),
                                  ("missing exports", "incomplete = True"),
                                  ("incomplete bindings", "engine_source_scope = parse_engine_source = None")):
                with self.subTest(case=case), mock.patch.dict(sys.modules), \
                     mock.patch.object(sys, "path", [directory, *sys.path]):
                    if content is None:
                        sys.modules["engine_source"] = None
                    else:
                        sys.modules.pop("engine_source", None)
                        module.write_text(content, encoding="utf-8")
                    with mock.patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text) as reads, \
                         mock.patch.object(ast, "parse", wraps=ast.parse) as parses:
                        self.assertEqual(run_quick_checks(SimpleNamespace(quick=True), run_checks), expected)
                    self.assertEqual(sum(call.args[0] == ENGINE for call in reads.call_args_list), 4)
                    self.assertEqual(sum(call.kwargs.get("filename") == str(ENGINE)
                                         for call in parses.call_args_list), 4)
                    with self.assertRaises(SyntaxError):
                        inspect_cli_registration(broken_engine, "unused", "unused")
                    with self.assertRaises(ValueError) as error:
                        parse_module_source(broken_engine, broken_engine.read_text(encoding="utf-8"))
                    self.assertIsInstance(error.exception.__cause__, SyntaxError)

    def test_runner_observers_follow_the_installed_reducer_and_its_return(self):
        from contract_matrix import generator
        from engine_source import engine_source_scope
        from unittest.mock import patch

        with _sandbox_tmp() as tmp:
            folder = Path(tmp)
            engine = folder / "verify_workflow.py"
            engine_source = (
                "def _full_check_results(args):\n"
                "    import health_probe_sections as probe\n"
                "    yield probe.section_1_first()\n"
                "    yield probe.section_2_second()\n"
                "def _run_full_engine_checks(args):\n"
                "    from full_check_runner import run_full_checks\n"
                "    return run_full_checks(_full_check_results(args))\n"
            )
            engine.write_text(engine_source, encoding="utf-8")
            (folder / "health_probe_sections.py").write_text(
                'def section_1_first():\n    print("┌─ Check 1: First ─┐")\n    return 2\n'
                'def section_2_second():\n    print("┌─ Check 2: Second ─┐")\n    return 3\n',
                encoding="utf-8",
            )
            runner = folder / "full_check_runner.py"
            original = (_INFRA_DIR / runner.name).read_text(encoding="utf-8")

            def run_installed():
                # Isolated import paths prevent a missing runner from resolving to our own installation.
                return subprocess.run(
                    [sys.executable, "-I", "-B", "-X", "utf8", "-c",
                     "import argparse, sys; sys.path.insert(0, sys.argv[1]); import verify_workflow as v; "
                     "print(v._run_full_engine_checks(argparse.Namespace()))", str(folder)],
                    capture_output=True, encoding="utf-8", check=False,
                )

            with engine_source_scope(), patch.object(generator, "_ENGINE_PATH", engine):
                def reject():
                    with self.assertRaises(ValueError):
                        qr.guard_completeness(engine_path=engine)
                    with self.assertRaises(ValueError):
                        generator.extract_check_segments()

                def complete():
                    self.assertEqual(qr.discover_engine_segment_ids(engine), ("1", "2"))
                    self.assertEqual(generator.extract_check_segments()["titles"], {"1": "First", "2": "Second"})
                    result = run_installed()
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("Check 2: Second", result.stdout)
                    self.assertEqual(result.stdout.splitlines()[-1], "5")

                runner.write_text(original, encoding="utf-8")
                complete()
                runner.unlink()
                reject()
                result = run_installed()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ModuleNotFoundError", result.stderr)
                self.assertEqual(result.stdout, "")

                runner.write_text(original.replace("sum(section_results)", "next(iter(section_results))"),
                                  encoding="utf-8")
                reject()
                result = run_installed()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Check 1: First", result.stdout)
                self.assertNotIn("Check 2:", result.stdout)
                self.assertEqual(result.stdout.splitlines()[-1], "2")

                for replacement in ("return 0", "all_issues = 0\n    return all_issues",
                                    "if all_issues:\n        return 1\n    return all_issues"):
                    with self.subTest(replacement=replacement):
                        runner.write_text(original.replace("return all_issues", replacement), encoding="utf-8")
                        reject()
                runner.write_text("sum = next\n" + original, encoding="utf-8")
                reject()
                runner.write_text(original, encoding="utf-8")
                for binding in ("from .full_check_runner import run_full_checks",
                                "from full_check_runner import run_full_checks as disconnected"):
                    with self.subTest(binding=binding):
                        engine.write_text(engine_source.replace("from full_check_runner import run_full_checks",
                                                                binding), encoding="utf-8")
                        reject()
                for name, imports, decorator, error in (
                    ("_full_check_results", "from contextlib import contextmanager", "@contextmanager\n",
                     "_GeneratorContextManager"),
                    ("_full_check_results", "import contextlib",
                     "@(\n    contextlib.contextmanager\n)\n\n# selector\n", "_GeneratorContextManager"),
                    ("_run_full_engine_checks", "from functools import lru_cache", "@lru_cache\n",
                     "unhashable type"),
                    ("_run_full_engine_checks", "import functools",
                     "@functools.lru_cache(\n    maxsize=2,\n)\n# entry\n\n", "unhashable type"),
                ):
                    with self.subTest(function=name, decorator=decorator):
                        marker = f"def {name}("
                        changed = engine_source.replace(marker, decorator + marker)
                        engine.write_text(imports + "\n" + changed, encoding="utf-8")
                        reject()
                        result = run_installed()
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(result.stdout, "")
                        self.assertIn("TypeError:", result.stderr)
                        self.assertIn(error, result.stderr)

                for rebind in ("_run_full_engine_checks = lambda args: 0",
                               "if True:\n    _full_check_results = lambda args: ()"):
                    with self.subTest(rebind=rebind):
                        engine.write_text(engine_source + "\n" + rebind + "\n", encoding="utf-8")
                        reject()
                regular = engine_source.replace("def _full_check_results", "def   _full_check_results")
                engine.write_text(regular, encoding="utf-8")
                complete()
                engine.write_text(engine_source, encoding="utf-8")
                complete()


    def test_registering_commands_rereads_changed_missing_and_restored_targets(self):
        import os
        from cli_registration import inspect_cli_registration
        from engine_source import engine_source_scope, parse_engine_source
        from full_check_sources import parse_module_source

        with _sandbox_tmp() as tmp, engine_source_scope():
            root = Path(tmp)
            (root / "other").mkdir()
            engine = root / "verify_workflow.py"
            other = root / "other" / engine.name
            source = "def cmd_live(): pass\n"
            other.write_text(source, encoding="utf-8")
            engine.write_text(source, encoding="utf-8")
            stamp = engine.stat()
            tree = parse_engine_source(engine, source)
            self.assertIsNot(parse_engine_source(other, source), tree)
            self.assertTrue(inspect_cli_registration(engine, "live", "cmd_live")["handler"])

            engine.write_text(source.replace("live", "dead"), encoding="utf-8")
            os.utime(engine, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertFalse(inspect_cli_registration(engine, "live", "cmd_live")["handler"])
            engine.unlink()
            with self.assertRaises(FileNotFoundError):
                inspect_cli_registration(engine, "live", "cmd_live")
            engine.write_text("def broken(", encoding="utf-8")
            with self.assertRaises(SyntaxError):
                inspect_cli_registration(engine, "live", "cmd_live")
            with self.assertRaises(ValueError):
                parse_module_source(engine, engine.read_text(encoding="utf-8"))
            engine.write_text(source, encoding="utf-8")
            self.assertTrue(inspect_cli_registration(engine, "live", "cmd_live")["handler"])


class Acceptance2CompletenessGuardTests(unittest.TestCase):
    """② 完整性守卫：新段未入表 → 告警 + fail-closed 回退 full。"""

    def test_guard_passes_and_keeps_quick_when_coverage_is_complete(self):
        report = qr.guard_completeness()
        self.assertTrue(report.ok, report.lines())
        self.assertEqual(report.undeclared, ())
        self.assertEqual(report.stale, ())
        self.assertFalse(report.fail_closed)
        self.assertEqual(report.fallback_target, qr.MODE_FULL_FALLBACK)

    def test_guard_warns_and_fails_closed_on_a_new_engine_segment(self):
        """Missing-segment fixture: engine grew a Check 41 the table never saw."""
        fixture = tuple(_snapshot_ids()) + ("99",)
        report = qr.guard_completeness(observed_ids=fixture)
        self.assertFalse(report.ok)
        self.assertEqual(report.undeclared, ("99",))
        self.assertTrue(report.fail_closed)
        self.assertEqual(report.fallback_target, qr.MODE_FULL_FALLBACK)
        self.assertTrue(report.warnings, "guard MUST emit a warning line")
        self.assertTrue(any("99" in w for w in report.warnings))

    def test_guard_warning_names_the_fail_closed_reason_code(self):
        report = qr.guard_completeness(observed_ids=tuple(_snapshot_ids()) + ("99",))
        joined = "\n".join(report.warnings)
        self.assertIn(qr.REASON_UNDECLARED_SEGMENT, joined)
        self.assertIn("full", joined)

    def test_guard_reports_stale_rows_without_failing_closed(self):
        """A removed engine segment is registry drift: warn only (no coverage loss)."""
        report = qr.guard_completeness(observed_ids=tuple(i for i in _snapshot_ids() if i != "20"))
        self.assertEqual(report.stale, ("20",))
        self.assertEqual(report.undeclared, ())
        self.assertFalse(report.fail_closed)
        self.assertEqual(report.fallback_target, qr.MODE_FULL_FALLBACK)
        self.assertTrue(report.warnings)

    def test_missing_declared_row_alone_disables_quick(self):
        """Dropping one row from the table must fail closed even if the engine is stable."""
        declared = tuple(i for i in _snapshot_ids() if i != "29")
        report = qr.guard_completeness(declared_ids=declared)
        self.assertEqual(report.undeclared, ("29",))
        self.assertTrue(report.fail_closed)

    def test_guard_uses_live_engine_discovery_by_default(self):
        self.assertEqual(qr.guard_completeness().observed, qr.discover_engine_segment_ids())

    def test_fallback_target_names_the_target_not_an_observed_outcome(self):
        """F-5: ``fail_closed`` is the discriminant; the mode field is a target.

        The constant is returned even on a fully covered run, so a lone
        ``is it 'full'?`` read would report every healthy quick run as "fell back
        to full". The field is therefore named for the target it denotes.
        """
        complete = qr.guard_completeness(observed_ids=tuple(_snapshot_ids()))
        self.assertFalse(complete.fail_closed)
        self.assertEqual(complete.fallback_target, qr.MODE_FULL_FALLBACK)
        self.assertFalse(
            hasattr(complete, "fallback_mode"),
            "the ambiguous field name must be gone (F-5)",
        )
        self.assertIn("fallback_target=full", complete.lines()[0])


class Acceptance3SchemaTests(unittest.TestCase):
    """③ 表 schema ⊂ CheckSpec 字段集（§3.6）——Phase-2 平移性声明。"""

    def test_row_fields_are_a_subset_of_the_checkspec_field_set(self):
        self.assertTrue(qr.SEGMENT_SPEC_FIELDS)
        self.assertLessEqual(set(qr.SEGMENT_SPEC_FIELDS), set(qr.CHECKSPEC_FIELDS))

    def test_checkspec_field_names_match_architecture_evolution_section_3_6(self):
        doc = ARCH_DOC.read_text(encoding="utf-8")
        block = doc.split("class CheckSpec:")[1]
        fields = re.findall(r"^\s{4}([a-z_]+):", block, re.M)
        self.assertEqual(
            tuple(fields),
            ("check_id", "domain", "loader", "input_deps", "severity_floor", "modes"),
        )
        self.assertEqual(tuple(qr.CHECKSPEC_FIELDS), tuple(fields))

    def test_every_row_carries_the_slice1_declared_columns(self):
        for spec in qr.all_segments():
            data = spec.as_dict()
            self.assertEqual(set(data), set(qr.SEGMENT_SPEC_FIELDS))
            self.assertTrue(data["check_id"])
            self.assertTrue(data["domain"])
            self.assertTrue(data["input_deps"])

    def test_declared_columns_are_the_documented_slice1_columns(self):
        # CheckID → 模式政策面 + 事实源根 + 输入路径清单 + 排除原因代码
        self.assertEqual(
            set(qr.SEGMENT_SPEC_FIELDS),
            {"check_id", "domain", "input_deps", "modes"},
        )

    def test_frozen_spec_is_immutable(self):
        spec = qr.segment("1")
        with self.assertRaises(AttributeError):
            spec.check_id = "99"  # frozen dataclass — Phase-2 must re-declare

    def test_not_quick_token_is_disclosed_as_a_slice1_extension_vocabulary(self):
        """F-4: ``not-quick:<CODE>`` is an extension of §3.6's example grammar.

        §3.6 L221 lists ``("full", "quick", "domain:<name>")`` only — the
        exclusion family borrows that shape convention but is Slice-1's own
        vocabulary, so the Phase-2 translation owner must be named explicitly
        instead of being assumed to be "zero semantic fork".
        """
        doc = qr.__doc__ or ""
        self.assertIn(qr.NOT_QUICK_PREFIX, doc)
        self.assertIn("扩展词汇", doc)
        self.assertIn("REFACTOR-light-registry", doc)


class Acceptance4FactSourceRootTests(unittest.TestCase):
    """事实源根派生 + 输入路径清单语法（70 段逐行可机判）。"""

    def test_every_input_dep_uses_the_root_tagged_grammar(self):
        for spec in qr.all_segments():
            for dep in spec.input_deps:
                parts = dep.split(":", 2)
                self.assertEqual(len(parts), 3, dep)
                root, kind, target = parts
                self.assertIn(root, qr.DEP_ROOTS, dep)
                self.assertIn(kind, qr.DEP_KINDS[root], dep)
                self.assertTrue(target.strip(), dep)

    def test_fact_source_root_is_derived_from_the_declared_deps(self):
        self.assertEqual(qr.fact_source_root("1"), qr.FACT_SOURCE_HOST)
        self.assertEqual(qr.fact_source_root("11"), qr.FACT_SOURCE_PLUGIN)
        self.assertEqual(qr.fact_source_root("28g"), qr.FACT_SOURCE_MIXED)

    def test_fact_source_root_is_unknown_for_an_undeclared_segment(self):
        """Fail-closed: an unknown segment can never be reported as covered.

        FIX-411: the fixture id moved "41"→"99" — Check 41/42 became REAL
        registered segments (FEAT-080), so the old fictional id now resolves
        to a declared segment and no longer exercises the unknown path."""
        self.assertEqual(qr.fact_source_root("99"), qr.FACT_SOURCE_UNKNOWN)
        self.assertIn(qr.REASON_UNKNOWN_INPUT, qr.FALLBACK_REASON_CODES)

    def test_every_segment_has_a_known_root(self):
        unknown = [s.check_id for s in qr.all_segments() if s.fact_source_root == qr.FACT_SOURCE_UNKNOWN]
        self.assertEqual(unknown, [])

    def test_host_face_segments_only_declare_host_governance_or_host_git(self):
        for spec in qr.all_segments():
            if spec.fact_source_root != qr.FACT_SOURCE_HOST:
                continue
            for dep in spec.input_deps:
                self.assertTrue(dep.startswith("host:"), f"{spec.check_id}: {dep}")


class Acceptance5C3AdjudicationTests(unittest.TestCase):
    """④ C3 四段逐段裁决：代码级依据 + 默认保留 quick 面（fail-safe）。"""

    def test_the_four_c3_segments_are_adjudicated(self):
        self.assertEqual(tuple(qr.C3_ADJUDICATED_SEGMENTS), EVAL_C3_SEGMENTS)
        for check_id in EVAL_C3_SEGMENTS:
            self.assertIn(check_id, qr.C3_ADJUDICATION, check_id)

    def test_c3_segments_keep_the_quick_face(self):
        """§3.1 C3：默认保留 quick 面（fail-safe to more checks）。"""
        for check_id in EVAL_C3_SEGMENTS:
            spec = qr.segment(check_id)
            self.assertIn(qr.MODE_QUICK, spec.modes, check_id)
            self.assertIsNone(qr.exclusion_reason_code(check_id), check_id)
            self.assertEqual(qr.C3_ADJUDICATION[check_id]["verdict"], qr.C3_VERDICT_RETAIN)

    def test_c3_verdicts_carry_code_level_evidence_backing_the_declared_deps(self):
        for check_id in EVAL_C3_SEGMENTS:
            basis = qr.C3_ADJUDICATION[check_id]["basis"]
            self.assertTrue(basis, check_id)
            joined = " | ".join(basis)
            for dep in qr.segment(check_id).input_deps:
                target = dep.split(":", 2)[2]
                self.assertIn(target, joined, f"{check_id}: {dep} not backed by evidence")

    def test_c3_g_governance_context_reads_host_hot_files_and_plugin_command_docs(self):
        spec = qr.segment("28g")
        self.assertEqual(spec.fact_source_root, qr.FACT_SOURCE_MIXED)
        self.assertIn("host:governance:.governance/flow-unit-runtime.json", spec.input_deps)
        self.assertIn("plugin:asset:commands/governance/scenario-f.md", spec.input_deps)

    def test_c3_j_and_l_capability_context_are_plugin_face_and_not_product_gated(self):
        """Code evidence: both read plugin assets only — and FIX-270 does not gate them."""
        for check_id in ("28j", "28l"):
            spec = qr.segment(check_id)
            self.assertEqual(spec.fact_source_root, qr.FACT_SOURCE_PLUGIN, check_id)
            self.assertIn("skills/software-project-governance/infra/TOOLS.md", " ".join(spec.input_deps))
            self.assertNotIn(check_id, EVAL_C1_EXCLUDED)

    def test_c3_29_m5_runtime_triggers_is_host_face(self):
        spec = qr.segment("29")
        self.assertEqual(spec.fact_source_root, qr.FACT_SOURCE_HOST)
        self.assertEqual(spec.input_deps, ("host:governance:.governance/evidence-log.md",))

    def test_review_recorded_c3_verdicts_are_not_silently_reclassified(self):
        for check_id in EVAL_C3_SEGMENTS:
            self.assertEqual(qr.C3_ADJUDICATION[check_id]["review"], "FX-195 §136 C3 行 + 代码核验")

    def test_c3_basis_underscore_symbols_resolve_in_the_engine_or_checks(self):
        """F-10: every ``_``-symbol quoted as evidence must exist in the sources.

        The pre-FIX-304 machine check only asserted ``target in basis``, so a
        mistyped engine symbol in a basis (e.g. ``_parse_open_risks`` for
        ``_parse_context_open_risks``) would have passed unnoticed.
        """
        sources = _python_sources()
        symbols = set()
        for check_id in EVAL_C3_SEGMENTS:
            basis = " | ".join(qr.C3_ADJUDICATION[check_id]["basis"])
            self.assertEqual(_undefined_basis_symbols(basis, sources), (), check_id)
            symbols.update(_UNDERSCORE_SYMBOL_RE.findall(basis))
        self.assertTrue({"_context_root", "_read_text_normalized", "_display_path"} <= symbols)

    def test_c3_basis_symbol_checker_catches_a_mistyped_engine_symbol(self):
        """Negative control: F-10's own example — plausible but nonexistent name."""
        sources = _python_sources()
        self.assertIn("_parse_context_open_risks", sources)
        self.assertEqual(
            _undefined_basis_symbols("_parse_open_risks 经 _context_file 读证据", sources),
            ("_parse_open_risks",),
        )


class QuickFacePolicyTests(unittest.TestCase):
    """FIX-270 product gates and the approved host full-only question check."""

    def test_excluded_set_adds_only_the_host_full_checks_to_the_engine_product_gates(self):
        product_gates = set(qr.discover_product_gate_ids())
        self.assertNotIn("43", product_gates)
        self.assertNotIn("44", product_gates)
        self.assertEqual(set(qr.excluded_ids()), product_gates | {"43", "44"})

    def test_historical_evaluation_exclusions_are_preserved(self):
        self.assertEqual(set(qr.excluded_ids()) - {"43", "44"}, set(EVAL_C1_EXCLUDED))
        self.assertEqual(len(qr.excluded_ids()), len(EVAL_C1_EXCLUDED) + 2)

    def test_question_check_is_only_excluded_for_its_host_full_only_reason(self):
        host_full_only = {qid for qid in qr.excluded_ids()
                          if qr.exclusion_reason_code(qid) == "HOST_QUESTION_FULL_ONLY"}
        self.assertEqual(host_full_only, {"43"})
        spec = qr.segment("43")
        self.assertEqual(spec.fact_source_root, qr.FACT_SOURCE_HOST)
        self.assertIn(qr.MODE_FULL, spec.modes)
        self.assertNotIn(qr.MODE_QUICK, spec.modes)
        self.assertNotIn("43", qr.dual_root_disclosures())

    def test_citation_check_is_only_excluded_for_its_host_full_only_reason(self):
        citation_full_only = {qid for qid in qr.excluded_ids()
                              if qr.exclusion_reason_code(qid) == "HOST_CITATION_FULL_ONLY"}
        self.assertEqual(citation_full_only, {"44"})
        spec = qr.segment("44")
        self.assertEqual(spec.fact_source_root, qr.FACT_SOURCE_HOST)
        self.assertIn(qr.MODE_FULL, spec.modes)
        self.assertNotIn(qr.MODE_QUICK, spec.modes)
        self.assertNotIn("44", qr.dual_root_disclosures())

    def test_engine_product_gate_parse_matches_the_live_constant(self):
        import verify_workflow as vw  # heavy import confined to this assertion

        live = {raw.replace("Check ", "").strip() for raw in vw._PLUGIN_PRODUCT_CHECK_IDS}
        self.assertEqual(set(qr.discover_product_gate_ids()), live)

    def test_quick_face_is_the_complement_of_the_exclusion_set(self):
        quick = set(qr.quick_face_ids())
        excluded = set(qr.excluded_ids())
        self.assertEqual(len(quick), len(_snapshot_ids()) - len(excluded))
        self.assertEqual(quick | excluded, set(_snapshot_ids()))
        self.assertEqual(quick & excluded, set())
        for spec in qr.all_segments():
            self.assertEqual(qr.MODE_QUICK in spec.modes, spec.check_id in quick)

    def test_every_excluded_segment_carries_a_reason_code(self):
        for check_id in qr.excluded_ids():
            code = qr.exclusion_reason_code(check_id)
            self.assertIn(code, qr.EXCLUSION_REASON_CODES, check_id)

    def test_reason_codes_follow_the_fix_270_fact_source_groupings(self):
        expected = {
            "7": "PLUGIN_GIT_FACT_SOURCE",
            "15": "PLUGIN_GIT_FACT_SOURCE",
            "28o": "PLUGIN_TREE_SCAN",
            "28p": "PLUGIN_TREE_SCAN",
            "28q": "PLUGIN_TREE_SCAN",
            "28r": "PLUGIN_TREE_SCAN",
            "30b": "PLUGIN_TREE_SCAN",
            "11": "PLUGIN_PACKAGE_ASSET",
        }
        for check_id, code in expected.items():
            self.assertEqual(qr.exclusion_reason_code(check_id), code, check_id)

    def test_retained_segments_carry_no_reason_code(self):
        for check_id in qr.quick_face_ids():
            self.assertIsNone(qr.exclusion_reason_code(check_id), check_id)

    def test_mode_tokens_are_legal_and_always_include_full(self):
        for spec in qr.all_segments():
            self.assertIn(qr.MODE_FULL, spec.modes, spec.check_id)
            for mode in spec.modes:
                if mode.startswith(qr.NOT_QUICK_PREFIX):
                    code = mode.split(":", 1)[1]
                    self.assertIn(code, qr.EXCLUSION_REASON_CODES, spec.check_id)
                else:
                    self.assertIn(mode, (qr.MODE_FULL, qr.MODE_QUICK), spec.check_id)

    def test_exclusion_reason_code_table_is_a_frozen_constant_table(self):
        self.assertEqual(
            set(qr.EXCLUSION_REASON_CODES),
            {
                "PLUGIN_GIT_FACT_SOURCE",
                "PLUGIN_PACKAGE_ASSET",
                "PLUGIN_TREE_SCAN",
                "HOST_QUESTION_FULL_ONLY",
                "HOST_CITATION_FULL_ONLY",
            },
        )
        for code, text in qr.EXCLUSION_REASON_CODES.items():
            self.assertTrue(text.strip(), code)


class DiscoveryDisclosureTests(unittest.TestCase):
    """实现期新发现：插件面但未经 product-gate 登记的段 + 双根披露。"""

    def test_plugin_face_segments_absent_from_the_product_gate_are_retained(self):
        discovered = qr.plugin_face_not_product_gated()
        self.assertIn("18h", discovered)
        self.assertIn("28", discovered)
        for check_id in discovered:
            self.assertIn(qr.MODE_QUICK, qr.segment(check_id).modes, check_id)

    def test_discovered_plugin_face_segments_are_not_in_the_evaluation_c1_list(self):
        for check_id in qr.plugin_face_not_product_gated():
            self.assertNotIn(check_id, EVAL_C1_EXCLUDED, check_id)

    def test_dual_root_disclosure_lists_excluded_segments_touching_host_facts(self):
        """24 and 31 are dual-root by design, yet both sit in the exclusion set.

        24 reads plugin version assets *and* the host plan-tracker version
        projection (``check_version_consistency`` passes ``GOVERNANCE_DIR.parent``
        alongside ``ROOT``); 31 declares ``product_root`` + ``host_root`` with an
        ``installed_host`` scan mode. Both stay excluded (FIX-270 + §3.1 C1) and
        are disclosed here instead of being silently flattened to "plugin face".

        ArchGuard 28o only *appears* to touch host paths in dogfood (its tree
        anchor is ROOT and dogfood roots coincide) — it must stay plugin-only so
        that Phase-2 closure never selects it for a governance-data change.
        """
        disclosed = qr.dual_root_disclosures()
        self.assertEqual(disclosed, ("24",))
        self.assertTrue(all(qr.exclusion_reason_code(c) for c in disclosed))
        self.assertTrue(all(qr.fact_source_root(c) == qr.FACT_SOURCE_MIXED for c in disclosed))
        self.assertEqual(qr.fact_source_root("28o"), qr.FACT_SOURCE_PLUGIN)
        self.assertEqual(qr.fact_source_root("24"), qr.FACT_SOURCE_MIXED)


class CarrierDisciplineTests(unittest.TestCase):
    """⑤ 载体禁写入巨石编排体（FX-195 §255）：注册表为独立数据模块。"""

    def test_engine_references_only_the_sanctioned_selector_wiring(self):
        """⑤ 载体纪律（切片一 caliber）+ FEAT-026 接线 footprint 的正向机判。

        FIX-304 断言的"引擎源码零 ``quickscan`` 子串"对 Slice-1（零引擎改动）
        成立，但被 Slice-2 **按设计**取代：FEAT-026 为 ``--quick`` 只加了一处
        分支内的惰性 selector import（§255 dispatch 接线；EVD-1000 授权披露）。
        本守卫因此**强化为正向断言**而非放宽：注册表数据载体的零引用不变，且
        selector 的接线面被逐字符钉死（唯一一行、缩进在分支内、模块名与导入名
        精确）——任何新增的引擎侧选择/编排逻辑都会打穿它。
        """
        source = (_INFRA_DIR / "governance_check_cli.py").read_text(encoding="utf-8")
        self.assertNotIn("quickscan_registry", _engine_source())
        self.assertNotIn("quickscan_registry", source)
        wiring = [line for line in source.splitlines() if "quickscan" in line]
        self.assertEqual(len(wiring), 1, wiring)
        self.assertEqual(
            wiring[0],
            "        from quickscan_selector import run_quick_checks",
        )
        self.assertNotEqual(wiring[0], wiring[0].lstrip(),
                            "the selector wiring must stay an in-branch import")

    def test_registry_module_does_not_import_the_engine(self):
        """A data module must not import the 24k-line orchestration body."""
        source = (_INFRA_DIR / "quickscan_registry.py").read_text(encoding="utf-8")
        self.assertNotIn("import verify_workflow", source)
        self.assertNotIn("from verify_workflow", source)
        self.assertNotIn("import subprocess", source)

    def test_registry_module_declares_no_cli_surface(self):
        """No CLI surface in this slice — quick orchestration belongs to Slice-2.

        The module docstring names argparse only to forbid it, so the scan runs
        over the code body (everything after the closing docstring delimiter).
        """
        source = (_INFRA_DIR / "quickscan_registry.py").read_text(encoding="utf-8")
        body = source.split('"""', 2)[-1]
        self.assertNotIn("argparse", body)
        self.assertNotIn("add_parser", body)
        self.assertNotIn("set_defaults", body)

    def test_engine_segment_census_is_unchanged_by_this_slice(self):
        """The segment census and the CLI key census still hold (no engine edit)."""
        data = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        self.assertEqual(len(qr.discover_engine_segment_ids()),
                         len(_snapshot_ids()))
        self.assertEqual(data["faces"]["check_segments"]["count"],
                         len(_snapshot_ids()))
        self.assertEqual(data["faces"]["cli_dispatch"]["key_count"], len(data["faces"]["cli_dispatch"]["keys"]))

    def test_registry_module_body_declares_no_import_time_io(self):
        """Importing the table alone must be pure declaration (F-1: AST-judged).

        The pre-FIX-304 guard sliced the source at the first ``def``
        (``split("\\ndef ", 1)[0]``), so it never scanned ``SEGMENTS`` (the table
        itself) / ``C3_ADJUDICATION`` / ``_BY_ID`` — a module-level ``read_text``
        below that line passed silently. The AST judge covers the real module body.
        """
        source = (_INFRA_DIR / "quickscan_registry.py").read_text(encoding="utf-8")
        self.assertEqual(_module_level_io_offenses(source), [])
        for token in ("SEGMENTS = (", "C3_ADJUDICATION = {", "_BY_ID = _index()"):
            self.assertIn(token, source)  # the surface the old slice never reached

    def test_module_level_guard_catches_the_false_green_counterexample(self):
        """Negative control: I/O declared *below* the first ``def`` (F-1's hole)."""
        source = (
            '"""Module docstring."""\n'
            "\n"
            "def _index():\n"
            "    return {}\n"
            "\n"
            "_BY_ID = _index()\n"
            "SEGMENTS = Path('x').read_text(encoding='utf-8')\n"
        )
        offenses = _module_level_io_offenses(source)
        self.assertTrue(any("read_text" in o for o in offenses), offenses)
        # Why the old guard was green: its scan face ended at the first def line,
        # which is above the table / index / guard region it claimed to protect.
        old_scan_face = source.split("\ndef ", 1)[0]
        self.assertEqual(old_scan_face.strip(), '"""Module docstring."""')
        self.assertNotIn("read_text", old_scan_face)
        self.assertNotIn("_BY_ID = _index()", old_scan_face)

    def test_module_level_guard_flags_import_time_calls_and_non_declarations(self):
        """Negative controls: bare calls, ``print`` and executed statements."""
        self.assertTrue(_module_level_io_offenses("open('x').read()\n"))
        self.assertTrue(
            any("print" in o for o in _module_level_io_offenses("print('x')\n"))
        )
        self.assertTrue(_module_level_io_offenses("_BY_ID = json.loads('{}')\n"))
        self.assertTrue(_module_level_io_offenses("for _ in (1,):\n    pass\n"))

    def test_module_level_guard_allows_deferred_reads_inside_functions(self):
        """Positive control: reads in function bodies run on call, not at import."""
        source = (
            "def load(path):\n"
            "    return path.read_text(encoding='utf-8')\n"
            "\n"
            "class Reader:\n"
            "    def read(self):\n"
            "        return open('x')\n"
        )
        self.assertEqual(_module_level_io_offenses(source), [])

    def test_the_registry_table_is_exported(self):
        """F-6: ``SEGMENTS`` is the slice's single source of truth — export it."""
        self.assertIn("SEGMENTS", qr.__all__)
        self.assertEqual(len(qr.__all__), len(set(qr.__all__)), "duplicate export")
        for name in qr.__all__:
            self.assertTrue(hasattr(qr, name), name)

    def test_every_public_name_defined_here_is_exported(self):
        """Machine check of the F-6 gap: no public symbol is silently unindexed."""
        exported = set(qr.__all__)
        defined_here = {
            name for name, obj in vars(qr).items()
            if getattr(obj, "__module__", None) == qr.__name__
        }
        unexported = sorted(
            name for name in defined_here if not name.startswith("_") and name not in exported
        )
        self.assertEqual(unexported, [])


class CensusIntegrityTests(unittest.TestCase):
    """观察侧 census 语义：唯一（§4.1 R5）/ 扫描边界 / 返回序（F-3、F-7、F-8）。"""

    def test_live_census_holds_unique_ids(self):
        observed = qr.discover_engine_segment_ids()
        self.assertEqual(len(observed), len(_snapshot_ids()))
        self.assertEqual(len(observed), len(set(observed)))

    def test_duplicate_section_comments_fail_closed(self):
        """F-3 counterexample: a repeated ``# ── 29. `` section must not census twice.

        Pre-fix the duplicate was invisible — ``len(observed)=71`` with
        ``unique=70`` and ``ok=True`` — because §4.1 R5「Check ID 唯一」was only
        machine-checked on the registry side (import-time guard).
        """
        with _sandbox_tmp() as tmp:
            fixture = _write_engine_fixture(Path(tmp), extra_segments=("29",))
            with self.assertRaisesRegex(ValueError, "duplicate"):
                qr.discover_engine_segment_ids(fixture)

    def test_guard_never_reports_a_duplicate_census_as_ok(self):
        """Untrusted census ⇒ no verdict: the guard must not answer ``ok=True``."""
        with _sandbox_tmp() as tmp:
            fixture = _write_engine_fixture(Path(tmp), extra_segments=("29",))
            with self.assertRaises(ValueError):
                qr.guard_completeness(engine_path=fixture)

    def test_guard_rejects_a_duplicate_explicit_observed_input(self):
        """G-1 negative control: the explicit ``observed_ids`` path is guarded too.

        Pre-fix this reproduced the R0 F-3 signature verbatim on a *public*
        input — ``len(observed)=71`` / ``unique=70`` / ``ok=True`` / zero
        warnings — because the uniqueness guard existed only on the discovery
        path (``discover_engine_segment_ids``).
        """
        duplicated = tuple(_snapshot_ids()) + ("29",)
        with self.assertRaisesRegex(ValueError, "observed_ids"):
            qr.guard_completeness(observed_ids=duplicated)

    def test_reconcile_rejects_a_duplicate_explicit_actual_input(self):
        """G-1 same family: ``reconcile_snapshot(actual_ids=…)`` is guarded too."""
        duplicated = tuple(_snapshot_ids()) + ("29",)
        with self.assertRaisesRegex(ValueError, "actual_ids"):
            qr.reconcile_snapshot(actual_ids=duplicated)

    def test_guard_rejects_a_duplicate_explicit_declared_input(self):
        """Family completion: the invariant holds on every id-sequence input.

        ``declared`` is the same public-parameter family as ``observed`` — a
        duplicate there also makes the undeclared/stale verdicts untrustworthy,
        so the guard refuses to answer instead of returning a silent ``ok``.
        """
        duplicated = tuple(_snapshot_ids()) + ("29",)
        with self.assertRaisesRegex(ValueError, "declared_ids"):
            qr.guard_completeness(declared_ids=duplicated)

    def test_reconcile_rejects_a_duplicate_explicit_expected_input(self):
        """Family completion: the ``expected`` (snapshot) side is guarded too."""
        duplicated = tuple(_snapshot_ids()) + ("29",)
        with self.assertRaisesRegex(ValueError, "snapshot_ids"):
            qr.reconcile_snapshot(snapshot_ids=duplicated)

    def test_census_body_scan_is_not_offset_by_a_magic_constant(self):
        """F-7 counterexample: a decoy ``def`` inside the pre-fix ``+5`` window.

        The old scan started at ``start + 5`` and stepped over a top-level
        definition sitting 1..4 lines below the entry ``def``, swallowing the
        sections that follow it (``99`` here).
        """
        with _sandbox_tmp() as tmp:
            path = Path(tmp) / "verify_workflow.py"
            path.write_text(
                "def _run_full_engine_checks(args):\n"
                "    # " + _DASH + _DASH + " 1. Inside " + _DASH + _DASH + "\n"
                "    pass\n"
                "    pass\n"
                "def _next():\n"
                "    # " + _DASH + _DASH + " 99. Outside " + _DASH + _DASH + "\n",
                encoding="utf-8",
            )
            self.assertEqual(qr.discover_engine_segment_ids(path), ("1",))

    def test_census_order_is_engine_source_order_not_snapshot_position(self):
        """F-8: the two orders co-exist — a positional zip would silently mis-pair."""
        observed = qr.discover_engine_segment_ids()
        snapshot = _snapshot_ids()
        self.assertEqual(set(observed), set(snapshot))
        self.assertNotEqual(tuple(observed), tuple(snapshot))
        mismatch = next(i for i, pair in enumerate(zip(observed, snapshot)) if pair[0] != pair[1])
        self.assertEqual((observed[mismatch], snapshot[mismatch]), ("29", "28u"))
        doc = qr.discover_engine_segment_ids.__doc__ or ""
        self.assertIn("source order", doc)
        self.assertIn("positional", doc)

    def test_verdicts_ignore_the_census_position(self):
        """Set semantics: permuting the census must not change any verdict."""
        snapshot = _snapshot_ids()
        for permutation in (tuple(reversed(snapshot)), snapshot[10:] + snapshot[:10]):
            self.assertTrue(qr.guard_completeness(observed_ids=permutation).ok)
            self.assertTrue(qr.reconcile_snapshot(actual_ids=permutation).ok)


class DesignTraceabilityTests(unittest.TestCase):
    """Slice-1 规格可溯：本注册表与 FX-195 §6 / §250 / §255 的锚定。"""

    def test_module_docstring_anchors_the_slice_spec(self):
        doc = qr.__doc__ or ""
        for token in (
            "quickscan-evaluation-0.79.0.md",
            "architecture-evolution-0.80.0.md",
            "FEAT-020",
            "c92bf5d",
            "FX-195",
            "Slice-1",
        ):
            self.assertIn(token, doc, token)

    def test_evaluation_doc_still_lists_the_four_c3_segments(self):
        doc = EVAL_DOC.read_text(encoding="utf-8")
        row = next(line for line in doc.split("\n") if line.startswith("| **C3 待判定"))
        for check_id in EVAL_C3_SEGMENTS:
            self.assertIn(check_id, row, check_id)

    def test_unknown_segment_lookup_fails_closed(self):
        with self.assertRaises(KeyError):
            qr.segment("99")
        with self.assertRaises(KeyError):
            qr.exclusion_reason_code("99")


class FailClosedBranchTests(unittest.TestCase):
    """Every fail-closed guard gets a negative control (no silent passthrough)."""

    def test_unknown_exclusion_reason_code_is_rejected(self):
        with self.assertRaises(KeyError):
            qr._excluded("NOT_A_REASON_CODE")

    def test_excluded_row_without_a_reason_token_yields_no_code(self):
        spec = qr.SegmentSpec("x", "d", ("plugin:asset:a.md",), (qr.MODE_FULL,))
        self.assertTrue(spec.excluded_from_quick)
        self.assertIsNone(spec.exclusion_reason_code)

    def test_empty_input_deps_derive_unknown_root(self):
        spec = qr.SegmentSpec("x", "d", (), (qr.MODE_FULL, qr.MODE_QUICK))
        self.assertEqual(spec.fact_source_root, qr.FACT_SOURCE_UNKNOWN)

    def test_engine_discovery_fails_closed_without_the_entry_function(self):
        with _sandbox_tmp() as tmp:
            path = Path(tmp) / "verify_workflow.py"
            path.write_text("def something_else():\n    pass\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                qr.discover_engine_segment_ids(path)

    def test_product_gate_discovery_fails_closed_without_the_anchor(self):
        with _sandbox_tmp() as tmp:
            path = Path(tmp) / "verify_workflow.py"
            path.write_text("x = 1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                qr.discover_product_gate_ids(path)

    def test_product_gate_discovery_fails_closed_when_the_parse_yields_nothing(self):
        """F-2: anchor present + reformatted entries MUST NOT silently return ().

        The reader is a *text* parse (``frozenset({…})`` + ``"Check <ID>"``
        literals, not AST); a shape change must fail closed like the sibling
        ``load_frozen_snapshot_ids`` count guard — degrading to an empty set
        would misreport every plugin-face segment as ungated (over-disclosure).
        """
        with _sandbox_tmp() as tmp:
            path = Path(tmp) / "verify_workflow.py"
            path.write_text(
                "_PLUGIN_PRODUCT_CHECK_IDS = frozenset({\n"
                "    'Check 7',\n"  # single quotes: outside the regex's literal form
                "})\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "parsed"):
                qr.discover_product_gate_ids(path)
        doc = qr.discover_product_gate_ids.__doc__ or ""
        self.assertIn("not AST", doc)
        self.assertIn("fail-closed", doc)

    def test_product_gate_discovery_parses_a_well_formed_block(self):
        """Positive control for the fixture shape used by the guard above."""
        with _sandbox_tmp() as tmp:
            path = Path(tmp) / "verify_workflow.py"
            path.write_text(
                "_PLUGIN_PRODUCT_CHECK_IDS = frozenset({\n"
                '    "Check 7",\n'
                '    "Check 31",\n'
                "})\n",
                encoding="utf-8",
            )
            self.assertEqual(qr.discover_product_gate_ids(path), ("7", "31"))

    def test_live_product_gate_declaration_holds_unique_ids(self):
        ids = qr.discover_product_gate_ids()
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), len(EVAL_C1_EXCLUDED))

    def test_snapshot_loader_fails_closed_on_count_mismatch(self):
        with _sandbox_tmp() as tmp:
            path = _write_snapshot(Path(tmp), count=2, ids=["1"])
            with self.assertRaises(ValueError):
                qr.load_frozen_snapshot_ids(path)


class FixtureDrivenGuardTests(unittest.TestCase):
    """② 完整性守卫端到端负对照：引擎源码 fixture 长出新段（不碰真引擎）。"""

    def test_guard_discovers_a_new_segment_from_a_fixture_engine(self):
        with _sandbox_tmp() as tmp:
            fixture = _write_engine_fixture(Path(tmp), extra_segments=("99",))
            report = qr.guard_completeness(engine_path=fixture)
            self.assertEqual(report.undeclared, ("99",))
            self.assertTrue(report.fail_closed)
            self.assertEqual(report.fallback_target, qr.MODE_FULL_FALLBACK)
            self.assertTrue(
                any("99" in w and qr.REASON_UNDECLARED_SEGMENT in w for w in report.warnings)
            )
            # Real engine segments + the one the fixture adds — derived, so a
            # deliberate contract change never silently invalidates the claim.
            self.assertEqual(len(report.observed), len(_snapshot_ids()) + 1)

    def test_guard_stays_green_on_a_fixture_engine_without_new_segments(self):
        with _sandbox_tmp() as tmp:
            fixture = _write_engine_fixture(Path(tmp))
            report = qr.guard_completeness(engine_path=fixture)
            self.assertTrue(report.ok)
            self.assertFalse(report.fail_closed)
            self.assertEqual(report.warnings, ())
            self.assertIn("fallback_target=full", report.lines()[0])

    def test_guard_ignores_non_segment_sections_in_a_fixture_engine(self):
        with _sandbox_tmp() as tmp:
            path = Path(tmp) / "verify_workflow.py"
            path.write_text(
                "def _run_full_engine_checks(args):\n"
                "    # " + _DASH + _DASH + " Summary " + _DASH + _DASH + "\n"
                "    pass\n",
                encoding="utf-8",
            )
            self.assertEqual(qr.guard_completeness(engine_path=path).observed, ())

    def test_count_mismatch_guard_accepts_a_matching_fixture_snapshot(self):
        with _sandbox_tmp() as tmp:
            ids = list(_snapshot_ids())
            fixture = _write_snapshot(Path(tmp), count=len(ids), ids=ids)
            self.assertEqual(qr.load_frozen_snapshot_ids(fixture), tuple(_snapshot_ids()))
            self.assertTrue(
                qr.reconcile_snapshot(snapshot_ids=tuple(_snapshot_ids())).ok
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
