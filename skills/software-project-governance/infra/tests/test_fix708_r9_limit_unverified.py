"""FIX-708 R9 (design §7 user-limit row): a failed limit verification discloses.

Design basis: redo-rules.r0.md §7 row ``infra/enforcement.py:1396-1404`` and
§9.1 — ``_verify_user_limit`` no longer hard-blocks on any of its failure
classes. The admission continues on the default line (which only discloses),
``verified_user_limit`` stays None, and the decision output carries
``review_debt_limit_verification = "unverified"`` plus the reason, remedy and
disclosures. Every admission retries verification naturally (no failure
cache). A verified user limit smaller than the default line still throttles —
that is a user-declared cap, not an unreasonable restriction.

Follow-up folded into R9: a decision row only counts as a user decision when
its decider cell STARTS with 用户. A coordinator cell that merely mentions
the user (e.g. 协调者（用户经对话裁决委托）) is not a user decision.
"""
import argparse
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parents[4]
_INFRA = _REPO_ROOT / "skills" / "software-project-governance" / "infra"

sys.path.insert(0, str(_INFRA))

import enforcement as enf  # noqa: E402
import governance_store as gstore  # noqa: E402


def _facts(obligations=None, limit=50, source="DEC-1"):
    return {
        "boundary": "dispatch-execute",
        "action": {"task_id": "T-1", "channel": "normal", "actor": "dev-1",
                   "wip_checkpoint": False},
        "state": {
            "review_obligations": obligations or [],
            "unresolved_reviews": [],
            "surface_age_days": {"gate": 0, "overview": 0, "tpa": 0,
                                 "risk": 0},
            "review_debt_budget_user_limit": limit,
            "review_debt_budget_source": source,
        },
    }


def _live5(decider="用户", content="用户上限 50"):
    return f"| DEC-1 | 2026-12-16 | {decider} | {content} | 依据 |"


_SIXTY = [{"id": "R2-T5", "severity": 4, "age_days": 15}]  # 60 < default 100


class UnverifiedLimitTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.mkdtemp(prefix="fix708-r9-")
        self.addCleanup(shutil.rmtree, temporary, ignore_errors=True)
        self.tmp = Path(temporary)
        self.gov = self.tmp / "gov"
        self.record_dir = self.tmp / "records"

    def write_hot(self, rows):
        self.gov.mkdir(parents=True, exist_ok=True)
        lines = ["# 决策记录", ""] + list(rows)
        (self.gov / "decision-log.md").write_text("\n".join(lines) + "\n",
                                                  encoding="utf-8")

    def run_cli(self, facts):
        self.record_dir.mkdir(parents=True, exist_ok=True)
        facts_dir = self.tmp / "facts"
        facts_dir.mkdir(parents=True, exist_ok=True)
        facts_path = facts_dir / "facts.json"
        facts_path.write_text(json.dumps(facts, ensure_ascii=False),
                              encoding="utf-8")
        args = argparse.Namespace(
            facts=str(facts_path), record_dir=str(self.record_dir),
            switch_env=None, print_strategy=False)
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"GOVERNANCE_ENFORCEMENT": ""},
                             clear=False):
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                rc = enf.cmd_enforcement_check(args, governance_dir=self.gov)
        self.last_stderr = err.getvalue()
        return rc, json.loads(out.getvalue())

    def last_record(self):
        path = self.record_dir / "enforcement-log.jsonl"
        return json.loads(path.read_text(encoding="utf-8").splitlines()[-1])

    def test_unverified_limit_discloses_and_the_next_admission_retries(self):
        # 1) The governance dir is absent: verification fails as a read error,
        #    the admission proceeds on the default line with a disclosure.
        rc, payload = self.run_cli(_facts(_SIXTY))
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertEqual(payload["decision"], "ALLOW")
        self.assertEqual(payload["review_debt_limit_verification"],
                         "unverified")
        self.assertEqual(payload["review_debt_limit_reason_code"],
                         "review-debt-limit-read-error")
        self.assertIn(str(self.gov), payload["review_debt_limit_reason"])
        self.assertTrue(payload["review_debt_limit_remedy"])
        self.assertEqual(payload["review_debt_limit_disclosures"], [])
        self.assertEqual(payload["review_debt"]["limit_state"], "unset")
        self.assertFalse(payload["review_debt"]["over"])
        self.assertIsNone(payload["review_debt"]["user_limit"])
        logged = self.last_record()
        self.assertEqual(logged["decision"], "ALLOW")
        self.assertEqual(logged["review_debt_limit_verification"],
                         "unverified")
        self.assertFalse(self.gov.exists())

        # 2) Same facts, now the user decision exists: verification retries
        #    naturally and the verified limit throttles (no failure cache).
        self.write_hot([_live5(content="用户上限 50")])
        rc2, payload2 = self.run_cli(_facts(_SIXTY))
        self.assertEqual(rc2, enf.EXIT_THROTTLE)
        self.assertEqual(payload2["decision"], "THROTTLE")
        self.assertEqual(payload2["review_debt"]["limit_state"], "set")
        self.assertEqual(payload2["review_debt"]["user_limit"], 50)
        self.assertEqual(payload2["review_debt"]["source"], "DEC-1")
        self.assertNotIn("review_debt_limit_verification", payload2)

    def test_verified_user_limit_smaller_than_the_default_line_still_throttles(self):
        self.write_hot([_live5(content="用户上限 20")])
        facts = _facts(_SIXTY, limit=20)
        rc, payload = self.run_cli(facts)
        self.assertEqual(rc, enf.EXIT_THROTTLE)
        self.assertEqual(payload["decision"], "THROTTLE")
        self.assertEqual(payload["review_debt"]["limit_state"], "set")
        self.assertEqual(payload["review_debt"]["user_limit"], 20)
        self.assertNotIn("review_debt_limit_verification", payload)

    def test_decider_must_start_with_user(self):
        cases = (
            ("协调者（用户经对话裁决委托）", False),
            ("用户（原话）", True),
            ("用户经提问单选选项，正文由协调者起草", True),
        )
        for decider, verified in cases:
            with self.subTest(decider=decider):
                self.write_hot([_live5(decider=decider)])
                rc, payload = self.run_cli(_facts(_SIXTY))
                if verified:
                    self.assertEqual(rc, enf.EXIT_THROTTLE)
                    self.assertEqual(payload["review_debt"]["limit_state"],
                                     "set")
                else:
                    self.assertEqual(rc, enf.EXIT_ALLOW)
                    self.assertEqual(
                        payload["review_debt_limit_verification"],
                        "unverified")
                    self.assertEqual(payload["review_debt"]["limit_state"],
                                     "unset")

    def test_decide_accepts_only_the_real_failure_receipt(self):
        # FIX-708 R9N N-7: a bypass attempt must not smuggle limit fields
        # through — only the verification function's ok=false receipt is
        # accepted, and it is mutually exclusive with a verified limit.
        facts = _facts(_SIXTY)
        valid = {"ok": False, "reason_code": "review-debt-limit-unverified",
                 "reason": "missing record", "remedy": "correct the facts"}
        samples = ({}, {"ok": True}, {"ok": False}, "unverified", [],
                   {**valid, "ok": 0}, {**valid, "reason_code": " "},
                   {**valid, "reason": "  "}, {**valid, "remedy": "\t"},
                   {**valid, "reason": b"x"})
        for receipt in samples:
            with self.subTest(receipt=receipt):
                payload = enf.decide(facts,
                                     limit_verification_unverified=receipt)
                self.assertEqual(payload["decision"],
                                 enf.DECISION_HARD_BLOCK)
                self.assertEqual(payload["reason_code"],
                                 "enforcement-fail-closed")
        real = enf._limit_failure("review-debt-limit-unverified",
                                  "missing record", "fix the facts")
        payload = enf.decide(facts, verified_user_limit=50,
                             limit_verification_unverified=real)
        self.assertEqual(payload["decision"], enf.DECISION_HARD_BLOCK)
        self.assertIn("mutually exclusive", payload["reason"])
        # FIX-708 RNB2 (R9N review N-6): decide attaches the four disclosure
        # keys itself, so a direct caller cannot silently drop them.
        payload = enf.decide(facts, limit_verification_unverified=real)
        self.assertEqual(payload["decision"], enf.DECISION_ALLOW)
        self.assertEqual(payload["review_debt_limit_verification"],
                         "unverified")
        self.assertEqual(payload["review_debt_limit_reason_code"],
                         real["reason_code"])
        self.assertEqual(payload["review_debt_limit_reason"], real["reason"])
        self.assertEqual(payload["review_debt_limit_remedy"], real["remedy"])

    def test_failure_receipt_survives_the_fail_closed_branch(self):
        # FIX-708 RNB3 N-1: a valid receipt plus an executor fault still
        # carries the four disclosure keys; the decision stays fail-closed.
        facts = _facts(_SIXTY)
        facts["state"]["review_obligations"] = "broken"
        receipt = enf._limit_failure("review-debt-limit-unverified",
                                     "missing record", "fix the facts")
        payload = enf.decide(facts, limit_verification_unverified=receipt)
        self.assertEqual(payload["decision"], enf.DECISION_HARD_BLOCK)
        self.assertEqual(payload["reason_code"], "enforcement-fail-closed")
        self.assertEqual(payload["review_debt_limit_verification"],
                         "unverified")
        self.assertEqual(payload["review_debt_limit_reason_code"],
                         receipt["reason_code"])
        self.assertEqual(payload["review_debt_limit_reason"],
                         receipt["reason"])
        self.assertEqual(payload["review_debt_limit_remedy"],
                         receipt["remedy"])
        # An invalid receipt adds nothing and does not raise outside decide.
        payload = enf.decide(facts, limit_verification_unverified={})
        self.assertEqual(payload["decision"], enf.DECISION_HARD_BLOCK)
        self.assertNotIn("review_debt_limit_verification", payload)

    def test_human_readable_line_marks_an_unverified_limit(self):
        # FIX-708 RNB2 (R9N review N-4): the stderr line alone must show an
        # unverified limit; a verified ALLOW or THROTTLE must not carry it.
        rc, payload = self.run_cli(_facts(_SIXTY))
        self.assertEqual(payload["review_debt_limit_verification"],
                         "unverified")
        self.assertIn("review-debt user limit unverified", self.last_stderr)
        self.assertIn("review-debt-limit-read-error", self.last_stderr)
        self.write_hot([_live5()])
        rc, payload = self.run_cli(
            _facts([{"id": "R2-T3", "severity": 3, "age_days": 10}]))  # 30
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertNotIn("unverified", self.last_stderr)
        rc, payload = self.run_cli(_facts(_SIXTY))  # 60 > verified 50
        self.assertEqual(rc, enf.EXIT_THROTTLE)
        self.assertNotIn("unverified", self.last_stderr)

    def test_retryable_read_classes_continue_on_the_default_line(self):
        # FIX-708 R9N N-9: lock contention and mid-read authority switches
        # reach the same ALLOW + disclosure path through the CLI, with a way
        # out that leaves the retry to the next admission.
        self.write_hot([_live5()])
        for code in ("lock_contention", "revision_conflict"):
            with self.subTest(code=code):
                with mock.patch(
                        "decision_repository.read_snapshot",
                        side_effect=gstore.StoreError(
                            {"code": code, "detail": "flip"})):
                    rc, payload = self.run_cli(_facts(_SIXTY))
                self.assertEqual(rc, enf.EXIT_ALLOW)
                self.assertEqual(payload["decision"], "ALLOW")
                self.assertEqual(payload["review_debt_limit_verification"],
                                 "unverified")
                self.assertEqual(payload["review_debt_limit_reason_code"],
                                 "review-debt-limit-read-timeout")
                self.assertIn(code, payload["review_debt_limit_reason"])
                self.assertIn("下一次准入",
                              payload["review_debt_limit_remedy"])
                self.assertNotIn("重试同一准入动作",
                                 payload["review_debt_limit_remedy"])
                self.assertIn("review_debt_limit_disclosures", payload)


if __name__ == "__main__":
    unittest.main()
