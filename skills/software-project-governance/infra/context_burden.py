"""FEAT-153 / D7 — context-burden machine signal (``context-burden``).

Design §7.4 (D7, absorbed §10-37): reuse the ``governance-cost-report``
(TOOL-053) ``input`` / ``cache_read`` / ``cache_creation`` components together
with the session's closed-transaction count and accumulated tool-return bytes
to emit a machine-readable ``light`` / ``medium`` / ``heavy`` burden signal.

The signal combines the fields D0 actually collected (§9.2 item 5, D0
``governance-action-cost.json``) with one M5.8 session self-report dimension
(design §7.4 「已收尾事务数」):

* ``input_uncached`` (cost report ``call_accounting.tokens.input_uncached`` or
  legacy ``totals.tokens.in``) — D0-collected;
* ``cache_read`` (``call_accounting.tokens.cache_read`` or legacy
  ``totals.tokens.cache_read``) — D0-collected;
* ``cache_creation`` (``call_accounting.tokens.cache_write``) — **missing in
  D0** (``known_calls == 0``).  It is disclosed in ``missing_fields`` and
  excluded from the signal; the token total is never guessed;
* ``tool_return_bytes`` (D0 ``tool_return_bytes.text_bytes_total`` / raw DSH
  ``tool/result`` text bytes) — D0-collected;
* ``closed_transactions`` — **not a D0-collected field** (D0
  ``governance-action-cost.json`` has no such field).  This is the M5.8
  coordinator session self-report, accepted explicitly through
  ``--closed-transactions`` (or an action-cost file that already carries it).
  When unsupplied it is disclosed in ``missing_fields`` and excluded; it is
  never estimated.

The subagent usage ledger is deliberately NOT an input (design §10.3: it is
collected for E8, not for this signal).  Output tokens and host-specific
rollout fields are likewise excluded.

Thresholds (``THRESHOLD_VERSION = "d7-context-burden/1"``) are fixed once from
the D0 corpus and recorded in ``.governance/materials/FEAT-153/``:

* token pressure = ``input_uncached + cache_read (+ cache_creation if known)``:
  light ≤ 3,000,000, medium ≤ 25,000,000, heavy > 25,000,000 — D0 per-session
  quantiles (n=581): p50 = 3,013,150, p90 = 25,319,889.
* tool return bytes: light ≤ 225,000, medium ≤ 700,000, heavy > 700,000 —
  D0 per-session quantiles (n=581): p50 = 225,243, p95 = 703,539.
* closed transactions: light ≤ 2, medium ≤ 5, heavy ≥ 6 — M5.8 session
  self-report / explicit CLI dimension (not a D0-collected field; D0 has no
  per-session distribution), conservative bands fixed at D7 calibration.

Combination: the heaviest available dimension wins (max severity).  Missing
fields are excluded from their dimension and listed in ``missing_fields`` with
a reason; a missing ``cache_creation`` never blocks the token dimension.  When
no dimension can be computed at all the signal degrades to ``unknown`` with
``status="insufficient_input"`` — it never invents a level.

Read-only, zero writes, zero subprocess, stdlib-only at import time.

Usage:
    python <plugin_home>/infra/verify_workflow.py context-burden \\
        --cost-report <report.json> [--closed-transactions N] \\
        [--tool-return-bytes N] [--format json|text]
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from pathlib import Path

REPORT_SCHEMA = "context-burden/1"
THRESHOLD_VERSION = "d7-context-burden/1"
STATUS_OK = "ok"
STATUS_INSUFFICIENT = "insufficient_input"

LEVEL_ORDER = {"light": 0, "medium": 1, "heavy": 2}

#: Fixed once at D7 calibration from D0 materials (see module docstring).
THRESHOLDS = {
    "token_pressure": {
        "light_max": 3000000,
        "medium_max": 25000000,
        "unit": "tokens",
        "calibration": "D0 per-session total input quantiles n=581: "
                       "p50=3,013,150 p90=25,319,889",
    },
    "tool_return_bytes": {
        "light_max": 225000,
        "medium_max": 700000,
        "unit": "bytes",
        "calibration": "D0 per-session tool/result text bytes n=581: "
                       "p50=225,243 p95=703,539",
    },
    "closed_transactions": {
        "light_max": 2,
        "medium_max": 5,
        "unit": "count",
        "calibration": "M5.8 session self-report dimension (design §7.4); "
                       "NOT a D0-collected field (no D0 field or per-session "
                       "distribution); explicit CLI --closed-transactions; "
                       "conservative bands fixed at D7 calibration",
    },
}

CALIBER = (
    "D0-collected cost fields (input_uncached, cache_read, cache_creation "
    "when known_calls>0, tool-return text bytes) plus the M5.8 session "
    "self-report closed-transaction count (design §7.4; explicit CLI input, "
    "not a D0-collected field) enter the signal. The subagent usage ledger is "
    "for E8 only and never enters this signal. Missing fields are disclosed "
    "in missing_fields and excluded, never estimated."
)


# ── input extraction ───────────────────────────────────────────────────────

def _field(value=None, *, available=False, source=None, reason=None, **extra):
    payload = {"available": bool(available), "value": value, "source": source}
    if reason:
        payload["reason"] = reason
    for key, item in extra.items():
        if item is not None:
            payload[key] = item
    return payload


def _int_or_none(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    try:
        text = str(value).strip()
    except Exception:
        return None
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _parse_cost_report_tokens(report):
    """Extract the three token components from a governance-cost-report/1 dict."""
    out = {}
    if not isinstance(report, dict):
        raise ValueError("cost report must be a JSON object")
    accounting = report.get("call_accounting")
    tokens = accounting.get("tokens") if isinstance(accounting, dict) else None
    if isinstance(tokens, dict):
        for name, keys in (
            ("input_uncached", ("input_uncached", "input")),
            ("cache_read", ("cache_read",)),
            ("cache_creation", ("cache_write", "cache_creation")),
        ):
            entry = None
            used_key = None
            for key in keys:
                candidate = tokens.get(key)
                if isinstance(candidate, dict):
                    entry = candidate
                    used_key = key
                    break
            if entry is None:
                out[name] = _field(reason="component_missing")
                continue
            known_calls = _int_or_none(entry.get("known_calls"))
            known_sum = _int_or_none(entry.get("known_sum"))
            unknown_calls = _int_or_none(entry.get("unknown_calls"))
            total_calls = None
            if known_calls is not None and unknown_calls is not None:
                total_calls = known_calls + unknown_calls
            if known_calls is None or known_calls <= 0:
                out[name] = _field(
                    reason="known_calls=%s" % (
                        "unknown" if known_calls is None else known_calls),
                    coverage={"known_calls": known_calls,
                              "unknown_calls": unknown_calls,
                              "total_calls": total_calls})
                continue
            if known_sum is None:
                out[name] = _field(reason="known_sum_missing",
                                   coverage={"known_calls": known_calls,
                                             "unknown_calls": unknown_calls,
                                             "total_calls": total_calls})
                continue
            out[name] = _field(
                known_sum, available=True,
                source="cost_report.call_accounting.tokens.%s.known_sum" % used_key,
                coverage={"known_calls": known_calls,
                          "unknown_calls": unknown_calls,
                          "total_calls": total_calls})
        return out
    # Legacy shape: totals.tokens {in, cache_read, out} — no cache_write field.
    totals = report.get("totals")
    legacy = totals.get("tokens") if isinstance(totals, dict) else None
    if not isinstance(legacy, dict):
        legacy = report.get("totals_tokens") if isinstance(
            report.get("totals_tokens"), dict) else None
    if isinstance(legacy, dict):
        mapping = (("input_uncached", ("in", "input")),
                   ("cache_read", ("cache_read",)),
                   ("cache_creation", ("cache_write", "cache_creation")))
        for name, keys in mapping:
            value = None
            used_key = None
            for key in keys:
                if key in legacy:
                    value = _int_or_none(legacy.get(key))
                    used_key = key
                    break
            if value is None:
                out[name] = _field(reason="component_missing")
            else:
                out[name] = _field(
                    value, available=True,
                    source="cost_report.totals.tokens.%s" % used_key)
        return out
    for name in ("input_uncached", "cache_read", "cache_creation"):
        out[name] = _field(reason="no_call_accounting_or_totals")
    return out


def _extract_from_action_cost(payload):
    """Extract the D0 collection fields (closed_transactions only if present)."""
    if not isinstance(payload, dict):
        raise ValueError("action cost file must be a JSON object")
    report = payload.get("governance_cost_report")
    if not isinstance(report, dict) or not report:
        report = payload.get("cost_report")
    if isinstance(report, dict) and report:
        fields = _parse_cost_report_tokens(report)
    else:
        fields = {name: _field(reason="governance_cost_report_missing")
                  for name in ("input_uncached", "cache_read", "cache_creation")}
    tool = payload.get("tool_return_bytes")
    if isinstance(tool, dict) and tool.get("available"):
        value = _int_or_none(tool.get("text_bytes_total"))
        if value is not None:
            fields["tool_return_bytes"] = _field(
                value, available=True,
                source="action_cost.tool_return_bytes.text_bytes_total")
        else:
            fields["tool_return_bytes"] = _field(reason="text_bytes_total_missing")
    else:
        fields["tool_return_bytes"] = _field(reason="tool_return_bytes_unavailable")
    closed = None
    for key in ("closed_transactions", "closed_transaction_count"):
        if key in payload:
            closed = _int_or_none(payload.get(key))
            break
    if closed is not None:
        fields["closed_transactions"] = _field(
            closed, available=True, source="action_cost.%s" % key)
    return fields


def _load_json_file(path):
    file_path = Path(path)
    if not file_path.is_file():
        raise ValueError("input file not found: %s" % path)
    try:
        raw = file_path.read_bytes()
    except OSError as exc:
        raise ValueError("cannot read %s: %s" % (path, exc))
    if file_path.suffix.lower() == ".gz" or raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except OSError as exc:
            raise ValueError("cannot decompress %s: %s" % (path, exc))
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("cannot parse JSON %s: %s" % (path, exc))


def _extract_from_sessions(sessions_root, workspace=None):
    """Scan DSH traces lazily; any missing dependency degrades to unavailable."""
    fields = {}
    try:
        import governance_cost  # lazy optional dependency
        report = governance_cost.scan_sessions(sessions_root, workspace=workspace)
        fields.update(_parse_cost_report_tokens(report))
    except Exception as exc:  # fail-soft: disclose why the field is missing
        reason = "scan_failed: %s" % exc.__class__.__name__
        for name in ("input_uncached", "cache_read", "cache_creation"):
            fields[name] = _field(reason=reason)
    try:
        from baseline import read_chain_cost  # lazy: D0 collector helper
        tool = read_chain_cost.scan_tool_return_bytes(sessions_root, workspace)
        if tool.get("available"):
            fields["tool_return_bytes"] = _field(
                _int_or_none(tool.get("text_bytes_total")),
                available=True,
                source="sessions_root.tool_return_bytes.text_bytes_total",
                sessions_scanned=tool.get("sessions_scanned"))
        else:
            fields["tool_return_bytes"] = _field(
                reason=str(tool.get("reason") or "tool_return_bytes_unavailable"))
    except Exception as exc:
        fields["tool_return_bytes"] = _field(
            reason="scan_failed: %s" % exc.__class__.__name__)
    return fields


# ── classification ─────────────────────────────────────────────────────────

def _classify(value, thresholds):
    if value <= thresholds["light_max"]:
        return "light"
    if value <= thresholds["medium_max"]:
        return "medium"
    return "heavy"


def _thresholds_public(name):
    spec = THRESHOLDS[name]
    return {
        "light_max": spec["light_max"],
        "medium_max": spec["medium_max"],
        "unit": spec["unit"],
        "version": THRESHOLD_VERSION,
    }


def evaluate_signal(fields):
    """Pure classifier over the input field table (deterministic).

    ``fields`` maps the five input field names (four D0-shaped fields plus the
    M5.8 self-report closed-transaction count) to the ``_field`` dicts.  The
    result carries both per-dimension judgements and the aggregate level.
    """
    missing = []
    for name in ("input_uncached", "cache_read", "cache_creation",
                 "tool_return_bytes", "closed_transactions"):
        entry = fields.get(name)
        if not isinstance(entry, dict) or not entry.get("available"):
            missing.append(name)

    dimensions = {}
    token_inputs = {}
    for name in ("input_uncached", "cache_read"):
        entry = fields.get(name)
        if isinstance(entry, dict) and entry.get("available"):
            token_inputs[name] = entry.get("value")
    token_required_ok = all(
        name in token_inputs for name in ("input_uncached", "cache_read"))
    if token_required_ok:
        total = int(token_inputs["input_uncached"]) + int(token_inputs["cache_read"])
        used = ["input_uncached", "cache_read"]
        creation = fields.get("cache_creation")
        if isinstance(creation, dict) and creation.get("available"):
            total += int(creation.get("value") or 0)
            used.append("cache_creation")
        dimensions["token_pressure"] = {
            "included": True,
            "value": total,
            "level": _classify(total, THRESHOLDS["token_pressure"]),
            "inputs_used": used,
            "thresholds": _thresholds_public("token_pressure"),
        }
    else:
        dimensions["token_pressure"] = {
            "included": False,
            "value": None,
            "level": None,
            "inputs_used": [],
            "thresholds": _thresholds_public("token_pressure"),
            "reason": "requires input_uncached and cache_read",
        }

    for name, dim in (("tool_return_bytes", "tool_return_bytes"),
                      ("closed_transactions", "closed_transactions")):
        entry = fields.get(name)
        if isinstance(entry, dict) and entry.get("available"):
            value = int(entry.get("value"))
            dimensions[dim] = {
                "included": True,
                "value": value,
                "level": _classify(value, THRESHOLDS[dim]),
                "inputs_used": [name],
                "thresholds": _thresholds_public(dim),
            }
        else:
            dimensions[dim] = {
                "included": False,
                "value": None,
                "level": None,
                "inputs_used": [],
                "thresholds": _thresholds_public(dim),
                "reason": "field unavailable",
            }

    included = [d for d in dimensions.values() if d.get("included")]
    if not included:
        level = "unknown"
        status = STATUS_INSUFFICIENT
    else:
        level = max((d["level"] for d in included), key=lambda x: LEVEL_ORDER[x])
        status = STATUS_OK

    notes = []
    if "cache_creation" in missing:
        notes.append("cache_creation missing from D0 inputs; excluded from the "
                     "token total (never estimated)")
    if not _field_available(fields, "cache_read"):
        notes.append("cache_read unavailable; token dimension excluded")
    if status == STATUS_INSUFFICIENT:
        notes.append("no dimension available; signal degraded to unknown "
                     "(not fabricated)")

    payload = {
        "schema": REPORT_SCHEMA,
        "status": status,
        "level": level,
        "inputs": fields,
        "dimensions": dimensions,
        "missing_fields": missing,
        "thresholds_version": THRESHOLD_VERSION,
        "caliber": CALIBER,
        "notes": notes,
    }
    return payload


def _field_available(fields, name):
    """Whether one field is present (small named helper for readable notes)."""
    entry = fields.get(name)
    return isinstance(entry, dict) and bool(entry.get("available"))


def build_payload(args):
    """Assemble the input table from CLI sources and classify it."""
    fields = {}
    cost_path = getattr(args, "cost_report", None)
    action_path = getattr(args, "action_cost", None)
    sessions_root = getattr(args, "sessions_root", None)
    if cost_path:
        fields.update(_parse_cost_report_tokens(_load_json_file(cost_path)))
    if action_path:
        fields.update(_extract_from_action_cost(_load_json_file(action_path)))
    if sessions_root:
        fields.update(_extract_from_sessions(
            sessions_root, getattr(args, "workspace", None)))

    overrides = (
        ("input_uncached", "input_uncached"),
        ("cache_read", "cache_read"),
        ("cache_creation", "cache_creation"),
        ("tool_return_bytes", "tool_return_bytes"),
        ("closed_transactions", "closed_transactions"),
    )
    for attr, name in overrides:
        value = getattr(args, attr, None)
        if value is not None:
            fields[name] = _field(value, available=True,
                                  source="cli --%s" % attr.replace("_", "-"))

    for name in ("input_uncached", "cache_read", "cache_creation",
                 "tool_return_bytes", "closed_transactions"):
        if name not in fields:
            fields[name] = _field(reason="no_source_supplied")
    return evaluate_signal(fields)


def format_text(payload):
    lines = [
        "=== Context Burden (%s) ===" % REPORT_SCHEMA,
        "status: %s | level: %s | thresholds: %s" % (
            payload.get("status"), payload.get("level"),
            payload.get("thresholds_version")),
    ]
    for name in ("token_pressure", "tool_return_bytes", "closed_transactions"):
        dim = (payload.get("dimensions") or {}).get(name) or {}
        if dim.get("included"):
            lines.append("%s: %s (%s)" % (name, dim.get("value"), dim.get("level")))
        else:
            lines.append("%s: excluded (%s)" % (name, dim.get("reason") or "unavailable"))
    if payload.get("missing_fields"):
        lines.append("missing_fields: %s" % ", ".join(payload["missing_fields"]))
    for note in (payload.get("notes") or [])[:3]:
        lines.append("note: %s" % note)
    return "\n".join(lines)


# ── CLI ────────────────────────────────────────────────────────────────────

def _non_negative_int(text):
    try:
        value = int(text)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("must be a non-negative integer")
    if value < 0:
        raise argparse.ArgumentTypeError("must be a non-negative integer")
    return value


def add_arguments(parser):
    """Register the subcommand's arguments (single source for engine+tests)."""
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--cost-report", default=None, metavar="FILE",
        help="governance-cost-report/1 JSON (plain or .gz) to read the token "
             "components from.")
    source.add_argument(
        "--action-cost", default=None, metavar="FILE",
        help="D0 governance-action-cost.json collection (cost report + tool "
             "return bytes) to read the D0-collected fields from.")
    source.add_argument(
        "--sessions-root", default=None, metavar="DIR",
        help="DSH sessions directory to scan lazily (reuses governance-cost "
             "scan + D0 tool-return scanner; missing zstandard degrades).")
    parser.add_argument(
        "--workspace", default=None,
        help="Workspace filter applied to --sessions-root scanning.")
    parser.add_argument(
        "--input-uncached", type=_non_negative_int, default=None,
        help="Explicit input_uncached token count (D0 field; overrides source).")
    parser.add_argument(
        "--cache-read", type=_non_negative_int, default=None,
        help="Explicit cache_read token count (D0 field; overrides source).")
    parser.add_argument(
        "--cache-creation", type=_non_negative_int, default=None,
        help="Explicit cache_creation token count (missing in D0; only "
             "included when explicitly supplied as available).")
    parser.add_argument(
        "--tool-return-bytes", type=_non_negative_int, default=None,
        help="Explicit accumulated tool-return text bytes (D0 field).")
    parser.add_argument(
        "--closed-transactions", type=_non_negative_int, default=None,
        help="Explicit M5.8 session self-report closed-transaction count "
             "(design §7.4; NOT a D0 governance-action-cost field).")
    parser.add_argument(
        "--format", choices=("json", "text"), default="json",
        help="Machine-readable JSON (default, context-burden/1) or text.")


def _emit(payload, fmt):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if fmt == "text":
        print(format_text(payload))
    else:
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))


def cmd_context_burden(args):
    """CLI handler wired into registry.py's command table."""
    fmt = getattr(args, "format", "json")
    if fmt not in ("json", "text"):
        fmt = "json"
    try:
        payload = build_payload(args)
    except ValueError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        sys.exit(2)
    _emit(payload, fmt)


if __name__ == "__main__":  # pragma: no cover - engine wires dispatch
    parser = argparse.ArgumentParser(prog="context-burden")
    add_arguments(parser)
    cmd_context_burden(parser.parse_args())
