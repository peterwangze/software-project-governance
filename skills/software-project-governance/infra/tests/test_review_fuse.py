"""FIX-657 — review-fuse strict checks (M1/M2): escalation-record judgments.

TDD red-first: the negative cases below fail on the baseline because the
current Check 30 either reports nothing for the shape or reports the old
global-round V3 wording. They go green once ``checks/review_fuse.py`` and the
``check_review_closure`` wiring land.

Fixture path conventions (design: REL-111 addendum-1 §11.2, addendum-2 §3.2):
  * ``review_sequence`` entries may carry ``gate`` (gate attribution),
    ``unit`` (a VERIFIED machine binding — its presence is F1 4a(i), so a
    BLOCKED receipt carrying ``unit`` requires a recovery record),
    ``awaiting_user``, ``ledger_ts``, ``filename`` and ``chain``.
  * ``escalation_records`` carries explicit fixtures:
    questions / decisions / units / events / resolution_files, plus
    ``unreadable`` (simulated unreadable originals) and ``roots_differ``
    (simulated different-root evidence, B1).
  * Passing ``review_sequence`` never reads live originals.
  * Sheet ``registered_at`` (09:30Z) postdates every trigger receipt's
    ledger timestamp (08:00Z..08:50Z) per B3: the ordering check compares
    against the receipt named by ``refs.trigger_review``.
"""

import hashlib
import json
import os
import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_INFRA_DIR) not in sys.path:
    sys.path.insert(0, str(_INFRA_DIR))

import verify_workflow as vw  # noqa: E402
import health_review_sections  # noqa: E402

# Fixture day of this module. FIXED literals on purpose: they are not derived
# from the factory effective-date constant, so no case depends on where that
# constant sits (v3 decoupling — every fixture-path class pins the effective
# date itself, see _EffectiveDatePinnedMixin).
LATE = "2026-12-11"
TS = "2026-12-11T08:%02d:00+00:00"


def _entry(task, rnd, conclusion, *, gate=None, unit=None, awaiting_user=None,
           chain=None, date=None, ledger_min=0, ts=None, registered_round=None):
    entry = {
        "id": f"REVIEW-{task}-R{rnd}",
        "task_ref": task,
        "conclusion": conclusion,
        "date": date or LATE,
        "ledger_ts": ts or (TS % (ledger_min,)),
        "filename": f"review-{task}-R{rnd}.md",
    }
    if registered_round is not None:
        entry["registered_round"] = registered_round
    if gate is not None:
        entry["gate"] = gate
    if unit is not None:
        entry["unit"] = unit
    if awaiting_user is not None:
        entry["awaiting_user"] = awaiting_user
    if chain is not None:
        entry["chain"] = chain
    return entry


def _sheet(qid, *, state="answered", first="拆小后重做并重新送审", second="不接受",
           trigger, escalation_record=None, registered_at=LATE + "T09:30:00+00:00",
           last_asked_at=LATE + "T07:30:00+00:00", task="FIX-900",
           gate="G6", unit="U1", history=None):
    refs = {"task": task, "trigger_review": trigger}
    if escalation_record:
        refs["escalation_record"] = escalation_record
    if gate:
        refs["gate"] = gate
    if unit:
        refs["unit"] = unit
    return {
        "id": qid, "shape": "F-02", "state": state,
        "answers": ({"1": first, "2": second} if state == "answered" else {}),
        "history": history if history is not None else (
            [{"result": "answered", "at": LATE + "T10:00:00+00:00"}]
            if state == "answered" else []),
        "registered_at": registered_at,
        "last_asked_at": last_asked_at if state in ("asked", "answered") else None,
        "refs": refs,
    }


def _decision(did, qid, *, decider="用户", day=LATE, content=None):
    content = content or f"按提问单 {qid} 的答复处置。"
    return {"id": did, "date": day, "decider": decider,
            "content": f"{content}（引用 {qid}）",
            "cells": [did, day, decider, content]}


def _chain_records(sheet="Q-0100", decision="DEC-600", trigger="REVIEW-FIX-900-R3",
                   escalation_record=None, day=None, task="FIX-900", gate="G6"):
    """Chain records dated on ``day`` (default: the shared LATE fixture day).
    Ruling-R1 regression fixtures need early dates so the chain ordering
    checks (decision day >= continuation rounds) hold against rounds dated
    before the FIX-657 effective date. ``task``/``gate`` feed the sheet's
    refs so a chain can be aimed at a specific task's BLOCKED receipt."""
    if day is None:
        return {"questions": [_sheet(sheet, trigger=trigger,
                                     escalation_record=escalation_record,
                                     task=task, gate=gate)],
                "decisions": [_decision(decision, sheet)],
                "units": {}, "events": [], "resolution_files": {}}
    return {"questions": [_sheet(sheet, trigger=trigger,
                                 escalation_record=escalation_record,
                                 registered_at=day + "T09:30:00+00:00",
                                 last_asked_at=day + "T07:30:00+00:00",
                                 history=[{"result": "answered",
                                           "at": day + "T10:00:00+00:00"}],
                                 task=task, gate=gate)],
            "decisions": [_decision(decision, sheet, day=day)],
            "units": {}, "events": [], "resolution_files": {}}


def _accept_records(task, rnd, sheet="Q-0102", decision="DEC-602", gate="G7"):
    return {"questions": [_sheet(sheet, first="按降级收下、不再返工",
                                 second="接受降级",
                                 trigger=f"REVIEW-{task}-R{rnd}", gate=gate,
                                 unit=None, task=task)],
            "decisions": [_decision(decision, sheet)],
            "units": {}, "events": [], "resolution_files": {}}


def _rules(items):
    return sorted({i.get("rule") for i in items})


def _fuse_face(res):
    """熔断面：规则 V3、V3E、V3U 的违规，规则 V3、V3E、V3H 的警告，披露。
    任务级规则（V1 等）不在其内。"""
    return ([v for v in res["violations"] if v["rule"] in ("V3", "V3E", "V3U")],
            [w for w in res["warnings"]
             if w["rule"] in ("V3", "V3E", "V3H")],
            list(res.get("disclosures") or []))


def _readable_records(**extra):
    """可读且为空的原件夹具。``unreadable``、``roots_differ``，或替换单类原件
    的键（如 ``decisions=None``），由调用方叠加。"""
    records = {"questions": [], "decisions": [], "units": {}, "events": [],
               "resolution_files": {}}
    records.update(extra)
    return records


SHEET_UNREADABLE = "pending-questions.json unreadable"
DECISIONS_UNREADABLE = "decision snapshot unreadable: boom"


def _patch_effective(day):
    """Patch the fuse effective date (native single-test device, per design)."""
    from checks import review_fuse
    return mock.patch.object(review_fuse,
                             "FIX657_ESCALATION_RECORD_EFFECTIVE_DATE", day)


def _frozen_today(day=LATE):
    """Freeze Check 30's ``date.today()`` at ``day`` for one test body.

    REL-113 B5 (B2 receipt): V6's 24h window compares ``date.today()`` with
    the terminal round date + the window. The fixed-date fixtures below
    (``LATE = 2026-12-11``) went red once the wall clock passed their
    deadline; the product judgment is untouched — the test pins the clock
    instead of widening the window or setting ``SPG_REVIEW_REVISIT_WINDOW``.
    Scoped to the calling ``with`` block only.
    """
    from checks import review_domain
    year, month, dom = (int(part) for part in str(day).split("-"))

    class _FrozenDate(date):
        @classmethod
        def today(cls):
            return cls(year, month, dom)

    return mock.patch.object(review_domain, "date", _FrozenDate)


class _EffectiveDatePinnedMixin:
    """Class-level default pin of the fuse effective date (v3 decoupling).

    Every fixture-path class starts from ``date(2026, 1, 1)``, so no case can
    depend on the factory constant: re-dating the constant (DEC-546) only
    moves the literal pin test (``FuseUnitTests.test_effective_date_constant``).
    A case that needs the pre-effective side pins ``date(2026, 12, 20)`` inside
    its own body — the inner patch wins over this one.
    """

    def setUp(self):
        patcher = _patch_effective(date(2026, 1, 1))
        patcher.start()
        self.addCleanup(patcher.stop)


class FuseFixtureTests(_EffectiveDatePinnedMixin, unittest.TestCase):
    """Negative/positive shapes judged purely from review_sequence fixtures."""

    def check(self, entries, records=None):
        kw = {} if records is None else {"escalation_records": records}
        return vw.check_review_closure(review_sequence=entries, **kw)

    def test_n2_fuse_continuation_names_fuse_round_and_followers(self):
        # R0-R4 NEEDS_CHANGE, nothing else. M1 row 7: FAIL V3 (fuse ran on)
        # naming the fuse round R3 and the follower R4; the text explains how
        # it clears (J3 sentence included).
        res = self.check([_entry("FIX-900", n, "NEEDS_CHANGE", gate="G6")
                          for n in range(5)])
        v3 = [v for v in res["violations"] if v["rule"] == "V3"]
        self.assertEqual(len(v3), 1, res["violations"])
        self.assertIn("R3", v3[0]["reason"])
        self.assertIn("R4", v3[0]["reason"])
        self.assertIn("no BLOCKED escalation", v3[0]["reason"])
        self.assertIn("This clears as soon as a BLOCKED receipt is on this line",
                      v3[0]["reason"])
        self.assertIn("V3E", v3[0]["reason"])

    def test_n13_original_group_segments_only_at_r2(self):
        # C4 original group: R2 NEEDS_CHANGE + same-round BLOCKED with a
        # complete chain; the segment ends at R2, R6 is the new segment's
        # fuse round, R7 (immediate next) BLOCKED without a sheet -> one V3E.
        entries = [_entry("FIX-900", 0, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-900", 1, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-900", 2, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-900", 2, "BLOCKED", gate="G6"),
                   _entry("FIX-900", 3, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-900", 4, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-900", 5, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-900", 6, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-900", 7, "BLOCKED", gate="G6")]
        res = self.check(entries, _chain_records(trigger="REVIEW-FIX-900-R2"))
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        v3 = [v for v in res["violations"] if v["rule"] == "V3"]
        self.assertEqual(len(v3), 0, res["violations"])
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertIn("R7", v3e[0]["reason"])
        self.assertIn("F-02 sheet", v3e[0]["reason"])

    def test_n13_control_group_counts_continue_without_r2_chain(self):
        # C4 control group: drop R2's chain -> no segmentation, R3 is the
        # fuse round, R4/R5 are post-fuse rounds -> V3 (row 7), plus the
        # row-9 hint WARN for the un-chained R2 BLOCKED.
        entries = [_entry("FIX-900", 0, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-900", 1, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-900", 2, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-900", 2, "BLOCKED", gate="G6"),
                   _entry("FIX-900", 3, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-900", 4, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-900", 5, "NEEDS_CHANGE", gate="G6")]
        res = self.check(entries)
        v3 = [v for v in res["violations"] if v["rule"] == "V3"]
        self.assertEqual(len(v3), 1, res["violations"])
        self.assertIn("R3", v3[0]["reason"])
        self.assertIn("R4", v3[0]["reason"])
        self.assertIn("R5", v3[0]["reason"])
        hints = [w for w in res["warnings"]
                 if "no escalation sheet naming it" in w["reason"]]
        self.assertEqual(len(hints), 1, res["warnings"])

    def test_s15_aborted_only_round_row4_fuse_not_escalated(self):
        # B4: an ABORTED-only round does not trigger row 7; the shape stays
        # row 4 (fuse reached, escalation missing: BLOCKED receipt, sheet).
        res = self.check([_entry("FIX-900", 0, "NEEDS_CHANGE", gate="G6"),
                          _entry("FIX-900", 1, "NEEDS_CHANGE", gate="G6"),
                          _entry("FIX-900", 2, "NEEDS_CHANGE", gate="G6"),
                          _entry("FIX-900", 3, "NEEDS_CHANGE", gate="G6"),
                          _entry("FIX-900", 4, "ABORTED", gate="G6")])
        v3 = [v for v in res["violations"] if v["rule"] == "V3"]
        self.assertEqual(len(v3), 1, res["violations"])
        self.assertIn("R3", v3[0]["reason"])
        self.assertIn("fuse reached", v3[0]["reason"])
        self.assertNotIn("no BLOCKED escalation", v3[0]["reason"])

    def test_n3_over_limit_pass_reports_only_v3e_row2(self):
        # C2: a post-limit pass with neither an acceptance record nor a later
        # chain-valid BLOCKED reports ONLY the row-2 V3E — no row-4/7 V3.
        res = self.check([_entry("FIX-902", n, "NEEDS_CHANGE", gate="G7")
                          for n in range(4)]
                         + [_entry("FIX-902", 4, "APPROVED", gate="G7")])
        self.assertEqual(_rules(res["violations"]), ["V3E"], res["violations"])
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1)
        self.assertIn("R4", v3e[0]["reason"])
        self.assertIn("ask the user whether to accept degraded delivery",
                      v3e[0]["reason"])
        self.assertEqual([w for w in res["warnings"]
                          if w["rule"] in ("V3", "V3E")], [])

    def test_s18_over_limit_pass_followed_by_nc_still_one_v3e(self):
        # C2 with a follower NEEDS_CHANGE: still only the row-2 V3E.
        res = self.check([_entry("FIX-902", n, "NEEDS_CHANGE", gate="G7")
                          for n in range(4)]
                         + [_entry("FIX-902", 4, "APPROVED", gate="G7"),
                            _entry("FIX-902", 5, "NEEDS_CHANGE", gate="G7")])
        self.assertEqual(_rules(res["violations"]), ["V3E"], res["violations"])
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1)
        self.assertIn("R4", v3e[0]["reason"])

    def test_row10_pre_limit_blocked_latest_without_sheet_adds_warn(self):
        res = self.check([_entry("FIX-656", 1, "NEEDS_CHANGE", gate="G6"),
                          _entry("FIX-656", 2, "NEEDS_CHANGE", gate="G6"),
                          _entry("FIX-656", 3, "BLOCKED", gate="G6")])
        warns = [w for w in res["warnings"] if "no escalation sheet" in w["reason"]
                 and "latest" in w["reason"]]
        self.assertEqual(len(warns), 1, res["warnings"])
        self.assertEqual(warns[0]["rule"], "V3E")

    def test_row10_awaiting_user_no_extra_output(self):
        res = self.check([_entry("FIX-656", 1, "NEEDS_CHANGE", gate="G6"),
                          _entry("FIX-656", 2, "NEEDS_CHANGE", gate="G6"),
                          _entry("FIX-656", 3, "BLOCKED", gate="G6",
                                 awaiting_user=True)])
        self.assertEqual([w for w in res["warnings"]
                          if w["rule"] in ("V3", "V3E")], [])


class FuseRecordsTests(_EffectiveDatePinnedMixin, unittest.TestCase):
    """Shapes that need escalation_records fixtures (sheets/decisions/events)."""

    def check(self, entries, records):
        return vw.check_review_closure(review_sequence=entries,
                                       escalation_records=records)

    def test_s17_over_limit_pass_cleared_by_later_chain(self):
        # R4 over-limit pass without acceptance; R5 NC; R6 BLOCKED with a
        # complete chain (sheet cites R4); R7 pass. Zero violations; one
        # late-escalation WARN counting R4, R5 (2 rounds).
        entries = [_entry("FIX-902", n, "NEEDS_CHANGE", gate="G7")
                   for n in range(4)]
        entries += [_entry("FIX-902", 4, "APPROVED", gate="G7", ledger_min=10),
                    _entry("FIX-902", 5, "NEEDS_CHANGE", gate="G7", ledger_min=20),
                    _entry("FIX-902", 6, "BLOCKED", gate="G7", ledger_min=30),
                    _entry("FIX-902", 7, "APPROVED", gate="G7", ledger_min=40)]
        records = _chain_records(sheet="Q-0103", decision="DEC-603",
                                 trigger="REVIEW-FIX-902-R4")
        records["questions"][0]["refs"] = {"task": "FIX-902", "gate": "G7",
                                           "trigger_review": "REVIEW-FIX-902-R4"}
        res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        late = [w for w in res["warnings"] if "escalated" in w["reason"]
                and "late" in w["reason"]]
        self.assertEqual(len(late), 1, res["warnings"])
        self.assertEqual(late[0]["rule"], "V3")
        self.assertIn("R4", late[0]["reason"])
        self.assertIn("R5", late[0]["reason"])

    def test_f2c_degraded_then_review_v3e_and_c5_warn(self):
        entries = [_entry("FIX-902", n, "NEEDS_CHANGE", gate="G7")
                   for n in range(4)]
        entries += [_entry("FIX-902", 4, "APPROVED", gate="G7", ledger_min=10),
                    _entry("FIX-902", 5, "NEEDS_CHANGE", gate="G7", ledger_min=20)]
        res = self.check(entries, _accept_records("FIX-902", 4))
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertIn("R5", v3e[0]["reason"])
        self.assertIn("new task ID", v3e[0]["reason"])
        c5 = [w for w in res["warnings"] if "accepted as degraded" in w["reason"]]
        self.assertEqual(len(c5), 1, res["warnings"])
        self.assertEqual(c5[0]["rule"], "V3")

    def test_f2d_released_by_chain_warn_carries_v3e_rule(self):
        # C3: the released-form WARN carries rule number V3E.
        entries = [_entry("FIX-902", n, "NEEDS_CHANGE", gate="G7")
                   for n in range(4)]
        entries += [_entry("FIX-902", 4, "APPROVED", gate="G7", ledger_min=10),
                    _entry("FIX-902", 5, "NEEDS_CHANGE", gate="G7", ledger_min=20),
                    _entry("FIX-902", 6, "BLOCKED", gate="G7", ledger_min=30),
                    _entry("FIX-902", 7, "APPROVED", gate="G7", ledger_min=40)]
        records = _accept_records("FIX-902", 4, sheet="Q-0102", decision="DEC-602")
        records["questions"].append(_sheet("Q-0103", trigger="REVIEW-FIX-902-R6",
                                           gate="G7", unit=None, task="FIX-902"))
        records["decisions"].append(_decision("DEC-603", "Q-0103"))
        res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        released = [w for w in res["warnings"]
                    if "followed the accepted-degraded" in w["reason"]]
        self.assertEqual(len(released), 1, res["warnings"])
        self.assertEqual(released[0]["rule"], "V3E")
        self.assertIn("R6", released[0]["reason"])
        self.assertIn("Q-0103", released[0]["reason"])
        self.assertIn("DEC-603", released[0]["reason"])
        c5 = [w for w in res["warnings"] if "accepted as degraded" in w["reason"]]
        self.assertEqual(len(c5), 1)

    def test_f2e_released_by_user_decision_row(self):
        entries = [_entry("FIX-902", n, "NEEDS_CHANGE", gate="G7")
                   for n in range(4)]
        entries += [_entry("FIX-902", 4, "APPROVED", gate="G7", ledger_min=10),
                    _entry("FIX-902", 5, "NEEDS_CHANGE", gate="G7", ledger_min=20)]
        records = _accept_records("FIX-902", 4, sheet="Q-0102", decision="DEC-602")
        records["decisions"].append({
            "id": "DEC-604", "date": LATE, "decider": "用户",
            "content": "R5 的续审按用户决定收尾；引用 Q-0102；涉及 REVIEW-FIX-902-R5。",
            "cells": []})
        with _frozen_today():
            res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        released = [w for w in res["warnings"]
                    if "released by DEC-604" in w["reason"]]
        self.assertEqual(len(released), 1, res["warnings"])
        self.assertEqual(released[0]["rule"], "V3E")

    def test_f2f_coordinator_decision_does_not_release(self):
        entries = [_entry("FIX-902", n, "NEEDS_CHANGE", gate="G7")
                   for n in range(4)]
        entries += [_entry("FIX-902", 4, "APPROVED", gate="G7", ledger_min=10),
                    _entry("FIX-902", 5, "NEEDS_CHANGE", gate="G7", ledger_min=20)]
        records = _accept_records("FIX-902", 4)
        records["decisions"].append({
            "id": "DEC-605", "date": LATE, "decider": "Coordinator",
            "content": "引用 Q-0102；涉及 REVIEW-FIX-902-R5。", "cells": []})
        res = self.check(entries, records)
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])

    def test_f2g_aborted_only_round_after_degraded_pass_zero_output(self):
        entries = [_entry("FIX-902", n, "NEEDS_CHANGE", gate="G7")
                   for n in range(4)]
        entries += [_entry("FIX-902", 4, "APPROVED", gate="G7", ledger_min=10),
                    _entry("FIX-902", 5, "ABORTED", ledger_min=20)]
        res = self.check(entries, _accept_records("FIX-902", 4))
        self.assertEqual(res["violations"], [], res["violations"])
        self.assertEqual([w for w in res["warnings"]
                          if w["rule"].startswith("V3")
                          and "followed the accepted-degraded" in w["reason"]], [])

    def test_f2h_unreleased_blocked_without_sheet(self):
        entries = [_entry("FIX-902", n, "NEEDS_CHANGE", gate="G7")
                   for n in range(4)]
        entries += [_entry("FIX-902", 4, "APPROVED", gate="G7", ledger_min=10),
                    _entry("FIX-902", 5, "NEEDS_CHANGE", gate="G7", ledger_min=20),
                    _entry("FIX-902", 6, "BLOCKED", gate="G7", ledger_min=30)]
        res = self.check(entries, _accept_records("FIX-902", 4))
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertIn("R6", v3e[0]["reason"])

    def test_s14_missing_sheet_then_registered_clears(self):
        base = [_entry("FIX-900", n, "NEEDS_CHANGE", gate="G6") for n in range(5)]
        blocked = _entry("FIX-900", 5, "BLOCKED", gate="G6", ledger_min=30)
        res = self.check(base + [blocked],
                         _chain_records(sheet="Q-0100", decision="DEC-600"))
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertIn("F-02 sheet", v3e[0]["reason"])
        # Step 2: register a sheet naming R5 (in progress is enough).
        records = {"questions": [_sheet("Q-0101", state="registered",
                                        trigger="REVIEW-FIX-900-R5",
                                        registered_at="2026-12-11T09:30:00+00:00",
                                        last_asked_at=None, history=[])],
                   "decisions": [], "units": {}, "events": [],
                   "resolution_files": {}}
        res2 = self.check(base + [blocked], records)
        self.assertEqual([v for v in res2["violations"]
                          if v["rule"].startswith("V3")],
                         [], res2["violations"])  # V1 stays as-is
        late = [w for w in res2["warnings"] if "late" in w["reason"]]
        self.assertEqual(len(late), 1, res2["warnings"])

    def test_s3_two_step_v3_then_late_escalation_warn(self):
        step1 = [_entry("FIX-900", n, "NEEDS_CHANGE", gate="G6") for n in range(5)]
        res1 = self.check(step1, {"questions": [], "decisions": [], "units": {},
                                  "events": [], "resolution_files": {}})
        self.assertEqual(
            len([v for v in res1["violations"] if v["rule"] == "V3"]), 1)
        entries = step1 + [_entry("FIX-900", 5, "BLOCKED", gate="G6", ledger_min=30),
                           _entry("FIX-900", 6, "APPROVED", gate="G6", ledger_min=40)]
        res2 = self.check(entries, _chain_records(sheet="Q-0100",
                                                  decision="DEC-600",
                                                  trigger="REVIEW-FIX-900-R5"))
        self.assertEqual(res2["violations"], [], res2["violations"])
        late = [w for w in res2["warnings"] if "late" in w["reason"]]
        self.assertEqual(len(late), 1, res2["warnings"])
        self.assertIn("R4", late[0]["reason"])

    def test_s1_aborted_intervening_counts_late_one(self):
        entries = [_entry("FIX-900", n, "NEEDS_CHANGE", gate="G6")
                   for n in range(4)]
        entries += [_entry("FIX-900", 4, "ABORTED", gate="G6", ledger_min=20),
                    _entry("FIX-900", 5, "BLOCKED", gate="G6", ledger_min=30),
                    _entry("FIX-900", 6, "APPROVED", gate="G6", ledger_min=40)]
        res = self.check(entries, _chain_records(sheet="Q-0100",
                                                 decision="DEC-600",
                                                 trigger="REVIEW-FIX-900-R5"))
        self.assertEqual(res["violations"], [], res["violations"])
        late = [w for w in res["warnings"] if "late" in w["reason"]]
        self.assertEqual(len(late), 1, res["warnings"])
        self.assertEqual(late[0]["rule"], "V3")

    def test_s16_multiple_blocked_earliest_valid_ends_segment(self):
        # Design S16: R0-R4 NC (fuse R3), R5 BLOCKED without a sheet, R6 NC,
        # R7 BLOCKED with the complete chain, R8 APPROVED. The earliest
        # chain-valid BLOCKED (R7) ends the segment; R5 only hints; the late
        # escalation counts R4, R5, R6 (3 rounds).
        entries = [_entry("FIX-900", n, "NEEDS_CHANGE", gate="G6")
                   for n in range(5)]
        entries += [_entry("FIX-900", 5, "BLOCKED", gate="G6", ledger_min=30),
                    _entry("FIX-900", 6, "NEEDS_CHANGE", gate="G6", ledger_min=40),
                    _entry("FIX-900", 7, "BLOCKED", gate="G6", ledger_min=50),
                    _entry("FIX-900", 8, "APPROVED", gate="G6", ledger_min=60)]
        records = _chain_records(sheet="Q-0100", decision="DEC-600",
                                 trigger="REVIEW-FIX-900-R7")
        res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        late = [w for w in res["warnings"] if "late" in w["reason"]]
        self.assertEqual(len(late), 1, res["warnings"])
        self.assertIn("R4", late[0]["reason"])
        noask = [w for w in res["warnings"] if "no escalation sheet naming it"
                 in w["reason"]]
        self.assertEqual(len(noask), 1, res["warnings"])
        # 裁定第 3 轮 Q4：第 9 行的提示与晚升级 WARN 同在一段——一段只计一次。
        self.assertEqual(res["stats"]["judged_segments"], 1, res["stats"])

    def test_s16_awaiting_user_blocked_before_chain_gets_no_hint(self):
        # 裁定第 2 轮第 6 节第 1 条第三处（裁定第 3 轮 Q5）：到限后的提示也是
        # 「第 9 行的提示」，第 9 行的三个分支随之适用——B 带 awaiting_user 时无
        # 输出。S16 夹具的 R5 加 awaiting_user：只剩晚升级 WARN 一条。
        entries = [_entry("FIX-900", n, "NEEDS_CHANGE", gate="G6")
                   for n in range(5)]
        entries += [_entry("FIX-900", 5, "BLOCKED", gate="G6", ledger_min=30,
                           awaiting_user=True),
                    _entry("FIX-900", 6, "NEEDS_CHANGE", gate="G6", ledger_min=40),
                    _entry("FIX-900", 7, "BLOCKED", gate="G6", ledger_min=50),
                    _entry("FIX-900", 8, "APPROVED", gate="G6", ledger_min=60)]
        records = _chain_records(sheet="Q-0100", decision="DEC-600",
                                 trigger="REVIEW-FIX-900-R7")
        res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        fuse_warns = [w for w in res["warnings"]
                      if w["rule"] in ("V3", "V3E", "V3H")]
        self.assertEqual(len(fuse_warns), 1, res["warnings"])
        self.assertIn("late", fuse_warns[0]["reason"])
        self.assertEqual(res["stats"]["valid_chains"], 1, res["stats"])

    def test_k2_awaiting_user_pre_limit_blocked_unverifiable(self):
        # 裁定第 4 轮 K2（Q1）：到限前的 BLOCKED 带 awaiting_user、又是任务最新
        # 一轮时，第 9、10 行都没有输出，这一份不要原件——原件取不到也不置
        # 「无法核对」，零输出。冻结第二版一刀切（受判且原件取不到就置），a 至
        # e 各多发一条 V3U。f 至 j 是对照，两版相同。k2prime 两组是同批建议
        # K2′：任务最新一轮、不带 awaiting_user 的 BLOCKED 只看提问单——提问单
        # 可读而决定快照取不到时按第 10 行判（没有提问单指名则一条 WARN，有则
        # 零输出），不发 V3U。共同断言只看熔断面；任务级 V1 照旧不计。
        invalid_q = {"questions": SHEET_UNREADABLE}
        invalid_d = {"decisions": DECISIONS_UNREADABLE}

        def assert_zero_face(res):
            vio, warn, disc = _fuse_face(res)
            self.assertEqual((vio, warn, disc), ([], [], []), res)

        def latest_blocked(task, **extra):
            return _entry(task, 0, "BLOCKED", **extra)

        def followed(task):
            # 带 awaiting_user 的 BLOCKED，其后同线还有轮次
            return [_entry(task, 0, "BLOCKED", gate="G6", awaiting_user=True),
                    _entry(task, 1, "NEEDS_CHANGE", gate="G6", ledger_min=10),
                    _entry(task, 2, "APPROVED", gate="G6", ledger_min=20)]

        # a 至 e：第 3 版零输出，不置「无法核对」。
        zero_groups = (
            ("a-unbound-single-round-sheet-invalid", "FIX-950",
             [_entry("FIX-950", 0, "BLOCKED", awaiting_user=True)],
             _readable_records(unreadable=dict(invalid_q))),
            ("b-unbound-single-round-decisions-unavailable", "FIX-951",
             [_entry("FIX-951", 0, "BLOCKED", awaiting_user=True)],
             _readable_records(decisions=None, unreadable=dict(invalid_d))),
            ("c-unbound-single-round-roots-differ", "FIX-952",
             [_entry("FIX-952", 0, "BLOCKED", awaiting_user=True)],
             _readable_records(roots_differ=True)),
            ("d-gate-bound-latest-round-sheet-invalid", "FIX-953",
             [latest_blocked("FIX-953", gate="G6", awaiting_user=True)],
             _readable_records(unreadable=dict(invalid_q))),
            ("e-one-rework-then-latest-round-sheet-invalid", "FIX-954",
             [_entry("FIX-954", 0, "NEEDS_CHANGE"),
              _entry("FIX-954", 1, "BLOCKED", awaiting_user=True,
                     ledger_min=10)],
             _readable_records(unreadable=dict(invalid_q))),
        )
        for case, _task, entries, records in zero_groups:
            with self.subTest(case=case):
                res = self.check(entries, records)
                assert_zero_face(res)
                self.assertEqual(res["stats"]["judged_segments"], 0,
                                 res["stats"])
                self.assertEqual(res["stats"]["unverified_reads"], 0,
                                 res["stats"])
        # f（对照）：不带 awaiting_user，提问单格式无效——V3U 一条，没有别的输出。
        with self.subTest(case="f-control-no-awaiting-user-sheet-invalid"):
            res = self.check([latest_blocked("FIX-955", gate="G6")],
                             _readable_records(unreadable=dict(invalid_q)))
            vio, warn, disc = _fuse_face(res)
            self.assertEqual([v["rule"] for v in vio], ["V3U"], vio)
            self.assertEqual((warn, disc), ([], []), res)
        # g（对照）：带 awaiting_user，其后同线还有轮次，提问单格式无效——第 9
        # 行的形状：分不分段要看链，取不到就核不了，V3U 一条，没有别的输出。
        with self.subTest(case="g-control-awaiting-user-with-later-rounds"):
            res = self.check(followed("FIX-956"),
                             _readable_records(unreadable=dict(invalid_q)))
            vio, warn, disc = _fuse_face(res)
            self.assertEqual([v["rule"] for v in vio], ["V3U"], vio)
            self.assertEqual((warn, disc), ([], []), res)
        # h（对照）：带 awaiting_user，提问单格式无效，日期 2026-12-01，钉生效日
        # 12-20——段不受判，零输出，没有 V3U。
        with self.subTest(case="h-control-pre-effective-date"):
            day = "2026-12-01"
            entries = [_entry("FIX-957", 0, "BLOCKED", gate="G6",
                              awaiting_user=True, date=day,
                              ts=day + "T08:00:00+00:00")]
            with _patch_effective(date(2026, 12, 20)):
                res = self.check(entries,
                                 _readable_records(unreadable=dict(invalid_q)))
            assert_zero_face(res)
        # i（对照）：带 awaiting_user，原件可读，其后有轮次，链成立——零输出；
        # valid_chains 为 1（原件可读时照旧核对链、照旧分段）。
        with self.subTest(case="i-control-readable-originals-chain-valid"):
            task = "FIX-958"
            records = _chain_records(sheet="Q-0150", decision="DEC-650",
                                     trigger="REVIEW-%s-R0" % task, task=task)
            res = self.check(followed(task), records)
            assert_zero_face(res)
            self.assertEqual(res["stats"]["valid_chains"], 1, res["stats"])
        # j（对照）：原件可读且为空——零输出。
        with self.subTest(case="j-control-readable-empty-originals"):
            res = self.check(
                [latest_blocked("FIX-959", gate="G6", awaiting_user=True)],
                _readable_records())
            assert_zero_face(res)
        # K2′（同批建议）：任务最新一轮、不带 awaiting_user；提问单可读且为空、
        # 决定快照取不到——第 10 行：没有提问单指名则一条 WARN，没有 V3U。
        with self.subTest(case="k2prime-latest-round-sheet-empty-"
                               "decisions-unavailable"):
            res = self.check([latest_blocked("FIX-960", gate="G6")],
                             _readable_records(decisions=None,
                                               unreadable=dict(invalid_d)))
            vio, warn, _disc = _fuse_face(res)
            self.assertEqual(vio, [], vio)
            self.assertEqual(len(warn), 1, warn)
            self.assertIn("no escalation sheet", warn[0]["reason"])
            self.assertIn("latest", warn[0]["reason"])
        # K2′（同批建议）：同一形状而提问单指名了它——零输出，没有 V3U。
        with self.subTest(case="k2prime-latest-round-named-sheet-"
                               "decisions-unavailable"):
            task = "FIX-961"
            records = _readable_records(decisions=None,
                                        unreadable=dict(invalid_d))
            records["questions"] = [_sheet(
                "Q-0151", trigger="REVIEW-%s-R0" % task, gate="G6", unit=None,
                task=task)]
            res = self.check([latest_blocked(task, gate="G6")], records)
            assert_zero_face(res)
            self.assertEqual(res["stats"]["judged_segments"], 0, res["stats"])

    def test_k2prime_row10_naming_sheet_zero_output(self):
        # 裁定第 5 轮 Q3（R8 的 K2p-7/8/9）：第 10 行（到限前、任务最新一轮的
        # BLOCKED）的记录要求只是「有提问单指名（任何状态）」——asked 与
        # answered 都零输出、valid_chains 0，且 answered 也不碰决定快照。
        def build(state):
            task = "FIX-985"
            entries = [_entry(task, 0, "NEEDS_CHANGE", gate="G6"),
                       _entry(task, 1, "BLOCKED", gate="G6", ledger_min=1)]
            sheet = _sheet("Q-0200", state=state,
                           trigger="REVIEW-%s-R1" % task, task=task,
                           gate="G6", unit=None)
            records = _readable_records(
                questions=[sheet], decisions=None,
                unreadable={"decisions": DECISIONS_UNREADABLE})
            return entries, records

        from checks import review_fuse as review_fuse_module
        for state in ("asked", "answered"):
            with self.subTest(case=state):
                entries, records = build(state)
                touched = []
                orig = review_fuse_module._Records.decisions

                def spy(self):
                    touched.append(1)
                    return orig.fget(self)

                with mock.patch.object(review_fuse_module._Records,
                                       "decisions", property(spy)):
                    res = self.check(entries, records)
                vio, warn, disc = _fuse_face(res)
                self.assertEqual((vio, warn, disc), ([], [], []), res)
                self.assertEqual(res["stats"]["valid_chains"], 0, res["stats"])
                self.assertEqual(res["stats"]["judged_segments"], 0,
                                 res["stats"])
                self.assertEqual(touched, [],
                                 "the decision snapshot was touched")
        # 活路径子例（照 K2p-9 的装置）：真实治理目录、指名的已答提问单、
        # 空的决定账——不建 .governance-store-locks，提问单读一次。
        with self.subTest(case="live-answered"):
            import copy
            import tempfile
            from question_batch import _fingerprint
            from question_shapes import FIXED_SHAPES
            task = "FIX-984"
            temp = tempfile.TemporaryDirectory(prefix="fix657-k2p-live-")
            self.addCleanup(temp.cleanup)
            root = Path(temp.name)
            gov = root / ".governance"
            gov.mkdir()
            (gov / "decision-log.md").write_text("# Decisions\n",
                                                 encoding="utf-8")
            (gov / "loop-event-log.jsonl").write_text("", encoding="utf-8")
            questions = copy.deepcopy(FIXED_SHAPES["F-02"]["questions"])
            item = {
                "id": "Q-0001", "source": "fixed", "shape": "F-02",
                "questions": questions,
                "refs": {"task": task,
                         "trigger_review": "REVIEW-%s-R1" % task,
                         "gate": "G6"},
                "registered_at": "2026-12-11T08:30:00+00:00",
                "blocking": True, "allowed_terms": [],
                "question_sha256": _fingerprint(questions),
                "state": "answered", "review_round": 1, "review": None,
                "unanswered_count": 0, "conflict_count": 0,
                "last_asked_at": "2026-12-11T08:31:00+00:00",
                "awaiting_result": False, "last_result": "answered",
                "answers": {"1": "拆小后重做并重新送审", "2": "不接受"},
                "history": [{"at": "2026-12-11T08:32:00+00:00",
                             "result": "answered", "raw_reply": "已答复"}],
                "raw_reply": "已答复",
            }
            (gov / "pending-questions.json").write_text(
                json.dumps({"schema": "pending-questions/1",
                            "items": [item]}, ensure_ascii=False),
                encoding="utf-8")
            rec = review_fuse_module._Records(governance_dir=gov,
                                              project_root=root,
                                              roots_differ=False)
            seq = {task: [_entry(task, 0, "NEEDS_CHANGE", gate="G6"),
                          _entry(task, 1, "BLOCKED", gate="G6", ledger_min=1)]}
            out = review_fuse_module.evaluate_fuse(seq, rec, max_rounds=3)
            self.assertEqual(out.violations, [], out.violations)
            self.assertEqual(out.warnings, [], out.warnings)
            self.assertEqual(out.disclosures, [], out.disclosures)
            self.assertEqual(out.stats["valid_chains"], 0, out.stats)
            self.assertEqual(out.stats["judged_segments"], 0, out.stats)
            self.assertEqual(rec.counters.get("questions"), 1, rec.counters)
            self.assertNotIn("decisions", rec.counters, rec.counters)
            self.assertFalse((gov / ".governance-store-locks").exists())

    def test_j4a_nonlatest_unbound_blocked_attribution_unverified(self):
        # 裁定第 5 轮 Q5(2)（R8 J4a）：多线任务、归属核不了（提问单格式无效）
        # 时，未绑定线上非任务最新轮的 BLOCKED 的真实线上可能有后续轮次——按
        # 「要」处理，走 7.1 的停步：V3U 恰 1，零 V3、零 V3E、零披露，段不计。
        task = "FIX-8831"
        entries = [_entry(task, n, "NEEDS_CHANGE", gate="G6", ledger_min=n)
                   for n in range(3)]
        entries += [_entry(task, 3, "NEEDS_CHANGE", ledger_min=3),
                    _entry(task, 3, "BLOCKED", ledger_min=4),
                    _entry(task, 4, "APPROVED", gate="G6", ledger_min=5)]
        res = self.check(entries, _readable_records(
            unreadable={"questions": SHEET_UNREADABLE}))
        vio, warn, disc = _fuse_face(res)
        self.assertEqual([v["rule"] for v in vio], ["V3U"], vio)
        self.assertEqual((warn, disc), ([], []), res)
        self.assertEqual(res["stats"]["judged_segments"], 0, res["stats"])

    def test_j4b_v6_view_skipped_when_attribution_unverified(self):
        # 裁定第 5 轮 Q5(3)（R8 J4b）：归属核不了时 v6_view 也是受判段输出——
        # V6 零条；J4a 的 needs 让该任务报 V3U 恰 1；零 V3、零 V3E。
        task = "FIX-8832"
        day = "2026-11-20"
        entries = [_entry(task, n, "NEEDS_CHANGE", gate="G6", date=day,
                          ts=day + "T08:%02d:00+00:00" % n)
                   for n in (0, 1)]
        entries += [_entry(task, 2, "NEEDS_CHANGE", ledger_min=2, date=day,
                           ts=day + "T08:02:00+00:00"),
                    _entry(task, 2, "BLOCKED", ledger_min=3, date=day,
                           ts=day + "T08:03:00+00:00"),
                    _entry(task, 3, "NEEDS_CHANGE", gate="G6", date=day,
                           ts=day + "T08:04:00+00:00")]
        with _patch_effective(date(2026, 1, 1)):
            res = self.check(entries, _readable_records(
                unreadable={"questions": SHEET_UNREADABLE}))
        self.assertEqual([v for v in res["violations"] if v["rule"] == "V6"],
                         [], res["violations"])
        vio, _warn, _disc = _fuse_face(res)
        self.assertEqual([v["rule"] for v in vio], ["V3U"], vio)

    def test_j5_postlimit_two_blocked_reset_stepping(self):
        # 裁定第 5 轮 Q6（R8 J5）：到限后两份 BLOCKED 之间隔四份退改。
        # 主夹具（决定快照不可读）：R4、R9 的链都只需要提问单——可读、为空、
        # 无指名，两份都已核实缺 F-02 sheet；为最早一份（R4）报 V3E，经 R4 的
        # 日期门受判为 FAIL；零 V3U；段计一次；limit_hits 1。
        # 提问单不可读变体：R4 无法核对、复位，其后的轮次按新段判，R5–R8 重新
        # 到限——V3U 1、limit_hits 2、零 V3E（复位步进 unverifiable[0] + 1）。
        task = "FIX-8841"
        entries = [_entry(task, n, "NEEDS_CHANGE", ledger_min=n)
                   for n in range(4)]
        entries += [_entry(task, 4, "BLOCKED", ledger_min=4)]
        entries += [_entry(task, n, "NEEDS_CHANGE", ledger_min=n)
                    for n in range(5, 9)]
        entries += [_entry(task, 9, "BLOCKED", ledger_min=9)]
        with self.subTest(case="main-decisions-unreadable"):
            res = self.check(entries, _readable_records(
                unreadable={"decisions": DECISIONS_UNREADABLE}))
            vio, warn, disc = _fuse_face(res)
            self.assertEqual([v["rule"] for v in vio], ["V3E"], vio)
            self.assertIn("R4", vio[0]["reason"])
            self.assertIn("F-02 sheet", vio[0]["reason"])
            self.assertEqual((warn, disc), ([], []), res)
            self.assertEqual(res["stats"]["judged_segments"], 1, res["stats"])
            self.assertEqual(res["stats"]["limit_hits"], 1, res["stats"])
        with self.subTest(case="questions-unreadable"):
            res = self.check(entries, _readable_records(
                unreadable={"questions": SHEET_UNREADABLE}))
            vio, warn, disc = _fuse_face(res)
            self.assertEqual([v["rule"] for v in vio], ["V3U"], vio)
            self.assertEqual((warn, disc), ([], []), res)
            self.assertEqual(res["stats"]["limit_hits"], 2, res["stats"])

    def test_k3_unverified_attribution_multi_line_task(self):
        # 裁定第 4 轮 K3（Q2）：线归属核对不了时。归属的第三优先要读
        # 提问单；提问单取不到时，既无门绑定也无链名、且含 BLOCKED 回执的轮归
        # 「未绑定」线。所在任务还有别的线时，这一归属没有核对过：该任务受判
        # 的段走到输出点不出任何输出，只把提问单记为无法核对，由收尾的 V3U
        # 报出；不受判的段照第 13 行披露。冻结第二版在 G6 线线末照样报「熔断
        # 未升级」的 V3（a 组），并在 a、b、d 三组多发 V3U。共同断言只看熔断面。
        def multi_line(task, blocked_gate=None):
            # G6 线 R0 至 R3 四份退改；另一条线上 R4 BLOCKED 带 awaiting_user，
            # 是任务最新一轮
            entries = [_entry(task, n, "NEEDS_CHANGE", gate="G6")
                       for n in range(4)]
            entries.append(_entry(task, 4, "BLOCKED", gate=blocked_gate,
                                  awaiting_user=True, ledger_min=40))
            return entries

        # a：未绑定线的 BLOCKED 让 G6 线的归属没有核对过——V3U 一条；没有 V3、
        # V3E；零披露；无法核对的段不计。
        with self.subTest(case="a-g6-line-attribution-unchecked"):
            res = self.check(multi_line("FIX-970"), _readable_records(
                unreadable={"questions": SHEET_UNREADABLE}))
            vio, warn, disc = _fuse_face(res)
            self.assertEqual([v["rule"] for v in vio], ["V3U"], vio)
            self.assertEqual(warn, [], warn)
            self.assertEqual(disc, [], disc)
            self.assertEqual(res["stats"]["judged_segments"], 0, res["stats"])
        # b：G6 线不到限——零输出，没有 V3U（没有受判的段走到输出点）。
        with self.subTest(case="b-g6-line-within-limit"):
            entries = [_entry("FIX-971", 0, "NEEDS_CHANGE", gate="G6"),
                       _entry("FIX-971", 1, "APPROVED", gate="G6",
                              ledger_min=10),
                       _entry("FIX-971", 2, "BLOCKED", awaiting_user=True,
                              ledger_min=20)]
            res = self.check(entries, _readable_records(
                unreadable={"questions": SHEET_UNREADABLE}))
            vio, warn, disc = _fuse_face(res)
            self.assertEqual((vio, warn, disc), ([], [], []), res)
        # c（对照）：a 的形状，日期 2026-12-01，钉生效日 12-20——零违规；披露
        # 照常，带未核对注记与伴生。
        with self.subTest(case="c-control-pre-effective-date"):
            task = "FIX-972"
            day = "2026-12-01"
            entries = [_entry(task, n, "NEEDS_CHANGE", gate="G6", date=day,
                              ts=day + "T08:%02d:00+00:00" % n)
                       for n in range(4)]
            entries.append(_entry(task, 4, "BLOCKED", awaiting_user=True,
                                  date=day,
                                  ts=day + "T08:%02d:00+00:00" % 4))
            with _patch_effective(date(2026, 12, 20)):
                res = self.check(entries, _readable_records(
                    unreadable={"questions": SHEET_UNREADABLE}))
            vio, warn, disc = _fuse_face(res)
            self.assertEqual(vio, [], vio)
            v3h = [w for w in warn if w["rule"] == "V3H"]
            self.assertEqual(len(v3h), 1, warn)
            self.assertIn("disposition unverified", v3h[0]["reason"])
            self.assertEqual(len(disc), 2, disc)
            self.assertEqual([d["level"] for d in disc].count("ADVISORY"), 1,
                             disc)
        # d（对照）：两条线的回执全部带门绑定——V3 一条（G6 线熔断未升级），没有
        # V3U。标志要任务里有不带绑定的 BLOCKED 轮才置。
        with self.subTest(case="d-control-all-receipts-gate-bound"):
            task = "FIX-973"
            res = self.check(multi_line(task, blocked_gate="G7"),
                             _readable_records(
                                 unreadable={"questions": SHEET_UNREADABLE}))
            vio, warn, disc = _fuse_face(res)
            self.assertEqual([(v["rule"], v["task_id"]) for v in vio],
                             [("V3", task)], vio)
            self.assertEqual((warn, disc), ([], []), res)

    def test_answer_shape_selected_wrapper_matches_real_writer(self):
        # question_batch stores answers either as bare labels or as
        # {"selected": label} (live F-02 sheets Q-0010/Q-0015). The fuse
        # must accept both: a chain whose sheet carries the wrapped form
        # validates and ends the segment exactly like the bare-label form.
        from checks.review_fuse import _answered_degraded, _answered_non_degraded
        entries = [_entry("FIX-900", n, "NEEDS_CHANGE", gate="G6",
                          ledger_min=n) for n in range(4)]
        entries += [_entry("FIX-900", 4, "BLOCKED", gate="G6", ledger_min=10),
                    _entry("FIX-900", 5, "APPROVED", gate="G6", ledger_min=20)]
        sheet = _sheet("Q-0100", trigger="REVIEW-FIX-900-R4")
        sheet["answers"] = {"1": {"selected": "拆小后重做并重新送审"},
                            "2": {"selected": "不接受"}}
        self.assertTrue(_answered_non_degraded(sheet))
        self.assertFalse(_answered_degraded(sheet))
        wrapped_degraded = _sheet("Q-0101", first="按降级收下、不再返工",
                                  second="接受降级",
                                  trigger="REVIEW-FIX-900-R4")
        wrapped_degraded["answers"] = {"1": {"selected": "按降级收下、不再返工"},
                                       "2": {"selected": "接受降级"}}
        self.assertTrue(_answered_degraded(wrapped_degraded))
        self.assertFalse(_answered_non_degraded(wrapped_degraded))
        records = {"questions": [sheet],
                   "decisions": [_decision("DEC-600", "Q-0100")],
                   "units": {}, "events": [], "resolution_files": {}}
        res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        self.assertEqual(res["warnings"], [], res["warnings"])

    def test_p10_rel110_shape_zero_output(self):
        entries = [_entry("REL-110", 13, "NEEDS_CHANGE", gate="G5", unit="REL-110",
                          ledger_min=0, registered_round=0),
                   _entry("REL-110", 14, "NEEDS_CHANGE", gate="G5", ledger_min=1,
                          registered_round=1),
                   _entry("REL-110", 14, "BLOCKED", awaiting_user=True, ledger_min=2,
                          registered_round=1),
                   _entry("REL-110", 15, "APPROVED", gate="G5", ledger_min=3,
                          registered_round=2)]
        records = {"questions": [_sheet(
            "Q-0010", trigger="REVIEW-REL-110-R13",
            escalation_record="REVIEW-REL-110-R14",
            registered_at="2026-12-11T08:01:00+00:00", task="REL-110",
            gate="G5", unit="REL-110")],
            "decisions": [_decision("DEC-537", "Q-0010")],
            "units": {}, "events": [], "resolution_files": {}}
        res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        self.assertEqual([w for w in res["warnings"]
                          if w["rule"] in ("V3", "V3E")], [])

    def test_p10b_sheet_registered_before_trigger_v3e_ordering(self):
        entries = [_entry("REL-110", 13, "NEEDS_CHANGE", gate="G5", unit="REL-110",
                          ledger_min=0, registered_round=0),
                   _entry("REL-110", 14, "NEEDS_CHANGE", gate="G5", ledger_min=1,
                          registered_round=1),
                   _entry("REL-110", 14, "BLOCKED", awaiting_user=True, ledger_min=2,
                          registered_round=1),
                   _entry("REL-110", 15, "APPROVED", gate="G5", ledger_min=3,
                          registered_round=2)]
        records = {"questions": [_sheet(
            "Q-0010", trigger="REVIEW-REL-110-R13",
            escalation_record="REVIEW-REL-110-R14",
            registered_at="2026-12-11T06:00:00+00:00", task="REL-110",
            gate="G5", unit="REL-110")],
            "decisions": [_decision("DEC-537", "Q-0010")],
            "units": {}, "events": [], "resolution_files": {}}
        res = self.check(entries, records)
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertIn("ordering", v3e[0]["reason"])

    def test_b2_activation_phase_enter_between_blocked_and_resume_ignored(self):
        # An activation-shaped phase_enter (payload {reason, loop_count})
        # parked between B and the resume event must not satisfy 4b.
        body = "resolution citing Q-0100 and DEC-600"
        sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
        entries = [_entry("FIX-900", n, "NEEDS_CHANGE", gate="G6", unit="U1")
                   for n in range(4)]
        entries += [_entry("FIX-900", 4, "BLOCKED", gate="G6", unit="U1",
                           ledger_min=30),
                    _entry("FIX-900", 5, "APPROVED", gate="G6", unit="U1",
                           ledger_min=60)]
        records = _chain_records(sheet="Q-0100", decision="DEC-600",
                                 trigger="REVIEW-FIX-900-R4")
        records["questions"][0]["registered_at"] = "2026-12-11T09:30:00+00:00"
        records["events"] = [
            {"unit_id": "U1", "event_type": "phase_enter", "to_phase": "plan",
             "evidence_ref": "", "timestamp": "2026-12-11T09:00:00Z",
             "payload": {"reason": "activation", "loop_count": 0}},
            {"unit_id": "U1", "event_type": "phase_enter", "to_phase": "plan",
             "evidence_ref": "materials/resolution.md",
             "timestamp": "2026-12-11T10:00:00Z",
             "payload": {"evidence": "materials/resolution.md",
                         "sha256": sha, "actor": "coordinator"}},
        ]
        records["resolution_files"] = {"materials/resolution.md": body}
        res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])

    def test_recovery_missing_with_binding_reports_unit_resolution(self):
        entries = [_entry("FIX-900", n, "NEEDS_CHANGE", gate="G6", unit="U1")
                   for n in range(4)]
        entries += [_entry("FIX-900", 4, "BLOCKED", gate="G6", unit="U1",
                           ledger_min=30),
                    _entry("FIX-900", 5, "APPROVED", gate="G6", unit="U1",
                           ledger_min=60)]
        res = self.check(entries, _chain_records(sheet="Q-0100",
                                                 decision="DEC-600",
                                                 trigger="REVIEW-FIX-900-R4"))
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertIn("unit resolution", v3e[0]["reason"])

    def test_f1_unbound_blocked_events_unreadable_advisory(self):
        # 补充件 2 §1.2 条件 4a 末句、§1.3（裁定第 3 轮 I2）：B 没有门绑定、单元
        # 未知而事件日志又不可读时，无法判断单元是否曾阻断——跳过恢复子项，给一条
        # 说明性 ADVISORY（类别 unit_history_unverified），链本身照常成立。
        task = "FIX-917"
        entries = [_entry(task, n, "NEEDS_CHANGE") for n in range(2)]
        entries += [_entry(task, 2, "BLOCKED", ledger_min=30),
                    _entry(task, 3, "APPROVED", ledger_min=40)]
        records = _chain_records(sheet="Q-0117", decision="DEC-617",
                                 trigger="REVIEW-FIX-917-R2", task=task,
                                 gate=None)
        del records["events"]
        records["unreadable"] = {"events": "loop-event-log.jsonl missing"}
        res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        self.assertEqual(res["stats"]["valid_chains"], 1, res["stats"])
        self.assertEqual(len(res["disclosures"]), 1, res["disclosures"])
        advisory = res["disclosures"][0]
        self.assertEqual(advisory["category"], "unit_history_unverified")
        self.assertEqual(advisory["level"], "ADVISORY")
        self.assertEqual(advisory["receipts"], ["REVIEW-FIX-917-R2"])
        self.assertEqual(res["stats"]["disclosure_advisory"], 1, res["stats"])

    def test_i10_unit_history_unverified_advisory_issued_once(self):
        # 裁定第 3 轮 Q6 同批建议（I10）：同一（任务、线、类别、回执）的说明性
        # ADVISORY 一次检查只发一条。已接受降级的通过之后，尾段里有一份 B2 形状
        # 的 BLOCKED（不带绑定、事件日志不可读）：它在 _judge_degraded_tail 与主
        # 走查里各核对一次，伴生 ADVISORY 恰一条。
        task = "FIX-920"
        entries = [_entry(task, n, "NEEDS_CHANGE", gate="G7") for n in range(4)]
        entries += [_entry(task, 4, "APPROVED", gate="G7", ledger_min=10),
                    _entry(task, 5, "BLOCKED", gate="G7", ledger_min=20)]
        records = _accept_records(task, 4, sheet="Q-0119", decision="DEC-619")
        records["questions"].append(_sheet("Q-0120",
                                           trigger="REVIEW-FIX-920-R5",
                                           gate="G7", unit=None, task=task))
        records["decisions"].append(_decision("DEC-620", "Q-0120"))
        del records["events"]
        records["unreadable"] = {"events": "loop-event-log.jsonl missing"}
        res = self.check(entries, records)
        # 熔断面零违规（任务级 V1 照旧由任务级检查自管）。
        self.assertEqual([v for v in res["violations"]
                          if v["rule"] in ("V3", "V3E", "V3U")], [],
                         res["violations"])
        advisory = [d for d in res["disclosures"]
                    if d.get("category") == "unit_history_unverified"]
        self.assertEqual(len(advisory), 1, res["disclosures"])
        self.assertEqual(advisory[0]["receipts"], ["REVIEW-FIX-920-R5"])
        self.assertEqual(res["stats"]["disclosure_advisory"], 1, res["stats"])

    def test_q1_recovery_unverifiable(self):
        # 裁定第 3 轮 Q1（补充件 2 §1.2 条件 4d 末句）：一份 BLOCKED 的恢复子项无法
        # 核对（4a 的前提成立、事件日志与运行记录都不可读）——不往缺项里写 unit
        # resolution。段受判：不发任何输出，置 records_needed，由收尾的 V3U 报出
        # （事件日志与运行记录各一条），这一份当段终点、计数复位。段不受判：按链不
        # 成立给提示，经第 13 行的日期门成为披露，零违规。
        task = "FIX-918"
        unreadable = {"events": "loop-event-log.jsonl missing",
                      "runtime": "flow-unit-runtime.json unreadable"}
        both = ("loop-event-log.jsonl missing",
                "flow-unit-runtime.json unreadable")

        def bound(n, conclusion, **extra):
            return _entry(task, n, conclusion, gate="G6", unit="U1", **extra)

        def records_for(sheet, decision, trigger, gate="G6", day=None):
            records = _chain_records(sheet=sheet, decision=decision,
                                     trigger=trigger, task=task, gate=gate,
                                     day=day)
            del records["events"]
            records["unreadable"] = dict(unreadable)
            return records

        def fuse_violations(res):
            return [v for v in res["violations"] if v["rule"] in ("V3", "V3E")]

        def fuse_warnings(res):
            return [w for w in res["warnings"]
                    if w["rule"] in ("V3", "V3E", "V3H")]

        def unverified(res):
            return [v["reason"] for v in res["violations"] if v["rule"] == "V3U"]

        # a 组：到限轮的带绑定 BLOCKED，其后通过——V3U 两条，此外零输出。
        with self.subTest(case="a-at-limit-blocked-then-pass"):
            entries = [bound(n, "NEEDS_CHANGE") for n in range(4)]
            entries += [bound(4, "BLOCKED", ledger_min=30),
                        bound(5, "APPROVED", ledger_min=40)]
            res = self.check(entries, records_for(
                "Q-0118", "DEC-618", "REVIEW-FIX-918-R4"))
            self.assertEqual(fuse_violations(res), [], res["violations"])
            self.assertEqual(fuse_warnings(res), [], res["warnings"])
            self.assertEqual(res["disclosures"], [], res["disclosures"])
            self.assertEqual(res["stats"]["judged_segments"], 0, res["stats"])
            self.assertEqual(res["stats"]["limit_hits"], 1, res["stats"])
            self.assertEqual(len(unverified(res)), 2, res["violations"])
            for needle in both:
                self.assertTrue(any(needle in reason
                                    for reason in unverified(res)), needle)
        # b 组：到限前的带绑定 BLOCKED，日期 2026-12-01，钉生效日 12-20——违规为
        # 零；V3H 一条（说明含 disposition unverified）；伴生一条
        # disclosure_unverified，原因写到 events 与 runtime；unverified_reads 为 0。
        with self.subTest(case="b-pre-limit-blocked-before-effective-date"):
            day = "2026-12-01"

            def dated(n, conclusion):
                return bound(n, conclusion, date=day,
                             ts=day + "T08:%02d:00+00:00" % n)

            entries = [dated(n, "NEEDS_CHANGE") for n in range(2)]
            entries += [dated(2, "BLOCKED"), dated(3, "APPROVED")]
            with _patch_effective(date(2026, 12, 20)):
                res = self.check(entries, records_for(
                    "Q-0118", "DEC-618", "REVIEW-FIX-918-R2", day=day))
            self.assertEqual(res["violations"], [], res["violations"])
            v3h = [w for w in res["warnings"] if w["rule"] == "V3H"]
            self.assertEqual(len(v3h), 1, res["warnings"])
            self.assertIn("disposition unverified", v3h[0]["reason"])
            companion = [d for d in res["disclosures"]
                         if d["category"] == "disclosure_unverified"]
            self.assertEqual(len(companion), 1, res["disclosures"])
            self.assertEqual(companion[0]["level"], "ADVISORY")
            for needle in ("events", "runtime"):
                self.assertIn(needle, companion[0]["note"])
            self.assertEqual(res["stats"]["unverified_reads"], 0, res["stats"])
        # c 组：已接受降级的通过之后有带绑定 BLOCKED 的尾段——V3U 两条；零 V3E；
        # 接受降级的 WARN 仍在。
        with self.subTest(case="c-degraded-tail-with-bound-blocked"):
            entries = [_entry(task, n, "NEEDS_CHANGE", gate="G7")
                       for n in range(4)]
            entries += [_entry(task, 4, "APPROVED", gate="G7", ledger_min=10),
                        _entry(task, 5, "BLOCKED", gate="G7", unit="U1",
                               ledger_min=20)]
            records = _accept_records(task, 4, sheet="Q-0119",
                                      decision="DEC-619")
            records["questions"].append(_sheet(
                "Q-0120", trigger="REVIEW-FIX-918-R5", gate="G7", unit="U1",
                task=task))
            records["decisions"].append(_decision("DEC-620", "Q-0120"))
            records["unreadable"] = dict(unreadable)
            res = self.check(entries, records)
            self.assertEqual(fuse_violations(res), [], res["violations"])
            self.assertEqual([w for w in res["warnings"] if w["rule"] == "V3E"],
                             [], res["warnings"])
            c5 = [w for w in res["warnings"]
                  if "accepted as degraded" in w["reason"]]
            self.assertEqual(len(c5), 1, res["warnings"])
            self.assertEqual(len(unverified(res)), 2, res["violations"])
        # d 组：到限前的带绑定 BLOCKED，其后两轮内有通过——V3U 两条；零提示。
        with self.subTest(case="d-pre-limit-blocked-then-pass"):
            entries = [bound(n, "NEEDS_CHANGE") for n in range(2)]
            entries += [bound(2, "BLOCKED", ledger_min=10),
                        bound(3, "APPROVED", ledger_min=20)]
            res = self.check(entries, records_for(
                "Q-0118", "DEC-618", "REVIEW-FIX-918-R2"))
            self.assertEqual(fuse_violations(res), [], res["violations"])
            self.assertEqual(fuse_warnings(res), [], res["warnings"])
            self.assertEqual(res["disclosures"], [], res["disclosures"])
            self.assertEqual(res["stats"]["judged_segments"], 0, res["stats"])
            self.assertEqual(len(unverified(res)), 2, res["violations"])

    def test_n14_unreadable_decisions_unverifiable_violation(self):
        entries = [_entry("FIX-902", n, "NEEDS_CHANGE", gate="G7")
                   for n in range(4)]
        entries.append(_entry("FIX-902", 4, "APPROVED", gate="G7", ledger_min=10))
        records = {"questions": [], "decisions": [], "units": {}, "events": [],
                   "resolution_files": {},
                   "unreadable": {"decisions":
                                  "decision snapshot unreadable: boom"}}
        res = self.check(entries, records)
        unver = [v for v in res["violations"]
                 if "decision snapshot" in v["reason"]]
        self.assertEqual(len(unver), 1, res["violations"])
        # 裁定第 3 轮 Q4：无法核对的受判段不计。
        self.assertEqual(res["stats"]["judged_segments"], 0, res["stats"])
        # 裁定第 4 轮附问二（U-1）：无法核对的超限通过按通则结束它所在的段，
        # 计数复位，线末没有东西可报——违规恰一条 V3U，没有 V3、V3E。
        vio, _warn, _disc = _fuse_face(res)
        self.assertEqual([v["rule"] for v in vio], ["V3U"], vio)

    def test_n14b_unreadable_at_limit_blocked_judged_segment_unverifiable(self):
        # 裁定第 2 轮第 6 节第 2 条的路径（对照例，两版都绿）：首份到限 BLOCKED 受判
        # 而提问单不可读——逐份守卫置位，收尾发一条 V3U；不发 V3E，不披露。
        # 裁定第 5 轮 Q1 第 6 条：核对次序改成「提问单在前、决定快照只在找到
        # 指名的已答提问单且 need_decisions 为真时才碰」之后，原文具的「提问单
        # 可读为空、决定快照不可读」变成已核实缺 F-02 sheet（V3E 1），不再是无法
        # 核对；为保证这一例仍钉「受判那份报无法核对」，不可读的原件改为提问单
        # 本身（冻结第二版与第 3 版都应 V3U 恰 1、零 V3E、零披露、段不计）。
        entries = [_entry("FIX-902", n, "NEEDS_CHANGE", gate="G7")
                   for n in range(4)]
        entries.append(_entry("FIX-902", 4, "BLOCKED", gate="G7",
                              ledger_min=10))
        records = {"questions": None, "decisions": [], "units": {}, "events": [],
                   "resolution_files": {},
                   "unreadable": {"questions":
                                  "pending-questions.json unreadable"}}
        res = self.check(entries, records)
        unver = [v for v in res["violations"] if v["rule"] == "V3U"]
        self.assertEqual(len(unver), 1, res["violations"])
        self.assertIn("pending-questions.json", unver[0]["reason"])
        self.assertEqual([v for v in res["violations"]
                          if v["rule"] in ("V3", "V3E")], [], res["violations"])
        self.assertEqual(res["disclosures"], [], res["disclosures"])
        self.assertEqual(res["stats"]["judged_segments"], 0, res["stats"])

    def test_p4_cross_effective_postlimit_chain_verified_missing(self):
        # 裁定第 5 轮 Q1（P4 升级为例）：同段跨生效日，到限后两份 BLOCKED。
        # R3（2026-12-01，不受判）与 R5（2026-12-11，受判）的链都只需要提问
        # 单——可读、为空、无指名，两份都是「已核实链不成立」，不是「无法核对」：
        # 为最早的一份（R3）报 V3E，经 R3 的日期门成为披露（V3H 1），零 V3U，
        # 段不计。
        task = "FIX-964"

        def dated(n, conclusion):
            day = "2026-12-01" if n <= 3 else LATE
            return _entry(task, n, conclusion, gate="G6", date=day,
                          ts=day + "T08:%02d:00+00:00" % n)

        entries = [dated(n, "NEEDS_CHANGE") for n in range(3)]
        entries += [dated(3, "BLOCKED"), dated(4, "NEEDS_CHANGE"),
                    dated(5, "BLOCKED")]
        # 日期侧的例外：R3 早于生效日、R5 不早于，钉在边界 2026-12-10。
        with _patch_effective(date(2026, 12, 10)):
            res = self.check(entries, _readable_records(
                unreadable={"decisions": DECISIONS_UNREADABLE}))
        vio, warn, disc = _fuse_face(res)
        self.assertEqual([v for v in vio if v["rule"] in ("V3", "V3U")], [],
                         vio)
        v3h = [w for w in warn if w["rule"] == "V3H"]
        self.assertEqual(len(v3h), 1, warn)
        self.assertIn("blocked_then_continued", v3h[0]["reason"])
        self.assertEqual(len(disc), 2, disc)
        self.assertEqual(sorted(d["category"] for d in disc),
                         ["blocked_then_continued", "disclosure_unverified"],
                         disc)
        self.assertEqual(res["stats"]["judged_segments"], 0, res["stats"])
        self.assertEqual(res["stats"]["limit_hits"], 1, res["stats"])

    def test_f3b_i_roots_differ_judged_segment_unverifiable(self):
        entries = [_entry("FIX-902", n, "NEEDS_CHANGE", gate="G7")
                   for n in range(4)]
        entries.append(_entry("FIX-902", 4, "APPROVED", gate="G7", ledger_min=10))
        records = {"questions": [], "decisions": [], "units": {}, "events": [],
                   "resolution_files": {}, "roots_differ": True}
        res = self.check(entries, records)
        unver = [v for v in res["violations"]
                 if "different root" in v["reason"] or "不同根" in v["reason"]]
        self.assertEqual(len(unver), 1, res["violations"])
        # 裁定第 3 轮 Q4：无法核对的受判段不计。
        self.assertEqual(res["stats"]["judged_segments"], 0, res["stats"])
        # 裁定第 4 轮附问二（U-2）：同 U-1——违规恰一条 V3U，没有 V3、V3E。
        vio, _warn, _disc = _fuse_face(res)
        self.assertEqual([v["rule"] for v in vio], ["V3U"], vio)

    def test_f3b_i_roots_differ_records_independent_continuation_still_v3(self):
        # 裁定第 4 轮附问二 U-3：任务一是 U-2 的夹具（两个根不同源，超限通过的
        # 接受记录取不到）；任务二是五份退改、终局 NEEDS_CHANGE。续跑的轮次里
        # 没有要原件的终局时，「熔断后续跑」照常报 V3，只指名任务二；V3U 恰
        # 一条；没有 ADVISORY；受判且走到过输出点的段只有任务二那一段。
        first = [_entry("FIX-902", n, "NEEDS_CHANGE", gate="G7")
                 for n in range(4)]
        first.append(_entry("FIX-902", 4, "APPROVED", gate="G7", ledger_min=10))
        second = [_entry("FIX-903", n, "NEEDS_CHANGE", gate="G7")
                  for n in range(5)]
        res = self.check(first + second, _readable_records(roots_differ=True))
        vio, _warn, disc = _fuse_face(res)
        v3 = [v for v in vio if v["rule"] == "V3"]
        self.assertEqual(len(v3), 1, vio)
        self.assertEqual(v3[0]["task_id"], "FIX-903", v3)
        self.assertEqual([v["rule"] for v in vio if v["rule"] != "V3"],
                         ["V3U"], vio)
        self.assertEqual([d for d in disc if d["level"] == "ADVISORY"], [],
                         disc)
        self.assertEqual(res["stats"]["judged_segments"], 1, res["stats"])

    def test_u4_unverifiable_pre_limit_blocked_ends_segment(self):
        # 裁定第 4 轮附问二 U-4：G7 线 R0、R1 退改，R2 BLOCKED 带门绑定，R3 至
        # R5 退改；提问单格式无效。受判的 BLOCKED 要原件而取不到——它就是它
        # 所在段的终点：V3U 一条；计数复位，其后的三份退改按新段判，不到限，
        # 线末没有 V3；无法核对的段不计。
        task = "FIX-940"
        entries = [_entry(task, n, "NEEDS_CHANGE", gate="G7")
                   for n in (0, 1)]
        entries.append(_entry(task, 2, "BLOCKED", gate="G7", ledger_min=20))
        entries += [_entry(task, n, "NEEDS_CHANGE", gate="G7",
                           ledger_min=10 * n) for n in (3, 4, 5)]
        res = self.check(entries, _readable_records(
            unreadable={"questions": SHEET_UNREADABLE}))
        vio, warn, disc = _fuse_face(res)
        self.assertEqual([v["rule"] for v in vio], ["V3U"], vio)
        self.assertEqual(warn, [], warn)
        self.assertEqual(disc, [], disc)
        self.assertEqual(res["stats"]["judged_segments"], 0, res["stats"])

    def test_u5_unverifiable_at_limit_blocked_then_pass_or_rework_only_v3u(self):
        # 裁定第 4 轮附问二 U-5（对照，两版都绿）：四份退改之后一份取不到的
        # BLOCKED，其后一轮通过；再来一组其后一轮退改。V3U 一条，没有别的输出。
        for case, follower in (("then-pass", "APPROVED"),
                               ("then-rework", "NEEDS_CHANGE")):
            with self.subTest(case=case):
                task = "FIX-941"
                entries = [_entry(task, n, "NEEDS_CHANGE", gate="G7")
                           for n in range(4)]
                entries += [_entry(task, 4, "BLOCKED", gate="G7",
                                   ledger_min=30),
                            _entry(task, 5, follower, gate="G7",
                                   ledger_min=40)]
                res = self.check(entries, _readable_records(
                    unreadable={"questions": SHEET_UNREADABLE}))
                vio, warn, disc = _fuse_face(res)
                self.assertEqual([v["rule"] for v in vio], ["V3U"], vio)
                self.assertEqual(warn, [], warn)
                self.assertEqual(disc, [], disc)

    def test_u6_unverifiable_result_handled_in_place(self):
        # 裁定第 4 轮附问二 U-6（对照，不要求红绿，如实记）：钉通则的「就地
        # 处理」。任务一：四份退改、R4 BLOCKED 带单元绑定（事件日志与运行记录
        # 不可读，提问单与决定齐全）、R5 超限通过带有效的接受记录——V3U 两条
        # （事件日志、运行记录各一条），没有别的输出：无法核对的结果在 R4 这
        # 一轮办完，段在那里结束，R5 是新段的合法通过。任务二：另一条线上四份
        # 退改加一份没有任何接受记录的超限通过——V3E 恰一条，没有 V3。任务一
        # 的结果不滞留，任务二的 V3E 不被吞掉。
        one, two = "FIX-942", "FIX-943"
        entries = [_entry(one, n, "NEEDS_CHANGE", gate="G6", unit="U1",
                          ledger_min=n) for n in range(4)]
        entries += [_entry(one, 4, "BLOCKED", gate="G6", unit="U1",
                           ledger_min=30),
                    _entry(one, 5, "APPROVED", gate="G6", unit="U1",
                           ledger_min=40)]
        entries += [_entry(two, n, "NEEDS_CHANGE", gate="G7")
                    for n in range(4)]
        entries.append(_entry(two, 4, "APPROVED", gate="G7", ledger_min=10))
        records = _accept_records(one, 5, sheet="Q-0141", decision="DEC-641",
                                  gate="G6")
        records["questions"].append(_sheet(
            "Q-0142", trigger="REVIEW-%s-R4" % one, gate="G6", unit="U1",
            task=one))
        records["decisions"].append(_decision("DEC-642", "Q-0142"))
        del records["events"]
        records["unreadable"] = {
            "events": "loop-event-log.jsonl missing",
            "runtime": "flow-unit-runtime.json unreadable"}
        res = self.check(entries, records)
        vio, warn, _disc = _fuse_face(res)
        v3u = [v for v in vio if v["rule"] == "V3U"]
        v3e = [v for v in vio if v["rule"] == "V3E"]
        self.assertEqual(len(v3u), 2, vio)
        for needle in ("loop-event-log.jsonl missing",
                       "flow-unit-runtime.json unreadable"):
            self.assertTrue(any(needle in v["reason"] for v in v3u), vio)
        self.assertEqual(len(v3e), 1, vio)
        self.assertEqual(v3e[0]["task_id"], two, vio)
        self.assertEqual([v for v in vio if v["rule"] == "V3"], [], vio)
        self.assertEqual(warn, [], warn)

    def test_f3b_ii_roots_differ_disclosure_only_warn_plus_advisory(self):
        entries = [_entry("FIX-652", n, "NEEDS_CHANGE", gate="G6",
                          date="2026-12-01") for n in range(4)]
        entries.append(_entry("FIX-652", 4, "APPROVED", gate="G6",
                              date="2026-12-01", ledger_min=10))
        records = {"questions": [], "decisions": [], "units": {}, "events": [],
                   "resolution_files": {}, "roots_differ": True}
        with _patch_effective(date(2026, 12, 20)):
            res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        advisory = [d for d in res.get("disclosures", [])
                    if d.get("category") == "roots_differ"]
        self.assertEqual(len(advisory), 1, res.get("disclosures"))

    def test_j5a_pre_effective_degraded_then_continued_disclosure(self):
        entries = [_entry("FIX-902", n, "NEEDS_CHANGE", gate="G7")
                   for n in range(4)]
        entries += [_entry("FIX-902", 4, "APPROVED", gate="G7", ledger_min=10),
                    _entry("FIX-902", 5, "NEEDS_CHANGE", gate="G7", ledger_min=20)]
        records = _accept_records("FIX-902", 4)
        with _patch_effective(date(2026, 12, 20)):
            with _frozen_today():
                res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        disc = [d for d in res.get("disclosures", [])
                if d.get("category") == "degraded_then_continued"]
        self.assertEqual(len(disc), 1, res.get("disclosures"))
        self.assertEqual(disc[0]["level"], "WARN")

    def test_v6_segment_count_new_segment_revisits(self):
        # After a valid chain the new segment restarts the count: a
        # NEEDS_CHANGE terminal with segment count <= 3 and a stale date is
        # V6-visible again (the old global max_round < 3 gate hid it).
        from checks import review_fuse
        entries = [_entry("FIX-901", n, "NEEDS_CHANGE", gate="G6")
                   for n in range(3)]
        entries += [_entry("FIX-901", 3, "BLOCKED",
                           ts="2026-12-03T08:05:00+00:00"),
                    _entry("FIX-901", 4, "NEEDS_CHANGE", gate="G6",
                           date="2026-12-04", ledger_min=50)]
        records = _chain_records(trigger="REVIEW-FIX-901-R3")
        q0 = records["questions"][0]
        q0["refs"]["task"] = "FIX-901"
        q0["registered_at"] = "2026-12-03T09:30:00+00:00"
        q0["last_asked_at"] = "2026-12-03T07:30:00+00:00"
        q0["history"] = [{"result": "answered",
                          "at": "2026-12-03T10:00:00+00:00"}]
        records["decisions"][0]["date"] = "2026-12-03"
        with mock.patch.object(
                review_fuse, "FIX657_ESCALATION_RECORD_EFFECTIVE_DATE",
                date(2026, 12, 1)):
            res = self.check(entries, records)
        v6 = [v for v in res["violations"] if v["rule"] == "V6"]
        self.assertEqual(len(v6), 1, res["violations"])
        self.assertIn("R4", v6[0]["reason"])


class FuseUnitTests(unittest.TestCase):
    def test_registry_fallback_without_key(self):
        import tempfile
        from checks import review_fuse
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "core").mkdir()
            reg = {"loop_fuses": {}}
            (home / "core" / "loop-engineering-registry.json").write_text(
                json.dumps(reg), encoding="utf-8")
            limit, warns = review_fuse.load_segment_fuse_limit(plugin_home=home)
            self.assertEqual(limit, 3)
            self.assertTrue(warns)
            limit2, _ = review_fuse.load_segment_fuse_limit(
                plugin_home=home / "nope")
            self.assertEqual(limit2, 3)

    def test_effective_date_constant(self):
        from checks import review_fuse
        self.assertEqual(review_fuse.FIX657_ESCALATION_RECORD_EFFECTIVE_DATE,
                         date(2026, 12, 18))

    def test_section30_three_categories_and_stats(self):
        import io
        from contextlib import redirect_stdout
        fake = {"verdict": "WARN", "reason": "x", "tasks_checked": 1,
                "violations": [{"rule": "V3", "task_id": "T", "reason": "r"}],
                "warnings": [{"rule": "V3E", "task_id": "T", "reason": "w"}],
                "disclosures": [{"task": "T", "line": "G6",
                                 "category": "over_limit_pass",
                                 "receipts": [], "level": "ADVISORY",
                                 "decision": "",
                                 "non_user_decisions": [], "sheets": []}],
                "stats": {"judged_segments": 1}}
        buf = io.StringIO()
        with redirect_stdout(buf):
            count = health_review_sections.section_30_review_closure(
                lambda: fake)
        self.assertEqual(count, 1)
        out = buf.getvalue()
        self.assertIn("[FAIL]", out)
        self.assertIn("[WARN]", out)
        self.assertIn("[ADVISORY]", out)
        self.assertIn("judged_segments", out)


class RulingR1RegressionTests(_EffectiveDatePinnedMixin, unittest.TestCase):
    """Architect ruling R1 item 11: regression guards for the two gaps found
    in the 12-failure review — 乙 (legal rows leaked into the row-13
    disclosure path) and 丙 (the v6_view carried a FIX-657 effective-date
    gate) — plus the disclosure merge and the section-output contract."""

    def check(self, entries, records=None):
        kw = {} if records is None else {"escalation_records": records}
        return vw.check_review_closure(review_sequence=entries, **kw)

    def test_pre_effective_legal_pass_zero_disclosure_zero_warn(self):
        # Row 1: a single legal pass dated before the effective date — the
        # fuse face must stay completely silent (no V3H, no disclosure).
        # Date-side exception: the effective date is pinned in the body.
        with _patch_effective(date(2026, 12, 20)):
            res = self.check([_entry("FIX-900", 0, "APPROVED", gate="G6",
                                     date="2026-11-20",
                                     ts="2026-11-20T08:00:00+00:00")])
        self.assertEqual(res["violations"], [], res["violations"])
        self.assertEqual(res["warnings"], [], res["warnings"])
        self.assertEqual(res["disclosures"], [], res["disclosures"])

    def test_pre_effective_chain_valid_blocked_zero_disclosure(self):
        # N-5: a pre-effective BLOCKED with a complete chain closes the
        # segment legally — zero disclosure, zero warnings. The task does not
        # END on the BLOCKED round (a BLOCKED terminal trips the task-level
        # V1, unrelated to the fuse): R4 approves afterwards, still before
        # the effective date, so row 1 keeps it silent too.
        # Date-side exception: the effective date is pinned in the body.
        entries = [_entry("FIX-900", n, "NEEDS_CHANGE", gate="G6",
                          date="2026-11-20",
                          ts="2026-11-20T08:%02d:00+00:00" % (n + 1))
                   for n in range(3)]
        entries += [_entry("FIX-900", 3, "BLOCKED", gate="G6",
                           date="2026-11-21",
                           ts="2026-11-21T09:00:00+00:00"),
                    _entry("FIX-900", 4, "APPROVED", gate="G6",
                           date="2026-11-22",
                           ts="2026-11-22T09:00:00+00:00")]
        records = _chain_records(sheet="Q-0100", decision="DEC-600",
                                 trigger="REVIEW-FIX-900-R2", day="2026-11-20")
        with _patch_effective(date(2026, 12, 20)):
            res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        self.assertEqual(res["warnings"], [], res["warnings"])
        self.assertEqual(res["disclosures"], [], res["disclosures"])

    def test_stale_needs_change_reports_v6_before_effective_date(self):
        # Row 11: V6 stays in force with its 24h window — a stale final
        # NEEDS_CHANGE reports V6 even though the round is dated before the
        # FIX-657 effective date (V6 is not behind that gate). Date-side
        # exception: the effective date is pinned in the body, so the
        # "before the effective date" shape holds whatever the constant is.
        with _patch_effective(date(2026, 12, 20)):
            res = self.check([_entry("FIX-900", 0, "NEEDS_CHANGE", gate="G6",
                                     date="2026-11-20",
                                     ts="2026-11-20T08:00:00+00:00")])
        v6 = [v for v in res["violations"] if v["rule"] == "V6"]
        self.assertEqual(len(v6), 1, res["violations"])
        self.assertIn("not revisited within", v6[0]["reason"])

    def test_new_segment_after_chain_r4_to_r8_reports_v3(self):
        # Example 3's second half: with the R3 escalation chain complete the
        # resumed segment starts fresh — R4..R8 rework hits the fuse again
        # and the V3 names the fuse round R7 and the follower R8.
        entries = [_entry("FIX-900", n, "NEEDS_CHANGE", gate="G6",
                          date="2026-12-11", ledger_min=n) for n in range(3)]
        entries += [_entry("FIX-900", 3, "BLOCKED", gate="G6",
                           date="2026-12-11", ledger_min=10)]
        entries += [_entry("FIX-900", n, "NEEDS_CHANGE", gate="G6",
                           date="2026-12-12", ledger_min=20 + n)
                    for n in (4, 5, 6, 7, 8)]
        records = _chain_records(sheet="Q-0100", decision="DEC-600",
                                 trigger="REVIEW-FIX-900-R2")
        res = self.check(entries, records)
        v3 = [v for v in res["violations"] if v["rule"] == "V3"]
        self.assertEqual(len(v3), 1, res["violations"])
        self.assertIn("R7", v3[0]["reason"])
        self.assertIn("R8", v3[0]["reason"])
        self.assertIn("no BLOCKED escalation", v3[0]["reason"])

    def test_blocked_escalation_boundary_starts_new_segment(self):
        # 裁定第 2 轮 A2（旧守卫第 13 例的后一半，REL-080 形状）：未绑定线上
        # R0–R2 退改、R3 在到限轮直接 BLOCKED 且升级链成立、R4–R5 退改、R6 通过。
        # 链成立的到限 BLOCKED 结束一段（N-5，第 8 行）；R4–R6 是新段，两份退改
        # 后合法通过（第 1 行）——零输出。gate=None 必传：该助手默认 "G6"，不传
        # 会把 R3 归到 G6 线，未绑定线上 R4 成了第 4 份退改、R6 成了超限通过。
        task = "FIX-913"
        entries = [_entry(task, n, "NEEDS_CHANGE") for n in range(3)]
        entries += [_entry(task, 3, "BLOCKED", ledger_min=30)]
        entries += [_entry(task, n, "NEEDS_CHANGE", ledger_min=40 + n)
                    for n in (4, 5)]
        entries += [_entry(task, 6, "APPROVED", ledger_min=60)]
        records = _chain_records(sheet="Q-0113", decision="DEC-613",
                                 trigger="REVIEW-FIX-913-R3", task=task,
                                 gate=None)
        res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        self.assertEqual([w for w in res["warnings"]
                          if w["rule"] in ("V3", "V3E", "V3H")], [],
                         res["warnings"])
        self.assertEqual(res["disclosures"], [], res["disclosures"])
        self.assertEqual(res["stats"]["limit_hits"], 1, res["stats"])
        self.assertEqual(res["stats"]["valid_chains"], 1, res["stats"])
        self.assertEqual(res["stats"]["skipped_judgments"], 0, res["stats"])

    def test_b5_judged_segments_no_output_point_not_counted(self):
        # 裁定第 3 轮 Q4：judged_segments 数的是「受判、并且在段内走到过至少一个
        # 输出点」的段。第 1 行（合法通过）与链成立的第 9 行（分段）没有输出点。
        task = "FIX-914"

        def nc(n, **extra):
            return _entry(task, n, "NEEDS_CHANGE", gate="G6", **extra)

        chain_at_limit = _chain_records(trigger="REVIEW-FIX-914-R3", task=task)
        chain_pre_limit = _chain_records(trigger="REVIEW-FIX-914-R2", task=task)
        for name, seq, rec in (
            ("a-legal-pass",
             [nc(n) for n in range(3)]
             + [_entry(task, 3, "APPROVED", gate="G6", ledger_min=30)], None),
            ("b-chain-valid-at-limit",
             [nc(n) for n in range(3)]
             + [_entry(task, 3, "BLOCKED", gate="G6", ledger_min=30),
                _entry(task, 4, "APPROVED", gate="G6", ledger_min=40)],
             chain_at_limit),
            ("c-chain-valid-pre-limit",
             [nc(0), nc(1),
              _entry(task, 2, "BLOCKED", gate="G6", ledger_min=20),
              _entry(task, 3, "APPROVED", gate="G6", ledger_min=30)],
             chain_pre_limit),
        ):
            with self.subTest(case=name):
                res = self.check(seq, rec)
                self.assertEqual(res["violations"], [], res["violations"])
                self.assertEqual(res["warnings"], [], res["warnings"])
                self.assertEqual(res["stats"]["judged_segments"], 0,
                                 res["stats"])

    def test_b5_judged_segments_late_escalation_counted_once(self):
        # 裁定第 3 轮 Q4：晚升级提示与第 9 行的提示都是输出点；一段只计一次。
        task = "FIX-915"

        def nc(n, gate="G6", **extra):
            return _entry(task, n, "NEEDS_CHANGE", gate=gate, **extra)

        # a 组（同 S3）：熔断轮之后隔一轮才有链成立的 BLOCKED——晚升级 WARN 恰
        # 1 条，它是受判段的输出点：1。
        a = [nc(n) for n in range(5)]
        a += [_entry(task, 5, "BLOCKED", gate="G6", ledger_min=30),
              _entry(task, 6, "APPROVED", gate="G6", ledger_min=40)]
        with self.subTest(case="a-late-escalation"):
            res = self.check(a, _chain_records(trigger="REVIEW-FIX-915-R5",
                                               task=task))
            late = [w for w in res["warnings"] if "late" in w["reason"]]
            self.assertEqual(len(late), 1, res["warnings"])
            self.assertEqual(res["stats"]["judged_segments"], 1, res["stats"])
        # b 组（裁定第 3 轮另加的子例）：第 9 行提示之后，段内的合法通过——提示
        # 与合法通过同属一段，读数 1（逐点计数会读成 2）。
        b = [nc(0), nc(1),
             _entry(task, 2, "BLOCKED", gate="G6", ledger_min=10),
             nc(3, ledger_min=20),
             _entry(task, 4, "APPROVED", gate="G6", ledger_min=30)]
        with self.subTest(case="b-hint-then-legal-pass"):
            res = self.check(b, {"questions": [], "decisions": [], "units": {},
                                 "events": [], "resolution_files": {}})
            hints = [w for w in res["warnings"]
                     if "no escalation sheet naming it" in w["reason"]]
            self.assertEqual(len(hints), 1, res["warnings"])
            self.assertEqual(res["violations"], [], res["violations"])
            self.assertEqual(res["stats"]["judged_segments"], 1, res["stats"])

    def test_b5_judged_segments_record_valid_hints_counted(self):
        # 裁定第 3 轮 Q4 (b)：C5 的接受降级提示与解除后的提示是输出点，条件是段
        # 受判并且这条提示真的发出。
        task = "FIX-916"
        base = [_entry(task, n, "NEEDS_CHANGE", gate="G7") for n in range(4)]
        base += [_entry(task, 4, "APPROVED", gate="G7", ledger_min=10)]
        # a 组：已接受降级的通过——C5 的 WARN 是这一段的输出点：1。
        with self.subTest(case="a-c5-accepted"):
            res = self.check(base, _accept_records(task, 4))
            c5 = [w for w in res["warnings"]
                  if "accepted as degraded" in w["reason"]]
            self.assertEqual(len(c5), 1, res["warnings"])
            self.assertEqual(res["stats"]["judged_segments"], 1, res["stats"])
        # b 组：其后 R5 退改，由一行引用相关提问单并写明 R5 的用户决定解除
        # （F2-e）。接受降级那一段与解除后的尾段是两段，各计一次：2（裁定第 3
        # 轮再校正二；预核对写 1）。
        records = _accept_records(task, 4, sheet="Q-0102", decision="DEC-602")
        records["decisions"].append({
            "id": "DEC-604", "date": LATE, "decider": "用户",
            "content": "R5 的续审按用户决定收尾；引用 Q-0102；涉及 "
                       "REVIEW-FIX-916-R5。",
            "cells": []})
        tail = base + [_entry(task, 5, "NEEDS_CHANGE", gate="G7",
                              ledger_min=20)]
        with self.subTest(case="b-released-by-decision"):
            with _frozen_today():
                res = self.check(tail, records)
            released = [w for w in res["warnings"]
                        if "released by DEC-604" in w["reason"]]
            self.assertEqual(len(released), 1, res["warnings"])
            self.assertEqual(res["violations"], [], res["violations"])
            self.assertEqual(res["stats"]["judged_segments"], 2, res["stats"])

    def test_warn_disclosure_appears_once_in_section_output(self):
        # Ruling R1 item 3: a WARN-level disclosure appears exactly once
        # (the WARN block, rule V3H) — no [ADVISORY] line, and the stats
        # line sits at the section head, before the WARN block. The fake
        # V3H warning mirrors the rebuilt reason text the fuse emits for a
        # WARN disclosure, so "over_limit_pass" is only carried by that
        # warning line.
        import io
        from contextlib import redirect_stdout
        fake = {"verdict": "WARN", "reason": "x", "tasks_checked": 1,
                "violations": [],
                "warnings": [{"rule": "V3H", "task_id": "T",
                              "reason": "[WARN] historical segment before "
                                        "the escalation-record effective "
                                        "date (not judged): T [line G6] "
                                        "REVIEW-T-R4 — over_limit_pass. "
                                        "ratification: none"}],
                "disclosures": [{"task": "T", "line": "G6",
                                 "category": "over_limit_pass",
                                 "receipts": ["REVIEW-T-R4"], "level": "WARN",
                                 "decision": "",
                                 "non_user_decisions": [], "sheets": [],
                                 "note": "ratification: none"}],
                "stats": {"judged_segments": 0}}
        buf = io.StringIO()
        with redirect_stdout(buf):
            count = health_review_sections.section_30_review_closure(
                lambda: fake)
        self.assertEqual(count, 0)
        out = buf.getvalue()
        self.assertEqual(out.count("over_limit_pass"), 1, out)
        self.assertNotIn("[ADVISORY]", out)
        self.assertIn("[V3H]", out)
        self.assertLess(out.index("stats:"), out.index("[V3H]"))

    def test_disclosures_merge_one_line_per_task_line_category(self):
        # Ruling R1 item 4: two stock segments on the same task/line/category
        # merge into ONE disclosure — receipts joined in order and
        # deduplicated, one V3H warning line, stats consistent. Face one:
        # R1 BLOCKED without a chain discloses via the chain-valid R2 hint;
        # R2 (sheet named on R2) closes the segment with zero output. Face
        # two: R4 BLOCKED, continued by R5, discloses via the row-9 hint.
        # All rounds predate the effective date and the task ends approved.
        # Date-side exception: the effective date is pinned in the body.
        entries = [_entry("FIX-900", 0, "NEEDS_CHANGE", gate="G6",
                          date="2026-06-01",
                          ts="2026-06-01T08:00:00+00:00"),
                   _entry("FIX-900", 1, "BLOCKED", gate="G6",
                          date="2026-06-02",
                          ts="2026-06-02T08:00:00+00:00"),
                   _entry("FIX-900", 2, "BLOCKED", gate="G6",
                          date="2026-06-03",
                          ts="2026-06-03T08:00:00+00:00"),
                   _entry("FIX-900", 3, "NEEDS_CHANGE", gate="G6",
                          date="2026-06-04",
                          ts="2026-06-04T08:00:00+00:00"),
                   _entry("FIX-900", 4, "BLOCKED", gate="G6",
                          date="2026-06-05",
                          ts="2026-06-05T08:00:00+00:00"),
                   _entry("FIX-900", 5, "APPROVED", gate="G6",
                          date="2026-06-06",
                          ts="2026-06-06T08:00:00+00:00")]
        records = _chain_records(sheet="Q-0100", decision="DEC-600",
                                 trigger="REVIEW-FIX-900-R2", day="2026-06-03")
        with _patch_effective(date(2026, 12, 20)):
            res = self.check(entries, records)
        same = [d for d in res["disclosures"]
                if d.get("category") == "blocked_then_continued"]
        self.assertEqual(len(same), 1, res["disclosures"])
        self.assertEqual(same[0]["receipts"],
                         ["REVIEW-FIX-900-R1", "REVIEW-FIX-900-R4"])
        v3h = [w for w in res["warnings"] if w.get("rule") == "V3H"]
        self.assertEqual(len(v3h), 1, res["warnings"])
        # J3 / addendum-4 §4 caliber: candidates and warn count segments
        # (pre-merge = 2); the disclosures list and V3H lines are one.
        self.assertEqual(res["stats"]["disclosure_candidates"], 2,
                         res["stats"])
        self.assertEqual(res["stats"]["disclosure_warn"], 2, res["stats"])


class SupplementAddendum4Tests(_EffectiveDatePinnedMixin, unittest.TestCase):
    """Design addendum-4 examples E1-E9 (+ E6 d/e/f) and the supplement
    guards J2/J4/K2. Red run on the v1 frozen copy, green on this tree
    (impl-workorder-v2-supplement §4)."""

    def check(self, entries, records=None):
        kw = {} if records is None else {"escalation_records": records}
        return vw.check_review_closure(review_sequence=entries, **kw)

    @staticmethod
    def _undated(entry):
        entry.pop("date", None)
        return entry

    # ── E1 生效日前的合法通过零输出（缺口乙第一处；对照 FEAT-141） ──

    def test_e1_legal_pass_pre_effective_zero_output(self):
        # a 组: R0-R2 NC + R3 APPROVED; b 组: single APPROVED round.
        for seq in (
            [_entry("FIX-905", 0, "NEEDS_CHANGE", gate="G6"),
             _entry("FIX-905", 1, "NEEDS_CHANGE", gate="G6"),
             _entry("FIX-905", 2, "NEEDS_CHANGE", gate="G6"),
             _entry("FIX-905", 3, "APPROVED", gate="G6")],
            [_entry("FIX-905", 0, "APPROVED", gate="G6")],
        ):
            with self.subTest(seq=len(seq)):
                with _patch_effective(date(2026, 12, 20)):
                    res = self.check(seq)
                self.assertEqual(res["violations"], [], res["violations"])
                self.assertEqual(res["warnings"], [], res["warnings"])
                self.assertEqual(res["disclosures"], [], res["disclosures"])
                for key in ("disclosure_candidates", "date_exempt_segments",
                            "skipped_judgments", "limit_hits"):
                    self.assertEqual(res["stats"][key], 0, key)
                # 对照（受判侧，类默认钉）：同样零输出。
                res2 = self.check(seq)
                self.assertEqual(res2["violations"], [])
                self.assertEqual(res2["warnings"], [])
                self.assertEqual(res2["disclosures"], [])

    # ── E2 生效日前、链成立的 BLOCKED 零输出（缺口乙第二处） ──

    def test_e2_chain_valid_blocked_pre_effective_zero_output(self):
        entries = [_entry("FIX-906", 0, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-906", 1, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-906", 2, "BLOCKED", gate="G6", ledger_min=30),
                   _entry("FIX-906", 3, "APPROVED", gate="G6", ledger_min=40)]
        records = _chain_records(sheet="Q-0106", decision="DEC-606",
                                 trigger="REVIEW-FIX-906-R2", task="FIX-906")
        with _patch_effective(date(2026, 12, 20)):
            res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        self.assertEqual([w for w in res["warnings"]
                          if w["rule"] in ("V3", "V3E", "V3H")], [],
                         res["warnings"])
        self.assertEqual(res["disclosures"], [], res["disclosures"])
        for key in ("disclosure_candidates", "date_exempt_segments",
                    "skipped_judgments"):
            self.assertEqual(res["stats"][key], 0, key)
        # 对照（受判侧，类默认钉）：同样零输出。
        res2 = self.check(entries, records)
        self.assertEqual(res2["disclosures"], [])
        # 无日期子例（裁定第 3 轮 Q6 对照例；补充件 4 §1.2 末句）：各份删去
        # date——链成立的第 9 行在无日期侧同样零输出，两版都绿。
        undated = [self._undated(dict(entry)) for entry in entries]
        res3 = self.check(undated, records)
        self.assertEqual(res3["violations"], [], res3["violations"])
        self.assertEqual(res3["warnings"], [], res3["warnings"])
        self.assertEqual(res3["disclosures"], [], res3["disclosures"])
        self.assertEqual(res3["stats"]["skipped_judgments"], 0, res3["stats"])

    # ── E3 记录有效类提示对生效日前的段不输出（2.1） ──

    def test_e3_record_valid_hints_not_emitted_pre_effective(self):
        # a 组 C5；b 组晚升级；c 组解除后的降级后续审（F2-d 夹具）。
        a_entries = [_entry("FIX-902", n, "NEEDS_CHANGE", gate="G7")
                     for n in range(4)]
        a_entries += [_entry("FIX-902", 4, "APPROVED", gate="G7")]
        a_records = _accept_records("FIX-902", 4)
        b_entries = [_entry("FIX-900", n, "NEEDS_CHANGE", gate="G6")
                     for n in range(5)]
        b_entries += [_entry("FIX-900", 5, "BLOCKED", gate="G6", ledger_min=30),
                      _entry("FIX-900", 6, "APPROVED", gate="G6", ledger_min=40)]
        b_records = _chain_records(trigger="REVIEW-FIX-900-R5")
        c_entries = [_entry("FIX-902", n, "NEEDS_CHANGE", gate="G7")
                     for n in range(4)]
        c_entries += [_entry("FIX-902", 4, "APPROVED", gate="G7", ledger_min=10),
                      _entry("FIX-902", 5, "NEEDS_CHANGE", gate="G7", ledger_min=20),
                      _entry("FIX-902", 6, "BLOCKED", gate="G7", ledger_min=30),
                      _entry("FIX-902", 7, "APPROVED", gate="G7", ledger_min=40)]
        c_records = _accept_records("FIX-902", 4, sheet="Q-0102",
                                    decision="DEC-602")
        c_records["questions"].append(_sheet(
            "Q-0103", trigger="REVIEW-FIX-902-R6", gate="G7", unit=None,
            task="FIX-902"))
        c_records["decisions"].append(_decision("DEC-603", "Q-0103"))
        for name, seq, rec in (("a-c5", a_entries, a_records),
                               ("b-late", b_entries, b_records),
                               ("c-released", c_entries, c_records)):
            with self.subTest(case=name):
                with _patch_effective(date(2026, 12, 20)):
                    res = self.check(seq, rec)
                self.assertEqual(res["violations"], [], res["violations"])
                self.assertEqual(res["warnings"], [], res["warnings"])
                self.assertEqual(res["disclosures"], [], res["disclosures"])
                self.assertEqual(
                    res["stats"]["disclosure_candidates"], 0, res["stats"])

    # ── E4 V6 不受生效日门约束（缺口丙；固定日期不随日历变） ──

    def test_e4_v6_applies_without_effective_date_gate(self):
        entries = [_entry("FIX-907", 0, "NEEDS_CHANGE", gate="G6",
                          date="2026-12-05",
                          ts="2026-12-05T08:00:00+00:00")]
        # 两组都是日期侧的例外：生效日在测试体内钉到 2026-12-20，12-05 才落在
        # 生效日前——不钉的话它落到受判侧，就不再证明「生效日前的轮次也报 V6」。
        with _patch_effective(date(2026, 12, 20)):
            res = vw.check_review_closure(review_sequence=entries,
                                          plan_tracker_completed={"FIX-907": True})
        v6 = [v for v in res["violations"] if v["rule"] == "V6"]
        self.assertEqual(len(v6), 1, res["violations"])
        self.assertTrue(v6[0]["reason"].startswith(
            "R0=NEEDS_CHANGE not revisited within"), v6[0]["reason"])
        self.assertEqual(res["verdict"], "FAIL")
        self.assertEqual(res["stats"]["disclosure_candidates"], 0)
        self.assertEqual(res["disclosures"], [])
        # b 组: not completed + revisit window forced to 0 -> V6, no V1.
        from unittest import mock as _mock
        with _mock.patch.dict(os.environ, {"SPG_REVIEW_REVISIT_WINDOW": "0"}), \
                _patch_effective(date(2026, 12, 20)):
            res2 = vw.check_review_closure(review_sequence=entries,
                                           plan_tracker_completed={})
        v6b = [v for v in res2["violations"] if v["rule"] == "V6"]
        self.assertEqual(len(v6b), 1, res2["violations"])
        self.assertEqual([v for v in res2["violations"]
                          if v["rule"] == "V1"], [], res2["violations"])

    # ── E5 升级链成立后，新段自己到限并续跑（E5 免交先红，C2） ──

    def test_e5_new_segment_burning_fuse_after_chain(self):
        entries = [_entry("FIX-908", n, "NEEDS_CHANGE", gate="G6",
                          ledger_min=n) for n in range(3)]
        entries += [_entry("FIX-908", 3, "BLOCKED", gate="G6", ledger_min=3)]
        entries += [_entry("FIX-908", n, "NEEDS_CHANGE", gate="G6",
                           ledger_min=n) for n in (4, 5, 6, 7, 8)]
        # 第一步：不传升级链——恰 1 条 V3E（R3 与 F-02 sheet）、无 V3。
        res = vw.check_review_closure(
            review_sequence=entries, plan_tracker_completed={"FIX-908": True})
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertIn("R3", v3e[0]["reason"])
        self.assertIn("F-02 sheet", v3e[0]["reason"])
        self.assertEqual([v for v in res["violations"]
                          if v["rule"] == "V3"], [], res["violations"])
        self.assertEqual(res["stats"]["limit_hits"], 1, res["stats"])
        # 第二步：加完整链——恰 1 条 V3（R7 reached the fuse、R8）。
        records = _chain_records(sheet="Q-0108", decision="DEC-608",
                                 trigger="REVIEW-FIX-908-R3", task="FIX-908")
        res2 = vw.check_review_closure(
            review_sequence=entries, escalation_records=records,
            plan_tracker_completed={"FIX-908": True})
        self.assertEqual([v for v in res2["violations"]
                          if v["rule"] == "V3E"], [], res2["violations"])
        v3 = [v for v in res2["violations"] if v["rule"] == "V3"]
        self.assertEqual(len(v3), 1, res2["violations"])
        self.assertIn("R7 reached the fuse", v3[0]["reason"])
        self.assertIn("R8", v3[0]["reason"])
        self.assertEqual([w for w in res2["warnings"] if "late" in
                          w["reason"]], [], res2["warnings"])
        self.assertEqual(res2["stats"]["limit_hits"], 2, res2["stats"])
        self.assertEqual(res2["disclosures"], [])

    # ── E6 到限前链不成立的 BLOCKED 之后继续走（C1 第一段） ──

    def test_e6a_n5_two_blocked_walk_continues(self):
        entries = [_entry("FIX-901", 0, "NEEDS_CHANGE"),
                   _entry("FIX-901", 1, "NEEDS_CHANGE"),
                   _entry("FIX-901", 2, "BLOCKED"),
                   _entry("FIX-901", 3, "NEEDS_CHANGE"),
                   _entry("FIX-901", 4, "NEEDS_CHANGE"),
                   _entry("FIX-901", 5, "BLOCKED")]
        res = self.check(entries)
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertIn("R5", v3e[0]["reason"])
        self.assertIn("F-02 sheet", v3e[0]["reason"])
        hints = [w for w in res["warnings"] if w["rule"] == "V3E"]
        self.assertEqual(len(hints), 1, res["warnings"])
        self.assertIn("R2 BLOCKED is followed by R3 with no escalation "
                      "sheet naming it", hints[0]["reason"])
        self.assertEqual(res["stats"]["limit_hits"], 1, res["stats"])

    def test_e6b_rel110_unbound_shape_two_hints(self):
        entries = [_entry("FIX-909", 0, "NEEDS_CHANGE"),
                   _entry("FIX-909", 1, "BLOCKED"),
                   _entry("FIX-909", 2, "NEEDS_CHANGE"),
                   _entry("FIX-909", 3, "BLOCKED"),
                   _entry("FIX-909", 4, "APPROVED")]
        res = self.check(entries)
        self.assertEqual(res["violations"], [], res["violations"])
        hints = [w for w in res["warnings"] if w["rule"] == "V3E"]
        self.assertEqual(len(hints), 2, res["warnings"])
        self.assertIn("R1 BLOCKED is followed by R2", hints[0]["reason"])
        self.assertIn("R3 BLOCKED is followed by R4", hints[1]["reason"])
        self.assertEqual(res["stats"]["limit_hits"], 0, res["stats"])

    def test_e6c_registered_sheet_at_limit_v3e_names_r4(self):
        entries = [_entry("FIX-900", n, "NEEDS_CHANGE", gate="G6")
                   for n in range(4)]
        entries += [_entry("FIX-900", 4, "BLOCKED", gate="G6", ledger_min=20),
                    _entry("FIX-900", 5, "NEEDS_CHANGE", gate="G6",
                           ledger_min=30),
                    _entry("FIX-900", 6, "BLOCKED", gate="G6", ledger_min=40)]
        records = {"questions": [_sheet("Q-0109", state="registered",
                                        trigger="REVIEW-FIX-900-R4",
                                        task="FIX-900", gate="G6")],
                   "decisions": [],
                   "units": {}, "events": [], "resolution_files": {}}
        res = self.check(entries, records)
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertIn("R4", v3e[0]["reason"])
        self.assertIn("answered sheet (", v3e[0]["reason"])
        self.assertIn("state registered", v3e[0]["reason"])
        self.assertEqual(res["warnings"], [], res["warnings"])

    def test_e6d_s16_with_dated_decision_zero_violations(self):
        # 同 S16：R6 日期保持 2026-12-11，R7 的决定行日期 2026-12-12，
        # R7、R8 日期 12-12、12-13。零违规；WARN 两条（晚升级 3 轮、R5 提示）。
        entries = [_entry("FIX-900", n, "NEEDS_CHANGE", gate="G6",
                          date="2026-12-11", ledger_min=n) for n in range(5)]
        entries += [_entry("FIX-900", 5, "BLOCKED", gate="G6",
                           date="2026-12-11", ledger_min=30),
                    _entry("FIX-900", 6, "NEEDS_CHANGE", gate="G6",
                           date="2026-12-11", ledger_min=40),
                    _entry("FIX-900", 7, "BLOCKED", gate="G6",
                           date="2026-12-12", ledger_min=50),
                    _entry("FIX-900", 8, "APPROVED", gate="G6",
                           date="2026-12-13", ledger_min=60)]
        records = _chain_records(sheet="Q-0100", decision="DEC-600",
                                 trigger="REVIEW-FIX-900-R7", day="2026-12-12")
        res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        late = [w for w in res["warnings"] if "late" in w["reason"]]
        self.assertEqual(len(late), 1, res["warnings"])
        self.assertIn("3 rounds late", late[0]["reason"])
        hints = [w for w in res["warnings"]
                 if "no escalation sheet naming it" in w["reason"]]
        self.assertEqual(len(hints), 1, res["warnings"])
        self.assertIn("R5", hints[0]["reason"])

    def test_e6e_continued_blocked_then_chained_blocked(self):
        # R0、R1 退改；R2 BLOCKED 无提问单；R3-R5 退改；R6 BLOCKED 完整链；
        # R7 通过。零违规；WARN 两条（R2 提示、晚升级 1 轮）；limit_hits==1。
        entries = [_entry("FIX-900", 0, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-900", 1, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-900", 2, "BLOCKED", gate="G6", ledger_min=10),
                   _entry("FIX-900", 3, "NEEDS_CHANGE", gate="G6",
                          ledger_min=20),
                   _entry("FIX-900", 4, "NEEDS_CHANGE", gate="G6",
                          ledger_min=30),
                   _entry("FIX-900", 5, "NEEDS_CHANGE", gate="G6",
                          ledger_min=40),
                   _entry("FIX-900", 6, "BLOCKED", gate="G6", ledger_min=50),
                   _entry("FIX-900", 7, "APPROVED", gate="G6", ledger_min=60)]
        records = _chain_records(sheet="Q-0100", decision="DEC-600",
                                 trigger="REVIEW-FIX-900-R6")
        res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        hints = [w for w in res["warnings"]
                 if "no escalation sheet naming it" in w["reason"]]
        self.assertEqual(len(hints), 1, res["warnings"])
        self.assertIn("R2", hints[0]["reason"])
        late = [w for w in res["warnings"] if "late" in w["reason"]]
        self.assertEqual(len(late), 1, res["warnings"])
        self.assertIn("1 round late", late[0]["reason"])
        self.assertEqual(res["stats"]["limit_hits"], 1, res["stats"])

    def test_e6f_ordering_v3e_once_no_second_violation(self):
        # R0、R1 退改；R2 BLOCKED 带登记早于其账本时戳的已答提问单与决定
        # （照 test_p10b 的时序形状）；R3、R4 退改；R5 BLOCKED 无提问单；
        # R6、R7 退改。恰 1 条违规 V3E 指名 R2 缺项 ordering；零 WARN。
        entries = [_entry("FIX-900", 0, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-900", 1, "NEEDS_CHANGE", gate="G6"),
                   _entry("FIX-900", 2, "BLOCKED", gate="G6", ledger_min=10),
                   _entry("FIX-900", 3, "NEEDS_CHANGE", gate="G6",
                          ledger_min=20),
                   _entry("FIX-900", 4, "NEEDS_CHANGE", gate="G6",
                          ledger_min=30),
                   _entry("FIX-900", 5, "BLOCKED", gate="G6", ledger_min=40),
                   _entry("FIX-900", 6, "NEEDS_CHANGE", gate="G6",
                          ledger_min=50),
                   _entry("FIX-900", 7, "NEEDS_CHANGE", gate="G6",
                          ledger_min=60)]
        records = {"questions": [_sheet(
            "Q-0110", trigger="REVIEW-FIX-900-R2",
            registered_at="2026-12-11T06:00:00+00:00",
            task="FIX-900", gate="G6")],
            "decisions": [_decision("DEC-611", "Q-0110")],
            "units": {}, "events": [], "resolution_files": {}}
        res = self.check(entries, records)
        # 恰 1 条违规（后绿）：v1 先红为 2 条（多一条指名 R7 的 V3，C1）。
        self.assertEqual(len(res["violations"]), 1, res["violations"])
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertIn("R2", v3e[0]["reason"])
        self.assertIn("ordering", v3e[0]["reason"])
        self.assertEqual(res["warnings"], [], res["warnings"])

    @staticmethod
    def _ordering_sheet(qid, trigger, day, task, gate="G6"):
        # 已答、有用户决定的提问单，但登记早于触发回执的账本时戳（照 test_p10b
        # 的时序形状）；问、答、登记、决定都落在同一天 day 上。
        return _sheet(qid, trigger=trigger,
                      registered_at=day + "T06:00:00+00:00",
                      last_asked_at=day + "T07:30:00+00:00",
                      history=[{"result": "answered",
                                "at": day + "T10:00:00+00:00"}],
                      task=task, gate=gate)

    def test_e6g_two_pre_limit_ordering_failures_report_one_v3e(self):
        # 补充工单 C1 第一段、补充件 2 §7.3 配套规则「同一审查段只报一条违规，按
        # 最先触发的行选规则号」（裁定第 2 轮第 6 节第 1 条第一处；裁定第 3 轮
        # Q5）：同一段里两份到限前的 BLOCKED 都时序不成立——只报最先触发的那条。
        task = "FIX-921"

        def entry(n, conclusion, day, minute):
            return _entry(task, n, conclusion, gate="G6", date=day,
                          ts=day + "T08:%02d:00+00:00" % minute,
                          ledger_min=minute)

        def records(first_day, second_day):
            return {
                "questions": [
                    self._ordering_sheet("Q-0121", "REVIEW-FIX-921-R1",
                                         first_day, task),
                    self._ordering_sheet("Q-0122", "REVIEW-FIX-921-R3",
                                         second_day, task)],
                "decisions": [_decision("DEC-621", "Q-0121", day=first_day),
                              _decision("DEC-622", "Q-0122", day=second_day)],
                "units": {}, "events": [], "resolution_files": {}}

        # a 组：两份都受判——违规恰 1 条，V3E 指名 R1、缺项 ordering；零 WARN。
        # b 组（对照，两版都绿）：第一份在生效日前——它的时序不成立走披露，不算
        # 「本段已报过违规」；第二份受判，V3E 照报，指名 R3。
        early = "2026-12-01"
        groups = (
            ("a-two-judged-ordering-failures", None,
             [entry(0, "NEEDS_CHANGE", LATE, 0),
              entry(1, "BLOCKED", LATE, 1),
              entry(2, "NEEDS_CHANGE", LATE, 2),
              entry(3, "BLOCKED", LATE, 3),
              entry(4, "NEEDS_CHANGE", LATE, 4)],
             records(LATE, LATE), 1, None),
            ("b-first-before-effective-date", date(2026, 12, 10),
             [entry(0, "NEEDS_CHANGE", early, 0),
              entry(1, "BLOCKED", early, 1),
              entry(2, "NEEDS_CHANGE", LATE, 2),
              entry(3, "BLOCKED", LATE, 3),
              entry(4, "NEEDS_CHANGE", LATE, 4)],
             records(early, LATE), 1, ["REVIEW-FIX-921-R1"]),
        )
        for name, pin, seq, rec, violations, disclosed in groups:
            with self.subTest(case=name):
                if pin is None:
                    res = self.check(seq, rec)
                else:
                    with _patch_effective(pin):
                        res = self.check(seq, rec)
                self.assertEqual(len(res["violations"]), violations,
                                 res["violations"])
                self.assertEqual(res["violations"][0]["rule"], "V3E")
                self.assertIn("R3 BLOCKED" if disclosed else "R1 BLOCKED",
                              res["violations"][0]["reason"])
                self.assertIn("ordering", res["violations"][0]["reason"])
                self.assertEqual([w for w in res["warnings"]
                                  if w["rule"] in ("V3", "V3E")], [],
                                 res["warnings"])
                receipts = [d["receipts"] for d in res["disclosures"]]
                self.assertEqual(receipts, [disclosed] if disclosed else [],
                                 res["disclosures"])

    def test_e6h_ordering_v3e_then_continuation_reports_once(self):
        # 同上第二处（裁定第 3 轮 Q5）：时序不成立的 V3E 报出之后，段内继续走到限
        # ——线末的 V3（第 4、7 行）与超限通过的 V3E（第 2 行）不再另报。标志的
        # 含义是「本段已经报出过违规」：披露不置位，它只压违规。
        # c 组（对照，两版都绿）：R2 在生效日前——披露一条；其后到限续跑的线末
        # V3 照报（标志未置位）。
        task = "FIX-922"

        def records(day):
            return {"questions": [self._ordering_sheet(
                        "Q-0123", "REVIEW-FIX-922-R2", day, task)],
                "decisions": [_decision("DEC-623", "Q-0123", day=day)],
                "units": {}, "events": [], "resolution_files": {}}

        def entry(n, conclusion, day=LATE):
            return _entry(task, n, conclusion, gate="G6", date=day,
                          ledger_min=n)

        head = [entry(0, "NEEDS_CHANGE"), entry(1, "NEEDS_CHANGE"),
                entry(2, "BLOCKED")]
        early = "2026-12-01"
        groups = (
            ("a-then-rework-past-the-fuse", None,
             head + [entry(n, "NEEDS_CHANGE") for n in (3, 4, 5, 6)],
             records(LATE), [("V3E", "R2 BLOCKED")]),
            ("b-then-over-limit-pass", None,
             head + [entry(n, "NEEDS_CHANGE") for n in (3, 4)]
             + [entry(5, "APPROVED")],
             records(LATE), [("V3E", "R2 BLOCKED")]),
            ("c-first-before-effective-date", date(2026, 12, 10),
             [entry(n, "NEEDS_CHANGE", early) for n in (0, 1)]
             + [entry(2, "BLOCKED", early)]
             + [entry(n, "NEEDS_CHANGE") for n in (3, 4, 5, 6)],
             records(early), [("V3", "R4 reached the fuse")]),
        )
        for name, pin, seq, rec, expected in groups:
            with self.subTest(case=name):
                if pin is None:
                    res = self.check(seq, rec)
                else:
                    with _patch_effective(pin):
                        res = self.check(seq, rec)
                found = [(v["rule"], needle) for v in res["violations"]
                         for rule, needle in expected
                         if v["rule"] == rule and needle in v["reason"]]
                self.assertEqual(len(res["violations"]), len(expected),
                                 res["violations"])
                self.assertEqual(found, expected, res["violations"])
                if name.startswith("c-"):
                    self.assertIn("R5, R6", res["violations"][0]["reason"])
                self.assertEqual([w for w in res["warnings"]
                                  if w["rule"] in ("V3", "V3E")], [],
                                 res["warnings"])
                receipts = [d["receipts"] for d in res["disclosures"]]
                self.assertEqual(
                    receipts,
                    [["REVIEW-FIX-922-R2"]] if name.startswith("c-") else [],
                    res["disclosures"])

    # ── E7 一行一合（合并规则） ──

    def test_e7a_unit_level_merge_fields(self):
        from checks.review_fuse import _FuseOutcome, _merge_disclosures
        out = _FuseOutcome()
        out.stats = {"disclosure_candidates": 0, "disclosure_warn": 0,
                     "disclosure_advisory": 0}
        for receipts, unknown in ((["REVIEW-T-R1"], False),
                                  (["REVIEW-T-R2"], True)):
            out.stats["disclosure_candidates"] += 1
            out.stats["disclosure_warn"] += 1
            out.disclosures.append({
                "task": "T", "line": "G6", "category": "over_limit_pass",
                "receipts": list(receipts), "level": "WARN", "decision": "",
                "non_user_decisions": [], "sheets": [],
                "note": "ratification: none" + ("; date unknown" if unknown
                                                else ""),
                "date_unknown": unknown, "all_unknown": unknown})
        _merge_disclosures(out)
        self.assertEqual(len(out.disclosures), 1)
        d = out.disclosures[0]
        self.assertEqual(d["receipts"], ["REVIEW-T-R1", "REVIEW-T-R2"])
        self.assertEqual(d["level"], "WARN")
        # 任一候选无日期 → 说明带 date unknown；全部无日期才用「日期不明」
        # 的行头。
        self.assertIn("date unknown", d["note"])
        self.assertTrue(d.get("date_unknown"))
        self.assertFalse(d.get("all_unknown"))
        self.assertEqual(len(out.warnings), 1)
        self.assertIn("before the escalation-record effective date",
                      out.warnings[0]["reason"])
        self.assertIn("REVIEW-T-R1", out.warnings[0]["reason"])
        self.assertIn("REVIEW-T-R2", out.warnings[0]["reason"])

    def test_e7b_end_to_end_merge_rel110_unbound(self):
        entries = [_entry("FIX-909", 0, "NEEDS_CHANGE"),
                   _entry("FIX-909", 1, "BLOCKED"),
                   _entry("FIX-909", 2, "NEEDS_CHANGE"),
                   _entry("FIX-909", 3, "BLOCKED"),
                   _entry("FIX-909", 4, "APPROVED")]
        with _patch_effective(date(2026, 12, 20)):
            res = self.check(entries)
        self.assertEqual(res["violations"], [], res["violations"])
        self.assertEqual(len(res["disclosures"]), 1, res["disclosures"])
        d = res["disclosures"][0]
        self.assertEqual(d["task"], "FIX-909")
        self.assertEqual(d["line"], "unbound")
        self.assertEqual(d["category"], "blocked_then_continued")
        self.assertEqual(d["receipts"], ["REVIEW-FIX-909-R1",
                                         "REVIEW-FIX-909-R3"])
        self.assertEqual(d["level"], "WARN")
        v3h = [w for w in res["warnings"] if w["rule"] == "V3H"]
        self.assertEqual(len(v3h), 1, res["warnings"])
        self.assertIn("REVIEW-FIX-909-R1", v3h[0]["reason"])
        self.assertIn("REVIEW-FIX-909-R3", v3h[0]["reason"])
        self.assertEqual(res["stats"]["disclosure_candidates"], 2)
        self.assertEqual(res["stats"]["date_exempt_segments"], 2)
        self.assertEqual(res["stats"]["disclosure_warn"], 2)
        self.assertEqual(res["stats"]["judged_segments"], 0)

    def test_e7c_explanatory_advisories_not_merged(self):
        # 补充件 4 §4 E7 合并规则「说明性 ADVISORY 不参与合并」（裁定第 3 轮 Q6 /
        # I4）：同任务、同线、同类别的两条说明性 ADVISORY 原样各占一行，回执不拼。
        from checks.review_fuse import _FuseOutcome, _merge_disclosures
        out = _FuseOutcome()
        row = {"task": "T", "line": "G6", "category": "resume_fallback",
               "receipts": ["REVIEW-T-R1"], "level": "ADVISORY",
               "decision": "", "non_user_decisions": [], "sheets": [],
               "note": "n"}
        out.disclosures = [row, dict(row, receipts=["REVIEW-T-R2"])]
        _merge_disclosures(out)
        self.assertEqual(len(out.disclosures), 2, out.disclosures)
        self.assertEqual(out.disclosures[0]["receipts"], ["REVIEW-T-R1"])
        self.assertEqual(out.disclosures[1]["receipts"], ["REVIEW-T-R2"])

    # ── E8 节函数输出形态 ──

    def test_e8_section_output_shape(self):
        import io
        from contextlib import redirect_stdout
        from unittest import mock as _mock
        fake = {"verdict": "FAIL", "reason": "x", "tasks_checked": 1,
                "violations": [{"rule": "V3", "task_id": "T",
                                "reason": "v"}],
                "warnings": [{"rule": "V3H", "task_id": "T", "reason": "w"}],
                "disclosures": [
                    {"task": "T", "line": "G6", "category": "over_limit_pass",
                     "receipts": ["REVIEW-T-R4"], "level": "WARN",
                     "decision": "", "non_user_decisions": [], "sheets": [],
                     "note": "ratification: none"},
                    {"task": "U", "line": "G6",
                     "category": "blocked_then_continued",
                     "receipts": ["REVIEW-U-R2"], "level": "ADVISORY",
                     "decision": "DEC-610",
                     "non_user_decisions": [], "sheets": ["Q-0104"],
                     "note": "disposition recorded: DEC-610（Q-0104）"}],
                "stats": {"judged_segments": 1}}
        calls = []
        buf = io.StringIO()
        with _mock.patch.object(
                health_review_sections, "emit_health_issue",
                lambda num, level, text: calls.append((num, level, text))):
            with redirect_stdout(buf):
                count = health_review_sections.section_30_review_closure(
                    lambda: fake)
        out = buf.getvalue()
        self.assertEqual(count, 1)
        # The WARN block prints each warning's own rule tag ([V3H]); the
        # level line comes from emit_health_issue (mocked above).
        self.assertEqual(out.count("[V3H]"), 1, out)
        self.assertEqual(out.count("[ADVISORY]"), 1, out)
        self.assertEqual(len(calls), 3, calls)
        self.assertEqual([c[1] for c in calls], ["FAIL", "WARN", "ADVISORY"])
        self.assertEqual(calls[2][2],
                         "1 stock-segment disclosure(s) (not judged)")
        # stats 行是节标题行之后的第一行内容行。
        content = [stripped for stripped in
                   (ln.strip("│ ") for ln in out.splitlines())
                   if stripped]
        self.assertEqual(content[0].startswith("┌─ Check 30"), True)
        self.assertTrue(content[1].startswith("stats:"), content[:3])
        self.assertLess(out.index("stats:"), out.index("[V3H]"))

    # ── E9 无日期回执（第 13 行末栏） ──

    def _e9_entries(self, conclusions):
        out = []
        for num, conclusion in enumerate(conclusions):
            e = _entry("FIX-910", num, conclusion, gate="G6")
            self._undated(e)
            out.append(e)
        return out

    def test_e9a_undated_over_limit_pass_disclosed(self):
        entries = self._e9_entries(
            ["NEEDS_CHANGE", "NEEDS_CHANGE", "NEEDS_CHANGE", "NEEDS_CHANGE",
             "APPROVED"])
        res = self.check(entries)
        self.assertEqual(res["violations"], [], res["violations"])
        v3h = [w for w in res["warnings"] if w["rule"] == "V3H"]
        self.assertEqual(len(v3h), 1, res["warnings"])
        reason = v3h[0]["reason"]
        for needle in ("not judged", "REVIEW-FIX-910-R4", "over_limit_pass",
                       "ratification: none", "date unknown"):
            self.assertIn(needle, reason)
        self.assertNotIn("before the escalation-record effective date",
                         reason)
        self.assertEqual(len(res["disclosures"]), 1, res["disclosures"])
        d = res["disclosures"][0]
        self.assertEqual(d["category"], "over_limit_pass")
        self.assertEqual(d["level"], "WARN")
        self.assertEqual(d["decision"], "")
        self.assertEqual(d["note"], "ratification: none; date unknown")
        stats = res["stats"]
        self.assertEqual(stats["judged_segments"], 0, stats)
        self.assertEqual(stats["date_exempt_segments"], 1, stats)
        self.assertEqual(stats["disclosure_candidates"], 1, stats)
        self.assertEqual(stats["disclosure_warn"], 1, stats)
        self.assertEqual(stats["skipped_judgments"], 1, stats)
        self.assertEqual(stats["limit_hits"], 1, stats)

    def test_e9b_undated_legal_pass_zero_output(self):
        # C3 先红读数：v1 缺口乙使 row 1 走披露路径 → skipped_judgments==1；
        # 修后 row 1 全日期侧零输出 → 0。
        entries = self._e9_entries(
            ["NEEDS_CHANGE", "NEEDS_CHANGE", "NEEDS_CHANGE", "APPROVED"])
        res = self.check(entries)
        self.assertEqual(res["violations"], [], res["violations"])
        self.assertEqual(res["warnings"], [], res["warnings"])
        self.assertEqual(res["disclosures"], [], res["disclosures"])
        self.assertEqual(res["stats"]["skipped_judgments"], 0, res["stats"])

    def test_e9c_undated_fuse_not_escalated_disclosed(self):
        entries = self._e9_entries(
            ["NEEDS_CHANGE", "NEEDS_CHANGE", "NEEDS_CHANGE", "NEEDS_CHANGE"])
        res = vw.check_review_closure(review_sequence=entries,
                                      plan_tracker_completed={"FIX-910": True})
        self.assertEqual([v for v in res["violations"]
                          if v["rule"] in ("V3", "V3E")], [],
                         res["violations"])
        v3h = [w for w in res["warnings"] if w["rule"] == "V3H"]
        self.assertEqual(len(v3h), 1, res["warnings"])
        self.assertIn("fuse_not_escalated", v3h[0]["reason"])
        self.assertIn("date unknown", v3h[0]["reason"])
        v1 = [v for v in res["violations"] if v["rule"] == "V1"]
        self.assertEqual(len(v1), 1, res["violations"])
        self.assertEqual(res["stats"]["skipped_judgments"], 1, res["stats"])
        self.assertEqual(res["stats"]["limit_hits"], 1, res["stats"])

    def test_e9d_undated_with_disposition_advisory(self):
        # J7 全等断言：编号用存储原样（不得 DEC-DEC- 双前缀）。
        entries = self._e9_entries(
            ["NEEDS_CHANGE", "NEEDS_CHANGE", "NEEDS_CHANGE", "NEEDS_CHANGE",
             "APPROVED"])
        records = {"questions": [_sheet("Q-0104", state="registered",
                                        trigger="REVIEW-FIX-910-R4",
                                        task="FIX-910", gate="G6")],
                   "decisions": [_decision("DEC-610", "Q-0104",
                                           content="处置 REVIEW-FIX-910-R4")],
                   "units": {}, "events": [], "resolution_files": {}}
        res = self.check(entries, records)
        self.assertEqual(len(res["disclosures"]), 1, res["disclosures"])
        d = res["disclosures"][0]
        self.assertEqual(d["level"], "ADVISORY")
        self.assertEqual(d["decision"], "DEC-610")
        self.assertEqual(d["note"],
                         "disposition recorded: DEC-610（Q-0104）; "
                         "date unknown")
        self.assertEqual([w for w in res["warnings"]
                          if w["rule"] == "V3H"], [], res["warnings"])
        stats = res["stats"]
        self.assertEqual(stats["disclosure_candidates"], 1, stats)
        self.assertEqual(stats["date_exempt_segments"], 1, stats)
        self.assertEqual(stats["skipped_judgments"], 1, stats)
        self.assertEqual(stats["disclosure_warn"], 0, stats)

    # ── J2 合并说明按候选分组 ──

    def test_j2_merged_note_grouped_per_candidate(self):
        from checks.review_fuse import _FuseOutcome, _merge_disclosures
        out = _FuseOutcome()
        out.disclosures = [
            {"task": "T", "line": "G6", "category": "over_limit_pass",
             "receipts": ["REVIEW-T-R4"], "level": "ADVISORY",
             "decision": "DEC-610", "non_user_decisions": [],
             "sheets": ["Q-0104"],
             "note": "disposition recorded: DEC-610（Q-0104）",
             "date_unknown": False},
            {"task": "T", "line": "G6", "category": "over_limit_pass",
             "receipts": ["REVIEW-T-R9"], "level": "WARN",
             "decision": "", "non_user_decisions": [], "sheets": [],
             "note": "ratification: none", "date_unknown": False},
        ]
        _merge_disclosures(out)
        self.assertEqual(len(out.disclosures), 1)
        note = out.disclosures[0]["note"]
        # 每组前缀该候选的回执编号：已处置与待处置分得清。
        self.assertIn("REVIEW-T-R4: disposition recorded: DEC-610（Q-0104）",
                      note)
        self.assertIn("REVIEW-T-R9: ratification: none", note)
        self.assertEqual(out.disclosures[0]["level"], "WARN")

    # ── J4 两守卫：导入面与去重 ──

    def test_j4a_lazy_import_guard_subprocess(self):
        # import verify_workflow 之后 sys.modules 没有 checks.review_fuse；
        # 第一次调用 Check 30 之后有。
        script = (
            "import sys\n"
            "sys.path.insert(0, '.')\n"
            "import verify_workflow\n"
            "assert 'checks.review_fuse' not in sys.modules, "
            "'cold start already imports checks.review_fuse'\n"
            "try:\n"
            "    verify_workflow.check_review_closure(review_sequence=[])\n"
            "except ImportError:\n"
            "    print('LAZY-RED: ImportError at Check 30')\n"
            "    raise SystemExit(0)\n"
            "assert 'checks.review_fuse' in sys.modules, "
            "'not imported after Check 30'\n"
            "print('LAZY-GREEN')\n")
        proc = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-c", script],
            cwd=str(_INFRA_DIR), capture_output=True, text=True,
            encoding="utf-8", timeout=120)
        self.assertIn("LAZY-GREEN", proc.stdout, proc.stdout + proc.stderr)
        self.assertNotIn("LAZY-RED", proc.stdout)

    def test_j4b_disclosure_receipts_deduplicated(self):
        # 同一轮两份回执同编号（活路径证据行 + 回执文件各带一份的形状）：
        # 判定输入不去重（N-3 按轮计），披露行的回执编号列表去重。
        base = _entry("FIX-911", 0, "NEEDS_CHANGE", gate="G6")
        entries = [dict(base)]
        entries.append(dict(base))  # 同 id 双份（同轮双记录）
        entries += [_entry("FIX-911", n, "NEEDS_CHANGE", gate="G6")
                    for n in (1, 2, 3)]
        dup = _entry("FIX-911", 4, "APPROVED", gate="G6")
        entries.append(dict(dup))
        entries.append(dict(dup))
        with _patch_effective(date(2026, 12, 20)):
            res = self.check(entries)
        self.assertEqual(len(res["disclosures"]), 1, res["disclosures"])
        receipts = res["disclosures"][0]["receipts"]
        self.assertEqual(len(receipts), len(set(receipts)), receipts)

    # ── J9 第 10 行提示只在阻断是任务最新一轮时给 ──

    def test_j9_row10_hint_only_when_latest_round(self):
        # 线末是到限前的 BLOCKED，而任务最新轮在别的线上：熔断面零输出。
        # 空 records（非 None）绕开「无法核对」短路，真正走到 row 10。
        # 轮次编号 R0..R9 连续（G6 线补 R3..R8）：若缺轮，V2 连续性违规
        # 在 check_review_closure 里先 continue，任务级 fuse 输出的挂载
        # 点在它之后——先红会被掩蔽（v1 红副本实测成因）。
        unbound = [_entry("FIX-912", 0, "NEEDS_CHANGE"),
                   _entry("FIX-912", 1, "NEEDS_CHANGE"),
                   _entry("FIX-912", 2, "BLOCKED")]
        other = [_entry("FIX-912", n, "APPROVED", gate="G6")
                 for n in range(3, 10)]
        empty = {"questions": [], "decisions": [], "units": {}, "events": [],
                 "resolution_files": {}}
        res = self.check(unbound + other, empty)
        # v2 判定：R2 是到限前 BLOCKED（仅 2 份 NC，未到限），熔断未触发；
        # 任务最新轮 R9 在 G6 线——row 10 提示不发，熔断面零输出。
        self.assertEqual(res["stats"].get("limit_hits"), 0, res["stats"])
        fuse_warns = [w for w in res["warnings"]
                      if w["rule"] in ("V3E", "V3", "V3H")]
        self.assertEqual(fuse_warns, [], res["warnings"])
        self.assertEqual([v for v in res["violations"]
                          if v["rule"] in ("V3", "V3E")], [],
                         res["violations"])
        self.assertEqual(res["disclosures"], [])

    # ── K2 T-投影一致性 ──

    def test_k2_projection_consistency(self):
        import json as _json
        plugin_root = _INFRA_DIR.parent
        registry = _json.loads((plugin_root / "core" /
                                "loop-engineering-registry.json")
                               .read_text(encoding="utf-8"))
        reg_value = registry["review_segment_fuse"]["max_rework_rounds"]
        transitions = _json.loads(
            (plugin_root / "infra" / "fixtures" / "m0" /
             "task_transitions.json").read_text(encoding="utf-8"))
        from checks.review_domain import REVIEW_MAX_ROUNDS
        from checks import review_fuse as _rf
        import contracts
        self.assertEqual(reg_value, 3)
        self.assertEqual(reg_value, REVIEW_MAX_ROUNDS)
        self.assertEqual(reg_value, contracts.REVIEW_CIRCUIT_BREAKER_ROUNDS)
        self.assertEqual(reg_value,
                         transitions["review_circuit_breaker_rounds"])
        self.assertEqual(reg_value, _rf.FUSE_FALLBACK_LIMIT)
        proto = (plugin_root / "references" /
                 "behavior-protocol.md").read_text(encoding="utf-8")
        self.assertIn("最多复审 3 次", proto)
        # REL-113 B5 docs sync: C3/T2 now say "段内第 4 次 NEEDS_CHANGE
        # （本审查段内退改计数达到上限+1）"; the threshold values stay 3/4.
        self.assertIn("退改计数达到上限+1", proto)
        self.assertIn("第 4 次 NEEDS_CHANGE", proto)


class K1CoverageTests(_EffectiveDatePinnedMixin, unittest.TestCase):
    """K1 对照表补用的设计用例（addendum-2 第 8 节等）。

    P6 与 F2-b、F3-c 的 (i) 不在本类：P6 的旧判词被补充件 4 §2.1 取代
    （e3 的 a-c5 子例钉住新语义），F2-b 由 test_n3 覆盖，F3-c 的 (i) 由
    test_n14 覆盖——对照表里写明对应关系。
    """

    def check(self, entries, records=None):
        kw = {} if records is None else {"escalation_records": records}
        return vw.check_review_closure(review_sequence=entries, **kw)

    def test_p7_pre_effective_over_limit_pass_asked_sheet_warn(self):
        # 生效日前的超限通过；提问单已问未答；没有决定日志 ->
        # V3H WARN 一条（含 not judged 与 ratification: none），零违规。
        entries = [_entry("FIX-903", n, "NEEDS_CHANGE", gate="G7")
                   for n in range(4)]
        entries.append(_entry("FIX-903", 4, "APPROVED", gate="G7"))
        records = {"questions": [_sheet("Q-0201", state="asked",
                                        trigger="REVIEW-FIX-903-R4",
                                        gate="G7", task="FIX-903")],
                   "decisions": [], "units": {}, "events": [],
                   "resolution_files": {}}
        with _patch_effective(date(2026, 12, 20)):
            res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        v3h = [w for w in res["warnings"] if w["rule"] == "V3H"]
        self.assertEqual(len(v3h), 1, res["warnings"])
        self.assertIn("not judged", v3h[0]["reason"])
        self.assertIn("ratification: none", v3h[0]["reason"])
        self.assertEqual(len(res["disclosures"]), 1, res["disclosures"])
        self.assertEqual(res["disclosures"][0]["level"], "WARN")
        self.assertEqual(res["stats"]["disclosure_candidates"], 1, res["stats"])
        self.assertEqual(res["stats"]["disclosure_warn"], 1, res["stats"])
        self.assertEqual(res["stats"]["disclosure_advisory"], 0, res["stats"])

    def test_s5_row10_latest_blocked_with_asked_sheet_zero_output(self):
        # 到限前 BLOCKED 是任务最新一轮，且提问单已问（asked）->
        # 第 10 行零新增输出（V1 照旧由任务级检查自管）。
        entries = [_entry("FIX-904", 0, "NEEDS_CHANGE", gate="G8"),
                   _entry("FIX-904", 1, "NEEDS_CHANGE", gate="G8"),
                   _entry("FIX-904", 2, "BLOCKED", gate="G8")]
        records = {"questions": [_sheet("Q-0202", state="asked",
                                        trigger="REVIEW-FIX-904-R2",
                                        gate="G8", task="FIX-904")],
                   "decisions": [], "units": {}, "events": [],
                   "resolution_files": {}}
        res = self.check(entries, records)
        # V1 照旧：终局 BLOCKED 的任务级违规保持必报（与本例无关）；
        # 第 10 行熔断面零新增。
        self.assertEqual([v for v in res["violations"]
                          if v["rule"] in ("V3", "V3E")], [],
                         res["violations"])
        self.assertEqual([w for w in res["warnings"]
                          if w["rule"] in ("V3", "V3E", "V3H")], [],
                         res["warnings"])
        self.assertEqual(res["disclosures"], [], res["disclosures"])
        self.assertEqual(res["stats"].get("limit_hits"), 0, res["stats"])

    def test_s11_row9_asked_sheet_then_resume_one_hint(self):
        # 到限前 BLOCKED 的提问单已问未答，其后续审 ->
        # WARN 一条「升级提问未完成即续审」，指名提问单与状态；零违规。
        entries = [_entry("FIX-904", 0, "NEEDS_CHANGE", gate="G8"),
                   _entry("FIX-904", 1, "NEEDS_CHANGE", gate="G8"),
                   _entry("FIX-904", 2, "BLOCKED", gate="G8"),
                   _entry("FIX-904", 3, "NEEDS_CHANGE", gate="G8")]
        records = {"questions": [_sheet("Q-0203", state="asked",
                                        trigger="REVIEW-FIX-904-R2",
                                        gate="G8", task="FIX-904")],
                   "decisions": [], "units": {}, "events": [],
                   "resolution_files": {}}
        with _frozen_today():
            res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        hints = [w for w in res["warnings"]
                 if w["rule"] == "V3E" and "Q-0203" in w["reason"]]
        self.assertEqual(len(hints), 1, res["warnings"])
        self.assertIn("incomplete (state asked)", hints[0]["reason"])
        self.assertEqual(res["stats"].get("limit_hits"), 0, res["stats"])

    def test_n6_blocked_then_pass_without_sheet_row9_hint(self):
        # R0 改、R1 BLOCKED（带单元绑定）、R2 通过，无提问单 ->
        # 第 9 行提示一条（未提问即续审），零违规，熔断未触发。
        entries = [_entry("FIX-905", 0, "NEEDS_CHANGE", gate="G9"),
                   _entry("FIX-905", 1, "BLOCKED", gate="G9", unit="U9"),
                   _entry("FIX-905", 2, "APPROVED", gate="G9")]
        empty = {"questions": [], "decisions": [], "units": {}, "events": [],
                 "resolution_files": {}}
        res = self.check(entries, empty)
        self.assertEqual(res["violations"], [], res["violations"])
        hints = [w for w in res["warnings"]
                 if w["rule"] == "V3E" and "no escalation sheet" in w["reason"]]
        self.assertEqual(len(hints), 1, res["warnings"])
        self.assertIn("R1 BLOCKED is followed by R2", hints[0]["reason"])
        self.assertEqual(res["stats"].get("limit_hits"), 0, res["stats"])

    def test_n1_fuse_not_escalated_v3_names_both_registry_entrances(self):
        # R0-R3 改后无记录 -> V3 一条：上限文案 + 两个补登记入口。
        entries = [_entry("FIX-906", n, "NEEDS_CHANGE", gate="G9")
                   for n in range(4)]
        empty = {"questions": [], "decisions": [], "units": {}, "events": [],
                 "resolution_files": {}}
        res = self.check(entries, empty)
        v3 = [v for v in res["violations"] if v["rule"] == "V3"]
        self.assertEqual(len(v3), 1, res["violations"])
        self.assertIn("max rework rounds 3", v3[0]["reason"])
        self.assertIn("BLOCKED receipt", v3[0]["reason"])
        self.assertIn("question-batch new", v3[0]["reason"])
        # S12 文案条款：停放指引不含会被拒的 --unit 命令形态（N5）。
        self.assertNotIn("--unit", v3[0]["reason"])

    def test_f3c_ii_unreadable_disclosure_only_advisory_companion(self):
        # 决定快照不可读而只有披露候选需要 -> 披露行标注未核对，
        # 另给一条 ADVISORY，零违规（addendum-2 §3 分级第二级）。
        entries = [_entry("FIX-903", n, "NEEDS_CHANGE", gate="G7")
                   for n in range(4)]
        entries.append(_entry("FIX-903", 4, "APPROVED", gate="G7"))
        records = {"questions": [], "decisions": None, "units": {},
                   "events": [], "resolution_files": {},
                   "unreadable": {"decisions":
                                  "lock path is not a directory"}}
        with _patch_effective(date(2026, 12, 20)):
            res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        levels = sorted(d["level"] for d in res["disclosures"])
        self.assertEqual(levels, ["ADVISORY", "WARN"], res["disclosures"])
        warn_row = next(d for d in res["disclosures"]
                        if d["level"] == "WARN")
        self.assertIn("disposition unverified", warn_row["note"])
        companion = next(d for d in res["disclosures"]
                         if d["level"] == "ADVISORY")
        # 补充件 2 §3.3 的类别名（裁定第 3 轮 I1）。
        self.assertEqual(companion["category"], "disclosure_unverified")
        self.assertIn("disposition state not checked", companion["note"])
        self.assertIn("lock path is not a directory", companion["note"])
        self.assertEqual(res["stats"]["disclosure_advisory"], 1, res["stats"])

    def test_f3c_ii_only_events_unreadable_no_unverified_mark(self):
        # 「处置状态未核对」只由披露候选真正依赖的原件触发（裁定第 3 轮 I3；补充件
        # 2 §3.2 第二级、§5.1 末句）：只有事件日志不可读、提问单与决定快照可读
        # 时——披露行不注记，没有伴生 ADVISORY，V3H 行数不变。
        entries = [_entry("FIX-903", n, "NEEDS_CHANGE", gate="G7",
                          date="2026-12-01") for n in range(4)]
        entries.append(_entry("FIX-903", 4, "APPROVED", gate="G7",
                              date="2026-12-01"))
        records = {"questions": [], "decisions": [], "units": {}, "events": [],
                   "resolution_files": {},
                   "unreadable": {"events": "loop-event-log.jsonl missing"}}
        with _patch_effective(date(2026, 12, 20)):
            res = self.check(entries, records)
        self.assertEqual(res["violations"], [], res["violations"])
        v3h = [w for w in res["warnings"] if w["rule"] == "V3H"]
        self.assertEqual(len(v3h), 1, res["warnings"])
        self.assertEqual(len(res["disclosures"]), 1, res["disclosures"])
        self.assertEqual(res["disclosures"][0]["level"], "WARN")
        self.assertEqual(res["disclosures"][0]["note"], "ratification: none")
        self.assertEqual(res["stats"]["disclosure_advisory"], 0, res["stats"])

    def test_t_zero_original_reads_on_isolated_fixture_path(self):
        # 隔离项目（没有任何段需要记录）走夹具路径：四类原件读取 0 次，
        # 不触碰任何活读取器（活路径的零读取由 A3 的 cwd 探针另行核对）。
        entries = [_entry("FIX-907", 0, "NEEDS_CHANGE", gate="G5"),
                   _entry("FIX-907", 1, "NEEDS_CHANGE", gate="G5"),
                   _entry("FIX-907", 2, "APPROVED", gate="G5")]
        import types
        from checks import review_fuse as review_fuse_module
        sentinel = types.ModuleType("question_batch")

        def _boom(*_a, **_k):
            raise AssertionError("live original read attempted")

        sentinel._load = _boom
        captured = []
        orig_init = review_fuse_module._Records.__init__

        def _spy(self, *a, **k):
            captured.append(self)
            orig_init(self, *a, **k)
        with mock.patch.dict(sys.modules, {"question_batch": sentinel}):
            with mock.patch.object(review_fuse_module._Records, "__init__",
                                   _spy):
                res = self.check(entries)
        self.assertEqual(res["violations"], [], res["violations"])
        self.assertEqual([w for w in res["warnings"]
                          if w["rule"] in ("V3", "V3E", "V3H")], [],
                         res["warnings"])
        self.assertEqual(len(captured), 1)
        self.assertIsNone(captured[0].governance_dir)
        self.assertEqual(captured[0].counters, {},
                         "any original read would bump a counter")

    # ── Q3 提问单的读取触发（补充件 5 §3.2 例外；裁定第 3 轮 I7） ──

    def test_q3_question_list_read_is_judged_per_round(self):
        # 线归属要用到提问单时（N-2 第三优先）才读一次提问单。判据按轮，与归属
        # 映射的适用条件是同一个：该轮没有门也没有链名，并且含 BLOCKED
        # （「链名」不含 canonical 链，BLOCKED 用 _Round.is_blocked 的归一化）。
        # 形状四用非 canonical 的链名；形状五（裁定第 4 轮 Q5）是 canonical 链名
        # ——那一轮既无门绑定也无链名，读 1 次；冻结第二版对条目带 chain 键就不
        # 读，是 0 次（反向的先红）。
        from checks import review_fuse as review_fuse_module

        def build(entries):
            calls = []

            def getter():
                calls.append(1)
                return []

            rounds = review_fuse_module._build_rounds(entries, getter)
            return len(calls), rounds

        shapes = (
            # 1：只有一条不带门与链的通过回执——0 次。
            ("1-unbound-pass-receipt", 0,
             [_entry("FIX-930", 0, "APPROVED")]),
            # 2：一轮不带门与链、含 BLOCKED——1 次。
            ("2-unbound-blocked-round", 1,
             [_entry("FIX-930", 0, "BLOCKED")]),
            # 3：一轮里一份带门绑定的回执加一份不带绑定的 BLOCKED——0 次。
            ("3-gate-bound-plus-unbound-blocked", 0,
             [_entry("FIX-930", 0, "NEEDS_CHANGE", gate="G6"),
              _entry("FIX-930", 0, "BLOCKED")]),
            # 4：一轮只有带链名的回执且含 BLOCKED——0 次。
            ("4-chain-named-blocked-round", 0,
             [_entry("FIX-930", 0, "BLOCKED", chain="RELEASE-M3")]),
            # 5：一轮只有带 canonical 链名的回执且含 BLOCKED——1 次。
            ("5-canonical-chain-named-blocked-round", 1,
             [_entry("FIX-930", 0, "BLOCKED",
                     chain=review_fuse_module._CANONICAL_CHAIN)]),
        )
        for name, expected, entries in shapes:
            with self.subTest(shape=name):
                calls, rounds = build(entries)
                self.assertEqual(calls, expected)
                # 同批建议（裁定第 4 轮 Q4 (b)）：取数器不被调用，就没有提问单
                # 可归线——形状一的轮归未绑定线。
                if name.startswith("1-"):
                    self.assertEqual(rounds[0].line, "unbound")
                    self.assertEqual(rounds[0].sheet_gate, None)

    def _live_project(self, result):
        """隔离项目（活路径）：一条机器写入的复审回执，不带门与单元绑定。"""
        import tempfile
        import review_record
        from tests.test_review_record import _prepare_review_repository
        temp = tempfile.TemporaryDirectory(prefix="fix657-q3-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        _prepare_review_repository(root)
        write = {"task_id": "FIX-9997", "round_n": 0, "result": result,
                 "report_path": str(root / "report.md"),
                 "reviewer": "Code Reviewer", "root": root}
        if result == "BLOCKED":
            (root / "report.md").write_text(
                "# Review source\n\nunresolved_blockers=1\n", encoding="utf-8")
            write["awaiting_user"] = True
        summary = review_record.write_review_record(**write)
        self.assertNotIn("error", summary, summary)
        return root / ".governance"

    def _live_read(self, gov):
        """活路径 Check 30：四类原件读取计数（_Records.counters）与提问单
        取数器（sheets_getter）的调用次数，取法照 Coordinator 的探针
        probe_zero_read_s2.py。"""
        from checks import review_fuse as review_fuse_module
        captured = []
        orig_init = review_fuse_module._Records.__init__

        def _spy(self, *args, **kwargs):
            captured.append(self)
            orig_init(self, *args, **kwargs)

        getter_calls = []
        orig_build = review_fuse_module._build_rounds

        def _spy_build(entries, sheets_getter):
            def counting_getter(*args, **kwargs):
                getter_calls.append(1)
                return sheets_getter(*args, **kwargs)
            return orig_build(entries,
                              counting_getter if callable(sheets_getter)
                              else sheets_getter)

        with mock.patch.object(vw, "SAMPLE_PATH", gov / "plan-tracker.md"), \
                mock.patch.object(vw, "EVIDENCE_PATH", gov / "evidence-log.md"), \
                mock.patch.object(vw, "GOVERNANCE_DIR", gov), \
                mock.patch.object(review_fuse_module._Records, "__init__",
                                  _spy), \
                mock.patch.object(review_fuse_module, "_build_rounds",
                                  _spy_build):
            res = vw.check_review_closure()
        self.assertEqual(len(captured), 1)
        return res, dict(captured[0].counters), len(getter_calls)

    def test_q3_live_unbound_pass_receipt_reads_no_question_list(self):
        # 一条不带门与链的通过回执：没有任何段需要记录，也没有归属用的读取——
        # 四类原件读取计数里没有 questions，取数器 0 次，判定 PASS。
        res, counters, getter_calls = self._live_read(self._live_project("APPROVED"))
        self.assertEqual(res["verdict"], "PASS", res["reason"])
        self.assertNotIn("questions", counters, counters)
        self.assertEqual(getter_calls, 0)
        self.assertEqual(res["disclosures"], [], res["disclosures"])

    def test_q3_live_unbound_blocked_latest_round_reads_question_list_once(self):
        # 对照（例外的那一次读取，两版都绿）：一条不带门与链、带 awaiting_user 的
        # BLOCKED 最新轮——读一次提问单；熔断面零输出（判定结果由现行规则决定，
        # 任务级检查自管，这里不断言判定为 PASS）。
        res, counters, getter_calls = self._live_read(self._live_project("BLOCKED"))
        self.assertEqual(counters.get("questions"), 1, counters)
        self.assertEqual(getter_calls, 1)
        self.assertEqual([v for v in res["violations"]
                          if v["rule"] in ("V3", "V3E", "V3U")], [],
                         res["violations"])
        self.assertEqual([w for w in res["warnings"]
                          if w["rule"] in ("V3", "V3E", "V3H")], [],
                         res["warnings"])
        self.assertEqual(res["disclosures"], [], res["disclosures"])


class SegmentInstrumentationTests(_EffectiveDatePinnedMixin, unittest.TestCase):
    """FIX-664 B02 — read-only segment counters the write side consumes."""

    def _records(self):
        from checks import review_fuse
        return review_fuse._Records(fixture=_readable_records())

    def test_walk_line_records_entering_counts_and_open_segment_final(self):
        from checks import review_fuse
        task = "FIX-970"
        entries = [_entry(task, 0, "NEEDS_CHANGE", gate="G6"),
                   _entry(task, 1, "NEEDS_CHANGE", gate="G6")]
        out = review_fuse.evaluate_fuse({task: entries}, self._records(),
                                        max_rounds=3)
        self.assertEqual(out.segment_nc["G6"], {0: 0, 1: 1})
        self.assertEqual(out.segment_final["G6"], 2)

    def test_pass_terminal_closes_the_segment_instrumentation(self):
        from checks import review_fuse
        task = "FIX-971"
        entries = [_entry(task, 0, "NEEDS_CHANGE", gate="G6"),
                   _entry(task, 1, "NEEDS_CHANGE", gate="G6"),
                   _entry(task, 2, "APPROVED", gate="G6"),
                   _entry(task, 3, "NEEDS_CHANGE", gate="G6")]
        out = review_fuse.evaluate_fuse({task: entries}, self._records(),
                                        max_rounds=3)
        self.assertEqual(out.segment_nc["G6"], {0: 0, 1: 1, 2: 2, 3: 0})
        self.assertEqual(out.segment_final["G6"], 1)

    def test_segment_rework_state_reads_the_gate_line_from_the_ledger(self):
        import tempfile
        from authority_ledger import LedgerWriter
        from checks import review_fuse
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gov = root / ".governance"
            gov.mkdir()
            writer = LedgerWriter(gov, actor="review_record")
            for round_n, verdict in enumerate(("NEEDS_CHANGE", "NEEDS_CHANGE")):
                writer.transact([("review_recorded", {
                    "review_id": f"REVIEW-FIX-972-R{round_n}",
                    "task_id": "FIX-972", "round": round_n,
                    "verdict": verdict, "reviewer": "Code Reviewer",
                    "report_path": "report.md", "report_sha256": "0" * 64,
                    "commit": "git:unavailable", "worktree": "clean",
                    "bindings": [], "scope": "full",
                    "loop_binding": {"unit": "FIX-972", "gate": "G6",
                                     "iteration": 0, "attempt": round_n}})])
            self.assertEqual(review_fuse.segment_rework_state(
                gov, "FIX-972", "G6", 0), 0)
            self.assertEqual(review_fuse.segment_rework_state(
                gov, "FIX-972", "G6", 1), 1)
            self.assertEqual(review_fuse.segment_rework_state(
                gov, "FIX-972", "G6", 2), 2)


class Rel113B5FuseTests(_EffectiveDatePinnedMixin, unittest.TestCase):
    """REL-113 B5 — FIX-671 first shape and FIX-678 ``refs.unit`` recovery."""

    def check(self, entries, records):
        return vw.check_review_closure(review_sequence=entries,
                                       escalation_records=records)

    # ── shared FIX-671 fixtures ──────────────────────────────────────────

    @staticmethod
    def _post_limit_entries(task="FIX-930", gate="G7", unit=None):
        entries = [_entry(task, n, "NEEDS_CHANGE", gate=gate)
                   for n in range(4)]
        entries.append(_entry(task, 4, "BLOCKED", gate=gate, unit=unit,
                              ledger_min=40))
        return entries

    @staticmethod
    def _release(did="DEC-910", *, content=None, day=LATE, decider="用户"):
        return {
            "id": did, "date": day, "decider": decider,
            "content": content if content is not None else
                       "解除 REVIEW-FIX-930-R4 的缺口；引用 Q-0130。",
            "cells": []}

    @staticmethod
    def _release_records(task="FIX-930", gate="G7", release=None,
                         sheet_unit="U1", events=None, questions=None,
                         decisions=None):
        sheet = _sheet("Q-0130", trigger=f"REVIEW-{task}-R4", gate=gate,
                       unit=sheet_unit, task=task)
        chain = _decision("DEC-900", "Q-0130")
        decisions = list(decisions) if decisions is not None else [chain]
        if release is not None:
            decisions.append(release)
        return {"questions": list(questions) if questions is not None
                else [sheet],
                "decisions": decisions, "units": {},
                "events": list(events or []), "resolution_files": {}}

    @staticmethod
    def _fuse_violations(res):
        return [v for v in res["violations"] if v["rule"] in ("V3", "V3E", "V3U")]

    @staticmethod
    def _fuse_warnings(res):
        return [w for w in res["warnings"] if w["rule"] in ("V3", "V3E", "V3H")]

    # ── FIX-671 first shape: a user decision releases the V3E ───────────

    def test_fix671_first_shape_released_by_user_decision(self):
        res = self.check(self._post_limit_entries(unit="U1"),
                         self._release_records(release=self._release()))
        self.assertEqual(self._fuse_violations(res), [], res["violations"])
        released = [w for w in res["warnings"]
                    if "released by DEC-910" in w["reason"]]
        self.assertEqual(len(released), 1, res["warnings"])
        self.assertEqual(released[0]["rule"], "V3E")
        self.assertIn("R4", released[0]["reason"])
        self.assertIn("missing: unit resolution", released[0]["reason"])
        self.assertIn("user decision naming this receipt and a related sheet",
                      released[0]["reason"])

    def test_fix671_without_a_release_decision_the_v3e_stays(self):
        # 无记录仍通过（不得变绿）：同一形状没有决定行时 V3E 保持。
        res = self.check(self._post_limit_entries(unit="U1"),
                         self._release_records())
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertIn("missing: unit resolution", v3e[0]["reason"])

    def test_fix671_release_keeps_segment_counters_unchanged(self):
        baseline = self.check(self._post_limit_entries(unit="U1"),
                              self._release_records())
        released = self.check(self._post_limit_entries(unit="U1"),
                              self._release_records(release=self._release()))
        for key in ("valid_chains", "judged_segments", "limit_hits",
                    "date_exempt_segments", "disclosure_warn",
                    "disclosure_advisory"):
            self.assertEqual(baseline["stats"].get(key),
                             released["stats"].get(key), key)
        self.assertEqual(released["stats"]["limit_hits"], 1, released["stats"])
        self.assertEqual(released["stats"]["judged_segments"], 1,
                         released["stats"])

    def test_fix671_non_user_decision_does_not_release(self):
        res = self.check(self._post_limit_entries(unit="U1"),
                         self._release_records(
                             release=self._release(decider="Coordinator")))
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertEqual([w for w in res["warnings"]
                          if "released by DEC-910" in w["reason"]], [])

    def test_fix671_decision_dated_before_the_blocked_does_not_release(self):
        res = self.check(self._post_limit_entries(unit="U1"),
                         self._release_records(
                             release=self._release(day="2026-12-10")))
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertEqual([w for w in res["warnings"]
                          if "released by DEC-910" in w["reason"]], [])

    def test_fix671_decision_not_naming_the_blocked_does_not_release(self):
        res = self.check(self._post_limit_entries(unit="U1"),
                         self._release_records(
                             release=self._release(content="解除缺口；引用 Q-0130。")))
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])

    def test_fix671_decision_naming_extra_receipts_does_not_release(self):
        # 一份决定最多解除一个 BLOCKED：正文 REVIEW id 集合必须恰为 {B.id}。
        release = self._release(
            content="解除 REVIEW-FIX-930-R4 与 REVIEW-FIX-930-R5；引用 Q-0130。")
        res = self.check(self._post_limit_entries(unit="U1"),
                         self._release_records(release=release))
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertEqual([w for w in res["warnings"]
                          if "released by DEC-910" in w["reason"]], [])

    def test_fix671_other_line_decision_does_not_release(self):
        # 他线的决定：引用的是另一条任务/线的提问单，不是指名 B 的提问单。
        task = "FIX-930"
        entries = self._post_limit_entries(task=task, unit="U1")
        entries.append(_entry("FIX-931", 0, "APPROVED", gate="G7"))
        question = _sheet("Q-0130", trigger=f"REVIEW-{task}-R4", gate="G7",
                          unit="U1", task=task)
        other = _sheet("Q-0139", trigger="REVIEW-FIX-931-R0", gate="G7",
                       unit=None, task="FIX-931")
        release = self._release(
            content="解除 REVIEW-FIX-930-R4 的缺口；引用 Q-0139。")
        records = self._release_records(
            task=task, release=release, questions=[question, other],
            decisions=[_decision("DEC-900", "Q-0130")])
        res = self.check(entries, records)
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertEqual([w for w in res["warnings"]
                          if "released by DEC-910" in w["reason"]], [])

    def test_fix671_used_chain_decision_cannot_also_release(self):
        # 条件 5：已被用作链决定的同一行不能再承担解除。
        used = self._release(did="DEC-911")
        records = self._release_records(decisions=[used])
        res = self.check(self._post_limit_entries(unit="U1"), records)
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertEqual([w for w in res["warnings"]
                          if "released by DEC-911" in w["reason"]], [])

    def test_fix671_pre_limit_ordering_v3e_is_not_released(self):
        task = "FIX-934"
        entries = [_entry(task, 0, "NEEDS_CHANGE", gate="G7"),
                   _entry(task, 1, "BLOCKED", gate="G7", unit="U1",
                          ledger_min=10),
                   _entry(task, 2, "APPROVED", gate="G7", ledger_min=40)]
        question = _sheet("Q-0135", trigger=f"REVIEW-{task}-R1", gate="G7",
                          unit="U1", task=task,
                          registered_at="2026-12-11T08:02:00+00:00")
        release = self._release(
            content=f"解除 REVIEW-{task}-R1 的缺口；引用 Q-0135。")
        records = {"questions": [question],
                   "decisions": [_decision("DEC-905", "Q-0135"), release],
                   "units": {}, "events": [], "resolution_files": {}}
        res = self.check(entries, records)
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertIn("ordering", v3e[0]["reason"])
        self.assertEqual([w for w in res["warnings"]
                          if "released by" in w["reason"]], [])

    def test_fix671_missing_with_second_item_never_releases(self):
        from checks import review_fuse
        rounds = review_fuse._build_rounds(
            [_entry("FIX-930", 4, "BLOCKED", gate="G7", ledger_min=40)],
            lambda: [])
        records = review_fuse._Records(
            fixture=self._release_records(release=self._release()))
        b_round = rounds[4]
        self.assertIsNone(review_fuse._decision_release(
            records, "FIX-930", b_round.blocked_receipt(), b_round,
            ["unit resolution", "ordering"], set(),
            segment_limit_reached=True))
        # 同一决定在单一项缺项下可以解除（证明上面的 None 来自缺项形状）。
        self.assertIsNotNone(review_fuse._decision_release(
            records, "FIX-930", b_round.blocked_receipt(), b_round,
            ["unit resolution"], set(), segment_limit_reached=True))

    def test_fix671_pre_limit_flag_alone_blocks_the_release(self):
        from checks import review_fuse
        rounds = review_fuse._build_rounds(
            [_entry("FIX-930", 4, "BLOCKED", gate="G7", ledger_min=40)],
            lambda: [])
        records = review_fuse._Records(
            fixture=self._release_records(release=self._release()))
        b_round = rounds[4]
        self.assertIsNone(review_fuse._decision_release(
            records, "FIX-930", b_round.blocked_receipt(), b_round,
            ["unit resolution"], set(), segment_limit_reached=False))

    def test_fix671_multiple_release_decisions_take_the_lowest_id(self):
        # 多份满足条件的决定按 id 排序取最早一条。
        first = self._release(did="DEC-912")
        second = self._release(did="DEC-911")
        records = self._release_records(
            decisions=[_decision("DEC-900", "Q-0130"), first, second])
        res = self.check(self._post_limit_entries(unit="U1"), records)
        self.assertEqual(self._fuse_violations(res), [], res["violations"])
        released = [w for w in res["warnings"] if "released by" in w["reason"]]
        self.assertEqual(len(released), 1, res["warnings"])
        self.assertIn("released by DEC-911", released[0]["reason"])
        self.assertNotIn("released by DEC-912", released[0]["reason"])

    def test_fix671_release_decision_without_a_date_does_not_release(self):
        release = self._release()
        release.pop("date")
        res = self.check(self._post_limit_entries(unit="U1"),
                         self._release_records(release=release))
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertEqual([w for w in res["warnings"]
                          if "released by DEC-910" in w["reason"]], [])

    def test_fix671_release_uses_the_round_max_date_fail_closed(self):
        # R1 P3-4 取舍：日期基准保持整轮最大日期（同轮更晚回执抬高门槛），
        # fail-closed；不改成 BLOCKED 回执自身日期。
        from checks import review_fuse
        entries = [
            _entry("FIX-930", 4, "BLOCKED", gate="G7", ledger_min=40),
            _entry("FIX-930", 4, "ABORTED", ledger_min=50,
                   date="2026-12-12"),
        ]
        rounds = review_fuse._build_rounds(entries, lambda: [])
        b_round = rounds[4]
        self.assertEqual(b_round.date, date(2026, 12, 12))
        same_day = review_fuse._Records(
            fixture=self._release_records(release=self._release(day="2026-12-11")))
        self.assertIsNone(review_fuse._decision_release(
            same_day, "FIX-930", b_round.blocked_receipt(), b_round,
            ["unit resolution"], set(), segment_limit_reached=True))
        max_day = review_fuse._Records(
            fixture=self._release_records(release=self._release(day="2026-12-12")))
        self.assertIsNotNone(review_fuse._decision_release(
            max_day, "FIX-930", b_round.blocked_receipt(), b_round,
            ["unit resolution"], set(), segment_limit_reached=True))

    def test_fix671_release_covers_the_hash_mismatch_shape(self):
        # 第二允许项：恢复事件的摘要与文件不符 -> missing 为
        # resolution file hash or citations，同样可被用户决定解除。
        task = "FIX-935"
        entries = self._post_limit_entries(task=task, unit="U1")
        release = self._release(
            did="DEC-916",
            content=f"解除 REVIEW-{task}-R4；引用 Q-0136。")
        records = {
            "questions": [_sheet("Q-0136", trigger=f"REVIEW-{task}-R4",
                                 gate="G7", unit="U1", task=task)],
            "decisions": [_decision("DEC-906", "Q-0136"), release],
            "units": {},
            "events": [{
                "unit_id": "U1", "event_type": "phase_enter",
                "to_phase": "plan", "evidence_ref": "materials/resolution.md",
                "timestamp": "2026-12-11T09:00:00Z",
                "payload": {"evidence": "materials/resolution.md",
                            "sha256": "0" * 64, "actor": "coordinator"}}],
            "resolution_files": {
                "materials/resolution.md":
                    "resolution citing Q-0136 and DEC-906"},
        }
        res = self.check(entries, records)
        self.assertEqual(self._fuse_violations(res), [], res["violations"])
        released = [w for w in res["warnings"]
                    if "released by DEC-916" in w["reason"]]
        self.assertEqual(len(released), 1, res["warnings"])
        self.assertIn("missing: resolution file hash or citations",
                      released[0]["reason"])

    def test_fix671_chain_release_wins_single_warn(self):
        task = "FIX-932"
        entries = [_entry(task, n, "NEEDS_CHANGE", gate="G7")
                   for n in range(5)]
        entries += [_entry(task, 5, "BLOCKED", gate="G7", unit="U1",
                           ledger_min=50),
                    _entry(task, 6, "APPROVED", gate="G7", ledger_min=60)]
        body = "resolution citing Q-0132 and DEC-902"
        sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
        release = self._release(
            did="DEC-912",
            content=f"解除 REVIEW-{task}-R5；引用 Q-0132。")
        records = {
            "questions": [_sheet("Q-0132", trigger=f"REVIEW-{task}-R5",
                                 gate="G7", unit="U1", task=task)],
            "decisions": [_decision("DEC-902", "Q-0132"), release],
            "units": {},
            "events": [{
                "unit_id": "U1", "event_type": "phase_enter",
                "to_phase": "plan", "evidence_ref": "materials/resolution.md",
                "timestamp": "2026-12-11T08:55:00Z",
                "payload": {"evidence": "materials/resolution.md",
                            "sha256": sha, "actor": "coordinator"}}],
            "resolution_files": {"materials/resolution.md": body},
        }
        res = self.check(entries, records)
        self.assertEqual(self._fuse_violations(res), [], res["violations"])
        late = [w for w in res["warnings"]
                if "escalated" in w["reason"] and "late" in w["reason"]]
        self.assertEqual(len(late), 1, res["warnings"])
        self.assertEqual([w for w in res["warnings"]
                          if "released by DEC-912" in w["reason"]], [])

    def test_fix671_second_shape_silent_absorption_pinned(self):
        # FIX-671 第二形状（钉现状，修前修后同绿）：R4 是到限后无接受记录的
        # 通过；R5 的已接受降级通过按 C5 关闭整条线，R4 不再单独报第 2 行；
        # R6 的链成立按第 3 行解除。只有 C5 WARN 与链解除 WARN。
        task = "FIX-933"
        entries = [_entry(task, n, "NEEDS_CHANGE", gate="G7")
                   for n in range(4)]
        entries += [_entry(task, 4, "APPROVED", gate="G7", ledger_min=10),
                    _entry(task, 5, "APPROVED", gate="G7", ledger_min=20),
                    _entry(task, 6, "BLOCKED", gate="G7", ledger_min=30),
                    _entry(task, 7, "APPROVED", gate="G7", ledger_min=40)]
        records = _accept_records(task, 5, sheet="Q-0133",
                                  decision="DEC-903")
        records["questions"].append(_sheet(
            "Q-0134", trigger=f"REVIEW-{task}-R6", gate="G7", unit=None,
            task=task))
        records["decisions"].append(_decision("DEC-904", "Q-0134"))
        res = self.check(entries, records)
        self.assertEqual(self._fuse_violations(res), [], res["violations"])
        self.assertEqual([w["rule"] for w in self._fuse_warnings(res)],
                         ["V3", "V3E"], res["warnings"])
        c5 = [w for w in res["warnings"] if "accepted as degraded" in w["reason"]]
        self.assertEqual(len(c5), 1, res["warnings"])
        released = [w for w in res["warnings"]
                    if "followed the accepted-degraded" in w["reason"]]
        self.assertEqual(len(released), 1, res["warnings"])
        self.assertIn("R6", released[0]["reason"])
        # 前一份超限通过（R4）没有第 2 行 V3E。
        self.assertEqual([v for v in res["violations"]
                          if "R4" in v.get("reason", "")], [])

    # ── FIX-678: recovery candidates narrow by the naming sheet unit ────

    @staticmethod
    def _recovery_event(unit, ts="2026-12-11T09:00:00Z"):
        body = "resolution citing Q-0140 and DEC-900"
        sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
        return {"unit_id": unit, "event_type": "phase_enter",
                "to_phase": "plan", "evidence_ref": "materials/resolution.md",
                "timestamp": ts,
                "payload": {"evidence": "materials/resolution.md",
                            "sha256": sha, "actor": "coordinator"}}, body

    @staticmethod
    def _blocked_event(unit, receipt_id, ts="2026-12-11T08:45:00Z"):
        return {"unit_id": unit, "event_type": "unit_blocked",
                "evidence_ref": receipt_id, "timestamp": ts}

    def test_fix678_other_unit_recovery_event_is_not_used(self):
        # 修前：单元未知（回执无 unit）→ 4b 不按单元过滤，unit-b 的恢复事件
        # 被当作恢复；修后：unit 从指名提问单 refs.unit 解析为 unit-a，只认
        # unit-a 的事件 → 缺 unit resolution。
        task = "FIX-940"
        entries = self._post_limit_entries(task=task, gate="G6")
        event, body = self._recovery_event("unit-b")
        records = {
            "questions": [_sheet("Q-0140", trigger=f"REVIEW-{task}-R4",
                                 gate="G6", unit="unit-a", task=task)],
            "decisions": [_decision("DEC-900", "Q-0140")],
            "units": {},
            "events": [self._blocked_event("unit-a",
                                           f"REVIEW-{task}-R4"), event],
            "resolution_files": {"materials/resolution.md": body},
        }
        res = self.check(entries, records)
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertIn("unit resolution", v3e[0]["reason"])
        self.assertEqual(res["stats"]["valid_chains"], 0, res["stats"])

    def test_fix678_sheet_unit_narrows_to_the_same_unit(self):
        task = "FIX-940"
        entries = self._post_limit_entries(task=task, gate="G6")
        event, body = self._recovery_event("unit-a")
        records = {
            "questions": [_sheet("Q-0140", trigger=f"REVIEW-{task}-R4",
                                 gate="G6", unit="unit-a", task=task)],
            "decisions": [_decision("DEC-900", "Q-0140")],
            "units": {},
            "events": [self._blocked_event("unit-a",
                                           f"REVIEW-{task}-R4"), event],
            "resolution_files": {"materials/resolution.md": body},
        }
        res = self.check(entries, records)
        self.assertEqual(self._fuse_violations(res), [], res["violations"])
        self.assertEqual(res["stats"]["valid_chains"], 1, res["stats"])

    def test_fix678_blocked_event_is_not_filtered_by_the_sheet_unit(self):
        # 4a(ii) 的触发事件不按 sheet unit 过滤：sheet 说 unit-a，但
        # unit_blocked 命中在 unit-b 上，仍成立 premise；4b 只认 unit-a，
        # 于是缺 unit resolution。
        task = "FIX-945"
        entries = self._post_limit_entries(task=task, gate="G6")
        event, body = self._recovery_event("unit-b")
        records = {
            "questions": [_sheet("Q-0146", trigger=f"REVIEW-{task}-R4",
                                 gate="G6", unit="unit-a", task=task)],
            "decisions": [_decision("DEC-906", "Q-0146")],
            "units": {},
            "events": [self._blocked_event("unit-b",
                                           f"REVIEW-{task}-R4"), event],
            "resolution_files": {"materials/resolution.md": body},
        }
        res = self.check(entries, records)
        v3e = [v for v in res["violations"] if v["rule"] == "V3E"]
        self.assertEqual(len(v3e), 1, res["violations"])
        self.assertIn("unit resolution", v3e[0]["reason"])

    def test_fix678_withdrawn_sheet_does_not_narrow_the_unit(self):
        # withdrawn 提问单不参与 unit 收窄（与 _related_sheets 对齐）：
        # 唯一指名 B 的 sheet 已撤回 -> unit 未知 -> 跳过恢复子项 + advisory，
        # 不按该 sheet 的 unit-a 去收窄 4b。
        task = "FIX-946"
        entries = self._post_limit_entries(task=task, gate="G6")
        event, body = self._recovery_event("unit-b")
        records = {
            "questions": [_sheet("Q-0147", state="withdrawn",
                                 trigger=f"REVIEW-{task}-R4", gate="G6",
                                 unit="unit-a", task=task)],
            "decisions": [_decision("DEC-907", "Q-0147")],
            "units": {},
            "events": [self._blocked_event("unit-b",
                                           f"REVIEW-{task}-R4"), event],
            "resolution_files": {"materials/resolution.md": body},
        }
        res = self.check(entries, records)
        self.assertEqual(self._fuse_violations(res), [], res["violations"])
        adv = [d for d in res["disclosures"]
               if d.get("category") == "unit_history_unverified"]
        self.assertEqual(len(adv), 1, res["disclosures"])
        self.assertIn("no naming sheet with refs.unit", adv[0]["note"])
        self.assertEqual(res["stats"]["valid_chains"], 1, res["stats"])

    def test_fix678_missing_refs_unit_advisory_before_the_limit(self):
        # 提问单无 refs.unit：不扫描候选、不写 missing、不置 records_needed；
        # 到限前给 ADVISORY，链按跳过恢复子项处理（valid_chains 照计）。
        task = "FIX-941"
        entries = [_entry(task, 0, "NEEDS_CHANGE", gate="G6"),
                   _entry(task, 1, "BLOCKED", gate="G6", ledger_min=10),
                   _entry(task, 2, "APPROVED", gate="G6", ledger_min=40)]
        records = {
            "questions": [_sheet("Q-0141", trigger=f"REVIEW-{task}-R1",
                                 gate="G6", unit=None, task=task)],
            "decisions": [_decision("DEC-901", "Q-0141")],
            "units": {},
            "events": [self._blocked_event("unit-a",
                                           f"REVIEW-{task}-R1")],
            "resolution_files": {},
        }
        res = self.check(entries, records)
        self.assertEqual(self._fuse_violations(res), [], res["violations"])
        self.assertEqual([w for w in res["warnings"]
                          if w["rule"] in ("V3", "V3E")], [], res["warnings"])
        adv = [d for d in res["disclosures"]
               if d.get("category") == "unit_history_unverified"]
        self.assertEqual(len(adv), 1, res["disclosures"])
        self.assertEqual(adv[0]["level"], "ADVISORY")
        self.assertIn("no naming sheet with refs.unit", adv[0]["note"])
        self.assertIn("cannot narrow recovery by unit", adv[0]["note"])
        self.assertEqual(res["stats"]["valid_chains"], 1, res["stats"])

    def test_fix678_missing_refs_unit_warns_after_the_limit(self):
        task = "FIX-942"
        entries = self._post_limit_entries(task=task, gate="G6")
        records = {
            "questions": [_sheet("Q-0142", trigger=f"REVIEW-{task}-R4",
                                 gate="G6", unit=None, task=task)],
            "decisions": [_decision("DEC-902", "Q-0142")],
            "units": {},
            "events": [self._blocked_event("unit-a",
                                           f"REVIEW-{task}-R4")],
            "resolution_files": {},
        }
        res = self.check(entries, records)
        self.assertEqual(self._fuse_violations(res), [], res["violations"])
        adv = [d for d in res["disclosures"]
               if d.get("category") == "unit_history_unverified"]
        self.assertEqual(len(adv), 1, res["disclosures"])
        self.assertEqual(adv[0]["level"], "WARN")
        self.assertIn("no naming sheet with refs.unit", adv[0]["note"])
        self.assertIn("cannot narrow recovery by unit", adv[0]["note"])
        self.assertEqual(res["stats"]["disclosure_warn"], 1, res["stats"])
        v3h = [w for w in res["warnings"] if w["rule"] == "V3H"]
        self.assertEqual(len(v3h), 1, res["warnings"])
        # FIX-678 R1 P2-1: the post-limit advisory is a JUDGED disclosure and
        # must not borrow the row-13 historical/not-judged head.
        self.assertIn("[WARN] review line cannot verify the unit history "
                      "(judged segment)", v3h[0]["reason"])
        self.assertNotIn("historical", v3h[0]["reason"])
        self.assertNotIn("not judged", v3h[0]["reason"])

    def test_fix678_missing_refs_unit_and_unreadable_events_warns_after_limit(self):
        # 4a 末句（事件日志不可读）与 FIX-678 的单元缺口叠加：仍不写 missing、
        # 不置 records_needed；到限后按 N03 选 WARN，note 保留 no refs.unit。
        task = "FIX-944"
        entries = self._post_limit_entries(task=task, gate="G6")
        records = {
            "questions": [_sheet("Q-0145", trigger=f"REVIEW-{task}-R4",
                                 gate="G6", unit=None, task=task)],
            "decisions": [_decision("DEC-905", "Q-0145")],
            "units": {}, "resolution_files": {},
            "unreadable": {"events": "loop-event-log.jsonl missing"},
        }
        res = self.check(entries, records)
        self.assertEqual(self._fuse_violations(res), [], res["violations"])
        self.assertEqual([v for v in res["violations"]
                          if v["rule"] == "V3U"], [], res["violations"])
        adv = [d for d in res["disclosures"]
               if d.get("category") == "unit_history_unverified"]
        self.assertEqual(len(adv), 1, res["disclosures"])
        self.assertEqual(adv[0]["level"], "WARN")
        self.assertIn("no naming sheet with refs.unit", adv[0]["note"])
        self.assertIn("cannot narrow recovery by unit", adv[0]["note"])
        self.assertEqual(res["stats"]["disclosure_warn"], 1, res["stats"])
        v3h = [w for w in res["warnings"] if w["rule"] == "V3H"]
        self.assertEqual(len(v3h), 1, res["warnings"])
        self.assertIn("[WARN] review line cannot verify the unit history "
                      "(judged segment)", v3h[0]["reason"])
        self.assertNotIn("historical", v3h[0]["reason"])
        self.assertNotIn("not judged", v3h[0]["reason"])

    def test_fix678_unit_history_warn_judged_segment_title(self):
        # FIX-678 R2 P2-1: the WARN is triggered by the segment limit, but
        # the head must follow the date/effective-derived judged fact. This
        # segment (2026-12-11) is judged -> judged head, no historical text.
        task = "FIX-948"
        entries = self._post_limit_entries(task=task, gate="G6")
        records = {
            "questions": [_sheet("Q-0149", trigger=f"REVIEW-{task}-R4",
                                 gate="G6", unit=None, task=task)],
            "decisions": [_decision("DEC-909", "Q-0149")],
            "units": {},
            "events": [self._blocked_event("unit-a",
                                           f"REVIEW-{task}-R4")],
            "resolution_files": {},
        }
        res = self.check(entries, records)
        self.assertEqual(self._fuse_violations(res), [], res["violations"])
        adv = [d for d in res["disclosures"]
               if d.get("category") == "unit_history_unverified"]
        self.assertEqual(len(adv), 1, res["disclosures"])
        self.assertEqual(adv[0]["level"], "WARN")
        self.assertIs(adv[0].get("judged"), True)
        v3h = [w for w in res["warnings"] if w["rule"] == "V3H"]
        self.assertEqual(len(v3h), 1, res["warnings"])
        self.assertIn("[WARN] review line cannot verify the unit history "
                      "(judged segment)", v3h[0]["reason"])
        self.assertNotIn("historical", v3h[0]["reason"])
        self.assertNotIn("not judged", v3h[0]["reason"])

    def test_fix678_unit_history_warn_pre_effective_segment_title(self):
        # FIX-678 R2 P2-1: post-limit but PRE-effective (2026-12-11 <
        # 2026-12-20) is NOT a judged segment (judged_segments stays 0) and
        # must keep the row-13 historical/not-judged head — never
        # "(judged segment)".
        task = "FIX-947"
        entries = self._post_limit_entries(task=task, gate="G6")
        records = {
            "questions": [_sheet("Q-0148", trigger=f"REVIEW-{task}-R4",
                                 gate="G6", unit=None, task=task)],
            "decisions": [_decision("DEC-908", "Q-0148")],
            "units": {},
            "events": [self._blocked_event("unit-a",
                                           f"REVIEW-{task}-R4")],
            "resolution_files": {},
        }
        with _patch_effective(date(2026, 12, 20)):
            res = self.check(entries, records)
        self.assertEqual(self._fuse_violations(res), [], res["violations"])
        self.assertEqual(res["stats"]["judged_segments"], 0, res["stats"])
        adv = [d for d in res["disclosures"]
               if d.get("category") == "unit_history_unverified"]
        self.assertEqual(len(adv), 1, res["disclosures"])
        self.assertEqual(adv[0]["level"], "WARN")
        self.assertIs(adv[0].get("judged"), False)
        v3h = [w for w in res["warnings"] if w["rule"] == "V3H"]
        self.assertEqual(len(v3h), 1, res["warnings"])
        self.assertIn("[WARN] historical segment before the "
                      "escalation-record effective date (not judged)",
                      v3h[0]["reason"])
        self.assertNotIn("judged segment", v3h[0]["reason"])

    def test_fix678_conflicting_sheet_units_do_not_guess(self):
        task = "FIX-943"
        entries = [_entry(task, 0, "NEEDS_CHANGE", gate="G6"),
                   _entry(task, 1, "BLOCKED", gate="G6", ledger_min=10),
                   _entry(task, 2, "APPROVED", gate="G6", ledger_min=40)]
        first = _sheet("Q-0143", trigger=f"REVIEW-{task}-R1", gate="G6",
                       unit="unit-a", task=task)
        second = _sheet("Q-0144", trigger=f"REVIEW-{task}-R1", gate="G6",
                        unit="unit-b", task=task)
        records = {
            "questions": [first, second],
            "decisions": [_decision("DEC-903", "Q-0143"),
                          _decision("DEC-904", "Q-0144")],
            "units": {},
            "events": [self._blocked_event("unit-a",
                                           f"REVIEW-{task}-R1")],
            "resolution_files": {},
        }
        res = self.check(entries, records)
        self.assertEqual(self._fuse_violations(res), [], res["violations"])
        adv = [d for d in res["disclosures"]
               if d.get("category") == "unit_history_unverified"]
        self.assertEqual(len(adv), 1, res["disclosures"])
        self.assertIn("multiple naming sheets with different units",
                      adv[0]["note"])
        self.assertIn("cannot narrow recovery by unit", adv[0]["note"])


if __name__ == "__main__":
    unittest.main()
