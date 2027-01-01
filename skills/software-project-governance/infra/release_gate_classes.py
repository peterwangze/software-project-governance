"""FIX-709 — release gate class registry (design 1.1/1.2).

The ONE place that says which class every governance check and every
release-readiness face belongs to:

  A — content of the release itself: blocks the release as today;
  B — task-scoped: blocks only for the release's own tasks (a release-gate
      run narrows these via ``release_scope.narrow`` and counts only
      failure-level findings);
  C — report only: printed, never counted in the issue total.

Why a machine-readable registry (registered exception under DEC-606 (2) /
DEC-594 (4); see section 7.4 of the analysis document): without it the same
76 + face decisions would
be scattered across four ``health_*_sections`` modules and
``release_readiness``, and no machine check could tell whether a behaviour
change stayed inside its class.  Both lookups are fail-closed (``KeyError``
on an unknown id): a newly added check or face must be classified here
before it can pass through a release gate.

Sources: the B4/B6 inventories (``inventory-release-gate*.md``,
``inventory-checks-2.md``) and analysis 4.2/4.3; ``28l`` is A by design 1.3
(its verdict compares package-internal text/structure, not the local
machine's capability).  28w stays class A; its two time conditions — K-7's
TTL and K-13's baseline TTL — are report-only inside the scoped release run
(``redo-gates design (FIX-709) section 5, the 28w K-7 bullet``; addendum G-5
for K-13's validity) — arm-level exceptions, not class changes.
"""

CHECK_CLASSES: dict[str, str] = {
    # ── A: the release's own content (27) ───────────────────────────────
    "10": "A",    # M5 AskUserQuestion compliance (source scan)
    "11": "A",    # manifest consistency
    "12": "A",    # cross-reference checking
    "18": "A",    # fact grounding
    "18b": "A",   # structured evidence
    "18h": "A",   # deterministic scaffolds
    "24": "A",    # version consistency
    "28": "A",    # governance review fallback policy
    "28b": "A",   # projection sync guard
    "28c": "A",   # hot fact-source consistency
    "28d": "A",   # runtime readiness matrix
    "28e": "A",   # first-session measurement
    "28f": "A",   # governance pack registry
    "28g": "A",   # governance context discovery
    "28h": "A",   # README pack guidance
    "28i": "A",   # governance pack status boundary
    "28j": "A",   # capability context
    "28k": "A",   # capability registry
    "28l": "A",   # host capability context (design 1.3)
    "28n": "A",   # mainstream agent loading
    "28o": "A",   # architecture health
    "28u": "A",   # DSH preset session smoke
    "28v": "A",   # DSH preset schema compatibility
    "28w": "A",   # DSH dependency boundary
    "30b": "A",   # loop wiring call sites
    "33": "A",    # injection contract
    "37": "A",    # release work-unit evidence
    # ── B: task-scoped (25) ─────────────────────────────────────────────
    "1": "B",     # evidence completeness
    "3": "B",     # gate consistency
    "4": "B",     # evidence quality
    "5": "B",     # protocol compliance (M8 external)
    "13": "B",    # sequential ids
    "14": "B",    # structural validity
    "16": "B",    # goal alignment
    "17": "B",    # user impact
    "18c": "B",   # AI execution packets
    "18d": "B",   # product success contracts
    "18e": "B",   # executable acceptance contracts
    "18f": "B",   # quality budget
    "18g": "B",   # vertical slice delivery packets
    "18i": "B",   # user interruption policy
    "19": "B",    # agent team review
    "20": "B",    # agent activation (analyst/architect)
    "21": "B",    # review debt / spawn gap
    "22": "B",    # review coverage
    "25": "B",    # untracked files (entry surfaces only)
    "30": "B",    # review closure state machine
    "30c": "B",   # review machine provenance
    "32": "B",    # change-control triage
    "34": "B",    # completion recommendation
    "36": "B",    # risk mitigation closure
    "44": "B",    # citation origin (FEAT-152 / D6: 0.104.0 D2 WARN-only -> 0.105.0 FAIL, design §7.5)
    "45": "B",    # external evidence body existence & fingerprint (FEAT-148 / D11a)
    # ── C: report only (21) ─────────────────────────────────────────────
    "2": "C",     # risk staleness
    "2b": "C",    # decision premise
    "6": "C",     # tier audit completeness
    "7": "C",     # commit-task traceability
    "8": "C",     # risk escalation deadline
    "9": "C",     # task deadline enforcement
    "15": "C",    # commit scope verification
    "23": "C",    # profile consistency
    "26": "C",    # agent lock consistency
    "27": "C",    # archive integrity
    "28p": "C",   # duplicate code
    "28q": "C",   # technical debt
    "28r": "C",   # complexity
    "28s": "C",   # governance data size
    "28t": "C",   # README claim -> evidence levels
    "29": "C",    # M5 runtime triggers
    "35": "C",    # snapshot freshness
    "38": "C",    # CI evidence
    "39": "C",    # R1 completion gate
    "41": "C",    # priority inversion guard
    "42": "C",    # discovery closure rate
    "43": "C",    # question channel
    # FEAT-154 (0.105.0 D8): closeout consistency — class C deliberately:
    # daily full check-governance counts its FAIL (blocks closeout / next
    # version start), while an active release-gate scope zeroes class C
    # (does NOT block release sign-off).
    "46": "C",    # closeout consistency
}

#: Faces judged by ``check_release_readiness`` (design 6.1/6.7).  Keys are
#: the ``details`` keys the aggregation actually writes; the design counts
#: faces coarser (A 11 / C 2), e.g. 版本一致性 + 包状态 is one face here split
#: into two detail keys and 交付验收 is ``release_loop`` +
#: ``delivery_acceptance``.  ``governance_exceptions`` is a disclosure block
#: and is deliberately NOT registered (it never enters ``issues``);
#: ``release_warnings`` is a list, not a face.
FACE_CLASSES: dict[str, str] = {
    # A: released content derives the verdict as today.
    "release_replay": "A",
    "version_consistency": "A",
    "governance_pack_status": "A",
    "provenance_release_gate": "A",
    "sd_integrity": "A",
    "agent_adapters": "A",
    "projection_sync": "A",
    "cross_references": "A",
    "release_docs": "A",
    "release_lineage": "A",
    "release_loop": "A",
    "delivery_acceptance": "A",
    "one_dot_zero_blockers": "A",
    "execution_gates": "A",
    "dsh_upgrade_regression": "A",
    "changelog": "A",
    # C: report-only faces (design 6.1/6.7).
    "archive_integrity": "C",
    "decision_projection": "C",
    "project_ci_evidence": "C",
}


def class_of_check(check_id: str) -> str:
    """Class of one governance check id; ``KeyError`` when unregistered."""
    return CHECK_CLASSES[check_id]


def class_of_face(key: str) -> str:
    """Class of one release-readiness ``details`` face; ``KeyError`` when unregistered."""
    return FACE_CLASSES[key]
