"""REL-108 S25 follow-up: bind dependency cells and the two registered sources."""
import contextlib
import io
import json
import os
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest

_HERE = Path(__file__).resolve().parent
for _path in (str(_HERE), str(_HERE.parent)):
    if _path not in sys.path:
        sys.path.insert(0, _path)
from git_env import clean_git_env  # noqa: E402
import task_priority as tp


def table(header, *rows):
    return "## Tasks\n\n" + "\n".join("| " + " | ".join(row) + " |" for row in (header, *rows)) + "\n"


SEVEN = ("优先级", "ID", "事项", "需求来源", "目标版本", "验收要求", "状态")


class DependencySourcesTests(unittest.TestCase):
    def test_named_columns_and_headerless_window(self):
        data = ("P1", "FIX-901", "task FIX-801", "source FIX-802", "0.1.2", "accept FIX-803", "⏳")
        for text, deps, version in (
            (table(SEVEN, data), (), "0.1.2"),
            (table(("优先级", "ID", "事项", "目标版本", "需求来源", "依赖", "状态"),
                   ("P1", "FIX-901", "task", "0.1.2", "source FIX-802", "FIX-805", "⏳")), ("FIX-805",), "0.1.2"),
            (table(("任务ID", "状态", "优先级", "目标版本", "需求来源", "依赖"),
                   ("FIX-901", "⏳", "P1", "0.1.2", "source FIX-802", "FIX-805")), ("FIX-805",), "0.1.2"),
            ("## Window\n\n| " + " | ".join(data) + " |\n", (), ""),
        ):
            with self.subTest(text=text):
                task, = tp.parse_task_dependencies(text)
                self.assertEqual((task.task_id, task.dependencies, task.target_version), ("FIX-901", deps, version))

    def test_union_aliases_disagreement_unknown_and_completed_archive(self):
        header = ("优先级", "ID", "事项", "依赖", "目标版本", "状态")
        text = table(header, ("P1", "FIX-901", "source", "—", "0.1.0", "⏳"),
                     ("P1", "FIX-902", "consumer", "FIX-901, receipt.step, missing.step", "0.1.0", "⏳"),
                     ("P1", "FIX-903", "unit owner", "—", "0.1.0", "⏳"),
                     ("P1", "FIX-904", "done owner", "—", "0.1.0", "✅ 完成"))
        records = [{"task_id": "FIX-902", "depends_on": ["closed.step", "lost-unit", "FIX-777"]}]
        units = [{"flow_unit_id": name, "task_id": task, "dependencies": deps} for name, task, deps in (
            ("closed.step", "FIX-904", []), ("receipt.step", "FIX-903", []),
            ("one", "FIX-902", ["receipt.step"]), ("two", "FIX-902", ["closed.step"]))]
        report = tp.compute_registered_task_report(tp.parse_task_dependencies(text), records, units,
                                                    archive_completed_ids={"FIX-777"})
        row, = report.blocked
        self.assertEqual(row.task.task_id, "FIX-902")
        self.assertEqual(set(row.blocking_dependencies), {"FIX-901", "FIX-903", "lost-unit", "missing.step"})
        warnings = report.dependency_warnings
        self.assertTrue(any("lost-unit" in s and "WARN" in s for s in warnings))
        self.assertTrue(any("FIX-902" in s and "FIX-903" in s and "FIX-904" in s and "受理" in s and "单元" in s for s in warnings))
        self.assertFalse(any("未知" in s and "FIX-777" in s for s in warnings))

    def test_cli_sources_cache_and_partial_read(self):
        with tempfile.TemporaryDirectory() as td:
            g = Path(td)
            triage = g / "change-triage"
            triage.mkdir()
            tracker = g / "plan-tracker.md"
            tracker.write_text(table(SEVEN, *(("P1", f"FIX-{n}", "task", "source", "0.1.0", "accept", "⏳") for n in range(901, 905))), encoding="utf-8")
            runtime = g / "flow-unit-runtime.json"
            record = triage / "FIX-902.json"
            def write(path, payload, stamp):
                path.write_text(json.dumps(payload), encoding="utf-8")
                os.utime(path, ns=(stamp, stamp))
            def analyze():
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(tp.run_cli_analysis(tracker, g, g / "evidence-log.md"), 0)
                return output.getvalue()
            stamp = max(triage.stat().st_mtime_ns, tracker.stat().st_mtime_ns) + 4_000_000_000
            write(record, {"task_id": "FIX-902", "depends_on": ["FIX-901"]}, stamp)
            write(runtime, {"flow_units": []}, stamp)
            first = analyze()
            self.assertIn("blocked_by=[FIX-901]", first)
            self.assertIn("没有结构化来源的任务行：3", first)
            self.assertIn("复用上次分析", analyze())
            units = [{"flow_unit_id": "third", "task_id": "FIX-903", "dependencies": ["FIX-902"]}]
            write(runtime, {"flow_units": units}, stamp + 4_000_000_000)
            second = analyze()
            self.assertNotIn("复用上次分析", second)
            self.assertIn("blocked_by=[FIX-902]", second)
            write(record, {"task_id": "FIX-902", "depends_on": []}, stamp + 8_000_000_000)
            third = analyze()
            self.assertNotIn("复用上次分析", third)
            self.assertNotIn("blocked_by=[FIX-901]", third)
            self.assertIn("没有结构化来源的任务行：2", third)
            # A malformed sibling must not discard readable records or units.
            bad = triage / "FIX-904.json"
            bad.write_text("{", encoding="utf-8")
            os.utime(triage, ns=(stamp + 12_000_000_000,) * 2)
            degraded = analyze()
            self.assertIn("WARN", degraded)
            self.assertIn(bad.name, degraded)
            self.assertIn("blocked_by=[FIX-902]", degraded)
            runtime.write_text("[]", encoding="utf-8")
            write(record, {"task_id": "FIX-902", "depends_on": ["FIX-901"]}, stamp + 16_000_000_000)
            damaged = analyze()
            self.assertIn("flow-unit-runtime.json", damaged)
            self.assertIn("WARN", damaged)
            self.assertIn("blocked_by=[FIX-901]", damaged)

    def test_sibling_steps_do_not_turn_into_a_task_self_cycle(self):
        text = table(SEVEN, ("P1", "FIX-901", "task", "source", "0.1.0", "accept", "⏳"))
        rows = tp.parse_task_dependencies(text)
        units = [{"flow_unit_id": "FIX-901", "task_id": "FIX-901", "dependencies": []},
                 {"flow_unit_id": "follow-up", "task_id": "FIX-901", "dependencies": ["FIX-901"]}]
        self.assertFalse(tp.compute_registered_task_report(rows, [], units).cycles)
        # A real self-dependency on the same unit must still surface as a cycle.
        units[1]["dependencies"] = ["follow-up"]
        self.assertTrue(tp.compute_registered_task_report(rows, [], units).cycles)
        self.assertTrue(tp.compute_registered_task_report(rows, [{"task_id": "FIX-901",
                                                                 "depends_on": ["FIX-901"]}], []).cycles)

    def test_source_unavailable_preserves_other_registered_edges(self):
        text = table(SEVEN, ("P1", "FIX-901", "a", "source", "0.1.0", "accept", "⏳"),
                     ("P1", "FIX-902", "b", "source", "0.1.0", "accept", "⏳"))
        rows = tp.parse_task_dependencies(text)
        with tempfile.TemporaryDirectory() as td:
            g = Path(td)
            (g / "flow-unit-runtime.json").write_text(json.dumps({"flow_units": [
                {"flow_unit_id":"next", "task_id":"FIX-902", "dependencies":["FIX-901"]}
            ]}), encoding="utf-8")
            records, units, warnings = tp.load_registered_dependency_sources(g)
            report = tp.compute_registered_task_report(rows, records, units, source_warnings=warnings)
            self.assertEqual(report.blocked[0].blocking_dependencies, ("FIX-901",))
            self.assertTrue(any("WARN" in warning and "change-triage" in warning for warning in warnings))
            self.assertEqual(report.no_dependency_source, 1)

    def test_registered_alias_with_trailing_dependency_status(self):
        units = [{"flow_unit_id": name, "task_id": "FIX-902", "dependencies": []}
                 for name in ("plain-owner", "qc.FIX-905", "FIX-901")]
        header = ("优先级", "ID", "事项", "依赖", "目标版本", "状态")
        for entry, expected in (("plain-owner✅", "FIX-902"), ("qc.FIX-905✅", "FIX-902"),
                                ("FIX-901✅", "FIX-901"), ("qc.FIX-905", "FIX-902"),
                                ("plain-owner⏸️", "FIX-902")):
            with self.subTest(entry=entry):
                text = table(header, ("P1", "FIX-901", "pending", "—", "0.1.2", "⏳"),
                             ("P1", "FIX-902", "owner", "—", "0.1.2", "⏳"),
                             ("P1", "FIX-905", "other", "—", "0.1.2", "✅"),
                             ("P1", "FIX-903", "consumer", entry, "0.1.2", "⏳"))
                report = tp.compute_registered_task_report(tp.parse_task_dependencies(text), [], units)
                self.assertEqual({row.task.task_id: row.blocking_dependencies for row in report.blocked},
                                 {"FIX-903": (expected,)})

    def test_confirmed_unit_self_reference_precedes_a_different_hot_task(self):
        rows = tp.parse_task_dependencies(table(
            SEVEN, ("P1", "FIX-907", "owner", "source", "0.1.2", "accept", "⏳"),
            ("P1", "FIX-908", "other", "source", "0.1.2", "accept", "✅"),
            ("P1", "FIX-909", "consumer", "source", "0.1.2", "accept", "⏳")))
        # An existing runtime can contain this self-edge even though a fresh intake refuses it.
        units = [{"flow_unit_id": "FIX-908", "task_id": "FIX-907", "dependencies": ["FIX-908"]},
                 {"flow_unit_id": "other", "task_id": "FIX-909", "dependencies": ["FIX-908"]},
                 {"flow_unit_id": "follow", "task_id": "FIX-907", "dependencies": ["FIX-908"]}]
        report = tp.compute_registered_task_report(rows, [], units)
        self.assertEqual({row.task.task_id: row.blocking_dependencies for row in report.blocked},
                         {"FIX-907": ("FIX-907",)})
        self.assertTrue(report.cycles)
        self.assertIn("FIX-909", [task.task_id for task in report.unblocked])
        # The sibling's ordinary reference still addresses the hot task, not its same-named unit.
        self.assertEqual(set(report.dependency_graph["FIX-907"]), {"FIX-907", "FIX-908"})

class NativeIntakeDependencySnapshotTests(unittest.TestCase):
    def test_snapshot_matches_priority_analysis_before_new_intake(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            gov = root / ".governance"
            records = gov / "change-triage"
            records.mkdir(parents=True)
            (gov / "archive").mkdir()
            (gov / "archive/index.md").write_text(
                "## Task 索引\n| FIX-777 | 已完成 |\n", encoding="utf-8")
            tracker = table(SEVEN, *(
                ("P1", f"FIX-{n}", "task", "mentions FIX-999", "0.1.0", "check", "⏳")
                for n in (901, 902, 903, 904)))
            tracker += "\n" + table(("优先级", "ID", "事项", "依赖", "状态"),
                                    ("P2", "FIX-905", "declared", "FIX-904", "⏳"))
            (gov / "plan-tracker.md").write_text(tracker, encoding="utf-8")
            (records / "FIX-902.json").write_text(json.dumps({
                "task_id": "FIX-902", "depends_on": ["FIX-901", "FIX-777", "unseen"],
                "demand_source": "active-defect", "files": ["src/same.py"],
            }), encoding="utf-8")
            (records / "unreadable.json").write_text("{", encoding="utf-8")
            (records / "invalid-owner.json").write_text(json.dumps({
                "task_id": ["FIX-903"], "depends_on": ["FIX-904"], "files": ["src/same.py"],
            }), encoding="utf-8")
            subprocess.run(["git", "init", "-q", str(root)], env=clean_git_env(),
                           check=True, capture_output=True)

            def cli(*args):
                return subprocess.run(
                    [sys.executable, "-I", "-B", "-X", "utf8",
                     str(Path(tp.__file__).with_name("verify_workflow.py")),
                     "--project-root", str(root), *args], cwd=root, env=clean_git_env(),
                    capture_output=True, encoding="utf-8", check=True, timeout=60).stdout

            def priority_report():
                cli("task-priority-analysis", "--force")
                return json.loads((gov / "tpa-last-run.json").read_text(encoding="utf-8"))["report_text"]

            cli("loop", "start", "--unit", "FIX-901", "--tier", "inner",
                "--goal", "Track prerequisite", "--acceptance", "Prerequisite is tracked")
            cli("loop", "start", "--unit", "phase.worker", "--task", "FIX-903",
                "--tier", "inner", "--depends-on", "FIX-901",
                "--goal", "Track dependency", "--acceptance", "Dependency is tracked")
            before = priority_report()
            cli("change-triage", "--task", "FIX-904", "--title", "Track proposed work",
                "--priority", "P1", "--files", "src/same.py", "--reason", "Inspect source",
                "--acceptance", "Source is inspected", "--demand-source", "machine-signal",
                "--version", "未规划版本", "--depends-on", "FIX-901")
            saved = json.loads((records / "FIX-904.json").read_text(encoding="utf-8"))
            snapshot = saved["snapshot"]
            self.assertEqual(snapshot["report_text"], before)
            report = snapshot["report_json"]
            self.assertEqual({row["task_id"]: set(row["blocking_dependencies"]) for row in report["blocked"]},
                             {"FIX-902": {"FIX-901", "unseen"}, "FIX-903": {"FIX-901"}, "FIX-905": {"FIX-904"}})
            self.assertEqual(report["no_dependency_source"], 1)
            self.assertTrue(any("unreadable.json" in warning for warning in report["dependency_warnings"]))
            self.assertTrue(any("invalid-owner.json" in warning for warning in report["dependency_warnings"]))
            self.assertEqual(saved["analysis"]["dependency"]["blocked_by"], ["FIX-901"])
            self.assertEqual([row["task_id"] for row in saved["analysis"]["conflicts"]], ["FIX-902"])
            after = priority_report()
            self.assertNotEqual(after, before)
            self.assertIn("没有结构化来源的任务行：0", after)
            self.assertEqual(json.loads((records / "FIX-904.json").read_text(encoding="utf-8"))["snapshot"], snapshot)

    def test_new_declaration_cycle_uses_the_same_unit_owner_as_the_report(self):
        from change_triage import run_dependency_analysis

        text = table(("优先级", "ID", "事项", "依赖", "状态"),
                     ("P1", "FIX-901", "intake", "—", "⏳"),
                     ("P1", "FIX-902", "existing", "FIX-901", "⏳"))
        unit = {"flow_unit_id": "FIX-903", "task_id": "FIX-902", "dependencies": []}

        def analyze(tracker, units):
            return run_dependency_analysis(tracker, ["FIX-903"], "FIX-901",
                                           flow_units=units, unit_status={"FIX-903": "active"})

        by_owner = analyze(text, [unit])
        self.assertTrue(by_owner["new_task_cycle"])
        self.assertEqual(by_owner["blocked_by"], ["FIX-903"])
        # A real hot task of the same name takes precedence over the unit alias.
        collision = text + "| P1 | FIX-903 | independent task | — | ⏳ |\n"
        self.assertFalse(analyze(collision, [unit])["new_task_cycle"])

    def test_historical_completed_cell_satisfies_registered_and_new_dependencies(self):
        from change_triage import run_dependency_analysis

        text = table(("优先级", "ID", "事项", "依赖", "状态"),
                     ("P1", "DOC-101", "older task", "—", "已完成"),
                     ("P1", "FIX-901", "existing", "DOC-101", "⏳"),
                     ("P1", "FIX-902", "intake", "—", "⏳"))
        analysis = run_dependency_analysis(text, ["DOC-101"], "FIX-902")
        self.assertEqual(analysis["blocked_by"], [])
        report = analysis["snapshot"]["report_json"]
        self.assertIn("DOC-101", report["completed"])
        self.assertIn("FIX-901", report["unblocked"])

    def test_partly_unusable_file_lists_keep_dependency_edges_and_only_real_paths(self):
        import change_triage

        with tempfile.TemporaryDirectory() as temp:
            gov = Path(temp) / ".governance"
            directory = gov / "change-triage"
            directory.mkdir(parents=True)
            (gov / "flow-unit-runtime.json").write_text(json.dumps({"flow_units": []}), encoding="utf-8")
            samples = {
                "number": {"files": 7},
                "text": {"files": "src/test.py"},
                "mixed": {"files": ["src/test.py", 17]},
                "absent": {},
                "valid": {"files": ["src/test.py"], "status": {"unrelated": True}},
            }
            files_before = {}
            for index, (name, fields) in enumerate(samples.items(), start=902):
                path = directory / (name + ".json")
                path.write_text(json.dumps({"task_id": f"FIX-{index}", "depends_on": ["FIX-901"],
                                            **fields}), encoding="utf-8")
                files_before[path] = path.read_bytes()
            text = table(SEVEN, *(("P1", f"FIX-{n}", "task", "source", "0.1.0", "check", "⏳")
                                  for n in range(901, 907)))
            rows = tp.parse_task_dependencies(text)
            records, units, warnings = tp.load_registered_dependency_sources(gov)
            analysis = tp.compute_registered_task_report(rows, records, units, source_warnings=warnings)
            change_triage.run_triage(task_id="FIX-907", priority="P2", target_version="未规划版本",
                                    depends_on=[], files=["src/test.py", "s", "17"],
                                    plan_tracker_text=text, governance_dir=gov, flow_units=[])
            receipt = json.loads((directory / "FIX-907.json").read_bytes())
            saved = receipt["snapshot"]["report_json"]
            conflicts = {item["task_id"]: item["files"] for item in receipt["analysis"]["conflicts"]}
            self.assertEqual(conflicts, {"FIX-904": ["src/test.py"], "FIX-906": ["src/test.py"]})
            self.assertEqual({r["task_id"]: r["blocking_dependencies"] for r in saved["blocked"]},
                             {f"FIX-{n}": ["FIX-901"] for n in range(902, 907)})
            saved_warnings = saved["dependency_warnings"]
            self.assertEqual(saved_warnings, list(analysis.dependency_warnings))
            for filename in ("number.json", "text.json", "mixed.json"):
                self.assertTrue(any(filename in warning and "files" in warning for warning in saved_warnings))
            self.assertFalse(any("absent.json" in w or "valid.json" in w for w in saved_warnings))
            self.assertEqual({p: p.read_bytes() for p in files_before}, files_before)

    def test_intake_reuses_injected_records_for_dependencies_and_conflicts(self):
        import change_triage

        with tempfile.TemporaryDirectory() as temp:
            gov = Path(temp) / ".governance"
            records = gov / "change-triage"
            records.mkdir(parents=True)
            (records / "FIX-902.json").write_text(json.dumps({
                "task_id": "FIX-902", "depends_on": [], "files": [],
            }), encoding="utf-8")
            text = table(SEVEN, *(("P1", f"FIX-{n}", "task", "source", "0.1.0", "check", "⏳")
                                  for n in (901, 902)))
            injected = [{"task_id": "FIX-902", "depends_on": ["FIX-901"], "files": ["src/same.py"]}]
            summary = change_triage.run_triage(
                task_id="FIX-907", priority="P2", target_version="未规划版本", depends_on=[],
                files=["src/same.py"], plan_tracker_text=text, governance_dir=gov,
                existing_records=injected, flow_units=[])
            self.assertNotIn("error", summary)
            saved = json.loads((records / "FIX-907.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["snapshot"]["report_json"]["blocked"], [
                {"task_id": "FIX-902", "blocking_dependencies": ["FIX-901"]}])
            self.assertEqual([c["task_id"] for c in saved["analysis"]["conflicts"]], ["FIX-902"])
