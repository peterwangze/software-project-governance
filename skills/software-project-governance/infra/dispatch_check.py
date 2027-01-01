"""FEAT-153 / D7 — ``dispatch check``: pre-dispatch work-order and gate-role check.

Design §7.4 item 4 and §7.4 capability table: before dispatching a subagent
work order, verify the work-order type and the gate-signing role (plus the
minimal injection-surface vocabulary).  The D0 ledger's counter-example
(G2 调研依据 dispatched to Design Reviewer instead of Requirement Reviewer,
~3.6M tokens of review that could not sign the gate) is the failure mode this
command refuses.

Single authority
----------------
* Gate → signing reviewer roles is NOT copied here.  It is read from the
  existing ``core/loop-engineering-registry.json`` ``reviewer_gates`` table
  through ``loop_engine.load_loop_registry`` / ``loop_engine.resolve_reviewer_role``
  — the same resolution the review writer and gate binder already use.
* Work-order type vocabulary, non-review role constraints, the minimal
  injection-surface word list and the D7 defaults live in
  ``core/dispatch-policy.json`` (single authority for this command).
* Agent role names are cross-checked against the shipped ``agents/*.md``
  definitions when that directory is present.

Behaviour
---------
* ``review`` work orders: the role must resolve to a registered reviewer role;
  when ``--gate Gx`` is given the role must be one of that gate's signers.
  Per M7.6c review work orders MUST carry ``--gate`` (and preferably
  ``--injection``); when ``--gate`` is omitted this check still exits 0 for
  backward compatibility but emits an explicit ``warnings`` entry
  (``review work order without --gate: gate-role mapping not verified``) and
  ``gate_check="not_requested"`` — it does NOT verify the gate signer.
  From round 2 (``--review-round >= 2``) the default review scope is
  ``delta`` (fix diff + previous report + acceptance criteria); round 0/1
  default to ``full``.  ``--review-scope`` overrides explicitly.  Re-review
  work orders (round >= 1) must use a fresh agent (``--agent-mode new``,
  default); ``continue`` is refused.
* other work-order types: the role must be one of the type's allowed roles
  (and not a reviewer role); ``--gate`` is reported as not applicable.
* ``--injection`` (comma-separated) is validated against the minimal
  injection-surface vocabulary: forbidden inlining (``inline_material``,
  ``full_ledger``, ... ) is refused; items outside the vocabulary are refused.
* refusals exit 2 with ``status="rejected"``, concrete ``issues``,
  ``expected_roles`` and a ``remedy``; success exits 0 with
  ``status="ok"`` and the E8 ``registration`` block (host-returned fields
  left null for the coordinator to fill after the subagent returns).

Read-only, zero writes, stdlib-only at import time.

Usage:
    python <plugin_home>/infra/verify_workflow.py dispatch check \\
        --workorder-type review --role requirement-reviewer --gate G2 \\
        [--review-round N] [--review-scope full|delta] \\
        [--agent-mode new|continue] [--injection a,b] [--format json|text]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPORT_SCHEMA = "dispatch-check/1"
STATUS_OK = "ok"
STATUS_REJECTED = "rejected"
DEFAULT_POLICY = (
    "skills/software-project-governance/core/dispatch-policy.json")
DEFAULT_LOOP_REGISTRY = (
    "skills/software-project-governance/core/loop-engineering-registry.json")


class DispatchPolicyError(ValueError):
    """The policy or loop registry cannot be read (fail-closed)."""


def _module_root():
    # infra/ → software-project-governance/ → skills/ → repository/plugin root.
    return Path(__file__).resolve().parents[3]


def _plugin_home(root):
    return Path(root) / "skills" / "software-project-governance"


def load_policy(root):
    path = Path(root) / DEFAULT_POLICY
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DispatchPolicyError(
            "dispatch policy unreadable: %s (%s)" % (path.as_posix(), exc.__class__.__name__))
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise DispatchPolicyError("dispatch policy has unsupported schema_version")
    if not isinstance(payload.get("workorder_types"), dict):
        raise DispatchPolicyError("dispatch policy carries no workorder_types table")
    return payload


def load_reviewer_gates(root):
    """Read the ONE gate→signer table from the loop-engineering registry."""
    from loop_engine import load_loop_registry  # lazy: keeps import surface stdlib-only
    registry, issues = load_loop_registry(_plugin_home(root))
    if issues or not isinstance(registry, dict):
        raise DispatchPolicyError(
            "loop-engineering registry unreadable: %s" % "; ".join(issues or ["invalid"]))
    gates = registry.get("reviewer_gates")
    if not isinstance(gates, dict) or not gates:
        raise DispatchPolicyError("loop-engineering registry carries no reviewer_gates table")
    return gates


def _slug(text):
    slug = "-".join(str(text or "").strip().lower()
                    .replace("_", " ").replace("/", " ")
                    .replace("-", " ").split()).replace(" ", "-")
    for prefix in ("software-project-governance-", "spg-"):
        if slug.startswith(prefix):
            slug = slug[len(prefix):]
    return slug


def _normalize_workorder_type(value, policy):
    raw = str(value or "").strip()
    if not raw:
        return None
    aliases = policy.get("workorder_type_aliases") or {}
    key = raw.lower()
    if key in aliases:
        return aliases[key]
    key_slug = _slug(raw)
    if key_slug in policy["workorder_types"]:
        return key_slug
    if key_slug in aliases:
        return aliases[key_slug]
    return None


def _normalize_gate(value, reviewer_gates):
    raw = str(value or "").strip().upper()
    if not raw:
        return None
    if raw.isdigit():
        raw = "G" + raw
    known = set()
    for gates in reviewer_gates.values():
        known.update(str(g).upper() for g in (gates or ()))
    return raw if raw in known else None


def _reviewer_role(role, reviewer_gates):
    from loop_engine import resolve_reviewer_role  # lazy
    text = " ".join(str(role or "").strip().lower()
                    .replace("_", " ").replace("-", " ").split())
    for prefix in ("software project governance ", "spg "):
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    return resolve_reviewer_role(text, reviewer_gates)


def _signable_roles(gate, reviewer_gates):
    return sorted(
        " ".join(role.lower().split())
        for role, gates in reviewer_gates.items()
        if gate in [str(g).upper() for g in (gates or ())])


def _role_slug(role):
    return _slug(role)


def _available_agent_roles(root):
    agents_dir = Path(root) / "agents"
    if not agents_dir.is_dir():
        return None
    roles = set()
    for path in sorted(agents_dir.glob("*.md")):
        roles.add(_slug(path.stem))
    return roles or None


def _parse_injection(raw):
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        raw = ",".join(str(item) for item in raw)
    items = []
    for part in str(raw).split(","):
        name = "_".join(part.strip().lower().replace("-", " ").split())
        if name:
            items.append(name)
    return items


def _base_payload():
    return {
        "schema": REPORT_SCHEMA,
        "script_version": "0.105.0-d7",
        "status": STATUS_OK,
        "workorder_type": None,
        "workorder_type_input": None,
        "role_input": None,
        "role_normalized": None,
        "gate": None,
        "gate_check": "not_requested",
        "signable_roles": [],
        "checks": [],
        "issues": [],
        "warnings": [],
        "remedy": None,
        "registration": None,
    }


def _reject(payload, issue, remedy=None):
    payload["status"] = STATUS_REJECTED
    payload["issues"].append(issue)
    if remedy and not payload.get("remedy"):
        payload["remedy"] = remedy
    return payload


def evaluate_dispatch(root, *, workorder_type=None, role=None, gate=None,
                      review_round=0, review_scope=None, agent_mode="new",
                      injection=None):
    """Pure-ish checker over the policy + loop registry (read-only)."""
    payload = _base_payload()
    payload["workorder_type_input"] = workorder_type
    payload["role_input"] = role
    policy = load_policy(root)
    reviewer_gates = load_reviewer_gates(root)
    types = policy["workorder_types"]

    try:
        review_round = int(review_round)
    except (TypeError, ValueError):
        review_round = -1
    if review_round < 0:
        _reject(payload, {"kind": "invalid_round",
                          "message": "--review-round must be a non-negative integer"},
                "Pass the global review round number (0 for first review, >=2 for the default delta re-review).")
        return payload

    canonical_type = _normalize_workorder_type(workorder_type, policy)
    if workorder_type is not None and workorder_type != "":
        if canonical_type is None:
            _reject(payload, {
                "kind": "unknown_workorder_type",
                "message": "unknown work-order type %r" % workorder_type,
                "expected": sorted(types),
            }, "Use one of the declared workorder types: %s." % ", ".join(sorted(types)))
            return payload
    elif gate:
        # A gate-only invocation is a review work order.
        canonical_type = "review"
    else:
        _reject(payload, {
            "kind": "missing_workorder_type",
            "message": "work-order type is required",
            "expected": sorted(types),
        }, "Pass --workorder-type <type> (review/implementation/research/test/release/exploration).")
        return payload
    payload["workorder_type"] = canonical_type
    payload["checks"].append({"name": "workorder_type", "ok": True, "value": canonical_type})

    # Role presence.
    role_text = str(role or "").strip()
    if not role_text:
        _reject(payload, {"kind": "missing_role", "message": "--role is required"},
                "Pass --role <agent role>; review orders must name a signer of --gate.")
        return payload

    agents = _available_agent_roles(root)
    if canonical_type == "review":
        resolved = _reviewer_role(role_text, reviewer_gates)
        if resolved is None:
            all_roles = [_role_slug(r) for r in sorted(reviewer_gates)]
            _reject(payload, {
                "kind": "role_not_reviewer",
                "message": "role %r is not a registered reviewer/sign-off role" % role_text,
                "known_reviewer_roles": all_roles,
            }, "Use a registered reviewer role: %s." % ", ".join(all_roles))
            return payload
        role_slug = _role_slug(resolved)
        payload["role_normalized"] = role_slug
        payload["checks"].append({"name": "role", "ok": True, "value": role_slug})
        gate_ok = True
        if gate is not None and str(gate).strip() != "":
            canonical_gate = _normalize_gate(gate, reviewer_gates)
            if canonical_gate is None:
                _reject(payload, {
                    "kind": "unknown_gate",
                    "message": "unknown gate %r" % gate,
                    "known_gates": sorted({str(g).upper()
                                           for gates in reviewer_gates.values()
                                           for g in (gates or ())}),
                }, "Use a declared gate id G1..G11 from core/loop-engineering-registry.json.")
                return payload
            payload["gate"] = canonical_gate
            signers = _signable_roles(canonical_gate, reviewer_gates)
            payload["signable_roles"] = [_role_slug(r) for r in signers]
            if role_slug not in payload["signable_roles"]:
                payload["gate_check"] = "mismatch"
                _reject(payload, {
                    "kind": "misdispatched_gate_role",
                    "message": ("work order is a review for %s but role %s is not a "
                                "signer of that gate" % (canonical_gate, role_slug)),
                    "gate": canonical_gate,
                    "role": role_slug,
                    "expected_roles": payload["signable_roles"],
                }, "Dispatch %s to one of: %s (see core/loop-engineering-registry.json reviewer_gates)."
                    % (canonical_gate, ", ".join(payload["signable_roles"])))
                gate_ok = False
            else:
                payload["gate_check"] = "ok"
                payload["checks"].append({"name": "gate_signer", "ok": True,
                                          "value": canonical_gate})
        else:
            payload["checks"].append({"name": "gate_signer", "ok": True,
                                      "value": "gate_not_requested"})
            review_cfg = types.get("review") or {}
            if review_cfg.get("requires_gate", True):
                payload["warnings"].append({
                    "kind": "review_without_gate",
                    "message": "review work order without --gate: gate-role mapping not verified",
                })

        # Review scope default: R2+ (round >= 2) delta, otherwise full.
        rereview_cfg = policy.get("rereview") or {}
        delta_from = int(rereview_cfg.get("default_delta_from_round", 2))
        if review_scope is not None and str(review_scope).strip():
            scope_norm = str(review_scope).strip().lower()
            if scope_norm not in ("full", "delta"):
                _reject(payload, {"kind": "invalid_review_scope",
                                  "message": "review scope must be full|delta"},
                        "Pass --review-scope full or --review-scope delta.")
                return payload
            scope_source = "explicit"
        else:
            scope_norm = "delta" if review_round >= delta_from else "full"
            scope_source = "default"
        if scope_norm == "delta" and gate_ok is False:
            payload["issues"].append({"kind": "review_scope_delta",
                                      "message": "delta scope requires the gate signer role first"})

        # Re-review must open a fresh agent (no continuation).
        is_rereview = review_round >= 1
        new_agent = str(agent_mode or "new").strip().lower() != "continue"
        if is_rereview and not new_agent:
            _reject(payload, {
                "kind": "rereview_reuses_agent",
                "message": "re-review work orders must open a new agent (no continuation)",
            }, "Set --agent-mode new; inject only the delta face (fix diff + previous report + acceptance).")
        payload["checks"].append({"name": "review_scope", "ok": True,
                                  "value": scope_norm, "source": scope_source})
        payload["checks"].append({"name": "new_agent", "ok": new_agent,
                                  "value": "new" if new_agent else "continue",
                                  "is_rereview": is_rereview})
    else:
        role_slug = _slug(role_text)
        if agents is not None and role_slug not in agents:
            _reject(payload, {
                "kind": "unknown_role",
                "message": "role %r has no shipped agent definition" % role_text,
                "known_roles": sorted(agents),
            }, "Use a shipped role: %s." % ", ".join(sorted(agents)))
            return payload
        if _reviewer_role(role_text, reviewer_gates) is not None:
            _reject(payload, {
                "kind": "reviewer_role_on_non_review_order",
                "message": "role %r is a reviewer/sign-off role, not valid for work-order type %s"
                           % (role_text, canonical_type),
            }, "Use --workorder-type review with --gate <Gx> for a reviewer role; otherwise pick an allowed role for %s."
                % canonical_type)
            return payload
        allowed = list(types.get(canonical_type, {}).get("roles") or [])
        if role_slug not in allowed:
            _reject(payload, {
                "kind": "role_not_allowed_for_type",
                "message": "role %r is not allowed for workorder type %s"
                           % (role_text, canonical_type),
                "expected_roles": allowed,
            }, "For %s use one of: %s." % (canonical_type, ", ".join(allowed) or "(none)"))
            return payload
        payload["role_normalized"] = role_slug
        payload["checks"].append({"name": "role", "ok": True, "value": role_slug})
        if gate is not None and str(gate).strip() != "":
            payload["gate_check"] = "not_applicable"
            payload["checks"].append({"name": "gate_signer", "ok": True,
                                      "value": "not_applicable_non_review"})
        else:
            payload["checks"].append({"name": "gate_signer", "ok": True,
                                      "value": "not_requested"})
        payload["checks"].append({"name": "review_scope", "ok": True,
                                  "value": "not_applicable"})
        is_rereview = False
        new_agent = True
        scope_norm = None
        scope_source = None

    # Minimal injection-surface vocabulary (规程 B).
    injection_items = _parse_injection(injection)
    injection_cfg = policy.get("injection_surface") or {}
    allowed_injection = set(injection_cfg.get("allowed") or ())
    forbidden_injection = set(injection_cfg.get("forbidden") or ())
    if injection_items is None:
        payload["injection_check"] = "not_requested"
        payload["injection_surface"] = []
    else:
        bad_forbidden = [item for item in injection_items if item in forbidden_injection]
        bad_unknown = [item for item in injection_items
                       if item not in allowed_injection and item not in forbidden_injection]
        payload["injection_surface"] = injection_items
        if bad_forbidden or bad_unknown:
            payload["injection_check"] = "rejected"
            issues = []
            if bad_forbidden:
                issues.append("forbidden injection item(s): %s (minimal injection surface only)"
                              % ", ".join(sorted(set(bad_forbidden))))
            if bad_unknown:
                issues.append("unknown injection item(s): %s" % ", ".join(sorted(set(bad_unknown))))
            _reject(payload, {
                "kind": "injection_surface_not_minimal",
                "message": "; ".join(issues),
                "forbidden": sorted(set(bad_forbidden)),
                "unknown": sorted(set(bad_unknown)),
                "allowed": sorted(allowed_injection),
            }, "Use path pointers, acceptance criteria and the previous report/fix-diff pointers; "
                "inline only the minimal injection face (%s)." % ", ".join(sorted(allowed_injection)))
        else:
            payload["injection_check"] = "ok"
            payload["checks"].append({"name": "injection_surface", "ok": True,
                                      "value": injection_items})

    if payload["status"] == STATUS_OK:
        budget = policy.get("return_budget") or {}
        payload["registration"] = {
            "workorder_type": canonical_type,
            "role": payload.get("role_normalized"),
            "gate": payload.get("gate"),
            "injection_surface": payload.get("injection_surface") or [],
            "injection_check": payload.get("injection_check"),
            "is_rereview": is_rereview,
            "review_round": review_round if canonical_type == "review" else None,
            "review_scope": scope_norm,
            "review_scope_source": scope_source,
            "new_agent": new_agent,
            "return_summary_tokens": [budget.get("summary_tokens_min"),
                                      budget.get("summary_tokens_max")],
            "backlinks_required": budget.get("backlinks_required") or [],
            "tokens": None,
            "tool_uses": None,
            "duration_s": None,
            "note": "Fill tokens/tool_uses/duration_s from the host return after dispatch (E8 registration).",
        }
        payload["checks"].append({"name": "return_budget", "ok": True,
                                  "value": payload["registration"]["return_summary_tokens"]})
    return payload


def format_text(payload):
    lines = [
        "=== Dispatch Check (%s) ===" % REPORT_SCHEMA,
        "status: %s | type: %s | role: %s | gate: %s" % (
            payload.get("status"), payload.get("workorder_type") or "-",
            payload.get("role_normalized") or payload.get("role_input") or "-",
            payload.get("gate") or "-"),
    ]
    for check in payload.get("checks") or []:
        lines.append("  check %s: %s" % (check.get("name"), check.get("value")))
    for issue in payload.get("issues") or []:
        lines.append("  issue [%s]: %s" % (issue.get("kind"), issue.get("message")))
    for warning in payload.get("warnings") or []:
        lines.append("  warning [%s]: %s" % (
            warning.get("kind"), warning.get("message")))
    if payload.get("signable_roles"):
        lines.append("signable_roles: %s" % ", ".join(payload["signable_roles"]))
    if payload.get("remedy"):
        lines.append("remedy: %s" % payload["remedy"])
    reg = payload.get("registration")
    if isinstance(reg, dict):
        lines.append("registration: type=%s role=%s gate=%s rereview=%s scope=%s new_agent=%s" % (
            reg.get("workorder_type"), reg.get("role"), reg.get("gate"),
            str(reg.get("is_rereview")).lower(), reg.get("review_scope"),
            str(reg.get("new_agent")).lower()))
        lines.append("return_budget: %s-%s tok | backlinks: %s" % (
            (reg.get("return_summary_tokens") or ["?", "?"])[0],
            (reg.get("return_summary_tokens") or ["?", "?"])[1],
            ", ".join(reg.get("backlinks_required") or [])))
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
    """Register ``dispatch check`` arguments on its subparser."""
    parser.add_argument(
        "--workorder-type", default=None, metavar="TYPE",
        help="Work-order type (review/implementation/research/test/release/exploration; "
             "common Chinese aliases accepted). Inferred as review when only --gate is given.")
    parser.add_argument(
        "--role", required=True, metavar="ROLE",
        help="Assigned agent role (e.g. requirement-reviewer, developer, qa).")
    parser.add_argument(
        "--gate", default=None, metavar="Gx",
        help="Target gate id G1..G11 for review/sign-off work orders.")
    parser.add_argument(
        "--review-round", type=_non_negative_int, default=0, metavar="N",
        help="Global review round (default 0; round >= 2 defaults --review-scope delta).")
    parser.add_argument(
        "--review-scope", choices=("full", "delta"), default=None,
        help="Review injection scope override (default: delta for round >= 2, else full).")
    parser.add_argument(
        "--agent-mode", choices=("new", "continue"), default="new",
        help="Re-review work orders must use a new agent; 'continue' is refused (default new).")
    parser.add_argument(
        "--injection", default=None, metavar="ITEMS",
        help="Comma-separated minimal injection surface items "
             "(role_definition,task_skill,file_pointer,acceptance,prev_report,fix_diff,receipt_pointer,gate).")
    parser.add_argument(
        "--format", choices=("json", "text"), default="json",
        help="Machine-readable JSON (default, dispatch-check/1) or text.")
    parser.add_argument(
        "--root", default=None,
        help="Repository/plugin root carrying core/dispatch-policy.json and agents "
             "(defaults to the checkout containing this module).")


def _emit(payload, fmt):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if fmt == "text":
        print(format_text(payload))
    else:
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))


def cmd_dispatch_check(args):
    """Run the pre-dispatch check; exit 2 on a refused dispatch."""
    fmt = getattr(args, "format", "json")
    if fmt not in ("json", "text"):
        fmt = "json"
    root = getattr(args, "root", None) or _module_root()
    try:
        payload = evaluate_dispatch(
            root,
            workorder_type=getattr(args, "workorder_type", None),
            role=getattr(args, "role", None),
            gate=getattr(args, "gate", None),
            review_round=getattr(args, "review_round", 0),
            review_scope=getattr(args, "review_scope", None),
            agent_mode=getattr(args, "agent_mode", "new"),
            injection=getattr(args, "injection", None),
        )
    except DispatchPolicyError as exc:
        payload = _base_payload()
        payload["status"] = STATUS_REJECTED
        payload["issues"].append({"kind": "policy_unavailable", "message": str(exc)})
        payload["remedy"] = ("Restore core/dispatch-policy.json and core/loop-engineering-registry.json, "
                             "then retry.")
        _emit(payload, fmt)
        sys.exit(2)
    _emit(payload, fmt)
    if payload.get("status") != STATUS_OK:
        sys.exit(2)


def cmd_dispatch(args):
    """CLI handler wired into registry.py's command table (``dispatch check``)."""
    action = getattr(args, "dispatch_action", None)
    if action == "check":
        return cmd_dispatch_check(args)
    print("ERROR: dispatch requires an action: check", file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":  # pragma: no cover - engine wires dispatch
    parser = argparse.ArgumentParser(prog="dispatch")
    actions = parser.add_subparsers(dest="dispatch_action", required=True)
    check = actions.add_parser("check", help="Check work-order type and gate sign-off role")
    add_arguments(check)
    cmd_dispatch(parser.parse_args())
