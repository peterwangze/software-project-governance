"""Phase 6 version extraction and consistency checks."""

import ast
import json
from pathlib import Path
import re
from typing import Dict, List, Optional

from resolve_entry import read_release_version


VERSION_PATHS = {
    "SKILL.md (source of truth)": ("skills/software-project-governance/SKILL.md", "frontmatter"),
    "manifest.json": ("skills/software-project-governance/core/manifest.json", "/version"),
    ".claude-plugin/plugin.json": (".claude-plugin/plugin.json", "/version"),
    ".claude-plugin/marketplace.json": (".claude-plugin/marketplace.json", "/plugins/0/version"),
    ".codex-plugin/plugin.json": (".codex-plugin/plugin.json", "/version"),
    ".zcode-plugin/plugin.json": (".zcode-plugin/plugin.json", "/version"),
}


def extract_skill_version(path: Path) -> str:
    return read_release_version(path) or ""


def _pointer(payload: object, pointer: str) -> object:
    current = payload
    for part in pointer[1:].split("/"):
        current = current[int(part)] if isinstance(current, list) else current[part]
    return current


def version_facts(root: Path) -> Dict[str, str]:
    facts = {}
    for label, (relative, selector) in VERSION_PATHS.items():
        path = root / relative
        if selector == "frontmatter":
            facts[label] = extract_skill_version(path) if path.is_file() else ""
        else:
            try:
                facts[label] = str(_pointer(json.loads(path.read_text(encoding="utf-8")), selector))
            except (OSError, ValueError, KeyError, IndexError, json.JSONDecodeError):
                facts[label] = ""
    return facts


def _version_tuple(version: str) -> tuple:
    try:
        return tuple(int(part) for part in version.split("."))
    except ValueError:
        return ()


def _tracked_entry_files(root: Path, names) -> set:
    """Return the subset of ``names`` tracked by git in ``root`` (FIX-285).

    Mirrors the ``_tracked_target_files`` git-probe shape of checks/projection.py:
    a non-git directory or an unavailable git yields an empty set, so callers
    treat entry copies as untracked (advisory face) instead of failing.
    """
    if not (root / ".git").exists():
        return set()
    import subprocess

    try:
        result = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--", *names],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", check=False, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    if result.returncode != 0:
        return set()
    return {line.strip() for line in result.stdout.splitlines() if line.strip() in names}


def _snippet_version_issues(root: Path, expected: str) -> List[str]:
    from release.projection import declared_inventory_binding, _inventory_value
    try:
        verifier, symbol = declared_inventory_binding(root, "required-snippets")
        if symbol is not None:
            kind, _, members = _inventory_value(verifier, symbol)
            if kind != "dict":
                raise ValueError(f"{symbol} must be a literal dictionary")
            if any(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", item) and item != expected for item in members):
                return [f"[FAIL] {verifier.name} snippet: hardcoded version mismatch"]
            return []
    except (OSError, ValueError) as exc:
        return [f"[FAIL] required snippets inventory: {exc}"]

    # Historical versions use a sentinel to delimit the inline inventory.
    if not verifier.is_file():
        return []
    content = verifier.read_text(encoding="utf-8")
    block = re.search(r"REQUIRED_SNIPPETS\s*=\s*\{(?P<body>.*?)\n\}\n{2,}# ── Manifest", content, re.S)
    if not block:
        return ["[FAIL] verify_workflow.py snippet: REQUIRED_SNIPPETS block not found"]
    else:
        versions = set()
        for line in block.group("body").splitlines():
            if not line.strip().startswith("#"):
                versions.update(re.findall(r'"([0-9]+\.[0-9]+\.[0-9]+)"', line))
        if any(version != expected for version in versions):
            return ["[FAIL] verify_workflow.py snippet: hardcoded version mismatch"]
    return []


def check_version_consistency(root: Path, host_root: Optional[Path] = None) -> List[str]:
    facts = version_facts(root)
    source = facts.get("SKILL.md (source of truth)", "")
    issues = []
    if not source:
        return ["[FAIL] Cannot determine source version from SKILL.md"]
    for label, version in facts.items():
        if label != "SKILL.md (source of truth)" and version != source:
            issues.append(f"[FAIL] {label}: version={version or 'NOT FOUND'}, expected={source}")
    issues.extend(_snippet_version_issues(root, source))
    hooks = root / "skills/software-project-governance/infra/hooks"
    for name in ("pre-commit", "commit-msg", "post-commit", "prepare-commit-msg"):
        path = hooks / name
        match = re.search(r"@version:\s*([0-9]+\.[0-9]+\.[0-9]+)", path.read_text(encoding="utf-8")) if path.is_file() else None
        if not match or match.group(1) != source:
            issues.append(f"[FAIL] hooks/{name}: @version={match.group(1) if match else 'NOT FOUND'}, expected={source}")
    changelog = root / "project/CHANGELOG.md"
    if changelog.is_file():
        match = re.search(r"^## \[([0-9]+\.[0-9]+\.[0-9]+)\]", changelog.read_text(encoding="utf-8"), re.MULTILINE)
        if not match or match.group(1) != source:
            issues.append(f"[FAIL] CHANGELOG latest version={match.group(1) if match else 'NOT FOUND'}, expected={source}")
    host_root = host_root or root
    plan = host_root / ".governance/plan-tracker.md"
    if plan.is_file():
        match = re.search(r"工作流版本[^0-9]*([0-9]+\.[0-9]+\.[0-9]+)", plan.read_text(encoding="utf-8"))
        if match and match.group(1) != source:
            issues.append(f"[WARN] plan-tracker workflow version={match.group(1)}, expected={source}")
    # Bootstrap marker face guard (FIX-285 / DEC-173③ / REL-071 F-3).
    # Entry files: AGENTS.md (tracked) + CLAUDE.md (gitignored local sync, FIX-256).
    # Stale tracked marker -> FAIL; stale untracked local copy -> [WARN] advisory
    # (REL-071 F-2/BC-3: the root CLAUDE.md is local-only; FIX-238.2 fail-closed
    # covers its re-sync). A tracked entry file without a marker header is stale
    # per the G-series rule (missing header = pre-0.73.0). Absent files skip.
    entry_names = ("AGENTS.md", "CLAUDE.md")
    tracked = _tracked_entry_files(host_root, entry_names)
    for name in entry_names:
        entry = host_root / name
        if not entry.is_file():
            continue
        match = re.search(r"@bootstrap-version:\s*([0-9]+\.[0-9]+\.[0-9]+)", entry.read_text(encoding="utf-8"))
        if not match:
            if name in tracked:
                issues.append(f"[FAIL] {name}: @bootstrap-version marker NOT FOUND (missing header = stale, expected={source})")
            continue
        if _version_tuple(match.group(1)) < _version_tuple(source):
            if name in tracked:
                issues.append(f"[FAIL] {name}: @bootstrap-version={match.group(1)} is stale (< active_version {source})")
            else:
                issues.append(f"[WARN] {name}: @bootstrap-version={match.group(1)} is stale (< active_version {source}); untracked local copy — advisory (FIX-238.2 fail-closed covers re-sync)")
    # Static version pin scan (DEC-213③ / FIX-361) — appended WARN face over
    # infra/tests; WARN-only posture, no effect on existing FAIL semantics.
    issues.extend(scan_static_version_pins(root, active_version=source))
    return issues


# ── Static version pin scan (DEC-213③ / FIX-361) ────────────────────────────
# M-1 caliber blind spot, rule-ized: release-time test pins (FIX-352/353) were
# found by hand for the fifth consecutive time — no machine face intercepted
# NEW static pins of the active version inside infra/tests.
#
# Judgement semantics (minimal, auditable): a test-file line is a "static
# version pin" when it carries a standalone semver token equal to the CURRENT
# active version (SKILL.md frontmatter — the same authority the rest of this
# module reads) on a line that can actually execute or feed data. Pure `#`
# comment lines and docstrings are annotations — they cannot turn a suite red
# on a bump — so they are skipped (docstrings detected via ast; string CONTENT
# lines that merely start with `#`, e.g. fixture markdown headings, stay
# scanned). This captures the pre-fix defect shapes verbatim (FIX-352
# assertion argument string; FIX-353 module-level fixture head string) while
# synthetic versions (9.9.9), historical references (0.83.0 after the bump),
# and future targets (0.85.0 today) never equal the active version and pass.
# At the next bump today's future targets become equal and surface as WARN —
# derive them or exempt them then.
#
# Posture: WARN-only disclosure (0.85.0 conservative close; FAIL escalation
# is a later ruling). Findings name file:line plus the suggested derivation.
#
# Exemptions (FIX-354-style auditable ledger): synthetic fixture data and
# version-pair test inputs that legitimately mention the active version live
# in STATIC_PIN_EXEMPTIONS. Legacy triples use their original line and token.
# New rows also name a Python scope and the exact stripped source line.
# Only a unique match can suppress a hit; the line number is a lookup hint.
#
# FIX-462 (DEC-220): the sanctioned write path for this ledger is the
# machine writer — `verify_workflow.py pins register` / `pins re-anchor`
# (infra/pin_ledger.py; AST-anchored surgery, fail-closed validation,
# atomic write, shadow-scan post-check, provenance comment per write).
# Hand edits are alarmed by governance-write-guard face 6: rows outside
# the FIX-462 delivery-amnesty snapshot that carry no `pins ... op-...`
# provenance comment surface as WARN. The historical re-anchor chains
# above (FIX-416/418/421/442/453/459/460) predate the writer and stay as
# the amnesty record; future re-anchors go through the command.
STATIC_PIN_SCAN_DIR = "skills/software-project-governance/infra/tests"

_SEMVER_TOKEN_RE = re.compile(r"(?<![\d.])(\d+\.\d+\.\d+)(?![\d.])")

_REASON_FIXTURE_TABLE = (
    "fixture task-table heading/row — synthetic plan-tracker scenario data; "
    "aggregate projection semantics never compare task-table versions to the "
    "active version (shape survived the 0.83.0->0.84.0 bump unchanged)")
_REASON_MIGRATION_PAIR = (
    "migration_flag(plan, active) synthetic version-pair input or its echo "
    "assertion — relative-comparison semantics; neither operand is the real "
    "active version")
_REASON_INSTRUMENT_VERSION = (
    "instrument-version fixture data (\"check-injection-budget@X.Y.Z\") — a "
    "versioned identifier under test, not a pin of the active version; "
    "registered at the 0.85.0 bump (target file belongs to an in-flight "
    "untracked batch — re-audit these rows when the owning batch lands)")
_REASON_FUTURE_TARGET = (
    "synthetic future-target literal proving non-active semver tokens stay "
    "silent; it equals the active version only at the 0.85.0 bump (the "
    "FIX-361 designed bump-time double signal) and goes dormant afterwards")
_REASON_FIXTURE_ROW_TEXT = (
    "fixture task-table row text quoted as synthetic plan-tracker data; the "
    "version column is scenario payload and is never compared to the active "
    "version")
_REASON_GUARD_OUTPUT_ASSERT = (
    "assertion argument quoting the write-guard WARN disclosure's "
    "posture-origin version reference (the WARN posture was pinned by "
    "DEC-224 in 0.86.0; FEAT-064 delivered the family-BLOCK mechanism "
    "alongside it) — it pins a product-output statement, not the active "
    "version; re-audit if the disclosure wording changes (the "
    "stale-exemption audit below flags token drift automatically)")

STATIC_PIN_EXEMPTIONS = {
    "skills/software-project-governance/infra/tests/test_bootstrap_aggregate.py": [
        (116, "0.84.0", _REASON_FIXTURE_TABLE),
        (120, "0.84.0", _REASON_FIXTURE_TABLE),
        (121, "0.84.0", _REASON_FIXTURE_TABLE),
        (122, "0.84.0", _REASON_FIXTURE_TABLE),
        (212, "0.84.0", _REASON_FIXTURE_TABLE),
        (216, "0.84.0", _REASON_FIXTURE_TABLE),
        (217, "0.84.0", _REASON_FIXTURE_TABLE),
        (319, "0.84.0", _REASON_MIGRATION_PAIR),
        (322, "0.84.0", _REASON_MIGRATION_PAIR),
        (326, "0.84.0", _REASON_MIGRATION_PAIR),
        (331, "0.84.0", _REASON_MIGRATION_PAIR),
        (336, "0.84.0", _REASON_MIGRATION_PAIR),
        # FIX-459 0.99.0 bump-time row (e254584 payload bump): the
        # plan-newer operand of migration_flag("0.99.0", "0.84.0") —
        # relative-comparison scenario payload mirroring the 0.84.0 row on
        # the same line; dormant after this bump.
        (331, "0.99.0", _REASON_MIGRATION_PAIR),
        # 0.85.0 bump-time row (the FIX-361 designed double signal): this
        # fixture row was written with the then-future target while 0.84.0
        # was active, so it surfaces exactly once — at this bump.
        (123, "0.85.0", _REASON_FIXTURE_TABLE),
    ],
    # In-flight untracked batch (baseline/task-row/store tooling): rows pin
    # only fixture data; re-audit at landing per the reason text. NOTE: the
    # baseline-metadata file is being edited by its owning batch while this
    # bump runs — line numbers re-anchored 2026-09-19; the stale-exemption
    # audit below flags any further drift automatically. Re-anchored again
    # by FEAT-055 (0.86.0 batch 2.0 wiring: three import lines + guard-test
    # additions shifted the file; same six instrument-version fixture rows).
    "skills/software-project-governance/infra/tests/test_baseline_metadata.py": [
        (63, "0.85.0", _REASON_INSTRUMENT_VERSION),
        (318, "0.85.0", _REASON_INSTRUMENT_VERSION),
        (395, "0.85.0", _REASON_INSTRUMENT_VERSION),
        (566, "0.85.0", _REASON_INSTRUMENT_VERSION),
        (623, "0.85.0", _REASON_INSTRUMENT_VERSION),
        (741, "0.85.0", _REASON_INSTRUMENT_VERSION),
        # 0.86.0 bump-time row: instrument-version fixture added by the
        # FEAT-047 batch (same shape as the six rows above — a versioned
        # identifier under test, not a pin of the active version).
        (383, "0.86.0", _REASON_INSTRUMENT_VERSION),
    ],
    "skills/software-project-governance/infra/tests/test_task_row_update.py": [
        # pins re-anchor op-aa36175b6c8c4bc696600c6b9bb28aed (FIX-462): 74->75 via machine writer (token unchanged)
        (75, "0.85.0", _REASON_FIXTURE_ROW_TEXT, "<module>", "\"| **P1** | REL-081 | **0.85.0 版本规划与发布**（DEC-215② 授权——M-0 规划\""),
        # pins re-anchor op-67dd370746714e16afc6c94abdbc2ec7 (FIX-462): 76->77 via machine writer (token unchanged)
        (77, "0.85.0", _REASON_FIXTURE_ROW_TEXT, "<module>", "\"RISK-054~058 | 0.85.0 | 版本规划/任务排布（Release + Analyst → 双审 → \""),
        # 0.86.0 bump-time rows: fixture task-table rows written by the
        # FEAT-051 batch while 0.85.0 was active (the FIX-361 bump-time
        # double signal); the 目标版本 column is scenario payload.
        # pins re-anchor op-9a73b7478ed9481f8c7927e68342e7cc (FIX-462): 59->60 via machine writer (token unchanged)
        (60, "0.86.0", _REASON_FIXTURE_ROW_TEXT, "<module>", "\"TRIAGE-FEAT-049（机录 2026-09-19）；REL-082；DEC-221 | 0.86.0 | 产品代码\""),
        # pins re-anchor op-4250cbbcdafa4894b2e600d3b6503b42 (FIX-462): 68->69 via machine writer (token unchanged)
        (69, "0.86.0", _REASON_FIXTURE_ROW_TEXT, "<module>", "\"TRIAGE-FEAT-051（机录 2026-09-19）；REL-082；FEAT-049 | 0.86.0 | 产品\""),
        # pins re-anchor op-da934dfbb3584956bf5603acceb2f606 (FIX-462): 203->204 via machine writer (token unchanged)
        (204, "0.86.0", _REASON_FIXTURE_ROW_TEXT, "BaselineTests.test_status_cell_only_detection_ignores_narrative", "\"review | 0.86.0 | 执行面 review | 🔄 进行中——正常推进 |\")"),
        # pins re-anchor op-afb63ab0ae9a4278aea6526c1b2b2a5b (FIX-462): 421->422 via machine writer (token unchanged)
        (422, "0.86.0", _REASON_FIXTURE_ROW_TEXT, "PersistenceTests.test_chinese_content_byte_fidelity", "\"依据 | 0.86.0 | 执行面 | ⛔ BLOCKED——等待凭据修复 |\"))"),
        # pins re-anchor op-01d2435d2ff547d591cb3348af656598 (FIX-462): 441->442 via machine writer (token unchanged)
        (442, "0.86.0", _REASON_FIXTURE_ROW_TEXT, "PersistenceTests.test_special_characters_in_row_preserved", "\"与反引号 `code` | refs | 0.86.0 | 执行面 | 🔄 进行中——处理中 |\")"),
        # pins re-anchor op-85a6995d6cae4f249047532639fbb60c (FIX-462): 586->587 via machine writer (token unchanged)
        (587, "0.86.0", _REASON_FIXTURE_ROW_TEXT, "ReviewR1FixTests.test_flip_row_minimal_byte_diff", "row = (\"| **P2** | FIX-003 | 描述 cell | refs | 0.86.0 | 执行面 |\""),
        # FIX-422 re-audit: the committed-marker comment lines added to
        # test_flip_row_minimal_byte_diff shifted this row 594->597
        # (token unchanged, same row).
        # pins re-anchor op-9ba6efdf885c491da9eb7216f3a62d2e (FIX-462): 597->598 via machine writer (token unchanged)
        (598, "0.86.0", _REASON_FIXTURE_ROW_TEXT, "ReviewR1FixTests.test_flip_row_minimal_byte_diff", "expected = (\"| **P2** | FIX-003 | 描述 cell | refs | 0.86.0 | 执行面 |\""),
    ],
    "skills/software-project-governance/infra/tests/test_closure_chain.py": [
        # 0.86.0 bump-time row: FEAT-056 fixture tracker row (marked
        # 非真实计划面 in the row itself); version column is scenario payload.
        # FIX-383 re-audit: the hashlib/wgs import additions (3 lines incl.
        # the VW_PATH constant) shifted the row 83->86 (token unchanged).
        # FIX-665 re-audit: the correction-entry description block added above
        # the fixture head shifted the row 87->89 (token and row unchanged).
        # FIX-695 re-audit: the two sys.path lines added near the top of
        # test_closure_chain.py shifted the fixture row 89->91 (token unchanged).
        # pins re-anchor op-51ff95449e0547c682b6d89249a1916e (FIX-462): 86->87 via machine writer (token unchanged)
        (91, "0.86.0", _REASON_FIXTURE_ROW_TEXT),
    ],
    "skills/software-project-governance/infra/tests/test_triage_write_guard.py": [
        # 0.86.0 bump-time rows: FEAT-057 fixture tracker row (scenario
        # payload) + one assertion quoting the write-guard WARN disclosure
        # (the posture-origin version reference "0.86.0"). FEAT-060
        # re-audit: the three test-file import additions shifted both rows
        # 992->995 and 1138->1141 (tokens unchanged, same rows). FEAT-064
        # re-audit: two more import additions (governance_store +
        # decision_repository, the F-5 ② composition face) shifted the rows
        # 995->997 and 1141->1143; the disclosure's tail clause was also
        # rewritten (the BLOCK mechanism is delivered, not "left to 0.87")
        # — the "0.86.0" posture-origin token is unchanged on the same rows.
        # pins re-anchor op-02d6f10fa288497fa89b512ed64af90c (FIX-462): 1004->972 via machine writer (token unchanged)
        (972, "0.86.0", _REASON_FIXTURE_ROW_TEXT, "RowFamilyReconciliationTests", "\"| **P1** | FEAT-057 | 行族对账夹具票 | — | 0.86.0 | closure | \""),
        # pins re-anchor op-275db2c2726841f7b18fbe6c3496793f (FIX-462): 1150->1118 via machine writer (token unchanged)
        (1118, "0.86.0", _REASON_GUARD_OUTPUT_ASSERT, "RowFamilyReconciliationTests.test_bare_row_changes_warn_loudly_with_writer_guidance", "self.assertIn(\"WARN 姿态 0.86.0\", by_key[row_id][\"detail\"])"),
    ],
    "skills/software-project-governance/infra/tests/test_static_version_pins.py": [
        # FIX-411 re-anchor: the sandbox-fixture hardening import additions
        # shifted the row 158->166 (token unchanged).
        # pins re-anchor op-0d25848adfe445ae9b8cb515b7f036ca (FIX-462): 166->167 via machine writer (token unchanged)
        (167, "0.85.0", _REASON_FUTURE_TARGET),
    ],
    # 0.87.0 bump-time rows (the FIX-361 designed double signal): FIX-366's
    # bump-scenario regression constant (NEW_VERSION) and FIX-371's fixture
    # tracker row (目标版本 column = scenario payload, row self-marked
    # fixture task) were written with the then-future target while 0.86.0
    # was active, so each surfaces exactly once — at this bump.
    "skills/software-project-governance/infra/tests/test_release_projection.py": [
        (35, "0.87.0", _REASON_FUTURE_TARGET),
    ],
    # 0.93.0 bump-time rows (same designed double signal): the release-
    # admission fixture worlds written by the 0.93.0-window tickets carry
    # the then-future target "0.93.0" in scenario-payload cells — an
    # explicit deferral above the release payload (DEC-286(7) path) and a
    # machine-signal-outside-payload row. Each surfaces exactly once, at
    # this bump.
    "skills/software-project-governance/infra/tests/test_provenance_domain.py": [
        (323, "0.93.0", _REASON_FUTURE_TARGET),
        (342, "0.93.0", _REASON_FUTURE_TARGET),
    ],
    "skills/software-project-governance/infra/tests/test_verify_workflow.py": [
        # (History of the removed 0.88.0 row:) the FIX-376 F-6① legacy REQ
        # fixture row entry (12742, "0.88.0") was REMOVED at the 0.89.0 bump
        # per the FIX-361 self-dormancy design: with 0.89.0 active, the row
        # can no longer match the scan (token != active version), so the
        # entry is dead-ledger weight (M-1 static-pin 消解清单, REL-087
        # precedent). The fixture row itself stays untouched — its 0.88.0
        # token is scenario payload that simply goes non-active. The same
        # bump also removed the 0.88.0 bump-time blocks that had been added
        # at the previous bump for the 0.87.0-window fixture worlds
        # (test_archive.py 4586/4595 from FIX-384, test_governance_store.py
        # 493 from FIX-379) — same self-dormancy ruling, fixture rows
        # untouched. Earlier history, kept for the audit chain: the FIX-371
        # fixture row + the FIX-376 legacy REQ row entries were removed at
        # the 0.88.0 bump the same way after FIX-388 re-anchored 12375->12550
        # (caught by the stale-exemption audit / RealTreeContractTests — the
        # designed rot-guard working) and FIX-380 re-anchored
        # 12550->12534 / 12674->12658 and FIX-382 re-anchored
        # 12534->12614 / 12658->12738 (each caught by the same rot-guard).
        # Line anchoring kept over dynamizing (token-content anchors read as
        # the blanket-allow shape this ledger exists to prevent).
        # 0.93.0 bump-time rows: the FEAT-080 provenance-rows derivation
        # fixture (TaskDep target_version) and its passthrough assertion —
        # scenario payload with the then-future target, surfaces exactly
        # once at this bump. (FIX-410 re-anchor +82; FIX-411 re-anchor +5
        # — the D-group sandbox-fixture conversions shifted both rows.
        # FIX-416 re-anchor +54: FIX-415's HotFact pinning insertion shifted
        # all four rows below without re-anchoring (RealTreeContractTests
        # rot-guard caught the stale ledger at fe0afcb); FIX-416 places its
        # own additions at EOF (zero further drift) and re-anchors to the
        # actual token lines. FIX-418: the FEAT-080 fixture + assertion
        # rows were DISSOLVED by deriving the target version
        # (read_active_version(), DEC-213③ / FIX-352/353 shape) — dead
        # ledger weight removed per the M-1 dissolution precedent above.)
        # The two FIX-405 SD-integrity readiness tests call
        # check_release_readiness(version="0.93.0") — written with the
        # then-future release as the gate's version parameter; surfaces
        # once at this bump (rows re-anchored by the FIX-408 hermetic
        # hardening, tokens unchanged; FIX-410 re-anchor +82; FIX-411 +5;
        # FIX-416 +54; FIX-418 re-anchor +17: the FIX-300 cwd pin + the
        # FEAT-080 derive shifted both rows below — see the note above.
        # FEAT-081 re-anchor +479: the B4 M2 词集检测 test classes inserted
        # after B3ProvenanceWiringTests shifted both rows without touching
        # the tokens — rot-guard caught the stale ledger, re-anchored to
        # the actual token lines, same FIX-416/FIX-418 discipline.)
        # FIX-421 re-anchor +46: the Check 28c status-cell regression tests
        # inserted after the FIX-399 block shifted both rows below — tokens
        # unchanged, re-anchored to the actual token lines.
        # FIX-442 re-anchor +97: the Check 28u concurrent-write-tolerance
        # test class inserted after the FEAT-016 release-gate block shifted
        # all four rows below without touching the tokens (rot-guard caught
        # the stale ledger); re-anchored to the actual token lines.
        # FEAT-100 re-anchor +39: the pi adapter fixture branch + matrix/E2E
        # tests inserted above shifted all four rows below without touching
        # the tokens (rot-guard caught the stale ledger at check time);
        # re-anchored to the actual token lines, same discipline.
        # FEAT-100 staged-delta re-anchor +37 (CODE R2 F-R2-1): the
        # incremental+fix-round test insertions above shifted all four rows
        # below without touching the tokens (rot-guard caught the stale
        # ledger); re-anchored to the actual token lines, same discipline.
        # FEAT-101 re-anchor -20: the platform-set reduction fixture removals
        # above (adapter branch/loop/matrix/projection fixtures) shifted all
        # four rows below without touching the tokens (rot-guard caught the
        # stale ledger); re-anchored to the actual token lines, same discipline.
        # FIX-453 phase2: fixture isolation tests shift these four anchors;
        # frozen payload lines/reasons are byte-equivalent (diagnostic hashes).
        # FIX-459 re-anchor +5: the REL-103 e254584 payload's test
        # insertions shifted all four rows without touching the tokens
        # (rot-guard caught the stale ledger at fb56415; CI never saw it —
        # the FIX-458 hook-pin integrity FAIL killed the run before the
        # unit-test step); re-anchored to the actual token lines.
        # pins re-anchor op-723c77d82ce146bebaf2f6a6ab8bfce9 (FIX-462): 18606->18606 via machine writer (token unchanged)
        (18606, "0.93.0", _REASON_FUTURE_TARGET, "SdIntegrityGateTests.test_release_readiness_carries_sd_integrity_face", "result = vw.check_release_readiness(version=\"0.93.0\")"),
        # pins re-anchor op-30c944f4a1d64051a580a751dc1c7144 (FIX-462): 18636->18636 via machine writer (token unchanged)
        (18636, "0.93.0", _REASON_FUTURE_TARGET, "SdIntegrityGateTests.test_release_readiness_surfaces_projection_plan_error", "result = vw.check_release_readiness(version=\"0.93.0\")"),
        # 0.94.0 bump-time rows (the FIX-361 designed double signal): the
        # FEAT-081 B4 M2 词集检测 fixtures (_TRACKER_SEED /
        # _TRACKER_DEFERRED_ROW) carry the then-future target 0.94.0 in the
        # 目标版本 column — scenario payload written while 0.93.1 was active,
        # surfacing exactly once at this bump; the word-set judgement
        # consumes the row text, never the version cell.
        # pins re-anchor op-30e8d561a7954fa3bd77f87d2f1e9a50 (FIX-462): 18110->18110 via machine writer (token unchanged)
        (18110, "0.94.0", _REASON_FIXTURE_ROW_TEXT, "DeferredRegistrationFace5Tests", "\"| **P1** | FEAT-081 | 词集夹具票 | — | 0.94.0 | closure | \""),
        # pins re-anchor op-b5bf500b1ff3452eb29db350fb5584b7 (FIX-462): 18113->18113 via machine writer (token unchanged)
        (18113, "0.94.0", _REASON_FIXTURE_ROW_TEXT, "DeferredRegistrationFace5Tests", "\"| **P2** | FEAT-082 | 下版处理 票 | — | 0.94.0 | closure | \""),
        # pins register op-5ebacfe9dd2b428aa62cf0c2f5afb94d (FIX-462): machine-written exemption for a live scan hit
        (27300, "0.103.2", _REASON_FIXTURE_ROW_TEXT, "Fix666EvidenceColumnOrderTests.test_implementation_row_with_review_word_in_description_counts", "result = self._debt(\"| P1 | FIX-485 | item | - | 0.103.2 | tests | 进行中 |\", row)"),
        # pins register op-ee9dbc2dc2de407c8561286b78bc5232 (FIX-462): machine-written exemption for a live scan hit
        (27310, "0.103.2", _REASON_FIXTURE_ROW_TEXT, "Fix666EvidenceColumnOrderTests.test_review_type_row_is_not_counted_as_execution", "result = self._debt(\"| P1 | FIX-486 | item | - | 0.103.2 | tests | 进行中 |\", row)"),
        # pins register op-ae015361947541ce86ce5117f4bc3c79 (FIX-462): machine-written exemption for a live scan hit
        (27345, "0.103.2", _REASON_FIXTURE_ROW_TEXT, "Fix670TaskDiagnosticsTests.test_non_delivery_only_origin_is_diagnostic_only", "\"| P1 | FIX-665 | item | - | 0.103.2 | tests | 进行中 |\","),
        # pins register op-4b8359fb75874528804ce7ed22ab34cd (FIX-462): machine-written exemption for a live scan hit
        (27346, "0.103.2", _REASON_FIXTURE_ROW_TEXT, "Fix670TaskDiagnosticsTests.test_non_delivery_only_origin_is_diagnostic_only", "\"| P1 | FIX-6700 | item | - | 0.103.2 | tests | 进行中 |\","),
        # pins register op-db4d73fa158549228263ddcda351e501 (FIX-462): machine-written exemption for a live scan hit
        (27389, "0.103.2", _REASON_FIXTURE_ROW_TEXT, "Fix670CliJsonTests._fixture", "\"| P1 | FIX-665 | item | - | 0.103.2 | tests | 进行中 |\","),
    ],
    # 0.95.0 bump-time rows (the FIX-361 designed double signal): the
    # FEAT-076 Q6 date-window fallback fail-closed fixture (roadmap row
    # text) carries the then-future window-end 0.95.0 in the version
    # cell — scenario payload written in the 0.93.0 window, dormant
    # through 0.94.0, surfacing exactly once at this bump; the
    # fail-closed judgement consumes the released-status cell, never
    # the version cell.
    "skills/software-project-governance/infra/tests/test_archive.py": [
        # FIX-453: unchanged Q6 roadmap fixture/reason; intervening test
        # additions moved the exact token anchor from 5862 to 5870.
        (5870, "0.95.0", _REASON_FIXTURE_ROW_TEXT),
        # FIX-459 0.99.0 bump-time rows (e254584 payload bump surfaced
        # three then-future synthetics): the migrate_by_version window
        # operand is a synthetic future-cycle pair input; the two task-row
        # version cells are out-of-range scenario payload — the judgement
        # consumes the migration window, never the active version.
        (549, "0.99.0", _REASON_MIGRATION_PAIR),
        (724, "0.99.0", _REASON_FIXTURE_ROW_TEXT),
        (4005, "0.99.0", _REASON_FIXTURE_ROW_TEXT),
    ],
    # FIX-459 0.99.0 bump-time row (e254584 payload bump surfaced the
    # then-future synthetic): the FIX-903 active-task fixture row carries
    # 0.99.0 in the 目标版本 column — scenario payload proving in-flight
    # rows stay hot through evidence migration; never compared to the
    # active version.
    # FIX-460 re-anchor +19 (final hand re-anchor; class fix = FIX-462 pins
    # machine-writer (TRIAGE-FIX-462, DEC-220)): the guarded-import shim +
    # visible skip marker added at the module head shifted the token line
    # 61->80; token and reason unchanged, re-anchored to the actual line.
    # 0.89.0 bump-time rows (the FIX-361 designed double signal): fixture
    # worlds written by the 0.89.0-window tickets (FIX-390/393/394) carrying
    # the then-future target in scenario-payload cells — each surfaces
    # exactly once, at this bump.
    "skills/software-project-governance/infra/tests/test_fix390_structured_status_judgment.py": [
        # FIX-390 fixture world: rows 190/306 are fixture task-table row
        # templates ({format} placeholders — the 目标版本 column is
        # synthetic scenario payload); row 202 is the fixture plan-tracker
        # 工作流版本 line of the same synthetic world. The structured-status
        # judgment consumes the status/basis columns, never the version cell.
        (190, "0.89.0", _REASON_FIXTURE_ROW_TEXT),
        (202, "0.89.0", _REASON_FIXTURE_TABLE),
        (306, "0.89.0", _REASON_FIXTURE_ROW_TEXT),
    ],
    "skills/software-project-governance/infra/tests/test_fix393_writer_terminal_states.py": [
        # FIX-393 fixture tracker rows/templates (version column = scenario
        # payload, one row template with {format} placeholders); the
        # writer-terminal-state vocabulary tests consume the status cells,
        # never the version cell.
        (103, "0.89.0", _REASON_FIXTURE_ROW_TEXT),
        # pins re-anchor op-13887ac590b04860a0cb410a10b7dcaf (FIX-462): 174->202 via machine writer (token unchanged)
        (202, "0.89.0", _REASON_FIXTURE_ROW_TEXT, "TestTaskPriorityWriterTerminal._row", "return \"| {0} | {1} | fixture {1} | {2} | 0.89.0 | 产品代码 | {3} |\\n\".format("),
        # pins re-anchor op-ea1f2872d5d5436d93edb01c5285d665 (FIX-462): 311->339 via machine writer (token unchanged)
        (339, "0.89.0", _REASON_FIXTURE_ROW_TEXT, "TestVerifyWorkflowWriterTerminal.test_active_execution_packet_tasks_excludes_delivered_rows", "\"| **P1** | FIX-9102 | t | — | 0.89.0 | 产品代码 | \""),
        # pins re-anchor op-69482e0909f844c1ab6b538090f5d638 (FIX-462): 313->341 via machine writer (token unchanged)
        (341, "0.89.0", _REASON_FIXTURE_ROW_TEXT, "TestVerifyWorkflowWriterTerminal.test_active_execution_packet_tasks_excludes_delivered_rows", "\"| **P1** | FIX-9103 | t | — | 0.89.0 | 产品代码 | \""),
    ],
    "skills/software-project-governance/infra/tests/test_fix394_progress_suffix_refresh.py": [
        # FIX-394 fixture tracker row + row template (version column =
        # scenario payload); the suffix-refresh assertions consume the
        # status-column progress suffix, never the version cell.
        # FIX-422 re-audit: the FIX-422 additions (docstring expansion,
        # the ✅-marked reference fixture and the completion-marker test
        # class) shifted both rows 100->115 and 500->529 (tokens
        # unchanged, same rows).
        (115, "0.89.0", _REASON_FIXTURE_ROW_TEXT),
        (529, "0.89.0", _REASON_FIXTURE_ROW_TEXT),
    ],
    # pins register op-307995a179bf4578b0092d870b7f0354 (FIX-462): new file-key block — the file had no exemptions yet
    "skills/software-project-governance/infra/tests/test_rel108_s26_completed_review_scope.py": [
        # pins register op-307995a179bf4578b0092d870b7f0354 (FIX-462): machine-written exemption for a live scan hit
        (25, "0.102.0", "Historical S26 project adoption regression: final established version below the fixed 0.102.1 policy threshold.", "<module>", "BEFORE_S26 = \"0.102.0\""),
        # pins register op-d513ec4cc17e49978db95f447e67d893 (FIX-462): machine-written exemption for a live scan hit
        (26, "0.102.1", "Historical S26 project adoption regression: fixed first applicable workflow version, independent of the installed release.", "<module>", "FIRST_S26 = \"0.102.1\""),
    ],
    # pins register op-53eeaedf2ed74d31a7627384d762f6ba (FIX-462): new file-key block — the file had no exemptions yet
    "skills/software-project-governance/infra/tests/test_fix687_question_authority.py": [
        # pins register op-53eeaedf2ed74d31a7627384d762f6ba (FIX-462): machine-written exemption for a live scan hit
        (82, "0.103.3", "历史提问原文的逐字引用（待裁决账本 Q-0040 第 1 问，2026-12-14 登记；按 2026-12-16 的登记处导出件逐字引用）作为规则 5 的测试夹具输入；版本号是引文里的场景内容，从不与当前版本比较；引文位置变化时用 pins re-anchor 迁移。", "<module>", "\"前一道已随 0.103.3 的发布完成，现在只差授权这一项。\""),
        # pins register op-1e497b7d2a004a4c97546aed1af86adc (FIX-462): machine-written exemption for a live scan hit
        (87, "0.104.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "<module>", "\"（新增字节能压下多少，要到 0.104.0 实测才定）。\""),
        # pins register op-728bc3387dce49cbbe984abff157a4f5 (FIX-462): machine-written exemption for a live scan hit
        (94, "0.104.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "<module>", "\"0.104.0、0.105.0、0.106.0 三个版本？题面和选项里的版本号、版本数按建议的排法写；\""),
        # pins register op-e4a90d5ddb734d0082c1ea0bf99bd1a6 (FIX-462): machine-written exemption for a live scan hit
        (96, "0.104.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "<module>", "\"原路线图给 0.104.0 设了两道前提：补丁成品回验完成、另行取得开工授权。\""),
        # pins register op-02550d25a65141c3980ce8b8cb610f80 (FIX-462): machine-written exemption for a live scan hit
        (128, "0.104.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "<module>", "\"原定 0.104.0 及之后的版本计划怎么让位？建议这次演进占 0.104.0、0.105.0、0.106.0 \""),
        # pins register op-e546a179fa8e48aeaec3d5da6dfe91c6 (FIX-462): machine-written exemption for a live scan hit
        (129, "0.104.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "<module>", "\"三个版本：0.104.0 先立度量基线，再做只读检索索引、更紧凑的状态输出、\""),
        # pins register op-c1a04e5d467b44e7b5d9ef30d2925333 (FIX-462): machine-written exemption for a live scan hit
        (135, "0.104.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "<module>", "\"原计划的 0.104.0、0.105.0、0.106.0 及以后三批各自整体后移三个版本位，\""),
        # pins register op-64e1e351a2994954be6045f300f70a98 (FIX-462): machine-written exemption for a live scan hit
        (144, "0.104.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "<module>", "\"排法定了不等于开工：0.104.0 的开工授权另有一问。不答复就停在规划阶段。怎么排？\""),
        # pins register op-4551fffe5462481cb8ab7c9e54f97416 (FIX-462): machine-written exemption for a live scan hit
        (151, "0.104.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "<module>", "\"建议里有一处例外要说明：从 0.104.0 起，两类低后果的机器记录不再逐次落盘——\""),
        # pins register op-ef0daf7562c14925a6580b0889f9136a (FIX-462): machine-written exemption for a live scan hit
        (1157, "0.104.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "QuestionAuthorityTests.nine_question_sheets", "\"只授权 0.104.0\","),
        # pins register op-d34f506e4a2c4676abfa4016d2313c03 (FIX-462): machine-written exemption for a live scan hit
        (1233, "0.104.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "QuestionAuthorityTests.nine_question_sheets", "\"原 0.104.0 那一批里让各宿主平台能力整齐对齐的部分，要晚三个版本才交付。\","),
        # pins register op-5fed696956f348a180891d395eae65a7 (FIX-462): machine-written exemption for a live scan hit
        (1274, "0.104.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "QuestionAuthorityTests.nine_question_sheets", "\"上述两类机器记录不再有逐次历史——这来自 0.104.0 的落盘瘦身，选本项或备选一都会带上。\","),
        # pins register op-e0df97ad65254637af2d9f6153f1961c (FIX-462): machine-written exemption for a live scan hit
        (1414, "0.104.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "QuestionAuthorityTests.test_rewritten_plain_questions_pass", "\"0.104.0、0.105.0、0.106.0 三个版本？授权后从包含已核验补丁的远端主干取基线，\""),
        # pins register op-21184e219ee544da948c52860678398c (FIX-462): machine-written exemption for a live scan hit
        (1426, "0.104.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "QuestionAuthorityTests.test_rewritten_plain_questions_pass", "\"只授权 0.104.0\","),
        # pins register op-7d0ea75e29e74899b6f23edfccf11d4a (FIX-462): machine-written exemption for a live scan hit
        (74, "0.105.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "<module>", "\"建议维持不进 Git，并在 0.105.0 交付一个只读的交接导出包，包含活跃单元、目标契约、\""),
        # pins register op-daae46208ea44e0682311da07fbe44e0 (FIX-462): machine-written exemption for a live scan hit
        (89, "0.105.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "<module>", "\"但要等 0.105.0 实测之后再提才有依据；备选二：上调或取消证据账本的专用阈值。\""),
        # pins register op-f4a7511b07364d888df8f3a309ecf51f (FIX-462): machine-written exemption for a live scan hit
        (94, "0.105.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "<module>", "\"0.104.0、0.105.0、0.106.0 三个版本？题面和选项里的版本号、版本数按建议的排法写；\""),
        # pins register op-520fb6c4c2434550a875119ad9f30dbe (FIX-462): machine-written exemption for a live scan hit
        (128, "0.105.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "<module>", "\"原定 0.104.0 及之后的版本计划怎么让位？建议这次演进占 0.104.0、0.105.0、0.106.0 \""),
        # pins register op-4838e6418ac64caba37cdd4e7a3975e3 (FIX-462): machine-written exemption for a live scan hit
        (132, "0.105.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "<module>", "\"0.105.0 做规则文档的按需读取、长任务的上下文与成本控制、\""),
        # pins register op-ace030a9de1345869906023d715d0208 (FIX-462): machine-written exemption for a live scan hit
        (135, "0.105.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "<module>", "\"原计划的 0.104.0、0.105.0、0.106.0 及以后三批各自整体后移三个版本位，\""),
        # pins register op-753ea4ecc99c44cc9d6a74c8b3bee262 (FIX-462): machine-written exemption for a live scan hit
        (143, "0.105.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "<module>", "\"备选是把演进并成两个版本（事件日志并入 0.105.0），或保持原顺序、把演进排在后面。\""),
        # pins register op-59193af9f38c4329872f96004dca8878 (FIX-462): machine-written exemption for a live scan hit
        (1120, "0.105.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "QuestionAuthorityTests.nine_question_sheets", "\"现在没有实测依据，要等 0.105.0 之后才能提；改的是您裁定的阈值。\","),
        # pins register op-113448494e8240caa14128fc97cc115a (FIX-462): machine-written exemption for a live scan hit
        (1414, "0.105.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version numbers are quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "QuestionAuthorityTests.test_rewritten_plain_questions_pass", "\"0.104.0、0.105.0、0.106.0 三个版本？授权后从包含已核验补丁的远端主干取基线，\""),
    ],
    # pins register op-7efd3e37db4a4c6792ed3d4d10f3f6ca (FIX-462): new file-key block — the file had no exemptions yet
    "skills/software-project-governance/infra/tests/test_baseline_probes.py": [
        # pins register op-7efd3e37db4a4c6792ed3d4d10f3f6ca (FIX-462): machine-written exemption for a live scan hit
        (128, "0.104.0", "D0 baseline probe instrument version fixture (package version 0.104.0-d0.1), not the active release version; bump-time double signal; re-audit if the probe version changes.", "HelperTests.test_package_envelope_helpers", "self.assertTrue(PACKAGE_VERSION.startswith(\"0.104.0\"))"),
        # pins register op-6410f51d85474e7889ca55893e2c73e9 (FIX-462): machine-written exemption for a live scan hit
        (1129, "0.104.0", "D0 closeout/register probe fixture version (synthetic register payload), not the active release version; bump-time double signal; re-audit if the probe fixture changes.", "CloseoutTests.test_closeout_register_cli_and_version_start", "\"version\": \"0.104.0\","),
        # pins register op-8e41a7059e3147139c82815cc9739036 (FIX-462): machine-written exemption for a live scan hit
        (1141, "0.104.0", "D0 closeout/register probe fixture version (synthetic register payload), not the active release version; bump-time double signal; re-audit if the probe fixture changes.", "CloseoutTests.test_closeout_register_cli_and_version_start", "self.assertEqual(report[\"register\"][\"version\"], \"0.104.0\")"),
        # pins register op-41441529c86c4c91b047737951f961d6 (FIX-462): machine-written exemption for a live scan hit
        (1165, "0.104.0", "D0 closeout/register probe fixture version (synthetic register payload), not the active release version; bump-time double signal; re-audit if the probe fixture changes.", "CloseoutTests.test_closeout_register_cli_and_version_start", "self.assertEqual(payload[\"register\"][\"version\"], \"0.104.0\")"),
    ],
    # pins register op-14cf122e80164e37b019f6f3d8872f46 (FIX-462): new file-key block — the file had no exemptions yet
    "skills/software-project-governance/infra/tests/test_bootstrap_compact_index.py": [
        # pins register op-14cf122e80164e37b019f6f3d8872f46 (FIX-462): machine-written exemption for a live scan hit
        (106, "0.104.0", "D3 fixture plan-tracker header version line; scenario fixture payload for compact-index tests, never compared to the active release version.", "_plan_text", "\"- **工作流版本**: 0.104.0\","),
        # pins register op-31f33061e06e423483a4519bbe5e6c96 (FIX-462): machine-written exemption for a live scan hit
        (114, "0.104.0", "Fixture task-table row version column (synthetic plan-tracker scenario payload); never compared to the active release version.", "_plan_text", "lines.append(\"| %s | %s | %s | TRIAGE | 0.104.0 | 验收要求 | %s |\" % ("),
    ],
    # pins register op-79b4d8c113e94d338db5a96cc0698f6b (FIX-462): new file-key block — the file had no exemptions yet
    "skills/software-project-governance/infra/tests/test_governance_progress.py": [
        # pins register op-79b4d8c113e94d338db5a96cc0698f6b (FIX-462): machine-written exemption for a live scan hit
        (88, "0.104.0", "D4 fixture plan-tracker header version line; scenario fixture payload for progress tests, never compared to the active release version.", "_plan_text", "\"- **工作流版本**: 0.104.0\","),
        # pins register op-e1efbeddcb5f4b8194ea9230199348f1 (FIX-462): machine-written exemption for a live scan hit
        (96, "0.104.0", "Fixture task-table row version column (synthetic plan-tracker scenario payload); never compared to the active release version.", "_plan_text", "lines.append(\"| %s | %s | %s | TRIAGE | 0.104.0 | 验收要求 | %s |\" % ("),
    ],
    # pins register op-daf6e0b3e80148179804e3b9adea5cc2 (FIX-462): new file-key block — the file had no exemptions yet
    "skills/software-project-governance/infra/tests/test_loop_status_brief.py": [
        # pins register op-daf6e0b3e80148179804e3b9adea5cc2 (FIX-462): machine-written exemption for a live scan hit
        (106, "0.104.0", "D3 fixture plan-tracker header version line; scenario fixture payload for brief tests, never compared to the active release version.", "_plan_text", "\"- **工作流版本**: 0.104.0\","),
        # pins register op-a35b55cd1bc04a5ab5db45894beaf7e7 (FIX-462): machine-written exemption for a live scan hit
        (114, "0.104.0", "Fixture task-table row version column (synthetic plan-tracker scenario payload); never compared to the active release version.", "_plan_text", "lines.append(\"| %s | %s | %s | TRIAGE | 0.104.0 | 验收要求 | %s |\" % ("),
    ],
    # pins register op-fa08eb71106044d49231bc3961ab47a9 (FIX-462): new file-key block — the file had no exemptions yet
    "skills/software-project-governance/infra/tests/test_windows_d3.py": [
        # pins register op-fa08eb71106044d49231bc3961ab47a9 (FIX-462): machine-written exemption for a live scan hit
        (98, "0.104.0", "D3 Windows fixture plan-tracker header version line; scenario fixture payload, never compared to the active release version.", "_make_project", "\"- **工作流版本**: 0.104.0\", \"\","),
        # pins register op-9ad47daed6ed4bf4970cd9049c3d1040 (FIX-462): machine-written exemption for a live scan hit
        (104, "0.104.0", "Fixture task-table row version column (synthetic plan-tracker scenario payload); never compared to the active release version.", "_make_project", "lines.append(\"| %s | %s | %s | TRIAGE | 0.104.0 | 验收要求 | %s |\" % ("),
    ],
    # pins register op-3f72b1e3d1c74d4c9748cd8d1c379cef (FIX-462): new file-key block — the file had no exemptions yet
    "skills/software-project-governance/infra/tests/test_windows_d4.py": [
        # pins register op-3f72b1e3d1c74d4c9748cd8d1c379cef (FIX-462): machine-written exemption for a live scan hit
        (82, "0.104.0", "D4 Windows fixture plan-tracker header version line; scenario fixture payload, never compared to the active release version.", "_make_project", "\"- **工作流版本**: 0.104.0\", \"\","),
        # pins register op-2219fcbf00f64a31b0d3487e3993a66d (FIX-462): machine-written exemption for a live scan hit
        (88, "0.104.0", "Fixture task-table row version column (synthetic plan-tracker scenario payload); never compared to the active release version.", "_make_project", "lines.append(\"| %s | %s | %s | TRIAGE | 0.104.0 | 验收要求 | %s |\" % ("),
    ],
    # pins register op-dc5cab0c585b4624bab924aea0898516 (FIX-462): new file-key block — the file had no exemptions yet
    "skills/software-project-governance/infra/tests/test_governance_index.py": [
        # pins register op-dc5cab0c585b4624bab924aea0898516 (FIX-462): machine-written exemption for a live scan hit
        (56, "0.104.0", "Fixture task-table row version column (synthetic plan-tracker scenario payload); never compared to the active release version.", "_make_governance", "\"| P1 | FEAT-001 | 索引测试任务 Alpha | 测试 | 0.104.0 | 实现索引 | 进行中 |\\n\""),
        # pins register op-cf833fe567124c7ca1b58d82cc6a38db (FIX-462): machine-written exemption for a live scan hit
        (57, "0.104.0", "Fixture task-table row version column (synthetic plan-tracker scenario payload); never compared to the active release version.", "_make_governance", "\"| **P2** | FIX-002 | 修复测试任务 Beta | 测试 | 0.104.0 | 修复缺陷 | 完成 |\\n\""),
    ],
    # pins register op-ac4da1a039714a099a7bed5a82857780 (FIX-462): new file-key block — the file had no exemptions yet
    "skills/software-project-governance/infra/tests/test_governance_search.py": [
        # pins register op-ac4da1a039714a099a7bed5a82857780 (FIX-462): machine-written exemption for a live scan hit
        (73, "0.104.0", "Fixture task-table row version column (synthetic plan-tracker scenario payload); never compared to the active release version.", "<module>", "| P1 | FEAT-121 | 普通工单瘦身与资源试用 | TRIAGE | 0.104.0 | 验收 | 进行中 |"),
        # pins register op-72e01e4500204cc08563f2f5897b5db7 (FIX-462): machine-written exemption for a live scan hit
        (74, "0.104.0", "Fixture task-table row version column (synthetic plan-tracker scenario payload); never compared to the active release version.", "<module>", "| P1 | FIX-504 | 续办单笔事务夹具 | TRIAGE | 0.104.0 | 验收 | 进行中 |"),
        # pins register op-cbde6cf05d404182bd995a5d6aea2e23 (FIX-462): machine-written exemption for a live scan hit
        (75, "0.104.0", "Fixture task-table row version column (synthetic plan-tracker scenario payload); never compared to the active release version.", "<module>", "| P2 | FEAT-200 | 归档证据任务 | TRIAGE | 0.104.0 | 验收 | 进行中 |"),
    ],
    # pins register op-00c7e7eec8134790b7ad91eb51c5ce6b (FIX-462): new file-key block — the file had no exemptions yet
    "skills/software-project-governance/infra/tests/test_fix701_question_paraphrase.py": [
        # pins register op-00c7e7eec8134790b7ad91eb51c5ce6b (FIX-462): machine-written exemption for a live scan hit
        (89, "0.104.0", "Historical question/roadmap quotation fixture (verbatim scenario text); version number is quoted content, never compared to the active release version; migrate via pins re-anchor if quotation lines shift.", "ParaphraseNormalizationTests.test_replay_q0042_rewrite_keeps_the_original_rule_verdict", "\"建议里有一处例外要说明：从 0.104.0 起，两类影响很小的记录不再每次保存——\""),
    ],
    # pins register op-c5439154ed194fc289810ce710e8b990 (FIX-462): new file-key block — the file had no exemptions yet
    "skills/software-project-governance/infra/tests/test_d11_evidence_body.py": [
        # pins register op-c5439154ed194fc289810ce710e8b990 (FIX-462): machine-written exemption for a live scan hit
        (65, "0.105.0", "D11 fixture plan-tracker task row (synthetic scenario payload); task-table version column is fixture data, never compared to the active release version.", "_make_gov", "\"| P1 | FEAT-148 | D11 | — | 0.105.0 | dev | 🆕 待启动 |\\n\")"),
        # pins register op-92e7267da7de4e7588721b3d08fcbb2f (FIX-462): machine-written exemption for a live scan hit
        (611, "0.105.0", "D11 test fixture text naming the 0.105.0 D7 delivery scope in a synthetic evidence description; quoted scenario content, never compared to the active release version.", "R1ExternalBodyThresholdTests._oversized_shape_cells", "\"落实 DEC-705/DEC-708 与 0.105.0 D7 长任务上下文与治理动作成本杠杆\""),
        # pins register op-a0de5531d3bb4cbebdcfe6cc30abd66f (FIX-462): machine-written exemption for a live scan hit
        (816, "0.105.0", "D11 fixture evidence-queue version input for Check 45 effective-date test; synthetic scenario payload (version=0.105.0), never compared to the active release version.", "R1ReaderAndGateTests.test_check45_narrowing_uses_full_findings_tenth_row", "version=\"0.105.0\", task_ids=frozenset({\"FIX-900\"}))"),
    ],
    # pins register op-ed7414fba1974932ab2f5d1e820c2e37 (FIX-462): new file-key block — the file had no exemptions yet
    "skills/software-project-governance/infra/tests/test_d8_closeout.py": [
        # pins register op-ed7414fba1974932ab2f5d1e820c2e37 (FIX-462): machine-written exemption for a live scan hit
        (1184, "0.105.0", "D8 fixture closeout register version (0.105.0) for Check 46 applicability test; synthetic scenario payload, never compared to the active release version.", "Check46ApplicabilityTests.test_higher_lone_register_does_not_mask_lower_triggered_version", "\"version\": \"0.105.0\","),
        # pins register op-4b1e959a5f5248d9a70004c8fc3e5cf9 (FIX-462): machine-written exemption for a live scan hit
        (1199, "0.105.0", "D8 assertion echoing the synthetic closeout register version (0.105.0); fixture payload, never compared to the active release version.", "Check46ApplicabilityTests.test_higher_lone_register_does_not_mask_lower_triggered_version", "self.assertEqual(result[\"version\"], \"0.105.0\")"),
    ],
    # pins register op-66da912df9d04b848ed8f0b448b81ea2 (FIX-462): new file-key block — the file had no exemptions yet
    "skills/software-project-governance/infra/tests/test_deferred_registration_context.py": [
        # pins register op-66da912df9d04b848ed8f0b448b81ea2 (FIX-462): machine-written exemption for a live scan hit
        (35, "0.105.0", "D7/future-target wording fixture ('integrated until v0.105.0') for deferred-registration context normalization; quoted scenario text, never compared to the active release version.", "DeferredContextTests.test_archived_future_handoffs_and_work_limit_deferrals", "(\"集成留到 v0.105.0\", \"留到\"),"),
    ],
    # pins register op-880c4dcae5294a9288b4035a677b8a87 (FIX-462): new file-key block — the file had no exemptions yet
    "skills/software-project-governance/infra/tests/test_handoff_export.py": [
        # pins register op-880c4dcae5294a9288b4035a677b8a87 (FIX-462): machine-written exemption for a live scan hit
        (110, "0.105.0", "D13 handoff-export fixture plan-tracker header version line (synthetic scenario payload); never compared to the active release version.", "<module>", "- **工作流版本**: 0.105.0"),
        # pins register op-de3442c3165d4ecfa001dbb9539e5326 (FIX-462): machine-written exemption for a live scan hit
        (116, "0.105.0", "D13 handoff-export fixture task-table row version column (synthetic plan-tracker scenario payload); never compared to the active release version.", "<module>", "| P1 | FEAT-100 | 活跃单元甲 | TRIAGE | 0.105.0 | 验收甲 | 🔄 进行中 |"),
        # pins register op-1803efc152b6458189f04ccb496dbb73 (FIX-462): machine-written exemption for a live scan hit
        (117, "0.105.0", "D13 handoff-export fixture task-table row version column (synthetic plan-tracker scenario payload); never compared to the active release version.", "<module>", "| P1 | FEAT-101 | 活跃单元乙 | TRIAGE | 0.105.0 | 验收乙 | triaged |"),
        # pins register op-3ed8a32907f146d9bb899b7f886e9579 (FIX-462): machine-written exemption for a live scan hit
        (118, "0.105.0", "D13 handoff-export fixture task-table row version column (synthetic plan-tracker scenario payload); never compared to the active release version.", "<module>", "| P1 | FIX-200 | 已完成单元 | TRIAGE | 0.105.0 | 验收丙 | ✅ committed |"),
        # pins register op-1e9721e3764947d5879e91467afb1034 (FIX-462): machine-written exemption for a live scan hit
        (172, "0.105.0", "D13 handoff-export fixture pending-question scenario payload ('publish 0.105.0?'); synthetic fixture text, never compared to the active release version.", "_make_project", "\"question\": \"是否发布 0.105.0？\","),
        # pins register op-6f27ede1e6d5421b8523239fc7738a94 (FIX-462): machine-written exemption for a live scan hit
        (318, "0.105.0", "D13 handoff-export assertion echoing the synthetic pending-question scenario text; fixture payload, never compared to the active release version.", "HandoffExportTests.test_export_structure_is_complete_and_uses_shared_definitions", "self.assertIn(\"0.105.0\", kinds[\"question\"][\"prompt\"])"),
        # pins register op-e969c769308743f896cd2dc4f356ee4a (FIX-462): machine-written exemption for a live scan hit
        (446, "0.105.0", "D13 handoff-export fixture appended task-table row version column (synthetic plan-tracker scenario payload); never compared to the active release version.", "HandoffExportTests.test_verify_passes_after_ledger_append_line_shift_and_archive_move", "\"| P2 | FEAT-103 | 追加任务 | TRIAGE | 0.105.0 | 验收 | \""),
    ],
    # pins register op-a248eaeefdc34a6a9d507880187dc188 (FIX-462): new file-key block — the file had no exemptions yet
    "skills/software-project-governance/infra/tests/test_windows_d13.py": [
        # pins register op-a248eaeefdc34a6a9d507880187dc188 (FIX-462): machine-written exemption for a live scan hit
        (44, "0.105.0", "D13 Windows fixture plan-tracker header version line (synthetic scenario payload); never compared to the active release version.", "_make_project", "- **工作流版本**: 0.105.0"),
        # pins register op-f0d757066b3647c09d234e6f7f92b3cb (FIX-462): machine-written exemption for a live scan hit
        (50, "0.105.0", "D13 Windows fixture task-table row version column (synthetic plan-tracker scenario payload); never compared to the active release version.", "_make_project", "| P1 | FEAT-100 | Windows 活跃单元 | TRIAGE | 0.105.0 | 验收 | 🔄 进行中 |"),
    ],
}


def _annotation_string_lines(tree):
    """Line spans that are annotation, not executable/data code.

    Returns ``(docstring_lines, multiline_string_inner_lines)``. Docstrings
    are bare string-expression statements heading Module/Class/Function
    bodies. Multiline-string INNER lines physically start with string content
    (e.g. fixture markdown like ``## 0.84.0 task 表``) and must not be misread
    as ``#`` comment lines.
    """
    docstring_lines = set()
    string_inner_lines = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                first = body[0]
                end = getattr(first, "end_lineno", first.lineno)
                docstring_lines.update(range(first.lineno, end + 1))
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            end = getattr(node, "end_lineno", node.lineno)
            if end > node.lineno:
                string_inner_lines.update(range(node.lineno + 1, end + 1))
    return docstring_lines, string_inner_lines


def pin_scopes(tree):
    """Index qualified definition ranges, including their decorators."""
    if tree is None:
        return None
    spans = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        decorated = bool(node.decorator_list)
        start = node.decorator_list[0].lineno if decorated else node.lineno
        spans.append((start, node.end_lineno, node.name, decorated))

    ranges, parents = [], []
    seen, repeated = set(), set()
    for start, end, name, decorated in sorted(spans):
        while parents and parents[-1][0] < start:
            parents.pop()
        qualified = f"{parents[-1][1]}.{name}" if parents else name
        ranges.append((start, end, qualified, decorated))
        parents.append((end, qualified))
        if qualified in seen:
            repeated.add(qualified)
        seen.add(qualified)
    return ranges, repeated


def pin_witness(lines, scopes, lineno):
    ranges, _repeated = scopes
    for start, end, owner, decorated in reversed(ranges):
        if lineno > end:
            continue
        # In a parenthesized decorator the AST starts at the expression.
        # Its opening @ and any leading continuation lines belong to this owner.
        if decorated:
            while start > lineno and not lines[start - 1].lstrip().startswith("@"):
                start -= 1
        if start <= lineno:
            return owner, lines[lineno - 1].strip()
    return "<module>", lines[lineno - 1].strip()


def resolve_pin(entry, lines, scopes):
    """Return the unique live line or a diagnostic; never guess by proximity."""
    hint, token, _reason, *witness = entry
    if not witness:
        if 0 < hint <= len(lines) and token in _SEMVER_TOKEN_RE.findall(lines[hint - 1]):
            return hint, None
        return None, "line no longer carries the token"
    if scopes is None:
        return None, "cannot resolve witness in unparseable Python"
    scope, text = witness
    # Even one matching line cannot identify which repeated definition (or
    # which repeated enclosing class/function) owned the registered witness.
    _ranges, repeated = scopes
    if any(scope == name or scope.startswith(name + ".") for name in repeated):
        return None, f"ambiguous witness: repeated definition in scope {scope}"
    if token not in _SEMVER_TOKEN_RE.findall(text):
        return None, "witness does not carry its registered token"
    matches = [i for i, line in enumerate(lines, 1)
               if line.strip() == text and pin_witness(lines, scopes, i)[0] == scope]
    if len(matches) == 1:
        return matches[0], None
    if matches:
        return None, f"ambiguous witness in {scope} at lines {matches}"
    return None, f"witness content or scope changed ({scope})"


def scan_static_version_pins(root, active_version=None, tests_dir=None, exemptions=None):
    """DEC-213③ (FIX-361): report static pins of the active version in tests.

    WARN-only by design. Returns ``[WARN]``-prefixed issue lines; empty when
    the tree carries no unexempted pin or has no tests directory (advisory
    face — installed packs ship without infra/tests).
    """
    if active_version is None:
        active_version = version_facts(root).get("SKILL.md (source of truth)", "")
    if not active_version:
        return []  # the source-version face already FAILs upstream
    base = Path(tests_dir) if tests_dir else root / STATIC_PIN_SCAN_DIR
    if not base.is_dir():
        return []
    registry = STATIC_PIN_EXEMPTIONS if exemptions is None else exemptions
    issues = []
    audited = {}
    for path in sorted(base.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        rel = path.relative_to(root).as_posix()
        try:
            source_text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            issues.append(f"[WARN] static-version-pin: cannot read {rel} — line scan skipped")
            continue
        try:
            tree = ast.parse(source_text)
        except SyntaxError as exc:
            tree = None
            issues.append(f"[WARN] static-version-pin: cannot parse {rel} ({exc.msg}) — line scan skipped")
        doc_lines, string_inner = _annotation_string_lines(tree) if tree is not None else (set(), set())
        lines = source_text.splitlines()
        entries = registry.get(rel, ())
        scopes = pin_scopes(tree) if any(len(entry) > 3 for entry in entries) else None
        resolved = [resolve_pin(entry, lines, scopes) for entry in entries]
        if entries:
            audited[rel] = resolved
        allowed_lines = {lineno for entry, (lineno, error) in zip(entries, resolved)
                         if not error and entry[1] == active_version}
        for lineno, line in enumerate(lines, start=1):
            if lineno in doc_lines:
                continue
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("#") and lineno not in string_inner:
                continue
            tokens = [m.group(1) for m in _SEMVER_TOKEN_RE.finditer(line)]
            if active_version not in tokens:
                continue
            if lineno in allowed_lines:
                continue  # audited exemption (reason lives in the ledger)
            issues.append(
                f"[WARN] static-version-pin: {rel}:{lineno} pins the active version "
                f"\"{active_version}\" literally — derive it instead "
                f"(resolve_entry.read_active_version() / @@ACTIVE_VERSION@@ token, the "
                f"FIX-352/353 shape) or register a reasoned (line, token, reason) "
                f"exemption in checks/version.py STATIC_PIN_EXEMPTIONS (DEC-213③)")
    for rel, entries in registry.items():
        resolved = audited.get(rel)
        if resolved is None:
            target = root / rel
            if not target.is_file():
                resolved = [(None, "target file missing")] * len(entries)
            else:
                # Explicit registries can also contain files outside tests_dir.
                try:
                    source = target.read_text(encoding="utf-8")
                except (OSError, UnicodeError):
                    continue
                try:
                    tree = ast.parse(source)
                except SyntaxError:
                    tree = None
                lines = source.splitlines()
                scopes = pin_scopes(tree)
                resolved = [resolve_pin(entry, lines, scopes) for entry in entries]
        for entry, (_actual, error) in zip(entries, resolved):
            if error:
                issues.append(
                    f"[WARN] static-version-pin: stale exemption {rel}:{entry[0]} "
                    f'(token "{entry[1]}") — {error}; re-audit STATIC_PIN_EXEMPTIONS (DEC-213③)')
    return issues
