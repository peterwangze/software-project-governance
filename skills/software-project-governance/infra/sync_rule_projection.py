"""FEAT-151 / D5 — Markdown rule cards are the single authority; every other
copy is a generated projection.

docs/architecture/governance-records-evolution-design.md §5.3 (form B) and
§7.3 ("单一权威与生成投影（D5）"): rules stay prose, line-reviewable, and
are projected **verbatim** into the injection surfaces — never rewritten —
so the hand-copied duplicates (E2) cannot drift again.

Author workflow (§7.3):

    edit ONE card  →  run this generator (``--write``)  →  regenerate the
    e2e byte mirrors (``verify_workflow.py release-projection --write`` —
    ``project/e2e-test-project/**`` copies SKILL.md / governance.md /
    overview.md / governance-init.md verbatim and is guarded by
    ``check-projection-sync``)  →  ``check-injection-contract`` (anchor
    existence + projection consistency)  →  commit card + generated files
    together.

Shapes
------
A card lives in ``core/rules/<card>.md`` — one rule or one mutually
exclusive scenario per card — and carries one or more anchor blocks::

    <!-- spg-rule:<anchor> -->
    <verbatim lines>
    <!-- /spg-rule -->

Prose outside anchor blocks is card-local context and is never projected.

A target file carries one slot per projection. The slot marker names its
card and anchor, so an editor sees at a glance that the region is generated::

    <!-- spg-projected:<card>/<anchor> -->
    <verbatim copy of the anchor block>
    <!-- /spg-projection -->

``core/rules/projections.json`` is the manifest of §7.3 — "projection slot →
card path + anchor" — and inventories EVERY slot: the same (target, card,
anchor) may be listed more than once (``commands/governance-init.md`` carries
one slot per Step 7 template), each row under a distinct id.

Boundaries (fail-closed)
------------------------
* ``check_rule_projection`` reports: missing / surplus / orphan / damaged
  slots, content drift (with the first differing line), hand copies (E2: "0
  组，全部为生成投影") and — for the canonical entry source — slots that
  reach no rendered entry template.
* The hand-copy index is EVERY anchor block of EVERY card (not only the
  blocks a file projects), and the scan surface (``hand_copy_scan_files``)
  is every manifest target plus every markdown file of the product tree
  (``PRODUCT_TREE_ROOTS``: the released rule references, the host templates,
  the stage skills). A block line that survives outside a slot anywhere on
  that surface is reported; a well-formed slot in a file the manifest does
  not list is an orphan (the manifest claims to inventory every slot).
  Deliberately NOT scanned — none of them is a hand-maintained injection
  surface: the cards themselves, ``tests`` / ``fixtures`` directories
  (negative samples may quote a rule), governance records and design docs
  (quotations), the rendered entries (``CLAUDE.md`` / ``AGENTS.md`` are
  re-rendered wholesale by ``sync_entry_projection``; guarded by
  ``check-entry-bootstrap-sync``) and the e2e byte mirrors (guarded by
  ``check-projection-sync``).
* ``apply_rule_projection`` rewrites drifted slots only, is idempotent,
  keeps the target's EOL form, and REFUSES to write while any structural
  issue stands (a half-applied projection would hide the damage). Hand
  copies are reported, never auto-rewritten (only their author knows which
  copy is meant), so they stay in ``issues`` after a write.
* Entry files (``CLAUDE.md`` / ``AGENTS.md``) are rendered from the
  canonical Step 7 templates by ``sync_entry_projection``; this generator
  composes that renderer (``--write`` re-syncs entries) instead of writing
  the entry files a second time — a direct write would be overwritten by
  the next entry regeneration.
* ``rule_projection_status`` (the ``check-injection-contract`` bridge)
  returns ``skipped`` ONLY for a root that carries neither a manifest nor a
  rules directory; any such evidence with the cards missing is damage and
  fails closed.

CLI (mirrors ``sync_entry_projection.py`` — read-only by default; there is
no ``--check`` flag)::

    python sync_rule_projection.py [--root <repo>] [--format text|json]
        [--fail-on-issues]            # check only (default)
        [--write | --dry-run] [--no-entry-sync]

Exit codes: 0 = clean (or FAILED without ``--fail-on-issues``, report-only),
1 = issues with ``--fail-on-issues``, 2 = structural error (bad manifest).
"""

from __future__ import annotations

import os, sys  # noqa: E401
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # python -I drops the script dir (FIX-556)

import argparse
import json
import re
import sys
from collections import OrderedDict
from pathlib import Path

RULES_DIR = Path("skills") / "software-project-governance" / "core" / "rules"
#: FEAT-152 / D6: generated scenario cards (``sync_scenario_cards``) are
#: verbatim projections of behavior-protocol.md / TOOLS.md, never hand-maintained
#: injection surfaces — excluded from the E2 scan like the rule cards themselves.
SCENARIO_CARDS_DIR = Path("skills") / "software-project-governance" / "core" / "cards"
MANIFEST_NAME = "projections.json"
MANIFEST_PATH = RULES_DIR / MANIFEST_NAME
SCHEMA_VERSION = 1

#: The canonical entry source — CLAUDE.md / AGENTS.md are rendered from its
#: Step 7 templates (sync_entry_projection). Declared here as well so this
#: module has no import-time dependency on its sibling.
CANONICAL_SOURCE = Path("commands") / "governance-init.md"
#: Workspace roots whose entry files are re-rendered by ``--write`` (the same
#: two roots ``check-entry-bootstrap-sync`` guards).
ENTRY_ROOTS = (Path("."), Path("project") / "e2e-test-project")

#: E2 scan surface besides the manifest targets: the markdown of the product
#: tree (the plugin's own directories — released rule references, host
#: templates, stage skills). See the module docstring for what is
#: deliberately not scanned.
PRODUCT_TREE_ROOTS = (
    Path("skills"), Path("commands"), Path("agents"), Path("adapters"),
    Path("agent-presets"), Path(".claude-plugin"), Path(".codex-plugin"), Path(".agents"),
)
_SCAN_SUFFIXES = (".md", ".md.template")
_SCAN_SKIP_DIRS = frozenset({"tests", "fixtures", "__pycache__", "node_modules"})

_ID_PATTERN = r"[a-z0-9][a-z0-9-]*"
_ANCHOR_OPEN_LINE = re.compile(rf"<!-- spg-rule:({_ID_PATTERN}) -->[ \t]*")
_ANCHOR_CLOSE_LINE = re.compile(r"<!-- /spg-rule -->[ \t]*")
_SLOT_OPEN_LINE = re.compile(rf"<!-- spg-projected:({_ID_PATTERN})/({_ID_PATTERN}) -->[ \t]*")
_SLOT_CLOSE_LINE = re.compile(r"<!-- /spg-projection -->[ \t]*")
#: Lines shorter than this (or table structure / marker lines) are too
#: generic to count as a hand copy of a rule line.
_HAND_COPY_MIN_CHARS = 12


class RuleProjectionError(ValueError):
    """Structural damage to a card, a slot or the manifest (fail-closed)."""


# ── text helpers ───────────────────────────────────────────────────────────

def _default_root() -> Path:
    # infra/ → software-project-governance/ → skills/ → repository root.
    return Path(__file__).resolve().parents[3]


def _normalize(text: str) -> str:
    return text.replace("\r\n", "\n")


def _normalize_block(text: str) -> str:
    """The one comparison caliber for anchor blocks and slot bodies.

    Edge blank lines are not content: leading blank lines are dropped, the
    block ends with exactly one newline. Interior lines stay verbatim.
    """
    lines = _normalize(text).split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines) + "\n" if lines else ""


def _read_raw(path: Path) -> str:
    # FIX-440 precedent: read with newline translation disabled so the
    # target's true EOL form survives the splice.
    with open(path, "r", encoding="utf-8", newline="") as handle:
        return handle.read()


def _write_raw(path: Path, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def _first_diff(left: str, right: str) -> int:
    """1-based index of the first differing line, or 0 when equal."""
    a, b = left.split("\n"), right.split("\n")
    for index in range(max(len(a), len(b))):
        x = a[index] if index < len(a) else None
        y = b[index] if index < len(b) else None
        if x != y:
            return index + 1
    return 0


# ── cards ──────────────────────────────────────────────────────────────────

def parse_card(text: str, *, card_id: str = "<card>") -> "OrderedDict[str, str]":
    """Return ``{anchor_id: verbatim block}`` for one card (document order).

    Fail-closed on a duplicate anchor id, an unclosed or nested anchor, an
    empty anchor, or a close marker without an open marker.
    """
    blocks: "OrderedDict[str, str]" = OrderedDict()
    open_id = None
    open_line = 0
    body: list[str] = []
    for lineno, line in enumerate(_normalize(text).split("\n"), 1):
        open_match = _ANCHOR_OPEN_LINE.fullmatch(line)
        close_match = _ANCHOR_CLOSE_LINE.fullmatch(line)
        if open_match:
            if open_id is not None:
                raise RuleProjectionError(
                    f"{card_id}:{lineno}: nested rule anchor {open_match.group(1)!r} "
                    f"inside {open_id!r} (close the first anchor)")
            anchor = open_match.group(1)
            if anchor in blocks:
                raise RuleProjectionError(
                    f"{card_id}:{lineno}: duplicate anchor {anchor!r} (anchor ids are unique per card)")
            open_id, open_line, body = anchor, lineno, []
        elif close_match:
            if open_id is None:
                raise RuleProjectionError(
                    f"{card_id}:{lineno}: rule anchor close marker without an open marker")
            block = _normalize_block("\n".join(body) + "\n")
            if not block:
                raise RuleProjectionError(
                    f"{card_id}:{open_line}: empty rule anchor {open_id!r}")
            blocks[open_id] = block
            open_id = None
        elif open_id is not None:
            body.append(line)
    if open_id is not None:
        raise RuleProjectionError(
            f"{card_id}:{open_line}: unclosed rule anchor {open_id!r}")
    return blocks


# ── manifest ───────────────────────────────────────────────────────────────

def _validate_projection(record, index: int) -> dict:
    if not isinstance(record, dict):
        raise RuleProjectionError(f"{MANIFEST_NAME}: projections[{index}] must be an object")
    for key in ("id", "target", "card", "anchor"):
        value = record.get(key)
        if not isinstance(value, str) or not value.strip():
            raise RuleProjectionError(
                f"{MANIFEST_NAME}: projections[{index}].{key} must be a non-empty string")
    projection = {key: record[key].strip() for key in ("id", "target", "card", "anchor")}
    target = projection["target"].replace("\\", "/")
    if target.startswith("/") or ".." in target.split("/"):
        raise RuleProjectionError(
            f"{MANIFEST_NAME}: projection {projection['id']!r} target must be repository-relative: {target!r}")
    projection["target"] = target
    # ``card`` is the card id — the file stem of ``core/rules/<card>.md`` and
    # the very id the slot marker carries (``spg-projected:<card>/<anchor>``).
    if not re.fullmatch(_ID_PATTERN, projection["card"]):
        raise RuleProjectionError(
            f"{MANIFEST_NAME}: projection {projection['id']!r} card must be a card id "
            f"([a-z0-9-], the stem of a .md file inside {RULES_DIR.as_posix()}), got {projection['card']!r}")
    if not re.fullmatch(_ID_PATTERN, projection["anchor"]):
        raise RuleProjectionError(
            f"{MANIFEST_NAME}: projection {projection['id']!r} has a malformed anchor id {projection['anchor']!r}")
    return projection


def load_manifest(root: Path) -> dict:
    """Load and validate ``core/rules/projections.json`` together with every card.

    The manifest is the complete inventory: every card in ``core/rules/`` must
    be projected somewhere (an unprojected card is an orphan authority), every
    referenced anchor must exist, ids are unique.
    """
    root = Path(root)
    manifest_path = root / MANIFEST_PATH
    if not manifest_path.is_file():
        raise RuleProjectionError(f"rule projection manifest missing: {MANIFEST_PATH.as_posix()}")
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuleProjectionError(f"{MANIFEST_PATH.as_posix()}: cannot parse manifest: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != SCHEMA_VERSION:
        raise RuleProjectionError(
            f"{MANIFEST_PATH.as_posix()}: unsupported schema_version "
            f"{payload.get('schema_version') if isinstance(payload, dict) else '<non-object>'!r}; "
            f"expected {SCHEMA_VERSION}")
    records = payload.get("projections")
    if not isinstance(records, list) or not records:
        raise RuleProjectionError(f"{MANIFEST_PATH.as_posix()}: projections must be a non-empty list")
    projections = [_validate_projection(record, index) for index, record in enumerate(records)]

    seen_ids: dict[str, int] = {}
    for index, projection in enumerate(projections):
        if projection["id"] in seen_ids:
            raise RuleProjectionError(
                f"{MANIFEST_NAME}: duplicate projection id {projection['id']!r} "
                f"(projections[{seen_ids[projection['id']]}] and projections[{index}])")
        seen_ids[projection["id"]] = index

    rules_dir = root / RULES_DIR
    cards: "OrderedDict[str, OrderedDict[str, str]]" = OrderedDict()
    for card_path in sorted(rules_dir.glob("*.md")):
        cards[card_path.stem] = parse_card(_read_raw(card_path), card_id=card_path.name)

    for projection in projections:
        card = projection["card"]
        if card not in cards:
            raise RuleProjectionError(
                f"{MANIFEST_NAME}: projection {projection['id']!r} references unknown card {card!r} "
                f"(no {card}.md in {RULES_DIR.as_posix()})")
        if projection["anchor"] not in cards[card]:
            raise RuleProjectionError(
                f"{MANIFEST_NAME}: projection {projection['id']!r} references unknown anchor "
                f"{card}/{projection['anchor']}")
    referenced = {projection["card"] for projection in projections}
    for card in cards:
        if card not in referenced:
            raise RuleProjectionError(
                f"{card}.md: card is projected nowhere (every card in {RULES_DIR.as_posix()} "
                f"needs a {MANIFEST_NAME} row — an unprojected card is an orphan authority)")
    return {
        "schema_version": SCHEMA_VERSION,
        "projections": projections,
        "cards": cards,
    }


# ── slots ──────────────────────────────────────────────────────────────────

def slot_spans(text: str, *, path: str = "<text>") -> list[dict]:
    """Every projection slot in ``text`` (document order), as offsets into the
    LF-normalized text: ``start``/``end`` bracket the whole slot including
    both marker lines; ``content_start``/``content_end`` bracket the body.

    Fail-closed on an unclosed or nested slot and on a dangling close marker.
    """
    norm = _normalize(text)
    spans: list[dict] = []
    open_slot = None
    offset = 0
    for lineno, line in enumerate(norm.splitlines(keepends=True), 1):
        stripped = line.rstrip("\n")
        open_match = _SLOT_OPEN_LINE.fullmatch(stripped)
        close_match = _SLOT_CLOSE_LINE.fullmatch(stripped)
        if open_match:
            if open_slot is not None:
                raise RuleProjectionError(
                    f"{path}:{lineno}: nested projection slot {open_match.group(1)}/{open_match.group(2)} "
                    f"inside the slot opened at line {open_slot['line']}")
            open_slot = {
                "card": open_match.group(1),
                "anchor": open_match.group(2),
                "start": offset,
                "content_start": offset + len(line),
                "line": lineno,
            }
        elif close_match:
            if open_slot is None:
                raise RuleProjectionError(
                    f"{path}:{lineno}: projection close marker without an open marker")
            open_slot["content_end"] = offset
            open_slot["end"] = offset + len(line)
            spans.append(open_slot)
            open_slot = None
        offset += len(line)
    if open_slot is not None:
        raise RuleProjectionError(
            f"{path}:{open_slot['line']}: unclosed projection slot {open_slot['card']}/{open_slot['anchor']}")
    return spans


def _slot_body(norm: str, span: dict) -> str:
    return _normalize_block(norm[span["content_start"]:span["content_end"]])


def _hand_copies(norm: str, spans: list[dict], block_lines: dict, path: str) -> list[str]:
    """Block lines that appear outside every slot (E2 guard)."""
    issues = []
    offset = 0
    lineno = 0
    span_index = 0
    for line in norm.splitlines(keepends=True):
        lineno += 1
        line_start, line_end = offset, offset + len(line)
        offset = line_end
        while span_index < len(spans) and spans[span_index]["end"] <= line_start:
            span_index += 1
        inside = span_index < len(spans) and spans[span_index]["start"] < line_end
        if inside:
            continue
        origin = block_lines.get(line.rstrip())
        if origin is not None:
            issues.append(
                f"{path}: hand copy of {origin[0]}/{origin[1]} line {lineno} outside a projection slot (E2)")
    return issues


def _is_table_separator(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and set(stripped) <= set("|-: ")


def _block_line_index(blocks) -> dict:
    """``{rstrip'd line: (card, anchor)}`` over every block handed in.

    Table structure never enters the index: separator rows and the header
    row right above one (``| 路径模式 | 说明 |``) are the shape of any table,
    not a rule line — indexing them would report every unrelated table.
    """
    index: dict = {}
    for card, anchor, block in blocks:
        lines = block.split("\n")
        for position, line in enumerate(lines):
            key = line.rstrip()
            if len(key.strip()) < _HAND_COPY_MIN_CHARS:
                continue
            if _is_table_separator(key):
                continue
            if key.strip().startswith("<!--"):
                continue
            if (key.lstrip().startswith("|") and position + 1 < len(lines)
                    and _is_table_separator(lines[position + 1])):
                continue
            index.setdefault(key, (card, anchor))
    return index


def _card_block_index(loaded: dict) -> dict:
    """The hand-copy index over EVERY anchor block of EVERY card.

    Deliberately wider than the blocks a given file projects: a line of a
    card the file never projects is as much a hand copy as one of its own
    (review R0 P2-2).
    """
    return _block_line_index(
        (card, anchor, block)
        for card, anchors in loaded["cards"].items()
        for anchor, block in anchors.items())


def hand_copy_scan_files(root: Path, *, targets=()) -> list[Path]:
    """Every file the E2 hand-copy scan reads, repository-relative, stable order.

    The manifest targets come first (listed even when absent from the tree —
    the check reports a missing target), then every markdown file (``*.md`` /
    ``*.md.template``) under ``PRODUCT_TREE_ROOTS``: the cards themselves,
    ``tests`` / ``fixtures`` directories and everything outside the product
    tree (governance records, design docs, rendered entries, e2e mirrors)
    are not part of the surface — see the module docstring.
    """
    root = Path(root)
    ordered: "OrderedDict[str, Path]" = OrderedDict()
    for target in targets:
        normalized = Path(str(target).replace("\\", "/"))
        ordered.setdefault(normalized.as_posix(), normalized)
    for scan_root in PRODUCT_TREE_ROOTS:
        base = root / scan_root
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            # Prune in place: the cards themselves, then the skip directories.
            relative_dir = scan_root / Path(dirpath).relative_to(base)
            if RULES_DIR.parent == relative_dir and RULES_DIR.name in dirnames:
                dirnames.remove(RULES_DIR.name)
            if SCENARIO_CARDS_DIR.parent == relative_dir and SCENARIO_CARDS_DIR.name in dirnames:
                dirnames.remove(SCENARIO_CARDS_DIR.name)
            dirnames[:] = sorted(name for name in dirnames if name not in _SCAN_SKIP_DIRS)
            for name in sorted(filenames):
                if not name.endswith(_SCAN_SUFFIXES):
                    continue
                relative = relative_dir / name
                ordered.setdefault(relative.as_posix(), relative)
    return list(ordered.values())


def _entry_render_error(root: Path):
    """``None`` when the canonical Step 7 templates render, else the reason.

    Fail-closed: an unrenderable canonical source cannot be checked for slot
    placement, so the check must say so instead of skipping silently.
    """
    from sync_entry_projection import CanonicalSourceError, load_canonical_templates

    try:
        load_canonical_templates(root)
    except (CanonicalSourceError, OSError, UnicodeError) as exc:
        return f"cannot render entry templates: {exc}"
    return None


# ── check ──────────────────────────────────────────────────────────────────

def _canonical_fence_spans(text: str) -> list[tuple[int, int, str]]:
    """Char offsets of every Step 7 injection template fence in the canonical
    source (``commands/governance-init.md``), using the extraction authority's
    own label/fence rules so placement here can never disagree with what
    ``sync_entry_projection`` renders."""
    import sync_entry_projection as sep

    labels = list(sep._TEMPLATE_LABEL_RE.finditer(text))
    spans = []
    for index, match in enumerate(labels):
        start = match.end()
        if index + 1 < len(labels):
            region_end = labels[index + 1].start()
        else:
            step_after = sep._STEP_HEADER_RE.search(text, start)
            region_end = step_after.start() if step_after else len(text)
        spans.append((start, sep._closing_fence_stop(text, start, region_end, match.group("label")),
                      match.group("label")))
    return spans


def check_rule_projection(root=None, *, manifest=None) -> dict:
    """Read-only consistency guard over every manifest projection.

    Returns ``{"issues", "structural_issues", "cards", "projections_checked",
    "slots", "hand_copies", "scanned_files"}``. ``structural_issues`` is the
    subset the writer refuses on (everything except pure content drift);
    ``hand_copies`` is the E2 subset (block lines outside every slot, over
    the whole scan surface — manifest targets plus the product tree), and
    ``scanned_files`` counts the files actually read.
    """
    root = Path(root) if root is not None else _default_root()
    loaded = manifest or load_manifest(root)
    projections = loaded["projections"]
    issues: list[str] = []
    structural: list[str] = []
    hand_copies: list[str] = []
    report: list[dict] = []
    scanned = 0

    def note(message: str, *, structural_issue: bool = True) -> None:
        issues.append(message)
        if structural_issue:
            structural.append(message)

    by_target: "OrderedDict[str, list[dict]]" = OrderedDict()
    for projection in projections:
        by_target.setdefault(projection["target"], []).append(projection)

    # One index for the whole run: every anchor of every card, so a line of a
    # card the file at hand never projects is still recognised as a copy.
    block_lines = _card_block_index(loaded)

    for relative in hand_copy_scan_files(root, targets=by_target):
        target = relative.as_posix()
        target_projections = by_target.get(target, ())
        path = root / relative
        if not path.is_file():
            # Only a manifest target owes its existence; other product files
            # are simply whatever the tree carries.
            if target_projections:
                note(f"{target}: target file missing")
                report.extend({**p, "status": "missing"} for p in target_projections)
            continue
        try:
            raw = _read_raw(path)
        except (OSError, UnicodeError) as exc:
            note(f"{target}: cannot read the file ({exc})")
            report.extend({**p, "status": "damaged"} for p in target_projections)
            continue
        scanned += 1
        try:
            spans = slot_spans(raw, path=target)
        except RuleProjectionError as exc:
            note(str(exc))
            report.extend({**p, "status": "damaged"} for p in target_projections)
            continue
        norm = _normalize(raw)

        if not target_projections:
            # The manifest inventories EVERY slot: a well-formed slot in a
            # file it does not list is a projection nobody checks.
            for span in spans:
                note(f"{target}:{span['line']}: projection slot {span['card']}/{span['anchor']} in a file "
                     f"that {MANIFEST_NAME} does not list as a target (add a row or remove the slot)")
            found = _hand_copies(norm, spans, block_lines, target)
            issues.extend(found)
            hand_copies.extend(found)
            continue

        listed_keys = {(p["card"], p["anchor"]) for p in target_projections}
        for span in spans:
            if (span["card"], span["anchor"]) not in listed_keys:
                note(f"{target}:{span['line']}: slot {span['card']}/{span['anchor']} "
                     f"is not in {MANIFEST_NAME} (orphan slot — add a row or remove the slot)")

        grouped: "OrderedDict[tuple, list[dict]]" = OrderedDict()
        for projection in target_projections:
            grouped.setdefault((projection["card"], projection["anchor"]), []).append(projection)
        for (card, anchor), group in grouped.items():
            found = [s for s in spans if (s["card"], s["anchor"]) == (card, anchor)]
            block = loaded["cards"][card][anchor]
            status = "ok"
            if not found:
                note(f"{target}: slot missing for {card}/{anchor}")
                status = "missing"
            elif len(found) != len(group):
                note(f"{target}: expected {len(group)} slot(s) for {card}/{anchor}, found {len(found)}")
                status = "count"
            else:
                for span in found:
                    body = _slot_body(norm, span)
                    if body != block:
                        line = _first_diff(body, block)
                        note(f"{target}:{span['line'] + line}: projection drift ({card}/{anchor}): "
                             f"slot differs from the card at block line {line}; regenerate with "
                             f"infra/sync_rule_projection.py --write", structural_issue=False)
                        status = "drift"
                        break
            report.extend({**p, "status": status} for p in group)

        # Lines outside every slot that are a block line of ANY card.
        found = _hand_copies(norm, spans, block_lines, target)
        issues.extend(found)
        hand_copies.extend(found)

        if target == CANONICAL_SOURCE.as_posix() and spans:
            # Placement, not content: a slot parked outside every Step 7 fence
            # would never reach CLAUDE.md / AGENTS.md, however well it matches
            # its card. Drift inside a fence stays a (fixable) drift.
            error = _entry_render_error(root)
            if error:
                note(f"{target}: {error}")
            else:
                fences = _canonical_fence_spans(norm)
                for span in spans:
                    if not any(start <= span["start"] and span["end"] <= stop
                               for start, stop, _label in fences):
                        note(f"{target}:{span['line']}: slot {span['card']}/{span['anchor']} sits outside "
                             f"every Step 7 injection template and reaches no rendered entry "
                             f"(place the slot inside a Step 7 injection template)")

    return {
        "issues": issues,
        "structural_issues": structural,
        "cards": len(loaded["cards"]),
        "projections_checked": len(projections),
        "slots": report,
        "hand_copies": hand_copies,
        "scanned_files": scanned,
    }


# ── apply ──────────────────────────────────────────────────────────────────

def _rewrite_target(raw: str, spans: list[dict], blocks: dict) -> str:
    """Splice the card blocks into the drifted slots; keep the target's EOL."""
    norm = _normalize(raw)
    pieces = []
    cursor = 0
    for span in spans:
        key = (span["card"], span["anchor"])
        if key not in blocks:
            continue  # orphan slots are structural issues; the caller refused already
        pieces.append(norm[cursor:span["content_start"]])
        pieces.append(blocks[key])
        cursor = span["content_end"]
    pieces.append(norm[cursor:])
    text = "".join(pieces)
    if "\r\n" in raw:
        text = text.replace("\n", "\r\n")
    return text


def _sync_entries(root: Path) -> dict:
    """Re-render CLAUDE.md / AGENTS.md from the canonical Step 7 templates.

    A failed re-render is a failed generator run: it surfaces through the
    module's own ``RuleProjectionError`` path (the CLI's ``ERROR:`` + exit 2
    arm), never as an un-coded error payload.
    """
    from sync_entry_projection import CanonicalSourceError, apply_entry_projection

    result: dict = {}
    for relative in ENTRY_ROOTS:
        entry_root = root / relative
        if not entry_root.is_dir():
            continue
        try:
            outcome = apply_entry_projection(entry_root, source_root=root)
        except (CanonicalSourceError, OSError, UnicodeError) as exc:
            raise RuleProjectionError(
                f"rule slots were written, but re-rendering the entry files of "
                f"{relative.as_posix() or '.'} failed: {exc} — run "
                f"infra/sync_entry_projection.py --write for that root") from exc
        result[relative.as_posix() or "."] = {
            "applied": outcome["applied"], "unchanged": outcome["unchanged"]}
    return result


def apply_rule_projection(root=None, *, dry_run: bool = False, sync_entries: bool = True,
                          manifest=None) -> dict:
    """Write every drifted slot from its card anchor.

    Refuses (nothing written) while any structural issue stands. On success
    ``issues`` holds what remains after the write (empty on a clean tree).
    ``sync_entries`` additionally re-renders the entry files of every entry
    root so one generator run carries a card edit through to CLAUDE.md /
    AGENTS.md.
    """
    root = Path(root) if root is not None else _default_root()
    loaded = manifest or load_manifest(root)
    before = check_rule_projection(root, manifest=loaded)
    refused = {
        "applied": [],
        "unchanged": [],
        "issues": before["issues"],
        "hand_copies": before["hand_copies"],
        "scanned_files": before["scanned_files"],
        "dry_run": dry_run,
        "refused": True,
        "entries": {},
        "projections_checked": before["projections_checked"],
    }
    if before["structural_issues"]:
        return refused

    drifted = {slot["target"] for slot in before["slots"] if slot["status"] == "drift"}
    by_target: dict = {}
    for projection in loaded["projections"]:
        by_target.setdefault(projection["target"], []).append(projection)
    applied, unchanged = [], []
    for target in sorted(by_target):
        if target not in drifted:
            unchanged.append(target)
            continue
        path = root / target
        raw = _read_raw(path)
        spans = slot_spans(raw, path=target)
        blocks = {(p["card"], p["anchor"]): loaded["cards"][p["card"]][p["anchor"]]
                  for p in by_target[target]}
        new_text = _rewrite_target(raw, spans, blocks)
        if new_text == raw:
            unchanged.append(target)
            continue
        if not dry_run:
            _write_raw(path, new_text)
        applied.append(target)

    entries: dict = {}
    if applied and not dry_run and sync_entries:
        entries = _sync_entries(root)
    after = check_rule_projection(root, manifest=loaded) if applied and not dry_run else before
    return {
        "applied": applied,
        "unchanged": unchanged,
        "issues": after["issues"],
        "hand_copies": after["hand_copies"],
        "scanned_files": after["scanned_files"],
        "dry_run": dry_run,
        "refused": False,
        "entries": entries,
        "projections_checked": after["projections_checked"],
    }


# ── injection-contract bridge ──────────────────────────────────────────────

def _rule_card_evidence(root: Path) -> list[str]:
    """What in ``root`` says the rule-card system is (or was) installed there.

    The manifest and the rules directory — even an emptied one — are both
    evidence; only a root with neither is a root that never had cards.
    """
    found = []
    if (root / MANIFEST_PATH).is_file():
        found.append(MANIFEST_PATH.as_posix())
    if (root / RULES_DIR).is_dir():
        found.append(RULES_DIR.as_posix() + "/")
    return found


def rule_projection_status(root) -> dict:
    """The projection result as ``check_injection_contract`` reports it.

    Fail-closed on damage: when the check cannot run (``RuleProjectionError``
    — manifest missing or unreadable, cards gone, unknown card or anchor,
    orphan card) the status carries a structural issue naming the evidence
    that was found. The one exception is a root that carries neither a
    manifest nor a rules directory — the injection-contract test fixtures
    copy the five anchor surfaces only — which gets an explicit ``skipped``
    status: disclosed, never a silent pass, and never extended to a root
    where any trace of the cards exists (review R0 P2-1).
    """
    root = Path(root)
    try:
        return check_rule_projection(root)
    except RuleProjectionError as exc:
        evidence = _rule_card_evidence(root)
        if not evidence:
            return {"issues": [], "structural_issues": [], "cards": 0,
                    "projections_checked": 0, "slots": [], "hand_copies": [],
                    "scanned_files": 0,
                    "skipped": f"no rule cards and no manifest in this root ({exc})"}
        message = (f"rule projection: {exc}"
                   f" [evidence present: {', '.join(evidence)}]")
        return {"issues": [message], "structural_issues": [message],
                "cards": 0, "projections_checked": 0, "slots": [], "hand_copies": [],
                "scanned_files": 0}


# ── CLI ────────────────────────────────────────────────────────────────────

def _report_text(result: dict, *, check: dict | None, mode: str) -> str:
    lines = ["", "=== Rule Projection Check (FEAT-151 / D5) ==="]
    scanned = result.get("scanned_files")
    lines.append(f"  Cards: {check['cards'] if check else '-'}; "
                 f"projections: {result.get('projections_checked', '-')}; "
                 f"slots checked: {len(check['slots']) if check else '-'}; "
                 f"hand-copy scan: {scanned if scanned is not None else '-'} files")
    if mode == "dry-run":
        for target in result["applied"]:
            lines.append(f"  would write {target}")
        for target in result["unchanged"]:
            lines.append(f"  unchanged  {target}")
    elif mode == "write":
        for target in result["applied"]:
            lines.append(f"  wrote      {target}")
        for target in result["unchanged"]:
            lines.append(f"  unchanged  {target}")
        for entry_root, outcome in result.get("entries", {}).items():
            lines.append(f"  entry sync {entry_root}: applied={outcome['applied'] or '[]'} "
                         f"unchanged={outcome['unchanged'] or '[]'}")
    elif check:
        for slot in check["slots"]:
            marker = {"ok": "OK", "drift": "DRIFT", "missing": "MISSING",
                      "count": "COUNT", "damaged": "DAMAGED"}.get(slot["status"], slot["status"].upper())
            lines.append(f"  [{marker:<7}] {slot['target']} <- {slot['card']}/{slot['anchor']}")
    if result.get("refused"):
        lines.append("  Write REFUSED — structural issues must be fixed by hand first:")
    if result["issues"]:
        lines.append(f"  Issues ({len(result['issues'])}):")
        for issue in result["issues"]:
            lines.append(f"    - {issue}")
        lines.append("  Result: FAILED — projection slots are not a verbatim copy of their cards "
                     "or a rule line survives as a hand copy outside a slot")
    else:
        lines.append("  Result: PASSED — every projection slot is a verbatim copy of its card anchor, "
                     "no hand copy anywhere on the scan surface")
    lines.append("")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "FEAT-151 / D5 rule-card projection: generate verbatim projection slots from "
            "core/rules/*.md anchor blocks (read-only check by default)."))
    parser.add_argument("--root", default=None, help="repository root (defaults to the checkout "
                                                    "containing this module)")
    parser.add_argument("--write", action="store_true", help="rewrite drifted slots (default: check only)")
    parser.add_argument("--dry-run", action="store_true", help="plan the writes without touching files")
    parser.add_argument("--no-entry-sync", action="store_true",
                        help="with --write, skip re-rendering CLAUDE.md / AGENTS.md from the "
                             "canonical Step 7 templates")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--fail-on-issues", action="store_true",
                        help="exit 1 when issues remain (default: report only)")
    args = parser.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # pragma: no cover - non-interactive streams
        pass

    try:
        if args.write or args.dry_run:
            result = apply_rule_projection(args.root, dry_run=args.dry_run,
                                           sync_entries=not args.no_entry_sync)
            check = None
            mode = "dry-run" if args.dry_run else "write"
        else:
            check = check_rule_projection(args.root)
            result = {"issues": check["issues"], "projections_checked": check["projections_checked"],
                      "hand_copies": check["hand_copies"], "scanned_files": check["scanned_files"]}
            mode = "check"
    except RuleProjectionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        payload = {
            "schema": "rule-projection/1",
            "ok": not result["issues"],
            "issues": result["issues"],
            "hand_copies": result.get("hand_copies"),
            "scanned_files": result.get("scanned_files"),
            "projections_checked": result.get("projections_checked"),
        }
        if check is not None:
            payload["slots"] = check["slots"]
        else:
            payload.update({key: result.get(key) for key in ("applied", "unchanged", "dry_run", "refused", "entries")})
        print(json.dumps(payload, ensure_ascii=False, indent=1))
    else:
        print(_report_text(result, check=check, mode=mode))
    if result["issues"]:
        return 1 if args.fail_on_issues else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
