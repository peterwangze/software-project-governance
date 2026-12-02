"""REL-108 S21 — work order revision: version, per-item pending, delivery ack, void scope.

Design: .governance/materials/REL-108/design-0.102.1.md §S21 (lines 744-756);
verbatim texts and the three readings: addendum 03 R2 §1.3-§1.4.

Structural guards, not line numbers: every assertion locates text by heading and
line prefix (the test_rel108_s13a_escalation_lists.py precedent). G3 is a pure
function over two texts so both faces are provable: the live pair (the protocol
cites "调度模板「工单修订」一节" only if the template carries "## 工单修订"),
and a synthetic citation against a heading-stripped template copy — the
"cited but the template lacks it" face.

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_rel108_s21_work_order_revision.py -q
"""

import re
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
_REPO_ROOT = _INFRA_DIR.parents[2]

_TEMPLATE = _REPO_ROOT / "skills/software-project-governance/references/agent-dispatch-template.md"
_PROTOCOL = _REPO_ROOT / "skills/software-project-governance/references/behavior-protocol.md"

#: The five clause names, in design order (§S21 items 1-5).
_CLAUSES = ("**版本**", "**逐项待确认**", "**生效时点**", "**作废范围**", "**范围有变先改锁**")

#: A protocol-side citation of the section. Used to prove the "cited but not
#: present" face independently of whether the live protocol cites it yet.
_CITING_TEXT = "调度模板「工单修订」一节\n"

#: The template's single four-backtick fence pair (DispatchPromptTests contract).
_FENCE = "\n````\n"


def _read(path):
    return path.read_text(encoding="utf-8")


def _section(text, heading):
    """Slice from the ``## <heading>`` line to the next ``## `` heading."""
    match = re.search(r"^## " + re.escape(heading) + r"$", text, re.MULTILINE)
    if match is None:
        raise AssertionError(f"## {heading} not found")
    rest = text[match.end():]
    following = re.search(r"^## ", rest, re.MULTILINE)
    return rest[:following.start()] if following else rest


def _missing_template_sections(template_text, protocol_text):
    """Return cited template section names that carry no ``## <name>`` heading.

    Only citations closed by 「一节」 count (§1.4 G3, R1/ADR03-03): names in
    ``调度模板「X」一节`` or ``调度模板「X」「Y」一节``. Citations that point at
    a passage rather than a section (protocol lines 732/734) are not guards.
    """
    cited = []
    for block in re.findall(r"调度模板((?:「[^」]+」)+)一节", protocol_text):
        cited.extend(re.findall(r"「([^」]+)」", block))
    missing = []
    for name in cited:
        if name in missing:
            continue
        if not re.search(r"^## " + re.escape(name) + r"$", template_text, re.MULTILINE):
            missing.append(name)
    return missing


class WorkOrderRevisionSectionTests(unittest.TestCase):
    def test_section_has_five_clauses_in_order(self):
        text = _read(_TEMPLATE)
        coordinator = re.search(r"^## Coordinator 填写$", text, re.MULTILINE)
        revision = re.search(r"^## 工单修订$", text, re.MULTILINE)
        real_env = re.search(r"^## 真实环境任务$", text, re.MULTILINE)
        self.assertIsNotNone(revision, "template lacks a '## 工单修订' section")
        self.assertIsNotNone(coordinator, "template lacks '## Coordinator 填写'")
        self.assertIsNotNone(real_env, "template lacks '## 真实环境任务'")
        self.assertLess(coordinator.start(), revision.start(),
                        "section must follow '## Coordinator 填写'")
        self.assertLess(revision.start(), real_env.start(),
                        "section must precede '## 真实环境任务'")
        section = _section(text, "工单修订")
        for name in _CLAUSES:
            self.assertEqual(section.count(name), 1, f"{name} must appear exactly once")
        positions = [section.index(name) for name in _CLAUSES]
        self.assertEqual(positions, sorted(positions), "clauses out of design order")
        clause_lines = [line for line in section.splitlines() if re.match(r"^\d+\. ", line)]
        self.assertEqual(len(clause_lines), 5, "expected exactly five numbered clause lines")
        for number, (line, name) in enumerate(zip(clause_lines, _CLAUSES), 1):
            self.assertTrue(line.startswith(f"{number}. {name}"), line)


class RevisionFieldTests(unittest.TestCase):
    def test_revision_fields_are_declared_and_used(self):
        text = _read(_TEMPLATE)
        parts = text.split(_FENCE)
        self.assertEqual(len(parts), 3, "template must keep exactly one four-backtick fence pair")
        body, instructions = parts[1], parts[2]

        title_lines = [line for line in body.splitlines() if line.startswith("## {task_id}")]
        self.assertEqual(len(title_lines), 1, "expected one title line inside the fence")
        self.assertEqual(
            title_lines[0],
            "## {task_id} — {task_summary}（工单 v{work_order_version}）")

        self.assertIn("- 取代的工单版本：{supersedes}", body.splitlines())

        paragraphs = [block for block in re.split(r"\n\s*\n", body) if block.strip()]
        self.assertTrue(
            any("{pending}" in block and "回传里写明所用工单的版本号" in block
                for block in paragraphs),
            "expected a fence paragraph explaining {pending} and the version-number ack")

        cells = [line.split("|")[1] for line in instructions.splitlines()
                 if line.startswith("|")]
        version_rows = {i for i, cell in enumerate(cells)
                        if "{work_order_version}" in cell and "{supersedes}" in cell}
        pending_rows = {i for i, cell in enumerate(cells) if "{pending}" in cell}
        self.assertTrue(version_rows, "expected a placeholder row declaring both version fields")
        self.assertTrue(pending_rows, "expected a placeholder row declaring {pending}")
        self.assertTrue(version_rows.isdisjoint(pending_rows),
                        "version and pending must be declared in separate rows")


class TemplateCitationTests(unittest.TestCase):
    def test_every_cited_template_section_exists(self):
        template = _read(_TEMPLATE)
        protocol = _read(_PROTOCOL)
        self.assertEqual(_missing_template_sections(template, protocol), [],
                         "protocol cites a template section that does not exist")

        stripped = "\n".join(line for line in template.splitlines()
                             if line.strip() != "## 工单修订")
        self.assertEqual(_missing_template_sections(stripped, _CITING_TEXT),
                         ["工单修订"],
                         "guard must flag a cited section missing from the template")


class ProtocolPointerTests(unittest.TestCase):
    def test_protocol_pointer_sits_in_m2_2b(self):
        text = _read(_PROTOCOL)
        start = re.search(r"^### M2\.2b ", text, re.MULTILINE)
        end = re.search(r"^### M2\.3 ", text, re.MULTILINE)
        self.assertIsNotNone(start, "protocol lacks '### M2.2b'")
        self.assertIsNotNone(end, "protocol lacks '### M2.3'")
        section = text[start.start():end.start()]
        pointer = re.search(r"^\*\*工单修订\*\*：.*$", section, re.MULTILINE)
        self.assertIsNotNone(
            pointer, "M2.2b lacks a paragraph starting with '**工单修订**：'")
        self.assertIn("调度模板「工单修订」一节", pointer.group(0))
        self.assertIn("**生产者-审查者分离**", section)
        separation = section.index("**生产者-审查者分离**")
        self.assertLess(separation, pointer.start(),
                        "pointer must follow '**生产者-审查者分离**'")


if __name__ == "__main__":
    unittest.main()
