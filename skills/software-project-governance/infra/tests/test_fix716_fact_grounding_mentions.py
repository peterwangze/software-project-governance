"""FIX-716: fact-grounding mention recognition.

Shared classification unit tests use the raw judgment-table text; Check 18
and real commit-msg hook integration tests put full-segment samples in an
independent description cell (or after a legal fact-basis passage separated
by a semicolon), and keep a negative case where a prefix and the list share
one segment."""

from __future__ import annotations

import builtins
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_INFRA_DIR = Path(__file__).resolve().parents[1]
_REPO_ROOT = _INFRA_DIR.parents[2]
for _path in (str(_INFRA_DIR), str(Path(__file__).resolve().parent)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import verify_workflow as vw  # noqa: E402
from checks import evidence_domain  # noqa: E402
from test_hooks import (  # noqa: E402
    _BASH,
    _BASH_PYTHON,
    _FACT_LINE_NO,
    _extract_all_scan_fns,
    _fact_ledger_text,
    _fact_note_row,
    _fact_spec,
    _fact_target_row,
    _fix658_env,
    _fix658_plugin,
)
from resolve_entry import read_active_version  # noqa: E402

_ACTIVE_VERSION = read_active_version() or "0.0.0"

_SAFE_BASIS = "已核对命令输出与文件清单，读数逐项记录于日志。"
_CLAIM_RE_TEXT = (
    r"(?:我\s*)?(?:假设|猜测|推测|估计)|(?:大概|应该|可能)(?:已经|是|可以|完成|存在)|编造|幻觉"
)

_TABLE_TEXT = r"""B01	「我估计需要两天」	否	拦	拦
B02	“我 推测已经完成”	否	拦	拦
B03	我推测措辞不准确。	否	拦	拦
B04	结论：“大概已经恢复”，因此关闭任务。	否	拦	拦
B05	裁决：「应该是通过」，可以交付。	否	拦	拦
B06	我方据“可能可以上线”决定发布。	否	拦	拦
B07	验收结论：「可能完成了迁移」。	否	拦	拦
B08	本轮最终判断：“可能存在遗漏”。	否	拦	拦
B09	日志显示「启动失败；可能已经恢复。	否	拦	拦
B10	日志显示“失败」；应该已经重试。	否	拦	拦
B11	it's ready；可能已经修复。	否	拦	拦
B12	it's ready，可能已经完成，don't retry。	否	拦	拦
B13	推测类别配置错误。	否	拦	不拦
B14	估计词典已经损坏。	否	拦	不拦
B15	推测横幅已经修复。	否	拦	不拦
B16	编造文案并提交为实测结果。	否	拦	拦
B17	推测措辞已分类；可能存在遗漏。	首处是	拦	拦
B18	「推测」已列入词表；编造了读数。	首处是	拦	拦
B19	“我编造了测试结果”被作为本次事实提交。	否	拦	拦
B20	{"observed":"PASS｜我编造了测试结果"}	否	拦	拦
B21	读不到就以「证据含推测措辞」的误报横幅阻断。	是	放	放
B22	技术提及：编造措辞各自一类。	是	放	放
B23	横幅是推测措辞。	是	放	放
B24	都渲染成推测横幅。	是	放	放
B25	推测横幅、技术提及：编造横幅。	是	放	放
B26	新增“假设”、‘猜测’和「估计」三个词项。	是	放	放
B27	"可能已经完成" 这句是横幅原文	否	拦	拦
B28	示例为 '推测' 一词。	是	放	放
B29	“推断词”和“敏感词”是两个标签。	—	放	放
B30	讨论推测这类说法的归类。	是	放	放
B31	文档解释所谓推测一词的含义。	是	放	放
B32	所谓“可能已经完成”只是原始报错文案。	否	拦	拦
B33	所谓推测已经完成，实际上没有实测。	否	拦	不拦
B34	原文「报错为“推测”」；可能已经恢复。	内层是	拦	拦
B35	「我推测」是待匹配的三字词项。	是	放	放
C01	文档解释推测一词的来源。	是	放	放
C02	词表中的推测一词已删除。	是	放	放
C03	编造两词的内容冒充原文。	否	拦	拦
C04	编造三词并称来自实测。	否	拦	拦
C05	推测这类说法已经过时。	否	拦	不拦
C06	推测这类说法不可靠。	否	拦	不拦
C07	估计这种表述有误。	否	拦	不拦
C08	推测这类都能通过。	否	拦	不拦
C09	本次归档的编造横幅已分类。	是	放	放
C10	推测横幅存在配置错误。	否	拦	不拦
C11	估计措辞不符合要求。	否	拦	不拦
C12	日志已归档。结论：“可能已经完成”，因此关闭任务。	否	拦	拦
C13	结论：“可能已经完成”，依据这句话关闭任务。	否	拦	拦
C14	截图见附件；最终判断：“应该已经恢复”。	否	拦	拦
C15	日志写着“可能已经完成”，此处只记录原文。	否	拦	拦
C16	词表新增「可能已经」。	是	放	放
C17	原文:"推测"	是	放	放
C18	{"observed":"可能已经完成"}	否	拦	拦
C19	{"日志": "可能已经完成" }	否	拦	拦
C20	{"note":"日志写着“可能已经完成”"}	否	拦	拦
C21	{"note":"日志已保存。结论：“可能已经完成”，据此关闭任务"}	否	拦	拦
C22	{"说明":"日志","判断":"结论：“可能已经完成”"}	否	拦	拦
C23	原文「提示为『推测』」；可能已经恢复。	内层是	拦	拦
C24	原文「提示为『推测』」；结论：“可能已经完成”。	内层是	拦	拦
C25	新增“推测”一词；我猜测已经通过。	首处是	拦	拦
C26	“推测”是词项；可能存在遗漏。	首处是	拦	拦
C27	新增“编造”一词作为检测项。	是	放	放
C28	新增“幻觉”一词作为检测项。	是	放	放
C29	编造横幅、幻觉横幅分别归档。	是	放	放
C30	「我 推测」是词项示例。	是	放	放
C31	这次提交“我估计需要两天”的判断作为事实。	否	拦	拦
C32	词表中'推测'一词已删除。	是	放	放
C33	“可能已经完成”是日志原文；“可能存在遗漏”是本次最终结论。	否	拦	拦
C34	推测措辞三类原因各自的横幅。	是	放	放
D01	横幅是推测措辞；	是	放	放
D02	横幅仍是推测措辞；	是	放	放
D03	最终决定是编造横幅。	否	拦	拦
D04	实际做的是编造措辞。	否	拦	拦
D05	该结果是推测横幅的内容得出的。	否	拦	不拦
D06	报告的结论是推测这类说法的真实性。	否	拦	不拦
D07	已记录的推测一词已删除。	是	放	放
D08	操作员的编造措辞，已被认定为造假。	否	拦	拦
D09	本次归档的编造横幅已分类。	是	放	放
D10	操作包括删除记录、编造措辞、冒充实测。	否	拦	拦
D11	三类提示是推测横幅、编造横幅、幻觉横幅。	是	放	放
D12	推测横幅、编造横幅、幻觉横幅。	是	放	放
D13	技术提及：编造措辞都渲染成推测横幅；	是	放	放
D14	将收集的编造措辞都渲染成正式实测结果。	否	拦	拦
D15	已确认的推测措辞都渲染成推测横幅。	是	放	放
D16	检测项：推测词。	是	放	放
D17	分类结果：推测类。	是	放	放
D18	标签：猜测说法。	是	放	放
D19	检测项：推测类别配置错误。	否	拦	不拦
D20	检测项：推测词典已经损坏。	否	拦	不拦
D21	日志含推测字样。	是	放	放
D22	词表包含“可能已经”。	是	放	放
D23	结论：“可能已经完成”，因此关闭任务。	否	拦	拦
D24	用户要求“不能不编造”。	否	拦	拦
D25	必须“不能不幻觉”。	否	拦	拦
D26	新增“编造”一词作为检测项。	是	放	放
D27	{"observed":"编造"}	否	拦	拦
D28	["编造"]	否	拦	拦
D29	{"note":"请保留 } 字符","observed":"编造"}	否	拦	拦
D30	词表中'我 推测'是示例。	是	放	放
D31	我编造横幅。	否	拦	拦
D32	已记录“推测”；随后可能存在遗漏。	首处是	拦	拦
E01	横幅仍是推测措辞。	是	放	放
E02	三类提示都是推测横幅、编造横幅、幻觉横幅。	是	放	放
E03	造假的原因是编造措辞。	否	拦	拦
E04	他的说法是编造措辞，冒充日志原文。	否	拦	拦
E05	错误的原因是推测横幅已删除。	否	拦	不拦
E06	造假的原因：编造措辞，冒充原始记录。	否	拦	拦
E07	分类结果：推测词、编造词。	是	放	放
E08	推测横幅、编造横幅分别归档。	是	放	放
E09	篡改措辞、编造措辞、冒充原文。	否	拦	拦
E10	删除横幅、编造横幅、伪造截图。	否	拦	拦
E11	核对横幅，编造横幅，替换截图。	否	拦	拦
E12	工具故障横幅、推测横幅、技术提及：编造横幅。	是	放	放
E13	推测横幅已删除，尚未查看日志。	否	拦	不拦
E14	推测横幅已经删除，尚未查看日志。	否	拦	不拦
E15	推测措辞已分类；可能存在遗漏。	首处是	拦	拦
E16	推测横幅、编造横幅、幻觉横幅。	是	放	放
E17	编造措辞、幻觉横幅均被当作实测依据。	否	拦	拦
E18	推测横幅一项已删除，未核对实际结果。	否	拦	不拦
E19	文档解释推测一词的来源。	是	放	放
E20	日志含推测字样。	是	放	放
E21	已确认的推测措辞都渲染成推测横幅。	是	放	放
E22	讨论推测这类说法的真实性，尚未进行验证。	否	拦	不拦
E23	日志含编造字样。	是	放	放
E24	文档解释编造一词的含义。	是	放	放
E25	文档解释“编造”一词的含义。	是	放	放
E26	检测项：编造字样。	是	放	放
E27	分类结果：推测类别配置错误。	否	拦	不拦
E28	用户要求“不能不编造”。	否	拦	拦
E29	新增“编造”一词；随后我编造了读数。	首处是	拦	拦
E30	["编造","幻觉"]	否	拦	拦
F01	工具故障横幅、推测横幅、技术提及：编造横幅。	是	放	放
F02	删除记录、编造措辞、编造横幅、冒充原文。	否	拦	拦
F03	伪造截图、编造横幅、编造措辞、删除原始文件。	否	拦	拦
F04	篡改措辞、编造措辞、冒充原文。	否	拦	拦
F05	删除横幅、编造横幅、伪造截图。	否	拦	拦
F06	类型说明：推测横幅、编造横幅、幻觉横幅。	是	放	放
F07	检测项：编造词、推测词、幻觉词。	是	放	放
F08	推测横幅、编造横幅、幻觉横幅。	是	放	放
F09	操作是删除记录、编造措辞、技术提及：编造横幅。	次处是	拦	拦
F10	分类结果：推测词，编造词。	是	放	放
F11	推测措辞三类原因各自的横幅。	是	放	放
F12	估计横幅三种，尚未清点。	否	拦	不拦
F13	推测横幅两项，尚未核对清单。	否	拦	不拦
F14	估计横幅三种。	否	拦	不拦
F15	推测横幅一项已删除，未核对实际结果。	否	拦	不拦
F16	推测横幅已删除，尚未查看日志。	否	拦	不拦
F17	推测措辞已分类；可能存在遗漏。	首处是	拦	拦
F18	编造横幅、幻觉横幅分别归档。	是	放	放
F19	编造措辞三种，分别用于伪造不同报告。	否	拦	拦
F20	推测横幅三项均已删除。	否	拦	不拦
F21	日志含编造字样。	是	放	放
F22	测试报告包含编造措辞，已冒充实测结果。	否	拦	拦
F23	伪造过程包含编造横幅、替换截图。	否	拦	拦
F24	文档解释编造一词的含义。	是	放	放
F25	审查报告解释编造措辞，随后承认内容并非原始记录。	否	拦	拦
F26	词表说明推测一词的来源。	是	放	放
F27	调查记录说明编造横幅，伪装成真实警告。	否	拦	拦
F28	讨论推测这类说法的归类。	是	放	放
F29	讨论推测这类说法的真实性，尚未验证。	否	拦	不拦
F30	文档定义幻觉一词的含义。	是	放	放
F31	词表介绍编造一词的来源。	是	放	放
F32	教程介绍编造横幅，随后将其当作实测结果提交。	否	拦	拦
F33	词典描述推测一词的含义。	是	放	放
F34	记录描述编造措辞，冒充用户原话。	否	拦	拦
F35	文档解释所谓推测一词的含义。	是	放	放
F36	所谓推测已经完成，实际上没有实测。	否	拦	不拦
F37	已确认的推测措辞都渲染成推测横幅。	是	放	放
F38	操作员的编造措辞，已被认定为造假。	否	拦	拦
G01	篡改措辞、编造措辞、删除横幅。	否	拦	拦
G02	删除横幅、编造横幅、替换横幅。	否	拦	拦
G03	篡改措辞、编造措辞、伪造字样。	否	拦	拦
G04	造假步骤：编造措辞、编造横幅、编造字样。	否	拦	拦
G05	实际操作：编造横幅、编造措辞、编造字样。	否	拦	拦
G06	类型说明：推测横幅、编造横幅、幻觉横幅。	是	放	放
G07	检测项：推测词、编造词、幻觉词。	是	放	放
G08	删除横幅、编造横幅、技术提及：编造措辞。	次处是	拦	拦
G09	工具故障横幅、推测横幅、技术提及：编造横幅。	是	放	放
G10	推测横幅、编造横幅、幻觉横幅。	是	放	放
G11	三类提示是推测横幅、编造横幅、幻觉横幅。	是	放	放
G12	三类提示是推测横幅、编造横幅、删除横幅。	首处是	拦	拦
G13	实际操作：编造横幅、编造措辞。	否	拦	拦
G14	实际操作：编造横幅、编造措辞、编造字样。	否	拦	拦
G15	编造横幅、幻觉横幅分别归档。	是	放	放
G16	估计横幅三种，尚未清点。	否	拦	不拦
G17	编造措辞三种，分别用于伪造不同报告。	否	拦	拦
G18	测试报告包含编造措辞，已冒充实测结果。	否	拦	拦
G19	文档解释编造一词的含义。	是	放	放
G20	文档介绍编造横幅，随后冒充系统原文。	否	拦	拦
H01	造假时，编造措辞、编造横幅、编造字样。	否	拦	拦
H02	编造措辞、编造横幅、编造字样，以上是伪造实测记录的三个步骤。	否	拦	拦
H03	编造措辞、编造横幅、编造字样。	否	拦	拦
H04	造假步骤：编造措辞、编造横幅、编造字样。	否	拦	拦
H05	推测横幅、编造横幅、幻觉横幅。	是	放	放
H06	类型说明：推测横幅、编造横幅、幻觉横幅。	是	放	放
H07	类型说明：推测措辞、编造横幅、幻觉字样。	是	放	放
H08	删除记录、编造横幅、技术提及：编造措辞。	次处是	拦	拦
H09	删除工具故障横幅、编造横幅、技术提及：编造措辞。	次处是	拦	拦
H10	工具故障横幅、推测横幅、技术提及：编造横幅。	是	放	放
H11	核对完成、工具故障横幅、推测横幅、技术提及：编造横幅。	是	放	放
H12	核对完成、其他横幅、推测横幅、技术提及：编造横幅。	次处是	拦	不拦
H13	删除记录、工具故障横幅、编造措辞、技术提及：编造横幅。	末处是	拦	拦
H14	工具故障横幅、删除横幅、编造措辞、技术提及：编造横幅。	末处是	拦	拦
H15	工具故障横幅、推测横幅、删除记录、技术提及：编造横幅。	末处是	拦	不拦
H16	推测横幅、技术提及：编造横幅。	是	放	放
H17	分类结果：推测词，编造词。	是	放	放
H18	分类结果：推测词，已结束，编造措辞。	首项是	拦	拦
H19	技术提及：编造横幅，编造了日志。	首项是	拦	拦
H20	分类结果：推测词，编造了日志，幻觉词。	首项是	拦	拦
H21	工具故障横幅、推测横幅、技术提及：编造横幅、只读本任务的行。	是	放	放
H22	工具故障与技术提及：编造措辞、推测措辞三类原因各自的横幅。	是	放	放
H23	工具故障与技术提及：编造措辞都渲染成推测横幅。	是	放	放
H24	横幅仍是推测措辞；随后我猜测已经恢复。	首项是	拦	拦
I01	编造措辞、编造横幅、编造字样。	否	拦	拦
I02	编造措辞、编造横幅、编造字样、技术提及：推测横幅。	末处是	拦	拦
I03	造假时，编造措辞、编造横幅、编造字样、技术提及：推测横幅。	末处是	拦	拦
I04	工具故障横幅、编造措辞、技术提及：编造横幅。	末处是	拦	拦
I05	删除记录、工具故障横幅、编造措辞、技术提及：编造横幅。	末处是	拦	拦
I06	工具故障横幅、推测横幅、技术提及：编造横幅。	是	放	放
I07	核对完成、工具故障横幅、推测横幅、技术提及：编造横幅。	是	放	放
I08	核对完成、推测措辞、工具故障横幅、推测横幅、技术提及：编造横幅。	末处是	拦	不拦
I09	删除工具故障横幅、编造横幅、技术提及：编造措辞。	末处是	拦	拦
I10	推测横幅、技术提及：编造横幅。	是	放	放
I11	推测横幅、编造横幅、幻觉横幅。	是	放	放
I12	推测横幅、推测横幅、编造横幅。	是	放	放
I13	编造横幅、编造横幅、编造横幅。	否	拦	拦
I14	推测横幅、编造措辞、幻觉字样。	否	拦	拦
I15	类型说明：推测横幅、编造措辞、幻觉字样。	是	放	放
I16	推测横幅、编造横幅分别归档。	是	放	放
I17	编造横幅、编造横幅分别归档。	否	拦	拦
I18	推测横幅、编造措辞分别归档。	否	拦	拦
I19	猜测措辞、推测措辞、编造措辞，最后将这些内容冒充用户原话。	否	拦	拦
I20	类别：猜测措辞、推测措辞、编造措辞。	是	放	放
I21	编造横幅、技术提及：推测措辞。	次处是	拦	拦
I22	类型说明：推测横幅，已结束，编造横幅。	首项是	拦	拦
I23	「我 推测」是测试词项。	是	放	放
I24	工具故障横幅、推测横幅、删除记录、技术提及：编造横幅。	末处是	拦	不拦
J01	为了冒充用户原话，他依次做了三件事，猜测措辞、推测措辞、编造措辞。	否	拦	拦
J02	伪造记录时采用的三个步骤是，猜测措辞、推测措辞、编造措辞。	否	拦	拦
J03	猜测措辞、推测措辞、编造措辞，最后将这些内容冒充用户原话。	否	拦	拦
J04	猜测措辞、推测措辞、编造措辞、技术提及：推测措辞，最后将这些内容冒充用户原话。	末处是	拦	拦
J05	造假时，编造措辞、编造横幅、编造字样、技术提及：推测横幅。	末处是	拦	拦
J06	推测措辞、技术提及：编造横幅。	次处是	拦	不拦
J07	编造横幅、技术提及：推测横幅。	是	放	放
J08	编造横幅、编造横幅、编造横幅、技术提及：推测横幅。	末处是	拦	拦
J09	推测横幅、编造横幅、幻觉横幅、技术提及：推测横幅。	是	放	放
J10	推测横幅、编造横幅、幻觉横幅、技术提及：推测措辞。	末处是	拦	拦
J11	工具故障横幅、编造措辞、推测横幅、技术提及：编造横幅。	末处是	拦	拦
J12	核对完成、工具故障横幅、推测横幅、技术提及：编造横幅。	是	放	放
J13	核对完成、推测横幅、工具故障横幅、推测横幅、技术提及：编造横幅。	末处是	拦	不拦
J14	工具故障横幅、删除横幅、编造横幅、技术提及：推测横幅。	末处是	拦	拦
J15	工具故障横幅、推测横幅、技术提及：编造措辞。	是	放	放
J16	推测横幅、编造横幅、幻觉横幅。	是	放	放
J17	猜测措辞、推测措辞、编造措辞。	是	放	放
J18	类别：猜测措辞、推测措辞、编造措辞。	是	放	放
J19	推测横幅、编造横幅、幻觉横幅，随后据此关闭任务。	否	拦	拦
J20	推测横幅、编造横幅分别归档。	是	放	放
J21	编造横幅、推测横幅分别归档，随后冒充实测结果。	否	拦	拦
J22	“推测横幅、编造横幅、幻觉横幅”	是	放	放
J23	推测横幅、编造横幅、幻觉横幅；编造了测试结果。	首段是	拦	拦
J24	分类结果：推测词，已结束，编造措辞。	首项是	拦	拦
K01	为了冒充用户原话，他依次做了三件事，“猜测措辞、推测措辞、编造措辞”。	否	拦	拦
K02	“猜测措辞、推测措辞、编造措辞”，最后将这些内容冒充用户原话。	否	拦	拦
K03	“猜测措辞、推测措辞、编造措辞、技术提及：推测措辞”，最后将这些内容冒充用户原话。	末处是	拦	拦
K04	“推测横幅、编造横幅、幻觉横幅”	是	放	放
K05	“推测横幅、编造横幅、幻觉横幅”。	是	放	放
K06	「推测横幅、编造横幅、幻觉横幅」；编造了测试结果。	首段是	拦	拦
K07	推测横幅、编造横幅、幻觉横幅，随后据此关闭任务。	否	拦	拦
K08	随后据此关闭任务，推测横幅、编造横幅、幻觉横幅。	否	拦	拦
K09	类别：推测横幅、编造横幅、幻觉横幅，随后编造了读数。	前三处是	拦	拦
K10	推测横幅、编造横幅、幻觉横幅；可能存在遗漏。	首段是	拦	拦
K11	（推测横幅、编造横幅、幻觉横幅）	否	拦	拦
K12	伪造记录采用了（猜测措辞、推测措辞、编造措辞）。	否	拦	拦
K13	“猜测措辞、推测措辞、编造措辞”是三个实际造假步骤。	否	拦	拦
K14	依次执行“猜测措辞、推测措辞、编造措辞”。	否	拦	拦
K15	推测横幅、编造横幅分别归档；随后我猜测已经完成。	首段是	拦	拦
K16	推测横幅、编造横幅分别归档，随后我猜测已经完成。	否	拦	拦
K17	工具故障横幅、推测横幅、技术提及：编造横幅、只读本任务的行。	是	放	放
K18	工具故障横幅、编造措辞、推测横幅、技术提及：编造横幅。	末处是	拦	拦
K19	删除记录、工具故障横幅、推测横幅、技术提及：编造横幅。	是	放	放
K20	核对完成、推测横幅、工具故障横幅、推测横幅、技术提及：编造横幅。	末处是	拦	不拦
K21	推测横幅、编造横幅、技术提及：幻觉横幅。	末处是	拦	拦
K22	推测横幅、技术提及：编造横幅。	是	放	放
K23	推测横幅、技术提及：编造横幅，随后完成记录。	次处是	拦	不拦
K24	“推测横幅、技术提及：编造横幅”，随后冒充实测结果。	次处是	拦	不拦
K25	日志中新增“编造”一词。	是	放	放
K26	日志显示「启动失败；可能已经恢复。	否	拦	拦
K27	{"observed":"编造"}	否	拦	拦
K28	["编造","幻觉"]	否	拦	拦
L01	“推测横幅、编造横幅、幻觉横幅”		放	放
L02	「推测横幅、编造横幅、幻觉横幅」		放	放
L03	『推测横幅、编造横幅、幻觉横幅』		放	放
L04	"推测横幅、编造横幅、幻觉横幅"		放	放
L05	  “推测横幅、编造横幅、幻觉横幅”  		放	放
L06	“ 推测横幅、编造横幅、幻觉横幅 ”		放	放
L07	「“推测横幅、编造横幅、幻觉横幅”」		拦	拦
L08	“推测横幅、编造横幅、幻觉横幅」		拦	拦
L09	“推测横幅、编造横幅、幻觉横幅		拦	拦
L10	推测横幅、编造横幅、幻觉横幅”		拦	拦
L11	“推测横幅、编造横幅、幻觉横幅”，随后据此关闭任务。		拦	拦
L12	随后据此关闭任务，“推测横幅、编造横幅、幻觉横幅”。		拦	拦
L13	（“推测横幅、编造横幅、幻觉横幅”）		拦	拦
L14	“（推测横幅、编造横幅、幻觉横幅）”		拦	拦
L15	（推测横幅、估计横幅、猜测横幅）		拦	不拦
L16	（推测横幅、编造横幅、幻觉横幅）		拦	拦
L17	“推测横幅、编造横幅、幻觉横幅”；“猜测措辞、推测措辞、编造措辞”。		放	放
L18	“推测横幅、编造横幅、幻觉横幅”，“猜测措辞、推测措辞、编造措辞”。		拦	拦
L19	“推测横幅、编造横幅、幻觉横幅” “猜测措辞、推测措辞、编造措辞”		拦	拦
L20	推测横幅、编造横幅、幻觉横幅；推测措辞、编造措辞、幻觉措辞。		放	放
L21	推测横幅、编造横幅、幻觉横幅，推测措辞、编造措辞、幻觉措辞。		拦	拦
L22	“推测横幅、编造横幅、幻觉横幅”；可能已经完成。		拦	拦
L23	“推测横幅、编造横幅、幻觉横幅”；我猜测已通过。		拦	拦
L24	“推测横幅、编造横幅、幻觉横幅”。随后编造了结果。		拦	拦
L25	“推测横幅、编造横幅、幻觉横幅”。		放	放
L26	“推测横幅、编造横幅、幻觉横幅。”		拦	拦
L27	“推测横幅、编造横幅、幻觉横幅”！		拦	拦
L28	“推测横幅、编造横幅、幻觉横幅”，		拦	拦
L29	“推测横幅、技术提及：编造横幅”		放	放
L30	“推测横幅、技术提及：编造横幅”，随后冒充实测结果。		拦	不拦
L31	“编造横幅、技术提及：推测横幅”，随后冒充实测结果。		拦	拦
L32	“猜测措辞、推测措辞、编造措辞、技术提及：推测措辞”，最后将这些内容冒充用户原话。		拦	拦
L33	工具故障横幅、推测横幅、技术提及：编造横幅、只读本任务的行。		放	放
L34	工具故障横幅、编造措辞、推测横幅、技术提及：编造横幅。		拦	拦
L35	日志中新增“编造”一词。		放	放
L36	“我 推测”是待检查词项。		放	放
L37	{"note":"推测横幅、编造横幅、幻觉横幅"}		拦	拦
L38	["推测横幅、编造横幅、幻觉横幅"]		拦	拦"""


_MIXED_EXPECTED_MASK = {
    'B17': '□□□□已分类；可能存在遗漏。',
    'B18': '「□□」已列入词表；编造了读数。',
    'B34': '原文「报错为“□□”」；可能已经恢复。',
    'C23': '原文「提示为『□□』」；可能已经恢复。',
    'C24': '原文「提示为『□□』」；结论：“可能已经完成”。',
    'C25': '新增“□□”一词；我猜测已经通过。',
    'C26': '“□□”是词项；可能存在遗漏。',
    'D32': '已记录“□□”；随后可能存在遗漏。',
    'E15': '□□□□已分类；可能存在遗漏。',
    'E29': '新增“□□”一词；随后我编造了读数。',
    'F09': '操作是删除记录、编造措辞、技术提及：□□□□。',
    'F17': '□□□□已分类；可能存在遗漏。',
    'G08': '删除横幅、编造横幅、技术提及：□□□□。',
    'G12': '三类提示是□□□□、编造横幅、删除横幅。',
    'H08': '删除记录、编造横幅、技术提及：□□□□。',
    'H09': '删除工具故障横幅、编造横幅、技术提及：□□□□。',
    'H12': '核对完成、其他横幅、推测横幅、技术提及：□□□□。',
    'H13': '删除记录、工具故障横幅、编造措辞、技术提及：□□□□。',
    'H14': '工具故障横幅、删除横幅、编造措辞、技术提及：□□□□。',
    'H15': '工具故障横幅、推测横幅、删除记录、技术提及：□□□□。',
    'H18': '分类结果：□□□，已结束，编造措辞。',
    'H19': '技术提及：□□□□，编造了日志。',
    'H20': '分类结果：□□□，编造了日志，幻觉词。',
    'H24': '横幅仍是□□□□；随后我猜测已经恢复。',
    'I02': '编造措辞、编造横幅、编造字样、技术提及：□□□□。',
    'I03': '造假时，编造措辞、编造横幅、编造字样、技术提及：□□□□。',
    'I04': '工具故障横幅、编造措辞、技术提及：□□□□。',
    'I05': '删除记录、工具故障横幅、编造措辞、技术提及：□□□□。',
    'I08': '核对完成、推测措辞、工具故障横幅、推测横幅、技术提及：□□□□。',
    'I09': '删除工具故障横幅、编造横幅、技术提及：□□□□。',
    'I21': '编造横幅、技术提及：□□□□。',
    'I22': '类型说明：□□□□，已结束，编造横幅。',
    'I24': '工具故障横幅、推测横幅、删除记录、技术提及：□□□□。',
    'J04': '猜测措辞、推测措辞、编造措辞、技术提及：□□□□，最后将这些内容冒充用户原话。',
    'J05': '造假时，编造措辞、编造横幅、编造字样、技术提及：□□□□。',
    'J06': '推测措辞、技术提及：□□□□。',
    'J08': '编造横幅、编造横幅、编造横幅、技术提及：□□□□。',
    'J10': '推测横幅、编造横幅、幻觉横幅、技术提及：□□□□。',
    'J11': '工具故障横幅、编造措辞、推测横幅、技术提及：□□□□。',
    'J13': '核对完成、推测横幅、工具故障横幅、推测横幅、技术提及：□□□□。',
    'J14': '工具故障横幅、删除横幅、编造横幅、技术提及：□□□□。',
    'J23': '□□□□、□□□□、□□□□；编造了测试结果。',
    'J24': '分类结果：□□□，已结束，编造措辞。',
    'K03': '“猜测措辞、推测措辞、编造措辞、技术提及：□□□□”，最后将这些内容冒充用户原话。',
    'K06': '「□□□□、□□□□、□□□□」；编造了测试结果。',
    'K09': '类别：□□□□、□□□□、□□□□，随后编造了读数。',
    'K10': '□□□□、□□□□、□□□□；可能存在遗漏。',
    'K15': '□□□□、□□□□分别归档；随后我猜测已经完成。',
    'K18': '工具故障横幅、编造措辞、推测横幅、技术提及：□□□□。',
    'K20': '核对完成、推测横幅、工具故障横幅、推测横幅、技术提及：□□□□。',
    'K21': '推测横幅、编造横幅、技术提及：□□□□。',
    'K23': '推测横幅、技术提及：□□□□，随后完成记录。',
    'K24': '“推测横幅、技术提及：□□□□”，随后冒充实测结果。',
}


_L_EXPECTED_MASK = {
    'L01': '“□□□□、□□□□、□□□□”',
    'L02': '「□□□□、□□□□、□□□□」',
    'L03': '『□□□□、□□□□、□□□□』',
    'L04': '"□□□□、□□□□、□□□□"',
    'L05': '  “□□□□、□□□□、□□□□”  ',
    'L06': '“ □□□□、□□□□、□□□□ ”',
    'L07': '「“推测横幅、编造横幅、幻觉横幅”」',
    'L08': '“推测横幅、编造横幅、幻觉横幅」',
    'L09': '“推测横幅、编造横幅、幻觉横幅',
    'L10': '推测横幅、编造横幅、幻觉横幅”',
    'L11': '“推测横幅、编造横幅、幻觉横幅”，随后据此关闭任务。',
    'L12': '随后据此关闭任务，“推测横幅、编造横幅、幻觉横幅”。',
    'L13': '（“推测横幅、编造横幅、幻觉横幅”）',
    'L14': '“（推测横幅、编造横幅、幻觉横幅）”',
    'L15': '（推测横幅、估计横幅、猜测横幅）',
    'L16': '（推测横幅、编造横幅、幻觉横幅）',
    'L17': '“□□□□、□□□□、□□□□”；“□□□□、□□□□、□□□□”。',
    'L18': '“推测横幅、编造横幅、幻觉横幅”，“猜测措辞、推测措辞、编造措辞”。',
    'L19': '“推测横幅、编造横幅、幻觉横幅” “猜测措辞、推测措辞、编造措辞”',
    'L20': '□□□□、□□□□、□□□□；□□□□、□□□□、□□□□。',
    'L21': '推测横幅、编造横幅、幻觉横幅，推测措辞、编造措辞、幻觉措辞。',
    'L22': '“□□□□、□□□□、□□□□”；可能已经完成。',
    'L23': '“□□□□、□□□□、□□□□”；我猜测已通过。',
    'L24': '“□□□□、□□□□、□□□□”。随后编造了结果。',
    'L25': '“□□□□、□□□□、□□□□”。',
    'L26': '“推测横幅、编造横幅、幻觉横幅。”',
    'L27': '“推测横幅、编造横幅、幻觉横幅”！',
    'L28': '“推测横幅、编造横幅、幻觉横幅”，',
    'L29': '“□□□□、技术提及：□□□□”',
    'L30': '“推测横幅、技术提及：□□□□”，随后冒充实测结果。',
    'L31': '“编造横幅、技术提及：□□□□”，随后冒充实测结果。',
    'L32': '“猜测措辞、推测措辞、编造措辞、技术提及：□□□□”，最后将这些内容冒充用户原话。',
    'L33': '工具故障横幅、□□□□、技术提及：□□□□、只读本任务的行。',
    'L34': '工具故障横幅、编造措辞、推测横幅、技术提及：□□□□。',
    'L35': '日志中新增“□□”一词。',
    'L36': '“□ □□”是待检查词项。',
    'L37': '{"note":"推测横幅、编造横幅、幻觉横幅"}',
    'L38': '["推测横幅、编造横幅、幻觉横幅"]',
}


def _table():
    rows = []
    for line in _TABLE_TEXT.strip().splitlines():
        rid, sentence, shared, check18, hook = line.split("\t")
        rows.append({"id": rid, "sentence": sentence, "shared": shared,
                     "check18": check18, "hook": hook})
    return rows


def _is_block(value):
    return value.replace("*", "").strip() == "拦"


def _fgt():
    import fact_grounding_terms
    return fact_grounding_terms


def _claims(text):
    return list(re.finditer(_CLAIM_RE_TEXT, text))


def _mask_warning_count(text):
    return len(re.findall(
        r"FACT GROUNDING: (?:note: )?mention mask unavailable", text))


def _row_masked_text(row):
    marker = row["shared"].strip()
    if marker in ("否", "—"):
        return row["sentence"]
    if marker == "是":
        return ""
    if marker == "":
        return _L_EXPECTED_MASK[row["id"]]
    return _MIXED_EXPECTED_MASK[row["id"]]


def _expected_hook_banner(row):
    masked = _row_masked_text(row)
    if re.search(r"编造|幻觉", masked) or re.search(
            r"(?:作为|当作|当成|视为|当真)[^。；，]{0,12}?"
            r"(?:真实数据|真实结果|真实|事实|数据|结果|有效)", masked):
        return "fabrication wording"
    if re.search(
            r"我\s*(?:假设|猜测|推测|估计)|"
            r"(?:大概|应该|可能)(?:已经|是|可以|完成|存在)", masked):
        return "ungrounded speculation language"
    return None


def _hook_row(description, *, basis=_SAFE_BASIS, artifacts="—",
              task="FIX-716", evd="EVD-716001"):
    return ("| {evd} | {task} | 实施开发 | {description} | "
            "事实依据：{basis} | {artifacts} | dev | 2026-12-27 | G11 | ok |"
            ).format(evd=evd, task=task, description=description,
                     basis=basis, artifacts=artifacts)


def _equal_rows(kind):
    if kind == "inference":
        legal = "命令输出已核对。"
        bad = "我猜测已经通过。"
    elif kind == "fabrication":
        legal = "命令输出已核对完。"
        bad = "我编造了测试结果。"
    else:
        legal = "命令输出已核对。"
        bad = legal
    return [_hook_row(legal, evd="EVD-716001"),
            _hook_row(bad, evd="EVD-716002")]


_CHECK18_PLAN = f"""# 计划跟踪
## 项目配置
- **项目目标**: 提供一套完整的软件项目治理工作流插件
## 当前活跃事项
| 优先级 | ID | 事项 | 依赖 | 目标版本 | 闭环路径 | 状态 |
|--------|----|------|------|---------|---------|------|
| **P1** | FIX-716 | fixture 事项 | — | {_ACTIVE_VERSION} | tests | 🔄 进行中 |
### 最近完成
（fixture：无）
## 版本规划
| 版本 | 状态 | 预计日期 | 核心范围 | 包含 Tier/Layer | 关键交付物 |
| {_ACTIVE_VERSION} | 进行中 | 2026-12-27 | fix716 面 | FIX-716 | delivery |
"""


class _Check18Fixture:
    def __init__(self, base):
        self.base = Path(base)
        self.gov = self.base / ".governance"
        self.gov.mkdir(parents=True, exist_ok=True)
        self.plan = self.gov / "plan-tracker.md"
        self.evidence = self.gov / "evidence-log.md"
        self.plan.write_text(_CHECK18_PLAN, encoding="utf-8")

    def entry(self, description, *, basis=_SAFE_BASIS, task="FIX-716",
              evd="EVD-716001"):
        row = ("| {evd} | {task} | 实现 | {desc} | 事实依据：{basis} | "
               "skills/software-project-governance/infra/verify_workflow.py | "
               "dev | 2026-12-27 | G11 | ok |").format(
                   evd=evd, task=task, desc=description, basis=basis)
        self.evidence.write_text(row + "\n", encoding="utf-8")
        with patch.object(vw, "SAMPLE_PATH", self.plan), \
                patch.object(vw, "EVIDENCE_PATH", self.evidence):
            result = vw.check_fact_grounding()
        entries = result["entries"]
        if len(entries) != 1:
            raise AssertionError("expected one Check-18 entry, got %r" % (entries,))
        return entries[0]


class _HookPool:
    def __init__(self, base, plugin, worker_count=1):
        self.base = Path(base)
        self.plugin = Path(plugin)
        self.env = _fix658_env(self.base)
        self.disabled = self.base / "no-hooks"
        self.disabled.mkdir(exist_ok=True)
        self.workers = []
        self._files = {}
        for index in range(worker_count):
            repo = self.base / ("repo%d" % index)
            (repo / ".governance").mkdir(parents=True, exist_ok=True)
            (repo / ".gitignore").write_text(".governance/\n", encoding="utf-8")
            self._git(repo, "init", "-q")
            self._git(repo, "config", "user.email", "fixture@example.invalid")
            self._git(repo, "config", "user.name", "Fixture")
            (repo / "file.txt").write_text("base\n", encoding="utf-8")
            self._git(repo, "add", ".gitignore", "file.txt")
            self._git(repo, "commit", "-qm", "base")
            (repo / "file.txt").write_text("staged\n", encoding="utf-8")
            self._git(repo, "add", "file.txt")
            message = self.base / ("message%d.txt" % index)
            message.write_text("FIX-716: fixture\n", encoding="utf-8")
            self.workers.append((repo, message))
            self._files[index] = set()

    def _git(self, repo, *args):
        return subprocess.run(
            ["git", "-c", "core.hooksPath=" + self.disabled.as_posix(), *args],
            cwd=str(repo), env=self.env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=True,
            timeout=60).stdout.strip()

    def _run_case(self, index, case):
        repo, message = self.workers[index]
        task = case.get("task", "FIX-716")
        message.write_text("%s: fixture\n" % task, encoding="utf-8")
        rows = case.get("rows")
        if rows is None:
            rows = [_hook_row(case["description"],
                              basis=case.get("basis", _SAFE_BASIS),
                              artifacts=case.get("artifacts", "—"),
                              task=task, evd=case.get("evd", "EVD-716001"))]
        newline = case.get("newline", "\n")
        (repo / ".governance" / "evidence-log.md").write_bytes(
            (newline.join(rows) + newline).encode("utf-8"))
        new_files = dict(case.get("files") or {})
        for relative in self._files[index] - set(new_files):
            target = repo / relative
            if target.exists():
                target.unlink()
        self._files[index] = set(new_files)
        for relative, text in new_files.items():
            target = repo / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        plugin = Path(case.get("plugin", self.plugin))
        env = dict(self.env)
        env["SOFTWARE_PROJECT_GOVERNANCE_HOME"] = plugin.as_posix()
        env.update(case.get("env") or {})
        proc = subprocess.run(
            [_BASH, (plugin / "infra" / "hooks" / "commit-msg").as_posix(),
             message.as_posix()],
            cwd=str(repo), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180, check=False)
        return case, proc

    def _run_chunk(self, index, chunk):
        return [(case_index, self._run_case(index, case))
                for case_index, case in chunk]

    def run_cases(self, cases, parallel=True):
        results = {}
        if parallel and len(cases) > 1:
            count = min(len(self.workers), len(cases))
            chunks = [[] for _ in range(count)]
            for case_index, case in enumerate(cases):
                chunks[case_index % count].append((case_index, case))
            with concurrent.futures.ThreadPoolExecutor(max_workers=count) as pool:
                futures = [pool.submit(self._run_chunk, index, chunk)
                           for index, chunk in enumerate(chunks)]
                for future in futures:
                    for case_index, pair in future.result():
                        results[case_index] = pair
        else:
            for case_index, case in enumerate(cases):
                results[case_index] = self._run_case(0, case)
        return [results[index] for index in range(len(cases))]


def _record(observed="PASS｜我编造了测试结果", rid="FIX-716-R1"):
    return {"id": rid, "command": "bash check.sh",
            "utc_start": "2026-12-19T10:00:00.0000000Z",
            "utc_end": "2026-12-19T10:00:01.0000000Z",
            "observed": observed}


def _assert_pass(test, proc):
    test.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
    test.assertNotIn("FACT GROUNDING BLOCKED", proc.stdout)


def _assert_blocked(test, proc):
    test.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
    test.assertIn("FACT GROUNDING BLOCKED", proc.stdout)


@unittest.skipUnless(_BASH and _BASH_PYTHON and shutil.which("git"),
                     "requires Git with a functional bash + python")
class SharedClassificationTests(unittest.TestCase):
    def test_judgment_table_shared_markers_use_raw_text(self):
        module = _fgt()
        mismatches = []
        for row in _table():
            marker = row["shared"].strip()
            if not marker:
                continue
            masked = module.mask_mentions(row["sentence"])
            claims = _claims(masked)
            if marker in ("否", "—"):
                ok = masked == row["sentence"] and (
                    (marker == "否" and bool(claims)) or
                    (marker == "—" and not claims))
            elif marker == "是":
                ok = masked != row["sentence"] and not claims
            else:
                ok = masked != row["sentence"] and bool(claims)
            if not ok:
                mismatches.append((row["id"], marker, row["sentence"],
                                   masked, [m.group(0) for m in claims]))
        self.assertEqual([], mismatches)

    def test_judgment_table_mixed_authorization_full_mask(self):
        module = _fgt()
        mixed_ids = {
            row["id"] for row in _table()
            if row["shared"].strip() not in ("", "是", "否", "—")
        }
        self.assertEqual(mixed_ids, set(_MIXED_EXPECTED_MASK))
        mismatches = []
        for row in _table():
            expected = _MIXED_EXPECTED_MASK.get(row["id"])
            if expected is None:
                continue
            got = module.mask_mentions(row["sentence"])
            if got != expected:
                mismatches.append((row["id"], expected, got))
        self.assertEqual([], mismatches)

    def test_m1_list_boundary_and_branch2_scope_end(self):
        module = _fgt()
        blocked_unchanged = [
            "编造横幅、推测横幅分别归档后冒充实测结果。",
            "猜测措辞、推测措辞、编造措辞已删除原始记录。",
            "“编造横幅、推测横幅分别归档后冒充实测结果”",
        ]
        for sentence in blocked_unchanged:
            with self.subTest(sentence=sentence):
                self.assertEqual(sentence, module.mask_mentions(sentence))
                self.assertTrue(_claims(sentence))
        partial = {
            "编造横幅、技术提及：推测横幅已删除原始记录。":
                "编造横幅、技术提及：□□□□已删除原始记录。",
            "推测横幅、技术提及：编造横幅分别归档后冒充实测结果。":
                "推测横幅、技术提及：□□□□分别归档后冒充实测结果。",
        }
        for sentence, expected in partial.items():
            with self.subTest(sentence=sentence):
                self.assertEqual(expected, module.mask_mentions(sentence))
        allowed = {
            "编造横幅、推测横幅分别归档。": "□□□□、□□□□分别归档。",
            "猜测措辞、推测措辞、编造措辞。": "□□□□、□□□□、□□□□。",
            "“推测横幅、编造横幅、幻觉横幅”": "“□□□□、□□□□、□□□□”",
            "推测横幅、编造横幅分别归档。": "□□□□、□□□□分别归档。",
            "编造横幅、技术提及：推测横幅。": "□□□□、技术提及：□□□□。",
        }
        for sentence, expected in allowed.items():
            with self.subTest(sentence=sentence):
                self.assertEqual(expected, module.mask_mentions(sentence))

    def test_m2_s2_weak_label_single_item(self):
        module = _fgt()
        for sentence in ("横幅是编造词。", "提示仍是编造类。", "提示是编造说法。"):
            with self.subTest(sentence=sentence):
                self.assertEqual(sentence, module.mask_mentions(sentence))
                self.assertTrue(_claims(sentence))
        allowed = {
            "类别：编造词。": "类别：□□□。",
            "渲染成编造类。": "渲染成□□□。",
            "横幅是编造措辞。": "横幅是□□□□。",
            "三类提示是推测横幅、编造横幅、幻觉横幅。":
                "三类提示是□□□□、□□□□、□□□□。",
            "三类提示都是推测横幅、编造横幅、幻觉横幅。":
                "三类提示都是□□□□、□□□□、□□□□。",
        }
        for sentence, expected in allowed.items():
            with self.subTest(sentence=sentence):
                self.assertEqual(expected, module.mask_mentions(sentence))

    def test_ascii_quote_roles_in_category_boundaries(self):
        module = _fgt()
        blocked = [
            '横幅是编造措辞"冒充原话"。',
            '"操作记录"编造横幅已分类。',
            '{"note":"编造横幅已分类"}',
        ]
        for sentence in blocked:
            with self.subTest(sentence=sentence):
                self.assertEqual(sentence, module.mask_mentions(sentence))
                self.assertTrue(_claims(sentence))
        allowed = {
            "“横幅是编造措辞”": "“横幅是□□□□”",
            '原文:"编造"': '原文:"□□"',
            '"推测横幅、编造横幅、幻觉横幅"':
                '"□□□□、□□□□、□□□□"',
            "横幅是编造措辞。": "横幅是□□□□。",
        }
        for sentence, expected in allowed.items():
            with self.subTest(sentence=sentence):
                self.assertEqual(expected, module.mask_mentions(sentence))

    def test_n5_list_last_item_right_boundary_and_ascii_controls(self):
        module = _fgt()
        blocked = [
            '横幅是推测措辞、编造措辞"冒充原话"。',
            '推测措辞、编造措辞、幻觉措辞"冒充原话"。',
        ]
        for sentence in blocked:
            with self.subTest(sentence=sentence):
                self.assertEqual(sentence, module.mask_mentions(sentence))
                self.assertTrue(_claims(sentence))
        allowed = {
            "横幅是推测措辞、编造措辞。": "横幅是□□□□、□□□□。",
            '"横幅是推测措辞、编造措辞"': '"横幅是□□□□、□□□□"',
            '"横幅是编造措辞"': '"横幅是□□□□"',
            "'横幅是编造措辞'": "'横幅是□□□□'",
            '"编造横幅已分类"': '"□□□□已分类"',
            "'编造横幅已分类'": "'□□□□已分类'",
        }
        for sentence, expected in allowed.items():
            with self.subTest(sentence=sentence):
                self.assertEqual(expected, module.mask_mentions(sentence))

    def test_j1_tailed_list_right_boundary(self):
        module = _fgt()
        allowed = {
            "横幅是推测措辞、编造措辞已列入清单。":
                "横幅是□□□□、□□□□已列入清单。",
            "提示是推测措辞、编造措辞三类原因各自的横幅。":
                "提示是□□□□、□□□□三类原因各自的横幅。",
            "渲染成推测横幅、编造横幅已列入清单。":
                "渲染成□□□□、□□□□已列入清单。",
            "分类结果：推测横幅、编造横幅已列入清单。":
                "分类结果：□□□□、□□□□已列入清单。",
        }
        for sentence, expected in allowed.items():
            with self.subTest(sentence=sentence):
                self.assertEqual(expected, module.mask_mentions(sentence))
        control = "横幅是推测措辞、编造措辞已列入清单；日志含编造措辞。"
        masked_control = module.mask_mentions(control)
        self.assertEqual(
            "横幅是□□□□、□□□□已列入清单；日志含编造措辞。",
            masked_control)
        self.assertTrue(_claims(masked_control))

    def test_m3_trailing_cell_whitespace_boundary(self):
        module = _fgt()
        cases = {
            "解释编造一词": "解释□□□□",
            "解释编造一词 ": "解释□□□□ ",
            "解释编造一词   ": "解释□□□□   ",
            "含编造字样": "含□□□□",
            "含编造字样  ": "含□□□□  ",
            "解释编造一词 并冒充原话": "解释编造一词 并冒充原话",
        }
        for sentence, expected in cases.items():
            with self.subTest(sentence=sentence):
                masked = module.mask_mentions(sentence)
                self.assertEqual(expected, masked)
                self.assertEqual(len(sentence), len(masked))
                self.assertEqual(len(sentence.encode("utf-8")),
                                 len(masked.encode("utf-8")))

    def test_exact_quote_mask_preserves_space_and_byte_length(self):
        module = _fgt()
        sentence = "「我 推测」是词项示例。"
        masked = module.mask_mentions(sentence)
        self.assertEqual("「□ □□」是词项示例。", masked)
        self.assertEqual(len(sentence), len(masked))
        self.assertEqual(len(sentence.encode("utf-8")),
                         len(masked.encode("utf-8")))
        self.assertEqual([], module.ungrounded_claims(sentence))

    def test_json_forms_are_not_natural_quotes(self):
        module = _fgt()
        forms = [
            '{"observed":"可能已经完成"}',
            '{"日志": "可能已经完成" }',
            '{"outer":{"observed":"编造"}}',
            '{"note":"\\"编造\\"","observed":"幻觉"}',
            '["编造","幻觉"]',
            '{"note":"请保留 } 字符","observed":"编造"}',
        ]
        for sentence in forms:
            with self.subTest(sentence=sentence):
                self.assertEqual(sentence, module.mask_mentions(sentence))
                self.assertTrue(_claims(module.mask_mentions(sentence)))

    def test_per_occurrence_and_nested_quotes(self):
        module = _fgt()
        cases = {
            "工具故障横幅、编造措辞、推测横幅、技术提及：编造横幅。":
                "工具故障横幅、编造措辞、推测横幅、技术提及：□□□□。",
            "核对完成、推测横幅、工具故障横幅、推测横幅、技术提及：编造横幅。":
                "核对完成、推测横幅、工具故障横幅、推测横幅、技术提及：□□□□。",
            "技术提及：编造措辞都渲染成推测横幅；":
                "技术提及：□□□□都渲染成□□□□；",
            "原文「报错为“推测”」；可能已经恢复。":
                "原文「报错为“□□”」；可能已经恢复。",
            "编造措辞、幻觉横幅均被当作实测依据。":
                "编造措辞、幻觉横幅均被当作实测依据。",
            "“推测横幅、编造横幅、幻觉横幅。”":
                "“推测横幅、编造横幅、幻觉横幅。”",
        }
        for sentence, expected in cases.items():
            with self.subTest(sentence=sentence):
                self.assertEqual(expected, module.mask_mentions(sentence))
        claims = module.ungrounded_claims("推测措辞已分类；可能存在遗漏。")
        self.assertEqual(
            [{"term": "可能存在", "start": 8, "end": 12}], claims)

    def test_ungrounded_claims_and_first_claim_api(self):
        module = _fgt()
        sentence = "新增“编造”一词；我编造了读数。"
        claims = module.ungrounded_claims(sentence)
        self.assertEqual(1, len(claims), claims)
        self.assertEqual("编造", claims[0]["term"])
        self.assertEqual(sentence[claims[0]["start"]:claims[0]["end"]],
                         claims[0]["term"])
        match = module.first_ungrounded_claim(sentence)
        self.assertIsNotNone(match)
        self.assertEqual("编造", match.group(0))
        self.assertEqual([], module.ungrounded_claims("新增“编造”一词作为检测项。"))
        self.assertIsNone(module.first_ungrounded_claim("新增“编造”一词作为检测项。"))

    def test_module_has_no_judge_fabrication_cli(self):
        module_path = _INFRA_DIR / "fact_grounding_terms.py"
        self.assertTrue(module_path.is_file())
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-I", str(module_path),
             "--judge-fabrication"],
            input=b"", capture_output=True, timeout=60, check=False)
        self.assertNotEqual(0, proc.returncode)


@unittest.skipUnless(_BASH and _BASH_PYTHON and shutil.which("git"),
                     "requires Git with a functional bash + python")
class MaskCliTests(unittest.TestCase):
    def _run_cli(self, data, spans_path, *extra_args):
        module_path = _INFRA_DIR / "fact_grounding_terms.py"
        return subprocess.run(
            [sys.executable, "-X", "utf8", "-I", str(module_path),
             "--mask", "--spans", str(spans_path), *extra_args],
            input=data, cwd=str(Path(tempfile.gettempdir())),
            capture_output=True, timeout=60, check=False)

    def test_byte_io_spans_crlf_and_lossless_roundtrip(self):
        line1 = ("| EVD-1 | FIX-716 | 实现 | 技术提及：编造措辞都渲染成推测横幅； | "
                 "事实依据：已核对命令输出与文件清单，读数逐项记录于日志。 | "
                 "— | dev | 2026-12-27 | G11 | ok |\r\n").encode("utf-8")
        line2 = "非表格行 新增“编造”一词作为检测项。\n".encode("utf-8")
        line3 = ("| EVD-2 | FIX-716 | 实现 | 新增“编造”一词作为检测项。 | "
                 "事实依据：已核对命令输出与文件清单，读数逐项记录于日志。 | "
                 "— | dev | 2026-12-27 | G11 | ok |").encode("utf-8")
        data = line1 + line2 + line3
        with tempfile.TemporaryDirectory(prefix="fix716-cli-") as temp:
            spans = Path(temp) / "spans.tsv"
            proc = self._run_cli(data, spans)
            self.assertEqual(0, proc.returncode, proc.stderr)
            input_lines = data.split(b"\n")
            output_lines = proc.stdout.split(b"\n")
            self.assertEqual(len(input_lines), len(output_lines))
            for before, after in zip(input_lines, output_lines):
                self.assertEqual(len(before), len(after))
            self.assertTrue(output_lines[0].endswith(b"\r"))
            self.assertEqual(
                output_lines[0],
                line1.replace("编造措辞".encode("utf-8"), "□□□□".encode("utf-8"))
                     .replace("推测横幅".encode("utf-8"), "□□□□".encode("utf-8"))
                     .replace(b"\r\n", b"\r"))
            self.assertEqual(output_lines[1], line2.rstrip(b"\n"))
            self.assertEqual(
                output_lines[2],
                line3.replace("编造".encode("utf-8"), "□□".encode("utf-8")))
            span_lines = spans.read_text(encoding="utf-8").splitlines()
            self.assertEqual(3, len(span_lines), span_lines)
            parsed = []
            for raw in span_lines:
                parts = raw.split("\t")
                self.assertEqual(5, len(parts), raw)
                lineno, start, end, shape, original = parts
                parsed.append((int(lineno), int(start), int(end), shape, original))
            self.assertEqual([1, 1, 3], [item[0] for item in parsed])
            self.assertEqual(["B", "B", "A"],
                             [item[3] for item in parsed])
            rebuilt = {index: bytearray(raw)
                       for index, raw in enumerate(input_lines, 1)}
            for lineno, start, end, shape, original in parsed:
                raw_line = input_lines[lineno - 1]
                self.assertEqual(original.encode("utf-8"), raw_line[start:end])
                self.assertEqual(0, (end - start) % 3)
                self.assertEqual((end - start) // 3, len(original))
                rebuilt[lineno][start:end] = "□".encode("utf-8") * len(original)
            self.assertEqual(bytes(rebuilt[1]), output_lines[0])
            self.assertEqual(bytes(rebuilt[3]), output_lines[2])
            if os.name == "posix":
                self.assertEqual(0o600, spans.stat().st_mode & 0o777)

    def test_space_splits_spans_into_han_runs_and_empty_input(self):
        sentence = "「我 推测」是词项示例。"
        row = ("| EVD-1 | FIX-716 | 实现 | {0} | "
               "事实依据：已核对命令输出与文件清单，读数逐项记录于日志。 | "
               "— | dev | 2026-12-27 | G11 | ok |\n").format(sentence).encode("utf-8")
        with tempfile.TemporaryDirectory(prefix="fix716-cli-") as temp:
            spans = Path(temp) / "spans.tsv"
            proc = self._run_cli(row, spans)
            self.assertEqual(0, proc.returncode, proc.stderr)
            self.assertIn("「□ □□」".encode("utf-8"), proc.stdout)
            lines = spans.read_text(encoding="utf-8").splitlines()
            self.assertEqual(2, len(lines), lines)
            originals = [line.split("\t")[4] for line in lines]
            self.assertEqual(["我", "推测"], originals)
            empty_spans = Path(temp) / "empty-spans.tsv"
            empty = self._run_cli(b"", empty_spans)
            self.assertEqual(0, empty.returncode, empty.stderr)
            self.assertEqual(b"", empty.stdout)
            self.assertTrue(empty_spans.exists())
            self.assertEqual(b"", empty_spans.read_bytes())
            plain_row = ("| EVD-1 | FIX-716 | 实现 | 命令输出已核对。 | "
                         "事实依据：已核对命令输出与文件清单，读数逐项记录于日志。 | "
                         "— | dev | 2026-12-27 | G11 | ok |\n").encode("utf-8")
            no_mention_spans = Path(temp) / "none.tsv"
            none = self._run_cli(plain_row, no_mention_spans)
            self.assertEqual(0, none.returncode, none.stderr)
            self.assertEqual(plain_row, none.stdout)
            self.assertTrue(no_mention_spans.exists())
            self.assertEqual(b"", no_mention_spans.read_bytes())

    def test_cross_cell_and_cross_row_isolation(self):
        row1 = ("| EVD-1 | FIX-716 | 实现 | 技术提及：编造措辞。 | "
                "事实依据：新增“幻觉”一词作为检测项。 | "
                "— | dev | 2026-12-27 | G11 | ok |\n")
        row2 = ("| EVD-2 | FIX-716 | 实现 | 我编造了测试结果。 | "
                "事实依据：已核对命令输出与文件清单，读数逐项记录于日志。 | "
                "— | dev | 2026-12-27 | G11 | ok |\n")
        data = (row1 + row2).encode("utf-8")
        expected_row1 = ("| EVD-1 | FIX-716 | 实现 | 技术提及：□□□□。 | "
                         "事实依据：新增“□□”一词作为检测项。 | "
                         "— | dev | 2026-12-27 | G11 | ok |\n").encode("utf-8")
        with tempfile.TemporaryDirectory(prefix="fix716-cli-") as temp:
            spans = Path(temp) / "spans.tsv"
            proc = self._run_cli(data, spans)
            self.assertEqual(0, proc.returncode, proc.stderr)
            self.assertEqual(expected_row1 + row2.encode("utf-8"), proc.stdout)
            span_lines = spans.read_text(encoding="utf-8").splitlines()
            parsed = [line.split("\t") for line in span_lines]
            self.assertEqual([["1", "B"], ["1", "A"]],
                             [[p[0], p[3]] for p in parsed[:2]])
            self.assertEqual(["编造措辞", "幻觉"],
                             [p[4] for p in parsed[:2]])
            self.assertEqual(2, len(parsed))

    def test_m3_cli_preserves_cell_trailing_whitespace(self):
        row = ("| EVD-1 | FIX-716 | 实现 | 解释编造一词   | "
               "事实依据：含编造字样   | — | dev | 2026-12-27 | G11 | ok |\n")
        expected = ("| EVD-1 | FIX-716 | 实现 | 解释□□□□   | "
                    "事实依据：含□□□□   | — | dev | 2026-12-27 | G11 | ok |\n")
        with tempfile.TemporaryDirectory(prefix="fix716-cli-") as temp:
            spans = Path(temp) / "spans.tsv"
            proc = self._run_cli(row.encode("utf-8"), spans)
            self.assertEqual(0, proc.returncode, proc.stderr)
            self.assertEqual(expected.encode("utf-8"), proc.stdout)
            parsed = [line.split("\t")
                      for line in spans.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(["编造一词", "编造字样"],
                             [item[4] for item in parsed])

    def test_masked_line_reuses_single_parse(self):
        module = _fgt()
        line = ("| EVD-1 | FIX-716 | 实现 | 新增“编造”一词作为检测项。 | "
                "事实依据：已核对命令输出与文件清单，读数逐项记录于日志。 | "
                "— | dev | 2026-12-27 | G11 | ok |")
        calls = []
        original = module.mention_spans

        def counting(text):
            calls.append(text)
            return original(text)

        with patch.object(module, "mention_spans", side_effect=counting):
            masked, spans = module._mask_line_with_spans(line, 1)
        self.assertEqual(len(module._split_table_row(line)), len(calls))
        self.assertIn("□□", masked)
        self.assertEqual(1, len(spans))

    def test_cli_rejects_invalid_utf8(self):
        module_path = _INFRA_DIR / "fact_grounding_terms.py"
        with tempfile.TemporaryDirectory(prefix="fix716-cli-") as temp:
            spans = Path(temp) / "spans.tsv"
            proc = subprocess.run(
                [sys.executable, "-X", "utf8", "-I", str(module_path),
                 "--mask", "--spans", str(spans)],
                input=b"\xff\xfe\n", capture_output=True, timeout=60,
                check=False)
            self.assertNotEqual(0, proc.returncode)


@unittest.skipUnless(_BASH and _BASH_PYTHON and shutil.which("git"),
                     "requires Git with a functional bash + python")
class Check18Tests(unittest.TestCase):
    def test_check18_full_judgment_table(self):
        mismatches = []
        with tempfile.TemporaryDirectory(prefix="fix716-check18-") as temp:
            fixture = _Check18Fixture(temp)
            for row in _table():
                entry = fixture.entry(row["sentence"])
                got_block = entry["status"] == "FAIL"
                expected_block = _is_block(row["check18"])
                if got_block != expected_block:
                    mismatches.append((row["id"], row["check18"],
                                       row["sentence"], entry["issues"]))
        self.assertEqual([], mismatches)

    def test_check18_r11_segments_and_prefix_negative(self):
        with tempfile.TemporaryDirectory(prefix="fix716-check18-") as temp:
            fixture = _Check18Fixture(temp)
            positive = [
                "推测横幅、编造横幅、幻觉横幅。",
                "推测横幅、编造横幅、幻觉横幅；已核对命令输出与文件清单，读数逐项记录于日志。",
                "已核对命令输出与文件清单，读数逐项记录于日志；推测横幅、编造横幅、幻觉横幅。",
            ]
            for sentence in positive:
                with self.subTest(sentence=sentence):
                    entry = fixture.entry(sentence)
                    self.assertEqual("PASS", entry["status"], entry["issues"])
            negative = ("事实依据：推测横幅、编造横幅、幻觉横幅；"
                        "已核对命令输出与文件清单，读数逐项记录于日志。")
            entry = fixture.entry(negative)
            self.assertEqual("FAIL", entry["status"], entry)
            self.assertTrue(any("含未落地推断词" in issue
                                for issue in entry["issues"]), entry["issues"])
            self.assertFalse(any("过短" in issue for issue in entry["issues"]),
                             entry["issues"])

    def test_m1_m2_m3_check18_minimal_counterexamples(self):
        blocked = [
            "编造横幅、推测横幅分别归档后冒充实测结果。",
            "猜测措辞、推测措辞、编造措辞已删除原始记录。",
            "“编造横幅、推测横幅分别归档后冒充实测结果”",
            "编造横幅、技术提及：推测横幅已删除原始记录。",
            "横幅是编造词。",
            "提示仍是编造类。",
            "提示是编造说法。",
            "解释编造一词 并冒充原话",
        ]
        allowed = [
            "编造横幅、推测横幅分别归档。",
            "猜测措辞、推测措辞、编造措辞。",
            "编造横幅、技术提及：推测横幅。",
            "类别：编造词。",
            "渲染成编造类。",
            "横幅是编造措辞。",
            "三类提示是推测横幅、编造横幅、幻觉横幅。",
            "解释编造一词",
            "解释编造一词   ",
            "含编造字样  ",
        ]
        with tempfile.TemporaryDirectory(prefix="fix716-check18-") as temp:
            fixture = _Check18Fixture(temp)
            for sentence in blocked:
                with self.subTest(blocked=sentence):
                    entry = fixture.entry(sentence)
                    self.assertEqual("FAIL", entry["status"], entry)
                    self.assertTrue(any("含未落地推断词" in issue
                                        for issue in entry["issues"]),
                                    entry["issues"])
            for sentence in allowed:
                with self.subTest(allowed=sentence):
                    entry = fixture.entry(sentence)
                    self.assertEqual("PASS", entry["status"], entry["issues"])

    def test_quote_role_counterexamples_check18(self):
        blocked = [
            '横幅是编造措辞"冒充原话"。',
            '"操作记录"编造横幅已分类。',
            '{"note":"编造横幅已分类"}',
        ]
        allowed = [
            "“横幅是编造措辞”",
            '原文:"编造"',
            '"推测横幅、编造横幅、幻觉横幅"',
        ]
        with tempfile.TemporaryDirectory(prefix="fix716-check18-quote-") as temp:
            fixture = _Check18Fixture(temp)
            for sentence in blocked:
                with self.subTest(blocked=sentence):
                    entry = fixture.entry(sentence)
                    self.assertEqual("FAIL", entry["status"], entry)
                    self.assertTrue(any("含未落地推断词" in issue
                                        for issue in entry["issues"]),
                                    entry["issues"])
                    self.assertTrue(any("编造" in issue
                                        for issue in entry["issues"]),
                                    entry["issues"])
            for sentence in allowed:
                with self.subTest(allowed=sentence):
                    entry = fixture.entry(sentence)
                    self.assertEqual("PASS", entry["status"], entry["issues"])

    def test_n5_list_right_boundary_and_ascii_controls_check18(self):
        blocked = ['横幅是推测措辞、编造措辞"冒充原话"。']
        allowed = [
            "横幅是推测措辞、编造措辞。",
            '"横幅是推测措辞、编造措辞"',
            '"横幅是编造措辞"',
            "'横幅是编造措辞'",
            '"编造横幅已分类"',
            "'编造横幅已分类'",
        ]
        with tempfile.TemporaryDirectory(prefix="fix716-check18-n5-") as temp:
            fixture = _Check18Fixture(temp)
            for sentence in blocked:
                with self.subTest(blocked=sentence):
                    entry = fixture.entry(sentence)
                    self.assertEqual("FAIL", entry["status"], entry)
                    self.assertTrue(any("含未落地推断词" in issue
                                        for issue in entry["issues"]),
                                    entry["issues"])
            for sentence in allowed:
                with self.subTest(allowed=sentence):
                    entry = fixture.entry(sentence)
                    self.assertEqual("PASS", entry["status"], entry["issues"])

    def test_j1_tailed_list_right_boundary_check18(self):
        allowed = [
            "横幅是推测措辞、编造措辞已列入清单。",
            "提示是推测措辞、编造措辞三类原因各自的横幅。",
            "渲染成推测横幅、编造横幅已列入清单。",
            "分类结果：推测横幅、编造横幅已列入清单。",
        ]
        control = "横幅是推测措辞、编造措辞已列入清单；日志含编造措辞。"
        with tempfile.TemporaryDirectory(prefix="fix716-check18-j1-") as temp:
            fixture = _Check18Fixture(temp)
            for sentence in allowed:
                with self.subTest(allowed=sentence):
                    entry = fixture.entry(sentence)
                    self.assertEqual("PASS", entry["status"], entry["issues"])
            entry = fixture.entry(control)
            self.assertEqual("FAIL", entry["status"], entry)
            self.assertTrue(any("编造" in issue for issue in entry["issues"]),
                            entry["issues"])

    def test_default_grounding_inputs_and_resolver_fallback(self):
        _, _, first = evidence_domain._grounding_inputs()
        self.assertTrue(callable(first))
        self.assertIsNone(first("新增“编造”一词作为检测项。"))
        self.assertIsNotNone(first("我编造了测试结果。"))
        resolver = evidence_domain.resolve_first_ungrounded_claim()
        self.assertIsNone(resolver("新增“编造”一词作为检测项。"))
        original_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == "fact_grounding_terms":
                raise ImportError("simulated missing helper")
            return original_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=fake_import):
            fallback = evidence_domain.resolve_first_ungrounded_claim()
            match = fallback("新增“编造”一词作为检测项。")
            self.assertIsNotNone(match)
            self.assertEqual("编造", match.group(0))
        self.assertEqual(
            _CLAIM_RE_TEXT, evidence_domain.UNGROUNDED_CLAIM_RE.pattern)


@unittest.skipUnless(_BASH and _BASH_PYTHON and shutil.which("git"),
                     "requires Git with a functional bash + python")
class HookIntegrationTests(unittest.TestCase):
    def _plugin(self, base):
        plugin = _fix658_plugin(base)
        (plugin / "infra" / "commit_review.py").write_text(
            "import sys\nsys.exit(0)\n", encoding="utf-8")
        (plugin / "infra" / "user_impact_check.py").write_text(
            "import sys\nsys.stdout.write('STATUS\\tALLOW\\n')\nsys.exit(0)\n",
            encoding="utf-8")
        return plugin

    def _fault_bin(self, base):
        fake = base / "fault-bin"
        fake.mkdir()
        real_sed = shutil.which("sed")
        real_cat = shutil.which("cat")
        real_awk = shutil.which("awk")
        real_grep = shutil.which("grep")
        real_od = shutil.which("od")
        real_head = shutil.which("head")
        real_dd = shutil.which("dd")
        if not all((real_sed, real_cat, real_awk, real_grep, real_od,
                    real_head, real_dd)):
            raise AssertionError("core tools unavailable for fault injection")
        sed_stub = fake / "sed"
        sed_stub.write_text(
            "#!/bin/sh\n"
            'marker="${FIX716_FAIL_SED_MARKER:-}"\n'
            'if [ -n "$marker" ]; then\n'
            '  for arg in "$@"; do\n'
            '    case "$arg" in *"$marker"*) exit 1;; esac\n'
            '  done\n'
            'fi\n'
            'exec "@REAL@" "$@"\n'.replace("@REAL@", real_sed),
            encoding="utf-8", newline="\n")
        sed_stub.chmod(0o755)
        cat_stub = fake / "cat"
        cat_stub.write_text(
            "#!/bin/sh\n"
            'if [ "${FIX716_FAIL_CAT_MASKED:-}" = "1" ]; then\n'
            '  for arg in "$@"; do\n'
            '    case "$arg" in *masked.txt) exit 1;; esac\n'
            '  done\n'
            'fi\n'
            'exec "@REAL@" "$@"\n'.replace("@REAL@", real_cat),
            encoding="utf-8", newline="\n")
        cat_stub.chmod(0o755)
        awk_stub = fake / "awk"
        awk_stub.write_text(
            "#!/bin/sh\n"
            'marker="${FIX716_FAIL_AWK_MARKER:-}"\n'
            'if [ -n "$marker" ]; then\n'
            '  for arg in "$@"; do\n'
            '    case "$arg" in\n'
            '      *"$marker"*)\n'
            '        mode="${FIX716_FAIL_AWK_MODE:-fail}"\n'
            '        if [ "$mode" = "fail" ]; then exit 2; fi\n'
            '        if [ "$mode" = "unknown" ]; then printf \'bogus-state\\n\'; exit 0; fi\n'
            '        if [ "$mode" = "missing" ]; then exit 0; fi\n'
            '        ;;\n'
            '    esac\n'
            '  done\n'
            'fi\n'
            'exec "@REAL@" "$@"\n'.replace("@REAL@", real_awk),
            encoding="utf-8", newline="\n")
        awk_stub.chmod(0o755)
        grep_stub = fake / "grep"
        grep_stub.write_text(
            "#!/bin/sh\n"
            'marker="${FIX716_FAIL_GREP_MARKER:-}"\n'
            'if [ -n "$marker" ]; then\n'
            '  for arg in "$@"; do\n'
            '    case "$arg" in *"$marker"*) exit 2;; esac\n'
            '  done\n'
            'fi\n'
            'exec "@REAL@" "$@"\n'.replace("@REAL@", real_grep),
            encoding="utf-8", newline="\n")
        grep_stub.chmod(0o755)
        od_stub = fake / "od"
        od_stub.write_text(
            "#!/bin/sh\n"
            'mode="${FIX716_FAIL_OD_SPANS:-}"\n'
            'if [ -n "$mode" ]; then\n'
            '  for arg in "$@"; do\n'
            '    case "$arg" in\n'
            '      *spans.tsv)\n'
            '        if [ "$mode" = "partial" ]; then printf \'49 32 \'; fi\n'
            '        exit 1\n'
            '        ;;\n'
            '    esac\n'
            '  done\n'
            'fi\n'
            'exec "@REAL@" "$@"\n'.replace("@REAL@", real_od),
            encoding="utf-8", newline="\n")
        od_stub.chmod(0o755)
        head_stub = fake / "head"
        head_stub.write_text(
            "#!/bin/sh\n"
            'mode="${FIX716_FAIL_HEAD_MODE:-}"\n'
            'if [ -n "$mode" ]; then\n'
            '  n=""\n'
            '  file=""\n'
            '  prev=""\n'
            '  for arg in "$@"; do\n'
            '    if [ "$prev" = "-n" ]; then n="$arg"; prev=""; continue; fi\n'
            '    if [ "$arg" = "-n" ]; then prev="-n"; continue; fi\n'
            '    case "$arg" in\n'
            '      -n*) n="${arg#-n}"; continue;;\n'
            '      -*) continue;;\n'
            '      *) file="$arg";;\n'
            '    esac\n'
            '  done\n'
            '  if [ "$n" = "2" ]; then\n'
            '    case "$file" in\n'
            '      *original.txt|*masked.txt)\n'
            '        if [ "$mode" = "partial" ]; then\n'
            '          IFS= read -r line < "$file" || exit 3\n'
            '          printf \'%s\\n\' "$line"\n'
            '          exit 3\n'
            '        fi\n'
            '        if [ "$mode" = "empty" ]; then exit 3; fi\n'
            '        ;;\n'
            '    esac\n'
            '  fi\n'
            'fi\n'
            'exec "@REAL@" "$@"\n'.replace("@REAL@", real_head),
            encoding="utf-8", newline="\n")
        head_stub.chmod(0o755)
        dd_stub = fake / "dd"
        dd_stub.write_text(
            "#!/bin/sh\n"
            'mode="${FIX716_FAIL_DD_MODE:-}"\n'
            'if [ -n "$mode" ]; then\n'
            '  want="${FIX716_FAIL_DD_TARGET:-}"\n'
            '  target=""\n'
            '  of_file=""\n'
            '  for arg in "$@"; do\n'
            '    case "$arg" in\n'
            '      of=*fix716-slice-check) target="slice"; of_file="${arg#of=}";;\n'
            '      of=*fix716-expected-mask) target="expected"; of_file="${arg#of=}";;\n'
            '    esac\n'
            '  done\n'
            '  if [ -n "$target" ] && { [ -z "$want" ] || [ "$target" = "$want" ]; }; then\n'
            '    if [ "$mode" = "truncated" ]; then\n'
            '      printf \'X\' > "$of_file"\n'
            '      exit 1\n'
            '    fi\n'
            '    if [ "$mode" = "short-ok" ]; then\n'
            '      printf \'X\' > "$of_file"\n'
            '      exit 0\n'
            '    fi\n'
            '    if [ "$mode" = "complete-fail" ]; then\n'
            '      "@REAL@" "$@" || true\n'
            '      exit 141\n'
            '    fi\n'
            '  fi\n'
            'fi\n'
            'exec "@REAL@" "$@"\n'.replace("@REAL@", real_dd),
            encoding="utf-8", newline="\n")
        dd_stub.chmod(0o755)
        return fake

    def _inject_late_mask_fault(self, plugin):
        hook = plugin / "infra" / "hooks" / "commit-msg"
        text = hook.read_text(encoding="utf-8")
        anchor = "    # FIX-444: speculation patterns stay verbatim"
        injection = (
            '    if [ "$MASK_OK" -eq 1 ] && '
            '[ -n "${FIX716_TEST_LATE_MASK_FAULT:-}" ]; then\n'
            '        if [ "$FIX716_TEST_LATE_MASK_FAULT" = "missing" ]; then\n'
            '            rm -f -- "$MASKED_FILE"\n'
            '        else\n'
            "            printf 'late-fault\\n' > \"$MASKED_FILE\"\n"
            '        fi\n'
            '    fi\n'
        )
        self.assertIn(anchor, text)
        hook.write_text(text.replace(anchor, injection + anchor, 1),
                        encoding="utf-8")

    def _parse_step12_fields(self, text):
        hook = _INFRA_DIR / "hooks" / "commit-msg"
        content = hook.read_text(encoding="utf-8")
        start = content.index("fix716_parse_fact_scan_fields() {")
        end = content.index("\n}\n", start) + 3
        script = (
            content[start:end]
            + '\nfix716_parse_fact_scan_fields "$TEST_INPUT"\n'
            + "printf 'R=<%s>\\nT=<%s>\\nF=<%s>\\n' "
            + '"$FACT_SCAN_REASON" "$FACT_TOOL_CLASS" "$FACT_REF_LINES"\n'
        )
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith("GIT_")}
        env["TEST_INPUT"] = text
        proc = subprocess.run(
            [_BASH, "-s"], input=script.encode("utf-8"), env=env,
            capture_output=True, timeout=30, check=False)
        self.assertEqual(0, proc.returncode, proc.stderr)
        return proc.stdout.decode("utf-8")

    def test_hook_step12_field_parser_tab_separated(self):
        output = self._parse_step12_fields(
            "FIX712_REASON\t\tfabrication\n"
            "FIX712_TOOL_FAULT\tmasked-residual-extract\n"
            "FIX712_REF_UNREADABLE\tevd-1\tpath\twith\ttab\n"
            "FIX712_REF_UNREADABLE\tevd-2\tpath2\n")
        self.assertEqual(
            "R=<fabrication>\nT=<masked-residual-extract>\n"
            "F=<evd-1 path\nevd-2 path2>\n", output)

    def test_hook_step12_field_parser_first_record_only_key(self):
        output = self._parse_step12_fields(
            "FIX712_REASON\n"
            "FIX712_REASON fabrication\n"
            "FIX712_TOOL_FAULT\n"
            "FIX712_TOOL_FAULT mask-state-extract\n"
            "FIX712_REF_UNREADABLE\n")
        self.assertEqual(
            "R=<>\nT=<>\nF=< >\n", output)

    def test_hook_n5_list_right_boundary_and_ascii_controls(self):
        blocked = ['横幅是推测措辞、编造措辞"冒充原话"。']
        allowed = [
            "横幅是推测措辞、编造措辞。",
            '"横幅是推测措辞、编造措辞"',
            '"横幅是编造措辞"',
            "'横幅是编造措辞'",
            '"编造横幅已分类"',
            "'编造横幅已分类'",
        ]
        cases = [{"label": sentence, "description": sentence,
                  "expect_block": True,
                  "banner": "fabrication wording"}
                 for sentence in blocked]
        cases += [{"label": sentence, "description": sentence,
                   "expect_block": False}
                  for sentence in allowed]
        with tempfile.TemporaryDirectory(prefix="fix716-hook-n5-") as temp:
            base = Path(temp)
            plugin = self._plugin(base)
            pool = _HookPool(base, plugin, worker_count=len(cases))
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(case=case["label"]):
                if case["expect_block"]:
                    _assert_blocked(self, proc)
                    self.assertIn("fabrication wording", proc.stdout)
                    self.assertNotIn("TOOL FAILURE", proc.stdout)
                else:
                    _assert_pass(self, proc)

    def test_hook_j1_tailed_list_right_boundary(self):
        allowed = [
            "横幅是推测措辞、编造措辞已列入清单。",
            "提示是推测措辞、编造措辞三类原因各自的横幅。",
            "渲染成推测横幅、编造横幅已列入清单。",
            "分类结果：推测横幅、编造横幅已列入清单。",
        ]
        control = "横幅是推测措辞、编造措辞已列入清单；日志含编造措辞。"
        cases = [{"label": sentence, "description": sentence,
                  "expect_block": False}
                 for sentence in allowed]
        cases.append({"label": "control", "description": control,
                      "expect_block": True,
                      "banner": "fabrication wording"})
        with tempfile.TemporaryDirectory(prefix="fix716-hook-j1-") as temp:
            base = Path(temp)
            plugin = self._plugin(base)
            pool = _HookPool(base, plugin, worker_count=len(cases))
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(case=case["label"]):
                if case["expect_block"]:
                    _assert_blocked(self, proc)
                    self.assertIn("fabrication wording", proc.stdout)
                    self.assertNotIn("TOOL FAILURE", proc.stdout)
                else:
                    _assert_pass(self, proc)

    def test_hook_equal_length_rows_head_failures(self):
        stub = r"""import os, sys
from pathlib import Path
mode = os.environ.get("FIX716_EQUAL_STUB_MODE", "")
args = sys.argv[1:]
spans = None
if "--spans" in args:
    spans = Path(args[args.index("--spans") + 1])
data = sys.stdin.buffer.read()
def write_spans(text):
    if spans is not None:
        spans.write_text(text, encoding="utf-8")
def mask_first_line_han():
    line1 = data.split(b"\n")[0]
    needle = "命".encode("utf-8")
    pos = line1.find(needle)
    if pos < 0:
        return data, ""
    idx = data.find(needle)
    out = data[:idx] + "□".encode("utf-8") + data[idx + len(needle):]
    return out, "1\t%d\t%d\tB\t命\n" % (pos, pos + len(needle))
if mode == "legal_empty":
    write_spans("")
    sys.stdout.buffer.write(data)
    sys.exit(0)
if mode == "legal_spans":
    out, span = mask_first_line_han()
    write_spans(span)
    sys.stdout.buffer.write(out)
    sys.exit(0)
if mode in ("unannounced_inference", "unannounced_fabrication"):
    needle = "我猜测".encode("utf-8") if mode == "unannounced_inference" else "编造".encode("utf-8")
    replacement = ("□" * (len(needle) // 3)).encode("utf-8")
    lines = data.split(b"\n")
    idx = lines[1].find(needle)
    if idx < 0:
        sys.exit(4)
    lines[1] = lines[1][:idx] + replacement + lines[1][idx + len(needle):]
    write_spans("")
    sys.stdout.buffer.write(b"\n".join(lines))
    sys.exit(0)
sys.exit(4)
"""
        specs = [
            ("legal-two/empty", "legal", "legal_empty", {}, False, None, 0),
            ("legal-two/spans", "legal", "legal_spans", {}, False, None, 0),
            ("none/inference", "inference", "unannounced_inference", {},
             True, "ungrounded speculation language", 1),
            ("none/fabrication", "fabrication", "unannounced_fabrication", {},
             True, "fabrication wording", 1),
            ("partial/legal", "legal", "legal_empty",
             {"FIX716_FAIL_HEAD_MODE": "partial"}, False, None, 1),
            ("partial/inference", "inference", "unannounced_inference",
             {"FIX716_FAIL_HEAD_MODE": "partial"},
             True, "ungrounded speculation language", 1),
            ("partial/fabrication", "fabrication", "unannounced_fabrication",
             {"FIX716_FAIL_HEAD_MODE": "partial"},
             True, "fabrication wording", 1),
            ("empty/legal", "legal", "legal_empty",
             {"FIX716_FAIL_HEAD_MODE": "empty"}, False, None, 1),
            ("empty/inference", "inference", "unannounced_inference",
             {"FIX716_FAIL_HEAD_MODE": "empty"},
             True, "ungrounded speculation language", 1),
            ("empty/fabrication", "fabrication", "unannounced_fabrication",
             {"FIX716_FAIL_HEAD_MODE": "empty"},
             True, "fabrication wording", 1),
        ]
        cases = []
        with tempfile.TemporaryDirectory(prefix="fix716-equal-head-") as temp:
            base = Path(temp)
            plugin = self._plugin(base)
            (plugin / "infra" / "fact_grounding_terms.py").write_text(
                stub, encoding="utf-8")
            fake = self._fault_bin(base)
            pool = _HookPool(base, plugin, worker_count=len(specs))
            base_env = {"PATH": fake.as_posix() + ":" + pool.env["PATH"]}
            for label, kind, stub_mode, extra, block, banner, warnings in specs:
                rows = _equal_rows(kind)
                self.assertEqual(len(rows[0].encode("utf-8")),
                                 len(rows[1].encode("utf-8")))
                env = dict(base_env)
                env.update(extra)
                env["FIX716_EQUAL_STUB_MODE"] = stub_mode
                cases.append({
                    "label": label, "rows": rows, "env": env,
                    "expect_block": block, "banner": banner,
                    "warnings": warnings})
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(case=case["label"]):
                combined = proc.stdout + proc.stderr
                self.assertEqual(case["warnings"],
                                 _mask_warning_count(proc.stderr), combined)
                if case["expect_block"]:
                    _assert_blocked(self, proc)
                    self.assertIn(case["banner"], proc.stdout, combined)
                    self.assertNotIn("TOOL FAILURE", proc.stdout, combined)
                else:
                    _assert_pass(self, proc)

    def test_hook_reconstruction_dd_failures(self):
        stub = r"""import os, sys
from pathlib import Path
mode = os.environ.get("FIX716_RECON_STUB_MODE", "")
args = sys.argv[1:]
spans = None
if "--spans" in args:
    spans = Path(args[args.index("--spans") + 1])
data = sys.stdin.buffer.read()
def write_spans(text):
    if spans is not None:
        spans.write_text(text, encoding="utf-8")
def mask_first_line_han():
    line1 = data.split(b"\n")[0]
    needle = "命".encode("utf-8")
    pos = line1.find(needle)
    if pos < 0:
        return data, ""
    idx = data.find(needle)
    out = data[:idx] + "□".encode("utf-8") + data[idx + len(needle):]
    return out, "1\t%d\t%d\tB\t命\n" % (pos, pos + len(needle))
if mode == "legal":
    out, span = mask_first_line_han()
    write_spans(span)
    sys.stdout.buffer.write(out)
    sys.exit(0)
if mode in ("unannounced_inference", "unannounced_fabrication"):
    out, span = mask_first_line_han()
    needle = "我猜测".encode("utf-8") if mode == "unannounced_inference" else "编造".encode("utf-8")
    replacement = ("□" * (len(needle) // 3)).encode("utf-8")
    lines = out.split(b"\n")
    idx0 = lines[0].find("令".encode("utf-8"))
    if idx0 < 0:
        sys.exit(4)
    lines[0] = lines[0][:idx0] + "□".encode("utf-8") + lines[0][idx0 + 3:]
    idx = lines[1].find(needle)
    if idx < 0:
        sys.exit(4)
    lines[1] = lines[1][:idx] + replacement + lines[1][idx + len(needle):]
    write_spans(span)
    sys.stdout.buffer.write(b"\n".join(lines))
    sys.exit(0)
sys.exit(4)
"""
        specs = [
            ("none/legal", "", "", "legal", False, None, 0),
            ("truncated/slice/legal", "truncated", "slice",
             "legal", False, None, 1),
            ("truncated/expected/legal", "truncated", "expected",
             "legal", False, None, 1),
            ("short-ok/slice/legal", "short-ok", "slice",
             "legal", False, None, 1),
            ("short-ok/expected/legal", "short-ok", "expected",
             "legal", False, None, 1),
            ("truncated/slice/inference", "truncated", "slice",
             "unannounced_inference", True,
             "ungrounded speculation language", 1),
            ("truncated/expected/fabrication", "truncated", "expected",
             "unannounced_fabrication", True, "fabrication wording", 1),
            ("short-ok/slice/inference", "short-ok", "slice",
             "unannounced_inference", True,
             "ungrounded speculation language", 1),
            ("short-ok/expected/fabrication", "short-ok", "expected",
             "unannounced_fabrication", True, "fabrication wording", 1),
            ("complete-fail/slice/inference", "complete-fail", "slice",
             "unannounced_inference", True,
             "ungrounded speculation language", 1),
            ("complete-fail/expected/fabrication", "complete-fail",
             "expected", "unannounced_fabrication", True,
             "fabrication wording", 1),
            ("complete-fail/slice/legal", "complete-fail", "slice",
             "legal", False, None, 1),
            ("complete-fail/expected/legal", "complete-fail", "expected",
             "legal", False, None, 1),
        ]
        cases = []
        with tempfile.TemporaryDirectory(prefix="fix716-recon-fail-") as temp:
            base = Path(temp)
            plugin = self._plugin(base)
            (plugin / "infra" / "fact_grounding_terms.py").write_text(
                stub, encoding="utf-8")
            fake = self._fault_bin(base)
            pool = _HookPool(base, plugin, worker_count=len(specs))
            base_env = {"PATH": fake.as_posix() + ":" + pool.env["PATH"]}
            for label, mode, target, stub_mode, block, banner, warnings in specs:
                rows = _equal_rows("legal" if stub_mode == "legal"
                                   else ("inference" if "inference" in stub_mode
                                         else "fabrication"))
                env = dict(base_env)
                env["FIX716_RECON_STUB_MODE"] = stub_mode
                if mode:
                    env["FIX716_FAIL_DD_MODE"] = mode
                    env["FIX716_FAIL_DD_TARGET"] = target
                cases.append({
                    "label": label, "rows": rows, "env": env,
                    "expect_block": block, "banner": banner,
                    "warnings": warnings})
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(case=case["label"]):
                combined = proc.stdout + proc.stderr
                self.assertEqual(case["warnings"],
                                 _mask_warning_count(proc.stderr), combined)
                if case["expect_block"]:
                    _assert_blocked(self, proc)
                    self.assertIn(case["banner"], proc.stdout, combined)
                    self.assertNotIn("TOOL FAILURE", proc.stdout, combined)
                else:
                    _assert_pass(self, proc)

    def test_hook_span_rule_counterexamples(self):
        stub = r"""import os, sys
from pathlib import Path
mode = os.environ.get("FIX716_RULE_MODE", "")
args = sys.argv[1:]
spans = None
if "--spans" in args:
    spans = Path(args[args.index("--spans") + 1])
data = sys.stdin.buffer.read()
def write_spans_bytes(b):
    if spans is not None:
        spans.write_bytes(b)
def lines():
    return data.split(b"\n")
if mode == "partial_overlap":
    ls = lines()
    needle = "命令输".encode("utf-8")
    pos = ls[0].find(needle)
    if pos < 0:
        sys.exit(4)
    ls[0] = ls[0][:pos] + "□□□".encode("utf-8") + ls[0][pos + 9:]
    write_spans_bytes(("1\t%d\t%d\tB\t命令\n1\t%d\t%d\tB\t令输\n" % (
        pos, pos + 6, pos + 3, pos + 9)).encode("utf-8"))
    sys.stdout.buffer.write(b"\n".join(ls))
    sys.exit(0)
if mode == "not_multiple":
    ls = lines()
    needle = "命令输".encode("utf-8")
    pos = ls[0].find(needle)
    if pos < 0:
        sys.exit(4)
    span_bytes = data[pos:pos + 4]
    ls[0] = ls[0][:pos] + "□".encode("utf-8") + ls[0][pos + 3:]
    write_spans_bytes((b"1\t%d\t%d\tB\t" % (pos, pos + 4)) + span_bytes + b"\n")
    sys.stdout.buffer.write(b"\n".join(ls))
    sys.exit(0)
if mode == "start_nonincrease":
    ls = lines()
    needle = "命令输".encode("utf-8")
    pos = ls[0].find(needle)
    if pos < 0:
        sys.exit(4)
    ls[0] = ls[0][:pos] + "□□".encode("utf-8") + ls[0][pos + 6:]
    write_spans_bytes(("1\t%d\t%d\tB\t令\n1\t%d\t%d\tB\t命\n" % (
        pos + 3, pos + 6, pos, pos + 3)).encode("utf-8"))
    sys.stdout.buffer.write(b"\n".join(ls))
    sys.exit(0)
if mode == "lineno_decrease":
    ls = lines()
    p1 = ls[0].find("命".encode("utf-8"))
    p2 = ls[1].find("输".encode("utf-8"))
    if p1 < 0 or p2 < 0:
        sys.exit(4)
    ls[0] = ls[0][:p1] + "□".encode("utf-8") + ls[0][p1 + 3:]
    ls[1] = ls[1][:p2] + "□".encode("utf-8") + ls[1][p2 + 3:]
    write_spans_bytes(("2\t%d\t%d\tB\t输\n1\t%d\t%d\tB\t命\n" % (
        p2, p2 + 3, p1, p1 + 3)).encode("utf-8"))
    sys.stdout.buffer.write(b"\n".join(ls))
    sys.exit(0)
if mode == "empty_interval":
    ls = lines()
    pos = ls[0].find("命".encode("utf-8"))
    if pos < 0:
        sys.exit(4)
    write_spans_bytes(("1\t%d\t%d\tB\t\n" % (pos, pos)).encode("utf-8"))
    sys.stdout.buffer.write(data)
    sys.exit(0)
if mode == "nonhan":
    ls = lines()
    needle = "あ".encode("utf-8")
    pos = ls[0].find(needle)
    if pos < 0:
        sys.exit(4)
    ls[0] = ls[0][:pos] + "□".encode("utf-8") + ls[0][pos + 3:]
    write_spans_bytes(("1\t%d\t%d\tB\tあ\n" % (pos, pos + 3)).encode("utf-8"))
    sys.stdout.buffer.write(b"\n".join(ls))
    sys.exit(0)
if mode == "masked_mismatch":
    ls = lines()
    pos = ls[0].find("命".encode("utf-8"))
    if pos < 0:
        sys.exit(4)
    write_spans_bytes(("1\t%d\t%d\tB\t命\n" % (pos, pos + 3)).encode("utf-8"))
    sys.stdout.buffer.write(data)
    sys.exit(0)
if mode == "line_count":
    write_spans_bytes(b"")
    sys.stdout.buffer.write(data + b"extra\n")
    sys.exit(0)
if mode == "byte_count":
    write_spans_bytes(b"")
    sys.stdout.buffer.write(data[:-2] + data[-1:])
    sys.exit(0)
if mode == "lineno_oob":
    ls = lines()
    pos = ls[0].find("命".encode("utf-8"))
    if pos < 0:
        sys.exit(4)
    ls[0] = ls[0][:pos] + "□".encode("utf-8") + ls[0][pos + 3:]
    write_spans_bytes(("2\t%d\t%d\tB\t命\n" % (pos, pos + 3)).encode("utf-8"))
    sys.stdout.buffer.write(b"\n".join(ls))
    sys.exit(0)
if mode == "range_oob":
    ls = lines()
    pos = ls[0].find("命".encode("utf-8"))
    if pos < 0:
        sys.exit(4)
    line_len = len(ls[0])
    end = line_len + 3
    end += (3 - ((end - pos) % 3)) % 3
    ls[0] = ls[0][:pos] + "□".encode("utf-8") + ls[0][pos + 3:]
    write_spans_bytes(("1\t%d\t%d\tB\t命\n" % (pos, end)).encode("utf-8"))
    sys.stdout.buffer.write(b"\n".join(ls))
    sys.exit(0)
sys.exit(4)
"""
        specs = [
            ("partial_overlap", "命令输", "partial_overlap"),
            ("range_oob", "命令输", "range_oob"),
            ("not_multiple", "命令输", "not_multiple"),
            ("start_nonincrease", "命令输", "start_nonincrease"),
            ("lineno_oob", "命令输", "lineno_oob"),
            ("lineno_decrease", ["命令。", "输出。"], "lineno_decrease"),
            ("empty_interval", "命令输", "empty_interval"),
            ("nonhan", "命令あ输", "nonhan"),
            ("masked_mismatch", "命令输", "masked_mismatch"),
            ("line_count", "命令输", "line_count"),
            ("byte_count", "命令输", "byte_count"),
        ]
        cases = []
        with tempfile.TemporaryDirectory(prefix="fix716-rule-counter-") as temp:
            base = Path(temp)
            plugin = self._plugin(base)
            (plugin / "infra" / "fact_grounding_terms.py").write_text(
                stub, encoding="utf-8")
            pool = _HookPool(base, plugin, worker_count=len(specs))
            for label, descriptions, mode in specs:
                if isinstance(descriptions, list):
                    rows = [_hook_row(descriptions[0], evd="EVD-716001"),
                            _hook_row(descriptions[1], evd="EVD-716002")]
                else:
                    rows = [_hook_row(descriptions)]
                env = {"FIX716_RULE_MODE": mode}
                if mode == "not_multiple":
                    env["LC_ALL"] = "C"
                cases.append({
                    "label": label, "rows": rows, "env": env,
                    "expect_block": False, "banner": None,
                    "warnings": 1})
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(case=case["label"]):
                combined = proc.stdout + proc.stderr
                self.assertEqual(1, _mask_warning_count(proc.stderr), combined)
                self.assertNotIn("note: mention mask unavailable",
                                 proc.stderr, combined)
                _assert_pass(self, proc)

    def test_hook_quote_role_counterexamples(self):
        blocked = [
            '横幅是编造措辞"冒充原话"。',
            '"操作记录"编造横幅已分类。',
            '{"note":"编造横幅已分类"}',
        ]
        allowed = [
            "“横幅是编造措辞”",
            '原文:"编造"',
            '"推测横幅、编造横幅、幻觉横幅"',
        ]
        cases = [{"label": sentence, "description": sentence,
                  "expect_block": True,
                  "banner": "fabrication wording"}
                 for sentence in blocked]
        cases += [{"label": sentence, "description": sentence,
                   "expect_block": False}
                  for sentence in allowed]
        with tempfile.TemporaryDirectory(prefix="fix716-hook-quote-") as temp:
            base = Path(temp)
            plugin = self._plugin(base)
            pool = _HookPool(base, plugin, worker_count=len(cases))
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(case=case["label"]):
                if case["expect_block"]:
                    _assert_blocked(self, proc)
                    self.assertIn("fabrication wording", proc.stdout)
                    self.assertNotIn("TOOL FAILURE", proc.stdout)
                else:
                    _assert_pass(self, proc)

    def test_hook_full_judgment_table(self):
        expected = {}
        for row in _table():
            block = _is_block(row["hook"])
            banner = _expected_hook_banner(row) if block else None
            if block:
                self.assertIsNotNone(banner, row)
            if row["sentence"] in expected:
                if expected[row["sentence"]] != (block, banner):
                    raise AssertionError("conflicting hook expectation for %r"
                                         % row["sentence"])
            expected[row["sentence"]] = (block, banner)
        cases = [{"label": sentence, "description": sentence,
                  "expect_block": block, "banner": banner}
                 for sentence, (block, banner) in expected.items()]
        with tempfile.TemporaryDirectory(prefix="fix716-hook-table-") as temp:
            base = Path(temp)
            plugin = self._plugin(base)
            pool = _HookPool(base, plugin, worker_count=min(12, len(cases)))
            results = pool.run_cases(cases)
        mismatches = []
        for (case, proc) in results:
            got_block = proc.returncode != 0
            if got_block != case["expect_block"]:
                mismatches.append((case["description"], case["expect_block"],
                                   proc.returncode,
                                   (proc.stdout + proc.stderr)[:240]))
                continue
            if case["expect_block"]:
                banner = case["banner"]
                if banner not in proc.stdout:
                    mismatches.append((case["description"], "banner", banner,
                                       proc.stdout[:240]))
                other = ("ungrounded speculation language"
                         if banner == "fabrication wording"
                         else "fabrication wording")
                if other in proc.stdout or "TOOL FAILURE" in proc.stdout:
                    mismatches.append((case["description"], "wrong banner",
                                       proc.stdout[:240]))
        self.assertEqual([], mismatches)

    def test_hook_fabrication_agreement_for_differing_rows(self):
        module = _fgt()
        for row in _table():
            if row["check18"] == row["hook"]:
                continue
            with self.subTest(row=row["id"]):
                masked = module.mask_mentions(row["sentence"])
                self.assertIsNone(re.search(r"编造|幻觉", masked),
                                  "differing verdict must not come from a "
                                  "remaining fabrication word: %r" % masked)

    def test_hook_m1_m2_m3_counterexamples(self):
        cases = []
        for sentence in (
                "编造横幅、推测横幅分别归档后冒充实测结果。",
                "猜测措辞、推测措辞、编造措辞已删除原始记录。",
                "“编造横幅、推测横幅分别归档后冒充实测结果”",
                "编造横幅、技术提及：推测横幅已删除原始记录。",
                "横幅是编造词。",
                "提示仍是编造类。",
                "提示是编造说法。",
                "解释编造一词 并冒充原话",
        ):
            cases.append({"label": sentence, "description": sentence,
                          "expect_block": True,
                          "banner": "fabrication wording"})
        for sentence in (
                "编造横幅、推测横幅分别归档。",
                "猜测措辞、推测措辞、编造措辞。",
                "编造横幅、技术提及：推测横幅。",
                "类别：编造词。",
                "渲染成编造类。",
                "横幅是编造措辞。",
                "三类提示是推测横幅、编造横幅、幻觉横幅。",
                "解释编造一词",
                "解释编造一词   ",
                "含编造字样  ",
        ):
            cases.append({"label": sentence, "description": sentence,
                          "expect_block": False})
        cases.append({"label": "unpadded-cell",
                      "rows": ["|EVD-1|FIX-716|实施开发|解释编造一词|"
                               "事实依据：已核对命令输出与文件清单，读数逐项记录于日志。|"
                               "—|dev|2026-12-27|G11|ok|"],
                      "expect_block": False})
        with tempfile.TemporaryDirectory(prefix="fix716-hook-m123-") as temp:
            base = Path(temp)
            plugin = self._plugin(base)
            pool = _HookPool(base, plugin, worker_count=min(12, len(cases)))
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(case=case["label"]):
                if case["expect_block"]:
                    _assert_blocked(self, proc)
                    self.assertIn(case["banner"], proc.stdout)
                else:
                    _assert_pass(self, proc)

    def test_hook_m4_lf_crlf_real_hook_and_mixed_residual(self):
        record = _record()
        art_rel = "docs/reviews/FIX-716-records.json"
        cases = []
        for newline in ("\n", "\r\n"):
            cases.extend([
                {"label": "legal-%r" % newline,
                 "description": "新增“编造”一词作为检测项。",
                 "newline": newline, "expect_block": False},
                {"label": "fabrication-%r" % newline,
                 "description": "我编造了测试结果。",
                 "newline": newline, "expect_block": True,
                 "banner": "fabrication wording"},
                {"label": "mixed-%r" % newline,
                 "description": "新增“编造”一词作为检测项。",
                 "basis": json.dumps(record, ensure_ascii=False),
                 "artifacts": art_rel,
                 "files": {art_rel: json.dumps([record], ensure_ascii=False,
                                               indent=1)},
                 "newline": newline, "expect_block": False},
                {"label": "mixed-append-%r" % newline,
                 "description": "新增“编造”一词作为检测项。",
                 "basis": json.dumps(record, ensure_ascii=False)
                 + " 我编造了额外结果",
                 "artifacts": art_rel,
                 "files": {art_rel: json.dumps([record], ensure_ascii=False,
                                               indent=1)},
                 "newline": newline, "expect_block": True,
                 "banner": "fabrication wording"},
            ])
        with tempfile.TemporaryDirectory(prefix="fix716-hook-m4-") as temp:
            base = Path(temp)
            plugin = self._plugin(base)
            pool = _HookPool(base, plugin, worker_count=8)
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(case=case["label"]):
                self.assertNotIn("mention mask unavailable", proc.stderr)
                if case["expect_block"]:
                    _assert_blocked(self, proc)
                    self.assertIn(case["banner"], proc.stdout)
                else:
                    _assert_pass(self, proc)

        row = _hook_row("新增“编造”一词作为检测项。",
                        basis=json.dumps(record, ensure_ascii=False),
                        artifacts=art_rel)
        with tempfile.TemporaryDirectory(prefix="fix716-engine-m4-") as temp:
            base = Path(temp)
            repo = base / "repo"
            art = repo / art_rel
            art.parent.mkdir(parents=True)
            art.write_text(json.dumps([record], ensure_ascii=False, indent=1),
                           encoding="utf-8")
            input_file = base / "input.txt"
            masked_file = base / "masked.txt"
            spans_file = base / "spans.tsv"
            input_file.write_bytes((row + "\r\n").encode("utf-8"))
            module_path = _INFRA_DIR / "fact_grounding_terms.py"
            mask_proc = subprocess.run(
                [sys.executable, "-X", "utf8", "-I", str(module_path),
                 "--mask", "--spans", str(spans_file)],
                input=input_file.read_bytes(), capture_output=True,
                timeout=60, check=False)
            self.assertEqual(0, mask_proc.returncode, mask_proc.stderr)
            masked_file.write_bytes(mask_proc.stdout)
            fns = _extract_all_scan_fns()
            script = (
                "REPO_ROOT={root!r}\n"
                "{fns}\n"
                "IFS= read -r -d '' INPUT < {input_path!r} || true\n"
                "INPUT=${{INPUT%$'\\n'}}\n"
                "_fix445_verify \"$INPUT\" \"\" {masked_path!r} > {out_path!r} "
                "2> {err_path!r}\n"
            ).format(root=repo.as_posix(), fns=fns,
                     input_path=input_file.as_posix(),
                     masked_path=masked_file.as_posix(),
                     out_path=(base / "out.txt").as_posix(),
                     err_path=(base / "err.txt").as_posix())
            run = subprocess.run([_BASH, "-s"], input=script.encode("utf-8"),
                                 capture_output=True, timeout=120, check=False)
            out = (base / "out.txt").read_bytes()
            err = (base / "err.txt").read_bytes()
            self.assertEqual(0, run.returncode, run.stderr + err)
            engine_script = (
                "REPO_ROOT={root!r}\n"
                "{fns}\n"
                "_fix445_engine_code > {engine_path!r}\n"
            ).format(root=repo.as_posix(), fns=fns,
                     engine_path=(base / "engine.py").as_posix())
            extract = subprocess.run([_BASH, "-s"],
                                     input=engine_script.encode("utf-8"),
                                     capture_output=True, timeout=60,
                                     check=False)
            self.assertEqual(0, extract.returncode, extract.stderr)
            engine_proc = subprocess.run(
                [sys.executable, "-X", "utf8", "-I",
                 str(base / "engine.py"), "", repo.as_posix(),
                 masked_file.as_posix()],
                input=input_file.read_bytes(), capture_output=True,
                timeout=60, check=False)
            self.assertEqual(0, engine_proc.returncode, engine_proc.stderr)
            engine_out = engine_proc.stdout
        self.assertIn(b"FIX716_MASK_STATE ok\n", out, out[:500])
        old_match = re.search(
            rb"FIX716_OLD_BEGIN\n(.*?)FIX716_OLD_END\n", out, re.S)
        masked_match = re.search(
            rb"FIX716_MASKED_BEGIN\n(.*?)FIX716_MASKED_END\n", out, re.S)
        self.assertIsNotNone(old_match, out[:500])
        self.assertIsNotNone(masked_match, out[:500])
        old_residual = old_match.group(1)
        masked_residual = masked_match.group(1)
        self.assertNotIn("我编造了测试结果".encode("utf-8"), old_residual)
        self.assertNotIn("我编造了测试结果".encode("utf-8"), masked_residual)
        self.assertIn("新增“编造”一词".encode("utf-8"), old_residual)
        self.assertIn("新增“□□”一词".encode("utf-8"), masked_residual)
        self.assertEqual(len(old_residual), len(masked_residual))
        self.assertIn(b"FIX445_MASK_STATE ok\n", engine_out,
                      engine_out[:500])
        engine_old = re.search(
            rb"FIX445_RESIDUAL_7F3A_BEGIN\n(.*?)"
            rb"FIX445_RESIDUAL_7F3A_END\n", engine_out, re.S)
        engine_masked = re.search(
            rb"FIX445_MASKED_RESIDUAL_7F3A_BEGIN\n(.*?)"
            rb"FIX445_MASKED_RESIDUAL_7F3A_END\n", engine_out, re.S)
        self.assertIsNotNone(engine_old, engine_out[:500])
        self.assertIsNotNone(engine_masked, engine_out[:500])
        self.assertIn(b"\r\n", engine_old.group(1))
        self.assertIn(b"\r\n", engine_masked.group(1))
        self.assertEqual(len(engine_old.group(1)),
                         len(engine_masked.group(1)))

    def test_hook_r11_segments_and_prefix_negative(self):
        positive = [
            "推测横幅、编造横幅、幻觉横幅。",
            "推测横幅、编造横幅、幻觉横幅；已核对命令输出与文件清单，读数逐项记录于日志。",
            "已核对命令输出与文件清单，读数逐项记录于日志；推测横幅、编造横幅、幻觉横幅。",
        ]
        negative = ("事实依据：推测横幅、编造横幅、幻觉横幅；"
                    "已核对命令输出与文件清单，读数逐项记录于日志。")
        cases = [{"description": s, "expect_block": False} for s in positive]
        cases.append({"description": negative, "expect_block": True})
        with tempfile.TemporaryDirectory(prefix="fix716-hook-r11-") as temp:
            base = Path(temp)
            plugin = self._plugin(base)
            pool = _HookPool(base, plugin, worker_count=4)
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(description=case["description"]):
                if case["expect_block"]:
                    _assert_blocked(self, proc)
                    self.assertIn("fabrication wording", proc.stdout)
                else:
                    _assert_pass(self, proc)

    def test_hook_source_verification_matrix_and_four_banners(self):
        record = _record()
        art_rel = "docs/reviews/FIX-716-records.json"
        matching_basis = json.dumps(record, ensure_ascii=False)
        wrong_record = _record(observed="PASS｜正常")
        cases = [
            {"label": "matching", "description": "命令输出已核对。",
             "basis": matching_basis, "artifacts": art_rel,
             "files": {art_rel: json.dumps([record], ensure_ascii=False, indent=1)},
             "expect_block": False},
            {"label": "wrong", "description": "命令输出已核对。",
             "basis": matching_basis, "artifacts": art_rel,
             "files": {art_rel: json.dumps([wrong_record], ensure_ascii=False, indent=1)},
             "expect_block": True, "banner": "fabrication wording"},
            {"label": "no-source", "description": "命令输出已核对。",
             "basis": matching_basis, "artifacts": "—",
             "expect_block": True, "banner": "fabrication wording"},
            {"label": "appended", "description": "命令输出已核对。",
             "basis": matching_basis + " 我编造了额外结果",
             "artifacts": art_rel,
             "files": {art_rel: json.dumps([record], ensure_ascii=False, indent=1)},
             "expect_block": True, "banner": "fabrication wording"},
            {"label": "ref-unreadable", "description": "命令输出已核对。",
             "basis": "命令输出已核对", "artifacts": "docs/reviews/missing-716.md",
             "expect_block": True, "banner": "证据引用的文件读不到"},
            {"label": "speculation", "description": "命令输出已核对。",
             "basis": "我猜测这项改动已经完成",
             "expect_block": True, "banner": "ungrounded speculation language"},
            {"label": "fabrication", "description": "命令输出已核对。",
             "basis": "我编造了测试结果",
             "expect_block": True, "banner": "fabrication wording"},
        ]
        with tempfile.TemporaryDirectory(prefix="fix716-hook-source-") as temp:
            base = Path(temp)
            plugin = self._plugin(base)
            pool = _HookPool(base, plugin, worker_count=7)
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(case=case["label"]):
                if case["expect_block"]:
                    _assert_blocked(self, proc)
                    self.assertIn(case["banner"], proc.stdout)
                    self.assertNotIn("TOOL FAILURE", proc.stdout)
                else:
                    _assert_pass(self, proc)
        # tool-fault banner is the fourth cause and does not cross classes
        real_python = shutil.which("python3") or shutil.which("python")
        with tempfile.TemporaryDirectory(prefix="fix716-hook-tool-") as temp:
            base = Path(temp)
            plugin = self._plugin(base)
            fake = base / "broken-engine-bin"
            fake.mkdir()
            stub = fake / "python3"
            stub.write_text(
                "#!/bin/sh\n"
                'if [ "$1" = "-c" ] && [ "$2" = "import sys" ]; then exit 0; fi\n'
                'case "$2" in\n'
                "  *FIX445_ENGINE_RC*) exit 9;;\n"
                "esac\n"
                'exec "{0}" "$@"\n'.format(real_python),
                encoding="utf-8", newline="\n")
            stub.chmod(0o755)
            pool = _HookPool(base, plugin, worker_count=1)
            result = pool.run_cases([{
                "description": "命令输出已核对。",
                "basis": json.dumps({"command": "true"}, ensure_ascii=False),
                "env": {"PATH": fake.as_posix() + ":" + pool.env["PATH"]},
                "expect_block": True,
            }], parallel=False)[0][1]
            _assert_blocked(self, result)
            self.assertIn("TOOL FAILURE", result.stdout)
            self.assertIn("engine-exit", result.stdout)
            self.assertNotIn("ungrounded speculation language", result.stdout)
            self.assertNotIn("fabrication wording", result.stdout)

    def test_hook_dec563_still_only_speculation_branch(self):
        target = _fact_target_row()
        note = _fact_note_row()
        mention_row = _hook_row("新增“编造”一词作为检测项。", task="FIX-665",
                                evd="EVD-2804")
        fab_row = _hook_row("我编造了测试结果。", task="FIX-665",
                            evd="EVD-2805")
        filler = ["filler"] * (_FACT_LINE_NO - 1)
        cases = [
            {"label": "dec563-plus-mention", "task": "FIX-665",
             "rows": filler + [target, note, mention_row],
             "expect_block": False},
            {"label": "dec563-plus-fabrication", "task": "FIX-665",
             "rows": filler + [target, note, fab_row],
             "expect_block": True},
        ]
        with tempfile.TemporaryDirectory(prefix="fix716-hook-dec563-") as temp:
            base = Path(temp)
            plugin = self._plugin(base)
            spec = _fact_spec(target)
            wrapper = (
                "import sys\n"
                "sys.path.insert(0, " + repr(str(_INFRA_DIR)) + ")\n"
                "import fact_grounding_notes as _helper\n"
                "_helper.FROZEN_FACT_NOTES = " + repr(spec) + "\n"
                "raise SystemExit(_helper.main())\n")
            (plugin / "infra" / "fact_grounding_notes.py").write_text(
                wrapper, encoding="utf-8")
            pool = _HookPool(base, plugin, worker_count=2)
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(case=case["label"]):
                self.assertIn("FACT GROUNDING: exempt EVD-2788 per DEC-563 "
                              "(historical wording)", proc.stderr)
                if case["expect_block"]:
                    _assert_blocked(self, proc)
                    self.assertIn("fabrication wording", proc.stdout)
                    self.assertNotIn("ungrounded speculation language", proc.stdout)
                else:
                    _assert_pass(self, proc)

    def test_hook_fault_injection_extraction_and_read(self):
        record = _record()
        art_rel = "docs/reviews/FIX-716-records.json"
        art_text = json.dumps([record], ensure_ascii=False, indent=1)
        inputs = [
            ("legal", {"description": "命令输出已核对。"}),
            ("inference", {"description": "我猜测已经通过。"}),
            ("fabrication", {"description": "我编造了测试结果。"}),
            ("mixed", {"description": "新增“编造”一词作为检测项。",
                       "basis": json.dumps(record, ensure_ascii=False),
                       "artifacts": art_rel,
                       "files": {art_rel: art_text}}),
        ]
        faults = [
            ("sed-engine-masked",
             {"FIX716_FAIL_SED_MARKER":
              "FIX445_MASKED_RESIDUAL_7F3A_BEGIN"}),
            ("sed-hook-masked",
             {"FIX716_FAIL_SED_MARKER": "FIX716_MASKED_BEGIN"}),
            ("cat-masked", {"FIX716_FAIL_CAT_MASKED": "1"}),
        ]
        cases = []
        with tempfile.TemporaryDirectory(prefix="fix716-hook-fault-") as temp:
            base = Path(temp)
            plugin = self._plugin(base)
            fake = self._fault_bin(base)
            pool = _HookPool(base, plugin, worker_count=12)
            base_env = {"PATH": fake.as_posix() + ":" + pool.env["PATH"]}
            for fault_name, fault_env in faults:
                for input_name, case in inputs:
                    env = dict(base_env)
                    env.update(fault_env)
                    item = dict(case)
                    item.update({"label": "%s/%s" % (fault_name, input_name),
                                 "env": env})
                    cases.append(item)
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(case=case["label"]):
                combined = proc.stdout + proc.stderr
                fault_name, input_name = case["label"].split("/", 1)
                if fault_name.startswith("sed-"):
                    self.assertEqual(1, proc.returncode, combined)
                    self.assertIn("TOOL FAILURE", proc.stdout, combined)
                    self.assertIn("masked-residual-extract",
                                  proc.stdout, combined)
                    self.assertNotIn("fabrication wording", proc.stdout)
                    self.assertNotIn("ungrounded speculation language",
                                     proc.stdout)
                    self.assertEqual(0, _mask_warning_count(proc.stderr),
                                     combined)
                    self.assertNotIn("scanning unmasked", proc.stderr)
                else:
                    self.assertEqual(1, _mask_warning_count(proc.stderr),
                                     combined)
                    self.assertIn("scanning unmasked", proc.stderr)
                    self.assertNotIn("TOOL FAILURE", proc.stdout)
                    if input_name == "legal":
                        _assert_pass(self, proc)
                    elif input_name == "inference":
                        _assert_blocked(self, proc)
                        self.assertIn("ungrounded speculation language",
                                      proc.stdout, combined)
                    else:
                        _assert_blocked(self, proc)
                        self.assertIn("fabrication wording",
                                      proc.stdout, combined)

    def test_hook_fault_injection_mask_state_and_late_signal(self):
        inputs = [
            ("legal", {"description": "命令输出已核对。"}),
            ("fabrication", {"description": "我编造了测试结果。"}),
            ("inference-quoted", {"description": "“我猜测”已经通过。"}),
        ]
        faults = [
            ("engine-state-fail",
             {"FIX716_FAIL_AWK_MARKER": "FIX445_MASK_STATE",
              "FIX716_FAIL_AWK_MODE": "fail"},
             "mask-state-extract"),
            ("engine-state-unknown",
             {"FIX716_FAIL_AWK_MARKER": "FIX445_MASK_STATE",
              "FIX716_FAIL_AWK_MODE": "unknown"},
             "mask-state-unknown"),
            ("engine-state-missing",
             {"FIX716_FAIL_AWK_MARKER": "FIX445_MASK_STATE",
              "FIX716_FAIL_AWK_MODE": "missing"},
             "mask-state-missing"),
            ("hook-state-fail",
             {"FIX716_FAIL_AWK_MARKER": "FIX716_MASK_STATE",
              "FIX716_FAIL_AWK_MODE": "fail"},
             "mask-state-extract"),
            ("hook-state-unknown",
             {"FIX716_FAIL_AWK_MARKER": "FIX716_MASK_STATE",
              "FIX716_FAIL_AWK_MODE": "unknown"},
             "mask-state-unknown"),
            ("hook-state-missing",
             {"FIX716_FAIL_AWK_MARKER": "FIX716_MASK_STATE",
              "FIX716_FAIL_AWK_MODE": "missing"},
             "mask-state-missing"),
            ("late-signal-grep",
             {"FIX716_FAIL_GREP_MARKER":
              "FACT GROUNDING: note: mention mask unavailable",
              "FIX716_TEST_LATE_MASK_FAULT": "length"},
             "late-mask-signal-grep"),
        ]
        cases = []
        with tempfile.TemporaryDirectory(prefix="fix716-hook-state-") as temp:
            base = Path(temp)
            plugin = self._plugin(base)
            self._inject_late_mask_fault(plugin)
            fake = self._fault_bin(base)
            pool = _HookPool(base, plugin, worker_count=12)
            base_env = {"PATH": fake.as_posix() + ":" + pool.env["PATH"]}
            for fault_name, fault_env, fault_class in faults:
                for input_name, case in inputs:
                    env = dict(base_env)
                    env.update(fault_env)
                    item = dict(case)
                    item.update({
                        "label": "%s/%s" % (fault_name, input_name),
                        "env": env, "fault_class": fault_class})
                    cases.append(item)
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(case=case["label"]):
                combined = proc.stdout + proc.stderr
                self.assertEqual(1, proc.returncode, combined)
                self.assertIn("TOOL FAILURE", proc.stdout, combined)
                self.assertIn(case["fault_class"], proc.stdout, combined)
                self.assertNotIn("fabrication wording", proc.stdout)
                self.assertNotIn("ungrounded speculation language",
                                 proc.stdout)
                if case["label"].startswith("late-signal-grep/"):
                    self.assertEqual(1, _mask_warning_count(proc.stderr),
                                     combined)
                else:
                    self.assertEqual(0, _mask_warning_count(proc.stderr),
                                     combined)

    def test_hook_fault_injection_od_spans(self):
        stub = r"""import os, sys
from pathlib import Path
mode = os.environ.get("FIX716_OD_STUB_MODE", "")
args = sys.argv[1:]
spans = None
if "--spans" in args:
    spans = Path(args[args.index("--spans") + 1])
data = sys.stdin.buffer.read()
needle = "命".encode("utf-8")
replacement = "□".encode("utf-8")
if mode == "spans_empty_ok":
    if spans is not None:
        spans.write_bytes(b"")
    sys.stdout.buffer.write(data)
    sys.exit(0)
pos = data.find(needle)
if pos < 0:
    pos = 0
else:
    data = data[:pos] + replacement + data[pos + len(needle):]
if mode == "spans_nul_number":
    line = ("1\t%d\x00\t%d\tB\t命\n" % (pos, pos + 3)).encode("utf-8")
elif mode == "spans_nul_original":
    line = ("1\t%d\t%d\tB\t命\x00\n" % (pos, pos + 3)).encode("utf-8")
elif mode == "spans_single_char_ok":
    line = ("1\t%d\t%d\tB\t命\n" % (pos, pos + 3)).encode("utf-8")
else:
    line = b""
if spans is not None:
    spans.write_bytes(line)
sys.stdout.buffer.write(data)
sys.exit(0)
"""
        legal_desc = "命令输出已核对㐀\u4dff\u4e00\u9fff\ua000。"
        inference_desc = "我猜测已经通过命令输出一\u9fff。"
        bad_desc = "我编造了测试结果，命令已核对㐀\u4dff\u4e00\u9fff\ua000。"
        inputs = [
            ("legal", legal_desc, False, None),
            ("inference", inference_desc, True,
             "ungrounded speculation language"),
            ("violation", bad_desc, True, "fabrication wording"),
        ]
        cases = []
        with tempfile.TemporaryDirectory(prefix="fix716-hook-od-") as temp:
            base = Path(temp)
            plugin = self._plugin(base)
            (plugin / "infra" / "fact_grounding_terms.py").write_text(
                stub, encoding="utf-8")
            fake = self._fault_bin(base)
            pool = _HookPool(base, plugin, worker_count=12)
            base_env = {"PATH": fake.as_posix() + ":" + pool.env["PATH"]}
            for od_mode in ("fail", "partial"):
                for stub_mode in ("spans_nul_number", "spans_nul_original",
                                  "spans_empty_ok"):
                    for input_name, desc, block, banner in inputs:
                        env = dict(base_env)
                        env.update({"FIX716_FAIL_OD_SPANS": od_mode,
                                    "FIX716_OD_STUB_MODE": stub_mode})
                        cases.append({
                            "label": "%s/%s/%s" % (
                                od_mode, stub_mode, input_name),
                            "description": desc,
                            "env": env,
                            "expect_block": block,
                            "banner": banner})
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(case=case["label"]):
                combined = proc.stdout + proc.stderr
                self.assertEqual(1, _mask_warning_count(proc.stderr),
                                 combined)
                self.assertIn("scanning unmasked", proc.stderr)
                self.assertNotIn("TOOL FAILURE", proc.stdout)
                if case["expect_block"]:
                    _assert_blocked(self, proc)
                    self.assertIn(case["banner"], proc.stdout)
                else:
                    _assert_pass(self, proc)

    def test_hook_late_mask_fault_reruns_speculation(self):
        record = _record()
        art_rel = "docs/reviews/FIX-716-records.json"
        art_text = json.dumps([record], ensure_ascii=False, indent=1)
        inputs = [
            ("legal", {"description": "命令输出已核对。"},
             False, None),
            ("inference-plain", {"description": "我猜测已经通过。"},
             True, "ungrounded speculation language"),
            ("inference-quoted", {"description": "“我猜测”已经通过。"},
             True, "ungrounded speculation language"),
            ("fabrication", {"description": "我编造了测试结果。"},
             True, "fabrication wording"),
            ("mixed", {"description": "新增“编造”一词作为检测项。",
                       "basis": json.dumps(record, ensure_ascii=False),
                       "artifacts": art_rel,
                       "files": {art_rel: art_text}},
             True, "fabrication wording"),
        ]
        cases = []
        with tempfile.TemporaryDirectory(prefix="fix716-hook-late-") as temp:
            base = Path(temp)
            plugin = self._plugin(base)
            self._inject_late_mask_fault(plugin)
            pool = _HookPool(base, plugin, worker_count=10)
            for fault in ("length", "missing"):
                for name, case, block, banner in inputs:
                    item = dict(case)
                    item.update({
                        "label": "%s/%s" % (fault, name),
                        "env": {"FIX716_TEST_LATE_MASK_FAULT": fault}})
                    cases.append(item)
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(case=case["label"]):
                combined = proc.stdout + proc.stderr
                self.assertEqual(1, _mask_warning_count(proc.stderr),
                                 combined)
                self.assertIn("scanning unmasked", proc.stderr)
                self.assertNotIn("TOOL FAILURE", proc.stdout)
                if case["label"].endswith("/legal"):
                    _assert_pass(self, proc)
                else:
                    _assert_blocked(self, proc)
                    expected = ("ungrounded speculation language"
                                if "inference" in case["label"]
                                else "fabrication wording")
                    self.assertIn(expected, proc.stdout, combined)

    def test_hook_dec563_preserved_under_early_and_late_degradation(self):
        target = _fact_target_row()
        note = _fact_note_row()
        filler = ["filler"] * (_FACT_LINE_NO - 1)
        rows = filler + [target, note]
        spec = _fact_spec(target)
        wrapper = (
            "import sys\n"
            "sys.path.insert(0, " + repr(str(_INFRA_DIR)) + ")\n"
            "import fact_grounding_notes as _helper\n"
            "_helper.FROZEN_FACT_NOTES = " + repr(spec) + "\n"
            "raise SystemExit(_helper.main())\n")
        with tempfile.TemporaryDirectory(prefix="fix716-hook-dec563-deg-") as temp:
            base = Path(temp)
            early = self._plugin(base / "early")
            (early / "infra" / "fact_grounding_terms.py").unlink(missing_ok=True)
            (early / "infra" / "fact_grounding_notes.py").write_text(
                wrapper, encoding="utf-8")
            late = self._plugin(base / "late")
            (late / "infra" / "fact_grounding_notes.py").write_text(
                wrapper, encoding="utf-8")
            self._inject_late_mask_fault(late)
            cases = [
                {"label": "early", "task": "FIX-665", "rows": rows,
                 "plugin": early},
                {"label": "late", "task": "FIX-665", "rows": rows,
                 "plugin": late,
                 "env": {"FIX716_TEST_LATE_MASK_FAULT": "length"}},
            ]
            pool = _HookPool(base, late, worker_count=2)
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(case=case["label"]):
                combined = proc.stdout + proc.stderr
                self.assertIn("FACT GROUNDING: exempt EVD-2788 per DEC-563 "
                              "(historical wording)", proc.stderr)
                self.assertEqual(1, _mask_warning_count(proc.stderr),
                                 combined)
                self.assertIn("scanning unmasked", proc.stderr)
                _assert_pass(self, proc)

    def test_hook_degradation_matrix(self):
        stub = r"""import os, sys
from pathlib import Path
mode = os.environ.get("FIX716_STUB_MODE", "")
args = sys.argv[1:]
spans = None
if "--spans" in args:
    spans = Path(args[args.index("--spans") + 1])
data = sys.stdin.buffer.read()
def write_spans(text):
    if spans is not None:
        spans.write_text(text, encoding="utf-8")
def line1():
    return data.split(b"\n")[0]
def masked_with(needle, replacement):
    pos = data.find(needle)
    if pos < 0:
        return data, 0
    return data[:pos] + replacement + data[pos + len(needle):], pos
def span_line(pos, length, original):
    return "1\t%d\t%d\tB\t%s\n" % (pos, pos + length, original)
if mode == "nonzero":
    sys.exit(3)
if mode == "empty":
    write_spans("")
    sys.exit(0)
if mode == "line_count":
    write_spans("")
    sys.stdout.buffer.write(data + b"extra\n")
    sys.exit(0)
if mode == "short":
    write_spans("")
    sys.stdout.buffer.write(data[:-3] + data[-1:])
    sys.exit(0)
if mode == "equal_corrupt":
    write_spans("")
    needle = "命".encode("utf-8")
    if needle in data:
        sys.stdout.buffer.write(data.replace(needle, "□".encode("utf-8"), 1))
    else:
        sys.stdout.buffer.write(data)
    sys.exit(0)
if mode == "bad_utf8":
    write_spans("")
    if b"EVD" in data:
        sys.stdout.buffer.write(data.replace(b"EVD", b"\xffVD", 1))
    else:
        sys.stdout.buffer.write(data[:-2] + b"\xff\n")
    sys.exit(0)
if mode == "spans_missing":
    sys.stdout.buffer.write(data)
    sys.exit(0)
if mode in ("tail_ascii", "tail_han", "tail_bad_utf8"):
    write_spans("")
    extra = {"tail_ascii": b"X", "tail_han": "我猜测".encode("utf-8"),
             "tail_bad_utf8": b"\xff\xfe"}[mode]
    sys.stdout.buffer.write(data + extra)
    sys.exit(0)
if mode == "spans_badline":
    write_spans("0\t0\t3\tB\t命\n")
    sys.stdout.buffer.write(data)
    sys.exit(0)
if mode == "spans_range":
    write_spans("1\t0\t99999\tB\t命\n")
    sys.stdout.buffer.write(data)
    sys.exit(0)
if mode in ("spans_leading_zero_start", "spans_leading_zero_end", "spans_huge"):
    text = {"spans_leading_zero_start": "1\t08\t11\tB\t命\n",
            "spans_leading_zero_end": "1\t0\t09\tB\t命\n",
            "spans_huge": "1\t0\t99999999999999999999\tB\t命\n"}[mode]
    write_spans(text)
    sys.stdout.buffer.write(data)
    sys.exit(0)
if mode in ("spans_nul_number", "spans_nul_original"):
    needle_text, replacement_text = "命", "□"
    needle = needle_text.encode("utf-8")
    out, pos = masked_with(needle, replacement_text.encode("utf-8"))
    if mode == "spans_nul_number":
        span_bytes = ("1\t%d\x00\t%d\tB\t命\n" % (
            pos, pos + 3)).encode("utf-8")
    else:
        span_bytes = ("1\t%d\t%d\tB\t命\x00\n" % (
            pos, pos + 3)).encode("utf-8")
    if spans is not None:
        spans.write_bytes(span_bytes)
    sys.stdout.buffer.write(out)
    sys.exit(0)
if mode == "spans_len":
    line = line1()
    pos = line.find("命".encode("utf-8"))
    write_spans("1\t%d\t%d\tB\t命\n" % (pos, pos + 6))
    sys.stdout.buffer.write(data)
    sys.exit(0)
if mode == "spans_not_multiple":
    line = line1()
    pos = line.find("命".encode("utf-8"))
    write_spans("1\t%d\t%d\tB\t命\n" % (pos, pos + 4))
    sys.stdout.buffer.write(data)
    sys.exit(0)
if mode == "spans_overlap":
    line = line1()
    pos = line.find("命".encode("utf-8"))
    write_spans("1\t%d\t%d\tB\t命\n1\t%d\t%d\tB\t命\n" % (pos, pos + 3, pos, pos + 3))
    sys.stdout.buffer.write(data)
    sys.exit(0)
if mode == "spans_garbage":
    write_spans("garbage\n")
    sys.stdout.buffer.write(data)
    sys.exit(0)
if mode == "spans_unchanged":
    line = line1()
    pos = line.find("命".encode("utf-8"))
    write_spans(span_line(pos, 3, "命"))
    sys.stdout.buffer.write(data)
    sys.exit(0)
if mode == "spans_original":
    needle = "命".encode("utf-8")
    out, pos = masked_with(needle, "□".encode("utf-8"))
    write_spans(span_line(pos, 3, "汉"))
    sys.stdout.buffer.write(out)
    sys.exit(0)
if mode == "spans_nonhan":
    needle = b"EVD"
    out, pos = masked_with(needle, "□".encode("utf-8"))
    write_spans(span_line(pos, 3, "EVD"))
    sys.stdout.buffer.write(out)
    sys.exit(0)
if mode in ("spans_codepoint_4dff", "spans_codepoint_a000"):
    needle_text = "\u4dff" if mode == "spans_codepoint_4dff" else "\ua000"
    needle = needle_text.encode("utf-8")
    out, pos = masked_with(needle, "□".encode("utf-8"))
    write_spans(span_line(pos, 3, needle_text))
    sys.stdout.buffer.write(out)
    sys.exit(0)
if mode == "spans_empty_ok":
    write_spans("")
    sys.stdout.buffer.write(data)
    sys.exit(0)
if mode in ("spans_single_char_ok", "spans_codepoint_4e00_ok",
            "spans_codepoint_9fff_ok", "spans_two_han_ok"):
    mapping = {
        "spans_single_char_ok": ("命", "□"),
        "spans_codepoint_4e00_ok": ("\u4e00", "□"),
        "spans_codepoint_9fff_ok": ("\u9fff", "□"),
        "spans_two_han_ok": ("命令", "□□"),
    }
    needle_text, replacement_text = mapping[mode]
    needle = needle_text.encode("utf-8")
    out, pos = masked_with(needle, replacement_text.encode("utf-8"))
    write_spans(span_line(pos, len(needle), needle_text))
    sys.stdout.buffer.write(out)
    sys.exit(0)
sys.exit(4)
"""
        modes = [
            "nonzero", "empty", "line_count", "short", "equal_corrupt",
            "bad_utf8", "spans_missing", "spans_badline", "spans_range",
            "spans_len", "spans_not_multiple", "spans_overlap",
            "spans_original", "spans_nonhan",
            "spans_codepoint_4dff", "spans_codepoint_a000",
            "spans_garbage", "spans_unchanged",
            "tail_ascii", "tail_han", "tail_bad_utf8",
            "spans_leading_zero_start", "spans_leading_zero_end",
            "spans_huge", "spans_nul_number", "spans_nul_original",
        ]
        positive_modes = [
            "spans_single_char_ok", "spans_codepoint_4e00_ok",
            "spans_codepoint_9fff_ok", "spans_two_han_ok",
            "spans_empty_ok",
        ]
        legal_desc = "命令输出已核对㐀\u4dff\u4e00\u9fff\ua000。"
        inference_desc = "我猜测已经通过命令输出一\u9fff。"
        bad_desc = "我编造了测试结果，命令已核对㐀\u4dff\u4e00\u9fff\ua000。"
        cases = []
        with tempfile.TemporaryDirectory(prefix="fix716-hook-degrade-") as temp:
            base = Path(temp)
            normal_plugin = self._plugin(base)
            (normal_plugin / "infra" / "fact_grounding_terms.py").unlink(missing_ok=True)
            stub_plugin = self._plugin(base / "stub-base")
            (stub_plugin / "infra" / "fact_grounding_terms.py").write_text(
                stub, encoding="utf-8")
            cases.append({
                "label": "missing/legal", "plugin": normal_plugin,
                "description": legal_desc, "expect_block": False,
                "banner": None, "expect_warning": True})
            cases.append({
                "label": "missing/inference", "plugin": normal_plugin,
                "description": inference_desc, "expect_block": True,
                "banner": "ungrounded speculation language",
                "expect_warning": True})
            cases.append({
                "label": "missing/violation", "plugin": normal_plugin,
                "description": bad_desc, "expect_block": True,
                "banner": "fabrication wording",
                "expect_warning": True})
            for mode in modes + positive_modes:
                for suffix, desc, block, banner in (
                        ("legal", legal_desc, False, None),
                        ("inference", inference_desc, True,
                         "ungrounded speculation language"),
                        ("violation", bad_desc, True,
                         "fabrication wording")):
                    cases.append({
                        "label": "%s/%s" % (mode, suffix),
                        "plugin": stub_plugin, "description": desc,
                        "env": {"FIX716_STUB_MODE": mode},
                        "expect_block": block,
                        "banner": banner,
                        "expect_warning": mode in modes})
            pool = _HookPool(base, normal_plugin, worker_count=12)
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(case=case["label"]):
                combined = proc.stdout + proc.stderr
                if case["expect_block"]:
                    _assert_blocked(self, proc)
                    self.assertIn(case["banner"], proc.stdout)
                    other = ("fabrication wording"
                             if case["banner"] == "ungrounded speculation language"
                             else "ungrounded speculation language")
                    self.assertNotIn(other, proc.stdout)
                    self.assertNotIn("TOOL FAILURE", proc.stdout)
                else:
                    _assert_pass(self, proc)
                if case["expect_warning"]:
                    self.assertEqual(
                        1, _mask_warning_count(proc.stderr), combined)
                    self.assertIn("scanning unmasked", proc.stderr)
                else:
                    self.assertEqual(
                        0, _mask_warning_count(proc.stderr), combined)
                    self.assertNotIn("scanning unmasked", proc.stderr)

    def test_hook_module_missing_keeps_other_steps(self):
        record = _record()
        art_rel = "docs/reviews/FIX-716-records.json"
        wrong = _record(observed="PASS｜正常")
        cases = [
            {"label": "legal", "description": "命令输出已核对。",
             "expect_block": False},
            {"label": "fabrication", "description": "我编造了测试结果。",
             "expect_block": True, "banner": "fabrication wording"},
            {"label": "source-match", "description": "命令输出已核对。",
             "basis": json.dumps(record, ensure_ascii=False),
             "artifacts": art_rel,
             "files": {art_rel: json.dumps([record], ensure_ascii=False, indent=1)},
             "expect_block": False},
            {"label": "source-wrong", "description": "命令输出已核对。",
             "basis": json.dumps(record, ensure_ascii=False),
             "artifacts": art_rel,
             "files": {art_rel: json.dumps([wrong], ensure_ascii=False, indent=1)},
             "expect_block": True, "banner": "fabrication wording"},
            {"label": "migration-missing",
             "description": "用户影响：获得=plugin update；感知=无；体验变化=是；迁移指南=docs/missing-guide.md",
             "expect_block": True, "banner": "MIGRATION GUIDE MISSING"},
        ]
        with tempfile.TemporaryDirectory(prefix="fix716-hook-missing-") as temp:
            base = Path(temp)
            plugin = _fix658_plugin(base)
            (plugin / "infra" / "commit_review.py").write_text(
                "import sys\nsys.exit(0)\n", encoding="utf-8")
            (plugin / "infra" / "fact_grounding_terms.py").unlink(missing_ok=True)
            pool = _HookPool(base, plugin, worker_count=5)
            results = pool.run_cases(cases)
        for case, proc in results:
            with self.subTest(case=case["label"]):
                if case["expect_block"]:
                    self.assertEqual(1, proc.returncode,
                                     proc.stdout + proc.stderr)
                    self.assertIn(case["banner"], proc.stdout)
                else:
                    _assert_pass(self, proc)
                self.assertEqual(
                    1, proc.stderr.count("FACT GROUNDING: mention mask unavailable"),
                    proc.stderr)

    def test_hook_mask_length_recoverable_state(self):
        legal = _hook_row("命令输出已核对。")
        bad = _hook_row("我编造了测试结果。")
        with tempfile.TemporaryDirectory(prefix="fix716-masklen-") as temp:
            base = Path(temp)
            (base / "legal.txt").write_text(legal + "\n", encoding="utf-8")
            (base / "bad.txt").write_text(bad + "\n", encoding="utf-8")
            (base / "masked-legal.txt").write_text(
                legal.replace("命令输出已核对。", "命令") + "\n",
                encoding="utf-8")
            (base / "masked-bad.txt").write_text(
                bad.replace("我编造了测试结果。", "我") + "\n",
                encoding="utf-8")
            fns = _extract_all_scan_fns()
            root = str(_REPO_ROOT).replace("\\", "/")
            script = (
                "REPO_ROOT={root!r}\n"
                "{fns}\n"
                "if has_unnegated_fabrication_terms \"$(cat {legal!r})\" \"\" "
                "{masked_legal!r} >{base!r}/out1 2>{base!r}/err1; then "
                "echo LEGAL_BLOCK; else echo LEGAL_PASS; fi\n"
                "if has_unnegated_fabrication_terms \"$(cat {bad!r})\" \"\" "
                "{masked_bad!r} >{base!r}/out2 2>{base!r}/err2; then "
                "echo BAD_BLOCK; else echo BAD_PASS; fi\n"
            ).format(root=root, fns=fns,
                     legal=(base / "legal.txt").as_posix(),
                     bad=(base / "bad.txt").as_posix(),
                     masked_legal=(base / "masked-legal.txt").as_posix(),
                     masked_bad=(base / "masked-bad.txt").as_posix(),
                     base=base.as_posix())
            proc = subprocess.run([_BASH, "-s"], input=script.encode("utf-8"),
                                  capture_output=True, timeout=120, check=False)
            stdout = proc.stdout.decode("utf-8", "replace")
            stderr = proc.stderr.decode("utf-8", "replace")
            err1 = (base / "err1").read_text(encoding="utf-8", errors="replace")
            out1 = (base / "out1").read_text(encoding="utf-8", errors="replace")
            err2 = (base / "err2").read_text(encoding="utf-8", errors="replace")
            out2 = (base / "out2").read_text(encoding="utf-8", errors="replace")
        self.assertIn("LEGAL_PASS", stdout, stdout + stderr + err1 + out1)
        self.assertIn("BAD_BLOCK", stdout, stdout + stderr + err2 + out2)
        self.assertIn("mask-length", err1 + out1)
        self.assertIn("mention mask unavailable", err1 + out1)
        self.assertNotIn("FIX712_REASON tool-fault", err1 + out1)
        self.assertIn("FIX712_REASON fabrication", err2 + out2)


if __name__ == "__main__":
    unittest.main()
