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
    GUARANTEE,
    GUARANTEE_NOTE,
    PROCEED,
    RETIRED_SHAPE_NOTICE,
    RETIRED_SHAPE_REFUSAL,
    WAIT,
    answer_option_issue,
    check_sheet,
    review_receipt_issues,
    review_registration,
    shape_is_retired,
    trim_why_user,
)


SCHEMA = "pending-questions/1"
STATES = ("registered", "asked", "answered", "provisional", "parked", "withdrawn", "ratified")
TERMINAL = ("answered", "withdrawn", "ratified")
_SHEET_FIELDS = ("source", "shape", "questions", "refs", "why_user")
_CONCLUSIONS = {"通过": "review_pass", "属技术取法": "review_technical", "需修改": "review_needs_change"}


class _Refusal(ValueError):
    def __init__(self, key, message, *, remedy=None, **details):
        super().__init__(message)
        self.key = key
        self.remedy = remedy
        self.details = details


def _fail(key, message, *, remedy=None, **details):
    raise _Refusal(key, message, remedy=remedy, **details)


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


def _persisted(data):
    """Return the register without read-side derived markers.

    ``_load`` marks stored items whose fixed shape was deleted (FIX-690 K4R /
    K-07). The marker is display-only and must never be written back.
    """
    clean = deepcopy(data)
    for entry in clean["items"]:
        entry.pop("shape_retired", None)
        entry.pop("shape_notice", None)
    return clean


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
                or type(entry["unanswered_count"]) is not int
                or entry["unanswered_count"] < 0
                # K-09 (FIX-690 K4): every item carries ``conflict_count`` —
                # legacy items read back verbatim, new items are written with
                # 0 (see the registration payload below). No behaviour reads
                # it; it exists only for the 0.103.3 reader's shape check.
                or not isinstance(entry["allowed_terms"], list)
                or not isinstance(entry["history"], list)
                or not isinstance(entry["answers"], dict)
                or check_sheet(
                    _sheet(entry), entry["allowed_terms"], allow_retired_shape=True
                )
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
            if review is not None and review_receipt_issues(review, len(entry["questions"])):
                raise ValueError("复核回执缺少逐问的两项依据或格式无效")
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
        # FIX-690 K4R / K-07; K4R review N-6: strictly derived. Drop any stale
        # keys first so a stray marker can never mark a current shape retired;
        # ``_persisted`` strips the pair before writing.
        entry.pop("shape_retired", None)
        entry.pop("shape_notice", None)
        if shape_is_retired(_sheet(entry)):
            entry["shape_retired"] = True
            entry["shape_notice"] = RETIRED_SHAPE_NOTICE
        seen.add(qid)
    return data


def _lookup(data, qid):
    for item in data["items"]:
        if item["id"] == qid:
            return item
    _fail("question_unknown", f"没有登记事项 {qid!r}")


def _refuse_retired_shape(item):
    """Refuse new answers, revisions and asks for a stored retired shape."""
    if not item.get("shape_retired"):
        return
    message = RETIRED_SHAPE_REFUSAL
    if item["state"] not in TERMINAL:
        # K4R review N-4: a terminal item cannot be withdrawn, so the notice
        # must not offer that way out.
        message += "；这条旧事项可用撤回（带原因）结束"
    _fail("question_state_invalid", message)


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
        "trimmed_why_user_keys": review["trimmed_why_user_keys"],
        "guarantee": review.get("guarantee", GUARANTEE),
        "guarantee_note": review.get("guarantee_note", GUARANTEE_NOTE),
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
        or root is None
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


def _record_review(root, item, args):
    """Record an evidence-bearing design-review receipt (FIX-702).

    Per-question review is still not a prerequisite for asking (DEC-640);
    a receipt is only recorded when it carries the two bases for every
    question.  Calls without ``bases`` keep the existing named cancellation
    error, so the old cancelled path never lands in the ledger.
    """
    if item["state"] != "registered" or item["review"] is not None:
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
    bases = args.get("bases")
    issues = review_receipt_issues({"bases": bases}, len(item["questions"]))
    if issues:
        _fail("question_review_invalid", "复核回执缺少逐问的两项依据", issues=issues)
    path = args.get("review")
    item["review"] = {
        "round": item["review_round"],
        "path": path,
        "sha256": _receipt(root, path),
        "conclusions": result,
        "bases": {str(key): deepcopy(value) for key, value in bases.items()},
    }
    return {"item": item}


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
        # K-09: a transitional compatibility field for the 0.103.3 reader,
        # which still requires it; nothing in this version reads it. Drop it
        # once rolling back to 0.103.3 is no longer supported.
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
        "guarantee": GUARANTEE,
        "guarantee_note": GUARANTEE_NOTE,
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
    _refuse_retired_shape(item)
    if item["state"] != "registered":
        _fail("question_revision_limit",
              f"{item['id']} 已无法改写；只有状态为已登记的事项可改写")
    added = args.get("allowed_terms", [])
    if not isinstance(added, (list, tuple)):
        _fail("question_sheet_invalid", "专名须以列表给出")
    sheet, digest, why_digest, trimmed = _checked(args.get("sheet"), item["allowed_terms"] + list(added))
    if (sheet["source"], sheet["shape"], sheet["refs"]) != (item["source"], item["shape"], item["refs"]):
        _fail("question_scope_changed", "改写只替换本事项的题面与专名；保留已登记的来源和引用")
    shifted = _shifted_why_user_keys(item, sheet)
    _duplicate(data, sheet, digest, item["id"])
    item.update(
        sheet,
        question_sha256=digest,
        why_user_sha256=why_digest,
        allowed_terms=list(dict.fromkeys(item["allowed_terms"] + list(added))),
        review=None,
    )
    return {
        "item": item,
        "review_sheet": _review_copy(item),
        "trimmed_why_user_keys": trimmed,
        "why_user_shifted_keys": shifted,
        "guarantee": GUARANTEE,
        "guarantee_note": GUARANTEE_NOTE,
    }


def _ask(data, args, stamp):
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
    questions, assignments = [], []
    for qid in ids:
        item = _lookup(data, qid)
        _refuse_retired_shape(item)
        if (
            item["state"] not in ("registered", "asked", "parked", "provisional")
            or item["awaiting_result"]
        ):
            _fail("question_state_invalid", f"{qid} 目前不能问出；先登记上次调用结果")
        if item["unanswered_count"] >= 2 and not requested:
            _fail("question_unanswered_limit", f"{qid} 已两次无应答；等待用户主动要求")
        for number, q in enumerate(item["questions"], 1):
            if str(number) not in item["answers"]:
                questions.append(deepcopy(q))
                assignments.append({"id": qid, "number": number})
        item["ask_batch"] = list(ids)
        item["last_asked_at"] = stamp
        item["awaiting_result"] = True
        item["state"] = "asked"
    if not 1 <= len(questions) <= 3:
        _fail("question_batch_invalid", "本批提问合计须为一至三问")
    return {"questions": questions, "assignments": assignments}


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
            continue
        if isinstance(value, str) and value.strip():
            recorded = value
        elif isinstance(value, dict) and any(
            isinstance(value.get(f), str) and value[f].strip() for f in ("selected", "free_text")
        ):
            recorded = deepcopy(value)
        else:
            _fail("question_answers_invalid", f"第 {key} 问的选择或自填文字无效")
        # FIX-714: check the selected label against the frozen options of the
        # actual question, not only inside the deleted F-02 conflict matcher.
        question = item["questions"][int(str(key)) - 1]
        issue = answer_option_issue(key, question, value)
        if issue:
            _fail(
                "question_answers_invalid",
                issue,
                remedy="从登记时送出的选项里重新选择标签；自填答复改用 free_text 或保留原文。",
            )
        answered[str(key)] = recorded
    return answered, unanswered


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


def _record(item, args, stamp, root=None):
    result = args.get("result")
    if item["state"] in TERMINAL:
        _fail("question_state_invalid", f"{item['id']} 已处于终态")
    if result == "review":
        if "bases" not in args:
            _fail("question_review_cancelled", "逐问复核已取消（DEC-640）；请直接 ask")
        return _record_review(root, item, args)
    if result == "answered":
        # FIX-690 K4R / K-07: a retired shape is history; its answers cannot
        # be recorded anymore, but it can still be read and withdrawn.
        _refuse_retired_shape(item)
    raw = args.get("raw_reply")
    if result in ("answered", "unanswered", "host_cannot_ask") and not isinstance(
        raw, str
    ):
        _fail("question_reply_missing", "须按原样提供宿主返回的原文")
    if (
        result in ("unanswered", "not_sent", "host_cannot_ask")
        and not item["awaiting_result"]
    ):
        _fail("question_state_invalid", "没有等待该次调用的结果")
    if result == "not_sent":
        item["state"] = "registered"
    elif result == "answered":
        answers, missing = _answers(item, args)
        item["answers"] = {**item["answers"], **answers}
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
    item["history"].append(event)
    return {"item": item}


def _apply(data, op, args, now, root=None):
    stamp = now.isoformat()
    if op == "list":
        return _list(data, args, now)
    if op == "new":
        return _new(data, args, stamp)
    if op == "ask":
        return _ask(data, args, stamp)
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
                not in ("answered", "unanswered", "host_cannot_ask", "not_sent")
            ):
                _fail("question_batch_invalid", f"{item['id']} 不属于本次待登记的宿主调用")
            items.append(_record(item, {**row, "raw_reply": args["raw_reply"]}, stamp, root)["item"])
        return {"items": items}
    item = _lookup(data, args.get("id"))
    if op == "revise":
        return _revise(data, item, args)
    if op == "record":
        return _record(item, args, stamp, root)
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
                "guarantee": review.get("guarantee", GUARANTEE),
                "guarantee_note": review.get("guarantee_note", GUARANTEE_NOTE),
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
        result = _apply(data, operation, arguments, clock, root)
        if operation == "list":
            return 0, result
        # Check serializability before the native target lock can create its directory.
        _json(_persisted(data))
        with _TargetLock(path):
            data = _load(path)
            result = _apply(data, operation, arguments, clock, root)
            _atomic_write_bytes(path, _json(_persisted(data)) + b"\n")
        return 0, result
    except _Refusal as exc:
        return 2, refused(
            str(exc), cause_key=exc.key, details=exc.details, remedy=exc.remedy
        )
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
