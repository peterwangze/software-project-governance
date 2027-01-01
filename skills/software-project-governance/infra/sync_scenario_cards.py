"""FEAT-152 / D6 — scenario cards are generated, verbatim projections of the
rule authorities; the on-demand read surface never loads a whole authority.

docs/architecture/governance-records-evolution-design.md §7.3 ("卡片化与预算
（D6）"): ``behavior-protocol.md`` and ``TOOLS.md`` are split into cards by
mutually exclusive scenario — one card ≤ 2,000 tok — and a single lookup return
is ≤ 4,096 B. The same "single authority + verbatim projection + consistency
check" shape D5 used for the rule cards (``sync_rule_projection``) applies here
with the direction fixed by what the 28 protocol tests, the M0 contract pins and
the runtime readers already treat as authoritative: the two documents stay the
single authority and are NOT edited; the cards are derived from them.

Partition (declared in ``core/cards/manifest.json``, one block per authority)
-------------------------------------------------------------------------
1. Headings whose level is inside ``[min_level, max_level]`` are boundaries. A
   heading with children in range contributes only its own preamble (heading +
   text before the first child); a leaf heading contributes its whole section.
   Every region is therefore disjoint and the regions tile the file.
2. ``pins`` claim one range atomically (``heading_prefix`` .. the line before
   ``until_prefix``): inner headings stop being boundaries — the session
   snapshot template inside M4 is one card, not nine.
3. ``cuts`` split one region further at a unique line prefix (stripped-line
   ``startswith``); the second part takes the cut's id/title. This is how the
   13,239-token M7.4 and the 2,500-token TOOL entries become ≤ 2,000-token
   cards WITHOUT inserting headings into the authorities (the M0 fixture pins
   the M7.4 4.6 span by content hash; the authorities stay byte-identical).
4. Whatever no boundary claims (the document title, the TOOLS overview table
   and matrix) is ``non_carded`` — reported with its token total, never
   silently dropped from the accounting.

Generated artifacts
-------------------
* ``core/cards/<id>.md`` — one file per region: a ``spg-card`` header comment
  (id · source · line span · "do not edit") followed by the verbatim slice.
  Verbatim with ONE declared transform: a relative reference whose resolution
  depends on the carrying file's directory (``../core/lifecycle.md`` from
  ``references/``, ``../../../project/...`` from ``infra/``) is rewritten to
  the location-independent form that designates the same file from the card
  (``core/lifecycle.md``, ``project/...``) — resolved with the cross-reference
  check's own resolver (``ledger_references``), never a second implementation.
  Fenced and indented code, placeholders, external links and runtime-generated
  ledger paths are left byte-identical. The index records the count per card.
* ``core/cards/index.json`` — id, title, path, source, lines, level, parent /
  children, tokens (gate function, header included), bytes, sha256_16 and
  ``rebased_links`` per card.

Fail-closed boundaries: a cut prefix that matches zero or several lines, a cut
that falls in a non-carded region or on a region's first line, a pin whose
headings cannot be found, a card over budget, a card file that differs from
its slice, an index that disagrees with the files, and a surplus ``*.md`` in
``core/cards/`` are all issues (``check_scenario_cards``); ``--write`` refuses
to write while any structural issue stands.

CLI (mirrors ``sync_rule_projection.py`` — read-only by default; no
``--check`` flag)::

    python sync_scenario_cards.py [--root <repo>] [--format text|json]
        [--fail-on-issues]            # check only (default)
        [--write | --dry-run]

Exit codes: 0 = clean (or FAILED without ``--fail-on-issues``), 1 = issues with
``--fail-on-issues``, 2 = structural error (manifest / authority unusable).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections import OrderedDict
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # python -I drops the script dir (FIX-556)

from ledger_references import (  # noqa: E402
    ROOT_RELATIVE_PREFIXES,
    SKILL_ROOT_RELATIVE_PREFIXES,
    extract_line_references,
    is_placeholder_ref,
    is_runtime_generated_ref,
    normalize_ref_target,
    resolve_ref,
    step_code_state,
)

CARDS_DIR = Path("skills") / "software-project-governance" / "core" / "cards"
MANIFEST_PATH = CARDS_DIR / "manifest.json"
INDEX_PATH = CARDS_DIR / "index.json"
SKILL_ROOT = Path("skills") / "software-project-governance"
SCHEMA_VERSION = 1
DEFAULT_BUDGET_TOKENS = 2000
CARD_HEADER_PREFIX = "<!-- spg-card "

_HEADING_RE = re.compile(r"^(#{1,6})\s+(\S.*)$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_LEADING_TOKEN_RE = re.compile(r"^([A-Za-z0-9]+(?:[.\-_][A-Za-z0-9]+)*)")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_SCANNED_SUFFIXES = (".md",)


class ScenarioCardError(ValueError):
    """Structural damage: manifest, authority, partition or generated files."""


# ── text helpers ───────────────────────────────────────────────────────────

def _default_root() -> Path:
    # infra/ → software-project-governance/ → skills/ → repository root.
    return Path(__file__).resolve().parents[3]


def _read_text(path: Path) -> str:
    with open(path, "r", encoding="utf-8", newline="") as handle:
        return handle.read().replace("\r\n", "\n")


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _sha256_16(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _price(text: str) -> int:
    """Gate-function pricing — the same ``estimate_surface_tokens`` the
    injection budget uses, so a card's number here is the number there."""
    from checks.injection_budget import estimate_surface_tokens
    return estimate_surface_tokens(text)


def _normalize_block(text: str) -> str:
    lines = text.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines) + "\n" if lines else ""


# ── manifest ───────────────────────────────────────────────────────────────

def _validate_cut(record, authority_path: str, index: int) -> dict:
    if not isinstance(record, dict):
        raise ScenarioCardError(f"authorities[{authority_path}].cuts[{index}] must be an object")
    for key in ("before", "id", "title"):
        value = record.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ScenarioCardError(
                f"{authority_path}: cuts[{index}].{key} must be a non-empty string")
    cut = {key: record[key].strip() for key in ("before", "id", "title")}
    if not _ID_RE.fullmatch(cut["id"]):
        raise ScenarioCardError(
            f"{authority_path}: cut {cut['id']!r} has a malformed id ([a-z0-9-])")
    return cut


def _validate_pin(record, authority_path: str, index: int) -> dict:
    if not isinstance(record, dict):
        raise ScenarioCardError(f"authorities[{authority_path}].pins[{index}] must be an object")
    for key in ("heading_prefix", "until_prefix", "id", "title"):
        value = record.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ScenarioCardError(
                f"{authority_path}: pins[{index}].{key} must be a non-empty string")
    pin = {key: record[key].strip() for key in ("heading_prefix", "until_prefix", "id", "title")}
    if not _ID_RE.fullmatch(pin["id"]):
        raise ScenarioCardError(
            f"{authority_path}: pin {pin['id']!r} has a malformed id ([a-z0-9-])")
    return pin


def _validate_id_override(record, authority_path: str, index: int) -> dict:
    if not isinstance(record, dict):
        raise ScenarioCardError(f"authorities[{authority_path}].ids[{index}] must be an object")
    for key in ("heading_prefix", "id"):
        value = record.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ScenarioCardError(
                f"{authority_path}: ids[{index}].{key} must be a non-empty string")
    override = {key: record[key].strip() for key in ("heading_prefix", "id")}
    if not _ID_RE.fullmatch(override["id"]):
        raise ScenarioCardError(
            f"{authority_path}: id override {override['id']!r} has a malformed id ([a-z0-9-])")
    return override


def _validate_authority(record, index: int) -> dict:
    path = f"authorities[{index}]"
    if not isinstance(record, dict):
        raise ScenarioCardError(f"{path} must be an object")
    authority = {
        "path": str(record.get("path", "")).replace("\\", "/").strip(),
        "root_id": str(record.get("root_id", "")).strip(),
        "min_level": record.get("min_level", 2),
        "max_level": record.get("max_level", 4),
        "cuts": [_validate_cut(c, path, i) for i, c in enumerate(record.get("cuts") or [])],
        "pins": [_validate_pin(p, path, i) for i, p in enumerate(record.get("pins") or [])],
        "ids": [_validate_id_override(r, path, i) for i, r in enumerate(record.get("ids") or [])],
    }
    if not authority["path"] or authority["path"].startswith("/") or ".." in authority["path"].split("/"):
        raise ScenarioCardError(f"{path}.path must be a repository-relative path, got {authority['path']!r}")
    if not _ID_RE.fullmatch(authority["root_id"]):
        raise ScenarioCardError(f"{path}.root_id must be [a-z0-9-], got {authority['root_id']!r}")
    for key in ("min_level", "max_level"):
        value = authority[key]
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 6:
            raise ScenarioCardError(f"{path}.{key} must be an integer 1-6, got {value!r}")
    if authority["min_level"] > authority["max_level"]:
        raise ScenarioCardError(f"{path}: min_level exceeds max_level")
    return authority


def load_manifest(root) -> dict:
    root = Path(root)
    path = root / MANIFEST_PATH
    if not path.is_file():
        raise ScenarioCardError(f"scenario card manifest missing: {MANIFEST_PATH.as_posix()}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ScenarioCardError(f"{MANIFEST_PATH.as_posix()}: cannot parse manifest: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != SCHEMA_VERSION:
        raise ScenarioCardError(
            f"{MANIFEST_PATH.as_posix()}: unsupported schema_version "
            f"{payload.get('schema_version') if isinstance(payload, dict) else '<non-object>'!r}; "
            f"expected {SCHEMA_VERSION}")
    budget = payload.get("budget_tokens", DEFAULT_BUDGET_TOKENS)
    if not isinstance(budget, int) or isinstance(budget, bool) or budget <= 0:
        raise ScenarioCardError(f"budget_tokens must be a positive integer, got {budget!r}")
    records = payload.get("authorities")
    if not isinstance(records, list) or not records:
        raise ScenarioCardError("authorities must be a non-empty list")
    authorities = [_validate_authority(record, index) for index, record in enumerate(records)]
    seen_paths, seen_ids = {}, set()
    for authority in authorities:
        if authority["path"] in seen_paths:
            raise ScenarioCardError(f"authority {authority['path']!r} listed twice")
        seen_paths[authority["path"]] = True
        for derived in (*authority["cuts"], *authority["pins"], *authority["ids"]):
            if derived["id"] in seen_ids:
                raise ScenarioCardError(f"duplicate derived card id {derived['id']!r} across authorities")
            seen_ids.add(derived["id"])
    return {
        "schema_version": SCHEMA_VERSION,
        "budget_tokens": budget,
        "authorities": authorities,
    }


# ── partition ──────────────────────────────────────────────────────────────

def parse_headings(lines) -> list:
    """``[(line_no_1based, level, title)]`` for ATX headings outside fences."""
    headings = []
    fence = None
    for lineno, line in enumerate(lines, 1):
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if fence is None:
                fence = marker
            elif fence == marker:
                fence = None
            continue
        if fence is not None:
            continue
        match = _HEADING_RE.match(line)
        if match:
            headings.append((lineno, len(match.group(1)), match.group(2).strip()))
    return headings


def _find_unique(lines, prefix: str, *, what: str, start: int = 1) -> int:
    hits = [index for index in range(start, len(lines) + 1)
            if lines[index - 1].strip().startswith(prefix)]
    if len(hits) != 1:
        raise ScenarioCardError(
            f"{what} {prefix!r} must match exactly one line (stripped prefix), found {len(hits)}: {hits[:5]}")
    return hits[0]


def card_id_from_title(title: str, root_id: str, parent_id=None, ordinal=None) -> str:
    """Leading ASCII token (``M7.4`` → ``m7-4``, ``TOOL-055`` → ``tool-055``);
    a token-less heading under a card takes ``<parent>-x<ordinal>`` (the ``x``
    keeps it clear of numeric M-tokens such as ``m3-1``); a token-less top-level
    heading takes ``<root_id>-<sha1(title)[:8]>``. Name such headings
    explicitly in the manifest (``ids``) when the id matters. All forms are
    stable across edits elsewhere in the authority."""
    match = _LEADING_TOKEN_RE.match(title)
    if match:
        return match.group(1).replace(".", "-").replace("_", "-").lower()
    if parent_id and ordinal is not None:
        return f"{parent_id}-x{ordinal}"
    digest = hashlib.sha1(title.encode("utf-8")).hexdigest()[:8]
    return f"{root_id}-{digest}"


def partition_authority(text: str, authority: dict) -> dict:
    """Split one authority into disjoint card regions + non-carded gaps.

    Returns ``{"cards": [region...], "non_carded": [region...]}`` where every
    region is ``{"id", "title", "start", "end", "level", "parent",
    "heading_id"}`` with 1-based inclusive line numbers, and the two lists
    together tile ``[1, len(lines)]``. ``heading_id`` names the heading card a
    region belongs to (cut children hang off that card, not off each other).
    """
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()  # trailing newline is not a line
    headings = parse_headings(lines)
    heading_level = {lineno: level for lineno, level, _title in headings}
    n = len(lines)

    # 1. pins claim atomic ranges and switch off the headings inside them.
    pinned_ranges = []
    pinned_headings = set()
    regions: list = []
    for pin in authority["pins"]:
        heading_line = _find_unique(lines, pin["heading_prefix"], what=f"pin {pin['id']!r} heading")
        if heading_line not in heading_level:
            raise ScenarioCardError(
                f"pin {pin['id']!r}: {pin['heading_prefix']!r} is not an ATX heading line")
        until_line = _find_unique(lines, pin["until_prefix"], what=f"pin {pin['id']!r} until",
                                  start=heading_line + 1)
        start, end = heading_line, until_line - 1
        pinned_ranges.append((start, end))
        pinned_headings.update(ln for ln, _level, _title in headings if start < ln <= end)
        regions.append({
            "id": pin["id"], "title": pin["title"], "start": start, "end": end,
            "level": heading_level[heading_line], "parent": None, "heading_id": pin["id"],
        })

    def _in_pin(lineno: int) -> bool:
        return any(start <= lineno <= end for start, end in pinned_ranges)

    # 2. heading walk over in-range, unpinned headings.
    boundaries = [(ln, level, title) for ln, level, title in headings
                  if authority["min_level"] <= level <= authority["max_level"]
                  and ln not in pinned_headings and not _in_pin(ln)]
    # Any heading (any level) ends a section; so does the start of a pinned range.
    all_stops = sorted(set(heading_level) | {start for start, _end in pinned_ranges})

    def _section_end(lineno: int, level: int) -> int:
        for stop in all_stops:
            if stop <= lineno:
                continue
            if _in_pin(stop):
                return stop - 1
            stop_level = heading_level.get(stop)
            if stop_level is not None and stop_level <= level:
                return stop - 1
        return n

    used_ids: set = {region["id"] for region in regions}

    # Explicit names for token-less headings (manifest ``ids``); each override
    # must name exactly one boundary heading.
    id_overrides: dict = {}
    for override in authority["ids"]:
        hits = [ln for ln, lv, title in boundaries
                if f"{'#' * lv} {title}".startswith(override["heading_prefix"])]
        if len(hits) != 1:
            raise ScenarioCardError(
                f"id override {override['id']!r}: {override['heading_prefix']!r} must match exactly one "
                f"boundary heading, found {len(hits)}")
        if hits[0] in id_overrides:
            raise ScenarioCardError(
                f"id override {override['id']!r}: heading at line {hits[0]} already named "
                f"{id_overrides[hits[0]]!r}")
        id_overrides[hits[0]] = override["id"]
        if override["id"] in used_ids:
            raise ScenarioCardError(f"id override {override['id']!r} duplicates another card id")
        used_ids.add(override["id"])

    def _claim_id(candidate: str) -> str:
        if candidate not in used_ids:
            used_ids.add(candidate)
            return candidate
        ordinal = 2
        while f"{candidate}-{ordinal}" in used_ids:
            ordinal += 1
        used_ids.add(f"{candidate}-{ordinal}")
        return f"{candidate}-{ordinal}"

    def _walk(lineno: int, level: int, title: str, parent_id, ordinal=None) -> str:
        end = _section_end(lineno, level)
        children = [(ln, lv, t) for ln, lv, t in boundaries if lineno < ln <= end and lv > level]
        first_child = children[0][0] if children else None
        own_end = (first_child - 1) if first_child is not None else end
        identifier = id_overrides.get(lineno) or _claim_id(
            card_id_from_title(title, authority["root_id"], parent_id, ordinal))
        regions.append({
            "id": identifier, "title": title, "start": lineno, "end": own_end,
            "level": level, "parent": parent_id, "heading_id": identifier,
        })
        # Direct children only: a child preceded by a shallower sibling belongs to that sibling.
        for ln, lv, t in children:
            if any(clv < lv for cln, clv, _ct in children if cln < ln):
                continue
            _walk(ln, lv, t, identifier, sum(1 for cln, _clv, _ct in children if cln <= ln))
        return identifier

    top_level = [(ln, lv, t) for ln, lv, t in boundaries
                 if not any(plv < lv for pln, plv, _pt in boundaries if pln < ln)]
    for ln, lv, t in top_level:
        _walk(ln, lv, t, None)

    # 3. cuts subdivide the region that contains them (document order).
    # P3-2 (FEAT-152 R0): pins are atomic — a cut inside a pinned range is a
    # manifest defect, rejected instead of silently splitting the pin.
    pinned_ids = {pin["id"] for pin in authority["pins"]}
    regions.sort(key=lambda region: region["start"])
    cuts = sorted(authority["cuts"],
                  key=lambda cut: _find_unique(lines, cut["before"], what=f"cut {cut['id']!r}"))
    for cut in cuts:
        cut_line = _find_unique(lines, cut["before"], what=f"cut {cut['id']!r}")
        host = next((r for r in regions if r["start"] <= cut_line <= r["end"]), None)
        if host is None:
            raise ScenarioCardError(
                f"cut {cut['id']!r} ({cut['before']!r}) at line {cut_line} falls outside every "
                f"card region (non-carded index material cannot be cut; narrow min_level or move the cut)")
        if host["id"] in pinned_ids:
            raise ScenarioCardError(
                f"cut {cut['id']!r} ({cut['before']!r}) at line {cut_line} falls inside pinned "
                f"range {host['id']!r} (pins are atomic; move the cut or adjust the pin)")
        if cut_line == host["start"]:
            raise ScenarioCardError(
                f"cut {cut['id']!r} ({cut['before']!r}) is already the first line of {host['id']!r}")
        index = regions.index(host)
        first = dict(host, end=cut_line - 1)
        second = {
            "id": _claim_id(cut["id"]), "title": cut["title"], "start": cut_line, "end": host["end"],
            "level": host["level"], "parent": host["heading_id"], "heading_id": host["heading_id"],
        }
        regions[index:index + 1] = [first, second]

    for previous, following in zip(regions, regions[1:]):
        if previous["end"] >= following["start"]:
            raise ScenarioCardError(
                f"partition overlap between {previous['id']!r} (L{previous['start']}-{previous['end']}) "
                f"and {following['id']!r} (L{following['start']}-{following['end']})")
    return {"cards": regions, "non_carded": _gaps(regions, n), "line_count": n}


def _gaps(regions, n: int) -> list:
    """Line ranges of ``[1, n]`` no card region covers."""
    gaps = []
    cursor = 1
    for region in sorted(regions, key=lambda r: r["start"]):
        if region["start"] > cursor:
            gaps.append({"start": cursor, "end": region["start"] - 1})
        cursor = max(cursor, region["end"] + 1)
    if cursor <= n:
        gaps.append({"start": cursor, "end": n})
    return gaps


# ── generated text ─────────────────────────────────────────────────────────

def card_header(region: dict, source: str) -> str:
    short = source.rsplit("/", 1)[-1]
    return (f"{CARD_HEADER_PREFIX}{region['id']} · {short} L{region['start']}-{region['end']} · "
            f"generated by infra/sync_scenario_cards.py, do not edit -->")


def _stable_target(root: Path, resolved: Path, card_dir: Path) -> str:
    """The location-independent spelling of ``resolved``: skill-root-relative
    inside the skill (``core/``, ``infra/``, ``references/`` — the namespaces
    the resolver reads from the skill root), else root-relative under the
    product root, else a relative path from the card (outside the product)."""
    try:
        resolved.relative_to(root)
    except ValueError:
        return os.path.relpath(resolved, card_dir).replace("\\", "/")
    try:
        skill_relative = resolved.relative_to(root / SKILL_ROOT).as_posix()
    except ValueError:
        skill_relative = None
    if skill_relative and skill_relative.startswith(SKILL_ROOT_RELATIVE_PREFIXES):
        return skill_relative
    root_relative = resolved.relative_to(root).as_posix()
    if root_relative.startswith(ROOT_RELATIVE_PREFIXES):
        return root_relative
    return os.path.relpath(resolved, card_dir).replace("\\", "/")


def rebase_line(line: str, *, root, authority_source: str, card_source: str):
    """``(line, changes)`` — the references of one prose line whose resolution
    differs between the authority's directory and the card's are rewritten to
    designate the same file from the card. Everything else is untouched."""
    root = Path(root).resolve()
    card_dir = (root / card_source).parent
    edits = []
    for ref in extract_line_references(line):
        target = normalize_ref_target(ref["target"])
        if not target or is_placeholder_ref(target) or is_runtime_generated_ref(target):
            continue
        try:
            from_authority = resolve_ref(root, authority_source, target)
            from_card = resolve_ref(root, card_source, target)
        except (ValueError, OSError):
            continue
        if from_authority == from_card:
            continue
        stable = _stable_target(root, from_authority, card_dir)
        if not stable or stable == target:
            continue
        edits.append((ref["start"], ref["end"], ref["kind"], target, stable, ref["href"]))
    changes = []
    for start, end, kind, target, stable, href in sorted(edits, key=lambda edit: edit[0], reverse=True):
        replacement = stable
        if kind == "link" and href and "#" in href:
            replacement = f"{stable}#{href.split('#', 1)[1]}"
        line = line[:start] + replacement + line[end:]
        changes.append({"kind": kind, "from": target, "to": stable})
    return line, list(reversed(changes))


def render_card(lines, region: dict, source: str, root=None) -> tuple:
    """``(text, rebased_links)`` — the card file content for ``region``. With
    ``root`` the slice's location-dependent references are rebased; without it
    (no repository to resolve against) the slice is taken as is."""
    body = list(lines[region["start"] - 1:region["end"]])
    rebased = 0
    if root is not None:
        card_source = _card_path(region["id"]).as_posix()
        rendered, in_code = [], False
        for line in body:
            skip, in_code = step_code_state(line, in_code)
            if skip:
                rendered.append(line)
                continue
            line, changes = rebase_line(line, root=root, authority_source=source, card_source=card_source)
            rebased += len(changes)
            rendered.append(line)
        body = rendered
    return f"{card_header(region, source)}\n" + "\n".join(body) + "\n", rebased


def _card_path(card_id: str) -> Path:
    return CARDS_DIR / f"{card_id}.md"


# ── index ──────────────────────────────────────────────────────────────────

def build_index(root, manifest: dict, partitions: dict) -> dict:
    root = Path(root)
    entries = []
    authorities_meta = []
    for authority in manifest["authorities"]:
        source = authority["path"]
        text = _read_text(root / source)
        lines = text.split("\n")
        partition = partitions[source]
        by_start = {region["start"]: region for region in partition["cards"]}
        children_of: dict = {}
        for region in partition["cards"]:
            if region["parent"]:
                children_of.setdefault(region["parent"], []).append(region["id"])
        non_carded = []
        for gap in partition["non_carded"]:
            gap_text = "\n".join(lines[gap["start"] - 1:gap["end"]])
            non_carded.append({"start": gap["start"], "end": gap["end"], "tokens": _price(gap_text)})
        authorities_meta.append({
            "path": source,
            "sha256_16": _sha256_16(text),
            "line_count": partition["line_count"],
            "card_count": len(partition["cards"]),
            "non_carded": non_carded,
            "non_carded_tokens": sum(gap["tokens"] for gap in non_carded),
        })
        for region in partition["cards"]:
            rendered, rebased = render_card(lines, region, source, root)
            entries.append({
                "id": region["id"],
                "title": region["title"],
                "path": _card_path(region["id"]).as_posix(),
                "source": source,
                "lines": [region["start"], region["end"]],
                "level": region["level"],
                "parent": region["parent"],
                "children": children_of.get(region["id"], []),
                "tokens": _price(rendered),
                "bytes": len(rendered.encode("utf-8")),
                "rebased_links": rebased,
                "sha256_16": _sha256_16(rendered),
            })
    entries.sort(key=lambda entry: (entry["source"], entry["lines"][0]))
    return {
        "schema_version": SCHEMA_VERSION,
        "budget_tokens": manifest["budget_tokens"],
        "card_count": len(entries),
        "max_card_tokens": max((entry["tokens"] for entry in entries), default=0),
        "rebased_links": sum(entry["rebased_links"] for entry in entries),
        "authorities": authorities_meta,
        "cards": entries,
    }


# ── check / apply ──────────────────────────────────────────────────────────

def _expected(root, manifest: dict) -> tuple:
    """(partitions, index, rendered_by_id) for the CURRENT authorities."""
    root = Path(root)
    partitions, rendered = {}, {}
    for authority in manifest["authorities"]:
        source = authority["path"]
        path = root / source
        if not path.is_file():
            raise ScenarioCardError(f"authority missing: {source}")
        text = _read_text(path)
        lines = text.split("\n")
        partition = partition_authority(text, authority)
        partitions[source] = partition
        for region in partition["cards"]:
            card_text, _rebased = render_card(lines, region, source, root)
            rendered[region["id"]] = (card_text, region, source)
    index = build_index(root, manifest, partitions)
    return partitions, index, rendered


def check_scenario_cards(root=None, *, manifest=None) -> dict:
    """Read-only consistency + budget guard over the generated cards."""
    root = Path(root) if root is not None else _default_root()
    manifest = manifest or load_manifest(root)
    issues: list[str] = []
    structural: list[str] = []
    report: list[dict] = []

    def note(message: str, *, structural_issue: bool = True) -> None:
        issues.append(message)
        if structural_issue:
            structural.append(message)

    try:
        _partitions, index, rendered = _expected(root, manifest)
    except ScenarioCardError as exc:
        note(f"scenario cards: {exc}")
        return {
            "issues": issues, "structural_issues": structural, "cards": 0,
            "over_budget": [], "stale": [], "missing": [], "surplus": [],
            "non_carded": [], "non_carded_tokens": 0, "budget_tokens": manifest["budget_tokens"],
            "index": None, "slots": report, "drifted": [],
        }

    cards_dir = root / CARDS_DIR
    on_disk = {}
    if cards_dir.is_dir():
        for path in sorted(cards_dir.glob("*.md")):
            try:
                on_disk[path.stem] = _read_text(path)
            except (OSError, UnicodeError) as exc:
                note(f"{path.relative_to(root).as_posix()}: cannot read ({exc})")
    for card_id in on_disk:
        if card_id not in rendered:
            note(f"{(_card_path(card_id)).as_posix()}: surplus card file (no region produces it; "
                 f"regenerate with infra/sync_scenario_cards.py --write)")

    over_budget, drifted, missing = [], [], []
    for card_id, (text, region, source) in sorted(rendered.items()):
        relative = _card_path(card_id).as_posix()
        entry = next(e for e in index["cards"] if e["id"] == card_id)
        status = "ok"
        if entry["tokens"] > manifest["budget_tokens"]:
            over_budget.append(entry)
            note(f"{relative}: card {entry['tokens']} tok > budget {manifest['budget_tokens']} "
                 f"(source {source} L{region['start']}-{region['end']} — split the region: add a "
                 f"cut in {MANIFEST_PATH.as_posix()})", structural_issue=False)
            status = "over"
        if card_id not in on_disk:
            missing.append(card_id)
            note(f"{relative}: card file missing (regenerate with infra/sync_scenario_cards.py --write)")
            report.append({**entry, "status": status})
            continue
        actual = on_disk[card_id]
        if _normalize_block(actual) != _normalize_block(text):
            line = _first_diff(actual, text)
            drifted.append(card_id)
            note(f"{relative}:{line}: card differs from its authority slice at line {line} "
                 f"(cards are generated — edit {source} and regenerate)", structural_issue=False)
            status = "drift"
        elif entry["sha256_16"] != _sha256_16(actual):
            note(f"{relative}: index fingerprint stale (regenerate index)")
            status = "stale"
        report.append({**entry, "status": status})

    index_path = root / INDEX_PATH
    if not index_path.is_file():
        note(f"{INDEX_PATH.as_posix()}: index missing (regenerate with infra/sync_scenario_cards.py --write)")
    else:
        try:
            actual_index = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            note(f"{INDEX_PATH.as_posix()}: cannot parse index ({exc})")
            actual_index = None
        if actual_index is not None:
            expected_index = json.loads(json.dumps(index, ensure_ascii=False))
            if actual_index.get("schema_version") != SCHEMA_VERSION:
                note(f"{INDEX_PATH.as_posix()}: unsupported schema_version "
                     f"{actual_index.get('schema_version')!r}; expected {SCHEMA_VERSION}")
            elif actual_index != expected_index:
                differing = [entry["id"] for entry in expected_index["cards"]
                             if entry not in actual_index.get("cards", [])]
                note(f"{INDEX_PATH.as_posix()}: index disagrees with the authorities/cards "
                     f"({len(differing)} entr{'y' if len(differing) == 1 else 'ies'} differ: "
                     f"{', '.join(differing[:6])}{'…' if len(differing) > 6 else ''}); regenerate")

    non_carded = [{"source": meta["path"], **gap}
                  for meta in index["authorities"] for gap in meta["non_carded"]]
    return {
        "issues": issues,
        "structural_issues": structural,
        "cards": index["card_count"],
        "budget_tokens": manifest["budget_tokens"],
        "max_card_tokens": index["max_card_tokens"],
        "over_budget": over_budget,
        "drifted": drifted,
        "missing": missing,
        "surplus": sorted(set(on_disk) - set(rendered)),
        "non_carded": non_carded,
        "non_carded_tokens": sum(gap["tokens"] for gap in non_carded),
        "index": index,
        "slots": report,
    }


def _first_diff(left: str, right: str) -> int:
    a, b = left.split("\n"), right.split("\n")
    for index in range(max(len(a), len(b))):
        x = a[index] if index < len(a) else None
        y = b[index] if index < len(b) else None
        if x != y:
            return index + 1
    return 0


def apply_scenario_cards(root=None, *, dry_run: bool = False, manifest=None) -> dict:
    """Write every card and the index from the current authorities."""
    root = Path(root) if root is not None else _default_root()
    manifest = manifest or load_manifest(root)
    try:
        _partitions, index, rendered = _expected(root, manifest)
    except ScenarioCardError as exc:
        return {"applied": [], "removed": [], "issues": [f"scenario cards: {exc}"],
                "refused": True, "dry_run": dry_run, "cards": 0}
    over = [(card_id, _price(text)) for card_id, (text, _r, _s) in rendered.items()
            if _price(text) > manifest["budget_tokens"]]
    if over:
        # A card over budget is a partition defect, not a write target: refuse
        # so the tree never carries an over-budget card silently.
        return {"applied": [], "removed": [],
                "issues": [f"{_card_path(card_id).as_posix()}: would exceed budget ({tokens} > "
                           f"{manifest['budget_tokens']} tok) — add a cut before writing"
                           for card_id, tokens in sorted(over)],
                "refused": True, "dry_run": dry_run, "cards": len(rendered)}
    cards_dir = root / CARDS_DIR
    existing = {path.stem for path in cards_dir.glob("*.md")} if cards_dir.is_dir() else set()
    applied, unchanged, removed = [], [], []
    for card_id, (text, _region, _source) in sorted(rendered.items()):
        path = root / _card_path(card_id)
        current = _read_text(path) if path.is_file() else None
        if current is not None and _normalize_block(current) == _normalize_block(text):
            unchanged.append(card_id)
            continue
        if not dry_run:
            _write_text(path, text)
        applied.append(card_id)
    for stale in sorted(existing - set(rendered)):
        if not dry_run:
            (root / _card_path(stale)).unlink()
        removed.append(stale)
    index_text = json.dumps(index, ensure_ascii=False, indent=1) + "\n"
    index_path = root / INDEX_PATH
    index_unchanged = index_path.is_file() and index_path.read_text(encoding="utf-8") == index_text
    if not index_unchanged and not dry_run:
        _write_text(index_path, index_text)
    after = check_scenario_cards(root, manifest=manifest) if not dry_run else None
    return {
        "applied": applied,
        "unchanged": unchanged,
        "removed": removed,
        "index_written": not index_unchanged,
        "issues": after["issues"] if after else [],
        "refused": False,
        "dry_run": dry_run,
        "cards": len(rendered),
        "max_card_tokens": index["max_card_tokens"],
        "non_carded_tokens": sum(meta["non_carded_tokens"] for meta in index["authorities"]),
    }


# ── CLI ────────────────────────────────────────────────────────────────────

def _report_text(result: dict, *, mode: str, apply_result: dict | None = None) -> str:
    lines = ["", "=== Scenario Cards Check (FEAT-152 / D6) ==="]
    if mode == "check":
        lines.append(f"  Cards: {result['cards']}; budget: {result['budget_tokens']} tok/card; "
                     f"largest card: {result['max_card_tokens']} tok")
        lines.append(f"  Over budget: {len(result['over_budget'])}; drifted: {len(result['drifted'])}; "
                     f"missing: {len(result['missing'])}; surplus: {len(result['surplus'])}")
        lines.append(f"  Non-carded index material: {len(result['non_carded'])} region(s), "
                     f"{result['non_carded_tokens']} tok (title / overview table / matrix — reported, "
                     f"not carded)")
        if result.get("index"):
            lines.append(f"  Links rebased to the card directory: {result['index'].get('rebased_links', 0)} "
                         f"(resolved with the cross-reference check's resolver)")
    else:
        lines.append(f"  Cards: {apply_result['cards']}; largest card: {apply_result.get('max_card_tokens')} tok; "
                     f"non-carded: {apply_result.get('non_carded_tokens')} tok")
        if not apply_result.get("refused"):
            verb = "would write" if mode == "dry-run" else "wrote"
            for card_id in apply_result["applied"]:
                lines.append(f"  {verb:<11} {_card_path(card_id).as_posix()}")
            for card_id in apply_result["removed"]:
                lines.append(f"  {'would remove' if mode == 'dry-run' else 'removed':<11} {_card_path(card_id).as_posix()}")
            if apply_result.get("index_written"):
                lines.append(f"  {verb:<11} {INDEX_PATH.as_posix()}")
            lines.append(f"  unchanged  {len(apply_result['unchanged'])} card(s)")
    if result.get("refused"):
        lines.append("  Write REFUSED — fix the partition first:")
    if result["issues"]:
        lines.append(f"  Issues ({len(result['issues'])}):")
        for issue in result["issues"]:
            lines.append(f"    - {issue}")
        lines.append("  Result: FAILED — cards are not a verbatim, in-budget copy of their authority regions")
    else:
        lines.append("  Result: PASSED — every card is a verbatim, in-budget copy of its authority region "
                     "(location-dependent links rebased)")
    lines.append("")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="FEAT-152 / D6 scenario cards: generate verbatim on-demand cards from the "
                    "rule authorities (read-only check by default).")
    parser.add_argument("--root", default=None, help="repository root (defaults to the checkout "
                                                    "containing this module)")
    parser.add_argument("--write", action="store_true", help="write cards + index (default: check only)")
    parser.add_argument("--dry-run", action="store_true", help="plan the writes without touching files")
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
            mode = "dry-run" if args.dry_run else "write"
            applied = apply_scenario_cards(args.root, dry_run=args.dry_run)
            result = {"issues": applied["issues"], "refused": applied["refused"]}
        else:
            mode = "check"
            applied = None
            result = check_scenario_cards(args.root)
    except ScenarioCardError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.format == "json":
        payload = {"schema": "scenario-cards/1", "ok": not result["issues"], "issues": result["issues"]}
        if applied is not None:
            payload.update({key: applied.get(key) for key in
                            ("applied", "unchanged", "removed", "index_written", "dry_run", "refused",
                             "cards", "max_card_tokens", "non_carded_tokens")})
        else:
            payload.update({"cards": result["cards"], "budget_tokens": result["budget_tokens"],
                            "max_card_tokens": result["max_card_tokens"],
                            "over_budget": [e["id"] for e in result["over_budget"]],
                            "drifted": result["drifted"], "missing": result["missing"],
                            "surplus": result["surplus"], "non_carded_tokens": result["non_carded_tokens"]})
        print(json.dumps(payload, ensure_ascii=False, indent=1))
    else:
        print(_report_text(result, mode=mode, apply_result=applied))
    if result["issues"]:
        return 1 if args.fail_on_issues else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
