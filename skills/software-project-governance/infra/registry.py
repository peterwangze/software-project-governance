"""FEAT-022 — light registry + per-command loading (AUDIT-150 §9.1).

The composition-root prototype of the 0.80.0 six-layer architecture: two
static declaration tables plus a controlled loader, so a command can be
selected and assembled **without** importing the monolith.

    COMMAND_SPECS   dispatch keys → handler dotted paths (§3.5 step 3)
    CHECK_SPECS     CheckIDs → ``contracts.CheckSpec`` rows (§3.6 / §9.1)
    LOADER_WHITELIST  the closed set of modules a declaration may name
    assemble()      L6 组合根雏形: resolve ONE command's handler on demand

Layer assignment is **L6** (§3.2: the composition root is the only layer that
may name concrete implementations). Module-level imports are stdlib +
``contracts`` (L0) + ``quickscan_registry`` (L1 data asset); nothing in the
forbidden set of §9.1 happens at import time — no directory scan, no
``pkgutil``, no engine import, no file read, no service instantiation. The
loader imports a module only when a caller resolves a declared key, and the
whitelist is an explicit closed tuple (never a package walk).

Fact sources (consumed, never re-derived — the registry owns no fact twice):

  * **FEAT-020 frozen faces** (``infra/contract_matrix/snapshots.json``):
    CLI dispatch keys and Check segment ids — the R5 caliber. The live
    face is observed through that packet's own extractors
    (``contract_matrix.generator``), imported lazily inside the checker.
  * **FEAT-025** (``infra/quickscan_registry.py``): every segment's
    ``domain`` / ``input_deps`` / quick-policy face. Those facts are *not*
    copied here; ``_build_check_specs()`` joins them at import time and fails
    closed if the two tables ever disagree.
  * **The engine** (``verify_workflow.py``): the segment → entry mapping and
    the gate (``all_issues``) face. Both are re-judged against the live engine
    by ``tests/test_registry.py``; the declarations here are the frozen
    reading of that measurement.
  * **FEAT-021** (``infra/contracts.py``): ``CheckSpec`` is *consumed* — this
    module defines no L0 shape, and ``CHECK_SPEC_FIELDS`` is an alias of the
    contract's own field tuple.

Caliber decisions (each anchored to a measurement, not to preference):

  1. **Loader paths are attribute-qualified** (``verify_workflow.cmd_status``,
     ``checks.evidence_domain.check_evidence_completeness``). The L0 validator
     (``contracts._require_loader``) requires at least one dot and rejects
     root-level names. Command and check entry points live in root-level modules
     (``verify_workflow``) as well as packages. A ``module.attr`` dotted path
     is the only form that is both contract-legal and truthfully resolvable in
     the engine's own import namespace (infra dir on ``sys.path``). Prefixing
     with ``infra.`` would be a *second* module object for the same file —
     deliberately not used.
  2. **``severity_floor`` mirrors the engine's gate face**, machine-derived:
     ``WARN`` for the segments whose section performs no ``all_issues``
     increment (advisory disclosure only — the 8 rows in
     ``ADVISORY_SEGMENTS``), ``BLOCKING`` otherwise (their findings count
     toward the gate). Segment 28o increments ``all_issues`` conditionally
     (``fatal_on_error``, default false in ``core/architecture-health.json``)
     and is therefore declared BLOCKING: the check *can* reach the gate.
  3. **Some segments are reached through a delegating engine wrapper**
     (``check-24`` → ``checks.version``, ``check-28b`` → ``checks.projection``).
     The declared loader names the *implementing* module; the degradation is
     disclosed in ``DELEGATED_LOADERS`` and machine-verified by the test
     suite (the engine function is a single-statement delegation).
  4. **``modes`` stays minimal and faithful**: the contract's mode vocabulary
     is ``full``/``quick``/``domain:<name>``; FEAT-025's ``not-quick:<CODE>``
     policy tokens are not mode names, so a segment's exclusion appears here
     as the absence of ``quick`` (the reason code stays owned by FEAT-025,
     where the Phase-2 selector reads it). No mode is invented.

Deferred by design (explicit non-goals of this slice, §9.2 / §9.3):

  * the command-scope execution context (shared file-tree / git / governance
    snapshot cache) needs the L2 ports and lands with the domain slices;
  * the command → check binding is not declared anywhere today, so
    ``assemble()`` exposes a mode/domain selection seam
    (:func:`select_checks`) and leaves ``Assembly.checks`` empty unless a
    selection token is passed — inventing a binding would be fabrication;
  * a command whose handler still lives in the monolith cannot be loaded
    without it: the registry makes that cost *visible*
    (:func:`legacy_engine_hosted`, the migrated-key disclosure) instead of
    hiding it.
"""

from __future__ import annotations

import importlib
import re
import sys
from dataclasses import dataclass, field, fields as dataclass_fields
from typing import Callable, Dict, List, Optional, Tuple

from contracts import (  # L0 — consumed, never redefined
    CheckID,
    CheckSpec,
    CommandKey,
)

import quickscan_registry as _segments  # L1 data asset (FEAT-025)

__all__ = [
    "ADVISORY_SEGMENTS",
    "Assembly",
    "CHECK_SPECS",
    "CHECK_SPEC_FIELDS",
    "CLI_KEYS_AXIS",
    "COMMAND_SPECS",
    "CommandSpec",
    "DELEGATED_LOADERS",
    "ENGINE_MODULE",
    "LOADER_WHITELIST",
    "LoaderResolutionError",
    "LoaderWhitelistViolation",
    "RegistrationReport",
    "RegistryError",
    "SEGMENTS_AXIS",
    "SEVERITY_FLOOR_ADVISORY",
    "SEVERITY_FLOOR_BLOCKING",
    "UnknownCheckID",
    "UnknownCommandKey",
    "assemble",
    "check_id_of",
    "check_ids",
    "check_spec",
    "command_keys",
    "command_spec",
    "declared_domains",
    "handler_alias_groups",
    "handler_path",
    "legacy_engine_hosted",
    "load_check",
    "load_handler",
    "loader_attr",
    "loader_module",
    "resolve_loader",
    "segment_ids",
    "segment_of",
    "select_checks",
    "verify_registration",
]

# ── vocabulary / caliber constants ──────────────────────────────────────────

ENGINE_MODULE = "verify_workflow"
"""The legacy monolith hosting most declared entries at this slice (§3.3)."""

CHECK_ID_PREFIX = "check-"
"""Stable CheckID prefix (§3.5 step 1: ``check-28p``)."""

DOMAIN_MODE_PREFIX = "domain:"
"""Execution-mode selector form for a whole domain (§3.6 ``modes``)."""

SEVERITY_FLOOR_BLOCKING = "BLOCKING"
SEVERITY_FLOOR_ADVISORY = "WARN"

CONTRACT_MODE_VOCABULARY: Tuple[str, ...] = ("full", "quick")
"""Mirror of §3.6's literal mode tokens (``domain:<name>`` is a selector)."""

ADVISORY_SEGMENTS: Tuple[str, ...] = (
    "28p", "28q", "28r", "28s", "28t", "39", "42",
)
"""Segments whose engine section never increments ``all_issues``.

Measured, not assumed: an AST pass over ``_run_full_engine_checks`` finds the
``all_issues`` AugAssign nodes inside each ``# ── <id>. `` section; these 7
sections have none (comments mentioning the counter do not count), so their
findings are advisory disclosures — ``28p`` prints ``(advisory)``, ``28s`` /
``28t`` cite ``gate_integration.fatal_on_error=false``, ``39`` declares the
DEC-159 gradual-WARN convention, and ``28q`` / ``28r`` print findings
without touching the counter; ``42`` carries the ADR-021 §3.2.3
observation-window WARN posture (渐进 FAIL 翻转经 decision-log 入账,
never silently). ``44`` left this set in FEAT-152 (0.105.0 D6): the Citation
Origin face flipped WARN → FAIL (design §7.5) — violations now increment
``all_issues`` from the health section, with the WARN window (rows dated up to
the FAIL date) grandfathered as disclosures. Re-judged by
``tests/test_registry.py::CheckRegistryTests``.

FEAT-089 / DEC-146 ②: ``30c`` left this set — its escalation batch
delivered the WARN→FAIL flip (violations increment ``all_issues`` since
0.97.0; the remaining V6d undated tier stays WARN-only by design, DEC-146 ③
accepted baseline).
"""

DELEGATED_LOADERS: Dict[str, str] = {
    "check-2": "governance_check_bindings.check_risk_staleness",
    "check-8": "governance_check_bindings.check_risk_escalation",
    "check-24": "governance_check_bindings.check_version_consistency",
    "check-28b": "release_check_bindings.check_projection_sync",
    "check-32": "governance_check_bindings.check_change_triage",
    "check-35": "governance_check_bindings.check_snapshot_freshness",
    "check-39": "governance_check_bindings.check_r1_completion_gate",
}
"""Segment → engine-side delegating wrapper (disclosure, §3.3).

The declared loaders name the implementing domains. The engine calls a thin
adapter when a check needs its legacy host paths or an existing release facade.
Declaring the wrapper as the loader would cement the coupling the strangler removes, so the
implementation host is declared and the degradation is explicit here.
"""

LOADER_WHITELIST: Tuple[str, ...] = (
    ENGINE_MODULE,
    "delivery_check_bindings",
    "governance_check_bindings",
    "governance_check_cli",
    "host_check_bindings",
    "release_check_bindings",
    "workflow_context_bindings",
    "workflow_gate_bindings",
    "workflow_guard_bindings",
    "workflow_runtime_bindings",
    "governance_fact_cli",
    "workspace_checks",
    "archguard_ratchet",
    "checks.capability_registry",
    "checks.citation_domain",
    "checks.ci_domain",
    # FEAT-154 (0.105.0 D8): Check 46 closeout consistency domain leaf.
    "checks.closeout_domain",
    "checks.dsh_boundary",
    "checks.evidence_body_domain",
    "checks.evidence_domain",
    "checks.gate_domain",
    # FEAT-039 (0.84.0 slice A-8): injection-size budget leaf — surface
    # resolution + tokenizer calibration + report render; the engine wires
    # dispatch and the Check 33 sub-report only (ArchGuard R1/R4 discipline).
    "checks.injection_budget",
    "checks.manifest",
    "release_validation_cli",
    # FEAT-080 (0.93.0 B3, DEC-290(5)): the provenance judgement leaves —
    # pure predicates for the Check 41/42 sections; the engine wires the
    # I/O assembly + rendering only (ArchGuard R1 discipline).
    "checks.provenance_domain",
    "checks.projection",
    "checks.question_checks",
    "checks.review_domain",
    "checks.risk_domain",
    "checks.snapshot_domain",
    "checks.triage_domain",
    "checks.version",
    "dsh_compat",
    "dsh_doctor",
    "host_loader_probes",
    "host_validation_cli",
    # FEAT-032 (0.84.0 slice A-1): governance cost observability handler —
    # self-contained module, engine wires dispatch only (archguard_ratchet
    # pattern); stdlib-only at import time, zstandard lazy (R6 face +1).
    "governance_cost",
    # FEAT-033 (0.84.0 slice A-2): read-only bootstrap aggregate handler —
    # self-contained module, engine wires dispatch only (governance_cost
    # pattern); imports only resolve_entry + task_priority (engine-free
    # leaves) at import time; zero writes / zero subprocess dispatch.
    "bootstrap_aggregate",
    # FEAT-147 (0.104.0 D4): read-only progress surface handler —
    # self-contained module, engine wires dispatch only (bootstrap_aggregate
    # pattern); stdlib-only at import time; zero writes / zero subprocess.
    "governance_progress",
    # FEAT-145 (0.104.0 D2): index-backed search entry handler — read-only by
    # default over D1 governance_index/index_corpus, explicit --refresh opt-in;
    # wired by the engine only (D4 pattern), stdlib-only at import time.
    "governance_search",
    # FEAT-152 (0.105.0 D6): scenario-card lookup handler — read-only over the
    # generated core/cards/index.json (sync_scenario_cards); 4096 B JSON/text
    # budget; wired by the engine only (D2 pattern), stdlib-only at import time.
    "governance_card",
    # FEAT-153 (0.105.0 D7): context-burden machine signal handler — read-only
    # classification from D0-collected fields (input/cache_read/closed
    # transactions/tool-return bytes), missing fields disclosed not estimated;
    # wired by the engine only (governance_cost pattern), stdlib-only at import.
    "context_burden",
    # FEAT-153 (0.105.0 D7): pre-dispatch work-order type + gate signing role
    # check (dispatch check) — read-only over core/dispatch-policy.json and the
    # loop-engineering registry reviewer_gates table; wired by the engine only,
    # stdlib-only at import time.
    "dispatch_check",
    # FEAT-154 (0.105.0 D8): closeout cleanup tool — default dry-run,
    # --apply deletes only registered current-round temp paths / confirmed-
    # merged round branch refs; hard exclusions never touched; retention
    # mapping loaded from core/retention-mapping.json; stdlib-only at import.
    "closeout_cleanup",
    # FEAT-155 (0.105.0 D13): read-only handoff export package handler —
    # active units + root contracts + pending/recent decisions + checksum
    # list; --verify validates package references against hot + archive;
    # --output only outside .governance/; wired by the engine only,
    # stdlib-only at import time.
    "handoff_export",
    # FEAT-055 (0.86.0 batch 2.0): governed writer family — three
    # self-contained batch-1 modules whose dispatch the engine wires
    # (governance_cost pattern); stdlib-only at import time, each exposes an
    # ``add_arguments`` option fact source + a ``cmd_*`` Namespace handler
    # (FEAT-047 P2-1 caliber — no argv re-parse).
    "task_row_update",
    "governance_store",
    "baseline_metadata",
    # FEAT-093 (0.98.0): the authority ledger handler — task identity
    # contract + append-only event log + rebuildable plan-tracker
    # projection; engine wires dispatch only (governance_cost pattern),
    # stdlib-only at import time.
    "authority_ledger",
    # FIX-462 (0.99.x emergency window): the pins ledger machine writer —
    # register / re-anchor over checks/version.py STATIC_PIN_EXEMPTIONS
    # (DEC-220); engine wires dispatch only (governance_cost pattern),
    # stdlib-only at import time.
    "pin_ledger",
    # FIX-463 (0.99.x emergency window): the decision-premise invalidator —
    # count / review / status over .governance/premise-events.jsonl
    # (DEC-368② class); engine wires dispatch only (governance_cost
    # pattern), stdlib-only at import time.
    "premise_tracker",
)
"""Closed declaration of loadable modules (§9.1 controlled loader whitelist).

Exactly the modules the two tables below name — no package walk, no entry
points, no dynamic discovery. Admitting a new module is a deliberate edit of
this tuple (and of the table that needs it).
"""

# ── errors (fail-closed, explicit, one chained base) ────────────────────────


class RegistryError(ValueError):
    """Illegal or unresolvable registry operation (fail-closed, never guessed)."""


class UnknownCommandKey(RegistryError):
    """A dispatch key that the registry does not declare."""


class UnknownCheckID(RegistryError):
    """A CheckID / segment that the registry does not declare."""


class LoaderWhitelistViolation(RegistryError):
    """A loader path naming a module outside ``LOADER_WHITELIST`` (§9.1)."""


class LoaderResolutionError(RegistryError):
    """A malformed loader path, or a declared entry that cannot be resolved."""


# ── command declaration: CLI keys → handler dotted path (FEAT-020 caliber) ───

_COMMANDS: Tuple[Tuple[CommandKey, str], ...] = (
    ("agent-locks-acquire", "workflow_guard_bindings.cmd_agent_locks_acquire"),
    ("agent-runtime-e2e", "workflow_runtime_bindings.cmd_agent_runtime_e2e"),
    ("authority-ledger", "authority_ledger.cmd_authority_ledger"),
    ("archguard-ratchet", "archguard_ratchet.cmd_archguard_ratchet"),
    ("baseline-evaluate", "baseline_metadata.cmd_baseline_evaluate"),
    ("baseline-register", "baseline_metadata.cmd_baseline_register"),
    ("capability-context", "workflow_context_bindings.cmd_capability_context"),
    ("change-triage", "workflow_guard_bindings.cmd_change_triage"),
    ("decision-append", "governance_store.cmd_decision_append"),
    ("demand-source-revise", "workflow_guard_bindings.cmd_demand_source_revise"),
    ("check-acceptance-contracts",
     "delivery_check_bindings.cmd_check_acceptance_contracts"),
    ("check-agent-adapters", "host_check_bindings.cmd_check_agent_adapters"),
    ("check-agent-team", "host_check_bindings.cmd_check_agent_team"),
    ("check-architecture-health",
     "release_check_bindings.cmd_check_architecture_health"),
    ("check-archive-integrity", "workflow_guard_bindings.cmd_check_archive_integrity"),
    ("check-capability-registry",
     "checks.capability_registry.cmd_check_capability_registry"),
    ("check-commit-scope", "delivery_check_bindings.cmd_check_commit_scope"),
    ("check-complexity", "release_check_bindings.cmd_check_complexity"),
    ("check-cross-references", "governance_check_bindings.cmd_check_cross_references"),
    ("check-deterministic-scaffolds",
     "delivery_check_bindings.cmd_check_deterministic_scaffolds"),
    ("check-dsh-preset-compat",
     "dsh_compat.cmd_check_dsh_preset_compat"),
    ("check-dsh-preset-smoke", "host_loader_probes.cmd_check_dsh_preset_smoke"),
    ("check-dsh-boundary", "host_validation_cli.cmd_check_dsh_boundary"),
    ("check-duplicate-code", "release_check_bindings.cmd_check_duplicate_code"),
    ("check-entry-bootstrap-sync",
     "checks.projection.cmd_check_entry_bootstrap_sync"),
    ("check-exploration-channels",
     "host_check_bindings.cmd_check_exploration_channels"),
    ("check-first-session-measurement",
     "host_check_bindings.cmd_check_first_session_measurement"),
    ("check-flow-unit-runtime", "workflow_runtime_bindings.cmd_check_flow_unit_runtime"),
    ("check-goal-alignment", "delivery_check_bindings.cmd_check_goal_alignment"),
    ("check-governance", "governance_check_cli.cmd_check_governance"),
    ("check-governance-data-size",
     "release_check_bindings.cmd_check_governance_data_size"),
    ("check-governance-pack-status",
     "release_check_bindings.cmd_check_governance_pack_status"),
    ("check-governance-packs", "host_check_bindings.cmd_check_governance_packs"),
    ("check-host-capability-context",
     "workflow_context_bindings.cmd_check_host_capability_context"),
    ("check-hot-fact-source", "governance_check_bindings.cmd_check_hot_fact_source"),
    ("check-injection-contract", "release_check_bindings.cmd_check_injection_contract"),
    ("check-injection-budget",
     "checks.injection_budget.cmd_check_injection_budget"),
    ("check-interruption-policy",
     "delivery_check_bindings.cmd_check_interruption_policy"),
    ("check-lifecycle-registry", "workflow_gate_bindings.cmd_check_lifecycle_registry"),
    ("check-locks", "workflow_guard_bindings.cmd_check_agent_locks"),
    ("check-loop-health", "workflow_runtime_bindings.cmd_check_loop_health"),
    ("check-loop-role-skills", "host_check_bindings.cmd_check_loop_role_skills"),
    ("check-mainstream-agent-loading",
     "host_check_bindings.cmd_check_mainstream_agent_loading"),
    ("check-manifest-consistency",
     "checks.manifest.cmd_check_manifest_consistency"),
    ("check-plugin-freshness", "workspace_checks.cmd_check_plugin_freshness"),
    ("check-product-success-contracts",
     "delivery_check_bindings.cmd_check_product_success_contracts"),
    ("check-projection-sync", "release_check_bindings.cmd_check_projection_sync"),
    ("check-quality-budget", "delivery_check_bindings.cmd_check_quality_budget"),
    ("check-readme-pack-guidance",
     "release_check_bindings.cmd_check_readme_pack_guidance"),
    ("check-release", "release_check_bindings.cmd_check_release"),
    ("check-review-debt", "checks.review_domain.cmd_check_review_debt"),
    ("check-runtime-readiness-matrix",
     "host_check_bindings.cmd_check_runtime_readiness_matrix"),
    ("check-scaffold-templates",
     "delivery_check_bindings.cmd_check_deterministic_scaffolds"),
    ("check-sequential-ids", "governance_check_bindings.cmd_check_sequential_ids"),
    ("check-structural-validity",
     "governance_check_bindings.cmd_check_structural_validity"),
    ("check-technical-debt", "release_check_bindings.cmd_check_technical_debt"),
    ("check-user-impact", "delivery_check_bindings.cmd_check_user_impact"),
    ("check-user-interruption-policy",
     "delivery_check_bindings.cmd_check_interruption_policy"),
    ("check-version-consistency",
     "release_check_bindings.cmd_check_version_consistency"),
    ("check-vertical-slices", "delivery_check_bindings.cmd_check_vertical_slices"),
    # FEAT-154 (0.105.0 D8): closeout cleanup (default dry-run; --apply) and
    # retention mapping tooling — wired by the engine only, stdlib-only at
    # import time.
    ("closeout-cleanup", "closeout_cleanup.cmd_closeout_cleanup"),
    ("dsh-doctor", "dsh_doctor.main"),
    ("e2e-check", "workflow_runtime_bindings.cmd_e2e_check"),
    ("enforcement-check", "workflow_guard_bindings.cmd_enforcement_check_engine"),
    ("evidence-append", "governance_store.cmd_evidence_append"),
    ("execution-packet", "delivery_check_bindings.cmd_execution_packet"),
    ("external-project-validation",
     "host_check_bindings.cmd_external_project_validation"),
    ("first-run-demo", "delivery_check_bindings.cmd_first_run_demo"),
    ("gate", "workflow_gate_bindings.cmd_gate"),
    ("gate-check", "governance_fact_cli.cmd_gate_check"),
    ("gates", "workflow_gate_bindings.cmd_gates"),
    ("gemini-auth-preflight", "workflow_runtime_bindings.cmd_gemini_auth_preflight"),
    ("generate-deterministic-scaffold",
     "delivery_check_bindings.cmd_generate_deterministic_scaffold"),
    ("governance-bootstrap",
     "bootstrap_aggregate.cmd_governance_bootstrap"),
    ("governance-context", "workflow_context_bindings.cmd_governance_context"),
    ("governance-cost-report", "governance_cost.cmd_governance_cost_report"),
    ("governance-progress", "governance_progress.cmd_governance_progress"),
    ("governance-search", "governance_search.cmd_governance_search"),
    ("governance-card", "governance_card.cmd_governance_card"),
    ("context-burden", "context_burden.cmd_context_burden"),
    ("dispatch", "dispatch_check.cmd_dispatch"),
    ("handoff-export", "handoff_export.cmd_handoff_export"),
    ("governance-write-guard", "workflow_guard_bindings.cmd_governance_write_guard"),
    ("goal-bridge", "workflow_guard_bindings.cmd_goal_bridge_engine"),
    ("isolation-capability",
     "workflow_guard_bindings.cmd_isolation_capability_engine"),
    ("isolation-lease-reclaim",
     "workflow_guard_bindings.cmd_isolation_lease_reclaim_engine"),
    ("isolation-snapshot",
     "workflow_guard_bindings.cmd_isolation_snapshot_engine"),
    ("isolation-status", "workflow_guard_bindings.cmd_isolation_status_engine"),
    ("isolation-write", "workflow_guard_bindings.cmd_isolation_write_engine"),
    ("locks-amend", "governance_store.cmd_locks_amend"),
    ("locks-extend", "governance_store.cmd_locks_extend"),
    ("locks-release", "governance_store.cmd_locks_release"),
    ("loop", "workflow_runtime_bindings.cmd_loop"),
    ("loop-rollup", "workflow_runtime_bindings.cmd_loop_rollup"),
    ("loop-telemetry", "workflow_runtime_bindings.cmd_loop_telemetry"),
    ("next-candidates", "workflow_guard_bindings.cmd_next_candidates"),
    ("opencode-provider-preflight",
     "workflow_runtime_bindings.cmd_opencode_provider_preflight"),
    ("pins", "pin_ledger.cmd_pins"),
    ("premise", "premise_tracker.cmd_premise"),
    ("quality-tools", "release_validation_cli.cmd_quality_tools"),
    ("release-ledger", "release_validation_cli.cmd_release_ledger"),
    ("release-projection", "release_validation_cli.cmd_release_projection"),
    ("resolve-entry", "workflow_runtime_bindings.cmd_resolve_entry"),
    ("question-batch", "workflow_guard_bindings.cmd_question_batch"),
    ("review-pins", "workflow_guard_bindings.cmd_review_pins"),
    ("review-record", "workflow_guard_bindings.cmd_review_record"),
    ("stage", "workflow_gate_bindings.cmd_stage"),
    ("stages", "workflow_gate_bindings.cmd_stages"),
    ("status", "workflow_context_bindings.cmd_status"),
    ("task-priority-analysis", "workflow_guard_bindings.cmd_task_priority_analysis"),
    ("task-row-create", "task_row_update.cmd_task_row_create"),
    ("task-row-update", "task_row_update.cmd_task_row_update"),
    ("verify", "release_check_bindings.cmd_verify"),
    ("write-guard-bootstrap", "workflow_guard_bindings.cmd_write_guard_bootstrap"),
    ("web-console", "workflow_runtime_bindings.cmd_web_console"),
)


# ── check declaration: 71 segments → entry dotted path ──────────────────────

_SEGMENT_LOADERS: Tuple[Tuple[str, str], ...] = (
    ("1", "checks.evidence_domain.check_evidence_completeness"),
    ("2", "checks.risk_domain.check_risk_staleness"),
    # FIX-463: the Check 2b Decision Premise WARN face (collapsed decision
    # premises — risk-family, the same staleness semantics as Check 2).
    ("2b", "governance_check_bindings.check_decision_premise"),
    ("3", "governance_check_bindings.check_gate_consistency"),
    ("4", "checks.evidence_domain.check_evidence_quality"),
    ("5", "governance_check_bindings.check_protocol_compliance"),
    ("6", "governance_check_bindings.check_tier_audit_completeness"),
    ("7", "governance_check_bindings.check_commit_task_references"),
    ("8", "checks.risk_domain.check_risk_escalation"),
    ("9", "governance_check_bindings.check_task_deadline"),
    ("10", "checks.review_domain.check_m5_compliance_with_record_scope"),
    ("11", "checks.manifest.check_manifest_consistency"),
    ("12", "governance_check_bindings.check_cross_references"),
    ("13", "governance_check_bindings.check_sequential_ids"),
    ("14", "governance_check_bindings.check_structural_validity"),
    ("15", "delivery_check_bindings.check_commit_scope"),
    ("16", "delivery_check_bindings.check_goal_alignment"),
    ("17", "delivery_check_bindings.check_user_impact"),
    ("18", "checks.evidence_domain.check_fact_grounding"),
    ("18b", "checks.evidence_domain.check_structured_evidence"),
    ("18c", "delivery_check_bindings.check_execution_packets"),
    ("18d", "delivery_check_bindings.check_product_success_contracts"),
    ("18e", "delivery_check_bindings.check_acceptance_contracts"),
    ("18f", "delivery_check_bindings.check_quality_budget"),
    ("18g", "delivery_check_bindings.check_vertical_slices"),
    ("18h", "delivery_check_bindings.check_deterministic_scaffolds"),
    ("18i", "delivery_check_bindings.check_interruption_policy"),
    ("19", "checks.review_domain.check_agent_team_review"),
    ("20", "host_check_bindings.check_agent_activation"),
    ("21", "checks.review_domain.check_review_debt"),
    ("22", "checks.review_domain.check_review_coverage"),
    ("23", "host_check_bindings.check_profile_consistency"),
    ("24", "checks.version.check_version_consistency"),
    ("25", "workspace_checks.check_untracked_files"),
    ("26", "workflow_guard_bindings.check_agent_lock_consistency"),
    ("27", "workflow_guard_bindings.check_archive_integrity"),
    ("28", "checks.review_domain.check_governance_review_fallback_policy"),
    ("28b", "checks.projection.check_projection_sync"),
    ("28c", "governance_check_bindings.check_hot_fact_source_consistency"),
    ("28d", "host_check_bindings.check_runtime_readiness_matrix"),
    ("28e", "host_check_bindings.check_first_session_measurement"),
    ("28f", "host_check_bindings.check_governance_packs"),
    ("28g", "workflow_context_bindings.check_governance_context"),
    ("28h", "host_check_bindings.check_readme_pack_guidance"),
    ("28i", "host_check_bindings.check_governance_pack_status"),
    ("28j", "workflow_context_bindings.check_capability_context"),
    ("28k", "checks.capability_registry.check_capability_registry"),
    ("28l", "workflow_context_bindings.check_host_capability_context"),
    ("28n", "host_check_bindings.check_mainstream_agent_loading"),
    ("28o", "release_check_bindings.check_architecture_health"),
    ("28p", "release_check_bindings.check_duplicate_code"),
    ("28q", "release_check_bindings.check_technical_debt"),
    ("28r", "release_check_bindings.check_complexity"),
    ("28s", "release_check_bindings.check_governance_data_size"),
    ("28t", "release_check_bindings.check_readme_claim_evidence_levels"),
    ("28u", "release_check_bindings.check_dsh_preset_smoke"),
    ("28v", "dsh_compat.emit_check_section"),
    ("28w", "checks.dsh_boundary.emit_check_section"),
    ("29", "checks.review_domain.check_m5_runtime_triggers"),
    ("30", "checks.review_domain.check_review_closure"),
    ("30b", "checks.review_domain.check_loop_wiring_call_sites"),
    ("30c", "checks.review_domain.check_review_machine_provenance"),
    ("32", "checks.triage_domain.check_change_triage"),
    ("33", "release_check_bindings.check_injection_contract"),
    ("34", "workflow_guard_bindings.check_completion_recommendation"),
    ("35", "checks.snapshot_domain.check_snapshot_freshness"),
    ("36", "governance_check_bindings.check_risk_mitigation_closure_with_archive"),
    ("37", "checks.gate_domain.release_unit_issues"),
    ("38", "checks.ci_domain.check_ci_evidence"),
    ("39", "checks.triage_domain.check_r1_completion_gate"),
    # FEAT-080 (0.93.0 B3, DEC-290(5) / ADR-021 §2.2.3+§3.2.3): the two
    # provenance sections. 41 is BLOCKING (INV-1/INV-2 findings count);
    # 42 rides ADVISORY_SEGMENTS (observation-window WARN posture).
    ("41", "checks.provenance_domain.check_priority_inversion"),
    ("42", "checks.provenance_domain.session_closure_rate"),
    ("43", "checks.question_checks.check_question_channel"),
    ("44", "checks.citation_domain.check_citation_origin"),
    ("45", "checks.evidence_body_domain.check_external_evidence_body"),
    # FEAT-154 (0.105.0 D8): Check 46 closeout consistency — class C
    # (blocks closeout, not release signoff); shares closeout_cleanup helpers.
    ("46", "checks.closeout_domain.check_closeout_consistency"),
)
"""76 segments ↔ the entry point the engine's section actually calls.

Machine-derived in two passes: the section's single check-entry call name
(``check_*`` / ``scan_*``) cross-referenced with that symbol's defining infra
module. 74 of 76 resolve uniquely; ``24`` / ``28b`` name the implementing
domain module behind an engine delegating wrapper (``DELEGATED_LOADERS``).

Segment ``40`` (``verify_workflow.check_dsh_skills_manifest``) was removed with
its subject: FIX-310/DEC-187 retired the dead ``dsh.skills`` declaration from
package.json, so the declaration↔disk guard had nothing left to guard.

Segment ``28w`` (``checks.dsh_boundary``, FEAT-031 / 0.81.0 slice V8) is the
contract-boundary guard: its entry is ``emit_check_section`` for the same
reason ``28v``'s is — the rendering lives in the check module (C-15: the
monolith's print budget does not grow), and the engine's section is a
one-statement delegation.
"""


# ── loader path parsing (shared by both tables) ──────────────────────────────

_LOADER_SEGMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _is_identifier_path(text: str) -> bool:
    return all(_LOADER_SEGMENT_RE.match(part) for part in text.split("."))


def loader_module(loader_path: str) -> str:
    """The module part of a dotted loader path (fail-closed on malformed)."""
    if not isinstance(loader_path, str) or not loader_path.strip():
        raise LoaderResolutionError(
            f"loader path must be a non-empty string, got {loader_path!r}")
    if (loader_path.endswith(".py") or "/" in loader_path
            or "\\" in loader_path or ":" in loader_path):
        raise LoaderResolutionError(
            f"loader path {loader_path!r} looks like a file path — §9.1 "
            f"loaders are dotted module paths (no extension, no separators)")
    module, separator, _attr = loader_path.rpartition(".")
    if not separator or not module:
        raise LoaderResolutionError(
            f"loader path {loader_path!r} has no dotted module segment — "
            f"expected '<module>.<entry>' (e.g. 'verify_workflow.cmd_status')")
    if not _is_identifier_path(module):
        raise LoaderResolutionError(
            f"loader path {loader_path!r} has a non-identifier module part "
            f"{module!r}")
    return module


def loader_attr(loader_path: str) -> str:
    """The entry (attribute) part of a dotted loader path."""
    module = loader_module(loader_path)
    attr = loader_path[len(module) + 1:]
    if not _LOADER_SEGMENT_RE.match(attr):
        raise LoaderResolutionError(
            f"loader path {loader_path!r} has a non-identifier entry "
            f"{attr!r}")
    return attr


def _ensure_whitelisted(loader_path: str) -> str:
    module = loader_module(loader_path)
    if module not in LOADER_WHITELIST:
        raise LoaderWhitelistViolation(
            f"loader module {module!r} (from {loader_path!r}) is not in the "
            f"controlled whitelist (§9.1) — declared modules are: "
            f"{', '.join(sorted(LOADER_WHITELIST))}")
    return module


def resolve_loader(loader_path: str) -> Callable:
    """Import the module a declared path names and return its callable entry.

    This is the *only* place the registry imports anything: malformed paths,
    out-of-whitelist modules, import failures and missing / non-callable
    entries all fail closed with an explicit message (never a guessed
    fallback).
    """
    module_name = _ensure_whitelisted(loader_path)
    attr = loader_attr(loader_path)
    try:
        if module_name == ENGINE_MODULE:
            from workflow_composition import ensure_installed
            from workflow_public_api import read_legacy_loader
            ensure_installed()
            module = None
        else:
            module = importlib.import_module(module_name)
    except Exception as exc:  # noqa: BLE001 — re-raised with full context
        raise LoaderResolutionError(
            f"whitelisted module {module_name!r} ({loader_path!r}) failed to "
            f"import: {type(exc).__name__}: {exc}") from exc
    try:
        target = read_legacy_loader(attr) if module is None else getattr(module, attr)
    except (ImportError, SyntaxError) as exc:
        raise LoaderResolutionError(
            f"whitelisted module {module_name!r} ({loader_path!r}) failed to "
            f"import: {type(exc).__name__}: {exc}") from exc
    except AttributeError as exc:
        raise LoaderResolutionError(
            f"module {module_name!r} does not define {attr!r} "
            f"(declared loader {loader_path!r}) — registration drift") from exc
    binding = None
    if module_name in ("host_loader_probes", "dsh_compat", "host_validation_cli") and attr.startswith("cmd_"):
        probes = sys.modules.get("host_loader_probes")
        if probes is not None:
            binding = probes.effective_command
    elif loader_path == "governance_fact_cli.cmd_gate_check":
        binding = getattr(module, "effective_gate_command", None)
    elif (module_name, attr) in (("workspace_checks", "check_untracked_files"),
                                 ("workspace_checks", "cmd_check_plugin_freshness")):
        workspace = sys.modules.get("workspace_checks")
        if workspace is not None:
            binding = workspace.effective_entry
    elif module_name == "checks.review_domain" and attr == "check_m5_compliance_with_record_scope":
        binding = module.effective_m5_entry
    try:
        if module_name == "release_validation_cli":
            effective = module.effective_command(attr, target)
        elif binding is not None:
            effective = binding(attr, target)
        else:
            effective = target
    except AttributeError as exc:
        legacy_path = f"{ENGINE_MODULE}.{attr}"
        raise LoaderResolutionError(
            f"module {ENGINE_MODULE!r} does not define {attr!r} "
            f"(declared loader {legacy_path!r}) — registration drift") from exc
    if effective is not target:
        target = effective
        loader_path = f"{ENGINE_MODULE}.{attr}"
    if not callable(target):
        raise LoaderResolutionError(
            f"{loader_path!r} resolves to {type(target).__name__}, not a "
            f"callable entry")
    return target


# ── command specs ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class CommandSpec:
    """One CLI entry and its callable import path."""

    key: CommandKey
    handler: str

    def __post_init__(self) -> None:
        if not isinstance(self.key, str) or not self.key.strip():
            raise RegistryError(
                f"CommandSpec.key must be a non-empty string, got {self.key!r}")
        if self.handler != self.handler.strip():
            raise RegistryError(
                f"CommandSpec({self.key!r}).handler has surrounding "
                f"whitespace: {self.handler!r}")
        _ensure_whitelisted(self.handler)


COMMAND_SPECS: Tuple[CommandSpec, ...] = tuple(
    CommandSpec(key=key, handler=handler) for key, handler in sorted(_COMMANDS)
)

_BY_KEY: Dict[str, CommandSpec] = {spec.key: spec for spec in COMMAND_SPECS}
if len(_BY_KEY) != len(COMMAND_SPECS):
    raise RegistryError("registry declares duplicate command keys")
_COMMAND_KEYS: Tuple[str, ...] = tuple(spec.key for spec in COMMAND_SPECS)


def command_keys() -> Tuple[CommandKey, ...]:
    """Every declared dispatch key, sorted (the declared CLI face)."""
    return _COMMAND_KEYS


def command_spec(key: CommandKey) -> CommandSpec:
    """Look up one command row. Unknown keys raise (fail-closed, §9.1)."""
    if not isinstance(key, str) or key not in _BY_KEY:
        raise UnknownCommandKey(
            f"command key {key!r} is not declared in the registry "
            f"({len(_COMMAND_KEYS)} keys, FEAT-020 frozen face) — undeclared "
            f"keys are refused rather than guessed (§9.1 controlled dispatch)")
    return _BY_KEY[key]


def handler_path(key: CommandKey) -> str:
    """The dotted handler path declared for one command key."""
    return command_spec(key).handler


def load_handler(key: CommandKey, *, parsed_args: bool = False) -> Callable:
    """Load one declared handler. The workflow CLI supplies a parsed Namespace."""
    path = command_spec(key).handler
    if parsed_args and path == "dsh_doctor.main":
        # Standalone DSH consumers pass argv and receive an exit code. The
        # workflow adapter accepts a Namespace and propagates refusals via SystemExit.
        path = "host_validation_cli.cmd_dsh_doctor"
    return resolve_loader(path)


def handler_alias_groups() -> Dict[str, Tuple[str, ...]]:
    """Entry name → the keys dispatching to it, for entries with >1 key."""
    grouped: Dict[str, List[str]] = {}
    for spec in COMMAND_SPECS:
        grouped.setdefault(loader_attr(spec.handler), []).append(spec.key)
    return {attr: tuple(sorted(keys)) for attr, keys in sorted(grouped.items())
            if len(keys) > 1}


# ── check specs ─────────────────────────────────────────────────────────────

_SEGMENT_RE = re.compile(r"^([0-9]+)([a-z]?)$")


def _segment_sort_key(segment: str) -> Tuple[int, str]:
    match = _SEGMENT_RE.match(segment)
    if match is None:
        return (10 ** 9, segment)
    return (int(match.group(1)), match.group(2))


def check_id_of(segment: str) -> CheckID:
    """Bare segment → stable CheckID (``28p`` → ``check-28p``).

    Only a bare segment form is accepted. Prefixing an arbitrary string would
    mint a "CheckID" no consumer could ever resolve (``""`` → ``check-``),
    which contradicts the module's own caliber — fail-closed, never guessed —
    and the form check ``segment_of`` already applies in the other direction.
    """
    if not isinstance(segment, str) or _SEGMENT_RE.match(segment) is None:
        raise UnknownCheckID(
            f"segment {segment!r} is not a bare segment form "
            f"(expected '<digits><optional lowercase letter>', e.g. '28p')")
    return CHECK_ID_PREFIX + segment


def segment_of(check_id: CheckID) -> str:
    """Stable CheckID → bare segment; unknown forms raise (fail-closed)."""
    if not isinstance(check_id, str) or not check_id.startswith(CHECK_ID_PREFIX):
        raise UnknownCheckID(
            f"check id {check_id!r} is not a stable CheckID "
            f"(expected '{CHECK_ID_PREFIX}<segment>', e.g. 'check-28p')")
    if check_id not in _BY_CHECK_ID:
        raise UnknownCheckID(
            f"check id {check_id!r} is not declared in the registry "
            f"({len(CHECK_SPECS)} segments, FEAT-020 frozen face)")
    return check_id[len(CHECK_ID_PREFIX):]


def _build_check_specs() -> Tuple[CheckSpec, ...]:
    """Join the segment → entry table with FEAT-025's declaration face.

    ``domain`` / ``input_deps`` / the quick policy are read from FEAT-025
    rather than copied (single source per fact); the join fails closed if the
    two tables ever disagree, which is the import-time half of R5.
    """
    declared = set(_segments.registry_ids())
    authored = {segment for segment, _ in _SEGMENT_LOADERS}
    if declared != authored:
        raise RegistryError(
            f"segment registry (FEAT-025) and the loader declaration "
            f"disagree — only in FEAT-025: {sorted(declared - authored)}; "
            f"only in the registry: {sorted(authored - declared)}")
    rows: List[CheckSpec] = []
    for segment, loader in sorted(_SEGMENT_LOADERS,
                                  key=lambda row: _segment_sort_key(row[0])):
        source = _segments.segment(segment)
        modes = tuple(mode for mode in CONTRACT_MODE_VOCABULARY
                      if mode in source.modes)
        if not modes:
            raise RegistryError(
                f"segment {segment!r} declares no contract-vocabulary mode "
                f"(FEAT-025 modes={tuple(source.modes)!r})")
        _ensure_whitelisted(loader)
        rows.append(CheckSpec(
            check_id=check_id_of(segment),
            domain=source.domain,
            loader=loader,
            input_deps=tuple(source.input_deps),
            severity_floor=(SEVERITY_FLOOR_ADVISORY
                            if segment in ADVISORY_SEGMENTS
                            else SEVERITY_FLOOR_BLOCKING),
            modes=modes,
        ))
    return tuple(rows)


CHECK_SPECS: Tuple[CheckSpec, ...] = _build_check_specs()

CHECK_SPEC_FIELDS: Tuple[str, ...] = tuple(
    spec_field.name for spec_field in dataclass_fields(CheckSpec))
"""Alias of the consumed ``contracts.CheckSpec`` field tuple (no redefinition)."""

_BY_CHECK_ID: Dict[str, CheckSpec] = {spec.check_id: spec for spec in CHECK_SPECS}
if len(_BY_CHECK_ID) != len(CHECK_SPECS):
    raise RegistryError("registry declares duplicate CheckIDs")
_SEGMENTS: Tuple[str, ...] = tuple(
    spec.check_id[len(CHECK_ID_PREFIX):] for spec in CHECK_SPECS)
_BY_SEGMENT: Dict[str, CheckSpec] = {
    spec.check_id[len(CHECK_ID_PREFIX):]: spec for spec in CHECK_SPECS}
_DECLARED_DOMAINS: Tuple[str, ...] = tuple(
    sorted({spec.domain for spec in CHECK_SPECS}))


def check_ids() -> Tuple[CheckID, ...]:
    """Every declared stable CheckID (the declared Check face)."""
    return tuple(spec.check_id for spec in CHECK_SPECS)


def segment_ids() -> Tuple[str, ...]:
    """Every declared bare segment id (FEAT-020 caliber)."""
    return _SEGMENTS


def declared_domains() -> Tuple[str, ...]:
    """Every domain the declared checks belong to."""
    return _DECLARED_DOMAINS


def check_spec(check_id: CheckID) -> CheckSpec:
    """Look up one CheckSpec; accepts ``check-28p`` or bare ``28p``."""
    if isinstance(check_id, str) and not check_id.startswith(CHECK_ID_PREFIX):
        if check_id in _BY_SEGMENT:
            return _BY_SEGMENT[check_id]
    if not isinstance(check_id, str) or check_id not in _BY_CHECK_ID:
        raise UnknownCheckID(
            f"check id {check_id!r} is not declared in the registry "
            f"({len(CHECK_SPECS)} segments, FEAT-020 frozen face)")
    return _BY_CHECK_ID[check_id]


def load_check(check_id: CheckID) -> Callable:
    """Import the module that hosts one check's entry (§9.1 按命令加载)."""
    return resolve_loader(check_spec(check_id).loader)


def legacy_engine_hosted() -> Tuple[CheckID, ...]:
    """CheckIDs still loaded from the monolith — the migration face (§3.3)."""
    return tuple(spec.check_id for spec in CHECK_SPECS
                 if loader_module(spec.loader) == ENGINE_MODULE)


def select_checks(mode: Optional[str] = None,
                  domain: Optional[str] = None) -> Tuple[CheckSpec, ...]:
    """Declared check subset for a mode and/or domain (the §9.3 seam).

    Returns *declarations* only: the selector matches tokens against the
    ``modes`` / ``domain`` fields the registry already carries — it neither
    derives policy nor inspects changed files (§9.3 places the selection
    policy in L4). Unknown tokens raise instead of silently selecting
    everything, so a typo can never widen a scan.
    """
    if mode is None and domain is None:
        raise RegistryError(
            "select_checks requires a mode and/or a domain token (§9.3)")
    selected = CHECK_SPECS
    if mode is not None:
        token = _require_mode_token(mode)
        if token.startswith(DOMAIN_MODE_PREFIX):
            name = token[len(DOMAIN_MODE_PREFIX):]
            selected = tuple(spec for spec in selected if spec.domain == name)
        else:
            selected = tuple(spec for spec in selected if token in spec.modes)
    if domain is not None:
        name = _require_domain_token(domain)
        selected = tuple(spec for spec in selected if spec.domain == name)
    return selected


def _require_mode_token(mode: str) -> str:
    if not isinstance(mode, str) or not mode.strip():
        raise RegistryError(
            f"selection mode must be a non-empty string, got {mode!r}")
    if mode.startswith(DOMAIN_MODE_PREFIX):
        name = mode[len(DOMAIN_MODE_PREFIX):]
        if name not in _DECLARED_DOMAINS:
            raise RegistryError(
                f"selection mode {mode!r} names an undeclared domain "
                f"{name!r} — declared domains: {', '.join(_DECLARED_DOMAINS)}")
        return mode
    if mode not in CONTRACT_MODE_VOCABULARY:
        raise RegistryError(
            f"selection mode {mode!r} is not a contract mode "
            f"({', '.join(CONTRACT_MODE_VOCABULARY)}, or "
            f"'{DOMAIN_MODE_PREFIX}<domain>')")
    return mode


def _require_domain_token(domain: str) -> str:
    if not isinstance(domain, str) or not domain.strip():
        raise RegistryError(
            f"selection domain must be a non-empty string, got {domain!r}")
    if domain not in _DECLARED_DOMAINS:
        raise RegistryError(
            f"selection domain {domain!r} is not declared — declared "
            f"domains: {', '.join(_DECLARED_DOMAINS)}")
    return domain


# ── L6 composition root prototype (per-command assembly) ────────────────────


@dataclass(frozen=True)
class Assembly:
    """One resolved command: the spec, its handler, and an optional subset.

    ``checks`` is empty unless a selection token was passed, because no
    command → check binding is declared anywhere yet (inventing one would be
    fabrication); the mode / domain selector is the honest seam available.
    """

    key: CommandKey
    command: CommandSpec = field(compare=False)
    handler: Callable = field(compare=False)
    checks: Tuple[CheckSpec, ...] = field(default=(), compare=False)


def assemble(key: CommandKey, mode: Optional[str] = None,
             domain: Optional[str] = None) -> Assembly:
    """Resolve one command's handler (and optional check subset) on demand.

    The L6 组合根雏形: only the selected command's module is imported, so a
    dispatch that lives outside the monolith never pays for loading it (§9.1).
    """
    spec = command_spec(key)
    handler = resolve_loader(spec.handler)
    checks = (select_checks(mode=mode, domain=domain)
              if mode is not None or domain is not None else ())
    return Assembly(key=spec.key, command=spec, handler=handler, checks=checks)


# ── R5 registration integrity ───────────────────────────────────────────────

LIVE_SOURCE = "live-engine"
INJECTED_SOURCE = "injected"
LIVE_PROVIDER = ("contract_matrix.generator.extract_cli_dispatch / "
                 "contract_matrix.generator.extract_check_segments (FEAT-020)")

CLI_KEYS_AXIS = "cli-keys"
SEGMENTS_AXIS = "segments"
"""Axis tokens naming which face an observation actually covers (F-2).

An axis absent from ``RegistrationReport.observed_axes`` was defaulted to the
registry's own declaration, so that half of the comparison is a
self-comparison rather than a measurement — the report has to say so.
"""


@dataclass(frozen=True)
class RegistrationReport:
    """Declared face vs observed face (§4.1 R5, both key and segment axes).

    ``missing_*`` = declared but not observed (registration drift);
    ``extra_*`` = observed but not declared (the declaration is stale).

    ``observed_axes`` names the faces that were actually *observed* (F-2). A
    face missing from it was defaulted to the registry's own declaration, so
    ``ok`` can be green with a face that was never measured; :meth:`lines`
    labels that axis ``unobserved`` instead of presenting it as a measurement.
    """

    source: str
    declared_keys: Tuple[str, ...]
    observed_keys: Tuple[str, ...]
    missing_keys: Tuple[str, ...]
    extra_keys: Tuple[str, ...]
    declared_segments: Tuple[str, ...]
    observed_segments: Tuple[str, ...]
    missing_segments: Tuple[str, ...]
    extra_segments: Tuple[str, ...]
    observed_axes: Tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        """Both axes agree — read :attr:`unobserved_axes` for their coverage."""
        return not (self.missing_keys or self.extra_keys
                    or self.missing_segments or self.extra_segments)

    @property
    def unobserved_axes(self) -> Tuple[str, ...]:
        """Declared axes whose face was defaulted, not measured (F-2).

        Computed rather than stored, so a report built without axis
        information never claims a measurement it cannot back.
        """
        return tuple(axis for axis in (CLI_KEYS_AXIS, SEGMENTS_AXIS)
                     if axis not in self.observed_axes)

    def lines(self) -> Tuple[str, ...]:
        """Human-readable verdict lines (never a silent pass)."""
        out = [f"R5 registration integrity [{self.source}]: "
               f"{'PASS' if self.ok else 'FAIL'}"]
        out.append(f"  cli keys: registry={len(self.declared_keys)} "
                   f"observed={len(self.observed_keys)} "
                   f"missing={list(self.missing_keys)} "
                   f"extra={list(self.extra_keys)}"
                   f"{self._unobserved_note(CLI_KEYS_AXIS)}")
        out.append(f"  segments: registry={len(self.declared_segments)} "
                   f"observed={len(self.observed_segments)} "
                   f"missing={list(self.missing_segments)} "
                   f"extra={list(self.extra_segments)}"
                   f"{self._unobserved_note(SEGMENTS_AXIS)}")
        if self.missing_keys or self.missing_segments:
            out.append("  [FAIL] declared entries missing from the observed "
                       "face — registration drift")
        if self.extra_keys or self.extra_segments:
            out.append("  [FAIL] observed entries missing from the registry — "
                       "the declaration is stale")
        return tuple(out)

    def _unobserved_note(self, axis: str) -> str:
        """A defaulted face is labelled as such — never read as measured."""
        if axis in self.observed_axes:
            return ""
        return (f"  [unobserved] {axis}: face defaulted to the registry's own "
                f"declaration — a self-comparison, not a measurement")


def _live_faces() -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """Observe the live engine faces through FEAT-020's own extractors.

    The import is deliberately deferred: importing the extractor package
    pulls the engine, which must never happen at registry load (§9.1).
    """
    try:
        from contract_matrix import generator as extractors
    except Exception as exc:  # noqa: BLE001 — re-raised with full context
        raise RegistryError(
            f"live face provider {LIVE_PROVIDER} is unavailable: "
            f"{type(exc).__name__}: {exc} — pass observed faces explicitly") \
            from exc
    dispatch = extractors.extract_cli_dispatch()
    segments = extractors.extract_check_segments()
    return tuple(dispatch["keys"]), tuple(segments["ids"])


def _diff(expected, actual) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    return (tuple(sorted(set(expected) - set(actual))),
            tuple(sorted(set(actual) - set(expected))))


def verify_registration(
    observed_cli_keys: Optional[Tuple[str, ...]] = None,
    observed_segment_ids: Optional[Tuple[str, ...]] = None,
    source: Optional[str] = None,
) -> RegistrationReport:
    """R5: the declared faces must equal the observed faces.

    With no arguments the live engine is observed through the FEAT-020
    extractors; passing either face injects an observation (the frozen
    snapshot, or a synthetic negative-control projection) and the other face
    defaults to the registry's own declaration so a single-axis comparison
    stays meaningful — that defaulted axis is *labelled* unobserved in the
    report (:attr:`RegistrationReport.observed_axes`), never presented as a
    measurement.

    ``source`` is provenance, so it can only agree with the branch actually
    taken, never assert over it (F-1): the live branch reports
    :data:`LIVE_SOURCE` and refuses any other label, and an injected
    observation may not claim :data:`LIVE_SOURCE` (it defaults to
    :data:`INJECTED_SOURCE`, or keeps a caller-supplied fixture label such as
    ``frozen-snapshot``).
    """
    if observed_cli_keys is None and observed_segment_ids is None:
        if source is not None and source != LIVE_SOURCE:
            raise RegistryError(
                f"source {source!r} contradicts the face actually observed: "
                f"with no injected face the live engine is observed, so the "
                f"only honest provenance is {LIVE_SOURCE!r} — provenance is "
                f"derived from the observation, never asserted")
        observed_axes = (CLI_KEYS_AXIS, SEGMENTS_AXIS)
        observed_cli_keys, observed_segment_ids = _live_faces()
        source = LIVE_SOURCE
    else:
        if source == LIVE_SOURCE:
            raise RegistryError(
                f"source {LIVE_SOURCE!r} contradicts the face actually "
                f"observed: injected faces are not the live engine — pass "
                f"{INJECTED_SOURCE!r} or a fixture-specific label")
        observed_axes = tuple(
            axis for axis, face in ((CLI_KEYS_AXIS, observed_cli_keys),
                                    (SEGMENTS_AXIS, observed_segment_ids))
            if face is not None)
        if observed_cli_keys is None:
            observed_cli_keys = _COMMAND_KEYS
        if observed_segment_ids is None:
            observed_segment_ids = _SEGMENTS
        source = source or INJECTED_SOURCE
    missing_keys, extra_keys = _diff(_COMMAND_KEYS, observed_cli_keys)
    missing_segments, extra_segments = _diff(_SEGMENTS, observed_segment_ids)
    return RegistrationReport(
        source=source,
        declared_keys=_COMMAND_KEYS,
        observed_keys=tuple(observed_cli_keys),
        missing_keys=missing_keys,
        extra_keys=extra_keys,
        declared_segments=_SEGMENTS,
        observed_segments=tuple(observed_segment_ids),
        missing_segments=missing_segments,
        extra_segments=extra_segments,
        observed_axes=observed_axes,
    )
