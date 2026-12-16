"""Project-local, atomic registration and disposition of user questions."""

import hashlib
import json
import re
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath

from cli_diagnostics import refused
from governance_store import StoreError, _atomic_write_bytes, _TargetLock
from interruption_contracts import validate_assumption_record
from question_shapes import (
    FIXED_SHAPES,
    PROCEED,
    WAIT,
    check_sheet,
    review_registration,
    trim_why_user,
)


SCHEMA = "pending-questions/1"
STATES = ("registered", "asked", "answered", "provisional", "parked", "withdrawn", "ratified")
TERMINAL = ("answered", "withdrawn", "ratified")
_CONCLUSIONS = {"通过": "review_pass", "属技术取法": "review_technical", "需修改": "review_needs_change"}
_SHEET_FIELDS = ("source", "shape", "questions", "refs", "why_user")


class _Refusal(ValueError):
    def __init__(self, key, message, **details):
        super().__init__(message)
        self.key = key
        self.details = details


def _fail(key, message, **details):
    raise _Refusal(key, message, **details)


def _json(value):
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _fingerprint(questions):
    return hashlib.sha256(_json(questions)).hexdigest()


def _why_user_digest(why_user):
    return hashlib.sha256(_json(why_user)).hexdigest()


def _time(value):
    instant = datetime.fromisoformat(value)
    if instant.utcoffset() is None:
        raise ValueError("时间缺少时区")
    return instant


def _sheet(item):
    return {key: item.get(key) for key in _SHEET_FIELDS}


def _initial():
    return {"schema": SCHEMA, "items": []}


def _invalid_constant(value):
    raise ValueError(f"清单出现不合法的 JSON 数字：{value}")


def _load(path):
    if path.is_symlink():
        _fail("question_file_invalid", f"清单路径是符号链接：{path}")
    try:
        data = json.loads(path.read_bytes(), parse_constant=_invalid_constant)
    except FileNotFoundError:
        return _initial()
    if (
        not isinstance(data, dict)
        or set(data) != {"schema", "items"}
        or data["schema"] != SCHEMA
        or not isinstance(data["items"], list)
    ):
        _fail("question_file_invalid", f"清单格式有误，保留原件：{path}")
    seen = set()
    for entry in data["items"]:
        if not isinstance(entry, dict):
            _fail("question_file_invalid", f"事项格式有误：{path}")
        qid = entry.get("id")
        try:
            if (
                not isinstance(qid, str)
                or not re.fullmatch(r"Q-\d{4}", qid)
                or qid in seen
                or entry["state"] not in STATES
                or type(entry["blocking"]) is not bool
                or type(entry["awaiting_result"]) is not bool
                or type(entry["review_round"]) is not int
                or entry["review_round"] not in (1, 2)
                or any(
                    type(entry[key]) is not int or entry[key] < 0
                    for key in ("unanswered_count", "conflict_count")
                )
                or not isinstance(entry["allowed_terms"], list)
                or not isinstance(entry["history"], list)
                or not isinstance(entry["answers"], dict)
                or check_sheet(_sheet(entry), entry["allowed_terms"])
                or _fingerprint(entry["questions"]) != entry["question_sha256"]
                # ``why_user`` and its digest come as a pair; a legacy item has
                # neither and stays readable (design section 4, path A).
                or ("why_user" in entry) != ("why_user_sha256" in entry)
                or (
                    "why_user" in entry
                    and _why_user_digest(entry["why_user"]) != entry["why_user_sha256"]
                )
            ):
                raise ValueError("事项字段或冻结的题面与指纹不符")
            review = entry["review"]
            if review is not None and (
                not isinstance(review, dict)
                or type(review.get("round")) is not int
                or review["round"] != entry["review_round"]
                or not isinstance(review.get("conclusions"), dict)
                or not isinstance(review.get("path"), str)
                or not isinstance(review.get("sha256"), str)
            ):
                raise ValueError("复核记录缺少本轮回执或逐问结论")
            if not all(isinstance(event, dict) for event in entry["history"]):
                raise ValueError("历史处置格式无效")
            if entry["awaiting_result"] and (entry["state"] != "asked" or not entry.get("last_asked_at")):
                raise ValueError("待答事项缺少已问状态或提问时间")
            _ = entry["last_result"], entry["raw_reply"]
            _time(entry["registered_at"])
            if entry.get("last_asked_at") is not None:
                _time(entry["last_asked_at"])
        except (KeyError, ValueError, TypeError) as exc:
            _fail("question_file_invalid", f"{path} 中的 {qid!r} 无效：{exc}")
        seen.add(qid)
    return data


def _fixed(sheet):
    return sheet["source"] == "fixed" or (
        sheet["source"] == "navigation" and sheet.get("shape") == "F-03"
    )


def _lookup(data, qid):
    for item in data["items"]:
        if item["id"] == qid:
            return item
    _fail("question_unknown", f"没有登记事项 {qid!r}")


def _duplicate(data, sheet, digest, skip=None):
    for other in data["items"]:
        if (
            other["id"] != skip
            and _json(other["refs"]) == _json(sheet["refs"])
            and other["question_sha256"] == digest
        ):
            _fail(
                "question_duplicate", f"相同来源和题面已经登记为 {other['id']}", existing_id=other["id"]
            )


def _review_details(review):
    return {
        "issues": review["issues"],
        "disclosures": review["disclosures"],
        "expected_why_user": review["expected_why_user"],
        "trimmed_why_user_keys": review["trimmed_why_user_keys"],
    }


def _refuse_review(review):
    """Raise the hard refusal first, otherwise the status-quo disclosure."""
    details = _review_details(review)
    if review["issues"]:
        _fail("question_sheet_invalid", "提问单需要改写", **details)
    _fail(
        "question_disclose_only",
        "推荐项为维持现状且不带来新的用户可见后果：降为披露",
        **details,
    )


def _checked(sheet, terms):
    review = review_registration(sheet, terms)
    if review["issues"] or review["disclosures"]:
        _refuse_review(review)
    # Keep only the reasons for the questions that remain; extra keys are
    # trimmed after (not before) the rule check and echoed to the caller.
    kept, _ = trim_why_user(sheet.get("why_user"), len(sheet["questions"]))
    clean = deepcopy(_sheet(sheet))
    clean["why_user"] = deepcopy(kept)
    return (
        clean,
        _fingerprint(sheet["questions"]),
        _why_user_digest(kept),
        review["trimmed_why_user_keys"],
    )


def _review_copy(item):
    return {
        **deepcopy(_sheet(item)),
        "allowed_terms": list(item["allowed_terms"]),
        "allowance_note": "、".join(item["allowed_terms"]) or "无",
    }


def _receipt(root, value):
    if (
        not isinstance(value, str)
        or not value.strip()
        or PureWindowsPath(value).anchor
        or Path(value).is_absolute()
    ):
        _fail("question_review_invalid", "复核回执必须是项目相对文件")
    candidate = root / value
    if (
        ".." in PureWindowsPath(value).parts
        or not candidate.resolve().is_relative_to(root)
        or not candidate.is_file()
    ):
        _fail("question_review_invalid", f"项目内找不到该复核回执：{value}")
    return hashlib.sha256(candidate.read_bytes()).hexdigest()


def _review_ready(root, item):
    if _fixed(item):
        return
    record = item.get("review")
    if (
        not isinstance(record, dict)
        or record.get("round") != item["review_round"]
        or not isinstance(record.get("conclusions"), dict)
    ):
        _fail("question_review_needed", f"{item['id']} 缺少本轮逐问复核")
    for index in range(1, len(item["questions"]) + 1):
        if record["conclusions"].get(str(index)) != "review_pass":
            remedy = (
                "升级 Architect"
                if item["review_round"] == 2
                and record["conclusions"].get(str(index)) != "review_technical"
                else "改写或撤回对应问题并重新复核"
            )
            _fail("question_review_needed", f"{item['id']} 第 {index} 问未通过；{remedy}", question=index)
    if _receipt(root, record["path"]) != record.get("sha256"):
        _fail("question_review_invalid", f"{item['id']} 的复核回执已改变")


def _record_review(root, item, args):
    if _fixed(item) or item["state"] != "registered" or item["review"] is not None:
        _fail("question_review_invalid", f"{item['id']} 目前不能登记该轮复核")
    source = args.get("conclusions")
    if not isinstance(source, dict):
        _fail("question_review_invalid", "需要逐问的结论")
    result = {
        str(key): _CONCLUSIONS.get(value, value)
        for key, value in source.items()
        if isinstance(value, str)
    }
    slots = {str(i) for i in range(1, len(item["questions"]) + 1)}
    if (
        len(source) != len(slots)
        or set(result) != slots
        or not all(v in _CONCLUSIONS.values() for v in result.values())
    ):
        _fail("question_review_invalid", f"{item['id']} 的复核须逐问覆盖 {sorted(slots)}")
    path = args.get("review")
    item["review"] = {
        "round": item["review_round"],
        "path": path,
        "sha256": _receipt(root, path),
        "conclusions": result,
    }


def _list(data, args, now):
    state = args.get("state")
    if state is not None and state not in STATES:
        _fail("question_state_invalid", f"未知状态 {state!r}")
    minutes = args.get("wait_minutes", 30)
    if type(minutes) is not int or minutes < 0:
        _fail("question_time_invalid", "等候时限须为非负整数分钟")
    rows = sorted(
        (deepcopy(i) for i in data["items"] if state is None or i["state"] == state),
        key=lambda i: (_time(i["registered_at"]), i["id"]),
    )
    for item in rows:
        item["ghost"] = bool(
            item["state"] == "asked"
            and item["awaiting_result"]
            and (now - _time(item["last_asked_at"])).total_seconds() > minutes * 60
        )
    return {"items": rows}


def _new(data, args, stamp):
    terms = args.get("allowed_terms", [])
    sheet, digest, why_digest, trimmed = _checked(args.get("sheet"), terms)
    _duplicate(data, sheet, digest)
    blocking = args.get("blocking", False)
    if type(blocking) is not bool:
        _fail("question_sheet_invalid", "阻断标记必须为布尔值")
    number = 1 + max((int(i["id"][2:]) for i in data["items"]), default=0)
    if number > 9999:
        _fail("question_id_exhausted", "四位事项编号已经用完")
    item = {
        **sheet,
        "id": f"Q-{number:04}",
        "registered_at": stamp,
        "blocking": blocking,
        "allowed_terms": list(dict.fromkeys(terms)),
        "question_sha256": digest,
        "why_user_sha256": why_digest,
        "state": "registered",
        "review_round": 1,
        "review": None,
        "unanswered_count": 0,
        "conflict_count": 0,
        "last_asked_at": None,
        "awaiting_result": False,
        "last_result": None,
        "answers": {},
        "history": [],
        "raw_reply": None,
    }
    data["items"].append(item)
    return {
        "item": item,
        "review_sheet": _review_copy(item),
        "trimmed_why_user_keys": trimmed,
    }


def _shifted_why_user_keys(item, sheet):
    """Retained reasons whose position now describes a different question.

    A tail removal only trims keys; removing a question from the head or the
    middle shifts the retained keys, which ``revise`` echoes apart from
    ``trimmed_why_user_keys`` (design review R3 P3-28c).  Items written before
    the ``why_user`` field existed retain no reasons, so nothing can shift.
    """
    previous = item.get("questions")
    current = sheet["questions"]
    if "why_user" not in item:
        return []
    if not isinstance(previous, list):
        return []
    return [
        str(index)
        for index in range(1, min(len(previous), len(current)) + 1)
        if previous[index - 1] != current[index - 1]
    ]


def _revise(data, item, args):
    if item["state"] != "registered" or item["review_round"] >= 2:
        _fail("question_revision_limit", f"{item['id']} 已无法再次改写；需要时升级 Architect")
    added = args.get("allowed_terms", [])
    if not isinstance(added, (list, tuple)):
        _fail("question_sheet_invalid", "专名须以列表给出")
    sheet, digest, why_digest, trimmed = _checked(args.get("sheet"), item["allowed_terms"] + list(added))
    if (sheet["source"], sheet["shape"], sheet["refs"]) != (item["source"], item["shape"], item["refs"]):
        _fail("question_scope_changed", "改写只替换本事项的题面与专名；保留已登记的来源和引用")
    if item.get("review"):
        for key, result in item["review"]["conclusions"].items():
            if result == "review_technical" and item["questions"][int(key) - 1] in sheet["questions"]:
                _fail("question_review_needed", f"须撤掉第 {key} 问的技术取法")
    shifted = _shifted_why_user_keys(item, sheet)
    _duplicate(data, sheet, digest, item["id"])
    item.update(
        sheet,
        question_sha256=digest,
        why_user_sha256=why_digest,
        allowed_terms=list(dict.fromkeys(item["allowed_terms"] + list(added))),
        review_round=item["review_round"] + 1,
        review=None,
    )
    return {
        "item": item,
        "review_sheet": _review_copy(item),
        "trimmed_why_user_keys": trimmed,
        "why_user_shifted_keys": shifted,
    }


def _ask(root, data, args, stamp):
    ids = args.get("ids")
    if (
        not isinstance(ids, (list, tuple))
        or not ids
        or not all(isinstance(v, str) for v in ids)
        or len(set(ids)) != len(ids)
        or "allowed_terms" in args
    ):
        _fail("question_batch_invalid", "给出不重复的事项编号；提问使用已冻结的专名表")
    requested = args.get("user_requested", False)
    if type(requested) is not bool:
        _fail("question_batch_invalid", "主动重问须有明确的用户请求")
    questions, assignments, conflicts = [], [], []
    for qid in ids:
        item = _lookup(data, qid)
        if (
            item["state"] not in ("registered", "asked", "parked", "provisional")
            or item["awaiting_result"]
        ):
            _fail("question_state_invalid", f"{qid} 目前不能问出；先登记上次调用结果")
        if item["conflict_count"] >= 2:
            _fail("question_conflict_limit", f"{qid} 答复再次相抵，升级 Architect")
        if item["unanswered_count"] >= 2 and not requested:
            _fail("question_unanswered_limit", f"{qid} 已两次无应答；等待用户主动要求")
        _review_ready(root, item)
        for number, q in enumerate(item["questions"], 1):
            if str(number) not in item["answers"]:
                questions.append(deepcopy(q))
                assignments.append({"id": qid, "number": number})
        if item["last_result"] == "conflicting":
            conflicts.append(
                {
                    "id": qid,
                    "answers": deepcopy(item["history"][-1]["answers"]),
                    "explanation": "您选择的下一步与是否接受降级相抵，请重新确认两问。",
                }
            )
        item["ask_batch"] = list(ids)
        item["last_asked_at"] = stamp
        item["awaiting_result"] = True
        item["state"] = "asked"
    if not 1 <= len(questions) <= 3:
        _fail("question_batch_invalid", "本批提问合计须为一至三问")
    return {"questions": questions, "assignments": assignments, "conflicts": conflicts}


def _answers(item, args):
    results = args.get("answers")
    pending = {str(i) for i in range(1, len(item["questions"]) + 1) if str(i) not in item["answers"]}
    if (
        results is None
        and len(pending) == 1
        and isinstance(args.get("raw_reply"), str)
        and args["raw_reply"].strip()
    ):
        results = {next(iter(pending)): args["raw_reply"]}
    if (
        not isinstance(results, dict)
        or {str(i) for i in results} != pending
        or len(results) != len(pending)
    ):
        _fail("question_answers_invalid", "应逐问登记各自的选择、自填文字或无应答")
    answered, unanswered = {}, False
    for key, value in results.items():
        if value is None or isinstance(value, dict) and value.get("outcome") == "unanswered":
            unanswered = True
        elif isinstance(value, str) and value.strip():
            answered[str(key)] = value
        elif isinstance(value, dict) and any(
            isinstance(value.get(f), str) and value[f].strip() for f in ("selected", "free_text")
        ):
            answered[str(key)] = deepcopy(value)
        else:
            _fail("question_answers_invalid", f"第 {key} 问的选择或自填文字无效")
    return answered, unanswered


def _agrees_to_downgrade(question, answer, template, agreement_index):
    # Explicit free text conveys a reply, without selecting any of the predefined directions.
    selected = answer.get("selected") if isinstance(answer, dict) else answer
    labels = [option["label"] for option in question["options"]]
    if selected not in labels or labels.count(selected) != 1:
        if isinstance(answer, dict) and selected is not None and not answer.get("free_text"):
            _fail("question_answers_invalid", "选择须唯一对应实际问出的选项；自填答复请保留原文")
        return None
    official = [option["label"] for option in template["options"]]
    if selected in official:
        return selected == official[agreement_index]
    # If the original agreement label still exists in the sent choices, other
    # labels cannot acquire the same meaning merely by moving into its old slot.
    if official[agreement_index] in labels:
        return False
    if len(labels) == len(official):
        if labels[agreement_index] not in official:
            return labels.index(selected) == agreement_index
        if sum(label not in official for label in labels) == 1:
            return True
    return None


def _conflict(item, answers):
    if item["source"] != "fixed" or item["shape"] != "F-02":
        return False
    first, second = item["questions"]
    next_step, risk_choice = FIXED_SHAPES["F-02"]["questions"]
    # In F-02 only direction three accepts a degraded delivery; the first risk choice agrees.
    direction = _agrees_to_downgrade(first, answers.get("1"), next_step, 2)
    risk = _agrees_to_downgrade(second, answers.get("2"), risk_choice, 0)
    return direction is not None and risk is not None and direction != risk


def _provisional(item, args, stamp):
    if item["state"] not in ("registered", "asked", "parked") or not all(
        q["no_answer"] == PROCEED
        and q["declarations"]["reversible"] is True
        and q["declarations"]["in_scope"] is True
        for q in item["questions"]
    ):
        _fail("question_state_invalid", f"{item['id']} 目前没有按推荐暂行的授权")
    assumption = args.get("assumption")
    issues = validate_assumption_record(assumption)
    if issues:
        _fail("question_assumption_invalid", "暂行须有完整的五项记录", issues=issues)
    link = {"type": "assumption", "id": item["id"]}
    for field, prefix in (("decision", "DEC"), ("evidence", "EVD")):
        if field in args:
            if (
                link["type"] != "assumption"
                or not isinstance(args[field], str)
                or not re.fullmatch(prefix + r"-\d+", args[field])
            ):
                _fail("question_link_invalid", "提供一个有效的决定或证据编号")
            link = {"type": field, "id": args[field]}
    item.update(assumption=deepcopy(assumption), link=link, provisional_at=stamp, state="provisional")


def _record(root, item, args, stamp):
    result = args.get("result")
    if item["state"] in TERMINAL:
        _fail("question_state_invalid", f"{item['id']} 已处于终态")
    if result == "review":
        _record_review(root, item, args)
        return {"item": item}
    raw = args.get("raw_reply")
    if result in ("answered", "unanswered", "host_cannot_ask", "conflicting") and not isinstance(
        raw, str
    ):
        _fail("question_reply_missing", "须按原样提供宿主返回的原文")
    if (
        result in ("unanswered", "not_sent", "host_cannot_ask", "conflicting")
        and not item["awaiting_result"]
    ):
        _fail("question_state_invalid", "没有等待该次调用的结果")
    if result == "not_sent":
        item["state"] = "registered"
    elif result in ("answered", "conflicting"):
        answers, missing = _answers(item, args)
        proposed = {**item["answers"], **answers}
        if _conflict(item, proposed):
            result = "conflicting"
            item["state"] = "asked"
            item["answers"] = {}
            item["conflict_count"] += 1
        elif result == "conflicting":
            _fail("question_answers_invalid", "给出的答复没有构成该两问的相抵")
        else:
            item["answers"] = proposed
            if missing:
                result = "unanswered"
                item["unanswered_count"] += 1
            else:
                item["state"] = "answered"
    elif result in ("unanswered", "host_cannot_ask"):
        error = args.get("error")
        if error is not None and (not isinstance(error, str) or not error.strip()):
            _fail("question_host_error_invalid", "宿主错误须保留实际错误文字")
        last = item["history"][-1] if item["history"] else {}
        marker = any(
            re.search(r"(?<![A-Za-z0-9_])GOV_ASK_USER_HEADLESS(?![A-Za-z0-9_])", text)
            for text in (raw, error or "")
        )
        repeated = (
            error
            and error == last.get("error")
            and last.get("result") in ("unanswered", "host_cannot_ask")
        )
        if marker or repeated:
            result = "host_cannot_ask"
        elif result == "host_cannot_ask":
            _fail("question_host_error_invalid", "只有明确的宿主标记或连续两次相同错误才能认定无法提问")
        item["unanswered_count"] += 1
        if result == "host_cannot_ask" and any(q["no_answer"] == WAIT for q in item["questions"]):
            item["state"] = "parked"
    elif result == "provisional":
        _provisional(item, args, stamp)
    elif result == "ratified" and item.get("provisional_at") and isinstance(raw, str) and raw.strip():
        item["state"] = "ratified"
    elif result == "parked":
        item["state"] = "parked"
    elif result == "withdrawn":
        item["state"] = "withdrawn"
    else:
        _fail("question_state_invalid", f"当前状态不能登记 {result!r}")
    item.update(awaiting_result=False, last_result=result)
    if raw is not None:
        item["raw_reply"] = raw
    event = {"at": stamp, "result": result, "raw_reply": raw}
    for field in ("answers", "error"):
        if field in args:
            event[field] = deepcopy(args[field])
    if result == "conflicting":
        event["answers"] = proposed
    item["history"].append(event)
    return {"item": item}


def _apply(root, data, op, args, now):
    stamp = now.isoformat()
    if op == "list":
        return _list(data, args, now)
    if op == "new":
        return _new(data, args, stamp)
    if op == "ask":
        return _ask(root, data, args, stamp)
    if op == "record" and "records" in args:
        records = args["records"]
        if (
            not isinstance(records, list)
            or not 1 <= len(records) <= 3
            or not all(isinstance(row, dict) and isinstance(row.get("id"), str) for row in records)
        ):
            _fail("question_batch_invalid", "批次须含一至三份按事项注明的结果")
        ids = [row["id"] for row in records]
        if len(set(ids)) != len(ids) or not isinstance(args.get("raw_reply"), str):
            _fail("question_batch_invalid", "同一份宿主原文只按每个事项登记一次")
        items = []
        for row in records:
            item = _lookup(data, row["id"])
            if (
                not item["awaiting_result"]
                or set(item.get("ask_batch", [])) != set(ids)
                or row.get("result")
                not in ("answered", "unanswered", "host_cannot_ask", "not_sent", "conflicting")
            ):
                _fail("question_batch_invalid", f"{item['id']} 不属于本次待登记的宿主调用")
            items.append(_record(root, item, {**row, "raw_reply": args["raw_reply"]}, stamp)["item"])
        return {"items": items}
    item = _lookup(data, args.get("id"))
    if op == "revise":
        return _revise(data, item, args)
    if op == "record":
        return _record(root, item, args, stamp)
    _fail("question_action_invalid", f"未知操作 {op!r}")


def question_batch(project_root, operation, *, now=None, **arguments):
    """Return (exit code, machine result) for one domain operation; CLI parsing stays outside."""
    try:
        if operation == "check":
            review = review_registration(
                arguments.get("sheet"), arguments.get("allowed_terms", ())
            )
            if review["issues"] or review["disclosures"]:
                _refuse_review(review)
            return 0, {
                "issues": [],
                "disclosures": [],
                "trimmed_why_user_keys": review["trimmed_why_user_keys"],
            }
        root = Path(project_root).resolve()
        if not root.is_dir():
            _fail("question_root_invalid", f"项目目录不存在：{root}")
        path = root / ".governance" / "pending-questions.json"
        lock_dir = _TargetLock.path_for(path).parent
        if not lock_dir.resolve().is_relative_to(root):
            _fail("question_file_invalid", "清单锁目录指向项目之外")
        if not path.parent.resolve().is_relative_to(root):
            _fail("question_file_invalid", "治理目录指向项目之外")
        clock = now if now is not None else datetime.now(timezone.utc)
        if clock.utcoffset() is None:
            _fail("question_time_invalid", "操作时间须含时区")
        data = _load(path)
        result = _apply(root, data, operation, arguments, clock)
        if operation == "list":
            return 0, result
        # Check serializability before the native target lock can create its directory.
        _json(data)
        with _TargetLock(path):
            data = _load(path)
            result = _apply(root, data, operation, arguments, clock)
            _atomic_write_bytes(path, _json(data) + b"\n")
        return 0, result
    except _Refusal as exc:
        return 2, refused(str(exc), cause_key=exc.key, details=exc.details)
    except StoreError as exc:
        return 2, refused(
            exc.payload.get("detail", str(exc)),
            cause_key=exc.payload["code"],
            details=exc.payload,
            remedy="待当前写入者释放锁后重试。",
        )
    except (OSError, ValueError, TypeError, OverflowError) as exc:
        return 2, refused(
            str(exc),
            cause_key="question_storage_invalid",
            remedy="核对项目目录、清单和输入原件，恢复后再试。",
        )
