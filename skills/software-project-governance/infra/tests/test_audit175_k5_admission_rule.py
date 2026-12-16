"""FIX-694: acceptance criteria state product-level done; technical linkage is not a user-authorized revision."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

INFRA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(INFRA))

import loop_alignment


def squashed(text):
    """Help output wraps long Chinese runs; compare without whitespace."""
    return "".join(text.split())


class AdmissionRuleTextTest(unittest.TestCase):
    """The admission rule lives in the same file as the fixed-command protection."""

    def setUp(self):
        self.lines = (INFRA.parent / "core" / "lifecycle.md").read_text(encoding="utf-8").splitlines()

    def line_with(self, needle):
        matches = [line for line in self.lines if needle in line]
        self.assertEqual(1, len(matches), f"expected one lifecycle line with {needle!r}")
        return matches[0]

    def test_intake_paragraph_states_the_product_level_rule(self):
        intake = self.line_with("2. `loop start --unit <id>")
        self.assertIn("判据文字只写产品级完成定义", intake)
        self.assertIn("文件、命令、路径这类技术细节不写进判据", intake)
        self.assertIn("用户明示为可见承诺的范围限制不属于技术细节，可留在判据", intake)
        self.assertIn("分不清时按 M5.3 问用户", intake)
        self.assertIn("与验收标准的拆分规则同口径", intake)
        self.assertIn("../references/interaction-boundary.md", intake)
        self.assertNotIn("K6", intake)

    def test_named_criteria_paragraph_narrows_technical_linkage(self):
        paragraph = self.line_with("具名多判据走成品路径")
        self.assertIn("需要联动文件或证据路径时", paragraph)
        self.assertIn("固定验收命令不在此列", paragraph)
        self.assertIn("第 45 行另建获授权单元", paragraph)
        self.assertIn("已受理的历史单元不追溯改写", paragraph)
        first_clause = paragraph.split("需要联动文件或证据路径时", 1)[1].split(
            "单元的固定验收命令不在此列", 1)[0]
        self.assertNotIn("命令", first_clause)
        self.assertNotIn("联动文件、命令或证据路径", "\n".join(self.lines))

    def test_the_referenced_fixed_command_protection_is_still_line_45(self):
        self.assertIn("固定验收命令需要变更时另建获授权单元", self.lines[44])


class AuthorityTextTest(unittest.TestCase):
    REQUIRED = (
        "技术决定", "decision-append", "task-row-update", "独立复核", "决定记录",
        "下一次状态迁移", "governance_id:", "决定记录本身即为留痕", "披露",
        "不改根契约", "补充取证入口或证据路径", "不改单元的固定验收命令",
        "core/lifecycle.md:45", "另建获授权单元", "不手工改行",
    )
    FORBIDDEN = ("补命令", "替换固定验收命令", "改写旧检查")

    def help_text(self, *command):
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", str(INFRA / "verify_workflow.py"), *command, "--help"],
            capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(0, proc.returncode, proc.stderr)
        return proc.stdout

    def assert_guidance(self, text):
        text = squashed(text)
        for fragment in self.REQUIRED:
            self.assertIn(squashed(fragment), text)
        for fragment in self.FORBIDDEN:
            self.assertNotIn(squashed(fragment), text)
        self.assertNotIn("随时", text)
        self.assertNotIn("单独补引用", text)

    def test_start_revise_and_change_triage_help_carry_the_technical_linkage_exit(self):
        for command in (("loop", "start"), ("loop", "revise"), ("change-triage",)):
            with self.subTest(command=command):
                self.assert_guidance(self.help_text(*command))

    def test_the_two_copies_are_identical_and_change_triage_embeds_the_exact_text(self):
        import workflow_cli_operations

        copy = workflow_cli_operations._TECHNICAL_LINKAGE_REMEDY
        self.assertEqual(loop_alignment.TECHNICAL_LINKAGE_REMEDY, copy)
        self.assertIn(squashed(copy), squashed(self.help_text("change-triage")))

    def test_unspecified_authority_message_lists_the_three_exits(self):
        message = loop_alignment.AUTHORITY_UNSPECIFIED_MESSAGE
        self.assertIn("re-intakewith--authority<name>", squashed(message))
        self.assertIn("reviseonlycounterevidenceundertheoriginalacceptance", squashed(message))
        self.assert_guidance(message)

    def test_authority_exit_remedy_lists_the_three_exits(self):
        remedy = loop_alignment.authority_exit_remedy("unit-x")
        text = squashed(remedy)
        self.assertIn("re-intakewithadesignatedauthority", text)
        self.assertIn("loopstart--unit<new>--authority<person>", text)
        self.assertIn("reviseonlycounterevidenceundertheoriginalacceptance", text)
        self.assertIn("looprevise--unitunit-x--evidence<revision-file>", text)
        self.assert_guidance(remedy)


class RevisionBoundaryTest(unittest.TestCase):
    """Root contract, revision kinds and the fixed acceptance command stay unchanged."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / ".governance").mkdir()

    def cli(self, *args, ok=True):
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", str(INFRA / "verify_workflow.py"),
             "--project-root", str(self.root), *args], cwd=self.root,
            env={**os.environ, "GIT_CONFIG_COUNT": "0"},
            capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(ok, proc.returncode == 0, f"exit {proc.returncode}\n{proc.stdout}{proc.stderr}")
        return json.loads(proc.stdout)

    def write(self, name, text):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def test_revision_schema_still_accepts_only_the_two_existing_kinds(self):
        base = dict(id="revision", unit="memo", base_revision=0, actor="actor",
                    reason="reason", criteria={"acceptance": "The memo total is observed"})
        self.assertTrue(loop_alignment._revision_shape(dict(base, kind="counterevidence")))
        self.assertTrue(loop_alignment._revision_shape(dict(base, kind="authorization")))
        self.assertFalse(loop_alignment._revision_shape(dict(base, kind="technical")))

    def test_loop_revise_rejects_the_unissued_technical_kind(self):
        self.cli("loop", "start", "--unit", "memo", "--tier", "middle",
                 "--goal", "Track the memo", "--acceptance", "The memo total is observed")
        # Extra fields stay in this shape: even if the kind whitelist were opened,
        # technical_scope/review_receipt are not accepted revision keys.
        event = dict(id="technical-linkage", kind="technical", unit="memo", base_revision=0,
                     actor="coordinator", reason="Add a linked file",
                     criteria={"acceptance": "The memo total is observed"},
                     technical_scope={"files": ["memo.md"]},
                     review_receipt={"reviewer": "Design Reviewer"})
        (self.root / "technical.json").write_text(json.dumps(event), encoding="utf-8")
        refused = self.cli("loop", "revise", "--unit", "memo", "--evidence", "technical.json", ok=False)
        self.assertIn("revision needs a scoped original statement", refused["error"])
        self.assertEqual(self.cli("loop", "status", "--unit", "memo", "--json")["root_contract"]["revision"], 0)

    def test_fixed_command_units_keep_the_authority_remedy_off_and_refuse_authorization(self):
        command = json.dumps([sys.executable, "-c", "print('ok')"])
        # Without a designated authority the remedy branch is the only one that can
        # append authority_exit_remedy; this half turns red if the fixed-command
        # guard in loop_workflow._existing_contract_remedy is removed.
        unowned = ("loop", "start", "--unit", "probe", "--tier", "inner",
                   "--goal", "Probe output", "--acceptance", "Output observed",
                   "--check-command", command, "--expect-output", "ok")
        self.cli(*unowned)
        changed = list(unowned)
        changed[changed.index("--acceptance") + 1] = "Changed acceptance"
        refusal = self.cli(*changed, ok=False)
        self.assertEqual(refusal["details"]["cause_key"], "different_contract")
        self.assertIn("loop revise", refusal["remedy"])
        self.assertNotIn("技术联动", refusal["remedy"])

        # A designated authority does not lift the fixed-command protection.
        authored = ("loop", "start", "--unit", "authored", "--tier", "inner",
                    "--goal", "Authored output", "--acceptance", "Output observed",
                    "--check-command", command, "--expect-output", "ok",
                    "--authority", "Alice")
        self.cli(*authored)
        quote = "Please change the acceptance."
        response_sha = self.write("reply.txt", quote)
        change = dict(id="change", kind="authorization", unit="authored", base_revision=0,
                      actor="Alice", reason="Change the acceptance",
                      criteria={"acceptance": "Changed acceptance"},
                      response=dict(message_id="m-1", source="reply.txt",
                                    sha256=response_sha, quote=quote))
        evidence_sha = self.write("change.json", json.dumps(change))
        self.write(".governance/decision-log.md",
                   f"| DEC-001 | 2026-12-16 | Alice | Approved {evidence_sha} | Verified request |\n")
        refused = self.cli("loop", "revise", "--unit", "authored", "--evidence", "change.json",
                           "--decision", "DEC-001", ok=False)
        self.assertIn("changing a fixed command requires a newly authorized unit", refused["error"])


if __name__ == "__main__":
    unittest.main()
