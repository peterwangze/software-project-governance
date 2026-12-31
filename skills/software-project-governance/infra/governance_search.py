"""Read-only search entry over the D1 index — FEAT-145 (0.104.0 D2).

``governance-search`` wires the D1 SQLite projection index (``governance_index``
/ ``index_corpus``) into the search entry without changing D1 itself:

* default path calls D1 ``query_index`` only (read-only connection, no
  build/refresh/lock writes); a missing/stale/corrupt/busy/pending index or a
  capability/WAL/read-only mismatch is reported in ``index`` and the query
  falls back through D1 source parsing (`degraded=true`).  A missing governance
  directory returns a structured ``governance_missing`` status + remedy.
* ``--refresh`` is the explicit opt-in write authorization: run D1
  ``refresh_index`` under its lock/budget, then query; the refresh result is
  reported through ``index.refresh`` (whitelisted fields only — never the
  absolute ``index_path``/``governance_root``).  A failed refresh does not fail
  the query: it still falls back read-only and discloses the refresh failure.
* relation/trace retrieval is a first-class read-only result (design §4.7.3 /
  E4 q7): on a fresh index it runs D1-schema SQL (``records.task_id/unit_id/
  text``, ``relations.rel_type``, families ``evidence``/``archive-evidence``
  and ``decision``/``archive-decisions``, ``kind!='ref'``,
  ``instr(text,'refs[governance_id:')>0``); on stale/busy/corrupt/pending/fresh
  read failure it computes the same chain from ``index_corpus.parse_corpus`` +
  ``extract_relations``.  ``trace`` never changes ``hits`` ordering.
* supplementary ranking stays in this wrapper: D1 excludes ``kind='ref'`` rows
  from FTS and hits, but archive reference rows carry the full record body.
  A general term-overlap score (version/numeric ASCII tokens + CJK bigrams,
  IDF-weighted) over all ``records`` rows promotes a matching ``ref`` row to
  its canonical record definition (``kind!='ref'``, prefer ``title``, same id)
  and fuses it with the D1 ranking by reciprocal-rank fusion (RRF, k=60).
  Output hits stay canonical §4.7.3 rows; exact-ID queries are never re-ranked.
  Boundary: ASCII token matching is substring-based (for example ``v1`` may
  match ``v10``); IDF weighting lowers common-substring terms but does not
  remove this boundary.  ``invalid_query`` and ``host_root_unavailable``
  payloads use the documented supplementary ``index.status="not_queried"`` value
  because no index was consulted.
* JSON ``governance-search/1`` and text are both bounded by raw stdout 4096 B
  (payload limit 4094 B reserves the Windows CRLF trailing newline; text uses
  the worst-case CRLF measure too).  Every return path passes the same budget
  enforcer.

Python 3.9 compatible, stdlib + same-dir D1 modules only, no top-level heavy
imports, no ``__main__`` entry (wired by registry.py like D4).
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time

SEARCH_SCHEMA = "governance-search/1"
SCRIPT_VERSION = "governance_search.py@0.104.0-d2.1"
DEFAULT_LIMIT = 5
MIN_LIMIT = 1
MAX_LIMIT = 10
DEFAULT_BUDGET_MS = 3000
MAX_STDOUT_BYTES = 4096
PAYLOAD_BYTES_LIMIT = MAX_STDOUT_BYTES - 2
QUERY_CLIP_CHARS = 200
BRIEF_CLIP_CHARS = 80

STATUS_OK = "ok"
STATUS_GOVERNANCE_MISSING = "governance_missing"
STATUS_INVALID_QUERY = "invalid_query"
STATUS_HOST_ROOT_UNAVAILABLE = "host_root_unavailable"

GOVERNANCE_MISSING_MESSAGE = "治理目录缺失：未找到 .governance/ 目录。"
GOVERNANCE_MISSING_REMEDY = (
    "在维护工作区运行（含 .governance/ 的项目根），或读取只读导出包；"
    "本命令不创建治理目录。")
INVALID_QUERY_MESSAGE = "查询内容为空：需要提供非空的检索文本或记录编号。"
INVALID_QUERY_REMEDY = "提供 <query> 参数后重试，例如 governance-search DEC-571。"
HOST_ROOT_UNAVAILABLE_MESSAGE = "无法解析宿主项目根：未获得可用项目根。"
HOST_ROOT_UNAVAILABLE_REMEDY = (
    "用 --project-root <目录> 指定包含 .governance/ 的项目根后重试。")

#: Reciprocal-rank-fusion constant (standard RRF k=60) and candidate cut.
_BASE_RRF_K = 60
_SUPPLEMENTARY_RANK_LIMIT = 20
#: Maximum rows in ``trace.path`` (seed + decision rows); extra rows are
#: dropped with ``trace_truncated``/``trace_omitted`` disclosure.
TRACE_MAX_ROWS = 6

_ASCII_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_REFRESH_FIELDS = (
    "attempted", "ok", "status", "reason", "added", "changed", "removed",
    "records", "relations", "seconds", "journal_mode",
)

INDEX_STATUS_FIELDS = (
    "status", "mode", "fallback_reason", "degraded", "refresh",
)


def normalize_limit(value):
    """D2-owned clamping: <1 falls back to 5, >10 is capped at 10."""
    try:
        limit = int(value)
    except (TypeError, ValueError):
        return DEFAULT_LIMIT
    if limit < MIN_LIMIT:
        return DEFAULT_LIMIT
    if limit > MAX_LIMIT:
        return MAX_LIMIT
    return limit


def _clip_text(value, limit):
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def _elapsed_ms(started, clock):
    return round(max(0.0, (clock() - started) * 1000.0), 1)


def _remaining_ms(deadline, clock):
    return max(0.0, (deadline - clock()) * 1000.0)


def _refresh_summary(raw):
    raw = raw if isinstance(raw, dict) else {}
    out = {"attempted": True}
    out["ok"] = bool(raw.get("ok"))
    for key in ("status", "reason", "added", "changed", "removed",
                "records", "relations", "seconds", "journal_mode"):
        out[key] = raw.get(key)
    # Only the whitelisted keys above leave this function; D1's absolute
    # index_path/governance_root/error_detail never pass through.
    return out


def _index_block(status, mode, fallback_reason, degraded, refresh=None):
    return {
        "status": str(status or "missing"),
        "mode": str(mode or "source_fallback"),
        "fallback_reason": fallback_reason,
        "degraded": bool(degraded),
        "refresh": refresh,
    }


def _hit_from_query_hit(hit):
    return {
        "id": hit.get("id"),
        "kind": hit.get("kind"),
        "family": hit.get("family"),
        "task": hit.get("task", hit.get("task_id")),
        "date": hit.get("date"),
        "path": hit.get("path", hit.get("source_path")),
        "line": hit.get("line", hit.get("line_start")),
        "row_sha256": hit.get("row_sha256"),
        "brief": hit.get("brief") or "",
        "drift": None,
    }


def _hit_from_row(row):
    return {
        "id": row.get("id"),
        "kind": row.get("kind"),
        "family": row.get("family"),
        "task": row.get("task_id", row.get("task")),
        "date": row.get("date"),
        "path": row.get("source_path", row.get("path")),
        "line": row.get("line_start", row.get("line")),
        "row_sha256": row.get("row_sha256"),
        "brief": row.get("brief") or "",
        "drift": None,
    }


def _row_from_db(record, with_text=True):
    row = {
        "id": record[0],
        "kind": record[1],
        "family": record[2],
        "task_id": record[3],
        "unit_id": record[4],
        "date": record[5],
        "source_path": record[6],
        "line_start": record[7],
        "row_sha256": record[8],
        "brief": record[9],
    }
    if with_text and len(record) > 10:
        row["text"] = record[10] or ""
    return row


def _hit_from_db(record):
    return _hit_from_row(_row_from_db(record, with_text=False))


# ── supplementary ranking (canonical hits from full record body) ────────────


def _query_terms(query):
    import index_corpus

    terms = []
    seen = set()
    for match in _ASCII_TOKEN_RE.finditer(query or ""):
        token = match.group(0).strip("._-").lower()
        if len(token) < 2:
            continue
        key = ("ascii", token)
        if key not in seen:
            seen.add(key)
            terms.append(key)
    for bigram in index_corpus.cjk_bigrams(query or ""):
        key = ("cjk", bigram)
        if key not in seen:
            seen.add(key)
            terms.append(key)
    return terms


def supplementary_hits(rows, query, limit=_SUPPLEMENTARY_RANK_LIMIT):
    """General term-overlap ranking over all rows (including ref rows).

    Version/numeric ASCII tokens and CJK bigrams are IDF-weighted; a matching
    ``kind='ref'`` row is promoted to its canonical record definition row
    (``kind!='ref'``, prefer ``title``, same id/path) so output hits keep the
    §4.7.3 title/row kinds.  Returns canonical row dicts ordered by score.
    """
    terms = _query_terms(query)
    if not terms or not rows:
        return []
    df = dict((term, 0) for term in terms)
    matched = []
    for row in rows:
        text = str(row.get("text") or "").lower()
        found = [term for term in terms if term[1] in text]
        if found:
            matched.append((row, found))
            for term in found:
                df[term] += 1
    if not matched:
        return []
    total = len(rows)

    def score(found):
        value = 0.0
        for kind, term in found:
            count = df.get((kind, term), 0)
            idf = math.log((total + 1.0) / (count + 1.0)) + 0.1
            weight = 2.0 if (kind == "ascii"
                             and ("." in term or any(ch.isdigit() for ch in term))) else 1.0
            value += weight * idf
        return value

    scored = []
    for order, (row, found) in enumerate(matched):
        scored.append((score(found), order, row))
    scored.sort(key=lambda item: (-item[0], item[1]))

    definitions = {}
    for row in rows:
        row_id = row.get("id")
        if row_id and row.get("kind") != "ref":
            definitions.setdefault(row_id, []).append(row)
    hits = []
    seen = set()
    for _value, _order, row in scored:
        if row.get("kind") == "ref":
            candidates = definitions.get(row.get("id") or "", [])
            same = [item for item in candidates
                    if item.get("source_path") == row.get("source_path")]
            title_same = [item for item in same if item.get("kind") == "title"]
            target = (title_same or same or candidates or [None])[0]
            if target is None:
                continue
        else:
            target = row
        key = (target.get("id"), target.get("source_path"), target.get("line_start"))
        if key in seen:
            continue
        seen.add(key)
        hits.append(target)
        if len(hits) >= limit:
            break
    return hits


def _hit_key(hit):
    return (hit.get("id"), hit.get("path"), hit.get("line"))


def _row_key(row):
    return (row.get("id"), row.get("source_path"), row.get("line_start"))


def fuse_hits(base_hits, supplementary, limit):
    """Reciprocal-rank fusion of D1 hits and supplementary canonical rows."""
    if not supplementary:
        return list(base_hits)
    base_map = {}
    for rank, hit in enumerate(base_hits, 1):
        key = _hit_key(hit)
        base_map.setdefault(key, (rank, hit))
    supp_map = {}
    for rank, row in enumerate(supplementary, 1):
        key = _row_key(row)
        supp_map.setdefault(key, (rank, row))
    scored = []
    for key in set(base_map) | set(supp_map):
        base_rank = base_map.get(key, (None, None))[0]
        supp_rank = supp_map.get(key, (None, None))[0]
        value = 0.0
        if base_rank is not None:
            value += 1.0 / (_BASE_RRF_K + base_rank)
        if supp_rank is not None:
            value += 1.0 / (_BASE_RRF_K + supp_rank)
        scored.append((value, base_rank or 10 ** 6, supp_rank or 10 ** 6, key))
    scored.sort(key=lambda item: (-item[0], item[1], item[2], str(item[3])))
    fused = []
    for _value, _base_rank, _supp_rank, key in scored[:limit]:
        if key in base_map:
            fused.append(base_map[key][1])
        else:
            fused.append(_hit_from_row(supp_map[key][1]))
    return fused


# ── relation trace (index SQL / source fallback) ────────────────────────────


def _trace_object(seed_id, path, truncated=False, omitted=0):
    return {
        "mode": "relations",
        "seed": seed_id,
        "path": path,
    }, truncated, omitted


def _trace_from_connection(conn, query):
    columns = ("id, kind, family, task_id, unit_id, date, source_path, "
               "line_start, row_sha256, brief")
    seed = conn.execute(
        "SELECT " + columns + " FROM records "
        "WHERE kind != 'ref' AND id LIKE 'EVD-%' "
        "AND family IN ('evidence', 'archive-evidence') "
        "AND (task_id = ? OR unit_id = ?) "
        "AND instr(text, 'refs[governance_id:') > 0 "
        "ORDER BY rowid LIMIT 1", (query, query)).fetchone()
    if seed is None:
        return None, False, 0
    seed_hit = _hit_from_db(seed)
    path = [seed_hit]
    omitted = 0
    truncated = False
    destinations = conn.execute(
        "SELECT dst_id FROM relations "
        "WHERE src_id = ? AND rel_type = 'refs' ORDER BY rowid",
        (seed_hit.get("id"),)).fetchall()
    for destination in destinations:
        row = conn.execute(
            "SELECT " + columns + " FROM records "
            "WHERE id = ? AND kind != 'ref' "
            "AND family IN ('decision', 'archive-decisions') "
            "ORDER BY rowid LIMIT 1", (destination[0],)).fetchone()
        if row is None:
            continue
        if len(path) >= TRACE_MAX_ROWS:
            truncated = True
            omitted += 1
            continue
        path.append(_hit_from_db(row))
    return _trace_object(seed_hit.get("id"), path, truncated, omitted)


def _trace_from_rows(rows, query):
    import index_corpus

    seed = None
    for row in rows:
        if row.get("kind") == "ref":
            continue
        row_id = row.get("id") or ""
        if not row_id.startswith("EVD-"):
            continue
        if row.get("family") not in ("evidence", "archive-evidence"):
            continue
        if query != row.get("task_id") and query != row.get("unit_id"):
            continue
        if "refs[governance_id:" not in (row.get("text") or ""):
            continue
        seed = row
        break
    if seed is None:
        return None, False, 0
    destination_set = set()
    for src_id, rel_type, dst_id in index_corpus.extract_relations(rows):
        if src_id == seed.get("id") and rel_type == "refs":
            destination_set.add(dst_id)
    destinations = sorted(destination_set)
    path = [_hit_from_row(seed)]
    omitted = 0
    truncated = False
    for dst_id in destinations:
        target = None
        for row in rows:
            if (row.get("id") == dst_id
                    and row.get("kind") != "ref"
                    and row.get("family") in ("decision", "archive-decisions")):
                target = row
                break
        if target is None:
            continue
        if len(path) >= TRACE_MAX_ROWS:
            truncated = True
            omitted += 1
            continue
        path.append(_hit_from_row(target))
    return _trace_object(seed.get("id"), path, truncated, omitted)


def _read_index_data(governance_root, index_path, query, timeout_ms,
                     need_rows):
    """Read-only D1 index connection: trace SQL (+ all rows for scoring)."""
    import governance_index

    target = governance_index.index_path_for(governance_root, index_path)
    busy_ms = max(0, int(min(timeout_ms, 5000)))
    conn = governance_index._connect_readonly(target, busy_ms)
    try:
        trace = None
        truncated = False
        omitted = 0
        try:
            trace, truncated, omitted = _trace_from_connection(conn, query)
        except Exception:
            trace, truncated, omitted = None, False, 0
        rows = None
        if need_rows:
            cursor = conn.execute(
                "SELECT id, kind, family, task_id, unit_id, date, source_path, "
                "line_start, row_sha256, brief, text FROM records ORDER BY rowid")
            rows = [_row_from_db(record, with_text=True)
                    for record in cursor.fetchall()]
        return rows, trace, truncated, omitted
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ── payload assembly ────────────────────────────────────────────────────────


def _base_payload(query, status, index_obj, hits, trace, limit, budget_ms,
                  started, clock):
    payload = {
        "schema": SEARCH_SCHEMA,
        "query": query,
        "status": status,
        "index": index_obj,
        "hits": hits,
        "trace": trace,
        "count": len(hits),
        "limit": limit,
        "truncated": False,
        "omitted": 0,
        "elapsed_ms": _elapsed_ms(started, clock),
        "budget_ms": budget_ms,
        "script_version": SCRIPT_VERSION,
    }
    return payload


def _special_payload(query, status, message, remedy, refresh=None,
                     budget_ms=DEFAULT_BUDGET_MS, started=None, clock=None):
    clock = clock or time.monotonic
    started = clock() if started is None else started
    index_obj = _index_block(
        "governance_missing" if status == STATUS_GOVERNANCE_MISSING else "not_queried",
        "fallback", status, True, refresh)
    payload = _base_payload(
        query, status, index_obj, [], None, DEFAULT_LIMIT, budget_ms, started, clock)
    payload["message"] = message
    payload["remedy"] = remedy
    return payload


def build_search_payload(governance_root, query, *, index_path=None,
                         limit=DEFAULT_LIMIT, budget_ms=DEFAULT_BUDGET_MS,
                         refresh=False, started=None, clock=None):
    """Build the bounded governance-search payload (read-only by default)."""
    clock = clock or time.monotonic
    started = clock() if started is None else started
    if not isinstance(budget_ms, int) or budget_ms < 0:
        budget_ms = DEFAULT_BUDGET_MS
    deadline = started + budget_ms / 1000.0
    limit = normalize_limit(limit)
    gov = os.path.abspath(str(governance_root))
    raw_query = "" if query is None else str(query)
    if not raw_query.strip():
        payload = _special_payload(
            raw_query, STATUS_INVALID_QUERY, INVALID_QUERY_MESSAGE,
            INVALID_QUERY_REMEDY, None, budget_ms, started, clock)
        payload["limit"] = limit
        return _enforce_budget(payload)

    refresh_info = None
    if refresh:
        try:
            import governance_index
            remaining = int(max(0, _remaining_ms(deadline, clock)))
            raw_refresh = governance_index.refresh_index(
                gov, index_path, budget_ms=remaining)
            refresh_info = _refresh_summary(raw_refresh)
        except Exception:
            refresh_info = {
                "attempted": True, "ok": False, "status": "error",
                "reason": "refresh_exception", "added": None, "changed": None,
                "removed": None,
            }
            refresh_info = dict((key, refresh_info.get(key))
                                for key in _REFRESH_FIELDS)

    if not os.path.isdir(gov):
        payload = _special_payload(
            raw_query, STATUS_GOVERNANCE_MISSING, GOVERNANCE_MISSING_MESSAGE,
            GOVERNANCE_MISSING_REMEDY, refresh_info, budget_ms, started, clock)
        payload["limit"] = limit
        return _enforce_budget(payload)

    import governance_index
    import index_corpus

    remaining = int(max(0, _remaining_ms(deadline, clock)))
    try:
        raw = governance_index.query_index(
            gov, raw_query, index_path, limit=limit, budget_ms=remaining)
    except Exception:
        raw = {
            "status": "corrupt", "mode": "source_fallback",
            "fallback_reason": "query_exception", "hits": [],
        }
    status = raw.get("status") or "missing"
    mode = raw.get("mode") or "source_fallback"
    fallback_reason = raw.get("fallback_reason")
    degraded = bool(status != "fresh" or mode == "source_fallback")
    base_hits = [_hit_from_query_hit(hit) for hit in (raw.get("hits") or [])]
    hits = list(base_hits)
    if status == "governance_missing":
        payload = _special_payload(
            raw_query, STATUS_GOVERNANCE_MISSING, GOVERNANCE_MISSING_MESSAGE,
            GOVERNANCE_MISSING_REMEDY, refresh_info, budget_ms, started, clock)
        payload["index"]["mode"] = mode
        payload["index"]["fallback_reason"] = fallback_reason
        payload["limit"] = limit
        return _enforce_budget(payload)

    index_obj = _index_block(status, mode, fallback_reason, degraded, refresh_info)
    trace = None
    trace_truncated = False
    trace_omitted = 0
    source_skipped = raw.get("source_skipped_count")
    text_query = raw_query.strip()
    id_shape = bool(index_corpus.ID_PAT.match(text_query))
    rows = None

    if _remaining_ms(deadline, clock) > 0.0:
        index_read_ok = False
        if status == "fresh":
            need_rows = bool(mode != "exact" and not id_shape)
            try:
                timeout = int(max(0, _remaining_ms(deadline, clock)))
                rows, trace, trace_truncated, trace_omitted = _read_index_data(
                    gov, index_path, text_query, timeout, need_rows=need_rows)
                index_read_ok = True
            except Exception:
                rows, trace = None, None
                trace_truncated, trace_omitted = False, 0
        if not index_read_ok:
            errors = []
            try:
                rows = index_corpus.parse_corpus(gov, errors=errors)
            except Exception:
                rows = []
            if errors:
                source_skipped = (source_skipped or 0) + len(errors)
            try:
                trace, trace_truncated, trace_omitted = _trace_from_rows(
                    rows, text_query)
            except Exception:
                trace, trace_truncated, trace_omitted = None, False, 0
        if (mode != "exact" and not id_shape
                and _remaining_ms(deadline, clock) > 0.0):
            try:
                supplementary = supplementary_hits(rows, text_query)
            except Exception:
                supplementary = []
            if supplementary:
                try:
                    hits = fuse_hits(base_hits, supplementary, limit)
                except Exception:
                    hits = list(base_hits)

    payload = _base_payload(
        raw_query, STATUS_OK, index_obj, hits, trace, limit, budget_ms,
        started, clock)
    if trace is not None and trace_truncated:
        payload["trace_truncated"] = True
        payload["trace_omitted"] = int(trace_omitted)
    if source_skipped:
        payload["source_skipped_count"] = int(source_skipped)
    return _enforce_budget(payload)


# ── 4096 B budget ───────────────────────────────────────────────────────────


def payload_bytes(payload):
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _fits(payload, limit=PAYLOAD_BYTES_LIMIT):
    try:
        return payload_bytes(payload) <= limit
    except (TypeError, ValueError):
        return False


def _compress_hit(hit):
    for key in ("task", "date", "drift"):
        if hit.get(key) is None or hit.get(key) == "":
            hit.pop(key, None)
    brief = hit.get("brief")
    if isinstance(brief, str):
        if brief:
            hit["brief"] = brief[:BRIEF_CLIP_CHARS]
        else:
            hit.pop("brief", None)


def _compress_payload(payload):
    hits = payload.get("hits")
    if isinstance(hits, list):
        for hit in hits:
            if isinstance(hit, dict):
                _compress_hit(hit)
    trace = payload.get("trace")
    if isinstance(trace, dict) and isinstance(trace.get("path"), list):
        for hit in trace["path"]:
            if isinstance(hit, dict):
                _compress_hit(hit)


def _minimal_payload(payload, fallback_limit):
    minimal = {
        "schema": SEARCH_SCHEMA,
        "query": _clip_text(payload.get("query") or "", 60),
        "status": payload.get("status") or STATUS_OK,
    }
    index = payload.get("index") if isinstance(payload.get("index"), dict) else {}
    compact_index = {}
    for key in ("status", "mode", "fallback_reason", "degraded"):
        if key in index:
            value = index.get(key)
            compact_index[key] = _clip_text(value, 40) if isinstance(value, str) else value
    refresh = index.get("refresh")
    if isinstance(refresh, dict):
        compact_index["refresh"] = dict(
            (key, refresh.get(key)) for key in _REFRESH_FIELDS if key in refresh)
    minimal["index"] = compact_index
    hits = payload.get("hits") if isinstance(payload.get("hits"), list) else []
    compact_hits = []
    if hits and isinstance(hits[0], dict):
        first = hits[0]
        compact = {}
        for key in ("id", "kind", "family", "path", "line", "row_sha256"):
            value = first.get(key)
            if isinstance(value, str):
                compact[key] = _clip_text(value, 60)
            elif key == "id":
                compact[key] = value
            elif value is not None:
                compact[key] = value
        if first.get("brief"):
            compact["brief"] = _clip_text(first.get("brief"), 24)
        compact_hits = [compact]
    minimal["hits"] = compact_hits
    minimal["count"] = len(compact_hits)
    minimal["limit"] = payload.get("limit", fallback_limit)
    minimal["truncated"] = True
    minimal["omitted"] = int(payload.get("omitted") or
                             max(0, len(hits) - len(compact_hits)))
    for key in ("query_truncated", "trace_truncated", "trace_omitted",
                "source_skipped_count"):
        if payload.get(key):
            minimal[key] = payload[key]
    trace = payload.get("trace")
    if isinstance(trace, dict) and isinstance(trace.get("path"), list) and trace["path"]:
        first = trace["path"][0]
        seed_hit = {}
        if isinstance(first, dict):
            for key in ("id", "kind", "family", "path", "line", "row_sha256"):
                value = first.get(key)
                if isinstance(value, str):
                    seed_hit[key] = _clip_text(value, 60)
                elif value is not None:
                    seed_hit[key] = value
        minimal["trace"] = {
            "mode": trace.get("mode", "relations"),
            "seed": trace.get("seed"),
            "path": [seed_hit],
        }
    for key in ("message", "remedy"):
        if payload.get(key):
            minimal[key] = _clip_text(payload[key], 100)
    if _fits(minimal):
        return minimal
    for key in ("trace", "message", "remedy", "query_truncated",
                "trace_truncated", "trace_omitted", "source_skipped_count"):
        minimal.pop(key, None)
        if _fits(minimal):
            return minimal
    for key in ("index", "query", "limit", "omitted", "truncated"):
        minimal.pop(key, None)
        if _fits(minimal):
            return minimal
    minimal["hits"] = []
    minimal["count"] = 0
    if _fits(minimal):
        return minimal
    minimal.pop("hits", None)
    minimal.pop("count", None)
    if _fits(minimal):
        return minimal
    minimal.pop("status", None)
    return minimal


def _enforce_budget(payload):
    """All return paths pass here; keeps compact UTF-8 JSON <= 4094 B."""
    if _fits(payload):
        return payload
    query = payload.get("query")
    if isinstance(query, str) and len(query) > QUERY_CLIP_CHARS:
        payload["query"] = query[:QUERY_CLIP_CHARS]
        payload["query_truncated"] = True
    if _fits(payload):
        return payload
    for key in ("script_version", "elapsed_ms", "budget_ms"):
        payload.pop(key, None)
    if _fits(payload):
        return payload
    hits = payload.get("hits")
    if isinstance(hits, list):
        dropped = 0
        while len(hits) > 1 and not _fits(payload):
            hits.pop()
            dropped += 1
        if dropped:
            payload["truncated"] = True
            payload["omitted"] = int(payload.get("omitted") or 0) + dropped
            payload["count"] = len(hits)
    if _fits(payload):
        return payload
    _compress_payload(payload)
    if _fits(payload):
        return payload
    trace = payload.get("trace")
    if (isinstance(trace, dict) and isinstance(trace.get("path"), list)
            and len(trace["path"]) > 1):
        dropped = 0
        while len(trace["path"]) > 1 and not _fits(payload):
            trace["path"].pop()
            dropped += 1
        if dropped:
            payload["trace_truncated"] = True
            payload["trace_omitted"] = int(payload.get("trace_omitted") or 0) + dropped
    if _fits(payload):
        return payload
    return _minimal_payload(payload, payload.get("limit", DEFAULT_LIMIT))


# ── text rendering ──────────────────────────────────────────────────────────


def _stdout_text_bytes(text):
    """Worst-case raw stdout bytes: internal newlines + trailing newline CRLF."""
    return len(text.replace("\n", "\r\n").encode("utf-8")) + 2


def format_text(payload):
    """Human text summary bounded by 4096 B worst-case CRLF measure."""
    status = payload.get("status") or STATUS_OK
    index = payload.get("index") if isinstance(payload.get("index"), dict) else {}
    hits = payload.get("hits") if isinstance(payload.get("hits"), list) else []
    count = payload.get("count", len(hits))
    query = _clip_text(payload.get("query") or "", 80)

    def header(query_text, hit_count):
        return ("Governance Search governance-search/1 | query: %s | "
                "index: %s/%s | hits: %s" % (
                    query_text or "-", index.get("status") or "unknown",
                    index.get("mode") or "unknown", hit_count))

    def build(shown, extra_omitted, query_text=None):
        lines = [header(query_text if query_text is not None else query, count)]
        if status in (STATUS_INVALID_QUERY, STATUS_GOVERNANCE_MISSING,
                      STATUS_HOST_ROOT_UNAVAILABLE):
            if payload.get("message"):
                lines.append("status: %s | %s" % (
                    status, _clip_text(payload.get("message"), 80)))
            else:
                lines.append("status: %s" % status)
            if payload.get("remedy"):
                lines.append("remedy: %s" % _clip_text(payload.get("remedy"), 120))
        else:
            for position, hit in enumerate(shown, 1):
                if not isinstance(hit, dict):
                    continue
                line = hit.get("line")
                lines.append("%d. %s [%s/%s] %s %s:%s sha256=%s" % (
                    position, hit.get("id") or "-",
                    hit.get("family") or "-", hit.get("kind") or "-",
                    hit.get("date") or "-", hit.get("path") or "-",
                    line if line is not None else "-",
                    hit.get("row_sha256") or "-"))
                lines.append("   %s" % _clip_text(hit.get("brief") or "", 100))
            trace = payload.get("trace")
            if isinstance(trace, dict) and isinstance(trace.get("path"), list):
                ids = [row.get("id") or "-" for row in trace["path"]
                       if isinstance(row, dict)]
                lines.append("trace: %s -> %s" % (
                    trace.get("seed") or "-", " > ".join(ids)))
            if index.get("degraded"):
                reason = index.get("fallback_reason") or index.get("status") or "degraded"
                lines.append("index: degraded (%s)" % _clip_text(reason, 80))
        omitted = int(payload.get("omitted") or 0) + extra_omitted
        if payload.get("truncated") or extra_omitted:
            lines.append("truncated: omitted %d hit(s)" % omitted)
        if payload.get("query_truncated"):
            lines.append("query_truncated: true")
        if payload.get("trace_truncated"):
            lines.append("trace_truncated: omitted %s trace row(s)" % (
                payload.get("trace_omitted", 0)))
        if payload.get("source_skipped_count"):
            lines.append("source_skipped_count: %s" % payload.get("source_skipped_count"))
        return lines

    shown = list(hits)
    extra_omitted = 0
    while True:
        text = "\n".join(build(shown, extra_omitted))
        if _stdout_text_bytes(text) <= MAX_STDOUT_BYTES:
            return text
        if len(shown) > 1:
            shown.pop()
            extra_omitted += 1
            continue
        break

    if shown and isinstance(shown[0], dict):
        first = dict(shown[0])
        first["path"] = _clip_text(first.get("path"), 40)
        first["id"] = _clip_text(first.get("id"), 40) if first.get("id") else first.get("id")
        first["brief"] = _clip_text(first.get("brief"), 24)
        first["row_sha256"] = _clip_text(first.get("row_sha256"), 64)
        text = "\n".join(build([first], extra_omitted))
        if _stdout_text_bytes(text) <= MAX_STDOUT_BYTES:
            return text

    short_query = _clip_text(query, 20)
    minimal_lines = [header(short_query, 0), "status: %s" % status,
                     "truncated: text budget"]
    if payload.get("message"):
        minimal_lines.append("message: %s" % _clip_text(payload.get("message"), 60))
    text = "\n".join(minimal_lines)
    if _stdout_text_bytes(text) <= MAX_STDOUT_BYTES:
        return text
    return header("", 0)


# ── CLI ─────────────────────────────────────────────────────────────────────


def add_arguments(parser):
    """Register the subcommand's arguments (single source for engine+tests)."""
    parser.add_argument("query", help="Search text or record id")
    parser.add_argument(
        "--limit", type=int, default=DEFAULT_LIMIT,
        help="Maximum hits (default %d; clamped 1-10 by D2, <1 falls back to 5)."
             % DEFAULT_LIMIT)
    parser.add_argument(
        "--format", choices=("json", "text"), default="json",
        help="Compact UTF-8 JSON (default, governance-search/1) or human text.")
    parser.add_argument(
        "--governance-dir", default=None,
        help="Explicit governance directory (overrides --project-root).")
    parser.add_argument(
        "--index", default=None,
        help="Explicit index database path (default: <governance>/.index.sqlite).")
    parser.add_argument(
        "--budget-ms", type=int, default=DEFAULT_BUDGET_MS,
        help="Entry budget in milliseconds (default %d)." % DEFAULT_BUDGET_MS)
    parser.add_argument(
        "--refresh", action="store_true",
        help="Explicit opt-in write: run D1 refresh_index before querying; the "
             "result is reported in index.refresh (read-only roles must not "
             "pass this flag).")


def _emit(payload, fmt):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if fmt == "text":
        print(format_text(payload))
    else:
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))


def cmd_governance_search(args):
    """CLI handler wired into registry.py's command table."""
    started = time.monotonic()
    budget_ms = getattr(args, "budget_ms", DEFAULT_BUDGET_MS)
    if not isinstance(budget_ms, int) or budget_ms < 0:
        budget_ms = DEFAULT_BUDGET_MS
    limit = normalize_limit(getattr(args, "limit", DEFAULT_LIMIT))
    fmt = getattr(args, "format", "json")
    if fmt not in ("json", "text"):
        fmt = "json"
    query = getattr(args, "query", "") or ""
    if not str(query).strip():
        payload = _special_payload(
            str(query), STATUS_INVALID_QUERY, INVALID_QUERY_MESSAGE,
            INVALID_QUERY_REMEDY, None, budget_ms, started, time.monotonic)
        payload["limit"] = limit
        _emit(_enforce_budget(payload), fmt)
        sys.exit(2)

    governance_dir = getattr(args, "governance_dir", None)
    host_root = getattr(args, "_validated_host_root", None)
    if governance_dir:
        governance_root = os.path.abspath(str(governance_dir))
    else:
        if host_root is None:
            from resolve_entry import resolve_host_root
            host_root = resolve_host_root(getattr(args, "project_root", None))
        if host_root is None:
            payload = _special_payload(
                str(query), STATUS_HOST_ROOT_UNAVAILABLE,
                HOST_ROOT_UNAVAILABLE_MESSAGE, HOST_ROOT_UNAVAILABLE_REMEDY,
                None, budget_ms, started, time.monotonic)
            payload["limit"] = limit
            _emit(_enforce_budget(payload), fmt)
            sys.exit(1)
        governance_root = os.path.join(str(host_root), ".governance")

    try:
        payload = build_search_payload(
            governance_root, str(query), index_path=getattr(args, "index", None),
            limit=limit, budget_ms=budget_ms,
            refresh=bool(getattr(args, "refresh", False)), started=started)
        code = 0
    except OSError:
        payload = _special_payload(
            str(query), STATUS_HOST_ROOT_UNAVAILABLE,
            HOST_ROOT_UNAVAILABLE_MESSAGE, HOST_ROOT_UNAVAILABLE_REMEDY,
            None, budget_ms, started, time.monotonic)
        payload["limit"] = limit
        payload = _enforce_budget(payload)
        code = 1
    _emit(payload, fmt)
    if code:
        sys.exit(code)
