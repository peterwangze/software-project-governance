"""Verify ordered ledger identifiers and the structure of governance files."""
import re


def check_sequential_ids(*, governance_dir, data_source):
    """Verify ID continuity in governance records:
    1. DEC-XXX: detect numbering gaps starting from 001
    2. EVD-XXX: detect numbering gaps
    3. RISK-XXX: detect numbering gaps
    4. Cross-reference integrity: task IDs referenced in evidence/decision/risk
       must exist in plan-tracker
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

    dec_path = governance_dir / "decision-log.md"
    evd_path = governance_dir / "evidence-log.md"
    risk_path = governance_dir / "risk-log.md"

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

    # Collect task IDs referenced in evidence-log (hot + archive)
    evd_task_ids = ds.get_all_evidence_task_ids()

    # Collect task IDs referenced in decision-log
    dec_task_ids = set()
    if dec_path.is_file():
        dec_content = dec_path.read_text(encoding="utf-8")
        for m in re.finditer(r"\b([A-Z]+-\d+)\b", dec_content):
            task_id = m.group(1)
            if re.match(r"^[A-Z]+-\d+$", task_id) and not task_id.startswith("DEC-"):
                dec_task_ids.add(task_id)

    # Collect task IDs referenced in risk-log
    risk_task_ids = set()
    if risk_path.is_file():
        risk_content = risk_path.read_text(encoding="utf-8")
        for m in re.finditer(r"\b([A-Z]+-\d+)\b", risk_content):
            task_id = m.group(1)
            if re.match(r"^[A-Z]+-\d+$", task_id) and not task_id.startswith("RISK-"):
                risk_task_ids.add(task_id)

    orphan_evd = sorted(evd_task_ids - all_task_ids)
    orphan_dec = sorted(dec_task_ids - all_task_ids - evd_task_ids)  # avoid dup reporting
    orphan_risk = sorted(risk_task_ids - all_task_ids)

    # Completed tasks without evidence (archive-aware). Only hot missing
    # evidence is actionable; archived gaps are historical residue.
    completed_entries = ds.get_all_completed_task_entries()
    completed = {entry["id"] for entry in completed_entries}
    hot_completed = {
        entry["id"] for entry in completed_entries
        if entry.get("source") == "hot"
    }
    missing_evd_all = completed - evd_task_ids
    missing_evd = sorted(missing_evd_all & hot_completed)
    historical_missing_evd = sorted(missing_evd_all - set(missing_evd))

    return {
        "dec_ids": dec_ids,
        "evd_ids": evd_ids,
        "risk_ids": risk_ids,
        "dec_gaps": dec_gaps,
        "evd_gaps": evd_gaps,
        "risk_gaps": risk_gaps,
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


def _print_sequential_id_check(si_result):
    """Print Check 13 details and return the blocking issue count."""
    issue_count = 0
    if si_result["dec_gaps"]:
        issue_count += 1
        print(f"│  [WARN] DEC-ID gaps: missing {si_result['dec_gaps']}")
    else:
        print(f"│  [PASS] {_format_id_sequence_status('DEC', si_result['dec_ids'])}")

    if si_result["evd_gaps"]:
        print(f"│  [INFO] EVD-ID gaps: missing {si_result['evd_gaps']} "
              f"(historical archive residue)")
    else:
        print(f"│  [PASS] {_format_id_sequence_status('EVD', si_result['evd_ids'])}")

    if si_result["risk_gaps"]:
        issue_count += 1
        print(f"│  [WARN] RISK-ID gaps: missing {si_result['risk_gaps']}")
    else:
        print(f"│  [PASS] {_format_id_sequence_status('RISK', si_result['risk_ids'])}")

    # REL-108 S8b/CR0-04: a broken task table must not pass as "no tasks".
    # The parse error leads, because BOTH task-dependent readings below are
    # not made — their [PASS] lines would be empty-set passes. Aggregate
    # face stays WARN (non-blocking); the standalone command FAILs.
    parse_error = si_result.get("task_table_parse_error", "")
    if parse_error:
        print(f"│  [WARN] task_table_parse_error — plan-tracker task table "
              f"could not be parsed: {parse_error}")
        print(f"│         任务表读不出来：下面两项（孤儿引用、已完成任务必须有"
              f"证据）本轮未评估，先修任务表再读")

    # Orphan cross-references (REL-108 S8b). Label caliber: WARN on BOTH
    # exits — here (the aggregate face, where a WARN is non-blocking) and in
    # ``governance_fact_cli.cmd_check_sequential_ids`` (the standalone
    # command, where the same entry still means a non-zero exit: 任一问题即
    # 非零退出). Same 10-entry cap on both sides. Historically these are
    # cleanup residues, not schema breaks — hence WARN, never silent.
    orphans = (si_result.get("orphan_evidence_refs", []) +
               si_result.get("orphan_decision_refs", []) +
               si_result.get("orphan_risk_refs", []))
    if parse_error:
        print(f"│  [未评估] cross-referenced task IDs — task table unreadable "
              f"({len(orphans)} candidate(s) not judged)")
    elif orphans:
        print(f"│  [WARN] {len(orphans)} cross-reference(s) to non-existent task ID(s)"
              f" (historical cleanup residue): {orphans[:10]}")
        if len(orphans) > 10:
            print(f"│         ... and {len(orphans) - 10} more")
    else:
        print(f"│  [PASS] All cross-referenced task IDs exist in plan-tracker.")

    missing_evd = si_result.get("completed_missing_evidence", [])
    if parse_error:
        print("│  [未评估] completed tasks without evidence — task table unreadable")
    elif missing_evd:
        issue_count += len(missing_evd)
        print(f"│  [WARN] {len(missing_evd)} completed task(s) without evidence: {missing_evd[:10]}")
    else:
        print(f"│  [PASS] All completed tasks have evidence entries.")

    historical_missing_evd = si_result.get("historical_completed_missing_evidence", [])
    if historical_missing_evd:
        print(f"│  [INFO] {len(historical_missing_evd)} archived completed task(s) "
              f"without evidence (historical residue): {historical_missing_evd[:10]}")
    if issue_count == 0:
        print(f"│  [PASS] All ID sequences are clean.")
    return issue_count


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
    from governance_store import DEC_COLUMNS, DEC_MANDATORY_CELLS, StoreError, _require_date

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
            names = ("编号", "日期", "决策人", "决策内容", "依据")
            missing = [name for name, value in zip(names, cells[:DEC_MANDATORY_CELLS])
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
    issues = []

    # ── 1. plan-tracker.md table column consistency ──
    pt_path = governance_dir / "plan-tracker.md"
    if pt_path.is_file():
        pt_content = pt_path.read_text(encoding="utf-8")
        # Find all markdown tables: contiguous |...| lines after a header row
        lines = pt_content.split("\n")
        current_header_cols = None
        current_header_line = 0
        for i, line in enumerate(lines, 1):
            line = line.strip()
            if not line.startswith("|"):
                current_header_cols = None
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
                continue

            if current_header_cols is not None and cols != current_header_cols:
                issues.append({
                    "type": "table_column_mismatch",
                    "file": ".governance/plan-tracker.md",
                    "line": i,
                    "detail": f"Row has {cols} columns, header (line {current_header_line}) has {current_header_cols}",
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
