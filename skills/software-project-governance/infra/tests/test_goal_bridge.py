"""FEAT-097 guard tests — infra/goal_bridge.py (goal 与预算桥接).

RPG session 实测 (报告 §3.1/§3.8): goal 60 轮 6h 撞线 blocked 后静默续跑
21 轮、38h 仅 2 次 ask — the intent-break this bridge closes:

  * RUNNING→DRAINING→CHECKPOINTED→BLOCKED state mapping (data table,
    grep-able) — the bridge MAPS harness goal signals onto governance
    states, it never replaces the harness goal (non_goal);
  * path-scoped budget lines (FIX-688): token/wall-clock lines are
    disclosure only; accepted results continue, no-result lines and
    stagnation require a path-switch, three empty paths park the goal;
  * checkpoint artifact schema: 账本 (authority-ledger summary) + 义务
    (open obligations) + 修订 (revision) + 规则版本 (rules_version —
    mixed-version resume can never be SILENT) + 预算消耗 (per-dimension
    usage) — cross-session recovery is idempotent;
  * blocked 后禁未授权续跑: every unauthorized execution attempt is
    REFUSED and machine-audited — fault injection proves the count of
    unauthorized NEW executions is exactly 0; resume-direction rulings
    from CHECKPOINTED are likewise refused without authorized_by
    (symmetric authorization, P2-1 — only abort, the safe direction,
    is exempt);
  * P1-1 (review R0): all three mutating entrypoints run their
    load→mutate→save under the artifact's ``governance_store.
    _TargetLock`` — cross-process contention refuses retryable
    (lock_contention) and a racing refuse can never erase a recorded
    user ruling (serialization regression pair);
  * explicit checkpoints stay RUNNING and carry no ask contract (FIX-688:
    budget/stagnation are not user rulings);
  * rollback switch ``GOVERNANCE_GOAL_BRIDGE=off`` restores legacy
    harness-goal behavior (passthrough gate).

All fixtures run in temp directories — the real .governance is never
touched.

Run:
    python -m unittest skills/software-project-governance/infra/tests/test_goal_bridge.py -v
"""

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
for _path in (str(_HERE), str(_INFRA_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import goal_bridge as gb  # noqa: E402


class GoalBridgeTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp_ctx = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp_ctx.name)
        self.gov = self.tmp / ".governance"
        self.gov.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self._tmp_ctx.cleanup()

    # ── helpers ────────────────────────────────────────────────────────

    def record(self, goal="goal-x", **kw):
        return gb.record_execution(
            goal, governance_dir=self.gov, **kw)

    def checkpoint(self, goal="goal-x", **kw):
        return gb.write_checkpoint(
            goal, governance_dir=self.gov, **kw)

    def ruling(self, goal="goal-x", **kw):
        return gb.record_ruling(goal, governance_dir=self.gov, **kw)

    def status(self, goal="goal-x", **kw):
        return gb.goal_status(goal, governance_dir=self.gov, **kw)

    def load_artifact(self, goal="goal-x"):
        path = self.gov / "goal-bridge" / ("{0}.json".format(goal))
        return json.loads(path.read_text(encoding="utf-8"))

    def write_user_decision(self, dec_id="DEC-900", *,
                            decider="用户", content="继续 goal-x 的授权续跑"):
        """Live5 decision row (K1: --authorized-by only accepts real DEC ids).

        Basis: FIX-690 design 3.4 — the decision ledger must carry exactly
        one row with a user decider naming the goal (DEC-592 (1): the user
        decision is the only authorization; arbitrary strings are refused).
        """
        header = ("| 编号 | 日期 | 决策人 | 决策内容 | 依据 |\n"
                  "| --- | --- | --- | --- | --- |\n")
        row = "| {0} | 2026-12-19 | {1} | {2} | 事实依据 |\n".format(
            dec_id, decider, content)
        (self.gov / "decision-log.md").write_text(
            "# 当前项目决策记录\n\n" + header + row, encoding="utf-8")

    def legacy_state(self, state, goal="goal-x", *, materialized=None):
        path = self.gov / "goal-bridge" / ("{0}.json".format(goal))
        artifact = json.loads(path.read_text(encoding="utf-8"))
        artifact["state"] = state
        if materialized is not None:
            artifact["checkpoint_materialized"] = materialized
        path.write_text(json.dumps(artifact), encoding="utf-8")
        return artifact

    def assertRefused(self, result, code):
        self.assertTrue(result.get("error"), result)
        self.assertEqual(result.get("code"), code, result)


class mock_env:
    def __init__(self, name, value):
        self.name = name
        self.value = value
        self._saved = None

    def __enter__(self):
        self._saved = os.environ.get(self.name)
        os.environ[self.name] = self.value
        return self

    def __exit__(self, *exc_info):
        if self._saved is None:
            os.environ.pop(self.name, None)
        else:
            os.environ[self.name] = self._saved
        return False


# ── ② 多维权预算危险区收口 ────────────────────────────────────────────


class BudgetDangerZoneTests(GoalBridgeTestCase):
    def test_any_dimension_danger_triggers_collection(self):
        # Budget lines are disclosure only (FIX-688): every dimension can
        # be in its danger band, but no collection recommendation follows.
        cases = [
            dict(rounds=48, tokens=100, seconds=100, cost=1.0),
            dict(rounds=1, tokens=1_600_000, seconds=100, cost=1.0),
            dict(rounds=1, tokens=100, seconds=34_000, cost=1.0),
            dict(rounds=1, tokens=100, seconds=100, cost=180.0),
        ]
        for usage in cases:
            judged = gb.judge_budget(**usage)
            danger_dims = [d for d, z in judged["zones"].items()
                           if z["zone"] == "danger"]
            self.assertEqual(len(danger_dims), 1, usage)
            self.assertTrue(judged["any_danger"], usage)
            self.assertIsNone(judged["recommended_transition"], usage)

    def test_rounds_warning_alone_is_not_sufficient(self):
        # 70% 轮量 = necessary but NOT sufficient (the OLD single-dimension
        # rule): rounds in the WARNING band with every other dimension
        # safe leaves the goal RUNNING.
        judged = gb.judge_budget(rounds=39, tokens=100, seconds=100,
                                 cost=1.0)  # 65% rounds = warning band
        self.assertEqual(judged["zones"]["rounds"]["zone"], "warning")
        self.assertFalse(judged["any_danger"])
        self.assertEqual(judged["recommended_transition"], None)

    def test_rounds_at_exact_danger_boundary_discloses_only(self):
        judged = gb.judge_budget(rounds=42, tokens=100, seconds=100,
                                 cost=1.0)
        self.assertEqual(judged["zones"]["rounds"]["share"], 0.7)
        self.assertEqual(judged["zones"]["rounds"]["zone"], "danger")
        self.assertTrue(judged["any_danger"])
        self.assertIsNone(judged["recommended_transition"])

    def test_two_dimensions_danger_simultaneously(self):
        judged = gb.judge_budget(rounds=48, tokens=1_600_000,
                                 seconds=100, cost=1.0)
        danger = sorted(d for d, z in judged["zones"].items()
                        if z["zone"] == "danger")
        self.assertEqual(danger, ["rounds", "tokens"])
        self.assertTrue(judged["any_danger"])

    def test_all_safe_dimensions_stay_running(self):
        judged = gb.judge_budget(rounds=10, tokens=500_000, seconds=5_000,
                                 cost=20.0)
        self.assertFalse(judged["any_danger"])
        self.assertTrue(all(z["zone"] == "safe"
                            for z in judged["zones"].values()))

    def test_thresholds_are_config_data_not_code_forks(self):
        # assumption_record: 映射与阈值=配置面数据（调整不动状态机）—
        # a custom threshold table changes the verdict without ANY code
        # path change.
        custom = json.loads(json.dumps(gb.DEFAULT_BUDGET_CONFIG))
        custom["rounds"]["danger_ratio"] = 0.30
        judged = gb.judge_budget(rounds=20, tokens=1, seconds=1, cost=0.0,
                                 config=custom)
        self.assertEqual(judged["zones"]["rounds"]["zone"], "danger")

    def test_threshold_table_greppable(self):
        text = gb.render_thresholds_text()
        for anchor in ("dimension=rounds", "dimension=tokens",
                       "dimension=wall_clock", "dimension=cost",
                       "danger_ratio=", "limit="):
            self.assertIn(anchor, text)


# ── ① 状态映射 ────────────────────────────────────────────────────────


class StateMappingTests(GoalBridgeTestCase):
    def test_mapping_table_is_data_and_greppable(self):
        text = gb.render_mapping_text()
        for anchor in ("RUNNING --danger_zone--> DRAINING",
                       "DRAINING --drained--> CHECKPOINTED",
                       "CHECKPOINTED --scope_ruling--> RUNNING",
                       "BLOCKED --authorized_resume--> RUNNING"):
            self.assertIn(anchor, text)

    def test_record_bootstraps_running_state_on_first_use(self):
        result = self.record(rounds=1, tokens=100, seconds=10, cost=0.0)
        self.assertFalse(result.get("error"), result)
        self.assertTrue(result["allowed"])
        artifact = self.load_artifact()
        self.assertEqual(artifact["state"], "RUNNING")

    def test_budget_danger_on_record_no_longer_collects(self):
        result = self.record(rounds=50, tokens=100, seconds=10, cost=0.0)
        self.assertTrue(result["allowed"])
        self.assertFalse(result.get("collected"))
        artifact = self.load_artifact()
        self.assertEqual(artifact["state"], "RUNNING")
        self.assertNotIn("CHECKPOINTED", {
            row["to"] for row in artifact["transition_history"]})

    def test_draining_new_work_refused_in_flight_allowed(self):
        self.record(rounds=10, tokens=100, seconds=10, cost=0.0)
        self.legacy_state("DRAINING")
        new_work = self.record(rounds=51, tokens=100, seconds=10, cost=0.0)
        self.assertRefused(new_work, gb.CODE_DRAINING)
        in_flight = self.record(rounds=51, tokens=100, seconds=10,
                                cost=0.0, in_flight=True)
        self.assertTrue(in_flight["allowed"])
        self.assertEqual("DRAINING", self.load_artifact()["state"])

    def test_persistent_danger_in_draining_stays_draining(self):
        self.record(rounds=10, tokens=100, seconds=10, cost=0.0)
        self.legacy_state("DRAINING")
        result = self.record(rounds=52, tokens=100, seconds=10,
                             cost=0.0, in_flight=True)
        self.assertTrue(result["allowed"])
        self.assertEqual("DRAINING", self.load_artifact()["state"])

    def test_checkpoint_action_stays_running(self):
        self.record(rounds=10, tokens=1_000, seconds=10, cost=0.0)
        result = self.checkpoint(task_ref="FEAT-097")
        self.assertFalse(result.get("error"), result)
        artifact = self.load_artifact()
        self.assertEqual(artifact["state"], "RUNNING")
        self.assertNotIn("ask_contract", result)
        self.assertNotIn("scope_ruling_options", result)

class CheckpointArtifactTests(GoalBridgeTestCase):
    def test_schema_carries_all_five_faces(self):
        # 账本 + 义务 + 修订 + 规则版本 + 预算消耗 (acceptance ③).
        self.record(rounds=10, tokens=1_000, seconds=10, cost=0.0)
        import authority_ledger as al
        writer = al.LedgerWriter(self.gov)
        seeded = writer.record_task(
            "FEAT-097",
            subject="**FEAT-097 checkpoint 账本面真键断言——测试播种**",
            status="⏳ 待执行")
        self.assertEqual(seeded["status"], "registered", seeded)
        self.checkpoint(task_ref="FEAT-097", obligations=[
            {"obligation_id": "REVIEW-FEAT-097-R1", "kind": "recheck"},
        ])
        artifact = self.load_artifact()
        self.assertEqual(artifact["schema_version"], 1)
        self.assertIn("ledger", artifact)
        self.assertIs(artifact["ledger"].get("available"), True,
                      artifact["ledger"])
        self.assertIsInstance(artifact["ledger"]["events_lines"], int)
        self.assertGreaterEqual(artifact["ledger"]["events_lines"], 1)
        self.assertIsInstance(artifact["ledger"]["last_seq"], int)
        self.assertGreaterEqual(artifact["ledger"]["last_seq"], 1)
        self.assertIs(artifact["ledger"]["integrity_ok"], True,
                      artifact["ledger"])
        self.assertNotIn("events_total", artifact["ledger"])
        self.assertEqual(artifact["obligations"][0]["obligation_id"],
                         "REVIEW-FEAT-097-R1")
        self.assertGreaterEqual(artifact["revision"], 0)
        self.assertTrue(artifact["rules_version"])
        self.assertNotEqual(artifact["rules_version"], "unknown")
        self.assertIn("rounds", artifact["budget_consumption"])
        self.assertEqual(artifact["budget_consumption"]["rounds"]["used"],
                         10)

    def test_checkpoint_recovery_idempotent(self):
        self.record(rounds=10, tokens=1_000, seconds=10, cost=0.0)
        first = self.checkpoint(task_ref="FEAT-097")
        self.assertFalse(first.get("error"), first)
        again = self.checkpoint(task_ref="FEAT-097")
        self.assertFalse(again.get("error"), again)
        artifact = self.load_artifact()
        self.assertEqual(artifact["revision"], first["revision"])
        self.assertEqual(artifact["state"], "RUNNING")
        self.assertFalse([h for h in artifact["transition_history"]
                          if h["to"] == "CHECKPOINTED"])

    def test_resume_with_different_rules_version_is_loud(self):
        self.record(rounds=10, tokens=1_000, seconds=10, cost=0.0)
        self.checkpoint(task_ref="FEAT-097")
        self.legacy_state("CHECKPOINTED")
        # K1 (FIX-690 3.4): --authorized-by must be a real user decision.
        self.write_user_decision(dec_id="DEC-901",
                                 content="继续 goal-x 的续跑")
        result = self.ruling(decision="continue",
                             authorized_by="DEC-901",
                             rules_version="999.0.0-future")
        self.assertFalse(result.get("error"), result)
        self.assertTrue(result.get("rules_version_changed"), result)
        artifact = self.load_artifact()
        mixed = [h for h in artifact["transition_history"]
                 if h.get("rules_version_changed")]
        self.assertEqual(len(mixed), 1)

    def test_record_path_discloses_rules_version_change(self):
        # P2-2/P2-R1-C (review R0/R1): the RECORD path (cross-session
        # RUNNING resume — the path that never sees a ruling) also
        # compares the rules version on EVERY mutation: a mismatch is
        # LOUD (disclosure history row + re-pin) but never blocks
        # (DEC-330: rules changes take effect via checkpoint + a NEW
        # session).
        self.record(rounds=10, tokens=1_000, seconds=10, cost=0.0)
        with mock.patch.object(gb, "_default_rules_version",
                               return_value="999.0.0-future"):
            resumed = self.record(rounds=12, tokens=1_000, seconds=10,
                                  cost=0.0)
            self.assertFalse(resumed.get("error"), resumed)
            self.assertTrue(resumed["allowed"], resumed)  # never blocks
        artifact = self.load_artifact()
        # re-pinned to the current (mocked) version…
        self.assertEqual(artifact["rules_version"], "999.0.0-future")
        # …with exactly ONE loud disclosure row, state undisturbed:
        mixed = [h for h in artifact["transition_history"]
                 if h.get("rules_version_changed")]
        self.assertEqual(len(mixed), 1)
        self.assertEqual(mixed[0]["trigger"], "rules_version_changed")
        self.assertIn("999.0.0-future", mixed[0]["note"])
        self.assertEqual(artifact["state"], "RUNNING")
        # a second record under the SAME (now re-pinned) version adds
        # no further row — disclosure is once per actual change:
        with mock.patch.object(gb, "_default_rules_version",
                               return_value="999.0.0-future"):
            self.record(rounds=13, tokens=1_000, seconds=10, cost=0.0)
        artifact = self.load_artifact()
        self.assertEqual(
            len([h for h in artifact["transition_history"]
                 if h.get("rules_version_changed")]), 1)

    def test_checkpoint_presentation_has_no_ask_contract(self):
        self.record(rounds=10, tokens=1_000, seconds=10, cost=0.0)
        result = self.checkpoint(task_ref="FEAT-097")
        self.assertNotIn("ask_contract", result)
        self.assertNotIn("scope_ruling_options", result)
        self.assertIn("progress_summary", result)
        self.assertIn("path_budget", result)

class ResumeAuthorizationTests(GoalBridgeTestCase):
    def _drive_to_blocked(self):
        self.record(rounds=10, tokens=1_000, seconds=10, cost=0.0)
        self.checkpoint(task_ref="FEAT-097")
        blocked = self.ruling(decision="abort")
        self.assertFalse(blocked.get("error"), blocked)
        return blocked

    def _drive_to_checkpointed(self):
        self.record(rounds=10, tokens=1_000, seconds=10, cost=0.0)
        self.checkpoint(task_ref="FEAT-097")

    def test_checkpointed_unauthorized_resume_refused_and_audited(self):
        for decision in ("continue", "extend-budget", "reduce-scope"):
            with self.subTest(decision=decision):
                goal = "cpk-unauth-{0}".format(decision.replace("-", ""))
                self.record(goal=goal, rounds=10, tokens=1_000,
                            seconds=10, cost=0.0)
                self.checkpoint(goal=goal, task_ref="FEAT-097")
                self.legacy_state("CHECKPOINTED", goal=goal)
                refused = self.ruling(goal=goal, decision=decision)
                self.assertRefused(refused, gb.CODE_UNAUTHORIZED_RESUME)
                artifact = self.load_artifact(goal=goal)
                self.assertEqual(artifact["state"], "CHECKPOINTED")
                rows = artifact["unauthorized_attempts"]
                self.assertEqual(len(rows), 1, artifact)
                self.assertEqual(rows[0]["kind"], "resume")
                self.assertEqual(rows[0]["decision"], decision)
                self.assertEqual(rows[0]["state"], "CHECKPOINTED")

    def test_checkpointed_abort_without_authorization_is_safe_direction(self):
        self._drive_to_checkpointed()
        result = self.ruling(decision="abort")
        self.assertFalse(result.get("error"), result)
        artifact = self.load_artifact()
        self.assertEqual(artifact["state"], "BLOCKED")
        self.assertEqual(artifact["scope_ruling"]["decision"], "abort")

    def test_blocked_unauthorized_resume_refused_and_audited(self):
        self._drive_to_blocked()
        resume = self.ruling(decision="continue")  # no authorized_by
        self.assertRefused(resume, gb.CODE_UNAUTHORIZED_RESUME)
        artifact = self.load_artifact()
        self.assertTrue(
            [a for a in artifact["unauthorized_attempts"]
             if a["kind"] == "resume"])

    def test_blocked_execution_fault_injection_zero_unauthorized(self):
        # THE acceptance-④ fault injection: hammer the gate from BLOCKED
        # with every spelling — none may execute; all must be audited.
        self._drive_to_blocked()
        attempts = [
            self.record(rounds=30, tokens=1, seconds=1, cost=0.0),
            self.record(rounds=30, tokens=1, seconds=1, cost=0.0,
                        in_flight=True),
            self.record(rounds=31, tokens=1, seconds=1, cost=0.0),
        ]
        for refused in attempts:
            self.assertRefused(refused, gb.CODE_BLOCKED)
            self.assertIsNone(refused.get("allowed"))
        artifact = self.load_artifact()
        audited = [a for a in artifact["unauthorized_attempts"]
                   if a["kind"] == "execution"]
        self.assertEqual(len(audited), len(attempts))
        # 未授权新增执行 = 0 (every attempt returned allowed=False and
        # the state never left BLOCKED).
        self.assertEqual(artifact["state"], "BLOCKED")

    def test_blocked_authorized_resume_allows_execution(self):
        # FIX-690 3.4 (DEC-592 (1), P11): DEC fixture replaces "user".
        self._drive_to_blocked()
        self.write_user_decision(dec_id="DEC-902",
                                 content="继续 goal-x 的减范围续跑")
        authorized = self.ruling(decision="reduce-scope",
                                 authorized_by="DEC-902",
                                 new_limits={"rounds": 80})
        self.assertFalse(authorized.get("error"), authorized)
        artifact = self.load_artifact()
        self.assertEqual(artifact["state"], "RUNNING")
        self.assertEqual(artifact["budget_config"]["rounds"]["limit"], 80)
        after = self.record(rounds=55, tokens=1, seconds=1, cost=0.0)
        self.assertTrue(after["allowed"])

    def test_checkpointed_execution_without_ruling_refused(self):
        self.record(rounds=10, tokens=1_000, seconds=10, cost=0.0)
        self.checkpoint(task_ref="FEAT-097")
        self.legacy_state("CHECKPOINTED")
        refused = self.record(rounds=11, tokens=1_000, seconds=10,
                              cost=0.0)
        self.assertRefused(refused, gb.CODE_SCOPE_RULING_REQUIRED)
        self.assertEqual("CHECKPOINTED", self.load_artifact()["state"])

    def test_checkpointed_with_ruling_resumes_running(self):
        # FIX-690 3.4 (DEC-592 (1), P11): DEC fixture replaces "user".
        self.record(rounds=10, tokens=1_000, seconds=10, cost=0.0)
        self.checkpoint(task_ref="FEAT-097")
        self.legacy_state("CHECKPOINTED")
        self.write_user_decision(dec_id="DEC-903",
                                 content="继续 goal-x 的扩预算续跑")
        ruled = self.ruling(decision="extend-budget",
                            authorized_by="DEC-903",
                            new_limits={"rounds": 100})
        self.assertFalse(ruled.get("error"), ruled)
        after = self.record(rounds=65, tokens=1_000, seconds=10, cost=0.0)
        self.assertTrue(after["allowed"])
        self.assertEqual(self.load_artifact()["state"], "RUNNING")

    def test_abort_ruling_is_terminal_block(self):
        self.record(rounds=10, tokens=1_000, seconds=10, cost=0.0)
        self.checkpoint(task_ref="FEAT-097")
        result = self.ruling(decision="abort")
        self.assertFalse(result.get("error"), result)
        self.assertEqual(self.load_artifact()["state"], "BLOCKED")


# ── P1-1 (review R0/R1): artifact-lock serialization regressions ──────


class ConcurrentSerializationTests(GoalBridgeTestCase):
    """The lost-update race this pair guards (R0 P1-1 probe, now a
    permanent regression): a racing writer's load→mutate→save must be
    EXCLUDED from (or serialized after) the current writer's window —
    the user's abort ruling and the audit rows can never be erased by
    a stale-snapshot write-back, and cross-process contention refuses
    retryable instead of interleaving."""

    _HOLDER_SOURCE = """\
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from governance_store import _TargetLock  # noqa: E402
target, ready, release = (Path(p) for p in sys.argv[2:5])
with _TargetLock(target, 30.0):
    ready.write_text("held", encoding="utf-8")
    deadline = time.monotonic() + 20.0
    while not release.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
"""

    def test_cross_process_lock_contention_refused_retryable(self):
        # ① a REAL second process holds the artifact target lock → all
        # three mutating entrypoints refuse with lock_contention
        # (disposition retryable) and leave the artifact untouched.
        import subprocess
        self.record(rounds=5, tokens=100, seconds=5, cost=0.0)
        artifact_file = self.gov / "goal-bridge" / "goal-x.json"
        before = artifact_file.read_bytes()
        holder = self.tmp / "feat097_hold_lock.py"
        holder.write_text(self._HOLDER_SOURCE, encoding="utf-8")
        ready = self.tmp / "lock_ready.flag"
        release = self.tmp / "lock_release.flag"
        proc = subprocess.Popen(
            [sys.executable, str(holder), str(_INFRA_DIR),
             str(artifact_file), str(ready), str(release)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 15.0
            while not ready.exists() and time.monotonic() < deadline:
                if proc.poll() is not None:
                    self.fail("lock holder died early (rc={0})"
                              .format(proc.returncode))
                time.sleep(0.05)
            self.assertTrue(ready.exists(),
                            "lock holder never signaled ready")
            contention_calls = [
                ("record", lambda: gb.record_execution(
                    "goal-x", rounds=20, tokens=100, seconds=10,
                    cost=0.0, governance_dir=self.gov,
                    timeout_seconds=1.0)),
                ("checkpoint", lambda: gb.write_checkpoint(
                    "goal-x", task_ref="FEAT-097",
                    governance_dir=self.gov, timeout_seconds=1.0)),
                ("ruling", lambda: gb.record_ruling(
                    "goal-x", decision="continue",
                    governance_dir=self.gov, timeout_seconds=1.0)),
            ]
            for face, call in contention_calls:
                with self.subTest(face=face):
                    refused = call()
                    self.assertRefused(refused, gb.CODE_LOCK_CONTENTION)
                    self.assertEqual(refused["disposition"], "retryable")
            # refused-under-contention ops wrote NOTHING (no partial
            # state, no audit row) — bytes identical:
            self.assertEqual(artifact_file.read_bytes(), before)
        finally:
            release.write_text("go", encoding="utf-8")
            proc.wait(timeout=25)
        self.assertEqual(proc.returncode, 0)
        # the lock is freed — normal operation resumes (no wedge):
        resumed = self.record(rounds=6, tokens=100, seconds=5, cost=0.0)
        self.assertTrue(resumed["allowed"], resumed)
        self.assertEqual(self.load_artifact()["state"], "RUNNING")

    def test_racing_refuse_cannot_erase_user_abort_ruling(self):
        # ② serialization semantics (the R0 lost-update shape): while
        # the user's abort ruling is MID-WINDOW (loaded, about to
        # save), a racing refuse arrives — it must queue on the
        # artifact lock, load the POST-ruling state, and refuse per
        # the BLOCKED face; the ruling and BOTH audit trails survive.
        import threading
        self.record(rounds=10, tokens=1_000, seconds=10, cost=0.0)
        self.checkpoint(task_ref="FEAT-097")
        window_open = threading.Event()
        allow_save = threading.Event()
        rogue_done = threading.Event()
        rogue = {}
        real_save = gb._save
        calls = {"n": 0}

        def gated_save(path, artifact):
            calls["n"] += 1
            if calls["n"] == 1:
                # the abort ruling holds the artifact lock right now —
                # this is the interleave point the R0 race exploited.
                window_open.set()
                self.assertTrue(allow_save.wait(10.0),
                                "ruling save gate never released")
            return real_save(path, artifact)

        def run_ruling():
            self.ruling(decision="abort")

        def run_rogue():
            rogue["result"] = self.record(rounds=40, tokens=1,
                                          seconds=1, cost=0.0)
            rogue_done.set()

        with mock.patch.object(gb, "_save", new=gated_save):
            ruling_thread = threading.Thread(target=run_ruling)
            ruling_thread.start()
            self.assertTrue(window_open.wait(10.0),
                            "abort ruling never reached its save window")
            rogue_thread = threading.Thread(target=run_rogue)
            rogue_thread.start()   # queues on the artifact lock
            allow_save.set()       # …NOW the ruling's save may land
        ruling_thread.join(10.0)
        self.assertFalse(ruling_thread.is_alive(),
                         "abort ruling thread wedged")
        self.assertTrue(rogue_done.wait(10.0),
                        "racing refuse never completed")
        rogue_thread.join(10.0)
        # the racing refuse saw the POST-ruling state (BLOCKED face),
        # not its pre-ruling CHECKPOINTED snapshot:
        self.assertRefused(rogue["result"], gb.CODE_BLOCKED)
        self.assertIsNone(rogue["result"].get("allowed"))
        artifact = self.load_artifact()
        # the user's ruling was NOT erased by the racing write-back…
        self.assertEqual(artifact["state"], "BLOCKED")
        self.assertEqual(artifact["scope_ruling"]["decision"], "abort")
        # …and the rogue's audit row survived the ruling's save too:
        audited = [a for a in artifact["unauthorized_attempts"]
                   if a["kind"] == "execution"]
        self.assertEqual(len(audited), 1, artifact)


# ── 回退开关 + 性能 + 可检索性 ────────────────────────────────────────


class RollbackSwitchAndPerformanceTests(GoalBridgeTestCase):
    def test_disabled_switch_passthrough_legacy_behavior(self):
        # rollback_plan: 桥接开关关闭即回退既有 goal 行为（纯 harness
        # goal，无桥接门）.
        with mock_env(gb.DISABLE_ENV_VAR, "off"):
            passthrough = gb.record_execution(
                "goal-x", rounds=59, tokens=1_999_999, seconds=99_999,
                cost=999.0, governance_dir=self.gov)
        self.assertFalse(passthrough.get("error"), passthrough)
        self.assertTrue(passthrough["allowed"])
        self.assertTrue(passthrough["gate_disabled"])
        # zero bridge state was written
        self.assertFalse((self.gov / "goal-bridge").exists())

    def test_judgment_wall_clock_under_10ms(self):
        # performance: 预算信号采集与状态判定开销 ≤10ms 量级.
        samples = []
        for _ in range(9):
            t0 = time.perf_counter()
            judged = gb.judge_budget(rounds=30, tokens=900_000,
                                     seconds=15_000, cost=50.0)
            samples.append(time.perf_counter() - t0)
            self.assertFalse(judged["any_danger"])
        median = sorted(samples)[len(samples) // 2]
        self.assertLess(median, 0.010,
                        "judge_budget median {0:.4f}s blew the 10ms budget"
                        .format(median))

    def test_status_is_machine_readable_and_greppable(self):
        self.record(rounds=10, tokens=1_000, seconds=10, cost=0.0)
        status = self.status()
        self.assertFalse(status.get("error"), status)
        self.assertEqual(status["state"], "RUNNING")
        self.assertIn("zones", status)
        text = gb.render_status_text(status)
        for anchor in ("state=", "dimension=rounds", "zone="):
            self.assertIn(anchor, text)

    def test_goal_id_path_traversal_refused(self):
        bad = gb.record_execution("../escape", rounds=1, tokens=1,
                                  seconds=1, cost=0.0,
                                  governance_dir=self.gov)
        self.assertRefused(bad, gb.CODE_SCHEMA_VIOLATION)


# ── CLI face (module composition root) ────────────────────────────────


class CliFaceTests(GoalBridgeTestCase):
    def test_module_cli_roundtrip(self):
        import sys as _sys
        base = [_sys.executable, str(_INFRA_DIR / "goal_bridge.py"),
                "--project-root", str(self.tmp)]
        run = lambda *extra: subprocess.run(
            list(base) + list(extra), stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
        seeded = run("goal-bridge", "--action", "record", "--goal",
                     "cli-goal", "--rounds", "10", "--tokens", "1000",
                     "--seconds", "10", "--cost", "0")
        self.assertEqual(seeded.returncode, 0)
        checked = run("goal-bridge", "--action", "checkpoint", "--goal",
                      "cli-goal", "--task", "FEAT-097")
        self.assertEqual(checked.returncode, 0)
        continued = run("goal-bridge", "--action", "record", "--goal",
                        "cli-goal", "--rounds", "11", "--tokens", "1000",
                        "--seconds", "10", "--cost", "0")
        self.assertEqual(continued.returncode, 0)
        artifact = self.load_artifact("cli-goal")
        self.assertEqual(artifact["state"], "RUNNING")

class BoundIntentTests(GoalBridgeTestCase):
    INTENT = " Keep the original objective and validate it end to end.\n保留验收要求。 "

    def setUp(self):
        super().setUp()
        self.contract_path = self.gov / "delivery-contract.json"
        self.contract_path.write_text(json.dumps({
            "schema_version": 1,
            "release_version": "1.0.0",
            "goal_id": "goal-x",
            "artifact": "dist",
            "entrypoint": "/",
            "producer": "developer",
            "verifier": "qa",
            "criteria": {"normal-entry": "Exercise the normal entrypoint"},
        }), encoding="utf-8")
        self.artifact_path = self.gov / "goal-bridge" / "goal-x.json"

    def bind(self, intent=INTENT):
        return gb.bind_intent("goal-x", intent=intent, governance_dir=self.gov)

    def snapshot(self):
        return self.artifact_path.read_bytes(), self.artifact_path.stat().st_mtime_ns

    def cli(self, action, *args):
        result = subprocess.run([
            sys.executable, str(_INFRA_DIR / "goal_bridge.py"), "--project-root", str(self.tmp),
            "goal-bridge", "--action", action, "--goal", "goal-x", *args,
        ], capture_output=True, encoding="utf-8", check=False)
        self.assertEqual(0, result.returncode, result.stdout or result.stderr)
        return json.loads(result.stdout)

    def test_new_process_recovers_exact_intent_and_active_task_without_status_writes(self):
        bound = self.cli("bind-intent", "--intent", self.INTENT)
        self.assertEqual(self.INTENT, bound["original_intent"])
        self.assertEqual(hashlib.sha256(self.INTENT.encode("utf-8")).hexdigest(), bound["intent_sha256"])
        self.assertEqual(hashlib.sha256(self.contract_path.read_bytes()).hexdigest(), bound["contract_sha256"])
        self.assertTrue(self.cli("record", "--task", "FEAT-115", "--rounds", "0")["allowed"])
        snapshot = self.snapshot()
        status = self.cli("status")
        self.assertEqual(self.INTENT, status["original_intent"])
        self.assertEqual("FEAT-115", status["task_ref"])
        self.assertEqual("unknown", status["budget_signal"])
        self.assertEqual({"rounds"}, status["zones"].keys())
        self.assertEqual(0, status["zones"]["rounds"]["used"])
        self.assertEqual(["cost", "tokens", "wall_clock"], status["unmeasured_dimensions"])
        self.assertEqual(snapshot, self.snapshot())

    def test_bind_retry_no_write_and_changed_binding_requires_new_goal(self):
        self.record(rounds=12)
        before = self.load_artifact()
        self.assertFalse(self.bind()["idempotent"])
        bound = self.load_artifact()
        for key in ("state", "revision", "budget_consumption", "budget_config"):
            self.assertEqual(before[key], bound[key])
        snapshot = self.snapshot()
        self.assertTrue(self.bind()["idempotent"])
        self.assertRefused(self.bind(self.INTENT.strip()), gb.CODE_SCHEMA_VIOLATION)
        self.contract_path.write_bytes(self.contract_path.read_bytes() + b"\n")
        refused = self.bind()
        self.assertRefused(refused, gb.CODE_SCHEMA_VIOLATION)
        self.assertIn("new goal", refused["detail"])
        self.assertEqual(snapshot, self.snapshot())

    def test_omitted_measurements_and_stale_zero_preserve_usage(self):
        self.bind()
        self.assertRefused(self.record(task_ref="FEAT-115"), gb.CODE_SCHEMA_VIOLATION)
        self.assertEqual({}, self.status()["zones"])
        self.assertEqual("", self.status()["task_ref"])
        self.assertEqual("unknown", self.status()["budget_signal"])
        self.record(rounds=41, tokens=10, seconds=0, cost=0, task_ref="FEAT-115")
        self.record(rounds=0)
        status = self.status()
        self.assertEqual("warning", status["budget_signal"])
        self.assertEqual(41, status["zones"]["rounds"]["used"])
        self.assertNotIn("remaining_until_danger", status["zones"]["rounds"])
        self.assertEqual(10, status["zones"]["tokens"]["used"])
        self.assertEqual("FEAT-115", status["task_ref"])

    def test_refused_work_keeps_previous_usage_and_active_task_but_audits_attempts(self):
        self.bind()
        self.record(rounds=42, task_ref="FEAT-115")
        self.checkpoint()
        self.legacy_state("DRAINING")
        self.assertRefused(self.record(rounds=0, task_ref="FEAT-999"), gb.CODE_DRAINING)
        self.assertRefused(self.record(rounds=60, task_ref="FEAT-998"), gb.CODE_DRAINING)
        self.legacy_state("CHECKPOINTED")
        self.assertRefused(self.record(rounds=0, task_ref="FEAT-999"), gb.CODE_SCOPE_RULING_REQUIRED)
        status = self.status()
        self.assertEqual(42, status["zones"]["rounds"]["used"])
        self.assertEqual("FEAT-115", status["task_ref"])
        self.assertEqual(3, status["open_unauthorized_attempts"])

    def test_explicit_checkpoint_is_idempotent_while_running(self):
        self.bind()
        obligation = {"obligation_id": "normal-entry", "reason": "retest"}
        first = self.checkpoint(task_ref="FEAT-115", obligations=[obligation])
        again = self.checkpoint(task_ref="FEAT-115", obligations=[obligation])
        self.assertEqual(first["state"], again["state"])
        self.assertEqual("RUNNING", again["state"])
        self.assertEqual([obligation], self.status()["obligations"])
        cleared = self.checkpoint(obligations=[])
        self.assertEqual("RUNNING", cleared["state"])
        self.assertEqual([], self.status()["obligations"])

    def test_explicit_checkpoint_updates_obligations_without_leaving_running(self):
        self.bind()
        self.record(rounds=42, task_ref="FEAT-115")
        obligations = [{"obligation_id": "normal-entry"}]
        first = self.checkpoint(obligations=obligations)
        self.assertEqual(0, first["revision"])
        status = self.status()
        self.assertEqual("RUNNING", status["state"])
        self.assertFalse(status["checkpoint_materialized"])
        self.assertEqual(obligations, status["obligations"])
        self.assertEqual("FEAT-115", status["task_ref"])
        again = self.checkpoint(obligations=obligations)
        self.assertEqual(first["state"], again["state"])
        self.assertEqual(obligations, self.status()["obligations"])

    def test_abort_keeps_automatic_checkpoint_requirement_on_authorized_resume(self):
        # FIX-690 3.4 (DEC-592 (1), P11): DEC fixture replaces "user".
        self.bind()
        self.record(rounds=42, task_ref="FEAT-115")
        self.record(rounds=43, in_flight=True)
        self.assertEqual("BLOCKED", self.ruling(decision="abort")["state"])
        self.write_user_decision(dec_id="DEC-904",
                                 content="继续 goal-x 的授权续跑")
        self.assertRefused(self.ruling(decision="continue", authorized_by="DEC-904"),
                           gb.CODE_SCOPE_RULING_REQUIRED)
        obligations = [{"obligation_id": "normal-entry"}]
        self.assertEqual("BLOCKED", self.checkpoint(obligations=obligations)["state"])
        self.assertEqual(obligations, self.status()["obligations"])
        self.assertEqual("RUNNING", self.ruling(decision="continue", authorized_by="DEC-904")["state"])

    def test_bind_preserves_a_materialized_legacy_checkpoint(self):
        # FIX-690 3.4 (DEC-592 (1), P11): the fixture pins the legacy
        # CHECKPOINTED state (already materialized) — binding intent
        # preserves the materialized checkpoint, its task_ref and its
        # obligations; line-level state adds markers only.
        self.checkpoint(task_ref="FEAT-115", obligations=[{"obligation_id": "normal-entry"}])
        self.legacy_state("CHECKPOINTED", materialized=True)
        self.assertFalse(self.bind().get("error", False))
        status = self.status()
        self.assertTrue(status["checkpoint_materialized"])
        self.assertEqual("FEAT-115", status["task_ref"])
        self.assertEqual([{"obligation_id": "normal-entry"}], status["obligations"])

    def test_only_authorized_extension_recomputes_zones_from_persisted_usage(self):
        # FIX-690 3.4 (DEC-592 (1), P11): DEC fixture replaces "user".
        self.bind()
        self.record(rounds=42)
        self.checkpoint()
        self.legacy_state("CHECKPOINTED", materialized=True)
        self.write_user_decision(dec_id="DEC-905",
                                 content="继续 goal-x 的扩预算续跑")
        self.assertRefused(self.ruling(decision="extend-budget", new_limits={"rounds": 100}),
                           gb.CODE_UNAUTHORIZED_RESUME)
        self.assertRefused(self.ruling(decision="reduce-scope", authorized_by="DEC-905"),
                           gb.CODE_SCHEMA_VIOLATION)
        self.assertEqual("danger", self.status()["budget_signal"])
        approved = self.ruling(decision="extend-budget", authorized_by="DEC-905", new_limits={"rounds": 100})
        self.assertEqual("RUNNING", approved["state"])
        zone = self.status()["zones"]["rounds"]
        self.assertEqual(42, zone["used"])
        self.assertEqual(100, zone["limit"])
        self.assertEqual(.42, zone["share"])
        self.assertEqual("safe", zone["zone"])
        self.assertNotIn("remaining_until_danger", zone)
        self.record(rounds=0)
        self.assertEqual(zone, self.status()["zones"]["rounds"])

    def test_invalid_budget_input_and_corrupt_bound_state_refuse(self):
        self.bind()
        snapshot = self.snapshot()
        for dimensions in ({"cost": float("nan")}, {"seconds": float("inf")},
                           {"rounds": -1}, {"tokens": 2.5}, {"rounds": True}):
            with self.subTest(dimensions=dimensions):
                self.assertRefused(self.record(**dimensions), gb.CODE_SCHEMA_VIOLATION)
                self.assertEqual(snapshot, self.snapshot())
        self.checkpoint()
        snapshot = self.snapshot()
        # FIX-690 3.4 (DEC-592 (1), P11): DEC fixture replaces "user".
        self.write_user_decision(dec_id="DEC-906",
                                 content="继续 goal-x 的扩预算续跑")
        self.assertRefused(self.ruling(decision="extend-budget", authorized_by="DEC-906",
                                      new_limits={"rounds": float("nan")}),
                           gb.CODE_ILLEGAL_TRANSITION)
        self.assertEqual(snapshot, self.snapshot())
        damaged = self.load_artifact()
        damaged["original_intent"] += " changed"
        self.artifact_path.write_text(json.dumps(damaged), encoding="utf-8")
        snapshot = self.snapshot()
        self.assertRefused(self.status(), gb.CODE_SCHEMA_VIOLATION)
        self.assertEqual(snapshot, self.snapshot())

    def test_adoption_preserves_legacy_partial_budget_config(self):
        self.record(rounds=10, config={"rounds": gb.DEFAULT_BUDGET_CONFIG["rounds"]})
        self.assertFalse(self.bind().get("error", False))
        status = self.status()
        self.assertEqual("safe", status["budget_signal"])
        self.assertEqual({"rounds"}, status["zones"].keys())
        self.assertRefused(self.record(tokens=10), gb.CODE_SCHEMA_VIOLATION)

    def test_disabled_bridge_refuses_binding_without_writing_an_artifact(self):
        with mock_env(gb.DISABLE_ENV_VAR, "off"):
            self.assertTrue(self.bind()["gate_disabled"])
        self.assertFalse(self.artifact_path.exists())

    def test_changed_contract_blocks_record_and_even_a_valid_replacement_receipt(self):
        from delivery_acceptance import artifact_sha256, evaluate_delivery_acceptance

        self.bind()
        self.record(rounds=42)
        self.checkpoint()
        # FIX-690 3.4 (DEC-592 (1), P11): DEC fixture replaces "user".
        self.write_user_decision(dec_id="DEC-907",
                                 content="继续 goal-x 的扩预算续跑")
        self.ruling(decision="extend-budget", authorized_by="DEC-907", new_limits={"rounds": 100})
        snapshot = self.snapshot()
        self.contract_path.write_bytes(self.contract_path.read_bytes() + b"\n")
        (self.tmp / "dist").mkdir()
        (self.tmp / "dist" / "app.txt").write_bytes(b"delivered bytes")
        evidence = self.tmp / "observation.txt"
        evidence.write_bytes(b"expected result")
        (self.gov / "delivery-receipt.json").write_text(json.dumps({
            "schema_version": 1,
            "contract_sha256": hashlib.sha256(self.contract_path.read_bytes()).hexdigest(),
            "artifact_sha256": artifact_sha256(self.tmp / "dist"),
            "entrypoint": "/",
            "verifier": "qa",
            "results": {"normal-entry": {
                "status": "PASS", "evidence": evidence.name,
                "evidence_sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
            }},
        }), encoding="utf-8")
        self.assertTrue(evaluate_delivery_acceptance(self.tmp, goal_id="goal-x")["pass"])
        self.assertRefused(self.record(rounds=0, task_ref="FEAT-999"), gb.CODE_SCHEMA_VIOLATION)
        verdict = gb._check_completion("goal-x", self.gov)
        self.assertFalse(verdict["pass"])
        self.assertIn("new goal", verdict["detail"])
        self.assertEqual(snapshot, self.snapshot())
        self.artifact_path.write_text("{", encoding="utf-8")
        self.assertRefused(gb._check_completion("goal-x", self.gov), gb.CODE_SCHEMA_VIOLATION)


class LineReviewMechanismTests(GoalBridgeTestCase):
    """FIX-690 K1 — the review line (task+gate) as the bridge's third trigger.

    Design redo-k2.r5 §1-§3: a review-limit signal writes only the line-level
    ``line_pending`` (never the target-level path/switch/park fields); the
    ledger is the source of truth (``reconcile_line_markers``), the marker is
    disclosure and acceleration, not a gate; exhausted lines park alone; a
    parked line re-enters only with new DEC/EVD information, and the count
    never resets.
    """

    TASK = "FIX-690"
    LINE = "FIX-690:G6"

    def setUp(self):
        super().setUp()
        self.record(rounds=1, tokens=100, seconds=10, cost=0.0)
        self.patch_artifact(task_ref=self.TASK)

    # ── fixtures ───────────────────────────────────────────────────────
    def patch_artifact(self, **fields):
        path = self.gov / "goal-bridge" / "goal-x.json"
        artifact = json.loads(path.read_text(encoding="utf-8"))
        artifact.update(fields)
        path.write_text(json.dumps(artifact), encoding="utf-8")
        return artifact

    def artifact_path(self):
        return self.gov / "goal-bridge" / "goal-x.json"

    def seed_reviews(self, *rows):
        """Append gate-bound review_recorded events (round, verdict[, awaiting])."""
        import authority_ledger
        batch = []
        for row in rows:
            round_n, verdict = row[0], row[1]
            payload = {
                "review_id": "REVIEW-{0}-R{1}".format(self.TASK, round_n),
                "task_id": self.TASK, "round": round_n, "verdict": verdict,
                "reviewer": "Code Reviewer", "report_path": "report.md",
                "report_sha256": "0" * 64, "commit": "git:unavailable",
                "worktree": "clean", "bindings": [], "scope": "full",
                "loop_binding": {"unit": self.TASK, "gate": "G6",
                                 "iteration": 0, "attempt": round_n},
            }
            if len(row) > 2 and row[2]:
                payload["awaiting_user"] = True
            batch.append(("review_recorded", payload))
        authority_ledger.LedgerWriter(self.gov, actor="review_record").transact(batch)

    def seed_nc_block(self, start, count=4):
        """One full path-window limit block (M+1 NEEDS_CHANGE rounds)."""
        self.seed_reviews(*[(start + index, "NEEDS_CHANGE")
                            for index in range(count)])

    def trigger(self, round_n, trigger_review=None, gate="G6"):
        return gb.note_review_segment_limit(
            self.TASK, gate=gate, round_n=round_n,
            trigger_review=trigger_review or "REVIEW-{0}-R{1}".format(
                self.TASK, round_n),
            governance_dir=self.gov)

    def line_state(self):
        return self.load_artifact()["path_state"]

    def marker(self, key=None):
        key = key or self.LINE
        state = self.line_state()
        return ((state.get("line_pending") or {}).get(key)
                or ((state.get("line_parked") or {}).get(key) or {}).get("handoff")
                or {})

    def register_line(self, path_id, *, line=None, switch_type="narrow-step",
                      idea=None, new_info="", evidence_trigger=None,
                      unresolved="Repeated failing assertion in the reviewed step"):
        """Register one line-level path using the current pending/parked marker."""
        line = line or self.LINE
        marker = self.marker(line)
        token = marker.get("trigger_id") or ""
        trigger_review = evidence_trigger or marker.get("trigger_review") or ""
        evidence = "observed the same failing step"
        if token:
            evidence += " trigger_id=" + token
        if trigger_review:
            evidence += " trigger_review=" + trigger_review
        if new_info:
            evidence += " " + new_info
        return gb.record_path_switch(
            "goal-x", path_id=path_id, switch_type=switch_type,
            idea=idea or "Narrow attempt {0}".format(path_id),
            stagnation_evidence=evidence,
            unresolved_findings=unresolved,
            line_key=line, governance_dir=self.gov)

    def write_new_evd(self, evd_id="EVD-880"):
        path = self.gov / "evidence-log.md"
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        path.write_text(
            existing + "| {0} | {1} | 换路径 | New evidence row | "
            "事实依据 | - | coordinator | 2026-12-19 | G6 | 已登记 |\n".format(
                evd_id, self.TASK),
            encoding="utf-8")

    def drive_line_to_park(self):
        types = [item["id"] for item in gb.SWITCH_MENU]
        for index in range(1, 4):
            self.trigger(index)
            registered = self.register_line(
                "line-path-{0}".format(index), switch_type=types[index - 1],
                idea="Line attempt {0}".format(index))
            self.assertFalse(registered.get("error"), registered)
        return self.trigger(4)

    # ── trigger: line-level only ───────────────────────────────────────
    def test_review_limit_trigger_marks_line_pending_only(self):
        result = self.trigger(3)
        self.assertEqual("pending", result["result"], result)
        artifact = self.load_artifact()
        pending = artifact["path_state"]["line_pending"][self.LINE]
        self.assertEqual("REVIEW-FIX-690-R3", pending["trigger_review"])
        self.assertEqual("review_segment_limit", pending["trigger_source"])
        self.assertTrue(pending["trigger_id"])
        self.assertEqual("RUNNING", artifact["state"])
        self.assertFalse(artifact["path_state"]["switch_pending"])
        self.assertFalse(artifact["path_state"]["parked"])
        self.assertEqual(0, artifact["path_state"]["consecutive_empty_paths"])
        self.assertNotIn("F-02", json.dumps(result))
        status = self.status()
        self.assertEqual(pending["trigger_id"],
                         status["line_review"]["line_pending"][self.LINE]["trigger_id"])
        self.assertEqual("review_segment_limit",
                         status["line_review"]["line_pending"][self.LINE]["trigger_source"])
        self.assertIn("unresolved_findings",
                      status["line_review"]["line_pending"][self.LINE])

    def _stale_marker(self):
        """A real pending marker at R2, then the ledger moves to R3 without
        the hook refreshing it (the hook-failure shape, DEC-651)."""
        self.seed_reviews(*[(index, "NEEDS_CHANGE") for index in range(3)])
        first = self.trigger(2)
        self.assertEqual("pending", first["result"], first)
        old = dict(self.marker(self.LINE))
        self.assertEqual("REVIEW-FIX-690-R2", old["trigger_review"])
        self.seed_reviews((3, "NEEDS_CHANGE"))
        return old

    def _register_with_evidence(self, path_id, evidence):
        return gb.record_path_switch(
            "goal-x", path_id=path_id, switch_type="narrow-step",
            idea="Narrow the refreshed marker " + path_id,
            stagnation_evidence=evidence,
            unresolved_findings=("Repeated failing assertion in the "
                                 "reviewed step"),
            line_key=self.LINE, governance_dir=self.gov)

    def test_refreshed_marker_needs_only_the_limit_round(self):
        """DEC-651 / addendum-2 §3.1: when THIS reconcile refreshes the
        marker, the evidence needs the new limit round only — the trigger id
        is written by the command, not supplied in advance."""
        self._stale_marker()
        result = self._register_with_evidence(
            "stale-path-1",
            "observed the same failing step trigger_review=REVIEW-FIX-690-R3")
        self.assertFalse(result.get("error"), result)
        state = self.line_state()
        self.assertEqual(1, len(state["line_paths"][self.LINE]))
        self.assertNotIn(self.LINE, state["line_pending"])
        record = state["line_paths"][self.LINE][0]
        self.assertEqual("REVIEW-FIX-690-R3", record["trigger_review"])
        self.assertTrue(record["trigger_id"])
        self.assertIn("trigger_id=" + record["trigger_id"],
                      record["stagnation_evidence"])

    def test_refreshed_marker_accepts_an_old_marker_token(self):
        """KI3-N1 (DEC-651, addendum-2 §3.1): a caller's stale token is
        tolerated but never becomes the effective one — the record carries
        the recomputed round, the command-generated id, and a machine
        segment naming that same id; the line marker is consumed."""
        old = self._stale_marker()
        result = self._register_with_evidence(
            "stale-path-2",
            "observed the same failing step trigger_review=REVIEW-FIX-690-R3 "
            "trigger_id=" + old["trigger_id"])
        self.assertFalse(result.get("error"), result)
        state = self.line_state()
        record = state["line_paths"][self.LINE][0]
        self.assertEqual("REVIEW-FIX-690-R3", record["trigger_review"])
        machine = record["stagnation_evidence"].rsplit("\n", 1)[-1]
        self.assertIn("machine evidence:", machine)
        self.assertIn("trigger_id=" + record["trigger_id"], machine)
        self.assertIn("trigger_review=REVIEW-FIX-690-R3", machine)
        self.assertTrue(record["trigger_id"])
        self.assertNotEqual(old["trigger_id"], record["trigger_id"])
        self.assertNotIn(self.LINE, state["line_pending"])

    def test_recompute_without_a_marker_and_no_limit_round_is_refused(self):
        """KI3-N2 (addendum-2 §3.4, frozen design line 72): the ledger holds
        only pre-limit rework rounds, so the reconcile creates no marker —
        the no-marker verification still refuses with the original refusal
        and appends no path record."""
        self.seed_reviews((0, "NEEDS_CHANGE"), (1, "NEEDS_CHANGE"))
        result = self._register_with_evidence(
            "no-limit-path",
            "observed it trigger_review=REVIEW-FIX-690-R2")
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, result.get("code"), result)
        self.assertIn("引用的不是本线的到限轮", result.get("detail", ""))
        self.assertIn("REVIEW-FIX-690-R2", result.get("detail", ""))
        state = self.line_state()
        self.assertFalse((state.get("line_paths") or {}).get(self.LINE))
        self.assertNotIn(self.LINE, state.get("line_pending") or {})
        self.assertNotIn(self.LINE, state.get("line_switch_index") or {})

    def test_unchanged_marker_still_requires_its_own_token(self):
        self.seed_reviews(*[(index, "NEEDS_CHANGE") for index in range(3)])
        self.trigger(2)
        marker = self.marker(self.LINE)
        result = self._register_with_evidence(
            "wrong-token",
            "observed it trigger_review=REVIEW-FIX-690-R2 "
            "trigger_id=deadbeef0000")
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, result.get("code"), result)
        self.assertIn("must contain trigger_id=" + marker["trigger_id"],
                      str(result))

    def test_refreshed_marker_rejects_a_wrong_round(self):
        self._stale_marker()
        result = self._register_with_evidence(
            "wrong-round", "observed it trigger_review=REVIEW-FIX-690-R2")
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, result.get("code"), result)
        self.assertIn("current marker is REVIEW-FIX-690-R3", str(result))

    def test_repeated_trigger_no_ops_and_refreshes_from_ledger(self):
        self.seed_reviews((0, "NEEDS_CHANGE"), (1, "NEEDS_CHANGE"),
                          (2, "NEEDS_CHANGE"), (3, "NEEDS_CHANGE"))
        self.assertEqual("pending", self.trigger(3)["result"])
        first = self.marker()
        again = self.trigger(4)
        self.assertEqual("already_pending", again["result"], again)
        self.assertEqual(first["trigger_review"], self.marker()["trigger_review"])
        self.seed_reviews((4, "NEEDS_CHANGE"))
        refreshed = self.trigger(5)
        self.assertEqual("already_pending", refreshed["result"], refreshed)
        self.assertEqual("REVIEW-FIX-690-R4", self.marker()["trigger_review"])
        self.assertNotEqual(first["trigger_id"], self.marker()["trigger_id"])

    # ── ledger is the source of truth (N-31/N-33, case 22) ────────────
    def test_accepted_hook_archives_old_paths_and_refreshes_new_limit(self):
        self.seed_reviews((0, "NEEDS_CHANGE"), (1, "NEEDS_CHANGE"),
                          (2, "NEEDS_CHANGE"), (3, "NEEDS_CHANGE"))
        self.trigger(3)
        first = self.register_line("line-path-1",
                                   evidence_trigger="REVIEW-FIX-690-R3")
        self.assertFalse(first.get("error"), first)
        self.assertEqual(1, self.line_state()["line_switch_index"][self.LINE])
        self.seed_reviews((4, "APPROVED_WITH_NOTES"),
                          (5, "NEEDS_CHANGE"), (6, "NEEDS_CHANGE"),
                          (7, "NEEDS_CHANGE"), (8, "NEEDS_CHANGE"))
        reconciled = gb.note_review_accepted(
            self.TASK, gate="G6", trigger_review="REVIEW-FIX-690-R4",
            governance_dir=self.gov)
        self.assertFalse(reconciled.get("error"), reconciled)
        self.assertTrue(reconciled.get("archived"), reconciled)
        state = self.line_state()
        self.assertEqual([], state["line_paths"][self.LINE])
        self.assertEqual(1, len(state["line_path_history"][self.LINE]))
        self.assertEqual(0, state["line_switch_index"].get(self.LINE, 0))
        self.assertEqual("REVIEW-FIX-690-R8",
                         state["line_pending"][self.LINE]["trigger_review"])
        # N-36 / case 22: the registration after the refresh passes on the
        # refreshed marker (no "old round" refusal, no "no marker" fallback).
        refreshed = self.register_line("line-path-2")
        self.assertFalse(refreshed.get("error"), refreshed)
        # The pass reset the count; the refreshed window starts at 1.
        self.assertEqual(1, self.line_state()["line_switch_index"][self.LINE])

    def test_bare_trigger_round_matches_the_marker_in_stagnation_evidence(self):
        # KI1 item 5 (K5R R-3): the line-level trigger extraction must match
        # the marker's own round — the bare form first.
        self.trigger(3, trigger_review="REVIEW-FIX-690-R3")
        registered = self.register_line("line-path-1")
        self.assertFalse(registered.get("error"), registered)
        self.assertEqual("REVIEW-FIX-690-R3",
                         self.line_state()["line_paths"][self.LINE][0]
                         ["trigger_review"])

    def test_suffixed_trigger_round_matches_the_marker_in_stagnation_evidence(self):
        # KI1 item 5 (K5R R-3): a reviewer-suffixed review id
        # (``REVIEW-...-R3-code-review``) is the ledger's real spelling for
        # some lines; the extraction keeps the suffix so it still equals the
        # marker (the old regex cut it to ``-R3`` and refused every such
        # registration as a different round).
        self.trigger(3, trigger_review="REVIEW-FIX-690-R3-code-review")
        registered = self.register_line("line-path-1")
        self.assertFalse(registered.get("error"), registered)
        self.assertEqual("REVIEW-FIX-690-R3-code-review",
                         self.line_state()["line_paths"][self.LINE][0]
                         ["trigger_review"])

    def test_no_marker_registration_verifies_the_limit_round_from_ledger(self):
        self.seed_reviews((0, "NEEDS_CHANGE"), (1, "NEEDS_CHANGE"),
                          (2, "NEEDS_CHANGE"), (3, "NEEDS_CHANGE"))
        wrong = gb.record_path_switch(
            "goal-x", path_id="line-path-1", switch_type="narrow-step",
            idea="Narrow attempt", stagnation_evidence=(
                "no marker trigger_review=REVIEW-FIX-690-R2"),
            unresolved_findings="Still failing", line_key=self.LINE,
            governance_dir=self.gov)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, wrong["code"], wrong)
        # DEC-651 / addendum-2 §3.1 (P11): a marker this entry reconciles/
        # creates is compared by round first; the refusal names the marker's
        # own (recomputed) limit round, which is still ledger-derived.
        self.assertIn("current marker is REVIEW-FIX-690-R3", wrong["detail"])
        accepted = gb.record_path_switch(
            "goal-x", path_id="line-path-1", switch_type="narrow-step",
            idea="Narrow attempt", stagnation_evidence=(
                "no marker trigger_review=REVIEW-FIX-690-R3"),
            unresolved_findings="Still failing", line_key=self.LINE,
            governance_dir=self.gov)
        self.assertFalse(accepted.get("error"), accepted)
        state = self.line_state()
        self.assertEqual(1, state["line_switch_index"][self.LINE])
        self.assertEqual("REVIEW-FIX-690-R3",
                         state["line_paths"][self.LINE][0]["trigger_review"])
        self.assertIn("trigger_id=", json.dumps(accepted))

    def test_reconcile_ledger_unreadable_reports_no_conclusion(self):
        self.seed_reviews((0, "NEEDS_CHANGE"))
        ledger = self.gov / "authority-ledger" / "events.jsonl"
        ledger.write_text(ledger.read_text(encoding="utf-8") + "{not json\n",
                          encoding="utf-8")
        # N-33: the hook continues on review_record's own facts and
        # discloses the missing conclusion; the registration refuses.
        result = self.trigger(3)
        self.assertEqual("pending", result["result"], result)
        self.assertEqual("no_conclusion", result["reconcile"]["result"])
        self.assertEqual("REVIEW-FIX-690-R3",
                         self.marker()["trigger_review"])
        refused = gb.record_path_switch(
            "goal-x", path_id="line-path-1", switch_type="narrow-step",
            idea="Narrow attempt", stagnation_evidence=(
                "trigger_review=REVIEW-FIX-690-R3"),
            unresolved_findings="Still failing", line_key=self.LINE,
            governance_dir=self.gov)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, refused["code"], refused)
        self.assertIn("没有结论", refused["detail"])

    # ── exhaustion parks only this line (cases 3, 15, 16) ──────────────
    def test_line_switch_exhaustion_parks_only_that_line(self):
        parked = self.drive_line_to_park()
        self.assertEqual("parked", parked["result"], parked)
        artifact = self.load_artifact()
        self.assertEqual("RUNNING", artifact["state"])
        self.assertFalse(artifact["path_state"]["switch_pending"])
        self.assertFalse(artifact["path_state"]["parked"])
        self.assertEqual(0, artifact["path_state"]["consecutive_empty_paths"])
        self.assertNotIn(self.LINE, artifact["path_state"]["line_pending"])
        entry = artifact["path_state"]["line_parked"][self.LINE]
        self.assertEqual("REVIEW-FIX-690-R4",
                         entry["handoff"]["trigger_review"])
        self.assertTrue(entry["handoff"]["handoff_id"])
        other = self.record(rounds=2, line_key="FIX-690:G7",
                            task_ref=self.TASK)
        self.assertTrue(other.get("allowed"), other)
        same = self.record(rounds=3, line_key=self.LINE, task_ref=self.TASK)
        self.assertRefused(same, gb.CODE_PATH_SWITCH_REQUIRED)
        self.assertIn(self.LINE, same["detail"])
        conservative = self.record(rounds=4, task_ref=self.TASK)
        self.assertRefused(conservative, gb.CODE_PATH_SWITCH_REQUIRED)
        adapter = self.record(rounds=5)
        self.assertTrue(adapter.get("allowed"), adapter)
        status = self.status()
        self.assertIn(self.LINE, status["line_review"]["line_parked"])
        self.assertNotIn("F-02", json.dumps(status))

    def test_parked_line_reregistration_requires_new_information(self):
        self.drive_line_to_park()
        handoff = self.marker()
        refused = self.register_line("line-path-4")
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, refused["code"], refused)
        self.assertIn("parked_recovery_requires_new_information",
                      refused["detail"])
        self.write_user_decision(dec_id="DEC-910",
                                 content="继续 goal-x 的审查线再登记")
        accepted = self.register_line("line-path-4", new_info="DEC-910")
        self.assertFalse(accepted.get("error"), accepted)
        state = self.line_state()
        # Design 3.3: the count does not reset on re-entry.
        self.assertEqual(4, state["line_switch_index"][self.LINE])
        self.assertNotIn(self.LINE, state["line_parked"])
        self.assertNotIn(self.LINE, state["line_pending"])
        self.assertEqual(0, state["consecutive_empty_paths"])
        self.assertEqual(handoff["trigger_id"],
                         state["line_paths"][self.LINE][-1]["trigger_id"])

    def test_parked_line_reregistration_accepts_a_new_evd_row(self):
        self.drive_line_to_park()
        fake = self.register_line("line-path-4", new_info="EVD-9999")
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, fake["code"], fake)
        self.assertIn("EVD-9999", fake["detail"])
        # N-4: a mere mention inside another row's description is NOT the
        # evidence row (the id must own the row's first cell).
        path = self.gov / "evidence-log.md"
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        path.write_text(
            existing + "| EVD-1001 | FIX-690 | 换路径 | Cites EVD-887 in prose | "
            "事实依据 | - | coordinator | 2026-12-19 | G6 | 已登记 |\n",
            encoding="utf-8")
        mention = self.register_line("line-path-4", new_info="EVD-887")
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, mention["code"], mention)
        self.write_new_evd("EVD-884")
        accepted = self.register_line("line-path-4", new_info="EVD-884")
        self.assertFalse(accepted.get("error"), accepted)

    # ── parking guard details and per-line menu (3.1/3.2) ─────────────
    def test_line_menu_dedup_is_per_line(self):
        types = [item["id"] for item in gb.SWITCH_MENU]
        self.trigger(1)
        self.assertFalse(self.register_line(
            "line-path-1", switch_type=types[0], idea="First attempt").get("error"))
        self.trigger(2)
        duplicate = self.register_line(
            "line-path-2", switch_type=types[0], idea="Second attempt")
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, duplicate["code"], duplicate)
        accepted = self.register_line(
            "line-path-2", switch_type=types[1], idea="Second attempt")
        self.assertFalse(accepted.get("error"), accepted)
        # The same menu id is still available on a different line.
        other_line = "FIX-690:G7"
        other = self.trigger(3, gate="G7")
        self.assertEqual("pending", other["result"], other)
        switched = gb.record_path_switch(
            "goal-x", path_id="line-path-g7", switch_type=types[0],
            idea="Other line narrow step",
            stagnation_evidence="trigger_id={0} trigger_review={1}".format(
                self.marker(other_line)["trigger_id"],
                self.marker(other_line)["trigger_review"]),
            unresolved_findings="Other line failing",
            line_key=other_line, governance_dir=self.gov)
        self.assertFalse(switched.get("error"), switched)

    # ── unresolved_findings + trigger alignment (2.1/2.2/3.2) ──────────
    def test_line_registration_rejects_unresolved_and_trigger_mismatch(self):
        self.trigger(3)
        missing = gb.record_path_switch(
            "goal-x", path_id="line-path-1", switch_type="narrow-step",
            idea="Narrow attempt",
            stagnation_evidence="trigger_id={0} trigger_review=REVIEW-FIX-690-R3".format(
                self.marker()["trigger_id"]),
            unresolved_findings="", line_key=self.LINE,
            governance_dir=self.gov)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, missing["code"], missing)
        same_as_idea = gb.record_path_switch(
            "goal-x", path_id="line-path-1", switch_type="narrow-step",
            idea="Narrow attempt",
            stagnation_evidence="trigger_id={0} trigger_review=REVIEW-FIX-690-R3".format(
                self.marker()["trigger_id"]),
            unresolved_findings="  narrow   ATTEMPT ",
            line_key=self.LINE, governance_dir=self.gov)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, same_as_idea["code"],
                         same_as_idea)
        stale = gb.record_path_switch(
            "goal-x", path_id="line-path-1", switch_type="narrow-step",
            idea="Narrow attempt",
            stagnation_evidence="trigger_id={0} trigger_review=REVIEW-FIX-690-R2".format(
                self.marker()["trigger_id"]),
            unresolved_findings="Still failing", line_key=self.LINE,
            governance_dir=self.gov)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, stale["code"], stale)
        self.assertIn("trigger_review", stale["detail"])
        accepted = self.register_line("line-path-1")
        self.assertFalse(accepted.get("error"), accepted)

    # ── accepted results (3.1 清零, 3.5) ───────────────────────────────
    def test_approved_with_notes_is_an_accepted_result(self):
        accepted = {"gate_history": [
            {"result": "APPROVED_WITH_NOTES", "decision": "advance"}],
            "runtime_status": "active",
            "gate_state": {"status": "passed",
                           "last_result": "APPROVED_WITH_NOTES"}}
        progress = gb._unit_progress(accepted)
        self.assertEqual(1, progress["approved_count"])
        self.assertTrue(progress["completed"])
        self.seed_reviews((0, "NEEDS_CHANGE"), (1, "NEEDS_CHANGE"),
                          (2, "NEEDS_CHANGE"), (3, "NEEDS_CHANGE"))
        self.trigger(3)
        self.register_line("line-path-1")
        self.trigger(4, gate="G7")  # parallel line keeps its marker
        self.seed_reviews((5, "APPROVED_WITH_NOTES"))  # G6 pass, G7 untouched
        gb.note_review_accepted(self.TASK, gate="G6",
                                trigger_review="REVIEW-FIX-690-R5",
                                governance_dir=self.gov)
        state = self.line_state()
        self.assertEqual([], state["line_paths"].get(self.LINE, []))
        self.assertEqual(1, len(state["line_path_history"][self.LINE]))
        self.assertNotIn(self.LINE, state["line_pending"])
        self.assertIn("FIX-690:G7", state["line_pending"])
        self.assertEqual(0, state["consecutive_empty_paths"])

    # ── authorized resume: real user decisions only (3.4, case 5) ──────
    def test_authorized_resume_requires_a_real_user_decision(self):
        artifact = self.patch_artifact(
            state="PARKED",
            path_state={
                "current_path_id": "path-1",
                "paths": [{"path_id": "path-1", "switch_type": None}],
                "parked": True,
                "handoff": {"handoff_id": "h1", "trigger_id": "t1",
                            "accepted_at_park": {}},
                "handoff_history": [], "refusals": 0,
                "refusal_history": [], "round_limit_extensions": [],
                "switch_pending": False, "pending_switch": None,
                "consecutive_empty_paths": 0, "path_has_accepted": False,
                "last_recovery_revision": 0, "empty_segment_path_ids": [],
            })
        refused = self.ruling(decision="continue",
                              authorized_by="fixture user")
        self.assertRefused(refused, gb.CODE_UNAUTHORIZED_RESUME)
        self.assertIn("DEC-<n>", refused["detail"])
        self.write_user_decision(dec_id="DEC-930",
                                 content="继续 goal-x 的授权续跑")
        self.assertFalse(self.ruling(decision="continue",
                                     authorized_by="DEC-930").get("error"))
        self.assertEqual("RUNNING", self.load_artifact()["state"])

    def test_user_decision_verifier_rejects_bad_rows(self):
        cases = {
            "missing": None,
            "duplicate": ("DEC-931", "DEC-931"),
            "not_user": ("DEC-932", None),
            "not_this_goal": ("DEC-933", None),
        }
        for name, spec in cases.items():
            with self.subTest(case=name):
                decision_log = self.gov / "decision-log.md"
                if spec is None:
                    if decision_log.exists():
                        decision_log.unlink()
                elif isinstance(spec, tuple):
                    dec_id = spec[0]
                    decider = "协调者" if name == "not_user" else "用户"
                    content = ("无关事项" if name == "not_this_goal"
                               else "继续 goal-x 的授权续跑")
                    rows = "".join(
                        "| {0} | 2026-12-19 | {1} | {2} | 事实依据 |\n".format(
                            dec_id, decider, content)
                        for _ in range(2 if name == "duplicate" else 1))
                    decision_log.write_text(
                        "# 当前项目决策记录\n\n"
                        "| 编号 | 日期 | 决策人 | 决策内容 | 依据 |\n"
                        "| --- | --- | --- | --- | --- |\n" + rows,
                        encoding="utf-8")
                verdict = gb.verify_user_decision(
                    "DEC-931" if name == "missing" else dec_id,
                    governance_dir=self.gov, scope_token="goal-x")
                self.assertFalse(verdict["ok"], verdict)
        self.write_user_decision(dec_id="DEC-934",
                                 content="继续 goal-x 的授权续跑")
        self.assertTrue(gb.verify_user_decision(
            "DEC-934", governance_dir=self.gov, scope_token="goal-x")["ok"])

    def test_decider_predicate_is_one_startswith_judgment(self):
        """K2 R21 N-1 / 规则补充台账 补充 6: ONE user-decider judgment.

        Stripping outer whitespace, only a cell that STARTS WITH 「用户」 is
        a user decision; a coordinator cell mentioning 用户 in parentheses
        is not.
        """
        self.assertTrue(gb.decider_is_user("用户（原话）"))
        self.assertTrue(gb.decider_is_user(" 用户（Q-1234） "))
        self.assertTrue(gb.decider_is_user("用户（2026-12-19 对话原话）"))
        self.assertFalse(gb.decider_is_user("协调者（转述用户原话）"))
        self.assertFalse(gb.decider_is_user(""))
        self.assertFalse(gb.decider_is_user(None))

    def test_coordinator_cell_mentioning_user_is_not_a_user_decision(self):
        self.write_user_decision(dec_id="DEC-936",
                                 decider="协调者（用户原话转述）")
        verdict = gb.verify_user_decision(
            "DEC-936", governance_dir=self.gov, scope_token="goal-x")
        self.assertFalse(verdict["ok"], verdict)
        self.assertIn("start with 用户", verdict["reason"])
        for decider in ("用户（原话）", "用户（Q-1234）",
                        "用户（2026-12-19 对话原话）"):
            with self.subTest(decider=decider):
                self.write_user_decision(dec_id="DEC-937", decider=decider)
                self.assertTrue(gb.verify_user_decision(
                    "DEC-937", governance_dir=self.gov,
                    scope_token="goal-x")["ok"])

    def test_blocked_resume_requires_a_real_user_decision(self):
        self.patch_artifact(state="BLOCKED")
        self.assertRefused(self.ruling(decision="continue",
                                       authorized_by="fixture user"),
                           gb.CODE_UNAUTHORIZED_RESUME)
        self.write_user_decision(dec_id="DEC-935",
                                 content="继续 goal-x 的授权续跑")
        resumed = self.ruling(decision="continue", authorized_by="DEC-935")
        self.assertFalse(resumed.get("error"), resumed)
        self.assertEqual("RUNNING", self.load_artifact()["state"])

    # ── status discloses both pending kinds (N-39) ─────────────────────
    def test_status_discloses_target_and_line_pending(self):
        artifact = self.load_artifact()
        artifact["path_state"]["switch_pending"] = True
        artifact["path_state"]["pending_switch"] = {
            "trigger_id": "budget-trigger", "reason": "stagnation"}
        self.artifact_path().write_text(json.dumps(artifact),
                                        encoding="utf-8")
        self.trigger(3)
        status = self.status()
        self.assertTrue(status["progress_summary"]["switch_pending"])
        self.assertEqual("budget-trigger",
                         status["path_state"]["pending_switch"]["trigger_id"])
        self.assertIn(self.LINE, status["line_review"]["line_pending"])
        self.assertEqual("review_segment_limit",
                         status["line_review"]["line_pending"][self.LINE]["trigger_source"])

    # ── K1R 必改 1: status read-only reconcile ────────────────────────
    def test_status_discloses_stale_line_marker_without_writing(self):
        self.seed_nc_block(0)
        before = self.artifact_path().read_bytes()
        status = self.status()
        self.assertIn("LINE_MARKER_STALE:{}".format(self.LINE),
                      status["disclosures"])
        self.assertNotIn(self.LINE, status["line_review"]["line_pending"])
        self.assertEqual(before, self.artifact_path().read_bytes())

    def test_status_discloses_unverified_marker_when_ledger_unreadable(self):
        artifact = self.load_artifact()
        artifact["path_state"]["line_pending"] = {
            self.LINE: {"trigger_id": "t0",
                        "trigger_review": "REVIEW-FIX-690-R3",
                        "trigger_source": "review_segment_limit"}}
        self.artifact_path().write_text(json.dumps(artifact),
                                        encoding="utf-8")
        self.seed_reviews((0, "NEEDS_CHANGE"))
        ledger = self.gov / "authority-ledger" / "events.jsonl"
        ledger.write_text(ledger.read_text(encoding="utf-8") + "{not json\n",
                          encoding="utf-8")
        before = self.artifact_path().read_bytes()
        status = self.status()
        self.assertIn("LINE_MARKER_UNVERIFIED:{}".format(self.LINE),
                      status["disclosures"])
        self.assertIn("LINE_ROUNDS_UNVERIFIED", status["disclosures"])
        self.assertEqual(before, self.artifact_path().read_bytes())

    # ── K5/A2 (K1R 备注 1-3, 13): status false positives and disclosure ─
    def seed_unattributed_review(self, round_n, verdict="NEEDS_CHANGE"):
        """One review event with neither a binding nor an observed unit."""
        import authority_ledger
        payload = {
            "review_id": "REVIEW-{0}-R{1}".format(self.TASK, round_n),
            "task_id": self.TASK, "round": round_n, "verdict": verdict,
            "reviewer": "Code Reviewer", "report_path": "report.md",
            "report_sha256": "0" * 64, "commit": "git:unavailable",
            "worktree": "clean", "bindings": [], "scope": "full",
        }
        authority_ledger.LedgerWriter(
            self.gov, actor="review_record").transact(
                [("review_recorded", payload)])

    def test_non_running_goal_is_never_reported_as_a_stale_marker(self):
        """K1R 备注 1: the hook writes markers for RUNNING goals only.

        A non-RUNNING artifact can never carry the marker the ledger would
        imply; comparing anyway reported a permanent LINE_MARKER_STALE.
        """
        self.patch_artifact(state="DRAINING")
        self.seed_nc_block(0)
        before = self.artifact_path().read_bytes()
        status = self.status()
        self.assertNotIn("LINE_MARKER_STALE:{}".format(self.LINE),
                         status["disclosures"])
        self.assertEqual(before, self.artifact_path().read_bytes())

    def test_multiple_goals_disclose_the_hook_target_instead_of_stale(self):
        """K1R 备注 1: the hook writes only the max-revision artifact."""
        second = self.gov / "goal-bridge" / "goal-y.json"
        artifact = self.load_artifact()
        artifact.update({"goal_id": "goal-y", "revision": 5})
        artifact["path_state"] = {}
        second.write_text(json.dumps(artifact), encoding="utf-8")
        self.seed_nc_block(0)
        status = self.status()  # goal-x (revision 1) is NOT the hook target
        self.assertNotIn("LINE_MARKER_STALE:{}".format(self.LINE),
                         status["disclosures"])
        self.assertIn("LINE_MARKER_MULTI_GOAL:goal-y", status["disclosures"])
        multiple = status["line_review"]["reconcile"]["multiple_goals"]
        self.assertEqual("goal-y", multiple["hook_goal_id"])

    def test_status_reads_the_review_ledger_once(self):
        """K1R 备注 2: one ledger read per status, reused by every line."""
        self.seed_nc_block(0)
        self.trigger(3)  # writes the G6 marker before the status is read
        calls = []
        original = gb._review_event_rows

        def counting(governance_dir):
            calls.append(str(governance_dir))
            return original(governance_dir)

        with mock.patch.object(gb, "_review_event_rows", counting):
            status = self.status()
        self.assertEqual(1, len(calls), calls)
        self.assertIn(self.LINE, status["line_review"]["line_pending"])

    def test_stale_disclosure_carries_the_expected_round(self):
        """K1R 备注 3: the retry can start from the disclosed round."""
        self.seed_nc_block(0)
        status = self.status()
        detail = status["line_review"]["reconcile"]["lines"][self.LINE]
        self.assertEqual("pending", detail["result"])
        self.assertEqual("REVIEW-FIX-690-R3", detail["trigger_review"])
        self.assertIsNone(detail["marker_trigger_review"])
        self.assertIn("LINE_MARKER_STALE:{}".format(self.LINE),
                      status["disclosures"])

    def test_stale_marker_discloses_both_rounds_without_a_fake_token(self):
        artifact = self.load_artifact()
        artifact["path_state"]["line_pending"] = {
            self.LINE: {"trigger_id": "old-token",
                        "trigger_review": "REVIEW-FIX-690-R1",
                        "trigger_source": "review_segment_limit"}}
        self.artifact_path().write_text(json.dumps(artifact),
                                        encoding="utf-8")
        self.seed_nc_block(0)
        status = self.status()
        detail = status["line_review"]["reconcile"]["lines"][self.LINE]
        self.assertEqual("REVIEW-FIX-690-R3", detail["trigger_review"])
        self.assertEqual("REVIEW-FIX-690-R1", detail["marker_trigger_review"])
        self.assertEqual("old-token", detail["marker_trigger_id"])
        # A write refreshes the token, so the old one is not the expected one.
        self.assertIsNone(detail["trigger_id"])

    def test_segment_limit_import_failure_falls_back_without_crashing(self):
        """K1R 备注 6: the fallback is a commented mirror constant."""
        import sys
        with mock.patch.dict(sys.modules, {"checks.review_fuse": None}):
            self.assertEqual(3, gb._review_segment_limit())
            status = self.status()
        self.assertFalse(status.get("error"), status)
        self.assertEqual("RUNNING", status["state"])

    def test_status_text_displays_stale_and_unattributed_disclosures(self):
        """K1R 备注 13: the text face carries the JSON face's disclosures."""
        self.seed_nc_block(0)
        self.seed_unattributed_review(4)
        status = self.status()
        text = gb.render_status_text(status)
        self.assertIn("LINE_MARKER_STALE:{}".format(self.LINE), text)
        self.assertIn("LINE_ROUNDS_UNATTRIBUTED:1", text)
        self.assertIn("line_stale={0}".format(self.LINE), text)
        self.assertIn("REVIEW-FIX-690-R3", text)

    # ── K1R 必改 2(a): the registration-entry exhaustion branch ───────
    def test_registration_entry_parks_when_the_count_is_exhausted(self):
        types = [item["id"] for item in gb.SWITCH_MENU]
        self.seed_nc_block(0)
        self.trigger(3)
        self.assertFalse(self.register_line(
            "line-path-1", switch_type=types[0],
            idea="First attempt", evidence_trigger="REVIEW-FIX-690-R3").get("error"))
        self.seed_nc_block(4)
        self.trigger(7)
        self.assertFalse(self.register_line(
            "line-path-2", switch_type=types[1],
            idea="Second attempt", evidence_trigger="REVIEW-FIX-690-R7").get("error"))
        self.seed_nc_block(8)
        self.trigger(11)
        self.assertFalse(self.register_line(
            "line-path-3", switch_type=types[2],
            idea="Third attempt", evidence_trigger="REVIEW-FIX-690-R11").get("error"))
        self.assertEqual(3, self.line_state()["line_switch_index"][self.LINE])
        # K1R2 备注 5 (design 5.3 item 15): the target-level watermark is
        # what the line writes must NOT touch — pin a non-zero value first
        # so the assertion below is not vacuous.
        artifact = self.load_artifact()
        artifact["progress_watermark"]["no_result_streak"] = 2
        self.artifact_path().write_text(json.dumps(artifact), encoding="utf-8")
        self.seed_nc_block(12)
        # The trigger entry reconciles the ledger and writes the marker; the
        # EXHAUSTION branch belongs to the REGISTRATION entry (real path).
        self.assertEqual("pending", self.trigger(15)["result"])
        refused = self.register_line("line-path-4")
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, refused["code"], refused)
        self.assertIn("已停放", refused["detail"])
        # The CLI face exits 2 for this refusal (fail-closed: _emit maps a
        # payload carrying ``error`` to exit 2).
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(2, gb._emit(refused))
        state = self.line_state()
        self.assertNotIn(self.LINE, state["line_pending"])
        self.assertIn(self.LINE, state["line_parked"])
        self.assertEqual("REVIEW-FIX-690-R15",
                         state["line_parked"][self.LINE]["handoff"]["trigger_review"])
        artifact = self.load_artifact()
        self.assertEqual("RUNNING", artifact["state"])
        self.assertFalse(artifact["path_state"]["switch_pending"])
        self.assertFalse(artifact["path_state"]["parked"])
        self.assertEqual(0, artifact["path_state"]["consecutive_empty_paths"])
        self.assertEqual(2, artifact["progress_watermark"]["no_result_streak"])
        # K1R 必改 1: a parked line is NOT a stale marker — status must not
        # demand a pending marker the parked state deliberately clears.
        status = self.status()
        self.assertIn("LINE_PARKED:{}".format(self.LINE), status["disclosures"])
        self.assertNotIn("LINE_MARKER_STALE:{}".format(self.LINE),
                         status["disclosures"])
        self.write_new_evd("EVD-886")
        accepted = self.register_line("line-path-4", new_info="EVD-886",
                                      switch_type=types[3],
                                      idea="Fourth attempt after new evidence")
        self.assertFalse(accepted.get("error"), accepted)
        state = self.line_state()
        self.assertEqual(4, state["line_switch_index"][self.LINE])
        self.assertNotIn(self.LINE, state["line_parked"])
        self.assertNotIn(self.LINE, state["line_pending"])

    # ── K1R 必改 2(c): the pass hook FAILS; the next entry repairs ────
    def test_pass_hook_failure_is_repaired_by_the_next_entry(self):
        self.seed_nc_block(0)
        self.trigger(3)
        self.assertFalse(self.register_line(
            "line-path-1", evidence_trigger="REVIEW-FIX-690-R3").get("error"))
        self.seed_reviews((4, "APPROVED_WITH_NOTES"))
        self.seed_reviews(*[(round_n, "NEEDS_CHANGE")
                            for round_n in range(5, 9)])
        # No note_review_accepted call at all: the next trigger entry must
        # archive the old segment, reset the count and refresh the marker.
        outcome = self.trigger(8)
        self.assertEqual("pending", outcome["result"], outcome)
        state = self.line_state()
        self.assertEqual([], state["line_paths"][self.LINE])
        self.assertEqual(1, len(state["line_path_history"][self.LINE]))
        self.assertEqual(0, state["line_switch_index"].get(self.LINE, 0))
        self.assertEqual("REVIEW-FIX-690-R8",
                         state["line_pending"][self.LINE]["trigger_review"])
        accepted = self.register_line("line-path-2",
                                      evidence_trigger="REVIEW-FIX-690-R8")
        self.assertFalse(accepted.get("error"), accepted)
        self.assertEqual(1, self.line_state()["line_switch_index"][self.LINE])

    # ── K1R 必改 3: every unauthorized_resume message names DEC-<n> ───
    def test_unauthorized_messages_name_a_real_decision(self):
        self.patch_artifact(
            state="RUNNING",
            path_state={
                "current_path_id": "path-1",
                "paths": [{"path_id": "path-1", "switch_type": None}],
                "switch_pending": True,
                "pending_switch": {"trigger_id": "t2", "reason": "stagnation"},
                "consecutive_empty_paths": 0, "path_has_accepted": False,
                "last_recovery_revision": 0, "empty_segment_path_ids": [],
            })
        refused = self.ruling(decision="continue")
        self.assertEqual(gb.CODE_UNAUTHORIZED_RESUME, refused["code"], refused)
        self.assertIn("DEC-<n>", refused["detail"])
        self.assertIn("existing user decision", refused["detail"])
        self.patch_artifact(
            state="PARKED",
            path_state={
                "current_path_id": "path-1",
                "paths": [{"path_id": "path-1", "switch_type": None}],
                "parked": True,
                "handoff": {"handoff_id": "h1", "trigger_id": "t1",
                            "accepted_at_park": {}},
                "handoff_history": [], "refusals": 0,
                "refusal_history": [], "round_limit_extensions": [],
                "switch_pending": False, "pending_switch": None,
                "consecutive_empty_paths": 0, "path_has_accepted": False,
                "last_recovery_revision": 0, "empty_segment_path_ids": [],
            })
        refused = self.ruling(decision="continue")
        self.assertEqual(gb.CODE_UNAUTHORIZED_RESUME, refused["code"], refused)
        self.assertIn("DEC-<n>", refused["detail"])
        self.assertIn("existing user decision", refused["detail"])
        self.patch_artifact(state="BLOCKED")
        refused = self.ruling(decision="continue")
        self.assertIn("DEC-<n>", refused["detail"])
        self.assertIn("existing user decision", refused["detail"])
        # K1R2 备注 11: the live CHECKPOINTED override names it too.
        self.patch_artifact(state="CHECKPOINTED")
        refused = self.ruling(decision="continue")
        self.assertEqual(gb.CODE_UNAUTHORIZED_RESUME, refused["code"], refused)
        self.assertIn("DEC-<n>", refused["detail"])
        self.assertIn("existing user decision", refused["detail"])
        # ... and the record face on a BLOCKED goal.
        self.patch_artifact(state="BLOCKED")
        refused = self.record(rounds=1, tokens=100, seconds=10, cost=0.0)
        self.assertEqual(gb.CODE_BLOCKED, refused["code"], refused)
        self.assertIn("DEC-<n>", refused["detail"])
        self.assertIn("existing user decision", refused["detail"])
        # The rollback face (GOVERNANCE_GOAL_BRIDGE=off) checks only a
        # non-empty signature; its message must say exactly that (K1R2
        # 备注 11 / 复审备注 9: no requirement the code does not check).
        with mock_env("GOVERNANCE_GOAL_BRIDGE", "off"):
            refused = self.ruling(decision="continue")
        self.assertEqual(gb.CODE_UNAUTHORIZED_RESUME, refused["code"], refused)
        self.assertIn("非空署名", refused["detail"])
        self.assertNotIn("existing user decision", refused["detail"])
        # K5/A3 (K1R2 备注 7): the text lists the code's ACTUAL accepted set.
        self.assertIn("continue", refused["detail"])
        import argparse
        inner = argparse.ArgumentParser(prog="goal-bridge")
        gb.add_goal_bridge_arguments(inner)
        help_text = inner.format_help()
        self.assertIn("DEC-<n>", help_text)
        self.assertNotIn("--authorized-by <用户>", help_text)

    # ── K1R N-5: the decision row may name the task ref ───────────────
    def test_decision_scope_accepts_the_artifact_task_ref(self):
        self.drive_line_to_park()
        # K1R2 备注 4: no 继续/续跑/恢复 here — the row names the TASK only,
        # so the test would fail if verify_user_decision ignored task_ref.
        self.write_user_decision(dec_id="DEC-940",
                                 content="FIX-690 的审查线再登记")
        accepted = self.register_line("line-path-4", new_info="DEC-940")
        self.assertFalse(accepted.get("error"), accepted)

    # ── K1R2 必改 3 (K-04): a goal without a task_ref has no line face ─
    def test_line_level_registration_requires_the_goal_task_ref(self):
        self.trigger(3)
        artifact = self.load_artifact()
        artifact["task_ref"] = ""
        self.artifact_path().write_text(json.dumps(artifact), encoding="utf-8")
        refused = self.register_line("line-path-1")
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, refused["code"], refused)
        self.assertIn("task_ref", refused["detail"])
        self.assertIn("任务号", refused["detail"])

    # ── K1R N-10: the line key's task part must match task_ref ────────
    def test_line_key_task_part_must_match_the_goal_task_ref(self):
        self.trigger(3)
        refused = gb.record_path_switch(
            "goal-x", path_id="line-path-1", switch_type="narrow-step",
            idea="Narrow attempt",
            stagnation_evidence="trigger_id={0} trigger_review=REVIEW-FIX-690-R3".format(
                self.marker()["trigger_id"]),
            unresolved_findings="Still failing", line_key="FIX-999:G6",
            governance_dir=self.gov)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, refused["code"], refused)
        self.assertIn("task_ref", refused["detail"])

    # ── K1R N-11: the thresholds JSON face ────────────────────────────
    def test_thresholds_json_discloses_the_line_threshold(self):
        import argparse
        import contextlib
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = gb.cmd_goal_bridge(
                argparse.Namespace(action="thresholds", text=False),
                governance_dir=self.gov)
        self.assertEqual(0, code)
        payload = json.loads(buffer.getvalue())
        self.assertEqual(gb.LINE_PARK_AFTER_SWITCHES,
                         payload["line_park_after_switches"])


class LineAttributionTests(GoalBridgeTestCase):
    """K1R 必改 4 — real review-record events attributed to their line.

    The real ledger has three shapes: native binding, record-only with an
    observed unit, and neither.  These tests use the real producer
    (``review_record.write_review_record``) instead of hand-written events.
    """

    TASK = "FIX-690"

    def setUp(self):
        super().setUp()
        from test_review_record import _prepare_review_repository
        _prepare_review_repository(self.tmp)
        from loop_workflow import start
        start(self.tmp, unit_id="unit-native", task=self.TASK,
              goal="Attribute review rounds", tier="inner",
              acceptance="Every real review round counts on its line")
        self.record(rounds=1, tokens=100, seconds=10, cost=0.0)
        self.patch_artifact(task_ref=self.TASK)

    def _register(self, round_n, result="NEEDS_CHANGE", task=None, **kw):
        import review_record
        task = task or self.TASK
        reviewer = kw.pop("reviewer", "Code Reviewer")
        report = self.gov / "report-{0}-{1}.md".format(task, round_n)
        # Canonical declaration line: a scoped approval needs the report's
        # unambiguous verdict (K1R2 gate-pass fixtures are real approvals).
        report.write_text(
            "**审查结论**: **{0}**\n".format(result), encoding="utf-8")
        return review_record.write_review_record(
            task_id=task, round_n=round_n, result=result,
            report_path=str(report), root=self.tmp,
            reviewer=reviewer, require_loop=True, **kw)

    def patch_artifact(self, **fields):
        path = self.gov / "goal-bridge" / "goal-x.json"
        artifact = json.loads(path.read_text(encoding="utf-8"))
        artifact.update(fields)
        path.write_text(json.dumps(artifact), encoding="utf-8")
        return artifact

    def _review_payloads(self):
        import authority_ledger
        return [event["payload"] for event in
                authority_ledger.LedgerWriter(self.gov).events
                if event.get("kind") == "review_recorded"]

    def _runtime_unit(self, unit_id):
        data = json.loads(
            (self.gov / "flow-unit-runtime.json").read_text(encoding="utf-8"))
        return next(unit for unit in data["flow_units"]
                    if unit["flow_unit_id"] == unit_id)

    def seed_observed_event(self, round_n, unit, attempt=None,
                            verdict="NEEDS_CHANGE", task=None):
        """Hand-write an observed review event shape (supplement fixtures).

        The real producer always writes ``attempt``; the two no-conclusion
        cases (attempt above the gate count / attempt missing) can only be
        produced as literal event shapes.
        """
        import authority_ledger
        task = task or self.TASK
        observed = {"unit": unit, "cas_version": 1}
        if attempt is not None:
            observed["attempt"] = attempt
        payload = {
            "review_id": "REVIEW-{0}-R{1}".format(task, round_n),
            "task_id": task, "round": round_n, "verdict": verdict,
            "reviewer": "Code Reviewer", "report_path": "report.md",
            "report_sha256": "0" * 64, "commit": "git:unavailable",
            "worktree": "clean", "bindings": [], "scope": "full",
            "observed_loop": observed,
        }
        authority_ledger.LedgerWriter(
            self.gov, actor="review_record").transact(
                [("review_recorded", payload)])

    def test_real_events_are_attributed_by_binding_or_observed_unit(self):
        native = self._register(0, unit_id="unit-native", gate_id="G6")
        self.assertFalse(native.get("error"), native)
        observed = self._register(1, record_only=True, unit_id="unit-native")
        self.assertFalse(observed.get("error"), observed)
        shapes = [(payload.get("review_id"),
                   bool(payload.get("loop_binding")),
                   bool(payload.get("observed_loop")))
                  for payload in self._review_payloads()]
        self.assertEqual([
            ("REVIEW-FIX-690-R0", True, False),
            ("REVIEW-FIX-690-R1", False, True),
        ], shapes)
        events = gb._review_line_events(self.gov, self.TASK, "G6")
        self.assertEqual(["REVIEW-FIX-690-R0", "REVIEW-FIX-690-R1"],
                         [event["review_id"] for event in events])
        window = gb.review_path_window(self.TASK, "G6",
                                       governance_dir=self.gov)
        self.assertTrue(window["ok"], window)
        self.assertEqual(2, window["nc"])
        coverage = gb.line_review_coverage(self.gov, self.TASK)
        self.assertTrue(coverage["available"], coverage)
        self.assertEqual(0, coverage["unattributed_rounds"])
        self.assertEqual(["FIX-690:G6"], coverage["lines"])

    def test_rounds_without_any_loop_are_disclosed_as_unattributed(self):
        self.assertFalse(self._register(0, unit_id="unit-native",
                                        gate_id="G6").get("error"))
        # Two units for the task: a unit-less observation has no observed
        # loop either — the "neither" shape from the real ledger.
        from loop_workflow import start
        start(self.tmp, unit_id="unit-second", task=self.TASK,
              goal="Second unit", tier="inner",
              acceptance="A second unit exists for the task")
        unassigned = self._register(1, record_only=True)
        self.assertFalse(unassigned.get("error"), unassigned)
        shapes = [(payload.get("review_id"),
                   bool(payload.get("loop_binding")),
                   bool(payload.get("observed_loop")))
                  for payload in self._review_payloads()]
        self.assertEqual([
            ("REVIEW-FIX-690-R0", True, False),
            ("REVIEW-FIX-690-R1", False, False),
        ], shapes)
        coverage = gb.line_review_coverage(self.gov, self.TASK)
        self.assertTrue(coverage["available"], coverage)
        self.assertEqual(1, coverage["attributed_rounds"])
        self.assertEqual(1, coverage["unattributed_rounds"])
        self.assertEqual(["FIX-690:G6"], coverage["lines"])
        # The unattributed round is disclosed, never silently counted.
        events = gb._review_line_events(self.gov, self.TASK, "G6")
        self.assertEqual(["REVIEW-FIX-690-R0"],
                         [event["review_id"] for event in events])
        status = self.status()
        self.assertEqual(1,
                         status["line_review"]["coverage"]["unattributed_rounds"])
        self.assertIn("LINE_ROUNDS_UNATTRIBUTED:1", status["disclosures"])

    def test_runtime_unreadable_with_observed_unit_is_no_conclusion(self):
        registered = self._register(0, record_only=True,
                                    unit_id="unit-native")
        self.assertFalse(registered.get("error"), registered)
        (self.gov / "flow-unit-runtime.json").write_text(
            "{not json", encoding="utf-8")
        window = gb.review_path_window(self.TASK, "G6",
                                       governance_dir=self.gov)
        self.assertFalse(window["ok"], window)
        self.assertEqual("no_conclusion", window["result"])

    # ── K1R2 必改 2 (K-05): the observed round keeps its own gate ─────
    def test_observed_round_keeps_the_gate_it_observed_after_the_unit_advances(self):
        """K-05: gate attribution uses the observed attempt, not today's gate.

        The unit really passes G5 -> G7 -> G8 through the real gate
        consumption; the observed G5 round must stay on FIX-690:G5 and the
        three NEEDS_CHANGE rounds on FIX-690:G8 must not be pushed to the
        limit by it.
        """
        from loop_workflow import start
        # A release-path middle unit: G5 -> G7 -> G8, where G8 has no rework
        # target, so NEEDS_CHANGE rounds really stay on that gate.
        start(self.tmp, unit_id="unit-middle", task=self.TASK, tier="middle",
              goal="Observe a middle gate",
              acceptance="The middle gate line is observed",
              release_version="0.1.0", release_reviewer="Release Reviewer")
        observed = self._register(0, record_only=True, unit_id="unit-middle")
        self.assertFalse(observed.get("error"), observed)
        first_pass = self._register(
            1, result="APPROVED", unit_id="unit-middle", gate_id="G5",
            reviewer="Design Reviewer")
        self.assertFalse(first_pass.get("error"), first_pass)
        self.assertEqual("advance",
                         (first_pass.get("wiring") or {}).get("decision"),
                         first_pass.get("wiring"))
        self.assertEqual("G7",
                         self._runtime_unit("unit-middle")["gate_state"]["gate_id"])
        second_pass = self._register(
            2, result="APPROVED", unit_id="unit-middle", gate_id="G7",
            reviewer="Test Reviewer")
        self.assertFalse(second_pass.get("error"), second_pass)
        self.assertEqual("G8",
                         self._runtime_unit("unit-middle")["gate_state"]["gate_id"])
        for round_n in (3, 4, 5):
            registered = self._register(
                round_n, unit_id="unit-middle", gate_id="G8",
                reviewer="Release Reviewer")
            self.assertFalse(registered.get("error"), registered)
        old_line = gb._review_line_events(self.gov, self.TASK, "G5")
        self.assertEqual(["REVIEW-FIX-690-R0", "REVIEW-FIX-690-R1"],
                         [event["review_id"] for event in old_line])
        new_line = gb._review_line_events(self.gov, self.TASK, "G8")
        self.assertEqual(["REVIEW-FIX-690-R3", "REVIEW-FIX-690-R4",
                          "REVIEW-FIX-690-R5"],
                         [event["review_id"] for event in new_line])
        window = gb.review_path_window(self.TASK, "G8",
                                       governance_dir=self.gov)
        self.assertTrue(window["ok"], window)
        self.assertEqual(3, window["nc"], window)
        self.assertIsNone(window["latest_limit"], window)
        artifact = self.load_artifact()
        self.assertNotIn("FIX-690:G8",
                         artifact["path_state"].get("line_pending") or {})

    def test_observed_round_attempt_beyond_the_gate_history_is_no_conclusion(self):
        registered = self._register(0, record_only=True,
                                    unit_id="unit-native")
        self.assertFalse(registered.get("error"), registered)
        self.seed_observed_event(1, "unit-native", attempt=5)
        window = gb.review_path_window(self.TASK, "G6",
                                       governance_dir=self.gov)
        self.assertFalse(window["ok"], window)
        self.assertEqual("no_conclusion", window["result"])
        reconciled = gb.reconcile_line_markers(
            self.load_artifact(), "FIX-690:G6", governance_dir=self.gov,
            write=False)
        self.assertFalse(reconciled["ok"], reconciled)
        self.assertEqual("no_conclusion", reconciled["result"])
        refused = gb.record_path_switch(
            "goal-x", path_id="line-path-1", switch_type="narrow-step",
            idea="Narrow attempt",
            stagnation_evidence="trigger_id=t0 trigger_review=REVIEW-FIX-690-R0",
            unresolved_findings="Still failing", line_key="FIX-690:G6",
            governance_dir=self.gov)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, refused["code"], refused)
        self.assertIn("没有结论", refused["detail"])
        self.assertIn("attempt=5", refused["detail"])
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(2, gb._emit(refused))

    def test_observed_round_without_an_attempt_is_no_conclusion(self):
        registered = self._register(0, record_only=True,
                                    unit_id="unit-native")
        self.assertFalse(registered.get("error"), registered)
        self.seed_observed_event(1, "unit-native", attempt=None)
        window = gb.review_path_window(self.TASK, "G6",
                                       governance_dir=self.gov)
        self.assertFalse(window["ok"], window)
        self.assertEqual("no_conclusion", window["result"])
        self.assertIn("attempt is missing", window.get("detail", ""))
        reconciled = gb.reconcile_line_markers(
            self.load_artifact(), "FIX-690:G6", governance_dir=self.gov,
            write=False)
        self.assertFalse(reconciled["ok"], reconciled)
        self.assertEqual("no_conclusion", reconciled["result"])
        refused = gb.record_path_switch(
            "goal-x", path_id="line-path-1", switch_type="narrow-step",
            idea="Narrow attempt",
            stagnation_evidence="trigger_id=t0 trigger_review=REVIEW-FIX-690-R0",
            unresolved_findings="Still failing", line_key="FIX-690:G6",
            governance_dir=self.gov)
        self.assertEqual(gb.CODE_SCHEMA_VIOLATION, refused["code"], refused)
        self.assertIn("没有结论", refused["detail"])
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(2, gb._emit(refused))

    # ── K5/A3 (K-06, K1R2 备注 1-3): attribution scope and reasons ─────
    def test_observed_unit_missing_from_the_runtime_is_unattributed(self):
        """K-06: that event's own shape is "neither", never a stop point.

        The unit is simply not in today's runtime ledger (a deleted or
        foreign unit); the round belongs to no line and is disclosed as
        unattributed WITH its reason.  Treating it as "no conclusion"
        (K1R2) would have stopped every registration on one such event.
        """
        self.assertFalse(self._register(0, unit_id="unit-native",
                                        gate_id="G6").get("error"))
        self.seed_observed_event(1, "unit-ghost")
        window = gb.review_path_window(self.TASK, "G6",
                                       governance_dir=self.gov)
        self.assertTrue(window["ok"], window)
        self.assertEqual(1, window["nc"], window)
        coverage = gb.line_review_coverage(self.gov, self.TASK)
        self.assertTrue(coverage["available"], coverage)
        self.assertEqual(1, coverage["unattributed_rounds"])
        self.assertTrue(any("not in the loop runtime" in reason
                            for reason in coverage["unattributed_reasons"]),
                        coverage)
        status = self.status()
        self.assertIn("LINE_ROUNDS_UNATTRIBUTED:1", status["disclosures"])
        # K5S N-11: the text face lists the reasons, not only the count.
        text = gb.render_status_text(status)
        self.assertIn("unattributed_reason=", text)
        for reason in coverage["unattributed_reasons"]:
            self.assertIn(reason, text)

    def test_no_conclusion_is_scoped_to_the_affected_task(self):
        """K1R2 备注 2: one bad event no longer poisons every task's line."""
        other = "FIX-699"
        from loop_workflow import start
        start(self.tmp, unit_id="unit-other", task=other,
              goal="A second task's line", tier="inner",
              acceptance="The other task's review rounds count")
        self.assertFalse(self._register(0, task=other,
                                        unit_id="unit-other",
                                        gate_id="G6").get("error"))
        self.assertFalse(self._register(1, unit_id="unit-native",
                                        gate_id="G6").get("error"))
        self.seed_observed_event(2, "unit-native", attempt=9)
        bad = gb.review_path_window(self.TASK, "G6",
                                    governance_dir=self.gov)
        self.assertFalse(bad["ok"], bad)
        self.assertIn("attempt=9", bad.get("detail", ""))
        good = gb.review_path_window(other, "G6", governance_dir=self.gov)
        self.assertTrue(good["ok"], good)
        self.assertEqual(1, good["nc"], good)
        self.assertFalse(gb.line_review_coverage(self.gov, self.TASK)
                        ["available"])
        self.assertTrue(gb.line_review_coverage(self.gov, other)
                        ["available"])

    def test_no_conclusion_detail_names_the_actual_reason(self):
        """K1R2 备注 3: the prefix states the real cause, not the ledger."""
        self.assertFalse(self._register(0, unit_id="unit-native",
                                        gate_id="G6").get("error"))
        self.seed_observed_event(1, "unit-native", attempt=5)
        window = gb.review_path_window(self.TASK, "G6",
                                       governance_dir=self.gov)
        self.assertFalse(window["ok"], window)
        self.assertIn("attempt=5", window["detail"])
        self.assertNotIn("review ledger unreadable", window["detail"])

    def test_runtime_unreadable_detail_names_the_runtime(self):
        registered = self._register(0, record_only=True,
                                    unit_id="unit-native")
        self.assertFalse(registered.get("error"), registered)
        (self.gov / "flow-unit-runtime.json").write_text(
            "{not json", encoding="utf-8")
        window = gb.review_path_window(self.TASK, "G6",
                                       governance_dir=self.gov)
        self.assertFalse(window["ok"], window)
        self.assertIn("loop runtime", window["detail"])
        self.assertNotIn("review ledger unreadable", window["detail"])


if __name__ == "__main__":
    unittest.main()
