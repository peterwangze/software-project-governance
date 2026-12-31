"""FEAT-152 / D6 — the scenario-card budget face of ``check-injection-budget``.

Design §7.3 ("卡片化与预算（D6）") and §10.1 D6 acceptance: "cards ≤ 2,000 tok;
single return ≤ 4,096 B". This leaf prices the generated cards and measures the
``governance-card`` return, and merges its issues into the injection budget
report so one command (TOOL-055) gates every read-surface budget:

* **card projection consistency** — every card is a verbatim, in-budget slice of
  its authority (``sync_scenario_cards.check_scenario_cards``); the generator
  is the single definition of "consistent", this face only relays it;
* **card budget** — every card ≤ ``CARD_BUDGET_TOKENS`` (gate function, header
  included) — the design's 2,000-token line;
* **return budget** — for every card id and a fixed probe set of keyword
  queries, the ``governance-card`` JSON payload (compact) and the worst-case
  CRLF text are ≤ ``CARD_RETURN_BYTES`` (the ``loop_materials`` cap).

Fail-closed: a root that carries any card evidence (manifest or cards
directory) but cannot establish the read view is an issue; a root with neither
never had cards and gets an explicit ``skipped`` (disclosed, never a silent
pass) — the ``rule_projection_status`` precedent.
"""

from __future__ import annotations

from pathlib import Path

CARD_BUDGET_TOKENS = 2000
CARD_RETURN_BYTES = 4096
#: Fixed probe queries for the return-budget measurement: structural (an id, a
#: parent id) and keyword (ASCII, CJK) shapes, so every return path is priced.
PROBE_QUERIES = (
    "M7.4", "TOOL-055", "injection budget", "换路径 出口", "真实环境 三选一", "zzz-no-such-card",
)

_CARDS_DIR = Path("skills") / "software-project-governance" / "core" / "cards"


def _default_root() -> Path:
    return Path(__file__).resolve().parents[4]


def card_evidence(root) -> list:
    """What in ``root`` says the scenario-card system is (or was) installed."""
    found = []
    if (root / _CARDS_DIR / "manifest.json").is_file():
        found.append((_CARDS_DIR / "manifest.json").as_posix())
    if (root / _CARDS_DIR).is_dir():
        found.append(_CARDS_DIR.as_posix() + "/")
    return found


def check_card_budget(root=None, *, probe_queries=PROBE_QUERIES) -> dict:
    """Price the cards and the lookup return; relay the generator's issues."""
    root = Path(root) if root is not None else _default_root()
    evidence = card_evidence(root)
    if not evidence:
        return {"skipped": f"no scenario cards and no manifest in this root ({root})", "issues": [],
                "cards": 0, "max_card_tokens": 0, "budget_tokens": CARD_BUDGET_TOKENS,
                "return_budget_bytes": CARD_RETURN_BYTES, "worst_return_bytes": 0,
                "worst_text_bytes": 0, "probes": 0, "over_budget": [], "non_carded_tokens": 0}
    import sync_scenario_cards
    import governance_card

    try:
        projection = sync_scenario_cards.check_scenario_cards(root)
        issues = [f"card projection: {issue}" for issue in projection["issues"]]
        budget_tokens = projection.get("budget_tokens") or CARD_BUDGET_TOKENS
        index = projection.get("index") or {"cards": []}
        cards = index["cards"]
    except Exception as exc:  # noqa: BLE001 - structural: relay, never crash the budget report
        return {"issues": [f"card projection: {exc} [evidence present: {', '.join(evidence)}]"],
                "cards": 0, "max_card_tokens": 0, "budget_tokens": CARD_BUDGET_TOKENS,
                "return_budget_bytes": CARD_RETURN_BYTES, "worst_return_bytes": 0,
                "worst_text_bytes": 0, "probes": 0, "over_budget": [], "non_carded_tokens": 0}
    if not cards:
        issues.append("card budget: index carries no cards (nothing to price)")

    over = [entry for entry in cards if entry.get("tokens", 0) > CARD_BUDGET_TOKENS]
    for entry in over:
        issues.append(
            f"card budget: {entry['path']} {entry['tokens']} tok > {CARD_BUDGET_TOKENS} "
            f"(design §7.3 single-card line; split the region in "
            f"{(_CARDS_DIR / 'manifest.json').as_posix()})")
    # The manifest may declare a tighter line than the design's; the design's
    # line is the ceiling, the manifest's is the gate the generator enforced.
    if budget_tokens > CARD_BUDGET_TOKENS:
        issues.append(
            f"card budget: manifest budget_tokens {budget_tokens} exceeds the design ceiling "
            f"{CARD_BUDGET_TOKENS} (§7.3)")

    # Return budget: every card id plus the probe queries, JSON and text.
    try:
        loaded = governance_card.load_card_index(root)
        contents = governance_card._card_contents(root, loaded)
    except governance_card.CardIndexError as exc:
        issues.append(f"card return: index unusable ({exc})")
        return {"issues": issues, "cards": len(cards), "max_card_tokens": projection.get("max_card_tokens", 0),
                "budget_tokens": budget_tokens, "return_budget_bytes": CARD_RETURN_BYTES,
                "worst_return_bytes": 0, "worst_text_bytes": 0, "probes": 0,
                "over_budget": over, "non_carded_tokens": projection.get("non_carded_tokens", 0)}
    worst_json = worst_text = 0
    probes = 0
    queries = [entry["id"] for entry in loaded["cards"]] + [q for q in probe_queries if q]
    for query in queries:
        probes += 1
        payload = governance_card._enforce_budget(
            governance_card.lookup(root, query, index=loaded, contents=contents))
        size = governance_card.payload_bytes(payload)
        text_size = governance_card._stdout_text_bytes(governance_card.format_text(payload))
        worst_json = max(worst_json, size)
        worst_text = max(worst_text, text_size)
        if size > CARD_RETURN_BYTES or text_size > CARD_RETURN_BYTES:
            issues.append(
                f"card return: governance-card {query!r} returned json {size} B / text {text_size} B "
                f"> {CARD_RETURN_BYTES} (design §7.3 single-return line)")
    return {
        "issues": issues,
        "cards": len(cards),
        "max_card_tokens": projection.get("max_card_tokens", 0),
        "budget_tokens": budget_tokens,
        "return_budget_bytes": CARD_RETURN_BYTES,
        "worst_return_bytes": worst_json,
        "worst_text_bytes": worst_text,
        "probes": probes,
        "over_budget": over,
        "non_carded": projection.get("non_carded", []),
        "non_carded_tokens": projection.get("non_carded_tokens", 0),
    }
