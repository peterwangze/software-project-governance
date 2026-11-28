"""FIX-568 (REL-108 S17a): entry wording for ``<plugin_home>`` resolution.

S17a only. The S17 package-root forwarding shims and their registration
(manifest ``root_entries`` + cleanup scope + the three checks) are deferred:
the cleanup scope sync needs a second manifest location, which is outside this
slice's authorization.

Coverage:

  1. the router (``commands/governance.md``) no longer derives ``<plugin_home>``
     from a "资源根" and carries the AGENTS.md-aligned sentence;
  2. the bootstrap page takes the ``SKILL.md`` directory and keeps the
     package-root route from its existing "仅有包位置时" paragraph;
  3. none of the three entry files (router, bootstrap page, skill entry)
     mentions "资源根" / "resourceBase";
  4. the three e2e mirrors stay byte-identical to the originals; this case
     asserts the mirror exists before reading it;
  5. the skill entry (``skills/software-project-governance/SKILL.md``) takes
     the ``SKILL.md`` parent directory and keeps the "仅给插件包根时" route.

Run:
    python -m pytest skills/software-project-governance/infra/tests/test_rel108_s17_root_shims.py -q
"""

import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_INFRA_DIR = _HERE.parent
_REPO_ROOT = _INFRA_DIR.parent.parent.parent

_COMMAND_FILES = (
    Path("commands") / "governance.md",
    Path("commands") / "governance" / "bootstrap.md",
    Path("skills") / "software-project-governance" / "SKILL.md",
)
_E2E_MIRROR_ROOT = Path("project") / "e2e-test-project"


class TestEntryWording(unittest.TestCase):
    def test_command_files_drop_resource_root_wording(self):
        for relative in _COMMAND_FILES:
            with self.subTest(command_file=str(relative)):
                text = (_REPO_ROOT / relative).read_text(encoding="utf-8")
                self.assertNotIn("资源根", text)
                self.assertNotIn("resourceBase", text)

    def test_router_carries_the_agents_projection_sentence(self):
        text = (_REPO_ROOT / _COMMAND_FILES[0]).read_text(encoding="utf-8")
        self.assertIn("`<plugin_home>` 是该 `SKILL.md` 所在绝对目录", text)
        self.assertIn(
            "仅给插件包根时取其 `skills/software-project-governance` 子目录",
            text,
        )
        self.assertNotIn("只拿到插件包根时", text)

    def test_bootstrap_takes_the_skill_directory_and_keeps_the_package_root_route(self):
        text = (_REPO_ROOT / _COMMAND_FILES[1]).read_text(encoding="utf-8")
        self.assertIn("`SKILL.md` 所在目录为 `<plugin_home>`", text)
        self.assertIn("仅有包位置时", text)
        self.assertIn(
            "`<plugin_home> = <plugin_root>/skills/software-project-governance`",
            text,
        )

    def test_skill_entry_takes_the_parent_directory_only(self):
        text = (_REPO_ROOT / _COMMAND_FILES[2]).read_text(encoding="utf-8")
        self.assertIn(
            "`<plugin_home>` 取本次宿主技能清单中本技能 `SKILL.md` 的父目录。"
            "仅给插件包根时取其 `skills/software-project-governance` 子目录。",
            text,
        )

    def test_e2e_mirrors_are_byte_identical(self):
        for relative in _COMMAND_FILES:
            with self.subTest(command_file=str(relative)):
                mirror = _REPO_ROOT / _E2E_MIRROR_ROOT / relative
                self.assertTrue(
                    mirror.is_file(),
                    f"missing e2e mirror for {relative}: {mirror}",
                )
                self.assertEqual(
                    (_REPO_ROOT / relative).read_bytes(),
                    mirror.read_bytes(),
                )


if __name__ == "__main__":
    unittest.main()
