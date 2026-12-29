"""AUDIT-175 K4 (FIX-691) — review-debt default line: disclose, verify, streak.

Design: `.governance/materials/AUDIT-175/fix-design/design-v3.md` §1,
`design-v4.md` §1, `design-v4a.md` §1; design review R3 K4 notes.

Caliber under test (DEC-592 item (2), DEC-599 item (2), DEC-601 item (1)):
  * the default line 100 only discloses and schedules rework — it no longer
    blocks unrelated new-work admission;
  * a user limit is verified by the CLI against the decision record (hot
    file + archive volumes, record rows only, exactly one in the merged
    scope) and only then throttles;
  * the decision output carries `review_debt` (line/debt/over/limit_state/
    user_limit/source/disclosure/over_line_streak) on every judged payload;
  * the streak walks the enforcement log backwards in byte blocks, only
    over-line admission records count, non-admission records are skipped;
  * lock contention and read failures are distinct retryable/environment
    classes — never "the decision is invalid";
  * the three anti-backlog ledger faces (layer-1 unresolved review, V6, V1)
    still fail-scope the task itself.

The M5.7 display test targets `references/behavior-protocol.md`; the text
landed in batch 2, so the case is green and now guards the conditional
display sentence against drift.
"""

import argparse
import contextlib
import copy
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parents[4]
_INFRA = _REPO_ROOT / "skills" / "software-project-governance" / "infra"

sys.path.insert(0, str(_INFRA))

import enforcement as enf  # noqa: E402
import governance_store as gstore  # noqa: E402
import verify_workflow as vw  # noqa: E402


_HEAVY = [{"id": "R2-T9", "severity": 5, "age_days": 25}]      # 125 > 100
_LIGHT = [{"id": "R2-T1", "severity": 2, "age_days": 5}]       # 10
_SIXTY = [{"id": "R2-T5", "severity": 4, "age_days": 15}]      # 60
_THIRTY = [{"id": "R2-T3", "severity": 3, "age_days": 10}]     # 30


def _facts(boundary="dispatch-execute", obligations=None, channel="normal",
           ages=None, unresolved=None):
    return {
        "boundary": boundary,
        "action": {"task_id": "T-1", "channel": channel, "actor": "dev-1",
                   "wip_checkpoint": False},
        "state": {
            "review_obligations": obligations or [],
            "unresolved_reviews": unresolved or [],
            "surface_age_days": ages or {"gate": 0, "overview": 0,
                                         "tpa": 0, "risk": 0},
        },
    }


def _live5(dec_id="DEC-1", decider="用户", content="用户上限 50",
           date_text="2026-12-16", basis="依据"):
    return f"| {dec_id} | {date_text} | {decider} | {content} | {basis} |"


def _legacy11(dec_id="DEC-1", decider="用户", content="用户上限 50"):
    # The real archive volume row shape: a quoted 11-cell legacy record
    # (active-to-archive-2026-11-18.md lines 5/9 caliber).
    return (f"> | {dec_id} | 2026-12-01 | 审查债默认线 | 项目级审查债 | "
            f"{content} | 保持默认 | 用户指定 | 本项目 | {decider} | "
            f"FIX-691 | 按上限执行 |")


def _write_hot(gov, rows):
    gov.mkdir(parents=True, exist_ok=True)
    lines = ["# 决策记录", ""] + list(rows)
    (gov / "decision-log.md").write_text("\n".join(lines) + "\n",
                                         encoding="utf-8")


def _write_archive(gov, rows, name="decisions-v0.1.0-0.2.0.md"):
    path = gov / "archive" / "decisions" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# 历史决策原文", ""] + list(rows)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _limits(limit=50, source="DEC-1"):
    return {"review_debt_budget_user_limit": limit,
            "review_debt_budget_source": source}


def _log_path(record_dir):
    return Path(record_dir) / "enforcement-log.jsonl"


def _append_log(record_dir, records):
    path = _log_path(record_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _log_row(boundary="dispatch-execute", decision="ALLOW", over=True):
    return {"boundary": boundary, "decision": decision,
            "review_debt": {"over": over}}


class _CliTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="fix691-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        self.tmp = Path(self._tmp)

    def _gov(self, name="gov"):
        return self.tmp / name

    def _run_cli(self, facts, gov=None, record_dir=None, env_extra=None):
        gov = Path(gov) if gov is not None else self._gov()
        record_dir = Path(record_dir) if record_dir is not None else \
            self.tmp / "records"
        record_dir.mkdir(parents=True, exist_ok=True)
        facts_dir = self.tmp / "facts"
        facts_dir.mkdir(parents=True, exist_ok=True)
        facts_path = facts_dir / "facts.json"
        facts_path.write_text(json.dumps(facts, ensure_ascii=False),
                              encoding="utf-8")
        args = argparse.Namespace(
            facts=str(facts_path), record_dir=str(record_dir),
            switch_env=None, print_strategy=False)
        out, err = io.StringIO(), io.StringIO()
        env = {"GOVERNANCE_ENFORCEMENT": ""}
        if env_extra:
            env.update(env_extra)
        with mock.patch.dict(os.environ, env, clear=False):
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                rc = enf.cmd_enforcement_check(args, governance_dir=gov)
        payload = json.loads(out.getvalue())
        return rc, payload, record_dir

    def _last_log_record(self, record_dir):
        lines = _log_path(record_dir).read_text(encoding="utf-8").splitlines()
        return json.loads(lines[-1])

    def _facts_with_limit(self, obligations=None, limit=50, source="DEC-1"):
        facts = _facts(obligations=obligations or _SIXTY)
        facts["state"].update(_limits(limit=limit, source=source))
        return facts

    def _assert_unverified(self, rc, payload,
                           reason_code="review-debt-limit-unverified"):
        """FIX-708 R9 (design §7 user-limit row): a failed verification no
        longer hard-blocks — the action is judged on the default line and the
        decision output carries the unverified state plus the way out."""
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertEqual(payload["decision"], "ALLOW")
        self.assertEqual(payload["review_debt_limit_verification"],
                         "unverified")
        self.assertEqual(payload["review_debt_limit_reason_code"],
                         reason_code)
        self.assertTrue(payload["review_debt_limit_reason"])
        self.assertTrue(payload["review_debt_limit_remedy"])
        self.assertEqual(payload["review_debt"]["limit_state"], "unset")
        self.assertIsNone(payload["review_debt"]["user_limit"])
        self.assertIsNone(payload["review_debt"]["source"])
        # FIX-708 R9N N-10: the unverified output always carries the
        # disclosures field (a stable shape, empty when there is nothing).
        self.assertIn("review_debt_limit_disclosures", payload)


class DefaultLineTests(_CliTestCase):
    """DEC-592: over the default line = disclose + schedule, never block."""

    def test_dispatch_execute_over_default_line_allows_with_disclosure(self):
        rc, payload, record_dir = self._run_cli(_facts(obligations=_HEAVY))
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertEqual(payload["decision"], "ALLOW")
        view = payload["review_debt"]
        self.assertEqual(view["line"], 100)
        self.assertEqual(view["debt_points"], 125)
        self.assertTrue(view["over"])
        self.assertEqual(view["limit_state"], "unset")
        self.assertIsNone(view["user_limit"])
        self.assertIsNone(view["source"])
        self.assertTrue(view["disclosure"])
        self.assertIn("R2-T9", view["disclosure"])
        self.assertIn("R2-T9", payload["remedy"])
        # The admission was recorded, not blocked.
        logged = self._last_log_record(record_dir)
        self.assertEqual(logged["decision"], "ALLOW")
        self.assertTrue(logged["review_debt"]["over"])

    def test_goal_resume_over_default_line_allows(self):
        rc, payload, _ = self._run_cli(
            _facts(boundary="goal-resume", obligations=_HEAVY))
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertEqual(payload["decision"], "ALLOW")
        self.assertTrue(payload["review_debt"]["over"])

    def test_layer_three_is_not_skipped_after_the_default_line_passes(self):
        rc, payload, _ = self._run_cli(_facts(
            obligations=_HEAVY,
            ages={"gate": 9, "overview": 0, "tpa": 0, "risk": 0}))
        self.assertEqual(rc, enf.EXIT_STALE_NOTICE)
        self.assertEqual(payload["decision"], "STALE_NOTICE")
        self.assertEqual(payload["stale_surfaces"], ["gate"])
        self.assertTrue(payload["review_debt"]["over"])

    def test_allowlist_channels_stay_exempt_from_the_default_line(self):
        for channel in enf.ALLOWLIST_CHANNELS:
            with self.subTest(channel=channel):
                rc, payload, _ = self._run_cli(
                    _facts(obligations=_HEAVY, channel=channel))
                self.assertEqual(rc, enf.EXIT_ALLOW)
                self.assertEqual(payload["decision"], "ALLOW")

    def test_verified_limit_is_not_applied_to_allowlist_channels(self):
        # DEC-608 item (2): allowlist channels are not a "limit can take
        # effect" action — no ledger read, default-line judgment.
        gov = self._gov()
        _write_hot(gov, [_live5()])
        for channel in enf.ALLOWLIST_CHANNELS:
            with self.subTest(channel=channel):
                facts = self._facts_with_limit(_HEAVY, limit=50,
                                               source="DEC-1")
                facts["action"]["channel"] = channel
                rc, payload, _ = self._run_cli(facts, gov=gov)
                self.assertEqual(rc, enf.EXIT_ALLOW)
                self.assertEqual(payload["decision"], "ALLOW")
                self.assertEqual(payload["review_debt"]["limit_state"],
                                 "unset")
                self.assertTrue(payload["review_debt"]["over"])

    def test_wip_checkpoint_merge_stays_allowed(self):
        facts = _facts("merge", obligations=_HEAVY)
        facts["action"]["wip_checkpoint"] = True
        rc, payload, _ = self._run_cli(facts)
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertEqual(payload["decision"], "ALLOW")
        self.assertEqual(payload["reason_code"], "wip-checkpoint-carve-out")

    def test_non_admission_boundary_is_not_throttled(self):
        rc, payload, _ = self._run_cli(
            _facts("accept-completion", obligations=_HEAVY))
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertEqual(payload["decision"], "ALLOW")

    def test_invalid_facts_still_fail_closed_and_name_the_field(self):
        facts = _facts(obligations=_HEAVY)
        facts["boundary"] = "mystery"
        rc, payload, _ = self._run_cli(facts)
        self.assertEqual(rc, enf.EXIT_HARD_BLOCK)
        self.assertEqual(payload["reason_code"], "enforcement-fail-closed")
        self.assertIn("boundary", payload["reason"])
        self.assertIn("boundary", payload["remedy"])

    def test_disclosure_lists_at_most_three_obligations_highest_first(self):
        obligations = [
            {"id": "LOW", "severity": 1, "age_days": 1},
            {"id": "HIGH", "severity": 5, "age_days": 25},
            {"id": "MID", "severity": 4, "age_days": 15},
            {"id": "ZERO", "severity": 1, "age_days": 0},
        ]
        rc, payload, _ = self._run_cli(_facts(obligations=obligations))
        self.assertEqual(rc, enf.EXIT_ALLOW)
        disclosure = payload["review_debt"]["disclosure"]
        self.assertIn("HIGH", disclosure)
        self.assertIn("MID", disclosure)
        self.assertIn("LOW", disclosure)
        self.assertNotIn("ZERO", disclosure)
        self.assertLess(disclosure.index("HIGH"), disclosure.index("MID"))
        self.assertLess(disclosure.index("MID"), disclosure.index("LOW"))


class LimitApplicabilityTests(_CliTestCase):
    """DEC-609: applicability comes from the strategy table.

    Applicable = the boundary row carries the review-debt throttle, the
    channel is not allowlisted, and the WIP carve-out (only on the table's
    wip_carve_out_boundary, i.e. merge) does not apply.  Everywhere else the
    ledger is not read and the default line judges the action.
    """

    def test_wip_checkpoint_with_unverified_limit_stays_allowed(self):
        gov = self._gov()  # never created — a read would fail
        facts = _facts("merge", obligations=_HEAVY)
        facts["action"]["wip_checkpoint"] = True
        facts["state"].update(_limits(limit=50, source="DEC-99999"))
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertEqual(payload["reason_code"], "wip-checkpoint-carve-out")
        # No ledger read happened: the governance dir was never created.
        self.assertFalse(gov.exists())

    def test_admission_with_wip_marker_and_verified_limit_still_throttles(self):
        # N1: wip_checkpoint only exempts the table's carve-out boundary
        # (merge); an admission action with the marker still verifies and
        # throttles at the verified user limit.
        gov = self._gov()
        _write_hot(gov, [_live5()])
        facts = _facts(obligations=_HEAVY)
        facts["action"]["wip_checkpoint"] = True
        facts["state"].update(_limits(limit=50, source="DEC-1"))
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self.assertEqual(rc, enf.EXIT_THROTTLE)
        self.assertEqual(payload["decision"], "THROTTLE")
        self.assertIs(payload["limit_applicable"], True)
        self.assertEqual(payload["review_debt"]["limit_state"], "set")
        self.assertTrue(payload["review_debt"]["over"])

    def test_admission_with_wip_marker_and_unverified_source_is_disclosed(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        gov = self._gov()
        _write_hot(gov, [_live5()])
        facts = _facts(obligations=_HEAVY)
        facts["action"]["wip_checkpoint"] = True
        facts["state"].update(_limits(limit=50, source="DEC-99999"))
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self._assert_unverified(rc, payload)
        self.assertIs(payload["limit_applicable"], True)

    def test_limit_applicability_comes_from_the_strategy_table(self):
        # N4: one definition — the active table decides throttle/allowlist/
        # WIP carve-out.  A custom table moves the carve-out and the face.
        facts = _facts(obligations=_HEAVY)
        facts["action"]["wip_checkpoint"] = True
        self.assertTrue(enf._limit_applies_to(facts))
        moved = copy.deepcopy(enf.STRATEGY)
        moved["wip_carve_out_boundary"] = "dispatch-execute"
        self.assertFalse(enf._limit_applies_to(facts, moved))
        no_throttle = copy.deepcopy(enf.STRATEGY)
        no_throttle["boundaries"]["dispatch-execute"]["throttle"] = None
        self.assertFalse(enf._limit_applies_to(facts, no_throttle))

    def test_non_applicable_action_with_invalid_limit_fields_discloses(self):
        # P3-c: invalid fields on a non-applicable action are ignored, but
        # the decision carries a disclosure instead of staying silent.
        gov = self._gov()
        facts = _facts(obligations=_LIGHT, channel="fix")
        facts["state"].update(_limits(limit=0, source="DEC-1"))
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertIn("limit_fields_disclosure", payload)
        self.assertIn("not verified", payload["limit_fields_disclosure"])
        self.assertEqual(payload["review_debt"]["limit_state"], "unset")
        # WIP merge with only one field is equally ignored + disclosed.
        facts = _facts("merge", obligations=_LIGHT)
        facts["action"]["wip_checkpoint"] = True
        facts["state"]["review_debt_budget_user_limit"] = 50
        rc2, payload2, _ = self._run_cli(facts, gov=gov)
        self.assertEqual(rc2, enf.EXIT_ALLOW)
        self.assertIn("limit_fields_disclosure", payload2)
        # No fields -> no disclosure.
        rc3, payload3, _ = self._run_cli(_facts(obligations=_LIGHT), gov=gov)
        self.assertEqual(rc3, enf.EXIT_ALLOW)
        self.assertNotIn("limit_fields_disclosure", payload3)

    def test_limit_applicable_flag_on_every_decision(self):
        # N3: every judged decision carries limit_applicable; M5.7 takes the
        # latest limit-applicable output.
        rc, payload, _ = self._run_cli(_facts(obligations=_LIGHT))
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertIs(payload["limit_applicable"], True)
        wip = _facts("merge", obligations=_LIGHT)
        wip["action"]["wip_checkpoint"] = True
        rc2, payload2, _ = self._run_cli(wip)
        self.assertEqual(rc2, enf.EXIT_ALLOW)
        self.assertIs(payload2["limit_applicable"], False)
        allowlist = _facts(obligations=_LIGHT, channel="fix")
        rc3, payload3, _ = self._run_cli(allowlist)
        self.assertEqual(rc3, enf.EXIT_ALLOW)
        self.assertIs(payload3["limit_applicable"], False)

    def test_unreadable_governance_dir_stat_is_a_disclosed_read_error(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        # FIX-708 R9: a stat error no longer hard-blocks; it stays inside the
        # 0/2/3/4 family as a disclosed unverified limit on the default line.
        gov = self._gov()
        facts = self._facts_with_limit(_HEAVY, limit=50, source="DEC-1")
        with mock.patch("pathlib.Path.is_dir",
                        side_effect=PermissionError("stat denied")):
            rc, payload, _ = self._run_cli(facts, gov=gov)
        self._assert_unverified(rc, payload,
                                "review-debt-limit-read-error")
        self.assertIn("governance directory",
                      payload["review_debt_limit_reason"])

    def test_allowlist_channel_with_unverified_limit_stays_allowed(self):
        gov = self._gov()
        facts = _facts(obligations=_HEAVY, channel="fix")
        facts["state"].update(_limits(limit=50, source="DEC-99999"))
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertEqual(payload["decision"], "ALLOW")
        self.assertFalse(gov.exists())

    def test_non_admission_boundary_with_unverified_limit_stays_allowed(self):
        gov = self._gov()
        facts = _facts("accept-completion", obligations=_HEAVY)
        facts["state"].update(_limits(limit=50, source="DEC-99999"))
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertEqual(payload["decision"], "ALLOW")
        self.assertFalse(gov.exists())

    def test_admission_with_unverified_limit_is_disclosed_not_blocked(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        gov = self._gov()
        _write_hot(gov, [_live5()])
        facts = _facts(obligations=_HEAVY)
        facts["state"].update(_limits(limit=50, source="DEC-99999"))
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self._assert_unverified(rc, payload)
        self.assertTrue(payload["review_debt"]["over"])

    def test_switch_off_with_limit_fields_allows_with_zero_records(self):
        facts = self._facts_with_limit(_HEAVY, limit=50, source="DEC-99999")
        record_dir = self.tmp / "records-off"
        rc, payload, _ = self._run_cli(
            facts, record_dir=record_dir,
            env_extra={"GOVERNANCE_ENFORCEMENT": "off"})
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertEqual(payload["mode"], "advisory-baseline")
        self.assertIs(payload["limit_applicable"], False)
        self.assertFalse(_log_path(record_dir).exists())

    def test_cli_level_envelopes_carry_limit_applicable_false(self):
        # P3-2: DEC-609 item (3) — every decision output carries the flag;
        # in these envelopes no user limit took effect.
        rc, payload, _ = self._run_cli(
            _facts(obligations=_LIGHT),
            env_extra={"GOVERNANCE_ENFORCEMENT": "bogus"})
        self.assertEqual(rc, enf.EXIT_HARD_BLOCK)
        self.assertEqual(payload["reason_code"], "enforcement-switch-invalid")
        self.assertIs(payload["limit_applicable"], False)

        out = io.StringIO()
        args = argparse.Namespace(
            facts=None, record_dir=str(self.tmp / "records-nofacts"),
            switch_env=None, print_strategy=False)
        with mock.patch.dict(os.environ, {"GOVERNANCE_ENFORCEMENT": ""}):
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(io.StringIO()):
                rc = enf.cmd_enforcement_check(args)
        payload = json.loads(out.getvalue())
        self.assertEqual(rc, enf.EXIT_HARD_BLOCK)
        self.assertEqual(payload["reason_code"], "enforcement-fail-closed")
        self.assertIs(payload["limit_applicable"], False)

    def test_fail_closed_uses_the_callers_strategy_table_for_limit_applicable(self):
        # P3-1: the fail-closed template must classify the facts with the
        # caller's table, not the module default.
        facts = _facts(obligations=_LIGHT)
        facts["state"].update(_limits(limit=50, source="DEC-1"))
        facts["state"]["review_obligations"] = "broken"
        moved = copy.deepcopy(enf.STRATEGY)
        moved["boundaries"]["dispatch-execute"]["throttle"] = None
        payload = enf.decide(facts, strategy=moved)
        self.assertEqual(payload["decision"], enf.DECISION_HARD_BLOCK)
        self.assertEqual(payload["reason_code"], "enforcement-fail-closed")
        self.assertIs(payload["limit_applicable"], False)

    def test_direct_decide_with_wip_marker_and_unverified_fields_fails_closed(self):
        # P3-3: the bypass guard covers the admission+WIP-marker shape, not
        # just the plain admission shape.
        facts = _facts(obligations=_LIGHT)
        facts["action"]["wip_checkpoint"] = True
        facts["state"].update(_limits(limit=50, source="DEC-1"))
        payload = enf.decide(facts)  # bypasses CLI verification on purpose
        self.assertEqual(payload["decision"], enf.DECISION_HARD_BLOCK)
        self.assertEqual(payload["reason_code"], "enforcement-fail-closed")
        self.assertIn("no CLI-verified limit", payload["reason"])
        self.assertIs(payload["limit_applicable"], True)


class LimitBoundaryTests(_CliTestCase):
    """The user limit is a strict-greater-than line (DEC-592 "超过")."""

    def _limit_gov(self, limit):
        gov = self._gov("gov-{0}".format(limit))
        _write_hot(gov, [_live5(content="用户上限 {0}".format(limit))])
        return gov

    def _facts_at(self, debt_entries, limit):
        facts = _facts(obligations=debt_entries)
        facts["state"].update(_limits(limit=limit, source="DEC-1"))
        return facts

    def test_user_limit_50_allows_debt_50_and_blocks_debt_51(self):
        gov = self._limit_gov(50)
        at_line = [{"id": "R2-A", "severity": 5, "age_days": 10}]  # 50
        over_line = at_line + [{"id": "R2-B", "severity": 1, "age_days": 1}]
        rc, payload, _ = self._run_cli(self._facts_at(at_line, 50), gov=gov)
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertFalse(payload["review_debt"]["over"])
        rc2, payload2, _ = self._run_cli(
            self._facts_at(over_line, 50), gov=gov)
        self.assertEqual(rc2, enf.EXIT_THROTTLE)
        self.assertTrue(payload2["review_debt"]["over"])

    def test_user_limit_100_allows_debt_100_and_blocks_debt_101(self):
        gov = self._limit_gov(100)
        at_line = [{"id": "R2-A", "severity": 5, "age_days": 20}]  # 100
        over_line = at_line + [{"id": "R2-B", "severity": 1, "age_days": 1}]
        rc, payload, _ = self._run_cli(self._facts_at(at_line, 100), gov=gov)
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertFalse(payload["review_debt"]["over"])
        rc2, payload2, _ = self._run_cli(
            self._facts_at(over_line, 100), gov=gov)
        self.assertEqual(rc2, enf.EXIT_THROTTLE)
        self.assertTrue(payload2["review_debt"]["over"])


class UserLimitHotTests(_CliTestCase):
    """The verified user limit is the only hard admission stop (DEC-592).

    FIX-708 R9/R9N: an unverified limit no longer stops admission — it is
    disclosed on the default line and re-verified on the next admission.
    """

    def _hot_gov(self, rows=None):
        gov = self._gov()
        _write_hot(gov, rows or [_live5()])
        return gov

    def test_verified_limit_throttles_at_the_line(self):
        gov = self._hot_gov()
        rc, payload, record_dir = self._run_cli(
            self._facts_with_limit(_SIXTY), gov=gov)
        self.assertEqual(rc, enf.EXIT_THROTTLE)
        self.assertEqual(payload["decision"], "THROTTLE")
        self.assertEqual(payload["reason_code"], "review-debt-budget-exceeded")
        view = payload["review_debt"]
        self.assertEqual(view["limit_state"], "set")
        self.assertEqual(view["user_limit"], 50)
        self.assertEqual(view["source"], "DEC-1")
        self.assertTrue(view["over"])
        self.assertEqual(view["debt_points"], 60)
        self.assertNotIn("raise", payload["remedy"])
        self.assertNotIn("提额", payload["remedy"])
        self.assertIn("R2-T5", payload["remedy"])
        self.assertEqual(self._last_log_record(record_dir)["decision"],
                         "THROTTLE")

    def test_verified_limit_not_reached_allows(self):
        gov = self._hot_gov()
        rc, payload, _ = self._run_cli(
            self._facts_with_limit(_THIRTY), gov=gov)
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertEqual(payload["decision"], "ALLOW")
        view = payload["review_debt"]
        self.assertEqual(view["limit_state"], "set")
        self.assertFalse(view["over"])
        self.assertIsNone(view["disclosure"])

    def test_only_one_field_is_disclosed_with_both_fields_named(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        gov = self._hot_gov()
        facts = _facts()
        facts["state"]["review_debt_budget_user_limit"] = 50
        rc, payload, record_dir = self._run_cli(facts, gov=gov)
        self._assert_unverified(rc, payload)
        self.assertIn("state.review_debt_budget_user_limit",
                      payload["review_debt_limit_remedy"])
        self.assertIn("state.review_debt_budget_source",
                      payload["review_debt_limit_remedy"])
        # DEC-608 item (4): removing the fields is not a sanctioned exit
        # (it would silently drop the user's limit from every display).
        self.assertNotIn("remove both", payload["review_debt_limit_remedy"])
        self.assertNotIn("run without a user limit",
                         payload["review_debt_limit_remedy"])
        logged = self._last_log_record(record_dir)
        self.assertEqual(logged["decision"], "ALLOW")
        self.assertEqual(logged["review_debt_limit_verification"],
                         "unverified")
        self.assertEqual(logged["review_debt_limit_reason_code"],
                         "review-debt-limit-unverified")

    def test_source_must_be_a_decision_id(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        gov = self._hot_gov()
        facts = _facts()
        facts["state"].update(_limits(source="user:Q-0051 原话"))
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self._assert_unverified(rc, payload)
        self.assertIn("DEC-", payload["review_debt_limit_reason"])

    def test_limit_must_be_a_positive_integer(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        gov = self._hot_gov()
        for bad in (0, -5, True, "50", 5.5):
            with self.subTest(limit=bad):
                facts = _facts()
                facts["state"].update(_limits(limit=bad))
                rc, payload, _ = self._run_cli(facts, gov=gov)
                self._assert_unverified(rc, payload)
                self.assertIn("state.review_debt_budget_user_limit",
                              payload["review_debt_limit_remedy"])

    def test_missing_decision_is_unverified(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        gov = self._hot_gov()
        rc, payload, _ = self._run_cli(
            self._facts_with_limit(_SIXTY, source="DEC-99"), gov=gov)
        self._assert_unverified(rc, payload)
        self.assertIn("DEC-99", payload["review_debt_limit_reason"])
        self.assertIn("state.review_debt_budget_source",
                      payload["review_debt_limit_remedy"])

    def test_duplicate_hot_records_are_disclosed(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        gov = self._hot_gov([_live5(), _live5(content="用户上限 50（重复）")])
        rc, payload, _ = self._run_cli(
            self._facts_with_limit(_SIXTY), gov=gov)
        self._assert_unverified(rc, payload)
        self.assertIn("duplicate", payload["review_debt_limit_reason"])
        self.assertIn("新的决定", payload["review_debt_limit_remedy"])
        self.assertIn("新编号", payload["review_debt_limit_remedy"])
        self.assertIn("同一上限", payload["review_debt_limit_remedy"])
        self.assertIn("facts", payload["review_debt_limit_remedy"])
        # KI1 item 10 (RB-N2): the exit is not a trip to the user — copy the
        # user's own words when the record carries them; otherwise never
        # open a question for this and keep the default line.
        self.assertIn("用户原话", payload["review_debt_limit_remedy"])
        self.assertIn("用户（原话）", payload["review_debt_limit_remedy"])
        self.assertIn("不为此发起提问", payload["review_debt_limit_remedy"])

    def test_decider_not_starting_with_user_is_unverified(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        # FIX-708 R9 follow-up: only a decider cell that STARTS with 用户 is
        # a user decision row. A coordinator cell that merely mentions the
        # user (e.g. 协调者（用户经对话裁决委托）) does not qualify.
        for decider in ("Coordinator", "协调者（用户经对话裁决委托）"):
            with self.subTest(decider=decider):
                gov = self._hot_gov([_live5(decider=decider)])
                rc, payload, _ = self._run_cli(
                    self._facts_with_limit(_SIXTY), gov=gov)
                self._assert_unverified(rc, payload)
                self.assertIn("用户", payload["review_debt_limit_remedy"])
                # FIX-708 R9N N-6: after the action is allowed the way out
                # describes what the workflow does next — it never sends the
                # coordinator to ask the user again.
                self.assertNotIn("让用户", payload["review_debt_limit_remedy"])
                self.assertIn("下一次准入", payload["review_debt_limit_remedy"])
                # KI1 item 10: the decider exit says the same thing.
                self.assertIn("用户原话", payload["review_debt_limit_remedy"])
                self.assertIn("不为此发起提问",
                              payload["review_debt_limit_remedy"])

    def test_content_must_carry_the_full_arabic_token(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        cases = (
            (_live5(content="用户上限 500"), 50),
            (_live5(content="用户上限 1000"), 100),
            (_live5(content="用户上限 五十"), 50),
        )
        for row, limit in cases:
            with self.subTest(row=row):
                gov = self._hot_gov([row])
                rc, payload, _ = self._run_cli(
                    self._facts_with_limit(_SIXTY, limit=limit), gov=gov)
                self._assert_unverified(rc, payload)
                self.assertIn("阿拉伯数字",
                              payload["review_debt_limit_remedy"])
                # KI1 item 10: the content exit carries the same sentence.
                self.assertIn("用户原话", payload["review_debt_limit_remedy"])
                self.assertIn("不为此发起提问",
                              payload["review_debt_limit_remedy"])

    def test_limit_matches_content_only_not_the_id_or_date_cell(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        # DEC-608 item (3): DEC-592 / 2026-12-16 / 0.103.4 must not satisfy
        # the numeric check; only the decision's content cell counts.
        cases = (
            (_live5(dec_id="DEC-592", content="无关正文，无上限数字"),
             592, "DEC-592"),
            (_live5(dec_id="DEC-1", content="无关正文，无上限数字",
                    date_text="2026-12-16"), 2026, "DEC-1"),
        )
        for row, limit, source in cases:
            with self.subTest(limit=limit, source=source):
                gov = self._hot_gov([row])
                facts = _facts(obligations=_SIXTY)
                facts["state"].update(_limits(limit=limit, source=source))
                rc, payload, _ = self._run_cli(facts, gov=gov)
                self._assert_unverified(rc, payload)
                self.assertIn("正文", payload["review_debt_limit_remedy"])
        # Positive control: the same number in the content cell verifies.
        gov = self._hot_gov([_live5(content="用户上限 592")])
        facts = _facts(obligations=_SIXTY)
        facts["state"].update(_limits(limit=592, source="DEC-1"))
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertEqual(payload["review_debt"]["limit_state"], "set")

    def test_missing_governance_dir_is_disclosed_with_zero_writes(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        # DEC-608 item (4) / review G: no ledger read when the governance
        # dir is absent — the verification must not create lock dirs.
        gov = self._gov("missing-gov")
        self.assertFalse(gov.exists())
        rc, payload, _ = self._run_cli(
            self._facts_with_limit(_SIXTY), gov=gov)
        self._assert_unverified(rc, payload,
                                "review-debt-limit-read-error")
        self.assertIn(str(gov), payload["review_debt_limit_reason"])
        self.assertFalse(gov.exists())

    def test_string_limit_is_disclosed(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        gov = self._hot_gov()
        facts = _facts()
        facts["state"].update(_limits(limit="50"))
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self._assert_unverified(rc, payload)

    def test_direct_decide_bypass_is_fail_closed(self):
        facts = _facts(obligations=_SIXTY)
        facts["state"].update(_limits())
        payload = enf.decide(facts)
        self.assertEqual(payload["decision"], "HARD_BLOCK")
        self.assertEqual(payload["reason_code"], "enforcement-fail-closed")
        self.assertIn("state.review_debt_budget_user_limit",
                      payload["remedy"])


class UserLimitArchiveTests(_CliTestCase):
    """R1/R2 P1: the verification scope is hot file + archive volumes."""

    def test_real_quoted_legacy_row_needs_the_reference_strip(self):
        from decision_repository import classify_md_document
        raw = "# 历史决策原文\n\n" + _legacy11("DEC-9001")
        self.assertEqual(
            [item for item in classify_md_document(raw)
             if item["kind"] == "record"],
            [])
        stripped = "\n".join(
            line[2:] if line.startswith("> ") else line
            for line in raw.splitlines())
        records = [item for item in classify_md_document(stripped)
                   if item["kind"] == "record"]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["id"], "DEC-9001")
        self.assertEqual(records[0]["shape"], "legacy11")

    def test_archived_decision_still_verifies_and_throttles(self):
        gov = self._gov()
        _write_hot(gov, ["| DEC-2 | 2026-12-16 | 用户 | 其他决定 | 依据 |"])
        _write_archive(gov, [_legacy11("DEC-9001")])
        facts = _facts(obligations=_SIXTY)
        facts["state"].update(_limits(limit=50, source="DEC-9001"))
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self.assertEqual(rc, enf.EXIT_THROTTLE)
        view = payload["review_debt"]
        self.assertEqual(view["limit_state"], "set")
        self.assertEqual(view["source"], "DEC-9001")

    def test_five_cell_archive_output_still_verifies(self):
        # Current archive tool caliber: it preserves the original row shape
        # as a quoted line, so a live5 hot row archives as a 5-cell quote.
        gov = self._gov()
        _write_hot(gov, ["| DEC-2 | 2026-12-16 | 用户 | 其他决定 | 依据 |"])
        _write_archive(gov, ["> " + _live5("DEC-9002")])
        facts = _facts(obligations=_SIXTY)
        facts["state"].update(_limits(limit=50, source="DEC-9002"))
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self.assertEqual(rc, enf.EXIT_THROTTLE)
        self.assertEqual(payload["review_debt"]["source"], "DEC-9002")

    def test_duplicate_original_and_erratum_in_archive_is_disclosed(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        gov = self._gov()
        _write_hot(gov, ["| DEC-2 | 2026-12-16 | 用户 | 其他决定 | 依据 |"])
        _write_archive(gov, [
            _legacy11("DEC-9001"),
            _legacy11("DEC-9001 〔勘〕"),
        ])
        facts = _facts(obligations=_SIXTY)
        facts["state"].update(_limits(limit=50, source="DEC-9001"))
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self._assert_unverified(rc, payload)
        self.assertIn("duplicate", payload["review_debt_limit_reason"])
        self.assertIn("新的决定", payload["review_debt_limit_remedy"])

    def test_hot_and_archive_duplicate_is_disclosed(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        gov = self._gov()
        _write_hot(gov, [_live5("DEC-1")])
        _write_archive(gov, [_legacy11("DEC-1")])
        rc, payload, _ = self._run_cli(
            self._facts_with_limit(), gov=gov)
        self._assert_unverified(rc, payload)
        self.assertIn("duplicate", payload["review_debt_limit_reason"])

    def test_mention_only_inside_a_decision_is_not_a_record(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        gov = self._gov()
        _write_hot(gov, ["| DEC-2 | 2026-12-16 | 用户 | 其他决定 | 依据 |"])
        _write_archive(gov, [
            _legacy11("DEC-2", content="沿用 DEC-1 的用户上限 50 口径"),
        ])
        facts = _facts(obligations=_SIXTY)
        facts["state"].update(_limits(limit=50, source="DEC-1"))
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self._assert_unverified(rc, payload)
        self.assertIn("found 0", payload["review_debt_limit_reason"])

    def test_variant_archive_shape_is_unverified(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        gov = self._gov()
        _write_hot(gov, ["| DEC-2 | 2026-12-16 | 用户 | 其他决定 | 依据 |"])
        _write_archive(gov, [
            "> | DEC-9001 | 2026-12-01 | a | b | c | d |",
        ])
        facts = _facts(obligations=_SIXTY)
        facts["state"].update(_limits(limit=50, source="DEC-9001"))
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self._assert_unverified(rc, payload)
        self.assertIn("variant", payload["review_debt_limit_reason"])
        # KI1 item 10: the shape exit carries the same no-question sentence.
        self.assertIn("用户原话", payload["review_debt_limit_remedy"])
        self.assertIn("不为此发起提问", payload["review_debt_limit_remedy"])

    def test_missing_archive_directory_means_no_volumes(self):
        gov = self._gov()
        _write_hot(gov, [_live5()])
        facts = _facts(obligations=_SIXTY)
        facts["state"].update(_limits())
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self.assertEqual(rc, enf.EXIT_THROTTLE)
        self.assertEqual(payload["review_debt"]["source"], "DEC-1")

    def test_unclassifiable_archive_rows_are_disclosed_not_rejected(self):
        gov = self._gov()
        _write_hot(gov, ["| DEC-2 | 2026-12-16 | 用户 | 其他决定 | 依据 |"])
        volume = _write_archive(gov, [
            "> | 备注 | 说明 |",
            _legacy11("DEC-9001"),
        ])
        facts = _facts(obligations=_SIXTY)
        facts["state"].update(_limits(limit=50, source="DEC-9001"))
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self.assertEqual(rc, enf.EXIT_THROTTLE)
        disclosures = payload["review_debt_limit_disclosures"]
        self.assertEqual(disclosures[0]["file"], volume.name)
        self.assertEqual(disclosures[0]["line"], 3)

    def test_archive_decisions_path_that_is_a_file_is_a_disclosed_read_error(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        gov = self._gov()
        _write_hot(gov, [_live5()])
        bad = gov / "archive" / "decisions"
        bad.parent.mkdir(parents=True)
        bad.write_text("not a directory", encoding="utf-8")
        facts = _facts(obligations=_SIXTY)
        facts["state"].update(_limits())
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self._assert_unverified(rc, payload,
                                "review-debt-limit-read-error")
        self.assertIn("decisions", payload["review_debt_limit_reason"])
        self.assertIn("权限", payload["review_debt_limit_remedy"])

    def test_missing_decision_snapshot_is_a_disclosed_read_error(self):
        # FIX-708 R9（设计 §7「用户上限核验失败」行）：核验失败按默认线放行并披露；依据 DEC-638、DEC-639、DEC-640、P11。
        gov = self._gov()
        gov.mkdir(parents=True)
        facts = _facts(obligations=_SIXTY)
        facts["state"].update(_limits())
        rc, payload, _ = self._run_cli(facts, gov=gov)
        self._assert_unverified(rc, payload,
                                "review-debt-limit-read-error")
        self.assertIn("decision-log.md", payload["review_debt_limit_reason"])

    def test_lock_contention_is_a_retryable_timeout(self):
        gov = self._gov()
        _write_hot(gov, [_live5()])
        lock_dir = gov / gstore.LOCK_DIR_NAME
        lock_dir.mkdir(parents=True)
        # FIX-718 / P11: a still-held lock needs a live holder PID (a dead
        # PID is taken over immediately instead of contending for 600s).
        (lock_dir / "decision-log.md.lock").write_text(str(os.getpid()),
                                                       encoding="ascii")
        facts = _facts(obligations=_SIXTY)
        facts["state"].update(_limits())
        result = enf._verify_user_limit(
            facts, governance_dir=gov, timeout_seconds=0.01)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason_code"],
                         "review-debt-limit-read-timeout")
        self.assertIn("lock_contention", result["reason"])
        self.assertIn("重试", result["remedy"])
        self.assertNotIn("state.review_debt_budget_user_limit",
                         result["remedy"])

    def test_revision_conflict_is_a_retryable_timeout(self):
        gov = self._gov()
        _write_hot(gov, [_live5()])
        facts = _facts(obligations=_SIXTY)
        facts["state"].update(_limits())
        with mock.patch(
                "decision_repository.read_snapshot",
                side_effect=gstore.StoreError({
                    "code": "revision_conflict",
                    "detail": "authority backend flipped while reading"})):
            result = enf._verify_user_limit(facts, governance_dir=gov)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason_code"],
                         "review-debt-limit-read-timeout")
        self.assertIn("revision_conflict", result["reason"])
        self.assertIn("重试", result["remedy"])

    def test_other_store_error_is_a_read_error(self):
        gov = self._gov()
        _write_hot(gov, [_live5()])
        facts = _facts(obligations=_SIXTY)
        facts["state"].update(_limits())
        with mock.patch(
                "decision_repository.read_snapshot",
                side_effect=gstore.StoreError({
                    "code": "manual_intervention",
                    "detail": "cannot read decision-log.md"})):
            result = enf._verify_user_limit(facts, governance_dir=gov)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason_code"],
                         "review-debt-limit-read-error")
        self.assertIn("manual_intervention", result["reason"])

    def test_lock_directory_creation_failure_is_a_read_error(self):
        gov = self._gov()
        _write_hot(gov, [_live5()])
        facts = _facts(obligations=_SIXTY)
        facts["state"].update(_limits())

        def _denied_lock(target, timeout_seconds=10.0):
            raise PermissionError("lock directory is read-only")

        with mock.patch("decision_repository._TargetLock", _denied_lock):
            result = enf._verify_user_limit(facts, governance_dir=gov)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason_code"],
                         "review-debt-limit-read-error")
        self.assertIn("权限", result["remedy"])
        # P3-4: the remedy must name the lock directory, not just the log.
        self.assertIn(gstore.LOCK_DIR_NAME, result["remedy"])


class StreakTests(_CliTestCase):
    """v4a 1.3: walk the log backwards in byte blocks; interruption stops."""

    def test_three_consecutive_over_line_admissions_count_1_2_3(self):
        record_dir = self.tmp / "records"
        streaks = []
        for _ in range(3):
            rc, payload, _ = self._run_cli(
                _facts(obligations=_HEAVY), record_dir=record_dir)
            self.assertEqual(rc, enf.EXIT_ALLOW)
            streaks.append(payload["review_debt"]["over_line_streak"])
        self.assertEqual(streaks, [1, 2, 3])

    def test_one_non_over_admission_resets_the_streak(self):
        record_dir = self.tmp / "records"
        self._run_cli(_facts(obligations=_HEAVY), record_dir=record_dir)
        self._run_cli(_facts(obligations=_HEAVY), record_dir=record_dir)
        _, payload, _ = self._run_cli(_facts(obligations=_LIGHT),
                                      record_dir=record_dir)
        self.assertEqual(payload["review_debt"]["over_line_streak"], 0)
        _, payload, _ = self._run_cli(_facts(obligations=_HEAVY),
                                      record_dir=record_dir)
        self.assertEqual(payload["review_debt"]["over_line_streak"], 1)

    def test_non_admission_records_do_not_break_the_count(self):
        record_dir = self.tmp / "records"
        self._run_cli(_facts(obligations=_HEAVY), record_dir=record_dir)
        self._run_cli(_facts(obligations=_HEAVY), record_dir=record_dir)
        _, payload, _ = self._run_cli(
            _facts("accept-completion", obligations=_HEAVY),
            record_dir=record_dir)
        self.assertEqual(payload["review_debt"]["over_line_streak"], 0)
        _, payload, _ = self._run_cli(_facts(obligations=_HEAVY),
                                      record_dir=record_dir)
        self.assertEqual(payload["review_debt"]["over_line_streak"], 3)

    def test_throttle_or_hard_block_records_stop_the_walk(self):
        for decision in ("THROTTLE", "HARD_BLOCK"):
            with self.subTest(decision=decision):
                record_dir = self.tmp / ("records-" + decision)
                _append_log(record_dir, [
                    _log_row(),
                    _log_row(),
                    _log_row(),
                    _log_row(decision=decision),
                ])
                rc, payload, _ = self._run_cli(
                    _facts(obligations=_HEAVY), record_dir=record_dir)
                self.assertEqual(rc, enf.EXIT_ALLOW)
                self.assertEqual(payload["review_debt"]["over_line_streak"], 1)

    def test_multibyte_block_boundary_parses_without_corruption(self):
        record_dir = self.tmp / "records"
        _append_log(record_dir, [
            {"boundary": "dispatch-execute", "decision": "ALLOW",
             "reason": "审查债默认线只披露并排期补审",
             "review_debt": {"over": True, "disclosure": "中文披露"}},
        ])
        self.assertEqual(
            enf._count_consecutive_over_line(record_dir, block_size=7), 1)

    def test_long_log_tail_is_read_by_blocks(self):
        record_dir = self.tmp / "records"
        noise = [{"boundary": "accept-completion", "decision": "ALLOW",
                  "review_debt": {"over": False}}] * 1500
        _append_log(record_dir, noise + [_log_row(), _log_row()])
        rc, payload, _ = self._run_cli(_facts(obligations=_HEAVY),
                                       record_dir=record_dir)
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertEqual(payload["review_debt"]["over_line_streak"], 3)

    def test_corrupt_json_tail_is_null_with_record_error(self):
        record_dir = self.tmp / "records"
        _append_log(record_dir, [_log_row()])
        with _log_path(record_dir).open("a", encoding="utf-8") as handle:
            handle.write('{"boundary": "dispatch-execute", "deci\n')
        rc, payload, _ = self._run_cli(_facts(obligations=_HEAVY),
                                       record_dir=record_dir)
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertIsNone(payload["review_debt"]["over_line_streak"])
        self.assertTrue(payload.get("record_error"))

    def test_missing_log_counts_as_zero(self):
        record_dir = self.tmp / "records"
        record_dir.mkdir()
        self.assertEqual(enf._count_consecutive_over_line(record_dir), 0)
        rc, payload, _ = self._run_cli(_facts(obligations=_HEAVY),
                                       record_dir=record_dir)
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertEqual(payload["review_debt"]["over_line_streak"], 1)

    def test_unreadable_log_is_null_not_zero(self):
        record_dir = self.tmp / "records"
        record_dir.mkdir()
        _log_path(record_dir).mkdir()  # a directory cannot be read as JSONL
        with self.assertRaises(enf._EnforcementLogError):
            enf._count_consecutive_over_line(record_dir)
        rc, payload, _ = self._run_cli(_facts(obligations=_HEAVY),
                                       record_dir=record_dir)
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertIsNone(payload["review_debt"]["over_line_streak"])
        self.assertIn("record_error", payload)

    def test_throttle_decision_streak_is_zero(self):
        gov = self._gov()
        _write_hot(gov, [_live5()])
        facts = _facts(obligations=_SIXTY)
        facts["state"].update(_limits())
        _, payload, _ = self._run_cli(facts, gov=gov)
        self.assertEqual(payload["decision"], "THROTTLE")
        self.assertEqual(payload["review_debt"]["over_line_streak"], 0)

    def test_non_admission_current_decision_streak_is_zero(self):
        record_dir = self.tmp / "records"
        self._run_cli(_facts(obligations=_HEAVY), record_dir=record_dir)
        _, payload, _ = self._run_cli(
            _facts("accept-completion", obligations=_HEAVY),
            record_dir=record_dir)
        self.assertEqual(payload["review_debt"]["over_line_streak"], 0)


class AntiBacklogTests(_CliTestCase):
    """K4 keeps the task-scoped ledger faces (V6 / layer-1 / V1)."""

    def test_layer_one_reads_unresolved_reviews_not_review_obligations(self):
        review = [{"task_id": "T-1", "blocking": True, "closed": False}]
        rc, payload, _ = self._run_cli(
            _facts("dispatch-execute", unresolved=review))
        self.assertEqual(rc, enf.EXIT_HARD_BLOCK)
        self.assertEqual(payload["reason_code"],
                         "unresolved-blocking-review")
        self.assertIs(payload["limit_applicable"], True)
        # The same-shaped row inside review_obligations does NOT trigger
        # the layer-1 rule (enforcement.py: state.unresolved_reviews only).
        obligation = [{"id": "R2-T9", "severity": 5, "age_days": 0,
                       "task_id": "T-1", "blocking": True, "closed": False}]
        rc, payload, _ = self._run_cli(
            _facts("dispatch-execute", obligations=obligation))
        self.assertEqual(rc, enf.EXIT_ALLOW)
        self.assertNotEqual(payload.get("reason_code"),
                            "unresolved-blocking-review")

    def test_v6_stale_needs_change_without_revisit_still_fails(self):
        sequence = [{"id": "REVIEW-FIX-901-R0", "task_ref": "FIX-901",
                     "conclusion": "NEEDS_CHANGE",
                     "date": (date.today() - timedelta(days=2)).isoformat()}]
        result = vw.check_review_closure(
            review_sequence=sequence,
            plan_tracker_completed={"FIX-901": True})
        self.assertEqual(result["verdict"], "FAIL")
        self.assertIn("V6", {v["rule"] for v in result["violations"]})

    def test_v1_blocked_terminal_defers_to_v7a(self):
        # FIX-690 K2: a BLOCKED final state is no longer a V1 violation by
        # itself — the at-limit exit judgment is V7a (design redo-k2.r5
        # §3.9; DEC-592 item (1), DEC-638, DEC-640, P11).  No goal line
        # exists in this fixture, so V7 is silent too.
        sequence = [{"id": "REVIEW-FIX-902-R0", "task_ref": "FIX-902",
                     "conclusion": "BLOCKED",
                     "date": date.today().isoformat()}]
        result = vw.check_review_closure(
            review_sequence=sequence,
            plan_tracker_completed={"FIX-902": True})
        self.assertNotIn("V1", {v["rule"] for v in result["violations"]})
        self.assertEqual(result["verdict"], "PASS", result["reason"])

    def test_v1_completed_task_with_nonterminal_round_still_fails(self):
        sequence = [{"id": "REVIEW-FIX-903-R0", "task_ref": "FIX-903",
                     "conclusion": "NEEDS_CHANGE",
                     "date": date.today().isoformat()}]
        result = vw.check_review_closure(
            review_sequence=sequence,
            plan_tracker_completed={"FIX-903": True})
        self.assertEqual(result["verdict"], "FAIL")
        self.assertIn("V1", {v["rule"] for v in result["violations"]})


class M57DisplayTests(unittest.TestCase):
    """M5.7 shows the review-debt line conditionally (batch 2 landed)."""

    def test_review_debt_line_is_conditional_in_m57(self):
        path = (_REPO_ROOT / "skills" / "software-project-governance"
                / "references" / "behavior-protocol.md")
        text = path.read_text(encoding="utf-8")
        start = text.index("### M5.7 进度简报")
        end = text.index("### M5.8", start)
        section = text[start:end]
        self.assertIn("用户上限：已设置 N（DEC-n）", section)
        self.assertIn("审查债：N（默认线 100／用户上限 N）", section)
        self.assertIn("未设上限时只写默认线 100", section)
        self.assertIn("括号内是上限值", section)
        self.assertIn("前面的 N 是当前审查债积分", section)
        # DEC-609 item (3): M5.7 takes the latest limit-applicable output.
        self.assertIn("limit_applicable", section)
        self.assertIn("上限适用动作", section)
        # P2-A: a null review_debt never refreshes the two lines, and the
        # resume instruction uses the same take-rule.
        self.assertIn("`review_debt` 为 null 的输出", section)
        self.assertIn("不刷新这两行", section)
        self.assertIn("第一次上限适用动作", section)
        self.assertIn("按上面的取数规则取值", section)
        # P3-8: declarative wording, not "请写".
        self.assertIn("已设上限时写该用户上限", section)
        self.assertNotIn("请写", section)
        self.assertIn("未运行 `enforcement-check` 时", section)
        self.assertIn("不显示", section)
        # P3-5: record_error is carried by the decision output, not written
        # by the coordinator.
        self.assertIn("由该次决定输出携带", section)


class ContractDocumentationTests(unittest.TestCase):
    """DEC-609: the facts fields and the M5.7 take-rule are contractual."""

    def test_coordinator_must_usage_documents_the_limit_fields(self):
        path = (_REPO_ROOT / "skills" / "software-project-governance"
                / "references" / "behavior-contract-details.md")
        text = path.read_text(encoding="utf-8")
        marker = "**Coordinator MUST 用法**"
        start = text.index(marker)
        paragraph = text[start:text.index("\n\n", start)]
        self.assertIn("state.review_debt_budget_user_limit", paragraph)
        self.assertIn("state.review_debt_budget_source", paragraph)
        self.assertIn("用户", paragraph)
        self.assertIn("决定记录", paragraph)
        self.assertIn("两个准入边界", paragraph)
        self.assertIn("limit_applicable", paragraph)
        self.assertIn("`review_debt` 非 null", paragraph)
        self.assertIn("WIP 豁免只对", paragraph)
        # P3-a: the old misleading "非 WIP" bracket must be gone.
        self.assertNotIn("非白名单通道、非 WIP", paragraph)

    def test_facts_help_documents_the_limit_fields(self):
        parser = argparse.ArgumentParser()
        enf.add_enforcement_check_arguments(parser)
        help_text = parser.format_help()
        self.assertIn("review_debt_budget_user_limit", help_text)
        self.assertIn("review_debt_budget_source", help_text)


if __name__ == "__main__":
    unittest.main()
