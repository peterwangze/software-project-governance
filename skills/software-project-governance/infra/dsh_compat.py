"""DSH preset composition ↔ INSTALLED harness schema compatibility guard.

Why this module exists
----------------------
A ``dsh`` upgrade silently invalidated one row of the shipped ``governance``
preset: the row carried the config key ``text`` while the upgraded
``@deepseek-ai/dsh-persona`` declares ``prefix: z.string().required()``. The
loader rejected the whole preset mount (``invalid config: $.prefix missing
required value``) and users could not start a session. Nothing in CI and
nothing in ``verify_workflow.py`` caught it, because every existing guard
either reads our own files or boots an isolated session — none of them
compares a composition row against the *installed* dsh's real schemas.

What it does (the loader's own code and decision rules, not a re-implementation)
--------------------------------------------------------------------------------
For every preset composition in the package it replays what the loader does,
using the loader's own code taken from the installed dsh:

1. parse the YAML with the loader's own dialect — ``entryListSchema`` from
   ``@deepseek-ai/cordis-plugin-include`` (js-yaml ``JSON_SCHEMA`` extended
   with a ``tag:yaml.org,2002:js`` scalar type producing ``{__jsExpr}``);
2. interpolate ``!!js`` nodes with the loader's own ``evaluate(ctx, expr)``
   (``new Function('ctx','expr','with (ctx) { return eval(expr) }')``) and a
   scope carrying ``baseUrl`` (the composition's own directory URL) plus
   ``process``/``console``;
3. decide who starts, as ``Entry._disabled`` / ``Entry.disabledOf`` do: a
   ``!!js`` node is evaluated (and may throw — the loader calls it unguarded),
   anything else is truthiness; a group row itself is always enabled, **but a
   group's own ``disabled`` is inherited by its children** through the loader's
   owning-parent walk, so those children are reported as not started rather
   than validated;
4. for every row that does start, resolve the row's module the way the loader
   and ``dsh-agent-presets`` resolve it (relative → beside the composition,
   bare package → from the resolved plugin plane, ``cordis:`` → loader
   builtin), import it, and run the *resolved cordis's own*
   ``resolveConfig({Config}, config)`` — the exact call that produces the
   boot-time rejection. A throw IS the finding;
5. recurse into ``group`` rows through their ``config`` list.

No schema is copied or re-declared here. The oracle is whatever ``Config``
schema the resolved package exports, so the guard cannot drift from the plugin
set it validates against — that drift is precisely the defect class it exists
to catch. Known and deliberate divergences from upstream's *reader* helpers
(never from the loader): the group test is truthiness, matching the loader,
where ``dsh-agent-presets`` ``flattenRows`` uses ``=== true``; and a row whose
module cannot be resolved is a finding here, as dsh's own roster health check
also reports it.

Isolation and access boundaries (M7.7 (a) precedent, FEAT-015/016)
------------------------------------------------------------------
* The guard is **read-only static analysis over repo files plus module imports
  from the resolved plugin plane**. An isolated check takes its profile
  directory from the assigning caller. Ordinary host checks can deliberately
  select the configured profile with ``--use-host-profile`` or an explicit
  environment mapping. Both read ``$DSH_HOME/profiles`` to resolve the plugin
  set dsh would load. An explicit install, or a named composition checked
  against the CLI on PATH, can use package schemas without reading either
  inherited profile directory. No default user profile is inferred. The guard writes
  nothing to ``$DSH_HOME``, and the probe subprocess runs with ``DSH_HOME``
  redirected to a freshly created empty temp directory which is deleted
  afterwards.
* The isolated-home **witness is exactly that**: an entry count of the temp
  directory this run created (empty by construction), reported as
  ``home_writes``. It proves zero writes to that isolated home. It is NOT a
  global no-write proof — it cannot observe a write made anywhere else (a
  plugin's own ``os.homedir()`` write would land outside it), and
  ``USERPROFILE``/``HOME`` are not redirected.
* Module import executes only each package's own top-level evaluation — the
  same code ``dsh`` evaluates when it mounts the row. ``apply`` is never
  called, no ``Context``/``Fiber`` is constructed, and no plugin lifecycle
  runs.

Verdicts (repo optional-tooling policy)
---------------------------------------
``PASS``   at least one enabled row was validated against the resolved
           schemas, **and** every enabled row that could not be validated is
           disclosed (the ``coverage`` block, plus one ``[NOT_RUN]`` line per
           unverified row).
``FAIL``   a row's config was rejected (row id + module + the schema's exact
           message), a row's module could not be resolved, a ``!!js``
           expression threw, or a composition is not a valid entry list.
``NOT_RUN`` no node and/or no resolvable plugin set (with the reason), nothing
           could be verified, **or enabled rows exist but not one of them was
           compared against a schema** (``rows_checked == 0`` — e.g. every
           enabled row's module exports no ``Config``). ``NOT_RUN`` never counts
           as a gate issue — it discloses an unverified fact instead of
           inventing a green one. The second clause is the invariant behind
           ``coverage``: zero validated rows can never render as ``PASS``.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Iterable, Optional, Sequence

# ``python -I`` does not put the script directory on sys.path; re-add it before
# the first local import so direct invocation starts (FIX-556).
_INFRA_DIR = os.path.dirname(os.path.abspath(__file__))
if _INFRA_DIR not in sys.path:
    sys.path.insert(0, _INFRA_DIR)

# FEAT-113 S2 (design §9.1/§10.2): the bounded walk's traversal moved to
# `dsh_walk` — the same loop, behind injectable `fs`/`clock`/budget seams.
# These three names are re-exported so every existing reader keeps working
# unchanged (`dsh_compat.ScanBudget`, `except CompositionScanOverflow`,
# `mock.patch.object(dsh_compat, "DEFAULT_SCAN_BUDGET", ...)`) — and so this
# module's `discover_compositions` resolves its default budget from ITS OWN
# namespace, which is what makes patching it here still steer the walk. The
# single source of all three definitions is `dsh_walk`.
import dsh_walk  # noqa: E402
from dsh_walk import DEFAULT_SCAN_BUDGET, CompositionScanOverflow, ScanBudget  # noqa: E402,F401

__all__ = [
    "CHECK_SECTION_TITLE",
    "COMPOSITION_FILENAMES",
    "COMPOSITION_GLOBS",
    "CompositionScanOverflow",
    "DEFAULT_SCAN_BUDGET",
    "INSTALL_DIR_ENV",
    "NODE_MODULES_ENV",
    "ORACLE_PACKAGES",
    "PROBE_SCRIPT",
    "ScanBudget",
    "UNVERIFIED_KINDS",
    "VERDICT_FAIL",
    "VERDICT_NOT_RUN",
    "VERDICT_PASS",
    "check_dsh_preset_compat",
    "discover_compositions",
    "emit_check_section",
    "locate_dsh_install",
    "main",
    "run_cli",
]

def _protocol_line(report: dict) -> str:
    """One line naming the delivery face the report validated (FEAT-102)."""
    protocol = report.get("protocol") or "unknown"
    if protocol == "native":
        return ("native declarations — the preset is derived at boot; the "
                "composition template is validated for legacy hosts only")
    if protocol == "legacy":
        return "legacy user-root directory — no agent-presets registry package installed"
    return "unknown — delivery face could not be determined"

# ── verdict + diagnostic vocabulary ─────────────────────────────────────────
VERDICT_PASS = "PASS"
VERDICT_FAIL = "FAIL"
VERDICT_NOT_RUN = "NOT_RUN"

#: Row diagnostics that are findings (they gate).
FINDING_KINDS = (
    "CONFIG_INVALID",
    "MODULE_UNRESOLVED",
    "IMPORT_ERROR",
    "CONFIG_EXPR_ERROR",
    "DISABLED_EXPR_ERROR",
    "ROW_SHAPE",
    # G-02 / FIX-311 (design §4.4.2 G02-b). A group row's `name` was never
    # resolved: the walk recursed straight past it, so every name form — the
    # real builtin, a `cordis:` typo, a plain package name — read exactly the
    # same (AUDIT-153 §5 G-02). Measured fact: only `cordis:group` is a builtin
    # group (`host.row_contract.builtin_group_name`); any other name is
    # unverifiable, and "cannot verify" is a finding here, not a shrug.
    "GROUP_NAME_UNRESOLVED",
)

#: Row diagnostics that mean "an **enabled** row's config was NOT verified by
#: any schema". They are **not** findings — the row may be perfectly valid —
#: but they must never be counted as validated either (design §4.4.1 G01-c /
#: §4.3 L3).
#:
#: The PASS branch of the render layer decides what to put on screen from this
#: set instead of from a substring of a message ("NOT verified"): that string
#: coupling is why five ``NO_SCHEMA`` rows could be unverified and invisible at
#: the same time (AUDIT-153 G-01④).
#:
#: * ``NO_SCHEMA`` — the module exports no ``Config``, so nothing to validate
#:   the row's config against. The message asserts nothing about what the
#:   loader then does with it (that behaviour is a separate, unverified fact).
#: * ``BUILTIN`` — a ``cordis:`` loader builtin: no module to import, hence no
#:   schema to apply. This covers a **leaf** builtin row. The ``BUILTIN`` record
#:   of a **group** row is the same kind for the same reason, but it is tagged
#:   ``builtin: "group"`` and is routed to ``[INFO]`` by :func:`_classify_row`
#:   instead: a group is structure, it carries a child count rather than a config,
#:   and there is no config whose verification could be missing (G-02).
#: * ``DISABLED_INHERITED_UNKNOWN`` — a child whose ancestor group carries a
#:   `disabled` expression that THREW. The loader's ancestor walk
#:   (`Entry._disabled`'s `while (entry) { if (this.disabledOf(entry.options))
#:   return true; … }`) evaluates that expression unguarded, so the mount is
#:   rejected — a real finding (G03-b) — and at the same time not one of this
#:   group's children can be known to start. They are counted here, not as
#:   inherited-disabled: "we know it never starts" and "we could not find out"
#:   are different facts and must not share a counter.
#:
#: ``DISABLED_INHERITED`` is deliberately **absent**: such a row never starts
#: (its ancestor is disabled), so the probe does not count it in
#: ``entry.enabled`` either (`inherited_disabled` is its own counter, read from
#: `Entry._disabled`'s ancestor walk). Counting it here would put a row into
#: the trust surface that is not part of the enabled denominator, and the PASS
#: sentence would then contradict itself ("verified 1 of 1 … 1 enabled row(s)
#: NOT verified", F-01). Not started is not "we failed to check it" — and it
#: stays visible: the row keeps its `details` line and every surface reports
#: the `inherited-disabled rows:` count (plus the F4 "would mount nothing"
#: disclosure when nothing else is enabled).
UNVERIFIED_KINDS = (
    "NO_SCHEMA",
    "BUILTIN",
    "DISABLED_INHERITED_UNKNOWN",
)

#: Row diagnostics that are neither verified nor unverified nor failing: the
#: probe knows the row never started, so it is outside the trust surface and is
#: disclosed as `[INFO]`.
#:
#: **This set is a whitelist, not a residual bucket** (FIX-311 / F-R1-03). The
#: render layer used to select `[INFO]` lines by elimination
#: (`kind ∉ FINDING_KINDS ∪ UNVERIFIED_KINDS ∧ kind ≠ "PASS"`), so any kind a
#: future probe added landed in `[INFO]` silently — the v0.81.0 audit's G-18:
#: the classification table IS the trust-surface claim, and nothing guarded it.
#: A kind reaches `[INFO]` now only by being named here, and a kind named
#: nowhere is a finding (`_classify_row_kind`) — fail-loud, never a quiet bucket.
INFO_KINDS = (
    "DISABLED_INHERITED",
)

#: The one kind that means "a schema was applied and the config was accepted".
PASS_KIND = "PASS"

#: The four row outcomes, in the order the design names them (§4.4.2 G-18:
#: "each kind belongs to exactly one of {FINDING, UNVERIFIED, DISCLOSURE}").
#: `_classify_row_kind` has no fallthrough that returns a real category: an
#: undeclared kind answers `"unknown"`, which is what makes the classification
#: self-check (`_assert_kind_tables`) able to catch a future kind instead of
#: filing it.
CATEGORY_FINDING = "finding"
CATEGORY_UNVERIFIED = "unverified"
CATEGORY_INFO = "info"
CATEGORY_PASS = "pass"
CATEGORY_UNKNOWN = "unknown"

_KNOWN_KIND_CATEGORIES = {
    **{kind: CATEGORY_FINDING for kind in FINDING_KINDS},
    **{kind: CATEGORY_UNVERIFIED for kind in UNVERIFIED_KINDS},
    **{kind: CATEGORY_INFO for kind in INFO_KINDS},
    PASS_KIND: CATEGORY_PASS,
}


def _is_group_record(row: dict) -> bool:
    """Is this row record the GROUP itself (G-02), not a plugin row?

    A group row is recorded as the ``BUILTIN`` kind because it *is* a builtin
    (`cordis:group`, no module to import, no schema to apply), tagged with
    ``builtin: "group"`` per design §4.4.2 G02-a.
    """
    return row.get("kind") == "BUILTIN" and row.get("builtin") == "group"


def _classify_row_kind(kind: Optional[str]) -> str:
    """The declared category of one row diagnostic kind (single source).

    Every consumer that has to tell a finding from a disclosure asks HERE, so
    the verdict, the on-screen disclosure and the `[INFO]` face cannot drift
    apart, and a kind that is in no declared table answers `CATEGORY_UNKNOWN` —
    which callers turn into a finding rather than a silent `[INFO]` line.
    """
    return _KNOWN_KIND_CATEGORIES.get(kind, CATEGORY_UNKNOWN)


def _classify_row(row: dict) -> str:
    """The category of one row RECORD — `_classify_row_kind` plus the two facts
    that are decided by the record rather than by its kind.

    Both exceptions move a row OUT of the trust surface, so they are named
    explicitly instead of being inherited from the kind:

    * a **group record** (`_is_group_record`) is structural. It was invisible
      before G-02 and it carries a child count, not a config — there is no
      config whose verification could be missing, so it is `[INFO]`, not a
      `[NOT_RUN]` disclosure, and it does not enter the `unverified_reasons`
      histogram (which stays "enabled rows whose CONFIG was not verified").
    * a row with NO `kind` at all is a malformed record, not a disclosure:
      like an undeclared kind it answers `CATEGORY_UNKNOWN` and becomes a
      finding (FIX-323 / F-02 — it used to answer `CATEGORY_INFO` here, which
      quietly parked the record on the `[INFO]` face and let it bypass the
      whitelist this module is).
    """
    if _is_group_record(row):
        return CATEGORY_INFO
    return _classify_row_kind(row.get("kind"))


def _assert_kind_tables() -> None:
    """G-18 classification self-check over the guard's OWN kind tables.

    The tables above are a claim about the trust surface ("these kinds are
    findings, these are disclosures, these are informational"). This asserts the
    claim is well-formed: the four tables are pairwise disjoint, their keys are
    non-empty strings, and each one round-trips through
    :func:`_classify_row_kind` back to its own category. A kind that has been
    dropped into two tables — or misspelled in one — fails here instead of
    silently changing a verdict.
    """
    problems = []
    seen = {}
    for category, kinds in ((CATEGORY_FINDING, FINDING_KINDS),
                            (CATEGORY_UNVERIFIED, UNVERIFIED_KINDS),
                            (CATEGORY_INFO, INFO_KINDS),
                            (CATEGORY_PASS, (PASS_KIND,))):
        for kind in kinds:
            if not isinstance(kind, str) or not kind:
                problems.append(f"{category} declares a non-string/empty kind: {kind!r}")
                continue
            if kind in seen:
                problems.append(
                    f"{kind!r} is declared in both {seen[kind]} and {category}")
                continue
            seen[kind] = category
            resolved = _classify_row_kind(kind)
            if resolved != category:
                problems.append(
                    f"{kind!r} declares {category} but classifies as {resolved!r}")
    if problems:
        raise ValueError(
            "dsh_compat row-kind classification is not exhaustive/disjoint "
            "(G-18): " + "; ".join(problems))


_assert_kind_tables()


def _assert_report_kinds_declared(report: dict) -> None:
    """G-18 self-check over a REPORT: every row kind it carries is declared.

    The table check above guards the vocabulary; this guards the observation. A
    probe row whose kind is in no table is a fact this module cannot place in the
    trust surface, so it must be reported — the alternative is the residual
    bucket this slice removed (F-R1-03), where the row printed as `[INFO]` and
    changed no verdict. Raises ``ValueError`` naming every offending kind.
    """
    undeclared = sorted({
        row.get("kind")
        for entry in report.get("compositions") or ()
        for row in entry.get("rows") or ()
        if _classify_row(row) == CATEGORY_UNKNOWN})
    if undeclared:
        raise ValueError(
            "row kind(s) in no declared table (G-18 fail-loud — add each to "
            "FINDING_KINDS, UNVERIFIED_KINDS, INFO_KINDS or PASS_KIND): "
            + ", ".join(repr(kind) for kind in undeclared))

# ── the dsh host-dependency contract (single source of the host facts) ─────
# Design §2.5 C-3: every host literal this guard used to inline — the install
# scope / cli package / anchor, the two environment overrides, the profiles
# directory name, the `DSH_HOME` variable it reads, the composition file name and
# its globs, and the oracle packages with the symbols this guard calls them
# through — is declared in `adapters/dsh/host-contract.json`.
#
# The declared symbols are read from the contract at import (see
# `_declared`/the binding block below), so this module holds no copy of a host
# value. A contract that is missing, unreadable, malformed or of an unknown
# schema makes that read raise and the module fail to import its facts;
# `check_dsh_preset_compat()` maps the same failure to `NOT_RUN` (unreadable) or
# `FAIL` (malformed) per §2.5.1 instead of validating against an inlined copy.
#
# `PROBE_SCRIPT` likewise carries no package name and no symbol name of its own:
# both are injected into the probe request (see `_probe_request`).
#
# The oracle packages are the ones whose OWN code decides a row's fate, imported
# from the resolved plane, never re-implemented:
#   * `cordis-plugin-include` — the `!!js` YAML dialect (its entry-list schema)
#   * `cordis-plugin-loader`  — the `!!js` evaluate / isJsExpr pair
#   * `cordis`                — `resolveConfig`, the call that throws
#   * `js-yaml`               — the parser those schemas are loaded with
# Their versions are reported next to every verdict, because "which plugin set
# did this validate against" is part of the answer.
#
# A preset directory is a directory holding the declared composition file
# (`COMPOSITION_FILE` in the presets package); the shipped render source — the
# token template the two renderers substitute — must satisfy the same row
# contract as a mounted preset. FIX-310: the template now lives with the preset
# payload it renders; the composition globs are depth-agnostic.
#
# The declared symbols below are the *source* names of the facts; their values
# are read from the contract lazily (see `__getattr__` after `_declared`), so a
# contract defect surfaces as a verdict instead of an import-time traceback.
_DECLARED_BINDING = {
    "INSTALL_DIR_ENV": "host.install.env_overrides.install_dir",
    "NODE_MODULES_ENV": "host.install.env_overrides.node_modules",
    "DSH_SCOPE": "host.install.scope",
    "DSH_PACKAGE": "host.install.cli_package",
    "INSTALL_ANCHOR_REL": "host.install.anchor_rel",
    "ORACLE_PACKAGES": "host.apis",
    "DSH_HOME_ENV": "host.env.home_var",
    "PROFILES_DIR_NAME": "host.install.profiles_dir_name",
    "COMPOSITION_FILENAMES": "host.home.composition_file",
    "COMPOSITION_GLOBS": "host.home.composition_globs",
    "COMPAT_SECTION_TITLE": "own.checks.compat_section_title",
    # G-02 / G-03 (FIX-311): the group row's semantics are host facts, so they
    # come from the contract like every other host fact rather than from a
    # literal here. `builtin_group_name` is the only measured legal group name
    # (G02-b); the two flags are the loader's own rules that the walk reproduces
    # (`group_self_disabled_shortcircuit` = `Entry._disabled` line 1,
    # `ancestor_disabled_inherited` = its `while (entry)` walk).
    "BUILTIN_GROUP_NAME": "host.row_contract.builtin_group_name",
    "GROUP_DISABLED_SHORT_CIRCUIT": "host.row_contract.group_self_disabled_shortcircuit",
    "GROUP_ANCESTOR_INHERITED": "host.row_contract.ancestor_disabled_inherited",
    # FEAT-102: the host package whose presence is the native delivery
    # capability. Declared in the contract (`own.native.registry_row_name`)
    # because the name is a host fact, not ours.
    "REGISTRY_PACKAGE": "own.native.registry_row_name",
    # FEAT-113 S0 (contract v2, design §8.2.1/§10): the v2 facts the slices
    # read, through the same lazy mechanism (a contract defect surfaces as the
    # §2.5.1 verdict, never an import-time traceback); each pinned end-to-end
    # by `ContractV2DeclaredBindingTests`. S0 declared the four facts with no
    # reader switched; S2 adds the two remaining discovery leaves its default
    # scan face consumes (`host.home.discovery` is wired in S2 — the overlay
    # fragment (S4), base-preset patch (S4/S5) and loader ctx stub face (S3)
    # arrive with their slices, which will add the `_FACT_ALIASES` they need
    # then).
    "OVERLAY_PATH": "own.overlay.path",
    "BASE_PRESET_PATCH_REL": "own.native.base_preset.patch_rel",
    "LOADER_CTX_MEMBERS": "host.apis.loader_ctx.members",
    "DISCOVERY_ROOTS": "host.home.discovery.roots",
    # FEAT-113 S2: the default scan face (design §5.2) — excluded fragment
    # names and the walk ceilings come from the contract, never a local copy.
    "DISCOVERY_EXCLUDE_NAMES": "host.home.discovery.exclude_names",
    "DISCOVERY_BOUNDS": "host.home.discovery.bounds",
}

#: The structural (non-package) sub-key of `host.apis`, derived from the
#: loader-ctx binding's contract path (`host.apis.loader_ctx.members` →
#: `loader_ctx`) rather than restated as a literal. Contract v2 (FEAT-113
#: §8.2.1) declares the loader ctx stub face *inside* `host.apis`; the oracle
#: facts are still exactly the package → `exports` entries, so the two
#: `host.apis` readers (`ORACLE_PACKAGES`, `oracle_api_symbols`) skip this one
#: sub-key. No package fact changes: the probe request, the symbol map and the
#: verdicts keep their pre-v2 shape for the four oracle packages.
_APIS_STRUCTURAL_KEYS = frozenset({
    _DECLARED_BINDING["LOADER_CTX_MEMBERS"].split(".")[-2],
})

#: Sequence-shaped bindings: the contract field is a JSON array.
_SEQUENCE_FACTS = frozenset({"INSTALL_ANCHOR_REL", "COMPOSITION_GLOBS"})
#: Single-value bindings wrapped into the one-element tuple the guard uses.
_WRAPPED_FACTS = frozenset({"COMPOSITION_FILENAMES"})

_declared_cache: dict = {}

#: Short internal aliases for the declared symbols this module's own code reads.
#: In-module call sites use `_fact("<alias>")` because a bare global lookup does
#: **not** consult the module-level `__getattr__` below — only attribute access
#: does. Binding them eagerly at import would make any contract defect abort the
#: import, which is exactly the F-02 defect: the §2.5.1 three-state verdict
#: (`NOT_RUN` / `FAIL`) must stay reachable, and it is the *verdict* that reports
#: a bad contract. No inlined fallback is introduced: `_fact()` raises.
_FACT_ALIASES = {
    "_install_dir_env": "INSTALL_DIR_ENV",
    "_node_modules_env": "NODE_MODULES_ENV",
    "_scope": "DSH_SCOPE",
    "_cli_package": "DSH_PACKAGE",
    "_install_anchor_rel": "INSTALL_ANCHOR_REL",
    "_oracle_packages": "ORACLE_PACKAGES",
    "_home_env": "DSH_HOME_ENV",
    "_profiles_dir_name": "PROFILES_DIR_NAME",
    "_composition_filenames": "COMPOSITION_FILENAMES",
    "_composition_globs": "COMPOSITION_GLOBS",
    "_section_title": "COMPAT_SECTION_TITLE",
    "_builtin_group_name": "BUILTIN_GROUP_NAME",
    "_group_disabled_short_circuit": "GROUP_DISABLED_SHORT_CIRCUIT",
    "_group_ancestor_inherited": "GROUP_ANCESTOR_INHERITED",
    "_registry_package": "REGISTRY_PACKAGE",
    # FEAT-113 S2: the declared discovery face the default scan consumes.
    "_discovery_roots": "DISCOVERY_ROOTS",
    "_discovery_exclude_names": "DISCOVERY_EXCLUDE_NAMES",
    "_discovery_bounds": "DISCOVERY_BOUNDS",
}


def _contract_value(name: str):
    """One declared dsh fact, read from the host contract (memoized per process).

    Raises the accessor's `ContractUnreadable` / `ContractMalformed` /
    `ContractSchemaUnknown` when the contract cannot supply the fact — the caller
    classifies that per design §2.5.1. There is no inlined fallback: a second
    copy of a host fact is the defect class this guard exists to catch.
    """
    if name in _declared_cache:
        return _declared_cache[name]
    import dsh_contract  # noqa: PLC0415 — sibling accessor, imported on first need

    value = dsh_contract.get(_DECLARED_BINDING[name])
    if name == "ORACLE_PACKAGES":
        # `host.apis` is the package → {exports, role} map; the declared order is
        # the order the probe reports them in. The v2 structural sub-key
        # (`loader_ctx`, see `_APIS_STRUCTURAL_KEYS`) is not a package and never
        # reaches the probe request.
        value = tuple(k for k in value if k not in _APIS_STRUCTURAL_KEYS)
    elif name in _SEQUENCE_FACTS:
        value = tuple(value)
    elif name in _WRAPPED_FACTS:
        value = (value,)
    _declared_cache[name] = value
    return value


def _fact(alias: str):
    """Resolve one of the short internal aliases (see `_FACT_ALIASES`)."""
    return _contract_value(_FACT_ALIASES[alias])


def __getattr__(name: str):
    """Resolve a declared symbol on first access (PEP 562 module attribute).

    Public compatibility surface only: code *inside* this module cannot rely on
    this hook (a bare global lookup does not consult it), so in-module call
    sites go through `_fact()` / `_contract_value()` directly. The names served
    here are exactly the ones outside callers already use —
    `dsh_compat.DSH_HOME_ENV`, `dsh_compat.INSTALL_DIR_ENV`, … — and a typo
    still raises `AttributeError` instead of resolving to something else.

    `CHECK_SECTION_TITLE` is the alias the render layer has always exported for
    `own.checks.compat_section_title`; the binding keeps the contract path.
    """
    if name == "CLI_PACKAGE":
        return "{0}/{1}".format(_fact("_scope"), _fact("_cli_package"))
    if name == "CHECK_SECTION_TITLE":
        return _contract_value("COMPAT_SECTION_TITLE")
    if name in _DECLARED_BINDING:
        return _contract_value(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def oracle_api_symbols() -> dict:
    """Oracle package → the exported symbols this guard calls it through.

    Declared in `host.apis[<package>].exports`. The probe imports exactly these
    names, so a symbol rename upstream becomes a contract change instead of a
    silent `undefined` at runtime. A declared package without an `exports` list
    is a contract defect and raises `ContractMalformed` (never a silent skip).
    The one structural sub-key of `host.apis` that is not a package — the v2
    `loader_ctx` stub face, derived from the binding table
    (`_APIS_STRUCTURAL_KEYS`) — is skipped instead: it is a declaration shape,
    not an oracle with a missing `exports` defect.
    """
    import dsh_contract  # noqa: PLC0415 — sibling accessor, imported on first need

    apis = dsh_contract.get("host.apis")
    if not isinstance(apis, dict) or not apis:
        raise dsh_contract.ContractMalformed(
            "ContractMalformed: `host.apis` must be a non-empty object")
    symbols = {}
    for package, entry in apis.items():
        if package in _APIS_STRUCTURAL_KEYS:
            continue
        field = f"host.apis[{package}]"
        if not isinstance(package, str) or not package.strip():
            raise dsh_contract.ContractMalformed(
                "ContractMalformed: `host.apis` package names must be non-empty strings")
        if not isinstance(entry, dict):
            raise dsh_contract.ContractMalformed(
                f"ContractMalformed: `{field}` must be an object")
        exports = entry.get("exports")
        if not isinstance(exports, list) or not exports:
            raise dsh_contract.ContractMalformed(
                f"ContractMalformed: `{field}.exports` must be a "
                f"non-empty list (declared: {entry!r})")
        for index, symbol in enumerate(exports):
            if not isinstance(symbol, str) or not symbol.strip():
                raise dsh_contract.ContractMalformed(
                    f"ContractMalformed: `{field}.exports[{index}]` must be a "
                    f"non-empty string (declared: {symbol!r})")
        symbols[package] = tuple(exports)
    return symbols

_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv",
                        ".pytest_cache", ".mypy_cache",
                        # Task/CI sandboxes hold throwaway repo copies (their own
                        # agent-presets/ trees are not shipped compositions);
                        # scanning them finds rows nobody deploys.
                        ".codex-sandbox"})

#: Repo-internal sandbox paths, matched as a path *pair* rather than by the
#: generic directory name (CODE R0 F9). A plain `"sandboxes"` entry in
#: ``_SKIP_DIRS`` silently hid every product directory that happened to carry
#: that common name; the repository's own task sandboxes are the only tree this
#: guard owns, so it is spelled as the path it actually is.
_SKIP_PATH_PAIRS = frozenset({(".governance", "sandboxes")})


def _is_skipped_relative(parts: Sequence[str]) -> bool:
    """Is this repo-relative path inside a tree the composition walk ignores?"""
    if any(part in _SKIP_DIRS for part in parts):
        return True
    return any((parts[index], parts[index + 1]) in _SKIP_PATH_PAIRS
               for index in range(len(parts) - 1))

#: Wall-clock budget for one probe run (it imports ~30 plugin packages).
DEFAULT_PROBE_TIMEOUT = 180

#: Probe-internal status meaning "the contract could not supply the probe facts".
#: Distinct from the default `NOT_RUN` on purpose (CODE R0 F-03): a contract
#: defect is a product failure and must never share a status with "the optional
#: tooling is unavailable", or a broken contract would read as an absent dsh.
PROBE_STATUS_CONTRACT_FAIL = "CONTRACT_FAIL"

#: Memo for `_contract_failure_types()`; `None` until resolved (or when the
#: accessor cannot be imported at all).
_CONTRACT_TYPES_CACHE = None


def _contract_failure_types():
    """The accessor's three failure classes, in its own vocabulary.

    Resolved on demand from the sibling module rather than restated here: design
    §2.5.1 fixes one vocabulary, and `dsh_contract` owns it (it is also the
    module that raises them).

    Returns `None` when the accessor itself cannot be imported. That matters
    because this function is called from an `except` clause — where its own
    failure would escape as a fresh traceback instead of a verdict — so it never
    raises: a missing accessor is reported as `NOT_RUN` by the caller.
    """
    global _CONTRACT_TYPES_CACHE
    if _CONTRACT_TYPES_CACHE is None:
        try:
            import dsh_contract  # noqa: PLC0415 — sibling accessor, on first need
        except ImportError:
            return None
        _CONTRACT_TYPES_CACHE = (dsh_contract.ContractUnreadable,
                                 dsh_contract.ContractMalformed,
                                 dsh_contract.ContractSchemaUnknown)
    return _CONTRACT_TYPES_CACHE


def _contract_failure_report(report: dict, exc: Exception) -> dict:
    """Classify a contract failure into the §2.5.1 verdict for this consumer.

    ``ContractUnreadable`` → ``NOT_RUN`` (the contract is not there; an
    environment fact, never a gate issue). ``ContractMalformed`` /
    ``ContractSchemaUnknown`` → ``FAIL`` (the contract is there and wrong; a
    product defect that MUST NOT be downgraded to `NOT_RUN`).
    """
    types = _contract_failure_types()
    if types is None:
        report["verdict"] = VERDICT_NOT_RUN
    else:
        unreadable, rest = types[0], tuple(types[1:])
        report["verdict"] = VERDICT_FAIL if isinstance(exc, rest) else VERDICT_NOT_RUN
    report["reason"] = f"{type(exc).__name__}: {exc}"
    report["details"].append(report["reason"])
    if report["verdict"] == VERDICT_FAIL:
        report["issues"] = [report["reason"]]
    return report


# ── the Node probe: the loader's own code, taken from the installed dsh ──────
# Raw string: the JS uses \n inside string literals, which must reach Node
# unchanged. The probe never imports anything by a relative specifier — every
# module URL is derived from the selected resolution anchor, so the script can
# live anywhere.
PROBE_SCRIPT = r"""
import { existsSync, readFileSync, realpathSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { basename, dirname, isAbsolute, join, relative } from 'node:path'
import { pathToFileURL } from 'node:url'

const request = JSON.parse(readFileSync(0, 'utf8'))
const out = { ok: false, probe: {}, files: [] }

function fail(reason) {
  out.error = reason
  writeFileSync(request.output, JSON.stringify(out))
  process.exit(0)
}

// A CLI's real manifest carries its dependency context (nested, hoisted or
// pnpm-linked). A selected legacy profile retains its flat plane anchor even
// when that profile also happens to contain a CLI package.
let req
try {
  req = createRequire(request.resolutionAnchor)
} catch (error) {
  fail(`createRequire(${request.resolutionAnchor}) failed: ${error && error.message}`)
}
function contextRootsOf(anchor) {
  const roots = []
  for (let dir = dirname(anchor); ; dir = dirname(dir)) {
    if (basename(dir) !== 'node_modules') roots.push(join(dir, 'node_modules'))
    if (dirname(dir) === dir) break
  }
  return roots
}
const contextRoots = contextRootsOf(request.resolutionAnchor)
// FEAT-102: dsh 0.2 resolves a composition row through TWO authorities. Host
// packages (the @deepseek-ai plugin set) live with the CLI package; packages a
// profile installs live in the profile plane. A single-plane probe reports a
// perfectly mountable row as MODULE_UNRESOLVED when the host package is only in
// the CLI tree (observed: `dsh-workflow-ptc` in a stale profile mirror). The
// fallback anchor is the CLI package's own manifest, and it is only consulted
// for a specifier the primary plane cannot reach; every resolution still has to
// land inside the node_modules links of the context that produced it.
let fallbackReq = null
let fallbackRoots = []
if (typeof request.fallbackAnchor === 'string' && request.fallbackAnchor !== '') {
  try {
    fallbackReq = createRequire(request.fallbackAnchor)
    fallbackRoots = contextRootsOf(request.fallbackAnchor)
  } catch (error) {
    fallbackReq = null
  }
}
function resolveWithin(require, roots, spec) {
  const resolved = require.resolve(spec)
  const parts = spec.split('/')
  const name = parts[0].startsWith('@') ? parts.slice(0, 2).join('/') : parts[0]
  // Node also searches NODE_PATH/global folders. Those are unrelated planes;
  // accept only a package reached through this context's node_modules links.
  const local = roots.some((root) => {
    const candidate = join(root, name)
    if (!existsSync(candidate)) return false
    const rel = relative(realpathSync(candidate), resolved)
    return rel === '' || (!isAbsolute(rel) && rel !== '..' && !rel.startsWith('../') && !rel.startsWith('..\\'))
  })
  if (!local) throw new Error(`${spec} resolved outside the selected context: ${resolved}`)
  return resolved
}
let lastResolvedPlane = 'primary'
out.fallback = { anchor: fallbackReq === null ? null : request.fallbackAnchor, used: 0 }
function resolveBare(spec) {
  try {
    lastResolvedPlane = 'primary'
    return resolveWithin(req, contextRoots, spec)
  } catch (primaryError) {
    if (fallbackReq !== null) {
      try {
        const resolved = resolveWithin(fallbackReq, fallbackRoots, spec)
        lastResolvedPlane = 'fallback'
        out.fallback.used += 1
        return resolved
      } catch (fallbackError) {
        throw primaryError
      }
    }
    throw primaryError
  }
}
const fileUrl = (spec) => pathToFileURL(resolveBare(spec)).href
out.resolutionAnchor = request.resolutionAnchor
if (request.registryPackage) {
  for (const dir of contextRoots) {
    const manifest = join(dir, request.registryPackage, 'package.json')
    if (!existsSync(manifest)) continue
    const pkg = JSON.parse(readFileSync(manifest, 'utf8'))
    if (pkg.name === request.registryPackage) {
      out.registry_package = { version: pkg.version, path: dirname(manifest) }
      break
    }
  }
}
out.oracle_packages = {}
for (const name of request.oraclePackages) {
  try {
    const resolvedPath = resolveBare(name)
    let dir = dirname(resolvedPath)
    while (true) {
      const manifest = join(dir, 'package.json')
      if (existsSync(manifest)) {
        const pkg = JSON.parse(readFileSync(manifest, 'utf8'))
        if (pkg.name === name) {
          out.oracle_packages[name] = { version: typeof pkg.version === 'string' ? pkg.version : null, path: dir,
            manifest, resolvedPath }
          break
        }
      }
      if (dirname(dir) === dir) throw new Error(`no package manifest for ${name}`)
      dir = dirname(dir)
    }
  } catch (error) {
    out.oracle_packages[name] = { version: null, path: null, resolvedPath: null,
      error: error.message }
  }
}

// Symbol names and package names are rendered in from the contract at request
// build time (design §2.5 C-3): this script names nothing of its own.
let entryListSchema, evaluate, isJsExpr, resolveConfig, yaml
try {
  yaml = await import(fileUrl('__YAML_PACKAGE__'))
  const include = await import(fileUrl('__INCLUDE_PACKAGE__'))
  const loader = await import(fileUrl('__LOADER_PACKAGE__'))
  const cordis = await import(fileUrl('__CORDIS_PACKAGE__'))
  entryListSchema = include.__ENTRY_LIST_SCHEMA__
  evaluate = loader.__EVALUATE__
  isJsExpr = loader.__IS_JS_EXPR__
  resolveConfig = cordis.__RESOLVE_CONFIG__
} catch (error) {
  fail(`installed harness API unavailable: ${error && error.name}: ${error && error.message}`)
}
for (const [name, value] of [['__ENTRY_LIST_SCHEMA__', entryListSchema],
                             ['__EVALUATE__', evaluate],
                             ['__IS_JS_EXPR__', isJsExpr],
                             ['__RESOLVE_CONFIG__', resolveConfig]]) {
  if (typeof value !== 'function' && typeof value !== 'object') {
    fail(`installed harness API is not callable: ${name}`)
  }
}
out.probe = { yaml: out.oracle_packages['__YAML_PACKAGE__'].manifest,
              include: out.oracle_packages['__INCLUDE_PACKAGE__'].manifest,
              loader: out.oracle_packages['__LOADER_PACKAGE__'].manifest,
              cordis: out.oracle_packages['__CORDIS_PACKAGE__'].manifest }

/* The loader's own recursive `!!js` interpolation (config/utils.ts). */
function interpolate(ctx, value) {
  if (isJsExpr(value)) return evaluate(ctx, value.__jsExpr)
  if (!value || typeof value !== 'object') return value
  if (Array.isArray(value)) return value.map((item) => interpolate(ctx, item))
  const result = {}
  for (const [key, item] of Object.entries(value)) result[key] = interpolate(ctx, item)
  return result
}

/* The Loader's own export normalization (Loader.unwrapExports). */
function unwrapExports(exports) {
  if (exports === null || exports === undefined) return exports
  exports = exports.default !== undefined && exports.default !== null ? exports.default : exports
  if (!exports.__esModule) return exports
  return exports.default !== undefined && exports.default !== null ? exports.default : exports
}

function message(error) {
  if (error === null || error === undefined) return String(error)
  const text = typeof error.message === 'string' ? error.message : String(error)
  return `${error.name ? error.name + ': ' : ''}${text.split('\n')[0]}`
}

/* The exact call that produces the boot-time rejection (cordis resolveConfig). */
function validateConfig(schema, config) {
  return resolveConfig({ Config: schema }, config)
}

/* Entry.disabledOf, verbatim: a `!!js` node is evaluated against the loader
   context, anything else is truthiness. It is allowed to THROW — the loader's
   own `_disabled` calls it unguarded, so a throwing expression rejects the
   mount instead of being swallowed. */
function disabledOf(row, ctx) {
  return isJsExpr(row.disabled) ? Boolean(evaluate(ctx, row.disabled.__jsExpr))
                                : Boolean(row.disabled)
}

async function walk(rows, at, ctx, entry, inheritedBy) {
  for (const [index, row] of rows.entries()) {
    const positional = at === '' ? `row ${index + 1}` : `${at} row ${index + 1}`
    if (row === null || typeof row !== 'object' || Array.isArray(row)) {
      entry.rows.push({ row: positional, name: '', kind: 'ROW_SHAPE', message:
        `${positional} is not a plugin row (a "name" string is required)` })
      continue
    }
    const id = typeof row.id === 'string' && row.id !== '' ? row.id : positional
    // Group rows first, so the builtin's own name rule can be applied instead of
    // the plugin-row one: `Entry._disabled` line 1 (`if (options.group) return
    // false`) means the loader never treats a group as a plugin to mount, and
    // its `name` selects the builtin rather than a module (G-02).
    const isGroup = Boolean(row.group)
    if (!isGroup && (typeof row.name !== 'string' || row.name === '')) {
      entry.rows.push({ row: id, name: '', kind: 'ROW_SHAPE', message:
        `${positional} is not a plugin row (a "name" string is required)` })
      continue
    }
    const name = typeof row.name === 'string' ? row.name : ''
    if (!isGroup && Array.isArray(row.config)) {
      entry.rows.push({ row: id, name, kind: 'ROW_SHAPE', message:
        `${positional} carries a config LIST but is not a group row; the ` +
        `loader reads "config" as this row's config, not as nested rows` })
      continue
    }
    // Group rows: the loader decides what mounts, so `Entry._disabled` is the
    // text reproduced here. Its first line short-circuits the GROUP's own
    // `disabled`; the ancestor walk below it is what makes a child of a
    // `disabled: true` group never start. The roster's own reader, a
    // composition-inventory helper in the host's own presets package
    // (`combineDisabled(outer, own)`), agrees: it "lets children inherit its
    // disabled".
    //
    // Divergence, deliberate: the group test here is truthiness, matching the
    // loader (`if (options.group)`, and the mount path's own `row.group`),
    // rather than `flattenRows`' stricter `=== true`.
    if (isGroup) {
      // G-02: the group's `name` WAS never resolved — the walk recursed past
      // it, so every name form behaved identically and an unusable one was as
      // green as the builtin (AUDIT-153 §5). Only the declared builtin is a
      // measured form; anything else is not verifiable here and is a finding.
      if (row.name !== __GROUP_NAME__) {
        entry.rows.push({ row: id, name,
          kind: 'GROUP_NAME_UNRESOLVED',
          message: `GROUP_NAME_UNRESOLVED: group name must be "${__GROUP_NAME__}" ` +
            `(the declared builtin); got ` +
            (row.name === undefined ? 'no name' : JSON.stringify(row.name)) })
        continue
      }
      if (!Array.isArray(row.config)) {
        entry.rows.push({ row: id, name, kind: 'ROW_SHAPE', message:
          `group ${positional} must hold a list of plugin rows` })
        continue
      }
      // G-03-a: a group's OWN `disabled` is never evaluated at the group row —
      // `_disabled` returns false for `options.group` before reaching
      // `disabledOf`. So a throwing expression on a childless group is not a
      // finding: nothing would ever evaluate it (G03-c).
      let unknownInherited = false
      if (!inheritedBy && !__GROUP_DISABLED_SHORT_CIRCUIT__) {
        // Contract says the short-circuit is off: reproduce the loader's
        // ancestor-walk rule at the group row too, unguarded — it may throw.
        try {
          inheritedBy = disabledOf(row, ctx) ? id : ''
        } catch (error) {
          entry.rows.push({ row: id, name, kind: 'DISABLED_EXPR_ERROR', message:
            `group disabled !!js expression threw: ${message(error)}` })
          continue
        }
      }
      if (row.config.length === 0) {
        // G03-c: nothing can inherit this group's `disabled`, so the loader
        // never evaluates it and there is nothing to find. The group still
        // leaves a record (G02-a): zero children, nothing enumerated.
        entry.rows.push({ row: id, name, kind: 'BUILTIN', builtin: 'group',
          groups: 0, children: 0, message:
          'group builtin — declares no child row, so it enumerates nothing' })
        continue
      }
      if (inheritedBy) {
        // An ancestor already decides this row's fate, and it is evaluated
        // FIRST. Nothing below it is enumerated: those rows never start, which
        // is what the loader does — a disabled entry never instantiates the
        // plugins under it. The group itself is not enumerated either: the group
        // record states what it did for its children, and here it did nothing.
        continue
      }
      if (__GROUP_ANCESTOR_INHERITED__) {
        // G-03-b: the children's ancestor walk evaluates this group's
        // `disabled` unguarded, so it is evaluated here — ONCE for the group,
        // exactly as the loader does it — and a throw is a real finding.
        // Distinguishing "threw" from "true" matters: a throw says the mount is
        // rejected, not that the children were skipped.
        let groupDisabled
        try {
          groupDisabled = disabledOf(row, ctx)
        } catch (error) {
          entry.rows.push({ row: id, name, kind: 'DISABLED_EXPR_ERROR', message:
            `group disabled !!js expression threw while evaluating it for this ` +
            `group's child rows: ${message(error)}` })
          // The group's fate is now a finding either way, but its children's is
          // NOT: the mount is rejected before any of them starts, so "did this
          // row mount" has no answer. Each child is named on the unverified
          // channel instead of being silently dropped (G03-b) — this is the
          // false negative the old `continue` produced.
          unknownInherited = true
          for (let child = 0; child < row.config.length; child += 1) {
            const childRow = row.config[child]
            const childAt = `${positional} row ${child + 1}`
            const childId = childRow && typeof childRow.id === 'string'
              && childRow.id !== '' ? childRow.id : childAt
            entry.inherited_unverified += 1
            entry.rows.push({ row: childId,
              name: childRow && typeof childRow.name === 'string' ? childRow.name : '',
              kind: 'DISABLED_INHERITED_UNKNOWN', message:
              `cannot be determined to start — ancestor entry "${id}" carries a ` +
              `disabled expression that threw, so this row's mount is rejected ` +
              `without any schema comparison` })
          }
        }
        if (!unknownInherited && groupDisabled) {
          // `true` disables every child just as flat as a throwing expression
          // does, but for a KNOWN reason. Each child is named as
          // inherited-disabled (the existing rule) rather than walked: a row
          // that never starts is never mounted, and validating its config would
          // be the false FAIL t05/t06 exist to prevent.
          for (let child = 0; child < row.config.length; child += 1) {
            const childRow = row.config[child]
            const childAt = `${positional} row ${child + 1}`
            const childId = childRow && typeof childRow.id === 'string'
              && childRow.id !== '' ? childRow.id : childAt
            entry.inherited_disabled += 1
            entry.rows.push({ row: childId,
              name: childRow && typeof childRow.name === 'string' ? childRow.name : '',
              kind: 'DISABLED_INHERITED', message:
              `not started — inherits disabled from ancestor entry "${id}"` })
          }
          continue
        }
      }
      // G-03 (the connected false negative): the walk CONTINUES into the
      // group's children. The old `continue` on a throwing group expression left
      // every child of that group unvalidated — they were neither PASSed nor
      // FAILED, they simply stopped existing in the report. (A throwing group
      // already emitted its children's disclosures above.)
      await walk(row.config, positional, ctx, entry, inheritedBy)
      // G02-a/D2: the group leaves a record of its own — named builtin, child
      // count, and how many of those children it could not pin down.
      entry.rows.push({ row: id, name, kind: 'BUILTIN', builtin: 'group',
        groups: row.config.length, children: row.config.length,
        message: unknownInherited
          ? `group builtin — ${row.config.length} child row(s); this group's ` +
            `disabled expression threw, so none of them can be known to start`
          : `group builtin — ${row.config.length} child row(s) enumerated` })
      continue
    }
    if (inheritedBy) {
      // Not a finding: the loader never starts this row. Disclosed so the
      // skip stays visible instead of silently dropping rows. The ancestor walk
      // is evaluated BEFORE this row's own `disabled` (that is the order in
      // `_disabled`), so a throwing expression here is not a finding either —
      // the row is categorised by the ancestor that already decided it.
      entry.inherited_disabled += 1
      entry.rows.push({ row: id, name, kind: 'DISABLED_INHERITED', message:
        `not started — inherits disabled from ancestor entry "${inheritedBy}"` })
      continue
    }
    let disabled
    try {
      disabled = disabledOf(row, ctx)
    } catch (error) {
      entry.rows.push({ row: id, name, kind: 'DISABLED_EXPR_ERROR', message:
        `disabled !!js expression threw: ${message(error)}` })
      continue
    }
    if (disabled) continue
    entry.enabled += 1

    let config
    try {
      config = interpolate(ctx, row.config)
    } catch (error) {
      entry.rows.push({ row: id, name, kind: 'CONFIG_EXPR_ERROR', message:
        `config !!js expression threw: ${message(error)}` })
      continue
    }

    if (name.startsWith('cordis:')) {
      entry.rows.push({ row: id, name, kind: 'BUILTIN', message:
        'loader builtin — no module to import, no schema to apply' })
      continue
    }
    let target
    if (name.startsWith('file:') || isAbsolute(name)) {
      target = name.startsWith('file:') ? name : pathToFileURL(name).href
    } else if (name.startsWith('.')) {
      target = new URL(name, ctx.baseUrl).href
    } else {
      try {
        const resolvedRow = resolveBare(name)
        target = pathToFileURL(resolvedRow).href
        if (lastResolvedPlane === 'fallback') entry.fallback_rows = (entry.fallback_rows || 0) + 1
      } catch (error) {
        entry.rows.push({ row: id, name, kind: 'MODULE_UNRESOLVED', message:
          `cannot resolve from the installed harness (${request.nodeModules}` +
          (request.fallbackAnchor ? ` nor the CLI anchor ${request.fallbackAnchor}` : '') +
          `): ${message(error)}` })
        continue
      }
    }

    let exports
    try {
      exports = unwrapExports(await import(target))
    } catch (error) {
      entry.rows.push({ row: id, name, kind: 'IMPORT_ERROR', message:
        `import failed for ${target}: ${message(error)}` })
      continue
    }
    const schema = exports && exports.Config
    if (!schema) {
      // G01-e: this text states only what was measured (the module exports no
      // `Config`, so this guard has nothing to validate the config against).
      // It must NOT claim what the loader then does with the config — "passes
      // it through unvalidated" is an unverified statement about loader
      // behaviour, not an observation of this run.
      entry.rows.push({ row: id, name, kind: 'NO_SCHEMA', message:
        "this guard cannot validate this row's config (the module exports no Config schema)" })
      continue
    }
    entry.checked += 1
    try {
      validateConfig(schema, config)
      entry.rows.push({ row: id, name, kind: 'PASS', message: '' })
    } catch (error) {
      // cordis throws a ValidationError built from the standard-schema issues
      // but does not retain them, so recover the exact per-issue messages by
      // running the same `~standard.validate` call `resolveConfig` performs
      // (cordis lib: `runtime.Config['~standard'].validate(config)`).
      let issues = []
      try {
        const standard = schema['~standard']
        const result = typeof standard?.validate === 'function' ? standard.validate(config) : undefined
        if (result && Array.isArray(result.issues)) {
          issues = result.issues.map((issue) => (issue && issue.message) || String(issue))
        }
      } catch (nested) {
        issues = []
      }
      const full = typeof error.message === 'string' ? error.message : String(error)
      entry.rows.push({
        row: id, name, kind: 'CONFIG_INVALID',
        message: issues.length > 0 ? issues.join('; ') : full.split('\n').join(' '),
        detail: full,
      })
    }
  }
}

for (const file of request.files) {
  const entry = { path: file.path, status: 'OK', rows: [], enabled: 0, checked: 0,
                  inherited_disabled: 0, inherited_unverified: 0, groups: 0 }
  let text
  try {
    text = readFileSync(file.path, 'utf8')
  } catch (error) {
    entry.status = 'UNREADABLE'
    entry.error = message(error)
    out.files.push(entry)
    continue
  }
  let rows
  try {
    rows = yaml.load(text, { schema: entryListSchema })
  } catch (error) {
    entry.status = 'PARSE_ERROR'
    entry.error = message(error)
    out.files.push(entry)
    continue
  }
  if (!Array.isArray(rows)) {
    entry.status = 'PARSE_ERROR'
    entry.error = 'the composition must be a top-level list of plugin rows'
    out.files.push(entry)
    continue
  }
  const used = new Set()
  const ctx = { baseUrl: pathToFileURL(file.path).href, process, console,
                get: () => undefined, has: () => false }
  ctx.ctx = new Proxy(ctx, {
    get(target, key) {
      if (!request.contextMembers.includes(key)) throw new Error('undeclared loader context member: ' + String(key))
      used.add(key)
      return target[key]
    }
  })
  await walk(rows, '', ctx, entry, '')
  entry.ctx_members_used = [...used].sort()
  out.files.push(entry)
}

out.ok = true
writeFileSync(request.output, JSON.stringify(out))
process.exit(0)
"""


# ── scratch directories (sandbox-safe) ──────────────────────────────────────
def _make_scratch_dir(prefix: str) -> Path:
    """Create a scratch directory the file sandbox can actually write into.

    ``tempfile.mkdtemp`` creates its directory with mode ``0o700``, whose
    non-inheriting DACL a Windows file sandbox (an ACL-based grant) cannot
    write into; the default mode inherits the grant. The naming and cleanup
    contract is otherwise the same: a unique path under the platform temp
    root, removed by :func:`_remove_scratch_dir`.
    """
    base = Path(tempfile.gettempdir())
    for _ in range(64):
        candidate = base / f"{prefix}{os.urandom(6).hex()}"
        try:
            candidate.mkdir(mode=0o777)
        except FileExistsError:
            continue
        return candidate
    raise OSError(f"cannot create a scratch directory under {base}")


def _remove_scratch_dir(path: Optional[Path]) -> None:
    if path is None:
        return
    shutil.rmtree(path, ignore_errors=True)


def _count_entries(path: Path) -> int:
    try:
        return sum(1 for _ in path.rglob("*"))
    except OSError:
        return -1


# ── plugin-set discovery (read-only; never guesses ~/.dsh) ──────────────────
def _looks_like_node_modules(path: Path) -> bool:
    anchor = _fact("_install_anchor_rel")
    return (path / anchor[0] / anchor[1] / anchor[2]).is_file()


def _walk_up_for_node_modules(start: Path) -> Optional[Path]:
    """Node's own upward ``node_modules`` walk, anchored at dsh's install."""
    current = start
    while True:
        if current.name == "node_modules" and _looks_like_node_modules(current):
            return current
        candidate = current / "node_modules"
        if _looks_like_node_modules(candidate):
            return candidate
        parent = current.parent
        if parent == current:
            return None
        current = parent


def _from_env_override(value: str) -> Optional[Path]:
    """Normalize an operator-supplied install/node_modules path."""
    path = Path(value).expanduser()
    if _looks_like_node_modules(path):
        return path
    if _looks_like_node_modules(path / "node_modules"):
        return path / "node_modules"
    return None


def _package_version(node_modules: Path, name: str) -> Optional[dict]:
    """Version + path of one package inside a resolution plane (never imports)."""
    package_json = node_modules.joinpath(*name.split("/"), "package.json")
    if not package_json.is_file():
        return None
    try:
        payload = json.loads(package_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        real = package_json.resolve()
    except OSError:  # pragma: no cover - unresolvable link
        real = package_json
    return {
        "version": payload.get("version") if isinstance(payload.get("version"), str) else None,
        "path": real.parent.as_posix(),
    }


def _resolution_anchor(node_modules: Path, *, context: str) -> Path:
    """Anchor the selected plane, never infer authority from CLI presence."""
    if context == "cli":
        return node_modules.joinpath(*_fact("_install_anchor_rel")).resolve()
    if context == "profile":
        return node_modules.resolve() / "__dsh_compat_anchor__.js"
    raise ValueError(f"unknown dsh resolution context: {context!r}")


def _oracle_versions(anchor: Path) -> dict:
    # Read-only discovery metadata; the live probe replaces this with Node's
    # actual entry resolution and owning manifests before any verdict is made.
    roots = []
    current = anchor.parent
    while True:
        if current.name != "node_modules":
            roots.append(current / "node_modules")
        if current.parent == current:
            break
        current = current.parent
    out = {}
    for name in _fact("_oracle_packages"):
        found = next((entry for root in roots
                      if (entry := _package_version(root, name)) is not None), None)
        out[name] = found or {"version": None, "path": None}
    return out


def _env_text(env: dict, key: str) -> str:
    """Read one environment value as stripped text (tolerates path-like values)."""
    raw = env.get(key)
    return "" if raw is None else str(raw).strip()


def _profile_planes(env: dict) -> list:
    """dsh's OWN resolution plane, read-only, from an explicitly set ``$DSH_HOME``.

    dsh resolves a profile's bare plugin names out of ``$DSH_HOME/profiles``:
    each profile's own ``node_modules`` is pnpm-managed and authoritative, and
    ``$DSH_HOME/profiles/node_modules`` is the installation mirror dsh heals
    (``healProfilesModuleFallback``). The schemas that decide whether a preset
    row mounts come from the RUNTIME BUNDLE packages resolved there — not from
    the CLI package, whose version string is a different
    fact entirely.

    Only an explicitly exported ``DSH_HOME`` is consulted — the guard never
    guesses ``~/.dsh`` — and the access is a read of ``profiles/`` only: nothing
    here is written, moved, or created. (The isolated-home witness does not
    prove this; it counts entries in the probe's own temp home, which is a
    different directory. The read-only claim rests on the code: every call in
    this function is ``iterdir``/``is_dir``/``read_text``.)
    """
    raw = _env_text(env, _fact("_home_env"))
    if not raw:
        return []
    profiles = Path(raw).expanduser() / _fact("_profiles_dir_name")
    planes = []
    try:
        children = sorted(profiles.iterdir())
    except OSError:
        children = []
    for child in children:
        candidate = child / "node_modules"
        if child.is_dir() and candidate.is_dir():
            planes.append((f"{_fact('_home_env')}/{_fact('_profiles_dir_name')}"
                           f"/{child.name}", candidate))
    fallback = profiles / "node_modules"
    if fallback.is_dir():
        planes.append((f"{_fact('_home_env')}/{_fact('_profiles_dir_name')}",
                       fallback))
    return planes


#: FEAT-113 S1: the ancestor-process probe default for `locate_dsh_install`.
#: Design §3.2 source 3: the probe is on "仅用于 doctor/28v 证据" — the two
#: faces that read their evidence through this function (dsh doctor and the
#: 28v report builder below). `dsh_boundary` never calls here and inherits
#: nothing; the `--install` path does not call here either, so it keeps the
#: explicit/offline posture. Callers pass ``processes=None`` to keep the probe
#: off, or inject a fake port in tests.
_PROBE_DEFAULT = object()


def _plane_listing(env, processes):
    """Resolve candidate installations in contract order, including desktop archives.

    The selected desktop archive supplies both the resolution anchor and its
    Electron runtime. Disk and profile installations keep the existing CLI
    fallback for packages outside a partial mirror. `dsh_plane` reads every host fact from the contract
    and raises the accessor's own failure classes on a contract defect — the
    §2.5.1 classification this module already applies to its other reads.
    The one downgraded failure is the sibling module itself being unimportable
    (a dsh_compat copied without its S1 siblings — the guard-copy sandbox):
    the additive face reports it and stays empty, exactly like an
    unimportable accessor never decides the guard's verdict with a traceback.
    """
    try:
        import dsh_plane  # noqa: PLC0415 — sibling module, lazy on purpose
    except ImportError as error:
        return {"verdict": "NOT_RUN",
                "reason": f"plane identity module unavailable: {error}",
                "identities": []}
    if processes is _PROBE_DEFAULT:
        processes = dsh_plane.RealProcesses()
    planes = dsh_plane.resolve(env, processes=processes)
    verdict, reason = dsh_plane.plane_verdict(planes)
    return {"verdict": verdict, "reason": reason,
            "identities": [plane.identity() for plane in planes]}


def locate_dsh_install(env: Optional[dict] = None,
                       which=shutil.which, *, processes=_PROBE_DEFAULT) -> dict:
    """Locate the plugin set a preset mount actually uses.

    Precedence:

    1. the explicit ``DSH_INSTALL_DIR`` / ``DSH_HARNESS_NODE_MODULES`` override;
    2. dsh's own **profile plane** (``$DSH_HOME/profiles/<profile>/node_modules``,
       then the ``$DSH_HOME/profiles/node_modules`` installation mirror) —
       consulted only when ``DSH_HOME`` is explicitly set, read-only;
    3. the **install anchor** reached from the ``dsh`` executable on PATH —
       the same anchor dsh derives from its own module URL.

    The ``CLI_PACKAGE`` CLI package version is reported for context only:
    it is NOT what decides a row's schema. What decides it is the set of
    packages reported under ``oracle_packages`` (and, per row, the module the
    row names), each with the absolute path it was resolved from — a guard that
    silently validated against a different plugin set than the user runs would
    be worse than ``NOT_RUN``.

    Returns ``{"status", "reason", "source", "plane", "node_modules",
    "dsh_package", "dsh_version", "cli_package", "resolution_context",
    "resolution_anchor", "oracle_packages", "other_planes"}`` plus the
    FEAT-102 second-plane facts:

    * ``fallback_anchor`` — the CLI package's own ``package.json`` used as the
      second resolution plane, or ``None`` when no such context exists;
    * ``fallback_anchor_source`` — which source produced that anchor (the
      selected profile plane, another profile plane, or the ``dsh`` install
      anchor on PATH) so a report never hides which authority was borrowed;
    * ``registry_package`` — the host package that owns natively declared
      presets, or ``None``;
    * ``protocol`` — ``native`` (registry package found), ``legacy`` (a CLI
      plane was resolved but carries no registry package), or ``unknown``
      (neither plane was resolvable; never silently reported as legacy).

    FEAT-113 S1 adds one report field, computed independently of everything
    above: ``planes`` — ``{"verdict", "reason", "identities"}`` with the
    §3.2 plane identity objects (``schema: dsh-plane/1``) for every plane
    resolvable in the contract's ``host.planes.precedence`` order. It never
    changes the legacy fields: a plane listing cannot flip a verdict.
    """
    env = os.environ if env is None else env
    result = {
        "status": VERDICT_NOT_RUN,
        "reason": "",
        "source": None,
        "plane": None,
        "node_modules": None,
        "dsh_package": None,
        "dsh_version": None,
        "cli_package": None,
        "resolution_context": None,
        "resolution_anchor": None,
        # FEAT-102: the second plane dsh 0.2 resolves composition rows from.
        # A host package lives with the CLI package; the profile plane is a
        # partial mirror. None means "no distinct CLI context was found".
        "fallback_anchor": None,
        # FEAT-102 delivery capability: the host package that owns natively
        # declared presets. Presence decides which delivery face a host uses —
        # never a version comparison.
        "registry_package": None,
        "protocol": None,
        "oracle_packages": {},
        "other_planes": [],
        # FEAT-113 S1: the §3.2 plane identities (report face only — the
        # fields above keep their exact pre-S1 semantics).
        "planes": {"verdict": "OK", "reason": "", "identities": []},
    }
    # Computed before any return so every path (OK and NOT_RUN) carries it.
    result["planes"] = _plane_listing(env, processes)

    listing = result["planes"]
    identities = [face for face in listing["identities"] if not face["informational"]]
    selected = identities[0] if identities else None
    if selected and not selected["usable"]:
        result.update(source=selected["source"],
                      reason=f"{selected['source']}: {listing['reason']}; refusing to fall back to another install")
        return result
    if selected and selected["kind"] == "asar-desktop":
        result.update(status="OK", source=selected["source"], plane=selected["kind"],
                      selected_plane=selected, resolution_context="cli",
                      node_modules=selected["node_modules"],
                      resolution_anchor=selected["resolution_anchor"],
                      dsh_version=selected["dsh_version"], runner=selected["runner"],
                      cli_package={"version": selected["dsh_version"],
                                   "path": str(Path(selected["resolution_anchor"]).parent)})
        return result

    chosen = None
    chosen_plane = None
    chosen_context = None
    candidates = []
    for key in (_fact("_install_dir_env"), _fact("_node_modules_env")):
        raw = _env_text(env, key)
        if not raw:
            continue
        resolved = _from_env_override(raw)
        if resolved is None:
            result["reason"] = (
                f"{key}={raw!r} does not contain "
                f"{'/'.join(_fact('_install_anchor_rel'))} (checked the path itself and "
                f"its node_modules/); refusing to fall back to another install")
            result["source"] = f"${key} (invalid)"
            return result
        chosen, chosen_plane = resolved, f"${key}"
        chosen_context = "cli"
        break
    else:
        candidates = _profile_planes(env)
        for label, plane in candidates:
            if _package_version(plane, _fact("_oracle_packages")[0]) is not None \
                    or _looks_like_node_modules(plane):
                chosen, chosen_plane = plane, label
                chosen_context = "profile"
                break
        if chosen is None:
            executable = which("dsh")
            if executable:
                found = _walk_up_for_node_modules(Path(executable).resolve().parent)
                if found is not None:
                    chosen, chosen_plane = found, f"install anchor (`dsh` on PATH: {executable})"
                    chosen_context = "cli"
                else:
                    result["reason"] = (
                        f"`dsh` resolved to {executable}, but no node_modules "
                        f"carrying {'/'.join(_fact('_install_anchor_rel'))} "
                        f"was found above it")
                    result["source"] = "`dsh` on PATH (anchor not found)"
                    return result

    if chosen is None:
        install_dir_env = _fact("_install_dir_env")
        node_modules_env = _fact("_node_modules_env")
        result["reason"] = result["reason"] or (
            f"no dsh plugin set discovered: set ${install_dir_env} or "
            f"${node_modules_env}, or put `dsh` on PATH")
        return result

    anchor = _resolution_anchor(chosen, context=chosen_context)
    result["selected_plane"] = next((face for face in listing["identities"]
                                     if face["usable"] and face.get("node_modules") and
                                     Path(face["node_modules"]) == chosen), None)
    result.update(status="OK", source=chosen_plane, plane=chosen_plane,
                  node_modules=str(chosen),
                  resolution_context=chosen_context,
                  resolution_anchor=str(anchor))
    install_anchor = _fact("_install_anchor_rel")
    cli_package_name = "{0}/{1}".format(_fact("_scope"), _fact("_cli_package"))
    package_json = chosen.joinpath(*install_anchor)
    result["dsh_package"] = str(package_json.parent) if package_json.is_file() else None
    cli = _package_version(chosen, cli_package_name)
    cli_source = chosen_plane if cli is not None else None
    if cli is None:
        # A profile plane mirrors the INSTALLATION's dependencies; the CLI
        # package itself may legitimately live only in the install tree.
        for label, plane in _profile_planes(env):
            cli = _package_version(plane, cli_package_name)
            if cli is not None:
                cli_source = label
                break
    if cli is None and chosen_context != "cli":
        # CODE R0 F3: the selected profile plane can carry every host ROW
        # package while still missing the CLI manifest (the pnpm mirror shape).
        # Giving up here left `fallback_anchor` unset, so a perfectly mountable
        # host row resolved in the CLI plane was reported MODULE_UNRESOLVED and
        # the host was labelled `legacy`. Degrade to the executable's own
        # install anchor instead — disclosed via `fallback_anchor_source`, and
        # every resolution through it still passes `resolveWithin()` against
        # THAT context's node_modules links (the containment rule is unchanged).
        executable = which("dsh")
        if executable:
            found = _walk_up_for_node_modules(Path(executable).resolve().parent)
            if found is not None:
                cli = _package_version(found, cli_package_name)
                if cli is not None:
                    cli_source = f"install anchor (`dsh` on PATH: {executable})"
    result["dsh_version"] = cli["version"] if cli else None
    result["cli_package"] = dict(cli or {"version": None, "path": None},
                                 note=("informational only — the installed CLI "
                                       "package version does not decide a row's "
                                       "schema; the oracle packages below do"))
    if chosen_context != "cli" and cli and cli.get("path"):
        candidate = Path(cli["path"]) / "package.json"
        if candidate.is_file():
            result["fallback_anchor"] = str(candidate)
            result["fallback_anchor_source"] = cli_source
    registry = _package_version(chosen, _fact("_registry_package"))
    if registry is None and cli and cli.get("path"):
        registry = _package_version(Path(cli["path"]) / "node_modules",
                                    _fact("_registry_package"))
    result["registry_package"] = registry
    if registry is not None:
        result["protocol"] = "native"
    elif cli is not None:
        # The CLI plane was found and carries no registry row: a genuinely
        # legacy host. With neither plane readable the face is `unknown` — never
        # a silent "legacy" (CODE R0 F7).
        result["protocol"] = "legacy"
    else:
        result["protocol"] = "unknown"
    result["oracle_packages"] = _oracle_versions(anchor)
    for label, plane in candidates:
        if plane == chosen:
            continue
        versions = _oracle_versions(_resolution_anchor(plane, context="profile"))
        if not any(entry["version"] for entry in versions.values()):
            continue  # a plane that carries none of the oracle packages is not a competing set
        result["other_planes"].append({
            "plane": label,
            "node_modules": str(plane),
            "oracle_versions": {name: entry["version"]
                                for name, entry in versions.items()},
        })
    return result


# ── composition discovery ───────────────────────────────────────────────────
#: FIX-484 built the bounded walk (pruned `os.scandir` traversal, reparse/
#: visited defenses, budget ceilings) inside `discover_compositions` after the
#: repository's self-referential junction (`.governance/sandboxes/*/…/
#: node_modules/@peterwangze/software-project-governance-plugin` → repo root,
#: git-ignored) made the old `Path.glob('**/…')` enumerate a loop forever —
#: `check-dsh-preset-compat` burned 58 minutes of CPU and `test_dsh_compat`
#: never finished. FEAT-113 S2 extracted that traversal VERBATIM into
#: `dsh_walk.walk` (design §10.2: extraction, not reimplementation): the
#: loop body, counters and raise-not-truncate budget semantics are the same
#: code, with only the I/O lifted behind injectable seams. `ScanBudget`,
#: `DEFAULT_SCAN_BUDGET` and `CompositionScanOverflow` are re-exported from
#: `dsh_walk` (see the import above); their docstrings live there.


def _composition_glob_basename(pattern) -> str:
    """The basename a legal contract composition glob translates to.

    The walk matches by filename because ``**/name`` is depth-agnostic, so
    exactly two declared shapes translate faithfully: ``<name>`` and
    ``**/<name>``. Anything else — a mid-path wildcard
    (``agent-presets/**/*.cordis.yml``), a doubled prefix (``**/**/name``), a
    bare ``**`` or an empty string — used to be silently reduced to its last
    segment (``rsplit('/', 1)[-1]``), which drops the directory constraint and
    over-matches at every depth (FIX-484 R1 / P5). It is rejected instead.

    The failure is the accessor's own ``ContractMalformed`` — §2.5.1's "the
    contract is there but wrong" class — so ``check_dsh_preset_compat`` maps it
    to FAIL. A plain ``ValueError`` would not: ``_contract_failure_report``
    classifies by the accessor's vocabulary and would file it as NOT_RUN, i.e. a
    malformed declaration would read like a missing environment.
    """
    import dsh_contract  # noqa: PLC0415 — failure vocabulary only at need

    legal = "'<name>' or '**/<name>'"
    if not isinstance(pattern, str) or not pattern:
        raise dsh_contract.ContractMalformed(
            f"unsupported composition glob {pattern!r}: expected {legal}")
    name = pattern[3:] if pattern.startswith("**/") else pattern
    if (not name or name.startswith("**/") or "/" in name or "**" in name):
        raise dsh_contract.ContractMalformed(
            f"unsupported composition glob {pattern!r}: expected {legal} — a "
            f"path segment or wildcard deeper than a basename cannot be "
            f"translated and would over-match at every depth")
    return name


def _composition_patterns() -> tuple:
    """The contract's composition globs, validated and reduced to basenames."""
    return tuple(_composition_glob_basename(pattern)
                 for pattern in _fact("_composition_globs"))


def discover_compositions(root: os.PathLike, *, budget: Optional[ScanBudget] = None,
                          report: Optional[dict] = None,
                          clock=time.monotonic) -> list:
    """Every preset composition under ``root``, sorted by relative path.

    Covers both shipped forms: a mounted preset's own ``agent.cordis.yml`` and
    the render source ``*.cordis.yml.template`` (the same row contract, with the
    renderer's absolute path tokens substituted at sync time). Which names count
    is still declared by the contract (``host.home.composition_globs``); the
    traversal itself lives in ``dsh_walk.walk`` since FEAT-113 S2 (design
    §10.2) — extracted verbatim, not reimplemented — and this function is the
    thin adapter that injects this module's own policy:

    * the validated contract globs (``_composition_glob_basename`` rejects a
      declared shape that is not ``<name>`` or ``**/<name>`` loudly —
      ``ContractMalformed`` — instead of silently reducing it to its basename,
      FIX-484 R1);
    * the repository-scan skip policy (``_SKIP_DIRS`` / ``_SKIP_PATH_PAIRS``
      via ``_is_skipped_relative`` — design §5.4 keeps that policy here, the
      guard's own concern, and injects it into the generic walk);
    * the default budget (``DEFAULT_SCAN_BUDGET``, resolved from THIS module's
      namespace so `mock.patch.object(dsh_compat, …)` still steers it).

    ``report`` is an optional out-parameter: a passed dict is filled with
    ``dirs``, ``entries``, ``skipped_reparse_points``, ``skipped_errors``,
    ``elapsed``, ``max_depth_hit`` and ``bounded_out`` so the caller can
    disclose what the walk skipped (and whether a cap ended it). ``clock`` is the
    injected monotonic clock the time budget reads (tests drive time without
    sleeping). Crossing a budget ceiling raises
    ``dsh_walk.CompositionScanOverflow`` (re-exported here) instead of
    returning a partial list.

    Returns ``list[Path]`` sorted by relative posix path — the same shape (and
    the same root-relative-or-absolute spelling) the glob implementation
    returned.
    """
    root = Path(root)
    budget = DEFAULT_SCAN_BUDGET if budget is None else budget
    return dsh_walk.walk(root, budget=budget, report=report, clock=clock,
                         patterns=_composition_patterns(),
                         skip_predicate=_is_skipped_relative)


def _merge_scan_counters(aggregate: dict, per_root: dict) -> dict:
    """Fold one root's walk counters into the running aggregate (S2).

    Same keys as a single walk: the four counting keys and ``elapsed`` sum,
    ``max_depth_hit``/``bounded_out`` OR — so a multi-root scan discloses on
    exactly the face a single-root scan does.
    """
    for key in ("dirs", "entries", "skipped_reparse_points",
                "skipped_errors", "elapsed"):
        aggregate[key] = aggregate.get(key, 0) + per_root.get(key, 0)
    for key in ("max_depth_hit", "bounded_out"):
        aggregate[key] = bool(aggregate.get(key) or per_root.get(key))
    return aggregate


def _declared_discovery_budget() -> ScanBudget:
    """The contract's ``host.home.discovery.bounds`` as a :class:`ScanBudget`.

    The accessor presence-checks the v2 keys only (design §8.2.1: normative
    data, not its business), so a bound that is present but not a number is a
    defect for THIS module to catch — with the accessor's own
    ``ContractMalformed`` (the §2.5.1 "present but wrong" class
    ``check_dsh_preset_compat`` maps to FAIL), never a coerced guess.
    """
    import dsh_contract  # noqa: PLC0415 — failure vocabulary only at need

    bounds = _fact("_discovery_bounds")
    values = {}
    for field in ("max_depth", "max_entries", "max_seconds"):
        value = bounds.get(field)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise dsh_contract.ContractMalformed(
                f"host.home.discovery.bounds.{field} must be a number "
                f"(declared: {value!r})")
        values[field] = value
    return ScanBudget(max_depth=int(values["max_depth"]),
                      max_entries=int(values["max_entries"]),
                      max_seconds=float(values["max_seconds"]))


def _scan_declared_roots(base: Path) -> tuple:
    """FEAT-113 S2 (design §5.2): the default scan face.

    Walks each contract-declared ``host.home.discovery.roots`` subtree under
    ``base`` — not the whole repository tree — under the contract's own
    ``discovery.bounds``, honoring ``discovery.exclude_names``: a declared
    fragment name (``overlay.cordis.yml``) that some future widened glob would
    match is dropped at the discovery layer and disclosed, never validated as
    a composition.

    Returns ``(paths, counters)``: the union of the per-root walks, globally
    sorted by ``base``-relative posix path, and the aggregated counters — the
    same keys one walk's ``report`` fills (see :func:`_merge_scan_counters`)
    plus ``roots`` (the declared roots actually walked) and
    ``excluded_by_name`` (files dropped by ``exclude_names``), so the
    aggregation is documented on the report face instead of implied.

    A per-root overflow re-raises ``CompositionScanOverflow`` carrying the
    counters aggregated so far merged with the failing root's — the verdict
    mapping (``NOT_RUN`` / ``SCAN_OVERFLOW``) and the counter keys stay exactly
    the single-root face's.
    """
    budget = _declared_discovery_budget()
    exclude = frozenset(_fact("_discovery_exclude_names"))
    counters = {"dirs": 0, "entries": 0, "skipped_reparse_points": 0,
                "skipped_errors": 0, "elapsed": 0.0, "max_depth_hit": False,
                "bounded_out": False, "excluded_by_name": 0}
    patterns = _composition_patterns()
    found: list = []
    walked: list = []
    for relative in _fact("_discovery_roots"):
        rel_posix = Path(relative).as_posix()
        walked.append(rel_posix)
        per_root: dict = {}
        try:
            found.extend(dsh_walk.walk(base / Path(relative), budget=budget,
                                       report=per_root, patterns=patterns,
                                       skip_predicate=_is_skipped_relative))
        except CompositionScanOverflow as exc:
            counters = _merge_scan_counters(counters, exc.counters)
            counters["roots"] = walked
            raise CompositionScanOverflow(
                f"composition scan overflowed while walking declared root "
                f"{rel_posix!r}: {exc}", counters=counters) from exc
        _merge_scan_counters(counters, per_root)
    counters["roots"] = walked
    counters["excluded_by_name"] = sum(1 for path in found if path.name in exclude)
    kept = [path for path in found if path.name not in exclude]
    return (sorted(set(kept), key=lambda item: item.relative_to(base).as_posix()),
            counters)


# ── the probe request: the contract-declared API facts, injected ────────────
def _probe_request(install: dict, compositions: Sequence[Path],
                   output: Path) -> dict:
    """Build the probe request, injecting the declared API facts.

    Every package name and every symbol name the probe calls comes from
    `host.apis`; the probe script itself carries none (design §2.5 C-3). Each
    role is resolved by the symbols its package must export — the YAML parser by
    `load`, the `!!js` dialect by `entryListSchema`, the loader by
    `evaluate`/`isJsExpr` and cordis by `resolveConfig` — so a contract
    reordering is a loud failure, never a silent `undefined`.
    """
    return {
        "nodeModules": install["node_modules"],
        "resolutionAnchor": install.get("resolution_anchor") or str(
            _resolution_anchor(Path(install["node_modules"]),
                               context=install.get("resolution_context") or "profile")),
        "fallbackAnchor": install.get("fallback_anchor") or "",
        "oraclePackages": list(_fact("_oracle_packages")),
        "registryPackage": _fact("_registry_package"),
        "contextMembers": _contract_value("LOADER_CTX_MEMBERS"),
        "output": str(output),
        "files": [{"path": str(path)} for path in compositions],
    }


def _render_probe_script() -> str:
    """The probe script with the contract-declared names substituted in.

    The script is a module constant so its JS stays a readable artifact; the
    package and symbol names it calls are injected here, which keeps the "no
    host literal in the consumer" rule (K-2) satisfiable without hiding the
    names behind a second copy. An unresolved placeholder raises — a probe
    naming a package or a symbol we did not declare must not run.
    """
    import dsh_contract  # noqa: PLC0415 — classify local render defects consistently

    apis = oracle_api_symbols()
    context = dsh_contract.get("host.apis.loader_ctx")
    if (set(context["members"]) != {"baseUrl", "process", "console", "get", "has"}
            or context["unlisted_member"] != "throw"
            or context["stub_values"] != {"get": "undefined", "has": False}):
        raise dsh_contract.ContractMalformed("unsupported probe contract in host.apis.loader_ctx")

    def package_exporting(*symbols: str) -> tuple:
        for package, exports in apis.items():
            if all(symbol in exports for symbol in symbols):
                return package, exports
        raise dsh_contract.ContractMalformed(
            "the contract's host.apis declares no package exporting "
            + "/".join(symbols) + " (declared: "
            + ", ".join(f"{name} -> {list(entry)}" for name, entry in sorted(apis.items()))
            + ")")

    def symbol_of(package: str, exports: tuple, *candidates: str) -> str:
        for symbol in candidates:
            if symbol in exports:
                return symbol
        raise dsh_contract.ContractMalformed(
            f"the contract's host.apis[{package}].exports declares no symbol {candidates[0]} "
            f"(declared: {list(exports)})")

    yaml_package, _ = package_exporting("load")
    include_package, include_exports = package_exporting("entryListSchema")
    loader_package, loader_exports = package_exporting("evaluate", "isJsExpr")
    cordis_package, cordis_exports = package_exporting("resolveConfig")

    # The group row's semantics (G-02/G-03). `builtin_group_name` is injected as a
    # JSON string literal because the probe compares `row.name` against it; the
    # two loader rules are injected as JS booleans, and a contract that declares
    # them non-boolean is a contract defect, not something to coerce.
    builtin_group_name = _fact("_builtin_group_name")
    if not isinstance(builtin_group_name, str) or not builtin_group_name:
        raise dsh_contract.ContractMalformed(
            "the contract's host.row_contract.builtin_group_name must be a "
            f"non-empty string (declared: {builtin_group_name!r})")
    group_flags = {
        "__GROUP_DISABLED_SHORT_CIRCUIT__": _fact("_group_disabled_short_circuit"),
        "__GROUP_ANCESTOR_INHERITED__": _fact("_group_ancestor_inherited"),
    }
    for placeholder, value in group_flags.items():
        if not isinstance(value, bool):
            raise dsh_contract.ContractMalformed(
                f"the contract's host.row_contract declaration for {placeholder} "
                f"must be a boolean (declared: {value!r})")

    replacements = {
        "__YAML_PACKAGE__": yaml_package,
        "__INCLUDE_PACKAGE__": include_package,
        "__LOADER_PACKAGE__": loader_package,
        "__CORDIS_PACKAGE__": cordis_package,
        "__ENTRY_LIST_SCHEMA__": symbol_of(include_package, include_exports,
                                           "entryListSchema"),
        "__EVALUATE__": symbol_of(loader_package, loader_exports, "evaluate"),
        "__IS_JS_EXPR__": symbol_of(loader_package, loader_exports, "isJsExpr"),
        "__RESOLVE_CONFIG__": symbol_of(cordis_package, cordis_exports,
                                        "resolveConfig"),
        "__GROUP_NAME__": json.dumps(builtin_group_name),
        **{placeholder: ("true" if value else "false")
           for placeholder, value in group_flags.items()},
    }
    # One pass, not a loop of `.replace()`: `__GROUP_NAME__` is substituted with a
    # contract-supplied STRING, and a value that happened to contain another
    # placeholder's spelling would otherwise be rewritten by the replacements
    # still to come.
    rendered = re.sub(
        r"__[A-Z0-9_]+__",
        lambda match: replacements.get(match.group(0), match.group(0)),
        PROBE_SCRIPT)
    leftover = sorted(set(re.findall(r"__[A-Z0-9_]+__", rendered)))
    if leftover:
        raise dsh_contract.ContractMalformed(
            f"probe script placeholders not resolved: {leftover}")
    return rendered


# ── the probe run ───────────────────────────────────────────────────────────
def _stderr_head(text: str, lines: int = 6) -> str:
    """First non-empty stderr lines — where a Node/V8 fatal error states itself."""
    head = [line for line in (text or "").splitlines() if line.strip()][:lines]
    return " | ".join(head)


def _load_preset_renderer():
    root = Path(__file__).resolve().parents[3]
    spec = importlib.util.spec_from_file_location(
        "spg_composition_merge", root / "adapters/dsh/composition_merge.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _runner_environment(install: dict, home: Path) -> dict:
    import dsh_contract

    environment = os.environ.copy()
    environment[_fact("_home_env")] = str(home)
    environment.pop(dsh_contract.get("host.planes.env.profile_dir"), None)
    flag = dsh_contract.get("host.planes.asar.runner.flag")
    if (install.get("runner") or {}).get("electron_run_as_node"):
        environment[flag] = "1"
    else:
        environment.pop(flag, None)
    return environment


def _node_version(node, install):
    home = None
    try:
        home = _make_scratch_dir("spg-dsh-version-home-")
        version = subprocess.run([node, "--version"], capture_output=True,
                                 text=True, encoding="utf-8", errors="replace",
                                 env=_runner_environment(install, home), timeout=30)
        return (version.stdout or "").strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        _remove_scratch_dir(home)


def _run_probe(node: str, install: dict, compositions: Sequence[Path],
               root: Path, timeout: int) -> dict:
    """Run the Node probe once for every composition; return its report.

    The child always inherits this process's environment with ``DSH_HOME``
    redirected to the isolated temp directory — the environment is never
    replaced wholesale, because a stripped environment (no ``SystemRoot``/
    ``PATH``) aborts Node outright and would turn every run into a spurious
    ``NOT_RUN``.

    Returns ``{"status", "reason", "report", "stdout", "stderr",
    "isolation": {"temp_home", "home_writes", "mechanism"}}``.
    """
    scratch = None
    home = None
    result = {
        "status": VERDICT_NOT_RUN,
        "reason": "",
        "report": None,
        "stdout": "",
        "stderr": "",
        "isolation": {
            "temp_home": None,
            "home_writes": None,
            "mechanism": (
                "subprocess DSH_HOME redirected to a freshly created empty temp "
                "directory, removed afterwards; `home_writes` is this run's "
                "entry count of THAT directory (empty by construction), so it "
                "proves zero writes to the isolated home — it is not a global "
                "no-write proof (module imports and a read-only "
                "<home-var>/<profiles-dir> probe still happen outside it). "
                "M7.7 (a) precedent, FEAT-015/016"),
        },
    }
    try:
        scratch = _make_scratch_dir("spg-dsh-compat-")
        home = _make_scratch_dir("spg-dsh-compat-home-")
    except OSError as exc:
        result["reason"] = f"cannot create the probe scratch directory: {exc}"
        _remove_scratch_dir(scratch)
        _remove_scratch_dir(home)
        return result

    result["isolation"]["temp_home"] = home.as_posix()
    output_path = scratch / "report.json"
    try:
        request = _probe_request(install, compositions, output_path)
        script = _render_probe_script()
    except Exception as exc:  # noqa: BLE001 — classified, never a stack
        # The probe facts come from the contract (`host.apis` and the declared
        # composition/globs). A failure here is the contract failing to supply
        # them — a product defect, NOT an environment gap — so it gets its own
        # status instead of the ambient `NOT_RUN` it used to share (CODE R0 F-03).
        result["status"] = PROBE_STATUS_CONTRACT_FAIL
        result["reason"] = (
            f"the dsh host contract could not supply the probe facts: "
            f"{type(exc).__name__}: {exc} — this is a contract defect, not a "
            f"missing environment; repair the contract's `host.apis` entries "
            f"(each needs a non-empty `exports` list)")
        _remove_scratch_dir(scratch)
        _remove_scratch_dir(home)
        return result
    child_env = _runner_environment(install, home)
    try:
        completed = subprocess.run(
            [node, "--input-type=module", "--eval", script],
            cwd=str(root),
            env=child_env,
            input=json.dumps(request, ensure_ascii=False),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        result["reason"] = f"probe could not run: {type(exc).__name__}: {exc}"
        _remove_scratch_dir(scratch)
        _remove_scratch_dir(home)
        return result

    result["stdout"] = completed.stdout or ""
    result["stderr"] = completed.stderr or ""
    result["isolation"]["home_writes"] = _count_entries(home)

    raw = None
    try:
        raw = output_path.read_text(encoding="utf-8")
    except OSError:
        raw = None
    _remove_scratch_dir(scratch)
    _remove_scratch_dir(home)

    if raw is None:
        result["reason"] = (
            f"probe produced no report (exit {completed.returncode}): "
            f"{_stderr_head(completed.stderr) or 'no stderr'}")
        return result
    try:
        report = json.loads(raw)
    except ValueError as exc:
        result["reason"] = f"probe report is not JSON: {exc}"
        return result
    result["report"] = report
    if not report.get("ok"):
        result["reason"] = (
            f"probe could not build the oracle from the installed harness: "
            f"{report.get('error')}")
        return result
    result["status"] = "OK"
    return result


# ── aggregation ─────────────────────────────────────────────────────────────
#: Max unverified-disclosure lines one surface prints before summarising the
#: remainder. One constant, so the three surfaces (Check 28v section, the
#: `check-dsh-preset-compat` CLI, `--json`-less human output) cannot drift apart
#: in either prefix or cap (F-08).
DISCLOSURE_LIMIT = 10


def emit_disclosures(report: dict, stream, *, prefix: str = "│  ",
                     indent: str = "│    ") -> None:
    """Print the report's unverified disclosure lines, uniformly (F-08).

    Called only under the verdicts that own a disclosure face: `PASS` (a
    partially verified run) and `NOT_RUN` (nothing verified). Under `FAIL` the
    findings are the screen's content; repeating the unverified rows there adds
    noise without changing the action.
    """
    lines = report.get("unverified") or []
    for line in lines[:DISCLOSURE_LIMIT]:
        print(f"{prefix}[NOT_RUN] {line}", file=stream)
    if len(lines) > DISCLOSURE_LIMIT:
        print(f"{indent}... and {len(lines) - DISCLOSURE_LIMIT} more unverified "
              f"item(s) — see the machine-readable report", file=stream)


def _informational_details(report: dict) -> list:
    """Detail lines about rows that were neither verified nor left unverified.

    A row that never STARTED (`DISABLED_INHERITED`) is not part of the trust
    surface — the probe counts it in `inherited_disabled`, not in `enabled` — so
    it carries no `[NOT_RUN]` disclosure. It must not vanish either (F-01): its
    own line is printed under the verdicts that show detail, next to the
    `inherited-disabled rows:` count every surface already reports.

    **Selection is an explicit whitelist** (`kind in INFO_KINDS`), never a
    residual. The residual form this replaced
    (`kind ∉ FINDING_KINDS ∪ UNVERIFIED_KINDS ∧ kind ≠ "PASS"`, F-R1-03) filed
    every unknown or future kind here silently — a new probe diagnostic would
    have printed as an innocuous `[INFO]` line and changed nothing. A kind in no
    declared table is now caught by :func:`_assert_report_kinds_declared`; this
    function never has to guess one.
    """
    _assert_report_kinds_declared(report)
    lines = []
    for entry in report["compositions"]:
        for row in entry["rows"]:
            if _classify_row(row) != CATEGORY_INFO:
                continue
            lines.append(f"{entry['path']}: row \"{row.get('row')}\" "
                         f"({row.get('name') or 'unnamed'}) [{row.get('kind')}] "
                         f"{row.get('message')}")
    return lines


def _informational_details_fail_soft(report: dict) -> list:
    """:func:`_informational_details` with the G-18 report guard degraded.

    FIX-323 / F-01: the two standalone report faces used to call
    :func:`_informational_details` unconditionally BEFORE the FAIL branch was
    rendered, and its first line (:func:`_assert_report_kinds_declared`)
    raises on an undeclared kind — so a run that had already decided FAIL
    escaped as a raw ``ValueError`` and the readable report (verdict + issue
    list) was lost. Report completeness wins: the machine-readable layer keeps
    its fail-loud guard (G-18 is unchanged — see
    ``test_the_report_level_self_check_raises_on_an_undeclared_kind``), but a
    face whose job is to RENDER the report degrades the tripped guard to a
    finding line instead of crashing.
    """
    try:
        return _informational_details(report)
    except ValueError as exc:
        return [f"row-kind declaration guard tripped while selecting the "
                f"[INFO] face — treat this as a finding: {exc}"]


def _unverified_disclosure(entry: dict, row: dict) -> str:
    """One on-screen line for a row that was NOT verified by any schema (L3).

    Structured (`kind in UNVERIFIED_KINDS`), never a substring test on the
    message: the message text is a wording choice, the kind is the fact.
    """
    kind = row.get("kind") or "UNKNOWN"
    name = row.get("name") or "unnamed"
    return (f'{entry["path"]}: row "{row.get("row")}" ({name}) '
            f"[{kind}] — NOT verified: {row.get('message')}")


def _reason_histogram(coverage: dict) -> str:
    """The `NO_SCHEMA=5, BUILTIN=2` tail of a verdict reason.

    File-level facts are deliberately not in this histogram (see the report
    skeleton in `check_dsh_preset_compat`), so the empty case says exactly that
    rather than implying a key.
    """
    reasons = coverage.get("unverified_reasons") or {}
    if not reasons:
        return "no unverified row"
    return ", ".join(f"{kind}={count}" for kind, count in sorted(reasons.items()))


def _composition_entry(payload: dict, root: Path) -> dict:
    try:
        display = Path(payload["path"]).relative_to(root).as_posix()
    except (KeyError, ValueError):
        display = str(payload.get("path"))
    return {
        "path": display,
        "status": payload.get("status") or "OK",
        "error": payload.get("error") or "",
        "enabled": int(payload.get("enabled") or 0),
        "checked": int(payload.get("checked") or 0),
        "ctx_members_used": list(payload.get("ctx_members_used") or []),
        "inherited_disabled": int(payload.get("inherited_disabled") or 0),
        # Rows under a group whose `disabled` expression threw: the mount is
        # rejected, so they cannot be known to start. Their own counter, kept
        # apart from `inherited_disabled`, because "never starts" and "could not
        # be determined" are different facts (G03-b).
        "inherited_unverified": int(payload.get("inherited_unverified") or 0),
        # FEAT-102: rows whose module was reachable only through the CLI
        # package's own context (the second resolution plane dsh 0.2 uses for
        # host packages). Kept visible so a PASS never hides which authority
        # supplied the schema.
        "fallback_rows": int(payload.get("fallback_rows") or 0),
        "rows": list(payload.get("rows") or []),
    }


def _aggregate_composition(item: dict, root: Path, report: dict,
                           coverage: dict) -> list:
    """Fold one probed composition into ``report``; return its findings.

    Row classification lives here so the verdict function stays a verdict
    function: `FINDING_KINDS` become findings, `UNVERIFIED_KINDS` become the
    disclosed unverified half of the trust surface, `PASS` becomes a detail
    line. The outcomes are disjoint by construction, which is what makes
    "every **enabled** row is accounted for exactly once" checkable (G01-b):
    ``rows_verified + rows_unverified == rows_enabled``, with the rows the walk
    could not evaluate (import failures, inherited-disabled) counted in neither
    half — the probe does not count them in ``enabled`` either.
    """
    failures = []
    entry = _composition_entry(item, root)
    report["compositions"].append(entry)
    report["rows_enabled"] += entry["enabled"]
    report["rows_checked"] += entry["checked"]
    report["rows_inherited_disabled"] += entry["inherited_disabled"]
    report["rows_inherited_unverified"] += entry["inherited_unverified"]
    report["rows_resolved_via_cli_fallback"] += entry["fallback_rows"]
    coverage["rows_enabled"] += entry["enabled"]
    coverage["rows_verified"] += entry["checked"]
    if entry["status"] == "UNREADABLE":
        # Not one row of this file could be read, so there is no enabled row to
        # account for (`rows_enabled` stays 0 — the probe cannot know how many
        # rows the file had). The composition itself is the unverified fact, and
        # it is disclosed on the same `unverified` channel the row-level
        # disclosures use, so every surface shows it (F-02).
        coverage["unreadable_compositions"] += 1
        line = (f"{entry['path']}: composition could not be read "
                f"({entry['error']}) — rows NOT verified")
        report["unverified"].append(line)
        report["details"].append(line)
        return failures
    if entry["status"] == "PARSE_ERROR":
        failures.append(
            f"{entry['path']}: not a valid entry list — {entry['error']}")
        return failures
    if entry["enabled"] == 0 and entry["inherited_disabled"] == 0:
        # F4: a discovered composition whose every row is disabled mounts
        # nothing. That is a real user-facing outcome, so it is disclosed
        # — but as [INFO], not [WARN]: the quick-scan reader counts
        # `[WARN]` as an issue token while this does not increment the
        # engine's gate count, and the two faces must not disagree.
        report["details"].append(
            f"{entry['path']}: composition declares no enabled rows — this "
            f"preset would mount nothing")
    for row in entry["rows"]:
        kind = row.get("kind")
        category = _classify_row(row)
        if category == CATEGORY_UNKNOWN:
            # G-18 fail-loud: the probe reported a diagnostic this module has not
            # placed in the trust surface. It is a finding with its own message,
            # never a silent `[INFO]` line (F-R1-03) and never a crash — the
            # report still has to come out.
            failures.append(
                f"{entry['path']}: row \"{row.get('row')}\" "
                f"({row.get('name') or 'unnamed'}): undeclared row kind "
                f"{kind!r} — add it to FINDING_KINDS, UNVERIFIED_KINDS, "
                f"INFO_KINDS or PASS_KIND (G-18 classification self-check)")
        elif category == CATEGORY_FINDING:
            failures.append(
                f"{entry['path']}: row \"{row.get('row')}\" "
                f"({row.get('name') or 'unnamed'}): {row.get('message')}")
        elif category == CATEGORY_UNVERIFIED:
            # L3: an enabled row that no schema could check is disclosed on
            # BOTH faces — its own `[NOT_RUN]` line, and the
            # `unverified_reasons` histogram the verdict reasons quote.
            line = _unverified_disclosure(entry, row)
            report["unverified"].append(line)
            coverage["rows_unverified"] += 1
            coverage["unverified_reasons"][kind] = (
                coverage["unverified_reasons"].get(kind, 0) + 1)
            report["details"].append(line)
        elif category == CATEGORY_PASS:
            report["details"].append(
                f"{entry['path']}: row \"{row.get('row')}\" {row.get('name')} OK")
        else:
            report["details"].append(
                f"{entry['path']}: row \"{row.get('row')}\" {row.get('name')} "
                f"[{kind}] {row.get('message')}")
    return failures


def _resolve_verdict(report: dict, failures: list, plane: str,
                     oracle_label: str) -> None:
    """Set ``verdict`` and ``reason`` on ``report`` (design §4.6 three states).

    The order of the branches is the contract, not an accident:

    1. a finding is `FAIL` — a rejected row is an actionable defect, and
       degrading it to "unverified" would trade one wrong verdict for another;
    2. nothing enabled (or nothing discovered) is `NOT_RUN`, with the cause
       named per composition state (unreadable file / all rows disabled /
       nothing discovered);
    3. **enabled rows but zero comparisons is `NOT_RUN`** (G01-a, L1) — a green
       verdict here is the exact defect this module exists to prevent;
    4. otherwise `PASS`, and only because at least one row really was compared;
       its sentence carries the denominator so a partially verified run cannot
       read as a fully verified one (G01-d).
    """
    coverage = report["coverage"]
    if failures:
        report["verdict"] = VERDICT_FAIL
        report["reason"] = (
            f"{len(failures)} preset composition row(s) rejected by the plugin "
            f"set resolved from {plane} ({oracle_label})")
    elif not report["compositions"] or report["rows_enabled"] == 0:
        report["verdict"] = VERDICT_NOT_RUN
        if not report["compositions"]:
            report["reason"] = (
                "no enabled preset row could be validated — nothing was "
                "verified (fail-closed: never reported as PASS)")
        elif coverage["unreadable_compositions"]:
            # F-06: nothing is enabled here because the composition could not
            # be READ, not because its rows are disabled. Asserting "every row
            # is disabled … would mount nothing" about a file we never opened
            # names the wrong cause; the read failure is the reason.
            report["reason"] = (
                f"no preset row could be validated — "
                f"{coverage['unreadable_compositions']} composition(s) could not "
                f"be read, so their rows were NOT verified: "
                + "; ".join(line for line in report["unverified"])
                + " (fail-closed: never reported as PASS)")
        else:
            # F4: no row of this composition is enabled, so the preset mounts
            # nothing. Named explicitly instead of a generic "nothing verified".
            #
            # FIX-311: "no enabled row" has TWO causes and they are NOT the same
            # fact. Either the rows that exist are disabled (they provably never
            # start), or there is no plugin row to enable at all — a composition
            # whose only record is a group row (G-02): a group IS structure, it
            # mounts its children and nothing else, so a childless group has no
            # mount to lose. Asserting "every row is disabled" over the second
            # case would state a fact nothing measured, and
            # `rows_inherited_disabled` can read 0 in both cases — so the test is
            # on whether any disabled row was actually observed.
            if report["rows_inherited_disabled"] or report["rows_enabled"]:
                report["reason"] = (
                    f"no enabled preset row could be validated — every row of "
                    f"{len(report['compositions'])} composition(s) is disabled "
                    f"({report['rows_inherited_disabled']} inherited from a "
                    f"disabled ancestor"
                    + (f", {report['rows_inherited_unverified']} under an ancestor "
                       f"whose disabled expression threw"
                       if report.get("rows_inherited_unverified") else "")
                    + "), so this preset would mount nothing")
            else:
                report["reason"] = (
                    f"no enabled preset row could be validated — the "
                    f"{len(report['compositions'])} discovered composition(s) "
                    f"declare no plugin row at all, so this preset would mount "
                    f"nothing")
    elif report["rows_checked"] == 0:
        report["verdict"] = VERDICT_NOT_RUN
        report["reason"] = (
            f"rows_verified 0 of {report['rows_enabled']} enabled row(s) — "
            f"NOT verified: no enabled row's config could be compared against "
            f"a schema ({_reason_histogram(coverage)}); fail-closed: a run that "
            f"verified nothing is never reported as PASS")
    else:
        report["verdict"] = VERDICT_PASS
        report["reason"] = (
            f"verified {report['rows_checked']} of {report['rows_enabled']} "
            f"enabled row(s) against the plugin set resolved from {plane} "
            f"({oracle_label}); {len(report['compositions'])} composition(s) "
            f"checked")
        if coverage["rows_unverified"]:
            report["reason"] += (
                f"; {coverage['rows_unverified']} enabled row(s) NOT verified "
                f"({_reason_histogram(coverage)}) — disclosed as [NOT_RUN]")


def _profile_environment(env, isolated_home, use_host_profile, *, install, compositions, which):
    """Resolve the caller's profile authority before doing any host discovery."""
    import dsh_contract

    environment = dict(os.environ if env is None else env)
    home_key = _fact("_home_env")
    profile_key = dsh_contract.get("host.planes.env.profile_dir")
    ambient_home = _env_text(environment, home_key)
    if isolated_home is None:
        if env is None and not use_host_profile and (ambient_home or _env_text(environment, profile_key)):
            # Choosing an installation or a preset does not authorize enumerating
            # an inherited profile, even as a fallback plane for missing packages.
            environment.pop(home_key, None)
            environment.pop(profile_key, None)
            install_keys = (_fact("_install_dir_env"), _fact("_node_modules_env"),
                            dsh_contract.get("host.planes.env.desktop_app_dir"))
            if install is not None or any(_env_text(environment, key) for key in install_keys):
                return environment, None
            if compositions is not None and which("dsh"):
                return environment, None
            reason = ("profile discovery needs an explicit --isolated-home DIR "
                      "or --use-host-profile to read the configured host profile")
            if compositions is not None or not _env_text(environment, "PATH"):
                reason = f"installed dsh not available from the install settings or PATH. {reason}"
            return None, reason
        return environment, None

    expected = Path(isolated_home)
    if use_host_profile or not expected.is_absolute() or ".." in expected.parts:
        return None, "isolated profile discovery requires one absolute temporary home"
    if ambient_home and Path(ambient_home) != expected:
        return None, f"{home_key} differs from the explicitly assigned isolated home"
    try:
        fallback = dsh_contract.get("host.env.write_side.fallback").split("/")[-1]
        protected = Path.home() / fallback
        if expected.is_relative_to(protected) or protected.is_relative_to(expected):
            return None, "isolated home overlaps the user's profile"
        actual = expected.resolve(strict=True)
        if actual != expected or not actual.is_dir():
            return None, "isolated home must name the assigned directory directly"
    except (OSError, RuntimeError) as error:
        return None, f"could not verify the assigned isolated home: {error}"
    environment[home_key] = str(actual)
    environment.pop(profile_key, None)
    return environment, None


def check_dsh_preset_compat(root: Optional[os.PathLike] = None,
                            compositions: Optional[Iterable[os.PathLike]] = None,
                            env: Optional[dict] = None,
                            which=shutil.which,
                            node: Optional[str] = None,
                            timeout: int = DEFAULT_PROBE_TIMEOUT,
                            install: Optional[dict] = None,
                            probe_runner=None, *, isolated_home=None,
                            use_host_profile=False) -> dict:
    """Validate every preset composition against the installed harness schemas.

    Parameters are test seams: ``which``/``node`` override the executable
    lookup, ``install`` injects a discovered install, ``env`` replaces the
    process environment as an explicit host context, ``probe_runner`` replaces
    the Node probe call. Isolated callers supply their independently assigned
    temporary home; automatic checks require consent to use an inherited profile.
    Returns the aggregate report consumed by ``check-governance`` Check 28v
    and by the ``check-dsh-preset-compat`` subcommand.
    """
    probe_runner = _run_probe if probe_runner is None else probe_runner
    # FEAT-113 S2 (design §5.2): an EXPLICIT root (the CLI's `--root`, the
    # doctor's project face) is the caller's deliberate tree and is walked
    # whole; only the DEFAULT face (no root passed — Check 28v, `run_cli`,
    # `emit_check_section`) narrows to the contract's declared discovery
    # roots. The distinction is made before `root` is normalized away.
    root_explicit = root is not None
    root = Path(root) if root is not None else Path(__file__).resolve().parents[3]
    report = {
        "verdict": VERDICT_NOT_RUN,
        "reason": "",
        "issues": [],
        "details": [],
        "install": {},
        # FEAT-102: which delivery face this host uses (`native` declarations vs
        # the legacy user-root directory). Reported, never inferred from a
        # version string.
        "protocol": "unknown",
        "isolation": {"temp_home": None, "home_writes": None, "mechanism": ""},
        "compositions": [],
        "rows_enabled": 0,
        "rows_checked": 0,
        "rows_inherited_disabled": 0,
        # G03-b / FIX-311: rows under a group whose `disabled` expression threw.
        # Separate from `rows_inherited_disabled` on purpose — they are the rows
        # the guard CANNOT make a statement about, so they are counted on the
        # unverified channel (`coverage.rows_unverified`) instead of the
        # "known not to start" one.
        "rows_inherited_unverified": 0,
        # FEAT-102: rows validated through the CLI plane fallback (host
        # packages the profile mirror does not carry).
        "rows_resolved_via_cli_fallback": 0,
        # G01-b: the trust surface, made visible. `rows_verified` is the same
        # fact as `rows_checked` (kept for the two readers that already spell
        # it that way); the unverified half is what the verdicts below turn on.
        # `unverified_reasons` is a histogram **of rows**, so it never carries a
        # file-level key: an unreadable composition's row count is unknowable
        # (its probe entry reports `enabled: 0`), and a `UNREADABLE=0` bucket
        # would read as "no unreadable composition" (F-03). That fact has its
        # own counter instead.
        "coverage": {
            "rows_enabled": 0,
            "rows_verified": 0,
            "rows_unverified": 0,
            "unverified_reasons": {},
            "unreadable_compositions": 0,
        },
        # Disclosure lines shown as `[NOT_RUN]` by every output surface: one per
        # enabled row no schema could check, plus one per composition that could
        # not be read at all (F-02).
        "unverified": [],
    }

    # The declared facts are read inside this function's scope (through the
    # lazily-resolving accessors), and a contract that cannot supply them is a
    # verdict, not a crash (design §2.5.1, CODE R0 F-02/F-03):
    #
    #   * `ContractUnreadable` — the contract is absent or unreadable. That is
    #     an *environment* fact, so it degrades to `NOT_RUN`, which never counts
    #     as a gate issue.
    #   * `ContractMalformed` / `ContractSchemaUnknown` — the contract is present
    #     but wrong. That is a **product defect** and MUST NOT be downgraded to
    #     `NOT_RUN`, so it is reported as `FAIL`.
    #
    # Both messages carry the exception class plus the offending field/path, so
    # the remediation is actionable without a stack trace. The composition
    # discovery is inside the same try: it reads `host.home.composition_globs`,
    # which is a declared fact like any other.
    try:
        # This renders only local contract facts; it neither imports host
        # packages nor starts Node. A malformed probe contract remains a
        # product FAIL even when compositions, the install or Node are absent.
        # Use the probe's own renderer so the preflight cannot drift from it.
        _render_probe_script()
        env, refusal = _profile_environment(env, isolated_home, use_host_profile,
                                            install=install, compositions=compositions, which=which)
        if refusal:
            report["reason"] = refusal
            if isolated_home is not None:
                report.update(verdict=VERDICT_FAIL, issues=[refusal])
            return report
        scan: dict = {}
        if compositions is None:
            if root_explicit:
                # The caller's explicit tree (design §5.2: `--root` 传入时才扫
                # 任意根) — walked whole, still bounded by the default budget.
                paths = discover_compositions(root, report=scan)
            else:
                # FEAT-113 S2 (design §5.2): the DEFAULT face walks the
                # contract's declared discovery roots under the package root
                # instead of the whole repository tree — the shipped
                # compositions live in two payload directories, and the whole
                # -tree walk paid ~7k directories (and every sandbox copy the
                # skip policy then had to prune) for one file.
                paths, scan = _scan_declared_roots(root)
            # FIX-484: the bounded walk discloses what it declined to enter, so
            # a scan that skipped a junction or an unreadable entry shows up on
            # this report instead of vanishing into the tree. `scan` is either
            # one walk's counters or the S2 aggregate over the declared roots
            # (same keys; `roots`/`excluded_by_name` document the aggregation).
            report["scan"] = dict(scan)
            if scan["skipped_reparse_points"] or scan["skipped_errors"]:
                report["details"].append(
                    f"composition scan: {scan['skipped_reparse_points']} reparse "
                    f"point(s)/symlink(s) not followed, {scan['skipped_errors']} "
                    f"unreadable entries skipped ({scan['dirs']} dir(s), "
                    f"{scan['entries']} entries, {scan['elapsed']:.3f}s)")
            if scan.get("excluded_by_name"):
                # Design §5.2: a declared fragment excluded at the discovery
                # layer leaves one disclosure line, so it can never silently
                # read as "no fragment exists".
                report["details"].append(
                    f"composition scan: {scan['excluded_by_name']} file(s) "
                    f"excluded by discovery.exclude_names "
                    f"({', '.join(_fact('_discovery_exclude_names'))}) — "
                    f"a fragment is not a composition")
        else:
            paths = [Path(item) for item in compositions]
        paths = [path if path.is_absolute() else root / path for path in paths]
        import dsh_contract
        package_root = Path(__file__).resolve().parents[3]
        render_shipped = (compositions is None and root.resolve() == package_root
                          and (package_root / dsh_contract.get("own.overlay.path")).is_file())
        if not paths and not render_shipped:
            where = (f", walked the declared discovery roots "
                     f"{', '.join(_fact('_discovery_roots'))}"
                     if not root_explicit else "")
            report["reason"] = (
                f"no preset composition found under {root.as_posix()}{where} "
                f"(looked for {' and '.join(_fact('_composition_globs'))})")
            return report

        install_probe = (install if install is not None
                         else locate_dsh_install(env=env, which=which))
        report["install"] = dict(install_probe)
        if install_probe.get("status") != "OK":
            report["reason"] = (
                f"installed dsh not available — composition schemas cannot be "
                f"validated: {install_probe.get('reason')}")
            report["details"].append(report["reason"])
            return report

        desktop = (install_probe.get("runner") or {}).get("electron_run_as_node")
        node_path = install_probe["runner"].get("program") if desktop else node or which("node")
        report["install"]["node"] = node_path
        if not node_path:
            report["reason"] = (
                "node executable not found for the selected plane — the installed harness's own "
                "YAML dialect and Config schemas cannot be reached without it")
            report["details"].append(report["reason"])
            return report
        report["install"]["node_version"] = _node_version(node_path, install_probe)

        if render_shipped:
            renderer = _load_preset_renderer()
            try:
                product = renderer.derive_preset(package_root, plane=install_probe.get("selected_plane"), env=env)
            except renderer.RenderRefused as exc:
                report.update(verdict=VERDICT_FAIL, reason=str(exc), issues=[str(exc)])
                return report
            with tempfile.TemporaryDirectory(prefix="spg-rendered-preset-") as temp:
                composition = Path(temp) / "agent.cordis.yml"
                composition.write_bytes(product["composition"].encode("utf-8"))
                report["render_provenance"] = product["provenance"]
                probe = probe_runner(node_path, install_probe, [*paths, composition], root, timeout)
                for item in (probe.get("report") or {}).get("files", []):
                    if item.get("path") == str(composition):
                        item["path"] = "derived/agent.cordis.yml"
        else:
            probe = probe_runner(node_path, install_probe, paths, root, timeout)
        if probe["status"] == PROBE_STATUS_CONTRACT_FAIL:
            # The contract itself could not supply the probe facts: a product
            # defect, never an environment gap (CODE R0 F-03).
            report["verdict"] = VERDICT_FAIL
            report["reason"] = probe["reason"]
            report["issues"] = [probe["reason"]]
            report["details"].append(probe["reason"])
            return report
    # FIX-484: the walk hit one of its own ceilings, so it knows it did not see
    # the whole tree. Nothing it did reach may be called validated: the verdict
    # is `NOT_RUN` (never `PASS`), the counters go on the report under `scan`,
    # and the reason carries the `SCAN_OVERFLOW` token so a reader can tell a
    # capped scan apart from "no dsh installed". This must be caught before the
    # generic handler below, which would file it as a contract failure.
    except CompositionScanOverflow as exc:
        counters = exc.counters
        report["scan"] = dict(counters)
        report["verdict"] = VERDICT_NOT_RUN
        report["reason"] = (
            f"SCAN_OVERFLOW: composition discovery exceeded its budget "
            f"(dirs={counters.get('dirs')}, entries={counters.get('entries')}, "
            f"skipped_reparse_points={counters.get('skipped_reparse_points')}, "
            f"skipped_errors={counters.get('skipped_errors')}, "
            f"max_depth_hit={counters.get('max_depth_hit')}, "
            f"elapsed={float(counters.get('elapsed') or 0.0):.3f}s) — no "
            f"composition was validated (NOT_RUN, never PASS)")
        report["details"].append(report["reason"])
        return report
    # `_contract_failure_types()` can raise nothing (it returns None when the
    # accessor module itself is missing), which matters here: a raise inside an
    # `except` clause escapes as a fresh traceback instead of a verdict.
    except Exception as exc:  # noqa: BLE001 — classified below
        return _contract_failure_report(report, exc)

    report["isolation"] = probe["isolation"]
    payload = probe.get("report") or {}
    if "oracle_packages" in payload:
        report["install"]["oracle_packages"] = dict(payload["oracle_packages"])
    if payload.get("resolutionAnchor"):
        report["install"]["resolution_anchor"] = payload["resolutionAnchor"]
    if probe["status"] != "OK":
        report["reason"] = probe["reason"]
        report["details"].append(probe["reason"])
        report["details"].extend(
            line for line in (probe["stderr"] or "").splitlines() if line.strip())
        return report

    payload = probe["report"]
    # Never trust a report that did not build its oracle: an unbuilt oracle
    # means nothing was validated, which is NOT_RUN, never an empty PASS.
    if not payload.get("ok"):
        report["reason"] = (
            f"probe could not build the oracle from the installed harness: "
            f"{payload.get('error')}")
        report["details"].append(report["reason"])
        return report
    report["install"]["probe_versions"] = dict(payload.get("probe") or {})
    resolved = report["install"].get("oracle_packages") or {}
    report["details"].append(
        "resolved plane: " + (report["install"].get("source") or "-")
        + " -> " + (report["install"].get("node_modules") or "-"))
    report["details"].append(
        "oracle packages: " + ", ".join(
            f"{name}@{entry.get('version') or '?'} ({entry.get('path') or '?'})"
            for name, entry in sorted(resolved.items())))
    cli = report["install"].get("cli_package") or {}
    report["details"].append(
        f"installed CLI package {cli.get('version') or '?'} "
        f"({cli.get('path') or '?'}) — informational only; a row's schema comes "
        f"from the oracle packages above, not from the CLI version")
    for other in report["install"].get("other_planes") or []:
        differing = {
            name: (entry.get("version"), other["oracle_versions"].get(name))
            for name, entry in resolved.items()
            if other["oracle_versions"].get(name) != entry.get("version")
        }
        label = (f"other plane {other['plane']} ({other['node_modules']})")
        if differing:
            report["details"].append(
                f"[SKEW] {label} carries DIFFERENT oracle versions: "
                + ", ".join(f"{n}: using {a} vs {b}" for n, (a, b) in sorted(differing.items()))
                + " — validated against the plane named above")
        else:
            report["details"].append(f"{label} carries the same oracle versions")
    failures = []
    for item in payload.get("files") or []:
        failures.extend(_aggregate_composition(
            item, root, report, report["coverage"]))

    report["issues"] = failures
    if (install_probe.get("runner") or {}).get("electron_run_as_node"):
        registry = payload.get("registry_package")
        install_probe = dict(install_probe, registry_package=registry,
                             protocol="native" if registry else "legacy")
        report["install"].update(registry_package=registry, protocol=install_probe["protocol"])
    protocol = install_probe.get("protocol") or "unknown"
    report["protocol"] = protocol
    registry = install_probe.get("registry_package") or {}
    if protocol == "native":
        report["details"].append(
            f"delivery protocol: native declarations ({_fact('_registry_package')}@"
            f"{registry.get('version') or '?'} installed) — the preset is derived at boot; "
            "row checks use the composition and installation identified in this report")
    elif protocol == "legacy":
        report["details"].append(
            "delivery protocol: legacy user-root directory (no agent-presets registry "
            "package in the installed plane)")
    else:
        # CODE R0 F7: `unknown` must not borrow the legacy wording — the two
        # verdicts point at different remediations.
        report["details"].append(
            "delivery protocol: unknown — could not determine whether this host "
            "reads a user-root directory or natively declared presets")
    fallback = report["install"].get("fallback_anchor")
    if fallback:
        anchor_source = report["install"].get("fallback_anchor_source")
        label = f"{fallback}" + (f"; anchor source: {anchor_source}" if anchor_source else "")
        if report["rows_resolved_via_cli_fallback"]:
            report["details"].append(
                f"{report['rows_resolved_via_cli_fallback']} row(s) resolved through the CLI "
                f"package's own context ({label}) — the profile plane does not carry them")
        elif protocol == "native":
            report["details"].append(
                f"CLI-plane fallback available ({label}) — no row needed it in this run")
    plane = install_probe.get("source") or "unknown plane"
    oracle_label = ", ".join(
        f"{name}@{entry.get('version') or '?'}"
        for name, entry in sorted(
            (report["install"].get("oracle_packages") or {}).items()))
    _resolve_verdict(report, failures, plane, oracle_label)
    return report


# ── CLI ─────────────────────────────────────────────────────────────────────
# ── render layer (kept here, not in the engine) ─────────────────────────────
# The engine's own R4 ratchet states it outright: "orchestration output belongs
# to the render layer". Check 28v therefore contributes a banner/footer pair to
# `_run_full_engine_checks` and nothing else — every line of its body is
# rendered here, so adding the check does not grow the monolith's print surface.
# The section title is declared in the contract (`own.checks.compat_section_title`,
# bound at the top of this module) so the render face has one source too.


def emit_check_section(stream=None) -> int:
    """Run the guard and print the whole framed Check 28v section.

    The engine contributes the call, not the output: its own R4 ratchet budgets
    print calls per function, and a new check must not spend that budget. The
    full rationale for the check is this module's docstring.

    Returns the section's gate issue count — a FAIL returns its finding count
    (the engine adds it to ``all_issues``); ``NOT_RUN`` and a partially verified
    PASS disclose and return 0, because an unverified fact must never read as a
    gate issue.
    """
    report = check_dsh_preset_compat()
    stream = sys.stdout if stream is None else stream
    title = _fact("_section_title")
    print(f"\n┌─ {title} {'─' * max(1, 60 - len(title))}┐",
          file=stream)
    install = report.get("install") or {}
    isolation = report.get("isolation") or {}
    oracle = ", ".join(
        f"{name}@{entry.get('version') or '?'}"
        for name, entry in sorted((install.get("oracle_packages") or {}).items()))
    print(f"│  resolution plane: {install.get('source') or 'not discovered'}",
          file=stream)
    print(f"│    resolved at: {install.get('node_modules') or '-'}", file=stream)
    print(f"│    oracle: {oracle or '(none resolved)'}", file=stream)
    cli = install.get("cli_package") or {}
    print(f"│    installed CLI {cli.get('version') or '?'} "
          f"(informational — a row's schema comes from the oracle packages "
          f"above, not from the CLI version)", file=stream)
    print(f"│    delivery protocol: {_protocol_line(report)}", file=stream)
    for other in install.get("other_planes") or []:
        print(f"│    other plane {other['plane']}: {other['node_modules']} "
              f"{other['oracle_versions']}", file=stream)
    print(f"│  compositions: {len(report['compositions'])}; "
          f"enabled rows: {report['rows_enabled']}; "
          f"schema-checked rows: {report['rows_checked']}; "
          f"NOT verified: {report['coverage']['rows_unverified']}; "
          f"inherited-disabled rows: {report.get('rows_inherited_disabled', 0)}; "
          f"unresolvable-inheritance rows: "
          f"{report.get('rows_inherited_unverified', 0)}; "
          f"isolated-home writes: {isolation.get('home_writes')}", file=stream)
    verdict = report["verdict"]
    if verdict == VERDICT_FAIL:
        print(f"│  [FAIL] {report['reason']}", file=stream)
        for issue in report["issues"][:10]:
            print(f"│    - {issue}", file=stream)
        if len(report["issues"]) > 10:
            print(f"│    ... and {len(report['issues']) - 10} more", file=stream)
        print("└──────────────────────────────────────────────────────┘", file=stream)
        return len(report["issues"])
    if verdict == VERDICT_NOT_RUN:
        # L2: a report that verified nothing renders as [NOT_RUN], never as
        # [PASS] — and the unverified items that produced that verdict are
        # listed underneath it instead of staying invisible.
        print(f"│  [NOT_RUN] {report['reason']}", file=stream)
        emit_disclosures(report, stream, prefix="│    ", indent="│    ")
        print("└──────────────────────────────────────────────────────┘", file=stream)
        return 0
    print(f"│  [PASS] {report['reason']}", file=stream)
    # G01-c (L3): the disclosure is driven by the structured `unverified` set,
    # not by a substring of a detail line (the old `if "NOT verified" in detail`
    # was the reason five NO_SCHEMA rows were unverified and invisible at once).
    # It carries one line per enabled row no schema could check **and** one per
    # composition that could not be read (F-02), so a partial PASS is never
    # silent about either.
    emit_disclosures(report, stream)
    print("└──────────────────────────────────────────────────────┘", file=stream)
    return 0


def cmd_check_dsh_preset_compat(args):
    """Run the installed preset compatibility check with options from the workflow CLI."""
    return run_cli(fail_on_issues=getattr(args, "fail_on_issues", False),
                   isolated_home=getattr(args, "isolated_home", None),
                   use_host_profile=getattr(args, "use_host_profile", False))


def run_cli(fail_on_issues: bool = False, stream=None, *, isolated_home=None,
            use_host_profile=False) -> int:
    """Render the standalone report for `verify_workflow check-dsh-preset-compat`."""
    stream = sys.stdout if stream is None else stream
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    report = check_dsh_preset_compat(isolated_home=isolated_home,
                                     use_host_profile=use_host_profile)
    install = report["install"]
    isolation = report["isolation"]
    print("\n=== DSH Preset Schema Compat Check ===", file=stream)
    print(f"  Resolution plane: {install.get('source') or 'not discovered'}",
          file=stream)
    print(f"    resolved at: {install.get('node_modules') or '-'}", file=stream)
    for name, entry in sorted((install.get("oracle_packages") or {}).items()):
        print(f"    oracle: {name}@{entry.get('version') or '?'} "
              f"({entry.get('path') or '?'})", file=stream)
    cli = install.get("cli_package") or {}
    print(f"    installed CLI {cli.get('version') or '?'} "
          f"({cli.get('path') or '?'}) — informational only: a row's schema "
          f"comes from the oracle packages above, not from the CLI version",
          file=stream)
    print(f"    delivery protocol: {_protocol_line(report)}", file=stream)
    print(f"  Compositions: {len(report['compositions'])}; "
          f"enabled rows: {report['rows_enabled']}; "
          f"schema-checked rows: {report['rows_checked']}; "
          f"NOT verified: {report['coverage']['rows_unverified']}; "
          f"inherited-disabled rows: "
          f"{report.get('rows_inherited_disabled', 0)}; "
          f"unresolvable-inheritance rows: "
          f"{report.get('rows_inherited_unverified', 0)}", file=stream)
    print(f"  Isolated temp DSH_HOME: {isolation.get('temp_home') or '-'} "
          f"(writes: {isolation.get('home_writes')})", file=stream)
    for entry in report["compositions"]:
        print(f"  [{entry['status']}] {entry['path']} — "
              f"{entry['enabled']} enabled row(s), {entry['checked']} with a schema",
              file=stream)
        # FIX-323 / F-03: the face asks the single classifier, not a raw
        # `FINDING_KINDS` membership test — an undeclared kind (or a missing
        # one) is a finding to the verdict, so it renders its own `[FAIL]` row
        # here too instead of only appearing in the issue list.
        for row in entry["rows"]:
            if _classify_row(row) in (CATEGORY_FINDING, CATEGORY_UNKNOWN):
                print(f"      [FAIL] {row.get('row')} ({row.get('name')}): "
                      f"{row.get('message')}", file=stream)
    # FIX-323 / F-01: the verdict branches are rendered BEFORE the `[INFO]`
    # face, and the face's G-18 guard is degraded to a finding line — an
    # undeclared kind must not raise out of the face after the verdict was
    # decided (the old order escaped as ValueError and lost the whole report).
    if report["verdict"] == VERDICT_FAIL:
        print(f"\n  Result: FAILED — {report['reason']}", file=stream)
        for issue in report["issues"][:20]:
            print(f"    - {issue}", file=stream)
        if len(report["issues"]) > 20:
            print(f"    ... and {len(report['issues']) - 20} more", file=stream)
    elif report["verdict"] == VERDICT_NOT_RUN:
        # Optional-tooling policy: an unresolvable plugin set is disclosed,
        # never a green verdict and never a non-zero exit.
        print(f"\n  Result: NOT_RUN — {report['reason']}", file=stream)
        emit_disclosures(report, stream, prefix="    ", indent="    ")
    else:
        print(f"\n  Result: PASSED — {report['reason']}", file=stream)
        # Same structured disclosure as `emit_check_section`: the items no
        # schema could check — and the compositions that could not be read —
        # are printed under this terminal verdict too, so neither is ever only
        # in the machine-readable report.
        emit_disclosures(report, stream, prefix="    ", indent="    ")
    for line in _informational_details_fail_soft(report):
        print(f"      [INFO] {line}", file=stream)
    # The exit mapping is the LAST step: the whole readable report — verdict,
    # issue list and the `[INFO]` face — is on screen before a requested
    # non-zero exit, never cut short by it (FIX-323 / F-01).
    if fail_on_issues and report["verdict"] == VERDICT_FAIL:
        return 1
    print(file=stream)
    return 0


def _print_human(report: dict, stream) -> None:
    install = report["install"]
    print(f"verdict: {report['verdict']}", file=stream)
    print(f"reason : {report['reason']}", file=stream)
    print(f"plane  : {install.get('source') or '-'}", file=stream)
    print(f"resolve: {install.get('node_modules') or '-'}", file=stream)
    cli = install.get("cli_package") or {}
    print(f"cli    : {_fact('_scope')}/{_fact('_cli_package')} "
          f"{cli.get('version') or '?'} "
          f"({cli.get('path') or '?'}) — informational, not the schema authority",
          file=stream)
    for name, entry in sorted((install.get("oracle_packages") or {}).items()):
        print(f"oracle : {name}@{entry.get('version') or '?'} "
              f"({entry.get('path') or '?'})", file=stream)
    print(f"node   : {install.get('node_version') or '?'}", file=stream)
    print(f"home   : {report['isolation'].get('temp_home') or '-'} "
          f"(writes: {report['isolation'].get('home_writes')})", file=stream)
    for other in install.get("other_planes") or []:
        print(f"  [plane] {other['plane']} — {other['node_modules']} — "
              f"{other['oracle_versions']}", file=stream)
    for entry in report["compositions"]:
        print(f"  [{entry['status']}] {entry['path']} — "
              f"{entry['enabled']} enabled row(s), {entry['checked']} with a schema",
              file=stream)
        # FIX-323 / F-03: same single-classifier source as `run_cli` — never a
        # raw `FINDING_KINDS` membership test.
        for row in entry["rows"]:
            if _classify_row(row) in (CATEGORY_FINDING, CATEGORY_UNKNOWN):
                print(f"      [FAIL] {row.get('row')} ({row.get('name')}): "
                      f"{row.get('message')}", file=stream)
    # Same disclosure face as the two command surfaces, under the same verdicts:
    # an item no schema could check is named, so `verdict: PASS` with "18 with a
    # schema" can never be read as "all 23 were checked" (G01-c). Under FAIL the
    # findings above are the actionable content, exactly as in the other two
    # surfaces (F-08).
    if report["verdict"] in (VERDICT_PASS, VERDICT_NOT_RUN):
        emit_disclosures(report, stream)
    for issue in report["issues"]:
        print(f"issue  : {issue}", file=stream)
    # FIX-323 / F-01: after the issue list, and fail-soft — the same contract
    # as `run_cli`: the guard may degrade to a finding line, it may not take
    # the verdict and the issues with it.
    for line in _informational_details_fail_soft(report):
        print(f"  [INFO] {line}", file=stream)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Standalone entry point: ``python dsh_compat.py [--root DIR] [PATH ...]``."""
    parser = argparse.ArgumentParser(
        prog="dsh_compat.py",
        description="Validate preset composition rows against the INSTALLED "
                    "dsh's own Config schemas (loader dialect, loader "
                    "evaluate, cordis resolveConfig).")
    parser.add_argument("paths", nargs="*", type=Path,
                        help="composition files; default: discover every "
                             "preset composition under --root")
    parser.add_argument("--root", type=Path, default=None,
                        help="package root (default: the repository this module ships in)")
    profiles = parser.add_mutually_exclusive_group()
    profiles.add_argument("--isolated-home", type=Path, metavar="DIR",
                          help="use the temporary profile directory assigned to this run")
    profiles.add_argument("--use-host-profile", action="store_true",
                          help="deliberately read the configured host profile")
    parser.add_argument("--json", action="store_true",
                        help="emit the machine-readable report on stdout")
    parser.add_argument("--timeout", type=int, default=DEFAULT_PROBE_TIMEOUT,
                        help=f"probe timeout in seconds (default {DEFAULT_PROBE_TIMEOUT})")
    parser.add_argument("--fail-on-issues", action="store_true",
                        help="exit 1 on FAIL (NOT_RUN exits 0 — optional-tooling policy)")
    args = parser.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    # FEAT-113 S2: `root=None` (no `--root`) routes through the DEFAULT scan
    # face — the contract's declared discovery roots under the package root
    # (design §5.2). An explicit `--root` keeps whole-root semantics, bounded.
    report = check_dsh_preset_compat(
        root=args.root,
        compositions=args.paths or None,
        timeout=args.timeout,
        isolated_home=args.isolated_home,
        use_host_profile=args.use_host_profile,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_human(report, sys.stdout)
    if args.fail_on_issues and report["verdict"] == VERDICT_FAIL:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
