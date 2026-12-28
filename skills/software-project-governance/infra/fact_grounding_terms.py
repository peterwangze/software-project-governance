"""FIX-716: shared mention classification for fact-grounding checks.

The module classifies mention forms (A) quoted single terms and (B) category
names with a left frame and a right boundary, masks only Han characters in
mention spans, and writes byte-coordinate span records for the hook's
transport validation.  It deliberately does not define the claim regex:
``UNGROUNDED_CLAIM_RE`` remains the single definition in
``checks/evidence_domain.py`` and is imported lazily by the claim helpers.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys


TERMS = ("假设", "猜测", "推测", "估计", "编造", "幻觉")
INFER_TERMS = ("假设", "猜测", "推测", "估计")
T_RE = re.compile(r"(?:假设|猜测|推测|估计|编造|幻觉)")
LABEL_RE = re.compile(r"(?:这类说法|那类说法|措辞|横幅|字样|说法|一词|词|类)")
SINGLE_LABELS = ("说法", "类", "词")
EXACT_RE = re.compile(
    r"(?:假设|猜测|推测|估计|编造|幻觉)"
    r"|(?:大概|应该|可能)(?:已经|是|可以|完成|存在)"
    r"|我\s*(?:假设|猜测|推测|估计|编造|幻觉)"
    r"|(?:假设|猜测|推测|估计|编造|幻觉)"
    r"(?:这类说法|那类说法|措辞|横幅|字样|说法|一词|词|类)"
)
FP_BEFORE_RE = re.compile(r"我\s*$")
QUOTE_TYPES = [("「", "」"), ("『", "』"), ("“", "”"), ("‘", "’"),
               ('"', '"'), ("'", "'")]
OPEN_QUOTES = set("「『“‘\"'")
CLOSE_QUOTES = set("」』”’\"'")
QUOTE_OPENERS = set("「『“‘")
QUOTE_CLOSERS = set("」』”’")
R_PUNCT = set("；。，、）)")
R_PATTERNS = [
    re.compile(r"(?:各自|分别)?[一二两三四五几](?:类|种|项)"),
    re.compile(r"(?:各自|分别)(?:归档|分类)"),
    re.compile(r"已(?:分类|归档|删除|列入|标记|枚举|识别)"),
    re.compile(r"(?:都|均|也)?渲染成"),
    re.compile(r"的(?:归类|来源|含义)"),
]
HEADS = ("分类结果", "技术提及", "类型说明", "检测项", "分类", "类别", "标签")
S2_RE = re.compile(r"(?:横幅|提示)(?:仍|也|都)?是$")
S3_RE = re.compile(r"(?:都|均|也)?渲染成$")
S6_RE = re.compile(r"已(?:分类|归档|删除|列入|标记|枚举|识别)")
W_VERBS_RE = re.compile(r"(?:含|解释|说明|讨论|定义|介绍|描述|所谓)$")
STRONG_LABELS = ("一词", "这类说法", "那类说法", "字样")
A3_RIGHT_RE = re.compile(
    r"(?:[一二两三四五几](?:类|种|项)原因|"
    r"(?:各自|分别)(?:归档|分类)|已分类)")
TWO_PRED_RE = re.compile(r"(?:各自|分别)(?:归档|分类)")
FACT_NAME = "工具故障横幅"
FACT_CARRIER = "横幅"


def _is_han(ch):
    return "\u4e00" <= ch <= "\u9fff"


def _single_label(label):
    return label in SINGLE_LABELS


def _r_match_end(text, pos, close_roles=None, offset=0):
    if pos >= len(text):
        return pos
    if text[pos] in R_PUNCT:
        return pos + 1
    if close_roles is not None and (offset + pos) in close_roles:
        return pos + 1
    for rx in R_PATTERNS:
        match = rx.match(text, pos)
        if match:
            return match.end()
    if not text[pos:].strip():
        return len(text)
    return None


def _r_match(text, pos, close_roles=None, offset=0):
    return _r_match_end(text, pos, close_roles, offset) is not None


def _r_match_original(text, pos, close_roles=None):
    while pos < len(text) and text[pos].isspace():
        pos += 1
    return _r_match_end(text, pos, close_roles, 0) is not None


def json_regions(text):
    regions = []
    index = 0
    length = len(text)
    decoder = json.JSONDecoder()
    while index < length:
        if text[index] in "{[":
            try:
                _obj, end = decoder.raw_decode(text, index)
            except (ValueError, RecursionError):
                index += 1
                continue
            regions.append((index, end))
            index = end
        else:
            index += 1
    return regions


def _in_json(pos, regions):
    for start, end in regions:
        if start <= pos < end:
            return True
    return False


def _is_apostrophe(text, index):
    if text[index] != "'":
        return False
    if index == 0 or index + 1 >= len(text):
        return False
    before, after = text[index - 1], text[index + 1]
    return (before.isascii() and before.isalnum()
            and after.isascii() and after.isalnum())


def natural_quotes(text, regions):
    pairs = []
    for opener, closer in QUOTE_TYPES:
        if opener == closer:
            open_pos = None
            for index, ch in enumerate(text):
                if (ch != opener or _in_json(index, regions)
                        or _is_apostrophe(text, index)):
                    continue
                if open_pos is None:
                    open_pos = index
                else:
                    pairs.append((open_pos, index))
                    open_pos = None
        else:
            stack = []
            for index, ch in enumerate(text):
                if _in_json(index, regions):
                    continue
                if ch == opener:
                    stack.append(index)
                elif ch == closer and stack:
                    pairs.append((stack.pop(), index))
    return pairs


def quote_roles(text, regions, pairs):
    open_roles = set()
    close_roles = set()
    for opener, closer in pairs:
        open_roles.add(opener)
        close_roles.add(closer)
    for index, ch in enumerate(text):
        if _in_json(index, regions):
            continue
        if ch in QUOTE_OPENERS:
            open_roles.add(index)
        elif ch in QUOTE_CLOSERS:
            close_roles.add(index)
    return open_roles, close_roles


def candidate_at(text, index):
    match = T_RE.match(text, index)
    if not match:
        return None
    label_match = LABEL_RE.match(text, match.end())
    if not label_match:
        return None
    return (match.group(0), label_match.group(0), index,
            match.end(), label_match.end())


def _sep_flags(text, regions, roles=None):
    if roles is None:
        roles = quote_roles(text, regions,
                            natural_quotes(text, regions))
    open_roles, close_roles = roles
    flags = [False] * len(text)
    for index, ch in enumerate(text):
        if ch in "，；。":
            flags[index] = True
        elif index in open_roles or index in close_roles:
            flags[index] = True
    return flags


def _clauses(text, regions, roles=None):
    flags = _sep_flags(text, regions, roles)
    out = []
    start = 0
    for index, flag in enumerate(flags):
        if flag:
            if start < index:
                out.append((start, index))
            start = index + 1
    if start < len(text):
        out.append((start, len(text)))
    return out


def _split_items(text, start, end):
    items = []
    current = start
    for index in range(start, end):
        if text[index] == "、":
            items.append((current, index))
            current = index + 1
    items.append((current, end))
    return items


def _trim_range(text, start, end):
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def _classify_item(text, start, end, is_last, close_roles=None):
    item_start, item_end = _trim_range(text, start, end)
    item_text = text[item_start:item_end]
    if not item_text:
        return {"kind": "invalid", "start": item_start, "end": item_end}
    if item_text == FACT_NAME:
        right_failed = bool(
            is_last
            and not _r_match_original(text, item_end, close_roles))
        return {"kind": "fact", "start": item_start, "end": item_end,
                "carrier": FACT_CARRIER, "syntax_end": item_end,
                "right_failed": right_failed}
    candidate = candidate_at(item_text, 0)
    if candidate:
        term, label, _term_start, _term_end, label_end = candidate
        tail = item_text[label_end:]
        syntax_end = item_start + label_end
        ok = tail == ""
        if tail and is_last:
            match_end = _r_match_end(item_text, label_end, close_roles,
                                     item_start)
            if match_end is not None:
                ok = True
                syntax_end = item_start + match_end
        if ok:
            right_failed = bool(
                is_last and not tail
                and not _r_match_original(text, item_start + label_end,
                                          close_roles))
            return {
                "kind": "candidate", "start": item_start, "end": item_end,
                "t_start": item_start, "t_end": item_start + len(term),
                "label_end": item_start + label_end,
                "term": term, "label": label, "carrier": label,
                "tail": tail, "tail_start": item_start + label_end,
                "syntax_end": syntax_end, "right_failed": right_failed,
            }
        if is_last and tail and tail[0] in OPEN_QUOTES:
            return {"kind": "invalid", "start": item_start, "end": item_end,
                    "right_failed": True}
    return {"kind": "invalid", "start": item_start, "end": item_end}


def _head_scope_end(text, start, close_roles=None):
    index = start
    while index < len(text):
        ch = text[index]
        if ch in "。；":
            break
        if close_roles is not None:
            if index in close_roles:
                break
        elif ch in CLOSE_QUOTES:
            break
        index += 1
    return index


def _outer_segment(text, pos_start, pos_end):
    start = pos_start
    while start > 0 and text[start - 1] not in "。；":
        start -= 1
    end = pos_end
    while end < len(text) and text[end] not in "。；":
        end += 1
    return start, end


def _is_independent(text, pos_start, pos_end, expected, regions,
                    pairs=None):
    seg_start, seg_end = _outer_segment(text, pos_start, pos_end)
    seg_start, seg_end = _trim_range(text, seg_start, seg_end)
    if seg_start >= seg_end:
        return False
    if pairs is None:
        pairs = natural_quotes(text, regions)
    for opener, closer in pairs:
        if opener == seg_start and closer == seg_end - 1:
            seg_start, seg_end = _trim_range(text, opener + 1, closer)
            break
    return text[seg_start:seg_end] == expected.strip()


def mention_spans(text):
    regions = json_regions(text)
    pairs = natural_quotes(text, regions)
    open_roles, close_roles = quote_roles(text, regions, pairs)
    marks = {}

    for opener, closer in pairs:
        content = text[opener + 1:closer]
        stripped = content.strip()
        if not stripped:
            continue
        if EXACT_RE.fullmatch(stripped):
            lead = len(content) - len(content.lstrip())
            start = opener + 1 + lead
            marks[(start, start + len(stripped))] = "A"

    def mark(start, end):
        marks.setdefault((start, end), "B")

    def first_person(start):
        return bool(FP_BEFORE_RE.search(text[:start]))

    s2s3_marks = []
    for index in range(len(text)):
        candidate = candidate_at(text, index)
        if not candidate:
            continue
        term, label, term_start, _term_end, label_end = candidate
        if first_person(term_start):
            continue
        left = text[:term_start]
        right = text[label_end:]
        single = _single_label(label)
        if (S2_RE.search(left) and not single
                and _r_match(text, label_end, close_roles)):
            s2s3_marks.append((term_start, label_end))
        if (S3_RE.search(left)
                and _r_match(text, label_end, close_roles)):
            s2s3_marks.append((term_start, label_end))
        if left.endswith("的") and not single and S6_RE.match(right):
            mark(term_start, label_end)
        if (W_VERBS_RE.search(left) and label in STRONG_LABELS
                and _r_match(text, label_end, close_roles)):
            mark(term_start, label_end)
        if (left.endswith("含") and term in INFER_TERMS and label == "措辞"
                and label_end in close_roles):
            mark(term_start, label_end)
        if (left.endswith("的") and term in INFER_TERMS
                and not single and _r_match(text, label_end, close_roles)):
            mark(term_start, label_end)
        at_start = text[:term_start].strip() == ""
        after_sep = term_start > 0 and (
            text[term_start - 1] in "，；。"
            or (term_start - 1) in open_roles)
        if ((at_start or after_sep) and not single
                and A3_RIGHT_RE.match(right)):
            mark(term_start, label_end)

    suppress_s2s3 = []
    clauses = _clauses(text, regions, (open_roles, close_roles))
    for clause_start, clause_end in clauses:
        item_ranges = _split_items(text, clause_start, clause_end)
        items = [
            _classify_item(text, start, end,
                           idx == len(item_ranges) - 1, close_roles)
            for idx, (start, end) in enumerate(item_ranges)
        ]

        heads = []
        for head in HEADS:
            for match in re.finditer(re.escape(head) + "：",
                                     text[clause_start:clause_end]):
                colon_end = clause_start + match.end()
                candidate = candidate_at(text, colon_end)
                if not candidate:
                    continue
                _term, label, term_start, _term_end, _label_end = candidate
                if first_person(term_start):
                    continue
                head_idx = None
                for idx, (start, end) in enumerate(item_ranges):
                    if start <= colon_end < end:
                        head_idx = idx
                        break
                if head_idx is None:
                    continue
                scope_end = _head_scope_end(text, colon_end, close_roles)
                parts = []
                current = colon_end
                for index in range(colon_end, scope_end):
                    if text[index] in "、，":
                        parts.append((current, index))
                        current = index + 1
                parts.append((current, scope_end))
                scope_last_end = None
                scope_clean = True
                scope_right_failed = False
                scope_marks = []
                valid_any = False
                for start, end in parts:
                    part_start, part_end = _trim_range(text, start, end)
                    part_text = text[part_start:part_end]
                    if not part_text:
                        break
                    part_candidate = candidate_at(part_text, 0)
                    if not part_candidate:
                        break
                    _pterm, _plabel, _pts, _pte, part_label_end = part_candidate
                    tail = part_text[part_label_end:]
                    if tail:
                        part_match_end = _r_match_end(
                            part_text, part_label_end, close_roles, part_start)
                        if part_match_end is None:
                            if part_text[part_label_end] in OPEN_QUOTES:
                                scope_right_failed = True
                            break
                        if part_match_end != len(part_text):
                            scope_clean = False
                            if part_text[part_match_end] in OPEN_QUOTES:
                                scope_right_failed = True
                                break
                    else:
                        part_match_end = part_label_end
                        if not _r_match_original(
                                text, part_start + part_label_end,
                                close_roles):
                            scope_right_failed = True
                            break
                    if first_person(part_start):
                        break
                    scope_marks.append(
                        (part_start, part_start + part_label_end))
                    scope_last_end = part_start + part_match_end
                    valid_any = True
                if not scope_right_failed:
                    for span_start, span_end in scope_marks:
                        mark(span_start, span_end)
                heads.append({
                    "head_idx": head_idx,
                    "colon_end": colon_end,
                    "head_label": label,
                    "scope_last_end": (
                        None if scope_right_failed
                        else (scope_last_end if valid_any else None)),
                    "scope_clean": scope_clean,
                    "scope_right_failed": scope_right_failed,
                })

        list_right_failed = bool(items and items[-1].get("right_failed"))
        if len(items) >= 2 and list_right_failed:
            suppress_s2s3.append((clause_start, clause_end))

        if len(items) >= 2:
            first_start, first_end = item_ranges[0]
            item_start, item_end = _trim_range(text, first_start, first_end)
            item_text = text[item_start:item_end]
            first_candidate = None
            for offset in range(len(item_text)):
                candidate = candidate_at(item_text, offset)
                if not candidate:
                    continue
                term, label, term_start, _term_end, label_end = candidate
                if first_person(item_start + term_start):
                    continue
                left = item_text[:term_start]
                tail = item_text[label_end:]
                s2_match = bool(S2_RE.search(left))
                s3_match = bool(S3_RE.search(left))
                frame_ok = s3_match or (s2_match
                                        and not _single_label(label))
                if (frame_ok
                        and (tail == ""
                             or _r_match(item_text, label_end, close_roles,
                                         item_start))):
                    first_candidate = (item_start + term_start,
                                       item_start + label_end)
                    break
            if first_candidate is not None and not list_right_failed:
                rest_ok = True
                for idx in range(1, len(items)):
                    if items[idx]["kind"] not in ("candidate", "fact"):
                        rest_ok = False
                        break
                if rest_ok:
                    mark(*first_candidate)
                    for item in items[1:]:
                        if item["kind"] == "candidate":
                            mark(item["t_start"], item["label_end"])

        if (items and all(item["kind"] == "candidate" for item in items)
                and not items[-1].get("right_failed")):
            carriers = {item["carrier"] for item in items}
            terms = {item["term"] for item in items}
            last_tail = items[-1]["tail"]
            if (len(carriers) == 1 and len(terms) >= 2
                    and (len(items) >= 3
                         or (len(items) == 2
                             and TWO_PRED_RE.match(last_tail)))):
                list_start = items[0]["start"]
                list_end = items[-1]["syntax_end"]
                expected = text[list_start:list_end]
                if _is_independent(text, list_start, list_end,
                                   expected, regions, pairs):
                    for item in items:
                        mark(item["t_start"], item["label_end"])

        for head in heads:
            head_idx = head["head_idx"]
            index = head_idx - 1
            chain = []
            while index >= 0 and items[index]["kind"] in ("candidate", "fact"):
                chain.insert(0, items[index])
                index -= 1
            if not chain:
                continue
            if chain[0]["kind"] == "fact":
                chain_candidates = [
                    item for item in chain if item["kind"] == "candidate"]
                if (not head.get("scope_right_failed")
                        and all(item["carrier"] == chain[0]["carrier"]
                                for item in chain_candidates)):
                    for item in chain_candidates:
                        mark(item["t_start"], item["label_end"])
            elif (chain[0]["kind"] == "candidate" and head_idx > 0
                  and chain[0] is items[0]):
                if (head.get("scope_right_failed")
                        or head["scope_last_end"] is None
                        or not head.get("scope_clean", True)):
                    continue
                list_start = items[0]["start"]
                list_end = head["scope_last_end"]
                expected = text[list_start:list_end]
                if not _is_independent(text, list_start, list_end,
                                       expected, regions, pairs):
                    continue
                chain_candidates = [
                    item for item in chain if item["kind"] == "candidate"]
                if len(chain_candidates) != len(chain):
                    continue
                if len(chain_candidates) == 1:
                    if chain_candidates[0]["carrier"] == head["head_label"]:
                        mark(chain_candidates[0]["t_start"],
                             chain_candidates[0]["label_end"])
                else:
                    carriers = {item["carrier"] for item in chain_candidates}
                    terms = {item["term"] for item in chain_candidates}
                    if (len(carriers) == 1 and len(terms) >= 2
                            and len(chain_candidates) >= 3
                            and chain_candidates[0]["carrier"]
                            == head["head_label"]):
                        for item in chain_candidates:
                            mark(item["t_start"], item["label_end"])
    for span_start, span_end in s2s3_marks:
        if any(cs <= span_start and span_end <= ce
               for cs, ce in suppress_s2s3):
            continue
        mark(span_start, span_end)
    return sorted(marks.items(), key=lambda item: item[0][0])


def _apply_mask(text, spans):
    chars = list(text)
    for (start, end), _form in spans:
        for index in range(start, end):
            if _is_han(chars[index]):
                chars[index] = "□"
    return "".join(chars)


def mask_mentions(text):
    return _apply_mask(text, mention_spans(text))


def ungrounded_claims(text):
    from checks.evidence_domain import UNGROUNDED_CLAIM_RE
    masked = mask_mentions(text)
    return [
        {"term": match.group(0), "start": match.start(), "end": match.end()}
        for match in UNGROUNDED_CLAIM_RE.finditer(masked)
    ]


def first_ungrounded_claim(text):
    from checks.evidence_domain import UNGROUNDED_CLAIM_RE
    return UNGROUNDED_CLAIM_RE.search(mask_mentions(text))


def _ensure_script_dir():
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)


def _split_table_row(line):
    _ensure_script_dir()
    from plan_task_selection import _split_governance_table_row
    return _split_governance_table_row(line)


def _byte_offset(text, char_index):
    return len(text[:char_index].encode("utf-8"))


def _mask_line_with_spans(line, line_number):
    if not line.strip().startswith("|"):
        return line, []
    parts = _split_table_row(line)
    if "|".join(parts) != line:
        return line, []
    masked_parts = []
    spans = []
    offset = 0
    for part in parts:
        part_spans = mention_spans(part)
        masked = _apply_mask(part, part_spans)
        if masked != part:
            for (start, end), form in part_spans:
                index = start
                while index < end:
                    if _is_han(part[index]):
                        run_end = index + 1
                        while run_end < end and _is_han(part[run_end]):
                            run_end += 1
                        char_start = offset + index
                        char_end = offset + run_end
                        spans.append((
                            line_number,
                            _byte_offset(line, char_start),
                            _byte_offset(line, char_end),
                            form,
                            part[index:run_end],
                        ))
                        index = run_end
                    else:
                        index += 1
        masked_parts.append(masked)
        offset += len(part) + 1
    return "|".join(masked_parts), spans


def _write_spans(path, spans):
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(str(path), flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
        for line_number, start, end, form, original in spans:
            handle.write("%d\t%d\t%d\t%s\t%s\n" % (
                line_number, start, end, form, original))
    if os.name == "posix":
        os.chmod(str(path), 0o600)


def mask_cli(stdin_bytes, spans_path=None):
    lines = stdin_bytes.split(b"\n")
    output_lines = []
    all_spans = []
    for line_number, raw_line in enumerate(lines, 1):
        try:
            line = raw_line.decode("utf-8")
        except UnicodeDecodeError as exc:
            sys.stderr.write("fact_grounding_terms: invalid UTF-8 on line %d: %s\n"
                             % (line_number, exc))
            return None
        masked, spans = _mask_line_with_spans(line, line_number)
        all_spans.extend(spans)
        output_lines.append(masked.encode("utf-8"))
    if spans_path is not None:
        try:
            _write_spans(spans_path, all_spans)
        except OSError as exc:
            sys.stderr.write("fact_grounding_terms: cannot write spans file: %s\n"
                             % exc)
            return None
    return b"\n".join(output_lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="FIX-716 fact-grounding mention mask helper")
    parser.add_argument("--mask", action="store_true",
                        help="mask mention spans in evidence rows read from stdin")
    parser.add_argument("--spans", default=None,
                        help="write byte-coordinate mention spans to this file")
    args = parser.parse_args(argv)
    if not args.mask:
        parser.error("--mask is required")
    data = sys.stdin.buffer.read()
    output = mask_cli(data, args.spans)
    if output is None:
        return 1
    sys.stdout.buffer.write(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
