"""REL-108 S11a (FIX-602): root-resolution notes on writer refusals.

Every refusal produced by the two governance-file read exits must name the
root it resolved (``--project-root`` or the cwd's absolute path) and the
remedy, so the wrong-root misuse is diagnosable from the payload alone:

  - ``_read_bytes`` (locks-extend / locks-release / locks-amend /
    evidence-append / decision-append reads);
  - ``_append_context``'s "does not exist" (evidence-append /
    decision-append on a wrong root never reach ``_read_bytes``).

If the hint is unavailable (``_root_hint`` returns ``None``) or raises,
both exits keep the old payload unchanged (``HintRobustnessTests``).

Cases A1-A7/A9 follow the architect r3 S11a order (A8 is the untouched
existing suite). Paths outside a ``.governance`` directory keep the old
message verbatim (A7). Every ``os.chdir`` restores the cwd through an
``addCleanup`` registered BEFORE the switch: a mid-setUp failure must not
leave the test process (or ``_TargetLock``) in a temp directory.

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_rel108_s11a_root_refusal.py -v
"""

import io
import json
import os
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

import governance_store as gs  # noqa: E402
import resolve_entry  # noqa: E402

ROOT_REMEDY = "从用户项目根运行，或传 --project-root <项目根>"
FAMILY_REMEDY = ("按 `cause` 修正后重试；锁竞争与限流可原操作重试"
                 "（同一 operation id 会重放）")
PLUGIN_SENTENCE = "当前目录是插件目录，不是项目根"
EVIDENCE_DESCRIPTION = "REL-108 S11a 根解析报错说明的占位描述文本"


def _restore_cwd(origin):
    os.chdir(origin)


def _remove_temp_dirs(paths):
    for path in paths:
        shutil.rmtree(path, ignore_errors=True)


class RootRefusalTestCase(unittest.TestCase):
    """Temp dirs under %TEMP%; cwd restore registered before any switch."""

    def setUp(self):
        self._origin = os.getcwd()
        self._temp_dirs = []
        # Registered in this order so cleanups run cwd-restore FIRST, then
        # rmtree (Windows cannot remove a directory that is the cwd).
        self.addCleanup(_remove_temp_dirs, self._temp_dirs)
        self.addCleanup(_restore_cwd, self._origin)
        self.tmp = self.temp_dir()

    def temp_dir(self, prefix="rel108-s11a-"):
        path = Path(tempfile.mkdtemp(prefix=prefix))
        self._temp_dirs.append(path)
        return path

    def run_cli(self, argv):
        out = io.StringIO()
        with mock.patch.object(gs.sys, "stdout", out):
            code = gs.main(argv)
        return code, json.loads(out.getvalue())


class RootRefusalTests(RootRefusalTestCase):
    """A1-A5, A7, A9: the ``_read_bytes`` refusal face."""

    def test_explicit_root_named(self):
        # A1: --project-root names the root even when cwd is elsewhere.
        os.chdir(str(self.temp_dir("rel108-s11a-cwd-")))
        code, payload = self.run_cli(
            ["--project-root", str(self.tmp),
             "locks-release", "--task", "FIX-1"])
        self.assertEqual(code, 2)
        self.assertEqual(payload["code"], "manual_intervention")
        self.assertEqual(payload["details"]["root"],
                         os.path.abspath(self.tmp))
        self.assertEqual(payload["details"]["root_source"], "project_root")
        self.assertIn(str(self.tmp), payload["detail"])

    def test_default_root_is_cwd(self):
        # A2: no --project-root -> the cwd's absolute path is the root.
        os.chdir(str(self.tmp))
        code, payload = self.run_cli(["locks-release", "--task", "FIX-1"])
        self.assertEqual(code, 2)
        self.assertEqual(payload["details"]["root"],
                         os.path.abspath(self.tmp))
        self.assertEqual(payload["details"]["root_source"], "cwd")
        self.assertIn("按当前目录", payload["detail"])

    def test_plugin_directory_sentence(self):
        # A3: cwd inside the plugin's own tree gets the "not the project
        # root" sentence (the consumer-project misuse).
        plugin_home = self.temp_dir("rel108-s11a-plugin-")
        (plugin_home / "infra").mkdir()
        os.chdir(str(plugin_home / "infra"))
        with mock.patch.object(resolve_entry, "PLUGIN_HOME", plugin_home):
            code, payload = self.run_cli(
                ["locks-release", "--task", "FIX-1"])
        self.assertEqual(code, 2)
        self.assertIn(PLUGIN_SENTENCE, payload["detail"])

    def test_remedy_and_code_unchanged(self):
        # A4: same family refusal (code/disposition/exit 2, old opening)
        # plus the executable remedy, in both ``remedy`` and ``detail``.
        os.chdir(str(self.temp_dir("rel108-s11a-cwd-")))
        code, payload = self.run_cli(
            ["--project-root", str(self.tmp),
             "locks-release", "--task", "FIX-1"])
        self.assertEqual(code, 2)
        self.assertEqual(payload["disposition"], "manual")
        self.assertEqual(payload["remedy"], ROOT_REMEDY)
        self.assertIn(ROOT_REMEDY, payload["detail"])
        locks_path = self.tmp / ".governance" / "agent-locks.json"
        try:
            locks_path.read_bytes()
        except OSError as exc:
            expected = f"cannot read {locks_path}: {exc}"
        else:  # pragma: no cover - the file must not exist
            self.fail(f"{locks_path} unexpectedly exists")
        expected += (
            f" — 治理目录按当前目录（或按 --project-root）解析："
            f"{os.path.abspath(self.tmp)}"
            f"（{os.path.abspath(self.tmp / '.governance')}）"
            f"；补救：{ROOT_REMEDY}")
        self.assertEqual(payload["detail"], expected)

    def test_no_plugin_sentence_outside_plugin(self):
        # A5: cwd outside the plugin tree never gets the sentence.
        os.chdir(str(self.temp_dir("rel108-s11a-cwd-")))
        plugin_home = self.temp_dir("rel108-s11a-plugin-")
        with mock.patch.object(resolve_entry, "PLUGIN_HOME", plugin_home):
            code, payload = self.run_cli(
                ["--project-root", str(self.tmp),
                 "locks-release", "--task", "FIX-1"])
        self.assertEqual(code, 2)
        self.assertNotIn(PLUGIN_SENTENCE, payload["detail"])

    def test_non_governance_path_keeps_old_message(self):
        # A7: a library caller's own locks_path outside .governance keeps
        # the old message verbatim and gets no root details.
        other = self.tmp / "other.json"
        try:
            other.read_bytes()
        except OSError as exc:
            expected = f"cannot read {other}: {exc}"
        else:  # pragma: no cover - the file must not exist
            self.fail(f"{other} unexpectedly exists")
        with self.assertRaises(gs.StoreError) as ctx:
            gs.locks_load(governance_dir=self.tmp, locks_path=other)
        payload = ctx.exception.payload
        self.assertEqual(payload["detail"], expected)
        self.assertNotIn("details", payload)

    def test_relative_project_root_reported_absolute(self):
        # A9: a relative --project-root is reported as an absolute root.
        os.chdir(str(self.tmp))
        code, payload = self.run_cli(
            ["--project-root", "sub", "locks-release", "--task", "FIX-1"])
        self.assertEqual(code, 2)
        expected_root = os.path.abspath(self.tmp / "sub")
        self.assertEqual(payload["details"]["root"], expected_root)
        self.assertEqual(payload["details"]["root_source"], "project_root")
        self.assertIn(expected_root, payload["detail"])

    def test_plugin_home_import_failure_drops_sentence(self):
        # CR0-03(a): a failed PLUGIN_HOME import counts as "not in the
        # plugin tree" and never breaks the hint.
        with mock.patch.dict(sys.modules, {"resolve_entry": None}):
            hint = gs._root_hint(
                self.tmp / ".governance" / "agent-locks.json")
        self.assertNotIn(PLUGIN_SENTENCE, hint["detail"])
        self.assertTrue(hint["detail"].endswith("；补救：" + ROOT_REMEDY))
        self.assertEqual(hint["remedy"], ROOT_REMEDY)
        self.assertEqual(hint["details"]["root"], os.path.abspath(self.tmp))


class AppendRefusalTests(RootRefusalTestCase):
    """A6: the ``_append_context`` "does not exist" face."""

    def test_evidence_append_does_not_exist_names_root(self):
        os.chdir(str(self.temp_dir("rel108-s11a-cwd-")))
        code, payload = self.run_cli([
            "--project-root", str(self.tmp),
            "evidence-append",
            "--task", "FIX-1",
            "--type", "产品代码",
            "--description", EVIDENCE_DESCRIPTION,
            "--basis", "事实依据：根解析拒绝的回归钉",
            "--artifacts", "test_rel108_s11a_root_refusal.py",
        ])
        self.assertEqual(code, 2)
        target = self.tmp / ".governance" / "evidence-log.md"
        old_opening = (
            f"{target} does not exist — governance hot files are created by "
            f"governance init, never by an append")
        self.assertEqual(payload["code"], "manual_intervention")
        self.assertTrue(payload["detail"].startswith(old_opening))
        self.assertEqual(payload["details"]["root"],
                         os.path.abspath(self.tmp))
        self.assertEqual(payload["details"]["root_source"], "project_root")
        self.assertEqual(payload["remedy"], ROOT_REMEDY)

    def test_decision_append_does_not_exist_names_root(self):
        os.chdir(str(self.temp_dir("rel108-s11a-cwd-")))
        code, payload = self.run_cli([
            "--project-root", str(self.tmp),
            "decision-append",
            "--decider", "Coordinator",
            "--content", "根解析拒绝的回归钉",
        ])
        self.assertEqual(code, 2)
        target = self.tmp / ".governance" / "decision-log.md"
        old_opening = (
            f"{target} does not exist — governance hot files are created by "
            f"governance init, never by an append")
        self.assertEqual(payload["code"], "manual_intervention")
        self.assertTrue(payload["detail"].startswith(old_opening))
        self.assertEqual(payload["details"]["root"],
                         os.path.abspath(self.tmp))
        self.assertEqual(payload["details"]["root_source"], "project_root")
        self.assertEqual(payload["remedy"], ROOT_REMEDY)

    def test_non_governance_dir_keeps_old_message(self):
        # CR0-03(b): the append exit outside a .governance directory keeps
        # the old message verbatim and gets no root details.
        target = self.tmp / "other" / "evidence-log.md"
        with self.assertRaises(gs.StoreError) as ctx:
            gs._append_context(self.tmp / "other", None, "evidence-log.md")
        payload = ctx.exception.payload
        self.assertEqual(
            payload["detail"],
            f"{target} does not exist — governance hot files are created by "
            f"governance init, never by an append")
        self.assertNotIn("details", payload)


class HintRobustnessTests(RootRefusalTestCase):
    """CR0-01: the root hint never breaks the refusal it annotates."""

    def test_unavailable_cwd_keeps_refusal_without_hint(self):
        # os.getcwd() raising (deleted/unavailable cwd) must leave the
        # payload untouched instead of escaping as a bare exception.
        path = self.tmp / ".governance" / "agent-locks.json"
        payload = {"code": "manual_intervention", "detail": "cannot read x"}
        with mock.patch.object(
                os, "getcwd",
                side_effect=FileNotFoundError(2, "No such file or directory")):
            returned = gs._apply_root_hint(payload, path)
        self.assertEqual(returned, payload)
        self.assertNotIn("details", returned)
        self.assertNotIn("remedy", returned)

    def test_hint_error_keeps_read_refusal(self):
        # A raising hint keeps the pre-slice read refusal verbatim.
        locks_path = self.tmp / ".governance" / "agent-locks.json"
        os.chdir(str(self.temp_dir("rel108-s11a-cwd-")))
        with mock.patch.object(
                gs, "_root_hint", side_effect=RuntimeError("boom")):
            code, payload = self.run_cli(
                ["--project-root", str(self.tmp),
                 "locks-release", "--task", "FIX-1"])
        try:
            locks_path.read_bytes()
        except OSError as exc:
            old_detail = f"cannot read {locks_path}: {exc}"
        else:  # pragma: no cover - the file must not exist
            self.fail(f"{locks_path} unexpectedly exists")
        self.assertEqual(code, 2)
        self.assertEqual(payload["code"], "manual_intervention")
        self.assertEqual(payload["disposition"], "manual")
        self.assertEqual(payload["detail"], old_detail)
        self.assertEqual(payload["details"], {})
        self.assertEqual(payload["remedy"], FAMILY_REMEDY)
        self.assertNotIn(ROOT_REMEDY, payload["detail"])

    def test_hint_error_keeps_append_refusal(self):
        # A raising hint keeps the pre-slice append refusal verbatim.
        os.chdir(str(self.temp_dir("rel108-s11a-cwd-")))
        with mock.patch.object(
                gs, "_root_hint", side_effect=RuntimeError("boom")):
            code, payload = self.run_cli([
                "--project-root", str(self.tmp),
                "evidence-append",
                "--task", "FIX-1",
                "--type", "产品代码",
                "--description", EVIDENCE_DESCRIPTION,
                "--basis", "事实依据：根解析拒绝的回归钉",
                "--artifacts", "test_rel108_s11a_root_refusal.py",
            ])
        target = self.tmp / ".governance" / "evidence-log.md"
        old_opening = (
            f"{target} does not exist — governance hot files are created by "
            f"governance init, never by an append")
        self.assertEqual(code, 2)
        self.assertEqual(payload["detail"], old_opening)
        self.assertEqual(payload["details"], {})
        self.assertNotIn(ROOT_REMEDY, payload["detail"])


class MissingHotFileRemedyTests(RootRefusalTestCase):
    """Existing projects and missing roots have different recovery paths."""

    def assert_missing_hot_file(self, filename, arguments, remedy):
        governance_dir = self.tmp / ".governance"
        governance_dir.mkdir()
        marker = governance_dir / "untouched.txt"
        marker.write_bytes(b"existing project metadata")
        os.chdir(self.temp_dir("rel108-s11a-cwd-"))

        code, payload = self.run_cli(["--project-root", str(self.tmp), *arguments])

        self.assertEqual(sorted(governance_dir.iterdir()), [marker])
        self.assertEqual(marker.read_bytes(), b"existing project metadata")
        self.assertEqual(code, 2)
        self.assertEqual(payload["code"], "manual_intervention")
        self.assertEqual(payload["disposition"], "manual")
        self.assertEqual(payload["details"],
                         {"root": os.path.abspath(self.tmp), "root_source": "project_root"})
        self.assertIn(str(governance_dir / filename), payload["detail"])
        self.assertEqual(payload["cause"], payload["detail"])
        self.assertEqual(payload["remedy"], remedy)
        self.assertTrue(payload["detail"].endswith("；补救：" + remedy))

    def test_existing_project_missing_locks_has_first_dispatch_remedy(self):
        self.assert_missing_hot_file(
            "agent-locks.json", ["locks-release", "--task", "FIX-1"],
            "缺少 .governance/agent-locks.json。首次实际派工时由 agent-locks-acquire 创建锁表。"
            "若此前已有锁记录，请先从可核对的备份恢复。",
        )

    def test_existing_project_missing_evidence_has_its_template_remedy(self):
        self.assert_missing_hot_file(
            "evidence-log.md",
            ["evidence-append", "--task", "FIX-1", "--type", "产品代码",
             "--description", EVIDENCE_DESCRIPTION, "--basis", "记录根目录诊断复验的事实依据",
             "--artifacts", "src.txt"],
            "缺少 .governance/evidence-log.md。已有证据记录请先从项目历史或备份恢复。"
            "首次接入可按 /governance 初始化规程，从 core/templates/evidence-log.md 补齐此文件。",
        )

    def test_existing_project_missing_decisions_has_its_template_remedy(self):
        self.assert_missing_hot_file(
            "decision-log.md", ["decision-append", "--decider", "Coordinator", "--content", "确认治理入口"],
            "缺少 .governance/decision-log.md。已有决策记录请先从项目历史或备份恢复。"
            "首次接入可按 /governance 初始化规程，从 core/templates/decision-log.md 补齐此文件。",
        )



class HotFileRecoveryBoundaryTests(RootRefusalTestCase):
    commands = {
        "agent-locks.json": ["locks-release", "--task", "FIX-1"],
        "evidence-log.md": [
            "evidence-append", "--task", "FIX-1", "--type", "产品代码",
            "--description", "目标对齐：在隔离项目中验证治理台账的缺失诊断及恢复命令，"
            "确认现有项目的证据、决策记录和真实派工记录能够继续按原流程读取。"
            "用户影响：获得=自动生效；感知=错误定位更精确；体验变化=正向；迁移指南=不需要。",
            "--basis", "临时目录中的原生回归验证", "--artifacts", "src.txt",
        ],
        "decision-log.md": ["decision-append", "--decider", "Coordinator", "--content", "核对治理入口"],
    }

    def assert_default_refusal(self, arguments, root_source):
        code, payload = self.run_cli(arguments)
        self.assertEqual(code, 2)
        self.assertEqual((payload["code"], payload["disposition"]),
                         ("manual_intervention", "manual"))
        self.assertEqual(payload["details"]["root_source"], root_source)
        self.assertEqual(payload["remedy"], ROOT_REMEDY)
        self.assertEqual(payload["cause"], payload["detail"])
        self.assertTrue(payload["detail"].endswith("；补救：" + ROOT_REMEDY))

    def test_all_commands_keep_wrong_root_refusal_without_writes(self):
        outside = self.temp_dir("rel108-s11a-cwd-")
        for filename, arguments in self.commands.items():
            for explicit in (False, True):
                with self.subTest(filename=filename, explicit=explicit):
                    project = self.temp_dir()
                    os.chdir(outside if explicit else project)
                    prefix = ["--project-root", str(project)] if explicit else []
                    self.assert_default_refusal([*prefix, *arguments], "project_root" if explicit else "cwd")
                    self.assertEqual(list(project.iterdir()), [])
        self.assertEqual(list(outside.iterdir()), [])

    def test_existing_directory_entries_are_not_missing_files(self):
        for filename, arguments in self.commands.items():
            with self.subTest(filename=filename):
                project = self.temp_dir()
                target = project / ".governance" / filename
                target.mkdir(parents=True)
                marker = target / "keep.txt"
                marker.write_bytes(b"do not replace this directory")
                self.assert_default_refusal(["--project-root", str(project), *arguments], "project_root")
                self.assertEqual(marker.read_bytes(), b"do not replace this directory")

    def test_dangling_and_circular_links_keep_existing_refusal(self):
        for filename, arguments in self.commands.items():
            for circular in (False, True):
                with self.subTest(filename=filename, circular=circular):
                    project = self.temp_dir()
                    target = project / ".governance" / filename
                    target.parent.mkdir()
                    link_to = target if circular else project / "does-not-exist"
                    argv = ["--project-root", str(project), *arguments]
                    try:
                        target.symlink_to(link_to)
                    except OSError as exc:
                        if getattr(exc, "winerror", None) != 1314:
                            raise
                        # Where the host forbids creating a link, preserve
                        # the dangling entry's metadata at the lstat boundary.
                        original_lstat = Path.lstat
                        existing_entry = os.stat_result((stat.S_IFLNK | 0o777, 0, 0, 1, 0, 0, 0, 0, 0, 0))

                        def link_metadata(path):
                            return existing_entry if path == target else original_lstat(path)

                        with mock.patch.object(Path, "lstat", link_metadata):
                            self.assert_default_refusal(argv, "project_root")
                    else:
                        self.assert_default_refusal(argv, "project_root")
                        self.assertEqual(target.readlink(), link_to)

    def test_templates_support_dry_run_without_overwriting_existing_data(self):
        governance_dir = self.tmp / ".governance"
        governance_dir.mkdir()
        for filename in ("evidence-log.md", "decision-log.md"):
            with self.subTest(filename=filename):
                target = governance_dir / filename
                template = _INFRA_DIR.parent / "core" / "templates" / filename
                shutil.copyfile(template, target)
                snapshot = {p.name: p.read_bytes() for p in governance_dir.iterdir()}
                code, payload = self.run_cli(
                    ["--project-root", str(self.tmp), *self.commands[filename], "--dry-run"])
                self.assertEqual((code, payload["code"]), (0, "ok"), payload)
                self.assertEqual({p.name: p.read_bytes() for p in governance_dir.iterdir()}, snapshot)

    def test_first_lock_is_created_by_dispatch_and_can_be_released(self):
        governance_dir = self.tmp / ".governance"
        governance_dir.mkdir()
        (self.tmp / "src.txt").write_bytes(b"existing dispatch target")
        target = governance_dir / "agent-locks.json"
        proc = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(_INFRA_DIR / "verify_workflow.py"),
             "--project-root", str(self.tmp), "agent-locks-acquire", "--task", "FIX-1", "--files", "src.txt"],
            cwd=self.tmp, capture_output=True, timeout=60)
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
        self.assertEqual(json.loads(target.read_bytes())["file_locks"]["src.txt"]["locked_by"], "FIX-1")
        code, payload = self.run_cli(
            ["--project-root", str(self.tmp), *self.commands["agent-locks.json"]])
        self.assertEqual((code, payload["code"]), (0, "ok"), payload)
        self.assertNotIn("src.txt", json.loads(target.read_bytes())["file_locks"])

    def test_json_authority_can_dry_run_without_markdown_projection(self):
        from tests.test_decision_migration import MigrationWorld

        world = MigrationWorld(self.tmp)
        world.cutover()
        target = world.gov / "decision-log.md"
        target.rename(self.tmp / "preserved-decision-log.md")
        before = {p.relative_to(self.tmp): p.read_bytes() for p in self.tmp.rglob("*") if p.is_file()}

        code, payload = self.run_cli(
            ["--project-root", str(self.tmp), *self.commands["decision-log.md"], "--dry-run"])

        self.assertEqual((code, payload["code"]), (0, "ok"), payload)
        self.assertEqual(world.authority()["state"], "JSON_ACTIVE")
        self.assertFalse(target.exists())
        self.assertEqual({p.relative_to(self.tmp): p.read_bytes() for p in self.tmp.rglob("*") if p.is_file()}, before)



if __name__ == "__main__":
    unittest.main()
