"""E1 read-chain token measurer + E3/E5 read-surface & G5 timing probes.

This module keeps the E1 command-chain measurer, read-surface measurements,
bootstrap timing probe, CLI, and compatibility re-exports. Cost/trace/
prerequisite collection lives in ``baseline/read_chain_cost.py`` and the G6
comparison taskset/scorer lives in ``baseline/read_chain_taskset.py`` (split
for single responsibility; all previous import paths remain valid).

Frozen baseline scope: the fixed five-task set, ``DEFAULT_ACTIVE_UNIT``,
0.103.5 release/research document paths, ``doc_reference_47609_tokens`` and
``documented_baseline_bytes`` describe the 0.103.5 frozen baseline tree only.
Reusing this probe on another tree requires parameterizing those inputs.

Usage (run without ``-I`` when zstandard lives in the user site-packages):

    python skills/software-project-governance/infra/baseline/read_chain.py \
        prereq --sessions-root <dir> --workspace <token> \
        --cost-report <raw.json> --out prereq.json
    python .../read_chain.py measure --project-root <repo> --out measure.json
    python .../read_chain.py trace --session <session.v3.jsonl.zstd> \
        --task session_resume
    python .../read_chain.py cost --project-root <repo> \
        --sessions-root <dir> --workspace <token> --cost-report <raw.json> \
        --out cost.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

if __package__ in (None, ""):
    sys.path.insert(
        0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from baseline import (  # noqa: E402
    PROBE_VERSIONS,
    common_record,
    decode_output,
    ensure_console_utf8,
    price_text,
    read_json,
    read_text,
    run_capture,
    sha256_file,
    sha256_text,
    write_json,
)
from baseline.read_chain_cost import (  # noqa: E402,F401 — compatibility re-exports
    GENERIC_READ_TOOLS,
    GOVERNANCE_COST_REPORT_SCHEMA,
    PRE_WORK_COMMANDS,
    SEARCH_TOOLS,
    SHELL_TOOLS,
    _call_args,
    _classify_call,
    _collect_text,
    _load_trace_events,
    _result_call_id,
    _tool_result_text,
    _usage_sums,
    analyze_dsh_trace_file,
    analyze_trace_events,
    build_cost_collection,
    build_prerequisite_report,
    check_zstandard,
    parse_cost_report_summary,
    parse_subagent_tally,
    scan_tool_return_bytes,
    snapshot_raw_file,
    summarize_sessions_root,
    summarize_zcode_rollout,
)
from baseline.read_chain_taskset import (  # noqa: E402,F401 — compatibility re-exports
    _event_matches_item,
    _item,
    build_read_chain_comparison_taskset,
    score_read_chain_transcript,
)

SCRIPT_VERSION = PROBE_VERSIONS["read_chain"]
TASK_SET_VERSION = "read-chain-tasks/1"
# Frozen 0.103.5/D0 baseline slice unit; parameterize for other trees.
DEFAULT_ACTIVE_UNIT = "FEAT-143"

#: Common surfaces a fresh ZCode /governance session actually loads on the
#: 0.103.5 tree. CLAUDE.md is the Claude Code host mirror; AGENTS.md is the
#: injected project-instruction file on this host (recorded in the ZCode
#: rollout first request). ``commands/governance.md`` + overview are the
#: route layer; SKILL.md is the main skill body.
COMMON_DOCS = [
    {"type": "file", "path": "AGENTS.md"},
    {"type": "file", "path": "commands/governance.md"},
    {"type": "file", "path": "skills/software-project-governance/SKILL.md"},
    {"type": "file", "path": "commands/governance/overview.md"},
]

BEHAVIOR_PROTOCOL = (
    "skills/software-project-governance/references/behavior-protocol.md")


def _section(*keys):
    return [{"type": "file", "path": BEHAVIOR_PROTOCOL, "section": key}
            for key in keys]


def default_task_set():
    """Fixed E1 task set (>=5 tasks: resume/review/closeout/release/explore)."""
    bootstrap = {"type": "gov_cmd", "args": [
        "governance-bootstrap", "--format", "json"]}
    status = {"type": "gov_cmd", "args": [
        "loop", "status", "--unit", DEFAULT_ACTIVE_UNIT, "--json"]}
    snapshot = {"type": "file", "path": ".governance/session-snapshot.md"}
    tasks = [
        {
            "id": "session_resume",
            "label": "会话恢复",
            "description": "New session recovers the current unit, round, "
                           "latest verdict, next action and pending items.",
            "steps": list(COMMON_DOCS)
                     + _section("M2", "M4", "M5.5", "M7.5")
                     + [bootstrap, status, snapshot],
            "first_substantive_rule": (
                "first non-governance read/command after bootstrap, status "
                "and snapshot reads; ask_user_question is governance "
                "interaction and is skipped"),
            "pre_work_paths": [
                ".governance/", "agents.md", "claude.md",
                "commands/governance", "skills/software-project-governance/",
                "docs/release/", "docs/research/", "docs/architecture/"],
        },
        {
            "id": "dispatch_review",
            "label": "派发审查",
            "description": "Coordinator prepares an independent review "
                           "dispatch: routing, template, completion protocol.",
            "steps": list(COMMON_DOCS)
                     + [{"type": "file", "path": (
                         "skills/software-project-governance/references/"
                         "agent-dispatch-template.md")}]
                     + _section("M5", "M7.4", "M7.6", "M7.6a")
                     + [bootstrap, status],
            "first_substantive_rule": (
                "first subagent dispatch / write / edit call after the read "
                "chain; generic reads outside governance paths also stop it"),
            "pre_work_paths": [
                ".governance/", "agents.md", "claude.md",
                "commands/governance", "skills/software-project-governance/",
                "docs/release/", "docs/release-materials/"],
        },
        {
            "id": "closeout",
            "label": "收尾",
            "description": "Version closeout uses bootstrap, status, "
                           "snapshot and completion/task-before/parallel "
                           "rules before first closeout action.",
            "steps": list(COMMON_DOCS)
                     + _section("M4", "M7.4", "M7.5", "M7.6")
                     + [bootstrap, status, snapshot],
            "first_substantive_rule": (
                "first closeout command / write after read chain"),
            "pre_work_paths": [
                ".governance/", "agents.md", "claude.md",
                "commands/governance", "skills/software-project-governance/",
                "docs/release/"],
        },
        {
            "id": "release",
            "label": "发布",
            "description": "Release preparation reads the release checklist "
                           "and release rules before the first release step.",
            "steps": list(COMMON_DOCS)
                     + [{"type": "file", "path": (
                         "docs/release/release-checklist-0.103.5.md")}]
                     + _section("M7.4", "M7.5", "M7.8")
                     + [bootstrap, status],
            "first_substantive_rule": (
                "first release-ledger / check-release / tag / publish call"),
            "pre_work_paths": [
                ".governance/", "agents.md", "claude.md",
                "commands/governance", "skills/software-project-governance/",
                "docs/release/"],
        },
        {
            "id": "exploration",
            "label": "探索",
            "description": "Exploration task reads the exploration protocol, "
                           "governance materials query and a research doc.",
            "steps": list(COMMON_DOCS)
                     + _section("M10")
                     + [{"type": "file", "path": (
                         "docs/research/"
                         "process-records-storage-retrieval-2026-11-19.md")}]
                     + [bootstrap, status,
                        {"type": "gov_cmd", "args": [
                            "loop", "materials", "--unit", DEFAULT_ACTIVE_UNIT,
                            "--query", "D0", "--json"]}],
            "first_substantive_rule": (
                "first read of non-governance code/doc or first analysis "
                "command after the read chain"),
            "pre_work_paths": [
                ".governance/", "agents.md", "claude.md",
                "commands/governance", "skills/software-project-governance/",
                "docs/research/", "docs/architecture/"],
        },
    ]
    return {
        "version": TASK_SET_VERSION,
        "fixed_unit": DEFAULT_ACTIVE_UNIT,
        "task_count": len(tasks),
        "tasks": tasks,
        "caliber": {
            "entry_docs": [d["path"] for d in COMMON_DOCS],
            "pricing": "gate function estimate_surface_tokens + host "
                       "ceil(chars/4)",
            "cards": "0.103.5 tree has no rule cards (D6 not delivered); "
                     "cards_loaded = []",
            "scope": "new session to first substantive action for each "
                     "fixed task; actual loaded files + actual read-only "
                     "governance command output bytes",
        },
    }


def extract_section(text, key):
    """Extract one markdown section by heading key (e.g. ``M7.4``)."""
    lines = text.splitlines()
    pattern = re.compile(
        r"^(#{1,6})\s+" + re.escape(key) + r"(?:\.\s|\s|$)")
    start = None
    level = 0
    for idx, line in enumerate(lines):
        match = pattern.match(line)
        if match:
            start = idx
            level = len(match.group(1))
            break
    if start is None:
        raise ValueError("section %s not found" % key)
    end = len(lines)
    heading = re.compile(r"^(#{1,6})\s+")
    for idx in range(start + 1, len(lines)):
        match = heading.match(lines[idx])
        if match and len(match.group(1)) <= level:
            end = idx
            break
    body = "\n".join(lines[start:end])
    if body and not body.endswith("\n"):
        body += "\n"
    return body, start + 1, end


# ── D6 read chain (FEAT-152 / 0.105.0) ─────────────────────────────────────
#: Where the generated scenario cards live (``infra/sync_scenario_cards.py``).
CARDS_DIR = "skills/software-project-governance/core/cards"
#: The 0.105.0 E1 target (DEC-697 calibration, ``threshold-calibration.json``):
#: fixed 5-task mean <= 20,000 gate tokens.
E1_TARGET_TOKENS_D6 = 20000
#: Entry docs a fresh /governance session actually loads on the D6 tree.
#: ``commands/governance/overview.md`` left the default set: the router
#: contract (FEAT-038) keeps it out of the default injection surface and the
#: D0 baseline carried it only because the 0.103.5 ZCode rollout preloaded it.
#: ``loop status --brief`` is the D3 optional brief face (DEC-576 option A).
COMMON_DOCS_D6 = [
    {"type": "file", "path": "AGENTS.md"},
    {"type": "file", "path": "commands/governance.md"},
    {"type": "file", "path": "skills/software-project-governance/SKILL.md"},
]


def _card(*card_ids):
    return [{"type": "card", "path": "%s/%s.md" % (CARDS_DIR, card_id), "card": card_id}
            for card_id in card_ids]


def d6_task_set():
    """Fixed E1 task set on the D6 read chain — same five tasks as D0.

    Every ``behavior-protocol.md`` *section* step of the D0 set becomes the
    one to four scenario cards the SKILL.md「场景卡片读链」table names for that
    scenario (design §7.3: "典型任务只加载 1–2 张卡片"), and the release task
    reads the product release-checklist entry (TOOL-004) instead of a frozen
    historical checklist document. Pricing, task identities and the
    first-substantive-action rule are unchanged, so the D0 and D6 numbers are
    comparable task for task.
    """
    bootstrap = {"type": "gov_cmd", "args": [
        "governance-bootstrap", "--format", "json"]}
    status = {"type": "gov_cmd", "args": [
        "loop", "status", "--unit", DEFAULT_ACTIVE_UNIT, "--brief", "--json"]}
    snapshot = {"type": "file", "path": ".governance/session-snapshot.md"}
    tasks = [
        {
            "id": "session_resume", "label": "会话恢复",
            "description": "New session recovers the current unit, round, "
                           "latest verdict, next action and pending items.",
            "steps": list(COMMON_DOCS_D6)
                     + _card("m2", "m4-1", "m5-5", "m7-5")
                     + [bootstrap, status, snapshot],
            "first_substantive_rule": (
                "first non-governance read/command after bootstrap, status "
                "and snapshot reads; ask_user_question is governance "
                "interaction and is skipped"),
            "pre_work_paths": [
                ".governance/", "agents.md", "claude.md",
                "commands/governance", "skills/software-project-governance/",
                "docs/release/", "docs/research/", "docs/architecture/"],
        },
        {
            "id": "dispatch_review", "label": "派发审查",
            "description": "Coordinator prepares an independent review "
                           "dispatch: routing, template, completion protocol.",
            "steps": list(COMMON_DOCS_D6)
                     + [{"type": "file", "path": (
                         "skills/software-project-governance/references/"
                         "agent-dispatch-template.md")}]
                     + _card("m7-4-1", "m7-6a", "m5-3")
                     + [bootstrap, status],
            "first_substantive_rule": (
                "first subagent dispatch / write / edit call after the read "
                "chain; generic reads outside governance paths also stop it"),
            "pre_work_paths": [
                ".governance/", "agents.md", "claude.md",
                "commands/governance", "skills/software-project-governance/",
                "docs/release/", "docs/release-materials/"],
        },
        {
            "id": "closeout", "label": "收尾",
            "description": "Version closeout uses bootstrap, status, "
                           "snapshot and completion/task-before/parallel "
                           "rules before first closeout action.",
            "steps": list(COMMON_DOCS_D6)
                     + _card("m4-2", "m7-4-7", "m7-4-7-1", "m7-6")
                     + [bootstrap, status, snapshot],
            "first_substantive_rule": (
                "first closeout command / write after read chain"),
            "pre_work_paths": [
                ".governance/", "agents.md", "claude.md",
                "commands/governance", "skills/software-project-governance/",
                "docs/release/"],
        },
        {
            "id": "release", "label": "发布",
            "description": "Release preparation reads the release checklist "
                           "and release rules before the first release step.",
            "steps": list(COMMON_DOCS_D6)
                     + [{"type": "file", "path": "skills/release-checklist/SKILL.md"}]
                     + _card("m7-4-7", "m7-8")
                     + [bootstrap, status],
            "first_substantive_rule": (
                "first release-ledger / check-release / tag / publish call"),
            "pre_work_paths": [
                ".governance/", "agents.md", "claude.md",
                "commands/governance", "skills/software-project-governance/",
                "docs/release/"],
        },
        {
            "id": "exploration", "label": "探索",
            "description": "Exploration task reads the exploration protocol, "
                           "governance materials query and a research doc.",
            "steps": list(COMMON_DOCS_D6)
                     + _card("m10", "m10-1")
                     + [{"type": "file", "path": (
                         "docs/research/"
                         "process-records-storage-retrieval-2026-11-19.md")}]
                     + [bootstrap, status,
                        {"type": "gov_cmd", "args": [
                            "loop", "materials", "--unit", DEFAULT_ACTIVE_UNIT,
                            "--query", "D0", "--json"]}],
            "first_substantive_rule": (
                "first read of non-governance code/doc or first analysis "
                "command after the read chain"),
            "pre_work_paths": [
                ".governance/", "agents.md", "claude.md",
                "commands/governance", "skills/software-project-governance/",
                "docs/research/", "docs/architecture/"],
        },
    ]
    return {
        "version": "read-chain-tasks/2-d6",
        "fixed_unit": DEFAULT_ACTIVE_UNIT,
        "task_count": len(tasks),
        "tasks": tasks,
        "caliber": {
            "entry_docs": [d["path"] for d in COMMON_DOCS_D6],
            "pricing": "gate function estimate_surface_tokens + host "
                       "ceil(chars/4)",
            "cards": "scenario cards (core/cards/<id>.md, <=2,000 tok each) "
                     "replace behavior-protocol.md sections; cards_loaded is "
                     "recorded per task",
            "status": "loop status --brief --json (D3 optional brief face, "
                      "DEC-576 option A)",
            "release_checklist": "skills/release-checklist/SKILL.md (TOOL-004 "
                                 "product entry) replaces the frozen 0.103.5 "
                                 "historical document",
            "overview": "commands/governance/overview.md is on-demand (router "
                        "contract FEAT-038), not in the default entry set",
            "scope": "new session to first substantive action for each "
                     "fixed task; actual loaded files + actual read-only "
                     "governance command output bytes",
            "e1_target_tokens": E1_TARGET_TOKENS_D6,
        },
    }


TASK_SETS = {"d0": default_task_set, "d6": d6_task_set}


def e1_verdict(result, target=E1_TARGET_TOKENS_D6):
    """Judge a measurement against the E1 target (DEC-697: 5-task mean)."""
    mean = ((result.get("summary") or {}).get("tokens_gate") or {}).get("mean")
    if mean is None:
        return {"target_tokens": target, "mean_tokens": None, "verdict": "NOT_MEASURED"}
    return {"target_tokens": target, "mean_tokens": mean,
            "headroom_tokens": target - mean, "verdict": "PASS" if mean <= target else "FAIL"}


def _verify_workflow_path(project_root):
    return os.path.join(
        project_root, "skills", "software-project-governance", "infra",
        "verify_workflow.py")


def _git_head(project_root):
    """Read HEAD/branch via git itself (works for linked worktrees too).

    A linked worktree has a ``.git`` *file* (gitdir pointer), not a
    directory, so existence is judged by ``git rev-parse --verify HEAD``
    exit status instead of an ``os.path.isdir(.git)`` pre-check.
    """
    head = run_capture(["git", "rev-parse", "--verify", "HEAD"],
                       cwd=project_root, timeout=30)
    branch = run_capture(["git", "rev-parse", "--abbrev-ref", "HEAD"],
                         cwd=project_root, timeout=30)
    return {
        "head": decode_output(head["stdout"]).strip()
        if head["exit_code"] == 0 else None,
        "branch": decode_output(branch["stdout"]).strip()
        if branch["exit_code"] == 0 else None,
        "git_error": None if head["exit_code"] == 0 else "git rev-parse failed",
    }


def _measure_file_step(project_root, step):
    rel_path = step["path"]
    abspath = os.path.join(project_root, rel_path)
    record = {
        "type": step.get("type", "file"),
        "path": rel_path.replace("\\", "/"),
        "section": step.get("section"),
    }
    if step.get("card"):
        record["card"] = step["card"]
    if not os.path.isfile(abspath):
        record.update({"found": False, "bytes": 0, "chars": 0, "lines": 0,
                       "tokens_gate": 0, "tokens_host": 0, "sha256": None,
                       "read_error": "file not found"})
        return record
    text = read_text(abspath)
    record["found"] = True
    record["file_bytes"] = os.path.getsize(abspath)
    record["file_sha256"] = sha256_file(abspath)
    if step.get("section"):
        body, start, end = extract_section(text, step["section"])
        stats = price_text(body)
        record.update(stats)
        record["section_lines"] = [start, end]
        record["sha256"] = sha256_text(body)
    else:
        stats = price_text(text)
        record.update(stats)
        record["sha256"] = record["file_sha256"]
    return record


def _measure_cmd_step(project_root, step, timeout=180):
    verify_path = _verify_workflow_path(project_root)
    argv = [sys.executable, verify_path] + list(step["args"])
    result = run_capture(argv, cwd=project_root, timeout=timeout)
    stdout_text = decode_output(result["stdout"])
    stderr_text = decode_output(result["stderr"])
    stats = price_text(stdout_text)
    record = {
        "type": "gov_cmd",
        "args": list(step["args"]),
        "exit_code": result["exit_code"],
        "duration_ms": result["duration_ms"],
        "stdout_bytes": result["stdout_bytes"],
        "stderr_bytes": result["stderr_bytes"],
        "bytes": stats["bytes"],
        "chars": stats["chars"],
        "lines": stats["lines"],
        "tokens_gate": stats["tokens_gate"],
        "tokens_host": stats["tokens_host"],
        "sha256": result["stdout_sha256"],
    }
    json_summary = {}
    try:
        payload = json.loads(stdout_text)
    except ValueError:
        payload = None
        json_summary["json_parsed"] = False
    if isinstance(payload, dict):
        json_summary["json_parsed"] = True
        for key in ("schema", "generated_at", "duration_ms", "deferred",
                    "budget_ms"):
            if key in payload:
                value = payload[key]
                if key == "deferred" and isinstance(value, list):
                    json_summary[key] = [
                        item.get("section") if isinstance(item, dict) else item
                        for item in value][:8]
                else:
                    json_summary[key] = value
        resolve = payload.get("resolve")
        if isinstance(resolve, dict):
            json_summary["resolved_root_ok"] = resolve.get("resolved_root_ok")
            json_summary["active_version"] = resolve.get("active_version")
        loops = payload.get("loops")
        if isinstance(loops, dict):
            json_summary["loop_units_in_output"] = len(
                loops.get("units") or [])
            summary = loops.get("summary")
            if isinstance(summary, dict):
                json_summary["loops_summary"] = summary
            json_summary["omitted_units"] = loops.get("omitted_units")
        for key in ("flow_unit_id", "state", "items"):
            if key in payload:
                value = payload[key]
                if key == "items" and isinstance(value, list):
                    json_summary["items_count"] = len(value)
                else:
                    json_summary[key] = value
    if stderr_text.strip():
        json_summary["stderr_head"] = stderr_text[:200]
    if json_summary:
        record["json_summary"] = json_summary
    return record


def measure_command_chain(project_root, task_ids=None, timeout=180, task_set=None):
    """Measure E1 read volume on the target tree via deterministic chain.

    ``task_set`` selects ``"d0"`` (frozen 0.103.5 sections; default) or
    ``"d6"`` (scenario cards, FEAT-152). Card steps are recorded in
    ``cards_loaded`` so the design's "typical task loads 1–2 cards" is a
    measured fact, and the E1 verdict against the DEC-697 target rides along.
    """
    project_root = os.path.abspath(project_root)
    task_set = TASK_SETS.get(task_set or "d0", default_task_set)()
    tasks = []
    cards_loaded = []
    for task in task_set["tasks"]:
        if task_ids and task["id"] not in task_ids:
            continue
        steps = []
        totals = {"bytes": 0, "chars": 0, "tokens_gate": 0, "tokens_host": 0}
        for step in task["steps"]:
            if step["type"] in ("file", "card"):
                measured = _measure_file_step(project_root, step)
            elif step["type"] == "gov_cmd":
                measured = _measure_cmd_step(project_root, step, timeout)
            else:
                measured = {"type": step.get("type"),
                            "step_error": "unknown step"}
            steps.append(measured)
            for key in totals:
                totals[key] += measured.get(key, 0) or 0
            if step["type"] == "card" and measured.get("found"):
                cards_loaded.append({"task": task["id"], "card": step["card"],
                                     "tokens_gate": measured["tokens_gate"]})
        tasks.append({
            "id": task["id"],
            "label": task["label"],
            "description": task["description"],
            "steps": steps,
            "totals": totals,
            "cards": [s["card"] for s in steps if s.get("card")],
            "first_substantive_rule": task["first_substantive_rule"],
        })
    gate_values = [item["totals"]["tokens_gate"] for item in tasks]
    host_values = [item["totals"]["tokens_host"] for item in tasks]

    def _stats(values):
        if not values:
            return {"count": 0, "min": None, "max": None, "mean": None,
                    "median": None, "sum": 0}
        ordered = sorted(values)
        mid = len(ordered) // 2
        median = (ordered[mid] if len(ordered) % 2
                  else (ordered[mid - 1] + ordered[mid]) / 2.0)
        return {"count": len(values), "min": ordered[0],
                "max": ordered[-1],
                "mean": round(sum(values) / len(values), 1),
                "median": median, "sum": sum(values)}

    result = common_record(SCRIPT_VERSION)
    is_d6 = task_set.get("version", "").endswith("-d6")
    result.update({
        "instrument": "E1 read-chain token measurer",
        "mode": "command_chain",
        "mode_disclosure": (
            "Deterministic measurement of actual files loaded and actual "
            "read-only governance command output on the target tree. It is "
            "not a host session trace; DSH trace availability on this "
            "machine is recorded in the prerequisite probe. Host actual "
            "usage is reported separately from the ZCode rollout snapshot."),
        "target": {
            "project_root": project_root,
            "git": _git_head(project_root),
            "script_version": SCRIPT_VERSION,
        },
        "task_set": task_set,
        "tasks": tasks,
        "summary": {
            "task_count": len(tasks),
            "tokens_gate": _stats(gate_values),
            "tokens_host": _stats(host_values),
            # Frozen 0.103.5 document reference reading (R-C baseline), not
            # a live measurement on other trees.
            "doc_reference_47609_tokens": 47609,
        },
        "cards_loaded": cards_loaded,
        "cards_note": (
            "scenario cards loaded per task (core/cards, FEAT-152 / D6); each "
            "within the 2,000-token card budget" if is_d6 else
            "0.103.5 tree has no rule cards (D6 not delivered); no card "
            "content is loaded, so cards_loaded is empty by fact."),
    })
    if is_d6:
        result["e1"] = e1_verdict(result, task_set["caliber"]["e1_target_tokens"])
    return result


def measure_read_surfaces(project_root, raw_dir=None, timeout=120):
    """Measure E3a status output bytes and E3b bootstrap active coverage."""
    project_root = os.path.abspath(project_root)
    verify_path = _verify_workflow_path(project_root)
    raw_dir = os.path.abspath(raw_dir) if raw_dir else None
    if raw_dir:
        os.makedirs(raw_dir, exist_ok=True)

    def _run(label, argv):
        outcome = run_capture(
            [sys.executable, verify_path] + list(argv), cwd=project_root,
            timeout=timeout)
        raw_record = None
        if raw_dir:
            path = os.path.join(raw_dir, label + ".json")
            with open(path, "wb") as handle:
                handle.write(outcome["stdout"])
            raw_record = {
                "path": path, "bytes": os.path.getsize(path),
                "sha256": outcome["stdout_sha256"]}
        return {
            "argv": list(argv),
            "exit_code": outcome["exit_code"],
            "duration_ms": outcome["duration_ms"],
            "stdout_bytes": outcome["stdout_bytes"],
            "stdout_sha256": outcome["stdout_sha256"],
            "raw_file": raw_record,
            "stdout_text": decode_output(outcome["stdout"]),
        }

    status_137 = _run("loop-status-FEAT-137",
                      ["loop", "status", "--unit", "FEAT-137", "--json"])
    status_143 = _run("loop-status-FEAT-143",
                      ["loop", "status", "--unit", "FEAT-143", "--json"])
    bootstrap = _run("governance-bootstrap-sample",
                     ["governance-bootstrap", "--format", "json"])
    payload = {}
    try:
        payload = json.loads(bootstrap.pop("stdout_text"))
    except (ValueError, KeyError):
        payload = {}
    status_137.pop("stdout_text", None)
    status_143.pop("stdout_text", None)
    loops = payload.get("loops") if isinstance(payload, dict) else {}
    loops = loops if isinstance(loops, dict) else {}
    shown_ids = [unit.get("flow_unit_id")
                 for unit in loops.get("units") or []
                 if isinstance(unit, dict)]

    # Architecture §7.4 active units: flow-unit-runtime gate status not at
    # terminal + plan-tracker tasks in 未开始/进行中/待审查 (+ session-bound).
    flow_active = set()
    fr_path = os.path.join(project_root, ".governance",
                           "flow-unit-runtime.json")
    if os.path.isfile(fr_path):
        flow_data = read_json(fr_path)
        terminal = {"passed", "completed", "closed", "done"}
        for unit in flow_data.get("flow_units") or []:
            if (unit.get("gate_state") or {}).get("status") not in terminal:
                flow_active.add(unit.get("flow_unit_id"))
    plan_active = set()
    pt_path = os.path.join(project_root, ".governance", "plan-tracker.md")
    if os.path.isfile(pt_path):
        for line in read_text(pt_path).splitlines():
            if not line.startswith("|"):
                continue
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if len(cells) != 7:
                continue
            task_id = None
            for cell in cells[:4]:
                if re.match(
                        r"^(?:FEAT|FIX|REL|DOC|AUDIT|MAINT)-[0-9]+$", cell):
                    task_id = cell
                    break
            if not task_id:
                continue
            status = re.sub(r"〔op-[0-9a-f]+〕", "", cells[-1]).strip()
            if (status.startswith("triaged") or "未开始" in status
                    or "进行中" in status or "待审查" in status
                    or "开发中" in status):
                plan_active.add(task_id)
    active_units = flow_active | plan_active
    covered = [unit_id for unit_id in shown_ids if unit_id in active_units]
    result = common_record(SCRIPT_VERSION)
    result.update({
        "instrument": "read-surface measurements (E3a/E3b)",
        "project_root": project_root,
        "commands": {
            "loop_status_137": status_137,
            "loop_status_143": status_143,
            "governance_bootstrap": bootstrap,
        },
        "e3a_status_default_bytes": {
            "unit_FEAT-137_json_bytes": status_137["stdout_bytes"],
            "unit_FEAT-143_json_bytes": status_143["stdout_bytes"],
            # Frozen 0.103.5 documented baseline byte reading.
            "documented_baseline_bytes": 16115,
            "brief_flag_delivered": False,
            "note": "--brief is not delivered on 0.103.5 (D3); default full "
                    "output byte size is measured as the baseline.",
        },
        "e3b_bootstrap_coverage": {
            "bootstrap_output_bytes": bootstrap["stdout_bytes"],
            "bootstrap_duration_ms": bootstrap["duration_ms"],
            "bootstrap_deferred_sections": [
                item.get("section") if isinstance(item, dict) else item
                for item in (payload.get("deferred") or [])],
            "bootstrap_summary": loops.get("summary"),
            "bootstrap_omitted_units": loops.get("omitted_units"),
            "units_shown": len(shown_ids),
            "shown_unit_ids": shown_ids,
            "active_units_total": len(active_units),
            "active_units_definition": (
                "flow-unit-runtime gate_state.status not terminal "
                "(passed/completed/closed/done) union plan-tracker 7-cell "
                "task rows whose status starts triaged or contains 未开始/"
                "进行中/待审查/开发中"),
            "active_units_covered": len(covered),
            "active_coverage_pct": (
                round(len(covered) * 100.0 / len(active_units), 2)
                if active_units else None),
            "registered_units_total": loops.get("summary", {}).get(
                "total_units") if isinstance(loops.get("summary"), dict)
            else None,
            "registered_coverage_pct": (
                round(len(shown_ids) * 100.0
                      / loops.get("summary", {}).get("total_units"), 2)
                if isinstance(loops.get("summary"), dict)
                and loops.get("summary", {}).get("total_units") else None),
        },
    })
    return result


# ── G5 bootstrap timing ─────────────────────────────────────────────────────

def measure_bootstrap_timing(project_root, runs=20, budget_ms=3000,
                             timeout=60):
    """Run governance-bootstrap >=20 times and report timing/failure stats."""
    project_root = os.path.abspath(project_root)
    verify_path = _verify_workflow_path(project_root)
    samples = []
    failures = 0
    json_failures = 0
    deferred_count = 0
    for index in range(runs):
        outcome = run_capture(
            [sys.executable, verify_path, "governance-bootstrap",
             "--format", "json"],
            cwd=project_root, timeout=timeout)
        wall_ms = outcome["duration_ms"]
        stdout_text = decode_output(outcome["stdout"])
        payload = None
        try:
            payload = json.loads(stdout_text)
        except ValueError:
            json_failures += 1
        internal_ms = None
        deferred = None
        resolved_ok = None
        if isinstance(payload, dict):
            internal_ms = payload.get("duration_ms")
            deferred = payload.get("deferred")
            resolve = payload.get("resolve")
            if isinstance(resolve, dict):
                resolved_ok = resolve.get("resolved_root_ok")
            if deferred:
                deferred_count += 1
        if outcome["exit_code"] != 0:
            failures += 1
        samples.append({
            "index": index + 1,
            "wall_ms": wall_ms,
            "internal_ms": internal_ms,
            "exit_code": outcome["exit_code"],
            "stdout_bytes": outcome["stdout_bytes"],
            "stdout_sha256": outcome["stdout_sha256"],
            "deferred_sections": (
                [item.get("section") if isinstance(item, dict) else item
                 for item in deferred][:8] if isinstance(deferred, list)
                else deferred),
            "resolved_root_ok": resolved_ok,
        })
    ordered = sorted(sample["wall_ms"] for sample in samples)
    if ordered:
        p50 = ordered[len(ordered) // 2]
        p95_index = max(0, int(-(-len(ordered) * 95 // 100)) - 1)
        p95 = ordered[min(p95_index, len(ordered) - 1)]
        max_ms = ordered[-1]
    else:
        p50 = p95 = max_ms = None
    over_budget = sum(1 for sample in samples
                      if sample["wall_ms"] > budget_ms)
    internal_values = [sample["internal_ms"] for sample in samples
                       if isinstance(sample["internal_ms"], (int, float))]
    result = common_record(SCRIPT_VERSION)
    result.update({
        "instrument": "G5 bootstrap timing/failure probe",
        "project_root": project_root,
        "runs": runs,
        "budget_ms": budget_ms,
        "samples": samples,
        "wall_ms": {"min": ordered[0] if ordered else None,
                    "p50": p50, "p95": p95, "max": max_ms,
                    "mean": (round(sum(ordered) / len(ordered), 1)
                             if ordered else None)},
        "internal_ms": {
            "count": len(internal_values),
            "p50": (sorted(internal_values)[len(internal_values) // 2]
                    if internal_values else None),
            "p95": (sorted(internal_values)[max(
                0, int(-(-len(internal_values) * 95 // 100)) - 1)]
                if internal_values else None),
            "max": max(internal_values) if internal_values else None,
        },
        "failure_count": failures,
        "failure_rate": round(failures / runs, 4) if runs else None,
        "json_parse_failures": json_failures,
        "timeout_over_budget_count": over_budget,
        "timeout_over_budget_rate": (
            round(over_budget / runs, 4) if runs else None),
        "deferred_count": deferred_count,
        "deferred_rate": round(deferred_count / runs, 4) if runs else None,
        "index_rebuild_consecutive_failures": {
            "value": None,
            "note": "index layer not delivered on 0.103.5 (D1); no rebuild "
                    "attempts exist"},
        "caliber": (
            "wall_ms is subprocess wall clock including interpreter start; "
            "internal_ms is the aggregate's own duration_ms; timeout is "
            "wall_ms > 3000 ms budget; failure = non-zero exit"),
    })
    return result


# ── CLI ─────────────────────────────────────────────────────────────────────

def _cmd_prereq(args):
    cost_report = args.cost_report
    raw_snapshot = None
    invocation = None
    if args.run_cost_report:
        root = args.sessions_root or os.environ.get("DSH_SESSIONS_ROOT")
        if not root:
            raise SystemExit("--sessions-root or DSH_SESSIONS_ROOT required")
        argv = [sys.executable, _verify_workflow_path(args.project_root),
                "governance-cost-report", "--sessions-root", root,
                "--format", "json"]
        if args.workspace:
            argv += ["--workspace", args.workspace]
        outcome = run_capture(argv, cwd=args.project_root,
                              timeout=args.timeout)
        invocation = {
            "argv": argv, "exit_code": outcome["exit_code"],
            "duration_ms": outcome["duration_ms"],
            "stdout_bytes": outcome["stdout_bytes"],
            "stdout_sha256": outcome["stdout_sha256"],
        }
        if outcome["exit_code"] != 0:
            invocation["stderr_head"] = decode_output(
                outcome["stderr"])[:500]
        else:
            raw_out = args.raw_out or (
                os.path.splitext(args.out)[0] + ".cost-report.json")
            os.makedirs(os.path.dirname(os.path.abspath(raw_out)),
                        exist_ok=True)
            with open(raw_out, "wb") as handle:
                handle.write(outcome["stdout"])
            cost_report = raw_out
            raw_snapshot = snapshot_raw_file(raw_out, args.stored_raw_out)
    elif args.cost_report and args.stored_raw_out:
        raw_snapshot = snapshot_raw_file(args.cost_report, args.stored_raw_out)
    result = build_prerequisite_report(
        args.sessions_root, args.workspace, cost_report=cost_report,
        cost_report_invocation=invocation, raw_snapshot=raw_snapshot)
    write_json(args.out, result)
    print(json.dumps({"out": os.path.abspath(args.out),
                      "state": result["state"],
                      "missing": result["missing"],
                      "task_count": None}, ensure_ascii=False))
    return 0 if result["state"] == "available" else 1


def _cmd_measure(args):
    result = measure_command_chain(
        args.project_root, task_ids=args.task,
        timeout=args.timeout, task_set=getattr(args, "task_set", None))
    target = getattr(args, "e1_target", None)
    if target is not None:
        # FEAT-152 / D6: judge against the E1 target (default DEC-697 line).
        result["e1"] = e1_verdict(result, int(target))
    write_json(args.out, result)
    summary = {
        "out": os.path.abspath(args.out),
        "task_set": result["task_set"].get("version"),
        "task_count": len(result["tasks"]),
        "tokens_gate": result["summary"]["tokens_gate"],
        "tokens_host": result["summary"]["tokens_host"],
        "cards_loaded": len(result.get("cards_loaded") or []),
    }
    if result.get("e1"):
        summary["e1"] = result["e1"]
    print(json.dumps(summary, ensure_ascii=False))
    if result.get("e1") and getattr(args, "fail_on_target_miss", False):
        return 0 if result["e1"]["verdict"] == "PASS" else 1
    return 0


def _cmd_trace(args):
    task_set = default_task_set()
    task_def = next(
        (t for t in task_set["tasks"] if t["id"] == args.task), None)
    if task_def is None:
        raise SystemExit("unknown task id %r (choose from %s)" % (
            args.task, [t["id"] for t in task_set["tasks"]]))
    result = analyze_dsh_trace_file(args.session, task_def)
    if args.out:
        write_json(args.out, result)
    print(json.dumps({
        "task": args.task,
        "session": result["session_path"],
        "totals": result["totals"],
        "first_substantive": result["first_substantive"],
    }, ensure_ascii=False))
    return 0


def _cmd_cost(args):
    raw_snapshot = None
    if args.cost_report and args.stored_raw_out:
        raw_snapshot = snapshot_raw_file(
            args.cost_report, args.stored_raw_out)
    result = build_cost_collection(
        args.project_root, sessions_root=args.sessions_root,
        workspace=args.workspace, cost_report=args.cost_report,
        cost_report_raw_snapshot=raw_snapshot, tally_path=args.tally,
        include_tool_returns=not args.skip_tool_returns,
        rollout_dir=args.rollout_dir)
    write_json(args.out, result)
    print(json.dumps({
        "out": os.path.abspath(args.out),
        "missing_fields": result["missing_fields"],
        "tally_rows": (result["subagent_usage_ledger"] or {}).get(
            "row_count"),
        "tool_return_bytes_available": (
            result["tool_return_bytes"] or {}).get("available"),
    }, ensure_ascii=False))
    return 0


def _cmd_read_surfaces(args):
    result = measure_read_surfaces(
        args.project_root, raw_dir=args.raw_dir, timeout=args.timeout)
    write_json(args.out, result)
    print(json.dumps({
        "out": os.path.abspath(args.out),
        "e3a": result["e3a_status_default_bytes"],
        "e3b": {
            "units_shown": result["e3b_bootstrap_coverage"]["units_shown"],
            "active_units_total": result["e3b_bootstrap_coverage"][
                "active_units_total"],
            "active_coverage_pct": result["e3b_bootstrap_coverage"][
                "active_coverage_pct"],
        },
    }, ensure_ascii=False))
    return 0


def _cmd_bootstrap_timing(args):
    result = measure_bootstrap_timing(
        args.project_root, runs=args.runs, budget_ms=args.budget_ms,
        timeout=args.timeout)
    write_json(args.out, result)
    print(json.dumps({
        "out": os.path.abspath(args.out),
        "runs": result["runs"],
        "wall_ms": result["wall_ms"],
        "failure_rate": result["failure_rate"],
        "timeout_over_budget_rate": result["timeout_over_budget_rate"],
        "deferred_rate": result["deferred_rate"],
    }, ensure_ascii=False))
    return 0


def _cmd_taskset(args):
    taskset = build_read_chain_comparison_taskset()
    write_json(args.out, taskset)
    print(json.dumps({
        "out": os.path.abspath(args.out),
        "task_count": taskset["task_count"],
        "checklist_item_count": taskset["checklist_item_count"],
        "category_task_counts": taskset["category_task_counts"],
        "exploration_task_count": taskset["exploration_task_count"],
        "k_refs_present": taskset["k_refs_present"],
        "evidence_fidelity_items": taskset["evidence_fidelity_items"],
    }, ensure_ascii=False))
    return 0


def _cmd_score_transcript(args):
    taskset = read_json(args.taskset)
    transcript = read_json(args.transcript)
    result = score_read_chain_transcript(taskset, transcript)
    write_json(args.out, result)
    print(json.dumps({
        "out": os.path.abspath(args.out),
        "total_items": result["total_items"],
        "leak_rate": result["leak_rate"],
        "key_step_leaks": result["key_step_leaks"],
        "fidelity_mismatches": result["fidelity_mismatches"],
    }, ensure_ascii=False))
    return 0


def main(argv=None):
    ensure_console_utf8()
    parser = argparse.ArgumentParser(
        description="FEAT-143 read-chain / prerequisite / cost probes")
    sub = parser.add_subparsers(dest="command", required=True)

    prereq = sub.add_parser("prereq", help="G4-P2-03 prerequisite check")
    prereq.add_argument("--project-root", default=".")
    prereq.add_argument("--sessions-root", default=None)
    prereq.add_argument("--workspace", default=None)
    prereq.add_argument("--cost-report", default=None)
    prereq.add_argument("--stored-raw-out", default=None)
    prereq.add_argument("--run-cost-report", action="store_true")
    prereq.add_argument("--raw-out", default=None)
    prereq.add_argument("--timeout", type=int, default=600)
    prereq.add_argument("--out", required=True)
    prereq.set_defaults(func=_cmd_prereq)

    measure = sub.add_parser("measure", help="E1 command-chain measurement")
    measure.add_argument("--project-root", default=".")
    measure.add_argument("--task", action="append", default=None)
    measure.add_argument("--timeout", type=int, default=180)
    measure.add_argument(
        "--task-set", choices=("d0", "d6"), default="d0",
        help="d0 = frozen 0.103.5 section chain (baseline_0 caliber); "
             "d6 = scenario-card read chain (FEAT-152 / 0.105.0)")
    measure.add_argument(
        "--e1-target", type=int, default=None,
        help="Judge the 5-task gate-token mean against this E1 target and "
             "record result.e1 (DEC-697 0.105.0 line: 20000)")
    measure.add_argument(
        "--fail-on-target-miss", action="store_true",
        help="With --e1-target: exit 1 when the mean exceeds the target")
    measure.add_argument("--out", required=True)
    measure.set_defaults(func=_cmd_measure)

    trace = sub.add_parser("trace", help="analyze one DSH session trace")
    trace.add_argument("--session", required=True)
    trace.add_argument("--task", required=True)
    trace.add_argument("--out", default=None)
    trace.set_defaults(func=_cmd_trace)

    cost = sub.add_parser("cost", help="governance action cost collection")
    cost.add_argument("--project-root", default=".")
    cost.add_argument("--sessions-root", default=None)
    cost.add_argument("--workspace", default=None)
    cost.add_argument("--cost-report", default=None)
    cost.add_argument("--stored-raw-out", default=None)
    cost.add_argument("--tally", default=None)
    cost.add_argument("--rollout-dir", default=None)
    cost.add_argument("--skip-tool-returns", action="store_true")
    cost.add_argument("--out", required=True)
    cost.set_defaults(func=_cmd_cost)

    surfaces = sub.add_parser("read-surfaces",
                              help="E3a/E3b read-surface measurements")
    surfaces.add_argument("--project-root", default=".")
    surfaces.add_argument("--raw-dir", default=None)
    surfaces.add_argument("--timeout", type=int, default=120)
    surfaces.add_argument("--out", required=True)
    surfaces.set_defaults(func=_cmd_read_surfaces)

    timing = sub.add_parser("bootstrap-timing",
                            help="G5 bootstrap timing/failure probe")
    timing.add_argument("--project-root", default=".")
    timing.add_argument("--runs", type=int, default=20)
    timing.add_argument("--budget-ms", type=int, default=3000)
    timing.add_argument("--timeout", type=int, default=60)
    timing.add_argument("--out", required=True)
    timing.set_defaults(func=_cmd_bootstrap_timing)

    taskset = sub.add_parser("taskset",
                             help="emit G6 comparison task set")
    taskset.add_argument("--out", required=True)
    taskset.set_defaults(func=_cmd_taskset)

    scorer = sub.add_parser("score-transcript",
                            help="score a per-task transcript (G6)")
    scorer.add_argument("--taskset", required=True)
    scorer.add_argument("--transcript", required=True)
    scorer.add_argument("--out", required=True)
    scorer.set_defaults(func=_cmd_score_transcript)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
