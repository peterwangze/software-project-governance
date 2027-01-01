"""Normal host commands preserve the user's acceptance from intake through independent exit."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
INFRA = _HERE.parent
for _path in (str(_HERE), str(INFRA)):
    if _path not in sys.path:
        sys.path.insert(0, _path)
from git_env import clean_git_env  # noqa: E402

from delivery_acceptance import CONTRACT, RECEIPT, evaluate_delivery_acceptance
from loop_workflow import accept_delivery, release_issues
from review_record import write_review_record


class OutcomeWorkflowTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / ".governance").mkdir()
        self.labels = {"open": "Reopen the export", "total": "Reconcile every exported row"}
        self.file("product.txt", "invoice 19.99")
        self.file("trial.txt", "Compared the screen total against reopening the exported file.")
        self.contract = {"schema_version": 1, "goal_id": "invoice", "release_version": "1.2.0",
                         "artifact": "product.txt", "entrypoint": "invoice export",
                         "producer": "developer", "verifier": "Customer QA", "authority": "customer", "criteria": self.labels}
        self.contract_hash = self.write_json(CONTRACT, self.contract)
        self.receipt = dict(schema_version=1, contract_sha256=self.contract_hash,
                            artifact_sha256=self.sha("product.txt"), entrypoint="invoice export",
                            verifier="Customer QA", results={})

    def cli(self, *args, ok=True):
        proc = subprocess.run([sys.executable, "-X", "utf8", str(INFRA / "verify_workflow.py"),
                               "--project-root", str(self.root), *args], cwd=self.root,
                              env=clean_git_env(extra={"GIT_CONFIG_COUNT": "0"}),
                              capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(ok, proc.returncode == 0, f"exit {proc.returncode}\n{proc.stdout}{proc.stderr}")
        return json.loads(proc.stdout)

    def file(self, name, text):
        (self.root / name).write_bytes(text.encode("utf-8"))
        return self.sha(name)

    def sha(self, name):
        return hashlib.sha256((self.root / name).read_bytes()).hexdigest()

    def write_json(self, name, data):
        return self.file(name, json.dumps(data))

    def start(self, *extra):
        return self.cli("loop", "start", "--unit", "invoice", "--intent", "Audit the invoice total",
                        "--goal", "Deliver the invoice", "--acceptance", "Use the complete invoice export",
                        "--tier", "middle", "--gate", "G9", "--product-goal", "invoice", *extra)

    def status(self, uid="invoice", **kwargs):
        return self.cli("loop", "status", "--unit", uid, "--json", **kwargs)

    def learn(self, uid="invoice", candidate="product.txt", criterion="total", ok=True, replace=False):
        return self.cli("loop", "learn", "--unit", uid, "--id", "rows-v2" if replace else "rows", "--kind", "decision",
                        "--observation", "First-row export missed the second amount", "--action", "Export all rows",
                        "--validation", "Reopen the export and add both rows", "--evidence", "trial.txt",
                        "--candidate", candidate, "--criterion", criterion, *(("--supersedes", "rows") if replace else ()), ok=ok)

    def observation(self, criterion, status, text):
        name = criterion + ".log"
        self.receipt["results"][criterion] = dict(status=status, evidence=name,
                                                  evidence_sha256=self.file(name, text))
        self.receipt["artifact_sha256"] = self.sha("product.txt")
        self.write_json(RECEIPT, self.receipt)

    def test_scope_rework_product_and_fresh_process(self):
        self.start()
        self.learn()
        self.cli("loop", "start", "--unit", "format", "--parent", "invoice", "--criterion", "open", "--candidate", "trial.txt",
                 "--goal", "Check file opens", "--acceptance", "Print filename", "--tier", "inner",
                 "--check-command", json.dumps([sys.executable, "-c", "print('opens')", "trial.txt"]), "--expect-output", "opens")
        self.assertEqual(self.status("format")["root_contract"]["intent"], "Audit the invoice total")
        self.cli("loop", "verify", "--unit", "format")
        self.assertEqual(self.status()["learning"][0]["revalidation"]["status"], "pending")
        self.observation("open", "PASS", "Reopened via invoice export")
        self.cli("loop", "accept", "--unit", "invoice", ok=False)
        self.observation("total", "FAIL", "15.00 was exported")
        self.cli("loop", "accept", "--unit", "invoice", ok=False)
        self.assertEqual(self.status()["learning"][0]["revalidation"]["status"], "failed")
        self.file("product.txt", "invoice repaired 19.99")
        self.observation("total", "PASS", "Reopened the same invoice; sum equals 19.99")
        self.cli("loop", "accept", "--unit", "invoice", ok=False)
        self.learn(replace=True)
        self.cli("loop", "accept", "--unit", "invoice")
        completed = self.status()
        proof = completed["learning"][-1]["revalidation"]
        self.assertEqual((completed["runtime_status"], proof["status"]), ("completed", "passed"))
        self.assertTrue((self.root / ".governance" / proof["evidence_ref"]).is_file())
        bootstrap = self.cli("governance-bootstrap", "--format", "json")
        self.assertTrue(any(u["flow_unit_id"] == "invoice" and u["root_contract"]["criteria"]
                            for u in bootstrap["loops"]["units"]))
        self.file("product.txt", "wrong delivery candidate")
        self.assertEqual(self.status(ok=False)["learning"][0]["revalidation"]["status"], "stale")

    def test_windows_gbk_help_exposes_normal_intake_and_recovery(self):
        env = clean_git_env(extra={"PYTHONIOENCODING": "gbk:strict", "PYTHONUTF8": "0"})
        for args, expected in (([], "goal-bridge"), (["loop"], "recheck"), (["loop", "start"], "--criteria")):
            proc = subprocess.run([sys.executable, str(INFRA / "verify_workflow.py"), *args, "--help"],
                                  env=env, capture_output=True, timeout=30)
            self.assertEqual(0, proc.returncode, proc.stderr.decode("gbk", errors="replace"))
            self.assertIn(expected, proc.stdout.decode("gbk"))

    def test_registered_intent_and_acceptance_cannot_be_replaced(self):
        self.cli("change-triage", "--task", "FIX-901", "--title", "Repair export", "--priority", "P1",
                 "--files", "product.txt", "--acceptance", "Reconcile all rows", "--demand-source", "user-named",
                 "--demand-basis", "User asked to audit the invoice")
        args = ("loop", "start", "--unit", "other", "--task", "FIX-901", "--tier", "inner", "--goal", "Format title")
        for alternative in (("--acceptance", "Title exists"), ("--intent", "Only the title matters")):
            self.cli(*args, *alternative, ok=False)
        self.assertEqual(self.status("FIX-901")["root_contract"]["acceptance"], "Reconcile all rows")

    def test_completed_product_rechecks_counterevidence_and_registered_revision(self):
        self.start()
        for key in self.labels:
            self.observation(key, "PASS", "Original sample ran " + key)
        self.cli("loop", "accept", "--unit", "invoice")
        event = dict(id="refund", kind="counterevidence", unit="invoice", base_revision=0,
                     actor="reporting customer", reason="Refund row disappears when reopened",
                     criteria={"total": self.labels["total"]})
        first = self.write_json("reported.json", event)
        self.cli("loop", "revise", "--unit", "invoice", "--evidence", "reported.json")
        self.assertNotEqual(self.status()["runtime_status"], "completed")
        self.assertFalse(evaluate_delivery_acceptance(self.root, goal_id="invoice")["pass"])
        self.receipt["revisions"] = [first]
        self.write_json(RECEIPT, self.receipt)
        self.cli("loop", "accept", "--unit", "invoice", ok=False)
        self.observation("total", "PASS", "Replayed reported refund row in the invoice")
        self.cli("loop", "accept", "--unit", "invoice")
        event.update(id="require-tax", kind="authorization", base_revision=1, actor="customer",
                     reason="Customer added the tax display to the order", criteria={"tax": "See tax after reopening"},
                     response=dict(message_id="support/4501", source="response.txt",
                                   sha256=self.file("response.txt", "Please include tax in the reopened invoice."),
                                   quote="Please include tax in the reopened invoice."))
        second = self.write_json("approved.json", event)
        self.cli("loop", "revise", "--unit", "invoice", "--evidence", "approved.json", ok=False)
        self.file(".governance/decision-log.md", f"| DEC-001 | 2026-11-22 | customer | Approved {second} | Verified user request |\n")
        self.cli("loop", "revise", "--unit", "invoice", "--evidence", "approved.json", "--decision", "DEC-001")
        basis = self.status()["root_contract"]
        self.assertEqual((basis["revision"], basis["original_criteria"], basis["intent"]),
                         (2, self.labels, "Audit the invoice total"))
        self.receipt["revisions"].append(second)
        self.observation("tax", "PASS", "Verified customer tax in reopened receipt")
        self.cli("loop", "accept", "--unit", "invoice")
        self.assertTrue(evaluate_delivery_acceptance(self.root, release_version="1.2.0")["pass"])

    def test_legacy_unit_status_projects_the_unspecified_authority(self):
        self.cli("loop", "start", "--unit", "memo", "--tier", "middle",
                 "--goal", "Track the memo", "--acceptance", "The memo total is observed")
        runtime = self.root / ".governance/flow-unit-runtime.json"
        state = json.loads(runtime.read_text(encoding="utf-8"))
        unit = next(u for u in state["flow_units"] if u["flow_unit_id"] == "memo")
        unit["root_contract"].pop("authority", None)  # the pre-FIX-679 recorded shape
        runtime.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        before = runtime.read_bytes()
        contract = self.status("memo")["root_contract"]
        self.assertEqual(contract["authority"], "未指定")
        self.assertEqual(runtime.read_bytes(), before)  # projection never rewrites the record

    def test_unspecified_authority_refuses_acceptance_changes_but_accepts_counterevidence(self):
        self.cli("loop", "start", "--unit", "memo", "--tier", "middle",
                 "--goal", "Track the memo", "--acceptance", "The memo total is observed")
        observation = dict(id="observed", kind="counterevidence", unit="memo", base_revision=0,
                           actor="reporter", reason="The total disagreed after reopening",
                           criteria={"acceptance": "The memo total is observed"})
        self.write_json("observed.json", observation)
        allowed = self.cli("loop", "revise", "--unit", "memo", "--evidence", "observed.json")
        self.assertEqual((allowed["kind"], allowed["base_revision"]), ("counterevidence", 0))

        quote = "Please change the acceptance to include tax."
        self.file("reply.txt", quote)
        change = dict(id="change", kind="authorization", unit="memo", base_revision=1,
                      actor="someone", reason="Add tax to the acceptance",
                      criteria={"acceptance": "The memo total includes tax"},
                      response=dict(message_id="m-1", source="reply.txt",
                                    sha256=self.sha("reply.txt"), quote=quote))
        self.write_json("change.json", change)
        refused = self.cli("loop", "revise", "--unit", "memo", "--evidence", "change.json",
                           "--decision", "DEC-001", ok=False)
        self.assertEqual(refused["details"]["cause_key"], "authority_unspecified")
        self.assertIn(
            "this unit was admitted without a designated authority; record the user's decision and "
            "re-intake with --authority <name>, or revise only counterevidence under the original acceptance",
            refused["error"])
        self.assertIn("loop start --unit", refused["remedy"])
        self.assertIn("--authority <person>", refused["remedy"])
        self.assertIn("loop revise --unit memo --evidence", refused["remedy"])
        # FIX-694: the third exit carries technical linkage without user authorization.
        for text in (refused["error"], refused["remedy"]):
            self.assertIn("技术联动", text)
            self.assertIn("技术决定", text)
            self.assertIn("独立复核", text)
            self.assertIn("下一次状态迁移", text)
            self.assertIn("governance_id:", text)
            self.assertIn("决定记录本身即为留痕", text)
            self.assertIn("core/lifecycle.md:45", text)
            self.assertIn("另建获授权单元", text)
            self.assertNotIn("随时", text)
        # The refusal left the frozen acceptance untouched.
        self.assertEqual(self.status("memo")["root_contract"]["revision"], 1)

    def test_the_unissued_technical_revision_kind_is_refused(self):
        self.cli("loop", "start", "--unit", "memo", "--tier", "middle",
                 "--goal", "Track the memo", "--acceptance", "The memo total is observed")
        # Minimal shape: only the unissued kind makes the CLI refuse this event;
        # test_audit175_k5_admission_rule.py keeps the extra-field shape.
        event = dict(id="technical", kind="technical", unit="memo", base_revision=0,
                     actor="coordinator", reason="Link one more file",
                     criteria={"acceptance": "The memo total is observed"})
        self.write_json("technical.json", event)
        refused = self.cli("loop", "revise", "--unit", "memo", "--evidence", "technical.json", ok=False)
        self.assertIn("revision needs a scoped original statement", refused["error"])
        self.assertEqual(self.status("memo")["root_contract"]["revision"], 0)

    def test_designated_authority_mismatch_keeps_the_original_refusal(self):
        self.start()  # product contract names "customer" as the revision authority
        quote = "Please include tax in the reopened invoice."
        self.file("reply.txt", quote)
        change = dict(id="change", kind="authorization", unit="invoice", base_revision=0,
                      actor="intruder", reason="Add tax to the acceptance",
                      criteria={"tax": "See tax after reopening"},
                      response=dict(message_id="m-1", source="reply.txt",
                                    sha256=self.sha("reply.txt"), quote=quote))
        self.write_json("change.json", change)
        refused = self.cli("loop", "revise", "--unit", "invoice", "--evidence", "change.json",
                           "--decision", "DEC-001", ok=False)
        self.assertIn("only the originally designated authority can authorize the revision",
                      refused["error"])
        self.assertNotEqual(refused["details"].get("cause_key"), "authority_unspecified")

    def test_padded_unspecified_authority_is_refused_like_the_exact_marker(self):
        self.cli("loop", "start", "--unit", "memo", "--tier", "middle",
                 "--goal", "Track the memo", "--acceptance", "The memo total is observed",
                 "--authority", " 未指定 ")
        self.assertEqual(self.status("memo")["root_contract"]["authority"], "未指定")
        quote = "Please change the acceptance to include tax."
        self.file("reply.txt", quote)
        change = dict(id="change", kind="authorization", unit="memo", base_revision=0,
                      actor="someone", reason="Add tax to the acceptance",
                      criteria={"acceptance": "The memo total includes tax"},
                      response=dict(message_id="m-1", source="reply.txt",
                                    sha256=self.sha("reply.txt"), quote=quote))
        self.write_json("change.json", change)
        refused = self.cli("loop", "revise", "--unit", "memo", "--evidence", "change.json",
                           "--decision", "DEC-001", ok=False)
        self.assertEqual(refused["details"]["cause_key"], "authority_unspecified")
        self.assertIn("this unit was admitted without a designated authority", refused["error"])

    def test_padded_named_authority_matches_the_trimmed_actor(self):
        self.cli("loop", "start", "--unit", "memo", "--tier", "middle",
                 "--goal", "Track the memo", "--acceptance", "The memo total is observed",
                 "--authority", " Alice ")
        self.assertEqual(self.status("memo")["root_contract"]["authority"], "Alice")
        quote = "Please change the acceptance to include tax."
        self.file("reply.txt", quote)
        change = dict(id="change", kind="authorization", unit="memo", base_revision=0,
                      actor="Alice", reason="Add tax to the acceptance",
                      criteria={"acceptance": "The memo total includes tax"},
                      response=dict(message_id="m-1", source="reply.txt",
                                    sha256=self.sha("reply.txt"), quote=quote))
        self.write_json("change.json", change)
        refused = self.cli("loop", "revise", "--unit", "memo", "--evidence", "change.json",
                           "--decision", "DEC-001", ok=False)
        self.assertNotIn("only the originally designated authority", refused["error"])
        self.assertNotEqual(refused["details"].get("cause_key"), "authority_unspecified")

    def test_help_and_lifecycle_document_the_unspecified_authority(self):
        phrase = "授权人可未指定；未指定时不能改验收标准"
        for command in (("loop", "start"), ("loop", "revise"), ("change-triage",)):
            with self.subTest(command=command):
                proc = subprocess.run(
                    [sys.executable, "-X", "utf8", str(INFRA / "verify_workflow.py"),
                     *command, "--help"],
                    capture_output=True, text=True, encoding="utf-8", timeout=60)
                self.assertEqual(0, proc.returncode, proc.stderr)
                self.assertIn(phrase, proc.stdout)
        document = (INFRA.parent / "core" / "lifecycle.md").read_text(encoding="utf-8")
        self.assertIn(phrase, document)

    def _record_invoice_review(self, *, versioned):
        self.start(*(("--release-version", "1.2.0") if versioned else ()))
        for key in self.labels:
            self.observation(key, "PASS", "Signed product trial " + key)
        if versioned:
            self.cli("loop", "accept", "--unit", "invoice", ok=False)
        self.file("review.md", "Fixture product inspection of candidate 1.2.0.\n**审查结论**: **APPROVED**\n")
        record = self.cli("review-record", "--task", "invoice", "--unit", "invoice", "--gate", "G9",
                          "--round", "0", "--result", "APPROVED", "--report", "review.md",
                          "--reviewer", "Release Reviewer")
        self.assertTrue(record["wiring"]["wired"], record)

    def test_release_still_requires_independent_release_reviewer(self):
        self._record_invoice_review(versioned=True)
        self.assertEqual([], release_issues(self.root, "invoice", "1.2.0"))
        self.file("product.txt", "swapped after reviewer exit")
        self.assertTrue(release_issues(self.root, "invoice", "1.2.0"))
        before = self._governance_files()
        self.cli("loop", "recheck", "--unit", "invoice", ok=False)
        self.assertEqual(self._governance_files(), before)

    def test_recheck_refuses_missing_runtime_version_on_a_versioned_review(self):
        self._record_invoice_review(versioned=True)
        self.file("product.txt", "product acceptance is stale")
        state = self.root / ".governance/flow-unit-runtime.json"
        original = state.read_bytes()
        for missing in (("release_version",), ("release_version", "release_reviewer")):
            with self.subTest(missing=missing):
                payload = json.loads(original)
                for field in missing:
                    del payload["flow_units"][0][field]
                self.write_json(".governance/flow-unit-runtime.json", payload)
                before = self._governance_files()
                refused = self.cli("loop", "recheck", "--unit", "invoice", ok=False)
                self.assertIn("release binding", refused["error"])
                self.assertEqual(self._governance_files(), before)

    def test_recheck_accepts_stale_ordinary_delivery_with_a_nonversioned_review(self):
        self._record_invoice_review(versioned=False)
        self.file("product.txt", "product acceptance is stale")
        historical = self._pinned_unit()["gate_history"]
        reopened = self.cli("loop", "recheck", "--unit", "invoice")
        self.assertEqual(reopened["runtime_status"], "dormant")
        self.assertEqual(reopened["gate_history"], historical)
        self.assertNotIn("release_review_sha256", reopened["recheck"])

    def _governance_files(self):
        return {path.relative_to(self.root): path.read_bytes()
                for path in (self.root / ".governance").rglob("*") if path.is_file()}

    def _git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True,
                              env=clean_git_env(extra={"GIT_CONFIG_COUNT": "0"}),
                              capture_output=True, encoding="utf-8", timeout=30).stdout

    def _start_pin_review(self, *, release=True, git_snapshot=True, **review):
        self.file("manifest.json", '{"state":"candidate"}')
        self.file("retained.txt", "Pinned unchanged fixture")
        if git_snapshot:
            self._git("init", "--quiet")
            self._git("config", "user.name", "Fixture Developer")
            self._git("config", "user.email", "developer@example.invalid")
            self._git("config", "core.filemode", "false")
            self._git("add", "manifest.json", "retained.txt")
            self._git("commit", "--quiet", "-m", "Candidate")
        args = ["loop", "start", "--unit", "REL-656", "--tier", "middle", "--gate", "G9",
                "--goal", "Check the delivery tree", "--acceptance", "Verify exact file bindings"]
        if release:
            args += ["--release-version", "1.2.0"]
        self.cli(*args)
        return self._review_pin(0, git_snapshot=git_snapshot, **review)

    def _pin_review_args(self, round_n, *, bind_files=("manifest.json", "retained.txt"),
                         git_snapshot=True, tree=None, delta=False):
        report = f"pin-review-{round_n}.md"
        if tree is None and git_snapshot:
            tree = self._git("rev-parse", "HEAD^{tree}").strip()
        self.file(report, f"Fixture review of candidate 1.2.0.\nTree: {tree}\n**审查结论**: **APPROVED**\n")
        args = ["review-record", "--task", "REL-656", "--unit", "REL-656", "--gate", "G9",
                "--round", str(round_n), "--result", "APPROVED", "--report", report,
                "--reviewer", "Release Reviewer"]
        if tree:
            args += ["--bind-tree", tree]
        if delta:
            args += ["--scope", "delta", "--delta-base", "pin-review-0.md"]
        else:
            # P11 (FEAT-153 / D7): review-record now defaults round >= 2 to
            # delta, while the release-recheck contract requires a NEW FULL
            # review. Request full explicitly here so round 1/2 fixtures keep
            # the contract's full-review semantics; delta=True still exercises
            # the rejection path (test_release_recheck_rejects_delta_signoff).
            args += ["--scope", "full"]
        for name in bind_files:
            args += ["--bind-file", name]
        return args

    def _review_pin(self, round_n, **review):
        return Path(self.cli(*self._pin_review_args(round_n, **review))["review_file"])

    def _prepare_release_recheck(self):
        self._start_pin_review()
        self.file("manifest.json", '{"state":"formal"}')
        self._git("add", "manifest.json")
        self._git("commit", "--quiet", "-m", "Formal edition")
        self.cli("loop", "recheck", "--unit", "REL-656")

    def _assert_bad_release_review_refused(self, error, **review):
        args = self._pin_review_args(1, **review)
        before = self._governance_files()
        refused = self.cli(*args, ok=False)
        self.assertIn(error, refused["error"])
        self.assertEqual(self._governance_files(), before)
        self.assertEqual(self._pinned_unit()["gate_state"]["status"], "pending")

    def _rereview_request(self):
        tree = self._git("rev-parse", "HEAD^{tree}").strip()
        self._pin_review_args(1, tree=tree)
        return dict(task_id="REL-656", unit_id="REL-656", gate_id="G9", round_n=1, result="APPROVED",
                    reviewer="Release Reviewer", report_path="pin-review-1.md", root=self.root,
                    require_loop=True, bind_tree=tree, bind_files=("manifest.json", "retained.txt"))

    def test_recheck_review_candidate_refusal_at_admission_has_no_writes_and_retries(self):
        from unittest.mock import patch
        from loop_workflow import loop_admission

        self._prepare_release_recheck()
        request = self._rereview_request()
        before = self._governance_files()
        evaluate = loop_admission.evaluate_wip_budget
        evaluated = []

        def candidate_changes_at_admission(*args, **kwargs):
            result = evaluate(*args, **kwargs)
            if kwargs.get("unit_id") == "REL-656" and not evaluated:
                self.assertTrue(result.admitted)
                evaluated.append(result.admitted)
                self.file("candidate-extra.txt", "Another staged fixture outside the original pins")
                self._git("add", "candidate-extra.txt")
            return result

        with patch.object(loop_admission, "evaluate_wip_budget", side_effect=candidate_changes_at_admission):
            refusal = write_review_record(**request)
        self.assertEqual(evaluated, [True])
        self.assertEqual(refusal.get("code"), "loop_gate_pending", refusal)
        self.assertIn("current Git candidate tree", refusal["error"])
        self.assertEqual(self._governance_files(), before)
        self.assertEqual(self._pinned_unit()["runtime_status"], "dormant")
        self.assertEqual(self._pinned_unit()["gate_state"]["status"], "pending")

        self._git("rm", "--cached", "--", "candidate-extra.txt")
        repaired = write_review_record(**request)
        self.assertTrue(repaired.get("wiring", {}).get("wired"), repaired)
        self.assertEqual([], release_issues(self.root, "REL-656", "1.2.0"))
        after = self._governance_files()
        self.assertTrue(write_review_record(**request)["wiring"]["replayed"])
        self.assertEqual(self._governance_files(), after)

    def test_recheck_review_recovers_a_durable_registration_before_consumption(self):
        from unittest.mock import patch
        import loop_workflow

        self._prepare_release_recheck()
        request = self._rereview_request()
        pending = self._pinned_unit()
        with patch.object(loop_workflow, "_gate_review_locked", side_effect=OSError("interrupt after registration")):
            interrupted = write_review_record(**request)
        self.assertEqual(interrupted.get("code"), "loop_gate_pending", interrupted)
        self.assertTrue(interrupted["transactions"], interrupted)
        self.assertEqual(self._pinned_unit(), pending)
        registered = self._governance_files()
        self.assertFalse(write_review_record(**request)["wiring"]["wired"])
        self.assertEqual(self._governance_files(), registered)
        args = ("loop", "gate", "--unit", "REL-656", "--gate", "G9", "--review", "REVIEW-REL-656-R1")
        self.file("candidate-extra.txt", "Staged after the durable review")
        self._git("add", "candidate-extra.txt")
        refused = self.cli(*args, ok=False)
        self.assertIn("current Git candidate tree", refused["error"])
        self.assertEqual(self._governance_files(), registered)
        self._git("rm", "--cached", "--", "candidate-extra.txt")
        self.assertEqual(self.cli(*args)["decision"], "exit")
        completed = self._governance_files()
        self.assertTrue(self.cli(*args)["replayed"])
        self.assertEqual(self._governance_files(), completed)
        self.assertEqual([], release_issues(self.root, "REL-656", "1.2.0"))

    # ── REL-113 B3: FIX-660 whole-tree drift; FIX-661 shared next action ──

    def _commit_outside_reviewed_pins(self):
        """Advance the branch with a path the original review did not bind."""
        self.file("outside-pins.txt", "Committed outside the reviewed pins")
        self._git("add", "outside-pins.txt")
        self._git("commit", "--quiet", "-m", "Commit outside the reviewed pins")

    def test_fix660_release_recheck_reopens_on_a_commit_outside_the_pinned_scope(self):
        self._prepare_release_recheck()
        self._review_pin(1)
        self.assertEqual([], release_issues(self.root, "REL-656", "1.2.0"))
        signed = self._pinned_unit()
        signoff = self.root / ".governance" / "review-REL-656-R1.md"
        signoff_bytes = signoff.read_bytes()

        self._commit_outside_reviewed_pins()
        self.assertTrue(release_issues(self.root, "REL-656", "1.2.0"),
                        "the release check must keep refusing a tree outside the signed pins")

        reopened = self.cli("loop", "recheck", "--unit", "REL-656")
        self.assertEqual(reopened["runtime_status"], "dormant", reopened)
        self.assertEqual(reopened["gate_history"], signed["gate_history"])
        self.assertEqual(signoff.read_bytes(), signoff_bytes)
        self.assertEqual(len(reopened["recheck"]["release_review_sha256"]), 64, reopened["recheck"])

        self.assertTrue(release_issues(self.root, "REL-656", "1.2.0"),
                        "an unconsumed recheck still refuses the release")
        self._review_pin(2)
        self.assertEqual([], release_issues(self.root, "REL-656", "1.2.0"),
                         "a new full review of the current tree restores the release")

    def test_fix660_release_recheck_stays_current_without_tree_drift(self):
        self._prepare_release_recheck()
        self._review_pin(1)
        before = self._governance_files()
        refused = self.cli("loop", "recheck", "--unit", "REL-656", ok=False)
        self.assertIn("still current", refused["error"])
        self.assertEqual(self._governance_files(), before)

    def test_fix660_unverified_tree_comparison_keeps_the_unit_closed(self):
        import loop_alignment

        self._prepare_release_recheck()
        self._review_pin(1)
        self._commit_outside_reviewed_pins()
        before = self._governance_files()
        original = loop_alignment._git_checked

        def failing_comparison(root, *argv, **kwargs):
            if argv and argv[0] == "diff-index":
                return ("ok", 128, "", "fatal: simulated comparison failure")
            return original(root, *argv, **kwargs)

        with patch.object(loop_alignment, "_git_checked", side_effect=failing_comparison):
            with self.assertRaises(ValueError) as raised:
                loop_alignment.recheck(self.root, "REL-656")
        self.assertIn("cannot be verified", str(raised.exception))
        self.assertEqual(self._governance_files(), before)
        self.assertEqual(self._pinned_unit()["runtime_status"], "completed")

    def test_fix660_missing_receipt_tree_falls_back_to_commit_tree(self):
        # R0 carries no `- snapshot_tree:` line; the drift comparison must fall
        # back to `git rev-parse <commit>^{tree}` and still reopen (N01).
        self._start_pin_review(tree="")
        record = (self.root / ".governance" / "review-REL-656-R0.md").read_text(encoding="utf-8")
        self.assertNotIn("- snapshot_tree:", record)
        signed = self._pinned_unit()
        self._commit_outside_reviewed_pins()
        reopened = self.cli("loop", "recheck", "--unit", "REL-656")
        self.assertEqual(reopened["runtime_status"], "dormant", reopened)
        self.assertEqual(reopened["gate_history"], signed["gate_history"])
        self.assertEqual(len(reopened["recheck"]["release_review_sha256"]), 64)
        self._review_pin(1)
        self.assertEqual([], release_issues(self.root, "REL-656", "1.2.0"))

    def test_fix660_unversioned_recheck_does_not_use_whole_tree_drift(self):
        # The second drift class is versioned-G9 only (risk stop condition).
        self._start_pin_review(release=False)
        self._commit_outside_reviewed_pins()
        before = self._governance_files()
        refused = self.cli("loop", "recheck", "--unit", "REL-656", ok=False)
        self.assertIn("still current", refused["error"])
        self.assertEqual(self._governance_files(), before)
        self.assertNotIn("release_review_sha256", self._pinned_unit().get("recheck") or {})
        self.assertEqual(self._pinned_unit()["runtime_status"], "completed")


    def _leave_registered_recheck_open(self):
        """Admit a versioned G9 recheck, then refuse the candidate at the final gate."""
        import loop_workflow
        from cli_diagnostics import Refusal

        self._prepare_release_recheck()
        self._interrupted_registration(self._rereview_request())
        with self._stage_extra_candidate_before_final_gate():
            with self.assertRaises(Refusal) as raised:
                loop_workflow.gate_review(self.root, "REL-656", "G9", "REVIEW-REL-656-R1")
        self.assertEqual(raised.exception.details.get("cause_key"), "candidate_mismatch")
        self._git("rm", "--cached", "--", "candidate-extra.txt")
        return raised.exception

    def test_fix661_status_full_text_survives_a_task_lock_prefix(self):
        import loop_workflow
        from cli_diagnostics import Refusal
        from governance_readers import release_review_next_action

        refused = self._leave_registered_recheck_open()
        self.write_json(".governance/agent-locks.json", {
            "active_tasks": {"OTHER-1": {"spawned_at": "2026-12-13T00:00:00Z",
                                        "coordinator_session": "fixture", "target_files": []}},
            "file_locks": {}})
        expected = release_review_next_action(self.root, self._pinned_unit())[0]
        self.assertIsNotNone(expected)
        status = self.cli("loop", "status", "--unit", "REL-656", "--json")
        self.assertEqual(status["next_action"], expected, status)
        self.assertNotIn("agent-locks-acquire", status["next_action"])
        self.assertIn("agent-locks-acquire", status.get("next_action_note", ""))

        # A retry refusal reaches the gate envelope from the active (already
        # admitted) unit, not only from the dormant registration path.
        with self._stage_extra_candidate_before_final_gate():
            with self.assertRaises(Refusal) as raised:
                loop_workflow.gate_review(self.root, "REL-656", "G9", "REVIEW-REL-656-R1")
        self.assertEqual(raised.exception.remedy, status["next_action"])
        self._git("rm", "--cached", "--", "candidate-extra.txt")

    def test_fix661_recovery_replacement_never_replaces_the_registered_action(self):
        import governance_readers
        import loop_revalidation

        self._leave_registered_recheck_open()
        expected = governance_readers.release_review_next_action(self.root, self._pinned_unit())[0]
        with patch.object(loop_revalidation, "recovery",
                          return_value=({}, "PRODUCT GAP: recheck every criterion from scratch")):
            view = governance_readers.loop_state(self.root)
        unit = next(u for u in view["units"] if u["flow_unit_id"] == "REL-656")
        self.assertEqual(unit["next_action"], expected)
        self.assertEqual(unit["next_action_note"], "PRODUCT GAP: recheck every criterion from scratch")

    def test_fix661_consumed_review_keeps_the_exact_original_action(self):
        from governance_readers import _active_unit_action, release_review_next_action

        self._prepare_release_recheck()
        unit = self._pinned_unit()
        self.assertEqual(release_review_next_action(self.root, unit), (None, None))
        self.assertEqual(_active_unit_action(unit, None, self.root),
                         "Obtain independent release review and authorization for 1.2.0.")

    def test_fix661_unreadable_ledger_keeps_the_exact_original_action(self):
        from governance_readers import _active_unit_action, release_review_next_action
        from checks import loop_receipts

        self._prepare_release_recheck()
        unit = self._pinned_unit()
        with patch.object(loop_receipts, "checked_review_ledger", side_effect=ValueError("corrupt ledger")):
            self.assertEqual(release_review_next_action(self.root, unit), (None, None))
            self.assertEqual(_active_unit_action(unit, None, self.root),
                             "Obtain independent release review and authorization for 1.2.0.")

    def test_fix661_gate_refusal_and_status_share_the_registered_review_action(self):
        import loop_workflow
        from cli_diagnostics import Refusal

        self._prepare_release_recheck()
        self._interrupted_registration(self._rereview_request())
        events_before = self._events()
        with self._stage_extra_candidate_before_final_gate():
            with self.assertRaises(Refusal) as raised:
                loop_workflow.gate_review(self.root, "REL-656", "G9", "REVIEW-REL-656-R1")
        refused = raised.exception
        self.assertEqual(refused.details.get("cause_key"), "candidate_mismatch", refused.details)
        self._assert_refusal_left_no_lock()
        self._assert_no_consumption_events(events_before)

        status = self.cli("loop", "status", "--unit", "REL-656", "--json")
        self.assertEqual(status["next_action"], refused.remedy)
        self.assertIn("loop gate --unit REL-656 --gate G9 --review REVIEW-REL-656-R1",
                      status["next_action"])
        self.assertIn("do not register a new release review", status["next_action"])
        self.assertNotIn("Obtain independent release review", status["next_action"])

        self._git("rm", "--cached", "--", "candidate-extra.txt")
        consumed = self.cli("loop", "gate", "--unit", "REL-656", "--gate", "G9",
                            "--review", "REVIEW-REL-656-R1")
        self.assertEqual(consumed["decision"], "exit", consumed)
        completed = self.cli("loop", "status", "--unit", "REL-656", "--json")
        self.assertNotIn("REVIEW-REL-656-R1", completed["next_action"])

    def test_fix661_helper_stays_silent_without_an_unconsumed_registration(self):
        from governance_readers import release_review_next_action

        self._prepare_release_recheck()
        unit = self._pinned_unit()
        self.assertEqual(release_review_next_action(self.root, unit), (None, None))

    def test_fix661_assert_open_keeps_the_legacy_one_argument_call(self):
        from loop_workflow import _assert_open

        closed = {"flow_unit_id": "closed", "runtime_status": "completed",
                  "gate_state": {"gate_id": "G9", "status": "passed"}}
        with self.assertRaises(ValueError) as raised:
            _assert_open(closed)
        self.assertIn("follow its next_action", raised.exception.remedy)

    def _stage_extra_candidate_before_final_gate(self):
        """Stage an extra file after admission, before the final gate CAS (the R3 window).

        ``loop_workflow.process_gate_result`` runs only as the final gate commit of a
        native review, so patching it is the exact window the third review blocked on:
        the candidate may drift after the durable admission and before the final CAS.
        """
        return self._stage_shape_before_final_gate(
            lambda: (self.file("candidate-extra.txt", "Staged after admission, before the final gate CAS"),
                     self._git("add", "candidate-extra.txt")))

    def _stage_shape_before_final_gate(self, apply_shape):
        """Apply an index shape mid-flight, right before the final gate commit."""
        import loop_workflow
        from unittest.mock import patch

        original = loop_workflow.process_gate_result
        staged = []

        def apply_and_delegate(*args, **kwargs):
            if not staged:
                staged.append(True)
                apply_shape()
            return original(*args, **kwargs)

        return patch.object(loop_workflow, "process_gate_result", side_effect=apply_and_delegate)

    def _events(self):
        log = self.root / ".governance" / "loop-event-log.jsonl"
        if not log.is_file():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def _assert_no_consumption_events(self, events_before):
        new_events = self._events()[len(events_before):]
        self.assertEqual(1, sum(e["event_type"] == "wip_admit" for e in new_events), new_events)
        self.assertEqual([], [e for e in new_events if e["event_type"] in ("gate_result", "loop_exit")], new_events)

    def _assert_refusal_left_no_lock(self):
        self.assertFalse((self.root / ".git" / "index.lock").exists())

    def test_release_recheck_candidate_staged_after_admission_cannot_be_consumed(self):
        self._prepare_release_recheck()
        request = self._rereview_request()
        pending = self._pinned_unit()
        events_before = self._events()
        with self._stage_extra_candidate_before_final_gate():
            refusal = write_review_record(**request)
        self.assertEqual(refusal.get("code"), "loop_gate_pending", refusal)
        self.assertEqual(refusal["details"].get("cause_key"), "candidate_mismatch", refusal)
        unit = self._pinned_unit()
        self.assertEqual((unit["runtime_status"], unit["loop_state"]["agent_phase"],
                          unit["gate_state"]["status"], unit["gate_state"]["gate_id"]),
                         ("active", "reflect", "pending", "G9"), unit["loop_state"])
        self.assertEqual(unit["gate_history"], pending["gate_history"])
        self.assertEqual(unit["gate_state"]["evidence_refs"], pending["gate_state"]["evidence_refs"])
        self._assert_no_consumption_events(events_before)
        self.assertTrue(release_issues(self.root, "REL-656", "1.2.0"))
        self._assert_refusal_left_no_lock()
        replayed = write_review_record(**request)
        self.assertFalse(replayed["wiring"]["wired"], replayed)
        # N11: entry A must also prove the recovery path, not only the refusal.
        self._git("rm", "--cached", "--", "candidate-extra.txt")
        consumed = self.cli("loop", "gate", "--unit", "REL-656", "--gate", "G9",
                             "--review", "REVIEW-REL-656-R1")
        self.assertEqual(consumed["decision"], "exit", consumed)
        self.assertEqual([], release_issues(self.root, "REL-656", "1.2.0"))

    def test_release_recheck_gate_consumption_rechecks_the_candidate_and_recovers_once(self):
        import loop_workflow
        from unittest.mock import patch

        self._prepare_release_recheck()
        request = self._rereview_request()
        with patch.object(loop_workflow, "_gate_review_locked", side_effect=OSError("interrupt after registration")):
            interrupted = write_review_record(**request)
        self.assertEqual(interrupted.get("code"), "loop_gate_pending", interrupted)
        pending = self._pinned_unit()
        registered = self._governance_files()
        self.assertFalse(write_review_record(**request)["wiring"]["wired"])
        self.assertEqual(self._governance_files(), registered)

        events_before = self._events()
        with self._stage_extra_candidate_before_final_gate():
            with self.assertRaises(ValueError) as raised:
                loop_workflow.gate_review(self.root, "REL-656", "G9", "REVIEW-REL-656-R1")
        self.assertIn("candidate", str(raised.exception))
        self.assertEqual(raised.exception.details.get("cause_key"), "candidate_mismatch")
        unit = self._pinned_unit()
        self.assertEqual((unit["runtime_status"], unit["gate_state"]["status"]), ("active", "pending"))
        self.assertEqual(unit["gate_history"], pending["gate_history"])
        self._assert_no_consumption_events(events_before)
        self.assertTrue(release_issues(self.root, "REL-656", "1.2.0"))
        self._assert_refusal_left_no_lock()
        wip_admits_after_refusal = sum(e["event_type"] == "wip_admit" for e in self._events())

        self._git("rm", "--cached", "--", "candidate-extra.txt")
        consumed = self.cli("loop", "gate", "--unit", "REL-656", "--gate", "G9", "--review", "REVIEW-REL-656-R1")
        self.assertEqual(consumed["decision"], "exit", consumed)
        completed = self._pinned_unit()
        self.assertEqual(len(completed["gate_history"]), len(pending["gate_history"]) + 1)
        self.assertEqual(wip_admits_after_refusal, sum(e["event_type"] == "wip_admit" for e in self._events()),
                         "the retry consumes the same attempt without a second admission")
        self.assertEqual([], release_issues(self.root, "REL-656", "1.2.0"))
        files = self._governance_files()
        replay = self.cli("loop", "gate", "--unit", "REL-656", "--gate", "G9", "--review", "REVIEW-REL-656-R1")
        self.assertTrue(replay["replayed"])
        self.assertEqual(self._governance_files(), files)

    def test_competing_registration_consumes_the_attempt_once(self):
        self._prepare_release_recheck()
        request = self._rereview_request()
        self._interrupted_registration(request)

        # The drifted tree wins the attempt: register R2 against the current
        # (drifted) candidate and consume it.
        self.file("candidate-extra.txt", "Staged after admission, before the final gate CAS")
        self._git("add", "candidate-extra.txt")
        drifted_tree = self._git("write-tree").strip()
        self._review_pin(2, tree=drifted_tree)
        unit = self._pinned_unit()
        self.assertEqual(len(unit["gate_history"]), 2)
        self.assertEqual(unit["gate_history"][-1]["evidence_ref"], "review-REL-656-R2.md")
        self.assertEqual([], release_issues(self.root, "REL-656", "1.2.0"))
        self._assert_refusal_left_no_lock()

        # Restoring the reviewed candidate cannot resurrect the superseded R1:
        # the attempt is consumed and consumed_by points at R2.
        self._git("rm", "--cached", "--", "candidate-extra.txt")
        before = self._governance_files()
        refused = self.cli("loop", "gate", "--unit", "REL-656", "--gate", "G9",
                           "--review", "REVIEW-REL-656-R1", ok=False)
        self.assertEqual(refused.get("code"), "loop_gate_pending", refused)
        self.assertEqual(refused["details"].get("consumed_by"), "review-REL-656-R2.md", refused)
        self.assertEqual(self._governance_files(), before)
        self._assert_refusal_left_no_lock()

    def test_guard_stays_out_of_ordinary_unversioned_g9(self):
        import loop_alignment

        calls = []
        real = loop_alignment.release_candidate_guard

        def recorded(*args, **kwargs):
            calls.append(args)
            return real(*args, **kwargs)

        with patch.object(loop_alignment, "release_candidate_guard", side_effect=recorded):
            self._start_pin_review(release=False)
        self.assertEqual(calls, [], "an ordinary unversioned G9 must not build the guard")
        self._assert_refusal_left_no_lock()

    def test_refused_registration_never_reaches_the_guard_or_the_index(self):
        import loop_alignment

        calls = []
        real = loop_alignment.release_candidate_guard

        def recorded(*args, **kwargs):
            calls.append(args)
            return real(*args, **kwargs)

        self._prepare_release_recheck()
        with patch.object(loop_alignment, "release_candidate_guard", side_effect=recorded):
            self._assert_bad_release_review_refused("current Git candidate tree", git_snapshot=False)
        self.assertEqual(calls, [], "a refused registration never reaches the guard")
        self._assert_refusal_left_no_lock()

    def test_consumed_review_replays_without_touching_a_foreign_lock(self):
        import loop_alignment

        calls = []
        real = loop_alignment.release_candidate_guard

        def recorded(*args, **kwargs):
            calls.append(args)
            return real(*args, **kwargs)

        self._start_pin_review()
        foreign = self.root / ".git" / "index.lock"
        foreign.write_bytes(b"some other git process lock")
        try:
            with patch.object(loop_alignment, "release_candidate_guard", side_effect=recorded):
                replay = self.cli("loop", "gate", "--unit", "REL-656", "--gate", "G9",
                                  "--review", "REVIEW-REL-656-R0")
            self.assertTrue(replay["replayed"], replay)
        finally:
            foreign.unlink()
        self.assertEqual(calls, [], "a consumed-review replay must not touch the index")
        self.assertEqual(self._pinned_unit()["gate_history"][-1]["decision"], "exit")

    # ── FIX-656 v6 S5: platform conflicts, exit semantics, real layouts ──

    def _interrupted_registration(self, request):
        import loop_workflow
        from review_record import write_review_record

        with patch.object(loop_workflow, "_gate_review_locked", side_effect=OSError("interrupt after registration")):
            interrupted = write_review_record(**request)
        self.assertEqual(interrupted.get("code"), "loop_gate_pending", interrupted)
        return interrupted

    def _gate_cli_refusal(self, cause_key, *, expect_no_lock=True):
        args = ("loop", "gate", "--unit", "REL-656", "--gate", "G9", "--review", "REVIEW-REL-656-R1")
        refused = self.cli(*args, ok=False)
        self.assertEqual(refused.get("details", {}).get("cause_key"), cause_key, refused)
        if expect_no_lock:
            self._assert_refusal_left_no_lock()
        return refused

    def _stdin_git(self, *args, stdin_text=None):
        return subprocess.run(["git", *args], cwd=self.root, check=True, input=stdin_text,
                              capture_output=True, encoding="utf-8", timeout=30,
                              env=clean_git_env(extra={"GIT_CONFIG_COUNT": "0"})).stdout.strip()

    def _use_root(self, new_root):
        original = self.root
        self.root = Path(new_root)
        self.addCleanup(lambda: setattr(self, "root", original))

    def _isolated_clone_with_linked_worktree(self):
        """An isolated clone hosting a main worktree and a linked worktree (V5.3/V5.9)."""
        seed = Path(tempfile.mkdtemp(prefix="v6-seed-")) / "seed"
        env = clean_git_env(extra={"GIT_CONFIG_COUNT": "0"})

        def sgit(*args, cwd):
            subprocess.run(["git", *args], cwd=cwd, check=True, env=env,
                           capture_output=True, encoding="utf-8", timeout=30)

        seed.mkdir(parents=True)
        sgit("init", "--quiet", ".", cwd=seed)
        sgit("config", "user.name", "Fixture Developer", cwd=seed)
        sgit("config", "user.email", "developer@example.invalid", cwd=seed)
        (seed / "manifest.json").write_text('{"state":"candidate"}', encoding="utf-8")
        (seed / "retained.txt").write_text("Pinned unchanged fixture", encoding="utf-8")
        sgit("add", "manifest.json", "retained.txt", cwd=seed)
        sgit("commit", "--quiet", "-m", "seed candidate", cwd=seed)
        clone = Path(tempfile.mkdtemp(prefix="v6-clone-main-")) / "main"
        sgit("clone", "--quiet", str(seed), str(clone), cwd=seed)
        sgit("config", "user.name", "Fixture Developer", cwd=clone)
        sgit("config", "user.email", "developer@example.invalid", cwd=clone)
        linked = Path(tempfile.mkdtemp(prefix="v6-clone-wt-")) / "wt"
        sgit("worktree", "add", "--quiet", str(linked), "HEAD", cwd=clone)
        return clone, linked

    def _orphan_index_lock(self):
        """Create the index lock in a child process, then hard-kill it (V5.1)."""
        lock = self.root / ".git" / "index.lock"
        with subprocess.Popen(
            [sys.executable, "-c",
             "import os, sys, time\n"
             "fd = os.open(sys.argv[1], os.O_CREAT | os.O_EXCL | os.O_WRONLY)\n"
             "os.write(fd, b'killed while holding\\n')\n"
             "print('locked', flush=True)\n"
             "time.sleep(60)\n",
             str(lock)], stdout=subprocess.PIPE, cwd=self.root) as holder:
            self.assertIn("locked", holder.stdout.readline().decode())
            holder.kill()
        return lock

    def test_orphan_index_lock_refuses_consumption_until_authorized_cleanup(self):
        self._prepare_release_recheck()
        self._interrupted_registration(self._rereview_request())
        pending = self._pinned_unit()
        lock = self._orphan_index_lock()
        self.assertTrue(lock.exists())
        blocked = subprocess.run(["git", "add", "manifest.json"], cwd=self.root,
                                 env=clean_git_env(), capture_output=True,
                                 encoding="utf-8", timeout=30)
        self.assertNotEqual(0, blocked.returncode)
        self.assertIn("index.lock", blocked.stderr)
        refused = self._gate_cli_refusal("index_busy", expect_no_lock=False)
        self.assertIn("locked at", refused["error"])
        unit = self._pinned_unit()
        self.assertEqual((unit["runtime_status"], unit["gate_state"]["status"]), ("active", "pending"))
        self.assertEqual(unit["gate_history"], pending["gate_history"])
        # Authorized cleanup steps 4-5: the operator deletes the orphan, one rerun consumes.
        lock.unlink()
        self.assertEqual(self.cli("loop", "gate", "--unit", "REL-656", "--gate", "G9",
                                  "--review", "REVIEW-REL-656-R1")["decision"], "exit")
        self.assertEqual(len(self._pinned_unit()["gate_history"]), len(pending["gate_history"]) + 1)

    def test_git_hook_temporary_index_context_is_refused(self):
        self._prepare_release_recheck()
        self._interrupted_registration(self._rereview_request())
        pending = self._pinned_unit()
        temp_index = Path(tempfile.mkdtemp(prefix="v6-hook-index-")) / "index"
        temp_index.write_bytes(b"")
        env = clean_git_env(extra={"GIT_INDEX_FILE": str(temp_index)})
        # A hook-style temporary index whose CONTENT equals the reviewed tree, so
        # only the guard's identity criterion (not the pre-check tree comparison)
        # can catch the redirect.
        tree = self._git("rev-parse", "HEAD^{tree}").strip()
        read_tree = subprocess.run(["git", "read-tree", tree], cwd=self.root, env=env,
                                   capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(0, read_tree.returncode, read_tree.stderr)
        args = [sys.executable, "-X", "utf8", str(INFRA / "verify_workflow.py"),
                "--project-root", str(self.root),
                "loop", "gate", "--unit", "REL-656", "--gate", "G9", "--review", "REVIEW-REL-656-R1"]
        proc = subprocess.run(args, cwd=self.root, env=env, capture_output=True, encoding="utf-8", timeout=60)
        self.assertNotEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["details"]["cause_key"], "identity_unknown", payload)
        self.assertEqual(sorted(p.name for p in temp_index.parent.glob("*.lock")), [],
                         "the temporary hook index must gain no lock file")
        unit = self._pinned_unit()
        self.assertEqual((unit["runtime_status"], unit["gate_state"]["status"]), ("active", "pending"))
        self.assertEqual(unit["gate_history"], pending["gate_history"])
        self._assert_refusal_left_no_lock()

    def test_linked_worktree_governance_root_locks_only_its_own_index(self):
        import loop_alignment
        from loop_alignment import INDEX_LOCK_MAGIC
        from loop_workflow import release_issues
        from review_record import write_review_record

        clone, linked = self._isolated_clone_with_linked_worktree()
        self._use_root(linked)
        (self.root / ".governance").mkdir()
        self.file("manifest.json", '{"state":"candidate"}')
        self.file("retained.txt", "Pinned unchanged fixture")
        self.write_json(CONTRACT, self.contract)
        self.cli("loop", "start", "--unit", "REL-656", "--tier", "middle", "--gate", "G9",
                 "--goal", "Check the delivery tree", "--acceptance", "Verify exact file bindings",
                 "--release-version", "1.2.0")
        self._review_pin(0)
        self.file("manifest.json", '{"state":"formal"}')
        self._git("add", "manifest.json")
        self._git("commit", "--quiet", "-m", "Formal edition")
        self.cli("loop", "recheck", "--unit", "REL-656")
        request = self._rereview_request()
        self._interrupted_registration(request)

        held = {}
        original_acquire = loop_alignment._GuardIndexLock.acquire
        original_close = loop_alignment._GuardIndexLock.close

        def acquire_recorder(lock_self):
            result = original_acquire(lock_self)
            held["lock_path"] = str(lock_self.lock_path)
            held["marker"] = lock_self.lock_path.read_text(encoding="utf-8")
            # While the guard holds the linked worktree's index, the main worktree stays writable.
            (clone / "probe.txt").write_text("main worktree write", encoding="utf-8")
            add = subprocess.run(["git", "add", "probe.txt"], cwd=clone,
                                 env=clean_git_env(), capture_output=True,
                                 encoding="utf-8", timeout=30)
            held["main_add_exit"] = add.returncode
            return result

        def close_recorder(lock_self):
            held["lock_gone_after_close"] = not lock_self.lock_path.exists()
            return original_close(lock_self)

        with patch.object(loop_alignment._GuardIndexLock, "acquire", acquire_recorder), \
                patch.object(loop_alignment._GuardIndexLock, "close", close_recorder):
            replayed = write_review_record(**request)
            self.assertFalse(replayed["wiring"]["wired"], replayed)
            import loop_workflow
            wired = loop_workflow.gate_review(self.root, "REL-656", "G9", "REVIEW-REL-656-R1")
        self.assertEqual(wired["decision"], "exit", wired)
        lock_parts = Path(held["lock_path"]).parts
        self.assertIn("worktrees", lock_parts, held)
        self.assertEqual("index.lock", lock_parts[-1], held)
        self.assertIn(INDEX_LOCK_MAGIC, held["marker"])
        self.assertEqual(0, held["main_add_exit"],
                         "the main worktree's git add must succeed while the guard holds the linked index")
        self.assertTrue(held["lock_gone_after_close"])
        self.assertEqual([], release_issues(self.root, "REL-656", "1.2.0"))

    def test_reviewing_a_linked_worktree_tree_from_the_main_root_is_refused(self):
        from loop_workflow import release_issues
        from review_record import write_review_record

        clone, linked = self._isolated_clone_with_linked_worktree()
        self._use_root(clone)
        (self.root / ".governance").mkdir()
        self.write_json(CONTRACT, self.contract)
        self.cli("loop", "start", "--unit", "REL-656", "--tier", "middle", "--gate", "G9",
                 "--goal", "Check the delivery tree", "--acceptance", "Verify exact file bindings",
                 "--release-version", "1.2.0")
        self._review_pin(0)
        self.file("manifest.json", '{"state":"formal"}')
        self._git("add", "manifest.json")
        self._git("commit", "--quiet", "-m", "Formal edition")
        self.cli("loop", "recheck", "--unit", "REL-656")

        # The linked worktree stages its own candidate; signing that tree from
        # the main root must be refused (the main index is the candidate).
        branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=clone, check=True,
                                env=clean_git_env(),
                                capture_output=True, encoding="utf-8", timeout=30).stdout.strip()
        subprocess.run(["git", "checkout", "--detach", branch], cwd=linked, check=True,
                       env=clean_git_env(),
                       capture_output=True, encoding="utf-8", timeout=30)
        (linked / "linked-extra.txt").write_text("staged only in the linked worktree", encoding="utf-8")
        subprocess.run(["git", "add", "linked-extra.txt"], cwd=linked, check=True,
                       env=clean_git_env(), capture_output=True, encoding="utf-8", timeout=30)
        linked_tree = subprocess.run(["git", "write-tree"], cwd=linked, check=True,
                                     env=clean_git_env(), capture_output=True,
                                     encoding="utf-8", timeout=30).stdout.strip()
        report = "pin-review-1.md"
        self.file(report, f"Fixture review of candidate 1.2.0.\nTree: {linked_tree}\n**审查结论**: **APPROVED**\n")
        args = ["review-record", "--task", "REL-656", "--unit", "REL-656", "--gate", "G9",
                "--round", "1", "--result", "APPROVED", "--report", report,
                "--reviewer", "Release Reviewer", "--bind-tree", linked_tree,
                "--bind-file", "manifest.json", "--bind-file", "retained.txt"]
        before = self._governance_files()
        refused = self.cli(*args, ok=False)
        self.assertIn("current Git candidate tree", refused["error"])
        self.assertEqual(self._governance_files(), before)
        self._assert_refusal_left_no_lock()

        # The correct tree (the main root's own index) registers and consumes.
        request = self._rereview_request()
        self._interrupted_registration(request)
        self.assertEqual(self.cli("loop", "gate", "--unit", "REL-656", "--gate", "G9",
                                  "--review", "REVIEW-REL-656-R1")["decision"], "exit")
        self.assertEqual([], release_issues(self.root, "REL-656", "1.2.0"))

    def test_cleanup_retry_recovers_a_transient_unlink_failure(self):
        import loop_alignment
        import loop_workflow

        self._prepare_release_recheck()
        self._interrupted_registration(self._rereview_request())
        lock_path = self.root / ".git" / "index.lock"
        real_unlink = os.unlink

        def flaky_unlink(path, *args, **kwargs):
            if str(path) == str(lock_path):
                flaky_unlink.calls += 1
                if flaky_unlink.calls == 1:
                    raise PermissionError(5, "access denied", str(path))
            return real_unlink(path, *args, **kwargs)

        flaky_unlink.calls = 0
        with patch.object(loop_alignment.os, "unlink", flaky_unlink):
            wired = loop_workflow.gate_review(self.root, "REL-656", "G9", "REVIEW-REL-656-R1")
        self.assertEqual(wired["decision"], "exit", wired)
        self.assertGreaterEqual(flaky_unlink.calls, 2, "the release retries the unlink with backoff")
        self.assertFalse(lock_path.exists())
        self.assertEqual(len(self._pinned_unit()["gate_history"]), 2)

    def test_permanent_cleanup_failure_discloses_the_committed_state(self):
        import loop_alignment
        import loop_workflow

        self._prepare_release_recheck()
        self._interrupted_registration(self._rereview_request())
        lock_path = self.root / ".git" / "index.lock"
        real_unlink = os.unlink

        def denying_unlink(path, *args, **kwargs):
            if str(path) == str(lock_path):
                raise PermissionError(5, "access denied", str(path))
            return real_unlink(path, *args, **kwargs)

        with patch.object(loop_alignment.os, "unlink", denying_unlink):
            with self.assertRaises(ValueError) as raised:
                loop_workflow.gate_review(self.root, "REL-656", "G9", "REVIEW-REL-656-R1")
        details = raised.exception.details
        self.assertTrue(details["state_committed"], details)
        self.assertIn("cleanup", details["cleanup_warning"])
        self.assertIn("index.lock", details["cleanup_warning"])
        self.assertEqual(len(self._pinned_unit()["gate_history"]), 2,
                         "the consumption stays committed when only the lock cleanup failed")
        lock_path.unlink()  # authorized cleanup leaves the fixture clean
        self.assertTrue(self.cli("loop", "gate", "--unit", "REL-656", "--gate", "G9",
                                 "--review", "REVIEW-REL-656-R1")["replayed"])

    def _marker_count(self, marker):
        return len(marker.read_text(encoding="utf-8").splitlines()) if marker.exists() else 0

    def test_lock_hold_triggers_no_filters_hooks_or_fsmonitor(self):
        import loop_alignment

        self._start_pin_review()
        marker = self.root / "marker.log"
        script = self.root / "marker_hook.py"
        script.write_text(
            "import sys\n"
            "mode = sys.argv[2] if len(sys.argv) > 2 else ''\n"
            "data = sys.stdin.buffer.read() if mode in ('clean', 'smudge', 'reference-transaction') else b''\n"
            "with open(sys.argv[1], 'a', encoding='utf-8') as fh:\n"
            "    fh.write('invoked ' + ' '.join(sys.argv[2:]) + '\\n')\n"
            "sys.stdout.buffer.write(data)\n",
            encoding="utf-8")
        python = f'"{sys.executable}"'
        self.file("filtered.txt", "filter me")
        self._git("config", "filter.marker.clean", f'{python} "{script}" "{marker}" clean')
        self._git("config", "filter.marker.smudge", f'{python} "{script}" "{marker}" smudge')
        self.file(".gitattributes", "*.txt filter=marker")
        self._git("add", "filtered.txt", ".gitattributes")
        self._git("commit", "--quiet", "-m", "marker filter")
        self._git("config", "core.fsmonitor", f'{python} "{script}" "{marker}" fsmonitor')
        hook = self.root / ".git" / "hooks" / "reference-transaction"
        hook.write_text(f'#!/bin/sh\n{python} "{script}" "{marker}" reference-transaction "$@"\n',
                        encoding="utf-8")
        os.chmod(hook, 0o755)

        self.file("manifest.json", '{"state":"formal"}')
        self._git("add", "manifest.json")
        self._git("commit", "--quiet", "-m", "Formal edition")
        self.cli("loop", "recheck", "--unit", "REL-656")
        self._interrupted_registration(self._rereview_request())
        counts = {}
        original_acquire = loop_alignment._GuardIndexLock.acquire
        original_close = loop_alignment._GuardIndexLock.close

        def counted_acquire(lock_self):
            counts["before"] = self._marker_count(marker)
            result = original_acquire(lock_self)
            counts["at_acquire"] = self._marker_count(marker)
            return result

        def counted_close(lock_self):
            result = original_close(lock_self)
            counts["after"] = self._marker_count(marker)
            return result

        with patch.object(loop_alignment._GuardIndexLock, "acquire", counted_acquire), \
                patch.object(loop_alignment._GuardIndexLock, "close", counted_close):
            import loop_workflow
            wired = loop_workflow.gate_review(self.root, "REL-656", "G9", "REVIEW-REL-656-R1")
        self.assertEqual(wired["decision"], "exit", wired)
        self.assertEqual(counts["at_acquire"], counts["before"], counts)
        added_lines = []
        if marker.exists():
            added_lines = marker.read_text(encoding="utf-8").splitlines()[counts["before"]:counts["after"]]
        self.assertEqual(counts["after"], counts["before"],
                         f"the held segment must not invoke clean filters, fsmonitor or reference hooks; "
                         f"marker delta: {added_lines}; counts: {counts}")
        self.assertEqual([], release_issues(self.root, "REL-656", "1.2.0"))

    def test_split_index_still_matches(self):
        import loop_workflow

        self._prepare_release_recheck()
        self._interrupted_registration(self._rereview_request())
        self._git("update-index", "--split-index")
        wired = loop_workflow.gate_review(self.root, "REL-656", "G9", "REVIEW-REL-656-R1")
        self.assertEqual(wired["decision"], "exit", wired)
        self.assertEqual([], release_issues(self.root, "REL-656", "1.2.0"))
        self._git("update-index", "--no-split-index")

    def test_sparse_index_still_matches(self):
        import loop_workflow

        self._prepare_release_recheck()
        self._interrupted_registration(self._rereview_request())
        self._git("sparse-checkout", "init", "--cone")
        self._git("config", "index.sparse", "true")
        self.assertEqual("true", self._git("config", "--get", "index.sparse").strip())
        wired = loop_workflow.gate_review(self.root, "REL-656", "G9", "REVIEW-REL-656-R1")
        self.assertEqual(wired["decision"], "exit", wired)
        self.assertEqual([], release_issues(self.root, "REL-656", "1.2.0"))
        self._git("config", "index.sparse", "false")

    def _assert_shape_case(self, name, prepare, undo):
        import loop_workflow

        self._prepare_release_recheck()
        self._interrupted_registration(self._rereview_request())
        with self._stage_shape_before_final_gate(prepare):
            with self.assertRaises(ValueError) as raised:
                loop_workflow.gate_review(self.root, "REL-656", "G9", "REVIEW-REL-656-R1")
        self.assertEqual(raised.exception.details.get("cause_key"), "candidate_mismatch",
                         f"{name}: {raised.exception}")
        self.assertTrue(release_issues(self.root, "REL-656", "1.2.0"), name)
        self._assert_refusal_left_no_lock()
        undo()
        wired = loop_workflow.gate_review(self.root, "REL-656", "G9", "REVIEW-REL-656-R1")
        self.assertEqual(wired["decision"], "exit", f"{name}: {wired}")
        self.assertEqual([], release_issues(self.root, "REL-656", "1.2.0"), name)

    def test_intent_to_add_refuses_consistently(self):
        self._assert_shape_case(
            "intent-to-add",
            lambda: (self.file("intended.txt", "recorded intent only"),
                     self._git("add", "--intent-to-add", "intended.txt")),
            lambda: self._git("reset", "--quiet", "--", "intended.txt"))

    def _stage_unmerged(self):
        blob_a = self._stdin_git("hash-object", "-w", "--stdin", stdin_text="conflict side a")
        blob_b = self._stdin_git("hash-object", "-w", "--stdin", stdin_text="conflict side b")
        self._git("update-index", "--force-remove", "manifest.json")
        info = f"100644 {blob_a} 1\tmanifest.json\n100644 {blob_b} 2\tmanifest.json\n"
        self._stdin_git("update-index", "--index-info", stdin_text=info)

    def test_unmerged_entries_refuse_consistently(self):
        self._assert_shape_case("unmerged", self._stage_unmerged, lambda: self._git("reset", "--quiet"))

    def test_gitlink_entry_refuses_consistently(self):
        self._assert_shape_case(
            "gitlink",
            lambda: self._git("update-index", "--add", "--cacheinfo",
                              f"160000,{self._git('rev-parse', 'HEAD').strip()},linked-sub"),
            lambda: self._git("update-index", "--force-remove", "linked-sub"))

    def test_file_mode_drift_refuses_consistently(self):
        self._assert_shape_case(
            "filemode",
            lambda: self._git("update-index", "--chmod=+x", "manifest.json"),
            lambda: self._git("update-index", "--chmod=-x", "manifest.json"))

    def _pinned_unit(self):
        state = self.root / ".governance/flow-unit-runtime.json"
        return json.loads(state.read_bytes())["flow_units"][0]

    def _release_check(self, *, ok):
        result = self.cli("check-release", "--json", "--lineage-mode", "candidate",
                          "--skip-execution-gates", "--version", "1.2.0", "--unit", "REL-656", ok=ok)
        check = result["details"]["release_loop"]
        self.assertEqual(check["pass"], ok, result)
        return check["issues"]

    def test_release_recheck_preserves_published_receipt_until_new_review(self):
        from checks.loop_receipts import checked_review_ledger, review_events, verify_attempt

        for key in self.labels:
            self.observation(key, "PASS", "Verified fixture invoice: " + self.labels[key])
        self.write_json(RECEIPT, self.receipt)
        old = self._start_pin_review()
        history = self._pinned_unit()["gate_history"]
        report = self.root / "pin-review-0.md"

        def r0_originals():
            event, = review_events(checked_review_ledger(self.root), "REVIEW-REL-656-R0")
            row, = [line for line in (self.root / ".governance/evidence-log.md").read_bytes().splitlines()
                    if b"| REVIEW-REL-656-R0 |" in line]
            proof = event["payload"]
            tree = self._git("rev-parse", proof["commit"] + "^{tree}").strip()
            self.assertEqual(tree, proof["tree"])
            return event, row, old.read_bytes(), report.read_bytes()

        originals = r0_originals()
        self.assertEqual(self._release_check(ok=True), [])
        current = self.cli("loop", "recheck", "--unit", "REL-656", ok=False)
        self.assertIn("still current", current["error"])

        self.file("manifest.json", '{"state":"formal"}')
        self._git("add", "manifest.json")
        self._git("commit", "--quiet", "-m", "Formal edition")
        self.assertIn("CONFLICT", " ".join(self._release_check(ok=False)))
        self.cli("loop", "recheck", "--unit", "REL-656")
        reopened = self._pinned_unit()
        self.assertEqual(reopened["runtime_status"], "dormant")
        self.assertEqual(reopened["gate_state"]["status"], "pending")
        self.assertEqual(reopened["gate_history"], history)
        self.assertEqual(r0_originals(), originals)
        self.assertIn("release review for 1.2.0 is pending", " ".join(self._release_check(ok=False)))

        self.file("manifest.json", '{"state":"candidate"}')
        before_replay = self._governance_files()
        replay = self.cli("loop", "gate", "--unit", "REL-656", "--gate", "G9", "--review", "REVIEW-REL-656-R0")
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["gate_status"], "pending")
        self.assertEqual(self._governance_files(), before_replay)
        self.file("manifest.json", '{"state":"formal"}')

        new = self._review_pin(1)
        certified = self._pinned_unit()
        self.assertNotEqual(new, old)
        self.assertEqual(certified["gate_history"][:-1], history)
        self.assertEqual(r0_originals(), originals)
        verify_attempt(self.root, certified, history[0], 0)
        self.assertEqual(self._release_check(ok=True), [])
        before_drift = self._governance_files()
        self.file("package.txt", "A new candidate outside the old pins")
        self._git("add", "package.txt")
        self.assertIn("current Git candidate tree", " ".join(self._release_check(ok=False)))
        self.assertEqual(self._governance_files(), before_drift)

    def test_release_recheck_rejects_delta_signoff(self):
        self._prepare_release_recheck()
        self._assert_bad_release_review_refused("full review", delta=True)

    def test_release_recheck_rejects_incomplete_signoff(self):
        self._prepare_release_recheck()
        self._assert_bad_release_review_refused("all original file bindings", bind_files=("manifest.json",))

    def test_release_recheck_rejects_signoff_without_a_candidate_tree(self):
        self._prepare_release_recheck()
        self._assert_bad_release_review_refused("current Git candidate tree", git_snapshot=False)

    def test_release_recheck_rejects_signoff_for_another_tree(self):
        self._prepare_release_recheck()
        old_tree = self._git("rev-parse", "HEAD^{tree}").strip()
        self.file("package.txt", "A new staged file outside the old pins")
        self._git("add", "package.txt")
        self._assert_bad_release_review_refused("current Git candidate tree", tree=old_tree)
        self._review_pin(1, tree=self._git("write-tree").strip())
        self.assertEqual([], release_issues(self.root, "REL-656", "1.2.0"))

    def test_release_recheck_accepts_a_verified_file_mode_change(self):
        from review_record import verify_review_trust

        old = self._start_pin_review()
        self._git("update-index", "--chmod=+x", "manifest.json")
        self._git("commit", "--quiet", "-m", "Change file mode")
        trust = verify_review_trust(old, repo_root=self.root)
        self.assertEqual([(check["check"], check["state"]) for check in trust["checks"] if check["state"] != "match"],
                         [("snapshot_mode", "mismatch")])
        self.cli("loop", "recheck", "--unit", "REL-656")
        self.assertEqual(self._pinned_unit()["gate_state"]["status"], "pending")

    def test_release_recheck_rejects_corrupt_original_and_mixed_unverifiable_binding(self):
        from review_record import verify_review_trust

        old = self._start_pin_review()
        history = self._pinned_unit()["gate_history"]
        self.file("manifest.json", '{"state":"formal"}')
        report = self.root / "pin-review-0.md"
        original = report.read_bytes()
        self.file("pin-review-0.md", "Replaced original testimony")
        refused = self.cli("loop", "recheck", "--unit", "REL-656", ok=False)
        self.assertIn("CONFLICT", refused["error"])
        self.assertEqual(self._pinned_unit()["gate_history"], history)

        report.write_bytes(original)
        (self.root / "retained.txt").unlink()
        trust = verify_review_trust(old, repo_root=self.root)
        checks = {(check.get("path"), check["check"], check["state"]) for check in trust["checks"]}
        self.assertIn(("manifest.json", "snapshot_bind", "mismatch"), checks)
        self.assertIn(("retained.txt", "snapshot_bind", "unverified"), checks)
        refused = self.cli("loop", "recheck", "--unit", "REL-656", ok=False)
        self.assertIn("still current", refused["error"])
        unit = self._pinned_unit()
        self.assertEqual(unit["runtime_status"], "completed")
        self.assertEqual(unit["gate_history"], history)
        self.assertTrue(old.is_file())

    def test_unversioned_g9_review_binding_does_not_authorize_recheck(self):
        self._start_pin_review(release=False)
        self._assert_release_recheck_refused_after_file_change()

    def test_release_recheck_rejects_review_without_live_file_bindings(self):
        self._start_pin_review(bind_files=())
        self._assert_release_recheck_refused_after_file_change()

    def test_release_recheck_rejects_originally_unavailable_file_binding(self):
        record = self._start_pin_review(bind_files=("manifest.json", "retained.txt", "unavailable.txt"))
        self.assertIn(b"snapshot_bind: unavailable.txt=unavailable", record.read_bytes())
        before = self._governance_files()
        self._assert_release_recheck_refused_after_file_change()
        self.assertEqual(self._governance_files(), before)

    def test_release_recheck_rejects_review_without_verified_git_snapshot(self):
        self._start_pin_review(git_snapshot=False)
        self._assert_release_recheck_refused_after_file_change()

    def _assert_release_recheck_refused_after_file_change(self, diagnostic="still current"):
        before = self._pinned_unit()
        self.file("manifest.json", '{"state":"changed"}')
        refused = self.cli("loop", "recheck", "--unit", "REL-656", ok=False)
        self.assertIn(diagnostic, refused["error"])
        self.assertEqual(self._pinned_unit(), before)

    def test_release_recheck_rejects_review_for_a_different_version_or_reviewer(self):
        self._start_pin_review()
        state = self.root / ".governance/flow-unit-runtime.json"
        original = state.read_bytes()
        for key, value in (("release_version", "1.3.0"), ("release_reviewer", "Other Reviewer")):
            with self.subTest(field=key):
                payload = json.loads(original)
                payload["flow_units"][0][key] = value
                self.write_json(".governance/flow-unit-runtime.json", payload)
                self._assert_release_recheck_refused_after_file_change("release binding disagrees")

    def test_ordinary_successor_retains_root_and_product_criteria(self):
        self.start()
        for key in self.labels:
            self.observation(key, "PASS", "Signed trial " + key)
        self.cli("loop", "accept", "--unit", "invoice")
        next_unit = self.cli("loop", "start", "--unit", "next", "--tier", "middle", "--gate", "G9", "--after", "invoice")
        self.assertEqual((next_unit["product_goal"], next_unit["product_contract_sha256"]), ("invoice", self.contract_hash))
        state = self.root / ".governance/flow-unit-runtime.json"
        before = state.read_bytes()
        competing = self.cli("loop", "start", "--unit", "rival", "--tier", "middle", "--gate", "G9",
                             "--after", "invoice", ok=False)
        self.assertIn("already continues in next", competing["error"])
        self.assertEqual(state.read_bytes(), before)
        self.assertEqual(self.status("next")["root_contract"]["criteria"], self.labels)
        self.observation("total", "FAIL", "New output is missing a row")
        self.cli("loop", "accept", "--unit", "next", ok=False)
        self.assertNotEqual(self.status("next")["runtime_status"], "completed")

    def assert_product_readiness(self, ready, uid="invoice"):
        check = self.cli("goal-bridge", "--action", "check-completion", "--goal", "invoice", ok=ready)
        self.assertEqual(ready, check["pass"])
        self.assertEqual(ready, evaluate_delivery_acceptance(self.root, release_version="1.2.0")["pass"])
        self.cli("loop", "accept", "--unit", uid, ok=ready)

    def test_preflights_consume_child_receipts_without_learning(self):
        self.start()
        self.file("component.txt", "rows")
        self.cli("loop", "start", "--unit", "format", "--tier", "inner", "--parent", "invoice",
                 "--criterion", "open", "--candidate", "component.txt", "--goal", "Check format",
                 "--acceptance", "Print rows", "--check-command",
                 json.dumps([sys.executable, "-c", "print('rows')", "component.txt"]), "--expect-output", "rows")
        for key in self.labels:
            self.observation(key, "PASS", "Independent product trial " + key)
        self.assert_product_readiness(False)
        self.cli("loop", "verify", "--unit", "format")
        self.assert_product_readiness(True)
        self.file("component.txt", "changed")
        self.assert_product_readiness(False)
        self.file("component.txt", "rows")
        self.assert_product_readiness(True)
        state = json.loads((self.root / ".governance/flow-unit-runtime.json").read_bytes())
        child = next(u for u in state["flow_units"] if u["flow_unit_id"] == "format")
        receipt = self.root / ".governance" / child["gate_history"][-1]["evidence_ref"]
        saved = receipt.read_bytes()
        receipt.write_bytes(saved + b" ")
        self.assert_product_readiness(False)
        receipt.unlink()
        self.assert_product_readiness(False)
        receipt.write_bytes(saved)
        self.assert_product_readiness(True)
        self.file("component.txt", "newly checked rows")
        self.cli("loop", "recheck", "--unit", "format")
        self.cli("loop", "verify", "--unit", "format")
        self.assert_product_readiness(True)

    def test_preflights_consume_unscoped_children_and_their_dependencies(self):
        self.start()
        self.file("component.txt", "rows")
        command = json.dumps([sys.executable, "-c", "print('rows')", "component.txt"])
        self.cli("loop", "start", "--unit", "prerequisite", "--tier", "inner", "--parent", "invoice",
                 "--criterion", "open", "--candidate", "component.txt", "--goal", "Check prerequisite",
                 "--acceptance", "Print rows", "--check-command", command, "--expect-output", "rows")
        self.cli("loop", "verify", "--unit", "prerequisite")
        self.cli("loop", "start", "--unit", "unscoped", "--tier", "inner", "--parent", "invoice",
                 "--depends-on", "prerequisite", "--goal", "Check local behavior", "--acceptance", "Print rows",
                 "--check-command", command, "--expect-output", "rows")
        for key in self.labels:
            self.observation(key, "PASS", "Independent product trial " + key)
        self.assert_product_readiness(False)
        self.cli("loop", "verify", "--unit", "unscoped")
        self.assert_product_readiness(True)
        self.file("component.txt", "changed")
        self.cli("loop", "recheck", "--unit", "prerequisite")
        self.assert_product_readiness(False)
        self.file("component.txt", "rows")
        self.cli("loop", "verify", "--unit", "prerequisite")
        self.assert_product_readiness(True)

    def root_route_successor(self, bound):
        if bound:
            self.cli("goal-bridge", "--action", "bind-intent", "--goal", "invoice", "--intent", "Audit invoice")
        else:
            self.start()
        self.learn()
        for key in self.labels:
            self.observation(key, "PASS", "Independent A trial " + key)
        accept = (("goal-bridge", "--action", "accept-delivery", "--goal", "invoice") if bound else
                  ("loop", "accept", "--unit", "invoice"))
        self.cli(*accept)
        self.cli(*accept)  # Original native receipt remains replayable.
        if bound:
            event = dict(id="route-sample", kind="counterevidence", unit="invoice", base_revision=0,
                         actor="customer", reason="Recheck the original row sample", criteria={"total": self.labels["total"]})
            self.receipt["revisions"] = [self.write_json("route-sample.json", event)]
            self.cli("loop", "revise", "--unit", "invoice", "--evidence", "route-sample.json")
            self.observation("total", "PASS", "Replayed the original row sample on A")
            self.cli(*accept)
            self.cli(*accept)
        path = self.root / ".governance/flow-unit-runtime.json"
        original = json.loads(path.read_bytes())["flow_units"][0]
        self.cli("loop", "start", "--unit", "next", "--after", "invoice", "--tier", "middle", "--gate", "G9")
        interrupted = json.loads(path.read_bytes())["flow_units"][-1]
        self.file("product.txt", "Independent replacement B")
        for key in self.labels:
            self.observation(key, "PASS", "Independent B trial " + key)
        self.assert_product_readiness(False, "next")  # Interrupted before selecting B.
        self.learn(uid="next", replace=True, ok=False)  # Cannot edit an ancestor's learning entry.
        self.file("alternative.txt", "Different root artifact")
        self.learn(uid="next", candidate="alternative.txt")
        self.assert_product_readiness(False, "next")  # Root decisions must target the frozen product path.
        self.learn(uid="next", replace=True)
        self.assert_product_readiness(True, "next")
        self.assertEqual(original, json.loads(path.read_bytes())["flow_units"][0])
        old_receipt = self.root / ".governance" / original["gate_history"][-1]["evidence_ref"]
        signed = old_receipt.read_bytes()
        old_receipt.unlink()
        self.assert_product_readiness(False, "next")
        old_receipt.write_bytes(signed)
        self.assert_product_readiness(True, "next")
        self.cli(*accept, ok=False)  # A's native exit cannot certify B retroactively.
        if bound:
            event.update(id="successor-sample", base_revision=1, reason="Recheck the sample on B")
            self.receipt["revisions"].append(self.write_json("successor-sample.json", event))
            # The mutable receipt can go missing while the signed A and B observations survive.
            (self.root / RECEIPT).unlink()
            self.cli("loop", "revise", "--unit", "invoice", "--evidence", "successor-sample.json")
            self.write_json(RECEIPT, self.receipt)
            self.assert_product_readiness(False, "next")
            self.observation("total", "PASS", "Independent A trial total")
            self.assert_product_readiness(False, "next")
            self.observation("total", "PASS", "Replayed the original row sample on B")
            self.assert_product_readiness(True, "next")
            preserved = json.loads(path.read_bytes())["flow_units"][0]
            self.assertEqual(original["gate_history"], preserved["gate_history"])
            self.assertEqual("completed", preserved["runtime_status"])
        self.cli("loop", "start", "--unit", "fork", "--after", "invoice", "--tier", "middle", "--gate", "G9", ok=False)
        self.assert_product_readiness(True, "next")
        # An older/interrupted runtime may already contain a divergent branch.
        # Preserve its ordinary declaration shape in this private fixture.
        interrupted.update(flow_unit_id="fork", task_id="fork")
        state = json.loads(path.read_bytes())
        state["flow_units"].append(interrupted)
        self.write_json(".governance/flow-unit-runtime.json", state)
        self.assert_product_readiness(False, "fork")  # Divergent live continuations cannot authorize each other.

    def test_root_route_successor_keeps_original_signed_history(self):
        self.root_route_successor(False)

    def test_bound_root_route_successor_cannot_replay_old_native_exit(self):
        self.root_route_successor(True)

    def test_product_dependency_preflight_is_nonrecursive(self):
        self.start()
        for key in self.labels:
            self.observation(key, "PASS", "Independent product trial " + key)
        self.cli("loop", "accept", "--unit", "invoice")
        self.cli("loop", "start", "--unit", "consumer", "--tier", "middle", "--gate", "G9",
                 "--product-goal", "invoice", "--depends-on", "invoice", "--goal", "Consume product",
                 "--acceptance", "Use independently accepted product")
        self.assert_product_readiness(True, "consumer")
        self.assert_product_readiness(True, "consumer")

    def test_scoped_successor_inherits_verifier_and_blocks_parent_until_retest(self):
        self.start()
        command = [sys.executable, "-c", "print(open('component.txt').read())", "component.txt"]
        self.file("component.txt", "rows")
        self.cli("loop", "start", "--unit", "format", "--tier", "inner", "--parent", "invoice", "--criterion", "open",
                 "--candidate", "component.txt", "--goal", "Check format", "--acceptance", "Print rows",
                 "--check-command", json.dumps(command), "--expect-output", "rows")
        self.cli("loop", "verify", "--unit", "format")
        params = ("loop", "start", "--unit", "format-next", "--after", "format", "--tier", "inner")
        self.cli(*params, "--criterion", "total", ok=False)
        successor = self.cli(*params)
        self.assertEqual((successor["parent_unit_id"], successor["criterion_scope"], successor["scope_artifact"],
                          successor["acceptance_command"]), ("invoice", ["open"], "component.txt", command))
        self.assertEqual(self.status("format-next")["root_contract"]["unit"], "invoice")
        for key in self.labels:
            self.observation(key, "PASS", "Independent trial " + key)
        self.cli("loop", "accept", "--unit", "invoice", ok=False)
        self.file("component.txt", "missing")
        self.cli("loop", "verify", "--unit", "format-next", ok=False)
        self.assertEqual(self.status("format")["scope_successors"], ["format-next"])
        self.file("component.txt", "rows")
        self.cli("loop", "verify", "--unit", "format-next")
        self.cli("loop", "accept", "--unit", "invoice")

    def test_consecutive_challenges_cannot_reuse_old_evidence_or_another_contract(self):
        self.start()
        for key in self.labels:
            self.observation(key, "PASS", "First signed trial " + key)
        self.cli("loop", "accept", "--unit", "invoice")
        hashes = []
        for n in range(2):
            event = dict(id=f"sample-{n}", kind="counterevidence", unit="invoice", base_revision=n,
                         actor="customer", reason=f"Original input {n} fails", criteria={"total": self.labels["total"]})
            name = f"sample-{n}.json"
            hashes.append(self.write_json(name, event))
            self.cli("loop", "revise", "--unit", "invoice", "--evidence", name)
            self.cli("loop", "revise", "--unit", "invoice", "--evidence", name)
        self.receipt["revisions"] = hashes
        self.write_json(RECEIPT, self.receipt)
        for selection in (dict(goal_id="invoice"), dict(release_version="1.2.0")):
            result = evaluate_delivery_acceptance(self.root, **selection)
            self.assertFalse(result["pass"], result)
            self.assertIn("fresh observation", " ".join(result["issues"]))
        self.observation("total", "PASS", "Replayed both reported cases and the normal input")
        self.cli("loop", "accept", "--unit", "invoice")
        self.contract["criteria"] = {"new": "Entirely different acceptance"}
        new_digest = self.write_json(CONTRACT, self.contract)
        self.assertFalse(evaluate_delivery_acceptance(self.root, goal_id="invoice")["pass"])
        self.receipt.update(contract_sha256=new_digest, revisions=[], results={})
        self.observation("new", "PASS", "New product independently checked")
        self.assertFalse(evaluate_delivery_acceptance(self.root, release_version="1.2.0")["pass"])
        self.cli("loop", "start", "--unit", "new-invoice", "--tier", "middle", "--gate", "G9",
                 "--product-goal", "invoice", "--goal", "Another approved workflow", "--acceptance", "New verification")
        self.assertTrue(evaluate_delivery_acceptance(self.root, release_version="1.2.0")["pass"])
        self.cli("loop", "accept", "--unit", "new-invoice")
        self.assertEqual(self.status("invoice", ok=False)["root_contract"]["revision"], 2)

    def test_root_challenge_opens_only_affected_child_without_learning(self):
        self.start()
        for key in self.labels:
            self.file(key + ".txt", key)
            self.cli("loop", "start", "--unit", key, "--parent", "invoice", "--criterion", key, "--candidate", key + ".txt",
                     "--tier", "inner", "--goal", self.labels[key], "--acceptance", self.labels[key],
                     "--check-command", json.dumps([sys.executable, "-c", "print('ok')", key + ".txt"]), "--expect-output", "ok")
            self.cli("loop", "verify", "--unit", key)
            self.observation(key, "PASS", "Signed trial " + key)
        self.cli("loop", "accept", "--unit", "invoice")
        event = dict(id="another-total", kind="counterevidence", unit="invoice", base_revision=0, actor="tester",
                     reason="Refund not included", criteria={"total": self.labels["total"]})
        self.receipt["revisions"] = [self.write_json("reported.json", event)]
        self.cli("loop", "revise", "--unit", "invoice", "--evidence", "reported.json")
        self.assertEqual(self.status("open")["runtime_status"], "completed")
        self.assertEqual(self.status("total")["runtime_status"], "dormant")
        self.observation("total", "PASS", "Replayed refund fixture")
        self.cli("loop", "accept", "--unit", "invoice", ok=False)
        self.cli("loop", "verify", "--unit", "total")
        self.assertNotEqual(self.status()["runtime_status"], "completed")
        self.cli("loop", "accept", "--unit", "invoice")

    def test_scoped_lightweight_decision_needs_real_command_target(self):
        self.file("greeting.py", "print('old')")
        self.cli("loop", "start", "--unit", "greeting", "--tier", "inner", "--goal", "Display greeting",
                 "--acceptance", "Print hello", "--check-command", json.dumps([sys.executable, "greeting.py"]),
                 "--expect-output", "hello")
        self.learn("greeting", "product.txt", "acceptance", ok=False)
        self.learn("greeting", "greeting.py", "acceptance")
        self.cli("loop", "verify", "--unit", "greeting", ok=False)
        self.assertEqual(self.status("greeting")["learning"][0]["revalidation"]["status"], "failed")
        self.file("greeting.py", "print('hello')")
        self.cli("loop", "verify", "--unit", "greeting", ok=False)
        self.learn("greeting", "greeting.py", "acceptance", replace=True)
        self.cli("loop", "verify", "--unit", "greeting")
        self.assertEqual(self.status("greeting")["learning"][-1]["revalidation"]["status"], "passed")
        self.file("greeting.py", "print('hello')\n# another candidate")
        self.assertEqual("unverified", self.status("greeting", ok=False)["runtime_status"])
        self.cli("loop", "recheck", "--unit", "greeting")
        self.cli("loop", "learn", "--unit", "greeting", "--id", "rows-v3", "--kind", "decision",
                 "--observation", "New code with the same greeting", "--action", "Use replacement",
                 "--validation", "Run exact greeting check", "--evidence", "trial.txt", "--candidate", "greeting.py",
                 "--criterion", "acceptance", "--supersedes", "rows-v2")
        self.cli("loop", "verify", "--unit", "greeting")
        self.assertEqual("passed", self.status("greeting")["learning"][-1]["revalidation"]["status"])

    def test_named_criteria_can_precede_the_artifact_contract(self):
        (self.root / CONTRACT).unlink()
        self.cli("loop", "start", "--unit", "invoice", "--tier", "middle", "--gate", "G9", "--goal", "Audit the invoice",
                 "--acceptance", "Reopen and reconcile", "--authority", "customer", "--criteria", json.dumps(self.labels))
        self.assertIn("bind-product", self.status()["next_action"])
        self.write_json(CONTRACT, self.contract)
        self.cli("loop", "bind-product", "--unit", "invoice")
        self.cli("loop", "bind-product", "--unit", "invoice")
        for key in self.labels:
            self.observation(key, "PASS", "Reopen and check " + key)
        self.cli("loop", "accept", "--unit", "invoice")

    def test_early_accept_identifies_registered_product_and_pending_design_review(self):
        self.cli("loop", "start", "--unit", "design", "--tier", "middle", "--goal", "Review the invoice",
                 "--acceptance", "Reopen the invoice", "--product-goal", "invoice")
        issue = self.cli("loop", "accept", "--unit", "design", ok=False)["error"]
        self.assertIn("current G5 review", issue)
        self.assertIn("loop status --unit design --json", issue)

    def test_bound_goal_preflight_uses_the_same_revised_criteria_as_release(self):
        import goal_bridge
        gov = self.root / ".governance"
        goal_bridge.bind_intent("invoice", intent="Audit the invoice total", governance_dir=gov)
        for key in self.labels:
            self.observation(key, "PASS", "Observed " + key)
        self.assertTrue(goal_bridge._check_completion("invoice", gov)["pass"])
        accept_delivery(self.root, "invoice")
        event = dict(id="bound-refund", kind="counterevidence", unit="invoice", base_revision=0, actor="reporter",
                     reason="Refund was missed", criteria={"total": self.labels["total"]})
        self.receipt["revisions"] = [self.write_json("challenge.json", event)]
        self.cli("loop", "revise", "--unit", "invoice", "--evidence", "challenge.json")
        self.assertFalse(goal_bridge._check_completion("invoice", gov)["pass"])
        self.assertFalse(evaluate_delivery_acceptance(self.root, release_version="1.2.0")["pass"])
        self.observation("total", "PASS", "Observed refund from the challenged sample")
        self.assertTrue(goal_bridge._check_completion("invoice", gov)["pass"])
        self.assertTrue(evaluate_delivery_acceptance(self.root, release_version="1.2.0")["pass"])
        self.assertEqual(accept_delivery(self.root, "invoice")["decision"], "exit")

    def test_changed_comparison_evidence_blocks_goal_release_and_native_replay(self):
        self.cli("goal-bridge", "--action", "bind-intent", "--goal", "invoice", "--intent", "Audit invoice")
        self.learn()
        for key in self.labels:
            self.observation(key, "PASS", "Independent acceptance for " + key)
        self.cli("goal-bridge", "--action", "accept-delivery", "--goal", "invoice")
        original = (self.root / "trial.txt").read_bytes()
        self.file("trial.txt", "Overwritten comparison testimony")
        check = self.cli("goal-bridge", "--action", "check-completion", "--goal", "invoice", ok=False)
        self.assertIn("learning evidence SHA-256 mismatch", " ".join(check["issues"]))
        release = evaluate_delivery_acceptance(self.root, release_version="1.2.0")
        self.assertFalse(release["pass"])
        with self.assertRaisesRegex(ValueError, "learning evidence SHA-256 mismatch"):
            accept_delivery(self.root, "invoice")
        (self.root / "trial.txt").write_bytes(original)
        self.assertTrue(self.cli("goal-bridge", "--action", "check-completion", "--goal", "invoice")["pass"])
        self.assertTrue(evaluate_delivery_acceptance(self.root, release_version="1.2.0")["pass"])
        self.assertTrue(accept_delivery(self.root, "invoice")["replayed"])
        self.file("product.txt", "A separately built invoice")
        self.observation("total", "PASS", "Checked the new invoice independently")
        check = self.cli("goal-bridge", "--action", "check-completion", "--goal", "invoice", ok=False)
        self.assertIn("selected candidate changed", " ".join(check["issues"]))
        self.assertFalse(evaluate_delivery_acceptance(self.root, release_version="1.2.0")["pass"])
        self.cli("loop", "recheck", "--unit", "invoice")
        self.learn(replace=True)
        self.assertEqual("exit", self.cli("goal-bridge", "--action", "accept-delivery", "--goal", "invoice")["decision"])
        self.assertTrue(evaluate_delivery_acceptance(self.root, release_version="1.2.0")["pass"])

    def test_root_candidate_path_is_bound_and_child_can_validate_its_own_artifact(self):
        self.cli("goal-bridge", "--action", "bind-intent", "--goal", "invoice", "--intent", "Audit invoice")
        (self.root / "alternative.txt").write_bytes((self.root / "product.txt").read_bytes())
        self.learn(candidate="alternative.txt")
        for key in self.labels:
            self.observation(key, "PASS", "Independent receipt for the contracted product " + key)
        check = self.cli("goal-bridge", "--action", "check-completion", "--goal", "invoice", ok=False)
        self.assertIn("alternative.txt", " ".join(check["issues"]))
        self.assertFalse(evaluate_delivery_acceptance(self.root, release_version="1.2.0")["pass"])
        with self.assertRaisesRegex(ValueError, "alternative.txt"):
            accept_delivery(self.root, "invoice")
        self.learn(replace=True)
        self.file("format.txt", "open")
        cmd = [sys.executable, "-c", "import pathlib,sys; print(pathlib.Path(sys.argv[1]).read_text())", "format.txt"]
        self.cli("loop", "start", "--unit", "format", "--parent", "invoice", "--tier", "inner", "--criterion", "open",
                 "--candidate", "format.txt", "--goal", "Validate local format", "--acceptance", "Opens normally",
                 "--check-command", json.dumps(cmd), "--expect-output", "open")
        self.learn(uid="format", candidate="format.txt", criterion="open")
        self.cli("goal-bridge", "--action", "check-completion", "--goal", "invoice", ok=False)
        self.cli("loop", "verify", "--unit", "format")
        self.assertTrue(self.cli("goal-bridge", "--action", "check-completion", "--goal", "invoice")["pass"])
        self.assertTrue(evaluate_delivery_acceptance(self.root, release_version="1.2.0")["pass"])
        self.assertEqual(accept_delivery(self.root, "invoice")["decision"], "exit")

    def test_legacy_adoption_preserves_history_and_needs_new_source(self):
        args = ("loop", "start", "--unit", "historic", "--tier", "inner", "--goal", "Local goal", "--acceptance", "Local test")
        self.cli(*args)
        path = self.root / ".governance/flow-unit-runtime.json"
        state = json.loads(path.read_bytes())
        historic = state["flow_units"][0]
        del historic["root_contract"]  # A real pre-feature v2 shape.
        path.write_text(json.dumps(state), encoding="utf-8")
        before = path.read_bytes()
        self.cli(*args)
        self.assertEqual(path.read_bytes(), before)
        self.assertIn("legacy", self.status("historic")["root_provenance"])
        self.file("original.txt", "I need every exported row to reconcile")
        params = ("loop", "start", "--unit", "new", "--tier", "middle", "--goal", "Audit export",
                  "--acceptance", "All rows reconcile", "--adopt-legacy", "historic", "--intent-source", "original.txt")
        self.cli(*params, "--intent", "missing quote", ok=False)
        self.cli(*params, "--intent", "I need every exported row to reconcile")
        self.assertEqual(self.status("new")["root_contract"]["adopted_from"], "historic")
        self.assertEqual(json.loads(path.read_bytes())["flow_units"][0], historic)


class ReleaseCandidateGuardTest(unittest.TestCase):
    """FIX-656 v6 guard primitives against temporary git repositories (C4/C5/C6)."""

    def setUp(self):
        from loop_alignment import INDEX_LOCK_MAGIC

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git("init", "--quiet")
        self.git("config", "user.name", "Fixture Developer")
        self.git("config", "user.email", "developer@example.invalid")
        (self.root / "a.txt").write_text("a", encoding="utf-8")
        self.git("add", "a.txt")
        self.git("commit", "--quiet", "-m", "base")
        self.magic = INDEX_LOCK_MAGIC

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.root, check=True,
                              env=clean_git_env(extra={"GIT_CONFIG_COUNT": "0"}),
                              capture_output=True, encoding="utf-8", timeout=30).stdout

    def bind(self, **overrides):
        from loop_alignment import release_candidate_guard

        params = dict(unit_id="U", gate="G9", iteration=0, attempt=1,
                      tree=self.git("rev-parse", "HEAD^{tree}").strip(), evidence_ref="governance/REVIEW-U-R0.md")
        params.update(overrides)
        disk_unit = {"flow_unit_id": "U", "gate_state": {"gate_id": "G9"},
                     "loop_state": {"loop_count": 0}, "gate_history": [{}]}
        return release_candidate_guard(self.root, **params)(disk_unit)

    def _no_lock_files(self):
        git_dir = self.root / ".git"
        return sorted(p.name for p in git_dir.glob("*.lock"))

    def test_identity_resolves_the_main_worktree_index(self):
        from loop_alignment import _guard_norm_path, _resolve_guard_index

        resolved = _resolve_guard_index(self.root)
        expected = _guard_norm_path(self.root / ".git" / "index")
        self.assertEqual(_guard_norm_path(resolved), expected)
        gitdir = self.git("rev-parse", "--absolute-git-dir").strip()
        self.assertEqual(_guard_norm_path(resolved), _guard_norm_path(Path(gitdir) / "index"))

    def test_linked_worktree_resolves_its_own_index_and_leaves_main_alone(self):
        from loop_alignment import _guard_norm_path, _resolve_guard_index

        linked = Path(tempfile.mkdtemp(prefix="v6-linked-")) / "wt"
        self.addCleanup(lambda: subprocess.run(["git", "worktree", "remove", "--force", str(linked)],
                                               cwd=self.root, env=clean_git_env(), capture_output=True))
        self.git("worktree", "add", "--quiet", str(linked), "HEAD")
        self.assertEqual(_guard_norm_path(_resolve_guard_index(linked)),
                         _guard_norm_path(self.root / ".git" / "worktrees" / linked.name / "index"))
        self.assertEqual(_guard_norm_path(_resolve_guard_index(self.root)),
                         _guard_norm_path(self.root / ".git" / "index"))

    def file(self, name, text):
        (self.root / name).write_text(text, encoding="utf-8")

    def test_index_redirect_is_identity_unknown_without_creating_a_lock(self):
        import loop_alignment

        external = Path(tempfile.mkdtemp(prefix="v6-index-")) / "external-index"
        external.write_bytes(b"")
        resolved = {}
        with patch.dict(os.environ, {"GIT_INDEX_FILE": str(external)}):
            with self.assertRaises(loop_alignment.GuardRefusal) as raised:
                resolved["index"] = loop_alignment._resolve_guard_index(self.root)
        self.assertEqual(raised.exception.cause_key, "identity_unknown")
        self.assertEqual([], self._no_lock_files())
        self.assertNotIn("index", resolved)

    def test_bare_missing_index_and_unavailable_git_are_refused_before_any_lock(self):
        import loop_alignment

        bare = Path(tempfile.mkdtemp(prefix="v6-bare-")) / "bare.git"
        self.git("init", "--quiet", "--bare", str(bare))
        with self.assertRaises(loop_alignment.GuardRefusal) as bare_refusal:
            loop_alignment._resolve_guard_index(bare)
        self.assertEqual(bare_refusal.exception.cause_key, "identity_unknown")

        (self.root / ".git" / "index").unlink()
        with self.assertRaises(loop_alignment.GuardRefusal) as missing:
            loop_alignment._resolve_guard_index(self.root)
        self.assertEqual(missing.exception.cause_key, "identity_unknown")
        self.git("reset", "--quiet")

        original = loop_alignment.subprocess.run

        def unavailable(*args, **kwargs):
            raise OSError("git disappeared")

        loop_alignment.subprocess.run = unavailable
        try:
            with self.assertRaises(loop_alignment.GuardRefusal) as broken:
                loop_alignment._resolve_guard_index(self.root)
        finally:
            loop_alignment.subprocess.run = original
        self.assertEqual(broken.exception.cause_key, "identity_unknown")
        self.assertEqual([], self._no_lock_files())

    def test_foreign_lock_is_busy_and_kept_intact_while_holders_block_git_add(self):
        import loop_alignment
        from loop_alignment import _GuardIndexLock, _resolve_guard_index

        foreign = self.root / ".git" / "index.lock"
        original_bytes = b"some other git process lock"
        foreign.write_bytes(original_bytes)
        with self.assertRaises(loop_alignment.GuardRefusal) as busy:
            self.bind()
        self.assertEqual(busy.exception.cause_key, "index_busy")
        self.assertEqual(busy.exception.details.get("lock_path"), str(foreign))
        self.assertEqual(foreign.read_bytes(), original_bytes)

        foreign.unlink()
        lock = _GuardIndexLock(_resolve_guard_index(self.root), self.magic + "\nprobe\n").acquire()
        try:
            blocked = subprocess.run(["git", "add", "a.txt"], cwd=self.root, capture_output=True,
                                     encoding="utf-8", timeout=30,
                                     env=clean_git_env(extra={"GIT_CONFIG_COUNT": "0"}))
            self.assertNotEqual(0, blocked.returncode)
            self.assertIn("index.lock", blocked.stderr)
        finally:
            lock.close()
        self.assertEqual(0, subprocess.run(["git", "add", "a.txt"], cwd=self.root, capture_output=True,
                                           encoding="utf-8", timeout=30,
                                           env=clean_git_env(extra={"GIT_CONFIG_COUNT": "0"})).returncode)

    def test_lock_carries_ownership_marker_and_all_four_verdicts_clean_up(self):
        import loop_alignment

        tree = self.git("rev-parse", "HEAD^{tree}").strip()
        lock = self.bind(tree=tree)
        try:
            content = lock.lock_path.read_text(encoding="utf-8")
            self.assertIn(self.magic, content)
            self.assertIn("unit: U", content)
            self.assertTrue(lock.lock_path.exists())
        finally:
            lock.close()
        self.assertEqual([], self._no_lock_files())

        self.file("b.txt", "staged drift")
        self.git("add", "b.txt")
        with self.assertRaises(loop_alignment.GuardRefusal) as mismatch:
            self.bind(tree=tree)
        self.assertEqual(mismatch.exception.cause_key, "candidate_mismatch")
        self.assertEqual([], self._no_lock_files())

        with self.assertRaises(loop_alignment.GuardRefusal) as failed:
            self.bind(tree="0" * 40)
        self.assertEqual(failed.exception.cause_key, "candidate_failed")
        self.assertEqual([], self._no_lock_files())

        original = loop_alignment.subprocess.run

        def timeout_only(*args, **kwargs):
            if "diff-index" in args[0]:
                raise subprocess.TimeoutExpired(cmd=args[0], timeout=1)
            return original(*args, **kwargs)

        loop_alignment.subprocess.run = timeout_only
        try:
            with self.assertRaises(loop_alignment.GuardRefusal) as timed_out:
                self.bind(tree=tree)
        finally:
            loop_alignment.subprocess.run = original
        self.assertEqual(timed_out.exception.cause_key, "candidate_timeout")
        self.assertEqual([], self._no_lock_files())

        self.git("rm", "--cached", "--quiet", "--", "b.txt")
        lock = self.bind(tree=tree)
        lock.close()
        self.assertEqual([], self._no_lock_files())

    def test_binding_mismatch_refuses_before_identity_and_lock(self):
        import loop_alignment

        with self.assertRaises(loop_alignment.GuardRefusal) as mismatch:
            self.bind(iteration=3)
        self.assertEqual(mismatch.exception.cause_key, "guard_binding_mismatch")
        self.assertEqual([], self._no_lock_files())

    def test_fix662_comparison_exception_releases_the_index_lock(self):
        import loop_alignment

        with patch.object(loop_alignment, "candidate_matches_index",
                          side_effect=RuntimeError("comparison exploded")):
            with self.assertRaises(RuntimeError) as raised:
                self.bind()
        self.assertIn("comparison exploded", str(raised.exception))
        self.assertEqual([], self._no_lock_files(), "an exception path must not orphan index.lock")

    def test_fix662_identity_resolution_shares_one_monotonic_deadline(self):
        import loop_alignment

        clock = [1000.0]
        timeouts = []

        def fake_run(argv, **_kwargs):
            timeouts.append(_kwargs["timeout"])
            clock[0] += 1.0
            tail = argv[argv.index("-C") + 2:]
            if tail[:1] == ["rev-parse"]:
                if tail[1] == "--is-inside-work-tree":
                    return subprocess.CompletedProcess(argv, 0, stdout=b"true\n", stderr=b"")
                if tail[1] == "--show-toplevel":
                    return subprocess.CompletedProcess(argv, 0, stdout=str(self.root).encode() + b"\n", stderr=b"")
                if tail[1] == "--absolute-git-dir":
                    return subprocess.CompletedProcess(argv, 0, stdout=str(self.root / ".git").encode() + b"\n", stderr=b"")
                if tail[1] == "--git-path":
                    return subprocess.CompletedProcess(
                        argv, 0, stdout=str(self.root / ".git" / "index").encode() + b"\n", stderr=b"")
            return subprocess.CompletedProcess(argv, 1, stdout=b"", stderr=b"")

        with patch.object(loop_alignment.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(loop_alignment.subprocess, "run", side_effect=fake_run):
            resolved = loop_alignment._resolve_guard_index(self.root)

        self.assertEqual(len(timeouts), 6, timeouts)
        self.assertEqual([10, 9, 8, 7, 6, 5], timeouts,
                         "each git call must take min(GUARD_COMPARE_TIMEOUT, remaining budget)")
        self.assertTrue(Path(resolved).is_file())

    def test_fix662_identity_budget_exhaustion_is_identity_unknown(self):
        import loop_alignment

        clock = [1000.0]
        timeouts = []

        def slow_run(argv, **_kwargs):
            timeouts.append(_kwargs["timeout"])
            clock[0] += _kwargs["timeout"]  # consumes the whole remaining budget
            return subprocess.CompletedProcess(argv, 0, stdout=b"true\n", stderr=b"")

        with patch.object(loop_alignment.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(loop_alignment.subprocess, "run", side_effect=slow_run):
            with self.assertRaises(loop_alignment.GuardRefusal) as raised:
                loop_alignment._resolve_guard_index(self.root)
        self.assertEqual(raised.exception.cause_key, "identity_unknown")
        self.assertIn("budget", str(raised.exception))
        self.assertEqual(len(timeouts), 1, "no further git call may start after the shared budget is spent")
        self.assertEqual([], self._no_lock_files())

    def test_fix662_config_probe_timeout_is_identity_unknown(self):
        import loop_alignment

        def timeout_config(argv, **_kwargs):
            tail = argv[argv.index("-C") + 2:]
            if tail[:1] == ["config"]:
                raise subprocess.TimeoutExpired(cmd=argv, timeout=_kwargs["timeout"])
            if tail[:2] == ["rev-parse", "--is-inside-work-tree"]:
                return subprocess.CompletedProcess(argv, 0, stdout=b"true\n", stderr=b"")
            if tail[:2] == ["rev-parse", "--show-toplevel"]:
                return subprocess.CompletedProcess(argv, 0, stdout=str(self.root).encode() + b"\n", stderr=b"")
            if tail[:2] == ["rev-parse", "--absolute-git-dir"]:
                return subprocess.CompletedProcess(argv, 0, stdout=str(self.root / ".git").encode() + b"\n", stderr=b"")
            if tail[:2] == ["rev-parse", "--git-path"]:
                return subprocess.CompletedProcess(
                    argv, 0, stdout=str(self.root / ".git" / "index").encode() + b"\n", stderr=b"")
            return subprocess.CompletedProcess(argv, 1, stdout=b"", stderr=b"")

        with patch.object(loop_alignment.subprocess, "run", side_effect=timeout_config):
            with self.assertRaises(loop_alignment.GuardRefusal) as raised:
                loop_alignment._resolve_guard_index(self.root)
        self.assertEqual(raised.exception.cause_key, "identity_unknown")
        self.assertIn("timed out", str(raised.exception))
        self.assertEqual([], self._no_lock_files())

    def test_fix662_cleanup_failure_during_comparison_keeps_the_original_error(self):
        import loop_alignment

        original_close = loop_alignment._GuardIndexLock.close

        def noisy_close(lock):
            original_close(lock)
            raise PermissionError(5, "unlink denied", str(lock.lock_path))

        with patch.object(loop_alignment, "candidate_matches_index",
                          side_effect=RuntimeError("comparison exploded")), \
                patch.object(loop_alignment._GuardIndexLock, "close", noisy_close):
            with self.assertRaises(RuntimeError) as raised:
                self.bind()
        self.assertIn("comparison exploded", str(raised.exception))
        self.assertEqual([], self._no_lock_files())
        notes = "\n".join(getattr(raised.exception, "__notes__", []))
        self.assertIn("release failed", notes, notes)

    def test_fix663_guard_cause_keys_and_retry_mirror_are_fact_pins(self):
        """Fact pins: these values were already true before the patch (not red cases)."""
        import inspect
        import loop_alignment
        import loop_paro_engine

        self.assertEqual(
            tuple(loop_alignment._GUARD_CAUSE_KEYS),
            ("guard_binding_mismatch", "identity_unknown", "index_busy",
             "candidate_mismatch", "candidate_failed", "candidate_timeout"))
        mirrored = inspect.signature(loop_paro_engine._replace_with_retry).parameters["attempts"].default
        self.assertEqual(loop_alignment.INDEX_REPLACE_ATTEMPTS, mirrored)

    def test_fix663_mapped_passed_mirror_is_single_sourced(self):
        import loop_alignment
        import loop_gate_processor

        self.assertEqual(loop_alignment.GUARD_MAPPED_PASSED, loop_gate_processor._MAPPED_PASSED)


    def test_cleanup_failure_is_reported_and_never_raised(self):
        import loop_alignment

        lock = self.bind()
        locked_path = lock.lock_path
        original_unlink = os.unlink

        def failing_unlink(path, *args, **kwargs):
            if str(path) == str(locked_path):
                raise PermissionError(5, "access denied", str(path))
            return original_unlink(path, *args, **kwargs)

        os.unlink = failing_unlink
        try:
            lock.close()  # must not raise (C3)
        finally:
            os.unlink = original_unlink
        self.assertIn("cleanup failed", lock.cleanup_error)
        self.assertIn(str(locked_path), lock.cleanup_error)
        self.assertTrue(locked_path.exists())
        locked_path.unlink()  # leave the temp repo clean

    def test_root_path_spellings_resolve_to_the_same_index(self):
        from loop_alignment import _guard_norm_path, _resolve_guard_index

        expected = _guard_norm_path(_resolve_guard_index(self.root))
        variants = [str(self.root).replace(os.sep, "/"), str(self.root) + os.sep]
        short_name = None
        short_issue = None
        if os.name == "nt":
            flipped = self.root.name.swapcase()
            variants.append(str(self.root).replace(self.root.name, flipped))
            try:
                import ctypes

                buffer = ctypes.create_unicode_buffer(1024)
                if ctypes.windll.kernel32.GetShortPathNameW(str(self.root), buffer, 1024) and buffer.value != str(self.root):
                    short_name = buffer.value
                    variants.append(short_name)
                else:
                    short_issue = ("Windows 8.3 short names are unavailable on this volume; "
                                   "the short-path variant was not exercised")
            except (OSError, AttributeError) as exc:  # pragma: no cover - short names can be disabled
                short_issue = f"the Windows 8.3 short-path variant is unavailable: {exc}"
        executed = []
        for variant in variants:
            with self.subTest(variant=variant):
                executed.append(variant)
                self.assertEqual(_guard_norm_path(_resolve_guard_index(variant)), expected)
        self.assertEqual(executed, variants, "every path spelling variant must execute the resolver")
        if short_name is not None:
            self.assertIn(short_name, executed, "the Windows 8.3 short-path variant must be exercised")
        elif short_issue is not None:
            # Only the short-path sub-item is unavailable; the other spellings
            # above already executed on this platform.
            with self.subTest(variant="windows-short-name"):
                self.skipTest(short_issue)
        self.assertEqual([], self._no_lock_files())

    def test_case_variant_root_is_refused_on_case_sensitive_filesystems(self):
        import loop_alignment
        from loop_alignment import _resolve_guard_index

        flipped = str(self.root.parent / self.root.name.swapcase())
        if os.name == "nt":
            from loop_alignment import _guard_norm_path
            self.assertEqual(_guard_norm_path(_resolve_guard_index(flipped)),
                             _guard_norm_path(_resolve_guard_index(self.root)))
        elif (self.root.parent / self.root.name.swapcase()).exists():
            self.skipTest("case-colliding sibling exists")
        else:
            with self.assertRaises(loop_alignment.GuardRefusal):
                _resolve_guard_index(flipped)

    def test_partial_clone_is_refused_without_a_lock(self):
        import loop_alignment

        self.git("config", "extensions.partialClone", "origin")
        with self.assertRaises(loop_alignment.GuardRefusal) as partial:
            self.bind()
        self.assertEqual(partial.exception.cause_key, "identity_unknown")
        self.assertIn("partial clone", str(partial.exception))
        self.assertEqual([], self._no_lock_files())
