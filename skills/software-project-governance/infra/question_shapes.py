"""Fixed operator question shapes and pure validation for pending-questions/1."""

import copy
import re
import unicodedata


WAIT = "wait"
PROCEED = "proceed_by_recommendation"
CATEGORIES = {"what", "irreversible", "risk", "authorization"}


def _question(
    category,
    header,
    prompt,
    choices,
    recommended=None,
    reason=None,
    *,
    no_answer=WAIT,
    reversible=False,
    in_scope="not_applicable",
):
    return {
        "category": category,
        "header": header,
        "question": prompt,
        "options": [
            {"label": label, "description": f"得到：{gain}；失去：{loss}"}
            for label, gain, loss in choices
        ],
        "no_answer": no_answer,
        "recommended": recommended,
        "recommendation_reason": reason,
        "declarations": {"reversible": reversible, "in_scope": in_scope},
    }


FIXED_SHAPES = {
    "F-01": {
        "name": "交付物审查确认",
        "questions": [
            _question(
                "what",
                "交付确认",
                "这次交付能不能按现状收下？",
                [
                    ("按现状收下", "继续本地提交", "这一版不再改，要改另起一轮"),
                    ("修改后再看", "按您的意见修改", "推迟本地提交"),
                    ("拒绝并回滚", "撤销这次交付", "放弃本次成果"),
                ],
                "按现状收下",
                no_answer=PROCEED,
                reversible=True,
                in_scope=True,
            )
        ],
    },
    "F-02": {
        "name": "复审未通过的升级出口",
        "questions": [
            _question(
                "what",
                "下一步",
                "这项工作经多轮复审仍未通过，下一步怎么走？",
                [
                    ("您介入定方向", "按您的判断改", "要占您的时间"),
                    ("拆小后重做并重新送审", "不需要您投入", "多花时间"),
                    (
                        "按降级收下、不再返工",
                        "省下返工时间",
                        "这次改动没有独立审查通过的记录；与第二问的「接受降级」同选才作数",
                    ),
                    ("撤回这项工作", "不再投入", "这项成果没有"),
                ],
                reason="推荐项按最后一轮未解决阻断的性质定：指向需求或范围的选您介入定方向，指向实现复杂度的选拆小后重做并重新送审；由协调者按审查回执填",
            ),
            _question(
                "risk",
                "收不收下",
                "审查没有通过，要不要照样收下这次改动？",
                [
                    (
                        "接受降级",
                        "省下返工时间",
                        "这次改动没有独立审查通过的记录；与第一问的「按降级收下、不再返工」同选才作数",
                    ),
                    ("不接受", "这次改动保留返工后通过审查的机会", "要再花时间"),
                ],
                "不接受",
            ),
        ],
    },
    "F-03": {
        "name": "静止点的下一步确认",
        "questions": [
            _question(
                "authorization",
                "接下来",
                "下一步做哪一件，还是先暂停？",
                [
                    ("按建议继续", "按已说明的下一步推进", "其他候选这次不做"),
                    ("先暂停", "留出决定的时间", "工作稍后继续"),
                    ("换次会话继续", "保留进度并交接", "下次需要恢复上下文"),
                ],
                "按建议继续",
                reversible=True,
                in_scope=False,
            )
        ],
    },
    "F-04": {
        "name": "范围裁决",
        "questions": [
            _question(
                "what",
                "范围选择",
                "原定投入已经用完，接下来怎样安排？",
                [
                    ("缩小范围", "先交最需要的部分", "其余延后"),
                    ("增加投入", "保留完整交付", "需要额外投入"),
                    ("继续推进", "保留原目标", "仍需等待收敛"),
                    ("终止", "停止后续投入", "原目标无法交付"),
                ],
                reason="需结合剩余工作、投入、风险和已交成果给出建议。",
            )
        ],
    },
    "F-05": {
        "name": "版本升级选择",
        "questions": [
            _question(
                "what",
                "选择版本",
                "保留项目版本，还是升级到安装版本？",
                [
                    ("升级", "采用新版本并更新项目中的安装内容", "如需恢复要重新安装旧版本"),
                    ("保持现状", "保留现有安装", "暂时用不到新版本能力"),
                ],
                reason="本次工作依赖安装版本时推荐升级。",
                reversible=True,
                in_scope=False,
            )
        ],
    },
    "F-06": {
        "name": "发布确认",
        "questions": [
            _question(
                "irreversible",
                "发布确认",
                "发布计划已就绪，现在发布吗？",
                [
                    ("现在发布", "用户可以取得本版", "对外发布后无法收回已经取得的副本"),
                    ("暂缓发布", "保留调整时间", "用户暂不能取得本版"),
                ],
                reason="发布审查通过后推荐发布。",
            )
        ],
    },
    "F-07": {
        "name": "风险与审计发现的处置",
        "questions": [
            _question(
                "risk",
                "风险处置",
                "这条风险要接受、延期，还是先修？",
                [
                    ("先修复", "降低风险", "需要修复时间"),
                    ("延期", "保留后续处置时间", "风险暂时存在"),
                    ("接受", "允许按现状推进", "承担已说明的后果"),
                ],
                reason="仅有人提议接受或延期时才需裁决，建议应结合实际风险。",
            )
        ],
    },
    "F-08": {
        "name": "切换交付目标",
        "questions": [
            _question(
                "what",
                "切换目标",
                "原目标还没有完成，要换成本次说明的新目标吗？",
                [
                    ("切换目标", "按新目标交付", "原目标暂缓"),
                    ("保持目标", "按原范围验收", "新目标暂不启动"),
                ],
                reason="需结合已授权范围和切换的实际成本给出建议。",
                reversible=False,
                in_scope=False,
            )
        ],
    },
}


def build_sheet(shape, display_name="", refs=None):
    """Make an independent editable draft; identifying information stays in refs."""
    questions = copy.deepcopy(FIXED_SHAPES[shape]["questions"])
    if shape == "F-02" and display_name.strip():
        questions[0]["question"] = f"「{display_name}」经多轮复审仍未通过，下一步怎么走？"
    return {
        "shape": shape,
        "source": "fixed",
        "questions": questions,
        "refs": copy.deepcopy(refs) if refs is not None else {},
    }


_LEDGER = (
    r"(?<![A-Za-z0-9_-])[A-Z][A-Z0-9]{1,14}-\d{1,5}(?![A-Za-z0-9])|"
    r"(?<![A-Za-z0-9])(?:J-[A-Z0-9]+-\d+|[HNTQ]-\d+|C\d+|CR\d+-\d+|R\d+|S\d{1,2}[a-z]?)(?![A-Za-z0-9])"
)
# File and path spans must be considered whole before applying term permissions.
_FILE_OR_PATH = re.compile(
    r"(?:[A-Za-z]:)?[/\\]?[\w.-]+(?:[/\\][\w.-]+)+|"
    r"(?:[A-Za-z]:)?[/\\]?[\w.-]+\.(?:py|md|json|ts|js|toml|ya?ml|txt|lock|ini|cfg)"
    r"(?![A-Za-z0-9])(?:\.[\w-]+)*"
)
_FORBIDDEN = re.compile(
    _LEDGER + r"|(?:补遗|勘误)\s*\d+|"
    r"`|--[\w-]+|(?<![A-Za-z0-9])[a-z][a-z0-9]*(?:-[a-z][a-z0-9]*)+|"
    r"重钉|钉住|勘误|装配稿|受理件|工作树|集成分支|串行|止损|开工前核对|红绿|先红后绿|哈希"
)
_VERSION = re.compile(r"(?<![\w.-])\d+\.\d+\.\d+(?:-[\w.]+)?", re.ASCII)


def _normal(text):
    text = "".join(ch for ch in unicodedata.normalize("NFKC", text) if unicodedata.category(ch) != "Cf")
    return re.sub(r"\*+|__([^_]+)__|~~([^~]+)~~", lambda m: m[1] or m[2] or "", text)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _approved_spans(surface, terms):
    spans = [match.span() for match in _VERSION.finditer(surface)]
    for term in terms:
        left = r"(?<![A-Za-z0-9_-])" if re.match(r"[A-Za-z0-9_-]", term[0]) else ""
        right = r"(?![A-Za-z0-9_-])" if re.match(r"[A-Za-z0-9_-]", term[-1]) else ""
        spans.extend(m.span() for m in re.finditer(left + re.escape(term) + right, surface))
    return spans


def _covers_file(surface, start, end, approved):
    for left, right in approved:
        if left <= start and right >= end:
            return True
        a, b = max(left, start), min(right, end)
        if a >= b:
            continue
        # Unicode file patterns also capture prose touching a filename (e.g. 请读税单.md文件).
        # Only one complete approved name may account for the file or path itself.
        adjacent = surface[start:a] + surface[b:end]
        if all(
            unicodedata.category(c) == "Lo" and unicodedata.east_asian_width(c) in ("W", "F")
            for c in adjacent
        ) and _FILE_OR_PATH.fullmatch(surface[a:b]):
            return True
    return False


def _visible_issue(text, terms):
    if not _text(text):
        return "需要填写"
    surface = _normal(text)
    approved = _approved_spans(surface, terms)
    for match in _FILE_OR_PATH.finditer(surface):
        token = match[0].rstrip(".")
        if not _covers_file(surface, match.start(), match.start() + len(token), approved):
            return f"含内部标记 {token}"
    for match in _FORBIDDEN.finditer(surface):
        if not any(left <= match.start() and match.end() <= right for left, right in approved):
            return f"含内部标记 {match[0]}"
    return None


def _shape_matches(shape, questions):
    expected = FIXED_SHAPES[shape]["questions"]
    if len(questions) != len(expected):
        return False
    for actual, template in zip(questions, expected):
        category, action = actual.get("category"), actual.get("no_answer")
        if shape == "F-03":
            declarations = actual.get("declarations")
            if not isinstance(declarations, dict):
                return False
            authorized = declarations.get("in_scope") is True
            reversible = declarations.get("reversible") is True
            if not authorized:
                return category == "authorization" and action == WAIT
            return category == "what" and action == (PROCEED if reversible else WAIT)
        if shape == "F-08":
            return category == "what" and action in (WAIT, PROCEED)
        if (category, action) != (template["category"], template["no_answer"]):
            return False
    return True


def check_sheet(sheet, allowed_terms=()):
    """Return actionable issues in question order, without I/O or mutation."""
    if not isinstance(sheet, dict):
        return ["提问单必须是对象"]
    if not isinstance(allowed_terms, (tuple, list)) or not all(_text(t) for t in allowed_terms):
        return ["专名表必须为非空字符串列表"]
    terms = sorted({_normal(t) for t in allowed_terms if _normal(t)}, key=len, reverse=True)
    source, shape, questions = sheet.get("source"), sheet.get("shape"), sheet.get("questions")
    if source not in ("fixed", "navigation", "ad_hoc") or not isinstance(sheet.get("refs"), dict):
        return ["须注明来源与 refs 对象"]
    if (
        not isinstance(questions, list)
        or not 1 <= len(questions) <= 3
        or not all(isinstance(q, dict) for q in questions)
    ):
        return ["提问单须包含一至三问"]
    issues = []
    if source == "fixed" or source == "navigation" and shape == "F-03":
        if (
            not isinstance(shape, str)
            or shape not in FIXED_SHAPES
            or not _shape_matches(shape, questions)
        ):
            issues.append("固定形状的编号、类别、问数或不答处置不符")
    for n, q in enumerate(questions, 1):
        category, action, dec = q.get("category"), q.get("no_answer"), q.get("declarations")
        errors = []
        if not isinstance(category, str) or category not in CATEGORIES or action not in (WAIT, PROCEED):
            errors.append("类别或不答处置不合法")
        if (
            not isinstance(dec, dict)
            or type(dec.get("reversible")) is not bool
            or not (
                type(dec.get("in_scope")) is bool
                or (
                    dec.get("in_scope") == "not_applicable"
                    and source == "fixed"
                    and shape in ("F-02", "F-04", "F-06", "F-07")
                    and action == WAIT
                    and not dec["reversible"]
                )
            )
        ):
            errors.append("可逆性、授权范围声明不完整")
        if action == PROCEED and (
            category not in ("what", "authorization")
            or not isinstance(dec, dict)
            or dec.get("reversible") is not True
            or dec.get("in_scope") is not True
        ):
            errors.append("暂行只用于可逆且已授权的选择")
        surface = [("问题", q.get("question")), ("标题", q.get("header"))]
        options = q.get("options")
        open_facts = (
            q.get("open") is True
            and q.get("gain") == q.get("loss") == "不适用"
            and q.get("recommended") is None
        )
        if not isinstance(options, list) or not (options or open_facts):
            errors.append("选择题要有选项，开放事实题须写明得失不适用")
            options = []
        labels = []
        for option in options:
            if not isinstance(option, dict):
                errors.append("选项必须包含标签与说明")
                continue
            label, description = option.get("label"), option.get("description")
            labels.append(label)
            surface += [("标签", label), ("说明", description)]
            has_fields = all(_text(q.get(field)) for field in ("gain", "loss"))
            if not has_fields and (
                not _text(description)
                or not re.search(r"得到\s*[:：]\s*[^；;\s].*?[；;]\s*失去\s*[:：]\s*\S", description)
            ):
                errors.append("选项说明须写明得到和失去什么")
        recommended = q.get("recommended")
        if recommended is not None and (not _text(recommended) or recommended not in labels):
            errors.append("推荐项须指向现有选项")
        if recommended is None and not open_facts and not _text(q.get("recommendation_reason")):
            errors.append("缺少推荐项或不给出推荐的原因")
        for field, text in surface:
            issue = _visible_issue(text, terms)
            if issue:
                errors.append(f"{field}{issue}")
        issues.extend(f"第 {n} 问：{e}" for e in errors)
    return issues
