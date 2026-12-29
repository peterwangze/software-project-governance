"""Authorize the actual staged product change against the named unit's current evidence."""
from pathlib import Path
import os
import re
import sys

# ``python -I`` does not put the script directory on sys.path; re-add it before
# the first local import so direct invocation starts (FIX-556).
_INFRA_DIR = os.path.dirname(os.path.abspath(__file__))
if _INFRA_DIR not in sys.path:
    sys.path.insert(0, _INFRA_DIR)

from authority_ledger import LedgerWriter  # noqa: E402
from checks.loop_receipts import verify_attempt  # noqa: E402
from loop_engine import reviewer_gates  # noqa: E402
from loop_workflow import _payload, runtime_path  # noqa: E402
from review_facts import _delivery_diff, _git, derive_review_facts  # noqa: E402


def delivery_path(path):
    """Every staged host artifact can belong to the user's delivery, regardless of project layout."""
    return bool(path) and path.split("/", 1)[0] != ".governance"


def _bind_remedy(message):
    """FIX-659: an unreviewed-change refusal names the content-bound exit."""
    if "unreviewed change:" not in message or "bind it with review-record" in message:
        return message
    return (message + "; bind it with review-record --unit <unit> --gate <gate> "
            "--bind-file <path>")


def _cherry_pick_in_progress(root):
    """A conflict-resolved cherry-pick keeps CHERRY_PICK_HEAD until commit."""
    try:
        return bool(_git(root, "rev-parse", "--verify", "--quiet", "CHERRY_PICK_HEAD").strip())
    except ValueError:
        return False


def _commit_catalog(root):
    """Reachable commits as (sha, tree, parents) for pristine cherry-pick lookup."""
    try:
        output = _git(root, "log", "--all", "--pretty=format:%H%x09%T%x09%P")
    except ValueError:
        return []
    catalog = []
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        sha, tree = parts[0].strip(), parts[1].strip()
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
            continue
        parents = parts[2].split() if len(parts) > 2 and parts[2].strip() else []
        catalog.append((sha, tree, parents))
    return catalog


def _pristine_cherry_pick_allowed(root, eligible, reviews):
    """FIX-698: a clean cherry-pick of a reviewed commit needs no new record.

    The exemption applies only when no conflict is being continued
    (CHERRY_PICK_HEAD absent), the staged patch is byte-for-byte identical
    to the original reviewed commit's patch, and the original commit's
    review record still verifies as APPROVED/APPROVED_WITH_NOTES.
    """
    if _cherry_pick_in_progress(root):
        return False
    try:
        _changed, _summary, git = _delivery_diff(root, None, None)
        staged_patch = _git(root, "diff-tree", "--no-commit-id", "-p", "--binary",
                            "--full-index", "--no-renames", git["base"], git["tree"])
    except ValueError:
        return False
    if not staged_patch:
        return False
    events = {event.get("review_id"): event for event in reviews}
    catalog = _commit_catalog(root)
    by_tree = {}
    for sha, tree, parents in catalog:
        by_tree.setdefault(tree, []).append(sha)
    for task_id, ids in eligible.items():
        for review_id in sorted(ids):
            event = events.get(review_id)
            if not event:
                continue
            if event.get("tree"):
                candidates = by_tree.get(event["tree"], [])
            else:
                base_commit = event.get("commit")
                if not base_commit or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base_commit):
                    continue
                candidates = [sha for sha, _tree, parents in catalog if base_commit in parents]
            for sha in candidates[:64]:
                try:
                    original_patch = _git(root, "diff-tree", "--no-commit-id", "-p",
                                           "--binary", "--full-index", "--no-renames",
                                           "--root", sha)
                except ValueError:
                    continue
                if original_patch != staged_patch:
                    continue
                try:
                    facts = derive_review_facts(root, task_id, [review_id], commit=sha,
                                                path_filter=delivery_path)
                except ValueError:
                    continue
                if facts["review"]["conclusion"] in ("APPROVED", "APPROVED_WITH_NOTES"):
                    return True
    return False


def check(root, task):
    staged = _git(root, "diff", "--cached", "--name-only", "--no-renames", "-z").split("\0")
    if not any(delivery_path(p) for p in staged):
        return True
    path = runtime_path(root)
    if not path.is_file():
        raise ValueError(f"{task}: native work-unit state is missing; restore its state or use loop start for new work")
    state = _payload(path)
    units = [u for u in state["flow_units"] if task in (u["task_id"], u["flow_unit_id"])]
    if not units:
        raise ValueError(f"no registered unit for {task!r}; use loop start with the goal and acceptance criteria")
    ledger = LedgerWriter(root / ".governance")
    if not ledger.integrity["ok"]:
        raise ValueError("review ledger integrity failure")
    reviews = ledger.state["reviews"]
    last_error = f"{task}: no current code-review receipt for the staged product change"
    conflict_continue = _cherry_pick_in_progress(root)
    head_commit = ""
    if conflict_continue:
        try:
            head_commit = _git(root, "rev-parse", "--verify", "--quiet", "HEAD").strip()
        except ValueError:
            head_commit = ""
    eligible = {}
    for unit in units:
        history = unit.get("gate_history", [])
        if unit["runtime_status"] not in ("active", "completed"):
            continue
        if history:
            verify_attempt(root, unit, history[-1], len(history) - 1, ledger=ledger)
        selected = set()
        for index in range(len(history) - 1, -1, -1):
            item = history[index]
            if item["decision"] in ("iterate", "escalate"):
                break
            if item["gate"] == "G6" and item["evidence_ref"].startswith("review-"):
                verify_attempt(root, unit, item, index, ledger=ledger)
                selected.add(index)
        ids = eligible.setdefault(unit["task_id"], set())
        for event in reviews:
            if event["task_id"] != unit["task_id"] or reviewer_gates(event["reviewer"]) != ["G6"]:
                continue
            # FIX-698: during a conflict-resolved cherry-pick continuation,
            # only a review recorded against the integration HEAD counts;
            # the original commit's pre-conflict record cannot authorize it.
            if conflict_continue and (not head_commit or event.get("commit") != head_commit):
                continue
            binding = event.get("loop_binding")
            if binding:
                if binding.get("unit") != unit["flow_unit_id"] or binding.get("attempt") not in selected:
                    continue
            else:
                observed = event.get("observed_loop")
                current = {"unit": unit["flow_unit_id"], "attempt": len(history),
                           "cas_version": unit["loop_state"].get("cas_version")}
                if observed != current:
                    continue
            if event["verdict"] in ("APPROVED", "APPROVED_WITH_NOTES"):
                ids.add(event["review_id"])
    for task_id, ids in eligible.items():
        if not ids:
            continue
        try:
            facts = derive_review_facts(root, task_id, ids, path_filter=delivery_path)
        except ValueError as exc:
            last_error = str(exc)
            continue
        if facts["review"]["conclusion"] in ("APPROVED", "APPROVED_WITH_NOTES"):
            return True
    try:
        if _pristine_cherry_pick_allowed(root, eligible, reviews):
            return True
    except (ValueError, OSError, KeyError, TypeError):
        pass
    raise ValueError(_bind_remedy(last_error))


def main():
    try:
        check(Path(sys.argv[1]).resolve(), sys.argv[2])
        return 0
    except (ValueError, OSError, KeyError, TypeError, IndexError) as exc:
        print(f"M7.4 BLOCKED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
