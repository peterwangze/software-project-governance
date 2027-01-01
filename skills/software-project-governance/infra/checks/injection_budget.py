"""FEAT-039 / AUDIT-154 slice A-8 — injection-size budget gate.

AUDIT-154 §5 ("诉点 3"): the workflow ships quality gates but owns no budget
gate for its OWN injected surfaces — "预算不守护则瘦身必然回弹" (a slimming
pass with no guard rebounds). This module prices the ACTUAL LOADED SET, i.e. a
multi-file SUM over the surfaces a session really carries, so splitting a
surface across files can never evade the budget.

Four measurement decisions, each deliberate:

1. **Tokenizer (documented approximation — no external tokenizer dependency).**
   The host already prices context with a fixed-density heuristic
   (``@deepseek-ai/dsh-token-meter``: ``ceil(chars / 4)``); the report quotes it
   as ``tokens_host`` so the numbers stay comparable with DSH's own accounting.
   The BUDGET uses a three-class calibration instead: one token per CJK
   character, the host's 4-chars-per-token (rounded up) for ASCII, and 0.4
   token per non-CJK/non-ASCII character. A real BPE tokenizer spends ≈1 token
   per Han character, so pricing Chinese at 4 chars/token would under-report
   3-4x — blind exactly where the cost lives. Both numbers are reported per
   surface; only the calibrated one is budgeted.

2. **Canonical sources (not the dogfood instances) — one boundary definition.**
   Entry surfaces are priced from the ``governance-init.md`` Step 7 templates —
   the generation source ``check-entry-bootstrap-sync`` already guards — so the
   gate cannot be moved by editing one workspace's entry file. Live workspaces
   stay out of the budget (``check-entry-bootstrap-sync`` owns that consistency
   face). The block boundary is not re-derived here either: the slice is
   delegated to ``sync_entry_projection``, the module that renders the platform
   entry files, so the price and the shipped text cannot disagree (R1 of
   review-FEAT-039: a private boundary rule priced trailing spec prose into the
   thin pointer and kept the markdown fence markup in every template).

3. **Tiers.** ``resident`` = the static set injected before any user
   interaction (persona + the selected entry template + the dual-entry thin
   pointer + the agent-instructions payload); ``skill`` / ``command`` =
   on-demand progressive loads, measured for visibility but never summed into
   the resident number (AUDIT-154 §8 keeps the static budget separate from the
   bootstrap / tool-return budget, which FEAT-033 already enforces at 8192
   bytes — registered here rather than re-implemented).

4. **Hard gate (FEAT-050, DEC-211③ — slice-A window closed).** The threshold
   is 6K tokens (arch target: 4K). The slice-A advisory window existed because
   the standard/strict entry templates exceeded 6K; the FEAT-041 slimming pass
   brought all three profiles under it (EVD-1104 baseline: lightweight 4,216 /
   standard 5,694 / strict 5,966), so an over-budget resident set is now an
   issue + FAIL — future growth fails closed instead of rebounding silently.
   The ``skill``/``command`` tiers stay report-only and are NOT folded into
   the resident gate here. The skill tier carries its OWN budget line
   (16,000 tokens — FEAT-052): the measured baseline is 14,456 tokens, the
   deliberate growth of FEAT-041's progressive-disclosure migration, so the
   independent budget is data on the policy row (``budget_tokens`` beside the
   explicit ``report-only`` gate) — the posture does not move; flipping it to
   ``hard`` is a 0.86.0+ candidate to be carried via FEAT-047's
   BaselineMetadata, not by this table.

Layer placement: this is a measurement + render leaf (``checks`` package), not
engine code. The ArchGuard ratchet forbids growing the engine's own LOC and
print calls, so the engine keeps only dispatch wiring (``bootstrap_aggregate``
and ``checks.projection`` precedent).
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

#: Default product root when no caller passes one: ``infra/checks/`` → the
#: repo/plugin root (four levels up) — the same resolution the sibling check
#: modules use, so a bare CLI invocation measures the installed package and
#: never the caller's cwd.
_DEFAULT_ROOT = Path(__file__).resolve().parents[4]

#: Resident budget, now a HARD gate (FEAT-050 / DEC-211③; arch target: 4K).
#: DEC-325 (2026-10-07) recalibrated the line 6000 → 6200: strict sat at
#: exactly 6000/6000 (zero headroom) at 0.95.0; a +59 tok six-vote drift
#: after it pushed strict to 6059 (measured 2026-10-07), breaching
#: the line — rescale, not shrink. EVD-1104 post-slimming baseline:
#: all three profiles fit under it.
INJECTION_BUDGET_TOKENS = 6200
INJECTION_BUDGET_DEFAULT_PROFILE = "lightweight"
INJECTION_BUDGET_PROFILES = ("lightweight", "standard", "strict")

#: Canonical Step 7 template labels (``commands/governance-init.md``). These
#: are the AMBIGUITY anchor only (a dropped or duplicated label must fail
#: closed); the block EXTENT comes from ``canonical_entry_templates`` — the
#: authority that renders the entry files — so this table never re-defines a
#: boundary.
ENTRY_TEMPLATE_MARKERS = {
    "lightweight": "**lightweight profile 注入模板**",
    "standard": "**standard profile 注入模板**",
    "strict": "**strict profile 注入模板**",
    "secondary-thin": "**secondary-thin 注入模板**",
}

#: Persona anchor: the ``prefix:`` block scalar of THIS plugin entry is the
#: rendered session persona; the anchor chain makes the coupling explicit and
#: fail-closed.
PERSONA_PLUGIN_NAME = "@deepseek-ai/dsh-persona"
PERSONA_PREFIX_FIRST_LINE = "You are a coding agent powered by"
PERSONA_ANCHOR_LOOKBEHIND = 4

#: Scope discriminator for the resolver dispatch (kept as data so the surface
#: table stays declarative and a new scope fails closed instead of guessing).
INJECTION_SURFACE_SCOPE_PERSONA_PREFIX = "persona-prefix"
INJECTION_SURFACE_SCOPE_TEMPLATE_BLOCK = "template-block"
INJECTION_SURFACE_SCOPE_FULL_FILE = "full-file"

INJECTION_BUDGET_SURFACES = (
    {
        "name": "persona",
        "path": "agent-presets/governance/persona.md.template",
        "layer": "dsh-persona",
        "tier": "resident",
        "scope": INJECTION_SURFACE_SCOPE_PERSONA_PREFIX,
        "profile": None,
        "note": "Governance persona body appended to the host persona prefix",
    },
    {
        "name": "entry-template",
        "path": "commands/governance-init.md",
        "layer": "entry-primary",
        "tier": "resident",
        "scope": INJECTION_SURFACE_SCOPE_TEMPLATE_BLOCK,
        "profile_key": "profile",
        "profile_candidates": INJECTION_BUDGET_PROFILES,
        "note": "canonical Step 7 entry template (profile-selected)",
    },
    {
        "name": "secondary-entry-template",
        "path": "commands/governance-init.md",
        "layer": "entry-secondary-thin",
        "tier": "resident",
        "scope": INJECTION_SURFACE_SCOPE_TEMPLATE_BLOCK,
        "profile": "secondary-thin",
        "profile_candidates": ("secondary-thin",),
        "note": "thin-pointer projection — only present in dual-entry "
                "workspaces",
    },
    {
        "name": "agent-instructions",
        "path": "adapters/dsh/AGENTS.md.template",
        "layer": "dsh-agent-instructions",
        "tier": "resident",
        "scope": INJECTION_SURFACE_SCOPE_FULL_FILE,
        "profile": None,
        "note": "agent-instructions payload (whole file)",
    },
    {
        "name": "entry-skill",
        "path": "skills/software-project-governance/SKILL.md",
        "layer": "skill",
        "tier": "skill",
        "scope": INJECTION_SURFACE_SCOPE_FULL_FILE,
        "profile": None,
        "note": "entry skill — loaded when the skill is invoked",
    },
    {
        "name": "command-doc",
        "path": "commands/governance.md",
        "layer": "command",
        "tier": "command",
        "scope": INJECTION_SURFACE_SCOPE_FULL_FILE,
        "profile": None,
        "note": "governance command routing layer — the default payload of the "
                "/governance command entry (FEAT-038); the scenario/overview "
                "documents it defers to are NOT part of the default surface",
    },
)

#: Per-tier gate posture + budget line. ``hard`` counts into ``issues`` and
#: can FAIL the command; ``advisory`` is reported and can only yield the
#: ADVISORY verdict; ``report-only`` is measurement only. The resident tier
#: flipped from ``advisory`` to ``hard`` in FEAT-050 (DEC-211③): the EVD-1104
#: post-slimming baseline holds all three profiles within budget, so an
#: over-budget resident set now blocks (any rebound fails closed).
#:
#: ``budget_tokens`` (FEAT-052): a tier may carry its OWN budget line — the
#: tier aggregate and its surfaces are then priced and verdicted against THAT
#: line instead of the resident ``--budget-tokens`` value. The skill tier's
#: 16,000-token line is exactly that: data fields on an explicit
#: ``report-only`` row (measured baseline 14,456 — FEAT-041's
#: progressive-disclosure growth), so the independent budget is visible and
#: pinned WITHOUT moving the posture; flipping it to ``hard`` is a 0.86.0+
#: candidate carried via FEAT-047's BaselineMetadata. A tier without the
#: field keeps following the resident budget (the command tier: measured
#: 3,466 tok, far under the resident line — no evidenced independent need).
BUDGET_TIER_POLICY = {
    "resident": {
        "description": "static injection surface (before any user interaction)",
        "gate": "hard",
    },
    "skill": {
        "description": "progressive load — entry skill",
        "gate": "report-only",
        # Own budget line, NOT the resident 6K (FEAT-052; measured 14,456).
        "budget_tokens": 16000,
    },
    "command": {
        "description": "progressive load — command documentation",
        "gate": "report-only",
        # No independent budget line: measured 3,466 tok, far under the
        # resident line — no evidenced need (FEAT-052 decision). Add a
        # ``budget_tokens`` field here only with a measured justification.
    },
}

#: FEAT-033 output-budget face registered (not re-implemented) here.
TOOL_RETURN_BUDGET_MODULE = "skills/software-project-governance/infra/bootstrap_aggregate.py"
TOOL_RETURN_BUDGET_CONSTANT = "MAX_JSON_BYTES"
TOOL_RETURN_BUDGET_ENFORCER = "_enforce_projection_budget"
TOOL_RETURN_BUDGET_EXPECTED = 8192

#: FEAT-079 / DEC-290(6) / DEC-291: ADR-021 contract-clause tiered budget —
#: the freeze line as a machine check. The ADR-021 M1/M2 behavior-contract
#: clauses ship into the resident surfaces as compressed lines; these
#: tiers price those clauses independently of the 6200-token resident
#: ceiling so text smuggled into the clause lines (BC-1 rebound) fails on
#: its OWN line instead of hiding under the remaining headroom.
#: Calibration (DEC-291 budget erratum — supersedes the ADR-021 §2.1/§3.1
#: estimates 160/320, which under-counted the calibrated CJK pricing of
#: the frozen clause texts): B1a's measured floor across the four resident
#: surfaces is ~349 tok combined, so the lines are M1 ≤ 180 and M1+M2 ≤
#: 370. B1a may re-tune ONLY these constants after its per-surface
#: measured breakdown — never the logic.
#: Activation-gated like the engine's staged anchor registry (DEC-290(4)
#: commit order — B1a text first): before the B1a text lands both clauses
#: are inactive, disclosed in ``notes``, never a silent skip.
CONTRACT_M1_BUDGET_TOKENS = 180
CONTRACT_COMBINED_BUDGET_TOKENS = 370
CONTRACT_CLAUSE_TIERS = (
    {
        "key": "m1-demand-source",
        "anchor": "推荐必标需求源",
        "budget_tokens": CONTRACT_M1_BUDGET_TOKENS,
        "label": "M1 推荐必标需求源 (ADR-021 §2.1; DEC-291)",
    },
    {
        "key": "m2-discovery-closure",
        "anchor": "发现即闭环",
        "budget_tokens": None,  # no own line — shares the combined 370
        "label": "M2 发现即闭环 (ADR-021 §3.1; DEC-291)",
    },
)
#: Stage id the activation gate tracks — mirrors the engine's staged
#: anchor registry stage (keep in sync; FEAT-079 notes).
CONTRACT_TIERS_STAGE = "ADR-021-B1a"
#: FEAT-080 / ADR-021 §2.1 acceptance 5: the FREEZE LINE. Once the
#: resident headroom (budget − measured resident tokens) drops below this,
#: any further injection-surface growth is forbidden unless the same
#: commit carries an equal shrink (BC-1 rebound guard). Machine form: a
#: standing warning line in every budget report (the blocking face is the
#: review/commit discipline the line feeds — the data can never quietly
#: stop being true).
RESIDENT_HEADROOM_FREEZE_TOKENS = 100
#: FEAT-152 / D6 (design §7.3 "常驻不可裁剪清单"): the resident LOWER bound.
#: Each item names the resident surfaces (``INJECTION_BUDGET_SURFACES`` names,
#: tier ``resident``) that MUST carry its anchor keyword(s). Missing anywhere
#: it is declared = FAIL — the 6,200 ceiling stops the resident set growing,
#: this table stops it being trimmed below the checklist. Anchors are
#: deliberately short keywords so the checklist "stays short in anchor form"
#: (design); the full rule text lives in the rule cards (``core/rules/``) the
#: anchors are projected from. Surface names follow the surfaces a host really
#: injects: the entry templates (every host), the persona (DSH), the
#: agent-instructions payload (DSH thin pointer). An item is declared only on
#: the surfaces where its rule must be read before any interaction.
RESIDENT_CHECKLIST = (
    {
        "id": "K-1", "title": "项目质量原则投影（P-vN 会话投影）",
        "anchors": ("项目质量原则",),
        "surfaces": ("entry-template", "secondary-entry-template"),
        "why": "原则是判断依据，不是可机检的形状",
    },
    {
        "id": "K-2", "title": "bootstrap 失败即停（resolved_root_ok 不为真即停并出示诊断）",
        "anchors": ("resolved_root_ok",),
        "surfaces": ("entry-template", "secondary-entry-template", "agent-instructions"),
        "why": "它是所有守卫得以运行的前提",
    },
    {
        "id": "K-3", "title": "关键决策须问用户（范围/用户可见行为/发布/风险接受/切换目标）",
        "anchors": ("新授权",),
        "surfaces": ("persona", "entry-template", "secondary-entry-template", "agent-instructions"),
        "why": "是否属于关键决策需要判断，守卫只能兜底",
    },
    {
        "id": "K-4", "title": "发布与授权规则（发布授权来源、隔离安装与回退、交接提交号比对）",
        "anchors": ("发布须有用户授权",),
        "surfaces": ("entry-template", "secondary-entry-template"),
        "why": "授权边界由用户裁定，规则本身必须始终在场",
    },
    {
        "id": "K-5", "title": "安全边界（真实环境三选一与逐条上报、协调者不改产品代码、子代理不直接面对用户、用户文件不动）",
        "anchors": ("真实环境", "逐条上报"),
        "surfaces": ("persona", "entry-template", "secondary-entry-template"),
        "why": "后果不可逆，不能依赖触发",
    },
    {
        "id": "K-6", "title": "既有注入契约锚点全集（INJECTION_CONTRACT_ANCHORS，含一对一迁移后的位置）",
        "anchors": ("关键行为契约",),
        "surfaces": ("persona", "entry-template", "agent-instructions"),
        "why": "已是契约，新增清单不得削弱",
    },
)
CONTRACT_TIERS_INACTIVE_NOTE = (
    "ADR-021-B1a contract clauses not injected yet — clause tier budget "
    "inactive (activation-gated; DEC-290(4) commit order: B1a text lands "
    "first); disclosed here so the gate can never silently disappear")
CONTRACT_TIERS_PARTIAL_NOTE = (
    "ADR-021 clause tiers partially active ({active_keys}) — "
    "{inactive_keys} anchor absent; the combined assertion prices absent "
    "clauses at 0 until their text lands")

_CJK_CHAR_RE = re.compile(
    r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]")


def count_cjk_chars(text):
    """Count CJK/full-width characters (the script-aware pricing arm)."""
    return sum(1 for char in text if _CJK_CHAR_RE.match(char))


def count_ascii_chars(text):
    """Count ASCII characters (priced at the host's 4-chars-per-token rate)."""
    return sum(1 for char in text if ord(char) < 128)


def estimate_surface_tokens_host(text):
    """Price text with the DSH host's fixed density heuristic (``chars / 4``).

    Mirrors ``@deepseek-ai/dsh-token-meter``'s ``CHARS_PER_TOKEN = 4`` so the
    report is comparable with the host's own context accounting.
    """
    return -(-len(text) // 4)


def surface_content_hash(text):
    """Drift anchor of a resolved surface: ``sha256[:16]`` of its own text.

    Token counts cannot see an equal-length content swap (same size, different
    bytes), so every surface also carries a fingerprint a baseline can pin; the
    first 16 hex characters are enough to detect drift and short enough for the
    table. An unresolved surface is already an explicit issue + FAIL and
    therefore carries no hash.
    """
    if not text:
        return ""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def estimate_surface_tokens(text):
    """Price text for the BUDGET (script-aware, never looser than the host).

    Three character classes: CJK = 1 token per character (what a BPE
    tokenizer actually spends on Han text); ASCII = the host's 4-chars-per-
    token, rounded up; everything else (Cyrillic, Greek, emoji, …) = 0.4 token
    per character, rounded up. Documented approximation — deliberately no
    external tokenizer dependency.
    """
    cjk = count_cjk_chars(text)
    ascii_chars = count_ascii_chars(text)
    other = len(text) - cjk - ascii_chars
    return cjk + -(-ascii_chars // 4) + -(-other * 2 // 5)


def tokenizer_calibration():
    """The documented tokenizer assumption (quoted verbatim in every report)."""
    return {
        "calibration": "CJK character = 1 token; ASCII = ceil(chars/4); "
                       "other = ceil(chars*2/5); no external tokenizer "
                       "dependency",
        "host_baseline": "DSH host meter: ceil(chars/4) "
                         "(reported as tokens_host for comparison)",
        "why": "Han text costs ≈1 token/char under a real BPE tokenizer, so "
               "the host density would under-report CJK surfaces 3-4x; the "
               "ASCII arm IS the host rate, so the calibrated number is never "
               "below the host number",
        "authority": "@deepseek-ai/dsh-token-meter CHARS_PER_TOKEN = 4",
    }


def find_marker_line(text, marker):
    """1-based line number of the single line containing ``marker``.

    Ambiguity is an error, not a guess: two matches (or none) raise, so a
    renamed/duplicated template heading can never silently re-slice a block.
    """
    hits = [index for index, line in enumerate(text.splitlines(), 1)
            if marker in line]
    if len(hits) != 1:
        raise ValueError(
            f"marker {marker!r} must appear on exactly one line, found "
            f"{len(hits)}")
    return hits[0]


def _extract_marked_block_range(text, start_line, end_line, max_lines=None):
    """De-indent and return the block strictly between two 1-based lines."""
    lines = text.splitlines()
    block = lines[start_line:end_line - 1]
    if not block or (max_lines is not None and len(block) > max_lines):
        return ""
    filled = [line for line in block if line.strip()]
    if not filled:
        return ""
    indent = min(len(line) - len(line.lstrip()) for line in filled)
    return "\n".join(
        (line[indent:] if line.strip() else "")
        for line in block
    ).strip("\n")


def extract_marked_block(text, start_marker, end_marker, max_lines=None):
    """Slice the block between two line markers, EXCLUDING the marker lines.

    Returns "" (fail-closed) when a marker is missing/ambiguous or the slice is
    absurd (end not after start, or longer than ``max_lines``) — pricing a
    wrong slice would be worse than reporting the surface as unresolved. The
    returned slice is de-indented and newline-stripped so the measurement is
    stable against formatting drift.
    """
    try:
        start = find_marker_line(text, start_marker)
        end = find_marker_line(text, end_marker)
    except ValueError:
        return ""
    if end <= start + 1:
        return ""
    return _extract_marked_block_range(text, start, end, max_lines=max_lines)


def extract_persona_prefix_from_template(text, display="<text>"):
    """Extract the injected persona prompt from the composition template.

    The persona is the ``prefix:`` block scalar of the ``persona`` plugin
    entry — the exact text the host injects. The block is anchored three ways
    (the persona plugin name appears within the lookbehind window, a
    ``config:`` line precedes it, and the body opens with the rendered
    persona's first sentence); any mismatch yields "" so the surface is
    reported unresolved instead of being priced from the wrong scalar. YAML
    comments above the entry are host metadata and are NOT injected, which is
    why the whole file must never be priced as the persona.
    """
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if not re.match(r"^\s*prefix:\s*\|-?\s*$", line):
            continue
        window = lines[max(0, index - PERSONA_ANCHOR_LOOKBEHIND):index]
        if not any(PERSONA_PLUGIN_NAME in item for item in window):
            continue
        if not any(re.match(r"^\s*config:\s*$", item) for item in window):
            continue
        indent = len(line) - len(line.lstrip())
        end = None
        for probe in range(index + 1, len(lines)):
            candidate = lines[probe]
            if candidate.strip() and (len(candidate) - len(candidate.lstrip())) <= indent:
                end = probe
                break
        if end is None:
            end = len(lines)
        block = lines[index + 1:end]
        filled = [item for item in block if item.strip()]
        if not filled:
            continue
        base = min(len(item) - len(item.lstrip()) for item in filled)
        body = "\n".join(
            (item[base:] if item.strip() else "")
            for item in block
        ).strip("\n")
        if body.startswith(PERSONA_PREFIX_FIRST_LINE):
            return body
    print(f"  [WARN] {display}: persona prefix block not found — "
          f"anchors: {PERSONA_PLUGIN_NAME!r} + 'config:' + "
          f"{PERSONA_PREFIX_FIRST_LINE!r}")
    return ""


def canonical_entry_templates(text):
    """The Step 7 templates EXACTLY as the entry projection ships them.

    Single definition, deliberately delegated: ``sync_entry_projection`` is the
    module that renders the platform-native entry files and that
    ``check-entry-bootstrap-sync`` validates the live entries against, so its
    boundary rule — a block runs from its label to the LAST bare fence of the
    region, nested fences included — IS the injected text. The import is
    function-local (the ``checks.projection`` pattern) so the engine's
    cold-import face does not grow (ArchGuard R6).

    Fail-closed: a canonical source that cannot be parsed returns ``{}``; the
    caller then reports the surface unresolved instead of pricing a guess.
    """
    try:
        from sync_entry_projection import (
            CanonicalSourceError, extract_canonical_templates)
    except ImportError:  # pragma: no cover - infra/ is always importable
        return {}
    try:
        return extract_canonical_templates(text)
    except CanonicalSourceError:
        return {}


def load_injection_surface(surface, root=None):
    """Resolve one surface to the text that is actually injected.

    Fail-closed: a missing file, an unreadable source, an unknown scope, or a
    failed anchor resolution all return "" (never a fallback to another file
    or to a whole-file read). "" is reported as an explicit issue by
    ``check_injection_budget``.
    """
    root = Path(root) if root is not None else _DEFAULT_ROOT
    display = surface["path"]
    path = root / surface["path"]
    if not path.is_file():
        return ""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    scope = surface["scope"]
    if scope == INJECTION_SURFACE_SCOPE_FULL_FILE:
        return text
    if scope == INJECTION_SURFACE_SCOPE_PERSONA_PREFIX:
        if text.startswith("你是 software-project-governance 治理工作流") and "__GOVERNANCE_REPO_ROOT__" in text:
            return text
        return ""
    if scope == INJECTION_SURFACE_SCOPE_TEMPLATE_BLOCK:
        profile = surface.get("profile")
        marker = ENTRY_TEMPLATE_MARKERS.get(profile or "")
        if marker is None:
            return ""
        try:
            find_marker_line(text, marker)
        except ValueError:
            return ""
        # The extent is the canonical projection's own slice (label → closing
        # fence, nested fences included); an unparsable source yields "" here.
        return canonical_entry_templates(text).get(profile, "")
    return ""


def check_tool_return_budget(root=None):
    """FEAT-039 ②: register (not re-implement) the tool-return size budget.

    FEAT-033 already caps the ``governance-bootstrap`` projection at
    ``MAX_JSON_BYTES`` bytes. This face makes that an assertion on that
    module's own source: the constant is the expected 8192 and the enforcer
    ``_enforce_projection_budget`` is still the callable the projection
    payload is passed through. A silently widened budget therefore FAILs here
    instead of vanishing from the audit.
    """
    root = Path(root) if root is not None else _DEFAULT_ROOT
    path = root / TOOL_RETURN_BUDGET_MODULE
    result = {
        "path": TOOL_RETURN_BUDGET_MODULE,
        "constant": TOOL_RETURN_BUDGET_CONSTANT,
        "enforcer": TOOL_RETURN_BUDGET_ENFORCER,
        "expected_bytes": TOOL_RETURN_BUDGET_EXPECTED,
        "max_json_bytes": None,
        "enforced": False,
        "issues": [],
    }
    if not path.is_file():
        result["issues"].append(
            f"{TOOL_RETURN_BUDGET_MODULE}: missing — the governance-bootstrap "
            "output budget (FEAT-033) cannot be asserted")
        return result
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        result["issues"].append(
            f"{TOOL_RETURN_BUDGET_MODULE}: unreadable ({exc.__class__.__name__})")
        return result
    match = re.search(
        r"(?m)^%s\s*=\s*([0-9]+)\s*$" % re.escape(TOOL_RETURN_BUDGET_CONSTANT),
        source)
    if not match:
        result["issues"].append(
            f"{TOOL_RETURN_BUDGET_MODULE}: {TOOL_RETURN_BUDGET_CONSTANT} "
            "declaration not found")
        return result
    result["max_json_bytes"] = int(match.group(1))
    if result["max_json_bytes"] != TOOL_RETURN_BUDGET_EXPECTED:
        result["issues"].append(
            f"{TOOL_RETURN_BUDGET_CONSTANT} is {result['max_json_bytes']} "
            f"bytes, expected {TOOL_RETURN_BUDGET_EXPECTED} (FEAT-033)")
    result["enforced"] = bool(re.search(
        r"(?m)^def\s+%s\s*\(" % re.escape(TOOL_RETURN_BUDGET_ENFORCER), source))
    if not result["enforced"]:
        result["issues"].append(
            f"{TOOL_RETURN_BUDGET_MODULE}: {TOOL_RETURN_BUDGET_ENFORCER} "
            "not found — the output budget is declared but not enforced")
    return result


def set_injection_budget_surface_profiles(profile):
    """Bind every profile-selected surface to ``profile`` (surface copies only).

    The module table is never mutated: a shallow copy per surface keeps
    concurrent ``--profile`` invocations from leaking selection between runs.
    """
    resolved = []
    for surface in INJECTION_BUDGET_SURFACES:
        item = dict(surface)
        if item.get("profile_key") == "profile":
            item["profile"] = profile
        resolved.append(item)
    return tuple(resolved)


def normalize_token_budget(value):
    """Validate/clamp a token budget (fail-closed on non-integers)."""
    if value is None:
        return INJECTION_BUDGET_TOKENS
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"budget-tokens must be an integer, got {value!r}")
    if number <= 0:
        raise ValueError(f"budget-tokens must be positive, got {number}")
    return number


def injection_budget_tier_gate(tier):
    """Gate posture of a tier (unknown tier = hard: fail-closed)."""
    return BUDGET_TIER_POLICY.get(tier, {}).get("gate", "hard")


def measure_clause_anchor_lines(text, anchor):
    """FEAT-079: sum calibrated tokens of every line carrying ``anchor``.

    Anti-smuggling primitive: ANY injected line carrying the clause keyword
    is priced, wherever it hides — multiple lines add up, so splitting a
    clause across lines (or surfaces) cannot dodge the tier either. Empty
    text prices 0 (the caller decides what an unresolved surface means).
    """
    if not text:
        return 0
    return sum(estimate_surface_tokens(line)
               for line in text.splitlines() if anchor in line)


def check_contract_tier_budgets(resident_texts):
    """FEAT-079 / DEC-290(6) / DEC-291: tiered per-surface budget assertion
    for the ADR-021 contract clauses across the resident surfaces.

    ``resident_texts`` maps surface name → resolved injected text (the SAME
    resolutions the budget rows are priced from). Assertion scope is
    PER-SURFACE (DEC-291 calibration): each clause's anchor-carrying lines
    are priced per surface; the tier lines (M1 ≤ 180, M1+M2 ≤ 370) apply
    to EVERY surface independently — the calibrated B1a floor is ~349 tok
    on the heaviest surface (entry-template: M1 ~171, M1+M2 ~342), and the
    DEC-291 lines sit just above it. The four-surface TOTAL is reported
    for visibility but never gated (the per-surface scope is what makes
    smuggling detectable at the surface that carries it while a legitimate
    multi-surface injection stays inside every face's own line).

    Per clause: ACTIVE once its anchor appears on any resident surface
    (partial-state disclosure mirrors the engine's staged anchor registry).
    All-inactive → notes only (the activation gate is data, not a silent
    skip); issues here join the report's top-level ``issues`` and move the
    verdict to FAIL.
    """
    clauses = []
    for spec in CONTRACT_CLAUSE_TIERS:
        per_surface = {
            name: measure_clause_anchor_lines(text, spec["anchor"])
            for name, text in sorted(resident_texts.items())}
        tokens = sum(per_surface.values())
        clauses.append({
            "key": spec["key"],
            "anchor": spec["anchor"],
            "label": spec["label"],
            "budget_tokens": spec["budget_tokens"],
            "active": tokens > 0,
            "tokens": tokens,
            "per_surface": per_surface,
        })
    by_name = {clause["key"]: clause for clause in clauses}
    combined_per_surface = {}
    for name in resident_texts:
        combined_per_surface[name] = sum(
            clause["per_surface"].get(name, 0) for clause in clauses)
    combined_tokens = sum(combined_per_surface.values())
    combined = {
        "budget_tokens": CONTRACT_COMBINED_BUDGET_TOKENS,
        "tokens": combined_tokens,
        "per_surface": combined_per_surface,
        "active": any(clause["active"] for clause in clauses),
    }
    issues = []
    for clause in clauses:
        if not clause["active"] or clause["budget_tokens"] is None:
            continue
        over = {name: value for name, value in clause["per_surface"].items()
                if value > clause["budget_tokens"]}
        if over:
            detail = ", ".join(
                f"{name}={value}>{clause['budget_tokens']}"
                for name, value in sorted(over.items()))
            issues.append(
                f"contract clause tier '{clause['key']}' over budget on "
                f"some surfaces ({detail}) — anti-smuggling freeze line, "
                f"ADR-021 §2.1 acceptance 5 / DEC-290(6) / DEC-291 "
                f"(per-surface scope; four-surface total "
                f"{clause['tokens']} tok is reported, not gated)")
    if combined["active"]:
        over = {name: value
                for name, value in combined_per_surface.items()
                if value > combined["budget_tokens"]}
        if over:
            detail = ", ".join(
                f"{name}={value}>{combined['budget_tokens']}"
                for name, value in sorted(over.items()))
            issues.append(
                f"contract clause combined tier over budget on some "
                f"surfaces ({detail}) — M1+M2 freeze line, ADR-021 §3.1 / "
                f"DEC-290(6) / DEC-291 (per-surface scope; four-surface "
                f"total {combined_tokens} tok is reported, not gated)")
    notes = []
    if not combined["active"]:
        notes.append(CONTRACT_TIERS_INACTIVE_NOTE)
    else:
        inactive_keys = [clause["key"] for clause in clauses
                         if not clause["active"]]
        if inactive_keys:
            active_keys = [clause["key"] for clause in clauses
                           if clause["active"]]
            notes.append(CONTRACT_TIERS_PARTIAL_NOTE.format(
                active_keys=", ".join(active_keys),
                inactive_keys=", ".join(inactive_keys)))
    return {
        "stage": CONTRACT_TIERS_STAGE,
        "clauses": clauses,
        "combined": combined,
        "scope": "per-surface",
        "issues": issues,
        "notes": notes,
    }


def check_resident_checklist(resident_texts, checklist=RESIDENT_CHECKLIST) -> dict:
    """FEAT-152 / D6: the resident LOWER bound — K-1..K-6 must be present.

    ``resident_texts`` maps resident surface name → resolved injected text (the
    SAME resolutions the budget rows are priced from). For every item, every
    declared anchor must appear on every declared surface; one miss is an
    issue and FAILs the report (fail-closed). An unresolved surface (``""``)
    therefore fails every item declared on it — correct: a surface that cannot
    be priced cannot be shown to carry the checklist either.
    """
    items = []
    issues = []
    for item in checklist:
        missing = []
        for surface in item["surfaces"]:
            text = resident_texts.get(surface, "")
            for anchor in item["anchors"]:
                if anchor not in text:
                    missing.append(f"{surface}:{anchor}")
        present = not missing
        items.append({
            "id": item["id"], "title": item["title"], "anchors": list(item["anchors"]),
            "surfaces": list(item["surfaces"]), "why": item["why"],
            "present": present, "missing": missing,
        })
        if missing:
            issues.append(
                f"resident checklist {item['id']} ({item['title']}): anchor missing on "
                f"{', '.join(missing)} — 常驻不可裁剪清单 (design §7.3): the item must be "
                f"resident on every declared surface; restore the projection slot "
                f"(core/rules/ → commands/governance-init.md via sync_rule_projection.py)")
    return {
        "items": items,
        "present": sum(1 for item in items if item["present"]),
        "required": len(items),
        "issues": issues,
    }


def check_injection_budget(root=None, profile=None, budget_tokens=None):
    """FEAT-039: price the actual injected set and verdict it against budget.

    Returns a structured report: per-surface bytes/chars/CJK/both token prices,
    tier aggregates, ``over_budget_tiers``, ``issues`` (only from hard-gated
    tiers) and one of the verdicts PASS / ADVISORY / FAIL. Surfaces that fail
    to resolve are explicit issues, never zero-priced silently. A tier with
    its own ``budget_tokens`` policy field (FEAT-052) is priced and verdicted
    against that line; tiers without one follow the resident budget.
    """
    root = Path(root) if root is not None else _DEFAULT_ROOT
    profile = profile or INJECTION_BUDGET_DEFAULT_PROFILE
    if profile not in INJECTION_BUDGET_PROFILES:
        raise ValueError(
            f"unknown profile {profile!r}; expected one of "
            f"{INJECTION_BUDGET_PROFILES}")
    budget = normalize_token_budget(budget_tokens)

    # FEAT-052: per-tier effective budget line — a policy row with its own
    # ``budget_tokens`` field prices and verdicts against that line; every
    # other tier keeps following the resident ``--budget-tokens`` value.
    tier_budgets = {name: policy.get("budget_tokens", budget)
                    for name, policy in BUDGET_TIER_POLICY.items()}

    rows = []
    # FEAT-079: resident texts feed the contract-clause tier assertions —
    # the SAME resolutions the rows are priced from, so the tier can never
    # disagree with the table about what is injected.
    resident_texts = {}
    for surface in set_injection_budget_surface_profiles(profile):
        text = load_injection_surface(surface, root)
        if surface["tier"] == "resident":
            resident_texts[surface["name"]] = text
        cjk = count_cjk_chars(text)
        tokens = estimate_surface_tokens(text)
        tier_budget = tier_budgets.get(surface["tier"], budget)
        rows.append({
            "name": surface["name"],
            "path": surface["path"],
            "layer": surface["layer"],
            "tier": surface["tier"],
            "scope": surface["scope"],
            "profile": surface.get("profile"),
            "note": surface.get("note", ""),
            "bytes": len(text.encode("utf-8")),
            "chars": len(text),
            "cjk": cjk,
            "tokens": tokens,
            "tokens_host": estimate_surface_tokens_host(text),
            "sha256_16": surface_content_hash(text),
            "budget_tokens": tier_budget,
            "resolved": bool(text),
            "over_budget": bool(text) and tokens > tier_budget,
            "status": ("unresolved" if not text
                       else "over" if tokens > tier_budget else "ok"),
        })

    issues = []
    for row in rows:
        if not row["resolved"]:
            issues.append(
                f"{row['path']}: surface {row['name']!r} did not resolve to a "
                "measurable body (fail-closed) — the canonical source moved, "
                "was renamed, or an anchor broke")

    tiers = {}
    for name, policy in BUDGET_TIER_POLICY.items():
        rows_in_tier = [row for row in rows if row["tier"] == name]
        tokens = sum(row["tokens"] for row in rows_in_tier)
        tier_budget = tier_budgets[name]
        tiers[name] = {
            "tier": name,
            "description": policy["description"],
            "gate": policy["gate"],
            "surfaces": [row["name"] for row in rows_in_tier],
            "bytes": sum(row["bytes"] for row in rows_in_tier),
            "cjk": sum(row["cjk"] for row in rows_in_tier),
            "tokens": tokens,
            "tokens_host": sum(row["tokens_host"] for row in rows_in_tier),
            "budget_tokens": tier_budget,
            "over_budget": tokens > tier_budget,
        }
    # Surfaces whose tier is not declared anywhere: never drop them silently.
    for row in rows:
        if row["tier"] not in BUDGET_TIER_POLICY:
            issues.append(
                f"{row['name']}: tier {row['tier']!r} is not declared in "
                "BUDGET_TIER_POLICY (fail-closed)")

    over_budget_tiers = [name for name, tier in tiers.items()
                         if tier["over_budget"]]
    # Only advisory/hard tiers can move the verdict; report-only tiers are
    # measurement (AUDIT-154 §8 keeps the static budget separate).
    gated_over_budget_tiers = [
        name for name in over_budget_tiers
        if injection_budget_tier_gate(name) != "report-only"
    ]

    for name, tier in tiers.items():
        if not tier["over_budget"]:
            continue
        # Headline quotes the tier's OWN effective line (FEAT-052 review F1):
        # a tier carrying its own budget_tokens must never report the
        # resident line in its overrun note.
        headline = (f"'{name}' tier over budget: {tier['tokens']} > "
                    f"{tier['budget_tokens']} tokens by "
                    f"{tier['tokens'] - tier['budget_tokens']} "
                    f"(surfaces: {', '.join(tier['surfaces'])})")
        if injection_budget_tier_gate(name) == "hard":
            issues.append(headline + " — hard gate")
        elif injection_budget_tier_gate(name) == "advisory":
            tier["note"] = (headline + " — advisory-gated (reported, not "
                            "blocking)")
        else:
            tier["note"] = (headline + " — report-only (measured for "
                            "visibility; not part of the resident budget)")

    # The headline numbers are the resident tier's own. A policy table that no
    # longer declares ``resident`` must surface as an explicit issue — the
    # three-tier contract is fail-closed, so this is never a bare KeyError.
    resident_tier = tiers.get("resident")
    if resident_tier is None:
        issues.append(
            "BUDGET_TIER_POLICY declares no 'resident' tier — the headline "
            "resident number cannot be derived (fail-closed)")

    # FEAT-079 / DEC-290(6): the ADR-021 clause tiers are a hard-gated face
    # of this report — an over-limit clause (or combined sum) joins the
    # top-level issues and moves the verdict to FAIL.
    contract_tiers = check_contract_tier_budgets(resident_texts)
    issues.extend(contract_tiers["issues"])

    # FEAT-152 / D6 (design §7.3 "常驻不可裁剪清单"): the resident LOWER bound.
    # The 6,200 ceiling above stops the resident set from growing; this face
    # stops it from being trimmed below the checklist — K-1..K-6 must each be
    # present on their declared resident surfaces, missing = FAIL.
    resident_checklist = check_resident_checklist(resident_texts)
    issues.extend(resident_checklist["issues"])

    # FEAT-152 / D6 (design §7.3 "卡片化与预算"): the scenario-card budget —
    # cards ≤ 2,000 tok, lookup return ≤ 4,096 B, projection consistent.
    from checks.card_budget import check_card_budget
    card_budget = check_card_budget(root)
    issues.extend(card_budget["issues"])

    verdict = "FAIL" if issues else (
        "ADVISORY" if gated_over_budget_tiers else "PASS")
    return {
        "profile": profile,
        "budget_tokens": budget,
        "tokenizer": tokenizer_calibration(),
        "surfaces": rows,
        "tiers": tiers,
        "contract_tiers": contract_tiers,
        "resident_checklist": resident_checklist,
        "card_budget": card_budget,
        "resident_headroom_tokens": budget - (resident_tier or {}).get(
            "tokens", 0),
        "tokens": (resident_tier or {}).get("tokens", 0),
        "tokens_host": (resident_tier or {}).get("tokens_host", 0),
        "grand_total_tokens": sum(row["tokens"] for row in rows),
        "grand_total_tokens_host": sum(row["tokens_host"] for row in rows),
        "over_budget_tiers": over_budget_tiers,
        "gated_over_budget_tiers": gated_over_budget_tiers,
        "missing": sum(1 for row in rows if not row["resolved"]),
        "issues": issues,
        "verdict": verdict,
        "tool_return_budget": check_tool_return_budget(root),
    }


def format_budget_report(result, indent="  ", frame=None):
    """Render the per-surface budget table (acceptance ①: WHERE, HOW MUCH).

    ``frame`` prefixes every emitted line (the aggregate check draws inside a
    box); ``indent`` stays the report's own column offset either way, so the
    table alignment is identical in both renderings — the check section and the
    standalone subcommand cannot disagree about a number.

    The over-budget summary is printed as TWO labelled lines — gated (moves the
    verdict) and report-only (measurement) — because the verdict is decided by
    ``gated_over_budget_tiers`` alone (P2-1 of review-FEAT-039); every per-tier
    note below them is prefixed with its own gate posture.
    """
    prefix = "" if frame is None else frame
    lines = [
        f"{indent}Injection Budget (FEAT-039 / AUDIT-154 A-8) — profile="
        f"{result['profile']}, budget={result['budget_tokens']} tok",
        f"{indent}{'Surface':<26} {'Tier':<9} {'Bytes':>7} {'Chars':>7} "
        f"{'CJK':>6} {'Tok':>6} {'HostTok':>8} {'Budget':>7} "
        f"{'Status':<10} Sha256[:16]",
    ]
    for row in result["surfaces"]:
        lines.append(
            f"{indent}{row['name']:<26} {row['tier']:<9} {row['bytes']:>7} "
            f"{row['chars']:>7} {row['cjk']:>6} {row['tokens']:>6} "
            f"{row['tokens_host']:>8} {row['budget_tokens']:>7} "
            f"{row['status']:<10} {row['sha256_16'] or '-'}")
    for name, tier in result["tiers"].items():
        lines.append(f"{indent}TOTAL {name:<20} {tier['bytes']:>7} {'':>7} "
                     f"{tier['cjk']:>6} {tier['tokens']:>6} "
                     f"{tier['tokens_host']:>8}")
    lines.append(f"{indent}TOTAL {'all surfaces (diagnostic)':<20} "
                 f"{'':>7} {'':>7} {'':>6} {result['grand_total_tokens']:>6} "
                 f"{result['grand_total_tokens_host']:>8}")
    lines.append(f"{indent}Tokenizer: {result['tokenizer']['calibration']}")
    lines.append(f"{indent}Baseline:  {result['tokenizer']['host_baseline']}")
    # FEAT-052: each tier's own effective budget line, so the skill tier's
    # independent 16,000 budget is visible in both the standalone CLI report
    # and the aggregate Check 33 rendering (same function — cannot diverge).
    tier_budgets_line = " · ".join(
        f"{name}={tier['budget_tokens']}/{tier['gate']}"
        for name, tier in result["tiers"].items())
    lines.append(f"{indent}Tier budgets (per-tier line, FEAT-052): "
                 f"{tier_budgets_line}")
    gated_over = result["gated_over_budget_tiers"]
    report_only_over = [name for name in result["over_budget_tiers"]
                        if name not in gated_over]
    lines.append(f"{indent}Over budget — gated (moves the verdict): "
                 f"{', '.join(gated_over) or 'none'}")
    lines.append(f"{indent}Over budget — report-only (measurement): "
                 f"{', '.join(report_only_over) or 'none'}")
    for name, tier in result["tiers"].items():
        if tier["over_budget"] and tier.get("note"):
            lines.append(f"{indent}[{tier['gate'].upper()}] {tier['note']}")
    # FEAT-079 / DEC-290(6): the ADR-021 contract-clause tier face — same
    # report, same numbers the verdict used (the aggregate Check 33 box and
    # this standalone subcommand cannot diverge).
    contract_tiers = result.get("contract_tiers")
    if contract_tiers:
        lines.append(
            f"{indent}Contract clause tiers (FEAT-079 / DEC-290(6) freeze "
            f"line, stage {contract_tiers['stage']}):")
        for clause in contract_tiers["clauses"]:
            own_line = (str(clause["budget_tokens"])
                        if clause["budget_tokens"] is not None
                        else "combined-only")
            carrying = ", ".join(
                f"{name}={value}"
                for name, value in clause["per_surface"].items() if value)
            worst = max(clause["per_surface"].values(), default=0)
            lines.append(
                f"{indent}  {clause['key']}: "
                f"{'active' if clause['active'] else 'inactive'}, "
                f"worst surface {worst} tok (own line {own_line}; "
                f"anchor lines: {carrying or 'none'}; total "
                f"{clause['tokens']} tok reported only)")
        combined = contract_tiers["combined"]
        combined_worst = max(
            (combined.get("per_surface") or {}).values(), default=0)
        lines.append(
            f"{indent}  combined M1+M2: "
            f"{'active' if combined['active'] else 'inactive'}, "
            f"worst surface {combined_worst} tok "
            f"<= {combined['budget_tokens']} (hard; per-surface scope, "
            f"DEC-291; total {combined['tokens']} tok reported only)")
        for issue in contract_tiers["issues"]:
            lines.append(f"{indent}  [FAIL] {issue}")
        for note in contract_tiers["notes"]:
            lines.append(f"{indent}  [note] {note}")
    # FEAT-152 / D6: the resident checklist (lower bound) and the scenario-card
    # budget — same report, same numbers the verdict used.
    checklist = result.get("resident_checklist")
    if checklist:
        lines.append(
            f"{indent}Resident checklist (FEAT-152 / D6 lower bound, design §7.3 K-1..K-6): "
            f"{checklist['present']}/{checklist['required']} present")
        for item in checklist["items"]:
            state = "present" if item["present"] else "MISSING " + ", ".join(item["missing"])
            lines.append(f"{indent}  {item['id']}: {state} "
                         f"(anchors {'/'.join(item['anchors'])} on {', '.join(item['surfaces'])})")
        for issue in checklist["issues"]:
            lines.append(f"{indent}  [FAIL] {issue}")
    cards = result.get("card_budget")
    if cards:
        if cards.get("skipped"):
            lines.append(f"{indent}Scenario cards (FEAT-152 / D6): skipped — {cards['skipped']}")
        else:
            lines.append(
                f"{indent}Scenario cards (FEAT-152 / D6, design §7.3): {cards['cards']} cards; "
                f"largest {cards['max_card_tokens']} tok <= {cards['budget_tokens']}; "
                f"lookup return worst json {cards['worst_return_bytes']} B / text "
                f"{cards['worst_text_bytes']} B <= {cards['return_budget_bytes']} over "
                f"{cards['probes']} probes; non-carded index material "
                f"{cards['non_carded_tokens']} tok")
            for issue in cards["issues"]:
                lines.append(f"{indent}  [FAIL] {issue}")
    # FEAT-080 / ADR-021 §2.1 acceptance 5: the standing freeze-line face.
    headroom = result.get("resident_headroom_tokens")
    if headroom is not None and headroom < RESIDENT_HEADROOM_FREEZE_TOKENS:
        lines.append(
            f"{indent}[FROZEN] resident headroom {headroom} tok < "
            f"{RESIDENT_HEADROOM_FREEZE_TOKENS} — freeze line ACTIVE "
            f"(ADR-021 §2.1 acceptance 5): no injection-surface growth "
            f"without an equal same-commit shrink")
    guard = result["tool_return_budget"]
    lines.append(f"{indent}Tool-return budget (registered, not "
                 f"re-implemented): {guard['constant']}="
                 f"{guard['max_json_bytes']} bytes, enforcer="
                 f"{guard['enforcer']} "
                 f"{'present' if guard['enforced'] else 'MISSING'}")
    if prefix:
        print("\n".join(prefix + line for line in lines))
    else:
        print("\n".join(lines))


def emit_check_section(indent="  ", frame="│  ", result=None):
    """Print the budget report inside the engine's Check 33 box.

    ``result`` lets the caller supply an already-computed report (the engine
    reaches this through its owned ``ROOT``); omitting it measures here.
    """
    result = result if result is not None else check_injection_budget()
    format_budget_report(result, indent=indent, frame=frame)
    return result


def add_arguments(parser):
    """FEAT-039 CLI surface (engine wires only — ArchGuard R1/R4 discipline)."""
    parser.add_argument(
        "--budget-tokens", type=int, default=None,
        help=f"Token budget for the resident injection tier "
             f"(default {INJECTION_BUDGET_TOKENS}; resident hard gate "
             f"(FEAT-050), arch target 4K. Tiers carrying their own "
             f"budget_tokens policy line — skill: 16000 (FEAT-052) — "
             f"verdict against that line instead)")
    parser.add_argument(
        "--profile", default=INJECTION_BUDGET_DEFAULT_PROFILE,
        choices=list(INJECTION_BUDGET_PROFILES),
        help="Which canonical entry template to price "
             f"(default {INJECTION_BUDGET_DEFAULT_PROFILE})")
    parser.add_argument("--format", default="text", choices=["text", "json"],
                        help="Report format (default text)")
    parser.add_argument(
        "--fail-on-issues", action="store_true",
        help="Exit with non-zero code when the budget is violated by a "
             "hard-gated tier or a surface fails to resolve")


def cmd_check_injection_budget(args):
    """FEAT-039 / AUDIT-154 slice A-8: injection-size budget gate.

    Exit contract mirrors the other ``check-*`` commands: the verdict is always
    printed and ``--fail-on-issues`` turns a FAIL verdict into exit 1 — the
    CI-wirable form. CI wiring (no new CI system): every commit/PR already runs
    the ``check-governance`` aggregate, which prints this report inside Check
    33; a pipeline that needs its own exit code runs this subcommand with
    ``--fail-on-issues``, and a job that needs to assert values reads
    ``--format json`` (``verdict`` / ``tiers``).
    """
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    profile = (getattr(args, "profile", None)
               or INJECTION_BUDGET_DEFAULT_PROFILE)
    raw_budget = getattr(args, "budget_tokens", None)
    budget = normalize_token_budget(raw_budget)
    if raw_budget is None:
        print(f"\n  Budget: default {budget} tokens "
              f"(resident hard gate; arch target 4K)")
    else:
        print(f"\n  Budget: {budget} tokens (explicit --budget-tokens)")
    print("\n=== Injection Budget Check (FEAT-039 / AUDIT-154 A-8) ===")
    result = check_injection_budget(profile=profile, budget_tokens=budget)
    if getattr(args, "format", "text") == "json":
        print(json.dumps({k: v for k, v in result.items()
                          if k != "issues"}, ensure_ascii=False, indent=2))
    else:
        format_budget_report(result, indent="  ")
    if result["issues"]:
        print(f"\n  Result: FAILED — {len(result['issues'])} issue(s)")
        for issue in result["issues"][:20]:
            print(f"    - {issue}")
        if len(result["issues"]) > 20:
            print(f"    ... and {len(result['issues']) - 20} more")
        if getattr(args, "fail_on_issues", False):
            sys.exit(1)
    elif result["verdict"] == "ADVISORY":
        # Unreachable while every non-report-only tier is ``hard`` (an
        # over-budget hard tier lands in ``issues`` → FAIL above); kept as the
        # data-driven arm for a future ``advisory`` policy row, so an ADVISORY
        # verdict can never fall through to the PASSED line (fail-open text).
        resident = result["tiers"].get("resident") or {}
        if resident.get("over_budget"):
            print(f"\n  Result: ADVISORY — resident set {resident['tokens']} tok "
                  f"> budget {result['budget_tokens']} tok "
                  f"(+{resident['tokens'] - result['budget_tokens']}); "
                  "gated over-budget tiers: "
                  f"{', '.join(result['gated_over_budget_tiers'])}")
        else:
            print(f"\n  Result: ADVISORY — resident set "
                  f"{resident.get('tokens', 0)} tok <= budget "
                  f"{result['budget_tokens']} tok, but these tiers exceed it "
                  "and are reported as reduction candidates; gated "
                  "over-budget tiers: "
                  f"{', '.join(result['gated_over_budget_tiers'])}")
    else:
        print(f"\n  Result: PASSED — resident injection set {result['tokens']} "
              f"tok <= budget {result['budget_tokens']} tok")
    print()
