"""Certification of actual release units, including their bound candidate version."""
from pathlib import Path


def release_unit_issues(root=None, active_version=None):
    from governance_readers import loop_state
    from loop_workflow import release_issues
    from resolve_entry import read_active_version

    root = Path(root) if root is not None else Path.cwd()
    view = loop_state(root)
    if view["state"] == "invalid":
        return [view["message"]]
    if active_version is None:
        try:
            active_version = read_active_version()
        except (OSError, ValueError):
            active_version = ""
    active = str(active_version or "").strip()
    issues = []
    for unit in view["units"]:
        # Historical releases keep their original review pins; a later version
        # projection must not turn their drift into a conflict for the release
        # under admission (DEC-571). An unavailable active version keeps the
        # old validate-all behavior (fail-closed, never silently skip).
        if active and unit.get("release_version") != active:
            continue
        if unit["runtime_status"] == "completed" and unit.get("release_version"):
            issues.extend(release_issues(root, unit["flow_unit_id"], unit["release_version"]))
    return issues


def release_unit_disclosures(root=None, active_version=None):
    """INFO disclosures for release units whose archive stop does not apply.

    Review R14 must-fix 1: governance check 37 runs the same ``release_issues``
    stop; when the stop is not applicable, that must be visible here too — a
    silently skipped release step is an invisible pass, in the daily check as
    much as in the release gate.  Read-only; the check's issue list is not
    changed (the section prints these lines as ``[INFO]``, never FAIL).
    """
    from governance_readers import loop_state
    from loop_workflow import release_archive_stop_disclosure
    from resolve_entry import read_active_version

    root = Path(root) if root is not None else Path.cwd()
    view = loop_state(root)
    if view["state"] == "invalid":
        return []
    if active_version is None:
        try:
            active_version = read_active_version()
        except (OSError, ValueError):
            active_version = ""
    active = str(active_version or "").strip()
    notes = []
    for unit in view["units"]:
        if active and unit.get("release_version") != active:
            continue
        if unit["runtime_status"] == "completed" and unit.get("release_version"):
            unit_id = unit["flow_unit_id"]
            version = unit["release_version"]
            try:
                notes.extend(release_archive_stop_disclosure(
                    root, unit_id, version))
            except (ValueError, OSError, TypeError, KeyError) as exc:
                # Same capture as ``release_issues`` (review R17 N-1/N-2): the
                # daily check discloses an unreadable applicability instead of
                # aborting with a traceback.  Review R19 N-1: this is NOT
                # "not applicable" — keep the distinct prefix.
                notes.append(
                    f"archive stop applicability unreadable: {unit_id} "
                    f"({version}) — the effective date or start time could "
                    f"not be read ({exc})")
    return notes
