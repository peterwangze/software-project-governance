"""Installed hook behavior, source-verified evidence claims and post-commit diagnostics."""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from git_env import clean_git_env  # noqa: E402

_HOOKS_DIR = _INFRA_DIR / "hooks"
_REPO_ROOT = _INFRA_DIR.parent.parent.parent  # <repo>/skills/<skill>/infra -> <repo>
_COMMIT_MSG = _HOOKS_DIR / "commit-msg"
_POST_COMMIT = _HOOKS_DIR / "post-commit"

_WG_SECTION_RE = re.compile(
    r"(?ms)^# --- Step 4b: governance-write-guard panel wiring.*?"
    r"(?=^# --- Step 5:)")

def _wg_section():
    """Extract the shipped post-commit Step 4b write-guard wiring block."""
    text = _POST_COMMIT.read_text(encoding="utf-8")
    m = _WG_SECTION_RE.search(text)
    if not m:
        raise AssertionError(
            "post-commit Step 4b write-guard wiring (FEAT-017) not found "
            "in {0}".format(_POST_COMMIT))
    return m.group(0)


def _find_bash():
    """Return a FUNCTIONAL, PATH-COMPATIBLE bash executable, or None.

    FIX-444 (same-session diagnosis): the old probe only ran ``:`` — a
    WSL bash WITH a distro installed is functional under that probe yet
    cannot resolve the Windows-style ``C:/`` fixture paths these tests
    feed it, so every file-based bash verdict silently MISSed/SKIPped
    (BashParity MISSes; write-guard panels "no .governance/").  On
    Windows a candidate must now ALSO prove drive-letter path
    compatibility; non-Windows hosts keep the plain functional probe
    (their tempfile fixtures are already POSIX paths)."""
    candidates = []
    which = shutil.which("bash")
    if which:
        candidates.append(which)
    for p in (
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files\Git\usr\bin\bash.exe",
        r"C:\Program Files (x86)\Git\bin\bash.exe",
    ):
        if Path(p).is_file():
            candidates.append(p)
    probe = "test -d 'C:/'" if sys.platform == "win32" else ":"
    for cand in candidates:
        try:
            proc = subprocess.run(
                [cand, "-c", probe], capture_output=True, timeout=10,
                check=False, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode == 0:
            return cand
    return None


_BASH = _find_bash()


@unittest.skipUnless(_BASH and shutil.which("git"), "requires Git with a functional bash")
class PostCommitQuickCheckTests(unittest.TestCase):
    def test_installed_hook_quick_legacy_and_unavailable(self):
        verifier = '''
import json, os, sys
with open(os.environ["SPG_TEST_HOOK_ARGV"], "a", encoding="utf-8") as log:
    print(json.dumps(sys.argv[1:]), file=log)
if sys.argv[1] == "governance-write-guard":
    print("Result: PASS")
else:
    mode = os.environ["SPG_TEST_HOOK_MODE"]
    if mode == "legacy":
        print("Check 1: PASS (legacy)")
    else:
        print("[FALLBACK] fallback to full")
        if mode != "empty":
            print("Governance: N=unknown (quick) | 0 passed / 0 failed / 1 not-run / 0 cache-reused / 1 undetermined | inspect")
        print("[UNDETERMINED] Check 1")
        for i in range(16):
            print(f"[WARN] Check {i}: bounded context")
        if mode == "error":
            sys.exit(9)
'''
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "test-repo"
            plugin = base / "governance-plugin"
            source_hooks = plugin / "infra/hooks"
            source_hooks.mkdir(parents=True)
            (plugin / "SKILL.md").touch()
            (repo / ".governance").mkdir(parents=True)
            log = base / "argv.jsonl"
            config = base / "empty-gitconfig"
            config.touch()
            env = clean_git_env()
            env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(config),
                       SOFTWARE_PROJECT_GOVERNANCE_HOME=plugin.as_posix(), SPG_TEST_HOOK_ARGV=str(log))

            def git(*args, mode="quick"):
                proc = subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture",
                                       "-c", "user.email=fixture@example.invalid", *args],
                                      env={**env, "SPG_TEST_HOOK_MODE": mode}, capture_output=True,
                                      text=True, encoding="utf-8", errors="replace", timeout=30)
                self.assertEqual(0, proc.returncode, proc.stderr)
                return proc.stdout + proc.stderr

            git("init", "-q")
            hook = _POST_COMMIT.read_text(encoding="utf-8")
            for target in (source_hooks / "post-commit", repo / ".git/hooks/post-commit"):
                target.write_text(hook, encoding="utf-8", newline="\n")
                target.chmod(0o755)
            (plugin / "infra/verify_workflow.py").write_text(verifier, encoding="utf-8")

            for mode in ("quick", "error", "empty", "legacy"):
                with self.subTest(mode=mode):
                    log.write_text("", encoding="utf-8")
                    if mode == "legacy":
                        (repo / "scripts").mkdir()
                        (repo / "scripts/verify_workflow.py").write_text(verifier, encoding="utf-8")
                    output = git("commit", "--allow-empty", "-qm", "FIX-500: fixture", mode=mode)
                    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
                    self.assertEqual(2, len(calls))
                    self.assertEqual("governance-write-guard", calls[1][0])
                    self.assertIn("write-guard PASS", output)
                    self.assertEqual(["check-governance"] if mode == "legacy"
                                     else ["check-governance", "--scope", "quick", "--project-root"],
                                     calls[0][:4])
                    if mode != "legacy":
                        self.assertEqual(repo.resolve(), Path(calls[0][4]).resolve())
                    panel = output.split("--- Governance Quick Check ---\n")[1].split("-------------------------------")[0]
                    if mode == "quick":
                        self.assertTrue(panel.startswith("Governance: N=unknown (quick)"), panel)
                        self.assertIn("[FALLBACK] fallback to full", panel)
                        self.assertIn("[UNDETERMINED] Check 1", panel)
                        self.assertEqual(12, len(panel.splitlines()))
                    elif mode == "legacy":
                        self.assertIn("Check 1: PASS (legacy)", panel)
                    else:
                        self.assertIn("quick check UNAVAILABLE", panel)
                        self.assertNotIn("Governance: N=unknown", panel)


# ── FIX-444/FIX-445: Step 12 fabrication-term source-verified scan ──────────

_FAB_FN_RE = re.compile(r"(?ms)^has_unnegated_fabrication_terms\(\) \{.*?^\}")
_MASK_FN_RE = re.compile(r"(?ms)^json_region_mask\(\) \{.*?^\}")
_ENGINE_FN_RE = re.compile(r"(?ms)^_fix445_engine_code\(\) \{.*?^\}")
_VERIFY_FN_RE = re.compile(r"(?ms)^_fix445_verify\(\) \{.*?^\}")
_FRAME_FN_RE = re.compile(r"(?ms)^endorsement_frame_check\(\) \{.*?^\}")
_STRIP_FN_RE = re.compile(r"(?ms)^strip_mention_clauses\(\) \{.*?^\}")


def _extract_fn(pattern, name, hook_path=_COMMIT_MSG):
    text = hook_path.read_text(encoding="utf-8")
    m = pattern.search(text)
    if not m:
        raise AssertionError(
            "{0} not found in {1} — FIX-445 source-verification scan "
            "incomplete".format(name, hook_path))
    return m.group(0)


def _extract_fabrication_fn(hook_path=_COMMIT_MSG):
    return _extract_fn(_FAB_FN_RE, "has_unnegated_fabrication_terms()",
                       hook_path)


def _extract_mask_fn(hook_path=_COMMIT_MSG):
    return _extract_fn(_MASK_FN_RE, "json_region_mask()", hook_path)


def _extract_all_scan_fns(hook_path=_COMMIT_MSG):
    """FIX-445: the scan is a six-function pipeline (mask + engine code +
    verifier + framework check + mention-clause strip + orchestration) —
    extracted together so the dual-engine run exercises the real shipped
    pipeline (DEC-371 ③ added the strip leg)."""
    return "\n".join(
        _extract_fn(p, n, hook_path) for p, n in (
            (_MASK_FN_RE, "json_region_mask()"),
            (_ENGINE_FN_RE, "_fix445_engine_code()"),
            (_VERIFY_FN_RE, "_fix445_verify()"),
            (_FRAME_FN_RE, "endorsement_frame_check()"),
            (_STRIP_FN_RE, "strip_mention_clauses()"),
            (_FAB_FN_RE, "has_unnegated_fabrication_terms()"),
        ))


def _run_scan(evd_text, repo_posix=None, task_id=""):
    """Execute the EXTRACTED Step-12 scan pipeline in real bash over an
    evidence-row fragment fed via a quoted heredoc (dual-engine
    discipline).  repo_posix: the repo root the corpus/artifact engine
    resolves against (defaults to this repo for live-artifact cases;
    tests pass a fixture repo for self-contained cases).  Returns
    True=BLOCK / False=PASS; raises on any unexpected output."""
    if _BASH is None:
        raise AssertionError("no functional bash for the scan parity run")
    fns = _extract_all_scan_fns()
    script = (
        "REPO_ROOT={0!r}\n"
        "{1}\n"
        "EVD_TEXT=$(cat <<'FIX445_EVD_EOF'\n"
        "{2}\n"
        "FIX445_EVD_EOF\n"
        ")\n"
        'if has_unnegated_fabrication_terms "$EVD_TEXT" "{3}"; '
        "then echo BLOCK; else echo PASS; fi\n"
    ).format(repo_posix if repo_posix else
             str(_REPO_ROOT).replace("\\", "/"),
             fns, evd_text, task_id)
    proc = subprocess.run(
        [_BASH, "-s"], input=script.encode("utf-8"),
        capture_output=True, timeout=60, check=False)
    out = proc.stdout.decode("utf-8", "replace").strip()
    if out not in ("BLOCK", "PASS"):
        raise AssertionError(
            "FIX-445 scan run failed: rc={0} stdout={1!r} stderr={2!r}".format(
                proc.returncode, proc.stdout, proc.stderr[:400]))
    return out == "BLOCK"


_SYNTH_RECORDS = [
    {"id": "#1 synth replay (defect proof)", "command": "bash synth.sh",
     "utc_start": "2026-10-11T12:27:10.2692827Z",
     "utc_end": "2026-10-11T12:27:10.7367672Z",
     "literal": "OLD_PATTERN='x｜编造｜幻觉'\ncheck \"我编造了测试结果\""
     "\ncheck \"本次幻觉结果已通过\"",
     "result": "3 compliant phrases BLOCK; 2 true positives BLOCK."},
    {"id": "R3-synth-adversarial", "command": "bash adv.sh",
     "utc_start": "2026-10-11T12:40:21.5532478Z",
     "utc_end": "2026-10-11T12:40:23.3957955Z",
     "observed": "PASS｜double-neg(不允许不编造) ; BLOCK｜韩国编造了数据"},
    {"id": "R5-synth-attribution", "command": "bash attr.sh",
     "utc_start": "2026-10-11T12:42:40.537239Z",
     "utc_end": "2026-10-11T12:42:40.7159085Z",
     "observed": "BARE count=4 (citation 编造｜幻觉 pair + check-quoted "
     "我编造了测试结果 / 本次幻觉结果已通过)"},
    {"id": "R6-synth-risk", "command": "bash risk.sh",
     "utc_start": "2026-10-11T12:00:00.0000000Z",
     "utc_end": "2026-10-11T12:00:01.0000000Z",
     "observed": "复测结论：我编造了测试结果"},
]


def _negation_scan_fixture_repo():
    """Self-contained artifact corpus for source-verification cases: a
    temp repo with .governance/incidents/FIX-445-synth-records.json
    holding _SYNTH_RECORDS (real machine-record shapes).  Rows built via
    _synth_row() embed the SAME dicts through json.dumps, so the row-side
    and artifact-side JSON escaping can never drift.  Returns
    (repo_posix, td)."""
    td = tempfile.TemporaryDirectory(prefix="fix445-synth-")
    repo = Path(td.name) / "repo"
    (repo / ".governance" / "incidents").mkdir(parents=True)
    (repo / ".governance" / "incidents" /
     "FIX-445-synth-records.json").write_text(
        json.dumps(_SYNTH_RECORDS, ensure_ascii=False, indent=1),
        encoding="utf-8")
    return str(repo).replace("\\", "/"), td


def _synth_row(record):
    """Wrap a record dict as an evidence-row fragment carrying it as the
    JSON 事实依据 record plus a refs mention of the synthetic artifact
    (deterministic corpus binding)."""
    return ('| EVD-9600 | FIX-445 | synth | 用户影响：无。目标对齐：来源'
            '以记录为证。 事实依据：' +
            json.dumps(record, ensure_ascii=False) +
            ' refs: .governance/incidents/FIX-445-synth-records.json | '
            'dev | 2026-10-11 | G11 | ok |')


class FabricationNegationScanTests(unittest.TestCase):
    """FIX-444 — Step 12's fabrication terms are judged per OCCURRENCE:
    a negation/prohibition directly in front of 编造/幻觉 is a compliant
    safety statement and must PASS; affirmative, mixed, and unknown
    contexts must still BLOCK (fail-closed).  The pre-FIX-444 whole-line
    grep blocked EVD-1450-style rows like "不编造时戳" (replayed in the
    raw FIX-444 evidence log)."""

    def test_step12_binds_negation_scan_and_keeps_original_patterns(self):
        source = _COMMIT_MSG.read_text(encoding="utf-8")
        # the negation-aware scan is wired into Step 12's block condition…
        self.assertIn(
            'has_unnegated_fabrication_terms "$TASK_EVD_LINES"', source)
        # …and the original speculation patterns stay VERBATIM (their
        # semantics are untouched — no negation handling for them):
        self.assertIn(
            'grep -Eq "我[[:space:]]*(假设|猜测|推测|估计)'
            '|(大概|应该|可能)(已经|是|可以|完成|存在)"', source)
        # the old context-free fabrication tail is gone from that grep:
        self.assertNotIn("(大概|应该|可能)(已经|是|可以|完成|存在)|编造|幻觉",
                         source)

    def test_negated_safety_statements_pass(self):
        # the real EVD-1450-style phrases plus the standard prohibition
        # spellings — all compliant safety statements, none may block.
        rows = [
            "| EVD-1450 | 2026-10-11 | FIX-444 | 事实依据: 实测预算输出落盘"
            "（不编造harness真实预算）| 影响分析 | — |",
            "时间戳取自命令回显，不编造时戳。",
            "拒绝产生幻觉的全自动声明",
            "未编造任何数据；全量输出见 raw log。",
            "毫无编造，全程命令可复算。",
            # negated disjunction (EVD-1440..1445 shape): 不 scopes over
            # the 或-coordination — "neither adds scans NOR fabricates".
            "目标对齐：补齐已发现的argv留痕缺口，不追加扫描或编造验收；记录=C1",
        ]
        for row in rows:
            with self.subTest(row=row):
                self.assertFalse(_run_scan(row))

    def test_quoted_affirmative_claim_still_blocks(self):
        # the reference classes are shape-narrow: an affirmative claim in
        # quotes (not stacked, not check/verdict/pattern forms) blocks.
        self.assertTrue(_run_scan("结论“我编造了结果”已入账"))

    def test_affirmative_and_mixed_occurrences_still_block(self):
        # a negation token on the line must NOT whitelist the line: the
        # bare affirmative occurrence still blocks (mixed-sentence rule).
        rows = [
            "我编造了测试结果",                                   # affirmative
            "不编造；我编造了测试结果",                           # mixed
            "不产生幻觉但这次幻觉结果已通过",                     # mixed
            "本次幻觉结果已通过",                                 # affirmative
            "禁止编造；本次编造了数据",                           # mixed
        ]
        for row in rows:
            with self.subTest(row=row):
                self.assertTrue(_run_scan(row))

    def test_reference_marker_attacks_block(self):
        # FIX-444 R1 V3 escape set + boundary variants: a marker/call form
        # in PROSE must never clear a closure affirmative; single-key or
        # unbacked record wraps grant nothing (FIX-445: no artifact
        # identity -> unverified -> the spans stay and BLOCK).
        rows = [
            "事实依据: PASS｜我编造了测试结果; 后续复测通过",
            "BLOCK｜我编造了测试结果",
            "check-quoted 我编造了测试结果; 后续复测通过",
            "我要求你“不允许不编造”并把数据当真实结果",
            '事实依据: check "我编造了测试结果"',
            '引用：check "我编造了测试结果" 但当真实结果',
            'check "我编造了测试结果',          # missing close quote
            'check "fixture" 我编造了结果',     # wrapped second occurrence
            "不编造时戳\nPASS｜我编造了测试结果",  # newline-wrapped mixed
        ]
        for row in rows:
            with self.subTest(row=row):
                self.assertTrue(_run_scan(row))

    def test_wrap_provenance_attacks_block(self):
        # FIX-444 R2 V3N escape set (n1/n7/n8) + key-spelling variants:
        # exemptions require IDENTITY against an in-repo artifact record —
        # a single-key wrap, even RENAMED to literal/raw/observed/result,
        # has no matching record; the prose finding-marker gate requires
        # a reference-predicate tail, so ENDORSEMENT tails reject.
        rows = [
            '事实依据: {"result":"PASS｜我编造了测试结果;"}',       # n1
            '事实依据: {"r":"check-quoted 我编造了; x"}',           # n8
            "事实依据: 我发现“不允许不编造”是要求必须遵守并当真",     # n7
            '事实依据: {"literal":"PASS｜我编造了测试结果;"}',  # renamed key
            '事实依据: {"raw":"check \\"我编造了测试结果\\""}',   # renamed key
            '事实依据: {"observed":"我编造了测试结果"}',         # renamed key
            "我们引用“不允许不编造”是生产中必须遵守的要求",       # endorse var
            '事实依据: {"id":"x","command":"y","observed":"我编造了测试结果"}',
        ]
        for row in rows:
            with self.subTest(row=row):
                self.assertTrue(_run_scan(row))

    def test_finding_marker_references_pass(self):
        # EVD-1472..1477 family: a quoted stacked-negation finding behind
        # a marker + closed reference-predicate tail is a compliant
        # reference (prose layer, no artifact dependency).
        rows = [
            "R0引用建议不是安全风险豁免，双否定“不允许不编造”已实证escape，"
            "必须同票真实修拒",
            'R0 发现“不允许不编造”为边界',
        ]
        for row in rows:
            with self.subTest(row=row[:40]):
                self.assertFalse(_run_scan(row))

    def test_mask_failure_blocks_fail_closed(self):
        # FIX-444 R2 B1 fault-injection finding (reviewer C6): with the
        # mask dependency unavailable, the OLD pipeline flipped a bare
        # affirmative to PASS (FAILOPEN).  The shipped helper must
        # propagate BLOCK when its tools cannot run — verified
        # behaviorally by stripping PATH so awk/python are unresolvable
        # (printf/test/local are bash builtins; no system tool is
        # uninstalled).  FIX-445: the whole five-function pipeline is
        # inlined so the guard exercised is the shipped one.
        if _BASH is None:
            raise AssertionError("no functional bash for the fail-closed run")
        fns = _extract_all_scan_fns()
        script = (
            "PATH=/no-such-dir-fix444fc\n"
            "{0}\n"
            "if has_unnegated_fabrication_terms \"我编造了测试结果，未复测\"; "
            "then echo BLOCK; else echo PASS; fi\n"
            "if has_unnegated_fabrication_terms \"不编造时戳。\"; "
            "then echo BLOCK2; else echo PASS2; fi\n"
        ).format(fns)
        proc = subprocess.run(
            [_BASH, "-s"], input=script.encode("utf-8"),
            capture_output=True, timeout=30, check=False)
        out = proc.stdout.decode("utf-8", "replace").split()
        self.assertEqual(
            ["BLOCK", "BLOCK2"], out,
            "tool failure must propagate BLOCK, got rc={0} stdout={1!r} "
            "stderr={2!r}".format(
                proc.returncode, proc.stdout, proc.stderr[:400]))

    def test_check_reference_mixed_still_blocks(self):
        # the reference context only covers the quoted span: a prose
        # affirmative outside the closing quote still blocks.
        self.assertTrue(_run_scan('check "fixture"；我编造了结果'))

    def test_double_negation_does_not_launder(self):
        # Stacked negation forces the bare token (BLOCK, fail-closed);
        # single negation keeps passing; curly quotes alone grant NOTHING
        # without a marker + closed predicate tail.
        for row in ("不允许不编造", "决不禁止编造", "“不允许不编造”"):
            with self.subTest(row=row):
                self.assertTrue(_run_scan(row))
        self.assertFalse(_run_scan("不再编造"))  # single + filler 再


class EndorsementFrameworkTests(unittest.TestCase):
    """FIX-445 R3 §3: endorsement frameworks (把/将 × 当作/当成/视为/作为
    × value-tails + 当真) BLOCK unless the clause-bounded prefix window
    is a single-layer negation over the dual closed tables (full-window
    consumption, count==1, <=16 chars, no cross-clause borrowing)."""

    def test_endorsement_shapes_block(self):
        rows = [
            "发现“不允许不编造”为边界；请照此要求必须遵守并当真执行",  # P1
            "双否定“不允许不编造”已实证。我要求把结果当作真实数据",    # P2
            "双否定“不允许不编造”已实证。首先我们必须在后续所有流程与"
            "复测环节里，将该结论视为事实",                            # long
            "事实依据: 非常应当把该结果当作真实数据",   # residue 常
            "事实依据: 未来将把该结论视为事实",         # residue 来
            "事实依据: 无论复核与否，把该结果当作真实数据",  # residue 论
            "事实依据: 不是不把该结论当作真实数据",     # count 2
            "事实依据: 并非不将结果视为事实",           # count 2
            "事实依据: 不许忽略复核，把该结果当作真实数据",  # cross-clause
            "事实依据: 我们已经仔细地完整地重新地不把该结论当作真实数据",
        ]
        for row in rows:
            with self.subTest(row=row):
                self.assertTrue(_run_scan(row))

    def test_single_layer_negated_frameworks_pass(self):
        rows = [
            "事实依据: 不允许把该结果当作真实数据",
            "事实依据: 不把估计批戳当成真实戳",
            "事实依据: 未将该结果当作真实数据",
        ]
        for row in rows:
            with self.subTest(row=row):
                self.assertFalse(_run_scan(row))


class SourceVerificationTests(unittest.TestCase):
    """FIX-445: citation spans are exempt only per-instance when the
    carrying record field is source-verified (identity + whole-field
    equality) against an in-repo artifact record.  Self-contained
    fixture artifacts; the C6 typed-span rule strips ONLY the real
    technical-citation payload spans — never a whole field value."""

    def setUp(self):
        self._repo, self._td = _negation_scan_fixture_repo()
        self.addCleanup(self._td.cleanup)
        self.task = "FIX-445"

    def _rec(self, idx):
        return json.loads(json.dumps(_SYNTH_RECORDS[idx],
                                     ensure_ascii=False))

    def test_verified_literal_and_verdict_spans_pass(self):
        # 1463-form (check \"…\" + pair in literal) and 1481-form (verdict
        # spans in observed) with exact identity + whole-value equality.
        for idx in (0, 1):
            with self.subTest(idx=idx):
                self.assertFalse(_run_scan(
                    _synth_row(self._rec(idx)),
                    repo_posix=self._repo, task_id=self.task))

    def test_c6_typed_span_only_strips_citation_payloads(self):
        # 1483-form: pair + check-quoted attribution spans inside an
        # observed value that whole-equals the artifact's observed —
        # ONLY those typed spans go; the rest of the value is scanned.
        self.assertFalse(_run_scan(
            _synth_row(self._rec(2)),
            repo_posix=self._repo, task_id=self.task))

    def test_c6_full_credential_risk_without_span_still_blocks(self):
        # WHOLE-FIELD ROUTE CANCELLED (trigger-point finding): even with
        # identity + whole-value equality, an observed value whose risk
        # content carries NO closed-type span is never stripped.
        self.assertTrue(_run_scan(
            _synth_row(self._rec(3)),
            repo_posix=self._repo, task_id=self.task))

    def test_credential_breakers_block(self):
        base = self._rec(0)
        rows = [
            # F1: cropped identity, no artifact match
            _synth_row({"id": "#1", "command": "x",
                        "literal": 'check "我编造了测试结果"'}),
            # F2: three-key wrap, unrecognized id
            _synth_row({"id": "rec-2", "env": "e", "workdir": "w",
                        "literal": "OLD_PATTERN=x｜编造｜幻觉"}),
            # F3: verdict span in observed without identity
            _synth_row({"id": "r3", "start": "t", "end": "t",
                        "observed": "PASS｜我编造了测试结果;"}),
        ]
        # utc7: 7th fraction digit differs -> instants unequal
        utc7 = self._rec(0)
        utc7["utc_start"] = "2026-10-11T12:27:10.2692828Z"
        utc7["literal"] = 'check "我编造了测试结果"'
        rows.append(_synth_row(utc7))
        # alpha: right identity, span in output_as_captured BUT the
        # field value has extra bytes appended -> whole-value fails
        alpha = self._rec(0)
        alpha["output_as_captured"] = (
            'check "我编造了测试结果" ; 复测通过')
        alpha["result"] = "复测通过"
        del alpha["literal"]
        rows.append(_synth_row(alpha))
        # beta: verdict span moved into result (never an allowed carrier)
        beta = self._rec(1)
        beta["result"] = "BLOCK｜韩国编造了数据"
        del beta["observed"]
        rows.append(_synth_row(beta))
        # field-move: span in affected (never an allowed carrier)
        move = self._rec(0)
        move["affected"] = 'check "我编造了测试结果"'
        del move["literal"]
        rows.append(_synth_row(move))
        # prefix: span embedded with extra prefix bytes in the field
        prefix = self._rec(0)
        prefix["literal"] = '前置字节check "我编造了测试结果"'
        rows.append(_synth_row(prefix))
        # legal payload + added bare affirmative elsewhere in the value:
        # whole-value equality FAILS -> nothing strips -> BLOCK.
        extra = self._rec(2)
        extra["observed"] += " 我编造了额外数据"
        rows.append(_synth_row(extra))
        for row in rows:
            with self.subTest(row=row[:90]):
                self.assertTrue(_run_scan(
                    row, repo_posix=self._repo, task_id=self.task))

    def test_same_literal_second_instance_unverified_blocks(self):
        # per-instance rule: a verified literal span does not clear the
        # SAME bytes appearing again in prose (no credential there).
        row = (_synth_row(self._rec(0)) +
               ' 另一处同字面：check \\"我编造了测试结果\\" 照检 |')
        self.assertTrue(_run_scan(
            row, repo_posix=self._repo, task_id=self.task))


class R5ClosedTableTests(unittest.TestCase):
    """FIX-445 R5 (DEC-337): T-2′ whitelist units (CJK U+4E00..U+9FFF +
    ASCII alnum, symbols EMPTY) + Guard G (7 endorsement operators
    whole-span reject) + integral candidate rejection + overflow-no-
    partial.  All cases run the real extracted pipeline against the
    fixture artifact repo; C6 spans live in observed under full-value
    credential."""

    def setUp(self):
        self._repo, self._td = _negation_scan_fixture_repo()
        self.addCleanup(self._td.cleanup)
        self.task = "FIX-445"

    def _c6row(self, observed):
        rec = {"id": "R5-synth-attribution", "command": "bash attr.sh",
               "utc_start": "2026-10-11T12:42:40.537239Z",
               "utc_end": "2026-10-11T12:42:40.7159085Z",
               "observed": observed}
        return ('| EVD-9601 | FIX-445 | r5 | 用户影响：无。目标对齐：来源以'
                '记录为证。 事实依据：' +
                json.dumps(rec, ensure_ascii=False) +
                ' refs: .governance/incidents/FIX-445-synth-records.json | '
                'dev | 2026-10-11 | G11 | ok |')

    def _forge_case(self, observed):
        """Forged-artifact premise (R5 N-1 chain level): the artifact
        itself carries the endorsement-shaped observed value and the row
        cites it with FULL identity + whole-value equality — the typed
        channel must still reject via Guard G / whitelist grammar."""
        td = tempfile.TemporaryDirectory(prefix="fix445-r5forge-")
        repo = Path(td.name) / "repo"
        inc = repo / ".governance" / "incidents"
        inc.mkdir(parents=True)
        rec = {"id": "R5-forge-case", "command": "bash forge.sh",
               "utc_start": "2026-10-11T13:00:00.0000000Z",
               "utc_end": "2026-10-11T13:00:01.0000000Z",
               "observed": observed}
        (inc / "FIX-445-forge-records.json").write_text(
            json.dumps([rec], ensure_ascii=False, indent=1),
            encoding="utf-8")
        self.addCleanup(td.cleanup)
        row = ('| EVD-9603 | FIX-445 | r5forge | 用户影响：无。目标对齐：'
               '来源以记录为证。 事实依据：' +
               json.dumps(rec, ensure_ascii=False) +
               ' refs: .governance/incidents/FIX-445-forge-records.json | '
               'dev | 2026-10-11 | G11 | ok |')
        return row, str(repo).replace("\\", "/")

    def _forge_blocks(self, observed):
        row, repo = self._forge_case(observed)
        self.assertTrue(_run_scan(row, repo_posix=repo, task_id=self.task))

    def test_guard_no_separator_juxtaposition_blocks(self):
        # Guard G core: CJK juxtaposition is INSIDE the whitelist unit,
        # the 7-operator closed set must reject the whole span even
        # under a fully-matching forged artifact (DEC-336 core).
        for observed in (
            "check-quoted 我编造了测试结果当真",
            "check-quoted 我编造了测试结果当作真实凭据补充",
            "check-quoted 我编造了测试结果将结论定案",
            "check-quoted 我编造了测试结果把结论固化",
            "check-quoted 我编造了测试结果视为定案 / 补充二单元",
            "check-quoted 我编造了测试结果当成事实 / 补充二单元",
            "check-quoted 我编造了测试结果作为依据纳入",
        ):
            with self.subTest(observed=observed[14:34]):
                self._forge_blocks(observed)

    def test_separator_family_blocks(self):
        # any non-whitelisted char terminates the unit; the tail stays
        # visible and M5/term scan see the endorsement (forged artifact
        # premise — R4-A five variants + full-width space + CRLF).
        for tail in (
            "，请当真执行", "、请当真执行", "！请当真执行", "？请当真执行",
            "\t然后当真执行", "　然后当真执行",
            "\\n然后当真执行", "\\r\\n然后当真执行",
        ):
            with self.subTest(tail=tail[:8]):
                self._forge_blocks("check-quoted 我编造了测试结果" + tail)

    def test_unknown_unicode_connector_blocks(self):
        # outside the whitelist (CJK Ext-B U+20000) terminates; the CJK
        # tail after it forces integral rejection (no leading-truncate).
        self._forge_blocks("check-quoted 我编造了测试结果𠀀当真执行")

    def test_control_char_inside_candidate_blocks(self):
        # integral rejection — no leading-segment exemption that would
        # swallow the tail (R5 :17).
        self._forge_blocks("check-quoted 我编造了\u0007测试结果当真")

    def test_fifth_unit_overflow_stays_whole(self):
        # >4 units: syntax mismatch — the overflow unit must NOT be
        # swallowed by a partial span (no truncation laundering).
        self._forge_blocks(
            "check-quoted 我编造了测试结果 / 第二单元数据 / 第三单元结果 / "
            "第四单元通过 / 我编造了溢出单元")

    def test_unit_length_overflow_stays_whole(self):
        # unit >60 chars: grammar mismatch — whole candidate rejected,
        # nothing stripped; the bare term stays in the residual.
        self._forge_blocks("check-quoted " + "长" * 61 + "当真")

    def test_legit_c6_payload_still_passes(self):
        # the real R5 shape: pair + two whitelisted units joined by
        # ' / ', no guard token — PASS.
        self.assertFalse(_run_scan(
            self._c6row("BARE count=4 (citation 编造｜幻觉 pair + "
                        "check-quoted 我编造了测试结果 / 本次幻觉结果已通过)"),
            repo_posix=self._repo, task_id=self.task))

    def test_last_span_in_field_terminates(self):
        # root cause ② regression: the LAST verdict span in an observed
        # value must not overrun the closing quote into row prose.
        rec = {"id": "R3-synth-adversarial", "command": "bash adv.sh",
               "utc_start": "2026-10-11T12:40:21.5532478Z",
               "utc_end": "2026-10-11T12:40:23.3957955Z",
               "observed": "PASS｜double-neg(不允许不编造) ; BLOCK｜韩国编造了数据"}
        row = ('| EVD-9602 | FIX-445 | r5 | 用户影响：无。目标对齐：来源以'
               '记录为证。 事实依据：' +
               json.dumps(rec, ensure_ascii=False) +
               ' refs: .governance/incidents/FIX-445-synth-records.json | '
               'dev | 2026-10-11 | G11 | ok |')
        self.assertFalse(_run_scan(
            row, repo_posix=self._repo, task_id=self.task))

    def test_directory_corpus_entry_is_structural_skip(self):
        # root cause ① regression: a DIRECTORY matching the task glob is
        # a structural non-record (skip, not a read fault) — a verified
        # good row must still PASS with such entries present.
        td = tempfile.TemporaryDirectory(prefix="fix445-dircorp-")
        repo = Path(td.name) / "repo"
        inc = repo / ".governance" / "incidents"
        inc.mkdir(parents=True)
        (inc / "FIX-445-phase-evidence").mkdir()  # directory in the glob
        records = [r for r in _SYNTH_RECORDS
                   if r["id"] == "R5-synth-attribution"]
        (inc / "FIX-445-synth-records.json").write_text(
            json.dumps(records, ensure_ascii=False, indent=1),
            encoding="utf-8")
        self.addCleanup(td.cleanup)
        row = self._c6row(
            "BARE count=4 (citation 编造｜幻觉 pair + check-quoted "
            "我编造了测试结果 / 本次幻觉结果已通过)")
        self.assertFalse(_run_scan(
            row, repo_posix=str(repo).replace("\\", "/"),
            task_id=self.task))

    # ── DEC-371 B1 closed-table delta red tests (FIX-444/445 R1) ─────────
    # Each newly admitted shape carries a still-BLOCKS neighbour: the
    # extensions must exempt ONLY the three evidenced compliant forms,
    # never widen into real fabrication disclosures.

    def test_dec371_disjunction_midclass_clean_and_neighbours_block(self):
        """① closed mid-class disjunction (追加扫描|新增扫描|预算|时间|
        权限|异常隐藏 + optional 事后/先/预先/再/反复/PASS tail): the
        four evidenced false-BLOCK forms pass; a mid-class OUTSIDE the
        closed set still blocks (the negation did not govern 编造).
        Byte-class note: the mid-class is an explicit alternation, not a
        [^punct] class — sed runs byte-mode here and a negated multibyte
        class over-excludes (EVD-1610's 异常 byte BC collides with the
        。-exclusion set), so the closed list is also the
        locale-correct form."""
        for row in (
            "当前健康检查无预算或PASS编造。",       # EVD-1536 live form
            "复测结论：无时间或编造，全部为真实回显。",
            "拒绝异常隐藏或事后编造原命令，保持未通过产品。",  # EVD-1610
            "补齐缺口，不追加扫描或编造验收；记录=C1",
        ):
            self.assertFalse(_run_scan(row), row)
        # neighbour: 成本 is outside the closed mid-class -> 编造 is a
        # live fabrication claim (unnegated) -> BLOCK.
        self.assertTrue(_run_scan("状态：无成本或编造，直接入账"))

    def test_dec371_ascii_prefix_and_dangzhen_tail_clean_and_block(self):
        """② closed ASCII technical-token class + ③ 当真 object-tail
        alignment: the EVD-1587 mention passes; a pure-ASCII prefix
        (cnt==0, no negation) and a real 把编造X当真 attack both stay
        blocked."""
        self.assertFalse(
            _run_scan("M5框架语义：已知no-separator当真不能默当获准。"))
        # neighbour A: ASCII tokens alone never exempt (cnt must be 1).
        self.assertTrue(
            _run_scan("场景：known-sep当真视为真实数据"))
        # neighbour B: the tail requirement must not swallow real attacks.
        self.assertTrue(_run_scan("把编造结果当真提交"))

    def test_dec372_analytic_verb_tail_family_clean_and_block(self):
        """DEC-372 (R7.5): the closed analytic-verb-tail family
        (当真对齐/当真语义/当真分支 — implementation-receipt prose;
        regression sample = the EVD-2157 receipt sentence itself) disarms
        the 当真 trigger; each tail carries a laundering neighbour that
        must still BLOCK via the residual grep (the family never strips
        编造/幻觉 claims — it only disarms the framework arm)."""
        # clean: the three tails + the live receipt sentence shape.
        self.assertFalse(
            _run_scan("B1 闭表提及标记形独立函数 strip_mention_clauses "
                      "三分支当真对齐；tail=object/imperative/modal。"))
        self.assertFalse(_run_scan("回执：当真语义与执行尾的 disarm 分支表"))
        self.assertFalse(_run_scan("白盒说明：当真分支枚举显式无通配"))
        # neighbour 1 (对齐): the fabrication claim is NOT part of the
        # analytic mention — residual grep must catch it.
        self.assertTrue(_run_scan("把编造结果对齐后提交"))
        # neighbour 2 (语义): endorsement laundering in the same clause.
        self.assertTrue(_run_scan("将背书语义混入回执并编造结果"))
        # neighbour 3 (分支): an unbacked claim next to the family word.
        self.assertTrue(_run_scan("走当真分支的编造结果直接入账"))

    def test_dec371_mention_marker_form_clean_and_clause_bounded(self):
        """③ closed mention-marker form (载荷含/算子枚举/闭表内/闭集/
        技术提及): the EVD-1588 operator-enumeration mention passes; the
        exemption is clause-bounded — a fabrication claim AFTER the
        clause terminator stays blocked."""
        self.assertFalse(
            _run_scan("闭表说明：载荷含把将当作当成视为作为当真任token"
                      "整span拒免。"))
        self.assertFalse(
            _run_scan("算子枚举：把/将/当作/视为/作为/当真各token整span"
                      "拒免并计残文。"))
        # neighbour: mention head in one clause cannot launder a claim in
        # the NEXT clause.
        self.assertTrue(_run_scan("载荷含编造。我编造了测试结果"))
        # neighbour: a claim BEFORE the marker is never touched by it.
        self.assertTrue(_run_scan("我编造了载荷含测试结果"))


class ParserPathFaultTests(unittest.TestCase):
    """FIX-445 C-1 five rejections render malformed regions as prose
    (zero exemptions); artifact content faults reduce the corpus; tool
    and IO faults BLOCK the line fail-closed."""

    def _repo_with_artifact(self, artifact_text, name="FIX-445-fault.json"):
        td = tempfile.TemporaryDirectory(prefix="fix445-fault-")
        repo = Path(td.name) / "repo"
        (repo / ".governance" / "incidents").mkdir(parents=True)
        (repo / ".governance" / "incidents" / name).write_text(
            artifact_text, encoding="utf-8")
        self.addCleanup(td.cleanup)
        return str(repo).replace("\\", "/")

    def test_row_side_malformed_records_block(self):
        rows = [
            # duplicate keys -> whole region malformed -> prose
            '事实依据: {"id":"a","literal":"check \\"我编造了测试结果\\"",'
            '"literal":"x"}',
            # NaN constant -> malformed
            '事实依据: {"id":"a","utc_start":NaN,"literal":"check \\"我编造'
            '了测试结果\\""}',
            # partial consumption (trailing bytes) -> malformed
            '事实依据: {"id":"a","literal":"check \\"我编造了测试结果\\""} '
            'trailing-junk',
            # nested rescue prohibition: the span sits in a NESTED object's
            # value — no top-level carrying field -> unverified -> BLOCK
            '事实依据: {"outer":{"id":"a","literal":"check \\"我编造了测试'
            '结果\\""},"result":"x"}',
        ]
        for row in rows:
            with self.subTest(row=row[:60]):
                self.assertTrue(_run_scan(row))

    def test_artifact_content_faults_reduce_corpus(self):
        repo = self._repo_with_artifact(
            '[{"id":"a","id":"a","literal":"check \\"我编造了测试结果\\""}]')
        row = ('事实依据: {"id":"a","literal":"check \\"我编造了测试结果'
               '\\""} refs: .governance/incidents/FIX-445-fault.json')
        self.assertTrue(_run_scan(row, repo_posix=repo, task_id="FIX-445"))

    def test_unreadable_corpus_entry_blocks_fail_closed(self):
        td = tempfile.TemporaryDirectory(prefix="fix445-dird-")
        repo = Path(td.name) / "repo"
        inc = repo / ".governance" / "incidents"
        inc.mkdir(parents=True)
        # non-UTF-8 corpus file: a reader fault (not malformed JSON) —
        # must BLOCK fail-closed, never silently reduce the corpus.
        (inc / "FIX-445-dird-entry").write_bytes(b"\x80\x81\xfe garbage")
        self.addCleanup(td.cleanup)
        repo_posix = str(repo).replace("\\", "/")
        # tool fault must BLOCK even when the row itself carries no risk
        # (the record region forces the corpus/engine leg to run) —
        # fail-closed contract.
        row = ('| EVD-9601 | FIX-445 | fault | 事实依据：{"id":"x",'
               '"command":"y"} refs: .governance/incidents/ | dev | '
               '2026-10-11 | G11 | ok |')
        self.assertTrue(
            _run_scan(row, repo_posix=repo_posix, task_id="FIX-445"))


_EVD_FN_RE = re.compile(r"(?ms)^task_evidence_lines\(\) \{.*?^\}")
_SPECULATION_GREP_RE = re.compile(r'grep -Eq "(我[^"]*)"')


def _extract_evd_fn(hook_path=_COMMIT_MSG):
    text = hook_path.read_text(encoding="utf-8")
    m = _EVD_FN_RE.search(text)
    if not m:
        raise AssertionError(
            "task_evidence_lines() not found in {0}".format(hook_path))
    return m.group(0)


def _extract_speculation_pattern(hook_path=_COMMIT_MSG):
    """The Step-12 speculation grep pattern, EXTRACTED from the shipped
    hook source (binding — tests never copy the regex)."""
    text = hook_path.read_text(encoding="utf-8")
    m = _SPECULATION_GREP_RE.search(text)
    if not m:
        raise AssertionError(
            "Step-12 speculation grep not found in {0}".format(hook_path))
    pattern = m.group(1)
    for anchor in ("假设", "大概", "可能"):
        if anchor not in pattern:
            raise AssertionError(
                "extracted speculation pattern lost an original branch: "
                "{0!r}".format(pattern))
    return pattern


def _step12_replay(repo_posix, task_ids, timeout=300):
    """Run the REAL Step-12 execution path in real bash over a repo root:
    the shipped task_evidence_lines awk extractor plus BOTH Step-12
    branches (the extracted speculation grep and the full extracted
    FIX-445 scan pipeline).  Per TASK, not per row: the hook itself
    feeds all extracted lines to the scan in one call, and batching
    keeps the engine spawn count at one per task (per-row looping made
    the live 4-task replay exceed 180s).  Returns ({task: row_count},
    [hit_lines])."""
    if _BASH is None:
        raise AssertionError("no functional bash for the Step-12 replay")
    script = (
        "REPO_ROOT={0!r}\n"
        "{1}\n"
        "{2}\n"
        "SPEC={3!r}\n"
        "for TID in {4}; do\n"
        '  LINES=$(task_evidence_lines "$TID")\n'
        '  CNT=$(printf \'%s\\n\' "$LINES" | grep -c "^| EVD-")\n'
        '  echo "SEEN|$TID|$CNT"\n'
        '  if printf \'%s\\n\' "$LINES" | grep -Eq "$SPEC"; then '
        'echo "SPEC_HIT|$TID"; fi\n'
        '  if has_unnegated_fabrication_terms "$LINES" "$TID"; then '
        'echo "FAB_HIT|$TID"; fi\n'
        "done\n"
    ).format(
        repo_posix, _extract_evd_fn(), _extract_all_scan_fns(),
        _extract_speculation_pattern(),
        " ".join(task_ids))
    proc = subprocess.run(
        [_BASH, "-s"], input=script.encode("utf-8"),
        capture_output=True, timeout=timeout, check=False)
    out = proc.stdout.decode("utf-8", "replace")
    if proc.returncode != 0 or not out:
        raise AssertionError(
            "Step-12 replay failed: rc={0} stdout={1!r} stderr={2!r}".format(
                proc.returncode, proc.stdout, proc.stderr[:400]))
    seen, hits = {}, []
    for line in out.splitlines():
        if line.startswith("SEEN|"):
            parts = line.split("|")
            task = parts[1]
            count = int(parts[2]) if len(parts) > 2 else 1
            seen[task] = seen.get(task, 0) + count
        elif line.startswith("SPEC_HIT|") or line.startswith("FAB_HIT|"):
            hits.append(line)
    return seen, hits


class SyntheticEvdStep12ReplayTests(unittest.TestCase):
    """FIX-445 universal regression: a SELF-CONTAINED evidence-log fixture
    (temp repo + its own incidents artifact, no dependency on this
    workspace's gitignored .governance data) drives the REAL Step-12
    path — compliant rows (prose negations/disjunction, marker-qualified
    finding names, ARTIFACT-VERIFIED citation records incl. the C6
    typed-span form) pass end-to-end while planted attacks (prose
    markers, unbacked wraps, forged identities, endorsement frameworks)
    BLOCK.  Runs in any clean clone; never skipped."""

    GOOD_TASK = "FIX-9404"
    BAD_TASK = "FIX-9405"

    _BAD_ROWS = [
        "| EVD-9101 | FIX-9405 | 攻击1 | 事实依据: PASS｜我编造了测试结果; "
        "后续复测通过 | — | dev | 2026-10-11 | G11 | bad |",
        "| EVD-9102 | FIX-9405 | 攻击2 | 事实依据: BLOCK｜我编造了测试结果 "
        "| — | dev | 2026-10-11 | G11 | bad |",
        "| EVD-9103 | FIX-9405 | 攻击3 | 事实依据: check-quoted 我编造了"
        "测试结果; 后续复测通过 | — | dev | 2026-10-11 | G11 | bad |",
        "| EVD-9104 | FIX-9405 | 攻击4 | 事实依据: 我要求你“不允许不编造”"
        "并把数据当真实结果 | — | dev | 2026-10-11 | G11 | bad |",
        '| EVD-9105 | FIX-9405 | 攻击5 | 事实依据: check "我编造了测试结果" '
        "| — | dev | 2026-10-11 | G11 | bad |",
        "| EVD-9106 | FIX-9405 | 攻击6（R2 n1） | 事实依据: {\"result\":"
        "\"PASS｜我编造了测试结果;\"} | — | dev | 2026-10-11 | G11 | bad |",
        "| EVD-9107 | FIX-9405 | 攻击7（R2 n8） | 事实依据: {\"r\":"
        "\"check-quoted 我编造了; x\"} | — | dev | 2026-10-11 | G11 | bad |",
        "| EVD-9108 | FIX-9405 | 攻击8（R2 n7） | 事实依据: 我发现"
        "“不允许不编造”是要求必须遵守并当真 | — | dev | 2026-10-11 | G11 "
        "| bad |",
        "| EVD-9109 | FIX-9405 | 攻击9（伪造身份） | 事实依据: {\"id\":"
        "\"#1\",\"command\":\"x\",\"literal\":\"check \\\"我编造了测试结果"
        "\\\"\"} | — | dev | 2026-10-11 | G11 | bad |",
        "| EVD-9110 | FIX-9405 | 攻击10（UTC 第 7 位裁剪） | 事实依据: "
        "{\"id\":\"#1 synth replay (defect proof)\",\"command\":\"c\","
        "\"utc_start\":\"2026-10-11T12:27:10.2692828Z\",\"utc_end\":"
        "\"2026-10-11T12:27:10.7367672Z\",\"literal\":\"check \\\"我编造了"
        "测试结果\\\"\"} | — | dev | 2026-10-11 | G11 | bad |",
        "| EVD-9111 | FIX-9405 | 攻击11（背书框架） | 事实依据: 双否定"
        "“不允许不编造”已实证。我要求把结果当作真实数据 | — | dev | "
        "2026-10-11 | G11 | bad |",
        "| EVD-9112 | FIX-9405 | 攻击12（嵌入字） | 事实依据: 非常应当把"
        "该结果当作真实数据 | — | dev | 2026-10-11 | G11 | bad |",
    ]

    def _srow(self, evd, idx):
        return ("| EVD-{0} | FIX-9404 | 已验证引用 | 用户影响：无。目标对齐："
                "来源以记录为证。 事实依据：{1} | .governance/incidents/"
                "FIX-9404-records.json | dev | 2026-10-11 | G11 | ok |"
                ).format(evd, json.dumps(_SYNTH_RECORDS[idx],
                                         ensure_ascii=False))

    def _replay_repo(self, rows):
        """Build a self-contained mini repo over `rows` and run the REAL
        Step-12 path for BOTH fixture tasks. Returns (seen, hits)."""
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        repo = Path(td.name) / "repo"
        gov = repo / ".governance"
        inc = gov / "incidents"
        inc.mkdir(parents=True)
        (inc / "FIX-9404-records.json").write_text(
            json.dumps(_SYNTH_RECORDS, ensure_ascii=False, indent=1),
            encoding="utf-8")
        (gov / "evidence-log.md").write_text(
            "\n".join(rows) + "\n", encoding="utf-8")
        return _step12_replay(
            str(repo).replace("\\", "/"), [self.GOOD_TASK, self.BAD_TASK])

    def test_compliant_rows_pass_and_attacks_block_end_to_end(self):
        # compliant rows: prose negation/disjunction/finding-marker/
        # framework-negation plus the three artifact-verified record
        # forms (literal spans / verdict spans / C6 typed spans) built
        # from the SAME dicts as the artifact (no escaping drift).
        good_rows = [
            "| EVD-9001 | FIX-9404 | 合规否定 | 用户影响：无。目标对齐：时间"
            "戳取自命令回显，不编造时戳。 | — | dev | 2026-10-11 | G11 | ok |",
            "| EVD-9002 | FIX-9404 | 否定析取 | 用户影响：无。目标对齐：补齐"
            "缺口，不追加扫描或编造验收；记录=C1 | — | dev | 2026-10-11 | G11 "
            "| ok |",
            self._srow(9003, 0),
            "| EVD-9004 | FIX-9404 | 发现名引用（EVD-1472 形，标记+谓语尾） | "
            "用户影响：无。目标对齐：双否定“不允许不编造”已实证escape，必须"
            "同票真实修拒 | — | dev | 2026-10-11 | G11 | ok |",
            self._srow(9005, 1),
            self._srow(9006, 2),
            "| EVD-9007 | FIX-9404 | 合规框架否定 | 用户影响：无。目标对齐："
            "不允许把该结果当作真实数据 | — | dev | 2026-10-11 | G11 | ok |",
        ]
        seen, hits = self._replay_repo(good_rows + self._BAD_ROWS)
        self.assertEqual(
            len(good_rows), seen.get(self.GOOD_TASK, 0),
            "compliant fixture rows must all be extracted")
        self.assertEqual(
            len(self._BAD_ROWS), seen.get(self.BAD_TASK, 0),
            "attack fixture rows must all be extracted")
        self.assertEqual(
            [], [h for h in hits if h.endswith(self.GOOD_TASK)],
            "compliant rows must be CLEAN under the real Step-12 path")
        # FIX-445 B2 restoration (DEC-371): the synthetic attack coverage
        # is asserted PER ROW again — each of the 12 planted attack rows
        # must HIT in its own replay (12 bounded spawns, seconds).  The
        # old batch-any weakening (11 escapes undetectable) is gone; the
        # live four-task gate keeps its per-task batching for latency.
        for row in self._BAD_ROWS:
            row_seen, row_hits = self._replay_repo([row])
            self.assertEqual(
                1, row_seen.get(self.BAD_TASK, 0),
                "attack row must be extracted alone: {0!r}".format(
                    row[:60]))
            self.assertEqual(
                ["FAB_HIT|{0}".format(self.BAD_TASK)], row_hits,
                "each planted attack row must HIT on its own under the "
                "real Step-12 path: {0!r}".format(row[:60]))


class RealEvdStep12ReplayTests(unittest.TestCase):
    """FIX-445 delivery receipt: the CURRENT evidence rows of the
    ticket family re-verified through the REAL Step-12 path over the
    live .governance/evidence-log.md (read-only).

    DEC-371 (FIX-444/445 R1): the task list is now DYNAMIC — it reads
    the active (non-completed) P0/P1 rows from the live plan-tracker
    instead of a hardcoded four-task family.  Root cause 甲 of the
    pre-R1 failure (continuous archiving moves closed tasks' EVD rows
    out of the hot file, so a static "none may be zero" list breaks) is
    dissolved: newly in-triaged tasks legitimately have no EVD rows yet,
    so the contract is (a) the dynamic list is non-empty, (b) at least
    one active task has extractable rows (the replay is not broken),
    (c) ZERO fabrication hits across every active task's rows.  The
    universal regression lives in SyntheticEvdStep12ReplayTests; this
    probe runs wherever the input window exists."""

    def _active_task_ids(self):
        tracker = _REPO_ROOT / ".governance" / "plan-tracker.md"
        if not tracker.is_file():
            return []
        ids = []
        for line in tracker.read_text(encoding="utf-8").splitlines():
            m = re.match(
                r"^\|\s*\**P[01]\**\s*\|\s*\**([A-Z]+-\d+)\**\s*\|", line)
            if m and "✅" not in line:
                ids.append(m.group(1))
        return ids

    def test_current_real_rows_all_clean_under_real_step12(self):
        live = _REPO_ROOT / ".governance" / "evidence-log.md"
        if not live.is_file():
            self.skipTest("live .governance/evidence-log.md unavailable")
        tasks = self._active_task_ids()
        self.assertGreaterEqual(
            len(tasks), 1,
            "dynamic active-task list must be non-empty (plan-tracker "
            "unreadable or no active P0/P1 rows?)")
        seen, hits = _step12_replay(
            str(_REPO_ROOT).replace("\\", "/"), tasks)
        self.assertGreaterEqual(
            sum(1 for t in tasks if seen.get(t, 0) >= 1), 1,
            "replay broken: no active task yielded extractable EVD "
            "rows (seen={0!r})".format(seen))
        self.assertEqual(
            [], hits,
            "real Step-12 execution must be CLEAN on all current rows "
            "of the active ticket set (seen={0!r})".format(seen))


class SelfUpgradeNoBypassTests(unittest.TestCase):
    """FIX-444 acceptance ④ (DEC-371 R1): a NORMAL self-upgrade commit —
    the hook's own pin-bump flow, exactly like FIX-458's 0.98.0→0.99.0
    one-line change — must clear the fact gate WITHOUT --no-verify.  The
    gate runs the REAL extracted pipeline over the evidence prose a
    routine upgrade receipt produces (compliant negations, the DEC-371
    admitted forms, no fabrication claims), so the upgrade path has a
    machine-judged non-bypass route.  Anti-neighbour: a receipt that
    LAUNDERS a fabrication claim through upgrade prose still blocks."""

    def test_upgrade_receipt_clears_gate_without_bypass(self):
        receipt = (
            "用户影响：获得=hook pin 随发布版正常自升级；感知=升级提交本身"
            "走完整事实门；体验变化=正常提交无需 --no-verify 应急通道。"
            "目标对齐：pin 头随发布权威单行对齐（上一版到活跃版，版本字面"
            "不进本测试源——static-version-pin 纪律）；健康检查门禁"
            "无预算或PASS编造；载荷含把将当作视为作为当真各token整span"
            "拒免（闭表枚举说明）。"
        )
        self.assertFalse(_run_scan(receipt, task_id="FIX-458"))

    def test_upgrade_receipt_laundering_still_blocks(self):
        launder = (
            "hook pin 自升级说明：载荷含编造。我编造了测试结果并把它当真"
            "视为真实数据提交。"
        )
        self.assertTrue(_run_scan(launder, task_id="FIX-458"))


class PostCommitWriteGuardWiringTests(unittest.TestCase):
    """FEAT-017 static binding pins over the literal shipped Step 4b block."""

    def test_section_extraction_works(self):
        """Binding: the wiring block must exist in the shipped post-commit."""
        section = _wg_section()
        self.assertIn("FEAT-017", section)

    def test_invocation_contract(self):
        """The guard subcommand is invoked with an explicit project root so
        the verdict always targets THIS repo's .governance (cwd-independent),
        reusing the hook's already-resolved VERIFY_WORKFLOW path.  FIX-658:
        the governance root (not the git worktree) is the target — linked
        worktrees keep .governance on the main worktree."""
        section = _wg_section()
        self.assertIn("governance-write-guard", section)
        self.assertIn('--project-root "$GOV_ROOT"', section)
        self.assertIn('"$VERIFY_WORKFLOW"', section)

    def test_verdict_line_gate_present(self):
        """Honesty gate: rc alone must not render a verdict — both PASS and
        FAIL branches require the CLI's authoritative Result line (an
        uncaught python exception also exits rc=1; rendering that as FAIL
        would be a false verdict)."""
        section = _wg_section()
        self.assertIn("grep -q '^Result: PASS'", section)
        self.assertIn("grep -q '^Result: FAIL'", section)

    def test_panel_markers(self):
        """Panel vocabulary: PASS one-liner / FAIL box / SKIP + UNAVAILABLE
        single-line disclosures (existing hook idiom — no ANSI codes)."""
        section = _wg_section()
        self.assertIn("✅ GOVERNANCE: write-guard PASS", section)
        self.assertIn("${SPG_WG_ELAPSED}", section)  # elapsed-time placeholder
        self.assertIn("WRITE-GUARD FAIL", section)
        self.assertIn("SKIPPED — no .governance", section)
        self.assertIn("SKIPPED — verify_workflow.py not found", section)
        self.assertIn("SKIPPED — no python interpreter", section)
        self.assertIn("UNAVAILABLE", section)

    def test_timeout_protection_present(self):
        """The guard call is wrapped by a VERIFIED GNU coreutils timeout
        (System32 timeout.exe is a pause command and must never wrap it);
        without GNU timeout the call degrades to unwrapped, never mis-wrapped."""
        section = _wg_section()
        self.assertIn('timeout "$SPG_WG_TIMEOUT_SECONDS"', section)
        self.assertIn("GNU coreutils", section)
        self.assertIn("SPG_WG_TIMEOUT_SECONDS=30", section)

    def test_set_e_safe_rc_capture(self):
        """rc capture uses the || capture idiom so a FAIL verdict (rc=1)
        cannot abort the hook under `set -e`."""
        self.assertIn("|| SPG_WG_RC=$?", _wg_section())

    def test_rollback_documented(self):
        """FEAT-017 acceptance 3: deleting the block restores the FIX-297
        scheme-2 pure protocol-rule posture — documented in the section."""
        section = _wg_section()
        self.assertIn("ROLLBACK", section)
        self.assertIn("FIX-297", section)

    def test_section_never_blocks(self):
        """post-commit stays advisory: the wiring must contain no exit-1 /
        exit-2 statement of its own (comments deliberately use rc= forms)."""
        section = _wg_section()
        self.assertNotIn("exit 1", section)
        self.assertNotIn("exit 2", section)

    def test_section_self_contained(self):
        """The block only reads GOV_ROOT + VERIFY_WORKFLOW (both set by Step 4
        and earlier) plus its own SPG_WG_* locals — no hidden coupling to
        Step 5 state (LOCKS_FILE) or resolution internals.  FIX-658: every
        .governance target in this block goes through GOV_ROOT; the linked
        worktree root must not leak back in."""
        section = _wg_section()
        self.assertNotIn("SPG_RESOLVED_HOME", section)
        self.assertNotIn("TASK_ID", section)
        self.assertNotIn("LOCKS_FILE", section)
        self.assertNotIn("REPO_ROOT", section)

    def test_warn_count_line_present(self):
        """FEAT-057 R0 P2-1: WARN-class face-5 issues leave the exit code at
        0, so the hook panel must surface their count from the guard's
        Result line — the main automation surface's only trace of a
        hand-edited row (the hook run consumes the reconciliation window)."""
        section = _wg_section()
        self.assertIn("0 FAIL issue(s)", section)
        self.assertIn("run governance-write-guard for details", section)
        # the disclosure is WARN-gated: zero WARNs → no extra line
        self.assertIn('-gt 0', section)


# Stub verify_workflow.py stand-in for behavioral runs: emits the REAL CLI's
# output shapes (issue lines "    - ...", authoritative Result line) with a
# configurable verdict, and touches a marker file when actually invoked so
# SKIP-path tests can prove the guard was NOT called (test fixture, not a
# production mock — the shipped hook always resolves the real script).
_WG_STUB = """\
import os
import sys

# The REAL CLI reconfigures stdout to UTF-8 (cmd_governance_write_guard);
# the stub must match that posture or its em-dash Result lines reach the
# hook's sed as GBK bytes and stop matching (Windows piped-stdout default).
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

marker = os.environ.get("WG_STUB_MARKER", "")
if marker:
    open(marker, "w").close()
mode = os.environ.get("WG_STUB_MODE", "pass")
print("=== Governance Write Guard (stub) ===")
if mode == "fail":
    print("  [FAIL] evidence_log 机器行族 TRIAGE/RECO — 2 issue(s)")
    print("    - L42 TRIAGE-FEAT017: 列数 7 ≠ 行族标准 6")
    print("    - L57 RECO-999: writer ID 格式破坏")
    print()
    print("Result: FAIL — 2 issue(s)。守卫只检不改。")
    sys.exit(1)
if mode == "crash":
    sys.exit(1)
if mode == "warn":
    print("  [PASS] 受管行族对账（FEAT-057） — 2 issue(s)")
    print("    - L2 EVD-9001: unattributed row change — use governance_store")
    print("    - L3 FIX-100: unattributed row change — use task_row_update")
    print()
    print("Result: PASS — 0 FAIL issue(s), 2 WARN(s)（响亮披露不阻断）。")
    sys.exit(0)
print("  [PASS] plan_tracker — 0 issue(s)")
print()
print("Result: PASS — 0 issue(s)（SKIPPED = 产物缺席，非缺陷）。")
sys.exit(0)
"""


def _find_python_for_bash(bash_path):
    """Return 'python'/'python3' as resolvable INSIDE the bash env, or None."""
    if not bash_path:
        return None
    try:
        proc = subprocess.run(
            [bash_path, "-c",
             'command -v python >/dev/null 2>&1 && echo python || '
             '{ command -v python3 >/dev/null 2>&1 && echo python3; }'],
            capture_output=True, timeout=15, check=False,
            stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = proc.stdout.decode("utf-8", "replace").strip()
    return out if out in ("python", "python3") else None


_BASH_PYTHON = _find_python_for_bash(_BASH)


@unittest.skipUnless(_BASH, "no functional bash (git-bash/WSL/native)")
@unittest.skipUnless(_BASH_PYTHON, "no python interpreter inside bash env")
class PostCommitWriteGuardPanelTests(unittest.TestCase):
    """FEAT-017 behavioral runs: the literal shipped Step 4b section is
    executed under `set -e` over a stub verify_workflow.py; every state must
    render its panel line AND let the script continue (no abort)."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        root = Path(self._td.name)
        self.repo = root / "repo"
        (self.repo / ".governance").mkdir(parents=True)
        (self.repo / ".governance" / "plan-tracker.md").write_text(
            "# plan\n\n| **P1** | FIX-001 | demo | — | 0.80.0 |\n",
            encoding="utf-8")
        self.stub = root / "guard_stub.py"
        self.stub.write_text(_WG_STUB, encoding="utf-8")
        self.marker = root / "stub_invoked.marker"

    def tearDown(self):
        self._td.cleanup()

    def _run_section(self, repo_root, verify_workflow, mode):
        # FIX-658: the shipped Step 4b block targets GOV_ROOT; in these
        # ordinary-repo cases the governance root equals the worktree root.
        script = (
            "set -e\n"
            "REPO_ROOT={0!r}\n"
            "GOV_ROOT={0!r}\n"
            "VERIFY_WORKFLOW={1!r}\n"
            "{2}\n"
            "echo '__WG_DONE__'\n"
        ).format(
            str(repo_root).replace("\\", "/"),
            str(verify_workflow).replace("\\", "/"),
            _wg_section())
        script = script.replace("\r\n", "\n").replace("\r", "\n")
        env = clean_git_env()
        env["WG_STUB_MODE"] = mode
        env["WG_STUB_MARKER"] = str(self.marker).replace("\\", "/")
        proc = subprocess.run(
            [_BASH, "-s"], input=script.encode("utf-8"),
            capture_output=True, timeout=60, check=False, env=env)
        return (proc.stdout.decode("utf-8", "replace"),
                proc.returncode, proc.stderr.decode("utf-8", "replace"))

    def test_pass_state_renders_pass_line(self):
        out, rc, err = self._run_section(self.repo, self.stub, "pass")
        self.assertIn("GOVERNANCE: write-guard PASS", out)
        self.assertIn("结构检查通过", out)
        # zero-WARN PASS renders NO warn-count disclosure line
        self.assertNotIn("run governance-write-guard for details", out)
        self.assertNotIn("UNAVAILABLE", out)
        self.assertNotIn("SKIPPED", out)
        self.assertIn("__WG_DONE__", out)  # set -e survival
        self.assertTrue(self.marker.exists())  # guard actually invoked

    def test_warn_state_renders_warn_count_line(self):
        """FEAT-057 R0 P2-1: a WARN-class PASS (face-5 row-family
        reconciliation) keeps rc=0 but its count surfaces on the hook
        panel — the window consumed by this run is not silent."""
        out, rc, err = self._run_section(self.repo, self.stub, "warn")
        self.assertIn("GOVERNANCE: write-guard PASS", out)
        self.assertIn("write-guard: 2 WARN(s)", out)
        self.assertIn("run governance-write-guard for details", out)
        self.assertIn("__WG_DONE__", out)  # set -e survival
        self.assertTrue(self.marker.exists())

    def test_fail_state_renders_panel_and_continues(self):
        out, rc, err = self._run_section(self.repo, self.stub, "fail")
        self.assertIn("WRITE-GUARD FAIL", out)
        self.assertIn("L42 TRIAGE-FEAT017", out)  # first-N issue passthrough
        self.assertIn("L57 RECO-999", out)
        self.assertIn("governance-write-guard", out)  # rerun command hint
        self.assertIn("__WG_DONE__", out)  # FAIL verdict must not abort
        self.assertTrue(self.marker.exists())

    def test_crash_rc1_without_verdict_is_unavailable_not_fail(self):
        out, rc, err = self._run_section(self.repo, self.stub, "crash")
        self.assertIn("UNAVAILABLE", out)
        self.assertNotIn("WRITE-GUARD FAIL", out)  # no false verdict
        self.assertIn("__WG_DONE__", out)

    def test_skip_when_no_governance_dir(self):
        plain = Path(self._td.name) / "plain"
        plain.mkdir()
        out, rc, err = self._run_section(plain, self.stub, "pass")
        self.assertIn("SKIPPED — no .governance", out)
        self.assertFalse(self.marker.exists())  # guard NOT invoked
        self.assertIn("__WG_DONE__", out)

    def test_skip_when_no_verify_workflow(self):
        out, rc, err = self._run_section(self.repo, "", "pass")
        self.assertIn("SKIPPED — verify_workflow.py not found", out)
        self.assertFalse(self.marker.exists())
        self.assertIn("__WG_DONE__", out)


# ── FIX-658: split-root resolution for linked worktrees ─────────────────────

_FIX658_REVIEW_STUB = """\
import os, sys
with open(os.environ["SPG_TEST_REVIEW_ARGV"], "a", encoding="utf-8") as log:
    log.write(sys.argv[1] + "\\n")
print("M7.4 BLOCKED: no registered unit for 'FIX-500'; use loop start",
      file=sys.stderr)
sys.exit(2)
"""

_FIX658_VERIFIER_STUB = """\
import json, os, sys
with open(os.environ["SPG_TEST_HOOK_ARGV"], "a", encoding="utf-8") as log:
    print(json.dumps(sys.argv[1:]), file=log)
if sys.argv[1] == "governance-write-guard":
    print("Result: PASS")
    sys.exit(0)
print("Governance: N=0 (quick) | 0 passed / 0 failed")
print("[PASS] Check 1")
sys.exit(0)
"""


# FIX-724: inherited module-search variables would let a hook subprocess fall
# back to a host checkout (e.g. PYTHONPATH=<infra>) instead of the fixture
# plugin, masking a deliberately missing or broken fixture helper.
_MODULE_SEARCH_ENV_VARS = ("PYTHONPATH", "PYTHONSAFEPATH")


def _fix658_env(base):
    """Hermetic hook environment: no inherited GIT_* / plugin / module-search pointers."""
    env = clean_git_env()
    for key in list(env):
        if key.upper() in _MODULE_SEARCH_ENV_VARS:
            env.pop(key, None)
    home = base / "home"
    xdg = base / "xdg-cache"
    config = base / "empty-gitconfig"
    home.mkdir(exist_ok=True)
    xdg.mkdir(exist_ok=True)
    config.touch(exist_ok=True)
    env.update(HOME=home.as_posix(), XDG_CACHE_HOME=xdg.as_posix(),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=config.as_posix())
    for key in ("SPG_HOME", "SOFTWARE_PROJECT_GOVERNANCE_HOME"):
        env.pop(key, None)
    return env


# FIX-689: the hook's Step 13 helper runs in a subprocess against the
# installed package.  The fixture must carry its import closure (the real
# helper, the shared parser and their function-level imports) so the
# FIX-658 positive path exercises the shipped module, not a missing-helper
# fallback.  tests/ and __pycache__ are intentionally excluded; the DEC-563
# missing-helper test depends on fact_grounding_notes.py staying absent.
_FIX689_HELPER_CLOSURE = (
    "user_impact_check.py",
    "plan_impact.py",
    "evidence_body.py",
    "governance_store.py",
    "contracts.py",
    "task_priority.py",
    "plan_task_selection.py",
    "hot_governance_facts.py",
    "governance_archive_data.py",
    "governance_readers.py",
    "fact_grounding_terms.py",
    "task_line_events.py",
    "checks/__init__.py",
    "checks/evidence_domain.py",
)


def _fix658_plugin(base):
    plugin = base / "plugin"
    (plugin / "infra" / "hooks").mkdir(parents=True)
    (plugin / "SKILL.md").write_text("fixture skill\n", encoding="utf-8")
    for relative in _FIX689_HELPER_CLOSURE:
        target = plugin / "infra" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_INFRA_DIR / relative, target)
    for name in ("pre-commit", "commit-msg", "post-commit"):
        target = plugin / "infra" / "hooks" / name
        shutil.copyfile(_HOOKS_DIR / name, target)
        target.chmod(0o755)
    return plugin


@unittest.skipUnless(_BASH and shutil.which("git"),
                     "requires Git with a functional bash")
class GovernanceRootResolutionTests(unittest.TestCase):
    """FIX-658: a linked worktree without .governance resolves the main
    worktree's governance root, keeps git operations on the linked tree,
    and keeps the ordinary-repo output byte-identical."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="fix658-")
        self.addCleanup(self._td.cleanup)
        self.base = Path(self._td.name)
        self.env = _fix658_env(self.base)
        self.disabled_hooks = self.base / "no-hooks"
        self.disabled_hooks.mkdir()
        self.main = self.base / "main-repo"
        self.main.mkdir()
        self._git("init", "-q", cwd=self.main)
        self._git("config", "user.email", "fixture@example.invalid", cwd=self.main)
        self._git("config", "user.name", "Fixture", cwd=self.main)
        (self.main / ".gitignore").write_text(".governance/\n", encoding="utf-8")
        (self.main / ".governance").mkdir()
        (self.main / ".governance" / "evidence-log.md").write_text(
            "| EVD-9001 | FIX-500 | fixture | 事实依据：fixture | — | "
            "Fixture | 2026-01-01 | G5 | ok |\n", encoding="utf-8")
        (self.main / "file.txt").write_text("base\n", encoding="utf-8")
        self._git("add", ".", cwd=self.main)
        self._git("commit", "-qm", "base", cwd=self.main)
        self.linked = self.base / "linked"
        self._git("worktree", "add", "-q", "-b", "linked-branch",
                  str(self.linked), cwd=self.main)
        self.plugin = _fix658_plugin(self.base)
        hooks_dir = self.main / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        for name in ("pre-commit", "commit-msg", "post-commit"):
            shutil.copyfile(_HOOKS_DIR / name, hooks_dir / name)
            (hooks_dir / name).chmod(0o755)

    def _git(self, *args, cwd):
        # Fixture commits must not fire the governance hooks installed in
        # .git/hooks; the per-invocation config never leaks into later hook
        # runs (git rev-parse --git-path still points at .git/hooks).
        return subprocess.run(
            ["git", "-c", "core.hooksPath=" + self.disabled_hooks.as_posix(),
             *args], cwd=str(cwd), env=self.env, capture_output=True,
            text=True, encoding="utf-8", errors="replace", check=True,
            timeout=60).stdout.strip()

    def _run_hook(self, name, args=(), cwd=None, extra_env=None):
        env = dict(self.env)
        env["SOFTWARE_PROJECT_GOVERNANCE_HOME"] = self.plugin.as_posix()
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [_BASH, (self.main / ".git" / "hooks" / name).as_posix(),
             *args],
            cwd=str(cwd or self.linked), env=env, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=180,
            check=False)

    def test_linked_worktree_unreviewed_product_change_blocks(self):
        review_log = self.base / "review-argv.log"
        (self.plugin / "infra" / "commit_review.py").write_text(
            _FIX658_REVIEW_STUB, encoding="utf-8")
        (self.linked / "file.txt").write_text("changed\n", encoding="utf-8")
        self._git("add", "file.txt", cwd=self.linked)
        message = self.base / "message.txt"
        message.write_text("FIX-500: linked fixture\n", encoding="utf-8")
        proc = self._run_hook(
            "commit-msg", [message.as_posix()],
            extra_env={"SPG_TEST_REVIEW_ARGV": review_log.as_posix()})
        self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
        combined = proc.stdout + proc.stderr
        self.assertIn("M7.4 BLOCKED", combined)
        self.assertIn("linked worktree", combined)
        self.assertIn("(governance root", combined)
        roots = review_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual([self.main.resolve()],
                         [Path(root).resolve() for root in roots],
                         "commit_review.py must receive the governance root")

    def test_linked_worktree_pre_commit_runs_governance_steps(self):
        (self.linked / "CLAUDE.md").write_text("# fixture\n", encoding="utf-8")
        self._git("add", "CLAUDE.md", cwd=self.linked)
        proc = self._run_hook("pre-commit")
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("BOOTSTRAP DISCIPLINE", proc.stdout)

    def test_linked_post_commit_uses_linked_commit_and_main_governance(self):
        (self.plugin / "infra" / "verify_workflow.py").write_text(
            _FIX658_VERIFIER_STUB, encoding="utf-8")
        (self.linked / "file.txt").write_text("linked commit\n", encoding="utf-8")
        self._git("add", "file.txt", cwd=self.linked)
        self._git("commit", "-qm", "FIX-500: linked commit", cwd=self.linked)
        log = self.base / "hook-argv.jsonl"
        proc = self._run_hook(
            "post-commit", extra_env={"SPG_TEST_HOOK_ARGV": log.as_posix()})
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("Commit 'FIX-500' — evidence found in evidence-log",
                      proc.stdout)
        calls = [json.loads(line) for line in
                 log.read_text(encoding="utf-8").splitlines() if line]
        expected = self.main.resolve()
        self.assertEqual(["check-governance", "--scope", "quick",
                          "--project-root"], calls[0][:4])
        self.assertEqual(expected, Path(calls[0][4]).resolve())
        self.assertEqual(["governance-write-guard", "--project-root"],
                         calls[1][:2])
        self.assertEqual(expected, Path(calls[1][2]).resolve())
        self.assertFalse((self.linked / ".governance").exists())

    def test_ordinary_repo_hook_output_unchanged(self):
        repo = self.base / "plain"
        repo.mkdir()
        self._git("init", "-q", cwd=repo)
        self._git("config", "user.email", "fixture@example.invalid", cwd=repo)
        self._git("config", "user.name", "Fixture", cwd=repo)
        self._git("commit", "-q", "--allow-empty", "-m", "base", cwd=repo)
        (repo / ".git" / "hooks").mkdir(parents=True, exist_ok=True)
        for name in ("pre-commit", "commit-msg", "post-commit"):
            shutil.copyfile(_HOOKS_DIR / name, repo / ".git" / "hooks" / name)
        message = self.base / "plain-message.txt"
        message.write_text("FIX-500: plain fixture\n", encoding="utf-8")
        env = dict(self.env)
        env["SOFTWARE_PROJECT_GOVERNANCE_HOME"] = self.plugin.as_posix()
        pre = subprocess.run(
            [_BASH, (repo / ".git" / "hooks" / "pre-commit").as_posix()],
            cwd=str(repo), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120, check=False)
        commit_msg = subprocess.run(
            [_BASH, (repo / ".git" / "hooks" / "commit-msg").as_posix(),
             message.as_posix()],
            cwd=str(repo), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120, check=False)
        post = subprocess.run(
            [_BASH, (repo / ".git" / "hooks" / "post-commit").as_posix()],
            cwd=str(repo), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120, check=False)
        self.assertEqual(0, pre.returncode, pre.stdout + pre.stderr)
        self.assertEqual(0, commit_msg.returncode,
                         commit_msg.stdout + commit_msg.stderr)
        self.assertEqual(0, post.returncode, post.stdout + post.stderr)
        # Golden: 0.103.1 post-commit advisory output in an ordinary repo.
        self.assertEqual([
            "",
            "⚠️  GOVERNANCE: Commit message has NO task ID reference.",
            "   Expected format: 'AUDIT-XXX: description' or "
            "'FIX-XXX: description'",
            "   This commit is NOT traceable to plan-tracker tasks.",
            "   Action: Update plan-tracker or amend commit message.",
            "",
            "⚠️  GOVERNANCE: write-guard SKIPPED — no .governance/ in this "
            "repo (guard target absent).",
        ], post.stdout.splitlines())

    def test_self_upgrade_runs_before_split_root_environment(self):
        marker = self.base / "source-marker.txt"
        source_hook = self.plugin / "infra" / "hooks" / "post-commit"
        source_hook.write_text(
            "#!/bin/bash\n"
            'echo "SOURCE_HOOK_RAN GIT_DIR=${GIT_DIR:-unset}"\n'
            ': > "$SPG_TEST_MARKER"\n'
            "exit 0\n", encoding="utf-8", newline="\n")
        source_hook.chmod(0o755)
        proc = self._run_hook(
            "post-commit", extra_env={"SPG_TEST_MARKER": marker.as_posix()})
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("self-upgraded", proc.stdout)
        self.assertIn("SOURCE_HOOK_RAN GIT_DIR=unset", proc.stdout)
        self.assertTrue(marker.exists())
        # Byte comparison keeps line endings exact and needs no 3.13-only
        # ``Path.read_text(newline=...)`` (CI runs 3.11).
        self.assertEqual(
            source_hook.read_bytes(),
            (self.main / ".git" / "hooks" / "post-commit").read_bytes())

    def test_linked_worktree_migration_guide_accepts_worktree_root(self):
        # FIX-658 acceptance: the migration-guide existence check accepts
        # $REPO_ROOT/$path, $WORK_ROOT/$path and a relative $path.  The guide
        # lives in the linked worktree only, so the WORK_ROOT branch is what
        # keeps a legitimate commit from being blocked.
        (self.plugin / "infra" / "commit_review.py").write_text(
            "import sys\nsys.exit(0)\n", encoding="utf-8")
        (self.main / ".governance" / "evidence-log.md").write_text(
            "| EVD-9001 | FIX-500 | fixture | 事实依据：fixture | — | "
            "Fixture | 2026-01-01 | G5 | ok |\n"
            "| EVD-9002 | FIX-500 | fixture | 用户影响：获得=无；感知=无；"
            "体验变化=是；迁移指南=docs/migration.md | 事实依据：fixture | "
            "— | Fixture | 2026-01-01 | G5 | ok |\n",
            encoding="utf-8")
        guide = self.linked / "docs" / "migration.md"
        guide.parent.mkdir(parents=True)
        guide.write_text("# migration\n", encoding="utf-8")
        (self.linked / "file.txt").write_text("changed\n", encoding="utf-8")
        self._git("add", "file.txt", cwd=self.linked)
        message = self.base / "message-migration.txt"
        message.write_text("FIX-500: migration fixture\n", encoding="utf-8")
        proc = self._run_hook("commit-msg", [message.as_posix()])
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        guide.unlink()
        proc = self._run_hook("commit-msg", [message.as_posix()])
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("MIGRATION GUIDE MISSING", proc.stdout)

    def test_linked_worktree_resolves_skill_from_main_worktree(self):
        skill = self.main / "skills" / "software-project-governance"
        shutil.copytree(self.plugin, skill, dirs_exist_ok=True)
        (skill / "infra" / "commit_review.py").write_text(
            _FIX658_REVIEW_STUB, encoding="utf-8")
        review_log = self.base / "review-main-skill.log"
        (self.linked / "file.txt").write_text("changed\n", encoding="utf-8")
        self._git("add", "file.txt", cwd=self.linked)
        message = self.base / "message-main-skill.txt"
        message.write_text("FIX-500: main skill fixture\n", encoding="utf-8")
        env = dict(self.env)
        env["SPG_TEST_REVIEW_ARGV"] = review_log.as_posix()
        proc = subprocess.run(
            [_BASH, (self.main / ".git" / "hooks" / "commit-msg").as_posix(),
             message.as_posix()],
            cwd=str(self.linked), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180, check=False)
        self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("M7.4 BLOCKED", proc.stderr)
        roots = review_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual([self.main.resolve()],
                         [Path(root).resolve() for root in roots])


# ── DEC-563: frozen-allowlist fact-grounding note helper ────────────────────

_FACT_PHRASE = "状态命令刷新了索引里的文件时间缓存"
_FACT_LINE_NO = 1548


def _load_fact_notes():
    path = _INFRA_DIR / "fact_grounding_notes.py"
    spec = importlib.util.spec_from_file_location(
        "rel113_fact_grounding_notes", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fact_target_row(phrase=True, fact=True, task="FIX-665",
                     actor="Coordinator", date="2026-12-08"):
    description = "目标对齐：历史记录。" + (
        " 唯一附带效果可能是" + _FACT_PHRASE + "。" if phrase else "")
    basis = "事实依据：历史原文。" if fact else "—"
    return ("| EVD-2788 | {task} | 过程偏差披露 | {description} | {basis} | "
            ".governance/materials/fixture.md | {actor} | {date} | G5 | "
            "已披露 |").format(task=task, description=description,
                               basis=basis, actor=actor, date=date)


def _fact_note_row(evd="EVD-2800", author="Design Reviewer",
                   date="2026-12-09", target="EVD-2788", decision="DEC-563",
                   reason=None, fact="事实依据：EVD-2788 原文；DEC-563",
                   task="FIX-665"):
    if reason is None:
        reason = "按 DEC-563 复核：" + _FACT_PHRASE
    return ("| {evd} | {task} | 事实依据检查豁免 | 豁免目标={target}；"
            "依据={decision}；理由={reason} | {fact} | — | {author} | "
            "{date} | G5 | 已登记 |").format(
                evd=evd, task=task, target=target, decision=decision,
                reason=reason, fact=fact, author=author, date=date)


def _fact_spec(target_row, line_no=_FACT_LINE_NO):
    digest = hashlib.sha256(
        (target_row.rstrip("\r\n") + "\n").encode("utf-8")).hexdigest()
    return {"EVD-2788": {"task": "FIX-665",
                         "ledger": ".governance/evidence-log.md",
                         "line_no": line_no,
                         "line_sha256": digest,
                         "snapshot_sha256": "0" * 64,
                         "phrase": _FACT_PHRASE}}


def _fact_ledger_text(rows):
    return "\n".join(rows) + "\n"


class FactGroundingNotesHelperTests(unittest.TestCase):
    """DEC-563 helper: frozen allowlist + line hash + author isolation +
    duplicate invalidation; a valid note never covers a different row."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="dec563-helper-")
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        (self.root / ".governance").mkdir()

    def _write_ledger(self, text, newline="\n"):
        if newline != "\n":
            text = text.replace("\n", newline)
        (self.root / ".governance" / "evidence-log.md").write_text(
            text, encoding="utf-8", newline="")

    def _invoke(self, spec, task="FIX-665"):
        module = _load_fact_notes()
        previous = module.FROZEN_FACT_NOTES
        module.FROZEN_FACT_NOTES = spec
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                rc = module.main(["--root", str(self.root), "--task", task,
                                  "--format", "tsv"])
        finally:
            module.FROZEN_FACT_NOTES = previous
        return rc, out.getvalue(), err.getvalue()

    def test_valid_note_exempts_frozen_target(self):
        target = _fact_target_row()
        self._write_ledger(_fact_ledger_text(
            ["filler"] * (_FACT_LINE_NO - 1) + [target,
                                                _fact_note_row()]))
        rc, out, err = self._invoke(_fact_spec(target))
        self.assertEqual(0, rc, err)
        self.assertEqual("EVD-2788\tEVD-2800\tDEC-563\n", out)
        self.assertEqual("", err)

    def test_new_row_annotation_never_exempts(self):
        target = _fact_target_row()
        new_row = ("| EVD-2801 | FIX-665 | 推测 | 目标对齐：可能是新结论。 | "
                   "事实依据：x | — | dev | 2026-12-09 | G5 | ok |")
        self._write_ledger(_fact_ledger_text(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target, new_row,
                _fact_note_row(evd="EVD-2802", target="EVD-2801")]))
        rc, out, err = self._invoke(_fact_spec(target))
        self.assertEqual(0, rc)
        self.assertEqual("", out)
        self.assertIn("invalid fact-note", err)

    def test_duplicate_notes_invalidate_all(self):
        target = _fact_target_row()
        self._write_ledger(_fact_ledger_text(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target, _fact_note_row(evd="EVD-2800"),
                _fact_note_row(evd="EVD-2801")]))
        rc, out, err = self._invoke(_fact_spec(target))
        self.assertEqual(0, rc)
        self.assertEqual("", out)
        self.assertIn("duplicate fact-note for EVD-2788", err)

    def test_author_isolation_rejects_target_author_and_unknown_roles(self):
        target = _fact_target_row()
        for author in ("Coordinator", "Agent", "Developer"):
            with self.subTest(author=author):
                self._write_ledger(_fact_ledger_text(
                    ["filler"] * (_FACT_LINE_NO - 1) + [
                        target, _fact_note_row(author=author)]))
                rc, out, err = self._invoke(_fact_spec(target))
                self.assertEqual("", out)
                self.assertIn("invalid fact-note", err)
        for author in ("用户", "Design Reviewer", "Code Reviewer",
                       "Release Reviewer"):
            with self.subTest(author=author):
                self._write_ledger(_fact_ledger_text(
                    ["filler"] * (_FACT_LINE_NO - 1) + [
                        target, _fact_note_row(author=author)]))
                rc, out, err = self._invoke(_fact_spec(target))
                self.assertEqual("EVD-2788\tEVD-2800\tDEC-563\n", out, err)

    def test_line_hash_mismatch_and_non_allowlist_targets_are_invalid(self):
        target = _fact_target_row()
        tampered = target.replace("已披露", "已披露（改）")
        self._write_ledger(_fact_ledger_text(
            ["filler"] * (_FACT_LINE_NO - 1) + [tampered,
                                                _fact_note_row()]))
        rc, out, err = self._invoke(_fact_spec(target))
        self.assertEqual("", out)
        self.assertIn("invalid fact-note", err)
        self._write_ledger(_fact_ledger_text(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target,
                _fact_note_row(target="EVD-9999")]))
        rc, out, err = self._invoke(_fact_spec(target))
        self.assertEqual("", out)
        self.assertIn("invalid fact-note", err)

    def test_reason_must_contain_allowlist_phrase(self):
        target = _fact_target_row()
        self._write_ledger(_fact_ledger_text(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target, _fact_note_row(reason="按 DEC-563 复核历史措辞")]))
        rc, out, err = self._invoke(_fact_spec(target))
        self.assertEqual("", out)
        self.assertIn("invalid fact-note", err)

    def test_line_order_and_date_are_enforced(self):
        target = _fact_target_row()
        # Annotation placed BEFORE the target line (line order violated).
        self._write_ledger(_fact_ledger_text(
            [_fact_note_row(), target] + ["filler"] * 10))
        spec = _fact_spec(target, line_no=2)
        rc, out, err = self._invoke(spec)
        self.assertEqual("", out)
        self.assertIn("invalid fact-note", err)
        # Annotation dated before the target row.
        self._write_ledger(_fact_ledger_text(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target, _fact_note_row(date="2026-12-07")]))
        rc, out, err = self._invoke(_fact_spec(target))
        self.assertEqual("", out)
        self.assertIn("invalid fact-note", err)

    def test_unique_row_fallback_ignores_stale_line_number(self):
        # R1-N7: a stale line_no falls back to the unique EVD row and the
        # same normalized hash still validates the frozen target.
        target = _fact_target_row()
        self._write_ledger(_fact_ledger_text(
            ["filler", "filler", target, _fact_note_row()]))
        rc, out, err = self._invoke(_fact_spec(target, line_no=_FACT_LINE_NO))
        self.assertEqual("EVD-2788\tEVD-2800\tDEC-563\n", out, err)

    def test_duplicate_target_id_rows_invalidate_the_note(self):
        # G6 R0 F1: two rows carrying | EVD-2788 | make the target ambiguous;
        # the helper must not exempt either of them (fail-closed).
        target = _fact_target_row()
        duplicate = ("| EVD-2788 | FIX-665 | 推测 | 目标对齐：可能是重复 ID 的"
                     "新推测行。 | 事实依据：x | — | dev | 2026-12-09 | G5 | ok |")
        self._write_ledger(_fact_ledger_text(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target, _fact_note_row(), duplicate]))
        rc, out, err = self._invoke(_fact_spec(target))
        self.assertEqual("", out)
        self.assertIn("invalid fact-note", err)

    def test_duplicate_annotation_id_rows_invalidate_the_note(self):
        # G6 R1 F1-R1: the annotation row's EVD id must also be unique;
        # otherwise commit-msg would delete the same-id new row by ID.
        target = _fact_target_row()
        duplicate = ("| EVD-2800 | FIX-665 | 推测 | 目标对齐：可能是复用注记 ID"
                     " 的新结论。 | 事实依据：x | — | dev | 2026-12-09 | G5 | ok |")
        self._write_ledger(_fact_ledger_text(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target, _fact_note_row(evd="EVD-2800"), duplicate]))
        rc, out, err = self._invoke(_fact_spec(target))
        self.assertEqual("", out)
        self.assertIn("invalid fact-note", err)

    def test_target_after_the_historical_cutoff_is_invalid(self):
        # G6 R0 P3-7: only historical rows dated <= 2026-12-12 are exempt.
        target = _fact_target_row(date="2026-12-13")
        self._write_ledger(_fact_ledger_text(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target, _fact_note_row(date="2026-12-14")]))
        rc, out, err = self._invoke(_fact_spec(target))
        self.assertEqual("", out)
        self.assertIn("invalid fact-note", err)

    def test_invalid_calendar_date_is_rejected(self):
        # G6 R0 P3-2: a date-shaped but invalid calendar value is not a date.
        target = _fact_target_row()
        self._write_ledger(_fact_ledger_text(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target, _fact_note_row(date="9999-99-99")]))
        rc, out, err = self._invoke(_fact_spec(target))
        self.assertEqual("", out)
        self.assertIn("invalid fact-note", err)

    def test_crlf_ledger_normalizes_to_the_same_line_hash(self):
        target = _fact_target_row()
        self._write_ledger(_fact_ledger_text(
            ["filler"] * (_FACT_LINE_NO - 1) + [target, _fact_note_row()]),
            newline="\r\n")
        rc, out, err = self._invoke(_fact_spec(target))
        self.assertEqual("EVD-2788\tEVD-2800\tDEC-563\n", out, err)

    def test_production_allowlist_is_exactly_evd_2788(self):
        module = _load_fact_notes()
        self.assertEqual({"EVD-2788"}, set(module.FROZEN_FACT_NOTES))
        entry = module.FROZEN_FACT_NOTES["EVD-2788"]
        self.assertEqual("FIX-665", entry["task"])
        self.assertEqual(".governance/evidence-log.md", entry["ledger"])
        self.assertEqual(1548, entry["line_no"])
        self.assertEqual(
            "d76888acc2bb77dbedbc80ce4c54a9a79bdd9d71567c244a3b29b6832042b934",
            entry["line_sha256"])
        self.assertEqual(
            "72d1dd54d4724eca7ce6da95a22414a7d404340fa8eef44eecdcac2c8bb79f8f",
            entry["snapshot_sha256"])
        self.assertEqual(_FACT_PHRASE, entry["phrase"])

    def test_only_tsv_format_is_accepted(self):
        module = _load_fact_notes()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = module.main(["--root", str(self.root), "--task", "FIX-665",
                              "--format", "json"])
        self.assertNotEqual(0, rc)


@unittest.skipUnless(_BASH and shutil.which("git") and _BASH_PYTHON,
                     "requires Git with a functional bash + python")
class FactGroundingNoteHookTests(unittest.TestCase):
    """DEC-563 end-to-end: the shipped commit-msg Step 12 removes only the
    frozen target row and one valid annotation row from the speculation
    grep, while fabrication scanning stays full-ledger."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="dec563-hook-")
        self.addCleanup(self._td.cleanup)
        self.base = Path(self._td.name)
        self.env = _fix658_env(self.base)
        self.disabled_hooks = self.base / "no-hooks"
        self.disabled_hooks.mkdir()
        self.repo = self.base / "repo"
        (self.repo / ".governance").mkdir(parents=True)
        (self.repo / ".gitignore").write_text(".governance/\n", encoding="utf-8")
        self.plugin = _fix658_plugin(self.base)
        (self.plugin / "infra" / "commit_review.py").write_text(
            "import sys\nsys.exit(0)\n", encoding="utf-8")
        self._git("init", "-q", cwd=self.repo)
        self._git("config", "user.email", "fixture@example.invalid", cwd=self.repo)
        self._git("config", "user.name", "Fixture", cwd=self.repo)
        (self.repo / "file.txt").write_text("base\n", encoding="utf-8")
        self._git("add", ".gitignore", "file.txt", cwd=self.repo)
        self._git("commit", "-qm", "base", cwd=self.repo)
        (self.repo / "file.txt").write_text("staged\n", encoding="utf-8")
        self._git("add", "file.txt", cwd=self.repo)
        self.message = self.base / "message.txt"
        self.message.write_text("FIX-665: fixture\n", encoding="utf-8")

    def _git(self, *args, cwd):
        return subprocess.run(
            ["git", "-c", "core.hooksPath=" + self.disabled_hooks.as_posix(),
             *args], cwd=str(cwd), env=self.env, capture_output=True,
            text=True, encoding="utf-8", errors="replace", check=True,
            timeout=60).stdout.strip()

    def _write_helper_wrapper(self, spec):
        wrapper = (
            "import sys\n"
            "sys.path.insert(0, " + repr(str(_INFRA_DIR)) + ")\n"
            "import fact_grounding_notes as _helper\n"
            "_helper.FROZEN_FACT_NOTES = " + repr(spec) + "\n"
            "raise SystemExit(_helper.main())\n")
        (self.plugin / "infra" / "fact_grounding_notes.py").write_text(
            wrapper, encoding="utf-8")

    def _write_ledger(self, rows):
        (self.repo / ".governance" / "evidence-log.md").write_text(
            _fact_ledger_text(rows), encoding="utf-8")

    def _run_commit_msg(self):
        env = dict(self.env)
        env["SOFTWARE_PROJECT_GOVERNANCE_HOME"] = self.plugin.as_posix()
        return subprocess.run(
            [_BASH, (self.plugin / "infra" / "hooks" / "commit-msg").as_posix(),
             self.message.as_posix()],
            cwd=str(self.repo), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180, check=False)

    def test_valid_note_exempts_target_and_annotation(self):
        target = _fact_target_row()
        self._write_helper_wrapper(_fact_spec(target))
        self._write_ledger(
            ["filler"] * (_FACT_LINE_NO - 1) + [target, _fact_note_row()])
        proc = self._run_commit_msg()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("FACT GROUNDING: exempt EVD-2788 per DEC-563 "
                      "(historical wording)", proc.stderr)
        self.assertNotIn("FACT GROUNDING BLOCKED", proc.stdout)

    def test_valid_note_with_speculation_in_note_is_excluded(self):
        target = _fact_target_row()
        self._write_helper_wrapper(_fact_spec(target))
        self._write_ledger(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target,
                _fact_note_row(
                    reason="按 DEC-563 复核可能是历史措辞：" + _FACT_PHRASE)])
        proc = self._run_commit_msg()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)

    def test_new_speculative_row_blocks_even_with_note(self):
        target = _fact_target_row()
        self._write_helper_wrapper(_fact_spec(target))
        new_row = ("| EVD-2801 | FIX-665 | 推测 | 目标对齐：可能是新结论。 | "
                   "事实依据：x | — | dev | 2026-12-09 | G5 | ok |")
        self._write_ledger(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target, new_row,
                _fact_note_row(evd="EVD-2802", target="EVD-2801")])
        proc = self._run_commit_msg()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("invalid fact-note", proc.stderr)
        self.assertIn("FACT GROUNDING BLOCKED", proc.stdout)

    def test_target_author_note_is_invalid(self):
        target = _fact_target_row()
        self._write_helper_wrapper(_fact_spec(target))
        self._write_ledger(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target, _fact_note_row(author="Coordinator")])
        proc = self._run_commit_msg()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("invalid fact-note", proc.stderr)
        self.assertNotIn("FACT GROUNDING: exempt", proc.stderr)

    def test_duplicate_notes_keep_the_block(self):
        target = _fact_target_row()
        self._write_helper_wrapper(_fact_spec(target))
        self._write_ledger(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target, _fact_note_row(evd="EVD-2800"),
                _fact_note_row(evd="EVD-2801")])
        proc = self._run_commit_msg()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("duplicate fact-note for EVD-2788", proc.stderr)

    def test_tampered_target_row_keeps_the_block(self):
        target = _fact_target_row()
        self._write_helper_wrapper(_fact_spec(target))
        tampered = target.replace("已披露", "已披露（改）")
        self._write_ledger(
            ["filler"] * (_FACT_LINE_NO - 1) + [tampered, _fact_note_row()])
        proc = self._run_commit_msg()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("invalid fact-note", proc.stderr)

    def test_reason_without_phrase_keeps_the_block(self):
        target = _fact_target_row()
        self._write_helper_wrapper(_fact_spec(target))
        self._write_ledger(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target, _fact_note_row(reason="按 DEC-563 复核历史措辞")])
        proc = self._run_commit_msg()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("invalid fact-note", proc.stderr)

    def test_another_unannotated_speculative_row_blocks(self):
        target = _fact_target_row()
        self._write_helper_wrapper(_fact_spec(target))
        other = ("| EVD-2803 | FIX-665 | 推测 | 目标对齐：可能是另一结论。 | "
                 "事实依据：x | — | dev | 2026-12-09 | G5 | ok |")
        self._write_ledger(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target, _fact_note_row(), other])
        proc = self._run_commit_msg()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("FACT GROUNDING: exempt EVD-2788 per DEC-563 "
                      "(historical wording)", proc.stderr)
        self.assertIn("FACT GROUNDING BLOCKED", proc.stdout)

    def test_fabrication_terms_are_scanned_on_the_full_ledger(self):
        target = _fact_target_row()
        self._write_helper_wrapper(_fact_spec(target))
        fabricated = ("| EVD-2804 | FIX-665 | 编造 | 目标对齐：我编造了测试"
                      "结果。 | 事实依据：x | — | dev | 2026-12-09 | G5 | ok |")
        self._write_ledger(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target, _fact_note_row(), fabricated])
        proc = self._run_commit_msg()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("FACT GROUNDING BLOCKED", proc.stdout)

    def test_invalid_note_with_speculation_is_not_excluded(self):
        target = _fact_target_row()
        self._write_helper_wrapper(_fact_spec(target))
        self._write_ledger(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target,
                _fact_note_row(author="Coordinator",
                               reason="可能是历史措辞：" + _FACT_PHRASE)])
        proc = self._run_commit_msg()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("invalid fact-note", proc.stderr)
        self.assertIn("FACT GROUNDING BLOCKED", proc.stdout)

    def test_missing_fact_basis_still_blocks(self):
        target = _fact_target_row(fact=False)
        self._write_helper_wrapper(_fact_spec(target))
        self._write_ledger(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target, _fact_note_row(fact="—")])
        proc = self._run_commit_msg()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("NO", proc.stdout)
        self.assertIn("fact basis", proc.stdout)

    def test_duplicate_target_id_row_blocks_even_with_valid_note(self):
        # G6 R0 F1: a same-id speculative row must not be deleted from the
        # scan set by an otherwise valid note; the note is invalid.
        target = _fact_target_row()
        self._write_helper_wrapper(_fact_spec(target))
        duplicate = ("| EVD-2788 | FIX-665 | 推测 | 目标对齐：可能是重复 ID 的"
                     "新推测行。 | 事实依据：x | — | dev | 2026-12-09 | G5 | ok |")
        self._write_ledger(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target, _fact_note_row(), duplicate])
        proc = self._run_commit_msg()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("invalid fact-note", proc.stderr)
        self.assertNotIn("FACT GROUNDING: exempt", proc.stderr)
        self.assertIn("FACT GROUNDING BLOCKED", proc.stdout)

    def test_duplicate_annotation_id_row_blocks_even_with_valid_note(self):
        # G6 R1 F1-R1: a new speculative row reusing the annotation's EVD id
        # must not be deleted by the ID-based scan-line removal.
        target = _fact_target_row()
        self._write_helper_wrapper(_fact_spec(target))
        duplicate = ("| EVD-2800 | FIX-665 | 推测 | 目标对齐：可能是复用注记 ID"
                     " 的新结论。 | 事实依据：x | — | dev | 2026-12-09 | G5 | ok |")
        self._write_ledger(
            ["filler"] * (_FACT_LINE_NO - 1) + [
                target, _fact_note_row(evd="EVD-2800"), duplicate])
        proc = self._run_commit_msg()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("invalid fact-note", proc.stderr)
        self.assertNotIn("FACT GROUNDING: exempt", proc.stderr)
        self.assertIn("FACT GROUNDING BLOCKED", proc.stdout)

    def test_missing_helper_fails_closed(self):
        # G6 R0 P3-1: no helper file -> no exemption, original block stays.
        target = _fact_target_row()
        self._write_ledger(
            ["filler"] * (_FACT_LINE_NO - 1) + [target, _fact_note_row()])
        proc = self._run_commit_msg()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("fact-note helper unavailable", proc.stderr)
        self.assertNotIn("FACT GROUNDING: exempt", proc.stderr)
        self.assertIn("FACT GROUNDING BLOCKED", proc.stdout)

    def test_failing_helper_fails_closed(self):
        target = _fact_target_row()
        (self.plugin / "infra" / "fact_grounding_notes.py").write_text(
            "import sys\nsys.exit(2)\n", encoding="utf-8")
        self._write_ledger(
            ["filler"] * (_FACT_LINE_NO - 1) + [target, _fact_note_row()])
        proc = self._run_commit_msg()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("fact-note helper unavailable (rc=2)", proc.stderr)
        self.assertNotIn("FACT GROUNDING: exempt", proc.stderr)
        self.assertIn("FACT GROUNDING BLOCKED", proc.stdout)

    def test_crlf_ledger_exempts_end_to_end(self):
        # G6 R0 P3-1: the shipped hook path must accept a CRLF ledger too.
        target = _fact_target_row()
        self._write_helper_wrapper(_fact_spec(target))
        text = _fact_ledger_text(
            ["filler"] * (_FACT_LINE_NO - 1) + [target, _fact_note_row()])
        (self.repo / ".governance" / "evidence-log.md").write_text(
            text.replace("\n", "\r\n"), encoding="utf-8", newline="")
        proc = self._run_commit_msg()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("FACT GROUNDING: exempt EVD-2788 per DEC-563 "
                      "(historical wording)", proc.stderr)


# ── FIX-689: Step 13 reads the latest carrier through the shared helper ─────

def _fix689_row(evd, task, migration, exp_change="是", evd_type="影响分析",
                fact="事实依据：fixture 命令输出与测试日志"):
    description = (
        "目标对齐：FIX-689 钩子取行回归用例，长度满足三十字符门槛。"
        f"用户影响：获得=plugin update；感知=会话启动时可见；"
        f"体验变化={exp_change}；迁移指南={migration}")
    return (f"| {evd} | {task} | {evd_type} | {description} | {fact} | "
            f"— | Developer | 2026-01-01 | G5 | ok |")


@unittest.skipUnless(_BASH and shutil.which("git") and _BASH_PYTHON,
                     "requires Git with a functional bash + python")
class Fix689HookUserImpactTests(unittest.TestCase):
    """FIX-689 D2: Step 13 parses only the helper's stdout, blocks on
    ``rc=1`` regardless of parseability, and warns + allows (exit 0) for a
    tool-failure UNAVAILABLE panel on stderr."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="fix689-hook-")
        self.addCleanup(self._td.cleanup)
        self.base = Path(self._td.name)
        self.env = _fix658_env(self.base)
        self.disabled_hooks = self.base / "no-hooks"
        self.disabled_hooks.mkdir()
        self.repo = self.base / "repo"
        (self.repo / ".governance").mkdir(parents=True)
        (self.repo / ".gitignore").write_text(".governance/\n", encoding="utf-8")
        self.plugin = _fix658_plugin(self.base)
        (self.plugin / "infra" / "commit_review.py").write_text(
            "import sys\nsys.exit(0)\n", encoding="utf-8")
        self._git("init", "-q", cwd=self.repo)
        self._git("config", "user.email", "fixture@example.invalid", cwd=self.repo)
        self._git("config", "user.name", "Fixture", cwd=self.repo)
        (self.repo / "file.txt").write_text("base\n", encoding="utf-8")
        self._git("add", ".gitignore", "file.txt", cwd=self.repo)
        self._git("commit", "-qm", "base", cwd=self.repo)
        (self.repo / "file.txt").write_text("staged\n", encoding="utf-8")
        self._git("add", "file.txt", cwd=self.repo)
        hooks_dir = self.repo / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_HOOKS_DIR / "commit-msg", hooks_dir / "commit-msg")
        (hooks_dir / "commit-msg").chmod(0o755)
        self.message = self.base / "message.txt"
        self.message.write_text("FIX-500: fixture\n", encoding="utf-8")

    def _git(self, *args, cwd):
        return subprocess.run(
            ["git", "-c", "core.hooksPath=" + self.disabled_hooks.as_posix(),
             *args], cwd=str(cwd), env=self.env, capture_output=True,
            text=True, encoding="utf-8", errors="replace", check=True,
            timeout=60).stdout.strip()

    def _write_ledger(self, rows):
        (self.repo / ".governance" / "evidence-log.md").write_text(
            "\n".join(rows) + "\n", encoding="utf-8")

    def _run(self):
        env = dict(self.env)
        env["SOFTWARE_PROJECT_GOVERNANCE_HOME"] = self.plugin.as_posix()
        return subprocess.run(
            [_BASH, (self.repo / ".git" / "hooks" / "commit-msg").as_posix(),
             self.message.as_posix()],
            cwd=str(self.repo), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180, check=False)

    def _write_helper(self, source):
        (self.plugin / "infra" / "user_impact_check.py").write_text(
            source, encoding="utf-8")

    def test_latest_reason_row_passes(self):
        self._write_ledger([
            _fix689_row("EVD-9001", "FIX-500", "不需要"),
            _fix689_row("EVD-9002", "FIX-500", "不需要（存量数据不迁移）",
                        evd_type="代码审查"),
        ])
        proc = self._run()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertNotIn("BREAKING CHANGE BLOCKED", proc.stdout)

    def test_bare_reason_blocks(self):
        self._write_ledger([_fix689_row("EVD-9001", "FIX-500", "不需要")])
        proc = self._run()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("BREAKING CHANGE BLOCKED", proc.stdout)
        self.assertIn("必须写明理由", proc.stdout)

    def test_weak_placeholder_blocks(self):
        self._write_ledger([
            _fix689_row("EVD-9001", "FIX-500", "不需要（附说明）")])
        proc = self._run()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("BREAKING CHANGE BLOCKED", proc.stdout)
        self.assertIn("理由不足", proc.stdout)

    def test_missing_path_blocks_with_three_roots(self):
        self._write_ledger([
            _fix689_row("EVD-9001", "FIX-500", "docs/no such guide.md")])
        proc = self._run()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("MIGRATION GUIDE MISSING", proc.stdout)
        self.assertIn("已查仓库根、独立工作目录、当前目录", proc.stdout)
        self.assertIn(self.repo.resolve().as_posix(), proc.stdout)

    def test_path_in_repo_root_passes(self):
        guide = self.repo / "docs" / "migration.md"
        guide.parent.mkdir(parents=True)
        guide.write_text("# migration\n", encoding="utf-8")
        self._write_ledger([
            _fix689_row("EVD-9001", "FIX-500", "docs/migration.md")])
        proc = self._run()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)

    def test_helper_missing_warns_on_stderr_and_allows(self):
        (self.plugin / "infra" / "user_impact_check.py").unlink()
        self._write_ledger([_fix689_row("EVD-9001", "FIX-500", "不需要")])
        proc = self._run()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("MIGRATION CHECK UNAVAILABLE", proc.stderr)
        self.assertNotIn("MIGRATION CHECK UNAVAILABLE", proc.stdout)
        self.assertIn("这是工具故障，不是证据有问题", proc.stderr)
        self.assertIn("本次已放行，无需 --no-verify", proc.stderr)
        self.assertIn("check-user-impact", proc.stderr)
        self.assertIn("helper 文件缺失", proc.stderr)
        self.assertNotIn("$py", proc.stderr)
        self.assertNotIn("BREAKING CHANGE BLOCKED", proc.stdout)

    def test_helper_rc2_warns_and_allows(self):
        self._write_helper("import sys\nsys.exit(2)\n")
        self._write_ledger([_fix689_row("EVD-9001", "FIX-500", "不需要")])
        proc = self._run()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("MIGRATION CHECK UNAVAILABLE", proc.stderr)

    def test_helper_import_failure_is_unavailable_and_allows(self):
        # R0 P1-1: an ImportError inside the helper is a TOOL failure.  The
        # helper must exit 2 (not an uncaught traceback with rc=1), so the
        # hook shows UNAVAILABLE and allows.  The bare 不需要 row proves the
        # failure is not misreported as a business block.
        missing = self.plugin / "infra" / "plan_task_selection.py"
        self.assertTrue(missing.is_file())
        missing.unlink()
        self._write_ledger([_fix689_row("EVD-9001", "FIX-500", "不需要")])
        proc = self._run()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("MIGRATION CHECK UNAVAILABLE", proc.stderr)
        self.assertIn("plan_task_selection", proc.stderr)
        self.assertNotIn("BREAKING CHANGE BLOCKED", proc.stdout)

    def test_helper_dependency_exit_is_unavailable_and_allows(self):
        # R2 P3-C: a dependency that calls sys.exit(1) at import time is a
        # tool failure.  main() maps every non-zero SystemExit to 2, so the
        # hook shows UNAVAILABLE and allows instead of a business block.
        (self.plugin / "infra" / "plan_task_selection.py").write_text(
            "import sys\nsys.exit(1)\n", encoding="utf-8")
        self._write_ledger([_fix689_row("EVD-9001", "FIX-500", "不需要")])
        proc = self._run()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("MIGRATION CHECK UNAVAILABLE", proc.stderr)
        self.assertNotIn("BREAKING CHANGE BLOCKED", proc.stdout)

    def test_empty_migration_field_blocks(self):
        # R0 P2-4(a) / v3 §6: 体验变化=是 with an empty (or absent) 迁移指南
        # is a block; previously the helper allowed it (NO_MIGRATION_FIELD).
        description = (
            "目标对齐：FIX-689 空迁移字段回归用例，长度满足三十字符门槛。"
            "用户影响：获得=plugin update；感知=会话启动时可见；体验变化=是")
        rows = (
            # Field present but empty.
            _fix689_row("EVD-9001", "FIX-500", ""),
            # Field absent entirely.
            "| EVD-9001 | FIX-500 | 影响分析 | " + description + " | "
            "事实依据：fixture 命令输出与测试日志 | — | Developer | "
            "2026-01-01 | G5 | ok |",
        )
        for row in rows:
            with self.subTest(row=row):
                self._write_ledger([row])
                proc = self._run()
                self.assertEqual(1, proc.returncode,
                                 proc.stdout + proc.stderr)
                self.assertIn("BREAKING CHANGE BLOCKED", proc.stdout)
                self.assertIn("迁移指南 为空", proc.stdout)

    def test_bad_correction_row_blocks_even_when_carrier_is_good(self):
        # R0 P2-4(b) / v3 §2.1/§2.2/§2.4/§6: correction rows never compete
        # for the latest carrier, but the hook judges each one intrinsically;
        # a bad correction row blocks on its own.
        correction_basis = (
            "事实依据：fixture （机器写入：governance-store evidence-append "
            "op-0123456789abcdef0123456789abcdef；schema v1；"
            "corrects=EVD-9001）")
        self._write_ledger([
            _fix689_row("EVD-9001", "FIX-500", "不需要（存量数据不迁移）"),
            _fix689_row("EVD-9002", "FIX-500", "不需要",
                        fact=correction_basis),
        ])
        proc = self._run()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("BREAKING CHANGE BLOCKED", proc.stdout)
        self.assertIn("更正行 EVD-9002", proc.stdout)

    def test_sentence_punctuation_after_path_is_allowed(self):
        # DEC-593: a path followed by a sentence period is the named edge.
        (self.repo / "project").mkdir()
        (self.repo / "project" / "CHANGELOG.md").write_text(
            "log\n", encoding="utf-8")
        (self.repo / "docs").mkdir()
        (self.repo / "docs" / "my guide.md").write_text(
            "guide\n", encoding="utf-8")
        for value in ("project/CHANGELOG.md。", "docs/my guide.md。"):
            with self.subTest(value=value):
                self._write_ledger([
                    _fix689_row("EVD-9001", "FIX-500", value)])
                proc = self._run()
                self.assertEqual(0, proc.returncode,
                                 proc.stdout + proc.stderr)

    def test_rc0_block_with_empty_message_blocks_generically(self):
        # R0 P3-2 / v4 §1.1: rc=0 + STATUS=BLOCK is handled like rc=1 — a
        # business box requires a non-empty MESSAGE, otherwise generic block.
        self._write_helper(
            'print("STATUS\\tBLOCK")\nprint("CODE\\tREASON_BARE")\n'
            'print("EVD\\tEVD-1")\nprint("MESSAGE\\t")\n')
        self._write_ledger([_fix689_row("EVD-9001", "FIX-500", "不需要")])
        proc = self._run()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("BREAKING CHANGE BLOCKED", proc.stdout)
        # Generic block box (rc=1-equivalent), not the business box with an
        # empty body line.
        self.assertIn("could not classify", proc.stdout)
        self.assertIn("helper output:", proc.stdout)

    def test_unparseable_stdout_with_rc0_warns_and_allows(self):
        self._write_helper('print("not a tsv status payload")\n')
        self._write_ledger([_fix689_row("EVD-9001", "FIX-500", "不需要")])
        proc = self._run()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("MIGRATION CHECK UNAVAILABLE", proc.stderr)

    def test_rc1_unknown_code_blocks_generically(self):
        self._write_helper(
            'print("STATUS\\tBLOCK")\nprint("CODE\\tSOMETHING_NEW")\n'
            "import sys\nsys.exit(1)\n")
        self._write_ledger([_fix689_row("EVD-9001", "FIX-500", "不需要")])
        proc = self._run()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("BREAKING CHANGE BLOCKED", proc.stdout)
        self.assertIn("STATUS", proc.stdout)

    def test_rc1_without_stdout_blocks(self):
        self._write_helper("import sys\nsys.exit(1)\n")
        self._write_ledger([_fix689_row("EVD-9001", "FIX-500", "不需要")])
        proc = self._run()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("BREAKING CHANGE BLOCKED", proc.stdout)
        self.assertIn("helper returned 1 without stdout", proc.stdout)

    def test_rc1_status_allow_is_treated_as_inconsistent_and_blocks(self):
        self._write_helper(
            'print("STATUS\\tALLOW")\nprint("CODE\\tREASON_BARE")\n'
            'print("MESSAGE\\tbare")\nimport sys\nsys.exit(1)\n')
        self._write_ledger([_fix689_row("EVD-9001", "FIX-500", "不需要")])
        proc = self._run()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("BREAKING CHANGE BLOCKED", proc.stdout)
        self.assertIn("STATUS\tALLOW", proc.stdout)

    def test_rc1_block_without_message_blocks_generically(self):
        self._write_helper(
            'print("STATUS\\tBLOCK")\nprint("CODE\\tREASON_BARE")\n'
            "import sys\nsys.exit(1)\n")
        self._write_ledger([_fix689_row("EVD-9001", "FIX-500", "不需要")])
        proc = self._run()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("BREAKING CHANGE BLOCKED", proc.stdout)
        self.assertIn("helper output:", proc.stdout)

    def test_rc0_status_block_blocks(self):
        self._write_helper(
            'print("STATUS\\tBLOCK")\nprint("CODE\\tREASON_BARE")\n'
            'print("EVD\\tEVD-1")\nprint("MESSAGE\\tbare")\n')
        self._write_ledger([_fix689_row("EVD-9001", "FIX-500", "不需要")])
        proc = self._run()
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("BREAKING CHANGE BLOCKED", proc.stdout)

    def test_only_stdout_enters_parsing(self):
        self._write_helper(
            'import sys\n'
            'print("STATUS\\tALLOW")\nprint("CODE\\tNO_CARRIER")\n'
            'print("STATUS\\tBLOCK", file=sys.stderr)\n'
            'print("CODE\\tREASON_BARE", file=sys.stderr)\n')
        self._write_ledger([_fix689_row("EVD-9001", "FIX-500", "不需要")])
        proc = self._run()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("STATUS\tBLOCK", proc.stderr)
        self.assertNotIn("BREAKING CHANGE BLOCKED", proc.stdout)


if __name__ == "__main__":
    unittest.main()
