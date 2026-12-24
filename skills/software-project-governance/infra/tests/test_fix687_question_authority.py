"""FIX-687: only questions the user alone can decide reach the question sheet.

The nine DOC-030 questions and the real plain-language re-registration Q-0044
are inlined from the registry exports of 2026-12-16 so the regression runs
without reading ``.governance/`` (never checked in).
"""

import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))

from checks.question_checks import (
    _read_pending_questions,
    check_question_channel,
    pending_questions_summary,
)
from question_batch import (
    _fingerprint,
    _load,
    question_batch,
)
from question_shapes import (
    FIXED_SHAPES,
    INTERNAL_TERMS,
    _TECH_CHOICE,
    build_sheet,
    check_sheet,
    review_registration,
    trim_why_user,
)

ROOT = INFRA.parents[2]


def supplied_why_user(count):
    # FIX-708 R3 (design §4.3; DEC-638/P11): fixed shapes no longer preset
    # why_user, so every sheet supplies its own and passes the same gate.
    return {
        str(index): {
            "criterion": "what",
            "consequence": "这一问会影响您最终看到的交付结果。",
        }
        for index in range(1, count + 1)
    }


# Q-0044 line numbers below follow
# .governance/materials/FIX-687/facts/registry-text-Q-0044-2026-12-16.md.
Q_0039_1_QUESTION = (
    "第二步（让带完整内容的追加式事件日志成为新增证据记录的可重建来源）先覆盖哪些记录？"
    "建议 0.106.0 只切换新增的证据记录：不回填历史；文本账本在新旧版本并存期间照常完整写入；"
    "手工改动不封锁，但会记下与日志的差异；决策账不跟着切换；原规划里「决策账正式切换」"
    "（仍须您另行裁决）和「文本账本改成由日志生成的只读视图」"
    "（仍以手工改动率降到阈值为前提）这两道门槛不变。"
    "并存期内的准确含义是：机器写入的行可由日志重建，手工改动仍以文本账本为准。"
    "备选一：首批就扩大到审查回执；备选二：第二步先不排，等新旧版本并存期结束再定，"
    "这次演进只做第一步。代价是每追加一条证据，落盘的份数由 2 份升到 3 份，"
    "并存期结束后第三份只压缩成很短的凭证、不回落到 2 份；"
    "好处是新增证据从此可以重建，手工改动率开始有读数。"
    "回退前先对账补齐，再关闭事件日志的写入。不答复就停在规划阶段。怎么定？"
)
Q_0039_2_QUESTION = (
    "本地的治理目录（账本与过程材料，目前不进 Git）怎么处理？"
    "建议维持不进 Git，并在 0.105.0 交付一个只读的交接导出包，包含活跃单元、目标契约、"
    "待裁决事项、近期决定与校验值清单；收尾时按规程备份账本、归档目录、"
    "挪出账本的大段正文（外置正文）和事件日志。"
    "代价是换机器或换工作目录仍读不到完整的运行态——包括以后挪出账本的大段证据正文，"
    "导出包也不是备份。另外，目前没有自动的机外备份，只有两份已经落后的手工副本，"
    "所以建议里把收尾备份写成了规程。备选一：维持不进 Git，也不做导出包；"
    "备选二：把治理目录放进 Git——待裁决事项里有您的原话，取证目录约 1.3 GB，"
    "一旦进入历史就撤不回。不答复就先按建议暂行（您随时可以改）。怎么定？"
)
Q_0039_3_QUESTION = (
    "健康检查里「证据账本超过 650 KB」这条提示要不要改口径？"
    "建议这次演进不改：它是您此前裁定的阈值，只是提示级、不挡发布；"
    "按现在的增速，归档后不到一天它就会再次越线，而账本增长的问题正由这次演进处理"
    "（新增字节能压下多少，要到 0.104.0 实测才定）。"
    "备选一：改成按「还没进入索引的热账本记录条数」告警，更对症，"
    "但要等 0.105.0 实测之后再提才有依据；备选二：上调或取消证据账本的专用阈值。"
    "不答复就先按建议暂行（您随时可以改）。怎么定？"
)
Q_0040_1_QUESTION = (
    "规划经独立复核通过并合入远端主干之后，要不要一次授权按新排法连续开工 "
    "0.104.0、0.105.0、0.106.0 三个版本？题面和选项里的版本号、版本数按建议的排法写；"
    "您若在前面的版本排法一问里另选了排法，就以您选的排法里属于这次演进的版本为准。"
    "原路线图给 0.104.0 设了两道前提：补丁成品回验完成、另行取得开工授权。"
    "前一道已随 0.103.3 的发布完成，现在只差授权这一项。"
    "授权后的做法：从包含已核验补丁的远端主干取基线，另开独立分支与独立工作目录；"
    "先立度量基线与评测集，再做只读检索索引等交付项；"
    "每个版本都经独立审查与发布审查，合入远端主干并发布、同步、清理之后才开下一版；"
    "您随时可以叫停。不答复就停在规划阶段：规划照常入主干，但不开工。怎么定？"
)
Q_0041_1_QUESTION = (
    "要不要清理历史取证与材料目录里可再生的内容？这些不是本轮产生的临时文件，"
    "所以要单独请您授权。协调者做了只读扫描，精确清单共 55 个目录、约 955 MB："
    "一次审计取证留下的 5 份依赖包目录（每份约 181 MB，同一套依赖的五份副本，"
    "除一个测试结果缓存文件外逐文件内容比对一致，可由保留下来的锁文件重装）、"
    "41 份字节码与测试缓存（约 20 MB，同级都有源文件）、"
    "两个旧版本发布候选包里的 9 份包管理器内容缓存（约 31 MB，可重新下载；"
    "这一类只按类别判定，没有打开内容核对；旁边的运行日志保留）。"
    "逐路径清单会随提问一并给您。删除不可恢复；因为内容可再生，不做整份备份，"
    "只留一份删除清单的回执和怎样重装的说明。压缩包等其余内容本轮不动，"
    "私有证据压缩包不在范围内。备选是不清理。不答复就不删。怎么定？"
)
Q_0042_1_QUESTION = (
    "这次演进的技术路线怎么定？独立复核后的建议是分两步：第一步，"
    "给现有的文本账本加一个随时可以删掉重建的只读检索索引，"
    "并把会话里要读的规则与状态内容改成有预算地按需取用（每次必须在场的几条规则不动）；"
    "第二步，让一份带完整内容的追加式事件日志，对新增的证据记录成为可重建的来源，"
    "文本账本在新旧版本并存期间照常完整写入。"
    "其他走法有三条：只做第一步；现在就让数据库直接成为权威存储；"
    "或者采用现成的版本化数据库产品。按建议走，每一步都能单独退回、不引入外部依赖，"
    "代价是第二步每追加一条证据，落盘的份数由 2 份升到 3 份——"
    "新旧版本并存期结束后，第三份只压缩成很短的凭证、不取消。"
    "不答复就停在规划阶段，不动工。怎么定？"
)
Q_0042_2_QUESTION = (
    "原定 0.104.0 及之后的版本计划怎么让位？建议这次演进占 0.104.0、0.105.0、0.106.0 "
    "三个版本：0.104.0 先立度量基线，再做只读检索索引、更紧凑的状态输出、"
    "落盘瘦身（把大段正文挪出账本、减少重复回执）和持续集成环境的能力探测，"
    "并先把逐版收尾等两条规程按人工方式执行起来；"
    "0.105.0 做规则文档的按需读取、长任务的上下文与成本控制、"
    "逐版收尾的清理规程（只清本轮创建的临时文件和临时分支）和交接导出包；"
    "0.106.0 只做风险最高的事件日志。"
    "原计划的 0.104.0、0.105.0、0.106.0 及以后三批各自整体后移三个版本位，"
    "到 0.107.0、0.108.0、0.109.0 起；其中三项由这次演进接手"
    "（只读的进度总览提前到这次演进里；上下文负担轻重的提示信号也提前到这次演进里，"
    "它原来附有前提，要等一项前置改动跑满一轮后再合并评估，这个前提不再沿用，"
    "改为依据开工后的盘点和会话用量数据，这一条随本问一并由您定；"
    "子代理回传内容的长度约束不提前，先以规矩和长度上限的方式落地，"
    "由工具自动生成并校验回传内容的那部分跟原计划一起后移），"
    "其余原样后移（更后面的部分、1.0.0 发布门槛与冻结池不变），零遗漏。"
    "备选是把演进并成两个版本（事件日志并入 0.105.0），或保持原顺序、把演进排在后面。"
    "排法定了不等于开工：0.104.0 的开工授权另有一问。不答复就停在规划阶段。怎么排？"
)
Q_0042_3_QUESTION = (
    "治理记录要不要按重要性精简？建议不减任何一类记录的必写字段，"
    "改为按每类记录丢失或出错会造成什么后果，只区分保留多久和到期后怎么处理"
    "（归档或封存，不销毁），没列到的类型一律按最严的算；"
    "归档仍逐批经您授权，这一问不改授权方式。"
    "建议里有一处例外要说明：从 0.104.0 起，两类低后果的机器记录不再逐次落盘——"
    "锁操作的逐次回执，以及写入前的自动检查每次运行后记下的「没有发现问题」记录；"
    "失去的是逐次的操作史，没写的记录事后找不回来。"
    "哪些地方需要它们，以开工后的盘点为准；盘点到有依赖的地方，新旧版本并存期内照旧写。"
    "账本体积的杠杆放在把大段正文挪出热账本（下称正文外置）、"
    "减少重复回执（下称回执收敛）上。"
    "依据是实测：按任务优先级去精简，最多只影响热证据账本约 3.8% 的字节，"
    "优先级不是体积的杠杆。备选一：在建议之上，对工作状态类记录干脆不归档、"
    "全部留在热账本；备选二：允许对低后果的记录类型减字段、到期销毁；"
    "备选三：不减字段，保留规则同建议，但这两类机器记录照旧逐次落盘，"
    "代价是落盘瘦身的效果打折。不答复就停在规划阶段。怎么定？"
)
Q_0043_1_QUESTION = (
    "治理状态的默认输出要不要变短？现在每次会话都要复读一遍完整状态，约 16,115 字节。"
    "建议：查看治理状态那条命令的默认输出"
    "（给人看的文本、给脚本读的结构化数据两种）都不变，"
    "只加一个可选的精简参数（不超过 2,500 字节）；"
    "启动说明里那条要求先复读一遍状态的指令改用这个精简参数。"
    "这样不动任何既有命令的默认，依赖现有输出的脚本不受影响；"
    "代价是直接在终端运行这条命令的人仍看到全量。"
    "备选一：只把文本输出变短；备选二：文本和数据输出都变短，"
    "但所有读默认输出的脚本都要适配；备选三：默认和启动说明都不变。"
    "不答复就先按建议暂行（您随时可以改）。怎么定？"
)
Q_0044_1_QUESTION = (
    "这次改进做到哪一步？第一步解决「找不到、读得多」：给现有的治理记录加一个"
    "随时可以删掉重来的检索目录，并把每次会话开头必读的规则与状态内容改成大部分用到再读"
    "（每次必须在场的几条规则不动）。第二步再解决「新记录丢了没法恢复」："
    "以后每新增一条证据记录，同时留一份能用来重建的副本。"
    "建议两步都做：每一步都能单独退回，也不需要额外安装任何第三方软件。"
    "代价是第二步起，每新增一条证据记录要保存的份数由 2 份变成 3 份；"
    "所有地方都换到新版本之后，第三份会压缩成很短的凭证、不取消。"
    "只做第一步最稳妥，但记录丢了仍然不能重建。不答复就停在规划阶段，不动工。怎么定？"
)
Q_0044_1_REASON = (
    "试用实测表明：现有的日志不记内容，删掉账本后重建不出一行；"
    "要新增的记录丢了能重建，就得同时留一份带完整内容的副本；"
    "分两步做，每一步都能单独退回。"
)
Q_0044_2_QUESTION = (
    "有一件不可逆的事要您定。建议从下一个版本起（可能顺延一个版本），"
    "有两类不太重要的记录不再逐条保存：每次给某项工作加锁时留下的回执，"
    "和每次写入前的自动检查过后记下的「没有发现问题」。没写的记录事后找不回来。"
    "建议这样做的原因：加锁回执一项就约占全部回执的三分之二，保留它们，记录会持续膨胀。"
    "其余所有记录一条不少，也不减任何字段。"
    "开工后会先盘点哪些地方用到这两类记录，"
    "有用到的地方在所有地方都换到新版本之前照旧写。"
    "您如果希望它们也逐条留痕，就照旧保存，代价是记录瘦身的效果打折。"
    "不答复就停在规划阶段：不改保存方式，也不动工。怎么定？"
)
Q_0044_2_REASON = (
    "实测说明按重要性精简几乎省不下体积，而加锁回执一项就占了约三分之二；"
    "停写它们是让记录变瘦的主要来源之一，失去的只是这两类不太重要的操作历史。"
)


def legacy_fingerprint(questions):
    """The 0.103.3 formula, spelled out so this test never calls the writer's ``_json``."""
    canonical = json.dumps(
        questions, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def legacy_why_user_digest(why_user):
    """The why_user integrity formula, independent of the writer's ``_why_user_digest``.

    ``why_user_sha256`` is a persisted contract: changing its canonical form or
    parameters would invalidate every stored new-format item.  Keeping the
    expected digest spelled out here makes such a change fail this suite.
    """
    canonical = json.dumps(
        why_user, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def options(*rows):
    return [
        {"label": label, "description": f"得到：{gain}；失去：{loss}"}
        for label, gain, loss in rows
    ]


def retired_f02_questions():
    """The 0.103.3 F-02 sheet, copied verbatim from baseline 364eb229.

    FIX-690 K4R / K-07; K4R review N-7: the fixture must match the real old
    template byte-for-byte, including both "接受降级" option descriptions and
    both recommendation reasons. The fixed table constrains new writes only;
    stored registers may still carry this deleted shape and must stay readable.
    """
    return [
        {
            "category": "what",
            "header": "下一步",
            "question": "这项工作经多轮复审仍未通过，下一步怎么走？",
            "options": options(
                ("您介入定方向", "按您的判断改", "要占您的时间"),
                ("拆小后重做并重新送审", "不需要您投入", "多花时间"),
                (
                    "按降级收下、不再返工",
                    "省下返工时间",
                    "这次改动没有独立审查通过的记录；与第二问的「接受降级」同选才作数",
                ),
                ("撤回这项工作", "不再投入", "这项成果没有"),
            ),
            "no_answer": "wait",
            "recommended": None,
            "recommendation_reason": (
                "推荐项按最后一轮未解决阻断的性质定：指向需求或范围的选您介入定方向，"
                "指向实现复杂度的选拆小后重做并重新送审；由协调者按审查回执填"
            ),
            "declarations": {"reversible": False, "in_scope": "not_applicable"},
        },
        {
            "category": "risk",
            "header": "收不收下",
            "question": "审查没有通过，要不要照样收下这次改动？",
            "options": options(
                (
                    "接受降级",
                    "省下返工时间",
                    "这次改动没有独立审查通过的记录；与第一问的「按降级收下、不再返工」同选才作数",
                ),
                ("不接受", "这次改动保留返工后通过审查的机会", "要再花时间"),
            ),
            "no_answer": "wait",
            "recommended": "不接受",
            "recommendation_reason": None,
            "declarations": {"reversible": False, "in_scope": "not_applicable"},
        },
    ]


class QuestionAuthorityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        (self.gov / "plan-tracker.md").write_text("# Plan Tracker\n", encoding="utf-8")
        self.path = self.gov / "pending-questions.json"
        self.date = datetime(2026, 12, 16, 10, tzinfo=timezone.utc)

    # ── plumbing ─────────────────────────────────────────────────────────

    def tree(self):
        return {
            path.relative_to(self.root): path.read_bytes() if path.is_file() else None
            for path in self.root.rglob("*")
        }

    def run_op(self, op, **params):
        return question_batch(self.root, op, now=self.date, **params)

    def ok(self, op, **params):
        code, result = self.run_op(op, **params)
        self.assertEqual(code, 0, result)
        return result

    def refuse(self, op, **params):
        before = self.tree()
        code, result = self.run_op(op, **params)
        self.assertEqual(code, 2, result)
        self.assertIn("cause_key", result["details"])
        self.assertEqual(before, self.tree())
        return result

    def base_sheet(
        self,
        *,
        ref="case",
        question="这次要交付的东西，您希望怎么做？",
        header="选择",
        label="按建议做",
        category="what",
        no_answer="wait",
        reversible=True,
        in_scope=False,
        why_user=None,
    ):
        return {
            "source": "ad_hoc",
            "shape": None,
            "questions": [
                {
                    "category": category,
                    "header": header,
                    "question": question,
                    "options": [
                        {"label": label, "description": "得到：这一版按时交给您；失去：其他候选这次不做"},
                        {"label": "换个做法", "description": "得到：按您的想法调整；失去：要多花一轮时间"},
                    ],
                    "no_answer": no_answer,
                    "recommended": label,
                    "recommendation_reason": "按现有事实与代价给出建议。",
                    "declarations": {"reversible": reversible, "in_scope": in_scope},
                }
            ],
            "refs": {"case": ref},
            "why_user": copy.deepcopy(
                why_user
                if why_user is not None
                else {"1": {"criterion": "what", "consequence": "选哪一种，会影响您以后能不能找回这次的处理记录。"}}
            ),
        }

    def registry_sheet(
        self,
        *,
        ref,
        header,
        category,
        no_answer,
        recommended,
        question,
        question_options,
        why_user,
        reason=None,
        reversible=True,
        in_scope=False,
    ):
        return {
            "source": "ad_hoc",
            "shape": None,
            "questions": [
                {
                    "category": category,
                    "header": header,
                    "question": question,
                    "options": question_options,
                    "no_answer": no_answer,
                    "recommended": recommended,
                    "recommendation_reason": reason,
                    "declarations": {"reversible": reversible, "in_scope": in_scope},
                }
            ],
            "refs": {"case": ref},
            "why_user": why_user,
        }

    def old_item(
        self,
        qid,
        source,
        shape,
        questions,
        *,
        refs=None,
        state="registered",
        review=None,
        allowed_terms=None,
        registered_at="2026-12-16T09:45:00+00:00",
        blocking=False,
        answers=None,
        awaiting_result=False,
        last_asked_at=None,
        last_result=None,
        history=None,
        raw_reply=None,
        assumption=None,
        link=None,
        unanswered_count=0,
        conflict_count=0,
        review_round=1,
        why_user=None,
    ):
        return {
            "id": qid,
            "source": source,
            "shape": shape,
            "questions": questions,
            "refs": {"case": qid} if refs is None else refs,
            "registered_at": registered_at,
            "blocking": blocking,
            "allowed_terms": [] if allowed_terms is None else list(allowed_terms),
            "question_sha256": legacy_fingerprint(questions),
            "state": state,
            "review_round": review_round,
            "review": review,
            "unanswered_count": unanswered_count,
            "conflict_count": conflict_count,
            "last_asked_at": last_asked_at,
            "awaiting_result": awaiting_result,
            "last_result": last_result,
            "answers": {} if answers is None else answers,
            "history": [] if history is None else history,
            "raw_reply": raw_reply,
            **({"assumption": assumption, "link": link} if assumption is not None else {}),
            **(
                {"why_user": why_user, "why_user_sha256": legacy_why_user_digest(why_user)}
                if why_user is not None
                else {}
            ),
        }

    def write_items(self, items):
        self.path.write_text(
            json.dumps({"schema": "pending-questions/1", "items": items}, ensure_ascii=False),
            encoding="utf-8",
        )

    def rewrite_items(self, edit):
        data = json.loads(self.path.read_bytes())
        edit(data["items"])
        self.path.write_bytes(json.dumps(data, ensure_ascii=False).encode("utf-8"))

    # ── fixed shapes and the new write side ──────────────────────────────

    def test_fixed_shapes_have_no_preset_and_share_the_machine_gate(self):
        for key, shape in FIXED_SHAPES.items():
            with self.subTest(shape=key):
                draft = build_sheet(key)
                self.assertNotIn("why_user", draft)
                self.assertEqual(check_sheet(draft), [])
                unstated = self.refuse("check", sheet=draft)
                self.assertEqual(unstated["details"]["cause_key"], "question_sheet_invalid")
                self.assertIn("缺少或无效的 why_user", str(unstated["details"]["issues"]))
                self.assertNotIn("expected_why_user", unstated["details"])
                reason = supplied_why_user(len(shape["questions"]))
                draft["why_user"] = reason
                self.assertEqual(self.ok("check", sheet=draft)["issues"], [])
                created = self.ok("new", sheet=draft)["item"]
                self.assertEqual(created["why_user"], reason)
                self.assertEqual(created["question_sha256"], legacy_fingerprint(shape["questions"]))
                self.assertEqual(created["why_user_sha256"], legacy_why_user_digest(reason))
                self.assertEqual(created["questions"], draft["questions"])
                for actual, template in zip(created["questions"], shape["questions"]):
                    self.assertEqual(actual["category"], template["category"])
                    self.assertEqual(actual["no_answer"], template["no_answer"])
                    self.assertEqual(actual["recommended"], template["recommended"])
                    self.assertEqual(
                        [option["label"] for option in actual["options"]],
                        [option["label"] for option in template["options"]],
                    )
        # FIX-708 R2 (design §3.2; DEC-638/P11): F-03 is now only the
        # "next step needs new authorization" question. An already-authorized
        # step must not be wrapped in F-03, so the old authorized branches
        # (category=what, in_scope=true) are refused instead of accepted.
        template = build_sheet("F-03", refs={"case": "f03-template"}, why_user=supplied_why_user(1))
        self.assertEqual(template["questions"][0]["question"],
                         "下一步需要您另行授权，您选哪一项，还是先暂停？")
        self.ok("new", sheet=template)
        authorized = build_sheet(
            "F-03", refs={"case": "f03-authorized-reversible"}, why_user=supplied_why_user(1)
        )
        authorized["questions"][0].update(
            category="what",
            no_answer="proceed_by_recommendation",
            declarations={"reversible": True, "in_scope": True},
        )
        self.refuse("new", sheet=authorized)
        irreversible = build_sheet(
            "F-03", refs={"case": "f03-authorized-wait"}, why_user=supplied_why_user(1)
        )
        irreversible["questions"][0].update(
            category="what",
            declarations={"reversible": False, "in_scope": True},
        )
        self.refuse("new", sheet=irreversible)

    def test_why_user_required_missing_and_invalid(self):
        missing = self.base_sheet()
        del missing["why_user"]
        result = self.refuse("check", sheet=missing)
        self.assertIn("缺少或无效的 why_user", str(result["details"]["issues"]))

        # FIX-690 K4 (DEC-592 (1); P11): F-02 was the only two-question fixed
        # shape; a two-question ad-hoc sheet still exercises the second slot.
        two = self.base_sheet(ref="two")
        second = copy.deepcopy(two["questions"][0])
        second["question"] = "第二件要您定的事是什么？"
        two["questions"].append(second)
        two["why_user"] = supplied_why_user(2)
        del two["why_user"]["2"]
        result = self.refuse("new", sheet=two)
        self.assertIn("第 2 问：缺少或无效的 why_user", str(result["details"]["issues"]))

        criterion = self.base_sheet(ref="criterion")
        criterion["why_user"]["1"]["criterion"] = "technical"
        result = self.refuse("check", sheet=criterion)
        self.assertIn("why_user.criterion 须为 what/irreversible/risk/authorization 之一", str(result))

        short = self.base_sheet(ref="short")
        short["why_user"]["1"]["consequence"] = "太短"
        result = self.refuse("check", sheet=short)
        self.assertIn("why_user.consequence 须写明一句用户可见后果", str(result))

        choice = self.base_sheet(ref="choice")
        choice["why_user"]["1"]["consequence"] = "两种做法都能达到目的，请您选一个"
        result = self.refuse("check", sheet=choice)
        self.assertIn("不能只写选择请求或方案比较", str(result))

        open_facts = self.base_sheet(ref="open-facts")
        question = open_facts["questions"][0]
        question.update(
            open=True,
            question="请提供这次结算当天的原始材料",
            options=[],
            gain="不适用",
            loss="不适用",
            recommended=None,
            recommendation_reason=None,
            no_answer="wait",
        )
        open_facts["why_user"] = {
            "1": {
                "criterion": "what",
                "consequence": "没有这份材料就无法判断这次结算是否正确，会一直等您提供。",
            }
        }
        self.ok("check", sheet=open_facts)
        self.ok("new", sheet=open_facts)

    def test_extra_why_user_keys_trimmed_and_revise_after_question_removal(self):
        # FIX-708 R3 (DEC-640/P11): the old review gate is replaced by a scope
        # refusal; trimming, shifting and digest assertions remain unchanged.
        # FIX-690 K4 (DEC-592 (1); P11): F-02, the former two-question fixed
        # fixture, is gone; build the pair as an ad-hoc sheet instead.
        reason = supplied_why_user(2)
        sheet = self.base_sheet(ref="trim")
        second = copy.deepcopy(sheet["questions"][0])
        second["question"] = "第二件要您定的事是什么？"
        sheet["questions"].append(second)
        sheet["why_user"] = reason
        qid = self.ok("new", sheet=sheet)["item"]["id"]
        # A revise may replace the questions and reasons but not the scope.
        other_scope = copy.deepcopy(sheet)
        other_scope["refs"] = {"case": "trim-other"}
        self.refuse("revise", id=qid, sheet=other_scope)
        revised = copy.deepcopy(sheet)
        revised["questions"].pop(0)
        changed = self.ok("revise", id=qid, sheet=revised)
        self.assertEqual(changed["trimmed_why_user_keys"], ["2"])
        # Removing the first question shifts every retained reason: key "1"
        # now describes the second question, so the echo names it apart from
        # the trimmed tail key.
        self.assertEqual(changed["why_user_shifted_keys"], ["1"])
        item = changed["item"]
        self.assertEqual(sorted(item["why_user"]), ["1"])
        self.assertEqual(item["why_user"], {"1": reason["1"]})
        self.assertEqual(item["why_user_sha256"], legacy_why_user_digest({"1": reason["1"]}))
        self.assertEqual(item["question_sha256"], _fingerprint(item["questions"]))
        self.assertNotIn("why_user", item["questions"][0])
        stored = self.ok("list")["items"][0]
        self.assertEqual(stored["why_user"], {"1": reason["1"]})

        # P3-28(a): keys outside 1..n are trimmed alike, numeric or not.
        self.assertEqual(
            trim_why_user({"1": "a", "2": "b", "tail": "c"}, 1), ({"1": "a"}, ["2", "tail"])
        )
        # P3-28(b): extra keys inside a reason are kept verbatim and hashed.
        inner = self.base_sheet(ref="trim-inner")
        inner["why_user"]["1"]["note"] = "coordinator note"
        created = self.ok("new", sheet=inner)["item"]
        self.assertEqual(created["why_user"]["1"]["note"], "coordinator note")
        self.assertEqual(created["why_user_sha256"], legacy_why_user_digest(created["why_user"]))

        # P3-28(c): a tail removal only trims; a middle removal also shifts.
        tail = self.three_question_sheet("trim-tail")
        tail_id = self.ok("new", sheet=tail)["item"]["id"]
        tail_revised = copy.deepcopy(tail)
        tail_revised["questions"].pop()
        tail_changed = self.ok("revise", id=tail_id, sheet=tail_revised)
        self.assertEqual(tail_changed["trimmed_why_user_keys"], ["3"])
        self.assertEqual(tail_changed["why_user_shifted_keys"], [])
        middle = self.three_question_sheet("trim-middle")
        middle_id = self.ok("new", sheet=middle)["item"]["id"]
        middle_revised = copy.deepcopy(middle)
        middle_revised["questions"] = [middle["questions"][0], middle["questions"][2]]
        middle_changed = self.ok("revise", id=middle_id, sheet=middle_revised)
        self.assertEqual(middle_changed["trimmed_why_user_keys"], ["3"])
        self.assertEqual(middle_changed["why_user_shifted_keys"], ["2"])

    def three_question_sheet(self, ref):
        sheet = self.base_sheet(ref=ref)
        template = sheet["questions"][0]
        for text in ("第二件要您定的事是什么？", "第三件要您定的事是什么？"):
            question = copy.deepcopy(template)
            question["question"] = text
            sheet["questions"].append(question)
        sheet["why_user"] = {
            "1": {"criterion": "what", "consequence": "第一件的选择会影响您以后能不能找回这次的处理记录。"},
            "2": {"criterion": "what", "consequence": "第二件的选择会影响您以后能不能找回这次的处理记录。"},
            "3": {"criterion": "what", "consequence": "第三件的选择会影响您以后能不能找回这次的处理记录。"},
        }
        return sheet

    def test_handwritten_fixed_sheet_requires_its_own_why_user(self):
        # FIX-690 K4 (DEC-592 (1); P11): the fixture moves off the deleted
        # F-02 shape; the fixed sheet still needs its own why_user and extra
        # keys are still trimmed.
        draft = build_sheet("F-01", refs={"case": "handwritten"})
        result = self.refuse("check", sheet=draft)
        details = result["details"]
        self.assertEqual(details["cause_key"], "question_sheet_invalid")
        self.assertNotIn("expected_why_user", details)
        self.assertFalse(self.path.exists())
        # The public entry also refuses without offering a fixed preset.
        process = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-X",
                "utf8",
                str(INFRA / "verify_workflow.py"),
                "--project-root",
                str(self.root),
                "question-batch",
                "check",
            ],
            input=json.dumps(draft, ensure_ascii=False).encode("utf-8"),
            capture_output=True,
        )
        self.assertEqual(process.returncode, 2, process.stderr)
        envelope = json.loads(process.stdout)
        self.assertEqual(envelope["details"]["cause_key"], "question_sheet_invalid")
        self.assertNotIn("expected_why_user", envelope["details"])
        self.assertFalse(self.path.exists())
        self.refuse("new", sheet=draft)
        self.assertFalse(self.path.exists())
        reason = supplied_why_user(1)
        repaired = copy.deepcopy(draft)
        repaired["why_user"] = copy.deepcopy(reason)
        self.ok("check", sheet=repaired)
        created = self.ok("new", sheet=repaired)
        self.assertEqual(created["trimmed_why_user_keys"], [])
        self.assertEqual(self.ok("list")["items"][0]["why_user"], reason)
        extra = copy.deepcopy(repaired)
        extra["refs"] = {"case": "handwritten-extra"}
        extra["why_user"]["2"] = {
            "criterion": "what",
            "consequence": "多余的第二问说明，只用于验证裁剪。",
        }
        checked = self.ok("check", sheet=extra)
        self.assertEqual(checked["trimmed_why_user_keys"], ["2"])
        created = self.ok("new", sheet=extra)
        self.assertEqual(created["trimmed_why_user_keys"], ["2"])
        self.assertEqual(sorted(created["item"]["why_user"]), ["1"])

    def test_category_declaration_consistency(self):
        bad = self.base_sheet(ref="irreversible", category="irreversible", reversible=True)
        result = self.refuse("check", sheet=bad)
        self.assertIn("不可反悔类须声明 reversible=false", str(result["details"]["issues"]))
        bad = self.base_sheet(
            ref="authorization", category="authorization", reversible=True, in_scope=True
        )
        result = self.refuse("check", sheet=bad)
        self.assertIn("授权类须声明 in_scope=false", str(result["details"]["issues"]))
        accepted = self.base_sheet(ref="what-reversible-false", category="what", reversible=False)
        self.ok("check", sheet=accepted)
        self.ok("new", sheet=accepted)
        # F-08 already declares what + reversible=false; the two implications
        # above must not reject it. (F-02 carried the same pair until FIX-690
        # K4 deleted the shape.)
        self.ok("check", sheet=build_sheet("F-08", refs={"case": "f08"}, why_user=supplied_why_user(1)))

    # ── rule 3: status quo is a disclosure, not a question ───────────────

    def status_sheet(self, ref, label, description, *, question=None):
        sheet = self.base_sheet(ref=ref, label=label)
        if question is not None:
            sheet["questions"][0]["question"] = question
        sheet["questions"][0]["options"][0]["description"] = description
        return sheet

    def test_status_quo_label_only_downgrade(self):
        first = self.status_sheet(
            "status-1", "这次不改", "得到：不动一项您裁定的阈值；失去：每个版本仍会看到这条越线提示"
        )
        result = self.refuse("check", sheet=first)
        self.assertEqual(result["details"]["cause_key"], "question_disclose_only")
        self.assertIn("降为披露", str(result))
        self.assertEqual(
            result["details"]["disclosures"],
            [
                {
                    "question": 1,
                    "recommended": "这次不改",
                    "action": "disclose",
                    "reason": "status_quo_no_new_visible_consequence",
                }
            ],
        )
        self.refuse("new", sheet=first)
        self.assertFalse(self.path.exists())
        # The CLI reports the disclosure cause through the same entry point.
        process = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-X",
                "utf8",
                str(INFRA / "verify_workflow.py"),
                "--project-root",
                str(self.root),
                "question-batch",
                "check",
            ],
            input=json.dumps(first, ensure_ascii=False).encode("utf-8"),
            capture_output=True,
        )
        self.assertEqual(process.returncode, 2, process.stderr)
        envelope = json.loads(process.stdout)
        self.assertEqual(envelope["details"]["cause_key"], "question_disclose_only")
        self.assertEqual(len(envelope["details"]["disclosures"]), 1)

        second = self.status_sheet(
            "status-2", "保持不变", "得到：保持原样；失去：其他候选这次不做"
        )
        self.assertEqual(
            self.refuse("check", sheet=second)["details"]["cause_key"], "question_disclose_only"
        )

        # A status-quo label whose gain names a new visible consequence stays a
        # question and falls through to the later rules (Q-0039-2, rule 5).
        q39_2 = self.registry_sheet(
            ref="nine-q39-2",
            header="治理目录",
            category="what",
            no_answer="proceed_by_recommendation",
            recommended="维持不进 Git，做导出包",
            question=Q_0039_2_QUESTION,
            question_options=options(
                (
                    "维持不进 Git，做导出包",
                    "仓库保持干净，不暴露本地运行态；换工作目录、换机器有最小交接件；备份有规程",
                    "换机器、换工作目录仍读不到完整的运行态，挪出账本的大段证据正文也不随仓库走；导出包不是备份。",
                ),
                (
                    "维持不进 Git，不做导出包",
                    "少做一个交付项，收尾备份规程照旧",
                    "换机器、换工作目录没有任何交接件。",
                ),
                (
                    "治理目录放进 Git",
                    "换机器、换工作目录都能读到完整的运行态",
                    "待裁决事项含您的原话、取证目录约 1.3 GB，进入历史后不可撤回；与现行约定相反。",
                ),
            ),
            reason="维持现状风险最小，导出包只读、对源目录零写入；放进 Git 有不可撤回的后果，不值得为交接便利去冒。",
            why_user={
                "1": {
                    "criterion": "what",
                    "consequence": "治理材料留在仓库外还是随仓库走，会影响换机器后能否读到完整记录，以及历史内容能否撤回。",
                }
            },
            reversible=True,
            in_scope=True,
        )
        result = self.refuse("check", sheet=q39_2)
        self.assertEqual(result["details"]["cause_key"], "question_sheet_invalid")
        self.assertEqual(result["details"]["disclosures"], [])
        self.assertIn("内部术语", str(result["details"]["issues"]))

        q43_1 = self.nine_q0043_sheet()
        result = self.refuse("check", sheet=q43_1)
        self.assertEqual(result["details"]["cause_key"], "question_sheet_invalid")
        self.assertEqual(result["details"]["disclosures"], [])
        self.assertIn("技术判断用词", str(result["details"]["issues"]))

        q42_1 = self.nine_q0042_first_sheet()
        result = self.refuse("check", sheet=q42_1)
        self.assertEqual(result["details"]["cause_key"], "question_sheet_invalid")
        self.assertEqual(result["details"]["disclosures"], [])
        self.assertIn("技术路线", str(result["details"]["issues"]))

        # A description without the 得到/失去 shape is never downgraded.
        unparsable = self.base_sheet(ref="unparsable", label="保持原样")
        question = unparsable["questions"][0]
        question.update(gain="这一版按时交给您", loss="其他候选这次不做")
        question["options"][0]["description"] = "保持原样，没有别的变化"
        self.ok("check", sheet=unparsable)

    # ── rules 4 and 5: technical choices and internal vocabulary ─────────

    def test_technical_choices_narrow_and_whitelist(self):
        for ref, header, question in (
            ("tech-header", "状态输出", "这次要交付的东西，您希望怎么做？"),
            ("tech-question-1", "选择", "启动说明改用精简参数"),
            ("tech-question-2", "选择", "要不要改成结构化数据"),
        ):
            sheet = self.base_sheet(ref=ref, header=header, question=question)
            result = self.refuse("check", sheet=sheet)
            self.assertEqual(result["details"]["cause_key"], "question_sheet_invalid")
            self.assertIn("技术判断用词", str(result["details"]["issues"]))
        for index, sentence in enumerate(
            ("导出清单按时间排序", "对外接口不兼容", "默认输出会变短")
        ):
            self.ok("check", sheet=self.base_sheet(ref=f"plain-{index}", question=sentence))
        consequence = self.base_sheet(ref="tech-consequence")
        consequence["why_user"]["1"]["consequence"] = "要不要改用精简参数，会影响您以后查记录的速度。"
        result = self.refuse("check", sheet=consequence)
        self.assertIn("后果含技术判断用词", str(result["details"]["issues"]))
        named = self.base_sheet(ref="named", question="状态输出看板要放在首页吗")
        self.ok("check", sheet=named, allowed_terms=["状态输出看板"])

    def test_internal_terms_recommendation_reason_and_whitelist(self):
        self.assertIn("落盘", INTERNAL_TERMS)
        placements = {
            "问题": lambda sheet, term: sheet["questions"][0].update(question=f"请您确认{term}的安排"),
            "标题": lambda sheet, term: sheet["questions"][0].update(header=term),
            "标签": lambda sheet, term: sheet["questions"][0]["options"][1].update(label=term),
            "说明": lambda sheet, term: sheet["questions"][0]["options"][1].update(
                description=f"得到：{term}；失去：其他候选这次不做"
            ),
            "推荐理由": lambda sheet, term: sheet["questions"][0].update(
                recommendation_reason=f"按{term}的实际情况给出建议。"
            ),
            "后果": lambda sheet, term: sheet["why_user"]["1"].update(
                consequence=f"如果{term}变化，会影响您以后查记录的结果。"
            ),
        }
        for term in INTERNAL_TERMS:
            for field, apply in placements.items():
                with self.subTest(term=term, field=field):
                    sheet = self.base_sheet(ref=f"term-{field}-{term}")
                    apply(sheet, term)
                    result = self.refuse("check", sheet=sheet)
                    issues = str(result["details"]["issues"])
                    self.assertIn(field, issues)
                    self.assertIn(term, issues)
                    # R0 ruling on the design 3.4 table: rule 4 scans only
                    # question, header and why_user.consequence. Label,
                    # description and recommendation_reason are rule-5 surfaces,
                    # so a shared word is rejected by rule 4 on the first three
                    # fields and by rule 5 everywhere else.
                    rule4_field = field in ("问题", "标题", "后果") and term in _TECH_CHOICE
                    expected = "技术判断用词" if rule4_field else "内部术语"
                    self.assertIn(expected, issues)
        reason = self.base_sheet(ref="reason")
        reason["questions"][0]["recommendation_reason"] = "体积问题应由正文外置和回执收敛解决"
        result = self.refuse("check", sheet=reason)
        self.assertIn("正文外置", str(result["details"]["issues"]))
        forbidden = self.base_sheet(ref="forbidden")
        forbidden["questions"][0]["header"] = "把FIX-568并进来"
        result = self.refuse("check", sheet=forbidden)
        self.assertIn("内部标记", str(result["details"]["issues"]))
        named = self.base_sheet(ref="whitelist", question="热账本项目要留多久")
        self.ok("check", sheet=named, allowed_terms=["热账本项目"])

    # FIX-690 K4 (DEC-592 (1); P11): the deleted
    # test_fixed_display_name_terms_not_scanned_and_editable_fields_scanned
    # guarded only the F-02 template mask (the interpolation of the sheet's
    # display name into the template). With F-02 gone there is no masked
    # template; the surviving editable-field scanning rules are pinned by the
    # two vocabulary tests above. KI1 item 6 removed the unused
    # ``build_sheet`` argument itself.

    # ── old items stay readable without a review intercept ──────────────

    def test_old_item_revise_ignores_legacy_review_round(self):
        # FIX-690 K4 (DEC-592 (1); P11): the legacy item and the revise sheet
        # move off the deleted F-02 shape; the legacy review-round behaviour
        # under test is unchanged.
        questions = copy.deepcopy(FIXED_SHAPES["F-01"]["questions"])
        self.write_items(
            [
                self.old_item(
                    "Q-0001",
                    "fixed",
                    "F-01",
                    questions,
                    review={
                        "round": 1,
                        "path": "review.md",
                        "sha256": "0" * 64,
                        "conclusions": {"1": "review_technical"},
                    },
                )
            ]
        )
        sheet = build_sheet(
            "F-01", refs={"case": "Q-0001"}, why_user=supplied_why_user(1)
        )
        revised = copy.deepcopy(sheet)
        revised["questions"][0]["question"] = "这项交付要不要按您说的方向改？"
        changed = self.ok("revise", id="Q-0001", sheet=revised)
        self.assertEqual(changed["item"]["review_round"], 1)
        self.assertIsNone(changed["item"]["review"])
        self.assertEqual(changed["item"]["why_user"], supplied_why_user(1))
        # A legacy item carries no retained reasons, so no key can shift even
        # though question 1 changed (review R0 P3-2).
        self.assertEqual(changed["why_user_shifted_keys"], [])
        self.assertEqual(changed["trimmed_why_user_keys"], [])

    # ── the nine DOC-030 questions and the real plain-language Q-0044 ────

    def nine_q0042_first_sheet(self):
        return self.registry_sheet(
            ref="nine-q42-1",
            header="技术路线",
            category="what",
            no_answer="wait",
            recommended="分两步走",
            question=Q_0042_1_QUESTION,
            question_options=options(
                (
                    "分两步走",
                    "每一步都能单独退回；不引入外部依赖；第一步基本不改写入路径",
                    "第二步每追加一条证据，落盘的份数由 2 份升到 3 份，第三份在并存期结束后只压缩、不取消；"
                    "原规划里的决策账切换、把文本账本改成只读视图这两件事仍排在其后。",
                ),
                (
                    "只做第一步",
                    "写路径基本不动，风险最小；找得到、读得少的收益都拿到",
                    "热账本（还没归档、日常在读的那几本）仍然不能由日志重建，手工改动率仍然没有读数；"
                    "原规划里决策账切换的门槛评估顺延。",
                ),
                (
                    "数据库直接做权威",
                    "多条记录可以一步写全（要么全成、要么全不成），字段位置由表结构定死，可按时间点与记录间关系查询",
                    "必须一次性改造全部读写方，手工改动路径消失，文本账本降为由数据库生成的视图，"
                    "存量格式不规范的行与归档行都要迁移或另行裁决；迁移之后的退回代价没有验证过。",
                ),
                (
                    "采用现成版本化数据库",
                    "自带版本历史与跨机同步",
                    "要引入额外的二进制依赖，每个宿主环境都得能安装与升级；"
                    "候选产品之一是问题跟踪器，不承载证据记录与审查回执，它的导出文件明写不是权威也不是备份。",
                ),
            ),
            reason="试用实测表明现有日志无法重建账本，而带完整内容的日志要与新旧版本并存，分步走才能每一步都可退回；直接以数据库为权威的退回代价没有验证过。",
            why_user={
                "1": {
                    "criterion": "what",
                    "consequence": "先做第一步还是走完两步，会影响您什么时候能用上更省事的查读方式，以及以后改起来要多花多少力气。",
                }
            },
        )

    def nine_q0043_sheet(self):
        return self.registry_sheet(
            ref="nine-q43-1",
            header="状态输出",
            category="what",
            no_answer="proceed_by_recommendation",
            recommended="默认不变，启动说明改用精简参数",
            question=Q_0043_1_QUESTION,
            question_options=options(
                (
                    "默认不变，启动说明改用精简参数",
                    "不动任何既有命令的默认，依赖现有输出的脚本零影响；代理每次少读约 1.3 万字节",
                    "启动说明里有一处措辞变化；在终端直接运行这条命令的人仍看到全量。",
                ),
                (
                    "只把文本输出变短",
                    "终端里看到的更短；代理少读的字节与推荐项相同",
                    "解析默认文本输出的脚本会受影响，要先盘清有哪些。",
                ),
                (
                    "文本和数据输出都变短",
                    "代理少读的字节与推荐项相同，终端里看到的也更短",
                    "所有读默认输出的脚本都要适配，回归范围扩到会话启动时注入的状态摘要。",
                ),
                (
                    "默认和启动说明都不变",
                    "零风险",
                    "代理这条路径上的 16,115 字节不会降，精简参数在代理这条路径上用不上。",
                ),
            ),
            reason="推荐项不动任何既有命令的默认，却能让代理这条路径上的读数从 16,115 字节降到不超过 2,500 字节；改默认输出的两个备选都要先盘清机器消费者，收益相同而回归面更大。",
            why_user={
                "1": {
                    "criterion": "what",
                    "consequence": "默认输出保持不变，代理每次少读约 1.3 万字节，启动说明会有一处措辞变化。",
                }
            },
            reversible=True,
            in_scope=True,
        )

    def nine_question_sheets(self):
        return [
            (
                "Q-0039-1",
                self.registry_sheet(
                    ref="nine-q39-1",
                    header="第二步范围",
                    category="what",
                    no_answer="wait",
                    recommended="只切换新增证据记录",
                    question=Q_0039_1_QUESTION,
                    question_options=options(
                        (
                            "只切换新增证据记录",
                            "新增证据可由日志重建；手工改动率开始有读数，原规划的后续门槛可以评估；文本账本始终完整",
                            "每追加一条证据，落盘的份数由 2 份升到 3 份，第三份之后只压缩、不回落到 2 份；"
                            "审查回执仍会重复写多份，这次不合并。",
                        ),
                        (
                            "首批扩大到审查回执",
                            "审查回执也更早可重建",
                            "第一批就动到质量门的核心记录。",
                        ),
                        (
                            "第二步推迟",
                            "这次演进只做第一步，范围最小",
                            "证据记录仍然不可重建，原规划的后续门槛顺延。",
                        ),
                    ),
                    reason="原规划把决策账的正式切换留作另行裁决，这一步不越过它；范围收到最小，同时让新增证据先具备可重建性。",
                    why_user={
                        "1": {
                            "criterion": "what",
                            "consequence": "新增证据记录以后能不能重建、哪些记录先纳入，会影响您以后查记录时能不能找回来。",
                        }
                    },
                ),
                "term",
                "追加式事件日志",
            ),
            (
                "Q-0039-2",
                self.registry_sheet(
                    ref="nine-q39-2",
                    header="治理目录",
                    category="what",
                    no_answer="proceed_by_recommendation",
                    recommended="维持不进 Git，做导出包",
                    question=Q_0039_2_QUESTION,
                    question_options=options(
                        (
                            "维持不进 Git，做导出包",
                            "仓库保持干净，不暴露本地运行态；换工作目录、换机器有最小交接件；备份有规程",
                            "换机器、换工作目录仍读不到完整的运行态，挪出账本的大段证据正文也不随仓库走；导出包不是备份。",
                        ),
                        (
                            "维持不进 Git，不做导出包",
                            "少做一个交付项，收尾备份规程照旧",
                            "换机器、换工作目录没有任何交接件。",
                        ),
                        (
                            "治理目录放进 Git",
                            "换机器、换工作目录都能读到完整的运行态",
                            "待裁决事项含您的原话、取证目录约 1.3 GB，进入历史后不可撤回；与现行约定相反。",
                        ),
                    ),
                    reason="维持现状风险最小，导出包只读、对源目录零写入；放进 Git 有不可撤回的后果，不值得为交接便利去冒。",
                    why_user={
                        "1": {
                            "criterion": "what",
                            "consequence": "治理材料留在仓库外还是随仓库走，会影响换机器后能否读到完整记录，以及历史内容能否撤回。",
                        }
                    },
                    reversible=True,
                    in_scope=True,
                ),
                "term",
                "外置正文",
            ),
            (
                "Q-0039-3",
                self.registry_sheet(
                    ref="nine-q39-3",
                    header="体积提示口径",
                    category="what",
                    no_answer="proceed_by_recommendation",
                    recommended="这次不改",
                    question=Q_0039_3_QUESTION,
                    question_options=options(
                        ("这次不改", "不动一项您裁定的阈值", "每个版本仍会看到这条越线提示。"),
                        (
                            "改成按未索引的记录数",
                            "口径更对症",
                            "现在没有实测依据，要等 0.105.0 之后才能提；改的是您裁定的阈值。",
                        ),
                        (
                            "上调或取消专用阈值",
                            "提示消失或推迟出现",
                            "账本的增长不再有提示，被掩盖过去。",
                        ),
                    ),
                    reason="阈值是您裁定的，而且只是提示、不挡发布；更对症的口径要等实测之后才有依据，届时再单独提。",
                    why_user={
                        "1": {
                            "criterion": "what",
                            "consequence": "不改的话每个版本仍会看到越线提示；改口径后提示的出现时机和频率会变。",
                        }
                    },
                    reversible=True,
                    in_scope=True,
                ),
                "disclose",
                None,
            ),
            (
                "Q-0040-1",
                self.registry_sheet(
                    ref="nine-q40-1",
                    header="开工授权",
                    category="authorization",
                    no_answer="wait",
                    recommended="授权三个版本连续开工",
                    question=Q_0040_1_QUESTION,
                    question_options=options(
                        (
                            "授权三个版本连续开工",
                            "三个版本连续推进，每版之间不用再等一轮确认；每版仍受独立审查与发布审查把关，任何一版在合入前都可以单独停下",
                            "开工前不再单独停下来等您看一眼落地的规划与修订后的设计。",
                        ),
                        (
                            "只授权 0.104.0",
                            "先做一个版本看效果，后两个版本开工前再由您确认",
                            "多两轮确认，后两个版本相应推迟。",
                        ),
                        (
                            "先不开工",
                            "您可以先看落地的规划与修订后的设计再决定",
                            "多一轮确认，演进相应推迟。",
                        ),
                    ),
                    reason="两道前提只剩授权一项；技术路线与版本怎么分由您在前面的答复里确定，且每个版本发布前都有独立审查与发布审查把关。",
                    why_user={
                        "1": {
                            "criterion": "authorization",
                            "consequence": "授权后三个版本连续推进，不授权则停在规划阶段、不开工。",
                        }
                    },
                    reversible=True,
                    in_scope=False,
                ),
                "term",
                "只读检索索引",
            ),
            (
                "Q-0041-1",
                self.registry_sheet(
                    ref="nine-q41-1",
                    header="清理授权",
                    category="irreversible",
                    no_answer="wait",
                    recommended="按清单清理",
                    question=Q_0041_1_QUESTION,
                    question_options=options(
                        (
                            "按清单清理",
                            "腾出约 955 MB，清掉的内容按现有依据都可重新生成，其中包管理器内容缓存只按类别判定",
                            "以后若要复盘那次审计，需按锁文件重装依赖；删除本身不可恢复。",
                        ),
                        (
                            "不清理",
                            "取证现场原样保留",
                            "约 955 MB 可再生内容继续占用磁盘。",
                        ),
                    ),
                    reason=(
                        "清单里的每一项都核对过可再生依据：五份依赖包除一个测试结果缓存文件外"
                        "逐文件内容比对一致，且有锁文件可重装，字节码与测试缓存同级都有源文件；"
                        "包管理器内容缓存只按类别判定，题面已写明；运行日志是发布过程的痕迹，"
                        "保留不删；不可再生的内容一律不动。"
                    ),
                    why_user={
                        "1": {
                            "criterion": "irreversible",
                            "consequence": "按清单删除后这些内容不可恢复，同时能腾出约 955 MB 空间。",
                        }
                    },
                    reversible=False,
                    in_scope=False,
                ),
                "pass",
                None,
            ),
            ("Q-0042-1", self.nine_q0042_first_sheet(), "tech", "技术路线"),
            (
                "Q-0042-2",
                self.registry_sheet(
                    ref="nine-q42-2",
                    header="版本重排",
                    category="what",
                    no_answer="wait",
                    recommended="三个版本、原计划后移三位",
                    question=Q_0042_2_QUESTION,
                    question_options=options(
                        (
                            "三个版本、原计划后移三位",
                            "每个版本都能独立发布和退回；风险最高的事件日志单独占一版；原计划里两项提前到这次演进里交付，其中提示信号一项不再等原前提；子代理回传的长度约束先以规矩和上限的方式交付、不提前",
                            "原 0.104.0 那一批里让各宿主平台能力整齐对齐的部分，要晚三个版本才交付。",
                        ),
                        (
                            "并成两个版本",
                            "少占一个版本位，事件日志提前一版",
                            "事件日志与规则文档改版挤在同一版，发布前的守护指标一旦退步就分不清是哪一项引起的；风险最高的改动没有单独的发布与退回窗口。",
                        ),
                        (
                            "保持原顺序",
                            "原计划完全不受影响",
                            "这次演进排到原计划之后，优先推进的要求落空；"
                            "您提过的三件烦心事（记录与查找吃力、压缩后改善不明显、治理文档越积越多还带进无关内容）要等原计划做完才开始解决。",
                        ),
                    ),
                    reason="这是您要求的优先推进在版本计划上的落实：原计划除由这次演进接手的三项外整体后移，风险最高的改动单独一版，出问题时能直接归因。",
                    why_user={
                        "1": {
                            "criterion": "what",
                            "consequence": "这次演进占用哪几个版本位，会影响原计划推迟多久、哪些已经说好的事更晚上线。",
                        }
                    },
                    reversible=True,
                    in_scope=True,
                ),
                "tech",
                "状态输出",
            ),
            (
                "Q-0042-3",
                self.registry_sheet(
                    ref="nine-q42-3",
                    header="记录粒度",
                    category="what",
                    no_answer="wait",
                    recommended="不减字段，按类型定保留",
                    question=Q_0042_3_QUESTION,
                    question_options=options(
                        (
                            "不减字段，按类型定保留",
                            "对过程的检查与保护不减弱，除上述两类机器记录外事后回查完整；热账本按记录类型归档",
                            "热账本的体积降幅取决于正文外置，不取决于记录粒度；"
                            "上述两类机器记录不再有逐次历史——这来自 0.104.0 的落盘瘦身，选本项或备选一都会带上。",
                        ),
                        (
                            "工作状态类记录不归档",
                            "导航与推荐快照不必先查归档，在热账本里就能直接读到",
                            "热账本里这类行只增不减，热账本的体积压力随之增加；上述两类机器记录同样不再有逐次历史。",
                        ),
                        (
                            "允许减字段并销毁",
                            "低后果记录更短，账本更小",
                            "精简期间没写的记录、减字段后少写的字段，以及到期被销毁的记录，事后都找不回来，"
                            "这些都不可恢复，规则即使改回也补不回。",
                        ),
                        (
                            "不减字段，机器记录照旧逐次落盘",
                            "保留规则与推荐项相同，且不失去任何逐次记录",
                            "锁类回执与「没有发现问题」记录继续堆积，落盘瘦身的效果打折（锁类回执约占总回执的 67%）。",
                        ),
                    ),
                    reason="实测说明按优先级精简几乎省不下体积，而减字段会让没写的记录永久缺失；体积问题应由正文外置和回执收敛解决。",
                    why_user={
                        "1": {
                            "criterion": "what",
                            "consequence": "少写部分逐次记录会让您以后回查不到操作经过，但不减字段则保留完整记录。",
                        }
                    },
                    reversible=False,
                    in_scope=False,
                ),
                "term",
                # The question itself names several internal terms; long-word
                # order reports 落盘瘦身 first.
                "落盘瘦身",
            ),
            ("Q-0043-1", self.nine_q0043_sheet(), "tech", "结构化数据"),
        ]

    def test_nine_questions_inline_regression(self):
        cases = self.nine_question_sheets()
        self.assertEqual(len(cases), 9)
        for name, sheet, expected, term in cases:
            with self.subTest(question=name):
                # The old structural rules let all nine through; the new gate is
                # what changes the outcome.
                self.assertEqual(check_sheet(sheet), [])
                review = review_registration(sheet)
                if expected == "pass":
                    self.assertEqual(review["issues"], [])
                    self.assertEqual(review["disclosures"], [])
                    self.ok("check", sheet=sheet)
                    self.ok("new", sheet=sheet)
                elif expected == "disclose":
                    self.assertEqual(review["issues"], [])
                    self.assertEqual(len(review["disclosures"]), 1)
                    self.assertEqual(review["disclosures"][0]["question"], 1)
                    self.assertEqual(
                        review["disclosures"][0]["reason"], "status_quo_no_new_visible_consequence"
                    )
                else:
                    self.assertTrue(review["issues"])
                    self.assertEqual(review["disclosures"], [])
                    issues = str(review["issues"])
                    self.assertIn(term, issues)
                    self.assertIn(
                        "内部术语" if expected == "term" else "技术判断用词", issues
                    )
        rejected = [name for name, _, expected, _ in cases if expected != "pass"]
        self.assertEqual(len(rejected), 8)
        self.assertEqual(len([1 for name in rejected if name.startswith("Q-0039")]), 3)

    def q0044_sheets(self):
        first = self.registry_sheet(
            ref="Q-0044-1",
            header="做几步",
            category="what",
            no_answer="wait",
            recommended="两步都做",
            question=Q_0044_1_QUESTION,
            question_options=options(
                (
                    "两步都做",
                    "找得到、读得少；新增的记录丢了能重建；每一步都能单独退回，不需要额外安装任何第三方软件",
                    "第二步起每新增一条证据记录多保存一份（由 2 份变 3 份，第三份之后压缩成短凭证）；"
                    "原规划里更换决策记录方式等事情仍排在其后。",
                ),
                (
                    "只做第一步",
                    "几乎不改现有的保存方式，风险最小；找得到、读得少的收益都拿到；原规划腾出一个版本位",
                    "记录丢了仍然不能重建；仍然量不出有多少记录改动是绕开工具手工做的；"
                    "原规划里更换决策记录方式的时间顺延。",
                ),
            ),
            reason=Q_0044_1_REASON,
            why_user={
                "1": {
                    "criterion": "what",
                    "consequence": "先做一步还是做两步，会影响您什么时候用上更省事的查找方式，以及新记录丢了能不能重建。",
                }
            },
        )
        second = self.registry_sheet(
            ref="Q-0044-2",
            header="记录保存",
            category="irreversible",
            no_answer="wait",
            recommended="这两类不再逐条保存",
            question=Q_0044_2_QUESTION,
            question_options=options(
                (
                    "这两类不再逐条保存",
                    "回执不再堆积（加锁回执一项就约占全部回执的三分之二），记录明显变瘦；其余所有记录一条不少",
                    "这两类不再有逐条的历史，没写的记录事后找不回来，以后查不到某一次加锁的回执。",
                ),
                (
                    "照旧逐条保存",
                    "所有记录照旧逐条留痕，不失去任何记录",
                    "回执继续堆积，记录瘦身的效果打折。",
                ),
            ),
            reason=Q_0044_2_REASON,
            why_user={
                "1": {
                    "criterion": "irreversible",
                    "consequence": "选不再逐条保存后，这两类操作的历史以后找不回来；选照旧保存，记录会继续变大。",
                }
            },
            reversible=False,
            in_scope=False,
        )
        return first, second

    def test_rewritten_plain_questions_pass(self):
        start_authorization = self.registry_sheet(
            ref="rewrite-q40",
            header="开工授权",
            category="authorization",
            no_answer="wait",
            recommended="授权三个版本连续开工",
            question=(
                "规划已经过独立复核并合入远端主干，要不要一次授权按新排法连续开工 "
                "0.104.0、0.105.0、0.106.0 三个版本？授权后从包含已核验补丁的远端主干取基线，"
                "另开独立分支与独立工作目录推进；每个版本都经独立审查与发布审查，"
                "合入远端主干并发布、同步、清理之后才开下一版；您随时可以叫停。"
                "不答复就停在规划阶段：规划照常入主干，但不开工。怎么定？"
            ),
            question_options=options(
                (
                    "授权三个版本连续开工",
                    "三个版本连续推进，每版之间不用再等一轮确认；每版仍受独立审查与发布审查把关，任何一版在合入前都可以单独停下",
                    "开工前不再单独停下来等您看一眼落地的规划与修订后的设计。",
                ),
                (
                    "只授权 0.104.0",
                    "先做一个版本看效果，后两个版本开工前再由您确认",
                    "多两轮确认，后两个版本相应推迟。",
                ),
                (
                    "先不开工",
                    "您可以先看落地的规划与修订后的设计再决定",
                    "多一轮确认，演进相应推迟。",
                ),
            ),
            reason="两道前提只剩授权一项，且每个版本发布前都有独立审查与发布审查把关。",
            why_user={
                "1": {
                    "criterion": "authorization",
                    "consequence": "授权后三个版本连续推进，不授权则停在规划阶段、不开工。",
                }
            },
            reversible=True,
            in_scope=False,
        )
        scope_choice = self.registry_sheet(
            ref="rewrite-q42-1",
            header="先做一步还是走两步",
            category="what",
            no_answer="wait",
            recommended="两步都做",
            question=(
                "这次改进做到哪一步：只做第一步，还是两步都做？"
                "第一步先把找起来费劲、每次读得多的毛病解决掉；"
                "第二步再让新写下的记录丢了也能重建。"
                "只做第一步最稳妥，但记录丢了仍然不能重建；"
                "两步都做，每新增一条记录要多保存一份，好处是新记录丢了能重建，而且每一步都能单独退回。"
                "不答复就停在规划阶段，不动工。怎么定？"
            ),
            question_options=options(
                (
                    "两步都做",
                    "找东西更快、每次少读一些；以后新写下的记录丢了也能重建；每一步都能单独退回",
                    "每新增一条记录要多保存一份。",
                ),
                (
                    "只做第一步",
                    "改动最小，风险最小；找东西更快、每次少读一些",
                    "新记录丢了仍然不能重建。",
                ),
            ),
            reason="按现有实测，分两步做才能每一步都可退回。",
            why_user={
                "1": {
                    "criterion": "what",
                    "consequence": "先做第一步还是走完两步，会影响您什么时候能用上更省事的查读方式，以及以后改起来要多花多少力气。",
                }
            },
        )
        q0044_first, q0044_second = self.q0044_sheets()
        # Q-0042-3's irreversible part is exactly the real Q-0044-2 rewrite
        # recorded after DEC-576/DEC-579, so the same plain text is reused.
        irreversible_part = copy.deepcopy(q0044_second)
        irreversible_part["refs"] = {"case": "rewrite-q42-3"}
        sheets = [
            ("Q-0040-1 plain", start_authorization),
            ("Q-0041-1 original", self.nine_question_sheets()[4][1]),
            ("Q-0042-1 scope only", scope_choice),
            ("Q-0042-3 irreversible part", irreversible_part),
            ("Q-0044-1 real plain", q0044_first),
            ("Q-0044-2 real plain", q0044_second),
        ]
        for name, sheet in sheets:
            with self.subTest(question=name):
                self.assertEqual(check_sheet(sheet), [])
                review = review_registration(sheet)
                self.assertEqual(review["issues"], [], name)
                self.assertEqual(review["disclosures"], [], name)
                self.ok("check", sheet=sheet)
                created = self.ok("new", sheet=sheet)["item"]
                self.assertEqual(created["state"], "registered")
                self.assertTrue(created["why_user"])

    # ── read side, old ledgers and integrity ─────────────────────────────

    def old_ledger(self):
        # FIX-690 K4 (DEC-592 (1); P11): the four former F-02 fixtures now use
        # a surviving fixed shape; the read-side contract under test (sources,
        # shapes, states, fingerprints) is unchanged.
        navigation = copy.deepcopy(FIXED_SHAPES["F-03"]["questions"])
        fixed_f03 = copy.deepcopy(FIXED_SHAPES["F-03"]["questions"])
        f04 = copy.deepcopy(FIXED_SHAPES["F-04"]["questions"])
        f05 = copy.deepcopy(FIXED_SHAPES["F-05"]["questions"])
        f07 = copy.deepcopy(FIXED_SHAPES["F-07"]["questions"])
        f01 = copy.deepcopy(FIXED_SHAPES["F-01"]["questions"])
        history = [
            {
                "at": "2026-12-15T08:32:00+00:00",
                "result": "answered",
                "raw_reply": "已答复",
            }
        ]
        return [
            self.old_item("Q-0001", "navigation", "F-03", navigation, blocking=True),
            self.old_item(
                "Q-0002", "navigation", "F-03", copy.deepcopy(navigation), state="answered",
                answers={"1": "按建议继续"}, history=history, last_result="answered",
            ),
            self.old_item("Q-0003", "navigation", "F-03", copy.deepcopy(navigation), state="parked"),
            self.old_item("Q-0004", "fixed", "F-03", fixed_f03),
            self.old_item(
                "Q-0005",
                "fixed",
                "F-04",
                f04,
                blocking=True,
                review={
                    "round": 1,
                    "path": "review.md",
                    "sha256": "0" * 64,
                    "conclusions": {"1": "review_pass"},
                },
            ),
            self.old_item(
                "Q-0006",
                "fixed",
                "F-04",
                copy.deepcopy(f04),
                state="asked",
                awaiting_result=True,
                last_asked_at="2026-12-16T09:50:00+00:00",
                last_result="unanswered",
            ),
            self.old_item(
                "Q-0007",
                "fixed",
                "F-04",
                copy.deepcopy(f04),
                state="answered",
                answers={"1": "缩小范围"},
                history=history,
                last_result="answered",
            ),
            self.old_item("Q-0008", "fixed", "F-04", copy.deepcopy(f04)),
            self.old_item(
                "Q-0009",
                "fixed",
                "F-05",
                f05,
                state="asked",
                awaiting_result=True,
                last_asked_at="2026-12-16T09:52:00+00:00",
            ),
            self.old_item("Q-0010", "fixed", "F-07", f07),
            self.old_item("Q-0011", "fixed", "F-07", copy.deepcopy(f07), state="parked"),
            self.old_item(
                "Q-0012",
                "ad_hoc",
                None,
                f01,
                state="provisional",
                blocking=True,
                assumption={
                    "assumption": "A concrete scoped record with verification for assumption",
                    "basis": "A concrete scoped record with verification for basis",
                    "reversibility": "A concrete scoped record with verification for reversibility",
                    "validation": "A concrete scoped record with verification for validation",
                    "rollback": "A concrete scoped record with verification for rollback",
                },
                link={"type": "assumption", "id": "Q-0012"},
            ),
            self.old_item("Q-0013", "ad_hoc", None, copy.deepcopy(f01), state="parked"),
            self.old_item("Q-0014", "ad_hoc", None, copy.deepcopy(f01)),
        ]

    def test_old_ledger_read_fixtures_by_register_shapes(self):
        items = self.old_ledger()
        shapes = [(item["source"], item["shape"]) for item in items]
        self.assertEqual(shapes.count(("navigation", "F-03")), 3)
        self.assertEqual(shapes.count(("fixed", "F-03")), 1)
        self.assertEqual(shapes.count(("fixed", "F-04")), 4)
        self.assertEqual(shapes.count(("fixed", "F-05")), 1)
        self.assertEqual(shapes.count(("fixed", "F-07")), 2)
        self.assertEqual(shapes.count(("ad_hoc", None)), 3)
        self.assertIn("asked", [item["state"] for item in items])
        self.write_items(items)
        loaded = _load(self.path)["items"]
        self.assertEqual([item["id"] for item in loaded], [item["id"] for item in items])
        for item in loaded:
            # Protective assertion: the current algorithm already equals the
            # 0.103.3 formula, so this holds before and after the change.
            self.assertEqual(item["question_sha256"], legacy_fingerprint(item["questions"]))
            self.assertNotIn("why_user", item)
            self.assertNotIn("why_user_sha256", item)
        code, listed = question_batch(self.root, "list", now=self.date)
        self.assertEqual(code, 0)
        self.assertEqual([item["id"] for item in listed["items"]], [item["id"] for item in items])
        expected = {
            "registered": len([i for i in items if i["state"] == "registered"]),
            "asked": len([i for i in items if i["state"] == "asked"]),
            "provisional": len([i for i in items if i["state"] == "provisional"]),
            "parked": len([i for i in items if i["state"] == "parked"]),
        }
        summary = pending_questions_summary(self.root)
        self.assertEqual(summary["state"], "ok")
        self.assertEqual(summary["by_state"], expected)
        self.assertEqual(summary["total"], sum(expected.values()))
        failures, warnings = check_question_channel(self.root, now=self.date)
        self.assertEqual(failures, [])
        self.assertEqual(warnings, [])
        process = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-X",
                "utf8",
                str(INFRA / "verify_workflow.py"),
                "--project-root",
                str(self.root),
                "question-batch",
                "list",
                "--json",
            ],
            capture_output=True,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(
            [item["id"] for item in json.loads(process.stdout)["items"]],
            [item["id"] for item in items],
        )

    def retired_ledger(self):
        """A 0.103.3-shaped register: retired F-02 items plus current shapes.

        FIX-690 K4R / K-07: the fixed table constrains new writes only, so the
        reader must keep these historical items and mark their shape as retired.
        """
        f02 = retired_f02_questions()
        f01 = copy.deepcopy(FIXED_SHAPES["F-01"]["questions"])
        f05 = copy.deepcopy(FIXED_SHAPES["F-05"]["questions"])
        history = [{"at": "2026-12-15T08:32:00+00:00", "result": "answered", "raw_reply": "已答复"}]
        return [
            self.old_item(
                "Q-0001", "fixed", "F-02", copy.deepcopy(f02), state="answered",
                answers={"1": "您介入定方向", "2": "不接受"}, history=history,
                last_result="answered",
            ),
            self.old_item(
                "Q-0002", "fixed", "F-02", copy.deepcopy(f02), state="asked",
                awaiting_result=True, last_asked_at="2026-12-16T09:50:00+00:00",
                last_result="unanswered", why_user=supplied_why_user(2),
            ),
            self.old_item("Q-0003", "fixed", "F-01", f01),
            self.old_item(
                "Q-0004", "fixed", "F-05", f05, state="answered",
                answers={"1": "升级"}, history=history, last_result="answered",
            ),
            self.old_item("Q-0005", "ad_hoc", None, copy.deepcopy(f01), conflict_count=2),
            self.old_item("Q-0006", "fixed", "F-02", copy.deepcopy(f02)),
        ]

    def test_retired_shape_items_are_readable_and_marked(self):
        # FIX-690 K4R / K-07 (DEC-592 (1); DEC-639; DEC-640; P11): historical
        # F-02 items stay readable; the marker is derived and never written back.
        items = self.retired_ledger()
        self.write_items(items)
        before = self.path.read_bytes()
        code, listed = question_batch(self.root, "list", now=self.date)
        self.assertEqual(code, 0, listed)
        rows = {row["id"]: row for row in listed["items"]}
        for qid in ("Q-0001", "Q-0002", "Q-0006"):
            self.assertTrue(rows[qid]["shape_retired"])
            self.assertEqual(rows[qid]["shape_notice"], "该提问形状已取消")
        self.assertNotIn("shape_retired", rows["Q-0003"])
        self.assertNotIn("shape_retired", rows["Q-0005"])
        # The public CLI must list the same register and exit 0.
        process = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-X",
                "utf8",
                str(INFRA / "verify_workflow.py"),
                "--project-root",
                str(self.root),
                "question-batch",
                "list",
                "--json",
            ],
            capture_output=True,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        cli_rows = {row["id"]: row for row in json.loads(process.stdout)["items"]}
        for qid in ("Q-0001", "Q-0002", "Q-0006"):
            self.assertEqual(cli_rows[qid]["shape_notice"], "该提问形状已取消")
        state, loaded, error = _read_pending_questions(self.root)
        self.assertEqual((state, error), ("ok", None))
        self.assertEqual([item["id"] for item in loaded], [item["id"] for item in items])
        failures, warnings = check_question_channel(self.root, now=self.date)
        self.assertEqual(failures, [])
        self.assertTrue(any("Q-0002" in text and "该提问形状已取消" in text for text in warnings))
        self.assertTrue(any("Q-0006" in text and "该提问形状已取消" in text for text in warnings))
        self.assertFalse(any("Q-0001" in text for text in warnings))
        self.assertEqual(self.path.read_bytes(), before)

    def test_retired_shape_item_operations_offer_the_way_out(self):
        # FIX-690 K4R / K-07 (DEC-592 (1); DEC-639; DEC-640; P11): answer and
        # revise are refused, ask is refused, withdraw (with a reason) works.
        self.write_items(self.retired_ledger())
        expected = ("该提问形状已取消", "自动换做法", "重新登记")
        result = self.refuse(
            "record", id="Q-0002", result="answered",
            answers={1: "您介入定方向", 2: "不接受"}, raw_reply="答复",
        )
        self.assertEqual(result["details"]["cause_key"], "question_state_invalid")
        for text in expected:
            self.assertIn(text, result["error"])
        self.assertIn("可用撤回", result["error"])
        # K4R review N-4: a terminal item cannot be withdrawn, so its notice
        # must not offer the withdrawal way out.
        result = self.refuse("ask", ids=["Q-0001"])
        self.assertEqual(result["details"]["cause_key"], "question_state_invalid")
        self.assertIn("该提问形状已取消", result["error"])
        self.assertNotIn("可用撤回", result["error"])
        result = self.refuse("ask", ids=["Q-0006"])
        self.assertEqual(result["details"]["cause_key"], "question_state_invalid")
        for text in expected:
            self.assertIn(text, result["error"])
        self.assertIn("可用撤回", result["error"])
        draft = {
            "source": "fixed",
            "shape": "F-02",
            "questions": retired_f02_questions(),
            "refs": {"case": "Q-0006"},
        }
        result = self.refuse("revise", id="Q-0006", sheet=draft)
        self.assertEqual(result["details"]["cause_key"], "question_state_invalid")
        for text in expected:
            self.assertIn(text, result["error"])
        self.assertIn("可用撤回", result["error"])
        row = self.ok(
            "record", id="Q-0006", result="withdrawn", raw_reply="形状已取消，撤回"
        )["item"]
        self.assertEqual(row["state"], "withdrawn")
        self.assertEqual(row["raw_reply"], "形状已取消，撤回")
        self.assertTrue(row["shape_retired"])
        # The derived marker stays out of the register bytes even after a write.
        stored = self.path.read_bytes()
        self.assertNotIn(b"shape_retired", stored)
        self.assertNotIn(b"shape_notice", stored)

    def test_cancelled_shape_new_registration_is_refused_with_the_notice(self):
        # FIX-690 K4R / K-07(4); K4R review N-5: one predicate covers every
        # source, so a new sheet carrying the cancelled shape is refused with
        # the same cancellation notice and the way out.
        for source in ("fixed", "navigation", "ad_hoc"):
            with self.subTest(source=source):
                questions = retired_f02_questions()
                for question in questions:
                    question["declarations"] = {"reversible": False, "in_scope": False}
                sheet = {
                    "source": source,
                    "shape": "F-02",
                    "questions": questions,
                    "refs": {"case": f"retired-new-{source}"},
                    "why_user": supplied_why_user(2),
                }
                result = self.refuse("new", sheet=sheet)
                self.assertEqual(result["details"]["cause_key"], "question_sheet_invalid")
                issues = " ".join(result["details"]["issues"])
                for text in ("该提问形状已取消", "自动换做法", "重新登记"):
                    self.assertIn(text, issues)

    def test_derived_marks_are_recomputed_on_every_read(self):
        # K4R review N-6: the marker is strictly derived; stray keys in the
        # register are dropped on read and never mark a current shape retired.
        # K4R2 review R-N4 (FIX-690 KI2): ask a CURRENT-shape item first — the
        # retired marker must not stop the q/a path for current shapes (the
        # old coverage only inferred this from the missing list marker).
        items = self.retired_ledger()
        current = next(item for item in items if item["id"] == "Q-0003")
        current["shape_retired"] = True
        current["shape_notice"] = "stale"
        self.write_items(items)
        self.ok("ask", ids=["Q-0003"])
        code, listed = question_batch(self.root, "list", now=self.date)
        self.assertEqual(code, 0, listed)
        rows = {row["id"]: row for row in listed["items"]}
        self.assertNotIn("shape_retired", rows["Q-0003"])
        self.assertNotIn("shape_notice", rows["Q-0003"])
        row = self.ok("record", id="Q-0003", result="withdrawn")["item"]
        self.assertEqual(row["state"], "withdrawn")
        stored = self.path.read_bytes()
        self.assertNotIn(b"shape_retired", stored)
        self.assertNotIn(b"shape_notice", stored)

    def test_retired_read_compatibility_keeps_structural_refusals(self):
        # K4R review N-10: read-side shape compatibility must not swallow
        # structural errors; each one still rejects the whole register.
        # K4R2 review R-N3 (FIX-690 KI2): the missing-key case drops a key
        # from a RETIRED-shape item (Q-0001, F-02) — the compatibility path
        # itself must still enforce the structural contract, not only the
        # current shapes (the old case used current-shape Q-0003).
        self.write_items(self.retired_ledger())
        code, listed = question_batch(self.root, "list", now=self.date)
        self.assertEqual(code, 0, listed)
        cases = {
            "non_object": lambda items: items.insert(1, "not-an-item"),
            "missing_key": lambda items: items[0].pop("state"),
            "duplicate_id": lambda items: items[1].update(id=items[0]["id"]),
            "fingerprint": lambda items: items[0].update(question_sha256="0" * 64),
        }
        for name, corrupt in cases.items():
            with self.subTest(case=name):
                items = self.retired_ledger()
                corrupt(items)
                self.write_items(items)
                result = self.refuse("list")
                self.assertEqual(result["details"]["cause_key"], "question_file_invalid")

    def test_fingerprint_and_old_reader_new_item_compat(self):
        # FIX-690 K4 (DEC-592 (1); P11): the old-reader fixture uses a
        # surviving fixed shape; the fingerprint and legacy-read contract is
        # unchanged.
        old_questions = copy.deepcopy(FIXED_SHAPES["F-05"]["questions"])
        self.write_items([self.old_item("Q-0001", "fixed", "F-05", old_questions)])
        new_fixed = build_sheet("F-01", refs={"case": "new-fixed"}, why_user=supplied_why_user(1))
        new_adhoc = self.base_sheet(ref="new-adhoc")
        self.ok("new", sheet=new_fixed)
        self.ok("new", sheet=new_adhoc)
        loaded = _load(self.path)["items"]
        self.assertEqual([item["id"] for item in loaded], ["Q-0001", "Q-0002", "Q-0003"])
        self.assertNotIn("why_user", loaded[0])
        for item in loaded[1:]:
            self.assertEqual(item["why_user_sha256"], legacy_why_user_digest(item["why_user"]))
            # Protective assertion: both versions use the same questions-only
            # formula; the test spells it out rather than calling ``_json``.
            self.assertEqual(item["question_sha256"], legacy_fingerprint(item["questions"]))
            self.assertEqual(_fingerprint(item["questions"]), legacy_fingerprint(item["questions"]))
        # The 0.103.3 reader only takes the four sheet keys and never checks
        # ``why_user``; this fixture reproduces that read path.
        for item in loaded:
            legacy_sheet = {key: item.get(key) for key in ("source", "shape", "questions", "refs")}
            self.assertEqual(check_sheet(legacy_sheet, item["allowed_terms"]), [])
            self.assertEqual(_fingerprint(item["questions"]), item["question_sha256"])
        duplicate = self.refuse(
            "new", sheet=build_sheet("F-05", refs={"case": "Q-0001"}, why_user=supplied_why_user(1))
        )
        self.assertEqual(duplicate["details"]["existing_id"], "Q-0001")

    def test_why_user_integrity_partial_and_dual_removal(self):
        created = self.ok("new", sheet=self.base_sheet(ref="integrity"))["item"]
        self.assertEqual(created["id"], "Q-0001")
        original = self.path.read_bytes()
        for edit in (
            lambda items: items[0].pop("why_user_sha256"),
            lambda items: items[0].pop("why_user"),
            lambda items: items[0]["why_user"]["1"].update(
                consequence="改过的一句用户可见后果，至少八个字。"
            ),
        ):
            with self.subTest(edit=edit):
                self.path.write_bytes(original)
                self.rewrite_items(edit)
                result = self.refuse("list")
                self.assertEqual(result["details"]["cause_key"], "question_file_invalid")
        self.path.write_bytes(original)
        self.rewrite_items(lambda items: (items[0].pop("why_user"), items[0].pop("why_user_sha256")))
        listed = self.ok("list")["items"]
        self.assertEqual(listed[0]["id"], "Q-0001")
        self.assertNotIn("why_user", listed[0])
        self.assertNotIn("why_user_sha256", listed[0])

    def test_old_ledger_read_and_ask_payload_unchanged(self):
        legacy_questions = copy.deepcopy(FIXED_SHAPES["F-01"]["questions"])
        legacy_questions[0]["question"] = "治理记录里的热账本要不要现在归档？"
        self.write_items(
            [
                self.old_item("Q-0001", "fixed", "F-01", legacy_questions, refs={"case": "legacy"}),
            ]
        )
        new_sheet = build_sheet("F-01", refs={"case": "new"}, why_user=supplied_why_user(1))
        created = self.ok("new", sheet=new_sheet)["item"]
        self.assertEqual(created["id"], "Q-0002")
        loaded = self.ok("list")["items"]
        self.assertEqual([item["id"] for item in loaded], ["Q-0001", "Q-0002"])
        self.assertNotIn("why_user", loaded[0])
        self.assertEqual(loaded[1]["why_user"], supplied_why_user(1))
        asked = self.ok("ask", ids=["Q-0001", "Q-0002"])
        self.assertEqual(
            asked["questions"], legacy_questions + new_sheet["questions"]
        )
        for question in asked["questions"]:
            self.assertNotIn("why_user", question)
            self.assertNotIn("why_user_sha256", question)
        self.ok("record", id="Q-0001", result="not_sent")
        after = _load(self.path)["items"]
        self.assertEqual(after[0]["state"], "registered")
        self.assertEqual(after[1]["state"], "asked")
        self.assertEqual(after[1]["why_user"], supplied_why_user(1))
        self.assertEqual(after[1]["why_user_sha256"], legacy_why_user_digest(supplied_why_user(1)))
        summary = pending_questions_summary(self.root)
        self.assertEqual(summary["state"], "ok")
        self.assertEqual(summary["total"], 2)
        failures, warnings = check_question_channel(self.root, now=self.date)
        self.assertEqual(failures, [])
        self.assertEqual(warnings, [])

    # ── the two documents this change is allowed to edit ─────────────────

    def test_protocol_and_review_docs_updated(self):
        skill = (ROOT / "skills/design-review/SKILL.md").read_text(encoding="utf-8")
        # FIX-708 R3 (design §4.1-§4.2; DEC-640): the Design Reviewer no longer
        # reviews question sheets per question, so the whole section is gone.
        for removed in ("提问单复核", "只看六件事", "复核回执逐问写明"):
            with self.subTest(removed=removed):
                self.assertNotIn(removed, skill)
        for rule in (
            "独立验证边界与失败条件",
            "用真实样本挑战最可能造成后果的假设",
            "Design Reviewer",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, skill)
        role = (ROOT / "agents/design-reviewer.md").read_text(encoding="utf-8")
        for removed in ("或送审提问单时", "复核回执逐问写明"):
            with self.subTest(removed=removed):
                self.assertNotIn(removed, role)
        for rule in (
            "unresolved_blockers=0",
            "APPROVED_WITH_NOTES",
            "design-review",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, role)
        # behavior-protocol.md is edited by FIX-687 itself; this test pins both
        # the S38 legacy contract and the machine-check sentence appended to the
        # M5.3 question-sheet paragraph.
        protocol = (
            ROOT / "skills/software-project-governance/references/behavior-protocol.md"
        ).read_text(encoding="utf-8")
        # FIX-708 R1 (design §4.1; DEC-640/P11): the per-question reviewer
        # wording review is cancelled, so "等不到复核人" is gone; the
        # channel-failure clause now reads "命令不可用或清单损坏".
        for rule in (
            "每问属于四类之一",
            "两个声明：可逆、在已授权范围内",
            "命令不可用或清单损坏",
            "还机检三件事",
            "`why_user` 按问号键控",
            "机检提示降为披露",
            "理由字段（`why_user`）写成技术选型、实现路径",
            "不再设人工措辞复核",
            # FIX-708 R12N R3-N-2 (DEC-640/P11): build_sheet no longer presets
            # why_user, so the M5.3 paragraph must say fixed shapes fill it too.
            "`why_user` 每张单逐问自填，固定形状不例外",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, protocol)


if __name__ == "__main__":
    unittest.main()
