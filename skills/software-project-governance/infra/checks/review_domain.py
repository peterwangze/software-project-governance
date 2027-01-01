"""Review-domain checks — extracted from verify_workflow.py in 0.70.0.

Scope (DEC-083 Phase 5c / ADR-016 / FEAT-009): the agent-team-review
protocol checks — Check 18 (agent-team review), Check 18b (governance-review
fallback policy), Check 21 (review spawn gap), Check 21b (review coverage),
Check 22 (review debt), Check 29 (M5 runtime triggers + static M5
compliance), and Check 30 (review closure state machine), plus their
review-only helpers and constants (including the review-domain
`PRODUCT_CODE_PATTERNS`, `DEGRADED_FUSE_THRESHOLD`, and
`FIX173_NAMING_NORMALIZATION_DATE`).

This is the largest of the three Phase 5 domains because 0.63.0 (FIX-173/174)
added Check 29 (M5) and Check 30 (closure) plus hardened Check 21. Per ADR-016
§3.3, the function-local `PRODUCT_CODE_PATTERNS` copies at the original L13216
/ L13304 / L13634 move inside their parent functions (no change — they are
local), and the module-level L13842 duplicate moves here as the review-domain
copy (the L11166 commit-scope copy stays in verify_workflow.py).

ReviewSources supplies only the paths and predicates used by review checks. Standalone
consumers resolve their host directly; the CLI binds its replaceable public readers.

See docs/architecture/ADR-016-verify-phase5-extraction-0.70.0.md for the
design and the line-number baseline used during extraction.
"""

import ast
import json
import os
import re
import sys
from pathlib import Path
from contextlib import contextmanager
from functools import lru_cache
from datetime import date, timedelta

from review_record import (
    LINE_MARKER_FIELDS, RECORD_ONLY_LINE_KIND, _BLOCKER_MARK_PATTERN,
)
# FIX-669 (REL-113 B4): PRODUCT_CODE_PATTERNS has exactly ONE definition —
# plan_impact.py — consumed by this module, checks/evidence_domain.py and
# workflow_context_bindings.py. The pre-fix module-level list literal here
# and the function-local copy in check_review_debt are retired; an imported
# object cannot drift from its source.
from plan_impact import PRODUCT_CODE_PATTERNS


def _review_fuse_module():
    """FIX-690: the review-segment counting module (segment counts + the
    per-line path window + the V6 view), imported on first use — Check 30
    only runs in full checks, so the module stays out of the cold-start
    import face (architect ruling R1 E).  ``sys.modules`` keeps the identity
    stable, so the tests' ``mock.patch.object(review_fuse, ...)`` lands on
    the same object this module reads; the bare fallback keeps direct-script
    contexts working."""
    try:
        from checks import review_fuse as module
    except ImportError:  # pragma: no cover - direct-script contexts
        import review_fuse as module
    return module

# Each check owns one parser for its current evidence text. Readers already
# holding it can finish after scope exit. Copied contexts see the detached slot.
_review_context = {}


@contextmanager
def _task_type_scope():
    # Standalone startup and checks which never read this index need no contextvars import.
    from contextvars import ContextVar

    state = _review_context.get("task_types")
    if state is None:
        state = _review_context.setdefault("task_types", ContextVar("review_task_types", default=None))
    slot = [lru_cache(maxsize=1)(_parse_task_type_index)]
    token = state.set(slot)
    try:
        yield
    finally:
        slot[0] = None
        state.reset(token)


def _read_task_type_index(evidence_path):
    """FIX-174 R1 (P0-3): map task_id -> joined type+description text scanned
    from the evidence-log, so _task_routing_exempt can heuristically infer a
    task's type when the plan-tracker has no type column.

    Only work-delivery rows (evd_id starting with EVD-) contribute. We
    deliberately skip REVIEW-* rows: a REVIEW-{id} row's type cell carries the
    *reviewer's* activity label (e.g. "代码审查"), not the task's own type, so
    including it would mis-classify every reviewed task as a review-type task.

    Returns dict task_id -> str (the concatenation of the row's type cell and
    description cell, lowercased). Best-effort: returns {} on read failure.
    """
    from governance_readers import read_health_snapshot

    return read_health_snapshot(_read_task_type_index_file, evidence_path).copy()


def _read_task_type_index_file(evidence_path):
    if not evidence_path.is_file():
        return {}
    try:
        content = evidence_path.read_text(encoding="utf-8")
    except (IOError, OSError):
        return {}
    if "materials/" in content:
        # D11a (FEAT-148): resolve external evidence bodies for the task-type
        # heuristic; missing bodies stay best-effort here (Check 30 reports
        # body-missing explicitly).
        try:
            import evidence_body
            expanded, _issues = evidence_body.expand_lines(
                content, evidence_path.parent)
            content = "\n".join(expanded)
        except ImportError:
            pass
    state = _review_context.get("task_types")
    slot = state.get() if state is not None else None
    parse = slot[0] if slot is not None else None
    if parse is None:
        return _parse_task_type_index(content)
    return parse(content)


def _aggregate_reviews(governance_dir):
    from copy import copy

    from governance_readers import read_health_snapshot
    from review_identity import AggregateReviews

    # Each caller adds diagnostics for the rows and files under its own check.
    current = copy(read_health_snapshot(AggregateReviews, governance_dir))
    current.issues = current.issues.copy()
    return current


def _parse_task_type_index(content):
    index = {}
    for line in content.split("\n"):
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        parts = [p.strip() for p in stripped.split("|")]
        if len(parts) < 6:
            continue
        evd_id = parts[1]
        # Skip review-evidence rows — their type cell is the reviewer activity,
        # not the task's own type (see docstring).
        if evd_id.upper().startswith("REVIEW-"):
            continue
        raw_ids = parts[2]
        type_cell = parts[3] if len(parts) > 3 else ""
        desc_cell = parts[4] if len(parts) > 4 else ""
        for tid in re.findall(r"[A-Z]+-\d+", raw_ids):
            blob = f"{type_cell} {desc_cell}".strip().lower()
            if blob:
                index.setdefault(tid, "")
                if blob not in index[tid]:
                    index[tid] = (index[tid] + " " + blob).strip()
    return index


def _in_plugin_scope(rel_path, scope_dirs):
    """Check if a relative path is inside a plugin scope directory.

    Plugin scope dirs (PLUGIN_SCOPE_DIRS) are matched as path components
    anywhere in the path, not just as a prefix.  This catches nested
    installations (e.g. project/e2e-test-project/skills/) and avoids
    false positives from legitimate checklists in plugin SKILL.md files.

    Semantics synced with cleanup.py _is_path_excluded() for directory
    patterns (FIX-054).
    """
    rel_path = rel_path.replace("\\", "/")
    segments = rel_path.split("/")
    for scope_dir in scope_dirs:
        # Root-prefix match
        if rel_path == scope_dir or rel_path.startswith(scope_dir + "/"):
            return True
        # Nested as a path component (e.g. project/e2e-test-project/skills/...)
        if scope_dir in segments:
            return True
    return False




class ReviewSources:
    """The paths, readers and predicates consulted by the review rules."""

    def product_root(self):
        return Path(__file__).resolve().parents[4]

    def governance_dir(self):
        from resolve_entry import current_host_root
        return Path(current_host_root()) / ".governance"

    def plan_path(self):
        return self.governance_dir() / "plan-tracker.md"

    def evidence_path(self):
        return self.governance_dir() / "evidence-log.md"

    def archive_reader(self, **paths):
        from governance_archive_data import GovernanceDataSource
        return GovernanceDataSource(self.governance_dir(), **paths)

    def expand_task_ids(self, raw):
        from governance_archive_data import expand_task_ids
        return expand_task_ids(raw)

    def completed_task_ids(self):
        from governance_archive_data import parse_completed_task_ids
        return parse_completed_task_ids(plan_path=self.plan_path())

    def is_plugin_path(self, path):
        from cleanup import PLUGIN_SCOPE_DIRS
        return _in_plugin_scope(path, PLUGIN_SCOPE_DIRS)

    def is_audit_or_review_type(self, kind):
        from checks.evidence_domain import _is_audit_or_review_type
        return _is_audit_or_review_type(kind)

    def task_priority(self, parts):
        from plan_task_selection import _task_priority_from_table_parts
        return _task_priority_from_table_parts(parts)

    def parse_date(self, value):
        from hot_governance_facts import _parse_iso_date
        return _parse_iso_date(value)

    def task_type_index(self):
        return _read_task_type_index(self.evidence_path())

    def is_completed(self, cell):
        from plan_status import _status_is_completed_cell
        return _status_is_completed_cell(cell)

    def reviewer_roles(self):
        """Formal role names for the shared normalizer, or none on read failure."""
        roles, _ = self.reviewer_registry()
        return roles

    def reviewer_registry(self):
        """Read the formal roles once, retaining the cause if unavailable."""
        from loop_engine import load_loop_registry
        try:
            registry, issues = load_loop_registry()
        except UnicodeDecodeError as exc:
            return (), f"loop-engineering registry is not valid UTF-8: {exc}"
        except OSError as exc:
            return (), f"cannot read loop-engineering registry: {exc}"
        if issues:
            return (), "\n".join(issues)
        if not isinstance(registry, dict):
            return (), "loop-engineering registry must be a JSON object"
        roles = registry.get("reviewer_gates")
        if not isinstance(roles, dict):
            return (), "loop-engineering registry must contain a reviewer_gates object"
        return tuple(roles), None


_sources = ReviewSources()


# FIX-709 G6 (DEC-639, DEC-640, P11) + G-10: the three entry files are
# normative sources, not record locations — every line in them is scanned,
# for all four record shapes. Only docs/ and .governance/ are record-class
# locations for the table shape.
_RECORD_SHAPE_ENTRY_FILES = ("AGENTS.md", "CLAUDE.md", ".governance/CLAUDE.md")


def _record_shape_flags(lines, rel_path):
    """FIX-709 G6 one-pass classifier: ``flags[i]`` is True when line ``i``
    (0-based) is RECORD text.

    Design: redo-gates.r2.md section 8 plus addendum 1 supplement 7
    (DEC-639, DEC-640, P11, G-10). Records quote past questions and option
    menus inside tables, blockquotes, fenced code blocks and HTML comments;
    those rows are evidence, not agent runtime instructions. The literal M5
    arms consume this mask so a record can stay in docs/ and
    ``M5_RECORD_DOC_DIRS`` stays unchanged (the FIX-703 workaround).

    Shapes (recognized only outside the three entry files below):
      - blockquote line (first non-space character ``>``, nesting included);
      - HTML comment: a line-start ``<!--`` whose ``-->`` closes on the same
        line with only whitespace after it, or a line-start ``<!--`` with a
        later line containing ``-->`` (opener through closer). The closing
        line is a record only when nothing but whitespace follows the first
        ``-->``: Markdown ends the comment there and trailing prose is
        rendered as visible text, so that whole line, comment part
        included, stays ordinary and is scanned — the same rule as for the
        opener (may over-report, never under-report). An unterminated
        line-start comment is ordinary text; a mid-line ``<!--``, and a
        same-line comment followed by prose, are literal text and never
        span lines or change the context (fail-closed, same direction as an
        unterminated fence);
      - a fenced code block (``` / ~~~) — opener, body and closer — only
        when its closer exists. An unterminated fence is ordinary text: a
        missing close must not exempt the rest of the document
        (fail-closed, same direction as the pre-fix scan);
      - table row (first non-space character ``|``) under docs/ or
        .governance/. Entry files are excluded above, so their tables are
        scanned too (G-10: they are normative sources).

    Contexts do not bleed: markers inside a fenced block are literal text
    (a stray ``<!--`` there must not exempt later prose) and fence markers
    inside an HTML comment are literal too.
    """
    flags = [False] * len(lines)
    normalized = str(rel_path).replace("\\", "/")
    if normalized in _RECORD_SHAPE_ENTRY_FILES:
        # G-10: no shape is exempt in an entry file.
        return flags
    record_location = (normalized.startswith("docs/")
                       or normalized.startswith(".governance/"))
    in_comment = False
    fence = None  # (char, run) while inside a CLOSED fence
    for position, line in enumerate(lines):
        stripped = line.strip()
        if fence is not None:
            flags[position] = True
            char, run = fence
            if len(stripped) >= max(3, run) and set(stripped) == {char}:
                fence = None
            continue
        if in_comment:
            if "-->" not in line:
                flags[position] = True
                continue
            # Closing line (FIX-709 G6N): Markdown ends the comment at the
            # first ``-->``, and whatever follows it on this line is
            # rendered as visible text. The line is a record only when
            # nothing but whitespace follows the close; trailing prose
            # keeps the whole line ordinary — comment part included — so
            # it is scanned, the same as for the opener (conservative: it
            # may over-report, never under-report).
            in_comment = False
            if not line.split("-->", 1)[1].strip():
                flags[position] = True
            continue
        if line.lstrip().startswith(">"):
            flags[position] = True
            continue
        if stripped.startswith("```") or stripped.startswith("~~~"):
            char = stripped[0]
            run = len(stripped) - len(stripped.lstrip(char))
            closer = None
            for later in range(position + 1, len(lines)):
                candidate = lines[later].strip()
                if len(candidate) >= max(3, run) and set(candidate) == {char}:
                    closer = later
                    break
            if closer is not None:
                fence = (char, run)
                flags[position] = True
                continue
            # Unterminated fence: ordinary text (fail-closed); keep scanning
            # this line for shape markers below.
        if line.lstrip().startswith("<!--"):
            rest = line[line.find("<!--") + 4:]
            if "-->" in rest:
                # A line-start comment that closes on the same line is a
                # record only when nothing but whitespace follows the close;
                # trailing prose keeps the whole line ordinary (conservative).
                if not rest.split("-->", 1)[1].strip():
                    flags[position] = True
                continue
            # Multi-line comments open only from the line start, and only
            # when a later ``-->`` exists (a missing close must not exempt
            # the rest of the document).
            if any("-->" in later for later in lines[position + 1:]):
                flags[position] = True
                in_comment = True
            continue
        # A mid-line ``<!--`` is literal text: it never spans lines and
        # never changes the context; the line stays ordinary prose.
        if record_location and line.lstrip().startswith("|"):
            flags[position] = True
    return flags


def _is_record_shape_line(lines, index, rel_path):
    """FIX-709 G6 single-line view of :func:`_record_shape_flags`.

    This exists for single-line callers and tests only; the production scan
    arms compute the mask once per file (the per-line form is quadratic)
    and read it directly.
    """
    if index < 0 or index >= len(lines):
        return False
    return _record_shape_flags(lines, rel_path)[index]


def check_m5_compliance():
    """Check M5 AskUserQuestion compliance -- static anti-pattern detection (enhanced).

    Detects:
    1. Actionable inline-question instructions in active project entry files:
       a line must both contain question-like text and teach the agent to ask
       the user inline.  Historical governance records, plugin source files,
       fixtures, and ordinary checklists are excluded.
    2. Option-list patterns without AskUserQuestion:
       - Matches (1) / (a) style options + "选择" context, but no "AskUserQuestion"
       - Detects source files that instruct agents to output choice menus as text
    3. Bootstrap coverage: governance-init.md template contains AskUserQuestion rule
    4. Interaction boundary: interaction-boundary.md exists and references AskUserQuestion
    5. Bootstrap template contains M5 pre-output guard (SELF-CHECK item 4)

    This CANNOT detect runtime M5 violations (actual inline questions in conversation).
    It catches the ROOT CAUSE: source files that teach or allow agents to use inline text.

    FIX-709 G6 (DEC-639, DEC-640, P11) + G-10: the two literal arms skip
    record shapes (the ``_is_record_shape_line`` rule, computed once per
    file via ``_record_shape_flags``) — a docs/ table row, blockquote,
    closed fenced block or closed line-start HTML comment that RECORDS a
    past question is evidence, not a teaching surface. The record detector
    is a line-role judgment, not a content exemption: the three entry files
    (AGENTS.md, CLAUDE.md, .governance/CLAUDE.md) exempt no shape and keep
    every line scanned, the same words in prose still BLOCK, and so does
    the content-based self-check arm below.
    """
    ROOT = _sources.product_root()
    _is_plugin_path = _sources.is_plugin_path
    issues = []
    skills_dir = ROOT / "skills" / "software-project-governance"

    # -- Check 1: Actionable inline question instructions in active entry files --
    import glob as _glob
    inline_patterns_cn = ["吗？", "？", "要不要", "是否", "确认吗", "需要我", "你想"]
    inline_patterns_en = ["Should I", "Do you want"]
    ask_action_re = re.compile(
        r"(询问用户|问用户|向用户提问|直接问|输出.*[？?]|回复.*[？?]|ask the user|"
        r"inline question|text question)",
        re.IGNORECASE,
    )
    benign_context_re = re.compile(
        r"(SELF-CHECK|自查|检查|检测|是否包含|是否到达|是否已经|是否知道|"
        r"是否有|是否已|是否可|是否受|是否支持|表头|"
        r"checklist|coverage|PASS|WARN|FAIL)"
    )

    scan_files = []
    # Active user/project entry files only. Historical governance records,
    # archive data, and e2e/plugin fixtures are not M5 teaching surfaces.
    for pattern in ["AGENTS.md", "CLAUDE.md", ".governance/CLAUDE.md", "docs/**/*.md"]:
        for f in _glob.glob(str(ROOT / pattern), recursive=True):
            scan_files.append(Path(f))

    seen_paths = set()
    scan_files_dedup = []
    for f in scan_files:
        if str(f) not in seen_paths:
            seen_paths.add(str(f))
            scan_files_dedup.append(f)
    scan_files = scan_files_dedup

    # FIX-054: Filter out plugin scope directories to avoid false positives
    # from legitimate checklists in plugin SKILL.md files (e.g., checklist items
    # with Chinese question marks like "是否评估了至少 2 个候选方案?").
    # PLUGIN_SCOPE_DIRS is synced with cleanup.py.
    scan_files = [
        f for f in scan_files
        if not _is_plugin_path(str(f.relative_to(ROOT)))
        and "/archive/" not in str(f.relative_to(ROOT)).replace("\\", "/")
        and not str(f.relative_to(ROOT)).replace("\\", "/").startswith("project/e2e-test-project/")
    ]

    for md_file in scan_files:
        if not md_file.is_file():
            continue
        try:
            content = md_file.read_text(encoding="utf-8")
        except Exception:
            continue
        rel_path = str(md_file.relative_to(ROOT)).replace("\\", "/")
        lines = content.splitlines()
        record_shape = _record_shape_flags(lines, rel_path)

        for i, line in enumerate(lines, 1):
            line_stripped = line.strip()
            if not line_stripped:
                continue
            if "AskUserQuestion" in line:
                continue
            # FIX-709 G6: recorded question text (table rows under docs/,
            # blockquotes, fenced code, HTML comments) is evidence, not an
            # inline-question instruction. Both CN and EN arms share it.
            if record_shape[i - 1]:
                continue

            for kw in inline_patterns_cn:
                if kw in line_stripped:
                    if not ask_action_re.search(line_stripped):
                        continue
                    if benign_context_re.search(line_stripped):
                        continue
                    issues.append({
                        "type": "m5_inline_question_cn",
                        "file": rel_path,
                        "line": i,
                        "text": line_stripped[:120],
                        "severity": "BLOCKING",
                        "pattern": kw,
                        "fix": "MUST use AskUserQuestion tool instead of inline text questions (M5.1)"
                    })
                    break

            for kw in inline_patterns_en:
                if kw.lower() in line_stripped.lower():
                    if not ask_action_re.search(line_stripped):
                        continue
                    if benign_context_re.search(line_stripped):
                        continue
                    issues.append({
                        "type": "m5_inline_question_en",
                        "file": rel_path,
                        "line": i,
                        "text": line_stripped[:120],
                        "severity": "WARNING",
                        "pattern": kw,
                        "fix": "MUST use AskUserQuestion tool instead of inline text questions (M5.1)"
                    })
                    break

    # -- Check 1b: Option-list patterns without AskUserQuestion --
    option_list_re = re.compile(r'([(][1-9][0-9]*[)]|[(][a-z][)])')
    for md_file in scan_files:
        if not md_file.is_file():
            continue
        try:
            content = md_file.read_text(encoding="utf-8")
        except Exception:
            continue
        rel_path = str(md_file.relative_to(ROOT)).replace("\\", "/")

        has_option_list = bool(option_list_re.search(content))
        has_choice_context = any(kw in content for kw in ("选择", "choose", "select", "选项"))
        has_askuserquestion = "AskUserQuestion" in content

        if has_option_list and has_choice_context and not has_askuserquestion:
            lines = content.splitlines()
            record_shape = _record_shape_flags(lines, rel_path)
            for i, line in enumerate(lines, 1):
                # FIX-709 G6: the same record-shape rule as the inline
                # arms — a recorded option menu is not a runtime menu.
                if record_shape[i - 1]:
                    continue
                if option_list_re.search(line) and any(
                    kw in line for kw in ("选择", "choose", "select", "选项")
                ):
                    issues.append({
                        "type": "m5_option_list_no_auq",
                        "file": rel_path,
                        "line": i,
                        "text": line.strip()[:120],
                        "severity": "BLOCKING",
                        "fix": "Option list detected with choice context but no AskUserQuestion - agent may output inline choice menus (M5 violation)"
                    })
                    break

    # Check 2: Bootstrap template (governance-init.md) contains AskUserQuestion rule
    bootstrap_template = ROOT / "commands" / "governance-init.md"
    if bootstrap_template.is_file():
        content = bootstrap_template.read_text(encoding="utf-8")
        if "AskUserQuestion" not in content:
            issues.append({
                "type": "m5_bootstrap_missing",
                "file": "commands/governance-init.md",
                "line": 0,
                "text": "Bootstrap template does not contain AskUserQuestion rule",
                "severity": "WARNING",
                "fix": "Add M5 AskUserQuestion rule to governance-init.md bootstrap template"
            })
    else:
        issues.append({
            "type": "m5_bootstrap_missing",
            "file": "commands/governance-init.md",
            "line": 0,
            "text": "governance-init.md not found",
            "severity": "ERROR",
            "fix": "Create governance-init.md with bootstrap template"
        })

    # Check 3: interaction-boundary.md exists and references AskUserQuestion
    ib_file = skills_dir / "references" / "interaction-boundary.md"
    if ib_file.is_file():
        content = ib_file.read_text(encoding="utf-8")
        if "AskUserQuestion" not in content:
            issues.append({
                "type": "m5_ib_missing",
                "file": str(ib_file.relative_to(ROOT)),
                "line": 0,
                "text": "interaction-boundary.md does not reference AskUserQuestion",
                "severity": "ERROR",
                "fix": "Add AskUserQuestion binding to interaction types in interaction-boundary.md"
            })
    else:
        issues.append({
            "type": "m5_ib_missing",
            "file": "skills/software-project-governance/references/interaction-boundary.md",
            "line": 0,
            "text": "interaction-boundary.md not found",
            "severity": "ERROR",
            "fix": "Create interaction-boundary.md with AskUserQuestion binding rules"
        })

    # Check 4: bootstrap template + SKILL.md resolve the shared pre-output
    # guard. FIX-709 G6: this arm is NOT a literal-text judgment — it reads
    # the canonical sources (commands/governance-init.md templates and the
    # SKILL.md B0 heading) for the presence of the rule, and CanonicalSourceError
    # is fail-closed. It is therefore not part of the "literal matching
    # false-positive" list the record-shape rule addresses, and no record
    # exemption applies here: a missing/unreadable content rule still BLOCKs.
    skill_path = skills_dir / "SKILL.md"
    if bootstrap_template.is_file() and skill_path.is_file():
        from sync_entry_projection import CanonicalSourceError, extract_canonical_templates
        try:
            templates = extract_canonical_templates(bootstrap_template.read_text(encoding="utf-8"))
        except CanonicalSourceError:
            templates = {}
        skill = skill_path.read_text(encoding="utf-8")
        heading = re.search(r"^### B0 SELF-CHECK[^\n]*\n(.*?)(?=^### |\Z)", skill, re.M | re.S)
        reaches_rule = bool(templates) and all("SKILL.md" in entry and "AskUserQuestion" in entry for entry in templates.values())
        if not (reaches_rule and heading and all(token in heading[1] for token in ("问句", "M5.1", "AskUserQuestion"))):
            issues.append({
                "type": "m5_selfcheck_missing",
                "file": "commands/governance-init.md",
                "line": 0,
                "text": "The entry templates must resolve the shared M5 pre-output guard.",
                "severity": "BLOCKING",
                "fix": "Restore the entry reference or the B0 AskUserQuestion rule."
            })
    else:
        issues.append({
            "type": "m5_selfcheck_missing",
            "file": "commands/governance-init.md",
            "line": 0,
            "text": "Bootstrap template not found",
            "severity": "BLOCKING",
            "fix": "Create governance-init.md with SELF-CHECK in bootstrap template"
        })

    return {"issues": issues, "total_checks": 5}


# ── SYSGAP-035: Agent Team Review Check (Check 19) ────────────────

DEGRADED_REVIEW_MARKERS = (
    "不构成独立审查",
    "不得计入审查通过",
    "不得解锁",
)
REVIEWER_ROLE_MARKERS = (
    "Reviewer",
    "审查 Agent",
    "审查Agent",
    "审查人",
    "复审",
)
SELF_REVIEW_AUTHOR_MARKERS = (
    "Coordinator",
    "Developer",
    "Governance Developer",
)


def _review_text_is_degraded(text):
    """Return True when a review-like row is only degraded/runtime evidence."""
    if "DEGRADED_EVIDENCE" in text:
        return True
    return all(marker in text for marker in DEGRADED_REVIEW_MARKERS)


def _review_text_has_reviewer_marker(text):
    return any(marker in text for marker in REVIEWER_ROLE_MARKERS)


def _author_is_registered_reviewer(author, reviewer_roles=None):
    """REL-108 S22: read the author cell with the write-side formal-role rule.

    ``reviewer_roles`` is loaded once per scan by the caller; a direct call
    without it loads the table itself (fail-closed to no roles).
    """
    from loop_engine import resolve_reviewer_role
    if reviewer_roles is None:
        reviewer_roles = _sources.reviewer_roles()
    return resolve_reviewer_role(author, reviewer_roles) is not None


def _review_entry_skip_reason(author, description, file_location, notes="", reviewer_roles=None):
    """Classify review-like evidence that must not count as independent review.

    REL-108 S22: when no marker matches, the author cell is resolved with the
    write side's formal-role rule — role short names (``code-reviewer`` ...)
    still count as independent review. Degraded and self-review judgments stay
    first and keep their meaning; unknown short names stay ignored.
    """
    combined = " ".join([author, description, file_location, notes])
    if _review_text_is_degraded(combined):
        return "degraded evidence does not count as independent review"

    if (
        any(marker in author for marker in SELF_REVIEW_AUTHOR_MARKERS)
        and "Reviewer" not in author
        and "审查" not in author
    ):
        return "self-review evidence does not count as independent review"

    if (
        not _review_text_has_reviewer_marker(combined)
        and not _author_is_registered_reviewer(author, reviewer_roles)
    ):
        return "review evidence lacks independent reviewer marker"

    return ""


def _cold_review_evidence_lines():
    """FEAT-076: EVD + REVIEW rows from the COLD layer (archive/evidence/*).

    Live mode only — fixtures inject their own evidence_path and stay
    hermetic. Returns [] when the archive is absent (pre-layering world).
    The GovernanceDataSource is constructed with the CURRENT module-path
    globals (never its definition-time defaults) so test-time patching of
    EVIDENCE_PATH/SAMPLE_PATH propagates — fixture isolation preserved.
    """
    from governance_readers import read_health_snapshot

    return list(read_health_snapshot(_read_cold_review_evidence_lines, _sources.archive_reader,
                                     _sources.plan_path(), _sources.evidence_path()))


def _read_cold_review_evidence_lines(archive_reader, plan_path, evidence_path):
    try:
        ds = archive_reader(sample_path=plan_path, evidence_path=evidence_path)
        lines = [r["line"] for r in ds.get_all_family_rows("REVIEW")
                 if r["source"] == "cold"]
        lines.extend(r["line"] for r in ds.get_all_family_rows("EVD")
                     if r["source"] == "cold")
        return lines
    except Exception:  # noqa: BLE001 — a broken layer read must never
        # take the coverage check down; the hot face still reports.
        return []


def _parse_review_coverage_details(evidence_path=None, review_dir=None,
                                   cold_rows=None, current=None, *, reviewer_roles=None):
    """Parse independent review coverage and ignored review-like entries.

    FEAT-076: in LIVE mode (evidence_path not injected) the cold-layer
    EVD/REVIEW rows are scanned with the SAME row semantics as the hot
    face, so coverage for completed tasks survives row migration (DEC-282
    C-1(b) query-equivalence condition). Fixture callers inject
    evidence_path and stay isolated from the live archive.
    """
    EVIDENCE_PATH = _sources.evidence_path()
    expand_task_ids = _sources.expand_task_ids
    covered = {}
    ignored = []
    live_mode = evidence_path is None
    evidence_path = Path(evidence_path) if evidence_path is not None else EVIDENCE_PATH
    review_dir = Path(review_dir) if review_dir is not None else evidence_path.parent

    if current is None:
        current = _aggregate_reviews(review_dir)
    if not evidence_path.is_file():
        return covered, current.issues

    evidence_content = evidence_path.read_text(encoding="utf-8")
    if cold_rows is None and live_mode:
        cold_rows = _cold_review_evidence_lines()
    # REL-108 S22: the formal-role table is loaded once per scan, not per row.
    if reviewer_roles is None:
        reviewer_roles = _sources.reviewer_roles()

    def credit(task, source):
        sources = covered.setdefault(task, [])
        if source not in sources:
            sources.append(source)

    def add_coverage(source, raw_text):
        for match in re.finditer(r"([A-Z]+-\d+(?:~\d+)?)", raw_text):
            raw = match.group(1)
            for inner_id in expand_task_ids(raw):
                if not inner_id.startswith("REVIEW-"):
                    credit(inner_id, source)

    def _scan_row_lines(row_lines):
        # 1. Scan evidence-log for REVIEW evidence entries.
        for line in row_lines:
            line = line.strip()
            if not (line.startswith("| EVD-") or line.startswith("| REVIEW-")):
                continue
            parts = [p.strip() for p in line.split("|")]
            if len(parts) < 8:
                continue
            if not current.legacy_row(line):
                continue
            evd_id = parts[1]
            raw_ids = parts[2]
            # FIX-666: LIVE column order is the writer's
            # governance_store._evidence_cells layout —
            # parts[3]=evd_type (阶段), parts[4]=description (证据类型),
            # parts[6]=file location (证据位置). The pre-fix parts[4]/[5]
            # read was a +1 offset that treated the description as the type.
            evd_type = parts[3] if len(parts) > 3 else ""
            description = parts[4] if len(parts) > 4 else ""
            fact_basis = parts[5] if len(parts) > 5 else ""
            if "materials/" in description or "materials/" in fact_basis:
                try:
                    import evidence_body
                    resolved = evidence_body.resolve_row_fields(
                        description, fact_basis, evidence_path.parent)
                    description = resolved["description"]
                    fact_basis = resolved["fact_basis"]
                    if resolved["issues"]:
                        ignored.append({
                            "source": evd_id,
                            "reason": "；".join(
                                issue.get("text") or "外置正文缺失"
                                for issue in resolved["issues"]),
                            "task_ids": raw_ids,
                        })
                        continue
                except ImportError:
                    pass
            file_location = parts[6] if len(parts) > 6 else ""
            author = parts[7] if len(parts) > 7 else ""
            notes = " ".join(parts[8:])

            # REVIEW evidence: task ID starts with REVIEW- or type is Code Review/审查.
            is_review_entry = (
                evd_id.startswith("REVIEW-")
                or raw_ids.startswith("REVIEW-")
                or evd_type == "Code Review"
                or evd_type == "审查"
                or "审查" in evd_type
            )
            if not is_review_entry:
                continue

            skip_reason = _review_entry_skip_reason(
                author, description, file_location, notes, reviewer_roles)
            if skip_reason:
                ignored.append({"source": evd_id, "reason": skip_reason, "task_ids": raw_ids})
                continue

            for inner_id in expand_task_ids(raw_ids) if raw_ids and re.search(r"[A-Z]+-\d+", raw_ids) else []:
                if not inner_id.startswith("REVIEW-"):
                    credit(inner_id, evd_id)

            if raw_ids.startswith("REVIEW-"):
                # Extract covered task IDs from REVIEW- prefix.
                add_coverage(evd_id, raw_ids[len("REVIEW-"):])

            # Check description and file_location for task references.
            add_coverage(evd_id, description + " " + file_location)

    _scan_row_lines(evidence_content.split("\n"))
    if cold_rows:
        _scan_row_lines(list(cold_rows))

    for record in current.current:
        identity = record.candidate.identity
        ref = record.candidate.payload["review_id"]
        reason = _review_entry_skip_reason(identity.reviewer, record.row.text, identity.filename,
                                           reviewer_roles=reviewer_roles)
        if reason:
            ignored.append({"source": ref, "reason": reason, "task_ids": identity.task})
        else:
            credit(identity.task, ref)

    # 2. Scan review-*.md files for task references.
    if review_dir.is_dir():
        for review_file in review_dir.glob("review-*.md"):
            if not current.legacy_file(review_file.name):
                continue
            try:
                content = review_file.read_text(encoding="utf-8")
                if not current.legacy_file(review_file.name, content):
                    continue
                skip_reason = _review_entry_skip_reason(
                    "", content, review_file.name, reviewer_roles=reviewer_roles)
                if skip_reason:
                    ignored.append({
                        "source": review_file.name,
                        "reason": skip_reason,
                        "task_ids": "",
                    })
                    continue
                add_coverage(review_file.name, content)
            except (IOError, OSError):
                pass

    return covered, ignored + current.issues


def _parse_review_covered_tasks(evidence_path=None, review_dir=None):
    """Parse evidence-log and review-*.md files to find all tasks covered by reviews.

    Returns dict: task_id -> list of review sources (evidence IDs or file names).
    """
    covered, _ = _parse_review_coverage_details(evidence_path=evidence_path, review_dir=review_dir)
    return covered


# Set to the approved UTC publication window when the release candidate is assembled.
S26_RELEASE_UTC_DATE = date(2026, 12, 2)


def _includes_s26(plan):
    from governance_readers import project_config

    version = project_config(plan).get("工作流版本", "")
    match = re.match(r"^\s*(\d+)\.(\d+)\.(\d+)(?![.\w-])", version, re.ASCII)
    return tuple(map(int, match.groups())) >= (0, 102, 1) if match else None


def _local_repository_root(plan_path):
    # A missing HEAD can make Git skip a damaged inner repository entirely.
    for directory in plan_path.resolve().parents:
        try:
            (directory / ".git").lstat()
        except FileNotFoundError:
            continue
        return directory
    return None


def _git_deadline_context():
    state = _review_context.get("git_deadline")
    if state is None:
        from contextvars import ContextVar

        state = _review_context.setdefault("git_deadline", ContextVar("review_git_deadline", default=None))
    return state


def __getattr__(name):
    # Explicit users of the scope receive the same ContextVar as the history reader.
    if name == "_review_git_deadline":
        return _git_deadline_context()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class ReviewScopeDeadline(Exception):
    """The caller's budget expired before the adoption evidence could be read."""


def _windows_scope_git(env, deadline):
    """Resolve the actual builtin process for a bounded Git for Windows read."""
    import subprocess
    import time
    from shutil import which

    name = which("git.exe")
    if name is None:
        raise FileNotFoundError("git.exe")
    selected = Path(name).resolve(strict=True)
    root = selected.parent.parent
    if selected.parent.name.lower() == "bin" and (root / "libexec" / "git-core").is_dir():
        return selected
    error = f"无法核实 {selected} 所属安装的 Git 限时读取程序"
    if selected.parent.name.lower() not in {"cmd", "bin"} or not (root / "cmd" / "git.exe").is_file():
        raise ValueError(error)

    # The selected launcher's compiled exec-path identifies its active package
    # prefix, including installations with an old prefix left alongside it.
    # This query reads no repository or history. Never use GIT_EXEC_PATH as
    # authorization to execute a different binary.
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ReviewScopeDeadline()
    try:
        result = subprocess.run([selected, "--exec-path"], env=env, cwd=root, capture_output=True,
                                check=True, timeout=min(15, remaining))
    except subprocess.TimeoutExpired as exc:
        if remaining <= 15:
            raise ReviewScopeDeadline() from exc
        raise
    core = Path(result.stdout.decode("utf-8").rstrip("\r\n"))
    if (not core.is_absolute() or core.name.lower() != "git-core" or core.parent.name.lower() != "libexec"
            or core.parent.parent.parent != root or not core.is_dir() or core.resolve() != core):
        raise ValueError(error)
    executable = core.parent.parent / "bin" / "git.exe"
    if not executable.is_file() or executable.resolve() != executable:
        raise ValueError(error)
    return executable


def _require_local_review_objects(run):
    """Check local reads and return Git's failed repository discovery, if any."""
    capability = run(["--no-lazy-fetch", "--version"])
    if capability.returncode == 0:
        return
    if capability.returncode != 129:  # Git's unrecognized-option usage exit
        capability.check_returncode()

    # Shared config can register a promisor even outside any repository.
    # Discover the Git directory without reading objects. Hand its failure to
    # the caller, which distinguishes no repository from a damaged worktree.
    discovery = run(["rev-parse", "--git-dir"])
    if discovery.returncode:
        return discovery

    # Older Git may silently ignore GIT_NO_LAZY_FETCH. Its own effective
    # configuration identifies ordinary full repositories that still work.
    # A partial-clone filter independently registers a promisor remote.
    declarations = run(["config", "--null", "--name-only", "--get-regexp",
                        r"^(extensions\.partialclone|remote\..+\.(partialclonefilter|promisor))$"])
    if declarations.returncode == 1:
        return
    declarations.check_returncode()
    names = declarations.stdout.split(b"\0")
    enabled = any(name.endswith(b".partialclonefilter") for name in names)
    if not enabled and b"extensions.partialclone" in names:
        # Git's repository format comes from the common local config itself.
        # A global setting or an included sample is not a repository extension.
        extension = run(["config", "--local", "--no-includes", "--get", "extensions.partialclone"])
        if extension.returncode not in (0, 1):
            extension.check_returncode()
        enabled = extension.returncode == 0
    if not enabled and any(name.endswith(b".promisor") for name in names):
        flags = run(["config", "--null", "--bool", "--get-regexp", r"^remote\..+\.promisor$"])
        if flags.returncode not in (0, 1):
            flags.check_returncode()
        enabled = any(entry.endswith(b"\ntrue") for entry in flags.stdout.split(b"\0"))
    if not enabled:
        return
    raise ValueError("此仓库已配置按需获取对象，本机 Git 未提供可核实的禁用开关；已跳过限时历史读取")


def _scope_git(directory, args, *, data=None, repository_root=None):
    import subprocess

    # A hook can carry another repository's Git paths. Let Git resolve the
    # explicit plan directory, and read committed, non-replaced objects.
    env = {key: value for key, value in os.environ.items()
           if key not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                          "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"}}
    if repository_root is not None and repository_root != repository_root.parent:
        ceilings = env.get("GIT_CEILING_DIRECTORIES", "")
        env["GIT_CEILING_DIRECTORIES"] = os.pathsep.join(filter(None, (ceilings, str(repository_root.parent))))
    env["LC_ALL"] = "C"
    state = _review_context.get("git_deadline")
    deadline = state.get() if state is not None else None
    executable = None
    if deadline is not None:
        import time
        if time.monotonic() >= deadline:
            raise ReviewScopeDeadline()
        if os.name == "nt":
            env.pop("GIT_EXEC_PATH", None)
            executable = _windows_scope_git(env, deadline)
        env["GIT_NO_LAZY_FETCH"] = "1"
        # GIT_CONFIG selects a different file only for git-config. Inspect the
        # same repository configuration that log and cat-file will actually use.
        env.pop("GIT_CONFIG", None)

    def run(command, payload=None):
        timeout = 15
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ReviewScopeDeadline()
            timeout = min(timeout, remaining)
        try:
            result = subprocess.run(["git", *command], cwd=directory, executable=executable, env=env,
                                    input=payload, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            if deadline is not None and remaining <= 15:
                raise ReviewScopeDeadline() from exc
            raise
        if deadline is not None and time.monotonic() >= deadline:
            raise ReviewScopeDeadline()
        return result

    if deadline is not None:
        discovery_error = _require_local_review_objects(run)
        if discovery_error is not None:
            return discovery_error
    return run(["--no-replace-objects", "--literal-pathspecs", *args], data)


@lru_cache(maxsize=16)
def _committed_review_adoption(plan_path, head, repository_root):
    """Reuse only a completed read of this exact plan and immutable Git head."""
    from io import BytesIO

    def git(*args, data=None):
        receipt = _scope_git(plan_path.parent, args, data=data, repository_root=repository_root)
        receipt.check_returncode()
        return receipt.stdout

    history = git("log", "--first-parent", "--no-ext-diff", "--no-textconv", "--max-count=33",
                  "--format=%H %cI", "-G工作流版本", head, "--", plan_path.name).decode().splitlines()
    if not 2 <= len(history) <= 32:
        return None
    changes = [line.split() for line in reversed(history)]
    requests = "".join(f"{commit}:./{plan_path.name}\n" for commit, _ in changes)
    blobs = BytesIO(git("cat-file", "--batch", data=requests.encode()))
    previous = None
    adopted = None
    for _, stamp in changes:
        header = blobs.readline().split()
        if len(header) != 3 or header[1] != b"blob":
            return None
        value = _includes_s26(blobs.read(int(header[2])).decode("utf-8"))
        blobs.read(1)  # cat-file terminates each binary object with LF.
        if value is True and previous is None:
            return None  # Import or gap, no proved pre-upgrade version.
        if value is True and previous is False and adopted is None:
            adopted = date.fromisoformat(stamp[:10])  # Committer's recorded local calendar.
        previous = value
    return adopted if previous else None


def _current_git_ref_is_missing(directory, repository_root):
    # An unresolved HEAD can mean an unborn branch or a broken current ref.
    target = _scope_git(directory, ["symbolic-ref", "--quiet", "HEAD"], repository_root=repository_root)
    target.check_returncode()
    name = target.stdout.rstrip(b"\r\n")
    if not name:
        raise ValueError("Git 未返回 HEAD 对应的引用名")
    # Verify the exact target through Git's ref backend (loose or packed).
    # If it became readable since the failed HEAD probe, absence is unproved.
    ref = _scope_git(directory, ["show-ref", "--verify", "--quiet", "--", os.fsdecode(name)],
                     repository_root=repository_root)
    if ref.returncode == 1:
        return True
    ref.check_returncode()
    return False


def _project_review_effective_date(plan_path, plan_text=None, *, deadline=None):
    """Return (date, read error); an incomplete Git query cannot establish absence."""
    from governance_readers import read_health_snapshot
    if plan_text is None:
        plan_text = plan_path.read_text(encoding="utf-8")
    if deadline is not None:
        return _read_project_review_effective_date(plan_path, plan_text, deadline)
    return read_health_snapshot(_read_project_review_effective_date, plan_path, plan_text, None)


def _read_project_review_effective_date(plan_path, plan_text, deadline):
    import subprocess

    fallback = (S26_RELEASE_UTC_DATE, None)
    if _includes_s26(plan_text) is not True:
        return fallback
    repository_root = None
    state = _git_deadline_context()
    token = state.set(deadline)
    try:
        repository_root = _local_repository_root(plan_path)
        probe = _scope_git(plan_path.parent, ["rev-parse", "--is-shallow-repository", "--verify", "--quiet", "HEAD"],
                           repository_root=repository_root)
        if probe.returncode:
            if (probe.returncode == 1 and probe.stdout.strip() in (b"true", b"false")
                    and _current_git_ref_is_missing(plan_path.parent, repository_root)):
                return fallback
            if probe.returncode == 128 and repository_root is None:
                return fallback
            probe.check_returncode()
        shallow, head = probe.stdout.decode().splitlines()
        if shallow == "true":
            return fallback
        adopted = _committed_review_adoption(plan_path.resolve(), head, repository_root)
        return (adopted, None) if adopted is not None else fallback
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        if isinstance(exc, FileNotFoundError) and repository_root is None:
            return fallback
        error = str(exc)
        if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
            error = f"{error}：{exc.stderr.decode('utf-8', errors='replace').strip()}"
        return None, f"无法核实本项目工作流版本采用历史：{error}"
    finally:
        state.reset(token)



def _scope_evidence_rows(lines, split):
    """Carry the declared table layout separately from the cell contents.

    The old template had a stage before the type. Current machine append rows
    identify their schema in their basis cell even when appended under that
    older header. An archive's generic presentation header declares neither.
    """
    from checks.evidence_domain import parse_evidence_writer_marker

    type_column = None
    for line in lines:
        stripped = line.strip()
        if not stripped.startswith("|"):
            type_column = None
            continue
        if not stripped.startswith("| EVD-"):
            if "证据类型" in stripped:
                header = [part.strip() for part in split(stripped)]
                if header[3:5] == ["阶段", "证据类型"]:
                    type_column = 4
                elif header[3:5] == ["证据类型", "证据说明"]:
                    type_column = 3
            continue
        parts = [part.strip() for part in split(stripped)]
        if len(parts) <= 6:
            continue
        if parse_evidence_writer_marker(parts[5]) is not None:
            yield parts, 3
        else:
            yield parts, type_column


def _cold_scope_evidence():
    """Read each original volume once, keeping its header available for product rows."""
    from archive_indexing import evidence_archive_files

    source = _sources.archive_reader(sample_path=_sources.plan_path(), evidence_path=_sources.evidence_path())
    documents = []
    unreadable = []
    try:
        for path in evidence_archive_files(source.archive_evidence_dir):
            try:
                documents.append(path.read_text(encoding="utf-8").split("\n"))
            except (OSError, UnicodeError):
                unreadable.append(str(path))
    except OSError:
        unreadable.append(str(source.archive_evidence_dir))
    return documents, unreadable



def _evidence_date_in_scope(day, effective_date):
    """An unknown evidence date cannot establish membership in a dated window."""
    return day is not None and effective_date is not None and day >= effective_date


def _product_evidence_window(rows, completed, cutoff, is_audit_or_review):
    """Count physical product rows and partition distinct completed tasks by evidence date."""
    from checks.triage_domain import _date_from_evidence_cell

    product_tasks = set()
    eligible = set()
    hits = undated = unattributed = unknown_layout = 0
    for parts, type_column in rows:
        if not any(p in parts[6] for p in PRODUCT_CODE_PATTERNS):
            continue
        if type_column is None:
            # With no declared or recorded layout the two historical positions
            # can describe the same bytes differently. Do not certify a product
            # row when enrollment depends on choosing one of those readings.
            if is_audit_or_review(parts[3]) != is_audit_or_review(parts[4]):
                unknown_layout += 1
                continue
            type_column = 3
        if is_audit_or_review(parts[type_column]):
            continue
        hits += 1
        task = parts[2]
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*-[0-9]+", task):
            unattributed += 1
            continue
        if task not in completed:
            continue
        product_tasks.add(task)
        day = _date_from_evidence_cell(parts[8]) if len(parts) > 8 else None
        if day is None:
            undated += 1
        # When there is no adopted/signed window yet, keep pre-release review
        # coverage intact. A real window can only be entered with a valid date.
        if cutoff is None or _evidence_date_in_scope(day, cutoff):
            eligible.add(task)
    outside = product_tasks - eligible
    return eligible, outside, {
        "effective_date": cutoff.isoformat() if cutoff else None,
        "product_code_completed_tasks_in_scope": len(eligible),
        "product_code_completed_tasks_out_of_scope": len(outside),
        "undated_product_rows": undated,
        "unattributed_product_rows": unattributed,
        "unknown_evidence_layout_rows": unknown_layout,
        "product_code_evidence_hits": hits,
    }


def check_agent_team_review():
    """Check 19: review completed product work inside this project's evidence-date window."""
    from itertools import chain
    from governance_readers import split_governance_table_row

    reviewer_roles, registry_issue = _sources.reviewer_registry()
    path = _sources.evidence_path()
    completed = _sources.completed_task_ids()
    hot_text = path.read_text(encoding="utf-8") if path.is_file() else ""
    cold_docs, unreadable = _cold_scope_evidence() if path.is_file() else ([], [str(path)])
    documents = [hot_text.split("\n"), *cold_docs]
    rows = chain.from_iterable(_scope_evidence_rows(lines, split_governance_table_row) for lines in documents)
    cutoff, date_error = _project_review_effective_date(_sources.plan_path())
    eligible, outside, stats = _product_evidence_window(
        rows, completed, cutoff, _sources.is_audit_or_review_type)
    # Preserve the review parser's established REVIEW then EVD ordering.
    cold_reviews = [line for prefix in ("| REVIEW-", "| EVD-") for lines in cold_docs for line in lines
                    if line.strip().startswith(prefix)]
    covered, ignored = ({}, [])
    if completed and path.is_file():
        covered, ignored = _parse_review_coverage_details(
            cold_rows=cold_reviews, reviewer_roles=reviewer_roles)
    missing = sorted(eligible.difference(covered))
    result = {
        **stats, "scope_date_error": date_error, "unreadable_evidence_sources": unreadable,
        "total_tasks": len(eligible), "reviewed": len(eligible) - len(missing),
        "unreviewed": len(missing), "review_gap_tasks": missing, "ignored_review_entries": ignored,
        "out_of_scope_unreviewed": len(outside.difference(covered)), "pass": None if date_error else not missing,
    }
    if registry_issue:
        result["reviewer_registry_issue"] = registry_issue
    return result


# ── SYSGAP-042: Review Debt Check (Check 21) ─────────────────────

# FIX-174 (DEC-094): Check 21 strengthening — review_spawn_gap + degraded fuse.
# Three-source cross check (M7.4 step 4.5b DIFF-GATED spawn guard):
#   Source A: git diff product-code paths (PRODUCT_CODE_PATTERNS below)
#   Source B: SKILL.md § Agent dispatch routing table "后置审查 Agent(s)" column
#   Source C: evidence-log REVIEW-{task_id} APPROVED coverage
# FAIL: A∧B∧¬C  (product code diff + routing requires post-review + no APPROVED review)
# FAIL: same task_id degraded count ≥ 3 (DEC-094 §3.3 + step 4.6 fuse)

ROUTING_FILE_CANDIDATES = [
    "skills/software-project-governance/references/methodology-routing.md",
    "skills/software-project-governance/SKILL.md",
]

# Markers that mark a REVIEW evidence row as "degraded mode" (DEC-090 three-word set).
DEGRADED_MARKERS = ("degraded", "coordinator-降级", "sod-降级")

# Fuse threshold (DEC-094 §3.3 + behavior-protocol.md M7.4 step 4.6 degraded limit).
DEGRADED_FUSE_THRESHOLD = 3


def _parse_routing_post_review_table():
    """Parse the "后置审查 Agent(s)" column from the routing table.

    Returns dict: task_type -> post_review_agents_string (raw cell value, stripped).
    Reads methodology-routing.md first (authoritative method-layer table), then
    SKILL.md § Agent dispatch routing as fallback. Em-dash "—" cells are preserved
    verbatim so callers can distinguish "no post review" (—) from absent rows.
    """
    ROOT = _sources.product_root()
    table = {}
    for rel in ROUTING_FILE_CANDIDATES:
        path = ROOT / rel
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except (IOError, OSError):
            continue
        # Detect header row that contains "后置审查" so we locate the column index.
        lines = content.splitlines()
        header_idx = None
        post_col = None
        type_col = 0
        for i, line in enumerate(lines):
            if "|" not in line or "后置审查" not in line:
                continue
            cells = [c.strip() for c in line.split("|")]
            # Locate the "后置审查" cell index and the "任务类型" cell index.
            for j, cell in enumerate(cells):
                if "后置审查" in cell:
                    post_col = j
                if "任务类型" in cell:
                    type_col = j
            if post_col is not None:
                header_idx = i
                break
        if header_idx is None or post_col is None:
            continue
        for line in lines[header_idx + 1:]:
            stripped = line.strip()
            if not stripped.startswith("|") or "---" in stripped:
                # blank line or separator row ends this table block
                if stripped and not stripped.startswith("|"):
                    break
                continue
            cells = [c.strip() for c in line.split("|")]
            if len(cells) <= max(type_col, post_col):
                continue
            task_type = cells[type_col]
            post_agents = cells[post_col]
            if not task_type or task_type.startswith("---"):
                continue
            # First file wins per task_type (methodology-routing.md is authoritative).
            table.setdefault(task_type, post_agents)
    return table


def _routing_post_review_for_task_type(task_type, routing_table=None):
    """Return the post-review Agent(s) cell for a task type, or '' if unknown.

    The routing table is matched by substring containment (the plan-tracker
    task type strings are free-form, e.g. "新功能开发" may appear as the exact
    row label, while "治理基础设施/工作流本体修改" is one row). We pick the
    longest routing-table key that is contained in the task_type (or vice-versa)
    so multi-keyword types resolve correctly.
    """
    if routing_table is None:
        routing_table = _parse_routing_post_review_table()
    if not task_type:
        return ""
    best_key = None
    for key in routing_table:
        if not key:
            continue
        if key == task_type:
            best_key = key
            break
        if key and (key in task_type or task_type in key):
            if best_key is None or len(key) > len(best_key):
                best_key = key
    if best_key is None:
        return ""
    return routing_table[best_key]


def _is_post_review_exempt(post_review_cell):
    """Return True iff the routing cell marks this task type as no-post-review.

    Exempt cells are em-dash "—" (possibly with surrounding whitespace) or empty.
    """
    if not post_review_cell:
        return True
    cell = post_review_cell.strip()
    # em-dash variants (—, --, -) and the literal "无" marker
    return cell in ("—", "--", "-", "无", "—（无）") or cell.startswith("—")


def _count_degraded_reviews_for_task(task_id, evidence_content):
    """Count REVIEW evidence rows for task_id that are tagged degraded.

    A REVIEW row is counted as degraded ONLY when a degraded marker
    (DEC-090 three-word set) appears as a structural tag — i.e. in the
    author / notes / conclusion metadata columns or as an explicit tag like
    `degraded:` / `[degraded]` / `(coordinator-降级)` — NOT when the marker
    merely appears inside the free-text description column (parts[4];
    FIX-666 corrected the pre-fix parts[5] comment to the writer's LIVE
    column order).

    This avoids false positives where a legitimately APPROVED independent
    review's description happens to discuss product runtime wording such as
    "degraded / blocked / environment-dependent".

    Per behavior-protocol.md M7.4 step 4.6 degraded limit + DEC-090.
    """
    degraded_ids = set()
    # Explicit-tag patterns: marker used as a structural label, not prose.
    explicit_tag_re = re.compile(
        r"(?:degraded|coordinator-降级|sod-降级)\s*[:：\]\)]"
        r"|\[(?:degraded|coordinator-降级|sod-降级)\]"
        r"|\((?:degraded|coordinator-降级|sod-降级)\)",
        re.IGNORECASE,
    )
    for line in evidence_content.split("\n"):
        line = line.strip()
        if not (line.startswith("| REVIEW-") or line.startswith("| EVD-")):
            continue
        # Must reference this task (raw ids column or description mentions REVIEW-{task_id})
        if task_id not in line:
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 8:
            continue
        # description column is parts[4] — excluded from marker scan to avoid
        # prose false positives (FIX-666: writer column order; the pre-fix
        # parts[5] note was the same +1 offset). Scan author (parts[7]) +
        # tail notes (parts[9+]).
        metadata = " ".join(parts[7:8]) + " " + " ".join(parts[9:])
        tail = " ".join(parts[8:])
        is_degraded = False
        if explicit_tag_re.search(tail):
            is_degraded = True
        elif any(marker in metadata for marker in DEGRADED_MARKERS):
            is_degraded = True
        if is_degraded:
            degraded_ids.add(parts[1])
    return len(degraded_ids)


def check_review_debt():
    """SYSGAP-042: Check 21 — Review debt.

    Check all product-code tasks for review debt: tasks that have execution
    evidence in evidence-log but lack corresponding review evidence.

    Product code detection: evidence file locations outside .governance/
    (skills/, agents/, infra/, commands/, adapters/, .claude-plugin/,
    .codex-plugin/, .agents/, project/).

    Returns dict with total_tasks, review_debt_count, review_debt_tasks, pass.
    FIX-670 (user ruling D4 “保持现状并加说明”): adds an INDEPENDENT read-only
    ``task_diagnostics`` map — ``{task_id: {"evidence_origin":
    "delivery"|"non-delivery-only", "supporting_rows": ["EVD-..."]}}`` —
    without narrowing the check object or changing any list/verdict.
    """
    SAMPLE_PATH = _sources.plan_path()
    EVIDENCE_PATH = _sources.evidence_path()
    expand_task_ids = _sources.expand_task_ids
    _is_audit_or_review_type = _sources.is_audit_or_review_type
    # FIX-669: no function-local copy — the module-level import of
    # plan_impact.PRODUCT_CODE_PATTERNS is the single source.

    result = {
        "total_tasks": 0,
        "review_debt_count": 0,
        "review_debt_tasks": [],
        # FIX-174 (DEC-094): spawn-gap & degraded-fuse violations (subset of
        # review_debt_tasks; tracked separately so callers can show distinct
        # diagnostic reasons).
        "spawn_gap_tasks": [],
        "degraded_fuse_tasks": [],
        # FIX-670 (REL-113 B4, user ruling D4): independent read-only
        # diagnostics for the tasks already in the check object. Never
        # changes total_tasks / the three lists above / pass or exit codes.
        "task_diagnostics": {},
        "pass": True,
    }
    reviewer_roles, registry_issue = _sources.reviewer_registry()
    if registry_issue:
        result["reviewer_registry_issue"] = registry_issue

    if not SAMPLE_PATH.is_file():
        return result

    # 1. Parse all tasks from plan-tracker tracking tables
    plan_content = SAMPLE_PATH.read_text(encoding="utf-8")
    all_task_ids = set()
    for line in plan_content.split("\n"):
        line_stripped = line.strip()
        if not line_stripped.startswith("| ") or "---" in line_stripped:
            continue
        m = re.search(r"\|\s*(?:\*\*)?([A-Z]+-\d+)(?:\*\*)?\s*\|", line_stripped)
        if not m:
            continue
        all_task_ids.add(m.group(1))

    if not all_task_ids:
        return result

    # 2. Build evidence map: task_id -> list of (evd_id, evd_type, file_location)
    if not EVIDENCE_PATH.is_file():
        return result
    evidence_content = EVIDENCE_PATH.read_text(encoding="utf-8")

    task_evidence = {}  # task_id -> [{evd_id, evd_type, file_location, description}]
    for line in evidence_content.split("\n"):
        line = line.strip()
        if not line.startswith("| EVD-"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 8:
            continue
        evd_id = parts[1]
        raw_ids = parts[2]
        # FIX-666: same LIVE column order as the writer
        # (governance_store._evidence_cells) — parts[3]=evd_type,
        # parts[4]=description, parts[6]=file location.
        evd_type = parts[3] if len(parts) > 3 else ""
        description = parts[4] if len(parts) > 4 else ""
        file_location = parts[6] if len(parts) > 6 else ""

        covered_ids = expand_task_ids(raw_ids) if raw_ids and re.search(r"[A-Z]+-\d+", raw_ids) else set()
        for tid in covered_ids:
            task_evidence.setdefault(tid, []).append({
                "evd_id": evd_id,
                "evd_type": evd_type,
                "file_location": file_location,
                "description": description,
            })

    # 3. Build review coverage map (same logic as _parse_review_covered_tasks)
    current_reviews = _aggregate_reviews(EVIDENCE_PATH.parent)
    review_covered, _ = _parse_review_coverage_details(
        current=current_reviews, reviewer_roles=reviewer_roles)
    if current_reviews.issues:
        result["unresolved_reviews"] = current_reviews.issues
    degraded_evidence = "\n".join(line for line in evidence_content.splitlines()
                                  if current_reviews.legacy_row(line))
    registered_degraded = {}
    for record in current_reviews.current:
        task = record.candidate.identity.task
        if _count_degraded_reviews_for_task(task, record.row.text):
            registered_degraded[task] = registered_degraded.get(task, 0) + 1

    # 4. For each product-code task: check if it has execution evidence but no review evidence
    for task_id in sorted(all_task_ids):
        entries = task_evidence.get(task_id, [])
        if not entries:
            continue

        # Determine if this task touched product code (same predicate as
        # before FIX-670; the row list is kept only for the diagnostics).
        product_rows = [
            e for e in entries
            if any(pat in e["file_location"] for pat in PRODUCT_CODE_PATTERNS)
            and not _is_audit_or_review_type(e["evd_type"])
        ]
        if not product_rows:
            continue

        result["total_tasks"] += 1

        # FIX-670: read-only diagnostic — WHERE the product-path execution
        # evidence comes from. “non-delivery-only” iff EVERY product-path
        # row's type is one of 影响分析/披露/调研/登记. Judgment untouched.
        result["task_diagnostics"][task_id] = {
            "evidence_origin": (
                "non-delivery-only"
                if all(any(kind in e["evd_type"]
                           for kind in ("影响分析", "披露", "调研", "登记"))
                       for e in product_rows)
                else "delivery"),
            "supporting_rows": [e["evd_id"] for e in product_rows],
        }

        # FIX-174 (DEC-094): degraded-fuse check — even tasks WITH review
        # coverage must FAIL when the same task_id accumulated ≥ 3 degraded
        # REVIEW rows (DEC-090 three-marker set, behavior-protocol M7.4 step
        # 4.6 degraded limit). Count is derived from evidence-log only.
        degraded_count = (_count_degraded_reviews_for_task(task_id, degraded_evidence)
                          + registered_degraded.get(task_id, 0))
        if degraded_count >= DEGRADED_FUSE_THRESHOLD:
            result["degraded_fuse_tasks"].append(task_id)

        # Check for review evidence
        if task_id in review_covered:
            # Has review — no debt. But degraded-fuse violations above still
            # contribute to the FAIL verdict via degraded_fuse_tasks.
            continue  # Has review — no debt

        # No review evidence found — this is review debt.
        # For product-code tasks the routing table (methodology-routing.md /
        # SKILL.md § Agent dispatch routing) always mandates a non-— post
        # review agent (every product-code row has Code Reviewer / Design
        # Reviewer / etc.), so the absence of REVIEW coverage is exactly the
        # M7.4 step 4.5b DIFF-GATED spawn-gap violation (source A∧B∧¬C).
        result["review_debt_count"] += 1
        result["review_debt_tasks"].append(task_id)
        result["spawn_gap_tasks"].append(task_id)

    result["pass"] = (
        result["review_debt_count"] == 0
        and len(result["degraded_fuse_tasks"]) == 0
    )
    return result


def check_review_spawn_gap(task_id, git_diff_paths, routing_post_review,
                           review_entries, evidence_degraded_count=0):
    """FIX-174 (DEC-094): pure three-source spawn-gap judge for fixture tests.

    Mirrors the M7.4 step 4.5b DIFF-GATED spawn guard logic in a side-effect-
    free form so AUDIT-128 fixtures (FIX21-*) can exercise the exact verdict
    without spinning up real plan-tracker / evidence-log / git state.

    Sources:
      A (git_diff_paths): iterable of repo-relative file paths touched.
      B (routing_post_review): raw routing-table cell value for this task type
         (e.g. "Code Reviewer" or "—"). Empty/— = exempt.
      C (review_entries): iterable of review entry dicts with a "conclusion"
         key. An APPROVED entry satisfies source C.
      evidence_degraded_count: number of degraded REVIEW rows already in the
         evidence-log for this task (drives the DEC-094 §3.3 fuse).

    Returns dict: {result, reason, source_a, source_b, source_c, degraded_count}
      result ∈ {"FAIL", "PASS"}
    """
    product_code_patterns = [
        "skills/", "agents/", "infra/", "commands/",
        "adapters/", ".claude-plugin/", ".codex-plugin/", ".agents/",
        "project/",
    ]
    # Governance-record paths that never trigger the spawn guard (exemptions).
    exempt_prefixes = (".governance/", "docs/", "project/CHANGELOG.md")

    # Source A: any touched path is product code (and not pure governance).
    def _is_product_code(p):
        norm = p.replace("\\", "/")
        if any(norm.startswith(ex) or ex in norm for ex in exempt_prefixes):
            return False
        return any(pat in norm for pat in product_code_patterns)

    source_a = any(_is_product_code(p) for p in (git_diff_paths or []))

    # Source B: routing table mandates a post-review agent (non-—, non-empty).
    source_b = not _is_post_review_exempt(routing_post_review)

    # Source C: at least one APPROVED review entry exists.
    source_c = any(
        str(e.get("conclusion", "")).strip().upper() == "APPROVED"
        for e in (review_entries or [])
    )

    degraded_count = int(evidence_degraded_count or 0)

    # DEC-094 §3.3 + step 4.6 degraded fuse: ≥ 3 degraded reviews → FAIL.
    if degraded_count >= DEGRADED_FUSE_THRESHOLD:
        return {
            "result": "FAIL",
            "reason": f"degraded count = {degraded_count} ≥ {DEGRADED_FUSE_THRESHOLD} "
                      f"— repeated degradation bypassing review, force FAIL",
            "source_a": source_a,
            "source_b": source_b,
            "source_c": source_c,
            "degraded_count": degraded_count,
        }

    # Three-source spawn gap: A ∧ B ∧ ¬C → FAIL.
    if source_a and source_b and not source_c:
        return {
            "result": "FAIL",
            "reason": "product-code diff + routing requires post-review + "
                      "no APPROVED REVIEW evidence = review_spawn_gap",
            "source_a": source_a,
            "source_b": source_b,
            "source_c": source_c,
            "degraded_count": degraded_count,
        }

    # Otherwise PASS. Pick the most informative PASS reason.
    if not source_a:
        reason = "source A not satisfied — no product-code diff (governance-only)"
    elif _is_post_review_exempt(routing_post_review):
        reason = "source B exempt — routing '后置审查 Agent(s)' cell is —"
    elif source_c:
        reason = "source C satisfied — APPROVED REVIEW evidence present"
    else:
        reason = "no spawn-gap violation"
    return {
        "result": "PASS",
        "reason": reason,
        "source_a": source_a,
        "source_b": source_b,
        "source_c": source_c,
        "degraded_count": degraded_count,
    }


# ── FIX-037: Review Coverage Check (Check 22) ──────────────────────

# FIX-669: PRODUCT_CODE_PATTERNS is imported from plan_impact (module head) —
# the pre-fix module-level literal here was a second definition.


def check_review_coverage():
    """FIX-037: Check 22 — Review coverage for product code tasks.

    Counts product code tasks (excluding P2 priority) and verifies what
    fraction has review evidence. Uses _parse_review_covered_tasks() to
    determine which tasks have been independently reviewed.

    Returns dict with total_tasks, reviewed, unreviewed, unreviewed_tasks,
    coverage_pct, pass.
    """
    SAMPLE_PATH = _sources.plan_path()
    EVIDENCE_PATH = _sources.evidence_path()
    expand_task_ids = _sources.expand_task_ids
    _is_audit_or_review_type = _sources.is_audit_or_review_type
    _task_priority_from_table_parts = _sources.task_priority
    result = {
        "total_tasks": 0,
        "reviewed": 0,
        "unreviewed": 0,
        "unreviewed_tasks": [],
        "coverage_pct": 0.0,
        "pass": True,
    }
    reviewer_roles, registry_issue = _sources.reviewer_registry()
    if registry_issue:
        result["reviewer_registry_issue"] = registry_issue

    if not SAMPLE_PATH.is_file():
        return result
    if not EVIDENCE_PATH.is_file():
        return result

    plan_content = SAMPLE_PATH.read_text(encoding="utf-8")

    # ── Parse task priorities from plan-tracker tracking tables ──
    task_priorities = {}          # task_id -> priority string (P0/P1/P2)
    all_task_ids = set()
    for line in plan_content.split("\n"):
        line_s = line.strip()
        if not line_s.startswith("| ") or "---" in line_s:
            continue
        m = re.search(r"\|\s*(?:\*\*)?([A-Z]+-\d+)(?:\*\*)?\s*\|", line_s)
        if not m:
            continue
        task_id = m.group(1)
        all_task_ids.add(task_id)
        parts = [p.strip() for p in line.split("|")]
        priority = _task_priority_from_table_parts(parts)
        if priority:
            task_priorities[task_id] = priority

    if not all_task_ids:
        return result

    # ── Build evidence map from evidence-log ──
    evidence_content = EVIDENCE_PATH.read_text(encoding="utf-8")
    task_file_locations = {}
    for line in evidence_content.split("\n"):
        line = line.strip()
        if not line.startswith("| EVD-"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 8:
            continue
        raw_ids = parts[2]
        # FIX-666: LIVE column order — parts[3]=evd_type (阶段),
        # parts[6]=file location. The pre-fix parts[4] read the description.
        evd_type = parts[3] if len(parts) > 3 else ""
        file_location = parts[6] if len(parts) > 6 else ""
        for tid in expand_task_ids(raw_ids) if raw_ids and re.search(r"[A-Z]+-\d+", raw_ids) else []:
            task_file_locations.setdefault(tid, []).append({
                "file_location": file_location,
                "evd_type": evd_type,
            })

    # ── Build review coverage map ──
    current_reviews = _aggregate_reviews(EVIDENCE_PATH.parent)
    review_covered, _ = _parse_review_coverage_details(
        current=current_reviews, reviewer_roles=reviewer_roles)
    if current_reviews.issues:
        result["unresolved_reviews"] = current_reviews.issues

    # ── Count product-code tasks and check review coverage ──
    for task_id in sorted(all_task_ids):
        # Exclude P2 priority tasks
        priority = task_priorities.get(task_id, "")
        if priority == "P2":
            continue

        entries = task_file_locations.get(task_id, [])
        if not entries:
            continue

        is_product_code = any(
            any(pat in e["file_location"] for pat in PRODUCT_CODE_PATTERNS)
            and not _is_audit_or_review_type(e["evd_type"])
            for e in entries
        )
        if not is_product_code:
            continue

        result["total_tasks"] += 1
        if task_id in review_covered:
            result["reviewed"] += 1
        else:
            result["unreviewed"] += 1
            result["unreviewed_tasks"].append(task_id)

    if result["total_tasks"] > 0:
        result["coverage_pct"] = round((result["reviewed"] / result["total_tasks"]) * 100, 1)
    result["pass"] = result["unreviewed"] == 0
    return result


# ── FIX-061: governance-review Reviewer fallback policy ───────────
# The fallback check resolves required and optional files from the current product root.
REVIEW_FALLBACK_POLICY_REQUIRED_FILES = []

REVIEW_FALLBACK_POLICY_OPTIONAL_FILES = []

_REVIEW_FALLBACK_FORBIDDEN_PATTERNS = [
    r"降级为\s*Coordinator\s*执行审查",
    r"Coordinator\s*执行审查",
    r"Coordinator\s*自行执行审查",
]

_REVIEW_FALLBACK_REQUIRED_SNIPPETS = [
    "REVIEW-ERR-003",
    "general-purpose",
    "Reviewer role prompt",
    "BLOCKED",
    "degraded evidence",
    "不构成独立审查",
    "不得解锁",
    "Coordinator MUST NOT",
]


def check_governance_review_fallback_policy(required_paths=None, optional_paths=None):
    """FIX-061: prevent Coordinator self-review fallback in /governance-review.

    REVIEW-ERR-003 must require Reviewer spawn/fallback first; if no Reviewer
    runtime is available, the command may only block or emit degraded evidence
    that cannot count as independent review or unlock delivery.
    """
    ROOT = _sources.product_root()
    global REVIEW_FALLBACK_POLICY_REQUIRED_FILES, REVIEW_FALLBACK_POLICY_OPTIONAL_FILES
    REVIEW_FALLBACK_POLICY_REQUIRED_FILES = [ROOT / "commands/governance-review.md"]
    REVIEW_FALLBACK_POLICY_OPTIONAL_FILES = [ROOT / "project/e2e-test-project/commands/governance-review.md"]
    result = {
        "files_checked": 0,
        "optional_skipped": [],
        "issues": [],
        "pass": True,
    }
    required = list(
        REVIEW_FALLBACK_POLICY_REQUIRED_FILES if required_paths is None else required_paths
    )
    optional = list(
        REVIEW_FALLBACK_POLICY_OPTIONAL_FILES if optional_paths is None else optional_paths
    )

    def _path_label(path):
        if path.is_absolute():
            try:
                return path.relative_to(ROOT).as_posix()
            except ValueError:
                return path.as_posix()
        return str(path).replace("\\", "/")

    def _check_file(path, optional_file=False):
        rel = _path_label(path)
        if not path.is_file():
            if optional_file:
                result["optional_skipped"].append(rel)
                return
            result["issues"].append({
                "file": rel,
                "type": "missing_file",
                "detail": "governance-review command file not found",
            })
            return

        result["files_checked"] += 1
        content = path.read_text(encoding="utf-8")
        for pattern in _REVIEW_FALLBACK_FORBIDDEN_PATTERNS:
            if re.search(pattern, content):
                result["issues"].append({
                    "file": rel,
                    "type": "coordinator_self_review_fallback",
                    "detail": f"forbidden fallback pattern found: {pattern}",
                })

        for snippet in _REVIEW_FALLBACK_REQUIRED_SNIPPETS:
            if snippet not in content:
                result["issues"].append({
                    "file": rel,
                    "type": "missing_policy_marker",
                    "detail": f"missing required marker: {snippet}",
                })

    for path in required:
        _check_file(path, optional_file=False)
    for path in optional:
        _check_file(path, optional_file=True)

    result["pass"] = len(result["issues"]) == 0
    return result


# ── FIX-174 (DEC-094): Check 29 — M5 runtime triggers ─────────────
# Best-effort runtime scan for behavior-protocol.md M5.1b (RUNTIME-DETERMINISTIC
# triggers) + M5.4b (notification structure). Detects Coordinator outputs that
# end in a bare question or contain an option menu without an AskUserQuestion
# tool call. Falls back to "no-verdict" when no corpus source is available.

# M5.1b T1 question-word set (behavior-protocol.md L301). The protocol lists a
# non-exhaustive exemplar set; we widen it to common Coordinator bare-question
# phrasings so the deterministic T1 trigger has high recall on real outputs.
# FIX-174 R1 (P1-4): the set is tightened to remove wildcard-equivalent terms
# that matched nearly any Chinese sentence. "吗？"/"吗?" were dropped (any
# question ends in them — they are functionally the question mark itself, which
# T1 already gates on), as was "是不是" (also opens declarative sentences) and
# "可以吗"/"好吗？" (over-broad). T1 is a two-condition trigger — question-mark
# ending AND a set hit — so each retained word must carry discriminative signal
# beyond "is this a question".
M5_QUESTION_WORDS = (
    "要继续吗", "需要我", "要不要", "是否继续", "Shall I", "Should I",
    "Do you want", "要做我", "继续?", "继续？", "确认?", "确认？",
    "请问", "要不要我", "是否需要",
)

# M5.1b T2 option-menu markers. The protocol (behavior-protocol.md L305) names
# an explicit enumerated list — (1)/(2)/(a)/(b) — so the parenthesised-marker
# character class is restricted to digits 1-9 and letters a-d only. The earlier
# `[1-9a-z]` class over-matched: it accepted any single letter, e.g. the plural
# marker "(s)" in "Agent(s)", producing false-positive T2 hits on prose that
# merely mentions a parenthesised letter.
# Multi-line numbered-list markers ("1. ", circled ①) are retained but anchored
# to line starts so they only match genuine list items, not in-sentence "1.".
M5_OPTION_MENU_RE = re.compile(
    r"\(\s*[1-9]\s*\)|\(\s*[a-d]\s*\)|^\s*[1-9]\.\s|^\s*[①②③④⑤⑥⑦⑧⑨⑩]\s*",
    re.MULTILINE | re.IGNORECASE,
)
M5_CHOICE_CONTEXT_WORDS = ("选择", "choose", "select", "选项", "倾向", "方案")
# FIX-174 R1 (P0-1): T2 choice-context words must be co-located with the
# option-menu markers, not anywhere in the segment. We define "co-located" as
# within the same prose paragraph OR within a ±N-line window around each marker.
# This kills false positives where descriptive "(1)(2)(3)" enumerate bullets in
# one paragraph and an unrelated "选项" word appears dozens of lines away.
_M5_T2_PROXIMITY_LINES = 6

# M5.4b notification prefixes (N3).
M5_NOTIFICATION_PREFIXES = ("ℹ️", "📢", "> 注：", ">> 派发", ">注：", "> 注:", ">>派发")


def _strip_code_fences_and_tables(text):
    """Strip ``` fenced code blocks and | table rows from prose text.

    Returns a list of surviving prose lines (each a non-empty stripped line).
    Used by the M5 runtime scanner so question marks inside code/tables do
    not trip the T1 / T2 triggers (behavior-protocol.md M5.1b exemption zone).
    """
    prose_lines = []
    in_fence = False
    for line in text.splitlines():
        stripped = line.strip()
        # Toggle fenced-code state on ``` boundaries (allow leading whitespace).
        if stripped.startswith("```") or stripped == "```":
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        # Skip 4-space indented code blocks.
        if line.startswith("    ") and stripped:
            continue
        # Skip markdown table rows.
        if stripped.startswith("|") and stripped.endswith("|"):
            continue
        if not stripped:
            continue
        prose_lines.append(line)
    return prose_lines


def _segment_final_prose(text):
    """Return the last non-empty prose paragraph (after stripping code/tables).

    A "paragraph" is the maximal run of surviving prose lines separated by the
    code/table/blank boundaries removed by _strip_code_fences_and_tables.
    The last paragraph is what M5.1b T1 inspects (final-segment question).
    """
    prose_lines = _strip_code_fences_and_tables(text)
    if not prose_lines:
        return ""
    # Group into paragraphs by adjacency in the ORIGINAL text. Simpler & robust:
    # treat contiguous surviving lines as one paragraph; the last group wins.
    paragraphs = []
    current = []
    # Re-walk original text to preserve adjacency.
    in_fence = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```") or stripped == "```":
            in_fence = not in_fence
            if current:
                paragraphs.append("\n".join(current))
                current = []
            continue
        if in_fence:
            continue
        if line.startswith("    ") and stripped:
            if current:
                paragraphs.append("\n".join(current))
                current = []
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            if current:
                paragraphs.append("\n".join(current))
                current = []
            continue
        if not stripped:
            if current:
                paragraphs.append("\n".join(current))
                current = []
            continue
        current.append(line)
    if current:
        paragraphs.append("\n".join(current))
    if not paragraphs:
        return ""
    return paragraphs[-1]


def _t2_has_proximate_choice_context(prose_text):
    """FIX-174 R1 (P0-1): choice-context word must be co-located with an
    option-menu marker, not anywhere in the whole segment.

    Returns True iff at least one M5_OPTION_MENU_RE match has a
    M5_CHOICE_CONTEXT_WORDS hit on the SAME line as the marker OR within a
    ±_M5_T2_PROXIMITY_LINES line window. Rejects the "descriptive (1)(2)(3)
    bullets here + unrelated '选项' word dozens of lines away" false positive.

    We deliberately measure proximity in raw line distance rather than
    "same paragraph", because bullet-dense markdown produces very large
    paragraphs where a co-located word can sit 15+ lines from the marker.

    `prose_text` is the segment text with code fences/tables already stripped.
    """
    if not prose_text:
        return False
    lines = prose_text.splitlines()
    n_lines = len(lines)
    # Pre-compute the line index of each choice-context word occurrence.
    word_lines = []
    for w in M5_CHOICE_CONTEXT_WORDS:
        start = 0
        while True:
            idx = prose_text.find(w, start)
            if idx < 0:
                break
            word_lines.append(prose_text.count("\n", 0, idx))
            start = idx + len(w)
    if not word_lines:
        return False
    for m in M5_OPTION_MENU_RE.finditer(prose_text):
        match_line = prose_text.count("\n", 0, m.start())
        for wl in word_lines:
            if abs(wl - match_line) <= _M5_T2_PROXIMITY_LINES:
                return True
    return False


def check_m5_runtime_triggers(text=None, contains_askuserquestion=False,
                              corpus_sources=None):
    """FIX-174 (DEC-094): Check 29 — M5 runtime trigger scan.

    Implements behavior-protocol.md M5.1b (T1 bare-question / T2 option-menu
    triggers) and M5.4b (notification-prefix WARN). When `text` is supplied
    directly, scans that assistant-message segment. When `text` is None, the
    check reads corpus sources (evidence-log "事实依据" fields) and degrades to
    "no-verdict" when none are available (P1-b: do not FAIL in a corpus-less
    environment).

    FIX-178: session-snapshot.md is intentionally NOT scanned in auto-discovery
    mode. It is a post-hoc record file (the snapshot format spec mandates it be
    written at session end and may legitimately contain numbered step references
    and choice vocabulary in its structured fields — e.g. 下次会话优先级 ordered
    lists, 待确认决策 entries), not agent runtime output. Scanning it produced
    structural false positives — legitimate records (e.g. "第(1)(2)步…第(3)步"
    step references plus nearby "选择/方案/选项" words) read by the T2 heuristic
    as a runtime option menu with no AskUserQuestion. Auto-discovery now reads
    only evidence-log "事实依据" fields (genuine agent-output summaries).

    Args:
      text: optional assistant-message segment string to scan directly.
      contains_askuserquestion: whether the segment carried an AskUserQuestion
        tool call (True suppresses T1/T2 violations).
      corpus_sources: optional list of (source_label, segment_text, has_tool)
        tuples used when text is None.

    Returns dict: {verdict, reason, violations, warnings, scanned_segments}
      verdict ∈ {"FAIL", "PASS", "WARN", "no-verdict", "skip"}
    """
    EVIDENCE_PATH = _sources.evidence_path()
    result = {
        "verdict": "skip",
        "reason": "",
        "violations": [],
        "warnings": [],
        "scanned_segments": 0,
    }

    # Build the work list: [(label, segment, has_tool), ...].
    if text is not None:
        segments = [("inline", text, bool(contains_askuserquestion))]
    elif corpus_sources:
        segments = list(corpus_sources)
    else:
        # Discover corpus from governance runtime files (best-effort).
        # FIX-178: session-snapshot.md is deliberately excluded from
        # auto-discovery. It is a post-hoc RECORD file (the snapshot format spec
        # mandates it be written at session end; its structured fields may
        # legitimately contain numbered step references and choice vocabulary),
        # not agent runtime output. Scanning it produced structural false
        # positives — legitimate records (e.g. "第(1)(2)步…第(3)步" step
        # references + nearby "选择/方案/选项" vocabulary) tripped T2 because
        # the runtime heuristic cannot distinguish a recorded menu from a
        # runtime menu. Only evidence-log
        # "事实依据" fields (genuine agent-output summaries) are scanned.
        segments = []
        if EVIDENCE_PATH.is_file():
            try:
                ev = EVIDENCE_PATH.read_text(encoding="utf-8")
                # Extract "事实依据:" field text from evidence rows.
                fact_lines = [
                    line for line in ev.splitlines()
                    if "事实依据" in line or "事实:" in line
                ]
                if fact_lines:
                    # D11a (FEAT-148): resolve external bodies before the M5
                    # scan; a missing/mismatched body is reported (WARN), never
                    # silently scanned as the inline summary alone.
                    body_issues = []
                    try:
                        import evidence_body
                        expanded_lines, body_results = (
                            evidence_body.expand_lines(
                                "\n".join(fact_lines),
                                EVIDENCE_PATH.parent))
                        if body_results:
                            body_issues = [
                                evidence_body.issue_text(item)
                                for item in body_results]
                            fact_lines = expanded_lines
                    except ImportError:
                        pass
                    segments.append(("evidence-log-facts", "\n".join(fact_lines), False))
                    if body_issues:
                        result["body_issues"] = body_issues
                        result.setdefault("warnings", []).append({
                            "trigger": "body_missing",
                            "source": "evidence-log-facts",
                            "reason": "；".join(body_issues),
                        })
            except (IOError, OSError):
                pass

    if not segments:
        # P1-b corpus-less degradation: no verdict, formal definition only.
        result["verdict"] = "no-verdict"
        result["reason"] = (
            "no corpus source available — M5 runtime scan degrades to no-verdict "
            "(behavior-protocol.md M5.1b/M5.4b formal definition applies but no "
            "assistant text to scan)"
        )
        return result

    violations = []
    warnings = []
    for label, segment_text, has_tool in segments:
        result["scanned_segments"] += 1
        if has_tool:
            # AskUserQuestion present in this segment → no M5.1b violation.
            continue
        if not segment_text or not segment_text.strip():
            continue

        final_para = _segment_final_prose(segment_text)
        final_para_stripped = final_para.strip()

        # T1: final prose segment ends with a question mark AND hits a question word.
        ends_with_question = bool(final_para_stripped) and final_para_stripped[-1] in ("？", "?")
        if ends_with_question and any(w in final_para_stripped for w in M5_QUESTION_WORDS):
            violations.append({
                "trigger": "T1",
                "source": label,
                "reason": "final prose segment ends with a question mark and hits "
                          "a question-word set entry, with no AskUserQuestion tool call",
            })
            continue

        # T2: option-menu markers + co-located choice-context words, no tool.
        # FIX-174 R1 (P0-1): "上下文含" (protocol M5.1b L306) means same-segment
        # AND near the marker, NOT anywhere in the whole segment. Whole-segment
        # matching produced false positives on descriptive "(1)(2)(3)" bullets
        # with an unrelated "选项" word far away (e.g. session-snapshot prose).
        full_prose = "\n".join(_strip_code_fences_and_tables(segment_text))
        has_option_menu = bool(M5_OPTION_MENU_RE.search(full_prose))
        has_choice_context = has_option_menu and _t2_has_proximate_choice_context(full_prose)
        if has_option_menu and has_choice_context:
            violations.append({
                "trigger": "T2",
                "source": label,
                "reason": "option-menu markers + choice-context words present "
                          "with no AskUserQuestion tool call",
            })
            continue

        # M5.4b: notification without prefix → WARN (only if no T1/T2 violation).
        if final_para_stripped:
            has_notification_prefix = any(
                final_para_stripped.startswith(p) for p in M5_NOTIFICATION_PREFIXES
            )
            if not has_notification_prefix:
                warnings.append({
                    "trigger": "M5.4b",
                    "source": label,
                    "reason": "prose segment lacks a notification prefix "
                              "(ℹ️ / 📢 / > 注： / >> 派发) — suspected untagged notification",
                })

    result["violations"] = violations
    if not warnings and result.get("warnings"):
        warnings = list(result["warnings"])
    if result.get("body_issues") and not any(
            item.get("trigger") == "body_missing" for item in warnings):
        warnings.extend(item for item in result.get("warnings", [])
                        if item.get("trigger") == "body_missing")
    result["warnings"] = warnings
    if violations:
        result["verdict"] = "FAIL"
        triggers = ", ".join(sorted({v["trigger"] for v in violations}))
        result["reason"] = (
            f"M5 runtime violation(s): {triggers} — bare question / option menu "
            f"without AskUserQuestion (behavior-protocol.md M5.1b)"
        )
    elif warnings:
        result["verdict"] = "WARN"
        result["reason"] = (
            f"{len(warnings)} M5.4b notification-prefix WARN(s) — not blocking"
        )
    else:
        result["verdict"] = "PASS"
        result["reason"] = (
            "no M5 runtime triggers fired — segments comply with M5.1b/M5.4b"
        )
    return result


# ── FIX-174 (DEC-094): Check 30 — review closure state machine ────
# Validates behavior-protocol.md M7.4 step 4.6 review-closure state machine:
# V1 terminal-state legality, V2 round continuity, V3 fuse (MAX_ROUNDS=3),
# V4 APPROVED traceability. Backward-compat: bare REVIEW-{id} = R0.

REVIEW_MAX_ROUNDS = 3  # behavior-protocol.md M7.4 step 4.6 (C3) fuse.

# Terminal conclusions per M7.4 step 4.6 (C4): APPROVED_WITH_NOTES is an
# approved terminal state. NEEDS_CHANGE(S) remains an intermediate state.
_REVIEW_APPROVAL_CONCLUSIONS = ("APPROVED", "APPROVED_WITH_NOTES")
_REVIEW_TERMINAL_CONCLUSIONS = (*_REVIEW_APPROVAL_CONCLUSIONS, "BLOCKED")
_REVIEW_NON_TERMINAL_ALIASES = {"NEEDS_CHANGES": "NEEDS_CHANGE"}
# FEAT-094 (review R0 P2-1 prescription): supervisor-recorded agent-death
# terminal states — RECOGNIZED conclusions (the parse vocabulary) that are
# NOT legal closure states: the round still owes a real verdict, so V1
# keeps the non-terminal arm (task not completed → WARN "re-spawn
# expected"; task marked completed → FAIL, fail-closed) and a
# death-terminal R+1 never discharges the 复审必达 revisit expectation
# (same principle as the UNKNOWN-conclusion record, see _index_record).
_REVIEW_DEATH_TERMINALS = ("ABORTED", "UNKNOWN")

_UNRESOLVED_BLOCKERS_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9_])unresolved_blockers(?![A-Za-z0-9_])",
    re.IGNORECASE,
)

# FIX-278 G2 (L-B legacy-format rule): the pre-normalization blocker-key
# spelling ``unresolved_blocks=`` (missing the final ``ers``) is NOT a valid
# machine token — detecting it lets the V5 rule distinguish format-migration
# residue (audit-148 §3.1: router ARCH-002 "[V5] ... requires exactly
# unresolved_blockers=0; got invalid" — 旧 review 格式 un迁移) from a real
# unresolved-blocker value. The pattern never matches inside
# ``unresolved_blockers`` (the ``(?![A-Za-z0-9_])`` lookahead rejects the
# trailing ``ers``).
_LEGACY_BLOCKERS_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9_])unresolved_blocks(?![A-Za-z0-9_])",
    re.IGNORECASE,
)

_REVIEW_ID_RE = re.compile(r"^REVIEW-([A-Z]+-\d+)(?:-R(\d+))?$")
_LEGACY_REVIEW_FILE_RE = re.compile(r"^review-([A-Z]+-\d+)-v\d+\.md$", re.IGNORECASE)

# FIX-174 R1 (P0-2): date from which REVIEW-{id}-R{n} round-numbered naming
# became the enforced convention (FIX-173 normalized the evidence protocol,
# agent-communication-protocol.md L317-318). Sequences whose evidence predates
# this and mix bare REVIEW-{id} (R0) with R{n}-numbered rounds are historical
# naming residue, not a real round-continuity breach — V2 downgrades to WARN.
FIX173_NAMING_NORMALIZATION_DATE = date(2026, 7, 4)

# FIX-233: date from which review records are expected to comply with the
# FIX-174 closure state machine (V1 terminal legality + V5 machine-readable
# unresolved_blockers=0 token). The 0.66.1 incident chain (FIX-197/FIX-199/
# REL-058 etc., evidence 2026-07-11~17) produced terminal review rows that
# cannot be rewritten: BLOCKED escalation closures (V1) and
# APPROVED_WITH_NOTES prose conclusions without a structured token (V5).
# Their earliest evidence predates this date (the day after the last
# incident-chain evidence row, 2026-07-17; the chain was formally closed by
# the REL-063/REL-064 compensation releases on 2026-07-25, RISK-043/DEC-132),
# so V1/V5 downgrade to WARN for them — same judgment pattern as the V2
# FIX173_NAMING_NORMALIZATION_DATE exemption. The predicate is the TERMINAL
# round's evidence date (FIX-233 R1 P1-1): a mixed chain whose terminal round
# post-dates this date remains fully enforced, even when earlier rounds are
# historical residue.
FIX174_NORMALIZATION_DATE = date(2026, 7, 18)

# FIX-236.4 / ADR-017 §3.4: Check 30 V6 — NEEDS_CHANGE revisit timeliness.
#
# V6c window: SPG_REVIEW_REVISIT_WINDOW (hours, default 24). Parameterized via
# environment so operators can widen the window without a code change; the
# "next commit" trigger is an OPTIONAL additional signal (not implemented in
# the fixture/duration path — without git context, duration-only judgment
# applies, so no false positives are produced).
REVIEW_REVISIT_WINDOW_ENV = "SPG_REVIEW_REVISIT_WINDOW"
REVIEW_REVISIT_WINDOW_DEFAULT_HOURS = 24


def _review_revisit_window_hours():
    """Return the V6 revisit window in hours (int >= 0) or None.

    Reads ``SPG_REVIEW_REVISIT_WINDOW``; invalid / negative values fall back
    to the default (24h). Returns None only when the value cannot be parsed
    AND the default itself is unavailable (defensive — never happens).
    """
    raw = os.environ.get(REVIEW_REVISIT_WINDOW_ENV)
    if raw is not None:
        try:
            value = int(raw.strip())
        except (TypeError, ValueError):
            value = REVIEW_REVISIT_WINDOW_DEFAULT_HOURS
        if value >= 0:
            return value
    return REVIEW_REVISIT_WINDOW_DEFAULT_HOURS


def _normalize_review_conclusion(value):
    """Return a recognized review state, normalizing only plural NEEDS_CHANGE.

    FEAT-094: the recognized vocabulary includes the agent-death terminal
    states (ABORTED/UNKNOWN) — recognized for PARSING, deliberately NOT
    legal closure states (see _REVIEW_DEATH_TERMINALS).
    """
    # The vocabulary is local; evidence intake can normalize it without loading the engine.
    normalized = str(value or "").strip().upper()
    normalized = _REVIEW_NON_TERMINAL_ALIASES.get(normalized, normalized)
    if normalized in (*_REVIEW_TERMINAL_CONCLUSIONS, "NEEDS_CHANGE",
                      *_REVIEW_DEATH_TERMINALS):
        return normalized
    return ""


def _extract_review_conclusion_from_text(text):
    """Extract one explicit review conclusion; ambiguous/malformed text is UNKNOWN.

    FEAT-094: the death terminals match ONLY the explicit conclusion line
    (审查结论： ABORTED/UNKNOWN) — the bare-token fallback stays closed to
    them ("UNKNOWN"/"aborted" occur in ordinary prose; a death state must
    be an explicit conclusion, never a stray word).
    """
    upper = str(text or "").upper()
    status_pattern = r"(APPROVED_WITH_NOTES|APPROVED|NEEDS_CHANGES?|BLOCKED)"
    explicit_pattern = (
        r"(APPROVED_WITH_NOTES|APPROVED|NEEDS_CHANGES?|BLOCKED"
        r"|ABORTED|UNKNOWN)")
    explicit = re.findall(
        rf"(?:审查结论|评审结论|REVIEW CONCLUSION|CONCLUSION)\**\s*[:：]\s*\**\s*{explicit_pattern}(?![A-Z_])",
        upper,
    )
    candidates = explicit or re.findall(
        rf"(?<![A-Z_]){status_pattern}(?![A-Z_])",
        upper,
    )
    normalized = {_normalize_review_conclusion(candidate) for candidate in candidates}
    normalized.discard("")
    return normalized.pop() if len(normalized) == 1 else "UNKNOWN"


def _missing_rounds_are_leading(missing, rounds):
    """FIX-278 G2 (L-A rule): True when the missing rounds form the leading
    prefix ``{0..k-1}`` — the chain starts at R{k} (k>=1) without R0.

    That shape is the signature of pre-governance review data (a review chain
    begun after the task closed — audit-148 §3.1 ARCH-001/DEV-002), whereas a
    mid-chain hole (R0 exists) is a real record-keeping breach.
    """
    if not missing:
        return False
    present = set(rounds.keys())
    if not present or min(present) == 0:
        return False
    return missing == set(range(0, min(present)))


def _legacy_blocker_facts(fields):
    """Parse legacy-format ``unresolved_blocks=`` key facts (L-B rule).

    Returns ``{"keys": [...], "values": [...], "invalid": [...]}``:
      ``keys``    — de-duplicated legacy key texts;
      ``values``  — parsed integer values of ``unresolved_blocks=<n>``;
      ``invalid`` — legacy keys whose value is missing or non-numeric
                    (fail-closed: a legacy value that cannot be proven to be
                    zero must NEVER be treated as an empty blocker).
    The canonical ``unresolved_blockers`` spelling is never matched (the
    ``(?![A-Za-z0-9_])`` lookahead rejects the trailing ``ers``).
    """
    keys = []
    values = []
    invalid = []
    for raw_field in fields or []:
        field = str(raw_field or "")
        for key_match in _LEGACY_BLOCKERS_KEY_RE.finditer(field):
            token = field[key_match.start():key_match.end()]
            if token not in keys:
                keys.append(token)
            tail = field[key_match.end():]
            value_match = re.match(r"\s*=\s*([^\s,;|`*]+)", tail)
            if not value_match:
                invalid.append(token)
                continue
            raw_value = value_match.group(1)
            if not re.fullmatch(r"\d+", raw_value):
                invalid.append("{0}={1}".format(token, raw_value))
                continue
            values.append(int(raw_value))
    return {"keys": keys, "values": values, "invalid": invalid}


def _legacy_blocker_keys(fields):
    """Collect legacy-format ``unresolved_blocks=`` key spellings (L-B rule).

    Returns a de-duplicated list of the matched legacy key texts; empty when
    the record carries the canonical ``unresolved_blockers`` spelling (or
    nothing at all).
    """
    return _legacy_blocker_facts(fields)["keys"]


# FIX-291 / FIX-281①: provably-zero prose-attached token shape. Pre-FIX-174
# handwritten review files wrote the structured token inline with prose in the
# same line — ``unresolved_blockers=0，P0=0/P2×1）…`` (fullwidth comma artifact,
# router ARCH-002 "[V5] ... got invalid" / this repo's 2026-08-21~22 evidence
# rows). The value parser captures ``0，P0=0/P2×1）…`` → non-numeric → invalid.
# A captured value is provably the number zero ONLY when BOTH hold (R1,
# DESIGN-R0 P1-1 + CODE-R0 P3-1):
#   * it begins with the single digit ``0`` at a token boundary — a following
#     ASCII alphanumeric run rejects it (``10，`` / ``02，`` / ``0abc`` /
#     ``0 x`` are not provable; CJK attachments ``0件`` and the fullwidth
#     comma are);
#   * the attached detail carries NO nonzero blocking-severity count — a
#     ``P0``/``P1`` count of 1-9 anywhere in the token (``P1×1`` / ``P0=1``,
#     spaces tolerated) rejects the classification. P2/P3 counts are
#     non-blocking levels and do NOT reject. The self-contradictory live
#     shape ``unresolved_blockers=0，P0=0/P1×1/P2×3/P3×5`` (structural token
#     says 0, detail says P1 nonzero — FIX-254 evidence row) is NOT provably
#     empty and must stay FAIL (「真实 nonzero 恒 FAIL」).
#     FIX-559 (REL-108 S5): kept as the PRE-WHITELIST judgment — only evidence
#     dated before ``BLOCKER_WHITELIST_EFFECTIVE_DATE`` keeps it (§3.3).
_LEGACY_PROVABLY_ZERO_TOKEN_RE = re.compile(
    r"^unresolved_blockers=0(?!\s*[0-9A-Za-z])"
    r"(?!.*P[01]\s*[=×xX]\s*[1-9])"
)

# FIX-559 (REL-108 S5): WHITELIST — a prose-attached zero is provably zero
# only when ``unresolved_blockers=0`` is followed by nothing but separators
# (ASCII and full-width comma, semicolon, slash, space, brackets, and the
# closing Markdown markers backtick / ``**`` / ``__``) and ``P0``-``P3``
# count items written exactly as ``P<n>`` + ``=``/``x``/``X`` variants +
# ASCII digits without a leading zero. Any ``P0``/``P1`` count of 1-9
# (spaces tolerated) and any other character (``P1: 1``, free prose,
# ``0.5``) is NOT provably zero. P2/P3 counts are non-blocking.
#: The day the whitelist took effect: the day AFTER the merge (set at
#: dispatch). Evidence dated before it keeps the 0.102.0 judgment
#: (``pre_whitelist=True``): a rule change must not turn chains that are
#: green today red.
BLOCKER_WHITELIST_EFFECTIVE_DATE = date(2026, 12, 1)
_PROVABLY_ZERO_SEPARATOR = r"(?:[\s,;，；/／()（）]|" + _BLOCKER_MARK_PATTERN + r")"
_PROVABLY_ZERO_COUNT_ITEM = r"P[0-3][=×xX](?:0|[1-9][0-9]*)"
_PROVABLY_ZERO_TOKEN_RE = re.compile(
    r"^unresolved_blockers=0"
    r"(?!.*P[01]\s*[=×xX]\s*[1-9])"
    r"(?:" + _PROVABLY_ZERO_SEPARATOR + r"+" + _PROVABLY_ZERO_COUNT_ITEM + r")*"
    r"(?:" + _PROVABLY_ZERO_SEPARATOR + r"*)$"
)


def _blocker_evidence_provably_zero(blocker_evidence, *, pre_whitelist=False):
    """FIX-291: True when an ``invalid`` blocker parse is provably zero.

    Every parsed canonical value must be 0 AND every invalid token must be a
    prose-attached zero — the whitelist shape
    (:data:`_PROVABLY_ZERO_TOKEN_RE`), or, with ``pre_whitelist=True``, the
    pre-whitelist shape (:data:`_LEGACY_PROVABLY_ZERO_TOKEN_RE`) for evidence
    dated before ``BLOCKER_WHITELIST_EFFECTIVE_DATE``. Anything else
    (nonzero value, ambiguous/non-numeric value, missing entirely) → False —
    the caller keeps the fail-closed FAIL.
    """
    if not isinstance(blocker_evidence, dict):
        return False
    if blocker_evidence.get("status") != "invalid":
        return False
    values = blocker_evidence.get("values") or []
    if any(int(v) != 0 for v in values):
        return False
    invalid_tokens = blocker_evidence.get("invalid_tokens") or []
    if not invalid_tokens:
        return False
    pattern = (_LEGACY_PROVABLY_ZERO_TOKEN_RE if pre_whitelist
               else _PROVABLY_ZERO_TOKEN_RE)
    return all(
        bool(pattern.match(str(tok))) for tok in invalid_tokens
    )


def _predates_blocker_whitelist(evidence_date):
    """FIX-559: True for evidence dated before the whitelist took effect.

    Such evidence keeps the 0.102.0 judgment — the rule change must not turn
    chains that are green today red. Undated or unparseable evidence is
    judged by the whitelist (fail-closed). Accepts a ``date`` — the review
    sequence's rounds already hold parsed dates — or a ``YYYY-MM-DD`` string
    (evidence-row and report dates).
    """
    if isinstance(evidence_date, str):
        evidence_date = _sources.parse_date(evidence_date)
    try:
        return (evidence_date is not None
                and evidence_date < BLOCKER_WHITELIST_EFFECTIVE_DATE)
    except TypeError:
        return False  # Not a comparable date: judged by the whitelist.


def _blocker_token_with_equals(token):
    """FIX-559: whitelist mode reads ``key: 0`` / ``key：0`` as ``key=0``.

    The colon and the whitespace after it are replaced with one ``=`` (no
    space after it), so a colon declaration is judged by the canonical
    equals spelling regardless of spacing before or after the colon
    (A §3.2). Only called when ``pre_whitelist`` is false — dated
    pre-whitelist evidence keeps the 0.102.0 reading, where a colon is not
    a separator.
    """
    return re.sub(
        r"^(unresolved_block(?:er)?s)[ \t]*[:：][ \t]*",
        r"\1=", token, count=1, flags=re.IGNORECASE)


def _parse_unresolved_blockers_fields(fields, *, pre_whitelist=False):
    """Parse structured ``unresolved_blockers=<count>`` tokens.

    Each item is treated as an independent table column or report line.  The
    parser deliberately does not infer blocker state from prose such as
    ``blocking finding``.  Duplicate equal values are accepted; malformed
    tokens or differing duplicate values are fail-closed.

    ``pre_whitelist=True`` restores the 0.102.0 value rule exactly (no
    whitespace-tail rule); the default applies the FIX-559 whitelist, where a
    bare zero followed by a non-whitelist annotation becomes an invalid token.

    FIX-278 G2 (L-B): legacy ``unresolved_blocks=`` keys are annotated in the
    result as ``legacy_keys`` + parsed ``legacy_values`` +
    ``legacy_invalid_tokens`` (never treated as valid canonical tokens) so the
    V5 rule can downgrade ONLY provably-zero old-format records to WARN
    without weakening the fail-closed default for current records (a legacy
    key carrying a nonzero/unparseable value stays a real blocker).
    """
    values = []
    invalid_tokens = []
    for raw_field in fields or []:
        field = str(raw_field or "")
        for key_match in _UNRESOLVED_BLOCKERS_KEY_RE.finditer(field):
            tail = field[key_match.end():]
            token = field[key_match.start():].strip()
            if not pre_whitelist:
                token = _blocker_token_with_equals(token)
            value_match = re.match(
                r"\s*[=:：]\s*([^\s,;|`*]+)" if not pre_whitelist
                else r"\s*=\s*([^\s,;|`*]+)",
                tail)
            if not value_match:
                invalid_tokens.append(token)
                continue
            raw_value = value_match.group(1)
            if not re.fullmatch(r"\d+", raw_value):
                # FIX-291 R1 (DESIGN-R0 P1-1): keep the FULL line remainder
                # (not just the captured value) — the value capture stops at
                # the first whitespace, so a spaced detail count
                # (``=0，P0 = 2``) would otherwise escape the provably-zero
                # proof window. Same convention as the no-value branch above.
                invalid_tokens.append(token)
                continue
            if (not pre_whitelist and int(raw_value) == 0
                    and tail[value_match.end():].strip()
                    and not _PROVABLY_ZERO_TOKEN_RE.match(token)):
                # FIX-559 (REL-108 S5): a bare zero followed by a spaced
                # annotation used to parse as the bare zero — the value
                # capture stops at the first whitespace, so ``=0 P1×1`` read
                # as a clean 0. Keep it valid ONLY when the whole token is
                # provably zero under the whitelist.
                invalid_tokens.append(token)
                continue
            values.append(int(raw_value))

    legacy_facts = _legacy_blocker_facts(fields or [])

    if invalid_tokens:
        return {
            "status": "invalid",
            "value": None,
            "values": values,
            "invalid_tokens": invalid_tokens,
            "legacy_keys": legacy_facts["keys"],
            "legacy_values": legacy_facts["values"],
            "legacy_invalid_tokens": legacy_facts["invalid"],
        }
    if not values:
        return {
            "status": "missing",
            "value": None,
            "values": [],
            "invalid_tokens": [],
            "legacy_keys": legacy_facts["keys"],
            "legacy_values": legacy_facts["values"],
            "legacy_invalid_tokens": legacy_facts["invalid"],
        }
    if len(set(values)) != 1:
        return {
            "status": "conflict",
            "value": None,
            "values": values,
            "invalid_tokens": [],
            "legacy_keys": legacy_facts["keys"],
            "legacy_values": legacy_facts["values"],
            "legacy_invalid_tokens": legacy_facts["invalid"],
        }
    return {
        "status": "valid",
        "value": values[0],
        "values": values,
        "invalid_tokens": [],
        "legacy_keys": legacy_facts["keys"],
        "legacy_values": legacy_facts["values"],
        "legacy_invalid_tokens": legacy_facts["invalid"],
    }


def _merge_missing_with_valid(missing_ev, other):
    """FIX-278 F-2 (DESIGN R0): merge a token-less (missing/legacy) side with
    a CANONICAL side — the canonical value always wins (fail-closed: a real
    ``unresolved_blockers=<n>`` token must never be discarded by a legacy
    ``unresolved_blocks=`` annotation from the other source). The legacy
    facts stay in the merged evidence (transparency for L-B detection), but
    they can never override ``status``/``value``.

    Returns a parser-shaped dict (never raises).
    """
    fields = []
    for value in other.get("values", []):
        fields.append("unresolved_blockers={0}".format(value))
    fields.extend(other.get("invalid_tokens", []))
    for value in missing_ev.get("legacy_values", []):
        fields.append("unresolved_blocks={0}".format(value))
    fields.extend(missing_ev.get("legacy_invalid_tokens", []))
    return _parse_unresolved_blockers_fields(fields)


def _merge_unresolved_blocker_evidence(left, right):
    """Merge blocker facts from duplicate evidence for the same round.

    FIX-278 F-2 (DESIGN R0) priority: ANY valid canonical token wins over a
    legacy-only (missing) side — duplicate evidence for the same round is the
    LIVE norm (evidence-log row + review-{id}-R{n}.md file both append an
    entry, one written with the canonical token, the other maybe with the old
    ``unresolved_blocks=`` spelling), so a one-sided return that dropped the
    canonical value masked real blockers (nonzero) and wrongly downgraded
    records that DID carry the machine token (0). Only when NEITHER side has a
    canonical token does the legacy annotation survive for L-B detection.
    """
    left = left or _parse_unresolved_blockers_fields([])
    right = right or _parse_unresolved_blockers_fields([])
    if left["status"] == "missing":
        if right["status"] == "missing":
            # Both token-less: keep the side carrying the legacy signature.
            if right.get("legacy_keys") or not left.get("legacy_keys"):
                return right
            return left
        return _merge_missing_with_valid(left, right)
    if right["status"] == "missing":
        return _merge_missing_with_valid(right, left)
    fields = [f"unresolved_blockers={value}" for value in left.get("values", [])]
    fields.extend(
        f"unresolved_blockers={value}" for value in right.get("values", [])
    )
    fields.extend(left.get("invalid_tokens", []))
    fields.extend(right.get("invalid_tokens", []))
    # FIX-278 G2 (L-B): retain legacy-format facts through the merge so a
    # duplicate-merge never loses the old-format signature or its value.
    for value in left.get("legacy_values", []):
        fields.append("unresolved_blocks={0}".format(value))
    for value in right.get("legacy_values", []):
        fields.append("unresolved_blocks={0}".format(value))
    fields.extend(left.get("legacy_invalid_tokens", []))
    fields.extend(right.get("legacy_invalid_tokens", []))
    return _parse_unresolved_blockers_fields(fields)


def _entry_unresolved_blocker_evidence(entry):
    """Normalize fixture/live-entry blocker evidence into parser output."""
    evidence = entry.get("blocker_evidence")
    if isinstance(evidence, dict) and "status" in evidence:
        return evidence
    if "unresolved_blockers_fields" in entry:
        return _parse_unresolved_blockers_fields(
            entry.get("unresolved_blockers_fields")
        )
    if "unresolved_blockers" not in entry:
        return _parse_unresolved_blockers_fields([])
    raw = entry.get("unresolved_blockers")
    values = raw if isinstance(raw, (list, tuple)) else [raw]
    return _parse_unresolved_blockers_fields(
        [f"unresolved_blockers={value}" for value in values]
    )


def _normalize_review_round(raw_id):
    """Return (task_id, round) tuple for a REVIEW-{id}[-R{n}] identifier.

    Bare REVIEW-{id} → (id, 0). REVIEW-{id}-R{n} → (id, n).
    Returns (None, None) if the id does not match the canonical shape.
    """
    if not raw_id:
        return (None, None)
    m = _REVIEW_ID_RE.match(raw_id.strip())
    if not m:
        return (None, None)
    task_id = m.group(1)
    round_str = m.group(2)
    round_n = int(round_str) if round_str is not None else 0
    return (task_id, round_n)


# ── FIX-392 (DEC-242③): Check 30 V3 composite round key ────────────────────
# One task can run MULTIPLE review chains (design / release / code
# half-plane chains). The evidence protocol (M7.4 step 4.6 C6/C7) keys
# REVIEW rows by task + global round only, so a second chain's rounds land
# on inflated global numbers (REL-086③: the release half-plane chain's
# chain-local R0/R2 reports were recorded as global R3/R4 — "global
# R4 > fuse 3" was a keying artifact, not a substantive fuse breach).
# FIX-392 adds a READ-SIDE chain attribution so V3 — the only chain-
# sensitive rule — judges chain-local rounds. The write side is untouched:
# review-record keeps writing task+round rows and the 9-cell row contract is
# unchanged; the chain is derived from the chain-named canonical report
# reference every machine record already carries.
_CANONICAL_REVIEW_CHAIN = "canonical"

# Chain-named canonical report reference: review-{task}-{CHAIN}[-R{n}].md.
# Exclusions (NOT chain-scoped — these key by the GLOBAL round):
#   review-{task}-R{n}.md          canonical machine mirror (round-keyed)
#   review-{task}-R{n}-{slug}.md   FIX-314 namespaced reviewer mirror
# i.e. a path whose segment after the task starts with R<n> is round-keyed,
# never a chain. Chain slugs are FULLY UPPERCASE by naming convention
# (DESIGN / RELEASE / CODE-M3 / RELEASE-M3 / CANDIDATE-DESIGN / M3-DESIGN);
# lowercase tails are reviewer slugs. The lookbehind keeps e.g.
# "preview-..." from matching as a review- reference.
_REVIEW_CHAIN_REPORT_ROUND_RE = re.compile(
    r"(?<![A-Za-z0-9-])review-([A-Z]+-\d+)-(.+?)-R(\d+)\.md")
_REVIEW_CHAIN_REPORT_BARE_RE = re.compile(
    r"(?<![A-Za-z0-9-])review-([A-Z]+-\d+)-([^.]+)\.md")
_REVIEW_CHAIN_SLUG_RE = re.compile(r"^[A-Z0-9]+(?:-[A-Z0-9]+)*$")
_REVIEW_CHAIN_ROUND_TAIL_RE = re.compile(r"^R\d+")


def _review_chain_attribution(task_id, text):
    """FIX-392: derive (chain, chain_round) from chain-named report refs.

    Scans ``text`` (an evidence row or a review-record file body) for
    ``review-{task}-{CHAIN}[-R{n}].md`` references of THIS task and returns
    the first valid attribution ``(chain_slug, chain_round)`` — chain_round
    is 0 for the bare (round-less) report name, mirroring the C6 convention
    (bare = R0). Returns ``(None, None)`` when nothing qualifies: the caller
    then files the record under the canonical chain, which reproduces the
    task-global judgment exactly (zero-drift backward compatibility).

    Conservative by construction: a different task's reference, a lowercase
    slug (reviewer namespace), or a round-keyed name never attributes a
    chain — an unattributable record must not silently change the fuse
    domain.
    """
    if not task_id or not text:
        return (None, None)
    text = str(text)
    for regex, has_round in ((_REVIEW_CHAIN_REPORT_ROUND_RE, True),
                             (_REVIEW_CHAIN_REPORT_BARE_RE, False)):
        for m in regex.finditer(text):
            if m.group(1) != task_id:
                continue
            slug = m.group(2)
            if not _REVIEW_CHAIN_SLUG_RE.match(slug):
                continue
            if _REVIEW_CHAIN_ROUND_TAIL_RE.match(slug):
                continue
            return (slug, int(m.group(3)) if has_round else 0)
    return (None, None)


def _chain_fuse_segments(chain_rounds):
    """FIX-392: split a chain's rounds into V3-judged escalation segments.

    M7.4 step 4.6: ``BLOCKED`` is a chain-closing terminal (✗ → escalation).
    Rounds recorded AFTER a BLOCKED round therefore cannot belong to the
    closed engagement — they are a post-escalation re-engagement and restart
    the round count (REL-080 shape: escalation fired at R3, the approved
    re-review must not re-report the already-honored fuse). Returns
    ``[(segment_max_local_round, terminal_conclusion), ...]`` — one entry
    per segment, in chain order. A chain without a BLOCKED round yields a
    single segment whose local rounds equal its recorded rounds (zero drift
    from the pre-FIX-392 task-global judgment).
    """
    segments = []
    base = 0
    max_local = None
    terminal = None
    for rnd in sorted(chain_rounds):
        conclusion = chain_rounds[rnd]
        local = rnd - base
        if max_local is None or local > max_local:
            max_local = local
            terminal = conclusion
        if conclusion == "BLOCKED":
            segments.append((max_local, terminal))
            base = rnd + 1
            max_local = None
            terminal = None
    if max_local is not None:
        segments.append((max_local, terminal))
    return segments


_SOURCE_FORMAT_RANK = {"machine": 2, "machine_format": 2, "historical": 1}


def _merge_review_observation(existing, raw_id, conclusion, parsed_date,
                              source_format, terminal_conclusions):
    """Merge a duplicate observation into a round/line summary (FIX-686).

    Shared by the task-global ``rounds`` table and the per-line
    ``marked_lines`` view: keep the most-terminal conclusion (terminal
    outranks non-terminal), the latest evidence date, and the
    highest-provenance source format.
    """
    if existing is None:
        return {"id": raw_id, "conclusion": conclusion,
                "date": parsed_date, "source_format": source_format}
    if _SOURCE_FORMAT_RANK.get(source_format, 0) > _SOURCE_FORMAT_RANK.get(
            existing.get("source_format") or "unknown", 0):
        existing["source_format"] = source_format
    if parsed_date is not None and (
            existing.get("date") is None or parsed_date > existing["date"]):
        existing["date"] = parsed_date
    if (existing.get("conclusion") not in terminal_conclusions
            and conclusion in terminal_conclusions):
        existing["id"] = raw_id
        existing["conclusion"] = conclusion
    return existing


def _build_review_sequence(review_entries, legacy_files=None):
    """Build per-task_id ordered review sequences from raw entry dicts.

    review_entries: iterable of dicts with at least {"id", "task_ref",
      "conclusion"}. id may be REVIEW-{id} or REVIEW-{id}-R{n}. An optional
      "date" field (ISO YYYY-MM-DD) records the evidence-row date so the V2
      historical-naming exemption (FIX-174 R1 P0-2) can tell pre-FIX-173
      residue from a real round-continuity breach. An optional
      "source_format" field ("machine" | "historical" | "machine_format",
      FIX-291 / FIX-281①) records the FILE provenance classification from
      the live scan so Check 30's historical-shape gates can fire.
    legacy_files: iterable of dicts {"file": "review-{id}-v*.md", "task_ref"}.
      These are tagged UNKNOWN (no round inference, P1-c backward compat).

    Returns dict: task_id -> {
        "rounds": {round_int: {"id":..., "conclusion":...}},
        "max_round": int,
        "has_unknown_legacy": bool,
        "naming_migrated": bool,   # FIX-174 R1 (P0-2): mixes bare REVIEW-{id}
                                   # (round 0) with R{n}-numbered rounds (n>=2)
        "min_evidence_date": date|None,
    }

    Each round dict also carries a "date" field (FIX-233 R1 P1-1): the latest
    evidence date observed for that round. The V1/V5 historical exemption
    judges the TERMINAL round's date, not the chain-wide min_evidence_date
    (which remains the predicate for the V2 naming-residue exemption).

    Duplicate-round merges rank source_format (FIX-291): machine /
    machine_format outrank historical, which outranks unknown — a
    current-format contribution to a round always breaks the provably-
    historical classification (conservative: the historical downgrade only
    survives when EVERY contribution to the round is historical-shaped).

    FIX-392: each sequence additionally carries a ``chains`` view keyed by
    the composite round key (task → chain → round): entry["chain"] /
    entry["chain_round"] (read-side derivation — see
    ``_review_chain_attribution``) file each round under its review chain;
    unattributed rounds fall under the canonical chain, which reproduces the
    task-global judgment exactly. V3 (the only chain-sensitive rule)
    consumes this view; every other rule keeps reading the task-global
    ``rounds`` table, so the composite key changes nothing else.

    FIX-686: entries carrying ``line_kind="record_only"`` and a non-empty
    ``line_reviewer_slug`` additionally build ``marked_lines[SLUG][round]``
    with the same most-terminal/latest-date merge (consumed by the Check 30
    per-line V6 branch when a task has at least two marked lines).
    """
    _parse_iso_date = _sources.parse_date
    sequences = {}
    for entry in review_entries or []:
        raw_id = entry.get("id", "")
        task_ref = entry.get("task_ref", "")
        raw_conclusion = str(entry.get("conclusion", "")).strip().upper()
        conclusion = _normalize_review_conclusion(raw_conclusion) or raw_conclusion or "UNKNOWN"
        blocker_evidence = _entry_unresolved_blocker_evidence(entry)
        entry_date = entry.get("date")
        parsed_date = None
        if entry_date:
            parsed = _parse_iso_date(entry_date) if isinstance(entry_date, str) else entry_date
            if parsed is not None:
                parsed_date = parsed
        source_format = str(entry.get("source_format") or "unknown")
        line_slug = None
        if entry.get("line_kind") == RECORD_ONLY_LINE_KIND:
            raw_line_slug = entry.get("line_reviewer_slug")
            if isinstance(raw_line_slug, str) and raw_line_slug.strip():
                line_slug = raw_line_slug.strip().upper()
        if "registered_round" in entry:
            task_id, round_n = task_ref, entry["registered_round"]
        else:
            task_id, round_n = _normalize_review_round(raw_id)
        if task_id is None:
            # Unparseable id — fall back to task_ref if present, round unknown.
            if not task_ref:
                continue
            seq = sequences.setdefault(task_ref, {"rounds": {}, "max_round": -1,
                                                  "has_unknown_legacy": True,
                                                  "naming_migrated": False,
                                                  "min_evidence_date": None,
                                                  "channels": set(),
                                                  "chains": {}})
            seq["has_unknown_legacy"] = True
            continue
        seq = sequences.setdefault(task_id, {"rounds": {}, "max_round": -1,
                                             "has_unknown_legacy": False,
                                             "naming_migrated": False,
                                             "min_evidence_date": None,
                                             "channels": set(),
                                             "chains": {}})
        # FIX-413: chain-level channel census (hot row / cold archived row /
        # live report file). A sequence whose channels == {"cold"} has NO
        # live-surface contribution at all — consumed by the V1 re-spawn
        # historical downgrade. Fixture-path entries carry no channel and
        # therefore never classify as cold-only (test isolation preserved).
        seq["channels"].add(str(entry.get("channel") or "unknown"))
        # FIX-392: chain attribution. An explicit entry field wins (fixture
        # path); otherwise the collector pre-derived it the same way. No
        # attribution → canonical chain → task-global judgment (unchanged).
        entry_chain = entry.get("chain")
        if entry_chain is None:
            chain_key, chain_round = _CANONICAL_REVIEW_CHAIN, round_n
        else:
            chain_key = str(entry_chain)
            raw_chain_round = entry.get("chain_round")
            chain_round = (round_n if raw_chain_round is None
                           else int(raw_chain_round))
        chain_seq = seq["chains"].setdefault(
            chain_key, {"rounds": {}, "max_round": -1})
        existing_chain_c = chain_seq["rounds"].get(chain_round)
        if existing_chain_c is None or (
                existing_chain_c not in _REVIEW_TERMINAL_CONCLUSIONS
                and conclusion in _REVIEW_TERMINAL_CONCLUSIONS):
            chain_seq["rounds"][chain_round] = conclusion
        if chain_round > chain_seq["max_round"]:
            chain_seq["max_round"] = chain_round
        if round_n in seq["rounds"]:
            # Duplicate round — keep the most-terminal conclusion; merge rank
            # (machine/machine_format > historical > unknown, FIX-291) and the
            # LATEST date (FIX-233 R1 P1-1) are shared with marked_lines.
            existing_round = seq["rounds"][round_n]
            existing = existing_round["conclusion"]
            existing_round["blocker_evidence"] = (
                _merge_unresolved_blocker_evidence(
                    existing_round.get("blocker_evidence"),
                    blocker_evidence,
                )
            )
            _merge_review_observation(
                existing_round, raw_id, conclusion, parsed_date,
                source_format, _REVIEW_TERMINAL_CONCLUSIONS)
            if (existing not in _REVIEW_TERMINAL_CONCLUSIONS
                    and conclusion in _REVIEW_TERMINAL_CONCLUSIONS):
                m = _REVIEW_ID_RE.match(raw_id)
                existing_round["round_explicit"] = bool(
                    m and m.group(2) is not None)
        else:
            m = _REVIEW_ID_RE.match(raw_id)
            round_explicit = bool(m and m.group(2) is not None)
            seq["rounds"][round_n] = {"id": raw_id, "conclusion": conclusion,
                                      "blocker_evidence": blocker_evidence,
                                      "round_explicit": round_explicit,
                                      "date": parsed_date,
                                      "source_format": source_format,
                                      "chain": chain_key,
                                      "chain_round": chain_round}
        seq["max_round"] = max(seq["max_round"], round_n)
        if line_slug is not None:
            line_rounds = (seq.setdefault("marked_lines", {})
                           .setdefault(line_slug, {}))
            line_rounds[round_n] = _merge_review_observation(
                line_rounds.get(round_n), raw_id, conclusion, parsed_date,
                source_format, _REVIEW_TERMINAL_CONCLUSIONS)
        # Track naming migration + earliest evidence date for the V2 historical
        # exemption (FIX-174 R1 P0-2). A round-0 entry is "bare" when its id
        # carried no explicit -R{n} suffix (the pre-FIX-173 convention).
        if parsed_date is not None:
            cur = seq["min_evidence_date"]
            if cur is None or parsed_date < cur:
                seq["min_evidence_date"] = parsed_date

    # naming_migrated: the sequence mixes a bare round-0 entry with at least
    # one R{n}-numbered round (n >= 2). That signature only arises when review
    # evidence straddles the FIX-173 naming normalization boundary.
    for seq in sequences.values():
        rounds = seq["rounds"]
        if 0 in rounds and any(r >= 2 for r in rounds):
            bare_r0 = not rounds[0].get("round_explicit", False)
            if bare_r0:
                seq["naming_migrated"] = True

    for lf in legacy_files or []:
        task_ref = lf.get("task_ref", "")
        if not task_ref:
            continue
        seq = sequences.setdefault(task_ref, {"rounds": {}, "max_round": -1,
                                              "has_unknown_legacy": False,
                                              "naming_migrated": False,
                                              "min_evidence_date": None,
                                              "channels": set(),
                                              "chains": {}})
        seq["has_unknown_legacy"] = True

    return sequences


# FIX-357: Check 30's four terminal exemption gates (V2 L-A leading-gap,
# V2 historical-shape, V5 legacy-key, V5 historical-shape) all fire on
# ``task_id in closed`` — but ``closed`` merges TWO causal sources with
# different stories, and pre-FIX-357 exemption rows used one shared wording
# for both, so a reader could not tell 「任务已归档故豁免」 from
# 「活体行终态恢复故豁免」:
#   · "archive" — the id entered ``closed`` ONLY through the archive Task
#     index (FIX-355: closed = completed ∪ (archived − live_active),
#     DEC-214②): the tracker row is gone; the archive terminal row IS the
#     closure evidence.
#   · "live" — the live plan-tracker row itself asserts the terminal state
#     (the id is in ``completed``); the EVD-892 in-case registered recovery,
#     not the archive, is the closure evidence. Every fail-safe path that
#     collapses ``closed`` back to ``completed`` (fixture path, fragile
#     tracker, unreadable index) classifies "live" by construction — the
#     archive contributed nothing there, so no row can ever claim an archive
#     basis it does not have.
# Pure OUTPUT split: exemption eligibility (set derivation, gate structure,
# V1~V5 verdicts) is untouched — only the disclosure wording branches.
_TERMINAL_EXEMPTION_SOURCE_CLAUSE = {
    "archive": (
        "closure basis: archived task — archive Task index terminal row "
        "(DEC-214②)"),
    "live": (
        "closure basis: live plan-tracker terminal row (EVD-892)"),
}


def _terminal_exemption_source(task_id, closed, completed):
    """FIX-357: classify WHICH causal source put a task into ``closed``.

    ``closed`` ⊇ ``completed`` holds on every path that builds these sets
    (the archive side only ever adds ids), so membership in ``completed``
    decides: an id in the merged gate set but NOT in the live completed set
    came in through the archive index → "archive"; anything else — including
    an id in neither set, which can never reach an exemption gate — takes the
    fail-safe "live" default (live-row basis, the pre-FIX-355 semantic).
    """
    if task_id in closed and task_id not in completed:
        return "archive"
    return "live"


def _terminal_exemption_cause_clause(task_id, closed, completed):
    """FIX-357: the single unit-testable source→wording template mapping.

    Exemption rows embed the returned clause in their ``reason``; ALL
    branching between the two causal templates lives here, so judgment
    logic stays wording-free and the wording stays judgment-free.
    """
    return _TERMINAL_EXEMPTION_SOURCE_CLAUSE[
        _terminal_exemption_source(task_id, closed, completed)]


def _group_fuse_entries(entries):
    """Group raw review entries by task for the fuse face."""
    grouped = {}
    for entry in entries or []:
        grouped.setdefault(str(entry.get("task_ref") or ""), []).append(entry)
    return grouped


def _run_review_fuse(entries_by_task):
    """FIX-690: evaluate the review-segment counting face (checks/review_fuse).

    The limit comes from the registry ``review_segment_fuse.max_rework_rounds``
    (fallback 3 with a warning, P9); ``loop_fuses`` is never consulted.  The
    escalation judgment (V3/V3E) is retired — the face supplies only the
    segment counts and the V6 view.  The view now INCLUDES the at-limit
    round (the old V3 no longer reports it), so a line whose best-effort
    trigger hook left no marker is still seen by V6; V6 stands down only
    when a valid path exit exists.
    """
    _review_fuse = _review_fuse_module()
    limit, reg_warns = _review_fuse.load_segment_fuse_limit()
    fuse = _review_fuse.evaluate_fuse(entries_by_task, max_rounds=limit)
    for text in reg_warns:
        fuse.warnings.append({
            "rule": "CFG", "task_id": "",
            "reason": "[WARN] " + text})
    return fuse


# ── FIX-690 §3.9 — Check 30 V7: the review-limit path face ─────────────────
#
# V7a-V7d replace the retired V3/V3E escalation judgment.  After a limit
# round (the M+1th NEEDS_CHANGE of its path window, or a BLOCKED round
# without ``awaiting_user``) the workflow records ITS OWN exit — the next
# review, a valid line path record, or a parked line with a handoff.  It
# never asks the user; every message names the record the workflow has to
# add.  Inputs: the goal-bridge line state (``line_paths`` /
# ``line_path_history`` / ``line_pending`` / ``line_parked``), the
# task-level ``换路径`` / ``换路径-停放`` evidence rows, and the review
# ledger.  Rounds are attributed by K1's single rule through
# ``review_fuse.line_path_window`` / ``line_review_rounds``.  No goal
# artifact and no task-level row means no review line: V7 stays silent
# (design §3.9).  No failure condition is time-based.

_PATH_SWITCH_MARKER = "path-switch evidence:"
_PATH_EVD_TYPES = ("换路径", "换路径-停放")
_DEC_EVD_TOKEN_RE = re.compile(r"\b(?:DEC|EVD)-\d+\b")
_V7_ADVICE = ("不问用户，出路由工作流自己补记录（登记路径记录或按线停放并"
              "写交接）")

# FIX-741 — disposition of the seven known boundaries published with 0.103.4
# (CHANGELOG FIX-690 upgrade notes / signoff 0.103.4):
#
# 1. Parked re-entry check narrower than the registration entry.
#    TIGHTENED: V7d now verifies every newly cited DEC/EVD through the SAME
#    shared verifiers the entry uses — ``goal_bridge.verify_user_decision``
#    for DEC (existence, single row, leading 用户 decider, AND content naming
#    this goal/task or a continue/续跑/恢复 direction) and
#    ``GovernanceDataSource.find_row`` for EVD (hot + archived, strict id
#    cell); a batch with any invalid new id fails, matching the entry's
#    ``_referenced_new_information``.  ACCEPTED residual: V7d only audits a
#    re-entry record still present in ``line_paths`` and a park/switch pair
#    still in ``transition_history``; a segment archived by a later pass or
#    pruned from history is skipped (the registration entry was the
#    write-time gate, and a passed line has already exited its segment).
#    ``trigger_id``/``trigger_review`` binding to the parked handoff and
#    ``path_id`` uniqueness remain entry-only checks; V7b still validates
#    record fields and idea dedupe.
# 2. Ordering depends on transition_history and local timezone.
#    TIGHTENED: naive timestamps are interpreted with event-date local rules
#    (``goal_bridge._goal_local_naive_instants``) rather than the read-time
#    host offset; ambiguous DST folds and nonexistent gap times fail closed
#    (``_review_timestamp`` returns None → ordering is not provable → no
#    between-park violation is reported).  ACCEPTED residual: ordering still
#    needs the park/switch entries to remain in ``transition_history``
#    (bounded to the last 100 entries) and a parseable ledger timestamp;
#    cross-host naive historical timestamps do not carry the original
#    producer timezone.
# 3. Any unreadable goal artifact reports a global error.
#    TIGHTENED: an artifact whose parsed ``task_ref`` is known now reports
#    that task id (so release scope can filter it like any other finding).
#    ACCEPTED residual: unparseable or unattributed damage cannot be mapped
#    to a task and still reports an explicit global ERROR with task_id ""
#    (fail-closed「没有结论」, never silently skipped).
# 4. New information does not verify prose.
#    TIGHTENED: DEC rows now pass the entry's content-scope rule (goal/task
#    named or explicit continue direction).  ACCEPTED residual: the prose of
#    a cited EVD row is not semantically judged — row-id existence in hot or
#    archived evidence is the mechanical boundary; a coordinator-written
#    evidence row can unpark the line (the coordinator is the trusted
#    governance recorder; relevance judgment is outside a deterministic
#    check).
# 5. Goal-line and task-level parking timings differ.
#    TIGHTENED: task-level V7d now demands the parking row as soon as the
#    third counted switch row exists and the current segment has reached a
#    limit (``full.latest_limit``), matching the K5 writer that appends the
#    ``换路径-停放`` row in the SAME write as the third path row.  A legal
#    re-entry (parking row + new-information path row) has already recorded
#    its park since the first counted row, so it keeps the normal
#    new-limit window.  ACCEPTED residual: goal-level keeps the bridge's
#    timing — three accepted switches are legal until the new path reaches a
#    limit again (or the fourth registration is refused); V7d therefore
#    demands a park only in that at-limit state.
# 6. One task with multiple running goals could report a gap twice.
#    TIGHTENED: identical V7 violations (rule, task_id, reason) are
#    deduplicated by ``_dedupe_v7_violations``; distinct lines/findings are
#    preserved.
# 7. A BLOCKED goal without a handoff ending in a BLOCKED review round had
#    no rule.  ACCEPTED: V7 judges only RUNNING goals — the limit hook writes
#    markers only for RUNNING goals, and a BLOCKED goal is stopped until an
#    authorized resume returns it to RUNNING (when V7 judges again).  Target
#    handoff belongs to PARKED, not BLOCKED; there is no missing-handoff
#    contract to enforce for a stopped goal.  Detection boundary:
#    non-RUNNING artifacts (PARKED/DRAINING/CHECKPOINTED/BLOCKED) are out of
#    V7 scope.


def _goal_bridge_module():
    """FIX-690 K2 reads the goal bridge, never writes it."""
    import goal_bridge as module
    return module


def _validate_line_path_state(path_state):
    """N-6: the V7 face's consumer-side shape check.

    A ``path_state`` that is not an object, a line collection that is not a
    mapping, a marker that is not an object or a non-integer
    ``line_switch_index`` value cannot be judged — the artifact is reported
    as unreadable (ERROR, no conclusion) instead of being silently treated
    as "no lines" or raising out of the check.

    FIX-723: this is NOT the schema gate.  Every artifact also passes the
    shared declarative ``goal_bridge._goal_artifact_shape_problem`` check
    used by the load boundary (see ``_goal_line_artifacts``); this function
    only keeps Check 30's consumer-specific compatibility rules for the
    schema's consumer-validated ``line_pending`` subtree and its historical
    error wording.
    """
    if not isinstance(path_state, dict):
        raise ValueError("path_state is not an object")
    for key in ("line_paths", "line_path_history", "line_pending",
                "line_parked", "line_switch_index"):
        value = path_state.get(key)
        if value is not None and not isinstance(value, dict):
            raise ValueError("invalid {0} collection".format(key))
    for line_key, records in (path_state.get("line_paths") or {}).items():
        if not isinstance(line_key, str) or not isinstance(records, list):
            raise ValueError("invalid line_paths entry")
        for record in records:
            if not isinstance(record, dict):
                raise ValueError("invalid line path record")
    for key in ("line_pending", "line_parked",
                "line_path_history"):
        for line_key, entry in (path_state.get(key) or {}).items():
            if not isinstance(line_key, str):
                raise ValueError("invalid {0} key".format(key))
            if key == "line_path_history":
                if not isinstance(entry, list) \
                        or any(not isinstance(item, dict) for item in entry):
                    raise ValueError("invalid line_path_history entry")
            elif not isinstance(entry, dict):
                raise ValueError("invalid {0} marker".format(key))
    for line_key, value in (path_state.get("line_switch_index") or {}).items():
        if not isinstance(line_key, str) or type(value) is not int or value < 0:
            raise ValueError("invalid line switch index")


def _goal_line_artifacts(state_dir):
    """Read every ``goal-bridge/*.json`` artifact; unreadable ones too.

    Each unreadable entry is ``(path, exc, task_ref)``: ``task_ref`` is the
    artifact's task when the JSON object parsed and named one, otherwise
    ``""``.  A path-state validation failure keeps the attribution already
    read from the object (MG1-F2) so scope can filter out-of-scope damage.

    FIX-723: after Check 30's consumer-side compatibility check every raw
    artifact also passes the shared declarative schema gate
    (``goal_bridge._goal_artifact_shape_problem``) that the load boundary
    uses, so a field the bridge could never load is reported as unreadable
    with its schema field location instead of being judged as if it were a
    valid artifact.
    """
    base = Path(state_dir)
    artifacts, unreadable = [], []
    if not base.is_dir():
        return artifacts, unreadable
    gb = _goal_bridge_module()
    for path in sorted(base.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            unreadable.append((path, exc, ""))
            continue
        if not isinstance(data, dict):
            unreadable.append((path, "not a JSON object", ""))
            continue
        raw_ref = data.get("task_ref")
        task_ref = raw_ref.strip() if isinstance(raw_ref, str) else ""
        raw_path_state = data.get("path_state")
        path_state = raw_path_state if raw_path_state is not None else {}
        try:
            _validate_line_path_state(path_state)
        except ValueError as exc:
            unreadable.append((path, exc, task_ref))
            continue
        shape_error = gb._goal_artifact_shape_error(data, str(path))
        if shape_error is not None:
            unreadable.append((
                path,
                str(shape_error.get("detail") or
                    "goal artifact shape invalid"),
                task_ref))
            continue
        data["path_state"] = path_state
        artifacts.append((path, data))
    return artifacts, unreadable


def _row_marker_text(row):
    """The two cells a task-level marker may live in (K5 口径（1）).

    K5 writes the machine segment at the END of the evidence row's 事实依据
    (basis) cell; the design §3.8 text names the description cell.  Both
    are read, basis first (the real writer wins), description second (the
    compatibility position).
    """
    return (str(row.get("basis") or ""), str(row.get("description") or ""))


def _row_text(row):
    """Both marker-bearing cells of one task-level row, joined."""
    return " ".join(_row_marker_text(row))


def _task_level_path_rows(governance_dir):
    """Task-level ``换路径`` / ``换路径-停放`` evidence rows, by task.

    Ten-column evidence rows: id | task | type | description | basis |
    artifacts | actor | date | gate | conclusion.  Both the description and
    the basis cell are kept: K5 writes the machine marker at the end of the
    basis cell, the design's older position is the description cell — V7
    reads basis first, then description (must fix 3 / K5 口径（1）).  The hot
    log carries the live task-level line; an archived line is outside the
    current window (the archive-wide guard reader is K5's scope).
    """
    path = Path(governance_dir) / "evidence-log.md"
    rows = {}
    if not path.is_file():
        return rows, None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return rows, "evidence-log.md unreadable: {0}".format(exc)
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("| EVD-"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) < 8 or cells[2] not in _PATH_EVD_TYPES:
            continue
        description = cells[3]
        basis = cells[4] if len(cells) > 4 else ""
        body_issues = []
        if "materials/" in description or "materials/" in basis:
            try:
                import evidence_body
                resolved = evidence_body.resolve_row_fields(
                    description, basis, governance_dir)
                description = resolved["description"]
                basis = resolved["fact_basis"]
                body_issues = resolved["issues"]
            except ImportError:
                pass
        row = {"id": cells[0], "task": cells[1], "type": cells[2],
               "description": description,
               "basis": basis,
               "date": cells[7]}
        if body_issues:
            row["body_issues"] = body_issues
        if cells[2] == "换路径":
            # ``line=goal=<goal_id>`` rows belong to a goal line (read from
            # the artifact); only ``line=record_only`` rows are the
            # task-level line (design §3.8).  A row with no marker stays in
            # the task-level set so V7b can report the missing marker.
            fields, _problems = _parse_switch_marker(*_row_marker_text(row))
            if fields is not None and str(fields.get("line") or "").startswith(
                    "goal="):
                continue
        rows.setdefault(cells[1], []).append(row)
    return rows, None


def _all_task_level_path_tasks(governance_dir):
    """Tasks that carry any task-level path row (cold archive included)."""
    from governance_archive_data import GovernanceDataSource
    try:
        data = GovernanceDataSource(Path(governance_dir)).get_all_family_rows(
            "EVD")
    except (OSError, ValueError, UnicodeError):
        return set()
    tasks = set()
    for item in data or ():
        line = item.get("line") or ""
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 3 or cells[2] not in _PATH_EVD_TYPES:
            continue
        if cells[2] == "换路径":
            try:
                from goal_bridge import parse_path_switch_marker
                marker = parse_path_switch_marker(line)
            except ImportError:
                marker = None
            if marker is not None and str(
                    marker.get("line") or "").startswith("goal="):
                continue
        if cells[1]:
            tasks.add(cells[1])
    return tasks


def _parse_switch_marker(*texts):
    """Parse one task-level row's ``path-switch evidence:`` marker tail.

    ``texts`` are searched in order (basis first, description second) —
    one marker per row is expected; the first occurrence wins.  KI1 item 4
    (K5 review M-1): the field segment is parsed by the ONE parser the
    writer also uses, ``goal_bridge.parse_path_switch_marker``; its regex
    stops at K5's 「（机器写入：」 tail and keeps a semicolon inside
    ``unresolved_findings`` intact.  The local semicolon splitter and its
    machine-tail constant are gone.  When the bridge is not importable the
    row cannot prove a valid marker (fail-closed: same "missing marker"
    problem as a row without one).
    """
    for text in texts:
        if _PATH_SWITCH_MARKER in str(text or ""):
            break
    else:
        return None, ["missing machine marker (path-switch evidence: ...)"]
    try:
        from goal_bridge import parse_path_switch_marker as shared
    except ImportError:  # pre-K5 bridge: no second parser to fall back to
        shared = None
    fields = shared(text) if shared is not None else None
    if fields is None:
        return None, ["missing machine marker (path-switch evidence: ...)"]
    problems = []
    for key in ("trigger_id", "trigger_review", "switch_type", "line",
                "unresolved_findings"):
        if not fields.get(key):
            problems.append("marker field {0} missing".format(key))
    if fields.get("line") not in (None, "", "record_only") \
            and not str(fields.get("line")).startswith("goal="):
        problems.append("marker line must be record_only or goal=<goal_id>")
    return fields, problems


def _iso_day(value):
    text = str(value or "").strip()[:10]
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _review_timestamp(value):
    """Parse a ledger or artifact timestamp into an aware UTC datetime.

    FIX-741 boundary 2: the authority ledger writes timezone-aware ISO
    timestamps; ``goal_bridge`` writes local wall-clock time without an
    offset.  A naive value is read with the host's local timezone rules AT
    THE EVENT'S OWN DATE (``goal_bridge._goal_local_naive_instants``), never
    with the read-time offset.  A DST fold (two candidate instants) or a
    spring-forward gap (no instant) cannot prove ordering and fails closed
    as ``None``; callers treat that as "not provable" (no between-park
    violation).  Cross-host naive historical values do not carry the
    original producer timezone — accepted boundary.
    """
    from datetime import timezone
    parsed = _goal_bridge_module().goal_parse_time(str(value or "").strip())
    if parsed is None:
        return None
    if parsed.tzinfo is not None:
        return parsed.astimezone(timezone.utc)
    instants = _goal_bridge_module()._goal_local_naive_instants(parsed)
    if len(instants) != 1:
        return None
    return instants[0]


def _path_record_historical(record):
    """Design §2.1: records before the effective day are disclose-only.

    ``PATH_RECORD_EFFECTIVE_DATE is None`` (the pre-freeze value) makes
    every existing record historical — V7b never fails on missing fields
    before the release day is filled in.
    """
    effective = _review_fuse_module().PATH_RECORD_EFFECTIVE_DATE
    if effective is None:
        return True
    if not isinstance(record, dict):
        return False
    day = _iso_day(record.get("recorded_at"))
    return day is not None and day < effective


def _line_path_record_problems(governance_dir, task, gate, record,
                               earlier_records):
    """V7b field problems for one current line path record ([] = valid)."""
    gb = _goal_bridge_module()
    problems = []
    if not str(record.get("trigger_id") or "").strip():
        problems.append("trigger_id missing")
    trigger_review = str(record.get("trigger_review") or "").strip()
    parsed = gb._review_round_number(trigger_review)
    if not trigger_review:
        problems.append("trigger_review missing")
    else:
        try:
            window = _review_fuse_module().line_path_window(
                task, gate, governance_dir=governance_dir,
                line_paths=list(earlier_records),
                before_round=(parsed + 1) if parsed is not None else None)
        except (OSError, ValueError) as exc:
            return ["review ledger unreadable: {0}".format(exc)]
        if not window.get("ok"):
            return ["review ledger no conclusion: {0}".format(
                window.get("detail", ""))]
        limit = window.get("latest_limit") or {}
        limit_round = limit.get("round")
        # N-4: match the id OR the round number — K1's entry
        # (``_verify_line_limit_round``) accepts either, so a reviewer-
        # suffixed receipt id (``REVIEW-T-R3-REVIEWER-B``) is the same
        # limit round as the marker's ``REVIEW-T-R3``.
        if parsed is None or not (
                str(limit.get("review_id") or "") == trigger_review
                or (type(limit_round) is int and limit_round == parsed)):
            problems.append(
                "trigger_review {0!r} does not name this line's limit round"
                .format(trigger_review))
    switch_type = str(record.get("switch_type") or "").strip()
    if switch_type not in [item["id"] for item in gb.SWITCH_MENU]:
        problems.append("switch_type {0!r} is not in the switch menu"
                        .format(switch_type))
    idea = str(record.get("idea") or "").strip()
    if not idea:
        problems.append("idea missing")
    _text, unresolved_problem = gb._validate_unresolved_findings(
        record.get("unresolved_findings"), idea)
    if unresolved_problem:
        problems.append(unresolved_problem)
    if idea:
        normalized = gb._normalized_idea(idea)
        if any(gb._normalized_idea(item.get("idea")) == normalized
               for item in earlier_records if isinstance(item, dict)):
            problems.append("idea repeats an already tried path on this line")
    return problems


def _first_review_after(governance_dir, task, gate, trigger_review):
    """V7c: did a review round follow the declared switch? (ok, detail)."""
    gb = _goal_bridge_module()
    parsed = gb._review_round_number(trigger_review)
    if parsed is None:
        return False, "trigger_review unparseable"
    try:
        window = _review_fuse_module().line_path_window(
            task, gate, governance_dir=governance_dir,
            line_paths=[{"trigger_review": trigger_review}])
    except (OSError, ValueError) as exc:
        return False, "review ledger unreadable: {0}".format(exc)
    if not window.get("ok"):
        return False, "review ledger no conclusion: {0}".format(
            window.get("detail", ""))
    return any(item["round"] > parsed
               for item in window.get("events") or []), ""


def _v7_error(task, line, detail):
    return {
        "rule": "V7", "task_id": task,
        "reason": "[ERROR] {0} [line {1}] {2} — 没有结论（no conclusion）；"
                  "修复后重跑 Check 30".format(task, line or "-", detail)}


def _v7a_violation(task, line, limit):
    return {
        "rule": "V7", "task_id": task,
        "reason": "[FAIL] {0} [line {1}] 到限轮 {2} 之后没有下一轮审查、没有"
                  "有效的路径记录、该线也未停放交接。{3}".format(
                      task, line, (limit or {}).get("review_id") or "-",
                      _V7_ADVICE)}


def _v7b_violation(task, line, record, problems):
    return {
        "rule": "V7", "task_id": task,
        "reason": "[FAIL] {0} [line {1}] 路径记录 {2} 字段非法：{3}。不问"
                  "用户，出路由工作流自己补记录（补字段后重登）".format(
                      task, line, record.get("path_id") or "-",
                      "；".join(problems))}


def _v7c_violation(task, line, record):
    return {
        "rule": "V7", "task_id": task,
        "reason": "[FAIL] {0} [line {1}] 路径记录 {2} 声明换法"
                  "（trigger_review={3}）但新路径第一轮审查未送出。不问用户，"
                  "出路由工作流自己补记录（补送第一轮审查）".format(
                      task, line, record.get("path_id") or "-",
                      record.get("trigger_review") or "-")}


def _v7d_count_violation(task, line, counter, used):
    return {
        "rule": "V7", "task_id": task,
        "reason": "[FAIL] {0} [line {1}] 已连续 {2} 次换路径（已用类型："
                  "{3}）而没有 APPROVED/APPROVED_WITH_NOTES 成果，也没有"
                  "该线的停放记录与交接。不问用户，出路由工作流自己补记录"
                  "（按线停放并写交接）".format(
                      task, line, counter,
                      "、".join(used) or "-")}


def _v7d_new_info_violation(task, line, detail):
    return {
        "rule": "V7", "task_id": task,
        "reason": "[FAIL] {0} [line {1}] 停放后再登记没有新的 DEC/EVD：{2}。"
                  "不问用户，出路由工作流自己补记录（带新信息再登记）".format(
                      task, line, detail)}


def _v7d_between_violation(task, line, rounds):
    return {
        "rule": "V7", "task_id": task,
        "reason": "[FAIL] {0} [line {1}] 该线停放之后、再登记之前出现了审查"
                  "轮（{2}）—— 审查轮绕开了停放守卫。不问用户，出路由工作流"
                  "自己补记录（核对停放与再登记的顺序）".format(
                      task, line,
                      ", ".join("R{0}".format(item["round"])
                                for item in rounds))}


def _verify_new_information(governance_dir, token, *, goal="", task=""):
    """V7d: a new DEC/EVD cited by a re-registration must be real.

    FIX-741 boundary 1/4: uses the SAME shared verifiers as the registration
    entry — ``goal_bridge.verify_user_decision`` for DEC (single row, leading
    用户 decider, content naming this goal/task or a continue direction) and
    ``GovernanceDataSource.find_row`` for EVD (hot + archived, strict id
    cell).  EVD prose relevance is not judged — accepted boundary 4.
    """
    if token.startswith("DEC-"):
        try:
            verdict = _goal_bridge_module().verify_user_decision(
                token, governance_dir=Path(governance_dir),
                scope_token=str(goal or ""), task_ref=str(task or ""))
        except Exception as exc:  # noqa: BLE001 — fail closed, report why
            return False, "decision ledger unreadable: {0}".format(exc)
        if not verdict.get("ok"):
            return False, str(verdict.get("reason") or "decision rejected")
        return True, ""
    if token.startswith("EVD-"):
        try:
            from governance_archive_data import GovernanceDataSource
            found = GovernanceDataSource(
                Path(governance_dir)).find_row(token)
        except (OSError, ValueError, UnicodeError) as exc:
            return False, "evidence ledger unreadable: {0}".format(exc)
        if found is None:
            return False, ("evidence row {0} not found in the hot or "
                           "archived evidence log".format(token))
        return True, ""
    return False, "not a DEC/EVD id"


def _judge_line_reentry(governance_dir, task, gate, artifact, line_paths,
                        history, violations):
    """V7d: a parked line's re-registration must carry NEW information and
    no review round may sit between the park and the re-registration.

    FIX-741 accepted residual (boundary 1/2): only park/switch pairs still
    present in ``transition_history`` (bounded history) and a re-entry
    record still present in ``line_paths`` are audited; archived/pruned
    segments and records are skipped.  The registration entry remains the
    write-time gate.
    """
    line_key = "{0}:{1}".format(task, gate)
    entries = artifact.get("transition_history")
    if not isinstance(entries, list):
        return
    park_positions = [
        index for index, entry in enumerate(entries)
        if isinstance(entry, dict) and entry.get("trigger") == "line_review_parked"
        and entry.get("line_key") == line_key]
    for park_at in park_positions:
        park = entries[park_at]
        switch_at = next(
            (index for index in range(park_at + 1, len(entries))
             if isinstance(entries[index], dict)
             and entries[index].get("trigger") == "line_path_switch"
             and entries[index].get("line_key") == line_key), None)
        if switch_at is None:
            # Still parked (no re-registration yet): any review round after
            # the park bypassed the parked-line guard.
            _judge_rounds_after_park(governance_dir, task, gate, line_key,
                                     park, None, violations)
            continue
        _judge_one_reentry(
            governance_dir, task, gate, line_key, park, entries[switch_at],
            line_paths, history, violations,
            goal=str(artifact.get("goal_id") or ""))


def _judge_rounds_after_park(governance_dir, task, gate, line_key, park,
                             switch, violations):
    park_ts = _review_timestamp(park.get("at"))
    switch_ts = _review_timestamp(switch.get("at")) if switch else None
    if park_ts is None:
        return
    try:
        rounds = _review_fuse_module().line_review_rounds(
            task, gate, governance_dir=governance_dir)
    except (OSError, ValueError) as exc:
        violations.append(_v7_error(
            task, line_key, "review ledger unreadable: {0}".format(exc)))
        return
    between = [item for item in rounds
               if (lambda stamp: stamp is not None and park_ts < stamp
                   and (switch_ts is None or stamp < switch_ts))(
                       _review_timestamp(item.get("timestamp")))]
    if between:
        violations.append(_v7d_between_violation(task, line_key, between))


def _judge_one_reentry(governance_dir, task, gate, line_key, park, switch,
                       line_paths, history, violations, *, goal=""):
    token = str(switch.get("trigger_id") or "")
    record = next((item for item in line_paths
                   if str(item.get("trigger_id") or "") == token), None)
    if record is None:
        return  # the record was archived by a later pass; nothing to judge
    earlier = history + [item for item in line_paths if item is not record]
    earlier_ids = set(_DEC_EVD_TOKEN_RE.findall(" ".join(
        str(item.get("stagnation_evidence") or "") for item in earlier)))
    candidates = [candidate for candidate in _DEC_EVD_TOKEN_RE.findall(
        str(record.get("stagnation_evidence") or ""))
        if candidate not in earlier_ids]
    if not candidates:
        violations.append(_v7d_new_info_violation(
            task, line_key,
            "该次再登记的停滞证据没有引用任何既有 DEC/EVD 之外的新编号"))
    else:
        # FIX-741 boundary 1: every new DEC/EVD must verify, matching the
        # entry's ``_referenced_new_information`` (one valid id cannot mask
        # another invalid citation).
        failures = []
        for candidate in candidates:
            ok, detail = _verify_new_information(
                governance_dir, candidate, goal=goal, task=task)
            if not ok:
                failures.append("{0}: {1}".format(candidate, detail))
        if failures:
            violations.append(_v7d_new_info_violation(
                task, line_key, "；".join(failures)))
    _judge_rounds_after_park(governance_dir, task, gate, line_key, park,
                             switch, violations)


def _judge_goal_line(governance_dir, task, gate, artifact, violations,
                     disclosures, *, judge_empty=False):
    """V7a-V7d for one goal-bridge line.

    Returns True when the line already records a V6 exit (a *valid* current
    path record or a parking handoff — N-7); False for a marker-only line or
    an unverifiable one.  ``judge_empty`` covers a line discovered from the
    ledger rather than from an artifact key (K2R must fix 2): it has no
    records or markers yet, but V7a must still judge its limit rounds.
    """
    rf = _review_fuse_module()
    gb = _goal_bridge_module()
    path_state = artifact.get("path_state")
    if not isinstance(path_state, dict):
        return False
    line_key = "{0}:{1}".format(task, gate)
    line_paths = [item for item in
                  (path_state.get("line_paths") or {}).get(line_key) or []
                  if isinstance(item, dict)]
    history = [item for item in
               (path_state.get("line_path_history") or {}).get(line_key) or []
               if isinstance(item, dict)]
    parked = (path_state.get("line_parked") or {}).get(line_key)
    has_park = isinstance(parked, dict) and isinstance(
        parked.get("handoff"), dict) and bool(parked.get("handoff"))
    has_pending = bool((path_state.get("line_pending") or {}).get(line_key))
    if not line_paths and not has_park and not has_pending and not judge_empty:
        return False
    try:
        window = rf.line_path_window(task, gate,
                                     governance_dir=governance_dir,
                                     line_paths=line_paths)
    except (OSError, ValueError) as exc:
        violations.append(_v7_error(
            task, line_key, "review ledger unreadable: {0}".format(exc)))
        return False
    if not window.get("ok"):
        violations.append(_v7_error(
            task, line_key, "review ledger no conclusion: {0}".format(
                window.get("detail", ""))))
        return False
    valid_records = []
    for index, record in enumerate(line_paths):
        earlier = history + line_paths[:index]
        if _path_record_historical(record):
            disclosures.append({
                "task": task, "line": line_key,
                "category": "path_record_history",
                "receipts": [str(record.get("path_id") or "")],
                "level": "ADVISORY", "note": (
                    "path record predates PATH_RECORD_EFFECTIVE_DATE — "
                    "historical segment, not judged"),
                "decision": "", "non_user_decisions": [], "sheets": []})
            valid_records.append(record)
            continue
        problems = _line_path_record_problems(governance_dir, task, gate,
                                              record, earlier)
        if problems:
            violations.append(_v7b_violation(task, line_key, record, problems))
            continue
        sent, detail = _first_review_after(
            governance_dir, task, gate,
            str(record.get("trigger_review") or ""))
        if detail:
            violations.append(_v7_error(task, line_key, detail))
            continue
        if not sent:
            violations.append(_v7c_violation(task, line_key, record))
            continue
        valid_records.append(record)
    limit = window.get("latest_limit")
    if limit is not None and not has_park:
        # N-5: a record that answers this limit moves the window start past
        # the limit, so it can never appear as ``answered`` here — the
        # follow-up review arm is the only live one and is kept.
        later_review = any(
            item["round"] > limit["round"]
            for item in window.get("events") or [])
        if not later_review:
            violations.append(_v7a_violation(task, line_key, limit))
    index = int((path_state.get("line_switch_index") or {}).get(line_key, 0) or 0)
    counter = max(index, len(line_paths))
    used = [str(record.get("switch_type") or "") for record in line_paths
            if record.get("switch_type")]
    menu = {item["id"] for item in gb.SWITCH_MENU}
    exhausted = counter >= gb.LINE_PARK_AFTER_SWITCHES \
        or (bool(used) and set(used) >= menu)
    # K2R must fix 1: three accepted switches are legal — the bridge parks
    # only when the line reaches a limit again (or the next registration is
    # refused).  Demand a parking record only in the at-limit state: a
    # latest limit round in the window, or a pending marker.
    at_limit = limit is not None or has_pending
    if exhausted and not has_park and at_limit:
        violations.append(_v7d_count_violation(task, line_key, counter, used))
    _judge_line_reentry(governance_dir, task, gate, artifact, line_paths,
                        history, violations)
    return bool(valid_records or has_park)


def _judge_task_level_line(governance_dir, task, rows, violations,
                           disclosures):
    """V7a-V7d for one task-level line (evidence rows, no goal artifact).

    The marker carries no ``idea`` (design §3.8), so the idea-dedupe arm is
    line-level only; every other V7b field is checked here too.

    FIX-741 boundary 5: the task-level writer parks in the SAME write as the
    third path row, so V7d demands the parking row once the third counted
    row exists and the current segment has reached a limit; a park already
    recorded since the first counted row (legal new-information re-entry)
    keeps the normal new-limit window.  The goal-level line keeps the bridge
    timing (three accepted switches are legal until the next limit or the
    refused fourth registration) — accepted boundary.
    """
    rf = _review_fuse_module()
    gb = _goal_bridge_module()
    switch_rows = [row for row in rows if row["type"] == "换路径"]
    # FIX-717 4.1 / C4: the shared verifier decides which rows are accepted
    # boundaries; V7 keeps its own raw-row audit and reports the rejected
    # trigger rounds with the shared reasons.
    try:
        accepted, rejected = gb.verified_task_line_path_records(
            governance_dir, task, rows=None, max_rounds=None,
            before_round=None)
    except (OSError, ValueError) as exc:
        violations.append(_v7_error(
            task, "-", "review path window no conclusion: {0}".format(exc)))
        return False
    shared_events = gb.task_line_events(governance_dir, task)
    if not shared_events.get("ok"):
        violations.append(_v7_error(
            task, "-", str(shared_events.get("reason")
                           or "task line no conclusion")))
        return False
    parked = bool(shared_events.get("parked_row"))
    rejected_by_id = {item["evd_id"]: item for item in rejected}
    hot_ids = {row["id"] for row in rows}
    for item in rejected:
        if item.get("category") != "trigger":
            continue
        if item.get("evd_id") not in hot_ids:
            continue
        if item.get("task_part_mismatch"):
            violations.append({
                "rule": "V7", "task_id": task,
                "reason": "[FAIL] {0} [line -] 任务级路径行 {1} 的触发轮任务"
                          "部分不同：{2}（本任务 {0}）。不问用户，出路由工作"
                          "流自己补记录（补字段后重登）".format(
                              task, item["evd_id"],
                              item.get("trigger_review") or "-")})
        else:
            violations.append({
                "rule": "V7", "task_id": task,
                "reason": "[FAIL] {0} [line -] 任务级路径行 {1} 的触发轮没有"
                          "通过核验：{2}。不问用户，出路由工作流自己补记录"
                          "（补字段后重登）".format(
                              task, item["evd_id"],
                              item.get("reason") or "")})
    # K2R3 must fix 1: a parking row after a path is that path's recorded
    # exit.  K5 writes the parking row in the same write as the third
    # consecutive path, and the line's guard then refuses EVERY new round —
    # so V7c cannot demand a first review for paths that precede a parking
    # row.  A path registered after the park (new information) has no later
    # parking row and stays judged.
    park_after = set()
    seen_park = False
    for row in reversed(rows):
        if seen_park:
            park_after.add(row["id"])
        if row["type"] == "换路径-停放":
            seen_park = True
    parsed_rows = [(row, _parse_switch_marker(*_row_marker_text(row)))
                   for row in switch_rows]
    window_rows = [{"trigger_review": item["trigger_review"]}
                   for item in accepted
                   if item.get("kind") == "boundary"]
    try:
        window = rf.line_path_window(task, "", governance_dir=governance_dir,
                                     line_paths=window_rows)
    except (OSError, ValueError) as exc:
        violations.append(_v7_error(
            task, "-", "review ledger unreadable: {0}".format(exc)))
        return False
    if not window.get("ok"):
        violations.append(_v7_error(
            task, "-", "review ledger no conclusion: {0}".format(
                window.get("detail", ""))))
        return False
    menu = {item["id"] for item in gb.SWITCH_MENU}
    valid_rows = []
    valid_row_ids = []
    for index, (row, (fields, problems)) in enumerate(parsed_rows):
        if _path_record_historical({"recorded_at": row["date"]}):
            disclosures.append({
                "task": task, "line": "-",
                "category": "path_record_history",
                "receipts": [row["id"]],
                "level": "ADVISORY", "note": (
                    "path record predates PATH_RECORD_EFFECTIVE_DATE — "
                    "historical segment, not judged"),
                "decision": "", "non_user_decisions": [], "sheets": []})
            if fields is not None:
                valid_rows.append(fields)
                valid_row_ids.append(row["id"])
            continue
        shared_field = rejected_by_id.get(row["id"])
        if shared_field and shared_field.get("category") == "field":
            reasons = list(problems or [])
            if fields is not None:
                switch_type = str(fields.get("switch_type") or "")
                if switch_type not in menu:
                    menu_problem = (
                        "switch_type {0!r} is not in the switch menu"
                        .format(switch_type))
                    if menu_problem not in reasons:
                        reasons.append(menu_problem)
                _text, unresolved_problem = gb._validate_unresolved_findings(
                    fields.get("unresolved_findings"), "")
                if unresolved_problem and unresolved_problem not in reasons:
                    reasons.append(unresolved_problem)
            reason = str(shared_field.get("reason") or "")
            if reason and reason not in reasons:
                reasons.append(reason)
            violations.append({
                "rule": "V7", "task_id": task,
                "reason": "[FAIL] {0} [line -] 任务级路径行 {1} 字段非法：{2}。"
                          "不问用户，出路由工作流自己补记录（补字段后重登）"
                          .format(task, row["id"], "；".join(reasons))})
            continue
        if problems:
            violations.append({
                "rule": "V7", "task_id": task,
                "reason": "[FAIL] {0} [line -] 任务级路径行 {1} 字段非法：{2}。"
                          "不问用户，出路由工作流自己补记录（补字段后重登）"
                          .format(task, row["id"], "；".join(problems))})
            continue
        trigger_review = str(fields.get("trigger_review") or "")
        row_problems = []
        switch_type = str(fields.get("switch_type") or "")
        if switch_type not in menu:
            row_problems.append("switch_type {0!r} is not in the switch menu"
                                .format(switch_type))
        _text, unresolved_problem = gb._validate_unresolved_findings(
            fields.get("unresolved_findings"), "")
        if unresolved_problem:
            row_problems.append(unresolved_problem)
        if row_problems:
            violations.append({
                "rule": "V7", "task_id": task,
                "reason": "[FAIL] {0} [line -] 任务级路径行 {1} 字段非法：{2}。"
                          "不问用户，出路由工作流自己补记录（补字段后重登）"
                          .format(task, row["id"], "；".join(row_problems))})
            continue
        rejected_item = rejected_by_id.get(row["id"])
        if rejected_item and rejected_item.get("category") == "trigger":
            continue
        if row["id"] in park_after:
            # K2R3 must fix 1: the parking row is the recorded exit, and the
            # guard refuses the denied first review; V7b above and the V7d
            # count below stay live.
            valid_rows.append(fields)
            valid_row_ids.append(row["id"])
            continue
        sent, detail = _first_review_after(governance_dir, task, "",
                                           trigger_review)
        if detail:
            violations.append(_v7_error(task, "-", detail))
            continue
        if not sent:
            violations.append({
                "rule": "V7", "task_id": task,
                "reason": "[FAIL] {0} [line -] 任务级路径行 {1} 声明换法"
                          "（trigger_review={2}）但新路径第一轮审查未送出。"
                          "不问用户，出路由工作流自己补记录（补送第一轮审查）"
                          .format(task, row["id"], trigger_review or "-")})
            continue
        valid_rows.append(fields)
        valid_row_ids.append(row["id"])
    limit = window.get("latest_limit")
    if limit is not None and not parked:
        # N-5 (same dead-branch reasoning as the goal line): a row that
        # answers this limit moves the window start past the limit, so the
        # follow-up review arm is the only live one.
        later_review = any(item["round"] > limit["round"]
                           for item in window.get("events") or [])
        if not later_review:
            violations.append(_v7a_violation(task, "-", limit))
    # V7d counting: consecutive switches since the task's last pass.
    try:
        full = rf.line_path_window(task, "", governance_dir=governance_dir,
                                   line_paths=[])
    except (OSError, ValueError) as exc:
        violations.append(_v7_error(
            task, "-", "review ledger unreadable: {0}".format(exc)))
        return False
    if not full.get("ok"):
        violations.append(_v7_error(
            task, "-", "review ledger no conclusion: {0}".format(
                full.get("detail", ""))))
        return False
    last_pass = max((item["round"] for item in full.get("events") or []
                     if item["verdict"] in ("APPROVED",
                                            "APPROVED_WITH_NOTES")),
                    default=None)
    counted = []
    counted_ids = []
    for item, row_id in zip(valid_rows, valid_row_ids):
        parsed = gb._review_round_number(
            str(item.get("trigger_review") or ""))
        if last_pass is None or (parsed is not None and parsed > last_pass):
            counted.append(item)
            counted_ids.append(row_id)
    used = [str(item.get("switch_type") or "") for item in counted]
    exhausted = len(counted) >= gb.LINE_PARK_AFTER_SWITCHES \
        or (bool(used) and set(used) >= menu)
    # FIX-741 boundary 5: the task-level writer appends the 换路径-停放 row
    # in the SAME write as the third path row (K5), while the goal bridge
    # parks only when the new path reaches a limit again.  ``full`` is the
    # task line's window without path boundaries, so its latest_limit is the
    # current segment's limit; demanding the park there matches the writer's
    # third-row timing (the boundary-started ``window`` is still empty of a
    # later limit right after the third accepted row).  A legal re-entry
    # (parking row + new-information path row) already recorded its park
    # since the first counted row, so it stays judged by the normal window
    # (a new limit is still required) instead of demanding a second park.
    row_positions = {row["id"]: pos for pos, row in enumerate(rows)}
    park_since_counted = (
        bool(counted_ids)
        and any(row["type"] == "换路径-停放"
                and row_positions[row["id"]] > min(
                    row_positions[item] for item in counted_ids)
                for row in rows))
    demand_park = exhausted and not parked and (
        window.get("latest_limit") is not None
        or (full.get("latest_limit") is not None
            and not park_since_counted))
    if demand_park:
        violations.append(_v7d_count_violation(task, "-", len(counted), used))
    # V7d re-entry: a switch row after a parked row must carry new info.
    park_seen = False
    earlier_text = []
    for row in rows:
        if row["type"] == "换路径-停放":
            park_seen = True
            earlier_text.append(_row_text(row))
            continue
        if not park_seen:
            earlier_text.append(_row_text(row))
            continue
        problems = _parse_switch_marker(*_row_marker_text(row))[1]
        if problems:
            earlier_text.append(_row_text(row))
            continue
        known = set(_DEC_EVD_TOKEN_RE.findall(" ".join(earlier_text)))
        candidates = [candidate for candidate in _DEC_EVD_TOKEN_RE.findall(
            _row_text(row)) if candidate not in known]
        if not candidates:
            violations.append(_v7d_new_info_violation(
                task, "-",
                "该次再登记的换路径行没有引用任何既有 DEC/EVD 之外的新编号"))
        else:
            failures = []
            for candidate in candidates:
                ok, detail = _verify_new_information(
                    governance_dir, candidate, goal="", task=task)
                if not ok:
                    failures.append("{0}: {1}".format(candidate, detail))
            if failures:
                violations.append(_v7d_new_info_violation(
                    task, "-", "；".join(failures)))
        earlier_text.append(_row_text(row))
        park_seen = False
    return bool(valid_rows or parked or accepted)


def _dedupe_v7_violations(violations):
    """FIX-741 boundary 6: drop identical V7 findings, keep first order.

    Multiple RUNNING goal artifacts bound to one task can independently
    produce the same gap (same rule/task/reason).  Deduplication is exact:
    distinct lines or findings carry different reason text and stay.
    """
    seen = set()
    unique = []
    for item in violations:
        key = (item.get("rule"), item.get("task_id"), item.get("reason"))
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def _review_limit_path_face(governance_dir, *, task_ids=None):
    """Check 30's V7 face: (violations, disclosures, path_or_park_tasks).

    ``task_ids`` is the post-filter scope (the release gate's task set; K2
    does not add that filter — on this revision every scanned task is
    judged).  A task with a goal artifact is judged on its goal lines; a
    task without one is judged on its task-level evidence line (design
    §3.8: the two stores stay separate).  An unreadable artifact reports
    ERROR「没有结论」 — never "no violation" (N-26); an unreadable entry
    with a reliable out-of-scope attribution is excluded by ``task_ids``
    (MG1-F2), while unattributed/unparseable entries always report ERROR.
    FIX-741 boundary 3: an unreadable entry whose parsed ``task_ref`` is
    known carries that task id (scope-filterable / attributable); only
    unattributed or unparseable damage keeps the global ``task_id=""``.

    K2R must fix 2: the judged line set is the artifact's line keys UNION
    the ledger-attributed lines (``goal_bridge.line_review_coverage``) —
    the limit hook is best-effort, so a line with no marker must still be
    judged.  A non-RUNNING artifact is skipped (the hook does not write
    markers there; coordinator ruling on the K2 review).  FIX-741 accepted
    boundary 7: this includes a BLOCKED goal without a handoff whose review
    line ends in a BLOCKED round — a stopped goal is outside V7 until an
    authorized resume returns it to RUNNING.

    FIX-741 boundary 6: identical violations from multiple RUNNING goals
    of one task are deduplicated before returning.
    """
    governance_dir = Path(governance_dir)
    violations, disclosures, suppressed = [], [], set()
    artifacts, unreadable = _goal_line_artifacts(
        governance_dir / "goal-bridge")
    for path, exc, task_ref in unreadable:
        if task_ids is not None and task_ref and task_ref not in task_ids:
            continue  # MG1-F2: attributable out-of-scope damage is excluded
        violations.append({
            "rule": "V7", "task_id": task_ref or "",
            "reason": "[ERROR] goal-bridge artifact {0} unreadable ({1}) — "
                      "没有结论（no conclusion）；修复或移除该工件后重跑 "
                      "Check 30".format(path, exc)})
    gb = _goal_bridge_module()
    artifact_tasks = set()
    for _path, artifact in artifacts:
        task_ref = str(artifact.get("task_ref") or "").strip()
        if task_ids is not None and task_ref not in task_ids:
            continue
        if str(artifact.get("state") or "") != "RUNNING":
            # The limit hook only writes markers for RUNNING goals (design
            # §1.2 step 5); the coordinator ruled a non-RUNNING goal is not
            # judged by V7.  FIX-741 accepted boundary 7: a BLOCKED goal
            # without a handoff is stopped (no RUNNING workflow to command);
            # authorized resume returns it to RUNNING and V7 judges again.
            continue
        path_state = artifact.get("path_state")
        if not isinstance(path_state, dict):
            continue
        artifact_keys = set()
        for key in ("line_paths", "line_pending", "line_parked"):
            value = path_state.get(key)
            if isinstance(value, dict):
                artifact_keys.update(str(item) for item in value)
        coverage_lines = set()
        if task_ref:
            coverage = gb.line_review_coverage(governance_dir, task_ref)
            if coverage.get("available"):
                artifact_tasks.add(task_ref)
                coverage_lines = {str(item) for item in coverage.get("lines") or []}
            else:
                violations.append(_v7_error(
                    task_ref, "-", "review ledger no conclusion: {0}".format(
                        coverage.get("reason", ""))))
        for line_key in sorted(artifact_keys | coverage_lines):
            task, _sep, gate = line_key.partition(":")
            if not task or not gate or task != task_ref:
                continue  # K-04: a foreign line key is not this goal's line
            artifact_tasks.add(task_ref)
            if _judge_goal_line(governance_dir, task, gate, artifact,
                                violations, disclosures,
                                judge_empty=line_key not in artifact_keys):
                suppressed.add(task)
    rows, error = _task_level_path_rows(governance_dir)
    if error is not None:
        violations.append({
            "rule": "V7", "task_id": "",
            "reason": "[ERROR] {0} — 没有结论（no conclusion）；修复后重跑 "
                      "Check 30".format(error)})
    else:
        all_tasks = set(rows) | _all_task_level_path_tasks(governance_dir)
        for task in sorted(all_tasks):
            if task_ids is not None and task not in task_ids:
                continue
            if task in artifact_tasks:
                continue
            if _judge_task_level_line(governance_dir, task, rows.get(task, []),
                                      violations, disclosures):
                suppressed.add(task)
    return _dedupe_v7_violations(violations), disclosures, suppressed


def _prefix_tree_pin_matches_text(text, record):
    """FIX-715: the prefix record's tree field must match the ledger tree.

    Ledger has a tree: exactly one well-formed field whose raw value is
    literally the ledger tree. Ledger and record both have no tree: the
    existing no-tree compatibility shape. Ledger has no tree but the record
    carries any snapshot_tree field: inconsistent (no existing legal shape).
    """
    if not isinstance(text, str):
        return False
    values = [line[len("- snapshot_tree:"):] for line in text.splitlines()
              if line.startswith("- snapshot_tree:")]
    tree = record.get("tree")
    if tree is None or tree == "":
        return not values
    if not isinstance(tree, str):
        return False
    return len(values) == 1 and values[0] == " " + tree


def _verified_gate_sequence(governance_dir, task, entries, missing):
    """Explain every skipped label by consecutive, authenticated native approvals.

    Use original identities, never the most-terminal-per-round projection. A
    contiguous prefix of independent observations may precede the first gate,
    but no observation can supply an endpoint or stand in for an attempt.
    """
    from checks.loop_receipts import (PublishedReceiptScan, checked_review_ledger,
                                      health_receipt_scan, receipt_purpose, verify_attempt)
    from governance_readers import read_health_snapshot
    from loop_engine import load_loop_registry
    from loop_event_log import _forward_gate_options
    from loop_revalidation import exit_issue, owner_for
    from loop_workflow import _payload, _unfinished, runtime_path
    from review_record import closed_history_pruned, path_window_only_trust_conflict

    if (not entries or any("registered_round" not in entry for entry in entries)
            or _sources.plan_path() != governance_dir / "plan-tracker.md"
            or _sources.evidence_path() != governance_dir / "evidence-log.md"):
        return None
    root = governance_dir.parent
    try:
        with receipt_purpose("history"):
            state = read_health_snapshot(_payload, runtime_path(root))
            units = [u for u in state["flow_units"] if u["task_id"] == task]
            if len(units) != 1 or units[0]["runtime_status"] != "completed":
                return None
            unit = units[0]
            uid, history = unit["flow_unit_id"], unit["gate_history"]
            loop = unit["loop_state"]
            if (len(history) < 2 or unit.get("blockers") or unit.get("recheck")
                    or loop.get("return_to") or loop["loop_count"] != 0
                    or loop["active_loop_tier"] != unit["entry_tier"]
                    or unit["gate_state"]["evidence_refs"] != [history[-1]["evidence_ref"]]):
                return None
            registry, issues = load_loop_registry()
            if issues:
                return None
            ledger = checked_review_ledger(root)
            if any(o["task_id"] == task for o in ledger.state["open_recheck_obligations"]):
                return None
            # Match the complete ledger in transaction order. Reject ambiguous
            # identities, hidden/superseded records and unconsumed gate reviews.
            records = [r for r in ledger.state["reviews"] if r.get("task_id") == task]
            by_id = {e["id"]: e for e in entries}
            if (len(records) != len(entries) or len(records) < len(history)
                    or len(by_id) != len(entries) or set(by_id) != {r["review_id"] for r in records}):
                return None
            scan = health_receipt_scan(root, PublishedReceiptScan(e["filename"] for e in entries))
            prefix, attempts = records[:-len(history)], records[-len(history):]
            objects = scan.objects_for(root, ledger)
            if objects is None:
                return None
            for record in prefix:
                entry = by_id[record["review_id"]]
                observed = record.get("observed_loop") or {}
                if (record.get("loop_binding") or observed.get("unit") != uid
                        or type(observed.get("attempt")) is not int or observed["attempt"] != 0
                        or record["round"] >= attempts[0]["round"]
                        or record["verdict"] not in (*_REVIEW_APPROVAL_CONCLUSIONS, "NEEDS_CHANGE")):
                    return None
                record_path = governance_dir / entry["filename"]
                try:
                    record_text = record_path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    return None
                if not _prefix_tree_pin_matches_text(record_text, record):
                    return None
                trust = objects.verify_record(record_path, root, current_worktree=False,
                                              record_text=record_text, ledger=ledger)
                if trust["verdict"] == "PRUNED":
                    if not closed_history_pruned(trust, unit):
                        return None
                elif (trust["verdict"] != "CLEAN"
                      and not path_window_only_trust_conflict(trust)):
                    return None
                if record["verdict"] == "APPROVED_WITH_NOTES":
                    facts = entry["blocker_evidence"]
                    if not ((facts["status"] == "valid" and facts["value"] == 0)
                            or _blocker_evidence_provably_zero(facts)):
                        return None

            transitions = []
            unexplained = set(missing)
            expected = {(unit["entry_tier"], unit["entry_gate"])}
            for index, (item, record) in enumerate(zip(history, attempts)):
                tier, gate = item["tier"], item["gate"]
                entry = by_id[record["review_id"]]
                rnd = record["round"]
                last = index == len(history) - 1
                if ((tier, gate) not in expected or item["iteration"] != 0 or record.get("observed_loop")
                        or item["decision"] != ("exit" if last else "advance")
                        or item["result"] not in _REVIEW_APPROVAL_CONCLUSIONS
                        or item["actor"] != record["reviewer"] or item["evidence_ref"] != entry["filename"]
                        or (entry.get("unit"), entry.get("gate"), entry["registered_round"],
                            entry["conclusion"]) != (uid, gate, rnd, item["result"])):
                    return None
                binding = verify_attempt(root, unit, item, index, ledger=ledger, published_scan=scan)
                if not binding or type(binding["attempt"]) is not int or type(binding["iteration"]) is not int:
                    return None
                expected = _forward_gate_options(registry, tier, gate, unit)
                if len(expected) != (0 if last else 1):
                    return None
                if index:
                    prior_gate, prior = history[index - 1]["gate"], attempts[index - 1]["round"]
                    if gate == prior_gate or rnd <= prior:
                        return None
                    if rnd > prior + 1:
                        unexplained.difference_update(range(prior + 1, rnd))
                        transitions.append(f"{prior_gate} R{prior} → {gate} R{rnd}")
            if (unexplained or not transitions or exit_issue(root, unit, owner_for(state, unit))
                    or _unfinished(root, state, unit, children=True, published_scan=scan)):
                return None
            return f"verified consecutive gate approvals on completed unit {uid} ({', '.join(transitions)})"
    except (AttributeError, IndexError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        # Incomplete, unreadable or contradictory originals never excuse V2.
        return None


@_task_type_scope()
def check_review_closure(review_sequence=None, plan_tracker_completed=None,
                         routing_table=None, legacy_files=None,
                         escalation_records=None, scope_task_ids=None,
                         limit_face_dir=None):
    """FIX-174 (DEC-094): Check 30 — review closure state-machine validation.

    Implements behavior-protocol.md M7.4 step 4.6 (C1-C7) + DEC-090 degraded
    fuse. Validates V1-V4 over an explicit review_sequence (fixture path) or,
    when called with no args, scans the live evidence-log + plan-tracker.

    FIX-690 (DEC-592 item 1「不问了，自动换做法并告诉我」): the escalation
    face (V3/V3E, recovery records, the accepted-degraded chain) is retired.
    What runs instead:
      * ``checks/review_fuse.py`` counts NEEDS_CHANGE per review segment and
        supplies the segment-count V6 view; an over-limit pass is a pass;
      * V7a-V7d (``_review_limit_path_face``) judge the review-limit path
        records — after a limit round the workflow records its own exit (the
        next review, a valid path record, or a parked line with a handoff),
        it never asks the user.  V1's BLOCKED arm defers to V7a; V6 stands
        down when a valid path record or a parking handoff exists.

    Args (fixture path — preferred for AUDIT-128 tests):
      review_sequence: list of dicts {"id", "task_ref", "conclusion", ...}
        (may carry gate/unit/awaiting_user/ledger_ts/filename/chain).
      plan_tracker_completed: dict {task_id: True} marking tasks the plan
        tracker has marked "已完成" — needed for V1 broken-chain detection.
      routing_table: optional dict task_type -> post-review cell. When a task
        type is exempt (—) V1 NEEDS_CHANGE terminal is allowed.
      legacy_files: optional list of {"file","task_ref"} dicts for pre-R{n}
        review-{id}-v*.md files. Tagged UNKNOWN/WARN, no round inference.
      escalation_records: accepted for backward-compatible fixture callers;
        the escalation glossaries it fed are retired with V3/V3E, so the
        fixture path no longer reads it (and reads no live originals).
      limit_face_dir: fixture path only — the ``.governance`` directory the
        V7 face reads (``goal-bridge/`` artifacts, ``evidence-log.md``,
        decision/ledger originals).  ``None`` skips V7 entirely on the
        fixture path (test isolation); the live path always uses the host
        governance directory.
      scope_task_ids: optional set of task ids the release gate retained for
        this version — narrows the scan only, never a rule (FIX-709);
        ``None`` judges every task (daily health check).

    Returns dict: {verdict, reason, violations, warnings, disclosures,
    stats, tasks_checked}
      verdict ∈ {"FAIL", "PASS", "WARN", "no-verdict"}
    """
    result = {
        "verdict": "no-verdict",
        "reason": "",
        "violations": [],
        "warnings": [],
        "disclosures": [],
        "stats": {},
        "tasks_checked": 0,
    }

    if review_sequence is not None:
        sequences = _build_review_sequence(review_sequence,
                                           legacy_files=legacy_files)
        if scope_task_ids is not None:
            # FIX-709: release gate narrows the SCAN, never a rule.
            sequences = {task_id: sequence
                         for task_id, sequence in sequences.items()
                         if task_id in scope_task_ids}
        completed = set((plan_tracker_completed or {}).keys())
        # Fixture path: the completed set is the caller's explicit parameter —
        # never widened with live archive data (test isolation).
        closed = completed
        _fuse = _run_review_fuse(_group_fuse_entries(review_sequence))
        _limit_face_dir = Path(limit_face_dir) if limit_face_dir else None
    else:
        # Live scan: gather REVIEW-{id}[-R{n}] evidence rows + review-*.md files.
        sequences, completed, raw_entries, roots_differ = \
            _collect_live_review_sequences_full()
        if scope_task_ids is not None:
            # FIX-709: narrow both the V1/V4 sequences and the raw entries
            # BEFORE the fuse face groups them; completed/closed stay full
            # (they only explain the retained tasks' historical shape).
            sequences = {task_id: sequence
                         for task_id, sequence in sequences.items()
                         if task_id in scope_task_ids}
            raw_entries = [entry for entry in raw_entries
                           if str(entry.get("task_ref") or "") in scope_task_ids]
        # D11a (FEAT-148): pointer-bearing HOT/COLD review rows whose
        # external body is missing/mismatched are explicit closure-chain
        # violations, attributed to the row's task and narrowed with the
        # same raw-entry scope as the rest of Check 30 (one violation per
        # row even if a legacy row carries more than one pointer).
        _body_seen = set()
        for _entry in raw_entries:
            _issues = _entry.get("body_missing") or []
            if not _issues:
                continue
            _task_ref = str(_entry.get("task_ref") or "")
            _key = (_task_ref, _entry.get("body_missing_key") or "")
            if _key in _body_seen:
                continue
            _body_seen.add(_key)
            result["violations"].append({
                "rule": "body-missing",
                "task_id": _task_ref,
                "reason": "；".join(str(item) for item in _issues),
            })
        _governance_dir = _sources.governance_dir()
        live_reviews = _group_fuse_entries(raw_entries)
        _fuse = _run_review_fuse(live_reviews)
        _limit_face_dir = _governance_dir
        # FIX-355: the TERMINAL-STATE EXEMPTION gate set — the live tracker's
        # completed rows PLUS the archive Task index's closed rows. Archival is
        # itself closure evidence, so an archived task keeps its terminal state
        # for the L-A / L-B / historical-shape downgrade arms even though its
        # tracker row is gone (REL-078's "missing R[0]" re-FAILed after the
        # 0.83.0 archive migration; REL-080 blocker).
        #
        # Scoped on purpose — this set must NOT reach the V1 breach arm below
        # (``task_id in completed``, "non-terminal but task is marked
        # completed"), which asserts a CURRENT-WORK closure breach. Feeding
        # archive-closed rows into it was measured as a 7-FAIL regression on
        # historical pre-governance residue (AUDIT-112 / FIX-065 / FIX-066 /
        # FIX-070 / FIX-106 / FIX-107 "R0=UNKNOWN", FIX-120 "R0=NEEDS_CHANGE" —
        # all long-standing V1 WARNs that would flip to FAIL, Check 30 going
        # 2 → 8 violations). V1 stays on the live-tracker set: unchanged
        # behavior for every task, historical or current.
        #
        # Fail-closed: the archive side contributes only rows whose 状态 cell
        # asserts completion, AND only for IDs the live tracker does not still
        # hold as ACTIVE — live-row authority (FIX-341's archive-index
        # resolution order) keeps a reopened/stale-row task FAILing. Absence or
        # unreadability of the index yields an empty set, i.e. the pre-FIX-355
        # live-only gate (zero-regression path).
        live_active = None
        try:
            # Second tracker scan (~1 ms) — same negligible-cost trade-off as
            # reading the current host on each check, and this runs once
            # per check invocation.
            _live_done, live_active = _live_task_completion_sets()
            if live_active is None:
                # Fragile/unreadable tracker: the live state is UNKNOWN, so the
                # archive gate cannot be corroborated — keep the pre-FIX-355
                # fail-safe (live-only set; findings stay FAIL).
                closed = completed
            else:
                # FIX-358 P3-2 (review-FIX-357-CODE-R0 P3-2): this is the
                # single merge point where ``closed`` is derived. Invariant
                # ``closed ⊇ completed``: the archive side only ever ADDS ids
                # (minus live_active), which is exactly what lets
                # ``_terminal_exemption_source`` read "in closed, not in
                # completed" as causal proof of the archive basis (see its
                # docstring). A future derivation that narrows ``closed``
                # below ``completed`` would silently misattribute live-basis
                # exemption rows. Defensive assert (stripped under -O; the
                # verdict itself never depends on it).
                closed = completed | (
                    _archived_completed_task_ids() - live_active)
                assert closed >= completed, \
                    "closed ⊇ completed invariant broken (FIX-358 P3-2)"
        except Exception:
            # An archive read never degrades the live verdict (same fail-safe
            # direction as _live_completed_task_ids).
            closed = completed

    _scoped_limit_result = None
    if not sequences:
        if scope_task_ids is not None and _limit_face_dir is not None:
            # MG1-F1: "ordinary sequences empty" does not imply "the
            # independent V7 face has no judgeable evidence".  Run the face
            # once for the scoped task set and keep its violations,
            # disclosures and suppression set if it has content; otherwise
            # the no-verdict convention below stays unchanged.
            _scoped_limit_result = _review_limit_path_face(
                _limit_face_dir, task_ids=scope_task_ids)
        if _scoped_limit_result is None or not (
                _scoped_limit_result[0] or _scoped_limit_result[1]):
            if result["violations"]:
                result["verdict"] = "FAIL"
                result["reason"] = (
                    "review-closure violations: body-missing — external "
                    "review evidence body missing/mismatched"
                )
            else:
                result["verdict"] = "no-verdict"
                result["reason"] = (
                    "no review evidence found — Check 30 has nothing to validate"
                )
            return result

    if routing_table is None:
        routing_table = _parse_routing_post_review_table()

    # FIX-690: attach the segment-count face (stats + V6 view) and the V7
    # review-limit path face.  The retired V3/V3E escalation outputs stay
    # empty lists; V7 is computed once, AFTER the release-gate's task filter.
    # With ``scope_task_ids`` set, the face judges only the tasks retained in
    # this version (``task_ids`` narrows its scan, never its rules); with
    # ``scope_task_ids`` None (the daily health check) it judges every task
    # it finds.  When the filtered ordinary sequences were empty but the
    # scoped face had judgeable content, its single result is carried here
    # (MG1-F1) instead of the earlier no-verdict return.
    result["warnings"].extend(_fuse.warnings)
    result["disclosures"] = list(_fuse.disclosures)
    result["stats"] = _fuse.stats
    _path_or_park_tasks = set()
    _limit_violations, _limit_disclosures = [], []
    if _scoped_limit_result is not None:
        _limit_violations, _limit_disclosures, _path_or_park_tasks = \
            _scoped_limit_result
    elif _limit_face_dir is not None:
        _limit_violations, _limit_disclosures, _path_or_park_tasks = \
            _review_limit_path_face(_limit_face_dir, task_ids=scope_task_ids)
    if _scoped_limit_result is not None or _limit_face_dir is not None:
        result["violations"].extend(_limit_violations)
        result["disclosures"].extend(_limit_disclosures)

    _marked_line_limit = (
        _review_fuse_module().load_segment_fuse_limit()[0]
        if any(len(seq.get("marked_lines") or {}) >= 2
               for seq in sequences.values())
        else None)
    for task_id, seq in sorted(sequences.items()):
        result["tasks_checked"] += 1
        for issue in seq.get("identity_issues", ()):
            historical = issue.get("archived_row") and task_id in closed
            findings = result["warnings"] if historical else result["violations"]
            findings.append({"rule": "REVIEW_IDENTITY", "task_id": task_id, "reason": issue["reason"]})
        rounds = seq["rounds"]
        max_round = seq["max_round"]
        if not rounds and seq.get("identity_issues"):
            continue

        # Backward-compat legacy files → WARN only (P1-c).
        if seq.get("has_unknown_legacy") and not rounds:
            result["warnings"].append({
                "rule": "COMPAT",
                "task_id": task_id,
                "reason": "legacy review-{id}-v*.md file(s) present — round "
                          "inference skipped, tagged UNKNOWN",
            })
            continue

        if not rounds:
            continue

        # V2: round continuity — R0..R{max} must all exist (no skipped rounds).
        expected_rounds = set(range(0, max_round + 1))
        missing_rounds = expected_rounds - set(rounds.keys())
        if missing_rounds:
            # FIX-174 R1 (P0-2): historical-naming exemption. Sequences that
            # mix a bare REVIEW-{id} (round 0, pre-FIX-173 convention) with an
            # R{n}-numbered round (n >= 2) and whose evidence predates the
            # FIX-173 naming normalization are historical residue, not a real
            # round-continuity breach. Downgrade FAIL → WARN so CI is not
            # permanently red on legacy data (e.g. FIX-071: R0 2026-05-15 +
            # R2 2026-05-19, missing R1 from before the convention existed).
            naming_migrated = bool(seq.get("naming_migrated"))
            ev_date = seq.get("min_evidence_date")
            pre_normalization = (
                ev_date is not None and ev_date < FIX173_NAMING_NORMALIZATION_DATE
            )
            if naming_migrated and pre_normalization:
                result["warnings"].append({
                    "rule": "V2",
                    "task_id": task_id,
                    "reason": f"round continuity broken — missing R{sorted(missing_rounds)} "
                              f"— historical naming residue (bare REVIEW-{{id}} + R{{n}} mix, "
                              f"evidence pre-dates FIX-173 normalization {ev_date}); downgraded",
                })
                continue
            # FIX-278 G2 (L-A legacy rule): LEADING round gap on a closed
            # task. A chain that starts at R{k} (k>=1, R0 never recorded)
            # whose task is in a terminal/completed state is pre-governance
            # review data — the审计-148 §3.1 router evidence (ARCH-001 /
            # DEV-002 "missing R[0]" — 接入前旧任务无旧轮 review, a review
            # chain that began AFTER the task closed). Downgrade → WARN.
            # Fail-closed boundary: a MID-CHAIN gap (R0 present, later round
            # missing) or an ACTIVE (non-completed) task stays a FAIL — both
            # indicate a real record-keeping breach in current work.
            # NOTE (P3-3, documented choice): the WARN + continue ends this
            # task's evaluation here — a pre-governance chain is NOT
            # re-adjudicated under V1/V3/V5 (its terminal may be a legacy
            # non-REMOTE state that would produce further legacy-only
            # findings; the exemption is intentionally single-verdict per
            # task). A current-work breach is never skipped: it reaches the
            # L-A downgrade only via the completed-state gate.
            if _missing_rounds_are_leading(missing_rounds, rounds) \
                    and task_id in closed:  # FIX-355: archive-aware terminal gate
                # FIX-357: disclose the closure source (archive vs live row);
                # the eligibility predicate above is untouched.
                cause = _terminal_exemption_cause_clause(
                    task_id, closed, completed)
                result["warnings"].append({
                    "rule": "V2",
                    "task_id": task_id,
                    "reason": f"round continuity broken — missing R{sorted(missing_rounds)} "
                              f"— legacy leading round gap: chain starts at R{min(rounds)} "
                              f"(R0 predates the review record of a closed task, audit-148 "
                              f"§3.1 ARCH-001/DEV-002 pattern); {cause}; downgraded",
                })
                continue
            # FIX-291 / FIX-281① (router EV-066 V2×9): historical FILE shape —
            # every round of the chain derives exclusively from pre-FIX-174
            # file-style review records (new-format filename, handwritten
            # content: no machine marker, no machine date field). Round
            # continuity over such records is pre-governance residue (covers
            # BOTH leading and mid-chain gaps — L-A only covers leading), so a
            # TERMINAL (completed) task downgrades to WARN. Fail-closed
            # boundary: an ACTIVE task keeps the FAIL (current-work gap), and
            # any machine/machine-format contribution to a round breaks the
            # classification (merge rank) — current-format records are never
            # relaxed by this rule.
            if task_id in closed and all(  # FIX-355: archive-aware terminal gate
                    (rounds[r].get("source_format") == "historical")
                    for r in rounds):
                # FIX-357: disclose the closure source (archive vs live row).
                cause = _terminal_exemption_cause_clause(
                    task_id, closed, completed)
                result["warnings"].append({
                    "rule": "V2",
                    "task_id": task_id,
                    "reason": f"round continuity broken — missing R{sorted(missing_rounds)} "
                              f"— historical file shape: chain derives from "
                              f"pre-FIX-174 handwritten review-{task_id}-*.md "
                              f"records (no machine marker/date field, FIX-281① "
                              f"router EV-066 pattern); {cause}; downgraded",
                })
                continue
            proof = None
            if (review_sequence is None and not roots_differ and task_id in closed
                    and live_active is not None and task_id not in live_active
                    and not seq.get("identity_issues") and not seq.get("has_unknown_legacy")):
                proof = _verified_gate_sequence(
                    _governance_dir, task_id, live_reviews.get(task_id), missing_rounds)
            if not proof:
                result["violations"].append({
                    "rule": "V2",
                    "task_id": task_id,
                    "reason": f"round continuity broken — missing R{sorted(missing_rounds)}",
                })
                continue
            # Only the numbering gap is explained. Fuse and terminal rules still apply.
            cause = _terminal_exemption_cause_clause(task_id, closed, completed)
            result["warnings"].append({
                "rule": "V2",
                "task_id": task_id,
                "reason": f"review numbering gap — missing R{sorted(missing_rounds)} — {proof}; {cause}; downgraded",
            })

        terminal = rounds[max_round]["conclusion"]

        # FIX-690: the segment-count face no longer gates a task out of
        # V1/V4/V5 — the escalation violations it used to carry (V3/V3E)
        # are retired.  A reached limit is judged by V7 (computed above).

        # V1: terminal state legality. The highest round's conclusion must be
        # an approved state or BLOCKED, UNLESS the task type is routing-exempt (—).
        is_exempt = _task_routing_exempt(task_id, routing_table)
        # FIX-233 (R1 P1-1): historical-rule exemption (same judgment pattern
        # as the V2 FIX173_NAMING_NORMALIZATION_DATE exemption). The predicate
        # is the TERMINAL round's evidence date — a chain whose terminal round
        # predates FIX174_NORMALIZATION_DATE is 0.66.1 incident-chain residue
        # (BLOCKED escalation closures and prose-only APPROVED_WITH_NOTES rows
        # cannot be rewritten): V1/V5 downgrade to WARN. Mixed chains whose
        # terminal round post-dates the normalization stay violations.
        ev_date = rounds[max_round].get("date")
        pre_normalization = (
            ev_date is not None and ev_date < FIX174_NORMALIZATION_DATE
        )
        # V6: revisit timeliness (FIX-236.4 / ADR-017 §3.4). Trigger object
        # (V6a): a NEEDS_CHANGE terminal round whose evidence date is NOT
        # pre-FIX-174 normalization — same predicate as the V1/V5 exemption
        # (DEC-138), and the exemption follows the chain (terminal-round date
        # decides, consistent with rounds[max_round].date). Fuse exemption
        # (V6b): FIX-657 changes the fuse exemption from the old global
        # ``max_round < REVIEW_MAX_ROUNDS`` gate to the SEGMENT rework count
        # (row 11: 「改用段内计数；升级链成立后的新段重新适用 V6」) — the fuse
        # face exposes it as ``v6_view``. Routing-exempt tasks (review-type
        # deliverables where NEEDS_CHANGE is the terminal artifact) are also
        # skipped. Window (V6c): SPG_REVIEW_REVISIT_WINDOW (default 24h),
        # duration-only in this fixture/duration path (no git context → no
        # false positives). Rows without a date are not judged (V6d: no
        # false positive on an unknown date).
        _marked_lines = seq.get("marked_lines") or {}
        _per_line_v6 = len(_marked_lines) >= 2
        _marked_latest_nc_rounds = {
            max(line_rounds) for line_rounds in _marked_lines.values()
            if line_rounds
            and line_rounds[max(line_rounds)].get("conclusion") == "NEEDS_CHANGE"}
        if _per_line_v6 and not is_exempt:
            revisit_window = _review_revisit_window_hours()
            if revisit_window is not None:
                for _line_slug in sorted(_marked_lines):
                    _line_rounds = _marked_lines[_line_slug]
                    if not _line_rounds:
                        continue
                    _line_round = max(_line_rounds)
                    _line_latest = _line_rounds[_line_round]
                    _line_conclusion = _line_latest.get("conclusion")
                    _line_date = _line_latest.get("date")
                    if _line_conclusion != "NEEDS_CHANGE":
                        continue
                    if (_line_date is None
                            or _line_date < FIX174_NORMALIZATION_DATE):
                        continue
                    _segment_nc = 0
                    for _r in sorted(_line_rounds):
                        _conclusion = _line_rounds[_r].get("conclusion")
                        if _conclusion in _REVIEW_TERMINAL_CONCLUSIONS:
                            _segment_nc = 0
                        elif _conclusion == "NEEDS_CHANGE":
                            _segment_nc += 1
                    if _segment_nc > _marked_line_limit:
                        continue
                    _line_deadline = _line_date + timedelta(hours=revisit_window)
                    if date.today() > _line_deadline:
                        result["violations"].append({
                            "rule": "V6",
                            "task_id": task_id,
                            "reason": (
                                f"line {_line_slug} R{_line_round}=NEEDS_CHANGE "
                                f"not revisited within {revisit_window}h window "
                                f"(terminal {_line_date}, deadline "
                                f"{_line_deadline}) — expected R{_line_round+1} "
                                f"(复审必达, next_round=REVIEW-{task_id}-R{_line_round+1})"
                            ),
                        })
        _suppress_task_v6 = bool(
            _per_line_v6 and _marked_lines
            and max_round in _marked_latest_nc_rounds)
        # FIX-690 §3.9: a valid path record or a parking handoff already
        # records the exit — V6 stands down (the missing exit is V7's
        # subject, and V7a/V7c name what to add).
        _v6_path_exit = task_id in _path_or_park_tasks
        _v6_info = _fuse.v6_view.get(task_id)
        if (terminal == "NEEDS_CHANGE" and not pre_normalization
                and _v6_info is not None and not is_exempt
                and not _suppress_task_v6 and not _v6_path_exit):
            revisit_window = _review_revisit_window_hours()
            terminal_date = rounds[max_round].get("date")
            if terminal_date is not None and revisit_window is not None:
                deadline = terminal_date + timedelta(hours=revisit_window)
                if date.today() > deadline:
                    _v6_round = _v6_info["latest_round"]
                    result["violations"].append({
                        "rule": "V6",
                        "task_id": task_id,
                        "reason": (
                            f"R{_v6_round}=NEEDS_CHANGE not revisited within "
                            f"{revisit_window}h window (terminal {terminal_date}, "
                            f"deadline {deadline}) — expected R{_v6_round+1} "
                            f"(复审必达, next_round=REVIEW-{task_id}-R{_v6_round+1})"
                        ),
                    })
        if terminal == "BLOCKED":
            # FIX-690 §3.9: BLOCKED is no longer a violation by itself — the
            # at-limit three-way judgment is V7a (above).  The historical
            # pre-normalization disclosure stays.
            if pre_normalization:
                result["warnings"].append({
                    "rule": "V1",
                    "task_id": task_id,
                    "reason": f"R{max_round}=BLOCKED closes the chain for "
                              "escalation but is not an approval — historical "
                              f"pre-FIX-174 normalization escalation closure "
                              f"({ev_date}); downgraded",
                })
            continue
        if terminal not in _REVIEW_TERMINAL_CONCLUSIONS and not is_exempt:
            # NEEDS_CHANGE (or other) is not a legitimate terminal state.
            # If the plan-tracker marked this task completed → broken chain.
            if task_id in completed:
                result["violations"].append({
                    "rule": "V1",
                    "task_id": task_id,
                    "reason": f"R{max_round}={terminal} is non-terminal but task "
                              f"is marked completed — review chain broken",
                })
            else:
                # Task not yet completed: NEEDS_CHANGE mid-flight is fine.
                # FIX-413: provably-historical downgrade — the re-spawn
                # expectation only makes sense for a chain whose terminal
                # round is demonstrably CURRENT. Three shapes are provably
                # historical (same philosophy as the sibling arms' date
                # predicate and pre_normalization: what cannot be proven
                # in-flight must not be pretended to await a re-spawn):
                #   (a) terminal round DATED pre-FIX-174 normalization —
                #       the exact predicate the BLOCKED arm above and V6
                #       already apply; this arm was missing it (pre-era
                #       UNKNOWN/NEEDS_CHANGE rounds dated 2026-05~07 are
                #       residue, not live re-spawn work — channel-agnostic
                #       on purpose: the date, not the storage layer, is
                #       the historical proof);
                #   (b) cold-only + dateless (FIX-410b/412 cold injection
                #       surfaced pre-era chains whose rounds predate the
                #       date discipline itself);
                #   (c) file-only + every round historical-format +
                #       dateless (live handwritten pre-era reports — the
                #       historical file classification BY DEFINITION means
                #       no machine marker and no date field).
                # Boundaries that KEEP the WARN (fail-closed): any modern
                # terminal date (>= FIX174 normalization — machine records
                # are always dated modern by REQ107 provenance), hot
                # dateless rows, cold chains with modern dates.
                _term_date = rounds[max_round].get("date")
                _provably_historical = (
                    (_term_date is not None
                     and _term_date < FIX174_NORMALIZATION_DATE)
                    or (_term_date is None
                        and seq.get("channels") == {"cold"})
                    or (_term_date is None
                        and seq.get("channels") == {"file"}
                        and all(rounds[_k].get("source_format") == "historical"
                                for _k in rounds))
                )
                if _provably_historical:
                    continue
                result["warnings"].append({
                    "rule": "V1",
                    "task_id": task_id,
                    "reason": f"R{max_round}={terminal} non-terminal — task not "
                              f"yet completed, re-spawn expected",
                })
            continue

        # V5: APPROVED_WITH_NOTES requires a machine-readable proof that no
        # unresolved blocking finding remains.  Prose is intentionally not
        # accepted; only the structured unresolved_blockers=0 token passes.
        if terminal == "APPROVED_WITH_NOTES":
            blocker_evidence = rounds[max_round].get("blocker_evidence") or {}
            blocker_status = blocker_evidence.get("status", "missing")
            blocker_value = blocker_evidence.get("value")
            # FIX-233: a historical row with NO structured token at all is a
            # pre-normalization prose conclusion → WARN. Rows that DID carry a
            # token (nonzero / invalid / conflict) stay violations — the
            # exemption only covers the missing-token (prose) case, fail-closed.
            if blocker_status == "missing" and pre_normalization:
                result["warnings"].append({
                    "rule": "V5",
                    "task_id": task_id,
                    "reason": f"R{max_round}=APPROVED_WITH_NOTES without a "
                              "structured unresolved_blockers=0 token — "
                              f"historical pre-FIX-174 normalization prose "
                              f"conclusion ({ev_date}); downgraded",
                })
                continue
            # FIX-278 G2 (L-B legacy rule): the record carries the legacy
            # key spelling ``unresolved_blocks=`` ON A TERMINAL (completed)
            # task — old review format cannot be rewritten post-hoc
            # (audit-148 §3.1 router ARCH-002 "[V5] ... requires exactly
            # unresolved_blockers=0; got invalid" — 旧 review 格式 un迁移).
            # Downgrade → WARN ONLY when the legacy value is provably empty
            # (all values == 0, no unparseable/invalid legacy token) AND the
            # canonical parse produced no malformed token (status "missing"
            # — a canonical-invalid token is never masked by the legacy
            # signature). Fail-closed boundary: a legacy nonzero value
            # (unresolved_blocks=2 — a real unresolved blocker), an
            # unparseable legacy value, a canonical-invalid token, or an
            # ACTIVE task stays a FAIL.
            legacy_format = bool(blocker_evidence.get("legacy_keys"))
            legacy_nonzero = any(
                int(v) > 0 for v in blocker_evidence.get("legacy_values", []))
            legacy_unparsed = bool(
                blocker_evidence.get("legacy_invalid_tokens"))
            if (blocker_status == "missing" and legacy_format
                    and not legacy_nonzero and not legacy_unparsed
                    # FIX-355: archive-aware terminal gate
                    and task_id in closed):
                # FIX-357: disclose the closure source (archive vs live row).
                cause = _terminal_exemption_cause_clause(
                    task_id, closed, completed)
                result["warnings"].append({
                    "rule": "V5",
                    "task_id": task_id,
                    "reason": f"R{max_round}=APPROVED_WITH_NOTES carries the "
                              f"legacy-format unresolved_blocks= key (value 0) "
                              f"on a closed task — old review format "
                              f"un-migrated, no machine unresolved_blockers=0 "
                              f"token (audit-148 §3.1 ARCH-002 pattern); "
                              f"{cause}; downgraded",
                })
                continue
            # FIX-291 / FIX-281① (router EV-066 V5×2): historical FILE shape —
            # the terminal round derives from a pre-FIX-174 handwritten review
            # file whose APPROVED_WITH_NOTES conclusion has no machine token
            # (status missing) or a provably-zero prose-attached token
            # (``unresolved_blockers=0，P0=0/…`` fullwidth-comma artifact →
            # parser status invalid, FIX-281① router ARCH-002 "got invalid"
            # same type). Downgrade ONLY on a TERMINAL (completed) task whose
            # terminal round is provably historical-shaped. Fail-closed
            # boundary: a real nonzero value (valid 2 / prose-attached 2),
            # an ambiguous unparseable value, or an ACTIVE task keeps the FAIL.
            if (task_id in closed  # FIX-355: archive-aware terminal gate
                    and rounds[max_round].get("source_format") == "historical"
                    and not legacy_nonzero and not legacy_unparsed
                    and (blocker_status == "missing"
                         or _blocker_evidence_provably_zero(
                             blocker_evidence,
                             pre_whitelist=_predates_blocker_whitelist(
                                 rounds[max_round].get("date"))))):
                # FIX-357: disclose the closure source (archive vs live row).
                cause = _terminal_exemption_cause_clause(
                    task_id, closed, completed)
                result["warnings"].append({
                    "rule": "V5",
                    "task_id": task_id,
                    "reason": f"R{max_round}=APPROVED_WITH_NOTES on a "
                              f"pre-FIX-174 handwritten review file "
                              f"(historical shape, no machine "
                              f"unresolved_blockers=0 token"
                              + (" — prose-attached zero value"
                                 if blocker_status == "invalid" else "")
                              + f", FIX-281① router EV-066 pattern); "
                              f"{cause}; downgraded",
                })
                continue
            if blocker_status != "valid" or blocker_value != 0:
                detail = blocker_status
                if blocker_status == "valid":
                    detail = f"value={blocker_value}"
                elif blocker_evidence.get("values"):
                    detail = f"{blocker_status}, values={blocker_evidence['values']}"
                result["violations"].append({
                    "rule": "V5",
                    "task_id": task_id,
                    "reason": f"R{max_round}=APPROVED_WITH_NOTES requires exactly "
                              f"unresolved_blockers=0; got {detail}",
                })
                continue

        # V4: approval traceability — a terminal approval must have a real
        # R{n} approval entry (trivially true here since `terminal` came from
        # rounds[max_round]).
        if terminal in _REVIEW_APPROVAL_CONCLUSIONS:
            if rounds[max_round]["conclusion"] not in _REVIEW_APPROVAL_CONCLUSIONS:
                result["violations"].append({
                    "rule": "V4",
                    "task_id": task_id,
                    "reason": f"task marked APPROVED but R{max_round} conclusion "
                              f"is {rounds[max_round]['conclusion']}",
                })

    if result["violations"]:
        result["verdict"] = "FAIL"
        rules = ", ".join(sorted({v["rule"] for v in result["violations"]}))
        result["reason"] = (
            f"review-closure violations: {rules} — M7.4 step 4.6 state machine"
        )
    elif result["warnings"]:
        result["verdict"] = "WARN"
        result["reason"] = (
            f"{len(result['warnings'])} review-closure WARN(s) — non-blocking"
        )
    else:
        result["verdict"] = "PASS"
        result["reason"] = (
            "all review sequences comply with M7.4 step 4.6 closure state machine"
        )
    return result


def _task_routing_exempt(task_id, routing_table):
    """FIX-174 R1 (P0-3): heuristic — is this task's type routing-exempt (—)?

    The plan-tracker has no task-type column, so the routing cell cannot be
    looked up directly. We infer the task type from the evidence-log row
    (its type + description cells) and check whether any exempt task-type
    label — i.e. a routing-table key whose "后置审查 Agent(s)" cell is — —
    appears in that text. Pure review-type tasks (代码审查 / 设计审查 /
    需求审查 / 测试审查 / 发布审查 / 复盘审查 / 需求澄清 / 任务模糊 /
    性能优化 / 部署/运维) have no post-review agent, so a NEEDS_CHANGE
    terminal is legitimate (the review itself IS the deliverable).

    Returns True if the inferred task type matches an exempt routing key.
    """
    _evidence_task_type_index = _sources.task_type_index
    if not routing_table:
        return False
    # Collect the exempt routing keys (post-review cell == —).
    exempt_types = {label.strip() for task_type, cell in routing_table.items()
                    if _is_post_review_exempt(cell) for label in task_type.split("/")}
    if not exempt_types:
        return False
    blob = _evidence_task_type_index().get(task_id, "")
    if not blob:
        return False
    for etype in exempt_types:
        if etype and etype.lower() in blob:
            return True
    return False


def _live_completed_task_ids():
    """FIX-278 F-1 (DESIGN R0): terminal-state set over the STATUS COLUMN.

    State-column semantic predicate (``_status_is_completed_cell``: ``✅`` /
    ``已完成`` / bare ``完成(…)`` completion forms, with explicit active-marker
    exclusion) over the task rows — NEVER a whole-row substring scan: a
    description mentioning 已完成 must not mark an ACTIVE task terminal (BC-2:
    real current-work gap must stay FAIL), and a ``✅ 完成 (date)`` status cell
    must mark a completed task (its legacy V2/V5 形态 must be eligible for the
    L-A/L-B WARN downgrade).

    Row source: ``task_priority.parse_task_dependencies`` (FIX-251-hardened)
    covers BOTH header-indexed priority tables and the headerless
    ``### 最近完成（本会话提交窗口）`` task tables (the live plan-tracker's
    second task surface — ``parse_task_table_rows`` alone misses those rows,
    which would silently keep legacy FAILs on completed window-table tasks).

    Parse failure → empty set (fail-safe: nothing is downgraded; a fragile
    tracker keeps legacy findings as FAIL rather than masking them).
    """
    done, _active = _live_task_completion_sets()
    return done if done is not None else set()


def _live_task_completion_sets():
    """FIX-355: one live-tracker row scan → ``(completed_ids, active_ids)``.

    The FIX-278 F-1 row scan (see ``_live_completed_task_ids`` for the row
    source and the state-column predicate contract) split into BOTH terminal
    sets: ``_live_completed_task_ids`` delegates here for the completed half,
    and the archive merge needs the ACTIVE half to honour live-row authority
    (a task the tracker still shows as ⏳ must never be exempted by a stale
    archive row — the FIX-341 archive-index resolution order, "hot-table row
    authoritative", applied to the terminal-state gate).

    Parse failure / missing tracker → ``(None, None)`` — the explicit
    live-state-UNKNOWN signal. Callers must NOT read that as "no active rows":
    treating unknown as empty would let the archive gate exempt current work on
    a fragile tracker, whereas the pre-FIX-355 fail-safe keeps such findings
    as FAIL (nothing is downgraded when the tracker cannot be read).
    """
    SAMPLE_PATH = _sources.plan_path()
    _status_is_completed_cell = _sources.is_completed
    if not SAMPLE_PATH.is_file():
        return None, None
    try:
        from task_priority import parse_task_dependencies  # peer, stdlib-only
        deps = parse_task_dependencies(SAMPLE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return None, None
    done, active = set(), set()
    for dep in deps or []:
        task_id = str(getattr(dep, "task_id", "") or "").strip()
        if not task_id:
            continue
        status = str(getattr(dep, "status", "") or "")
        if _status_is_completed_cell(status):
            done.add(task_id)
        else:
            active.add(task_id)
    return done, active


# FIX-355: archive Task-index parsing (see ``_archived_completed_task_ids``).
# The section heading is load-bearing — the other index sections share the row
# shape; the ID cell shape mirrors ``task_priority._ID_CELL_RE``.
_ARCHIVE_TASK_SECTION_HEADING = "## Task 索引"
_ARCHIVE_TASK_ID_RE = re.compile(r"^[A-Z]+-\d+$")


def _archived_completed_task_ids():
    """FIX-355: archived-completed task IDs from the archive Task index.

    Check 30 V2's L-A rule (leading round gap on a CLOSED task, FIX-278 G2)
    gates on ``task_id in completed``, and until FIX-355 that set derived from
    the LIVE plan-tracker only. Once ``archive.py`` migrates a task row out,
    the task vanishes from the tracker while its review chain stays in the
    evidence-log — so a genuinely closed task's historical leading gap flipped
    back to FAIL. Live blocker (REL-080): REL-078's "missing R[0]" re-appeared
    after the 0.83.0 archive migration moved its tracker row away. Archival is
    itself terminal-state proof (归档语义 = 完结入册, not "never existed"), so
    the archive Task index is a second completed-source for the SAME per-task
    terminal predicate the live path uses.

    Predicate (FIX-358 C-02): a UNION of two conservative archive parsers.
      1. The shared ``_status_is_completed_cell`` (FIX-278 F-1 state-cell
         terminal test; already exposed via ``_SHARED_NAMES`` — zero new
         imports) stays PRIMARY: it reads the state COLUMN, so a leading
         ``完成 (date)`` assertion is terminal even when the prose carries a
         negative-looking token — live REL-078's cell reads
         ``完成 (2026-09-17)——…候选 `3f4c534`…`` where 候选 names the released
         CANDIDATE COMMIT, a cell FIX-341's veto list would wrongly reject.
      2. ``task_priority`` FIX-341's ``parse_archive_index_completed_ids``
         (same load-bearing ``## Task 索引`` boundary) is UNIONED in: the
         state-cell fallback (``完成\\s*(?:[（(]|$)`` — 完成 followed by
         whitespace-then-bracket or end-of-cell) cannot see the archive
         prose forms ``完成 + …`` / ``完成——…`` / ``完成/…``, the release
         forms ``已交付 (…)`` / ``已发布 …`` (no 完成-bracket adjacency at
         all), or a narrative-terminal row like FIX-263's
         ``设计定稿 (…)——…每链完成后…`` — 13 verified-closed IDs (3.5% of the
         index) misjudged non-terminal (review-FIX-355-CODE-R0 C-02, V-8
         three forms). Cell normalization was rejected: those forms are not
         reachable without widening the SHARED live predicate (已交付/已发布
         markers), whose blast radius is every F-1/V1 consumer. The FIX-341
         parser answers a different question (is a *dependency* satisfied?)
         and is conservative in the opposite direction: its negative-marker
         veto list (候选/未完成/待执行/…) only shrinks its own output, so the
         union is monotone-additive — measured on the real index it adds
         exactly the 13 verified-closed IDs and nothing else.

    Scope: rows inside the ``## Task 索引`` section only — the boundary is
    load-bearing (the Decision/Risk/Evidence index tables share the
    ``| PREFIX-NNN | … |`` row shape but are not tasks). A row qualifies when
    its first cell is a bare ``PREFIX-NNN`` ID and its 状态 cell tests terminal
    (arm 1); the FIX-341 arm additionally accepts a bold ``**PREFIX-NNN**`` ID
    cell (its ``_strip_markdown`` — a known-arm-only widening, C-06 notes the
    divergence, direction-safe here).

    Fail-closed / zero-regression: a missing or unreadable index (or any parse
    failure) yields an empty set, so the exemption gate reduces to exactly the
    live-tracker set — i.e. pre-FIX-355 behavior. Read-only: the archive index
    is never written.
    """
    GOVERNANCE_DIR = _sources.governance_dir()
    _status_is_completed_cell = _sources.is_completed
    if not GOVERNANCE_DIR.is_dir():
        return set()
    index_path = GOVERNANCE_DIR / "archive" / "index.md"
    try:
        if not index_path.is_file():
            return set()
        text = index_path.read_text(encoding="utf-8")
    except (IOError, OSError, ValueError):
        # FIX-358 C-03: UnicodeDecodeError (⊂ ValueError) — a non-UTF-8 index
        # must fall back to the empty set per the contract above ("any parse
        # failure yields an empty set"), not raise out of the helper (V-11).
        # Same catch tuple as task_priority.read_archive_index_completed_ids
        # (FIX-341 precedent).
        return set()
    completed = set()
    in_task_section = False
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if line.startswith("#"):
            in_task_section = (line == _ARCHIVE_TASK_SECTION_HEADING)
            continue
        if not in_task_section or not line.startswith("|"):
            continue
        # ``| REL-078 | 完成 (…) | 0.82.0 | path |`` → ['', 'REL-078', '完成 (…)',
        # …] — ID cell at index 1, 状态 cell at index 2. The separator row
        # (``|---|---|``) and the header row both fail the ID-cell regex.
        cells = [c.strip() for c in line.split("|")]
        if len(cells) < 4:
            continue
        task_id = cells[1]
        if not _ARCHIVE_TASK_ID_RE.match(task_id):
            continue
        if _status_is_completed_cell(cells[2]):
            completed.add(task_id)
    # FIX-358 C-02: union with the FIX-341 dependency-resolution parser (peer,
    # stdlib-only, pure text in → frozenset out, never raises). Direction-safe:
    # it only ADDS archived-terminal ids (its negative-marker veto list shrinks
    # its own output), the live-active veto stays upstream at the ``closed``
    # merge, and an unreadable index never reaches this line.
    from task_priority import parse_archive_index_completed_ids
    completed |= parse_archive_index_completed_ids(text)
    return completed


def _collect_live_review_sequences():
    """Back-compat 2-tuple face of the live review scan (FIX-355 callers).

    FIX-657 added raw entries + the B1 roots flag for the fuse face — those
    ride on :func:`_collect_live_review_sequences_full`; existing callers
    keep the (sequences, completed) contract unchanged.
    """
    sequences, completed, _raw_entries, _roots_differ = \
        _collect_live_review_sequences_full()
    return sequences, completed


def _collect_live_review_sequences_full():
    """Scan evidence-log + .governance/review-*.md for review sequences.

    Returns (sequences_dict, completed_set, raw_entries, roots_differ). The
    completed set stays the LIVE plan-tracker terminal set — the archive Task
    index is merged separately, in ``check_review_closure``, and only into the
    terminal-state EXEMPTION gate (``closed``, FIX-355); the V1 breach arm
    keeps consuming this live-only set. ``raw_entries`` feeds the FIX-690
    segment-counting face; ``roots_differ`` is the B1 same-origin rule
    (GOVERNANCE_DIR's parent must resolve to EVIDENCE_PATH's grandparent).
    """
    GOVERNANCE_DIR = _sources.governance_dir()
    SAMPLE_PATH = _sources.plan_path()
    EVIDENCE_PATH = _sources.evidence_path()
    current = _aggregate_reviews(GOVERNANCE_DIR)
    review_entries = []
    legacy_files = []
    completed = set()

    # Plan-tracker: collect completed task ids — STATE-COLUMN terminal
    # predicate (F-1: ``_status_is_completed_cell`` — ✅/已完成/完成(… forms
    # with active-marker exclusion). The old whole-row substring scan both
    # missed "✅ 完成 (date)" status cells and mis-marked rows whose
    # DESCRIPTION mentions 已完成 — the divergence FIX-278 G2 must not carry.
    if SAMPLE_PATH.is_file():
        try:
            completed = _live_completed_task_ids()
        except Exception:
            completed = set()

    # Evidence-log: REVIEW-{id}[-R{n}] rows.
    if EVIDENCE_PATH.is_file():
        try:
            content = EVIDENCE_PATH.read_text(encoding="utf-8")
        except (IOError, OSError):
            content = ""
        row_lines = [(l, "hot") for l in content.split("\n")]
        # FIX-410b: cold-layer REVIEW rows join the SAME row scan (FEAT-076
        # verbatim migration preserved the date column) so an archived round
        # contributes its historical date — the V1/V5 pre-FIX-174 exemption
        # (terminal-round date predicate, FIX-233) was unreachable for chains
        # whose only dated row migrated cold (live RCA 2026-09-29: REL-058
        # R0=BLOCKED — the historical report file carries no date field; the
        # archived row carries 2026-07-17). A broken cold read must never
        # take the closure check down — the hot face still reports.
        # FIX-413: each row carries its CHANNEL (hot evidence-log row vs
        # cold archived row) so the V1 re-spawn arm can tell a cold-only
        # dateless chain (pre-era historical residue) from live work.
        try:
            row_lines.extend(
                (l, "cold") for l in _cold_review_evidence_lines())
        except Exception:  # noqa: BLE001
            pass
        for line_index, (line, row_channel) in enumerate(row_lines):
            stripped = line.strip()
            if not stripped.startswith("|"):
                continue
            parts = [p.strip() for p in stripped.split("|")]
            if len(parts) < 8:
                continue
            if not current.legacy_row(stripped):
                continue
            evd_id = parts[1]
            raw_ids = parts[2]
            body_missing = []
            if len(parts) > 5:
                try:
                    import evidence_body
                    if (evidence_body.find_pointer(parts[4])
                            or evidence_body.find_pointer(parts[5])):
                        resolved = evidence_body.resolve_row_fields(
                            parts[4], parts[5], EVIDENCE_PATH.parent)
                        parts[4] = resolved["description"]
                        parts[5] = resolved["fact_basis"]
                        if resolved["issues"]:
                            body_missing = [
                                issue.get("text") or "外置正文缺失"
                                for issue in resolved["issues"]]
                except ImportError:
                    pass
            conclusion = ""
            # Conclusion often lives in notes / tail columns.
            for part in parts[3:]:
                conclusion = _normalize_review_conclusion(part)
                if conclusion:
                    break
            # FIX-174 R1 (P0-2): pull the row's ISO date so the V2 historical
            # exemption can tell pre-FIX-173 naming residue from a real breach.
            row_date = ""
            for part in parts[3:]:
                m_date = re.match(r"^(\d{4}-\d{2}-\d{2})$", part)
                if m_date:
                    row_date = m_date.group(1)
                    break
            # An EVD may reference a formal review but cannot supply another verdict for it.
            if raw_ids in current.ids:
                continue
            # Match REVIEW-{id}[-R{n}] shape in evd_id or raw_ids.
            candidate_ids = []
            for cand in (evd_id, raw_ids):
                for m in re.finditer(r"REVIEW-[A-Z]+-\d+(?:-R\d+)?", cand):
                    candidate_ids.append(m.group(0))
            if not candidate_ids:
                continue
            for cid in candidate_ids:
                task_id, _round = _normalize_review_round(cid)
                if task_id is None:
                    continue
                # FIX-392: read-side chain attribution from the chain-named
                # canonical report reference in the row (write side stays
                # task+round; nothing here widens the row contract).
                chain, chain_round = _review_chain_attribution(
                    task_id, stripped)
                review_entries.append({
                    "id": cid,
                    "task_ref": task_id,
                    "conclusion": conclusion or "UNKNOWN",
                    "blocker_evidence": _parse_unresolved_blockers_fields(
                        parts[3:],
                        pre_whitelist=_predates_blocker_whitelist(row_date)),
                    "date": row_date,
                    # FIX-413: row channel (hot evidence-log vs cold
                    # archived) — consumed by the V1 cold-only dateless
                    # historical downgrade.
                    "channel": row_channel,
                    # D11a (FEAT-148): explicit body-missing disclosures
                    # ride the entry; the channel classification above stays
                    # untouched ("hot"/"cold") so cold-only downgrade arms
                    # keep their exact predicate.
                    "body_missing": body_missing,
                    "body_missing_key": "%s:%d" % (row_channel, line_index),
                    # FIX-291 R1 (DESIGN-R0 P2-1 / CODE-R0 P2-2): the row
                    # channel classifies by the machine marker so a
                    # current-format ROW contribution ranks machine(2) and
                    # breaks a provably-historical round classification —
                    # same as a machine FILE contribution (the merge-rank
                    # docstring contract now holds for both channels).
                    "source_format": (
                        "machine" if REVIEW_MACHINE_ROW_MARKER in stripped
                        else "unknown"),
                    "chain": chain,
                    "chain_round": chain_round,
                })

    # .governance/review-*.md files.
    gov_dir = GOVERNANCE_DIR
    if gov_dir.is_dir():
        for rf in gov_dir.glob("review-*.md"):
            name = rf.name
            if not current.legacy_file(name):
                continue
            m_legacy = _LEGACY_REVIEW_FILE_RE.match(name)
            if m_legacy:
                legacy_files.append({"file": name, "task_ref": m_legacy.group(1)})
                continue
            # New-format review-{id}-R{n}.md or review-{id}.md, plus the
            # FIX-314 namespaced review-{id}-R{n}-{slug}.md (FIX-344: the
            # namespaced file feeds the SAME (task, round) aggregate — the
            # duplicate-round merge below keeps its most-terminal conclusion).
            parsed = _match_review_file_name(name)
            if parsed is None:
                continue
            task_id, round_n, _slug = parsed
            # Read conclusion from file content.
            conclusion = "UNKNOWN"
            source_format = "unknown"
            fc = ""  # FIX-392: stays bound when the read fails (attribution below)
            try:
                fc = rf.read_text(encoding="utf-8")
                if not current.legacy_file(name, fc):
                    continue
                conclusion = _extract_review_conclusion_from_text(fc)
                blocker_evidence = _parse_unresolved_blockers_fields(fc.splitlines())
                # FIX-291 / FIX-281①: file-format (provenance) classification
                # so Check 30 V2/V5 can tell pre-FIX-174 file residue from
                # current machine-format records:
                #   machine       — review-record CLI output (first-line marker);
                #   historical    — pre-FIX-174 handwritten report: no machine
                #                   marker AND no machine ``- date:`` field
                #                   (this repo: 29 files, e.g. review-REL-007.md);
                #   machine_format — dated but not CLI-written (handwritten in
                #                   the current format — stays fully enforced).
                if REVIEW_MACHINE_FILE_MARKER in fc:
                    source_format = "machine"
                elif not REVIEW_FILE_DATE_RE.search(fc):
                    source_format = "historical"
                else:
                    source_format = "machine_format"
            except (IOError, OSError):
                blocker_evidence = _parse_unresolved_blockers_fields([])
            cid = f"REVIEW-{task_id}-R{round_n}" if round_n else f"REVIEW-{task_id}"
            # FIX-392: the mirror body carries the canonical chain-named
            # report reference (``- report:`` line) — same read-side
            # derivation as the row channel so both channels attribute the
            # record to the same review chain.
            chain, chain_round = _review_chain_attribution(task_id, fc)
            review_entries.append({
                "id": cid,
                "task_ref": task_id,
                "conclusion": conclusion,
                "blocker_evidence": blocker_evidence,
                "source_format": source_format,
                # FIX-413: a live .governance/review-*.md file is a HOT-face
                # contribution (its presence makes the chain non-cold for
                # the V1 historical downgrade).
                "channel": "file",
                "chain": chain,
                "chain_round": chain_round,
            })

    for record in current.current:
        identity = record.candidate.identity
        chain, chain_round = _review_chain_attribution(identity.task, record.file.text)
        # FIX-657 (addendum-1 §10.3): carry the ledger timestamp, the receipt
        # file name, the verified loop binding (gate/unit) and the
        # awaiting_user flag so the fuse face can judge escalation and
        # recovery records without re-reading the ledger.
        _payload = record.candidate.payload or {}
        _binding = _payload.get("loop_binding") or {}
        _event = getattr(record.candidate, "event", None) or {}
        _entry = {
            "id": record.candidate.payload["review_id"], "task_ref": identity.task,
            "registered_round": identity.round, "conclusion": record.file.verdict,
            "blocker_evidence": _parse_unresolved_blockers_fields(record.file.text.splitlines()),
            "source_format": "machine", "date": record.file.date, "channel": "file",
            "chain": chain, "chain_round": chain_round,
            "filename": getattr(identity, "filename", None),
        }
        if isinstance(_binding, dict) and _binding.get("gate"):
            _entry["gate"] = str(_binding["gate"])
            if _binding.get("unit"):
                _entry["unit"] = str(_binding["unit"])
        if _payload.get("awaiting_user"):
            _entry["awaiting_user"] = True
        for _line_field in LINE_MARKER_FIELDS:
            if _line_field in _payload:
                _entry[_line_field] = _payload[_line_field]
        if isinstance(_event, dict) and _event.get("timestamp"):
            _entry["ledger_ts"] = _event["timestamp"]
        review_entries.append(_entry)
    sequences = _build_review_sequence(review_entries, legacy_files=legacy_files)
    for issue in current.issues:
        seq = sequences.setdefault(issue["task_ids"], {"rounds": {}, "max_round": -1})
        seq.setdefault("identity_issues", []).append(issue)
    try:
        roots_differ = (
            os.path.realpath(str(GOVERNANCE_DIR.parent))
            != os.path.realpath(str(EVIDENCE_PATH.parent.parent)))
    except Exception:  # noqa: BLE001 - never fail the check on root compare
        roots_differ = False
    return sequences, completed, review_entries, roots_differ


# FIX-260 / REQ-107 (ADR-017 R1 finding N1, realized): Check 30c — machine
# provenance + revisit-field assertions over REVIEW evidence rows and
# review-*.md files.
#
# Effective date: records dated BEFORE this are legacy (all 0.74.x-and-earlier
# handwritten REVIEW rows/files are pre-rule residue, same judgment pattern as
# FIX173_NAMING_NORMALIZATION_DATE / FIX174_NORMALIZATION_DATE) and are never
# judged. Records without a parseable date: FEAT-089 / DEC-146 ② tightened
# the inherited "undated → not judged" (V6d pattern) stance to "undated →
# WARN" — an unprovable-pre-effective-date record can no longer silently
# escape the judgment face (WARN never enters all_issues).
REQ107_MACHINE_PROVENANCE_DATE = date(2026, 8, 22)

# FEAT-089 / DEC-146 ② — the registered escalation batch is DELIVERED: V7
# (missing machine-source marker) and V8 (missing machine next_round revisit
# field) findings are FAIL from 0.97.0 onward. Single-direction ratchet
# (WARN→FAIL), never back. The escalation CONDITIONS (exemption-honored
# coverage 100% sustained over ≥2 released versions) are recomputable from
# stats["escalation"] on every run — the decision face stays transparent
# after the flip.
PROVENANCE_FAIL_ESCALATION_VERSION = "0.97.0"

# DEC-146 ④ — the unforgeable side record (change-triage style JSON): pins
# the exemption list's canonical sha256 + the escalation-basis snapshot.
# Check 30c asserts side-record hash == live-registry hash every run; a
# drifted/hand-edited list (or a missing/malformed side record) is an
# EXEMPTION-SIDE-RECORD FAIL — silent exemption-list drift is impossible.
REVIEW_EXEMPTIONS_SIDE_RECORD = (
    Path(__file__).resolve().parent / "review_exemptions_30c.json")

# Machine-source markers — the exact fixed strings review_record.py emits
# (_evidence_row description, L241) and the review-file first line (L204).
# A handwritten row/file can of course copy the marker text; distinguishing
# that requires an unforgeable side record (change-triage style JSON) and is
# registered as the escalation path in the FIX-260 decision-log entry.
REVIEW_MACHINE_ROW_MARKER = "review-record CLI 机器写入"
REVIEW_MACHINE_FILE_MARKER = "machine-written by review-record"
REVIEW_NEXT_ROUND_FIELD_RE = re.compile(r"next_round:\s*REVIEW-")
_REVIEW_FILE_NAME_RE = re.compile(
    r"^review-([A-Z]+-\d+)(?:-R(\d+))?\.md$", re.IGNORECASE)
# FIX-344 (review-FIX-314-CODE-R0 P2-1): namespaced second-reviewer records
# (FIX-314) — ``review-{task}-R{n}-{slug}.md`` where slug is the LOWERCASE
# reviewer slug (``review_record._reviewer_slug``) and the ``-R{n}`` segment
# is ALWAYS present (the CLI never writes a round-less namespaced name).
# Case-sensitive ON PURPOSE: the historical ROLE-token file shape
# (``review-FEAT-002-CODE-R0.md``, uppercase tail) must stay OUTSIDE the
# machine-record name shape — reclassifying those ~150 live files would flip
# the Check 30 V1-V6 and 30c files_unmatched baselines.
_REVIEW_FILE_NAMESPACED_RE = re.compile(
    r"^review-([A-Z]+-\d+)-R(\d+)-([a-z0-9](?:[a-z0-9-]*[a-z0-9])?)\.md$")
# FIX-344: a slug-suffixed record id in an evidence ID cell —
# ``REVIEW-{task}-R{n}-{SLUG}`` (review_record writes the slug UPPERCASE in
# the mirrored evidence id). Group 1 = the canonical id prefix, group 2 = the
# reviewer slug; the canonical prefix is what every existing row scan sees.
_REVIEW_ROW_ID_SLUG_TAIL_RE = re.compile(
    r"(REVIEW-[A-Z]+-\d+-R\d+)-([A-Z0-9](?:[A-Z0-9-]*[A-Z0-9])?)")
_REVIEW_ROW_ID_FINDITER_RE = re.compile(r"REVIEW-[A-Z]+-\d+(?:-R\d+)?")
REVIEW_FILE_DATE_RE = re.compile(r"^- date: (\d{4}-\d{2}-\d{2})\s*$", re.MULTILINE)


def _match_review_file_name(name):
    """FIX-344: parse a machine review-record filename (suffix-aware).

    Returns ``(task_id, round_n, slug_or_None)`` for the canonical shape
    (``review-{task}-R{n}.md`` / legacy ``review-{task}.md``) and the FIX-314
    namespaced shape (``review-{task}-R{n}-{slug}.md``); None for everything
    else (``-v*`` legacy files, ROLE-token names, prose-named files — those
    stay in the files_unmatched bucket).
    """
    m = _REVIEW_FILE_NAME_RE.match(name)
    if m:
        return m.group(1), int(m.group(2) or 0), None
    m = _REVIEW_FILE_NAMESPACED_RE.match(name)
    if m:
        return m.group(1), int(m.group(2)), m.group(3)
    return None


def _released_versions_since(day, releases_dir=None):
    """FEAT-089 / DEC-146 ②: released versions on/after ``day`` — the
    machine-readable half of the escalation condition (exemption-honored
    coverage 100% × ≥2 released versions).

    Source: the plugin's declarative release ledger
    (``core/releases/*.json`` — same authority ``archive.py`` reads, never
    the host root). A manifest counts when its (effective) lifecycle_state
    is ``released``, it is not withdrawn, and its first parsable
    ``events[].recorded_at`` date is on/after ``day``. Single-file parse
    failures are skipped fail-open (a corrupt manifest must never fake the
    count upward). Coverage boundary, disclosed: the ledger physically
    starts at 0.62.0 — pre-0.62 releases are not machine-countable here,
    so the count is a LOWER BOUND (the fail-closed direction for a "≥2"
    threshold).

    ``releases_dir`` overrides the default location (tests inject fixture
    ledgers here).
    """
    if releases_dir is None:
        releases_dir = (
            Path(__file__).resolve().parents[2] / "core" / "releases")
    try:
        paths = sorted(Path(releases_dir).glob("*.json"))
    except OSError:
        return 0
    count = 0
    for path in paths:
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue  # fail-open: never blocks, never inflates
        if not isinstance(manifest, dict):
            continue
        effective = manifest.get("effective_state")
        state = None
        if isinstance(effective, dict):
            state = effective.get("lifecycle_state") or None
        if not state:
            state = manifest.get("lifecycle_state")
        withdrawn = bool(manifest.get("withdrawn")) or (
            isinstance(effective, dict)
            and bool(effective.get("withdrawn")))
        if state != "released" or withdrawn:
            continue
        recorded = None
        for event in manifest.get("events") or ():
            if not isinstance(event, dict):
                continue
            ts = event.get("recorded_at")
            if not isinstance(ts, str):
                continue
            try:
                recorded = date.fromisoformat(ts[:10])
                break
            except ValueError:
                continue
        if recorded is None or recorded < day:
            continue
        count += 1
    return count


def _verify_exemptions_side_record():
    """DEC-146 ④: assert the side record still pins the live exemption list.

    Returns ``(verified: bool, detail: dict)``. Verified ⇔ the side-record
    JSON exists, parses, and its ``exemptions_sha256`` equals the canonical
    sha256 of ``exception_registry.REVIEW_PROVENANCE_EXEMPTIONS``. Any miss
    (missing file / bad JSON / hash mismatch / malformed registry entries)
    → verified=False with a human-readable ``reason`` — the caller turns
    that into an EXEMPTION-SIDE-RECORD FAIL (fail-closed: a drifted list
    must never silently absorb violations).
    """
    detail = {"path": str(REVIEW_EXEMPTIONS_SIDE_RECORD),
              "exemptions_sha256": None, "verified": False, "reason": ""}
    try:
        import exception_registry
    except ImportError:
        detail["reason"] = (
            "exception_registry unavailable — cannot verify the exemption "
            "side record")
        return False, detail
    live_sha = exception_registry.review_provenance_exemptions_sha256()
    _entries, reg_errors = \
        exception_registry.load_review_provenance_exemptions()
    detail["exemptions_sha256"] = live_sha
    if reg_errors:
        detail["reason"] = (
            "exemption registry malformed (fail-closed): "
            + "; ".join(reg_errors))
        return False, detail
    try:
        doc = json.loads(
            REVIEW_EXEMPTIONS_SIDE_RECORD.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        detail["reason"] = (
            "side record unreadable/missing ({0}) — the DEC-146 ④ "
            "unforgeable side record must ship beside the escalation".format(
                exc))
        return False, detail
    pinned = doc.get("exemptions_sha256") if isinstance(doc, dict) else None
    if pinned != live_sha:
        detail["reason"] = (
            "side-record exemptions_sha256 {0!r} != live registry hash "
            "{1!r} — the exemption list drifted from the DEC-registered "
            "side record (re-register via a DEC + side-record regen; "
            "hand-editing the list is not a sanctioned path)".format(
                pinned, live_sha))
        return False, detail
    detail["verified"] = True
    return True, detail


def check_review_machine_provenance(review_rows=None, review_files=None,
                                    releases_dir=None):
    """FIX-260 / REQ-107 + FEAT-089 (DEC-146 ② escalation batch): Check 30c.

    V7 (machine provenance): a REVIEW evidence row dated on/after
    ``REQ107_MACHINE_PROVENANCE_DATE`` that lacks the review-record CLI row
    marker, or a CLI-format ``review-{task}-R{n}.md`` file dated on/after the
    effective date without the machine-written first line → FAIL
    (escalated from WARN by FEAT-089 / DEC-146 ②: the registered condition
    — exemption-honored coverage 100% sustained over ≥2 released versions —
    was met; single-direction ratchet). Rows registered in the DEC
    exemption list (DEC-146 ② / DEC-321 first cohort: REVIEW-FIX-256/
    258-CODE-R0, both written ON the effective date) are absorbed — no
    finding, counted in ``stats["rows_exempted"]``; the historical rows
    themselves are never rewritten or backfilled (DEC-321 禁补录).

    V8 (revisit-field contract): a NEEDS_CHANGE record dated on/after the
    effective date whose corresponding review file lacks the machine
    ``next_round: REVIEW-...`` field — or has no file at all → FAIL
    (escalated with V7). FIX-344: a slug-suffixed record id
    (``REVIEW-{task}-R{n}-{SLUG}``, the FIX-314 second-reviewer shape) is
    judged against its OWN namespaced file ``review-{task}-R{n}-{slug}.md`` —
    the canonical sibling of the round's FIRST reviewer is never borrowed
    (that borrow manufactured a false "lacks the field" finding for every
    compliant second-half NEEDS_CHANGE).

    V6d (FEAT-089 / DEC-146 ② tightening): an undated REVIEW row / CLI-named
    review file → WARN (was: silently not judged). An unknown date is not a
    provable machine-source violation (hence WARN, never FAIL), but it can
    no longer silently escape the judgment face. WARN never enters
    all_issues / exit codes (DEC-146 ③ accepted baseline preserved).

    EXEMPTION-SIDE-RECORD (DEC-146 ④): the side record's pinned sha256
    must equal the live exemption registry's canonical hash on every run —
    a drifted, hand-edited, malformed, or missing side record → FAIL
    (fail-closed).

    FIX-291 / FIX-281⑧ row classification (unchanged): V7/V8 row judgments
    anchor on the ID COLUMN — an EVD-/RECO-/TRIAGE- row that MENTIONS a
    REVIEW id is a cross-reference (``stats["rows_non_review"]``), never
    judged. V8 provenance discharge: a valid R+1 record dated on/after the
    NEEDS_CHANGE record discharges the 复审必达 obligation (REL-070).

    The escalation decision face is recomputable from
    ``stats["escalation"]``: coverage_raw / coverage_exemption_honored
    (numerator + denominator + pct), releases_since_effective_date
    (release ledger), condition_met — DEC-146 ②'s "100% × ≥2 releases"
    is explicitly re-derivable from the output.

    Args:
      review_rows: list of raw evidence-log row strings (fixture path). When
        None, the live evidence-log is scanned.
      review_files: dict {filename: content} (fixture path). When None, the
        live ``.governance/review-*.md`` files are scanned.
      releases_dir: override for the release-ledger directory (tests inject
        fixture ledgers; default = the plugin's core/releases).

    Returns dict: {verdict ∈ {"PASS", "WARN", "FAIL", "no-verdict"},
    reason, violations (FAIL tier: V7/V8/EXEMPTION-SIDE-RECORD),
    warnings (WARN tier: V6d undated), stats}. Never raises.
    """
    GOVERNANCE_DIR = _sources.governance_dir()
    EVIDENCE_PATH = _sources.evidence_path()
    result = {
        "verdict": "no-verdict",
        "reason": "",
        "violations": [],
        "warnings": [],
        "stats": {
            "rows_scanned": 0, "rows_judged": 0, "rows_undated": 0,
            "rows_machine": 0, "rows_non_review": 0, "rows_exempted": 0,
            "files_scanned": 0, "files_judged": 0, "files_undated": 0,
            "files_machine": 0, "files_exempted": 0,
            "files_legacy_skipped": 0, "files_unmatched": 0,
        },
    }
    violations = result["violations"]
    warnings = result["warnings"]
    stats = result["stats"]

    def _exemption_matches(rule, task_id, record_date, face):
        """DEC-146 ② exemption lookup (exact keys). Never raises — a
        registry that cannot be consulted matches nothing (fail-closed:
        the side-record assertion carries the failure)."""
        try:
            import exception_registry
        except ImportError:
            return None
        try:
            return exception_registry.match_review_provenance_exemption(
                rule, task_id, record_date, face=face)
        except Exception:
            return None

    from review_identity import is_review_backup
    current = _aggregate_reviews(GOVERNANCE_DIR) if review_rows is None and review_files is None else None
    formal_files = {}
    formal_rows = {}

    # ── Collect rows (fixture or live) ──────────────────────────────────
    rows = review_rows
    if rows is None:
        rows = []
        if EVIDENCE_PATH.is_file():
            try:
                content = EVIDENCE_PATH.read_text(encoding="utf-8")
            except (IOError, OSError):
                content = ""
            rows = [ln for ln in content.split("\n") if ln.strip().startswith("|")]

    # ── Collect files (fixture or live) ─────────────────────────────────
    files = review_files
    if files is None:
        files = {}
        if GOVERNANCE_DIR.is_dir():
            for rf in sorted(GOVERNANCE_DIR.glob("review-*.md")):
                if is_review_backup(rf.name) or (current and not current.legacy_file(rf.name)):
                    continue
                try:
                    files[rf.name] = rf.read_text(encoding="utf-8")
                except (IOError, OSError):
                    continue

    files = {name: text for name, text in files.items() if not is_review_backup(name)}
    if current is not None:
        rows = [line for line in rows if current.legacy_row(line)]
        files = {name: text for name, text in files.items() if current.legacy_file(name, text)}
        for record in current.current:
            identity = record.candidate.identity
            name = identity.filename
            files[name] = record.file.text
            formal_files[name] = (identity.task, identity.round, None)
            if record.row.path == ".governance/evidence-log.md":
                rows.append(record.row.text)
                formal_rows[record.row.text] = identity
        archived_closed = set()
        if any(issue.get("archived_row") for issue in current.issues):
            done, active = _live_task_completion_sets()
            if active is not None:
                archived_closed = done | (_archived_completed_task_ids() - active)
        for issue in current.issues:
            # V7/V8 have always judged hot rows and current files. Disclose a
            # sole surviving archived row of a demonstrably closed task, without
            # promoting its unverified historic verdict into either live index.
            historical = issue.get("archived_row") and issue["task_ids"] in archived_closed
            findings = warnings if historical else violations
            findings.append({"rule": "REVIEW_IDENTITY", "task_id": issue["task_ids"], "reason": issue["reason"]})

    def _file_date(text):
        m = REVIEW_FILE_DATE_RE.search(text or "")
        if not m:
            return None
        try:
            return date.fromisoformat(m.group(1))
        except ValueError:
            return None

    def _lookup_review_file(task_id, round_n, slug=None):
        """Find the machine-format review file content for task+round.

        FIX-344: a slug-suffixed record id (``REVIEW-{task}-R{n}-{SLUG}``)
        binds a row to its OWN namespaced file — the canonical sibling is
        never borrowed for another reviewer's record (the review-FIX-314-R0
        false-WARN shape: the second half's NEEDS_CHANGE was judged against
        the first half's APPROVED file). ``slug=None`` keeps the legacy
        canonical-only candidate list (pre-FIX-314 rows).
        """
        candidates = []
        if slug:
            candidates.append("review-{0}-R{1}-{2}.md".format(
                task_id, round_n, slug.lower()))
        elif round_n and round_n > 0:
            candidates.append("review-{0}-R{1}.md".format(task_id, round_n))
        else:
            candidates.append("review-{0}-R0.md".format(task_id))
            candidates.append("review-{0}.md".format(task_id))
        for name in candidates:
            if name in files:
                return name, files[name]
        # Case-insensitive fallback (file names may vary by case).
        lowered = {k.lower(): (k, v) for k, v in files.items()}
        for name in candidates:
            hit = lowered.get(name.lower())
            if hit:
                return hit
        return None, None

    # ── FIX-291 / FIX-281⑧: round-record index (V8 provenance) ─────────
    # (task_id, round) -> [record, …] where each record is
    # {"date": date|None, "valid": bool} over new-format review files +
    # ID-column-anchored evidence rows. A NEEDS_CHANGE record is discharged
    # ONLY by a VALID R+1 record dated on/after the NEEDS_CHANGE record
    # (R1, DESIGN-R0 P2-2 / CODE-R0 P3-3: an older same-numbered historical
    # round — task+round naming collision — or an UNKNOWN-conclusion record
    # is not a proven revisit; live REL-070 same-number overwrite keeps its
    # discharge: R1 records are dated and conclusive). R2 (CODE-R1 P3-5 ≡
    # DESIGN-R1 P3-R1-b): records are kept PER-RECORD and the discharge is
    # an exists-one test — merging max-date + OR-valid across records could
    # combine a valid-but-older record with a newer UNKNOWN one into a
    # discharge no single record justifies.
    known_rounds = {}

    def _index_record(tid, rnd, rec_date=None, valid=False):
        known_rounds.setdefault(
            (tid, rnd), []).append({"date": rec_date, "valid": bool(valid)})

    def _next_round_discharged(tid, rnd, base_date):
        """R+1 discharge test: EXISTS one record that is valid AND dated
        on/after ``base_date`` (per-record judgment, R2)."""
        if base_date is None:
            return False
        return any(
            rec["valid"] and rec["date"] is not None
            and rec["date"] >= base_date
            for rec in known_rounds.get((tid, rnd + 1), ())
        )

    for _name in files:
        _parsed = formal_files.get(_name) or _match_review_file_name(_name)
        if _parsed:
            _text = files[_name] or ""
            _index_record(
                _parsed[0], _parsed[1],
                rec_date=_file_date(_text),
                # FEAT-094: a death-terminal conclusion (ABORTED/UNKNOWN)
                # is not a proven revisit either — same class as the
                # UNKNOWN-conclusion record (死亡不解除复审义务).
                valid=(_extract_review_conclusion_from_text(_text)
                       not in _REVIEW_DEATH_TERMINALS),
            )
    for _raw in rows:
        _stripped = str(_raw or "").strip()
        if not _stripped.startswith("|"):
            continue
        _parts = [p.strip() for p in _stripped.split("|")]
        _id_cell = _parts[1].strip("*` ") if len(_parts) > 1 else ""
        _row_date = None
        for _part in _parts[3:]:
            _m_date = re.match(r"^(\d{4}-\d{2}-\d{2})$", _part)
            if _m_date:
                try:
                    _row_date = date.fromisoformat(_m_date.group(1))
                except ValueError:
                    _row_date = None
                break
        _conclusion = ""
        for _part in _parts[3:]:
            _conclusion = _normalize_review_conclusion(_part)
            if _conclusion:
                break
        if _stripped in formal_rows:
            # Its own verified file already indexed this same record.
            continue
        for _cid in _REVIEW_ROW_ID_FINDITER_RE.findall(_id_cell):
            _m = re.match(r"^REVIEW-([A-Z]+-\d+)(?:-R(\d+))?$", _cid)
            if _m:
                _index_record(
                    _m.group(1), int(_m.group(2) or 0),
                    rec_date=_row_date,
                    valid=bool(_conclusion)
                    and _conclusion not in _REVIEW_DEATH_TERMINALS,
                )

    # ── V7/V8 over files ────────────────────────────────────────────────
    for name in sorted(files):
        text = files[name] or ""
        stats["files_scanned"] += 1
        if _LEGACY_REVIEW_FILE_RE.match(name):
            stats["files_legacy_skipped"] += 1
            continue
        m = formal_files.get(name) or _match_review_file_name(name)
        if m is None:
            # ROLE-token or other handwritten naming — covered by the row-level
            # V7 scan when an evidence row exists; counted, not judged.
            stats["files_unmatched"] += 1
            continue
        task_id, round_n, _slug = m
        fdate = _file_date(text)
        if fdate is None:
            # FEAT-089 / DEC-146 ② (V6d tightening): an undated CLI-named
            # record no longer silently escapes — WARN (not FAIL: an
            # unknown date is not a provable machine-source violation).
            stats["files_undated"] += 1
            warnings.append({
                "rule": "V6d",
                "task_id": task_id,
                "reason": "review file {0} has no parseable date — an "
                          "undated record cannot prove it predates the "
                          "effective date {1} (DEC-146 ② tightening: "
                          "undated → WARN)".format(
                              name, REQ107_MACHINE_PROVENANCE_DATE.isoformat()),
            })
            continue
        if fdate < REQ107_MACHINE_PROVENANCE_DATE:
            continue
        stats["files_judged"] += 1
        if REVIEW_MACHINE_FILE_MARKER in text:
            stats["files_machine"] += 1
        else:
            # FEAT-089: DEC exemption list (exact keys) absorbs registered
            # historical rows; everything else FAILs (DEC-146 ② escalation).
            if _exemption_matches("V7", task_id, fdate, "file"):
                stats["files_exempted"] += 1
            else:
                violations.append({
                    "rule": "V7",
                    "task_id": task_id,
                    "reason": "review file {0} lacks the machine-source marker "
                              "'{1}' (handwritten; MUST persist via "
                              "`verify_workflow.py review-record`, M7.4 step 4.6 "
                              "C8) — FAIL since {2} (DEC-146 ② "
                              "escalation)".format(
                                  name, REVIEW_MACHINE_FILE_MARKER,
                                  PROVENANCE_FAIL_ESCALATION_VERSION),
                })
        conclusion = _extract_review_conclusion_from_text(text)
        if conclusion == "NEEDS_CHANGE" and not REVIEW_NEXT_ROUND_FIELD_RE.search(text):
            # FIX-291 provenance discharge (R1 tightened): a VALID R+1
            # record dated on/after this record proves the revisit happened.
            if not _next_round_discharged(task_id, round_n, fdate):
                violations.append({
                    "rule": "V8",
                    "task_id": task_id,
                    "reason": "R{0}=NEEDS_CHANGE without the machine next_round "
                              "revisit field — the 复审必达 obligation is not "
                              "machine-derivable (expected "
                              "next_round: REVIEW-{1}-R{2}) — FAIL since {3} "
                              "(DEC-146 ② escalation)".format(
                                  round_n, task_id, round_n + 1,
                                  PROVENANCE_FAIL_ESCALATION_VERSION),
                })

    # ── V7/V8 over evidence rows ────────────────────────────────────────
    for raw in rows:
        stripped = str(raw or "").strip()
        if not stripped.startswith("|"):
            continue
        parts = [p.strip() for p in stripped.split("|")]
        # FIX-291 / FIX-281⑧: row-scope anchoring on the ID COLUMN — a REVIEW
        # id mentioned inside an EVD-/RECO-/TRIAGE- row's description is a
        # cross-reference, not a review record. Classified + counted, never
        # judged (the router's "new machine row → +1 WARN" growth mechanism).
        id_cell = parts[1].strip("*` ") if len(parts) > 1 else ""
        identity = formal_rows.get(stripped)
        ids = [id_cell] if identity else _REVIEW_ROW_ID_FINDITER_RE.findall(id_cell)
        if not ids:
            if _REVIEW_ROW_ID_FINDITER_RE.search(stripped):
                stats["rows_non_review"] += 1
            continue
        stats["rows_scanned"] += 1
        # FIX-344: map canonical id → reviewer slug for slug-suffixed record
        # ids (REVIEW-{task}-R{n}-{SLUG}) — a slugged row is bound to its OWN
        # namespaced file in the V8 lookup below (the canonical sibling of a
        # DIFFERENT reviewer is never borrowed).
        slug_by_cid = {}
        for _m_slug in _REVIEW_ROW_ID_SLUG_TAIL_RE.finditer(id_cell):
            slug_by_cid[_m_slug.group(1)] = _m_slug.group(2)
        row_date = None
        for part in parts[3:]:
            m_date = re.match(r"^(\d{4}-\d{2}-\d{2})$", part)
            if m_date:
                try:
                    row_date = date.fromisoformat(m_date.group(1))
                except ValueError:
                    row_date = None
                break
        if row_date is None:
            # FEAT-089 / DEC-146 ② (V6d tightening): an undated REVIEW row
            # no longer silently escapes — WARN per undated record (not
            # FAIL: an unknown date is not a provable machine-source
            # violation). The finding anchors on the first parsed cid.
            stats["rows_undated"] += 1
            _first = re.match(r"^REVIEW-([A-Z]+-\d+)(?:-R(\d+))?$", ids[0])
            warnings.append({
                "rule": "V6d",
                "task_id": _first.group(1) if _first else ids[0],
                "reason": "REVIEW evidence row {0} has no parseable date — "
                          "an undated record cannot prove it predates the "
                          "effective date {1} (DEC-146 ② tightening: "
                          "undated → WARN)".format(
                              ids[0],
                              REQ107_MACHINE_PROVENANCE_DATE.isoformat()),
            })
            continue
        if row_date < REQ107_MACHINE_PROVENANCE_DATE:
            continue
        stats["rows_judged"] += 1
        is_machine = REVIEW_MACHINE_ROW_MARKER in stripped
        if is_machine:
            stats["rows_machine"] += 1
        conclusion = ""
        for part in parts[3:]:
            conclusion = _normalize_review_conclusion(part)
            if conclusion:
                break
        for cid in ids:
            if identity:
                task_id, round_n = identity.task, identity.round
            else:
                m_id = re.match(r"^REVIEW-([A-Z]+-\d+)(?:-R(\d+))?$", cid)
                if not m_id:
                    continue
                task_id, round_n = m_id.group(1), int(m_id.group(2) or 0)
            if not is_machine:
                # FEAT-089: DEC exemption list (exact keys: rule/task/date/
                # face) absorbs the DEC-321 first cohort (REVIEW-FIX-256/
                # 258-CODE-R0, written ON the effective date); any other
                # handwritten row FAILs (DEC-146 ② escalation — ratchet).
                if _exemption_matches("V7", task_id, row_date, "row"):
                    stats["rows_exempted"] += 1
                else:
                    violations.append({
                        "rule": "V7",
                        "task_id": task_id,
                        "reason": "REVIEW evidence row {0} lacks the machine-source "
                                  "marker '{1}' (handwritten; MUST persist via "
                                  "`verify_workflow.py review-record`, M7.4 step "
                                  "4.6 C8) — FAIL since {2} (DEC-146 ② "
                                  "escalation)".format(
                                      cid, REVIEW_MACHINE_ROW_MARKER,
                                      PROVENANCE_FAIL_ESCALATION_VERSION),
                    })
            if conclusion == "NEEDS_CHANGE":
                # FIX-291 provenance discharge (R1 tightened): a VALID R+1
                # record dated on/after this row proves the revisit happened
                # (file overwritten by a later same-number write, REL-070).
                if _next_round_discharged(task_id, round_n, row_date):
                    continue
                # FIX-344: a slug-suffixed id is judged against its OWN
                # namespaced record file (review_record FIX-314 writes the
                # slug UPPERCASE in the id, lowercase in the filename);
                # slug=None rows keep the legacy canonical candidates.
                if identity:
                    fname = identity.filename
                    ftext = files[fname]
                else:
                    fname, ftext = _lookup_review_file(
                        task_id, round_n, slug=slug_by_cid.get(cid))
                if ftext is None or not REVIEW_NEXT_ROUND_FIELD_RE.search(ftext):
                    violations.append({
                        "rule": "V8",
                        "task_id": task_id,
                        "reason": "R{0}=NEEDS_CHANGE row without a machine "
                                  "next_round revisit field ({1}) — the 复审必达 "
                                  "obligation is not machine-derivable — FAIL "
                                  "since {2} (DEC-146 ② escalation)".format(
                                      round_n,
                                      "no machine review file"
                                      if ftext is None
                                      else "file {0} lacks the field".format(fname),
                                      PROVENANCE_FAIL_ESCALATION_VERSION),
                    })

    # ── DEC-146 ④: unforgeable side record (fail-closed) ───────────────
    side_verified, side_detail = _verify_exemptions_side_record()
    if not side_verified:
        violations.append({
            "rule": "EXEMPTION-SIDE-RECORD",
            "task_id": "30c",
            "reason": side_detail["reason"],
        })

    # ── Escalation decision face (DEC-146 ②: 100% × ≥2 releases) ───────
    judged = stats["rows_judged"] + stats["files_judged"]
    machine_total = stats["rows_machine"] + stats["files_machine"]
    honored_total = machine_total + stats["rows_exempted"] \
        + stats["files_exempted"]
    releases_since = _released_versions_since(
        REQ107_MACHINE_PROVENANCE_DATE, releases_dir=releases_dir)

    def _pct(num, den):
        return round(num * 100.0 / den, 1) if den else 0.0

    stats["escalation"] = {
        "active": True,
        "since_version": PROVENANCE_FAIL_ESCALATION_VERSION,
        "effective_date": REQ107_MACHINE_PROVENANCE_DATE.isoformat(),
        "coverage_raw": {
            "numerator": machine_total, "denominator": judged,
            "pct": _pct(machine_total, judged),
        },
        "coverage_exemption_honored": {
            "numerator": honored_total, "denominator": judged,
            "pct": _pct(honored_total, judged),
        },
        "releases_since_effective_date": releases_since,
        "condition_met": bool(
            judged > 0 and honored_total == judged and releases_since >= 2),
        "condition": (
            "exemption-honored coverage == 100% AND releases since "
            "{0} >= 2 (DEC-146 ②)".format(
                REQ107_MACHINE_PROVENANCE_DATE.isoformat())),
        "side_record": side_detail,
    }

    if violations:
        result["verdict"] = "FAIL"
        result["reason"] = (
            "{0} machine-provenance/revisit-field/side-record violation(s) "
            "— FAIL since {1} (DEC-146 ② escalation delivered by FEAT-089; "
            "exemption-honored coverage {2}% × {3} release(s) since "
            "{4})".format(
                len(violations), PROVENANCE_FAIL_ESCALATION_VERSION,
                stats["escalation"]["coverage_exemption_honored"]["pct"],
                releases_since,
                REQ107_MACHINE_PROVENANCE_DATE.isoformat())
        )
    elif warnings:
        result["verdict"] = "WARN"
        historical = sum(w["rule"] == "REVIEW_IDENTITY" for w in warnings)
        if historical:
            result["reason"] = (f"{historical} historical review identity notice(s), "
                                f"{len(warnings) - historical} undated review record(s)")
            return result
        result["reason"] = (
            "{0} undated REVIEW record(s) — V6d tightening (DEC-146 ②: "
            "undated → WARN, never all_issues); all dated records carry "
            "machine provenance or a DEC exemption".format(len(warnings))
        )
    elif judged == 0:
        result["verdict"] = "no-verdict"
        result["reason"] = (
            "no REVIEW record dated on/after {0} — Check 30c has nothing to "
            "judge (legacy records are exempt; undated records WARN "
            "separately)".format(
                REQ107_MACHINE_PROVENANCE_DATE.isoformat())
        )
    else:
        result["verdict"] = "PASS"
        result["reason"] = (
            "{0} row(s)/{1} file(s) dated on/after {2} all carry the "
            "review-record machine provenance or a DEC exemption "
            "(exemption-honored coverage 100%)".format(
                stats["rows_judged"], stats["files_judged"],
                REQ107_MACHINE_PROVENANCE_DATE.isoformat())
        )
    return result


def _receipt_wiring_calls(body):
    """Recognize the native return/assignment call sites in executable statement blocks."""
    for stmt in body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(stmt, (ast.Return, ast.Assign, ast.AnnAssign, ast.Expr)) and isinstance(stmt.value, ast.Call):
            yield stmt.value
        if isinstance(stmt, (ast.If, ast.While)) and isinstance(stmt.test, ast.Constant):
            taken = stmt.body if stmt.test.value else stmt.orelse
            yield from _receipt_wiring_calls(taken)
            if isinstance(stmt, ast.If) and any(isinstance(s, (ast.Return, ast.Raise, ast.Break, ast.Continue))
                                                for s in taken):
                break
        else:
            for block in ("body", "orelse", "finalbody"):
                yield from _receipt_wiring_calls(getattr(stmt, block, ()))
            for handler in getattr(stmt, "handlers", ()):
                yield from _receipt_wiring_calls(handler.body)
        if isinstance(stmt, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
            break


def check_loop_wiring_call_sites(roots=None):
    """Require one scoped verdict writer and its review, command and delivery consumers."""
    required_registration = None
    if roots is None:
        infra = _sources.product_root() / "skills/software-project-governance/infra"
        roots = [infra]
        required_registration = infra / "review_record.py"
    files = set()
    for entry in roots:
        path = Path(entry)
        files.update([path] if path.is_file() else path.rglob("*.py"))
    sites, receipt_calls, issues = [], [], []
    if required_registration is not None and required_registration not in files:
        issues.append(f"missing formal review registration at {required_registration}")
    review_delegates, locked_registrations, direct_registrations = set(), set(), set()
    for path in sorted(files):
        if "tests" in path.parts or "__pycache__" in path.parts:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (OSError, UnicodeError, SyntaxError) as exc:
            issues.append(f"{path.name}: {exc}")
            continue
        calls = {"loop_gate_processor": {"process_gate_result"},
                 "loop_workflow": {"_apply_receipt", "_gate_review_locked"}}
        if path.name == "review_record.py":
            calls["loop_workflow"].add("gate_review")
        aliases = {name: name for name in calls["loop_workflow"]} if path.name == "loop_workflow.py" else {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module in calls:
                for name in node.names:
                    if name.name in calls[node.module]:
                        aliases[name.asname or name.name] = name.name
            if isinstance(node, ast.Import):
                for name in node.names:
                    for call in calls.get(name.name, ()):
                        aliases[f"{name.asname or name.name}.{call}"] = call
        if not aliases:
            continue
        owners = {node: fn.name for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                  for node in ast.walk(fn) if isinstance(node, ast.Call)}
        native = {"gate_review", "_gate_review_locked", "verify_command", "accept_delivery", "_apply_receipt"}
        if path.name == "review_record.py":
            native = {"write_review_record"}
        live = {call for fn in tree.body if isinstance(fn, ast.FunctionDef) and fn.name in native
                for call in _receipt_wiring_calls(fn.body)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, (ast.Name, ast.Attribute)):
                continue
            kind = aliases.get(ast.unparse(node.func))
            if not kind:
                continue
            site = {"file": path.name, "path": str(path), "line": node.lineno, "function": owners.get(node)}
            owner = (site["file"], site["function"])
            if kind == "gate_review":
                if owner == ("review_record.py", "write_review_record") and node in live:
                    direct_registrations.add(path)
            elif kind == "_gate_review_locked":
                if owner == ("loop_workflow.py", "gate_review"):
                    if node in live:
                        review_delegates.add(path)
                elif owner == ("review_record.py", "write_review_record"):
                    if node in live:
                        locked_registrations.add(path)
                else:
                    issues.append(f"unexpected locked review caller at {path.name}:{node.lineno}")
            elif kind == "_apply_receipt":
                if site["file"] != "loop_workflow.py" or site["function"] not in {
                    "gate_review", "_gate_review_locked", "verify_command", "accept_delivery"
                }:
                    issues.append(f"unexpected receipt consumer at {path.name}:{node.lineno}")
                elif node in live:
                    receipt_calls.append(site)
            else:
                sites.append(site)
                if owner != ("loop_workflow.py", "_apply_receipt") or node not in live or not any(
                    kw.arg == "verified_native_review" and isinstance(kw.value, ast.Constant)
                    and kw.value.value is True for kw in node.keywords
                ):
                    issues.append(f"unexpected or unverified verdict writer at {path.name}:{node.lineno}")
    if len(sites) != 1:
        issues.append(f"expected one native verdict writer, found {len(sites)}")
    allowed = {"gate_review", "verify_command", "accept_delivery"}
    consumers = []
    locked_writers = {Path(site["path"]) for site in receipt_calls if site["function"] == "_gate_review_locked"}
    for site in receipt_calls:
        path = Path(site["path"])
        if site["function"] == "_gate_review_locked":
            if path not in review_delegates:
                continue
            site = dict(site, function="gate_review", via="_gate_review_locked")
        consumers.append(site)
    if len(sites) == 1:
        workflow = Path(sites[0]["path"])
        registration = required_registration or workflow.with_name("review_record.py")
        if registration in files:
            locked = workflow in locked_writers and registration in locked_registrations
            direct = workflow not in review_delegates and registration in direct_registrations
            if registration.parent != workflow.parent or not (locked or direct):
                issues.append("formal review registration must reach the review receipt consumer")
    if ({site["function"] for site in consumers} != allowed or
            any(site["path"] != writer["path"] for site in consumers for writer in sites)):
        issues.append("review, command and delivery must each consume their own receipt through the native writer")
    return {"verdict": "FAIL" if issues else "PASS", "count": len(sites), "call_sites": sites,
            "consumers": consumers, "issues": issues,
            "reason": "; ".join(issues) if issues else "native review, command and delivery share one scoped verdict writer"}


def cmd_check_review_debt(args):
    """Run Check 21: Review Debt independently.

    FIX-670 R1 (REL-113 B4): ``--format json`` emits the native envelope —
    schema/command/ok/exit_code plus the human summary in ``output`` and the
    read-only ``task_diagnostics`` object the design §5.1 publishes. The
    ``fail_on_issues`` exit-code semantics are unchanged (1 only when a
    verdict-bearing list is non-empty).
    """
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

    report = []

    def emit(text=""):
        report.append(text)

    emit()
    emit("=== Check 21: Review Debt / Spawn Gap (SYSGAP-042 + FIX-174) ===")
    rd_result = check_review_debt()
    emit(f"  Product-code tasks (all, with evidence): {rd_result['total_tasks']}")
    emit(f"  Review debt (have execution evidence, no review): {rd_result['review_debt_count']}")
    if rd_result["review_debt_count"] > 0:
        emit(f"  [FAIL] {rd_result['review_debt_count']} product-code task(s) with review debt:")
        for tid in rd_result["review_debt_tasks"]:
            emit(f"    - {tid}")
    if rd_result.get("degraded_fuse_tasks"):
        emit(f"  [FAIL] {len(rd_result['degraded_fuse_tasks'])} task(s) hit degraded-fuse "
             f"(≥{DEGRADED_FUSE_THRESHOLD} degraded reviews, M7.4 step 4.6):")
        for tid in rd_result["degraded_fuse_tasks"]:
            emit(f"    - {tid}")
    if rd_result["review_debt_count"] == 0 and not rd_result.get("degraded_fuse_tasks"):
        if rd_result["total_tasks"] > 0:
            emit(f"  [PASS] All product-code tasks have review evidence.")
        else:
            emit(f"  [PASS] No product-code tasks to check.")
    emit()
    human = "\n".join(report) + "\n"
    has_fail = (
        rd_result["review_debt_count"] > 0
        or bool(rd_result.get("degraded_fuse_tasks"))
    )
    exit_code = int(bool(getattr(args, "fail_on_issues", False) and has_fail))
    if getattr(args, "format", None) == "json":
        print(json.dumps({
            "schema": "governance-cli/1",
            "command": "check-review-debt",
            "ok": exit_code == 0,
            "exit_code": exit_code,
            "output": human,
            "task_diagnostics": rd_result.get("task_diagnostics", {}),
        }, ensure_ascii=False))
    else:
        print(human, end="")
    if exit_code:
        sys.exit(1)


M5_RECORD_DOC_DIRS = ("docs/release", "docs/reviews", "docs/requirements")


def _record_dirs():
    return M5_RECORD_DOC_DIRS


def effective_m5_entry(name, native):
    return native


def _scan_for_record_scope():
    return check_m5_compliance()


def _record_path_matches(path):
    return _is_m5_record_doc_path(path)


def _is_m5_record_doc_path(rel_path):
    """FIX-295: True when rel_path is inside an M5 record-class doc dir.

    Directory-component whitelist match over M5_RECORD_DOC_DIRS: an entry
    must equal the path or be a leading directory component — "docs/release"
    matches "docs/release/x.md" and "docs/release/a/b.md" but NOT
    "docs/release-notes.md" or "docs/other/release/x.md". Backslashes are
    normalized. Fail-closed: anything not explicitly enumerated stays
    scanned.
    """
    rp = str(rel_path).replace("\\", "/")
    for record_dir in _record_dirs():
        if rp == record_dir or rp.startswith(record_dir + "/"):
            return True
    return False


def check_m5_compliance_with_record_scope():
    """FIX-295 / AUDIT-149 N6: Check 10 gate entry with record-doc scope.

    Thin wrapper over the base ``check_m5_compliance()`` (FIX-294 wrapper
    pattern): pass 1 runs that scan unchanged — since FIX-709 G6 the base
    itself skips record shapes in docs/ (table rows, blockquotes, closed
    fenced blocks, closed line-start HTML comments; never in the three
    entry files) — and issues whose ``file`` is under an M5_RECORD_DOC_DIRS
    directory (record-class text — release/review documents and delivered
    design docs; see the module comment above) are moved to
    ``record_scope_exempted`` (disclosed, never counted); every other issue
    — entry files, non-whitelisted docs/ subtrees, and all M5 structural
    checks — passes through untouched.

    Returns the base result dict extended with:
      ``record_scope_exempted``: list of exempted issue dicts
      ``record_scope_dirs``: the whitelist tuple (for disclosure)
    Never raises; never broadens or narrows the base scan itself.
    """
    base = _scan_for_record_scope()
    kept = []
    exempted = []
    for issue in base.get("issues", []):
        if _record_path_matches(str(issue.get("file", ""))):
            exempted.append(issue)
        else:
            kept.append(issue)
    base["issues"] = kept
    base["record_scope_exempted"] = exempted
    base["record_scope_dirs"] = _record_dirs()
    return base
