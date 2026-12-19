"""Verify ordered ledger identifiers and the structure of governance files."""
import re

from cli_diagnostics import Refusal


def _ledger_table_lines(text):
    """Yield top-level table lines and boundaries outside Markdown code examples."""
    fence = ""
    for line in text.split("\n"):
        # Four columns of indentation also make a fence marker literal code.
        if line.startswith("    ") or line.lstrip(" ").startswith("\t"):
            yield ""
            continue
        line = line.strip()
        if fence:
            if line.startswith(fence) and not line.strip(fence[0]):
                fence = ""
            continue
        opening = re.match(r"^(`{3,}|~{3,})", line)
        if opening:
            fence = opening[1]
        yield line if line.startswith("|") else ""


def _registered_requirements(data_source):
    from governance_readers import markdown_table_cells
    from task_priority import iter_reference_tokens

    path = data_source.sample_path
    if not path.is_file() or data_source.task_table_parse_error:
        return set()
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        data_source.task_table_parse_error = f"{type(exc).__name__}: {exc}"
        return set()

    requirements = set()
    in_registry = False
    lines = list(_ledger_table_lines(content))
    for index, line in enumerate(lines):
        if not line:
            in_registry = False
            continue
        if not in_registry and "需求ID" not in line:
            continue
        cells = markdown_table_cells(line)
        if not cells:
            continue
        first = cells[0].strip(" *`")
        has_separator = (index + 1 < len(lines)
                         and re.fullmatch(r"\|(?:\s*:?-+:?\s*\|)+\s*", lines[index + 1]))
        if has_separator:
            in_registry = first == "需求ID"
        elif in_registry:
            token = next(iter_reference_tokens(first), None)
            if token is not None and token[0] == first:
                requirements.add(first)
    return requirements


def _evidence_reference_tokens(cell, scan):
    from governance_archive_data import expand_task_ids

    for field in cell.split(","):
        field = field.strip()
        if re.fullmatch(r"[A-Z]+-\d+\s*~\s*\d+", field):
            for expanded in expand_task_ids(field):
                yield from scan(expanded)
        else:
            yield from scan(field)


def _ledger_reference_rows(ds, scan):
    from archive_indexing import iter_evidence_family_rows
    from archive_parsing import _EVD_ID_SHAPE_RE
    from governance_readers import markdown_table_cells

    # Check 13 includes cold evidence only once the archive has an index.
    cold = ds._cold_evidence_files() if ds._has_archive() else ()
    for row in iter_evidence_family_rows(ds.evidence_path, cold, ds.FAMILY_ROW_PREFIXES["EVD"]):
        if _EVD_ID_SHAPE_RE.fullmatch(row["row_id"]):
            yield "EVD", row["row_id"], _evidence_reference_tokens(row["task_ids"], scan)

    for family, path in (("DEC", ds.decision_path), ("RISK", ds.risk_path)):
        if not path.is_file():
            continue
        for line in _ledger_table_lines(path.read_text(encoding="utf-8")):
            if not line:
                continue
            cells = markdown_table_cells(line)
            if len(cells) > 1 and re.fullmatch(family + r"-\d+", cells[0]):
                yield family, cells[0], scan(" | ".join(cells[1:]))


def _reference_classes(ds, task_ids, *, non_task_prefixes=()):
    from functools import partial
    from task_priority import classify_ledger_reference, iter_reference_tokens

    requirements = _registered_requirements(ds)
    other_prefixes = set(ds.FAMILY_ROW_PREFIXES) | set(non_task_prefixes)
    groups = {group: {} for group in ("task", "requirement", "other", "orphan_task", "unregistered")}
    registered_prefixes = other_prefixes.union(ref.partition("-")[0] for ref in task_ids | requirements)
    scan = partial(iter_reference_tokens, registered_prefixes=registered_prefixes)
    for family, row_id, tokens in _ledger_reference_rows(ds, scan):
        for token in tokens:
            group = classify_ledger_reference(token, task_ids, requirements, other_prefixes)
            groups[group].setdefault(token[0], set()).add((family, row_id))
    result = {}
    for group, entries in groups.items():
        sources = {token: sorted(entries[token]) for token in sorted(entries)}
        result[group] = {"tokens": len(sources), "locations": sum(map(len, sources.values())),
                         "sources": sources}
    return result


_BASELINE_GROUPS = ("orphan_task", "unregistered")
_GAP_FAMILIES = ("DEC", "EVD", "RISK")
_BASELINE_SCHEMA = "sequential-id-baseline/1"


def _unique_json_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _validate_baseline(data, evidence_families):
    from datetime import date
    from task_priority import _TASK_FAMILY_PREFIXES, classify_ledger_reference, iter_reference_tokens

    if not isinstance(data, dict) or data.get("schema") != _BASELINE_SCHEMA:
        raise ValueError(f"schema must be {_BASELINE_SCHEMA!r}")
    for key in ("established_on", "basis", "notes"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ValueError(f"{key} must be nonempty text")
    try:
        if date.fromisoformat(data["established_on"]).isoformat() != data["established_on"]:
            raise ValueError
    except ValueError:
        raise ValueError("established_on must be a calendar date in YYYY-MM-DD") from None

    prefixes = data.get("non_task_prefixes")
    if not isinstance(prefixes, list):
        raise ValueError("non_task_prefixes must be a list")
    for index, prefix in enumerate(prefixes):
        if not isinstance(prefix, str) or not re.fullmatch(r"[A-Z]+", prefix) or prefix in _TASK_FAMILY_PREFIXES:
            raise ValueError(f"non_task_prefixes[{index}]: invalid non-task prefix {prefix!r}")
    if len(set(prefixes)) != len(prefixes):
        raise ValueError("non_task_prefixes contains duplicates")
    for group in _BASELINE_GROUPS:
        if not isinstance(data.get(group), dict):
            raise ValueError(f"{group} must be an object")
        for token, count in data[group].items():
            match = next(iter_reference_tokens(token), None)
            if (match is None or match[0] != token
                    or classify_ledger_reference(match, set(), set(), evidence_families) != group):
                raise ValueError(f"{group}.{token}: invalid identifier or group")
            if type(count) is not int or count < 1:
                raise ValueError(f"{group}.{token} must be a positive integer")
    gaps = data.get("gaps")
    if not isinstance(gaps, dict) or set(gaps) != set(_GAP_FAMILIES):
        raise ValueError("gaps must contain DEC, EVD and RISK")
    for family, values in gaps.items():
        if (not isinstance(values, list) or any(type(n) is not int or n < 1 for n in values)
                or len(set(values)) != len(values)):
            raise ValueError(f"gaps.{family} must contain distinct positive integers")


def _source_witnesses(data):
    from archive_parsing import _EVD_ID_SHAPE_RE

    appendix = data.get("source_witnesses", {})
    valid = {}
    errors = []
    if not isinstance(appendix, dict):
        return valid, ["source_witnesses must be an object"]
    for group, entries in appendix.items():
        if group not in _BASELINE_GROUPS or not isinstance(entries, dict):
            errors.append(f"invalid source_witnesses.{group}")
            continue
        for token, rows in entries.items():
            count = data[group].get(token)
            field = f"source_witnesses.{group}.{token}"
            if count is None or not isinstance(rows, list) or len(rows) != count:
                errors.append(f"{field}: missing allowance or witness count mismatch")
                continue
            locations = set()
            for row in rows:
                if (not isinstance(row, list) or len(row) != 2
                        or not all(isinstance(cell, str) for cell in row)):
                    break
                family, row_id = row
                if family == "EVD":
                    matches = _EVD_ID_SHAPE_RE.fullmatch(row_id)
                else:
                    matches = family in ("DEC", "RISK") and re.fullmatch(family + r"-\d+", row_id)
                if not matches or (family, row_id) in locations:
                    break
                locations.add((family, row_id))
            else:
                valid[group, token] = locations
                continue
            errors.append(f"{field}: invalid or duplicate ledger row {row!r}")
    return valid, errors


def _reject_baseline_json_constant(token):
    raise ValueError(f"invalid JSON number {token!r}")


def _read_sequential_baseline(path, evidence_families):
    import json

    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_json_keys,
                          parse_constant=_reject_baseline_json_constant)
        _validate_baseline(data, evidence_families)
    except FileNotFoundError as exc:
        return {}, {}, [f"{path}: {exc}"] if path.is_symlink() else []
    except (OSError, ValueError, RecursionError) as exc:
        return {}, {}, [f"{path}: {exc}"]
    witnesses, errors = _source_witnesses(data)
    return data, witnesses, [f"{path}: {detail}" for detail in errors]


def _sequential_comparison(data, witnesses, groups, gaps):
    references = {}
    for group in _BASELINE_GROUPS:
        sources = groups[group]["sources"]
        accepted = data.get(group, {})
        rows = {}
        for token in sorted(set(sources) | set(accepted)):
            current = sources.get(token, [])
            count = len(current)
            allowance = accepted.get(token, 0)
            old = witnesses.get((group, token))
            rows[token] = {
                "current": current,
                "stock": min(count, allowance),
                "excess": max(count - allowance, 0),
                "prune": max(allowance - count, 0),
                "witness_additions": sorted(set(current) - old) if old is not None and count > allowance else None,
            }
        references[group] = rows
    gap_changes = {}
    for family, values in gaps.items():
        current = set(values)
        accepted = set(data.get("gaps", {}).get(family, ()))
        gap_changes[family] = {"new": sorted(current - accepted), "stock": sorted(current & accepted),
                               "prune": sorted(accepted - current)}
    return references, gap_changes


def sequential_baseline_proposal(result):
    from datetime import date

    data = result["baseline"]
    proposal = {"schema": _BASELINE_SCHEMA,
                "established_on": data.get("established_on") or date.today().isoformat(),
                "basis": data.get("basis", ""), "notes": data.get("notes", ""),
                "non_task_prefixes": sorted(data.get("non_task_prefixes", [])),
                "gaps": {f: result[f.lower() + "_gaps"] for f in _GAP_FAMILIES},
                "source_witnesses": {}}
    for group in _BASELINE_GROUPS:
        sources = result["reference_classes"][group]["sources"]
        proposal[group] = {token: len(rows) for token, rows in sources.items()}
        proposal["source_witnesses"][group] = sources
    return proposal




def check_sequential_ids(*, governance_dir, data_source):
    """Verify ID continuity in governance records:
    1. DEC-XXX: detect numbering gaps starting from 001
    2. EVD-XXX: detect numbering gaps
    3. RISK-XXX: detect numbering gaps
    4. Classify evidence/decision/risk references by registered task, requirement or family
    5. Completed tasks in plan-tracker must have evidence entries
    """

    def _extract_ids(file_path, prefix):
        """Extract sequential IDs with given prefix from a file, return sorted list of ints."""
        if not file_path.is_file():
            return []
        content = file_path.read_text(encoding="utf-8")
        ids = set()
        for m in re.finditer(rf"\b{re.escape(prefix)}(\d+)\b", content):
            ids.add(int(m.group(1)))
        return sorted(ids)

    def _find_gaps(sorted_ids, prefix):
        """Find gaps in a sorted list of integer IDs. Returns list of missing numbers."""
        if not sorted_ids:
            return []
        gaps = []
        expected = 1  # IDs start at 001
        for num in sorted_ids:
            while expected < num:
                gaps.append(expected)
                expected += 1
            expected = num + 1
        return gaps

    evd_path = governance_dir / "evidence-log.md"

    # Use GovernanceDataSource for archive-aware ID collection.
    # Falls back to hot-file-only when archive/index.md does not exist.
    ds = data_source()

    # DEC/RISK: via GovernanceDataSource (hot + archive)
    dec_ids = ds.get_all_decision_ids()
    risk_ids = ds.get_all_risk_ids()

    # EVD: collect from hot evidence-log + archive evidence files
    evd_id_set = set()
    if evd_path.is_file():
        evd_content = evd_path.read_text(encoding="utf-8")
        for m in re.finditer(r"\bEVD-(\d+)\b", evd_content):
            evd_id_set.add(int(m.group(1)))
    for entry in ds._scan_archive_files(ds.archive_evidence_dir,
                                         ds._extract_evidence_entries):
        evd_match = re.match(r"EVD-(\d+)", entry.get("evd_id", ""))
        if evd_match:
            evd_id_set.add(int(evd_match.group(1)))
    evd_ids = sorted(evd_id_set)

    dec_gaps = _find_gaps(dec_ids, "DEC-")
    evd_gaps = _find_gaps(evd_ids, "EVD-")
    risk_gaps = _find_gaps(risk_ids, "RISK-")

    # Cross-reference: all task IDs in evidence/decision/risk must exist
    # in plan-tracker.  Use GovernanceDataSource to include archived tasks.
    all_task_ids = ds.get_all_task_ids()

    baseline_path = governance_dir / "sequential-id-baseline.json"
    baseline, witnesses, diagnostics = _read_sequential_baseline(baseline_path, ds.FAMILY_ROW_PREFIXES)
    reference_classes = _reference_classes(ds, all_task_ids, non_task_prefixes=baseline.get("non_task_prefixes", ()))
    reference_changes, gap_changes = _sequential_comparison(
        baseline, witnesses, reference_classes, {"DEC": dec_gaps, "EVD": evd_gaps, "RISK": risk_gaps})
    unresolved = {"EVD": set(), "DEC": set(), "RISK": set()}
    for group in ("orphan_task", "unregistered"):
        for token, locations in reference_classes[group]["sources"].items():
            for family, _row_id in locations:
                unresolved[family].add(token)
    orphan_evd = sorted(unresolved["EVD"])
    orphan_dec = sorted(unresolved["DEC"] - unresolved["EVD"])
    orphan_risk = sorted(unresolved["RISK"])

    # Completed tasks without evidence (archive-aware). Only hot missing
    # evidence is actionable; archived gaps are historical residue.
    completed_entries = ds.get_all_completed_task_entries()
    completed = {entry["id"] for entry in completed_entries}
    hot_completed = {
        entry["id"] for entry in completed_entries
        if entry.get("source") == "hot"
    }
    missing_evd_all = completed - ds.get_all_evidence_task_ids()
    missing_evd = sorted(missing_evd_all & hot_completed)
    historical_missing_evd = sorted(missing_evd_all - set(missing_evd))

    return {
        "dec_ids": dec_ids,
        "evd_ids": evd_ids,
        "risk_ids": risk_ids,
        "dec_gaps": dec_gaps,
        "evd_gaps": evd_gaps,
        "risk_gaps": risk_gaps,
        "reference_classes": reference_classes,
        "baseline": baseline,
        "baseline_diagnostics": diagnostics,
        "reference_changes": reference_changes,
        "gap_changes": gap_changes,
        "proposal_read_error": (getattr(ds, "task_table_parse_error", "") or
                                ("" if ds.sample_path.is_file() else f"missing task table {ds.sample_path}")),
        "orphan_evidence_refs": orphan_evd,
        "orphan_decision_refs": orphan_dec,
        "orphan_risk_refs": orphan_risk,
        "completed_missing_evidence": missing_evd,
        "historical_completed_missing_evidence": historical_missing_evd,
        # REL-108 S8b: the hot task-table parse error ("" when clean). A
        # broken table must not turn into an empty task set that passes —
        # the aggregate face WARNs, the standalone command FAILs.
        "task_table_parse_error": getattr(ds, "task_table_parse_error", ""),
    }


def _format_id_sequence_status(prefix, ids):
    """Return a compact, empty-safe ID range summary."""
    if not ids:
        return f"{prefix}-IDs: no entries found."
    return f"{prefix}-IDs: {ids[0]:03d}-{ids[-1]:03d} ({len(ids)} entries, no gaps)"


def _baseline_display(text):
    """Keep project-supplied prose on one line, outside quickscan's verdict syntax."""
    text = " ".join(text.splitlines()).replace("┌─", "┌ ─").replace("Result:", "Result：")
    return re.sub(r"\[([A-Z_]+)\]", r"［\1］", text)


def _print_reference_delta(result, indent):
    from governance_check_cli import emit_health_issue

    data = result["baseline"]
    basis = f"基线 {data['established_on']}，依据 {_baseline_display(data['basis'])}" if data else "无有效项目基线"
    stock = 0
    pruned = 0
    prune = []
    has_excess = False
    for group, label in (("orphan_task", "增量孤儿任务引用"), ("unregistered", "增量未登记前缀引用")):
        excess = []
        for token, item in result["reference_changes"][group].items():
            stock += item["stock"]
            if item["prune"]:
                pruned += item["prune"]
                prune.append(f"{token} ×{item['prune']}")
            if item["excess"]:
                excess.append((token, item))
        if not excess:
            continue
        has_excess = True
        descriptions = []
        for token, item in excess[:10]:
            rows = "、".join(row for _, row in item["current"])
            detail = f"{token} 净超 {item['excess']} 处，当前引用行 {rows}"
            added = item["witness_additions"]
            if added is not None:
                detail += "，见证对照新增来源 " + "、".join(row for _, row in added)
            elif item["stock"]:
                detail += "，原基线未提供可用的完整行见证，无法唯一指出新增来源"
            descriptions.append(detail)
        remainder = f" ... and {len(excess) - 10} more" if len(excess) > 10 else ""
        emit_health_issue("13", "WARN", f"{label}（{len(excess)} 个记号）：" + "；".join(descriptions) + remainder, prefix=indent)

    gap_stock = sum(len(group["stock"]) for group in result["gap_changes"].values())
    for family, amounts in result["gap_changes"].items():
        if amounts["prune"]:
            pruned += len(amounts["prune"])
            prune.append(f"{family} 缺号 {amounts['prune']}")
    other = result["reference_classes"]["other"]
    print(f"{indent}[INFO] 存量：引用 {stock} 处，编号缺口 {gap_stock} 个（{basis}）")
    print(f"{indent}[INFO] 其他记号：{other['tokens']} 个，{other['locations']} 处（{basis}）")
    print(f"{indent}[INFO] 可修剪：{pruned} 处（{basis}）" + ("：" + "；".join(prune) if prune else ""))
    return has_excess


def _sequential_report(result, *, standalone):
    """Render the same comparison using the blocking rules of each public caller."""
    from governance_check_cli import emit_health_issue

    indent = "  " if standalone else "│  "
    issues = 0
    gap_issues = 0
    evidence_issues = 0
    failed = False
    for message in result["baseline_diagnostics"]:
        level = "INFO" if result["baseline"] else "WARN"
        emit_health_issue("13", level, f"{_baseline_display(message)}", prefix=indent)
    for family, change in result["gap_changes"].items():
        new = change["new"]
        if new:
            failed = True
            if family != "EVD":
                issues += 1
                gap_issues += 1
            level = "FAIL" if standalone else ("INFO" if family == "EVD" else "WARN")
            emit_health_issue("13", level, f"{family}-ID gaps: missing {new}", prefix=indent)
        if change["stock"]:
            print(f"{indent}[INFO] {family}-ID gaps: {len(change['stock'])} baseline gap(s)")
        elif not new:
            print(f"{indent}[PASS] {_format_id_sequence_status(family, result[family.lower() + '_ids'])}")

    parse_error = result["task_table_parse_error"]
    if parse_error:
        level = "FAIL" if standalone else "WARN"
        emit_health_issue("13", level, f"task_table_parse_error — plan-tracker task table could not be parsed: {parse_error}", prefix=indent)
        print(f"{indent}[未评估] cross-referenced task IDs — 任务表读不出来，先修任务表再读")
        print(f"{indent}[未评估] completed tasks without evidence — task table unreadable")
        failed = True
    else:
        has_excess = _print_reference_delta(result, indent)
        missing = result["completed_missing_evidence"]
        if missing:
            issues += len(missing)
            evidence_issues += len(missing)
            level = "FAIL" if standalone else "WARN"
            emit_health_issue("13", level, f"{len(missing)} completed task(s) without evidence: {missing if standalone else missing[:10]}", prefix=indent)
        else:
            print(f"{indent}[PASS] All completed tasks have evidence entries.")
        failed = failed or has_excess or bool(missing)

    historical = result["historical_completed_missing_evidence"]
    if historical and not standalone:
        print(f"{indent}[INFO] {len(historical)} archived completed task(s) without evidence "
              f"(historical residue): {historical[:10]}")
    # FIX-709 (design 3 row 13 / addendum G-3, R5 N-5): the two WARN arms are
    # RETURNED with the totals — the report never mutates its input, so a
    # caller that re-reads the result sees exactly what the producer wrote.
    return issues, failed, gap_issues, evidence_issues


class _SequentialIssueCount(int):
    """The printed issue count plus its WARN-arm split (FIX-709).

    Int-compatible on purpose: every existing caller treats the printer's
    return value as a number (tests and the standalone exit path).  The two
    arm attributes are what the aggregate section passes through
    ``fail_only`` — the counts travel with the return value instead of being
    written into the input result (review R5 N-5).
    """

    gap_issues = 0
    evidence_issues = 0


def _print_sequential_id_check(si_result):
    """Print Check 13 details and return its existing blocking issue count."""
    issues, _, gap_issues, evidence_issues = _sequential_report(
        si_result, standalone=False)
    count = _SequentialIssueCount(issues)
    count.gap_issues = gap_issues
    count.evidence_issues = evidence_issues
    return count




# Existing reports group these separators by character, then by position.
_LEGACY_SEPARATORS = (
    ("U+000B", "\x0b"), ("U+000C", "\x0c"), ("U+001C", "\x1c"), ("U+001D", "\x1d"),
    ("U+001E", "\x1e"), ("U+0085", "\x85"), ("U+2028", "\u2028"), ("U+2029", "\u2029"),
)
_LEGACY_CODEPOINTS = frozenset(ord(char) for _, char in _LEGACY_SEPARATORS)
FORBIDDEN_CHARACTERS = (
    _LEGACY_CODEPOINTS | (set(range(0x20)) - {9, 10}) | set(range(0x7F, 0xA0))
    | {0xFEFF} | set(range(0x202A, 0x202F)) | set(range(0x2066, 0x206A))
)
_FORBIDDEN_PATTERN = re.compile("[" + re.escape("".join(map(chr, sorted(FORBIDDEN_CHARACTERS)))) + "]")


def find_forbidden_characters(text):
    """Yield regex matches in source order, with the character and its unmodified offset."""
    return _FORBIDDEN_PATTERN.finditer(text)


class _ControlCharacterRefusal(Refusal):
    def envelope(self):
        return {**super().envelope(), "detail": self.message}


def control_character_refusal(*fields):
    """Return the first refusal for the named sources this writer persists."""
    from governance_store import StoreError, _refuse_forbidden_characters

    for where, value in fields:
        try:
            _refuse_forbidden_characters(where, value)
        except StoreError as exc:
            payload = exc.payload
            return _ControlCharacterRefusal(
                payload["code"], payload["detail"], remedy=payload["remedy"],
                details=payload["details"])
    return None


def normalize_governance_text(text):
    """Normalize raw UTF-8 or decoded ledger text, stripping exactly one file signature."""
    if isinstance(text, bytes):
        text = text.decode("utf-8-sig")
    else:
        text = text.removeprefix("\ufeff")
    return text.replace("\r\n", "\n")


def _scan_unicode_line_separators(*, governance_dir):
    """Report §K3 characters as WARN. The aggregate is non-blocking; standalone validation exits 1.

    Keep the original EVD-890 separator diagnostics first in each file. Report
    all other forbidden characters in encounter order, using normalized line and column.
    """
    scan_files = (
        "plan-tracker.md", "evidence-log.md", "decision-log.md",
        "risk-log.md", "session-snapshot.md",
    )
    issues = []
    for name in scan_files:
        path = governance_dir / name
        if not path.is_file():
            continue  # 存在才扫 — optional hot files (e.g. session-snapshot)
        # Read bytes so universal-newline translation cannot erase an unpaired CR.
        content = normalize_governance_text(path.read_bytes())
        for label, char in _LEGACY_SEPARATORS:
            pos = content.find(char)
            while pos != -1:
                issues.append({
                    "type": "unicode_line_separator",
                    "severity": "WARN",
                    "file": f".governance/{name}",
                    "line": content.count("\n", 0, pos) + 1,
                    "col": pos - content.rfind("\n", 0, pos),
                    "detail": f"{label} line/segment separator in hot file "
                              f"(breaks splitlines-style parsing; "
                              f"EVD-890 class)",
                })
                pos = content.find(char, pos + 1)
        for line_no, line in enumerate(content.split("\n"), 1):
            for match in find_forbidden_characters(line):
                codepoint = ord(match.group())
                if codepoint in _LEGACY_CODEPOINTS:
                    continue
                issues.append({
                    "type": "forbidden_character",
                    "severity": "WARN",
                    "file": f".governance/{name}",
                    "line": line_no,
                    "col": match.start() + 1,
                    "detail": f"U+{codepoint:04X} forbidden character in governance hot file (§K3)",
                })
    return issues


_DECISION_TEMPLATE_FIELDS = (
    "编号", "日期", "主题", "背景", "决策内容", "备选方案", "选择原因",
    "影响范围", "决策人", "关联任务", "后续动作",
)
_DECISION_LONG_REQUIRED = ("编号", "日期", "决策内容", "决策人", "选择原因")


def _decision_table_rows(content, split_row):
    """Yield records with their table's optional legacy header and source line."""
    lines = content.split("\n")
    header = None
    table_kind = None
    fence = None
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if fence:
            if line.startswith(fence) and not line.strip(fence[0]):
                fence = None
            continue
        marker = re.match(r"^(`{3,}|~{3,})", line)
        if marker:
            fence = marker[1]
        if not line.startswith("|"):
            table_kind = None
            continue
        cells = split_row(line)
        if not cells or all(re.fullmatch(r":?-+:?", c) for c in cells):
            continue
        if number < len(lines) and re.fullmatch(r"\s*\|(?:\s*:?-+:?\s*\|)+\s*", lines[number]):
            if ({"决策内容", "选择原因"}.intersection(cells)
                    and {"编号", "日期", "决策人"}.intersection(cells)):
                header = tuple(cells)
                table_kind = "decision"
            else:
                table_kind = "other"
            continue
        if table_kind == "other":
            continue
        # Historical ledgers can separate the header from its DEC rows with
        # blank lines or notes. Keep its named positions for these rows only.
        named_id = header.index("编号") if header and "编号" in header else 0
        has_id = any(index < len(cells) and re.match(r"DEC-\d+\b", cells[index])
                     for index in (0, named_id))
        missing_id_with_date = (len(cells) >= 2 and not cells[0]
                                and re.fullmatch(r"\d{4}-\d{2}-\d{2}", cells[1]))
        if table_kind == "decision" or has_id or missing_id_with_date:
            yield number, cells, header


def _decision_table_issues(content, split_row):
    from governance_store import DEC_COLUMNS, DECISION_COLUMN_NAMES, DEC_MANDATORY_CELLS, StoreError, _require_date

    issues = []
    unknown = []
    compact = long_form = long_header = headerless = False
    fallback_reported = False

    def finding(kind, detail, **fields):
        return dict(type=kind, file=".governance/decision-log.md", detail=detail, **fields)

    for number, cells, header in _decision_table_rows(content, split_row):
        if header and len(header) == len(_DECISION_TEMPLATE_FIELDS):
            long_header = True
        context = ""
        if len(cells) == DEC_COLUMNS:
            compact = True
            missing = [name for name, value in zip(DECISION_COLUMN_NAMES, cells[:DEC_MANDATORY_CELLS])
                       if not value]
            if cells[1]:
                try:
                    _require_date("日期", cells[1])
                except StoreError:
                    missing.append("日期（需为有效 ISO 日期 YYYY-MM-DD）")
            identifier = cells[0]
        elif len(cells) == len(_DECISION_TEMPLATE_FIELDS):
            long_form = True
            if header is None or len(header) != len(_DECISION_TEMPLATE_FIELDS):
                header = None
                headerless = True
                context = "（无表头，按模板列序）"
            values = dict(zip(header or _DECISION_TEMPLATE_FIELDS, cells))
            missing = [name for name in _DECISION_LONG_REQUIRED if not values.get(name)]
            identifier = values.get("编号")
        else:
            unknown.append(f"第 {number} 行 {len(cells)} 格")
            continue
        if missing:
            fallback_reported |= bool(context)
            issues.append(finding("decision_table_fields",
                                  f"{identifier or '决策行'} 第 {number} 行{context}："
                                  f"缺少或无效的必填字段 — {', '.join(missing)}", line=number))
    if unknown:
        issues.append(finding("decision_unknown_row_shape", "未识别的行形：" + "、".join(unknown),
                              severity="INFO"))
    notes = []
    if compact and (long_form or long_header):
        other_shape = "11 列表头" if long_header else "11 格行"
        notes.append(f"5 格行与 {other_shape}并存（E34）；归档门不按关联任务迁移 5 格行")
    if headerless and (notes or not fallback_reported):
        notes.append("无表头，按模板列序")
    if notes:
        issues.append(finding("decision_table_layout", "；".join(notes), severity="INFO"))
    return issues


_TASK_ID_HEADER_LABELS = frozenset({"id", "任务 id", "任务id", "任务号", "编号"})


def _task_id_header_index(cells):
    """The plan-table column that carries the task id, or ``None``.

    FIX-709 (review G2N N-8): attribution follows the HEADER, not whichever
    cell happens to look like an id; an unknown header layout yields no
    attribution (the finding is kept and disclosed).
    """
    for index, cell in enumerate(cells):
        text = str(cell).strip().strip("*`").lower()
        if text in _TASK_ID_HEADER_LABELS:
            return index
    return None


def check_structural_validity(*, governance_dir, skill_file, manifest_file, extract_skill_version,
                              split_markdown_table_row):
    """Validate structural integrity of governance files:
    1. plan-tracker.md: table column count consistency (every row
       pipe-count matches header)
    2. evidence-log.md: every record has consistent column count
       (10 columns standard)
    3. decision-log.md: each ADR contains all required fields
    4. SKILL.md: frontmatter contains required fields (name/version/description)
    5. manifest.json: product / repo_only / exclude sections all present
    6. Unicode line/segment separators (FIX-349 ⑥) in the governance hot
       files — WARN-level disclosure via _scan_unicode_line_separators()
    """
    import json as _json
    import release_scope
    issues = []

    # ── 1. plan-tracker.md table column consistency ──
    pt_path = governance_dir / "plan-tracker.md"
    if pt_path.is_file():
        pt_content = pt_path.read_text(encoding="utf-8")
        # Find all markdown tables: contiguous |...| lines after a header row
        lines = pt_content.split("\n")
        current_header_cols = None
        current_header_line = 0
        current_header_cells = None
        for i, line in enumerate(lines, 1):
            line = line.strip()
            if not line.startswith("|"):
                current_header_cols = None
                current_header_cells = None
                continue
            if "---" in line or ":--" in line:
                continue  # separator row
            # Strip inline code (backtick-quoted) to avoid false | in column count
            # e.g., | text `✅ 已完成 |` next | → the | inside backticks is NOT a column separator
            clean_line = re.sub(r'`+[^`]*`+', '__CODE__', line)
            cols = len(clean_line.split("|")) - 2  # strip outer empty parts
            if not cols:
                continue

            # Heuristic: if this looks like a header (next line is separator),
            # treat it as header
            is_header = False
            if i < len(lines):
                next_line = lines[i].strip()
                if re.match(r"^\|[\s\-:]+\|", next_line):
                    is_header = True

            if is_header:
                current_header_cols = cols
                current_header_line = i
                current_header_cells = split_markdown_table_row(line)
                continue

            if current_header_cols is not None and cols != current_header_cols:
                # FIX-709 (review G2N N-8): attribute a row-level finding
                # through the header's ID column with the shared cell reader.
                # A cell that is not ONE bare task id (placeholder, range,
                # multi-id) stays unattributable: the row is kept and
                # disclosed instead of being pinned to whichever id is first.
                row_cells = split_markdown_table_row(line)
                id_index = _task_id_header_index(current_header_cells or ())
                task_id = (
                    release_scope.task_id_of_cell(row_cells[id_index])
                    if id_index is not None and id_index < len(row_cells)
                    else None)
                issues.append({
                    "type": "table_column_mismatch",
                    "file": ".governance/plan-tracker.md",
                    "line": i,
                    "detail": f"Row has {cols} columns, header (line {current_header_line}) has {current_header_cols}",
                    "task_id": task_id,
                })
    else:
        issues.append({
            "type": "file_missing",
            "file": ".governance/plan-tracker.md",
            "detail": "plan-tracker.md not found",
        })

    # ── 2. evidence-log.md column count consistency ──
    evd_path = governance_dir / "evidence-log.md"
    if evd_path.is_file():
        evd_content = evd_path.read_text(encoding="utf-8")
        evd_lines = evd_content.split("\n")
        standard_cols = None
        for i, line in enumerate(evd_lines, 1):
            line = line.strip()
            if not line.startswith("| EVD-"):
                continue
            parts = split_markdown_table_row(line)
            cols = len(parts)
            if standard_cols is None:
                standard_cols = cols
            elif cols != standard_cols:
                evd_id = parts[0] if parts else "???"
                issues.append({
                    "type": "evidence_col_mismatch",
                    "severity": "WARN",
                    "file": ".governance/evidence-log.md",
                    "line": i,
                    "detail": f"{evd_id}: {cols} columns (expected {standard_cols})",
                    # FIX-709: the row's TaskID cell (live layout index 1);
                    # only a single bare task id attributes (review R5 N-5).
                    "task_id": release_scope.task_id_of_cell(
                        parts[1] if len(parts) > 1 else ""),
                })
    else:
        issues.append({
            "type": "file_missing",
            "file": ".governance/evidence-log.md",
            "detail": "evidence-log.md not found",
        })

    # ── 3. decision-log.md ADR required fields ──
    dec_path = governance_dir / "decision-log.md"
    required_decision_fields = ["日期", "状态", "决策", "原因"]
    if dec_path.is_file():
        dec_content = dec_path.read_text(encoding="utf-8")
        issues.extend(_decision_table_issues(dec_content, split_markdown_table_row))
        # Parse ADR sections: each ADR starts with "## DEC-XXX"
        adr_sections = re.split(r"\n(?=## DEC-)", dec_content)
        for section in adr_sections:
            if not section.strip().startswith("## DEC-"):
                continue
            adr_id = section.split("\n")[0].replace("##", "").strip()
            missing = []
            for field in required_decision_fields:
                if field not in section:
                    missing.append(field)
            if missing:
                issues.append({
                    "type": "decision_missing_fields",
                    "file": ".governance/decision-log.md",
                    "detail": f"{adr_id}: missing required fields — {', '.join(missing)}",
                })
    else:
        issues.append({
            "type": "file_missing",
            "file": ".governance/decision-log.md",
            "detail": "decision-log.md not found",
        })

    # ── 4. SKILL.md frontmatter required fields ──
    skill_path = skill_file()
    if skill_path.is_file():
        content = skill_path.read_text(encoding="utf-8")
        # Extract frontmatter: content between first --- and second ---
        fm_match = re.match(r"^\s*---\s*\n(.*?)\n\s*---", content, re.DOTALL)
        if fm_match:
            fm_text = fm_match.group(1)
            required_frontmatter = ["name:", "description:"]
            missing = []
            for fm_field in required_frontmatter:
                if fm_field not in fm_text:
                    missing.append(fm_field.rstrip(":"))
            if not extract_skill_version(skill_path):
                missing.append("version")
            if missing:
                issues.append({
                    "type": "skill_frontmatter_missing",
                    "file": "skills/software-project-governance/SKILL.md",
                    "detail": f"Frontmatter missing required fields: {', '.join(missing)}",
                })
        else:
            issues.append({
                "type": "skill_frontmatter_missing",
                "file": "skills/software-project-governance/SKILL.md",
                "detail": "No YAML frontmatter found (missing --- delimiters)",
            })

    # ── 5. manifest.json structure ──
    manifest_path = manifest_file()
    if manifest_path.is_file():
        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                manifest = _json.load(f)
            for section in ["product", "repo_only", "exclude_from_cleanup"]:
                if section not in manifest:
                    issues.append({
                        "type": "manifest_section_missing",
                        "file": "skills/software-project-governance/core/manifest.json",
                        "detail": f"manifest.json is missing '{section}' section",
                    })
        except (_json.JSONDecodeError, IOError) as e:
            issues.append({
                "type": "manifest_parse_error",
                "file": "skills/software-project-governance/core/manifest.json",
                "detail": str(e),
            })
    else:
        issues.append({
            "type": "file_missing",
            "file": "skills/software-project-governance/core/manifest.json",
            "detail": "manifest.json not found",
        })

    # ── 6. Unicode line/segment separators in hot files (FIX-349 ⑥) ──
    issues.extend(_scan_unicode_line_separators(governance_dir=governance_dir))

    return issues
