"""Shared leaf for read-only index status views — FEAT-146 (0.104.0 D3).

Extracted from ``governance_progress.py`` (D4) so bootstrap, progress and
``loop status --brief`` share ONE status mapping and ONE sanitizer:
read-only ``status_index`` disclosure (never build/refresh), path-free
output, ``mode=read_only_status`` / ``data_source=source_projection`` /
``index_used_for_data=False``.  ``governance_progress`` re-exports every
name under its old alias, so D4 behaviour and output stay unchanged.

Boundary: stdlib-only at import time; no ``__main__`` entry (library leaf);
``governance_index`` is imported function-locally inside :func:`index_section`.
"""

from __future__ import annotations

import re
from pathlib import Path

#: Governance-missing copy shared by progress/bootstrap/brief (same wording).
GOVERNANCE_MISSING_MESSAGE = "治理目录缺失：当前项目根下没有 .governance/ 目录。"
GOVERNANCE_MISSING_REMEDY = (
    "在维护工作区运行（含 .governance/ 的项目根），或读取只读导出包；"
    "本命令不创建治理目录。")
HOST_ROOT_UNAVAILABLE_MESSAGE = "HOST_PROJECT_ROOT 无法解析：未获得可用项目根。"
HOST_ROOT_UNAVAILABLE_REMEDY = (
    "用 --project-root <目录> 指定包含 .governance/ 的项目根后重试。")
UNIT_NOT_FOUND_REMEDY = (
    "用 --unit <id> 从活跃单元列表选择，或运行 loop status --json 查看全部单元。")
SESSION_DETAIL_POINTER = "loop status --unit <id> --json"

#: D3 per-call ceiling for the index status probe (bootstrap/brief); D4 keeps
#: its own remaining-budget argument unchanged.
INDEX_STATUS_DEFAULT_MAX_BUDGET_MS = 500

_ABS_PATH_RE = re.compile(r"(?:[A-Za-z]:[\\/]|/)[^\s\"'<>|]+")


def _clip(value, limit=120):
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def sanitize_index_text(value, governance_root=None):
    """Strip absolute roots/paths from index-side diagnostics."""
    text = str(value or "")
    if governance_root is not None:
        try:
            root = Path(governance_root).resolve()
            text = text.replace(str(root), ".governance")
            text = text.replace(str(root.parent), "<PROJECT_ROOT>")
        except (OSError, RuntimeError, ValueError):
            pass
    text = _ABS_PATH_RE.sub("<path>", text)
    return _clip(text, 160)


def map_index_status(raw, governance_root=None):
    """Map a D1 ``status_index`` payload to stable, path-free fields.

    ``mode=read_only_status`` records status only: data always comes from
    source projections (``data_source="source_projection"``,
    ``index_used_for_data=False``), never from index queries, whether the
    index is fresh or not.  Status words follow D1's vocabulary: missing,
    fresh, stale, corrupt, busy, pending_rebuild, wal_uncheckpointed,
    readonly_unavailable, schema_mismatch, capability_mismatch,
    governance_missing, deferred, unavailable, unknown.
    """
    raw = raw if isinstance(raw, dict) else {}
    status = raw.get("status")
    status = str(status) if status else "unknown"
    out = {
        "status": status,
        "index_exists": bool(raw.get("index_exists")),
        "pending_rebuild": bool(raw.get("pending_rebuild")),
        "degraded": status != "fresh",
        "mode": "read_only_status",
        "data_source": "source_projection",
        "index_used_for_data": False,
    }
    freshness = raw.get("freshness")
    if isinstance(freshness, dict):
        out["freshness"] = {
            key: freshness.get(key)
            for key in ("added_count", "changed_count", "removed_count")
            if key in freshness
        }
    capabilities = raw.get("capabilities")
    if isinstance(capabilities, dict):
        out["capabilities"] = {
            key: capabilities.get(key)
            for key in ("fts5", "wal_whitelisted", "sqlite_version")
            if key in capabilities
        }
    if status == "pending_rebuild" and isinstance(raw.get("pending_marker"), dict):
        out["reason"] = _clip(
            sanitize_index_text(raw["pending_marker"].get("reason"), governance_root),
            80)
    elif raw.get("error_detail"):
        out["detail"] = sanitize_index_text(raw["error_detail"], governance_root)
    elif isinstance(raw.get("reason"), str) and raw.get("reason"):
        out["detail"] = sanitize_index_text(raw["reason"], governance_root)
    return out


def index_section(gov_dir, remaining_ms, *, max_budget_ms=None):
    """Read-only index status (D1 ``status_index``) — never rebuild/refresh.

    ``remaining_ms`` is the caller's remaining wall-clock budget.  D3 callers
    pass ``max_budget_ms=500`` (design §1.4); D4 passes none, preserving its
    previous behaviour byte-for-byte.
    """
    budget = max(0, int(remaining_ms))
    if max_budget_ms is not None:
        budget = min(budget, max(0, int(max_budget_ms)))
    try:
        import governance_index
        raw = governance_index.status_index(str(gov_dir), budget_ms=budget)
    except Exception as exc:  # status disclosure only; caller still works
        return {
            "status": "unavailable",
            "index_exists": False,
            "pending_rebuild": False,
            "degraded": True,
            "mode": "read_only_status",
            "data_source": "source_projection",
            "index_used_for_data": False,
            "detail": sanitize_index_text(str(exc), gov_dir),
        }
    return map_index_status(raw, gov_dir)
