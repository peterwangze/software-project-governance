"""Shared FIX-715 object protocol and local query eligibility.

One implementation of the bare ``cat-file --batch-check`` response parser,
the tree-state mapping, the protected-tree predicate and the completeness /
capability eligibility boundary.  Kept import-light: callers import it lazily
so the startup import budget is unchanged.
"""
import re

OBJECT_TYPES = ("tree", "commit", "blob", "tag", "missing")
_GIT_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")

SKIP_REASON = "on-demand fetch cannot be prevented on this git"
PARTIAL_BOUNDARY_REASON = "partial clone: absent trees are unverified"


def parse_bare_object_line(line, *, expected_oid=None):
    """Parse one ``<oid> <type>`` line, or return None on any deviation."""
    if not isinstance(line, str):
        return None
    parts = line.split()
    if len(parts) != 2:
        return None
    oid, obj_type = parts
    if not _GIT_OID.fullmatch(oid) or obj_type not in OBJECT_TYPES:
        return None
    if expected_oid is not None and oid != expected_oid:
        return None
    return oid, obj_type


def parse_bare_object_lines(lines, expected_oids):
    """Parse a response aligned exactly with ``expected_oids``, else None."""
    expected = list(expected_oids)
    actual = list(lines)
    if len(actual) != len(expected):
        return None
    parsed = []
    for line, expected_oid in zip(actual, expected):
        item = parse_bare_object_line(line, expected_oid=expected_oid)
        if item is None:
            return None
        parsed.append(item)
    return parsed


def tree_state_from_object_type(obj_type):
    """Map a Git object type (or ``missing``) to the tree state vocabulary."""
    if obj_type == "tree":
        return "present"
    if obj_type == "missing":
        return "absent"
    if obj_type in ("commit", "blob", "tag"):
        return "wrong_type"
    return None


def tree_is_protected(state, oid, protected_oids):
    """A protection ref only protects an existing object of the tree type."""
    return state == "present" and isinstance(oid, str) and oid in protected_oids


def local_query_eligibility(completeness, capability):
    """Combine clone completeness and ``--no-lazy-fetch`` support.

    Full clones may query locally even when the flag is unavailable.  Partial
    clones may query only with the flag; every other reading is skipped.
    """
    capable = bool(capability)
    if completeness == "full":
        return {
            "allowed": True,
            "no_lazy_fetch": capable,
            "partial": False,
            "boundary_reason": None,
            "skip_reason": None,
        }
    if completeness == "partial" and capable:
        return {
            "allowed": True,
            "no_lazy_fetch": True,
            "partial": True,
            "boundary_reason": PARTIAL_BOUNDARY_REASON,
            "skip_reason": None,
        }
    return {
        "allowed": False,
        "no_lazy_fetch": False,
        "partial": completeness == "partial",
        "boundary_reason": None,
        "skip_reason": SKIP_REASON,
    }
