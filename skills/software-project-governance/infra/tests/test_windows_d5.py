"""D5 Windows CI slice tests (discovered by the test_windows_*.py rule).

Cross-platform runnable; exercises the FEAT-151 rule-card projection
generator on the file layout Windows authors actually produce: CRLF rule
cards and targets, a repo root addressed with back-ticks and drive letters,
and the CLI launched from an unrelated working directory. Everything runs on
temporary directories; the real repository is only read.

Run:
    python -m unittest test_windows_d5 -v
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
_REPO_ROOT = _INFRA_DIR.parents[2]
for _entry in (str(_HERE), str(_INFRA_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import sync_rule_projection as srp  # noqa: E402

_CARD = (
    "# 卡片\n"
    "\n"
    "<!-- spg-rule:rules -->\n"
    "- **不直接修改产品代码**：代码留给 Developer。\n"
    "- **任务通过 Agent 工具 spawn 角色 agent 执行**。\n"
    "<!-- /spg-rule -->\n"
)
_SKILL_REL = "skills/software-project-governance/SKILL.md"
_MANIFEST = {
    "schema_version": 1,
    "projections": [
        {"id": "skill/rules", "target": _SKILL_REL, "card": "card", "anchor": "rules"},
    ],
}


def _write(path: Path, text: str, *, newline: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline=newline) as handle:
        handle.write(text)


def _crlf_repo(root: Path, *, slot_body: str) -> Path:
    """A CRLF repository with one card, one manifest and one drifted slot."""
    rules = root / srp.RULES_DIR
    _write(rules / "card.md", _CARD, newline="\r\n")
    _write(rules / "projections.json", json.dumps(_MANIFEST, ensure_ascii=False) + "\n", newline="\r\n")
    slot = (f"<!-- spg-projected:card/rules -->\r\n{slot_body}<!-- /spg-projection -->\r\n")
    skill = root / _SKILL_REL
    _write(skill, "# 入口\r\n\r\n## 铁律\r\n\r\n" + slot, newline="")
    return skill


class WindowsRuleProjectionTests(unittest.TestCase):

    def test_crlf_card_projected_into_crlf_target_round_trips_without_eol_mixing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = _crlf_repo(root, slot_body="过时的一行。\r\n")
            result = srp.apply_rule_projection(root, sync_entries=False)
            self.assertEqual(result["issues"], [])
            self.assertEqual(result["applied"], [_SKILL_REL])
            raw = skill.read_bytes()
            self.assertNotIn(b"\n", raw.replace(b"\r\n", b""), "mixed EOL after apply")
            self.assertIn("- **任务通过 Agent 工具 spawn 角色 agent 执行**。\r\n".encode("utf-8"), raw)
            self.assertEqual(srp.check_rule_projection(root)["issues"], [])
            # Second apply is a no-op (idempotent) and still CRLF-clean.
            again = srp.apply_rule_projection(root, sync_entries=False)
            self.assertEqual(again["applied"], [])
            self.assertEqual(skill.read_bytes(), raw)

    def test_lf_card_projected_into_crlf_target_adopts_the_target_eol(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rules = root / srp.RULES_DIR
            _write(rules / "card.md", _CARD, newline="\n")
            _write(rules / "projections.json", json.dumps(_MANIFEST, ensure_ascii=False) + "\n", newline="\n")
            slot = "<!-- spg-projected:card/rules -->\r\n过时。\r\n<!-- /spg-projection -->\r\n"
            skill = root / _SKILL_REL
            _write(skill, "# 入口\r\n\r\n" + slot, newline="")
            srp.apply_rule_projection(root, sync_entries=False)
            raw = skill.read_bytes()
            self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
            self.assertEqual(srp.check_rule_projection(root)["issues"], [])

    def test_drift_on_crlf_targets_is_detected_not_masked_by_eol_normalization(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _crlf_repo(root, slot_body="- **任务通过 Agent 工具 spawn 角色 agent 执行**。\r\n")
            result = srp.check_rule_projection(root)
            self.assertEqual(len(result["issues"]), 1, result["issues"])
            self.assertIn("drift", result["issues"][0])
            self.assertIn("line 1", result["issues"][0])

    def test_hand_copy_inside_a_crlf_target_is_reported_with_a_line_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            blocks = srp.parse_card(_CARD)
            skill = _crlf_repo(root, slot_body=blocks["rules"].replace("\n", "\r\n"))
            _write(skill, skill.read_text(encoding="utf-8")
                   + "\r\n- **任务通过 Agent 工具 spawn 角色 agent 执行**。\r\n", newline="")
            result = srp.check_rule_projection(root)
            self.assertTrue(any("hand copy" in issue and "line 10" in issue for issue in result["issues"]),
                            result["issues"])

    def test_hand_copy_in_a_crlf_reference_outside_every_target_is_reported(self):
        # Review R0 P1-1 / P2-2: the E2 scan covers the product tree, not
        # only the manifest targets — CRLF reference files included.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _crlf_repo(root, slot_body="过时。\r\n")
            reference = root / "skills/software-project-governance/references/notes.md"
            _write(reference, "# 笔记\r\n\r\n- **任务通过 Agent 工具 spawn 角色 agent 执行**。\r\n", newline="")
            result = srp.check_rule_projection(root)
            self.assertEqual(len(result["hand_copies"]), 1, result["issues"])
            self.assertIn("references/notes.md", result["hand_copies"][0])
            self.assertIn("line 3", result["hand_copies"][0])
            self.assertEqual(result["scanned_files"], 2)

    def test_cli_runs_under_python_I_from_an_unrelated_cwd_with_a_windows_style_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo with space"
            _crlf_repo(root, slot_body="过时。\r\n")
            unrelated = base / "unrelated"
            unrelated.mkdir()
            windows_root = str(root)
            if os.name == "nt":
                # Drive-letter + backslash form; the generator must not care.
                windows_root = os.path.normpath(windows_root)
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
            check = subprocess.run(
                [sys.executable, "-I", str(_INFRA_DIR / "sync_rule_projection.py"),
                 "--root", windows_root, "--format", "json", "--fail-on-issues"],
                cwd=str(unrelated), capture_output=True, text=True, encoding="utf-8",
                errors="replace", env=env, check=False)
            self.assertEqual(check.returncode, 1, check.stdout + check.stderr)
            self.assertFalse(json.loads(check.stdout)["ok"])
            write = subprocess.run(
                [sys.executable, "-I", str(_INFRA_DIR / "sync_rule_projection.py"),
                 "--root", windows_root, "--write", "--no-entry-sync", "--fail-on-issues"],
                cwd=str(unrelated), capture_output=True, text=True, encoding="utf-8",
                errors="replace", env=env, check=False)
            self.assertEqual(write.returncode, 0, write.stdout + write.stderr)
            self.assertIn("wrote", write.stdout)
            self.assertEqual(srp.check_rule_projection(root)["issues"], [])

    def test_real_repository_projection_is_green_on_this_platform(self):
        result = srp.check_rule_projection(_REPO_ROOT)
        self.assertEqual(result["issues"], [])
        self.assertGreaterEqual(result["projections_checked"], 10)


if __name__ == "__main__":
    unittest.main()
