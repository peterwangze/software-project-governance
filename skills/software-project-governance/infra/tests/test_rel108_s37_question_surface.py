"""S37 public read faces over real S36 question and decision records."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path


INFRA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(INFRA))

from bootstrap_aggregate import MAX_JSON_BYTES, _enforce_projection_budget, _payload_bytes
from question_shapes import build_sheet


def why_user(count):
    # FIX-708 R3: fixed shapes no longer carry preset reasons.
    return {
        str(index): {
            "criterion": "what",
            "consequence": "这一问会影响您最终看到的交付结果。",
        }
        for index in range(1, count + 1)
    }


class QuestionSurfaceTests(unittest.TestCase):
    def setUp(self):
        project = tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.root = Path(project.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        (self.gov / "plan-tracker.md").write_text("# Plan Tracker\n", encoding="utf-8")
        templates = INFRA.parent / "core" / "templates"
        for name in ("decision-log.md", "evidence-log.md", "risk-log.md"):
            (self.gov / name).write_bytes((templates / name).read_bytes())
        self.ledger = self.gov / "pending-questions.json"

    def _tree(self):
        return {path.relative_to(self.root): path.read_bytes() if path.is_file() else None
                for path in self.gov.rglob("*")}

    def _run(self, *args, raw=None, read=True, expected=0):
        before = self._tree()
        argv = [sys.executable, "-I", "-B", "-X", "utf8", str(INFRA / "verify_workflow.py"),
                "--project-root", str(self.root), *args]
        result = subprocess.run(argv, cwd=self.root, input=raw, capture_output=True)
        self.assertEqual(result.returncode, expected, (argv, result.stdout, result.stderr))
        if read:
            self.assertEqual(before, self._tree())
        return result.stdout.decode("utf-8").replace("\r\n", "\n")

    def _new(self, ref, *, shape="F-01", blocking=False, ad_hoc=False):
        draft = build_sheet(
            shape,
            refs={"case": ref},
            why_user=why_user(len(build_sheet(shape)["questions"])),
        )
        if ad_hoc:
            draft.update(shape=None, source="ad_hoc")
        flags = ["--blocking"] if blocking else []
        payload = json.dumps(draft, ensure_ascii=False).encode()
        return json.loads(self._run("question-batch", "new", *flags, read=False, raw=payload))["item"]["id"]

    def _record(self, outcome, qid, *args):
        return json.loads(self._run("question-batch", "record", outcome, "--id", qid, *args, read=False))

    def _ask(self, qid):
        self._run("question-batch", "ask", "--id", qid, read=False)

    def _provisional(self, qid, *args, basis="本地任务已确认在现有授权范围内", rollback="下一轮验证失败时可恢复到原先的操作状态"):
        return self._record(
            "provisional", qid, "--assumption", "用户可能会保留现有收件时间和任务顺序",
            "--basis", basis, "--reversibility", "当前只调整可反悔的本地排程选项",
            "--validation", "下次沟通时逐条请用户核对排程偏好",
            "--rollback", rollback, *args,
        )

    def _decision(self, content, *, decider="协调者", day=None):
        from checks.question_checks import EFFECTIVE_DATE

        result = self._run("decision-append", "--decider", decider, "--content", content,
                           "--date", str(day or EFFECTIVE_DATE), read=False)
        return json.loads(result)["row_id"]

    def _alter(self, qid, edit):
        data = json.loads(self.ledger.read_bytes())
        edit(next(item for item in data["items"] if item["id"] == qid))
        self.ledger.write_bytes(json.dumps(data, ensure_ascii=False).encode())

    def _bootstrap(self, *args):
        raw = self._run("governance-bootstrap", "--format", "json", *args)
        payload = json.loads(raw)
        # FEAT-146 D3 (design §4.6/§10.1): report schema bumps /3 → /4
        # (additive faces only; old fields unchanged).
        self.assertEqual(payload["schema"], "governance-bootstrap/4")
        self.assertLessEqual(len(raw.rstrip("\n").encode()), MAX_JSON_BYTES)
        self.assertLessEqual(_payload_bytes(payload["pending_questions"]), 480)
        return payload

    def _full(self, *args):
        output = self._run("check-governance", "--scope", "full", *args)
        match = re.search(r"┌─ Check 43: question_channel[^\n]*\n(.*?)└─+[┘]\n", output, re.S)
        self.assertIsNotNone(match, "Check 43 missing from full output")
        return match[1], output[:match.start()] + output[match.end():]

    def test_bootstrap_distinguishes_absent_empty_corrupt_and_unavailable(self):
        self.assertEqual(self._bootstrap()["pending_questions"], {
            "state": "absent", "total": 0, "by_state": dict.fromkeys(
                ("registered", "asked", "provisional", "parked"), 0),
            "blocking": 0, "oldest_first_seen": None, "blocking_ids": [],
        })
        self.ledger.write_text('{"schema":"pending-questions/1","items":[]}', encoding="utf-8")
        self.assertEqual(self._bootstrap()["pending_questions"]["state"], "ok")
        self.ledger.write_bytes(b"\xff")
        self.assertEqual(self._bootstrap()["pending_questions"]["state"], "parse_error")
        deferred = self._bootstrap("--budget-ms", "0")
        self.assertEqual(deferred["pending_questions"]["state"], "unavailable")
        self.assertIn({"section": "pending_questions", "reason": "budget_exhausted"}, deferred["deferred"])
        check, _ = self._full()
        self.assertIn("[FAIL] 待裁决清单损坏", check)
        self.ledger.unlink()
        self.ledger.mkdir()
        self.assertEqual(self._bootstrap()["pending_questions"]["state"], "unavailable")
        self.assertIn("[FAIL] 待裁决清单不可用", self._full()[0])
        self.assertNotIn("pending_questions", self._run("governance-bootstrap", "--format", "text"))

    def test_bootstrap_projects_real_states_and_only_the_oldest_three_blockers(self):
        registered = self._new("registered", blocking=True)
        asked = self._new("asked", blocking=True)
        parked = self._new("parked", blocking=True)
        provisional = self._new("provisional", blocking=True)
        answered = self._new("answered", blocking=True)
        self._ask(asked)
        self._record("parked", parked)
        self._provisional(provisional)
        self._ask(answered)
        (self.root / "reply.txt").write_text("保持现状", encoding="utf-8")
        (self.root / "answers.json").write_text('{"1":"按现状收下"}', encoding="utf-8")
        self._record("answered", answered, "--raw-reply-file", "reply.txt", "--answers", "answers.json")

        # These offsets distinguish instant ordering from sorting timestamp strings.
        for qid, when in ((registered, "2026-11-30T20:00:00+00:00"),
                          (asked, "2026-12-01T00:00:00+09:00"),
                          (parked, "2026-11-30T18:00:00+00:00"),
                          (provisional, "2026-11-30T19:00:00+00:00"),
                          (answered, "2026-10-01T01:00:00+00:00")):
            self._alter(qid, lambda item: item.update(registered_at=when))
        report = self._bootstrap()["pending_questions"]
        self.assertEqual((report["state"], report["total"], report["blocking"]), ("ok", 4, 4))
        self.assertEqual(report["by_state"], dict.fromkeys(("registered", "asked", "parked", "provisional"), 1))
        self.assertEqual(report["blocking_ids"], [asked, parked, provisional])
        self.assertEqual(report["oldest_first_seen"], "2026-12-01T00:00:00+09:00")
        self.assertNotIn("验收排程", json.dumps(report, ensure_ascii=False))

    def test_projection_pressure_preserves_report_order_and_reduces_pending_shape(self):
        payload = {
            "resolve": {"diagnostic": "d" * 900},
            "project": {"overview": "o" * 6500},
            "candidates": {"items": ["a" * 7350, "b" * 1200]},
            "pending_questions": {
                "state": "ok", "total": 4, "blocking": 4, "by_state": {"registered": 4},
                "oldest_first_seen": "2026-12-01T00:00:00+00:00",
                "blocking_ids": ["Q-0001", "Q-0002", "Q-0003"],
            },
        }
        out = _enforce_projection_budget(payload, limit=8000)
        self.assertEqual(out["pending_questions"], {"state": "ok", "total": 4, "blocking": 4})
        markers = ["resolve.diagnostic", "project.overview", "candidates", "pending_questions", "emergency"]
        self.assertEqual(len(out["notes"]), len(markers))
        for note, marker in zip(out["notes"], markers):
            self.assertIn(marker, note)
        self.assertLessEqual(_payload_bytes(out), 8000)

    def test_question_integrity_and_checked_bytes(self):
        # FIX-708 R3 (DEC-640/P11): the review receipt and its "missing review"
        # failure are gone; the register bytes and fingerprint remain checked.
        qid = self._new("ad-hoc", ad_hoc=True)
        self._ask(qid)
        self.assertNotIn("[FAIL]", self._full()[0])
        saved = self.ledger.read_bytes()

        def inconsistent_sheet(item):
            from question_batch import _fingerprint

            item["questions"][0]["declarations"]["reversible"] = False
            item["question_sha256"] = _fingerprint(item["questions"])

        cases = (
            (lambda item: item.update(question_sha256="0" * 64), "清单损坏"),
            (inconsistent_sheet, "清单损坏"),
        )
        for edit, finding in cases:
            with self.subTest(finding=finding):
                self._alter(qid, edit)
                result, _ = self._full()
                self.assertIn("[FAIL]", result)
                self.assertIn(qid, result)
                self.assertIn(finding, result)
                self.ledger.write_bytes(saved)

    def test_overdue_warns_consistently_with_native_ghost_and_keeps_forecasts_clean(self):
        registered = self._new("must ask", blocking=True)
        # FIX-690 K4R / K-07 (DEC-592 (1); DEC-638; DEC-640; P11): the
        # review-limit shape F-02 is deleted; F-04 is the current fixed WAIT
        # shape, which is all this overdue-warning case needs.
        waiting = self._new("wait", shape="F-04")
        any_answer = self._new("ghost")
        risk = self._new("already acted")
        rollback_risk = self._new("already rolled back")
        decision_risk = self._new("recorded release")
        future = self._new("only plans")
        for qid in (waiting, any_answer):
            self._ask(qid)
            self._alter(qid, lambda item: item.update(last_asked_at="2026-10-01T00:00:00+00:00"))
        self._alter(registered, lambda item: item.update(registered_at="2026-10-01T00:00:00+00:00"))
        self._provisional(risk, basis="先前操作已经发布，现需核对实际书面授权")
        self._provisional(rollback_risk, rollback="上一次已回滚到旧版，现须核对执行人")
        decision = self._decision(f"暂行沿用备用排程。这一次已覆盖旧表，事项 {decision_risk}")
        self._provisional(decision_risk, "--decision", decision)
        self._provisional(future, basis="这次尚未发布，确认后才考虑发布与回滚")
        listing = json.loads(self._run("question-batch", "list", "--json"))
        self.assertEqual({item["id"] for item in listing["items"] if item["ghost"]}, {waiting, any_answer})
        result, _ = self._full()
        self.assertNotIn("[FAIL]", result)
        self.assertIn(f"{registered} 阻断在途", result)
        self.assertIn(f"{waiting} 须等答复", result)
        self.assertIn(f"{any_answer} 已问超过", result)
        for qid in (risk, rollback_risk, decision_risk):
            self.assertIn(f"{qid} 暂行记录记有已完成", result)
        self.assertNotIn(future, result)

    def test_provisional_decisions_and_assumptions_on_both_sides_of_the_effective_date(self):
        from checks.question_checks import EFFECTIVE_DATE

        linked = self._new("linked")
        registered = self._new("still registered")
        regular = self._new("legitimate provisional")
        evidence = self._new("evidence-linked provisional")
        historical = self._new("linked before the effective date")
        dec = self._decision(f"暂行保留现有排程，事项 {linked}")
        old_dec = self._decision("暂行保留旧验收", day=EFFECTIVE_DATE - timedelta(days=1))
        self._provisional(linked, "--decision", dec)
        self._provisional(regular)
        self._provisional(evidence, "--evidence", "EVD-9841")
        self._provisional(historical, "--decision", old_dec)
        result, baseline = self._full()
        self.assertIn("[PASS]", result)
        snapshot = self.ledger.read_bytes()
        test_cases = (
            (lambda item: item["assumption"].update(validation="12345678"), "validation"),
            (lambda item: item["assumption"].pop("rollback"), "rollback"),
            (lambda item: item["link"].update(id="DEC-99999"), "DEC-99999"),
        )
        for edit, expected in test_cases:
            with self.subTest(expected=expected):
                self._alter(linked, edit)
                result, other = self._full()
                self.assertIn(f"[FAIL] {linked}", result)
                self.assertIn(expected, result)
                # The original checks retain the same output when only S37's
                # question bytes change. Its single FAIL adds one to the total.
                self.assertEqual(other.split("Result:")[0], baseline.split("Result:")[0])
                number = lambda text: int(re.search(r"Result:.*? ([0-9]+) issue", text)[1])
                self.assertEqual(number(other), number(baseline) + 1)
                self.ledger.write_bytes(snapshot)
        no_keyword = self._decision("照常核对现有排程")
        from_user = self._decision(f"暂行保留，事项 {regular}", decider="用户")
        old_from_user = self._decision("暂行沿用旧排程", decider="用户",
                                       day=EFFECTIVE_DATE - timedelta(days=1))
        for pointer in (no_keyword, from_user, old_from_user):
            self._alter(regular, lambda item: item.update(link={"type": "decision", "id": pointer}))
            self.assertIn(f"{regular} 关联的是决定行而不合规：{pointer}", self._full()[0])
            self.ledger.write_bytes(snapshot)
        for tail in ("", "事项 Q-12", "事项 Q-9876", f"事项 {registered}"):
            dec_id = self._decision(f"暂行保留另一个排程 {tail}".rstrip())
            result, _ = self._full()
            self.assertIn(f"[FAIL] {dec_id} 关联记录不指向暂行事项", result)
            self.assertNotIn(old_dec, result)
        summary = self._run("check-governance", "--scope", "full", "--summary-only", "--level", "strict")
        self.assertIn("[FAIL] 43: question_channel:", summary)

    def test_effective_decisions_must_point_back_to_the_linking_question(self):
        good_first = self._new("first matching item")
        good_second = self._new("second matching item")
        good_first_dec = self._decision(f"暂行保留第一项排程，事项 {good_first}")
        good_second_dec = self._decision(f"暂行保留第二项排程，事项 {good_second}")
        self._provisional(good_first, "--decision", good_first_dec)
        self._provisional(good_second, "--decision", good_second_dec)
        self.assertIn("[PASS]", self._full()[0])

        first = self._new("first crossed item")
        second = self._new("second crossed item")
        first_dec = self._decision(f"暂行保留第一项排程，事项 {first}")
        second_dec = self._decision(f"暂行保留第二项排程，事项 {second}")
        self._provisional(first, "--decision", second_dec)
        self._provisional(second, "--decision", first_dec)

        result, _ = self._full()
        failures = [line for line in result.splitlines() if "[FAIL]" in line]
        self.assertEqual(len(failures), 2, result)
        self.assertTrue(any(all(value in line for value in (first, second_dec, second)) for line in failures))
        self.assertTrue(any(all(value in line for value in (second, first_dec, first)) for line in failures))

    def test_completed_risk_actions_allow_an_aspect_particle_without_flagging_plans(self):
        variants = (
            ("该项目已经完成发布，新版本现已对外提供下载。", True),
            ("该项目已经完成了发布，新版本现已对外提供下载。", True),
            ("本次已经执行了回滚，需要核对具体授权和执行记录。", True),
            ("当前仍未发布，待用户决定以后才安排发布与验收。", False),
            ("团队计划完成发布，目前仍未开始执行既定发布流程。", False),
            ("交付团队没有完成发布，也没有开启对外下载。", False),
            ("需要防止未获授权的发布，当前仅在核对决策范围。", False),
        )
        expected = set()
        for index, (basis, warns) in enumerate(variants):
            qid = self._new(f"completed action wording {index}")
            self._provisional(qid, basis=basis)
            if warns:
                expected.add(qid)

        result, _ = self._full()
        self.assertNotIn("[FAIL]", result)
        warnings = set(re.findall(r"\[WARN\] (Q-[0-9]{4}) 暂行记录记有已完成", result))
        self.assertEqual(warnings, expected)

    def test_completed_risk_actions_require_a_factual_clause(self):
        variants = (
            ("该项目已经完成了发布，新版本现已对外提供下载。", True),
            ("如果已经完成了发布，则按批准方案恢复旧版本。目前尚未发布。", False),
            ("尚未发布；不能将当前演练误记为已经完成了发布。", False),
            ("当前尚未发布，须等用户批准后才安排恢复版本。", False),
            ("若已经执行了回滚，则仅核对当时授权。目前仍在演练。", False),
            ("如果恢复方案获准，那么已经执行了回滚的标记才会入卷。", False),
            ("须防止把演练记录成：『已经完成了发布』。", False),
            ("核验后确认并非已经完成了发布，外部下载仍未开启。", False),
            ("若干值班人员已经完成了发布，外部下载可核验。", True),
            ("如果已经完成了发布，则先核对清单。但数据库已经执行了回滚，记录可查。", True),
            ("数据库已经执行了回滚，不能把这次演练记录成已经完成了发布。", True),
        )
        expected = set()
        for index, (rollback, warns) in enumerate(variants):
            qid = self._new(f"completed action context {index}")
            self._provisional(qid, rollback=rollback)
            if warns:
                expected.add(qid)

        result, _ = self._full()
        self.assertNotIn("[FAIL]", result)
        warnings = re.findall(r"\[WARN\] (Q-[0-9]{4}) 暂行记录记有已完成", result)
        self.assertCountEqual(warnings, expected)

    def test_assumption_as_a_noun_keeps_completed_action_warnings(self):
        variants = (
            ("按原计划执行的试点团队已经完成了发布，正式下载地址现已开放。", True),
            ("按原假设执行的试点团队已经完成了发布，正式下载地址现已开放。", True),
            ("这不是假设：项目已经完成了发布，新版本现已对外提供下载。", True),
            ("假设试点团队已经完成了发布，则按批准方案恢复。目前仍在准备。", False),
            ("假设：项目已经完成了发布，将据此选择恢复方案。当前仍在演练。", False),
            ("若按原假设执行的试点团队已经完成了发布，则请按原计划复核。", False),
            ("我们假设试点团队已经完成了发布，则按批准方案演练回退。目前尚未发布。", False),
            ("我们假设已经发布，届时就回退，目前尚未发布。", False),
            ("当值负责人假设运维组已经执行了回滚，那么只按旧版本演练核对流程。当前生产状态尚未改变。", False),
            ("按原假设执行的试点团队已经完成了发布，则应加记本次实际执行的复核记录。", True),
            ("值班组核对了假设后已经完成了发布，则应归档实际执行证据。", True),
            ("这不是假设：项目已经完成了发布，则应加记本次实际执行的复核记录。", True),
            ("我们假设试点团队已经完成了发布，则先演练回退。但数据库已经执行了回滚，记录可查。", True),
            ("我们假设试点团队已经完成了发布但事实上数据库已经执行了回滚，则先核对实际记录并继续演练。", True),
            ("值班组假设流程可以简化但试点团队已经完成了发布。现在外部下载已开启。", True),
        )
        expected = set()
        for index, (basis, warns) in enumerate(variants):
            qid = self._new(f"assumption noun and premise {index}")
            self._provisional(qid, basis=basis)
            if warns:
                expected.add(qid)

        result, _ = self._full()
        self.assertNotIn("[FAIL]", result)
        warning_ids = re.findall(r"\[WARN\] (Q-[0-9]{4}) 暂行记录记有已完成", result)
        self.assertCountEqual(warning_ids, expected)

    def test_quick_does_not_execute_question_check_or_fall_back(self):
        self.ledger.write_text("{invalid", encoding="utf-8")
        output = self._run("check-governance", "--scope", "quick")
        self.assertNotIn("[FALLBACK]", output)
        self.assertNotIn("待裁决清单损坏", output)
        self.assertRegex(output, r"43\b.*HOST_QUESTION_FULL_ONLY|HOST_QUESTION_FULL_ONLY.*\b43")
        self.assertIn("[FAIL] 待裁决清单损坏", self._full()[0])


if __name__ == "__main__":
    unittest.main()
