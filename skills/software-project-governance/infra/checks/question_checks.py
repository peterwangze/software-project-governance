"""Read-only bootstrap and full-check projections of the native question register."""

import re
import stat
from datetime import date, datetime, timezone
from heapq import nsmallest
from pathlib import Path


EFFECTIVE_DATE = date(2026, 12, 2)
_ACTIVE_STATES = ("registered", "asked", "provisional", "parked")
_DECISION_ID = re.compile(r"DEC-[0-9]+")
_QUESTION_TAIL = re.compile(r"事项 (Q-[0-9]{4})$")
_COMPLETED_RISK = re.compile(
    r"(?<!未)(?<!尚)已(?:经)?(?:(?:执行|完成)了?)?"
    r"(?:发布|回滚|删除|覆盖|推送|接受降级|接受风险|绕过)"
)
_ACTION_CLAUSE = re.compile(r"[^,，。！!？?；;\r\n]+")
_CONDITIONAL_ACTION = re.compile(
    r"(?:如果|假如|倘若|若(?!干)|一旦|只要|除非|即使|是否)|^\s*(?:假设|则|那么|否则)"
)
# A subject can introduce a premise with 假设. Require a consequence in the
# same sentence and keep references to (or denials of) an assumption distinct.
_ASSUMPTION_INTRODUCTION = re.compile(
    r"^\s*(?!(?:按|根据|依据|依照|基于))[^:：]*?"
    r"(?<![的原该此了])(?<!(?:不是|并非|没有|并未|未作|不作))假设"
    r"(?!的|之[下中]|成立|不成立|(?:[上下前后时中内]|之[前后])\s*$)"
)
_CONSEQUENT_CLAUSE = re.compile(r"[,，；;]\s*(?:则|那么|届时(?:就|便|再|将))")
_FACTUAL_CONTRAST = re.compile(r"(?:但(?:是)?|不过|而)(?:事实上|实际上|经核实)")
_DENIED_ACTION = re.compile(
    r"(?:不是|并非|不(?:代表|表示|意味着)|(?:没有|未能|尚未|并未|未经)确认)$"
)
_FORBIDDEN_ATTRIBUTION = re.compile(
    r"(?:不[能可应得]|避免|防止|禁止).*"
    r"(?:记(?:录)?|写|报(?:告)?|判(?:定)?|认定|称|描述|视|当)(?:为|成|作)$"
)
# Exempt only the object of an affirmative ratification or marker cleanup.
# A complete quoted example takes precedence over action clauses inside it.
_PAST_DECISION = r"(?:(?:待确认|此前|历史|既有|原有)的?)?暂行(?:裁决|决定)"
_PROVISIONAL_LABEL = r"暂行(?:/(?:非用户|待)确认)?"
# A comma alone can introduce a qualification. Require a separate action or a
# question tail, and verify the closure object without consuming its contents.
_REFERENCE_END = (
    r"(?:[，,]\s*另采纳[\u4e00-\u9fff]+的建议)?"
    rf"(?:$|[。；;]|[，,]\s*{_QUESTION_TAIL.pattern})"
)
_TICKET = r"[A-Z][A-Z0-9]*-[0-9]+"
# A colon needs a completed archive statement or a fully validated list.
# The lookahead leaves any additional 暂行 visible to the main scan.
_CLOSURE_NOTE = (
    rf"(?:(?P<archive>[\u4e00-\u9fff]+)已经存档|追认\s*(?P<objects>[^。；;]+?)){_REFERENCE_END}"
)
_ANNOTATION = r"(?:（[^（）()]+）|\([^（）()]+\))"
_RATIFIED_ITEM = re.compile(
    rf"\s*{_TICKET}(?:(?:/[0-9]+)+|\.\.{_TICKET})?(?P<note>{_ANNOTATION})?\s*"
)
_FINAL_TOPIC = re.compile(rf"与\s*{_TICKET}\s+(.+)默认")
_TOPIC_WORD = r"[A-Za-z0-9\u4e00-\u9fff]+"
_TOPIC_LABEL = re.compile(rf"{_TOPIC_WORD}(?:(?:[_/]|(?<=[A-Z0-9])-(?=[0-9])){_TOPIC_WORD})*")
# A predicate, condition or review state cannot identify a historical subject.
# Review terms may still modify nouns (e.g. a limit on the number of reviews).
_DISPOSITION = re.compile(
    r"[已拟未待否吗呢若须需将尚不]|申请|草案|建议|提[案议]|计划|仅供|假[如设]|如果|条件|可能|取决"
    r"|追认|确认|认可|同意|审批|批准|通过|采纳|授权|许可|决定|裁决|拒绝|驳回"
    r"|撤[回销消]|取消|[失生无]效|作废|废[止弃除]|暂[行定缓停]|搁置|挂起|[中终]止|延期|推迟|延后"
    # Progressive aspect at a topic boundary also covers unfamiliar processes.
    r"|[正仍]在|处于|在[审议核批查办]|中(?=$|[与及和/_])"
    r"|(?:审[议核查理阅]|[复评会联]审|复核|讨论|表决|评估|投票|公示|处理|进行)"
    r"(?:中|阶段|期间|前|后|$|[与及和/_])"
)
_ENGLISH_STATUS = re.compile(
    r"(?<![a-z])(?:pending|denied|proposed|approved|rejected|ratified|void(?:ed)?|cancelled|canceled"
    r"|invalid(?:ated)?|revoked|withdrawn|deferred|postponed|suspended|on[ _]?hold|under[ _]?review"
    r"|in[ _]?progress)(?![a-z])", re.I,
)
_CLOSURE = rf"并关闭\s*(?:[\u4e00-\u9fff]*工单|{_TICKET})(?:{_REFERENCE_END}|[:：]\s*{_CLOSURE_NOTE})"
_MARKER_NOTE = re.compile(r"历史(.*)保留|附[表件录]仍?供查阅")
_RATIFIED_REFERENCE = re.compile(
    r"""(?P<quotation>“[^“”]*”|‘[^‘’]*’|「[^「」]*」|『[^『』]*』|"[^"]*"|'[^']*'|`[^`]*`)"""
    r"|(?:^|[。；;])\s*(?:(?:\([0-9]+\)|（[0-9]+）)\s*)?"
    r"(?:"
    rf"(?:(?:用户)?(?:已经?)?(?:正式)?追认了?(?:全部|所有)?{_PAST_DECISION}"
    rf"|{_PAST_DECISION}已经?(?:获用户)?(?:正式)?追认)"
    rf"(?={_REFERENCE_END}|{_CLOSURE})"
    r"|(?:(?:活跃|当前)?正文)?清理已获?追认的"
    rf'(?:{_PROVISIONAL_LABEL}|“{_PROVISIONAL_LABEL}”|"{_PROVISIONAL_LABEL}")标注'
    rf"(?=(?P<marker>{_ANNOTATION})?{_REFERENCE_END})"
    r")"
)


def _is_topic(label):
    compact = label.replace(" ", "")
    if _ENGLISH_STATUS.search(label) or _ENGLISH_STATUS.search(compact):
        return False
    # 延期 is a status on its own. In a coordinated title, require complete,
    # neutral subjects on both sides of the conjunction.
    return all(_TOPIC_LABEL.fullmatch(part) and not _DISPOSITION.search(part)
               for part in re.split(r"延期[与及和]", compact))


def _ratified_objects(text):
    """Consume every item, including its annotation and any final numbered topic."""
    pos = 0
    while True:
        item = _RATIFIED_ITEM.match(text, pos)
        if not item:
            return False
        note = item["note"]
        if note and not _is_topic(note[1:-1]):
            return False
        pos = item.end()
        if pos == len(text):
            return True
        if text[pos] != "、":
            topic = _FINAL_TOPIC.fullmatch(text, pos)
            return bool(topic and _is_topic(topic[1]))
        pos += 1


def _keep_unresolved_reference(match):
    if match["quotation"]:
        return match[0]
    if match["archive"] and not _is_topic(match["archive"]):
        return match[0]
    if match["objects"] and not _ratified_objects(match["objects"]):
        return match[0]
    if match["marker"]:
        note = _MARKER_NOTE.fullmatch(match["marker"][1:-1])
        if not note or (note[1] and not _is_topic(note[1])):
            return match[0]
    return ""


def _has_provisional_decision(content):
    """Keep quotations and every 暂行 outside the recognized historical phrases."""
    return "暂行" in content and "暂行" in _RATIFIED_REFERENCE.sub(_keep_unresolved_reference, content)


def _asserts_completed_risk(text):
    """Distinguish a completed action from a conditional or denied account of one."""
    for matched_clause in _ACTION_CLAUSE.finditer(text):
        clause = matched_clause.group()
        has_consequence = _CONSEQUENT_CLAUSE.match(text, matched_clause.end())
        for action in _COMPLETED_RISK.finditer(clause):
            prefix = clause[:action.start()].rstrip(" \t:：\"'“「『")
            introduction = _ASSUMPTION_INTRODUCTION.match(prefix) if has_consequence else None
            in_premise = introduction and not _FACTUAL_CONTRAST.search(prefix, introduction.end())
            if (_CONDITIONAL_ACTION.search(prefix) or in_premise
                    or _DENIED_ACTION.search(prefix) or _FORBIDDEN_ATTRIBUTION.search(prefix)):
                continue
            return True
    return False


def _read_pending_questions(root):
    path = root / ".governance" / "pending-questions.json"
    try:
        if not path.parent.resolve().is_relative_to(root):
            return "unavailable", (), "治理目录指向项目之外"
        mode = path.lstat().st_mode
        if not (stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
            return "unavailable", (), "清单路径不是普通文件"
    except FileNotFoundError:
        return "absent", (), None
    except (OSError, RuntimeError) as exc:
        return "unavailable", (), str(exc)
    # Absent projects do not import the writer or its transaction dependencies.
    from question_batch import _load

    try:
        return "ok", _load(path)["items"], None
    except (ValueError, TypeError, RecursionError) as exc:
        return "parse_error", (), str(exc)
    except OSError as exc:
        return "unavailable", (), str(exc)


def empty_pending_questions(state):
    return {
        "state": state, "total": 0, "by_state": dict.fromkeys(_ACTIVE_STATES, 0), "blocking": 0,
        "oldest_first_seen": None, "blocking_ids": [],
    }


def pending_questions_summary(root):
    """Summarize only unsettled questions, without exposing their text."""
    state, items, _ = _read_pending_questions(root)
    result = empty_pending_questions(state)
    counts = result["by_state"]
    if not items:
        return result

    oldest = None

    def blocking_order():
        nonlocal oldest
        for item in items:
            if item["state"] not in counts:
                continue
            counts[item["state"]] += 1
            when = datetime.fromisoformat(item["registered_at"])
            if oldest is None or when < oldest:
                oldest = when
            if item["blocking"]:
                result["blocking"] += 1
                yield when, item["id"]

    result["blocking_ids"] = [qid for _, qid in nsmallest(3, blocking_order())]
    result["total"] = sum(counts.values())
    if oldest is not None:
        result["oldest_first_seen"] = oldest.isoformat()
    return result


def _decision_rows(path):
    from governance_readers import governance_table_cells
    from governance_store import DEC_COLUMNS
    from ledger_identifiers import _DECISION_TEMPLATE_FIELDS, _decision_table_rows

    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    for _, cells, header in _decision_table_rows(text, governance_table_cells):
        if len(cells) == DEC_COLUMNS:
            dec_id, day, decider, content = cells[:4]
        elif len(cells) == len(_DECISION_TEMPLATE_FIELDS):
            names = header if header and len(header) == len(cells) else _DECISION_TEMPLATE_FIELDS
            values = dict(zip(names, cells))
            dec_id, day, decider, content = (
                values.get(name, "") for name in ("编号", "日期", "决策人", "决策内容")
            )
        else:
            continue
        if _DECISION_ID.fullmatch(dec_id):
            yield dec_id, day, decider, content


def _on_or_after_effective_date(day):
    try:
        parsed = date.fromisoformat(day)
        return day == parsed.isoformat() and parsed >= EFFECTIVE_DATE
    except ValueError:
        return False


def _check_asked(root, item, now, seconds, failures, warnings):
    from question_batch import _time
    from question_shapes import WAIT

    qid = item["id"]
    last_asked = item.get("last_asked_at")
    if not (last_asked and seconds is not None
            and (now - _time(last_asked)).total_seconds() > seconds):
        return
    if any(question["no_answer"] == WAIT for question in item["questions"]):
        warnings.append(f"{qid} 须等答复，已超过无人值守等待时限")
    if item["awaiting_result"]:
        warnings.append(f"{qid} 已问超过无人值守等待时限，仍无结果记录")


def _check_provisional(item, decisions, decision_targets, failures, warnings):
    from interruption_contracts import validate_assumption_record

    qid = item["id"]
    record = item.get("assumption")
    for issue in validate_assumption_record(record):
        failures.append(f"{qid} 暂行事项没有合规关联记录：{issue}")
    texts = [record.get(field) for field in ("basis", "rollback")] if isinstance(record, dict) else []
    link = item.get("link")
    if isinstance(link, dict) and link.get("type") == "decision":
        dec_id = link.get("id")
        row = decisions.get(dec_id) if isinstance(dec_id, str) else None
        if row is None or row[1] == "用户" or not _has_provisional_decision(row[2]):
            failures.append(f"{qid} 关联的是决定行而不合规：{dec_id}")
        else:
            target = decision_targets.get(dec_id)
            if target is not None and target != qid:
                failures.append(f"{qid} 关联的决定 {dec_id} 回指另一事项 {target}")
        if row is not None:
            texts.append(row[2])
    if any(isinstance(text, str) and _asserts_completed_risk(text) for text in texts):
        warnings.append(f"{qid} 暂行记录记有已完成的受限动作，请复核实际执行与授权")


def check_question_channel(root, *, now=None):
    """Return the product findings consumed by the full governance check."""
    from workflow_cli_operations import _question_wait_minutes

    root = Path(root).resolve()
    state, items, error = _read_pending_questions(root)
    failures, warnings = [], []
    if state == "parse_error":
        return [f"待裁决清单损坏：{error}"], warnings
    if state == "unavailable":
        return [f"待裁决清单不可用：{error}"], warnings

    gov = root / ".governance"
    try:
        decisions = {dec_id: (day, decider, content)
                     for dec_id, day, decider, content in _decision_rows(gov / "decision-log.md")}
    except (OSError, UnicodeError) as exc:
        decisions = {}
        failures.append(f"无法核对决定台账：{exc}")

    active = {item["id"]: item for item in items}
    decision_targets = {}
    for dec_id, (day, _, content) in decisions.items():
        if not _has_provisional_decision(content) or not _on_or_after_effective_date(day):
            continue
        match = _QUESTION_TAIL.search(content)
        target = active.get(match[1]) if match else None
        if target is None or target["state"] != "provisional":
            qid = match[1] if match else "正文末尾无有效事项编号"
            failures.append(f"{dec_id} 关联记录不指向暂行事项：{qid}")
        else:
            decision_targets[dec_id] = target["id"]

    if not items:
        return failures, warnings
    now = now if now is not None else datetime.now(timezone.utc)
    try:
        seconds = _question_wait_minutes(gov / "plan-tracker.md") * 60
    except (OSError, ValueError) as exc:
        seconds = None
        warnings.append(f"无法核对无人值守等待时限：{exc}")
    from question_shapes import RETIRED_SHAPE_NOTICE

    for item in items:
        if item.get("shape_retired") and item["state"] in _ACTIVE_STATES:
            # FIX-690 K4R / K-07: the text face names the retired shape so a
            # live item is not silently carried as if the shape still existed.
            warnings.append(
                f"{item['id']} {item.get('shape_notice') or RETIRED_SHAPE_NOTICE}；"
                "仍需要用户裁决的，请按现行固定形状重新登记"
            )
        if item["state"] == "asked":
            _check_asked(root, item, now, seconds, failures, warnings)
        elif item["state"] == "provisional":
            _check_provisional(item, decisions, decision_targets, failures, warnings)
        elif (item["state"] == "registered" and item["blocking"] and seconds is not None
              and (now - datetime.fromisoformat(item["registered_at"])).total_seconds() > seconds):
            warnings.append(f"{item['id']} 阻断在途，登记后超过无人值守等待时限仍未问")
    return failures, warnings
