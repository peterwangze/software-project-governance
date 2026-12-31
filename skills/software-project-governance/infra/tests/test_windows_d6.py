"""D6 Windows CI slice tests (discovered by the test_windows_*.py rule).

Cross-platform runnable; exercises the FEAT-152 scenario-card generator and
the ``governance-card`` lookup on the file layout Windows authors actually
produce: CRLF authorities, a repo root addressed with back-ticks and drive
letters/spaces, the CLI launched from an unrelated working directory, and the
CRLF worst-case return budget. Everything runs on temporary directories; the
real repository is only read.

Run:
    python -m unittest test_windows_d6 -v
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

import governance_card as gc  # noqa: E402
import sync_scenario_cards as ssc  # noqa: E402

_BP = "skills/software-project-governance/references/behavior-protocol.md"
_AUTHORITY_CRLF = (
    "## M1. 预加载\r\n"
    "\r\n"
    "正文第一行。\r\n"
    "\r\n"
    "### M1.1 细则\r\n"
    "\r\n"
    "细则正文。\r\n"
)
_MANIFEST = {
    "schema_version": 1,
    "budget_tokens": 2000,
    "authorities": [
        {"path": _BP, "root_id": "bp", "min_level": 2, "max_level": 3, "cuts": [], "ids": []},
    ],
}


def _write_raw(path: Path, text: str) -> None:
    """Write *text* byte-for-byte (no newline translation)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def _crlf_root(base: Path) -> Path:
    root = base / "repo with space"
    _write_raw(root / _BP, _AUTHORITY_CRLF)
    _write_raw(root / ssc.MANIFEST_PATH,
               json.dumps(_MANIFEST, ensure_ascii=False).replace("\n", "\r\n") + "\r\n")
    return root


class WindowsScenarioCardTests(unittest.TestCase):

    def test_crlf_authority_generates_lf_cards_verbatim(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _crlf_root(Path(tmp))
            result = ssc.apply_scenario_cards(root)
            self.assertEqual(result["issues"], [], result)
            self.assertIn("m1", result["applied"])
            for entry_id in ("m1", "m1-1"):
                path = root / ssc.CARDS_DIR / f"{entry_id}.md"
                raw = path.read_bytes()
                self.assertNotIn(b"\r\n", raw, entry_id)
            card = (root / ssc.CARDS_DIR / "m1-1.md").read_text(encoding="utf-8")
            self.assertIn("### M1.1 细则\n\n细则正文。\n", card)
            self.assertEqual(ssc.check_scenario_cards(root)["issues"], [])

    def test_crlf_card_drift_is_detected_with_a_line_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _crlf_root(Path(tmp))
            self.assertEqual(ssc.apply_scenario_cards(root)["issues"], [])
            card = root / ssc.CARDS_DIR / "m1.md"
            raw = card.read_text(encoding="utf-8")
            _write_raw(card, raw.replace("\n", "\r\n") + "手改行\r\n")
            report = ssc.check_scenario_cards(root)
            self.assertTrue(any("differs from its authority slice" in issue
                                for issue in report["issues"]), report["issues"])

    def test_governance_card_cli_runs_under_python_I_from_an_unrelated_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = _crlf_root(base)
            self.assertEqual(ssc.apply_scenario_cards(root)["issues"], [])
            unrelated = base / "unrelated"
            unrelated.mkdir()
            windows_root = str(root)
            if os.name == "nt":
                windows_root = os.path.normpath(windows_root)
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
            proc = subprocess.run(
                [sys.executable, "-I", str(_INFRA_DIR / "governance_card.py"),
                 "M1", "--root", windows_root, "--format", "json"],
                cwd=str(unrelated), capture_output=True, text=True, encoding="utf-8",
                errors="replace", env=env, check=False)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["schema"], gc.CARD_SCHEMA)
            self.assertLessEqual(gc.payload_bytes(payload), gc.PAYLOAD_BYTES_LIMIT)
            self.assertEqual([card["id"] for card in payload["cards"]], ["m1", "m1-1"])

            text_proc = subprocess.run(
                [sys.executable, "-I", str(_INFRA_DIR / "governance_card.py"),
                 "M1", "--root", windows_root, "--format", "text"],
                cwd=str(unrelated), capture_output=True, text=True, encoding="utf-8",
                errors="replace", env=env, check=False)
            self.assertEqual(text_proc.returncode, 0, text_proc.stdout + text_proc.stderr)
            self.assertLessEqual(gc._stdout_text_bytes(text_proc.stdout.rstrip("\n")),
                                 gc.MAX_STDOUT_BYTES)

    def test_text_return_budget_measures_crlf_stdout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _crlf_root(Path(tmp))
            self.assertEqual(ssc.apply_scenario_cards(root)["issues"], [])
            payload = gc.lookup(root, "M1")
            text = gc.format_text(payload)
            self.assertIn("m1", text)
            self.assertLessEqual(gc._stdout_text_bytes(text), gc.MAX_STDOUT_BYTES)

    def test_real_repository_cards_are_clean_on_this_platform(self):
        report = ssc.check_scenario_cards(_REPO_ROOT)
        self.assertEqual(report["issues"], [])
        self.assertGreaterEqual(report["cards"], 100)


if __name__ == "__main__":
    unittest.main()
