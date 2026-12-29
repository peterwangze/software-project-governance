"""Fixed operator question shapes and pure validation for pending-questions/1.

FIX-701 / R7 guarantee boundary: the checks in this module verify structure,
required fields and membership in closed word lists.  They do not decide
whether a question is semantically "only the user can decide"; every result
therefore carries ``guarantee="self_only"`` and an explicit note instead of
claiming machine judgement.  Paraphrases recorded in the REL-115 replay are
normalized to their canonical term before those closed-list scans.
"""

import copy
import re
import unicodedata


WAIT = "wait"
PROCEED = "proceed_by_recommendation"
CATEGORIES = {"what", "irreversible", "risk", "authorization"}

# FIX-701 / REL-115 replay A (REVIEW-AUDIT-175-R7): the closed term table is
# only a wording check.  "Only the user can decide" remains the registrant's
# own judgement plus independent review; the machine can check structure,
# required fields and vocabulary membership, not that semantic property.
# Every check output and the version docs must say so instead of implying
# the machine has decided it.
GUARANTEE = "self_only"
GUARANTEE_NOTE = (
    "「只有用户能裁决」是登记者的自述判断，没有机器保障："
    "机检只核对结构、字段形状与封闭词表，不能判断这一问在语义上是否真的只有用户能裁决；"
    "术语表是封闭词表，换一种说法仍可能绕过。"
)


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
    # F-03 is generated only when the next step truly needs new authorization.
    # An already-authorized step must not be wrapped in this shape.
    "F-03": {
        "name": "需要新授权的下一步",
        "questions": [
            _question(
                "authorization",
                "授权确认",
                "下一步需要您另行授权，您选哪一项，还是先暂停？",
                [
                    ("授权并继续", "按已说明的范围授权这一步并继续", "授权范围内不再回来问"),
                    ("先暂停", "留出决定的时间", "工作稍后继续"),
                    ("换次会话继续", "保留进度并交接", "下次需要恢复上下文"),
                ],
                "授权并继续",
                "推荐项按当前候选定；理由写明这次授权的范围与后果。",
                no_answer=WAIT,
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

# FIX-690 K4R / K-07: the fixed-shape table constrains new writes only. Stored
# items may still carry a shape deleted from the live table; the register
# reader accepts them and marks them as retired, while new writes stay strict.
RETIRED_SHAPE_NOTICE = "该提问形状已取消"
RETIRED_SHAPE_REFUSAL = (
    "该提问形状已取消：到限不再停下问用户，改为自动换做法并披露；"
    "仍需要用户裁决的，请按现行固定形状重新登记"
)


def shape_is_retired(sheet):
    """A shape the live fixed-shape table no longer defines.

    FIX-690 K4R / K-07; K4R review N-5: the register reader and the new-write
    check share this single predicate. New sheets of any source carrying such
    a shape are refused; stored items carrying it stay readable.
    """
    shape = sheet.get("shape")
    return isinstance(shape, str) and bool(shape.strip()) and shape not in FIXED_SHAPES


def build_sheet(shape, refs=None, why_user=None):
    """Make an independent editable draft; identifying information stays in refs.

    FIX-708 R3: fixed shapes no longer carry a preset ``why_user``. The caller
    must supply the per-question reason (or fill it in the draft) so the same
    machine rules apply to fixed and ad-hoc sheets (design §4.3).

    KI1 item 6: the deleted F-02 escalation shape was the only user of the
    ``display_name`` argument; it had no behavior left and was removed
    together with its callers.
    """
    questions = copy.deepcopy(FIXED_SHAPES[shape]["questions"])
    sheet = {
        "shape": shape,
        "source": "fixed",
        "questions": questions,
        "refs": copy.deepcopy(refs) if refs is not None else {},
    }
    if why_user is not None:
        sheet["why_user"] = copy.deepcopy(why_user)
    return sheet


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

# Internal vocabulary: words a non-technical project owner cannot judge without
# knowing the system's internals or output implementation. Every entry quotes
# the registry export of 2026-12-16 (Q-0039..Q-0043) so the list stays
# traceable. The two words whose recommendation-reason origin was mis-cited in
# design v4 are cited from the question line only (review R3 P3-26).
# Maintenance: edit this tuple and its comments under code review; the list is
# not persisted and old items are not migrated.
INTERNAL_TERMS = (
    "追加式事件日志",  # Q-0039 第 1 问 :10「带完整内容的追加式事件日志」；Q-0042 第 1 问 :47
    "只读检索索引",  # Q-0040 第 1 问 :32；Q-0042 第 1 问 :47；Q-0042 第 2 问 :55
    "结构化数据",  # Q-0043 第 1 问 :71「给脚本读的结构化数据」
    "落盘瘦身",  # Q-0042 第 2 问 :55「落盘瘦身（把大段正文挪出账本、减少重复回执）」
    "正文外置",  # Q-0042 第 3 问 :62「把大段正文挪出热账本（下称正文外置）」
    "外置正文",  # Q-0039 第 2 问 :17「挪出账本的大段正文（外置正文）」
    "回执收敛",  # Q-0042 第 3 问 :62「减少重复回执（下称回执收敛）」
    "锁类回执",  # Q-0042 第 3 问 :66「锁类回执与「没有发现问题」记录继续堆积」
    "逐次落盘",  # Q-0042 第 3 问 :62「两类低后果的机器记录不再逐次落盘」
    "精简参数",  # Q-0043 第 1 问 :71「只加一个可选的精简参数」
    "状态输出",  # Q-0042 第 2 问 :55「更紧凑的状态输出」；Q-0043 第 1 问 header :69
    "机器记录",  # Q-0042 第 3 问 :62「两类低后果的机器记录不再逐次落盘」
    "热账本",  # Q-0039 第 3 问 :24「还没进入索引的热账本记录条数」；Q-0042 第 3 问 :62
    "并存期",  # Q-0039 第 1 问 :10「文本账本在新旧版本并存期间照常完整写入」；Q-0042 第 1 问 :47
    "封存",  # Q-0042 第 3 问 :62「归档或封存，不销毁」
    "落盘",  # Q-0039 第 1 问 :10「落盘的份数由 2 份升到 3 份」；Q-0042 第 1 问 :47
)
_INTERNAL_TERMS = tuple(sorted(INTERNAL_TERMS, key=len, reverse=True))

# Rule 4 vocabulary: words that decide technical choices. Sources: M5.3
# 「技术判断不是关键决策」(behavior-protocol.md :368) for the category words,
# design v4 §3.2 (P2-2) for the closed list, design v3 §3.2.2 / v4 §3.2 for the
# expanded acceptance words (DEC-592 (4) and DEC-599 (3) rule which technical
# details move out and keep user-perceivable quality goals product-level), and
# the registry questions quoted below. Scope: rule 4 scans only
# question, header and why_user.consequence (review R0 ruling on the §3.4
# table). Option labels and descriptions are NOT scanned by rule 4 (DEC-599
# (3)); only the internal-term table applies to them.
# FIX-702 evaluation (kept as the closed decision, not expanded): scanning
# option labels/descriptions with this closed list would still be bypassed by
# rewordings (the REL-115 replay counterexample keeps its architecture
# comparison in paraphrased options) and would reject legitimate quality
# wording; the per-question receipt basis (review_receipt_issues / bases)
# requires the reviewer to classify what the question decides after terms are
# stripped, so hidden option comparisons are caught there instead.  Decided
# against expanding the scan surface; DEC-599 (3) remains in force.
# Maintenance: add a word only with its source and a regression case; keep out
# generic computing nouns (排序, 命名, 框架, 接口, 数据库, 默认值) and
# user-perceivable quality goals (性能, 准确率) that misfire on ordinary
# consequence sentences ("导出清单按时间排序", "对外接口不兼容", "默认输出会变短");
# edit under code review; the list is not persisted and old items are not
# migrated.
_TECH_CHOICE = tuple(
    sorted(
        (
            "技术选型",  # M5.3 :368「技术栈与库的选型」
            "技术路线",  # Q-0042 第 1 问 header :45
            "技术栈",  # M5.3 :368「技术栈与库的选型」
            "实现路径",  # M5.3 :368「实现路径」
            "实现方式",  # M5.3 :368「实现路径」的同义泛化
            "实现方案",  # 同上
            "接口设计",  # M5.3 :368「接口与数据结构设计」
            "数据结构",  # M5.3 :368「接口与数据结构设计」
            "验收命令",  # DEC-592 (4) 验收技术细节由执行者推导；DEC-599 (3)
            "预期输出",  # DEC-592 (4)；DEC-599 (3)
            "质量阈值",  # DEC-599 (3) 加回；裸词是内部用语，用户语言的产品问题不会命中
            "工程阈值",  # DEC-599 (3) 非用户可察觉的工程阈值由工作流自定
            "测试阈值",  # 设计 v3 3.2.2（v4 3.2 沿用）工程阈值的展开
            "验收脚本",  # 设计 v3 3.2.2（v4 3.2 沿用）验收技术细节的展开
            "表结构",  # Q-0042 第 1 问选项说明 :50「字段位置由表结构定死」
            "字段设计",  # M5.3 :368「接口与数据结构设计」的展开
            "参数默认值",  # M5.3 :368「参数默认值」
            "精简参数",  # Q-0043 第 1 问 :71
            "结构化数据",  # Q-0043 第 1 问 :71
            "状态输出",  # Q-0042 第 2 问 :55；Q-0043 第 1 问 header :69
            "启动说明",  # Q-0043 第 1 问 :71
            "模块划分",  # M5.3 :368「模块拆分」的同义写法
            "模块拆分",  # M5.3 :368「模块拆分」
            "存储方案",  # M5.3 :368 技术判断类别的展开（存储实现）
            "数据库选型",  # M5.3 :368「技术栈与库的选型」的展开
            "代码实现",  # M5.3 :368「实现路径」的展开
            "代码风格",  # M5.3 :368「命名与风格」
            "命名风格",  # M5.3 :368「命名与风格」
            "命令行参数",  # M5.3 :368「参数默认值」的展开（CLI 面）
        ),
        key=len,
        reverse=True,
    )
)

# A bare "which one do you pick" is not a consequence sentence. Deliberately
# no single-character 选/决定 patterns: normal consequence statements such as
# "选「按现状收下」" must not be mistaken for choice requests.
_CHOICE_REQUEST = re.compile(
    r"请您(?:选择|选|决定|定夺)|请(?:您)?选择|请(?:您)?决定|"
    r"由您(?:选择|决定)|看您(?:决定|选择)|"
    r"两种(?:做法|方案)都能|都能达到目的|请定夺|您选哪个|选一个|二选一"
)

# Rule 3 reads only the recommended option's label, never a sentence inside
# its description that merely describes the facts ("不改" in "第一步基本不改
# 写入路径" must not downgrade a technical-choice question). Every entry is
# quoted verbatim from design v4 §3.2 rule 3's label list (P2-8 / P3-21).
# Maintenance: a new synonym only widens the disclose-only downgrade, never a
# refusal; add it with a regression case; the list is not persisted.
_STATUS_QUO_LABEL = (
    "继续现状",  # design §3.2 rule 3 词表
    "维持",  # 同上
    "保持",  # 同上
    "沿用",  # 同上
    "照旧",  # 同上
    "原样",  # 同上
    "不动",  # 同上
    "不改",  # 同上
    "不变",  # 同上
    "暂不",  # 同上
    "暂缓",  # 同上
)
# Rule 3's gain-side new-consequence markers. Every alternative is quoted from
# design v4 §3.2 rule 3's 补充口径 list. Maintenance: a word belongs here only
# when it turns the gain side into a new user-visible consequence; prefer
# concrete user-visible wording over generic intensifiers. 「有最小」 is a weak
# legacy marker kept because the design list carries it and a regression uses
# it; do not add more of that kind. The pattern is not persisted.
_NEW_GAIN = re.compile(
    "少读|节省|腾出|缩短|更短|更快|更少|更多|新增|提供|获得|看到|提前|推迟|不再|"
    "失去|删除|不可恢复|改为|改用|变成|提高|降低|避免|支持|允许|多一个|少一个|"
    "多一轮|少一轮|增加|减少|交接件|导出包|规程|备份|有最小"  # 弱标记，见上
)


# FIX-701 paraphrase normalization (REL-115 replay A; REVIEW-AUDIT-175-R7
# recommendation 2).  Before the closed vocabulary check, the reworded
# expressions seen in the replay are mapped back to their canonical table
# entry, so a rewording reaches the same verdict as the original term.
# Sources: replay-A-receipt.md counterexample and the Q-0042-3 rewrite quoted
# by R7 section 1.  Keep the mapping one-way and literal: only the recorded
# paraphrases, never generic plain words such as 保存 alone (the approved
# Q-0044 plain re-registration uses them as readable language); the replay's
# 落盘→保存 phrase is covered by its specific collocation (保存的份数由 2 份升到 3 份),
# which does not match Q-0044's 变成 wording.
_PARAPHRASE_TERMS = (
    ("追加式事件日志", ("按时间追加的记录", "按时间追加的日志")),
    ("只读检索索引", ("查找层",)),
    ("落盘瘦身", (
        "把大段正文移出日常账本、减少重复回执",
        "把大段正文挪出账本、减少重复回执",
    )),
    ("正文外置", (
        "把大段正文移出日常账本",
        "把大段正文挪出热账本",
        "把大段正文挪出账本",
    )),
    ("回执收敛", ("减少重复回执",)),
    ("锁类回执", ("锁操作的每次回执", "锁操作的逐次回执")),
    ("机器记录", ("影响很小的记录", "低后果的记录")),
    ("热账本", (
        "还没归档、日常在读的那几本",
        "日常在读的那几本",
        "日常证据账本",
        "日常账本",
        "还没归档",
    )),
    ("并存期", (
        "新旧版本同时存在期间",
        "新旧版本交替期间",
        "新旧版本并存期间",
        "新旧版本并存期",
    )),
    ("逐次落盘", ("逐次保存",)),
    ("落盘", (
        "保存的份数由 2 份升到 3 份",
        "保存的份数由2份升到3份",
        "每次保存",
    )),
    ("表结构", ("存储格式", "保存格式")),
)
_PARAPHRASE_PAIRS = tuple(
    sorted(
        ((phrase, canonical)
         for canonical, phrases in _PARAPHRASE_TERMS
         for phrase in phrases),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
)
_PARAPHRASE_MAP = dict(_PARAPHRASE_PAIRS)
_PARAPHRASE_PATTERN = re.compile(
    "|".join(re.escape(phrase) for phrase, _ in _PARAPHRASE_PAIRS)
) if _PARAPHRASE_PAIRS else None


def _normal(text):
    text = "".join(ch for ch in unicodedata.normalize("NFKC", text) if unicodedata.category(ch) != "Cf")
    return re.sub(r"\*+|__([^_]+)__|~~([^~]+)~~", lambda m: m[1] or m[2] or "", text)


def _paraphrase_normalize(surface):
    if _PARAPHRASE_PATTERN is None:
        return surface
    return _PARAPHRASE_PATTERN.sub(lambda match: _PARAPHRASE_MAP[match.group(0)], surface)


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
        if shape == "F-08":
            return category == "what" and action in (WAIT, PROCEED)
        if (category, action) != (template["category"], template["no_answer"]):
            return False
    return True


def check_sheet(sheet, allowed_terms=(), *, allow_retired_shape=False):
    """Return actionable issues in question order, without I/O or mutation.

    ``allow_retired_shape`` belongs to the register reader: the fixed table
    constrains new writes only, so stored items whose shape was deleted stay
    valid (FIX-690 K4R / K-07). For such an item the reader skips the
    shape-table match and also widens the per-question
    ``in_scope == "not_applicable"`` fixed-shape whitelist to the retired
    shape (old F-02 items need that to load); every other structural check
    still applies, and the new-write path is unaffected (K4R review N-9).
    """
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
    retired = shape_is_retired(sheet)
    if retired and not allow_retired_shape:
        # N-5: one predicate covers every source, so an ad-hoc or navigation
        # draft carrying the cancelled shape is refused too.
        issues.append(RETIRED_SHAPE_REFUSAL)
    if source == "fixed" or source == "navigation" and shape == "F-03":
        if not retired and (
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
                    and (shape in ("F-04", "F-06", "F-07") or (allow_retired_shape and retired))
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


def answer_option_issue(index, question, answer):
    """Return an actionable issue when a selected label was not offered.

    FIX-714: the frozen-option membership check that used to live only in the
    deleted F-02 conflict matcher applies to every question shape.  The
    existing answer conventions stay unchanged: a plain string or a
    ``free_text`` entry is the self-filled form and needs no option match;
    an explicit ``selected`` without ``free_text`` must uniquely name one of
    the question's frozen options (the ones actually sent by ``ask``).
    """
    selected = answer.get("selected") if isinstance(answer, dict) else answer
    labels = [
        option.get("label")
        for option in question.get("options") or []
        if isinstance(option, dict)
    ]
    if selected in labels and labels.count(selected) == 1:
        return None
    if isinstance(answer, dict) and selected is not None and not answer.get("free_text"):
        if selected in labels:
            detail = "在送出的选项里有重复标签，无法唯一对应"
        else:
            offered = "、".join(f"「{label}」" for label in labels) or "无"
            detail = f"不属于登记时送出的选项（送出的选项：{offered}）"
        return (
            f"第 {index} 问选中的标签「{selected}」{detail}；"
            "选择须唯一对应实际问出的选项，请从送出的选项里重选，"
            "或把自填答复保留为 free_text 原文"
        )
    return None


def trim_why_user(why_user, count):
    """Keep the ``"1"``..``"count"`` keys and drop everything else.

    Non-numeric keys and indices beyond ``count`` are dropped alike; extra keys
    inside a kept reason are preserved verbatim and travel into the digest.
    """
    slots = {str(index) for index in range(1, count + 1)}
    if not isinstance(why_user, dict):
        return {}, []
    kept = {
        str(key): why_user[key]
        for key in why_user
        if isinstance(key, str) and key in slots
    }
    kept = {slot: kept[slot] for slot in sorted(slots, key=int) if slot in kept}
    dropped = sorted(
        str(key) for key in why_user if not (isinstance(key, str) and key in slots)
    )
    return kept, dropped


def _term_in(text, vocabulary, approved_terms):
    surface = _paraphrase_normalize(_normal(text))
    normalized_terms = [_paraphrase_normalize(_normal(term)) for term in approved_terms]
    approved = _approved_spans(surface, normalized_terms)
    for term in vocabulary:
        for match in re.finditer(re.escape(term), surface):
            if not any(left <= match.start() and match.end() <= right for left, right in approved):
                return term
    return None


REVIEW_RECEIPT_BASIS_FIELDS = ("decision", "internal_terms")


def review_receipt_issues(review, question_count):
    """Validate the per-question evidence carried by a design-review receipt.

    FIX-702: a new-format receipt (one that carries a ``bases`` object) must
    show, for every question, the two checkable bases:

    * ``decision`` — what this question decides once the terminology is
      stripped (whether that is a user-visible result or a technical choice);
    * ``internal_terms`` — the words or phrases that need internal background
      to understand (a list, possibly empty).

    Legacy receipts (``round``/``path``/``sha256``/``conclusions`` only) stay
    readable and are not rewritten.  The check is field presence and shape
    only; judging the content remains a model judgement (guarantee self_only).
    """
    if not isinstance(review, dict) or "bases" not in review:
        return []
    bases = review.get("bases")
    if not isinstance(bases, dict):
        return ["复核回执的逐问依据须为按问号键控的对象"]
    normalized = {str(key): value for key, value in bases.items()}
    expected = [str(index) for index in range(1, question_count + 1)]
    issues = []
    missing = [key for key in expected if key not in normalized]
    extra = sorted(key for key in normalized if key not in expected)
    if missing:
        issues.append(f"复核回执缺少第 {'、'.join(missing)} 问的逐问依据")
    if extra:
        issues.append(f"复核回执的逐问依据含超出问数的键 {'、'.join(extra)}")
    for key in expected:
        if key not in normalized:
            continue
        basis = normalized[key]
        if not isinstance(basis, dict):
            issues.append(f"复核回执第 {key} 问的逐问依据须为对象")
            continue
        decision = basis.get("decision")
        if not isinstance(decision, str) or not decision.strip():
            issues.append(f"复核回执第 {key} 问缺少「去掉术语后定的是什么」")
        if "internal_terms" not in basis:
            issues.append(f"复核回执第 {key} 问缺少「需要内部背景才能懂的词句」（可为空）")
            continue
        terms = basis.get("internal_terms")
        valid_terms = isinstance(terms, list) and all(
            isinstance(term, str) and term.strip() for term in terms
        )
        if not valid_terms:
            issues.append(f"复核回执第 {key} 问的「需要内部背景才能懂的词句」须为词句列表（可为空）")
    return issues


def _why_user_issues(index, why_user):
    if not isinstance(why_user, dict):
        return [f"第 {index} 问：缺少或无效的 why_user"]
    record = why_user.get(str(index))
    if not isinstance(record, dict):
        return [f"第 {index} 问：缺少或无效的 why_user"]
    problems = []
    criterion = record.get("criterion")
    if not isinstance(criterion, str) or criterion not in CATEGORIES:
        problems.append("why_user.criterion 须为 what/irreversible/risk/authorization 之一")
    consequence = record.get("consequence")
    if (
        not isinstance(consequence, str)
        or len(re.sub(r"\s+", "", _normal(consequence))) < 8
        or _CHOICE_REQUEST.search(_normal(consequence))
    ):
        problems.append(
            "why_user.consequence 须写明一句用户可见后果（至少 8 个字），不能只写选择请求或方案比较"
        )
    if not problems:
        return []
    return [f"第 {index} 问：" + "；".join(problems)]


def _declaration_issue(index, question):
    category = question.get("category")
    declarations = question.get("declarations")
    if not isinstance(declarations, dict):
        return None
    if category == "irreversible" and declarations.get("reversible") is not False:
        return f"第 {index} 问：不可反悔类须声明 reversible=false"
    if category == "authorization" and declarations.get("in_scope") is not False:
        return f"第 {index} 问：授权类须声明 in_scope=false"
    return None


def _status_quo_disclosure(index, question):
    """Rule 3: a status-quo recommendation without a new visible consequence."""
    recommended = question.get("recommended")
    if not isinstance(recommended, str):
        return None
    label = _normal(recommended)
    if not any(word in label for word in _STATUS_QUO_LABEL):
        return None
    option = next(
        (
            candidate
            for candidate in question.get("options") or []
            if isinstance(candidate, dict) and candidate.get("label") == recommended
        ),
        None,
    )
    if option is None or not isinstance(option.get("description"), str):
        return None
    match = re.search(
        r"得到\s*[:：]\s*(?P<gain>.*?)[；;]\s*失去\s*[:：]", _normal(option["description"])
    )
    if not match:
        return None
    if _NEW_GAIN.search(match.group("gain")):
        return None
    return {
        "question": index,
        "recommended": recommended,
        "action": "disclose",
        "reason": "status_quo_no_new_visible_consequence",
    }


def _why_user_consequence(index, why_user):
    if not isinstance(why_user, dict):
        return None
    record = why_user.get(str(index))
    if not isinstance(record, dict):
        return None
    consequence = record.get("consequence")
    return consequence if isinstance(consequence, str) else None


def _word_issue(index, question, why_user, approved_terms):
    """Rules 4 and 5: technical-choice words first, then internal vocabulary."""
    prompt = question.get("question")
    consequence = _why_user_consequence(index, why_user)
    for field, text in (
        ("问题", prompt),
        ("标题", question.get("header")),
        ("后果", consequence),
    ):
        if not isinstance(text, str):
            continue
        term = _term_in(text, _TECH_CHOICE, approved_terms)
        if term:
            return (
                f"第 {index} 问：{field}含技术判断用词「{term}」；"
                "属于技术选型、实现路径或参数默认值的问题应由负责角色决定并降为披露，"
                "只有用户可见后果满足 M5.3 条件时才可升级"
            )
    surfaces = [("问题", prompt), ("标题", question.get("header"))]
    for option in question.get("options") or []:
        if isinstance(option, dict):
            surfaces.append(("标签", option.get("label")))
            surfaces.append(("说明", option.get("description")))
    surfaces.append(("推荐理由", question.get("recommendation_reason")))
    surfaces.append(("后果", consequence))
    for field, text in surfaces:
        if not isinstance(text, str):
            continue
        term = _term_in(text, _INTERNAL_TERMS, approved_terms)
        if term:
            return (
                f"第 {index} 问：{field}含内部术语「{term}」；"
                "改成非技术负责人能懂的说法，确属用户或项目自己的叫法时由协调者加入专名表并重新机检"
            )
    return None


def review_registration(sheet, allowed_terms=()):
    """Machine gate for M5.3: why_user, technical choices and internal vocabulary.

    ``check_sheet`` stays the structural check; this runs after it and returns
    ``issues`` (refusals), ``disclosures`` (status-quo questions demoted to a
    disclosure) and the ``trimmed_why_user_keys`` that fall outside ``1..n``.
    Fixed shapes have no preset reasons and use the same rules (design §4.3).
    """
    result = {
        "issues": [],
        "disclosures": [],
        "trimmed_why_user_keys": [],
        "guarantee": GUARANTEE,
        "guarantee_note": GUARANTEE_NOTE,
    }
    structural = check_sheet(sheet, allowed_terms)
    if structural:
        result["issues"] = structural
        return result
    questions = sheet["questions"]
    why_user = sheet.get("why_user")
    _, dropped = trim_why_user(why_user, len(questions))
    result["trimmed_why_user_keys"] = dropped
    approved_terms = sorted(
        {_normal(term) for term in allowed_terms if _normal(term)}, key=len, reverse=True
    )
    for index, question in enumerate(questions, 1):
        problems = _why_user_issues(index, why_user)
        if problems:
            result["issues"].extend(problems)
            continue
        problem = _declaration_issue(index, question)
        if problem:
            result["issues"].append(problem)
            continue
        disclosure = _status_quo_disclosure(index, question)
        if disclosure:
            result["disclosures"].append(disclosure)
            continue
        problem = _word_issue(index, question, why_user, approved_terms)
        if problem:
            result["issues"].append(problem)
    return result
