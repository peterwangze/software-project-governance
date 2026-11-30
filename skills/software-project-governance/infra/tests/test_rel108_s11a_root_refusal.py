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


if __name__ == "__main__":
    unittest.main()
