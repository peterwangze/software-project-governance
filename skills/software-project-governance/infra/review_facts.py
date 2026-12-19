"""Read formal review records against a single immutable staged or committed Git tree."""

import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from authority_ledger import _read_events_raw, ledger_paths
from checks.review_domain import _normalize_review_conclusion
from delivery_acceptance import _project_path, _regular_stat
from review_identity import ReviewIdentities, read_original


def _git(root, *args, env=None):
    try:
        result = subprocess.run(["git", "--no-optional-locks", "-C", str(root), *args],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=30, env=env, check=True)
        return result.stdout.decode("utf-8")
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Git could not verify {args[0]}: {exc}") from exc


def _delivery_diff(root, base, commit):
    """Capture one index image. write-tree may write objects and cache-tree data,
    so run it on a private index and object directory, including during dry runs.
    """
    if commit and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
        raise ValueError("commit requires a full Git object ID")
    if commit:
        if _git(root, "rev-parse", "--verify", commit + "^{commit}").strip() != commit:
            raise ValueError("commit does not identify a commit object")
    initial = False
    if base is None:
        if commit:
            initial = len(_git(root, "rev-list", "--parents", "-n", "1", commit).split()) == 1
        else:
            initial = "# branch.oid (initial)" in _git(
                root, "status", "--porcelain=v2", "--branch", "--untracked-files=no").splitlines()
        base = commit + "^1" if commit else "HEAD"
    base_sha = (_git(root, "hash-object", "-t", "tree", "--stdin").strip() if initial else
                _git(root, "rev-parse", "--verify", "--end-of-options", base + "^{commit}").strip())
    with tempfile.TemporaryDirectory() as temp:
        env = os.environ.copy()
        if commit:
            if not initial:
                _git(root, "merge-base", "--is-ancestor", base_sha, commit)
            tree = _git(root, "rev-parse", commit + "^{tree}").strip()
        else:
            index = _git(root, "rev-parse", "--path-format=absolute", "--git-path", "index").strip()
            objects = _git(root, "rev-parse", "--path-format=absolute", "--git-path", "objects").strip()
            private = Path(temp)
            shutil.copyfile(index, private / "index")
            (private / "objects").mkdir()
            alternates = [objects]
            if env.get("GIT_ALTERNATE_OBJECT_DIRECTORIES"):
                alternates.append(env["GIT_ALTERNATE_OBJECT_DIRECTORIES"])
            env.update(GIT_INDEX_FILE=str(private / "index"),
                       GIT_OBJECT_DIRECTORY=str(private / "objects"),
                       GIT_ALTERNATE_OBJECT_DIRECTORIES=os.pathsep.join(alternates))
            tree = _git(root, "write-tree", env=env).strip()
        raw = _git(root, "diff-tree", "--no-commit-id", "-r", "--raw", "--no-renames",
                   "--no-abbrev", "-z", base_sha, tree, "--", env=env).split("\0")[:-1]
        summary = _git(root, "diff-tree", "--no-commit-id", "-r", "--shortstat",
                       "--no-renames", base_sha, tree, "--", env=env).strip()
    changed = {}
    for info, path in zip(raw[::2], raw[1::2]):
        old_mode, mode, _, blob, _ = info.removeprefix(":").split()
        changed[path] = (old_mode, mode, blob)
    if not changed:
        raise ValueError("the requested base and target have no changed files")
    return changed, summary, {"base": base_sha, "tree": tree, "commit": commit,
                              **({"initial": True} if initial else {})}


def _record(root, review_id, resolved, changed=()):
    from review_record import _conflicting_blocker_fields, _report_verdict_tokens
    from checks.review_domain import _predates_blocker_whitelist

    identity = resolved.candidate.identity
    event = resolved.candidate.payload
    record = resolved.file
    text = record.text
    record_rel = record.path.relative_to(root).as_posix()
    verdict, reviewer = record.verdict, identity.reviewer
    if not reviewer.strip() or reviewer.strip().lower() == "unknown":
        raise ValueError(f"{review_id}: reviewer identity is unavailable")
    digest = event["report_sha256"]
    pre_whitelist = _predates_blocker_whitelist(record.date)
    report_rel, report_bytes = read_original(root, event["report_path"])
    if hashlib.sha256(report_bytes).hexdigest() != digest:
        raise ValueError(f"{review_id}: report SHA-256 mismatch")
    report_text = report_bytes.decode("utf-8", errors="replace")
    tokens = _report_verdict_tokens(report_text)
    blocker_conflict = []
    if verdict == "APPROVED_WITH_NOTES":
        blocker_conflict = _conflicting_blocker_fields(
            report_text, pre_whitelist=pre_whitelist)
        if blocker_conflict and pre_whitelist:
            # FIX-559 (R9, CR1-01): a record registered between the merge
            # and the effective date is dated pre-whitelist but was judged
            # by the whitelist at registration. The old reading conflicts;
            # the whitelist reading decides (this only ever loosens).
            blocker_conflict = _conflicting_blocker_fields(report_text)
    if ((tokens and verdict not in {"BLOCKED", "ABORTED", "UNKNOWN"} and verdict not in tokens)
            or blocker_conflict):
        raise ValueError(f"{review_id}: report contradicts its recorded verdict")
    pairs = re.findall(r"^- snapshot_bind: (.+)=([^=\s]+)\s*$", text, re.MULTILINE)
    pins = dict(pairs)
    if len(pins) != len(pairs):
        raise ValueError(f"{review_id}: duplicate file binding")
    bindings = event.get("bindings")
    modes = {item["path"]: item.get("mode") for item in bindings or []}
    tree = event.get("tree")
    if tree is not None:
        if (not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", tree) or record.field("snapshot_tree") != tree
                or tree not in report_text or _git(root, "cat-file", "-t", tree).strip() != "tree"):
            raise ValueError(f"{review_id}: invalid or unavailable reviewed tree")
        entries = _git(root, "ls-tree", "-r", "-z", "--full-tree", tree).split("\0")
        by_path = {}
        for entry in filter(None, entries):
            header, name = entry.split("\t", 1)
            mode, _, blob = header.split()
            by_path[name] = (blob, mode)
        for path in changed:
            blob, mode = by_path.get(path, ("0" * len(tree), "000000"))
            if path in pins and (pins[path] != blob or modes.get(path) != mode):
                raise ValueError(f"{review_id}: file pin disagrees with reviewed tree at {path}")
            pins[path], modes[path] = blob, mode
    origin = {"id": review_id, "path": record_rel,
              "sha256": hashlib.sha256(record.data).hexdigest(), "report": report_rel, "report_sha256": digest,
              "conclusion": verdict, "reviewer": reviewer, "round": identity.round,
              "binding_source": "ledger" if bindings is not None else "historical record"}
    if tree:
        origin["tree"] = tree
    return origin, pins, modes


def _unreviewed_change_error(paths):
    """FIX-659: one line per unreviewed path (max ten) + the omitted count."""
    lines = [
        f"unreviewed change: {path}; bind it with review-record "
        f"--unit <unit> --gate <gate> --bind-file {path}"
        for path in paths[:10]]
    if len(paths) > 10:
        lines.append(f"... and {len(paths) - 10} more unreviewed change(s)")
    return "\n".join(lines)


def derive_review_facts(root, task, review_ids, *, base=None, commit=None, path_filter=None):
    """Reuse signed rounds only when their per-file pins cover the delivery diff."""
    refs = list(review_ids)
    if not refs or len(set(refs)) != len(refs):
        raise ValueError("provide one or more distinct formal review IDs")
    root = Path(root).resolve()
    try:
        _, events_file, _ = ledger_paths(root / ".governance")
        safe_events = _project_path(root, events_file.relative_to(root).as_posix())
        _regular_stat(safe_events)
        events, integrity = _read_events_raw(safe_events)
        if not integrity["ok"]:
            raise ValueError("review ledger integrity check failed")
        identities = ReviewIdentities(root, events)
        changed, summary, git = _delivery_diff(root, base, commit)
        if path_filter is not None:
            changed = {p: entry for p, entry in changed.items() if path_filter(p)}
            if not changed:
                raise ValueError("no staged changes in the requested review scope")
        selected = {ref: identities.resolve(ref, task=task) for ref in refs}
        rounds = sorted((_record(root, ref, resolved, changed) for ref, resolved in selected.items()),
                        key=lambda item: (item[0]["round"], item[0]["id"]))
        target = commit or "HEAD"
        reviewed = [r.candidate.payload for r in selected.values()]
        revisions = {git["base"], *(event["commit"] for event in reviewed)}
        if git.get("initial"):
            if (any(event["commit"] != "git:unborn" for event in reviewed) or
                    not any(event.get("tree") == git["tree"] for event in reviewed)):
                raise ValueError("the first product commit requires review of its exact complete Git tree")
            revisions.clear()
        for revision in revisions:
            if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision):
                raise ValueError(f"review has no verifiable Git commit: {revision}")
            _git(root, "merge-base", "--is-ancestor", revision, target)
    except (OSError, KeyError, UnicodeError) as exc:
        raise ValueError(f"review evidence unavailable: {exc}") from exc
    outcomes = set()
    latest_by_path = {}
    unreviewed = []
    for path, (old_mode, mode, blob) in changed.items():
        applicable = [(record, pins[path], modes.get(path)) for record, pins, modes in rounds if path in pins]
        if not applicable:
            unreviewed.append(path)
            continue
        # FIX-713: a review recorded against another branch's tree cannot
        # judge this delivery.  Only reviews bound to the CURRENT staged or
        # committed tree (plus unbound historical records, which pin their
        # files directly) are applicable to this path.
        bound = [item for item in applicable
                 if not item[0].get("tree") or item[0]["tree"] == git["tree"]]
        if not bound:
            if unreviewed:
                raise ValueError(_unreviewed_change_error(unreviewed))
            compared = max(applicable,
                           key=lambda item: (item[0]["round"], item[0]["id"]))[0]
            raise ValueError(
                f"{compared['id']}: no applicable review is bound to the current "
                f"staged tree; the compared review {compared['id']} is bound to "
                f"tree {compared['tree']}, which differs from the current staged "
                f"tree {git['tree']}; only a review bound to the current tree "
                f"(or an unbound historical record) whose file pins match is "
                f"accepted")
        latest = max(item[0]["round"] for item in bound)
        latest_by_path[path] = latest
        for record, pin, signed_mode in bound:
            if record["round"] != latest:
                continue
            if pin != blob or (signed_mode != mode and not (
                    signed_mode is None and mode == "100644" and old_mode in ("100644", "000000"))):
                if unreviewed:
                    raise ValueError(_unreviewed_change_error(unreviewed))
                raise ValueError(f"{record['id']}: reviewed content or mode differs at {path}")
            outcomes.add(record["conclusion"])
    if unreviewed:
        raise ValueError(_unreviewed_change_error(unreviewed))
    # FIX-713: the final-round conclusion merge observes only records bound
    # to the current tree (or unbound history) — another branch's later
    # round neither overrides nor poisons this delivery's conclusion.
    tree_bound_rounds = [item for item in rounds
                         if not item[0].get("tree") or item[0]["tree"] == git["tree"]]
    if tree_bound_rounds:
        final_round = max(record["round"] for record, _, _ in tree_bound_rounds)
        outcomes.update(record["conclusion"] for record, _, _ in tree_bound_rounds
                        if record["round"] == final_round)
    earliest = min(latest_by_path.values())
    for ref, candidates in identities.for_task(task).items():
        if (ref in selected or all(c.identity.round < earliest
                                   or _normalize_review_conclusion(c.payload["verdict"]) == "APPROVED"
                                   for c in candidates)):
            continue
        resolved = identities.resolve(ref, task=task)
        event = resolved.candidate.payload
        if event["round"] < earliest or resolved.file.verdict == "APPROVED":
            continue
        if event.get("tree") and event["tree"] != git["tree"]:
            # FIX-713: this disposition belongs to another parallel
            # branch's tree; it neither blocks nor discharges this one.
            continue
        # Earlier ledger versions did not carry bindings. Only a later round
        # covering every affected path can discharge an omitted disposition.
        bindings = event.get("bindings")
        guarded = {item["path"] for item in bindings or []}
        if not guarded and bindings is None:
            try:
                _, pins, _ = _record(root, ref, resolved)
                guarded = set(pins)
            except (OSError, KeyError, UnicodeError) as exc:
                raise ValueError(f"cannot verify omitted disposition {ref}: {exc}") from exc
        if any(n <= event["round"] for path, n in latest_by_path.items() if not guarded or path in guarded):
            raise ValueError(f"unaccounted review disposition: {ref}")
    precedence = ("BLOCKED", "NEEDS_CHANGE", "ABORTED", "UNKNOWN", "APPROVED_WITH_NOTES", "APPROVED")
    conclusion = next(value for value in precedence if value in outcomes)
    records = [record for record, _, _ in rounds]
    reviewers = ", ".join(dict.fromkeys(record["reviewer"] for record in records))
    return {"files_changed": list(changed), "diff_summary": summary,
            "review": {"conclusion": conclusion, "reviewer": reviewers, "records": records}, "git": git}
