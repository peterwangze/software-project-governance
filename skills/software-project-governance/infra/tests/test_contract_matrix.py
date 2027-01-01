"""FEAT-020 contract-matrix characterization tests (design §8.1/§10).

Protection-net semantics: the current implementation MUST match the frozen
snapshot (``contract_matrix/snapshots.json``) on all four faces — CLI
dispatch keys, Check ID segments, Result dict shapes, governance-write-guard
output pin. Any mismatch is a FAIL: a contract-surface change must be made
explicitly via ``generator.py --regen`` and explained in review (the zero-
regression proof baseline for AUDIT-150 REFACTOR-contract-matrix-freeze).

The snapshot is extracted from the CLI parser, source, and live checks.
The independent counts protect deliberate contract changes.

Run:
    python -m unittest discover -s skills/software-project-governance/infra/tests -p "test_contract_matrix.py" -v
"""

import copy
import json
import re
import sys
import tempfile
import unittest
from functools import lru_cache
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

from contract_matrix import generator as cmg  # noqa: E402

# Independently pin the public size when the snapshot is regenerated.
# 108: DEC-653 — FIX-715 (commit abc9d617) added the read-only `review-pins`
# command; contract_matrix/snapshots.json faces.cli_dispatch.key_count was
# regenerated to 108 (test_keys_match_snapshot proves runtime == snapshot).
# 109: FEAT-147 (0.104.0 D4) added the read-only `governance-progress`
# command; snapshots.json was regenerated via generator.py --regen
# (key_count 109, handler_count 107, keys updated; alias_groups unchanged;
# the same test_keys_match_snapshot proves runtime == snapshot).
# 110: FEAT-145 (0.104.0 D2) added `governance-search`; regenerated via
# generator.py --regen (key_count 110, handler_count 108, keys updated;
# alias_groups unchanged) and Check 44 (Citation Origin, WARN-only) raised
# check_segments count 73 -> 74 (FROZEN_CHECK_SEGMENT_COUNT 72 -> 73 below
# keeps the historical +1 shape for the last segment).
# 111: FEAT-152 (0.105.0 D6) added the read-only `governance-card` lookup
# (design §7.3 single return ≤ 4,096 B); regenerated via generator.py --regen
# (key_count 111, handler_count 109, keys updated; alias_groups unchanged;
# check_segments unchanged at 74 — Check 44's WARN->FAIL posture (design
# §7.5) kept its segment shape).
# 113: FEAT-153 (0.105.0 D7) adds the read-only `context-burden` signal and
# the `dispatch` (dispatch check) pre-dispatch command; regenerated via
# generator.py --regen (key_count 113, handler_count 111, keys updated;
# alias_groups and check_segments unchanged).
# 114: FEAT-155 (0.105.0 D13) adds the read-only `handoff-export` command;
# regenerated via generator.py --regen (key_count 114, handler_count 112,
# keys updated; alias_groups and check_segments unchanged).
# 115: FEAT-148 (0.105.0 D11) adds Check 45 (External Evidence Body Existence
# & Fingerprint); regenerated via generator.py --regen (check_segments count
# 74 -> 75, FROZEN_CHECK_SEGMENT_COUNT 73 -> 74 below keeps the historical
# +1 shape for the last segment; cli_dispatch keys unchanged).
# 115: FEAT-154 (0.105.0 D8) adds the `closeout-cleanup` command and Check 46
# (Closeout Consistency); regenerated via generator.py --regen (cli_dispatch
# key_count 114 -> 115, handler_count 112 -> 113; check_segments count
# 75 -> 76, FROZEN_CHECK_SEGMENT_COUNT 74 -> 75 below keeps the historical
# +1 shape for the last segment).
FROZEN_CLI_KEY_COUNT = 115
FROZEN_CHECK_SEGMENT_COUNT = 75


@lru_cache(maxsize=1)
def _current_faces():
    """One real extraction per test process (determinism proven separately)."""
    return cmg.extract_contract_faces()


@lru_cache(maxsize=1)
def _stored_snapshot():
    return cmg.load_snapshot()


class SnapshotFileTests(unittest.TestCase):
    """Snapshot artifact integrity: UTF-8 JSON, schema, metadata, ordering."""

    def setUp(self):
        self.raw_bytes = cmg.SNAPSHOT_PATH.read_bytes()
        # CRLF-tolerant: *.json is eol=lf-locked by .gitattributes, but the
        # ordering contract is about content — normalize any exotic checkout.
        self.text = self.raw_bytes.decode("utf-8").replace("\r\n", "\n")
        self.data = json.loads(self.text)

    def test_snapshot_schema_and_task(self):
        self.assertEqual(self.data["schema"], cmg.SNAPSHOT_SCHEMA)
        self.assertEqual(self.data["task"], "FEAT-020")

    def test_snapshot_uses_stable_canonical_ordering(self):
        """Regeneration is diff-friendly: file bytes == canonical dump."""
        canonical = json.dumps(
            self.data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        self.assertEqual(self.text, canonical,
                         "snapshots.json must be written with "
                         "sort_keys=True stable ordering")

    def test_generation_metadata_present(self):
        meta = self.data["generated"]
        self.assertIn("timestamp_utc", meta)
        self.assertRegex(
            meta["timestamp_utc"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
        self.assertTrue(
            meta["git_head"] == "unknown"
            or re.fullmatch(r"[0-9a-f]{40}", meta["git_head"]),
            f"git_head must be a commit hex sha or 'unknown', "
            f"got {meta['git_head']!r}")
        self.assertRegex(meta["python"]["family"], r"^\d+\.\d+$")
        self.assertIn("platform", meta["python"])

    def test_faces_top_level_complete(self):
        faces = self.data["faces"]
        self.assertEqual(
            set(faces),
            {"cli_dispatch", "check_segments", "result_shapes",
             "guard_output_pin"})


class FreezePointTests(unittest.TestCase):
    """S6 freeze-point declaration + S4 dual-end interpreter pins."""

    def test_freeze_point_residual_waves_recorded(self):
        stored = _stored_snapshot()["freeze_point"]
        self.assertEqual(stored, cmg.FREEZE_POINT)
        self.assertEqual(stored["version_status"], "0.79.0 未 released")
        self.assertEqual(stored["residual_waves"]["0.79.0 收尾"],
                         ["FEAT-012", "FEAT-013", "FX-195"])
        self.assertEqual(stored["residual_waves"]["0.80.0 P0 余项"],
                         ["FEAT-018", "FEAT-019", "FIX-301", "AUDIT-152",
                          "DOC-003"])

    def test_dual_platform_python_family_pins_recorded(self):
        pins = _stored_snapshot()["python_family_pins"]
        families = {pin["family"] for pin in pins}
        self.assertEqual(families, {"3.14", "3.11"},
                         "S4 双端解释器族钉：Windows 本地 3.14 + ubuntu CI 3.11")

    def test_running_interpreter_family_is_pinned(self):
        """Generation and comparison must use the same interpreter family."""
        running = f"{sys.version_info.major}.{sys.version_info.minor}"
        pins = {pin["family"] for pin in
                _stored_snapshot()["python_family_pins"]}
        self.assertIn(
            running, pins,
            f"interpreter family {running} is not pinned "
            f"({sorted(pins)}). Per S4 the comparison must run in a pinned "
            f"family — regenerate the snapshot on this family and extend "
            f"the pin deliberately if this is a new supported platform.")


class CliDispatchFaceTests(unittest.TestCase):
    """Face 1 — engine dispatch keys vs frozen snapshot."""

    def test_rebinding_a_parser_alias_changes_the_dispatch_contract(self):
        from unittest.mock import patch
        import registry

        alias = "check-scaffold-templates"
        original = registry.command_spec
        with patch.object(registry, "command_spec",
                          side_effect=lambda key: original("status" if key == alias else key)):
            observed = cmg.extract_cli_dispatch()
        frozen = _stored_snapshot()["faces"]["cli_dispatch"]
        self.assertEqual(observed["keys"], frozen["keys"])
        self.assertNotEqual(observed, frozen)
        self.assertEqual(observed["alias_groups"]["cmd_status"], [alias, "status"])

    def test_dispatch_observation_uses_the_runtime_parser_without_loading_the_compatibility_shell(self):
        import subprocess

        script = (
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "from contract_matrix.generator import extract_cli_dispatch; "
            "face = extract_cli_dispatch(); "
            f"assert face['key_count'] == {FROZEN_CLI_KEY_COUNT} and 'verify_workflow' not in sys.modules; "
            "from workflow_cli import build_runtime_parser; "
            "import verify_workflow; assert verify_workflow._build_cli_parser is build_runtime_parser"
        )
        run = subprocess.run([sys.executable, "-I", "-B", "-c", script, str(_INFRA_DIR)],
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_an_explicit_compatibility_parser_replacement_reaches_both_consumers(self):
        from unittest.mock import patch
        import verify_workflow

        def replaced(*args):
            raise ValueError("caller replaced parser")

        with patch.object(verify_workflow, "_build_cli_parser", replaced):
            for consume in (cmg.extract_cli_dispatch, lambda: verify_workflow.main(["--help"])):
                with self.assertRaisesRegex(ValueError, "caller replaced parser"):
                    consume()
        original = verify_workflow._build_cli_parser
        try:
            del verify_workflow._build_cli_parser
            with self.assertRaises(ImportError):
                cmg.extract_cli_dispatch()
            with self.assertRaises(NameError):
                verify_workflow.main(["--help"])
        finally:
            verify_workflow._build_cli_parser = original
        self.assertEqual(cmg.extract_cli_dispatch(), _stored_snapshot()["faces"]["cli_dispatch"])

    def test_alias_groups_require_the_same_callable_and_accept_different_export_names(self):
        from dataclasses import replace
        from importlib import import_module
        from unittest.mock import patch
        import registry

        alias = "check-scaffold-templates"
        real = registry.command_spec
        module_name, _, attr = real(alias).handler.rpartition(".")
        owner = import_module(module_name)
        target = getattr(owner, attr)
        second_name = "matrix_test_scaffold"
        spec = replace(real(alias), handler=f"{module_name}.{second_name}")
        with patch.object(registry, "command_spec", side_effect=lambda k: spec if k == alias else real(k)):
            with patch.object(owner, second_name, target, create=True):
                self.assertEqual(cmg.extract_cli_dispatch(), _stored_snapshot()["faces"]["cli_dispatch"])
            def different(args):
                return target(args)
            different.__name__ = target.__name__
            with patch.object(owner, second_name, different, create=True):
                self.assertNotIn(target.__name__, cmg.extract_cli_dispatch()["alias_groups"])
            with patch.object(owner, second_name, None, create=True):
                with self.assertRaises(registry.LoaderResolutionError):
                    cmg.extract_cli_dispatch()

    def test_keys_match_snapshot(self):
        current = cmg.extract_cli_dispatch()
        stored = _stored_snapshot()["faces"]["cli_dispatch"]
        self.assertEqual(current, stored,
                         "CLI dispatch contract drifted — regenerate "
                         "deliberately and explain the change")

    def test_freeze_point_counts(self):
        stored = _stored_snapshot()["faces"]["cli_dispatch"]
        self.assertEqual(stored["key_count"], FROZEN_CLI_KEY_COUNT)
        self.assertEqual(stored["key_count"], len(stored["keys"]))
        self.assertEqual(
            stored["key_count"] - len(stored["alias_groups"]),
            stored["handler_count"])

    def test_structural_sanity(self):
        stored = _stored_snapshot()["faces"]["cli_dispatch"]
        keys = stored["keys"]
        self.assertEqual(len(keys), len(set(keys)), "duplicate dispatch keys")
        self.assertEqual(keys, sorted(keys))
        for handler, group in stored["alias_groups"].items():
            self.assertGreaterEqual(
                len(group), 2,
                f"alias group {handler} must have ≥2 keys")
            for key in group:
                self.assertIn(key, keys)


class CheckSegmentsFaceTests(unittest.TestCase):
    """Face 2 — Check ID segment list vs frozen snapshot."""

    def test_segments_match_snapshot(self):
        current = cmg.extract_check_segments()
        stored = _stored_snapshot()["faces"]["check_segments"]
        self.assertEqual(current, stored,
                         "Check segment contract drifted — regenerate "
                         "deliberately and explain the change")

    def test_split_observers_follow_the_installed_command_selector_gates_and_return(self):
        import shutil
        from unittest.mock import patch
        import quickscan_registry

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            shutil.copytree(_INFRA_DIR, root, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("tests", "__pycache__"))
            engine = root / "verify_workflow.py"
            mutations = (
                ("workflow_public_api", "class PublicModule(ModuleType):", "class DetachedModule(ModuleType):"),
                ("workflow_guard_bindings", "class _LegacyReviewSources(", "class _DetachedReviewSources("),
                ("host_check_bindings", "def check_agent_activation(", "def detached_activation("),
                ("host_check_bindings", "def check_agent_activation(", "def broken syntax("),
                ("registry", "governance_check_cli.cmd_check_governance", "governance_check_cli.wrong_command"),
                ("governance_check_cli", "else:\n        all_issues = _run_full_engine_checks(args)",
                 "else:\n        all_issues = 0"),
                ("governance_check_cli", "from workflow_report_selection import _full_check_results",
                 "from another_install import _full_check_results"),
                ("full_check_runner", "sum(section_results)", "next(iter(section_results))"),
                ("workflow_report_selection", "return _product_gate_active(args)", "return True"),
                ("workflow_report_selection", "return host != plugin", "return False"),
                ("workflow_report_selection", "return bool(getattr(args, \"product_gates\", False))", "return True"),
                ("workflow_report_selection", "section_28w_dsh_boundary(product_gate_active,",
                 "section_28w_dsh_boundary(lambda: True,"),
                ("workflow_report_selection", '"Check 28w",', '"Check 99",'),
                ("health_review_sections", "if product_gate_active():", "if True:"),
                ("health_review_sections", "if product_gate_active():", "return 0\n    if product_gate_active():"),
                ("health_product_sections", '_print_product_gate_skipped("Check 28w")',
                 '_print_product_gate_skipped("Check 28u")'),
            )
            with patch.object(cmg, "_ENGINE_PATH", engine):
                for owner, before, after in mutations:
                    path = root / (owner + ".py")
                    original = path.read_text(encoding="utf-8")
                    with self.subTest(owner=owner, change=after):
                        self.assertIn(before, original)
                        path.write_text(original.replace(before, after, 1), encoding="utf-8")
                        try:
                            with self.assertRaises(ValueError):
                                cmg.extract_check_segments()
                            with self.assertRaises(ValueError):
                                quickscan_registry.discover_product_gate_ids(engine)
                        finally:
                            path.write_text(original, encoding="utf-8")
                self.assertEqual(cmg.extract_check_segments(), _stored_snapshot()["faces"]["check_segments"])

    def test_freeze_point_count(self):
        stored = _stored_snapshot()["faces"]["check_segments"]
        self.assertEqual(stored["count"], FROZEN_CHECK_SEGMENT_COUNT + 1)
        # P11 (FEAT-154 / D8): Check 46 (Closeout Consistency) appended to the
        # frozen check-segment list; count 75 -> 76, last id 45 -> 46.
        self.assertEqual(stored["ids"][-1], "46")
        self.assertEqual(stored["ids"][-2], "45")
        self.assertEqual(stored["ids"][-3], "44")
        self.assertEqual(len(stored["ids"][:-1]), FROZEN_CHECK_SEGMENT_COUNT)
        self.assertEqual(stored["titles"]["43"], "question_channel")
        self.assertEqual(stored["titles"]["44"], "Citation Origin")
        self.assertEqual(stored["titles"]["45"],
                         "External Evidence Body Existence & Fingerprint")
        self.assertEqual(stored["titles"]["46"], "Closeout Consistency")
        self.assertEqual(stored["count"], len(stored["ids"]))
        self.assertEqual(stored["count"], len(stored["titles"]))
        self.assertEqual(len(stored["ids"]), len(set(stored["ids"])))

    def test_segments_canonically_sorted(self):
        ids = _stored_snapshot()["faces"]["check_segments"]["ids"]
        self.assertEqual(ids, sorted(ids, key=cmg._segment_sort_key))


class ResultShapesFaceTests(unittest.TestCase):
    """Face 3 — representative Result dict shapes vs frozen snapshot."""

    def test_shapes_match_snapshot(self):
        current = cmg.extract_result_shapes()
        stored = _stored_snapshot()["faces"]["result_shapes"]
        self.assertEqual(
            sorted(current), sorted(stored),
            "representative Result constructor set drifted")
        for name in current:
            self.assertEqual(
                current[name], stored[name],
                f"Result dict shape of {name} drifted — key surface or "
                f"type signature changed; regenerate deliberately")

    def test_covers_all_representative_constructors(self):
        stored = _stored_snapshot()["faces"]["result_shapes"]
        self.assertEqual(sorted(stored), sorted(cmg.REPRESENTATIVE_RESULT_CALLS))
        import verify_workflow as workflow
        for name in stored:
            self.assertTrue(callable(getattr(workflow, name)), f"{name} must remain invocable")

    def test_every_shape_tracks_the_public_return_and_restores_the_host(self):
        from unittest.mock import patch
        import verify_workflow as workflow

        original_host = workflow.HOST_PROJECT_ROOT
        for name in cmg.REPRESENTATIVE_RESULT_CALLS:
            with self.subTest(name=name):
                original = getattr(workflow, name)

                def revised():
                    self.assertNotEqual(workflow.HOST_PROJECT_ROOT, original_host)
                    return {**original(), "contract_revision": 1}

                with patch.object(workflow, name, revised):
                    shape = cmg.extract_result_shapes()[name]
                self.assertEqual(shape["$dict"]["contract_revision"], "int")
                self.assertIs(workflow.HOST_PROJECT_ROOT, original_host)
        self.assertEqual(cmg.extract_result_shapes(), _stored_snapshot()["faces"]["result_shapes"])

    def test_guard_result_face_observes_the_python_constructor(self):
        from unittest.mock import patch
        import governance_write_shapes

        with patch.object(governance_write_shapes, "check_governance_write_shapes",
                          return_value={"changed_result": True}) as guard:
            observed = cmg.extract_result_shapes()
        guard.assert_called_once()
        self.assertEqual(observed["check_governance_write_shapes"], {"$dict": {"changed_result": "bool"}})


class GuardOutputPinTests(unittest.TestCase):
    """Face 4 — governance-write-guard output contract (FEAT-017 R0 F-2 收编).

    The pin is derived from REAL subprocess runs against three deterministic
    temp-dir fixtures (empty host / malformed tracker / well-formed tracker)
    — zero real-environment contact, exit codes and lines are deterministic.
    """

    @staticmethod
    @lru_cache(maxsize=1)
    def _runs():
        with cmg._guard_fixtures() as (pass_fixture, fail_fixture, wellformed):
            return {
                "pass": cmg.run_guard(pass_fixture),
                "fail": cmg.run_guard(fail_fixture),
                "wellformed": cmg.run_guard(wellformed),
            }

    def test_overlapping_fixture_groups_clean_only_their_own_hosts(self):
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temp, patch.object(tempfile, "tempdir", temp):
            old = Path(temp) / "spg-contract-matrix-guard"
            old.mkdir()
            sentinel = old / "unrelated.txt"
            sentinel.write_bytes(b"keep")
            with cmg._guard_fixtures() as first:
                with cmg._guard_fixtures() as second:
                    self.assertNotEqual(first[0].parent, second[0].parent)
                    self.assertTrue(all(host.is_dir() for host in (*first, *second)))
                self.assertFalse(second[0].parent.exists())
                self.assertTrue(all(host.is_dir() for host in first))
            self.assertEqual(list(Path(temp).iterdir()), [old])
            self.assertEqual(sentinel.read_bytes(), b"keep")

    def test_derived_pin_matches_snapshot(self):
        current = cmg.derive_guard_output_pin()
        stored = _stored_snapshot()["faces"]["guard_output_pin"]
        self.assertEqual(current, stored,
                         "guard output contract drifted — hook panels "
                         "consume this surface; regenerate deliberately")

    def test_pin_covers_result_line_format_and_issue_prefix(self):
        stored = _stored_snapshot()["faces"]["guard_output_pin"]
        self.assertEqual(stored["issue_line_prefix"], "    - ")
        self.assertTrue(stored["issue_line_regex"].startswith("^    - "))
        self.assertTrue(stored["expected_line_prefix"].startswith(
            "      期望列形: "))
        self.assertTrue(stored["result_pass_line"].startswith("Result: PASS"))
        # FIX-423: the PASS line is dual-state since FEAT-081 (empty host
        # carried the M2 ledger-write WARN; well-formed host rendered the
        # clean zero-WARN line) — both fixtures' lines are pinned separately.
        # FEAT-148 / D11b (N2): zero-hit observation records are no longer
        # appended, so the empty host no longer attempts the M2 ledger write
        # and now renders the same clean PASS line; snapshots.json was
        # regenerated accordingly (both keys kept for pin-shape stability).
        self.assertTrue(stored["result_pass_line_wellformed"].startswith(
            "Result: PASS"))
        self.assertTrue(stored["result_fail_prefix"].startswith(
            "Result: FAIL"))

    def test_fresh_outputs_conform_to_pinned_format(self):
        pin = _stored_snapshot()["faces"]["guard_output_pin"]
        face_re = re.compile(pin["face_line_regex"])
        fail_re = re.compile(pin["result_fail_regex"])
        runs = self._runs()
        for scenario in ("pass", "fail", "wellformed"):
            lines = [ln for ln in runs[scenario]["stdout"].splitlines()
                     if ln.strip()]
            self.assertIn(pin["header_line"], lines,
                          f"{scenario}: guard header line missing")
            face_lines = [ln for ln in lines if face_re.match(ln)]
            self.assertGreaterEqual(
                len(face_lines), 4,
                f"{scenario}: fewer than 4 face lines match pinned format")
            if scenario == "fail":
                issue_lines = [ln for ln in lines
                               if ln.startswith(pin["issue_line_prefix"])]
                expected_lines = [ln for ln in lines if ln.startswith(
                    pin["expected_line_prefix"])]
                self.assertGreaterEqual(len(issue_lines), 1)
                self.assertGreaterEqual(len(expected_lines), 1)
                for line in issue_lines:
                    self.assertRegex(line, pin["issue_line_regex"])
                self.assertTrue(
                    any(fail_re.match(ln) for ln in lines),
                    "FAIL Result line must match pinned format")
            else:
                # FIX-423: PASS lines are pinned per fixture — since D11b
                # (zero-hit observation early-exit) both the empty host and
                # the well-formed host render the clean zero-WARN line; the
                # two keys stay pinned separately (N2 disclosure).
                pass_key = ("result_pass_line" if scenario == "pass"
                            else "result_pass_line_wellformed")
                self.assertIn(pin[pass_key], lines,
                              f"{scenario}: PASS Result line drifted")

    def test_exit_codes_pinned(self):
        pin = _stored_snapshot()["faces"]["guard_output_pin"]
        runs = self._runs()
        self.assertEqual(runs["pass"]["exit_code"],
                         pin["exit_codes"]["pass_fixture"])
        self.assertEqual(runs["fail"]["exit_code"],
                         pin["exit_codes"]["fail_fixture"])
        self.assertEqual(runs["wellformed"]["exit_code"],
                         pin["exit_codes"]["wellformed_fixture"])


class DeterminismSelfCheckTests(unittest.TestCase):
    """Acceptance ② — two consecutive extractions produce zero difference."""

    def test_two_consecutive_extractions_are_identical(self):
        first = cmg.extract_contract_faces()
        second = cmg.extract_contract_faces()
        first_bytes = json.dumps(first, ensure_ascii=False, sort_keys=True)
        second_bytes = json.dumps(second, ensure_ascii=False, sort_keys=True)
        self.assertEqual(first, second)
        self.assertEqual(first_bytes, second_bytes)

    def test_full_harness_check_reports_zero_drift(self):
        """The --check differential harness is green against the snapshot."""
        drifts = cmg.check_against_snapshot()
        self.assertEqual(drifts, [])


class RedGreenProtectionTests(unittest.TestCase):
    """Hard-gate demo — snapshot perturbation MUST be detected as drift.

    The perturbations below operate on an in-memory deepcopy of the stored
    faces (the real snapshot file is never modified). Each case proves the
    FAIL direction of the protection net: if the engine (or snapshot) drifts
    in any face, ``diff_faces`` reports it and the characterization tests
    above turn red. Unperturbed faces report zero drift (green direction).
    """

    def _stored_faces(self):
        return copy.deepcopy(_stored_snapshot()["faces"])

    def test_perturbation_added_cli_key_is_detected(self):
        faces = self._stored_faces()
        faces["cli_dispatch"]["keys"] = sorted(
            faces["cli_dispatch"]["keys"] + ["check-imaginary-face"])
        faces["cli_dispatch"]["key_count"] += 1
        drifts = cmg.diff_faces(_current_faces(), faces)
        self.assertTrue(any("check-imaginary-face" in d for d in drifts),
                        f"added-key drift not reported: {drifts}")

    def test_perturbation_removed_check_segment_is_detected(self):
        faces = self._stored_faces()
        removed = faces["check_segments"]["ids"].pop()
        faces["check_segments"]["count"] -= 1
        drifts = cmg.diff_faces(_current_faces(), faces)
        self.assertTrue(any(removed in d for d in drifts),
                        f"removed-segment drift not reported: {drifts}")

    def test_perturbation_mutated_result_shape_is_detected(self):
        faces = self._stored_faces()
        faces["result_shapes"]["check_risk_staleness"]["$dict"][
            "total_open"] = "float"
        drifts = cmg.diff_faces(_current_faces(), faces)
        self.assertTrue(
            any("result_shapes.check_risk_staleness" in d for d in drifts),
            f"shape drift not reported: {drifts}")

    def test_perturbed_guard_result_line_is_detected(self):
        faces = self._stored_faces()
        faces["guard_output_pin"]["result_pass_line"] += "X"
        drifts = cmg.diff_faces(_current_faces(), faces)
        self.assertTrue(
            any("guard_output_pin.result_pass_line" in d for d in drifts),
            f"guard pin drift not reported: {drifts}")

    def test_unperturbed_faces_report_zero_drift(self):
        drifts = cmg.diff_faces(_current_faces(), self._stored_faces())
        self.assertEqual(drifts, [])


class GoldenSamplesSidecarTests(unittest.TestCase):
    """Acceptance ③ — human-review sidecar exists with ≥5 real samples."""

    def test_sidecar_exists_utf8_with_five_samples(self):
        # *.txt has no eol policy (.gitattributes locks only *.py/*.json) —
        # a Windows checkout may hand this file CRLF endings; normalize.
        text = cmg.GOLDEN_PATH.read_bytes().decode("utf-8").replace(
            "\r\n", "\n")
        sections = re.findall(r"^### .+$", text, re.MULTILINE)
        self.assertGreaterEqual(len(sections), 5)
        self.assertEqual(len(re.findall(r"^exit_code: \d+$", text,
                                        re.MULTILINE)), len(sections))


if __name__ == "__main__":
    unittest.main()
