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
